import logging
import time
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import CALENDAR_WRITE_INTENTS, GMAIL_WRITE_INTENTS
from app.core.logging_context import current_correlation_id
from app.database.models import Conversation, User, WorkflowExecution
from app.mcp.client import MCPGateway

log = logging.getLogger(__name__)


def _owned_workflow(db: Session, user: User, execution_id: uuid.UUID) -> WorkflowExecution:
    execution = db.scalar(select(WorkflowExecution).where(
        WorkflowExecution.id == execution_id, WorkflowExecution.user_id == user.id
    ))
    if execution is None:
        raise ValueError("workflow not found")
    return execution


def propose(db: Session, user: User, *, conversation_id: uuid.UUID, service: str, intent: str,
            request: dict[str, Any], idempotency_key: str) -> WorkflowExecution:
    if service == "gmail" and intent not in GMAIL_WRITE_INTENTS:
        raise ValueError("unsupported Gmail action")
    if service == "calendar" and intent not in CALENDAR_WRITE_INTENTS:
        raise ValueError("unsupported Calendar action")
    conversation = db.scalar(select(Conversation).where(
        Conversation.id == conversation_id, Conversation.user_id == user.id
    ))
    if conversation is None:
        raise ValueError("conversation not found")
    existing = db.scalar(select(WorkflowExecution).where(
        WorkflowExecution.user_id == user.id, WorkflowExecution.idempotency_key == idempotency_key
    ))
    if existing is not None:
        log.info("approval request reused request_id=%s workflow_id=%s status=%s",
                 current_correlation_id(), existing.id, existing.status)
        return existing
    execution = WorkflowExecution(
        user_id=user.id, conversation_id=conversation_id, service=service, intent=intent,
        idempotency_key=idempotency_key, request=request, status="awaiting_approval"
    )
    db.add(execution)
    db.commit()
    db.refresh(execution)
    log.info("approval requested request_id=%s workflow_id=%s service=%s intent=%s",
             current_correlation_id(), execution.id, service, intent)
    return execution


def reject(db: Session, user: User, execution_id: uuid.UUID) -> WorkflowExecution:
    execution = _owned_workflow(db, user, execution_id)
    if execution.status != "awaiting_approval":
        raise ValueError("workflow is no longer awaiting approval")
    execution.status = "rejected"
    db.commit()
    db.refresh(execution)
    log.info("approval outcome request_id=%s workflow_id=%s status=rejected",
             current_correlation_id(), execution.id)
    return execution


def _iso(value: str | None) -> str | None:
    return datetime.fromisoformat(value).isoformat() if value else None


def execute(db: Session, user: User, execution_id: uuid.UUID, *, gateway: MCPGateway) -> WorkflowExecution:
    started = time.perf_counter()
    execution = _owned_workflow(db, user, execution_id)
    if execution.status != "awaiting_approval":
        raise ValueError("workflow is no longer awaiting approval")
    execution.status = "running"
    db.commit()
    log.info("workflow execution started request_id=%s workflow_id=%s service=%s intent=%s",
             current_correlation_id(), execution.id, execution.service, execution.intent)
    payload = execution.request or {}
    try:
        if execution.service == "gmail":
            if execution.intent == "send_email":
                value = gateway.call_tool("gmail", "send_email", {
                    "to": payload["to"], "subject": payload.get("subject", ""), "body": payload["body"],
                    "cc": payload.get("cc"), "bcc": payload.get("bcc"),
                })
            elif execution.intent == "create_draft":
                value = gateway.call_tool("gmail", "create_draft", {
                    "to": payload["to"], "subject": payload.get("subject", ""), "body": payload["body"],
                    "thread_id": payload.get("thread_id"),
                })
            else:
                value = gateway.call_tool("gmail", "reply_email", {
                    "body": payload["body"], "message_id": payload.get("message_id"),
                    "thread_id": payload.get("thread_id"),
                })
        else:
            if execution.intent == "create_event":
                value = gateway.call_tool("calendar", "create_event", {
                    "title": payload["title"], "start": _iso(payload["start"]), "end": _iso(payload.get("end")),
                    "duration_minutes": payload.get("duration_minutes", 60), "attendees": payload.get("attendees"),
                    "description": payload.get("description"), "location": payload.get("location"),
                    "idempotency_key": str(execution.id),
                })
            elif execution.intent == "reschedule_event":
                value = gateway.call_tool("calendar", "update_event", {
                    "event_id": payload["event_id"], "new_start": _iso(payload["new_start"]),
                    "new_end": _iso(payload.get("new_end")),
                })
            else:
                value = gateway.call_tool("calendar", "delete_event", {"event_id": payload["event_id"]})
        execution.status = "succeeded"
        execution.result = {"value": value}
        execution.error = None
    except Exception as exc:  # noqa: BLE001
        execution.status = "failed"
        execution.error = str(exc)
        execution.result = None
        log.error("workflow execution failed request_id=%s workflow_id=%s service=%s intent=%s "
                  "exception_type=%s duration_ms=%d", current_correlation_id(), execution.id,
                  execution.service, execution.intent, type(exc).__name__,
                  round((time.perf_counter() - started) * 1000))
    db.commit()
    db.refresh(execution)
    if execution.status == "succeeded":
        log.info("approval outcome request_id=%s workflow_id=%s status=succeeded duration_ms=%d",
                 current_correlation_id(), execution.id, round((time.perf_counter() - started) * 1000))
    return execution
