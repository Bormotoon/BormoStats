DROP TABLE IF EXISTS raw_ym_marketplace_services;
DROP TABLE IF EXISTS raw_ym_netting_bonuses;

ALTER TABLE raw_ym_finance
    DROP COLUMN IF EXISTS service_name,
    DROP COLUMN IF EXISTS bonus_account_year_month,
    DROP COLUMN IF EXISTS payment_status,
    DROP COLUMN IF EXISTS transaction_source;
