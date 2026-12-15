-- Finance per Moscow day and account (common/finance.py): categories add up to
-- net_accrued; payouts and the opening balance are known for Ozon only.
SELECT
  day,
  marketplace,
  account_id,
  sum(sales) AS sales,
  sum(returns) AS returns,
  sum(commission) AS commission,
  sum(acquiring) AS acquiring,
  sum(logistics) AS logistics,
  sum(reverse_logistics) AS reverse_logistics,
  sum(storage) AS storage,
  sum(acceptance) AS acceptance,
  sum(penalties) AS penalties,
  sum(other) AS other,
  sum(net_accrued) AS net_accrued,
  if(countIf(payouts IS NOT NULL) > 0, sumIf(payouts, payouts IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS payouts,
  if(countIf(opening_balance IS NOT NULL) > 0, anyIf(opening_balance, opening_balance IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS opening_balance,
  if(countIf(closing_balance IS NOT NULL) > 0, anyIf(closing_balance, closing_balance IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS closing_balance,
  if(countIf(for_withdraw IS NOT NULL) > 0, anyIf(for_withdraw, for_withdraw IS NOT NULL), CAST(NULL, 'Nullable(Float64)')) AS for_withdraw,
  sumMap(details) AS details
FROM mrt_finance_daily FINAL
WHERE day BETWEEN %(date_from)s AND %(date_to)s
  AND (%(marketplace)s = '' OR marketplace = %(marketplace)s)
  AND (%(account_id)s = '' OR account_id = %(account_id)s)
  AND (marketplace, account_id) IN (
    SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
  )
GROUP BY day, marketplace, account_id
ORDER BY day, marketplace, account_id
LIMIT %(limit)s
OFFSET %(offset)s
