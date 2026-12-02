"""
backend/app/services/notifications.py
EduPlus AI Timetable Maker — Targeted Institutional Notification Helpers

Creates targeted UserNotification rows only for users affected by an event
(never spams unrelated users or students from other divisions).
"""

from __future__ import annotations

import uuid
from typing import Iterable, Optional, Set
from sqlalchemy.orm import Session

from backend.app.models.academic import Batch
from backend.app.models.assistant import UserNotification
from backend.app.models.faculty import Teacher
from backend.app.models.security import UserAccount
from backend.app.models.timetable import ScheduledSession, TimetableVersion


def create_user_notification(
    db: Session,
    user_id: uuid.UUID,
    notification_type: str,
    title: str,
    message: str,
    department_id: Optional[uuid.UUID] = None,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[uuid.UUID] = None,
) -> UserNotification:
    notif = UserNotification(
        user_id=user_id,
        department_id=department_id,
        notification_type=notification_type,
        title=title[:200],
        message=message,
        related_entity_type=related_entity_type,
        related_entity_id=related_entity_id,
        is_read=False,
    )
    db.add(notif)
    return notif


def notify_users(
    db: Session,
    user_ids: Iterable[uuid.UUID],
    notification_type: str,
    title: str,
    message: str,
    department_id: Optional[uuid.UUID] = None,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[uuid.UUID] = None,
) -> int:
    seen: Set[uuid.UUID] = set()
    count = 0
    for uid in user_ids:
        if uid and uid not in seen:
            seen.add(uid)
            create_user_notification(
                db=db,
                user_id=uid,
                notification_type=notification_type,
                title=title,
                message=message,
                department_id=department_id,
                related_entity_type=related_entity_type,
                related_entity_id=related_entity_id,
            )
            count += 1
    return count


def _resolve_teacher_user_ids(db: Session, teacher_ids: Set[uuid.UUID]) -> Set[uuid.UUID]:
    if not teacher_ids:
        return set()
    users_by_link = (
        db.query(UserAccount)
        .filter(UserAccount.role.in_(["teacher", "coordinator", "admin"]), UserAccount.linked_entity_id.in_(list(teacher_ids)))
        .all()
    )
    teachers = db.query(Teacher).filter(Teacher.id.in_(list(teacher_ids))).all()
    emails = [t.email for t in teachers]
    users_by_email = (
        db.query(UserAccount).filter(UserAccount.email.in_(emails)).all()
        if emails else []
    )
    return {u.id for u in (users_by_link + users_by_email) if u.is_active}


def _resolve_student_user_ids_for_groups(db: Session, division_ids: Set[uuid.UUID], batch_ids: Set[uuid.UUID]) -> Set[uuid.UUID]:
    target_div_ids: Set[uuid.UUID] = set(division_ids)
    if batch_ids:
        batches = db.query(Batch).filter(Batch.id.in_(list(batch_ids))).all()
        for b in batches:
            target_div_ids.add(b.division_id)
    if not target_div_ids:
        return set()
    students = (
        db.query(UserAccount)
        .filter(
            UserAccount.role == "student",
            UserAccount.is_active == True,
            UserAccount.linked_entity_id.in_(list(target_div_ids)),
        )
        .all()
    )
    return {s.id for s in students}


def notify_timetable_published(db: Session, version: TimetableVersion) -> int:
    """Notify teachers and students scheduled in a newly published version."""
    sessions = (
        db.query(ScheduledSession)
        .filter(ScheduledSession.timetable_version_id == version.id)
        .all()
    )
    teacher_ids = {s.teacher_id for s in sessions}
    div_ids = {s.target_group_id for s in sessions if s.target_group_type == "division"}
    batch_ids = {s.target_group_id for s in sessions if s.target_group_type == "batch"}

    recipient_ids = _resolve_teacher_user_ids(db, teacher_ids) | _resolve_student_user_ids_for_groups(db, div_ids, batch_ids)
    return notify_users(
        db=db,
        user_ids=recipient_ids,
        notification_type="timetable_published",
        title=f"Timetable Published: {version.label}",
        message=f"Timetable v{version.version_number} ({version.academic_year_code}, Sem {version.semester}) is now published.",
        department_id=version.department_id,
        related_entity_type="TIMETABLE_VERSION",
        related_entity_id=version.id,
    )
