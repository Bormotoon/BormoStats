-- Rollback YM finance bank orders metadata and agent report closure table.

DROP TABLE IF EXISTS raw_ym_agent_reports;

ALTER TABLE raw_ym_finance
    DROP COLUMN IF EXISTS currency,
    DROP COLUMN IF EXISTS bank_order_amount,
    DROP COLUMN IF EXISTS bank_order_date,
    DROP COLUMN IF EXISTS bank_order_id,
    DROP COLUMN IF EXISTS fulfillment_model,
    DROP COLUMN IF EXISTS contract_number,
    DROP COLUMN IF EXISTS partner_id,
    DROP COLUMN IF EXISTS business_id;
