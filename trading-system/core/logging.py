"""Logging with secret masking. Every handler gets the masking filter."""
from __future__ import annotations

import json
import logging
import re
import sys

_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|password|passphrase|token|signature|authorization)(\"?\s*[:=]\s*\"?)([^\s\"',&]+)"),
    re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}"),       # telegram token in URLs
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{10,}"),
]


class MaskingFilter(logging.Filter):
    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self.secrets = [s for s in (secrets or []) if s]

    def mask(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "***")
        text = _PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
        text = _PATTERNS[1].sub("bot***", text)
        return _PATTERNS[2].sub("Bearer ***", text)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.mask(record.getMessage())
        record.args = None
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = self.mask(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        d = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        if record.exc_text:
            d["exc"] = record.exc_text
        return json.dumps(d, ensure_ascii=False)


def setup_logging(level: str = "INFO", secrets: list[str] | None = None, as_json: bool = False) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(MaskingFilter(secrets))
    handler.setFormatter(JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("ccxt", "httpx", "aiosqlite", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def mask_dict(d: dict, keys: tuple[str, ...] = ("key", "secret", "password", "token", "passphrase")) -> dict:
    return {k: ("***" if any(x in k.lower() for x in keys) else v) for k, v in d.items()}
