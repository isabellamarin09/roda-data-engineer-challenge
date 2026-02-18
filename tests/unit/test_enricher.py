"""Unit tests for enricher components."""
import json
import time
from unittest.mock import MagicMock, patch

import pytest

from src.enricher.cache_manager import JsonCache
from src.enricher.scorer import score_rows, _percentile_rank
from src.enricher.transformer import Enricher


# ── JsonCache ─────────────────────────────────────────────────────────────────

class TestJsonCache:
    def test_set_and_get(self, tmp_cache):
        cache = JsonCache(tmp_cache, ttl_s=3600)
        cache.set("key1", {"lat": 4.6, "lon": -74.0})
        result = cache.get("key1")
        assert result == {"lat": 4.6, "lon": -74.0}

    def test_miss_returns_none(self, tmp_cache):
        cache = JsonCache(tmp_cache, ttl_s=3600)
        assert cache.get("nonexistent") is None

    def test_persistence_across_instances(self, tmp_cache):
        cache1 = JsonCache(tmp_cache, ttl_s=3600)
        cache1.set("city", "Bogotá")

        cache2 = JsonCache(tmp_cache, ttl_s=3600)
        assert cache2.get("city") == "Bogotá"

    def test_ttl_expiry(self, tmp_cache):
        cache = JsonCache(tmp_cache, ttl_s=0)  # Expire immediately
        cache.set("expired_key", "value")
        time.sleep(0.01)
        assert cache.get("expired_key") is None

    def test_hit_rate_tracking(self, tmp_cache):
        cache = JsonCache(tmp_cache, ttl_s=3600)
        cache.set("k", "v")
        cache.get("k")      # hit
        cache.get("miss")   # miss
        assert cache.hits == 1
        assert cache.misses == 1
        assert cache.hit_rate == 0.5

    def test_stats_structure(self, tmp_cache):
        cache = JsonCache(tmp_cache, ttl_s=3600)
        stats = cache.stats()
        assert "hits" in stats
        assert "misses" in stats
        assert "hit_rate" in stats
        assert "total_entries" in stats

    def test_write_through_saves_to_disk(self, tmp_cache):
        """set() must persist without calling save() explicitly."""
        cache = JsonCache(tmp_cache, ttl_s=3600)
        cache.set("persisted", True)

        # Check the file was written
        import os
        assert os.path.exists(tmp_cache)
        with open(tmp_cache) as f:
            data = json.load(f)
        assert "persisted" in data


# ── Scorer ────────────────────────────────────────────────────────────────────

class TestScorer:
    def test_percentile_rank_lowest(self):
        arr = [1, 2, 3, 4, 5]
        assert _percentile_rank(0, arr) == 0.0

    def test_percentile_rank_highest(self):
        arr = [1, 2, 3, 4, 5]
        assert _percentile_rank(5, arr) == 1.0

    def test_score_rows_assigns_competitiveness(self, sample_rows):
        scored = score_rows(list(sample_rows))
        for row in scored:
            assert "competitiveness_score" in row
            assert row["competitiveness_score"] is not None

    def test_cheapest_item_highest_competitiveness(self, sample_rows):
        scored = score_rows(list(sample_rows))
        sorted_by_price = sorted(scored, key=lambda r: r["price"])
        cheapest = sorted_by_price[0]
        most_expensive = sorted_by_price[-1]
        assert cheapest["competitiveness_score"] >= most_expensive["competitiveness_score"]

    def test_opportunity_flag_requires_multiple_conditions(self, sample_rows):
        # Add geo/weather data to all rows
        for row in sample_rows:
            row["rainfall_mm"] = 5.0
            row["city"] = "Bogotá"
        scored = score_rows(list(sample_rows))
        # At least some rows should have opportunity_flag set
        assert all("opportunity_flag" in row for row in scored)

    def test_no_price_rows_handled_gracefully(self):
        rows = [
            {"external_id": "a", "source": "ml", "title": "t", "price": None},
            {"external_id": "b", "source": "ml", "title": "t2", "price": 1000.0},
        ]
        scored = score_rows(rows)
        assert scored[0]["competitiveness_score"] is None
        assert scored[1]["competitiveness_score"] is not None

    def test_empty_rows_list(self):
        result = score_rows([])
        assert result == []


# ── Enricher transformer ──────────────────────────────────────────────────────

class TestEnricher:
    def _make_enricher(self, tmp_cache, geo_return=None, weather_return=None):
        cache = JsonCache(tmp_cache, ttl_s=3600)
        enricher = Enricher(geocode_cache=cache)
        enricher.geo = MagicMock()
        enricher.geo.geocode.return_value = geo_return or {
            "lat": 4.6351, "lon": -74.0703, "city": "Bogotá", "neighborhood": "Chapinero"
        }
        enricher.weather = MagicMock()
        enricher.weather.weather_summary.return_value = weather_return or {
            "temperature_avg": 14.5, "rainfall_mm": 8.0
        }
        return enricher, cache

    def test_enrich_location_returns_geo_and_weather(self, tmp_cache):
        enricher, _ = self._make_enricher(tmp_cache)
        result = enricher.enrich_location("Chapinero, Bogotá, Colombia")
        assert result["lat"] == 4.6351
        assert result["city"] == "Bogotá"
        assert result["temperature_avg"] == 14.5

    def test_enrich_location_uses_cache_on_second_call(self, tmp_cache):
        enricher, cache = self._make_enricher(tmp_cache)
        enricher.enrich_location("Chapinero, Bogotá, Colombia")
        enricher.enrich_location("Chapinero, Bogotá, Colombia")
        # Nominatim should only be called once
        assert enricher.geo.geocode.call_count == 1

    def test_enrich_location_graceful_degradation_on_geo_fail(self, tmp_cache):
        enricher, _ = self._make_enricher(tmp_cache, geo_return=None)
        enricher.geo.geocode.return_value = None
        result = enricher.enrich_location("Unknown Place, Colombia")
        assert result == {}

    def test_enrich_location_graceful_degradation_on_weather_fail(self, tmp_cache):
        enricher, _ = self._make_enricher(tmp_cache, weather_return=None)
        enricher.weather.weather_summary.return_value = None
        result = enricher.enrich_location("Bogotá, Colombia")
        # Should still return geo data
        assert result.get("lat") == 4.6351
        assert "temperature_avg" not in result or result.get("temperature_avg") is None

    def test_enrich_location_empty_string_returns_empty(self, tmp_cache):
        enricher, _ = self._make_enricher(tmp_cache)
        result = enricher.enrich_location("")
        assert result == {}
        enricher.geo.geocode.assert_not_called()

    def test_enrich_row_updates_record(self, tmp_cache, sample_scraped_row):
        enricher, _ = self._make_enricher(tmp_cache)
        result = enricher.enrich_row(sample_scraped_row)
        assert "lat" in result
        assert "enrichment_date" in result
