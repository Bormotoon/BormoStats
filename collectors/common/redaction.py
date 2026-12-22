"""Sensitive data redaction helpers."""

from __future__ import annotations

import re
from typing import Any

_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"((?:api[-_]?key|client[-_]?secret|authorization|token|password|secret)\s*[:=]\s*)"
    r"([^\s\"',;]+)",
    re.IGNORECASE,
)
_URL_RE = re.compile(
    r"https?://(?:10\.|127\.|172\.(?:1[6-9]|2\d|3[01])\.|192\.168\.|"
    r"localhost|clickhouse|redis|backend|nginx)[^\s\"']*",
    re.IGNORECASE,
)


def sanitize_error_message(message: str, max_len: int = 400) -> str:
    """Strip credentials, tokens, and internal service URLs from task/sync error text."""
    text = (message or "").strip()
    if not text:
        return ""
    for marker in ("Api-Key", "Authorization", "Bearer "):
        if marker in text:
            return "Ошибка обращения к API маркетплейса (подробности скрыты)."
    text = _BEARER_RE.sub(r"\1***", text)
    text = _KV_SECRET_RE.sub(r"\1***", text)
    text = _URL_RE.sub("[internal-url]", text)
    return text[:max_len]


def redact_token(value: str, visible: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= visible * 2:
        return "*" * len(value)
    return f"{value[:visible]}***{value[-visible:]}"


def redact_mapping(data: dict[str, Any], sensitive_keys: set[str] | None = None) -> dict[str, Any]:
    keys = sensitive_keys or {"token", "api_key", "authorization", "password", "secret"}
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        # header names use dashes ("Api-Key"), config names use underscores ("api_key")
        key_normalized = key.lower().replace("-", "_")
        if any(s in key_normalized for s in keys):
            redacted[key] = redact_token(str(value))
        else:
            redacted[key] = value
    return redacted
