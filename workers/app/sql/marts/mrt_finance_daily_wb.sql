-- WB finance per Moscow day and fulfillment_model: realization report lines summed per
-- operation day and model (net_accrued is WB's "Итого к оплате"), and the balance
-- widget's last snapshot of the day under fulfillment_model = ''.
INSERT INTO mrt_finance_daily
(
  day, marketplace, account_id, fulfillment_model,
  sales, returns, commission, acquiring, logistics, reverse_logistics, storage, acceptance,
  penalties, other, net_accrued,
  payouts, opening_balance, closing_balance, for_withdraw, details, updated_at
)
WITH
  toDate(now(), 'Europe/Moscow') AS today_msk,
  srid_models AS
  (
    SELECT
      account_id,
      srid,
      anyIf(fulfillment_model, fulfillment_model != '') AS fulfillment_model
    FROM
    (
      SELECT account_id, assumeNotNull(srid) AS srid, fulfillment_model
      FROM stg_sales FINAL
      WHERE marketplace = 'wb' AND srid IS NOT NULL AND srid != '' AND fulfillment_model != ''
        AND day >= today_msk - %(days)s - 90
      UNION ALL
      SELECT account_id, order_id AS srid, fulfillment_model
      FROM stg_orders FINAL
      WHERE marketplace = 'wb' AND order_id != '' AND fulfillment_model != ''
        AND day >= today_msk - %(days)s - 90
    )
    GROUP BY account_id, srid
  )
SELECT
  day, 'wb' AS marketplace, account_id, fulfillment_model,
  ifNull(r.sales, 0), ifNull(r.returns, 0), ifNull(r.commission, 0), ifNull(r.acquiring, 0),
  ifNull(r.logistics, 0), ifNull(r.reverse_logistics, 0), ifNull(r.storage, 0),
  ifNull(r.acceptance, 0), ifNull(r.penalties, 0), ifNull(r.other, 0),
  ifNull(r.net_accrued, 0),
  NULL AS payouts, NULL AS opening_balance, b.balance AS closing_balance, b.for_withdraw,
  r.details, now() AS updated_at
FROM
(
  SELECT
    t.day AS day,
    t.account_id AS account_id,
    t.fulfillment_model AS fulfillment_model,
    sum(t.sales) AS sales,
    sum(t.returns) AS returns,
    sum(t.commission) AS commission,
    sum(t.acquiring) AS acquiring,
    sum(t.logistics) AS logistics,
    sum(t.reverse_logistics) AS reverse_logistics,
    sum(t.storage) AS storage,
    sum(t.acceptance) AS acceptance,
    sum(t.penalties) AS penalties,
    sum(t.other) AS other,
    sum(t.net_accrued) AS net_accrued,
    -- net accrual per operation type, e.g. "Продажа", "Логистика", "Хранение"
    sumMap(map(toString(t.oper_name), t.net_accrued)) AS details
  FROM
  (
    SELECT
      w.day AS day,
      w.account_id AS account_id,
      w.oper_name AS oper_name,
      w.sales AS sales,
      w.returns AS returns,
      w.commission AS commission,
      w.acquiring AS acquiring,
      w.logistics AS logistics,
      w.reverse_logistics AS reverse_logistics,
      w.storage AS storage,
      w.acceptance AS acceptance,
      w.penalties AS penalties,
      w.other AS other,
      w.net_accrued AS net_accrued,
      coalesce(
        nullIf(JSONExtractString(w.payload, 'warehouseType'), ''),
        nullIf(JSONExtractString(w.payload, 'warehouse_type'), ''),
        JSONExtractString(w.payload, 'delivery_method')
      ) AS raw_wt,
      multiIf(
        lowerUTF8(raw_wt) IN ('склад wb', 'склад вб', 'fbw'), 'FBW',
        lowerUTF8(raw_wt) IN ('склад продавца', 'fbs'), 'FBS',
        upperUTF8(raw_wt) IN ('DBS', 'DBW', 'PICKUP', 'EDBS'), upperUTF8(raw_wt),
        sm.fulfillment_model != '', sm.fulfillment_model,
        wh.fulfillment_model != '', upperUTF8(wh.fulfillment_model),
        w.storage != 0 OR w.acceptance != 0
          OR positionCaseInsensitiveUTF8(w.oper_name, 'хранен') > 0
          OR positionCaseInsensitiveUTF8(w.oper_name, 'приемк') > 0
          OR positionCaseInsensitiveUTF8(w.oper_name, 'приёмк') > 0, 'FBW',
        ''
      ) AS fulfillment_model
    FROM raw_wb_sales_report AS w FINAL
    LEFT JOIN srid_models AS sm
      ON sm.account_id = w.account_id
      AND sm.srid = JSONExtractString(w.payload, 'srid')
    LEFT JOIN
    (
      SELECT
        account_id,
        lowerUTF8(name) AS wh_name,
        anyIf(upperUTF8(fulfillment_model), fulfillment_model != '') AS fulfillment_model
      FROM raw_wb_warehouses FINAL
      WHERE name != ''
      GROUP BY account_id, wh_name
    ) AS wh
      ON wh.account_id = w.account_id
      AND wh.wh_name = lowerUTF8(
        coalesce(
          nullIf(JSONExtractString(w.payload, 'office_name'), ''),
          JSONExtractString(w.payload, 'officeName')
        )
      )
    WHERE w.day >= today_msk - %(days)s
  ) AS t
  GROUP BY t.day, t.account_id, t.fulfillment_model
) AS r
FULL OUTER JOIN
(
  SELECT
    toDate(snapshot_ts, 'Europe/Moscow') AS day,
    account_id,
    '' AS fulfillment_model,
    argMax(balance, snapshot_ts) AS balance,
    argMax(for_withdraw, snapshot_ts) AS for_withdraw
  FROM raw_marketplace_balance FINAL
  WHERE marketplace = 'wb' AND snapshot_ts >= now() - toIntervalDay(%(days)s + 2)
  GROUP BY day, account_id
  HAVING day >= today_msk - %(days)s
) AS b USING (day, account_id, fulfillment_model)
SETTINGS join_use_nulls = 1
