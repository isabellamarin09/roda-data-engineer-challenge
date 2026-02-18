"""
Shared pytest fixtures.
"""
import json
import os
import tempfile
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest


# ── Sample data fixtures ──────────────────────────────────────────────────────

@pytest.fixture
def sample_scraped_row() -> Dict[str, Any]:
    return {
        "external_id": "mercadolibre:articulo.mercadolibre.com.co/MCO-12345",
        "source": "mercadolibre",
        "title": "Bicicleta Eléctrica Test 500W",
        "price": 2999900.0,
        "vehicle_type": "e-bike",
        "location_raw": "Chapinero/Bogotá",
        "url": "https://articulo.mercadolibre.com.co/MCO-12345",
        "extraction_date": "2026-02-18T04:00:00+00:00",
    }


@pytest.fixture
def sample_enriched_row(sample_scraped_row) -> Dict[str, Any]:
    row = dict(sample_scraped_row)
    row.update({
        "lat": 4.6351,
        "lon": -74.0703,
        "city": "Bogotá",
        "neighborhood": "Chapinero",
        "temperature_avg": 14.5,
        "rainfall_mm": 8.2,
        "enrichment_date": "2026-02-18T05:00:00+00:00",
    })
    return row


@pytest.fixture
def sample_rows(sample_scraped_row) -> List[Dict[str, Any]]:
    """Return a list of 5 scraped rows with varying prices."""
    prices = [1500000, 2000000, 2999900, 3500000, 5000000]
    rows = []
    for i, price in enumerate(prices):
        row = dict(sample_scraped_row)
        row["external_id"] = f"mercadolibre:test/MCO-{10000 + i}"
        row["price"] = float(price)
        row["title"] = f"E-bike Test Model {i}"
        rows.append(row)
    return rows


# ── Temporary file fixtures ───────────────────────────────────────────────────

@pytest.fixture
def tmp_jsonl(tmp_path, sample_rows):
    """Write sample_rows to a temp JSONL file and return its path."""
    p = tmp_path / "scraped.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for row in sample_rows:
            f.write(json.dumps(row) + "\n")
    return str(p)


@pytest.fixture
def tmp_cache(tmp_path):
    """Return path to a temp cache file."""
    return str(tmp_path / "test_cache.json")


# ── DB mock ───────────────────────────────────────────────────────────────────

@pytest.fixture
def mock_conn():
    """Return a mock psycopg2 connection."""
    conn = MagicMock()
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor
    return conn
