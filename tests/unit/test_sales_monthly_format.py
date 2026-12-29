from pathlib import Path


def test_month_format_survives_clickhouse_parameter_binding() -> None:
    sql = (Path(__file__).parents[2] / "backend/app/db/queries/sales_monthly.sql").read_text(
        encoding="utf-8"
    )
    params = dict.fromkeys(
        ("date_from", "date_to", "marketplace", "account_id", "organization_id", "limit", "offset"),
        "x",
    )
    assert "formatDateTime(toStartOfMonth(s.day), '%Y-%m')" in sql % params
