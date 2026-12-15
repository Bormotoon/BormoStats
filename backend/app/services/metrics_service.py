"""Service layer for analytics metrics.

Every query is scoped to one organization: rows are limited to the accounts that
``dim_account`` assigns to ``organization_id`` (see ``app.services.tenancy``).
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import clickhouse_connect
from app.db.ch import PARTITION_LOCAL_FINAL, query_dicts
from app.services.query_cache import QueryCache
from app.services.sql_loader import load_sql

_QUERIES_DIR = Path(__file__).resolve().parents[1] / "db" / "queries"


def _load_sql(name: str) -> str:
    return load_sql(_QUERIES_DIR, name)


class MetricsService:
    def __init__(
        self,
        client: clickhouse_connect.driver.Client,
        cache: QueryCache | None = None,
    ) -> None:
        self.client = client
        self.cache = cache

    def _run(self, query_name: str, **parameters: Any) -> list[dict[str, Any]]:
        def compute() -> list[dict[str, Any]]:
            # the marts are read FINAL: a rebuild inserts new rows before merges drop the old
            return query_dicts(
                self.client, _load_sql(query_name), parameters, settings=PARTITION_LOCAL_FINAL
            )

        if self.cache is None:
            return compute()
        # Old workers may still warm stock rows without valuation fields.
        cache_name = "stocks.sql:valuation-v1" if query_name == "stocks.sql" else query_name
        return self.cache.get_or_compute(cache_name, parameters, compute)

    def sales_daily(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
        fulfillment_model: str = "",
    ) -> list[dict[str, Any]]:
        return self._run(
            "sales.sql",
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
            fulfillment_model=fulfillment_model,
        )

    def sales_monthly(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        return self._run(
            "sales_monthly.sql",
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )

    def stocks_current(
        self,
        *,
        organization_id: str,
        marketplace: str,
        account_id: str,
        as_of: date | None = None,
        limit: int,
        offset: int,
        include_costs: bool = False,
        fulfillment_model: str = "",
    ) -> list[dict[str, Any]]:
        resolved_as_of = as_of or datetime.now(ZoneInfo("Europe/Moscow")).date()
        return self._run(
            "stocks.sql",
            organization_id=organization_id,
            marketplace=marketplace,
            account_id=account_id,
            as_of=resolved_as_of,
            limit=limit,
            offset=offset,
            include_costs=1 if include_costs else 0,
            fulfillment_model=fulfillment_model,
        )

    def funnel_daily(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        return self._run(
            "funnel.sql",
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )

    def ads_daily(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        return self._run(
            "ads.sql",
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )

    def kpis(
        self,
        *,
        organization_id: str,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        return self._run(
            "kpis.sql",
            organization_id=organization_id,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )

    def finance_daily(
        self,
        *,
        organization_id: str,
        date_from: date,
        date_to: date,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        return self._run(
            "finance_daily.sql",
            organization_id=organization_id,
            date_from=date_from,
            date_to=date_to,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )

    def finance_balance(
        self,
        *,
        organization_id: str,
        marketplace: str,
        account_id: str,
        limit: int,
        offset: int,
        as_of: date | None = None,
    ) -> list[dict[str, Any]]:
        return self._run(
            "finance_balance.sql",
            as_of=as_of or datetime.now(ZoneInfo("Europe/Moscow")).date(),
            organization_id=organization_id,
            marketplace=marketplace,
            account_id=account_id,
            limit=limit,
            offset=offset,
        )
