#!/usr/bin/env python3
"""Trigger backfill through admin API."""

from __future__ import annotations

import argparse
import os

import httpx

ALLOWED_BACKFILLS: dict[tuple[str, str], int] = {
    ("wb", "sales"): 90,
    ("wb", "orders"): 90,
    ("wb", "funnel"): 364,
    ("wb", "ads"): 365,
    ("ozon", "postings"): 730,
    ("ozon", "finance"): 730,
    ("ozon", "balance"): 730,
    ("ozon", "ads"): 365,
    ("wb", "finance"): 730,
    ("ym", "orders"): 365,
    ("ym", "sales"): 365,
    ("ym", "funnel"): 365,
    ("ym", "finance"): 730,
    ("ym", "ads"): 730,
    ("marts", "build"): 730,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Trigger backfill job via backend admin API")
    default_backend_port = os.getenv("BACKEND_HOST_PORT", "18080")
    parser.add_argument(
        "--base-url",
        default=os.getenv("ADMIN_BASE_URL", f"http://localhost:{default_backend_port}"),
    )
    parser.add_argument("--api-key", default=os.getenv("ADMIN_API_KEY", ""))
    parser.add_argument("--marketplace", required=True, choices=["wb", "ozon", "ym", "marts"])
    parser.add_argument(
        "--dataset",
        required=True,
        choices=["sales", "orders", "funnel", "postings", "finance", "balance", "ads", "build"],
    )
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--account-id", default=None, help="Optional marketplace account_id")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.api_key:
        raise SystemExit("ADMIN_API_KEY is required")
    max_days = ALLOWED_BACKFILLS.get((args.marketplace, args.dataset))
    if max_days is None:
        raise SystemExit(f"unsupported backfill target: {args.marketplace}:{args.dataset}")
    if args.days < 1 or args.days > max_days:
        raise SystemExit(
            f"--days must be between 1 and {max_days} for {args.marketplace}:{args.dataset}"
        )

    url = f"{args.base_url.rstrip('/')}/api/v1/admin/backfill"
    payload: dict[str, object] = {
        "marketplace": args.marketplace,
        "dataset": args.dataset,
        "days": args.days,
    }
    if args.account_id:
        payload["account_id"] = args.account_id

    with httpx.Client(timeout=30.0) as client:
        response = client.post(url, json=payload, headers={"X-API-Key": args.api_key})
        response.raise_for_status()
        print(response.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
