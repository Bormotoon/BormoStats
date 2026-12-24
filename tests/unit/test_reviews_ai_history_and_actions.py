"""Unit tests for AI reply history, edit, and delete across WB, Ozon, YM, and mixed mode."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.core.deps import get_ch_client
from app.main import app
from fastapi.testclient import TestClient

from collectors import reviews as review_collectors

ADMIN_HEADERS = {"X-API-Key": "test-admin-key"}


def _sample_row(
    *,
    marketplace: str,
    account_id: str,
    review_id: str,
    reply_source: str = "auto_llama_cpp",
    answer_text: str = "Спасибо за отзыв!",
) -> dict[str, Any]:
    now = datetime(2026, 12, 24, 9, 0, 0, tzinfo=UTC)
    return {
        "marketplace": marketplace,
        "account_id": account_id,
        "review_id": review_id,
        "product_id": "100200",
        "offer_id": f"ART-{marketplace.upper()}",
        "product_name": f"Товар {marketplace.upper()}",
        "image_url": f"https://cdn.example.com/{marketplace}.jpg",
        "rating": 5,
        "text": "Отличное качество!",
        "pros": "Удобно",
        "cons": "",
        "has_text": 1,
        "user_name": "Иван",
        "photos": 1,
        "created_at": now,
        "answered": 1,
        "answer_text": answer_text,
        "reply_source": reply_source,
        "reply_status": "sent",
        "reply_error": "",
        "reply_created_by": "",
        "replied_at": now,
    }


class _FakeQueryResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None, scalar: int = 0) -> None:
        self._rows = rows or []
        self.column_names = list(self._rows[0].keys()) if self._rows else ["cnt"]
        self.result_rows = (
            [(scalar,)] if not self._rows else [tuple(r.values()) for r in self._rows]
        )

    def named_results(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeCH:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.inserted: list[tuple[str, list[list[Any]], list[str]]] = []
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def query(
        self, sql: str, parameters: dict[str, Any] | None = None, settings: Any = None
    ) -> _FakeQueryResult:
        params = dict(parameters or {})
        self.queries.append((sql, params))
        mp = params.get("mp")
        rid = params.get("rid")
        filtered = [
            r
            for r in self.rows
            if (not mp or r["marketplace"] == mp) and (not rid or r["review_id"] == rid)
        ]
        if sql.lstrip().startswith("SELECT count()"):
            return _FakeQueryResult(scalar=len(filtered))
        lim = int(params.get("lim", len(filtered))) if "lim" in params else len(filtered)
        off = int(params.get("off", 0))
        return _FakeQueryResult(rows=filtered[off : off + lim])

    def insert(
        self,
        table: str,
        data: list[list[Any]],
        column_names: list[str] | None = None,
    ) -> None:
        self.inserted.append((table, data, list(column_names or [])))


# -- Collector-level parity tests (wb, ozon, ym) --


def test_collector_edit_and_delete_wb(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    class FakeHttp:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def patch(self, path: str, *, headers: Any = None, json: Any = None) -> dict[str, Any]:
            calls.append(("PATCH", path, json))
            return {}

    monkeypatch.setattr(review_collectors, "JsonHttpClient", FakeHttp)
    monkeypatch.setattr(review_collectors.time, "sleep", lambda _: None)

    assert review_collectors.edit_reply("wb", "fb-1", "Новый текст", wb_token="tok") == ""
    assert calls == [("PATCH", "/api/v1/feedbacks/answer", {"id": "fb-1", "text": "Новый текст"})]

    del_err = review_collectors.delete_reply("wb", "fb-1")
    assert del_err == review_collectors.WB_DELETE_UNSUPPORTED_REASON


def test_collector_edit_and_delete_ozon(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeHttp:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def post(self, path: str, *, headers: Any = None, json: Any = None) -> dict[str, Any]:
            calls.append((path, json))
            if path == review_collectors.OZON_REVIEW_COMMENT_LIST_PATH:
                return {"comments": [{"id": "c-77", "is_owner": True}]}
            return {}

    monkeypatch.setattr(review_collectors, "JsonHttpClient", FakeHttp)

    assert (
        review_collectors.edit_reply(
            "ozon", "rev-oz", "Обновлённый ответ", ozon_client_id="cid", ozon_api_key="key"
        )
        == ""
    )
    assert calls == [
        ("/v1/review/comment/list", {"review_id": "rev-oz", "limit": 20, "sort_dir": "DESC"}),
        ("/v1/review/comment/delete", {"comment_id": "c-77"}),
        (
            "/v1/review/comment/create",
            {"review_id": "rev-oz", "text": "Обновлённый ответ", "mark_review_as_processed": True},
        ),
    ]

    calls.clear()
    assert (
        review_collectors.delete_reply("ozon", "rev-oz", ozon_client_id="cid", ozon_api_key="key")
        == ""
    )
    assert calls == [
        ("/v1/review/comment/list", {"review_id": "rev-oz", "limit": 20, "sort_dir": "DESC"}),
        ("/v1/review/comment/delete", {"comment_id": "c-77"}),
    ]


def test_collector_edit_and_delete_ym(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeHttp:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def close(self) -> None:
            pass

        def post(self, path: str, *, headers: Any = None, json: Any = None) -> dict[str, Any]:
            calls.append((path, json))
            if path.endswith("/goods-feedback/comments"):
                return {"result": {"comments": [{"id": 505, "author": {"type": "SHOP"}}]}}
            return {}

    monkeypatch.setattr(review_collectors, "JsonHttpClient", FakeHttp)

    assert (
        review_collectors.edit_reply(
            "ym", "9001", "Ответ ЯМ", ym_api_key="k", ym_business_id="216884102"
        )
        == ""
    )
    assert calls == [
        ("/v2/businesses/216884102/goods-feedback/comments", {"feedbackIds": [9001]}),
        (
            "/v2/businesses/216884102/goods-feedback/comments/update",
            {"feedbackId": 9001, "comment": {"text": "Ответ ЯМ", "id": 505}},
        ),
    ]

    calls.clear()
    assert (
        review_collectors.delete_reply("ym", "9001", ym_api_key="k", ym_business_id="216884102")
        == ""
    )
    assert calls == [
        ("/v2/businesses/216884102/goods-feedback/comments", {"feedbackIds": [9001]}),
        ("/v2/businesses/216884102/goods-feedback/comments/delete", {"id": 505}),
    ]


# -- API-level parity tests (wb, ozon, ym, mixed) --


def test_ai_history_endpoint_default_limit_and_3mp_parity() -> None:
    rows = [
        _sample_row(marketplace="wb", account_id="default", review_id="wb-1"),
        _sample_row(marketplace="ozon", account_id="default", review_id="oz-1"),
        _sample_row(marketplace="ym", account_id="149161721", review_id="ym-1"),
        _sample_row(marketplace="wb", account_id="default", review_id="wb-2"),
        _sample_row(marketplace="ozon", account_id="default", review_id="oz-2"),
        _sample_row(marketplace="ym", account_id="149161721", review_id="ym-2"),
    ]
    ch = _FakeCH(rows)
    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app, headers=ADMIN_HEADERS) as client:
            # Default limit is 5 in mixed mode
            resp = client.get("/api/v1/reviews/ai-history")
            assert resp.status_code == 200
            data = resp.json()
            assert data["total"] == 6
            assert len(data["items"]) == 5

            # Check capabilities parity across wb, ozon, ym
            by_mp = {item["marketplace"]: item for item in data["items"]}
            assert by_mp["wb"]["can_edit"] is True
            assert by_mp["wb"]["can_delete"] is False
            assert "Wildberries" in by_mp["wb"]["delete_unsupported_reason"]
            assert by_mp["ozon"]["can_edit"] is True
            assert by_mp["ozon"]["can_delete"] is True
            assert by_mp["ym"]["can_edit"] is True
            assert by_mp["ym"]["can_delete"] is True
            assert by_mp["wb"]["product_name"] == "Товар WB"
            assert by_mp["wb"]["image_url"] == "https://cdn.example.com/wb.jpg"

            # Explicit limit=10 returns all 6
            resp_all = client.get("/api/v1/reviews/ai-history?limit=10")
            assert resp_all.status_code == 200
            assert len(resp_all.json()["items"]) == 6

            # Per-marketplace filtering
            for mp in ("wb", "ozon", "ym"):
                r_mp = client.get(f"/api/v1/reviews/ai-history?marketplace={mp}")
                assert r_mp.status_code == 200
                body = r_mp.json()
                assert body["total"] == 2
                assert all(item["marketplace"] == mp for item in body["items"])
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("marketplace", ["wb", "ozon", "ym"])
def test_edit_reply_endpoint_preserves_ai_source(
    monkeypatch: pytest.MonkeyPatch, marketplace: str
) -> None:
    row = _sample_row(
        marketplace=marketplace,
        account_id="default",
        review_id="rev-1",
        reply_source="auto_ai",
    )
    ch = _FakeCH([row])

    fake_snap = MagicMock()
    fake_snap.permits.return_value = True
    monkeypatch.setattr(
        "app.services.review_service.scoped_settings",
        lambda _ch, s, _org: (s, {"wb": fake_snap, "ozon": fake_snap, "ym": fake_snap}),
    )
    monkeypatch.setattr(
        "app.services.review_service.ReviewService._actions_enabled", lambda self: True
    )
    monkeypatch.setattr("app.services.review_service.mp_edit_reply", lambda *a, **k: "")

    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app, headers=ADMIN_HEADERS) as client:
            resp = client.put(
                f"/api/v1/reviews/{marketplace}/rev-1/reply",
                json={"text": "Отредактированный ответ"},
            )
            assert resp.status_code == 200
    finally:
        app.dependency_overrides.clear()

    assert len(ch.inserted) == 1
    table, data, cols = ch.inserted[0]
    assert table == "sys_review_reply"
    rec = dict(zip(cols, data[0], strict=True))
    assert rec["marketplace"] == marketplace
    assert rec["text"] == "Отредактированный ответ"
    assert rec["source"] == "auto_ai"
    assert rec["status"] == "sent"


def test_delete_reply_endpoint_3mp_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        _sample_row(marketplace="wb", account_id="default", review_id="wb-1"),
        _sample_row(marketplace="ozon", account_id="default", review_id="oz-1"),
        _sample_row(marketplace="ym", account_id="149161721", review_id="ym-1"),
    ]
    ch = _FakeCH(rows)

    fake_snap = MagicMock()
    fake_snap.permits.return_value = True
    monkeypatch.setattr(
        "app.services.review_service.scoped_settings",
        lambda _ch, s, _org: (s, {"wb": fake_snap, "ozon": fake_snap, "ym": fake_snap}),
    )
    monkeypatch.setattr(
        "app.services.review_service.ReviewService._actions_enabled", lambda self: True
    )
    monkeypatch.setattr("app.services.review_service.mp_delete_reply", lambda *a, **k: "")

    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app, headers=ADMIN_HEADERS) as client:
            # WB returns 422 with clear Russian message
            r_wb = client.delete("/api/v1/reviews/wb/wb-1/reply")
            assert r_wb.status_code == 422
            assert "Wildberries" in r_wb.json()["detail"]

            # Ozon and YM delete cleanly and record status='deleted'
            for mp, rid in (("ozon", "oz-1"), ("ym", "ym-1")):
                r = client.delete(f"/api/v1/reviews/{mp}/{rid}/reply")
                assert r.status_code == 200
                assert r.json() == {"deleted": True, "marketplace": mp, "review_id": rid}
    finally:
        app.dependency_overrides.clear()

    assert len(ch.inserted) == 2
    for _table, data, cols in ch.inserted:
        rec = dict(zip(cols, data[0], strict=True))
        assert rec["status"] == "deleted"
        assert rec["text"] == ""
