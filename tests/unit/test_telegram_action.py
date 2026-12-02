from __future__ import annotations

from typing import Any

import httpx

from automation.actions.telegram import TelegramAction


def test_telegram_action_sends_message(monkeypatch: Any) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        def post(self, url: str, json: dict[str, Any]) -> FakeResponse:
            calls.append((url, json))
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeClient)

    action = TelegramAction(bot_token="bot-token", chat_id="chat-id")
    action.execute(rule_name="low_stock", payload={"sku": "X1"}, message="Stock is low")

    assert len(calls) == 1
    url, body = calls[0]
    assert url == "https://api.telegram.org/botbot-token/sendMessage"
    assert body["chat_id"] == "chat-id"
    assert body["text"] == "[low_stock] Stock is low"
    assert body["link_preview_options"] == {"is_disabled": True}


def test_telegram_action_retries_429_and_supports_parse_mode(monkeypatch: Any) -> None:
    import time as time_mod

    responses = [
        type(
            "Resp429",
            (),
            {
                "status_code": 429,
                "headers": {"Retry-After": "0"},
                "raise_for_status": lambda s: None,
            },
        )(),
        type(
            "Resp200",
            (),
            {"status_code": 200, "headers": {}, "raise_for_status": lambda s: None},
        )(),
    ]
    calls: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            self.timeout = timeout

        def post(self, url: str, json: dict[str, Any]) -> Any:
            calls.append(json)
            return responses.pop(0)

        def close(self) -> None:
            return None

    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)

    action = TelegramAction(bot_token="t", chat_id="c", parse_mode="HTML")
    action.execute(rule_name="r", payload={}, message="<b>hi</b>")
    assert len(calls) == 2
    assert calls[0]["parse_mode"] == "HTML"
    action.close()
