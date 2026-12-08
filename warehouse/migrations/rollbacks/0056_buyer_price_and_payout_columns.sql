ALTER TABLE mrt_sales_daily
    DROP COLUMN IF EXISTS buyer_revenue;

ALTER TABLE stg_sales
    DROP COLUMN IF EXISTS buyer_price;
