"""
Sync engine: orchestrates bidirectional sync between market_data and market_data_analytics.

Key improvements over v1:
  - Both table writes happen in a SINGLE atomic transaction
  - Dead letter queue for irresolvable conflicts
  - Structured logging
  - Returns a SyncResult for reporting
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from psycopg2.extras import execute_values

from src.common.logger import get_logger
from src.syncer.change_detector import COLUMNS, fetch_changed, get_last_sync_timestamp
from src.syncer.conflict_resolver import log_conflict, resolve, send_to_dlq

log = get_logger(__name__, service="syncer")


@dataclass
class SyncResult:
    last_sync: datetime = field(default_factory=lambda: datetime(1970, 1, 1))
    synced_writes: int = 0
    conflicts: int = 0
    dlq_count: int = 0


# ── SQL templates ─────────────────────────────────────────────────────────────

def _upsert_sql(table: str) -> str:
    update_cols = [
        c for c in COLUMNS
        if c not in ("external_id",)
    ]
    set_clause = ", ".join(
        f"{c} = EXCLUDED.{c}" for c in update_cols
        if c not in ("sync_version", "data_hash")
    )
    # sync_version and data_hash use COALESCE to avoid overwriting with NULL
    set_clause += (
        ", sync_version = COALESCE(EXCLUDED.sync_version, {t}.sync_version)"
        ", data_hash = COALESCE(EXCLUDED.data_hash, {t}.data_hash)"
    ).format(t=table)

    cols_str = ", ".join(COLUMNS)
    placeholders = ", ".join(["%s"] * len(COLUMNS))

    return f"""
        INSERT INTO {table} ({cols_str})
        VALUES %s
        ON CONFLICT (external_id) DO UPDATE SET {set_clause}
    """


def _upsert_many(
    cur,
    table: str,
    rows: List[Dict[str, Any]],
) -> None:
    if not rows:
        return
    sql = _upsert_sql(table)
    values = [tuple(r.get(c) for c in COLUMNS) for r in rows]
    execute_values(cur, sql, values, page_size=200)


# ── Main sync logic ───────────────────────────────────────────────────────────

def run_sync(conn) -> SyncResult:
    """
    Bidirectional sync in a single atomic transaction.
    Rolls back entirely on any failure.
    """
    result = SyncResult()
    now = datetime.now(timezone.utc)

    last_sync = get_last_sync_timestamp(conn)
    result.last_sync = last_sync

    changed_market = fetch_changed(conn, "market_data", last_sync)
    changed_analytics = fetch_changed(conn, "market_data_analytics", last_sync)

    ids_market = set(changed_market)
    ids_analytics = set(changed_analytics)
    common = ids_market & ids_analytics

    to_analytics: List[Dict[str, Any]] = []
    to_market: List[Dict[str, Any]] = []

    # Resolve conflicts for records changed in both tables
    for ext_id in common:
        a = changed_market[ext_id]
        b = changed_analytics[ext_id]

        winner, strategy = resolve(ext_id, a, b)

        if winner is None:
            # Irresolvable — DLQ (both payloads stored)
            result.dlq_count += 1
            with conn.cursor() as cur:
                send_to_dlq(conn, ext_id, {"market": a, "analytics": b}, strategy)
            continue

        result.conflicts += 1
        with conn.cursor() as cur_log:
            log_conflict(conn, ext_id, a, b, strategy, resolved=True)

        to_analytics.append(winner)
        to_market.append(winner)

    # Records only in market → push to analytics
    for ext_id in ids_market - common:
        to_analytics.append(changed_market[ext_id])

    # Records only in analytics → push to market
    for ext_id in ids_analytics - common:
        to_market.append(changed_analytics[ext_id])

    # ── Atomic write ──────────────────────────────────────────────────────────
    with conn.cursor() as cur:
        _upsert_many(cur, "market_data_analytics", to_analytics)
        _upsert_many(cur, "market_data", to_market)

        # Record sync state
        cur.execute(
            """
            INSERT INTO sync_state
              (source, last_sync_timestamp, records_synced, conflicts_detected, status)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                "bidirectional",
                now,
                len(to_analytics) + len(to_market),
                result.conflicts + result.dlq_count,
                "success",
            ),
        )

    conn.commit()  # Single commit — all or nothing

    result.synced_writes = len(to_analytics) + len(to_market)
    log.info(
        "Sync complete",
        synced_writes=result.synced_writes,
        conflicts=result.conflicts,
        dlq=result.dlq_count,
    )
    return result
