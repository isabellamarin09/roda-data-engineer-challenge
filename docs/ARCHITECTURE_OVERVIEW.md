# Architecture Overview

## What This System Does

Automated market intelligence pipeline for e-bikes in Colombia. Scrapes MercadoLibre listings every 6 hours, enriches them with geolocation and weather data, scores competitiveness, and keeps two PostgreSQL tables synchronized bidirectionally.

---

## Pipeline Flow

```
┌─────────────────────────────────────────────────────────────────┐
│  Cloud Scheduler  (every 6 hours, America/Bogota)               │
└──────────────────────────┬──────────────────────────────────────┘
                           │ triggers
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│  Cloud Workflows  (roda-pipeline)                               │
│                                                                 │
│  Step 1 ──► Step 2 ──► Step 3 ──► Slack notification           │
│  Extractor   Enricher   Syncer    (start, each step, errors)    │
│                                                                 │
│  Error in any step → Slack CRITICAL + stop                      │
└──────┬──────────────────┬────────────────┬─────────────────────┘
       │                  │                │
       ▼                  ▼                ▼
┌────────────┐    ┌────────────┐    ┌────────────┐
│ Extractor  │    │  Enricher  │    │   Syncer   │
│ Cloud Run  │    │ Cloud Run  │    │ Cloud Run  │
│    Job     │    │    Job     │    │    Job     │
│            │    │            │    │            │
│ Playwright │    │ Nominatim  │    │ LWW Conf.  │
│ UA rotation│    │ Open-Meteo │    │ Resolution │
│ Exp backoff│    │ JSON Cache │    │ Atomic TX  │
│ Checkpoint │    │ Async x5   │    │ DLQ        │
│ CB detect  │    │ Circuit    │    │            │
│            │    │ Breaker    │    │            │
└─────┬──────┘    └─────┬──────┘    └─────┬──────┘
      │                 │                 │
      ▼                 ▼                 ▼
┌────────────┐  ┌────────────────────────────────┐
│    GCS     │  │         PostgreSQL 15           │
│  Staging   │  │                                │
│   JSONL    │  │  market_data  ◄──sync──►        │
│            │  │  market_data_analytics          │
└────────────┘  │  pipeline_logs                 │
                │  sync_conflicts                │
                │  sync_dlq                      │
                │  sync_state                    │
                └────────────────────────────────┘
                           │
                ┌──────────────────────┐
                │   JSON File Cache    │
                │  (geocode, TTL 7d)   │
                └──────────────────────┘
                           │
                ┌──────────────────────┐
                │   Cloud Logging      │
                │   + Slack Alerts     │
                └──────────────────────┘
```

---

## Component Breakdown

### 1. Extractor — `src/extractor/`

| What | How |
|------|-----|
| Target | MercadoLibre Colombia — e-bikes, e-scooters, motos eléctricas |
| Rendering | Playwright (Chromium) — site uses React, needs JS execution |
| Anti-bot | 5 real User-Agents rotated per retry, `navigator.webdriver=undefined` |
| Rate limiting | 1.2–2.5s random sleep between pages |
| Failures | Exponential backoff: `min(60s, 2^attempt) × random()`, max 3 retries |
| Checkpointing | After each successful page → `staging/checkpoints/{id}.json` |
| Change detection | Card count check per page → Slack WARNING if below threshold |
| Output | JSONL to local `examples/` + upload to GCS `staging/` |

### 2. Enricher — `src/enricher/`

| What | How |
|------|-----|
| APIs | Nominatim (geocoding, 1 req/s) + Open-Meteo (weather, 0.2s interval) |
| Rate limiting | Per-API `RateLimiter` (token bucket) |
| Circuit breaker | Opens after 5 consecutive failures, resets after 60s |
| Concurrency | `asyncio.Semaphore(5)` — 5 parallel workers, each blocks on its own rate limiter |
| Cache | Write-through JSON file, TTL 7 days, keyed by normalized location string |
| Degradation | If geo fails → skip row enrichment. If weather fails → geo-only data |
| Scoring | `competitiveness_score = (1 - percentile_rank(price)) × 100` |
| opportunity_flag | `score ≥ 70 AND rainfall ≤ 10mm AND city is not empty` |

### 3. Syncer — `src/syncer/`

| What | How |
|------|-----|
| Detection | Polling: `SELECT WHERE updated_at > last_sync_timestamp` |
| Strategy | Last-Write-Wins (LWW) by `updated_at` |
| Tie | `record_a` (market_data) always wins — deterministic |
| Null timestamps | Both NULL → Dead Letter Queue (`sync_dlq` table) |
| Atomicity | Single `conn.commit()` after both table writes |
| Logging | Every conflict logged to `sync_conflicts` with resolution strategy |

### 4. Common Infrastructure — `src/common/`

| Module | Purpose |
|--------|---------|
| `config.py` | Frozen dataclasses from env vars, Secret Manager fallback |
| `logger.py` | JSON structured logs, `execution_id` bound to every message |
| `slack_notifier.py` | INFO / WARNING / CRITICAL with icons and execution context |
| `circuit_breaker.py` | CLOSED → OPEN → HALF_OPEN state machine, thread-safe |
| `db.py` | Idempotent upserts (`ON CONFLICT DO UPDATE`), pipeline log inserts |

---

## Data Schema

```sql
market_data              -- Primary source (operational writes from pipeline)
market_data_analytics    -- Analytics replica (second sync endpoint)
sync_state               -- Timestamp of last successful sync
pipeline_logs            -- Execution history per service
sync_conflicts           -- All conflicts with resolution strategy
sync_dlq                 -- Irresolvable conflicts (both updated_at NULL)
```

**Key design decisions:**
- `external_id` = stable natural key (URL-based or SHA1 hash fallback)
- `data_hash` = SHA256 of price+title → detect changes without full comparison
- `sync_version` = increments per sync → foundation for optimistic locking
- All upserts idempotent → re-running the pipeline never creates duplicates

---

## Security

| Concern | Solution |
|---------|---------|
| DB password | Secret Manager (`PGPASSWORD_SECRET` env var) |
| Slack webhook | Secret Manager (`SLACK_WEBHOOK_URL_SECRET` env var) |
| SQL injection | psycopg2 parameterized queries only — no string interpolation |
| Service account | Least-privilege: only `cloudsql.client`, `storage.objectAdmin`, `secretmanager.secretAccessor` |
| Secrets in code | Zero hardcoded secrets — all via `config.py` → env vars → Secret Manager |

---

## CI/CD Flow (`cloudbuild.yaml`)

```
Push to main
     │
     ▼
Install deps → Run 124 unit tests
     │
     ├── FAIL → Build blocked, no deploy
     │
     └── PASS
          │
          ▼
     Build 3 Docker images (parallel)
          │
          ▼
     Push to Artifact Registry (parallel)
          │
          ▼
     Update Cloud Run Jobs (parallel)
```
