from __future__ import annotations

import os
from google.cloud import storage


def upload_file(local_path: str, bucket_name: str, blob_path: str) -> str:
    """
    Uploads a local file to gs://bucket/blob_path and returns the gs:// URI.
    Auth is provided by the runtime (Cloud Run Job service account).
    """
    if not bucket_name:
        raise ValueError("bucket_name is required")

    client = storage.Client()
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(blob_path)

    blob.upload_from_filename(local_path)
    return f"gs://{bucket_name}/{blob_path}"
