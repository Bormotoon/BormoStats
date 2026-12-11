---
title: Architecture and Components
description: Docker Compose services, network boundaries, background queues, and the data path to the web UI.
---

## Stack Services

| Service | Responsibility | Dependencies |
| --- | --- | --- |
| `proxy` | Terminates HTTPS, redirects HTTP to HTTPS, serves the UI, and proxies API requests. Separate rate limits apply to general and administrative requests. | `backend` and TLS files |
| `backend` | Hosts FastAPI and the built React UI. Enforces permissions, queries marts, generates exports, and enqueues background tasks. | ClickHouse, Redis, completed `migrator` |
| `beat` | Dispatches periodic tasks according to the Celery schedule. | Redis, ClickHouse, completed `migrator` |
| `worker` | Fetches reports, normalizes data, rebuilds marts, runs automation rules, and delivers webhooks. | Redis, ClickHouse, completed `migrator` |
| `migrator` | One-shot container. Prepares the database and service users, applies migrations, and verifies the schema. | ClickHouse and Redis must pass Compose health checks |
| `clickhouse` | Stores raw reports, normalized rows, analytical marts, and version history. | `ch_data` volume |
| `redis` | Stores Celery queues, background task locks, and query cache. | `redis_data` volume |
| `metabase` | Executes analytical queries and stores custom dashboard configurations. | ClickHouse and `metabase_data` volume |

Compose publishes HTTP and HTTPS through `proxy`. ClickHouse, Metabase, and background worker metrics are bound to loopback. Redis has no published port. The `private` network isolates internal traffic. Services that must reach marketplace APIs are also attached to a network with outbound internet access.

## Path from Order to Report

```text
Marketplace API
    |
    v
worker / queue wb, ozon, or ym
    |
    v
raw_*  raw record            hist_*  stored versions
    |                         ^
    +-------------------------+
    v
stg_*  normalized row
    |
    v
mrt_*  aggregates by day, product, warehouse, and campaign
    |
    v
FastAPI /api/v1/  ->  React /ui/
    |
    +---------------> exports and external clients
```

A watermark in `sys_watermarks` tracks the position of an individual collector. It is scoped to a specific source and account. If a collector advances its watermark but a chart has not updated yet, check the transformation log and mart rebuild timestamp. These are separate stages that can complete at different times.

Collectors may re-read recent days to pick up returns and delayed reports. To recover historical data, run a backfill for a bounded window. After ingestion, background tasks rebuild the affected data. See the [Synchronization Guide](../sync/) for the full verification checklist.

## Where to Find the Implementation

| Directory | Contents |
| --- | --- |
| `backend/app/api/v1/` | HTTP routes and role requirements |
| `backend/app/services/` | Report logic, mart queries, and task dispatch |
| `frontend/src/` | Pages, filters, tables, and API client |
| `collectors/` | Marketplace API clients and response transformers |
| `workers/app/beat_schedule.py` | Periodic task schedule |
| `workers/app/tasks/`, `workers/app/sql/` | Collection, transformations, marts, and maintenance |
| `warehouse/migrations/` | Versioned ClickHouse schema changes |
| `infra/` | Compose, Nginx, and monitoring configuration |

When investigating a specific metric, start with the HTTP route and the service that builds the response. Some values are read directly from precomputed marts, while others—such as unit economics—are assembled by the API across a requested window from multiple sources.

[Docker Compose configuration](https://github.com/Bormotoon/BormoStats/blob/main/infra/docker/docker-compose.yml) · [Data Model](../data-model/)
