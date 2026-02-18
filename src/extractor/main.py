import json
from datetime import datetime, timezone
from pathlib import Path

from src.common.config import cfg
from src.common.logger import get_logger
from src.common.slack_notifier import notify_info, notify_warning
from src.extractor.scraper import scrape
from src.extractor.storage_gcs import upload_jsonl_rows_to_gcs

log = get_logger(__name__, service="extractor")


def main() -> None:
    execution_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bound_log = log.bind(execution_id)

    max_pages = cfg.scraping.max_pages
    headless = cfg.scraping.headless
    min_records = cfg.scraping.min_records

    notify_info("Extractor starting", execution_id=execution_id, max_pages=max_pages)
    bound_log.info("Extractor starting", max_pages=max_pages, headless=headless)

    data = scrape(max_pages=max_pages, headless=headless, execution_id=execution_id)

    output_dir = Path("examples")
    output_dir.mkdir(exist_ok=True)
    output_file = output_dir / f"scraped_{execution_id}.jsonl"

    with open(output_file, "w", encoding="utf-8") as f:
        for row in data:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    bound_log.info("Scraping finished", records=len(data), local_output=str(output_file))
    print(f"execution_id={execution_id}")
    print(f"records={len(data)}")
    print(f"local_output={output_file}")

    bucket_name = cfg.gcs.bucket
    gcs_uri = None

    if bucket_name and data:
        dest_blob = f"{cfg.gcs.staging_prefix}/scraped_{execution_id}.jsonl"
        gcs_uri = upload_jsonl_rows_to_gcs(rows=data, bucket_name=bucket_name, dest_blob=dest_blob)
        bound_log.info("Uploaded to GCS", gcs_uri=gcs_uri)
        print(f"gcs_output={gcs_uri}")

    if len(data) == 0:
        notify_warning(
            "Extractor returned 0 records — possible soft-block",
            execution_id=execution_id,
            max_pages=max_pages,
        )
        bound_log.warning("0 records — possible soft block")
        return

    if len(data) < min_records:
        notify_warning(
            f"Low record count: {len(data)} (min={min_records})",
            execution_id=execution_id,
            records=len(data),
            min_required=min_records,
        )
        bound_log.warning("Low record count", records=len(data), min_required=min_records)
        return

    notify_info(
        "Extractor completed successfully",
        execution_id=execution_id,
        records=len(data),
        gcs_uri=str(gcs_uri),
    )


if __name__ == "__main__":
    main()
