-- One managed connection per marketplace (the collectors' existing single-account
-- model). Bind encrypted credentials to the exact account and organization.
CREATE TABLE IF NOT EXISTS sys_marketplace_connection
(
    marketplace LowCardinality(String),
    account_id String,
    organization_id String,
    encrypted_payload String,
    revision UInt64
)
ENGINE = ReplacingMergeTree(revision)
ORDER BY marketplace;
