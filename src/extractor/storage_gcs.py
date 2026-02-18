import json
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from google.cloud import storage


def upload_file_to_gcs(local_path: str, bucket_name: str, dest_blob: str) -> str:
    """
    Sube un archivo local a GCS y retorna gs://bucket/blob
    """
    client = storage.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(dest_blob)
    blob.upload_from_filename(local_path)
    return f"gs://{bucket_name}/{dest_blob}"


def upload_jsonl_rows_to_gcs(
    rows: Iterable[Dict[str, Any]],
    bucket_name: str,
    dest_blob: str,
    tmp_dir: str = "/tmp",
) -> str:
    """
    Escribe rows a un JSONL temporal y lo sube a GCS.
    Retorna gs://bucket/blob
    """
    tmp_path = Path(tmp_dir) / "scraped.jsonl"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)

    with tmp_path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    return upload_file_to_gcs(str(tmp_path), bucket_name, dest_blob)
