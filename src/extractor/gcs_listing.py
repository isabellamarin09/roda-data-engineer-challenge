from google.cloud import storage

def latest_gcs_blob_uri(bucket_name: str, prefix: str) -> str:
    """
    Devuelve el URI gs:// del blob más reciente bajo el prefijo dado.
    """
    client = storage.Client()
    blobs = list(client.list_blobs(bucket_name, prefix=prefix))
    if not blobs:
        raise RuntimeError(f"No blobs found in gs://{bucket_name}/{prefix}")

    blobs.sort(key=lambda b: b.updated or 0)
    latest = blobs[-1]
    return f"gs://{bucket_name}/{latest.name}"
