"""Public Ozon API client for competitor product data.

Supports optional ``curl_cffi`` TLS browser impersonation (installed only when
the user enables public competitor parsing) with automatic fallback to
``JsonHttpClient`` (httpx). Enforces polite pacing and halts immediately on
Cloudflare/403/307/429 challenges instead of spamming retries.
"""

from __future__ import annotations

import contextlib
import importlib
import time
from typing import Any

import httpx

from collectors.common.http_client import JsonHttpClient
from collectors.competitor.errors import (
    CompetitorErrorCode,
    CompetitorFetchError,
    classify_http_error,
)
from collectors.competitor.pacing import PolitePacer, is_curl_cffi_available

OZON_PUBLIC_BASE_URL = "https://www.ozon.ru"
OZON_COMPOSER_PATH = "/api/composer-api.bx/page/json/v2"
OZON_API_TIMEOUT = 30
OZON_MAX_ATTEMPTS = 2
OZON_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
    "Referer": "https://www.ozon.ru/",
    "x-o3-app-name": "dweb_client",
    "x-o3-app-version": "release_2-7-1",
    "x-o3-page-type": "detail",
}


class OzonPublicApiClient:
    """Client for Ozon public (non-authenticated) API endpoints."""

    def __init__(
        self,
        *,
        pacer: PolitePacer | None = None,
        prefer_curl_cffi: bool = True,
    ) -> None:
        self._pacer = pacer or PolitePacer(marketplace="ozon")
        self._cffi_session: Any = None
        self._http_client: JsonHttpClient | None = None
        self._source_tier = "public_http"

        if prefer_curl_cffi and is_curl_cffi_available():
            try:
                cffi_requests = importlib.import_module("curl_cffi.requests")
                self._cffi_session = cffi_requests.Session(impersonate="chrome")
                self._source_tier = "public_curl_cffi"
            except Exception:
                self._cffi_session = None

        if self._cffi_session is None:
            self._http_client = JsonHttpClient(
                base_url=OZON_PUBLIC_BASE_URL,
                marketplace="ozon_public",
                timeout_seconds=OZON_API_TIMEOUT,
                max_attempts=OZON_MAX_ATTEMPTS,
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
        if self._http_client is not None:
            self._http_client.close()

    def _get_json(self, params: dict[str, str]) -> dict[str, Any]:
        self._pacer.before_request()
        if self._cffi_session is not None:
            url = f"{OZON_PUBLIC_BASE_URL}{OZON_COMPOSER_PATH}"
            try:
                resp = self._cffi_session.get(
                    url,
                    params=params,
                    timeout=OZON_API_TIMEOUT,
                    headers=OZON_HEADERS,
                )
            except Exception as exc:
                err = CompetitorFetchError(
                    CompetitorErrorCode.TRANSPORT_DOWN,
                    f"Ozon curl_cffi transport error: {exc}",
                    marketplace="ozon",
                )
                self._pacer.record_error(err)
                raise err from exc

            status = int(getattr(resp, "status_code", 0) or 0)
            if status >= 400 or status == 307:
                body = str(getattr(resp, "text", "") or "")[:300]
                err = classify_http_error(
                    marketplace="ozon",
                    status_code=status,
                    body_preview=body,
                )
                self._pacer.record_error(err)
                raise err
            try:
                data = resp.json()
            except Exception as exc:
                raise CompetitorFetchError(
                    CompetitorErrorCode.PARSER_DRIFT,
                    f"Ozon returned non-JSON composer payload: {exc}",
                    marketplace="ozon",
                    status_code=status,
                ) from exc
            if not isinstance(data, dict):
                raise CompetitorFetchError(
                    CompetitorErrorCode.PARSER_DRIFT,
                    "Ozon composer payload is not a JSON object",
                    marketplace="ozon",
                    status_code=status,
                )
            return data

        assert self._http_client is not None
        try:
            result = self._http_client.get(
                OZON_COMPOSER_PATH,
                headers={
                    **OZON_HEADERS,
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                },
                params=params,
            )
        except httpx.HTTPStatusError as exc:
            err = classify_http_error(
                marketplace="ozon",
                status_code=exc.response.status_code,
                body_preview=exc.response.text[:300],
            )
            self._pacer.record_error(err)
            raise err from exc
        except httpx.TimeoutException as exc:
            raise CompetitorFetchError(
                CompetitorErrorCode.TIMEOUT,
                f"Ozon request timed out: {exc}",
                marketplace="ozon",
            ) from exc
        except Exception as exc:
            err = CompetitorFetchError(
                CompetitorErrorCode.TRANSPORT_DOWN,
                f"Ozon transport error: {exc}",
                marketplace="ozon",
            )
            self._pacer.record_error(err)
            raise err from exc

        if not isinstance(result, dict):
            raise CompetitorFetchError(
                CompetitorErrorCode.PARSER_DRIFT,
                "Ozon composer payload is not a JSON object",
                marketplace="ozon",
            )
        return result

    def product_card(self, product_id: int) -> dict[str, Any] | None:
        """Fetch Ozon product card details."""
        params = {"url": f"/product/{product_id}/"}
        data = self._get_json(params)
        data["_requested_product_id"] = product_id
        return data

    def fetch_cards_with_events(
        self,
        product_ids: list[int],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
        """Fetch multiple Ozon product cards with structured per-target events.

        Halts immediately on block/challenge/rate-limit to avoid spamming upstream.
        """
        results: list[dict[str, Any]] = []
        events: list[dict[str, Any]] = []
        error_counts: dict[str, int] = {}

        for pid in product_ids:
            t0 = time.monotonic()
            try:
                card = self.product_card(pid)
                latency_ms = int((time.monotonic() - t0) * 1000)
                if card is not None:
                    results.append(card)
                events.append(
                    {
                        "target_type": "product",
                        "target_id": str(pid),
                        "http_status": 200,
                        "outcome": "ok",
                        "latency_ms": latency_ms,
                        "items_extracted": 1 if card is not None else 0,
                        "message": "",
                    }
                )
            except CompetitorFetchError as err:
                latency_ms = int((time.monotonic() - t0) * 1000)
                code = err.code.value
                error_counts[code] = error_counts.get(code, 0) + 1
                events.append(
                    {
                        "target_type": "product",
                        "target_id": str(pid),
                        "http_status": err.status_code or 0,
                        "outcome": code,
                        "latency_ms": latency_ms,
                        "items_extracted": 0,
                        "message": str(err)[:300],
                    }
                )
                if err.code.should_halt_batch:
                    break

        return results, events, error_counts

    def product_cards_batch(self, product_ids: list[int]) -> list[dict[str, Any]]:
        """Fetch multiple Ozon product cards (backward-compatible wrapper)."""
        results, _, _ = self.fetch_cards_with_events(product_ids)
        return results
