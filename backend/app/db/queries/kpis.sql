SELECT
  coalesce(s.marketplace, a.marketplace) AS marketplace,
  coalesce(s.account_id, a.account_id) AS account_id,
  ifNull(s.revenue_30d, 0) AS revenue_30d,
  ifNull(s.qty_30d, 0) AS qty_30d,
  ifNull(s.returns_30d, 0) AS returns_30d,
  ifNull(a.cost_30d, 0) AS cost_30d,
  ifNull(a.acos_30d, 0) AS acos_30d
FROM v_kpi_sales_30d s
FULL OUTER JOIN v_kpi_ads_30d a USING (marketplace, account_id)
WHERE (%(marketplace)s = '' OR coalesce(s.marketplace, a.marketplace) = %(marketplace)s)
  AND (%(account_id)s = '' OR coalesce(s.account_id, a.account_id) = %(account_id)s)
  AND (coalesce(s.marketplace, a.marketplace), coalesce(s.account_id, a.account_id)) IN (
    SELECT marketplace, account_id FROM dim_account FINAL WHERE organization_id = %(organization_id)s
  )
ORDER BY marketplace, account_id
LIMIT %(limit)s
OFFSET %(offset)s
