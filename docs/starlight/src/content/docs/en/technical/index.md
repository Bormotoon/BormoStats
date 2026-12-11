---
title: Technical Documentation
description: BormoStats architecture, server deployment, HTTP API, data warehouse, and operations.
---

BormoStats runs as a Docker Compose stack. The web interface and API read data from ClickHouse, while background tasks collect reports via the official Wildberries, Ozon, and Yandex Market APIs. This guide describes the `main` branch stack with the installation model introduced in version 1.5.5.

## Installation and Operations

| Task | Guide |
| --- | --- |
| Run a standalone instance on a server | [Deployment and Environments](./deployment/) |
| Grant access to reports and connect a store | [Access, Roles, and Secrets](./security/) |
| Check reports and API key permissions per marketplace | [Marketplace Capabilities Matrix](./marketplaces/) |
| Troubleshoot a service outage or stale data | [Monitoring and Diagnostics](./operations/) |
| Prepare an upgrade and verify a backup | [Upgrades and Recovery](./backup/) |

## Code and Data

| Task | Guide |
| --- | --- |
| Find which service handles a part of the data pipeline | [Architecture and Components](./architecture/) |
| Backfill a missed period and verify processing | [Data Collection and Synchronization](./sync/) |
| Explain a discrepancy in amounts or stock levels | [Data Model and Calculations](./data-model/) |
| Reconcile a single SKU from Ozon accruals to the Sales screen | [Ozon Sale and Return Reconciliation](./sales-reconciliation/) |
| Read a report from a script | [HTTP API](./api/) |
| Export CSVs, push stock levels, or receive webhook events | [Integrations Reference](./integrations/) |
| Make a change and verify it locally | [Development and Testing](./development/) |

To get started with the application, see [Installation and First Login](../getting-started/). Screenshots in this guide were captured on desktop using test data.
