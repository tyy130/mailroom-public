"""Rotating log (1 MB x 3) with every known secret masked."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from typing import Callable, Iterable

from .config import Paths


class RedactFilter(logging.Filter):
    def __init__(self, secrets: Callable[[], Iterable[str]]):
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for s in self._secrets():
            if s and len(s) >= 8:
                msg = msg.replace(s, "***")
        record.msg, record.args = msg, None
        return True


def setup_logging(paths: Paths, secrets: Callable[[], Iterable[str]]) -> None:
    paths.ensure()
    handler = RotatingFileHandler(paths.log_file, maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactFilter(secrets))
    stream = logging.StreamHandler()
    stream.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    stream.addFilter(RedactFilter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler, stream]
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "uvicorn.access", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
