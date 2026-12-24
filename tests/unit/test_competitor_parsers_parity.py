"""Full parity tests for WB, Ozon, and Yandex Market competitor parsers."""

from __future__ import annotations

import json

import pytest

from collectors.competitor.errors import CompetitorErrorCode, CompetitorFetchError
from collectors.competitor.ozon_parser import parse_ozon_product_cards, parse_ozon_reviews
from collectors.competitor.parsers import (
    basket_for_sku,
    decode_mojibake,
    parse_wb_product_cards,
    parse_wb_search_results,
)
from collectors.competitor.ym import YmParseStatus, parse_ym_page_with_status


def test_wb_parser_separates_regular_and_wallet_price_and_routes_basket() -> None:
    assert basket_for_sku(14300000) == "basket-01.wbbasket.ru"
    assert basket_for_sku(1241789136) == "basket-44.wbbasket.ru"
    assert decode_mojibake("Привет".encode().decode("latin-1")) == "Привет"

    cards = [
        {
            "id": 12345678,
            "name": "Чехол",
            "brand": "TestBrand",
            "subjectId": 55,
            "supplierId": 999,
            "supplier": "TestSeller",
            "reviewRating": 4.8,
            "feedbacks": 120,
            "sizes": [
                {
                    "price": {
                        "basic": 150000,  # 1500.00 RUB
                        "product": 100000,  # 1000.00 RUB regular
                        "total": 94000,  # 940.00 RUB WB Wallet
                    },
                    "stocks": [{"qty": 5}, {"qty": 3}],
                }
            ],
        }
    ]
    products, prices = parse_wb_product_cards(cards, "run-wb", source_tier="public_http")
    assert len(products) == 1
    assert products[0]["marketplace"] == "wb"
    assert products[0]["supplier_name"] == "TestSeller"
    assert len(prices) == 1
    assert prices[0]["price_rub"] == 1000.0
    assert prices[0]["price_wallet_rub"] == 940.0
    assert prices[0]["price_wallet_kind"] == "wb_wallet"
    assert prices[0]["price_old_rub"] == 1500.0
    assert prices[0]["in_stock"] == 8
    assert prices[0]["source_tier"] == "public_http"

    search_rows = parse_wb_search_results(cards, "run-wb", "чехол", 1)
    assert search_rows[0]["price_rub"] == 1000.0


def test_wb_parser_strict_integrity_detects_stock_without_price() -> None:
    cards = [
        {
            "id": 42,
            "name": "Broken",
            "sizes": [{"price": None, "stocks": [{"qty": 10}]}],
        }
    ]
    with pytest.raises(CompetitorFetchError) as exc_info:
        parse_wb_product_cards(cards, "run-wb", strict_integrity=True)
    assert exc_info.value.code == CompetitorErrorCode.PARSER_DRIFT


def test_ozon_parser_separates_card_price_seller_and_review_pool() -> None:
    state = {
        "_requested_product_id": 555001,
        "widgetStates": {
            "webProductHeading-1": json.dumps(
                {"title": "Кофемашина", "brandName": "BeanCo", "id": 555001}
            ),
            "webCurrentSeller-1": json.dumps(
                {"sellerCell": {"sellerId": "777", "name": "CoffeeShop"}}
            ),
            "webPrice-1": json.dumps(
                {
                    "isAvailable": True,
                    "price": "12 990 ₽",
                    "cardPrice": "11 890 ₽",
                    "originalPrice": "16 990 ₽",
                }
            ),
            "webReviewProductScore-1": json.dumps({"totalScore": 4.9, "reviewsCount": 310}),
        },
    }
    products, prices = parse_ozon_product_cards([state], "run-ozon", source_tier="public_curl_cffi")
    assert len(products) == 1
    assert products[0]["marketplace"] == "ozon"
    assert products[0]["supplier_id"] == 777
    assert products[0]["supplier_name"] == "CoffeeShop"
    assert len(prices) == 1
    assert prices[0]["price_rub"] == 12990.0
    assert prices[0]["price_wallet_rub"] == 11890.0
    assert prices[0]["price_wallet_kind"] == "ozon_card"
    assert prices[0]["price_old_rub"] == 16990.0
    assert prices[0]["source_tier"] == "public_curl_cffi"

    raw_reviews = [
        {
            "itemId": 555001,
            "author": {"firstName": "Иван"},  # Must NEVER leak into output
            "content": {"score": 5, "comment": "Отлично варит"},
            "publishedAt": 1700000000,
        },
        {
            "itemId": 999888,
            "content": {"score": 2, "comment": "Другой товар в пуле"},
            "publishedAt": 1700000500,
        },
    ]
    parsed_reviews = parse_ozon_reviews(raw_reviews, requested_item_id=555001)
    assert parsed_reviews["own_reviews_count"] == 1
    assert parsed_reviews["pool_variants"] == {999888: 1}
    assert "author" not in parsed_reviews["own_reviews"][0]


