"""Unit tests for Funnel Compare ("До / После") across WB, Ozon, YM, and all."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client
from app.main import app
from app.models.organization import OrgMemberRole
from app.services.funnel_compare_service import FunnelCompareService
from fastapi.testclient import TestClient

FORBIDDEN_WB_TERMS = ("СПП WB", "склад WB", "штрафы ВБ", "nmID")


def _as_role(monkeypatch: pytest.MonkeyPatch, role: OrgMemberRole, org: str = "org-1") -> None:
    import app.core.auth as auth_module

    ctx = AuthContext(
        principal_id="u-1",
        organization_id=org,
        role=role,
        auth_method=AuthMethod.user_key,
        scopes=ROLE_SCOPES[role],
    )
    monkeypatch.setattr(auth_module, "resolve_auth_context", lambda *a, **k: ctx)


@pytest.fixture
def api_client() -> Iterator[tuple[TestClient, MagicMock]]:
    ch = MagicMock()
    ch.query.return_value.result_rows = []
    app.dependency_overrides[get_ch_client] = lambda: ch
    try:
        with TestClient(app) as client:
            yield client, ch
    finally:
        app.dependency_overrides.clear()


def _make_multi_mp_client(
    *,
    accounts: list[tuple[str, str]],
    wb_by_period: dict[date, tuple[Any, ...]] | None = None,
    wb_imp_by_period: dict[date, tuple[Any, ...]] | None = None,
    ozon_imp_by_period: dict[date, tuple[Any, ...]] | None = None,
    ozon_ord_by_period: dict[date, tuple[Any, ...]] | None = None,
    ozon_sales_by_period: dict[date, tuple[Any, ...]] | None = None,
    ym_funnel_by_period: dict[date, tuple[Any, ...]] | None = None,
    ym_sales_by_period: dict[date, tuple[Any, ...]] | None = None,
    dim_products: list[tuple[Any, ...]] | None = None,
    ym_mappings: list[tuple[Any, ...]] | None = None,
    notes: list[tuple[Any, ...]] | None = None,
    notes_missing_table: bool = False,
) -> MagicMock:
    ch = MagicMock()

    def _side_effect(sql: str, parameters: dict[str, Any] | None = None) -> MagicMock:
        params = parameters or {}
        res = MagicMock()
        dfrom = params.get("dfrom")

        if "FROM dim_account" in sql:
            mp = params.get("mp", "")
            aid = params.get("aid", "")
            res.result_rows = [
                (m, a) for m, a in accounts if (not mp or m == mp) and (not aid or a == aid)
            ]
        elif "FROM sys_marketplace_connection" in sql:
            res.result_rows = [(1,)]
        elif "FROM dim_product FINAL" in sql:
            res.result_rows = dim_products or []
        elif "FROM raw_ym_offer_mappings FINAL" in sql:
            res.result_rows = ym_mappings or []
        elif "FROM raw_wb_funnel_daily" in sql:
            row = (wb_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0, 0, 0, 0, 0.0, 0, 0.0, 0)]
        elif "FROM raw_ozon_funnel_import" in sql and "marketplace = 'wb'" in sql:
            row = (wb_imp_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0, 0)]
        elif "FROM raw_ozon_funnel_import" in sql and "marketplace = 'ozon'" in sql:
            row = (ozon_imp_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0, 0, 0, 0)]
        elif "FROM raw_ozon_postings" in sql:
            row = (ozon_ord_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0.0, 0.0, 0)]
        elif "FROM stg_sales" in sql and "marketplace = 'ozon'" in sql:
            row = (ozon_sales_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0.0, 0.0, 0)]
        elif "FROM raw_ym_funnel" in sql:
            row = (ym_funnel_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0, 0, 0, 0, 0.0, 0)]
        elif "FROM stg_sales" in sql and "marketplace = 'ym'" in sql:
            row = (ym_sales_by_period or {}).get(dfrom)
            res.result_rows = [row] if row else [(0.0, 0.0, 0)]
        elif "FROM dim_product_notes" in sql:
            if notes_missing_table:
                raise RuntimeError("Table dim_product_notes doesn't exist")
            res.result_rows = notes or []
        else:
            res.result_rows = []
        return res

    ch.query.side_effect = _side_effect
    return ch


def test_funnel_compare_wb_mode() -> None:
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("wb", "wb-1")],
        wb_by_period={
            pa_from: (1000, 100, 200, 40, 40000.0, 30, 30000.0, 14),
            pb_from: (1500, 150, 360, 72, 72000.0, 54, 54000.0, 14),
        },
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="wb",
    )
    steps = {s["step"]: s for s in out["steps"]}
    assert out["marketplace"] == "wb"
    assert steps["impressions"]["is_applicable"] is False
    assert steps["impressions"]["value_a"] is None
    assert steps["favorites"]["is_applicable"] is True
    assert steps["favorites"]["value_a"] == 100.0
    assert steps["favorites"]["value_b"] == 150.0
    assert steps["favorites"]["delta_abs"] == 50.0
    assert steps["favorites"]["delta_pct"] == 50.0
    assert steps["orders_rub"]["value_a"] == 40000.0
    assert steps["revenue"]["value_a"] == 30000.0
    assert steps["cr_click_to_cart"]["value_a"] == 20.0
    assert steps["cr_click_to_cart"]["value_b"] == 24.0
    assert steps["buyout_pct"]["value_a"] == 75.0
    assert out["source_coverage"]["wb"]["favorites"] == "loaded"


def test_funnel_compare_ozon_mode_favorites_inapplicable() -> None:
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("ozon", "oz-1")],
        ozon_imp_by_period={
            pa_from: (10000, 500, 100, 14),
            pb_from: (12000, 600, 150, 14),
        },
        ozon_ord_by_period={
            pa_from: (25.0, 25000.0, 10),
            pb_from: (45.0, 45000.0, 15),
        },
        ozon_sales_by_period={
            pa_from: (20.0, 20000.0, 8),
            pb_from: (36.0, 36000.0, 12),
        },
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="ozon",
    )
    steps = {s["step"]: s for s in out["steps"]}
    assert steps["favorites"]["is_applicable"] is False
    assert steps["favorites"]["value_a"] is None
    assert steps["favorites"]["value_b"] is None
    assert steps["favorites"]["delta_abs"] is None
    assert steps["impressions"]["value_a"] == 10000.0
    assert steps["impressions"]["value_b"] == 12000.0
    assert steps["impressions"]["delta_pct"] == 20.0
    assert steps["orders_rub"]["value_a"] == 25000.0
    assert steps["revenue"]["value_b"] == 36000.0
    assert steps["cr_cart_to_order"]["value_a"] == 25.0
    assert steps["cr_cart_to_order"]["value_b"] == 30.0
    assert out["source_coverage"]["ozon"]["favorites"] == "not_applicable"


def test_funnel_compare_ym_mode_separates_orders_rub_from_realized_revenue() -> None:
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("ym", "ym-1")],
        ym_funnel_by_period={
            pa_from: (8000, 400, 80, 20, 30000.0, 14),
            pb_from: (10000, 500, 120, 30, 45000.0, 14),
        },
        ym_sales_by_period={
            pa_from: (16.0, 24000.0, 10),
            pb_from: (24.0, 36000.0, 12),
        },
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="ym",
    )
    steps = {s["step"]: s for s in out["steps"]}
    assert steps["favorites"]["is_applicable"] is False
    assert steps["orders_rub"]["value_a"] == 30000.0
    assert steps["orders_rub"]["value_b"] == 45000.0
    assert steps["revenue"]["value_a"] == 24000.0
    assert steps["revenue"]["value_b"] == 36000.0
    assert steps["buyout_pct"]["value_a"] == 80.0
    assert steps["buyout_pct"]["value_b"] == 80.0


def test_funnel_compare_all_mode_aggregates_and_tracks_partial_coverage() -> None:
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
        wb_by_period={
            pa_from: (1000, 50, 100, 10, 10000.0, 8, 8000.0, 14),
            pb_from: (1000, 60, 120, 12, 12000.0, 9, 9000.0, 14),
        },
        ozon_imp_by_period={
            pa_from: (5000, 200, 40, 14),
            pb_from: (6000, 250, 50, 14),
        },
        ozon_ord_by_period={
            pa_from: (10.0, 15000.0, 5),
            pb_from: (15.0, 22500.0, 7),
        },
        ozon_sales_by_period={
            pa_from: (8.0, 12000.0, 4),
            pb_from: (12.0, 18000.0, 6),
        },
        ym_funnel_by_period={
            pa_from: (3000, 100, 20, 5, 5000.0, 10),
            pb_from: (4000, 150, 30, 8, 8000.0, 10),
        },
        ym_sales_by_period={
            pa_from: (4.0, 4000.0, 4),
            pb_from: (7.0, 7000.0, 7),
        },
        notes=[
            (
                "note-1",
                date(2026, 10, 15),
                "price_change",
                "Снизили цену на 5%",
                "active",
                "all",
                "",
                "",
                "",
            )
        ],
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="all",
    )
    steps = {s["step"]: s for s in out["steps"]}
    # Impressions aggregated from Ozon + YM (WB has None) -> 5000+3000=8000, 6000+4000=10000
    assert steps["impressions"]["value_a"] == 8000.0
    assert steps["impressions"]["value_b"] == 10000.0
    # Favorites from WB only -> partial coverage flagged
    assert steps["favorites"]["value_a"] == 50.0
    assert steps["favorites"]["value_b"] == 60.0
    assert steps["orders"]["value_a"] == 25.0
    assert steps["orders"]["value_b"] == 35.0
    assert steps["orders_rub"]["value_a"] == 30000.0
    assert steps["revenue"]["value_a"] == 24000.0

    assert out["is_estimated"] is True
    assert out["data_status_reason"] is not None
    assert set(out["source_coverage"]) == {"wb", "ozon", "ym"}
    assert len(out["notes"]) == 1
    assert out["notes"][0]["note_id"] == "note-1"

    # Zero WB terminology leakage
    serialized = str(out)
    for bad in FORBIDDEN_WB_TERMS:
        assert bad not in serialized


def test_funnel_compare_product_resolution_and_notes_filtering() -> None:
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("wb", "wb-1"), ("ozon", "oz-1"), ("ym", "ym-1")],
        dim_products=[
            ("wb", "999001", 999001, None, None, "ART-X"),
            ("ozon", "888001", None, 888002, "888001", "ART-X"),
        ],
        ym_mappings=[("ART-X", 777001)],
        notes=[
            ("n-global", date(2026, 10, 16), "promo", "Общая акция", "active", "all", "", "", ""),
            (
                "n-match",
                date(2026, 10, 17),
                "content_change",
                "Обновили фото",
                "active",
                "ozon",
                "oz-1",
                "888001",
                "ART-X",
            ),
            (
                "n-other",
                date(2026, 10, 18),
                "price_change",
                "Чужой товар",
                "active",
                "ozon",
                "oz-1",
                "555555",
                "ART-OTHER",
            ),
        ],
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace=None,
        offer_id="ART-X",
    )
    note_ids = [n["note_id"] for n in out["notes"]]
    assert note_ids == ["n-global", "n-match"]

    # Check that resolved product IDs were passed into ClickHouse queries
    all_params = [c.kwargs.get("parameters", {}) for c in ch.query.call_args_list]
    assert any(p.get("wb_nm_ids") == [999001] for p in all_params)
    assert any(p.get("ozon_pids") == [888002] for p in all_params)
    assert any(p.get("ym_pids") == [777001] for p in all_params)


def test_funnel_compare_graceful_when_notes_table_missing() -> None:
    ch = _make_multi_mp_client(
        accounts=[("ym", "ym-1")],
        notes_missing_table=True,
    )
    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=date(2026, 10, 1),
        period_a_to=date(2026, 10, 7),
        period_b_from=date(2026, 10, 8),
        period_b_to=date(2026, 10, 14),
        marketplace="ym",
    )
    assert out["notes"] == []


def test_funnel_compare_api_validation_and_rbac(
    api_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ch = api_client
    _as_role(monkeypatch, OrgMemberRole.viewer)

    ok_resp = client.get(
        "/api/v1/funnel/compare",
        headers={"X-API-Key": "viewer-key"},
        params={
            "period_a_from": "2026-10-01",
            "period_a_to": "2026-10-14",
            "period_b_from": "2026-10-15",
            "period_b_to": "2026-10-28",
            "marketplace": "all",
        },
    )
    assert ok_resp.status_code == 200

    bad_dates = client.get(
        "/api/v1/funnel/compare",
        headers={"X-API-Key": "viewer-key"},
        params={
            "period_a_from": "2026-10-14",
            "period_a_to": "2026-10-01",
            "period_b_from": "2026-10-15",
            "period_b_to": "2026-10-28",
        },
    )
    assert bad_dates.status_code == 422

    too_wide = client.get(
        "/api/v1/funnel/compare",
        headers={"X-API-Key": "viewer-key"},
        params={
            "period_a_from": "2025-01-01",
            "period_a_to": "2026-06-01",
            "period_b_from": "2026-06-02",
            "period_b_to": "2026-06-15",
        },
    )
    assert too_wide.status_code == 422

    bad_mp = client.get(
        "/api/v1/funnel/compare",
        headers={"X-API-Key": "viewer-key"},
        params={
            "period_a_from": "2026-10-01",
            "period_a_to": "2026-10-14",
            "period_b_from": "2026-10-15",
            "period_b_to": "2026-10-28",
            "marketplace": "amazon",
        },
    )
    assert bad_mp.status_code == 422


def test_funnel_compare_ym_single_period_in_all_mode_normalizes_zero() -> None:
    """Regression: asymmetric 1-period YM funnel must normalize empty side to 0.0, not None."""
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("ozon", "oz-1"), ("ym", "ym-1")],
        ozon_imp_by_period={
            pa_from: (5000, 200, 40, 14),
            pb_from: (6000, 250, 50, 14),
        },
        ozon_ord_by_period={
            pa_from: (10.0, 15000.0, 5),
            pb_from: (15.0, 22500.0, 7),
        },
        ozon_sales_by_period={
            pa_from: (8.0, 12000.0, 4),
            pb_from: (12.0, 18000.0, 6),
        },
        ym_funnel_by_period={
            # Period A intentionally absent (0 rows), Period B present
            pb_from: (4000, 150, 30, 8, 8000.0, 10),
        },
        ym_sales_by_period={
            pa_from: (0.0, 0.0, 0),
            pb_from: (6.0, 6000.0, 6),
        },
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="all",
    )
    steps = {s["step"]: s for s in out["steps"]}
    assert steps["impressions"]["value_a"] == 5000.0
    assert steps["impressions"]["value_b"] == 10000.0
    assert steps["orders"]["value_a"] == 10.0
    assert steps["orders"]["value_b"] == 23.0
    assert steps["orders_rub"]["value_a"] == 15000.0
    assert steps["orders_rub"]["value_b"] == 30500.0
    assert out["is_estimated"] is False
    assert out["data_status_reason"] is None


def test_funnel_compare_wb_product_id_matches_notes_by_offer_id() -> None:
    """Regression: filtering by WB product_id also matches WB notes keyed by offer_id."""
    pa_from, pa_to = date(2026, 10, 1), date(2026, 10, 14)
    pb_from, pb_to = date(2026, 10, 15), date(2026, 10, 28)

    ch = _make_multi_mp_client(
        accounts=[("wb", "wb-1")],
        wb_by_period={
            pa_from: (100, 10, 20, 5, 5000.0, 4, 4000.0, 5),
            pb_from: (120, 12, 24, 6, 6000.0, 5, 5000.0, 5),
        },
        dim_products=[
            ("wb", "111222", 111222, None, None, "WB-ART-1"),
        ],
        notes=[
            (
                "n-wb-offer",
                date(2026, 10, 16),
                "price_change",
                "Скидка WB по артикулу",
                "active",
                "wb",
                "wb-1",
                "",
                "WB-ART-1",
            ),
            (
                "n-wb-other",
                date(2026, 10, 17),
                "price_change",
                "Другой артикул",
                "active",
                "wb",
                "wb-1",
                "",
                "WB-ART-OTHER",
            ),
        ],
    )

    out = FunnelCompareService(ch, "org-1").compare(
        period_a_from=pa_from,
        period_a_to=pa_to,
        period_b_from=pb_from,
        period_b_to=pb_to,
        marketplace="wb",
        product_id="111222",
    )
    assert [n["note_id"] for n in out["notes"]] == ["n-wb-offer"]
