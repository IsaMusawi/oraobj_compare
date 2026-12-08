from __future__ import annotations

import functools
import logging
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


class CredentialSanitizingFilter(logging.Filter):
    """Masks passwords, credentials, and sensitive connection tokens in log records."""

    _PATTERNS = [
        re.compile(r"(password\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
        re.compile(r"(pwd\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
        re.compile(r"(secret\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
        re.compile(r"(://[^:\s]+:)([^@\s]+)(@)", re.IGNORECASE),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        sanitized = self._sanitize(msg)
        if sanitized != msg:
            record.msg = sanitized
            record.args = ()
        return True

    def _sanitize(self, text: str) -> str:
        result = text
        for pattern in self._PATTERNS[:-1]:
            result = pattern.sub(r"\1***REDACTED***", result)
        result = self._PATTERNS[-1].sub(r"\1***REDACTED***\3", result)
        return result


def setup_logging(log_dir: Path = Path("logs"), level: int = logging.INFO) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "application.log"

    root_logger = logging.getLogger("ora_compare")
    if root_logger.handlers:
        return root_logger

    root_logger.setLevel(level)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(threadName)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(CredentialSanitizingFilter())

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(CredentialSanitizingFilter())

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    return root_logger


def log_timing(operation_name: str) -> Callable[[F], F]:
    """Decorator to record execution duration of key database, compare, and export operations."""

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            logger = logging.getLogger(func.__module__)
            start = time.perf_counter()
            try:
                return func(*args, **kwargs)
            finally:
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                logger.info("PERF | %s completed in %.2f ms", operation_name, elapsed_ms)

        return wrapper  # type: ignore[return-value]

    return decorator
