---
title: Access, Roles, and Secrets
description: User credentials, organization isolation, API keys, permissions, and automation modes.
---

## Credentials

| Credential | Purpose |
| --- | --- |
| Email and password | Sign in to the web UI and obtain a browser session |
| `ADMIN_API_KEY` | Confirms ownership during initial setup and recovery; also grants platform operator access to admin routes |
| Personal key (`bsk_<id>_<secret>`) | Authenticates API requests on behalf of a user with that user's role permissions |
| Marketplace account tokens | Grants collectors and enabled write actions access to Wildberries, Ozon, or Yandex Market APIs |
| `WEBHOOK_SECRET_KEY` | Root secret from which the application derives a dedicated encryption key for stored connections |

On first launch, the owner confirms control of the installation using `ADMIN_API_KEY`. Regular sign-ins use email and password. Password recovery invalidates existing browser sessions, while personal API keys are revoked separately.

An integration key is shown once upon user creation or rotation; the application stores only the key ID and a hash of the secret. Deliver the key over a secure channel and keep it in a secrets manager. If a key is lost, issue a new one and update the client configuration. Restrict operator access via `ADMIN_ALLOWED_NETWORKS` whenever your infrastructure allows specifying trusted CIDRs.

## How Permissions Are Resolved

| Role | Scope |
| --- | --- |
| `viewer`, `analyst` | Read access to available analytics |
| `manager` | Access to unit economics and COGS, plus selected catalog and sync operations |
| `admin` | Manages users, organization settings, and allowed actions |
| `owner` | All `admin` capabilities plus managing marketplace connections for the organization |

Every request carries a context with the user ID, organization, and role. Application code reads the organization from this context. Regular users can only filter accounts within their own organization. Platform operators have separate authorization checks, and specific endpoints enforce additional guards.

## How Marketplace Keys Change

The owner manages connections in Settings. The application encrypts stored secrets and exposes only presence flags back to the UI. Settings updates use optimistic locking via a version number so concurrent edits cannot overwrite each other.

Once a connection is saved through the UI, the stored configuration takes precedence over legacy `.env` values. Disabling a connection preserves the store mapping while turning off access. Any background task that started earlier may finish using its own settings snapshot. To validate a key saved via the UI, inspect the result of a fresh collector run—`make check-tokens` checks the `.env` file only.

When restoring a backup, migrate `WEBHOOK_SECRET_KEY` alongside the database archive. Replacing this secret arbitrarily breaks decryption of already-stored connections. For planned rotation, follow the [credential rotation guide](https://github.com/Bormotoon/BormoStats/blob/main/docs/credential_rotation.md).

## Writing to Marketplaces

New pricing and bid automation rules start in simulation mode, recording calculations in the log with status `simulated`. Sending real updates requires the `execute:marketplace` permission, an active live-write mode on the rule, and `MARKETPLACE_ACTIONS_ENABLED=true` on the worker. A per-run cap limits the number of live API calls.

Actual write operations are logged in `sys_marketplace_actions`. After sending an update, the application queries the marketplace for the new value and compares it against what was pushed. `applied` indicates the request succeeded; `confirmed` is set once the value is verified on the marketplace. Review auto-replies have their own flag, `REVIEW_AUTO_REPLY_ACTIONS_ENABLED`; if left blank, the worker falls back to the global flag.

Look up admin API events in `sys_audit_log` by user, organization, route, or `X-Request-ID`. Before enabling live automation on a production account, validate the simulation log on a single rule first.

[Role contract](https://github.com/Bormotoon/BormoStats/blob/main/docs/authentication.md) · [Marketplace write action rules](https://github.com/Bormotoon/BormoStats/blob/main/docs/marketplace_actions.md)
