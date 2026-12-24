<div align="center">

<img src="docs/images/logo.png" alt="Логотип BormoStats" width="128" height="128">

# BormoStats

**Self-hosted аналитика, поартикульная юнит-экономика, управление ценами и автоматизация для продавцов Wildberries, Ozon и Яндекс Маркета.**<br>
Продажи, юнит-экономика, финансы, налоги, остатки, реклама и отзывы в одном месте — на вашем сервере и под вашими ключами.

[![CI](https://github.com/Bormotoon/BormoStats/actions/workflows/ci.yml/badge.svg)](https://github.com/Bormotoon/BormoStats/actions/workflows/ci.yml)
[![Релиз](https://img.shields.io/github/v/release/Bormotoon/BormoStats?label=%D1%80%D0%B5%D0%BB%D0%B8%D0%B7&color=0E7490)](https://github.com/Bormotoon/BormoStats/releases/latest)
[![Лицензия: GPL-3.0](https://img.shields.io/badge/%D0%BB%D0%B8%D1%86%D0%B5%D0%BD%D0%B7%D0%B8%D1%8F-GPL--3.0-blue.svg)](LICENSE)
[![Последний коммит](https://img.shields.io/github/last-commit/Bormotoon/BormoStats?label=%D0%BF%D0%BE%D1%81%D0%BB%D0%B5%D0%B4%D0%BD%D0%B8%D0%B9%20%D0%BA%D0%BE%D0%BC%D0%BC%D0%B8%D1%82&color=6D28D9)](https://github.com/Bormotoon/BormoStats/commits/main)
<br>
[![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.135-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)](https://react.dev/)
[![ClickHouse](https://img.shields.io/badge/ClickHouse-26.3_LTS-FFCC01?logo=clickhouse&logoColor=black)](https://clickhouse.com/)
[![Celery](https://img.shields.io/badge/Celery-5.6-37814A?logo=celery&logoColor=white)](https://docs.celeryq.dev/)
[![Redis 8](https://img.shields.io/badge/Redis-8-FF4438?logo=redis&logoColor=white)](https://redis.io/)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](infra/docker/docker-compose.yml)
<br>
[![Поддержать](https://img.shields.io/badge/%E2%9D%A4-%D0%9F%D0%BE%D0%B4%D0%B4%D0%B5%D1%80%D0%B6%D0%B0%D1%82%D1%8C%20%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82-E53935)](https://www.donationalerts.com/r/bormotoon)
[![педобраз.рф](https://img.shields.io/badge/%D0%BF%D0%B5%D0%B4%D0%BE%D0%B1%D1%80%D0%B0%D0%B7.%D1%80%D1%84-%D1%81%D1%82%D1%80%D0%B0%D0%BD%D0%B8%D1%86%D0%B0_%D0%BF%D1%80%D0%BE%D0%B5%D0%BA%D1%82%D0%B0-D64500)](https://xn--80abidn3bem.xn--p1ai/projects/bormostats/)
[![PR приветствуются](https://img.shields.io/badge/PR-%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82%D1%81%D1%82%D0%B2%D1%83%D1%8E%D1%82%D1%81%D1%8F-brightgreen.svg)](CONTRIBUTING.md)

[English](README.en.md) · **Русский**

[Возможности](#-возможности) ·
[Скриншоты](#-скриншоты) ·
[Быстрый старт](#-быстрый-старт) ·
[Архитектура](#-архитектура) ·
[API](#-api) ·
[Настройка](#-настройка) ·
[Безопасность](#-безопасность) ·
[Документация](#-документация) ·
[Участие](#-участие-в-разработке)

🌐 Страница проекта: **[педобраз.рф/projects/bormostats](https://xn--80abidn3bem.xn--p1ai/projects/bormostats/)**

</div>

<br>

<p align="center">
  <img src="docs/screenshots/ru/dashboard.png" alt="Дашборд BormoStats: задачи на сегодня, состояние сервисов, выручка, балансы, чистая прибыль после налогов, себестоимость остатков, динамика выручки и расходов на рекламу" width="100%">
</p>

> [!NOTE]
> На всех скриншотах — **вымышленный демо-магазин** на Wildberries, Ozon и Яндекс Маркете: данные генерирует
> [`frontend/scripts/readme-screenshots.mjs`](frontend/scripts/readme-screenshots.mjs) вместо настоящего API.
> Реальных данных продавцов здесь нет.

---

## 💡 Зачем это нужно

Личные кабинеты Wildberries, Ozon и Яндекс Маркета показывают картину кусками: продажи в одном отчёте,
реализация и выплаты в другом, реклама в третьем — и ни один не сводит юнит-экономику всех трёх площадок и нескольких
юрлиц вместе. Облачные SaaS-сервисы аналитики решают это, но просят ваши API-ключи и хранят всю коммерческую тайну на своих серверах.

BormoStats — **единственная на рынке полнофункциональная self-hosted альтернатива**. Он забирает данные через **официальные API продавца**
ваших кабинетов в колоночное хранилище ClickHouse на вашем сервере и даёт поверх него быстрый веб-интерфейс на React 19,
REST API, BI-дашборды и уведомления в Telegram. А ещё инструменты, которые действуют сами: умный репрайсер, удерживающий
цену для покупателя (с учётом индекса цен и предельной цены акций Ozon), биддер рекламы и ответы на отзывы с помощью ИИ.
Любая запись на маркетплейс проходит через **двухфазный журнал подтверждения** (`pending` → `applied` → `confirmed` со сверкой чтением после записи),
по умолчанию работает в режиме **симуляции (dry-run)** и включается в боевой режим только глобальным рубильником (`MARKETPLACE_ACTIONS_ENABLED=true`).

## ✨ Возможности

<table>
<tr>
<td width="50%" valign="top">

### 📊 Мультимаркетплейс-аналитика и финансы

- **Три площадки в единой модели**: **Wildberries**, **Ozon** и **Яндекс Маркет** с фильтрацией по каждой площадке, кабинету (юрлицу) или сводно по всем сразу, а также поддержкой **нескольких Campaign ID ЯМ** (`FBY`/`FBS`/`DBS`/`Express` одного `Business ID`)
- **Сквозной разрез по модели фулфилмента (`FBO/FBW/FBY` | `FBS` | `DBS/rFBS`)**: единый фильтр и бейджи моделей в «Остатках», «Продажах», «Экономике» (вкл. детализацию операций) и «P&L» для всех трёх площадок без двойного счёта общекабинетных и внешних расходов
- **Экономика по артикулам v2 (`/#/economics`)**: потоковый $O(N + S)$ движок, до **95 раскрывающихся колонок**, детализация до операции (`operations` drilldown), режим признания (`По операциям` / `По доставке`), продажи РФ и выкупы ЕАЭС/СНГ, привязанная к SKU реклама, строка «Расходы без привязки», налог по реализации, операционная и чистая прибыль, ROI, ABC и многолистовой XLSX-экспорт с листом `Operations`
- **Универсальная воронка и когорты SKU (`/#/funnel`)**: 50+ метрик трафика, авто/CPC рекламы, оборачиваемости, 90-дневной выкупаемости и прогноза юнит-экономики когорты заказа + ручной дозагруз отчётов воронки из `.xlsx`/`.csv`
- **Финансы и историческая оценка остатков (`as_of`)**: балансы кабинетов и ежедневные начисления с точной разбивкой (комиссия, эквайринг, логистика, обратная логистика, хранение, приёмка, штрафы, выплаты); оценка себестоимости складских остатков на любую дату (`as_of`)
- **Дневной и месячный P&L + Налоги (`/#/pnl`, `/#/taxes`, `/#/sales-monthly`)**: календарное распределение датированных и месячных косвенных расходов, настройки налогообложения на уровне каждого кабинета (`dim_tax_settings`: УСН Доходы / Доходы − Расходы / ОСНО / НДС для WB, Ozon и ЯМ), учёт факторинга Ozon, расчёт налога по отчётам реализации (`Подтверждён` по закрытым актам / `Оценка` по открытым дням), калькулятор УСН 6% + 1% свыше 300 тыс. ₽ и сводка продаж по месяцам за период до 730 дней
- **Операционный РНП и План-Факт (`/#/rnp`)**: месячные планы по марже, среднему чеку, выкупу и ДРР, мониторинг темпа выполнения месяца (Pacing) с динамическим пересчётом остатка, ежедневная матрица РНП по SKU (ДРР по заказам и по выкупам), журнал гипотез и заметок на графиках, внешняя реклама и самовыкупы по SKU, 4-листовой экспорт в Excel
- **Двойной ABC/XYZ-анализ (`/#/abc-xyz`)**: матрица **Выручка × Маржа** (с маркером убыточности `D`), стоимость остатков, `ROI`, `GMROI`, оборачиваемость, экспорт в `.xlsx` и **KPI за 30 дней**
- **Сравнение воронок «До / После» (`/#/funnel`)**: дельта по всем шагам воронки между двумя произвольными периодами с привязкой заметок и гипотез
- **Реклама (`/#/ads`)**: многовкладочный обзор («Показы», «Продажи», «Отзывы», «Сверка») по WB, Ozon и Я.Маркету с дуальными датасетами буста показов (`CLICKS`/`SHOWS`), 6-листовым XLSX-экспортом и маркерами гипотез
- **Финансовый блок «Финдиректор» (`/#/cashflow`, `/#/balance`, партии в `#/stocks`, только `Owner`/`Admin`)**: партионная себестоимость **Landed Cost / FIFO / Weighted Avg** (с синхронизацией BormoSklad), ДДС (Cash Flow) с авто-выплатами МП, платёжный календарь с детектором **кассовых разрывов** и алертами в Telegram, учёт займов/инвестиций (проценты → P&L, тело+проценты → ДДС) и **Управленческий баланс** (активы, дебиторка всех 3 площадок, пассивы, собственный капитал, капитализация `k × EBITDA`)
- **Excel везде**: фильтрация под каждым столбцом (`> 100`, `10-20`), сортировка и мгновенная выгрузка любой таблицы в `.xlsx`
- **Встроенное обучение (RU/EN)**: интерактивные пошаговые туры на экране входа и во всех 27 разделах с учётом роли, горячей клавишей `?`, навигацией стрелками и локальным трекингом прогресса (`X из 27`)

</td>
<td width="50%" valign="top">

### 🤖 Умная автоматизация и операционка

- **Цены и умный репрайсер (`/#/pricing`, `/#/repricer`)**:
  - Полный разбор цены: зачёркнутая цена, скидка продавца, скидка площадки (СПП WB, баллы за скидки Ozon, софинансирование Я.Маркета), цена для покупателя, удержания, себестоимость, маржа и точка безубыточности
  - Держит заданную цену **для покупателя**; лаконичный шаблон Excel из 2 колонок и массовая загрузка с пометкой «загружено из файла»
  - **Индекс цен и предельная цена Ozon**: плавно снижает цену на шаг `max_step_pct` при `КРАСНОМ` индексе цен (не ниже желаемой), не повышает при `ЖЁЛТОМ` и синхронизирует `min_price` (предельную цену), чтобы автоакции Ozon не продавали товар за полцены
  - **Поведение без продаж**: удержание желаемой цены как цены продавца (`seller_price`) или по медиане кабинета (`account_median`) до первой продажи
  - **Проверка документов WB**: предупреждает о карточках WB без галочки «Документы, подтверждающие безопасность, не требуются»
- **Умный Автобиддер v2 (`/#/bidder`)**: алгоритмическое управление ставками для **WB** (CPM + поисковые кластеры/авто-минусация `FULL/PFO/GAP`), **Ozon** (Ozon Performance CPC/CPM и бюджет) и **Яндекс Маркета** (% буста) — контроллер `DRR → CPO` от фактического чека и юнит-экономики, адаптивные окна + байесовское сглаживание CTR/CR, связка с РНП-планом, расписание `7×24`, дежурная ставка, защита остатков, режим `A/B Hold`, позиционные стратегии на данных расширения и объяснимый журнал решений (`fct_bidder_decisions`)
- **Работа с отзывами (`/#/reviews`)**: неотвеченные отзывы с WB, Ozon и Я.Маркета, черновики ответов от ИИ / локального `llama.cpp`, шаблоны по оценкам (`{имя}`, `{товар}`), опциональные автоответы по оценке (1–5) и тексту комментария, а также **история опубликованных AI-ответов** с inline-редактированием (WB, Ozon, ЯМ) и удалением (Ozon, ЯМ)
- **Задачи дня и YAML-правила**: ежедневный поиск аномалий (низкая оборачиваемость, высокий ДРР, залежавшийся товар) → список задач на дашборде и утренний дайджест в Telegram (без `eval`)

</td>
</tr>
<tr>
<td valign="top">

### 🗄️ Платформа данных и интеграции

- **Инкрементальные коллекторы** с водяными знаками (`sys_watermarks`), экспоненциальными ретраями, circuit breaker, возобновляемым backfill при лимитах API (`HTTP 429`/`420`), настройками синхронизации по кабинетам и маскированием секретов в выделенных очередях Celery (`wb`, `ozon`, `ym`)
- **Трёхслойное хранилище ClickHouse**: `raw_*` → `stg_*` → `mrt_*` (82 версионированных миграции с проверенными rollback-скриптами, ограниченными кэшами, spill-to-disk и дефолтным лимитом памяти `4g`)
- **Git-подобное хранилище истории (`/#/history`)**: неизменяемый архив (`hist_objects`, `hist_commits`, `hist_refs`, `hist_changes`) каждого снимка карточки и каждой загруженной строки отчёта — можно посмотреть состояние любой карточки или таблицы на любую минуту по Москве
- **PIM (`/#/pim`)**: единый каталог товаров, бренды, категории, inline-редактирование и ИИ-генератор SEO-описаний для WB, Ozon и Я.Маркета
- **Самодостаточный Docker-appliance**: запуск без Python/Node.js на хосте, автоматический init-контейнер `migrator`, безопасное обновление `make upgrade` с предрелизным бэкапом и TTL системных таблиц
- **Двусторонняя интеграция с BormoSklad (`BormoBridge v1`)**: событийная передача FIFO/AVCO-себестоимости и OPEX, зеркалирование FBO-остатков, автовыгрузка отчётов реализации по расписанию, PIM-каталог, 1-клик черновики закупок и пакетное FBS-делегирование
- **Интеграции (`/#/integrations`)**: единый эндпоинт выгрузки остатков (`POST /api/v1/integrations/stock/update`) для 1С / МойСклад (с поддержкой режимов `grouped` и `partner` складов Я.Маркета) и вебхуки с HMAC-подписью
- **Браузерное расширение v1.4.0 и аналитика конкурентов**: клиентский оверлей цен конкурентов с разделением кошельков/карт (`wb_wallet` / `ozon_card` / `yandex_pay`), флагами фейковых скидок и раздельных органических/рекламных позиций в выдаче WB, Ozon и Яндекс Маркета, плюс opt-in наблюдаемость обхода и детерминированный анализ сигналов отзывов (примитивы парсинга цен, защиты от ловушек и сигналов адаптированы из [Vladimir-Human/ru-marketplace-mcp](https://github.com/Vladimir-Human/ru-marketplace-mcp), MIT)
- **Metabase**: произвольные SQL-запросы и собственные дашборды под read-only пользователем

</td>
<td valign="top">

### 🛡️ Защита и готовность к продакшену

- **Мультиарендность и RBAC**: организации, роли (`owner`, `admin`, `manager`, `analyst`, `viewer`), личные API-ключи (`bsk_…`), хранящиеся в виде солёных `scrypt`-хешей
- **Защита себестоимости и финансов**: строгое маскирование закупочных цен (`cost_price_rub`), юнит-экономики и финансовых сводок (`ManagerAuth`) для ролей `viewer`/`analyst` в API, CSV-выгрузках и ключах кэша Redis
- **Мгновенный отзыв сессий**: смена пароля, сброс администратором или изменение прав участника организации немедленно отзывают активные сессии и сбрасывают in-memory кэш авторизации
- **Эшелонированная безопасность**: защитные HTTP-заголовки (`CSP`, `HSTS`, `X-Frame-Options`, `nosniff`, `Cache-Control: no-store` для API включая ошибки), защита парсера `.xlsx` от zip-бомб и переполнения буфера, экранирование формул (CSV injection) в заголовках и строках выгрузок, защита от path traversal и валидация схем URL картинок в UI
- **Изолированные контейнеры и локальные шрифты**: запуск не от `root`, read-only корневая ФС, `no-new-privileges`, вход только через TLS в Nginx, локальная раздача шрифтов (`Manrope`, `IBM Plex Mono`) без обращений к внешним CDN
- **Цепочка поставок**: зависимости с зафиксированными хешами, Docker-образы по SHA-256 digest, `pip-audit`, `npm audit`, Grype и генерация SPDX SBOM в CI

</td>
</tr>
</table>

### Границы проекта

- ✅ Собирает данные **только ваших** кабинетов через официальные API Wildberries, Ozon и Яндекс Маркета
- ✅ Полностью self-hosted — ничего не уходит третьим лицам (необязательные ИИ-функции обращаются к OpenAI-совместимому API, который *вы* укажете; шрифты и статика раздаются локально)
- ✅ Необязательное отслеживание конкурентов касается только явно перечисленных вами артикулов и поисковых запросов
- ❌ Не парсит каталоги маркетплейсов целиком, не использует прокси-фермы и не собирает чужие доли рынка

## 📸 Скриншоты

<table>
<tr>
<td width="50%"><img src="docs/screenshots/ru/economics.png" alt="Страница «Экономика по артикулам»"><br><sub><b>Экономика по артикулам v2</b> — до 95 раскрывающихся колонок по каждому SKU на WB, Ozon и Я.Маркете, фильтр моделей фулфилмента (FBO/FBS/DBS), режим признания и детализация операций</sub></td>
<td width="50%"><img src="docs/screenshots/ru/rnp.png" alt="Страница «Операционный РНП и План-Факт»"><br><sub><b>Операционный РНП и План-Факт</b> — темп выполнения плана месяца (Pacing), окна «Вчера / 7 дней / MTD», ДРР по заказам и выкупам, мониторинг по SKU и журнал гипотез</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/cashflow.png" alt="Страница «ДДС и платёжный календарь»"><br><sub><b>ДДС и платёжный календарь</b> — движение денежных средств по видам деятельности и площадкам, сверка остатков, авто-выплаты МП, детектор кассовых разрывов и займы</sub></td>
<td><img src="docs/screenshots/ru/balance.png" alt="Страница «Управленческий баланс»"><br><sub><b>Управленческий баланс</b> — активы, дебиторка всех 3 площадок, остатки по себестоимости, пассивы, собственный капитал, капитализация <code>k × EBITDA</code> и сверка P&amp;L ↔ ДДС ↔ Баланс</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/bidder.png" alt="Страница «Умный Автобиддер v2»"><br><sub><b>Умный Автобиддер v2</b> — стратегии ДРР/CPO для WB, Ozon и Я.Маркета, режим <code>A/B Hold</code>, расписания 7×24, поисковые кластеры и объяснимая память решений</sub></td>
<td><img src="docs/screenshots/ru/ads.png" alt="Страница «Реклама»"><br><sub><b>Реклама</b> — многовкладочный обзор (Показы, Продажи, Отзывы, Сверка) по WB, Ozon и Я.Маркету, атрибуция кликов/показов, статусы источников и маркеры гипотез</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/pricing.png" alt="Страница «Цены»"><br><sub><b>Цены и репрайсер</b> — от зачёркнутой цены до цены покупателя, индекс цен Ozon, проверка галочки документов WB, шаблон и импорт Excel</sub></td>
<td><img src="docs/screenshots/ru/funnel.png" alt="Страница «Воронка и когорты SKU»"><br><sub><b>Воронка и когорты SKU</b> — 50+ метрик воронки, сравнение «До / После», выкупаемость за 90 дней, прогноз прибыли когорты и импорт Excel-отчётов</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/stocks.png" alt="Страница «Остатки и партии»"><br><sub><b>Остатки и партии</b> — фильтр FBO/FBS/DBS, вкладка партий Landed Cost / FIFO, скорость продаж за 14 дней, прогноз до обнуления и рекомендация к дозаказу</sub></td>
<td><img src="docs/screenshots/ru/abcXyz.png" alt="Страница «Двойной ABC/XYZ и GMROI»"><br><sub><b>Двойной ABC/XYZ + GMROI</b> — матрица Выручка × Маржа (с убыточными <code>D</code> и фильтром «Пожиратели маржи»), стоимость остатков, ROI и GMROI</sub></td>
</tr>
</table>

<details>
<summary><b>Ещё скриншоты</b> — Продажи, Финансы, P&amp;L, Налоги, Отзывы, KPI, Система</summary>
<br>
<table>
<tr>
<td width="50%"><img src="docs/screenshots/ru/sales.png" alt="Страница «Продажи»"><br><sub><b>Продажи</b> — выручка, штуки, возвраты и сумма после комиссии по дням, площадкам и моделям фулфилмента с выгрузкой в Excel</sub></td>
<td width="50%"><img src="docs/screenshots/ru/finance.png" alt="Страница «Финансы»"><br><sub><b>Финансы</b> — балансы кабинетов и постатейная структура начислений и удержаний по всем площадкам</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/pnl.png" alt="Страница P&L"><br><sub><b>P&amp;L</b> — маржинальная, операционная и чистая прибыль после налога по отчётам реализации, фильтр FBO/FBS/DBS, датированные и месячные косвенные расходы</sub></td>
<td><img src="docs/screenshots/ru/taxes.png" alt="Страница «Налоги»"><br><sub><b>Налоги</b> — налогооблагаемая база и статус расчёта налога (подтверждён по закрытым актам / оценка по открытым дням) в разрезе площадок</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/reviews.png" alt="Страница «Работа с отзывами»"><br><sub><b>Отзывы</b> — неотвеченные отзывы со всех трёх площадок, черновики ИИ, локальные автоответы <code>llama.cpp</code> и шаблоны по оценкам</sub></td>
<td><img src="docs/screenshots/ru/kpis.png" alt="Страница KPI"><br><sub><b>KPI</b> — выручка, штуки, возвраты и расходы на рекламу за 30 дней по кабинетам WB, Ozon и Я.Маркета</sub></td>
</tr>
<tr>
<td><img src="docs/screenshots/ru/system.png" alt="Страница «Система»"><br><sub><b>Система</b> — liveness, readiness, задержки зависимостей и срез метрик Prometheus</sub></td>
<td></td>
</tr>
</table>
</details>

Интерфейс двуязычный (русский / английский), язык переключается на лету.

## 🚀 Быстрый старт

**Понадобятся:** только Docker с Compose v2 и `make` (Python, `.venv` и Node.js на хосте не требуются). Ключи маркетплейсов для установки не нужны.

```bash
git clone https://github.com/Bormotoon/BormoStats.git
cd BormoStats
make init ENV=dev        # или ENV=stage / ENV=prod
```

`make init` копирует `.env.<env>.example` в `.env` и заполняет все секреты (ClickHouse, Redis, ключ
администратора, токены вебхуков и метрик) стойкими случайными значениями. Можно оставить все поля маркетплейсов пустыми. Подключайте только нужные маркетплейсы в веб-интерфейсе после установки. Названия полей совпадают с переменными для прежних установок:

| Переменная | Где взять |
|---|---|
| `WB_TOKEN_STATISTICS`, `WB_TOKEN_ANALYTICS` | Кабинет WB → Настройки → Доступ к API (категории «Статистика», «Аналитика») |
| `OZON_CLIENT_ID`, `OZON_API_KEY` | Ozon Seller → Настройки → API-ключи |
| `OZON_PERF_CLIENT_ID`, `OZON_PERF_CLIENT_SECRET` | Рекламный кабинет Ozon → Настройки → API *(необязательно, для рекламы и поартикульных отчётов)* |
| `YM_API_KEY`, `YM_BUSINESS_ID`, `YM_CAMPAIGN_ID` | Кабинет продавца Яндекс Маркета → Настройки → Модули и API *(необязательно; в `YM_CAMPAIGN_ID` можно указать несколько Campaign ID через запятую — FBY, FBS, DBS, Express одного кабинета)* |

Для первого запуска достаточно Docker и Docker Compose (Python, `.venv` и Node.js на хосте не требуются):

```bash
make up
```

Стек сам создаст `.env`, сгенерирует TLS-сертификаты, поднимет ClickHouse и Redis, через контейнер `migrator` создаст пользователей БД и применит миграции, а в конце выведет ссылку на UI и ключ установки `ADMIN_API_KEY`. Для безопасного обновления с автоматическим бэкапом используйте `make upgrade`.

| Что | Где |
|---|---|
| 🖥️ Веб-интерфейс | <https://localhost:18443/ui/> *(самоподписанный сертификат)* |
| ❤️ Проверка состояния | `curl -k https://localhost:18443/health/live` |
| 📈 Metabase | <http://localhost:13000> *(только loopback)* |

> [!TIP]
> Первая сборка занимает 3–5 минут, следующие используют кэш слоёв Docker. Данные начнут поступать
> после настройки ключей и следующего запуска планировщика; чтобы загрузить историю сразу, используйте **Админ → Backfill**
> (или `POST /api/v1/admin/backfill`).

При первом открытии веб-интерфейса создайте владельца: укажите имя, e-mail (логин), свой пароль и ключ установки `ADMIN_API_KEY` из `.env`. При забытом пароле выберите «Забыли пароль?» и подтвердите владение установкой тем же ключом. Сохраните его на сервере; для обычного входа он не нужен.

В **Настройках → Подключения маркетплейсов** владелец вводит API-ключи, заменяет или отключает их без перезапуска. Ключи хранятся в зашифрованном виде, в интерфейсе отображается только факт наличия. Существующие значения из `.env` действуют до первого сохранения соответствующего подключения. После отключения старые значения не активируются. `make check-tokens` проверяет конфигурацию из `.env`, а не ключи, введённые через UI. Подробности и ограничения — в [документации авторизации](docs/authentication.md).

<details>
<summary><b>Запуск без Docker (на хосте)</b></summary>

Нужны **Python 3.14+**, **Node.js 22+**, **ClickHouse** и **Redis** на хосте.

```bash
make init ENV=dev
# токены маркетплейсов необязательны; направьте CH_HOST / REDIS_URL на свои сервисы
# (очистите REDIS_USERNAME, если в вашем Redis нет ACL-пользователя)
make install   # venv, зависимости, сборка фронтенда, миграции
make run       # бэкенд + Celery worker + Celery beat в одном терминале
```

Для сервера установите идущие в комплекте юниты systemd: `sudo make install-systemd`.

</details>

<details>
<summary><b>Полезные команды make</b></summary>

| Команда | Что делает |
|---|---|
| `make up` / `make upgrade` / `make down` / `make logs` / `make ps` | Управление Docker-стеком и безопасное обновление с бэкапом |
| `make migrate` / `make migrate-status` / `make migrate-verify` | Применить / посмотреть / проверить манифест и откаты миграций ClickHouse |
| `make backup` / `make restore-check` | Резервная копия ClickHouse; проверка чистого восстановления в тестовую БД |
| `make check` | Линтер, проверка форматирования, строгая типизация MyPy, манифест миграций и все тесты |
| `make check-frontend` | `npm ci` + `npm audit` (high/critical) + продакшен-сборка интерфейса |
| `make check-tokens` | Проверка токенов маркетплейсов и доступа к API |
| `make perf-smoke` | Быстрый нагрузочный smoke-тест API |

Полный список — `make help`.

</details>

## 🧩 Архитектура

```mermaid
flowchart LR
    subgraph MP["Маркетплейсы"]
        WB["Wildberries API"]
        OZ["Ozon Seller и Performance API"]
        YM["Yandex Market Partner API"]
    end

    Beat["Celery Beat<br/>планировщик"] --> Worker
    MP -- "сбор данных" --> Worker["Celery workers (wb · ozon · ym · etl)<br/>коллекторы · трансформации · витрины<br/>биддер · репрайсер · отзывы"]
    Worker -. "ставки, цены, остатки, ответы<br/>(2-фазный журнал, симуляция по умолчанию)" .-> MP
    Worker <--> Redis[("Redis 8<br/>брокер · блокировки · кэш")]
    Worker --> CH[("ClickHouse 26.3 LTS<br/>raw → stg → mrt<br/>+ хранилище истории")]
    CH --> API["FastAPI бэкенд<br/>REST · юнит-экономика · RBAC · аудит"]
    API --> Nginx["Nginx<br/>вход по TLS"]
    Nginx --> UI["React 19 SPA<br/>/ui"]
    CH --> MB["Metabase"]
    Worker --> TG["Уведомления в Telegram"]
    API --> WH["HMAC Вебхуки"]
```

| Компонент | Технологии | Роль |
|---|---|---|
| **Бэкенд** | FastAPI 0.135, Uvicorn, Python 3.14 | REST API, $O(N+S)$ движок юнит-экономики, RBAC, аудит, health, метрики |
| **Воркеры** | Celery 5.6 | Сбор (`wb`, `ozon`, `ym`), трансформации, витрины, автоматизация, действия на площадках |
| **Планировщик** | Celery Beat | Периодический сбор, снимки каталога, сверка действий и обслуживание |
| **Хранилище** | ClickHouse 26.3 LTS | OLAP-хранилище (`raw_*` → `stg_*` → `mrt_*`) и неизменяемый архив истории (`hist_*`) |
| **Брокер и кэш** | Redis 8 | Брокер Celery, распределённые блокировки и кэш аналитических запросов |
| **Фронтенд** | React 19, Vite 8, Tailwind CSS 4, Recharts | Одностраничный интерфейс под `/ui` с локальными шрифтами и генератором `.xlsx` |
| **Прокси** | Nginx 1.31 | Единственная публичная точка входа, терминация TLS, CSP и кэширование статики |
| **BI** | Metabase | Произвольный SQL и кастомные дашборды под read-only пользователем ClickHouse |

**Поток данных.** Коллекторы пишут сырые ответы API с нормализованными ключами в таблицы `raw_*`
(повторная загрузка идемпотентна) и сохраняют версионированные снимки в `hist_*`. Трансформации строят
единую модель всех трёх площадок в `stg_*` и словаре `dim_product`, а витрины `mrt_*` хранят агрегаты,
которые читают API и дашборды. Водяные знаки в `sys_watermarks` делают сбор инкрементальным,
`sys_task_runs` ведёт журнал каждого запуска, а `sys_marketplace_actions` фиксирует каждое внешнее
изменение (`pending` → `applied`/`failed` → `confirmed`). Подробнее — в [docs/architecture.md](docs/architecture.md)
и [docs/data_catalog.md](docs/data_catalog.md).

<details>
<summary><b>Структура репозитория</b></summary>

```text
BormoStats/
├── backend/            FastAPI: маршруты api/v1, сервисы, SQL-запросы, модели, авторизация и RBAC
├── workers/            Celery: расписание, задачи, SQL-трансформации и витрины
├── collectors/         Клиенты API WB, Ozon, Яндекс Маркета и конкурентов, парсеры, ретраи и circuit breaker
├── common/             Общие модули: движок юнит-экономики, расчёт налога P&L, классификация финансов, парсер XLSX
├── warehouse/          Миграции ClickHouse (0001–0082 с откатами) и эталонный DDL
├── frontend/           React 19 SPA, E2E-тесты Playwright, модульные тесты, генератор скриншотов README
├── automation/         Движок правил на YAML и действия в Telegram
├── browser_extension/  Оверлей с аналитикой конкурентов и позиций на страницах WB, Ozon и Яндекс Маркета
├── infra/              Docker Compose, Nginx, ClickHouse, Redis, конфигурация Prometheus, юниты systemd
├── dashboards/         Дашборды Metabase / Grafana
├── scripts/            Бутстрап, бэкапы, проверка восстановления, бэкфилл и утилиты оператора
├── tests/              Модульные, воркерные и интеграционные (Docker ClickHouse/Redis) тесты
└── docs/               Документация по эксплуатации, безопасности, паритету Яндекс Маркета и архитектуре
```

</details>

## 🔄 Синхронизация с BormoSklad (BormoBridge)

**BormoStats** и **BormoSklad** объединяются в единый контур через защищённый двусторонний мост **BormoBridge** (подключение в 1 клик в разделе **Интеграции**):

- **Маркетплейсы (WB, Ozon, Яндекс Маркет) ↔ BormoStats:** BormoStats собирает продажи, заказы, комиссии, логистику, цены и остатки FBO по официальным API площадок, а также управляет ценами через Репрайсер.
- **BormoSklad → BormoStats:**
  - **Себестоимость FIFO/AVCO, цена замещения и остатки ERP** — уходят событийно сразу при проведении документов в BormoSklad (батчами по 1000 позиций с ретраями) и сверяются каждые 30 минут. После обновления автоматически пересчитывается витрина Репрайсера (`mrt_price_current`) для защиты маржи.
  - **Операционные расходы (OPEX)** — проведённые платежи и банковские выписки попадают в P&L (включая удаление отменённых расходов и корректный перенос при смене месяца).
- **BormoStats → BormoSklad:**
  - **Остатки FBO** — каждые 30 минут зеркалируются в виртуальные склады (`FBO-WB`, `FBO-OZON`, `FBO-YM`) с автоматическим обнулением распроданных позиций.
  - **Отчёты реализации** — ежедневно по расписанию (`04:15 UTC`) или вручную выгружаются в документ «Отчёт комиссионера» (с продажами, возвратами, комиссиями и реальной логистикой).
  - **Каталог PIM и черновики закупок** — карточки и штрихкоды передаются для автопривязки SKU, а со страницы остатков можно в 1 клик создать мультистрочный черновик заказа поставщику или перемещения.
  - **Единый FBS-пуш** — опциональное делегирование обновления FBS-остатков одним пакетным запросом через BormoSklad (`delegate_fbs_stocks`), чтобы исключить конфликты между системами.
- **Безопасность и диагностика:** подпись `HMAC-SHA256` с защитой от повтора (replay), строгая изоляция организаций, синхронизация настроек и отключения без потери данных, кнопка быстрого перехода **«Открыть склад»** в шапке, кнопки **«Синхронизировать сейчас»**, **«Проверить связь» (Ping)** и список несвязанных SKU (`/api/v1/bridge/unmatched-skus`).

## 📡 API

Все эндпоинты находятся под `/api/v1` и требуют заголовок `X-API-Key` (или сессионный токен из `POST /api/v1/auth/login`).
Контракт OpenAPI доступен авторизованным клиентам по адресу `/api/v1/openapi.json`.

- **Пользовательские ключи** (`bsk_<id>_<secret>`) показываются один раз и хранятся как `scrypt`-хеш с солью.
  Организация и роль (`owner`, `admin`, `manager`, `analyst`, `viewer`) берутся из ключа — запрос никогда не может
  прочитать данные чужого арендатора. У ключей есть срок действия, ротация и отзыв; смена пароля мгновенно
  отзывает активные сессии и очищает кэш авторизации.
- **Мастер-ключ платформы** (`ADMIN_API_KEY`) — только для операторов: админ-операции и работа с
  любой организацией через `X-Organization-Id`. Ограничьте его своими сетями через `ADMIN_ALLOWED_NETWORKS`.

```bash
curl -k -H "X-API-Key: $BORMOSTATS_KEY" \
  "https://localhost:18443/api/v1/sales/daily?marketplace=wb&date_from=2026-10-01&date_to=2026-10-31"
```

<details>
<summary><b>Обзор эндпоинтов</b></summary>

| Раздел | Эндпоинты |
|---|---|
| Юнит-экономика v2 | `GET /economics` *(до 95 показателей по WB, Ozon и Я.Маркету; роль Manager+)*, `/economics/operations` *(детализация операций)*, `/economics/export.xlsx` |
| РНП, гипотезы и корректировки | `/rnp/plans`, `/rnp/copy-previous`, `/rnp/autofill`, `/rnp/monitoring`, `/rnp/pulse`, `/rnp/export.xlsx`; `/notes`, `/notes/timeline`; `/adjustments` *(внешняя реклама и самовыкупы)* |
| Аналитика и реклама | `GET /dashboard/summary`, `/sales/daily`, `/sales/monthly`, `/funnel/daily`, `/funnel/compare` *(До/После)*, `/ads/daily`, `/ads/overview`, `/ads/export.xlsx`, `/stocks/current` *(поддержка `as_of` и `fulfillment_model`)*, `/kpis`, `/abc-xyz`, `/abc-xyz/export.xlsx`, `/freshness` |
| Когортная воронка и импорт | `GET /funnel/ozon`, `/funnel/ozon/related`, `/funnel/ozon/finance`; `POST /funnel/ozon/import` *(поддерживает `wb`, `ozon`, `ym`)* |
| Финансы, P&L и налоги | `GET /finance/daily` *(с поддержкой `as_of`)*, `/finance/balance`, `/pnl`, `/pnl/daily`, `/pnl/expenses` (`GET`/`POST`/`DELETE`), `/tax-settings` (`GET`/`PUT`/`DELETE`) |
| Финдиректор *(Owner/Admin)* | `/supplies/settings`, `/supplies/batches`, `/supplies/export.xlsx`; `/cashflow/accounts`, `/cashflow/monthly`, `/cashflow/operations`, `/cashflow/calendar`, `/cashflow/loans`, `/cashflow/export.xlsx`; `/balance`, `/balance/snapshot`, `/balance/history`, `/balance/export.xlsx` |
| Цены | `GET /pricing/breakdown`, `/pricing/compare`, `/pricing/status`, `/pricing/wb-documents`; `PUT /pricing/target/{mp}/{offer}`; `POST /pricing/targets/import`, `/pricing/targets/keep`, `/pricing/costs/import` |
| Репрайсер и Биддер v2 | `/repricer/rules`, `/repricer/breakeven`, `/bidder/campaigns`, `/bidder/rules`, `/bidder/rules/{id}/simulate`, `/bidder/clusters`, `/bidder/decisions`, `/{bidder,repricer}/actions` |
| Отзывы | `GET /reviews`, `/reviews/summary`, `/reviews/ai-history`; `POST /reviews/{mp}/{id}/draft`, `POST`/`PUT`/`DELETE /reviews/{mp}/{id}/reply`; `/reviews/templates`, `/reviews/settings` |
| История | `GET /history/repos`, `/history/state`, `/history/commits`, `/history/snapshot`, `/history/changes` |
| Инсайты | `GET /insights/tasks`, `PATCH /insights/tasks/{id}` |
| PIM | `/pim/products`, `PATCH /pim/products/{mp}/{account}/{product}`, `/pim/brands`, `/pim/categories`, `POST /pim/products/generate-description` |
| BormoBridge (BormoSklad) | `/bridge/status`, `/bridge/connect`, `/bridge/pairing-code`, `/bridge/ping`, `/bridge/sync-now`, `/bridge/unmatched-skus`, `/bridge/catalog-cards`, `/bridge/erp-drafts` |
| Интеграции | `GET /integrations/stock/config`, `POST /integrations/stock/update`; `/integrations/subscriptions` (CRUD, ротация секрета, тест); `/integrations/logs` |
| Браузерное расширение и конкуренты | `POST /extension/competitor-price`, `POST /extension/positions`, `GET /extension/keywords`; `GET /competitors/crawl-stats`, `/competitors/crawl-logs`, `/competitors/review-signals` |
| Выгрузки | `POST /exports`, `GET /exports/{id}`, `/exports/{id}/download` |
| Пользователи и организации | `POST /auth/login`, `/auth/logout`, `/auth/password`; `GET /users/me`, `PUT /users/me/organization`; `/users`, `/users/{id}/rotate-key`, `/revoke-key`; `/organizations`, `/accounts` |
| Админ *(мастер-ключ)* | `GET /admin/watermarks`, `/admin/task-runs`; `POST /admin/backfill`, `/admin/transforms/*`, `/admin/marts/*`, `/admin/maintenance/*` |

Общие параметры запроса: `marketplace` (`wb` / `ozon` / `ym`), `account_id`, `fulfillment_model` (`fbo` / `fbs` / `dbs`), `recognition_mode` (`operations` / `delivery`), `date_from` / `date_to`
(до 730 дней), `as_of`, `limit` / `offset`. Единый формат ошибки:
`{"detail": "...", "error": {"code": "...", "message": "..."}}`.

</details>

> [!IMPORTANT]
> Правила биддера и репрайсера создаются в режиме **симуляции**: изменения только моделируются и
> записываются в журнал. Для боевого режима нужны и право `execute:marketplace` на правиле, и
> `MARKETPLACE_ACTIONS_ENABLED=true` на сервере. Каждое боевое действие проходит двухфазную фиксацию
> с последующей read-after-write сверкой. Подробнее — [docs/marketplace_actions.md](docs/marketplace_actions.md).

## 🔧 Настройка

Все настройки берутся из `.env`; шаблоны с подробными комментариями — [`.env.example`](.env.example) и
`.env.{dev,stage,prod}.example`. Команда `make init` сама генерирует все секреты.

<details>
<summary><b>Маркетплейсы и функции</b></summary>

| Переменная | Назначение |
|---|---|
| `WB_TOKEN_STATISTICS`, `WB_TOKEN_ANALYTICS` | Продажи, заказы, остатки, воронка WB *(независимые ключи для соответствующих функций WB)* |
| `WB_TOKEN_FINANCE` | Баланс и детальные отчёты о реализации WB (по умолчанию — токен статистики) |
| `WB_TOKEN_MARKETPLACE`, `WB_TOKEN_PRICES`, `WB_TOKEN_PROMOTION` | API записи WB: остатки, цены, ставки рекламы |
| `WB_TOKEN_CONTENT`, `WB_TOKEN_FEEDBACKS` | История карточек и проверка галочки документов WB; отзывы и ответы на них |
| `OZON_CLIENT_ID`, `OZON_API_KEY` | Ozon Seller API: отправления, остатки, финансы, реализация, выкупы СНГ *(обязательно для Ozon)* |
| `OZON_PERF_CLIENT_ID`, `OZON_PERF_CLIENT_SECRET` | Ozon Performance API: рекламные кампании и поартикульные отчёты рекламы |
| `YM_API_KEY`, `YM_BUSINESS_ID`, `YM_CAMPAIGN_ID` | Yandex Market Partner API: заказы, статистика, остатки, воронка, буст продаж, финансы *(обязательно для Я.Маркета)* |
| `YM_API_KEY_PRICING`, `YM_API_KEY_REVIEWS` | Необязательные отдельные write-ключи для обновления цен и ответов на отзывы Я.Маркета |
| `YM_STOCK_MODE`, `YM_ACCOUNT_ID`, `YM_ALLOW_BUSINESS_WIDE_ADS` | Режим остатков Я.Маркета (`grouped` / `partner`), маппинг `campaign_id:account_id` и разрешение общекабинетной рекламы |
| `BORMOSKLAD_PEER_URL`, `BORMO_BRIDGE_SHARED_SECRET`, `BORMO_BRIDGE_SELF_URL` | Параметры двустороннего моста `BormoBridge v1` с BormoSklad ERP *(можно настроить в 1 клик через UI)* |
| `TG_BOT_TOKEN`, `TG_CHAT_ID` | Уведомления и ежедневные дайджесты в Telegram |
| `AI_API_URL`, `AI_API_KEY`, `AI_MODEL` | Любой OpenAI-совместимый API для генерации SEO-описаний и ответов на отзывы |
| `LLAMA_CPP_URL`, `LLAMA_CPP_API_KEY`, `LLAMA_CPP_MODEL`, `LLAMA_CPP_TIMEOUT_SECONDS` | Локальный или self-hosted сервер `llama.cpp` (`/v1/chat/completions`, ключ опционален) для автоответов на отзывы по оценке и комментарию |
| `COMPETITOR_TRACKED_NM_IDS`, `COMPETITOR_TRACKED_OZON_IDS`, `COMPETITOR_TRACKED_KEYWORDS` | Необязательное отслеживание конкурентов |
| `COMPETITOR_PARSING_ENABLED`, `COMPETITOR_CRAWL_LOGGING_ENABLED` | Opt-in включение публичного парсинга конкурентов и подробного логирования обхода (по умолчанию `false`) |
| `MARKETPLACE_ACTIONS_ENABLED` | Глобальный выключатель боевых изменений ставок, цен и автоответов (по умолчанию `false`) |
| `REVIEW_AUTO_REPLY_ACTIONS_ENABLED` | Отдельный выключатель автоответов на отзывы через `llama.cpp` (по умолчанию `false`) |
| `HISTORY_ENABLED` | Архив всех изменений карточек и загруженных строк в `hist_*` (по умолчанию `true`) |

</details>

<details>
<summary><b>Безопасность и эксплуатация</b></summary>

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `ADMIN_API_KEY` | Мастер-ключ платформы | генерируется |
| `ADMIN_ALLOWED_NETWORKS` | CIDR, из которых разрешён мастер-ключ | любые |
| `CORS_ORIGINS` | Разрешённые CORS-источники через запятую для `/api/` | пусто (same-origin) |
| `WEBHOOK_SECRET_KEY` | Шифрует секреты подписи вебхуков в БД (AES-GCM) | генерируется |
| `METRICS_BEARER_TOKEN` | Bearer-токен для `/metrics` | генерируется |
| `QUERY_CACHE_TTL_SECONDS` | TTL кэша аналитических запросов в Redis (`0` отключает) | `300` |
| `CH_RO_USER`, `CH_RO_PASSWORD` | Read-only пользователь ClickHouse для Metabase | — |
| `CH_QUERY_TIMEOUT_SECONDS` | Серверный лимит времени запросов API | `30` |
| `CLICKHOUSE_MEMORY_LIMIT` | Лимит RAM контейнера ClickHouse (с ограниченными кэшами и spill-to-disk) | `4g` |
| `WORKER_CONCURRENCY`, `WORKER_QUEUES` | Размер воркера и его очереди (`etl,wb,ozon,ym,…`) | `4` / все |
| `BACKUP_DIR`, `BACKUP_RETENTION_DAYS`, `BACKUP_GPG_RECIPIENT` | Настройки `make backup` | `./backups` / `14` / — |

</details>

<details>
<summary><b>Порты по умолчанию</b></summary>

| Сервис | Порт | Доступ |
|---|---|---|
| Nginx HTTP → редирект на HTTPS | `18080` | публичный |
| Nginx HTTPS (интерфейс + API) | `18443` | публичный |
| Metabase | `13000` | loopback |
| ClickHouse HTTP | `18123` | loopback |
| Метрики worker / beat | `19101` / `19102` | loopback |

Если порты заняты другими сервисами, поменяйте их в `.env`.

</details>

## 🛡️ Безопасность

- **Защищённое окружение**: контейнеры работают не от `root`, с read-only файловой системой, `no-new-privileges` и `tmpfs` для `/tmp`.
- **Сетевая изоляция**: единственная публичная точка входа — Nginx; ClickHouse, Redis, Metabase и метрики остаются во внутренних сетях Docker или на loopback.
- **Минимальные привилегии БД**: приложение ходит в ClickHouse отдельным пользователем (`analytics_app`), а не бутстрап-администратором.
- **Эшелонированная защита HTTP и данных**: строгие заголовки `Content-Security-Policy`, `HSTS`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, защита парсера `.xlsx` от zip-бомб и переполнения XML-буфера, нейтрализация формул (CSV injection) при экспорте, проверка границ путей в загрузчике SQL и фильтрация протоколов URL картинок в UI.
- **RBAC и когерентность сессий**: `scrypt`-хеширование ключей, мгновенный отзыв активных сессий и сброс кэша при смене пароля или прав участника, строгая защита себестоимости (`ManagerAuth`) в API, кэше и выгрузках.
- **Цепочка поставок**: зависимости зафиксированы с хешами (`requirements*.txt`, `package-lock.json`), базовые образы — по SHA-256 digest, в CI работают `pip-audit`, `npm audit`, Grype и генерация SPDX SBOM. Подробнее — в [security_audit_report.md](docs/security_audit_report.md) и [docs/supply_chain_security.md](docs/supply_chain_security.md).

Нашли уязвимость? Пожалуйста, **не** создавайте публичный issue — сообщите о ней приватно, как описано
в [SECURITY.md](SECURITY.md).

## 🧪 Разработка

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements-dev.txt
make init ENV=dev

make lint            # Ruff check
make format-check    # Ruff format check
make typecheck       # MyPy, строгий режим (backend, workers, collectors, automation, warehouse, scripts, common)
make migrate-verify  # Проверка манифеста миграций и rollback-скриптов ClickHouse (0001–0082)
make test            # pytest: 800+ модульных, воркерных и интеграционных тестов с ClickHouse/Redis
make check-frontend  # npm ci + npm audit + продакшен-сборка интерфейса
cd frontend && npm test           # Модульные тесты фронтенда (node --test)
cd frontend && npm run test:e2e   # E2E smoke-тесты Playwright
```

CI на каждый push запускает те же проверки, а также сборку Docker-образов, тесты правил алертов
Prometheus, тесты браузерного расширения, проверку накатки и отката миграций и гейт цепочки поставок.

**Как пересоздать скриншоты README** — стек и ключи не нужны: API подменяется моками, а браузеру
запрещены любые запросы, кроме локального preview-сервера:

```bash
cd frontend && npm run build && npm run screenshots   # → docs/screenshots/{en,ru}/*.png
```

## 📖 Документация

[Документация BormoStats](https://bormotoon.github.io/BormoStats/) содержит инструкции по установке, подключению магазинов и работе с отчётами. Технический раздел описывает архитектуру, HTTP API, развёртывание и эксплуатацию. [Локальная сборка сайта](docs/starlight/README.md).

| Тема | Документы |
|---|---|
| Устройство | [Архитектура](docs/architecture.md) · [Каталог данных](docs/data_catalog.md) · [Хранилище истории](docs/history.md) · [Окружения](docs/environments.md) |
| Яндекс Маркет | [Состояние интеграции](docs/yandex_market_status.md) · [Отчёт о реализации](docs/yandex_market_implementation_report.md) · [Контракт идентификаторов](docs/ym_id_contract.md) · [Матрица сценариев](docs/ym_scenario_matrix.md) · [Заметки по Partner API](docs/ym_partner_api.md) |
| Безопасность | [Аутентификация и RBAC](docs/authentication.md) · [Ротация секретов](docs/credential_rotation.md) · [Цепочка поставок](docs/supply_chain_security.md) · [Тотальный аудит безопасности (2026-11)](docs/security_audit_report.md) · [Отчёт об аудите (2026-09)](docs/AUDIT_REPORT.md) |
| Функции | [Действия на маркетплейсах](docs/marketplace_actions.md) · [План по ценам](docs/pricing_plan.md) · [Вебхуки](docs/webhooks.md) · [Metabase](docs/metabase.md) |
| Эксплуатация | [Ранбуки](docs/runbooks.md) · [Диагностика](docs/troubleshooting.md) · [Аварийное восстановление](docs/disaster_recovery.md) · [Наблюдаемость](docs/observability.md) · [Prometheus](docs/prometheus.md) · [Производительность](docs/performance.md) |
| Релизы | [Журнал изменений](CHANGELOG.md) · [Чек-лист релиза](docs/release_checklist.md) · [Управление релизами](docs/release_management.md) · [Политика миграций](docs/migration_policy.md) |

## 🤝 Участие в разработке

Будем рады вашему вкладу! Сначала прочитайте [CONTRIBUTING.md](CONTRIBUTING.md), а перед крупными
изменениями откройте issue. Сообщения об ошибках и предложения принимаются через
[шаблоны issue](https://github.com/Bormotoon/BormoStats/issues/new/choose). Участвуя в проекте, вы
соглашаетесь соблюдать [Кодекс поведения](CODE_OF_CONDUCT.md).

## ❤️ Поддержать проект

BormoStats бесплатный, открытый и развивается в свободное время автора. Если он помогает вашему
бизнесу на маркетплейсах, поддержите разработку:

[![Поддержать BormoStats](docs/images/donate_banner_ru.png)](https://www.donationalerts.com/r/bormotoon)

Звезда ⭐ на GitHub тоже помогает — так проект легче найти другим продавцам.

## 📜 Лицензия и благодарности

BormoStats распространяется по лицензии [GNU General Public License v3.0](LICENSE). Его можно
использовать, изучать, изменять и распространять; изменённые версии при распространении должны
выходить под той же лицензией.

Примитивы публичного парсинга цен WB / Ozon / Яндекс Маркета, разделение цен кошельков и карт
(`wb_wallet` / `ozon_card` / `yandex_pay`), защита от цен-ловушек (`coercion`), таксономия ошибок обхода,
а также детерминированный анализ сигналов отзывов и фейковых скидок в `collectors/competitor/` адаптированы
из открытого проекта **[Vladimir-Human/ru-marketplace-mcp](https://github.com/Vladimir-Human/ru-marketplace-mcp)**
(лицензия MIT).

Wildberries, Ozon и Яндекс Маркет — товарные знаки их правообладателей. BormoStats — независимый проект,
не связанный с маркетплейсами и не одобренный ими.

---

<div align="center">

Сделано с ❤️ для продавцов, которые хотят владеть своими данными.

[🌐 Страница проекта](https://xn--80abidn3bem.xn--p1ai/projects/bormostats/) ·
[🐛 Сообщить об ошибке](https://github.com/Bormotoon/BormoStats/issues/new/choose) ·
[💬 Предложить идею](https://github.com/Bormotoon/BormoStats/issues/new/choose) ·
[☕ Поддержать](https://www.donationalerts.com/r/bormotoon)

</div>
