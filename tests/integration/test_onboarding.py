from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.tasks import wb_collect
from fastapi.testclient import TestClient


def test_owner_and_managed_marketplace_flow(
    integration_runtime: Any, api_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"owner-{uuid4().hex}@example.test"
    body = {"name": "Test owner", "email": email, "password": "synthetic-owner-password"}
    status = api_client.get("/api/v1/auth/setup", headers={"X-API-Key": ""})
    assert status.status_code == 200
    assert (
        api_client.post("/api/v1/auth/setup", json=body, headers={"X-API-Key": ""}).status_code
        == 401
    )
    if status.json()["required"]:
        assert api_client.post("/api/v1/auth/setup", json=body).status_code == 200
    else:
        created = api_client.post(
            "/api/v1/users", json={"name": body["name"], "email": email, "role": 1, "org_role": 1}
        )
        assert created.status_code == 201
        uid = created.json()["user_id"]
        assert (
            api_client.put(
                f"/api/v1/auth/users/{uid}/password", json={"password": body["password"]}
            ).status_code
            == 200
        )
    assert api_client.get("/api/v1/auth/setup").json() == {"required": False}
    assert api_client.post("/api/v1/auth/setup", json=body).status_code == 409
    login = api_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": body["password"]},
        headers={"X-API-Key": ""},
    )
    assert login.status_code == 200
    headers = {"X-API-Key": login.json()["token"]}
    url = "/api/v1/marketplace-credentials"
    result = api_client.get(url, headers=headers)
    assert result.status_code == 200
    wb = next(row for row in result.json() if row["marketplace"] == "wb")
    assert wb["manageable"]
    sample = "synthetic-wb-credential"
    change = {"revision": wb["revision"], "values": {"WB_TOKEN_STATISTICS": sample}}
    result = api_client.put(f"{url}/wb", json=change, headers=headers)
    assert result.status_code == 200, result.text
    assert sample not in result.text
    saved = result.json()
    assert saved["configured"]["WB_TOKEN_STATISTICS"]
    assert api_client.put(f"{url}/wb", json=change, headers=headers).status_code == 409
    observed: list[str] = []

    def fake_client(**kwargs: Any) -> object:
        observed.append(kwargs["statistics_token"])
        return object()

    monkeypatch.setattr(wb_collect, "WbApiClient", fake_client)
    monkeypatch.setattr(wb_collect, "wrap_task", lambda *a, **kw: {"status": "success"})
    assert wb_collect.wb_sales_incremental()["status"] == "success"
    assert observed == [sample]
    assert wb_collect.wb_sales_incremental("foreign")["status"] == "skipped"
    result = api_client.put(
        f"{url}/wb", json={"revision": saved["revision"], "disconnect": True}, headers=headers
    )
    assert result.status_code == 200
    assert not result.json()["configured"]["WB_TOKEN_STATISTICS"]
    assert wb_collect.wb_sales_incremental()["status"] == "skipped"
    assert observed == [sample]
