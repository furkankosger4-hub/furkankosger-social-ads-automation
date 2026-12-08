"""DRY_RUN uçtan uca simülasyonu.

Gerçek bileşenlerin TAMAMI (kreatif üretici, uyumluluk, onay kuyruğu, kampanya kurucu, hard-cap,
aksiyon geçidi, metrik senkronu, kural motoru) kullanılır; yalnızca reklam platformu
``SimulatedAdPlatform`` ve saat sanaldır. Hiçbir gerçek API çağrısı yapılmaz.

Senaryo: 3 reklam seti × 3 kreatif varyasyonu (A/B/C).
    "Kahve Tutkunları"   → kazanan profil   (yüksek ROAS, düşük frekans)  → ölçeklenir
    "Geniş Kitle"        → kaybeden profil  (dönüşüm yok)                 → zarar kesme ile durur
    "Yeniden Hedefleme"  → yorgun profil    (CTR düşer, frekans artar)    → yeni varyasyon üretilir
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker
from app.agents.creative.generator import CreativeGenerator
from app.agents.creative.schemas import CreativeBrief
from app.agents.media_buyer.campaign_builder import AdSetPlan, BuildResult, CampaignBuilder, CampaignPlan
from app.agents.media_buyer.metrics_sync import MetricsSync
from app.agents.media_buyer.optimizer import Optimizer, RunSummary
from app.core.brand import BrandConfig
from app.core.config import Settings
from app.db.enums import ApprovalStatus, EntityLevel
from app.db.models import AdSet, ApprovalRequest, MetricsDaily
from app.integrations.ads.mock import SimulatedAdPlatform
from app.llm.client import LLMClient
from app.safety.approvals import ApprovalService
from app.safety.gateway import ActionGateway

APPROVER = "dashboard:simulasyon"
SCENARIO: list[tuple[str, str, str]] = [
    ("Kahve Tutkunları", "winner", "İlgi alanı: nitelikli kahve, french press"),
    ("Geniş Kitle", "loser", "Geniş hedefleme, 25-45 yaş"),
    ("Yeniden Hedefleme", "fatigued", "Son 30 günde siteyi ziyaret edenler"),
]


class SimClock:
    def __init__(self, start: datetime) -> None:
        self.t = start

    def __call__(self) -> datetime:
        return self.t


@dataclass
class DayLog:
    day: date
    ad_sets: list[dict[str, Any]] = field(default_factory=list)
    account_spend: Decimal = Decimal("0")
    run: RunSummary | None = None


class Simulation:
    def __init__(self, session: Session, settings: Settings, brand: BrandConfig, llm: LLMClient, start: date,
                 platform: str = "meta", budget_per_ad_set: Decimal = Decimal("500"),
                 ad_platform: SimulatedAdPlatform | None = None) -> None:
        if not settings.dry_run:
            raise RuntimeError("Simülasyon yalnızca DRY_RUN=true ile çalışır.")
        self.session = session
        self.settings = settings
        self.brand = brand
        self.platform = platform
        self.budget = budget_per_ad_set
        self.clock = SimClock(datetime.combine(start, time(9, 0), tzinfo=settings.tz))
        # ad_platform: API/işlerle aynı simülatörü paylaşmak için (ör. seed-demo sonrası panelden duraklatma).
        self.sim = ad_platform or SimulatedAdPlatform(platform, settings.currency, f"sim_{platform}_account")
        self.approvals = ApprovalService(session, settings, now=self.clock)
        checker = ComplianceChecker(brand, llm, tone_review=settings.compliance_llm_tone_review,
                                    min_tone_score=settings.compliance_min_tone_score)
        self.generator = CreativeGenerator(session, settings, brand, llm, checker, self.approvals)
        self.gateway = ActionGateway(session, settings, self.approvals, platform_factory=lambda _p: self.sim,
                                     now=self.clock)
        self.builder = CampaignBuilder(session, settings, brand, self.gateway)
        self.metrics = MetricsSync(session, settings, now=self.clock)
        self.optimizer = Optimizer(session, settings, self.gateway, self.generator, now=self.clock)
        self.days: list[DayLog] = []
        self.build: BuildResult | None = None

    @property
    def today(self) -> date:
        return self.clock().astimezone(self.settings.tz).date()

    def setup(self) -> BuildResult:
        """Kreatif üret → insan onayı (simüle) → kampanyayı PAUSED kur → yayına alma onayı."""
        surfaces = ["instagram", "facebook"] if self.platform == "meta" else ["tiktok"]
        offer = self.brand.offers[0].id if self.brand.offers else None
        gen = self.generator.generate_ad_copy(CreativeBrief(
            theme="Kış sabahları için taze kahve aboneliği", offer_id=offer, platforms=surfaces,  # type: ignore[arg-type]
            audience_segment="Evden çalışan kahve meraklıları"))
        for req in gen.approvals:
            self.approvals.decide(req.id, "approve", actor=APPROVER, channel="dashboard")
        for name, profile, _ in SCENARIO:
            self.sim.assign_profile(name, profile)  # type: ignore[arg-type]
        self.build = self.builder.build(CampaignPlan(
            platform=self.platform, name="Kış Abonelik Testi", objective="sales",
            ad_sets=[AdSetPlan(name, self.budget, {"geo_locations": {"countries": ["TR"]}}, hypothesis)
                     for name, _, hypothesis in SCENARIO],
            creative_ids=[c.id for c in gen.creatives if c.id in {r.target_id for r in gen.approvals}],
            hypothesis="Üç açı × üç kitle: hangi kitle-mesaj eşleşmesi hedef ROAS'ı geçiyor?"))
        if self.build.launch is not None and self.build.launch.approval is not None:
            self.approvals.decide(self.build.launch.approval.id, "approve", actor=APPROVER, channel="dashboard")
        return self.build

    def step(self) -> DayLog:
        """Bir gün: platform günü işler → ertesi sabah 08:00 metrik senkronu + optimizer."""
        day = self.today
        self.sim.advance_day(day)
        self.clock.t = datetime.combine(day + timedelta(days=1), time(8, 0), tzinfo=self.settings.tz)
        self.metrics.sync(self.sim, lookback_days=3)
        log = DayLog(day)
        for s in self.session.execute(select(AdSet).order_by(AdSet.name)).scalars():
            row = self.session.execute(select(MetricsDaily).where(
                MetricsDaily.entity_level == EntityLevel.AD_SET, MetricsDaily.ad_set_id == s.id,
                MetricsDaily.metric_date == day)).scalar_one_or_none()
            log.ad_sets.append({"name": s.name, "budget_used": row and row.spend, "roas": row and row.roas,
                                "ctr_pct": row and row.ctr_pct, "frequency": row and row.frequency,
                                "conversions": row and row.conversions})
        acct = self.session.execute(select(MetricsDaily).where(
            MetricsDaily.entity_level == EntityLevel.ACCOUNT, MetricsDaily.metric_date == day)).scalar_one_or_none()
        log.account_spend = acct.spend if acct else Decimal("0")
        log.run = self.optimizer.run()
        for s_log in log.ad_sets:
            s = self.session.execute(select(AdSet).where(AdSet.name == s_log["name"])).scalar_one()
            s_log["status_after"] = s.status.value
            s_log["budget_after"] = s.daily_budget
        self.days.append(log)
        self.clock.t = datetime.combine(day + timedelta(days=1), time(9, 0), tzinfo=self.settings.tz)
        return log

    def run(self, days: int) -> list[DayLog]:
        if self.build is None:
            self.setup()
        for _ in range(days):
            self.step()
        return self.days

    def pending(self) -> list[ApprovalRequest]:
        return list(self.session.execute(select(ApprovalRequest).where(
            ApprovalRequest.status == ApprovalStatus.PENDING).order_by(ApprovalRequest.created_at)).scalars())

    def correlation_ids(self) -> list[uuid.UUID]:
        return [d.run.run_id for d in self.days if d.run]


__all__ = ["SCENARIO", "DayLog", "SimClock", "Simulation"]
