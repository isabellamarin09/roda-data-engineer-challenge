# Architecture Deep Dive

## Design Principles

1. **Idempotency everywhere**: Re-running any step produces the same result. PostgreSQL upserts use `ON CONFLICT (external_id) DO UPDATE`. The enricher cache is keyed by location string. The syncer uses `updated_at` timestamps, not sequence numbers.

2. **Graceful degradation over fail-fast**: If the weather API is down, the enricher writes the record with geo-only data. If geocoding fails, the record is written with raw price data. Only a complete Playwright failure stops the pipeline.

3. **Single atomic commit per sync cycle**: Both `market_data` and `market_data_analytics` writes (and the `sync_state` insert) happen before a single `conn.commit()`. A PostgreSQL crash mid-sync rolls back entirely — no partial state.

4. **Observability from day one**: Every function that touches external systems logs with `execution_id`. All logs are JSON. All errors trigger Slack.

---

## Component Architecture

### Extractor (`src/extractor/`)

```
main.py
  └── scraper.py                    # Core Playwright logic
        ├── checkpoint.py           # Page-level state persistence
        ├── parsers.py              # Data cleaning/normalization
        └── gcs_storage.py         # GCS upload
```

**State management**: The extractor is stateful within a run via `checkpoint.py`. Between runs, state is in GCS (the JSONL file). Checkpoints live in `staging/checkpoints/{execution_id}.json` and are deleted on clean completion.

**Scraper internals**:
```
for page in range(start_page, max_pages):
  try:
    browser_context = new_context(user_agent=random_ua())
    page.add_init_script("navigator.webdriver = undefined")
    page.goto(url, wait_until="networkidle")
    cards = page.query_selector_all(".andes-card")
    items = [_extract_card(c) for c in cards]
    save_checkpoint(execution_id, page, all_items)
  except (TimeoutError, PlaywrightError):
    delay = min(60, 2.0 * 2**attempt) * random()
    sleep(delay)
    rotate_ua()
    retry
```

### Enricher (`src/enricher/`)

```
run_enricher.py                     # Async orchestrator
  ├── transformer.py                # Enricher class
  │     ├── api_clients.py          # NominatimClient, OpenMeteoClient
  │     └── cache_manager.py       # JsonCache (write-through, TTL)
  ├── scorer.py                     # Competitiveness scoring
  └── loader.py                     # PostgreSQL persistence
```

**Async architecture**:
```python
async def _enrich_batch(rows, concurrency=5):
    sem = asyncio.Semaphore(concurrency)
    tasks = [_enrich_one(row, enricher, sem) for row in rows]
    return await asyncio.gather(*tasks)

async def _enrich_one(row, enricher, sem):
    async with sem:
        loop = asyncio.get_event_loop()
        # Blocking geo/weather calls run in thread pool
        enriched = await loop.run_in_executor(None, enricher.enrich_location, loc)
```

`asyncio.Semaphore(5)` limits concurrent threads. Each thread calls Nominatim/Open-Meteo synchronously with `time.sleep()` rate limiting. This pattern avoids the complexity of full async HTTP while still providing concurrency.

**Cache strategy**:
- Key: `normalized_location_string.lower()`
- Value: `{lat, lon, city, neighborhood, temperature_avg, rainfall_mm}`
- TTL: 7 days (location data is stable; weather is re-fetched each run for freshness)
- Write-through: `set()` calls `save()` immediately — survives process crashes

### Syncer (`src/syncer/`)

```
run_syncer.py                       # Entry point + Slack reporting
  └── sync_engine.py                # Main orchestrator
        ├── change_detector.py      # fetch_changed(), get_last_sync_timestamp()
        └── conflict_resolver.py    # resolve(), log_conflict(), send_to_dlq()
```

**Bidirectional sync algorithm**:
```
1. last_sync = get_last_sync_timestamp()
2. A = fetch_changed("market_data", since=last_sync)          → dict[ext_id → record]
3. B = fetch_changed("market_data_analytics", since=last_sync) → dict[ext_id → record]
4. common = keys(A) ∩ keys(B)                                 → conflicts
5. for ext_id in common:
     winner, strategy = resolve(A[ext_id], B[ext_id])
     if winner is None: DLQ; continue
     push winner to both tables
6. for ext_id in A - common: push A[ext_id] to analytics
7. for ext_id in B - common: push B[ext_id] to market_data
8. conn.commit()  ← single atomic commit
```

