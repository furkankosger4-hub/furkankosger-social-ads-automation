"""Harici platform API'leri için ortak HTTP katmanı.

- Üstel geri çekilme + tam jitter: ``base * 2^n`` (üst sınır ``max``), ``Retry-After`` başlığına uyar.
- Yalnızca geçici hatalarda tekrar dener (ağ hatası, 408/425/429/5xx ve platformun "geçici"
  olarak işaretlediği hatalar). Yetki/doğrulama hataları tekrar denenmez.
- Platforma özgü hata ayrıştırma ``error_parser`` ile enjekte edilir.
- ``sleep`` ve ``rand`` enjekte edilebilir (testler beklemeden çalışır).
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class PlatformError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: str | int | None = None,
                 retryable: bool = False, payload: Any = None, platform: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retryable = retryable
        self.payload = payload
        self.platform = platform


class PlatformAuthError(PlatformError):
    """Token geçersiz/süresi dolmuş veya izin eksik — insan müdahalesi gerekir."""


class PlatformRateLimitError(PlatformError):
    """Platform hız sınırı aşıldı; geri çekilerek tekrar denenir."""


ErrorParser = Callable[[httpx.Response, Any], PlatformError | None]


@dataclass
class RetryPolicy:
    max_retries: int = 5
    base_seconds: float = 1.0
    max_seconds: float = 60.0

    def delay(self, attempt: int, retry_after: float | None, rand: Callable[[], float]) -> float:
        if retry_after is not None:
            return min(retry_after, self.max_seconds)
        return rand() * min(self.max_seconds, self.base_seconds * (2 ** attempt))


def _retry_after(resp: httpx.Response | None) -> float | None:
    if resp is None:
        return None
    raw = resp.headers.get("retry-after")
    try:
        return float(raw) if raw is not None else None
    except ValueError:
        return None


class HttpClient:
    def __init__(
        self,
        *,
        platform: str,
        base_url: str,
        policy: RetryPolicy,
        timeout: float = 30.0,
        default_headers: Mapping[str, str] | None = None,
        error_parser: ErrorParser | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
        on_response: Callable[[httpx.Response], None] | None = None,
    ) -> None:
        self.platform = platform
        self.policy = policy
        self.error_parser = error_parser
        self.sleep = sleep
        self.rand = rand
        self.on_response = on_response
        self._client = httpx.Client(base_url=base_url, timeout=timeout, headers=dict(default_headers or {}),
                                    transport=transport)

    def close(self) -> None:
        self._client.close()

    def request(self, method: str, path: str, *, params: Mapping[str, Any] | None = None,
                json: Any = None, data: Mapping[str, Any] | None = None,
                headers: Mapping[str, str] | None = None) -> Any:
        attempt = 0
        while True:
            resp: httpx.Response | None = None
            try:
                resp = self._client.request(method, path, params=params, json=json, data=data, headers=headers)
                if self.on_response:
                    self.on_response(resp)
                body = self._body(resp)
                err = self.error_parser(resp, body) if self.error_parser else None
                if err is None and resp.status_code >= 400:
                    err = PlatformError(f"HTTP {resp.status_code}", status=resp.status_code,
                                        retryable=resp.status_code in RETRYABLE_STATUS, payload=body,
                                        platform=self.platform)
                if err is None:
                    return body
            except httpx.TransportError as exc:
                err = PlatformError(f"Ağ hatası: {exc}", retryable=True, platform=self.platform)

            if not err.retryable or attempt >= self.policy.max_retries:
                raise err
            delay = self.policy.delay(attempt, _retry_after(resp), self.rand)
            log.warning("%s %s %s başarısız (%s), %.1fs sonra tekrar (deneme %d/%d)", self.platform, method, path,
                        err, delay, attempt + 1, self.policy.max_retries)
            self.sleep(delay)
            attempt += 1

    @staticmethod
    def _body(resp: httpx.Response) -> Any:
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return resp.text

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> Any:
        return self.request("POST", path, **kw)
