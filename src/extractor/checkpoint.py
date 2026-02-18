"""
Page-level checkpointing for the scraper.
Kept in a separate module so it can be imported and tested without playwright.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from src.common.config import cfg


def checkpoint_path(execution_id: str) -> Path:
    d = Path(cfg.scraping.checkpoint_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{execution_id}.json"


def load_checkpoint(execution_id: str) -> Tuple[int, List[Dict[str, Any]]]:
    """Return (last_completed_page_index, accumulated_items). (-1, []) if none."""
    p = checkpoint_path(execution_id)
    if not p.exists():
        return -1, []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return int(data.get("last_page", -1)), data.get("items", [])
    except Exception:
        return -1, []


def save_checkpoint(
    execution_id: str, last_page: int, items: List[Dict[str, Any]]
) -> None:
    p = checkpoint_path(execution_id)
    p.write_text(
        json.dumps({"last_page": last_page, "items": items}, ensure_ascii=False),
        encoding="utf-8",
    )


def delete_checkpoint(execution_id: str) -> None:
    p = checkpoint_path(execution_id)
    if p.exists():
        p.unlink()
