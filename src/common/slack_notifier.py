"""
Reusable Slack notifier.
All services import notify() from here.
"""
from __future__ import annotations

import os
from enum import Enum
from typing import Any, Dict, Optional

import requests

from src.common.logger import get_logger

log = get_logger(__name__, service="slack_notifier")


class Severity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


_ICONS = {
    Severity.INFO: "",
    Severity.WARNING: "⚠️",
    Severity.CRITICAL: "",
}


def _get_webhook() -> str:
    return os.getenv("SLACK_WEBHOOK_URL", os.getenv("SLACK_WEBHOOK", ""))


def notify(
    message: str,
    severity: Severity = Severity.INFO,
    execution_id: Optional[str] = None,
    fields: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Send a structured Slack notification.
    Returns True on success, False on failure (never raises).
    """
    webhook = _get_webhook()
    if not webhook:
        log.warning("SLACK_WEBHOOK_URL not set — skipping notification")
        return False

    icon = _ICONS.get(severity, "")
    lines = [f"{icon} *[{severity.value}]* {message}"]

    if execution_id:
        lines.append(f"• execution_id: `{execution_id}`")

    if fields:
        for k, v in fields.items():
            lines.append(f"• {k}: `{v}`")

    payload = {"text": "\n".join(lines)}

    try:
        r = requests.post(webhook, json=payload, timeout=10)
        r.raise_for_status()
        return True
    except Exception as exc:
        log.warning("Slack notification failed", error=str(exc))
        return False


# Convenience wrappers
def notify_info(message: str, execution_id: Optional[str] = None, **fields: Any) -> bool:
    return notify(message, Severity.INFO, execution_id=execution_id, fields=fields or None)


def notify_warning(message: str, execution_id: Optional[str] = None, **fields: Any) -> bool:
    return notify(message, Severity.WARNING, execution_id=execution_id, fields=fields or None)


def notify_critical(message: str, execution_id: Optional[str] = None, **fields: Any) -> bool:
    return notify(message, Severity.CRITICAL, execution_id=execution_id, fields=fields or None)
