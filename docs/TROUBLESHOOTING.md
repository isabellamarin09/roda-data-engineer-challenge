# Troubleshooting Guide

## Quick Diagnostics

```bash
# 1. Check last pipeline run status
psql $DATABASE_URL -c "SELECT service, status, records_processed, records_failed, created_at FROM pipeline_logs ORDER BY created_at DESC LIMIT 5;"

# 2. Check for unresolved sync conflicts
psql $DATABASE_URL -c "SELECT COUNT(*) FROM sync_conflicts WHERE NOT resolved;"

# 3. Check DLQ
psql $DATABASE_URL -c "SELECT record_id, error_reason, retry_count, created_at FROM sync_dlq ORDER BY created_at DESC LIMIT 10;"

# 4. Run tests to verify core logic
PYTHONPATH=. py -3 -m pytest tests/unit/ -q
```

---

## Scenario: Extractor Produces 0 Records

**Symptoms**: Slack alert "Extractor complete, records=0" or no alert at all.

**Diagnosis**:
```bash
# Check logs for the run
gcloud logging read 'resource.type="cloud_run_job" resource.labels.job_name="roda-extractor-job"' \
  --limit=50 --format=json | jq '.[].jsonPayload.message'
```

**Causes & Fixes**:

| Cause | Fix |
|-------|-----|
| MercadoLibre changed HTML structure | Check `notify_warning` in Slack for card count. Update selector in `scraper.py:_extract_cards()` |
| IP blocked by MercadoLibre | Check logs for `HTTP 429` or `HTTP 403`. Add proxy support via `PLAYWRIGHT_PROXY_URL` env var |
| Playwright browser crash | Check for `playwright._impl._errors.Error` in logs. Increase Cloud Run memory to 4Gi |
| URL format changed | Verify `https://listado.mercadolibre.com.co/...` still works manually |
| Network timeout | Set `PAGE_TIMEOUT_MS=90000` (default 60000) |

---

## Scenario: Enricher Fails Midway

**Symptoms**: `records_failed > 0` in pipeline_logs, partial data in PostgreSQL.

**Diagnosis**:
```sql
-- Find records without enrichment
SELECT external_id, title, price FROM market_data WHERE enrichment_date IS NULL LIMIT 10;
```

**Recovery**:
```bash
# Re-run enricher on the GCS file from the failed run
GCS_OBJECT=staging/<execution_id>.jsonl python -m src.enricher.run_enricher
```

**Causes & Fixes**:

| Cause | Fix |
|-------|-----|
| Nominatim rate limit exceeded | Wait 60s and retry. Check `NOMINATIM_SLEEP_S` (should be >= 1.1) |
| Open-Meteo API down | Enricher continues without weather data (graceful degradation). No fix needed |
| `httpx.ConnectError` | Transient network issue. The `_with_retry()` wrapper retries 3 times automatically |
| `JSON decode error` from API | Check `api_clients.py` for the specific API response. May be a format change |
| Out of memory | Reduce `ENRICHER_CONCURRENCY` from 5 to 2 |

---

## Scenario: Syncer Reports Many Conflicts

**Symptoms**: Slack WARNING "N sync conflicts detected". High count in `sync_conflicts`.

**Diagnosis**:
```sql
-- See what's conflicting
SELECT record_id, source_a->>'price' as price_a, source_b->>'price' as price_b,
       resolution_strategy, created_at
FROM sync_conflicts
ORDER BY created_at DESC LIMIT 20;
```

**Normal behavior**: 1-5 conflicts/run is expected (prices change in real-time).

**Abnormal (> 50 conflicts/run)**:
- May indicate two pipeline instances running simultaneously.
- Check Cloud Workflows execution history for overlapping runs.
- Check `sync_state` for overlapping `last_sync_timestamp` entries.

**Fix**: Ensure Cloud Scheduler has `--min-backoff=3600s` to prevent trigger stacking.

---

