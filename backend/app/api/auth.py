"""Panel kimlik doğrulaması: bcrypt şifre, HMAC imzalı oturum çerezi, CSRF (çift gönderim yerine imzalı token).

İki kimlik türü kabul edilir:
- ``Authorization: Bearer <API_ADMIN_TOKEN>`` → makine/entegrasyon (``api:<reviewer>``)
- ``sa_session`` çerezi → panel kullanıcısı (``dashboard:<e-posta>``). Durum değiştiren isteklerde
  ``X-CSRF-Token`` başlığı oturumdaki token ile eşleşmelidir (SameSite=Strict'e ek savunma).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

import bcrypt

from app.core.config import Settings

COOKIE = "sa_session"
SESSION_TTL_SECONDS = 8 * 3600
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOGIN_WINDOW_SECONDS = 900
LOGIN_MAX_FAILURES = 5


@dataclass(frozen=True)
class Principal:
    kind: str          # "token" | "session"
    subject: str       # e-posta veya "api_admin"
    csrf: str | None = None

    @property
    def actor(self) -> str:
        return f"dashboard:{self.subject}" if self.kind == "session" else "api_admin"


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("Şifre en az 12 karakter olmalı.")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    if not hashed.startswith("$2"):
        return False
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key(settings: Settings) -> bytes:
    secret = settings.secret_key.get_secret_value()
    if len(secret) < 32:
        raise RuntimeError("SECRET_KEY en az 32 karakter olmalı (panel oturumu imzalamak için).")
    return hashlib.sha256(b"dashboard-session:" + secret.encode()).digest()


def issue_session(settings: Settings, email: str, now: float | None = None) -> tuple[str, str]:
    csrf = secrets.token_urlsafe(24)
    body = _b64(json.dumps({"sub": email, "exp": int((now or time.time()) + SESSION_TTL_SECONDS),
                            "csrf": csrf}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_key(settings), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}", csrf


def read_session(settings: Settings, token: str, now: float | None = None) -> Principal | None:
    try:
        body, sig = token.split(".", 1)
        expected = _b64(hmac.new(_key(settings), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, RuntimeError):
        return None
    if data.get("exp", 0) < (now or time.time()):
        return None
    # Yönetici e-postası değiştiyse eski oturumlar geçersiz olur.
    if not settings.dashboard_admin_email or data.get("sub") != settings.dashboard_admin_email:
        return None
    return Principal("session", data["sub"], data.get("csrf"))


class LoginThrottle:
    """IP başına başarısız giriş sınırı (süreç içi). Birden çok API örneğinde ters vekil sınırı önerilir."""

    def __init__(self) -> None:
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = now or time.time()
        with self._lock:
            q = self._fails[key]
            while q and q[0] < now - LOGIN_WINDOW_SECONDS:
                q.popleft()
            return len(q) >= LOGIN_MAX_FAILURES

    def fail(self, key: str, now: float | None = None) -> None:
        with self._lock:
            self._fails[key].append(now or time.time())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


throttle = LoginThrottle()

__all__ = ["COOKIE", "Principal", "hash_password", "issue_session", "read_session", "throttle", "verify_password"]
