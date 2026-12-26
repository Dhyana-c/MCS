"""Final-payload admission control shared by agent and graph calls."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock


class BudgetError(ValueError):
    """Do not retry the same payload."""


class TooLarge(BudgetError):
    pass


@dataclass(frozen=True)
class RequestBudget:
    window: int = 50000
    output: int = 4096
    margin: int = 1024
    total: int = 262144
    strict: bool = True
    counter: Callable[[dict], int] | None = None
    working: int = 50000

    def __post_init__(self):
        if min(self.window, self.output, self.total) <= 0 or self.margin < 0:
            raise ValueError("Invalid request limits")
        if min(self.window, self.working) <= self.output + self.margin:
            raise ValueError("No room for input")

    @property
    def neighborhood_bytes(self):
        """Planning target only. Reserve half the input for question, instructions and tools."""
        return (self.window - self.output - self.margin) // 2

    def cost(self, payload: dict) -> int:
        if self.counter is None:
            if self.strict:
                raise BudgetError("Strict mode requires a trusted full-request token counter")
            # Approximation for local trials. No provider-independent token guarantee.
            count = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        else:
            try:
                count = self.counter(payload)
            except Exception as exc:
                raise BudgetError("Request token counting failed") from exc
            if type(count) is not int or count <= 0:
                raise BudgetError("Invalid request token count")
        window = self.window
        if "options" in payload:
            window = min(window, payload["options"].get("num_ctx", window))
        if count + self.output + self.margin > window:
            raise TooLarge("Request exceeds model context window")
        return count + self.output


@dataclass
class Ledger:
    config: RequestBudget
    spent: int = 0
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def check(self, payload: dict, *, charge: bool = False) -> int:
        cost = self.config.cost(payload)
        working = _working.get()
        if working and cost + self.config.margin > min(self.config.working, working):
            raise TooLarge("Request exceeds working context budget")
        with self.lock:
            if self.spent + cost > self.config.total:
                raise TooLarge("Query cumulative budget exhausted")
            if charge:
                self.spent += cost
        return cost


_working = ContextVar("mcs_working", default=0)


@contextmanager
def working_scope(enabled=True, limit=None):
    token = _working.set((limit or 2**63) if enabled else 0)
    try:
        yield
    finally:
        _working.reset(token)


_current: ContextVar[Ledger | None] = ContextVar("mcs_budget", default=None)


@contextmanager
def request_scope(config: RequestBudget):
    existing = _current.get()
    if existing is not None:
        if existing.config != config:
            raise BudgetError("Cannot change request limits inside an active query")
        yield existing
        return
    ledger = Ledger(config)
    token = _current.set(ledger)
    try:
        yield ledger
    finally:
        _current.reset(token)


def guard(payload: dict) -> int:
    """Called at the SDK boundary, after model-specific request formatting."""
    ledger = _current.get()
    if ledger is None:
        return 0
    return ledger.check(formatted_payload(payload, ledger.config), charge=True)


def formatted_payload(payload: dict, config: RequestBudget) -> dict:
    """Set the SDK output limit and preview the same merged body used for admission."""
    if "options" in payload:
        payload["options"]["num_predict"] = config.output
    else:
        payload["max_tokens"] = config.output
    # OpenAI SDK merges extra_body into the serialized top-level JSON.
    if "extra_body" in payload:
        payload = dict(payload)
        payload.update(payload.pop("extra_body"))
    return payload


def settle(reserved: int, prompt: int | None, completion: int | None) -> None:
    """Reconcile the task cap. Only the next payload counts against its own window."""
    ledger = _current.get()
    if not reserved or ledger is None:
        return
    if type(prompt) is int and prompt > 0 and type(completion) is int and completion >= 0:
        with ledger.lock:
            ledger.spent += prompt + completion - reserved


def release(reserved: int) -> None:
    """Give back a reservation when the call it guarded returned no response at all.

    A response without usage keeps its reservation (``settle``); only a call that
    raised before producing one is released, so transient endpoint failures do not
    drain the task cap.
    """
    ledger = _current.get()
    if not reserved or ledger is None:
        return
    with ledger.lock:
        ledger.spent = max(0, ledger.spent - reserved)
