"""Budget accounting and request limits at the SDK boundary of the built-in adapters."""

from types import SimpleNamespace

import pytest

from mcs.core.llms import AnthropicAgentLLM, OpenAIAgentLLM, OutputTruncated
from mcs.core.llms.base import DEFAULT_TIMEOUT_SECONDS, request_timeout
from mcs.core.request_budget import RequestBudget, request_scope


def _openai_llm(create):
    llm = OpenAIAgentLLM("model", api_key="key")
    llm._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return llm


def _completion(finish_reason="stop", usage=None):
    message = SimpleNamespace(model_dump=lambda: {"content": "ok", "tool_calls": []})
    return SimpleNamespace(usage=usage, choices=[SimpleNamespace(finish_reason=finish_reason, message=message)])


def test_failed_call_releases_its_reservation():
    def create(**kwargs):
        raise ConnectionError("endpoint down")

    with request_scope(RequestBudget(strict=False)) as ledger:
        with pytest.raises(ConnectionError):
            _openai_llm(create).chat([{"role": "user", "content": "hi"}], [])
        assert ledger.spent == 0


def test_response_without_usage_keeps_the_reservation():
    with request_scope(RequestBudget(strict=False)) as ledger:
        reply = _openai_llm(lambda **kwargs: _completion()).chat(
            [{"role": "user", "content": "hi"}], []
        )
        assert reply.content == "ok"
        assert ledger.spent > 0


def test_truncated_output_is_reported_even_without_a_budget():
    with pytest.raises(OutputTruncated):
        _openai_llm(lambda **kwargs: _completion("length")).chat(
            [{"role": "user", "content": "hi"}], []
        )


def test_anthropic_failed_call_releases_its_reservation():
    def create(**kwargs):
        raise TimeoutError("slow endpoint")

    llm = AnthropicAgentLLM("model", api_key="key")
    llm._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    with request_scope(RequestBudget(strict=False)) as ledger:
        with pytest.raises(TimeoutError):
            llm.chat([{"role": "user", "content": "hi"}], [])
        assert ledger.spent == 0


def test_request_timeout_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("MCS_LLM_TIMEOUT", raising=False)
    assert request_timeout() == DEFAULT_TIMEOUT_SECONDS
    assert request_timeout(12.5) == 12.5
    monkeypatch.setenv("MCS_LLM_TIMEOUT", "30")
    assert OpenAIAgentLLM("model", api_key="key").timeout == 30.0
    assert AnthropicAgentLLM("model", api_key="key").timeout == 30.0
    monkeypatch.setenv("MCS_LLM_TIMEOUT", "soon")
    with pytest.raises(ValueError, match="MCS_LLM_TIMEOUT"):
        OpenAIAgentLLM("model", api_key="key")


def test_clients_are_built_with_the_explicit_timeout(monkeypatch):
    import sys
    from types import SimpleNamespace

    seen = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            seen["openai"] = kwargs

    class FakeAnthropic:
        def __init__(self, **kwargs):
            seen["anthropic"] = kwargs

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeOpenAI))
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=FakeAnthropic))
    OpenAIAgentLLM("model", api_key="key", timeout=42)._get_client()
    AnthropicAgentLLM("model", api_key="key", timeout=42)._get_client()
    assert seen["openai"]["timeout"] == 42.0
    assert seen["anthropic"]["timeout"] == 42.0
