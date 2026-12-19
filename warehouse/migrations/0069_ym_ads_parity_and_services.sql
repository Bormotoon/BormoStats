-- YM Ads parity, shows-boost offers snapshot table, and marketplace services enrichment.

ALTER TABLE raw_ym_ads
    ADD COLUMN IF NOT EXISTS business_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS shop_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS attribution_level LowCardinality(String) DEFAULT 'business',
    ADD COLUMN IF NOT EXISTS attribution_type LowCardinality(String) DEFAULT 'CLICKS',
    ADD COLUMN IF NOT EXISTS calculated_cost Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS cart_additions UInt64 DEFAULT 0;

CREATE TABLE IF NOT EXISTS raw_ym_ads_offers
(
    run_id UUID,
    account_id String,
    business_id String,
    shop_id String DEFAULT '',
    attribution_level LowCardinality(String) DEFAULT 'business',
    attribution_type LowCardinality(String) DEFAULT 'CLICKS',
    date_from Date,
    date_to Date,
    offer_id String,
    sales_campaign_ids String,
    shows UInt64 DEFAULT 0,
    clicks UInt64 DEFAULT 0,
    cart_additions UInt64 DEFAULT 0,
    ordered_count UInt64 DEFAULT 0,
    ordered_amount Float64 DEFAULT 0,
    calculated_cost Float64 DEFAULT 0,
    payload String DEFAULT '',
    ingested_at DateTime
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (account_id, business_id, attribution_type, date_from, date_to, offer_id, sales_campaign_ids);

ALTER TABLE raw_ym_marketplace_services
    ADD COLUMN IF NOT EXISTS business_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS shop_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS ad_campaign_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS attribution_level LowCardinality(String) DEFAULT 'business',
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS service_name String DEFAULT '',
    ADD COLUMN IF NOT EXISTS shows UInt64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS budget Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS prepayment Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS postpayment Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS payment_amount Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS act_date Nullable(Date) DEFAULT NULL,
    ADD COLUMN IF NOT EXISTS source_row_num UInt32 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS currency LowCardinality(String) DEFAULT 'RUB';

ALTER TABLE stg_ads_daily
    ADD COLUMN IF NOT EXISTS business_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS shop_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS attribution_level LowCardinality(String) DEFAULT 'shop',
    ADD COLUMN IF NOT EXISTS attribution_type LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS calculated_cost Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS cart_additions UInt64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS joint_promo_discount Float64 DEFAULT 0;

ALTER TABLE mrt_ads_daily
    ADD COLUMN IF NOT EXISTS business_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS shop_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS attribution_level LowCardinality(String) DEFAULT 'shop',
    ADD COLUMN IF NOT EXISTS attribution_type LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS calculated_cost Float64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS cart_additions UInt64 DEFAULT 0,
    ADD COLUMN IF NOT EXISTS joint_promo_discount Float64 DEFAULT 0;
