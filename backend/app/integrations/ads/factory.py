"""Ayarlara göre reklam platformu istemcisi seçimi.

| Kimlik bilgisi | DRY_RUN | İstemci |
|---|---|---|
| yok | true  | SimulatedAdPlatform (süreç içi tek örnek) |
| var | true  | DryRunAdPlatform(gerçek istemci) — gölge mod |
| var | false | gerçek istemci |
| yok | false | hata |
"""

from __future__ import annotations

from app.core.config import Settings
from app.integrations.ads.base import AdPlatformClient
from app.integrations.ads.mock import DryRunAdPlatform, SimulatedAdPlatform

_simulators: dict[str, SimulatedAdPlatform] = {}


def has_credentials(settings: Settings, platform: str) -> bool:
    if platform == "meta":
        return bool(settings.meta_ad_account_id and settings.meta_system_user_token.get_secret_value())
    if platform == "tiktok":
        return bool(settings.tiktok_advertiser_id and settings.tiktok_ads_access_token.get_secret_value())
    return False


def simulator(platform: str, currency: str = "TRY") -> SimulatedAdPlatform:
    if platform not in _simulators:
        _simulators[platform] = SimulatedAdPlatform(platform, currency, f"sim_{platform}_account")
    return _simulators[platform]


def reset_simulators() -> None:
    _simulators.clear()


def get_ad_platform(settings: Settings, platform: str) -> AdPlatformClient:
    if platform not in settings.enabled_ad_platforms:
        raise ValueError(f"{platform} etkin reklam platformları arasında değil.")
    if not has_credentials(settings, platform):
        if settings.dry_run:
            return simulator(platform, settings.currency)
        raise RuntimeError(f"{platform} için kimlik bilgileri eksik; canlı modda simülatör kullanılamaz.")
    real: AdPlatformClient
    if platform == "meta":
        from app.integrations.meta.marketing import MetaAdsClient

        real = MetaAdsClient(settings)
    elif platform == "tiktok":
        from app.integrations.tiktok.marketing import TikTokAdsClient

        real = TikTokAdsClient(settings)
    else:
        raise ValueError(f"Desteklenmeyen platform: {platform}")
    return DryRunAdPlatform(real) if settings.dry_run else real
