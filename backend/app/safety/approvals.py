"""İnsan onayı (Human-in-the-Loop) kuyruğu.

Kanal bağımsızdır: Telegram, Slack ve dashboard (Aşama 4-5) aynı ``decide``
metodunu çağırır. Yetkilendirme (kimin onaylayabileceği) kanal katmanında yapılır;
servis yalnızca doğrulanmış ``actor`` kimliğini kaydeder.

Kurallar:
- Bir talep yalnızca bir kez karara bağlanır (satır kilidi + durum kontrolü).
- Süresi dolan talep yürütülmez; sessizlik onay sayılmaz.
- "Düzenle" = düzenlenmiş payload ile onay; düzenleme işleyicinin doğrulamasından
  (ör. uyumluluk denetimi) geçmezse talep değişmeden beklemede kalır.
- Her adım audit_logs'a yazılır.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import ActorType, ApprovalActionType, ApprovalStatus, AuditOutcome, RiskLevel
from app.db.models import ApprovalRequest
from app.safety.audit import record_audit, to_jsonable

log = logging.getLogger(__name__)

Decision = Literal["approve", "edit", "reject"]
Channel = Literal["telegram", "slack", "dashboard", "system"]


class ApprovalError(Exception):
    """Onay kuyruğu hatalarının temel sınıfı."""


class ApprovalNotFoundError(ApprovalError):
    """Onay talebi bulunamadı."""


class ApprovalAlreadyDecidedError(ApprovalError):
    """Talep zaten karara bağlanmış."""


class ApprovalExpiredError(ApprovalError):
    """Talebin süresi dolmuş; aksiyon yürütülmez."""


class ApprovalEditRejectedError(ApprovalError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details or {}


class ApprovalHandler(Protocol):
    """Bir aksiyon tipinin onay/ret sonrası ne yapacağını tanımlar."""

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        """Düzenlenmiş payload'ı doğrular/normalleştirir; geçersizse ApprovalEditRejectedError."""
        ...

    def on_approved(
        self, session: Session, request: ApprovalRequest, payload: dict[str, Any], actor: str
    ) -> dict[str, Any]:
        """Onaylanan aksiyonu yürütür; yürütme sonucunu döndürür."""
        ...

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None: ...


@dataclass
class SubmitResult:
    request: ApprovalRequest
    created: bool


