"""Unit tests for Double ABC (Revenue x Margin), ROI/GMROI, filters, RBAC, and XLSX export."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import pytest
from app.core.auth import ROLE_SCOPES, AuthContext, AuthMethod
from app.core.deps import get_ch_client
from app.main import app
from app.models.organization import OrgMemberRole
from app.services.abc_xyz_service import AbcXyzService
from fastapi.testclient import TestClient

FORBIDDEN_WB_TERMS = ("СПП WB", "склад WB", "штрафы ВБ", "nmID")


def _enriched_row(
    *,
    day: str = "2026-10-24",
    marketplace: str = "ozon",
    account_id: str = "acc-oz-1",
    product_id: str = "oz-100",
    revenue_60d: float = 10000.0,
    share_pct: float = 0.5,
    cum_share_pct: float = 0.5,
    abc_class: str = "A",
    daily_mean_qty: float = 2.0,
    daily_stddev_qty: float = 0.4,
    cv_pct: float = 20.0,
    xyz_class: str = "Y",
    offer_id: str | None = "ART-100",
    title: str | None = "Товар синтетический",
    image_url: str | None = "https://example.com/img.jpg",
    profit_60d: float | None = 3000.0,
    total_cost_60d: float | None = 4000.0,
    net_qty_60d: int | None = 20,
    profit_rows: int | None = 10,
    offer_cost_rub: float | None = 200.0,
    is_confirmed_zero: int | None = 0,
    v_cost_rub: float | None = None,
    legacy_cost_rub: float | None = None,
    latest_stock_qty: float | None = 40.0,
    avg_stock_qty_60d: float | None = 30.0,
    stock_days_60d: int | None = 60,
    sku_ad_cost_60d: float | None = 600.0,
    sku_ad_rows: int | None = 5,
    acc_ad_cost_60d: float | None = 600.0,
) -> tuple[Any, ...]:
    return (
        day,
        marketplace,
        account_id,
        product_id,
        revenue_60d,
        share_pct,
        cum_share_pct,
        abc_class,
        daily_mean_qty,
        daily_stddev_qty,
        cv_pct,
        xyz_class,
        offer_id,
        title,
        image_url,
        profit_60d,
        total_cost_60d,
        net_qty_60d,
        profit_rows,
        offer_cost_rub,
        is_confirmed_zero,
        v_cost_rub,
        legacy_cost_rub,
        latest_stock_qty,
        avg_stock_qty_60d,
        stock_days_60d,
        sku_ad_cost_60d,
        sku_ad_rows,
        acc_ad_cost_60d,
    )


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


def test_double_abc_prior_to_addition_pareto_and_loss_class_d() -> None:
    """Hero SKU >80% gets A (prior-to-addition), negative margin gets D (margin eater)."""
    ch = MagicMock()
    ch.query.return_value.result_rows = [
        # SKU 1: 85% of revenue (must get A, not B!), 82% of positive margin (must get A!)
        _enriched_row(
            marketplace="ozon",
            product_id="sku-hero",
            offer_id="HERO-1",
            revenue_60d=85000.0,
            profit_60d=18000.0,
            total_cost_60d=20000.0,
            sku_ad_cost_60d=2000.0,
            acc_ad_cost_60d=2000.0,
        ),
        # SKU 2: 10% of revenue (prior_rev = 0.85 -> B), positive margin 18% (prior = 0.82 -> B)
        _enriched_row(
            marketplace="ozon",
            product_id="sku-mid",
            offer_id="MID-2",
            revenue_60d=10000.0,
            profit_60d=4000.0,
            total_cost_60d=3000.0,
            sku_ad_cost_60d=500.0,
            acc_ad_cost_60d=2000.0,
        ),
        # SKU 3: 5% of revenue (prior_rev = 0.95 -> C), negative margin -> D (is_loss=True)
        _enriched_row(
            marketplace="ozon",
            product_id="sku-loss",
            offer_id="LOSS-3",
            revenue_60d=5000.0,
            profit_60d=-1500.0,
            total_cost_60d=2000.0,
            sku_ad_cost_60d=300.0,
            acc_ad_cost_60d=2000.0,
        ),
    ]

    rows = AbcXyzService(ch, "org-1").get_analysis("ozon")
    by_id = {r["product_id"]: r for r in rows}

    assert by_id["sku-hero"]["abc_revenue_class"] == "A"
    assert by_id["sku-hero"]["abc_margin_class"] == "A"
    assert by_id["sku-hero"]["abc_combined"] == "AA"
    assert by_id["sku-hero"]["is_loss"] is False
    assert by_id["sku-hero"]["is_margin_eater"] is False

    assert by_id["sku-mid"]["abc_revenue_class"] == "B"
    assert by_id["sku-mid"]["abc_margin_class"] == "B"
    assert by_id["sku-mid"]["abc_combined"] == "BB"

    assert by_id["sku-loss"]["abc_revenue_class"] == "C"
    assert by_id["sku-loss"]["abc_margin_class"] == "D"
    assert by_id["sku-loss"]["abc_combined"] == "CD"
    assert by_id["sku-loss"]["is_loss"] is True
    assert by_id["sku-loss"]["margin_share_pct"] == 0.0
    assert by_id["sku-loss"]["margin_cum_share_pct"] == 1.0


def test_margin_eater_detection_and_post_pareto_filters() -> None:
    """Revenue A + Margin C/D is flagged as margin eater; filters apply after Pareto."""
    ch = MagicMock()
    ch.query.return_value.result_rows = [
        # High revenue (50%), negative margin -> A + D = AD (margin eater)
        _enriched_row(
            marketplace="wb",
            product_id="wb-1",
            offer_id="WB-EATER",
            revenue_60d=50000.0,
            profit_60d=-500.0,
            total_cost_60d=15000.0,
            sku_ad_cost_60d=0.0,
            sku_ad_rows=0,
            acc_ad_cost_60d=0.0,
        ),
        # High revenue (35%, prior=0.50 -> A), small positive margin -> A + C = AC (margin eater)
        _enriched_row(
            marketplace="wb",
            product_id="wb-2",
            offer_id="WB-LOW-M",
            revenue_60d=35000.0,
            profit_60d=200.0,
            total_cost_60d=10000.0,
            sku_ad_cost_60d=0.0,
            sku_ad_rows=0,
            acc_ad_cost_60d=0.0,
        ),
        # Lower revenue (15%, prior=0.85 -> B), huge positive margin -> B + A = BA
        _enriched_row(
            marketplace="wb",
            product_id="wb-3",
            offer_id="WB-STAR",
            revenue_60d=15000.0,
            profit_60d=10000.0,
            total_cost_60d=2000.0,
            sku_ad_cost_60d=0.0,
            sku_ad_rows=0,
            acc_ad_cost_60d=0.0,
        ),
    ]

    svc = AbcXyzService(ch, "org-1")
    eaters = svc.get_analysis("wb", margin_eaters_only=True)
    assert [r["product_id"] for r in eaters] == ["wb-1", "wb-2"]
    assert eaters[0]["abc_combined"] == "AD"
    assert eaters[1]["abc_combined"] == "AC"

    ad_only = svc.get_analysis("wb", combined_class="ad")
    assert [r["product_id"] for r in ad_only] == ["wb-1"]

    b_rev = svc.get_analysis("wb", abc_revenue_class="B")
    assert [r["product_id"] for r in b_rev] == ["wb-3"]

    d_margin = svc.get_analysis("wb", abc_margin_class="D")
    assert [r["product_id"] for r in d_margin] == ["wb-1"]


def test_roi_gmroi_turnover_and_confirmed_zero_vs_missing_cost() -> None:
    """Checks ROI, GMROI, annualized GMROI, turnover days, and confirmed_zero vs missing cost."""
    ch = MagicMock()
    ch.query.return_value.result_rows = [
        # Normal confirmed cost: stock_cost = 40*200 = 8000, avg_stock_cost = 30*200 = 6000
        # margin=3000, sku_ad=600 -> net_profit=2400, cogs=4000 -> roi=60.0%, gmroi=0.5
        _enriched_row(
            marketplace="ym",
            product_id="ym-1",
            offer_id="YM-1",
            daily_mean_qty=2.0,
            profit_60d=3000.0,
            total_cost_60d=4000.0,
            offer_cost_rub=200.0,
            is_confirmed_zero=0,
            latest_stock_qty=40.0,
            avg_stock_qty_60d=30.0,
            stock_days_60d=45,
            sku_ad_cost_60d=600.0,
            sku_ad_rows=4,
            acc_ad_cost_60d=600.0,
        ),
        # Confirmed zero cost (is_confirmed_zero=1): margin known, cogs=0 -> roi=None, gmroi=None
        _enriched_row(
            marketplace="ym",
            product_id="ym-zero-ok",
            offer_id="YM-Z1",
            daily_mean_qty=1.0,
            profit_60d=1500.0,
            total_cost_60d=0.0,
            offer_cost_rub=0.0,
            is_confirmed_zero=1,
            latest_stock_qty=10.0,
            avg_stock_qty_60d=10.0,
            stock_days_60d=1,
            sku_ad_cost_60d=0.0,
            sku_ad_rows=1,
            acc_ad_cost_60d=600.0,
        ),
        # Unconfirmed zero cost (is_confirmed_zero=0): treated as missing cost!
        _enriched_row(
            marketplace="ym",
            product_id="ym-unconf",
            offer_id="YM-U",
            daily_mean_qty=0.0,
            profit_60d=900.0,
            total_cost_60d=0.0,
            offer_cost_rub=0.0,
            is_confirmed_zero=0,
            latest_stock_qty=5.0,
            avg_stock_qty_60d=5.0,
            stock_days_60d=1,
            sku_ad_cost_60d=0.0,
            sku_ad_rows=0,
            acc_ad_cost_60d=0.0,
        ),
    ]

    rows = AbcXyzService(ch, "org-1").get_analysis("ym")
    by_id = {r["product_id"]: r for r in rows}

    r1 = by_id["ym-1"]
    assert r1["cost_status"] == "confirmed"
    assert r1["stock_cost_rub"] == 8000.0
    assert r1["avg_stock_cost_rub"] == 6000.0
    assert r1["net_profit_60d"] == 2400.0
    assert r1["roi_pct"] == 60.0
    assert r1["gmroi"] == 0.5
    assert r1["gmroi_annualized"] == pytest.approx(0.5 * (365.0 / 60.0), abs=1e-4)
    assert r1["turnover_days"] == 20.0
    assert r1["is_estimated"] is False

    r_zero = by_id["ym-zero-ok"]
    assert r_zero["cost_status"] == "confirmed_zero"
    assert r_zero["margin_60d"] == 1500.0
    assert r_zero["stock_cost_rub"] == 0.0
    assert r_zero["roi_pct"] is None
    assert r_zero["gmroi"] is None
    assert r_zero["turnover_days"] == 10.0

    r_unconf = by_id["ym-unconf"]
    assert r_unconf["cost_status"] == "missing"
    assert r_unconf["margin_60d"] is None
    assert r_unconf["abc_margin_class"] == "—"
    assert r_unconf["abc_combined"] == f"{r_unconf['abc_revenue_class']}—"
    assert r_unconf["is_estimated"] is True
    assert r_unconf["turnover_days"] is None


@pytest.mark.parametrize("mp_mode", ["wb", "ozon", "ym", "all"])
def test_four_marketplace_modes_parity_and_tenancy(
    api_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    mp_mode: str,
) -> None:
    """All 4 marketplace modes work via API, scope to caller org, and avoid WB leakage."""
    client, ch = api_client
    _as_role(monkeypatch, OrgMemberRole.manager, org="org-parity")
    ch.query.return_value.result_rows = [
        _enriched_row(
            marketplace="ozon" if mp_mode == "all" else mp_mode,
            product_id="p-1",
            offer_id="OFF-1",
            revenue_60d=12000.0,
            profit_60d=3000.0,
            total_cost_60d=6000.0,
            sku_ad_cost_60d=0.0 if mp_mode == "wb" else 500.0,
            sku_ad_rows=0 if mp_mode == "wb" else 3,
            acc_ad_cost_60d=400.0 if mp_mode == "wb" else 500.0,
        )
    ]

    resp = client.get(
        "/api/v1/abc-xyz",
        headers={"X-API-Key": "user-key"},
        params={"marketplace": mp_mode, "account_id": "acc-1"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data) == 1
    assert data[0]["abc_revenue_class"] == "A"
    assert data[0]["abc_margin_class"] == "A"

    sql = ch.query.call_args.args[0]
    params = ch.query.call_args.kwargs["parameters"]
    assert params["oid"] == "org-parity"
    assert params["aid"] == "acc-1"
    assert "dim_account" in sql
    if mp_mode == "all":
        assert "mp" not in params
        assert "a.marketplace = {mp:String}" not in sql
    else:
        assert params["mp"] == mp_mode
        assert "a.marketplace = {mp:String}" in sql

    if mp_mode != "wb":
        serialized = str(data)
        for bad in FORBIDDEN_WB_TERMS:
            assert bad not in serialized


def test_abc_xyz_rbac_and_validation(
    api_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ch = api_client

    _as_role(monkeypatch, OrgMemberRole.viewer)
    assert client.get("/api/v1/abc-xyz", headers={"X-API-Key": "k"}).status_code == 403
    assert client.get("/api/v1/abc-xyz/export.xlsx", headers={"X-API-Key": "k"}).status_code == 403

    _as_role(monkeypatch, OrgMemberRole.manager)
    invalid_mp = client.get(
        "/api/v1/abc-xyz",
        headers={"X-API-Key": "k"},
        params={"marketplace": "amazon"},
    )
    assert invalid_mp.status_code == 422

    too_long_acc = client.get(
        "/api/v1/abc-xyz",
        headers={"X-API-Key": "k"},
        params={"account_id": "a" * 65},
    )
    assert too_long_acc.status_code == 422


def test_abc_xyz_export_xlsx_ooxml_structure_and_terminology(
    api_client: tuple[TestClient, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, ch = api_client
    _as_role(monkeypatch, OrgMemberRole.manager)
    ch.query.return_value.result_rows = [
        _enriched_row(
            marketplace="ozon",
            product_id="oz-1",
            offer_id="ART-OZ",
            title="Товар Ozon",
            revenue_60d=10000.0,
            profit_60d=-250.0,
            total_cost_60d=5000.0,
            sku_ad_cost_60d=100.0,
        ),
        _enriched_row(
            marketplace="ym",
            product_id="ym-1",
            offer_id="ART-YM",
            title="Товар YM",
            revenue_60d=5000.0,
            profit_60d=None,
            total_cost_60d=None,
            profit_rows=0,
            offer_cost_rub=None,
        ),
    ]

    resp = client.get(
        "/api/v1/abc-xyz/export.xlsx",
        headers={"X-API-Key": "k"},
        params={"marketplace": "all"},
    )
    assert resp.status_code == 200
    assert (
        resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert 'filename="abc_xyz_all.xlsx"' in resp.headers["content-disposition"]

    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    names = set(zf.namelist())
    assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"} <= names

    wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
    assert 'name="ABC-XYZ"' in wb_xml

    sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
    root = ET.fromstring(sheet_xml)
    text_values = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
    joined = " | ".join(text_values)

    assert "Артикул продавца" in text_values
    assert "Артикул площадки" in text_values
    assert "Убыток (D)" in text_values
    assert "Ozon" in text_values
    assert "Яндекс Маркет" in text_values
    assert "—" in text_values
    for bad in FORBIDDEN_WB_TERMS:
        assert bad not in joined


@pytest.mark.parametrize("mp_mode", ["ym", "all", None])
def test_clickhouse_sql_avoids_illegal_aggregation_and_nullable_join_on(
    mp_mode: str | None,
) -> None:
    """Regression: ClickHouse 26.3 ILLEGAL_AGGREGATION & Nullable/single-table JOIN ON."""
    ch = MagicMock()
    ch.query.return_value.result_rows = []
    AbcXyzService(ch, "org-1").get_analysis(mp_mode)
    sql = ch.query.call_args.args[0]

    assert "max(market_sku) AS market_sku" not in sql
    assert "max(market_sku) AS mapped_market_sku" in sql
    assert "m.mapped_market_sku" in sql
    assert "ifNull(anyIf(offer_id, ifNull(offer_id, '') != ''), '') AS offer_id" in sql
    assert "WHERE organization_id = {oid:String} AND offer_id != ''" in sql
    assert "ON oc.offer_id = p.offer_id" in sql
    assert "ON oc.offer_id = p.offer_id AND p.offer_id != ''" not in sql
