---
title: HTTP API
description: Authentication, curl examples, report parameters, pagination, and error handling.
---

The API is served over the same HTTPS origin as the web UI. Application routes use the `/api/v1` prefix. Health probes live under `/health/*`. The built-in Swagger UI is disabled. When `OPENAPI_ENABLED` is enabled, the schema is available at `GET /api/v1/openapi.json` for authenticated users. You can verify the exact contract of any endpoint in `backend/app/api/v1/` and `backend/app/models/api.py`.

## List Accounts

The examples require a personal user API key or another supported API credential. Pass the user key in the `X-API-Key` header. Start by requesting the list of accounts to discover the `marketplace` and `account_id` values available to the user.

```bash
BORMO_URL=https://localhost:18443
BORMO_CA=infra/nginx/certs/tls.crt

read -r -s -p 'BormoStats personal API key: ' BORMO_API_KEY
printf '\n'

curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/accounts"
```

Replace the host and port with your instance URL. Remove `--cacert` if your certificate is trusted by the system store. Run `unset BORMO_API_KEY` when finished. For service clients, store the key in a secrets manager.

## Fetch Weekly Sales

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --get "$BORMO_URL/api/v1/sales/daily" \
  --data-urlencode 'marketplace=ozon' \
  --data-urlencode 'date_from=2026-12-01' \
  --data-urlencode 'date_to=2026-12-07' \
  --data-urlencode 'limit=100'
```

Pass `account_id` to narrow the report to a single account. Example response showing the structure of an empty page:

```json
{
  "from": "2026-12-01",
  "to": "2026-12-07",
  "items": [],
  "pagination": {
    "limit": 100,
    "offset": 0,
    "returned": 0,
    "next_offset": null,
    "has_more": false
  }
}
```

When `has_more` is `true`, pass `next_offset` as `offset` in the next request while keeping all other filters unchanged. Stop when `next_offset` becomes `null`. Shared pagination parameters cap `limit=2000` and `offset=50000`. For larger extracts, split the date range into smaller windows or use [background exports](#background-exports). Common date filters limit the span between start and end dates to 730 days. Individual endpoints may enforce additional parameters and limits.

## Report Endpoints

| Method and path | What the client receives |
| --- | --- |
| `GET /api/v1/accounts` | Accounts belonging to the current organization |
| `GET /api/v1/sales/daily`, `GET /api/v1/sales/monthly` | Daily or monthly sales with pagination |
| `GET /api/v1/stocks/current` | Stock levels as of `as_of`. Cost and inventory valuation depend on the user's role |
| `GET /api/v1/finance/daily`, `GET /api/v1/finance/balance` | Daily financial movements and account balances |
| `GET /api/v1/economics`, `GET /api/v1/pnl/daily` | Unit economics and daily P&L report. Requires `manager` role or higher |
| `GET /api/v1/freshness` | Mart freshness and account watermarks. Collector failures are grouped over 24 hours without raw error text |
| `GET /api/v1/sync/status?marketplace=ozon` | Dataset statuses for a marketplace |
| `GET /api/v1/admin/task-runs`, `GET /api/v1/admin/watermarks` | Operational diagnostics for the platform operator |

On each request, BormoStats resolves the organization from the caller's credentials. The `account_id` filter narrows an already authorized set of accounts. A platform operator can select a target organization via `X-Organization-Id` on routes that support that header.

## Background Exports

`POST /api/v1/exports` creates an export job. Wait for status `done` and download the CSV by job ID. See [Export requests, responses, and limits](../integrations/#background-csv-exports).

## Integrations

Integrations push stock levels to marketplaces and deliver event webhooks. Full request examples and partial-error handling rules are documented in the [Integrations Reference](../integrations/).

## Errors and Retries

| Status | Client action |
| --- | --- |
| `401` | Verify the API key and login permissions. For browser sessions, sign in again |
| `403` | Check the user role, organization membership, or administrative access restrictions |
| `409` | Re-read the current state before retrying a write, e.g., on a settings version conflict |
| `422` | Fix request parameters using `detail` and `error.details` |
| `429` | Reduce request rate. Honor `Retry-After` if returned by the server |
| `503` | Check `/health/ready` and service logs |

Record `X-Request-ID` from the response to correlate the HTTP request and any spawned tasks in logs. Clients may also send their own `X-Request-ID` header. For endpoints that create jobs, if a network error occurs, check the status of the previously submitted operation before retrying.

[Access, Roles, and Secrets](../security/) · [Monitoring and Diagnostics](../operations/)
