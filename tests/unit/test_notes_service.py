"""Unit tests for Track 1B Notes / Hypotheses Journal (service, API, RBAC, 4 modes)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import pytest
from app.api.v1 import notes as notes_api
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client
from app.models.organization import OrgMemberRole
from app.services.tenancy import AccountAccessError
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from tests.fakes import FakeClickHouse


class InMemoryNotesCH(FakeClickHouse):
    """In-memory FakeClickHouse supporting ReplacingMergeTree semantics for dim_product_notes."""

    def __init__(self, accounts: list[tuple[str, str, str]] | None = None) -> None:
        super().__init__()
        # (organization_id, marketplace, account_id)
        self.accounts: set[tuple[str, str, str]] = set(
            accounts
            or [
                ("org-a", "wb", "wb-1"),
                ("org-a", "ozon", "oz-1"),
                ("org-a", "ym", "ym-1"),
                ("org-b", "wb", "wb-other"),
            ]
        )
        self.notes_rows: dict[tuple[str, str], dict[str, Any]] = {}

    def query(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        res = super().query(sql, parameters, **kwargs)
        params = dict(parameters or {})
        if "FROM dim_account" in sql and "count()" in sql:
            key = (params["oid"], params["mp"], params["aid"])
            return _rows_result([{"cnt": 1 if key in self.accounts else 0}])
        if "FROM dim_product_notes" in sql:
            oid = params["oid"]
            matched = []
            for (r_oid, _nid), row in self.notes_rows.items():
                if r_oid != oid or int(row.get("is_deleted") or 0) != 0:
                    continue
                mp = row["marketplace"]
                aid = row["account_id"]
                if aid and mp != "all" and (oid, mp, aid) not in self.accounts:
                    continue
                if "nid" in params and row["note_id"] != params["nid"]:
                    continue
                if "dfrom" in params and row["note_date"] < params["dfrom"]:
                    continue
                if "dto" in params and row["note_date"] > params["dto"]:
                    continue
                if "mp" in params:
                    if "OR marketplace = 'all'" in sql:
                        if mp not in (params["mp"], "all"):
                            continue
                    elif mp != params["mp"]:
                        continue
                if "aid" in params:
                    if "OR account_id = ''" in sql:
                        if aid not in (params["aid"], ""):
                            continue
                    elif aid != params["aid"]:
                        continue
                if "pid" in params:
                    if "OR product_id = ''" in sql:
                        if row["product_id"] not in (params["pid"], ""):
                            continue
                    elif row["product_id"] != params["pid"]:
                        continue
                if "off" in params and row["offer_id"] != params["off"]:
                    continue
                if "ntype" in params and row["note_type"] != params["ntype"]:
                    continue
                if "st" in params and row["status"] != params["st"]:
                    continue
                matched.append(dict(row))
            if "ORDER BY note_date ASC" in sql:
                matched.sort(key=lambda r: (r["note_date"], r["note_id"]))
            else:
                matched.sort(key=lambda r: (r["note_date"], str(r["updated_at"])), reverse=True)
            offset = int(params.get("off_n") or 0)
            limit = int(params.get("lim") or 1000)
            return _rows_result(matched[offset : offset + limit])
        return res

    def command(self, sql: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().command(sql, parameters, **kwargs)
        params = dict(parameters or {})
        if "INSERT INTO dim_product_notes" in sql:
            key = (str(params["organization_id"]), str(params["note_id"]))
            prev = self.notes_rows.get(key)
            if prev is not None:
                prev_ts = prev["updated_at"]
                new_ts = params["updated_at"]
                if (
                    isinstance(prev_ts, datetime)
                    and isinstance(new_ts, datetime)
                    and new_ts < prev_ts
                ):
                    return
            self.notes_rows[key] = dict(params)


def _rows_result(rows: list[dict[str, Any]]) -> Any:
    from tests.fakes import FakeResult

    return FakeResult(rows)


def _build_notes_app(ch: InMemoryNotesCH) -> FastAPI:
    test_app = FastAPI()
    test_app.include_router(notes_api.router, prefix="/api/v1")

    @test_app.exception_handler(AccountAccessError)
    async def _acc_err(_request: Request, exc: AccountAccessError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    test_app.dependency_overrides[get_ch_client] = lambda: ch
    return test_app


@pytest.fixture
def auth_state(monkeypatch: pytest.MonkeyPatch) -> dict[str, AuthContext]:
    import app.core.auth as auth_module

    state: dict[str, AuthContext] = {
        "ctx": AuthContext(
            principal_id="u-mgr",
            organization_id="org-a",
            role=OrgMemberRole.manager,
            auth_method=AuthMethod.user_key,
            scopes=ROLE_SCOPES[OrgMemberRole.manager],
        )
    }
    monkeypatch.setattr(auth_module, "resolve_auth_context", lambda *a, **k: state["ctx"])
    return state


@pytest.fixture
def notes_client(
    auth_state: dict[str, AuthContext],
) -> Iterator[tuple[TestClient, InMemoryNotesCH, dict[str, AuthContext]]]:
    ch = InMemoryNotesCH()
    app = _build_notes_app(ch)
    with TestClient(app) as client:
        yield client, ch, auth_state
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    ("marketplace", "account_id", "product_id"),
    [
        ("wb", "wb-1", "100500"),
        ("ozon", "oz-1", "200600"),
        ("ym", "ym-1", "300700"),
        ("all", "", ""),
    ],
)
def test_notes_crud_across_all_four_modes(
    notes_client: tuple[TestClient, InMemoryNotesCH, dict[str, AuthContext]],
    marketplace: str,
    account_id: str,
    product_id: str,
) -> None:
    client, ch, _ = notes_client

    create_resp = client.post(
        "/api/v1/notes",
        json={
            "marketplace": marketplace,
            "account_id": account_id,
            "product_id": product_id,
            "offer_id": "ART-1" if product_id else "",
            "note_date": "2026-10-15",
            "note_type": "price_change",
            "title": f"Тест гипотезы ({marketplace})",
            "hypothesis_text": "Снижение цены на 5% увеличит конверсию.",
            "status": "active",
            "ab_hold_enabled": True,
            "ab_start_date": "2026-10-15",
            "ab_end_date": "2026-10-22",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    note_id = created["note_id"]
    assert created["marketplace"] == marketplace
    assert created["account_id"] == account_id
    assert created["ab_hold_enabled"] is True

    # List filtered by marketplace
    list_resp = client.get("/api/v1/notes", params={"marketplace": marketplace})
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert items[0]["note_id"] == note_id
    # Verify account_scope_sql is used in query
    assert any("dim_account" in sql for sql, _ in ch.queries)

    # Timeline endpoint
    tl_resp = client.get(
        "/api/v1/notes/timeline",
        params={"marketplace": marketplace, "date_from": "2026-10-01", "date_to": "2026-10-31"},
    )
    assert tl_resp.status_code == 200
    tl = tl_resp.json()
    assert len(tl) == 1
    assert tl[0]["note_id"] == note_id

    # Update note
    patch_resp = client.patch(
        f"/api/v1/notes/{note_id}",
        json={"status": "confirmed", "result_text": "CR выросла на 1.8 п.п."},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["status"] == "confirmed"
    assert patched["result_text"] == "CR выросла на 1.8 п.п."
    assert patched["updated_at"] > created["updated_at"]

    # Soft delete
    del_resp = client.delete(f"/api/v1/notes/{note_id}")
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True}

    after_del = client.get("/api/v1/notes", params={"marketplace": marketplace})
    assert after_del.status_code == 200
    assert after_del.json() == []

    # 404 after deletion
    assert client.patch(f"/api/v1/notes/{note_id}", json={"title": "x"}).status_code == 404
    assert client.delete(f"/api/v1/notes/{note_id}").status_code == 404


def test_notes_timeline_includes_org_wide_markers(
    notes_client: tuple[TestClient, InMemoryNotesCH, dict[str, AuthContext]],
) -> None:
    client, _, _ = notes_client

    r1 = client.post(
        "/api/v1/notes",
        json={
            "marketplace": "all",
            "account_id": "",
            "product_id": "",
            "note_date": "2026-10-10",
            "note_type": "promo",
            "title": "Общая акция по всем площадкам",
        },
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/api/v1/notes",
        json={
            "marketplace": "ozon",
            "account_id": "oz-1",
            "product_id": "sku-oz",
            "note_date": "2026-10-12",
            "note_type": "ad_change",
            "title": "Корректировка ставок Ozon",
        },
    )
    assert r2.status_code == 201
    r3 = client.post(
        "/api/v1/notes",
        json={
            "marketplace": "wb",
            "account_id": "wb-1",
            "product_id": "sku-wb",
            "note_date": "2026-10-14",
            "note_type": "content_change",
            "title": "Обновление инфографики WB",
        },
    )
    assert r3.status_code == 201

    tl_ozon = client.get(
        "/api/v1/notes/timeline",
        params={"marketplace": "ozon", "account_id": "oz-1", "product_id": "sku-oz"},
    ).json()
    titles_oz = [m["title"] for m in tl_ozon]
    assert "Общая акция по всем площадкам" in titles_oz
    assert "Корректировка ставок Ozon" in titles_oz
    assert "Обновление инфографики WB" not in titles_oz


def test_notes_rbac_and_tenant_isolation(
    notes_client: tuple[TestClient, InMemoryNotesCH, dict[str, AuthContext]],
) -> None:
    client, _, state = notes_client

    # Manager creates a note
    created = client.post(
        "/api/v1/notes",
        json={
            "marketplace": "ym",
            "account_id": "ym-1",
            "product_id": "p-ym",
            "note_date": "2026-10-11",
            "title": "Заметка ЯМ",
        },
    )
    assert created.status_code == 201
    note_id = created.json()["note_id"]

    # Viewer can GET, cannot POST/PATCH/DELETE
    state["ctx"] = AuthContext(
        principal_id="u-view",
        organization_id="org-a",
        role=OrgMemberRole.viewer,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[OrgMemberRole.viewer],
    )
    assert client.get("/api/v1/notes").status_code == 200
    assert client.get("/api/v1/notes/timeline").status_code == 200
    assert (
        client.post(
            "/api/v1/notes",
            json={"marketplace": "all", "note_date": "2026-10-11", "title": "Denied"},
        ).status_code
        == 403
    )
    assert client.patch(f"/api/v1/notes/{note_id}", json={"title": "Denied"}).status_code == 403
    assert client.delete(f"/api/v1/notes/{note_id}").status_code == 403

    # Different organization cannot see or edit org-a note, nor create on org-a account
    state["ctx"] = AuthContext(
        principal_id="u-other",
        organization_id="org-b",
        role=OrgMemberRole.manager,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[OrgMemberRole.manager],
    )
    assert client.get("/api/v1/notes").json() == []
    assert client.patch(f"/api/v1/notes/{note_id}", json={"title": "Cross-org"}).status_code == 404
    assert client.delete(f"/api/v1/notes/{note_id}").status_code == 404
    cross_acct = client.post(
        "/api/v1/notes",
        json={
            "marketplace": "wb",
            "account_id": "wb-1",
            "note_date": "2026-10-11",
            "title": "Чужой кабинет",
        },
    )
    assert cross_acct.status_code == 403


def test_notes_validation_errors(
    notes_client: tuple[TestClient, InMemoryNotesCH, dict[str, AuthContext]],
) -> None:
    client, _, _ = notes_client

    # Invalid marketplace
    assert client.get("/api/v1/notes", params={"marketplace": "amazon"}).status_code == 422
    # Invalid ab date range
    assert (
        client.post(
            "/api/v1/notes",
            json={
                "marketplace": "all",
                "note_date": "2026-10-10",
                "title": "Bad AB dates",
                "ab_hold_enabled": True,
                "ab_start_date": "2026-10-20",
                "ab_end_date": "2026-10-10",
            },
        ).status_code
        == 422
    )
    # account_id with marketplace="all"
    assert (
        client.post(
            "/api/v1/notes",
            json={
                "marketplace": "all",
                "account_id": "wb-1",
                "note_date": "2026-10-10",
                "title": "Invalid scope",
            },
        ).status_code
        == 422
    )
    # Empty title
    assert (
        client.post(
            "/api/v1/notes",
            json={"marketplace": "all", "note_date": str(date(2026, 10, 10)), "title": "   "},
        ).status_code
        == 422
    )
