"""Public WB API client for competitor product data.

Aligned with Vladimir-Human/ru-marketplace-mcp (MIT License):
uses /cards/v4/detail, /exactmatch/ru/common/v9/search, dest=-1257786, locale=ru,
and optional curl_cffi TLS impersonation (Angie edge often refuses httpx with 403).
"""

from __future__ import annotations

import contextlib
import importlib
from typing import Any

import httpx

from collectors.common.http_client import JsonHttpClient
from collectors.competitor.endpoints import (
    WB_CARD_BATCH_SIZE,
    WB_CARD_DETAIL_PATH,
    WB_DEST,
    WB_LOCALE,
    WB_PUBLIC_BASE_URL,
    WB_SEARCH_BASE_URL,
    WB_SEARCH_MAX_PAGES,
    WB_SEARCH_PATH,
)
from collectors.competitor.errors import (
    CompetitorErrorCode,
    CompetitorFetchError,
    classify_http_error,
)
from collectors.competitor.pacing import PolitePacer, is_curl_cffi_available

WB_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
    "Origin": "https://www.wildberries.ru",
    "Referer": "https://www.wildberries.ru/",
}
WB_TIMEOUT = 25


class WbPublicApiClient:
    """Client for WB public (non-authenticated) API endpoints."""

    def __init__(
        self,
        *,
        pacer: PolitePacer | None = None,
        prefer_curl_cffi: bool = True,
    ) -> None:
        self._pacer = pacer or PolitePacer(marketplace="wb")
        self._cffi_session: Any = None
        self._source_tier = "public_http"

        if prefer_curl_cffi and is_curl_cffi_available():
            with contextlib.suppress(Exception):
                cffi_requests = importlib.import_module("curl_cffi.requests")
                self._cffi_session = cffi_requests.Session(impersonate="chrome")
                self._source_tier = "public_curl_cffi"

        self._card_client = JsonHttpClient(
            base_url=WB_PUBLIC_BASE_URL,
            marketplace="wb_public",
            max_attempts=2,
            circuit_failure_threshold=5,
            circuit_reset_seconds=120,
        )
        self._search_client = JsonHttpClient(
            base_url=WB_SEARCH_BASE_URL,
            marketplace="wb_search",
            max_attempts=2,
            circuit_failure_threshold=5,
            circuit_reset_seconds=120,
        )

    @property
    def source_tier(self) -> str:
        return self._source_tier

    @property
    def pacer(self) -> PolitePacer:
        return self._pacer

    def close(self) -> None:
        if self._cffi_session is not None:
            with contextlib.suppress(Exception):
                self._cffi_session.close()
        self._card_client.close()
        self._search_client.close()

    def _handle_exc(self, exc: Exception) -> CompetitorFetchError:
        if isinstance(exc, CompetitorFetchError):
            self._pacer.record_error(exc)
            return exc
        if isinstance(exc, httpx.HTTPStatusError):
            err = classify_http_error(
                marketplace="wb",
                status_code=exc.response.status_code,
                body_preview=exc.response.text[:300],
            )
            self._pacer.record_error(err)
            return err
        if isinstance(exc, httpx.TimeoutException):
            return CompetitorFetchError(
                CompetitorErrorCode.TIMEOUT,
                f"WB request timed out: {exc}",
                marketplace="wb",
            )
        err = CompetitorFetchError(
            CompetitorErrorCode.TRANSPORT_DOWN,
            f"WB transport error: {exc}",
            marketplace="wb",
        )
        self._pacer.record_error(err)
        return err

    def _get_json(
        self,
        *,
        base_url: str,
        path: str,
        params: dict[str, str],
        fallback_client: JsonHttpClient,
    ) -> dict[str, Any]:
        self._pacer.before_request()
        if self._cffi_session is not None:
            url = f"{base_url}{path}"
            try:
                resp = self._cffi_session.get(
                    url,
                    params=params,
                    headers=WB_HEADERS,
                    timeout=WB_TIMEOUT,
                )
            except Exception as exc:
                raise self._handle_exc(exc) from exc
            status = int(getattr(resp, "status_code", 0) or 0)
            if status >= 400:
                err = classify_http_error(
                    marketplace="wb",
                    status_code=status,
                    body_preview=str(getattr(resp, "text", "") or "")[:300],
                )
                self._pacer.record_error(err)
                raise err
            try:
                data = resp.json()
            except Exception as exc:
                raise CompetitorFetchError(
                    CompetitorErrorCode.PARSER_DRIFT,
                    f"WB returned non-JSON payload: {exc}",
                    marketplace="wb",
                    status_code=status,
                ) from exc
            if not isinstance(data, dict):
                raise CompetitorFetchError(
                    CompetitorErrorCode.PARSER_DRIFT,
                    "WB payload is not a JSON object",
                    marketplace="wb",
                    status_code=status,
                )
            return data

        try:
            result = fallback_client.get(
                path,
                headers={
                    **WB_HEADERS,
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                },
                params=params,
            )
        except Exception as exc:
            raise self._handle_exc(exc) from exc
        if not isinstance(result, dict):
            raise CompetitorFetchError(
                CompetitorErrorCode.PARSER_DRIFT,
                "WB payload is not a JSON object",
                marketplace="wb",
            )
        return result

    def product_cards(self, nm_ids: list[int]) -> list[dict[str, Any]]:
        """Fetch product card details for up to 100 nm_ids at a time."""
        if not nm_ids:
            return []

        products: list[dict[str, Any]] = []
        for offset in range(0, len(nm_ids), WB_CARD_BATCH_SIZE):
            batch = nm_ids[offset : offset + WB_CARD_BATCH_SIZE]
            ids_param = ";".join(str(i) for i in batch)
            params = {
                "appType": "1",
                "curr": "rub",
                "dest": WB_DEST,
                "locale": WB_LOCALE,
                "spp": "30",
                "nm": ids_param,
            }
            result = self._get_json(
                base_url=WB_PUBLIC_BASE_URL,
                path=WB_CARD_DETAIL_PATH,
                params=params,
                fallback_client=self._card_client,
            )
            batch_products = result.get("products") or result.get("data", {}).get("products", [])
            if isinstance(batch_products, list):
                products.extend(batch_products)
        return products

    def search(self, query: str, max_pages: int = WB_SEARCH_MAX_PAGES) -> list[dict[str, Any]]:
        """Search WB catalog and return raw product results from all pages."""
        if not query:
            return []

        results: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            params = {
                "ab_testing": "false",
                "appType": "1",
                "curr": "rub",
                "dest": WB_DEST,
                "lang": WB_LOCALE,
                "page": str(page),
                "query": query,
                "resultset": "catalog",
                "spp": "30",
            }
            data = self._get_json(
                base_url=WB_SEARCH_BASE_URL,
                path=WB_SEARCH_PATH,
                params=params,
                fallback_client=self._search_client,
            )
            products = data.get("products") or data.get("data", {}).get("products", [])
            if not isinstance(products, list) or not products:
                break
            results.extend(products)
        return results
