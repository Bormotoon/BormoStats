INSERT INTO mrt_finance_daily
(day, marketplace, account_id, fulfillment_model, sales, returns, commission, acquiring, logistics, reverse_logistics,
 storage, acceptance, penalties, other, net_accrued, payouts, opening_balance, closing_balance,
 for_withdraw, details, updated_at)
SELECT event_date, 'ym', account_id, fulfillment_model,
  sumIf(amount, category = 'sales'), sumIf(amount, category = 'returns'),
  sumIf(amount, category = 'commission'), sumIf(amount, category = 'acquiring'),
  sumIf(amount, category = 'logistics'), sumIf(amount, category = 'reverse_logistics'),
  sumIf(amount, category = 'storage'), sumIf(amount, category = 'acceptance'),
  sumIf(amount, category = 'penalties'), sumIf(amount, category = 'other'),
  sumIf(amount, category != 'payouts'),
  sumIf(if(amount != 0, amount, -abs(payout)), category = 'payouts'),
  NULL, NULL, NULL,
  sumMapIf(
    map(if(service_type != '', service_type, transaction_type), amount),
    category != 'payouts'
  ),
  now()
FROM
(
  SELECT f.event_date, f.account_id, f.transaction_type, f.service_type, f.amount, f.payout,
    if(c.campaign_type != '', upperUTF8(c.campaign_type), 'FBY') AS fulfillment_model,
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
GROUP BY event_date, account_id, fulfillment_model;
