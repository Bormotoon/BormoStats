INSERT INTO mrt_finance_daily
(day, marketplace, account_id, fulfillment_model, sales, returns, commission, acquiring, logistics, reverse_logistics,
 storage, acceptance, penalties, other, net_accrued, payouts, opening_balance, closing_balance,
 for_withdraw, details, updated_at)
SELECT
  day, 'ym', account_id, fulfillment_model,
  sum(sales), sum(returns), sum(commission), sum(acquiring),
  sum(logistics), sum(reverse_logistics), sum(storage), sum(acceptance),
  sum(penalties), sum(other), sum(net_accrued), sum(payouts),
  NULL, NULL, NULL,
  sumMap(details),
  now()
FROM
(
  SELECT
    event_date AS day,
    account_id,
    fulfillment_model,
    sumIf(amount, category = 'sales') AS sales,
    sumIf(amount, category = 'returns') AS returns,
    sumIf(amount, category = 'commission') AS commission,
    sumIf(amount, category = 'acquiring') AS acquiring,
    sumIf(amount, category = 'logistics') AS logistics,
    sumIf(amount, category = 'reverse_logistics') AS reverse_logistics,
    sumIf(amount, category = 'storage') AS storage,
    sumIf(amount, category = 'acceptance') AS acceptance,
    sumIf(amount, category = 'penalties') AS penalties,
    sumIf(amount, category = 'other') AS other,
    sumIf(amount, category != 'payouts') AS net_accrued,
    sumIf(if(amount != 0, amount, -abs(payout)), category = 'payouts' AND bank_order_id = '') AS payouts,
    sumMapIf(
      map(if(service_type != '', service_type, transaction_type), amount),
      category != 'payouts'
    ) AS details
  FROM
  (
    SELECT
      f.event_date,
      f.account_id,
      f.transaction_type,
      f.service_type,
      f.amount,
      f.payout,
      f.bank_order_id,
      multiIf(
        f.fulfillment_model != '', upperUTF8(f.fulfillment_model),
        c.campaign_type != '', upperUTF8(c.campaign_type),
        'FBY'
      ) AS fulfillment_model,
      multiIf(
        f.payout != 0 OR match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'payout|выплат|перечисление продавцу'), 'payouts',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'буст\\s+продаж|продаж.*буст|boost.*продаж'), 'other',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'reverse|return.*(delivery|logistic|processing)|возвратная логист|невыкуп'), 'reverse_logistics',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'commission|(^| )fee( |$)|размещен|комисс|скидка за лояльность'), 'commission',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'acquir|agency|payment_transfer|прием.*платеж|приём.*платеж|перевод.*платеж'), 'acquiring',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'delivery|logistic|sorting|достав|складская обработка'), 'logistics',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'storage|хранен'), 'storage',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'accept|приемк|приёмк'), 'acceptance',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'penalt|штраф'), 'penalties',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'boost|буст|продвижен'), 'other',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'return|возврат'), 'returns',
        match(lowerUTF8(trim(concat(f.service_type, ' ', f.service_name, ' ', f.transaction_type))), 'sale|продаж|платеж покупателя|платёж покупателя'), 'sales',
        'other'
      ) AS category
    FROM raw_ym_finance AS f FINAL
    LEFT JOIN
    (
      SELECT account_id, anyIf(upperUTF8(campaign_type), campaign_type != '') AS campaign_type
      FROM raw_ym_campaigns FINAL
      GROUP BY account_id
    ) AS c ON c.account_id = f.account_id
    WHERE f.event_date >= toDate(now(), 'Europe/Moscow') - %(days)s
      AND lowerUTF8(trim(f.transaction_source)) != 'премия'
      AND lowerUTF8(trim(f.service_type)) != 'премия'
      AND NOT startsWith(lowerUTF8(trim(f.payment_status)), 'справочно:')
      AND positionCaseInsensitiveUTF8(f.payment_status, 'из-за отмены заказа') = 0
  )
  GROUP BY event_date, account_id, fulfillment_model

  UNION ALL

  -- Deduplicate bank order payouts: each bank order repeats on every settled transaction row.
  SELECT
    payout_day AS day,
    account_id,
    fulfillment_model,
    toFloat64(0) AS sales,
    toFloat64(0) AS returns,
    toFloat64(0) AS commission,
    toFloat64(0) AS acquiring,
    toFloat64(0) AS logistics,
    toFloat64(0) AS reverse_logistics,
    toFloat64(0) AS storage,
    toFloat64(0) AS acceptance,
    toFloat64(0) AS penalties,
    toFloat64(0) AS other,
    toFloat64(0) AS net_accrued,
    -abs(ifNull(bank_order_amount, 0)) AS payouts,
    CAST(map(), 'Map(String, Float64)') AS details
  FROM
  (
    SELECT
      f.account_id,
      f.contract_number,
      f.bank_order_date,
      f.bank_order_id,
      f.currency,
      coalesce(f.bank_order_date, min(f.event_date)) AS payout_day,
      if(
        anyIf(
          multiIf(
            f.fulfillment_model != '', upperUTF8(f.fulfillment_model),
            c.campaign_type != '', upperUTF8(c.campaign_type),
            ''
          ),
          f.fulfillment_model != '' OR c.campaign_type != ''
        ) != '',
        anyIf(
          multiIf(
            f.fulfillment_model != '', upperUTF8(f.fulfillment_model),
            c.campaign_type != '', upperUTF8(c.campaign_type),
            ''
          ),
          f.fulfillment_model != '' OR c.campaign_type != ''
        ),
        'FBY'
      ) AS fulfillment_model,
      any(f.bank_order_amount) AS bank_order_amount
    FROM raw_ym_finance AS f FINAL
    LEFT JOIN
    (
      SELECT account_id, anyIf(upperUTF8(campaign_type), campaign_type != '') AS campaign_type
      FROM raw_ym_campaigns FINAL
      GROUP BY account_id
    ) AS c ON c.account_id = f.account_id
    WHERE f.bank_order_id != ''
      AND f.bank_order_amount IS NOT NULL
      AND coalesce(f.bank_order_date, f.event_date) >= toDate(now(), 'Europe/Moscow') - %(days)s
      AND lowerUTF8(trim(f.transaction_source)) != 'премия'
      AND lowerUTF8(trim(f.service_type)) != 'премия'
      AND NOT startsWith(lowerUTF8(trim(f.payment_status)), 'справочно:')
      AND positionCaseInsensitiveUTF8(f.payment_status, 'из-за отмены заказа') = 0
    GROUP BY f.account_id, f.contract_number, f.bank_order_date, f.bank_order_id, f.currency
  )
)
GROUP BY day, account_id, fulfillment_model;
