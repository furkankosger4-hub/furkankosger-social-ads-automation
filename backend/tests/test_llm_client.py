from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2 as httpx
import pytest

from app.agents.creative.schemas import ToneReview
from app.core.config import Settings
from app.llm.client import (
    AnthropicLLMClient,
    LLMError,
    LLMRefusalError,
    LLMTruncatedError,
    LLMUnavailableError,
    get_llm_client,
)
from app.llm.mock import MockLLMClient
from tests.fakes import example_brand


def _message(text: str, stop_reason: str = "end_turn", **extra: Any) -> dict[str, Any]:
    return {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}], "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30}, **extra,
    }


def _client(handler: Any, settings: Settings | None = None) -> tuple[AnthropicLLMClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    sdk = anthropic.Anthropic(api_key="test-key", max_retries=0,
                              http_client=httpx.Client(transport=httpx.MockTransport(wrapped)))
    return AnthropicLLMClient(settings or Settings(_env_file=None), client=sdk), seen


def test_request_shape_and_parsing() -> None:
    payload = {"score": 9, "on_brand": True, "issues": []}
    llm, seen = _client(lambda r: httpx.Response(200, json=_message(json.dumps(payload))))
    res = llm.generate(task="t", system="SİSTEM", prompt="metin", output_type=ToneReview)

    assert res.output == ToneReview(**payload)
    assert res.model == "claude-opus-5-5"
    assert res.usage["input_tokens"] == 120

    req = seen[0]
    body = json.loads(req.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in req.headers["anthropic-beta"]
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["system"][0]["text"] == "SİSTEM"
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"] == [{"role": "user", "content": "metin"}]
    assert "temperature" not in body and "thinking" not in body


def test_refusal_raises() -> None:
    msg = _message("", stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber",
                                                            "explanation": "x"})
    msg["content"] = []
    llm, _ = _client(lambda r: httpx.Response(200, json=msg))
    with pytest.raises(LLMRefusalError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)


def test_truncation_raises() -> None:
    llm, _ = _client(lambda r: httpx.Response(200, json=_message('{"score": 9', stop_reason="max_tokens")))
    with pytest.raises(LLMError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)
    full = '{"score": 9, "on_brand": true, "issues": []}'
    llm, _ = _client(lambda r: httpx.Response(200, json=_message(full, stop_reason="max_tokens")))
    with pytest.raises(LLMTruncatedError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)


def test_schema_mismatch_is_llm_error() -> None:
    llm, _ = _client(lambda r: httpx.Response(200, json=_message('{"score": "yüksek"}')))
    with pytest.raises(LLMError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)


def test_auth_error_is_permanent() -> None:
    err = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    llm, _ = _client(lambda r: httpx.Response(401, json=err))
    with pytest.raises(LLMUnavailableError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)


def test_server_error_is_llm_error() -> None:
    err = {"type": "error", "error": {"type": "overloaded_error", "message": "overloaded"}}
    llm, seen = _client(lambda r: httpx.Response(529, json=err))
    with pytest.raises(LLMError):
        llm.generate(task="t", system="s", prompt="p", output_type=ToneReview)
    assert len(seen) == 1  # max_retries=0 bu testte


def test_sdk_retries_transient_errors() -> None:
    responses = iter([
        httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "o"}}),
        httpx.Response(200, json=_message('{"score": 7, "on_brand": true, "issues": []}')),
    ])
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return next(responses)

    sdk = anthropic.Anthropic(api_key="k", max_retries=2,
                              http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    llm = AnthropicLLMClient(Settings(_env_file=None), client=sdk)
    assert llm.generate(task="t", system="s", prompt="p", output_type=ToneReview).output.score == 7
    assert len(seen) == 2


def test_client_selection() -> None:
    brand = example_brand()
    assert isinstance(get_llm_client(Settings(_env_file=None), brand), MockLLMClient)
    assert isinstance(get_llm_client(Settings(_env_file=None, anthropic_api_key="k"), brand), AnthropicLLMClient)
    assert isinstance(get_llm_client(Settings(_env_file=None, anthropic_api_key="k", llm_mode="mock"), brand),
                      MockLLMClient)
    assert isinstance(get_llm_client(Settings(_env_file=None, llm_mode="live"), brand), AnthropicLLMClient)
