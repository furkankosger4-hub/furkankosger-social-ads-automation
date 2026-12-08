"""Meta Ad Library API (ads_archive) istemcisi — rakip reklam istihbaratı.

⚠️ Kapsam sınırı (önemli): Ad Library API ticari reklamları yalnızca AB/AEA'da gösterilen reklamlar
için döndürür (DSA şeffaflığı). Türkiye'de gösterilen ticari reklamlar API'den genelde ALINAMAZ;
yalnızca siyasi/sosyal konu reklamları döner. Bu yüzden ``AD_LIBRARY_COUNTRIES`` varsayılanı TR iken
sonuç boş gelebilir — rapor bunu "veri boşluğu" olarak belirtir ve rakip içgörüleri
``config/competitors.yaml`` içindeki manuel notlara dayanır. Erişim için kimlik doğrulaması yapılmış
bir Meta geliştirici hesabı ve Ad Library API erişim onayı gerekir.

⚠️ Alan adları resmi dokümana erişilemeden yazıldı; canlı kullanım öncesi doğrulanmalı.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, RetryPolicy
from app.integrations.meta.marketing import GRAPH_BASE, parse_meta_error

FIELDS = ("id,page_id,page_name,ad_creative_bodies,ad_creative_link_titles,ad_delivery_start_time,"
          "ad_delivery_stop_time,ad_snapshot_url,publisher_platforms,languages")


@dataclass
class LibraryAd:
    page_name: str
    bodies: list[str]
    titles: list[str]
    started: str | None
    stopped: str | None
    snapshot_url: str | None
    platforms: list[str] = field(default_factory=list)

    @property
    def active_days_hint(self) -> str:
        return f"{self.started or '?'} → {self.stopped or 'devam ediyor'}"


class MetaAdLibraryClient:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        token = settings.meta_system_user_token.get_secret_value()
        if not token:
            raise ValueError("Ad Library için META_SYSTEM_USER_TOKEN gerekli.")
        self.settings = settings
        self.http = HttpClient(
            platform="meta_ad_library", base_url=f"{GRAPH_BASE}/{settings.meta_graph_api_version}",
            policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                               settings.http_backoff_max_seconds),
            timeout=settings.http_timeout_seconds, default_headers={"Authorization": f"Bearer {token}"},
            error_parser=parse_meta_error, transport=transport, sleep=sleep,
        )

    def search(self, *, page_ids: list[str] | None = None, terms: str | None = None,
               limit: int = 50) -> list[LibraryAd]:
        if not page_ids and not terms:
            raise ValueError("page_ids veya terms gerekli")
        params: dict[str, Any] = {
            "ad_reached_countries": json.dumps(list(self.settings.ad_library_countries)),
            "ad_active_status": "ACTIVE", "ad_type": "ALL", "fields": FIELDS, "limit": min(limit, 100),
        }
        if page_ids:
            params["search_page_ids"] = ",".join(page_ids)
        if terms:
            params["search_terms"] = terms
        out: list[LibraryAd] = []
        path: str | None = "ads_archive"
        while path and len(out) < limit:
            body = self.http.get(path, params=params)
            for item in body.get("data", []):
                out.append(LibraryAd(
                    page_name=item.get("page_name", ""), bodies=list(item.get("ad_creative_bodies") or []),
                    titles=list(item.get("ad_creative_link_titles") or []),
                    started=item.get("ad_delivery_start_time"), stopped=item.get("ad_delivery_stop_time"),
                    snapshot_url=item.get("ad_snapshot_url"), platforms=list(item.get("publisher_platforms") or [])))
            after = ((body.get("paging") or {}).get("cursors") or {}).get("after")
            if not after or not (body.get("paging") or {}).get("next"):
                break
            params = {**params, "after": after}
        return out[:limit]
