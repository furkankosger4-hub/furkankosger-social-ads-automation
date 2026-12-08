"""Uçtan uca: brief -> üretim -> uyumluluk -> onay kuyruğu -> karar (PostgreSQL)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker
from app.agents.creative.generator import CreativeGenerator, GenerationError
from app.agents.creative.schemas import (
    AdCopySet,
    AdCopyVariant,
    CreativeBrief,
    RepairedAdCopyVariant,
    TextPost,
    ToneReview,
)
from app.core.config import Settings
from app.db.enums import (
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    ComplianceStatus,
    CreativeStatus,
    CreativeType,
    RiskLevel,
)
from app.db.models import ApprovalRequest, AuditLog, Creative
from app.safety.approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalEditRejectedError,
    ApprovalExpiredError,
    ApprovalService,
)
from tests.fakes import ScriptedLLM, example_brand

BRIEF = CreativeBrief(theme="Kış kampanyası", offer_id="hosgeldin10", platforms=["instagram", "facebook"])


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def brand():  # type: ignore[no-untyped-def]
    return example_brand()


@pytest.fixture
def llm(brand) -> ScriptedLLM:  # type: ignore[no-untyped-def]
    return ScriptedLLM(brand)


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None)


@pytest.fixture
def approvals(db: Session, settings: Settings, clock: Clock) -> ApprovalService:
    return ApprovalService(db, settings, now=clock)


@pytest.fixture
def gen(db: Session, settings: Settings, brand, llm: ScriptedLLM, approvals: ApprovalService) -> CreativeGenerator:  # type: ignore[no-untyped-def]
    checker = ComplianceChecker(brand, llm, tone_review=True)
    return CreativeGenerator(db, settings, brand, llm, checker, approvals)


def _variant(angle: str, **kw: Any) -> AdCopyVariant:
    base = dict(angle=angle, hook="Kısa hook", headline="Temiz başlık", primary_text="Temiz ve sade bir metin.",
                description="Açıklama", cta="SHOP_NOW", rationale="r")
    base.update(kw)
    return AdCopyVariant(**base)  # type: ignore[arg-type]


def _audits(db: Session, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


# ---------------------------------------------------------------------------
def test_ad_copy_generates_three_angles_and_queues_approvals(db: Session, gen: CreativeGenerator) -> None:
    result = gen.generate_ad_copy(BRIEF)

    assert [c.variant_label for c in result.creatives] == ["A", "B", "C"]
    assert [c.angle.value for c in result.creatives] == ["pain_point", "social_proof", "urgency_offer"]
    assert len({c.variant_group for c in result.creatives}) == 1
    assert all(c.status == CreativeStatus.PENDING_APPROVAL for c in result.creatives)
    assert all(c.compliance_status == ComplianceStatus.PASSED for c in result.creatives)
    assert all(c.headline and c.primary_text and c.cta for c in result.creatives)
    assert result.blocked == []

    assert len(result.approvals) == 3
    for req, creative in zip(result.approvals, result.creatives, strict=True):
        assert req.action_type == ApprovalActionType.PUBLISH_CREATIVE
        assert req.status == ApprovalStatus.PENDING
        assert req.risk_level == RiskLevel.MEDIUM
        assert req.target_id == creative.id
        assert req.dry_run is True
        assert creative.headline in req.summary
    assert len(_audits(db, "creative.generated")) == 3
    assert len(_audits(db, "approval.requested")) == 3


def test_offer_from_brief_reaches_prompt(gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    gen.generate_ad_copy(BRIEF)
    first = llm.calls[0]
    assert "İlk siparişte %10 indirim" in first["prompt"]
    assert "HOSGELDIN10" in first["prompt"]
    assert "garanti" in first["system"]  # yasaklı kelimeler sistem prompt'unda


def test_violating_variant_is_repaired(db: Session, gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    bad = _variant("pain_point", headline="Garantili sonuç")
    llm.script(AdCopySet, AdCopySet(variants=[bad, _variant("social_proof"), _variant("urgency_offer")]))
    llm.script(RepairedAdCopyVariant, RepairedAdCopyVariant(
        variant=_variant("pain_point", headline="Fark edilir sonuç"), changes=["'garantili' çıkarıldı"]))

    result = gen.generate_ad_copy(BRIEF)
    a = result.creatives[0]
    assert a.headline == "Fark edilir sonuç"
    assert a.compliance_status == ComplianceStatus.PASSED
    assert a.compliance_report["repair_history"][0]["violations"][0]["code"] == "BANNED_WORD"
    assert a.content["repair_changes"] == ["'garantili' çıkarıldı"]
    repair_call = next(c for c in llm.calls if c["output_type"] == "RepairedAdCopyVariant")
    assert "angle=pain_point" in repair_call["prompt"] and "BANNED_WORD" in repair_call["prompt"]
    assert len(result.approvals) == 3


def test_unrepairable_variant_is_blocked_not_queued(db: Session, gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    llm.script(AdCopySet, AdCopySet(variants=[_variant("pain_point", hook="Kilolu musun?"),
                                              _variant("social_proof"), _variant("urgency_offer")]))
    llm.script(RepairedAdCopyVariant, RepairedAdCopyVariant(
        variant=_variant("pain_point", hook="Hâlâ kilolu musun?"), changes=[]))

    result = gen.generate_ad_copy(BRIEF)
    blocked = result.blocked[0]
    assert blocked.variant_label == "A"
    assert blocked.status == CreativeStatus.DRAFT
    assert blocked.compliance_status == ComplianceStatus.FAILED
    assert len(result.approvals) == 2
    assert all(r.target_id != blocked.id for r in result.approvals)
    outcomes = {a.outcome for a in _audits(db, "creative.generated") if a.entity_id == str(blocked.id)}
    assert outcomes == {AuditOutcome.BLOCKED}


def test_missing_angle_triggers_retry(gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    only_two = AdCopySet(variants=[_variant("pain_point"), _variant("social_proof")])
    llm.script(AdCopySet, only_two)  # ikinci çağrı mock'a düşer (3 açı)
    result = gen.generate_ad_copy(BRIEF)
    assert len(result.creatives) == 3
    assert [c["task"] for c in llm.calls if c["output_type"] == "AdCopySet"] == ["creative.ad_copy",
                                                                                  "creative.ad_copy.retry"]


def test_missing_angle_twice_raises(gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    only_one = AdCopySet(variants=[_variant("pain_point")])
    llm.script(AdCopySet, only_one, only_one)
    with pytest.raises(GenerationError):
        gen.generate_ad_copy(BRIEF)


def test_needs_review_goes_out_as_high_risk(gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    llm.script(ToneReview, ToneReview(score=4, on_brand=False, issues=["Fazla resmi"]))
    result = gen.generate_ad_copy(BRIEF)
    a = result.creatives[0]
    assert a.compliance_status == ComplianceStatus.NEEDS_REVIEW
    assert result.approvals[0].risk_level == RiskLevel.HIGH
    assert "TONE_OFF_BRAND" in result.approvals[0].summary


@pytest.mark.parametrize("method,ctype", [
    ("generate_reel_script", CreativeType.REEL_SCRIPT),
    ("generate_carousel", CreativeType.CAROUSEL),
    ("generate_static_image_brief", CreativeType.STATIC_IMAGE),
])
def test_other_formats(gen: CreativeGenerator, method: str, ctype: CreativeType) -> None:
    result = getattr(gen, method)(BRIEF)
    c = result.creatives[0]
    assert c.creative_type == ctype
    assert c.status == CreativeStatus.PENDING_APPROVAL
    assert c.media_prompts and all(p["prompt"] for p in c.media_prompts)
    assert c.content["hashtags"]
    assert len(result.approvals) == 1


def test_reel_script_structure(gen: CreativeGenerator) -> None:
    c = gen.generate_reel_script(BRIEF).creatives[0]
    scenes = c.content["scenes"]
    assert scenes[0]["time_range"].startswith("0-")
    assert {p["tool"] for p in c.media_prompts} >= {"heygen", "elevenlabs"}


def test_text_post_repair_path(gen: CreativeGenerator, llm: ScriptedLLM) -> None:
    llm.script(TextPost, TextPost(body="x" * 300, hashtags=[], cta="LEARN_MORE"),
               TextPost(body="Kısa ve net bir gönderi.", hashtags=["#kis"], cta="LEARN_MORE"))
    c = gen.generate_text_post(BRIEF, "x").creatives[0]
    assert c.target_platforms == ["x"]
    assert c.primary_text == "Kısa ve net bir gönderi."
    assert c.compliance_report["repair_history"][0]["violations"][0]["code"] == "CAPTION_TOO_LONG"


# ---------------------------------------------------------------------------
# Onay kararları
# ---------------------------------------------------------------------------
def test_approve_marks_creative_approved_and_executes(db: Session, gen: CreativeGenerator,
                                                      approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    req = approvals.decide(result.approvals[0].id, "approve", actor="telegram:42", channel="telegram")
    creative = db.get(Creative, req.target_id)
    assert creative is not None
    assert creative.status == CreativeStatus.APPROVED
    assert req.status == ApprovalStatus.EXECUTED
    assert req.decided_by == "telegram:42" and req.decision_channel == "telegram"
    assert req.execution_result["creative_status"] == "approved"
    assert _audits(db, "approval.approve")
    assert _audits(db, "approval.execute.publish_creative")[0].outcome == AuditOutcome.SIMULATED


def test_approving_needs_review_records_override(db: Session, gen: CreativeGenerator, llm: ScriptedLLM,
                                                 approvals: ApprovalService) -> None:
    llm.script(ToneReview, ToneReview(score=4, on_brand=False, issues=["x"]))
    result = gen.generate_ad_copy(BRIEF)
    approvals.decide(result.approvals[0].id, "approve", actor="dashboard:ayse", channel="dashboard")
    c = result.creatives[0]
    db.refresh(c)
    assert c.compliance_status == ComplianceStatus.PASSED
    assert c.compliance_report["human_override"]["by"] == "dashboard:ayse"


def test_reject(db: Session, gen: CreativeGenerator, approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    req = approvals.decide(result.approvals[1].id, "reject", actor="slack:U1", channel="slack", note="Ton zayıf")
    assert req.status == ApprovalStatus.REJECTED
    assert req.decision_note == "Ton zayıf"
    assert db.get(Creative, req.target_id).status == CreativeStatus.REJECTED  # type: ignore[union-attr]


def test_edit_with_valid_text(db: Session, gen: CreativeGenerator, approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    req = approvals.decide(result.approvals[0].id, "edit", actor="dashboard:ayse", channel="dashboard",
                           edited_payload={"changes": {"headline": "Yeni ve net başlık", "cta": "ORDER_NOW"}})
    c = db.get(Creative, req.target_id)
    assert c is not None
    assert (c.headline, c.cta, c.status) == ("Yeni ve net başlık", "ORDER_NOW", CreativeStatus.APPROVED)
    assert req.edited_payload["changes"]["headline"] == "Yeni ve net başlık"
    assert req.execution_result["edited"] is True
    assert c.compliance_report["edited_by"] == "dashboard:ayse"


def test_edit_introducing_violation_is_rejected_and_request_stays_pending(
        db: Session, gen: CreativeGenerator, approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    req_id = result.approvals[0].id
    with pytest.raises(ApprovalEditRejectedError) as ei:
        approvals.decide(req_id, "edit", actor="dashboard:ayse", channel="dashboard",
                         edited_payload={"changes": {"headline": "%100 garantili"}})
    assert ei.value.details["violations"]
    req = db.get(ApprovalRequest, req_id)
    assert req is not None and req.status == ApprovalStatus.PENDING
    assert db.get(Creative, req.target_id).headline != "%100 garantili"  # type: ignore[union-attr]


@pytest.mark.parametrize("changes", [{"status": "live"}, {"cta": "BUY_EVERYTHING"}, {"content": "x"}])
def test_edit_cannot_touch_protected_or_invalid_fields(gen: CreativeGenerator, approvals: ApprovalService,
                                                       changes: dict[str, Any]) -> None:
    result = gen.generate_ad_copy(BRIEF)
    with pytest.raises(ApprovalEditRejectedError):
        approvals.decide(result.approvals[0].id, "edit", actor="a", channel="dashboard",
                         edited_payload={"changes": changes})


def test_double_decision_refused(gen: CreativeGenerator, approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    approvals.decide(result.approvals[0].id, "approve", actor="a", channel="dashboard")
    with pytest.raises(ApprovalAlreadyDecidedError):
        approvals.decide(result.approvals[0].id, "reject", actor="b", channel="telegram")


def test_expired_request_is_not_executed(db: Session, gen: CreativeGenerator, approvals: ApprovalService,
                                         clock: Clock) -> None:
    result = gen.generate_ad_copy(BRIEF)
    clock.t += timedelta(hours=25)
    with pytest.raises(ApprovalExpiredError):
        approvals.decide(result.approvals[0].id, "approve", actor="a", channel="dashboard")
    req = db.get(ApprovalRequest, result.approvals[0].id)
    assert req is not None and req.status == ApprovalStatus.EXPIRED
    assert db.get(Creative, req.target_id).status == CreativeStatus.PENDING_APPROVAL  # type: ignore[union-attr]


def test_expire_stale_and_pending(db: Session, gen: CreativeGenerator, approvals: ApprovalService,
                                  clock: Clock) -> None:
    gen.generate_ad_copy(BRIEF)
    assert len(approvals.pending()) == 3
    clock.t += timedelta(hours=24, seconds=1)
    assert approvals.pending() == []
    assert approvals.expire_stale() == 3
    assert approvals.expire_stale() == 0
    assert len(_audits(db, "approval.expired")) == 3


def test_submit_is_idempotent(db: Session, approvals: ApprovalService) -> None:
    kw = dict(action_type=ApprovalActionType.LAUNCH_CAMPAIGN, risk_level=RiskLevel.HIGH, title="t", summary="s",
              target_type="campaign", target_id=None, payload={"a": 1}, requested_by="test", idempotency_key="k-1")
    first = approvals.submit(**kw)  # type: ignore[arg-type]
    second = approvals.submit(**kw)  # type: ignore[arg-type]
    assert first.created and not second.created
    assert first.request.id == second.request.id


def test_action_without_handler_stays_approved(approvals: ApprovalService) -> None:
    sub = approvals.submit(action_type=ApprovalActionType.LAUNCH_CAMPAIGN, risk_level=RiskLevel.HIGH, title="t",
                           summary="s", target_type="campaign", target_id=None, payload={"a": 1},
                           requested_by="test", idempotency_key="k-2")
    req = approvals.decide(sub.request.id, "approve", actor="a", channel="dashboard")
    assert req.status == ApprovalStatus.APPROVED  # yürütücü Aşama 3'te kaydedilecek
    assert req.executed_at is None


def test_handler_failure_marks_execution_failed_and_rolls_back(db: Session, gen: CreativeGenerator,
                                                               approvals: ApprovalService) -> None:
    result = gen.generate_ad_copy(BRIEF)
    creative = result.creatives[0]
    creative.status = CreativeStatus.ARCHIVED  # işleyici 'onay beklemiyor' hatası verecek
    db.flush()
    req = approvals.decide(result.approvals[0].id, "approve", actor="a", channel="dashboard")
    assert req.status == ApprovalStatus.EXECUTION_FAILED
    assert "onay beklemiyor" in req.execution_result["error"]
    db.refresh(creative)
    assert creative.status == CreativeStatus.ARCHIVED
    assert _audits(db, "approval.execute.publish_creative")[0].outcome == AuditOutcome.FAILURE
