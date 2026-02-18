"""
Structured JSON logger compatible with Google Cloud Logging.
All services use this instead of print().
"""
import json
import logging
import sys
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, Optional


class JsonFormatter(logging.Formatter):
    """Formats log records as JSON for Cloud Logging ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        log: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": record.levelname,
            "message": record.getMessage(),
            "service": getattr(record, "service", "pipeline"),
            "logger": record.name,
        }

        if hasattr(record, "execution_id"):
            log["execution_id"] = record.execution_id
        if hasattr(record, "extra_fields"):
            log.update(record.extra_fields)
        if record.exc_info:
            log["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            log["stack_info"] = self.formatStack(record.stack_info)

        return json.dumps(log, ensure_ascii=False, default=str)


def get_logger(
    name: str,
    service: str = "pipeline",
    level: int = logging.INFO,
) -> "PipelineLogger":
    """Return a structured logger bound to a service name."""
    return PipelineLogger(name=name, service=service, level=level)


class PipelineLogger:
    """
    Thin wrapper that adds execution_id and extra_fields to every log record.
    """

    def __init__(self, name: str, service: str = "pipeline", level: int = logging.INFO):
        self._logger = logging.getLogger(name)
        self._service = service
        self._execution_id: Optional[str] = None

        if not self._logger.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(JsonFormatter())
            self._logger.addHandler(handler)
            self._logger.setLevel(level)
            self._logger.propagate = False

    def bind(self, execution_id: str) -> "PipelineLogger":
        """Return a copy bound to a specific execution_id."""
        clone = PipelineLogger(
            name=self._logger.name,
            service=self._service,
            level=self._logger.level,
        )
        clone._execution_id = execution_id
        return clone

    def _emit(self, level: int, msg: str, **kwargs: Any) -> None:
        extra: Dict[str, Any] = {"service": self._service}
        if self._execution_id:
            extra["execution_id"] = self._execution_id
        if kwargs:
            extra["extra_fields"] = kwargs
        self._logger.log(level, msg, extra=extra)

    def debug(self, msg: str, **kwargs: Any) -> None:
        self._emit(logging.DEBUG, msg, **kwargs)

    def info(self, msg: str, **kwargs: Any) -> None:
        self._emit(logging.INFO, msg, **kwargs)

    def warning(self, msg: str, **kwargs: Any) -> None:
        self._emit(logging.WARNING, msg, **kwargs)

    def error(self, msg: str, **kwargs: Any) -> None:
        self._emit(logging.ERROR, msg, **kwargs)

    def critical(self, msg: str, **kwargs: Any) -> None:
        self._emit(logging.CRITICAL, msg, **kwargs)

    def exception(self, msg: str, **kwargs: Any) -> None:
        kwargs["traceback"] = traceback.format_exc()
        self._emit(logging.ERROR, msg, **kwargs)
