# Scraping Strategy

## Target

**MercadoLibre Colombia** — category: vehículos eléctricos (e-bikes, e-scooters, motos eléctricas).
URL pattern: `https://listado.mercadolibre.com.co/motos-y-accesorios/motos/electricas/_Desde_{N}`

## Why Playwright

MercadoLibre renders listing cards via React. An HTML-only scraper (BeautifulSoup/requests) only sees the SSR skeleton; the actual `.andes-card` elements are injected by JavaScript after hydration. Playwright waits for `networkidle` before extracting, ensuring all cards are present.

Alternative considered: reverse-engineering the internal `/polycard` or `search` API. These endpoints require rotating CSRF tokens and authenticated sessions — the maintenance burden is high because tokens change with deployments. Playwright is slower but significantly more stable.

## Anti-Bot Evasion

### User-Agent Rotation
Pool of 5 real browser UAs configured in `src/common/config.py`:
- Chrome 122 / macOS
- Chrome 121 / Windows
- Chrome 120 / Linux
- Safari 17.2 / macOS
- Firefox 123 / Windows

A new UA is selected with `random.choice()` on every retry attempt. The browser context is recreated on each retry to clear cookies and fingerprint state.

### WebDriver Detection
```python
await page.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
```
This removes the `navigator.webdriver=true` flag that Playwright sets by default and that most bot-detection scripts check first.

### Request Delays
Between pages: `sleep(base_sleep_s + random() * (max_sleep_s - base_sleep_s))` = 1.2–2.5s jitter.
This mimics human reading speed and avoids constant-interval patterns that rate limiters detect.

## Exponential Backoff

When a page load fails (timeout or HTTP error):

```
delay = min(backoff_max_s, backoff_base_s * 2^attempt) * random()
     = min(60, 2.0 * 2^attempt) * random()
```

Attempts: 0→~1s, 1→~2s, 2→~8s, 3→~16s (max 3 retries per page).
On retry: rotate UA, recreate browser context, close old context.

After exhausting all retries: `notify_critical()` to Slack + stop scraping.

## Checkpointing

Every successful page write is checkpointed:
```json
{"last_page": 3, "items_count": 72, "execution_id": "abc123"}
```

Stored in: `staging/checkpoints/{execution_id}.json`

On startup, `load_checkpoint(execution_id)` resumes from `last_page + 1`. The checkpoint is deleted only on clean completion. If the process dies mid-run, the next execution (same `execution_id`) picks up exactly where it left off without duplicating already-collected items (they're merged by `external_id`).

## Structural Change Detection

After loading each page, the scraper counts `.andes-card` elements. If the count is below `EXPECTED_MIN_CARDS` (default: 5):

1. `notify_warning()` → Slack message with page number and actual count.
2. The page HTML is logged (truncated to 2000 chars) for debugging.
3. If 3+ consecutive pages return 0 cards: `notify_critical()` + abort.

This catches full redesigns and URL schema changes immediately.

## Data Volume

Typical run (3 pages, 48 items/page): **~144 records** in ~4 minutes.
Maximum with `MAX_PAGES=10`: ~480 records in ~14 minutes.

## Known Limitations

1. **No proxy support**: Currently relies on the Cloud Run job's outbound IP. MercadoLibre blocks residential IPs more aggressively than cloud IPs. If needed, add `--proxy-server` to Playwright browser args and configure via `PLAYWRIGHT_PROXY_URL` env var.
2. **No CAPTCHA solving**: If a CAPTCHA appears, the scraper detects the absence of cards and alerts. Manual intervention or proxy rotation is required.
3. **Pagination limit**: ML shows max 1000 results per search query. For >1000 records, add sub-category queries (e.g., filter by price range or brand).
4. **Location data**: ~30% of listings have `location_raw=null` in the listing card. The enricher performs a secondary HTTP request to the listing page to extract location from the JSON-LD data.
