# Authentication, roles and tenancy

## Principals

| Principal | Key | Scope |
|---|---|---|
| Platform admin | `ADMIN_API_KEY` | ops endpoints (`/admin`, `/organizations`, `/costs`, `/ai`), any organization via `X-Organization-Id` (default `default`) |
| User | `bsk_<key_id>_<secret>` issued per user | exactly one organization (from the user record) and the user's membership role |
| Anonymous | none | only when `PUBLIC_READ_API=true` (dev): read-only analytics of the `default` organization |

Every request resolves to an `AuthContext` (`principal_id`, `organization_id`, `role`,
`scopes`, `auth_method`). Services receive the organization from this context only;
request bodies and query parameters cannot select a tenant.

## HTTP caching

The backend sends `Cache-Control: no-store` on API responses under `/api/`, including
analytics, CSV downloads and errors. Keep this header when configuring a reverse proxy.
The server can still reuse query results in Redis. Static files under `/ui/` keep their
own cache policy. The header does not delete files a user saves to disk.

## Roles and scopes

| Role | Satisfies | Scopes |
|---|---|---|
| owner | owner, admin, manager, analyst, viewer | read:analytics, write:catalog, write:settings, manage:users, execute:marketplace |
| admin | admin, manager, analyst, viewer | same as owner |
| manager | manager, analyst, viewer | read:analytics, write:catalog |
| analyst | analyst, viewer | read:analytics |
| viewer | viewer | read:analytics |

The policy is an explicit table (`app.core.auth.ROLE_GRANTS`), not the enum order.
A user without a membership row in its organization gets **403**.

## User API keys

- Created with `POST /api/v1/users` (optionally `api_key_ttl_days`) and
  `POST /api/v1/users/{id}/rotate-key`; the plaintext key is returned once.
- Stored as `api_key_id` + salted scrypt hash (`N=2^14, r=8, p=1`). Legacy plaintext keys
  were converted by migration `0021` to SHA-256 digests and are upgraded to scrypt on
  first use.
- `POST /users/{id}/revoke-key` revokes one key, `POST /users/revoke-all-keys` all keys
  of the organization. Revocations apply within `AUTH_CACHE_TTL_SECONDS` (30 s) on every
  API process.
- `sys_api_key_usage` records the last use per key (throttled to one write per 5 min).

## Master key hygiene

- Compared in constant time; restrict it with `ADMIN_ALLOWED_NETWORKS` (the proxy
  overwrites `X-Forwarded-For` and uvicorn runs with `--proxy-headers`).
- Do not use it in the web UI day-to-day; create personal user keys instead.

## First launch and password recovery

On an empty installation, the login page requests the owner's name, e-mail and
password. The installation key (`ADMIN_API_KEY`, generated in `.env`) proves
control of the server. It is sent only for setup or recovery, never stored in the
browser as a user session. Setup is closed permanently while any user exists;
existing installations keep their users. Use HTTPS and keep the installation key
private. Password recovery requires the account e-mail and this installation key;
it does not require SMTP or expose the previous password. Recovery invalidates
all existing browser sessions, including sessions created concurrently against
the previous password generation. Personal API keys have their own revocation
lifecycle. A password mutation interrupted during a database write may leave a
Redis mutex; inspect the database and writer state before operator intervention.

## Marketplace connections

The organization owner manages marketplace credentials in Settings. Each
marketplace has one seller account per installation under the current collector
model. Ozon seller (`OZON_CLIENT_ID`) and Yandex business (`YM_BUSINESS_ID`) identifiers are fixed once bound; `YM_CAMPAIGN_ID` supports one or multiple comma-separated Campaign IDs (FBY, FBS, DBS, Express) belonging to that bound `YM_BUSINESS_ID`.
rotate credentials for the same seller only (including WB). UI-managed secrets
are encrypted with AES-GCM using a domain-separated key derived from
`WEBHOOK_SECRET_KEY`. Back up this key securely along with the database.
Changing it without re-encrypting records makes saved connections unavailable.
Secrets are never returned by the settings API; the API returns field presence
and a revision for concurrent-update protection. Credentials from `.env` apply
until a UI-managed record exists. Disconnect retains the account binding and
disables credentials without falling back to `.env`. Saving validates required
field groups, not marketplace authentication; the next collector execution uses
the new snapshot. In-flight tasks may finish with their previous snapshot.

Upgrade: apply migrations 0052 and 0053 before running the new backend and
workers. Do not downgrade to legacy credential readers after saving or
disconnecting a managed connection: they can reactivate old `.env` credentials.
Do not remove the password generation columns after password recovery, because
older binaries do not enforce the generation check.

## Audit

All `POST/PUT/PATCH/DELETE` requests under `/api/` are written to `sys_audit_log`
(actor, organization, route, path parameters, status code, `X-Request-ID`).
Admin actions additionally keep their detailed payload in `details_json`.
