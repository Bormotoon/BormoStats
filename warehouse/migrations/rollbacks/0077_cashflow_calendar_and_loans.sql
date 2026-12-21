-- Rollback cash accounts, cashflow operations ledger, payment calendar, and financing instruments tables.

DROP TABLE IF EXISTS dim_financing_instrument;
DROP TABLE IF EXISTS dim_planned_cashflow;
DROP TABLE IF EXISTS fct_cashflow_operation;
DROP TABLE IF EXISTS dim_cash_account;
