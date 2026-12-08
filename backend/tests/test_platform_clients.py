"""HTTP katmanı (retry/backoff/rate-limit), Meta/TikTok istemcileri, CAPI doğrulama ve UTM (DB gerekmez)."""

from __future__ import annotations

import json
import time
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.core.config import Settings
from app.core.http import HttpClient, PlatformAuthError, PlatformError, PlatformRateLimitError, RetryPolicy
from app.integrations.ads.base import AdSetSpec, AdSpec, CampaignSpec
from app.integrations.ads.factory import get_ad_platform, reset_simulators
from app.integrations.ads.mock import DryRunAdPlatform, SimulatedAdPlatform
from app.integrations.meta.ad_library import MetaAdLibraryClient
from app.integrations.meta.capi import MetaCapiClient, build_event, normalize_phone, validate_event
from app.integrations.meta.marketing import MetaAdsClient
from app.integrations.tiktok.marketing import TikTokAdsClient
from app.utils.utm import UtmError, apply_utm, build_utm, slugify, url_tags


class Recorder:
    """Sıralı yanıt veren httpx MockTransport; istekleri kaydeder."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def form(self, i: int) -> dict[str, Any]:
        raw = parse_qs(self.requests[i].content.decode())
        return {k: (json.loads(v[0]) if v[0][:1] in "[{" else v[0]) for k, v in raw.items()}


def ok(body: Any, **headers: str) -> httpx.Response:
    return httpx.Response(200, json=body, headers=headers)


@pytest.fixture
def sleeps() -> list[float]:
    return []


def meta_settings(**kw: Any) -> Settings:
    base = dict(meta_ad_account_id="123", meta_system_user_token="tok", meta_app_secret="sec",
                meta_pixel_id="px1", meta_page_id="pg1", meta_capi_access_token="capi")
    return Settings(_env_file=None, **{**base, **kw})  # type: ignore[arg-type]


def tiktok_settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, tiktok_advertiser_id="adv1", tiktok_ads_access_token="ttok",  # type: ignore[arg-type]
                    tiktok_pixel_code="ttpx", tiktok_identity_id="id1", **kw)


# --------------------------------------------------------------------------- HTTP
def _client(rec: Recorder, sleeps: list[float], retries: int = 3) -> HttpClient:
    return HttpClient(platform="t", base_url="https://api.test", policy=RetryPolicy(retries, 1.0, 8.0),
                      transport=rec.transport, sleep=sleeps.append, rand=lambda: 1.0)


def test_http_retries_5xx_with_exponential_backoff(sleeps: list[float]) -> None:
    rec = Recorder(httpx.Response(500), httpx.Response(503), ok({"ok": True}))
    assert _client(rec, sleeps).get("/x") == {"ok": True}
    assert sleeps == [1.0, 2.0]


def test_http_honours_retry_after_and_caps_backoff(sleeps: list[float]) -> None:
    rec = Recorder(httpx.Response(429, headers={"retry-after": "120"}), httpx.Response(429), httpx.Response(429),
                   httpx.Response(429), ok({}))
    _client(rec, sleeps, retries=4).get("/x")
    assert sleeps == [8.0, 2.0, 4.0, 8.0]  # Retry-After max'a kırpılır; üstel artış da max_seconds ile sınırlı


def test_http_gives_up_after_max_retries(sleeps: list[float]) -> None:
    rec = Recorder(*[httpx.Response(502) for _ in range(4)])
    with pytest.raises(PlatformError) as exc:
        _client(rec, sleeps, retries=3).get("/x")
    assert exc.value.status == 502 and len(rec.requests) == 4


def test_http_does_not_retry_client_errors(sleeps: list[float]) -> None:
    rec = Recorder(httpx.Response(400, json={"e": 1}))
    with pytest.raises(PlatformError):
        _client(rec, sleeps).get("/x")
    assert sleeps == [] and len(rec.requests) == 1


def test_http_retries_network_errors(sleeps: list[float]) -> None:
    rec = Recorder(httpx.ConnectError("boom"), ok({"a": 1}))
    assert _client(rec, sleeps).get("/x") == {"a": 1}


def test_full_jitter_delay_bounds() -> None:
    p = RetryPolicy(5, 1.0, 60.0)
    assert p.delay(3, None, lambda: 0.5) == 4.0
    assert p.delay(10, None, lambda: 1.0) == 60.0


# --------------------------------------------------------------------------- Meta
def test_meta_creates_everything_paused_with_minor_units(sleeps: list[float]) -> None:
    rec = Recorder(ok({"id": "c1"}), ok({"id": "s1"}), ok({"id": "cr1"}), ok({"id": "ad1"}))
    m = MetaAdsClient(meta_settings(), transport=rec.transport, sleep=sleeps.append)
    assert m.create_campaign(CampaignSpec("K", "sales")) == "c1"
    assert m.create_ad_set(AdSetSpec("c1", "S", Decimal("123.45"), {"geo_locations": {"countries": ["TR"]}})) == "s1"
    created = m.create_ad(AdSpec("s1", "A", "Başlık", "Metin", None, "SHOP_NOW", "https://example.com/u?x=1",
                                 "ad_id={{ad.id}}"))
    assert created.ad_id == "ad1" and created.creative_id == "cr1"
    camp, adset, creative, ad = (rec.form(i) for i in range(4))
    assert camp["status"] == "PAUSED" and camp["objective"] == "OUTCOME_SALES"
    assert camp["is_adset_budget_sharing_enabled"] == "false"  # Graph API "false" bekler
    assert adset["status"] == "PAUSED" and adset["daily_budget"] == "12345"
    assert adset["promoted_object"] == {"pixel_id": "px1", "custom_event_type": "PURCHASE"}
    assert creative["url_tags"] == "ad_id={{ad.id}}"
    assert ad["status"] == "PAUSED"
    assert all("appsecret_proof" in rec.form(i) for i in range(4))
    assert rec.requests[0].headers["authorization"] == "Bearer tok"
    assert "tok" not in str(rec.requests[0].url)  # token URL'de taşınmaz


def test_meta_insights_paginate_and_prefer_single_purchase_type(sleeps: list[float]) -> None:
    row = {"adset_id": "s1", "date_start": "2026-12-01", "spend": "100.50", "impressions": "2000", "reach": "1500",
           "inline_link_clicks": "40", "frequency": "1.33",
           "actions": [{"action_type": "omni_purchase", "value": "5"}, {"action_type": "purchase", "value": "4"}],
           "action_values": [{"action_type": "purchase", "value": "1200"}]}
    rec = Recorder(ok({"data": [row], "paging": {"cursors": {"after": "AA"}, "next": "https://n"}}),
                   ok({"data": [{**row, "date_start": "2026-12-02"}], "paging": {"cursors": {}}}))
    rows = MetaAdsClient(meta_settings(), transport=rec.transport, sleep=sleeps.append).get_insights(
        "ad_set", date(2026, 12, 1), date(2026, 12, 2))
    assert [r.day.day for r in rows] == [1, 2]
    r = rows[0]
    assert (r.external_id, r.spend, r.clicks, r.conversions, r.conversion_value, r.frequency) == (
        "s1", Decimal("100.50"), 40, Decimal("4"), Decimal("1200"), Decimal("1.33"))
    assert parse_qs(urlparse(str(rec.requests[1].url)).query)["after"] == ["AA"]


@pytest.mark.parametrize(("code", "exc_type", "retryable"), [
    (190, PlatformAuthError, False), (17, PlatformRateLimitError, True), (100, PlatformError, False),
])
def test_meta_error_classification(code: int, exc_type: type, retryable: bool, sleeps: list[float]) -> None:
    body = {"error": {"code": code, "message": "x", "fbtrace_id": "t"}}
    rec = Recorder(*[httpx.Response(400, json=body) for _ in range(10)])
    with pytest.raises(exc_type) as exc:
        MetaAdsClient(meta_settings(http_max_retries=2), transport=rec.transport, sleep=sleeps.append).set_status(
            "ad_set", "s1", "PAUSED")
    assert exc.value.retryable is retryable
    assert len(rec.requests) == (3 if retryable else 1)


def test_meta_throttles_on_high_usage_header(sleeps: list[float]) -> None:
    rec = Recorder(ok({"success": True}, **{"x-business-use-case-usage": json.dumps(
        {"123": [{"call_count": 92, "total_time": 10}]})}))
    MetaAdsClient(meta_settings(), transport=rec.transport, sleep=sleeps.append).set_status("ad", "a", "PAUSED")
    assert sleeps == [30]


def test_meta_requires_pixel_for_conversion_optimisation(sleeps: list[float]) -> None:
    m = MetaAdsClient(meta_settings(meta_pixel_id=""), transport=Recorder().transport, sleep=sleeps.append)
    with pytest.raises(ValueError, match="PIXEL"):
        m.create_ad_set(AdSetSpec("c", "S", Decimal("10"), {}))


# --------------------------------------------------------------------------- TikTok
def test_tiktok_envelope_errors_and_disable_status(sleeps: list[float]) -> None:
    rec = Recorder(ok({"code": 0, "data": {"campaign_id": 77}}), ok({"code": 40001, "message": "bad token"}))
    t = TikTokAdsClient(tiktok_settings(), transport=rec.transport, sleep=sleeps.append)
    assert t.create_campaign(CampaignSpec("K", "traffic", Decimal("50"))) == "77"
    body = json.loads(rec.requests[0].content)
    assert body["operation_status"] == "DISABLE" and body["budget"] == 50.0 and body["advertiser_id"] == "adv1"
    assert rec.requests[0].headers["access-token"] == "ttok"
    with pytest.raises(PlatformAuthError):
        t.set_status("ad_set", "g1", "PAUSED")


def test_tiktok_rate_limit_code_is_retried(sleeps: list[float]) -> None:
    rec = Recorder(ok({"code": 40100, "message": "qps"}), ok({"code": 0, "data": {}}))
    TikTokAdsClient(tiktok_settings(), transport=rec.transport, sleep=sleeps.append).set_status("ad", "a1", "PAUSED")
    assert len(sleeps) == 1 and json.loads(rec.requests[1].content)["operation_status"] == "DISABLE"


def test_tiktok_insights_value_from_roas(sleeps: list[float]) -> None:
    item = {"dimensions": {"adgroup_id": "g1", "stat_time_day": "2026-12-01 00:00:00"},
            "metrics": {"spend": "200", "impressions": "5000", "clicks": "80", "complete_payment": "3",
                        "complete_payment_roas": "2.5", "reach": "4000", "frequency": "1.25"}}
    rec = Recorder(ok({"code": 0, "data": {"list": [item], "page_info": {"total_page": 1}}}))
    rows = TikTokAdsClient(tiktok_settings(), transport=rec.transport, sleep=sleeps.append).get_insights(
        "ad_set", date(2026, 12, 1), date(2026, 12, 1))
    assert rows[0].conversion_value == Decimal("500.00") and rows[0].conversions == Decimal("3")


def test_tiktok_ad_requires_video_and_short_text(sleeps: list[float]) -> None:
    t = TikTokAdsClient(tiktok_settings(), transport=Recorder().transport, sleep=sleeps.append)
    with pytest.raises(ValueError, match="video"):
        t.create_ad(AdSpec("g", "A", "h", "kısa", None, "SHOP_NOW", "https://e.com"))
    with pytest.raises(ValueError, match="100"):
        t.create_ad(AdSpec("g", "A", "h", "x" * 101, None, "SHOP_NOW", "https://e.com", None, "https://v", "video"))


# --------------------------------------------------------------------------- DRY_RUN istemci seçimi
def test_factory_dry_run_modes() -> None:
    reset_simulators()
    assert isinstance(get_ad_platform(Settings(_env_file=None), "meta"), SimulatedAdPlatform)
    shadow = get_ad_platform(meta_settings(), "meta")
    assert isinstance(shadow, DryRunAdPlatform) and isinstance(shadow.inner, MetaAdsClient)
    ext = shadow.create_campaign(CampaignSpec("K", "sales"))
    assert ext.startswith("dryrun_campaign_") and shadow.writes[0][0] == "campaign"
    with pytest.raises(ValueError):
        get_ad_platform(Settings(_env_file=None, enabled_ad_platforms=["meta"]), "tiktok")


# --------------------------------------------------------------------------- CAPI
def test_capi_event_hashes_pii_and_validates() -> None:
    ev = build_event(event_name="Purchase", event_source_url="https://example.com/ok", email=" Ali@Example.COM ",
                     phone="0532 123 45 67", value=Decimal("349.90"), currency="try", fbp="fb.1.1.1")
    assert ev["user_data"]["em"][0] == __import__("hashlib").sha256(b"ali@example.com").hexdigest()
    assert normalize_phone("0532 123 45 67") == "905321234567"
    assert validate_event(ev).ok


@pytest.mark.parametrize(("mutate", "field"), [
    (lambda e: e.update(event_time=int(time.time()) - 8 * 86400), "event_time"),
    (lambda e: e.update(event_time=int(time.time()) + 3600), "event_time"),
    (lambda e: e.pop("event_id"), "event_id"),
    (lambda e: e.pop("event_source_url"), "event_source_url"),
    (lambda e: e["user_data"].update(em=["ali@example.com"]), "user_data.em"),
    (lambda e: e["custom_data"].update(value=0), "custom_data.value"),
    (lambda e: e.update(user_data={}), "user_data"),
])
def test_capi_validation_errors(mutate: Any, field: str) -> None:
    ev = build_event(event_name="Purchase", event_source_url="https://e.com", email="a@b.co", value=Decimal("10"),
                     currency="TRY")
    mutate(ev)
    v = validate_event(ev)
    assert not v.ok and field in [i.field for i in v.issues if i.severity == "error"]


def test_capi_dry_run_never_sends_and_skips_invalid() -> None:
    rec = Recorder()
    client = MetaCapiClient(meta_settings(), transport=rec.transport)
    good = build_event(event_name="Lead", event_source_url="https://e.com", email="a@b.co")
    bad = {**good, "event_id": "bad", "event_source_url": None}
    res = client.send([good, bad])
    assert res["sent"] == 1 and res["simulated"] and "bad" in res["invalid"] and rec.requests == []


def test_capi_live_reports_partial_acceptance() -> None:
    rec = Recorder(ok({"events_received": 1, "fbtrace_id": "z"}))
    s = meta_settings(dry_run=False, live_mode_confirmation="I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT",
                      secret_key="x" * 40, llm_mode="auto")
    events = [build_event(event_name="Lead", event_source_url="https://e.com", email=f"{i}@b.co") for i in "ab"]
    res = MetaCapiClient(s, transport=rec.transport).send(events, test_event_code="TEST1")
    assert res["events_received"] == 1 and "warning" in res
    assert json.loads(rec.requests[0].content)["test_event_code"] == "TEST1"


def test_ad_library_query_shape(sleeps: list[float]) -> None:
    rec = Recorder(ok({"data": [{"page_name": "Rakip", "ad_creative_bodies": ["Metin"],
                                 "ad_delivery_start_time": "2026-11-01", "ad_snapshot_url": "https://s"}]}))
    ads = MetaAdLibraryClient(meta_settings(), transport=rec.transport, sleep=sleeps.append).search(page_ids=["9"])
    q = parse_qs(urlparse(str(rec.requests[0].url)).query)
    assert q["ad_reached_countries"] == ['["TR"]'] and q["search_page_ids"] == ["9"]
    assert ads[0].page_name == "Rakip" and ads[0].bodies == ["Metin"]


# --------------------------------------------------------------------------- UTM
def test_utm_build_and_apply() -> None:
    utm = build_utm(platform="meta", campaign_name="Kış İndirimi Şölen", campaign_id="12345678-aaaa",
                    ad_set_name="Geniş Kitle", variant_label="B", angle="social_proof", creative_id="abcdef12-0000")
    assert utm == {"utm_source": "facebook", "utm_medium": "paid_social", "utm_campaign": "kis-indirimi-solen-12345678",
                   "utm_term": "genis-kitle", "utm_content": "b-social-proof-abcdef12"}
    url = apply_utm("https://www.example.com/urun?renk=mavi", utm, allowed_hosts={"example.com"})
    q = parse_qs(urlparse(url).query)
    assert q["renk"] == ["mavi"] and q["utm_term"] == ["genis-kitle"]
    assert url_tags("tiktok", {}) == "ad_id=__CID__&adset_id=__AID__&campaign_id=__CAMPAIGN_ID__"
    assert slugify("ÇĞİÖŞÜ çğıöşü!") == "cgiosu-cgiosu"


@pytest.mark.parametrize(("url", "msg"), [
    ("http://example.com", "https"), ("https://evil.com/x", "alan adında"),
    ("https://example.com/?utm_source=google", "utm_source"),
])
def test_utm_rejects_unsafe_urls(url: str, msg: str) -> None:
    with pytest.raises(UtmError, match=msg):
        apply_utm(url, {"utm_source": "facebook"}, allowed_hosts={"example.com"})
