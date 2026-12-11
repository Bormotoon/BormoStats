ALTER TABLE mrt_price_current
  DROP COLUMN IF EXISTS cost_source,
  DROP COLUMN IF EXISTS replacement_cost_price;
ALTER TABLE dim_additional_expense
  DROP COLUMN IF EXISTS external_ref,
  DROP COLUMN IF EXISTS source;
DROP TABLE IF EXISTS dim_offer_cost_history;
ALTER TABLE dim_offer_cost
  DROP COLUMN IF EXISTS assortment_id,
  DROP COLUMN IF EXISTS source,
  DROP COLUMN IF EXISTS erp_intransit_qty,
  DROP COLUMN IF EXISTS erp_available_qty,
  DROP COLUMN IF EXISTS replacement_cost_rub;
DROP TABLE IF EXISTS sys_bridge_connection;
