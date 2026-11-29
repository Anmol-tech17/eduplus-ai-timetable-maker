"""
backend/app/models/security.py
EduPlus AI Timetable Maker — User Accounts, Audit Logs, and Teacher Requests Models
"""

import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, Boolean, Text, ForeignKey,
    DateTime, CheckConstraint, JSON, Uuid, Index
)
from sqlalchemy.orm import relationship
from backend.app.db.session import Base


class UserAccount(Base):
    __tablename__ = "user_accounts"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    email = Column(String(255), nullable=False, unique=True, index=True)
    full_name = Column(String(128), nullable=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False)  # 'admin', 'coordinator', 'teacher', 'student'
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="RESTRICT"), nullable=True, index=True)
    linked_entity_id = Column(Uuid, nullable=True)  # Teacher.id for teacher, Division.id for student
    can_approve_timetable = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'coordinator', 'teacher', 'student')",
            name="chk_user_role",
        ),
    )

    department = relationship("Department")
    audit_logs = relationship("AuditLog", back_populates="user")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    action = Column(String(64), nullable=False)  # e.g. 'AUTH_LOGIN_SUCCESS', 'TIMETABLE_APPROVE', 'TIMETABLE_PUBLISH'
    entity_type = Column(String(64), nullable=False)  # e.g. 'USER_ACCOUNT', 'TIMETABLE_VERSION'
    entity_id = Column(Uuid, nullable=True)
    payload = Column(JSON, nullable=True)  # Sanitized operational details (never passwords/tokens)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    user = relationship("UserAccount", back_populates="audit_logs")


class TeacherRequest(Base):
    """Availability or timetable change requests submitted by faculty members."""
    __tablename__ = "teacher_requests"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    teacher_id = Column(Uuid, ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True)
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True)
    submitted_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    request_type = Column(String(32), nullable=False)  # 'availability', 'reschedule', 'substitution', 'cancellation'
    day_name = Column(String(16), nullable=True)
    time_slot_code = Column(String(16), nullable=True)
    reason = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="pending")  # 'pending', 'approved', 'rejected'
    reviewed_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    review_comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "request_type IN ('availability', 'reschedule', 'substitution', 'cancellation')",
            name="chk_teacher_req_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="chk_teacher_req_status",
        ),
        Index("idx_teacher_req_dept_status", "department_id", "status"),
    )

    teacher = relationship("Teacher")
    department = relationship("Department")


class UserQuery(Base):
    """
    Questions submitted by teachers and students about timetables, rooms or
    schedule changes. Routed to the submitter's department and answered by a
    coordinator/admin (no automated/ML answering).
    """
    __tablename__ = "user_queries"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    submitted_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    submitter_role = Column(String(32), nullable=False)  # 'teacher' or 'student'
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True)
    category = Column(String(32), nullable=False)
    message = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="open")  # 'open', 'answered'
    response = Column(Text, nullable=True)
    responded_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    responded_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("submitter_role IN ('teacher', 'student')", name="chk_user_query_role"),
        CheckConstraint("status IN ('open', 'answered')", name="chk_user_query_status"),
        Index("idx_user_query_dept_status", "department_id", "status"),
    )

    submitter = relationship("UserAccount", foreign_keys=[submitted_by])
    responder = relationship("UserAccount", foreign_keys=[responded_by])
    department = relationship("Department")


class RevokedToken(Base):
    """
    Persistent JWT revocation table shared across all application workers.
    Replaces single-process in-memory revocation so logout and refresh-token
    rotation remain consistent across restarts and multi-worker deployments.
    """
    __tablename__ = "revoked_tokens"

    jti = Column(String(64), primary_key=True)
    user_id = Column(Uuid, ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    token_type = Column(String(16), nullable=False, default="access")  # 'access' | 'refresh'
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class LoginAttempt(Base):
    """
    Persistent failed-login sliding window table shared across application workers.
    Prevents brute-force login bypass across multi-worker / load-balanced instances.
    """
    __tablename__ = "login_attempts"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    rate_key = Column(String(255), nullable=False, index=True)
    attempted_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    __table_args__ = (
        Index("idx_login_attempts_key_time", "rate_key", "attempted_at"),
    )

