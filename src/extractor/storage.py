"""
Cloud Storage utilities for the extractor.

Canonical module name as specified in project structure.
Handles upload of scraped JSONL data to GCS staging area.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable


def upload_file(local_path: str, bucket_name: str, blob_path: str) -> str:
    """
    Upload a local file to gs://bucket_name/blob_path.
    Returns the gs:// URI.
    Auth is provided by the Cloud Run Job service account (ADC).
    """
    if not bucket_name:
        raise ValueError("bucket_name is required")

    from google.cloud import storage as gcs  # lazy — not available in test env
    client = gcs.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_path)
    blob.upload_from_filename(local_path)
    return f"gs://{bucket_name}/{blob_path}"


def upload_rows(
    rows: Iterable[Dict[str, Any]],
    bucket_name: str,
    dest_blob: str,
    tmp_path: str = "/tmp/scraped_upload.jsonl",
) -> str:
    """
    Serialize rows to a temporary JSONL file and upload it to GCS.
    Returns the gs:// URI.
    """
    path = Path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    return upload_file(str(path), bucket_name, dest_blob)


def download_file(gs_uri: str, local_path: str) -> str:
    """
    Download a gs:// URI to a local path. Returns local_path.
    If gs_uri is already a local path, returns it unchanged.
    """
    if not gs_uri.startswith("gs://"):
        return gs_uri

    from google.cloud import storage as gcs  # lazy
    _, rest = gs_uri.split("gs://", 1)
    bucket_name, blob_name = rest.split("/", 1)

    path = Path(local_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    client = gcs.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_name)
    blob.download_to_filename(str(path))
    return str(path)
