import json
import sys
import time
import uuid

from src.common.db import get_conn, upsert_market_data, insert_pipeline_log


def read_jsonl(path: str):
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def main(jsonl_path: str):
    t0 = time.time()
    rows = read_jsonl(jsonl_path)
    execution_id = str(uuid.uuid4())

    conn = get_conn()
    try:
        upsert_market_data(conn, rows)
        duration = time.time() - t0

        insert_pipeline_log(
            conn,
            execution_id=execution_id,
            service="extractor",
            status="success",
            processed=len(rows),
            failed=0,
            duration_seconds=duration,
            metrics=json.dumps({"jsonl_path": jsonl_path}),
            error_details=None,
        )
        print(f"execution_id={execution_id}")
        print(f"loaded={len(rows)}")
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        duration = time.time() - t0
        insert_pipeline_log(
            conn,
            execution_id=execution_id,
            service="extractor",
            status="error",
            processed=0,
            failed=len(rows),
            duration_seconds=duration,
            metrics=json.dumps({"jsonl_path": jsonl_path}),
            error_details=json.dumps({"error": str(e)}),
        )
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        main(sys.argv[1])
    else:
        raise SystemExit("Usage: python -m src.extractor.load_to_postgres <path_to_jsonl>")
