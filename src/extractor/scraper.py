"""
Playwright-based async scraper for MercadoLibre Colombia e-bike listings.

Improvements over v1:
  - User-Agent rotation across a pool of real browser UAs
  - Exponential backoff with jitter on transient failures
  - Page-level checkpointing: resumes from last successful page
  - Structured logging via src.common.logger
  - Slack alerts on structural changes and blocks
"""
from __future__ import annotations

import asyncio
import json
import os
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from playwright.async_api import async_playwright, Page

from src.common.config import cfg
from src.common.logger import get_logger
from src.common.slack_notifier import notify_warning, notify_critical
from src.extractor.checkpoint import (
    checkpoint_path as _checkpoint_path,
    load_checkpoint as _load_checkpoint,
    save_checkpoint as _save_checkpoint,
    delete_checkpoint as _delete_checkpoint,
)
from src.extractor.parsers import (
    clean_record,
    is_ad_url,
    parse_price,
    stable_external_id,
)

log = get_logger(__name__, service="extractor")

BASE_URL = "https://listado.mercadolibre.com.co/bicicleta-electrica"

SELECTORS = [
    "li.ui-search-layout__item",
    "ol.ui-search-layout li",
    "div.ui-search-result__wrapper",
    "div.ui-search-result",
]

CHALLENGE_MARKERS = [
    "ui-empty-state",
    "Hubo un error accediendo a esta pagina",
    "This page requires JavaScript",
    "verifyChallenge",
    "_bmstate",
    "_bmc",
    "account-verification",
]

