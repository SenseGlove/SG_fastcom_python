"""
SG_FastCom logger.

This is a lightweight, standalone-friendly logger with the same `sg_logger.log(...)`
call style used throughout SG_API. If SG_API is available, you can still choose
to use SG_API's logger externally; SG_FastCom uses this one by default.

``USER_INFO`` is for user-facing console messages (same idea as SG_API): it always
prints to stdout (even when ``console_level`` is WARNING+), and is not treated as an error.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional, List, Tuple


LogCallback = Callable[[str, int], None]


@dataclass
class _LogRecord:
    ts: float
    level: int
    message: str


class _SGFastComLogger:
    DEBUG = 10
    INFO = 20
    WARNING = 30
    ERROR = 40
    CRITICAL = 50
    USER_INFO = 60

    def __init__(self):
        self.console_level = self.WARNING
        self._callback: Optional[LogCallback] = None
        self._records: List[_LogRecord] = []
        self._max_records = 500
        self._last_error: Optional[str] = None

    def set_console_level(self, level: int):
        self.console_level = level

    def set_log_callback(self, cb: Optional[LogCallback]):
        """Register a callback invoked as cb(message, level)."""
        self._callback = cb

    def get_last_error(self) -> Optional[str]:
        return self._last_error

    def get_recent_logs(self, max_items: int = 50) -> List[Tuple[float, int, str]]:
        items = self._records[-max_items:]
        return [(r.ts, r.level, r.message) for r in items]

    def log(self, msg: str, level: int = INFO, skip_traceback: bool = False):
        # Store
        now = time.time()
        self._records.append(_LogRecord(ts=now, level=level, message=str(msg)))
        if len(self._records) > self._max_records:
            self._records = self._records[-self._max_records :]

        if level >= self.ERROR and level != self.USER_INFO:
            self._last_error = str(msg)

        # Callback first (so callers can capture without console noise)
        if self._callback is not None:
            try:
                self._callback(str(msg), int(level))
            except Exception:
                # Never let logger callbacks break core functionality.
                pass

        # Console: USER_INFO always prints to stdout (user-facing); errors to stderr.
        # skip_traceback kept for API compatibility with SG_API.sg_logger.log(...).
        if level == self.USER_INFO or level >= self.console_level:
            stream = sys.stdout if level == self.USER_INFO or level < self.ERROR else sys.stderr
            print(f"SG_Fastcom: {msg}", file=stream, flush=True)


sg_logger = _SGFastComLogger()

__all__ = ["sg_logger", "LogCallback"]
