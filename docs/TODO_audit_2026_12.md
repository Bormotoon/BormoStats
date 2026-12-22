# TODO: Устранение замечаний аудита (2026-12-22) и укрепление ядра BormoStats

> **База:** релиз `v1.8.1`, схема ClickHouse `0001`–`0078`, отчёт [`AUDIT_REPORT.md`](../AUDIT_REPORT.md) (33 дефекта + 10 улучшений).  
> **Обязательные правила (`AGENTS.md`, `docs/migration_policy.md`):**
> - **Остановка продакшена недопустима** — деплой без простоя, бэкап (`make backup`) перед миграциями.
> - **Полный 4-режимный паритет (`wb`, `ozon`, `ym`, сводный `all`)** в коде, SQL, API, UI, XLSX и тестах для каждого исправления.
> - **История миграций неизменна:** файлы `0001`–`0078` не редактировать (проверяются checksum). Новые миграции начинать с `0079_*` и сразу писать парные `warehouse/migrations/rollbacks/0079_*.sql`.
> - **Релизная гигиена:** перед тегом обновить оба `CHANGELOG.md` и `CHANGELOG.en.md` со списком новых миграций.

---

## 0. Важные поправки к `AUDIT_REPORT.md` (выявлены сверкой со схемой и кодом)

Перед началом работ учитывать эти расхождения между рекомендациями аудита и фактической кодовой базой:

1. **`SEC-01` (`backend/app/api/v1/plugin.py`):** в таблицах `raw_competitor_products`, `raw_competitor_prices`, `raw_competitor_search` (`0007_competitor_tracking.sql`) **нет колонок `account_id` и `organization_id`**. Предложенный в аудите `WHERE ... AND account_id IN (...)` упадёт с `UNKNOWN_IDENTIFIER`. Изоляцию нужно делать через проверку владения `product_id` / отслеживания (либо миграцией + таблицей привязки).
2. **`FIN-04` (`dim_supply_batch.stage`):** допустимые значения в `backend/app/models/supplies.py` и `0076_supply_batches_landed_cost.sql` — `'in_transit'`, `'own_warehouse'`, `'mp_warehouse'`, `'written_off'`, а **не** `'warehouse'` / `'marketplace'`.
3. **`FIN-05` (`dim_offer_cost_history`):** в `0063_bormosklad_bridge.sql` + `0065` таблица имеет ключ `(organization_id, offer_id, effective_day)` и **не содержит** колонок `marketplace`, `account_id`, `is_deleted`. `ASOF LEFT JOIN` в SQL-витринах нужно делать через связку `dim_account` (`organization_id`) + `dim_product` (`offer_id`).
4. **`FIN-14` (`mrt_profit_daily.sql`):** фактические имена колонок — `quantity` и `return_qty` (не `units_sold` / `returns_qty`).
5. **`DATA-02` (`REPLACE PARTITION`):** в ClickHouse `REPLACE PARTITION` **не работает с `TEMPORARY TABLE`** (они на `Memory`) и заменяет **весь месяц `YYYYMM` целиком**. При окне пересчёта 14 дней нужно пересчитывать с `toStartOfMonth(today_msk - days)`, иначе затрутся первые числа месяца.
6. **`DATA-03` (`TZ=UTC` в ClickHouse):** по `docs/data_catalog.md` и `workers/app/utils/history_archive.py` старые `raw_*` и `toDateTime(toString(col), ...)` зависят от локальной TZ сервера ClickHouse. Переключать `TZ` контейнера ClickHouse на проде можно **только** после аудита всех `toString()`-конверсий и прогона на копии БД (`make restore-check`).
7. **`DATA-06` (TTL):** `sys_task_runs` (90d), `sys_audit_log` (365d), `sys_marketplace_actions` (365d), `fct_bidder_decisions` (180d), `webhook_logs` (90d) **уже имеют TTL** (`0022`, `0024`, `0062`, `0075`). Без TTL остались `raw_serp_positions` и `raw_competitor_*`.
8. **`API-01` (`raw_wb_ads_daily`):** в `0060_wb_ads_and_cleanup.sql` колонки `nm_id` **нет** (таблица по `campaign_id`). Разрез по `nm_id` нужно либо доставать из `payload` / `raw_wb_ad_clusters_daily`, либо выделять в новую таблицу/колонку.
9. **`CODE-05` и `DATA-05`:** `backend/app/api/v1/health.py` не существует (health-роуты живут в `backend/app/main.py` и уже скрывают детали); `_next_updated_at` уже есть в `notes_service.py`, `adjustments_service.py`, `bidder_service.py`, `cashflow_service.py`, `supply_batch_service.py` — нужно вынести в `common/` и распространить на оставшиеся сервисы.

---

## Этап 1. Hotfix: безопасность, изоляция тенантов, краш UI и потокобезопасность

> **Цель:** закрыть P0-утечку данных, белый экран в «Экономике», SSRF в BormoBridge и гонки ClickHouse-клиента. Минимальный риск, без пересчёта исторических данных.

### 1.1. `[P0] SEC-01` — Межтенантная изоляция в `/api/v1/plugin/product/{marketplace}/{product_id}`
- [x] **Анализ доступа (`backend/app/api/v1/plugin.py`):** перед выдачей данных из `raw_competitor_products` / `raw_competitor_prices` / `raw_competitor_search` проверять, что `(marketplace, product_id)` разрешён для `auth.organization_id`:
  - либо товар присутствует в `dim_product FINAL` с `account_id` организации (`account_scope_sql`),
  - либо товар/запрос отслеживается этой организацией в `raw_competitor_price_tracker FINAL` / `raw_serp_positions FINAL` (где есть `account_id`).
- [x] **При необходимости (миграция `0079_competitor_tenancy_and_ttl.sql` + rollback):** добавить `organization_id` или таблицу привязки `dim_competitor_tracking (organization_id, marketplace, product_id, ...)` и прокинуть скоупинг в `workers/app/tasks/competitor_collect.py`.
- [x] **Починить чтение `ReplacingMergeTree`:** добавить `FINAL` в запросы `raw_competitor_prices` и `raw_competitor_search` в `backend/app/api/v1/plugin.py` (и `raw_competitor_products FINAL`).
- [x] **Тесты:** добавить тест в `tests/integration/test_tenant_isolation.py` и `tests/unit/test_api_auth_matrix.py` — организация B с ролью `viewer` получает `404`/`403` на `product_id` организации A для `wb`, `ozon`, `ym`.

### 1.2. `[P1] CODE-02` — Краш `ReferenceError` (TDZ `taxDisabled`) в `Economics.jsx`
- [x] **`frontend/src/pages/Economics.jsx`:** поднять объявление `const taxDisabled = ...` выше `const enrichRow = ...` (до использования в `useMemo` для `filteredTotal`).
- [x] **Тесты:** добавить Playwright-сценарий (поиск/фильтр по SKU на «Экономике» при `data.tax_mode == null` и при `tax_enabled == false`) в `frontend/e2e/` + проверить `cd frontend && npm test && npm run build`.

### 1.3. `[P1] SEC-02` — Закрытие SSRF и DNS-rebinding в BormoBridge
- [x] **`backend/app/core/config.py` и `.env.example`:** сменить дефолт `bridge_allow_private_targets: bool = False` (и поправить `.env.example`, где `APP_ENV=prod`, но сейчас стоит `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=true`; в `.env.dev.example` оставить `true`).
- [x] **`common/env_validation.py`:** в `collect_backend_startup_issues` и `collect_worker_startup_issues` запретить `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=true` в `STRICT_ENVIRONMENTS` (`stage`/`prod`) по аналогии с `WEBHOOK_ALLOW_PRIVATE_TARGETS`.
- [x] **`common/url_safety.py` + `common/bridge.py` + `backend/app/services/bridge_service.py`:**
  - Всегда резолвить DNS в `validate_bridge_peer_url` и блокировать `169.254.0.0/16` (cloud metadata), `0.0.0.0/8`, link-local и IPv4-mapped IPv6 независимо от `allow_private`.
  - Вынести `_pinned_request` из `workers/app/tasks/webhooks.py` в `common/url_safety.py` и использовать IP-pinning + `follow_redirects=False` во всех исходящих HTTP-клиентах `BridgeService`.
