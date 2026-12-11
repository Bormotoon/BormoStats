---
title: Deployment and Environments
description: Isolating dev, stage, and prod, Compose variables, TLS setup, and first-install verification.
---

The initial local setup is covered in the [User Getting Started Guide](../../getting-started/). For a server deployment, first choose the environment and the path to its configuration file. The startup scripts require Bash. Docker Compose v2 is required on the host, while Python and Node.js for the application run inside containers during build and runtime.

## Separate Environments

| Template | `STACK_NAME` | HTTP & HTTPS | ClickHouse & Metabase | Worker & Beat Metrics |
| --- | --- | --- | --- | --- |
| `.env.dev.example` | `bormostats-dev` | `18080`, `18443` | `18123`, `13000` | `19101`, `19102` |
| `.env.stage.example` | `bormostats-stage` | `28080`, `28443` | `28123`, `23000` | `29101`, `29102` |
| `.env.prod.example` | `bormostats-prod` | `38080`, `38443` | `38123`, `33000` | `39101`, `39102` |

The Compose project name is embedded in Docker volume names. If you change `STACK_NAME`, Compose may create fresh empty volumes and the UI will show the first-run wizard again. When migrating a live stack, record the original project name and plan data migration separately.

Keep separate database passwords, Redis passwords, installation keys, and marketplace account tokens for each environment. If multiple stacks share one host, verify that ports do not collide. For parallel deployments with different TLS hostnames, also check the certificate path: by default, Compose mounts a single `infra/nginx/certs/` directory from the current working tree.

## Prepare Staging

In a separate working copy, create the environment file from the BormoStats root directory. Running `make init` requires Python on the host.

```bash
make init ENV=stage ENV_FILE=.env.stage.local
chmod 600 .env.stage.local
```

Review the parameters in the generated file:

| Variable | What to check |
| --- | --- |
| `APP_ENV`, `STACK_NAME` | Target environment and unique Compose project name |
| `BACKEND_HOST_PORT`, `BACKEND_TLS_HOST_PORT` | Free external HTTP and HTTPS ports |
| `TLS_SERVER_NAME`, `PUBLIC_BASE_URL` | Certificate hostname and full URL users open in the browser |
| `PUBLIC_READ_API` | Templates default to `false`, requiring an API key or session for analytics |
| `MARKETPLACE_ACTIONS_ENABLED` | Leave `false` while verifying connections and running simulations |
| `BACKEND_IMAGE`, `WORKER_IMAGE` | If using prebuilt images, pin a verified image tag for each service |

Pass `ENV_FILE` to `make up` and `make upgrade`. The scripts automatically determine which env file containers should read. If you invoke `docker compose` directly with a custom env file, add `APP_ENV_FILE=../../.env.stage.local` inside that file. The path is resolved relative to `infra/docker/`. The `--env-file` flag serves a different purpose: substituting variables inside the Compose file itself.

```bash
STACK_NAME=bormostats-stage make docker-config ENV_FILE=.env.stage.local
make up ENV=stage ENV_FILE=.env.stage.local
STACK_NAME=bormostats-stage make ps ENV_FILE=.env.stage.local
```

For `make ps`, `make logs`, and `make down`, pass the same project name as in your env file. These targets read `STACK_NAME` from the Makefile or shell environment.

## Configure TLS

Nginx reads `infra/nginx/certs/tls.crt` and `infra/nginx/certs/tls.key`. On first start, the startup script generates a self-signed certificate if the pair does not yet exist. For an external domain, install a trusted certificate pair and restrict permissions on the private key file. The generation script preserves any existing pair.

Verify that DNS resolves to your server and that the certificate covers the hostname in `PUBLIC_BASE_URL`. Example verification for local HTTPS using the certificate from the working copy:

```bash
curl --fail --silent --show-error \
  --cacert infra/nginx/certs/tls.crt \
  https://localhost:18443/health/ready
```

Replace the hostname and port for your environment. A publicly trusted certificate is verified automatically against the system trust store.

## Verify Before Opening Access

1. Check the `migrator` status. For this one-shot service, the expected status after applying migrations is `Exited (0)`.
2. Call `/health/live` and `/health/ready`. If the latter returns `503`, see [dependency diagnostics](../operations/#health-checks).
3. Open `/ui/` and create the owner account. Connect a test marketplace account and wait for one successful collection run.
4. Confirm that internal ports for ClickHouse, Metabase, and metrics are not exposed externally. Restrict external HTTPS access on the server according to where your team connects from.
5. Before upgrading prod, test the exact same set of images in stage. Record image versions and [verify your backup](../backup/).

[Environments guide in the repository](https://github.com/Bormotoon/BormoStats/blob/main/docs/environments.md)
