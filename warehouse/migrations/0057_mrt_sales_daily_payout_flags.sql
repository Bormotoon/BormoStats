ALTER TABLE mrt_sales_daily
    ADD COLUMN IF NOT EXISTS has_unconfirmed_payout UInt8 DEFAULT 0 AFTER payout;
