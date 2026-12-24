SELECT
  substring(toString(toStartOfMonth(s.day)), 1, 7) AS month,
  sum(s.qty) AS qty,
  sum(s.returns_qty) AS returns_qty,
  sum(s.qty) - sum(s.returns_qty) AS net_qty,
  sum(s.revenue) AS revenue,
  if(
    countIf(s.payout IS NOT NULL) > 0,
    sumIf(s.payout, s.payout IS NOT NULL),
    CAST(NULL, 'Nullable(Float64)')
  ) AS payout,
  toUInt8(max(s.has_unconfirmed_payout) > 0 OR countIf(s.payout IS NULL) > 0) AS has_unconfirmed_payout
FROM mrt_sales_daily AS s FINAL
WHERE s.day BETWEEN %(date_from)s AND %(date_to)s
  AND (%(marketplace)s = '' OR s.marketplace = %(marketplace)s)
  AND (%(account_id)s = '' OR s.account_id = %(account_id)s)
  AND (s.marketplace, s.account_id) IN (
    SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
  )
GROUP BY month
ORDER BY month ASC
LIMIT %(limit)s
OFFSET %(offset)s
