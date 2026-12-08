"""ORM modelleri.

Ana tablolar (istenen 7): campaigns, creatives, content_calendar,
optimization_rules, approval_queue, audit_logs, metrics_daily.

Destek tabloları (modüllerin çalışabilmesi için gerekli):
- ad_sets, ads            -> Meta/TikTok hiyerarşisi (Kampanya > Reklam seti > Reklam)
- social_interactions     -> Modül 3 yorum/DM kutusu
- strategy_reports        -> Modül 1 haftalık strateji/rakip istihbarat çıktıları
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import MONEY, Base, TimestampMixin, UUIDPkMixin, str_enum
from app.db.enums import (
    ActorType,
    AdPlatform,
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    CalendarStatus,
    CampaignObjective,
    ComplianceStatus,
    CreativeAngle,
    CreativeStatus,
    CreativeType,
    EntityLevel,
    EntityStatus,
    EvaluationFrequency,
    InteractionChannel,
    InteractionIntent,
    InteractionStatus,
    PostFormat,
    ReportType,
    RiskLevel,
    RuleType,
    SocialPlatform,
)

JSON_EMPTY_OBJ = sa.text("'{}'::jsonb")
JSON_EMPTY_ARR = sa.text("'[]'::jsonb")


# ---------------------------------------------------------------------------
# Modül 1: Strateji raporları
# ---------------------------------------------------------------------------
class StrategyReport(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "strategy_reports"

    report_type: Mapped[ReportType] = mapped_column(str_enum(ReportType, "report_type"))
    period_start: Mapped[date] = mapped_column(sa.Date)
    period_end: Mapped[date] = mapped_column(sa.Date)
    title: Mapped[str] = mapped_column(sa.String(200))
    summary: Mapped[str] = mapped_column(sa.Text)
    content_themes: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    winning_hooks: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    offer_angles: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    audience_hypotheses: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    competitor_insights: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    performance_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    sources: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    generated_by: Mapped[str] = mapped_column(sa.String(100))
    delivered_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    __table_args__ = (
        sa.CheckConstraint("period_end >= period_start", name="period_order"),
        sa.Index("ix_strategy_reports_type_period", "report_type", "period_start"),
    )


# ---------------------------------------------------------------------------
# Modül 4: Reklam hiyerarşisi
# ---------------------------------------------------------------------------
class Campaign(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "campaigns"

    platform: Mapped[AdPlatform] = mapped_column(str_enum(AdPlatform, "ad_platform"))
    external_id: Mapped[str | None] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.String(255))
    objective: Mapped[CampaignObjective] = mapped_column(str_enum(CampaignObjective, "objective"))
    status: Mapped[EntityStatus] = mapped_column(
        str_enum(EntityStatus, "status"), default=EntityStatus.DRAFT,
        server_default=EntityStatus.DRAFT.value,
    )
    effective_status: Mapped[str | None] = mapped_column(sa.String(64))  # platformun ham durumu
    daily_budget: Mapped[Decimal | None] = mapped_column(MONEY)
    lifetime_budget: Mapped[Decimal | None] = mapped_column(MONEY)
    currency: Mapped[str] = mapped_column(sa.String(3), server_default="TRY")
    start_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    utm_params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    hypothesis: Mapped[str | None] = mapped_column(sa.Text)
    strategy_report_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("strategy_reports.id", ondelete="SET NULL")
    )
    created_by: Mapped[str] = mapped_column(sa.String(100))
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    last_synced_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    ad_sets: Mapped[list[AdSet]] = relationship(back_populates="campaign", cascade="all, delete-orphan")
    creatives: Mapped[list[Creative]] = relationship(back_populates="campaign")

    __table_args__ = (
        sa.UniqueConstraint("platform", "external_id"),
        sa.CheckConstraint("daily_budget IS NULL OR daily_budget >= 0", name="daily_budget_nonneg"),
        sa.CheckConstraint("lifetime_budget IS NULL OR lifetime_budget >= 0", name="lifetime_budget_nonneg"),
        sa.CheckConstraint(
            "NOT (daily_budget IS NOT NULL AND lifetime_budget IS NOT NULL)", name="single_budget_type"
        ),
        sa.CheckConstraint("end_at IS NULL OR start_at IS NULL OR end_at > start_at", name="date_order"),
        sa.CheckConstraint(
            "status IN ('draft','pending_approval') OR external_id IS NOT NULL",
            name="external_id_when_pushed",
        ),
        sa.Index("ix_campaigns_status", "status"),
    )


class AdSet(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "ad_sets"

    campaign_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("campaigns.id", ondelete="CASCADE"))
    platform: Mapped[AdPlatform] = mapped_column(str_enum(AdPlatform, "ad_platform"))
    external_id: Mapped[str | None] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.String(255))
    status: Mapped[EntityStatus] = mapped_column(
        str_enum(EntityStatus, "status"), default=EntityStatus.DRAFT,
        server_default=EntityStatus.DRAFT.value,
    )
    effective_status: Mapped[str | None] = mapped_column(sa.String(64))
    daily_budget: Mapped[Decimal | None] = mapped_column(MONEY)
    lifetime_budget: Mapped[Decimal | None] = mapped_column(MONEY)
    optimization_goal: Mapped[str | None] = mapped_column(sa.String(64))
    bid_strategy: Mapped[str | None] = mapped_column(sa.String(64))
    bid_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    targeting: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    placements: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    audience_hypothesis: Mapped[str | None] = mapped_column(sa.Text)
    start_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_budget_change_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    campaign: Mapped[Campaign] = relationship(back_populates="ad_sets")
    ads: Mapped[list[Ad]] = relationship(back_populates="ad_set", cascade="all, delete-orphan")

    __table_args__ = (
        sa.UniqueConstraint("platform", "external_id"),
        sa.CheckConstraint("daily_budget IS NULL OR daily_budget >= 0", name="daily_budget_nonneg"),
        sa.CheckConstraint("lifetime_budget IS NULL OR lifetime_budget >= 0", name="lifetime_budget_nonneg"),
        sa.CheckConstraint(
            "NOT (daily_budget IS NOT NULL AND lifetime_budget IS NOT NULL)", name="single_budget_type"
        ),
        sa.CheckConstraint(
            "status IN ('draft','pending_approval') OR external_id IS NOT NULL",
            name="external_id_when_pushed",
        ),
        sa.Index("ix_ad_sets_campaign_status", "campaign_id", "status"),
    )


class Ad(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "ads"

    ad_set_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("ad_sets.id", ondelete="CASCADE"))
    creative_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("creatives.id", ondelete="RESTRICT"))
    platform: Mapped[AdPlatform] = mapped_column(str_enum(AdPlatform, "ad_platform"))
    external_id: Mapped[str | None] = mapped_column(sa.String(64))
    external_creative_id: Mapped[str | None] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.String(255))
    status: Mapped[EntityStatus] = mapped_column(
        str_enum(EntityStatus, "status"), default=EntityStatus.DRAFT,
        server_default=EntityStatus.DRAFT.value,
    )
    effective_status: Mapped[str | None] = mapped_column(sa.String(64))
    review_status: Mapped[str | None] = mapped_column(sa.String(64))  # platform reklam incelemesi
    rejection_reason: Mapped[str | None] = mapped_column(sa.Text)
    destination_url: Mapped[str] = mapped_column(sa.String(2048))
    utm_params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    last_synced_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    ad_set: Mapped[AdSet] = relationship(back_populates="ads")
    creative: Mapped[Creative] = relationship()

    __table_args__ = (
        sa.UniqueConstraint("platform", "external_id"),
        sa.CheckConstraint(
            "status IN ('draft','pending_approval') OR external_id IS NOT NULL",
            name="external_id_when_pushed",
        ),
        sa.Index("ix_ads_ad_set_status", "ad_set_id", "status"),
        sa.Index("ix_ads_creative", "creative_id"),
    )


# ---------------------------------------------------------------------------
# Modül 2: Kreatifler
# ---------------------------------------------------------------------------
class Creative(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "creatives"

    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("campaigns.id", ondelete="SET NULL")
    )
    strategy_report_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("strategy_reports.id", ondelete="SET NULL")
    )
    parent_creative_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("creatives.id", ondelete="SET NULL")
    )  # kreatif yorgunluğunda türetilen varyasyonlar
    creative_type: Mapped[CreativeType] = mapped_column(str_enum(CreativeType, "creative_type"))
    angle: Mapped[CreativeAngle] = mapped_column(str_enum(CreativeAngle, "angle"))
    target_platforms: Mapped[list[str]] = mapped_column(ARRAY(sa.String(16)), server_default="{}")
    variant_group: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), default=uuid.uuid4)
    variant_label: Mapped[str] = mapped_column(sa.String(8))  # A / B / C ...
    hook: Mapped[str | None] = mapped_column(sa.Text)
    headline: Mapped[str | None] = mapped_column(sa.String(255))
    primary_text: Mapped[str | None] = mapped_column(sa.Text)
    description: Mapped[str | None] = mapped_column(sa.String(255))
    cta: Mapped[str | None] = mapped_column(sa.String(32))  # SHOP_NOW, LEARN_MORE, BOOK_NOW ...
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)  # sahneler/slaytlar
    media_prompts: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    assets: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)  # depolama anahtarları/URL'ler
    language: Mapped[str] = mapped_column(sa.String(8), server_default="tr-TR")
    compliance_status: Mapped[ComplianceStatus] = mapped_column(
        str_enum(ComplianceStatus, "compliance_status"),
        default=ComplianceStatus.PENDING, server_default=ComplianceStatus.PENDING.value,
    )
    compliance_report: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    status: Mapped[CreativeStatus] = mapped_column(
        str_enum(CreativeStatus, "creative_status"),
        default=CreativeStatus.DRAFT, server_default=CreativeStatus.DRAFT.value,
    )
    generated_by: Mapped[str] = mapped_column(sa.String(100))
    generation_params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)

    campaign: Mapped[Campaign | None] = relationship(back_populates="creatives")

    __table_args__ = (
        sa.UniqueConstraint("variant_group", "variant_label"),
        # Uyumluluk denetiminden geçmemiş kreatif onaylanamaz / yayına alınamaz.
        sa.CheckConstraint(
            "status NOT IN ('approved','live') OR compliance_status = 'passed'",
            name="approved_requires_compliance",
        ),
        sa.Index("ix_creatives_status", "status"),
        sa.Index("ix_creatives_campaign", "campaign_id"),
    )


# ---------------------------------------------------------------------------
# Modül 3: İçerik takvimi ve topluluk
# ---------------------------------------------------------------------------
class ContentCalendar(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "content_calendar"

    creative_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("creatives.id", ondelete="SET NULL")
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("approval_queue.id", ondelete="SET NULL")
    )
    platform: Mapped[SocialPlatform] = mapped_column(str_enum(SocialPlatform, "social_platform"))
    post_format: Mapped[PostFormat] = mapped_column(str_enum(PostFormat, "post_format"))
    caption: Mapped[str] = mapped_column(sa.Text)
    hashtags: Mapped[list[str]] = mapped_column(ARRAY(sa.String(100)), server_default="{}")
    first_comment: Mapped[str | None] = mapped_column(sa.Text)
    media: Mapped[list[Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_ARR)
    scheduled_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    schedule_reason: Mapped[str | None] = mapped_column(sa.Text)  # neden bu saat seçildi
    status: Mapped[CalendarStatus] = mapped_column(
        str_enum(CalendarStatus, "calendar_status"),
        default=CalendarStatus.DRAFT, server_default=CalendarStatus.DRAFT.value,
    )
    published_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    external_post_id: Mapped[str | None] = mapped_column(sa.String(128))
    permalink: Mapped[str | None] = mapped_column(sa.String(2048))
    attempt_count: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    last_error: Mapped[str | None] = mapped_column(sa.Text)
    idempotency_key: Mapped[str] = mapped_column(sa.String(128), unique=True)

    __table_args__ = (
        sa.UniqueConstraint("platform", "external_post_id"),
        sa.CheckConstraint("attempt_count >= 0", name="attempts_nonneg"),
        sa.CheckConstraint(
            "status <> 'published' OR (published_at IS NOT NULL AND external_post_id IS NOT NULL)",
            name="published_has_ref",
        ),
        sa.Index("ix_content_calendar_due", "status", "scheduled_at"),
    )


class SocialInteraction(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "social_interactions"

    platform: Mapped[SocialPlatform] = mapped_column(str_enum(SocialPlatform, "social_platform"))
    channel: Mapped[InteractionChannel] = mapped_column(str_enum(InteractionChannel, "channel"))
    external_id: Mapped[str] = mapped_column(sa.String(128))
    thread_external_id: Mapped[str | None] = mapped_column(sa.String(128))
    post_external_id: Mapped[str | None] = mapped_column(sa.String(128))
    content_calendar_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("content_calendar.id", ondelete="SET NULL")
    )
    author_external_id: Mapped[str | None] = mapped_column(sa.String(128))
    author_handle: Mapped[str | None] = mapped_column(sa.String(255))
    text: Mapped[str] = mapped_column(sa.Text)
    received_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    intent: Mapped[InteractionIntent] = mapped_column(
        str_enum(InteractionIntent, "intent"),
        default=InteractionIntent.UNCLASSIFIED, server_default=InteractionIntent.UNCLASSIFIED.value,
    )
    intent_confidence: Mapped[Decimal | None] = mapped_column(sa.Numeric(4, 3))
    sentiment: Mapped[Decimal | None] = mapped_column(sa.Numeric(4, 3))  # -1..1
    is_sensitive: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    status: Mapped[InteractionStatus] = mapped_column(
        str_enum(InteractionStatus, "interaction_status"),
        default=InteractionStatus.NEW, server_default=InteractionStatus.NEW.value,
    )
    reply_text: Mapped[str | None] = mapped_column(sa.Text)
    replied_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    reply_external_id: Mapped[str | None] = mapped_column(sa.String(128))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("approval_queue.id", ondelete="SET NULL")
    )
    escalated_to: Mapped[str | None] = mapped_column(sa.String(100))
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)

    __table_args__ = (
        sa.UniqueConstraint("platform", "channel", "external_id"),
        sa.CheckConstraint(
            "intent_confidence IS NULL OR (intent_confidence >= 0 AND intent_confidence <= 1)",
            name="confidence_range",
        ),
        sa.CheckConstraint("sentiment IS NULL OR (sentiment >= -1 AND sentiment <= 1)", name="sentiment_range"),
        sa.Index("ix_social_interactions_inbox", "status", "received_at"),
    )


# ---------------------------------------------------------------------------
# Modül 4: Optimizasyon kuralları
# ---------------------------------------------------------------------------
class OptimizationRule(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "optimization_rules"

    name: Mapped[str] = mapped_column(sa.String(100), unique=True)
    description: Mapped[str] = mapped_column(sa.Text)
    rule_type: Mapped[RuleType] = mapped_column(str_enum(RuleType, "rule_type"))
    entity_level: Mapped[EntityLevel] = mapped_column(str_enum(EntityLevel, "entity_level"))
    platform: Mapped[AdPlatform | None] = mapped_column(str_enum(AdPlatform, "ad_platform"))  # NULL = tümü
    conditions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    action: Mapped[dict[str, Any]] = mapped_column(JSONB)
    frequency: Mapped[EvaluationFrequency] = mapped_column(str_enum(EvaluationFrequency, "frequency"))
    priority: Mapped[int] = mapped_column(sa.Integer, server_default="100")  # küçük = önce
    cooldown_hours: Mapped[int] = mapped_column(sa.Integer, server_default="24")
    requires_approval: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    is_active: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.true())
    last_evaluated_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_triggered_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

    __table_args__ = (
        sa.CheckConstraint("cooldown_hours >= 0", name="cooldown_nonneg"),
        sa.CheckConstraint("jsonb_typeof(conditions) = 'object'", name="conditions_object"),
        sa.CheckConstraint("jsonb_typeof(action) = 'object' AND action ? 'type'", name="action_has_type"),
        sa.Index("ix_optimization_rules_active", "is_active", "frequency", "priority"),
    )


# ---------------------------------------------------------------------------
# Modül 6: İnsan onay kuyruğu
# ---------------------------------------------------------------------------
class ApprovalRequest(UUIDPkMixin, TimestampMixin, Base):
    __tablename__ = "approval_queue"

    action_type: Mapped[ApprovalActionType] = mapped_column(str_enum(ApprovalActionType, "action_type"))
    status: Mapped[ApprovalStatus] = mapped_column(
        str_enum(ApprovalStatus, "approval_status"),
        default=ApprovalStatus.PENDING, server_default=ApprovalStatus.PENDING.value,
    )
    risk_level: Mapped[RiskLevel] = mapped_column(str_enum(RiskLevel, "risk_level"))
    title: Mapped[str] = mapped_column(sa.String(255))
    summary: Mapped[str] = mapped_column(sa.Text)  # onaylayıcı için insan-okunur Türkçe özet
    target_type: Mapped[str] = mapped_column(sa.String(32))  # campaign/ad_set/ad/creative/post/interaction
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)  # yürütülecek aksiyonun tam tanımı
    edited_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    rationale: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    estimated_daily_spend_delta: Mapped[Decimal | None] = mapped_column(MONEY)
    requested_by: Mapped[str] = mapped_column(sa.String(100))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(sa.String(255))
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    decision_channel: Mapped[str | None] = mapped_column(sa.String(16))  # telegram/slack/dashboard
    decision_note: Mapped[str | None] = mapped_column(sa.Text)
    executed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    execution_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    notification_refs: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    idempotency_key: Mapped[str] = mapped_column(sa.String(128), unique=True)
    dry_run: Mapped[bool] = mapped_column(sa.Boolean)

    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('pending','expired') OR (decided_at IS NOT NULL AND decided_by IS NOT NULL)",
            name="decision_recorded",
        ),
        sa.CheckConstraint(
            "status <> 'edited' OR edited_payload IS NOT NULL", name="edited_has_payload"
        ),
        sa.CheckConstraint(
            "decision_channel IS NULL OR decision_channel IN ('telegram','slack','dashboard','system')",
            name="decision_channel_valid",
        ),
        sa.CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_object"),
        sa.Index(
            "ix_approval_queue_pending", "created_at",
            postgresql_where=sa.text("status = 'pending'"),
        ),
        sa.Index("ix_approval_queue_target", "target_type", "target_id"),
    )


# ---------------------------------------------------------------------------
# Denetim günlüğü (append-only; UPDATE/DELETE DB trigger'ı ile engellenir)
# ---------------------------------------------------------------------------
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(always=True), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    actor_type: Mapped[ActorType] = mapped_column(str_enum(ActorType, "actor_type"))
    actor_id: Mapped[str] = mapped_column(sa.String(100))  # ör. "media_buyer_agent", "user:ayse"
    action: Mapped[str] = mapped_column(sa.String(64))     # ör. "ad_set.pause", "budget.increase"
    entity_type: Mapped[str | None] = mapped_column(sa.String(32))
    entity_id: Mapped[str | None] = mapped_column(sa.String(128))
    platform: Mapped[str | None] = mapped_column(sa.String(16))
    outcome: Mapped[AuditOutcome] = mapped_column(str_enum(AuditOutcome, "outcome"))
    dry_run: Mapped[bool] = mapped_column(sa.Boolean)
    # Karar gerekçesi: {"reason": "...", "inputs": {...metrikler...}, "thresholds": {...}, "rule": "..."}
    decision: Mapped[dict[str, Any]] = mapped_column(JSONB)
    request: Mapped[dict[str, Any] | None] = mapped_column(JSONB)   # gizli değerler maskelenmiş
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(sa.Text)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("optimization_rules.id", ondelete="SET NULL")
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("approval_queue.id", ondelete="SET NULL")
    )

    __table_args__ = (
        sa.CheckConstraint(
            "jsonb_typeof(decision) = 'object' AND decision ? 'reason'", name="decision_has_reason"
        ),
        sa.Index("ix_audit_logs_occurred", "occurred_at"),
        sa.Index("ix_audit_logs_entity", "entity_type", "entity_id"),
        sa.Index("ix_audit_logs_correlation", "correlation_id"),
    )


# ---------------------------------------------------------------------------
# Günlük metrikler (bugünün satırı saatlik upsert ile güncellenir)
# ---------------------------------------------------------------------------
class MetricsDaily(Base):
    __tablename__ = "metrics_daily"

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(always=True), primary_key=True)
    metric_date: Mapped[date] = mapped_column(sa.Date)  # Europe/Istanbul gününe göre
    platform: Mapped[str] = mapped_column(sa.String(16))  # meta/tiktok/google/instagram/...
    entity_level: Mapped[EntityLevel] = mapped_column(str_enum(EntityLevel, "entity_level"))
    external_id: Mapped[str] = mapped_column(sa.String(128))
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("campaigns.id", ondelete="SET NULL"))
    ad_set_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("ad_sets.id", ondelete="SET NULL"))
    ad_id: Mapped[uuid.UUID | None] = mapped_column(sa.ForeignKey("ads.id", ondelete="SET NULL"))
    content_calendar_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("content_calendar.id", ondelete="SET NULL")
    )
    currency: Mapped[str] = mapped_column(sa.String(3), server_default="TRY")

    # Ham metrikler
    spend: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    impressions: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    reach: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    clicks: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")  # link tıklamaları
    conversions: Mapped[Decimal] = mapped_column(sa.Numeric(14, 2), server_default="0")
    conversion_value: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    video_views: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    likes: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    comments: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    shares: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    saves: Mapped[int] = mapped_column(sa.BigInteger, server_default="0")
    # Platformun raporladığı frekans (kümülatif tekil erişime göre); impressions/reach'ten
    # hesaplanan değer günlük bazda yanıltıcı olabileceği için ayrı saklanır.
    frequency: Mapped[Decimal | None] = mapped_column(sa.Numeric(8, 3))

    # Türetilmiş metrikler (PostgreSQL GENERATED ALWAYS ... STORED)
    ctr_pct: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(9, 4),
        sa.Computed("round(clicks::numeric * 100 / NULLIF(impressions, 0), 4)", persisted=True),
    )
    cpm: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(14, 4),
        sa.Computed("round(spend * 1000 / NULLIF(impressions, 0), 4)", persisted=True),
    )
    cpc: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(14, 4), sa.Computed("round(spend / NULLIF(clicks, 0), 4)", persisted=True)
    )
    cpa: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(14, 4), sa.Computed("round(spend / NULLIF(conversions, 0), 4)", persisted=True)
    )
    roas: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(12, 4), sa.Computed("round(conversion_value / NULLIF(spend, 0), 4)", persisted=True)
    )
    engagement_rate_pct: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(9, 4),
        sa.Computed(
            "round((likes + comments + shares + saves)::numeric * 100 / NULLIF(reach, 0), 4)",
            persisted=True,
        ),
    )

    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=JSON_EMPTY_OBJ)
    last_synced_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )

    __table_args__ = (
        sa.UniqueConstraint("metric_date", "platform", "entity_level", "external_id"),
        sa.CheckConstraint(
            "spend >= 0 AND impressions >= 0 AND reach >= 0 AND clicks >= 0 "
            "AND conversions >= 0 AND conversion_value >= 0",
            name="nonneg_metrics",
        ),
        sa.Index("ix_metrics_daily_campaign_date", "campaign_id", "metric_date"),
        sa.Index("ix_metrics_daily_ad_set_date", "ad_set_id", "metric_date"),
        sa.Index("ix_metrics_daily_ad_date", "ad_id", "metric_date"),
        sa.Index("ix_metrics_daily_level_date", "entity_level", "metric_date"),
    )


__all__ = [
    "Ad",
    "AdSet",
    "ApprovalRequest",
    "AuditLog",
    "Campaign",
    "ContentCalendar",
    "Creative",
    "MetricsDaily",
    "OptimizationRule",
    "SocialInteraction",
    "StrategyReport",
]