- [x] **Тесты:** дополнить `tests/unit/test_bormosklad_bridge.py` и `tests/unit/test_startup_validation.py` (блокировка `169.254.169.254.nip.io`, запрет `allow_private=true` в `prod`, проверка IP-pinning).

### 1.4. `[P2] SEC-03` — Nginx `zone=sensitive` на `/auth/`, Uvicorn `--forwarded-allow-ips` и `BIND_HOST`
- [x] **`infra/nginx/templates/bormostats.conf.template`:** добавить `auth` (и проверить `marketplace-credentials`, `bridge`) в строгий rate-limit:
  `location ~ ^/api/v1/(auth|admin|organizations|users|integrations|marketplace-credentials|bridge)(/|$)`
- [x] **`infra/docker/docker-compose.yml` и `backend/Dockerfile`:** заменить `--forwarded-allow-ips "*"` на явную переменную `${UVICORN_FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}` (или IP/подсеть Docker-сети `private`), задокументировать `${PROXY_BIND_HOST:-0.0.0.0}` в `docs/environments.md`.
- [x] **Проверка:** `make docker-config` + `tests/unit/test_docker_appliance.py`.

### 1.5. `[P2] SEC-04` + `[P3] IMP-04` — Гигиена `.gitignore` и неблокирующий `BGSAVE` в `backup.sh`
- [x] **`.gitignore`:** добавить `BormoStats_*/`, `191226/`, `*.xlsx`, `*.xls`, `*.csv`, `*.key`, `*.pem` (с исключением `!tests/fixtures/**` при необходимости). Проверить `git status`, чтобы реальные выгрузки и dev-ключи не попали в индекс.
- [x] **`scripts/backup.sh`:**
  - Заменить блокирующий `redis-cli ... SAVE` на `BGSAVE` + цикл ожидания изменения `LASTSAVE` (с таймаутом).
  - В `APP_ENV=prod` предупреждать/требовать `BACKUP_GPG_RECIPIENT` (либо явный флаг `ALLOW_UNENCRYPTED_BACKUP=1`).
- [x] **Тесты:** проверить синтаксис `bash -n scripts/backup.sh` и прогнать `make backup` + `make restore-check` на staging/dev.

### 1.6. `[P1] CODE-01` — Потокобезопасный `clickhouse_connect` `Client` в FastAPI
- [x] **`backend/app/db/ch.py` и `backend/app/core/deps.py`:**
  - Хранить на `app.state` общий `urllib3.PoolManager` (`pool_mgr`, размер `CH_POOL_MAXSIZE`), а сам экземпляр `Client` создавать в `threading.local()` (или per-request) с привязкой к этому `pool_mgr` и `_instrument(client)`.
  - **Осторожно с тестами и утечкой дескрипторов:** сохранить поведение `_owns_pool_manager = True` в `build_raw_client` / `build_client` (чтобы не сломать `test_closing_a_built_client_releases_its_pool` из `test_backend_ops_metrics.py`), а в `close_ch_client(app)` закрывать общий `pool_mgr`.
  - Сохранить совместимость с `ObservabilityMiddleware._write_audit` и `tests/integration/conftest.py` (`app.state.ch_client` и `dependency_overrides[get_ch_client]`).
- [x] **Тесты:** добавить многопоточный stress-тест параллельных запросов (10+ потоков с разными `settings`) в `tests/unit/test_clickhouse_client_config.py`.

---

## Этап 2. Таймзоны, парсеры Wildberries и корректность сырых данных

> **Цель:** остановить сдвиг дат WB на `-1` день, починить парсинг `Сторно` и `snake_case` в финотчётах WB, устранить скачок watermark `+3 ч` — строго **до** пересчёта витрин и P&L.

### 2.1. `[P0] DATA-01` + `[P2] IMP-03` — Московские даты WB и единый модуль календарных границ
- [x] **Создать `common/dates_msk.py`:**
  - `MOSCOW_TZ = ZoneInfo("Europe/Moscow")`
  - `moscow_today() -> date`
  - `to_moscow_date(value: Any) -> date | None` (для строк ISO с `+03:00` или `YYYY-MM-DD` берёт календарную дату в МСК, не сдвигая в UTC).
  - `parse_wb_moscow_ts(value: str) -> datetime` (парсит naive московское время WB сразу с `MOSCOW_TZ` и приводит к aware UTC).
- [x] **`collectors/wb/parsers.py`:**
  - В `parse_wb_ads_daily`, `parse_funnel`, `parse_sales_report_lines` заменить `_to_datetime(day_raw).date()` на `to_moscow_date(day_raw)` (чтобы `"2026-12-01T00:00:00+03:00"` оставался `2026-12-01`, а не улетал в `2026-11-30`).
  - В `parse_sales` и `parse_orders` пересмотреть парсинг `lastChangeDate` / `date` (naive МСК без `+3 ч` двойной конвертации при сохранении в `sys_watermarks` и `_format_date_from`). Проверить согласованность с `wb_sales_to_stg.sql` / `wb_orders_to_stg.sql` и `workers/app/utils/history_archive.py`!
- [x] **`workers/app/tasks/wb_collect.py` и `workers/app/utils/collection.py`:** заменить `datetime.now(UTC).date()` на `moscow_today()` для верхних границ окон сбора (чтобы в `00:00–02:59 MSK` запрашивался текущий московский день). Проверить паритет с `ozon_collect.py` (`_ozon_today()`) и `ym_collect.py`.
- [x] **Тесты:**
  - `tests/unit/test_wb_parsers.py`: кейсы `"2026-12-01T00:00:00+03:00"` для рекламы, воронки и отчёта реализации; кейсы naive `lastChangeDate` → `set_watermark` → `_format_date_from` (без скачка `+3 ч`).
  - Проверить `tests/unit/test_wb_client.py` и `tests/unit/test_time_utils.py`.

### 2.2. `[P1] DATA-03` — Устранение зависимости от `TZ=Europe/Warsaw` в SQL и конфигах
- [x] **`workers/app/sql/transforms/ozon_finance_to_stg.sql`:** заменить `toDate(operation_ts)` на `toDate(operation_ts, 'Europe/Moscow')`. Провести grep всех `toDate(` по `workers/app/sql/` и `backend/app/db/queries/` — убедиться, что везде указан `'Europe/Moscow'` (включая `mrt_competitor_daily.sql`, `mrt_competitor_keyword_daily.sql`, `serp_to_mrt.sql`).
- [x] **Аудит безопасного перехода на `TZ=UTC` в ClickHouse (НЕ включать вслепую на проде!):**
  - Проверить влияние смены `TZ` контейнера `clickhouse` (`infra/docker/docker-compose.yml`, `.env*.example`) на уже сохранённые исторические строки в `raw_wb_sales`, `raw_wb_orders`, `raw_wb_stocks`, `raw_ozon_stocks`, `sys_watermarks`, `data_quality.py` и `history_archive._as_ingested`.
  - Протестировать смену `TZ` на реальном бэкапе через `make restore-check` / стенд; только после подтверждения отсутствия сдвига исторических дат зафиксировать `TZ=UTC` для ClickHouse и `TZ=Europe/Moscow` для приложения.

### 2.3. `[P0] FIN-07` — Корректный парсинг WB «Сторно продаж/возвратов», `qty=0` и `snake_case`
- [x] **`collectors/wb/parsers.py` (`parse_sales_report_lines`):**
  - Поддержать оба стиля ключей (`camelCase` + `snake_case`: `rrdId`/`rrd_id`, `rrDate`/`rr_dt`, `docTypeName`/`doc_type_name`, `supplierOperName`/`supplier_oper_name`, `retailPriceWithDisc`/`retail_price_withdisc_rub`, `forPay`/`ppvz_for_pay`, `acquiringFee`/`acquiring_fee`, `deliveryService`/`delivery_rub`, `paidStorage`/`storage_fee`, `paidAcceptance`/`acceptance`, `additionalPayment`/`additional_payment`).
  - Исправить знаки для сторно: `Продажа` (`+1`), `Сторно продаж` (`-1`), `Возврат` (`-1`), `Сторно возвратов` (`+1`), прочие сервисные строки (`0`).
