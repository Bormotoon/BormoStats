-- One row per sold (qty > 0) or returned (qty < 0, is_return = 1) unit.
-- price_gross: seller's price after the seller's discount, positive; payout: amount due
-- for the unit before logistics, negative for a return.
-- WB reports Moscow wall-clock time without an offset, so the time is read from the
-- payload as Europe/Moscow (the raw event_ts column holds that wall clock as-is).
INSERT INTO stg_sales
(
  event_ts,
  marketplace,
  account_id,
  order_id,
  posting_number,
  srid,
  product_id,
  nm_id,
  ozon_product_id,
  offer_id,
  qty,
  price_gross,
  buyer_price,
  payout,
  is_return,
  last_change_ts,
  meta_json,
  ingested_at,
  fulfillment_model
)
SELECT
  s.event_msk AS event_ts,
  'wb' AS marketplace,
  s.account_id,
  s.srid AS order_id,
  NULL AS posting_number,
  s.srid,
  toString(s.nm_id) AS product_id,
  s.nm_id,
  NULL AS ozon_product_id,
  NULL AS offer_id,
  if(s.is_return = 1, -toInt32(s.quantity), toInt32(s.quantity)) AS qty,
  s.price_rub AS price_gross,
  nullIf(abs(JSONExtractFloat(s.payload, 'finishedPrice')), 0) AS buyer_price,
  s.payout_rub AS payout,
  s.is_return,
  parseDateTimeBestEffortOrNull(JSONExtractString(s.payload, 'lastChangeDate'), 'Europe/Moscow') AS last_change_ts,
  s.payload AS meta_json,
  s.ingested_at,
  multiIf(
    lowerUTF8(JSONExtractString(s.payload, 'warehouseType')) IN ('склад wb', 'склад вб'), 'FBW',
    lowerUTF8(JSONExtractString(s.payload, 'warehouseType')) = 'склад продавца',
      if(w.fulfillment_model != '', upperUTF8(w.fulfillment_model), 'FBS'),
    upperUTF8(JSONExtractString(s.payload, 'warehouseType')) IN ('FBW', 'FBS', 'DBS', 'DBW', 'PICKUP', 'EDBS'),
      upperUTF8(JSONExtractString(s.payload, 'warehouseType')),
    if(w.fulfillment_model != '', upperUTF8(w.fulfillment_model), 'FBW')
  ) AS fulfillment_model
FROM
(
  SELECT
    *,
    coalesce(
      parseDateTimeBestEffortOrNull(JSONExtractString(payload, 'date'), 'Europe/Moscow'),
      toDateTime(toString(event_ts), 'Europe/Moscow')
    ) AS event_msk
  FROM raw_wb_sales FINAL
  -- coarse partition pruning; the exact window is the Moscow day below
  WHERE event_ts >= now() - toIntervalDay(%(days)s + 2)
) AS s
LEFT JOIN
(
  SELECT
    account_id,
    lowerUTF8(name) AS wh_name,
    anyIf(upperUTF8(fulfillment_model), fulfillment_model != '') AS fulfillment_model
  FROM raw_wb_warehouses FINAL
  WHERE name != ''
  GROUP BY account_id, wh_name
) AS w
  ON w.account_id = s.account_id
  AND w.wh_name = lowerUTF8(JSONExtractString(s.payload, 'warehouseName'))
WHERE toDate(s.event_msk, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - %(days)s
