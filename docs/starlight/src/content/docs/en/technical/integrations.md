---
title: Integrations Reference
description: Requests and responses for CSV exports, stock updates, BormoStats webhook subscriptions, and BormoBridge.
---

Examples use `BORMO_URL`, `BORMO_CA`, and `BORMO_API_KEY` from the [HTTP API](../api/#list-accounts) section. All identifiers, keys, and receiver URLs below are fictional. Substitute values from your test environment when calling your own instance. If your certificate is already trusted, omit `--cacert`.

## Background CSV Exports

`POST /api/v1/exports` returns `202 Accepted` with a job ID. The example exports one week of Ozon sales from the `default` account.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '{
    "dataset": "sales_daily",
    "marketplace": "ozon",
    "account_id": "default",
    "date_from": "2026-12-01",
    "date_to": "2026-12-07"
  }' \
  "$BORMO_URL/api/v1/exports"
```

```json
{
  "export_id": "949c9b12-dd21-41a3-adec-299258da02db",
  "organization_id": "demo",
  "requested_by": "demo-user",
  "dataset": "sales_daily",
  "status": "queued",
  "row_count": 0,
  "error": "",
  "created_at": "2026-12-08T10:00:00Z",
  "updated_at": "2026-12-08T10:00:00Z"
}
```

Save the returned `export_id`. Poll the status and download the file using an API key from the same organization.

```bash
EXPORT_ID='949c9b12-dd21-41a3-adec-299258da02db'

curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/exports/$EXPORT_ID"
```

| Status | Client action |
| --- | --- |
| `queued`, `running` | Wait and poll the status again after a few seconds |
| `done` | Download the CSV. `row_count` reports the number of data rows excluding the header |
| `failed` | Inspect `error` and worker logs. Create a new export job after resolving the issue |

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --output sales-ozon.csv \
  "$BORMO_URL/api/v1/exports/$EXPORT_ID/download"
```

Downloading before completion returns `409`. The same status code is returned when `status` is `done` if the file has already been purged. A scheduled worker cleans up export files older than 7 days. CSV files are encoded in UTF-8 with BOM so Excel opens them cleanly. A single export is capped at 1,000,000 rows; if your export hits the cap, split the request into smaller date ranges.

BormoStats adds an apostrophe to text that starts like a spreadsheet formula. For example, the SKU `+SKU` appears in the CSV as `'+SKU`, while the amount `-12.50` stays unchanged. If you parse the file in code, the apostrophe is part of the field value.

