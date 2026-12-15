WITH scoped AS (
  SELECT day, marketplace, account_id, product_id, warehouse_id, stock_end
  FROM mrt_stock_daily FINAL
  WHERE day <= %(as_of)s
    AND (%(marketplace)s = '' OR marketplace = %(marketplace)s)
    AND (%(account_id)s = '' OR account_id = %(account_id)s)
    AND (marketplace, account_id) IN (
      SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
    )
),
names AS (
  SELECT
    marketplace, account_id, product_id,
    anyLast(title) AS name, anyLast(offer_id) AS article, anyLast(image_url) AS image
  FROM dim_product FINAL
  WHERE title IS NOT NULL
  GROUP BY marketplace, account_id, product_id
),
costs AS (
  SELECT marketplace, account_id, product_id, any(cost_price_rub) AS cost_price_rub
  FROM v_offer_cost
  GROUP BY marketplace, account_id, product_id
),
legacy_costs AS (
  SELECT marketplace, toString(product_id) AS product_id, any(cost_price_rub) AS cost_price_rub
  FROM dim_product_cost FINAL
  WHERE %(organization_id)s = 'default'
  GROUP BY marketplace, product_id
),
warehouses AS (
  SELECT
    marketplace,
    account_id,
    warehouse_id,
    argMax(warehouse_name, (warehouse_name != '', priority)) AS warehouse_name,
    argMax(fulfillment_model, (fulfillment_model != '', priority)) AS fulfillment_model
  FROM (
    SELECT 'ozon' AS marketplace, account_id, warehouse_id,
      name AS warehouse_name, upperUTF8(fulfillment_model) AS fulfillment_model,
      toUInt8(1) AS priority
    FROM raw_ozon_warehouses FINAL
    UNION ALL
    SELECT 'ozon' AS marketplace, account_id, warehouse_id,
      argMax(JSONExtractString(payload, 1, 'warehouse_name'), snapshot_ts) AS warehouse_name,
      argMax(upperUTF8(fulfillment_model), snapshot_ts) AS fulfillment_model,
      toUInt8(0) AS priority
    FROM raw_ozon_stocks FINAL
    WHERE snapshot_ts >= now() - INTERVAL 7 DAY AND warehouse_id IS NOT NULL
    GROUP BY account_id, warehouse_id
    UNION ALL
    SELECT 'wb' AS marketplace, account_id, warehouse_id,
      name AS warehouse_name, upperUTF8(fulfillment_model) AS fulfillment_model,
      toUInt8(1) AS priority
    FROM raw_wb_warehouses FINAL
    UNION ALL
    SELECT 'wb' AS marketplace, account_id, toInt64(warehouse_id) AS warehouse_id,
      argMax(JSONExtractString(payload, 1, 'warehouseName'), snapshot_ts) AS warehouse_name,
      argMax(upperUTF8(fulfillment_model), snapshot_ts) AS fulfillment_model,
      toUInt8(0) AS priority
    FROM raw_wb_stocks FINAL
    WHERE snapshot_ts >= now() - INTERVAL 7 DAY AND warehouse_id IS NOT NULL
    GROUP BY account_id, warehouse_id
    UNION ALL
    SELECT 'ym' AS marketplace, account_id, warehouse_id,
      argMax(warehouse_name, snapshot_ts) AS warehouse_name,
      '' AS fulfillment_model,
      toUInt8(0) AS priority
    FROM raw_ym_stocks FINAL
    WHERE snapshot_ts >= now() - INTERVAL 7 DAY
    GROUP BY account_id, warehouse_id
  )
  GROUP BY marketplace, account_id, warehouse_id
),
stock_models AS (
  SELECT
    day,
    marketplace,
    account_id,
    product_id,
    ifNull(warehouse_id, -1) AS warehouse_key,
    argMax(upperUTF8(fulfillment_model), snapshot_ts) AS eff_fulfillment_model
  FROM stg_stocks FINAL
  WHERE day <= %(as_of)s
    AND (%(marketplace)s = '' OR marketplace = %(marketplace)s)
    AND (%(account_id)s = '' OR account_id = %(account_id)s)
    AND fulfillment_model != ''
  GROUP BY day, marketplace, account_id, product_id, warehouse_key
),
ym_campaigns AS (
  SELECT account_id, any(upperUTF8(campaign_type)) AS campaign_type
  FROM raw_ym_campaigns FINAL
  GROUP BY account_id
),
latest AS (
  SELECT marketplace, account_id, max(day) AS current_day
  FROM scoped
  GROUP BY marketplace, account_id
),
sales_14d AS (
  SELECT
    marketplace,
    account_id,
    product_id,
    sum(qty) / 14.0 AS avg_daily_sales_14d
  FROM mrt_sales_daily FINAL
  WHERE day >= toDate(%(as_of)s) - 14 AND day < toDate(%(as_of)s)
    AND (%(marketplace)s = '' OR marketplace = %(marketplace)s)
    AND (%(account_id)s = '' OR account_id = %(account_id)s)
    AND (marketplace, account_id) IN (
      SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
    )
  GROUP BY marketplace, account_id, product_id
),
product_totals AS (
  SELECT
    s.marketplace,
    s.account_id,
    s.product_id,
    sum(s.stock_end) AS total_product_stock
  FROM scoped AS s
  INNER JOIN latest AS l
    ON s.marketplace = l.marketplace
    AND s.account_id = l.account_id
    AND s.day = l.current_day
  GROUP BY s.marketplace, s.account_id, s.product_id
),
offer_erp AS (
  SELECT
    offer_id,
    any(erp_available_qty) AS erp_available_qty,
    any(erp_intransit_qty) AS erp_intransit_qty,
    any(assortment_id) AS assortment_id
  FROM dim_offer_cost FINAL
  WHERE organization_id = %(organization_id)s
  GROUP BY offer_id
)
SELECT
  s.day AS day,
  s.marketplace AS marketplace,
  s.account_id AS account_id,
  s.product_id AS product_id,
  s.warehouse_id AS warehouse_id,
  multiIf(
    any(w.warehouse_name) != '', any(w.warehouse_name),
    s.warehouse_id IS NULL AND s.marketplace = 'wb', 'Склад WB',
    s.warehouse_id IS NULL AND s.marketplace = 'ym', 'Склад Я.Маркет',
    s.warehouse_id IS NULL, '',
    toString(s.warehouse_id)
  ) AS warehouse_name,
  any(n.name) AS title,
  any(n.article) AS offer_id,
  any(n.image) AS image_url,
  sum(s.stock_end) AS stock_end,
  round(coalesce(any(s14.avg_daily_sales_14d), 0), 2) AS avg_daily_sales_14d,
  if(
    coalesce(any(s14.avg_daily_sales_14d), 0) > 0,
    round(coalesce(any(pt.total_product_stock), sum(s.stock_end)) / any(s14.avg_daily_sales_14d), 1),
    CAST(NULL, 'Nullable(Float64)')
  ) AS days_until_stockout,
  if(
    coalesce(any(s14.avg_daily_sales_14d), 0) > 0
      AND coalesce(any(pt.total_product_stock), sum(s.stock_end)) < any(s14.avg_daily_sales_14d) * 21,
    toUInt32(
      greatest(
        ceil(
          greatest(
            any(s14.avg_daily_sales_14d) * 30 - coalesce(any(pt.total_product_stock), sum(s.stock_end)),
            0
          ) * if(
            coalesce(any(pt.total_product_stock), 0) > 0,
            sum(s.stock_end) / any(pt.total_product_stock),
            1.0
          )
        ),
        0
      )
    ),
    toUInt32(0)
  ) AS reorder_qty,
  if(%(include_costs)s = 1 AND any(c.cost_price_rub) > 0, any(c.cost_price_rub),
     if(%(include_costs)s = 1 AND any(lc.cost_price_rub) > 0, any(lc.cost_price_rub), NULL)) AS cost_price_rub,
  if(%(include_costs)s = 1 AND cost_price_rub IS NOT NULL, round(sum(s.stock_end) * cost_price_rub, 2), NULL) AS stock_value_rub,
  any(oe.erp_available_qty) AS erp_available_qty,
  any(oe.erp_intransit_qty) AS erp_intransit_qty,
  any(oe.assortment_id) AS assortment_id,
  multiIf(
    any(sm.eff_fulfillment_model) != '', any(sm.eff_fulfillment_model),
    any(w.fulfillment_model) != '', any(w.fulfillment_model),
    s.marketplace = 'wb', 'FBW',
    s.marketplace = 'ozon' AND s.warehouse_id IS NULL, 'FBS',
    s.marketplace = 'ozon', 'FBO',
    s.marketplace = 'ym', coalesce(nullIf(any(ymc.campaign_type), ''), 'FBY'),
    ''
  ) AS fulfillment_model
