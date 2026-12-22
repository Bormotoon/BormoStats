-- Per Moscow day and product, net of returns (stg_sales holds returns with a negative qty):
--   revenue_rub     sales minus returns at the seller's price
--   payout_rub      amount due before logistics, sales minus return reversals
--   total_cost_rub  cost price x units kept by buyers (a returned unit goes back to stock);
--                   the cost uses historical dim_offer_cost_history (ASOF by day >= effective_day),
--                   else v_offer_cost, else dim_product_cost
--   profit_rub      payout_rub - total_cost_rub (logistics, storage and ads are P&L items)
--   margin_pct      profit_rub / revenue_rub
--   quantity        units sold; return_qty units returned (both positive)
INSERT INTO mrt_profit_daily
SELECT
    s.day,
    s.marketplace,
    s.account_id,
    s.product_id,
    s.fulfillment_model,
    any(s.nm_id) AS nm_id,
    any(s.ozon_product_id) AS ozon_product_id,
    coalesce(anyLast(p.name), '') AS product_name,
    sum(s.price_gross * s.qty) AS revenue_rub,
    sum(ifNull(s.payout, 0)) AS payout_rub,
    if(
        anyLast(ch.cost_price_rub) > 0,
        anyLast(ch.cost_price_rub),
        if(
            anyLast(oc.cost_price_rub) > 0,
            anyLast(oc.cost_price_rub),
            if(
                anyLast(da.organization_id) = 'default',
                coalesce(anyLast(c.cost_price_rub), 0),
                0
            )
        )
    ) AS cost_price_rub,
    sum(s.qty * if(
        ifNull(ch.cost_price_rub, 0) > 0,
        ch.cost_price_rub,
        if(
            ifNull(oc.cost_price_rub, 0) > 0,
            oc.cost_price_rub,
            if(da.organization_id = 'default', coalesce(c.cost_price_rub, 0), 0)
        )
    )) AS total_cost_rub,
    payout_rub - total_cost_rub AS profit_rub,
    if(revenue_rub > 0, profit_rub / revenue_rub * 100, 0) AS margin_pct,
    toUInt32(greatest(sumIf(s.qty, s.is_return = 0), 0)) AS quantity,
    toUInt32(greatest(-sumIf(s.qty, s.is_return = 1), 0)) AS return_qty,
    now() AS updated_at
FROM stg_sales AS s FINAL
LEFT JOIN dim_account AS da FINAL
    ON s.marketplace = da.marketplace
    AND s.account_id = da.account_id
LEFT JOIN dim_product_cost AS c FINAL
    ON s.marketplace = c.marketplace
    AND s.product_id = toString(c.product_id)
LEFT JOIN v_offer_cost AS oc
    ON s.marketplace = oc.marketplace
    AND s.account_id = oc.account_id
    AND s.product_id = oc.product_id
LEFT JOIN (
    SELECT marketplace, account_id, product_id, anyLast(title) AS name, anyLast(offer_id) AS offer_id
    FROM dim_product FINAL
    WHERE title IS NOT NULL
    GROUP BY marketplace, account_id, product_id
) AS p
    ON s.marketplace = p.marketplace
    AND s.account_id = p.account_id
    AND s.product_id = p.product_id
ASOF LEFT JOIN (
    SELECT organization_id, offer_id, effective_day, cost_price_rub
    FROM dim_offer_cost_history FINAL
) AS ch
    ON da.organization_id = ch.organization_id
    AND coalesce(nullIf(s.offer_id, ''), p.offer_id) = ch.offer_id
    AND s.day >= ch.effective_day
WHERE s.day >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY s.day, s.marketplace, s.account_id, s.product_id, s.fulfillment_model
