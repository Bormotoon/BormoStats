---
title: Monitoring and Diagnostics
description: Health endpoints, task logs, Prometheus alerts, and structured incident triage.
---

## Health Checks

| Endpoint | What it checks | How to interpret |
| --- | --- | --- |
| `/health/live` | HTTP process is running | Confirms the backend is reachable over the network |
| `/health/ready` | Backend can talk to ClickHouse and Redis | On `503`, inspect dependencies. Responses are briefly cached |
| `/health/dependencies` | Status and latency of each dependency | Pinpoints which dependency the backend cannot reach |
| `/health`, `/ready` | Short aliases for liveness and readiness | Prefer the full `/health/*` paths when setting up new monitoring |

A passing readiness check does not prove that reports are fresh—check collector sync status and mart rebuild times separately. In the UI, the **System** screen displays component health.

![System section on desktop showing backend, ClickHouse, and Redis status.](../../../../../../screenshots/en/system.png)

## Collect Incident Diagnostics

Run these commands on the staging host from the BormoStats root directory. Substitute your project name and env file for other environments.

```bash
docker compose --project-name bormostats-stage --env-file .env.stage.local \
  -f infra/docker/docker-compose.yml ps -a

docker compose --project-name bormostats-stage --env-file .env.stage.local \
  -f infra/docker/docker-compose.yml logs --since 30m --tail 200 \
  proxy backend migrator worker beat clickhouse redis
```

Note the failure time window, affected component, marketplace, and account. For API issues, capture the `X-Request-ID` header—it correlates the HTTP request, audit entries, and spawned background tasks. For periodic tasks, use `task_name`, `task_id`, and start time.

## Triage by Symptom

| Symptom | First check | Recovery signal |
| --- | --- | --- |
| UI will not load | Check DNS, TLS port, and `proxy` logs. If `proxy` failed to start, inspect `backend` and `migrator` | `/health/live` responds and `/ui/` loads |
| `/health/ready` returns `503` | Check `/health/dependencies` and logs of the failing service. Check free disk space for ClickHouse, connectivity and memory for Redis | `/health/ready` returns `200` |
| Tasks stay queued | Check Redis, `beat` and `worker` logs, and the active worker queue list | New completed runs appear |
| One report is stale | Find the account's collector, watermark, and last error, then check `stg_*` and `mrt_*` stages | Watermark advances and the report shows the expected period |
| Marketplace returns `429` | Identify the dataset and scheduled retry time. Wait for rate limits to ease before backfilling | Next task completes and the missed period appears in the report |
| `migrator` failed | Read the error and check the migration log version. Halt further upgrade retries until the root cause is resolved | Migration exits with code `0`; schema and readiness pass |

Start queue diagnostics by reading state only—flushing Redis can wipe pending tasks and locks. If ClickHouse is running low on disk space, identify the largest tables and volumes first and confirm that you have a recent backup.

## Prometheus and Grafana

Scrape configs and alert rules live in `infra/monitoring/prometheus/`. Backend metrics are served at `/metrics` using `METRICS_BEARER_TOKEN` if configured, and are blocked by the external Nginx proxy. Worker and beat expose dedicated metrics ports (`19101` and `19102` on loopback in the dev template). Point your monitoring stack to the appropriate addresses based on where Prometheus runs.

| Alert | What to check when it fires |
| --- | --- |
| `MarketplaceWatermarkStale` | Source watermark, authentication errors, and marketplace rate limits |
| `MartsStale` | Last mart rebuild timestamp and `etl` queue health |
| `MartEmptyForYesterday` | Yesterday's rows in the mart and whether the raw source report arrived |
| `ClickHouseDiskPressure` | Free volume disk space and sizes of the largest tables |
| `RedisMemorySaturation` | Memory usage, queue backlog duration, and container memory limits |
| `TaskRetryStorm` | Which tasks are retrying and whether they share a single upstream source |

Grafana dashboards are located in `dashboards/grafana/`. After importing, map your Prometheus data source to the UID expected by the dashboard config.

[Observability rules](https://github.com/Bormotoon/BormoStats/blob/main/docs/observability.md) · [Runbooks in the repository](https://github.com/Bormotoon/BormoStats/blob/main/docs/runbooks.md)
