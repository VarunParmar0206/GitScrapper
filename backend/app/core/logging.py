"""Central logging configuration.

Structured-enough console logs (key=value extras via `logger.info(...,
extra={...})`) without a vendor dependency. Secrets and source content must
never be passed as log arguments.
"""

import logging
import sys

_LOG_FORMAT = (
    "%(asctime)s %(levelname)-7s %(name)s :: %(message)s"
)


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("gitscrapper")
    if root.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(level)
    # Quiet the noisy httpx/httpcore request logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"gitscrapper.{name}")
