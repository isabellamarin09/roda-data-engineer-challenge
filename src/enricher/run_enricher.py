"""
Enricher entry point.

Improvements over v1:
  - Concurrent batch processing with asyncio + semaphore
  - Cache stats logged at end of run
  - Graceful degradation: if geo fails, still writes row with basic data
  - Structured logging
  - GCS download helper
"""
from __future__ import annotations

import argparse
import asyncio
import json
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from src.common.config import cfg
from src.common.logger import get_logger
from src.enricher.cache_manager import JsonCache
from src.enricher.transformer import Enricher, extract_location_from_url
from src.extractor.parsers import normalize_location

log = get_logger(__name__, service="enricher")


# ── GCS download ─────────────────────────────────────────────────────────────

def _download_gcs_to_local(gs_uri: str, local_path: str = "/tmp/scraped.jsonl") -> str:
    if not gs_uri.startswith("gs://"):
        return gs_uri
    try:
        from google.cloud import storage as gcs  # lazy import
    except ImportError:
        raise RuntimeError("google-cloud-storage not installed")

    _, rest = gs_uri.split("gs://", 1)
    bucket_name, blob_name = rest.split("/", 1)
    client = gcs.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_name)
    Path(local_path).parent.mkdir(parents=True, exist_ok=True)
    blob.download_to_filename(local_path)
    log.info("Downloaded from GCS", gs_uri=gs_uri, local_path=local_path)
    return local_path


# ── IO helpers ────────────────────────────────────────────────────────────────

def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _write_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ── Concurrent enrichment ────────────────────────────────────────────────────

async def _enrich_one(
    row: Dict[str, Any],
    enricher: Enricher,
    sem: asyncio.Semaphore,
) -> Tuple[Dict[str, Any], bool]:
    """Enrich a single row inside a semaphore (concurrency control). Returns (row, failed)."""
    async with sem:
        try:
            loop = asyncio.get_event_loop()

            loc = row.get("location_raw")
            url = row.get("url")

            if not loc and isinstance(url, str) and url.strip():
                loc = await loop.run_in_executor(None, extract_location_from_url, url)
                if loc:
                    row["location_raw"] = loc

            loc_norm = normalize_location(row.get("location_raw") or "")

            if loc_norm:
                enriched = await loop.run_in_executor(
                    None, enricher.enrich_location, loc_norm
                )
                if enriched:
                    row.update(enriched)
                    row["enrichment_date"] = datetime.now(timezone.utc).isoformat()

            return row, False

        except Exception as exc:
            log.warning(
                "Row enrichment failed — keeping basic data",
                external_id=row.get("external_id"),
                error=str(exc),
            )
            return row, True


async def _enrich_batch(
    rows: List[Dict[str, Any]],
    enricher: Enricher,
    concurrency: int,
) -> Tuple[List[Dict[str, Any]], int]:
    sem = asyncio.Semaphore(concurrency)
    tasks = [_enrich_one(row, enricher, sem) for row in rows]
    results = await asyncio.gather(*tasks)
    out_rows = [r for r, _ in results]
    failed = sum(1 for _, f in results if f)
    return out_rows, failed


# ── Public API ────────────────────────────────────────────────────────────────

def enrich_file(input_path: str, output_path: str) -> Tuple[int, int]:
    cache = JsonCache(cfg.enricher.geocode_cache_path, ttl_s=cfg.enricher.cache_ttl_s)
    enricher = Enricher(geocode_cache=cache)

    rows = _read_jsonl(input_path)
    log.info("Starting enrichment", total_records=len(rows))

    out_rows, failed = asyncio.run(
        _enrich_batch(rows, enricher, cfg.enricher.concurrency)
    )

    _write_jsonl(output_path, out_rows)

    stats = cache.stats()
    log.info(
        "Enrichment complete",
        total=len(out_rows),
        failed=failed,
        cache_hits=stats["hits"],
        cache_misses=stats["misses"],
        cache_hit_rate=stats["hit_rate"],
        output=output_path,
    )
    # Print cache hit rate for pipeline metrics
    print(f"cache_hit_rate={stats['hit_rate']}")
    print(f"cache_hits={stats['hits']}")
    print(f"cache_misses={stats['misses']}")

    return len(out_rows), failed


def _latest_gcs_input() -> str:
    """Find the most recently uploaded scraped JSONL in GCS staging."""
    try:
        from google.cloud import storage as gcs
    except ImportError:
        raise RuntimeError("google-cloud-storage not installed")

    bucket_name = cfg.gcs.bucket
    prefix = cfg.gcs.staging_prefix
    if not bucket_name:
        raise ValueError("GCS_BUCKET env var is required when --input is not provided")

    client = gcs.Client()
    blobs = list(client.list_blobs(bucket_name, prefix=f"{prefix}/scraped_"))
    if not blobs:
        raise FileNotFoundError(f"No scraped JSONL files found in gs://{bucket_name}/{prefix}/")

    latest = max(blobs, key=lambda b: b.updated)
    uri = f"gs://{bucket_name}/{latest.name}"
    log.info("Auto-detected latest input from GCS", gcs_uri=uri)
    return uri


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=False, default=None,
                    help="Path or gs:// URI to scraped JSONL (auto-detected from GCS if omitted)")
    ap.add_argument("--output", default=None, help="Output path for enriched JSONL")
    args = ap.parse_args()

    raw_input = args.input if args.input else _latest_gcs_input()
    inp = _download_gcs_to_local(raw_input)
    if args.output:
        out = args.output
    else:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out = f"examples/enriched_{ts}.jsonl"

    Path("examples").mkdir(exist_ok=True)
    Path("staging").mkdir(exist_ok=True)

    rows, failed = enrich_file(inp, out)
    print(f"DONE -> {out} rows={rows} failed={failed}")


if __name__ == "__main__":
    main()
