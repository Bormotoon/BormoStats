-- Rollback 0081: Restore stg_finance_ops materialized day to UTC toDate(operation_ts)

ALTER TABLE stg_finance_ops
    MODIFY COLUMN day Date MATERIALIZED toDate(operation_ts);
