"""Slack bildirim kanalı + onay düğmeleri (Block Kit) ve istek imzası doğrulama."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, PlatformError, RetryPolicy
from app.notifications.base import OutgoingMessage, SentRef, chunk

API = "https://slack.com/api"
LIMIT = 2900
MAX_SIGNATURE_AGE = 300


def parse_slack_error(resp: httpx.Response, body: Any) -> PlatformError | None:
    if isinstance(body, dict) and body.get("ok") is False:
        err = body.get("error")
        return PlatformError(f"Slack hatası: {err}", status=resp.status_code, code=err,
                             retryable=err in ("ratelimited", "internal_error", "service_unavailable"),
                             platform="slack")
    return None


def verify_slack_signature(signing_secret: str, timestamp: str | None, body: bytes, signature: str | None,
                           now: float | None = None) -> bool:
    """https://api.slack.com/authentication/verifying-requests-from-slack (v0 imzası)."""
    if not signing_secret or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((now or time.time()) - ts) > MAX_SIGNATURE_AGE:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(signing_secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


class SlackNotifier:
    channel = "slack"
    supports_buttons = True

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        token = settings.slack_bot_token.get_secret_value()
        if not token or not settings.slack_approval_channel_id:
            raise ValueError("SLACK_BOT_TOKEN ve SLACK_APPROVAL_CHANNEL_ID gerekli.")
        self.channel_id = settings.slack_approval_channel_id
        kw: dict[str, Any] = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(platform="slack", base_url=API,
                               policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                                                  settings.http_backoff_max_seconds),
                               timeout=settings.http_timeout_seconds,
                               default_headers={"Authorization": f"Bearer {token}"},
                               error_parser=parse_slack_error, transport=transport, **kw)

    def call(self, method: str, **payload: Any) -> dict[str, Any]:
        return self.http.post(f"/{method}", json=payload) or {}

    @staticmethod
    def blocks(msg: OutgoingMessage) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        if msg.title:
            blocks.append({"type": "header", "text": {"type": "plain_text", "text": msg.title[:150]}})
        for part in chunk(msg.text, LIMIT):
            # plain_text: kullanıcı/LLM metninde mrkdwn/mention enjeksiyonu olmaz
            blocks.append({"type": "section", "text": {"type": "plain_text", "text": part}})
        if msg.buttons:
            style = {"approve": "primary", "reject": "danger"}
            blocks.append({"type": "actions", "block_id": f"approval:{msg.buttons[0].approval_id}", "elements": [
                {"type": "button", "text": {"type": "plain_text", "text": b.label}, "action_id": f"approval_{b.action}",
                 "value": b.approval_id, **({"style": style[b.action]} if b.action in style else {})}
                for b in msg.buttons]})
        return blocks

    def send(self, msg: OutgoingMessage) -> SentRef:
        res = self.call("chat.postMessage", channel=self.channel_id, text=(msg.title or msg.text)[:300],
                        blocks=self.blocks(msg), unfurl_links=False)
        return SentRef(self.channel, [{"channel": res.get("channel", self.channel_id), "ts": res.get("ts")}])

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        for r in refs:
            if r.get("ts"):
                self.call("chat.update", channel=r["channel"], ts=r["ts"], text=text[:300],
                          blocks=self.blocks(OutgoingMessage(text=text)))

    def open_edit_modal(self, trigger_id: str, approval_id: str, hint: str, current: dict[str, Any]) -> None:
        self.call("views.open", trigger_id=trigger_id, view={
            "type": "modal", "callback_id": "approval_edit", "private_metadata": approval_id,
            "title": {"type": "plain_text", "text": "Düzenle ve onayla"},
            "submit": {"type": "plain_text", "text": "Onayla"},
            "blocks": [
                {"type": "section", "text": {"type": "plain_text", "text": hint[:2900]}},
                {"type": "input", "block_id": "payload", "label": {"type": "plain_text", "text": "Düzenleme (JSON)"},
                 "element": {"type": "plain_text_input", "action_id": "json", "multiline": True,
                             "initial_value": json.dumps(current, ensure_ascii=False)[:2900]}},
            ]})

    def post_ephemeral(self, channel: str, user: str, text: str) -> None:
        self.call("chat.postEphemeral", channel=channel, user=user, text=text[:2900])