def test_ym_ssr_parser_extracts_yandex_pay_and_empty_shell() -> None:
    patch1 = json.dumps(
        {
            "collections": {
                "product": {
                    "100500": {"id": 100500, "titles": {"raw": "Наушники"}, "vendorId": 10}
                },
                "vendor": {"10": {"name": "SoundLab"}},
                "shop": {"20": {"name": "TechStore"}},
                "offer": {
                    "o1": {
                        "marketSku": "100500",
                        "productId": "100500",
                        "shopId": 20,
                        "prices": {"value": "7 990", "discount": {"oldMin": "9 990"}},
                        "greenPrice": {"price": "7 290"},
                        "isAvailable": True,
                    }
                },
            }
        }
    )
    # Second patch with empty title must NOT clobber first patch
    patch2 = json.dumps({"collections": {"product": {"100500": {"titles": {}}}}})
    html = (
        f'<html><noframes data-apiary="patch">{patch1}</noframes>'
        f'<noframes data-apiary="patch">{patch2}</noframes></html>'
    )

    status, products, prices, positions = parse_ym_page_with_status(
        html, "run-ym", query="наушники", source_tier="public_http"
    )
    assert status == YmParseStatus.OK
    assert products[0]["marketplace"] == "ym"
    assert products[0]["name"] == "Наушники"
    assert products[0]["brand"] == "SoundLab"
    assert products[0]["supplier_name"] == "TechStore"
    assert prices[0]["price_rub"] == 7990.0
    assert prices[0]["price_wallet_rub"] == 7290.0
    assert prices[0]["price_wallet_kind"] == "yandex_pay"
    assert prices[0]["price_old_rub"] == 9990.0
    assert positions[0]["position"] == 1

    # Hollow product shell must raise EMPTY_PRODUCT_SHELL, not PARSER_DRIFT
    shell_html = (
        '<noframes data-apiary="patch">{"pageId": "market:product", "collections": {}}</noframes>'
    )
    with pytest.raises(CompetitorFetchError) as exc_info:
        parse_ym_page_with_status(shell_html, "run-ym")
    assert exc_info.value.code == CompetitorErrorCode.EMPTY_PRODUCT_SHELL

    # Live YM SERP OK_ZONE format with dict-shaped rating and additionalPrices
    zone_payload = json.dumps(
        {
            "oskuId": 777123,
            "title": "Термокружка",
            "price": 1500,
            "additionalPrices": [
                {"type": "withDiscount", "price": 1200},
                {"type": "yaBank", "price": 1100},
            ],
            "rating": {"value": 4.85, "count": 42},
        }
    ).replace('"', "&quot;")
    zone_html = f'<div data-zone-name="productSnippet" data-zone-data="{zone_payload}"></div>'
    z_status, z_prods, z_prices, z_pos = parse_ym_page_with_status(
        zone_html, "run-ym", query="термокружка"
    )
    assert z_status == YmParseStatus.OK_ZONE
    assert z_prods[0]["rating"] == 4.85
    assert z_prods[0]["review_count"] == 42
    assert z_prices[0]["price_rub"] == 1200.0
    assert z_prices[0]["price_wallet_rub"] == 1100.0
    assert z_prices[0]["price_wallet_kind"] == "yandex_pay"
    assert z_prices[0]["price_old_rub"] == 1500.0
    assert z_pos[0]["position"] == 1


def test_mixed_mode_price_row_schema_parity() -> None:
    """All three marketplaces emit the exact same price row contract."""
    _, wb_prices = parse_wb_product_cards(
        [{"id": 1, "sizes": [{"price": {"product": 50000, "total": 45000}}]}], "r"
    )
    _, oz_prices = parse_ozon_product_cards(
        [
            {
                "_requested_product_id": 2,
                "widgetStates": {
                    "webPrice-1": json.dumps({"price": "500 ₽", "cardPrice": "450 ₽"})
                },
            }
        ],
        "r",
    )
    ym_patch = json.dumps(
        {
            "collections": {
                "offer": {
                    "1": {
                        "marketSku": "3",
                        "prices": {"value": "500"},
                        "greenPrice": {"price": "450"},
                    }
                }
            }
        }
    )
    _, _, ym_prices, _ = parse_ym_page_with_status(
        f'<noframes data-apiary="patch">{ym_patch}</noframes>',
        "r",
    )

    expected_keys = {
        "run_id",
        "marketplace",
        "product_id",
        "price_rub",
        "price_wallet_rub",
        "price_wallet_kind",
        "price_old_rub",
        "sale_percent",
        "in_stock",
        "source_tier",
        "snapshot_ts",
        "payload",
    }
    for row, expected_kind in (
        (wb_prices[0], "wb_wallet"),
        (oz_prices[0], "ozon_card"),
        (ym_prices[0], "yandex_pay"),
    ):
        assert set(row.keys()) == expected_keys
        assert row["price_wallet_kind"] == expected_kind
        assert row["price_rub"] == 500.0
        assert row["price_wallet_rub"] == 450.0
