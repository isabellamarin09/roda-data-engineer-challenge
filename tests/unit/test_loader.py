"""Unit tests for src/enricher/loader.py"""
import json
from unittest.mock import MagicMock, patch

import pytest

from src.enricher.loader import load_jsonl, load_to_postgres


class TestLoadJsonl:
    def test_reads_valid_jsonl(self, tmp_path):
        path = tmp_path / "data.jsonl"
        path.write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")
        rows = load_jsonl(str(path))
        assert len(rows) == 2
        assert rows[0] == {"a": 1}
        assert rows[1] == {"b": 2}

    def test_skips_blank_lines(self, tmp_path):
        path = tmp_path / "data.jsonl"
        path.write_text('{"a": 1}\n\n{"b": 2}\n\n', encoding="utf-8")
        rows = load_jsonl(str(path))
        assert len(rows) == 2

    def test_empty_file_returns_empty_list(self, tmp_path):
        path = tmp_path / "empty.jsonl"
        path.write_text("", encoding="utf-8")
        rows = load_jsonl(str(path))
        assert rows == []


class TestLoadToPostgres:
    def _make_rows(self, n=3):
        return [
            {"external_id": f"id:{i}", "source": "ml", "title": f"T{i}", "price": float(i * 1000)}
            for i in range(n)
        ]

    def test_returns_row_count(self):
        rows = self._make_rows(5)
        with patch("src.enricher.loader.get_conn") as mock_gc, \
             patch("src.enricher.loader.upsert_market_data") as mock_upsert, \
             patch("src.enricher.loader.insert_pipeline_log") as mock_log:
            mock_gc.return_value = MagicMock()
            result = load_to_postgres(rows, execution_id="exec-1")
        assert result == 5

    def test_calls_upsert_with_rows(self):
        rows = self._make_rows(3)
        mock_conn = MagicMock()
        with patch("src.enricher.loader.get_conn", return_value=mock_conn), \
             patch("src.enricher.loader.upsert_market_data") as mock_upsert, \
             patch("src.enricher.loader.insert_pipeline_log"):
            load_to_postgres(rows, execution_id="exec-2")
        mock_upsert.assert_called_once_with(mock_conn, rows)

    def test_logs_pipeline_entry(self):
        rows = self._make_rows(2)
        mock_conn = MagicMock()
        with patch("src.enricher.loader.get_conn", return_value=mock_conn), \
             patch("src.enricher.loader.upsert_market_data"), \
             patch("src.enricher.loader.insert_pipeline_log") as mock_log:
            load_to_postgres(rows, execution_id="exec-3", duration_seconds=1.5)
        mock_log.assert_called_once()
        call_kwargs = mock_log.call_args
        assert call_kwargs[1]["execution_id"] == "exec-3"
        assert call_kwargs[1]["service"] == "enricher"
        assert call_kwargs[1]["status"] == "success"

    def test_returns_zero_for_empty_rows(self):
        with patch("src.enricher.loader.get_conn"), \
             patch("src.enricher.loader.upsert_market_data") as mock_upsert:
            result = load_to_postgres([], execution_id="exec-empty")
        assert result == 0
        mock_upsert.assert_not_called()

    def test_closes_connection_on_success(self):
        rows = self._make_rows(1)
        mock_conn = MagicMock()
        with patch("src.enricher.loader.get_conn", return_value=mock_conn), \
             patch("src.enricher.loader.upsert_market_data"), \
             patch("src.enricher.loader.insert_pipeline_log"):
            load_to_postgres(rows, execution_id="exec-close")
        mock_conn.close.assert_called_once()

    def test_closes_connection_on_error(self):
        rows = self._make_rows(1)
        mock_conn = MagicMock()
        with patch("src.enricher.loader.get_conn", return_value=mock_conn), \
             patch("src.enricher.loader.upsert_market_data", side_effect=RuntimeError("DB down")), \
             patch("src.enricher.loader.insert_pipeline_log"):
            with pytest.raises(RuntimeError):
                load_to_postgres(rows, execution_id="exec-err")
        mock_conn.close.assert_called_once()
