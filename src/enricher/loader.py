"""
Loader: persists enriched + scored records to PostgreSQL.
Thin wrapper around src.common.db.upsert_market_data so run_enricher.py
has a clean separation between enrichment logic and storage.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from src.common.db import get_conn, insert_pipeline_log, upsert_market_data
from src.common.logger import get_logger

log = get_logger(__name__, service="enricher")


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    """Read a JSONL file and return a list of dicts."""
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_to_postgres(
    rows: List[Dict[str, Any]],
    execution_id: str,
    duration_seconds: float = 0.0,
) -> int:
    """
    Upsert enriched rows into market_data and log the pipeline run.
    Returns the number of rows written.
    """
    if not rows:
        log.warning("load_to_postgres called with empty rows list")
        return 0

    conn = get_conn()
    try:
        upsert_market_data(conn, rows)
        insert_pipeline_log(
            conn,
            execution_id=execution_id,
            service="enricher",
            status="success",
            processed=len(rows),
            failed=0,
            duration_seconds=duration_seconds,
            metrics=json.dumps({"rows_written": len(rows)}),
        )
        log.info("Loaded rows to PostgreSQL", count=len(rows), execution_id=execution_id)
        return len(rows)
    except Exception as exc:
        log.error("Failed to load rows to PostgreSQL", error=str(exc))
        try:
            insert_pipeline_log(
                conn,
                execution_id=execution_id,
                service="enricher",
                status="error",
                processed=0,
                failed=len(rows),
                duration_seconds=duration_seconds,
                error_details=json.dumps({"error": str(exc)}),
            )
        except Exception:
            pass
        raise
    finally:
        conn.close()
