"""Unit tests for enricher API clients."""
import time
from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.enricher.api_clients import NominatimClient, OpenMeteoClient, RateLimiter, _with_retry


class TestRateLimiter:
    def test_enforces_minimum_interval(self):
        limiter = RateLimiter(min_interval_s=0.1)
        limiter.wait()
        t0 = time.monotonic()
        limiter.wait()
        elapsed = time.monotonic() - t0
        assert elapsed >= 0.09  # Allow small timing jitter

    def test_no_sleep_when_interval_elapsed(self):
        limiter = RateLimiter(min_interval_s=0.01)
        limiter.wait()
        time.sleep(0.05)
        # Should not sleep because enough time has passed
        t0 = time.monotonic()
        limiter.wait()
        assert time.monotonic() - t0 < 0.05


class TestWithRetry:
    def test_returns_on_success(self):
        fn = MagicMock(return_value={"lat": 1.0})
        result = _with_retry(fn, max_retries=3)
        assert result == {"lat": 1.0}
        assert fn.call_count == 1

    def test_retries_on_network_error(self):
        fn = MagicMock(side_effect=[httpx.NetworkError("err"), {"data": "ok"}])
        result = _with_retry(fn, max_retries=3, backoff_base=0.01)
        assert result == {"data": "ok"}
        assert fn.call_count == 2

    def test_returns_none_after_all_retries(self):
        fn = MagicMock(side_effect=httpx.TimeoutException("timeout"))
        result = _with_retry(fn, max_retries=3, backoff_base=0.01)
        assert result is None
        assert fn.call_count == 3

    def test_returns_none_on_unexpected_exception(self):
        fn = MagicMock(side_effect=ValueError("unexpected"))
        result = _with_retry(fn, max_retries=3)
        assert result is None


class TestNominatimClient:
    def _mock_response(self, json_data, status=200):
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = json_data
        return resp

    def test_geocode_success(self):
        client = NominatimClient()
        client._rate = MagicMock()
        client._rate.wait = MagicMock()

        mock_data = [{
            "lat": "4.6351",
            "lon": "-74.0703",
            "address": {"city": "Bogotá", "suburb": "Chapinero"},
        }]

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.get.return_value = self._mock_response(mock_data)
            mock_client_cls.return_value = mock_client

            result = client.geocode("Chapinero, Bogotá, Colombia")

        assert result is not None
        assert result["lat"] == 4.6351
        assert result["city"] == "Bogotá"

    def test_geocode_empty_query_returns_none(self):
        client = NominatimClient()
        assert client.geocode("") is None
        assert client.geocode(None) is None

    def test_geocode_non_200_returns_none(self):
        client = NominatimClient()
        client._rate = MagicMock()
        client._rate.wait = MagicMock()

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.get.return_value = self._mock_response([], status=503)
            mock_client_cls.return_value = mock_client

            result = client.geocode("Somewhere")
        assert result is None

    def test_geocode_empty_result_returns_none(self):
        client = NominatimClient()
        client._rate = MagicMock()
        client._rate.wait = MagicMock()

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.get.return_value = self._mock_response([])
            mock_client_cls.return_value = mock_client

            result = client.geocode("Unknown Place")
        assert result is None


class TestOpenMeteoClient:
    def _mock_response(self, json_data, status=200):
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = json_data
        return resp

    def test_weather_summary_success(self):
        client = OpenMeteoClient()
        client._rate = MagicMock()
        client._rate.wait = MagicMock()

        mock_data = {
            "daily": {
                "temperature_2m_mean": [14.0, 15.0, 13.0],
                "precipitation_sum": [2.0, 0.0, 5.0],
            }
        }

        with patch("httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.get.return_value = self._mock_response(mock_data)
            mock_client_cls.return_value = mock_client

            result = client.weather_summary(4.6, -74.0)

        assert result is not None
        assert result["temperature_avg"] == pytest.approx(14.0)
        assert result["rainfall_mm"] == 7.0

    def test_weather_none_lat_returns_none(self):
        client = OpenMeteoClient()
        assert client.weather_summary(None, -74.0) is None
        assert client.weather_summary(4.6, None) is None
