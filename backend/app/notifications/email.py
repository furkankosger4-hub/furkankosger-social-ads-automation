"""SMTP e-posta kanalı (raporlar ve uyarılar; onay düğmesi yok)."""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any

from app.core.config import Settings
from app.notifications.base import OutgoingMessage, SentRef


class EmailNotifier:
    channel = "email"
    supports_buttons = False

    def __init__(self, settings: Settings, smtp_factory: Callable[..., Any] = smtplib.SMTP) -> None:
        if not settings.smtp_host or not settings.report_email_from or not settings.report_email_to:
            raise ValueError("SMTP_HOST, REPORT_EMAIL_FROM ve REPORT_EMAIL_TO gerekli.")
        self.settings = settings
        self.smtp_factory = smtp_factory

    def send(self, msg: OutgoingMessage) -> SentRef:
        s = self.settings
        em = EmailMessage()
        em["Subject"] = (msg.title or "Sosyal medya otomasyonu")[:200]
        em["From"] = s.report_email_from
        em["To"] = ", ".join(s.report_email_to)
        em.set_content(msg.text)
        with self.smtp_factory(s.smtp_host, s.smtp_port, timeout=s.http_timeout_seconds) as smtp:
            if s.smtp_port != 25:
                smtp.starttls(context=ssl.create_default_context())
            if s.smtp_username:
                smtp.login(s.smtp_username, s.smtp_password.get_secret_value())
            smtp.send_message(em)
        return SentRef(self.channel, [{"to": list(s.report_email_to)}])

    def update(self, refs: list[dict[str, Any]], text: str) -> None:
        """E-posta güncellenemez; karar bildirimi Telegram/Slack üzerinden yapılır."""
