"""
Conflict resolution strategies for bidirectional sync.

Strategy: last-write-wins based on updated_at timestamp.
Irresolvable conflicts (equal timestamps, both NULL) go to the DLQ.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.common.logger import get_logger
from src.common.slack_notifier import notify_warning

log = get_logger(__name__, service="syncer")


def resolve(
    ext_id: str,
    record_a: Dict[str, Any],
    record_b: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Resolve a conflict between two versions of the same record.

    Returns (winner_record, strategy_description).
    Returns (None, "dlq") when conflict is irresolvable.
    """
    ts_a: Optional[datetime] = record_a.get("updated_at")
    ts_b: Optional[datetime] = record_b.get("updated_at")

    if ts_a is None and ts_b is None:
        log.warning("Both records have NULL updated_at — sending to DLQ", ext_id=ext_id)
        return None, "dlq:null_timestamps"

    if ts_a is None:
        return record_b, "last_write_wins:b_has_timestamp"
    if ts_b is None:
        return record_a, "last_write_wins:a_has_timestamp"

    if ts_a > ts_b:
        return record_a, "last_write_wins:a_newer"
    if ts_b > ts_a:
        return record_b, "last_write_wins:b_newer"

    # Exact same timestamp — pick record_a as tiebreaker (deterministic)
    log.warning("Tie in updated_at — using record_a as tiebreaker", ext_id=ext_id, ts=str(ts_a))
    return record_a, "last_write_wins:tie_a_wins"


def log_conflict(
    conn,
    ext_id: str,
    record_a: Dict[str, Any],
    record_b: Dict[str, Any],
    strategy: str,
    resolved: bool,
    execution_id: Optional[str] = None,
) -> None:
    """Insert a conflict record into sync_conflicts."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync_conflicts
              (record_id, source_a, source_b, resolution_strategy, resolved)
            VALUES (%s, %s::jsonb, %s::jsonb, %s, %s)
            """,
            (
                ext_id,
                json.dumps(record_a, default=str),
                json.dumps(record_b, default=str),
                strategy,
                resolved,
            ),
        )

    notify_warning(
        f"Sync conflict detected for record {ext_id}",
        execution_id=execution_id,
        strategy=strategy,
        resolved=str(resolved),
    )


def send_to_dlq(
    conn,
    ext_id: str,
    payload: Dict[str, Any],
    reason: str,
) -> None:
    """Insert an irresolvable conflict into the dead letter queue."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sync_dlq (record_id, payload, error_reason, retry_count)
            VALUES (%s, %s::jsonb, %s, 0)
            """,
            (ext_id, json.dumps(payload, default=str), reason),
        )
    log.error("Record sent to DLQ", ext_id=ext_id, reason=reason)
