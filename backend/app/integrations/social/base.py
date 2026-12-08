"""Organik yayın ve topluluk (yorum/DM) istemci sözleşmesi."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

MediaKind = Literal["image", "video"]


@dataclass
class MediaItem:
    url: str  # herkese açık https
    kind: MediaKind


@dataclass
class PublishRequest:
    platform: str
    post_format: str          # app.db.enums.PostFormat değeri
    caption: str
    media: list[MediaItem] = field(default_factory=list)
    link: str | None = None
    first_comment: str | None = None
    idempotency_key: str = ""


@dataclass
class PublishedPost:
    external_id: str
    permalink: str | None = None


@dataclass
class PostInsights:
    """Gönderinin ömür boyu (yayından bu yana) toplam metrikleri."""

    impressions: int = 0
    reach: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0
    video_views: int = 0


class UnsupportedOperation(RuntimeError):
    """Platform veya format bu istemcide desteklenmiyor (insana yönlendirilir)."""


class SocialClient(Protocol):
    platform: str
    is_simulated: bool

    def publish(self, req: PublishRequest) -> PublishedPost: ...
    def reply_to_comment(self, comment_id: str, text: str) -> str: ...
    def send_dm(self, recipient_id: str, text: str) -> str: ...
    def hide_comment(self, comment_id: str) -> None: ...
    def get_post_insights(self, external_id: str) -> PostInsights | None: ...
