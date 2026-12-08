"""DRY_RUN sosyal istemcileri: simülatör (kimlik yok) ve gölge mod sarmalayıcısı (kimlik var)."""

from __future__ import annotations

import hashlib
import itertools
import uuid
from typing import Any

from app.integrations.social.base import PostInsights, PublishedPost, PublishRequest, SocialClient


class SimulatedSocialClient:
    is_simulated = True

    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._ids = itertools.count(1)
        self.fail_next: list[Exception] = []  # testler için: sıradaki çağrılarda fırlatılacak hatalar

    def _next(self) -> str:
        # Süreçler arası benzersiz (api/worker/CLI ayrı örnek tutar, aynı DB'yi paylaşır).
        return f"{next(self._ids)}_{uuid.uuid4().hex[:8]}"

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    def publish(self, req: PublishRequest) -> PublishedPost:
        self._maybe_fail()
        ext = f"sim_post_{self.platform}_{self._next()}"
        self.calls.append(("publish", {"id": ext, "format": req.post_format, "caption": req.caption,
                                       "media": [m.url for m in req.media], "key": req.idempotency_key}))
        return PublishedPost(ext, f"https://{self.platform}.example/p/{ext}")

    def reply_to_comment(self, comment_id: str, text: str) -> str:
        self._maybe_fail()
        ext = f"sim_reply_{self._next()}"
        self.calls.append(("reply_to_comment", {"comment_id": comment_id, "text": text, "id": ext}))
        return ext

    def send_dm(self, recipient_id: str, text: str) -> str:
        self._maybe_fail()
        ext = f"sim_dm_{self._next()}"
        self.calls.append(("send_dm", {"recipient_id": recipient_id, "text": text, "id": ext}))
        return ext

    def hide_comment(self, comment_id: str) -> None:
        self._maybe_fail()
        self.calls.append(("hide_comment", {"comment_id": comment_id}))

    def get_post_insights(self, external_id: str) -> PostInsights | None:
        self._maybe_fail()
        return synthetic_insights(external_id)


def synthetic_insights(external_id: str) -> PostInsights:
    """Simülatör için kimlikten türetilen deterministik metrikler (gerçek veri değildir)."""
    h = int(hashlib.sha256(external_id.encode()).hexdigest()[:8], 16)
    reach = 800 + h % 4200
    rate = 0.02 + (h % 70) / 1000  # %2 – %9 etkileşim
    likes = int(reach * rate * 0.7)
    return PostInsights(impressions=int(reach * 1.3), reach=reach, likes=likes, comments=int(reach * rate * 0.1),
                        shares=int(reach * rate * 0.08), saves=int(reach * rate * 0.12), video_views=0)


class DryRunSocialClient:
    """Gölge mod: gerçek istemci kurulur (kimlik doğrulanır) ama hiçbir yazma gönderilmez."""

    is_simulated = True

    def __init__(self, inner: SocialClient) -> None:
        self.inner = inner
        self.platform = inner.platform
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def _id(self, kind: str, **info: Any) -> str:
        ext = f"dryrun_{kind}_{uuid.uuid4().hex[:10]}"
        self.writes.append((kind, {"id": ext, **info}))
        return ext

    def publish(self, req: PublishRequest) -> PublishedPost:
        return PublishedPost(self._id("post", caption=req.caption[:80], format=req.post_format))

    def reply_to_comment(self, comment_id: str, text: str) -> str:
        return self._id("reply", comment_id=comment_id, text=text)

    def send_dm(self, recipient_id: str, text: str) -> str:
        return self._id("dm", recipient_id=recipient_id, text=text)

    def hide_comment(self, comment_id: str) -> None:
        self._id("hide", comment_id=comment_id)

    def get_post_insights(self, external_id: str) -> PostInsights | None:
        """Okuma gerçek API'ye gider; gölge modda 'yayınlanmış' gönderiler platformda yoktur → None."""
        if external_id.startswith("dryrun_"):
            return None
        return self.inner.get_post_insights(external_id)