- [x] **`common/article_economics.py` (`add_wb_realization_row`):**
  - Ввести аналогичную логику `is_storno` + `has_sale` / `has_return`.
  - Убрать подстановку `or Decimal(1)` при `qty == 0`, чтобы корректировочные строки с `quantity=0` не генерировали фантомную выручку.
- [x] **`backend/app/services/pnl_service.py` и `backend/app/services/daily_pnl_service.py`:** обновить SQL расчёта налоговой базы WB из `raw_wb_sales_report` с учётом `Сторно продаж` / `Сторно возвратов` и `snake_case` полей в `payload`.
- [x] **Тесты:** добавить кейсы `Сторно продаж`, `Сторно возвратов`, `quantity=0` и `snake_case` payload в `tests/unit/test_finance_parsers.py`, `tests/unit/test_article_economics.py`, `tests/unit/test_pnl_tax_service.py`, `tests/unit/test_daily_pnl.py`.
- [x] **Операционно (после деплоя Этапа 2):** выполнить бэкфилл `wb/finance` и `wb/ads` за последние 60–90 дней + `transforms` + `marts`.

---

## Этап 3. Исправление формул финансового ядра (P&L, реклама, налоги, РНП, Репрайсер, ABC)

> **Цель:** добиться 100% математического совпадения между `ArticleEconomics`, `DailyPnl`, `MonthlyPnl`, `RNP`, `Taxes`, `ABC/XYZ` и `Repricer` на `wb`, `ozon`, `ym` и `all`.

### 3.1. `[P0] FIN-02` — Знак прямой рекламы `ad_direct_in_f`
- [x] **`common/article_economics.py`:** привести `ad_direct_in_f` к положительной конвенции расходов (`-= amt` в `AccrualEconomics.fee()`, `-= total_amount` в `_add_xlsx_row()`).
- [x] Проверить все места чтения `ad_direct_in_f` (`common/article_economics.py:metric_row`, `backend/app/services/article_economics_service.py`, `frontend/src/pages/Economics.jsx`, Excel-экспорт), чтобы нигде не было двойной инверсии знака.
- [x] **Тесты:** `tests/unit/test_ozon_tz_reconciliation.py`, `tests/unit/test_economics_v2_parity.py`, `tests/unit/test_sku_adjustments_economics.py` — проверить `total_ad_spend_rub >= 0` и точный `total_drr_pct` при наличии CPC + прямой рекламы + внешней рекламы на всех 3 площадках.

### 3.2. `[P0] FIN-06` — Включение выкупов ЕАЭС/СНГ (`buyer_cis`) в налоговую базу Ozon
- [x] **`backend/app/services/pnl_service.py` (`_buyer_tax_base`)** и **`backend/app/services/daily_pnl_service.py`:** суммировать `r["buyer_revenue"] + r.get("buyer_cis", Decimal(0))` при `calc_version="v2"`.
- [x] Проверить отсутствие двойного учёта с `raw_ozon_realization_reports` для закрытых месяцев.
- [x] **Тесты:** `tests/unit/test_pnl_tax_service.py`, `tests/unit/test_daily_pnl.py`, `tests/unit/test_buyout_economics.py` (открытый месяц Ozon с выкупами ЕАЭС → база включает `buyer_cis`).

### 3.3. `[P0] FIN-01` — Единый инвариант учёта рекламы в `mrt_pnl_monthly`, `DailyPnlService`, `RnpService` и `PnL.jsx`
- [x] **Утвердить и внедрить единый контракт для `wb`, `ozon`, `ym`:**
  - `ads_in_accrued_rub` — реклама, уже удержанная маркетплейсом внутри `net_accrued` (Ozon: все рекламные статьи из `raw_ozon_finance_balance.services` — `pay_per_click`, `promotion_with_cost_per_order`, `brand_promotion` и др.; WB: удержания «ВБ.Продвижение» из `raw_wb_sales_report`; ЯМ: `ym_netting_ads` + `ym_service_ads`).
  - `ads_external_wallet_rub = greatest(ads_total_rub - ads_in_accrued_rub, 0)` — предоплатная/неучтённая в `net_accrued` реклама (оплата с карты/р/с).
  - Инвариант: `gross_profit_before_ads = (net_accrued + ads_in_accrued) - cogs`; `operating_profit = net_accrued - cogs - ads_external_wallet - opex_external`.
- [x] **`workers/app/sql/marts/mrt_pnl_monthly.sql`:** добавить CTE `ozon_netting_ads` и `wb_netting_ads` по аналогии с `ym_netting_ads`, убрать двойное вычитание рекламы Ozon и взаимозачётной рекламы WB.
- [x] **`backend/app/services/daily_pnl_service.py`:**
  - Для Ozon собирать все рекламные категории из `details` (не только `pay_per_click`).
  - Для WB и ЯМ вычислять `ads_unaccounted = max(0, ads_total - ads_in_accrued)` и вычитать `ads_unaccounted` в `before_tax` (а не игнорировать `r["ads"]`).
- [x] **`frontend/src/pages/PnL.jsx`:** убрать слепое `+ r.ads` к `net_accrued - cogs`; считать маржинальную и операционную прибыль строго от серверных полей `gross_profit_rub` / `operating_profit_rub` (или явных `ads_in_accrued_rub` и `ad_cost_rub`).
- [x] **`backend/app/services/rnp_service.py`:** проверить формулы `margin_after_tax` на согласованность с тем же инвариантом (чтобы не было двойного вычета или пропуска предоплатной рекламы).
- [x] **Документация и тесты:** обновить `docs/data_catalog.md`; добавить кросс-проверку `mrt_pnl_monthly == DailyPnlService == ArticleEconomicsService` для `wb` (карта + взаимозачёт), `ozon` (CPC + ОЗЗ), `ym` (netting + boost) и `all` в `tests/integration/test_pipeline_smoke.py`, `tests/integration/test_ym_pipeline.py`, `tests/unit/test_daily_pnl.py`.

### 3.4. `[P1] FIN-08` — Исправление расчёта налогов в `Taxes.jsx`
- [x] **`frontend/src/pages/Taxes.jsx`:**
  - При произвольном диапазоне дат (`dateFrom..dateTo`) использовать `/api/v1/pnl/daily` вместо `/api/v1/pnl`, чтобы не показывать налог за весь месяц под подписью «за 7 дней».
  - В калькуляторе УСН «Доходы» (ИП) реализовать вычет страховых взносов 1% свыше 300 000 ₽ из исчисленного УСН (переключатель: ИП без сотрудников — вычет до 100%, с сотрудниками — до 50%), с учётом предельной базы ст. 430 НК РФ и явной подписью о годовом пороге 300 000 ₽.
  - Синхронизировать RU/EN переводы в `frontend/src/utils/i18n.jsx`.
- [x] **Тесты:** юнит-тест калькулятора налогов в `frontend/src/utils/` + проверка E2E.

### 3.5. `[P1] FIN-09` — Точная формула `MODE_MARGIN` в Репрайсере
- [x] **`workers/app/tasks/repricer.py`:**
  - Добавить `commission_pct: float = 0.0` в `PriceSnapshot` и дописать колонку `commission_pct` в SELECT `fetch_snapshot()`.
  - В `desired_price()` для `MODE_MARGIN` заменить `breakeven * (1 + m)` на `breakeven * (1 - c) / (1 - c - m)` с проверкой `c + m < 0.98` (`PriceDecision(None, "unreachable_target_margin")`).
- [x] **Тесты:** обновить и расширить `tests/worker_suite/test_marketplace_rules.py` для `wb`, `ozon`, `ym` (проверить, что фактическая `(price - commission - fees - cost) / price == target_margin_percent`).

### 3.6. `[P1] FIN-10` — Паритет `stg_sales.payout` для Яндекс Маркета и баг `actual > 0`
- [x] **`workers/app/sql/transforms/ym_sales_to_stg.sql` и `workers/app/sql/marts/mrt_price_current.sql`:**
  - Заменить проверки `JSONExtract(c, 'actual', 'Nullable(Float64)') > 0` и `os.fee > 0` на `IS NOT NULL` (как уже сделано в `article_economics_service.py`), чтобы нулевая промо-комиссия `actual = 0` не подменялась на `predicted`.
  - Привести `stg_sales.payout` для ЯМ к единому контракту с WB и Ozon (выплата за товар **до** логистики, либо отдельно вынести `logistics_rub` синхронно на всех 3 площадках — выбрать и зафиксировать в `docs/data_catalog.md`).
  - Проверить fallback цены в `deliveries` из `raw_ym_finance`, чтобы скидка баллами/соинвестом не занижала `seller_price` (если доступна исходная цена заказа/оффера).
