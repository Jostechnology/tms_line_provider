"""
logging_config.py

Central logging setup for the TMS LINE Provider.

One place to configure format + level so every module logs the same way:
ISO-8601 UTC timestamps, level, and the source module name — instead of bare
print() with no time context. Use get_logger(__name__) everywhere.

Level is controlled by the LOG_LEVEL env var (default INFO).
"""

from __future__ import annotations

import logging
import os
import sys
import time

_CONFIGURED = False


class _UTCFormatter(logging.Formatter):
    """Formatter that renders asctime in UTC (the app stores UTC everywhere)."""
    converter = time.gmtime


def setup_logging(level: str | None = None) -> None:
    """Configure the root logger once. Safe to call repeatedly (idempotent)."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    lvl = (level or os.getenv("LOG_LEVEL", "INFO")).upper()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_UTCFormatter(
        # e.g. 2026-12-16T08:30:01.123Z INFO    [app.services.notification_service] sent ...
        fmt="%(asctime)s.%(msecs)03dZ %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    ))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(lvl)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Get a module logger, ensuring logging is configured first."""
    setup_logging()
    return logging.getLogger(name)
