#!/usr/bin/env python3
"""Validate infrastructure and smoke-check configured marketplace credentials."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.env_validation import (  # noqa: E402
    collect_bootstrap_issues,
    collect_marketplace_issues,
    configured_credential,
    parse_ym_campaign_ids,
)
from common.file_secrets import load_file_secrets  # noqa: E402


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    warning: bool = False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate runtime env and smoke-check marketplace APIs"
    )
    parser.add_argument(
        "--skip-api",
        action="store_true",
        help="validate only env values, skip outbound API smoke checks",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=12.0,
        help="HTTP timeout for smoke checks",
    )
    parser.add_argument(
        "--allow-placeholder",
        action="store_true",
        help="do not fail on placeholder env values (useful for local dry-runs)",
    )
    return parser.parse_args()


def _request_json(
    method: str,
    url: str,
    *,
    timeout_seconds: float,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    if url.startswith(("https://api-seller.ozon.ru/", "https://api-performance.ozon.ru/")):
        from urllib.parse import urlsplit

        from collectors.common.http_client import JsonHttpClient
        from common.ozon_transport import route

        parts = urlsplit(url)
        api = "ozon" if parts.hostname == "api-seller.ozon.ru" else "ozon_performance"
        with JsonHttpClient(
            "https://" + parts.netloc, timeout_seconds=timeout_seconds, marketplace=api
        ) as client:
            response = route(client, method, parts.path, headers, params, json_body)
            if response is not NotImplemented:
                return 200, response
    query = urlencode(params or {})
    target_url = f"{url}?{query}" if query else url
    body_bytes = None
    req_headers = dict(headers or {})
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(json_body, ensure_ascii=True).encode("utf-8")

    req = Request(target_url, data=body_bytes, headers=req_headers, method=method.upper())
    with urlopen(req, timeout=timeout_seconds) as response:
        status = int(response.status)
        payload = response.read().decode("utf-8", errors="replace")
        if not payload:
            return status, None
        try:
            return status, json.loads(payload)
        except json.JSONDecodeError:
            return status, payload


def _as_error_detail(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, URLError):
        return "network_error"
    return type(exc).__name__


def _validate_env() -> list[str]:
    return collect_bootstrap_issues(os.environ)


def _check_wb_token_ttl() -> CheckResult:
    created_raw = os.getenv("WB_TOKEN_CREATED_AT", "").strip()
    if not created_raw:
        return CheckResult(
            "wb_token_ttl",
            True,
            "WB_TOKEN_CREATED_AT not set; ttl reminder disabled",
            warning=True,
        )

    normalized = created_raw.replace("Z", "+00:00")
    try:
        created_at = datetime.fromisoformat(normalized)
    except ValueError:
        return CheckResult(
            "wb_token_ttl",
            False,
            f"invalid WB_TOKEN_CREATED_AT format: {created_raw}",
        )

    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    else:
        created_at = created_at.astimezone(UTC)

    expires_at = created_at + timedelta(days=180)
    days_left = (expires_at - datetime.now(UTC)).days

    if days_left < 0:
        return CheckResult(
            "wb_token_ttl",
            False,
            f"expired {abs(days_left)}d ago ({expires_at.date().isoformat()})",
        )
    if days_left <= 14:
        return CheckResult(
            "wb_token_ttl",
            True,
            f"expires in {days_left}d ({expires_at.date().isoformat()})",
            warning=True,
        )
    return CheckResult(
        "wb_token_ttl",
        True,
        f"days_left={days_left} (expires {expires_at.date().isoformat()})",
    )


def _check_wb_statistics(timeout_seconds: float) -> CheckResult:
    token = configured_credential(os.getenv("WB_TOKEN_STATISTICS"))
    dt = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        status, payload = _request_json(
            "GET",
            "https://statistics-api.wildberries.ru/api/v1/supplier/sales",
            timeout_seconds=timeout_seconds,
            headers={"Authorization": token},
            params={"dateFrom": dt},
        )
        rows = len(payload) if isinstance(payload, list) else 0
        return CheckResult("wb_statistics", True, f"status={status}, rows={rows}")
    except Exception as exc:
        return CheckResult("wb_statistics", False, _as_error_detail(exc))


def _check_wb_analytics(timeout_seconds: float) -> CheckResult:
    token = configured_credential(os.getenv("WB_TOKEN_ANALYTICS"))
    today = datetime.now(UTC).date().strftime("%Y-%m-%d")
    body = {"selectedPeriod": {"start": today, "end": today}, "limit": 1, "offset": 0}
    try:
        status, _ = _request_json(
            "POST",
            "https://seller-analytics-api.wildberries.ru/api/analytics/v3/sales-funnel/products",
            timeout_seconds=timeout_seconds,
            headers={"Authorization": token},
            json_body=body,
        )
        return CheckResult("wb_analytics", True, f"status={status}")
    except Exception as exc:
        return CheckResult("wb_analytics", False, _as_error_detail(exc))


def _check_ozon_seller(timeout_seconds: float) -> CheckResult:
    client_id = configured_credential(os.getenv("OZON_CLIENT_ID"))
    api_key = configured_credential(os.getenv("OZON_API_KEY"))
    now = datetime.now(UTC)
    since = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"filter": {"since": since, "to": to}, "limit": 1, "sort_dir": "ASC"}
    try:
        status, _ = _request_json(
            "POST",
            "https://api-seller.ozon.ru/v4/posting/fbs/list",
            timeout_seconds=timeout_seconds,
            headers={"Client-Id": client_id, "Api-Key": api_key},
            json_body=body,
        )
        return CheckResult("ozon_seller", True, f"status={status}")
    except Exception as exc:
        return CheckResult("ozon_seller", False, _as_error_detail(exc))


def _check_ozon_finance(timeout_seconds: float) -> CheckResult:
    client_id = configured_credential(os.getenv("OZON_CLIENT_ID"))
    api_key = configured_credential(os.getenv("OZON_API_KEY"))
    day = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        status, _ = _request_json(
            "POST",
            "https://api-seller.ozon.ru/v1/finance/accrual/by-day",
            timeout_seconds=timeout_seconds,
            headers={"Client-Id": client_id, "Api-Key": api_key},
            json_body={"date": day, "last_id": ""},
        )
        return CheckResult("ozon_finance", True, f"status={status}")
    except Exception as exc:
        return CheckResult("ozon_finance", False, _as_error_detail(exc), warning=True)


def _check_ozon_perf(timeout_seconds: float) -> CheckResult:
    client_id = configured_credential(os.getenv("OZON_PERF_CLIENT_ID"))
    client_secret = configured_credential(os.getenv("OZON_PERF_CLIENT_SECRET"))
    if not client_id.strip() or not client_secret.strip():
        return CheckResult("ozon_perf", True, "not configured; skipped", warning=True)

    try:
        status, _ = _request_json(
            "POST",
            "https://api-performance.ozon.ru/api/client/token",
            timeout_seconds=timeout_seconds,
            headers={"Accept": "application/json"},
            json_body={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "client_credentials",
            },
        )
        return CheckResult("ozon_perf", True, f"token status={status}")
    except Exception as exc:
        return CheckResult("ozon_perf", False, _as_error_detail(exc), warning=True)


def _check_yandex_market(timeout_seconds: float) -> CheckResult:
    api_key = configured_credential(os.getenv("YM_API_KEY"))
    business_id = configured_credential(os.getenv("YM_BUSINESS_ID"))
    raw_cids = configured_credential(os.getenv("YM_CAMPAIGN_ID")) or configured_credential(
        os.getenv("YM_CAMPAIGN_IDS")
    )
    if not api_key and not business_id:
        return CheckResult("yandex_market", True, "not configured; skipped", warning=True)
    if not api_key or not business_id:
        return CheckResult(
            "yandex_market", False, "YM_API_KEY and YM_BUSINESS_ID must be configured together"
        )
    try:
        cids = parse_ym_campaign_ids(raw_cids)
    except ValueError as exc:
        return CheckResult("yandex_market", False, str(exc))
    if not cids:
        return CheckResult("yandex_market", False, "YM_CAMPAIGN_ID is required")
    try:
        status, _ = _request_json(
            "POST",
            f"https://api.partner.market.yandex.ru/v2/businesses/{business_id}/offer-mappings",
            timeout_seconds=timeout_seconds,
            headers={"Api-Key": api_key},
            json_body={"offerIds": [], "limit": 1},
        )
        found_models: dict[str, str] = {}
        saw_campaigns_list = False
        page = 1
        while True:
            _, camp_payload = _request_json(
                "GET",
                "https://api.partner.market.yandex.ru/v2/campaigns",
                timeout_seconds=timeout_seconds,
                headers={"Api-Key": api_key},
                params={"page": page, "pageSize": 50},
            )
            if isinstance(camp_payload, dict) and "campaigns" in camp_payload:
                saw_campaigns_list = True
            campaigns = (
                camp_payload.get("campaigns") if isinstance(camp_payload, dict) else None
            ) or []
            for camp in campaigns:
                if not isinstance(camp, dict):
                    continue
                biz = camp.get("business")
                if (
                    isinstance(biz, dict)
                    and biz.get("id") is not None
                    and str(biz.get("id")) != business_id
                ):
                    continue
                cid = str(camp.get("id") or "").strip()
                if cid:
                    found_models[cid] = str(camp.get("placementType") or "UNKNOWN")
            pager = camp_payload.get("pager") if isinstance(camp_payload, dict) else None
            pages_count = int(pager.get("pagesCount") or 1) if isinstance(pager, dict) else 1
            if page >= pages_count or not campaigns:
                break
            page += 1

        if not saw_campaigns_list:
            return CheckResult("yandex_market", True, f"status={status}")
        missing = [cid for cid in cids if cid not in found_models]
        if missing:
            return CheckResult(
                "yandex_market",
                False,
                f"campaigns not found in business {business_id}: {', '.join(missing)}",
            )
        summary = ", ".join(f"{cid}:{found_models[cid]}" for cid in cids)
        return CheckResult("yandex_market", True, f"status={status} ({summary})")
    except Exception as exc:
        return CheckResult("yandex_market", False, _as_error_detail(exc))


def main() -> int:
    args = parse_args()
    load_file_secrets()

    issues = _validate_env()
    if issues and not args.allow_placeholder:
        print("Missing or unsafe configuration:")
        for issue in issues:
            print(f"- {issue}")
        return 1
    if issues and args.allow_placeholder:
        print("Environment placeholders are allowed for this run:")
        for issue in issues:
            print(f"- {issue}")

    print("Environment values look configured.")
    if args.skip_api:
        print("Skipping API smoke checks (--skip-api).")
        return 0

    def configured(*keys: str) -> bool:
        return all(configured_credential(os.getenv(key)) for key in keys)

    marketplace_issues = collect_marketplace_issues(os.environ)
    for issue in marketplace_issues:
        print(f"[FAIL] {issue}")

    results: list[CheckResult] = []
    if configured("WB_TOKEN_STATISTICS"):
        results.append(_check_wb_statistics(args.timeout_seconds))
    if configured("WB_TOKEN_ANALYTICS"):
        results.append(_check_wb_analytics(args.timeout_seconds))
    if any(configured(key) for key in ("WB_TOKEN_STATISTICS", "WB_TOKEN_ANALYTICS")):
        results.append(_check_wb_token_ttl())
    if configured("OZON_CLIENT_ID", "OZON_API_KEY"):
        results.extend(
            [
                _check_ozon_seller(args.timeout_seconds),
                _check_ozon_finance(args.timeout_seconds),
            ]
        )
    if configured("OZON_PERF_CLIENT_ID", "OZON_PERF_CLIENT_SECRET"):
        results.append(_check_ozon_perf(args.timeout_seconds))
    if configured("YM_API_KEY", "YM_BUSINESS_ID") and (
        configured("YM_CAMPAIGN_ID") or configured("YM_CAMPAIGN_IDS")
    ):
        results.append(_check_yandex_market(args.timeout_seconds))
    if not results and not marketplace_issues:
        print("No supported marketplace API smoke checks configured; skipped.")

    failed_hard = bool(marketplace_issues)
    for result in results:
        if result.ok and result.warning:
            print(f"[WARN] {result.name}: {result.detail}")
            continue
        if result.ok:
            print(f"[OK] {result.name}: {result.detail}")
            continue
        level = "WARN" if result.warning else "FAIL"
        print(f"[{level}] {result.name}: {result.detail}")
        if not result.warning:
            failed_hard = True

    return 1 if failed_hard else 0


if __name__ == "__main__":
    raise SystemExit(main())
