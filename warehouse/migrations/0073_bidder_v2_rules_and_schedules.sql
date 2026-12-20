-- Bidder v2: algorithmic strategies, bid_mode, guards, 7x24 schedules, A/B hold, auto-minus, and auto-pause.

ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS strategy LowCardinality(String) DEFAULT 'fixed_cpm';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS bid_mode LowCardinality(String) DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS min_bid Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS max_bid Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS standby_bid Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS step_bid Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS max_step_pct Float64 DEFAULT 20;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS target_drr_pct Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS max_drr_pct Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS target_cpo_rub Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS max_cpo_rub Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS target_pos_min UInt16 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS target_pos_max UInt16 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS competitor_product_id String DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS organic_top_guard_pos UInt16 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS min_stock_days_guard Float64 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS use_rnp_plan_pacing UInt8 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS schedule_json String DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS ab_hold_note_id String DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS auto_minus_config_json String DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS auto_paused UInt8 DEFAULT 0;
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS auto_pause_reason String DEFAULT '';
ALTER TABLE dim_ad_rule ADD COLUMN IF NOT EXISTS auto_paused_at Nullable(DateTime) DEFAULT NULL;
