"""Telegram Bot API bildirim kanalı + onay düğmeleri.

Güvenlik:
- Mesajlar düz metin gönderilir (parse_mode yok) → kullanıcı/LLM metniyle biçim enjeksiyonu olmaz.
- Webhook isteği ``X-Telegram-Bot-Api-Secret-Token`` başlığı ile doğrulanır (api/routers/webhooks.py).
- Düğmeye basan kişinin kullanıcı kimliği TELEGRAM_APPROVER_USER_IDS listesinde olmalıdır (bot.py).
- Bot token'ı Telegram API gereği URL yolundadır; HttpClient yalnızca göreli yolu loglar.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, PlatformError, RetryPolicy
from app.notifications.base import OutgoingMessage, SentRef, chunk

API = "https://api.telegram.org"
LIMIT = 4000


def parse_telegram_error(resp: httpx.Response, body: Any) -> PlatformError | None:
    if isinstance(body, dict) and body.get("ok") is False:
        code = body.get("error_code")
        retry_after = (body.get("parameters") or {}).get("retry_after")
        return PlatformError(f"Telegram hatası {code}: {body.get('description')}", status=resp.status_code,
                             code=code, retryable=code == 429 or (code or 0) >= 500,
                             payload={"retry_after": retry_after}, platform="telegram")
    return None


def callback_data(action: str, approval_id: str) -> str:
    return f"ap:{approval_id}:{action}"  # ≤ 64 bayt


def parse_callback_data(data: str) -> tuple[str, str] | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "ap" or parts[2] not in ("approve", "edit", "reject"):
        return None
    return parts[1], parts[2]


class TelegramNotifier:
    channel = "telegram"
    supports_buttons = True

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        token = settings.telegram_bot_token.get_secret_value()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN gerekli.")
        self.chat_ids = list(settings.telegram_approver_chat_ids)
        kw: dict[str, Any] = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(platform="telegram", base_url=f"{API}/bot{token}",
                               policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                                                  settings.http_backoff_max_seconds),
                               timeout=settings.http_timeout_seconds, error_parser=parse_telegram_error,
                               transport=transport, **kw)

    def call(self, method: str, **payload: Any) -> Any:
        return (self.http.post(f"/{method}", json=payload) or {}).get("result")

    def send(self, msg: OutgoingMessage) -> SentRef:
        text = f"{msg.title}\n\n{msg.text}" if msg.title else msg.text
        parts = chunk(text, LIMIT)
        markup = {"inline_keyboard": [[{"text": b.label, "callback_data": callback_data(b.action, b.approval_id)}
                                       for b in msg.buttons]]} if msg.buttons else None
        refs = []
        for chat_id in self.chat_ids:
            for i, part in enumerate(parts):
                payload: dict[str, Any] = {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}
                if markup and i == len(parts) - 1:
                    payload["reply_markup"] = markup
                res = self.call("sendMessage", **payload)
                if i == len(parts) - 1:
                    refs.append({"chat_id": chat_id, "message_id": res.get("message_id") if res else None})
        return SentRef(self.channel, refs)

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        for r in refs:
            if r.get("message_id"):
                self.call("editMessageText", chat_id=r["chat_id"], message_id=r["message_id"],
                          text=chunk(text, LIMIT)[0])

    def answer_callback(self, callback_id: str, text: str) -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text[:190])

    def reply(self, chat_id: int, text: str, *, force_reply: bool = False, reply_to: int | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": chunk(text, LIMIT)[0]}
        if force_reply:
            payload["reply_markup"] = {"force_reply": True, "selective": True}
        if reply_to:
            payload["reply_to_message_id"] = reply_to
        self.call("sendMessage", **payload)
