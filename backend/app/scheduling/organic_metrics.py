"""Organik gönderi istatistiklerini (yayından bu yana toplam) metrics_daily'ye yazar.

Satır anahtarı: (yayın günü, platform, organic_post, gönderi id). Her senkron aynı satırı en güncel ömür boyu
değerlerle günceller; böylece en iyi saat öğrenimi (best_time.py) gönderi başına tek etkileşim oranı görür.
Yayından sonraki ``lookback_days`` gün boyunca güncellenir (sonrası etkileşim pratikte durağandır).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import CalendarStatus, EntityLevel
from app.db.models import ContentCalendar, MetricsDaily
from app.integrations.social.base import SocialClient, UnsupportedOperation

CONSTRAINT = "uq_metrics_daily_metric_date_platform_entity_level_external_id"


@dataclass
class OrganicSyncResult:
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


class OrganicMetricsSync:
    def __init__(self, session: Session, settings: Settings, social_factory: Callable[[str], SocialClient],
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.social_factory = social_factory
        self.now = now

    def sync(self, lookback_days: int = 7) -> OrganicSyncResult:
        res = OrganicSyncResult()
        posts = self.session.execute(select(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.PUBLISHED,
            ContentCalendar.published_at >= self.now() - timedelta(days=lookback_days))).scalars().all()
        clients: dict[str, SocialClient] = {}
        for p in posts:
            platform = p.platform.value
            try:
                client = clients.get(platform) or clients.setdefault(platform, self.social_factory(platform))
                ins = client.get_post_insights(p.external_post_id or "")
            except (PlatformError, UnsupportedOperation) as exc:
                res.errors.append(f"{platform}/{p.external_post_id}: {exc}")
                continue
            if ins is None:
                res.skipped += 1
                continue
            values = {"impressions": ins.impressions, "reach": ins.reach, "likes": ins.likes,
                      "comments": ins.comments, "shares": ins.shares, "saves": ins.saves,
                      "video_views": ins.video_views, "last_synced_at": self.now()}
            stmt = insert(MetricsDaily).values(
                metric_date=(p.published_at or self.now()).astimezone(self.settings.tz).date(), platform=platform,
                entity_level=EntityLevel.ORGANIC_POST, external_id=p.external_post_id, content_calendar_id=p.id,
                currency=self.settings.currency, **values)
            self.session.execute(stmt.on_conflict_do_update(constraint=CONSTRAINT, set_=values))
            res.updated += 1
        self.session.flush()
        return res


__all__ = ["OrganicMetricsSync", "OrganicSyncResult"]
