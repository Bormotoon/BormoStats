from unittest.mock import Mock

import pytest

from collectors.ym.client import YmClient, YmReportValidationError


def test_netting_quoted_titles(monkeypatch):
    response = Mock(status_code=200)
    monkeypatch.setattr("collectors.ym.client.httpx.get", lambda *a, **kw: response)
    client = YmClient("test")

    def fetch(body):
        response.content = (
            "OFFER_OR_SERVICE_NAME,TRANSACTION_SUM,TRANSACTION_TYPE\n" + body
        ).encode()
        return client._download_report(
            "https://example.test/f.csv", "CSV", report_type="united-netting"
        )

    row = fetch('"Коробка ""Мир"", синяя",-125.03,Удержание\n')[0]
    assert row["TRANSACTION_SUM"] == "-125.03"
    with pytest.raises(YmReportValidationError):
        fetch("Коробка, синяя,-125.03,Удержание\n")
    with pytest.raises(YmReportValidationError):
        fetch("Коробка,-125.03\n")
    client.close()


def test_deducted_ad_bonuses_are_not_cash():
    from collectors.ym.parsers import _split_ads_cash_and_bonuses

    assert _split_ads_cash_and_bonuses({"realCost": 20, "deductedBonuses": 7})[:2] == (20, 7)


def test_shop_bonus_confirmation_does_not_duplicate_pending_amount():
    from collectors.ym.parsers import parse_united_netting_bonuses

    row = {
        "orderId": 42,
        "offerId": "sample",
        "transactionDate": "2026-12-12",
        "transactionSource": "Баллы за скидку Маркета",
        "transactionSum": 100,
        "transactionType": "Начисление",
        "paymentStatus": "Справочно: будет пополнен баланс",
        "_campaignId": "123",
        "model": "FBS",
        "bonusAccountYearMonth": None,
    }
    confirmed = {
        **row,
        "paymentStatus": "Справочно: пополнен баланс",
        "bonusAccountYearMonth": "2026-12",
    }
    pending = parse_united_netting_bonuses([row], "run", "123")[0]
    done, extra = parse_united_netting_bonuses([confirmed, confirmed], "run", "123")
    assert pending["transaction_id"] == done["transaction_id"] != extra["transaction_id"]
    assert done["bonus_account_year_month"] == "2026-12"
