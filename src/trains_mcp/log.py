"""Structured logging to stderr. Under stdio, stdout carries the MCP protocol."""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import override

_RECORD_ATTRS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; ``extra=`` fields become top-level keys."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload.update((k, v) for k, v in vars(record).items() if k not in _RECORD_ATTRS)
        if isinstance(record.exc_info, tuple) and record.exc_info[0] is not None:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # At INFO these log where and when someone travels: httpx and httpcore the full URL of every
    # request, and the MCP SDK the message of every failed tool call.
    for noisy in ("httpx", "httpcore", "mcp.server.mcpserver.server"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
