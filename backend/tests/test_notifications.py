"""Bildirim kanalları (Telegram/Slack/WhatsApp/E-posta), bildirim servisi ve onay botu."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import ApprovalActionType, ApprovalStatus, AuditOutcome, RiskLevel
from app.db.models import ApprovalRequest, AuditLog
from app.notifications.base import OutgoingMessage, approval_buttons, chunk
from app.notifications.bot import ApprovalBot, parse_edit_text
from app.notifications.email import EmailNotifier
from app.notifications.service import LogNotifier, NotificationService, build_notifiers
from app.notifications.slack import SlackNotifier, verify_slack_signature
from app.notifications.telegram import TelegramNotifier, parse_callback_data
from app.notifications.whatsapp import WhatsAppNotifier
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService


class Recorder:
    """httpx.MockTransport için istek kaydedici; yanıtlar sırayla verilir (son yanıt tekrarlanır)."""

    def __init__(self, *responses: tuple[int, Any]) -> None:
        self.responses = list(responses) or [(200, {"ok": True, "result": {"message_id": 1}})]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return httpx.Response(status, json=body)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def tg_settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, telegram_bot_token="123:abc", telegram_approver_chat_ids=[11, 22],
                    telegram_approver_user_ids=[501], **kw)


def slack_settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, slack_bot_token="xoxb-test", slack_approval_channel_id="C1",
                    slack_signing_secret="sssecret", slack_approver_user_ids=["U1"], **kw)


# --- saf yardımcılar -------------------------------------------------------------------------
def test_chunk_and_buttons() -> None:
    text = "satır\n" * 2000
    parts = chunk(text, 4000)
    assert all(len(p) <= 4000 for p in parts) and "".join(parts).replace("\n", "") == text.replace("\n", "")
    assert [b.action for b in approval_buttons("x")] == ["approve", "edit", "reject"]
    assert parse_callback_data("ap:abc:approve") == ("abc", "approve")
    assert parse_callback_data("ap:abc:delete") is None and parse_callback_data("x") is None


def test_parse_edit_text() -> None:
    assert parse_edit_text('{"new_budget": "600"}') == {"new_budget": "600"}
    assert parse_edit_text("caption=Yeni metin\nscheduled_at=2026-12-11T10:00:00+03:00") == {
        "caption": "Yeni metin", "scheduled_at": "2026-12-11T10:00:00+03:00"}
    with pytest.raises(ValueError):
        parse_edit_text("{bozuk json")


# --- kanallar --------------------------------------------------------------------------------
def test_telegram_send_to_each_chat_with_keyboard_on_last_chunk() -> None:
    rec = Recorder()
    tg = TelegramNotifier(tg_settings(), transport=rec.transport, sleep=lambda _s: None)
    ref = tg.send(OutgoingMessage(text="x" * 5000, title="Onay", buttons=approval_buttons("A1")))
    bodies = rec.bodies()
    assert len(bodies) == 4  # 2 sohbet × 2 parça
    assert {b["chat_id"] for b in bodies} == {11, 22}
    assert "reply_markup" not in bodies[0] and bodies[1]["reply_markup"]["inline_keyboard"][0][0][
        "callback_data"] == "ap:A1:approve"
    assert "parse_mode" not in bodies[0]  # düz metin: kullanıcı içeriği biçimlendirme enjekte edemez
    assert rec.requests[0].url.path == "/bot123:abc/sendMessage"
    assert ref.refs == [{"chat_id": 11, "message_id": 1}, {"chat_id": 22, "message_id": 1}]
    tg.update(ref.refs, "Onaylandı")
    assert rec.requests[-1].url.path.endswith("/editMessageText")


def test_telegram_retries_on_429_then_raises_on_400() -> None:
    rec = Recorder((429, {"ok": False, "error_code": 429, "description": "Too Many Requests",
                          "parameters": {"retry_after": 1}}),
                   (200, {"ok": True, "result": {"message_id": 9}}))
    sleeps: list[float] = []
    tg = TelegramNotifier(tg_settings(), transport=rec.transport, sleep=sleeps.append)
    tg.call("sendMessage", chat_id=1, text="x")
    assert len(rec.requests) == 2 and sleeps
    bad = Recorder((400, {"ok": False, "error_code": 400, "description": "chat not found"}))
    tg2 = TelegramNotifier(tg_settings(), transport=bad.transport, sleep=lambda _s: None)
    with pytest.raises(Exception, match="chat not found"):
        tg2.call("sendMessage", chat_id=1, text="x")
    assert len(bad.requests) == 1


def test_telegram_requires_token() -> None:
    with pytest.raises(ValueError):
        TelegramNotifier(Settings(_env_file=None))


def test_slack_blocks_are_plain_text_and_buttons_carry_id() -> None:
    rec = Recorder((200, {"ok": True, "ts": "1.2", "channel": "C1"}))
    sl = SlackNotifier(slack_settings(), transport=rec.transport, sleep=lambda _s: None)
    ref = sl.send(OutgoingMessage(text="<!channel> *kalın*", title="Onay", buttons=approval_buttons("A1")))
    body = rec.bodies()[0]
    assert rec.requests[0].headers["Authorization"] == "Bearer xoxb-test"
    sections = [b for b in body["blocks"] if b["type"] == "section"]
    assert sections[0]["text"]["type"] == "plain_text"
    actions = body["blocks"][-1]["elements"]
    assert [a["action_id"] for a in actions] == ["approval_approve", "approval_edit", "approval_reject"]
    assert all(a["value"] == "A1" for a in actions)
    assert ref.refs == [{"channel": "C1", "ts": "1.2"}]
    err = Recorder((200, {"ok": False, "error": "channel_not_found"}))
    with pytest.raises(Exception, match="channel_not_found"):
        SlackNotifier(slack_settings(), transport=err.transport, sleep=lambda _s: None).send(OutgoingMessage("x"))


def test_slack_signature_verification() -> None:
    body = b"payload=%7B%7D"
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(b"sssecret", b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    assert verify_slack_signature("sssecret", ts, body, sig)
    assert not verify_slack_signature("sssecret", ts, body + b"x", sig)
    assert not verify_slack_signature("sssecret", str(int(time.time()) - 600), body, sig)  # tekrar oynatma
    assert not verify_slack_signature("", ts, body, sig)


def test_whatsapp_sends_template_per_recipient() -> None:
    rec = Recorder((200, {"messages": [{"id": "wamid.1"}]}))
    s = Settings(_env_file=None, whatsapp_phone_number_id="PN1", whatsapp_access_token="tok",
                 whatsapp_escalation_recipients=["905551112233", "905554445566"])
    ref = WhatsAppNotifier(s, transport=rec.transport, sleep=lambda _s: None).send(
        OutgoingMessage(text="satır1\nsatır2", title="Eskalasyon"))
    bodies = rec.bodies()
    assert rec.requests[0].url.path.endswith("/PN1/messages") and len(bodies) == 2
    tpl = bodies[0]["template"]
    assert tpl["name"] == "escalation_alert" and tpl["language"]["code"] == "tr"
    assert "\n" not in tpl["components"][0]["parameters"][0]["text"]
    assert ref.refs[0] == {"to": "905551112233", "id": "wamid.1"}


def test_email_uses_starttls_and_login() -> None:
    calls: list[str] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            calls.append(f"connect {host}:{port}")

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *a: Any) -> None:
            calls.append("quit")

        def starttls(self, context: Any) -> None:
            calls.append("starttls")

        def login(self, u: str, p: str) -> None:
            calls.append(f"login {u}")

        def send_message(self, m: Any) -> None:
            calls.append(f"send {m['To']} {m['Subject']}")

    s = Settings(_env_file=None, smtp_host="smtp.example.com", smtp_port=587, smtp_username="bot",
                 smtp_password="pw", report_email_from="bot@example.com", report_email_to=["a@example.com"])
    EmailNotifier(s, smtp_factory=FakeSMTP).send(OutgoingMessage(text="gövde", title="Günlük rapor"))
    assert calls == ["connect smtp.example.com:587", "starttls", "login bot", "send a@example.com Günlük rapor",
                     "quit"]


def test_build_notifiers_falls_back_to_log() -> None:
    assert list(build_notifiers(Settings(_env_file=None))) == ["log"]
    assert set(build_notifiers(tg_settings())) == {"telegram"}


# --- servis + bot (PostgreSQL) -----------------------------------------------------------------
class FakeTelegram(TelegramNotifier):
    def __init__(self) -> None:
        self.sent: list[OutgoingMessage] = []
        self.updates: list[tuple[list[dict[str, Any]], str]] = []
        self.answers: list[str] = []
        self.replies: list[dict[str, Any]] = []

    def send(self, msg: OutgoingMessage) -> Any:
        self.sent.append(msg)
        from app.notifications.base import SentRef
        return SentRef("telegram", [{"chat_id": 11, "message_id": len(self.sent)}])

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        self.updates.append((refs, text))

    def answer_callback(self, callback_id: str, text: str) -> None:
        self.answers.append(text)

    def reply(self, chat_id: int, text: str, *, force_reply: bool = False, reply_to: int | None = None) -> None:
        self.replies.append({"chat_id": chat_id, "text": text, "force_reply": force_reply})


class BudgetHandler:
    """Test işleyicisi: new_budget düzenlenebilir, 1000 üstü reddedilir."""

    def __init__(self) -> None:
        self.executed: list[dict[str, Any]] = []

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        if float(edited.get("new_budget", 0)) > 1000:
            raise ApprovalEditRejectedError("Tavan aşımı", {"violations": [{"code": "cap", "message": "çok"}]})
        return {**request.payload, **edited}

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        self.executed.append(payload)
        return {"ok": True}

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        self.executed.append({"rejected": True})


@pytest.fixture
def env(db: Session) -> dict[str, Any]:
    settings = tg_settings(slack_bot_token="xoxb", slack_approval_channel_id="C1", slack_approver_user_ids=["U1"])
    approvals = ApprovalService(db, settings)
    handler = BudgetHandler()
    approvals.register(ApprovalActionType.BUDGET_INCREASE, handler)
    tg = FakeTelegram()
    log_n = LogNotifier()
    notifications = NotificationService(db, settings, {"telegram": tg, "log": log_n})
    bot = ApprovalBot(db, settings, approvals, notifications)
    req = approvals.submit(action_type=ApprovalActionType.BUDGET_INCREASE, risk_level=RiskLevel.MEDIUM,
                           title="Bütçe artışı: Set A", summary="500 → 600", target_type="ad_set",
                           target_id=uuid.uuid4(), payload={"new_budget": "600"}, requested_by="test",
                           idempotency_key=f"t:{uuid.uuid4()}").request
    return {"settings": settings, "approvals": approvals, "handler": handler, "tg": tg, "log": log_n,
            "notifications": notifications, "bot": bot, "req": req, "db": db}


def cb(user: int, approval_id: Any, action: str) -> dict[str, Any]:
    return {"callback_query": {"id": "cq1", "from": {"id": user}, "data": f"ap:{approval_id}:{action}",
                               "message": {"chat": {"id": 11}}}}


def test_announce_once_and_close_after_decision(env: dict[str, Any]) -> None:
    n: NotificationService = env["notifications"]
    assert n.announce_pending() == 1
    assert n.announce_pending() == 0  # ikinci kez gönderilmez
    msg = env["tg"].sent[0]
    assert "Onay gerekiyor" in (msg.title or "") and "[DRY_RUN]" in (msg.title or "")
    assert "sessizlik onay sayılmaz" in msg.text and [b.action for b in msg.buttons] == ["approve", "edit", "reject"]
    res = env["bot"].handle_telegram(cb(501, env["req"].id, "approve"), env["tg"])
    assert res.ok and env["handler"].executed == [{"new_budget": "600"}]
    assert env["tg"].updates and "Onaylandı" in env["tg"].updates[0][1] or "onay" in env["tg"].updates[0][1].lower()
    assert env["req"].notification_refs.get("closed")
    assert n.close_decided() == 0


def test_bot_rejects_unauthorized_user_and_audits(env: dict[str, Any]) -> None:
    res = env["bot"].handle_telegram(cb(999, env["req"].id, "approve"), env["tg"])
    assert not res.ok and env["tg"].answers == ["Bu işlem için yetkiniz yok."]
    assert env["req"].status == ApprovalStatus.PENDING and env["handler"].executed == []
    log = env["db"].execute(select(AuditLog).where(AuditLog.action == "approval.unauthorized_attempt")).scalar_one()
    assert log.outcome == AuditOutcome.BLOCKED and log.actor_id == "telegram:999"


def test_bot_double_click_is_single_decision(env: dict[str, Any]) -> None:
    bot, tg = env["bot"], env["tg"]
    assert bot.handle_telegram(cb(501, env["req"].id, "reject"), tg).ok
    second = bot.handle_telegram(cb(501, env["req"].id, "approve"), tg)
    assert not second.ok and env["handler"].executed == [{"rejected": True}]


def test_bot_edit_flow_via_reply(env: dict[str, Any]) -> None:
    bot, tg, req = env["bot"], env["tg"], env["req"]
    assert bot.handle_telegram(cb(501, req.id, "edit"), tg).ok
    prompt = tg.replies[-1]
    assert prompt["force_reply"] and f"Düzenleme talebi: {req.id}" in prompt["text"]

    def reply(text: str, user: int = 501) -> dict[str, Any]:
        return {"message": {"message_id": 5, "from": {"id": user}, "chat": {"id": 11}, "text": text,
                            "reply_to_message": {"text": prompt["text"]}}}

    bad = bot.handle_telegram(reply('{"new_budget": "5000"}'), tg)
    assert not bad.ok and "cap" in bad.message and req.status == ApprovalStatus.PENDING
    assert not bot.handle_telegram(reply('{"new_budget": "700"}', user=999), tg).ok
    ok = bot.handle_telegram(reply('{"new_budget": "700"}'), tg)
    assert ok.ok and req.status == ApprovalStatus.EXECUTED and env["handler"].executed[-1]["new_budget"] == "700"
    assert req.decided_by == "telegram:501" and req.decision_channel == "telegram"


def test_bot_ignores_unrelated_messages_and_bad_ids(env: dict[str, Any]) -> None:
    bot, tg = env["bot"], env["tg"]
    assert not bot.handle_telegram({"message": {"text": "merhaba", "from": {"id": 501}}}, tg).ok
    assert bot.handle_telegram(cb(501, "not-a-uuid", "approve"), tg).message == "Geçersiz talep kimliği."
    assert bot.handle_telegram(cb(501, uuid.uuid4(), "approve"), tg).message == "Talep bulunamadı."


def test_bot_slack_actions_and_modal(env: dict[str, Any]) -> None:
    calls: list[tuple[str, Any]] = []

    class FakeSlack(SlackNotifier):
        def __init__(self) -> None:
            self.channel_id = "C1"

        def open_edit_modal(self, trigger_id: str, approval_id: str, hint: str, current: dict[str, Any]) -> None:
            calls.append(("modal", current))

        def post_ephemeral(self, channel: str, user: str, text: str) -> None:
            calls.append(("ephemeral", text))

    bot, req, sl = env["bot"], env["req"], FakeSlack()
    base = {"type": "block_actions", "trigger_id": "T", "channel": {"id": "C1"}}
    act = {**base, "user": {"id": "U9"}, "actions": [{"action_id": "approval_approve", "value": str(req.id)}]}
    assert not bot.handle_slack(act, sl).ok and calls[-1] == ("ephemeral", "Bu işlem için yetkiniz yok.")
    edit = {**base, "user": {"id": "U1"}, "actions": [{"action_id": "approval_edit", "value": str(req.id)}]}
    assert bot.handle_slack(edit, sl).ok and calls[-1] == ("modal", {"new_budget": "600"})
    submit = {"type": "view_submission", "user": {"id": "U1"},
              "view": {"callback_id": "approval_edit", "private_metadata": str(req.id),
                       "state": {"values": {"payload": {"json": {"value": '{"new_budget": "650"}'}}}}}}
    assert bot.handle_slack(submit, sl).ok and req.status == ApprovalStatus.EXECUTED
    assert req.decided_by == "slack:U1"


def test_send_failure_is_audited_and_other_channels_continue(db: Session) -> None:
    class Broken(LogNotifier):
        channel = "telegram"

        def send(self, msg: OutgoingMessage) -> Any:
            from app.core.http import PlatformError
            raise PlatformError("ağ yok", platform="telegram")

    settings = Settings(_env_file=None)
    ok = LogNotifier()
    service = NotificationService(db, settings, {"telegram": Broken(), "log": ok})
    sent = service.alert("Test uyarısı", "gövde")
    assert list(sent) == ["log"] and "Test uyarısı" in (ok.sent[0].title or "")
    log = db.execute(select(AuditLog).where(AuditLog.action == "notification.alert")).scalar_one()
    assert log.outcome == AuditOutcome.SUCCESS and "ağ yok" in (log.error or "")


def test_expired_requests_close_messages(env: dict[str, Any]) -> None:
    from datetime import UTC, datetime, timedelta

    n, approvals, req = env["notifications"], env["approvals"], env["req"]
    n.announce_pending()
    approvals.now = lambda: datetime.now(UTC) + timedelta(days=3)
    assert approvals.expire_stale() == 1
    assert n.close_decided() == 1 and req.status == ApprovalStatus.EXPIRED
    assert "Süresi doldu" in env["tg"].updates[-1][1] or "süre" in env["tg"].updates[-1][1].lower()
