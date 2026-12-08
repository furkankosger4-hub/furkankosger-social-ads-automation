"""Bildirim kanalı sözleşmesi."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Severity = Literal["info", "warning", "critical"]


@dataclass
class Button:
    label: str
    action: Literal["approve", "edit", "reject"]
    approval_id: str


@dataclass
class OutgoingMessage:
    text: str
    title: str | None = None
    buttons: list[Button] = field(default_factory=list)
    severity: Severity = "info"


@dataclass
class SentRef:
    channel: str
    refs: list[dict[str, Any]]  # kanal içi mesaj kimlikleri (güncelleme için)


class Notifier(Protocol):
    channel: str
    supports_buttons: bool

    def send(self, msg: OutgoingMessage) -> SentRef: ...

    def update(self, refs: list[dict[str, Any]], text: str) -> None: ...


def approval_buttons(approval_id: str) -> list[Button]:
    return [Button("✅ Onayla", "approve", approval_id), Button("✏️ Düzenle", "edit", approval_id),
            Button("❌ Reddet", "reject", approval_id)]


def chunk(text: str, limit: int) -> list[str]:
    """Uzun metni satır sınırlarından bölerek parçalar (Telegram 4096, Slack blok 3000)."""
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # tek satır sınırı aşıyorsa mevcut parçayı doldurarak böl
            room = limit - len(cur) - (1 if cur else 0)
            if room <= 0:
                parts.append(cur)
                cur = ""
                continue
            parts.append(f"{cur}\n{line[:room]}" if cur else line[:room])
            cur, line = "", line[room:]
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts
