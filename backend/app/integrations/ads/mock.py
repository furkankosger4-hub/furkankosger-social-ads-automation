"""DRY_RUN için reklam platformları.

- ``SimulatedAdPlatform``: Kimlik bilgisi yokken kullanılan, bellek içi deterministik
  simülatör. Reklam setlerine performans profili atanır (kazanan / kaybeden / yorgun / ortalama);
  ``advance_day`` her gün için gerçekçi metrik üretir. Uçtan uca DRY_RUN testleri bunu kullanır.
- ``DryRunAdPlatform``: Kimlik bilgisi varken DRY_RUN'da kullanılan "gölge mod":
  okumalar gerçek API'ye gider, tüm yazmalar kaydedilir ama platforma gönderilmez.
"""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from app.integrations.ads.base import (
    AccountInfo,
    AdPlatformClient,
    AdSetSpec,
    AdSpec,
    CampaignSpec,
    CreatedAd,
    DeliveryStatus,
    InsightRow,
    Level,
)

Profile = Literal["winner", "loser", "fatigued", "average"]

Q2 = Decimal("0.01")
AD_WEIGHTS = [Decimal("1.25"), Decimal("1.0"), Decimal("0.75")]


@dataclass
class PerformanceProfile:
    cpm: Decimal                 # 1000 gösterim maliyeti
    ctr: Decimal                 # link tıklama oranı (oran, % değil)
    cvr: Decimal                 # tıklama -> satın alma
    aov: Decimal                 # ortalama sipariş tutarı
    base_frequency: Decimal
    frequency_growth: Decimal = Decimal("0")   # gün başına frekans artışı
    ctr_decay: Decimal = Decimal("0")          # gün başına CTR kaybı (oran)
    delivery: Decimal = Decimal("0.95")        # bütçenin harcanan kısmı


PROFILES: dict[str, PerformanceProfile] = {
    "winner": PerformanceProfile(Decimal("60"), Decimal("0.022"), Decimal("0.04"), Decimal("300"), Decimal("1.4"),
                                 Decimal("0.05")),
    "loser": PerformanceProfile(Decimal("70"), Decimal("0.008"), Decimal("0"), Decimal("300"), Decimal("1.3")),
    "fatigued": PerformanceProfile(Decimal("55"), Decimal("0.03"), Decimal("0.035"), Decimal("300"), Decimal("2.4"),
                                   Decimal("0.35"), Decimal("0.10")),
    "average": PerformanceProfile(Decimal("65"), Decimal("0.016"), Decimal("0.03"), Decimal("300"), Decimal("1.6"),
                                  Decimal("0.05")),
}


