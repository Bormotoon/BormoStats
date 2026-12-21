"""WB API client."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from collectors.common.http_client import JsonHttpClient
from collectors.wb import endpoints

LOGGER = logging.getLogger(__name__)
MOSCOW_TZ = ZoneInfo("Europe/Moscow")


class WbApiClient:
    def __init__(
        self,
        statistics_token: str,
        analytics_token: str,
        finance_token: str = "",
        promotion_token: str = "",
        marketplace_token: str = "",
    ) -> None:
        self.statistics_token = statistics_token
        self.analytics_token = analytics_token
        # a token with the "Финансы" category; the statistics token often carries it too
        self.finance_token = finance_token or statistics_token
        self.promotion_token = promotion_token
        self.marketplace_token = marketplace_token
        self.statistics = JsonHttpClient(endpoints.STATISTICS_BASE_URL, marketplace="wb")
        self.analytics = JsonHttpClient(endpoints.ANALYTICS_BASE_URL, marketplace="wb")
        # one request per minute per method: the finance report may take minutes
        self.finance = JsonHttpClient(
            endpoints.FINANCE_BASE_URL, marketplace="wb", read_timeout_seconds=120.0
        )
        self.advert = JsonHttpClient(endpoints.ADVERT_BASE_URL, marketplace="wb")
        self.marketplace = JsonHttpClient(endpoints.MARKETPLACE_BASE_URL, marketplace="wb")

    def __enter__(self) -> WbApiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()

    def close(self) -> None:
        self.statistics.close()
        self.analytics.close()
        self.finance.close()
        self.advert.close()
        self.marketplace.close()

    def _statistics_headers(self) -> dict[str, str]:
        return {"Authorization": self.statistics_token}

    def _analytics_headers(self) -> dict[str, str]:
        return {"Authorization": self.analytics_token}

    def _finance_headers(self) -> dict[str, str]:
        return {"Authorization": self.finance_token}

    def _advert_headers(self) -> dict[str, str]:
        return {"Authorization": self.promotion_token}

    def _marketplace_headers(self) -> dict[str, str]:
        return {"Authorization": self.marketplace_token}

    # -- Promotion / Ads --

    def promotion_campaigns(self) -> list[dict[str, Any]]:
        """List WB promotion campaigns via paginated GET /api/advert/v3/adverts."""
        campaigns: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(endpoints.ADVERT_LIST_MAX_PAGES):
            params: dict[str, Any] = {"limit": endpoints.ADVERT_LIST_PAGE_LIMIT}
            if cursor:
                params["next"] = cursor
            payload = self.advert.get(
                endpoints.ADVERT_LIST_PATH,
                headers=self._advert_headers(),
                params=params,
            )
            if not isinstance(payload, dict):
                break
            page = payload.get("adverts") or []
            if isinstance(page, list):
                campaigns.extend(item for item in page if isinstance(item, dict))
            next_cursor = str(payload.get("next") or "").strip()
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return campaigns

    def promotion_fullstats(
        self, campaign_ids: list[int], date_from: date, date_to: date
    ) -> list[dict[str, Any]]:
        """Daily statistics for WB promotion campaigns over [date_from, date_to] (chunked <=31d)."""
        if not campaign_ids or date_from > date_to:
            return []
        stats: list[dict[str, Any]] = []
        cur_from = date_from
        while cur_from <= date_to:
            cur_to = min(cur_from + timedelta(days=30), date_to)
            interval = {"begin": cur_from.isoformat(), "end": cur_to.isoformat()}
            for idx in range(0, len(campaign_ids), 100):
                chunk = campaign_ids[idx : idx + 100]
                body = [{"id": cid, "interval": interval} for cid in chunk]
                payload = self.advert.post(
                    endpoints.ADVERT_FULLSTATS_PATH,
                    headers=self._advert_headers(),
                    json=body,
                )
                if isinstance(payload, list):
                    stats.extend(item for item in payload if isinstance(item, dict))
            cur_from = cur_to + timedelta(days=1)
        return stats

    @staticmethod
    def _normalize_cluster_items(
        items: Sequence[tuple[int, int] | dict[str, Any] | int],
    ) -> list[dict[str, int]]:
        normalized: list[dict[str, int]] = []
        seen: set[tuple[int, int]] = set()
        for raw in items:
            advert_id = 0
            nm_id = 0
            if isinstance(raw, dict):
                try:
                    advert_id = int(
                        raw.get("advert_id") or raw.get("advertId") or raw.get("id") or 0
                    )
                except TypeError, ValueError:
                    advert_id = 0
                try:
                    nm_id = int(raw.get("nm_id") or raw.get("nmId") or 0)
                except TypeError, ValueError:
                    nm_id = 0
            elif isinstance(raw, tuple | list) and len(raw) >= 2:
                try:
                    advert_id = int(raw[0])
                    nm_id = int(raw[1])
                except TypeError, ValueError:
                    advert_id = 0
            elif isinstance(raw, int):
                advert_id = raw
            if advert_id <= 0 or nm_id < 0:
                continue
            key = (advert_id, nm_id)
            if key in seen:
                continue
            seen.add(key)
            entry: dict[str, int] = {"advert_id": advert_id}
            if nm_id > 0:
                entry["nm_id"] = nm_id
            normalized.append(entry)
        return normalized

    @staticmethod
    def _extract_cluster_records(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            has_campaign = any(
                payload.get(k) is not None
                for k in ("advert_id", "advertId", "campaign_id", "campaignId", "id")
            )
            if not has_campaign:
                for key in ("stats", "items", "clusters", "data"):
                    nested = payload.get(key)
                    if isinstance(nested, list):
                        return [item for item in nested if isinstance(item, dict)]
            if payload:
                return [payload]
        return []

    def promotion_cluster_stats(
        self,
        items: Sequence[tuple[int, int] | dict[str, Any] | int],
        date_from: date,
        date_to: date,
    ) -> list[dict[str, Any]]:
        """Search cluster / normquery stats over ``[date_from, date_to]`` (<=31d, <=100 items)."""
        normalized = self._normalize_cluster_items(items)
        if not normalized or date_from > date_to:
            return []
        records: list[dict[str, Any]] = []
        cur_from = date_from
        while cur_from <= date_to:
            cur_to = min(cur_from + timedelta(days=30), date_to)
            for idx in range(0, len(normalized), 100):
                chunk = normalized[idx : idx + 100]
                body = {
                    "from": cur_from.isoformat(),
                    "to": cur_to.isoformat(),
                    "items": chunk,
                }
                payload = self.advert.post(
                    endpoints.ADVERT_NORMQUERY_STATS_PATH,
                    headers=self._advert_headers(),
                    json=body,
                )
                records.extend(self._extract_cluster_records(payload))
            cur_from = cur_to + timedelta(days=1)
        return records

    def promotion_normquery_list(
        self, items: Sequence[tuple[int, int] | dict[str, Any] | int]
    ) -> list[dict[str, Any]]:
        """Active and excluded normqueries for ``(advert_id, nm_id)`` pairs."""
        normalized = self._normalize_cluster_items(items)
        if not normalized:
            return []
        records: list[dict[str, Any]] = []
        for idx in range(0, len(normalized), 100):
            chunk = normalized[idx : idx + 100]
            payload = self.advert.post(
                endpoints.ADVERT_NORMQUERY_LIST_PATH,
                headers=self._advert_headers(),
                json={"items": chunk},
            )
            records.extend(self._extract_cluster_records(payload))
        return records

    def promotion_auto_stat_words(self, advert_id: int) -> dict[str, Any]:
        """Word clusters and excluded phrases for an auto campaign."""
        if advert_id <= 0:
            return {}
        payload = self.advert.get(
            endpoints.ADVERT_AUTO_STAT_WORDS_PATH,
            headers=self._advert_headers(),
            params={"id": advert_id},
        )
        return payload if isinstance(payload, dict) else {}

    # -- Finance --

    def account_balance(self) -> dict[str, Any]:
        """The balance widget of the seller cabinet: ``current`` and ``for_withdraw``."""
        payload = self.finance.get(endpoints.BALANCE_PATH, headers=self._finance_headers())
        return payload if isinstance(payload, dict) else {}

    def sales_report_lines(self, date_from: date, date_to: date) -> list[dict[str, Any]]:
        """Lines of the daily realization reports of ``[date_from, date_to]`` (Moscow days).

        Pages follow ``rrdId`` until the method answers 204 (an empty body).
        """
        collected: list[dict[str, Any]] = []
        rrd_id = 0
        for _ in range(endpoints.SALES_REPORT_MAX_PAGES):
            payload = self.finance.post(
                endpoints.SALES_REPORT_DETAILED_PATH,
                headers=self._finance_headers(),
                json={
                    "dateFrom": date_from.isoformat(),
                    "dateTo": date_to.isoformat(),
                    "period": "daily",
                    "limit": endpoints.SALES_REPORT_PAGE_LIMIT,
                    "rrdId": rrd_id,
                },
            )
            lines = [item for item in payload or [] if isinstance(item, dict)]
            collected.extend(lines)
            if len(lines) < endpoints.SALES_REPORT_PAGE_LIMIT:
                return collected
            next_id = int(lines[-1].get("rrdId") or 0)
            if next_id <= rrd_id:
                raise RuntimeError(f"wb sales report returned rrdId {next_id} after {rrd_id}")
            rrd_id = next_id
        raise RuntimeError(
            f"wb sales report exceeded {endpoints.SALES_REPORT_MAX_PAGES} pages "
            f"for {date_from}..{date_to}"
        )

    def _format_date_from(self, date_from: datetime, flag: int) -> str:
        aware = date_from if date_from.tzinfo is not None else date_from.replace(tzinfo=UTC)
        msk = aware.astimezone(MOSCOW_TZ)
        if flag == 1:
            return msk.strftime("%Y-%m-%d")
        return msk.strftime("%Y-%m-%dT%H:%M:%S")

    def sales_since(self, date_from: datetime, flag: int = 0) -> list[dict[str, Any]]:
        payload = self.statistics.get(
            endpoints.SALES_PATH,
            headers=self._statistics_headers(),
            params={"dateFrom": self._format_date_from(date_from, flag), "flag": flag},
        )
        return payload if isinstance(payload, list) else []

    def sales_for_day(self, day: date) -> list[dict[str, Any]]:
        return self.sales_since(datetime.combine(day, time.min, tzinfo=UTC), flag=1)

    def orders_since(self, date_from: datetime, flag: int = 0) -> list[dict[str, Any]]:
        payload = self.statistics.get(
            endpoints.ORDERS_PATH,
            headers=self._statistics_headers(),
            params={"dateFrom": self._format_date_from(date_from, flag), "flag": flag},
        )
        return payload if isinstance(payload, list) else []

    def orders_for_day(self, day: date) -> list[dict[str, Any]]:
        return self.orders_since(datetime.combine(day, time.min, tzinfo=UTC), flag=1)

    def stocks(self) -> list[dict[str, Any]]:
        """Current stocks on WB warehouses, one record per size and warehouse."""
        records: list[dict[str, Any]] = []
        offset = 0
        while True:
            payload = self.analytics.post(
                endpoints.STOCKS_PATH,
                headers=self._analytics_headers(),
                json={"limit": endpoints.STOCKS_PAGE_LIMIT, "offset": offset},
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                break
            records.extend(item for item in items if isinstance(item, dict))
            if len(items) < endpoints.STOCKS_PAGE_LIMIT:
                break
            offset += endpoints.STOCKS_PAGE_LIMIT
        return records

    def seller_warehouses_stocks(
        self,
        limit: int = endpoints.STOCKS_PAGE_LIMIT,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Current stocks on seller warehouses (FBS/DBS/DBW/Pickup).

        WB returns HTTP 204 No Content (``None``) when seller warehouses have no stocks.
        """
        records: list[dict[str, Any]] = []
        cur_offset = offset
        page_limit = max(1, min(limit, endpoints.STOCKS_PAGE_LIMIT))
        while True:
            payload = self.analytics.post(
                endpoints.SELLER_WAREHOUSES_STOCKS_PATH,
                headers=self._analytics_headers(),
                json={"limit": page_limit, "offset": cur_offset},
            )
            if payload is None:
                break
            if isinstance(payload, list):
                items: Any = payload
            elif isinstance(payload, dict):
                data = payload.get("data")
                if isinstance(data, list):
                    items = data
                elif isinstance(data, dict):
                    items = data.get("items")
                else:
                    items = payload.get("items")
            else:
                break
            if not isinstance(items, list) or not items:
                break
            records.extend(item for item in items if isinstance(item, dict))
            if len(items) < page_limit:
                break
            cur_offset += page_limit
        return records

    def marketplace_warehouses(self) -> list[dict[str, Any]]:
        """Seller warehouses directory from ``GET /api/v3/warehouses``."""
        if not self.marketplace_token:
            LOGGER.warning("wb_marketplace_token_missing_for_warehouses")
            return []
        try:
            payload = self.marketplace.get(
                endpoints.MARKETPLACE_WAREHOUSES_PATH,
                headers=self._marketplace_headers(),
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                LOGGER.warning(
                    "wb_marketplace_warehouses_unauthorized status=%s",
                    exc.response.status_code,
                )
                return []
            raise
        if not isinstance(payload, list):
            return []
        return [item for item in payload if isinstance(item, dict)]

    def marketplace_warehouse_stocks(
        self, warehouse_id: int, chrt_ids: Sequence[int]
    ) -> list[dict[str, Any]]:
        """Fallback FBS stocks from ``POST /api/v3/stocks/{warehouse_id}`` in batches of 1000."""
        if not self.marketplace_token or not chrt_ids:
            return []
        unique_ids = list(dict.fromkeys(int(cid) for cid in chrt_ids if int(cid) > 0))
        if not unique_ids:
            return []
        path = endpoints.MARKETPLACE_STOCKS_PATH.format(warehouse_id=warehouse_id)
        records: list[dict[str, Any]] = []
        batch_size = endpoints.MARKETPLACE_STOCKS_BATCH
        for start in range(0, len(unique_ids), batch_size):
            chunk = unique_ids[start : start + batch_size]
            payload = self.marketplace.post(
                path,
                headers=self._marketplace_headers(),
                json={"chrtIds": chunk},
            )
            stocks = payload.get("stocks") if isinstance(payload, dict) else payload
            if not isinstance(stocks, list):
                continue
            for item in stocks:
                if isinstance(item, dict):
                    records.append({**item, "warehouseId": warehouse_id})
        return records

    def funnel_daily(self, from_day: date, to_day: date) -> list[dict[str, Any]]:
        """Return one v3 product record per card and day in ``[from_day, to_day]``.

        v3 aggregates over the selected period, so each day is requested separately.
        """
        records: list[dict[str, Any]] = []
        day = from_day
        while day <= to_day:
            records.extend(self._funnel_products_for_day(day))
            day += timedelta(days=1)
        return records

    def _funnel_products_for_day(self, day: date) -> list[dict[str, Any]]:
        day_str = day.strftime("%Y-%m-%d")
        records: list[dict[str, Any]] = []
        offset = 0
        while True:
            payload = self.analytics.post(
                endpoints.FUNNEL_PATH,
                headers=self._analytics_headers(),
                json={
                    "selectedPeriod": {"start": day_str, "end": day_str},
                    "limit": endpoints.FUNNEL_PAGE_LIMIT,
                    "offset": offset,
                },
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            products = data.get("products") if isinstance(data, dict) else None
            if not isinstance(products, list):
                break
            currency = data.get("currency") if isinstance(data, dict) else None
            for item in products:
                if isinstance(item, dict):
                    records.append({**item, "currency": currency or "RUB"})
            if len(products) < endpoints.FUNNEL_PAGE_LIMIT:
                break
            offset += endpoints.FUNNEL_PAGE_LIMIT
        return records


class WbCatalogClient:
    """Product cards (Content API) and seller prices (Prices API) for the history store."""

    def __init__(self, content_token: str, prices_token: str = "") -> None:
        self.content_token = content_token
        self.prices_token = prices_token
        self.content = JsonHttpClient(endpoints.CONTENT_BASE_URL, marketplace="wb")
        self.prices_http = JsonHttpClient(endpoints.PRICES_BASE_URL, marketplace="wb")

    def __enter__(self) -> WbCatalogClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()

    def close(self) -> None:
        self.content.close()
        self.prices_http.close()

    def cards(self) -> list[dict[str, Any]]:
        """Every product card, following the ``updatedAt``/``nmID`` cursor to the end."""
        limit = endpoints.CARDS_PAGE_LIMIT
        cursor: dict[str, Any] = {"limit": limit}
        collected: list[dict[str, Any]] = []
        seen_cursors: set[tuple[Any, Any]] = set()
        for _ in range(endpoints.CARDS_MAX_PAGES):
            payload = self.content.post(
                endpoints.CARDS_LIST_PATH,
                headers={"Authorization": self.content_token},
                json={"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}},
            )
            if not isinstance(payload, dict):
                break
            cards = payload.get("cards")
            page = (
                [card for card in cards if isinstance(card, dict)]
                if isinstance(cards, list)
                else []
            )
            collected.extend(page)
            meta = payload.get("cursor")
            meta = meta if isinstance(meta, dict) else {}
            total = meta.get("total")
            if not page or (isinstance(total, int) and total < limit):
                return collected
            marker = (meta.get("updatedAt"), meta.get("nmID"))
            if marker in seen_cursors or marker == (None, None):
                raise RuntimeError("wb cards list returned the same cursor twice")
            seen_cursors.add(marker)
            cursor = {"limit": limit, "updatedAt": marker[0], "nmID": marker[1]}
        raise RuntimeError(f"wb cards list exceeded {endpoints.CARDS_MAX_PAGES} pages")

    def prices(self) -> list[dict[str, Any]]:
        """Seller prices and discounts per card (``listGoods``), paged by offset."""
        limit = endpoints.PRICES_PAGE_LIMIT
        collected: list[dict[str, Any]] = []
        offset = 0
        while True:
            payload = self.prices_http.get(
                endpoints.PRICES_LIST_PATH,
                headers={"Authorization": self.prices_token},
                params={"limit": limit, "offset": offset},
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            goods = data.get("listGoods") if isinstance(data, dict) else None
            if not isinstance(goods, list):
                break
            collected.extend(item for item in goods if isinstance(item, dict))
            if len(goods) < limit:
                break
            offset += limit
        return collected
