from __future__ import annotations

import pytest
from app.utils import marketplace_credentials as credentials

from common.marketplace_credentials import Connection, legacy_connections


def test_task_resolves_latest_managed_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    connections = legacy_connections({"WB_TOKEN_STATISTICS": "legacy"})
    connections["wb"] = Connection(
        "wb", "seller", "org", "managed", {"WB_TOKEN_STATISTICS": "first"}
    )
    monkeypatch.setattr(credentials, "snapshot", lambda: connections.copy())

    @credentials.marketplace_task("wb")
    def collect(account_id: str = "default") -> dict[str, str]:
        assert credentials.permits("wb", account_id, "org")
        assert not credentials.permits("wb", account_id, "other")
        return {"account": account_id, "value": credentials.value("WB_TOKEN_STATISTICS")}

    assert collect() == {"account": "seller", "value": "first"}
    assert collect("other")["status"] == "skipped"
    connections["wb"] = Connection("wb", "seller", "org", "managed", {})
    assert collect() == {"account": "seller", "value": ""}
