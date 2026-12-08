from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError, StatementError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.default_rules import DEFAULT_RULES
from app.db.enums import (
    ActorType,
    AdPlatform,
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    CampaignObjective,
    ComplianceStatus,
    CreativeAngle,
    CreativeStatus,
    CreativeType,
    EntityLevel,
    EntityStatus,
    RiskLevel,
)
from app.db.models import (
    Ad,
    AdSet,
    ApprovalRequest,
    AuditLog,
    Campaign,
    ContentCalendar,
    Creative,
    MetricsDaily,
    OptimizationRule,
)

NOW = datetime.now(UTC)


def _campaign(**kw: Any) -> Campaign:
    base: dict[str, Any] = dict(
        platform=AdPlatform.META,
        name="Test Kampanyası",
        objective=CampaignObjective.SALES,
        daily_budget=Decimal("500"),
        created_by="test",
    )
    base.update(kw)
    return Campaign(**base)


def _creative(**kw: Any) -> Creative:
    base: dict[str, Any] = dict(
        creative_type=CreativeType.AD_COPY,
        angle=CreativeAngle.PAIN_POINT,
        variant_label="A",
        headline="Başlık",
        primary_text="Ana metin",
        cta="SHOP_NOW",
        generated_by="test",
    )
    base.update(kw)
    return Creative(**base)


def _approval(**kw: Any) -> ApprovalRequest:
    base: dict[str, Any] = dict(
        action_type=ApprovalActionType.LAUNCH_CAMPAIGN,
        risk_level=RiskLevel.HIGH,
        title="Kampanyayı yayına al",
        summary="Özet",
        target_type="campaign",
        payload={"campaign_id": "x", "to_status": "active"},
        requested_by="media_buyer_agent",
        expires_at=NOW + timedelta(hours=24),
        idempotency_key=str(uuid.uuid4()),
        dry_run=True,
    )
    base.update(kw)
    return ApprovalRequest(**base)


def _expect_db_error(db: Session, exc_type: type[Exception] = IntegrityError) -> Any:
    """Kısıt ihlallerini savepoint içinde yakalar; dış işlem kullanılabilir kalır."""

    class _Ctx:
        def __enter__(self) -> None:
            self.sp = db.begin_nested()

        def __exit__(self, et: Any, ev: Any, tb: Any) -> bool:
            if et is None:
                try:
                    db.flush()
                except exc_type:
                    self.sp.rollback()
                    return False
                self.sp.rollback()
                pytest.fail(f"{exc_type.__name__} bekleniyordu")
            self.sp.rollback()
            return issubclass(et, exc_type)

    return _Ctx()


# ---------------------------------------------------------------------------
def test_all_required_tables_exist(db: Session) -> None:
    tables = set(
        db.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
    )
    required = {
        "campaigns", "creatives", "content_calendar", "optimization_rules",
        "approval_queue", "audit_logs", "metrics_daily",
    }
    assert required <= tables
    assert {"ad_sets", "ads", "social_interactions", "strategy_reports"} <= tables


def test_full_ad_hierarchy_roundtrip(db: Session) -> None:
    camp = _campaign()
    creative = _creative(campaign=camp)
    ad_set = AdSet(
        campaign=camp, platform=AdPlatform.META, name="TR 25-44",
        daily_budget=Decimal("250"), targeting={"geo": ["TR"], "age": [25, 44]},
    )
    ad = Ad(
        ad_set=ad_set, creative=creative, platform=AdPlatform.META, name="Ad A",
        destination_url="https://example.com/urun",
        utm_params={"utm_source": "meta", "utm_medium": "paid_social"},
    )
    db.add_all([camp, creative, ad_set, ad])
    db.flush()
    db.refresh(camp)
    assert camp.status == EntityStatus.DRAFT
    assert camp.currency == "TRY"
    assert camp.ad_sets[0].ads[0].creative.headline == "Başlık"


