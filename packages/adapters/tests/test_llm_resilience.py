"""
File: test_llm_resilience.py
Description: Bounded retry and circuit breaker for LLM provider calls
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro
"""

from __future__ import annotations

import httpx
import pytest

from seismobrain_adapters.llm.resilience import (
    BreakerRegistry,
    CircuitBreaker,
    CircuitOpenError,
    is_retryable,
)


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://llm.example/v1/chat/completions")
    return httpx.HTTPStatusError(
        "boom", request=request, response=httpx.Response(code, request=request)
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_retryable_classification() -> None:
    assert is_retryable(_status_error(429))
    assert is_retryable(_status_error(503))
    assert is_retryable(httpx.ConnectTimeout("slow"))
    assert not is_retryable(_status_error(401))
    assert not is_retryable(_status_error(400))
    assert not is_retryable(KeyError("choices"))


def test_transient_error_is_retried_once_with_backoff() -> None:
    sleeps: list[float] = []
    calls = iter([_status_error(429), "ok"])

    def flaky() -> str:
        item = next(calls)
        if isinstance(item, Exception):
            raise item
        return item

    breaker = CircuitBreaker()
    assert breaker.call(flaky, sleep=sleeps.append) == "ok"
    assert sleeps == [0.5]
    assert breaker.state == "closed"


def test_non_retryable_error_is_raised_immediately_and_not_counted() -> None:
    attempts = 0

    def bad_key() -> str:
        nonlocal attempts
        attempts += 1
        raise _status_error(401)

    breaker = CircuitBreaker(failure_threshold=1)
    with pytest.raises(httpx.HTTPStatusError):
        breaker.call(bad_key, sleep=lambda _s: None)
    assert attempts == 1
    assert breaker.state == "closed"


def test_breaker_opens_then_half_opens_after_reset() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=30, clock=clock)

    def down() -> str:
        raise httpx.ConnectError("refused")

    for _ in range(2):
        with pytest.raises(httpx.ConnectError):
            breaker.call(down, attempts=1)
    assert breaker.state == "open"
    with pytest.raises(CircuitOpenError):
        breaker.call(lambda: "never called")

    clock.now = 31
    assert breaker.state == "half_open"
    # One trial is let through; while it is in flight others are refused.
    assert breaker.allow()
    assert not breaker.allow()
    breaker.record_failure()
    assert breaker.state == "open"

    clock.now = 62
    assert breaker.call(lambda: "recovered") == "recovered"
    assert breaker.state == "closed"


def test_registry_shares_one_breaker_per_key() -> None:
    registry = BreakerRegistry()
    assert registry.get("p1:model") is registry.get("p1:model")
    assert registry.get("p1:model") is not registry.get("p2:model")
    assert registry.states() == {"p1:model": "closed", "p2:model": "closed"}
