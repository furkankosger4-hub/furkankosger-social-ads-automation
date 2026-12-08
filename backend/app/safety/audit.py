"""Yapılandırılmış denetim günlüğü yazıcısı (audit_logs, append-only)."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy.orm import Session

from app.db.enums import ActorType, AuditOutcome
from app.db.models import AuditLog

MASK = "***"
_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|access[_-]?key|client[_-]?secret|signature)",
    re.I,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I)


def to_jsonable(value: Any) -> Any:
    """JSONB'ye yazılabilir hâle getirir (Decimal, UUID, datetime, Enum, pydantic)."""
    if hasattr(value, "model_dump"):
        return to_jsonable(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (uuid.UUID,)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def mask_secrets(value: Any) -> Any:
    """Anahtar adı gizli değer çağrıştıran alanları ve Bearer token'ları maskeler."""
    if isinstance(value, dict):
        return {
            k: (MASK if _SECRET_KEY_RE.search(str(k)) and v not in (None, "") else mask_secrets(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [mask_secrets(v) for v in value]
    if isinstance(value, str):
        return _BEARER_RE.sub(r"\1" + MASK, value)
    return value


def record_audit(
    session: Session,
    *,
    actor_type: ActorType,
    actor_id: str,
    action: str,
    outcome: AuditOutcome,
    dry_run: bool,
    reason: str,
    inputs: dict[str, Any] | None = None,
    extra_decision: dict[str, Any] | None = None,
    entity_type: str | None = None,
    entity_id: str | uuid.UUID | None = None,
    platform: str | None = None,
    request: dict[str, Any] | None = None,
    response: dict[str, Any] | None = None,
    error: str | None = None,
    correlation_id: uuid.UUID | None = None,
    rule_id: uuid.UUID | None = None,
    approval_id: uuid.UUID | None = None,
) -> AuditLog:
    decision: dict[str, Any] = {"reason": reason}
    if inputs:
        decision["inputs"] = inputs
    if extra_decision:
        decision.update(extra_decision)
    entry = AuditLog(
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        outcome=outcome,
        dry_run=dry_run,
        decision=mask_secrets(to_jsonable(decision)),
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        platform=platform,
        request=mask_secrets(to_jsonable(request)) if request is not None else None,
        response=mask_secrets(to_jsonable(response)) if response is not None else None,
        error=error,
        correlation_id=correlation_id,
        rule_id=rule_id,
        approval_id=approval_id,
    )
    session.add(entry)
    session.flush()
    return entry
