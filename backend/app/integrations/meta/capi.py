"""Meta Conversions API (CAPI): olay oluşturma, doğrulama ve gönderim.

Doğrulama, Meta'ya göndermeden önce en sık yapılan hataları yakalar:
- event_time geçmişte 7 günden eski veya gelecekte olamaz
- Pixel ile tekilleştirme için event_id zorunlu
- website olaylarında event_source_url zorunlu
- user_data'da en az bir eşleştirme anahtarı (hash'li e-posta/telefon, fbp/fbc, IP+UA)
- Purchase olayında value > 0 ve 3 harfli currency
- PII alanları SHA-256 ile hash'lenmiş olmalı (ham e-posta/telefon gönderilmez)
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from app.core.config import Settings
from app.core.http import HttpClient, RetryPolicy
from app.integrations.meta.marketing import GRAPH_BASE, parse_meta_error

MAX_EVENT_AGE_SECONDS = 7 * 24 * 3600
FUTURE_TOLERANCE_SECONDS = 60
HASHED_FIELDS = ("em", "ph", "fn", "ln", "ct", "st", "zp", "country", "external_id", "ge", "db")
MATCH_KEYS = ("em", "ph", "external_id", "fbp", "fbc")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
STANDARD_EVENTS = {"Purchase", "Lead", "AddToCart", "InitiateCheckout", "CompleteRegistration", "ViewContent",
                   "Search", "AddPaymentInfo", "Subscribe", "Schedule", "Contact", "StartTrial"}


def normalize_email(email: str) -> str:
    return email.strip().lower()


def normalize_phone(phone: str, default_country_code: str = "90") -> str:
    """Rakam dışını atar; başında ülke kodu yoksa ekler (TR: 0532... -> 90532...)."""
    digits = re.sub(r"\D", "", phone)
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = default_country_code + digits[1:]
    elif len(digits) == 10:
        digits = default_country_code + digits
    return digits


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass
class CapiIssue:
    severity: Literal["error", "warning"]
    field: str
    message: str


@dataclass
class CapiValidation:
    issues: list[CapiIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)


def build_event(
    *,
    event_name: str,
    event_source_url: str | None,
    email: str | None = None,
    phone: str | None = None,
    external_id: str | None = None,
    client_ip: str | None = None,
    user_agent: str | None = None,
    fbp: str | None = None,
    fbc: str | None = None,
    value: Decimal | None = None,
    currency: str | None = None,
    event_id: str | None = None,
    event_time: int | None = None,
    order_id: str | None = None,
) -> dict[str, Any]:
    user: dict[str, Any] = {}
    if email:
        user["em"] = [sha256(normalize_email(email))]
    if phone:
        user["ph"] = [sha256(normalize_phone(phone))]
    if external_id:
        user["external_id"] = [sha256(external_id.strip())]
    for k, v in (("client_ip_address", client_ip), ("client_user_agent", user_agent), ("fbp", fbp), ("fbc", fbc)):
        if v:
            user[k] = v
    event: dict[str, Any] = {
        "event_name": event_name,
        "event_time": event_time or int(time.time()),
        "event_id": event_id or str(uuid.uuid4()),
        "action_source": "website",
        "user_data": user,
    }
    if event_source_url:
        event["event_source_url"] = event_source_url
    custom: dict[str, Any] = {}
    if value is not None:
        custom["value"] = float(value)
    if currency:
        custom["currency"] = currency.upper()
    if order_id:
        custom["order_id"] = order_id
    if custom:
        event["custom_data"] = custom
    return event


def validate_event(event: dict[str, Any], now: float | None = None) -> CapiValidation:
    v = CapiValidation()
    now = now or time.time()
    add = v.issues.append
    name = event.get("event_name")
    if not name:
        add(CapiIssue("error", "event_name", "event_name zorunlu"))
    elif name not in STANDARD_EVENTS:
        add(CapiIssue("warning", "event_name", f"'{name}' standart bir olay değil (özel olay olarak işlenir)"))
    t = event.get("event_time")
    if not isinstance(t, int):
        add(CapiIssue("error", "event_time", "event_time Unix saniye (int) olmalı"))
    else:
        if t > now + FUTURE_TOLERANCE_SECONDS:
            add(CapiIssue("error", "event_time", "event_time gelecekte olamaz"))
        if t < now - MAX_EVENT_AGE_SECONDS:
            add(CapiIssue("error", "event_time", "event_time 7 günden eski olamaz"))
    if not event.get("event_id"):
        add(CapiIssue("error", "event_id", "Pixel ile tekilleştirme için event_id zorunlu"))
    if event.get("action_source") == "website" and not event.get("event_source_url"):
        add(CapiIssue("error", "event_source_url", "website olaylarında event_source_url zorunlu"))
    user = event.get("user_data") or {}
    has_match = any(user.get(k) for k in MATCH_KEYS) or (user.get("client_ip_address") and user.get(
        "client_user_agent"))
    if not has_match:
        add(CapiIssue("error", "user_data", "En az bir eşleştirme anahtarı gerekli (em/ph/external_id/fbp/fbc "
                                            "veya IP + user agent)"))
    for k in HASHED_FIELDS:
        vals = user.get(k)
        if vals is None:
            continue
        for item in vals if isinstance(vals, list) else [vals]:
            if not (isinstance(item, str) and SHA256_RE.match(item)):
                add(CapiIssue("error", f"user_data.{k}", "PII alanı SHA-256 ile hash'lenmemiş"))
                break
    if not user.get("em") and not user.get("ph"):
        add(CapiIssue("warning", "user_data", "E-posta/telefon yok; eşleşme oranı (EMQ) düşük olabilir"))
    if name == "Purchase":
        custom = event.get("custom_data") or {}
        if not custom.get("value") or float(custom["value"]) <= 0:
            add(CapiIssue("error", "custom_data.value", "Purchase için value > 0 olmalı"))
        cur = custom.get("currency")
        if not (isinstance(cur, str) and len(cur) == 3 and cur.isupper()):
            add(CapiIssue("error", "custom_data.currency", "Purchase için 3 harfli büyük harf currency gerekli"))
    return v


class MetaCapiClient:
    def __init__(self, settings: Settings, *, transport: Any = None, sleep: Any = None) -> None:
        if not settings.meta_pixel_id or not settings.meta_capi_access_token.get_secret_value():
            raise ValueError("META_PIXEL_ID ve META_CAPI_ACCESS_TOKEN gerekli.")
        self.settings = settings
        self.http = HttpClient(
            platform="meta_capi", base_url=f"{GRAPH_BASE}/{settings.meta_graph_api_version}",
            policy=RetryPolicy(settings.http_max_retries, settings.http_backoff_base_seconds,
                               settings.http_backoff_max_seconds),
            timeout=settings.http_timeout_seconds,
            default_headers={"Authorization": f"Bearer {settings.meta_capi_access_token.get_secret_value()}"},
            error_parser=parse_meta_error, transport=transport, **({"sleep": sleep} if sleep else {}),
        )

    def send(self, events: list[dict[str, Any]], *, test_event_code: str | None = None) -> dict[str, Any]:
        """Geçersiz olayları göndermez; Meta'nın kabul ettiği olay sayısını doğrular."""
        problems = {e.get("event_id", str(i)): validate_event(e) for i, e in enumerate(events)}
        invalid = {k: [i.message for i in v.issues if i.severity == "error"] for k, v in problems.items() if not v.ok}
        valid = [e for e in events if problems[e.get("event_id", str(events.index(e)))].ok]
        result: dict[str, Any] = {"sent": 0, "invalid": invalid, "events_received": 0, "dry_run": self.settings.dry_run}
        if not valid:
            return result
        if self.settings.dry_run:
            result.update(sent=len(valid), events_received=len(valid), simulated=True)
            return result
        body: dict[str, Any] = {"data": valid}
        if test_event_code:
            body["test_event_code"] = test_event_code
        resp = self.http.post(f"/{self.settings.meta_pixel_id}/events", json=body)
        received = int(resp.get("events_received", 0))
        result.update(sent=len(valid), events_received=received, fbtrace_id=resp.get("fbtrace_id"))
        if received != len(valid):
            result["warning"] = f"Gönderilen {len(valid)} olayın {received} tanesi kabul edildi"
        return result
