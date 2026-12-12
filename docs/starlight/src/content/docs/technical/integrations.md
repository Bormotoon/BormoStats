---
title: Справочник интеграций
description: Запросы и ответы для выгрузки CSV, передачи остатков и подписки на вебхуки BormoStats.
---

Примеры используют `BORMO_URL`, `BORMO_CA` и `BORMO_API_KEY` из раздела [HTTP API](../api/#получите-список-кабинетов). Идентификаторы, ключи и адрес получателя в примерах вымышлены. Для запросов к своей установке подставьте значения тестового окружения. Если сертификат уже доверенный, параметр `--cacert` не требуется.

## Фоновая выгрузка CSV

`POST /api/v1/exports` возвращает `202 Accepted` и идентификатор задания. В примере выгружаются продажи Ozon за неделю из кабинета `default`.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '{
    "dataset": "sales_daily",
    "marketplace": "ozon",
    "account_id": "default",
    "date_from": "2026-12-01",
    "date_to": "2026-12-07"
  }' \
  "$BORMO_URL/api/v1/exports"
```

```json
{
  "export_id": "949c9b12-dd21-41a3-adec-299258da02db",
  "organization_id": "demo",
  "requested_by": "demo-user",
  "dataset": "sales_daily",
  "status": "queued",
  "row_count": 0,
  "error": "",
  "created_at": "2026-12-08T10:00:00Z",
  "updated_at": "2026-12-08T10:00:00Z"
}
```

Сохраните полученный `export_id`. Проверяйте статус и скачивайте файл с ключом пользователя той же организации.

```bash
EXPORT_ID='949c9b12-dd21-41a3-adec-299258da02db'

curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/exports/$EXPORT_ID"
```

| Статус | Что делает клиент |
| --- | --- |
| `queued`, `running` | Ждёт и повторяет запрос статуса через несколько секунд |
| `done` | Скачивает CSV. Поле `row_count` показывает число строк без заголовка |
| `failed` | Читает `error` и журнал worker. Создаёт новое задание после устранения причины |

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --output sales-ozon.csv \
  "$BORMO_URL/api/v1/exports/$EXPORT_ID/download"
```

Скачивание до завершения возвращает `409`. Такой же код возможен при статусе `done`, если файл уже удалён. Worker по расписанию очищает файлы старше 7 дней. CSV записывается в UTF-8 с BOM, чтобы его мог открыть Excel. Один экспорт ограничен 1 000 000 строк. Если выгрузка достигла предела, разбейте запрос на меньшие периоды.

Если начало ячейки похоже на формулу, BormoStats добавляет перед текстом апостроф. Например, артикул `+SKU` попадёт в CSV как `'+SKU`, а сумма `-12.50` останется без изменений. При автоматической обработке файла учтите, что апостроф входит в значение поля.

