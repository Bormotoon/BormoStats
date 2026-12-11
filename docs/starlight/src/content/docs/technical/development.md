---
title: Разработка и тесты
description: Локальная среда, тесты Python и фронтенда, миграции и сборка документации.
---

## Среда разработчика

Для проверки Python-кода без Compose создайте окружение на Python 3.14 и установите зависимости с хешами. Команды рассчитаны на Linux или WSL:

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.txt
```

Для фронтенда используйте версию Node.js, указанную в CI. Основные сервисы приложения можно поднять через [Docker Compose](../deployment/). В development создавайте отдельное окружение с тестовой базой и тестовыми токенами.

## Проверки перед PR

```bash
make lint
make format-check
make typecheck
make migrate-verify
make test
```

| Команда | Какие ошибки ищет |
| --- | --- |
| `make lint` | Нарушения правил Ruff |
| `make format-check` | Файлы, которые нужно отформатировать |
| `make typecheck` | Ошибки типов в backend, workers, collectors, warehouse, automation и общих модулях |
| `make migrate-verify` | Некорректный манифест миграций и отсутствующие SQL-файлы отката |
| `make test` | Модульные, фоновые и интеграционные сценарии |
| `make perf-smoke` | Базовая проверка скорости API и связанного стека |

Интеграционные тесты и проверка производительности поднимают временный стек. Для запуска нужен рабочий Docker. Если вы проверяете только Python-логику без Docker, выполните:

```bash
.venv/bin/python -m pytest -q --ignore=tests/integration
```

При правке SQL проверьте запрос на данных нужной площадки, а при правке общего отчёта убедитесь, что фильтры организации и кабинета работают для Wildberries, Ozon и Яндекс Маркета. Для изменений схемы нужны SQL-файл миграции и соответствующий файл отката в `warehouse/migrations/rollbacks/`. Проверьте на тестовой базе применение миграции, откат на предыдущую версию и повторное применение.

## Веб-интерфейс

```bash
cd frontend
npm ci
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Модульные тесты фронтенда покрывают общие функции. Playwright воспроизводит сценарии в браузере. Для изменения отчёта проверьте пустой ответ, ответ с данными, переключение периода или площадки и сообщение об ошибке API. Для таблицы с чувствительными колонками проверьте отображение под разными ролями.

Скрипт `npm run screenshots` использует собранный интерфейс и тестовые ответы API. Он пересоздаёт снимки для README в `docs/screenshots/`. Перед записью новых примеров ставьте размер окна ПК и используйте тестовые данные.

## Документация Starlight

Из корня репозитория запустите:

```bash
cd docs/starlight
npm ci
npm run dev
npm run build
```

Команда `npm run dev` держит локальный сервер, поэтому сборку запускайте в отдельном терминале или после завершения сервера. Для проверки пути, по которому сайт открывается на GitHub Pages, соберите и запустите предпросмотр с одинаковым префиксом:

```bash
DOCS_SITE=https://bormotoon.github.io DOCS_BASE_PATH=/BormoStats npm run build
DOCS_BASE_PATH=/BormoStats npm run preview
```

Проверьте переход с главной, навигацию между руководствами, поиск по названию раздела и загрузку изображений. Исходные страницы лежат в `src/content/docs/`. Скриншоты из корневого `docs/screenshots/` можно использовать повторно.

[Требования к PR](https://github.com/Bormotoon/BormoStats/blob/main/CONTRIBUTING.md) · [Основной CI](https://github.com/Bormotoon/BormoStats/blob/main/.github/workflows/ci.yml)
