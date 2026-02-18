"""Unit tests for syncer components."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, call, patch

import pytest

from src.syncer.conflict_resolver import resolve, send_to_dlq
from src.syncer.change_detector import fetch_changed, get_last_sync_timestamp


# ── Conflict resolver ─────────────────────────────────────────────────────────

class TestConflictResolver:
    def _make_record(self, ts_offset_seconds=0):
        base = datetime(2026, 2, 18, 12, 0, 0, tzinfo=timezone.utc)
        return {
            "external_id": "test:1",
            "source": "mercadolibre",
            "title": "Bike",
            "price": 1000.0,
            "updated_at": base + timedelta(seconds=ts_offset_seconds),
        }

    def test_newer_record_wins(self):
        old = self._make_record(ts_offset_seconds=0)
        new = self._make_record(ts_offset_seconds=60)
        winner, strategy = resolve("test:1", old, new)
        assert winner is new
        assert "b_newer" in strategy

    def test_older_record_loses(self):
        newer = self._make_record(ts_offset_seconds=100)
        older = self._make_record(ts_offset_seconds=0)
        winner, strategy = resolve("test:1", newer, older)
        assert winner is newer
        assert "a_newer" in strategy

    def test_tie_resolved_deterministically(self):
        same_ts = self._make_record(ts_offset_seconds=0)
        same_ts_2 = dict(same_ts)
        winner, strategy = resolve("test:1", same_ts, same_ts_2)
        assert winner is same_ts  # a wins on tie
        assert "tie" in strategy

    def test_both_null_timestamps_go_to_dlq(self):
        a = {"external_id": "x", "updated_at": None}
        b = {"external_id": "x", "updated_at": None}
        winner, strategy = resolve("x", a, b)
        assert winner is None
        assert "dlq" in strategy

    def test_only_b_has_timestamp(self):
        a = {"external_id": "x", "updated_at": None}
        b = {"external_id": "x", "updated_at": datetime.now(timezone.utc)}
        winner, strategy = resolve("x", a, b)
        assert winner is b

    def test_only_a_has_timestamp(self):
        a = {"external_id": "x", "updated_at": datetime.now(timezone.utc)}
        b = {"external_id": "x", "updated_at": None}
        winner, strategy = resolve("x", a, b)
        assert winner is a


# ── Change detector ───────────────────────────────────────────────────────────

class TestChangeDetector:
    def _build_cursor_mock(self, rows):
        cursor = MagicMock()
        cursor.__enter__ = MagicMock(return_value=cursor)
        cursor.__exit__ = MagicMock(return_value=False)
        cursor.fetchall.return_value = rows
        cursor.fetchone.return_value = rows[0] if rows else None
        return cursor

    def test_fetch_changed_returns_dict_keyed_by_external_id(self):
        # Build 21-column row matching COLUMNS order
        from src.syncer.change_detector import COLUMNS
        row_values = ["ext:1"] + [None] * (len(COLUMNS) - 1)
        cursor = self._build_cursor_mock([row_values])
        conn = MagicMock()
        conn.cursor.return_value = cursor

        since = datetime(2020, 1, 1, tzinfo=timezone.utc)
        result = fetch_changed(conn, "market_data", since)

        assert "ext:1" in result
        assert result["ext:1"]["external_id"] == "ext:1"

    def test_fetch_changed_empty_table(self):
        cursor = self._build_cursor_mock([])
        conn = MagicMock()
        conn.cursor.return_value = cursor

        result = fetch_changed(conn, "market_data", datetime(2020, 1, 1))
        assert result == {}

    def test_get_last_sync_returns_epoch_when_no_records(self):
        cursor = self._build_cursor_mock([None])
        cursor.fetchone.return_value = None
        conn = MagicMock()
        conn.cursor.return_value = cursor

        ts = get_last_sync_timestamp(conn)
        assert ts == datetime(1970, 1, 1)

    def test_get_last_sync_returns_stored_timestamp(self):
        expected = datetime(2026, 2, 17, 12, 0, 0)
        cursor = self._build_cursor_mock([(expected,)])
        cursor.fetchone.return_value = (expected,)
        conn = MagicMock()
        conn.cursor.return_value = cursor

        ts = get_last_sync_timestamp(conn)
        assert ts == expected


# ── DLQ ──────────────────────────────────────────────────────────────────────

class TestDLQ:
    def test_send_to_dlq_inserts_record(self):
        cursor = MagicMock()
        cursor.__enter__ = MagicMock(return_value=cursor)
        cursor.__exit__ = MagicMock(return_value=False)
        conn = MagicMock()
        conn.cursor.return_value = cursor

        send_to_dlq(conn, "ext:bad", {"data": "x"}, "null_timestamps")

        cursor.execute.assert_called_once()
        call_args = cursor.execute.call_args
        positional = call_args[0]
        sql_str = positional[0]
        params = positional[1]
        assert "sync_dlq" in sql_str
        assert "ext:bad" in params
