"""Unit tests for scraper checkpointing logic (no playwright needed)."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

# Import from checkpoint.py directly — no playwright dependency
from src.extractor.checkpoint import (
    checkpoint_path,
    delete_checkpoint,
    load_checkpoint,
    save_checkpoint,
)


class TestCheckpointing:
    def test_save_and_load(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            items = [{"external_id": "a", "title": "Bike A"}]
            save_checkpoint("exec-001", 2, items)
            last_page, loaded = load_checkpoint("exec-001")
        assert last_page == 2
        assert loaded == items

    def test_load_nonexistent_returns_defaults(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            last_page, items = load_checkpoint("nonexistent")
        assert last_page == -1
        assert items == []

    def test_delete_removes_file(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            save_checkpoint("exec-del", 1, [])
            p = checkpoint_path("exec-del")
            assert p.exists()
            delete_checkpoint("exec-del")
            assert not p.exists()

    def test_delete_nonexistent_does_not_raise(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            delete_checkpoint("never-existed")  # Should not raise

    def test_checkpoint_accumulates_across_pages(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            items_p0 = [{"external_id": "a"}]
            items_p1 = [{"external_id": "a"}, {"external_id": "b"}]
            save_checkpoint("exec-acc", 0, items_p0)
            save_checkpoint("exec-acc", 1, items_p1)
            last_page, loaded = load_checkpoint("exec-acc")
        assert last_page == 1
        assert len(loaded) == 2

    def test_corrupted_checkpoint_returns_defaults(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            p = tmp_path / "corrupted.json"
            p.write_text("NOT_VALID_JSON", encoding="utf-8")
            with patch("src.extractor.checkpoint.checkpoint_path", return_value=p):
                last_page, items = load_checkpoint("corrupted")
        assert last_page == -1
        assert items == []

    def test_checkpoint_file_is_valid_json(self, tmp_path):
        with patch("src.extractor.checkpoint.cfg") as mock_cfg:
            mock_cfg.scraping.checkpoint_dir = str(tmp_path)
            rows = [{"external_id": "x", "price": 1000.0}]
            save_checkpoint("exec-json", 5, rows)
            p = checkpoint_path("exec-json")
            content = json.loads(p.read_text())
        assert content["last_page"] == 5
        assert content["items"] == rows