**Conflict resolution decision tree**:
```
both updated_at is None  →  DLQ ("null_timestamps")
only A has updated_at    →  A wins
only B has updated_at    →  B wins
A.updated_at > B.updated_at  →  A wins ("a_newer")
B.updated_at > A.updated_at  →  B wins ("b_newer")
equal updated_at         →  A wins ("tie") — deterministic
```

### Common (`src/common/`)

```
config.py       # Frozen dataclasses, loaded from env vars, singleton
logger.py       # JsonFormatter + PipelineLogger with .bind(execution_id)
slack_notifier.py  # notify(message, severity, execution_id, **fields)
db.py           # get_conn(), upsert_market_data(), insert_pipeline_log()
```

**Config singleton**: `Config.get()` returns the same instance across imports. All services do `from src.common.config import cfg`. No `os.getenv()` in business logic.

**Logger**: `get_logger(name, service)` returns a `PipelineLogger`. `.bind(execution_id=...)` returns a new logger with the ID embedded in every subsequent message. Output format:
```json
{"timestamp": "...", "severity": "INFO", "service": "syncer", "execution_id": "...", "message": "..."}
```

---

## Data Flow

```
MercadoLibre
    │
    │ Playwright (JS rendered)
    ▼
[scraped JSONL]  ──── GCS staging/{execution_id}.jsonl
    │
    │ Nominatim + Open-Meteo (async, cached)
    ▼
[enriched JSONL] ──── GCS staging/enriched_{execution_id}.jsonl
    │
    │ Competitiveness scoring (percentile rank)
    ▼
[scored JSONL]
    │
    │ PostgreSQL upsert (batch, ON CONFLICT DO UPDATE)
    ▼
market_data  ←──── Bidirectional sync ────→  market_data_analytics
                   (LWW by updated_at)
                   (atomic single commit)
                          │
                   sync_conflicts (log)
                   sync_dlq (irresolvable)
                   sync_state (timestamp)
```

---

## Database Schema

```sql
market_data          -- Primary table (operational)
market_data_analytics -- Analytics replica (second sync source)
sync_state           -- Last successful sync timestamp per source
pipeline_logs        -- Execution history (records, duration, errors)
sync_conflicts       -- Conflict log (all resolved + unresolved)
sync_dlq             -- Dead letter queue (null updated_at conflicts)
```

Key design decisions:
- `external_id` is the natural key (not UUID), stable across re-scrapes.
- `data_hash` stores SHA256 of price+title to detect changes without full comparison.
- `sync_version` increments on each sync — enables optimistic locking in future.
- `opportunity_flag` is computed (not stored raw): `comp >= 70 AND rain <= 10 AND city != ''`.

---

## Security Considerations

- All secrets (DB password, Slack webhook) are environment variables, never hardcoded.
- In GCP: use **Secret Manager** and reference secrets in Cloud Run env vars.
- PostgreSQL connection uses `connect_timeout=10` to fail fast on network issues.
- Slack webhook URL is read via `_get_webhook()` function that returns empty string (not None) when unset, preventing accidental POST to wrong URL.
- No user input is directly interpolated into SQL — all queries use psycopg2 parameterized queries (`%s` placeholders).

---

## Testing Strategy

```
tests/unit/          # 102 tests, no external dependencies
  test_parsers.py    # Price normalization, location parsing, ID generation
  test_enricher.py   # Cache TTL, write-through, graceful degradation
  test_syncer.py     # Conflict resolution, change detection, DLQ
  test_db.py         # Upsert idempotency, batch handling
  test_scraper.py    # Checkpoint save/load/delete (no Playwright needed)
  test_api_clients.py # Rate limiter, retry logic (httpx mocked)
  test_scorer.py     # Percentile rank, opportunity flag logic
  test_slack_notifier.py # Severity, webhook, wrappers

tests/integration/
  test_pipeline.py   # Requires PostgreSQL (auto-skipped if unavailable)
```

**Why `checkpoint.py` is separate from `scraper.py`**: `scraper.py` imports Playwright at module level. Importing `scraper.py` in tests would fail with `ModuleNotFoundError: playwright` in environments without a browser. Checkpoint logic (pure file I/O) was extracted to `checkpoint.py` so it can be tested independently.

**Coverage**: ~90% for business logic modules. Entry points (`main.py`, `run_enricher.py`, `run_syncer.py`) and Playwright-dependent code are excluded via `.coveragerc` — they require live infrastructure.
