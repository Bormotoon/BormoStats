-- Cash accounts, cashflow operations ledger (DDS), payment calendar, and financing instruments.

CREATE TABLE IF NOT EXISTS dim_cash_account
(
  cash_account_id String,
  organization_id LowCardinality(String),
  name String,
  kind LowCardinality(String) DEFAULT 'bank',
  currency LowCardinality(String) DEFAULT 'RUB',
  opening_balance_rub Float64 DEFAULT 0,
  opening_date Date,
  is_active UInt8 DEFAULT 1,
  is_deleted UInt8 DEFAULT 0,
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, cash_account_id);

CREATE TABLE IF NOT EXISTS fct_cashflow_operation
(
  op_id String,
  organization_id LowCardinality(String),
  cash_account_id String,
  op_date Date,
  amount_rub Float64,
  category_group LowCardinality(String) DEFAULT 'operating',
  category String DEFAULT 'other',
  counterparty String DEFAULT '',
  marketplace LowCardinality(String) DEFAULT '',
  account_id LowCardinality(String) DEFAULT '',
  source LowCardinality(String) DEFAULT 'manual',
  external_ref String DEFAULT '',
  comment String DEFAULT '',
  is_deleted UInt8 DEFAULT 0,
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(op_date)
ORDER BY (organization_id, op_id);

CREATE TABLE IF NOT EXISTS dim_planned_cashflow
(
  planned_id String,
  organization_id LowCardinality(String),
  cash_account_id String DEFAULT '',
  planned_date Date,
  amount_rub Float64,
  category_group LowCardinality(String) DEFAULT 'operating',
  category String DEFAULT 'other',
  counterparty String DEFAULT '',
  marketplace LowCardinality(String) DEFAULT '',
  account_id LowCardinality(String) DEFAULT '',
  recurrence LowCardinality(String) DEFAULT 'once',
  recurrence_end_date Nullable(Date) DEFAULT NULL,
  status LowCardinality(String) DEFAULT 'planned',
  instrument_id String DEFAULT '',
  comment String DEFAULT '',
  is_deleted UInt8 DEFAULT 0,
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(planned_date)
ORDER BY (organization_id, planned_id);

CREATE TABLE IF NOT EXISTS dim_financing_instrument
(
  instrument_id String,
  organization_id LowCardinality(String),
  kind LowCardinality(String) DEFAULT 'loan',
  counterparty String,
  cash_account_id String DEFAULT '',
  principal_rub Float64,
  received_date Date,
  term_months UInt16,
  annual_rate_pct Float64 DEFAULT 0,
  repayment_type LowCardinality(String) DEFAULT 'annuity',
  monthly_interest_pnl_rub Float64 DEFAULT 0,
  monthly_cashflow_dds_rub Float64 DEFAULT 0,
  status LowCardinality(String) DEFAULT 'active',
  comment String DEFAULT '',
  is_deleted UInt8 DEFAULT 0,
  created_at DateTime DEFAULT now(),
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (organization_id, instrument_id);
