# Scaling Strategy

## Current Baseline

| Metric | Value |
|--------|-------|
| Records/run | ~144 (3 pages × 48 listings) |
| Runs/day | 4 (every 6 hours via Cloud Scheduler) |
| Records/day | ~576 |
| Extractor duration | ~4 min |
| Enricher duration | ~35 sec (async concurrency=5) |
| Syncer duration | ~2 sec (< 500 records) |
| Nominatim calls | ~15/run (mostly cache hits after warm-up) |
| Cache hit rate | ~85% after first week |

## Bottleneck Analysis

1. **Playwright (Extractor)**: Single-threaded, ~1.8s/page including sleep. Hard ceiling: ~33 pages/min.
2. **Nominatim rate limit (Enricher)**: 1 req/s policy → ~60 geo-lookups/min. With 85% cache hit rate → effectively 5-8 cache misses/run = negligible.
3. **PostgreSQL writes**: Batch upsert with `execute_values(page_size=200)`. At 144 records, this is a single round-trip of ~50ms.

## 10K Records/Day

**Change: `MAX_PAGES=17` + increase Cloud Run CPU/memory. No code changes.**

```bash
gcloud run jobs update roda-extractor-job \
  --update-env-vars MAX_PAGES=17 \
  --cpu 4 --memory 4Gi
```

- 17 pages × 48 = ~816 records/run × 13 runs/day ≈ 10K.
- Extractor wall time: ~30 min/run (fits in 1-hour schedule).
- Enricher: Still within Nominatim limits (cache handles most).
- No DB changes needed.

## 100K Records/Day

**Requires architectural changes:**

### Extractor: Parallel Sharding
Split the search into N Cloud Run Jobs, each responsible for a price range shard:

```yaml
# Cloud Workflows parallel branch
- run_extractors_parallel:
    parallel:
      branches:
        - run_extractor_shard_1:
            call: googleapis.run.v1.namespaces.jobs.run
            args:
              name: roda-extractor-job
              overrides:
                containerOverrides:
                  env: [{name: "PRICE_MIN", value: "0"}, {name: "PRICE_MAX", value: "2000000"}]
        - run_extractor_shard_2:
            call: googleapis.run.v1.namespaces.jobs.run
            args:
              name: roda-extractor-job
              overrides:
                containerOverrides:
                  env: [{name: "PRICE_MIN", value: "2000001"}, {name: "PRICE_MAX", value: "5000000"}]
        # ... 5 shards total
```

5 shards × 3 pages each × 48 records × 24 runs/day ≈ 17K records/day per shard = 85K. Add more shards for 100K.

### Enricher: Shared Redis Cache
Replace file-based `JsonCache` with Redis (Cloud Memorystore):
- All enricher instances share the same cache → no duplicate geo lookups.
- Nominatim quota: 100K/day → ~70 requests (only unique locations). Colombia has ~200 unique neighborhoods — cache warms up in 200 API calls and is permanent.

```python
# src/enricher/cache_manager.py — Redis variant
import redis
r = redis.Redis(host=REDIS_HOST)
cached = r.get(key)
if cached:
    return json.loads(cached)
```

### Database: Read Replicas + Partitioning
```sql
-- Partition market_data by month
CREATE TABLE market_data_2026_02 PARTITION OF market_data
    FOR VALUES FROM ('2026-02-01') TO ('2026-03-01');
```
- Queries on `WHERE extraction_date >= '2026-02-01'` only scan 1 partition.
- Write traffic unchanged (all goes to current month's partition).
- Add a read replica for analytics queries to avoid contention with the syncer.

### Syncer: Event-Driven via Pub/Sub
At 100K records/day, polling every 6 hours moves 25K records per sync — too slow.
Replace Cloud Workflows (synchronous) with Pub/Sub event-driven:

```
PostgreSQL trigger → Cloud SQL → Pub/Sub topic → Enricher Cloud Run Service
                                              → Syncer Cloud Run Service
```

Each write to `market_data` publishes a message; the syncer processes them in near-real-time.

## Real-Time Architecture

For real-time (< 5 min latency end-to-end):

1. **Extractor**: Continuous scraping loop (daemon Cloud Run Service, not Job) with 30s sleep between pages.
2. **Enricher**: Pub/Sub consumer — enriches each record as it arrives.
3. **Syncer**: Change Data Capture (CDC) via `pg_logical` replication slot → Debezium → Pub/Sub → analytics sink.
4. **Monitoring**: Cloud Monitoring custom metrics with alerting policy on "records processed per 5 min < threshold".

## Concurrency Safety

When 2 Cloud Workflows run simultaneously (e.g., trigger overlap):
- Each run uses a unique `execution_id` (UUID).
- The extractor writes to GCS with `execution_id` prefix → no collision.
- PostgreSQL upserts are idempotent (`ON CONFLICT DO UPDATE`) → duplicate records merge cleanly.
- The syncer uses `SELECT ... WHERE updated_at > last_sync_timestamp` → each run processes its own window.
- `sync_state` table records each sync run independently.
