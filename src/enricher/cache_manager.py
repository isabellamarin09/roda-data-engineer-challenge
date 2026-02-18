"""
JSON-file cache with TTL support and guaranteed persistence.

Fixes over v1:
  - save() is now called automatically on every set() (write-through)
  - TTL-based expiry: entries older than cache_ttl_s are treated as misses
  - Hit/miss counters exposed for metrics reporting
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Optional, Tuple

from src.common.config import cfg
from src.common.logger import get_logger

log = get_logger(__name__, service="enricher")


class JsonCache:
    """
    Persistent JSON cache with TTL.

    Each entry is stored as:
        { "value": <data>, "ts": <unix_timestamp> }
    """

    def __init__(self, path: str, ttl_s: Optional[int] = None):
        self.path = path
        self.ttl_s = ttl_s if ttl_s is not None else cfg.enricher.cache_ttl_s
        self._data: Dict[str, Dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0

        dir_ = os.path.dirname(path)
        if dir_:
            os.makedirs(dir_, exist_ok=True)
        self._load()

    # ── Internal ─────────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not os.path.exists(self.path):
            self._data = {}
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f) or {}
            # Support old format (plain values) and new format (wrapped with ts)
            migrated: Dict[str, Dict[str, Any]] = {}
            for k, v in raw.items():
                if isinstance(v, dict) and "ts" in v:
                    migrated[k] = v
                else:
                    migrated[k] = {"value": v, "ts": time.time()}
            self._data = migrated
        except Exception as exc:
            log.warning("Cache load failed — starting empty", error=str(exc))
            self._data = {}

    def save(self) -> None:
        """Atomically persist cache to disk."""
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception as exc:
            log.warning("Cache save failed", error=str(exc))

    # ── Public API ────────────────────────────────────────────────────────────

    def get(self, key: str) -> Optional[Any]:
        entry = self._data.get(key)
        if entry is None:
            self.misses += 1
            return None
        age = time.time() - entry.get("ts", 0)
        if age > self.ttl_s:
            self.misses += 1
            del self._data[key]
            return None
        self.hits += 1
        return entry["value"]

    def set(self, key: str, value: Any) -> None:
        self._data[key] = {"value": value, "ts": time.time()}
        self.save()  # write-through — always persisted immediately

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0

    def stats(self) -> Dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hit_rate, 4),
            "total_entries": len(self._data),
        }
