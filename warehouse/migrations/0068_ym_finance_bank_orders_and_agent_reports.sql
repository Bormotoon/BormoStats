-- YM finance bank orders metadata and agent report closure table.

ALTER TABLE raw_ym_finance
    ADD COLUMN IF NOT EXISTS business_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS partner_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS contract_number String DEFAULT '',
    ADD COLUMN IF NOT EXISTS fulfillment_model LowCardinality(String) DEFAULT '',
    ADD COLUMN IF NOT EXISTS bank_order_id String DEFAULT '',
    ADD COLUMN IF NOT EXISTS bank_order_date Nullable(Date),
    ADD COLUMN IF NOT EXISTS bank_order_amount Nullable(Float64),
    ADD COLUMN IF NOT EXISTS currency LowCardinality(String) DEFAULT 'RUB';

CREATE TABLE IF NOT EXISTS raw_ym_agent_reports
(
    organization_id String,
    account_id String,
    business_id String,
    contract_number String,
    period_month String,
    received_rub Float64,
    returned_rub Float64,
    services_rub Float64,
    penalties_rub Float64,
    compensations_rub Float64,
    premia_rub Float64,
    payable_rub Float64,
    transferred_rub Float64,
    source_checksum String,
    payload String,
    ingested_at DateTime
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (organization_id, account_id, contract_number, period_month);
