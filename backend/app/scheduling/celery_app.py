"""Celery uygulaması ve beat (zamanlayıcı) takvimi.

Çalıştırma:
    celery -A app.scheduling.celery_app worker -l info
    celery -A app.scheduling.celery_app beat -l info      # TEK örnek çalışmalı

Saatler Europe/Istanbul (settings.timezone) ile yorumlanır. İşler idempotent ve kilitlidir (optimizer advisory
lock, yayın SKIP LOCKED), yine de beat'in yalnızca bir örneği çalıştırılmalıdır.
"""

from __future__ import annotations

from typing import Any

from celery import Celery
from celery.schedules import crontab

from app.core.config import Settings, get_settings

QUEUE_DEFAULT = "default"
QUEUE_REALTIME = "realtime"  # yorum/DM işleme ve yayın: raporlar/strateji gibi uzun işlerin arkasında beklemesin


def beat_schedule(settings: Settings) -> dict[str, dict[str, Any]]:
    weekday = (settings.weekly_report_weekday + 1) % 7  # Celery crontab: 0 = Pazar; ayarda 0 = Pazartesi
    hour = settings.daily_report_hour
    return {
        "sync-metrics-hourly": {"task": "jobs.sync_metrics", "schedule": crontab(minute=5)},
        "sync-organic-metrics": {"task": "jobs.sync_organic_metrics", "schedule": crontab(minute=40, hour="*/3")},
        "optimizer-hourly": {"task": "jobs.run_optimizer", "schedule": crontab(minute=15), "args": ("hourly",)},
        # Günlük kurallar dünün tam verisiyle, rapordan önce çalışır.
        "optimizer-daily": {"task": "jobs.run_optimizer", "schedule": crontab(minute=30, hour=(hour - 1) % 24),
                            "args": ("daily",)},
        "daily-report": {"task": "jobs.daily_report", "schedule": crontab(minute=0, hour=hour)},
        "weekly-report": {"task": "jobs.weekly_report",
                          "schedule": crontab(minute=0, hour=(hour + 1) % 24, day_of_week=weekday)},
        "kvkk-anonymize": {"task": "jobs.anonymize_interactions", "schedule": crontab(minute=20, hour=3)},
        "approvals-housekeeping": {"task": "jobs.approvals_housekeeping", "schedule": crontab(minute="*/15")},
        "notify-pending": {"task": "jobs.notify_pending", "schedule": crontab(minute="*")},
        "publish-due-posts": {"task": "jobs.publish_due_posts", "schedule": crontab(minute="*"),
                              "options": {"queue": QUEUE_REALTIME, "expires": 55}},
    }


def make_celery(settings: Settings | None = None) -> Celery:
    settings = settings or get_settings()
    app = Celery("social_ads", broker=settings.redis_url, backend=settings.redis_url,
                 include=["app.scheduling.tasks"])
    app.conf.update(
        timezone=settings.timezone, enable_utc=True,
        task_default_queue=QUEUE_DEFAULT,
        task_routes={"jobs.process_interaction": {"queue": QUEUE_REALTIME},
                     "jobs.publish_due_posts": {"queue": QUEUE_REALTIME}},
        task_acks_late=True, worker_prefetch_multiplier=1,       # işçi çökerse görev tekrar kuyruğa döner
        task_time_limit=900, task_soft_time_limit=840,
        result_expires=86400,
        broker_connection_retry_on_startup=True,
        beat_schedule=beat_schedule(settings),
    )
    return app


celery_app = make_celery()

__all__ = ["beat_schedule", "celery_app", "make_celery"]