def test_enum_check_rejects_unknown_value(db: Session) -> None:
    db.add(_campaign())
    db.flush()
    with _expect_db_error(db, DBAPIError):
        db.execute(text("UPDATE campaigns SET status = 'flying'"))


def test_campaign_cannot_have_both_budget_types(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_campaign(lifetime_budget=Decimal("1000")))


def test_negative_budget_rejected(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_campaign(daily_budget=Decimal("-1")))


def test_pushed_campaign_requires_external_id(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_campaign(status=EntityStatus.PAUSED))
    db.add(_campaign(status=EntityStatus.PAUSED, external_id="120200000000001"))
    db.flush()


def test_creative_cannot_be_approved_without_compliance(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_creative(status=CreativeStatus.APPROVED))
    db.add(_creative(status=CreativeStatus.APPROVED, compliance_status=ComplianceStatus.PASSED))
    db.flush()


def test_creative_variant_labels_unique_per_group(db: Session) -> None:
    group = uuid.uuid4()
    db.add(_creative(variant_group=group, variant_label="A"))
    db.flush()
    with _expect_db_error(db):
        db.add(_creative(variant_group=group, variant_label="A"))


def test_approval_decision_must_be_recorded(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_approval(status=ApprovalStatus.APPROVED))
    with _expect_db_error(db):
        db.add(_approval(status=ApprovalStatus.EDITED, decided_by="ayse", decided_at=NOW))
    db.add(
        _approval(
            status=ApprovalStatus.APPROVED, decided_by="telegram:123", decided_at=NOW,
            decision_channel="telegram",
        )
    )
    db.flush()


def test_approval_idempotency_key_unique(db: Session) -> None:
    db.add(_approval(idempotency_key="k1"))
    db.flush()
    with _expect_db_error(db):
        db.add(_approval(idempotency_key="k1"))


def test_published_post_requires_external_reference(db: Session) -> None:
    common = dict(
        platform="instagram", post_format="reel", caption="Merhaba",
        scheduled_at=NOW + timedelta(hours=2),
    )
    with _expect_db_error(db):
        db.add(ContentCalendar(**common, status="published", idempotency_key="p1"))
    db.add(
        ContentCalendar(
            **common, status="published", published_at=NOW, external_post_id="1789",
            idempotency_key="p2",
        )
    )
    db.flush()


def test_metrics_derived_columns(db: Session) -> None:
    m = MetricsDaily(
        metric_date=date(2026, 12, 1), platform="meta", entity_level=EntityLevel.AD_SET,
        external_id="as_1", spend=Decimal("360"), impressions=20000, reach=8000,
        clicks=400, conversions=Decimal("2"), conversion_value=Decimal("1440"),
        likes=60, comments=10, shares=5, saves=5,
    )
    db.add(m)
    db.flush()
    db.refresh(m)
    assert m.ctr_pct == Decimal("2.0000")
    assert m.cpm == Decimal("18.0000")
    assert m.cpc == Decimal("0.9000")
    assert m.cpa == Decimal("180.0000")
    assert m.roas == Decimal("4.0000")
    assert m.engagement_rate_pct == Decimal("1.0000")


def test_metrics_derived_columns_null_on_zero_division(db: Session) -> None:
    m = MetricsDaily(
        metric_date=date(2026, 12, 1), platform="meta", entity_level=EntityLevel.AD,
        external_id="ad_0",
    )
    db.add(m)
    db.flush()
    db.refresh(m)
    assert (m.ctr_pct, m.cpm, m.cpc, m.cpa, m.roas, m.engagement_rate_pct) == (None,) * 6


def test_metrics_hourly_upsert_updates_todays_row(db: Session) -> None:
    key = dict(metric_date=date(2026, 12, 8), platform="meta", entity_level="ad_set", external_id="as_9")
    for spend, conv in [(Decimal("100"), 0), (Decimal("250"), 1)]:
        stmt = pg_insert(MetricsDaily).values(**key, spend=spend, conversions=conv)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_metrics_daily_metric_date_platform_entity_level_external_id",
            set_={"spend": stmt.excluded.spend, "conversions": stmt.excluded.conversions,
                  "last_synced_at": func.now()},
        )
        db.execute(stmt)
    rows = db.execute(select(MetricsDaily).filter_by(external_id="as_9")).scalars().all()
    assert len(rows) == 1
    db.refresh(rows[0])
    assert rows[0].spend == Decimal("250.00")
    assert rows[0].cpa == Decimal("250.0000")


