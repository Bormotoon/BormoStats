// Each entry contains a stable data-tour anchor and the Russian and English copy.
// Only static, reviewed descriptions go to Guide.js, which treats them as HTML.
const account = ["account", "Выберите магазин", "Здесь можно выбрать кабинет на одной площадке или посмотреть все сразу. Перед сравнением цифр проверьте, какой магазин выбран.", "Select a shop", "Pick one marketplace account or view them together. Check the selection before comparing figures."];
const period = ["period", "За какой срок смотреть данные", "Нажмите «7 дней» для быстрой проверки. Для своего периода откройте календарь или введите даты начала и конца. Отчёт обновится сам.", "Set the date range", "Use the seven-day preset for a quick check, or pick start and end dates in the calendar. The report refreshes automatically."];
const fulfillment = ["fulfillment", "Модель фулфилмента", "Отфильтруйте данные по схеме работы: склад площадки (FBO/FBW/FBY), склад продавца (FBS) или DBS/rFBS. Общекабинетные расходы при фильтрации не дублируются.", "Fulfillment model", "Filter figures by fulfillment model: marketplace warehouse (FBO/FBW/FBY), seller warehouse (FBS), or DBS/rFBS. Account-wide expenses are never double-counted."];
const empty = ["empty", "Пока нет строк", "Проверьте выбранный кабинет и даты, если они доступны. Если данные ещё не поступили, уточните у владельца магазина, когда прошла последняя загрузка.", "No rows yet", "Check the account and date range where available. Ask the shop owner when the last import ran."];
const table = ["table", "Найдите нужные строки", "Нажмите заголовок, чтобы отсортировать столбец. Повторный клик меняет порядок. Под заголовком введите часть названия или условие для числа, например «&gt; 100». Сбросьте фильтры, чтобы вернуть все строки.", "Find specific rows", "Click a column title to sort, then click again to reverse the order. Enter text or a numeric condition such as &gt; 100 below the title. Reset filters to see all rows."];
const excel = ["excel", "Скачайте таблицу", "Сначала отберите строки, затем нажмите кнопку Excel. В файл попадут все подходящие строки, даже те, до которых вы ещё не прокрутили таблицу.", "Download the table", "Filter the rows first, then click Excel. The file includes all matching rows, including those beyond the current view."];
const more = ["more", "Продолжение списка", "Нажмите здесь, чтобы увидеть следующую часть таблицы. Текущие фильтры сохранятся.", "More rows", "Show the next group of rows without clearing filters."];
const syncFinance = ["syncFinance", "Отчёт ещё не полный", "Запросите недостающие данные и дождитесь загрузки. До этого итоговые суммы могут меняться.", "Incomplete report", "Request the missing data and wait for the import. Totals can change until the import finishes."];
const bridge = ["bridge", "Как получилась сумма", "Пройдите от продаж к возвратам и комиссиям. Если сумма к выплате ниже ожидаемой, посмотрите, на каком этапе появилась разница.", "Trace the total", "Follow sales through returns and fees. If the payout looks low, check which deduction explains the gap."];
const dry = ["dry", "Сначала проверьте расчёт", "Оставьте симуляцию включённой. В журнале появится результат расчёта. Если снять отметку, система сможет отправлять изменения на площадку при разрешённой записи.", "Test before applying", "Keep simulation on and check the log. Turning it off can let the system send changes to the marketplace if writes are enabled."];
const log = ["log", "Проверьте результат", "Сравните прежнее и предложенное значения. Статус симуляции означает, что на площадку ничего не отправили.", "Review the outcome", "Compare the old and proposed values. A simulated entry means nothing was sent to the marketplace."];
const sync = [
  ["syncMarket", "Источник данных", "Выберите площадку, с которой хотите получить отчёты. Здесь видно, удалось ли загрузить данные.", "Data source", "Select the marketplace to import from and check the reported status."],
  ["syncPeriod", "Период загрузки", "Укажите даты или выберите готовый интервал. Для пропуска в отчёте достаточно указать дни, за которые нет данных.", "Import dates", "Choose a preset or enter both dates. To fill a gap, select the missing days."],
  ["datasets", "Какие данные нужны", "Оставьте отмеченными нужные отчёты. Например, для проверки выручки выберите продажи.", "Choose reports", "Keep only the reports you need selected. Choose sales to check revenue."],
  ["startSync", "Разовая загрузка", "Кнопка ставит запрос в очередь. Проверьте результат в таблице ниже, прежде чем запускать загрузку повторно.", "Run once", "This queues the import. Check the table below before submitting it again."],
  ["syncStatus", "Проверьте полноту данных", "Посмотрите статус каждого отчёта. Если есть пропуски, выберите нужные дни и повторите загрузку только для этого отчёта.", "Check coverage", "Check each report’s status. If it has gaps, request the missing dates for that report only."],
  ["schedule", "Обновление по расписанию", "Для каждого отчёта задайте интервал в минутах и глубину загрузки в днях. Перекрытие повторно загружает последние дни с учётом исправлений. Сохраните расписание.", "Automatic imports", "Set the interval in minutes and the history in days. Overlap reloads recent days to catch corrections. Save the schedule."],
];