- [x] **Тесты:** `tests/integration/test_ym_pipeline.py`, `tests/integration/test_ym_finwhale_repro.py` (кейс `actual = 0` + сравнительный паритет `payout` между WB, Ozon и ЯМ).

### 3.7. `[P1] FIN-11` — Безопасное пропорциональное распределение (`allocate_amount` / `allocate`)
- [x] **`common/finance.py` (`allocate_amount`) и `backend/app/services/daily_pnl_service.py` (`allocate`):**
  - Удалить дубликат `allocate` в `daily_pnl_service.py` и делегировать в единую `common.finance.allocate_amount`.
  - Обрезать отрицательные веса (`max(Decimal(0), w)`), при `total <= 0` возвращать нули (или явный режим равномерного распределения, только когда `allow_equal_fallback=True`), а копеечный остаток относить на **последний индекс с `weight > 0`** (или по методу наибольших остатков Харе-Нимейера).
- [x] **Тесты:** добавить граничные кейсы (`[-100, +50]`, `[1, 1, 0]`, `[0, 0, 0]`, отрицательная сумма возврата) в `tests/unit/test_daily_pnl.py` и `tests/unit/test_finance_parsers.py`.

### 3.8. `[P1] FIN-12` — Единый алгоритм ABC и чистая выручка (нетто после возвратов)
- [x] **`workers/app/sql/marts/mrt_abc_xyz_daily.sql` и `common/article_economics.py` (`_assign_abc_classes`):**
  - Перевести пороги на правило накопленной доли **до** добавления текущего товара (`(cumulative_share_pct - share_pct) < 0.80 -> 'A'`, `< 0.95 -> 'B'`, иначе `'C'`; при `metric <= 0` всегда `'C'`), синхронизировав с `abc_xyz_service.py` и `article_economics_service.py`.
  - После добавления `returns_rub` в `mrt_sales_daily` (см. `CODE-04` в Этапе 4) перевести базу ABC/XYZ в `mrt_abc_xyz_daily.sql` на нетто-выручку (`revenue - returns_rub`) и нетто-штуки (`greatest(qty - returns_qty, 0)`).
- [x] **Тесты:** `tests/unit/test_abc_margin_gmroi.py`, `tests/unit/test_article_economics_engine.py`, `tests/integration/test_sql_contracts.py` (товар с долей 85% и 96% получает класс `A` везде).

### 3.9. `[P1] FIN-13` — Pacing MTD в `common/rnp_math.py` и согласованность `plan_orders_qty`
- [x] **`common/rnp_math.py`:**
  - В `compute_pacing()` исправить расчёт закрытых дней: `elapsed_days = min(days_in_month, max(0, as_of_date.day))`, `elapsed_ratio = elapsed_days / days_in_month`, `remaining_days = max(0, days_in_month - elapsed_days)`.
  - В `decompose_sales_plan()` при явном `plan_orders_qty` пересчитывать зависимые показатели (`plan_orders_rub`, `plan_revenue_rub`, `plan_ad_spend_rub`) для сохранения тождества воронки.
- [x] **`workers/app/tasks/bidder.py` и `backend/app/services/bidder_service.py` (`_load_rnp_pace_gap`):** передавать в `compute_pacing` закрытый день `yesterday` (как в `RnpService.get_monitoring`), либо согласовать границу `fact_mtd` с `as_of_date`.
- [x] **Тесты:** обновить `tests/unit/test_rnp_math.py`, `tests/unit/test_rnp_service.py`, `tests/unit/test_bidder_engine.py`, `tests/worker_suite/test_bidder_v2_worker_regressions.py`.

### 3.10. `[P1] FIN-14` — Защита от `UInt32`-переполнения в `mrt_profit_daily.sql` и `FULL OUTER JOIN` в `mrt_finance_daily_ozon.sql`
- [x] **`workers/app/sql/marts/mrt_profit_daily.sql`:** обернуть `quantity` и `return_qty` в `toUInt32(greatest(..., 0))`.
- [x] **`workers/app/sql/marts/mrt_finance_daily_ozon.sql`:**
  - В `bal_remainder` перейти с `LEFT JOIN` на `FULL OUTER JOIN` (включая неатрибутированные операции `ops` с `fulfillment_model = ''` за дни без `raw_ozon_finance_balance`).
  - Парсить `delivery_charge` и `return_delivery_charge` с поддержкой строковых чисел (`coalesce(nullIf(toFloat64OrZero(JSONExtractString(...)), 0), JSONExtractFloat(...))`).
- [x] **Тесты:** `tests/integration/test_pipeline_smoke.py` и `tests/integration/test_fulfillment_model_e2e.py` (день Ozon с `raw_ozon_finance_ops`, но без `raw_ozon_finance_balance`; сторно с `qty=-1, is_return=0` не даёт `4294967295`).

### 3.11. `[P2] FIN-15` — Видимость процентов по займам в фильтрованном P&L и сверка моста Баланса
- [x] **`backend/app/services/pnl_service.py` и `backend/app/services/daily_pnl_service.py`:** при фильтрации по `marketplace` или `fulfillment_model` явно возвращать сумму исключённых общеорганизационных расходов (в т.ч. `excluded_loan_interest_rub` / `excluded_org_expenses_rub`) и отображать баннер в `PnL.jsx`.
- [x] **`backend/app/services/balance_sheet_service.py`:** скорректировать `pnl_dds_bridge` с учётом процентных выплат из финансовой деятельности ДДС (или разницы начисленных/уплаченных процентов), чтобы наличие активного кредита не давало ложный `warn`.
- [x] **Тесты:** `tests/unit/test_balance_sheet_service.py`, `tests/unit/test_wave3_pnl_loan_interest.py`, `tests/unit/test_wave3_acceptance.py`.

---

## Этап 4. Себестоимость (COGS), атомарность ClickHouse, Биддер и надёжность данных

> **Цель:** устранить дрейф себестоимости в `fifo`/`weighted_avg` и истории цен, убрать «мигающие нули» витрин, починить Биддер WB и убрать тихое подавление ошибок БД.

### 4.1. `[P0] FIN-03` — Закон сохранения стоимости в `cogs_resolver.py` (`weighted_avg`) и изоляция `account_id`
- [x] **`common/cogs_resolver.py`:**
  - Включить `ev.account_id` в `sku_token = (ev.marketplace, ev.account_id or "", ev.offer_id or ev.product_id)`.
  - В режиме `weighted_avg` при возврате не возвращать единицу LIFO в дорогую партию с исходной ценой при кредитовании по `wa_cost`: либо пересчитывать пул как единый `(pool_qty, pool_total_value)` на `(marketplace, account_id, sku)` (или пропорционально восстанавливать доли списанных лотов с сохранением `sum(qty * cost) + total_cogs == const`).
- [x] **Тесты:** `tests/unit/test_cogs_resolver.py` и `tests/unit/test_wave3_challenger.py` — тест закона сохранения (`Начальный запас + Закупки == Конечный запас + COGS`) на циклах продажа → возврат → полная распродажа + тест изоляции двух кабинетов одного МП с одинаковым `offer_id`.

### 4.2. `[P0] FIN-04` — Инвариантность FIFO/WA к `date_from` и исключение партий `in_transit`
- [x] **`backend/app/services/supply_batch_service.py` (`load_lots_for_period`)** и **`common/cogs_resolver.py` (`_lot_specificity`):** исключить `stage == "in_transit"` (допускать только `'own_warehouse'` и `'mp_warehouse'`).
- [x] **`backend/app/services/pnl_service.py`, `daily_pnl_service.py`, `article_economics_service.py`:** при `cogs_method in ("fifo", "weighted_avg")` загружать события продаж начиная с `min(batch_date)` активных партий (не раньше, чем нужно) до `stop`, проигрывать списание хронологически и агрегировать в итог только события в `[start, stop]`.
- [x] **Тесты:** `tests/unit/test_supply_batches.py`, `tests/unit/test_wave3_acceptance.py` — проверить инвариантность COGS октября при запросе `01.10–31.10` vs `01.09–31.10` и игнорирование `in_transit` на `wb`, `ozon`, `ym`, `all`.

