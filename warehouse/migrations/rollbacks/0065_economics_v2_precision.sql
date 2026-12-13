DROP TABLE IF EXISTS sys_snapshot_registry;
DROP TABLE IF EXISTS raw_ozon_accrual_snapshots;

ALTER TABLE dim_offer_cost_history
    DROP COLUMN IF EXISTS is_confirmed_zero;

ALTER TABLE dim_offer_cost
    DROP COLUMN IF EXISTS is_confirmed_zero;
