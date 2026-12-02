"""
backend/app/api/v1/absences.py
EduPlus AI Timetable Maker — Post-Publication Teacher Absence & Rescheduling Endpoints
"""

from __future__ import annotations

from datetime import date
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.api.deps import (
    assert_department_access,
    get_db,
    require_approver,
    require_roles,
)
from backend.app.models.assistant import AbsenceProposal
from backend.app.models.faculty import Teacher
from backend.app.models.security import UserAccount
from backend.app.services.absence_rescheduler import (
    analyze_and_propose_absence_plan,
    approve_and_publish_absence_plan,
)

router = APIRouter(prefix="/timetable/absence-plans", tags=["Absence Rescheduling"])


class AbsencePlanRequest(BaseModel):
    department_id: Optional[UUID] = None
    source_version_id: Optional[UUID] = None
    unavailable_teacher_ids: List[UUID] = Field(..., min_length=1)
    unavailable_days: List[str] = Field(..., min_length=1)
    start_date: Optional[date] = None
    reason: Optional[str] = Field(default=None, max_length=500)
    allow_substitution: bool = True


class AbsenceDecisionRequest(BaseModel):
    comment: Optional[str] = Field(default=None, max_length=500)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_absence_proposal(
    payload: AbsencePlanRequest,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    """
    Analyze post-publication teacher unavailability across days, run CP-SAT
    rescheduling + qualified substitution checks, propose cancellations only
    where impossible, and return a non-published proposal for review.
    """
    dept_id = payload.department_id or current_user.department_id
    if not dept_id:
        first_teacher = db.query(Teacher).filter(Teacher.id == payload.unavailable_teacher_ids[0]).first()
        dept_id = first_teacher.department_id if first_teacher else None
    if not dept_id:
        raise HTTPException(status_code=400, detail="Could not resolve department_id.")

    assert_department_access(current_user, dept_id)

    try:
        return analyze_and_propose_absence_plan(
            db=db,
            department_id=dept_id,
            source_version_id=payload.source_version_id,
            unavailable_teacher_ids=payload.unavailable_teacher_ids,
            unavailable_days=payload.unavailable_days,
            actor_user_id=current_user.id,
            start_date=payload.start_date,
            reason=payload.reason,
            allow_substitution=payload.allow_substitution,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("")
def list_absence_proposals(
    department_id: Optional[UUID] = None,
    current_user: UserAccount = Depends(require_roles("admin", "coordinator")),
    db: Session = Depends(get_db),
):
    q = db.query(AbsenceProposal)
    if current_user.role == "coordinator":
        if not current_user.department_id:
            return []
        q = q.filter(AbsenceProposal.department_id == current_user.department_id)
    elif department_id:
        q = q.filter(AbsenceProposal.department_id == department_id)
    items = q.order_by(AbsenceProposal.created_at.desc()).limit(30).all()
    return [
        {
            "proposal_id": str(p.id),
            "source_version_id": str(p.source_version_id),
            "proposed_version_id": str(p.proposed_version_id) if p.proposed_version_id else None,
            "unavailable_days": p.unavailable_days,
            "reason": p.reason,
            "status": p.status,
            "counts": (p.resolution_plan or {}).get("counts", {}),
            "resolutions": (p.resolution_plan or {}).get("resolutions", []),
            "created_at": p.created_at,
        }
        for p in items
    ]


@router.post("/{proposal_id}/approve")
def approve_absence_proposal(
    proposal_id: UUID,
    payload: AbsenceDecisionRequest = AbsenceDecisionRequest(),
    current_user: UserAccount = Depends(require_approver),
    db: Session = Depends(get_db),
):
    p = db.query(AbsenceProposal).filter(AbsenceProposal.id == proposal_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Absence proposal not found.")
    assert_department_access(current_user, p.department_id)
    try:
        return approve_and_publish_absence_plan(
            db=db,
            proposal_id=proposal_id,
            approver_user_id=current_user.id,
            comment=payload.comment,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{proposal_id}/reject")
def reject_absence_proposal(
    proposal_id: UUID,
    payload: AbsenceDecisionRequest = AbsenceDecisionRequest(),
    current_user: UserAccount = Depends(require_approver),
    db: Session = Depends(get_db),
):
    p = db.query(AbsenceProposal).filter(AbsenceProposal.id == proposal_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Absence proposal not found.")
    assert_department_access(current_user, p.department_id)
    if p.status != "pending_review":
        raise HTTPException(status_code=409, detail=f"Proposal already '{p.status}'.")
    p.status = "rejected"
    p.approved_by = current_user.id
    db.commit()
    return {"proposal_id": str(p.id), "status": "rejected", "comment": payload.comment}
