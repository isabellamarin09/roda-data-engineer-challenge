"""Unit tests for src/common/circuit_breaker.py"""
import time
from unittest.mock import MagicMock, patch

import pytest

from src.common.circuit_breaker import CircuitBreaker, CircuitBreakerOpen, State


class TestCircuitBreakerClosed:
    def test_starts_closed(self):
        cb = CircuitBreaker("test")
        assert cb.state == State.CLOSED
        assert not cb.is_open

    def test_successful_call_stays_closed(self):
        cb = CircuitBreaker("test")

        @cb.call
        def always_ok():
            return 42

        assert always_ok() == 42
        assert cb.state == State.CLOSED

    def test_failure_below_threshold_stays_closed(self):
        cb = CircuitBreaker("test", failure_threshold=3)

        @cb.call
        def fails():
            raise ValueError("boom")

        for _ in range(2):
            with pytest.raises(ValueError):
                fails()
        assert cb.state == State.CLOSED

    def test_failure_at_threshold_opens_circuit(self):
        cb = CircuitBreaker("test", failure_threshold=3)

        @cb.call
        def fails():
            raise ValueError("boom")

        for _ in range(3):
            with pytest.raises(ValueError):
                fails()
        assert cb.state == State.OPEN
        assert cb.is_open


class TestCircuitBreakerOpen:
    def test_open_circuit_raises_circuit_breaker_open(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout_s=60)

        @cb.call
        def fails():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            fails()

        assert cb.is_open
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            fails()
        assert "test" in str(exc_info.value)

    def test_circuit_breaker_open_has_retry_after(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout_s=30)

        @cb.call
        def fails():
            raise RuntimeError("fail")

        with pytest.raises(RuntimeError):
            fails()

        try:
            fails()
        except CircuitBreakerOpen as exc:
            assert exc.retry_after > 0
            assert exc.retry_after <= 30

    def test_context_manager_opens_on_failure(self):
        cb = CircuitBreaker("test", failure_threshold=1)
        with pytest.raises(RuntimeError):
            with cb:
                raise RuntimeError("fail")
        assert cb.is_open

    def test_context_manager_blocked_when_open(self):
        cb = CircuitBreaker("test", failure_threshold=1)
        with pytest.raises(RuntimeError):
            with cb:
                raise RuntimeError("fail")
        with pytest.raises(CircuitBreakerOpen):
            with cb:
                pass


class TestCircuitBreakerHalfOpen:
    def test_transitions_to_half_open_after_timeout(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout_s=0.05)

        @cb.call
        def fails():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            fails()

        assert cb.is_open
        time.sleep(0.1)
        assert cb.state == State.HALF_OPEN

    def test_successful_test_call_closes_circuit(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout_s=0.05)

        @cb.call
        def fails():
            raise ValueError("boom")

        @cb.call
        def succeeds():
            return "ok"

        with pytest.raises(ValueError):
            fails()

        time.sleep(0.1)
        result = succeeds()
        assert result == "ok"
        assert cb.state == State.CLOSED

    def test_failed_test_call_reopens_circuit(self):
        cb = CircuitBreaker("test", failure_threshold=1, reset_timeout_s=0.05)

        @cb.call
        def fails():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            fails()

        time.sleep(0.1)
        assert cb.state == State.HALF_OPEN

        with pytest.raises(ValueError):
            fails()

        assert cb.state == State.OPEN


class TestCircuitBreakerReset:
    def test_manual_reset_closes_open_circuit(self):
        cb = CircuitBreaker("test", failure_threshold=1)

        @cb.call
        def fails():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            fails()

        assert cb.is_open
        cb.reset()
        assert cb.state == State.CLOSED

    def test_stats_returns_correct_info(self):
        cb = CircuitBreaker("my_api", failure_threshold=3)
        stats = cb.stats()
        assert stats["name"] == "my_api"
        assert stats["state"] == "closed"
        assert stats["failure_count"] == 0
