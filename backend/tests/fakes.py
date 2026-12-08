"""Test yardımcıları: senaryolu LLM ve marka rehberi."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from app.core.brand import BrandConfig, load_brand_config
from app.llm.client import LLMError, LLMResult
from app.llm.mock import MockLLMClient

T = TypeVar("T", bound=BaseModel)

REPO_ROOT = Path(__file__).resolve().parents[2]


def example_brand(**guardrail_overrides: Any) -> BrandConfig:
    brand = load_brand_config(REPO_ROOT / "config" / "brand.example.yaml")
    if guardrail_overrides:
        brand = brand.model_copy(update={"guardrails": brand.guardrails.model_copy(update=guardrail_overrides)})
    return brand


class ScriptedLLM:
    """Çıktı tipine göre sıradaki senaryolu yanıtı döndürür; yoksa MockLLMClient'a düşer.

    Bir yanıt Exception örneğiyse fırlatılır.
    """

    def __init__(self, brand: BrandConfig) -> None:
        self._mock = MockLLMClient(brand)
        self._queues: dict[type[BaseModel], deque[Any]] = defaultdict(deque)
        self.calls: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return "scripted"

    def script(self, output_type: type[BaseModel], *responses: Any) -> ScriptedLLM:
        self._queues[output_type].extend(responses)
        return self

    def generate(self, *, task: str, system: str, prompt: str, output_type: type[T]) -> LLMResult[T]:
        self.calls.append({"task": task, "output_type": output_type.__name__, "prompt": prompt, "system": system})
        q = self._queues.get(output_type)
        if q:
            item = q.popleft()
            if isinstance(item, Exception):
                raise item
            return LLMResult(output=item, model="scripted")
        return self._mock.generate(task=task, system=system, prompt=prompt, output_type=output_type)


class FailingLLM:
    name = "failing"

    def generate(self, **_: Any) -> Any:
        raise LLMError("servis yok")
