"""Uygulama ayarları.

Tüm gizli anahtarlar ve hesap kimlikleri YALNIZCA ortam değişkenlerinden
(.env veya Secret Manager tarafından enjekte edilen env) okunur. Kodda hiçbir
gizli değer varsayılan olarak bulunmaz.

Güvenlik ilkeleri:
- DRY_RUN varsayılan olarak True'dur. Canlıya geçmek için hem DRY_RUN=false hem
  de LIVE_MODE_CONFIRMATION="I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT" gerekir.
- Harcama tavanları (günlük / aylık) zorunludur ve birbirleriyle tutarlı olmalıdır.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env önce depo kökünde, sonra çalışma dizininde aranır (sonraki öncekini ezer).
REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_FILES = (REPO_ROOT / ".env", Path(".env"))

LIVE_MODE_CONFIRMATION_PHRASE = "I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT"

AdPlatform = Literal["meta", "tiktok", "google"]
SocialPlatform = Literal["instagram", "facebook", "tiktok", "linkedin", "x", "youtube"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Genel ---------------------------------------------------------------
    app_env: Literal["development", "staging", "production", "test"] = "development"
    app_name: str = "social-ads-automation"
    brand_name: str = Field(default="MARKA_ADI", min_length=1)
    brand_config_path: str = "config/brand.yaml"
    locale: str = "tr-TR"
    timezone: str = "Europe/Istanbul"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # --- Güvenlik modu --------------------------------------------------------
    dry_run: bool = True
    live_mode_confirmation: str = ""

    # --- Altyapı --------------------------------------------------------------
    database_url: str = "postgresql+psycopg://socialads:socialads@localhost:5432/socialads"
    redis_url: str = "redis://localhost:6379/0"
    secret_key: SecretStr = SecretStr("")
    # REST API (onay uç noktaları) için Bearer token. Boşsa API yazma işlemleri kapalıdır.
    api_admin_token: SecretStr = SecretStr("")
    dashboard_admin_email: str = ""
    dashboard_admin_password_hash: SecretStr = SecretStr("")

    # --- Bütçe ve harcama tavanları ------------------------------------------
    currency: str = Field(default="TRY", min_length=3, max_length=3)
    monthly_budget_cap: Decimal = Field(default=Decimal("50000"), gt=0)
    daily_spend_hard_cap: Decimal = Field(default=Decimal("2500"), gt=0)
    # Otomatik ölçeklendirmede tek seferde izin verilen azami artış (%)
    max_auto_budget_increase_pct: Decimal = Field(default=Decimal("20"), gt=0, le=20)

    # Gün içi koruma: bugünkü harcama günlük tavanın bu yüzdesine ulaşırsa tüm reklamlar duraklatılır
    intraday_pause_threshold_pct: Decimal = Field(default=Decimal("95"), gt=0, le=100)
    # Ay içi koruma: aylık harcama tavanın bu yüzdesine ulaşırsa tüm reklamlar duraklatılır
    monthly_pause_threshold_pct: Decimal = Field(default=Decimal("98"), gt=0, le=100)

    # --- KPI hedefleri --------------------------------------------------------
    target_roas: Decimal = Field(default=Decimal("3.5"), gt=0)
    target_cpa: Decimal = Field(default=Decimal("180"), gt=0)
    target_ctr_pct: Decimal = Field(default=Decimal("1.8"), gt=0)

    # --- Optimizasyon eşikleri (Modül 4) -------------------------------------
    kill_switch_cpa_multiplier: Decimal = Field(default=Decimal("2"), gt=0)
    kill_switch_roas_consecutive_days: int = Field(default=3, ge=1)
    scaling_max_frequency: Decimal = Field(default=Decimal("2.8"), gt=0)
    fatigue_ctr_drop_pct: Decimal = Field(default=Decimal("25"), gt=0, lt=100)
    fatigue_min_frequency: Decimal = Field(default=Decimal("3.2"), gt=0)
    fatigue_lookback_days: int = Field(default=7, ge=2)

    # --- Platform seçimi -----------------------------------------------------
    enabled_social_platforms: list[SocialPlatform] = ["instagram", "facebook", "tiktok"]
    enabled_ad_platforms: list[AdPlatform] = ["meta", "tiktok"]

    # --- LLM ---------------------------------------------------------------
    anthropic_api_key: SecretStr = SecretStr("")
    # auto: anahtar varsa gerçek Claude, yoksa deterministik mock | mock | live
    llm_mode: Literal["auto", "mock", "live"] = "auto"
    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    llm_max_tokens: int = Field(default=16000, ge=1024, le=64000)
    # Tek tek varyasyonların marka tonuna uygunluğunu LLM ile puanlama (ek maliyet)
    compliance_llm_tone_review: bool = True
    compliance_min_tone_score: int = Field(default=6, ge=0, le=10)

    # --- Meta (Facebook / Instagram) -----------------------------------------
    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_system_user_token: SecretStr = SecretStr("")
    meta_ad_account_id: str = ""  # act_XXXXXXXX
    meta_page_id: str = ""
    meta_instagram_business_id: str = ""
    meta_pixel_id: str = ""
    meta_capi_access_token: SecretStr = SecretStr("")
    meta_graph_api_version: str = "v24.0"
    meta_webhook_verify_token: SecretStr = SecretStr("")
    # Sayfa erişim token'ı (gönderi/yorum/DM). Boşsa sistem kullanıcısı token'ı kullanılır.
    meta_page_access_token: SecretStr = SecretStr("")

    # --- TikTok -------------------------------------------------------------
    tiktok_app_id: str = ""
    tiktok_app_secret: SecretStr = SecretStr("")
    tiktok_ads_access_token: SecretStr = SecretStr("")
    tiktok_advertiser_id: str = ""
    tiktok_content_client_key: str = ""
    tiktok_content_client_secret: SecretStr = SecretStr("")
    tiktok_content_access_token: SecretStr = SecretStr("")
    tiktok_pixel_code: str = ""
    # Reklamın hangi kimlikle (TikTok hesabı / özel kimlik) yayınlanacağı
    tiktok_identity_id: str = ""
    tiktok_identity_type: str = "CUSTOMIZED_USER"

    # --- Google Ads (opsiyonel) ----------------------------------------------
    google_ads_developer_token: SecretStr = SecretStr("")
    google_ads_client_id: str = ""
    google_ads_client_secret: SecretStr = SecretStr("")
    google_ads_refresh_token: SecretStr = SecretStr("")
    google_ads_customer_id: str = ""
    google_ads_login_customer_id: str = ""

    # --- LinkedIn / X (opsiyonel) --------------------------------------------
    linkedin_client_id: str = ""
    linkedin_client_secret: SecretStr = SecretStr("")
    linkedin_access_token: SecretStr = SecretStr("")
    linkedin_organization_urn: str = ""
    x_api_key: str = ""
    x_api_secret: SecretStr = SecretStr("")
    x_access_token: SecretStr = SecretStr("")
    x_access_token_secret: SecretStr = SecretStr("")

    # --- Görsel / video / ses üretimi ----------------------------------------
    fal_api_key: SecretStr = SecretStr("")
    heygen_api_key: SecretStr = SecretStr("")
    elevenlabs_api_key: SecretStr = SecretStr("")
    elevenlabs_voice_id: str = ""

    # --- Nesne depolama (S3 / Cloudflare R2) ---------------------------------
    storage_endpoint_url: str = ""
    storage_bucket: str = "social-ads-assets"
    storage_access_key_id: SecretStr = SecretStr("")
    storage_secret_access_key: SecretStr = SecretStr("")
    storage_region: str = "auto"
    storage_public_base_url: str = ""
    # DRY_RUN'da veya S3 ayarlı değilken dosyaların yazılacağı yerel dizin
    local_storage_dir: str = "var/storage"

    # --- Bildirim & onay kanalları -------------------------------------------
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_approver_chat_ids: list[int] = []
    # Onay düğmelerine basabilecek Telegram kullanıcı kimlikleri (boşsa Telegram'dan karar verilemez)
    telegram_approver_user_ids: list[int] = []
    telegram_webhook_secret: SecretStr = SecretStr("")
    slack_bot_token: SecretStr = SecretStr("")
    slack_signing_secret: SecretStr = SecretStr("")
    slack_approval_channel_id: str = ""
    # Onay düğmelerine basabilecek Slack kullanıcı kimlikleri (U...; boşsa Slack'ten karar verilemez)
    slack_approver_user_ids: list[str] = []
    # WhatsApp Cloud API — yalnızca insan ekibe eskalasyon bildirimi (onaylı şablon mesajı)
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: SecretStr = SecretStr("")
    whatsapp_escalation_recipients: list[str] = []
    whatsapp_escalation_template: str = "escalation_alert"
    whatsapp_template_language: str = "tr"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    report_email_from: str = ""
    report_email_to: list[str] = []

    # --- Strateji / rakip istihbaratı (M1) ------------------------------------
    competitors_config_path: str = "config/competitors.yaml"
    ad_library_countries: list[str] = ["TR"]

    # --- Zamanlama ----------------------------------------------------------
    daily_report_hour: int = Field(default=9, ge=0, le=23)
    weekly_report_weekday: int = Field(default=0, ge=0, le=6)  # 0 = Pazartesi
    dashboard_base_url: str = ""  # bildirim/rapor mesajlarına panel bağlantısı (ör. https://panel.ornek.com)

    # --- Topluluk yönetimi (M3) ---
    community_auto_reply_min_confidence: Decimal = Field(default=Decimal("0.75"), ge=0, le=1)
    community_max_auto_replies_per_author_per_day: int = Field(default=3, ge=0)
    community_dm_window_hours: int = Field(default=24, ge=1)
    community_retention_days: int = Field(default=180, ge=30)  # KVKK: sonrasında yorum/DM anonimleştirilir

    # --- Organik yayın zamanlayıcı ---
    organic_min_gap_hours: int = Field(default=3, ge=0)
    organic_max_posts_per_day: int = Field(default=2, ge=1)
    organic_publish_max_attempts: int = Field(default=3, ge=1)
    organic_missed_window_minutes: int = Field(default=120, ge=5)
    approval_default_ttl_hours: int = Field(default=24, ge=1)

    # --- Dayanıklılık ---------------------------------------------------------
    http_max_retries: int = Field(default=5, ge=0, le=10)
    http_backoff_base_seconds: float = Field(default=1.0, gt=0)
    http_backoff_max_seconds: float = Field(default=60.0, gt=0)
    http_timeout_seconds: float = Field(default=30.0, gt=0)

    # ------------------------------------------------------------------------
    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Geçersiz zaman dilimi: {v}") from exc
        return v

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode="after")
    def _safety_checks(self) -> "Settings":
        if self.daily_spend_hard_cap > self.monthly_budget_cap:
            raise ValueError(
                "DAILY_SPEND_HARD_CAP, MONTHLY_BUDGET_CAP değerinden büyük olamaz."
            )
        if not self.dry_run:
            if self.live_mode_confirmation != LIVE_MODE_CONFIRMATION_PHRASE:
                raise ValueError(
                    "DRY_RUN=false için LIVE_MODE_CONFIRMATION="
                    f"{LIVE_MODE_CONFIRMATION_PHRASE} ayarlanmalıdır."
                )
            if len(self.secret_key.get_secret_value()) < 32:
                raise ValueError("Canlı modda SECRET_KEY en az 32 karakter olmalıdır.")
            if self.llm_mode == "mock":
                raise ValueError("Canlı modda LLM_MODE=mock kullanılamaz.")
        return self

    # ------------------------------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def is_live(self) -> bool:
        return not self.dry_run

    def missing_credentials(self) -> dict[str, list[str]]:
        """Etkin platformlar için eksik kimlik bilgilerini döndürür.

        Canlı moda geçmeden önce başlangıçta raporlanır; DRY_RUN modunda
        eksik anahtarlar hata değildir (mock istemciler kullanılır).
        """
        required: dict[str, list[str]] = {
            "llm": ["anthropic_api_key"] if self.llm_mode != "mock" else [],
        }
        if "meta" in self.enabled_ad_platforms or {"instagram", "facebook"} & set(
            self.enabled_social_platforms
        ):
            required["meta"] = [
                "meta_app_id",
                "meta_app_secret",
                "meta_system_user_token",
                "meta_ad_account_id",
                "meta_page_id",
                "meta_pixel_id",
            ]
            if "instagram" in self.enabled_social_platforms:
                required["meta"].append("meta_instagram_business_id")
        if "tiktok" in self.enabled_ad_platforms:
            required["tiktok_ads"] = [
                "tiktok_app_id",
                "tiktok_app_secret",
                "tiktok_ads_access_token",
                "tiktok_advertiser_id",
            ]
        if "tiktok" in self.enabled_social_platforms:
            required["tiktok_content"] = [
                "tiktok_content_client_key",
                "tiktok_content_client_secret",
                "tiktok_content_access_token",
            ]
        if "google" in self.enabled_ad_platforms:
            required["google_ads"] = [
                "google_ads_developer_token",
                "google_ads_client_id",
                "google_ads_client_secret",
                "google_ads_refresh_token",
                "google_ads_customer_id",
            ]
        if "linkedin" in self.enabled_social_platforms:
            required["linkedin"] = [
                "linkedin_client_id",
                "linkedin_client_secret",
                "linkedin_access_token",
                "linkedin_organization_urn",
            ]
        if "x" in self.enabled_social_platforms:
            required["x"] = ["x_api_key", "x_api_secret", "x_access_token", "x_access_token_secret"]
        required["notifications"] = (
            ["telegram_bot_token"] if not self.slack_bot_token.get_secret_value() else []
        )
        if "meta" in required:
            # Yorum/DM webhook'ları (M3) ve Sayfa adına yayın/yanıt için.
            required["meta"] += ["meta_webhook_verify_token"]  # Sayfa token yoksa sistem kullanıcısı token kullanılır
        # Onay botu: buton basan kişinin yetkisi ve webhook kaynağı doğrulanmadan karar kabul edilmez.
        if self.telegram_bot_token.get_secret_value():
            required["telegram_approvals"] = ["telegram_approver_chat_ids", "telegram_approver_user_ids",
                                              "telegram_webhook_secret"]
        if self.slack_bot_token.get_secret_value():
            required["slack_approvals"] = ["slack_approval_channel_id", "slack_approver_user_ids",
                                           "slack_signing_secret"]

        missing: dict[str, list[str]] = {}
        for group, names in required.items():
            empty = [n for n in names if not _has_value(getattr(self, n))]
            if empty:
                missing[group] = empty
        return missing


def _has_value(value: object) -> bool:
    if isinstance(value, SecretStr):
        return bool(value.get_secret_value())
    return bool(value)


@lru_cache
def get_settings() -> Settings:
    return Settings()
