# Аудит проекта BormoStats

> **Дата аудита:** 2026-12-22  
> **Режим проверки:** Строго Read-Only (код, схемы БД, конфигурации и работающие сервисы не изменялись)  
> **Охват:** Сквозной финансовый и технический аудит (`API маркетплейсов → raw → staging → mart / history → FastAPI backend → React UI → Автоматизация / Инфраструктура`) с проверкой паритета всех трёх площадок (`wb`, `ozon`, `ym`) и смешанного режима (`all`).

---

## 1. Executive Summary

В ходе сквозного аудита выявлено **33 подтверждённых дефекта и архитектурных риска** (плюс **10 точек роста и оптимизаций** в разделе 5). Наиболее критичные проблемы сосредоточены на стыках между слоями расчёта (`mrt_pnl_monthly` ↔ `DailyPnlService` ↔ `ArticleEconomics` ↔ `PnL.jsx`), в историчности и партионном учёте себестоимости (`COGS`), в обработке часовых поясов Wildberries (`+03:00` → `UTC`) и неатомарной перестройке витрин ClickHouse.

### Сводная таблица находок по критичности и доменам

| Приоритет | Финансы (`FIN`) | Данные и CH (`DATA`) | Интеграции и боты (`API`) | Код и UI (`CODE`) | Безопасность (`SEC`) | Итого дефектов | Улучшения (`IMP`, разд. 5) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **P0** (искажение денег / потеря данных / крит. уязвимость) | 7 | 1 | 0 | 0 | 1 | **9** | — |
| **P1** (серьёзный баг / сбой синка или UI / риск в проде) | 7 | 3 | 1 | 2 | 1 | **14** | — |
| **P2** (техдолг / пограничные баги / узкие места) | 1 | 1 | 1 | 2 | 2 | **7** | 6 |
| **P3** (косметика / мелкий рефакторинг / гигиена) | 0 | 1 | 1 | 1 | 0 | **3** | 4 |
| **Всего** | **15** | **6** | **3** | **5** | **4** | **33** | **10** |

### Топ-5 самых опасных проблем

1. **`[P0] FIN-01` — Противоречивый учёт рекламы между витриной P&L, дневным P&L и React UI:** в месячной витрине `mrt_pnl_monthly` реклама Ozon (`pay_per_click`) и взаимозачётная реклама WB вычитаются **дважды** (сначала внутри `net_accrued`, затем повторно из `mrt_ads_daily`), тогда как в `DailyPnlService` предоплатная реклама WB/ЯМ **вообще не вычитается** из прибыли, а `PnL.jsx` прибавляет `+ r.ads` к `net_accrued - cogs`, искусственно завышая маржинальную прибыль на сумму рекламного расхода.
2. **`[P0] DATA-01` — Сдвиг дат Wildberries на `-1` день (с переносом 1-го числа в прошлый месяц) и `+3 ч` скачок watermark:** парсеры `parse_wb_ads_daily`, `parse_funnel` и `parse_sales_report_lines` переводят московскую полночь `"2026-12-01T00:00:00+03:00"` в UTC (`2026-11-30 21:00`) и берут `.date()`, записывая все расходы и операции 1-го числа в предыдущий месяц и обнуляя сегодняшний расход для дневного лимита бюджета Биддера (`API-01`).
3. **`[P0] FIN-03` + `FIN-04` + `FIN-05` — Тройное искажение себестоимости (COGS):** (а) `cogs_resolver.py` в режиме `weighted_avg` нарушает закон сохранения стоимости партий при возвратах, создавая фантомную себестоимость; (б) FIFO/Weighted-Avg пересчитывается «с нуля» только на выбранном окне `[date_from, date_to]` без списания `qty_remaining` за прошлые месяцы и включает партии «В пути» (`in_transit`); (в) `mrt_pnl_monthly`, `mrt_profit_daily`, `PnlService`, `DailyPnlService` и `ozon_cis_service` игнорируют `dim_offer_cost_history`, переписывая прошлые периоды сегодняшней себестоимостью.
4. **`[P0] FIN-02` + `FIN-06` + `FIN-07` — Прямые ошибки знаков и налоговой базы в юнит-экономике:** прямая реклама `ad_direct_in_f` прибавляется с отрицательным знаком (занижая ДРР вплоть до отрицательных значений); 100% выкупов ЕАЭС/СНГ Ozon (`buyer_cis`) выпадают из расчётной налоговой базы УСН; строки WB `Сторно продаж` классифицируются как положительные продажи (удваивая оборот вместо сторнирования), а snake_case-строки WB тихо отбрасываются парсером `parse_sales_report_lines`.
5. **`[P0] SEC-01` + `[P1] DATA-02` — Межтенантная утечка данных в API плагина и неатомарная очистка витрин каждые 30 минут:** `/api/v1/plugin/product/{marketplace}/{product_id}` возвращает конкурентные данные и поисковые запросы без фильтра по `organization_id`/`account_id`, а фоновые задачи `_run_marts` / `_run_transform` выполняют синхронный `ALTER TABLE ... DELETE` по 15 таблицам до `INSERT`, оставляя UI, `QueryCache`, Биддер и Репрайсер с нулевыми продажами и остатками во время каждого пересчёта.

---

## 2. Финансовая математика и юнит-экономика

### `[P0] FIN-01`: Двойное вычитание рекламы Ozon/WB в `mrt_pnl_monthly`, пропуск предоплатной рекламы WB/ЯМ в `DailyPnlService` и завышение маржинальной прибыли в `PnL.jsx`
- **Где:** `workers/app/sql/marts/mrt_pnl_monthly.sql:108-128`, `collectors/ozon/parsers.py:501-515`, `backend/app/services/daily_pnl_service.py:102,157-179,931-933`, `frontend/src/pages/PnL.jsx:95-97`, `backend/app/services/rnp_service.py:1810,2508`
- **Проблема:** Сквозная цепочка P&L использует три несовместимых предположения о том, входит ли реклама в `net_accrued`:
  1. **Ozon и WB в `mrt_pnl_monthly.sql:124-128`:** в Ozon `/v1/finance/balance` кликовая реклама `pay_per_click` попадает в `amounts["other"]` (`collectors/ozon/parsers.py:512`) и уже уменьшает `net_accrued`. На WB взаимозачёт «ВБ.Продвижение» проходит через поле `deduction` в `raw_wb_sales_report` и также уменьшает `net_accrued`. Но `mrt_pnl_monthly.sql:124` делает исключение только для ЯМ (`greatest(ifNull(a.ads_cost_rub, 0) - if(k.marketplace = 'ym', ifNull(yna.ads_rub, 0), 0), 0)`), повторно вычитая `mrt_ads_daily.cost` из `gross_profit_rub` для `ozon` и `wb`.
  2. **WB и ЯМ в `DailyPnlService` (`daily_pnl_service.py:157-179, 932`):** сервис записывает `mrt_ads_daily` в `row["ads"]`, но на строке `932` считает `before_tax = r["net_accrued"] - cogs - r["external"]` — поле `r["ads"]` **не вычитается**. Если селлер оплачивает рекламу WB с карты/расчётного счёта (а не взаимозачётом из баланса) или реклама ЯМ ещё не попала в акт взаимозачёта, рекламный расход полностью пропадает из `operating_profit` и `net_profit`. Дополнительно для Ozon (`line 102`) в `ads` берётся только `-details['pay_per_click']`, теряя `promotion_with_cost_per_order` (оплата за заказ) и медийную рекламу.
  3. **React UI `PnL.jsx:95-96`:** фронтенд считает `totalGross = r.net_accrued - r.cogs + r.ads` и `totalOperating = r.net_accrued - r.cogs`, полагая, что `r.ads` уже вычтен внутри `r.net_accrued` на всех площадках. Для предоплатной рекламы WB/ЯМ (которой нет в `net_accrued`) прибавление `+ r.ads` увеличивает маржинальную прибыль на сумму рекламных затрат.
- **Контрпример:**
  - *Месячный P&L Ozon (`mrt_pnl_monthly`):* выручка за вычетом комиссий и логистики = `80 000 ₽`, CPC-реклама Ozon = `25 000 ₽` (`net_accrued = 55 000 ₽`), COGS = `30 000 ₽`. **Сейчас считает `operating_profit_rub = (55 000 - 30 000) - 25 000 = 0 ₽` → должно быть `25 000 ₽`**.
  - *Дневной P&L и `PnL.jsx` для WB (оплата рекламы с карты):* `net_accrued = 80 000 ₽`, COGS = `30 000 ₽`, реклама `mrt_ads_daily = 25 000 ₽`. **Сейчас `PnL.jsx` считает: Маржинальная прибыль = `80 000 - 30 000 + 25 000 = 75 000 ₽`, Операционная = `50 000 ₽` → должно быть: Маржинальная = `50 000 ₽`, Операционная = `25 000 ₽`**.
- **Влияние:** Систематическое искажение операционной и чистой прибыли на сумму рекламного бюджета (от `-100%` двойного вычета на Ozon/WB в месячной витрине до `+100%` пропуска расхода в дневном P&L на WB/ЯМ) и расхождение цифр между вкладками «Дашборд», «P&L», «РНП» и «Экономика».
- **Исправление:** Ввести единый для всех трёх площадок (`wb`, `ozon`, `ym`) расчёт двух явно разделённых величин: `ads_in_accrued_rub` (реклама, уже удержанная маркетплейсом внутри `net_accrued`) и `ads_external_wallet_rub = greatest(ads_total_rub - ads_in_accrued_rub, 0)`:
  ```python
  # Единый инвариант для mrt_pnl_monthly.sql, DailyPnlService и PnL.jsx (wb / ozon / ym):
  # net_accrued_before_ads = net_accrued + ads_in_accrued
  gross_profit_before_ads = (net_accrued + ads_in_accrued) - cogs
  ads_unaccounted = max(Decimal("0"), ads_total - ads_in_accrued)
  operating_profit = net_accrued - cogs - ads_unaccounted - opex_external
  # Проверка: gross_profit_before_ads - ads_total - opex_external == operating_profit
  ```
  Где `ads_in_accrued`:
  - **Ozon:** сумма всех рекламных статей внутри `raw_ozon_finance_balance` / `raw_ozon_finance_ops` (`pay_per_click`, `promotion_with_cost_per_order`, `brand_promotion` и `type_id` из `OZON_AD_DIRECT_IN_F_TYPE_IDS | OZON_MARKETING_TYPE_IDS`);
  - **WB:** сумма удержаний «ВБ.Продвижение» в `deduction` из `raw_wb_sales_report`;
  - **ЯМ:** сумма `ym_netting_ads` из `raw_ym_netting_report`.

---

### `[P0] FIN-02`: Инверсия знака прямой рекламы `ad_direct_in_f` занижает `total_ad_spend_rub` и `total_drr_pct` (вплоть до отрицательного ДРР)
- **Где:** `common/article_economics.py:141-145,357-358,456-457`
- **Проблема:** В `AccrualEconomics.fee()` (`line 357-358`) и `_add_xlsx_row()` (`line 456-457`) при обработке прямой рекламы на SKU (например, Ozon «Продвижение с оплатой за заказ» `type_id = 31` или «Продвижение бренда», где начисление `amt < 0`, например `-100.00 ₽`) в поле `promotion` расход записывается со знаком плюс (`-= amt` → `+100.00`), а в `ad_direct_in_f` — со знаком **минус** (`+= amt` → `-100.00`). Далее в `metric_row()` (`line 141`) положительный рекламный расход `mkt_val` и положительный `ext_ad` складываются с отрицательным `r["ad_direct_in_f"]`:
  `r["total_ad_spend_rub"] = mkt_val + r["ad_direct_in_f"] + ext_ad`.
