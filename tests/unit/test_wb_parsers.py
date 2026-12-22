from __future__ import annotations

from datetime import date, datetime

from collectors.wb.parsers import (
    parse_funnel,
    parse_orders,
    parse_sales,
    parse_stocks,
    parse_wb_campaigns,
)


def test_parse_sales_marks_return_rows() -> None:
    records = [
        {
            "srid": "sale-1",
            "lastChangeDate": "2026-03-01T12:00:00+03:00",
            "date": "2026-03-01T10:00:00+03:00",
            "nmId": 111,
            "chrtId": 222,
            "quantity": -1,
            "totalPrice": 100.0,
            "ppvzForPay": 85.0,
            "supplierOperName": "Возврат",
        }
    ]

    rows = parse_sales(records, run_id="run-1", account_id="acc-1")
    assert len(rows) == 1
    row = rows[0]
    assert row["srid"] == "sale-1"
    assert row["is_return"] == 1
    assert row["quantity"] == 1
    assert row["nm_id"] == 111
    assert row["chrt_id"] == 222


def _statistics_sale(sale_id: str, sign: int) -> dict[str, object]:
    # the shape /api/v1/supplier/sales returns: no quantity, a return has an R… saleID
    # and negative amounts
    return {
        "date": "2026-09-30T13:34:38",
        "lastChangeDate": "2026-09-30T13:54:06",
        "nmId": 243555797,
        "chrtId": 1,
        "incomeID": 31548360,
        "totalPrice": sign * 1320,
        "priceWithDisc": sign * 449,
        "finishedPrice": sign * 291,
        "forPay": sign * 276.13,
        "saleID": sale_id,
        "srid": "eB9.r5c51b97ddb1f4ce3b8e56fdef93cc9b7.0.0",
    }


def test_parse_sales_reads_the_seller_price_and_payout() -> None:
    rows = parse_sales([_statistics_sale("S25450176202", 1)], run_id="r", account_id="a")

    row = rows[0]
    assert row["sale_id"] == "S25450176202"
    assert row["is_return"] == 0
    assert row["quantity"] == 1
    assert row["price_rub"] == 449  # priceWithDisc, not forPay
    assert row["payout_rub"] == 276.13  # forPay, not the incomeID supply number


def test_parse_sales_keeps_a_return_apart_from_its_sale() -> None:
    rows = parse_sales(
        [_statistics_sale("S25450176202", 1), _statistics_sale("R622772673", -1)],
        run_id="r",
        account_id="a",
    )

    sale, ret = rows
    assert (sale["srid"], sale["nm_id"], sale["chrt_id"]) == (
        ret["srid"],
        ret["nm_id"],
        ret["chrt_id"],
    )
    assert sale["sale_id"] != ret["sale_id"]
    assert ret["is_return"] == 1
    assert ret["price_rub"] == 449
    assert ret["payout_rub"] == -276.13


def test_parse_orders_supports_alias_fields() -> None:
    records = [
        {
            "odid": "order-1",
            "lastChangeDt": "2026-03-01T12:00:00+03:00",
            "date": "2026-03-01T10:00:00+03:00",
            "nmId": 111,
            "chrtId": 222,
            "quantity": 3,
            "priceWithDisc": 149.5,
        }
    ]

    rows = parse_orders(records, run_id="run-1", account_id="acc-1")

    assert len(rows) == 1
    row = rows[0]
    assert row["srid"] == "order-1"
    assert row["quantity"] == 3
    assert row["price_rub"] == 149.5


def test_parse_funnel_supports_alias_metrics_fields() -> None:
    records = [
        {
            "day": "2026-03-01T00:00:00Z",
            "nm_id": 111,
            "views": 120,
            "addsToCart": 14,
            "orders": 5,
            "ordersRevenue": 700.0,
            "buyouts": 4,
            "cancels": 1,
            "addToCartCR": 0.12,
            "cartToOrderCR": 0.41,
            "buyoutCR": 0.8,
            "wishlist": 9,
        }
    ]

    rows = parse_funnel(records, run_id="run-1", account_id="acc-1")

    assert len(rows) == 1
    row = rows[0]
    assert row["day"] == date(2026, 3, 1)
    assert row["open_card_count"] == 120
    assert row["add_to_cart_count"] == 14
    assert row["orders_sum_rub"] == 700.0
    assert row["buyout_percent"] == 0.8


