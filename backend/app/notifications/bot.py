"""Telegram / Slack onay botu: düğme ve düzenleme yanıtlarını ApprovalService.decide'a çevirir.

Yetki: yalnızca TELEGRAM_APPROVER_USER_IDS / SLACK_APPROVER_USER_IDS içindeki kişiler karar verebilir
(liste boşsa kimse — "fail closed"). Kanal kimliği değil, BASAN KİŞİNİN kimliği denetlenir.
Düzenleme: Telegram'da bot bir "yanıtla" mesajı açar, kişi JSON (veya anahtar=değer) yazar;
Slack'te modal açılır. Düzenlenen payload ilgili işleyicide yeniden doğrulanır (uyumluluk / hard-cap).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import ActorType, ApprovalActionType, AuditOutcome
from app.db.models import ApprovalRequest
from app.notifications.service import NotificationService
from app.notifications.slack import SlackNotifier
from app.notifications.telegram import TelegramNotifier, parse_callback_data
from app.safety.approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalEditRejectedError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalService,
)
from app.safety.audit import record_audit

log = logging.getLogger(__name__)
EDIT_MARKER = "Düzenleme talebi:"
EDIT_HINTS = {
    ApprovalActionType.PUBLISH_CREATIVE: '{"changes": {"headline": "Yeni başlık", "primary_text": "..."}}',
    ApprovalActionType.BUDGET_INCREASE: '{"new_budget": "650"}  veya  new_budget=650',
    ApprovalActionType.LAUNCH_CAMPAIGN: '{"ad_set_budgets": {"<reklam seti id>": "300"}}',
    ApprovalActionType.PUBLISH_ORGANIC_POST: '{"caption": "Yeni metin", "scheduled_at": "2026-12-20T19:30:00+03:00"}',
    ApprovalActionType.SEND_SENSITIVE_REPLY: '{"reply_text": "Yanıt metni"}',
}


@dataclass
class BotResult:
    ok: bool
    message: str


def parse_edit_text(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Geçersiz JSON: {exc.msg}") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON bir nesne olmalı.")
        return data
    # Satır başına bir "anahtar=değer"; değer satır sonuna kadar (boşluk içerebilir).
    pairs = [m.groups() for line in text.splitlines() if (m := re.match(r"\s*(\w+)\s*=\s*(.*?)\s*$", line))]
    if not pairs:
        raise ValueError("Düzenleme JSON nesnesi veya satır başına anahtar=değer biçiminde olmalı.")
    return {k: v.strip('"') for k, v in pairs}


class ApprovalBot:
    def __init__(self, session: Session, settings: Settings, approvals: ApprovalService,
                 notifications: NotificationService) -> None:
        self.session = session
        self.settings = settings
        self.approvals = approvals
        self.notifications = notifications

    # --- ortak -----------------------------------------------------------------
    def _unauthorized(self, channel: str, user: str) -> BotResult:
        record_audit(self.session, actor_type=ActorType.HUMAN, actor_id=f"{channel}:{user}",
                     action="approval.unauthorized_attempt", outcome=AuditOutcome.BLOCKED,
                     dry_run=self.settings.dry_run, reason="Yetkisiz kişi onay düğmesine bastı",
                     inputs={"channel": channel})
        return BotResult(False, "Bu işlem için yetkiniz yok.")

    def decide(self, approval_id: str, action: str, actor: str, channel: str,
               edited: dict[str, Any] | None = None) -> BotResult:
        try:
            aid = uuid.UUID(approval_id)
        except ValueError:
            return BotResult(False, "Geçersiz talep kimliği.")
        decision = {"approve": "approve", "reject": "reject", "edit": "edit"}[action]
        try:
            req = self.approvals.decide(aid, decision, actor=actor, channel=channel,  # type: ignore[arg-type]
                                        edited_payload=edited)
        except ApprovalNotFoundError:
            return BotResult(False, "Talep bulunamadı.")
        except ApprovalAlreadyDecidedError as exc:
            return BotResult(False, str(exc))
        except ApprovalExpiredError as exc:
            self.notifications.close_decided()
            return BotResult(False, str(exc))
        except ApprovalEditRejectedError as exc:
            detail = ""
            if exc.details.get("violations"):
                detail = "\n" + "\n".join(f"• {v.get('code')}: {v.get('message')}" for v in exc.details["violations"])
            return BotResult(False, f"Düzenleme kabul edilmedi: {exc}{detail}\nTalep beklemede kalıyor.")
        self.notifications.update_decision(req)
        return BotResult(True, f"Kaydedildi: {req.status.value}")

    def edit_hint(self, approval_id: str) -> tuple[str, dict[str, Any]]:
        try:
            req = self.session.get(ApprovalRequest, uuid.UUID(approval_id))
        except ValueError:
            req = None
        if req is None:
            return "Talep bulunamadı.", {}
        hint = EDIT_HINTS.get(req.action_type, "{...}")
        p = req.payload or {}
        current: dict[str, Any] = {
            ApprovalActionType.BUDGET_INCREASE: {"new_budget": str(p.get("new_budget", ""))},
            ApprovalActionType.LAUNCH_CAMPAIGN: {"ad_set_budgets": p.get("ad_set_budgets", {})},
            ApprovalActionType.PUBLISH_CREATIVE: {"changes": {}},
            ApprovalActionType.PUBLISH_ORGANIC_POST: {"caption": p.get("caption", "")},
            ApprovalActionType.SEND_SENSITIVE_REPLY: {"reply_text": p.get("reply_text", "")},
        }.get(req.action_type, {})
        return (f"{EDIT_MARKER} {req.id}\n{req.title}\nBu mesajı yanıtlayarak düzenlemeyi gönderin. Örnek:\n{hint}",
                current)

    # --- Telegram --------------------------------------------------------------
    def handle_telegram(self, update: dict[str, Any], tg: TelegramNotifier) -> BotResult:
        allowed = set(self.settings.telegram_approver_user_ids)
        if cq := update.get("callback_query"):
            user = (cq.get("from") or {}).get("id")
            parsed = parse_callback_data(cq.get("data") or "")
            if parsed is None:
                tg.answer_callback(cq["id"], "Bilinmeyen işlem")
                return BotResult(False, "Bilinmeyen işlem")
            if user not in allowed:
                res = self._unauthorized("telegram", str(user))
                tg.answer_callback(cq["id"], res.message)
                return res
            approval_id, action = parsed
            if action == "edit":
                hint, _ = self.edit_hint(approval_id)
                chat_id = ((cq.get("message") or {}).get("chat") or {}).get("id", user)
                tg.reply(chat_id, hint, force_reply=True)
                tg.answer_callback(cq["id"], "Düzenlemeyi yanıt olarak gönderin")
                return BotResult(True, "Düzenleme istendi")
            res = self.decide(approval_id, action, f"telegram:{user}", "telegram")
            tg.answer_callback(cq["id"], res.message)
            return res
        msg = update.get("message") or {}
        replied = (msg.get("reply_to_message") or {}).get("text") or ""
        if EDIT_MARKER not in replied:
            return BotResult(False, "İşlenecek bir şey yok")
        user = (msg.get("from") or {}).get("id")
        chat_id = (msg.get("chat") or {}).get("id", user)
        if user not in allowed:
            res = self._unauthorized("telegram", str(user))
            tg.reply(chat_id, res.message)
            return res
        m = re.search(EDIT_MARKER + r"\s*([0-9a-f-]{36})", replied)
        if not m:
            return BotResult(False, "Talep kimliği bulunamadı")
        try:
            edited = parse_edit_text(msg.get("text") or "")
        except ValueError as exc:
            tg.reply(chat_id, str(exc), reply_to=msg.get("message_id"))
            return BotResult(False, str(exc))
        res = self.decide(m.group(1), "edit", f"telegram:{user}", "telegram", edited)
        tg.reply(chat_id, res.message, reply_to=msg.get("message_id"))
        return res

    # --- Slack -------------------------------------------------------------------
    def handle_slack(self, payload: dict[str, Any], slack: SlackNotifier) -> BotResult:
        user = (payload.get("user") or {}).get("id", "")
        allowed = set(self.settings.slack_approver_user_ids)
        if payload.get("type") == "block_actions":
            action = (payload.get("actions") or [{}])[0]
            kind = str(action.get("action_id", "")).removeprefix("approval_")
            approval_id = str(action.get("value", ""))
            channel = (payload.get("channel") or {}).get("id", "")
            if kind not in ("approve", "edit", "reject"):
                return BotResult(False, "Bilinmeyen işlem")
            if user not in allowed:
                res = self._unauthorized("slack", user)
                if channel:
                    slack.post_ephemeral(channel, user, res.message)
                return res
            if kind == "edit":
                hint, current = self.edit_hint(approval_id)
                slack.open_edit_modal(payload.get("trigger_id", ""), approval_id, hint, current)
                return BotResult(True, "Düzenleme penceresi açıldı")
            res = self.decide(approval_id, kind, f"slack:{user}", "slack")
            if channel and not res.ok:
                slack.post_ephemeral(channel, user, res.message)
            return res
        if payload.get("type") == "view_submission" and (payload.get("view") or {}).get("callback_id") == "approval_edit":
            if user not in allowed:
                return self._unauthorized("slack", user)
            view = payload["view"]
            raw = view["state"]["values"]["payload"]["json"]["value"]
            try:
                edited = parse_edit_text(raw)
            except ValueError as exc:
                return BotResult(False, str(exc))
            return self.decide(view.get("private_metadata", ""), "edit", f"slack:{user}", "slack", edited)
        return BotResult(False, "Desteklenmeyen Slack olayı")


__all__ = ["ApprovalBot", "BotResult", "parse_edit_text"]