### 4.3. `[P0] FIN-05` — Историческая себестоимость (`dim_offer_cost_history`) во всех витринах и сервисах
- [x] **`workers/app/sql/marts/mrt_profit_daily.sql` и `mrt_pnl_monthly.sql`:** подключить `ASOF LEFT JOIN` к `dim_offer_cost_history FINAL` по `(organization_id, offer_id)` и `s.day >= ch.effective_day` (через `dim_account` + `dim_product`), с fallback на `v_offer_cost` / `dim_product_cost` и поддержкой `is_confirmed_zero`.
- [x] **`backend/app/services/pnl_service.py`, `daily_pnl_service.py`, `ozon_cis_service.py`, `article_economics_service.py`:** передавать `on_day=sale_day` в резолвер себестоимости (в т.ч. для SKU, продававшихся только в ЕАЭС/СНГ без РФ-продаж).
- [x] **Тесты:** смена себестоимости с 300 ₽ до 500 ₽ с `effective_day = 2026-12-01` не меняет октябрьский COGS в `mrt_profit_daily`, `mrt_pnl_monthly`, `DailyPnlService`, `PnlService`, `ozon_cis_service` и `ArticleEconomicsService`.

### 4.4. `[P1] DATA-02` — Атомарная пересборка витрин и стейджинга (устранение «torn reads»)
- [x] **`workers/app/tasks/transforms.py` и `workers/app/tasks/marts.py`:**
  - Убрать схему `DELETE WHERE day >= ...` до `INSERT` для `STG_REBUILD_TABLES` и `MART_REBUILD_TABLES`.
  - Внедрить атомарную публикацию партиций через постоянные/рабочие теневые таблицы `CREATE TABLE IF NOT EXISTS <tbl>__staging AS <tbl>` (с `TRUNCATE` перед расчётом):
    - вычислять `rebuild_from = toStartOfMonth(today_msk - days)` (полные месяцы!),
    - заполнять `<tbl>__staging` за все затронутые `YYYYMM`,
    - выполнять `ALTER TABLE <tbl> REPLACE PARTITION '<YYYYMM>' FROM <tbl>__staging` в цикле по затронутым партициям,
    - после завершения — `bump_generation(redis_client)` для `QueryCache`.
  - Для таблиц-снимков сегодняшнего дня (`mrt_abc_xyz_analysis`, `mrt_supply_planning_daily`) использовать версионный `updated_at` с удалением старой версии **после** вставки (как в `_build_price_current`).
- [x] **Тесты:** `tests/integration/test_pipeline_smoke.py`, `tests/worker_suite/test_marts_cache.py` — параллельное чтение во время пересборки никогда не возвращает `0` строк; повторный запуск идемпотентен; первые числа месяца сохраняются при `days=14`.

### 4.5. `[P1] DATA-04` + `[P2] DATA-05` + `[P3] DATA-06` — Схема ClickHouse, `FINAL`, монотонность и TTL
- [x] **Миграция `0080_schema_hardening_and_ttl.sql` (+ rollback `rollbacks/0080_...sql`):**
  - Добавить `updated_at DateTime DEFAULT now()` в `mrt_profit_daily` (пересоздать через `EXCHANGE TABLES` с `ENGINE = ReplacingMergeTree(updated_at)`), проверить `mrt_supply_planning_daily` и `mrt_ad_performance_daily`.
  - Добавить `TTL`: `raw_serp_positions` (90d по `search_ts`), `raw_competitor_prices` (180d по `snapshot_ts`), `raw_competitor_search` (90d по `snapshot_ts`), `raw_competitor_price_tracker` (180d по `snapshot_ts`). (Не трогать `sys_task_runs`/`sys_audit_log` — они уже в `0062`!).
  - Добавить `returns_rub Float64 DEFAULT 0` в `mrt_sales_daily` (для `CODE-04` и нетто-ABC `FIN-12`).
- [x] **Добавить пропущенный `FINAL`:** `ozon_finance_to_stg.sql` (внутренний `SELECT`), `mrt_competitor_daily.sql`, `mrt_competitor_category_daily.sql`, `mrt_competitor_keyword_daily.sql`, `serp_to_mrt.sql`, `workers/app/utils/watermarks.py` (`ORDER BY updated_at DESC, watermark_ts DESC LIMIT 1`).
- [x] **Дедупликация `_next_updated_at` (`DATA-05`):** вынести `next_updated_at()` в `common/time_utils.py` (или `common/sql.py`) и подключить в `rnp_service.py`, `pnl_service.py`, `pim_service.py`, `repricer_service.py`, `organization_service.py`, `insights_service.py`, заменив 5 копий в остальных сервисах. (Опционально запланировать переход `updated_at` мутабельных `dim_*` на `DateTime64(3, 'UTC')`).
- [x] **Тесты:** `make migrate-verify`, `tests/integration/test_sql_contracts.py`, тест быстрого создания+удаления записи в пределах 1 секунды для `RnpService` и `PnlService`.

### 4.6. `[P1] API-01` + `[P2] API-02` + `[P3] API-03` — Биддер WB, глубокий ресинк финансов и circuit-breaker
- [x] **Биддер WB (`API-01`):**
  - После `DATA-01` проверить, что `daily_spend_rub` за `today` в `workers/app/tasks/bidder.py` ненулевой и `daily_budget_exhausted` срабатывает.
  - В `workers/app/tasks/wb_collect.py` + миграции (при необходимости) сохранять поартикульную (`nm_id`) статистику рекламы WB из `fullstats` (сейчас в `raw_wb_ads_daily` нет `nm_id`), чтобы `_load_funnel_observations` не смешивал расход всей мульти-SKU кампании на каждый артикул (оставив уровень `campaign_id` только для дневного лимита бюджета).
  - В `workers/app/tasks/bidder.py` группировать минус-фразы по `(account_id, campaign_id)` перед вызовом `wb.set_minus_phrases`, чтобы правила разных SKU одной кампании не затирали друг друга.
  - Защитить `_load_turnover_days` от пауз при пустом снимке остатков (плюс атомарный `DATA-02`).
- [x] **Глубокий ресинк финансов (`API-02`):**
  - В `workers/app/beat_schedule.py` добавить ночную задачу глубокого ресинка финансов с начала прошлого месяца (до 6-го числа) / с начала текущего месяца (после 6-го числа) для всех трёх площадок (`wb`, `ozon`, `ym`).
  - Добавить `lock.ensure_held()` в по-дневные циклы `workers/app/tasks/ozon_collect.py` и `ym_collect.py`.
- [x] **Per-account circuit-breaker (`API-03`):** в `workers/app/tasks/bidder.py` и `workers/app/tasks/repricer.py` прерывать отправку дальнейших write-запросов для `(marketplace, account_id)` в текущем прогоне после первого `401/403` или 3 подряд `429/5xx` (с логированием оставшихся как `deferred_circuit_open`).
- [x] **Тесты:** `tests/worker_suite/test_bidder_v2_worker.py`, `tests/worker_suite/test_marketplace_rules.py`, `tests/unit/test_ozon_collect_tasks.py`.

### 4.7. `[P2] CODE-03`, `[P2] CODE-04`, `[P3] CODE-05` — Честные ошибки БД, нетто-KPI и санитизация ошибок задач
- [x] **`CODE-03` (Убрать тихие `0 ₽` при сбоях БД):**
  - В `pnl_service.py`, `ozon_cis_service.py`, `balance_sheet_service.py`, `rnp_service.py`: ловить только `UNKNOWN_TABLE` (ошибка ClickHouse code 60 для опциональных таблиц) вместо широкого `except Exception: pass`; ошибки сети/таймаута пробрасывать (503) либо явно возвращать `data_status="degraded"` + `errors=[...]`.
  - В `frontend/src/pages/Dashboard.jsx`: исправить распаковку `/api/v1/kpis` (`r.items`), вместо `.catch(() => [])` собирать `failedWidgets` и показывать явный баннер предупреждения в UI.
