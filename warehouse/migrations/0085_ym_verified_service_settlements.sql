-- Explicitly verified act settlements. Populate only after reconciliation.
CREATE TABLE IF NOT EXISTS ym_verified_service_settlements
(
    account_id String,
    transaction_id String,
    event_date Date,
    act_id String,
    amount Decimal(18, 2)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
ORDER BY (account_id, event_date, transaction_id, act_id);
