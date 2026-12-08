"""Canlıya geçiş öncesi kontrol (``python -m app.cli preflight``).

Hiçbir yazma yapmaz. Platform kontrolleri yalnızca okuma çağrısıdır (hesap bilgisi). Çıkış kodu: herhangi bir
FAIL varsa 1. DRY_RUN=true iken canlı moda özgü eksikler WARN olarak raporlanır.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.core.brand import load_brand_config
from app.core.config import REPO_ROOT, Settings

Status = Literal["OK", "WARN", "FAIL"]
BACKEND_DIR = Path(__file__).resolve().parents[1]


@dataclass
class Check:
    name: str
    status: Status
    detail: str


class Preflight:
    def __init__(self, settings: Settings, engine: Engine | None,
                 ad_factory: Callable[[str], object] | None = None,
                 redis_ping: Callable[[], bool] | None = None) -> None:
        self.s = settings
        self.engine = engine
        self.ad_factory = ad_factory
        self.redis_ping = redis_ping
        self.checks: list[Check] = []

    def add(self, name: str, ok: bool, detail: str, *, live_only: bool = False, warn_only: bool = False) -> None:
        if ok:
            status: Status = "OK"
        elif warn_only or (live_only and self.s.dry_run):
            status = "WARN"
        else:
            status = "FAIL"
        self.checks.append(Check(name, status, detail))

    # --- kontroller -------------------------------------------------------------------------
    def mode(self) -> None:
        self.checks.append(Check("Çalışma modu", "OK" if self.s.dry_run else "WARN",
                                 "DRY_RUN=true (hiçbir gerçek yazma yok)" if self.s.dry_run
                                 else "CANLI MOD: gerçek harcama ve paylaşım yapılabilir"))

    def secrets(self) -> None:
        self.add("SECRET_KEY", len(self.s.secret_key.get_secret_value()) >= 32, "en az 32 karakter olmalı",
                 live_only=True)
        missing = self.s.missing_credentials()
        self.add("Kimlik bilgileri", not missing,
                 "eksik: " + "; ".join(f"{g}: {', '.join(v)}" for g, v in missing.items()) if missing
                 else "etkin platformlar için tam", live_only=True)
        self.add("Panel girişi", bool(self.s.dashboard_admin_email and
                                      self.s.dashboard_admin_password_hash.get_secret_value().startswith("$2")),
                 "DASHBOARD_ADMIN_EMAIL + bcrypt DASHBOARD_ADMIN_PASSWORD_HASH (python -m app.cli hash-password)",
                 live_only=True)

    def approvals(self) -> None:
        tg = bool(self.s.telegram_bot_token.get_secret_value() and self.s.telegram_approver_user_ids
                  and self.s.telegram_approver_chat_ids)
        sl = bool(self.s.slack_bot_token.get_secret_value() and self.s.slack_approver_user_ids
                  and self.s.slack_approval_channel_id)
        self.add("Onay kanalı", tg or sl, "Telegram veya Slack: token + sohbet/kanal + yetkili kullanıcı kimlikleri",
                 live_only=True)
        if self.s.telegram_bot_token.get_secret_value():
            self.add("Telegram webhook gizli anahtarı", bool(self.s.telegram_webhook_secret.get_secret_value()),
                     "TELEGRAM_WEBHOOK_SECRET", live_only=True)
        if self.s.slack_bot_token.get_secret_value():
            self.add("Slack imza anahtarı", bool(self.s.slack_signing_secret.get_secret_value()),
                     "SLACK_SIGNING_SECRET", live_only=True)
        meta_social = {"instagram", "facebook"} & set(self.s.enabled_social_platforms)
        if meta_social:
            self.add("Meta webhook", bool(self.s.meta_webhook_verify_token.get_secret_value()
                                          and self.s.meta_app_secret.get_secret_value()),
                     "META_WEBHOOK_VERIFY_TOKEN + META_APP_SECRET (yorum/DM alımı)", live_only=True)
            self.add("Medya depolama", bool(self.s.storage_public_base_url.startswith("https://")),
                     "STORAGE_PUBLIC_BASE_URL https olmalı (Instagram medyayı URL'den çeker)", live_only=True)

    def budget(self) -> None:
        s = self.s
        today = datetime.now(s.tz).date()
        days = calendar.monthrange(today.year, today.month)[1]
        self.add("Bütçe tavanları", s.daily_spend_hard_cap <= s.monthly_budget_cap,
                 f"günlük {s.daily_spend_hard_cap} ≤ aylık {s.monthly_budget_cap} {s.currency}")
        self.add("Günlük × gün ≤ aylık", s.daily_spend_hard_cap * days <= s.monthly_budget_cap * Decimal("1.5"),
                 f"{s.daily_spend_hard_cap}×{days} = {s.daily_spend_hard_cap * days}; aylık tavan ayın ortasında "
                 f"devreye girer (bilgi)", warn_only=True)
        self.add("Otomatik artış sınırı", s.max_auto_budget_increase_pct <= 20,
                 f"%{s.max_auto_budget_increase_pct} (≤ %20)")
        self.add("Marka adı", s.brand_name != "MARKA_ADI", "BRAND_NAME varsayılan değerde", warn_only=True)
        brand_path = Path(s.brand_config_path)
        brand_path = brand_path if brand_path.is_absolute() else REPO_ROOT / brand_path
        try:
            load_brand_config(brand_path)
            self.add("Marka rehberi", True, str(brand_path))
        except Exception as exc:  # dosya yok / şema hatası: API ve ajanlar çalışmaz
            self.add("Marka rehberi", False, f"{brand_path}: {type(exc).__name__}: {exc}")

    def database(self) -> None:
        if self.engine is None:
            self.add("Veritabanı", False, "DATABASE_URL ile bağlantı kurulamadı")
            return
        try:
            with self.engine.connect() as conn:
                current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
                trigger = conn.execute(text(
                    "SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_audit_logs_no_update_delete'")).scalar()
        except Exception as exc:  # bağlantı/şema hatası: rapora yaz, diğer kontroller sürsün
            self.add("Veritabanı", False, f"{type(exc).__name__}: {exc}")
            return
        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        self.add("Şema sürümü", current == head, f"veritabanı {current}, kod {head} (alembic upgrade head)")
        self.add("Audit değiştirilemezliği", bool(trigger), "audit_logs UPDATE/DELETE trigger'ı")

    def redis(self) -> None:
        if self.redis_ping is None:
            return
        try:
            ok = self.redis_ping()
        except Exception as exc:  # erişilemeyen broker: rapora yaz
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        else:
            detail = self.s.redis_url.split("@")[-1]
        self.add("Redis (Celery)", ok, detail, live_only=True)

    def platforms(self) -> None:
        if self.ad_factory is None:
            return
        from app.integrations.ads.factory import has_credentials

        for p in self.s.enabled_ad_platforms:
            if not has_credentials(self.s, p):
                continue
            try:
                info = self.ad_factory(p).get_account_info()  # type: ignore[attr-defined]
            except Exception as exc:  # okuma hatası (izin/token): rapora yaz
                self.add(f"{p} hesabı (okuma)", False, f"{type(exc).__name__}: {exc}")
                continue
            self.add(f"{p} hesabı (okuma)", info.currency == self.s.currency,
                     f"{info.external_id} · {info.currency}/{info.timezone} · durum {info.status}"
                     + (f" · hesap harcama limiti {info.spend_cap}" if info.spend_cap else
                        " · hesap harcama limiti YOK (platform tarafı ikinci kilit önerilir)"))
            if not info.spend_cap:
                self.add(f"{p} hesap harcama limiti", False,
                         "platformda hesap düzeyinde harcama limiti tanımlayın (GO_LIVE.md §3)", warn_only=True)

    def run(self) -> list[Check]:
        for step in (self.mode, self.secrets, self.approvals, self.budget, self.database, self.redis,
                     self.platforms):
            step()
        return self.checks


def render(checks: list[Check]) -> str:
    icon = {"OK": "✅", "WARN": "⚠️ ", "FAIL": "❌"}
    lines = [f"{icon[c.status]} {c.name}: {c.detail}" for c in checks]
    fails = sum(c.status == "FAIL" for c in checks)
    warns = sum(c.status == "WARN" for c in checks)
    lines.append(f"\nSonuç: {fails} hata, {warns} uyarı — " + ("canlıya geçmeyin." if fails else
                                                               "zorunlu kontroller geçti."))
    return "\n".join(lines)


__all__ = ["Check", "Preflight", "render"]
