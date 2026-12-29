"""Shared LLM call contracts, lightweight trace models, and budget guard."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from mcs.core.request_budget import BudgetError, RequestBudget, guard

# Per-request ceiling for the built-in SDK adapters; ``MCS_LLM_TIMEOUT`` (seconds) overrides it.
DEFAULT_TIMEOUT_SECONDS = 600.0
# Default retry count for transient transport/5xx/429 errors; ``MCS_LLM_RETRIES`` overrides it.
DEFAULT_MAX_RETRIES = 2
_MAX_RETRY_BACKOFF_SECONDS = 8.0
_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
_TRANSIENT_ERROR_NAMES = {
    "RateLimitError",
    "APIConnectionError",
    "APITimeoutError",
    "InternalServerError",
    "ServiceUnavailableError",
    "OverloadedError",
}
_NON_RETRYABLE_STATUS_CODES = {400, 401, 402, 403, 404, 422}


class OutputTruncated(ValueError):
    """Raised when the provider stopped generation due to its output token limit."""


def resolve_max_retries(max_retries: int | None = None) -> int:
    """Resolve transient retry count: explicit arg, ``MCS_LLM_RETRIES``, or default."""
    raw = os.environ.get("MCS_LLM_RETRIES", "").strip() if max_retries is None else str(max_retries)
    if not raw:
        return DEFAULT_MAX_RETRIES
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("MCS_LLM_RETRIES must be a non-negative integer") from exc
    if value < 0:
        raise ValueError("MCS_LLM_RETRIES must be a non-negative integer")
    return value


def is_transient_llm_error(exc: BaseException) -> bool:
    """Return True only for transient transport, timeout, rate-limit, or 5xx errors."""
    if isinstance(exc, (BudgetError, OutputTruncated, KeyboardInterrupt, SystemExit)):
        return False
    status = getattr(exc, "status_code", None)
    if status in _NON_RETRYABLE_STATUS_CODES:
        return False
    if status in _TRANSIENT_STATUS_CODES:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return type(exc).__name__ in _TRANSIENT_ERROR_NAMES


def retry_backoff_seconds(attempt: int) -> float:
    return min(_MAX_RETRY_BACKOFF_SECONDS, 0.5 * (2**attempt))


def request_timeout(timeout: float | None = None) -> float:
    """Resolve the per-request timeout: an explicit value, ``MCS_LLM_TIMEOUT``, or the default."""
    raw = os.environ.get("MCS_LLM_TIMEOUT", "").strip() if timeout is None else str(timeout)
    try:
        value = float(raw) if raw else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        value = 0.0
    if value <= 0:
        raise ValueError("MCS_LLM_TIMEOUT must be a positive number of seconds")
    return value


@dataclass
class TokenUsage:
    """Token counts returned by an LLM call; missing fields remain ``None``."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    reasoning_tokens: int | None = None

    @property
    def visible_tokens(self) -> int | None:
        """Includes tool arguments. Unknown reasoning metadata is not zero."""
        if self.completion_tokens is None or self.reasoning_tokens is None:
            return None
        return self.completion_tokens - self.reasoning_tokens


@dataclass
class MessageSummary:
    """Message summary: role and a short preview of content."""

    role: str
    content_preview: str


@dataclass
class LLMCallTrace:
    """Single LLM call lifecycle metadata."""

    model: str
    latency_ms: float
    token_usage: TokenUsage | None
    timestamp: float
    request_summary: list[MessageSummary]
    response_summary: str
    tool_call_names: list[str]


@dataclass
class AssistantMessage:
    """Normalized OpenAI-style chat completion response."""

    content: str | None
    tool_calls: list[dict] = field(default_factory=list)
    trace: LLMCallTrace | None = None


class AgentLLMInterface(ABC):
    """Abstract chat backend shared by the native ``Graph`` writer and agent loop."""

    # Built-in adapters enforce RequestBudget.guard() after provider conversion.
    manages_budget: bool = False

    @abstractmethod
    def chat(self, messages: list[dict], tools: list[dict]) -> AssistantMessage:
        """Execute one chat completion and return a normalized ``AssistantMessage``."""


def bounded_chat(
    llm: AgentLLMInterface,
    messages: list[dict],
    tools: list[dict],
    budget: RequestBudget,
) -> AssistantMessage:
    """Run ``llm.chat`` while enforcing budget admission for non-built-in adapters."""
    if not getattr(llm, "manages_budget", False):
        if budget.strict:
            raise BudgetError("Strict mode requires a budget-managed model adapter")
        guard({"messages": messages, "tools": tools})
    return llm.chat(messages, tools)
