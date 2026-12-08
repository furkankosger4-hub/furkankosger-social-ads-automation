"""Bildirim servisi: onay talepleri, karar güncellemeleri, uyarılar, raporlar.

- Kanal yapılandırılmamışsa ``LogNotifier`` kullanılır (mesaj loglanır ve bellekte tutulur);
  böylece DRY_RUN geliştirmede de akış uçtan uca çalışır.
- Bildirimler harcama yaratmadığı için DRY_RUN'da da gerçek kanallara gider; metin başında
  "[DRY_RUN]" etiketi bulunur.
- Bir kanalın hatası diğerlerini engellemez; her gönderim audit'lenir.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import ActorType, ApprovalStatus, AuditOutcome
from app.db.models import ApprovalRequest
from app.notifications.base import Notifier, OutgoingMessage, SentRef, Severity, approval_buttons
from app.safety.audit import record_audit

log = logging.getLogger(__name__)
RISK_ICON = {"low": "🟢", "medium": "🟡", "high": "🔴", "critical": "⛔"}
STATUS_TEXT = {
    ApprovalStatus.APPROVED: "✅ Onaylandı", ApprovalStatus.EXECUTED: "✅ Onaylandı ve yürütüldü",
    ApprovalStatus.EDITED: "✏️ Düzenlenerek onaylandı", ApprovalStatus.REJECTED: "❌ Reddedildi",
    ApprovalStatus.EXPIRED: "⌛ Süresi doldu (yürütülmedi)",
    ApprovalStatus.EXECUTION_FAILED: "⚠️ Onaylandı ama yürütülemedi",
}
SEND_ERRORS = (PlatformError, OSError, smtplib.SMTPException, ValueError)


class LogNotifier:
    channel = "log"
    supports_buttons = True

    def __init__(self) -> None:
        self.sent: list[OutgoingMessage] = []
        self.updates: list[tuple[list[dict[str, Any]], str]] = []

    def send(self, msg: OutgoingMessage) -> SentRef:
        self.sent.append(msg)
        log.info("[bildirim] %s\n%s", msg.title, msg.text)
        return SentRef(self.channel, [{"index": len(self.sent) - 1}])

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        self.updates.append((refs, text))
        log.info("[bildirim güncellendi] %s", text)


def build_notifiers(settings: Settings) -> dict[str, Notifier]:
    """Yapılandırılmış kanalları kurar; hiçbiri yoksa LogNotifier."""
    from app.notifications.email import EmailNotifier
    from app.notifications.slack import SlackNotifier
    from app.notifications.telegram import TelegramNotifier
    from app.notifications.whatsapp import WhatsAppNotifier

    out: dict[str, Notifier] = {}
    for name, cls in (("telegram", TelegramNotifier), ("slack", SlackNotifier), ("email", EmailNotifier),
                      ("whatsapp", WhatsAppNotifier)):
        try:
            out[name] = cls(settings)
        except ValueError:
            continue
    if not any(n.supports_buttons for n in out.values()):
        out["log"] = LogNotifier()
    return out


class NotificationService:
    def __init__(self, session: Session, settings: Settings, notifiers: dict[str, Notifier],
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.notifiers = notifiers
        self.now = now

    def _prefix(self, text: str) -> str:
        return f"[DRY_RUN] {text}" if self.settings.dry_run else text

    def _send(self, channels: list[str], msg: OutgoingMessage, kind: str, entity: Any = None) -> dict[str, Any]:
        sent: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for name in channels:
            n = self.notifiers.get(name)
            if n is None:
                continue
            try:
                sent[name] = n.send(msg).refs
            except SEND_ERRORS as exc:
                errors[name] = str(exc)
                log.warning("Bildirim gönderilemedi (%s): %s", name, exc)
        record_audit(
            self.session, actor_type=ActorType.SYSTEM, actor_id="notifier", action=f"notification.{kind}",
            outcome=AuditOutcome.FAILURE if errors and not sent else AuditOutcome.SUCCESS,
            dry_run=self.settings.dry_run, reason=f"{kind} bildirimi: {msg.title or msg.text[:60]}",
            inputs={"channels": list(sent), "severity": msg.severity}, error="; ".join(f"{k}: {v}" for k, v in
                                                                                  errors.items()) or None,
            entity_type="approval" if isinstance(entity, ApprovalRequest) else None,
            entity_id=getattr(entity, "id", None),
            approval_id=entity.id if isinstance(entity, ApprovalRequest) else None,
        )
        return sent

    # --- onaylar ------------------------------------------------------------
    def approval_message(self, req: ApprovalRequest) -> OutgoingMessage:
        tz = self.settings.tz
        lines = [req.summary, "",
                 f"Risk: {RISK_ICON.get(req.risk_level.value, '')} {req.risk_level.value} · Tür: {req.action_type.value}",
                 f"Son karar zamanı: {req.expires_at.astimezone(tz):%d.%m.%Y %H:%M} (sessizlik onay sayılmaz)",
                 f"Talep: {req.id}"]
        if req.estimated_daily_spend_delta:
            lines.insert(2, f"Günlük harcama etkisi: +{req.estimated_daily_spend_delta} {self.settings.currency}")
        if self.settings.dashboard_base_url:
            lines.append(f"Panel: {self.settings.dashboard_base_url.rstrip('/')}/approvals")
        return OutgoingMessage(text="\n".join(lines), title=self._prefix(f"Onay gerekiyor: {req.title}"),
                               buttons=approval_buttons(str(req.id)),
                               severity="warning" if req.risk_level.value in ("high", "critical") else "info")

    def announce_pending(self, limit: int = 50) -> int:
        """Henüz duyurulmamış bekleyen onay taleplerini butonlu kanallara gönderir."""
        reqs = self.session.execute(
            select(ApprovalRequest).where(ApprovalRequest.status == ApprovalStatus.PENDING,
                                          ApprovalRequest.expires_at > self.now())
            .order_by(ApprovalRequest.created_at).limit(limit).with_for_update(skip_locked=True)).scalars().all()
        channels = [k for k, n in self.notifiers.items() if n.supports_buttons]
        n = 0
        for req in reqs:
            if (req.notification_refs or {}).get("channels"):
                continue
            sent = self._send(channels, self.approval_message(req), "approval_sent", req)
            if sent:
                req.notification_refs = {"channels": sent, "sent_at": self.now().isoformat()}
                n += 1
        self.session.flush()
        return n

    def close_decided(self, limit: int = 100) -> int:
        """Karara bağlanmış (veya süresi dolmuş) talepleri mesajlarda günceller; düğmeler kalkar."""
        reqs = self.session.execute(
            select(ApprovalRequest).where(ApprovalRequest.status != ApprovalStatus.PENDING,
                                          ApprovalRequest.notification_refs["channels"].is_not(None),
                                          ApprovalRequest.notification_refs["closed"].is_(None))
            .limit(limit).with_for_update(skip_locked=True)).scalars().all()
        for req in reqs:
            self.update_decision(req)
        return len(reqs)

    def update_decision(self, req: ApprovalRequest) -> None:
        refs = dict(req.notification_refs or {})
        if not refs.get("channels") or refs.get("closed"):
            return
        status = STATUS_TEXT.get(req.status, req.status.value)
        who = f" — {req.decided_by} ({req.decision_channel})" if req.decided_by else ""
        extra = ""
        if req.status == ApprovalStatus.EXECUTION_FAILED and req.execution_result:
            extra = f"\nHata: {req.execution_result.get('error')}"
        text = self._prefix(f"{status}{who}: {req.title}{extra}")
        for name, channel_refs in refs["channels"].items():
            n = self.notifiers.get(name)
            if n is None:
                continue
            try:
                n.update(channel_refs, text)
            except SEND_ERRORS as exc:
                log.warning("Bildirim güncellenemedi (%s): %s", name, exc)
        refs["closed"] = self.now().isoformat()
        req.notification_refs = refs
        flag_modified(req, "notification_refs")
        self.session.flush()

    # --- uyarı / rapor --------------------------------------------------------
    def alert(self, title: str, text: str, severity: Severity = "warning", *, escalation: bool = False,
              entity: Any = None) -> dict[str, Any]:
        channels = [c for c in ("telegram", "slack", "log") if c in self.notifiers]
        if escalation or severity == "critical":
            channels += [c for c in ("whatsapp", "email") if c in self.notifiers]
        icon = {"info": "ℹ️", "warning": "⚠️", "critical": "🚨"}[severity]
        return self._send(channels, OutgoingMessage(text=text, title=self._prefix(f"{icon} {title}"),
                                                    severity=severity), "escalation" if escalation else "alert",
                          entity)

    def report(self, title: str, text: str) -> dict[str, Any]:
        channels = [c for c in ("telegram", "slack", "email", "log") if c in self.notifiers]
        return self._send(channels, OutgoingMessage(text=text, title=self._prefix(title)), "report")


__all__ = ["LogNotifier", "NotificationService", "build_notifiers"]
