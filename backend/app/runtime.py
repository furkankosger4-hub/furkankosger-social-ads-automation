"""Çalışma zamanı birleştirici: bir DB oturumu için tüm servisleri tek yerde kurar.

Neden: onay kuyruğu, kararın hangi kanaldan (API/Telegram/Slack/zamanlanmış iş) geldiğinden bağımsız olarak
HER aksiyon tipi için işleyicisini bulabilmelidir. Bu dosya tüm işleyicilerin kaydını garanti eder;
API bağımlılıkları, Celery işleri, webhook'lar ve CLI aynı ``build_stack`` fonksiyonunu kullanır.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.agents.community.manager import CommunityManager
from app.agents.creative.compliance import ComplianceChecker
from app.agents.creative.generator import CreativeApprovalHandler, CreativeGenerator
from app.agents.media_buyer.optimizer import Optimizer
from app.core.brand import BrandConfig, load_brand_config
from app.core.config import REPO_ROOT, Settings
from app.db.enums import ActorType, ApprovalActionType
from app.db.models import ApprovalRequest, Creative
from app.integrations.ads.base import AdPlatformClient
from app.integrations.social.base import SocialClient
from app.llm.client import LLMClient, get_llm_client
from app.notifications.base import Notifier
from app.notifications.bot import ApprovalBot
from app.notifications.service import NotificationService, build_notifiers
from app.reporting.daily import ReportBuilder
from app.safety.approvals import ApprovalService
from app.safety.gateway import ActionGateway, Actor
from app.scheduling.calendar import ContentScheduler


def load_brand(settings: Settings) -> BrandConfig:
    p = Path(settings.brand_config_path)
    return load_brand_config(p if p.is_absolute() else REPO_ROOT / p)


@dataclass
class Stack:
    session: Session
    settings: Settings
    brand: BrandConfig
    llm: LLMClient
    checker: ComplianceChecker
    approvals: ApprovalService
    gateway: ActionGateway
    notifications: NotificationService
    generator: CreativeGenerator
    community: CommunityManager
    scheduler: ContentScheduler
    bot: ApprovalBot
    reports: ReportBuilder

    def optimizer(self) -> Optimizer:
        return Optimizer(self.session, self.settings, self.gateway, self.generator, now=self.gateway.now)


def build_stack(session: Session, settings: Settings, *, brand: BrandConfig | None = None,
                llm: LLMClient | None = None, notifiers: dict[str, Notifier] | None = None,
                ad_factory: Callable[[str], AdPlatformClient] | None = None,
                social_factory: Callable[[str], SocialClient] | None = None,
                now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> Stack:
    brand = brand or load_brand(settings)
    llm = llm or get_llm_client(settings, brand)
    checker = ComplianceChecker(brand, llm, tone_review=settings.compliance_llm_tone_review,
                                min_tone_score=settings.compliance_min_tone_score)
    approvals = ApprovalService(session, settings, now=now)
    gateway = ActionGateway(session, settings, approvals, ad_factory, now=now)

    def rotate(s: Session, creative: Creative, actor: str, req: ApprovalRequest) -> dict[str, Any]:
        res = gateway.rotate_in_variant(creative, Actor(ActorType.HUMAN, actor), approval_id=req.id)
        return {"outcome": res.outcome, "reason": res.reason, **res.details}

    notifications = NotificationService(session, settings, notifiers if notifiers is not None
                                        else build_notifiers(settings), now=now)
    generator = CreativeGenerator(session, settings, brand, llm, checker, approvals)
    # Üretici kendi (kancasız) işleyicisini kaydeder; rotasyon kancalı olanla değiştirilir (sıra önemli).
    approvals.register(ApprovalActionType.PUBLISH_CREATIVE, CreativeApprovalHandler(checker, after_approve=rotate))
    community = CommunityManager(session, settings, brand, llm, checker, approvals, notifications,
                                 social_factory, now=now)
    scheduler = ContentScheduler(session, settings, checker, approvals, notifications, social_factory, now=now)
    bot = ApprovalBot(session, settings, approvals, notifications)
    return Stack(session, settings, brand, llm, checker, approvals, gateway, notifications, generator, community,
                 scheduler, bot, ReportBuilder(session, settings, now=now))


__all__ = ["Stack", "build_stack", "load_brand"]
