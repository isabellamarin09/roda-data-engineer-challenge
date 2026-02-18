from __future__ import annotations

import json
import os
import subprocess
import uuid
from datetime import datetime, timezone

from src.common.config import cfg
from src.common.db import get_conn, insert_pipeline_log
from src.common.logger import get_logger
from src.common.slack_notifier import notify_info, notify_warning, notify_critical

log = get_logger(__name__, service="pipeline")


def _run(cmd: list, step: str) -> str:
    log.info(f"Starting step: {step}", cmd=" ".join(cmd))
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    log.info(f"Step complete: {step}", stdout_lines=result.stdout.count("\n"))
    return result.stdout


def _parse_stdout(stdout: str) -> dict:
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def run() -> None:
    t0 = datetime.now(timezone.utc)
    execution_id = str(uuid.uuid4())
    bound_log = log.bind(execution_id)

    SKIP_POSTGRES = os.getenv("SKIP_POSTGRES", "false").lower() == "true"

    notify_info(
        "Pipeline starting",
        execution_id=execution_id,
        started_at=t0.isoformat(),
        skip_postgres=SKIP_POSTGRES,
    )
    bound_log.info("Pipeline starting", skip_postgres=SKIP_POSTGRES)

    try:
        # ── Step 1: Extract ─────────────────────────────────────
        extractor_stdout = _run(
            ["python", "-m", "src.extractor.main"],
            step="extractor",
        )

        ext_meta = _parse_stdout(extractor_stdout)
        gcs_scraped = ext_meta.get("gcs_output")
        extractor_exec_id = ext_meta.get("execution_id", execution_id)
        records_extracted = int(ext_meta.get("records", 0))

        # Fallback GCS lookup
        if not gcs_scraped:
            bucket = cfg.gcs.bucket
            if bucket:
                from src.extractor.gcs_listing import latest_gcs_blob_uri
                gcs_scraped = latest_gcs_blob_uri(bucket, prefix="staging/scraped_")
                notify_warning(
                    "Using fallback latest GCS blob",
                    execution_id=execution_id,
                    file=gcs_scraped,
                )
            else:
                raise RuntimeError(
                    "No gcs_output from extractor and GCS_BUCKET not set."
                )

        # ── Step 2: Enrich ─────────────────────────────────────
        enriched_path = f"examples/enriched_{extractor_exec_id}.jsonl"

        _run(
            [
                "python",
                "-m",
                "src.enricher.run_enricher",
                "--input",
                gcs_scraped,
                "--output",
                enriched_path,
            ],
            step="enricher",
        )

        # ── Step 3: Score ──────────────────────────────────────
        scored_path = f"examples/scored_{extractor_exec_id}.jsonl"

        _run(
            [
                "python",
                "-m",
                "src.enricher.scorer",
                "--input",
                enriched_path,
                "--output",
                scored_path,
            ],
            step="scorer",
        )

        enriched_rows_in_db = 0
        syncer_meta = {}

        # ── Step 4 & 5: Only if NOT Cloud ──────────────────────
        if not SKIP_POSTGRES:
            _run(
                ["python", "-m", "src.extractor.load_to_postgres", scored_path],
                step="loader",
            )

            syncer_stdout = _run(
                ["python", "-m", "src.syncer.run_syncer"],
                step="syncer",
            )
            syncer_meta = _parse_stdout(syncer_stdout)

            conn = get_conn()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) FROM market_data
                    WHERE city IS NOT NULL
                      AND lat IS NOT NULL
                      AND rainfall_mm IS NOT NULL
                      AND competitiveness_score IS NOT NULL
                    """
                )
                enriched_rows_in_db = cur.fetchone()[0]
            conn.close()
        else:
            bound_log.info("Cloud mode: skipping Postgres + Syncer")

        duration = (datetime.now(timezone.utc) - t0).total_seconds()

        # ── Log only if Postgres available ─────────────────────
        if not SKIP_POSTGRES:
            conn = get_conn()
            insert_pipeline_log(
                conn,
                execution_id=execution_id,
                service="pipeline",
                status="success",
                processed=records_extracted,
                failed=0,
                duration_seconds=duration,
                metrics=json.dumps({
                    "scraped": gcs_scraped,
                    "enriched": enriched_path,
                    "scored": scored_path,
                    "enriched_rows_in_db": enriched_rows_in_db,
                    "syncer": syncer_meta,
                }),
                error_details=None,
            )
            conn.close()

        notify_info(
            "Pipeline completed successfully",
            execution_id=execution_id,
            records_extracted=records_extracted,
            duration_s=round(duration, 2),
        )

        print("\nPIPELINE OK")
        print(f"execution_id={execution_id}")
        print(f"records_extracted={records_extracted}")
        print(f"duration_s={round(duration, 2)}")

    except Exception as exc:
        duration = (datetime.now(timezone.utc) - t0).total_seconds()

        bound_log.exception("Pipeline failed", error=str(exc))
        notify_critical(
            "Pipeline failed",
            execution_id=execution_id,
            error=str(exc),
            duration_s=round(duration, 2),
        )
        raise


if __name__ == "__main__":
    run()
