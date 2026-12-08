"""Zamanlanmış işlerin gövdeleri (Celery'den bağımsız, düz fonksiyonlar → test edilebilir).

Her iş kendi DB işlemini açar (``run_job``), tüm servisleri ``build_stack`` ile kurar ve sonunda commit eder.
Bir iş hata verirse işlem geri alınır, hata audit'e (ayrı işlemde) ve uyarı kanalına yazılır.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.media_buyer.metrics_sync import MetricsSync
from app.core.config import Settings, get_settings
from app.core.http import PlatformError
from app.db.enums import ActorType, AuditOutcome, EvaluationFrequency
from app.db.models import SocialInteraction
from app.db.session import get_sessionmaker
from app.runtime import Stack, build_stack
from app.safety.audit import record_audit

log = logging.getLogger(__name__)
StackFactory = Callable[[Session, Settings], Stack]


def _default_stack(session: Session, settings: Settings) -> Stack:
    return build_stack(session, settings)


def run_job(name: str, body: Callable[[Stack], dict[str, Any]], *, settings: Settings | None = None,
            stack_factory: StackFactory = _default_stack,
            sessionmaker: Callable[[], Session] | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    make = sessionmaker or get_sessionmaker(settings.database_url)
    session = make()
    try:
        result = body(stack_factory(session, settings))
        session.commit()
        return result
    except Exception as exc:
        session.rollback()
        log.exception("İş başarısız: %s", name)
        try:
            record_audit(session, actor_type=ActorType.SYSTEM, actor_id="scheduler", action=f"job.{name}",
                         outcome=AuditOutcome.FAILURE, dry_run=settings.dry_run, reason="Zamanlanmış iş hata verdi",
                         error=f"{type(exc).__name__}: {exc}")
            stack_factory(session, settings).notifications.alert(
                f"Zamanlanmış iş hata verdi: {name}", f"{type(exc).__name__}: {exc}", severity="critical")
            session.commit()
        except Exception:  # uyarı da gönderilemezse orijinal hatayı yükseltmek önceliklidir
            session.rollback()
            log.exception("İş hatası kaydedilemedi: %s", name)
        raise
    finally:
        session.close()


# --- iş gövdeleri -------------------------------------------------------------------------
def sync_metrics(stack: Stack, lookback_days: int = 3) -> dict[str, Any]:
    out: dict[str, Any] = {}
    sync = MetricsSync(stack.session, stack.settings, now=stack.gateway.now)
    for platform in stack.settings.enabled_ad_platforms:
        try:
            res = sync.sync(stack.gateway.client(platform), lookback_days)
            out[platform] = {"rows": res.rows, "unmapped": res.unmapped, "errors": res.errors}
        except PlatformError as exc:
            out[platform] = {"error": str(exc)}
            stack.notifications.alert(f"Metrik senkronizasyonu başarısız: {platform}", str(exc))
    return out


def sync_organic_metrics(stack: Stack, lookback_days: int = 7) -> dict[str, Any]:
    from app.scheduling.organic_metrics import OrganicMetricsSync

    r = OrganicMetricsSync(stack.session, stack.settings, stack.scheduler.social_factory,
                           now=stack.gateway.now).sync(lookback_days)
    return {"updated": r.updated, "skipped": r.skipped, "errors": r.errors}


def run_optimizer(stack: Stack, frequency: str | None = None) -> dict[str, Any]:
    freqs = {EvaluationFrequency(frequency)} if frequency else None
    s = stack.optimizer().run(freqs)
    return {"run_id": str(s.run_id), "evaluated": s.evaluated, "triggers": len(s.triggers),
            "emergency": s.emergency, "skipped": s.skipped_reason}


def approvals_housekeeping(stack: Stack) -> dict[str, Any]:
    expired = stack.approvals.expire_stale()
    closed = stack.notifications.close_decided()
    return {"expired": expired, "messages_closed": closed}


def notify_pending(stack: Stack) -> dict[str, Any]:
    return {"announced": stack.notifications.announce_pending()}


def publish_due_posts(stack: Stack) -> dict[str, Any]:
    s = stack.scheduler.publish_due(commit=stack.session.commit)
    return {"published": s.published, "retried": s.retried, "failed": s.failed, "stuck": s.stuck}


def daily_report(stack: Stack) -> dict[str, Any]:
    from app.reporting.daily import deliver

    r = stack.reports.daily()
    return {"title": r.title, "delivered": list(deliver(stack.session, stack.settings, stack.notifications, r))}


def weekly_report(stack: Stack) -> dict[str, Any]:
    """Önce haftalık strateji raporunu üretir (M1), ardından haftalık performans raporunu gönderir."""
    from app.agents.strategy.weekly import WeeklyStrategyAgent
    from app.integrations.ads.factory import has_credentials
    from app.integrations.meta.ad_library import MetaAdLibraryClient
    from app.llm.client import LLMError
    from app.reporting.daily import deliver

    library = MetaAdLibraryClient(stack.settings) if has_credentials(stack.settings, "meta") else None
    strategy: dict[str, Any]
    try:
        with stack.session.begin_nested():
            res = WeeklyStrategyAgent(stack.session, stack.settings, stack.brand, stack.llm, library,
                                      now=stack.gateway.now).run()
        strategy = {"report_id": str(res.report.id), "data_gaps": res.data_gaps}
    except (LLMError, PlatformError) as exc:
        strategy = {"error": str(exc)}
        stack.notifications.alert("Haftalık strateji üretilemedi", str(exc))
    r = stack.reports.weekly()
    return {"strategy": strategy, "title": r.title,
            "delivered": list(deliver(stack.session, stack.settings, stack.notifications, r))}


def anonymize_interactions(stack: Stack) -> dict[str, Any]:
    return {"anonymized": stack.community.anonymize_old()}


def process_interaction(stack: Stack, interaction_id: str) -> dict[str, Any]:
    it = stack.session.execute(select(SocialInteraction).where(
        SocialInteraction.id == uuid.UUID(interaction_id)).with_for_update(skip_locked=True)).scalar_one_or_none()
    if it is None:
        return {"skipped": "bulunamadı veya başka işçide"}
    r = stack.community.process(it)
    return {"action": r.action, "status": it.status.value}


JOBS: dict[str, Callable[..., dict[str, Any]]] = {
    "sync_metrics": sync_metrics, "sync_organic_metrics": sync_organic_metrics, "run_optimizer": run_optimizer,
    "approvals_housekeeping": approvals_housekeeping, "notify_pending": notify_pending,
    "publish_due_posts": publish_due_posts, "daily_report": daily_report, "weekly_report": weekly_report,
    "process_interaction": process_interaction, "anonymize_interactions": anonymize_interactions,
}

__all__ = ["JOBS", "run_job", *JOBS]