Для `sales_daily`, `sales_monthly`, `finance_daily`, `funnel_daily` и `ads_daily` доступны даты. Разница между началом и концом указанного периода не может превышать 366 дней. Для `stocks_current` экспортируется текущий снимок, а стоимость запасов включается при роли `manager` или выше. `kpis` выгружает сводные показатели. Полный список задаёт [реестр экспортов](https://github.com/Bormotoon/BormoStats/blob/main/common/exports.py).

## Передача остатков

`POST /api/v1/integrations/stock/update` отправляет **новые абсолютные остатки** через API площадки. Это запрос записи. Для проверки используйте тестовый кабинет и товар. На сервере должен быть включён `MARKETPLACE_ACTIONS_ENABLED`, а у вызывающего пользователя нужен доступ `execute:marketplace`. Режим симуляции правил цен на этот маршрут не распространяется.

Указывайте `marketplace` в запросе. Кабинет определяется по сохранённому подключению выбранной площадки в организации вызывающего пользователя. Если пропустить параметр, сервер обработает один и тот же массив для всех трёх площадок. Значение `stock` целое от 0 до 1 000 000. За один запрос можно передать до 1000 позиций.

| Площадка | Значение `sku` | Значение `warehouse_id` |
| --- | --- | --- |
| Wildberries | Числовой `chrtId` размера, переданный строкой | Идентификатор склада. Нужен для каждой строки |
| Ozon | Артикул продавца `offer_id` | Идентификатор склада. Строки без него отбрасываются |
| Яндекс Маркет, `grouped` | Артикул магазина `offerId` | Поле опускается. Остатки передаются на уровне магазина |
| Яндекс Маркет, `partner` | Артикул магазина `offerId` | Идентификатор склада партнёра из снимка остатков этого кабинета |

Запросите режим Яндекс Маркета и идентификаторы перед записью:

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/integrations/stock/config"
```

```json
{"ym_stock_mode":"grouped","ym_campaign_id":"200001","ym_account_id":"200001"}
```

Пример записи 12 единиц на один склад Ozon:

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '[{"sku":"UD-MUG-350","stock":12,"warehouse_id":123456}]' \
  "$BORMO_URL/api/v1/integrations/stock/update?marketplace=ozon"
```

```json
[{"marketplace":"ozon","success":true,"errors":[]}]
```

При `200 OK` всё равно проверьте `success` и `errors` для каждой площадки. В запросе `POST /api/v1/integrations/stock/update?marketplace=wb` пропустим склад у второй позиции, чтобы показать частичный результат:

```json
[
  {"sku":"88800001","stock":12,"warehouse_id":123456},
  {"sku":"88800002","stock":7}
]
```

Если площадка приняла остаток первой позиции, ответ всё равно содержит ошибку по второй:

```json
[
  {
    "marketplace": "wb",
    "success": false,
    "errors": ["88800002: warehouse_id is required for WB"]
  }
]
```

Ответ группирует ошибки по площадке. Он не подтверждает каждую строку в отдельности. При частичном результате сначала сверьте остатки в кабинете и повторите только те позиции, которые требуют исправления. При `409` проверьте, разрешена ли запись на сервере.

## Подписка на вебхуки

Вебхук доставляет событие из очереди `webhooks` на HTTPS-адрес. В примере подписка принимает `export.completed` и `stock.update.completed`. Для создания требуется роль `admin` или выше. Worker должен иметь сетевой доступ к адресу.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --json '{
    "name": "Проверка интеграции",
    "endpoint_url": "https://receiver.example.com/bormostats/events",
    "events": ["export.completed", "stock.update.completed"]
  }' \
  "$BORMO_URL/api/v1/integrations/subscriptions"
```

Пример ответа `201 Created`:

```json
{
  "subscription_id": "f414a736-2a0a-4366-8ca6-11f18ec648d3",
  "organization_id": "demo",
  "name": "Проверка интеграции",
  "endpoint_url": "https://receiver.example.com/bormostats/events",
  "events": ["export.completed", "stock.update.completed"],
  "is_active": true,
  "has_secret": true,
  "created_at": "2026-12-01T09:55:00Z",
  "updated_at": "2026-12-01T09:55:00Z",
  "secret": "demo-signing-key"
}
```

Сохраните фактический `secret` в менеджере секретов получателя. В обычных запросах на чтение он больше не возвращается. Для пробной отправки подставьте полученный `subscription_id`:

```bash
SUBSCRIPTION_ID='f414a736-2a0a-4366-8ca6-11f18ec648d3'

curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  --request POST \
  "$BORMO_URL/api/v1/integrations/subscriptions/$SUBSCRIPTION_ID/test"
```

Ответ `202 Accepted` вида `{"event_id":"ad4b01e4-dbbd-4748-ad11-74afe37e39a0","queued":true}` означает, что событие `webhook.test` поставлено в очередь. Факт доставки проверяйте через `GET /api/v1/integrations/logs` по `event_id`.

### Пример сообщения от BormoStats

Пример подписанного уведомления о готовом экспорте. Подпись рассчитана с демонстрационным ключом `demo-signing-key` по точным байтам однострочного JSON. Перевод строки после JSON в тело примера не входит.

```http
POST /bormostats/events HTTP/1.1
Host: receiver.example.com
Content-Type: application/json
X-BormoStats-Event: export.completed
X-BormoStats-Event-Id: 31d866dd-4b54-4644-adc2-60fded4c291e
Idempotency-Key: 31d866dd-4b54-4644-adc2-60fded4c291e
X-BormoStats-Timestamp: 1796724000
X-BormoStats-Signature: v1=3605cc01b7e9554cd268b02d7df8286f55d8920dda41a405964e4013a7bb6571