- **Контрпример:** Выручка артикула = `1 000 ₽`, CPC-реклама (`mkt_val`) = `200 ₽`, продвижение с оплатой за заказ (`amt = -100 ₽`) = `100 ₽`, внешняя реклама (`ext_ad`) = `50 ₽`. **Сейчас считает `total_ad_spend_rub = 200 + (-100) + 50 = 150 ₽` (`total_drr_pct = 15%`), а без CPC и внешней рекламы считает `-100 ₽` (`total_drr_pct = -10%`) → должно быть `350 ₽` (`total_drr_pct = 35%`) и `100 ₽` (`total_drr_pct = 10%`)**.
- **Влияние:** Занижение совокупного рекламного расхода и ДРР по карточкам Ozon (и смешанного режима `all`) в юнит-экономике и Excel-экспорте; искажение решений по отключению убыточной рекламы.
- **Исправление:** Хранить `ad_direct_in_f` в той же положительной конвенции расходов, что и `promotion`, `mkt_val` и `ext_ad` (проверив знаки во всех местах чтения `ad_direct_in_f`, включая `Economics.jsx` и `article_economics.py`):
  ```python
  # common/article_economics.py:357-358
  if type_id in OZON_AD_DIRECT_IN_F_TYPE_IDS:
      self.rows[str(sku)]["ad_direct_in_f"] -= amt  # было += amt

  # common/article_economics.py:456-457
  if is_direct_ad:
      self.rows[key]["ad_direct_in_f"] -= total_amount  # было += total_amount
  ```

---

### `[P0] FIN-03`: Нарушение закона сохранения стоимости запасов в `cogs_resolver.py` при возврате в режиме `weighted_avg` и смешивание кабинетов в `sku_token`
- **Где:** `common/cogs_resolver.py:298-300,356-399,424-456`
- **Проблема:**
  1. В режиме `weighted_avg` при продаже списываются количества из партий по средневзвешенной цене пула `wa_cost`, но сами объекты `BatchLot` сохраняют свои исходные `unit_landed_cost_rub`. При возврате товара (`lines 430-446`) количество возвращается в партии через `stack.pop()` (LIFO — сначала в последнюю, как правило более дорогую партию!), тогда как из COGS вычитается средняя ставка `wa_cost`. В итоге суммарная стоимость остатка партий `sum(lot.qty_remaining * lot.unit_landed_cost_rub)` изменяется на `(lot.unit_landed_cost_rub - wa_cost) * restore_q`, нарушая фундаментальный бухгалтерский инвариант `Начальный запас + Закупки = Конечный запас + COGS`.
  2. Ключ `sku_token` (`line 299`: `(ev.marketplace, ev.offer_id or ev.product_id)`) не содержит `ev.account_id`. У селлера с двумя кабинетами на одной площадке несвязанные возвраты (`unlinked_return_stacks[sku_token]`) кабинета B восстанавливают партии кабинета A.
- **Контрпример:** Партия 1: `2 шт × 100 ₽ = 200 ₽`; Партия 2: `2 шт × 200 ₽ = 400 ₽` (весь закуп = `600 ₽`).
  - День 1: продажа `2 шт` (`wa_cost = 150 ₽`, списано по `1 шт` из Партии 1 и Партии 2, `COGS = +300 ₽`).
  - День 2: возврат `1 шт` по этому заказу → `stack.pop()` возвращает `1 шт` в Партию 2 (`200 ₽`), уменьшая COGS на `-150 ₽` (накопленный `COGS = 150 ₽`).
  - День 3: продажа всех оставшихся `3 шт` на складе → в пуле числится `1×100 + 2×200 = 500 ₽`, списывается `COGS = +500 ₽`.
  - При полном обнулении склада суммарно списано в себестоимость: **сейчас считает `150 + 500 = 650 ₽` → должно быть `600 ₽`** (фантомный убыток `+50 ₽` из воздуха).
- **Влияние:** Накопление фантомной себестоимости/прибыли на категориях с высокой долей возвратов (одежда, обувь) и расхождение стоимости складских остатков в Управленческом балансе с P&L.
- **Исправление:** В режиме `weighted_avg` вести пул запаса как единый агрегат `(pool_qty, pool_total_value)` на ключ `(marketplace, account_id, sku)` (или восстанавливать пропорционально долям исходного списания с переоценкой возвращённой единицы по `wa_cost`) и включить `ev.account_id` в `sku_token`:
  ```python
  # common/cogs_resolver.py:299
  sku_token = (ev.marketplace, ev.account_id or "", ev.offer_id or ev.product_id)
  # Для weighted_avg: при возврате restore_q единиц по ставке return_unit_cost
  # увеличивать стоимость пула ровно на restore_q * return_unit_cost:
  # new_unit_cost = (lot_qty * lot_cost + restore_q * return_unit_cost) / (lot_qty + restore_q)
  ```

---

### `[P0] FIN-04`: Зависимость FIFO / Weighted-Avg себестоимости от окна фильтра `date_from` и списание партий со статусом «В пути» (`in_transit`)
- **Где:** `backend/app/services/supply_batch_service.py:415-433`, `common/cogs_resolver.py:118-122`, `backend/app/services/pnl_service.py:406,471`, `backend/app/services/daily_pnl_service.py:1066,1117`, `backend/app/services/article_economics_service.py:3350-3497`
- **Проблема:**
  1. Поле `dim_supply_batch.qty_remaining` в БД не списывается по мере ежедневных продаж. При этом `PnlService`, `DailyPnlService` и `ArticleEconomicsService` загружают все партии с `batch_date <= stop`, но события продаж (`SaleEvent`) загружают **только внутри выбранного в UI периода `[start, stop]`**. В результате продажи, произошедшие до `start`, не уменьшают начальный остаток партий, и одна и та же старая партия повторно расходуется в каждом отдельно открытом месяце.
  2. `SupplyBatchService.load_lots_for_period` (`line 422`) и `_lot_specificity` (`cogs_resolver.py:121`) исключают только `stage == "written_off"`, допуская списание в продажи партий со статусом `stage == "in_transit"` (товар ещё едет из Китая/от поставщика и физически не мог быть продан).
- **Контрпример:** Партия 1 (`2026-09-01`, `100 шт × 100 ₽`), Партия 2 (`2026-10-01`, `100 шт × 200 ₽`). В сентябре продано `100 шт`, в октябре — `100 шт`. При открытии P&L за `01.09–31.10` себестоимость октября = `20 000 ₽` (Партия 2). При переключении фильтра дат только на октябрь (`01.10–31.10`) сентябрьские продажи не подаются в резолвер, и октябрь заново списывает Партию 1: **сейчас считает COGS октября = `10 000 ₽` → должно быть `20 000 ₽`**.
- **Влияние:** Прибыль одного и того же месяца меняется в зависимости от того, какой `date_from` выбрал пользователь в календаре; дешёвые или транзитные партии искажают маржинальность на всех трёх площадках.
- **Исправление:**
  1. Исключить `stage == "in_transit"` из доступных к списанию лотов (`AND stage NOT IN ('written_off', 'in_transit')`).
  2. Проигрывать продажи в `resolve_sales_cogs` начиная с `min(batch_date)` активных партий (`qty_remaining > 0`) до `stop`, агрегируя в отчёт только события с `event_date >= start` (а в целевой архитектуре — материализовать регистр движений партий `fct_inventory_ledger`, см. `IMP-08`):
  ```sql
  -- supply_batch_service.py:422
  WHERE organization_id = {org_id:String}
    AND is_deleted = 0
    AND stage IN ('warehouse', 'marketplace')
    AND qty_remaining > 0
    AND batch_date <= {up_to_date:Date}
  ```

---

### `[P0] FIN-05`: Протекание текущей себестоимости в прошлые периоды в витринах ClickHouse, P&L и выкупах СНГ (игнорирование `dim_offer_cost_history`)
- **Где:** `workers/app/sql/marts/mrt_pnl_monthly.sql:33-53`, `workers/app/sql/marts/mrt_profit_daily.sql:21-25`, `backend/app/services/pnl_service.py:463-464`, `backend/app/services/daily_pnl_service.py:293-295`, `backend/app/services/ozon_cis_service.py:110-137`, `backend/app/services/article_economics_service.py:302-305,327-339,3557`
- **Проблема:** Историческая таблица `dim_offer_cost_history` (`effective_day`) используется **только** в `ArticleEconomicsService` (и даже там для SKU, продававшихся только в СНГ без РФ-продаж, ветка `line 3596` не выполняется, а `resolve_cost` на `line 3557` вызывается с `on_day=None`). Витрины `mrt_pnl_monthly`, `mrt_profit_daily`, сервисы `PnlService`, `DailyPnlService` и `ozon_cis_service` берут последнюю цену из `dim_offer_cost` / `v_offer_cost` без привязки к дате продажи. Дополнительно в `mrt_pnl_monthly.sql` выручка агрегируется по дате финансового начисления (`mrt_finance_daily.day`), а COGS — по дате заказа/продажи (`stg_sales.event_ts`), нарушая принцип соответствия доходов и расходов (Matching Principle) на стыке месяцев.
- **Контрпример:** В октябре себестоимость артикула составляла `300 ₽` (`effective_day = 2026-10-01`), продано `100 шт`. 1 декабря закупочная цена выросла до `500 ₽` (`effective_day = 2026-12-01`). При просмотре октября в декабре вкладка «Экономика» показывает `COGS = 30 000 ₽`, а «Дашборд» (`DailyPnlService`) и «P&L» (`mrt_pnl_monthly`) **сейчас считают `50 000 ₽` → должно быть `30 000 ₽` во всех отчётах**.
- **Влияние:** Любое обновление справочника себестоимости задним числом переписывает историческую прибыль прошлых месяцев на Дашборде и в P&L и ломает сверку с вкладкой «Экономика».
- **Исправление:** Использовать point-in-time подстановку (`ASOF LEFT JOIN` в ClickHouse и передачу `on_day=sale_day` в Python-сервисах) по всем трём площадкам:
  ```sql
  -- Point-in-time подстановка себестоимости в SQL-витринах (mrt_profit_daily.sql / mrt_pnl_monthly.sql):
  ASOF LEFT JOIN (
    SELECT marketplace, account_id, offer_id, effective_day, cost_price_rub
    FROM dim_offer_cost_history FINAL
    WHERE is_deleted = 0
  ) AS ch
    ON ch.marketplace = s.marketplace
   AND ch.account_id = s.account_id
   AND ch.offer_id = s.offer_id
   AND s.day >= ch.effective_day
  ```

---

### `[P0] FIN-06`: Потеря 100% выкупов ЕАЭС/СНГ в расчётной налоговой базе Ozon (`_buyer_tax_base` и `DailyPnlService`)
- **Где:** `backend/app/services/pnl_service.py:1185-1231`, `backend/app/services/daily_pnl_service.py:360-459`, `common/article_economics.py:937-946`
- **Проблема:** Методы расчёта налоговой базы Ozon для незакрытых периодов (`PnlService._buyer_tax_base` и цикл в `DailyPnlService`) создают `AccrualEconomics()` с дефолтным `calc_version="v2"`, загружают отчёт о выкупах СНГ через `engine.add_buyouts(...)`, а затем суммируют только `r["buyer_revenue"]`. Однако в `AccrualEconomics.add_buyouts()` при `calc_version == "v2"` (`article_economics.py:944-946`) выручка выкупов записывается в `r["buyer_cis"]` и `r["revenue_cis"]`, тогда как `r["buyer_revenue"]` получает `Decimal(0)`.
- **Контрпример:** Продажи Ozon в РФ за текущий месяц = `1 000 000 ₽`, выкупы Ozon в страны ЕАЭС (`raw_ozon_cis_buyouts`) = `200 000 ₽`, ставка УСН = `6%`. **Сейчас считает налоговую базу `1 000 000 ₽` и налог `60 000 ₽` → должно быть база `1 200 000 ₽` и налог `72 000 ₽`** (занижение налога на `12 000 ₽`).
- **Влияние:** Систематическое занижение налога УСН и завышение чистой прибыли для всех селлеров Ozon с продажами в Беларусь, Казахстан, Армению и Кыргызстан.
- **Исправление:** Учитывать `buyer_cis` в налоговой базе в обоих сервисах:
  ```python
  # backend/app/services/pnl_service.py:1229
  return round_money(
      sum(
          (r["buyer_revenue"] + r.get("buyer_cis", Decimal(0)) for r in engine.rows.values()),
          Decimal(0),
      )
  )
  # backend/app/services/daily_pnl_service.py:457
  rows[k]["buyer"] += round_money(
      sum((r["buyer_revenue"] + r.get("buyer_cis", Decimal(0)) for r in engine.rows.values()), ZERO)
  )
  ```