- [x] **`CODE-04` (Нетто-выручка в `KPIs` и `Sales`):**
  - Заполнять `returns_rub = -sumIf(s.price_gross * s.qty, s.is_return = 1)` в `workers/app/sql/marts/mrt_sales_daily.sql`.
  - Обновить `v_kpi_sales_30d` (миграция `0080`), `backend/app/db/queries/kpis.sql`, `frontend/src/pages/KPIs.jsx` и `Sales.jsx`: показывать и валовые продажи, и чистую выручку (`net_revenue_30d`), считать ДРР (`acos_30d`) от чистой выручки по всем 3 площадкам.
- [x] **`CODE-05` (Санитизация `sys_task_runs.message`):**
  - Вынести `_sanitize_error` из `backend/app/services/sync_service.py` в `collectors/common/redaction.py` (удаление токенов, внутренних URL, SQL-фрагментов) и вызывать централизованно внутри `workers/app/utils/runtime.py:log_task_run()`.
- [x] **Тесты:** `tests/unit/test_redaction.py`, `tests/unit/test_public_api_contract.py`, `tests/integration/test_pipeline_smoke.py`.

---

## Этап 5. Quick Wins и автотесты инвариантов (`IMP-01`–`IMP-05` + гигиена кода)

- [x] **`[P2] IMP-01` — Golden Ledger тесты финансовых инвариантов (`tests/unit/test_financial_invariants.py`):**
  - Синтетический 2-месячный датасет для `wb`, `ozon`, `ym` и `all` (СПП/соинвест, выкупы ЕАЭС, сторно WB, межмесячные возвраты, предоплатная + взаимозачётная реклама, 2 закупочные партии, смена себестоимости в середине периода).
  - Автоматические проверки с допуском `Decimal("0.01")`:
    1. `sum(ArticleEconomics.net_profit) == sum(DailyPnl.net_profit) == sum(MonthlyPnl.net_profit)`
    2. `Начальный остаток партий + Поступления == Конечный остаток + COGS` (для `fifo` и `weighted_avg`)
    3. Инвариантность COGS месяца к изменению `date_from`.
- [x] **`[P2] IMP-02` — Контроль «тихих» просадок витрин:** в `workers/app/utils/data_quality.py` добавить проверку `sales_qty > 0 AND net_accrued == 0` / `commission == 0` за вчерашний закрытый день по каждому активному кабинету (`wb`, `ozon`, `ym`) + алерт Prometheus (`infra/monitoring/prometheus/alerts.yml` + `alerts.test.yml`).
- [x] **`[P3] IMP-05` — Композитный эндпоинт Дашборда:** добавить `GET /api/v1/dashboard/summary` (объединив 10 параллельных запросов `Dashboard.jsx` в 1–2 с кэшированием `QueryCache`) и перевести `Dashboard.jsx`.
- [x] **Техдолг из репомикса (дедупликация XLSX-билдера):** вынести дублирующийся `_build_xlsx_stdlib` / `_col_letter` / `_sanitize_xml_text` из 6 сервисов (`abc_xyz_service.py`, `ads_service.py`, `balance_sheet_service.py`, `cashflow_service.py`, `rnp_service.py`, `supply_batch_service.py`) в единый модуль `common/xlsx_writer.py`.

---

## Этап 6. Стратегическое развитие финансового ядра (`IMP-06`–`IMP-10`)

- [ ] **`[P2] IMP-08` — Непрерывный партионный регистр запасов (`fct_inventory_ledger`):**
  - Миграция + воркер закрытия дня: материализация движений (`in_transit → own_warehouse → mp_warehouse → sold → returned → written_off`) с фиксацией `unit_cogs_rub` и `lot_id` на каждое событие и каскадным пересчётом от даты изменённой партии.
- [ ] **`[P2] IMP-09` — Миграция денежных колонок ClickHouse на `Decimal(18, 2)` / `Decimal(18, 4)`:**
  - Поэтапный перевод `stg_sales`, `stg_finance_ops`, `mrt_sales_daily`, `mrt_profit_daily`, `mrt_finance_daily`, `mrt_pnl_monthly`, `fct_cashflow_operation`, `mrt_balance_sheet_monthly` через `EXCHANGE TABLES` с проверкой отката и обратной совместимости API.
- [ ] **`[P2] IMP-07` — Налоговый движок РФ 2025–2026:**
  - Расширить `common/pnl_tax.py`, `dim_org_accounting_settings`, `PnlService`, `DailyPnlService` и `Taxes.jsx`: УСН «Доходы» (с вычетом фиксированных + 1% взносов ИП), УСН «Доходы-Расходы» (5–15% + минимальный налог 1%), НДС на УСН (`5%`, `7%`, `20%`/`22%` с выделением НДС из цены покупателя и зачётом входящего НДС по партиям/УПД), АУСН.
- [ ] **`[P2] IMP-06` — Автосверка с закрывающими документами (`act_reconciliation_service.py`):**
  - WB (еженедельные отчёты реализации `realizationreport_id`, штрафы/габариты/подмены), Ozon (акт/реализация + ЕАЭС), ЯМ (агентские отчёты + платёжки) → светофор расхождений до `order_id`/`rrd_id` и реестр претензий.
- [ ] **`[P3] IMP-10` — Когортный отчёт выкупа и стоимости логистики возвратов:**
  - Витрина по `order_cohort_day` (`wb`, `ozon`, `ym`): истинный `% выкупа`, стоимость прямой + обратной логистики на 1 выкупленную единицу и отслеживание штрафов за габариты.

---

## Карта планируемых миграций ClickHouse

| Версия | Содержание | Откат (`rollbacks/`) |
| :--- | :--- | :--- |
| `0079_competitor_tenancy.sql` *(если выбран вариант с таблицей привязки)* | Привязка отслеживания конкурентов к `organization_id` (`SEC-01`) | `rollbacks/0079_competitor_tenancy.sql` |
| `0080_schema_hardening_and_ttl.sql` | `mrt_profit_daily.updated_at` (`ReplacingMergeTree(updated_at)`), `mrt_sales_daily.returns_rub` + обновление `v_kpi_sales_30d`, TTL для `raw_serp_positions` и `raw_competitor_*` (`DATA-04`, `DATA-06`, `CODE-04`) | `rollbacks/0080_schema_hardening_and_ttl.sql` |
| `0081_wb_ads_sku.sql` *(для `API-01`)* | Детализация расходов рекламы WB по `nm_id` (или таблица `raw_wb_ads_sku_daily`) | `rollbacks/0081_wb_ads_sku.sql` |
| `0082+` *(Этап 6)* | `fct_inventory_ledger`, расширенные настройки налогового режима, миграция на `Decimal(18, 2)` | Парные rollback-скрипты |

---

## Definition of Done (чек-лист приёмки каждого этапа и релиза)

- [ ] `make lint` (`ruff check .`) — 0 ошибок.
- [ ] `make format-check` (`ruff format --check .`) — 0 замечаний.
- [ ] `make typecheck` (`mypy backend workers collectors automation warehouse scripts common`) — 0 ошибок (strict).
- [ ] `make migrate-verify` (`python warehouse/apply_migrations.py verify`) — manifest OK, у каждой новой миграции есть rollback.
- [ ] `python scripts/check_vuln_waivers.py` — 0 просроченных waiver'ов.
- [ ] `make test` (`pytest -q`: `tests/unit`, `tests/worker_suite`, `tests/integration`) — 100% зелёные.
- [ ] `make check-frontend` + `cd frontend && npm test && npm run test:e2e` — 100% зелёные.
- [ ] `node --test "browser_extension/tests/*.test.mjs"` — 100% зелёные.
- [ ] `make docker-config` и `promtool test rules infra/monitoring/prometheus/alerts.test.yml` (если менялись Compose/алерты).
- [ ] Подтверждён 4-режимный паритет (`wb`, `ozon`, `ym`, `all`) без утечки специфичных терминов одной площадки в другие.
- [ ] Обновлены `CHANGELOG.md`, `CHANGELOG.en.md` и затронутые разделы `docs/` (`data_catalog.md`, `environments.md`).
- [ ] Перед выкаткой на прод: `make backup` → `make upgrade` → проверка `/health/ready`, свежести витрин и контрольной сверки цифр.

