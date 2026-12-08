"""LLM istemci soyutlaması.

- ``AnthropicLLMClient``: Claude Messages API, Pydantic yapılandırılmış çıktı
  (``beta.messages.parse``), sunucu tarafı reddetme yedeği (``fallbacks="default"``).
  Retry/backoff SDK tarafından yapılır (``max_retries``); 429/5xx/bağlantı
  hatalarında üstel geri çekilme uygular, 4xx'te tekrar denemez.
- ``MockLLMClient`` (app.llm.mock): DRY_RUN / anahtarsız geliştirme için deterministik.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Generic, Protocol, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

from app.core.config import Settings

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    """LLM çağrısı kullanılabilir bir sonuç üretmedi."""


class LLMRefusalError(LLMError):
    """Model isteği reddetti (stop_reason=refusal)."""


class LLMTruncatedError(LLMError):
    """Yanıt max_tokens sınırında kesildi; yapılandırılmış çıktı eksik."""


class LLMUnavailableError(LLMError):
    """Kalıcı hata (kimlik doğrulama, geçersiz istek) — tekrar denemek işe yaramaz."""


@dataclass
class LLMResult(Generic[T]):
    output: T
    model: str
    usage: dict[str, Any] = field(default_factory=dict)
    mock: bool = False


class LLMClient(Protocol):
    @property
    def name(self) -> str: ...

    def generate(self, *, task: str, system: str, prompt: str, output_type: type[T]) -> LLMResult[T]: ...


class AnthropicLLMClient:
    def __init__(self, settings: Settings, client: anthropic.Anthropic | None = None) -> None:
        self._settings = settings
        self._client = client or anthropic.Anthropic(
            api_key=settings.anthropic_api_key.get_secret_value() or None,
            max_retries=settings.http_max_retries,
            timeout=max(settings.http_timeout_seconds, 120.0),
        )

    @property
    def name(self) -> str:
        return self._settings.llm_model

    def generate(self, *, task: str, system: str, prompt: str, output_type: type[T]) -> LLMResult[T]:
        try:
            response = self._client.beta.messages.parse(
                model=self._settings.llm_model,
                max_tokens=self._settings.llm_max_tokens,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                # Sistem prompt'u (marka rehberi) sabit; tekrar eden çağrılarda önbellekten okunur.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self._settings.llm_effort},
                output_format=output_type,
            )
        except anthropic.AuthenticationError as exc:
            raise LLMUnavailableError(f"Anthropic kimlik doğrulama hatası: {exc}") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMUnavailableError(f"Anthropic izin hatası: {exc}") from exc
        except anthropic.BadRequestError as exc:
            raise LLMUnavailableError(f"Geçersiz LLM isteği ({task}): {exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError(f"Rate limit, SDK yeniden denemeleri tükendi ({task}): {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API hatası {exc.status_code} ({task}): {exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Anthropic bağlantı hatası ({task}): {exc}") from exc
        except ValidationError as exc:
            # SDK yanıtı şemaya göre ayrıştırırken başarısız oldu (genellikle max_tokens'ta kesilmiş JSON).
            raise LLMError(f"Yapılandırılmış çıktı şemaya uymuyor ({task}): {exc.error_count()} hata") from exc

        usage = response.usage.model_dump(exclude_none=True) if response.usage else {}
        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            raise LLMRefusalError(f"Model talebi reddetti ({task}), kategori={category}")
        if response.stop_reason == "max_tokens":
            raise LLMTruncatedError(f"Çıktı max_tokens sınırında kesildi ({task})")
        parsed = response.parsed_output
        if parsed is None:
            raise LLMError(f"Yapılandırılmış çıktı ayrıştırılamadı ({task})")
        log.info("llm.generate task=%s model=%s usage=%s", task, response.model, usage)
        return LLMResult(output=parsed, model=response.model, usage=usage)


def get_llm_client(settings: Settings, brand: Any | None = None) -> LLMClient:
    from app.llm.mock import MockLLMClient

    has_key = bool(settings.anthropic_api_key.get_secret_value())
    mode = settings.llm_mode
    if mode == "live" or (mode == "auto" and has_key):
        return AnthropicLLMClient(settings)
    if brand is None:
        raise ValueError("MockLLMClient marka rehberi gerektirir.")
    return MockLLMClient(brand)
