"""
backend/tests/test_queries.py
EduPlus AI Timetable Maker — Teacher & Student Query Service Tests

Covers submission, validation, role restrictions, owner/department isolation,
the coordinator answer workflow, audit logging, and the anti-spam cap.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.api.v1.queries import MAX_OPEN_QUERIES_PER_USER
from backend.app.core.security import get_password_hash
from backend.app.models.academic import Department
from backend.app.models.security import AuditLog, UserAccount
from backend.app.seed.seed_data import seed_database

CREDS = {
    "admin": ("admin@eduplus.demo", "admin123"),
    "coordinator": ("coordinator@eduplus.demo", "coordinator123"),
    "teacher": ("teacher@eduplus.demo", "teacher123"),
    "student": ("student@eduplus.demo", "student123"),
}


@pytest.fixture(autouse=True)
def seed_baseline(db_session: Session):
    seed_database(db=db_session)


def _login(c: TestClient, email: str, password: str) -> dict:
    r = c.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _h(c: TestClient, role: str) -> dict:
    return _login(c, *CREDS[role])


def _make_user(db: Session, email: str, role: str, dept_id, password: str = "Passw0rd!x") -> tuple[str, str]:
    db.add(UserAccount(
        email=email, full_name=f"Test {role}", password_hash=get_password_hash(password),
        role=role, department_id=dept_id, is_active=True,
    ))
    db.flush()
    return email, password


def _other_department(db: Session) -> Department:
    dept = Department(code="OTH", name="Other Dept", college_name="Test College")
    db.add(dept)
    db.flush()
    return dept


def _ask(c: TestClient, headers: dict, message: str = "Which room is free on Thursday?", category: str = "room"):
    return c.post("/api/v1/queries", headers=headers, json={"category": category, "message": message})


# ---------------------------------------------------------------------------
# Submission & validation
# ---------------------------------------------------------------------------

class TestSubmitQuery:
    def test_teacher_and_student_can_submit_and_are_routed_to_their_department(
        self, unauth_client: TestClient, db_session: Session
    ):
        for role in ("teacher", "student"):
            user = db_session.query(UserAccount).filter(UserAccount.email == CREDS[role][0]).first()
            r = _ask(unauth_client, _h(unauth_client, role), "  Why was my lab moved?  ", "conflict")
            assert r.status_code == 201, r.text
            body = r.json()
            assert body["status"] == "open"
            assert body["submitter_role"] == role
            assert body["department_id"] == str(user.department_id)
            assert body["message"] == "Why was my lab moved?"  # trimmed
            assert body["response"] is None

    @pytest.mark.parametrize("role", ["admin", "coordinator"])
    def test_admin_and_coordinator_cannot_submit(self, unauth_client: TestClient, role: str):
        assert _ask(unauth_client, _h(unauth_client, role)).status_code == 403

    def test_unauthenticated_rejected(self, unauth_client: TestClient):
        r = unauth_client.post("/api/v1/queries", json={"category": "room", "message": "hello there"})
        assert r.status_code in (401, 403)
        assert unauth_client.get("/api/v1/queries").status_code in (401, 403)

    def test_validation(self, unauth_client: TestClient):
        h = _h(unauth_client, "student")
        assert _ask(unauth_client, h, "hi").status_code == 422                       # too short
        assert _ask(unauth_client, h, "x" * 1001).status_code == 422                 # too long
        assert _ask(unauth_client, h, "A valid question?", "not-a-category").status_code == 422

    def test_user_without_department_cannot_submit(self, unauth_client: TestClient, db_session: Session):
        email, pwd = _make_user(db_session, "nodept@eduplus.demo", "student", None)
        r = _ask(unauth_client, _login(unauth_client, email, pwd))
        assert r.status_code == 400

    def test_open_query_cap_returns_429(self, unauth_client: TestClient):
        h = _h(unauth_client, "student")
        for i in range(MAX_OPEN_QUERIES_PER_USER):
            assert _ask(unauth_client, h, f"Question number {i} please").status_code == 201
        assert _ask(unauth_client, h, "One question too many").status_code == 429


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------

class TestIsolation:
    def test_users_only_see_their_own_queries(self, unauth_client: TestClient):
        t, s = _h(unauth_client, "teacher"), _h(unauth_client, "student")
        tq = _ask(unauth_client, t, "Teacher's private question").json()
        sq = _ask(unauth_client, s, "Student's private question").json()

        t_list = unauth_client.get("/api/v1/queries", headers=t).json()
        s_list = unauth_client.get("/api/v1/queries", headers=s).json()
        assert [q["id"] for q in t_list] == [tq["id"]]
        assert [q["id"] for q in s_list] == [sq["id"]]

        # direct access to somebody else's query is forbidden
        assert unauth_client.get(f"/api/v1/queries/{sq['id']}", headers=t).status_code == 403
        assert unauth_client.get(f"/api/v1/queries/{tq['id']}", headers=s).status_code == 403
        assert unauth_client.get(f"/api/v1/queries/{tq['id']}", headers=t).status_code == 200

    def test_unknown_query_404(self, unauth_client: TestClient):
        r = unauth_client.get(f"/api/v1/queries/{uuid.uuid4()}", headers=_h(unauth_client, "admin"))
        assert r.status_code == 404

    def test_coordinator_scoped_to_own_department(self, unauth_client: TestClient, db_session: Session):
        qid = _ask(unauth_client, _h(unauth_client, "student")).json()["id"]

        other = _other_department(db_session)
        email, pwd = _make_user(db_session, "coord2@eduplus.demo", "coordinator", other.id)
        other_h = _login(unauth_client, email, pwd)

        # other-department coordinator sees nothing, and cannot reach or answer it
        assert unauth_client.get("/api/v1/queries", headers=other_h).json() == []
        assert unauth_client.get(f"/api/v1/queries/{qid}", headers=other_h).status_code == 403
        r = unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=other_h, json={"response": "nope"})
        assert r.status_code == 403
        # and cannot filter into another department
        own_dept = db_session.query(UserAccount).filter(UserAccount.email == CREDS["student"][0]).first().department_id
        assert unauth_client.get(f"/api/v1/queries?department_id={own_dept}", headers=other_h).status_code == 403

        # the home-department coordinator sees it
        home = unauth_client.get("/api/v1/queries", headers=_h(unauth_client, "coordinator")).json()
        assert [q["id"] for q in home] == [qid]

    def test_admin_sees_all_and_can_filter(self, unauth_client: TestClient):
        _ask(unauth_client, _h(unauth_client, "teacher"))
        _ask(unauth_client, _h(unauth_client, "student"))
        a = _h(unauth_client, "admin")
        assert len(unauth_client.get("/api/v1/queries", headers=a).json()) == 2
        assert unauth_client.get("/api/v1/queries?status=answered", headers=a).json() == []
        assert len(unauth_client.get("/api/v1/queries?status=open", headers=a).json()) == 2


# ---------------------------------------------------------------------------
# Answer workflow & audit
# ---------------------------------------------------------------------------

class TestRespondWorkflow:
    def test_coordinator_answers_and_submitter_sees_response(self, unauth_client: TestClient):
        s = _h(unauth_client, "student")
        qid = _ask(unauth_client, s, "When is my next lab?", "next-class").json()["id"]

        c = _h(unauth_client, "coordinator")
        r = unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=c, json={"response": "  Thursday 10:00, Lab 2.  "})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "answered"
        assert body["response"] == "Thursday 10:00, Lab 2."
        assert body["responded_by"] is not None and body["responded_at"] is not None

        mine = unauth_client.get(f"/api/v1/queries/{qid}", headers=s).json()
        assert mine["status"] == "answered" and mine["response"] == "Thursday 10:00, Lab 2."

    def test_cannot_answer_twice(self, unauth_client: TestClient):
        qid = _ask(unauth_client, _h(unauth_client, "teacher")).json()["id"]
        c = _h(unauth_client, "coordinator")
        assert unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=c, json={"response": "First"}).status_code == 200
        assert unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=c, json={"response": "Second"}).status_code == 409

    @pytest.mark.parametrize("role", ["teacher", "student"])
    def test_teacher_and_student_cannot_answer(self, unauth_client: TestClient, role: str):
        qid = _ask(unauth_client, _h(unauth_client, "student")).json()["id"]
        r = unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=_h(unauth_client, role), json={"response": "self-answer"})
        assert r.status_code == 403

    def test_empty_response_rejected(self, unauth_client: TestClient):
        qid = _ask(unauth_client, _h(unauth_client, "student")).json()["id"]
        r = unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=_h(unauth_client, "admin"), json={"response": ""})
        assert r.status_code == 422

    def test_audit_events_recorded(self, unauth_client: TestClient, db_session: Session):
        qid = _ask(unauth_client, _h(unauth_client, "student")).json()["id"]
        unauth_client.post(f"/api/v1/queries/{qid}/respond", headers=_h(unauth_client, "admin"), json={"response": "Done"})
        actions = {a.action for a in db_session.query(AuditLog).filter(AuditLog.entity_type == "USER_QUERY").all()}
        assert {"USER_QUERY_CREATED", "USER_QUERY_ANSWERED"} <= actions
