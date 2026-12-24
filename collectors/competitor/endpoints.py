"""Public marketplace API endpoints for competitor data.

Aligned with Vladimir-Human/ru-marketplace-mcp (MIT License) live-verified endpoints.
"""

from __future__ import annotations

# WB card detail v4: returns name, brand, sizes[].price.{basic,product,total}, stocks, rating
# https://card.wb.ru/cards/v4/detail?appType=1&curr=rub&dest=-1257786&locale=ru&spp=30&nm=<id1>;<id2>
WB_CARD_DETAIL_PATH = "/cards/v4/detail"

# WB search v9: returns search results with prices and positions
# https://search.wb.ru/exactmatch/ru/common/v9/search?query=<q>&page=<n>&dest=-1257786
WB_SEARCH_PATH = "/exactmatch/ru/common/v9/search"

# WB product card base URL (no trailing slash)
WB_PUBLIC_BASE_URL = "https://card.wb.ru"

# WB search base URL
WB_SEARCH_BASE_URL = "https://search.wb.ru"

# Moscow destination parameter (required: without dest WB returns empty stocks/wrong prices)
WB_DEST = "-1257786"

# Locale parameter
WB_LOCALE = "ru"

# Max nm_ids per card detail request
WB_CARD_BATCH_SIZE = 100

# Max search results pages to scrape per keyword
WB_SEARCH_MAX_PAGES = 5
