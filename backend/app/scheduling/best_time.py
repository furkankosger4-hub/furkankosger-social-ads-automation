"""En iyi paylaşım saati seçimi.

1. Öğrenilmiş saatler: son 90 günde yayınlanan organik gönderilerin (content_calendar.published_at, yerel saat)
   etkileşim oranları (metrics_daily, organic_post seviyesi) saat bazında ortalanır. En az
   ``MIN_POSTS`` gönderi ve ``MIN_HOURS`` farklı saat varsa en iyi 3 saat kullanılır.
2. Aksi halde varsayılan saatler (VARSAYIM: Türkiye'de yaygın kabul gören aralıklar; markanın kendi
   verisi biriktikçe 1. yöntem devreye girer).

Kısıtlar: aynı platformda iki gönderi arası en az ORGANIC_MIN_GAP_HOURS, günde en fazla
ORGANIC_MAX_POSTS_PER_DAY; en erken "şimdi + 30 dk" (onay için zaman payı).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import CalendarStatus, EntityLevel
from app.db.models import ContentCalendar, MetricsDaily

DEFAULT_SLOTS: dict[str, list[time]] = {
    "instagram": [time(12, 30), time(19, 30), time(21, 0)],
    "facebook": [time(13, 0), time(20, 0)],
    "tiktok": [time(19, 0), time(21, 30)],
    "linkedin": [time(8, 30), time(12, 0)],
    "x": [time(9, 0), time(18, 0)],
    "youtube": [time(18, 0)],
}
WEEKDAY_ONLY = {"linkedin"}
MIN_POSTS = 10
MIN_HOURS = 3
LEAD = timedelta(minutes=30)
ACTIVE = [CalendarStatus.PENDING_APPROVAL, CalendarStatus.APPROVED, CalendarStatus.SCHEDULED,
          CalendarStatus.PUBLISHING, CalendarStatus.PUBLISHED]


@dataclass
class Slot:
    at: datetime
    reason: str


class BestTimePlanner:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def learned_hours(self, platform: str, now: datetime) -> list[tuple[int, float, int]]:
        rows = self.session.execute(
            select(ContentCalendar.published_at, func.avg(MetricsDaily.engagement_rate_pct))
            .join(MetricsDaily, MetricsDaily.content_calendar_id == ContentCalendar.id)
            .where(ContentCalendar.platform == platform, ContentCalendar.status == CalendarStatus.PUBLISHED,
                   ContentCalendar.published_at >= now - timedelta(days=90),
                   MetricsDaily.entity_level == EntityLevel.ORGANIC_POST,
                   MetricsDaily.engagement_rate_pct.is_not(None))
            .group_by(ContentCalendar.id, ContentCalendar.published_at)).all()
        by_hour: dict[int, list[float]] = defaultdict(list)
        for published_at, rate in rows:
            by_hour[published_at.astimezone(self.settings.tz).hour].append(float(rate))
        if len(rows) < MIN_POSTS or len(by_hour) < MIN_HOURS:
            return []
        ranked = sorted(((h, sum(v) / len(v), len(v)) for h, v in by_hour.items() if len(v) >= 2),
                        key=lambda x: x[1], reverse=True)
        return ranked[:3]

    def _taken(self, platform: str, start: datetime, end: datetime, exclude_id: object = None) -> list[datetime]:
        q = select(ContentCalendar.scheduled_at).where(
            ContentCalendar.platform == platform, ContentCalendar.status.in_(ACTIVE),
            ContentCalendar.scheduled_at.between(start, end))
        if exclude_id is not None:
            q = q.where(ContentCalendar.id != exclude_id)
        return list(self.session.execute(q).scalars())

    def next_slot(self, platform: str, now: datetime | None = None, horizon_days: int = 14,
                  exclude_id: object = None) -> Slot:
        s = self.settings
        tz = s.tz
        now = now or datetime.now(UTC)
        learned = self.learned_hours(platform, now)
        if learned:
            slots = sorted(time(h, 0) for h, _, _ in learned)
            basis = "öğrenilmiş: " + ", ".join(f"{h:02d}:00 (ort. etkileşim %{r:.2f}, {n} gönderi)"
                                               for h, r, n in learned)
        else:
            slots = DEFAULT_SLOTS.get(platform, [time(12, 0), time(19, 0)])
            basis = "varsayılan saatler (yeterli geçmiş veri yok)"
        earliest = now + LEAD
        taken = self._taken(platform, now - timedelta(days=1), now + timedelta(days=horizon_days + 1), exclude_id)
        gap = timedelta(hours=s.organic_min_gap_hours)
        start_day: date = earliest.astimezone(tz).date()
        for offset in range(horizon_days + 1):
            day = start_day + timedelta(days=offset)
            if platform in WEEKDAY_ONLY and day.weekday() >= 5:
                continue
            same_day = [t for t in taken if t.astimezone(tz).date() == day]
            if len(same_day) >= s.organic_max_posts_per_day:
                continue
            for slot in slots:
                at = datetime.combine(day, slot, tzinfo=tz)
                if at < earliest or any(abs(at - t) < gap for t in taken):
                    continue
                return Slot(at, f"{platform} için {at:%d.%m %H:%M} — {basis}")
        raise ValueError(f"{platform} için {horizon_days} gün içinde uygun saat bulunamadı (günlük sınır/aralık).")