{"id":"31d866dd-4b54-4644-adc2-60fded4c291e","type":"export.completed","organization_id":"demo","created_at":"2026-12-08T10:00:00+00:00","data":{"export_id":"949c9b12-dd21-41a3-adec-299258da02db","dataset":"sales_daily","rows":2}}
```

1. Получите сырые байты тела до разбора JSON. Проверьте, что `X-BormoStats-Timestamp` отличается от текущего серверного времени не более чем на 300 секунд.
2. Вычислите `HMAC-SHA256` от отметки времени, точки и сырых байтов запроса. Запишите результат в hex, добавьте префикс `v1=` и сравните с заголовком за постоянное время. В репозитории есть `common.webhooks.verify_signature`.
3. Разберите JSON и сопоставьте `id` с `X-BormoStats-Event-Id`. Запишите событие в надёжное хранилище с уникальным идентификатором в пределах подписки. При повторном идентификаторе пропустите повторную обработку и верните успешный HTTP-статус.
4. Верните, например, `204 No Content` после сохранения события. Долгую обработку запустите отдельно.

Для локальной проверки указанной подписи передайте демонстрационное время как `now=1796724000` в функцию проверки. У реального получателя проверка должна использовать текущее серверное время.

### Повторная доставка и ошибки

При сетевой ошибке или ответе вне диапазона `2xx` worker повторяет временно неудавшиеся доставки. Обычные интервалы составляют 30 секунд, затем 1, 2, 4 и 8 минут. У повторной попытки сохраняется тот же `event_id`, а временная отметка и подпись создаются заново. После исчерпания попыток проверьте `dead_letter` в журнале. Блокировки адреса и ошибки секрета также ищите в журнале доставки.

```bash
curl --fail-with-body --silent --show-error \
  --cacert "$BORMO_CA" \
  --header "X-API-Key: $BORMO_API_KEY" \
  "$BORMO_URL/api/v1/integrations/logs?limit=50"
```

Сравните `event_id`, `attempt`, `status`, `response_status` и `next_retry_at`. Наличие `delivered` подтверждает, что сервер получателя вернул `2xx`. Если обработка внутри вашей системы упала после ответа, используйте собственный журнал и сохранённое событие.

## Интеграция с BormoSklad (BormoBridge v1)

BormoBridge v1 связывает BormoStats с ERP/складской системой **BormoSklad** для двустороннего обмена себестоимостью (`COGS`), операционными расходами (`OPEX`), остатками и отчётами реализации, а также для делегирования FBS-остатков и создания черновиков документов в ERP.

Маршруты доступны по префиксу `/api/v1/bridge/*` (и зеркально `/api/v1/integrations/bridge/*`).

| Маршрут | Доступ | Назначение |
| --- | --- | --- |
| `GET /api/v1/bridge/discover` | `viewer` | Проверяет готовность автосвязки (`auto_link_ready` при заданном `BORMOSKLAD_PEER_URL`) |
| `GET /api/v1/bridge/status` | `viewer` | Возвращает статус подключения, опции синхронизации и сводку последнего обмена |
| `POST /api/v1/bridge/pairing-code` | `admin` | Генерирует одноразовый код сопряжения для 1-Click подключения |
| `POST /api/v1/bridge/connect` | `admin` | Связывает организацию BormoStats с экземпляром BormoSklad |
| `PUT /api/v1/bridge/options` | `admin` | Настраивает опции синхронизации (COGS, OPEX, остатки, делегирование FBS) |
| `POST /api/v1/bridge/sync-now` | `manager` | Запускает немедленную синхронизацию с BormoSklad |
| `POST /api/v1/bridge/disconnect` | `admin` или HMAC | Разрывает связку и уведомляет BormoSklad |
| `POST /api/v1/bridge/cogs` | `manager` (`write:catalog`) или HMAC | Принимает пакет себестоимости товаров из ERP |
| `POST /api/v1/bridge/opex` | `manager` (`write:catalog`) или HMAC | Принимает пакет операционных расходов из ERP |
| `POST /api/v1/bridge/realization-push` | `manager` | Отправляет отчёты реализации в BormoSklad |
| `POST /api/v1/bridge/erp-drafts` | `manager` | Создаёт черновик складского документа в BormoSklad |

Входящие запросы от BormoSklad (например, `/cogs`, `/opex`, `/disconnect`) могут авторизовываться либо обычным API-ключом (`X-API-Key` / `Bearer`), либо парой заголовков `X-BormoBridge-Timestamp` и `X-BormoBridge-Signature`, подписанных общим HMAC-секретом организации.

[HTTP API](../api/) · [Контракт вебхуков в коде](https://github.com/Bormotoon/BormoStats/blob/main/common/webhooks.py) · [Контракт BormoBridge в коде](https://github.com/Bormotoon/BormoStats/blob/main/backend/app/api/v1/bridge.py)