## Scenario: DLQ Growing

**Symptoms**: Records appearing in `sync_dlq`. Slack CRITICAL "DLQ record added".

**Diagnosis**:
```sql
SELECT record_id, payload, error_reason, retry_count, created_at
FROM sync_dlq
ORDER BY created_at DESC;
```

**Cause**: `sync_dlq` only receives records where both `market_data.updated_at` AND `market_data_analytics.updated_at` are NULL. This means a record was written without `updated_at`.

**Fix**:
```sql
-- Find affected records
SELECT external_id, updated_at FROM market_data WHERE updated_at IS NULL;

-- Fix: set updated_at to created_at for records missing it
UPDATE market_data SET updated_at = created_at WHERE updated_at IS NULL;
UPDATE market_data_analytics SET updated_at = created_at WHERE updated_at IS NULL;
```

Then manually re-sync the DLQ records:
```sql
-- After fixing, mark DLQ records for reprocessing
DELETE FROM sync_dlq WHERE error_reason = 'dlq:null_timestamps';
-- Next sync run will process them normally
```

---

## Scenario: PostgreSQL Connection Failed

**Symptoms**: `psycopg2.OperationalError: could not connect to server`.

**Local**:
```bash
# Check if container is running
docker ps | grep postgres
docker-compose up -d postgres

# Check credentials
psql postgresql://roda:roda123@localhost:5432/roda_db -c "SELECT 1;"
```

**Cloud Run**:
```bash
# Verify environment variables are set
gcloud run jobs describe roda-enricher-job --format=json | jq '.spec.template.spec.containers[0].env'

# Test connection from Cloud Shell
gcloud sql connect roda-postgres --user=roda
```

---

## Scenario: GCS Upload Fails

**Symptoms**: `google.cloud.exceptions.Forbidden: 403` or `google.auth.exceptions.DefaultCredentialsError`.

**Fix**:
```bash
# Verify service account has Storage Object Admin role
gcloud projects get-iam-policy ${PROJECT_ID} \
  --flatten="bindings[].members" \
  --filter="bindings.members:serviceAccount:*" \
  --format="table(bindings.role,bindings.members)"

# Grant if missing
gcloud projects add-iam-policy-binding ${PROJECT_ID} \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/storage.objectAdmin"
```

---

## Scenario: Tests Failing

```bash
# Run with verbose output
PYTHONPATH=. py -3 -m pytest tests/unit/ -v --tb=long

# Run a specific test
PYTHONPATH=. py -3 -m pytest tests/unit/test_syncer.py::TestConflictResolver::test_newer_record_wins -v

# Check coverage
PYTHONPATH=. py -3 -m pytest tests/unit/ --cov=src --cov-config=.coveragerc -W ignore -q
```

**Common test failures**:

| Error | Cause | Fix |
|-------|-------|-----|
| `ModuleNotFoundError: playwright` | test_scraper.py importing scraper directly | Tests should import from `checkpoint.py`, not `scraper.py` |
| `ModuleNotFoundError: psycopg2` | Missing dependency | `pip install psycopg2-binary` |
| `AssertionError: competitiveness_score < 70` | Test uses too few records for threshold | Use 4+ items in price list for opportunity_flag tests |

---

## Checking Pipeline Health (One-Liner)

```bash
psql postgresql://roda:roda123@localhost:5432/roda_db -c "
SELECT
  (SELECT COUNT(*) FROM market_data) as total_records,
  (SELECT COUNT(*) FROM market_data WHERE enrichment_date IS NOT NULL) as enriched,
  (SELECT COUNT(*) FROM market_data WHERE opportunity_flag = true) as opportunities,
  (SELECT MAX(created_at) FROM pipeline_logs WHERE service='extractor') as last_extraction,
  (SELECT COUNT(*) FROM sync_dlq) as dlq_count,
  (SELECT COUNT(*) FROM sync_conflicts WHERE NOT resolved) as open_conflicts;
"
```
