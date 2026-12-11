CREATE TABLE IF NOT EXISTS sys_bridge_connection
(
  organization_id LowCardinality(String),
  peer_product LowCardinality(String) DEFAULT 'bormosklad',
  peer_base_url String,
  peer_tenant_id String DEFAULT '',
  status LowCardinality(String) DEFAULT 'disconnected',
  service_user_id String DEFAULT '',
  encrypted_payload String DEFAULT '',
  sync_options_json String DEFAULT '{}',
  linked_skus_count UInt32 DEFAULT 0,
  fbo_mirror_warehouses_count UInt32 DEFAULT 0,
  last_synced_at Nullable(DateTime),
  last_error String DEFAULT '',
  revision UInt64 DEFAULT 1,
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(revision)
ORDER BY (organization_id, peer_product);

ALTER TABLE dim_offer_cost
  ADD COLUMN IF NOT EXISTS replacement_cost_rub Nullable(Float64) DEFAULT NULL AFTER cost_price_rub,
  ADD COLUMN IF NOT EXISTS erp_available_qty Nullable(Float64) DEFAULT NULL AFTER replacement_cost_rub,
  ADD COLUMN IF NOT EXISTS erp_intransit_qty Nullable(Float64) DEFAULT NULL AFTER erp_available_qty,
  ADD COLUMN IF NOT EXISTS source LowCardinality(String) DEFAULT 'manual' AFTER erp_intransit_qty,
  ADD COLUMN IF NOT EXISTS assortment_id String DEFAULT '' AFTER source;

CREATE TABLE IF NOT EXISTS dim_offer_cost_history
(
  organization_id LowCardinality(String),
  offer_id String,
  effective_day Date,
  cost_price_rub Float64,
  replacement_cost_rub Nullable(Float64),
  source LowCardinality(String) DEFAULT 'bormosklad_fifo',
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(effective_day)
ORDER BY (organization_id, offer_id, effective_day);

ALTER TABLE dim_additional_expense
  ADD COLUMN IF NOT EXISTS source LowCardinality(String) DEFAULT 'manual' AFTER description,
  ADD COLUMN IF NOT EXISTS external_ref String DEFAULT '' AFTER source;

ALTER TABLE mrt_price_current
  ADD COLUMN IF NOT EXISTS replacement_cost_price Nullable(Float64) DEFAULT NULL AFTER cost_price,
  ADD COLUMN IF NOT EXISTS cost_source LowCardinality(String) DEFAULT 'manual' AFTER replacement_cost_price;