---

### `[P0] FIN-07`: Инверсия знака «Сторно продаж» / «Сторно возвратов», фантомная выручка при `qty=0` и потеря snake_case-строк в финотчётах Wildberries
- **Где:** `common/article_economics.py:1167-1255`, `collectors/wb/parsers.py:674-712`, `backend/app/services/pnl_service.py:995-1010`, `backend/app/services/daily_pnl_service.py:499-515`
- **Проблема:**
  1. В еженедельном отчёте реализации WB (`reportDetailByPeriod`) операции сторнирования приходят с неотрицательными полями сумм и типом `supplier_oper_name = "Сторно продаж"` (где `doc_type_name` может быть `"Продажа"`) или `"Сторно возвратов"`. В `article_economics.py:1168-1174` условие `is_sale = ("продаж" in doc_type or "продаж" in oper_name) and not is_return` классифицирует `"Сторно продаж"` как **обычную положительную продажу** (`+seller_amount`, `+for_pay`), удваивая продажу вместо её отмены, а `"Сторно возвратов"` повторно вычитает как возврат. Та же ошибка в `collectors/wb/parsers.py:679` (`sign = -1.0 if doc_type == "Возврат" else 1.0`) и в SQL расчёта налоговой базы WB (`pnl_service.py:995-1010`).
  2. На строке `article_economics.py:1168` выражение `seller_amount = _money(row, "retail_price_withdisc_rub") * (qty or Decimal(1))` при `quantity = 0` (корректировочные и сервисные строки WB, где справочно заполнена `retail_price_withdisc_rub`) подставляет множитель `1`, начисляя фантомную выручку.
  3. В `collectors/wb/parsers.py:674-693` функция `parse_sales_report_lines` читает **только camelCase-ключи** (`rrdId`, `rrDate`, `forPay`, `deliveryService`, `paidStorage`, `paidAcceptance`), не используя `_pick` для snake_case (`rrd_id`, `rr_dt`, `ppvz_for_pay`, `delivery_rub`, `storage_fee`, `acceptance`), которые возвращает API WB v5 `/api/v5/supplier/reportDetailByPeriod` (и которые специально поддержаны в `article_economics.py:1132-1185`). При ответе в snake_case проверка `if not rrd_id or day is None: continue` **тихо отбрасывает 100% строк финансового отчёта WB**.
- **Контрпример:** Товар продан за `2 000 ₽` (`forPay = 1 600 ₽`), затем WB проводит `"Сторно продаж"` на `2 000 ₽` (`forPay = 1 600 ₽`). Фактическая выручка = `0 ₽`, к перечислению = `0 ₽`. **Сейчас считает: выручка = `4 000 ₽`, к перечислению = `3 200 ₽` → должно быть `0 ₽` и `0 ₽`** (а при snake_case-ответе `raw_wb_sales_report` получает `0` строк).
- **Влияние:** Завышение выручки, выплат и налоговой базы WB на удвоенную сумму всех сторно-операций или полная потеря финансового отчёта WB при snake_case формате v5 API.
- **Исправление:** Унифицировать маппинг ключей (`camelCase` + `snake_case`) и знаков операций WB во всех четырёх модулях:
  ```python
  is_storno = "сторно" in oper_name
  has_return = "возврат" in doc_type or "возврат" in oper_name
  has_sale = ("продаж" in doc_type or "продаж" in oper_name) and not has_return
  # Продажа: +1; Сторно продаж: -1; Возврат: -1; Сторно возвратов: +1
  if has_sale:
      sign = Decimal(-1) if is_storno else Decimal(1)
  elif has_return:
      sign = Decimal(1) if is_storno else Decimal(-1)
  else:
      sign = Decimal(0)
  seller_amount = (
      _money(row, "retail_price_withdisc_rub", "retailPriceWithdiscRub") * qty
  )  # без `or Decimal(1)`!
  ```

---

### `[P1] FIN-08`: Завышение налогов ИП на УСН «Доходы» (отсутствие вычета взноса 1% по ст. 346.21 НК РФ) и подмена произвольного периода на полный месяц в `Taxes.jsx`
- **Где:** `frontend/src/pages/Taxes.jsx:29-37,64-77,125`
- **Проблема:**
  1. В базовом режиме (`!taxEnabled`, `lines 67-70`) формула `const total = usn + over300k` **складывает** налог УСН 6% и дополнительный страховой взнос ИП 1% с дохода свыше 300 000 ₽. По п. 3.1 ст. 346.21 НК РФ ИП на УСН «Доходы» уменьшает исчисленный налог УСН на сумму страховых взносов (включая 1% свыше 300 000 ₽, вплоть до 100% налога для ИП без сотрудников и до 50% с сотрудниками). Кроме того, годовой порог `300 000 ₽` (ст. 430 НК РФ) применяется к любому открытому интервалу дат без учёта предельной базы взносов, а базой берётся `sales + returns` в ценах продавца вместо цен реализации покупателю (с СПП).
  2. При включённом налоговом профиле (`taxEnabled`, `lines 31-32, 74-75`) запрашиваются помесячные строки `/api/v1/pnl` от `monthStart(dateFrom)` до `dateTo`. Если выбран период `15.12.2026 – 21.12.2026` (7 дней), экран суммирует налог **за весь декабрь**, но подписывает карточку `За выбранный период 15.12.2026 – 21.12.2026`.
- **Контрпример:** ИП без сотрудников на УСН 6%, годовой доход = `5 300 000 ₽`. Исчисленный УСН 6% = `318 000 ₽`, взнос 1% свыше 300 тыс. = `50 000 ₽`. Взнос уменьшает УСН до `268 000 ₽`, совокупно к уплате (УСН + взнос 1%) = `318 000 ₽`. **Сейчас `Taxes.jsx:70` считает `368 000 ₽` → должно быть `318 000 ₽`** (переплата в расчёте `+50 000 ₽`).
- **Влияние:** Неверная оценка налоговых обязательств ИП и несоответствие суммы налога выбранному пользователем диапазону дат.
- **Исправление:** Для произвольных дат запрашивать `/api/v1/pnl/daily` (где налог уже распределён по дням выбранного периода), а для оценки взноса 1% ИП применять вычет `usnPayable = Math.max(0, usn - deductibleContributions)` с явной пометкой годового порога 300 000 ₽ и предельного лимита взносов по ст. 430 НК РФ.

---

### `[P1] FIN-09`: Занижение целевой цены и маржи в Репрайсере (`MODE_MARGIN`) из-за неучёта роста процентной комиссии маркетплейса с ценой
- **Где:** `workers/app/tasks/repricer.py:369-373`, `workers/app/sql/marts/mrt_price_current.sql:585-594`
- **Проблема:** В `mrt_price_current.sql:586-594` точка безубыточности вычисляется корректно с учётом процентной комиссии площадки `c = commission_pct / 100`: `breakeven_price = (cost + acquiring + logistics) / (1 - c)`, а рентабельность продаж определяется как `margin_pct = margin_rub / seller_price * 100`. Однако в Репрайсере при режиме «Целевая маржа» (`MODE_MARGIN`, `repricer.py:372`) цена считается как простая наценка на точку безубыточности:
  `price = snap.breakeven_price * (1 + max(0.0, rule.target_margin_percent) / 100)`.
  При повышении цены выше `breakeven_price` маркетплейс удерживает процентную комиссию `c` и с суммы наценки, а доля маржи считается от новой (более высокой) цены.
- **Контрпример:** `cost + acquiring + logistics = 600 ₽`, комиссия маркетплейса `commission_pct = 25%` (`breakeven_price = 600 / 0.75 = 800 ₽`). Селлер задаёт целевую маржу `target_margin_percent = 25%`.
  - **Сейчас Репрайсер ставит цену `800 × 1.25 = 1 000 ₽`**, при которой комиссия 25% = `250 ₽`, прибыль = `1 000 - 250 - 600 = 150 ₽`, фактическая `margin_pct = 15.0%`.
  - **Должно быть `1 200 ₽`**, при которой комиссия 25% = `300 ₽`, прибыль = `1 200 - 300 - 600 = 300 ₽`, фактическая `margin_pct = 300 / 1 200 = 25.0%` (сейчас прибыль с единицы занижена вдвое: `150 ₽` вместо `300 ₽`).
- **Влияние:** Автоматический Репрайсер на всех трёх площадках (`wb`, `ozon`, `ym`) выставляет заниженные цены, систематически недобирая целевую маржу на `30–50%`.
- **Исправление:** Передать `commission_pct` в `PriceSnapshot` и рассчитывать цену для целевой рентабельности продаж `m = target_margin_percent / 100` по точной формуле:
  ```python
  # workers/app/tasks/repricer.py:369-373
  c = max(0.0, (snap.commission_pct or 0.0) / 100.0)
  m = max(0.0, rule.target_margin_percent / 100.0)
  if not snap.breakeven_price or snap.breakeven_price <= 0:
      return PriceDecision(None, "no_cost")
  if c + m >= 0.98:
      return PriceDecision(None, "unreachable_target_margin")
  price = snap.breakeven_price * (1.0 - c) / (1.0 - c - m)
  ```

---

### `[P1] FIN-10`: Нарушение паритета площадок в `stg_sales.payout` / `mrt_profit_daily` для Яндекс Маркета и баг `actual > 0` при нулевом промо-тарифе
- **Где:** `workers/app/sql/transforms/ym_sales_to_stg.sql:30-53,106-162,231-241`, `workers/app/sql/transforms/wb_sales_to_stg.sql:46`, `workers/app/sql/transforms/ozon_sales_to_stg.sql:52`, `workers/app/sql/marts/mrt_profit_daily.sql:3-6,20-26`, `workers/app/sql/marts/mrt_price_current.sql:243`
- **Проблема:**
  1. По контракту `mrt_sales_daily` и `mrt_profit_daily` (`mrt_profit_daily.sql:3-6`) поле `payout` — это выплата за товар **до вычета логистики** (для WB берётся `forPay`, для Ozon — `sale_amount + commission`). Но в `ym_sales_to_stg.sql:234,239` из `payout` Яндекс Маркета **вычитается ещё и логистика** (`os.logistics`, `pt.logistics_rub`). В результате во всех отчётах на базе `mrt_sales_daily` / `mrt_profit_daily` (Продажи, ABC/XYZ, РНП по артикулам) прибыль ЯМ занижена относительно WB и Ozon на всю прямую логистику.
  2. В `ym_sales_to_stg.sql:113,131,156,231` и `mrt_price_current.sql:243` проверка фактической комиссии написана как `JSONExtract(c, 'actual', 'Nullable(Float64)') > 0` (и `os.fee > 0`), хотя в `article_economics_service.py:50,1791` этот баг уже исправляли на `IS NOT NULL`. Когда ЯМ предоставляет промо-комиссию `actual = 0` (0% за буст/акцию), SQL отбрасывает `0` и вычитает прогнозный `predicted` тариф.
  3. В `ym_sales_to_stg.sql:30-53` при fallback-расчёте цены из `raw_ym_finance` (`f.sale_amount / qty`) используется платёж покупателя после скидки баллами Плюса/соинвеста ЯМ, что занижает `seller_price`.
