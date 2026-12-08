"""Reklam platformu istemci sözleşmesi (Meta, TikTok, mock)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

Level = Literal["account", "campaign", "ad_set", "ad"]
DeliveryStatus = Literal["ACTIVE", "PAUSED"]


@dataclass
class CampaignSpec:
    name: str
    objective: str                      # app.db.enums.CampaignObjective değeri
    daily_budget: Decimal | None = None  # kampanya seviyesinde bütçe (CBO); yoksa ad set bütçesi
    special_ad_categories: list[str] = field(default_factory=list)


@dataclass
class AdSetSpec:
    campaign_external_id: str
    name: str
    daily_budget: Decimal | None
    targeting: dict[str, Any]
    optimization_goal: str = "conversions"
    start_at: datetime | None = None
    end_at: datetime | None = None


@dataclass
class AdSpec:
    ad_set_external_id: str
    name: str
    headline: str
    primary_text: str
    description: str | None
    cta: str
    destination_url: str          # UTM eklenmiş son URL
    url_tags: str | None = None   # platform makrolu izleme parametreleri
    media_url: str | None = None  # görsel/video (public URL)
    media_type: Literal["image", "video"] | None = None


@dataclass
class CreatedAd:
    ad_id: str
    creative_id: str | None


@dataclass
class InsightRow:
    level: Level
    external_id: str
    day: date
    spend: Decimal = Decimal("0")
    impressions: int = 0
    reach: int = 0
    clicks: int = 0
    conversions: Decimal = Decimal("0")
    conversion_value: Decimal = Decimal("0")
    frequency: Decimal | None = None
    video_views: int = 0
    currency: str = "TRY"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class AccountInfo:
    external_id: str
    currency: str
    timezone: str
    spend_cap: Decimal | None
    amount_spent: Decimal | None
    status: str


class AdPlatformClient(Protocol):
    platform: str
    is_simulated: bool

    def get_account_info(self) -> AccountInfo: ...
    def create_campaign(self, spec: CampaignSpec) -> str: ...
    def create_ad_set(self, spec: AdSetSpec) -> str: ...
    def create_ad(self, spec: AdSpec) -> CreatedAd: ...
    def set_status(self, level: Level, external_id: str, status: DeliveryStatus) -> None: ...
    def set_daily_budget(self, level: Level, external_id: str, amount: Decimal) -> None: ...
    def get_insights(self, level: Level, since: date, until: date) -> list[InsightRow]: ...
