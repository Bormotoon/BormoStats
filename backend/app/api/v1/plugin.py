"""Browser plugin API endpoints."""

from __future__ import annotations

from app.api.errors import API_ERROR_RESPONSES
from app.core.auth import ViewerAuth
from app.core.deps import ChClientDependency
from app.services.tenancy import account_scope_sql
from fastapi import APIRouter, HTTPException, Path

from collectors.competitor.price_signals import evaluate_fake_discount

router = APIRouter(prefix="/plugin", tags=["plugin"], responses=API_ERROR_RESPONSES)


def _is_product_authorized_for_org(
    client: ChClientDependency,
    *,
    organization_id: str,
    marketplace: str,
    product_id: int,
) -> bool:
    """Return True if the product is owned or tracked by ``organization_id``."""
    scope = account_scope_sql("oid")
    pid_str = str(product_id)
    params = {
        "oid": organization_id,
        "marketplace": marketplace,
        "product_id": product_id,
        "pid_str": pid_str,
    }
    owned = client.query(
        "SELECT 1 FROM ("
        "  SELECT 1 AS ok FROM dim_product FINAL"
        "  WHERE marketplace = {marketplace:String} AND product_id = {pid_str:String}"
        f"  AND {scope}"
        "  LIMIT 1"
        "  UNION ALL"
        "  SELECT 1 AS ok FROM raw_competitor_price_tracker FINAL"
        "  WHERE marketplace = {marketplace:String}"
        "    AND (competitor_product_id = {pid_str:String}"
        "         OR tracked_product_id = {pid_str:String})"
        f"    AND {scope}"
        "  LIMIT 1"
        "  UNION ALL"
        "  SELECT 1 AS ok FROM raw_serp_positions FINAL"
        "  WHERE marketplace = {marketplace:String}"
        "    AND product_id = {product_id:UInt64}"
        f"    AND {scope}"
        "  LIMIT 1"
        ") LIMIT 1",
        parameters=params,
    )
    return bool(owned.result_rows)


@router.get("/product/{marketplace}/{product_id}")
def product_overlay(
    client: ChClientDependency,
    auth: ViewerAuth,
    marketplace: str = Path(pattern=r"^(wb|ozon|ym)$"),
    product_id: int = Path(ge=1),
) -> dict[str, object]:
    """Return competitor product data for browser plugin overlay."""
    if not _is_product_authorized_for_org(
        client,
        organization_id=auth.organization_id,
        marketplace=marketplace,
        product_id=product_id,
    ):
        raise HTTPException(status_code=404, detail="product_not_tracked")

    product = client.query(
        "SELECT name, brand, category_name, supplier_name, rating, review_count"
        " FROM raw_competitor_products FINAL"
        " WHERE marketplace = {marketplace:String} AND product_id = {product_id:UInt64}",
        parameters={"marketplace": marketplace, "product_id": product_id},
    )
    if not product.result_rows:
        raise HTTPException(status_code=404, detail="product_not_tracked")

    row = product.result_rows[0]
    name, brand, category, supplier, rating, reviews = row

    prices = client.query(
        "SELECT price_rub, price_old_rub, sale_percent, in_stock, snapshot_ts,"
        " price_wallet_rub, price_wallet_kind, source_tier"
        " FROM raw_competitor_prices FINAL"
        " WHERE marketplace = {marketplace:String} AND product_id = {product_id:UInt64}"
        " ORDER BY snapshot_ts DESC LIMIT 30",
        parameters={"marketplace": marketplace, "product_id": product_id},
    )

    price_history = [
        {
            "price_rub": float(r[0]),
            "price_old_rub": float(r[1]),
            "sale_percent": r[2],
            "in_stock": r[3],
            "snapshot_ts": str(r[4]),
            "price_wallet_rub": float(r[5]) if len(r) > 5 and r[5] is not None else None,
            "price_wallet_kind": str(r[6]) if len(r) > 6 and r[6] is not None else "",
            "source_tier": str(r[7]) if len(r) > 7 and r[7] is not None else "public_http",
        }
        for r in prices.result_rows
    ]

    fake_discount = None
    if price_history:
        latest = price_history[0]
        fake_discount = evaluate_fake_discount(
            current_price_rub=float(latest["price_rub"]),
            claimed_old_price_rub=float(latest["price_old_rub"]) or None,
            historical_prices_rub=[float(p["price_rub"]) for p in price_history],
        ).to_dict()

    positions = client.query(
        "SELECT query, position, price_rub, snapshot_ts"
        " FROM raw_competitor_search FINAL"
        " WHERE marketplace = {marketplace:String} AND product_id = {product_id:UInt64}"
        " ORDER BY snapshot_ts DESC LIMIT 20",
        parameters={"marketplace": marketplace, "product_id": product_id},
    )

    search_positions = [
        {
            "query": r[0],
            "position": r[1],
            "price_rub": float(r[2]),
            "snapshot_ts": str(r[3]),
        }
        for r in positions.result_rows
    ]

    return {
        "product_id": product_id,
        "marketplace": marketplace,
        "name": name,
        "brand": brand,
        "category_name": category,
        "supplier_name": supplier,
        "rating": float(rating or 0),
        "review_count": reviews or 0,
        "price_history": price_history[:10],
        "fake_discount": fake_discount,
        "search_positions": search_positions,
    }
