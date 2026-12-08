"""Meta organik yayın + topluluk istemcisi (Facebook Sayfası ve Instagram Business).

⚠️ Uç nokta/alan adları resmi dokümana erişilemeden yazıldı; gölge modda (DRY_RUN + kimlik) ve
ardından test sayfasında doğrulanmalıdır. Gerekli izinler: pages_manage_posts,
pages_manage_engagement, pages_messaging, instagram_basic, instagram_content_publish,
instagram_manage_comments, instagram_manage_messages.

Instagram akışı: medya konteyneri oluştur → (video ise) status_code=FINISHED olana kadar bekle →
media_publish. IG metin-yalnız gönderiyi desteklemez; medya herkese açık https URL olmalıdır.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, PlatformError, RetryPolicy
from app.integrations.meta.marketing import GRAPH_BASE, parse_meta_error
from app.integrations.social.base import MediaItem, PostInsights, PublishedPost, PublishRequest, UnsupportedOperation

IG_CAPTION_LIMIT = 2200
IG_MAX_HASHTAGS = 30
IG_CAROUSEL_MAX = 10
CONTAINER_POLL_SECONDS = 5
CONTAINER_MAX_POLLS = 60


class MetaSocialClient:
    is_simulated = False

    def __init__(self, settings: Settings, platform: str, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if platform not in ("facebook", "instagram"):
            raise ValueError(platform)
        token = settings.meta_page_access_token.get_secret_value() or settings.meta_system_user_token.get_secret_value()
        if not token:
            raise ValueError("META_PAGE_ACCESS_TOKEN veya META_SYSTEM_USER_TOKEN gerekli.")
        self.platform = platform
        self.settings = settings
        self.page_id = settings.meta_page_id
        self.ig_id = settings.meta_instagram_business_id
        self._sleep = sleep
        self.http = HttpClient(platform=f"meta_{platform}", base_url=f"{GRAPH_BASE}/{settings.meta_graph_api_version}",
                               policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                                                  settings.http_backoff_max_seconds),
                               timeout=settings.http_timeout_seconds,
                               default_headers={"Authorization": f"Bearer {token}"},
                               error_parser=parse_meta_error, transport=transport, sleep=sleep)

    # --- yayın -------------------------------------------------------------------
    def publish(self, req: PublishRequest) -> PublishedPost:
        post = self._publish_ig(req) if self.platform == "instagram" else self._publish_fb(req)
        if req.first_comment:
            self.reply_to_comment(post.external_id, req.first_comment, top_level=True)
        return post

    def _publish_fb(self, req: PublishRequest) -> PublishedPost:
        media = req.media
        if not media:
            res = self.http.post(f"/{self.page_id}/feed", data={"message": req.caption, **(
                {"link": req.link} if req.link else {})})
        elif len(media) == 1 and media[0].kind == "image":
            res = self.http.post(f"/{self.page_id}/photos", data={"url": media[0].url, "caption": req.caption})
            res = {"id": res.get("post_id") or res["id"]}
        elif len(media) == 1:
            res = self.http.post(f"/{self.page_id}/videos", data={"file_url": media[0].url,
                                                                 "description": req.caption})
        else:
            if any(m.kind != "image" for m in media):
                raise UnsupportedOperation("Facebook çoklu gönderide yalnızca görseller destekleniyor.")
            ids = [self.http.post(f"/{self.page_id}/photos", data={"url": m.url, "published": "false"})["id"]
                   for m in media]
            data: dict[str, Any] = {"message": req.caption}
            for i, pid in enumerate(ids):
                data[f"attached_media[{i}]"] = f'{{"media_fbid":"{pid}"}}'
            res = self.http.post(f"/{self.page_id}/feed", data=data)
        post_id = str(res["id"])
        link = self.http.get(f"/{post_id}", params={"fields": "permalink_url"}).get("permalink_url")
        return PublishedPost(post_id, link)

    def _ig_container(self, item: MediaItem, *, caption: str | None, carousel_item: bool = False,
                      media_type: str | None = None) -> str:
        data: dict[str, Any] = {}
        if item.kind == "image":
            data["image_url"] = item.url
        else:
            data["video_url"] = item.url
            data["media_type"] = media_type or ("VIDEO" if carousel_item else "REELS")
        if media_type == "STORIES":
            data["media_type"] = "STORIES"
        if carousel_item:
            data["is_carousel_item"] = "true"
        if caption is not None:
            data["caption"] = caption
        return str(self.http.post(f"/{self.ig_id}/media", data=data)["id"])

    def _wait_ready(self, container_id: str) -> None:
        for _ in range(CONTAINER_MAX_POLLS):
            status = self.http.get(f"/{container_id}", params={"fields": "status_code"}).get("status_code")
            if status in (None, "FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise PlatformError(f"Instagram medya işleme hatası: {status}", platform="meta_instagram")
            self._sleep(CONTAINER_POLL_SECONDS)
        raise PlatformError("Instagram medya işleme zaman aşımı", retryable=True, platform="meta_instagram")

    def _publish_ig(self, req: PublishRequest) -> PublishedPost:
        if not req.media:
            raise UnsupportedOperation("Instagram metin-yalnız gönderiyi desteklemez; medya gerekli.")
        if len(req.caption) > IG_CAPTION_LIMIT or req.caption.count("#") > IG_MAX_HASHTAGS:
            raise UnsupportedOperation("Instagram açıklama sınırı aşıldı (2200 karakter / 30 hashtag).")
        if req.post_format == "carousel" or len(req.media) > 1:
            if not 2 <= len(req.media) <= IG_CAROUSEL_MAX:
                raise UnsupportedOperation("Instagram carousel 2-10 medya içermeli.")
            children = [self._ig_container(m, caption=None, carousel_item=True) for m in req.media]
            for c in children:
                self._wait_ready(c)
            container = str(self.http.post(f"/{self.ig_id}/media", data={
                "media_type": "CAROUSEL", "children": ",".join(children), "caption": req.caption})["id"])
        else:
            container = self._ig_container(req.media[0], caption=req.caption,
                                           media_type="STORIES" if req.post_format == "story" else None)
        self._wait_ready(container)
        media_id = str(self.http.post(f"/{self.ig_id}/media_publish", data={"creation_id": container})["id"])
        link = self.http.get(f"/{media_id}", params={"fields": "permalink"}).get("permalink")
        return PublishedPost(media_id, link)

    # --- topluluk ------------------------------------------------------------------
    def reply_to_comment(self, comment_id: str, text: str, *, top_level: bool = False) -> str:
        edge = "comments" if (self.platform == "facebook" or top_level) else "replies"
        return str(self.http.post(f"/{comment_id}/{edge}", data={"message": text})["id"])

    def hide_comment(self, comment_id: str) -> None:
        field = {"is_hidden": "true"} if self.platform == "facebook" else {"hide": "true"}
        self.http.post(f"/{comment_id}", data=field)

    # --- istatistik (okuma) -----------------------------------------------------------
    def get_post_insights(self, external_id: str) -> PostInsights | None:
        """⚠️ Metrik adları sandbox'ta doğrulanmalı. IG: v22+ 'impressions' yerine 'views'. FB: post insights
        yalnızca Sayfa token'ıyla okunur; reaksiyon/yorum/paylaşım alanları ayrıca istenir."""
        if self.platform == "instagram":
            res = self.http.get(f"/{external_id}/insights",
                                params={"metric": "reach,likes,comments,shares,saved,views"})
            vals = {m["name"]: int(((m.get("values") or [{}])[0]).get("value") or m.get("total_value", {})
                                   .get("value") or 0) for m in res.get("data", [])}
            return PostInsights(impressions=vals.get("views", 0), reach=vals.get("reach", 0),
                                likes=vals.get("likes", 0), comments=vals.get("comments", 0),
                                shares=vals.get("shares", 0), saves=vals.get("saved", 0),
                                video_views=vals.get("views", 0))
        res = self.http.get(f"/{external_id}", params={
            "fields": "reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0),shares,"
                      "insights.metric(post_impressions,post_impressions_unique)"})
        ins = {m["name"]: int(((m.get("values") or [{}])[0]).get("value") or 0)
               for m in (res.get("insights") or {}).get("data", [])}
        return PostInsights(impressions=ins.get("post_impressions", 0), reach=ins.get("post_impressions_unique", 0),
                            likes=int(((res.get("reactions") or {}).get("summary") or {}).get("total_count", 0)),
                            comments=int(((res.get("comments") or {}).get("summary") or {}).get("total_count", 0)),
                            shares=int((res.get("shares") or {}).get("count", 0)))

    def send_dm(self, recipient_id: str, text: str) -> str:
        """Yalnızca kullanıcının son mesajından sonraki 24 saat içinde (RESPONSE) kullanılmalı."""
        res = self.http.post("/me/messages", json={"recipient": {"id": recipient_id}, "message": {"text": text},
                                                   "messaging_type": "RESPONSE"})
        return str(res.get("message_id", ""))