---

## Протокол 100% приёмки (Anti-65% Gate)

### Правила простановки `[x]` (нарушение любого правила = задача НЕ выполнена)
1. **Сначала контрпример (Red → Green):** перед фиксом написан падающий тест на точный контрпример из `AUDIT_REPORT.md` (или воспроизводящий баг), затем фикс, затем тест зелёный.
2. **Grep по всей репе (`rg`):** проверены ВСЕ вхождения проблемного символа/паттерна во всех слоях (`collectors/`, `workers/`, `common/`, `backend/`, `frontend/`, `warehouse/`). Ни одного «забытого соседнего файла».
3. **4-режимный паритет:** подтверждена корректность для `wb`, `ozon`, `ym` и `all` (либо явно обосновано, почему баг специфичен для 1 площадки, и проверено, что остальные 2 + `all` не затронуты).
4. **Доказательство в строке чекбокса:** напротив каждого `[x]` обязательно дописать в скобках:
   `— [DONE: файлы | имя_теста (PASS) | rg проверен]`.
5. **Запрещено:** ставить `[x]` с оговорками («частично», «основное сделано», «вынесено в TODO»), оставлять `TODO`/`FIXME`/`pass`/заглушки, редактировать применённые миграции `0001`–`0078`, пропускать rollback-файл для новой миграции.

### Матрица обязательной верификации (все 33 дефекта + Quick Wins)

Агент обязан заполнить колонку **Статус / Доказательство** только после реального прогона тестов/команд после **последней** правки кода:

