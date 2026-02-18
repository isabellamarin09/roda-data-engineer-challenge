"""
Syncer entry point — thin orchestration wrapper around sync_engine.
"""
from __future__ import annotations

import json
import time
import uuid

from src.common.db import get_conn, insert_pipeline_log
from src.common.logger import get_logger
from src.common.slack_notifier import notify_info, notify_critical
from src.syncer.sync_engine import run_sync

log = get_logger(__name__, service="syncer")


def sync_bidirectional() -> None:
    t0 = time.time()
    execution_id = str(uuid.uuid4())
    bound_log = log.bind(execution_id)

    notify_info("Syncer starting", execution_id=execution_id)
    bound_log.info("Syncer starting")

    conn = get_conn()
    try:
        result = run_sync(conn)
        duration = time.time() - t0

        insert_pipeline_log(
            conn,
            execution_id=execution_id,
            service="syncer",
            status="success",
            processed=result.synced_writes,
            failed=result.dlq_count,
            duration_seconds=duration,
            metrics=json.dumps({
                "last_sync": result.last_sync.isoformat(),
                "synced_writes": result.synced_writes,
                "conflicts": result.conflicts,
                "dlq_count": result.dlq_count,
            }),
            error_details=None,
        )

        notify_info(
            "Syncer completed",
            execution_id=execution_id,
            synced_writes=result.synced_writes,
            conflicts=result.conflicts,
            dlq_count=result.dlq_count,
            duration_s=round(duration, 2),
        )

        bound_log.info(
            "Sync finished",
            synced_writes=result.synced_writes,
            conflicts=result.conflicts,
            dlq_count=result.dlq_count,
            duration_s=round(duration, 2),
        )

        # Stdout for pipeline parsing
        print(f"execution_id={execution_id}")
        print(f"synced_writes={result.synced_writes}")
        print(f"conflicts={result.conflicts}")
        print(f"dlq_count={result.dlq_count}")

    except Exception as exc:
        duration = time.time() - t0
        try:
            conn.rollback()
        except Exception:
            pass

        bound_log.exception("Syncer failed", error=str(exc))
        notify_critical(
            "Syncer failed with exception",
            execution_id=execution_id,
            error=str(exc),
            duration_s=round(duration, 2),
        )

        try:
            insert_pipeline_log(
                conn,
                execution_id=execution_id,
                service="syncer",
                status="error",
                processed=0,
                failed=0,
                duration_seconds=duration,
                metrics=json.dumps({}),
                error_details=json.dumps({"error": str(exc)}),
            )
        except Exception:
            pass
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    sync_bidirectional()
