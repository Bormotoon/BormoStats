# Документация BormoStats

Сайт на [Astro Starlight](https://starlight.astro.build/ru/getting-started/). Для работы с ним нужен Node.js 22.23.4 или новее.

## Запуск из корня репозитория

```bash
cd docs/starlight
npm ci
npm run dev
```

Откройте `http://localhost:4321/`. Меняйте страницы в `src/content/docs/`, а стили в `src/styles/theme.css`. Снимки рабочих разделов берутся из `docs/screenshots/ru/` в основном репозитории. Снимки первого запуска и подключения лежат в `src/assets/`. На них используется тестовый интерфейс с подменёнными ответами API.

Чтобы собрать сайт, выполните `npm run build`. Результат появится в папке `dist/`. Команда `npm run preview` покажет собранную версию.

## Публикация на GitHub Pages

В репозитории с правами администратора откройте **Settings → Pages** и выберите **GitHub Actions** в поле **Source**. После этого workflow [Documentation](../../.github/workflows/docs.yml) опубликует сайт при обновлении `main`. Для первого запуска после включения Pages можно нажать **Run workflow** во вкладке **Actions → Documentation**, выбрав ветку `main`.

В pull request workflow проверяет сборку. При публикации он берёт домен и путь из настроек GitHub Pages. Стандартный адрес основного репозитория после публикации будет `https://bormotoon.github.io/BormoStats/`.
