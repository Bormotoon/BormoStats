from unittest.mock import Mock

import pytest

from collectors.ym.client import YmClient


@pytest.mark.parametrize(
    ("method", "argument", "empty"),
    [
        ("poll_and_fetch_report", "r1", []),
        ("poll_multisheet_report", "r1", {}),
        (
            "generate_and_fetch_shows_boost_report",
            {},
            {"report_id": "r1", "status": "DONE", "sheets": [], "campaigns": [], "offers": []},
        ),
    ],
)
def test_only_explicit_done_no_data_marks_empty(monkeypatch, method, argument, empty):
    with YmClient("test") as client:
        monkeypatch.setattr(client, "_post", Mock(return_value={"result": {"reportId": "r1"}}))
        responses = Mock(
            side_effect=[
                {"result": {"status": "DONE", "subStatus": "NO_DATA"}},
                {"result": {"status": "DONE"}},
                {"result": {"status": "FAILED", "subStatus": "NO_DATA"}},
            ]
        )
        monkeypatch.setattr(client.http, "get", responses)
        fetch = getattr(client, method)
        assert fetch(argument) == empty
        assert client.report_no_data is True
        with pytest.raises(ValueError, match="DONE response has no"):
            fetch(argument)
        assert client.report_no_data is False
        with pytest.raises(RuntimeError, match="failed"):
            fetch(argument)
        assert client.report_no_data is False


def test_rows_after_no_data_clear_flag(monkeypatch):
    with YmClient("test") as client:
        rows = [{"sku": "abc"}]
        responses = Mock(
            side_effect=[
                {"result": {"status": "DONE", "subStatus": "NO_DATA"}},
                {"result": {"status": "DONE", "rows": rows}},
            ]
        )
        monkeypatch.setattr(client.http, "get", responses)
        assert client.poll_and_fetch_report("empty") == []
        assert client.poll_and_fetch_report("next") == rows
        assert client.report_no_data is False
