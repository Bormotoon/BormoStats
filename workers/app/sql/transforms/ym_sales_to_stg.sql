-- Keep a previously observed delivery after subsequent return snapshots replace raw orders,
-- or recover the delivery from confirmed buyer-payment rows in raw_ym_finance when an order
-- was first imported already in PARTIALLY_RETURNED / RETURNED state.
INSERT INTO stg_sales
(event_ts, marketplace, account_id, order_id, posting_number, srid, product_id, nm_id, ozon_product_id,
 offer_id, qty, price_gross, buyer_price, payout, is_return, last_change_ts, meta_json, ingested_at, fulfillment_model)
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
                JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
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
                JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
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
                JSONExtract(c, 'actual', 'Nullable(Float64)') IS NOT NULL,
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
    os.fee IS NOT NULL,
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
  now(),
  if(c.campaign_type != '', upperUTF8(c.campaign_type), 'FBY')
FROM deliveries AS d
LEFT JOIN order_stats AS os ON os.account_id = d.account_id AND os.order_id = d.order_id AND os.offer_id = d.offer_id
LEFT JOIN mappings AS m ON m.account_id = d.account_id AND m.offer_id = d.offer_id
LEFT JOIN
(
  SELECT account_id, anyIf(upperUTF8(campaign_type), campaign_type != '') AS campaign_type
  FROM raw_ym_campaigns FINAL
  GROUP BY account_id
) AS c ON c.account_id = d.account_id
LEFT JOIN price_tariffs AS pt ON pt.account_id = d.account_id
  AND pt.product_id = toString(if(m.market_sku > 0, m.market_sku, d.product_id))
WHERE d.delivered_at >= now() - toIntervalDay(%(days)s + 2)
  AND toDate(d.delivered_at, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - %(days)s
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
  now(),
  if(any(c.campaign_type) != '', upperUTF8(any(c.campaign_type)), 'FBY')
FROM returns AS r
LEFT JOIN
(
  SELECT account_id, anyIf(upperUTF8(campaign_type), campaign_type != '') AS campaign_type
  FROM raw_ym_campaigns FINAL
  GROUP BY account_id
) AS c ON c.account_id = r.account_id
LEFT JOIN price_tariffs AS pt ON pt.account_id = r.account_id AND pt.product_id = toString(r.product_id)
WHERE r.return_qty > 0 AND r.seller_price IS NOT NULL
  AND r.return_ts >= now() - toIntervalDay(%(days)s + 2)
  AND toDate(r.return_ts, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY r.account_id, r.order_id, r.offer_id, r.product_id, r.return_ts;
