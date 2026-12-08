"""TikTok API for Business (Marketing API v1.3) istemcisi.

⚠️ Doğrulama notu: Uç nokta yolları, alan adları ve hata kodları yazım sırasında resmi
dokümana erişilemediği için bilgiye dayanır; tümü aşağıdaki sabitlerde toplanmıştır.
Canlıya geçmeden önce TikTok sandbox reklamveren hesabında doğrulanmalıdır.

Notlar:
- Yanıt zarfı: ``{"code": 0, "message": "OK", "data": {...}, "request_id": "..."}``; HTTP 200 olsa
  bile ``code != 0`` hatadır.
- Bütçeler para birimi cinsindendir (minor unit değil).
- "Durdurulmuş" oluşturma ``operation_status=DISABLE`` ile yapılır.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import httpx

from app.core.config import Settings
from app.core.http import HttpClient, PlatformAuthError, PlatformError, PlatformRateLimitError, RetryPolicy
from app.integrations.ads.base import (
    AccountInfo,
    AdSetSpec,
    AdSpec,
    CampaignSpec,
    CreatedAd,
    DeliveryStatus,
    InsightRow,
    Level,
)

BASE_URL = "https://business-api.tiktok.com/open_api/v1.3"

# --- Platform eşlemeleri (sandbox'ta doğrulanmalı) ----------------------------
OBJECTIVES = {"sales": "WEB_CONVERSIONS", "leads": "LEAD_GENERATION", "traffic": "TRAFFIC",
              "engagement": "ENGAGEMENT", "awareness": "REACH", "app_promotion": "APP_PROMOTION"}
OPTIMIZATION = {"conversions": ("CONVERT", "OCPM"), "link_clicks": ("CLICK", "CPC"), "reach": ("REACH", "CPM")}
STATUS = {"ACTIVE": "ENABLE", "PAUSED": "DISABLE"}
STATUS_PATHS = {"campaign": ("/campaign/status/update/", "campaign_ids"),
                "ad_set": ("/adgroup/status/update/", "adgroup_ids"),
                "ad": ("/ad/status/update/", "ad_ids")}
REPORT_LEVEL = {"account": ("AUCTION_ADVERTISER", "advertiser_id"), "campaign": ("AUCTION_CAMPAIGN", "campaign_id"),
                "ad_set": ("AUCTION_ADGROUP", "adgroup_id"), "ad": ("AUCTION_AD", "ad_id")}
REPORT_METRICS = ["spend", "impressions", "reach", "clicks", "frequency", "complete_payment",
                  "complete_payment_roas", "video_play_actions", "currency"]
RATE_LIMIT_CODES = {40100, 40133, 50002, 51021}
AUTH_CODES = {40001, 40002, 40104, 40105}
TRANSIENT_CODES = {50000, 51001, 51002}
CTA = {"SHOP_NOW": "SHOP_NOW", "LEARN_MORE": "LEARN_MORE", "SIGN_UP": "SIGN_UP", "BOOK_NOW": "BOOK_NOW",
       "GET_OFFER": "LEARN_MORE", "ORDER_NOW": "ORDER_NOW", "CONTACT_US": "CONTACT_US", "DOWNLOAD": "DOWNLOAD",
       "SUBSCRIBE": "SUBSCRIBE", "APPLY_NOW": "APPLY_NOW"}


def parse_tiktok_error(resp: httpx.Response, body: Any) -> PlatformError | None:
    if not isinstance(body, dict) or "code" not in body:
        return None
    code = body.get("code")
    if code == 0:
        return None
    msg = f"TikTok API hatası {code}: {body.get('message')} (request_id={body.get('request_id')})"
    if code in AUTH_CODES:
        return PlatformAuthError(msg, status=resp.status_code, code=code, payload=body, platform="tiktok")
    if code in RATE_LIMIT_CODES or resp.status_code == 429:
        return PlatformRateLimitError(msg, status=resp.status_code, code=code, retryable=True, payload=body,
                                      platform="tiktok")
    return PlatformError(msg, status=resp.status_code, code=code,
                         retryable=code in TRANSIENT_CODES or resp.status_code >= 500, payload=body,
                         platform="tiktok")


class TikTokAdsClient:
    platform = "tiktok"
    is_simulated = False

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        if not settings.tiktok_advertiser_id or not settings.tiktok_ads_access_token.get_secret_value():
            raise ValueError("TIKTOK_ADVERTISER_ID ve TIKTOK_ADS_ACCESS_TOKEN gerekli.")
        self.settings = settings
        self.advertiser_id = settings.tiktok_advertiser_id
        kw: dict[str, Any] = {"sleep": sleep} if sleep else {}
        self.http = HttpClient(
            platform="tiktok", base_url=BASE_URL,
            policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                               settings.http_backoff_max_seconds),
            timeout=settings.http_timeout_seconds,
            default_headers={"Access-Token": settings.tiktok_ads_access_token.get_secret_value()},
            error_parser=parse_tiktok_error, transport=transport, **kw,
        )

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.http.post(path, json={"advertiser_id": self.advertiser_id, **body}).get("data") or {}

    def get_account_info(self) -> AccountInfo:
        import json

        data = self.http.get("/advertiser/info/", params={
            "advertiser_ids": json.dumps([self.advertiser_id]),
            "fields": json.dumps(["advertiser_id", "currency", "timezone", "status", "balance"])}).get("data") or {}
        info = (data.get("list") or [{}])[0]
        return AccountInfo(external_id=self.advertiser_id, currency=info.get("currency", self.settings.currency),
                           timezone=info.get("timezone", ""), spend_cap=None, amount_spent=None,
                           status=str(info.get("status", "")))

    def get_insights(self, level: Level, since: date, until: date) -> list[InsightRow]:
        import json

        data_level, id_dim = REPORT_LEVEL[level]
        rows: list[InsightRow] = []
        page = 1
        while True:
            data = self.http.get("/report/integrated/get/", params={
                "advertiser_id": self.advertiser_id, "report_type": "BASIC", "data_level": data_level,
                "dimensions": json.dumps([id_dim, "stat_time_day"]), "metrics": json.dumps(REPORT_METRICS),
                "start_date": since.isoformat(), "end_date": until.isoformat(), "page": page, "page_size": 1000,
            }).get("data") or {}
            for item in data.get("list", []):
                dims, m = item.get("dimensions", {}), item.get("metrics", {})
                spend = _dec(m.get("spend"))
                roas = _dec(m.get("complete_payment_roas"))
                rows.append(InsightRow(
                    level=level, external_id=str(dims.get(id_dim, self.advertiser_id)),
                    day=date.fromisoformat(str(dims["stat_time_day"])[:10]),
                    spend=spend, impressions=int(_dec(m.get("impressions"))), reach=int(_dec(m.get("reach"))),
                    clicks=int(_dec(m.get("clicks"))), conversions=_dec(m.get("complete_payment")),
                    conversion_value=(spend * roas).quantize(Decimal("0.01")),
                    frequency=_dec(m.get("frequency")) or None, video_views=int(_dec(m.get("video_play_actions"))),
                    currency=m.get("currency") or self.settings.currency, raw=item,
                ))
            info = data.get("page_info") or {}
            if page >= int(info.get("total_page", 1) or 1):
                return rows
            page += 1

    def create_campaign(self, spec: CampaignSpec) -> str:
        body: dict[str, Any] = {"campaign_name": spec.name, "objective_type": OBJECTIVES[spec.objective],
                                "operation_status": "DISABLE"}
        if spec.daily_budget is not None:
            body.update(budget_mode="BUDGET_MODE_DAY", budget=float(spec.daily_budget))
        else:
            body["budget_mode"] = "BUDGET_MODE_INFINITE"
        return str(self._post("/campaign/create/", body)["campaign_id"])

    def create_ad_set(self, spec: AdSetSpec) -> str:
        goal, billing = OPTIMIZATION.get(spec.optimization_goal, OPTIMIZATION["conversions"])
        t = spec.targeting
        body: dict[str, Any] = {
            "campaign_id": spec.campaign_external_id, "adgroup_name": spec.name, "operation_status": "DISABLE",
            "placement_type": "PLACEMENT_TYPE_NORMAL", "placements": ["PLACEMENT_TIKTOK"],
            "location_ids": t.get("tiktok_location_ids", []), "age_groups": t.get("tiktok_age_groups"),
            "gender": t.get("tiktok_gender", "GENDER_UNLIMITED"),
            "schedule_type": "SCHEDULE_START_END" if spec.end_at else "SCHEDULE_FROM_NOW",
            "schedule_start_time": spec.start_at.strftime("%Y-%m-%d %H:%M:%S") if spec.start_at else None,
            "schedule_end_time": spec.end_at.strftime("%Y-%m-%d %H:%M:%S") if spec.end_at else None,
            "optimization_goal": goal, "billing_event": billing, "bid_type": "BID_TYPE_NO_BID",
        }
        if spec.daily_budget is not None:
            body.update(budget_mode="BUDGET_MODE_DAY", budget=float(spec.daily_budget))
        if goal == "CONVERT":
            if not self.settings.tiktok_pixel_code:
                raise ValueError("Dönüşüm optimizasyonu için TIKTOK_PIXEL_CODE gerekli.")
            body.update(pixel_id=self.settings.tiktok_pixel_code, optimization_event="COMPLETE_PAYMENT")
        body = {k: v for k, v in body.items() if v is not None}
        return str(self._post("/adgroup/create/", body)["adgroup_id"])

    def create_ad(self, spec: AdSpec) -> CreatedAd:
        if spec.media_type != "video" or not spec.media_url:
            raise ValueError("TikTok reklamları video gerektirir (media_type='video', media_url).")
        if len(spec.primary_text) > 100:
            raise ValueError("TikTok reklam metni en fazla 100 karakter.")
        video = self._post("/file/video/ad/upload/", {"upload_type": "UPLOAD_BY_URL", "video_url": spec.media_url})
        video_id = (video[0] if isinstance(video, list) else video).get("video_id")
        landing = spec.destination_url + (("&" if "?" in spec.destination_url else "?") + spec.url_tags
                                          if spec.url_tags else "")
        data = self._post("/ad/create/", {"adgroup_id": spec.ad_set_external_id, "creatives": [{
            "ad_name": spec.name, "ad_format": "SINGLE_VIDEO", "video_id": video_id,
            "identity_id": self.settings.tiktok_identity_id, "identity_type": self.settings.tiktok_identity_type,
            "ad_text": spec.primary_text, "call_to_action": CTA.get(spec.cta, "LEARN_MORE"),
            "landing_page_url": landing, "operation_status": "DISABLE"}]})
        return CreatedAd(ad_id=str((data.get("ad_ids") or [""])[0]), creative_id=video_id)

    def set_status(self, level: Level, external_id: str, status: DeliveryStatus) -> None:
        if level == "account":
            raise ValueError("Hesap durumu API ile değiştirilmez.")
        path, key = STATUS_PATHS[level]
        self._post(path, {key: [external_id], "operation_status": STATUS[status]})

    def set_daily_budget(self, level: Level, external_id: str, amount: Decimal) -> None:
        if level == "ad_set":
            self._post("/adgroup/budget/update/", {"budget": [{"adgroup_id": external_id, "budget": float(amount)}]})
        elif level == "campaign":
            self._post("/campaign/update/", {"campaign_id": external_id, "budget": float(amount)})
        else:
            raise ValueError("Bütçe yalnızca kampanya veya reklam grubu seviyesinde değiştirilebilir.")


def _dec(v: Any) -> Decimal:
    if v in (None, "", "-"):
        return Decimal("0")
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001 - platform bazen metin döndürür
        return Decimal("0")