@dataclass
class _Entity:
    level: Level
    external_id: str
    parent: str | None
    name: str
    status: DeliveryStatus = "PAUSED"
    daily_budget: Decimal | None = None
    profile: str = "average"
    active_days: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class SimulatedAdPlatform:
    is_simulated = True

    def __init__(self, platform: str = "meta", currency: str = "TRY", account_id: str = "sim_account") -> None:
        self.platform = platform
        self.currency = currency
        self.account_id = account_id
        self.entities: dict[str, _Entity] = {}
        self.rows: list[InsightRow] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._ids = itertools.count(1)
        self._profile_by_name: dict[str, str] = {}

    # --- simülasyon kontrolü ------------------------------------------------
    def assign_profile(self, ad_set_name_contains: str, profile: Profile) -> None:
        """Adı bu metni içeren (gelecekteki ve mevcut) reklam setlerine profil atar."""
        self._profile_by_name[ad_set_name_contains] = profile
        for e in self.entities.values():
            if e.level == "ad_set" and ad_set_name_contains in e.name:
                e.profile = profile

    def _id(self, prefix: str) -> str:
        # Süreçler arası benzersiz: api, worker ve CLI ayrı simülatör örnekleri tutar ama aynı DB'yi paylaşır.
        return f"sim_{prefix}_{next(self._ids)}_{uuid.uuid4().hex[:8]}"

    def _entity(self, level: Level, external_id: str) -> _Entity:
        """Başka bir süreçte (veya yeniden başlatmadan önce) oluşturulmuş varlıkları sahiplenir; böylece
        duraklatma/acil durdurma her süreçte çalışır. Bu süreçte bilinmeyen varlık için metrik üretilmez."""
        if external_id not in self.entities:
            self.entities[external_id] = _Entity(level, external_id, None, external_id)
        return self.entities[external_id]

    def advance_day(self, day: date) -> None:
        """Gün sonunda aktif reklam setleri ve reklamlar için metrik üretir."""
        for ad_set in [e for e in self.entities.values() if e.level == "ad_set"]:
            campaign = self.entities[ad_set.parent] if ad_set.parent else None
            if ad_set.status != "ACTIVE" or (campaign and campaign.status != "ACTIVE"):
                continue
            budget = ad_set.daily_budget or self._cbo_share(ad_set)
            if not budget:
                continue
            p = PROFILES[ad_set.profile]
            d = ad_set.active_days
            spend = (budget * p.delivery).quantize(Q2)
            impressions = int(spend / p.cpm * 1000)
            ctr = max(p.ctr * (1 - p.ctr_decay) ** d, Decimal("0.001"))
            clicks = int(Decimal(impressions) * ctr)
            conversions = (Decimal(clicks) * p.cvr).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            value = (conversions * p.aov).quantize(Q2)
            freq = (p.base_frequency + p.frequency_growth * d).quantize(Decimal("0.001"))
            reach = int(impressions / freq) if freq else impressions
            ad_set.active_days += 1
            self.rows.append(InsightRow("ad_set", ad_set.external_id, day, spend, impressions, reach, clicks,
                                        conversions, value, freq, currency=self.currency))
            ads = [a for a in self.entities.values() if a.level == "ad" and a.parent == ad_set.external_id
                   and a.status == "ACTIVE"]
            # Harcama/gösterim reklamlara eşit bölünür; tıklama ve dönüşüm, kreatif farkını temsil eden
            # ağırlıklarla (ortalaması 1) dağıtılır: 1. reklam daha iyi, sonuncusu daha zayıf.
            weights = AD_WEIGHTS[: len(ads)] if len(ads) <= len(AD_WEIGHTS) else [Decimal(1)] * len(ads)
            mean_w = sum(weights, Decimal(0)) / len(weights)
            for ad, w in zip(ads, weights, strict=True):
                n = Decimal(len(ads))
                share = w / mean_w / n
                self.rows.append(InsightRow(
                    "ad", ad.external_id, day, (spend / n).quantize(Q2), int(impressions / len(ads)),
                    int(reach / len(ads)), int(Decimal(clicks) * share), (conversions * share).quantize(Q2),
                    (value * share).quantize(Q2), freq, currency=self.currency))
        self._rollup(day)

    def _cbo_share(self, ad_set: _Entity) -> Decimal | None:
        camp = self.entities.get(ad_set.parent or "")
        if not camp or not camp.daily_budget:
            return None
        siblings = [e for e in self.entities.values() if e.level == "ad_set" and e.parent == camp.external_id
                    and e.status == "ACTIVE"]
        return (camp.daily_budget / len(siblings)).quantize(Q2) if siblings else None

    def _rollup(self, day: date) -> None:
        today = [r for r in self.rows if r.day == day and r.level == "ad_set"]
        by_campaign: dict[str, list[InsightRow]] = {}
        for r in today:
            by_campaign.setdefault(self.entities[r.external_id].parent or "", []).append(r)
        for cid, rs in by_campaign.items():
            self.rows.append(_sum_rows("campaign", cid, day, rs, self.currency))
        if today:
            self.rows.append(_sum_rows("account", self.account_id, day, today, self.currency))

    # --- AdPlatformClient ----------------------------------------------------
    def get_account_info(self) -> AccountInfo:
        return AccountInfo(self.account_id, self.currency, "Europe/Istanbul", None, None, "ACTIVE")

    def create_campaign(self, spec: CampaignSpec) -> str:
        ext = self._id("c")
        self.entities[ext] = _Entity("campaign", ext, None, spec.name, daily_budget=spec.daily_budget)
        self.calls.append(("create_campaign", {"id": ext, "name": spec.name}))
        return ext

    def create_ad_set(self, spec: AdSetSpec) -> str:
        self._entity("campaign", spec.campaign_external_id)
        ext = self._id("as")
        profile = next((p for k, p in self._profile_by_name.items() if k in spec.name), "average")
        self.entities[ext] = _Entity("ad_set", ext, spec.campaign_external_id, spec.name,
                                     daily_budget=spec.daily_budget, profile=profile)
        self.calls.append(("create_ad_set", {"id": ext, "name": spec.name}))
        return ext

    def create_ad(self, spec: AdSpec) -> CreatedAd:
        self._entity("ad_set", spec.ad_set_external_id)
        ext = self._id("ad")
        self.entities[ext] = _Entity("ad", ext, spec.ad_set_external_id, spec.name,
                                     extra={"url": spec.destination_url, "url_tags": spec.url_tags})
        self.calls.append(("create_ad", {"id": ext, "name": spec.name, "url": spec.destination_url}))
        return CreatedAd(ext, self._id("cr"))

    def set_status(self, level: Level, external_id: str, status: DeliveryStatus) -> None:
        self._entity(level, external_id).status = status
        self.calls.append(("set_status", {"id": external_id, "status": status}))

    def set_daily_budget(self, level: Level, external_id: str, amount: Decimal) -> None:
        self._entity(level, external_id).daily_budget = amount
        self.calls.append(("set_daily_budget", {"id": external_id, "amount": str(amount)}))

    def get_insights(self, level: Level, since: date, until: date) -> list[InsightRow]:
        return [r for r in self.rows if r.level == level and since <= r.day <= until]