def test_negative_metrics_rejected(db: Session) -> None:
    with _expect_db_error(db):
        db.add(MetricsDaily(metric_date=date(2026, 12, 1), platform="meta",
                            entity_level=EntityLevel.AD, external_id="neg", spend=Decimal("-5")))


def _audit(**kw: Any) -> AuditLog:
    base: dict[str, Any] = dict(
        actor_type=ActorType.AGENT, actor_id="media_buyer_agent", action="ad_set.pause",
        entity_type="ad_set", entity_id="as_1", platform="meta",
        outcome=AuditOutcome.SIMULATED, dry_run=True,
        decision={"reason": "Harcama 2x CPA, dönüşüm 0", "inputs": {"spend": 400, "conversions": 0}},
    )
    base.update(kw)
    return AuditLog(**base)


def test_audit_log_requires_reason(db: Session) -> None:
    with _expect_db_error(db):
        db.add(_audit(decision={"inputs": {}}))


def test_audit_logs_are_append_only(db: Session) -> None:
    entry = _audit()
    db.add(entry)
    db.flush()
    assert entry.id is not None
    with _expect_db_error(db, DBAPIError):
        db.execute(text("UPDATE audit_logs SET action = 'tampered' WHERE id = :i"), {"i": entry.id})
    with _expect_db_error(db, DBAPIError):
        db.execute(text("DELETE FROM audit_logs WHERE id = :i"), {"i": entry.id})
    with _expect_db_error(db, DBAPIError):
        db.execute(text("TRUNCATE audit_logs"))
    assert db.execute(select(AuditLog.action).where(AuditLog.id == entry.id)).scalar_one() == "ad_set.pause"


def test_audit_log_id_cannot_be_forged(db: Session) -> None:
    with _expect_db_error(db, DBAPIError):
        db.execute(
            text(
                "INSERT INTO audit_logs (id, actor_type, actor_id, action, outcome, dry_run, decision) "
                "VALUES (999999, 'system', 's', 'x', 'success', true, '{\"reason\": \"r\"}')"
            )
        )


def test_python_side_enum_validation(db: Session) -> None:
    with _expect_db_error(db, StatementError):
        db.add(_campaign(status="flying"))


# ---------------------------------------------------------------------------
# Varsayılan kurallar
# ---------------------------------------------------------------------------
def test_default_rules_seeded(db: Session) -> None:
    rules = {r.name: r for r in db.execute(select(OptimizationRule)).scalars()}
    assert set(rules) == {r["name"] for r in DEFAULT_RULES}
    assert rules["kill_switch_no_conversion"].frequency == "hourly"
    assert all(r.is_active for r in rules.values())


def _walk_refs(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in {"ref", "days_ref", "multiplier_ref", "pct_ref"}:
                found.append(v)
            else:
                found.extend(_walk_refs(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_walk_refs(item))
    return found


@pytest.mark.parametrize("rule", DEFAULT_RULES, ids=lambda r: r["name"])
def test_default_rule_refs_point_to_real_settings(rule: dict[str, Any]) -> None:
    refs = _walk_refs(rule["conditions"]) + _walk_refs(rule["action"])
    assert refs, "kural en az bir ayara bağlı olmalı"
    for ref in refs:
        assert ref in Settings.model_fields, f"bilinmeyen ayar: {ref}"


def test_optimization_rule_action_needs_type(db: Session) -> None:
    with _expect_db_error(db):
        db.add(OptimizationRule(
            name="bad", description="d", rule_type="custom", entity_level="ad",
            conditions={"all": []}, action={"pct": 10}, frequency="daily",
        ))