- **Контрпример:** Товар на ЯМ `1 000 ₽`, по акции `actual FEE = 0 ₽` (`predicted FEE = 150 ₽`), эквайринг `20 ₽`, логистика `100 ₽`. **Сейчас `ym_sales_to_stg.sql` считает `payout = 1 000 - (150 + 20 + 100) = 730 ₽` → по фактическим удержаниям с логистикой должно быть `880 ₽`, а по единому контракту `payout` до логистики (паритет с WB и Ozon) — `980 ₽`**.
- **Влияние:** Искажение сравнительной рентабельности площадок в мульти-маркетплейсном режиме (`all`) не в пользу Яндекс Маркета.
- **Исправление:** Заменить `> 0` на `IS NOT NULL` при чтении `actual` и `os.fee` в `ym_sales_to_stg.sql` и `mrt_price_current.sql`, а из формулы `stg_sales.payout` для ЯМ исключить `os.logistics` / `pt.logistics_rub` (либо выделять `logistics_rub` отдельной колонкой в `stg_sales` и `mrt_profit_daily` синхронно для всех трёх площадок `wb`, `ozon`, `ym`).

---

### `[P1] FIN-11`: Сброс погрешности округления на дни с нулевыми продажами и инверсия знака налога при отрицательной базе в `allocate_amount` / `allocate`
- **Где:** `common/finance.py:21-31`, `backend/app/services/daily_pnl_service.py:30-39,553-566`
- **Проблема:**
  1. Обе функции пропорционального распределения (`allocate_amount` и `allocate`) сбрасывают остаток округления на `parts[-1]` — безусловно последний элемент списка, даже если его вес `weights[-1] == 0`. В `DailyPnlService` (`line 555`) месячный налог распределяется по массиву всех календарных дней месяца; если в последний день месяца продаж не было (`buyer == 0`), день с нулевой выручкой получает ненулевой (иногда отрицательный!) налог.
  2. В `daily_pnl_service.py:32` стоит проверка `if not total:` вместо `if total <= 0:` и нет отсечения отрицательных дневных весов `max(w, 0)`. Если в день возврата база `buyer < 0` и сумма за окно `total < 0`, деление `w / total` инвертирует знаки: день возврата получает положительный налог больше 100% месячной суммы, а день продаж — отрицательный налог.
- **Контрпример:**
  - *Отрицательный вес:* сумма налога к распределению = `100.00 ₽`, база `buyer` по двум дням: День 1 (возврат) = `-100 ₽`, День 2 (продажа) = `+50 ₽` (`total = -50`). **Сейчас `allocate` считает `[+200.00 ₽, -100.00 ₽]` → должно быть `[0.00 ₽, +100.00 ₽]`**.
  - *Нулевой хвост:* `allocate_amount(Decimal("0.01"), [Decimal("1"), Decimal("1"), Decimal("0")])`. **Сейчас считает `[0.01, 0.01, -0.01]` → должно быть `[0.01, 0.00, 0.00]`**.
- **Влияние:** Артефакты отрицательных расходов/налогов в пустые дни и скачки дневного налога в месяцах с крупными возвратами на стыке периодов.
- **Исправление:** Нормализовать веса через `clean = [max(Decimal(0), w) for w in weights]`, проверять `if total <= 0: return [ZERO] * len(weights)` и относить копеечный остаток `amount - sum(parts)` на индекс **последнего элемента с `clean[idx] > 0`** (либо по методу наибольших дробных остатков Харе-Нимейера).

---

### `[P1] FIN-12`: Три противоречащих алгоритма ABC-классификации (исчезновение класса `A` для товаров с долей >80% и классификация по брутто-выручке до возвратов)
- **Где:** `workers/app/sql/marts/mrt_abc_xyz_daily.sql:14-56,60-68`, `common/article_economics.py:1975-1992`, `backend/app/services/abc_xyz_service.py:553-577`, `backend/app/services/article_economics_service.py:3924-3945`
- **Проблема:**
  1. В `mrt_abc_xyz_daily.sql:50-54` и `common/article_economics.py:1986-1990` порог `<= 0.80` проверяется по накопленной доле **после** добавления текущего артикула (`cum_share <= 80% → A, <= 95% → B, иначе C`). Если ведущий товар селлера формирует `85%` выручки, его накопленная доля на первом же шаге равна `0.85 > 0.80`, и он получает класс **`B`** (а при доле `96%` — класс **`C`**!), оставляя класс `A` полностью пустым. В то же время `abc_xyz_service.py:563` и `article_economics_service.py:3936` проверяют накопленную долю **до** добавления текущего товара (`running < denom * 0.80`), поэтому SQL-витрина (и читающий её генератор задач `insights.py`) расходится с UI.
  2. `mrt_abc_xyz_daily.sql` (и режим по выручке в `AbcXyzService`) строит ABC и XYZ-вариацию по `mrt_sales_daily.revenue` и `qty` — брутто-продажам **без вычета возвратов** (`returns_qty` / возвратной выручки).
- **Контрпример:** Портфель из двух SKU: SKU-1 = `85 000 ₽` (`85%`), SKU-2 = `15 000 ₽` (`15%`). **Сейчас `mrt_abc_xyz_daily.sql` и `common/article_economics.py` присваивают: SKU-1 = `B`, SKU-2 = `C` (товаров класса `A` = 0 шт.) → должно быть: SKU-1 = `A`, SKU-2 = `C`**.
- **Влияние:** Флагманские товары монобрендовых кабинетов попадают в класс `B`/`C` (получая неверные рекомендации в Инсайтах и РНП), а товары с 90% возвратов ошибочно попадают в класс `A`.
- **Исправление:** Выровнять SQL-витрину и `common/article_economics.py` по единому правилу накопленной доли **до** включения текущего элемента (`prev_cum_share < 0.80 → 'A'`, `< 0.95 → 'B'`, иначе `'C'`, при этом для `metric <= 0` всегда `'C'`) и считать чистую выручку/штуки за вычетом возвратов.

---

### `[P1] FIN-13`: Сдвиг темпа выполнения плана продаж (Pacing MTD) на `-1` день в `common/rnp_math.py` и рассинхрон ручного `plan_orders_qty`
- **Где:** `common/rnp_math.py:72-91,123-126`, `backend/app/services/rnp_service.py:1945,2047-2065`, `workers/app/tasks/bidder.py:800-835`
- **Проблема:**
  1. И `RnpService.get_monitoring` (`ref_date`), и Биддер (`_load_rnp_pace_gap`, `today`) загружают фактическую выручку `fact_mtd` за диапазон `BETWEEN plan_month AND as_of_date` **включительно** (т.е. за `as_of_date.day` дней). Однако `compute_pacing` (`rnp_math.py:124-125`) вычисляет долю прошедшего месяца как `elapsed_ratio = (as_of_date.day - 1) / days_in_month`, а остаток дней — как `days_in_month - (as_of_date.day - 1)`. В результате 1-го числа месяца `elapsed_ratio = 0%`, а в последний закрытый день месяца (`31.12`) `elapsed_ratio = 30/31 = 96.77%` и `remaining_days = 1` вместо `100%` и `0`.
  2. В `decompose_sales_plan` (`lines 82-85`) переданный пользователем `plan_orders_qty` перезаписывает только штуки заказов, не пересчитывая `plan_orders_rub`, `plan_revenue_rub` и `plan_ad_spend_rub`, нарушая связку воронки `orders_qty × avg_check = orders_rub`.
- **Контрпример:** План на декабрь (31 день) = `310 000 ₽` (`10 000 ₽/день`). По итогам 10 закрытых дней (`as_of_date = 2026-12-10`) факт `fact_mtd = 95 000 ₽` (`30.65%` плана за `10/31 = 32.26%` времени, реальное отставание `-1.61 п.п.`). **Сейчас `compute_pacing` считает `elapsed_ratio = 9/31 = 29.03%`, `pace_gap = +1.61%` (статус `"ahead"` — опережение!) и требуемый темп `215 000 / 22 = 9 772.73 ₽/дн` → должно быть `pace_gap = -1.61%` (`"behind_mild"`) и требуемый темп `215 000 / 21 = 10 238.10 ₽/дн`**. Кроме того, Биддер (`use_rnp_plan_pacing=True`) из-за ложного `pace_gap > 0` не включает догоняющий буст ставок.
- **Влияние:** Систематическое завышение выполнения плана на `3.2–3.6 п.п.` в РНП и задержка реакции Биддера на отставание от плана.
- **Исправление:** Для закрытой опорной даты `as_of_date` использовать `elapsed_days = as_of_date.day`:
  ```python
  # common/rnp_math.py:124-126
  elapsed_days = min(days_in_month, max(0, as_of_date.day))
  elapsed_ratio = elapsed_days / days_in_month
  remaining_days = max(0, days_in_month - elapsed_days)
  ```
  (Если `as_of_date == today` в середине незавершённых суток — либо брать закрытый `yesterday` как в `RnpService`, либо считать `elapsed_days` дробно по московскому часу `as_of_dt.day - 1 + as_of_dt.hour / 24`).

---

### `[P1] FIN-14`: Беззнаковое переполнение `toUInt32` (`4 294 967 295 шт`) в `mrt_profit_daily.sql` и потеря нераспределённых операций в `mrt_finance_daily_ozon.sql`
- **Где:** `workers/app/sql/marts/mrt_profit_daily.sql:27-28`, `workers/app/sql/marts/mrt_finance_daily_ozon.sql:23-28,89-93,124-128,176-202`
- **Проблема:**
  1. В `mrt_profit_daily.sql:27-28` агрегаты `toUInt32(sumIf(s.qty, s.is_return = 0))` и `toUInt32(-sumIf(s.qty, s.is_return = 1))` не обёрнуты в `greatest(..., 0)` (в отличие от `mrt_sales_daily.sql`, где миграция `0029_sales_math_fixes.sql` это уже чинила). При попадании сторно-строки с отрицательным `qty` и `is_return = 0` ClickHouse выполняет модульное переполнение `UInt32`.
  2. В `mrt_finance_daily_ozon.sql:176-202` секция нераспределённого остатка (`fulfillment_model = ''`) строится через `FROM raw_ozon_finance_balance b LEFT JOIN ops_attr_sum s` (тогда как в `mrt_finance_daily_wb.sql` используется `FULL OUTER JOIN`). Если за день уже загружены транзакции `raw_ozon_finance_ops`, но `raw_ozon_finance_balance` ещё не поступил (или недоступен по API), неатрибутированные к FBO/FBS услуги (хранение, подписка, кросс-докинг) за этот день полностью теряются. Там же `JSONExtractFloat(op.payload, 'delivery_charge')` возвращает `0` на строковых JSON-значениях сумм Ozon API.
- **Контрпример:** В день без новых продаж по артикулу прошла сторно-корректировка `qty = -1`, `is_return = 0`. **Сейчас `mrt_profit_daily.sql` записывает `units_sold = 4 294 967 295 шт` → должно быть `0 шт` (или знаковый `Int32 -1 шт`)**.
- **Влияние:** Катастрофический выброс количества проданных штук в `mrt_profit_daily` и занижение расходов Ozon за дни без сводного баланса.
- **Исправление:**
  ```sql
  -- workers/app/sql/marts/mrt_profit_daily.sql:27-28
  toUInt32(greatest(sumIf(s.qty, s.is_return = 0), 0)) AS units_sold,
  toUInt32(greatest(-sumIf(s.qty, s.is_return = 1), 0)) AS returns_qty
  ```
  В `mrt_finance_daily_ozon.sql` заменить `LEFT JOIN` в `bal_remainder` на `FULL OUTER JOIN` с нераспределёнными операциями `ops` и парсить строковые числа через `ifNull(toFloat64OrNull(JSONExtractString(op.payload, 'delivery_charge')), JSONExtractFloat(op.payload, 'delivery_charge'))`.

---

