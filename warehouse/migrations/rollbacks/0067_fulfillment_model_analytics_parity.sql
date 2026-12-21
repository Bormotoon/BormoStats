-- Rollback fulfillment_model from stg_orders, stg_sales and analytics marts ORDER BY.

CREATE TABLE IF NOT EXISTS mrt_pnl_monthly_old
(
    month Date,
    organization_id LowCardinality(String),
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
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
ORDER BY (month, organization_id, marketplace, account_id);

INSERT INTO mrt_pnl_monthly_old
SELECT
    month,
    organization_id,
    marketplace,
    account_id,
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
    if(revenue_rub - returns_cost_rub > 0,
       gross_profit_rub / (revenue_rub - returns_cost_rub) * 100, 0) AS margin_pct,
    updated_at,
    storage_rub,
    other_costs_rub,
    net_accrued_rub,
    cogs_rub
FROM (
    SELECT
        month,
        organization_id,
        marketplace,
        account_id,
        sum(revenue_rub) AS revenue_rub,
        sum(commission_rub) AS commission_rub,
        sum(logistics_rub) AS logistics_rub,
        sum(returns_cost_rub) AS returns_cost_rub,
        sum(gross_profit_rub) AS gross_profit_rub,
        sum(ad_cost_rub) AS ad_cost_rub,
        sum(additional_expenses_rub) AS additional_expenses_rub,
        sum(operating_profit_rub) AS operating_profit_rub,
        sum(ebitda_rub) AS ebitda_rub,
        sum(net_profit_rub) AS net_profit_rub,
        max(updated_at) AS updated_at,
        sum(storage_rub) AS storage_rub,
        sum(other_costs_rub) AS other_costs_rub,
        sum(net_accrued_rub) AS net_accrued_rub,
        sum(cogs_rub) AS cogs_rub
    FROM mrt_pnl_monthly FINAL
    GROUP BY month, organization_id, marketplace, account_id
);

DROP TABLE mrt_pnl_monthly;
RENAME TABLE mrt_pnl_monthly_old TO mrt_pnl_monthly;

CREATE TABLE IF NOT EXISTS mrt_profit_daily_old
(
    day Date,
    marketplace LowCardinality(String),
    account_id String,
    product_id String,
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
ORDER BY (day, marketplace, account_id, product_id);

INSERT INTO mrt_profit_daily_old
SELECT
    day,
    marketplace,
    account_id,
    product_id,
    nm_id,
    ozon_product_id,
    product_name,
    revenue_rub,
    payout_rub,
    cost_price_rub,
    total_cost_rub,
    profit_rub,
    if(revenue_rub > 0, profit_rub / revenue_rub * 100, 0) AS margin_pct,
    quantity,
    return_qty
FROM (
    SELECT
        day,
        marketplace,
        account_id,
        product_id,
        any(nm_id) AS nm_id,
        any(ozon_product_id) AS ozon_product_id,
        anyLast(product_name) AS product_name,
        sum(revenue_rub) AS revenue_rub,
        sum(payout_rub) AS payout_rub,
        max(cost_price_rub) AS cost_price_rub,
        sum(total_cost_rub) AS total_cost_rub,
        sum(profit_rub) AS profit_rub,
        toUInt32(sum(quantity)) AS quantity,
        toUInt32(sum(return_qty)) AS return_qty
    FROM mrt_profit_daily FINAL
    GROUP BY day, marketplace, account_id, product_id
);

DROP TABLE mrt_profit_daily;
RENAME TABLE mrt_profit_daily_old TO mrt_profit_daily;

CREATE TABLE IF NOT EXISTS mrt_finance_daily_old
(
    day Date,
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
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
ORDER BY (marketplace, account_id, day);

INSERT INTO mrt_finance_daily_old
SELECT
    day,
    marketplace,
    account_id,
    sum(sales) AS sales,
    sum(returns) AS returns,
    sum(commission) AS commission,
    sum(acquiring) AS acquiring,
    sum(logistics) AS logistics,
    sum(reverse_logistics) AS reverse_logistics,
    sum(storage) AS storage,
    sum(acceptance) AS acceptance,
    sum(penalties) AS penalties,
    sum(other) AS other,
    sum(net_accrued) AS net_accrued,
    if(countIf(payouts IS NOT NULL) > 0, sumIf(payouts, payouts IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS payouts,
    if(countIf(opening_balance IS NOT NULL) > 0, anyIf(opening_balance, opening_balance IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS opening_balance,
    if(countIf(closing_balance IS NOT NULL) > 0, anyIf(closing_balance, closing_balance IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS closing_balance,
    if(countIf(for_withdraw IS NOT NULL) > 0, anyIf(for_withdraw, for_withdraw IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS for_withdraw,
    sumMap(details) AS details,
    max(updated_at) AS updated_at
FROM mrt_finance_daily FINAL
GROUP BY day, marketplace, account_id;

DROP TABLE mrt_finance_daily;
RENAME TABLE mrt_finance_daily_old TO mrt_finance_daily;

CREATE TABLE IF NOT EXISTS mrt_sales_daily_old
(
    day Date,
    marketplace LowCardinality(String),
    account_id LowCardinality(String),
    product_id String,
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
ORDER BY (marketplace, account_id, day, product_id);

INSERT INTO mrt_sales_daily_old
SELECT
    day,
    marketplace,
    account_id,
    product_id,
    sum(qty) AS qty,
    sum(revenue) AS revenue,
    if(countIf(buyer_revenue IS NOT NULL) > 0, sumIf(buyer_revenue, buyer_revenue IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS buyer_revenue,
    if(countIf(payout IS NOT NULL) > 0, sumIf(payout, payout IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS payout,
    toUInt8(max(has_unconfirmed_payout) > 0) AS has_unconfirmed_payout,
    sum(returns_qty) AS returns_qty,
    max(updated_at) AS updated_at
FROM mrt_sales_daily FINAL
GROUP BY day, marketplace, account_id, product_id;

DROP TABLE mrt_sales_daily;
RENAME TABLE mrt_sales_daily_old TO mrt_sales_daily;

ALTER TABLE stg_sales
    DROP COLUMN IF EXISTS fulfillment_model;

ALTER TABLE stg_orders
    DROP COLUMN IF EXISTS fulfillment_model;