_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = { runtime: {} };
Object.defineProperty(navigator, 'languages', {get: () => ['es-CO', 'es']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
"""


# ── Backoff ──────────────────────────────────────────────────────────────────

async def _backoff_sleep(attempt: int, execution_id: Optional[str] = None) -> None:
    """Exponential backoff with full jitter: delay ∈ [0, min(cap, base*2^attempt)]."""
    base = cfg.scraping.backoff_base_s
    cap = cfg.scraping.backoff_max_s
    delay = min(cap, base * (2 ** attempt)) * random.random()
    log.warning(
        "Rate-limit/block detected — applying exponential backoff",
        attempt=attempt + 1,
        delay_s=round(delay, 2),
        execution_id=execution_id,
    )
    notify_warning(
        "Rate limiting / block detected in extractor",
        execution_id=execution_id,
        attempt=attempt + 1,
        delay_s=round(delay, 2),
    )
    await asyncio.sleep(delay)


# ── Debug helpers ────────────────────────────────────────────────────────────

async def _save_debug(page: Page, html: str, tag: str = "") -> None:
    try:
        await page.screenshot(path=f"debug_meli{tag}.png", full_page=True)
    except Exception:
        pass
    try:
        Path(f"debug_meli{tag}.html").write_text(html, encoding="utf-8")
    except Exception:
        pass


# ── Single-page scrape ───────────────────────────────────────────────────────

async def _scrape_page(
    page: Page,
    url: str,
    execution_id: Optional[str],
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Returns (items, is_blocked).
    is_blocked=True → caller must apply backoff and retry.
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=cfg.scraping.page_timeout_ms)
        await page.wait_for_timeout(2500)
    except Exception as exc:
        log.warning("Page load error", url=url, error=str(exc))
        return [], True

    current = page.url
    html = await page.content()

    # Block / challenge detection
    if "account-verification" in current or "verify" in current:
        await _save_debug(page, html, "_block")
        log.warning("SOFT_BLOCK: redirected to verification", redirected_to=current)
        return [], True

    if any(m in html for m in CHALLENGE_MARKERS):
        await _save_debug(page, html, "_challenge")
        log.warning("Challenge/CAPTCHA detected on page")
        return [], True

    # Resilience: try multiple selectors
    used: Optional[str] = None
    for sel in SELECTORS:
        try:
            await page.wait_for_selector(sel, timeout=10000)
            used = sel
            break
        except Exception:
            continue

    if not used:
        html_snap = await page.content()
        await _save_debug(page, html_snap, "_no_selector")
        page_title = None
        try:
            page_title = await page.title()
        except Exception:
            pass
        log.warning(
            "No result selector found — possible HTML structure change",
            page_title=page_title,
            current_url=page.url,
        )
        notify_warning(
            "Scraping structure change detected — no results selector matched",
            execution_id=execution_id,
            page_title=str(page_title),
            current_url=page.url,
        )
        return [], False  # structural change, not a temporary block

    nodes = await page.query_selector_all(used)
    items: List[Dict[str, Any]] = []
    skipped_ads = 0

    for node in nodes:
        try:
            title_el = await node.query_selector("a.poly-component__title")
            if not title_el:
                continue
            title = (await title_el.inner_text()).strip()
            if not title:
                continue

            url_item = await title_el.get_attribute("href")

            if is_ad_url(url_item):
                skipped_ads += 1
                continue

            price_el = await node.query_selector("span.andes-money-amount__fraction")
            price_txt = (await price_el.inner_text()).strip() if price_el else None
            price = parse_price(price_txt)

            location_raw: Optional[str] = None
            loc_el = await node.query_selector(
                "span.ui-search-item__group__element.ui-search-item__location"
            )
            if loc_el:
                location_raw = (await loc_el.inner_text()).strip()

            external_id = stable_external_id(
                source="mercadolibre",
                url=url_item,
                title=title,
                price=price,
                location_raw=location_raw,
            )

            record: Dict[str, Any] = {
                "external_id": external_id,
                "source": "mercadolibre",
                "title": title,
                "price": price,
                "vehicle_type": "e-bike",
                "location_raw": location_raw,
                "url": url_item,
                "extraction_date": datetime.now(timezone.utc).isoformat(),
            }
            clean_record(record)
            items.append(record)

        except Exception as exc:
            log.debug("Error parsing listing node", error=str(exc))
            continue

    log.info(
        "Page scraped",
        url=url,
        items=len(items),
        selector=used,
        skipped_ads=skipped_ads,
    )
    return items, False


# ── Main async entry ─────────────────────────────────────────────────────────

async def scrape_async(
    max_pages: int,
    headless: bool,
    execution_id: str,
) -> List[Dict[str, Any]]:

    last_done_page, results = _load_checkpoint(execution_id)
    if last_done_page >= 0:
        log.info(
            "Resuming from checkpoint",
            last_done_page=last_done_page,
            accumulated_records=len(results),
        )

    ua_pool = cfg.scraping.user_agents

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)

        ua = random.choice(ua_pool)
        log.info("Selected User-Agent", user_agent=ua[:80])

        context = await browser.new_context(
            locale="es-CO",
            viewport={"width": 1280, "height": 720},
            user_agent=ua,
        )
        page = await context.new_page()
        await page.add_init_script(_INIT_SCRIPT)

        for i in range(max_pages):
            if i <= last_done_page:
                log.info("Skipping already-checkpointed page", page_index=i)
                continue

            url = BASE_URL if i == 0 else f"{BASE_URL}_Desde_{i * 50 + 1}"
            log.info("Scraping page", page_num=i + 1, total=max_pages, url=url)

            attempt = 0
            page_items: List[Dict[str, Any]] = []
            blocked = True

            while attempt < cfg.scraping.max_retries:
                page_items, blocked = await _scrape_page(page, url, execution_id)
                if not blocked:
                    break
                attempt += 1
                if attempt < cfg.scraping.max_retries:
                    await _backoff_sleep(attempt, execution_id)
                    # Rotate UA and create fresh context on each retry
                    ua = random.choice(ua_pool)
                    log.info("Rotating User-Agent", new_ua=ua[:80])
                    await context.close()
                    context = await browser.new_context(
                        locale="es-CO",
                        viewport={"width": 1280, "height": 720},
                        user_agent=ua,
                    )
                    page = await context.new_page()
                    await page.add_init_script(_INIT_SCRIPT)

            if blocked:
                notify_critical(
                    "Extractor blocked after all retries — stopping early",
                    execution_id=execution_id,
                    page=i + 1,
                    max_retries=cfg.scraping.max_retries,
                )
                log.error(
                    "Giving up on page after exhausting retries",
                    page=i + 1,
                    max_retries=cfg.scraping.max_retries,
                )
                break

            results.extend(page_items)
            _save_checkpoint(execution_id, i, results)
            log.info("Checkpoint saved", page=i, total_records=len(results))

            if i < max_pages - 1:
                sleep_s = random.uniform(cfg.scraping.base_sleep_s, cfg.scraping.max_sleep_s)
                await asyncio.sleep(sleep_s)

        await browser.close()

    _delete_checkpoint(execution_id)
    log.info("Scraping complete", total_records=len(results))
    return results


def scrape(
    max_pages: int = 3,
    headless: bool = True,
    execution_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Synchronous entry point used by main.py and the pipeline."""
    if execution_id is None:
        execution_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    _max_pages = int(os.getenv("MAX_PAGES", str(max_pages)))
    _headless = os.getenv("HEADLESS", "true").lower() == "true"

    return asyncio.run(scrape_async(_max_pages, _headless, execution_id))


if __name__ == "__main__":
    data = scrape(max_pages=2, headless=False)
    print(f"\nTotal records: {len(data)}")
    for item in data[:3]:
        print(item)

    Path("staging").mkdir(exist_ok=True)
    out = f"staging/scraped_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json"
    Path(out).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved to {out}")
