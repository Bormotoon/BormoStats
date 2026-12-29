"""Ozon Performance API write client for ad bids, budgets, campaign status and stop words."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import httpx

from collectors.common.http_client import JsonHttpClient
from collectors.ozon import endpoints

if TYPE_CHECKING:
    from collectors.marketplace_actions import ActionResult

MICRO_RUB_FACTOR = 1_000_000
_BODY_LIMIT = 2000
_SUPPORTED_BID_MODES = frozenset({"cpc", "cpm"})
_SUPPORTED_STOP_WORD_OBJECT_TYPES = frozenset({"SEARCH_PROMO", "SEARCH"})
_UNSUPPORTED_HTTP_STATUSES = frozenset({400, 404, 405, 422, 501})


def rub_to_micro_rub(rub: float) -> int:
    """Convert RUB to Ozon Performance micro-RUB (1 RUB = 1_000_000 micro-RUB)."""
    value = float(rub)
    if not math.isfinite(value):
        raise ValueError("RUB amount must be finite")
    return round(value * MICRO_RUB_FACTOR)


def micro_rub_to_rub(micro_rub: int | float) -> float:
    """Convert Ozon Performance micro-RUB to RUB."""
    value = float(micro_rub)
    if not math.isfinite(value):
        raise ValueError("micro-RUB amount must be finite")
    return value / MICRO_RUB_FACTOR


class OzonAdsActionsClient:
    """Write client for ``api-performance.ozon.ru`` using OAuth ``client_credentials``."""

    _TOKEN_EXPIRY_SKEW_SECONDS = 60

    def __init__(self, client_id: str = "", client_secret: str = "") -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = JsonHttpClient(endpoints.PERFORMANCE_BASE_URL, marketplace="ozon_performance")
        self._http.quota_owner = client_id
        self._token = ""
        self._token_expires_at = 0.0

    def __enter__(self) -> OzonAdsActionsClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()

    def close(self) -> None:
        self._http.close()

    @property
    def configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def _access_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires_at:
            return self._token
        payload = self._http.post(
            endpoints.PERFORMANCE_TOKEN_PATH,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "client_credentials",
            },
        )
        token = str(payload.get("access_token") or "") if isinstance(payload, dict) else ""
        if not token:
            raise RuntimeError("ozon performance token response has no access_token")
        try:
            expires_in = float(payload.get("expires_in") or 0)
        except TypeError, ValueError:
            expires_in = 0.0
        self._token = token
        self._token_expires_at = time.monotonic() + max(
            0.0, expires_in - self._TOKEN_EXPIRY_SKEW_SECONDS
        )
        return token

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | list[Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        upper = method.upper()
        for attempt in range(2):
            headers = {
                "Authorization": f"Bearer {self._access_token()}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            try:
                if upper == "POST":
                    return self._http.post(path, headers=headers, params=params, json=json_body)
                if upper == "PUT":
                    return self._http.put(path, headers=headers, json=json_body)
                if upper == "PATCH":
                    return self._http.patch(path, headers=headers, json=json_body)
                if upper == "GET":
                    return self._http.get(path, headers=headers, params=params)
                raise ValueError(f"Unsupported HTTP method: {method}")
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 401 and attempt == 0:
                    self._token = ""
                    self._token_expires_at = 0.0
                    continue
                raise
        return None

    @staticmethod
    def _result_cls() -> type[ActionResult]:
        from collectors.marketplace_actions import ActionResult

        return ActionResult

    def _wrap_payload(self, payload: Any) -> ActionResult:
        action_result = self._result_cls()
        if isinstance(payload, dict) and (payload.get("error") or payload.get("errors")):
            return action_result(
                ok=False,
                status_code=200,
                body=json.dumps(payload, ensure_ascii=False)[:_BODY_LIMIT],
            )
        return action_result.success(payload)

    def set_product_bids(
        self,
        campaign_id: str | int,
        bids: Sequence[dict[str, Any] | tuple[str | int, float]],
        *,
        bid_mode: str = "",
    ) -> ActionResult:
        """Set SKU bids (RUB -> micro-RUB on wire) for ``cpc`` or ``cpm`` campaigns."""
        action_result = self._result_cls()
        if not self.configured:
            return action_result.failure(
                RuntimeError("OZON_PERF_CLIENT_ID and OZON_PERF_CLIENT_SECRET are required")
            )
        cid = str(campaign_id).strip()
        if not cid:
            return action_result.failure(ValueError("campaign_id is required"))
        if not bids:
            return action_result.failure(ValueError("bids must not be empty"))

        wire_bids: list[dict[str, Any]] = []
        default_mode = str(bid_mode or "").strip().lower()
        for item in bids:
            if isinstance(item, dict):
                sku = str(item.get("sku") or item.get("product_id") or item.get("id") or "").strip()
                raw_bid = item.get("bid") if item.get("bid") is not None else item.get("bid_rub")
                item_mode = str(item.get("bid_mode") or default_mode).strip().lower()
            elif isinstance(item, tuple | list) and len(item) >= 2:
                sku = str(item[0]).strip()
                raw_bid = item[1]
                item_mode = default_mode
            else:
                return action_result.failure(ValueError("invalid bid item"))

            if item_mode and item_mode not in _SUPPORTED_BID_MODES:
                return action_result(
                    ok=False,
                    status_code=400,
                    body=f"unsupported: bid_mode={item_mode}",
                )
            if not sku or raw_bid is None:
                return action_result.failure(ValueError("sku and bid are required"))
            try:
                bid_rub = float(raw_bid)
            except (TypeError, ValueError) as exc:
                return action_result.failure(exc)
            if not math.isfinite(bid_rub) or bid_rub <= 0:
                return action_result.failure(ValueError("bid must be positive"))
            wire_bids.append({"sku": sku, "bid": rub_to_micro_rub(bid_rub)})

        path = endpoints.PERFORMANCE_CAMPAIGN_PRODUCTS_PATH.format(campaign_id=cid)
        try:
            payload = self._request("PUT", path, json_body={"bids": wire_bids})
        except Exception as exc:
            return action_result.failure(exc)
        return self._wrap_payload(payload)

    def set_daily_budget(self, campaign_id: str | int, daily_budget_rub: float) -> ActionResult:
        """Set campaign daily budget in RUB (converted to micro-RUB on wire)."""
        action_result = self._result_cls()
        if not self.configured:
            return action_result.failure(
                RuntimeError("OZON_PERF_CLIENT_ID and OZON_PERF_CLIENT_SECRET are required")
            )
        cid = str(campaign_id).strip()
        if not cid:
            return action_result.failure(ValueError("campaign_id is required"))
        try:
            budget = float(daily_budget_rub)
        except (TypeError, ValueError) as exc:
            return action_result.failure(exc)
        if not math.isfinite(budget) or budget <= 0:
            return action_result.failure(ValueError("daily_budget_rub must be positive"))

        path = endpoints.PERFORMANCE_CAMPAIGN_DETAIL_PATH.format(campaign_id=cid)
        try:
            payload = self._request(
                "PATCH",
                path,
                json_body={"dailyBudget": rub_to_micro_rub(budget)},
            )
        except Exception as exc:
            return action_result.failure(exc)
        return self._wrap_payload(payload)

    def activate_campaign(self, campaign_id: str | int) -> ActionResult:
        """Activate (start) an Ozon Performance campaign."""
        action_result = self._result_cls()
        if not self.configured:
            return action_result.failure(
                RuntimeError("OZON_PERF_CLIENT_ID and OZON_PERF_CLIENT_SECRET are required")
            )
        cid = str(campaign_id).strip()
        if not cid:
            return action_result.failure(ValueError("campaign_id is required"))
        path = endpoints.PERFORMANCE_CAMPAIGN_ACTIVATE_PATH.format(campaign_id=cid)
        try:
            payload = self._request("POST", path, json_body={})
        except Exception as exc:
            return action_result.failure(exc)
        return self._wrap_payload(payload)

    def deactivate_campaign(self, campaign_id: str | int) -> ActionResult:
        """Deactivate (pause) an Ozon Performance campaign."""
        action_result = self._result_cls()
        if not self.configured:
            return action_result.failure(
                RuntimeError("OZON_PERF_CLIENT_ID and OZON_PERF_CLIENT_SECRET are required")
            )
        cid = str(campaign_id).strip()
        if not cid:
            return action_result.failure(ValueError("campaign_id is required"))
        path = endpoints.PERFORMANCE_CAMPAIGN_DEACTIVATE_PATH.format(campaign_id=cid)
        try:
            payload = self._request("POST", path, json_body={})
        except Exception as exc:
            return action_result.failure(exc)
        return self._wrap_payload(payload)

    def set_search_stop_words(
        self,
        campaign_id: str | int,
        sku: str | int,
        stop_words: Sequence[str],
        *,
        adv_object_type: str = "",
    ) -> ActionResult:
        """Set search stop words when supported by campaign type, else explicit ``unsupported``."""
        action_result = self._result_cls()
        if not self.configured:
            return action_result.failure(
                RuntimeError("OZON_PERF_CLIENT_ID and OZON_PERF_CLIENT_SECRET are required")
            )
        cid = str(campaign_id).strip()
        sku_str = str(sku).strip()
        if not cid or not sku_str:
            return action_result.failure(ValueError("campaign_id and sku are required"))

        normalized_type = adv_object_type.strip().upper()
        if normalized_type and normalized_type not in _SUPPORTED_STOP_WORD_OBJECT_TYPES:
            return action_result(
                ok=False,
                status_code=400,
                body=f"unsupported: search stop words not supported for {adv_object_type}",
            )

        cleaned_words = list(
            dict.fromkeys(str(word).strip() for word in stop_words if str(word).strip())
        )
        path = endpoints.PERFORMANCE_CAMPAIGN_SEARCH_STOP_WORDS_PATH.format(campaign_id=cid)
        try:
            payload = self._request(
                "POST",
                path,
                json_body={"sku": sku_str, "stopWords": cleaned_words},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in _UNSUPPORTED_HTTP_STATUSES:
                return action_result(
                    ok=False,
                    status_code=400,
                    body=(
                        f"unsupported: {exc.response.status_code} {exc.response.text[:300]}"
                    ).strip(),
                )
            return action_result.failure(exc)
        except Exception as exc:
            return action_result.failure(exc)

        if isinstance(payload, dict) and (payload.get("error") or payload.get("errors")):
            return action_result(
                ok=False,
                status_code=400,
                body=f"unsupported: {json.dumps(payload, ensure_ascii=False)[:300]}",
            )
        return action_result.success(payload)
