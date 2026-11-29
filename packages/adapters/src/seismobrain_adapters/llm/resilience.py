"""
File: resilience.py
Description: Bounded retry and per-provider circuit breaker for LLM calls
Author: Sri Yanto Qodarbaskoro
Contact: sqodarbaskoro@gmail.com
LinkedIn: https://www.linkedin.com/in/sqodarbaskoro/
Website: https://www.seismopilot.com
Created: 2026-11-29
Modified: 2026-11-29
Version: 0.1.0
Copyright: © 2026 Sri Yanto Qodarbaskoro

Retry only on upstream failure types (rate limits, transient 5xx, network errors);
a closed -> open -> half-open breaker per provider. A provider that keeps failing is
skipped for `reset_seconds` instead of costing every chat turn a full timeout before
the next provider is tried.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

import httpx

T = TypeVar("T")

# Statuses worth another attempt: rate limiting and transient upstream failures.
# 4xx such as 400/401/403/404 are configuration errors that a retry cannot fix.
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_STATUS
    return isinstance(exc, httpx.TransportError | TimeoutError | ConnectionError)


class CircuitOpenError(RuntimeError):
    """The provider's breaker is open; the call was not attempted."""


@dataclass
class CircuitBreaker:
    """`failure_threshold` consecutive upstream failures open the breaker. After
    `reset_seconds` one trial call is let through (half-open): success closes it,
    failure re-opens it for another `reset_seconds`. Non-retryable errors (a bad
    request, a bad key) do not count — they say nothing about provider health."""

    failure_threshold: int = 3
    reset_seconds: float = 30.0
    clock: Callable[[], float] = time.monotonic
    _failures: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)
    _trial_in_flight: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state_locked()

    def _state_locked(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self.clock() - self._opened_at >= self.reset_seconds:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        with self._lock:
            state = self._state_locked()
            if state == "closed":
                return True
            if state == "half_open" and not self._trial_in_flight:
                self._trial_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._trial_in_flight = False

    def record_failure(self) -> None:
        with self._lock:
            self._trial_in_flight = False
            self._failures += 1
            if self._opened_at is not None or self._failures >= self.failure_threshold:
                self._opened_at = self.clock()

    def release_trial(self) -> None:
        """A half-open trial ended in a non-retryable error: let the next call try."""
        with self._lock:
            self._trial_in_flight = False

    def call(
        self,
        fn: Callable[[], T],
        *,
        attempts: int = 2,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> T:
        if not self.allow():
            raise CircuitOpenError("provider circuit is open")
        for attempt in range(1, attempts + 1):
            try:
                result = fn()
            except Exception as exc:
                if not is_retryable(exc):
                    self.release_trial()
                    raise
                if attempt == attempts:
                    self.record_failure()
                    raise
                sleep(backoff_seconds * (2 ** (attempt - 1)))
                continue
            self.record_success()
            return result
        raise AssertionError("unreachable")  # pragma: no cover


@dataclass
class BreakerRegistry:
    """One breaker per provider key, shared across requests in a process."""

    failure_threshold: int = 3
    reset_seconds: float = 30.0
    clock: Callable[[], float] = time.monotonic
    _breakers: dict[str, CircuitBreaker] = field(default_factory=dict, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def get(self, key: str) -> CircuitBreaker:
        with self._lock:
            breaker = self._breakers.get(key)
            if breaker is None:
                breaker = CircuitBreaker(
                    failure_threshold=self.failure_threshold,
                    reset_seconds=self.reset_seconds,
                    clock=self.clock,
                )
                self._breakers[key] = breaker
            return breaker

    def states(self) -> dict[str, str]:
        with self._lock:
            items = list(self._breakers.items())
        return {key: breaker.state for key, breaker in items}
