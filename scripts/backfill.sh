#!/usr/bin/env bash
# Backfill: re-enrich and reload all scraped JSONL files from the examples/ directory.
# Usage: ./scripts/backfill.sh [--days 7] [--dry-run]
set -euo pipefail

DAYS="${DAYS:-7}"
DRY_RUN=false

while [[ $# -gt 0 ]]; do
  case $1 in
    --days) DAYS="$2"; shift 2 ;;
    --dry-run) DRY_RUN=true; shift ;;
    *) echo "Unknown arg: $1"; exit 1 ;;
  esac
done

source .venv/bin/activate 2>/dev/null || . .venv/Scripts/activate 2>/dev/null || true

echo "=== Backfill: last ${DAYS} days of scraped data ==="
CUTOFF=$(date -d "-${DAYS} days" +%Y%m%d 2>/dev/null || date -v-${DAYS}d +%Y%m%d)

FILES=$(find examples/ -name "scraped_*.jsonl" -newer examples/scraped_${CUTOFF}* 2>/dev/null || \
        ls -1 examples/scraped_*.jsonl 2>/dev/null | tail -n "${DAYS}" || true)

if [ -z "${FILES}" ]; then
  echo "No scraped files found for backfill range."
  exit 0
fi

COUNT=0
for f in ${FILES}; do
  ts=$(basename "${f}" .jsonl | sed 's/scraped_//')
  enriched="examples/enriched_${ts}.jsonl"
  scored="examples/scored_${ts}.jsonl"

  echo "Processing: ${f} → ${enriched} → ${scored}"

  if [ "${DRY_RUN}" = true ]; then
    echo "  [DRY RUN] Would enrich and score ${f}"
    continue
  fi

  python -m src.enricher.run_enricher --input "${f}" --output "${enriched}"
  python -m src.enricher.scorer --input "${enriched}" --output "${scored}"
  python -m src.extractor.load_to_postgres "${scored}"

  COUNT=$((COUNT + 1))
  echo "  Done (${COUNT} files processed)"
done

echo "=== Backfill complete: ${COUNT} files reprocessed ==="