def _sum_rows(level: Level, ext: str, day: date, rs: list[InsightRow], currency: str) -> InsightRow:
    imp = sum(r.impressions for r in rs)
    reach = sum(r.reach for r in rs)
    return InsightRow(level, ext, day, sum((r.spend for r in rs), Decimal("0")), imp, reach,
                      sum(r.clicks for r in rs), sum((r.conversions for r in rs), Decimal("0")),
                      sum((r.conversion_value for r in rs), Decimal("0")),
                      (Decimal(imp) / reach).quantize(Decimal("0.001")) if reach else None, currency=currency)


class DryRunAdPlatform:
    """Gölge mod: okumalar gerçek, yazmalar yalnızca kaydedilir."""

    is_simulated = True

    def __init__(self, inner: AdPlatformClient) -> None:
        self.inner = inner
        self.platform = inner.platform
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def _fake(self, kind: str, **info: Any) -> str:
        ext = f"dryrun_{kind}_{uuid.uuid4().hex[:10]}"
        self.writes.append((kind, {"id": ext, **info}))
        return ext

    def get_account_info(self) -> AccountInfo:
        return self.inner.get_account_info()

    def get_insights(self, level: Level, since: date, until: date) -> list[InsightRow]:
        return self.inner.get_insights(level, since, until)

    def create_campaign(self, spec: CampaignSpec) -> str:
        return self._fake("campaign", name=spec.name)

    def create_ad_set(self, spec: AdSetSpec) -> str:
        return self._fake("ad_set", name=spec.name)

    def create_ad(self, spec: AdSpec) -> CreatedAd:
        return CreatedAd(self._fake("ad", name=spec.name, url=spec.destination_url), None)

    def set_status(self, level: Level, external_id: str, status: DeliveryStatus) -> None:
        self.writes.append(("set_status", {"level": level, "id": external_id, "status": status}))

    def set_daily_budget(self, level: Level, external_id: str, amount: Decimal) -> None:
        self.writes.append(("set_daily_budget", {"level": level, "id": external_id, "amount": str(amount)}))