const pages = {
  rnp: [
    ["title", "Оперативный РНП", "Следите за темпом выполнения месячного плана, ежедневной матрицей и гипотезами по SKU.", "Operational RNP", "Track monthly plan pacing, daily SKU pulse matrix, and product hypotheses."],
    ["tabs", "Четыре раздела РНП", "В «Мониторинге» виден темп месяца и окна вчера/неделя/MTD. В «Плане» задаются цели (с копированием прошлого месяца и автозаполнением по факту). «РНП по дням» показывает ежедневную матрицу, а четвёртая вкладка учитывает внешнюю рекламу и самовыкупы.", "Four RNP sections", "Use Monitoring for pacing and windows, Plan to set targets (with copy-previous and autofill), Daily RNP for the pulse matrix, and the fourth tab for external ads and self-buyouts."],
    ["pacing", "Темп выполнения (Pacing)", "Сравните процент выполнения плана с прошедшей долей месяца и проверьте нужный дневной темп на оставшиеся дни.", "Plan pacing", "Compare plan attainment with elapsed month progress and check the required daily pace for remaining days."],
    ["windows", "Окна: Вчера, 7 дней и MTD", "Сравните заказы, выкупы, органическую выручку, самовыкупы, ДРР по заказам и выкупам, а также маржу после налога в трёх срезах.", "Yesterday, 7d & MTD windows", "Compare orders, buyouts, organic revenue, self-buyouts, order/buyout ACOS, and after-tax margin across three rolling windows."],
    ["sku-monitoring", "Мониторинг по SKU", "Проверьте вклад каждого артикула в план месяца, его темп выполнения, остатки на складах и оборачиваемость.", "Per-SKU monitoring", "Inspect each SKU's monthly plan attainment, pacing status, warehouse stock, and turnover days."],
    ["notes", "Гипотезы и заметки", "Откройте журнал, чтобы привязать изменения цены, контента или ставок к датам и SKU. Заметки также отображаются в «Рекламе» и воронке «До / После».", "Hypotheses & notes", "Open the journal to attach price, content, or ad changes to dates and SKUs. Notes also appear on Ads charts and Before/After funnel comparison."],
  ],
  dashboard: [
    ["title", "Как дела у магазина", "Начните с продаж и прибыли. Если цифры изменились, графики покажут, в какой день это произошло.", "Shop overview", "Start with sales and profit. Use the charts to find the day a change occurred."],
    ["tasks", "С чего начать день", "В каждой задаче указано, что стоит проверить и почему. Сначала разберите задачи с высоким приоритетом.", "Today’s tasks", "Read the reason under each task. Start with high priority items."],
    ["summary", "Продажи и расходы", "Проверьте состояние сервисов. Затем сравните выручку, количество проданных товаров и затраты на рекламу за один период.", "Sales and spending", "Check service status, then compare revenue, units sold and ad spend for the same dates."],
    ["balance", "Сколько денег осталось", "Баланс показывает сумму на площадке. Начисления и прибыль относятся к выбранным датам. Если данные неполные, перепроверьте итог после загрузки.", "Balances and profit", "Balances are held by marketplaces. Accruals and profit cover the chosen period. Recheck incomplete figures after the import."],
    ["revenue", "Динамика выручки", "Наведите указатель на точку, чтобы увидеть сумму за день. Запомните даты пиков и спадов.", "Revenue over time", "Hover over a point for the daily total. Note the dates of peaks and dips."],
    ["adSpend", "Реклама и запасы", "Сопоставьте дни роста расходов с графиком выручки. Рядом проверьте, сколько разных товаров осталось.", "Ad spend and stock", "Compare spikes in spend with revenue on the same dates. Check the number of different items still in stock."],
    ["daily", "Прибыль по дням", "Найдите день с низкой прибылью. В строке за эту дату сравните выручку и расходы.", "Daily profit", "Find a low-profit day and compare revenue and costs in its row."],
    ["best", "Какие товары покупают чаще", "Посмотрите лидеров продаж. Чтобы проверить запас конкретного товара, найдите его артикул в разделе «Остатки».", "Top products", "Check the best sellers. Look up a product code in Stocks to check supply."],
  ],
  sales: [
    ["title", "Разберите продажи", "Здесь видно, сколько товаров купили и вернули. Начните с итогов, затем проверьте отдельные дни.", "Understand sales", "See purchases and returns. Start with totals, then check individual days."],
    ["summary", "Выручка и выплата", "Выручка показывает сумму продаж. К выплате идёт сумма по отчёту площадки с учётом удержаний. Проверьте рядом количество возвратов.", "Revenue and payout", "Revenue measures sales. Payout reflects deductions in the marketplace report. Check the returns count too."],
    ["chart", "Найдите необычный день", "Наведите указатель на точку графика. Если продаж стало меньше, проверьте за эту дату остатки и рекламу.", "Spot a change", "Hover over a point. If sales dropped, check stock and advertising for that date."],
    ["daily", "Сверьте с отчётом площадки", "Найдите дату и кабинет. Сравните количество, выручку и выплату с той же строкой в отчёте магазина.", "Check the daily report", "Find a date and account. Compare units, revenue and payout with your marketplace report."],
  ],
  salesMonthly: [
    ["title", "Сравните месяцы", "Выберите несколько полных месяцев. Если взять только часть месяца, в итог попадут только выбранные дни.", "Compare months", "Select complete months for a fair comparison. Partial months only include selected days."],
    ["summary", "Сколько покупок осталось", "Вычтите возвраты из выкупов. Получившееся количество можно сверить с итогом рядом.", "Net purchases", "Subtract returns from purchases and check the net units shown here."],
    ["monthly", "Как меняются выплаты", "Одна строка соответствует месяцу. Сравните выручку и выплаты и посмотрите, в какие месяцы выросли возвраты.", "Monthly payouts", "Each row covers one month. Compare revenue and payouts and look for increases in returns."],
  ],
  finance: [
    ["title", "От продажи до выплаты", "Проверьте, что площадка начислила за продажи, сколько удержала и сколько уже перечислила.", "From sale to payout", "Check what the marketplace credited, what it deducted and what it already paid."],
    syncFinance, bridge,
    ["balance", "Баланс и начисления", "Баланс относится к моменту последнего обновления. Выплаты за период могут включать деньги за более ранние продажи.", "Balance and accruals", "Balance is shown as of the latest update. Payouts may include money from earlier sales."],
    ["breakdown", "Из чего состоят удержания", "Сравните комиссии, доставку и другие расходы по площадкам. Крупную сумму проверьте в разбивке по дням.", "Understand deductions", "Compare fees, shipping and other charges by marketplace. Look up large amounts in the daily report."],
    ["breakdownExport", "Сохраните сводку", "Здесь можно скачать разбивку в Excel, чтобы сверить её с данными бухгалтерии.", "Save the summary", "Download the breakdown as an Excel file for reconciliation."],
    ["chart", "Начисления на графике", "Наведите указатель на день, чтобы увидеть сумму после удержаний.", "Daily accruals", "Hover over a day to see the amount after deductions."],
    ["daily", "Сверка за день", "Найдите нужную дату и сравните начисления, удержания и выплаты по одному кабинету.", "Daily reconciliation", "Find a date and compare accruals, deductions and payouts for one account."],
  ],
  cashflow: [
    ["title", "ДДС и платёжный календарь", "Отслеживайте движение денег по месяцам, ведите журнал операций, прогнозируйте кассовые разрывы и учитывайте займы.", "Cashflow & Payment Calendar", "Track monthly cash movements, maintain the operations ledger, forecast cash gaps, and manage financing instruments."],
    ["tabs", "Четыре раздела ДДС", "Переключайтесь между отчётом по месяцам, журналом операций с импортом выписок CSV/1С, платёжным календарём на 30/60/90 дней и займами.", "Four cashflow sections", "Switch between monthly DDS, operations ledger with CSV/1C statement import, 30/60/90-day payment calendar, and loans."],
    ["summary", "Денежный поток за период", "Сверьте остаток денег на начало периода, суммарные поступления, расходы, чистый ДДС и остаток на конец.", "Period cashflow totals", "Review opening cash, total inflows, outflows, net cashflow, and closing balance."],
    ["activities", "Виды деятельности и сверка", "Операционная, инвестиционная и финансовая деятельность разделены вместе с разбивкой по площадкам. Зелёный бейдж подтверждает математическую сходимость ДДС.", "Activities & reconciliation", "Operating, investing, and financing flows are shown alongside the marketplace breakdown. The green badge confirms cashflow identity."],
    ["sync-payouts", "Автовыплаты площадок", "Загружайте фактические выплаты маркетплейсов WB, Ozon и Я.Маркета в журнал с автоматической защитой от дублей.", "Sync marketplace payouts", "Import actual WB, Ozon, and Yandex Market payouts into the ledger with automatic duplicate protection."],
    ["calendar-horizon", "Горизонт прогноза", "Выберите горизонт 30, 60 или 90 дней, чтобы спрогнозировать будущий остаток денег с учётом плановых платежей и графиков займов.", "Forecast horizon", "Switch between 30, 60, and 90 days to project cash balances including planned payments and loan schedules."],
    ["cash-gap-alert", "Контроль кассовых разрывов", "На вкладке календаря система заранее подсветит дни с отрицательным остатком денежных средств и причины разрыва.", "Cash gap alerts", "On the calendar tab, the system highlights projected days with negative cash balances and their drivers in advance."],
    ["excel", "Многолистовой экспорт", "Выгрузите ДДС по месяцам, журнал операций, платёжный календарь и займы в один файл XLSX.", "Multi-sheet export", "Export monthly cashflow, operations ledger, payment calendar, and loans into a single XLSX workbook."],
  ],
  balance: [
    ["title", "Управленческий баланс", "Оценивайте активы, обязательства, собственный капитал, капитализацию бизнеса и ключевые показатели команды на выбранную дату.", "Management Balance Sheet", "Evaluate assets, liabilities, owner's equity, business valuation, and team KPIs as of the selected date."],
    account,
    ["summary", "Капитал и капитализация", "Сверху отображаются собственный капитал, его динамика MoM, оценка стоимости бизнеса (k × EBITDA), кредитная нагрузка и KPI на сотрудника.", "Equity and valuation", "The top cards show owner's equity, MoM growth, EBITDA-based valuation (k × EBITDA), debt-to-assets ratio, and per-employee KPIs."],
    ["assets-liabilities", "Активы, пассивы и капитал", "Слева собраны деньги, дебиторка всех трёх площадок и остатки по себестоимости (на МП, своём складе и в пути). Справа — займы, налоги к уплате и собственный капитал.", "Assets, liabilities & equity", "The left side totals cash, 3-marketplace receivables, and inventory at landed cost (MP, own warehouse, in transit). The right side shows loans, taxes payable, and equity."],
    ["balance-reconciliation", "Сверка P&L ↔ ДДС ↔ Баланс", "Проверьте равенство активов пассивам и капиталу, сверку денежных остатков и мост между прибылью и операционным ДДС.", "P&L ↔ DDS ↔ Balance check", "Verify that assets equal liabilities plus equity, cash matches the ledger, and net profit reconciles with operating cashflow."],
    ["save-snapshot", "Снимки по месяцам", "Сохраняйте снимок баланса, чтобы отслеживать динамику собственного капитала от месяца к месяцу.", "Monthly snapshots", "Save a balance sheet snapshot to track month-over-month equity growth."],
  ],
stocks: [
    ["title", "Остатки и партии поставок", "Здесь показан последний снимок запасов по складам и вкладка партионной себестоимости Landed Cost / FIFO.", "Stocks & supply batches", "Review the latest warehouse stock snapshot and manage batch Landed Cost / FIFO inventory."],
    ["stocks-tabs", "Остатки и партии", "На первой вкладке видны остатки по складам и прогноз до обнуления. На вкладке «Партии и Landed Cost» ведётся учёт закупочных партий и метода себестоимости.", "Stocks & batches tabs", "Use the first tab for warehouse stock and stockout forecasts, and Supply Batches for Landed Cost / FIFO tracking."],
    ["summary", "Сколько единиц доступно", "Сравните общий остаток с количеством на каждой площадке. Один артикул может храниться на нескольких складах.", "Available units", "Compare totals by marketplace. One product may be stored in several warehouses."],
    ["bar", "Где больше всего товара", "Наведите указатель на столбец, чтобы увидеть точное количество.", "Largest stocks", "Hover over a bar for the exact quantity."],
    ["warehouse", "Запасы по складам", "Проверьте, где лежит товар. Большой общий запас может скрывать нехватку на отдельном складе.", "By warehouse", "Check where the stock is held. A high total may hide a shortage at one location."],
    ["stock", "Что заканчивается", "Обратите внимание на выделенные строки. Сверьте артикул, остаток, скорость продаж за 14 дней и рекомендацию по пополнению.", "Low stock", "Check highlighted rows for the product code, stock level, 14-day sales velocity, and suggested reorder."],
    ["draft", "Заказ поставщику", "Кнопка создаёт черновик в BormoSklad. Откройте его на складе и проверьте количество перед заказом.", "Supplier order", "This creates a BormoSklad draft. Review quantities there before ordering."],
    ["cogs-method", "Метод расчёта себестоимости", "Выберите метод списания себестоимости: фиксированная (Flat), FIFO или средневзвешенная (Weighted Avg).", "COGS valuation method", "Choose how unit cost is resolved: Flat, FIFO, or Weighted Average."],
    ["sync-bridge", "Синхронизация с BormoSklad", "Подтяните партии и закупочную себестоимость напрямую из подключённого BormoSklad.", "Sync from BormoSklad", "Pull supply batches and landed costs directly from your connected BormoSklad ERP."],
    ["excel-supplies", "Экспорт партий", "Скачайте текущие партии, остатки по этапам и расчёт Landed Cost в Excel.", "Export batches", "Download supply batches, stage balances, and landed cost details to Excel."],
  ],
  ads: [
    ["title", "Реклама на всех площадках", "Многовкладочный обзор рекламных кампаний, услуг продвижения, баллов за отзывы и сверки по WB, Ozon и Я.Маркету.", "Cross-marketplace ads", "Multi-tab overview of ad campaigns, promotion services, review points, and reconciliation across WB, Ozon, and Yandex Market."],
    ["attribution", "Тип атрибуции", "Переключайте расчёт между атрибуцией по кликам (CLICKS) и по показам (SHOWS), чтобы сравнивать эффективность буста.", "Attribution mode", "Switch between click attribution (CLICKS) and impression attribution (SHOWS) to evaluate boost performance."],
    ["sources", "Статусы источников", "Проверьте, какие рекламные отчёты загружены и когда прошла последняя синхронизация по каждой площадке.", "Data source status", "Check which ad datasets are loaded and when each marketplace was last synced."],
    ["summary", "Расходы, скидки и эффективность", "Стоимость после скидок, софинансирование и бонусы показаны отдельно, а ниже рассчитаны CTR, CPC, CPM, ДРР по заказам и ROAS.", "Spend, discounts & efficiency", "Net cash spend, co-financed discounts, and promo bonuses are separated, with CTR, CPC, CPM, order ACOS/DRR, and ROAS below."],
    ["tabs", "Четыре вкладки рекламы", "«Показы» показывают кампании и товары, «Продажи» — буст продаж, «Отзывы» — баллы за отзывы, а «Сверка» подсвечивает расхождения дат и несвязанные строки.", "Four ads tabs", "Impressions covers campaigns and SKUs, Sales tracks boost-sales, Reviews tracks review points, and Reconciliation highlights date gaps and unmatched rows."],
  ],
  economics: [
    ["title", "Сколько приносит товар (v2)", "Каждая строка описывает один артикул (до 95 столбцов). Нажмите на строку для детализации операций (drilldown) и раскройте расходы.", "Profit per item (v2)", "Each row covers one SKU (up to 95 columns). Open row drill-down for individual operations and expand expense groups."],
    ["compact", "Основные цифры", "Краткий вид оставляет самые важные столбцы. С него удобнее начать сравнение товаров.", "Key figures", "Start with the compact view to compare essential figures."],
    ["full", "Подробный расчёт", "Полный вид возвращает все 95 столбцов. Прокручивайте таблицу вправо, чтобы проверить составляющие прибыли.", "Full breakdown", "Show all 95 columns and scroll to the right for every component of profit."],
    ["columns", "Свой набор столбцов", "Отметьте нужные показатели в списке. Например, оставьте продажи, себестоимость и прибыль.", "Pick columns", "Choose the measures to keep, such as sales, cost and profit."],
    ["filters", "Отберите товары", "Включите поля под заголовками. Чтобы найти убыточные товары, введите «&lt; 0» в столбце прибыли.", "Filter products", "Show the filter row. Enter &lt; 0 in a profit column to find loss-making items."],
    ["full-export", "Полный Excel с расшифровкой", "Выгрузите многолистовую книгу со сводной экономикой и листом Operations для сверки до каждой транзакции.", "Full Excel with Operations", "Export a multi-sheet workbook with SKU economics and an Operations sheet for transaction-level reconciliation."],
    ["recognition", "Режим признания", "Переключайте расчёт между датой операции (По операциям) и полным жизненным циклом доставленного заказа (По доставке).", "Recognition mode", "Switch between event-date accounting (Operations) and full delivered-order lifecycle (Delivery)."],
    ["search", "Поиск товара", "Введите артикул или часть названия. Сотрите запрос, чтобы вернуться к списку.", "Find a product", "Enter a product code or part of its name. Clear the search to return to the list."],
    ["groups", "Раскройте расходы", "Плюс и минус в заголовке открывают и сворачивают детали. Название показателя сортирует строки, а артикул открывает карточку товара на площадке.", "Explore groups", "Use plus and minus to expand or collapse a group. Click a measure to sort."],
    ["download", "Сохраните текущий вид", "Выберите столбцы и товары перед выгрузкой в Excel. Так в файле останется только нужная часть отчёта.", "Save current view", "Choose products and columns before exporting the current view to Excel."],
  ],
  funnel: [
    ["title", "Путь к покупке", "Проследите, как люди переходят от просмотра к корзине и заказу. Найдите этап, где теряется больше всего покупателей.", "Path to purchase", "Follow views, cart additions and orders. Find where most shoppers leave."],
    ["market", "Откуда взять данные", "Выберите площадку для воронки. Для загрузки файла укажите конкретный кабинет вверху.", "Data source", "Choose a marketplace here. For uploads, select a specific account at the top."],
    ["tabs", "Три режима воронки", "В когортах собраны товары и заказы по дате оформления, в сводке по дням — динамика площадки, а в «Сравнении До / После» — дельта между двумя периодами с маркерами гипотез.", "Three funnel views", "Explore SKU cohorts by order date, daily marketplace totals, or Before/After comparison with linked product hypotheses."],
    ["sources", "Если не хватает данных", "Раскройте список источников. Здесь можно проверить, с какого дня есть остатки и какие расходы не удалось связать с товаром.", "Missing data", "Expand the sources to check stock history and costs that could not be matched to items."],
    ["related", "Сравните товары", "Прокрутите таблицу вправо, чтобы сверить заказы, выкупы и возвраты. Возврат может попасть в отчёт позже покупки.", "Compare products", "Scroll right to check orders, completed purchases and returns. Returns can appear later than purchases."],
    ["cohorts", "Что такое когорта", "Это группа заказов, оформленных в один день. По ней удобно проверить, сколько покупок завершилось выкупом.", "Order cohorts", "A cohort groups orders placed on the same date. Use it to check how many were completed."],
    ["upload", "Дополните отчёт", "Выберите файл Excel или CSV нужного кабинета. Импорт может заменить данные за совпадающие дни, поэтому сначала сверьте даты.", "Import a report", "Choose an Excel or CSV file from the correct account. Check dates first because imports can replace overlapping data."],
    ["search", "Найдите артикул", "Введите код товара, чтобы проследить его путь от показа до выкупа.", "Find a product", "Enter its code to follow impressions through to completed purchases."],
    ["download", "Выгрузите результат", "Скачайте выборку в Excel, чтобы сравнить её с исходным отчётом.", "Export", "Save the selection as Excel to check against the source."],
    ["summary", "Конверсия", "Сравните просмотры, добавления в корзину и заказы. Процент показывает, какая часть покупателей дошла до следующего этапа.", "Conversion", "Compare views, cart additions and orders. A conversion rate shows the share reaching a later step."],
    ["chart", "Заказы по дням", "Наведите указатель на график и сверьте дату спада с просмотрами в таблице.", "Daily orders", "Hover over a dip and check views on the same date in the table."],
    ["daily", "Причина спада", "Сравните два дня. Если просмотры остались прежними, проверьте переходы в корзину и заказы.", "Investigate a dip", "Compare two dates. If views held steady, check cart additions and orders."],
  ],
  kpis: [
    ["title", "Магазин за 30 дней", "Здесь собраны ключевые показатели за последние 30 дней. Сравните кабинеты за один и тот же срок.", "Last 30 days", "Compare key measures across accounts over the same 30-day window."],
    ["summary", "Итоги", "Сопоставьте выручку, количество продаж, возвраты и рекламные расходы.", "Totals", "Check revenue, units, returns and ad spending together."],
    ["bar", "Вклад каждого кабинета", "Сравните высоту столбцов и наведите указатель на нужный кабинет, чтобы увидеть его выручку.", "Revenue by account", "Compare the bars and hover for revenue by account."],
    ["kpis", "Проверка по строкам", "Выберите строку нужной площадки и сравните продажи с расходами и возвратами.", "Account detail", "Compare sales, spending and returns in one marketplace row."],
    ["csv", "Выгрузка CSV", "Запустите подготовку файла и оставьте страницу открытой. Скачивание начнётся автоматически, когда отчёт будет готов.", "Export CSV", "Start an export and wait for the file to be prepared for download."],
  ],
  abcXyz: [
    ["title", "Двойной ABC/XYZ и GMROI", "Матрица Выручка × Маржа за 60 дней помогает отличить прибыльных лидеров от товаров с большим оборотом, но низкой или отрицательной маржой (D).", "Double ABC/XYZ & GMROI", "The 60-day Revenue × Margin matrix separates profitable leaders from high-turnover items with thin or negative margin (D)."],
    ["filters", "Фильтры и пожиратели маржи", "Отберите нужные классы по выручке и марже или нажмите «Пожиратели маржи», чтобы сразу увидеть убыточные и низкомаржинальные SKU.", "Filters & margin eaters", "Filter by revenue and margin classes or click Margin Eaters to isolate loss-making and low-margin SKUs."],
    ["classes", "Сводка классов и остатка", "Сверху показано число SKU в каждом классе выручки (A/B/C), маржи (A/B/C/D) и общая стоимость товарных остатков.", "Class & stock summary", "Review SKU counts across revenue (A/B/C) and margin (A/B/C/D) classes alongside total inventory valuation."],
    ["table", "Матрица, ROI и GMROI", "Сравните комбинированный класс ABC (В×М), стабильность спроса XYZ, ROI, GMROI и оборачиваемость. По ссылке в строке открывается карточка на площадке.", "Matrix, ROI & GMROI", "Compare combined ABC (Rev×Margin), XYZ demand stability, ROI, GMROI, and turnover days. Click a SKU link to open its listing."],
  ],
login: [
    ["title", "Вход в BormoStats", "Если у вас уже есть учётная запись, используйте данные, которые вы получили от владельца магазина.", "Sign in to BormoStats", "For an existing account, use the sign-in details provided by the shop owner."],
    ["owner", "Первый запуск", "Введите имя владельца. Оно поможет отличить вашу учётную запись от других пользователей.", "First setup", "Enter the owner’s name to identify the account."],
    ["key", "Подтвердите доступ", "Ключ установки хранится у администратора. Используйте его только при настройке или восстановлении доступа.", "Verify access", "Ask the administrator for the installation key. Use it only for setup or recovery."],
    ["email", "Электронная почта", "Введите адрес вашей учётной записи в BormoStats.", "Email", "Enter the email address for your BormoStats account."],
    ["password", "Пароль", "Используйте пароль от BormoStats. Для нового пароля введите не меньше восьми символов.", "Password", "Use your BormoStats password. A new password needs at least eight characters."],
    ["confirm", "Проверьте пароль", "Повторите новый пароль, чтобы исключить опечатку.", "Confirm password", "Repeat the new password to catch typing errors."],
    ["submit", "Продолжите", "Проверьте введённые данные и отправьте форму. Если появилась ошибка, прочтите сообщение над кнопкой.", "Continue", "Check your details and submit the form. Look above the button for any error message."],
    ["retry", "Сервер недоступен", "После восстановления связи повторите проверку этой кнопкой.", "Reconnect", "Retry once the server is available."],
    ["recover", "Восстановление пароля", "Забыли пароль? Откройте восстановление. Для смены пароля понадобится ключ установки. По этой же ссылке можно вернуться ко входу.", "Password recovery", "Start recovery with your installation key or use the same link to return to sign-in."],
  ],
  reviews: [
    ["title", "Как ответить покупателю", "Выберите отзыв, подготовьте ответ и перечитайте его перед отправкой. Обучение ничего не отправляет.", "Reply to a customer", "Choose a review, prepare a reply and read it before sending. The tour sends nothing."],
    ["summary", "Очередь отзывов", "Посмотрите, сколько отзывов ждут ответа с текстом и без него, а также сколько ответов отправлено сегодня.", "Review queue", "Check unanswered ratings with and without comments and today’s sent replies."],
    ["sync", "Свежие отзывы", "Сверьте время последней загрузки по площадкам. Если нужного отзыва нет, обновите список.", "Latest reviews", "Check when each marketplace was last synced and refresh if a review is missing."],
    ["tabs", "Три способа работы", "На первой вкладке отвечайте вручную. В «Автоответах» задайте правила по оценкам. В «Шаблонах» сохраните заготовки. На каждой вкладке есть своё обучение.", "Three ways to reply", "Use Reviews for manual replies, Auto replies for rating rules and Templates for reusable text. Each tab has its own tour."],
    ["filters", "С чего начать", "Выберите отзывы без ответа и с текстом. Укажите оценку или введите слово для поиска.", "Start with a filter", "Select unanswered reviews with comments. Narrow by rating or search by keyword."],
    ["reply", "Подготовьте ответ", "Напишите свой текст, выберите шаблон или попросите ИИ составить черновик. Сверьте его с отзывом. Личные данные покупателя в ответ не добавляйте.", "Draft a reply", "Write a reply, choose a template or ask AI for a draft. Check it against the review and omit personal details."],
    ["message", "Отправка", "Исправьте черновик и проверьте, кому отвечаете. Отправка публикует ответ для покупателя. Для выхода без отправки отмените редактирование.", "Send the reply", "Edit the draft and check the recipient. Send publishes the reply. Cancel to leave without sending."],
    ["enabled", "Автоматическая отправка", "Сначала подготовьте шаблоны и проверьте правила для каждой оценки. Включайте автоматические ответы только после проверки.", "Automatic replies", "Prepare templates and verify each rating rule before enabling automatic replies."],
    ["localModel", "Локальная модель", "Этот переключатель разрешает подготовку ответов через llama.cpp. Под ним показано, доступна ли модель.", "Local model", "Enable llama.cpp to draft replies. Check whether the model is available below the switch."],
    ["withText", "Отзывы с комментарием", "Это отдельное разрешение. Оставьте его выключенным, если хотите лично отвечать на вопросы и жалобы.", "Written comments", "Leave this permission off if you prefer to handle questions and complaints yourself."],
    ["scale", "Правила по звёздам", "Выберите способ ответа для каждой оценки и типа отзыва. Для сложных случаев оставьте «Не отвечать», чтобы разобрать их вручную.", "Rules by rating", "Choose a reply method for each rating and review type. Leave complex cases for manual review."],
    ["templates", "Какие отзывы вы обрабатываете", "Разделите заготовки для оценок без текста и для комментариев.", "Template types", "Keep templates for ratings without text separate from written reviews."],
    ["star", "Создайте заготовку", "Выберите число звёзд и добавьте текст. Сохранённые варианты можно изменить или удалить здесь же.", "Write a template", "Choose a star rating and add a message. Edit or remove saved replies here."],
  ],
  bidder: [
    ["title", "Автобиддер v2", "Управляйте ставками в простом режиме или переключитесь в «Профи» для стратегий по ДРР, CPO, позициям, расписания 7×24, кластеров WB и памяти решений.", "Ad Bidder v2", "Manage bids in Simple mode or switch to Pro for DRR, CPO, positional strategies, 7×24 schedules, WB search clusters, and decision memory."],
    ["tabs", "Три вкладки биддера", "«Правила и кампании» задают стратегии, «Поисковые кластеры» управляют авто-минусацией WB (FULL/PFO/GAP), а «Память решений» объясняет каждое изменение ставки.", "Three bidder tabs", "Rules & Campaigns configures strategies, Search Clusters manages WB auto-minus (FULL/PFO/GAP), and Decision Memory explains every bid change."],
    ["mode", "Простой и Профи режимы", "В «Простом» режиме доступны целевая ставка, потолок и позиция. В «Профи» открываются ДРР/CPO, связка с РНП, расписание 7×24, защита остатков и A/B Hold.", "Simple & Pro modes", "Simple mode exposes target bid, cap, and position. Pro unlocks DRR/CPO controllers, RNP pacing, 7×24 schedules, out-of-stock guard, and A/B Hold."],
    ["accounts", "Кабинет", "Выберите рекламный кабинет, в котором запущена кампания.", "Account", "Pick the ad account running this campaign."],
    ["campaign", "Проверьте кампанию", "Сверьте название, площадку, статус, стратегию, режим ставок и активный статус A/B Hold.", "Check the campaign", "Check its name, marketplace, status, strategy, bid mode, and active A/B Hold notice."],
    ["article", "Товар для правила", "Укажите артикул или SKU продавца на выбранной площадке до сохранения правила.", "Product ID", "Enter and verify the marketplace product ID or seller SKU before saving."],
    ["bid", "Целевая ставка", "Укажите целевую ставку в рублях (CPM/CPC) или процентах буста для Яндекс Маркета. Изменения ползунка сохраняются, когда вы его отпускаете.", "Target bid", "Set the target bid in RUB (CPM/CPC) or boost percentage for Yandex Market. Release the slider to save."],
    ["max", "Верхняя граница", "Установите сумму или процент, выше которых ставка подниматься не должна.", "Maximum bid", "Set the highest permitted amount or percentage."],
    ["position", "Желаемая позиция", "Выберите место, к которому стремитесь в выдаче на поддерживаемых площадках. Учитывайте ограничение максимальной ставки.", "Target position", "Set the desired ranking on supported marketplaces while keeping the maximum bid in mind."],
    dry,
    ["simulate", "Симулировать шаг", "Проверьте расчёт алгоритма (рекомендуемая ставка, CTR/CR, причина решения) прямо сейчас без отправки изменений на площадку.", "Simulate step", "Preview the engine's bid calculation, CTR/CR estimate, and decision reason immediately without sending anything to the marketplace."],
    ["delete", "Удаление правила", "Корзина удаляет правило для выбранной кампании. Если хотите только проверить расчёты, используйте симуляцию.", "Remove rule", "The bin removes the rule for this campaign. Use simulation to test calculations."],
    log,
  ],
  repricer: [
    ["title", "Как меняются цены", "Здесь собраны правила для товаров. Перед включением изменений проверьте цену, при которой продажа окупится.", "Price adjustments", "Review pricing rules and check the break-even price before enabling changes."],
    ["tabs", "Сначала проверьте расчёт", "Откройте Break-even анализ, чтобы найти цену без убытка. Вернитесь в «Правила» и сверьте нижнюю границу.", "Check break-even first", "Open the break-even analysis to find the price that covers costs, then compare the rule’s minimum."],
    ["rule", "Правило для товара", "Проверьте артикул, кабинет и состояние правила. Корзина удаляет это правило.", "Product rule", "Check the item, account and status. The bin removes this rule."],
    ["bounds", "Допустимый диапазон", "Min и Max задают границы цены. Target margin показывает желаемую долю прибыли.", "Price range", "Min and Max set the price limits. Target margin is the desired profit share."],
    dry, log,
    ["breakeven", "Порог окупаемости", "Сравните текущую цену с порогом. Если цена ниже, проверьте себестоимость, комиссию и доставку.", "Break-even point", "Compare the current price to break-even. Check cost, commission and delivery if the price is lower."],
  ],
  pricing: [
    ["title", "Откуда берётся цена", "Сравните цену продавца с тем, что видит покупатель. На разницу влияют скидки. Чтобы оценить прибыль, понадобится себестоимость.", "How prices are formed", "Compare the seller and buyer prices. Discounts explain the difference. Add unit cost to estimate profit."],
    ["tabs", "Выберите задачу", "В разборе видны скидки и желаемая цена. В сравнении найдите один артикул на разных площадках. На вкладке себестоимости загрузите закупочные цены.", "Choose a task", "Inspect discounts and targets, compare one item across marketplaces or import unit costs in the costs tab."],
    ["market", "Выберите площадку", "Откройте карточку магазина. Внутри можно найти товар, задать желаемую цену и загрузить список из Excel. Запустите обучение ещё раз, чтобы разобрать эти кнопки.", "Choose a marketplace", "Open a card to search, set a target price or import Excel data. Start the tour again inside for a closer look."],
    ["change", "Другой магазин", "Вернитесь к списку площадок, если хотите проверить другую витрину.", "Switch shops", "Return to the list to inspect another marketplace."],
    ["search", "Найдите позицию", "Введите артикул или название. Сверьте товар перед изменением цены.", "Find an item", "Search by code or name. Verify the product before editing a price."],
    ["targets", "Желаемая цена", "Посмотрите, сколько товаров с заданной ценой работает в симуляции. В таблице ниже можно изменить цену и себестоимость отдельной позиции.", "Target prices", "Check how many targets are simulated. Edit a target or unit cost in the product table."],
    ["template", "Сразу несколько товаров", "Скачайте шаблон. Вставьте артикулы продавца и цены под нужными заголовками, затем загрузите заполненный файл.", "Bulk changes", "Download the template, fill in seller codes and prices under the matching headings, then import the file."],
    ["live", "Проверьте режим", "В симуляции система только рассчитывает изменения. Кнопка «Держать цены» может включить реальные обновления. Сначала проверьте список и цены.", "Review the mode", "Simulation only calculates changes. Enabling price maintenance can send real updates. Check items and targets first."],
    ["fallback", "Если не было продаж", "Пока нет данных о скидке, выберите, как поступить с этим товаром. Прочитайте пояснение к варианту перед сменой режима.", "When sales are missing", "Choose how to handle an unknown marketplace discount. Read the option before changing it."],
    ["costUpload", "Загрузите себестоимость", "Скачайте шаблон и укажите себестоимость одной единицы каждого артикула. Можно также вставить строки в поле и нажать «Загрузить».", "Import costs", "Put one unit cost per product code into the template, or paste rows into the text box and import."],
    ["documents", "Документы WB", "Разверните список и проверьте документы каждой карточки в кабинете продавца. Цены и документы меняются отдельно.", "WB documents", "Expand the list and check each card in the seller account. Price changes do not update documents."],
    ["compare", "Один товар на разных площадках", "Система сопоставляет товары по артикулу продавца. Проверьте совпадение и сравните цены для покупателя. Диапазон в фильтре можно задать как 200-400.", "Compare the same item", "Items are matched by seller code. Verify the match and compare buyer prices. Use 200-400 to filter by a range."],
    ["loaded", "Покажите только изменения", "После импорта включите этот фильтр, чтобы проверить только загруженные позиции.", "Check recent imports", "Toggle this filter to check just the imported items."],
    ["removeCost", "Удаление стоимости", "Корзина удаляет сохранённую себестоимость артикула. Проверьте строку перед удалением, от неё зависит расчёт прибыли.", "Remove unit cost", "The bin removes a saved cost. Check the row first because profit calculations use this value."],
    ["costs", "Проверьте импорт", "Сверьте несколько артикулов и сумм. После загрузки можно оставить на экране только загруженные позиции.", "Check the import", "Check a few product codes and amounts. After import you can filter to the uploaded rows."],
  ],
  pnl: [
    ["title", "Доходы и расходы", "Посмотрите, как меняется прибыль после вычета себестоимости, комиссий и других расходов. Для сравнения месяцев выберите полные месяцы.", "Profit and loss", "See profit after costs, fees and other expenses. Choose full months for monthly comparisons."],
    syncFinance,
    ["expense", "Расходы вне площадки", "Укажите дату, категорию и сумму, например за аренду. Добавьте пояснение. Проверьте, что расход ещё не внесён, и сохраните его один раз.", "External costs", "Enter date, category and amount, such as rent. Add a note and check for duplicates before saving."],
    ["summary", "От выручки к прибыли", "Читайте карточки слева направо. По разнице между соседними суммами видно, сколько вычли на каждом этапе.", "From revenue to profit", "Read the cards from left to right. Differences between adjacent totals show deductions at each stage."],
    bridge,
    ["monthly", "Итоги по месяцам", "Сравните результаты разных площадок за один месяц. Косвенные расходы показаны отдельно.", "Compare months", "Compare marketplaces within one month. Indirect costs appear separately."],
    ["structure", "На что уходят деньги", "Найдите самые крупные статьи расходов. Сверьте суммы с разделом «Финансы».", "Expense breakdown", "Find the largest expense categories and check them against Finance."],
    ["expenses", "Внесённые расходы", "Проверьте даты и категории ручных записей перед повторным вводом.", "Recorded expenses", "Check dates and categories before adding another manual entry."],
  ],
  taxes: [
    ["title", "Как читать расчёт", "Проверьте период и источник цифр. Значения в этом разделе помогают сверить отчёт. Для окончательного расчёта уточните условия у бухгалтера.", "Read the estimate", "Check dates and sources. Use the report for reconciliation and confirm final figures with your accountant."],
    ["summary", "База и сумма", "Сначала найдите сумму, от которой ведётся расчёт. Сверьте её с отчётом реализации и проверьте ставку.", "Base and amount", "Check the starting amount against the sales report, then verify the rate."],
    ["status", "Насколько точны данные", "Знак «≈» отмечает предварительный расчёт. После закрытия отчёта вернитесь к тем же датам и сравните итог.", "Estimate status", "The ≈ symbol marks an estimate. Recheck the same period after the report closes."],
    ["tax", "Сверка по строкам", "Проверьте, какой период попал в каждую строку. Сумма выплаты после комиссий и база расчёта могут различаться.", "Reconcile rows", "Check the period on each row. Payout after fees may differ from the calculation base."],
  ],
  history: [
    ["title", "Посмотрите данные в прошлом", "Здесь можно узнать, что система знала о товаре в конкретный момент. Просмотр истории не меняет текущие данные.", "Look back in time", "See what the system knew at a given moment. Viewing history leaves current data unchanged."],
    ["repo", "Какие данные нужны", "Выберите набор из списка. Под формой указано, с какого дня доступна история.", "Dataset", "Choose a dataset. The note below the form shows when its history begins."],
    ["market", "Площадка", "Выберите одну площадку или оставьте все для общей проверки.", "Marketplace", "Select one marketplace or keep all selected."],
    ["time", "Дата и время", "Укажите интересующий момент по московскому времени. Например, выберите время перед изменением цены.", "Date and time", "Use Moscow time, for example just before a price change."],
    ["show", "Получите снимок", "Нажмите кнопку. Для сравнения повторите запрос с другой датой и найдите ту же позицию.", "View a snapshot", "Run the query. Repeat with another date and compare the same item."],
    ["pages", "Листайте результаты", "Кнопки переводят к предыдущей или следующей части списка для выбранного момента.", "Browse results", "Move through pages for the selected time."],
  ],
  pim: [
    ["title", "Каталог товаров", "Здесь собраны названия, описания и свойства товаров. Выберите нужный кабинет, чтобы не перепутать похожие карточки.", "Product catalogue", "Manage names, descriptions and product details. Check the account before editing similar items."],
    ["tabs", "Товары, бренды и категории", "Подготовьте бренды и категории на соседних вкладках. После этого их можно выбрать в карточке товара.", "Products, brands and categories", "Add brands and categories on their tabs, then choose them on the product card."],
    ["search", "Найдите карточку", "Введите часть названия или артикул. Сверьте код товара и площадку в строке.", "Find a card", "Search by product name or code and check the marketplace."],
    ["product", "Как изменить товар", "Откройте редактирование. Проверьте название, описание, бренд и категорию. Для описания можно подготовить черновик с помощью ИИ.", "Edit a product", "Open the editor to review name, description, brand and category. AI can draft a description."],
    ["editor", "Заполните карточку", "Проверьте код над формой. Выберите подходящие бренд и категорию, укажите название и свойства товара.", "Card details", "Check the code above the form and choose the correct brand and category. Fill in the name and details."],
    ["save", "Проверьте описание", "Перечитайте созданный текст и исправьте неточности. Сохраните изменения или отмените редактирование.", "Check the description", "Review the generated text, correct details and save or cancel."],
    ["brands", "Новый бренд", "Проверьте список на повторы. Откройте форму добавления, укажите данные бренда и сохраните.", "Add a brand", "Check for duplicates, open the form and save the brand details."],
    ["categories", "Новая категория", "При добавлении укажите название. Для вложенной категории выберите родительскую, например «Дом» для «Текстиля».", "Add a category", "Enter a name. Select a parent when creating a subcategory, such as Textiles under Home."],
  ],
  integrations: [
    ["title", "Как передаются данные", "Сюда загружаются отчёты площадок. Отсюда же можно отправлять остатки и уведомления. Перед отправкой обязательно проверьте получателя.", "Data exchange", "Import marketplace reports or send stock levels and notifications. Always verify the recipient before sending."],
    ["sklad", "Связь с BormoSklad", "Здесь можно связать магазин со складом. Сверьте адрес второй системы и подтвердите подключение по инструкции на карточке.", "Connect BormoSklad", "Check the warehouse address and follow the instructions on the card to confirm the connection."],
    ["tabs", "Выберите направление", "Синхронизация получает отчёты. Остатки отправляют количество товаров на площадку. Вебхуки сообщают другим программам о событиях. В журнале виден результат доставки. Запустите подсказки на нужной вкладке.", "Choose a task", "Sync imports reports. Stock updates send quantities. Webhooks notify other applications. Logs show delivery results. Each tab has its own tour."],
    ...sync,
    ["stocks", "Куда уйдут остатки", "Сначала выберите конкретную площадку вверху. При общем выборе изменения могут уйти сразу на несколько площадок.", "Stock destination", "Select one marketplace above. A combined selection can send changes to multiple marketplaces."],
    ["rows", "По одному товару на строку", "Введите артикул и количество через запятую. Если требуется номер склада, добавьте его третьим значением. Следуйте образцу над полем.", "One product per line", "Separate the code and quantity with a comma. Add the warehouse ID when required, following the example above."],
    ["quantity", "Количество по умолчанию", "Это число используется для строк без количества. Пустое значение может означать нулевой остаток. Проверьте каждую строку.", "Default quantity", "Rows without a quantity use this value. A blank can mean zero stock. Review every row."],
    ["warehouse", "Номер склада", "Здесь укажите склад для строк без своего номера. Сверьте номер в кабинете продавца.", "Warehouse ID", "Set the default warehouse for rows without an ID. Verify it in the seller account."],
    ["send", "Перед отправкой", "Эта кнопка может изменить доступный остаток в магазине. Проверьте адресата и количество. После отправки посмотрите результат по каждой позиции.", "Before sending", "This can change live stock. Check the destination and quantities, then review each result."],
    ["subscription", "Подписка на события", "Задайте понятное название, адрес получателя и список событий. После создания сохраните секрет в надёжном месте. Он показывается один раз.", "Subscribe to events", "Name the connection, enter the destination and select events. Store the secret securely when it appears. It is shown once."],
    ["endpoint", "Получатель", "Укажите адрес HTTPS, который вам дал администратор принимающей системы. Отметьте только нужные события.", "Destination", "Use the HTTPS address supplied by the receiving system’s administrator and select only required events."],
    ["secret", "Сохраните секрет", "Перед закрытием скопируйте его в менеджер паролей. Он понадобится для проверки подлинности уведомлений.", "Save the secret", "Copy it into a password manager before closing. The recipient needs it to verify notifications."],
    ["manage", "Управление подпиской", "Отправьте пробное событие и посмотрите журнал. При замене секрета обновите его у получателя. Корзина удаляет подписку.", "Manage subscription", "Test delivery and check the log. Update the recipient after rotating a secret. The bin deletes the subscription."],
    ["logs", "Дошло ли событие", "Проверьте время и статус. Если доставка не удалась, сверьте адрес и доступность получателя.", "Delivery status", "Check time and status. For failed deliveries verify the address and availability of the recipient."],
  ],
  watermarks: [
    ["title", "До какого момента загружены данные", "Водяной знак — отметка времени, до которой обработаны данные источника. По ней можно заметить отставание загрузки.", "Import progress", "A watermark records how far an import progressed. Use it to spot delays."],
    ["summary", "Охват загрузки", "Проверьте количество источников и кабинетов. Если нужного кабинета нет, проверьте его подключение.", "Coverage", "Check the source and account counts. Verify the connection if an account is missing."],
    ["sources", "Сравните две даты", "Найдите источник и кабинет. Время водяного знака относится к данным, время обновления — к самой записи. При отставании проверьте «Запуски задач».", "Compare timestamps", "Find the source and account. The watermark tracks data, while update time tracks the record itself. Check task runs if data lags."],
  ],
  taskRuns: [
    ["title", "Проверка фоновых задач", "Здесь видно, когда система загружала и обрабатывала данные. Начните со времени последнего запуска.", "Check background jobs", "Review when the system fetched and processed data. Start with the latest run."],
    ["limit", "Глубина списка", "Число задаёт количество последних запусков. Увеличьте его, если нужная задача выполнялась давно.", "Results limit", "Increase the number of recent runs to see older jobs."],
    ["summary", "Сколько задач завершилось", "Сравните успешные запуски и ошибки. Доля успеха относится к загруженному списку.", "Success rate", "Compare successes with failures. The rate covers only the loaded runs."],
    ["runs", "Как разобраться в ошибке", "Введите failed в фильтре статуса. Прочитайте сообщение и запишите название, время и номер запуска для администратора.", "Investigate an error", "Filter status by failed. Note the message, task name, time and run ID for the administrator."],
  ],
  adminActions: [
    ["title", "Ручной запуск операций", "Эти команды работают с данными всей установки. Для обычной загрузки используйте блок синхронизации. Обучение не запускает команды.", "Manual operations", "These commands affect the installation. Use the sync panel for normal imports. This tour runs no commands."],
    ...sync,
    ["action", "Что нужно сделать", "Загрузка получает данные, преобразование подготавливает их, пересчёт обновляет отчёты. Очистка удаляет старые записи. Выбирайте её только при наличии резервной копии.", "Choose an operation", "Import fetches data, transforms prepare it and rebuilds refresh reports. Cleanup deletes old records. Confirm backups before using it."],
    ["params", "Количество дней", "Для загрузки это глубина истории. Для очистки проверьте срок хранения. Перед запуском ещё раз сверьте выбранное действие.", "Number of days", "For imports this is the history window. For cleanup check the retention period. Verify the action before running."],
    ["run", "Запуск", "Нажимайте один раз. После ответа проверьте «Запуски задач». Принятый запрос ещё не означает, что работа закончена.", "Run", "Click once and check Task runs. An accepted request can still be waiting for processing."],
    ["result", "Ответ сервера", "Сохраните номер задачи для проверки. При ошибке прочитайте сообщение, прежде чем повторять запрос.", "Server response", "Keep the task ID for follow-up. Read any error before retrying."],
  ],
  system: [
    ["title", "Работает ли система", "Проверьте эту страницу, если отчёты не открываются. Она показывает состояние приложения и сервисов, от которых оно зависит.", "System status", "Check here if reports fail to open. See the app and its supporting services."],
    ["health", "Три проверки", "Первая карточка показывает, отвечает ли приложение. Вторая — готово ли оно обрабатывать запросы. Третья обобщает состояние подключённых сервисов.", "Three checks", "The first card checks whether the app responds. The second shows readiness. The third summarises service health."],
    ["services", "Куда смотреть при сбое", "ClickHouse хранит отчёты, Redis помогает обрабатывать запросы. Найдите строку с ошибкой и передайте администратору название сервиса и время проверки.", "Where to look", "ClickHouse stores data. Redis supports request processing. Send the affected service name and check time to the administrator."],
  ],
  settings: [
    ["title", "Настройки", "Управляйте учётной записью, ключом доступа, названием магазина, подключениями маркетплейсов и интеграциями.", "Settings", "Manage your account, access key, shop name, marketplace connections, and integrations."],
    ["settingsCategories", "Группы настроек", "Фильтруйте разделы настроек по категориям или просматривайте все параметры на одном экране.", "Settings groups", "Filter settings by category or view all parameters on one screen."],
  ],
};

