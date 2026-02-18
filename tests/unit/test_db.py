"""Unit tests for src/common/db.py"""
import json
from unittest.mock import MagicMock, patch, call

import pytest

from src.common.db import insert_pipeline_log, upsert_market_data


class TestUpsertMarketData:
    def test_deduplicates_by_external_id(self, mock_conn):
        rows = [
            {"external_id": "a", "source": "ml", "title": "t1", "price": 1000.0},
            {"external_id": "a", "source": "ml", "title": "t1_dup", "price": 1000.0},
            {"external_id": "b", "source": "ml", "title": "t2", "price": 2000.0},
        ]
        with patch("src.common.db.execute_values") as mock_ev:
            upsert_market_data(mock_conn, rows)
            args = mock_ev.call_args[0]
            values = args[2]
            # Only 2 unique external_ids should remain
            assert len(values) == 2

    def test_skips_rows_without_external_id(self, mock_conn):
        rows = [
            {"external_id": None, "source": "ml", "title": "no id"},
            {"external_id": "valid", "source": "ml", "title": "has id"},
        ]
        with patch("src.common.db.execute_values") as mock_ev:
            upsert_market_data(mock_conn, rows)
            args = mock_ev.call_args[0]
            values = args[2]
            assert len(values) == 1

    def test_commits_after_upsert(self, mock_conn):
        rows = [{"external_id": "x", "source": "ml", "title": "t"}]
        with patch("src.common.db.execute_values"):
            upsert_market_data(mock_conn, rows)
        mock_conn.commit.assert_called_once()

    def test_empty_rows_list(self, mock_conn):
        with patch("src.common.db.execute_values") as mock_ev:
            upsert_market_data(mock_conn, [])
            mock_ev.assert_not_called()


class TestInsertPipelineLog:
    def test_inserts_with_all_fields(self, mock_conn):
        insert_pipeline_log(
            mock_conn,
            execution_id="exec-123",
            service="extractor",
            status="success",
            processed=100,
            failed=0,
            duration_seconds=5.0,
            metrics=json.dumps({"records": 100}),
            error_details=None,
        )
        cursor = mock_conn.cursor.return_value.__enter__.return_value
        cursor.execute.assert_called_once()
        call_args = cursor.execute.call_args
        # call_args is (positional_args_tuple, kwargs_dict)
        positional = call_args[0]
        sql_str = positional[0]
        params = positional[1]
        assert "pipeline_logs" in sql_str
        assert params[0] == "exec-123"

    def test_commits_after_insert(self, mock_conn):
        insert_pipeline_log(
            mock_conn,
            execution_id="exec-456",
            service="syncer",
            status="error",
            processed=0,
            failed=5,
            duration_seconds=2.0,
        )
        mock_conn.commit.assert_called_once()
