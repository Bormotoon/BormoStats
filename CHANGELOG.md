# Журнал изменений

[English](CHANGELOG.en.md) · **Русский**

Здесь фиксируются все заметные изменения проекта. Проект придерживается
[семантического версионирования (SemVer)](https://semver.org/); для каждого релиза указаны
соответствующие миграции базы данных.

## [Не выпущено]

## [1.8.6] — 2026-12-29

**Релиз управления квотами и очередями Ozon и Яндекс Маркета, сверки баланса и CPO Ozon (миграции `0083`, `0084`), подтверждённых расчётов по актам ЯМ (миграция `0085`), статуса финансов в РНП и мультиплатформенной публикации Docker-образов в GHCR (`linux/amd64`, `linux/arm64`).**

### Добавлено

- **Мультиплатформенная публикация Docker-образов в GitHub Container Registry (GHCR):**
  - Добавлен workflow `.github/workflows/release-images.yml` для автоматической сборки и публикации образов `ghcr.io/bormotoon/bormostats-backend` и `ghcr.io/bormotoon/bormostats-worker` под `linux/amd64` и `linux/arm64` (включая Apple Silicon и ARM-серверы) по тегам `v*` и ручному `workflow_dispatch`, с OCI-метками, SBOM и build provenance attestations (`actions/attest-build-provenance`).
  - В `backend/Dockerfile` стадия `frontend-builder` переведена на `FROM --platform=$BUILDPLATFORM`, чтобы сборка статики Vite выполнялась нативно без эмуляции QEMU.
- **PR #161 — управление лимитами API Ozon и восстановление загрузок (`75d1619`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — внедрена централизованная система квот, шлюзов и восстановления задач Ozon (`common/ozon_gate.py`, `common/ozon_jobs.py`, `common/ozon_policy.py`, `common/ozon_report_quota.py`, `common/ozon_transport.py`, `collectors/ozon/managed_performance.py`, `workers/app/utils/ozon_dispatch.py`), добавлен сервис статуса `backend/app/services/ozon_sync_status.py`, shadow-скрипт `scripts/ozon_shadow.py`, отображение состояния и квот Ozon в `SyncPanel.jsx` (`frontend/src/utils/ozonSync.mjs`), документация `docs/ozon-quota-rollout.md` и тесты (вкл. `redis-server` в CI).
- **PR #162 — загрузка CPO Ozon по заказам и SKU (`ba261f4`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — добавлен сборщик официальных CPO-отчётов `collectors/ozon/cpo_reports.py`, модель `common/ozon_cpo.py`, таблица `raw_ozon_cpo_daily` (миграция `0083`), расписание в `workers/app/beat_schedule.py`, интеграция в `data_quality.py` / `history_archive.py` и тесты `tests/unit/test_ozon_cpo.py`.
- **PR #159 — сверка баланса и юнит-экономика SKU для Ozon (`33a3176`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — добавлены `common/ozon_finance_control.py`, `workers/app/utils/ozon_accrual_refresh.py` и таблица `raw_ozon_finance_superseded` (миграция `0084`) для безопасного обновления верифицированных дней; расширены расчёт и распределение юнит-экономики SKU в `common/article_economics.py` / `ArticleEconomicsService`, уведомления о сверке в `Economics.jsx` + Playwright e2e `economics-reconciliation-notices.spec.js` и набор unit-тестов.
- **PR #147 — очередь финансовых отчётов Яндекс Маркета, восстановление и контроль полноты (`943cd54`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — добавлены `common/ym_finance_run.py`, `common/ym_quota.py`, `workers/app/utils/ym_dispatch.py`, `workers/app/utils/ym_finance_run.py`, CLI `scripts/ym_quota_retry.py`, отображение состояния очереди и ожидания в `SyncPanel.jsx`, документация `docs/ym-finance-queue.md` и unit/worker-тесты.
- **PR #145 — отображение квот API Яндекс Маркета в блоке «Автоматический цикл синхронизации» (`5d9204f`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — в `SyncService` и `SyncPanel.jsx` (`frontend/src/utils/syncQuota.mjs`) выводятся лимиты генерации отчётов ЯМ и оставшееся время ожидания; добавлена документация `docs/ym-sync-quota-display.md` и тесты `tests/unit/test_sync_ym_quotas.py`.

### Исправлено

- **PR #160 — учёт подтверждённых расчётов по актам Яндекс Маркета (`d5b34bf`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — добавлена таблица `ym_verified_service_settlements` (миграция `0085`) и учёт верифицированных актов в `ArticleEconomicsService` и `common/ym_quota.py`; покрыто тестами `tests/unit/test_ym_verified_settlements.py`.
- **PR #157 — продолжение загрузки ЯМ после `NO_DATA` и сохранение истории отчётов (`4fe96d9`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — статус `NO_DATA` в `collectors/ym/client.py` и `ym_collect.py` больше не обрывает загрузку остальных окон, история отчётов сохраняется и отображается в `SyncService` / `SyncPanel.jsx`; добавлены тесты `test_ym_client_no_data.py`, `test_sync_ym_no_data.py`, `test_ym_no_data.py`.
- **PR #158 — сохранение формата месяца при подстановке параметров ClickHouse (`2b3d50c`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — исправлено экранирование/формат месяца в `backend/app/db/queries/sales_monthly.sql`, добавлен тест `tests/unit/test_sales_monthly_format.py`.
- **PR #156 — статус финансов в РНП для ЯМ с паритетом WB и Ozon (`6561a36`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — вынесен `backend/app/services/rnp_finance_status.py` и исправлен расчёт `finance_status` в `RnpService` для ЯМ, WB и Ozon; обновлены `test_rnp_finance_status.py`, `test_rnp_status_response.py` и e2e `ym-multi-campaign.spec.js`.
- **PR #146 — исключение повторного учёта бонусов и услуг ЯМ, распределение расходов по SKU и сохранение пустых партиций (`a612794`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — добавлен `common/ym_bonus_overlap.py`, скорректированы `ArticleEconomicsService`, `FinanceYmService`, `ym_collect.py` и `workers/app/utils/rebuilds.py`, добавлена документация `docs/ym-cost-reconciliation.md` и тесты.
- **PR #144 — согласование генерации отчётов ЯМ при `HTTP 420` (`6fd1405`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — скоординированы слоты генерации финансового отчёта, бонусов и услуг в `ym_collect.py` и `workers/app/utils/report_quota.py`, добавлена документация `docs/ym-finance-quota.md` и тесты `test_ym_finance_report_slots.py`.

### Инфраструктура и зависимости

- Обновлены зависимости и образы (Dependabot PR #148–#155): `clickhouse/clickhouse-server` `26.3.77.6 → 26.3.81.11` (#149), Python-пакеты (`prometheus-client`, `pyyaml`, `uvicorn`, `mypy`, `ruff`, #152; `types-pyyaml`, #153; `types-python-dateutil`, #154; `curl-cffi`, #155), frontend-пакеты (`lucide-react`, `motion`, `react-router-dom`, `@playwright/test`, `vite`, #150), `astro` в `/docs/starlight` (#151), `actions/upload-pages-artifact` (#148).

### Миграции

- `0083_ozon_cpo_daily.sql` (+ rollback `rollbacks/0083_ozon_cpo_daily.sql`): создана таблица `raw_ozon_cpo_daily` (`ReplacingMergeTree(ingested_at)`) для атомарных дневных снимков CPO-отчётов Ozon.
- `0084_ozon_finance_superseded.sql` (+ rollback `rollbacks/0084_ozon_finance_superseded.sql`): создана таблица `raw_ozon_finance_superseded` для сохранения устаревших версий финопераций Ozon перед обновлением верифицированного дня.
- `0085_ym_verified_service_settlements.sql` (+ rollback `rollbacks/0085_ym_verified_service_settlements.sql`): создана таблица `ym_verified_service_settlements` для подтверждённых расчётов по актам Яндекс Маркета.

## [1.8.5] — 2026-12-24

**Релиз стабильности ClickHouse, истории AI-ответов на отзывы, конкурентной аналитики (миграция `0082`) и оптимизации РНП с полным паритетом WB / Ozon / Яндекс Маркет.**

### Добавлено

- **История опубликованных AI-ответов на отзывы с редактированием и удалением (`4e9b363`):**
  - В раздел **«Отзывы → Автоответы»** (`frontend/src/pages/Reviews.jsx`) добавлена панель `AiReplyHistory` с выбором количества (`5/10/20/50`), миниатюрой и названием товара, отзывом покупателя, опубликованным AI-ответом, inline-редактированием и удалением с подтверждением (для WB кнопка удаления отключена с пояснением, т.к. API WB не поддерживает удаление ответов).
  - Добавлены API-эндпоинты `GET /api/v1/reviews/ai-history`, `PUT /api/v1/reviews/{marketplace}/{review_id}/reply` и `DELETE /api/v1/reviews/{marketplace}/{review_id}/reply` (WB `PATCH /api/v1/feedbacks/answer`, Ozon delete+recreate / `/v1/review/comment/delete`, ЯМ `goods-feedback/comments` update / delete; `422` для удаления на WB).
  - В `common/review_store.py` добавлены `STATUS_DELETED`, `AI_REPLY_SOURCES` и монотонный `next_reply_timestamp` для корректной победы правок/удалений в `argMax` внутри одной секунды. Покрыто тестами `tests/unit/test_reviews_ai_history_and_actions.py` (WB, Ozon, ЯМ, смешанный режим).
- **Конкурентная аналитика, семантика цен, наблюдаемость обхода и паритет Chrome-расширения (`b5a816a`, `1359bb7`):**
  - Адаптированы и перенесены из открытого проекта [Vladimir-Human/ru-marketplace-mcp](https://github.com/Vladimir-Human/ru-marketplace-mcp) (лицензия MIT) примитивы публичного парсинга и детерминированной аналитики для `wb`, `ozon`, `ym` и смешанного режима: единая таксономия ошибок `CompetitorErrorCode` (`rate_limited`, `timeout`, `transport_down`, `parser_drift`, `challenge_required`, `empty_product_shell`, `not_found`, `bad_request`, вкл. WB 498), защита от цен-ловушек (`collectors/competitor/coercion.py`), `PolitePacer` с feature-флагами `COMPETITOR_PARSING_ENABLED` и `COMPETITOR_CRAWL_LOGGING_ENABLED`, опциональный `curl_cffi` (`requirements-competitor-parsing.txt`).
  - Разделение цен кошельков и карт (`wb_wallet`, `ozon_card`, `yandex_pay`), обновлённые парсеры WB (`/cards/v4/detail`, `/exactmatch/ru/common/v9/search`, `basket_for_sku`, `decode_mojibake`), Ozon (`dweb_client`, zero-PII `parse_ozon_reviews`) и ЯМ (SSR `<noframes data-apiary='patch'>`, `OK_ZONE`, JSON-LD fallback, детектор SmartCaptcha), zero-PII классификатор сигналов отзывов (`review_signals.py`) и детектор фейковых скидок/выбросов цен (`price_signals.py`).
  - Новые API-эндпоинты наблюдаемости: `GET /api/v1/competitors/crawl-stats`, `/api/v1/competitors/crawl-logs`, `/api/v1/competitors/review-signals`, а также расширение оверлея `/api/v1/plugin` полями `price_wallet_rub`, `price_wallet_kind`, `source_tier` и флагами `fake_discount`.
  - В `browser_extension/{content,background}.js` и `/api/v1/extension` добавлен decoy-safe сбор цен с разделением `wb_wallet` / `ozon_card` / `yandex_pay`, отображение бейджей и зеркалирование в `raw_competitor_prices` (`source_tier='browser_extension'`) и таблицы наблюдаемости.

### Улучшено

- **PR #142 — оптимизация мониторинга РНП (`a61ecea`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — в `RnpService` переиспользуется один `TaxSettingsService` в пределах запроса (вместо повторного чтения `dim_tax_settings` на каждый SKU и период), а дневные строки (`orders_sku`, `sales_sku`, `adj_sku`, `ads_sku`, `profit_sku`) индексируются один раз по `(marketplace, account_id, product_id)` с сохранением порядка и полным паритетом всех 4 режимов (`wb`, `ozon`, `ym`, `all`). Обновлена документация `docs/performance.md`.

### Исправлено

- **PR #141 — коллизия псевдонима агрегации ClickHouse в рекламе ЯМ в РНП (`244ea5e`):** спасибо внешнему контрибьютору [@zap-ai-ru](https://github.com/zap-ai-ru) — переименован псевдоним `max(market_sku) AS mapped_sku` в `RnpService`, устраняя `HTTP 500` / `ILLEGAL_AGGREGATION (184)` на ClickHouse 26.x при выборе Яндекс Маркета или всех площадок.
- **Защита ClickHouse от OOM (`Code 241 MEMORY_LIMIT_EXCEEDED`, `293b16a`):** добавлены `infra/docker/clickhouse/config.d/memory.xml` (лимиты кэшей `mark_cache_size=256 MiB`, `index_mark_cache_size=64 MiB`, `uncompressed_cache_size=64 MiB`, `max_server_memory_usage_to_ram_ratio=0.85`, отключение тяжёлых диагностических `*_log` и TTL `query_log` 3 дня) и `infra/docker/clickhouse/users.d/memory.xml` (spill-to-disk `512 MiB`, `do_not_merge_across_partitions_select_final=1`, `join_algorithm=auto`); дефолт `CLICKHOUSE_MEMORY_LIMIT` увеличен с `2g` до `4g` (`reservation 1g`) в `docker-compose.yml` и `.env*.example`; добавлены тесты `tests/unit/test_clickhouse_memory_config.py`.
- **HTTP 500 на `/api/v1/sales/monthly`, `ILLEGAL_AGGREGATION` в экономике и диагностика 500-ошибок (`c8c98bd`):** в `sales_monthly.sql` убрана коллизия `%Y-%m` с Python pyformat (`substring(toString(toStartOfMonth(s.day)), 1, 7)` для всех площадок); в `article_economics_service.py` переименован `max(market_sku) AS mapped_market_sku`; в `logging.py` добавлен `format_exc_info` для полных трейсбеков в JSON-логах, а `unhandled_exception_handler` обогащён `request_id`, `route`, `exception_type` и маскированными `query_params`; зарегистрирован роутер `competitor_observability`; добавлен сьют `tests/unit/test_http500_fixes_and_logging.py`.
- **Автообучение `partnerId` ЯМ из финансов и человекочитаемые статусы синхронизации (`7eec6e2`):** `_load_ym_partner_directory` дообучает маппинг `partnerId → account_id` из однозначных верифицированных строк `raw_ym_finance FINAL` (не перезаписывая явный `YM_PARTNER_MAP` и `raw_ym_campaigns`); в `SyncService` добавлены `SYNC_REASON_LABELS_RU` и `_humanize_sync_error` для кодов ошибок WB, Ozon и ЯМ с сохранением машиночитаемых полей. Покрыто тестами `test_ym_partner_directory_learning.py` и `test_sync_error_humanization.py`.

### Миграции

- `0082_competitor_price_semantics_and_quality.sql` (+ rollback `rollbacks/0082_competitor_price_semantics_and_quality.sql`): добавлены колонки `price_wallet_rub`, `price_wallet_kind`, `source_tier` в `raw_competitor_prices` и `mrt_competitor_daily`; созданы таблицы `raw_competitor_crawl_runs` (TTL 90d) и `raw_competitor_crawl_logs` (TTL 30d).

## [1.8.2] — 2026-12-23

**Крупный релиз надёжности, безопасности, налогов и полного паритета WB / Ozon / Яндекс Маркет: закрыты все 6 системных паттернов продакшен-ошибок, добавлены настройки налогообложения на уровне аккаунта (миграция `0080`), исправлена маршрутизация и квотирование ЯМ (`united-netting`, `shows-sales`, `united-marketplace-services`), внедрена тенантная изоляция `sys_task_runs`, fail-safe защиты автобиддера и Ozon СНГ, стабильные ключи `ReplacingMergeTree` и сквозной `Europe/Moscow` (миграция `0081`).**

### Безопасность

- **Тенантная и аккаунтная изоляция `sys_task_runs` (`93d469a`):** добавлен единый модуль `common/task_runs.py` (`run_matches_accounts`, `query_scoped_task_runs`) с жёстким скоупингом по `(marketplace, account_id)` во всех 7 сервисах (`pnl`, `daily_pnl`, `article_economics`, `finance_ym`, `ads`, `rnp`, `sync`) — устранена кросс-тенантная утечка статусов и коллизия `"default"` между площадками.
- **Зависимости и CVE (`608f906`, `027fa79`, `17869f7`):** обновлён `es-toolkit` до `1.54.0` в `/frontend` (PR #139), добавлены override для `css-select` и `domutils` в `docs/starlight` (устранены CVE-2026-145158..145168).

- **`SEC-01`:** добавлена межтенантная проверка прав доступа в `/api/v1/plugin/product/{marketplace}/{product_id}` (`wb`, `ozon`, `ym`) и `FINAL` при чтении `raw_competitor_prices` / `raw_competitor_search`.
- **`SEC-02`:** дефолт `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS` изменён на `false`, запрещён в `prod`/`stage`, внедрена обязательная DNS-проверка и IP-pinning с блокировкой link-local / cloud metadata (`169.254.0.0/16`) и `0.0.0.0/8` во всех исходящих запросах BormoBridge (`follow_redirects=False`).
- **`SEC-03`:** строгий rate-limit `zone=sensitive` в Nginx расширен на `/api/v1/(auth|admin|organizations|users|integrations|marketplace-credentials|bridge)(/|$)`; `--forwarded-allow-ips "*"` заменён на `${UVICORN_FORWARDED_ALLOW_IPS}`.
- **`SEC-04` / `IMP-04`:** расширен `.gitignore` (ключи/дампы/XLSX), в `scripts/backup.sh` блокирующий `SAVE` заменён на `BGSAVE` с ожиданием `LASTSAVE` и обязательным `BACKUP_GPG_RECIPIENT` в `prod` (если не задан `ALLOW_UNENCRYPTED_BACKUP=1`).
- **`CODE-05`:** вынесена `sanitize_error_message()` в `collectors/common/redaction.py`, подключена в `workers/app/utils/runtime.py:log_task_run()` и `SyncService`.

### Исправлено

- **PR #138 — парсинг CSV и стабильность бонусов ЯМ (`fae24f3`, `7383ec6`):** спасибо внешнему контрибьютору [@mightlorgan](https://github.com/mightlorgan) — валидация колонок `united-netting` CSV с `doublequote=True`, сохранение идентичности бонусных транзакций и рекламных расходов.
- **Настройки налогообложения на уровне аккаунта и исправление расчётов (`476335b`, `6201e9f`):**
  - Добавлена таблица `dim_tax_settings` (миграция `0080`), API и UI раздела «Налоги» с настройкой режима налогообложения (УСН Доходы / Доходы − Расходы / ОСНО / НДС) по каждому кабинету `wb`, `ozon`, `ym`.
  - В `ArticleEconomicsService` пересчёт открытых месяцев по УСН «Доходы − Расходы» / ОСНО перенесён **после** резолва COGS и вычета рекламы/расходов, прокинут фактический `cogs_method` (`flat`/`fifo`/`weighted_avg`), убрана утечка Ozon-полей/примечаний в WB и ЯМ, исправлено умножение строк в `LEFT JOIN raw_ym_offer_mappings` (также в `RnpService`).
  - В `DailyPnlService` и `PnlService` добавлен каскад весов аллокации налога (`buyer → revenue → qty`) против обнуления подтверждённого налога ЯМ при `buyer_price = 0/NULL`, удалён YM-only фиктивный фолбэк `stg_sales.payout`, добавлен `account_id` в `is_filtered_for_loans`, FIFO/WA replay СНГ-выкупов Ozon переведён на `replay_start`, `_apply_finance_completeness` проверяет наличие продаж даже при `cogs_rub == 0`, а `today` переведён на `moscow_today()`.
  - В `FinanceYmService` исправлено суммирование `opening`/`closing`/`for_withdraw` по аккаунтам, расчёт `debt_delta` и `finance_status` в смешанном режиме, а также per-account фолбэк Ozon в `operations()`.
- **Маршрутизация, квоты и 3-площадочный паритет ретраев (`656a5e1`, `7855c26`, `93d469a`):**
  - Разделены пространства ID (`businessId`, `partnerId`, `campaignId`, `saleCampaignId`, `orderId`, `sku` vs `product_id`) в парсерах ЯМ и `ozon_stocks_snapshot`; добавлена нормализация научной нотации (`E8`/`E10`) для `offer_id`, многомагазинных `shop_id` и Ozon `sku_ad_reports`.
  - В `ym_collect.py` добавлены `ReportQuotaCoordinator` (атомарная Redis Lua-квота без токенов в ключах/логах), персистентный `ShowsSalesCheckpointStore`, полные учётные инварианты маршрутизации и статус `partial` без сдвига watermark для `united-netting` и `united-marketplace-services`; в `wb_collect.py` и `ozon_collect.py` учтены реальные `rejected` строки и статус `all_rows_rejected_or_filtered`.
  - Унифицирован rate-limit retry на WB, Ozon и ЯМ: конечный бюджет попыток (`rate_limit_budget_exhausted`), вызов `reset_rate_limit_budget` на успехе, `date_from`/`date_to` во всех rate-limit задачах (устранены `TypeError`), `max_attempts=1` на `POST /generate` ЯМ и `fbo_stocks` Ozon, убрана блокирующая 65 с пауза, добавлена обработка 429 в `wb_ads_daily` и `ozon_sku_ad_reports_daily` (с побатчевой вставкой до пометки батча завершённым), парсинг `X-Ratelimit-Reset` и HTTP-date `Retry-After`.
  - **Fail-safe защиты:** в `bidder.py` введён `BidderDataUnavailableError` (сбой ClickHouse безопасно пропускает правило без отключения A/B-hold, лимита расхода, оборачиваемости и маржи); в `ozon_cis_service.py` введён `OzonCisDataError` (исключён двойной учёт СНГ при сбое дедупликации).
  - **Стабильность PK, форматы и `Europe/Moscow`:** унифицирован `transaction_id` бонусов ЯМ при смене статуса, убраны волатильные `source_row_num`/`act_date` из `service_row_id`, заменён позиционный `idx + 1` в `ozon_realization_monthly` на детерминированный `UInt32` ключ, агрегированы дубли `(day, campaign_id, sku)` в `ozon_sku_ad_reports` (плюс `ordersMoney` и пробельные числа), отсеян пустой `accrual_id=""`, digest `AtomicOzonReportImporter` стал order-independent, `doublequote=True` включён для всех CSV-отчётов ЯМ, поддержаны `\n`-заголовки XLSX, Excel serial dates и конвертация Ozon/YM дат в `Europe/Moscow`.
  - **Паритет сервисов:** в `SyncService` добавлены per-account `finance_empty_with_orders`, `moscow_today()` и метаданные ретраев в `per_acc_runs`; в `AdsService` исправлен `services.applicable=False` при отсутствии ЯМ-аккаунтов; в `FreshnessService` сохранены бизнес-уровневые watermarks ЯМ.

- **`CODE-01`:** добавлен потокобезопасный `ThreadLocalChClient` поверх общего `urllib3.PoolManager` в `backend/app/db/ch.py` и `backend/app/core/deps.py`.
- **`CODE-02`:** исправлена TDZ-ошибка `ReferenceError: taxDisabled` в `frontend/src/pages/Economics.jsx`.
- **`DATA-01` / `IMP-03`:** добавлен модуль `common/dates_msk.py` (`MOSCOW_TZ`, `moscow_today`, `to_moscow_date`, `parse_wb_moscow_ts`, `next_updated_at`); устранены сдвиги дат WB на `-1` день и `+3 ч` скачки watermark.
- **`DATA-03`:** добавлен явный `'Europe/Moscow'` во всех SQL `toDate(...)` (`ozon_finance_to_stg.sql`, `ozon_sales_to_stg.sql`, `mrt_competitor_*.sql`, `serp_to_mrt.sql`).
- **`FIN-01`:** внедрён единый инвариант учёта рекламы для `wb`, `ozon`, `ym` в `mrt_pnl_monthly.sql`, `DailyPnlService` и `PnL.jsx` (`ads_in_accrued_rub`, `ads_unaccounted_rub`, `gross_profit_rub`, `operating_profit_rub`).
- **`FIN-02`:** исправлен знак `ad_direct_in_f` в `common/article_economics.py`.
- **`FIN-03` / `FIN-04`:** в `common/cogs_resolver.py` добавлен `ev.account_id` в `sku_token`, восстановлен закон сохранения стоимости для `weighted_avg` (в т.ч. при возвратах), исключены партии `in_transit`, добавлен хронологический replay FIFO/WA от `min(batch_date)` в `PnlService`, `DailyPnlService` и `ArticleEconomicsService`.
- **`FIN-05`:** добавлен `ASOF LEFT JOIN dim_offer_cost_history FINAL` по `(organization_id, offer_id)` и `day >= effective_day` в `mrt_profit_daily.sql` и `mrt_pnl_monthly.sql`; подключена историческая себестоимость по `on_day` в `ozon_cis_service.py` и `ArticleEconomicsService`.
- **`FIN-06`:** выкупы ЕАЭС/СНГ (`buyer_cis`) включены в налоговую базу Ozon в `PnlService` и `DailyPnlService`.
- **`FIN-07`:** поддержаны `Сторно продаж`, `Сторно возвратов`, `qty=0` и `snake_case` payload в `collectors/wb/parsers.py`, `common/article_economics.py`, `PnlService` и `DailyPnlService`.
- **`FIN-08`:** добавлен `frontend/src/utils/taxCalc.js` (вычет взносов 1% свыше 300 000 ₽ с лимитом ст. 430 НК РФ, переключатель «ИП с сотрудниками»), в `Taxes.jsx` подключён `/api/v1/pnl/daily` для подмесячных диапазонов и RU/EN переводы.
- **`FIN-09`:** исправлена формула `MODE_MARGIN` в `workers/app/tasks/repricer.py` (`breakeven * (1 - c) / (1 - c - m)`).
- **`FIN-10`:** проверки `actual > 0` и `os.fee > 0` в `ym_sales_to_stg.sql` и `mrt_price_current.sql` заменены на `IS NOT NULL`.
- **`FIN-11`:** исправлена `allocate_amount` в `common/finance.py` (обрезка отрицательных весов, безопасный возврат нулей при `total <= 0`, остаток на последний положительный вес).
- **`FIN-12`:** переведены пороги ABC на накопленную долю до текущего товара и нетто-выручку (`revenue - returns_rub`) в `mrt_abc_xyz_daily.sql` и `common/article_economics.py`.
- **`FIN-13`:** исправлен расчёт закрытых дней в `common/rnp_math.py`; `bidder.py` и `bidder_service.py` передают закрытый день `yesterday` в `compute_pacing`.
- **`FIN-14`:** защита от `UInt32`-переполнения в `mrt_profit_daily.sql` и `FULL OUTER JOIN` в `mrt_finance_daily_ozon.sql`.
- **`FIN-15`:** учтены процентные выплаты в `pnl_dds_bridge` (`balance_sheet_service.py`), добавлен `excluded_loan_interest_rub` в `DailyPnlService` и баннер в `PnL.jsx`.
- **`DATA-02` / `DATA-04` / `DATA-05` / `DATA-06`:** убран pre-delete во всех пересборках `transforms.py` и `marts.py` — внедрена атомарная публикация партиций через staging-таблицы (`atomic_replace_partitions` с расширением окна до начала месяца `toStartOfMonth(...)`) и insert-then-delete для снимков (`mrt_abc_xyz_analysis`, `mrt_supply_planning_daily`); добавлен `FINAL` в `mrt_competitor_*.sql`/`serp_to_mrt.sql`; `ORDER BY updated_at DESC, watermark_ts DESC` в `watermarks.py`; единый `common.dates_msk.next_updated_at` внедрён во все 10 мутабельных сервисов (`rnp`, `pnl`, `pim`, `repricer`, `organization`, `bidder`, `notes`, `adjustments`, `cashflow`, `supply_batch`).
- **`API-01` / `API-02` / `API-03`:** в `bidder.py` добавлена группировка минус-фраз по `(marketplace, account_id, campaign_id)` и защита `_load_turnover_days` от ложной автопаузы при пустом снимке остатков (`row_cnt == 0`); ночной глубокий ресинк финансов (45 дн.) для `wb`, `ozon`, `ym` в `beat_schedule.py`; вынесен единый `AccountCircuitBreaker` в `marketplace_actions.py` (мгновенное открытие на HTTP `401`/`403` и после 3 подряд сбоев `429`/`5xx`) для `bidder.py` и `repricer.py`.
- **`CODE-03` / `CODE-04`:** добавлен `is_ch_schema_missing_error()` в `backend/app/db/ch.py` — в `BalanceSheetService` и `RnpService` подавляются только ошибки отсутствующих опциональных таблиц/колонок (`UNKNOWN_TABLE`), а сбои сети/таймауты пробрасываются без тихих `0 ₽`; исправлена распаковка `/api/v1/kpis` (`r.items`) и баннер `failedWidgets` в `Dashboard.jsx`; добавлены `returns_rub`, `net_revenue_30d`, `acos_30d` (от чистой выручки) в `mrt_sales_daily.sql`, `v_kpi_sales_30d`, `kpis.sql`, `sales.sql`, `KPIs.jsx` и `Sales.jsx`.

### Добавлено

- **`IMP-01`:** добавлен сьют финансовых инвариантов `tests/unit/test_financial_invariants.py` (закон сохранения стоимости `fifo`/`weighted_avg`, инвариантность `date_from`, историческая себестоимость СНГ, исключение `in_transit`, мульти-аккаунтная изоляция, `allocate_amount`, `is_ch_schema_missing_error`, `next_updated_at`) и worker-тесты `atomic_replace_partitions` / `AccountCircuitBreaker` / `_load_turnover_days` в `tests/worker_suite/test_marts_cache.py`.
- **`IMP-02`:** добавлена проверка `zero_finance_with_sales` в `workers/app/utils/data_quality.py`, алерт `ZeroFinanceWithSales` в `infra/monitoring/prometheus/alerts.yml` и юнит-тест правила в `alerts.test.yml`.
- **`IMP-05`:** добавлен композитный эндпоинт `GET /api/v1/dashboard/summary` (`backend/app/api/v1/dashboard.py`) и подключён в `frontend/src/pages/Dashboard.jsx` с автоматическим fallback.
- **`TECH-XLSX`:** вынесен общий stdlib XLSX-билдер `common/xlsx_writer.py` (удалено ~28 КБ дублирования в 6 сервисах).
- **Контрактные тесты системных паттернов (`5eecabb`):** добавлены [INCIDENT_PATTERNS_AND_CHECKS.md](INCIDENT_PATTERNS_AND_CHECKS.md), `tests/unit/test_incident_patterns_contract.py` и `tests/worker_suite/test_incident_patterns_worker_contract.py` (включая AST-инспекцию всех `@shared_task` WB/Ozon/YM с rate-limit ретраями, тесты ID-разделения, тенантной изоляции `sys_task_runs`, fail-safe биддера/CIS, стабильности PK и границ суток МСК).

### Миграции

- `0079_schema_hardening_and_ttl.sql` (+ rollback `rollbacks/0079_schema_hardening_and_ttl.sql`): добавлена колонка `mrt_sales_daily.returns_rub`, обновлён `v_kpi_sales_30d` (`returns_rub_30d`, `net_revenue_30d`), `mrt_profit_daily` переведён на `ReplacingMergeTree(updated_at)` через `EXCHANGE TABLES`, добавлены TTL на `raw_serp_positions` (90d), `raw_competitor_prices` (180d), `raw_competitor_search` (90d), `raw_competitor_price_tracker` (180d).
- `0080_tax_settings.sql` (+ rollback `rollbacks/0080_tax_settings.sql`): добавлена таблица `dim_tax_settings` для хранения настроек систем налогообложения, ставок и НДС на уровне кабинета (`organization_id`, `marketplace`, `account_id`).
- `0081_msk_finance_and_pk_hardening.sql` (+ rollback `rollbacks/0081_msk_finance_and_pk_hardening.sql`): колонка `stg_finance_ops.day` переведена на `MATERIALIZED toDate(operation_ts, 'Europe/Moscow')` для полного паритета с `stg_sales`, `stg_orders` и `stg_stocks`.

## [1.8.1] — 2026-12-20

**Расширение встроенного онбординга по новым разделам v1.7.5–v1.8.0, полное обновление README (RU/EN) со всеми 36 свежими скриншотами, запуск GitHub Wiki с простыми гайдами по всем 27 разделам и фикс `.dockerignore` (без новых миграций БД).**

### Добавлено

- **Расширенные интерактивные туры (RU/EN) по новым и обновлённым разделам (`c303b2a`):**
  - Добавлен сквозной якорь `data-tour="fulfillment"` в `FulfillmentModelFilter.jsx` и общий шаг обучения для «Остатков», «Продаж», «Экономики» и «P&L».
  - Добавлены `data-tour` якоря и двуязычные пошаговые описания для **Оперативного РНП** (`windows`, `sku-monitoring`), **ДДС и платёжного календаря** (`summary`, `activities`, `calendar-horizon`), **Управленческого баланса** (`assets-liabilities`), **Остатков и партий Landed Cost / FIFO** (`stocks-tabs`, `cogs-method`, `sync-bridge`, `excel-supplies`), **Автобиддера v2** (`tabs`, `mode`, `simulate`), **многовкладочной Рекламы** (`attribution`, `sources`, `tabs`, `excel`), **Двойного ABC/XYZ + GMROI** (`filters`), **Экономики v2** (`recognition`, `full-export`) и **Воронки «До / После»**.
- **Обновление README (RU/EN) и генерация 36 скриншотов (`2ebf1b5`):**
  - Обновлён генератор [`frontend/scripts/readme-screenshots.mjs`](frontend/scripts/readme-screenshots.mjs): добавлены новые разделы `rnp`, `cashflow` и `balance`, актуальные моки для `ads/overview`, `bidder` v2 и двойного `abc-xyz` (вкл. корректную фильтрацию `marketplace=all`), поддержка `SCREENSHOT_PAGES` и флаг `--bypass-lock` для Vite 8.
  - Пересозданы все 36 скриншотов (`docs/screenshots/{ru,en}/*.png`), обновлена галерея, список эндпоинтов API, переменные окружения (`BormoBridge`, мульти-Campaign ID ЯМ), счётчики миграций (`0001–0078`) и тестов (`800+`), Quick Start и ссылка на документацию Starlight в `README.en.md`.
- **GitHub Wiki (17 страниц):** инициализирована и заполнена официальная Wiki репозитория, включая 5 подробных и понятных гайдов для новичков по всем 27 разделам BormoStats с живыми сценариями и примерами использования.

### Изменено и исправлено

- **Сборка Docker:** в `.dockerignore` добавлено исключение вложенных директорий `node_modules` и `dist` (`b16d255`).
- **Документация и релизная дисциплина:**
  - Синхронизирован и дополнен полный исторический журнал изменений (`v1.0.0`–`v1.8.0`) с учётом всех исправлений, PR `#129`–`#138` и обновлений безопасности (`3d53267`).
  - В [`AGENTS.md`](AGENTS.md) закреплено правило обязательного обновления `CHANGELOG.md` и `CHANGELOG.en.md` при каждом номерном релизе (`7b86aa1`).

### Миграции

- Новых миграций ClickHouse нет (актуальная схема — `0001`–`0078`).

## [1.8.0] — 2026-12-20

**Мега-релиз: Операционный РНП и План-Факт (Волна 1), Умный Автобиддер v2 для WB/Ozon/ЯМ (Волна 2), Финансовый блок «Финдиректор» с ДДС/Балансом/FIFO (Волна 3), а также паритет рекламы и финансов ТЗ 2.0/3.0 (миграции `0068`–`0078`).**

### Добавлено

- **Волна 1 — Операционный РНП, План-Факт, Двойной ABC+GMROI и Гипотезы (миграции `0070`–`0072`):**
  - **План-Факт с темпом выполнения (Pacing) и РНП-матрица (`/#/rnp`, `/api/v1/rnp/*`):** чистая математика планов и темпа месяца (`common/rnp_math.py`), эндпоинты `/plans`, `/copy-previous`, `/autofill`, `/monitoring`, `/pulse` (ежедневная матрица по кабинетам и SKU с ДРР по заказам и по выкупам) и 4-листовой XLSX-экспорт `/api/v1/rnp/export.xlsx`.
  - **Двойной ABC (Выручка × Маржа) + `ROI` и `GMROI` (`/#/abc-xyz`, `GET /api/v1/abc-xyz/export.xlsx`):** 11 аддитивных колонок в `mrt_abc_xyz_analysis` (класс по выручке × класс по марже с маркером убытка `D`, стоимость остатков, 60-дневные COGS/чистая прибыль, `ROI`, `GMROI`, `gmroi_annualized`, оборачиваемость) и быстрый фильтр «Пожиратели маржи».
  - **Сравнение воронок «До / После» (`GET /api/v1/funnel/compare`):** сравнение двух произвольных периодов с абсолютными и процентными дельтами по всем шагам воронки и привязкой попавших заметок/гипотез на страницах `Funnel` и `OzonFunnel`.
  - **Журнал гипотез и заметок (`/api/v1/notes`, `/api/v1/notes/timeline`):** таблица `dim_product_notes` (вкл. флаг `ab_hold_enabled` под Автобиддер v2) с отображением событий на графиках «Рекламы», «Воронки» и в РНП.
  - **Внешняя реклама и самовыкупы по SKU (`/api/v1/adjustments`, CSV/XLSX импорт):** таблица `dim_sku_adjustment` и сквозная интеграция в `ArticleEconomicsService`, `DailyPnlService` и `PnlService` с разделением `organic_revenue_rub` и `self_buyout_revenue_rub` без двойного счёта и с сохранением копеечной точности при отсутствии корректировок.
- **Волна 2 — Умный Автобиддер v2 на WB, Ozon и Яндекс Маркет (миграции `0073`–`0075`):**
  - **Детерминированное алгоритмическое ядро (`common/bidder_engine.py`, `bidder_forecast.py`, `bidder_clusters.py`):** адаптивные окна `(7, 14, 30, 60, 90)` + байесовское сглаживание CTR/CR, иерархический контроллер `DRR → CPO` от фактического среднего чека и юнит-экономики, связка с РНП-планом (`resolve CPO`), расписание `7×24`, дежурная ставка (`standby_bid`), защита остатков (`out-of-stock guard`), режим `A/B Hold` и кластерный цикл `FULL/PFO/GAP` с авто-минусацией, cooldown и защитными паузами.
  - **Паритет write-адаптеров и расширение браузера v1.4.0:** новый `OzonAdsActionsClient` (Ozon Performance CPC/CPM, дневной бюджет, пауза/запуск), расширенный клиент кластеров и минус-фраз WB (`wb_ad_clusters_daily`), процентный буст ЯМ; обновление `browser_extension` v1.4.0 с разделением `organic_position` vs `ad_position` и позиций конкурентов (`raw_serp_positions`).
  - **Память решений и обновлённый UI (`/#/bidder`, `fct_bidder_decisions`):** объяснимый аудит каждого решения (`reason_code`, `reason_human`, срез метрик), сохранение `dry_run=true` по умолчанию, kill switch и новый интерфейс с конструктором стратегий, визуальной сеткой `7×24`, таблицей кластеров, лентой решений и бейджем `A/B Hold`.
- **Волна 3 — Финансовый блок «Финдиректор» (миграции `0076`–`0078`, RBAC `Owner`/`Admin`):**
  - **Партионная себестоимость Landed Cost / FIFO / Weighted Avg (`/api/v1/supplies`, вкладка в `#/stocks`):** `dim_supply_batch`, `common/cogs_resolver.py` (режим `flat` по умолчанию для 100% обратной совместимости, плюс `fifo` и `weighted_avg` с поддержкой возвратов и синхронизацией BormoSklad через `BormoBridge`).
  - **ДДС (Cash Flow), Платёжный календарь и Займы (`/#/cashflow`, `/api/v1/cashflow/*`, `workers/app/tasks/cashflow.py`):** счета/кассы (`dim_cash_account`), журнал операций с авто-выплатами от WB/Ozon/ЯМ и CSV/1С-импортом, прогноз кассового остатка на 30/60/90 дней с детектором **кассовых разрывов** и алертами в Telegram, учёт займов/инвестиций (`common/financing_math.py`: проценты → в P&L, тело + проценты → в ДДС).
  - **Управленческий баланс (`/#/balance`, `/api/v1/balance/*`):** консолидированные активы (деньги + дебиторка WB/Ozon/ЯМ + остатки по себестоимости на складах МП, своём складе и в пути), пассивы (займы + начисленные неоплаченные налоги/НДС), собственный капитал, 12-месячная EBITDA, капитализация (`k × EBITDA`), эффективность команды и многолистовой XLSX-экспорт.
- **Паритет рекламы и финансов ЯМ / ТЗ 2.0–3.0 (миграции `0068`–`0069`):**
  - Банковские платёжные поручения, дедупликация платёжек и агентские отчёты ЯМ (`0068`), защита от пустых финансовых выгрузок при наличии продаж (`empty_*_with_sales`) для всех 3 площадок, исправление внереализационных заказов и возвратов бонусов, сквозной режим признания (`recognition_mode`: `operations` / `delivery`), многолистовой экспорт «Экономики» с листом `Operations` и расширенный блок «Финансы».
  - Дуальные датасеты «Буст продаж (показы)» + разделение сервисов по кабинетам (`0069`), `AdsService` overview, 6-листовой XLSX-экспорт рекламы, null-безопасный ДРР, многовкладочная страница «Реклама» с полным паритетом WB / Ozon / ЯМ и приёмочные тесты ТЗ 2.0/3.0.

### Изменено и исправлено

- **Яндекс Маркет и миграции:**
  - Валидация CSV отчётов взаимозачёта (`united-netting`) и сохранение идентичности бонусных транзакций (#138).
  - Исправлена агрегация при откате миграции `0067` и ряд багов в YM-воркерах.
- **Полный 4-режимный паритет (`wb`, `ozon`, `ym`, сводный режим):** закреплён единый контракт по всем новым и обновлённым модулям, UI и XLSX без утечки терминологии одной площадки в другие; физически уникальные механики (кластеры WB, `favorites` в воронке, бонусный контур ЯМ, СНГ-выкупы Ozon) возвращают `null` / `—` / `"Не применимо"`.
- **Обучение и E2E:** добавлены туры для новых разделов (всего 27 страниц), E2E-спеки `rnp-wave1.spec.js`, `bidder-v2.spec.js`, `finance-wave3.spec.js` (28 сценариев Playwright).
- **Безопасность, зависимости и инфраструктура:**
  - Зафиксирован security-waiver для `CVE-2026-147483` до выхода исправления в Python 3.16.
  - Обновлены зависимости и базовые образы: `lucide-react` `0.460.0 → 1.93.0` (#135), `frontend-minor` (#134), `python-minor` (#137), `docs-minor` Starlight (#136), `github/codeql-action/upload-sarif` (#129), `redis` `8.12.1 → 8.12.2` (#131), `nginx` (#130), базовые образы `python` для `backend` (#132) и `workers` (#133).
  - Добавлены правила атрибуции внешних PR и обязательного паритета 3 площадок; папка `docs/collaborators` исключена из git.
- **Стабилизация и качество кода:** устранены ошибки `mypy` в `finance_ym_service.py` и `article_economics_service.py` (0 ошибок на 233 файлах), исправлены `test_history_store.py`, `test_ym_multi_campaign_workers.py`, `test_ym_ads_acceptance.py` и `smoke.spec.js`; форматирование `ruff` приведено к 100% по всем 459 файлам.

### Миграции

- `0068_ym_finance_bank_orders_and_agent_reports`: банковские платёжные поручения, дедупликация платёжек и агентские отчёты ЯМ.
- `0069_ym_ads_parity_and_services`: дуальные датасеты «Буст продаж (показы)» и разделение сервисов по кабинетам/кампаниям.
- `0070_abc_margin_gmroi_and_notes`: 11 колонок двойного ABC (выручка × маржа), `ROI`/`GMROI` и журнал гипотез `dim_product_notes`.
- `0071_sku_adjustments_external_ads_buyouts`: таблица `dim_sku_adjustment` для внешней рекламы и самовыкупов по SKU.
- `0072_sales_plans_rnp`: таблицы планов продаж и РНП-матрицы.
- `0073_bidder_v2_rules_and_schedules`: правила и расписания `7×24` для Автобиддера v2.
- `0074_ad_clusters_and_serp_ext`: `wb_ad_clusters_daily` и расширенные позиции выдачи `raw_serp_positions`.
- `0075_bidder_decision_memory`: журнал объяснимых решений `fct_bidder_decisions`.
- `0076_supply_batches_landed_cost`: партионная себестоимость `dim_supply_batch` (Landed Cost / FIFO / Weighted Avg).
- `0077_cashflow_calendar_and_loans`: счета ДДС `dim_cash_account`, платёжный календарь и займы/инвестиции.
- `0078_balance_sheet_snapshots`: снимки управленческого баланса.

## [1.7.5] — 2026-12-16

**Сквозной разрез по модели фулфилмента (`FBO/FBW/FBY` | `FBS` | `DBS/rFBS`), мульти-Campaign ID Яндекс Маркета (#128), склады продавца WB/Ozon и Экономика v2.**

### Добавлено

- **Сквозной разрез и фильтр `fulfillment_model` (WB + Ozon + ЯМ, миграция `0067`):**
  - Единый канонический модуль `common/fulfillment.py`, колонка `fulfillment_model` в `stg_orders` / `stg_sales` и включение её в `ORDER BY` витрин `mrt_sales_daily`, `mrt_finance_daily`, `mrt_profit_daily` и `mrt_pnl_monthly` (с безопасным откатом без потери данных).
  - Точное извлечение модели для всех 3 площадок: `warehouseType` / `srid` / `raw_wb_warehouses` для WB, `delivery_schema` / `raw_ozon_postings` и детальная разбивка категорий (`logistics`, `reverse_logistics`, `acquiring`, `penalties`) для Ozon, `raw_ym_campaigns` для ЯМ.
  - Фильтрация и изоляция `QueryCache` в `/api/v1/stocks/current`, `/api/v1/sales/daily`, `/api/v1/economics`, `/api/v1/economics/operations`, `/api/v1/pnl`, `/api/v1/pnl/daily` и CSV-экспортах.
  - Строгий закон сохранения (`FBO + FBS + DBS + unattributed == All`): общекабинетные удержания, реклама и `dim_additional_expense` не дублируются между моделями и отображаются в `excluded_unattributed_rub`.
  - Единый UI-компонент `FulfillmentModelFilter` + `FulfillmentModelBadge` (синхронизация с URL) на страницах «Остатки», «Продажи», «Экономика» и «P&L».
- **Мульти-Campaign ID Яндекс Маркета (#128):**
  - Поддержка нескольких Campaign ID через запятую в `YM_CAMPAIGN_ID` (`FBY`, `FBS`, `DBS`, `Express` одного `Business ID`), авто-обнаружение кампаний через API, переключатель кабинетов в интерфейсе и анти-дублирование расчётов по кабинетам.
- **Склады продавца WB и Ozon + паритет FBS/rFBS (миграция `0066`):**
  - Справочники `raw_wb_warehouses` и `raw_ozon_warehouses`, сбор и обновление остатков FBS/rFBS с проверкой владения складом на сервере.
- **Юнит-экономика v2 (миграция `0065`):**
  - Детализация операций по артикулам (`/api/v1/economics/operations` + модальное окно drilldown), историческая себестоимость, подтверждённая нулевая себестоимость и полный паритет статусов покрытия для WB, Ozon и ЯМ.

### Изменено и исправлено

- **Перенос Настроек в основную рабочую область:** панель настроек вынесена из бокового меню в `#/settings` с обновлением туров, локализации ЯМ и E2E-тестов.
- **Паритет экономики и сверки (ТЗ 1.3 и Ozon ТЗ 1.0):** унифицированы `reconciliation_status`, расчёт неттинга/возвратов и `commission_rf` ЯМ, уточнён fallback листа `netting_bonuses` и фильтрация по Campaign ID; добавлены приёмочные тесты Ozon ТЗ 1.0 (Tests 01–08), матрица паритета 3 площадок и XML-тесты XLSX; задокументированы мульти-Campaign ID ЯМ (`FBY`/`FBS`/`DBS`/`Express`) и шаблоны `.env`.
- **Безопасность и стабильность:** усилены строгие `N:1` `LEFT JOIN` в SQL-трансформациях, исправлена агрегация в `finance_daily.sql` и `funnel.py`, а также отображение всех столбцов таблицы в `Sales.jsx`.

### Миграции

- `0065_economics_v2_precision`: точность расчётов Юнит-экономики v2 и аудит источников Ozon.
- `0066_wb_ozon_warehouses_and_fbs_parity`: справочники складов продавца WB/Ozon, `fulfillment_model` и паритет FBS/rFBS.
- `0067_fulfillment_model_analytics_parity`: сквозной разрез `fulfillment_model` в staging-таблицах и витринах аналитики.

## [1.7.0] — 2026-12-12

**Интерактивные туры по всем разделам интерфейса (RU/EN), прогресс обучения, UX-обновление таблиц/списков/настроек, экономика Яндекс Маркета (ТЗ 1.3) и усиление безопасности API и выгрузок.**

### Добавлено

- **Интерактивное обучение по интерфейсу (#127 + развитие):**
  - Пошаговые двуязычные (RU/EN) туры на экране входа и во всех 23 разделах с ленивой загрузкой `Guide.js 0.1.0` (MIT), учётом прав текущей роли, `prefers-reduced-motion`, блокировкой фона (`inert`) и возвратом фокуса.
  - Управление с клавиатуры: `?` открывает меню обучения вне полей ввода, `←`/`→` переключают шаги, `Esc` завершает тур; кнопку можно скрыть в браузере и вернуть через **Настройки → Вернуть кнопку обучения**.
  - Локальный трекинг прогресса прохождения (`Пройдено: X из 23` в `localStorage` без ПД), бейдж **«Пройдено»**, кнопка повторного прохождения и сброса прогресса.
  - Юнит-тесты целостности и XSS-безопасности туров (`guide.test.mjs`) и расширенный набор Playwright E2E-тестов (18 сценариев).
- **Быстрый переход в BormoSklad:** кнопка **«Открыть склад»** в шапке интерфейса при активном подключении BormoBridge (открывается в новой вкладке).
- **Стилизация выпадающих списков:** единый стиль `<select>` во всём приложении (включая таблицы и календарь) с прогрессивным `appearance: base-select` и системным фолбэком.

### Изменено и исправлено

- **Экономика Яндекс Маркета (ТЗ 1.3):** реализован пре-неттинг сервисной базы, контур бонусов (`bonus_accrued_rub`, `bonus_netted_rub`), покрытие по подтипам заказов, стабильность `tx_id`, дедупликация, блокировки и статус покрытия.
- **UX таблиц, сайдбара и истории (#127):**
  - Независимая прокрутка панели настроек в боковом меню и адаптивная раскладка полей `BormoSkladBridgeCard` через `@container`.
  - Перевод названий датасетов `sales`/`stocks` («Продажи» / «Остатки») и пропуск отсутствующих полей сводки в «Истории».
  - Прокрутка таблицы в «Ценах» без сдвига всего документа на десктопе, скруглённые отступы скроллбаров в `DataTable` и зазор `6px` у сумм в P&L.
  - Обновлены RU/EN руководства Starlight по обучению и подключению BormoSklad.
- **Безопасность API и выгрузок:**
  - Отключено HTTP-кеширование ответов API (`Cache-Control: no-store`) с сохранением защитных заголовков и на ответах с ошибками (#126), усилен фолбэк `X-Request-ID`.
  - Расширена защита от формульных инъекций в CSV/таблицах для заголовков и строк (#125) с усиленной проверкой числовых значений.
- **Стабильность продакшена и инфраструктура:** исправлены SQL воронки, импорт воркера моста, WB Adverts v3, DNS Redis для `llama.cpp`, настройка `host-gateway` в docker-compose, а также форматирование `ruff` и предупреждение `mypy` о затенении переменной цикла в `bridge_service`.

### Миграции

- `0064_ym_economics_netting`: таблицы и поля пре-неттинга сервисной базы, контура бонусов и стабильных `tx_id` для Яндекс Маркета (ТЗ 1.3).

## [1.6.0] — 2026-12-11

**Интеграция BormoBridge v1 ↔ BormoSklad (схема БД, API, воркеры, ERP-индикаторы в UI, автовыгрузка отчётов реализации, PIM-каталог, реактивный пересчёт витрины Репрайсера, пакетное FBS-делегирование и диагностика), а также новый сайт документации на Starlight (RU/EN) и обновления зависимостей.**

### Добавлено

- **BormoBridge v1 ↔ BormoSklad (базовая интеграция, миграция `0063_bormosklad_bridge`):**
  - Схема ClickHouse (`0063_bormosklad_bridge`), настройки окружения, wiring в Celery и реализация API/сервиса/воркер-задач BormoBridge v1 с тестами.
  - Интеграция ERP COGS, OPEX, остатков и FBS-делегирования в экономику, ценообразование и остатки.
  - UI-компонент `BormoSkladBridgeCard` и ERP-индикаторы на страницах «Цены» и «Остатки».
- **Сайт документации на Starlight (`docs/starlight`, PR `#122`):**
  - Руководства для продавцов, операторов и разработчиков, матрица возможностей маркетплейсов и примеры интеграции, workflow публикации на GitHub Pages и фавикон BormoStats.
  - Руководство по подключению BormoSklad ERP в 1 клик, полная английская локаль (`en`), недостающие скриншоты, документация BormoBridge v1 API, ссылки редактирования и пути CI.
  - Благодарность внешнему контрибьютору [@rGillyazanov](https://github.com/rGillyazanov) за вклад в документацию Starlight (`#122`).
- **PIM-каталог и диагностика моста:**
  - Эндпоинт `GET /api/v1/bridge/catalog-cards` для передачи карточек и штрихкодов в BormoSklad (`sync_pim_catalog`).
  - Эндпоинты `POST /api/v1/bridge/ping` (проверка связи и замер задержки) и `GET /api/v1/bridge/unmatched-skus` (артикулы без привязки к FIFO-себестоимости).
  - Кнопка **«Проверить связь»**, отображение `last_synced_at` / `last_error` и отдельная настройка `delegate_fbs_stocks` в `BormoSkladBridgeCard`.
- **Автоматическая выгрузка отчётов реализации:** Celery-задача `tasks.bridge.push_closed_realizations` по расписанию (ежедневно в `04:15 UTC`) с распределением реальной логистики из `mrt_finance_daily`.
- **Мультистрочные ERP-черновики:** поддержка `lines`, `warehouse_id`, `target_wh_id`, `counterparty_id` и валидация `plan_id` для `productiontask` в `POST /api/v1/bridge/erp-drafts`.
- **Реактивная защита Репрайсера:** автоматический пересчёт `mrt_price_current` после получения обновлённой себестоимости из BormoSklad.
- **Переменная окружения `BORMO_BRIDGE_SELF_URL`:** явный внутренний адрес BormoStats для обратных вызовов моста в Docker/LAN.

### Изменено и исправлено

- **Безопасность:** закрыт IDOR в `push_realization_to_sklad` (`INNER JOIN dim_account` по `organization_id`), добавлена проверка `status == 'active'` и защита от replay при HMAC-аутентификации, убран небезопасный fallback-секрет pairing-кодов, заблокированы IPv4-mapped IPv6 и `0.0.0.0` в SSRF-валидаторе.
- **Целостность данных:** запрос FBO-остатков теперь берёт `max(day)` в разрезе каждой пары `(marketplace, account_id)` организации; добавлена обработка OPEX tombstones (`is_deleted`) и очистка старого месяца при переносе даты расхода.
- **Надёжность и скорость:** ошибки изолированы по организациям в `sync_bormosklad_bridge` и по потокам COGS/OPEX/FBO в `sync_now`; делегирование FBS-остатков переведено на 1 пакетный вызов `/fbs-stock-delegate-batch`; `PUT /options` и `POST /disconnect` синхронизируются с пиром двусторонне; исправлен баг лишних запросов `GET /status` при вводе URL в UI.
- **Зависимости и безопасность (Dependabot):**
  - Python: `cryptography` `50.0.2 → 51.0.1` (`#121`), `types-pyyaml` (`#120`), группа `python-minor` (`#119`).
  - Frontend и документация: `motion` `14.14.0 → 15.0.1` (`#118`), `frontend-minor` (`#117`), override `css-what` `^8.1.0` в `docs/starlight`.
  - Docker и CI: `redis` `8.12.0 → 8.12.1` (`#123`), `clickhouse/clickhouse-server` (`#116`), `nginx` (`#115`), группа GitHub Actions (`#124`).

### Миграции

- `0063_bormosklad_bridge`: таблицы, настройки и журнал синхронизации BormoBridge v1 ↔ BormoSklad.

## [1.5.5] — 2026-12-09

**Самодостаточный Docker-appliance («Zero-Host-Dependency»), автоматический `migrator`, сетевой доступ `backend` и защита диска от переполнения системными таблицами (миграция `0062`).**

Обновление: `make upgrade` (или `make upgrade ENV_FILE=.env.prod.local` для отдельного файла окружения) — автоматически создаёт бэкап, обновляет образы, накатывает миграции через `migrator` и проверяет `/ready`.

### Добавлено

- **Автоматический init-контейнер `migrator` (`scripts/docker_migrate.py`)**:
  - В `backend/Dockerfile` и `workers/Dockerfile` включена директория `scripts/` (в `workers/Dockerfile` — явным списком слоёв).
  - В `infra/docker/docker-compose.yml` добавлен одноразовый сервис `migrator` (`restart: "no"`), который перед стартом `backend`, `worker` и `beat` ждёт готовности ClickHouse, создаёт/проверяет пользователей БД, накатывает ожидающие миграции и проверяет контракт ключевых таблиц.
- **Безопасное обновление одной командой (`scripts/upgrade.sh`, `make upgrade`)**:
  - Автоматический предрелизный бэкап через `scripts/backup.sh`, обновление или сборка образов (с поддержкой `BACKEND_IMAGE` / `WORKER_IMAGE`), запуск `migrator`, перезапуск с `--remove-orphans` и ожидание `/ready`.
- **TTL для системных таблиц (миграция `0062_system_tables_ttl`)**:
  - Добавлен TTL 90 дней для `sys_task_runs` (`started_at`) и 365 дней для `sys_audit_log` (`event_ts`) с откатом в `rollbacks/0062_system_tables_ttl.sql`.

### Изменено и исправлено

- **Сетевая топология `backend`:** сервис `backend` подключён к сетям `ops` и `private` (для исходящих HTTPS-запросов к API маркетплейсов, внешним LLM и DNS при проверке вебхуков); `redis` остаётся строго в `private` (`internal: true`).
- **Нулевые зависимости на хосте:**
  - Из `scripts/bootstrap.sh` и `scripts/run_local.sh` удалена зависимость от хостового `.venv` / `clickhouse-connect`; добавлены fallback-запуски `init_env.py` и `check_tokens.py` через Docker, проверка Python `>= 3.10` и понятный баннер первого входа с `ADMIN_API_KEY`.
  - В `scripts/gen_tls_cert.sh` добавлен fallback через `alpine/openssl` с `--user "$(id -u):$(id -g)"`.
- **Тесты:** добавлены `tests/unit/test_docker_migrate.py` и `tests/unit/test_docker_appliance.py`.

## [1.5.0] — 2026-12-09

**Опциональные автоответы на отзывы на основе `llama.cpp`, коллектор рекламы Wildberries, планирование поставок (прогноз до обнуления и дозаказ), помесячные продажи, расширение окна аналитики до 730 дней, унификация часового пояса `Europe/Moscow` и оркестрация витрин (миграции `0058`, `0060`–`0061`).**

Обновление: сначала сделайте резервную копию ClickHouse (`make backup`), затем примените миграции `0058`, `0060`–`0061` (`make migrate`) и пересоберите стек (`make up`).

### Добавлено

- **Автоответы на отзывы на базе `llama.cpp` (миграция `0058_llama_cpp_review_auto_replies`, добавлена в git перед `v1.4.4`)**:
  - В `dim_review_settings` добавлены колонки `llama_cpp_enabled`, `auto_with_text_enabled` и `text_mode_1..text_mode_5` (с откатом в `rollbacks/0058_llama_cpp_review_auto_replies.sql`); таблица добавлена в `EXPECTED_SCHEMA` (`data_quality.py`).
  - Двухступенчатый промпт-движок `REVIEW_SYSTEM_PROMPT` с защитой от prompt-инъекций (`<review>...</review>`) и матрица инструкций `RATING_GUIDELINES` для всех 10 комбинаций `(rating 1..5, has_text True/False)`; клиент `llama.cpp` (`LLAMA_CPP_URL`, `LLAMA_CPP_API_KEY`, `LLAMA_CPP_MODEL`, `LLAMA_CPP_TIMEOUT_SECONDS`), отдельный рубильник `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` и Compose-оверлей `infra/docker/docker-compose.llamacpp.yml`.
  - На вкладке «Автоответы» в `Reviews.jsx` и в `SettingsPanel.jsx` добавлены переключатели `llama.cpp` и режимов ответов на отзывы с комментарием и без (RU/EN).
- **Коллектор рекламы Wildberries и синхронизация кампаний Ozon (миграция `0060_wb_ads_and_cleanup`)**:
  - Добавлена миграция `0060_wb_ads_and_cleanup.sql` (+ откат), трансформация `wb_ads_to_stg.sql`, методы промо-API в `WbApiClient`, задачи `wb_campaigns_snapshot` и `wb_ads_daily` в расписании Celery Beat, архивирование истории и обслуживание.
  - Бэкфилл рекламы WB и Ozon интегрирован в `SyncService`, `AdminService`, `scripts/backfill.py` и `AdminActions.jsx`.
  - В `OzonPerformanceClient.campaigns()` добавлена пагинация и синхронизация `dim_ad_campaign` в `ozon_campaigns_snapshot`.
- **Планирование поставок и строковый `product_id` (миграция `0061_supply_and_profit_product_id_string`)**:
  - В `mrt_supply_planning_daily` и `mrt_profit_daily` тип `product_id` переведён на `String` (миграция `0061` + откат).
  - В `GET /api/v1/stocks/current`, `stocks.sql` (с CTE `product_totals` по суммарному остатку аккаунта на всех складах) и `Stocks.jsx` добавлены метрики `avg_daily_sales_14d`, `days_until_stockout` и `reorder_qty`.
- **Помесячные продажи, окно 730 дней и экспорт**:
  - Лимит окна запросов `MAX_DATE_WINDOW_DAYS` увеличен до `730` дней (`DateRangePicker.jsx` до 730 дней); глобальные фильтры `FiltersBar` + `DateRangePicker` включены на страницах `Economics`, `PnL`, `Taxes` и `SalesMonthly` с сохранением в `Layout.jsx`.
  - Добавлен эндпоинт `GET /api/v1/sales/monthly` (`sales_monthly.sql`), на который переведена страница `SalesMonthly.jsx`; датасеты `sales_monthly` и `finance_daily` добавлены в `common/exports.py`.

### Изменено и исправлено

- **Оркестрация витрин, чанкание коллекторов и `Europe/Moscow`**:
  - Перестроение витрин `build_marts_backfill_days` связано цепочкой после `transform_backfill_days` (`chain_marts=True`) для исключения коллизий блокировок `rebuild_pipeline`; во всех backfill-задачах WB/Ozon/YM глубина считается от текущей даты по `Europe/Moscow`.
  - Реализовано разбиение диапазонов >30/31 дня на чанки в `ozon_cis_buyouts_daily`, `ozon_ads_daily` и `WbApiClient.promotion_fullstats`.
  - Часовой пояс `Europe/Moscow` и модификатор `FINAL` унифицированы в SQL-трансформациях, витринах, `competitor_collect.py`, `data_quality.py` и правилах `automation/rules/*.yml`.
- **Юнит-экономика, P&L, Налоги, Воронка и PIM**:
  - В `ArticleEconomicsService` устранено двойное списание рекламы ЯМ и выполнена безусловная реклассификация маркетинговых расходов ЯМ; добавлена поддержка `YM_ALLOW_BUSINESS_WIDE_ADS` для мультишоп-кабинетов ЯМ; fallback `dim_product_cost` ограничен `organization_id == 'default'`; изолирован кэш `SyncService` между арендаторами.
  - В `PnlService` исправлены запросы к `raw_wb_sales_report` и `raw_ozon_cis_buyouts`; в `Taxes.jsx` расчёт базы УСН учитывает продажи и возвраты, добавлена карточка `net_accrued`.
  - В `PimService` добавлен JOIN `dim_product` с `dim_product_pim`, в `Pim.jsx` — URL-кодирование параметров `PATCH`; в воронку `WB`/`YM` добавлены `stock`/`stockFbs` и атрибуция рекламы ЯМ через `raw_ym_ads` + маппинги офферов.
- **Биддер, загрузка отчётов ЯМ, rate limit и тесты**:
  - В `parse_wb_campaigns` добавлено извлечение CPM из `autoParams`, `unitedParams` и `params`; `plan_bid_change` поддерживает правила при `current_cpm is None`; в `Bidder.jsx` добавлено уведомление о read-only режиме для Ozon.
  - В `YmClient._download_report` добавлена валидация URL и ретраи; в `backend/app/core/ratelimit.py` расширен `_ADMIN_PREFIXES` (`/api/v1/sync`, `/pricing`, `/costs`, `/ai`, `/reviews`).
  - В `tests/integration/conftest.py` добавлена очистка 14 новых таблиц в `TRUNCATE_TABLES` и контрактные тесты `stocks.sql` по нескольким складам.
- **Документация и скриншоты:** обновлён генератор скриншотов и пересозданы RU/EN скриншоты, README, CHANGELOG и `Makefile` для `v1.5.0`.

## [1.4.4] — 2026-12-09

**Самовосстановление исторических данных юнит-экономики Яндекс Маркета, проверка контрактов, исправления парсинга дат и Celery, а также ранняя поставка модуля автоответов `llama.cpp` (миграции `0058`–`0059`).**

### Исправлено и добавлено

- **Миграция ClickHouse (`0059_rebuild_ym_marts_and_backfill_buyer_price`)**:
  - Перестроение витрин ЯМ и бэкфилл `buyer_price` / `buyer_revenue` для исторических заказов, многотоварных распределений комиссий и расчётов в `ArticleEconomicsService`, `DailyPnlService`, `mrt_price_current.sql` и `ym_sales_to_stg.sql`.
- **SQL-схемы, конфигурация и контракты**:
  - Выровнены запросы `v_offer_cost` и рекламных показателей с актуальной схемой ClickHouse (`funnel.py`, `ArticleEconomicsService`).
  - Исправлен парсинг дат формата `dd-mm-yyyy` в отчётах Яндекс Маркета и аутентификация `CELERY_BROKER_URL`; удалено переопределение `CELERY_BROKER_URL` из `docker-compose.llamacpp.yml`.
  - В `Settings` (`backend/app/core/config.py`) поддержано пустое значение переменной `REVIEW_AUTO_REPLY_ACTIONS_ENABLED`.
  - Добавлены контрактные интеграционные тесты `ArticleEconomicsService` и `DailyPnlService` для `wb`, `ozon` и `ym` (`tests/integration/test_sql_contracts.py`, `test_ym_finwhale_repro.py`).
- **Опциональные автоответы `llama.cpp` (миграция `0058_llama_cpp_review_auto_replies`):** код автоответов и отдельный флаг `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` с Compose-оверлеем `docker-compose.llamacpp.yml` попали в git в этом диапазоне (полное описание — в релизе `[1.5.0]`).

## [1.4.3] — 2026-12-09

**Выравнивание `DailyPnlService` («Дашборд / P&L») по всем трём маркетплейсам.**

### Исправлено

- **Единая нетто-база `buyer` и fallback ЯМ в `DailyPnlService`**:
  - Для Wildberries и Яндекс Маркета `buyer` теперь рассчитывается в нетто-выражении (за вычетом возвратов `is_return = 1`) напрямую из `stg_sales`, совпадая с `ArticleEconomicsService` и логикой Ozon.
  - Для дней Яндекс Маркета без загруженного финансового отчёта `united-netting` добавлен расчётный fallback из `stg_sales` (`revenue`, `net_accrued`) с сохранением статуса `finance_status = "missing"`.

## [1.4.2] — 2026-12-08

**Кросс-маркетплейсный паритет Wildberries, Ozon и Яндекс Маркета (миграция `0057`).**

### Добавлено и исправлено

- **Паритет выплат и сходимости витрин (миграция `0057_mrt_sales_daily_payout_flags`)**:
  - В `mrt_sales_daily` добавлен флаг `has_unconfirmed_payout`; агрегация `payout` в `mrt_sales_daily.sql`, `sales.sql` и `Sales.jsx` суммирует подтверждённые выплаты без обнуления всего дня из-за одной неподтверждённой строки.
  - В `ym_sales_to_stg.sql` добавлен тарифный fallback `mrt_price_current` (`has_tariff = 1`) с меткой `"payout_estimated":true` для заказов без `raw_ym_order_stats.fee`.
  - В `ArticleEconomicsService` и `DailyPnlService` исправлен запрос `raw_ozon_cis_buyouts` (`product_name`, `seller_price`) и предотвращено затирание `buyer` нулём из `raw_wb_sales_report`.
  - В `collectors/ozon/client.py` и `collectors/wb/parsers.py` вызовы `.strip()` / `.lower()` защищены от `None`.

## [1.4.1] — 2026-12-08

**Исправления после релиза Яндекс Маркета: разделение цен продавца и покупателя, многотоварные заказы, честный статус синхронизации и защита от `NoneType.lower` (миграция `0056`).**

### Добавлено и исправлено

- **Надёжность парсинга и статус синхронизации**:
  - Устранена ошибка `AttributeError: 'NoneType' object has no attribute 'lower'` в `collectors/ym/client.py` и `collectors/ym/parsers.py` при разборе CSV/JSON-отчётов (`shows-sales`, `united-netting`, `shows-boost`), добавлен типизированный `YmReportValidationError` и диагностика в `structlog` без утечки секретов.
  - В `SyncService` и `SyncPanel.jsx` общий статус синхронизации (`overall_status`) учитывает все наборы данных (включая `funnel`, `prices`, `stocks`) и помечает `finance` как `partial`, если отчёт вернул 0 строк при наличии заказов.
- **Цена продавца vs цена покупателя и многотоварные заказы (миграция `0056_buyer_price_and_payout_columns`)**:
  - Добавлены `stg_sales.buyer_price` и `mrt_sales_daily.buyer_revenue` (`0056`); устранена подмена `buyer_revenue = sales_rev` в `ArticleEconomicsService`, `DailyPnlService`, `funnel.py`, `wb_sales_to_stg.sql` и `ozon_sales_to_stg.sql` (с сохранением положительной цены за единицу для возвратов WB).
  - В `parse_order_statistics` и `ArticleEconomicsService` реализовано пропорциональное копеечно-точное распределение комиссий и расходов внутри МП (`allocate_amount`) для многотоварных заказов ЯМ; устранено размножение строк при `LEFT JOIN mrt_price_current`.
  - В `Economics.jsx` и XLSX-выгрузке добавлена построчная маркировка расчётных оценок (`≈ ` и столбец `«Статус данных»`) при неполном финансовом отчёте.

## [1.4.0] — 2026-12-08

**Онбординг владельца и управление подключениями маркетплейсов в UI** (для чистой установки больше
не нужно вручную прописывать токены в `.env`), **возобновляемый backfill при лимитах API и
настройки синхронизации по кабинетам** для Wildberries, Ozon и Яндекс Маркета, **многоэтапное
усиление безопасности, финансов и UI (фазы 0–4)**, а также полное **обновление цепочки поставок и
зависимостей** (Python, Frontend, Docker-образы и GitHub Actions — ноль открытых алертов Dependabot
и Code Scanning).

Обновление: сначала сделайте резервную копию ClickHouse (`make backup`), затем примените миграции
`0052`–`0055` (`make migrate`) и пересоберите стек (`make up`).

### Добавлено

- **Онбординг владельца, восстановление пароля и управление подключениями (миграции `0052`–`0053`)**:
  - Мастер первоначальной настройки владельца с использованием `ADMIN_API_KEY`, вход по паролю,
    восстановление пароля и мгновенный отзыв сессий при смене пароля (`0053_password_session_generation`).
  - **Настройки → Подключения маркетплейсов** (`0052_marketplace_connections`): добавление, ротация
    и отключение API-ключей Wildberries, Ozon и Яндекс Маркета с шифрованием в ClickHouse без
    перезапуска сервисов; в установщике поддержано независимое подключение опциональных ключей
    маркетплейсов.
- **Документация и порядок в репозитории:** наведена чистота в корне репозитория (организованы
  `docs/` и статьи), основным сделан русский `README.md`.
- **Надёжность сбора на масштабе, возобновление после лимитов и контроль синхронизации (миграции `0054`–`0055`)**:
  - Возобновляемая пагинация/backfill при получении лимитов `HTTP 429` на Wildberries и `HTTP 420`
    на Яндекс Маркете, поаккаунтные настройки синхронизации и сверка экономики между WB, Ozon и Я.Маркетом.
  - Исправлен порядок сортировки `raw_ozon_funnel_import` (`0054_funnel_import_order_by`), добавлены
    настройки синхронизации Я.Маркета и разделение рекламных бонусов (`0055_ym_sync_and_ads_bonuses`).

### Изменено и исправлено

- **Безопасность и инфраструктура**:
  - Усилены заголовки `CSP`, изолированы очереди Celery, добавлены TTL на блокировки Redis и
    защита kill-switch, синхронизирована межворкерная инвалидация кэша авторизации через Redis
    `auth_epoch`, добавлен динамический `Retry-After` для rate limiting чувствительных эндпоинтов,
    ограничен fallback `dim_product_cost` до `organization_id == 'default'`, а промпты отзывов для
    LLM изолированы тегами `<review>`.
- **Финансы, коллекторы и интерфейс**:
  - Исправлены расчёты юнит-экономики, налога 1%, запросы воронки продаж, привязка к дате по
    `Europe/Moscow` для `finance_balance` `as_of` и коллекторов WB, батчинг и блокировки Ozon,
    обработка 4xx в circuit breaker, а также ошибки в Pricing, `DataTable` и локализации (i18n).
- **Цепочка поставок и зависимости**:
  - Закрыты алерты Code Scanning и обновлены зависимости (`#89`–`#93`, `#96`–`#100`, `#101`, `#87`,
    `#113`), включая `@vitejs/plugin-react` и удаление устаревших переменных окружения в тестах.
  - Обновлены Python-пакеты (`httpx` 0.29.0, `pydantic` 2.14.4, `PyYAML` 6.0.4, `redis` 8.2.0,
    `uvicorn` 0.55.0, `ruff` 0.17.6, `filelock` 4.3.0), Frontend (`react-router-dom` 7.18.7,
    `recharts` 3.11.3, `postcss` 8.5.34, `vite` 8.4.1), базовые Docker-образы (`nginx:1.31.9-alpine`,
    `clickhouse/clickhouse-server:26.3.70.5`, `redis:8.12.0`) и GitHub Actions; добавлен
    ограниченный по времени waiver для Windows-уязвимости `CVE-2026-107784` в `.grype.yaml` и
    `security/vulnerability-waivers.yml`.

## [1.3.0] — 2026-11-04

Полная поддержка **Яндекс Маркета (`ym`)** с паритетом возможностей на уровне Wildberries и Ozon;
**Поартикульная юнит-экономика** (`/#/economics`) с таблицей в стиле Excel на 66 столбцов на базе
потокового движка $O(N + S)$; **Универсальная воронка, когорты и импорт из Excel** (`/#/funnel`)
для всех трёх площадок; **Дневной и месячный P&L** с датированными расходами, факторингом Ozon и
учётом налога по реализации (`/#/taxes`); **Историческая оценка остатков** (`as_of`); **Двухфазная
сверка действий на маркетплейсах** (`pending` → `applied`/`failed` → `confirmed`); умный **репрайсер
с учётом индекса цен и предельной цены Ozon**; и **полный аудит и усиление безопасности** бэкенда,
воркеров, запросов ClickHouse, выгрузок и UI.

Обновление: сначала сделайте резервную копию ClickHouse (`make backup`), затем примените миграции
`0035`–`0051` (`make migrate`) и пересоберите стек (`make up`). При подключении Яндекс Маркета
добавьте в `.env` переменные `YM_API_KEY`, `YM_BUSINESS_ID`, `YM_CAMPAIGN_ID` и `YM_ACCOUNT_ID` и
убедитесь, что `ym` включён в `WORKER_QUEUES`.

### Добавлено

- **Полная интеграция и паритет Яндекс Маркета (`ym`, миграции `0039`–`0043`, `0051`)**:
  - **Коллекторы и очередь Celery `ym`**: клиент Partner API (`collectors/ym/`) и задачи в
    выделенной очереди `ym` (`tasks.ym_collect.*`, `tasks.history.ym_catalog_snapshot`) для заказов,
    статистики заказов (`stats/orders`), взаимозачётов (`united-netting`), остатков (режим витрины
    `grouped` и складской режим `partner` с проверкой владения), воронки/показов, буста продаж
    (`shows-boost` с защитой от списаний на уровне бизнеса `YM_ALLOW_BUSINESS_WIDE_ADS`), тарифов,
    снимков каталога карточек и отзывов.
  - **Хранилище и финансовая семантика**: добавлены 11 таблиц `raw_ym_*` (`raw_ym_orders`,
    `raw_ym_order_stats`, `raw_ym_delivered_snapshots`, `raw_ym_stocks`, `raw_ym_prices`,
    `raw_ym_tariff_quotes`, `raw_ym_offer_mappings`, `raw_ym_funnel`, `raw_ym_ads`,
    `raw_ym_finance`, `raw_ym_campaigns`), staging-трансформации (`sync_dim_product_ym.sql`,
    `ym_*_to_stg.sql` с fallback `cityHash64(offerId)` для карточек без `marketSku`) и витрины
    (`mrt_finance_daily_ym.sql` с разделением `payouts` и `net_accrued`, а также
    `mrt_pnl_monthly.sql`, исключающая двойное списание Sales Boost между `united-netting` и
    `shows-boost`).
  - **Сверка исторических возвратов**: наблюдаемые доставки сохраняются в
    `raw_ym_delivered_snapshots`; исторические возвраты без предшествующего снимка доставки
    восстанавливают исходную продажу из `raw_ym_finance` (`recovered_from_finance`) или помечаются
    как `return_without_observed_delivery` без фабрикации продаж.
  - **Двухфазный реестр действий на маркетплейсах**: действия репрайсера и биддера на WB, Ozon и
    Яндекс Маркете фиксируются в статусе `pending` до вызова API площадки, переходят в
    `applied`/`failed` после ответа и достигают `confirmed` при read-after-write верификации
    (`reconcile_applied_actions`), предотвращая слепые дубли при сетевых таймаутах.
  - **Кроссплатформенный паритет**: разбор цены (подбор софинансированной скидки по `1-sale`),
    репрайсер, биддер (строковые SKU, валидация ставок `0.5–99.99%`), PIM, ИИ-генератор
    SEO-описаний, отзывы, выгрузка остатков (`POST /api/v1/integrations/stock/update`), хранилище
    истории и браузерное расширение теперь поддерживают `wb`, `ozon` и `ym`.
- **Мультимаркетплейс-экономика по артикулам (`/#/economics`, `GET /api/v1/economics`)**:
  - Реализован потоковый движок аналитики сложности $O(N + S)$ (`common/article_economics.py`) с
    составным ключом `(account_id, sku)` по Wildberries, Ozon, Яндекс Маркету и в своде «Все
    площадки».
  - **UI в стиле Excel (`Economics.jsx`)**: 66 столбцов, объединённых в сворачиваемые/раскрываемые
    группы (краткий вид на 16 столбцов и полный на 66, пользовательский выбор колонок в
    `localStorage`, фильтры под каждым столбцом, поиск, сортировка, закреплённые столбцы фото и
    артикула, а также экспорт текущего вида в `.xlsx` в один клик).
  - Показатели: выручка на единицу и итого (продажи РФ и выкупы ЕАЭС/СНГ), цена для покупателя,
    комиссии, себестоимость, расходы внутри маркетплейса (доставка, партнёры, продвижение, FBO,
    штрафы, компенсации, прочие начисления), маркетинг с привязкой к SKU и строка «Расходы без
    привязки» (`unallocated`), операционная прибыль, внешние расходы, налог по реализации, чистая
    прибыль, рентабельность, ROI и класс ABC.
- **Универсальная воронка, когортная экономика и импорт из Excel (`/#/funnel`, миграции `0050`–`0051`)**:
  - Страница воронки обновлена переключателем площадок (`Wildberries`, `Ozon`, `Яндекс Маркет`) и
    двумя режимами: **Воронка и когорты SKU (`OzonFunnel.jsx`)** и **Сводка по дням**.
  - Добавлен ручной импорт отчётов воронки из `.xlsx`/`.csv` (`POST /api/v1/funnel/ozon/import`),
    детерминированная пагинация и защищённые RBAC метрики когорт и прогноза юнит-экономики
    (`/funnel/ozon/related`, `/funnel/ozon/finance`) для WB, Ozon и Я.Маркета.
- **Расширенный P&L, налоги по реализации и аналитика Ozon (миграции `0044`–`0049`)**:
  - **Коллекторы и миграции**: добавлены `raw_ozon_realization_reports`, `raw_ozon_sku_ad_reports`,
    `sys_ozon_report_jobs`, `raw_ozon_cis_buyouts`, `raw_ozon_campaigns` и датированные
    дополнительные расходы (`0049_additional_expenses_dates`) с полными скриптами отката.
  - **Дневной и месячный P&L (`/pnl`, `/pnl/daily`)**: календарное распределение датированных
    (`expense_date`) и месячных (`month`) косвенных расходов, учёт факторинга Ozon и графики
    дневной прибыли на дашборде.
  - **Учёт налога по реализации и страница «Налоги» (`/#/taxes`, `common/pnl_tax.py`)**: расчёт
    налога по официальным отчётам реализации (`(реализовано − возвраты) × tax_rate_pct`) по WB,
    Ozon и Я.Маркету с автоматическим разделением `confirmed` (закрытые акты) и `estimated`
    (открытые периоды), а также калькулятор УСН 6% + 1% свыше 300 тыс. ₽.
  - **Продажи по месяцам (`/#/salesMonthly`)**: помесячная сводка продаж, выручки и возвратов с
    выгрузкой в Excel.
- **Историческая оценка остатков (`as_of`)**: добавлен параметр даты `as_of` в
  `GET /api/v1/stocks/current` и `GET /api/v1/finance/daily` со строгим маскированием закупочных
  цен (`cost_price_rub`, `stock_value_rub`) через `ManagerAuth` для ролей `viewer` и `analyst`.
- **Проверка документов WB (`GET /api/v1/pricing/wb-documents`)**: анализирует ежечасный снимок
  каталога WB и предупреждает на странице «Цены» о карточках без отметки «Документы,
  подтверждающие безопасность, не требуются».
- **Резервное поведение репрайсера без продаж (`no_discount_fallback`)**: правило «желаемой цены»
  (`buyer_price`) может работать, пока по карточке недостаточно продаж для замера скидки площадки:
  по медианной скидке кабинета (`account_median` на WB) или удерживая желаемую цену как цену
  продавца (`seller_price`) до первой продажи (`PUT /pricing/target/{mp}/{offer}`).

### Изменено

- **Репрайсер на Ozon — учёт индекса цен (`0038_ozon_price_index`)**: правило желаемой цены
  отслеживает индекс цен Ozon (`mrt_price_current.price_index_color`). При `КРАСНОМ` индексе цена
  снижается на один шаг `max_step_pct` за снимок каталога (не ниже желаемой); при `ЖЁЛТОМ` — не
  повышается. Отображается в `GET /pricing/breakdown` и в статусе правила на странице «Цены».
- **Репрайсер на Ozon — синхронизация предельной цены (`min_price`)**: удерживает минимальную цену
  участия в акциях (`min_price`) на уровне цены правила (и отправляет действие `price_limit`, если
  ниже только лимит), чтобы автоакции Ozon не продавали товар ниже заданной цены.
- **Репрайсер на Ozon — новые карточки и первая продажа (`0036`, `0037`)**: карточки Ozon без
  продаж удерживают желаемую цену как `seller_price` вместо `account_median` (который отклоняется
  Ozon с 422) или ожидания 3 продаж; начиная с первой же продажи правила Ozon используют
  собственную замеренную скидку карточки.
- **Шаблоны Excel для цен и себестоимости**: «Шаблон Excel» теперь содержит только два заголовка
  («Артикул продавца» и цена/себестоимость) в текстовом и денежном форматах и скачивается даже до
  загрузки каталога. Загруженные артикулы помечаются бейджем «загружено из файла» и фильтром
  «Показать только загруженные» (список `updated` в `POST /pricing/targets/import` и
  `POST /pricing/costs/import`).
- **UI «Цены» и ABC/XYZ**: выбор маркетплейса до открытия разбора цены (сохраняется вместе с
  выбранной строкой в URL), прямые ссылки на карточки покупателя WB/Ozon/Я.Маркета, столбец
  артикула маркетплейса, а также артикул поставщика, фото и фильтры по колонкам в таблицах ABC/XYZ
  и себестоимости.
- **Локальные шрифты**: `Manrope` и `IBM Plex Mono` раздаются локально без обращений к
  `fonts.googleapis.com`.

### Исправлено

- Цены: правило, ожидающее продаж для замера скидки, отображается как «не действует: ждёт продаж
  для замера скидки» вместо «держится на площадке», и панель площадки учитывает такие правила.
- Цены и репрайсер на Ozon: карточка Ozon без собственных продаж больше не получает медианную
  скидку кабинета.

### Безопасность

- **Защитные HTTP-заголовки и настраиваемый CORS**: добавлены `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`,
  `Permissions-Policy`, строгий `Content-Security-Policy` для ответов `/api/`, `HSTS` в строгих
  окружениях и настраиваемый `CORS_ORIGINS` с поддержкой заголовка `Authorization`.
- **Отзыв сессий и согласованность кэша авторизации**: смена пароля пользователем или сброс
  администратором немедленно отзывают активные сессии (`revoke_other_sessions`,
  `revoke_all_for_user`) и очищают in-memory кэш принципала; изменение/удаление участников
  организации также сбрасывает кэш авторизации.
- **Изоляция себестоимости и финансов по RBAC**: исключены утечки закупочных цен в CSV-выгрузках
  `/stocks/current` и в ключах кэша запросов Redis между ролями; включён `ManagerAuth` для
  `/funnel/ozon/finance` и `/economics`.
- **Изоляция арендаторов в ClickHouse и защита от path traversal в SQL-загрузчике**: добавлена
  явная фильтрация `marketplace = 'ozon'` / `marketplace = %(marketplace)s` в запросах воронки и
  каноническая проверка границ пути (`is_relative_to`) в `sql_loader.py`.
- **Защита от zip-бомб в XLSX и инъекции формул в CSV**: `common/xlsx.py` защищён от zip-бомб и
  переполнения XML-буфера; формульные триггеры (`=`, `+`, `-`, `@`, `\t`, `\r`) экранируются
  через `sanitize_csv_cell` при генерации CSV.
- **Валидация URL изображений на фронтенде**: добавлена проверка схемы `isSafeImageUrl` в
  `DataTable.jsx`, `Reviews.jsx`, `Pricing.jsx` и `Economics.jsx` для блокировки `javascript:` и
  небезопасных URI-схем.
- **Среда выполнения и цепочка поставок**: образы Python обновлены до `3.14.10`, ClickHouse до
  `26.3.62.3 LTS`, Redis до `8.10.2`, Nginx до `1.31.8-alpine`, а `clickhouse-connect` до `0.15.1`
  (PR `#70`, `#73`, `#74`, `#77`, `#78`, `#81`, `#82`). Обновлены `python-dateutil`,
  `clickhouse-cityhash`, `types-pyyaml`, `types-python-dateutil`, группы `python-minor`,
  `frontend-minor` и GitHub Actions; в `WORKER_QUEUES` шаблонов `.env` добавлена очередь `ym`;
  настроен `asyncio_default_fixture_loop_scope` и отфильтрованы предупреждения `pytest`/Cython;
  оформлены waiver'ы для `CVE-2025-15367` (3.14.x) и `CVE-2026-103995`; опубликован полный отчёт
  аудита безопасности.

### Миграции

- `0035_price_rule_fallback`: `dim_price_rule.no_discount_fallback`.
- `0036_ozon_no_account_median`: перевод правил Ozon с `account_median` на `seller_price`.
- `0037_ozon_rules_seller_price_until_sales`: перевод правил Ozon, ожидавших продаж, на `seller_price`.
- `0038_ozon_price_index`: `mrt_price_current.price_index_color`.
- `0039_yandex_market`: сырые таблицы Яндекс Маркета (`raw_ym_orders`, `raw_ym_stocks`,
  `raw_ym_prices`, `raw_ym_offer_mappings`, `raw_ym_funnel`, `raw_ym_ads`, `raw_ym_finance`,
  `raw_ym_campaigns`).
- `0040_ym_order_stats`: `raw_ym_order_stats`.
- `0041_ym_tariffs`: `raw_ym_tariff_quotes`.
- `0042_ym_pricing_quality`: колонки качества ценообразования Я.Маркета в `mrt_price_current`.
- `0043_ym_delivery_history`: `raw_ym_delivered_snapshots`.
- `0044_ozon_realization`: `raw_ozon_realization_reports`.
- `0045_ozon_sku_ad_reports`: `raw_ozon_sku_ad_reports`.
- `0046_ozon_report_jobs`: `sys_ozon_report_jobs`.
- `0047_ozon_cis_buyouts`: `raw_ozon_cis_buyouts`.
- `0048_ozon_campaigns`: `raw_ozon_campaigns`.
- `0049_additional_expenses_dates`: `dim_additional_expense.expense_date` и `description`.
- `0050_ozon_funnel_import`: `raw_ozon_funnel_import`.
- `0051_multi_marketplace_funnel`: `raw_ozon_funnel_import.marketplace` для импорта когортных
  воронок по нескольким площадкам.

## [1.2.0] — 2026-10-18

Коллекторы переведены на актуальные API маркетплейсов; ряд устаревших методов были отключены
площадками, а запуски логировались как `skipped` вместо ошибки. Новое: финансовый блок, вход по
сессиям, хранилище истории, страница «Цены» с репрайсером для удержания желаемой цены, страница
«Отзывы» с автоответами, экспорт и импорт Excel, а также исправления UI по результатам проверки
пользователями.

Обновление: сначала сделайте резервную копию ClickHouse. Образ сервера обновляется с 26.2 до
26.3 LTS, Redis — с 7.4 до 8.10. Затем примените миграции `0027`–`0034` (см. раздел «Миграции»;
`0029` является разрушающей) и пересоберите стек.

### Критические изменения

- **Реклама Ozon переведена на Performance API.** Переменная `OZON_PERF_API_KEY` удалена: создайте
  API-клиент в рекламном кабинете Ozon и задайте `OZON_PERF_CLIENT_ID` / `OZON_PERF_CLIENT_SECRET`.
  Прежний вызов `/v1/advertising/statistics` не существовал в Seller API.
- **Поле `ozon_product_id` на Ozon теперь хранит SKU** в отправлениях, остатках и финансах (в
  отправлениях и начислениях не передаётся `product_id`, поэтому ранее записывался `0`).
- Ответы Ozon HTTP 404/405 теперь завершают задачу ошибкой. Только 403 (отсутствие роли или
  подписки) логируется как capability skip, чтобы отключённый метод был виден в алертах.

### Добавлено

- **Страница «Отзывы»** («Работа с отзывами»). Отзывы WB и Ozon собираются каждые 15 минут
  (`tasks.reviews.sync_reviews`, очередь `marketplace_actions`). На отзывы с текстом можно ответить
  со страницы: черновиком от ИИ, случайным шаблоном по оценке или вручную. На отзывы без текста
  доступны автоответы: для каждой оценки 1–5 задаётся режим (выкл., случайный шаблон, ИИ-ответ) под
  общим рубильником (по умолчанию выключен); не более `REVIEW_AUTO_REPLIES_PER_RUN` за запуск,
  отзывы не старше 30 дней, один ответ на отзыв, повтор при ошибке через 6 ч. Шаблоны по оценкам
  (для отзывов с текстом и без) предзаполнены готовым списком и поддерживают `{имя}` и `{товар}`.
  Для WB нужен токен категории «Вопросы и отзывы» (`WB_TOKEN_FEEDBACKS`, иначе `WB_TOKEN_CONTENT`);
  для Review API Ozon требуется подписка Premium Plus (иначе страница сообщит о недоступности
  метода). Для ИИ-черновиков нужны `AI_API_URL` / `AI_API_KEY`.
- **Excel везде**: каждая аналитическая таблица (продажи, финансы по дням, остатки, остатки по
  складам, воронка, реклама, сравнение цен) получила фильтр под каждым столбцом (текст, `> 100`,
  `10-20`), сортировку по клику на заголовок и кнопку «Скачать в Excel» для отображаемых строк
  (`.xlsx` формируется в браузере с настоящими датами и числами, закреплённой шапкой и
  автофильтром). Разбор финансов также выгружается в Excel.
- **Цены**: желаемые цены по площадке и себестоимость загружаются из файла Excel/CSV из двух
  колонок (`POST /pricing/targets/import`, импорт себестоимости также принимает файлы); шаблон с
  текущими артикулами скачивается прямо со страницы. Кнопка «Держать цены на WB/Ozon» переводит
  все желаемые цены площадки в боевой режим или обратно в симуляцию (`POST /pricing/targets/keep`,
  требует `execute_marketplace`); страница предупреждает, если выключен `MARKETPLACE_ACTIONS_ENABLED`.
- Название магазина (организации) отображается в шапке; администратор меняет его в «Настройках»
  (`PUT /users/me/organization`); `/users/me` возвращает `organization_name`.

### Изменено

- Доработки веб-интерфейса по итогам повторного обхода:
  - Нажатие «Фильтры» приводило к пустому экрану (строка по умолчанию вызывалась как функция), и
    кнопка «Назад» не помогала. Фильтры заменены постоянной панелью периода в верхней части
    дашборда, продаж, финансов, воронки и рекламы (7/30/90 дней, полгода, год или произвольные
    даты); по умолчанию — последние 30 дней, на каждой карточке и таблице указаны даты.
  - Переключатель площадок: «Все площадки» / WB / Ozon.
  - Таблицы: «Дата» в формате `dd.mm.yyyy` в одну строку, русскоязычные заголовки везде, удалена
    колонка «Кабинет», добавлены артикул продавца и фото в продажах, остатках и воронке; убраны
    карточки «Записей».
  - Продажи: на графике выручки добавлены выплаты по дням.
  - Финансы: карточка баланса показывает время снятия снимка и, для Ozon, дату последней выплаты
    (`/finance/balance` возвращает `last_payout_day`).
  - Остатки: итоги в «шт», по маркетплейсам, таблица по складам с названиями (`/stocks/current`
    возвращает `warehouse_name`, `offer_id`, `image_url`); низкий остаток подсвечивается прямо в
    таблице вместо отдельной карточки; график топа подписан по артикулам.
  - Цены: убран селектор режима «Новые цены держат» — желаемая цена всегда означает цену для
    покупателя; заголовки по центру; фото и фильтры по колонкам в таблице сравнения.
  - Ошибки импорта цен и себестоимости переведены на русский; пустые строки шаблона пропускаются.
- **Репрайсер** удерживает желаемую цену: `buyer_price` (компенсирует скидку маркетплейса),
  `seller_price` или `margin`, не ниже точки безубыточности, не более `max_step_pct` за шаг, и ждёт
  следующего снимка каталога после боевого изменения. Ранее он читал пустую `mrt_breakeven_daily`,
  из-за чего правила не срабатывали. Правила теперь адресуют карточки по артикулу поставщика. См.
  `docs/marketplace_actions.md`.
- Ролевой доступ в UI: авторизованный пользователь на платформенной странице (водяные знаки,
  запуски задач) получал 401 и разлогинивался, а после входа снова попадал туда же и вылетал.
  `/api/v1/admin/*`, `/organizations`, `/costs` и `/ai` теперь возвращают 403 не-платформенному
  ключу/сессии (неизвестный ключ по-прежнему даёт 401), а меню скрывает эти разделы.
- Переключатель кабинетов фильтрует одновременно по площадке и аккаунту: оба сидированных аккаунта
  назывались `default`, из-за чего выбор одного показывал обе площадки. Миграция `0032`
  переименовывает «WB default» / «Ozon default» в «WB» / «Ozon» (названия редактируются через
  `PATCH /organizations/{org}/accounts/{marketplace}/{account}`).
- Дашборд: у каждого показателя подписан период (даты), у балансов — время снимка, оси графиков
  отформатированы в рублях с разделителями тысяч и датами `dd.mm.yyyy`; топ-10 пронумерован и
  показывает фото, название и артикул продавца. Заголовки таблиц переведены.
- `dim_product.image_url` (миграция `0032`) заполняется из каталога; CSP разрешает изображения с
  CDN WB и Ozon.
- Финансы Ozon: `/v3/finance/transaction/list` (отключён 2026-09-08) → `/v1/finance/accrual/by-day`
  с пагинацией `last_id` по московскому дню и справочником `/v1/finance/accrual/types`. Одна строка
  на `accrual_id` со знаковым `total_amount` и вложенной детализацией в payload. Каждый запуск
  перечитывает последние 3 дня; staging-трансформация отбрасывает устаревшие строки транзакций за
  эти дни, исключая двойной учёт.
- Отправления Ozon: `/v3/posting/fbs/list` и `/v2/posting/fbo/list` (отключены 2026-08-31) →
  `/v4/posting/fbs/list` и `/v3/posting/fbo/list` с курсорной пагинацией; цена берётся из
  денежного объекта, выплата из `financial_data`, склад из `delivery_method` / `analytics_data`.
- Остатки Ozon: `/v1/product/info/stocks` → `/v4/product/info/stocks` (FBS, rFBS, FBP) плюс
  `/v1/analytics/stocks` для остатков FBO по складам Ozon.
- Остатки WB: `/api/v1/supplier/stocks` (отключён 2026-06-23) →
  `/api/analytics/v1/stocks-report/wb-warehouses` с `WB_TOKEN_ANALYTICS`.
- Воронка WB: `/api/v2/nm-report/detail` → `/api/analytics/v3/sales-funnel/products` (по одному
  запросу на день).
- `make check-tokens` проверяет новые методы отправлений, финансов и Performance API Ozon.

### Добавлено (инфраструктура и ядро)

- **Страница «Цены»** («Цены»): зачёркнутая цена, скидка и цена продавца, скидка маркетплейса
  (СПП WB, софинансирование Ozon) по последним продажам, цена покупателя, удержания,
  себестоимость и маржа; сравнение WB / Ozon по артикулу поставщика; ввод себестоимости на месте
  или вставка из таблицы. API: `/api/v1/pricing/*`.
- **Кэш аналитических запросов.** Результаты `sales`, `stocks`, `funnel`, `ads` и `kpis` кэшируются
  в Redis по организации и параметрам на `QUERY_CACHE_TTL_SECONDS` (300 с; `0` отключает).
  Успешная пересборка витрин или изменение аккаунта магазина сбрасывают кэш. При недоступности
  Redis кэш деградирует безопасно (fail-open): запросы идут в ClickHouse с паузой кэша на 30 с.
  Метрика: `backend_query_cache_requests_total{query,result}`.
- **Кэширование статики UI.** Сборки с хешами в `/ui/assets/` отдаются с `Cache-Control: public,
  max-age=31536000, immutable`, `index.html` — с `no-cache` (ETag). Nginx кэширует хешированные
  бандлы и сжимает ответы UI через gzip; API-ответы не кэшируются и не сжимаются прокси.
- **Хранилище истории** ([docs/history.md](docs/history.md)): append-only архив в ClickHouse в духе
  Git (`hist_objects`, `hist_commits`, `hist_refs`, `hist_changes`).
  - Ежечасные снимки каждой карточки товара (WB Content + Prices API, Ozon product info, атрибуты
    и цены) фиксируют только изменения с диффами по полям (цена, характеристики, URL фото, …) и
    tombstone-коммитами при исчезновении товара.
  - Каждая строка, загруженная коллекторами, архивируется по версиям, сохраняя ревизии, которые
    `ReplacingMergeTree` схлопывает, и строки, удаляемые площадками позже.
  - `GET /api/v1/history/{repos,commits,commits/{id},snapshot,changes}` (`log` / `show` /
    `checkout` / `log -p`).
  - `prune_old_raw` не удаляет строки из raw-таблицы, пока они не импортированы задачей
    `tasks.history.backfill_raw_archive`.
  - Новые настройки: `WB_TOKEN_CONTENT`, `HISTORY_ENABLED`, `HISTORY_PRODUCT_IGNORE_PATHS`,
    `HISTORY_STAT_IGNORE_PATHS`.
- **Финансовый блок** ([docs/data_catalog.md](docs/data_catalog.md#finance)): баланс и сумма к
  выводу как в ЛК продавца, выплаты (Ozon) и каждое начисление по дням — комиссия, эквайринг,
  логистика, обратная логистика, хранение, приёмка, штрафы, прочее — вплоть до чистого
  начисления. Источники: Ozon `/v1/finance/balance` (ежедневно, backfill 730 дней), отчёты
  реализации WB (`/api/finance/v1/sales-reports/detailed`; v5 `reportDetailByPeriod` отключён) и
  виджет баланса WB. `GET /api/v1/finance/daily`, `GET /api/v1/finance/balance`, страница «Финансы»
  и карточки баланса на дашборде. Датасеты backfill: `ozon/balance` и `wb/finance`. Опциональный
  `WB_TOKEN_FINANCE` (по умолчанию токен статистики).
- **Срезы истории на любой момент времени:** таблицы финансов подключены к архиву,
  `GET /api/v1/history/state` возвращает состояние любого датасета на заданный момент времени, а
  страница «История» отображает его. История карточек WB использует `WB_TOKEN_CONTENT`; сущности с
  переназначенными ключами из `0029` помечаются причиной закрытия; перестановка элементов в
  списках с `id` больше не создаёт лишних коммитов.
- **P&L строится** из финансового блока: выручка, возвраты, комиссия, логистика, хранение, прочие
  начисления, начисление площадок, себестоимость, реклама Ozon и косвенные расходы.
- На странице продаж сумма после комиссии больше не называется «К выплате».
- **Несколько стеков на одном хосте.** Скрипты (`bootstrap`, `backup`, `restore_check`,
  `run_local`) и Makefile принимают `ENV_FILE`; контейнеры приложения читают `APP_ENV_FILE` (см.
  [docs/environments.md](docs/environments.md#running-an-environment-from-its-own-env-file)).
- Включена ротация логов контейнеров (`LOG_MAX_SIZE`, по умолчанию `20m`; `LOG_MAX_FILES`, по
  умолчанию `5`).
- `gen_tls_cert.sh` добавляет IP SAN, если `TLS_SERVER_NAME` является IPv4-адресом, чтобы UI
  открывался по адресу в локальной сети.
- Глубина backfill приведена к лимитам площадок: воронка WB 364 дня, отправления и финансы Ozon и
  витрины 730 дней (продажи/заказы WB — 90 дней, лимит Statistics API).

### Исправлено

- Изменение цен на Ozon отправляло `old_price: "0"` и сбрасывало зачёркнутую цену карточки;
  изменение цен на WB теперь передаёт скидку вместе с ценой.
- Временные метки `sys_task_runs` записывались как наивные `datetime`, которые ClickHouse читал в
  своём часовом поясе: на сервере вне UTC все запуски задач сдвигались на смещение сервера (2 ч в
  `Europe/Warsaw`), искажая окна свежести и качества данных.
- **Отсутствующие названия товаров.** Планирование прибыли и поставок брало названия из пустой
  `raw_competitor_products`, а `dim_product` не хранил названия WB (только карточки из продаж).
  Теперь справочник строится и по каталогу в хранилище истории (название, бренд, категория WB),
  витрины берут названия оттуда, а `/sales/daily` и `/stocks/current` возвращают `title`.
- Остатки FBO Ozon (`/v1/analytics/stocks`) отправляются с паузами между батчами SKU, а батч при
  429 повторяется после минутного окна.
- Отчёт качества данных падал при сериализации примеров типа `date`.
- **Утечка дескрипторов на бэкенде.** Каждое обновление операционных метрик открывало пул
  ClickHouse, который `close()` не освобождал (`clickhouse-connect` считал переданный пул общим),
  что за сутки приводило к `Too many open files`.
- **Контейнеры всегда читали `.env`**, игнорируя `--env-file`, из-за чего второй стек запускался с
  секретами первого.
- Отправления Ozon запрашиваются окнами по 364 дня (`/v4/posting/fbs/list` отклоняет ровно 365 с
  `PERIOD_IS_TOO_LONG`). Backfill воронки WB начинается за 364 дня.
- Capability skip записывает статус, метод, путь и тело ответа отклонённого запроса.
- **Показатели продаж** ([docs/data_catalog.md](docs/data_catalog.md#metrics)):
  - Выплата WB ранее бралась из `incomeID` (номера поставки; 2,3 млрд ₽ в месяц), а выручка — из
    `forPay`. Теперь выручка — `priceWithDisc`, выплата — `forPay`.
  - Возвраты WB (`saleID` `R…`) считались продажами и затирали исходную продажу в `raw_wb_sales`
    (одинаковые `srid`/`nm_id`/`chrt_id`); в ключ добавлен `sale_id`.
  - Продажи Ozon ранее включали все отправления (включая отменённые) по дате заказа без возвратов
    и с двойным учётом 1 206 старых строк с `product_id = 0`. Теперь они строятся из начислений
    реализации: дата продажи, возвраты, фактическая комиссия.
  - Возвраты сохранялись отрицательными (переполнение `UInt32` в `mrt_profit_daily`); выручка в
    прибыли игнорировала количество; маржа считалась относительно выплаты.
  - Сумма заказа WB ранее бралась из `totalPrice` (базовая цена до всех скидок).
- **Остатки и планирование поставок:** остатки Ozon не сохранялись (отрицательные ID складов FBO в
  колонке `UInt64`); остатки WB были по размерам, а продажи — по карточкам; «средние дневные
  продажи» считались как среднее на строку заказа; последний остаток брался по одному складу.
- **Дни считаются по Москве.** Времена WB (московское время без смещения) читались как UTC, а дни
  брались в часовом поясе сервера, из-за чего вечерние продажи переезжали на следующий день.
- **Чтение во время пересборки:** API суммировал витрины без `FINAL`, а `SET mutations_sync`
  терялся между HTTP-запросами, что могло удваивать итоги до слияния партов.
- ABC/XYZ не пересчитывался автоматически, API возвращал каждый дневной снимок, а XYZ пропускал
  дни без продаж; теперь используются недельные объёмы за 8 полных недель.
- UI суммировал только первую страницу и усреднял строковые коэффициенты (конверсия, ДРР, маржа);
  «топ товаров» был топом товаро-дней; период по умолчанию был 31 день в UTC.
- Проверки качества данных сравнивали время в разных зонах (ложные «будущие» продажи) и помечали
  воронки WB, где заказов больше, чем добавлений в корзину (для WB это норма — заказы в 1 клик).

### Безопасность

- Среда выполнения Python в образах бэкенда и воркера обновлена с 3.14.3 до 3.14.8: закрыты
  CVE-2025-12781, CVE-2025-15366, CVE-2026-2297 и ещё 11 high/critical уязвимостей CPython.
  CVE-2025-15367 (`poplib`, не используется) репортится во всех релизах CPython, включая 3.15.0;
  waiver действует до 2027-01-15.
- Обновлена сборочная зависимость фронтенда `source-map-js` (GHSA-68fv-2mgg-jv7q, high).
- `urllib3` обновлён с 2.7.0 до 2.8.0 (GHSA-8988-9cw3-xx77, GHSA-vxq7-64xx-v4gw high;
  GHSA-gh4c-6fx4-qh6g).
- В Code Scanning попадают только исправимые находки в образах; полный список остаётся в
  артефактах SBOM, а блокирующий гейт (high, fixable) не изменён.

### Зависимости

- Образы: ClickHouse 26.2 → **26.3.55.2 LTS**, Redis 7.4.7 → 8.10.2, nginx 1.27.5 → 1.31.0, сборка
  фронтенда на Node 26. Сборки ClickHouse старше 26.3 требуют AVX2 (x86-64-v3) и падают с «Illegal
  instruction» на старых CPU (продакшен работает на Intel i7-3770); Dependabot игнорирует
  ClickHouse ≥ 26.4.
- Python: `redis-py` 8.1, `pydantic` 2.14, `pydantic-settings` 2.16, `celery` 5.6.3, `uvicorn`
  0.54, `structlog` 26.1, `cryptography` 50.0.2, `prometheus-client` 0.26, `tzdata` 2026.5; dev:
  `mypy` 2.4, `ruff` 0.17, `pytest` 9.1, `pip-audit` 2.10.1. `httpx2` добавлен в dev-lock для
  `TestClient` из `starlette` 1.3.
- Frontend: `react` 19.3, `recharts` 3.10, `motion` 14, `vite` 8.3, Playwright 1.64.
- Пока не обновляются: FastAPI 0.143 (маршруты подключаемых роутеров ушли из `app.routes`, что
  ломало аудит-трейл и метрики `/api/v1`) и `clickhouse-connect` 1.x (закрытие клиента перестало
  освобождать собственный пул). Dependabot игнорирует оба пакета до адаптации.
- Dependabot группирует minor- и patch-обновления Python в один еженедельный PR.
- Smoke-тесты Playwright обновлены под экран входа, добавленный 2026-10-05.
- Исправлены воркеры биддера/инсайтов/репрайсера (приведены к живому API), 3 бага в SQL, развязка `mypy` и форматирование `ruff` (PR `#50`, `#59`, `#60`, `#64`).
- Документация: добавлены баннер поддержки и ссылка на страницу проекта на `педобраз.рф` (с раздельными RU/EN версиями), а также единый бейдж спонсорства.

### Миграции

- `0034_reviews`: `fct_review`, `sys_review_reply`, `dim_review_settings`,
  `dim_review_template`, `sys_review_sync`. Отзывы появляются после первого запуска синхронизации.
- `0033_pricing`: `dim_offer_cost` (себестоимость по артикулу поставщика в организации),
  `v_offer_cost`, `mrt_price_current`, а также `mode` / `target_price` / `max_step_pct` в
  `dim_price_rule`.
- `0032_product_image_account_titles`: `dim_product.image_url`; переименование сидированных
  названий аккаунтов.
- `0031_login`: `dim_user_credential` (хеши паролей) и `sys_user_session` (сессии входа наряду с
  API-ключами).
- `0030_finance`: `raw_ozon_finance_balance`, `raw_wb_sales_report`, `raw_marketplace_balance`,
  `mrt_finance_daily`; в `mrt_pnl_monthly` добавлены `storage_rub`, `other_costs_rub`,
  `net_accrued_rub`, `cogs_rub`.
- `0029_sales_math_fixes` (разрушающая: пересобирает `raw_wb_sales` с `sale_id`, пересоздаёт
  `raw_ozon_stocks` и таблицы `stg_sales`/`stg_orders`/`stg_stocks`/`mrt_stock_daily`, удаляет
  дубли позиций отправлений Ozon). После применения выполните backfill трансформаций и витрин на
  730 дней и продаж WB на 90 дней; предварительно сделайте бэкап.
- `0028_history`: четыре таблицы `hist_*` (откат удаляет их; предварительно сделайте бэкап).
- `0027_ozon_finance_accruals`: `raw_ozon_finance_ops.source` (`transaction_list_v3` для старых
  строк, `accrual_by_day` для новых).

## [1.1.0] — 2026-09-29

Устранение замечаний аудита от сентября 2026 года ([docs/AUDIT_REPORT.md](docs/AUDIT_REPORT.md));
подробности по каждому пункту — в [docs/audit_remediation.md](docs/audit_remediation.md).

### Критические изменения

- **Каждый эндпоинт `/api/v1/*` требует `X-API-Key`.** Ранее чтение аналитики было анонимным;
  `PUBLIC_READ_API=true` возвращает прежнее поведение только для локальной разработки (отклоняется в
  `stage`/`prod`).
- **Пользовательские API-ключи хешируются.** Существующие plaintext-ключи продолжают работать
  (миграция `0021` конвертирует их в `scrypt` при первом использовании), но ключи больше не
  возвращаются через `GET /users`; новый ключ показывается один раз при создании/ротации. Новый
  формат: `bsk_<id>_<secret>`.
- **Арендатор определяется по ключу.** Поле `organization_id` в телах запросов (пользователи,
  расходы) игнорируется/удалено; платформенный ключ выбирает организацию через `X-Organization-Id`.
- Пользователь без записи о членстве в организации теперь получает 403 (ранее считался `viewer`).
- Секреты вебхуков генерируются сервером, шифруются при хранении и возвращаются один раз; миграция
  `0024` очищает прежние открытые секреты — перевыпустите подписки.
- Правила биддера и репрайсера по умолчанию работают в режиме **dry-run**; боевые изменения
  требуют `execute:marketplace` и `MARKETPLACE_ACTIONS_ENABLED=true`.
- Compose требует `REDIS_PASSWORD` и `BOOTSTRAP_CH_ADMIN_PASSWORD`; Redis использует ACL-пользователя
  (`REDIS_USERNAME`, по умолчанию `bormostats`).
- `apply_migrations.py --rollback` заменён на `apply_migrations.py rollback --target V`.
- Выгрузка остатков WB переведена на Marketplace API и `WB_TOKEN_MARKETPLACE`; `sku` должен быть
  числовым ID размера (`chrtId`).

### Добавлено

- **Продуктовые модули и мульти-тенант архитектура (волна фич до аудита, миграции `0012`–`0020`):**
  - **Мульти-тенант и RBAC (`0012_multi_tenant`):** организации, магазинные аккаунты, участники организаций, зависимость пользовательской аутентификации, ролевой доступ и выпадающий список переключения кабинетов в React UI.
  - **Биддер (`0013_bidder`):** система управления ставками рекламных кампаний.
  - **Репрайсер (`0014_repricer`):** динамическое ценообразование с анализом точки безубыточности.
  - **P&L (`0015_pnl`):** отчётность о прибылях и убытках.
  - **ABC/XYZ-анализ (`0016_abc_xyz`):** ассортиментный анализ по выручке и стабильности спроса.
  - **Браузерное расширение (`0017_extension`):** отслеживание позиций в выдаче (SERP) и цен конкурентов.
  - **Инсайты и задачи (Phase 5, `0018_actionable_tasks`):** движок инсайтов, API, виджет в UI и дайджест в Telegram.
  - **PIM-модуль (Phase 6.1, `0019_pim`):** бренды, категории и обогащение карточек товаров.
  - **Вебхуки и выгрузка остатков (Phase 6.2, `0020_webhooks`):** подписки на вебхуки и интеграция обновления остатков.
  - **Документация и отчёт аудита:** обновлены двуязычные `README` (разделы Phase 5–6 и CRUD-эндпоинты), исправлены импорты конфигурации в `pim.py`/`integrations.py`, добавлен отчёт аудита от сентября 2026 года (`docs/AUDIT_REPORT.md`).
- **Устранение замечаний аудита (миграции `0021`–`0026`):**
  - `AuthContext` с явной матрицей ролей и прав; `/users/me`; срок действия, отзыв и массовый отзыв
  ключей по организации; allowlist сетей для админки; аудит-лог всех мутирующих запросов.
- Движок доставки вебхуков: подписи HMAC-SHA256 с timestamp, ключ идемпотентности, ретраи с
  backoff, dead letters, защита от SSRF с закреплением IP, тестовая доставка и ротация секрета.
- Реальные клиенты маркетплейсов для ставок/цен/остатков WB и цен/остатков Ozon с dry-run,
  идемпотентностью, бюджетом на запуск, kill-switch и аудит-логом `sys_marketplace_actions`.
- Инсайты: триггеры по организациям, ключи дедупликации, полные UUID, события `insight.created`.
- Асинхронный экспорт CSV (`/api/v1/exports`), эндпоинт свежести данных и баннер в UI.
- `/health/live`, `/health/ready` (кэшируется), `/health/dependencies`; защищённый `/metrics`
  (bearer-токен, фоновое обновление); авторизованный `/api/v1/openapi.json`.
- Корреляция запросов (`X-Request-ID`) по цепочке прокси → API → Celery; метрики HTTP и ClickHouse.
- Метрики качества данных (свежесть, число строк, доля NULL, дрейф схемы) и новые алерты
  (устаревшие витрины, дрейф схемы, штормы ретраев, всплески 429/5xx, dead letters вебхуков,
  ошибки действий).
- Раннер миграций: блокировка, журнал, контрольные суммы, постусловия, манифест,
  `status`/`verify`/`rollback`.
- `make init ENV=…`, `make backup`, `make restore-check`, `make lock`, `make check-frontend`.
- Загрузка секретов через `*_FILE` (секреты Docker/Kubernetes).
- Тесты: матрица авторизации по всем маршрутам, изоляция арендаторов на реальном ClickHouse,
  SQL-контракты для правил/триггеров/экспортов, worker-suite, Playwright E2E smoke, тесты
  браузерного расширения.

### Исправлено

- `str.format` поверх SQL с параметрами ClickHouse ронял синхронизацию кампаний биддера,
  обновления задач инсайтов и все записи организаций/участников/аккаунтов.
- Воркеры Celery слушали только очередь `etl`: задачи WB/Ozon/конкурентов/автоматизации не
  запускались.
- Задачи биддера/репрайсера/инсайтов не импортировались и не регистрировались.
- Enum-роли, возвращаемые ClickHouse по имени, ломали авторизацию пользователей.
- Триггер оборачиваемости и правило `turnover_alert` обращались к несуществующей колонке;
  `now() - 14` вычитало секунды вместо дней.
- Наивные UTC-даты сдвигались на часовой пояс процесса при биндинге в ClickHouse.
- `make up` передавал неверный путь `.env`; редирект HTTP→HTTPS использовал порт контейнера; прокси
  кэшировал старый IP бэкенда после его рестарта.
- Метрика готовности ClickHouse всегда равнялась 0 (не хватало права на `system.disks`).
- Обновления остатков WB отправлялись в read-only Statistics API; upsert себестоимости падал; поиск
  товаров PIM ссылался на неизвестный алиас.
- Фронтенд: ключ в настройках игнорировался до перезагрузки; ползунки ставок слали запрос на
  каждый пиксель; `make frontend` удалял директорию вне репозитория.
- Браузерное расширение: DOM-инъекция собранных данных, API-ключ в синхронизируемом хранилище,
  прямые вызовы API из content-скрипта, отклонение payload цен конкурентов со стороны API.
- Rate limiter возвращал 500 вместо 429 и делил один бакет между всеми клиентами.

### Безопасность

- Закрыты npm-уязвимости (`react-router` 7.18.4, `postcss` 8.5.28, `nanoid` 3.3.19).
- Python-зависимости разделены на `requirements.in` + lock-файл с хешами `requirements.txt`.
- CI: actions закреплены по commit SHA, блокирующий гейт `pip-audit`/Grype с ограниченными по
  времени waiver, загрузка SARIF, хранение SBOM, `npm audit`.

### Миграции

`0012_multi_tenant`, `0013_bidder`, `0014_repricer`, `0015_pnl`, `0016_abc_xyz`,
`0017_extension`, `0018_actionable_tasks`, `0019_pim`, `0020_webhooks`, `0021_api_key_hashing`,
`0022_marketplace_actions`, `0023_insights_dedupe`, `0024_webhook_delivery`, `0025_audit_actor`,
`0026_export_jobs` (все со скриптами отката).

## [1.0.0] — 2026-06-25

Первый публичный релиз самодостаточной системы аналитики маркетплейсов **BormoStats** (Wildberries и Ozon): бэкенд FastAPI, хранилище ClickHouse с раннером миграций, Celery-воркеры и планировщик Beat, современный React SPA, Chrome-расширение, автоматизация с Telegram, наблюдаемость Prometheus/Grafana, Metabase-дашборды и полное усиление безопасности/продакшена по итогам аудита (`P0`–`P2`).

### Добавлено

- **Базовая платформа и инфраструктура (Tasks 1–12):**
  - Монорепозиторий с OSS-стеком (`backend/`, `workers/`, `collectors/`, `warehouse/`, `common/`, `automation/`, `dashboards/`, `frontend/`, `infra/`).
  - Схема ClickHouse и раннер миграций (`0001`–`0011`), утилиты прогрессии watermark и Redis-блокировок.
  - FastAPI-сервис метрик и админ-эндпоинтов, Celery Beat расписания и маршрутизация очередей, Docker Compose стек с healthcheck'ами и изоляцией портов/имён, шаблон `.env.example`.
  - Автоматизация: YAML-правила с отправкой алертов в Telegram, наблюдаемость (Prometheus/Grafana метрики бэкенда и воркеров), пакет SQL-запросов и 6 базовых дашбордов Metabase.
  - Деплой и скрипты: многоэтапная Docker-сборка, совместимость с ClickHouse 26.x и Python 3.14, systemd-юниты, скрипты установки/запуска и bootstrap/smoke-проверок.
- **Коллекторы Wildberries и Ozon:**
  - WB: ежедневный бэкфилл заказов и продаж (`orders`/`sales`), воронка (`funnel`), проверка TTL токенов и валидация авторизации.
  - Ozon: пагинация отправлений (`postings`), приём финансов и staging-пайплайн, деградация необязательных методов (capability degradation).
  - Общий HTTP-клиент с ретраями, обработкой `HTTP 429` и circuit breaker; детерминированные повторные прогоны трансформаций и витрин, синхронизация `dim_product`.
- **Аналитические и продуктовые модули:**
  - Внешняя аналитика конкурентов (сборщик карточек WB и публичный API Ozon).
  - Поиск ниш (витрина аналитики категорий), SEO-инструменты (отслеживание поисковой выдачи по ключевым словам).
  - Юнит-экономика (учёт себестоимости и витрина прибыли), планирование поставок (прогноз остатков до обнуления и калькулятор дозаказа).
  - Аналитика рекламы/биддера, браузерное расширение Chrome с оверлеем карточки товара.
  - ИИ-функции (генерация описаний и черновиков ответов на отзывы) и командная работа (мультипользовательский доступ с ролевыми API-ключами).
- **Веб-интерфейс и локализация:**
  - React SPA в светлой теме MD3 с сеткой bento, HashRouter и синхронной загрузкой настроек (`loadSettings()`).
  - Полная двуязычная локализация (русский / английский) с переключателем языка, README на русском и английском со скриншотами всех 10 страниц.
- **Укрепление готовности к продакшену (аудит `P0`–`P2`):**
  - **P0 (критичное):** удаление небезопасных дефолтов и строгая валидация старта (`P0-01`), ограничение админ-контура (`P0-02`), хранение админ-ключа только в памяти (`P0-03`), исправление ретраев/circuit breaker (`P0-04`) и парсинга `canceled_at` Ozon (`P0-05`), сериализация пересборок (`P0-06`), возобновляемые Redis-блокировки (`P0-07`), зелёный CI и smoke миграций (`P0-08`–`P0-09`), фиксация версий зависимостей и образов (`P0-10`).
  - **P1 (эксплуатация):** метрики воркера/Beat и алерты (`P1-01`–`P1-02`), ограничение роста метаданных Celery в Redis (`P1-03`), усиление Docker-рантайма (`P1-04`), расширение интеграционных/E2E-тестов (`P1-05`), плановые проверки качества данных (`P1-06`), контракты и безопасность запросов API (`P1-07`), санитизация ошибок (`P1-08`), кэш SQL-шаблонов (`P1-09`), эксплуатационные runbook'и (`P1-10`).
  - **P2 (устойчивость и процессы):** reverse proxy и сегментация сети (`P2-01`), разделение окружений (`P2-02`), бэкапы и проверка восстановления (`P2-03`), supply-chain проверки безопасности (`P2-04`), smoke производительности и лимиты конкурентности (`P2-05`), формализация управления релизами (`P2-06`), ротация кредов и least privilege (`P2-07`), дисциплина миграций (`P2-08`).
- **CI, безопасность и зависимости:**
  - Пайплайн GitHub Actions (линт, тесты, сборка, миграции, переход с Black на `ruff format`), временный waiver в Grype для Python 3.14.x, удаление загрузки Grype SARIF в CodeQL.
  - Обновления зависимостей: `starlette` `1.3.1`, `httpx2` (совместимость `TestClient`), `packaging` `26.2`, `pygments` `2.20.0`, `ruff` `0.15.19`, `urllib3` `2.7.0`, `prometheus-client` `0.25.0`, `idna` `3.15`, `pydantic-settings` `2.14.2`, `pytest` `9.0.3`, `black` `26.3.1`, `actions/checkout` `7`.

### Миграции

- `0001_init`, `0002_stg`, `0003_marts`, `0004_finance`, `0005_audit`, `0006_fix_order_by`,
  `0007_competitor_tracking`, `0008_unit_economics`, `0009_supply_planning`, `0010_ad_performance`,
  `0011_collaboration`.
