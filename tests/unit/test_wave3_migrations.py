"""Unit tests for Wave 3 ClickHouse migrations (0076-0078) and rollbacks."""

from __future__ import annotations

import re

from warehouse import apply_migrations

WAVE3_VERSIONS = (
    "0076_supply_batches_landed_cost",
    "0077_cashflow_calendar_and_loans",
    "0078_balance_sheet_snapshots",
)

EXPECTED_TABLES: dict[str, set[str]] = {
    "0076_supply_batches_landed_cost": {
        "dim_supply_batch",
        "dim_org_accounting_settings",
    },
    "0077_cashflow_calendar_and_loans": {
        "dim_cash_account",
        "fct_cashflow_operation",
        "dim_planned_cashflow",
        "dim_financing_instrument",
    },
    "0078_balance_sheet_snapshots": {
        "mrt_balance_sheet_monthly",
    },
}

EXPECTED_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "dim_supply_batch": (
        "batch_id",
        "organization_id",
        "marketplace",
        "account_id",
        "product_id",
        "offer_id",
        "size",
        "batch_date",
        "stage",
        "qty_initial",
        "qty_remaining",
        "purchase_rub",
        "inbound_logistics_rub",
        "fulfillment_rub",
        "packaging_rub",
        "other_cost_rub",
        "unit_landed_cost_rub",
        "source",
        "external_ref",
        "is_deleted",
        "updated_at",
    ),
    "dim_org_accounting_settings": (
        "organization_id",
        "cogs_method",
        "ebitda_multiplier",
        "headcount",
        "payroll_monthly_rub",
        "tax_reserve_rate_pct",
        "updated_at",
    ),
    "dim_cash_account": (
        "cash_account_id",
        "organization_id",
        "name",
        "kind",
        "currency",
        "opening_balance_rub",
        "opening_date",
        "is_active",
        "is_deleted",
        "updated_at",
    ),
    "fct_cashflow_operation": (
        "op_id",
        "organization_id",
        "cash_account_id",
        "op_date",
        "amount_rub",
        "category_group",
        "category",
        "counterparty",
        "marketplace",
        "account_id",
        "source",
        "external_ref",
        "is_deleted",
        "updated_at",
    ),
    "dim_planned_cashflow": (
        "planned_id",
        "organization_id",
        "cash_account_id",
        "planned_date",
        "amount_rub",
        "category_group",
        "category",
        "recurrence",
        "recurrence_end_date",
        "status",
        "instrument_id",
        "is_deleted",
        "updated_at",
    ),
    "dim_financing_instrument": (
        "instrument_id",
        "organization_id",
        "kind",
        "counterparty",
        "cash_account_id",
        "principal_rub",
        "received_date",
        "term_months",
        "annual_rate_pct",
        "repayment_type",
        "monthly_interest_pnl_rub",
        "monthly_cashflow_dds_rub",
        "status",
        "is_deleted",
        "updated_at",
    ),
    "mrt_balance_sheet_monthly": (
        "snapshot_month",
        "organization_id",
        "cash_rub",
        "receivable_wb_rub",
        "receivable_ozon_rub",
        "receivable_ym_rub",
        "receivable_total_rub",
        "inventory_mp_rub",
        "inventory_own_rub",
        "inventory_in_transit_rub",
        "inventory_total_rub",
        "total_assets_rub",
        "loans_principal_rub",
        "tax_accrued_rub",
        "tax_paid_rub",
        "tax_payable_rub",
        "vat_payable_rub",
        "accounts_payable_rub",
        "total_liabilities_rub",
        "equity_rub",
        "revenue_12m_rub",
        "ebitda_12m_rub",
        "net_profit_12m_rub",
        "ebitda_multiplier",
        "valuation_rub",
        "headcount",
        "profit_per_employee_rub",
        "payroll_per_employee_rub",
        "credit_load_pct",
        "equity_mom_growth_pct",
        "reconciliation_diff_rub",
        "snapshot_payload_json",
        "updated_at",
    ),
}

_DROP_IF_EXISTS_RE = re.compile(
    r"^DROP\s+TABLE\s+IF\s+EXISTS\s+`?([A-Za-z_][A-Za-z0-9_]*)`?$",
    re.IGNORECASE,
)


def _table_block(sql: str, table_name: str) -> str:
    pattern = re.compile(
        rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?{re.escape(table_name)}`?\s*\((.*?)\)\s*ENGINE\s*=",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(sql)
    assert match is not None, f"Could not find CREATE TABLE IF NOT EXISTS {table_name}"
    return match.group(1)


def test_wave3_manifest_verify_passes_and_rollbacks_exist() -> None:
    manifest = apply_migrations.discover_migrations()
    assert apply_migrations.verify_manifest(manifest) == []

    by_version = {m.version: m for m in manifest}
    for version in WAVE3_VERSIONS:
        assert version in by_version, f"Missing migration {version}"
        migration = by_version[version]
        assert migration.rollback_path is not None
        assert migration.rollback_path.is_file()
        assert migration.destructive is False


def test_wave3_forward_migrations_are_additive_and_idempotent() -> None:
    manifest = {m.version: m for m in apply_migrations.discover_migrations()}

    for version in WAVE3_VERSIONS:
        sql = manifest[version].sql
        assert not re.search(r"\b(DROP|TRUNCATE|MODIFY)\b", sql, re.IGNORECASE), (
            f"Forward migration {version} contains forbidden destructive keyword"
        )
        statements = list(apply_migrations.split_sql_statements(sql))
        assert statements, f"{version} produced zero SQL statements"
        for stmt in statements:
            assert re.match(
                r"^CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+",
                stmt.strip(),
                re.IGNORECASE,
            ), f"Statement in {version} must be idempotent CREATE TABLE IF NOT EXISTS: {stmt}"

        tables, columns = apply_migrations.expected_objects(sql)
        assert tables == EXPECTED_TABLES[version]
        assert columns == set()


def test_wave3_tables_have_expected_columns() -> None:
    manifest = {m.version: m for m in apply_migrations.discover_migrations()}

    for version, table_names in EXPECTED_TABLES.items():
        sql = manifest[version].sql
        for table_name in table_names:
            block = _table_block(sql, table_name)
            defined_columns = {
                line.strip().split()[0].strip("`")
                for line in block.splitlines()
                if line.strip() and not line.strip().startswith("--")
            }
            for expected_col in EXPECTED_TABLE_COLUMNS[table_name]:
                assert expected_col in defined_columns, (
                    f"{table_name} missing expected column {expected_col}"
                )


def test_wave3_rollbacks_match_forward_tables() -> None:
    manifest = {m.version: m for m in apply_migrations.discover_migrations()}

    for version in WAVE3_VERSIONS:
        migration = manifest[version]
        assert migration.rollback_path is not None
        rollback_sql = migration.rollback_path.read_text(encoding="utf-8")
        statements = list(apply_migrations.split_sql_statements(rollback_sql))
        dropped_tables: set[str] = set()
        for stmt in statements:
            match = _DROP_IF_EXISTS_RE.match(stmt.strip())
            assert match is not None, (
                f"Rollback {version} statement must be DROP TABLE IF EXISTS: {stmt}"
            )
            dropped_tables.add(match.group(1))

        forward_tables, _ = apply_migrations.expected_objects(migration.sql)
        assert dropped_tables == forward_tables