### `[P2] FIN-15`: Исчезновение процентов по займам при фильтрации P&L по площадке/модели и ложный `warn` в мосте сверки `Баланс ↔ P&L ↔ ДДС`
- **Где:** `backend/app/services/pnl_service.py:217-225,259,322`, `backend/app/services/balance_sheet_service.py:1298,1318-1326,1504-1565`
- **Проблема:** Проценты по кредитам (`_apply_loan_interest`) начисляются только в строку `marketplace=""` и отбрасываются при фильтрации P&L по конкретному маркетплейсу или `fulfillment_model` (без уведомления об исключённых общеорганизационных расходах). В `BalanceSheetService._build_reconciliation` мост `pnl_dds_bridge` сверяет `pnl_net_period` (куда входят начисленные проценты из финансового потока ДДС) только с `dds_operating_net + Δ(AR + Inventory - TaxPayable)` при захардкоженном `accounts_payable_rub = ZERO` (`line 1298`), из-за чего у любого селлера с займами сверка постоянно горит статусом `warn`.
- **Контрпример:** Операционный P&L = `100 000 ₽`, операционный ДДС = `100 000 ₽`, `ΔWC = 0 ₽`, начислены и уплачены проценты по кредиту = `15 000 ₽` (в ДДС они проходят по финансовой деятельности, в P&L уменьшают `net_profit_rub` до `85 000 ₽`). **Сейчас мост `pnl_dds_bridge` считает `expected = 85 000 ₽`, `actual = 100 000 ₽`, расхождение `-15 000 ₽` (`status = "warn"`) → расхождение должно быть `0 ₽` (`status = "ok"`)**.
- **Влияние:** Ложные предупреждения о расхождении управленческого баланса и скрытие стоимости заёмного капитала при анализе площадок.
- **Исправление:** В `pnl_dds_bridge` вычитать уплаченные проценты финансового потока (или корректировать на `Δ accrued_interest_payable`), а в фильтрованном P&L возвращать поле `excluded_org_expenses_rub` аналогично `excluded_unattributed_rub` в Юнит-экономике.

---

## 3. Хранилище ClickHouse, ETL и интеграции

### `[P0] DATA-01`: Сдвиг дат Wildberries на `-1` день (с переносом 1-го числа в прошлый месяц) из-за конвертации `+03:00 → UTC` и `+3 ч` скачок watermark продаж/заказов
- **Где:** `collectors/common/time.py:14-20`, `collectors/wb/parsers.py:25-32,42-43,85-86,248,405,676`, `workers/app/utils/collection.py:68-74,109`, `workers/app/tasks/wb_collect.py:209,572`
- **Проблема:**
  1. `parse_dt()` (`collectors/common/time.py:18-20`) переводит любой timestamp с часовым поясом в **UTC** (`dt.astimezone(UTC)`). Методы WB `/adv/v2/fullstats`, воронка и финансовые отчёты отдают московские даты в виде `"2026-12-01T00:00:00+03:00"`. В `parse_wb_ads_daily` (`line 405`), `parse_funnel` (`line 248`) и `parse_sales_report_lines` (`line 676`) вызов `_to_datetime(day_raw).date()` конвертирует `"2026-12-01T00:00:00+03:00"` в `2026-11-30 21:00:00 UTC` и извлекает дату **`2026-11-30`**.
  2. Напротив, `/api/v1/supplier/sales` и `/api/v1/supplier/orders` возвращают московское время **без оффсета** (`"2026-12-22T18:00:00"`). `parse_dt` помечает его как `18:00 UTC` и сохраняет в `sys_watermarks`. На следующем запуске `_format_date_from` (`wb/parsers.py:42-43`) вызывает `watermark.astimezone(MOSCOW_TZ)` (`18:00 UTC → 21:00 MSK`), сдвигая курсор запроса `dateFrom` на **3 часа вперёд** (при нулевом overlap теряется 3-часовое окно событий).
  3. В `wb_collect.py:209,572` и `collection.py:109` верхняя граница периода берётся через `datetime.now(UTC).date()`: ежедневно с `00:00` до `02:59 MSK` текущий московский день не запрашивается.
- **Контрпример:** Кампания WB потратила `15 000 ₽` **1 декабря 2026** (`"2026-12-01T00:00:00+03:00"`). **Сейчас `raw_wb_ads_daily` и `mrt_ads_daily` записывают эти `15 000 ₽` на `2026-11-30` (в ноябрьский P&L!) → должно быть `2026-12-01` (декабрь)**.
- **Влияние:** Все рекламные расходы, воронка и строки отчёта реализации WB с таймзоной `+03:00` смещены на сутки назад (искажая помесячные P&L и дневной ДРР), а за текущий день `raw_wb_ads_daily` всегда пуст, что отключает защиту дневного бюджета Биддера (`API-01`).
- **Исправление:** Для календарных дат российских площадок извлекать дату строго в `MOSCOW_TZ` (либо брать `str(raw)[:10]` до конвертации в UTC), а naive-строки `lastChangeDate` WB парсить сразу с `MOSCOW_TZ`:
  ```python
  # collectors/wb/parsers.py
  def _to_moscow_date(value: Any) -> date | None:
      if isinstance(value, str) and len(value) >= 10 and value[4] == "-" and value[7] == "-":
          try:
              return date.fromisoformat(value[:10])
          except ValueError:
              pass
      dt = _to_datetime(value)
      return dt.astimezone(MOSCOW_TZ).date() if dt else None


  def _parse_wb_naive_msk(value: str) -> datetime:
      dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
      if dt.tzinfo is None:
          dt = dt.replace(tzinfo=MOSCOW_TZ)
      return dt.astimezone(UTC)
  ```

---

### `[P1] DATA-02`: Пустые витрины («torn reads») каждые 30 минут из-за синхронного `ALTER TABLE ... DELETE` перед `INSERT`
- **Где:** `workers/app/tasks/marts.py:69-108`, `workers/app/tasks/transforms.py:56-96`
- **Проблема:** Каждые 30 минут `_run_transform` и `_run_marts` сначала синхронно (`mutations_sync = 2`) выполняют `ALTER TABLE <tbl> DELETE WHERE day >= ...` за окно 14–60 дней (или до 730 дней при бэкфилле) по 15 таблицам `stg_*` и `mrt_*`, и только затем последовательно запускают `INSERT SELECT`. На всё время выполнения SQL-запросов (а при падении задачи посередине — до следующего успешного запуска!) витрины пусты за последние 2 месяца. Если в этот момент приходит запрос UI, `QueryCache` кэширует пустой ответ на 300 секунд (`bump_generation` вызывается только в самом конце `_run_marts`), а правила автоматизации (`no_sales_7d`, `low_stock`) и Биддер видят `0` продаж и `0` остатков. Кроме того, 48 циклов тяжёлых мутаций `DELETE` в сутки создают избыточную нагрузку на диски и фоновые мерджи ClickHouse.
- **Влияние:** Мигающие нули на Дашборде/Продажах/КПИ, ложные срабатывания алертов/авто-пауз кампаний и деградация I/O ClickHouse.
- **Исправление:** Распространить уже реализованный для `mrt_price_current` (`marts.py:45-56`) паттерн версионной вставки (или атомарной подмены партиций `REPLACE PARTITION` из временной staging-таблицы) на все `stg_*` и `mrt_*`:
  ```sql
  -- Атомарная замена партиций без окна пустых данных и без тяжёлых DELETE-мутаций:
  CREATE TEMPORARY TABLE tmp_mrt_sales_daily AS mrt_sales_daily;
  INSERT INTO tmp_mrt_sales_daily SELECT ...;
  -- Для каждой затронутой партиции YYYYMM:
  ALTER TABLE mrt_sales_daily REPLACE PARTITION '202612' FROM tmp_mrt_sales_daily;
  ```

---

### `[P1] DATA-03`: Дефолтный часовой пояс `TZ=Europe/Warsaw` (с зимним/летним временем DST) в ClickHouse и Backend искажает разрез суток `toDate()`
- **Где:** `infra/docker/docker-compose.yml:67`, `backend/app/core/config.py:26`, `workers/app/sql/transforms/ozon_finance_to_stg.sql:23-34`
- **Проблема:** В `docker-compose.yml:67` для контейнера `clickhouse` и в `backend/app/core/config.py:26` задан дефолт `TZ=${TZ:-Europe/Warsaw}` (`UTC+1` зимой / `UTC+2` летом). В ClickHouse все колонки `DateTime` без явного аргумента таймзоны интерпретируются в локальной таймзоне сервера (`Europe/Warsaw`), тогда как `as_ch_datetime()` в Python записывает naive-строки в **UTC**, а `parse_finance_accruals` — naive московскую полночь `00:00:00`. В результате вызовы `toDate(ts)` без второго аргумента `'Europe/Moscow'` (например, `ozon_finance_to_stg.sql:29-30`) режут сутки со сдвигом `+1/+2` часа от UTC вместо `+3` часов МСК и меняют поведение в дни перевода стрелок DST.
- **Влияние:** Смещение вечерних операций (`22:00–23:59 MSK`) на соседние сутки и неоднозначность timestamps в переходные сутки DST.
- **Исправление:** Зафиксировать для контейнера ClickHouse `TZ=UTC` (чтобы naive `DateTime` строго соответствовал UTC из `as_ch_datetime()`), а во всех бизнес-витринах РФ-маркетплейсов явно указывать `toDate(event_ts, 'Europe/Moscow')` и дефолт `app_timezone = "Europe/Moscow"` в `config.py`.

---

### `[P1] DATA-04`: Хранение всех денежных сумм в `Float64`/`Float32`, отсутствие колонки версии `ReplacingMergeTree` в `mrt_profit_daily` и пропуски `FINAL`
- **Где:** `warehouse/migrations/0067_fulfillment_model_analytics_parity.sql:16-175`, `0076_supply_batches_landed_cost.sql:12-29`, `0077_cashflow_calendar_and_loans.sql:1-88`, `0078_balance_sheet_snapshots.sql:1-39`, `workers/app/sql/transforms/ozon_finance_to_stg.sql:31`, `workers/app/sql/marts/mrt_competitor_daily.sql:16`, `workers/app/sql/transforms/serp_to_mrt.sql:13`
- **Проблема:**
  1. Все денежные колонки (`revenue`, `payout`, `cost_price_rub`, `net_accrued`, `amount_rub`, `unit_landed_cost_rub`, балансовые статьи) объявлены как `Float64` (а проценты маржи — `Float32`). При агрегации десятков тысяч строк IEEE-754 накапливает ошибку `±0.01..0.05 ₽`, способную пробивать жёсткие пороги сверки `abs(diff) <= 0.01`.
  2. Таблица `mrt_profit_daily` (`0067:122`) создана как `ENGINE = ReplacingMergeTree` **без версионной колонки `updated_at`**, из-за чего порядок дедупликации зависит от физического порядка вставок.
  3. Подзапросы `FROM raw_ozon_finance_ops` (`ozon_finance_to_stg.sql:31`), `raw_competitor_prices` (`mrt_competitor_daily.sql:16`), `raw_serp_positions` (`serp_to_mrt.sql:13`) и `backend/app/api/v1/plugin.py:39,58` читают `ReplacingMergeTree`-таблицы **без `FINAL`**, удваивая строки при повторном инжесте до фонового мерджа.
- **Влияние:** Дублирование сумм в `stg_finance` Ozon и конкурентных витринах между фоновыми слияниями кусков и копеечный дрейф при сверках.
- **Исправление:** Добавить `FINAL` во все перечисленные `SELECT` из `ReplacingMergeTree`, добавить версионную колонку `updated_at DateTime64(3, 'UTC')` в `mrt_profit_daily`, а денежные поля новых и перестраиваемых таблиц мигрировать на `Decimal(18, 2)` (ставки/штучную себестоимость — `Decimal(18, 4)`).

---