def _v3_funnel_record(nm_id: int, day: str) -> dict[str, object]:
    return {
        "product": {"nmId": nm_id, "vendorCode": "vc-1"},
        "statistic": {
            "selected": {
                "period": {"start": day, "end": day},
                "openCount": 14,
                "cartCount": 6,
                "orderCount": 3,
                "orderSum": 1800,
                "buyoutCount": 2,
                "buyoutSum": 1200,
                "cancelCount": 1,
                "cancelSum": 600,
                "addToWishlist": 1,
                "conversions": {
                    "addToCartPercent": 43,
                    "cartToOrderPercent": 50,
                    "buyoutPercent": 67,
                },
            },
            "past": {"period": {"start": "2000-01-01", "end": "2000-01-01"}, "openCount": 99},
        },
        "currency": "RUB",
    }


def test_parse_funnel_supports_v3_sales_funnel_records() -> None:
    rows = parse_funnel(
        [_v3_funnel_record(148489618, "2026-09-28")], run_id="run-1", account_id="acc-1"
    )

    assert len(rows) == 1
    row = rows[0]
    assert row["day"] == date(2026, 9, 28)
    assert row["nm_id"] == 148489618
    assert row["open_card_count"] == 14
    assert row["add_to_cart_count"] == 6
    assert row["orders_count"] == 3
    assert row["orders_sum_rub"] == 1800.0
    assert row["buyouts_count"] == 2
    assert row["cancel_sum_rub"] == 600.0
    assert row["add_to_cart_conv"] == 43.0
    assert row["cart_to_order_conv"] == 50.0
    assert row["buyout_percent"] == 67.0
    assert row["add_to_wishlist"] == 1
    assert row["currency"] == "RUB"
    assert "past" not in row["payload"]


def test_parse_stocks_maps_wb_warehouses_report_rows() -> None:
    rows = parse_stocks(
        [
            {
                "nmId": 111,
                "chrtId": 222,
                "warehouseId": -999999,
                "warehouseName": "Склад WB",
                "regionName": "Склад WB",
                "quantity": 7,
                "inWayToClient": 3,
                "inWayFromClient": 1,
            },
            {"nmId": 111, "chrtId": 333, "warehouseId": 507, "quantity": 2},
            {"nmId": 111, "chrtId": 333, "warehouseId": 686, "quantity": 5},
        ],
        run_id="run-1",
        account_id="acc-1",
        snapshot_ts=datetime(2026, 9, 29, 12, 0, 0),
    )

    by_key = {(row["chrt_id"], row["warehouse_id"]): row for row in rows}
    assert set(by_key) == {(222, -999999), (333, 507), (333, 686)}
    assert by_key[(222, -999999)]["amount"] == 7
    assert by_key[(222, -999999)]["nm_id"] == 111
    assert by_key[(222, -999999)]["fulfillment_model"] == "FBW"
    # each warehouse is preserved as a separate row instead of collapsing to NULL
    assert by_key[(333, 507)]["amount"] == 2
    assert by_key[(333, 507)]["fulfillment_model"] == "FBW"
    assert by_key[(333, 686)]["amount"] == 5
    assert by_key[(333, 686)]["fulfillment_model"] == "FBW"


def test_parse_wb_campaigns_extracts_cpm_fallbacks() -> None:
    rows = parse_wb_campaigns(
        [
            {"advertId": 1, "status": 9, "cpm": 120},
            {"advertId": 2, "status": 9, "autoParams": {"cpm": 230}},
            {"advertId": 3, "status": 11, "autoParams": {"nmCPM": [{"nm": 10, "cpm": 340}]}},
            {"advertId": 4, "status": 9, "unitedParams": [{"searchCPM": 450}]},
            {"advertId": 5, "status": 9, "unitedParams": [{"catalogCPM": 560}]},
            {"advertId": 6, "status": 7, "params": [{"price": 670}]},
            {"advertId": 7, "status": 9},
        ],
        account_id="wb-1",
    )
    by_id = {r["campaign_id"]: r["current_cpm"] for r in rows}
    assert by_id == {
        "1": 120.0,
        "2": 230.0,
        "3": 340.0,
        "4": 450.0,
        "5": 560.0,
        "6": 670.0,
        "7": None,
    }


