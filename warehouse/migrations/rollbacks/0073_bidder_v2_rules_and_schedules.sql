-- Rollback Bidder v2 rule strategy, bid_mode, guards, schedules, A/B hold, auto-minus, and auto-pause columns.

ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS auto_paused_at;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS auto_pause_reason;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS auto_paused;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS auto_minus_config_json;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS ab_hold_note_id;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS schedule_json;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS use_rnp_plan_pacing;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS min_stock_days_guard;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS organic_top_guard_pos;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS competitor_product_id;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS target_pos_max;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS target_pos_min;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS max_cpo_rub;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS target_cpo_rub;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS max_drr_pct;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS target_drr_pct;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS max_step_pct;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS step_bid;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS standby_bid;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS max_bid;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS min_bid;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS bid_mode;
ALTER TABLE dim_ad_rule DROP COLUMN IF EXISTS strategy;
