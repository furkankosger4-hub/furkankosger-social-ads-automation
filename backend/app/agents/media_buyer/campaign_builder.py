"""Onaylı kreatiflerden kampanya paketi kurar.

Akış: plan doğrulama → DB'de Campaign/AdSet/Ad (draft) → her reklama UTM → platformda PAUSED
kurulum (ActionGateway) → yayına alma onay talebi (LAUNCH_CAMPAIGN).

Varsayımlar (dokümante):
- Bütçe reklam seti seviyesindedir (ABO). Kural motoru her reklam setini ayrı ölçekler/durdurur;
  CBO'da tek reklam setini ölçeklemek mümkün olmadığı için varsayılan ABO seçildi.
- Her reklam seti, seçilen kreatif varyasyonlarının (A/B/C) her biri için bir reklam içerir;
  böylece açı testi aynı kitle içinde yapılır.
- Şimdilik yalnızca ``ad_copy`` tipindeki kreatifler reklama dönüştürülür (başlık/metin/CTA alanları
  bunlarda zorunlu). Görsel/video varlığı ``assets`` içinde herkese açık https ``url`` ile varsa reklama eklenir.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.brand import BrandConfig
from app.core.config import Settings
from app.db.enums import (
    ActorType,
    AdPlatform,
    CampaignObjective,
    ComplianceStatus,
    CreativeStatus,
    CreativeType,
    EntityStatus,
)
from app.db.models import Ad, AdSet, Campaign, Creative
from app.integrations.storage import public_media
from app.safety.gateway import ActionGateway, ActionResult, Actor
from app.utils.utm import UtmError, apply_utm, build_utm

AGENT_ID = "media_buyer_agent"
PLATFORM_SURFACES = {"meta": {"facebook", "instagram"}, "tiktok": {"tiktok"}}
TIKTOK_AD_TEXT_LIMIT = 100


class CampaignPlanError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class AdSetPlan:
    name: str
    daily_budget: Decimal
    targeting: dict[str, Any] = field(default_factory=dict)
    audience_hypothesis: str | None = None
    optimization_goal: str = "conversions"


@dataclass
class CampaignPlan:
    platform: str
    name: str
    objective: str
    ad_sets: list[AdSetPlan]
    creative_ids: list[uuid.UUID]
    landing_url: str | None = None
    hypothesis: str | None = None
    strategy_report_id: uuid.UUID | None = None
    special_ad_categories: list[str] = field(default_factory=list)


@dataclass
class BuildResult:
    campaign: Campaign
    push: ActionResult
    launch: ActionResult | None


class CampaignBuilder:
    def __init__(self, session: Session, settings: Settings, brand: BrandConfig, gateway: ActionGateway) -> None:
        self.session = session
        self.settings = settings
        self.brand = brand
        self.gateway = gateway

    def brand_hosts(self) -> set[str]:
        hosts = set()
        for url in (self.brand.brand.website_url, self.brand.brand.default_landing_url,
                    self.brand.brand.booking_or_product_url):
            host = (urlparse(str(url)).hostname or "").removeprefix("www.")
            if host:
                hosts.add(host)
        return hosts

    def _validate(self, plan: CampaignPlan) -> list[Creative]:
        problems: list[str] = []
        if plan.platform not in self.settings.enabled_ad_platforms:
            problems.append(f"Platform etkin değil: {plan.platform}")
        try:
            CampaignObjective(plan.objective)
        except ValueError:
            problems.append(f"Geçersiz hedef: {plan.objective}")
        if not plan.ad_sets:
            problems.append("En az bir reklam seti gerekli")
        names = [s.name for s in plan.ad_sets]
        if len(set(names)) != len(names):
            problems.append("Reklam seti adları benzersiz olmalı")
        total = sum((s.daily_budget for s in plan.ad_sets), Decimal("0"))
        for s in plan.ad_sets:
            if s.daily_budget <= 0:
                problems.append(f"'{s.name}' bütçesi pozitif olmalı")
        if total > self.settings.daily_spend_hard_cap:
            problems.append(f"Reklam seti bütçeleri toplamı {total} > günlük tavan {self.settings.daily_spend_hard_cap}")

        creatives = list(self.session.execute(
            select(Creative).where(Creative.id.in_(plan.creative_ids))).scalars()) if plan.creative_ids else []
        if not plan.creative_ids:
            problems.append("En az bir kreatif gerekli")
        if len(creatives) != len(set(plan.creative_ids)):
            problems.append("Bazı kreatifler bulunamadı")
        surfaces = PLATFORM_SURFACES.get(plan.platform, set())
        for c in creatives:
            tag = f"Kreatif {c.variant_label} ({c.id})"
            if c.status != CreativeStatus.APPROVED or c.compliance_status != ComplianceStatus.PASSED:
                problems.append(f"{tag} onaylı değil (durum {c.status.value}, uyumluluk {c.compliance_status.value})")
            if c.creative_type != CreativeType.AD_COPY:
                problems.append(f"{tag} reklam metni değil ({c.creative_type.value})")
            if not surfaces & set(c.target_platforms or []):
                problems.append(f"{tag} {plan.platform} yüzeyleri için üretilmemiş ({c.target_platforms})")
            if plan.platform == "tiktok":
                if len(c.primary_text or "") > TIKTOK_AD_TEXT_LIMIT:
                    problems.append(f"{tag} metni TikTok sınırı {TIKTOK_AD_TEXT_LIMIT} karakteri aşıyor")
                if not public_media(c.assets, "video"):
                    problems.append(f"{tag} için video varlığı yok (TikTok reklamı video gerektirir)")
        try:
            apply_utm(plan.landing_url or str(self.brand.brand.default_landing_url), {},
                      allowed_hosts=self.brand_hosts())
        except UtmError as exc:
            problems.append(str(exc))
        if problems:
            raise CampaignPlanError(problems)
        order = {cid: i for i, cid in enumerate(plan.creative_ids)}
        return sorted(creatives, key=lambda c: order[c.id])

    def build(self, plan: CampaignPlan, *, request_launch: bool = True,
              correlation_id: uuid.UUID | None = None) -> BuildResult:
        creatives = self._validate(plan)
        actor = Actor(ActorType.AGENT, AGENT_ID, correlation_id=correlation_id or uuid.uuid4())
        landing = plan.landing_url or str(self.brand.brand.default_landing_url)
        campaign = Campaign(
            platform=AdPlatform(plan.platform), name=plan.name, objective=CampaignObjective(plan.objective),
            status=EntityStatus.DRAFT, currency=self.settings.currency, hypothesis=plan.hypothesis,
            strategy_report_id=plan.strategy_report_id, created_by=AGENT_ID,
            extra={"special_ad_categories": plan.special_ad_categories},
        )
        self.session.add(campaign)
        self.session.flush()
        campaign.utm_params = build_utm(platform=plan.platform, campaign_name=plan.name, campaign_id=campaign.id)
        hosts = self.brand_hosts()
        for sp in plan.ad_sets:
            ad_set = AdSet(campaign=campaign, platform=campaign.platform, name=sp.name, status=EntityStatus.DRAFT,
                           daily_budget=sp.daily_budget, targeting=sp.targeting,
                           audience_hypothesis=sp.audience_hypothesis, optimization_goal=sp.optimization_goal)
            self.session.add(ad_set)
            for c in creatives:
                utm = build_utm(platform=plan.platform, campaign_name=plan.name, campaign_id=campaign.id,
                                ad_set_name=sp.name, variant_label=c.variant_label, angle=c.angle.value,
                                creative_id=c.id)
                try:
                    url = apply_utm(landing, utm, allowed_hosts=hosts)
                except UtmError as exc:
                    raise CampaignPlanError([str(exc)]) from exc
                c.campaign_id = c.campaign_id or campaign.id
                self.session.add(Ad(ad_set=ad_set, creative=c, platform=campaign.platform,
                                    name=f"{sp.name} · {c.variant_label}-{c.angle.value}",
                                    status=EntityStatus.DRAFT, destination_url=url, utm_params=utm))
        self.session.flush()
        self.session.refresh(campaign)

        push = self.gateway.push_paused(campaign, actor)
        launch = None
        if push.ok and request_launch:
            launch = self.gateway.request_launch(campaign, actor, rationale={
                "hypothesis": plan.hypothesis, "creatives": [str(c.id) for c in creatives],
                "angles": [c.angle.value for c in creatives]})
        return BuildResult(campaign, push, launch)


__all__ = ["AdSetPlan", "BuildResult", "CampaignBuilder", "CampaignPlan", "CampaignPlanError"]
