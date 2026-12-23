-- 0081: Align stg_finance_ops materialized day with Europe/Moscow (matching stg_sales/stg_orders/stg_stocks in 0029)

ALTER TABLE stg_finance_ops
    MODIFY COLUMN day Date MATERIALIZED toDate(operation_ts, 'Europe/Moscow');
