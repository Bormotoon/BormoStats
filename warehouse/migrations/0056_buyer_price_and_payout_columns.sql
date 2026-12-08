ALTER TABLE stg_sales
    ADD COLUMN IF NOT EXISTS buyer_price Nullable(Float64) AFTER price_gross;

ALTER TABLE mrt_sales_daily
    ADD COLUMN IF NOT EXISTS buyer_revenue Nullable(Float64) AFTER revenue;