### `[P1] API-01`: Отключение дневного лимита бюджета Биддера на WB (`daily_spend_rub = 0`), ложные авто-паузы и перезапись минус-фраз в мульти-SKU кампаниях
- **Где:** `workers/app/tasks/bidder.py:438-475,613-654,1214-1246`, `common/bidder_engine.py:615-645`
- **Проблема:**
  1. **Неработающий предохранитель дневного бюджета на WB:** `_load_funnel_observations` (`bidder.py:451-462`) запрашивает расход за сегодня (`w = 1`, `day BETWEEN today AND today`) из `raw_wb_ads_daily FINAL`. Из-за бага `DATA-01` сегодняшний расход WB записан за `today - 1`, поэтому за `today` запрос всегда возвращает `0.0 ₽`, и защита `daily_budget_exhausted` на WB не срабатывает в течение всего дня.
  2. **Смешивание расхода всей кампании WB на каждый артикул:** запрос к `raw_wb_ads_daily` (`line 454`) фильтрует только по `account_id` и `campaign_id` без `nm_id` (`product_id`), приписывая расход и клики всей мульти-артикульной кампании каждому отдельному правилу SKU.
  3. **Гонка минус-фраз и ложные паузы по остаткам:** если к одной кампании `campaign_id` привязано несколько SKU-правил, вызов `wb.set_minus_phrases(cid, phrases)` в цикле по правилам перезаписывает список минус-фраз всей кампании последним правилом; а во время 30-минутного `ALTER TABLE mrt_stock_daily DELETE` (`DATA-02`) `_load_turnover_days` получает `stock = 0` при `sold_30d > 0` (`turnover_days = 0.0 < min_stock_days_guard`) и ошибочно ставит живые кампании на паузу.
- **Влияние:** Риск бесконтрольного перерасхода дневного рекламного бюджета WB и внезапной остановки прибыльных кампаний во время пересчёта витрин.
- **Исправление:** Исправить дату в `parse_wb_ads_daily` (`DATA-01`), фильтровать статистику SKU по `nm_id` (с отдельным агрегатом по всей `campaign_id` только для проверки общего `daily_budget_rub`), объединять минус-фразы на уровне `campaign_id` перед отправкой в WB API и блокировать запуск `bidder_evaluate` / `repricer_evaluate` во время пересчёта витрин (либо после перехода на атомарный `REPLACE PARTITION` в `DATA-02`).

---

### `[P2] DATA-05`: Секундная точность `DateTime` в `ReplacingMergeTree(updated_at)` и `sys_watermarks` приводит к потере быстрых правок/удалений
- **Где:** `warehouse/migrations/0001_init.sql:11-18`, `workers/app/utils/watermarks.py:29-35,55-76`, `backend/app/services/rnp_service.py:415-465`, `backend/app/services/pnl_service.py:85-115`
- **Проблема:** В `SupplyBatchService` и `CashflowService` уже внедрён монотонный сдвиг `_next_updated_at` (`+1 сек`), но в `sys_watermarks`, `dim_sales_plan` (`RnpService`), `dim_additional_expense` (`PnlService`), `dim_product_notes` и `dim_economics_adjustments` используется секундный `DateTime` с `utc_now()`. Если пользователь или API создаёт и тут же редактирует/удаляет запись в пределах одной секунды, обе версии имеют одинаковый `updated_at`, и `ReplacingMergeTree(updated_at) FINAL` может сохранить старую (неудалённую) строку. В `watermarks.py:29-35` чтение `SELECT watermark_ts FROM sys_watermarks WHERE ... ORDER BY updated_at DESC LIMIT 1` выполняется без `FINAL` и без вторичной сортировки `watermark_ts DESC`.
- **Влияние:** «Воскрешение» удалённых расходов/планов РНП при быстрых операциях и повторное чтение старого watermark.
- **Исправление:** Перевести `updated_at` в мутабельных справочниках на `DateTime64(3, 'UTC')` (или вынести общий хелпер `monotonic_updated_at` в `common/`), а в `watermarks.py` использовать `ORDER BY updated_at DESC, watermark_ts DESC LIMIT 1`.

---

### `[P2] API-02`: Короткое окно инкрементальной дозагрузки финансов (`3` дня Ozon, `7` дней WB) теряет задние корректировки + отсутствие `lock.ensure_held()` в циклах Ozon
- **Где:** `workers/app/tasks/ozon_collect.py:48,74,475-491,599-610`, `workers/app/tasks/wb_collect.py:55`
- **Проблема:** Ozon корректирует начисления и компенсации задним числом вплоть до закрытия месяца (до 5-го числа следующего месяца, т.е. глубиной до 35 дней), а WB выпускает еженедельные закрывающие отчёты реализации и удержания с лагом 7–21 день. При `FINANCE_LOOKBACK_DAYS = 3` (Ozon) и `7` (WB) ретроспективные корректировки прошлых недель не подтягиваются без ручного бэкфилла. Кроме того, в длинных по-дневных циклах `ozon_collect.py:475-491, 599-610` не вызывается `lock.ensure_held()` (в отличие от `wb_collect.py:231`).
- **Влияние:** Постепенное накопление расхождений между BormoStats и закрывающими актами маркетплейсов за прошлые недели месяца.
- **Исправление:** Добавить ежедневный ночной «глубокий ресинк финансов» с начала предыдущего месяца (до 6-го числа текущего месяца) и с начала текущего месяца (после 6-го числа) на всех трёх площадках (`wb`, `ozon`, `ym`), а в циклы `ozon_collect.py` и `ym_collect.py` добавить `lock.ensure_held()`.

---

### `[P3] DATA-06`: Отсутствие TTL и политик хранения для быстрорастущих таблиц `raw_serp_positions`, `raw_competitor_*`, `sys_task_runs` и `sys_marketplace_actions`
- **Где:** `warehouse/migrations/0001_init.sql:20-35`, `0011_marketplace_actions.sql`, `0041_competitors.sql`, `0072_bidder_v2.sql`
- **Проблема:** Сырые JSON-снимки поисковой выдачи (`raw_serp_positions`), конкурентов и технические логи запусков воркеров (`sys_task_runs`, каждые 5–15 минут) хранятся бессрочно без `TTL` в ClickHouse.
- **Влияние:** Неограниченный рост диска и замедление бэкапов `scripts/backup.sh`.
- **Исправление:** Настроить `TTL search_ts + INTERVAL 90 DAY DELETE` для сырых SERP-снимков и `TTL started_at + INTERVAL 180 DAY DELETE` для `sys_task_runs` (сохраняя агрегированные дневные витрины бессрочно).

---

### `[P3] API-03`: Отсутствие автоматического circuit-breaker для кабинета при серии ошибок `401/403/429` в очереди действий Биддера и Репрайсера
- **Где:** `workers/app/tasks/bidder.py:1145-1180`, `workers/app/tasks/repricer.py:560-630`
- **Проблема:** При протухании токена с правами записи (`401/403`) или жёстком бане по rate-limit каждый SKU-правило в том же прогоне продолжает стучаться в API маркетплейса, расходуя `budget` действий и генерируя лавину `STATUS_FAILED` записей в `sys_marketplace_actions`.
- **Влияние:** Лишняя нагрузка на API кабинета и риск продления блокировки токена со стороны маркетплейса.
- **Исправление:** Ввести per-account circuit-breaker на время прогона (прерывать отправку дальнейших write-запросов для данного `(marketplace, account_id)` сразу после первого `401/403` или серии из 3 подряд `429/5xx`).

---

## 4. Код, архитектура, безопасность и фронтенд

### `[P0] SEC-01`: Нарушение межтенантной изоляции данных (Broken Multi-Tenant Isolation) в `/api/v1/plugin/product/{marketplace}/{product_id}`
- **Где:** `backend/app/api/v1/plugin.py:13-81`
- **Проблема:** Эндпоинт браузерного расширения принимает `auth: ViewerAuth`, но ни один из трёх SQL-запросов к ClickHouse (`raw_competitor_products`, `raw_competitor_prices`, `raw_competitor_search`) **не фильтрует данные по `auth.organization_id` или принадлежащим организации `account_id`** (к тому же запросы на строках `39` и `58` выполняются без `FINAL`).
- **Влияние:** Любой авторизованный пользователь организации B (даже с ролью `viewer`), передав `marketplace` и `product_id`, получает отслеживаемые поисковые запросы (`query`), позиции и историю мониторинга конкурентов организации A.
- **Исправление:** Проверять принадлежность/доступ через `dim_competitor_tracking` / `dim_account` текущей `auth.organization_id` во всех трёх запросах и добавить `FINAL`:
  ```sql
  -- Обязательный фильтр изоляции тенанта для всех запросов в backend/app/api/v1/plugin.py:
  WHERE marketplace = {mp:String}
    AND product_id = {pid:String}
    AND account_id IN (
      SELECT account_id FROM dim_account FINAL
      WHERE organization_id = {org_id:String} AND marketplace = {mp:String} AND is_active = 1
    )
  ```

---

### `[P1] SEC-02`: Внутренний SSRF и DNS-rebinding в BormoBridge (`BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=True` по умолчанию)
- **Где:** `backend/app/core/config.py:139-141`, `common/bridge.py:131-169`, `backend/app/services/bridge_service.py:217-220`, `common/env_validation.py`
- **Проблема:** Настройка `bridge_allow_private_targets` по умолчанию равна `True` даже в `production` (в отличие от `webhook_allow_private_targets`, проверка которой есть в `common/env_validation.py`, для `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS` проверка на старте отсутствует). При `allow_private=True` функция `validate_bridge_peer_url` (`common/bridge.py:157`) пропускает блок DNS-резолвинга `if not allow_private:` и разрешает произвольные внутренние адреса Docker-сети (`http://clickhouse:8123`, `http://redis:6379`, `http://127.0.0.1:8000`), а также обход проверки метаданных облака `169.254.169.254` через любой DNS-ребиндинг домен (например, `169.254.169.254.nip.io`). Кроме того, HTTP-клиент в `bridge_service.py` не пинит проверенный IP-адрес (в отличие от `PinnedHTTPConnection` в `workers/app/tasks/webhooks.py`).
- **Влияние:** Администратор тенанта через настройку peer URL BormoBridge может сканировать и отправлять запросы во внутреннюю сеть контейнеров (`private`) и cloud metadata endpoint хоста.
- **Исправление:** Изменить дефолт `bridge_allow_private_targets: bool = False`, добавить блокирующую проверку в `collect_backend_startup_issues` для `APP_ENV=production`, всегда резолвить DNS для блокировки `169.254.0.0/16` и loopback независимо от флага `allow_private` и использовать IP-pinning из `webhooks.py`.

---

### `[P1] CODE-01`: Потоконебезопасное совместное использование одного экземпляра `clickhouse_connect.driver.Client` между потоками FastAPI
- **Где:** `backend/app/core/deps.py:80-108`, `backend/app/db/ch.py:26-54`
- **Проблема:** Синхронные (`def`) роуты FastAPI выполняются конкурентно в threadpool (до 40 потоков) и получают через `Depends(get_ch_client)` **один и тот же** глобальный объект `request.app.state.ch_client`. Согласно архитектуре `clickhouse-connect`, экземпляр `Client` хранит мутабельное состояние сессии и словаря настроек и **не является потокобезопасным** при параллельных запросах (особенно когда часть вызовов передаёт `settings={"mutations_sync": 2}` или `{"join_use_nulls": 1}`).
- **Влияние:** Риск гонок настроек запросов, повреждённых ответов или спорадических исключений `OperationalError` / `ProgrammingError` при одновременной работе нескольких пользователей или вкладок Дашборда (где `Dashboard.jsx` стреляет 8 параллельными запросами одновременно).
- **Исправление:** Использовать общий пул HTTP-соединений `urllib3.PoolManager` (`pool_mgr`), но создавать лёгкий экземпляр `Client` в `threading.local()` (или на запрос):
  ```python
  # backend/app/db/ch.py
  _THREAD_LOCAL = threading.local()
  _SHARED_POOL = clickhouse_connect.driver.httputil.get_pool_manager(maxsize=32)


  def get_thread_ch_client() -> Client:
      client = getattr(_THREAD_LOCAL, "client", None)
      if client is None:
          client = clickhouse_connect.get_client(..., pool_mgr=_SHARED_POOL)
          _THREAD_LOCAL.client = client
      return client
  ```

---

