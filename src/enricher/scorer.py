import argparse
import json
from datetime import datetime
from typing import List, Dict, Any


def _percentile_rank(x: float, arr: List[float]) -> float:
    lo, hi = 0, len(arr)
    while lo < hi:
        mid = (lo + hi) // 2
        if arr[mid] <= x:
            lo = mid + 1
        else:
            hi = mid
    return lo / len(arr) if arr else 0.0


def score_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    prices = sorted([r["price"] for r in rows if isinstance(r.get("price"), (int, float))])

    for r in rows:
        p = r.get("price")
        if isinstance(p, (int, float)) and prices:
            pr = _percentile_rank(float(p), prices)
            comp = round((1 - pr) * 100, 2) 
        else:
            comp = None

        r["competitiveness_score"] = comp

        rain = r.get("rainfall_mm")
        city = r.get("city")
        r["opportunity_flag"] = bool(
            comp is not None
            and comp >= 70
            and isinstance(rain, (int, float))
            and rain <= 10
            and isinstance(city, str)
            and city.strip() != ""
        )

    return rows


def score_file(input_jsonl: str, output_jsonl: str) -> int:
    rows: List[Dict[str, Any]] = []
    with open(input_jsonl, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    rows = score_rows(rows)

    with open(output_jsonl, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="Path to enriched JSONL")
    ap.add_argument("--output", default=None, help="Path to scored JSONL")
    args = ap.parse_args()

    from datetime import timezone
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = args.output or f"examples/scored_{ts}.jsonl"

    n = score_file(args.input, out)
    print(f"DONE -> {out} rows={n}")


if __name__ == "__main__":
    main()

