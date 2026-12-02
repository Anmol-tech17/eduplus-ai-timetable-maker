"""
backend/app/api/v1/queries.py
EduPlus AI Timetable Maker — Teacher & Student Query Endpoints

Human-answered queries (no ML). A query is routed to the submitter's department
and answered by a coordinator of that department or an admin.

Endpoints:
- POST /api/v1/queries                 (Teacher, Student — department taken from the account)
- GET  /api/v1/queries                 (Teacher/Student: own only | Coordinator: own dept | Admin: all)
- GET  /api/v1/queries/{id}            (Strict owner / department isolation)
- POST /api/v1/queries/{id}/respond    (Admin & Coordinator only)
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from backend.app.api.deps import assert_department_access, get_db, require_roles
from backend.app.models.security import UserAccount, UserQuery
from backend.app.schemas.security import (
    UserQueryCreate,
    UserQueryOut,
    UserQueryRespond,
)
from backend.app.services.audit import record_audit_event
from backend.app.services.notifications import create_user_notification

router = APIRouter(prefix="/queries", tags=["Queries"])

# Anti-spam guard: a single user may have at most this many unanswered queries.
MAX_OPEN_QUERIES_PER_USER = 20


def _to_out(q: UserQuery) -> UserQueryOut:
    return UserQueryOut(
        id=q.id,
        submitted_by=q.submitted_by,
        submitter_name=(q.submitter.full_name or q.submitter.email) if q.submitter else None,
        submitter_role=q.submitter_role,
        department_id=q.department_id,
        category=q.category,
        message=q.message,
        status=q.status,
        response=q.response,
        responded_by=q.responded_by,
        responded_at=q.responded_at,
        created_at=q.created_at,
        updated_at=q.updated_at,
    )


@router.post("", response_model=UserQueryOut, status_code=status.HTTP_201_CREATED)
def submit_query(
    payload: UserQueryCreate,
    request: Request,
    current_user: UserAccount = Depends(require_roles("teacher", "student")),
    db: Session = Depends(get_db),
):
    """Submit a question to the coordinator of your own department."""
    if current_user.department_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Your account is not assigned to a department, so the query cannot be routed.",
        )

    open_count = (
        db.query(UserQuery)
        .filter(UserQuery.submitted_by == current_user.id, UserQuery.status == "open")
        .count()
    )
    if open_count >= MAX_OPEN_QUERIES_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"You already have {open_count} unanswered queries. Please wait for responses before submitting more.",
        )

    query = UserQuery(
        submitted_by=current_user.id,
        submitter_role=current_user.role,
        department_id=current_user.department_id,
        category=payload.category,
        message=payload.message.strip(),
        status="open",
    )
    db.add(query)
    db.flush()

    record_audit_event(
        db=db,
        action="USER_QUERY_CREATED",
        entity_type="USER_QUERY",
        user_id=current_user.id,
        entity_id=query.id,
        payload={"category": query.category, "submitter_role": query.submitter_role},
        request=request,
    )
    db.commit()
    db.refresh(query)
    return _to_out(query)


@router.get("", response_model=List[UserQueryOut])
def list_queries(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    department_id: Optional[UUID] = Query(default=None),
    current_user: UserAccount = Depends(require_roles("admin", "coordinator", "teacher", "student")),
    db: Session = Depends(get_db),
):
    """
    List queries with strict role-based isolation:
    - Teacher / Student: only their own queries
    - Coordinator: queries within their own department
    - Admin: all queries (optionally filtered by department)
    """
    q = db.query(UserQuery)

    if current_user.role in ("teacher", "student"):
        q = q.filter(UserQuery.submitted_by == current_user.id)
    elif current_user.role == "coordinator":
        if current_user.department_id is None:
            return []
        if department_id and str(department_id) != str(current_user.department_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: cannot view queries for another department.",
            )
        q = q.filter(UserQuery.department_id == current_user.department_id)
    elif department_id:
        q = q.filter(UserQuery.department_id == department_id)

    if status_filter:
        q = q.filter(UserQuery.status == status_filter)

    return [_to_out(item) for item in q.order_by(UserQuery.created_at.desc()).all()]


@router.get("/{query_id}", response_model=UserQueryOut)
def get_query(
    query_id: UUID,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator", "teacher", "student")),
    db: Session = Depends(get_db),
):
    """Retrieve one query (owner, or admin/coordinator within department)."""
    item = db.query(UserQuery).filter(UserQuery.id == query_id).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Query not found.")

    if current_user.role in ("teacher", "student"):
        if item.submitted_by != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: you may only view your own queries.",
            )
    else:
        assert_department_access(current_user, item.department_id)

    return _to_out(item)


@router.post("/{query_id}/respond", response_model=UserQueryOut)
def respond_to_query(
    query_id: UUID,
    payload: UserQueryRespond,
    request: Request,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    """Answer an open query (Admin, or Coordinator of the query's department)."""
    item = db.query(UserQuery).filter(UserQuery.id == query_id).first()
    if not item:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Query not found.")

    assert_department_access(current_user, item.department_id)

    if item.status != "open":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Query has already been answered.")

    item.status = "answered"
    item.response = payload.response.strip()
    item.responded_by = current_user.id
    item.responded_at = datetime.utcnow()

    if item.submitted_by:
        create_user_notification(
            db=db,
            user_id=item.submitted_by,
            notification_type="query_answered",
            title="Your Query Has Been Answered",
            message=f"Coordinator replied to your '{item.category}' query: {item.response[:160]}",
            department_id=item.department_id,
            related_entity_type="USER_QUERY",
            related_entity_id=item.id,
        )

    record_audit_event(
        db=db,
        action="USER_QUERY_ANSWERED",
        entity_type="USER_QUERY",
        user_id=current_user.id,
        entity_id=item.id,
        payload={"submitter_role": item.submitter_role, "category": item.category},
        request=request,
    )
    db.commit()
    db.refresh(item)
    return _to_out(item)
