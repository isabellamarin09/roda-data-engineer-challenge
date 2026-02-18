"""
Location enrichment logic: geocoding + weather.
Uses NominatimClient and OpenMeteoClient with cache-first strategy.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Dict, Optional

import requests

from src.common.logger import get_logger
from src.enricher.api_clients import NominatimClient, OpenMeteoClient
from src.enricher.cache_manager import JsonCache

log = get_logger(__name__, service="enricher")


def extract_location_from_url(url: str) -> Optional[str]:
    """
    Extract location string from MercadoLibre listing page HTML.
    Looks for shipping_promise.destination in the page source.
    Returns a string like 'Antonio Nariño/Bogotá' or None.
    """
    if not url:
        return None

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "es-CO,es;q=0.9",
    }

    try:
        r = requests.get(url, headers=headers, timeout=20)
        if r.status_code != 200:
            return None

        html = r.text
        m = re.search(
            r'"shipping_promise"\s*:\s*\{[^{}]*"destination"\s*:\s*"([^"]+)"',
            html,
        )
        if not m:
            return None

        loc = m.group(1).strip().replace("\\u002F", "/")
        return loc or None

    except Exception as exc:
        log.debug("extract_location_from_url failed", url=url[:80], error=str(exc))
        return None


class Enricher:
    """
    Orchestrates geo + weather enrichment with cache-first strategy.
    Gracefully degrades: if geo fails, returns {}; if weather fails, returns geo only.
    """

    def __init__(self, geocode_cache: JsonCache):
        self.cache = geocode_cache
        self.geo = NominatimClient()
        self.weather = OpenMeteoClient()

    def enrich_location(self, location_raw: Optional[str]) -> Dict:
        """
        Returns enriched fields dict or {} if enrichment is not possible.
        Result is cached by normalized location key.
        """
        key = (location_raw or "").strip().lower()
        if not key:
            return {}

        cached = self.cache.get(key)
        if cached is not None:
            log.debug("Cache hit", key=key[:60])
            return cached

        # Geo enrichment (required)
        geo = self.geo.geocode(location_raw)
        if not geo or geo.get("lat") is None or geo.get("lon") is None:
            log.debug("Geocoding returned no result", location=location_raw)
            self.cache.set(key, {})
            return {}

        # Weather enrichment (optional — graceful degradation)
        weather = self.weather.weather_summary(geo["lat"], geo["lon"])
        if weather is None:
            log.debug("Weather unavailable — continuing without it", location=location_raw)

        result = {**geo, **(weather or {})}
        self.cache.set(key, result)
        return result

    def enrich_row(self, row: Dict) -> Dict:
        """
        Enrich a full scraped record in-place.
        Falls back to URL-based location extraction when location_raw is empty.
        """
        location_raw = row.get("location_raw")
        url = row.get("url")

        if not location_raw and url:
            location_raw = extract_location_from_url(url)
            if location_raw:
                row["location_raw"] = location_raw

        extra = self.enrich_location(location_raw)
        if extra:
            row.update(extra)
            row["enrichment_date"] = datetime.now(timezone.utc).isoformat()

        return row
