"""
backend/app/models/assistant.py
EduPlus AI Timetable Maker — Persistent AI Conversations, Post-Publication Absence Proposals & Targeted Notifications
"""

import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, Boolean, Text, Date, ForeignKey,
    DateTime, CheckConstraint, JSON, Uuid, Index
)
from sqlalchemy.orm import relationship
from backend.app.db.session import Base


class AssistantConversation(Base):
    """Persistent multi-turn AI Assistant conversation scoped to an authenticated user."""
    __tablename__ = "assistant_conversations"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(32), nullable=False)
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True)
    title = Column(String(200), nullable=False, default="AI Assistant Chat")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    user = relationship("UserAccount")
    department = relationship("Department")
    messages = relationship(
        "AssistantMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="AssistantMessage.created_at.asc()",
    )


class AssistantMessage(Base):
    """Individual user or assistant turn with optional structured preview/action metadata."""
    __tablename__ = "assistant_messages"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    conversation_id = Column(Uuid, ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    sender = Column(String(16), nullable=False)  # 'user' | 'assistant'
    content = Column(Text, nullable=False)
    intent = Column(String(64), nullable=True)
    structured_payload = Column(JSON, nullable=True)
    action_status = Column(String(32), nullable=False, default="none")  # 'none' | 'pending_confirmation' | 'applied' | 'rejected'
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("sender IN ('user', 'assistant')", name="chk_assistant_msg_sender"),
        CheckConstraint(
            "action_status IN ('none', 'pending_confirmation', 'applied', 'rejected')",
            name="chk_assistant_action_status",
        ),
    )

    conversation = relationship("AssistantConversation", back_populates="messages")


class AbsenceProposal(Base):
    """
    Post-publication unavailability / absence rescheduling & proposed cancellation plan.
    Never silently cancels sessions or publishes changes without Admin/Approver confirmation.
    """
    __tablename__ = "absence_proposals"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="RESTRICT"), nullable=False, index=True)
    source_version_id = Column(Uuid, ForeignKey("timetable_versions.id", ondelete="CASCADE"), nullable=False, index=True)
    proposed_version_id = Column(Uuid, ForeignKey("timetable_versions.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    approved_by = Column(Uuid, ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True)
    unavailable_teacher_ids = Column(JSON, nullable=False, default=list)
    unavailable_days = Column(JSON, nullable=False, default=list)
    start_date = Column(Date, nullable=True)
    reason = Column(Text, nullable=True)
    impacted_session_ids = Column(JSON, nullable=False, default=list)
    resolution_plan = Column(JSON, nullable=False, default=dict)
    status = Column(String(32), nullable=False, default="pending_review")  # 'pending_review' | 'approved_published' | 'rejected'
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending_review', 'approved_published', 'rejected')",
            name="chk_absence_proposal_status",
        ),
    )

    department = relationship("Department")
    source_version = relationship("TimetableVersion", foreign_keys=[source_version_id])
    proposed_version = relationship("TimetableVersion", foreign_keys=[proposed_version_id])


class UserNotification(Base):
    """Targeted notifications for affected teachers, students, and coordinators."""
    __tablename__ = "user_notifications"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    department_id = Column(Uuid, ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True)
    notification_type = Column(String(48), nullable=False)
    title = Column(String(200), nullable=False)
    message = Column(Text, nullable=False)
    related_entity_type = Column(String(64), nullable=True)
    related_entity_id = Column(Uuid, nullable=True)
    is_read = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("idx_user_notif_user_read", "user_id", "is_read", "created_at"),
    )

    user = relationship("UserAccount")
    department = relationship("Department")
