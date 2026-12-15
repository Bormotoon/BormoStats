-- Add fulfillment_model to stg_orders, stg_sales and include it in ORDER BY of analytics marts.

ALTER TABLE stg_orders
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '';

ALTER TABLE stg_sales
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '';

CREATE TABLE IF NOT EXISTS mrt_sales_daily_new
(
    day Date,
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    product_id String,
    fulfillment_model LowCardinality(String) DEFAULT '',
    qty Int64,
    revenue Float64,
    buyer_revenue Nullable(Float64),
    payout Nullable(Float64),
    has_unconfirmed_payout UInt8 DEFAULT 0,
    returns_qty Int64,
    updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(day)
ORDER BY (marketplace, account_id, day, product_id, fulfillment_model);

INSERT INTO mrt_sales_daily_new
SELECT
    day,
    marketplace,
    account_id,
    product_id,
    '' AS fulfillment_model,
    qty,
    revenue,
    buyer_revenue,
    payout,
    has_unconfirmed_payout,
    returns_qty,
    updated_at
FROM mrt_sales_daily FINAL;

DROP TABLE mrt_sales_daily;
RENAME TABLE mrt_sales_daily_new TO mrt_sales_daily;

CREATE TABLE IF NOT EXISTS mrt_finance_daily_new
(
    day Date,
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    fulfillment_model LowCardinality(String) DEFAULT '',
    sales Float64,
    returns Float64,
    commission Float64,
    acquiring Float64,
    logistics Float64,
    reverse_logistics Float64,
    storage Float64,
    acceptance Float64,
    penalties Float64,
    other Float64,
    net_accrued Float64,
    payouts Nullable(Float64),
    opening_balance Nullable(Float64),
    closing_balance Nullable(Float64),
    for_withdraw Nullable(Float64),
    details Map(String, Float64),
    updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(day)
ORDER BY (marketplace, account_id, day, fulfillment_model);

INSERT INTO mrt_finance_daily_new
SELECT
    day,
    marketplace,
    account_id,
    '' AS fulfillment_model,
    sales,
    returns,
    commission,
    acquiring,
    logistics,
    reverse_logistics,
    storage,
    acceptance,
    penalties,
    other,
    net_accrued,
    payouts,
    opening_balance,
    closing_balance,
    for_withdraw,
    details,
    updated_at
FROM mrt_finance_daily FINAL;

DROP TABLE mrt_finance_daily;
RENAME TABLE mrt_finance_daily_new TO mrt_finance_daily;

CREATE TABLE IF NOT EXISTS mrt_profit_daily_new
(
    day Date,
    marketplace LowCardinality(String),
    account_id String,
    product_id String,
    fulfillment_model LowCardinality(String) DEFAULT '',
    nm_id Nullable(UInt64),
    ozon_product_id Nullable(UInt64),
    product_name String,
    revenue_rub Float64,
    payout_rub Float64,
    cost_price_rub Float64,
    total_cost_rub Float64,
    profit_rub Float64,
    margin_pct Float32,
    quantity UInt32,
    return_qty UInt32
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, marketplace, account_id, product_id, fulfillment_model);

INSERT INTO mrt_profit_daily_new
SELECT
    day,
    marketplace,
    account_id,
    product_id,
    '' AS fulfillment_model,
    nm_id,
    ozon_product_id,
    product_name,
    revenue_rub,
    payout_rub,
    cost_price_rub,
    total_cost_rub,
    profit_rub,
    margin_pct,
    quantity,
    return_qty
FROM mrt_profit_daily FINAL;

DROP TABLE mrt_profit_daily;
RENAME TABLE mrt_profit_daily_new TO mrt_profit_daily;

CREATE TABLE IF NOT EXISTS mrt_pnl_monthly_new
(
    month Date,
    organization_id LowCardinality(String),
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    fulfillment_model LowCardinality(String) DEFAULT '',
    revenue_rub Float64,
    commission_rub Float64,
    logistics_rub Float64,
    returns_cost_rub Float64,
    gross_profit_rub Float64,
    ad_cost_rub Float64,
    additional_expenses_rub Float64,
    operating_profit_rub Float64,
    ebitda_rub Float64,
    net_profit_rub Float64,
    margin_pct Float32,
    updated_at DateTime DEFAULT now(),
    storage_rub Float64 DEFAULT 0,
    other_costs_rub Float64 DEFAULT 0,
    net_accrued_rub Float64 DEFAULT 0,
    cogs_rub Float64 DEFAULT 0
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(month)
ORDER BY (month, organization_id, marketplace, account_id, fulfillment_model);

INSERT INTO mrt_pnl_monthly_new
SELECT
    month,
    organization_id,
    marketplace,
    account_id,
    '' AS fulfillment_model,
    revenue_rub,
    commission_rub,
    logistics_rub,
    returns_cost_rub,
    gross_profit_rub,
    ad_cost_rub,
    additional_expenses_rub,
    operating_profit_rub,
    ebitda_rub,
    net_profit_rub,
    margin_pct,
    updated_at,
    storage_rub,
    other_costs_rub,
    net_accrued_rub,
    cogs_rub
FROM mrt_pnl_monthly FINAL;

DROP TABLE mrt_pnl_monthly;
RENAME TABLE mrt_pnl_monthly_new TO mrt_pnl_monthly;
