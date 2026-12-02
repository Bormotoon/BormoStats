"""Telegram action implementation."""

from __future__ import annotations

import time
from typing import Any

import httpx


class TelegramAction:
    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        timeout_seconds: float = 10.0,
        parse_mode: str | None = None,
    ) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.timeout_seconds = timeout_seconds
        self.parse_mode = parse_mode
        self._client: httpx.Client | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout_seconds)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def execute(self, rule_name: str, payload: dict[str, Any], message: str) -> None:
        if not self.enabled:
            return

        body: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": f"[{rule_name}] {message}",
            "link_preview_options": {"is_disabled": True},
        }
        if self.parse_mode:
            body["parse_mode"] = self.parse_mode

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        client = self._get_client()
        for attempt in range(3):
            response = client.post(url, json=body)
            if getattr(response, "status_code", 200) == 429 and attempt < 2:
                retry_after = 1.0
                headers = getattr(response, "headers", None)
                if headers and headers.get("Retry-After"):
                    try:
                        retry_after = max(0.0, min(float(headers["Retry-After"]), 30.0))
                    except ValueError:
                        retry_after = 1.0
                time.sleep(retry_after)
                continue
            response.raise_for_status()
            return