def test_parse_wb_campaigns_v3_settings_and_kopecks_cpm() -> None:
    rows = parse_wb_campaigns(
        [
            {
                "advertId": 8082242,
                "status": 7,
                "settings": {"name": "Кампания v3", "paymentType": "cpm"},
                "nms": [{"nmId": 57420402, "bids": [{"type": "combined", "value": 6000}]}],
            }
        ],
        account_id="wb-1",
    )
    assert len(rows) == 1
    assert rows[0]["campaign_id"] == "8082242"
    assert rows[0]["title"] == "Кампания v3"
    assert rows[0]["status"] == "archived"
    assert rows[0]["current_cpm"] == 60.0


def test_wb_parsers_preserve_moscow_calendar_dates_and_watermark() -> None:
    from datetime import date, datetime

    from collectors.wb.client import WbApiClient
    from collectors.wb.parsers import (
        parse_funnel,
        parse_orders,
        parse_sales,
        parse_sales_report_lines,
        parse_wb_ads_daily,
    )
    from common.dates_msk import moscow_today, parse_wb_moscow_ts, to_moscow_date

    # Calendar date helper
    assert to_moscow_date("2026-12-01T00:00:00+03:00") == date(2026, 12, 1)
    assert to_moscow_date("2026-11-30T21:00:00Z") == date(2026, 12, 1)
    assert to_moscow_date("2026-12-01") == date(2026, 12, 1)
    assert isinstance(moscow_today(), date)

    # Ads daily: midnight +03:00 must stay 2026-12-01, NOT 2026-11-30
    ads = parse_wb_ads_daily(
        [{"advertId": 42, "days": [{"date": "2026-12-01T00:00:00+03:00", "sum": 500}]}],
        run_id="r1",
        account_id="wb-1",
    )
    assert ads[0]["day"] == date(2026, 12, 1)

    # Funnel: midnight +03:00 must stay 2026-12-01
    funnel = parse_funnel(
        [{"date": "2026-12-01T00:00:00+03:00", "nmId": 100, "openCardCount": 10}],
        "r1",
        "wb-1",
    )
    assert funnel[0]["day"] == date(2026, 12, 1)

    # Sales report lines: midnight +03:00 must stay 2026-12-01
    rep = parse_sales_report_lines(
        [
            {
                "rrdId": 1,
                "rrDate": "2026-12-01T00:00:00+03:00",
                "docTypeName": "Продажа",
                "quantity": 1,
                "retailPriceWithDisc": 1000,
                "forPay": 800,
            }
        ],
        "r1",
        "wb-1",
    )
    assert rep[0]["day"] == date(2026, 12, 1)

    # Naive WB Moscow lastChangeDate round-trips through _format_date_from without +3h jump
    sales = parse_sales(
        [
            {
                "saleID": "S1",
                "srid": "s1",
                "date": "2026-12-01T10:00:00",
                "lastChangeDate": "2026-12-01T12:00:00",
                "nmId": 100,
                "priceWithDisc": 500,
                "forPay": 400,
            }
        ],
        "r1",
        "wb-1",
    )
    assert sales[0]["last_change_ts"] == datetime(2026, 12, 1, 9, 0, 0)
    orders = parse_orders(
        [
            {
                "srid": "o1",
                "date": "2026-12-01T10:00:00",
                "lastChangeDate": "2026-12-01T12:00:00",
                "nmId": 100,
                "priceWithDisc": 500,
            }
        ],
        "r1",
        "wb-1",
    )
    assert orders[0]["last_change_ts"] == datetime(2026, 12, 1, 9, 0, 0)
    parsed_ts = parse_wb_moscow_ts("2026-12-01T12:00:00")
    assert parsed_ts is not None
    wb = WbApiClient.__new__(WbApiClient)
    assert wb._format_date_from(sales[0]["last_change_ts"], flag=0) == "2026-12-01T12:00:00"
