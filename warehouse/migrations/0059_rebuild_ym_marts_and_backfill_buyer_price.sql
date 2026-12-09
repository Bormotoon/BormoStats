-- Automatically backfill stg_sales.buyer_price and rebuild mrt_price_current,
-- stg_sales (YM), and mrt_sales_daily from existing raw tables on upgrade.

ALTER TABLE stg_sales
  UPDATE buyer_price = coalesce(
    nullIf(JSONExtractFloat(meta_json, 'item', 'buyerPrice'), 0),
    nullIf(JSONExtractFloat(meta_json, 'raw', 'item', 'buyerPrice'), 0),
    nullIf(
      arraySum(
        pr -> if(
          upperUTF8(JSONExtractString(pr, 'type')) = 'BUYER',
          if(
            JSONExtract(pr, 'costPerItem', 'Nullable(Float64)') IS NOT NULL,
            JSONExtractFloat(pr, 'costPerItem'),
            JSONExtractFloat(pr, 'total') / greatest(abs(qty), 1)
          ),
          0
        ),
        if(
          JSONLength(meta_json, 'item', 'prices') > 0,
          JSONExtractArrayRaw(meta_json, 'item', 'prices'),
          JSONExtractArrayRaw(meta_json, 'raw', 'item', 'prices')
        )
      ),
      0
    )
  )
  WHERE marketplace = 'ym' AND buyer_price IS NULL
  SETTINGS mutations_sync = 2;

ALTER TABLE stg_sales
  UPDATE buyer_price = nullIf(abs(JSONExtractFloat(meta_json, 'finishedPrice')), 0)
  WHERE marketplace = 'wb' AND buyer_price IS NULL
  SETTINGS mutations_sync = 2;

ALTER TABLE stg_sales
  UPDATE buyer_price = nullIf(abs(toFloat64OrZero(JSONExtractString(meta_json, 'commission', 'sale_price', 'amount'))), 0)
  WHERE marketplace = 'ozon' AND buyer_price IS NULL
  SETTINGS mutations_sync = 2;

