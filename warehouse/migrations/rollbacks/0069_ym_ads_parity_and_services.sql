-- Rollback YM Ads parity, shows-boost offers snapshot table, and marketplace services enrichment.

ALTER TABLE mrt_ads_daily
    DROP COLUMN IF EXISTS joint_promo_discount,
    DROP COLUMN IF EXISTS cart_additions,
    DROP COLUMN IF EXISTS calculated_cost,
    DROP COLUMN IF EXISTS attribution_type,
    DROP COLUMN IF EXISTS attribution_level,
    DROP COLUMN IF EXISTS shop_id,
    DROP COLUMN IF EXISTS business_id;

ALTER TABLE stg_ads_daily
    DROP COLUMN IF EXISTS joint_promo_discount,
    DROP COLUMN IF EXISTS cart_additions,
    DROP COLUMN IF EXISTS calculated_cost,
    DROP COLUMN IF EXISTS attribution_type,
    DROP COLUMN IF EXISTS attribution_level,
    DROP COLUMN IF EXISTS shop_id,
    DROP COLUMN IF EXISTS business_id;

ALTER TABLE raw_ym_marketplace_services
    DROP COLUMN IF EXISTS currency,
    DROP COLUMN IF EXISTS source_row_num,
    DROP COLUMN IF EXISTS act_date,
    DROP COLUMN IF EXISTS payment_amount,
    DROP COLUMN IF EXISTS postpayment,
    DROP COLUMN IF EXISTS prepayment,
    DROP COLUMN IF EXISTS budget,
    DROP COLUMN IF EXISTS shows,
    DROP COLUMN IF EXISTS service_name,
    DROP COLUMN IF EXISTS fulfillment_model,
    DROP COLUMN IF EXISTS attribution_level,
    DROP COLUMN IF EXISTS ad_campaign_id,
    DROP COLUMN IF EXISTS shop_id,
    DROP COLUMN IF EXISTS business_id;

DROP TABLE IF EXISTS raw_ym_ads_offers;

ALTER TABLE raw_ym_ads
    DROP COLUMN IF EXISTS cart_additions,
    DROP COLUMN IF EXISTS calculated_cost,
    DROP COLUMN IF EXISTS attribution_type,
    DROP COLUMN IF EXISTS attribution_level,
    DROP COLUMN IF EXISTS shop_id,
    DROP COLUMN IF EXISTS business_id;