Date filters are supported for `sales_daily`, `sales_monthly`, `finance_daily`, `funnel_daily`, and `ads_daily`, with a maximum range of 366 days. `stocks_current` exports the latest snapshot and includes inventory cost for `manager` roles and above. `kpis` exports summary KPIs. See the full list in the [export registry](https://github.com/Bormotoon/BormoStats/blob/main/common/exports.py).

## Updating Stock Levels

`POST /api/v1/integrations/stock/update` pushes **new absolute stock quantities** via the marketplace API. This is a write operation—test with a sandbox account and SKU first. `MARKETPLACE_ACTIONS_ENABLED` must be enabled on the server, and the caller must hold the `execute:marketplace` permission. Pricing rule simulation mode does not apply to this endpoint.

Always specify `marketplace` in the query string. The target account is resolved from the saved connection for that marketplace in the caller's organization. If you omit `marketplace`, the server applies the same payload across all three marketplaces. `stock` must be an integer from 0 to 1,000,000, and a single request accepts up to 1,000 items.

| Marketplace | `sku` value | `warehouse_id` value |
| --- | --- | --- |
| Wildberries | Numeric size `chrtId`, passed as a string | Warehouse ID. Required on every row |
| Ozon | Seller SKU `offer_id` | Warehouse ID. Rows missing it are rejected |
| Yandex Market, `grouped` | Store SKU `offerId` | Omitted. Stock is pushed at the store level |
| Yandex Market, `partner` | Store SKU `offerId` | Partner warehouse ID from this account's stock snapshot |

Query the Yandex Market stock mode and identifiers before writing:

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/integrations/stock/config"
```

```json
{"ym_stock_mode":"grouped","ym_campaign_id":"200001","ym_account_id":"200001"}
```

Example: setting stock to 12 units on one Ozon warehouse:

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '[{"sku":"UD-MUG-350","stock":12,"warehouse_id":123456}]' \
  "$BORMO_URL/api/v1/integrations/stock/update?marketplace=ozon"
```

```json
[{"marketplace":"ozon","success":true,"errors":[]}]
```

Even on `200 OK`, always inspect `success` and `errors` for each marketplace. In this `POST /api/v1/integrations/stock/update?marketplace=wb` request, omitting `warehouse_id` on the second item produces a partial failure:

```json
[
  {"sku":"88800001","stock":12,"warehouse_id":123456},
  {"sku":"88800002","stock":7}
]
```

Even if the marketplace accepts the first item, the response still reports the error for the second:

```json
[
  {
    "marketplace": "wb",
    "success": false,
    "errors": ["88800002: warehouse_id is required for WB"]
  }
]
```

Errors are grouped per marketplace rather than confirmed row by row. On a partial result, verify current stock levels in the marketplace seller portal first and retry only the items that need correction. If you receive `409`, verify that marketplace writes are enabled on the server.

## Webhook Subscriptions

Webhooks deliver events from the `webhooks` queue to an HTTPS endpoint. The example subscribes to `export.completed` and `stock.update.completed`. Creating a subscription requires the `admin` role or higher, and the worker must have network access to the target URL.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '{
    "name": "Проверка интеграции",
    "endpoint_url": "https://receiver.example.com/bormostats/events",
    "events": ["export.completed", "stock.update.completed"]
  }' \
  "$BORMO_URL/api/v1/integrations/subscriptions"
```

Example `201 Created` response:

```json
{
  "subscription_id": "f414a736-2a0a-4366-8ca6-11f18ec648d3",
  "organization_id": "demo",
  "name": "Проверка интеграции",
  "endpoint_url": "https://receiver.example.com/bormostats/events",
  "events": ["export.completed", "stock.update.completed"],
  "is_active": true,
  "has_secret": true,
  "created_at": "2026-12-01T09:55:00Z",
  "updated_at": "2026-12-01T09:55:00Z",
  "secret": "demo-signing-key"
}
```

Store the actual `secret` in your receiver's secrets manager; it is not returned again on subsequent read requests. To send a test event, substitute the returned `subscription_id`:

```bash
SUBSCRIPTION_ID='f414a736-2a0a-4366-8ca6-11f18ec648d3'

curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --request POST \
  "$BORMO_URL/api/v1/integrations/subscriptions/$SUBSCRIPTION_ID/test"
```

A `202 Accepted` response such as `{"event_id":"ad4b01e4-dbbd-4748-ad11-74afe37e39a0","queued":true}` confirms that `webhook.test` has been queued. Check delivery status via `GET /api/v1/integrations/logs` using `event_id`.

### Example Delivery from BormoStats

Below is a signed notification for a completed export. The signature is computed with the demo key `demo-signing-key` over the exact bytes of the single-line JSON body (without a trailing newline).

```http
POST /bormostats/events HTTP/1.1
Host: receiver.example.com
Content-Type: application/json
X-BormoStats-Event: export.completed
X-BormoStats-Event-Id: 31d866dd-4b54-4644-adc2-60fded4c291e
Idempotency-Key: 31d866dd-4b54-4644-adc2-60fded4c291e
X-BormoStats-Timestamp: 1796724000
X-BormoStats-Signature: v1=3605cc01b7e9554cd268b02d7df8286f55d8920dda41a405964e4013a7bb6571

