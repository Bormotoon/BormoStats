-- One row per ordered unit; price_gross is the seller's price after the seller's discount.
-- Times are Moscow wall-clock in the payload (see wb_sales_to_stg.sql).
INSERT INTO stg_orders
(
  event_ts,
  marketplace,
  account_id,
  order_id,
  status,
  product_id,
  qty,
  price_gross,
  last_change_ts,
  meta_json,
  ingested_at,
  fulfillment_model
)
SELECT
  o.event_msk AS event_ts,
  'wb' AS marketplace,
  o.account_id,
  o.srid AS order_id,
  if(JSONExtractBool(o.payload, 'isCancel'), 'cancelled', 'new') AS status,
  toString(o.nm_id) AS product_id,
  toInt32(o.quantity) AS qty,
  o.price_rub AS price_gross,
  parseDateTimeBestEffortOrNull(JSONExtractString(o.payload, 'lastChangeDate'), 'Europe/Moscow') AS last_change_ts,
  o.payload AS meta_json,
  o.ingested_at,
  multiIf(
    lowerUTF8(JSONExtractString(o.payload, 'warehouseType')) IN ('склад wb', 'склад вб'), 'FBW',
    lowerUTF8(JSONExtractString(o.payload, 'warehouseType')) = 'склад продавца',
      if(w.fulfillment_model != '', upperUTF8(w.fulfillment_model), 'FBS'),
    upperUTF8(JSONExtractString(o.payload, 'warehouseType')) IN ('FBW', 'FBS', 'DBS', 'DBW', 'PICKUP', 'EDBS'),
      upperUTF8(JSONExtractString(o.payload, 'warehouseType')),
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
  FROM raw_wb_orders FINAL
  WHERE event_ts >= now() - toIntervalDay(%(days)s + 2)
) AS o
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
  ON w.account_id = o.account_id
  AND w.wh_name = lowerUTF8(JSONExtractString(o.payload, 'warehouseName'))
WHERE toDate(o.event_msk, 'Europe/Moscow') >= toDate(now(), 'Europe/Moscow') - %(days)s
