---
title: Marketplace Capabilities Matrix
description: Wildberries, Ozon, and Yandex Market reports and operations, required keys, and access verification.
---

Names such as `WB_TOKEN_STATISTICS` match the parameters in the `.env` templates. On a fresh installation, the owner can fill in the corresponding fields under [Connect Marketplaces](../../connect-marketplaces/). The **Keys saved** message confirms that the application stored the settings; the marketplace validates permissions on the first report request.

## Readable Data

| Data | Wildberries | Ozon | Yandex Market |
| --- | --- | --- | --- |
| Orders and sales | `WB_TOKEN_STATISTICS`, "Statistics" category. Accurate accrual reconciliation requires the realization report | `OZON_CLIENT_ID` and `OZON_API_KEY` with access to postings and accruals. Orders come from postings, sales from accruals | `YM_API_KEY` with order read access, plus `YM_BUSINESS_ID` and `YM_CAMPAIGN_ID`. Financial adjustments arrive via a separate report |
| Finance | `WB_TOKEN_FINANCE`, "Finance" category. If left blank, falls back to the statistics token, which still needs finance method access | Seller API key pair with access to accruals, balances, and realization reports | `finance-and-accounting` access to financial reports, including `united-netting` |
| Warehouse stock | `WB_TOKEN_ANALYTICS` for stock snapshots. Updating stock requires a separate permission | Seller API key pair with stock access. Verify the warehouse and fulfillment schema when reconciling | Key with store data access for `campaignId`. Stock format depends on the store's fulfillment model |
| Funnel | `WB_TOKEN_ANALYTICS`, "Analytics" category | Funnel reports can be uploaded via the UI. Seller API posting sync loads orders, whereas the funnel uses its own source | `shows-sales` report. The key must be authorized to generate reports for the target store |
| Advertising | `WB_TOKEN_PROMOTION`, "Promotion" category | Dedicated `OZON_PERF_CLIENT_ID` and `OZON_PERF_CLIENT_SECRET` pair from the advertising account | `shows-boost` report with promotion access. Verify which store the report rows map to |
| Reviews | `WB_TOKEN_FEEDBACKS`, "Questions and Reviews" category. If left blank, falls back to the content token with the same scope | Seller API key pair with review access. If the marketplace returns `403`, verify the key role and method availability for the account | `YM_API_KEY_REVIEWS` if a dedicated key is issued, otherwise the primary `YM_API_KEY` with review access |
| Product cards and history | `WB_TOKEN_CONTENT` for cards and `WB_TOKEN_PRICES` for snapshot prices | Seller API key pair with catalog and pricing access | Key with catalog and price read access for `businessId` |

Product card history appears after snapshots are collected with `HISTORY_ENABLED` turned on. Verify catalog, advertising, and finance settings independently. For instance, successful Ozon stock ingestion confirms Seller API access for that method, while advertising reports still require a separate Performance API pair.

## Required Write Permissions

| Operation | Wildberries | Ozon | Yandex Market |
| --- | --- | --- | --- |
| Stock updates | `WB_TOKEN_MARKETPLACE` with write access. Requires numeric size `chrtId` and warehouse ID | Seller API pair with stock write permission. Requires seller SKU `offer_id` and warehouse ID | Primary key with `inventory-and-order-processing` access. Pushed per store or per partner warehouse depending on settings |
| Price updates | `WB_TOKEN_PRICES` with write access | Seller API pair with a role that allows price edits | `YM_API_KEY_PRICING` with `pricing` scope if separate, or the primary key with that scope |
| Ad bid updates | `WB_TOKEN_PROMOTION` with write access | Advertising account and Performance API pair with access to target campaigns | Key authorized to edit bids and an eligible promotion campaign. If using a separate `YM_API_KEY_PRICING`, verify its promotion permissions |
| Review replies | Token with reply permission in "Questions and Reviews" | Seller API key with a role that allows posting replies | Reviews key with reply permission, or the primary key with that scope |

Write operations are also gated by [BormoStats roles, flags, and automation settings](../security/#writing-to-marketplaces). Initial report reconciliation can be completed with read-only keys. For stock update examples, see the [Integrations Reference](../integrations/#updating-stock-levels).

## Confirming Report Ingestion

1. Sign in as owner, open **Settings**, save the keys, and verify that IDs match the intended account. On Yandex Market, `businessId` identifies the cabinet and `campaignId` identifies the store.
2. Wait for the next scheduled run or trigger a backfill for a short period with known sales. Pick the specific dataset—on Ozon, postings and accruals are checked separately.
3. Open sync status and inspect `dataset`, `status`, `last_success_at`, `rows_ingested`, and `error_message`. For ads and finance, pick a period for which the marketplace has already published a report.
4. After marts rebuild, open the target report with the same dates and account, and verify figures for one SKU or campaign against the seller portal.

Example query for Ozon finance sync status. Environment variables are defined in [HTTP API](../api/#list-accounts). Requires `jq`.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/sync/status?marketplace=ozon" \
  | jq '.datasets[] | select(.dataset == "finance") |
        {status, rows_ingested, last_success_at, error_message}'
```

`completed` with zero rows is normal when there were no operations in the period. If orders exist for those same dates, BormoStats may mark an empty finance result as `partial`. On `401`, check key validity; on `403`, check method-level permissions and account restrictions. If other reports are updating normally, start by inspecting the individual collector tied to the empty section. For keys saved through the UI, check the result of a new run rather than `make check-tokens`, which only inspects the `.env` file.

[WB API categories](https://dev.wildberries.ru/openapi/api-information) · [Ozon Seller API key roles](https://docs.ozon.ru/global/en/api/intro/) · [Yandex Market access scopes](https://yandex.ru/dev/market/partner-api/doc/ru/concepts/access)
