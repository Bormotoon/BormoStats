# Ozon quota rollout

Defaults remain legacy. Controls are process environment variables shared by
all workers and beat. Restart services together after changing configuration.
No marketplace writes are enabled by this rollout.

- OZON_QUOTA_MODE=legacy
- OZON_QUOTA_STOCKS=enforce enables stock management
- OZON_QUOTA_ADS=enforce enables Performance
- OZON_QUOTA_ORDERS, OZON_QUOTA_FINANCE, OZON_QUOTA_CATALOG,
  OZON_QUOTA_REVIEWS, OZON_QUOTA_WRITES select additional groups.
- OZON_QUOTA_OWNER_KEYS restricts enforcement to comma-separated SHA256
  hashes of the corresponding Seller or Performance client IDs. An empty
  value selects no owners. Calculate each hash locally using
  common.ozon_policy.owner_key; never publish credentials.
- OZON_QUOTA_DB must be the same persistent local SQLite path for all
  workers and the API. Redis must be shared by all workers.
- MARKETPLACE_ACTIONS_ENABLED remains false.

Start with isolated tests and 24 hours of passive journal observation using
scripts.ozon_shadow. Review per-operation response codes, volume and predicted
waits. Deploy with legacy defaults. Verify the worker queues and UI.
Enable stocks for one owner only. Observe at least 48 hours and two scheduled
cycles, whichever takes longer. Check stock freshness, fallback and warehouse
coverage. Repeat for ads, checking confirmed spend and unallocated spend.
Expand one group at a time following the acceptance criteria in the spec.
For operations without a schedule perform two controlled read-only checks.

To roll back, set the affected group to pause, stop new dispatches and wait
for active leases to expire. Retain the SQLite state and Redis cooldown keys.
Restore legacy only after cooldowns expire and stale deliveries have been
drained. Check the next scheduled cycle, UI and materialized data. Do not
replay archived queue messages or delete Redis keys.

Performance report creation requires OZON_PERFORMANCE_ORG_ID to identify
the same Ozon organization across all its accounts. Set
OZON_PERFORMANCE_ACTIVE_CAMPAIGNS to the verified active campaign count
for that account. The default of 1 is conservative. If accounts have
different counts, configure each worker deployment accordingly before
enabling creation. Report creation reserves one slot per account and one
of five organization slots, plus one daily export per campaign. An
unknown creation outcome retains its slot for up to 24 hours. Terminal
polls release the slot. Daily reservations remain until the rolling
24-hour window expires. Other applications using the same Ozon account
consume quota outside BormoStats and may still cause 429 responses.

OZON_STOCKS_INTERVAL_SECONDS controls the minimum spacing between
/v1/analytics/stocks requests for a Seller account. Default 60 seconds.
This is a local protective setting. Ozon can still return 429 or 500.
