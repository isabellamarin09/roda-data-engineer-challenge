"""
Data cleaning and normalization for raw scraped records.
Kept separate from scraping logic so it can be unit-tested independently.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


# ── Price normalisation ──────────────────────────────────────────────────────

_PRICE_STRIP = re.compile(r"[^\d,.]")


def parse_price(text: Optional[str]) -> Optional[float]:
    """
    Handle Colombian peso formats:
      '$ 3.299.900'  → 3299900.0
      '3,299,900'    → 3299900.0
      '3299900'      → 3299900.0
    """
    if not text:
        return None
    t = _PRICE_STRIP.sub("", text.strip())
    # Remove thousands separators (dots or commas before 3-digit groups)
    # Detect format: if there are dots AND the last group after the last dot
    # is exactly 3 digits, treat dots as thousand separators.
    if "." in t and "," not in t:
        parts = t.split(".")
        if all(len(p) == 3 for p in parts[1:]):
            t = t.replace(".", "")
    elif "," in t and "." not in t:
        parts = t.split(",")
        if all(len(p) == 3 for p in parts[1:]):
            t = t.replace(",", "")
    # At this point t should be a plain integer or float string
    t = t.replace(",", "").replace(".", "")
    try:
        return float(t) if t else None
    except ValueError:
        return None


# ── Location normalisation ───────────────────────────────────────────────────

def normalize_location(raw: Optional[str]) -> str:
    """
    'Antonio Nariño / Bogotá'  → 'Antonio Nariño, Bogotá, Colombia'
    'Medellín'                 → 'Medellín, Colombia'
    ''                         → ''
    """
    s = (raw or "").strip()
    if not s:
        return ""
    # Replace slash separator used by MercadoLibre
    if "/" in s:
        parts = [p.strip() for p in s.split("/", 1) if p.strip()]
        s = ", ".join(parts)
    if "colombia" not in s.lower():
        s = f"{s}, Colombia"
    return s


# ── external_id generation ───────────────────────────────────────────────────

_AD_URL_MARKERS = [
    "mclics/clicks/external",
    "click1.mercadolibre",
    "click2.mercadolibre",
    "click3.mercadolibre",
]


def is_ad_url(url: Optional[str]) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    u = url.lower()
    return any(m in u for m in _AD_URL_MARKERS)


def stable_external_id(
    source: str,
    url: Optional[str],
    title: str,
    price: Optional[float],
    location_raw: Optional[str],
) -> str:
    """
    Prefer URL-based ID (stable across re-scrapes).
    Fall back to hash of (title, price, location) when URL is absent.
    """
    if isinstance(url, str) and url.strip():
        parsed = urlparse(url.strip())
        base = f"{parsed.netloc}{parsed.path}".lower().strip()
        if base:
            return f"{source}:{base}"

    key = f"{title}|{price}|{location_raw}".lower().strip()
    h = hashlib.sha1(key.encode()).hexdigest()[:16]
    return f"{source}:hash:{h}"


# ── Record validation ────────────────────────────────────────────────────────

REQUIRED_FIELDS = {"external_id", "source", "title"}


def validate_record(record: Dict[str, Any]) -> List[str]:
    """Return a list of validation errors (empty = valid)."""
    errors: List[str] = []
    for field in REQUIRED_FIELDS:
        if not record.get(field):
            errors.append(f"missing required field: {field}")
    price = record.get("price")
    if price is not None and (not isinstance(price, (int, float)) or price < 0):
        errors.append(f"invalid price: {price}")
    return errors


def clean_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Apply all normalization rules to a raw record in-place."""
    # Re-parse price in case it came in as a raw string
    if isinstance(record.get("price"), str):
        record["price"] = parse_price(record["price"])
    # Normalise location
    if record.get("location_raw"):
        record["location_raw"] = record["location_raw"].strip()
    # Strip whitespace from text fields
    for field in ("title", "source", "vehicle_type"):
        if isinstance(record.get(field), str):
            record[field] = record[field].strip()
    return record
