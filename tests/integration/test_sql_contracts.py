"""Every hand-written query must run against the migrated schema."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
RULE_FILES = sorted((ROOT_DIR / "automation" / "rules").glob("*.yml"))


@pytest.mark.parametrize("rule_file", RULE_FILES, ids=lambda p: p.stem)
def test_automation_rule_queries_run(integration_runtime: Any, rule_file: Path) -> None:
    rule = yaml.safe_load(rule_file.read_text(encoding="utf-8"))
    client = integration_runtime.ch_client()
    try:
        client.query(rule["query"], parameters=rule.get("params") or {})
    finally:
        client.close()


def test_insights_trigger_queries_run(integration_runtime: Any) -> None:
    from app.tasks.insights import BAD_ADS_SQL, STAGNANT_SQL, TURNOVER_SQL

    client = integration_runtime.ch_client()
    try:
        for sql in (TURNOVER_SQL, STAGNANT_SQL, BAD_ADS_SQL):
            client.query(sql, parameters={"oid": "default"})
    finally:
        client.close()


def test_worker_rule_queries_run(integration_runtime: Any) -> None:
    from app.tasks import bidder, repricer
    from app.utils.data_quality import collect_data_quality_metrics

    client = integration_runtime.ch_client()
    try:
        assert bidder.fetch_active_rules(client) == []
        assert repricer.fetch_active_rules(client) == []
        metrics = collect_data_quality_metrics(client)
        assert all(missing == 0 for missing in metrics.schema_missing.values())
    finally:
        client.close()


@pytest.mark.parametrize(
    "dataset", ["sales_daily", "stocks_current", "funnel_daily", "ads_daily", "kpis"]
)
def test_export_writes_csv_for_each_dataset(
    integration_runtime: Any, tmp_path: Path, dataset: str
) -> None:
    from app.tasks.exports import build_query_parameters, write_csv

    from common.exports import DATASETS, QUERIES_DIR

    client = integration_runtime.ch_client()
    try:
        target = tmp_path / f"{dataset}.csv"
        rows = write_csv(
            client,
            (QUERIES_DIR / DATASETS[dataset]).read_text(encoding="utf-8"),
            build_query_parameters(dataset, "default", {}),
            target,
        )
    finally:
        client.close()
    header = target.read_text(encoding="utf-8-sig").splitlines()[0]
    assert rows >= 0 and "marketplace" in header


def test_freshness_summary_on_empty_marts(integration_runtime: Any) -> None:
    from app.services.freshness_service import FreshnessService

    client = integration_runtime.ch_client()
    try:
        summary = FreshnessService(client, "default").summary()
    finally:
        client.close()
    assert {m["table"] for m in summary["marts"]} >= {"mrt_sales_daily"}
    assert all(m["updated_at"] is None or m["updated_at"].year > 2000 for m in summary["marts"])


def test_article_economics_and_daily_pnl_sql_contracts_all_marketplaces(
    integration_runtime: Any,
) -> None:
    from datetime import date, timedelta

    from app.services.article_economics_service import ArticleEconomicsService
    from app.services.daily_pnl_service import DailyPnlService

    client = integration_runtime.ch_client()
    try:
        for mp, acc in (("wb", "wb-contract"), ("ozon", "ozon-contract"), ("ym", "ym-contract")):
            client.command(
                "INSERT INTO dim_account (account_id, marketplace, title, organization_id) "
                "VALUES ({a:String}, {m:String}, {t:String}, 'default')",
                parameters={"a": acc, "m": mp, "t": f"{mp} contract"},
            )
        today = date.today()
        start = today - timedelta(days=7)

        econ = ArticleEconomicsService(client, "default").build(start, today)
        econ_warnings = econ.get("warnings") or []
        assert not any("Не удалось загрузить" in w for w in econ_warnings), econ_warnings
        assert econ.get("errors", []) == []

        pnl = DailyPnlService(client, "default").build(start, today)
        pnl_warnings = pnl.get("warnings") or []
        assert not any("Не удалось загрузить" in w for w in pnl_warnings), pnl_warnings
        assert pnl.get("errors", []) == []
    finally:
        client.close()


def test_pnl_service_realization_tax_sql_contracts_all_marketplaces(
    integration_runtime: Any, monkeypatch: Any
) -> None:
    from datetime import date

    from app.services.pnl_service import PnlService

    monkeypatch.setenv("PNL_REALIZATION_TAX_ENABLED", "true")
    monkeypatch.setenv("PNL_TAX_ORGANIZATION_ID", "default")
    monkeypatch.setenv("PNL_TAX_ACCOUNT_ID", "*")
    monkeypatch.setenv("PNL_TAX_RATE_PCT", "8")

    client = integration_runtime.ch_client()
    try:
        month = date.today().replace(day=1)
        for mp, acc in (("wb", "wb-tax"), ("ozon", "ozon-tax"), ("ym", "ym-tax")):
            client.command(
                "INSERT INTO dim_account (account_id, marketplace, title, organization_id) "
                "VALUES ({a:String}, {m:String}, {t:String}, 'default')",
                parameters={"a": acc, "m": mp, "t": f"{mp} tax"},
            )
            client.command(
                "INSERT INTO mrt_pnl_monthly "
                "(month, organization_id, marketplace, account_id, revenue_rub, net_profit_rub) "
                "VALUES ({mo:Date}, 'default', {m:String}, {a:String}, 1000.0, 200.0)",
                parameters={"mo": month, "m": mp, "a": acc},
            )
        rows = PnlService(client, "default").get_pnl()
        mps = {r.marketplace for r in rows}
        assert {"wb", "ozon", "ym"}.issubset(mps)
    finally:
        client.close()
