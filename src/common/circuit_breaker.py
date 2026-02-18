"""
Simple circuit breaker for external API calls.

States:
  CLOSED  — normal operation, calls pass through
  OPEN    — too many failures, calls blocked for reset_timeout_s
  HALF_OPEN — one test call allowed after reset_timeout_s; success → CLOSED, fail → OPEN

Usage:
    cb = CircuitBreaker(name="nominatim", failure_threshold=5, reset_timeout_s=60)

    @cb.call
    def geocode(location):
        return nominatim_client.geocode(location)

    # Or explicitly:
    with cb:
        result = nominatim_client.geocode(location)
"""
from __future__ import annotations

import threading
import time
from enum import Enum
from typing import Any, Callable, Optional


class State(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerOpen(Exception):
    """Raised when the circuit is open and calls are blocked."""
    def __init__(self, name: str, retry_after: float):
        self.name = name
        self.retry_after = retry_after
        super().__init__(
            f"Circuit '{name}' is OPEN — retry after {retry_after:.1f}s"
        )


class CircuitBreaker:
    """
    Thread-safe circuit breaker.

    Parameters
    ----------
    name : str
        Identifier used in logs and exceptions.
    failure_threshold : int
        Number of consecutive failures before opening the circuit (default 5).
    reset_timeout_s : float
        Seconds to wait in OPEN state before attempting a test call (default 60).
    success_threshold : int
        Consecutive successes in HALF_OPEN required to close the circuit (default 1).
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        reset_timeout_s: float = 60.0,
        success_threshold: int = 1,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout_s = reset_timeout_s
        self.success_threshold = success_threshold

        self._state = State.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._opened_at: Optional[float] = None
        self._lock = threading.Lock()

    # ── Public interface ───────────────────────────────────────────────────────

    @property
    def state(self) -> State:
        with self._lock:
            return self._current_state()

    @property
    def is_open(self) -> bool:
        return self.state == State.OPEN

    def call(self, fn: Callable) -> Callable:
        """Decorator: wrap a function with circuit breaker protection."""
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return self._execute(fn, *args, **kwargs)
        wrapper.__name__ = fn.__name__
        return wrapper

    def __enter__(self) -> "CircuitBreaker":
        with self._lock:
            state = self._current_state()
            if state == State.OPEN:
                raise CircuitBreakerOpen(
                    self.name,
                    retry_after=self.reset_timeout_s - (time.monotonic() - self._opened_at),
                )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        if exc_type is not None and not issubclass(exc_type, CircuitBreakerOpen):
            self._on_failure()
            return False  # re-raise
        if exc_type is None:
            self._on_success()
        return False

    def reset(self) -> None:
        """Manually reset to CLOSED state (useful in tests)."""
        with self._lock:
            self._state = State.CLOSED
            self._failure_count = 0
            self._success_count = 0
            self._opened_at = None

    def stats(self) -> dict:
        with self._lock:
            return {
                "name": self.name,
                "state": self._current_state().value,
                "failure_count": self._failure_count,
                "success_count": self._success_count,
                "opened_at": self._opened_at,
            }

    # ── Internal ───────────────────────────────────────────────────────────────

    def _current_state(self) -> State:
        """Compute effective state (handles OPEN → HALF_OPEN transition)."""
        if self._state == State.OPEN:
            elapsed = time.monotonic() - (self._opened_at or 0)
            if elapsed >= self.reset_timeout_s:
                self._state = State.HALF_OPEN
                self._success_count = 0
        return self._state

    def _execute(self, fn: Callable, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            state = self._current_state()
            if state == State.OPEN:
                raise CircuitBreakerOpen(
                    self.name,
                    retry_after=self.reset_timeout_s - (time.monotonic() - self._opened_at),
                )
        try:
            result = fn(*args, **kwargs)
            self._on_success()
            return result
        except CircuitBreakerOpen:
            raise
        except Exception:
            self._on_failure()
            raise

    def _on_success(self) -> None:
        with self._lock:
            if self._state == State.HALF_OPEN:
                self._success_count += 1
                if self._success_count >= self.success_threshold:
                    self._state = State.CLOSED
                    self._failure_count = 0
                    self._success_count = 0
                    self._opened_at = None
            elif self._state == State.CLOSED:
                self._failure_count = 0

    def _on_failure(self) -> None:
        with self._lock:
            if self._state == State.HALF_OPEN:
                # Failed test call — back to OPEN
                self._state = State.OPEN
                self._opened_at = time.monotonic()
                self._success_count = 0
            elif self._state == State.CLOSED:
                self._failure_count += 1
                if self._failure_count >= self.failure_threshold:
                    self._state = State.OPEN
                    self._opened_at = time.monotonic()
