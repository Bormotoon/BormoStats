-- Monthly management balance sheet snapshots and reconciliation totals.

CREATE TABLE IF NOT EXISTS mrt_balance_sheet_monthly
(
  snapshot_month Date,
  organization_id LowCardinality(String),
  cash_rub Float64 DEFAULT 0,
  receivable_wb_rub Float64 DEFAULT 0,
  receivable_ozon_rub Float64 DEFAULT 0,
  receivable_ym_rub Float64 DEFAULT 0,
  receivable_total_rub Float64 DEFAULT 0,
  inventory_mp_rub Float64 DEFAULT 0,
  inventory_own_rub Float64 DEFAULT 0,
  inventory_in_transit_rub Float64 DEFAULT 0,
  inventory_total_rub Float64 DEFAULT 0,
  total_assets_rub Float64 DEFAULT 0,
  loans_principal_rub Float64 DEFAULT 0,
  tax_accrued_rub Float64 DEFAULT 0,
  tax_paid_rub Float64 DEFAULT 0,
  tax_payable_rub Float64 DEFAULT 0,
  vat_payable_rub Float64 DEFAULT 0,
  accounts_payable_rub Float64 DEFAULT 0,
  total_liabilities_rub Float64 DEFAULT 0,
  equity_rub Float64 DEFAULT 0,
  revenue_12m_rub Float64 DEFAULT 0,
  ebitda_12m_rub Float64 DEFAULT 0,
  net_profit_12m_rub Float64 DEFAULT 0,
  ebitda_multiplier Float64 DEFAULT 2.0,
  valuation_rub Float64 DEFAULT 0,
  headcount UInt32 DEFAULT 1,
  profit_per_employee_rub Nullable(Float64) DEFAULT NULL,
  payroll_per_employee_rub Nullable(Float64) DEFAULT NULL,
  credit_load_pct Nullable(Float64) DEFAULT NULL,
  equity_mom_growth_pct Nullable(Float64) DEFAULT NULL,
  reconciliation_diff_rub Float64 DEFAULT 0,
  snapshot_payload_json String DEFAULT '{}',
  updated_at DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_at)
PARTITION BY toYYYYMM(snapshot_month)
ORDER BY (organization_id, snapshot_month);
