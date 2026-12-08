"""Platform metriklerini metrics_daily tablosuna senkronlar (idempotent upsert).

Platformlar son günlerin verisini geriye dönük düzeltebildiği (atıf penceresi) için her çalışmada
``lookback_days`` gün yeniden çekilir ve satırlar güncellenir.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import ActorType, AuditOutcome, EntityLevel
from app.db.models import Ad, AdSet, Campaign, MetricsDaily
from app.integrations.ads.base import AdPlatformClient, InsightRow, Level
from app.safety.audit import record_audit, to_jsonable

LEVELS: tuple[Level, ...] = ("account", "campaign", "ad_set", "ad")
UPDATABLE = ("spend", "impressions", "reach", "clicks", "conversions", "conversion_value", "video_views",
             "frequency", "currency", "raw", "campaign_id", "ad_set_id", "ad_id", "last_synced_at")


@dataclass
class SyncResult:
    platform: str
    rows: dict[str, int] = field(default_factory=dict)
    unmapped: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class MetricsSync:
    def __init__(self, session: Session, settings: Settings,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.now = now

    def _id_maps(self, platform: str) -> dict[str, dict[str, tuple[uuid.UUID | None, ...]]]:
        maps: dict[str, dict[str, tuple[uuid.UUID | None, ...]]] = {"campaign": {}, "ad_set": {}, "ad": {}}
        for cid, ext in self.session.execute(
                select(Campaign.id, Campaign.external_id).where(Campaign.platform == platform,
                                                                Campaign.external_id.is_not(None))):
            maps["campaign"][ext] = (cid, None, None)
        for sid, ext, cid in self.session.execute(
                select(AdSet.id, AdSet.external_id, AdSet.campaign_id).where(AdSet.platform == platform,
                                                                             AdSet.external_id.is_not(None))):
            maps["ad_set"][ext] = (cid, sid, None)
        for aid, ext, sid, cid in self.session.execute(
                select(Ad.id, Ad.external_id, AdSet.id, AdSet.campaign_id).join(AdSet, Ad.ad_set_id == AdSet.id)
                .where(Ad.platform == platform, Ad.external_id.is_not(None))):
            maps["ad"][ext] = (cid, sid, aid)
        return maps

    def sync(self, client: AdPlatformClient, lookback_days: int = 7) -> SyncResult:
        today = self.now().astimezone(self.settings.tz).date()
        since = today - timedelta(days=lookback_days)
        result = SyncResult(client.platform)
        maps = self._id_maps(client.platform)
        for level in LEVELS:
            try:
                rows = client.get_insights(level, since, today)
            except PlatformError as exc:
                result.errors.append(f"{level}: {exc}")
                continue
            n = 0
            for row in rows:
                ids = maps.get(level, {}).get(row.external_id, (None, None, None)) if level != "account" \
                    else (None, None, None)
                if level != "account" and ids == (None, None, None):
                    result.unmapped[level] = result.unmapped.get(level, 0) + 1
                self._upsert(client.platform, row, ids)
                n += 1
            result.rows[level] = n
        record_audit(
            self.session, actor_type=ActorType.SYSTEM, actor_id="metrics_sync", action="metrics.sync",
            outcome=AuditOutcome.FAILURE if result.errors else AuditOutcome.SUCCESS, dry_run=self.settings.dry_run,
            reason=f"{client.platform} metrikleri {since}..{today} senkronlandı", platform=client.platform,
            inputs={"rows": result.rows, "unmapped": result.unmapped, "simulated_source": client.is_simulated},
            error="; ".join(result.errors) or None,
        )
        return result

    def _upsert(self, platform: str, row: InsightRow, ids: tuple[uuid.UUID | None, ...]) -> None:
        values = dict(
            metric_date=row.day, platform=platform, entity_level=EntityLevel(row.level),
            external_id=row.external_id, campaign_id=ids[0], ad_set_id=ids[1], ad_id=ids[2],
            currency=row.currency, spend=row.spend, impressions=row.impressions, reach=row.reach,
            clicks=row.clicks, conversions=row.conversions, conversion_value=row.conversion_value,
            video_views=row.video_views, frequency=row.frequency, raw=to_jsonable(row.raw),
            last_synced_at=self.now(),
        )
        stmt = insert(MetricsDaily).values(**values)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_metrics_daily_metric_date_platform_entity_level_external_id",
            set_={k: stmt.excluded[k] for k in UPDATABLE},
        )
        self.session.execute(stmt)


__all__ = ["MetricsSync", "SyncResult"]
