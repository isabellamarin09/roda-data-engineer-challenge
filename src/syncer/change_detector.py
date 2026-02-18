"""
Change detection: fetches records modified since the last sync timestamp.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

from src.common.logger import get_logger

log = get_logger(__name__, service="syncer")

COLUMNS = [
    "external_id", "source", "title", "price", "vehicle_type", "location_raw",
    "lat", "lon", "neighborhood", "city", "temperature_avg", "rainfall_mm",
    "demand_score", "competitiveness_score", "opportunity_flag",
    "extraction_date", "enrichment_date", "last_sync_date", "sync_version",
    "data_hash", "updated_at",
]


def fetch_changed(
    conn,
    table: str,
    since: datetime,
) -> Dict[str, Dict[str, Any]]:
    """Return {external_id: record_dict} for all rows updated after `since`."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {', '.join(COLUMNS)} FROM {table} WHERE updated_at > %s",
            (since,),
        )
        rows = cur.fetchall()

    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        d = dict(zip(COLUMNS, row))
        eid = d.get("external_id")
        if eid:
            result[eid] = d

    log.info("Fetched changed records", table=table, count=len(result), since=since.isoformat())
    return result


def get_last_sync_timestamp(conn) -> datetime:
    """Return the timestamp of the most recent successful sync, or epoch."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT last_sync_timestamp
            FROM sync_state
            WHERE source = 'bidirectional' AND status = 'success'
            ORDER BY id DESC
            LIMIT 1
            """,
        )
        row = cur.fetchone()
    if row and row[0]:
        return row[0]
    return datetime(1970, 1, 1)
