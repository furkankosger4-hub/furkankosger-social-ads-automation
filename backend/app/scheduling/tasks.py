"""Celery görevleri: ``jobs`` modülündeki gövdelerin ince sarmalayıcıları."""

from __future__ import annotations

from typing import Any

from app.scheduling import jobs
from app.scheduling.celery_app import celery_app


@celery_app.task(name="jobs.sync_metrics")
def sync_metrics() -> dict[str, Any]:
    return jobs.run_job("sync_metrics", jobs.sync_metrics)


@celery_app.task(name="jobs.run_optimizer")
def run_optimizer(frequency: str | None = None) -> dict[str, Any]:
    return jobs.run_job("run_optimizer", lambda st: jobs.run_optimizer(st, frequency))


@celery_app.task(name="jobs.approvals_housekeeping")
def approvals_housekeeping() -> dict[str, Any]:
    return jobs.run_job("approvals_housekeeping", jobs.approvals_housekeeping)


@celery_app.task(name="jobs.notify_pending")
def notify_pending() -> dict[str, Any]:
    return jobs.run_job("notify_pending", jobs.notify_pending)


@celery_app.task(name="jobs.publish_due_posts")
def publish_due_posts() -> dict[str, Any]:
    return jobs.run_job("publish_due_posts", jobs.publish_due_posts)


@celery_app.task(name="jobs.daily_report")
def daily_report() -> dict[str, Any]:
    return jobs.run_job("daily_report", jobs.daily_report)


@celery_app.task(name="jobs.weekly_report")
def weekly_report() -> dict[str, Any]:
    return jobs.run_job("weekly_report", jobs.weekly_report)


@celery_app.task(name="jobs.process_interaction", autoretry_for=(ConnectionError,), retry_backoff=True,
                 retry_backoff_max=300, max_retries=5)
def process_interaction(interaction_id: str) -> dict[str, Any]:
    return jobs.run_job("process_interaction", lambda st: jobs.process_interaction(st, interaction_id))


@celery_app.task(name="jobs.anonymize_interactions")
def anonymize_interactions() -> dict[str, Any]:
    return jobs.run_job("anonymize_interactions", jobs.anonymize_interactions)


@celery_app.task(name="jobs.sync_organic_metrics")
def sync_organic_metrics() -> dict[str, Any]:
    return jobs.run_job("sync_organic_metrics", jobs.sync_organic_metrics)
