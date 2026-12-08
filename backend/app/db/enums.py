"""Veritabanında kullanılan sabit değer kümeleri.

PostgreSQL native ENUM yerine VARCHAR + CHECK kısıtı kullanılır; böylece yeni
değer eklemek basit bir migration ile yapılabilir.
"""

from __future__ import annotations

import enum


class StrEnum(str, enum.Enum):
    def __str__(self) -> str:  # pragma: no cover - görüntüleme kolaylığı
        return self.value


class AdPlatform(StrEnum):
    META = "meta"
    TIKTOK = "tiktok"
    GOOGLE = "google"


class SocialPlatform(StrEnum):
    INSTAGRAM = "instagram"
    FACEBOOK = "facebook"
    TIKTOK = "tiktok"
    LINKEDIN = "linkedin"
    X = "x"
    YOUTUBE = "youtube"


class EntityStatus(StrEnum):
    """Kampanya / reklam seti / reklam yaşam döngüsü (sistem tarafı)."""

    DRAFT = "draft"                    # yalnızca DB'de, platforma gönderilmedi
    PENDING_APPROVAL = "pending_approval"
    PAUSED = "paused"                  # platformda oluşturuldu, PAUSED
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"
    ERROR = "error"


class CampaignObjective(StrEnum):
    SALES = "sales"
    LEADS = "leads"
    TRAFFIC = "traffic"
    ENGAGEMENT = "engagement"
    AWARENESS = "awareness"
    APP_PROMOTION = "app_promotion"


class CreativeType(StrEnum):
    AD_COPY = "ad_copy"
    REEL_SCRIPT = "reel_script"          # Reels / TikTok / Shorts dikey video senaryosu
    CAROUSEL = "carousel"
    STATIC_IMAGE = "static_image"
    VIDEO = "video"
    TEXT_POST = "text_post"


class CreativeAngle(StrEnum):
    PAIN_POINT = "pain_point"
    SOCIAL_PROOF = "social_proof"
    URGENCY_OFFER = "urgency_offer"
    EDUCATIONAL = "educational"
    OTHER = "other"


class ComplianceStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"


class CreativeStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    LIVE = "live"
    ARCHIVED = "archived"


class PostFormat(StrEnum):
    REEL = "reel"
    SHORT_VIDEO = "short_video"
    CAROUSEL = "carousel"
    IMAGE = "image"
    STORY = "story"
    TEXT = "text"


class CalendarStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RuleType(StrEnum):
    KILL_SWITCH = "kill_switch"
    SCALING = "scaling"
    AD_FATIGUE = "ad_fatigue"
    CUSTOM = "custom"


class EntityLevel(StrEnum):
    ACCOUNT = "account"
    CAMPAIGN = "campaign"
    AD_SET = "ad_set"
    AD = "ad"
    ORGANIC_POST = "organic_post"


class EvaluationFrequency(StrEnum):
    HOURLY = "hourly"
    DAILY = "daily"


class ApprovalActionType(StrEnum):
    LAUNCH_CAMPAIGN = "launch_campaign"            # PAUSED -> ACTIVE
    BUDGET_INCREASE = "budget_increase"            # >%20 artış veya manuel
    BUDGET_DECREASE = "budget_decrease"
    PAUSE_ENTITY = "pause_entity"
    PUBLISH_CREATIVE = "publish_creative"          # yeni kreatifi reklamda yayına alma
    PUBLISH_ORGANIC_POST = "publish_organic_post"
    SEND_SENSITIVE_REPLY = "send_sensitive_reply"  # hassas yorum/DM yanıtı
    CREATE_CAMPAIGN = "create_campaign"
    OTHER = "other"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    EDITED = "edited"          # düzenlenerek onaylandı (edited_payload kullanılır)
    REJECTED = "rejected"
    EXPIRED = "expired"
    EXECUTED = "executed"
    EXECUTION_FAILED = "execution_failed"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ActorType(StrEnum):
    AGENT = "agent"
    HUMAN = "human"
    SYSTEM = "system"


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    SKIPPED = "skipped"
    BLOCKED = "blocked"          # hard-cap / politika tarafından engellendi
    QUEUED_FOR_APPROVAL = "queued_for_approval"
    SIMULATED = "simulated"      # DRY_RUN


class InteractionChannel(StrEnum):
    COMMENT = "comment"
    DM = "dm"
    MENTION = "mention"


class InteractionIntent(StrEnum):
    PURCHASE_INTENT = "purchase_intent"
    SUPPORT_REQUEST = "support_request"
    COMPLAINT = "complaint"
    QUESTION = "question"
    PRAISE = "praise"
    SPAM = "spam"
    OTHER = "other"
    UNCLASSIFIED = "unclassified"


class InteractionStatus(StrEnum):
    NEW = "new"
    AUTO_REPLIED = "auto_replied"
    PENDING_APPROVAL = "pending_approval"
    ESCALATED = "escalated"
    HIDDEN = "hidden"
    RESOLVED = "resolved"
    IGNORED = "ignored"


class ReportType(StrEnum):
    WEEKLY_STRATEGY = "weekly_strategy"
    COMPETITOR_SCAN = "competitor_scan"
    DAILY_SUMMARY = "daily_summary"
    WEEKLY_PERFORMANCE = "weekly_performance"


def values(enum_cls: type[enum.Enum]) -> list[str]:
    return [m.value for m in enum_cls]
