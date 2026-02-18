"""Unit tests for the Slack notifier module."""
from unittest.mock import MagicMock, patch

import pytest

from src.common.slack_notifier import (
    Severity,
    notify,
    notify_critical,
    notify_info,
    notify_warning,
)


class TestNotify:
    def _mock_post(self, status_code=200):
        resp = MagicMock()
        resp.status_code = status_code
        resp.raise_for_status = MagicMock()
        return resp

    def test_returns_false_when_no_webhook(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("os.getenv", return_value=""):
                result = notify("test message")
        assert result is False

    def test_sends_post_when_webhook_set(self):
        with patch("src.common.slack_notifier._get_webhook", return_value="https://hooks.slack.com/test"), \
             patch("requests.post", return_value=self._mock_post()) as mock_post:
            result = notify("Pipeline done", Severity.INFO)
        assert result is True
        mock_post.assert_called_once()

    def test_message_contains_severity(self):
        captured = {}
        def fake_post(url, json, timeout):
            captured["json"] = json
            r = MagicMock()
            r.raise_for_status = MagicMock()
            return r

        with patch("src.common.slack_notifier._get_webhook", return_value="https://hooks.slack.com/test"), \
             patch("requests.post", side_effect=fake_post):
            notify("Test", Severity.CRITICAL)

        assert "CRITICAL" in captured["json"]["text"]

    def test_message_includes_execution_id(self):
        captured = {}
        def fake_post(url, json, timeout):
            captured["json"] = json
            r = MagicMock()
            r.raise_for_status = MagicMock()
            return r

        with patch("src.common.slack_notifier._get_webhook", return_value="https://hooks.slack.com/test"), \
             patch("requests.post", side_effect=fake_post):
            notify("Test", execution_id="exec-xyz")

        assert "exec-xyz" in captured["json"]["text"]

    def test_returns_false_on_request_exception(self):
        import requests
        with patch("src.common.slack_notifier._get_webhook", return_value="https://hooks.slack.com/test"), \
             patch("requests.post", side_effect=requests.exceptions.ConnectionError("fail")):
            result = notify("test")
        assert result is False

    def test_notify_info_wrapper(self):
        with patch("src.common.slack_notifier.notify") as mock_notify:
            mock_notify.return_value = True
            notify_info("info msg", execution_id="e1")
            mock_notify.assert_called_once()
            assert mock_notify.call_args[0][1] == Severity.INFO

    def test_notify_warning_wrapper(self):
        with patch("src.common.slack_notifier.notify") as mock_notify:
            mock_notify.return_value = True
            notify_warning("warn msg")
            assert mock_notify.call_args[0][1] == Severity.WARNING

    def test_notify_critical_wrapper(self):
        with patch("src.common.slack_notifier.notify") as mock_notify:
            mock_notify.return_value = True
            notify_critical("critical msg")
            assert mock_notify.call_args[0][1] == Severity.CRITICAL
