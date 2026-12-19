"""Logging configuration with rotating file output and UI callback support."""

from __future__ import annotations

import logging
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

LOG_FILENAME = "mod_manager.log"
_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class CallbackLogHandler(logging.Handler):
    """Forwards formatted log messages to a thread-safe UI callback."""

    def __init__(self, callback: Callable[[str], None]) -> None:
        super().__init__()
        self._callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            self._callback(message)
        except Exception:
            self.handleError(record)


def setup_logger(
    logs_dir: Path,
    ui_callback: Optional[Callable[[str], None]] = None,
    name: str = "zh_mod_manager",
    level: int = logging.INFO,
) -> logging.Logger:
    """Create or reconfigure the manager logger with rotating file + optional UI hook."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False

    # Close and clear old handlers so repeated calls (or tests) never duplicate output.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT)

    file_handler = RotatingFileHandler(
        logs_dir / LOG_FILENAME,
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if ui_callback is not None:
        cb_handler = CallbackLogHandler(ui_callback)
        cb_handler.setLevel(level)
        cb_handler.setFormatter(formatter)
        logger.addHandler(cb_handler)

    return logger
