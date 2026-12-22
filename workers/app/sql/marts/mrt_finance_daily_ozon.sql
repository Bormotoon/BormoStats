-- Ozon finance per Moscow day and fulfillment_model:
-- Attributed rows (FBO / FBS / RFBS) come from raw_ozon_finance_ops (accrual_by_day),
-- while the unattributed row (fulfillment_model = '') holds the exact remainder against
-- raw_ozon_finance_balance plus payouts and opening/closing balances so that the sum
-- across all models matches raw_ozon_finance_balance identically.
INSERT INTO mrt_finance_daily
(
  day, marketplace, account_id, fulfillment_model,
  sales, returns, commission, acquiring, logistics, reverse_logistics, storage, acceptance,
  penalties, other, net_accrued,
  payouts, opening_balance, closing_balance, for_withdraw, details, updated_at
)
WITH
  toDate(now(), 'Europe/Moscow') AS today_msk,
  ops_attributed AS
  (
    SELECT
      accrual_day AS day,
      account_id,
      fulfillment_model,
      sum(op_sales) AS sales,
      sum(op_returns) AS returns,
      sum(op_commission) AS commission,
      sum(op_acquiring) AS acquiring,
      sum(op_logistics) AS logistics,
      sum(op_reverse_logistics) AS reverse_logistics,
      toFloat64(0) AS storage,
      toFloat64(0) AS acceptance,
      sum(op_penalties) AS penalties,
      sum(
        op_net - op_sales - op_returns - op_commission
        - op_acquiring - op_logistics - op_reverse_logistics - op_penalties
      ) AS other,
      sum(op_net) AS net_accrued,
      map() AS details
    FROM
    (
      SELECT
        op.account_id AS account_id,
        coalesce(
          toDateOrNull(JSONExtractString(op.payload, 'date')),
          toDate(op.operation_ts, 'Europe/Moscow')
        ) AS accrual_day,
        multiIf(
          upperUTF8(JSONExtractString(op.payload, 'posting', 'delivery_schema')) IN ('FBO', 'FBS', 'RFBS'),
            upperUTF8(JSONExtractString(op.payload, 'posting', 'delivery_schema')),
          upperUTF8(JSONExtractString(p.payload, 'delivery_schema')) IN ('FBO', 'FBS', 'RFBS'),
            upperUTF8(JSONExtractString(p.payload, 'delivery_schema')),
          JSONExtractInt(p.payload, 'delivery_method', 'warehouse_id') > 0, 'FBS',
          JSONExtractInt(p.payload, 'analytics_data', 'warehouse_id') > 0, 'FBO',
          ''
        ) AS fulfillment_model,
        arraySum(
          pr -> greatest(toFloat64OrZero(JSONExtractString(pr, 'commission', 'sale_amount', 'amount')), 0),
          JSONExtractArrayRaw(op.payload, 'posting', 'products')
        ) AS op_sales,
        arraySum(
          pr -> least(toFloat64OrZero(JSONExtractString(pr, 'commission', 'sale_amount', 'amount')), 0),
          JSONExtractArrayRaw(op.payload, 'posting', 'products')
        ) AS op_returns,
        arraySum(
          pr -> toFloat64OrZero(JSONExtractString(pr, 'commission', 'commission', 'amount')),
          JSONExtractArrayRaw(op.payload, 'posting', 'products')
        ) AS op_commission,
        arrayConcat(
          arrayFlatten(arrayMap(pr -> JSONExtractArrayRaw(pr, 'services'), JSONExtractArrayRaw(op.payload, 'posting', 'products'))),
          arrayFlatten(arrayMap(pr -> JSONExtractArrayRaw(pr, 'delivery', 'services'), JSONExtractArrayRaw(op.payload, 'posting', 'products'))),
          arrayFlatten(arrayMap(it -> JSONExtractArrayRaw(it, 'fees'), JSONExtractArrayRaw(op.payload, 'item_fees', 'fees')))
        ) AS fee_entries,
        arraySum(
          f -> if(
            positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'эквайр') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'acquir') > 0,
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')),
            0
          ),
          fee_entries
        ) AS op_acquiring,
        arraySum(
          f -> if(
            positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'возврат') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'отмен') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'невыкуп') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'return') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'reverse') > 0,
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')),
            0
          ),
          fee_entries
        ) + arraySum(
          pr -> if(
            op_returns < 0 OR positionCaseInsensitiveUTF8(JSONExtractString(op.payload, 'accrued_category'), 'return') > 0,
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(pr, 'delivery', 'total_accrued')), 0), JSONExtractFloat(pr, 'delivery', 'total_accrued'))
            - arraySum(f -> coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')), JSONExtractArrayRaw(pr, 'delivery', 'services')),
            0
          ),
          JSONExtractArrayRaw(op.payload, 'posting', 'products')
        ) + coalesce(
          nullIf(toFloat64OrZero(JSONExtractString(op.payload, 'return_delivery_charge')), 0),
          JSONExtractFloat(op.payload, 'return_delivery_charge')
        ) AS op_reverse_logistics,
        arraySum(
          f -> if(
            NOT (
              positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'эквайр') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'acquir') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'возврат') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'отмен') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'невыкуп') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'return') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'reverse') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'штраф') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'penalt') > 0
            )
            AND (
              JSONExtractUInt(f, 'type_id') IN (2,6,9,28,29,30,32,40,45,53,59,62,64,65,67,71,73,98,99,100,110,111,112,113,114,115,120,121,124)
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'достав') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'логист') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'магистрал') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'последн') > 0
              OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'delivery') > 0
            ),
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')),
            0
          ),
          fee_entries
        ) + arraySum(
          pr -> if(
            NOT (op_returns < 0 OR positionCaseInsensitiveUTF8(JSONExtractString(op.payload, 'accrued_category'), 'return') > 0),
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(pr, 'delivery', 'total_accrued')), 0), JSONExtractFloat(pr, 'delivery', 'total_accrued'))
            - arraySum(f -> coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')), JSONExtractArrayRaw(pr, 'delivery', 'services')),
            0
          ),
          JSONExtractArrayRaw(op.payload, 'posting', 'products')
        ) + coalesce(
          nullIf(toFloat64OrZero(JSONExtractString(op.payload, 'delivery_charge')), 0),
          JSONExtractFloat(op.payload, 'delivery_charge')
        ) AS op_logistics,
        arraySum(
          f -> if(
            positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'штраф') > 0
            OR positionCaseInsensitiveUTF8(JSONExtractString(f, 'type_name'), 'penalt') > 0,
            coalesce(nullIf(toFloat64OrZero(JSONExtractString(f, 'accrued')), 0), JSONExtractFloat(f, 'accrued')),
            0
          ),
          fee_entries
        ) AS op_penalties,
        coalesce(
          nullIf(toFloat64OrZero(JSONExtractString(op.payload, 'total_amount', 'amount')), 0),
          JSONExtractFloat(op.payload, 'total_amount', 'amount')
        ) AS op_net
      FROM raw_ozon_finance_ops AS op FINAL
      LEFT JOIN raw_ozon_postings AS p FINAL
        ON p.account_id = op.account_id
        AND p.posting_number = coalesce(
          nullIf(JSONExtractString(op.payload, 'unit_number'), ''),
          nullIf(JSONExtractString(op.payload, 'posting', 'posting_number'), '')
        )
      WHERE op.source = 'accrual_by_day'
        AND op.operation_ts >= now() - toIntervalDay(%(days)s + 2)
    )
    WHERE accrual_day >= today_msk - %(days)s
      AND fulfillment_model != ''
    GROUP BY accrual_day, account_id, fulfillment_model
  ),
  ops_attr_sum AS
  (
    SELECT
      day,
      account_id,
      sum(sales) AS sales,
      sum(returns) AS returns,
      sum(commission) AS commission,
      sum(acquiring) AS acquiring,
      sum(logistics) AS logistics,
      sum(reverse_logistics) AS reverse_logistics,
      sum(penalties) AS penalties,
      sum(other) AS other,
      sum(net_accrued) AS net_accrued
    FROM ops_attributed
    GROUP BY day, account_id
  ),
  bal_remainder AS
  (
    SELECT
      coalesce(b.day, s.day) AS day,
      coalesce(b.account_id, s.account_id) AS account_id,
      '' AS fulfillment_model,
      ifNull(b.sales, 0) - ifNull(s.sales, 0) AS sales,
      ifNull(b.returns, 0) - ifNull(s.returns, 0) AS returns,
      ifNull(b.commission, 0) - ifNull(s.commission, 0) AS commission,
      ifNull(b.acquiring, 0) - ifNull(s.acquiring, 0) AS acquiring,
      ifNull(b.logistics, 0) - ifNull(s.logistics, 0) AS logistics,
      ifNull(b.reverse_logistics, 0) - ifNull(s.reverse_logistics, 0) AS reverse_logistics,
      ifNull(b.storage, 0) AS storage,
      ifNull(b.acceptance, 0) AS acceptance,
      ifNull(b.penalties, 0) - ifNull(s.penalties, 0) AS penalties,
      ifNull(b.other, 0) - ifNull(s.other, 0) AS other,
      ifNull(b.net_accrued, 0) - ifNull(s.net_accrued, 0) AS net_accrued,
      b.payouts AS payouts,
      b.opening_balance AS opening_balance,
      b.closing_balance AS closing_balance,
      CAST(NULL, 'Nullable(Float64)') AS for_withdraw,
      b.services AS details
    FROM (
      SELECT *
      FROM raw_ozon_finance_balance FINAL
      WHERE day >= today_msk - %(days)s
    ) AS b
    FULL OUTER JOIN ops_attr_sum AS s
      ON s.day = b.day AND s.account_id = b.account_id
  )
SELECT
  day, 'ozon' AS marketplace, account_id, fulfillment_model,
  sales, returns, commission, acquiring, logistics, reverse_logistics, storage, acceptance,
  penalties, other, net_accrued,
  CAST(NULL, 'Nullable(Float64)') AS payouts,
  CAST(NULL, 'Nullable(Float64)') AS opening_balance,
  CAST(NULL, 'Nullable(Float64)') AS closing_balance,
  CAST(NULL, 'Nullable(Float64)') AS for_withdraw,
  details, now() AS updated_at
FROM ops_attributed
UNION ALL
SELECT
  day, 'ozon' AS marketplace, account_id, fulfillment_model,
  sales, returns, commission, acquiring, logistics, reverse_logistics, storage, acceptance,
  penalties, other, net_accrued,
  payouts, opening_balance, closing_balance, for_withdraw,
  details, now() AS updated_at
FROM bal_remainder
SETTINGS join_use_nulls = 1
