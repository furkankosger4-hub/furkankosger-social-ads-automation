from __future__ import annotations

import re
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.brand import load_brand_config
from app.core.config import LIVE_MODE_CONFIRMATION_PHRASE, Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_defaults_are_safe() -> None:
    s = Settings(_env_file=None)
    assert s.dry_run is True
    assert s.is_live is False
    assert s.max_auto_budget_increase_pct == Decimal("20")
    assert s.timezone == "Europe/Istanbul"
    assert s.tz.key == "Europe/Istanbul"


def test_live_mode_requires_explicit_confirmation() -> None:
    with pytest.raises(ValidationError, match="LIVE_MODE_CONFIRMATION"):
        Settings(_env_file=None, dry_run=False, secret_key="x" * 40)


def test_live_mode_requires_strong_secret_key() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(
            _env_file=None,
            dry_run=False,
            live_mode_confirmation=LIVE_MODE_CONFIRMATION_PHRASE,
            secret_key="short",
        )


def test_live_mode_allowed_with_confirmation() -> None:
    s = Settings(
        _env_file=None,
        dry_run=False,
        live_mode_confirmation=LIVE_MODE_CONFIRMATION_PHRASE,
        secret_key="x" * 40,
    )
    assert s.is_live


def test_daily_cap_cannot_exceed_monthly_cap() -> None:
    with pytest.raises(ValidationError, match="DAILY_SPEND_HARD_CAP"):
        Settings(_env_file=None, daily_spend_hard_cap=60000, monthly_budget_cap=50000)


@pytest.mark.parametrize("value", [0, -1, 21, 50])
def test_auto_budget_increase_bounded_to_20pct(value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, max_auto_budget_increase_pct=value)


def test_invalid_timezone_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, timezone="Mars/Olympus")


def test_secrets_are_masked_in_repr() -> None:
    s = Settings(_env_file=None, meta_system_user_token="super-secret-token")
    assert "super-secret-token" not in repr(s)
    assert "super-secret-token" not in str(s.model_dump())


def test_missing_credentials_reports_enabled_platforms_only() -> None:
    s = Settings(
        _env_file=None,
        enabled_ad_platforms=["meta"],
        enabled_social_platforms=["instagram"],
        meta_app_id="123",
    )
    missing = s.missing_credentials()
    assert "meta" in missing
    assert "meta_app_id" not in missing["meta"]
    assert "meta_instagram_business_id" in missing["meta"]
    assert "tiktok_ads" not in missing
    assert "google_ads" not in missing
    assert missing["llm"] == ["anthropic_api_key"]


def test_env_example_matches_settings_exactly() -> None:
    """.env.example ile Settings alanları birebir eşleşmeli (eksik/fazla anahtar yok)."""
    keys = set()
    for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Z][A-Z0-9_]*)=", line)
        if m:
            keys.add(m.group(1).lower())
    fields = set(Settings.model_fields)
    assert fields - keys == set(), f".env.example içinde eksik: {sorted(fields - keys)}"
    assert keys - fields == set(), f".env.example içinde fazla: {sorted(keys - fields)}"


def test_env_example_loads_as_valid_settings(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    shutil.copy(REPO_ROOT / ".env.example", env_file)
    s = Settings(_env_file=str(env_file))
    assert s.dry_run is True
    assert s.daily_spend_hard_cap == Decimal("2500")
    assert s.monthly_budget_cap == Decimal("50000")
    assert s.enabled_ad_platforms == ["meta", "tiktok"]
    assert s.telegram_approver_chat_ids == []
    assert s.app_env == "development"


def test_brand_example_is_valid() -> None:
    cfg = load_brand_config(REPO_ROOT / "config" / "brand.example.yaml")
    assert cfg.brand.name
    assert "garanti" in cfg.guardrails.banned_words
    assert cfg.voice.formality in {"sen", "siz"}


def test_brand_invalid_regex_rejected(tmp_path: Path) -> None:
    src = (REPO_ROOT / "config" / "brand.example.yaml").read_text(encoding="utf-8")
    bad = src.replace("banned_patterns:\n", "banned_patterns:\n    - \"([unclosed\"\n", 1)
    p = tmp_path / "brand.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(ValidationError, match="Geçersiz regex"):
        load_brand_config(p)


def test_brand_missing_file_has_helpful_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="brand.example.yaml"):
        load_brand_config(tmp_path / "nope.yaml")
