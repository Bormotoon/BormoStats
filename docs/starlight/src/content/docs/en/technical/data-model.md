---
title: Data Model and Calculations
description: ClickHouse layers, record keys, Moscow dates, and reconciling sales, stock, and finance.
---

## ClickHouse Layers

| Prefix | Record type | Examples |
| --- | --- | --- |
| `raw_*` | Source payloads and keys used by collectors to re-identify records | `raw_wb_sales_report`, `raw_ozon_finance_ops`, `raw_ym_orders` |
| `stg_*` | Normalized sales, orders, stock, and accruals | `stg_sales`, `stg_orders`, `stg_stocks`, `stg_finance_ops` |
| `mrt_*` | Report-ready aggregates and snapshots | `mrt_sales_daily`, `mrt_finance_daily`, `mrt_stock_daily` |
| `dim_*` | Dimensions and mappings | `dim_account`, `dim_product`, `dim_offer_cost` |
| `hist_*` | Versioned product cards and ingested rows for point-in-time inspection | `hist_objects`, `hist_commits`, `hist_refs`, `hist_changes` |
| `sys_*` | Operational logs and processing state | `sys_watermarks`, `sys_task_runs`, `sys_schema_migrations` |

Before reconciling rows, confirm their granularity. A daily sale is keyed by day, marketplace, account, and product. Stock rows are additionally partitioned by warehouse. Campaign ad reports use a campaign ID. Joining daily sales directly with stock before aggregating across warehouses will multiply sales totals.

Each account belongs to an organization via `dim_account.organization_id`. Join products by marketplace, account, and the appropriate identifier: on Ozon, for example, SKU, internal `product_id`, and seller SKU `offer_id` serve different purposes. For Yandex Market, see the [ID contract](https://github.com/Bormotoon/BormoStats/blob/main/docs/ym_id_contract.md).

## Dates and Timezones

Mart business days are computed in `Europe/Moscow`. Normalized timestamps represent exact instants, whereas raw tables follow historical timezone conventions. When reconciling records near midnight, compare the mart reporting day against the timestamp inside the raw payload. Conversion from local source time to UTC depends on how each marketplace formats its timestamps.

On the **History** screen, select a Moscow timestamp to inspect the state of data at that minute. Results are available when history tracking is enabled and snapshots exist for the selected time.

## Sales, Accruals, and Payouts

- **Sales** track customer buyouts and returns. The net product amount after commission reflects the product-level calculation before certain deductions.
- **Accruals** record funds credited to or debited from the balance on a given day, including logistics, storage, and other financial operations.
- **Payout** reflects the cash transfer out of the marketplace balance. The payout date may be later than both the sale date and the accrual date.

On Ozon, the postings list represents orders, while sales and returns are derived from realization accruals. A posting may remain in delivered status even after a return, whereas accruals show the reversing entry. For Wildberries accrual reconciliation, compare the daily realization report against the same period in BormoStats.

![Finance screen on desktop showing account balances and daily accrual breakdown.](../../../../../../screenshots/en/finance.png)

## Stock and Replenishment Forecast

The stock mart is built from warehouse snapshots. For reorder calculations, BormoStats uses the last 14 full days of sales, including zero-sale days in the velocity average. Product forecasts aggregate total stock for that SKU across all warehouses in the account.

Example: if 28 units sold over two full weeks, average velocity is 2 units per day. A remaining balance of 10 units covers roughly 5 days at the same demand rate. Compare this coverage against lead time for the next shipment and factor in promotions or seasonality separately.

## COGS, Advertising, and Profit

When investigating a discrepancy in unit economics, check four fields: account, SKU, configured unit cost (COGS), and operation period. Expenses that cannot be attributed to a single SKU appear on a separate unallocated line. Advertising figures depend on which marketplace report provided the spend and whether it can be mapped to a product.

To compare weekly ad spend share (ACOS/DRR), divide total weekly ad spend by total weekly revenue. Averaging daily percentages produces a different number because daily revenue varies. Always align the period, account, and campaign set when reconciling with the source.

[Ozon sale and return reconciliation example](../sales-reconciliation/) · [Primary data catalog and formulas](https://github.com/Bormotoon/BormoStats/blob/main/docs/data_catalog.md) · [Finance guide](../../finance/)
