"""CSV output contracts for spreadsheet and programmatic consumers."""

from __future__ import annotations

import csv
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from app.tasks.exports import sanitize_csv_cell, write_csv


@pytest.mark.parametrize("prefix", list("=+-@\t\r\n\uff1d\uff0b\uff0d\uff20"))
@pytest.mark.parametrize("padding", ["", "  ", "\u00a0", "\ufeff"])
def test_csv_text_prefix_preserves_original_content(prefix: str, padding: str) -> None:
    value = f"{padding}{prefix}SKU"
    escaped = sanitize_csv_cell(value)
    assert escaped == "'" + value
    assert sanitize_csv_cell(escaped) == escaped


@pytest.mark.parametrize("value", [None, "", "  ", " Товар", "A-42", " -1.50", "+2e3", -12.5])
def test_csv_keeps_plain_values(value: object) -> None:
    assert sanitize_csv_cell(value) == value


def test_write_csv_preserves_columns_and_multiline_text(tmp_path: Path) -> None:
    client = Mock()
    client.query.return_value.column_names = ["\uff20SKU", "description", "amount"]
    client.query_rows_stream.return_value = nullcontext(
        [["  +SKU", '\nТовар, "синий"', "-12.50"], ["A-42", "Комплект", 2]]
    )
    target = tmp_path / "export.csv"

    assert write_csv(client, "SELECT ...", {}, target) == 2
    with target.open(encoding="utf-8-sig", newline="") as handle:
        assert list(csv.reader(handle)) == [
            ["'\uff20SKU", "description", "amount"],
            ["'  +SKU", '\'\nТовар, "синий"', "-12.50"],
            ["A-42", "Комплект", "2"],
        ]