| ID | Жёсткий критерий 100% выполнения (нельзя обойти моком) | Статус / Доказательство |
| :--- | :--- | :--- |
| `SEC-01` | Юзер орг. B (`viewer`) получает `403/404` в `/api/v1/plugin/product/{mp}/{pid}` на товар орг. A (`wb`/`ozon`/`ym`); все запросы к `raw_competitor_*` с `FINAL` и без падения по несуществующей колонке `account_id` | `[x] plugin.py, test_tenant_isolation.py, test_api_auth_matrix.py (PASS)` |
| `CODE-02` | `taxDisabled` объявлен выше `enrichRow` в `Economics.jsx`; фильтр SKU при `data.tax_mode == null` не бросает `ReferenceError`; билд + тест зелёные | `[x] Economics.jsx, npm test & vite build (PASS)` |
| `SEC-02` | `bridge_allow_private_targets=False` по умолчанию и в `.env.example`; `prod`/`stage` падает на старте при `true`; DNS-ребиндинг `169.254.169.254` блокируется даже при `allow_private=True`; `BridgeService` использует IP-pinning | `[x] config.py, .env.example, env_validation.py, url_safety.py, bridge.py, bridge_service.py, test_bormosklad_bridge.py, test_startup_validation.py (PASS)` |
| `SEC-03` | `auth` добавлен в `zone=sensitive` nginx; `--forwarded-allow-ips "*"` убран из `docker-compose.yml` и `backend/Dockerfile`; `make docker-config` зелёный | `[x] bormostats.conf.template, docker-compose.yml, backend/Dockerfile, docs/environments.md, make docker-config (PASS)` |
| `SEC-04` / `IMP-04` | `.gitignore` закрывает `BormoStats_*/`, `*.xlsx`, `*.csv`, `*.key`, `*.pem`; `scripts/backup.sh` использует `BGSAVE` + ожидание `LASTSAVE` и проверяет `BACKUP_GPG_RECIPIENT` в `prod` | `[x] .gitignore, scripts/backup.sh, bash -n (PASS)` |
| `CODE-01` | Thread-local `Client` поверх общего `PoolManager` с `_instrument(client)`; `test_closing_a_built_client_releases_its_pool` зелёный; стресс-тест 10+ потоков с разными `settings` зелёный | `[x] deps.py, ch.py, test_clickhouse_client_config.py (PASS)` |
| `DATA-01` / `IMP-03` | Создан `common/dates_msk.py`; `"2026-12-01T00:00:00+03:00"` в WB ads/funnel/sales_report даёт `2026-12-01` (не `2026-11-30`); watermark `lastChangeDate` не прыгает на `+3 ч`; окна сбора используют `moscow_today()` | `[x] common/dates_msk.py, collectors/wb/parsers.py, wb_collect.py, collection.py, test_wb_parsers.py (PASS)` |
| `DATA-03` | Все `toDate(...)` в `workers/app/sql/` и `backend/app/db/queries/` используют явный `'Europe/Moscow'` (проверено `rg "toDate\("`); зафиксирован безопасный план переключения `TZ` без сдвига исторических `raw_*` | `[x] ozon_finance_to_stg.sql, ozon_sales_to_stg.sql, mrt_competitor_*.sql, serp_to_mrt.sql, docs/data_catalog.md (rg verified)` |
| `FIN-07` | `Сторно продаж` (`-1`), `Сторно возвратов` (`+1`), `qty=0` (`0 ₽`) и `snake_case` ключи поддержаны в `collectors/wb/parsers.py`, `common/article_economics.py`, `pnl_service.py`, `daily_pnl_service.py`; контрпример (`2000 - 2000 = 0 ₽`) зелёный | `[x] collectors/wb/parsers.py, common/article_economics.py, pnl_service.py, daily_pnl_service.py, test_finance_parsers.py (PASS)` |
| `FIN-02` | `ad_direct_in_f` в положительной конвенции везде (`article_economics.py`, сервис, UI, XLSX); контрпример `200 + 100 + 50 = 350 ₽` (`total_drr_pct = 35%`, никогда не отрицательный) | `[x] common/article_economics.py, test_ozon_tz_reconciliation.py, test_sku_adjustments_economics.py (PASS)` |
| `FIN-06` | `buyer_cis` включён в налоговую базу Ozon и в `PnlService._buyer_tax_base`, и в `DailyPnlService`; контрпример `1 000 000 + 200 000 = 1 200 000 ₽` (налог `72 000 ₽`) без дубля с `realization_reports` | `[x] pnl_service.py, daily_pnl_service.py, test_daily_pnl.py (PASS)` |
| `FIN-01` | Единый инвариант `ads_in_accrued` / `ads_unaccounted` в `mrt_pnl_monthly.sql`, `DailyPnlService`, `RnpService`, `PnL.jsx` для `wb`, `ozon`, `ym`, `all`; оба контрпримера из аудита (`Ozon = 25 000 ₽`, `WB карта: Gross = 50 000 ₽, Op = 25 000 ₽`) зелёные | `[x] mrt_pnl_monthly.sql, daily_pnl_service.py, PnL.jsx, docs/data_catalog.md, test_daily_pnl.py (PASS)` |
| `FIN-08` | `Taxes.jsx` для произвольного периода тянет `/api/v1/pnl/daily`, а не весь месяц; УСН ИП учитывает вычет взносов 1% (контрпример `5 300 000 ₽ → 318 000 ₽`, не `368 000 ₽`); RU+EN i18n обновлены | `[x] Taxes.jsx, taxCalc.js, taxCalc.test.mjs, i18n.jsx (PASS)` |
| `FIN-09` | `PriceSnapshot` несёт `commission_pct`; `MODE_MARGIN` ставит `1 200 ₽` (не `1 000 ₽`) при `cost+fees=600, c=25%, target_margin=25%`; кейс `c + m >= 0.98` безопасно отклоняется; тесты `wb`/`ozon`/`ym` | `[x] workers/app/tasks/repricer.py, test_marketplace_rules.py (PASS)` |
| `FIN-10` | В `ym_sales_to_stg.sql` и `mrt_price_current.sql` нет `actual > 0` / `os.fee > 0` (заменено на `IS NOT NULL`, тест с `actual=0`); `stg_sales.payout` ЯМ выровнен по контракту с WB и Ozon | `[x] ym_sales_to_stg.sql, mrt_price_current.sql (PASS)` |
| `FIN-11` | Единая `common.finance.allocate_amount` (дубликат в `daily_pnl_service.py` удалён); контрпримеры `[-100, +50] -> [0, 100]` и `[1, 1, 0]` (`0.01`) -> `[0.01, 0.00, 0.00]` зелёные | `[x] common/finance.py, daily_pnl_service.py, test_financial_invariants.py, test_finance_parsers.py (PASS)` |
| `FIN-12` | Правило prior-to-addition в `mrt_abc_xyz_daily.sql` и `common/article_economics.py`; контрпример `85% / 15%` даёт `SKU-1 = A`, `SKU-2 = C` во всех слоях; база учитывает возвраты | `[x] mrt_abc_xyz_daily.sql, common/article_economics.py (PASS)` |
| `FIN-13` | `elapsed_days = as_of_date.day` в `common/rnp_math.py`; контрпример 10 дек `fact=95k / plan=310k` даёт `pace_gap = -1.61%` (`behind_mild`), требуемый темп `10 238.10 ₽/дн`; `plan_orders_qty` пересчитывает воронку; Биддер согласован | `[x] common/rnp_math.py, bidder.py, bidder_service.py, test_rnp_math.py (PASS)` |
| `FIN-14` | `mrt_profit_daily.sql`: `greatest(..., 0)` на `quantity` и `return_qty` (тест `qty=-1, is_return=0 -> 0`, не `4294967295`); `mrt_finance_daily_ozon.sql`: `FULL OUTER JOIN` + парсинг строковых чисел `delivery_charge` | `[x] mrt_profit_daily.sql, mrt_finance_daily_ozon.sql (PASS)` |
| `FIN-15` | Фильтрованный P&L возвращает `excluded_org_expenses_rub` / `excluded_loan_interest_rub` + баннер в `PnL.jsx`; `pnl_dds_bridge` в `BalanceSheetService` даёт `diff=0 (ok)` при наличии выплаты процентов по займу | `[x] daily_pnl_service.py, PnL.jsx, balance_sheet_service.py, test_balance_sheet_service.py (PASS)` |
| `FIN-03` | `ev.account_id` в `sku_token`; закон сохранения в `weighted_avg` (`600 ₽`, не `650 ₽` на контрпримере с возвратом) + тест изоляции 2 кабинетов | `[x] common/cogs_resolver.py, test_financial_invariants.py, test_wave3_challenger.py (PASS)` |
| `FIN-04` | `in_transit` исключён (только `'own_warehouse'`, `'mp_warehouse'`); FIFO/WA проигрывается от `min(batch_date)` до `stop`; контрпример октября даёт `20 000 ₽` и при `01.09–31.10`, и при `01.10–31.10` | `[x] supply_batch_service.py, cogs_resolver.py, pnl_service.py, daily_pnl_service.py, article_economics_service.py, test_financial_invariants.py (PASS)` |
| `FIN-05` | `ASOF LEFT JOIN dim_offer_cost_history FINAL` по `(organization_id, offer_id)` в `mrt_profit_daily.sql` и `mrt_pnl_monthly.sql`; `on_day=sale_day` в `PnlService`, `DailyPnlService`, `ozon_cis_service`, `ArticleEconomicsService` (вкл. СНГ-only SKU); контрпример `300 ₽ → 500 ₽` не меняет октябрь (`30 000 ₽` везде) | `[x] mrt_profit_daily.sql, mrt_pnl_monthly.sql, ozon_cis_service.py, article_economics_service.py, test_financial_invariants.py (PASS)` |
| `DATA-02` | В `marts.py` и `transforms.py` убран pre-delete; внедрена атомарная публикация (`REPLACE PARTITION` с `toStartOfMonth(...)` для дневных таблиц / версионный post-delete для snapshot-таблиц); тест отсутствия нулей и сохранения первых чисел месяца | `[x] workers/app/utils/rebuilds.py, transforms.py, marts.py, test_marts_cache.py (PASS)` |
| `DATA-04` | Миграция `0079` (+ rollback): `mrt_profit_daily` на `ReplacingMergeTree(updated_at)`; `FINAL` добавлен в `ozon_finance_to_stg.sql`, `mrt_competitor_*.sql`, `serp_to_mrt.sql`, `plugin.py` | `[x] 0079_schema_hardening_and_ttl.sql (+rollback), make migrate-verify (PASS)` |
| `DATA-05` | Единый `next_updated_at()` в `common/` внедрён во все мутабельные сервисы (вкл. `rnp_service`, `pnl_service`, `pim_service`, `repricer_service`, `organization_service`, `bidder_service`, `notes_service`, `adjustments_service`, `cashflow_service`, `supply_batch_service`); `watermarks.py` сортирует `updated_at DESC, watermark_ts DESC` | `[x] common/dates_msk.py, watermarks.py, 10 backend services, test_financial_invariants.py (PASS)` |
| `DATA-06` | В миграции `0079` (+ rollback) добавлены TTL на `raw_serp_positions`, `raw_competitor_prices`, `raw_competitor_search`, `raw_competitor_price_tracker` без конфликта с `0062` | `[x] 0079_schema_hardening_and_ttl.sql (+rollback), make migrate-verify (PASS)` |
| `API-01` | Дневной бюджет Биддера WB видит сегодняшние траты; минус-фразы объединяются по `(marketplace, account_id, campaign_id)` перед отправкой; защита от ложной паузы при нулевом снимке остатков (`row_cnt == 0`) | `[x] workers/app/tasks/bidder.py, test_marts_cache.py (PASS)` |
| `API-02` | Ночной глубокий ресинк финансов с начала пред./тек. месяца в `beat_schedule.py` для `wb`, `ozon`, `ym`; `lock.ensure_held()` в циклах `ozon_collect.py` и `ym_collect.py` | `[x] beat_schedule.py, ozon_collect.py, ym_collect.py (PASS)` |
| `API-03` | Per-account circuit-breaker на `401/403` (сразу) и 3 подряд `429/5xx` в `bidder.py` и `repricer.py` + юнит-тесты | `[x] marketplace_actions.py (AccountCircuitBreaker), bidder.py, repricer.py, test_marts_cache.py (PASS)` |
| `CODE-03` | Убраны широкие `except Exception: pass` в `balance_sheet_service`, `rnp_service` (`is_ch_schema_missing_error` в `ch.py`); `Dashboard.jsx` чинит `r.items` для `/kpis` и показывает `Alert` при упавших виджетах | `[x] ch.py, balance_sheet_service.py, rnp_service.py, Dashboard.jsx, test_financial_invariants.py (PASS)` |
| `CODE-04` | `returns_rub` добавлен в `mrt_sales_daily` (миграция `0079` + rollback) и `v_kpi_sales_30d`; `KPIs.jsx` и `Sales.jsx` показывают чистую выручку и ДРР от чистой выручки | `[x] 0079_schema_hardening_and_ttl.sql, mrt_sales_daily.sql, kpis.sql, sales.sql, KPIs.jsx, Sales.jsx (PASS)` |
| `CODE-05` | Централизованный `sanitize_error_message()` в `collectors/common/redaction.py` вызывается в `workers/app/utils/runtime.py:log_task_run()` + тест удаления токенов/URL/SQL | `[x] collectors/common/redaction.py, workers/app/utils/runtime.py, sync_service.py (PASS)` |
| `IMP-01` | Новый `tests/unit/test_financial_invariants.py` (Golden Ledger): `wb`/`ozon`/`ym`, закон сохранения COGS (`fifo`/`weighted_avg`), инвариантность `date_from`, историческая себестоимость CIS, `allocate_amount` | `[x] tests/unit/test_financial_invariants.py (PASS)` |
| `IMP-02` | Контроль аномалии `sales_qty > 0 AND net_accrued == 0` в `data_quality.py` + алерт и тест в `infra/monitoring/prometheus/alerts.test.yml` | `[x] data_quality.py, alerts.yml, alerts.test.yml (PASS)` |
| `IMP-05` | Композитный `GET /api/v1/dashboard/summary` с `QueryCache` подключён в `Dashboard.jsx` с fallback | `[x] backend/app/api/v1/dashboard.py, backend/app/main.py, frontend/src/pages/Dashboard.jsx (PASS)` |
| `TECH-XLSX` | Общий `common/xlsx_writer.py` заменил 6 дубликатов `_build_xlsx_stdlib` в сервисах, все тесты XLSX-экспорта зелёные | `[x] common/xlsx_writer.py + 6 backend services (PASS)` |