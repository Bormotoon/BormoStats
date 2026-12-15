-- Stock per card (nm_id) and warehouse: sizes (chrt_id) are summed so stocks join sales,
-- which are per card. snapshot_ts is stored as UTC wall-clock (collectors write naive UTC),
-- so it is re-read as UTC to get the true instant and the Moscow day.
INSERT INTO stg_stocks
(
  snapshot_ts,
  marketplace,
  account_id,
  product_id,
  nm_id,
  ozon_product_id,
  offer_id,
  warehouse_id,
  amount,
  reserved,
  present,
  meta_json,
  ingested_at,
  fulfillment_model
)
SELECT
  toDateTime(toString(s.snapshot_ts), 'UTC') AS snapshot_ts,
  'wb' AS marketplace,
  s.account_id,
  toString(s.nm_id) AS product_id,
  s.nm_id,
  NULL AS ozon_product_id,
  any(s.sku) AS offer_id,
  toInt64OrNull(toString(s.warehouse_id)) AS warehouse_id,
  toInt32(sum(s.amount)) AS amount,
  NULL AS reserved,
  NULL AS present,
  concat('[', arrayStringConcat(groupArray(s.payload), ','), ']') AS meta_json,
  max(s.ingested_at) AS ingested_at,
  if(
    any(s.fulfillment_model) != '',
    any(s.fulfillment_model),
    if(any(w.fulfillment_model) != '', any(w.fulfillment_model), 'FBW')
  ) AS fulfillment_model
FROM raw_wb_stocks AS s FINAL
LEFT JOIN raw_wb_warehouses AS w FINAL
  ON w.account_id = s.account_id
  AND w.warehouse_id = toInt64OrZero(toString(s.warehouse_id))
WHERE s.snapshot_ts >= now() - toIntervalDay(%(days)s + 2)
  AND s.nm_id IS NOT NULL
  AND toDate(toDateTime(toString(s.snapshot_ts), 'UTC'), 'Europe/Moscow')
      >= toDate(now(), 'Europe/Moscow') - %(days)s
GROUP BY s.snapshot_ts, s.account_id, s.nm_id, s.warehouse_id