-- Current price breakdown per product card (marketplace x account x supplier article), rebuilt
-- whole on every run; rows of an earlier build are deleted after the insert (see marts.py).
--
-- Seller side comes from the latest catalogue snapshot in the history store:
--   WB    price.sizes[1].price (list price), price.discount (percent), sizes[1].discountedPrice
--   Ozon  price.price.old_price (list price, 0 = none), price.price.price, commissions, acquiring
-- The marketplace's own discount (WB SPP and wallet, Ozon co-financed discounts and points) is
-- not in the price APIs, so it is measured on recent sales, as a median per product:
--   WB    1 - finishedPrice / priceWithDisc over orders (raw_wb_orders), not cancelled
--   Ozon  1 - sale_price / seller_price over sale accruals (raw_ozon_finance_ops)
-- The last 7 (WB) / 14 (Ozon) days are used when they hold 3+ sales, else 30 / 60 days. On WB
-- a product with fewer than 3 orders gets the account's median (mp_discount_scope = 'account',
-- an estimate), since WB's SPP is much the same across a seller's cards. Ozon's discount is
-- left empty for a product without its own sales: it is mostly Ozon's "баллы за скидки", which
-- Ozon gives per card (from 0 to ~55% on one account; new cards get next to none), so the
-- account's median says nothing about such a card. mp_discount_samples counts the sales behind
-- the value (the account's for an account median).
--
-- Fees per unit at the current seller price:
--   commission_pct  WB: (commission + acquiring) / sales of the product over 60 days of the
--                   realization report (account-wide when the product has no sales);
--                   Ozon: the current tariff of the card for the account's scheme (FBO/FBS)
--   acquiring_rub   Ozon: the card's acquiring in roubles; WB: in commission_pct
--   logistics_rub   delivery and reverse logistics per sold unit over 60 days (account-wide
--                   fallback; Ozon falls back to the card's tariff)
-- price_index_color is Ozon's price index of the card (SUPER/GREEN/YELLOW/RED/WITHOUT_INDEX).
-- margin_rub = seller_price - fees - cost; break-even is the seller price with zero margin.
-- Cost price: dim_offer_cost by supplier article, else the legacy dim_product_cost.
INSERT INTO mrt_price_current
(
  marketplace, account_id, offer_id, product_id, ozon_product_id, title, image_url,
  list_price, seller_discount_pct, seller_price,
  mp_discount_pct, mp_discount_scope, mp_discount_samples, buyer_price,
  commission_pct, commission_rub, acquiring_rub, logistics_rub, fees_rub,
  cost_price, margin_rub, margin_pct, breakeven_price,
  min_price, auto_actions_enabled, price_index_color, price_seen_at, built_at,
  ym_costs_ready, ym_fee_source
)
WITH
  now() AS build_ts,
  heads AS
  (
    SELECT r.marketplace AS marketplace, r.account_id AS account_id, o.body AS body
    FROM hist_refs AS r FINAL
    INNER JOIN hist_objects AS o FINAL ON o.object_hash = r.head_object
    WHERE r.repo = 'product' AND r.is_deleted = 0
  ),
  seen AS
  (
    SELECT
      maxIf(finished_at, task_name = 'tasks.history.wb_catalog_snapshot') AS wb_seen,
  maxIf(finished_at, task_name = 'tasks.history.ozon_catalog_snapshot') AS ozon_seen,
      maxIf(finished_at, task_name = 'tasks.history.ym_catalog_snapshot') AS ym_seen
    FROM sys_task_runs
    WHERE status = 'success'
      AND task_name IN ('tasks.history.wb_catalog_snapshot', 'tasks.history.ozon_catalog_snapshot',
                        'tasks.history.ym_catalog_snapshot')
  ),
  wb_cards AS
  (
    SELECT
      account_id,
      toString(JSONExtractUInt(body, 'card', 'nmID')) AS product_id,
      JSONExtractString(body, 'card', 'vendorCode') AS offer_id,
      JSONExtractFloat(body, 'price', 'sizes', 1, 'price') AS list_price,
      JSONExtractFloat(body, 'price', 'discount') AS seller_discount_pct,
      JSONExtractFloat(body, 'price', 'sizes', 1, 'discountedPrice') AS seller_price
    FROM heads
    WHERE marketplace = 'wb' AND JSONLength(body, 'price', 'sizes') > 0
  ),
  wb_orders AS
  (
    SELECT
      account_id,
      toString(nm_id) AS product_id,
      event_ts >= now() - toIntervalDay(7) AS recent,
      (1 - JSONExtractFloat(payload, 'finishedPrice') / JSONExtractFloat(payload, 'priceWithDisc'))
        * 100 AS discount_pct
    FROM raw_wb_orders FINAL
    WHERE event_ts >= now() - toIntervalDay(30)
      AND NOT JSONExtractBool(payload, 'isCancel')
      AND JSONExtractFloat(payload, 'priceWithDisc') > 0
      AND JSONExtractFloat(payload, 'finishedPrice') > 0
  ),
  wb_discount AS
  (
    SELECT
      account_id,
      product_id,
      if(countIf(recent) >= 3, countIf(recent), count()) AS samples,
      if(countIf(recent) >= 3, quantileExactIf(0.5)(discount_pct, recent),
        quantileExact(0.5)(discount_pct)) AS discount_pct
    FROM wb_orders
    GROUP BY account_id, product_id
  ),
  wb_discount_account AS
  (
    SELECT
      account_id,
      if(countIf(recent) >= 10, countIf(recent), count()) AS samples,
      if(countIf(recent) >= 10, quantileExactIf(0.5)(discount_pct, recent),
        quantileExact(0.5)(discount_pct)) AS discount_pct
    FROM wb_orders
    GROUP BY account_id
  ),
  wb_report AS
  (
    SELECT
      account_id,
      toString(nm_id) AS product_id,
      sumIf(sales, sales > 0) AS sales_sum,
      -sum(commission) - sum(acquiring) AS commission_sum,
      -sum(logistics) - sum(reverse_logistics) AS logistics_sum,
      sumIf(quantity, doc_type = 'Продажа' AND sales > 0) AS units
    FROM raw_wb_sales_report FINAL
    WHERE day >= today() - 60 AND nm_id > 0
    GROUP BY account_id, nm_id
  ),
  wb_report_account AS
  (
    SELECT
      account_id,
      sum(sales_sum) AS sales_sum,
      sum(commission_sum) AS commission_sum,
      sum(logistics_sum) AS logistics_sum,
      sum(units) AS units
    FROM wb_report
    GROUP BY account_id
  ),
  ozon_cards AS
  (
    SELECT
      account_id,
      toString(JSONExtractUInt(body, 'info', 'sku')) AS product_id,
      JSONExtractUInt(body, 'info', 'id') AS ozon_product_id,
      JSONExtractString(body, 'info', 'offer_id') AS offer_id,
      JSONExtractFloat(body, 'price', 'price', 'old_price') AS old_price,
      JSONExtractFloat(body, 'price', 'price', 'price') AS seller_price,
      JSONExtractFloat(body, 'price', 'price', 'min_price') AS min_price,
      JSONExtractBool(body, 'price', 'price', 'auto_action_enabled') AS auto_actions_enabled,
      replaceOne(JSONExtractString(body, 'price', 'price_indexes', 'color_index'),
        'COLOR_INDEX_', '') AS price_index_color,
      JSONExtractFloat(body, 'price', 'commissions', 'sales_percent_fbo') AS pct_fbo,
      JSONExtractFloat(body, 'price', 'commissions', 'sales_percent_fbs') AS pct_fbs,
      JSONExtractFloat(body, 'price', 'acquiring') AS acquiring_rub,
      JSONExtractFloat(body, 'price', 'commissions', 'fbo_direct_flow_trans_min_amount')
        + JSONExtractFloat(body, 'price', 'commissions', 'fbo_deliv_to_customer_amount')
        AS tariff_logistics_fbo,
      JSONExtractFloat(body, 'price', 'commissions', 'fbs_direct_flow_trans_min_amount')
        + JSONExtractFloat(body, 'price', 'commissions', 'fbs_deliv_to_customer_amount')
        AS tariff_logistics_fbs
    FROM heads
    WHERE marketplace = 'ozon' AND JSONExtractFloat(body, 'price', 'price', 'price') > 0
  ),
  ym_cards AS
  (
    SELECT p.account_id AS account_id, p.offer_id AS offer_id,
      toString(if(m.market_sku > 0, m.market_sku, p.product_id)) AS product_id,
      p.list_price AS list_price, p.seller_price AS seller_price,
      p.list_price AS discount_base, p.purchase_price AS purchase_price,
      p.commission_pct AS commission_pct, p.logistics_rub AS logistics_rub,
      p.acquiring_rub AS acquiring_rub,
      coalesce(p.buyer_price, p.cofinance_price) AS buyer_price, p.snapshot_ts AS snapshot_ts
    FROM raw_ym_prices AS p FINAL
    LEFT JOIN (
      SELECT account_id, offer_id, market_sku
      FROM raw_ym_offer_mappings FINAL
      WHERE market_sku > 0
    ) AS m ON m.account_id = p.account_id AND m.offer_id = p.offer_id
  ),
  -- Discounts use the seller and buyer prices of the same order, never today's
  -- seller price compared against a historical buyer price. When old order_stats rows
  -- lack allocated fee/acquiring/logistics columns, recover them from payload JSON.
  ym_stats_rows AS
  (
    SELECT
      s.account_id AS account_id,
      s.order_id AS order_id,
      s.offer_id AS offer_id,
      s.status AS status,
      s.qty AS qty,
      coalesce(
        nullIf(s.buyer_price, 0),
        nullIf(
          arraySum(
            p -> if(
              upperUTF8(JSONExtractString(p, 'type')) = 'BUYER',
              if(
                JSONExtract(p, 'costPerItem', 'Nullable(Float64)') IS NOT NULL,
                JSONExtractFloat(p, 'costPerItem'),
                JSONExtractFloat(p, 'total') / greatest(s.qty, 1)
              ),
              0
            ),
            JSONExtractArrayRaw(s.payload, 'item', 'prices')
          ),
          0
        ),
        nullIf(JSONExtractFloat(s.payload, 'item', 'buyerPrice'), 0),
        nullIf(o.buyer_price, 0)
      ) AS eff_buyer_price,
      if(
        o.seller_price > 0,
        o.seller_price * s.qty,
        greatest(
          if(
            coalesce(s.buyer_price, 0) > 0,
            s.buyer_price * s.qty + coalesce(s.cashback, 0) + coalesce(s.marketplace_discount, 0),
            0
          ),
          arraySum(
            p -> if(
              upperUTF8(JSONExtractString(p, 'type')) IN ('BUYER', 'MARKETPLACE', 'CASHBACK', 'SUBSIDY'),
              if(
                JSONExtract(p, 'total', 'Nullable(Float64)') IS NOT NULL,
                JSONExtractFloat(p, 'total'),
                JSONExtractFloat(p, 'costPerItem') * s.qty
              ),
              0
            ),
            JSONExtractArrayRaw(s.payload, 'item', 'prices')
          )
        )
      ) AS item_rev,
      sum(item_rev) OVER (PARTITION BY s.account_id, s.order_id) AS order_rev,
      sum(s.qty) OVER (PARTITION BY s.account_id, s.order_id) AS order_qty,
      if(order_rev > 0, item_rev / order_rev, s.qty / nullIf(order_qty, 0)) AS rev_share,
      if(
        JSONLength(s.payload, 'order', 'commissions') > 0,
        JSONExtractArrayRaw(s.payload, 'order', 'commissions'),
        JSONExtractArrayRaw(s.payload, 'commissions')
      ) AS comm_arr,
      coalesce(
        s.fee,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') = 'FEE',
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_fee,
      coalesce(
        s.acquiring,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') IN ('AGENCY', 'PAYMENT_TRANSFER'),
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_acquiring,
      coalesce(
        s.logistics,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') IN (
                'DELIVERY_TO_CUSTOMER',
                'EXPRESS_DELIVERY_TO_CUSTOMER',
                'SORTING',
                'INTAKE_SORTING',
                'CROSSREGIONAL_DELIVERY',
                'AGENCY_COMMISSION_3PL'
              ),
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_logistics
    FROM raw_ym_order_stats AS s FINAL
    LEFT JOIN raw_ym_orders AS o FINAL
      ON o.account_id = s.account_id AND o.order_id = s.order_id AND o.offer_id = s.offer_id
    WHERE s.created_at >= now() - INTERVAL 60 DAY
      AND NOT startsWith(s.status, 'CANCELLED')
  ),
  ym_stats AS
  (
    SELECT
      account_id,
      offer_id,
      countIf(eff_buyer_price IS NOT NULL AND eff_buyer_price > 0 AND item_rev > 0 AND qty > 0) AS samples,
      quantileExactIf(0.5)(
        (1 - eff_buyer_price / nullIf(item_rev / qty, 0)) * 100,
        eff_buyer_price IS NOT NULL AND eff_buyer_price > 0 AND item_rev > 0 AND qty > 0
      ) AS discount_pct,
      countIf(eff_fee IS NOT NULL AND eff_fee > 0 AND item_rev > 0 AND qty > 0) AS fee_samples,
      sumIf(eff_fee, eff_fee IS NOT NULL AND eff_fee > 0 AND item_rev > 0 AND qty > 0)
        / nullIf(sumIf(item_rev, eff_fee IS NOT NULL AND eff_fee > 0 AND item_rev > 0 AND qty > 0), 0) * 100 AS fee_pct,
      sumIf(eff_acquiring, eff_acquiring IS NOT NULL AND eff_acquiring > 0 AND qty > 0)
        / nullIf(sumIf(qty, eff_acquiring IS NOT NULL AND eff_acquiring > 0 AND qty > 0), 0) AS acquiring_unit,
      sumIf(eff_logistics, eff_logistics IS NOT NULL AND eff_logistics > 0 AND qty > 0)
        / nullIf(sumIf(qty, eff_logistics IS NOT NULL AND eff_logistics > 0 AND qty > 0), 0) AS logistics_unit
    FROM ym_stats_rows
    WHERE status = 'DELIVERED'
    GROUP BY account_id, offer_id
  ),
  ym_stats_account AS
  (
    SELECT
      account_id,
      sumIf(eff_fee, eff_fee IS NOT NULL AND eff_fee > 0 AND item_rev > 0 AND qty > 0)
        / nullIf(sumIf(item_rev, eff_fee IS NOT NULL AND eff_fee > 0 AND item_rev > 0 AND qty > 0), 0) * 100 AS fee_pct,
      sumIf(eff_acquiring, eff_acquiring IS NOT NULL AND eff_acquiring > 0 AND qty > 0)
        / nullIf(sumIf(qty, eff_acquiring IS NOT NULL AND eff_acquiring > 0 AND qty > 0), 0) AS acquiring_unit,
      sumIf(eff_logistics, eff_logistics IS NOT NULL AND eff_logistics > 0 AND qty > 0)
        / nullIf(sumIf(qty, eff_logistics IS NOT NULL AND eff_logistics > 0 AND qty > 0), 0) AS logistics_unit
    FROM ym_stats_rows
    WHERE status = 'DELIVERED'
    GROUP BY account_id
  ),
  -- one row per product line of a sale accrual; amounts are strings ("623")
  ozon_lines AS
  (
    SELECT
      account_id,
      operation_ts >= now() - toIntervalDay(14) AS recent,
      JSONExtractString(payload, 'posting', 'delivery_schema') AS scheme,
      toString(JSONExtractUInt(line, 'sku')) AS product_id,
      greatest(JSONExtractUInt(line, 'quantity'), 1) AS qty,
      toFloat64OrZero(JSONExtractString(line, 'commission', 'seller_price', 'amount'))
        AS seller_price,
      toFloat64OrZero(JSONExtractString(line, 'commission', 'sale_price', 'amount'))
        AS sale_price,
      -toFloat64OrZero(JSONExtractString(line, 'delivery', 'total_accrued', 'amount'))
        AS delivery_rub
    FROM raw_ozon_finance_ops FINAL
    ARRAY JOIN JSONExtractArrayRaw(payload, 'posting', 'products') AS line
    WHERE type = 'posting' AND operation_ts >= now() - toIntervalDay(60)
  ),
  ozon_sales AS
  (
    SELECT * FROM ozon_lines WHERE seller_price > 0 AND sale_price > 0
  ),
  ozon_discount AS
  (
    SELECT
      account_id,
      product_id,
      if(countIf(recent) >= 3, countIf(recent), count()) AS samples,
      if(countIf(recent) >= 3,
        quantileExactIf(0.5)((1 - sale_price / seller_price) * 100, recent),
        quantileExact(0.5)((1 - sale_price / seller_price) * 100)) AS discount_pct,
      sumIf(delivery_rub, delivery_rub > 0) AS delivery_sum,
      sumIf(qty, delivery_rub > 0) AS delivery_units
    FROM ozon_sales
    GROUP BY account_id, product_id
  ),
  ozon_account AS
  (
    SELECT
      account_id,
      countIf(scheme = 'Fbs') > countIf(scheme = 'Fbo') AS is_fbs,
      sumIf(delivery_rub, delivery_rub > 0) AS delivery_sum,
      sumIf(qty, delivery_rub > 0) AS delivery_units
    FROM ozon_sales
    GROUP BY account_id
  ),
  costs AS
  (
    SELECT a.marketplace AS marketplace, a.account_id AS account_id, c.offer_id AS offer_id,
      c.cost_price_rub AS cost_price
    FROM (SELECT marketplace, account_id, organization_id FROM dim_account FINAL) AS a
    INNER JOIN (SELECT organization_id, offer_id, cost_price_rub FROM dim_offer_cost FINAL) AS c
      ON c.organization_id = a.organization_id
  ),
  legacy_costs AS
  (
    SELECT marketplace, toString(product_id) AS product_id, cost_price_rub AS cost_price
    FROM dim_product_cost FINAL
  ),
  products AS
  (
    SELECT marketplace, account_id, product_id, anyLast(title) AS title,
      anyLast(image_url) AS image_url
    FROM dim_product FINAL
    GROUP BY marketplace, account_id, product_id
  ),
  priced AS
  (
    SELECT
      'wb' AS marketplace,
      c.account_id AS account_id,
      c.offer_id AS offer_id,
      c.product_id AS product_id,
      CAST(NULL, 'Nullable(UInt64)') AS ozon_product_id,
      c.list_price AS list_price,
      c.seller_discount_pct AS seller_discount_pct,
      c.seller_price AS seller_price,
      if(d.samples >= 3, d.discount_pct, da.discount_pct) AS mp_discount_pct,
      multiIf(d.samples >= 3, 'product', da.discount_pct IS NOT NULL, 'account', '')
        AS mp_discount_scope,
      toUInt32(if(d.samples >= 3, d.samples, ifNull(da.samples, 0))) AS mp_discount_samples,
      if(rp.units > 0 AND rp.sales_sum > 0, rp.commission_sum / rp.sales_sum,
        if(ra.sales_sum > 0, ra.commission_sum / ra.sales_sum, 0)) * 100 AS commission_pct,
      0. AS acquiring_rub,
      if(rp.units > 0 AND rp.logistics_sum > 0, rp.logistics_sum / rp.units,
        if(ra.units > 0, ra.logistics_sum / ra.units, 0)) AS logistics_rub,
      CAST(NULL, 'Nullable(Float64)') AS min_price,
      CAST(NULL, 'Nullable(UInt8)') AS auto_actions_enabled,
      '' AS price_index_color,
      (SELECT wb_seen FROM seen) AS price_seen_at
    FROM wb_cards AS c
    LEFT JOIN wb_discount AS d ON d.account_id = c.account_id AND d.product_id = c.product_id
    LEFT JOIN wb_discount_account AS da ON da.account_id = c.account_id
    LEFT JOIN wb_report AS rp ON rp.account_id = c.account_id AND rp.product_id = c.product_id
    LEFT JOIN wb_report_account AS ra ON ra.account_id = c.account_id

    UNION ALL

    SELECT
      'ozon' AS marketplace,
      c.account_id AS account_id,
      c.offer_id AS offer_id,
      c.product_id AS product_id,
      CAST(c.ozon_product_id, 'Nullable(UInt64)') AS ozon_product_id,
      if(c.old_price > c.seller_price, c.old_price, c.seller_price) AS list_price,
      if(c.old_price > c.seller_price, (1 - c.seller_price / c.old_price) * 100, 0)
        AS seller_discount_pct,
      c.seller_price AS seller_price,
      if(d.samples > 0, d.discount_pct, NULL) AS mp_discount_pct,
      if(d.samples > 0, 'product', '') AS mp_discount_scope,
      toUInt32(ifNull(d.samples, 0)) AS mp_discount_samples,
      if(ifNull(oa.is_fbs, 0), c.pct_fbs, c.pct_fbo) AS commission_pct,
      c.acquiring_rub AS acquiring_rub,
      if(d.delivery_units > 0, d.delivery_sum / d.delivery_units,
        if(oa.delivery_units > 0, oa.delivery_sum / oa.delivery_units,
          if(ifNull(oa.is_fbs, 0), c.tariff_logistics_fbs, c.tariff_logistics_fbo)))
        AS logistics_rub,
      CAST(c.min_price, 'Nullable(Float64)') AS min_price,
      CAST(c.auto_actions_enabled, 'Nullable(UInt8)') AS auto_actions_enabled,
      c.price_index_color AS price_index_color,
      (SELECT ozon_seen FROM seen) AS price_seen_at
    FROM ozon_cards AS c
    LEFT JOIN ozon_discount AS d ON d.account_id = c.account_id AND d.product_id = c.product_id
    LEFT JOIN ozon_account AS oa ON oa.account_id = c.account_id

    UNION ALL

    SELECT 'ym', c.account_id, c.offer_id, c.product_id, CAST(NULL, 'Nullable(UInt64)'),
      c.list_price,
      if(c.discount_base > c.seller_price AND c.discount_base > 0,
         (1 - c.seller_price / c.discount_base) * 100, 0),
      c.seller_price,
      if(c.buyer_price IS NOT NULL AND c.seller_price > 0,
        (1 - c.buyer_price / c.seller_price) * 100, if(d.samples > 0, d.discount_pct, NULL)),
      if(c.buyer_price IS NOT NULL OR d.samples > 0, 'product', ''),
      toUInt32(if(c.buyer_price IS NOT NULL, 1, ifNull(d.samples, 0))),
      if(d.fee_samples > 0 AND d.fee_pct > 0, d.fee_pct,
        if(t.fee IS NOT NULL AND t.fee > 0 AND t.price > 0, t.fee / t.price * 100,
          if(da.fee_pct > 0 AND c.commission_pct <= 1.0, da.fee_pct,
            if(c.commission_pct > 0, c.commission_pct, coalesce(da.fee_pct, 0))))),
      coalesce(nullIf(d.acquiring_unit, 0), nullIf(t.acquiring, 0), nullIf(da.acquiring_unit, 0), c.acquiring_rub),
      coalesce(nullIf(d.logistics_unit, 0), nullIf(t.logistics, 0), nullIf(da.logistics_unit, 0), c.logistics_rub),
      CAST(NULL, 'Nullable(Float64)'), CAST(NULL, 'Nullable(UInt8)'), '', c.snapshot_ts
    FROM ym_cards AS c
    LEFT JOIN ym_stats AS d ON d.account_id = c.account_id AND d.offer_id = c.offer_id
    LEFT JOIN ym_stats_account AS da ON da.account_id = c.account_id
    LEFT JOIN (SELECT * FROM raw_ym_tariff_quotes FINAL) AS t
      ON t.account_id = c.account_id AND t.offer_id = c.offer_id

  )
SELECT
   p.marketplace AS marketplace,
  p.account_id AS account_id,
  p.offer_id AS offer_id,
  p.product_id AS product_id,
  p.ozon_product_id AS ozon_product_id,
  i.title AS title,
  i.image_url AS image_url,
  round(p.list_price, 2) AS list_price,
  round(p.seller_discount_pct, 2) AS seller_discount_pct,
  round(p.seller_price, 2) AS seller_price,
  round(p.mp_discount_pct, 2) AS mp_discount_pct,
  p.mp_discount_scope AS mp_discount_scope,
  p.mp_discount_samples AS mp_discount_samples,
  round(p.seller_price * (1 - p.mp_discount_pct / 100), 2) AS buyer_price,
  round(p.commission_pct, 2) AS commission_pct,
  round(p.seller_price * p.commission_pct / 100, 2) AS commission_rub,
  round(p.acquiring_rub, 2) AS acquiring_rub,
  round(p.logistics_rub, 2) AS logistics_rub,
  round(commission_rub + acquiring_rub + logistics_rub, 2) AS fees_rub,
  if(ifNull(k.cost_price, 0) > 0, k.cost_price,
    if(ifNull(l.cost_price, 0) > 0, l.cost_price,
      if(p.marketplace = 'ym' AND y.purchase_price > 0, y.purchase_price, NULL))) AS cost_price,
  if(p.marketplace = 'ym' AND NOT (
    (ifNull(z.fee_samples, 0) > 0 OR q.fee IS NOT NULL) AND
    (z.acquiring_unit IS NOT NULL OR q.acquiring IS NOT NULL) AND
    (z.logistics_unit IS NOT NULL OR q.logistics IS NOT NULL)), NULL,
    round(seller_price - fees_rub - cost_price, 2)) AS margin_rub,
  round(if(seller_price > 0, margin_rub / seller_price * 100, NULL), 2) AS margin_pct,
  round(if((p.marketplace != 'ym' OR ((ifNull(z.fee_samples, 0) > 0 OR q.fee IS NOT NULL)
    AND (z.acquiring_unit IS NOT NULL OR q.acquiring IS NOT NULL)
    AND (z.logistics_unit IS NOT NULL OR q.logistics IS NOT NULL))) AND commission_pct < 100,
    (cost_price + acquiring_rub + logistics_rub) / (1 - commission_pct / 100), NULL), 2)
    AS breakeven_price,
  p.min_price AS min_price,
  p.auto_actions_enabled AS auto_actions_enabled,
  p.price_index_color AS price_index_color,
  p.price_seen_at AS price_seen_at,
  build_ts AS built_at,
  if(p.marketplace = 'ym', toUInt8((ifNull(z.fee_samples, 0) > 0 OR q.fee IS NOT NULL)
    AND (z.acquiring_unit IS NOT NULL OR q.acquiring IS NOT NULL)
    AND (z.logistics_unit IS NOT NULL OR q.logistics IS NOT NULL)), NULL) AS ym_costs_ready,
  if(p.marketplace != 'ym', '', if(ifNull(z.fee_samples, 0) > 0, 'actual',
    if(q.fee IS NOT NULL, 'forecast', 'unknown'))) AS ym_fee_source
FROM priced AS p
LEFT JOIN products AS i
  ON i.marketplace = p.marketplace AND i.account_id = p.account_id AND i.product_id = p.product_id
LEFT JOIN costs AS k
  ON k.marketplace = p.marketplace AND k.account_id = p.account_id AND k.offer_id = p.offer_id
LEFT JOIN legacy_costs AS l ON l.marketplace = p.marketplace AND l.product_id = p.product_id
LEFT JOIN ym_stats AS z ON p.marketplace = 'ym' AND z.account_id = p.account_id AND z.offer_id = p.offer_id
LEFT JOIN (SELECT * FROM raw_ym_tariff_quotes FINAL) AS q
  ON p.marketplace = 'ym' AND q.account_id = p.account_id AND q.offer_id = p.offer_id AND q.price = p.seller_price
LEFT JOIN (SELECT account_id, offer_id, purchase_price FROM raw_ym_prices FINAL) AS y
  ON p.marketplace = 'ym' AND y.account_id = p.account_id AND y.offer_id = p.offer_id
WHERE p.offer_id != '' AND p.seller_price > 0
SETTINGS join_use_nulls = 1;

-- Keep a previously observed delivery after subsequent return snapshots replace raw orders,
-- or recover the delivery from confirmed buyer-payment rows in raw_ym_finance when an order
-- was first imported already in PARTIALLY_RETURNED / RETURNED state.
INSERT INTO stg_sales
(event_ts, marketplace, account_id, order_id, posting_number, srid, product_id, nm_id, ozon_product_id,
 offer_id, qty, price_gross, buyer_price, payout, is_return, last_change_ts, meta_json, ingested_at)
WITH mappings AS
(
    SELECT account_id, offer_id, market_sku
    FROM raw_ym_offer_mappings FINAL
    WHERE market_sku > 0
), deliveries AS
(
    SELECT account_id, order_id, offer_id,
      argMin(product_id, (priority, updated_at)) AS product_id,
      argMin(qty, (priority, updated_at)) AS qty,
      argMin(seller_price, (priority, updated_at)) AS seller_price,
      argMin(buyer_price, (priority, updated_at)) AS buyer_price,
      argMin(updated_at, (priority, updated_at)) AS delivered_at,
      argMin(payload, (priority, updated_at)) AS payload
    FROM
    (
      SELECT account_id, order_id, offer_id, product_id, qty, seller_price,
        nullIf(buyer_price, 0) AS buyer_price, updated_at, payload, 1 AS priority
      FROM raw_ym_delivered_snapshots FINAL
      UNION ALL
      SELECT account_id, order_id, offer_id, product_id, qty, seller_price,
        nullIf(buyer_price, 0) AS buyer_price, updated_at, payload, 1 AS priority
      FROM raw_ym_orders FINAL WHERE status = 'DELIVERED'
      UNION ALL
      SELECT o.account_id AS account_id, o.order_id AS order_id, o.offer_id AS offer_id,
        o.product_id AS product_id, o.qty AS qty,
        if(o.seller_price > 0, o.seller_price, f.sale_amount / greatest(o.qty, 1)) AS seller_price,
        nullIf(o.buyer_price, 0) AS buyer_price,
        f.delivered_at AS updated_at,
        concat(char(123), '"source_quality":"recovered_from_finance","raw":', o.payload, char(125)) AS payload,
        2 AS priority
      FROM raw_ym_orders AS o FINAL
      INNER JOIN
      (
        SELECT account_id, assumeNotNull(order_id) AS order_id, offer_id,
          toDateTime(min(event_date), 'Europe/Moscow') AS delivered_at,
          sum(amount) AS sale_amount
        FROM raw_ym_finance FINAL
        WHERE order_id IS NOT NULL
          AND amount > 0
          AND match(
            lowerUTF8(concat(transaction_type, ' ', service_type)),
            'payment|платеж|revenue|sales|платеж покупателя'
          )
        GROUP BY account_id, order_id, offer_id
      ) AS f ON f.account_id = o.account_id AND f.order_id = o.order_id AND f.offer_id = o.offer_id
      WHERE o.status IN ('PARTIALLY_RETURNED', 'RETURNED')
    )
    GROUP BY account_id, order_id, offer_id
), order_stats_rows AS
(
    SELECT
      s.account_id AS account_id,
      s.order_id AS order_id,
      s.offer_id AS offer_id,
      s.product_id AS product_id,
      s.status AS status,
      s.updated_at AS updated_at,
      s.qty AS os_qty,
      s.payload AS payload,
      coalesce(
        nullIf(s.buyer_price, 0),
        nullIf(
          arraySum(
            p -> if(
              upperUTF8(JSONExtractString(p, 'type')) = 'BUYER',
              if(
                JSONExtract(p, 'costPerItem', 'Nullable(Float64)') IS NOT NULL,
                JSONExtractFloat(p, 'costPerItem'),
                JSONExtractFloat(p, 'total') / greatest(s.qty, 1)
              ),
              0
            ),
            JSONExtractArrayRaw(s.payload, 'item', 'prices')
          ),
          0
        ),
        nullIf(JSONExtractFloat(s.payload, 'item', 'buyerPrice'), 0)
      ) AS eff_buyer_price,
      if(
        o.seller_price > 0,
        o.seller_price * s.qty,
        greatest(
          if(
            coalesce(s.buyer_price, 0) > 0,
            s.buyer_price * s.qty + coalesce(s.cashback, 0) + coalesce(s.marketplace_discount, 0),
            0
          ),
          arraySum(
            p -> if(
              upperUTF8(JSONExtractString(p, 'type')) IN ('BUYER', 'MARKETPLACE', 'CASHBACK', 'SUBSIDY'),
              if(
                JSONExtract(p, 'total', 'Nullable(Float64)') IS NOT NULL,
                JSONExtractFloat(p, 'total'),
                JSONExtractFloat(p, 'costPerItem') * s.qty
              ),
              0
            ),
            JSONExtractArrayRaw(s.payload, 'item', 'prices')
          )
        )
      ) AS item_rev,
      sum(item_rev) OVER (PARTITION BY s.account_id, s.order_id) AS order_rev,
      sum(s.qty) OVER (PARTITION BY s.account_id, s.order_id) AS order_qty,
      if(order_rev > 0, item_rev / order_rev, s.qty / nullIf(order_qty, 0)) AS rev_share,
      if(
        JSONLength(s.payload, 'order', 'commissions') > 0,
        JSONExtractArrayRaw(s.payload, 'order', 'commissions'),
        JSONExtractArrayRaw(s.payload, 'commissions')
      ) AS comm_arr,
      coalesce(
        s.fee,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') = 'FEE',
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_fee,
      coalesce(
        s.acquiring,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') IN ('AGENCY', 'PAYMENT_TRANSFER'),
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_acquiring,
      coalesce(
        s.logistics,
        nullIf(
          arraySum(
            c -> if(
              JSONExtractString(c, 'type') IN (
                'DELIVERY_TO_CUSTOMER',
                'EXPRESS_DELIVERY_TO_CUSTOMER',
                'SORTING',
                'INTAKE_SORTING',
                'CROSSREGIONAL_DELIVERY',
                'AGENCY_COMMISSION_3PL'
              ),
              if(
                JSONExtract(c, 'actual', 'Nullable(Float64)') > 0,
                JSONExtractFloat(c, 'actual'),
                JSONExtractFloat(c, 'predicted')
              ),
              0
            ),
            comm_arr
          ) * rev_share,
          0
        )
      ) AS eff_logistics
    FROM raw_ym_order_stats AS s FINAL
    LEFT JOIN raw_ym_orders AS o FINAL
      ON o.account_id = s.account_id AND o.order_id = s.order_id AND o.offer_id = s.offer_id
), order_stats AS
(
    SELECT account_id, order_id, offer_id, os_qty,
      eff_buyer_price AS buyer_price, eff_fee AS fee, eff_acquiring AS acquiring, eff_logistics AS logistics
    FROM order_stats_rows
), price_tariffs AS
(
    SELECT account_id, product_id,
      toUInt8(1) AS has_tariff,
      any(commission_pct) AS commission_pct,
      any(acquiring_rub) AS acquiring_rub,
      any(logistics_rub) AS logistics_rub
    FROM mrt_price_current FINAL
    WHERE marketplace = 'ym'
    GROUP BY account_id, product_id
), returns AS
(
    SELECT s.account_id AS account_id, s.order_id AS order_id, s.offer_id AS offer_id,
      if(m.market_sku > 0, m.market_sku, s.product_id) AS product_id,
      s.updated_at AS updated_at,
      if(
        d.order_id > 0,
        s.payload,
        concat(char(123), '"source_quality":"return_without_observed_delivery","raw":', s.payload, char(125))
      ) AS payload,
      arrayJoin(JSONExtractArrayRaw(s.payload, 'item', 'details')) AS detail,
      JSONExtractInt(detail, 'itemCount') AS return_qty,
      coalesce(parseDateTimeBestEffortOrNull(JSONExtractString(detail, 'updateDate')), s.updated_at) AS return_ts,
      coalesce(nullIf(d.seller_price, 0), nullIf(o.seller_price, 0)) AS seller_price,
      coalesce(d.buyer_price, nullIf(s.eff_buyer_price, 0), nullIf(o.buyer_price, 0)) AS buyer_price,
      d.qty AS delivered_qty,
      s.eff_fee AS order_fee
    FROM order_stats_rows AS s
    LEFT JOIN deliveries AS d ON d.account_id = s.account_id AND d.order_id = s.order_id AND d.offer_id = s.offer_id
    LEFT JOIN raw_ym_orders AS o FINAL ON o.account_id = s.account_id AND o.order_id = s.order_id AND o.offer_id = s.offer_id
    LEFT JOIN mappings AS m ON m.account_id = s.account_id AND m.offer_id = s.offer_id
    WHERE s.status IN ('PARTIALLY_RETURNED', 'RETURNED')
      AND JSONExtractString(detail, 'itemStatus') = 'RETURNED'
)
SELECT d.delivered_at, 'ym', d.account_id, toString(d.order_id), NULL, NULL,
  toString(if(m.market_sku > 0, m.market_sku, d.product_id)),
  if(m.market_sku > 0, m.market_sku, d.product_id),
  NULL, d.offer_id, toInt32(d.qty), d.seller_price,
  coalesce(d.buyer_price, nullIf(os.buyer_price, 0)),
  if(
    os.fee IS NOT NULL AND os.fee > 0,
    d.seller_price * d.qty
      - (os.fee + coalesce(os.acquiring, 0) + coalesce(os.logistics, 0))
        * (d.qty / if(os.os_qty > 0, os.os_qty, d.qty)),
    if(
      pt.has_tariff = 1,
      d.seller_price * d.qty * (1 - pt.commission_pct / 100)
        - coalesce(pt.acquiring_rub, 0) * d.qty
        - coalesce(pt.logistics_rub, 0) * d.qty,
      CAST(NULL, 'Nullable(Float64)')
    )
  ),
  toUInt8(0),
  d.delivered_at,
  if(
    (os.fee IS NULL OR os.fee <= 0) AND pt.has_tariff = 1,
    concat(char(123), '"payout_estimated":true,"raw":', d.payload, char(125)),
    d.payload
  ),
  now()
FROM deliveries AS d
LEFT JOIN order_stats AS os ON os.account_id = d.account_id AND os.order_id = d.order_id AND os.offer_id = d.offer_id
LEFT JOIN mappings AS m ON m.account_id = d.account_id AND m.offer_id = d.offer_id
LEFT JOIN price_tariffs AS pt ON pt.account_id = d.account_id
  AND pt.product_id = toString(if(m.market_sku > 0, m.market_sku, d.product_id))
WHERE d.delivered_at >= now() - toIntervalDay(365 + 2)
  AND toDate(d.delivered_at, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - 365
UNION ALL
SELECT return_ts + INTERVAL 1 SECOND, 'ym', r.account_id, toString(r.order_id), NULL, NULL,
  toString(r.product_id), r.product_id, NULL, r.offer_id, -toInt32(sum(r.return_qty)), any(r.seller_price),
  any(r.buyer_price),
  if(
    any(r.order_fee) IS NOT NULL AND any(r.delivered_qty) > 0,
    -(any(r.seller_price) * sum(r.return_qty) - any(r.order_fee) * (sum(r.return_qty) / greatest(any(r.delivered_qty), 1))),
    if(
      any(pt.has_tariff) = 1,
      -(any(r.seller_price) * sum(r.return_qty) * (1 - any(pt.commission_pct) / 100)),
      CAST(NULL, 'Nullable(Float64)')
    )
  ),
  toUInt8(1), max(r.updated_at),
  if(
    any(r.order_fee) IS NULL AND any(pt.has_tariff) = 1,
    concat(char(123), '"payout_estimated":true,"raw":', any(r.payload), char(125)),
    any(r.payload)
  ),
  now()
FROM returns AS r
LEFT JOIN price_tariffs AS pt ON pt.account_id = r.account_id AND pt.product_id = toString(r.product_id)
WHERE r.return_qty > 0 AND r.seller_price IS NOT NULL
  AND r.return_ts >= now() - toIntervalDay(365 + 2)
  AND toDate(r.return_ts, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - 365
GROUP BY r.account_id, r.order_id, r.offer_id, r.product_id, r.return_ts;

-- Per Moscow day and product:
--   qty          units sold (returns excluded)
--   revenue      sales at the seller's price (returns excluded)
--   payout       amount due before logistics, net of returns
--   returns_qty  units returned, positive
-- stg_sales holds returns with a negative qty.
INSERT INTO mrt_sales_daily
(day, marketplace, account_id, product_id, qty, revenue, buyer_revenue, payout, has_unconfirmed_payout, returns_qty, updated_at)
SELECT
  s.day,
  s.marketplace,
  s.account_id,
  s.product_id,
  sumIf(s.qty, s.is_return = 0) AS qty,
  sumIf(s.price_gross * s.qty, s.is_return = 0) AS revenue,
  if(
    countIf(s.is_return = 0 AND s.buyer_price IS NULL) = 0,
    sumIf(s.buyer_price * s.qty, s.is_return = 0 AND s.buyer_price IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS buyer_revenue,
  if(
    countIf(s.payout IS NOT NULL) > 0,
    sumIf(s.payout, s.payout IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS payout,
  toUInt8(countIf(s.payout IS NULL OR position(s.meta_json, '"payout_estimated":true') > 0) > 0) AS has_unconfirmed_payout,
  -sumIf(s.qty, s.is_return = 1) AS returns_qty,
  now() AS updated_at
FROM stg_sales s FINAL
WHERE s.day >= toDate(now(), 'Europe/Moscow') - 365
GROUP BY s.day, s.marketplace, s.account_id, s.product_id;
