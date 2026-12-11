---
title: Upgrades and Recovery
description: Backups, restore drills, Compose upgrades, and migration safeguards.
---

## Backups

`make backup` creates a native ClickHouse backup, a Redis snapshot, and a Metabase data archive. The archive is written to `backups/` or the configured `BACKUP_DIR`, accompanied by a SHA-256 checksum file. When `BACKUP_GPG_RECIPIENT` is set, the archive is GPG-encrypted. Retention is controlled by `BACKUP_RETENTION_DAYS` (14 days by default).

```bash
make backup ENV_FILE=.env.stage.local
```

Verify that the command exited cleanly and that both the archive and checksum file exist. Copy backups off the Docker host to external storage. The `.env` file and TLS certificates are not included in this archive—store configuration separately, especially `WEBHOOK_SECRET_KEY`, which is required to decrypt stored marketplace connections after recovery.

## Restore Verification

Run restore checks on staging or a dedicated recovery host with enough disk space for an additional database. The script reads settings for the specified environment and creates, validates, and drops a temporary database named `<CH_DB>_restore_check`. Use a host where no real database shares that name.

```bash
make restore-check ENV_FILE=.env.stage.local
```

By default, the command picks the newest archive. To verify a specific archive, pass its path explicitly:

```bash
ENV_FILE="$PWD/.env.stage.local" bash scripts/restore_check.sh \
  "$PWD/backups/bormostats-20261209T020000Z.tar.gz"
```

Pass the path to an existing archive (GPG-encrypted archives require the decryption key). The script verifies the checksum if present, then checks that key restored tables remain non-empty whenever the source tables contain rows, outputting a CSV comparison. This check covers ClickHouse; validate Redis, Metabase, and user login separately on the same test host.

## Upgrade Procedure

1. Review the release version, release notes, and any new environment variables. Test the upgrade and UI sign-in on staging first.
2. Record the current application version and image tags. Confirm that a fresh backup has been created and verified.
3. Check out the target commit or pin the target image tags, using the exact same env file and `STACK_NAME` as normal operations.
4. Run the upgrade inside a maintenance window—Compose recreates containers, which may cause brief downtime.

```bash
make upgrade ENV=stage ENV_FILE=.env.stage.local
```

`upgrade.sh` validates configuration, takes a pre-release backup while ClickHouse is running, builds or pulls images, runs `migrator`, restarts services, and waits for `/ready`. Once `/ready` returns `200`, verify login, the last mart rebuild timestamp, and a report for a known date range.

## Migrations and Upgrade Failures

Before upgrading, run `make migrate-verify` to validate migration files offline without connecting to the database. `make migrate-status` reads the live database's migration log and requires valid connection variables in the process environment. During a Compose upgrade, the stack runs its own `migrator` container.

Applied SQL migration files have stored checksums. If a schema adjustment is needed, add a new migration rather than editing an applied one. If a migration fails, save the logs and inspect the migration table before retrying. Rolling back the application depends on compatibility with the new schema; if changes are irreversible or older code reads secrets differently, test restoring a compatible backup on a separate host.

[Migration policy](https://github.com/Bormotoon/BormoStats/blob/main/docs/migration_policy.md) · [Disaster recovery](https://github.com/Bormotoon/BormoStats/blob/main/docs/disaster_recovery.md)
