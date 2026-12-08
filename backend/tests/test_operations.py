"""Aşama 4 operasyonları: en iyi saat, organik takvim/yayın, yorgunluk rotasyonu, raporlar, işler, webhook'lar."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agents.community.manager import IncomingInteraction
from app.agents.creative.schemas import CreativeBrief
from app.agents.media_buyer.campaign_builder import AdSetPlan, CampaignBuilder, CampaignPlan
from app.api import deps
from app.api.main import create_app
from app.api.routers import webhooks
from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import (
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    CalendarStatus,
    ComplianceStatus,
    CreativeAngle,
    CreativeStatus,
    CreativeType,
    EntityLevel,
    EntityStatus,
    InteractionStatus,
)
from app.db.models import (
    Ad,
    ApprovalRequest,
    AuditLog,
    ContentCalendar,
    Creative,
    MetricsDaily,
    SocialInteraction,
)
from app.integrations.ads.mock import SimulatedAdPlatform
from app.integrations.social.mock import SimulatedSocialClient
from app.notifications.service import LogNotifier
from app.runtime import Stack, build_stack
from app.scheduling import jobs
from app.scheduling.best_time import BestTimePlanner
from app.scheduling.calendar import ScheduleError
from app.scheduling.celery_app import beat_schedule
from tests.fakes import ScriptedLLM, example_brand

D = Decimal
IMG = {"key": "k", "url": "https://cdn.example.com/a.jpg", "content_type": "image/jpeg", "size": 1, "sha256": "x",
       "backend": "s3", "role": "primary"}


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # 09:00 Europe/Istanbul

    def __call__(self) -> datetime:
        return self.t


class World:
    def __init__(self, db: Session, **settings_kw: Any) -> None:
        self.db = db
        self.clock = Clock()
        self.settings = Settings(_env_file=None, compliance_llm_tone_review=False, **settings_kw)
        self.brand = example_brand()
        self.llm = ScriptedLLM(self.brand)
        self.log = LogNotifier()
        self.ads = SimulatedAdPlatform("meta", self.settings.currency, "sim_meta_account")
        self.social = {p: SimulatedSocialClient(p) for p in ("instagram", "facebook", "tiktok")}
        self.stack = self.make(db)

    def make(self, session: Session, settings: Settings | None = None) -> Stack:
        return build_stack(session, settings or self.settings, brand=self.brand, llm=self.llm,
                           notifiers={"log": self.log}, ad_factory=lambda _p: self.ads,
                           social_factory=lambda p: self.social[p], now=self.clock)

    def creative(self, ctype: CreativeType = CreativeType.STATIC_IMAGE, assets: list[Any] | None = None,
                 **kw: Any) -> Creative:
        c = Creative(creative_type=ctype, angle=CreativeAngle.SOCIAL_PROOF, target_platforms=["instagram"],
                     variant_label="A", primary_text=kw.pop("primary_text", "Sabah kahven hazır."),
                     content={"hashtags": ["#kahve", "#sabah"]}, assets=[IMG] if assets is None else assets,
                     compliance_status=ComplianceStatus.PASSED,
                     status=kw.pop("status", CreativeStatus.APPROVED), generated_by="test", **kw)
        self.db.add(c)
        self.db.flush()
        return c

    def decide(self, req_id: uuid.UUID, decision: str = "approve", **kw: Any) -> ApprovalRequest:
        return self.stack.approvals.decide(req_id, decision, actor="dashboard:test", channel="dashboard", **kw)


@pytest.fixture
def w(db: Session) -> World:
    return World(db)


def audits(db: Session, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).scalars())


# --- en iyi saat ------------------------------------------------------------------------------
def test_best_time_defaults_gap_and_daily_limit(w: World) -> None:
    p = BestTimePlanner(w.db, w.settings)
    first = p.next_slot("instagram", w.clock())
    assert first.at == datetime(2026, 12, 10, 9, 30, tzinfo=UTC) and "varsayılan" in first.reason  # 12:30 TR
    for at in (first.at, datetime(2026, 12, 10, 16, 30, tzinfo=UTC)):  # 12:30 ve 19:30 dolu → gün sınırı (2)
        w.db.add(ContentCalendar(platform="instagram", post_format="image", caption="x", scheduled_at=at,
                                 status=CalendarStatus.SCHEDULED, idempotency_key=f"k{at}"))
    w.db.flush()
    nxt = p.next_slot("instagram", w.clock())
    assert nxt.at.astimezone(w.settings.tz).date() == date(2026, 12, 11)
    li = p.next_slot("linkedin", datetime(2026, 12, 12, 6, 0, tzinfo=UTC))  # Cumartesi → Pazartesi
    assert li.at.astimezone(w.settings.tz).weekday() == 0


def test_best_time_learns_from_engagement(w: World) -> None:
    tz = w.settings.tz
    for i in range(12):
        hour = [10, 15, 22][i % 3]
        rate = {10: 1, 15: 2, 22: 6}[hour]
        e = ContentCalendar(platform="instagram", post_format="image", caption="x", status=CalendarStatus.PUBLISHED,
                            scheduled_at=datetime(2026, 11, 1 + i, hour, 0, tzinfo=tz),
                            published_at=datetime(2026, 11, 1 + i, hour, 0, tzinfo=tz),
                            external_post_id=f"p{i}", idempotency_key=f"l{i}")
        w.db.add(e)
        w.db.flush()
        w.db.add(MetricsDaily(metric_date=date(2026, 11, 1 + i), platform="instagram",
                              entity_level=EntityLevel.ORGANIC_POST, external_id=f"p{i}", content_calendar_id=e.id,
                              impressions=1000, reach=1000, likes=rate * 10))
    w.db.flush()
    slot = BestTimePlanner(w.db, w.settings).next_slot("instagram", w.clock())
    assert slot.at.astimezone(tz).hour == 10 and "öğrenilmiş" in slot.reason and "22:00" in slot.reason


# --- organik takvim ----------------------------------------------------------------------------
def test_schedule_requires_approval_then_publishes(w: World) -> None:
    c = w.creative()
    entry = w.stack.scheduler.schedule(c, "instagram")
    assert entry.status == CalendarStatus.PENDING_APPROVAL and entry.media[0]["url"] == IMG["url"]
    req = w.db.get(ApprovalRequest, entry.approval_id)
    assert req.action_type == ApprovalActionType.PUBLISH_ORGANIC_POST and "#kahve" in req.summary
    clock0 = w.clock.t
    w.clock.t = entry.scheduled_at + timedelta(minutes=1)
    assert w.stack.scheduler.publish_due().published == 0  # onaysız yayın yok
    w.clock.t = clock0
    w.decide(req.id)
    w.clock.t = entry.scheduled_at + timedelta(minutes=1)
    assert entry.status == CalendarStatus.SCHEDULED
    s = w.stack.scheduler.publish_due()
    assert s.published == 1 and entry.status == CalendarStatus.PUBLISHED and entry.external_post_id
    call = w.social["instagram"].calls[-1][1]
    assert call["caption"] == "Sabah kahven hazır.\n\n#kahve #sabah" and call["key"] == entry.idempotency_key
    assert c.status == CreativeStatus.LIVE
    assert audits(w.db, "post.publish")[-1].outcome == AuditOutcome.SIMULATED
    assert w.stack.scheduler.publish_due().published == 0  # tekrar yayınlanmaz


def test_schedule_validation(w: World) -> None:
    with pytest.raises(ScheduleError, match="onaylı"):
        w.stack.scheduler.schedule(w.creative(status=CreativeStatus.PENDING_APPROVAL), "instagram")
    with pytest.raises(ScheduleError, match="reklam metni"):
        w.stack.scheduler.schedule(w.creative(CreativeType.AD_COPY), "instagram")
    with pytest.raises(ScheduleError, match="metin-yalnız"):
        w.stack.scheduler.schedule(w.creative(CreativeType.TEXT_POST), "instagram")
    with pytest.raises(ScheduleError, match="etkin değil"):
        w.stack.scheduler.schedule(w.creative(), "linkedin")
    with pytest.raises(ScheduleError, match="5 dk"):
        w.stack.scheduler.schedule(w.creative(), "instagram", scheduled_at=w.clock() + timedelta(minutes=1))


def test_media_placeholder_only_in_dry_run(db: Session) -> None:
    w = World(db)
    entry = w.stack.scheduler.schedule(w.creative(CreativeType.CAROUSEL, assets=[]), "instagram")
    assert len(entry.media) == 2 and all(m["placeholder"] for m in entry.media)
    live = World(db, dry_run=False, live_mode_confirmation="I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT",
                 secret_key="x" * 40)
    with pytest.raises(ScheduleError, match="herkese açık"):
        live.stack.scheduler.schedule(live.creative(CreativeType.CAROUSEL, assets=[]), "instagram")


def test_edit_caption_and_time_rechecked(w: World) -> None:
    entry = w.stack.scheduler.schedule(w.creative(), "instagram")
    from app.safety.approvals import ApprovalEditRejectedError

    with pytest.raises(ApprovalEditRejectedError):
        w.decide(entry.approval_id, "edit", edited_payload={"caption": "Kesin %100 garanti, mucize kahve!"})
    with pytest.raises(ApprovalEditRejectedError):
        w.decide(entry.approval_id, "edit", edited_payload={"budget": 5})
    new_at = (w.clock() + timedelta(days=2)).isoformat()
    req = w.decide(entry.approval_id, "edit", edited_payload={"caption": "Yeni güne sıcak bir başlangıç.",
                                                              "scheduled_at": new_at})
    assert req.status == ApprovalStatus.EXECUTED
    assert entry.caption == "Yeni güne sıcak bir başlangıç." and entry.scheduled_at.isoformat() == new_at


def test_late_approval_reschedules_and_reject_cancels(w: World) -> None:
    a = w.stack.scheduler.schedule(w.creative(), "instagram")
    w.clock.t = a.scheduled_at + timedelta(hours=2)
    w.decide(a.approval_id)
    assert a.status == CalendarStatus.SCHEDULED and a.scheduled_at > w.clock() and "geç" in a.schedule_reason
    b = w.stack.scheduler.schedule(w.creative(), "instagram")
    w.decide(b.approval_id, "reject", note="tonu uygun değil")
    assert b.status == CalendarStatus.CANCELLED and "tonu" in b.last_error


def scheduled(w: World) -> ContentCalendar:
    e = w.stack.scheduler.schedule(w.creative(), "instagram")
    w.decide(e.approval_id)
    w.clock.t = e.scheduled_at + timedelta(minutes=1)
    return e


def test_transient_error_retries_with_backoff_then_fails_and_alerts(w: World) -> None:
    e = scheduled(w)
    sim = w.social["instagram"]
    sim.fail_next += [PlatformError("503", retryable=True, platform="meta")] * 3
    s1 = w.stack.scheduler.publish_due()
    assert s1.retried == 1 and e.status == CalendarStatus.SCHEDULED and e.attempt_count == 1
    assert e.scheduled_at == w.clock() + timedelta(minutes=5)
    w.clock.t = e.scheduled_at
    assert w.stack.scheduler.publish_due().retried == 1 and e.scheduled_at == w.clock() + timedelta(minutes=10)
    w.clock.t = e.scheduled_at
    assert w.stack.scheduler.publish_due().failed == 1 and e.status == CalendarStatus.FAILED
    assert any("yayınlanamadı" in (m.title or "") for m in w.log.sent)


def test_permanent_error_fails_immediately(w: World) -> None:
    e = scheduled(w)
    w.social["instagram"].fail_next.append(PlatformError("geçersiz medya", retryable=False, platform="meta"))
    assert w.stack.scheduler.publish_due().failed == 1 and e.attempt_count == 1


def test_missed_window_not_auto_published(w: World) -> None:
    e = scheduled(w)
    w.clock.t = e.scheduled_at + timedelta(hours=3)
    s = w.stack.scheduler.publish_due()
    assert s.failed == 1 and e.status == CalendarStatus.FAILED and w.social["instagram"].calls == []
    assert any("kaçırıldı" in (m.title or "") for m in w.log.sent)


def test_stuck_publishing_marked_failed_not_retried(w: World) -> None:
    e = scheduled(w)
    e.status = CalendarStatus.PUBLISHING
    w.db.flush()
    w.db.execute(text("UPDATE content_calendar SET updated_at = now() - interval '1 hour' WHERE id = :i"),
                 {"i": e.id})
    w.db.expire(e)
    s = w.stack.scheduler.publish_due()
    w.db.refresh(e)
    assert s.stuck == 1 and e.status == CalendarStatus.FAILED and w.social["instagram"].calls == []
    assert any("belirsiz" in (m.title or "") for m in w.log.sent)


def test_publish_marks_whole_batch_before_platform_calls(w: World) -> None:
    at = w.clock() + timedelta(hours=1)
    a = w.stack.scheduler.schedule(w.creative(), "instagram", scheduled_at=at)
    b = w.stack.scheduler.schedule(w.creative(), "instagram", scheduled_at=at + timedelta(minutes=10))
    w.decide(a.approval_id)
    w.decide(b.approval_id)
    w.clock.t = at + timedelta(minutes=11)
    statuses: list[list[str]] = []

    def commit() -> None:
        statuses.append([a.status.value, b.status.value])

    w.stack.scheduler.publish_due(commit=commit)
    assert statuses[0] == ["publishing", "publishing"]  # ilk commit: ikisi de işaretli, henüz çağrı yok
    assert a.status == b.status == CalendarStatus.PUBLISHED


# --- yorgunluk rotasyonu ------------------------------------------------------------------------
def launched(w: World) -> Any:
    st = w.stack
    res = st.generator.generate_ad_copy(CreativeBrief(theme="Kış", offer_id="hosgeldin10"))
    for r in res.approvals:
        w.decide(r.id)
    builder = CampaignBuilder(w.db, w.settings, w.brand, st.gateway)
    built = builder.build(CampaignPlan(platform="meta", name="Rotasyon", objective="sales",
                                       ad_sets=[AdSetPlan("Set A", D("400")), AdSetPlan("Set B", D("400"))],
                                       creative_ids=[res.creatives[0].id]))
    w.decide(built.launch.approval.id)
    w.db.refresh(built.campaign)
    return built.campaign, res.creatives[0]


def test_approved_fatigue_variant_rotates_into_active_ad_sets(w: World) -> None:
    campaign, parent = launched(w)
    projected_before = w.stack.gateway.guard.projected_daily()
    res = w.stack.generator.generate_ad_copy(CreativeBrief(theme="Kış", offer_id="hosgeldin10",
                                                           campaign_id=campaign.id, parent_creative_id=parent.id))
    first, second = res.approvals[0], res.approvals[1]
    req = w.decide(first.id)
    rot = req.execution_result["rotation"]
    assert rot["outcome"] == "simulated" and len(rot["rotated"]) == 2
    for ad_set in campaign.ad_sets:
        w.db.refresh(ad_set)
        by_creative = {a.creative_id: a for a in ad_set.ads}
        assert by_creative[parent.id].status == EntityStatus.PAUSED
        new = by_creative[res.creatives[0].id]
        assert new.status == EntityStatus.ACTIVE and new.external_id
        assert "utm_content=" in new.destination_url and new.utm_params["utm_term"]
    assert w.stack.gateway.guard.projected_daily() == projected_before  # bütçe değişmedi
    assert res.creatives[0].status == CreativeStatus.LIVE
    # ikinci varyasyon da (ebeveyn zaten duraklatılmış) setlere eklenir
    rot2 = w.decide(second.id).execution_result["rotation"]
    assert len(rot2["rotated"]) == 2 and all(r["parent_pause"] == "skipped" for r in rot2["rotated"])
    assert len(audits(w.db, "ad.rotate_in")) == 4


def test_rotation_failure_keeps_parent_running(w: World) -> None:
    campaign, parent = launched(w)
    res = w.stack.generator.generate_ad_copy(CreativeBrief(theme="Kış", campaign_id=campaign.id,
                                                           parent_creative_id=parent.id))
    original = w.ads.create_ad

    def boom(spec: Any) -> Any:
        raise PlatformError("creative rejected", platform="meta")

    w.ads.create_ad = boom  # type: ignore[method-assign]
    try:
        rot = w.decide(res.approvals[0].id).execution_result["rotation"]
    finally:
        w.ads.create_ad = original  # type: ignore[method-assign]
    assert rot["outcome"] == "failed" and len(rot["errors"]) == 2
    parents = w.db.execute(select(Ad).where(Ad.creative_id == parent.id)).scalars().all()
    assert all(a.status == EntityStatus.ACTIVE for a in parents)
    assert res.creatives[0].status == CreativeStatus.APPROVED  # kreatif onayı geçerli, yayına girmedi


# --- raporlar -----------------------------------------------------------------------------------
def test_daily_and_weekly_reports(w: World) -> None:
    campaign, _ = launched(w)
    day = date(2026, 12, 9)
    for d, spend, conv, value in ((day, "1000", "8", "4000"), (day - timedelta(days=1), "800", "4", "2000")):
        w.db.add(MetricsDaily(metric_date=d, platform="meta", entity_level=EntityLevel.ACCOUNT, external_id="acc",
                              spend=D(spend), impressions=50000, clicks=900, conversions=D(conv),
                              conversion_value=D(value)))
    for s, value in zip(campaign.ad_sets, ("3000", "1000"), strict=True):
        w.db.add(MetricsDaily(metric_date=day, platform="meta", entity_level=EntityLevel.AD_SET,
                              external_id=s.external_id, ad_set_id=s.id, spend=D("500"), impressions=25000,
                              clicks=450, conversions=D("4"), conversion_value=D(value)))
    w.db.flush()
    w.db.add(SocialInteraction(platform="instagram", channel="comment", external_id="e1", text="kötü",
                               received_at=datetime(2026, 12, 9, 10, tzinfo=UTC), intent="complaint",
                               status=InteractionStatus.ESCALATED))
    w.db.flush()
    r = w.stack.reports.daily()
    assert r.data["day"] == "2026-12-09" and r.data["account"]["roas"] == 4.0
    assert r.data["account"]["cpa"] == 125.0 and r.data["previous_day"]["spend"] == 800.0
    assert r.data["community"]["open_escalations"] == 1
    assert "ROAS: 4.0 (hedef 3.5) ✅" in r.text and "CPA: 125,00 TRY" in r.text and "(+25%)" in r.text
    assert "Açık eskalasyon: 1 ⚠️" in r.text and "Planlanan günlük: 800,00 TRY" in r.text
    from app.reporting.daily import deliver

    deliver(w.db, w.settings, w.stack.notifications, r)
    assert w.log.sent[-1].title == "[DRY_RUN] Günlük rapor — 09.12.2026"
    assert audits(w.db, "report.daily")[-1].response["data"]["account"]["spend"] == 1000.0
    wk = w.stack.reports.weekly()
    assert wk.data["account"]["spend"] == 1800.0 and "Bu hafta strateji raporu üretilmedi" in wk.text


def test_daily_report_handles_empty_data(w: World) -> None:
    r = w.stack.reports.daily()
    assert r.data["account"]["roas"] is None and "ROAS: — (hedef" in r.text and "ONAY BEKLEYEN: 0" in r.text


# --- işler + beat --------------------------------------------------------------------------------
def runner_for(w: World) -> Callable[..., dict[str, Any]]:
    def run(name: str, body: Callable[[Stack], dict[str, Any]]) -> dict[str, Any]:
        conn = w.db.connection()
        return jobs.run_job(name, body, settings=w.settings, stack_factory=lambda s, _st: w.make(s),
                            sessionmaker=lambda: Session(bind=conn, join_transaction_mode="create_savepoint",
                                                         expire_on_commit=False))
    return run


def test_jobs_run_end_to_end(w: World) -> None:
    run = runner_for(w)
    e = w.stack.scheduler.schedule(w.creative(), "instagram")
    assert run("notify_pending", jobs.notify_pending)["announced"] == 1
    w.decide(e.approval_id)
    assert run("approvals_housekeeping", jobs.approvals_housekeeping)["messages_closed"] == 1
    w.clock.t = e.scheduled_at + timedelta(minutes=1)
    assert run("publish_due_posts", jobs.publish_due_posts)["published"] == 1
    out = run("sync_metrics", jobs.sync_metrics)
    assert set(out) == {"meta", "tiktok"}
    assert run("run_optimizer", lambda st: jobs.run_optimizer(st, "daily"))["evaluated"] is not None
    assert run("daily_report", jobs.daily_report)["delivered"] == ["log"]
    weekly = run("weekly_report", jobs.weekly_report)
    assert "report_id" in weekly["strategy"] and weekly["delivered"] == ["log"]


def test_process_interaction_job(w: World) -> None:
    it, _ = w.stack.community.ingest(IncomingInteraction(
        platform="instagram", channel="comment", external_id="j1", text="harika!", received_at=w.clock()))
    w.db.flush()
    out = runner_for(w)("process_interaction", lambda st: jobs.process_interaction(st, str(it.id)))
    assert out["action"] == "reply"
    again = runner_for(w)("process_interaction", lambda st: jobs.process_interaction(st, str(it.id)))
    assert again["action"] == "skip"


def test_failed_job_rolls_back_audits_and_alerts(w: World) -> None:
    def body(st: Stack) -> dict[str, Any]:
        st.notifications.report("yarım iş", "geri alınmalı")
        raise RuntimeError("beklenmeyen")

    with pytest.raises(RuntimeError):
        runner_for(w)("broken", body)
    assert audits(w.db, "notification.report") == []  # iş içindeki yazımlar geri alındı
    fail = audits(w.db, "job.broken")
    assert fail and fail[0].outcome == AuditOutcome.FAILURE and "beklenmeyen" in fail[0].error
    assert any("Zamanlanmış iş hata verdi" in (m.title or "") for m in w.log.sent)


def test_beat_schedule() -> None:
    sched = beat_schedule(Settings(_env_file=None, daily_report_hour=9, weekly_report_weekday=0))
    assert sched["daily-report"]["schedule"].hour == {9}
    assert sched["optimizer-daily"]["schedule"].hour == {8} and sched["optimizer-daily"]["args"] == ("daily",)
    assert sched["weekly-report"]["schedule"].day_of_week == {1}  # Pazartesi (Celery: 0 = Pazar)
    assert sched["publish-due-posts"]["schedule"].minute == set(range(60))
    from app.scheduling.tasks import celery_app

    assert {v["task"] for v in sched.values()} <= set(celery_app.tasks)


# --- webhook'lar ----------------------------------------------------------------------------------
@pytest.fixture
def hooks(db: Session) -> Iterator[tuple[TestClient, World, list[str]]]:
    w = World(db, meta_app_secret="appsecret", meta_webhook_verify_token="verify", meta_page_id="PAGE1",
              telegram_webhook_secret="tgsecret", slack_signing_secret="slsecret")
    dispatched: list[str] = []
    app = create_app()
    app.dependency_overrides[deps.settings_dep] = lambda: w.settings
    app.dependency_overrides[webhooks.job_runner_dep] = lambda: runner_for(w)
    app.dependency_overrides[webhooks.dispatcher_dep] = lambda: (lambda ids, _bg: dispatched.extend(ids) or "test")
    with TestClient(app) as c:
        yield c, w, dispatched


def signed(body: bytes, secret: str = "appsecret") -> dict[str, str]:
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


META_BODY = {"object": "instagram", "entry": [{"id": "IG1", "time": 1765353600, "changes": [
    {"field": "comments", "value": {"id": "c100", "text": "Fiyat nedir?", "from": {"id": "u7", "username": "ali"},
                                    "media": {"id": "m1"}}}]}]}


def test_meta_verify_handshake(hooks: tuple[TestClient, World, list[str]]) -> None:
    c, _, _ = hooks
    ok = c.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "verify",
                                          "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert c.get("/webhooks/meta", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                            "hub.challenge": "42"}).status_code == 403


def test_meta_events_signed_ingested_once(hooks: tuple[TestClient, World, list[str]]) -> None:
    c, w, dispatched = hooks
    body = json.dumps(META_BODY).encode()
    assert c.post("/webhooks/meta", content=body, headers={"Content-Type": "application/json"}).status_code == 401
    bad = signed(body, "wrong")
    assert c.post("/webhooks/meta", content=body, headers=bad).status_code == 401
    r = c.post("/webhooks/meta", content=body, headers=signed(body))
    assert r.status_code == 200 and r.json() == {"received": 1, "new": 1, "dispatch": "test"}
    r2 = c.post("/webhooks/meta", content=body, headers=signed(body))  # Meta yeniden gönderimi
    assert r2.json()["new"] == 0 and len(dispatched) == 1
    row = w.db.execute(select(SocialInteraction).where(SocialInteraction.external_id == "c100")).scalar_one()
    assert row.author_handle == "ali" and row.post_external_id == "m1" and row.status == InteractionStatus.NEW


def test_parse_meta_events_variants() -> None:
    s = Settings(_env_file=None, meta_page_id="PAGE1", meta_instagram_business_id="IG1")
    payload = {"object": "page", "entry": [{"id": "PAGE1", "changes": [
        {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "fc1", "post_id": "P_1",
                                    "parent_id": "P_1", "message": "Kaç TL?", "from": {"id": "u1", "name": "Ayşe"},
                                    "created_time": 1765353600}},
        {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "fc2", "post_id": "P_1",
                                    "message": "Teşekkürler", "from": {"id": "PAGE1"}}},  # markanın kendisi
        {"field": "feed", "value": {"item": "reaction", "verb": "add"}}]}],
    }
    evs = webhooks.parse_meta_events(payload, s)
    assert [(e.external_id, e.channel, e.thread_external_id) for e in evs] == [("fc1", "comment", None)]
    dm = {"object": "instagram", "entry": [{"id": "IG1", "messaging": [
        {"sender": {"id": "u9"}, "recipient": {"id": "IG1"}, "timestamp": 1765353600000,
         "message": {"mid": "mid1", "text": "Merhaba"}},
        {"sender": {"id": "IG1"}, "recipient": {"id": "u9"}, "timestamp": 1765353600000,
         "message": {"mid": "mid2", "text": "yankı", "is_echo": True}}]}]}
    evs = webhooks.parse_meta_events(dm, s)
    assert len(evs) == 1 and evs[0].channel == "dm" and evs[0].platform == "instagram"
    assert evs[0].received_at == datetime.fromtimestamp(1765353600, UTC)


def test_telegram_webhook_requires_secret(hooks: tuple[TestClient, World, list[str]]) -> None:
    c, _, _ = hooks
    upd = {"callback_query": {"id": "1", "from": {"id": 1}, "data": "ap:x:approve"}}
    assert c.post("/webhooks/telegram", json=upd).status_code == 401
    r = c.post("/webhooks/telegram", json=upd, headers={"X-Telegram-Bot-Api-Secret-Token": "tgsecret"})
    assert r.status_code == 200 and r.json() == {"ok": False, "message": "Telegram yapılandırılmamış"}


def test_slack_webhook_signature_and_modal_errors(hooks: tuple[TestClient, World, list[str]]) -> None:
    c, _, _ = hooks
    payload = {"type": "view_submission", "user": {"id": "U1"}, "view": {"callback_id": "approval_edit"}}
    body = urlencode({"payload": json.dumps(payload)}).encode()
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(b"slsecret", b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    hdr = {"Content-Type": "application/x-www-form-urlencoded", "X-Slack-Request-Timestamp": ts}
    assert c.post("/webhooks/slack/interactions", content=body,
                  headers={**hdr, "X-Slack-Signature": "v0=bad"}).status_code == 401
    r = c.post("/webhooks/slack/interactions", content=body, headers={**hdr, "X-Slack-Signature": sig})
    assert r.status_code == 200 and r.json()["response_action"] == "errors"


def test_webhooks_fail_closed_without_secrets(db: Session) -> None:
    app = create_app()
    app.dependency_overrides[deps.settings_dep] = lambda: Settings(_env_file=None)
    with TestClient(app) as c:
        assert c.post("/webhooks/meta", content=b"{}").status_code == 503
        assert c.post("/webhooks/telegram", json={}).status_code == 503
        assert c.post("/webhooks/slack/interactions", content=b"payload=%7B%7D").status_code == 503
        assert c.get("/webhooks/meta").status_code == 503


# --- organik istatistik senkronu + preflight (Aşama 5) ------------------------------------------
def test_organic_insights_upsert_and_feed_best_time(w: World) -> None:
    from app.scheduling.organic_metrics import OrganicMetricsSync

    e = scheduled(w)
    w.stack.scheduler.publish_due()
    sync = OrganicMetricsSync(w.db, w.settings, lambda p: w.social[p], now=w.clock)
    assert sync.sync().updated == 1
    assert sync.sync().updated == 1  # aynı satır güncellenir, çoğalmaz
    rows = w.db.execute(select(MetricsDaily).where(MetricsDaily.content_calendar_id == e.id)).scalars().all()
    assert len(rows) == 1 and rows[0].reach > 0 and rows[0].engagement_rate_pct is not None
    w.social["instagram"].fail_next.append(PlatformError("izin yok", platform="meta"))
    failed = sync.sync()
    assert failed.updated == 0 and "izin yok" in failed.errors[0]
    out = runner_for(w)("sync_organic_metrics", jobs.sync_organic_metrics)
    assert out["updated"] == 1


def test_organic_insights_meta_parsing() -> None:
    import httpx

    from app.integrations.meta.social import MetaSocialClient

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/insights"):
            return httpx.Response(200, json={"data": [{"name": "reach", "values": [{"value": 1200}]},
                                                      {"name": "likes", "values": [{"value": 80}]},
                                                      {"name": "saved", "values": [{"value": 9}]},
                                                      {"name": "views", "values": [{"value": 2000}]}]})
        return httpx.Response(200, json={"reactions": {"summary": {"total_count": 40}},
                                         "comments": {"summary": {"total_count": 5}}, "shares": {"count": 3},
                                         "insights": {"data": [{"name": "post_impressions_unique",
                                                                "values": [{"value": 900}]}]}})

    s = Settings(_env_file=None, meta_page_access_token="t", meta_page_id="P", meta_instagram_business_id="I")
    ig = MetaSocialClient(s, "instagram", transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    i = ig.get_post_insights("m1")
    assert (i.reach, i.likes, i.saves, i.impressions) == (1200, 80, 9, 2000)
    fb = MetaSocialClient(s, "facebook", transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    f = fb.get_post_insights("P_1")
    assert (f.reach, f.likes, f.comments, f.shares) == (900, 40, 5, 3)


def test_preflight_dry_run_warns_live_fails(db: Session) -> None:
    from app.preflight import Preflight, render

    engine = db.get_bind().engine
    dry = Preflight(Settings(_env_file=None, brand_config_path="config/brand.demo.yaml"), engine,
                    redis_ping=lambda: True).run()
    assert not any(c.status == "FAIL" for c in dry)
    assert {c.name for c in dry if c.status == "OK"} >= {"Şema sürümü", "Audit değiştirilemezliği", "Marka rehberi"}
    live = Settings(_env_file=None, dry_run=False, live_mode_confirmation="I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT",
                    secret_key="x" * 40, brand_config_path="config/yok.yaml")
    checks = Preflight(live, engine, redis_ping=lambda: False).run()
    failed = {c.name for c in checks if c.status == "FAIL"}
    assert {"Kimlik bilgileri", "Onay kanalı", "Panel girişi", "Redis (Celery)", "Marka rehberi"} <= failed
    assert "canlıya geçmeyin" in render(checks)


def test_preflight_reports_account_currency_and_spend_cap(db: Session) -> None:
    from app.integrations.ads.base import AccountInfo
    from app.preflight import Preflight

    class Acc:
        def get_account_info(self) -> AccountInfo:
            return AccountInfo("act_1", "USD", "Europe/Istanbul", None, D("0"), "ACTIVE")

    s = Settings(_env_file=None, meta_ad_account_id="act_1", meta_system_user_token="tok",
                 enabled_ad_platforms=["meta"])
    checks = {c.name: c for c in Preflight(s, None, ad_factory=lambda _p: Acc()).run()}
    assert checks["meta hesabı (okuma)"].status == "FAIL"  # para birimi uyuşmuyor
    assert checks["meta hesap harcama limiti"].status == "WARN"
    assert checks["Veritabanı"].status == "FAIL"


# --- Aşama 5: çok süreçli DRY_RUN (Docker: api + worker ayrı simülatör örnekleri) --------------------------

def test_simulator_ids_unique_across_processes_and_adopts_unknown_entities() -> None:
    from app.integrations.ads.base import CampaignSpec
    from app.integrations.ads.mock import SimulatedAdPlatform
    from app.integrations.social.base import PublishRequest
    from app.integrations.social.mock import SimulatedSocialClient

    api_proc, worker_proc = SimulatedAdPlatform("meta"), SimulatedAdPlatform("meta")
    spec = CampaignSpec(name="X", objective="OUTCOME_SALES", daily_budget=Decimal("100"))
    a, b = api_proc.create_campaign(spec), worker_proc.create_campaign(spec)
    assert a != b and a.startswith("sim_c_1_")
    # Diğer süreçte oluşturulmuş varlık duraklatılabilir (acil durdurma her süreçte çalışmalı)
    worker_proc.set_status("campaign", a, "PAUSED")
    worker_proc.set_daily_budget("ad_set", "sim_as_x", Decimal("50"))
    assert worker_proc.entities[a].status == "PAUSED"
    assert worker_proc.entities["sim_as_x"].daily_budget == Decimal("50")
    # Yorgunluk rotasyonu başka süreçte kurulmuş reklam setine yeni reklam ekleyebilmeli
    from app.integrations.ads.base import AdSpec
    created = worker_proc.create_ad(AdSpec(ad_set_external_id="sim_as_other", name="v2", headline="h",
                                           primary_text="t", description=None, cta="SHOP_NOW",
                                           destination_url="https://x.example"))
    assert worker_proc.entities[created.ad_id].parent == "sim_as_other"

    s1, s2 = SimulatedSocialClient("instagram"), SimulatedSocialClient("instagram")
    req = PublishRequest(platform="instagram", post_format="feed_image", caption="c", idempotency_key="k")
    assert s1.publish(req).external_id != s2.publish(req).external_id


def test_approval_message_links_dashboard(db: Session) -> None:
    from app.db.enums import RiskLevel
    from app.notifications.service import NotificationService

    s = Settings(_env_file=None, dashboard_base_url="https://panel.example.com/")
    req = ApprovalRequest(id=uuid.uuid4(), action_type=ApprovalActionType.PAUSE_ENTITY, title="t", summary="s",
                          risk_level=RiskLevel.LOW, expires_at=datetime.now(UTC) + timedelta(hours=1),
                          payload={}, requested_by="test")
    msg = NotificationService(db, s, {}).approval_message(req)
    assert "Panel: https://panel.example.com/approvals" in msg.text