### `[P1] CODE-02`: Аварийное падение экрана «Экономика» (`ReferenceError` из-за Temporal Dead Zone `taxDisabled`) при фильтрации артикулов
- **Где:** `frontend/src/pages/Economics.jsx:239,244-273`
- **Проблема:** Функция `enrichRow` на строке `239` обращается к `const taxDisabled` (`tax_mode_label: data?.tax_mode || (taxDisabled ? 'До налога' : 'С налогом')`). Сразу ниже, на строках `244–272`, хук `useMemo` для `filteredTotal` синхронно во время рендера вызывает `enrichRow({...})`, тогда как сама константа `const taxDisabled = ...` объявлена только на строке **`273`**. Когда пользователь включает поиск или любой числовой фильтр (`hasActiveSkuFilter === true`) и `data?.tax_mode` не заполнен, обращение к `taxDisabled` до строки `273` попадает в Temporal Dead Zone и выбрасывает `ReferenceError: Cannot access 'taxDisabled' before initialization`, роняя всё React-дерево страницы.
- **Влияние:** Белый экран / краш вкладки «Экономика» при поиске или фильтрации товаров.
- **Исправление:** Перенести объявление `const taxDisabled = !data?.tax_enabled || data?.tax_status === 'disabled';` выше функции `enrichRow` (перед строкой `214`):
  ```javascript
  // frontend/src/pages/Economics.jsx:213
  const taxDisabled = !data?.tax_enabled || data?.tax_status === 'disabled';
  const enrichRow = (r) => { ... };
  ```

---

### `[P2] SEC-03`: Доверие `--forwarded-allow-ips "*"` в Uvicorn, отсутствие `zone=sensitive` на `/api/v1/auth/login` в Nginx и биндинг `0.0.0.0`
- **Где:** `infra/docker/docker-compose.yml:32-33,195-197`, `infra/nginx/templates/bormostats.conf.template:47,55-63`, `backend/app/core/ratelimit.py:139`
- **Проблема:**
  1. Хотя внешний `nginx` перезаписывает `proxy_set_header X-Forwarded-For $remote_addr;`, сам контейнер `backend` запущен с `--forwarded-allow-ips "*"` (`docker-compose.yml:33`), доверяя заголовку `X-Forwarded-For` от любого контейнера в сетях `private` и `ops`.
  2. В `bormostats.conf.template:55` строгий nginx rate-limit `zone=sensitive` покрывает `^/api/v1/(admin|organizations|users|integrations)`, но **не включает `/api/v1/auth/`** (`/login`, `/refresh`), оставляя их в широкой зоне `api` (`30 req/s`, `burst=40`).
  3. Порты прокси `18080`/`18443` по умолчанию опубликованы на все сетевые интерфейсы хоста (`0.0.0.0`), а не `127.0.0.1` (`${BIND_HOST:-127.0.0.1}:18443:8443`).
- **Влияние:** Ослабленная эшелонированная защита эндпоинта аутентификации и лишняя сетевая экспозиция портов контейнера `proxy`.
- **Исправление:** Добавить `auth` в regex `location ~ ^/api/v1/(auth|admin|organizations|users|integrations)(/|$)` в `bormostats.conf.template`, ограничить `--forwarded-allow-ips` подсетью Docker-прокси и привязать дефолтный `BIND_HOST` к `127.0.0.1` (если перед сервисом стоит хостовый reverse-proxy) или явно задокументировать внешний интерфейс.

---

### `[P2] SEC-04`: Реальные финансовые выгрузки селлера вне `.gitignore`, блокирующий `redis-cli SAVE` в `backup.sh` и опциональность GPG-шифрования бэкапов
- **Где:** `.gitignore:1-50`, `BormoStats_Ozon_2026-12-13/`, `backups/certs-dev-20260930/tls.key`, `scripts/backup.sh:33-46`
- **Проблема:**
  1. В корне рабочей директории находится папка `BormoStats_Ozon_2026-12-13/` с реальными финансовыми CSV/XLSX выгрузками селлера, которая **не покрыта правилами `.gitignore`** — случайный `git add .` приведёт к коммиту коммерческих данных. В `backups/certs-dev-20260930/tls.key` на диске также лежит приватный ключ dev-сертификата.
  2. Скрипт `scripts/backup.sh:34` выполняет синхронную команду `redis-cli SAVE` вместо фонового `BGSAVE`, полностью блокируя однопоточный Redis (сессии, rate-limit, брокер задач Celery и локи сборщиков) на время сброса дампа на диск.
  3. Если переменная `BACKUP_GPG_RECIPIENT` не задана, `scripts/backup.sh` сохраняет полный дамп ClickHouse (включая таблицы пользователей и ключей) в незашифрованный `.tar.gz`.
- **Влияние:** Риск утечки финансовых данных при git-операциях и подвисание Redis/Celery во время резервного копирования в продакшене.
- **Исправление:** Добавить `BormoStats_*/`, `*.xlsx`, `*.csv` (кроме тестовых фикстур `tests/fixtures/`) в `.gitignore`, заменить `SAVE` на `BGSAVE` с ожиданием изменения `LASTSAVE` и требовать обязательный `BACKUP_GPG_RECIPIENT` (или `--allow-unencrypted` только для dev).

---

### `[P2] CODE-03`: Подавление исключений (`except Exception: pass` / `.catch(() => [])`) в финансовых сервисах и `Dashboard.jsx` маскирует сбои БД под `0 ₽`
- **Где:** `backend/app/services/pnl_service.py:291,445,457,477,550,586,700`, `backend/app/services/ozon_cis_service.py:30,39,97,140`, `backend/app/services/balance_sheet_service.py:295-305`, `frontend/src/pages/Dashboard.jsx:63-73`
- **Проблема:** Десятки запросов к ClickHouse в `PnlService`, `ozon_cis_service`, `BalanceSheetService` и `RnpService` обёрнуты в `try ... except Exception:` с тихим возвратом пустого списка `[]` или `ZERO` без перевода ответа в статус `incomplete`/`error`. Аналогично на фронтенде `Dashboard.jsx:63-73` оборачивает 9 из 10 API-запросов в `.catch(() => [])`, а запрос `/api/v1/kpis` (`line 66`) даже не распаковывает `r.items`. При таймауте ClickHouse (`max_execution_time = 30s`), ошибке сети или `503` пользователь видит «успешный» Дашборд и P&L с `0 ₽` выручки, `0 ₽` процентов по займам, `0 ₽` выкупов СНГ или `0 ₽` дебиторки без единого предупреждения.
- **Влияние:** Принятие неверных управленческих решений на основе неполных (обнулённых из-за ошибки запроса) финансовых цифр.
- **Исправление:** Перехватывать `MissingTable` отдельно (только для опциональных таблиц старых миграций), а любые таймауты и ошибки соединения ClickHouse пробрасывать как `HTTP 503` (или выставлять `data_status = "degraded"` с баннером в UI); в `Dashboard.jsx` собирать массив упавших виджетов и выводить явный `Alert` о частичной недоступности данных.

---

### `[P2] CODE-04`: Смешение брутто- и нетто-метрик между вкладками `KPIs.jsx`, `Sales.jsx` и `Economics.jsx`
- **Где:** `frontend/src/pages/KPIs.jsx:51-56,66`, `backend/app/db/queries/kpis.sql:1-28`, `frontend/src/pages/Sales.jsx:75-110`
- **Проблема:** Витрина и запрос `/api/v1/kpis` (`kpis.sql`) считают `revenue_30d = sum(revenue)` по `mrt_sales_daily` — т.е. **брутто-продажи без вычета возвратов**, и делят рекламные расходы `cost_30d` на эту брутто-выручку (`acos_30d`), тогда как `Economics.jsx` и `PnL.jsx` показывают чистую выручку после возвратов и ДРР от чистой выручки. На категориях с возвратами 30–60% ДРР на экране `KPIs` выглядит в `1.5–2.5` раза лучше реального ДРР на экране «Экономика».
- **Контрпример:** Выкупы до возвратов за 30 дней = `1 000 000 ₽`, возвраты = `400 000 ₽` (чистая выручка = `600 000 ₽`), реклама = `120 000 ₽`. **Сейчас `KPIs` показывает выручку `1 000 000 ₽` и ДРР (`acos_30d`) = `12.0%` → по чистой выручке должно быть `600 000 ₽` и ДРР = `20.0%`**.
- **Влияние:** Расхождение ключевых показателей выручки и ДРР между соседними вкладками интерфейса.
- **Исправление:** Хранить в `mrt_sales_daily` сумму возвратов `returns_rub` (для всех трёх площадок `wb`, `ozon`, `ym`), выводить в `KPIs` чистую выручку `net_revenue_30d = revenue_30d - returns_rub_30d` (или явно подписывать «Валовые продажи до возвратов») и считать ДРР от чистой выручки.

---

### `[P3] CODE-05`: Запись необработанных строк исключений Python/ClickHouse в `sys_task_runs.message` и выдачу статуса задач
- **Где:** `workers/app/tasks/bidder.py:1374`, `workers/app/utils/collection.py:185-205`, `backend/app/api/v1/health.py`
- **Проблема:** При падении фоновых задач полный текст `str(exc)` (включающий внутренние URL сервисов, фрагменты SQL-запросов ClickHouse и заголовки ответов внешних API) сохраняется в `sys_task_runs.message` и может отображаться в административных списках задач.
- **Влияние:** Раскрытие внутренней структуры БД и сетевых адресов контейнеров в UI при ошибках воркеров.
- **Исправление:** Пропускать `str(exc)` через санитайзер секретов/внутренних URL перед записью в `sys_task_runs.message`, оставляя полный стектрейс только в серверных structlog-логах.

---

## 5. Улучшения, оптимизации и идеи развития

### Quick Wins (быстрые доработки с высокой отдачей)

#### `[P2] IMP-01`: Автотесты сквозных финансовых инвариантов («Golden Ledger») на всех трёх площадках (`wb`, `ozon`, `ym` + `all`)
- **Где:** `tests/` (новый модуль `tests/test_financial_invariants.py`)
- **Суть:** Создать эталонный синтетический набор операций за 2 пересекающихся месяца для `wb`, `ozon`, `ym` и смешанного режима `all` (включая СПП/соинвест, выкупы ЕАЭС, сторно продаж, частичные возвраты между месяцами, предоплатную и взаимозачётную рекламу, 2 закупочные партии и смену себестоимости в середине периода) и автоматически проверять в CI строгие равенства:
  1. `sum(ArticleEconomics.net_profit) == sum(DailyPnl.net_profit) == sum(MonthlyPnl.net_profit)` (с точностью до `0.01 ₽`);
  2. `Начальный остаток партий + Поступления == Конечный остаток партий + Суммарный COGS`;
  3. Независимость COGS октября от выбора окна запроса (`01.10–31.10` vs `01.09–31.10`).

#### `[P2] IMP-02`: Автоматический контроль аномалий инжеста и «тихих» просадок витрин
- **Где:** `workers/app/tasks/marts.py`, `workers/app/tasks/automation/`
- **Суть:** Добавить легковесную проверку после сборки `mrt_*`: если по активному кабинету `sys_watermarks` отстаёт более чем на `2 × интервал сбора`, либо за вчерашний закрытый день `sales_qty > 0`, но `net_accrued == 0` или `commission == 0`, отправлять системный алерт и выставлять статус качества данных кабинета `partial` во всех финансовых экранах (а не только во вкладке «Экономика»).

#### `[P2] IMP-03`: Единый модуль календарных границ и таймзон (`common/dates_msk.py`)
- **Где:** `collectors/common/time.py`, `workers/app/utils/collection.py`, `infra/docker/docker-compose.yml`
- **Суть:** Централизовать правило: все технические timestamps (`fetched_at`, `updated_at`, `watermark_ts`) хранятся строго в `UTC` (`DateTime64(3, 'UTC')`, контейнер ClickHouse с `TZ=UTC`), а все бизнес-даты `day Date` для `wb`, `ozon`, `ym` вычисляются только через хелпер `to_marketplace_day(dt, tz="Europe/Moscow")`.

#### `[P3] IMP-04`: Pre-commit и `.gitignore` защита от коммита клиентских выгрузок и ключей
- **Где:** `.gitignore`, `.pre-commit-config.yaml`
- **Суть:** Закрыть в `.gitignore` маски `BormoStats_*/`, `*.xlsx`, `*.xls`, `*.key`, `*.pem`, `backups/` и добавить быстрый pre-commit хук блокировки файлов > 1 МБ и приватных ключей.

