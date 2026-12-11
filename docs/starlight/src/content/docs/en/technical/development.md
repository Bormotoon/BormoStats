---
title: Development and Testing
description: Local development setup, Python and frontend tests, migrations, and building documentation.
---

## Developer Environment

To test Python code without Compose, create a Python 3.14 virtual environment and install hash-verified dependencies (commands assume Linux or WSL):

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.txt
```

For the frontend, use the Node.js version specified in CI. Core services can be started with [Docker Compose](../deployment/). Keep a dedicated development environment with a test database and test tokens.

## Pre-PR Checks

```bash
make lint
make format-check
make typecheck
make migrate-verify
make test
```

| Command | What it checks |
| --- | --- |
| `make lint` | Ruff lint rules |
| `make format-check` | Files requiring formatting |
| `make typecheck` | Type errors across backend, workers, collectors, warehouse, automation, and shared modules |
| `make migrate-verify` | Migration manifest integrity and matching rollback SQL files |
| `make test` | Unit, worker, and integration test suites |
| `make perf-smoke` | Baseline API and stack performance smoke check |

Integration and performance tests spin up a temporary Docker stack and require a running Docker daemon. To run only Python unit tests without Docker:

```bash
.venv/bin/python -m pytest -q --ignore=tests/integration
```

When modifying SQL, test queries against data from the target marketplace; when modifying a shared report, verify that organization and account filters work across Wildberries, Ozon, and Yandex Market. Schema changes require both a forward SQL migration and a matching rollback file in `warehouse/migrations/rollbacks/`. Test applying the migration, rolling back to the previous version, and re-applying on a test database.

## Web Frontend

```bash
cd frontend
npm ci
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Frontend unit tests cover shared utilities, while Playwright runs end-to-end browser scenarios. When changing a report, verify empty responses, populated responses, period or marketplace switches, and API error banners. For tables with restricted columns, test visibility across user roles.

The `npm run screenshots` script uses the built UI with mock API responses to regenerate README screenshots in `docs/screenshots/`. Use a desktop viewport and test data when capturing new examples.

## Starlight Documentation

From the repository root:

```bash
cd docs/starlight
npm ci
npm run dev
npm run build
```

`npm run dev` keeps a local dev server running, so run builds in a separate terminal or after stopping the server. To verify the GitHub Pages base path, build and preview with the same prefix:

```bash
DOCS_SITE=https://bormotoon.github.io DOCS_BASE_PATH=/BormoStats npm run build
DOCS_BASE_PATH=/BormoStats npm run preview
```

Verify navigation from the home page, links between guides, section title search, and image loading. Source pages live in `src/content/docs/`, and screenshots from the root `docs/screenshots/` directory can be reused.

[PR guidelines](https://github.com/Bormotoon/BormoStats/blob/main/CONTRIBUTING.md) · [Main CI workflow](https://github.com/Bormotoon/BormoStats/blob/main/.github/workflows/ci.yml)
