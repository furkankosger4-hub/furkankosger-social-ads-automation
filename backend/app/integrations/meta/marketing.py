"""Meta Marketing API (Graph API) istemcisi.

⚠️ Doğrulama notu: Bu dosyadaki uç nokta ve alan adları yazım sırasında resmi dokümana
erişilemediği için bilgiye dayanır. Canlıya geçmeden önce bir test reklam hesabında
(``DRY_RUN=true`` + gerçek kimlik bilgileri = gölge mod: okumalar gerçek, yazmalar simüle)
ve ardından tek bir PAUSED kampanya oluşturarak doğrulanmalıdır. Platforma özgü tüm
eşlemeler aşağıdaki sabitlerde toplanmıştır.

Güvenlik: Bu istemci her şeyi PAUSED oluşturur; ``status`` parametresi dışarıdan verilemez.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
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

log = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.facebook.com"

# --- Platform eşlemeleri (sandbox'ta doğrulanmalı) ----------------------------
OBJECTIVES = {
    "sales": "OUTCOME_SALES", "leads": "OUTCOME_LEADS", "traffic": "OUTCOME_TRAFFIC",
    "engagement": "OUTCOME_ENGAGEMENT", "awareness": "OUTCOME_AWARENESS", "app_promotion": "OUTCOME_APP_PROMOTION",
}
OPTIMIZATION = {
    "conversions": ("OFFSITE_CONVERSIONS", "IMPRESSIONS"),
    "link_clicks": ("LINK_CLICKS", "IMPRESSIONS"),
    "reach": ("REACH", "IMPRESSIONS"),
}
LEVEL_PARAM = {"account": "account", "campaign": "campaign", "ad_set": "adset", "ad": "ad"}
LEVEL_ID_FIELD = {"campaign": "campaign_id", "ad_set": "adset_id", "ad": "ad_id"}
PURCHASE_ACTION_TYPES = ("purchase", "offsite_conversion.fb_pixel_purchase", "omni_purchase")
INSIGHT_FIELDS = ("account_id,campaign_id,adset_id,ad_id,spend,impressions,reach,clicks,inline_link_clicks,"
                  "frequency,actions,action_values,video_play_actions,account_currency,date_start")
RATE_LIMIT_CODES = {4, 17, 32, 613} | set(range(80000, 80015))
TRANSIENT_CODES = {1, 2}
AUTH_CODES = {190, 102, 10, 200}
# Çoğu para birimi için Meta bütçeleri "minor unit" (kuruş) cinsinden ister.
MINOR_UNIT_FACTOR = {"JPY": 1, "KRW": 1, "CLP": 1, "VND": 1, "HUF": 1, "TWD": 1, "ISK": 1}


def parse_meta_error(resp: httpx.Response, body: Any) -> PlatformError | None:
    if not (isinstance(body, dict) and "error" in body):
        return None
    e = body["error"]
    code = e.get("code")
    msg = f"Meta API hatası {code}/{e.get('error_subcode')}: {e.get('message')} (fbtrace_id={e.get('fbtrace_id')})"
    if code in AUTH_CODES:
        return PlatformAuthError(msg, status=resp.status_code, code=code, payload=body, platform="meta")
    if code in RATE_LIMIT_CODES:
        return PlatformRateLimitError(msg, status=resp.status_code, code=code, retryable=True, payload=body,
                                      platform="meta")
    retryable = bool(e.get("is_transient")) or code in TRANSIENT_CODES or resp.status_code >= 500
    return PlatformError(msg, status=resp.status_code, code=code, retryable=retryable, payload=body, platform="meta")


def usage_pct(resp: httpx.Response) -> float:
    """X-App-Usage / X-Business-Use-Case-Usage başlıklarındaki en yüksek kullanım yüzdesi."""
    peak = 0.0
    for header in ("x-app-usage", "x-ad-account-usage", "x-business-use-case-usage"):
        raw = resp.headers.get(header)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        stack: list[Any] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                for k, v in item.items():
                    if isinstance(v, (int, float)) and k in {"call_count", "total_time", "total_cputime",
                                                             "acc_id_util_pct"}:
                        peak = max(peak, float(v))
                    elif isinstance(v, (dict, list)):
                        stack.append(v)
            elif isinstance(item, list):
                stack.extend(item)
    return peak


class MetaAdsClient:
    platform = "meta"
    is_simulated = False

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] | None = None) -> None:
        if not settings.meta_ad_account_id or not settings.meta_system_user_token.get_secret_value():
            raise ValueError("META_AD_ACCOUNT_ID ve META_SYSTEM_USER_TOKEN gerekli.")
        self.settings = settings
        acc = settings.meta_ad_account_id
        self.account = acc if acc.startswith("act_") else f"act_{acc}"
        token = settings.meta_system_user_token.get_secret_value()
        secret = settings.meta_app_secret.get_secret_value()
        self._proof = hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest() if secret else None
        self._currency = settings.currency
        import time as _time

        self._sleep = sleep or _time.sleep
        self.http = HttpClient(
            platform="meta",
            base_url=f"{GRAPH_BASE}/{settings.meta_graph_api_version}",
            policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                               settings.http_backoff_max_seconds),
            timeout=settings.http_timeout_seconds,
            default_headers={"Authorization": f"Bearer {token}"},
            error_parser=parse_meta_error,
            transport=transport,
            sleep=self._sleep,
            on_response=self._throttle,
        )

    # --- yardımcılar -------------------------------------------------------
    def _throttle(self, resp: httpx.Response) -> None:
        pct = usage_pct(resp)
        if pct >= 90:
            log.warning("Meta API kullanımı %%%.0f — 30 sn yavaşlatılıyor", pct)
            self._sleep(30)
        elif pct >= 75:
            self._sleep(3)

    def _params(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        p = dict(extra or {})
        if self._proof:
            p["appsecret_proof"] = self._proof
        return p

    def _post(self, path: str, data: dict[str, Any]) -> Any:
        encoded = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in data.items() if v is not None}
        return self.http.post(path, data=self._params(encoded))

    def to_minor(self, amount: Decimal) -> int:
        factor = MINOR_UNIT_FACTOR.get(self._currency, 100)
        return int((amount * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def from_minor(self, value: Any) -> Decimal | None:
        if value in (None, ""):
            return None
        return Decimal(str(value)) / MINOR_UNIT_FACTOR.get(self._currency, 100)

    # --- okuma ---------------------------------------------------------------
    def get_account_info(self) -> AccountInfo:
        body = self.http.get(f"/{self.account}", params=self._params(
            {"fields": "account_id,currency,timezone_name,spend_cap,amount_spent,account_status"}))
        self._currency = body.get("currency", self._currency)
        spend_cap = self.from_minor(body.get("spend_cap"))
        return AccountInfo(
            external_id=self.account, currency=self._currency, timezone=body.get("timezone_name", ""),
            spend_cap=spend_cap if spend_cap else None, amount_spent=self.from_minor(body.get("amount_spent")),
            status=str(body.get("account_status")),
        )

    def get_insights(self, level: Level, since: date, until: date) -> list[InsightRow]:
        params = self._params({
            "level": LEVEL_PARAM[level], "fields": INSIGHT_FIELDS, "time_increment": 1, "limit": 500,
            "time_range": json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
        })
        rows: list[InsightRow] = []
        while True:
            body = self.http.get(f"/{self.account}/insights", params=params)
            for item in body.get("data", []):
                rows.append(self._insight(level, item))
            after = (body.get("paging") or {}).get("cursors", {}).get("after")
            if not after or not (body.get("paging") or {}).get("next"):
                return rows
            params = {**params, "after": after}

    def _insight(self, level: Level, item: dict[str, Any]) -> InsightRow:
        ext = self.account if level == "account" else str(item.get(LEVEL_ID_FIELD[level]))
        return InsightRow(
            level=level, external_id=ext, day=date.fromisoformat(item["date_start"]),
            spend=Decimal(str(item.get("spend", "0"))),
            impressions=int(item.get("impressions", 0) or 0),
            reach=int(item.get("reach", 0) or 0),
            clicks=int(item.get("inline_link_clicks", item.get("clicks", 0)) or 0),
            conversions=_action_value(item.get("actions")),
            conversion_value=_action_value(item.get("action_values")),
            frequency=Decimal(str(item["frequency"])) if item.get("frequency") else None,
            video_views=int(_action_value(item.get("video_play_actions"), ("video_view",))),
            currency=item.get("account_currency", self._currency), raw=item,
        )

    # --- yazma (hepsi PAUSED) ---------------------------------------------
    def create_campaign(self, spec: CampaignSpec) -> str:
        data: dict[str, Any] = {
            "name": spec.name, "objective": OBJECTIVES[spec.objective], "status": "PAUSED",
            "special_ad_categories": spec.special_ad_categories, "buying_type": "AUCTION",
        }
        if spec.daily_budget is not None:
            data["daily_budget"] = self.to_minor(spec.daily_budget)
            data["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
        else:
            # Ad set bütçeli kampanyalarda yeni API sürümleri bu alanı açıkça ister.
            data["is_adset_budget_sharing_enabled"] = False
        return str(self._post(f"/{self.account}/campaigns", data)["id"])

    def create_ad_set(self, spec: AdSetSpec) -> str:
        goal, billing = OPTIMIZATION.get(spec.optimization_goal, OPTIMIZATION["conversions"])
        data: dict[str, Any] = {
            "name": spec.name, "campaign_id": spec.campaign_external_id, "status": "PAUSED",
            "optimization_goal": goal, "billing_event": billing, "targeting": spec.targeting,
            "start_time": spec.start_at.isoformat() if spec.start_at else None,
            "end_time": spec.end_at.isoformat() if spec.end_at else None,
        }
        if spec.daily_budget is not None:
            data["daily_budget"] = self.to_minor(spec.daily_budget)
            data["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
        if goal == "OFFSITE_CONVERSIONS":
            if not self.settings.meta_pixel_id:
                raise ValueError("Dönüşüm optimizasyonu için META_PIXEL_ID gerekli.")
            data["promoted_object"] = {"pixel_id": self.settings.meta_pixel_id, "custom_event_type": "PURCHASE"}
        return str(self._post(f"/{self.account}/adsets", data)["id"])

    def create_ad(self, spec: AdSpec) -> CreatedAd:
        cta = {"type": spec.cta, "value": {"link": spec.destination_url}}
        if spec.media_type == "video":
            if not spec.media_url:
                raise ValueError("Video reklam için media_url gerekli.")
            video_id = self._post(f"/{self.account}/advideos", {"file_url": spec.media_url})["id"]
            story = {"page_id": self.settings.meta_page_id, "video_data": {
                "video_id": video_id, "message": spec.primary_text, "title": spec.headline,
                "link_description": spec.description, "call_to_action": cta}}
        else:
            link_data: dict[str, Any] = {"link": spec.destination_url, "message": spec.primary_text,
                                         "name": spec.headline, "description": spec.description,
                                         "call_to_action": cta}
            if spec.media_url:
                link_data["picture"] = spec.media_url
            story = {"page_id": self.settings.meta_page_id, "link_data": link_data}
        if self.settings.meta_instagram_business_id:
            story["instagram_user_id"] = self.settings.meta_instagram_business_id
        creative = self._post(f"/{self.account}/adcreatives", {
            "name": f"{spec.name} · creative", "object_story_spec": story, "url_tags": spec.url_tags})
        ad = self._post(f"/{self.account}/ads", {"name": spec.name, "adset_id": spec.ad_set_external_id,
                                                  "creative": {"creative_id": creative["id"]}, "status": "PAUSED"})
        return CreatedAd(ad_id=str(ad["id"]), creative_id=str(creative["id"]))

    def set_status(self, level: Level, external_id: str, status: DeliveryStatus) -> None:
        if level == "account":
            raise ValueError("Hesap durumu API ile değiştirilmez.")
        self._post(f"/{external_id}", {"status": status})

    def set_daily_budget(self, level: Level, external_id: str, amount: Decimal) -> None:
        if level not in ("campaign", "ad_set"):
            raise ValueError("Bütçe yalnızca kampanya veya reklam seti seviyesinde değiştirilebilir.")
        self._post(f"/{external_id}", {"daily_budget": self.to_minor(amount)})

    def set_account_spend_cap(self, amount: Decimal) -> None:
        """Hesap harcama limiti — yazılım hatasına karşı platform tarafı ikinci kilit."""
        self._post(f"/{self.account}", {"spend_cap": self.to_minor(amount)})


def _action_value(actions: Any, types: tuple[str, ...] = PURCHASE_ACTION_TYPES) -> Decimal:
    """Öncelik sırasındaki ilk eşleşen aksiyon tipini alır (çift sayımı önler)."""
    if not actions:
        return Decimal("0")
    by_type = {a.get("action_type"): a.get("value") for a in actions if isinstance(a, dict)}
    for t in types:
        if t in by_type and by_type[t] is not None:
            return Decimal(str(by_type[t]))
    return Decimal("0")
