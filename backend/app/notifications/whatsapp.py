"""WhatsApp Cloud API — insan ekibe eskalasyon bildirimi.

İşletme tarafından başlatılan mesajlar için Meta'da ONAYLI bir şablon gerekir (24 saat penceresi
dışında serbest metin gönderilemez). Şablon gövdesinde tek bir değişken ({{1}}) beklenir:
ör. "Yeni eskalasyon: {{1}}". ⚠️ Alanlar resmi dokümana erişilemeden yazıldı; doğrulanmalı.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, RetryPolicy
from app.integrations.meta.marketing import GRAPH_BASE, parse_meta_error
from app.notifications.base import OutgoingMessage, SentRef


class WhatsAppNotifier:
    channel = "whatsapp"
    supports_buttons = False

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        token = settings.whatsapp_access_token.get_secret_value()
        if not token or not settings.whatsapp_phone_number_id or not settings.whatsapp_escalation_recipients:
            raise ValueError("WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_ACCESS_TOKEN ve WHATSAPP_ESCALATION_RECIPIENTS gerekli.")
        self.settings = settings
        kw: dict[str, Any] = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(platform="whatsapp", base_url=f"{GRAPH_BASE}/{settings.meta_graph_api_version}",
                               policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                                                  settings.http_backoff_max_seconds),
                               timeout=settings.http_timeout_seconds,
                               default_headers={"Authorization": f"Bearer {token}"},
                               error_parser=parse_meta_error, transport=transport, **kw)

    def send(self, msg: OutgoingMessage) -> SentRef:
        s = self.settings
        summary = " ".join(f"{msg.title or ''} — {msg.text}".split())[:900]  # şablon parametresinde satır sonu yok
        refs = []
        for to in s.whatsapp_escalation_recipients:
            res = self.http.post(f"/{s.whatsapp_phone_number_id}/messages", json={
                "messaging_product": "whatsapp", "to": to, "type": "template",
                "template": {"name": s.whatsapp_escalation_template, "language": {"code": s.whatsapp_template_language},
                             "components": [{"type": "body", "parameters": [{"type": "text", "text": summary}]}]}})
            refs.append({"to": to, "id": ((res or {}).get("messages") or [{}])[0].get("id")})
        return SentRef(self.channel, refs)

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        """Şablon mesajları güncellenemez."""