#### `[P3] IMP-05`: Дедупликация и батчинг запросов главного экрана `Dashboard.jsx`
- **Где:** `frontend/src/pages/Dashboard.jsx:58-74`, `backend/app/api/v1/`
- **Суть:** Сейчас открытие главной страницы инициирует **10 параллельных HTTP-запросов** (многие из которых сканируют одни и те же витрины `mrt_sales_daily`, `mrt_ads_daily`, `mrt_finance_daily`). Объединение их в один композитный эндпоинт `/api/v1/dashboard/summary` сократит число round-trip запросов к ClickHouse и время первой отрисовки Дашборда в 3–4 раза.

---

### Стратегические доработки (развитие финансового ядра и продукта)

#### `[P2] IMP-06`: Автоматическая сверка с закрывающими документами и еженедельными отчётами маркетплейсов (`WB`, `Ozon`, `Яндекс Маркет`)
- **Где:** Новый сервис `backend/app/services/act_reconciliation_service.py` + экран «Сверка актов»
- **Суть:** Селлерам критически важна автоматическая сверка API-данных с юридически значимыми закрывающими документами:
  - **WB:** сверка ежедневных оперативных данных и удержаний с еженедельными закрывающими отчётами реализации (`realizationreport_id`), выявление расхождений по штрафам, подменам, габаритам (замерам склада WB) и потерянному товару;
  - **Ozon:** сверка `raw_ozon_finance_ops` / `balance` с ежемесячным Актом выполненных работ / Отчётом о реализации и отчётом о выкупах ЕАЭС;
  - **Яндекс Маркет:** сверка `raw_ym_finance` и `raw_ym_netting_report` с ежемесячными актами вознаграждения и платежами по п/п.
  Результат: светофор расхождений до конкретного `order_id` / `rrd_id` и готовый реестр претензий к маркетплейсу.

#### `[P2] IMP-07`: Полноценный налоговый движок РФ 2025–2026 (УСН «Доходы-Расходы» 5–15%, НДС на УСН 5% / 7% / 20% / 22%, АУСН)
- **Где:** `common/pnl_tax.py`, `backend/app/services/pnl_service.py`, `frontend/src/pages/Taxes.jsx`
- **Суть:** Текущий `common/pnl_tax.py` считает только плоский процент от валовой выручки покупателя (`buyer_revenue * rate`), что покрывает только УСН «Доходы» (и то без вычета страховых взносов). Для средних и крупных селлеров (с доходом > 60 млн ₽ в год) необходимо поддержать на всех трёх площадках:
  1. **НДС на УСН (5%, 7% без вычета входящего НДС и 20%/22% с вычетом входящего НДС из партий `dim_supply_batch` и УПД комиссий маркетплейса)** — выделение НДС из цены реализации покупателю (`revenue * vat / (100 + vat)`) до расчёта базы налога на прибыль/УСН;
  2. **УСН «Доходы минус Расходы» (15% / региональные льготные ставки + минимальный налог 1% от доходов)** с учётом комиссий маркетплейсов, логистики, рекламы и оплаченной себестоимости реализованного товара;
  3. **Автоматический зачёт фиксированных и 1%-ных страховых взносов ИП** по календарю квартальных авансовых платежей.

#### `[P2] IMP-08`: Непрерывный партионный регистр запасов (`fct_inventory_ledger`) в ClickHouse
- **Где:** `warehouse/migrations/`, `common/cogs_resolver.py`, `workers/app/tasks/`
- **Суть:** Вместо пересчёта FIFO/Weighted-Avg в памяти Python на произвольном окне фильтра материализовать в ClickHouse хронологический регистр движений партий (`in_transit → received_warehouse → shipped_fbo → sold → returned → written_off`) для `wb`, `ozon` и `ym`. Каждая продажа и возврат получают детерминированный `unit_cogs_rub` и `lot_id` в момент закрытия дня (с автоматическим каскадным пересчётом от даты самой ранней изменённой партии при заднем редактировании поставки). Это полностью устранит `FIN-03`, `FIN-04` и `FIN-05` и ускорит P&L и Юнит-экономику на больших периодах на порядок.

#### `[P2] IMP-09`: Перевод всех денежных колонок ClickHouse на `Decimal(18, 2)` / `Decimal(18, 4)` и атомарные поколения витрин
- **Где:** `warehouse/migrations/`, `workers/app/sql/`
- **Суть:** Поэтапно мигрировать финансовые витрины (`stg_sales`, `stg_finance`, `mrt_sales_daily`, `mrt_profit_daily`, `mrt_finance_daily`, `mrt_pnl_monthly`, `fct_cashflow_operation`, `mrt_balance_sheet_monthly`) с `Float64` на `Decimal(18, 2)` и внедрить публикацию витрин через `ALTER TABLE ... REPLACE PARTITION` из теневых staging-таблиц, обеспечив строгую копеечную точность и `0 мс` простоя данных при обновлениях.

#### `[P3] IMP-10`: Отчёт по логистике возвратов, габаритным штрафам и реальному проценту выкупа по когортам заказов
- **Где:** `workers/app/sql/marts/`, `frontend/src/pages/`
- **Суть:** Сейчас `% выкупа` в стандартных дневных срезах смешивает сегодняшние заказы со вчерашними/прошломесячными выкупами и возвратами. Когортный отчёт по дате заказа (`order_cohort_day`) для `wb`, `ozon`, `ym` покажет истинный процент выкупа карточки, стоимость покатушек (прямая + обратная логистика на 1 выкупленную единицу) и переплату за завышенные габариты карточки на складе маркетплейса.

---

## 6. План исправлений

Бэклог упорядочен по техническим и финансовым зависимостям: сначала закрываются дыры безопасности и падения UI, затем — искажения сырых дат и парсеров (чтобы не пересчитывать витрины по битым данным), далее — формулы финансового ядра и COGS, затем — атомарность ClickHouse и стратегическое развитие.

| Этап | Задача / Код находок | Зависимости | Оценка | Ожидаемый результат |
| :---: | :--- | :---: | :---: | :--- |
| **1. Hotfix: Безопасность и краш UI** | **`SEC-01`**: Фильтр `organization_id` / `account_id` + `FINAL` в `/api/v1/plugin/product/...` | Нет | **S** | Полная изоляция конкурентных данных между тенантами |
| **1** | **`CODE-02`**: Поднять `const taxDisabled` выше `enrichRow` в `Economics.jsx` | Нет | **S** | Устранение `ReferenceError` при фильтрации SKU в «Экономике» |
| **1** | **`SEC-02`, `SEC-03`, `SEC-04`**: `BORMO_BRIDGE_ALLOW_PRIVATE_TARGETS=False` + DNS-pinning; `auth` в `zone=sensitive` nginx; `BGSAVE` в `backup.sh` и обновление `.gitignore` | Нет | **S** | Закрытие SSRF в Bridge, защита логина и безопасный бэкап Redis |
| **1** | **`CODE-01`**: Thread-local обёртка `clickhouse_connect` `Client` поверх общего `PoolManager` | Нет | **S** | Потокобезопасная работа параллельных запросов FastAPI |
| **2. Таймзоны и парсеры инжеста** | **`DATA-01`, `DATA-03`**: Исправить парсинг дат WB (`+03:00 → Europe/Moscow date`, naive `lastChangeDate` в МСК), зафиксировать `TZ=UTC` в контейнере CH и явный `'Europe/Moscow'` в `toDate()` | Нет | **M** | Прекращение сдвига рекламы/отчётов WB на `-1` день и `+3 ч` скачков watermark |
| **2** | **`FIN-07`**: Поддержка `Сторно продаж` / `Сторно возвратов`, `qty=0` и `snake_case` полей в `collectors/wb/parsers.py`, `article_economics.py` и налоговых SQL + бэкфилл WB за 60–90 дней | `DATA-01` | **M** | Точное совпадение выручки и удержаний с отчётами реализации WB |
| **3. Исправление формул P&L, налогов и рекламы** | **`FIN-02`, `FIN-06`**: Исправить знак `ad_direct_in_f` (`-= amt`) и включить `buyer_cis` в налоговую базу Ozon в `PnlService` и `DailyPnlService` | Нет | **S** | Корректный ДРР по карточкам Ozon и точный налог УСН с выкупов ЕАЭС |
| **3** | **`FIN-01`**: Единый инвариант учёта рекламы (`ads_in_accrued` vs `ads_unaccounted`) в `mrt_pnl_monthly.sql`, `DailyPnlService` и `PnL.jsx` для `wb`, `ozon`, `ym` | `DATA-01` | **M** | Устранение двойного вычета рекламы Ozon/WB и пропуска предоплатной рекламы WB/ЯМ |
| **3** | **`FIN-08`, `FIN-11`**: Вычет взноса 1% ИП и точные дневные границы в `Taxes.jsx`; защита `allocate_amount` / `allocate` от нулевых и отрицательных весов | `FIN-06` | **S** | Юридически корректная оценка УСН ИП и отсутствие отрицательных налогов по дням |
| **3** | **`FIN-09`, `FIN-10`, `FIN-12`, `FIN-13`, `FIN-14`**: Формула цены `MODE_MARGIN` в Репрайсере; паритет `payout` и `actual IS NOT NULL` для ЯМ; единый порог ABC и нетто-база; `elapsed_days = as_of_date.day` в РНП; `greatest(..., 0)` в `mrt_profit_daily.sql` и `FULL OUTER JOIN` в `mrt_finance_daily_ozon.sql` | Нет | **M** | Полный математический паритет `wb` / `ozon` / `ym` в витринах, РНП, ABC и Репрайсере |
| **4. Себестоимость (COGS) и атомарность витрин** | **`FIN-03`, `FIN-04`, `FIN-05`**: Исправить возврат пула `weighted_avg` и `account_id` в `cogs_resolver.py`, исключить `in_transit`, проигрывать FIFO от старта активных партий и подключить `ASOF JOIN dim_offer_cost_history` во всех витринах и P&L | Этап 3 | **M** | Неизменность исторического COGS и инвариантность FIFO к выбору `date_from` |
| **4** | **`DATA-02`, `DATA-04`, `DATA-05`**: Заменить `ALTER TABLE DELETE` на атомарный `REPLACE PARTITION`, проставить недостающие `FINAL`, версию в `mrt_profit_daily` и `DateTime64(3)` для `updated_at` | Этапы 2–3 | **L** | Нулевое окно пустых данных при ребилде витрин, рост скорости и стабильности CH |
| **4** | **`API-01`, `API-02`, `CODE-03`, `CODE-04`**: Фильтр `nm_id` и общий пул минус-фраз в Биддере; ночной глубокий ресинк финансов с начала месяца; явная индикация ошибок БД вместо тихих `0 ₽`; нетто-выручка в `KPIs` | `DATA-01`, `DATA-02` | **M** | Работающий дневной бюджет Биддера на WB и надёжная дозагрузка задних корректировок |
| **5. Автотесты и развитие ядра** | **`IMP-01`..`IMP-05`**: Сквозные автотесты финансовых инвариантов (`wb`/`ozon`/`ym`/`all`), мониторинг аномалий витрин и батчинг Дашборда | Этапы 3–4 | **M** | Защита от регрессий формул в CI и ускорение загрузки UI |
| **5** | **`IMP-06`..`IMP-10`**: Автосверка закрывающих актов WB/Ozon/ЯМ, налоговый движок УСН Д-Р 15% + НДС 5/7/20/22%, регистр `fct_inventory_ledger`, миграция на `Decimal(18, 2)` и когортный отчёт выкупа | Этап 4 | **L** | Промышленная бухгалтерская точность и полное закрытие налоговых режимов РФ 2025–2026 |

*Шкала трудоёмкости: **S** — до 0.5–1 дня (локальная правка + тесты), **M** — 2–4 дня (несколько модулей / миграция витрины + бэкфилл), **L** — 1–2 недели (архитектурный рефакторинг схемы ClickHouse или новый подмодуль).*