const freshness = ["freshness", "Насколько свежие данные", "Здесь показано время обновления. Если отчёт отстаёт, откройте «Синхронизацию данных» справа и проверьте загрузку.", "How current is the report?", "Check the update time. Open Data sync on the right to investigate missing recent figures."];
const preferences = [
  ["profile", "Ваша учётная запись", "Здесь показаны пользователь и его права. От роли зависит, какие разделы и действия вам доступны.", "Your account", "Check your identity and role. Your role determines which actions are available."],
  ["apiKey", "Ключ доступа", "Меняйте ключ только при подключении по ключу. Не пересылайте его в чаты и не включайте в снимки экрана.", "Access key", "Only change this for key-based access. Keep the key out of chats and screenshots."],
  ["remember", "Сохранение входа", "На общем компьютере оставьте эту отметку выключенной. Завершив работу, нажмите кнопку выхода.", "Remember this device", "Keep this off on a shared device. Sign out after use."],
  ["organization", "Организация", "Администратор может выбрать организацию по её идентификатору. Перед работой сверьте название магазина.", "Organisation", "Administrators can select an organisation by ID. Check the shop name before continuing."],
  ["apiBase", "Адрес сервера", "Оставьте исходный адрес, если администратор не выдал вам другой адрес BormoStats.", "Server address", "Keep the original address unless your administrator provides a different BormoStats URL."],
  ["connections", "Подключения магазинов", "Выберите площадку и кабинет. После обновления ключей проверьте статус загрузки в разделе интеграций.", "Shop connections", "Choose the marketplace and account. After updating keys, check sync status in Integrations."],
  ["logout", "Выход", "Завершите сеанс, когда закончите работу. Для следующего входа понадобятся ваши учётные данные.", "Sign out", "End the session when you finish. You will need your credentials to sign in again."],
];
const toolbar = ["toolbar", "Обновление и язык", "Круглая стрелка перезагружает страницу. Соседняя кнопка переключает русский и английский язык.", "Refresh and language", "Use the circular arrow to reload the page and the adjacent button to switch languages."];
const settings = ["settings", "Где найти настройки", "Откройте раздел «Настройки» в боковом меню, чтобы проверить учётную запись, настроить подключения и выйти из системы. Здесь же можно вернуть скрытую кнопку обучения.", "Settings", "Open Settings in the sidebar to check your account, manage available connections, sign out or restore the tour button."];
const warehouse = ["warehouseLink", "Перейдите на склад", "Кнопка открывает подключённый BormoSklad в новой вкладке.", "Open the warehouse", "Open your connected BormoSklad in a new tab."];

export const ALL_TOUR_PAGES = Object.keys(pages);
export const TOUR_PAGES = ALL_TOUR_PAGES.filter((key) => key !== "login");

export function pageSteps(page) {
  const entries = pages[page];
  if (!entries) return [];
  const [intro, ...specific] = entries;
  if (page === "login") return [intro, ...specific];
  const global = ["rnp", "dashboard", "sales", "economics", "finance", "cashflow", "stocks", "funnel", "ads", "reviews", "kpis", "pnl", "taxes", "abcXyz", "salesMonthly", "pim", "integrations"];
  const fulfillmentPages = ["stocks", "sales", "economics", "pnl"];
  const controls = [
    ...(global.includes(page) ? [account, period] : []),
    ...(fulfillmentPages.includes(page) ? [fulfillment] : []),
  ];
  const tableHelp = specific.some(([anchor]) => anchor === "table") ? [] : [table];
  return [intro, ...controls, ...specific, empty, ...tableHelp, excel, more, freshness, warehouse, toolbar, settings, ...preferences];
}
