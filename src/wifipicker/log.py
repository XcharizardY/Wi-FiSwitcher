"""Decision log. Never logs passwords."""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

decision_log = logging.getLogger("wifipicker.decision")


class SecretFilter(logging.Filter):
    _pattern = re.compile(r"key\s*content|keymaterial|password", re.I)

    def filter(self, record: logging.LogRecord) -> bool:
        if self._pattern.search(record.getMessage()):
            record.msg, record.args = "[redacted: message mentioned a secret field]", ()
        return True


def setup_logging(log_dir: Path, level: int = logging.INFO) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "wifipicker.log"
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(SecretFilter())
    root = logging.getLogger("wifipicker")
    root.setLevel(level)
    root.addHandler(handler)
    return path
