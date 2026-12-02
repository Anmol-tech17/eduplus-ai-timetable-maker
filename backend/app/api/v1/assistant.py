"""
backend/app/api/v1/assistant.py
EduPlus AI Timetable Maker — Unified Role-Aware Persistent AI Assistant API

Endpoints:
- GET  /api/v1/assistant/conversations
- POST /api/v1/assistant/conversations
- GET  /api/v1/assistant/conversations/{conversation_id}/messages
- POST /api/v1/assistant/chat
- POST /api/v1/assistant/actions/{message_id}/confirm
"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.ai.assistant_service import confirm_assistant_action, process_chat_message
from backend.app.ai.provider import get_llm_provider
from backend.app.api.deps import assert_department_access, get_current_user, get_db
from backend.app.models.assistant import AssistantConversation, AssistantMessage
from backend.app.models.security import UserAccount

router = APIRouter(prefix="/assistant", tags=["Persistent AI Assistant"])


class ConversationCreateIn(BaseModel):
    title: str = Field(default="New Assistant Session", min_length=1, max_length=200)
    department_id: Optional[UUID] = None


class ChatTurnIn(BaseModel):
    prompt: str = Field(..., min_length=2, max_length=1500)
    conversation_id: Optional[UUID] = None
    department_id: Optional[UUID] = None


class ActionConfirmIn(BaseModel):
    decision: str = Field(..., pattern="^(accept|reject)$")
    publish_immediately: bool = False


@router.get("/status")
def get_assistant_status(current_user: UserAccount = Depends(get_current_user)):
    provider = get_llm_provider()
    return {
        "role": current_user.role,
        "provider": provider.name,
        "is_available": provider.is_available,
        "model_name": getattr(provider, "model_name", "deterministic-pattern-engine"),
        "persistent_history": True,
    }


@router.get("/conversations")
def list_my_conversations(
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    convs = (
        db.query(AssistantConversation)
        .filter(AssistantConversation.user_id == current_user.id)
        .order_by(AssistantConversation.updated_at.desc())
        .limit(25)
        .all()
    )
    return [
        {
            "id": str(c.id),
            "title": c.title,
            "role": c.role,
            "department_id": str(c.department_id) if c.department_id else None,
            "created_at": c.created_at,
            "updated_at": c.updated_at,
        }
        for c in convs
    ]


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(
    payload: ConversationCreateIn,
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dept_id = payload.department_id or current_user.department_id
    if payload.department_id:
        assert_department_access(current_user, payload.department_id)
    conv = AssistantConversation(
        user_id=current_user.id,
        role=current_user.role,
        department_id=dept_id,
        title=payload.title.strip(),
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return {"id": str(conv.id), "title": conv.title, "role": conv.role, "created_at": conv.created_at}


@router.get("/conversations/{conversation_id}/messages")
def get_conversation_messages(
    conversation_id: UUID,
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conv = db.query(AssistantConversation).filter(AssistantConversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if conv.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access denied: cannot view another user's conversation.")
    msgs = (
        db.query(AssistantMessage)
        .filter(AssistantMessage.conversation_id == conv.id)
        .order_by(AssistantMessage.created_at.asc())
        .all()
    )
    return [
        {
            "id": str(m.id),
            "sender": m.sender,
            "content": m.content,
            "intent": m.intent,
            "structured_payload": m.structured_payload,
            "action_status": m.action_status,
            "created_at": m.created_at,
        }
        for m in msgs
    ]


@router.post("/chat")
def chat_with_assistant(
    payload: ChatTurnIn,
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.department_id:
        assert_department_access(current_user, payload.department_id)
    try:
        return process_chat_message(
            db=db,
            user=current_user,
            prompt=payload.prompt,
            conversation_id=payload.conversation_id,
            department_id=payload.department_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@router.post("/actions/{message_id}/confirm")
def confirm_action(
    message_id: UUID,
    payload: ActionConfirmIn,
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return confirm_assistant_action(
            db=db,
            user=current_user,
            message_id=message_id,
            decision=payload.decision,
            publish_immediately=payload.publish_immediately,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