class ApprovalService:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        handlers: dict[ApprovalActionType, ApprovalHandler] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.session = session
        self.settings = settings
        self.handlers = dict(handlers or {})
        self.now = now

    def register(self, action_type: ApprovalActionType, handler: ApprovalHandler) -> None:
        self.handlers[action_type] = handler

    # ------------------------------------------------------------------
    def submit(
        self,
        *,
        action_type: ApprovalActionType,
        risk_level: RiskLevel,
        title: str,
        summary: str,
        target_type: str,
        target_id: uuid.UUID | None,
        payload: dict[str, Any],
        requested_by: str,
        idempotency_key: str,
        rationale: dict[str, Any] | None = None,
        estimated_daily_spend_delta: Decimal | None = None,
        ttl_hours: int | None = None,
        correlation_id: uuid.UUID | None = None,
    ) -> SubmitResult:
        existing = self.session.execute(
            select(ApprovalRequest).where(ApprovalRequest.idempotency_key == idempotency_key)
        ).scalar_one_or_none()
        if existing is not None:
            return SubmitResult(existing, created=False)

        ttl = ttl_hours or self.settings.approval_default_ttl_hours
        req = ApprovalRequest(
            action_type=action_type,
            risk_level=risk_level,
            title=title[:255],
            summary=summary,
            target_type=target_type,
            target_id=target_id,
            payload=to_jsonable(payload),
            rationale=to_jsonable(rationale or {}),
            estimated_daily_spend_delta=estimated_daily_spend_delta,
            requested_by=requested_by,
            expires_at=self.now() + timedelta(hours=ttl),
            idempotency_key=idempotency_key,
            dry_run=self.settings.dry_run,
        )
        self.session.add(req)
        self.session.flush()
        record_audit(
            self.session, actor_type=ActorType.AGENT, actor_id=requested_by, action="approval.requested",
            outcome=AuditOutcome.QUEUED_FOR_APPROVAL, dry_run=self.settings.dry_run,
            reason=f"{action_type.value} insan onayı gerektiriyor", inputs={"title": title, "risk": risk_level.value},
            entity_type=target_type, entity_id=target_id, approval_id=req.id, correlation_id=correlation_id,
        )
        return SubmitResult(req, created=True)

    # ------------------------------------------------------------------
    def decide(
        self,
        approval_id: uuid.UUID,
        decision: Decision,
        *,
        actor: str,
        channel: Channel,
        note: str | None = None,
        edited_payload: dict[str, Any] | None = None,
    ) -> ApprovalRequest:
        req = self.session.execute(
            select(ApprovalRequest).where(ApprovalRequest.id == approval_id).with_for_update()
        ).scalar_one_or_none()
        if req is None:
            raise ApprovalNotFoundError(str(approval_id))
        if req.status != ApprovalStatus.PENDING:
            raise ApprovalAlreadyDecidedError(f"Talep zaten '{req.status.value}' durumunda.")
        now = self.now()
        if req.expires_at <= now:
            self._expire(req)
            raise ApprovalExpiredError("Onay talebinin süresi dolmuş; aksiyon yürütülmedi.")

        handler = self.handlers.get(req.action_type)
        payload = dict(req.payload)
        if decision == "edit":
            if not edited_payload:
                raise ApprovalEditRejectedError("Düzenleme için edited_payload gerekli.")
            if handler is None:
                raise ApprovalEditRejectedError(f"{req.action_type.value} için düzenleme desteklenmiyor.")
            payload = handler.validate_edit(self.session, req, edited_payload)
            req.edited_payload = to_jsonable(payload)

        req.status = {"approve": ApprovalStatus.APPROVED, "edit": ApprovalStatus.EDITED,
                      "reject": ApprovalStatus.REJECTED}[decision]
        req.decided_by = actor
        req.decided_at = now
        req.decision_channel = channel
        req.decision_note = note
        self.session.flush()
        record_audit(
            self.session, actor_type=ActorType.HUMAN, actor_id=actor, action=f"approval.{decision}",
            outcome=AuditOutcome.SUCCESS, dry_run=req.dry_run,
            reason=note or f"İnsan kararı: {decision}",
            inputs={"channel": channel, "action_type": req.action_type.value},
            entity_type=req.target_type, entity_id=req.target_id, approval_id=req.id,
        )

        if decision == "reject":
            if handler is not None:
                handler.on_rejected(self.session, req, actor, note)
            return req

        if handler is None:
            # Yürütücüsü sonraki aşamalarda kaydedilecek aksiyonlar APPROVED/EDITED olarak bekler.
            return req
        self._execute(req, handler, payload, actor, decision)
        return req

    def _execute(
        self, req: ApprovalRequest, handler: ApprovalHandler, payload: dict[str, Any], actor: str, decision: str
    ) -> None:
        savepoint = self.session.begin_nested()
        try:
            result = handler.on_approved(self.session, req, payload, actor)
            savepoint.commit()
        except Exception as exc:  # işleyici hatası talebi tutarsız bırakmamalı
            savepoint.rollback()
            log.exception("approval.execute failed id=%s", req.id)
            req.status = ApprovalStatus.EXECUTION_FAILED
            req.execution_result = {"decision": decision, "error": f"{type(exc).__name__}: {exc}"}
            self.session.flush()
            record_audit(
                self.session, actor_type=ActorType.SYSTEM, actor_id="approval_executor",
                action=f"approval.execute.{req.action_type.value}", outcome=AuditOutcome.FAILURE,
                dry_run=req.dry_run, reason="Onaylanan aksiyon yürütülemedi", error=str(exc),
                entity_type=req.target_type, entity_id=req.target_id, approval_id=req.id,
            )
            return
        req.status = ApprovalStatus.EXECUTED
        req.executed_at = self.now()
        req.execution_result = to_jsonable({"decision": decision, **result})
        self.session.flush()
        record_audit(
            self.session, actor_type=ActorType.SYSTEM, actor_id="approval_executor",
            action=f"approval.execute.{req.action_type.value}",
            outcome=AuditOutcome.SIMULATED if req.dry_run else AuditOutcome.SUCCESS,
            dry_run=req.dry_run, reason=f"'{actor}' onayıyla yürütüldü", response=result,
            entity_type=req.target_type, entity_id=req.target_id, approval_id=req.id,
        )

    # ------------------------------------------------------------------
    def _expire(self, req: ApprovalRequest) -> None:
        req.status = ApprovalStatus.EXPIRED
        self.session.flush()
        record_audit(
            self.session, actor_type=ActorType.SYSTEM, actor_id="approval_expirer", action="approval.expired",
            outcome=AuditOutcome.SKIPPED, dry_run=req.dry_run,
            reason="Onay süresi doldu; aksiyon yürütülmedi", inputs={"expires_at": req.expires_at},
            entity_type=req.target_type, entity_id=req.target_id, approval_id=req.id,
        )

    def expire_stale(self) -> int:
        """Süresi geçmiş bekleyen talepleri 'expired' yapar (zamanlanmış görev çağırır)."""
        ids = self.session.execute(
            select(ApprovalRequest.id)
            .where(ApprovalRequest.status == ApprovalStatus.PENDING, ApprovalRequest.expires_at <= self.now())
            .with_for_update(skip_locked=True)
        ).scalars().all()
        for approval_id in ids:
            req = self.session.get(ApprovalRequest, approval_id)
            if req is not None:
                self._expire(req)
        return len(ids)

    def pending(self, limit: int = 100) -> list[ApprovalRequest]:
        return list(self.session.execute(
            select(ApprovalRequest)
            .where(ApprovalRequest.status == ApprovalStatus.PENDING, ApprovalRequest.expires_at > self.now())
            .order_by(ApprovalRequest.created_at)
            .limit(limit)
        ).scalars())


__all__ = [
    "ApprovalAlreadyDecidedError", "ApprovalEditRejectedError", "ApprovalError", "ApprovalExpiredError",
    "ApprovalHandler", "ApprovalNotFoundError", "ApprovalService", "SubmitResult",
]
