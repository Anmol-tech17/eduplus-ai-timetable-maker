"""
backend/tests/test_provider_reporting.py
Focused tests for assistant_service.py configured_provider vs provider_used reporting.
All Gemini HTTP calls are strictly intercepted — zero network/Gemini calls are made.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models.academic import Department
from backend.app.seed.seed_data import seed_database


@pytest.fixture(autouse=True)
def seed_baseline(db_session: Session):
    seed_database(db=db_session)


def _mock_gemini_http(monkeypatch: pytest.MonkeyPatch, responder):
    """Intercept ONLY requests targeting generativelanguage.googleapis.com; let TestClient requests run."""
    orig_post = httpx.Client.post

    def _guarded_post(self, url, *args, **kwargs):
        if "generativelanguage.googleapis.com" in str(url):
            return responder(url, *args, **kwargs)
        return orig_post(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "post", _guarded_post)


def test_deterministic_db_lookup_does_not_claim_gemini_used(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """When Gemini is configured but the turn uses deterministic DB lookup, provider_used must report deterministic-db-router."""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-test-key-never-sent")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")

    def _forbid_gemini(*args, **kwargs):
        raise AssertionError("Gemini HTTP API must not be called for deterministic DB lookup!")

    _mock_gemini_http(monkeypatch, _forbid_gemini)

    dept = db_session.query(Department).filter(Department.code == "AIML").first()
    res = client.post(
        "/api/v1/assistant/chat",
        json={"prompt": "Show me Prof. Arjun Mehta's timetable.", "department_id": str(dept.id)},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["configured_provider"] == "gemini (gemini-2.5-flash)"
    assert data["provider_used"] == "deterministic-db-router"
    assert data["assistant_message"]["intent"] == "schedule_lookup"


def test_gemini_error_fallback_reports_mock_as_provider_used(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """When Gemini fails at runtime and falls back to MockLLMProvider, configured_provider stays gemini while provider_used accurately reports mock."""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-test-key-never-sent")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")

    class _FakeErrResponse:
        status_code = 404
        text = '{"error":{"code":404,"message":"mocked not found"}}'

    _mock_gemini_http(monkeypatch, lambda *args, **kwargs: _FakeErrResponse())

    dept = db_session.query(Department).filter(Department.code == "AIML").first()
    res = client.post(
        "/api/v1/assistant/chat",
        json={"prompt": "Give Dr. Priya Sharma no classes after 2 PM", "department_id": str(dept.id)},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["configured_provider"] == "gemini (gemini-2.5-flash)"
    assert data["provider_used"] == "mock"
    assert data["assistant_message"]["structured_payload"]["interpretation"]["provider_used"] == "mock"


def test_gemini_success_reports_gemini_used(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """When mocked Gemini succeeds, both configured_provider and provider_used report gemini (gemini-2.5-flash)."""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-test-key-never-sent")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")

    class _FakeOkResponse:
        status_code = 200

        def json(self):
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": (
                                        '{"raw_prompt":"Prefer morning slots",'
                                        '"summary":"Prefer morning slots",'
                                        '"constraints":[],'
                                        '"clarifications":[],'
                                        '"can_apply":true}'
                                    )
                                }
                            ]
                        }
                    }
                ]
            }

    _mock_gemini_http(monkeypatch, lambda *args, **kwargs: _FakeOkResponse())

    dept = db_session.query(Department).filter(Department.code == "AIML").first()
    res = client.post(
        "/api/v1/assistant/chat",
        json={"prompt": "Prefer morning slots for lectures", "department_id": str(dept.id)},
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["configured_provider"] == "gemini (gemini-2.5-flash)"
    assert data["provider_used"] == "gemini (gemini-2.5-flash)"