{"id":"31d866dd-4b54-4644-adc2-60fded4c291e","type":"export.completed","organization_id":"demo","created_at":"2026-12-08T10:00:00+00:00","data":{"export_id":"949c9b12-dd21-41a3-adec-299258da02db","dataset":"sales_daily","rows":2}}
```

1. Read the raw request body bytes before parsing JSON. Verify that `X-BormoStats-Timestamp` is within 300 seconds of the current server time.
2. Compute `HMAC-SHA256` over the timestamp, a literal dot (`.`), and the raw request bytes. Hex-encode the digest, prepend `v1=`, and compare against the header in constant time. The repository provides `common.webhooks.verify_signature`.
3. Parse the JSON and verify that `id` matches `X-BormoStats-Event-Id`. Persist the event in durable storage with a unique constraint per subscription. If the same ID arrives again, skip duplicate processing and return a `2xx` status.
4. Return a fast success response (for example, `204 No Content`) once stored, and run any heavy processing asynchronously.

To verify the example signature locally, pass `now=1796724000` into the verification helper. Production receivers must validate against the current server clock.

### Retries and Errors

On a network error or non-`2xx` response, the worker retries transient delivery failures using backoff intervals of 30 seconds, then 1, 2, 4, and 8 minutes. Retries preserve the original `event_id` while regenerating the timestamp and signature. After all retries are exhausted, check `dead_letter` entries in the delivery log. Endpoint blocks and secret errors also appear in the delivery log.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/integrations/logs?limit=50"
```

Compare `event_id`, `attempt`, `status`, `response_status`, and `next_retry_at`. A `delivered` status confirms the receiver returned `2xx`. If downstream processing failed after acknowledging the webhook, rely on your own logs and persisted event record.

## BormoSklad Integration (BormoBridge v1)

BormoBridge v1 connects BormoStats with the **BormoSklad** ERP/inventory system for bidirectional exchange of cost of goods sold (`COGS`), operating expenses (`OPEX`), stock levels, and realization reports, as well as FBS stock delegation and ERP draft document creation.

Routes are exposed under `/api/v1/bridge/*` (and mirrored under `/api/v1/integrations/bridge/*`).

| Route | Access | Purpose |
| --- | --- | --- |
| `GET /api/v1/bridge/discover` | `viewer` | Checks auto-linking readiness (`auto_link_ready` when `BORMOSKLAD_PEER_URL` is configured) |
| `GET /api/v1/bridge/status` | `viewer` | Returns connection status, sync options, and a summary of the last exchange |
| `POST /api/v1/bridge/pairing-code` | `admin` | Generates a one-time pairing code for 1-Click connection |
| `POST /api/v1/bridge/connect` | `admin` | Links the BormoStats organization to a BormoSklad instance |
| `PUT /api/v1/bridge/options` | `admin` | Configures sync options (COGS, OPEX, stock levels, FBS delegation) |
| `POST /api/v1/bridge/sync-now` | `manager` | Triggers an immediate synchronization with BormoSklad |
| `POST /api/v1/bridge/disconnect` | `admin` or HMAC | Breaks the link and notifies BormoSklad |
| `POST /api/v1/bridge/cogs` | `manager` (`write:catalog`) or HMAC | Receives a batch of product COGS from ERP |
| `POST /api/v1/bridge/opex` | `manager` (`write:catalog`) or HMAC | Receives a batch of operating expenses from ERP |
| `POST /api/v1/bridge/realization-push` | `manager` | Pushes realization reports to BormoSklad |
| `POST /api/v1/bridge/erp-drafts` | `manager` | Creates a draft warehouse document in BormoSklad |

Inbound requests from BormoSklad (such as `/cogs`, `/opex`, `/disconnect`) can authenticate either with a standard API key (`X-API-Key` / `Bearer`) or with the `X-BormoBridge-Timestamp` and `X-BormoBridge-Signature` headers signed using the organization's shared HMAC secret.

[HTTP API](../api/) · [Webhook contract in code](https://github.com/Bormotoon/BormoStats/blob/main/common/webhooks.py) · [BormoBridge contract in code](https://github.com/Bormotoon/BormoStats/blob/main/backend/app/api/v1/bridge.py)
