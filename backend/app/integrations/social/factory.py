"""Sosyal istemci seçimi (reklam fabrikasıyla aynı DRY_RUN matrisi).

Desteklenen gerçek istemciler: facebook, instagram (Meta Graph API).
TikTok (Content Posting API — denetimsiz uygulamalar yalnızca SELF_ONLY paylaşabilir), LinkedIn ve X
için gerçek yayın istemcisi henüz yok: DRY_RUN'da simülatör kullanılır, canlıda UnsupportedOperation.
"""

from __future__ import annotations

from app.core.config import Settings
from app.integrations.social.base import SocialClient, UnsupportedOperation
from app.integrations.social.mock import DryRunSocialClient, SimulatedSocialClient

_simulators: dict[str, SimulatedSocialClient] = {}


def social_simulator(platform: str) -> SimulatedSocialClient:
    if platform not in _simulators:
        _simulators[platform] = SimulatedSocialClient(platform)
    return _simulators[platform]


def reset_social_simulators() -> None:
    _simulators.clear()


def has_social_credentials(settings: Settings, platform: str) -> bool:
    token = settings.meta_page_access_token.get_secret_value() or settings.meta_system_user_token.get_secret_value()
    if platform == "facebook":
        return bool(token and settings.meta_page_id)
    if platform == "instagram":
        return bool(token and settings.meta_instagram_business_id)
    return False


def get_social_client(settings: Settings, platform: str) -> SocialClient:
    if platform not in settings.enabled_social_platforms:
        raise UnsupportedOperation(f"{platform} etkin sosyal platformlar arasında değil.")
    if not has_social_credentials(settings, platform):
        if settings.dry_run:
            return social_simulator(platform)
        raise UnsupportedOperation(f"{platform} için gerçek yayın istemcisi/kimlik bilgisi yok.")
    from app.integrations.meta.social import MetaSocialClient

    real = MetaSocialClient(settings, platform)
    return DryRunSocialClient(real) if settings.dry_run else real
