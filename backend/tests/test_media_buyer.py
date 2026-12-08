"""Hard-cap, aksiyon geçidi, kampanya kurucu, metrik senkronu, optimizer, M1 ve DRY_RUN simülasyonu (PostgreSQL)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker
from app.agents.creative.generator import CreativeGenerator
from app.agents.creative.schemas import CreativeBrief
from app.agents.media_buyer.campaign_builder import AdSetPlan, CampaignBuilder, CampaignPlan, CampaignPlanError
from app.agents.media_buyer.metrics_sync import MetricsSync
from app.agents.media_buyer.optimizer import Optimizer
from app.agents.media_buyer.simulation import Simulation
from app.agents.strategy.schemas import StrategyOutput
from app.agents.strategy.weekly import WeeklyStrategyAgent
from app.core.config import Settings
from app.db.enums import (
    ActorType,
    AdPlatform,
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    CampaignObjective,
    CreativeStatus,
    EntityLevel,
    EntityStatus,
)
from app.db.models import Ad, AdSet, ApprovalRequest, AuditLog, Campaign, Creative, MetricsDaily, OptimizationRule
from app.integrations.ads.base import InsightRow
from app.integrations.ads.mock import SimulatedAdPlatform
from app.llm.mock import MockLLMClient
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from app.safety.gateway import ActionGateway, Actor
from app.safety.hard_cap import BudgetChange, HardCapGuard
from tests.fakes import ScriptedLLM, example_brand

D = Decimal
AGENT = Actor(ActorType.AGENT, "test_agent")


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # 09:00 Europe/Istanbul

    def __call__(self) -> datetime:
        return self.t

    @property
    def today(self) -> date:
        return date(2026, 12, 10)


class Stack:
    def __init__(self, db: Session, settings: Settings, clock: Clock) -> None:
        self.db, self.settings, self.clock = db, settings, clock
        self.brand = example_brand()
        self.llm = ScriptedLLM(self.brand)
        self.sim = SimulatedAdPlatform("meta", settings.currency, "sim_meta_account")
        self.approvals = ApprovalService(db, settings, now=clock)
        checker = ComplianceChecker(self.brand, self.llm, tone_review=False)
        self.generator = CreativeGenerator(db, settings, self.brand, self.llm, checker, self.approvals)
        self.gateway = ActionGateway(db, settings, self.approvals, platform_factory=lambda _p: self.sim, now=clock)
        self.builder = CampaignBuilder(db, settings, self.brand, self.gateway)
        self.optimizer = Optimizer(db, settings, self.gateway, self.generator, now=clock)

    def approved_creatives(self, n: int = 3) -> list[Creative]:
        res = self.generator.generate_ad_copy(CreativeBrief(theme="Kış", offer_id="hosgeldin10"))
        for req in res.approvals[:n]:
            self.approvals.decide(req.id, "approve", actor="dashboard:test", channel="dashboard")
        return res.creatives[:n]

    def plan(self, budgets: tuple[str, ...] = ("500", "500"), **kw: Any) -> CampaignPlan:
        creatives = kw.pop("creatives", None) or self.approved_creatives()
        return CampaignPlan(platform="meta", name=kw.pop("name", "Test Kampanyası"), objective="sales",
                            ad_sets=[AdSetPlan(f"Set {i}", D(b)) for i, b in enumerate(budgets)],
                            creative_ids=[c.id for c in creatives], **kw)

    def launched(self, budgets: tuple[str, ...] = ("500", "500"), **kw: Any) -> Campaign:
        res = self.builder.build(self.plan(budgets, **kw))
        assert res.launch is not None and res.launch.approval is not None
        self.approvals.decide(res.launch.approval.id, "approve", actor="dashboard:test", channel="dashboard")
        self.db.refresh(res.campaign)
        assert res.campaign.status == EntityStatus.ACTIVE
        return res.campaign

    def metric(self, level: EntityLevel, entity: Any, day: date, **kw: Any) -> None:
        ext = entity if isinstance(entity, str) else entity.external_id
        vals: dict[str, Any] = dict(spend=D("100"), impressions=10000, reach=8000, clicks=200, conversions=D("2"),
                                    conversion_value=D("400"), frequency=D("1.2"))
        vals.update(kw)
        self.db.add(MetricsDaily(
            metric_date=day, platform="meta", entity_level=level, external_id=ext, currency="TRY",
            ad_set_id=entity.id if isinstance(entity, AdSet) else (entity.ad_set_id if isinstance(entity, Ad) else None),
            ad_id=entity.id if isinstance(entity, Ad) else None, **vals))
        self.db.flush()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None)


@pytest.fixture
def stack(db: Session, settings: Settings, clock: Clock) -> Stack:
    return Stack(db, settings, clock)


def audits(db: Session, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).scalars())


# =========================================================================== Kampanya kurucu + PAUSED
def test_build_creates_paused_bundle_with_utm_and_requests_launch(stack: Stack, db: Session) -> None:
    res = stack.builder.build(stack.plan())
    c = res.campaign
    assert res.push.outcome == "simulated" and c.status == EntityStatus.PAUSED and c.external_id
    assert all(s.status == EntityStatus.PAUSED for s in c.ad_sets)
    ads = [a for s in c.ad_sets for a in s.ads]
    assert len(ads) == 6 and all(a.status == EntityStatus.PAUSED and a.external_id for a in ads)
    assert all(e.status == "PAUSED" for e in stack.sim.entities.values())  # platformda da PAUSED
    url = ads[0].destination_url
    assert url.startswith("https://example.com/urun?") and "utm_source=facebook" in url and "utm_content=a-" in url
    assert stack.sim.entities[ads[0].external_id].extra["url_tags"].startswith("ad_id={{ad.id}}")
    assert len({a.destination_url for a in ads}) == 6  # her reklamın kendi utm_content/utm_term'i var
    assert res.launch is not None and res.launch.outcome == "queued_for_approval"
    req = res.launch.approval
    assert req is not None and req.action_type == ApprovalActionType.LAUNCH_CAMPAIGN and req.risk_level.value == "high"
    assert req.estimated_daily_spend_delta == D("1000") and "DRY_RUN" in req.summary
    assert audits(db, "campaign.push_paused")[0].outcome == AuditOutcome.SIMULATED


def test_builder_validation(stack: Stack) -> None:
    creatives = stack.approved_creatives(2)
    unapproved = stack.generator.generate_ad_copy(CreativeBrief(theme="Bahar")).creatives[0]
    with pytest.raises(CampaignPlanError) as exc:
        stack.builder.build(stack.plan(("2000", "600"), creatives=[*creatives, unapproved],
                                       landing_url="https://evil.example/x"))
    msg = str(exc.value)
    assert "onaylı değil" in msg and "günlük tavan" in msg and "alan adında" in msg
    with pytest.raises(CampaignPlanError, match="video varlığı yok"):
        stack.builder.build(CampaignPlan(platform="tiktok", name="T", objective="sales",
                                         ad_sets=[AdSetPlan("S", D("100"))], creative_ids=[creatives[0].id]))


def test_launch_approval_activates_bottom_up(stack: Stack, db: Session) -> None:
    c = stack.launched()
    assert all(s.status == EntityStatus.ACTIVE for s in c.ad_sets)
    assert all(a.creative.status == CreativeStatus.LIVE for s in c.ad_sets for a in s.ads)
    calls = [x for x in stack.sim.calls if x[0] == "set_status"]
    assert calls[-1][1] == {"id": c.external_id, "status": "ACTIVE"}  # kampanya en son açılır
    req = db.execute(select(ApprovalRequest).where(ApprovalRequest.target_id == c.id)).scalar_one()
    assert req.status == ApprovalStatus.EXECUTED


def test_launch_hard_cap_rechecked_at_execution(stack: Stack, db: Session) -> None:
    first = stack.builder.build(stack.plan(("1000", "1000"), name="Birinci"))
    second = stack.builder.build(stack.plan(("400",), name="İkinci"))
    assert first.launch and second.launch and first.launch.approval and second.launch.approval
    stack.approvals.decide(first.launch.approval.id, "approve", actor="u", channel="dashboard")
    # İkinci talep oluşturulduğunda tavan içindeydi; yürütme anında 2000 + 400 + ... yeniden hesaplanır.
    db.execute(update(AdSet).where(AdSet.campaign_id == first.campaign.id).values(daily_budget=D("1100")))
    req = stack.approvals.decide(second.launch.approval.id, "approve", actor="u", channel="dashboard")
    assert req.status == ApprovalStatus.EXECUTION_FAILED and "Hard-cap" in req.execution_result["error"]
    db.refresh(second.campaign)
    assert second.campaign.status == EntityStatus.PAUSED
    fail = audits(db, "approval.execute.launch_campaign")[-1]
    assert fail.outcome == AuditOutcome.FAILURE and "Hard-cap" in (fail.error or "")
    assert stack.sim.entities[second.campaign.external_id].status == "PAUSED"


def test_launch_blocked_at_request_time(stack: Stack, db: Session) -> None:
    stack.launched(("1200", "1200"), name="Dolu")
    res = stack.builder.build(stack.plan(("200",), name="Fazla"))
    assert res.launch is not None and res.launch.outcome == "blocked" and res.launch.approval is None
    assert "günlük tavan" in res.launch.reason


def test_launch_edit_budgets_validated_against_cap(stack: Stack, db: Session) -> None:
    res = stack.builder.build(stack.plan(("500", "500")))
    assert res.launch and res.launch.approval
    set0 = res.campaign.ad_sets[0]
    with pytest.raises(ApprovalEditRejectedError, match="hard-cap"):
        stack.approvals.decide(res.launch.approval.id, "edit", actor="u", channel="telegram",
                               edited_payload={"ad_set_budgets": {str(set0.id): "2400"}})
    with pytest.raises(ApprovalEditRejectedError):
        stack.approvals.decide(res.launch.approval.id, "edit", actor="u", channel="telegram",
                               edited_payload={"ad_set_budgets": {str(uuid.uuid4()): "100"}})
    req = stack.approvals.decide(res.launch.approval.id, "edit", actor="u", channel="telegram",
                                 edited_payload={"ad_set_budgets": {str(set0.id): "300"}})
    assert req.status == ApprovalStatus.EXECUTED
    db.refresh(set0)
    assert set0.daily_budget == D("300") and set0.status == EntityStatus.ACTIVE
    assert stack.sim.entities[set0.external_id].daily_budget == D("300")


def test_launch_rejection_keeps_campaign_paused(stack: Stack, db: Session) -> None:
    res = stack.builder.build(stack.plan())
    assert res.launch and res.launch.approval
    stack.approvals.decide(res.launch.approval.id, "reject", actor="u", channel="slack", note="Bekleyelim")
    db.refresh(res.campaign)
    assert res.campaign.status == EntityStatus.PAUSED
    again = stack.gateway.request_launch(res.campaign, AGENT)
    assert again.outcome == "queued_for_approval" and again.approval and again.approval.id != res.launch.approval.id


# =========================================================================== Hard-cap
def test_projected_daily_counts_active_abo_cbo_and_lifetime(stack: Stack, db: Session, settings: Settings) -> None:
    c = stack.launched(("300", "200"))
    guard = HardCapGuard(db, settings, stack.clock)
    assert guard.projected_daily() == D("500")
    next(s for s in c.ad_sets if s.name == "Set 1").status = EntityStatus.PAUSED
    assert guard.projected_daily() == D("300")
    cbo = Campaign(platform=AdPlatform.META, external_id="cbo1", name="CBO", objective=CampaignObjective.SALES,
                   status=EntityStatus.ACTIVE, daily_budget=D("250"), currency="TRY", created_by="t")
    life = Campaign(platform=AdPlatform.META, external_id="lt1", name="LT", objective=CampaignObjective.SALES,
                    status=EntityStatus.ACTIVE, lifetime_budget=D("1000"), currency="TRY", created_by="t",
                    start_at=stack.clock.t, end_at=stack.clock.t + timedelta(days=10))
    db.add_all([cbo, life])
    db.flush()
    assert guard.projected_daily() == D("650")  # 300 + 250 + 1000/10
    set0 = next(s for s in c.ad_sets if s.name == "Set 0")
    assert guard.projected_daily(BudgetChange(budgets={("ad_set", set0.id): D("400")})) == D("750")


def test_hard_cap_monthly_and_currency(stack: Stack, db: Session, settings: Settings, clock: Clock) -> None:
    guard = HardCapGuard(db, settings, clock)
    stack.metric(EntityLevel.ACCOUNT, "acct", clock.today - timedelta(days=1), spend=D("49800"))
    c = stack.builder.build(stack.plan(("300",))).campaign
    d = guard.check(BudgetChange(activate_campaigns={c.id}))
    assert not d.allowed and "aylık" in d.reason
    usd = Campaign(platform=AdPlatform.META, external_id="usd", name="USD", objective=CampaignObjective.SALES,
                   status=EntityStatus.PAUSED, currency="USD", created_by="t")
    db.add(usd)
    db.flush()
    assert "Para birimi" in guard.check(BudgetChange(activate_campaigns={usd.id})).reason


def test_hard_cap_warns_on_monthly_pace(stack: Stack, db: Session, settings: Settings, clock: Clock) -> None:
    stack.metric(EntityLevel.ACCOUNT, "acct", clock.today - timedelta(days=1), spend=D("30000"))
    c = stack.builder.build(stack.plan(("1000",))).campaign
    d = HardCapGuard(db, settings, clock).check(BudgetChange(activate_campaigns={c.id}))
    assert d.allowed and d.warnings and "aylık tavan" in d.warnings[0]


# =========================================================================== Duraklatma & bütçe
def test_pause_always_allowed_and_idempotent(stack: Stack, db: Session) -> None:
    c = stack.launched()
    s = c.ad_sets[0]
    assert stack.gateway.pause(s, AGENT, "test").outcome == "simulated"
    assert stack.sim.entities[s.external_id].status == "PAUSED" and s.status == EntityStatus.PAUSED
    assert stack.gateway.pause(s, AGENT, "test").outcome == "skipped"


def test_budget_routing(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("500", "500"))
    s0, s1 = sorted(c.ad_sets, key=lambda s: s.name)
    auto = stack.gateway.change_budget(s0, D("600"), AGENT, "ölçek", auto=True)
    assert auto.outcome == "simulated" and s0.daily_budget == D("600") and s0.last_budget_change_at == clock.t
    again = stack.gateway.change_budget(s0, D("650"), AGENT, "ölçek", auto=True)
    assert again.outcome == "queued_for_approval" and "24 saat" in again.reason  # %20/gün sınırı
    big = stack.gateway.change_budget(s1, D("700"), AGENT, "ölçek", auto=True)
    assert big.outcome == "queued_for_approval" and "%40" in big.reason
    manual = stack.gateway.change_budget(s1, D("550"), AGENT, "manuel", auto=False)
    assert manual.outcome == "queued_for_approval"
    over = stack.gateway.change_budget(s1, D("2000"), AGENT, "aşırı", auto=False)
    assert over.outcome == "blocked" and over.approval is None
    down = stack.gateway.change_budget(s1, D("100"), AGENT, "azalt", auto=True)
    assert down.outcome == "simulated" and s1.daily_budget == D("100")
    assert stack.gateway.change_budget(s1, D("0"), AGENT, "sıfır", auto=True).outcome == "blocked"


def test_budget_approval_stale_and_edit(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("500", "500"))
    s0, s1 = sorted(c.ad_sets, key=lambda s: s.name)
    req = stack.gateway.change_budget(s0, D("800"), AGENT, "x", auto=True).approval
    assert req is not None
    with pytest.raises(ApprovalEditRejectedError, match="Hard-cap"):
        stack.approvals.decide(req.id, "edit", actor="u", channel="dashboard", edited_payload={"new_budget": "2400"})
    done = stack.approvals.decide(req.id, "edit", actor="u", channel="dashboard", edited_payload={"new_budget": "650"})
    assert done.status == ApprovalStatus.EXECUTED and s0.daily_budget == D("650")
    stale = stack.gateway.change_budget(s1, D("700"), AGENT, "x", auto=True).approval
    assert stale is not None
    stack.gateway.change_budget(s1, D("450"), AGENT, "azalt", auto=True)  # talep sonrası bütçe değişti
    res = stack.approvals.decide(stale.id, "approve", actor="u", channel="dashboard")
    assert res.status == ApprovalStatus.EXECUTION_FAILED and "değişmiş" in res.execution_result["error"]


def test_emergency_stop_pauses_all_campaigns(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched()
    stack.metric(EntityLevel.ACCOUNT, "acct", clock.today, spend=D("2400"))  # %96 ≥ %95
    summary = stack.optimizer.run()
    assert summary.emergency and "günlük tavanın" in summary.emergency[0] and not summary.triggers
    db.refresh(c)
    assert c.status == EntityStatus.PAUSED and stack.sim.entities[c.external_id].status == "PAUSED"


# =========================================================================== Metrik senkronu
def test_metrics_sync_maps_ids_and_upserts(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched()
    day = clock.today - timedelta(days=1)
    stack.sim.advance_day(day)
    sync = MetricsSync(db, stack.settings, now=clock)
    r1 = sync.sync(stack.sim, lookback_days=2)
    assert r1.rows == {"account": 1, "campaign": 1, "ad_set": 2, "ad": 6} and not r1.unmapped
    s = c.ad_sets[0]
    m = db.execute(select(MetricsDaily).where(MetricsDaily.ad_set_id == s.id,
                                              MetricsDaily.entity_level == EntityLevel.AD_SET)).scalar_one()
    assert m.metric_date == day and m.spend == D("475.00") and m.roas is not None
    stack.sim.rows = [InsightRow(r.level, r.external_id, r.day, r.spend + 1, r.impressions, r.reach, r.clicks,
                                 r.conversions, r.conversion_value, r.frequency) for r in stack.sim.rows]
    sync.sync(stack.sim, lookback_days=2)  # aynı gün tekrar -> güncelle, çoğaltma
    db.refresh(m)
    assert m.spend == D("476.00")
    assert db.execute(select(MetricsDaily).where(MetricsDaily.entity_level == EntityLevel.AD_SET)).all().__len__() == 2


# =========================================================================== Optimizer
def test_kill_switch_wins_over_scaling_same_run(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("500", "500"))
    s0, s1 = sorted(c.ad_sets, key=lambda s: s.name)
    for d in (1, 2, 3):  # s0: hedefin üstünde ROAS; s1: harcama var, dönüşüm yok
        stack.metric(EntityLevel.AD_SET, s0, clock.today - timedelta(days=d), conversion_value=D("600"))
        stack.metric(EntityLevel.AD_SET, s1, clock.today - timedelta(days=d), conversions=D("0"),
                     conversion_value=D("0"), spend=D("150"))
    summary = stack.optimizer.run()
    by = {(t.rule, t.entity_name): t.outcome for t in summary.triggers}
    assert by[("kill_switch_no_conversion", "Set 1")] == "simulated"
    assert ("scale_winners_20pct", "Set 1") not in by  # duraklatılan set ölçeklenmez
    assert by[("scale_winners_20pct", "Set 0")] == "simulated"
    assert s0.daily_budget == D("600") and s1.status == EntityStatus.PAUSED
    trig = [a for a in audits(db, "rule.triggered") if a.entity_id == str(s1.id)][0]
    assert trig.decision["inputs"]["conditions"][0]["observed"] == "450.0000"
    assert trig.correlation_id == summary.run_id and trig.rule_id is not None
    run = audits(db, "optimizer.run")[-1]
    assert run.decision["inputs"]["evaluated"]["kill_switch_no_conversion"] == 2


def test_cooldown_prevents_repeat(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("500",))
    s0 = c.ad_sets[0]
    for d in (1, 2, 3):
        stack.metric(EntityLevel.AD_SET, s0, clock.today - timedelta(days=d), conversion_value=D("600"))
    assert [t.rule for t in stack.optimizer.run().triggers] == ["scale_winners_20pct"]
    clock.t += timedelta(hours=2)
    second = stack.optimizer.run()
    assert second.triggers == [] and second.cooldown_skips >= 1 and s0.daily_budget == D("600")
    clock.t += timedelta(hours=23)
    assert [t.rule for t in stack.optimizer.run().triggers] == ["scale_winners_20pct"]
    assert s0.daily_budget == D("720")


def test_scaling_blocked_by_hard_cap_is_audited(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("1200", "1200"))
    s0 = c.ad_sets[0]
    for d in (1, 2, 3):
        stack.metric(EntityLevel.AD_SET, s0, clock.today - timedelta(days=d), conversion_value=D("600"))
    t = stack.optimizer.run().triggers[0]
    assert t.outcome == "blocked" and "günlük tavan" in t.reason and s0.daily_budget == D("1200")
    assert audits(db, "ad_set.budget_increase")[-1].outcome == AuditOutcome.BLOCKED


def test_rule_requiring_approval_queues_pause(stack: Stack, db: Session, clock: Clock) -> None:
    db.execute(update(OptimizationRule).where(OptimizationRule.name == "kill_switch_no_conversion")
               .values(requires_approval=True))
    c = stack.launched(("500",))
    stack.metric(EntityLevel.AD_SET, c.ad_sets[0], clock.today, spend=D("400"), conversions=D("0"),
                 conversion_value=D("0"))
    t = stack.optimizer.run().triggers[0]
    assert t.outcome == "queued_for_approval" and c.ad_sets[0].status == EntityStatus.ACTIVE
    req = db.execute(select(ApprovalRequest).where(
        ApprovalRequest.action_type == ApprovalActionType.PAUSE_ENTITY)).scalar_one()
    stack.approvals.decide(req.id, "approve", actor="u", channel="slack")
    assert c.ad_sets[0].status == EntityStatus.PAUSED


def test_fatigue_generates_variations_once_per_ad_set(stack: Stack, db: Session, clock: Clock) -> None:
    c = stack.launched(("500",))
    ads = c.ad_sets[0].ads
    for ad in ads:
        for d in range(1, 8):
            stack.metric(EntityLevel.AD, ad, clock.today - timedelta(days=d), clicks=140 if d <= 3 else 200,
                         frequency=D("3.6"), conversion_value=D("400"))
    summary = stack.optimizer.run()
    fat = [t for t in summary.triggers if t.rule == "ad_fatigue_refresh"]
    assert [t.outcome for t in fat] == ["queued_for_approval", "skipped", "skipped"]
    children = db.execute(select(Creative).where(
        Creative.parent_creative_id.in_([a.creative_id for a in ads]))).scalars().all()
    assert len(children) == 3 and all(ch.status == CreativeStatus.PENDING_APPROVAL for ch in children)
    assert all(ch.campaign_id == c.id for ch in children)
    assert "Kreatif yorgunluğu" in stack.llm.calls[-1]["prompt"]


def test_optimizer_skips_when_lock_held(stack: Stack, db_engine: Engine, db: Session) -> None:
    with db_engine.connect() as other:
        other.execute(text("SELECT pg_advisory_lock(7301001)"))
        try:
            summary = stack.optimizer.run()
        finally:
            other.execute(text("SELECT pg_advisory_unlock(7301001)"))
    assert summary.skipped_reason and "advisory" in summary.skipped_reason


def test_no_action_without_data(stack: Stack) -> None:
    stack.launched()
    assert stack.optimizer.run().triggers == []


# =========================================================================== M1 strateji
def test_weekly_strategy_uses_data_and_sources(stack: Stack, db: Session, clock: Clock, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    c = stack.launched(("500",))
    for ad in c.ad_sets[0].ads:
        stack.metric(EntityLevel.AD, ad, clock.today - timedelta(days=2))
    stack.metric(EntityLevel.ACCOUNT, "acct", clock.today - timedelta(days=2), spend=D("300"))
    comp = tmp_path / "competitors.yaml"
    comp.write_text('competitors:\n  - name: "Rakip X"\n    facebook_page_id: "55"\n    notes: ["UGC video"]\n',
                    encoding="utf-8")
    settings = stack.settings.model_copy(update={"competitors_config_path": str(comp)})
    llm = ScriptedLLM(stack.brand)
    mock = MockLLMClient(stack.brand)
    base = mock._strategy  # noqa: SLF001 - mock'un çıktısına bilinmeyen teklif ekleyerek doğrulamayı test et

    def scripted(prompt: str) -> StrategyOutput:
        out = base(prompt)
        out.offer_angles[0].offer_id = "uydurma50"
        return out

    class FailingLibrary:
        def search(self, **_: Any) -> list[Any]:
            raise ValueError("izin yok")

    agent = WeeklyStrategyAgent(db, settings, stack.brand, llm, FailingLibrary(), now=clock)  # type: ignore[arg-type]
    monkeypatch.setattr(llm._mock, "_strategy", scripted)  # noqa: SLF001
    llm._mock._builders[StrategyOutput] = scripted  # noqa: SLF001
    res = agent.run()
    snap = res.snapshot
    assert snap["account"]["spend"] == 300.0 and snap["period"]["end"] == "2026-12-09"
    assert set(snap["by_angle"]) == {"pain_point", "social_proof", "urgency_offer"}
    assert any("Rakip X" in g and "Ad Library" in g for g in res.data_gaps)
    assert any("uydurma50" in g for g in res.data_gaps) and res.output.offer_angles[0].offer_id is None
    assert res.report.competitor_insights[0]["source"] == "manuel_not"
    assert "Rakip X" in llm.calls[-1]["prompt"] and "uydurma" not in str(res.report.offer_angles)
    briefs = WeeklyStrategyAgent.briefs(res.report)
    assert briefs and briefs[0].strategy_report_id == res.report.id
    assert audits(db, "strategy.weekly_report")


# =========================================================================== Uçtan uca simülasyon
def test_dry_run_simulation_end_to_end(db: Session, settings: Settings) -> None:
    brand = example_brand()
    sim = Simulation(db, settings, brand, MockLLMClient(brand), date(2026, 12, 1))
    sim.run(10)
    triggers = [(d.day, t.rule, t.entity_name.split(" · ")[0], t.outcome) for d in sim.days for t in d.run.triggers]  # type: ignore[union-attr]
    names = {name: s for name, s in ((s.name, s) for s in db.execute(select(AdSet)).scalars())}
    assert ("kill_switch_no_conversion", "Geniş Kitle", "simulated") in {t[1:] for t in triggers}
    assert names["Geniş Kitle"].status == EntityStatus.PAUSED
    assert names["Kahve Tutkunları"].status == EntityStatus.ACTIVE
    assert names["Kahve Tutkunları"].daily_budget > D("1500")  # ardışık %20 ölçekleme
    assert any(t[1] == "scale_winners_20pct" and t[3] == "blocked" for t in triggers)  # hard-cap devrede
    assert any(t[1] == "ad_fatigue_refresh" and t[3] == "queued_for_approval" for t in triggers)
    assert names["Yeniden Hedefleme"].status == EntityStatus.PAUSED  # sonunda düşük ROAS ile kesildi
    # Hiçbir gün hesap harcaması günlük tavanı aşmadı
    assert all(d.account_spend <= settings.daily_spend_hard_cap for d in sim.days)
    # Tüm yazma aksiyonları DRY_RUN olarak işaretli
    writes = db.execute(select(AuditLog).where(AuditLog.action.in_(
        ["ad_set.pause", "ad_set.budget_increase", "campaign.activate"]))).scalars().all()
    assert writes and all(w.dry_run for w in writes)
    assert {w.outcome for w in writes} <= {AuditOutcome.SIMULATED, AuditOutcome.BLOCKED}
    assert sim.pending() and all(p.action_type == ApprovalActionType.PUBLISH_CREATIVE for p in sim.pending())
