# Monitoring & Alerting

## Overview

The pipeline emits three layers of observability:
1. **Structured JSON logs** → Cloud Logging (queryable, correlatable by `execution_id`)
2. **Slack notifications** → Immediate human-readable alerts
3. **PostgreSQL metrics** → `pipeline_logs` table (queryable via SQL)

---

## Structured Logging

All services use `src/common/logger.py` which emits JSON to stdout.
Cloud Run captures stdout and forwards to Cloud Logging automatically.

### Log Format
```json
{
  "timestamp": "2026-02-18T07:14:49.398998Z",
  "severity": "INFO",
  "service": "extractor",
  "execution_id": "run-20260218T071449Z",
  "message": "Page scraped",
  "page": 1,
  "items": 48
}
```

### Correlation
Every service binds `execution_id` at startup:
```python
log = get_logger(__name__, service="extractor").bind(execution_id=execution_id)
```

To find all logs for a single pipeline run in Cloud Logging:
```
resource.type="cloud_run_job"
jsonPayload.execution_id="run-20260218T071449Z"
```

---

## Slack Notifications

Configured via `SLACK_WEBHOOK_URL` environment variable.

| Event | Severity | When |
|-------|----------|------|
| Pipeline start | INFO | Cloud Workflows step `notify_start` |
| Extractor complete | INFO | After scraping all pages |
| Enricher complete | INFO | After all records enriched |
| Syncer complete | INFO | After sync with conflict counts |
| Pipeline complete | INFO | Cloud Workflows step `notify_success` |
| Rate limiting detected | WARNING | Backoff triggered on page load |
| HTML structure change | WARNING | Card count below expected threshold |
| Enricher API failure | WARNING | API down, continuing with partial data |
| Sync conflict resolved | WARNING | LWW conflict logged |
| All retries exhausted | CRITICAL | Scraper gave up on a page |
| Extractor job failed | CRITICAL | Cloud Workflows catch block |
| Enricher job failed | CRITICAL | Cloud Workflows catch block |
| Syncer job failed | CRITICAL | Cloud Workflows catch block |
| DLQ record added | CRITICAL | Irresolvable sync conflict |

### Slack Message Format
```
[INFO] ✅ Extractor complete
execution_id: run-20260218T071449Z
records: 144
pages: 3
duration: 247s
```

---

## Pipeline Logs Table

Every service writes to `pipeline_logs` on completion (success or failure):

```sql
-- Last 10 pipeline runs
SELECT service, status, records_processed, records_failed,
       duration_seconds, created_at
FROM pipeline_logs
ORDER BY created_at DESC
LIMIT 10;

-- Answer: How many records processed in last run?
SELECT records_processed
FROM pipeline_logs
WHERE service = 'extractor'
ORDER BY created_at DESC LIMIT 1;

-- Answer: How many errors today?
SELECT service, SUM(records_failed) as total_failed
FROM pipeline_logs
WHERE created_at > NOW() - INTERVAL '24 hours'
GROUP BY service;

-- Answer: Average duration per service
SELECT service, AVG(duration_seconds) as avg_duration_s
FROM pipeline_logs
GROUP BY service;
```

---

## Key Metrics to Track

| Metric | Query / Source | Alert threshold |
|--------|----------------|-----------------|
| Records/run | `pipeline_logs.records_processed` WHERE service='extractor' | < 50 → WARNING |
| Error rate | `records_failed / records_processed` | > 10% → WARNING |
| Cache hit rate | Enricher log: `cache.stats()["hit_rate"]` | < 50% → WARNING (cache cold) |
| Sync conflicts | `sync_conflicts` WHERE created_at > NOW() - 1h | > 20 → WARNING |
| DLQ growth | COUNT(*) FROM sync_dlq | > 0 → CRITICAL |
| Pipeline duration | `pipeline_logs.duration_seconds` WHERE service='extractor' | > 600s → WARNING |
| Nominatim errors | Enricher log: `api_error` events | > 5/run → WARNING |

---

## Debugging a Failed Run

### Step 1: Find the execution_id
```bash
# In Cloud Run console or:
gcloud logging read 'resource.type="cloud_run_job" severity=ERROR' \
  --format='value(jsonPayload.execution_id)' --limit=5
```

### Step 2: Get all logs for that run
```bash
gcloud logging read \
  'resource.type="cloud_run_job" jsonPayload.execution_id="<ID>"' \
  --format=json | jq '.[].jsonPayload'
```

### Step 3: Check pipeline_logs
```sql
SELECT * FROM pipeline_logs
WHERE execution_id = '<ID>'
ORDER BY created_at;
```

### Step 4: Check sync conflicts / DLQ
```sql
-- Unresolved conflicts
SELECT * FROM sync_conflicts WHERE NOT resolved ORDER BY created_at DESC;

-- DLQ items
SELECT record_id, error_reason, retry_count, created_at
FROM sync_dlq ORDER BY created_at DESC LIMIT 20;
```

### Step 5: Check GCS staging files
```bash
gsutil ls gs://${GCS_BUCKET}/staging/ | grep <execution_id>
gsutil cat gs://${GCS_BUCKET}/staging/<execution_id>.jsonl | head -5
```

---

## Setting Up Cloud Monitoring Alerts (Optional)

```bash
# Alert: Cloud Run Job failure rate > 0
gcloud alpha monitoring policies create \
  --notification-channels=<CHANNEL_ID> \
  --display-name="Roda Pipeline Job Failure" \
  --condition-display-name="Cloud Run Job failed" \
  --condition-filter='resource.type="cloud_run_job" AND severity="ERROR"' \
  --condition-threshold-value=0 \
  --condition-threshold-comparison=COMPARISON_GT \
  --condition-duration=0s
```

For custom metrics (records processed, cache hit rate), emit them via the Cloud Monitoring API from `run_pipeline.py` using `google-cloud-monitoring` client library.
