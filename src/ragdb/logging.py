"""Logging setup with optional sensitive-value redaction."""

import logging
import re
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.logging import RichHandler


_AUTHORIZATION = re.compile(r"(?i)(\bbearer\s+)[^\s,'\";]+")
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]+", re.IGNORECASE)


class RedactingFilter(logging.Filter):
    """Replace configured secret values before a record reaches handlers."""

    def __init__(self, sensitive_values: Iterable[str] = ()) -> None:
        super().__init__()
        self._sensitive_values = tuple(sorted(
            {value for value in sensitive_values if value}, key=len, reverse=True
        ))

    def _redact(self, message: str) -> str:
        for value in self._sensitive_values:
            message = message.replace(value, "***")
        message = _AUTHORIZATION.sub(r"\1***", message)
        return _URL_QUERY.sub(r"\1?***", message)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redact(record.getMessage())
        record.args = ()
        # Both Rich and logging.Formatter can otherwise reconstruct the raw exception.
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)
        if record.stack_info:
            record.stack_info = self._redact(record.stack_info)
        return True


def close_file_handlers() -> None:
    """Release only our own account log files before switching or removing an account."""
    root = logging.getLogger()
    for handler in tuple(root.handlers):
        if isinstance(handler, RotatingFileHandler) and any(
            isinstance(item, RedactingFilter) for item in handler.filters
        ):
            root.removeHandler(handler)
            handler.close()


def configure_logging(
    level: str = "INFO",
    log_file: Path | None = None,
    sensitive_values: Iterable[str] = (),
) -> None:
    """Configure console logging and an optional rotating file handler."""

    handlers: list[logging.Handler] = [
        RichHandler(rich_tracebacks=True, show_path=False)
    ]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                log_file,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
        )

    redacting_filter = RedactingFilter(sensitive_values)
    for handler in handlers:
        handler.addFilter(redacting_filter)

    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )
