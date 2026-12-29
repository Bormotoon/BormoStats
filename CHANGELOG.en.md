# Changelog

**English** · [Русский](CHANGELOG.md)

All notable changes to this project are documented here. The project follows
[Semantic Versioning](https://semver.org/); database migrations are listed per release.

## [Unreleased]

## [1.8.6] — 2026-12-29

**Ozon & Yandex Market API quota/queue management, Ozon balance reconciliation & CPO ingestion (migrations `0083`, `0084`), verified YM act settlements (migration `0085`), RNP finance status parity, and multi-platform GHCR Docker image releases (`linux/amd64`, `linux/arm64`).**

### Added

- **Multi-platform Docker image publishing to GitHub Container Registry (GHCR):**
  - Added `.github/workflows/release-images.yml` to automatically build and publish `ghcr.io/bormotoon/bormostats-backend` and `ghcr.io/bormotoon/bormostats-worker` for `linux/amd64` and `linux/arm64` (including Apple Silicon and ARM servers) on `v*` tags and manual `workflow_dispatch`, with OCI labels, SBOMs, and build provenance attestations (`actions/attest-build-provenance`).
  - Updated `frontend-builder` in `backend/Dockerfile` to `FROM --platform=$BUILDPLATFORM` so Vite static assets build natively without QEMU emulation.
- **PR #161 — Ozon API quota management & sync recovery (`75d1619`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — introduced centralized Ozon quota gates, job queues, and recovery (`common/ozon_gate.py`, `common/ozon_jobs.py`, `common/ozon_policy.py`, `common/ozon_report_quota.py`, `common/ozon_transport.py`, `collectors/ozon/managed_performance.py`, `workers/app/utils/ozon_dispatch.py`), `backend/app/services/ozon_sync_status.py`, `scripts/ozon_shadow.py`, Ozon quota/status display in `SyncPanel.jsx` (`frontend/src/utils/ozonSync.mjs`), `docs/ozon-quota-rollout.md`, and unit/worker tests (plus `redis-server` in CI).
- **PR #162 — Ozon CPO ingestion by orders and SKU (`ba261f4`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — added official CPO report collector `collectors/ozon/cpo_reports.py`, `common/ozon_cpo.py`, `raw_ozon_cpo_daily` table (migration `0083`), scheduled task in `workers/app/beat_schedule.py`, integration in `data_quality.py` / `history_archive.py`, and `tests/unit/test_ozon_cpo.py`.
- **PR #159 — Ozon balance reconciliation & SKU unit economics (`33a3176`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — added `common/ozon_finance_control.py`, `workers/app/utils/ozon_accrual_refresh.py`, and `raw_ozon_finance_superseded` (migration `0084`) for safe verified-day refreshes; enhanced SKU unit-economics allocation in `common/article_economics.py` / `ArticleEconomicsService`, added reconciliation notices in `Economics.jsx` + Playwright e2e `economics-reconciliation-notices.spec.js`, and expanded unit tests.
- **PR #147 — Yandex Market finance report queue, recovery & completeness tracking (`943cd54`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — added `common/ym_finance_run.py`, `common/ym_quota.py`, `workers/app/utils/ym_dispatch.py`, `workers/app/utils/ym_finance_run.py`, CLI `scripts/ym_quota_retry.py`, queue/wait visibility in `SyncPanel.jsx`, `docs/ym-finance-queue.md`, and unit/worker tests.
- **PR #145 — Yandex Market API quota display in the automatic sync cycle panel (`5d9204f`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — exposed YM report limits and remaining wait times in `SyncService` and `SyncPanel.jsx` (`frontend/src/utils/syncQuota.mjs`), with `docs/ym-sync-quota-display.md` and `tests/unit/test_sync_ym_quotas.py`.

### Fixed

- **PR #160 — Verified Yandex Market act settlements (`d5b34bf`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — added `ym_verified_service_settlements` (migration `0085`) and wired verified act settlements into `ArticleEconomicsService` and `common/ym_quota.py`, covered by `tests/unit/test_ym_verified_settlements.py`.
- **PR #157 — Continue YM sync after `NO_DATA` & preserve report history (`4fe96d9`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — `NO_DATA` responses in `collectors/ym/client.py` and `ym_collect.py` no longer halt remaining windows, and report history is persisted and displayed in `SyncService` / `SyncPanel.jsx`; covered by `test_ym_client_no_data.py`, `test_sync_ym_no_data.py`, and `test_ym_no_data.py`.
- **PR #158 — Preserve month format during ClickHouse parameter substitution (`2b3d50c`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — fixed month formatting in `backend/app/db/queries/sales_monthly.sql` and added `tests/unit/test_sales_monthly_format.py`.
- **PR #156 — RNP finance status for YM with WB/Ozon parity (`6561a36`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — extracted `backend/app/services/rnp_finance_status.py` and fixed `finance_status` calculation in `RnpService` across YM, WB, and Ozon; updated `test_rnp_finance_status.py`, `test_rnp_status_response.py`, and Playwright `ym-multi-campaign.spec.js`.
- **PR #146 — Prevent YM bonus/service double-counting, allocate SKU costs & preserve empty partitions (`a612794`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — added `common/ym_bonus_overlap.py`, updated `ArticleEconomicsService`, `FinanceYmService`, `ym_collect.py`, and `workers/app/utils/rebuilds.py`, plus `docs/ym-cost-reconciliation.md` and tests.
- **PR #144 — Coordinate YM finance, bonus & service report generation on `HTTP 420` (`6fd1405`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — coordinated report slots across `ym_collect.py` and `workers/app/utils/report_quota.py`, with `docs/ym-finance-quota.md` and `test_ym_finance_report_slots.py`.

### Infrastructure & Dependencies

- Updated dependencies and base images (Dependabot PR #148–#155): `clickhouse/clickhouse-server` `26.3.77.6 → 26.3.81.11` (#149), Python packages (`prometheus-client`, `pyyaml`, `uvicorn`, `mypy`, `ruff`, #152; `types-pyyaml`, #153; `types-python-dateutil`, #154; `curl-cffi`, #155), frontend packages (`lucide-react`, `motion`, `react-router-dom`, `@playwright/test`, `vite`, #150), `astro` in `/docs/starlight` (#151), and `actions/upload-pages-artifact` (#148).

### Migrations

- `0083_ozon_cpo_daily.sql` (+ rollback `rollbacks/0083_ozon_cpo_daily.sql`): created `raw_ozon_cpo_daily` (`ReplacingMergeTree(ingested_at)`) for atomic daily snapshots of official Ozon CPO reports.
- `0084_ozon_finance_superseded.sql` (+ rollback `rollbacks/0084_ozon_finance_superseded.sql`): created `raw_ozon_finance_superseded` to archive obsolete Ozon finance operation versions before refreshing verified days.
- `0085_ym_verified_service_settlements.sql` (+ rollback `rollbacks/0085_ym_verified_service_settlements.sql`): created `ym_verified_service_settlements` for explicitly verified Yandex Market act settlements.

## [1.8.5] — 2026-12-24

**ClickHouse OOM hardening, published AI review reply history (edit/delete), competitor price semantics & crawl observability (migration `0082`), and RNP monitoring optimization with full WB / Ozon / Yandex Market parity.**

### Added

- **Published AI review reply history with edit & delete across WB, Ozon, and YM (`4e9b363`):**
  - Added `AiReplyHistory` panel inside **Reviews → Auto-Replies** (`frontend/src/pages/Reviews.jsx`) with count selector (`5/10/20/50`), product thumbnail & title, buyer review, published AI reply, inline editing, and confirmation delete (disabled with explanatory tooltip on WB since WB API does not support deleting replies).
  - Added backend endpoints `GET /api/v1/reviews/ai-history`, `PUT /api/v1/reviews/{marketplace}/{review_id}/reply`, and `DELETE /api/v1/reviews/{marketplace}/{review_id}/reply` (WB `PATCH /api/v1/feedbacks/answer`, Ozon delete+recreate / `/v1/review/comment/delete`, YM `goods-feedback/comments` update / delete; `422` for WB deletion).
  - Extended `common/review_store.py` with `STATUS_DELETED`, `AI_REPLY_SOURCES`, and monotonic `next_reply_timestamp` so same-second edits/deletes win in `argMax`. Covered by `tests/unit/test_reviews_ai_history_and_actions.py` (WB, Ozon, YM, mixed).
- **Competitor price semantics, error taxonomy, crawl observability & Chrome extension parity (`b5a816a`, `1359bb7`):**
  - Adapted and ported from the open-source project [Vladimir-Human/ru-marketplace-mcp](https://github.com/Vladimir-Human/ru-marketplace-mcp) (MIT License) with full `wb`, `ozon`, `ym`, and mixed parity: unified `CompetitorErrorCode` (`rate_limited`, `timeout`, `transport_down`, `parser_drift`, `challenge_required`, `empty_product_shell`, `not_found`, `bad_request`, incl. WB 498), decoy-guarded price coercion (`collectors/competitor/coercion.py`), `PolitePacer` with opt-in `COMPETITOR_PARSING_ENABLED` and `COMPETITOR_CRAWL_LOGGING_ENABLED` feature flags, and optional `curl_cffi` (`requirements-competitor-parsing.txt`).
  - Added wallet/card price separation (`wb_wallet`, `ozon_card`, `yandex_pay`), updated WB (`/cards/v4/detail`, `/exactmatch/ru/common/v9/search`, `basket_for_sku`, `decode_mojibake`), Ozon (`dweb_client`, zero-PII `parse_ozon_reviews`), and YM (SSR `<noframes data-apiary='patch'>`, `OK_ZONE`, JSON-LD fallback, SmartCaptcha detection) parsers, zero-PII Russian review signal classifier (`review_signals.py`), and fake-discount / price-outlier detector (`price_signals.py`).
  - Added crawl observability API endpoints (`GET /api/v1/competitors/crawl-stats`, `/api/v1/competitors/crawl-logs`, `/api/v1/competitors/review-signals`) and enriched `/api/v1/plugin` overlay with `price_wallet_rub`, `price_wallet_kind`, `source_tier`, and `fake_discount` flags.
  - Updated `browser_extension/{content,background}.js` and `/api/v1/extension` with decoy-guarded DOM extraction (`wb_wallet` / `ozon_card` / `yandex_pay`), badge rendering, and mirroring into `raw_competitor_prices` (`source_tier='browser_extension'`) and crawl observability tables.

### Improved

- **PR #142 — RNP monitoring optimization (`a61ecea`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — `RnpService` now reuses a single `TaxSettingsService` per request and indexes daily rows (`orders_sku`, `sales_sku`, `adj_sku`, `ads_sku`, `profit_sku`) once by `(marketplace, account_id, product_id)` while preserving iteration order, account totals, and 4-mode parity (`wb`, `ozon`, `ym`, `all`). Documented in `docs/performance.md`.

### Fixed

- **PR #141 — ClickHouse aggregate alias collision in YM ads for RNP (`244ea5e`):** thanks to external contributor [@zap-ai-ru](https://github.com/zap-ai-ru) — renamed `max(market_sku) AS mapped_sku` in `RnpService`, resolving `HTTP 500` / `ILLEGAL_AGGREGATION (184)` on ClickHouse 26.x when querying Yandex Market or all marketplaces.
- **ClickHouse OOM protection (`Code 241 MEMORY_LIMIT_EXCEEDED`, `293b16a`):** added `infra/docker/clickhouse/config.d/memory.xml` (bounded caches `mark_cache_size=256 MiB`, `index_mark_cache_size=64 MiB`, `uncompressed_cache_size=64 MiB`, `max_server_memory_usage_to_ram_ratio=0.85`, disabled high-overhead diagnostic `*_log` tables, 3-day `query_log` TTL) and `infra/docker/clickhouse/users.d/memory.xml` (512 MiB spill-to-disk, `do_not_merge_across_partitions_select_final=1`, `join_algorithm=auto`); raised default `CLICKHOUSE_MEMORY_LIMIT` from `2g` to `4g` (`reservation 1g`) in `docker-compose.yml` and `.env*.example`; added `tests/unit/test_clickhouse_memory_config.py`.
- **HTTP 500 on `/api/v1/sales/monthly`, `ILLEGAL_AGGREGATION` in economics & 500 log diagnostics (`c8c98bd`):** replaced bare `%Y-%m` in `sales_monthly.sql` with `substring(toString(toStartOfMonth(s.day)), 1, 7)` to avoid Python pyformat collision across all marketplaces; renamed `max(market_sku) AS mapped_market_sku` in `article_economics_service.py`; added `structlog.processors.format_exc_info` in `logging.py` and enriched `unhandled_exception_handler` with `request_id`, `route`, `exception_type`, and redacted `query_params`; registered `competitor_observability` router; added `tests/unit/test_http500_fixes_and_logging.py`.
- **Auto-learn verified YM `partnerId` from finance & humanize sync status reasons (`7eec6e2`):** `_load_ym_partner_directory` enriches unambiguous `partnerId → account_id` mappings from verified `raw_ym_finance FINAL` rows (never overriding explicit `YM_PARTNER_MAP` or `raw_ym_campaigns`); added `SYNC_REASON_LABELS_RU` and `_humanize_sync_error` in `SyncService` across WB, Ozon, and YM while preserving machine-readable reason codes. Covered by `test_ym_partner_directory_learning.py` and `test_sync_error_humanization.py`.

### Migrations

- `0082_competitor_price_semantics_and_quality.sql` (+ rollback `rollbacks/0082_competitor_price_semantics_and_quality.sql`): added `price_wallet_rub`, `price_wallet_kind`, and `source_tier` columns to `raw_competitor_prices` and `mrt_competitor_daily`; created `raw_competitor_crawl_runs` (TTL 90d) and `raw_competitor_crawl_logs` (TTL 30d).

## [1.8.2] — 2026-12-23

**Major reliability, security, taxation, and 3-platform parity release (WB / Ozon / Yandex Market): resolves all 6 systemic production error patterns, adds per-account tax settings (migration `0080`), hardens YM routing/quota/resume (`united-netting`, `shows-sales`, `united-marketplace-services`), enforces tenant-scoped `sys_task_runs`, fail-safe bidder & Ozon CIS guards, stable `ReplacingMergeTree` keys, and end-to-end `Europe/Moscow` boundaries (migration `0081`).**

### Security

- **Tenant & account isolation for `sys_task_runs` (`93d469a`):** added shared `common/task_runs.py` (`run_matches_accounts`, `query_scoped_task_runs`) enforcing strict `(marketplace, account_id)` scoping across all 7 backend services (`pnl`, `daily_pnl`, `article_economics`, `finance_ym`, `ads`, `rnp`, `sync`), eliminating cross-tenant status leakage and `"default"` account collisions across marketplaces.
- **Dependency & CVE updates (`608f906`, `027fa79`, `17869f7`):** bumped `es-toolkit` to `1.54.0` in `/frontend` (PR #139) and added `css-select`/`domutils` overrides in `docs/starlight` (fixing CVE-2026-145158..145168).

- **`SEC-01`:** added tenant authorization check to `/api/v1/plugin/product/{marketplace}/{product_id}` (`wb`, `ozon`, `ym`) and added `FINAL` to `raw_competitor_prices` / `raw_competitor_search` queries.
- **`SEC-02`:** changed `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS` default to `false`, rejected it in `prod`/`stage`, and added mandatory DNS validation plus IP-pinning blocking link-local / cloud metadata (`169.254.0.0/16`) and `0.0.0.0/8` across all outbound BormoBridge requests (`follow_redirects=False`).
- **`SEC-03`:** expanded Nginx `zone=sensitive` rate-limit regex to `/api/v1/(auth|admin|organizations|users|integrations|marketplace-credentials|bridge)(/|$)`; replaced `--forwarded-allow-ips "*"` with `${UVICORN_FORWARDED_ALLOW_IPS}`.
- **`SEC-04` / `IMP-04`:** hardened `.gitignore` (keys/dumps/XLSX), replaced blocking Redis `SAVE` with `BGSAVE` + `LASTSAVE` polling in `scripts/backup.sh`, and required `BACKUP_GPG_RECIPIENT` in `prod` (unless `ALLOW_UNENCRYPTED_BACKUP=1`).
- **`CODE-05`:** extracted `sanitize_error_message()` into `collectors/common/redaction.py`, wired into `workers/app/utils/runtime.py:log_task_run()` and `SyncService`.

### Fixed

- **PR #138 — YM CSV validation & bonus identity (`fae24f3`, `7383ec6`):** thanks to external contributor [@mightlorgan](https://github.com/mightlorgan) — `united-netting` CSV column validation with `doublequote=True`, bonus transaction identity preservation, and ad spend accuracy.
- **Per-account tax settings & tax parity fixes (`476335b`, `6201e9f`):**
  - Added `dim_tax_settings` (migration `0080`), API, and Taxes UI supporting per-account regimes (USN Income / Income-Expense / OSNO / VAT) across `wb`, `ozon`, and `ym`.
  - In `ArticleEconomicsService`, moved open-month profit-based tax (`usn_income_expense`/`osno`) recalculation **after** COGS, ad, and expense resolution, forwarded actual `cogs_method` (`flat`/`fifo`/`weighted_avg`), stopped leaking Ozon CIS fields/notes into WB/YM, and deduplicated `LEFT JOIN raw_ym_offer_mappings` via `GROUP BY` (also in `RnpService`).
  - In `DailyPnlService` and `PnlService`, added cascading daily tax allocation weights (`buyer → revenue → qty`) so zero `buyer_price` on YM never drops confirmed monthly tax, removed YM-only fabricated `stg_sales.payout` fallback, included `account_id` in `is_filtered_for_loans`, replayed Ozon CIS buyouts from `replay_start` for FIFO/WA, checked `stg_sales` even when `cogs_rub == 0`, and switched `today` to `moscow_today()`.
  - In `FinanceYmService`, summed `opening`/`closing`/`for_withdraw` per account, required all active marketplaces to have known payouts before computing mixed-mode `debt_delta`, evaluated mixed-mode `finance_status` per marketplace, and fell back to `raw_ozon_finance_ops` per account in `operations()`.
- **Routing, quota coordination & 3-platform retry parity (`656a5e1`, `7855c26`, `93d469a`):**
  - Separated ID spaces (`businessId`, `partnerId`, `campaignId`, `saleCampaignId`, `orderId`, `sku` vs `product_id`) in YM parsers and `ozon_stocks_snapshot`; normalized scientific notation (`E8`/`E10`) for `offer_id`, multi-shop `shop_id`, and Ozon `sku_ad_reports`.
  - Added atomic Redis Lua `ReportQuotaCoordinator` (zero tokens in keys/logs), persistent `ShowsSalesCheckpointStore`, reconciled routing counters, and `partial` status without watermark advance for YM `united-netting` and `united-marketplace-services`; tracked real `rejected` counts and `all_rows_rejected_or_filtered` in WB/Ozon finance collectors.
  - Unified rate-limit retry handling across WB, Ozon, and YM: finite retry budget (`rate_limit_budget_exhausted`), `reset_rate_limit_budget` on success, `date_from`/`date_to` on all rate-limit tasks (fixing `TypeError`), `max_attempts=1` on YM `POST /generate` and Ozon `fbo_stocks`, removed 65s blocking sleep, added 429 handling to `wb_ads_daily` and `ozon_sku_ad_reports_daily` (with per-batch ClickHouse insert before marking completed), and added `X-Ratelimit-Reset` / HTTP-date `Retry-After` parsing.
  - **Fail-safe guards:** added `BidderDataUnavailableError` in `bidder.py` (safely skips rules on ClickHouse outage instead of disabling A/B hold, spend, turnover, and margin guards) and `OzonCisDataError` in `ozon_cis_service.py` (prevents CIS double-counting on deduplication failure).
  - **PK stability, multi-format & `Europe/Moscow`:** unified YM bonus `transaction_id` across parsers and status transitions, removed volatile `source_row_num`/`act_date` from `service_row_id`, replaced positional `idx + 1` in `ozon_realization_monthly` with deterministic `UInt32` key, aggregated duplicate `(day, campaign_id, sku)` in `ozon_sku_ad_reports` (plus `ordersMoney` and space-formatted ints), rejected empty `accrual_id=""`, made `AtomicOzonReportImporter` digest order-independent, enforced `doublequote=True` across all YM CSV reports, normalized XLSX `\n` headers & Excel serial dates, and converted Ozon/YM timestamps to `Europe/Moscow`.
  - **Service parity:** per-account `finance_empty_with_orders`, `moscow_today()`, and per-account retry metadata in `SyncService`; `services.applicable=False` without YM accounts in `AdsService`; preserved YM business-level watermarks in `FreshnessService`.

- **`CODE-01`:** added thread-safe `ThreadLocalChClient` sharing one `urllib3.PoolManager` in `backend/app/db/ch.py` and `backend/app/core/deps.py`.
- **`CODE-02`:** fixed TDZ `ReferenceError: taxDisabled` in `frontend/src/pages/Economics.jsx`.
- **`DATA-01` / `IMP-03`:** added `common/dates_msk.py` (`MOSCOW_TZ`, `moscow_today`, `to_moscow_date`, `parse_wb_moscow_ts`, `next_updated_at`); eliminated WB `-1` day shifts and `+3h` watermark jumps.
- **`DATA-03`:** added explicit `'Europe/Moscow'` to all SQL `toDate(...)` calls (`ozon_finance_to_stg.sql`, `ozon_sales_to_stg.sql`, `mrt_competitor_*.sql`, `serp_to_mrt.sql`).
- **`FIN-01`:** unified ad accounting invariant across `wb`, `ozon`, `ym` in `mrt_pnl_monthly.sql`, `DailyPnlService`, and `PnL.jsx` (`ads_in_accrued_rub`, `ads_unaccounted_rub`, `gross_profit_rub`, `operating_profit_rub`).
- **`FIN-02`:** fixed `ad_direct_in_f` sign convention in `common/article_economics.py`.
- **`FIN-03` / `FIN-04`:** added `ev.account_id` to `sku_token`, restored value conservation in `weighted_avg` (including returns), excluded `in_transit` batches, and added chronological FIFO/WA replay from `min(batch_date)` in `PnlService`, `DailyPnlService`, and `ArticleEconomicsService`.
- **`FIN-05`:** added `ASOF LEFT JOIN dim_offer_cost_history FINAL` by `(organization_id, offer_id)` and `day >= effective_day` in `mrt_profit_daily.sql` and `mrt_pnl_monthly.sql`; wired historical `on_day` cost lookup into `ozon_cis_service.py` and `ArticleEconomicsService`.
- **`FIN-06`:** included EAEU/CIS buyouts (`buyer_cis`) in Ozon tax base in `PnlService` and `DailyPnlService`.
- **`FIN-07`:** supported WB sales/return storno rows, `qty=0`, and `snake_case` payloads in `collectors/wb/parsers.py`, `common/article_economics.py`, `PnlService`, and `DailyPnlService`.
- **`FIN-08`:** added `frontend/src/utils/taxCalc.js` (1% contribution deduction over 300k RUB with Art. 430 NK RF caps and employee toggle), switched `Taxes.jsx` to `/api/v1/pnl/daily` for sub-month ranges, and added RU/EN i18n keys.
- **`FIN-09`:** fixed `MODE_MARGIN` formula in `workers/app/tasks/repricer.py` (`breakeven * (1 - c) / (1 - c - m)`).
- **`FIN-10`:** changed `actual > 0` / `os.fee > 0` checks to `IS NOT NULL` in `ym_sales_to_stg.sql` and `mrt_price_current.sql`.
- **`FIN-11`:** hardened `allocate_amount` in `common/finance.py` (clamp negative weights, zero-safe fallback, remainder on last positive weight).
- **`FIN-12`:** switched ABC thresholds to prior-cumulative rule and net revenue (`revenue - returns_rub`) in `mrt_abc_xyz_daily.sql` and `common/article_economics.py`.
- **`FIN-13`:** fixed closed-day pacing in `common/rnp_math.py`; `bidder.py` and `bidder_service.py` now evaluate pacing against closed `yesterday`.
- **`FIN-14`:** guarded `UInt32` quantities in `mrt_profit_daily.sql` and switched `bal_remainder` to `FULL OUTER JOIN` in `mrt_finance_daily_ozon.sql`.
- **`FIN-15`:** included financing interest payouts in `pnl_dds_bridge` (`balance_sheet_service.py`), exposed `excluded_loan_interest_rub` in `DailyPnlService`, and rendered a notice banner in `PnL.jsx`.
- **`DATA-02` / `DATA-04` / `DATA-05` / `DATA-06`:** removed pre-delete from all `transforms.py` and `marts.py` rebuilds in favor of atomic partition swaps via staging tables (`atomic_replace_partitions` extending to `toStartOfMonth(...)`) and insert-then-delete for snapshots (`mrt_abc_xyz_analysis`, `mrt_supply_planning_daily`); added `FINAL` to `mrt_competitor_*.sql`/`serp_to_mrt.sql`; added `watermark_ts DESC` tie-breaker in `watermarks.py`; wired `common.dates_msk.next_updated_at` across all 10 mutable backend services (`rnp`, `pnl`, `pim`, `repricer`, `organization`, `bidder`, `notes`, `adjustments`, `cashflow`, `supply_batch`).
- **`API-01` / `API-02` / `API-03`:** grouped WB minus-phrases per `(marketplace, account_id, campaign_id)` and guarded `_load_turnover_days` against empty stock snapshots (`row_cnt == 0`) in `bidder.py`; scheduled nightly 45-day deep finance resync for `wb`, `ozon`, and `ym` in `beat_schedule.py`; extracted shared `AccountCircuitBreaker` in `marketplace_actions.py` (immediate trip on HTTP `401`/`403` and 3 consecutive `429`/`5xx` failures) for `bidder.py` and `repricer.py`.
- **`CODE-03` / `CODE-04`:** added `is_ch_schema_missing_error()` in `backend/app/db/ch.py` so `BalanceSheetService` and `RnpService` only suppress missing optional tables/columns (`UNKNOWN_TABLE`) while propagating DB/network outages instead of silent `0 RUB`; fixed `/api/v1/kpis` (`r.items`) unpacking and `failedWidgets` alert in `Dashboard.jsx`; exposed `returns_rub`, `net_revenue_30d`, and net-revenue `acos_30d` in `mrt_sales_daily.sql`, `v_kpi_sales_30d`, `kpis.sql`, `sales.sql`, `KPIs.jsx`, and `Sales.jsx`.

### Added

- **`IMP-01`:** added Golden Ledger invariant suite `tests/unit/test_financial_invariants.py` (`fifo`/`weighted_avg` value conservation, `date_from` invariance, historical CIS cost, `in_transit` exclusion, multi-account isolation, `allocate_amount`, `is_ch_schema_missing_error`, `next_updated_at`) plus worker tests for `atomic_replace_partitions`, `AccountCircuitBreaker`, and `_load_turnover_days` in `tests/worker_suite/test_marts_cache.py`.
- **`IMP-02`:** added `zero_finance_with_sales` check in `workers/app/utils/data_quality.py`, `ZeroFinanceWithSales` alert in `infra/monitoring/prometheus/alerts.yml`, and rule unit test in `alerts.test.yml`.
- **`IMP-05`:** added composite `GET /api/v1/dashboard/summary` endpoint (`backend/app/api/v1/dashboard.py`) and wired it into `frontend/src/pages/Dashboard.jsx` with automatic fallback.
- **`TECH-XLSX`:** extracted shared stdlib XLSX writer into `common/xlsx_writer.py` (removing ~28 KB of duplication across 6 services).
- **Systemic incident-pattern contract tests (`5eecabb`):** added [INCIDENT_PATTERNS_AND_CHECKS.md](INCIDENT_PATTERNS_AND_CHECKS.md), `tests/unit/test_incident_patterns_contract.py`, and `tests/worker_suite/test_incident_patterns_worker_contract.py` (including AST inspection of every WB/Ozon/YM `@shared_task` with rate-limit retries, ID separation, tenant-scoped `sys_task_runs`, fail-safe bidder/CIS guards, PK stability, and Moscow day boundaries).

### Migrations

- `0079_schema_hardening_and_ttl.sql` (+ rollback `rollbacks/0079_schema_hardening_and_ttl.sql`): added `mrt_sales_daily.returns_rub`, updated `v_kpi_sales_30d` (`returns_rub_30d`, `net_revenue_30d`), upgraded `mrt_profit_daily` to `ReplacingMergeTree(updated_at)` via `EXCHANGE TABLES`, and added TTL policies on `raw_serp_positions` (90d), `raw_competitor_prices` (180d), `raw_competitor_search` (90d), and `raw_competitor_price_tracker` (180d).
- `0080_tax_settings.sql` (+ rollback `rollbacks/0080_tax_settings.sql`): added `dim_tax_settings` for per-account tax regimes, rates, and VAT configuration (`organization_id`, `marketplace`, `account_id`).
- `0081_msk_finance_and_pk_hardening.sql` (+ rollback `rollbacks/0081_msk_finance_and_pk_hardening.sql`): migrated `stg_finance_ops.day` to `MATERIALIZED toDate(operation_ts, 'Europe/Moscow')` for full parity with `stg_sales`, `stg_orders`, and `stg_stocks`.

## [1.8.1] — 2026-12-20

**Expanded bilingual onboarding tours for v1.7.5–v1.8.0 sections, full RU/EN README refresh with 36 regenerated screenshots, GitHub Wiki launch with beginner guides for all 27 sections, and `.dockerignore` fix (no new DB migrations).**

### Added

- **Expanded interactive page tours (RU/EN) across new & updated sections (`c303b2a`):**
  - Added shared `data-tour="fulfillment"` anchor in `FulfillmentModelFilter.jsx` and tour step automatically attached to Stocks, Sales, Economics, and P&L.
  - Added `data-tour` anchors and bilingual walkthrough steps for **Operational RNP** (`windows`, `sku-monitoring`), **Cashflow & Payment Calendar** (`summary`, `activities`, `calendar-horizon`), **Management Balance Sheet** (`assets-liabilities`), **Stocks & Landed Cost / FIFO Batches** (`stocks-tabs`, `cogs-method`, `sync-bridge`, `excel-supplies`), **Smart Ad Bidder v2** (`tabs`, `mode`, `simulate`), **Multi-tab Ads** (`attribution`, `sources`, `tabs`, `excel`), **Double ABC/XYZ + GMROI** (`filters`), **Economics v2** (`recognition`, `full-export`), and **Funnel Before/After**.
- **RU/EN README refresh & 36 regenerated screenshots (`2ebf1b5`):**
  - Updated [`frontend/scripts/readme-screenshots.mjs`](frontend/scripts/readme-screenshots.mjs) with new `rnp`, `cashflow`, and `balance` pages, v1.8.0 mocks for `ads/overview`, `bidder` v2, and double `abc-xyz` (including `marketplace=all` handling), `SCREENSHOT_PAGES` support, and Vite 8 `--bypass-lock`.
  - Regenerated all 36 screenshots (`docs/screenshots/{ru,en}/*.png`), updated the README gallery, API endpoint overview, environment variables (`BormoBridge`, YM multi-Campaign ID), migration/test counts (`0001–0078`, `800+`), zero-host-dependency Quick Start, and Starlight documentation link in `README.en.md`.
- **GitHub Wiki (17 pages):** initialized and published the official repository Wiki, including 5 beginner-friendly guides covering all 27 BormoStats sections with practical seller scenarios and examples.

### Changed & Fixed

- **Docker build:** ignored nested `node_modules` and `dist` directories in `.dockerignore` (`b16d255`).
- **Documentation & release process:**
  - Synced and expanded the full release changelog (`v1.0.0`–`v1.8.0`) covering all fixes, PRs `#129`–`#138`, and security updates (`3d53267`).
  - Documented mandatory RU/EN CHANGELOG update policy for every versioned release in [`AGENTS.md`](AGENTS.md) (`7b86aa1`).

### Migrations

- No new ClickHouse migrations (current schema remains `0001`–`0078`).

## [1.8.0] — 2026-12-20

**Mega-release: Operational RNP & Plan-Fact Pacing (Wave 1), Smart Ad Bidder v2 across WB/Ozon/YM (Wave 2), CFO Financial Suite with Cashflow/Balance/FIFO (Wave 3), plus TZ 2.0/3.0 Finance & Ads Parity (migrations `0068`–`0078`).**

### Added

- **Wave 1 — Operational RNP, Plan-Fact Pacing, Double ABC+GMROI & Hypotheses (migrations `0070`–`0072`):**
  - **Sales Plans, Pacing & Daily RNP Pulse Matrix (`/#/rnp`, `/api/v1/rnp/*`):** pure pacing math (`common/rnp_math.py`), `/plans`, `/copy-previous`, `/autofill`, `/monitoring`, `/pulse` (daily SKU & account matrix with order-level and buyout-level ACOS/DRR), and 4-sheet XLSX export `/api/v1/rnp/export.xlsx`.
  - **Double ABC (Revenue × Margin) + `ROI` & `GMROI` (`/#/abc-xyz`, `GET /api/v1/abc-xyz/export.xlsx`):** 11 additive columns on `mrt_abc_xyz_analysis` (revenue × margin classes with loss marker `D`, stock valuation, 60d COGS & net profit, `ROI`, `GMROI`, `gmroi_annualized`, turnover days) plus margin-drainer quick filters.
  - **Before/After Funnel Comparison (`GET /api/v1/funnel/compare`):** compare any two periods with absolute and percentage deltas across funnel steps and linked product hypotheses on `Funnel` and `OzonFunnel`.
  - **Product Hypotheses & Notes Journal (`/api/v1/notes`, `/api/v1/notes/timeline`):** `dim_product_notes` (including `ab_hold_enabled` hook for Bidder v2) overlaid on Ads, Funnel, and RNP views.
  - **SKU-level External Ads & Self-Buyouts (`/api/v1/adjustments`, CSV/XLSX bulk import):** `dim_sku_adjustment` integrated into `ArticleEconomicsService`, `DailyPnlService`, and `PnlService`, splitting `organic_revenue_rub` and `self_buyout_revenue_rub` without double-counting and preserving exact cent-level parity when no adjustments exist.
- **Wave 2 — Smart Ad Bidder v2 across WB, Ozon & Yandex Market (migrations `0073`–`0075`):**
  - **Deterministic Algorithmic Core (`common/bidder_engine.py`, `bidder_forecast.py`, `bidder_clusters.py`):** adaptive windows `(7, 14, 30, 60, 90)` + Bayesian CTR/CR smoothing, hierarchical `DRR → CPO` controller grounded in actual order value and unit margin, RNP plan pacing (`resolve CPO`), 7×24 schedules, `standby_bid`, out-of-stock turnover guard, `A/B Hold` mode, and `FULL/PFO/GAP` cluster lifecycle with auto-minus rules, cooldowns, and protective pauses.
  - **3-Marketplace Write Adapters & Browser Extension v1.4.0:** new `OzonAdsActionsClient` (Ozon Performance CPC/CPM bids, daily budget, pause/resume), extended WB cluster/minus-phrase client (`wb_ad_clusters_daily`), YM boost % parity; `browser_extension` v1.4.0 separating `organic_position` vs `ad_position` and competitor SERP positions (`raw_serp_positions`).
  - **Explainable Decision Memory & Bidder v2 UI (`/#/bidder`, `fct_bidder_decisions`):** full `reason_code`/`reason_human` & metrics snapshots, `dry_run=true` default, kill switch, strategy builder, 7×24 schedule grid, cluster table, decision timeline, and `A/B Hold` badges.
- **Wave 3 — CFO Financial Suite (migrations `0076`–`0078`, `Owner`/`Admin` RBAC):**
  - **Batch Landed Cost / FIFO / Weighted Avg (`/api/v1/supplies`, tab in `#/stocks`):** `dim_supply_batch`, `common/cogs_resolver.py` (`flat` default for 100% backward compatibility, plus `fifo` and `weighted_avg` with return restoration and `BormoBridge` sync with BormoSklad).
  - **Cashflow (DDS), Payment Calendar & Loans (`/#/cashflow`, `/api/v1/cashflow/*`, `workers/app/tasks/cashflow.py`):** cash accounts (`dim_cash_account`), ledger with automatic WB/Ozon/YM payout sync and CSV/1C import, 30/60/90-day cash projection with **cash-gap detection** and Telegram alerts, and loan/investment schedules (`common/financing_math.py`: interest booked to P&L, principal + interest booked to Cashflow).
  - **Management Balance Sheet (`/#/balance`, `/api/v1/balance/*`):** consolidated assets (cash + WB/Ozon/YM receivables + inventory at landed cost across MP warehouses, own stock, and in-transit), liabilities (loans + accrued unpaid taxes/VAT), equity, 12m EBITDA, capitalization (`k × EBITDA`), team efficiency KPIs, and multi-sheet XLSX export.
- **TZ 2.0/3.0 Finance & Ads Parity (migrations `0068`–`0069`):**
  - YM bank payment orders, bank-order deduplication & agent reports (`0068`), 3-marketplace empty-finance guards (`empty_*_with_sales`), non-sale order & return bonus fixes, `recognition_mode` (`operations` / `delivery`), multi-sheet Economics export with `Operations` sheet, and upgraded Finance summary.
  - Business-wide shows-boost dual datasets & shop/campaign services split (`0069`), `AdsService` overview, 6-sheet Ads XLSX export, null-safe DRR, multi-tab Ads view with full WB / Ozon / YM parity, and TZ 2.0/3.0 acceptance suites.

### Changed & Fixed

- **Yandex Market & Migrations:**
  - Validated united-netting CSV exports and preserved bonus transaction identity (#138).
  - Fixed migration `0067` rollback aggregation and YM worker edge cases.
- **Strict 4-mode parity (`wb`, `ozon`, `ym`, combined `all`):** enforced across all new and updated APIs, UI views, and XLSX exports with zero single-marketplace terminology leaks; platform-unique mechanics return `null` / `—` / `"N/A"`.
- **Guided tours & E2E:** expanded interactive tours to all 27 pages and added Playwright specs `rnp-wave1.spec.js`, `bidder-v2.spec.js`, and `finance-wave3.spec.js` (28 E2E scenarios).
- **Security, Dependencies & Infrastructure:**
  - Waived `CVE-2026-147483` pending the upstream Python 3.16 fix.
  - Updated dependencies and container images: `lucide-react` `0.460.0 → 1.93.0` (#135), `frontend-minor` (#134), `python-minor` (#137), `docs-minor` Starlight (#136), `github/codeql-action/upload-sarif` (#129), `redis` `8.12.1 → 8.12.2` (#131), `nginx` (#130), and `python` base images for `backend` (#132) and `workers` (#133).
  - Added external PR attribution rules and mandatory 3-marketplace parity policy; git-ignored `docs/collaborators`.
- **Code quality & test stabilization:** fixed `mypy` strict errors in `finance_ym_service.py` and `article_economics_service.py` (0 errors across 233 files), stabilized `test_history_store.py`, `test_ym_multi_campaign_workers.py`, `test_ym_ads_acceptance.py`, and `smoke.spec.js`, and formatted all 459 Python files with `ruff`.

### Migrations

- `0068_ym_finance_bank_orders_and_agent_reports`: YM bank payment orders, deduplication, and agent reports.
- `0069_ym_ads_parity_and_services`: dual shows-boost datasets and shop/campaign services split.
- `0070_abc_margin_gmroi_and_notes`: 11 double ABC (revenue × margin) / `ROI` / `GMROI` columns and `dim_product_notes`.
- `0071_sku_adjustments_external_ads_buyouts`: `dim_sku_adjustment` for SKU-level external ads and self-buyouts.
- `0072_sales_plans_rnp`: sales plans and RNP pulse matrix tables.
- `0073_bidder_v2_rules_and_schedules`: Bidder v2 rules and 7×24 schedules.
- `0074_ad_clusters_and_serp_ext`: `wb_ad_clusters_daily` and extended `raw_serp_positions`.
- `0075_bidder_decision_memory`: explainable decision audit table `fct_bidder_decisions`.
- `0076_supply_batches_landed_cost`: `dim_supply_batch` (Landed Cost / FIFO / Weighted Avg).
- `0077_cashflow_calendar_and_loans`: `dim_cash_account`, payment calendar, and loans/investments.
- `0078_balance_sheet_snapshots`: management balance sheet snapshots.

## [1.7.5] — 2026-12-16

**End-to-end fulfillment model slice (`FBO/FBW/FBY` | `FBS` | `DBS/rFBS`), Yandex Market multi-Campaign ID (#128), WB/Ozon seller warehouses, and Unit Economics v2.**

### Added

- **End-to-end `fulfillment_model` slice & filter (WB + Ozon + YM, migration `0067`):**
  - Canonical `common/fulfillment.py` contract, `fulfillment_model` column in `stg_orders` / `stg_sales`, and `ORDER BY` key extension in `mrt_sales_daily`, `mrt_finance_daily`, `mrt_profit_daily`, and `mrt_pnl_monthly` (with lossless rollback).
  - Marketplace-native extraction: `warehouseType` / `srid` / `raw_wb_warehouses` for WB, `delivery_schema` / `raw_ozon_postings` plus category breakdown (`logistics`, `reverse_logistics`, `acquiring`, `penalties`) for Ozon, and `raw_ym_campaigns` for YM.
  - Filtering and `QueryCache` key isolation across `/api/v1/stocks/current`, `/api/v1/sales/daily`, `/api/v1/economics`, `/api/v1/economics/operations`, `/api/v1/pnl`, `/api/v1/pnl/daily`, and CSV exports.
  - Strict conservation (`FBO + FBS + DBS + unattributed == All`): account-wide deductions, ads, and `dim_additional_expense` are never duplicated across models and are surfaced via `excluded_unattributed_rub`.
  - Shared `FulfillmentModelFilter` & `FulfillmentModelBadge` components (URL-synced) across Stocks, Sales, Economics, and PnL.
- **Yandex Market multi-Campaign ID (#128):**
  - Comma-separated Campaign IDs in `YM_CAMPAIGN_ID` (`FBY`, `FBS`, `DBS`, `Express` under one `Business ID`), API campaign discovery, account switcher UI, and anti-duplication guards.
- **WB & Ozon seller warehouses + FBS/rFBS stock parity (migration `0066`):**
  - `raw_wb_warehouses` and `raw_ozon_warehouses` directories, FBS/rFBS stock collection, and server-side warehouse ownership checks on stock push.
- **Unit Economics v2 (migration `0065`):**
  - Per-SKU operation drill-down (`/api/v1/economics/operations` + modal), historical COGS, confirmed-zero COGS, and 3-marketplace coverage status parity.

### Changed & Fixed

- **Settings workspace:** moved Settings from the sidebar into `#/settings` with updated guided tours, YM localization, and E2E tests.
- **Economics & reconciliation parity (TZ 1.3 & Ozon TZ 1.0):** unified `reconciliation_status`, YM netting/returns and `commission_rf` parity, refined `netting_bonuses` fallback and campaign ID filtering; added Ozon TZ 1.0 acceptance suite (Tests 01–08), 3-marketplace parity matrix, and XLSX XML tests; documented YM multi-Campaign ID support (`FBY`/`FBS`/`DBS`/`Express`) and env templates.
- **Reliability & correctness:** enforced strict `N:1` `LEFT JOIN`s in SQL transforms/marts, multi-model aggregation in `finance_daily.sql` and `funnel.py`, and full column rendering in `Sales.jsx`.

### Migrations

- `0065_economics_v2_precision`: Unit Economics v2 precision and Ozon source audit.
- `0066_wb_ozon_warehouses_and_fbs_parity`: WB/Ozon seller warehouse directories, `fulfillment_model`, and FBS/rFBS stock parity.
- `0067_fulfillment_model_analytics_parity`: end-to-end `fulfillment_model` slice across staging transforms and analytics marts.

## [1.7.0] — 2026-12-12

**Bilingual interactive page tours with progress tracking, sidebar/table/select UX polish, Yandex Market unit economics (TZ 1.3), and API/export security hardening.**

### Added

- **Guided page tours (#127 + follow-up):**
  - Step-by-step Russian and English walkthroughs on the sign-in screen and all 23 sections powered by lazy-loaded `Guide.js 0.1.0` (MIT), role-aware and read-only, with `prefers-reduced-motion`, background `inert` isolation, and focus restoration.
  - Keyboard controls: `?` opens the tour menu outside inputs, `←`/`→` navigate steps, `Esc` exits; the launcher can be hidden per browser and restored via **Settings → Show tour button**.
  - Browser-local completion tracking (`Completed: X of 23` in `localStorage`, no PII), **Done** badge, replay button, and progress reset.
  - Automated tour integrity & static HTML safety unit tests (`guide.test.mjs`) and expanded Playwright E2E coverage (18 tests).
- **Quick warehouse link:** **Open warehouse** button in the header when BormoBridge is connected (opens BormoSklad in a new tab).
- **Unified `<select>` styling:** consistent single-select styling across the app (including tables and the date picker) with progressive `appearance: base-select` and native fallback.

### Changed & Fixed

- **Yandex Market unit economics (TZ 1.3):** implemented pre-netting service base, bonus contour (`bonus_accrued_rub`, `bonus_netted_rub`), order-subtype coverage, stable netting `tx_id` generation, deduplication, locks, and coverage status reporting.
- **Sidebar, table, and History UX (#127):**
  - Independent scrolling for sidebar settings and container-responsive field layout (`@container`) in `BormoSkladBridgeCard`.
  - Translated `sales`/`stocks` dataset labels and null-safe summary rendering in History.
  - Viewport-contained table scrolling in Pricing on desktop, inset scrollbars inside rounded `DataTable` containers, and `6px` scrollbar spacing beside P&L values.
  - Updated Russian and English Starlight guides for page tours and BormoSklad setup.
- **API & export security:**
  - Disabled HTTP caching of API responses (`Cache-Control: no-store`) while preserving security headers on error responses (#126), plus hardened `X-Request-ID` fallback.
  - Extended CSV/spreadsheet formula-injection protection across headers and rows (#125) with stricter numeric checks.
- **Production & infra fixes:** resolved funnel SQL, bridge worker import, WB Adverts v3, `llama.cpp` Redis DNS, `host-gateway` compose override wiring, `ruff` formatting, and a `mypy` loop-variable shadow in `bridge_service`.

### Migrations

- `0064_ym_economics_netting`: pre-netting service base, bonus contour, and stable `tx_id` tables/columns for Yandex Market (TZ 1.3).

## [1.6.0] — 2026-12-11

**BormoBridge v1 ↔ BormoSklad integration (DB schema, API, workers, UI ERP indicators, scheduled realization push, PIM catalog export, reactive Repricer mart refresh, batch FBS delegation, and diagnostics), plus the new Starlight documentation site (RU/EN) and dependency updates.**

### Added

- **BormoBridge v1 ↔ BormoSklad (initial integration, Migration `0063_bormosklad_bridge`):**
  - ClickHouse schema (`0063_bormosklad_bridge`), settings, Celery wiring, and BormoBridge v1 API, service, worker tasks, and tests.
  - Integrated ERP COGS, OPEX, stocks, and FBS delegation into economics, pricing, and stocks.
  - Added `BormoSkladBridgeCard` and ERP indicators in Pricing and Stocks.
- **Starlight documentation site (`docs/starlight`, PR `#122`):**
  - Seller, operator, and developer guides, marketplace capability matrix, integration examples, GitHub Pages workflow, and BormoStats favicon.
  - BormoSklad ERP 1-Click setup guide, full English (`en`) locale, remaining screenshots, BormoBridge v1 API docs, edit links, and CI paths.
  - Thanks to external contributor [@rGillyazanov](https://github.com/rGillyazanov) for contributing the Starlight docs (`#122`).
- **PIM catalog & bridge diagnostics:**
  - `GET /api/v1/bridge/catalog-cards` for exporting marketplace cards/barcodes to BormoSklad (`sync_pim_catalog`).
  - `POST /api/v1/bridge/ping` (live peer connectivity and latency check) and `GET /api/v1/bridge/unmatched-skus`.
  - **Ping** button, `last_synced_at` / `last_error` display, and dedicated `delegate_fbs_stocks` toggle in `BormoSkladBridgeCard`.
- **Scheduled realization push:** daily Celery task `tasks.bridge.push_closed_realizations` (`04:15 UTC`) with actual period logistics allocated from `mrt_finance_daily`.
- **Multi-line ERP drafts:** support for `lines`, `warehouse_id`, `target_wh_id`, `counterparty_id`, and `plan_id` validation in `POST /api/v1/bridge/erp-drafts`.
- **Reactive Repricer guard:** automatic `mrt_price_current` refresh after ingesting updated COGS from BormoSklad.
- **`BORMO_BRIDGE_SELF_URL` setting:** dedicated internal URL for peer callbacks in Docker/LAN deployments.

### Changed & Fixed

- **Security:** fixed IDOR in `push_realization_to_sklad` (`INNER JOIN dim_account` scoped to `organization_id`), enforced `status == 'active'` and HMAC replay protection on mutating endpoints, removed hardcoded pairing fallback secret, and blocked IPv4-mapped IPv6 / `0.0.0.0` in SSRF validation.
- **Data integrity:** FBO stock query now computes `max(day)` per `(marketplace, account_id)` of the organization; added OPEX tombstones (`is_deleted`) and month-drift cleanup in `dim_additional_expense`.
- **Reliability & UX:** isolated per-org and per-stream errors in `sync_bormosklad_bridge` / `sync_now`; batched multi-item FBS delegation into a single `/fbs-stock-delegate-batch` call; added bidirectional `options` and `disconnect` sync; fixed keystroke status refetch bug in `BormoSkladBridgeCard`.
- **Dependencies & security (Dependabot):**
  - Python: `cryptography` `50.0.2 → 51.0.1` (`#121`), `types-pyyaml` (`#120`), `python-minor` group (`#119`).
  - Frontend & docs: `motion` `14.14.0 → 15.0.1` (`#118`), `frontend-minor` (`#117`), `css-what` override `^8.1.0` in `docs/starlight`.
  - Docker & CI: `redis` `8.12.0 → 8.12.1` (`#123`), `clickhouse/clickhouse-server` (`#116`), `nginx` (`#115`), GitHub Actions group (`#124`).

### Migrations

- `0063_bormosklad_bridge`: BormoBridge v1 ↔ BormoSklad schema, settings, and sync log tables.

## [1.5.5] — 2026-12-09

**Zero-Host-Dependency Docker appliance, automatic `migrator` init container, `backend` outbound network fix, and disk protection TTL for system tables (Migration `0062`).**

Upgrading: run `make upgrade` (or `make upgrade ENV_FILE=.env.prod.local` for a separate env file) — automatically takes a backup, updates images, runs `migrator`, and waits for `/ready`.

### Added

- **Automatic `migrator` init container (`scripts/docker_migrate.py`)**:
  - Included `scripts/` in `backend/Dockerfile` and `workers/Dockerfile` (using an explicit directory copy list in `workers/Dockerfile`).
  - Added a one-shot `migrator` service (`restart: "no"`) to `infra/docker/docker-compose.yml` that runs before `backend`, `worker`, and `beat`: waits for ClickHouse readiness, provisions DB users, applies pending migrations, and verifies core warehouse tables.
- **One-command safe upgrades (`scripts/upgrade.sh`, `make upgrade`)**:
  - Runs pre-upgrade backup via `scripts/backup.sh`, builds or pulls images (supporting `BACKEND_IMAGE` / `WORKER_IMAGE`), runs `migrator`, restarts services with `--remove-orphans`, and waits for `/ready`.
- **System table TTLs (Migration `0062_system_tables_ttl`)**:
  - Added 90-day TTL on `sys_task_runs` (`started_at`) and 365-day TTL on `sys_audit_log` (`event_ts`), with rollback in `rollbacks/0062_system_tables_ttl.sql`.

### Changed & Fixed

- **`backend` network topology:** connected `backend` to both `ops` and `private` networks (enabling outbound HTTPS requests to marketplace APIs, external LLMs, and webhook DNS checks), while keeping `redis` strictly on `private` (`internal: true`).
- **Zero host dependencies:**
  - Removed host `.venv` / `clickhouse-connect` requirement from `scripts/bootstrap.sh` and `scripts/run_local.sh`, added Docker fallbacks for `init_env.py` and `check_tokens.py`, Python `>= 3.10` checks, and a clear first-run setup banner displaying `ADMIN_API_KEY`.
  - Added `alpine/openssl` Docker fallback with `--user "$(id -u):$(id -g)"` to `scripts/gen_tls_cert.sh`.
- **Tests:** added `tests/unit/test_docker_migrate.py` and `tests/unit/test_docker_appliance.py`.

## [1.5.0] — 2026-12-09

**Optional `llama.cpp` review auto-replies, Wildberries ads collector, supply planning (days-until-stockout & reorder recommendations), monthly sales API, 730-day analytics window, `Europe/Moscow` timezone standardization, and mart rebuild orchestration (Migrations `0058`, `0060`–`0061`).**

Upgrading: take a ClickHouse backup first (`make backup`), then apply migrations `0058`, `0060`–`0061` (`make migrate`) and rebuild the stack (`make up`).

### Added

- **Optional `llama.cpp` Review Auto-Replies (Migration `0058_llama_cpp_review_auto_replies`, committed before `v1.4.4`)**:
  - Added `llama_cpp_enabled`, `auto_with_text_enabled`, and `text_mode_1..text_mode_5` to `dim_review_settings` (with rollback in `rollbacks/0058_llama_cpp_review_auto_replies.sql`); added `dim_review_settings` to `EXPECTED_SCHEMA` (`data_quality.py`).
  - Two-stage `REVIEW_SYSTEM_PROMPT` with `<review>...</review>` prompt-injection isolation and `RATING_GUIDELINES` for all 10 `(rating 1..5, has_text True/False)` combinations; `llama.cpp` client (`LLAMA_CPP_URL`, `LLAMA_CPP_API_KEY`, `LLAMA_CPP_MODEL`, `LLAMA_CPP_TIMEOUT_SECONDS`), dedicated `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` kill switch, and `infra/docker/docker-compose.llamacpp.yml` overlay.
  - Added `llama.cpp` toggles and rating-only vs. commented review mode matrices in `Reviews.jsx` and `SettingsPanel.jsx` with RU/EN i18n.
- **Wildberries Ads Collector & Ozon Campaign Sync (Migration `0060_wb_ads_and_cleanup`)**:
  - Added migration `0060_wb_ads_and_cleanup.sql` (+ rollback), `wb_ads_to_stg.sql`, `WbApiClient` promotion endpoints, `wb_campaigns_snapshot` and `wb_ads_daily` Celery Beat tasks, history archiving, and maintenance cleanup.
  - Wired WB and Ozon ads backfill into `SyncService`, `AdminService`, `scripts/backfill.py`, and `AdminActions.jsx`.
  - Added `OzonPerformanceClient.campaigns()` pagination and `dim_ad_campaign` sync in `ozon_campaigns_snapshot`.
- **Supply Planning & String `product_id` Migration (Migration `0061_supply_and_profit_product_id_string`)**:
  - Migrated `product_id` to `String` in `mrt_supply_planning_daily` and `mrt_profit_daily` (`0061` + rollback).
  - Exposed `avg_daily_sales_14d`, `days_until_stockout`, and `reorder_qty` in `GET /api/v1/stocks/current`, `stocks.sql` (using a `product_totals` CTE across all account warehouses), and `Stocks.jsx`.
- **Monthly Sales, 730-Day Window & Expanded Exports**:
  - Raised `MAX_DATE_WINDOW_DAYS` to `730` (`DateRangePicker.jsx` up to 730 days); enabled `FiltersBar` + `DateRangePicker` on `Economics`, `PnL`, `Taxes`, and `SalesMonthly` with global filter persistence in `Layout.jsx`.
  - Added `GET /api/v1/sales/monthly` (`sales_monthly.sql`) and switched `SalesMonthly.jsx` to it; added `sales_monthly` and `finance_daily` to `common/exports.py`.

### Changed & Fixed

- **Mart Rebuild Orchestration, Collector Chunking & `Europe/Moscow` Alignment**:
  - Chained `build_marts_backfill_days` after `transform_backfill_days` (`chain_marts=True`) to eliminate `rebuild_pipeline` lock collisions; computed backfill depth relative to `Europe/Moscow` today across WB, Ozon, and YM tasks.
  - Added >30d/31d date-range chunking in `ozon_cis_buyouts_daily`, `ozon_ads_daily`, and `WbApiClient.promotion_fullstats`.
  - Standardized `Europe/Moscow` timezone and `FINAL` across SQL transforms, marts, `competitor_collect.py`, `data_quality.py`, and `automation/rules/*.yml`.
- **Unit Economics, P&L, Taxes, Funnel & PIM**:
  - Fixed YM ads double-counting and applied unconditional YM ads marketing reclassification in `ArticleEconomicsService`; added `YM_ALLOW_BUSINESS_WIDE_ADS` for multi-shop YM; scoped `dim_product_cost` fallback to `organization_id == 'default'`; isolated `SyncService` tenant cache.
  - Fixed `PnlService` SQL queries (`raw_wb_sales_report`, `raw_ozon_cis_buyouts`); updated `Taxes.jsx` USN tax base to include sales + returns and added the `net_accrued` card.
  - Joined `dim_product` with `dim_product_pim` in `PimService` and URL-encoded `PATCH` params in `Pim.jsx`; added `stock`/`stockFbs` to WB/YM funnel finance and YM funnel ads attribution via `raw_ym_ads` + offer mappings.
- **Bidder, YM Downloads, Rate Limiting & Tests**:
  - Extracted WB campaign CPM fallbacks (`autoParams`, `unitedParams`, `params`) in `parse_wb_campaigns`; allowed `plan_bid_change` when `current_cpm` is `None`; added Ozon read-only notice in `Bidder.jsx`.
  - Added URL validation + retries in `YmClient._download_report`; expanded `_ADMIN_PREFIXES` in `ratelimit.py` (`/api/v1/sync`, `/pricing`, `/costs`, `/ai`, `/reviews`).
  - Added 14 new tables to `TRUNCATE_TABLES` in `tests/integration/conftest.py` and multi-warehouse `stocks.sql` contract tests.
- **Docs & screenshots:** updated the screenshot generator and regenerated RU/EN screenshots, READMEs, CHANGELOGs, and `Makefile` for `v1.5.0`.

## [1.4.4] — 2026-12-09

**Legacy Yandex Market unit-economics self-healing, SQL contract verification, report date/Celery fixes, and early landing of the `llama.cpp` review auto-reply module (Migrations `0058`–`0059`).**

### Fixed & Added

- **ClickHouse Migration (`0059_rebuild_ym_marts_and_backfill_buyer_price`)**:
  - Rebuilt YM marts and backfilled `buyer_price` / `buyer_revenue` for historical orders, multi-SKU fee allocation, and calculations across `ArticleEconomicsService`, `DailyPnlService`, `mrt_price_current.sql`, and `ym_sales_to_stg.sql`.
- **Schema Alignment, Config & Contract Tests**:
  - Aligned `v_offer_cost` and ad performance queries with the ClickHouse schema (`funnel.py`, `ArticleEconomicsService`).
  - Parsed `dd-mm-yyyy` Yandex Market report dates and authenticated `CELERY_BROKER_URL`; removed the `CELERY_BROKER_URL` override from `docker-compose.llamacpp.yml`.
  - Accepted empty `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` in `Settings` (`backend/app/core/config.py`).
  - Added cross-marketplace contract tests for `ArticleEconomicsService` and `DailyPnlService` across `wb`, `ozon`, and `ym` (`tests/integration/test_sql_contracts.py`, `test_ym_finwhale_repro.py`).
- **Optional `llama.cpp` auto-replies (Migration `0058_llama_cpp_review_auto_replies`):** the auto-reply implementation, dedicated `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` flag, and `docker-compose.llamacpp.yml` overlay landed in git in this range (full release notes under `[1.5.0]`).

## [1.4.3] — 2026-12-09

**Cross-marketplace `DailyPnlService` alignment across Wildberries, Ozon, and Yandex Market.**

### Fixed

- **Unified net `buyer` basis & YM fallback in `DailyPnlService`**:
  - Calculated net `buyer` (net of returns `is_return = 1`) directly from `stg_sales` for WB and YM, matching `ArticleEconomicsService` and Ozon.
  - Added `stg_sales` fallback (`revenue`, `net_accrued`) for YM days without `united-netting` rows in `mrt_finance_daily`, while preserving `finance_status = "missing"`.

## [1.4.2] — 2026-12-08

**Cross-marketplace parity across Wildberries, Ozon, and Yandex Market (Migration `0057`).**

### Added & Fixed

- **Payout & mart parity (Migration `0057_mrt_sales_daily_payout_flags`)**:
  - Added `mrt_sales_daily.has_unconfirmed_payout`; updated `mrt_sales_daily.sql`, `sales.sql`, and `Sales.jsx` to sum confirmed payouts without collapsing an entire day to `NULL` when a single row lacks fees.
  - Added `mrt_price_current` tariff fallback (`has_tariff = 1`, `"payout_estimated":true`) in `ym_sales_to_stg.sql` when `raw_ym_order_stats.fee` is absent.
  - Fixed `raw_ozon_cis_buyouts` column names (`product_name`, `seller_price`) in `ArticleEconomicsService` and `DailyPnlService`, and prevented `raw_wb_sales_report` zero `retailAmount` from overwriting `buyer`.
  - Guarded `.strip()` / `.lower()` against `None` in `collectors/ozon/client.py` and `collectors/wb/parsers.py`.

## [1.4.1] — 2026-12-08

**Post-release Yandex Market fixes: seller vs buyer price separation, multi-SKU fee allocation, honest sync status, and `NoneType.lower` protection (Migration `0056`).**

### Added & Fixed

- **Report Parsing & Sync Status**:
  - Fixed `AttributeError: 'NoneType' object has no attribute 'lower'` in `collectors/ym/client.py` and `collectors/ym/parsers.py` for CSV/JSON reports, adding typed `YmReportValidationError` and secret-safe `structlog` diagnostics.
  - Updated `SyncService` and `SyncPanel.jsx` so `overall_status` accounts for all datasets (including `funnel`, `prices`, `stocks`) and marks `finance` as `partial` when 0 rows are returned alongside existing orders.
- **Seller vs Buyer Price & Multi-SKU Orders (Migration `0056_buyer_price_and_payout_columns`)**:
  - Added `stg_sales.buyer_price` and `mrt_sales_daily.buyer_revenue` (`0056`); removed `buyer_revenue = sales_rev` substitutions across `ArticleEconomicsService`, `DailyPnlService`, `funnel.py`, `wb_sales_to_stg.sql`, and `ozon_sales_to_stg.sql`.
  - Implemented kopeck-exact proportional allocation (`allocate_amount`) for multi-SKU YM order commissions and MP expenses in `parse_order_statistics` and `ArticleEconomicsService`; eliminated `LEFT JOIN mrt_price_current` fan-out.
  - Added per-row `is_estimated` (`≈ ` prefix and XLSX `Data Status` column) in `Economics.jsx` when financial reports are incomplete.

## [1.4.0] — 2026-12-08

**Owner Onboarding & Managed Marketplace Connections** (no `.env` token editing required on fresh
installs), **Resumable Rate-Limit Recovery & Per-Account Sync Controls** across Wildberries, Ozon,
and Yandex Market, **Multi-Phase Security, Finance & UI Hardening (Phases 0–4)**, and a full
**Supply-Chain & Dependency Refresh** (Python, Frontend, Docker images, and GitHub Actions with
zero open Dependabot or Code Scanning alerts).

Upgrading: take a ClickHouse backup first (`make backup`), then apply migrations `0052`–`0055`
(`make migrate`) and rebuild the stack (`make up`).

### Added

- **Owner Onboarding, Password Recovery & Managed Marketplace Connections (Migrations `0052`–`0053`)**:
  - First-run owner setup wizard using `ADMIN_API_KEY`, password login/recovery, and session
    generation invalidation (`0053_password_session_generation`).
  - **Settings → Marketplace Connections** (`0052_marketplace_connections`): enter, rotate, or
    disconnect Wildberries, Ozon, and Yandex Market API credentials encrypted at rest in ClickHouse
    without restarting services; installer supports independent optional marketplace credentials.
- **Docs & repository hygiene:** tidied repository root (organized `docs/` and articles) and made
  the Russian `README.md` primary.
- **Scale Data Reliability, Rate-Limit Resume & Sync Controls (Migrations `0054`–`0055`)**:
  - Resumable pagination/backfill on Wildberries `HTTP 429` and Yandex Market `HTTP 420` rate
    limits, per-account sync settings, and economics reconciliation across WB, Ozon, and YM.
  - Corrected `raw_ozon_funnel_import` ordering (`0054_funnel_import_order_by`) and added YM sync
    controls and ads bonus split (`0055_ym_sync_and_ads_bonuses`).

### Changed & Fixed

- **Security & Infrastructure Hardening**:
  - Tightened CSP headers, isolated Celery queues, added Redis lock TTLs and kill-switch guards,
    synchronized cross-worker auth cache invalidation via Redis `auth_epoch`, added dynamic
    `Retry-After` rate limiting on sensitive endpoints, restricted `dim_product_cost` fallback to
    `organization_id == 'default'`, and isolated LLM review prompts with `<review>` tags.
- **Finance, Collectors & Frontend**:
  - Fixed unit economics, 1% tax rate calculation, sales funnel queries, `Europe/Moscow` date
    alignment for `finance_balance` `as_of` and WB collectors, Ozon batching/locks, circuit-breaker
    4xx handling, and Pricing/DataTable/i18n UI issues.
- **Supply Chain & Dependencies**:
  - Resolved Code Scanning alerts and consolidated dependency updates (`#89`–`#93`, `#96`–`#100`,
    `#101`, `#87`, `#113`), including `@vitejs/plugin-react` and stripping oversized env vars in
    docker subprocess tests.
  - Updated Python (`httpx` 0.29.0, `pydantic` 2.14.4, `PyYAML` 6.0.4, `redis` 8.2.0, `uvicorn`
    0.55.0, `ruff` 0.17.6, `filelock` 4.3.0), Frontend (`react-router-dom` 7.18.7, `recharts`
    3.11.3, `postcss` 8.5.34, `vite` 8.4.1), Docker base images (`nginx:1.31.9-alpine`,
    `clickhouse/clickhouse-server:26.3.70.5`, `redis:8.12.0`), and CI actions, plus added a
    time-boxed waiver for Windows-only `CVE-2026-107784` in `.grype.yaml` and
    `security/vulnerability-waivers.yml`.

## [1.3.0] — 2026-11-04

Full **Yandex Market (`ym`)** support with complete feature parity alongside Wildberries and Ozon;
**Article Unit Economics** (`/#/economics`) with a 66-column Excel-style layout powered by an
$O(N + S)$ streaming engine; **Universal Cohort Funnel & Excel Import** (`/#/funnel`) across all
three marketplaces; **Daily & Monthly P&L** with dated expenses, Ozon factoring, and realization
tax accounting (`/#/taxes`); **Historical Stock Valuation** (`as_of`); **Two-Phase Marketplace
Action Reconciliation** (`pending` → `applied`/`failed` → `confirmed`); smart **Ozon Price Index &
Limit Price Repricer**; and a **Total Security Audit & Hardening** across backend, workers,
ClickHouse queries, exports, and UI.

Upgrading: take a ClickHouse backup first (`make backup`), then apply migrations `0035`–`0051`
(`make migrate`) and rebuild the stack (`make up`). If you connect Yandex Market, add `YM_API_KEY`,
`YM_BUSINESS_ID`, `YM_CAMPAIGN_ID` and `YM_ACCOUNT_ID` to `.env` and ensure `ym` is included in
`WORKER_QUEUES`.

### Added

- **Yandex Market (`ym`) Full Integration & Parity (Migrations `0039`–`0043`, `0051`)**:
  - **Collectors & Celery `ym` Queue**: Added Partner API client (`collectors/ym/`) and dedicated
    `ym` queue tasks (`tasks.ym_collect.*`, `tasks.history.ym_catalog_snapshot`) for orders,
    order statistics (`stats/orders`), financial netting reports (`united-netting`), stocks
    (`grouped` showcase mode and `partner` warehouse mode with ownership checks), funnel/shows,
    sales boost ads (`shows-boost` with multi-store guard `YM_ALLOW_BUSINESS_WIDE_ADS`), tariff
    quotes, product-card catalog snapshots, and reviews.
  - **Warehouse & Financial Semantics**: Added 11 `raw_ym_*` tables (`raw_ym_orders`,
    `raw_ym_order_stats`, `raw_ym_delivered_snapshots`, `raw_ym_stocks`, `raw_ym_prices`,
    `raw_ym_tariff_quotes`, `raw_ym_offer_mappings`, `raw_ym_funnel`, `raw_ym_ads`,
    `raw_ym_finance`, `raw_ym_campaigns`), staging transforms (`sync_dim_product_ym.sql`,
    `ym_*_to_stg.sql` with `cityHash64(offerId)` fallback for cards without `marketSku`), and
    marts (`mrt_finance_daily_ym.sql` separating `payouts` from `net_accrued`, and
    `mrt_pnl_monthly.sql` preventing double deduction of Sales Boost between `united-netting` and
    `shows-boost`).
  - **Historical Return Reconciliation**: Observed deliveries are persisted in
    `raw_ym_delivered_snapshots`; historical returns without a prior delivery snapshot recover the
    original sale from `raw_ym_finance` (`recovered_from_finance`) or mark
    `return_without_observed_delivery` without fabricating sales.
  - **Two-Phase Marketplace Action Ledger**: Repricer and bidder actions across WB, Ozon, and
    Yandex Market record `pending` before calling the marketplace API, transition to
    `applied`/`failed` after the response, and reach `confirmed` on read-after-write verification
    (`reconcile_applied_actions`), preventing blind duplicate retries after network timeouts.
  - **Cross-Platform Parity**: Pricing breakdown (`1-sale` co-financed discount matching), repricer,
    bidder (string SKUs, `0.5–99.99%` bid validation), PIM, AI SEO description generator, reviews,
    stock push (`POST /api/v1/integrations/stock/update`), history store, and the browser extension
    now support `wb`, `ozon`, and `ym`.
- **Multi-Marketplace Article Unit Economics (`/#/economics`, `GET /api/v1/economics`)**:
  - Implemented an $O(N + S)$ streaming analytics engine (`common/article_economics.py`) with
    composite `(account_id, sku)` keys across Wildberries, Ozon, Yandex Market, and "All
    marketplaces".
  - **Excel-Style UI (`Economics.jsx`)**: 66 columns organized into expandable/collapsible groups
    (Compact 16-column view vs. Full 66-column view, custom column picker persisted in
    `localStorage`, per-column filters, search, sorting, sticky photo & article columns, and
    one-click `.xlsx` export of the active view).
  - Covers per-unit and total revenue (domestic RF vs. EAEU/CIS buyouts), buyer price, commissions,
    COGS, in-marketplace expenses (delivery, partners, promotion, FBO, penalties, compensations,
    other accruals), SKU-linked marketing vs. unallocated expenses (`unallocated` row), operating
    profit, external expenses, realization tax, net profit, profitability, ROI, and ABC class.
- **Universal Funnel, Cohort Economics & Excel Import (`/#/funnel`, Migrations `0050`–`0051`)**:
  - Upgraded the Funnel page with marketplace selector pills (`Wildberries`, `Ozon`,
    `Яндекс Маркет`) and dual views: **Funnel & SKU Cohorts (`OzonFunnel.jsx`)** and **Daily
    Summary**.
  - Added manual `.xlsx`/`.csv` funnel report import (`POST /api/v1/funnel/ozon/import`),
    deterministic pagination, and RBAC-protected cohort and unit-economics forecast metrics
    (`/funnel/ozon/related`, `/funnel/ozon/finance`) across WB, Ozon, and YM.
- **Extended P&L, Realization Taxes & Ozon Analytics (Migrations `0044`–`0049`)**:
  - **Collectors & Migrations**: Added `raw_ozon_realization_reports`, `raw_ozon_sku_ad_reports`,
    `sys_ozon_report_jobs`, `raw_ozon_cis_buyouts`, `raw_ozon_campaigns`, and dated additional
    expenses (`0049_additional_expenses_dates`), with complete rollback scripts.
  - **Daily & Monthly P&L (`/pnl`, `/pnl/daily`)**: Calendar allocation of dated (`expense_date`)
    and monthly (`month`) indirect expenses, Ozon factoring adjustments, and daily profit charts on
    the Dashboard.
  - **Realization Tax Accounting & Taxes Page (`/#/taxes`, `common/pnl_tax.py`)**: Computes tax
    from official realization reports (`(realized − returns) × tax_rate_pct`) across WB, Ozon, and
    YM, automatically distinguishing `confirmed` closed monthly reports from `estimated` open
    periods, plus a USN 6% + 1% over 300k RUB calculator.
  - **Monthly Sales (`/#/salesMonthly`)**: Month-by-month sales, revenue, and returns summary with
    Excel export.
- **Historical Stock Valuation (`as_of`)**: Added `as_of` date parameter to
  `GET /api/v1/stocks/current` and `GET /api/v1/finance/daily`, with strict `ManagerAuth` masking
  of procurement costs (`cost_price_rub`, `stock_value_rub`) for `viewer` and `analyst` roles.
- **WB Safety Documents Check (`GET /api/v1/pricing/wb-documents`)**: Inspects the hourly WB
  catalog snapshot and warns on the Prices page when any WB card is missing the "Documents
  confirming safety are not required" tick.
- **Repricer Fallback (`no_discount_fallback`)**: A "desired price" (`buyer_price`) rule can act
  while its card has too few sales to measure the marketplace's discount: by the account's median
  discount (`account_median` on WB) or keeping the desired price as the seller's price
  (`seller_price`) until the discount is measured (`PUT /pricing/target/{mp}/{offer}`).

### Changed

- **Repricer on Ozon — Price Index Awareness (`0038_ozon_price_index`)**: A desired-price rule
  follows Ozon's price index (`mrt_price_current.price_index_color`). While the index is `RED`, the
  price steps down by one `max_step_pct` per catalog snapshot (never below the desired price);
  while `YELLOW`, it is not raised. Shown in `GET /pricing/breakdown` and in the rule status on the
  Prices page.
- **Repricer on Ozon — Limit Price (`min_price`) Sync**: Keeps the card's promotion limit price
  (`min_price`) aligned with the rule's price (and emits a `price_limit` action when only the limit
  is lower) so Ozon auto-promotions cannot discount the card below the rule's price.
- **Repricer on Ozon — New Cards & First-Sale Discount (`0036`, `0037`)**: Ozon cards without sales
  keep the desired price as `seller_price` instead of using `account_median` (which is rejected
  with 422 on Ozon) or waiting for 3 sales; from the very first sale, Ozon rules price on the
  card's own measured discount.
- **Prices & Cost Excel Templates**: "Шаблон Excel" for desired prices and cost prices now contains
  only the two headers ("Артикул продавца" and price/cost) formatted as text and money, and
  downloads even before the catalog loads. Uploaded articles are badged "загружено из файла" with a
  "Показать только загруженные" filter (`updated` list in `POST /pricing/targets/import` and
  `POST /pricing/costs/import`).
- **Prices & ABC/XYZ UI**: Marketplace picker before opening the price breakdown (persisted with
  the selected row in the URL), direct buyer card links on WB/Ozon/YM, marketplace article column,
  and supplier article + photo + column filters on ABC/XYZ and cost tables.
- **Local Self-Hosted Fonts**: `Manrope` and `IBM Plex Mono` are served locally without external
  requests to `fonts.googleapis.com`.

### Fixed

- Prices: a rule that waits for sales to measure the discount is shown as "не действует: ждёт
  продаж для замера скидки" instead of "держится на площадке", and the marketplace panel counts
  such rules.
- Prices and repricer on Ozon: an Ozon card without its own sales no longer gets the account's
  median discount.

### Security

- **HTTP Defensive Headers & Configurable CORS**: Added `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`,
  `Permissions-Policy`, strict `Content-Security-Policy` on `/api/` responses, `HSTS` in strict
  environments, and configurable `CORS_ORIGINS` with `Authorization` header support.
- **Session Revocation & Auth Cache Coherence**: User password changes and admin password resets
  immediately revoke active sessions (`revoke_other_sessions`, `revoke_all_for_user`) and purge the
  in-memory principal cache; organization member updates/removals also flush the auth cache.
- **RBAC Cost & Finance Isolation**: Prevented cost-price leaks in `/stocks/current` CSV exports
  and Redis query cache keys across roles; enforced `ManagerAuth` on `/funnel/ozon/finance` and
  `/economics`.
- **ClickHouse Tenant Scoping & SQL Loader Traversal Guard**: Enforced explicit
  `marketplace = 'ozon'` / `marketplace = %(marketplace)s` filtering in funnel queries and added
  canonical path resolution bounds checking (`is_relative_to`) in `sql_loader.py`.
- **XLSX Zip-Bomb & CSV Formula Injection Protection**: Hardened `common/xlsx.py` against zip bombs
  and XML buffer overflows; neutralized spreadsheet formula triggers (`=`, `+`, `-`, `@`, `\t`,
  `\r`) via `sanitize_csv_cell` in CSV export generation.
- **Frontend Image URL Sanitization**: Added `isSafeImageUrl` scheme validation across
  `DataTable.jsx`, `Reviews.jsx`, `Pricing.jsx`, and `Economics.jsx` to block `javascript:` and
  unsafe URI schemes.
- **Runtime & Supply Chain**: Updated Python images to `3.14.10`, ClickHouse to `26.3.62.3 LTS`,
  Redis to `8.10.2`, Nginx to `1.31.8-alpine`, and `clickhouse-connect` to `0.15.1` (PRs `#70`,
  `#73`, `#74`, `#77`, `#78`, `#81`, `#82`). Updated `python-dateutil`, `clickhouse-cityhash`,
  `types-pyyaml`, `types-python-dateutil`, `python-minor`, `frontend-minor`, and GitHub Actions
  groups; added `ym` queue to `WORKER_QUEUES` env templates; configured
  `asyncio_default_fixture_loop_scope` and filtered `pytest`/Cython warnings; waived
  `CVE-2025-15367` (3.14.x) and `CVE-2026-103995`; published the comprehensive total security audit
  report.

### Migrations

- `0035_price_rule_fallback`: `dim_price_rule.no_discount_fallback`.
- `0036_ozon_no_account_median`: Ozon rules with `account_median` move to `seller_price`.
- `0037_ozon_rules_seller_price_until_sales`: Ozon rules that waited for sales move to
  `seller_price`.
- `0038_ozon_price_index`: `mrt_price_current.price_index_color`.
- `0039_yandex_market`: Yandex Market raw tables (`raw_ym_orders`, `raw_ym_stocks`,
  `raw_ym_prices`, `raw_ym_offer_mappings`, `raw_ym_funnel`, `raw_ym_ads`, `raw_ym_finance`,
  `raw_ym_campaigns`).
- `0040_ym_order_stats`: `raw_ym_order_stats`.
- `0041_ym_tariffs`: `raw_ym_tariff_quotes`.
- `0042_ym_pricing_quality`: YM pricing quality columns in `mrt_price_current`.
- `0043_ym_delivery_history`: `raw_ym_delivered_snapshots`.
- `0044_ozon_realization`: `raw_ozon_realization_reports`.
- `0045_ozon_sku_ad_reports`: `raw_ozon_sku_ad_reports`.
- `0046_ozon_report_jobs`: `sys_ozon_report_jobs`.
- `0047_ozon_cis_buyouts`: `raw_ozon_cis_buyouts`.
- `0048_ozon_campaigns`: `raw_ozon_campaigns`.
- `0049_additional_expenses_dates`: `dim_additional_expense.expense_date` and `description`.
- `0050_ozon_funnel_import`: `raw_ozon_funnel_import`.
- `0051_multi_marketplace_funnel`: `raw_ozon_funnel_import.marketplace` for multi-marketplace
  cohort funnel imports.

## [1.2.0] — 2026-10-18

Collectors moved to the current marketplace APIs; several methods they used were switched off
and every run was logged as `skipped` instead of failing. New: the finance block, login
sessions, the history store, the prices page with a repricer that keeps a desired price, the
reviews page with auto replies, Excel export and import, and the customer's UI fixes.

Upgrading: take a ClickHouse backup first. The server image moves from 26.2 to 26.3 LTS and
Redis from 7.4 to 8.10. Then apply migrations `0027`–`0034` (see Migrations; `0029` is
destructive) and rebuild the stack.

### Breaking changes

- **Ozon ads use the Performance API.** `OZON_PERF_API_KEY` is gone: create an API client in the
  Ozon ad cabinet and set `OZON_PERF_CLIENT_ID` / `OZON_PERF_CLIENT_SECRET`. The previous
  `/v1/advertising/statistics` call never existed in the Seller API.
- **Ozon `ozon_product_id` is the SKU** in postings, stocks and finance (postings and accruals
  carry no `product_id`, so it was stored as `0`).
- Ozon HTTP 404/405 now fail the task. Only 403 (missing role or subscription) is logged as a
  capability skip, so a switched-off method is visible in alerts.

### Added

- **Reviews page** ("Работа с отзывами"). WB feedbacks and Ozon reviews are collected every
  15 minutes (`tasks.reviews.sync_reviews`, queue `marketplace_actions`). Reviews with text are
  answered from the page: an AI draft, a random template of the rating or a reply typed by
  hand, sent at once. Reviews with only a rating can be answered automatically: per rating
  1–5 a mode (off, a random template, an AI reply) behind a master switch, off by default;
  at most `REVIEW_AUTO_REPLIES_PER_RUN` per run, reviews up to 30 days old, one reply per
  review, a failed one retried after 6 h. Templates per rating, for reviews with and without
  text, start from a ready-made list and can be added, edited and deleted; `{имя}` and
  `{товар}` are filled in. WB needs a token with the "Вопросы и отзывы" category
  (`WB_TOKEN_FEEDBACKS`, else `WB_TOKEN_CONTENT`); Ozon's Review API needs the Premium Plus
  subscription, otherwise the page says the method is unavailable. AI drafts need
  `AI_API_URL` / `AI_API_KEY`.
- **Excel**: every analytics table (sales, finance by day, stocks, stocks by warehouse,
  funnel, ads, price comparison) has a filter under each column (text, `> 100`, `10-20`),
  sorting by a header click and "Скачать в Excel" of the shown rows (`.xlsx` written in the
  browser, real dates and numbers, a frozen header with an autofilter). The finance breakdown
  downloads as Excel too.
- **Prices**: desired prices of a marketplace and cost prices upload from an Excel/CSV file of
  two columns (`POST /pricing/targets/import`, the cost import accepts files); a template with
  the current articles downloads from the page. "Держать цены на WB/Ozon" switches every
  desired price of the marketplace live or back to simulation (`POST /pricing/targets/keep`,
  needs `execute_marketplace`); the page warns while `MARKETPLACE_ACTIONS_ENABLED` is off.
- The shop name (the organization's name) is shown in the header; admins rename it in
  Settings (`PUT /users/me/organization`); `/users/me` returns `organization_name`.

### Changed

- Web UI, from the customer's second walkthrough:
  - Clicking "Фильтры" blanked the page (a string default was called as a function), and Back
    did not help. The filters are replaced by a period bar always on top of the dashboard,
    sales, finance, funnel and ads (7/30/90 days, half a year, a year, or dates); the default
    stays the last 30 days and every card and table names its dates.
  - The marketplace switcher reads "Все площадки" / WB / Ozon.
  - Tables: "Дата" in `dd.mm.yyyy` on one line, Russian headers everywhere, no "Кабинет"
    column, seller article and photo on sales, stocks and funnel; the "Записей" cards are gone.
  - Sales: payout by day on the revenue chart.
  - Finance: a balance card says when it was taken and, for Ozon, since which payout it has
    accrued (`/finance/balance` returns `last_payout_day`).
  - Stocks: totals in "шт", per marketplace, a table by warehouse with names
    (`/stocks/current` returns `warehouse_name`, `offer_id`, `image_url`); low stock is
    highlighted in the table instead of a separate card; the top chart is labelled by article.
  - Prices: the "Новые цены держат" mode selector is gone — a desired price is always the
    price the buyer sees; headers centred; photo and column filters on the comparison.
  - Cost and price import errors are in Russian; empty cells of a template are skipped.

- **Repricer** keeps a desired price: `buyer_price` (compensates the marketplace's discount),
  `seller_price` or `margin`, never below break-even, at most `max_step_pct` per change, and
  waits for the next catalogue snapshot after a live change. It read `mrt_breakeven_daily`,
  which nothing ever wrote, so no rule could act before. Rules now name cards by supplier
  article. See `docs/marketplace_actions.md`.

- Web UI, from a user's walkthrough: a signed-in user on a platform-only page (watermarks, task
  runs) got a 401 and was signed out, and signed out again right after signing in, since the
  page stayed in the address bar. `/api/v1/admin/*`, `/organizations`, `/costs` and `/ai` now
  answer a valid non-platform key or session with 403 (an unknown key is still 401), and the
  menu hides those pages from users.
- The account switcher filters by marketplace and account together: both seeded accounts are
  `default`, so picking one showed both marketplaces. Migration `0032` renames the seeded
  titles "WB default" / "Ozon default" to "WB" / "Ozon" (titles stay editable through
  `PATCH /organizations/{org}/accounts/{marketplace}/{account}`).
- Dashboard: every figure names its period (dates), balances show their snapshot time, charts
  label money axes in roubles with thousands separators and dates as `dd.mm.yyyy`; the top 10
  is numbered and shows the photo, name and seller article. Table headers are translated.
- `dim_product.image_url` (migration `0032`) from the catalogue; the CSP allows images from the
  WB and Ozon CDNs.

- Ozon finance: `/v3/finance/transaction/list` (switched off 2026-09-08) → `/v1/finance/accrual/by-day`
  with `last_id` pagination per Moscow day, labels from `/v1/finance/accrual/types`. One row per
  `accrual_id` with the signed `total_amount`; the nested breakdown stays in the payload. Every
  run re-reads the last 3 days. For days collected this way the staging transform drops legacy
  transaction rows, so re-collecting old periods does not double count.
- Ozon postings: `/v3/posting/fbs/list` and `/v2/posting/fbo/list` (switched off 2026-08-31) →
  `/v4/posting/fbs/list` and `/v3/posting/fbo/list` with cursor pagination; price is read from the
  money object, payout from `financial_data`, warehouse from `delivery_method` / `analytics_data`.
- Ozon stocks: `/v1/product/info/stocks` → `/v4/product/info/stocks` (FBS, rFBS, FBP) plus
  `/v1/analytics/stocks` for FBO stocks per Ozon warehouse.
- WB stocks: `/api/v1/supplier/stocks` (switched off 2026-06-23) →
  `/api/analytics/v1/stocks-report/wb-warehouses` with `WB_TOKEN_ANALYTICS`.
- WB funnel: `/api/v2/nm-report/detail` → `/api/analytics/v3/sales-funnel/products`, one request
  per day.
- `make check-tokens` probes the new Ozon postings, finance and Performance API token methods.

### Added

- **Prices page** ("Цены"): per card the crossed-out price, the seller's discount and price, the
  marketplace's discount (WB SPP, Ozon co-financed discounts) measured on recent sales, the
  buyer's price, fees, cost price and margin; a WB / Ozon comparison by supplier article; cost
  prices entered in place or pasted from a spreadsheet. API: `/api/v1/pricing/*`.

- **Analytics query cache.** `sales`, `stocks`, `funnel`, `ads` and `kpis` results are cached in
  Redis per organization and parameters for `QUERY_CACHE_TTL_SECONDS` (300 s; `0` disables).
  A successful mart rebuild or a shop account change invalidates every entry at once. The cache
  fails open: if Redis is unavailable, queries go to ClickHouse and the cache pauses for 30 s.
  Metric: `backend_query_cache_requests_total{query,result}`.
- **UI asset caching.** Content-hashed bundles under `/ui/assets/` are served with
  `Cache-Control: public, max-age=31536000, immutable`, `index.html` with `no-cache` (revalidated
  via ETag, so a deploy is picked up on the next load). nginx keeps hashed bundles in a proxy cache
  and gzips UI responses; API responses are neither cached nor compressed by the proxy.

- **History store** ([docs/history.md](docs/history.md)): a git-like, append-only archive in
  ClickHouse (`hist_objects`, `hist_commits`, `hist_refs`, `hist_changes`).
  - Hourly snapshots of every product card (WB Content + Prices API, Ozon product info, attributes
    and prices) commit only what changed, with field-level diffs (price, characteristics, photo
    URLs, …) and tombstone commits when a product disappears.
  - Every row the collectors ingest is archived by version, so revisions that `raw_*`
    (`ReplacingMergeTree`) collapses, and rows the marketplaces later drop, are kept forever.
  - `GET /api/v1/history/{repos,commits,commits/{id},snapshot,changes}` (log / show / checkout / log -p).
  - `prune_old_raw` no longer deletes from a raw table until its existing rows were imported by
    `tasks.history.backfill_raw_archive`.
  - New settings: `WB_TOKEN_CONTENT`, `HISTORY_ENABLED`, `HISTORY_PRODUCT_IGNORE_PATHS`,
    `HISTORY_STAT_IGNORE_PATHS`.
- **Finance block** ([docs/data_catalog.md](docs/data_catalog.md#finance)): the balance and the
  amount to withdraw as the seller cabinets show them, payouts (Ozon), and every charge per day —
  commission, acquiring, logistics, reverse logistics, storage, acceptance, penalties, other —
  adding up to the net accrual. Sources: Ozon `/v1/finance/balance` (daily, 730-day backfill),
  WB realization reports (`/api/finance/v1/sales-reports/detailed`; the v5
  `reportDetailByPeriod` is switched off) and the WB balance widget. `GET /api/v1/finance/daily`,
  `GET /api/v1/finance/balance`, a "Финансы" page and balance cards on the dashboard. Backfill
  datasets `ozon/balance` and `wb/finance`. Optional `WB_TOKEN_FINANCE` (defaults to the
  statistics token).
- **Point-in-time history of everything collected:** the finance tables join the archive,
  `GET /api/v1/history/state` returns every record of a dataset as it was at any moment, and the
  "История" page shows it. WB card history runs with `WB_TOKEN_CONTENT`; entities re-keyed by
  0029 are retired with a reason; reordered id-matched lists are no longer commits.
- **P&L is built** from the finance block: revenue, returns, commission, logistics, storage,
  other charges, the marketplaces' accrual, cost of goods, Ozon ads and indirect expenses.
- The sales page no longer calls the amount after commission "К выплате".
- **Several stacks on one host.** Scripts (`bootstrap`, `backup`, `restore_check`, `run_local`)
  and the Makefile take `ENV_FILE`; the app containers read `APP_ENV_FILE` (see
  [docs/environments.md](docs/environments.md#running-an-environment-from-its-own-env-file)).
- Container logs rotate (`LOG_MAX_SIZE`, default `20m`; `LOG_MAX_FILES`, default `5`).
- `gen_tls_cert.sh` writes an IP SAN when `TLS_SERVER_NAME` is an IPv4 address, so the UI can be
  opened by LAN address.
- Backfill limits follow the marketplace history depth: WB funnel 364 days, Ozon postings,
  Ozon finance and marts 730 days (WB sales/orders stay at 90, the Statistics API limit).

### Fixed

- Ozon price changes sent `old_price: "0"` and dropped the card's crossed-out price; WB price
  changes now send the card's discount along with the price.
- `sys_task_runs` times were written as naive datetimes, which ClickHouse read in its own
  timezone: on a server outside UTC every task run was off by the server's UTC offset (2 h on
  `Europe/Warsaw`), skewing freshness and data-quality windows. Rows written before the fix
  keep the offset.

- **Products had no names.** Profit and supply planning took names from the empty
  `raw_competitor_products`, and `dim_product` held no WB title at all (only cards seen in
  sales). The dictionary is now also built from the catalogue in the history store (every card
  with title, brand, WB category), the marts take names from it, and `/sales/daily` and
  `/stocks/current` return `title`.
- Ozon FBO stocks (`/v1/analytics/stocks`) are paced between SKU batches and a batch refused
  with 429 is retried after the per-minute window; about one snapshot in ten used to fail.
- The data quality report failed to serialize `date` samples, so the issue it found was lost.
- **Backend descriptor leak.** Every operational-metrics refresh opened a ClickHouse pool that
  `close()` never released (clickhouse-connect treats a passed-in pool as shared), so the backend
  hit `Too many open files` within a day and turned unhealthy.
- **App containers always read `.env`**, whatever `--env-file` said, so a second stack started with
  the first stack's secrets.
- Ozon postings are requested in 364-day windows; `/v4/posting/fbs/list` rejects exactly 365
  (`PERIOD_IS_TOO_LONG`). WB funnel backfill starts 364 days back, the oldest day WB accepts.
- A capability skip records the status, method, path and response body of the refused call.
- **Sales figures** ([docs/data_catalog.md](docs/data_catalog.md#metrics)):
  - WB payout was `incomeID` (the supply number; 2.3 billion ₽ in a month) and WB revenue was
    `forPay`. Revenue is now `priceWithDisc`, payout `forPay`.
  - WB returns (`saleID` `R…`) were counted as sales, and a return replaced its sale in
    `raw_wb_sales` (same `srid`/`nm_id`/`chrt_id`); `sale_id` joins the key.
  - Ozon sales were every posting, cancelled ones included, dated by order, with no returns,
    plus 1 206 legacy `product_id = 0` rows counted twice (revenue about three times too high).
    They now come from the realization accruals: the day of the sale, returns, actual commission.
  - Returns were stored negative (`UInt32` overflow in `mrt_profit_daily`); profit revenue ignored
    the quantity; margin was relative to the payout.
  - WB order value was `totalPrice`, the list price before every discount.
- **Stocks and supply planning:** no Ozon stock was ever stored (negative FBO warehouse ids on a
  `UInt64` column); WB stock was per size while sales are per card, so WB never matched; "average
  daily sales" was the average quantity per order line; the latest stock was one warehouse's.
- **Days are Moscow days.** WB times (Moscow wall-clock without an offset) were read as UTC and
  days were taken in the server time zone, so late-evening sales moved to the next day.
- **Reads during a rebuild:** the API summed marts without `FINAL`, and the rebuild's
  `SET mutations_sync` was lost between HTTP requests, so totals could double until merges ran.
- ABC/XYZ was never built (no task ran it), the API returned every daily snapshot, and XYZ
  skipped days without sales; it now uses weekly quantities over 8 full weeks.
- The UI summed only the first page of results and averaged per-row ratios (conversion, ACOS,
  margin); "top products" were product-days; the default period was 31 UTC days.
- Data-quality checks compared times across conventions (false "future" sales) and flagged WB
  funnels with more orders than cart adds, which WB allows (one-click orders).

### Security

- Python runtime of the backend and worker images 3.14.3 → 3.14.8: fixes CVE-2025-12781,
  CVE-2025-15366, CVE-2026-2297 (their waivers had expired) and 11 other high/critical CPython
  findings. CVE-2025-15367 (`poplib`, unused) is still reported on every released CPython,
  3.15.0 included; its waiver runs to 2027-01-15.
- Frontend build dependency `source-map-js` updated (GHSA-68fv-2mgg-jv7q, high).
- urllib3 2.7.0 → 2.8.0 (GHSA-8988-9cw3-xx77, GHSA-vxq7-64xx-v4gw high; GHSA-gh4c-6fx4-qh6g).
  It had turned the supply-chain gate red on `main`.
- Code scanning gets only fixable image findings. The 326 open Grype alerts were Debian base
  packages marked wont-fix; the full list stays in the image SBOM artifacts, and the blocking
  gate (high, fixable) is unchanged.

### Dependencies

- Images: ClickHouse 26.2 → **26.3.55.2 LTS**, Redis 7.4.7 → 8.10.2, nginx 1.27.5 → 1.31.0,
  the frontend build stage on node 26. ClickHouse builds after 26.3 need AVX2 (x86-64-v3)
  and die with "Illegal instruction" on CPUs without it (an Intel i7-3770 runs production);
  Dependabot ignores ClickHouse ≥ 26.4.
- Python: redis-py 8.1, pydantic 2.14, pydantic-settings 2.16, celery 5.6.3, uvicorn 0.54,
  structlog 26.1, cryptography 50.0.2, prometheus-client 0.26, tzdata 2026.5; dev: mypy 2.4,
  ruff 0.17, pytest 9.1, pip-audit 2.10.1. `httpx2` joins the dev lock: starlette 1.3's
  TestClient needs it, and without it CI could not collect the tests.
- Frontend: react 19.3, recharts 3.10, motion 14, vite 8.3, Playwright 1.64.
- Not taken yet: FastAPI 0.143 (routes of included routers left `app.routes`, so the audit
  trail and metrics lost `/api/v1` and the auth-matrix test saw one route) and
  clickhouse-connect 1.x (closing a client no longer frees its own pool). Dependabot ignores
  both until they are adapted.
- Dependabot groups minor and patch Python updates into one weekly PR.
- The Playwright smoke tests follow the sign-in screen added on 2026-10-05.
- Fixed bidder/insights/repricer workers (aligned with the live API), 3 real SQL bugs, `mypy` decoupling, and `ruff` formatting (PRs `#50`, `#59`, `#60`, `#64`).
- Docs: added donation banner, unified sponsor badge, and link to the project page on `педобраз.рф` (separate RU/EN versions).

### Migrations

- `0034_reviews`: `fct_review`, `sys_review_reply`, `dim_review_settings`,
  `dim_review_template`, `sys_review_sync`. Reviews appear after the first sync run.
- `0033_pricing`: `dim_offer_cost` (cost price by supplier article per organization, used by
  profit and P&L before the platform-level `dim_product_cost`), `v_offer_cost`,
  `mrt_price_current`, and `mode` / `target_price` / `max_step_pct` on `dim_price_rule`.
  The price breakdown fills on the next marts run; enter cost prices on the Prices page.

- `0032_product_image_account_titles`: `dim_product.image_url`; renames the seeded account
  titles. Afterwards run a transform (the catalogue sync fills the photos).
- `0031_login`: `dim_user_credential` (password hashes) and `sys_user_session` (sign-in
  sessions next to API keys).
- `0030_finance`: `raw_ozon_finance_balance`, `raw_wb_sales_report`, `raw_marketplace_balance`,
  `mrt_finance_daily`; `mrt_pnl_monthly` gains `storage_rub`, `other_costs_rub`,
  `net_accrued_rub`, `cogs_rub`. Afterwards run the `ozon/balance` and `wb/finance` backfills
  and a marts backfill.
- `0029_sales_math_fixes` (destructive: rebuilds `raw_wb_sales` with `sale_id`, recreates
  `raw_ozon_stocks` — empty — and the `stg_sales`/`stg_orders`/`stg_stocks`/`mrt_stock_daily`
  tables, deletes the duplicate Ozon posting items). Afterwards run the transform and marts
  backfills for 730 days and a 90-day WB sales backfill; take a backup first.
- `0028_history`: the four `hist_*` tables (rollback drops them; take a backup first).
- `0027_ozon_finance_accruals`: `raw_ozon_finance_ops.source` (`transaction_list_v3` for existing
  rows, `accrual_by_day` for new ones).

## [1.1.0] — 2026-09-29

Remediation of the September 2026 audit ([docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md)); details per finding in
[docs/audit_remediation.md](docs/audit_remediation.md).

### Breaking changes

- **Every `/api/v1/*` endpoint requires `X-API-Key`.** Analytics reads were anonymous before;
  `PUBLIC_READ_API=true` restores that for local development only (rejected in stage/prod).
- **User API keys are hashed.** Existing plaintext keys keep working (migration `0021` converts
  them, they are upgraded to scrypt on first use), but keys are no longer returned by
  `GET /users`; new keys are shown once on create/rotate. New format: `bsk_<id>_<secret>`.
- **Tenancy comes from the key.** `organization_id` in request bodies (users, expenses) is ignored/removed;
  the platform key selects an organization with `X-Organization-Id`.
- A user without a membership row in its organization now gets 403 (was treated as viewer).
- Webhook secrets are server-generated, encrypted at rest and returned once; migration `0024`
  clears previously stored plaintext secrets — rotate existing subscriptions.
- Bidder/repricer rules default to **dry-run**; live changes need `execute:marketplace` and
  `MARKETPLACE_ACTIONS_ENABLED=true`.
- Compose requires `REDIS_PASSWORD` and `BOOTSTRAP_CH_ADMIN_PASSWORD`; Redis uses an ACL user
  (`REDIS_USERNAME`, default `bormostats`).
- `apply_migrations.py --rollback` was replaced by `apply_migrations.py rollback --target V`.
- WB stock push now uses the Marketplace API and `WB_TOKEN_MARKETPLACE`; `sku` must be the
  numeric size id (`chrtId`).

### Added

- **Product modules & multi-tenant architecture (pre-audit feature wave, Migrations `0012`–`0020`):**
  - **Multi-tenancy & RBAC (`0012_multi_tenant`):** organizations, shop accounts, org members, user auth dependency, role-based access control, and account switcher dropdown in the React UI.
  - **Bidder (`0013_bidder`):** ad campaign bid management system.
  - **Repricer (`0014_repricer`):** dynamic pricing with break-even analysis.
  - **P&L (`0015_pnl`):** profit and loss reporting.
  - **ABC/XYZ (`0016_abc_xyz`):** assortment analysis by revenue and demand stability.
  - **Browser extension (`0017_extension`):** SERP positions and competitor price tracking.
  - **Insights & actionable tasks (Phase 5, `0018_actionable_tasks`):** insights engine, API, UI widget, and Telegram digest.
  - **PIM module (Phase 6.1, `0019_pim`):** brands, categories, and product enrichment.
  - **Webhooks & stock push (Phase 6.2, `0020_webhooks`):** webhook subscriptions and stock update integration.
  - **Docs & audit report:** updated bilingual `README`s (Phases 5–6 and CRUD endpoints), fixed config imports in `pim.py`/`integrations.py`, and added the September 2026 audit report (`docs/AUDIT_REPORT.md`).
- **Audit remediation (Migrations `0021`–`0026`):**
  - `AuthContext` with an explicit role matrix and scopes; `/users/me` principal info; key expiry,
  revocation and org-wide revoke; admin network allowlist; audit log of all mutating requests.
- Webhook delivery engine: HMAC-SHA256 signatures with timestamp, idempotency key, retries with
  backoff, dead letters, SSRF protection with IP pinning, test delivery and secret rotation.
- Real marketplace clients for WB bids/prices/stocks and Ozon prices/stocks with dry-run,
  idempotency, per-run budget, kill switch and `sys_marketplace_actions` audit trail.
- Insights: per-organization triggers, dedupe keys, full UUIDs, `insight.created` events.
- Async CSV exports (`/api/v1/exports`), data freshness endpoint and UI banner.
- `/health/live`, `/health/ready` (cached), `/health/dependencies`; protected `/metrics`
  (bearer token, background refresh); authenticated `/api/v1/openapi.json`.
- Request correlation (`X-Request-ID`) across proxy → API → Celery; HTTP and ClickHouse metrics.
- Data-quality metrics (freshness, row counts, null rates, schema drift) and new alerts
  (stale marts, schema drift, retry storms, 429/5xx rates, webhook dead letters, action failures).
- Migration runner: lock, journal, checksums, postconditions, manifest, `status`/`verify`/`rollback`.
- `make init ENV=…`, `make backup`, `make restore-check`, `make lock`, `make check-frontend`.
- `*_FILE` secret loading (Docker/Kubernetes secrets).
- Tests: auth matrix over every route, tenant isolation on real ClickHouse, SQL contracts for
  rules/triggers/exports, worker suite, Playwright E2E smoke, browser-extension tests.

### Fixed

- `str.format` over SQL with ClickHouse binds crashed bidder campaign sync, insights task
  updates and all organization/member/shop-account writes.
- Celery workers only consumed the `etl` queue: WB/Ozon/competitor/automation tasks never ran.
- Bidder/repricer/insights tasks could not be imported and were never registered.
- Enum roles returned by ClickHouse by name broke user authentication.
- Insights turnover trigger and `turnover_alert` rule queried a non-existent column;
  `now() - 14` subtracted seconds instead of days.
- Naive UTC datetimes were shifted by the process timezone when bound to ClickHouse.
- `make up` passed a wrong `.env` path; the HTTP→HTTPS redirect used the container port;
  the proxy kept a stale backend IP after a backend restart.
- ClickHouse readiness gauge was always 0 (missing `system.disks` grant).
- WB stock updates were posted to the read-only Statistics API; product-cost upsert crashed;
  PIM product search referenced an unknown alias.
- Frontend: key entered in settings was ignored until reload; bid sliders fired a request per
  pixel; `make frontend` removed a directory outside the repository.
- Browser extension: DOM-injection of scraped data, API key in synced storage, content script
  calling the API directly, competitor-price payload rejected by the API.
- Rate limiter returned 500 instead of 429 and shared one bucket between all clients.

### Security

- npm advisories fixed (react-router 7.18.4, postcss 8.5.28, nanoid 3.3.19).
- Python dependencies split into `requirements.in` + hash-locked `requirements.txt`.
- CI: actions pinned to commit SHAs, blocking `pip-audit`/Grype gate with expiring waivers,
  SARIF upload, SBOM retention, `npm audit`.

### Migrations

`0012_multi_tenant`, `0013_bidder`, `0014_repricer`, `0015_pnl`, `0016_abc_xyz`,
`0017_extension`, `0018_actionable_tasks`, `0019_pim`, `0020_webhooks`, `0021_api_key_hashing`,
`0022_marketplace_actions`, `0023_insights_dedupe`, `0024_webhook_delivery`, `0025_audit_actor`,
`0026_export_jobs` (all with rollback scripts).

## [1.0.0] — 2026-06-25

Initial public release of **BormoStats**, a self-hosted marketplace analytics platform (Wildberries and Ozon): FastAPI backend, ClickHouse warehouse with migration runner, Celery workers and Beat scheduler, modern React SPA, Chrome extension, YAML/Telegram automation, Prometheus/Grafana observability, Metabase dashboards, and full production-readiness audit hardening (`P0`–`P2`).

### Added

- **Core platform & infrastructure (Tasks 1–12):**
  - Monorepo with OSS stack (`backend/`, `workers/`, `collectors/`, `warehouse/`, `common/`, `automation/`, `dashboards/`, `frontend/`, `infra/`).
  - ClickHouse schema and migration runner (`0001`–`0011`), watermark progression, and Redis locking utilities.
  - FastAPI metrics/admin endpoints, Celery Beat schedules and queue routing, Docker Compose stack with healthchecks and isolated ports/naming, and `.env.example` template.
  - Automation engine with YAML rules and Telegram alerts, Prometheus/Grafana observability metrics, SQL query pack, and 6 baseline Metabase dashboards.
  - Deployment & tooling: multi-stage Docker build, ClickHouse 26.x and Python 3.14 compatibility, systemd units, install/run scripts, and bootstrap/smoke workflows.
- **Wildberries & Ozon collectors:**
  - WB: daily orders/sales backfill, funnel roll/backfill, token TTL checks, and auth validation.
  - Ozon: postings pagination, finance ingestion and staging pipeline, and capability degradation for optional methods.
  - Shared HTTP client with retries, `HTTP 429` handling, and circuit breaker; deterministic transform/mart reruns and `dim_product` sync.
- **Analytics & product modules:**
  - External competitor analytics (WB product card collector and Ozon public API analytics).
  - Niche search (category analytics mart) and SEO tools (keyword search result tracking).
  - Unit economics (product cost tracking and profit mart) and supply planning (stockout forecast and reorder calculator).
  - Ad performance/bidder analytics mart and Chrome browser extension with product overlay.
  - AI features (description generation and review reply drafts) and multi-user collaboration with role-based API keys.
- **Web UI & localization:**
  - Modern React SPA with MD3 light theme, bento grid layout, HashRouter, and synchronous `loadSettings()`.
  - Full Russian/English localization with language toggle and bilingual READMEs with screenshots of all 10 pages.
- **Production readiness hardening (Audit `P0`–`P2`):**
  - **P0 (critical):** removed insecure defaults with startup validation (`P0-01`), restricted admin control plane (`P0-02`), in-memory admin key (`P0-03`), retry/circuit-breaker fixes (`P0-04`), Ozon `canceled_at` parsing fix (`P0-05`), serialized rebuild jobs (`P0-06`), renewable Redis locks (`P0-07`), green CI gates and migration smoke (`P0-08`–`P0-09`), pinned deps/images (`P0-10`).
  - **P1 (operations):** worker/beat metrics and alerts (`P1-01`–`P1-02`), Celery Redis metadata limits (`P1-03`), Docker runtime hardening (`P1-04`), expanded integration/E2E tests (`P1-05`), scheduled data-quality checks (`P1-06`), API contract/query safety (`P1-07`), error sanitization (`P1-08`), SQL template caching (`P1-09`), operations docs/runbooks (`P1-10`).
  - **P2 (resilience & process):** reverse proxy and network segmentation (`P2-01`), environment separation (`P2-02`), backups and restore drill (`P2-03`), supply-chain security checks (`P2-04`), perf smoke and concurrency limits (`P2-05`), release management (`P2-06`), credential rotation and least privilege (`P2-07`), migration discipline (`P2-08`).
- **CI, security & dependencies:**
  - GitHub Actions pipeline (lint, tests, build, migrations, switched Black to `ruff format`), temporary Grype waiver for Python 3.14.x, and removed Grype SARIF upload to CodeQL.
  - Dependency bumps: `starlette` `1.3.1`, `httpx2` (`TestClient` compat), `packaging` `26.2`, `pygments` `2.20.0`, `ruff` `0.15.19`, `urllib3` `2.7.0`, `prometheus-client` `0.25.0`, `idna` `3.15`, `pydantic-settings` `2.14.2`, `pytest` `9.0.3`, `black` `26.3.1`, `actions/checkout` `7`.

### Migrations

- `0001_init`, `0002_stg`, `0003_marts`, `0004_finance`, `0005_audit`, `0006_fix_order_by`,
  `0007_competitor_tracking`, `0008_unit_economics`, `0009_supply_planning`, `0010_ad_performance`,
  `0011_collaboration`.