FROM scoped AS s
INNER JOIN latest AS l
  ON s.marketplace = l.marketplace
  AND s.account_id = l.account_id
  AND s.day = l.current_day
LEFT JOIN names AS n
  ON s.marketplace = n.marketplace
  AND s.account_id = n.account_id
  AND s.product_id = n.product_id
LEFT JOIN costs AS c
  ON s.marketplace = c.marketplace
  AND s.account_id = c.account_id
  AND s.product_id = c.product_id
LEFT JOIN legacy_costs AS lc
  ON s.marketplace = lc.marketplace
  AND s.product_id = lc.product_id
LEFT JOIN warehouses AS w
  ON s.marketplace = w.marketplace
  AND s.account_id = w.account_id
  AND ifNull(s.warehouse_id, -1) = w.warehouse_id
LEFT JOIN stock_models AS sm
  ON s.day = sm.day
  AND s.marketplace = sm.marketplace
  AND s.account_id = sm.account_id
  AND s.product_id = sm.product_id
  AND ifNull(s.warehouse_id, -1) = sm.warehouse_key
LEFT JOIN ym_campaigns AS ymc
  ON s.marketplace = 'ym'
  AND s.account_id = ymc.account_id
LEFT JOIN sales_14d AS s14
  ON s.marketplace = s14.marketplace
  AND s.account_id = s14.account_id
  AND s.product_id = s14.product_id
LEFT JOIN product_totals AS pt
  ON s.marketplace = pt.marketplace
  AND s.account_id = pt.account_id
  AND s.product_id = pt.product_id
LEFT JOIN offer_erp AS oe
  ON n.article = oe.offer_id
GROUP BY s.day, s.marketplace, s.account_id, s.product_id, s.warehouse_id
HAVING (
  %(fulfillment_model)s = ''
  OR (%(fulfillment_model)s = 'fbo' AND fulfillment_model IN ('FBO', 'FBW', 'FBY'))
  OR (%(fulfillment_model)s = 'fbs' AND fulfillment_model IN ('FBS'))
  OR (%(fulfillment_model)s = 'dbs' AND fulfillment_model IN ('DBS', 'RFBS', 'DBW', 'EXPRESS', 'PICKUP', 'EDBS'))
)
ORDER BY stock_end ASC, s.marketplace, s.product_id
LIMIT %(limit)s
OFFSET %(offset)s
