"""
Integration tests for the pipeline.

These tests run against a real PostgreSQL instance (via docker-compose).
They are skipped automatically if the DB is not reachable.

Run with:  pytest tests/integration/ -v
"""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── DB availability check ────────────────────────────────────────────────────

def _db_available() -> bool:
    try:
        from src.common.db import get_conn
        conn = get_conn()
        conn.close()
        return True
    except Exception:
        return False


requires_db = pytest.mark.skipif(
    not _db_available(),
    reason="PostgreSQL not available — start with: docker compose up -d postgres",
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_jsonl(rows, tmp_path, name="test.jsonl") -> str:
    p = tmp_path / name
    with open(p, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    return str(p)


def _sample_scored_rows(n=5):
    rows = []
    for i in range(n):
        rows.append({
            "external_id": f"integration:test/MCO-{9000 + i}",
            "source": "mercadolibre",
            "title": f"Integration E-bike {i}",
            "price": float(1000000 * (i + 1)),
            "vehicle_type": "e-bike",
            "location_raw": "Chapinero/Bogotá",
            "lat": 4.6351,
            "lon": -74.0703,
            "city": "Bogotá",
            "neighborhood": "Chapinero",
            "temperature_avg": 14.5,
            "rainfall_mm": float(i * 2),
            "demand_score": None,
            "competitiveness_score": float(80 - i * 10),
            "opportunity_flag": i == 0,
            "extraction_date": datetime.now(timezone.utc).isoformat(),
            "enrichment_date": datetime.now(timezone.utc).isoformat(),
        })
    return rows


# ── Tests ─────────────────────────────────────────────────────────────────────

@requires_db
class TestLoadToPostgres:
    def test_load_rows_and_verify_in_db(self, tmp_path):
        from src.common.db import get_conn
        from src.extractor.load_to_postgres import main as load_main

        rows = _sample_scored_rows(3)
        jsonl_path = _make_jsonl(rows, tmp_path, "scored_integ.jsonl")

        load_main(jsonl_path)

        conn = get_conn()
        with conn.cursor() as cur:
            eids = [r["external_id"] for r in rows]
            cur.execute(
                "SELECT COUNT(*) FROM market_data WHERE external_id = ANY(%s)",
                (eids,),
            )
            count = cur.fetchone()[0]
        conn.close()

        assert count == 3

    def test_idempotent_load(self, tmp_path):
        """Loading the same file twice should not duplicate rows."""
        from src.common.db import get_conn
        from src.extractor.load_to_postgres import main as load_main

        rows = _sample_scored_rows(2)
        jsonl_path = _make_jsonl(rows, tmp_path, "scored_idempotent.jsonl")

        load_main(jsonl_path)
        load_main(jsonl_path)

        conn = get_conn()
        with conn.cursor() as cur:
            eids = [r["external_id"] for r in rows]
            cur.execute(
                "SELECT COUNT(*) FROM market_data WHERE external_id = ANY(%s)",
                (eids,),
            )
            count = cur.fetchone()[0]
        conn.close()

        assert count == 2  # Not 4


@requires_db
class TestSyncBidirectional:
    def test_sync_runs_without_error(self):
        from src.syncer.run_syncer import sync_bidirectional
        # Should complete without raising
        sync_bidirectional()

    def test_sync_creates_sync_state_entry(self):
        from src.common.db import get_conn
        from src.syncer.run_syncer import sync_bidirectional

        sync_bidirectional()

        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM sync_state WHERE source = 'bidirectional'",
            )
            count = cur.fetchone()[0]
        conn.close()

        assert count >= 1

    def test_pipeline_logs_written(self):
        from src.common.db import get_conn
        from src.syncer.run_syncer import sync_bidirectional

        sync_bidirectional()

        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM pipeline_logs WHERE service = 'syncer'",
            )
            count = cur.fetchone()[0]
        conn.close()

        assert count >= 1


@requires_db
class TestEnricherFile:
    def test_enrich_file_produces_output(self, tmp_path):
        from src.enricher.run_enricher import enrich_file
        from src.enricher.cache_manager import JsonCache

        rows = [
            {
                "external_id": "integ:enrich:1",
                "source": "mercadolibre",
                "title": "Bike",
                "price": 2000000.0,
                "location_raw": "Chapinero/Bogotá",
                "url": None,
            }
        ]
        input_path = _make_jsonl(rows, tmp_path, "input.jsonl")
        output_path = str(tmp_path / "output.jsonl")

        # Mock the geo/weather APIs to avoid real HTTP calls
        mock_geo = MagicMock()
        mock_geo.geocode.return_value = {
            "lat": 4.6351, "lon": -74.0703,
            "city": "Bogotá", "neighborhood": "Chapinero"
        }
        mock_weather = MagicMock()
        mock_weather.weather_summary.return_value = {
            "temperature_avg": 14.5, "rainfall_mm": 5.0
        }

        with patch("src.enricher.transformer.NominatimClient", return_value=mock_geo), \
             patch("src.enricher.transformer.OpenMeteoClient", return_value=mock_weather):
            total, failed = enrich_file(input_path, output_path)

        assert total == 1
        assert failed == 0

        with open(output_path) as f:
            result = json.loads(f.readline())

        assert result["city"] == "Bogotá"
        assert result["temperature_avg"] == 14.5
