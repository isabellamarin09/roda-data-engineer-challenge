"""
API clients for external enrichment sources.

Improvements over v1:
  - Per-API rate limiting via RateLimiter (token-bucket style)
  - Retry with exponential backoff on transient failures
  - Circuit breaker: opens after 5 consecutive failures, resets after 60s
  - Graceful degradation: each client returns None on failure, never raises
  - Structured logging
"""
from __future__ import annotations

import time
from typing import Dict, Optional

import httpx

from src.common.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from src.common.config import cfg
from src.common.logger import get_logger

log = get_logger(__name__, service="enricher")

# One circuit breaker per external API
_nominatim_cb = CircuitBreaker(name="nominatim", failure_threshold=5, reset_timeout_s=60.0)
_open_meteo_cb = CircuitBreaker(name="open_meteo", failure_threshold=5, reset_timeout_s=60.0)


# ── Token-bucket rate limiter ────────────────────────────────────────────────

class RateLimiter:
    """
    Simple token-bucket: enforces a minimum interval between calls.
    Thread-safe for single-threaded async (GIL guarantees atomicity).
    """

    def __init__(self, min_interval_s: float):
        self.min_interval_s = min_interval_s
        self._last_call: float = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_call
        if elapsed < self.min_interval_s:
            time.sleep(self.min_interval_s - elapsed)
        self._last_call = time.monotonic()


# ── Retry helper ─────────────────────────────────────────────────────────────

def _with_retry(fn, max_retries: int = 3, backoff_base: float = 1.5):
    """Call fn(), retrying on httpx errors with exponential backoff."""
    for attempt in range(max_retries):
        try:
            return fn()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            if attempt == max_retries - 1:
                log.warning("API call failed after retries", error=str(exc), attempts=max_retries)
                return None
            delay = backoff_base ** (attempt + 1)
            log.warning("Transient API error — retrying", attempt=attempt + 1, delay_s=delay, error=str(exc))
            time.sleep(delay)
        except Exception as exc:
            log.warning("Unexpected API error", error=str(exc))
            return None
    return None


# ── Nominatim (geocoding) ────────────────────────────────────────────────────

class NominatimClient:
    """
    OpenStreetMap Nominatim — Usage Policy: max 1 req/sec, must send User-Agent.
    https://operations.osmfoundation.org/policies/nominatim/
    """

    def __init__(self, user_agent: str = "roda-data-eng/1.0 (contact@roda.com)"):
        self.base_url = "https://nominatim.openstreetmap.org/search"
        self.headers = {"User-Agent": user_agent}
        self._rate = RateLimiter(cfg.enricher.nominatim_sleep_s)
        self._timeout = cfg.enricher.api_timeout_s

    def geocode(self, query: str) -> Optional[Dict]:
        q = (query or "").strip()
        if not q:
            return None

        self._rate.wait()

        params = {
            "q": q,
            "format": "json",
            "addressdetails": 1,
            "limit": 1,
        }

        def _call():
            with httpx.Client(timeout=self._timeout, headers=self.headers) as client:
                r = client.get(self.base_url, params=params)
                if r.status_code == 429:
                    raise httpx.NetworkError("Rate limit hit (429)")
                if r.status_code != 200:
                    log.warning("Nominatim non-200", status=r.status_code)
                    return None
                data = r.json()
                if not data:
                    return None
                hit = data[0]
                lat = float(hit["lat"]) if hit.get("lat") else None
                lon = float(hit["lon"]) if hit.get("lon") else None
                addr = hit.get("address") or {}
                city = (
                    addr.get("city")
                    or addr.get("town")
                    or addr.get("village")
                    or addr.get("state")
                )
                neighborhood = addr.get("suburb") or addr.get("neighbourhood") or addr.get("quarter")
                return {"lat": lat, "lon": lon, "city": city, "neighborhood": neighborhood}

        try:
            result = _nominatim_cb.call(_with_retry)(_call, max_retries=cfg.enricher.api_max_retries)
        except CircuitBreakerOpen as exc:
            log.warning("Nominatim circuit open — skipping", retry_after=exc.retry_after)
            return None
        if result is None:
            log.warning("Nominatim geocoding failed — graceful degradation", query=query)
        return result


# ── Open-Meteo (weather) ─────────────────────────────────────────────────────

class OpenMeteoClient:
    """
    Open-Meteo — free, no API key, generous limits (~10k/day).
    https://open-meteo.com/en/terms
    """

    def __init__(self):
        self.base_url = "https://api.open-meteo.com/v1/forecast"
        self._rate = RateLimiter(cfg.enricher.open_meteo_sleep_s)
        self._timeout = cfg.enricher.api_timeout_s

    def weather_summary(self, lat: float, lon: float) -> Optional[Dict]:
        if lat is None or lon is None:
            return None

        self._rate.wait()

        params = {
            "latitude": lat,
            "longitude": lon,
            "daily": "temperature_2m_mean,precipitation_sum",
            "forecast_days": 7,
            "timezone": "UTC",
        }

        def _call():
            with httpx.Client(timeout=self._timeout) as client:
                r = client.get(self.base_url, params=params)
                if r.status_code == 429:
                    raise httpx.NetworkError("Rate limit hit (429)")
                if r.status_code != 200:
                    log.warning("Open-Meteo non-200", status=r.status_code)
                    return None
                data = r.json() or {}
                daily = data.get("daily") or {}
                temps = daily.get("temperature_2m_mean") or []
                rain = daily.get("precipitation_sum") or []
                if not temps and not rain:
                    return None
                t_avg = sum(temps) / len(temps) if temps else None
                r_sum = sum(rain) if rain else None
                return {"temperature_avg": t_avg, "rainfall_mm": r_sum}

        try:
            result = _open_meteo_cb.call(_with_retry)(_call, max_retries=cfg.enricher.api_max_retries)
        except CircuitBreakerOpen as exc:
            log.warning("Open-Meteo circuit open — skipping", retry_after=exc.retry_after)
            return None
        if result is None:
            log.warning(
                "Open-Meteo weather failed — graceful degradation",
                lat=lat,
                lon=lon,
            )
        return result
