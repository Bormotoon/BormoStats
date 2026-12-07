"""Shared encrypted marketplace connection snapshots.

The existing collectors have one seller account per marketplace per instance.
Managed credentials are bound to that account and its organization. An empty
managed record is a deliberate disconnect, never a request to restore env keys.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from common.env_validation import configured_credential
from common.secret_box import SecretBoxError, decrypt_secret, encrypt_secret

FIELDS: dict[str, tuple[str, ...]] = {
    "wb": (
        "WB_TOKEN_STATISTICS",
        "WB_TOKEN_ANALYTICS",
        "WB_TOKEN_FINANCE",
        "WB_TOKEN_MARKETPLACE",
        "WB_TOKEN_PRICES",
        "WB_TOKEN_PROMOTION",
        "WB_TOKEN_CONTENT",
        "WB_TOKEN_FEEDBACKS",
    ),
    "ozon": ("OZON_CLIENT_ID", "OZON_API_KEY", "OZON_PERF_CLIENT_ID", "OZON_PERF_CLIENT_SECRET"),
    "ym": (
        "YM_API_KEY",
        "YM_BUSINESS_ID",
        "YM_CAMPAIGN_ID",
        "YM_API_KEY_PRICING",
        "YM_API_KEY_REVIEWS",
    ),
}
IDENTITY_FIELDS = {
    "wb": (),
    "ozon": ("OZON_CLIENT_ID",),
    "ym": ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID"),
}
ACCOUNT_KEYS = {"wb": "WB_ACCOUNT_ID", "ozon": "OZON_ACCOUNT_ID", "ym": "YM_ACCOUNT_ID"}
FIELD_PROVIDER = {key: provider for provider, keys in FIELDS.items() for key in keys}
FIELD_PROVIDER.update({key: provider for provider, key in ACCOUNT_KEYS.items()})


@dataclass(frozen=True)
class Connection:
    marketplace: str
    account_id: str
    organization_id: str
    source: str
    values: dict[str, str] = field(repr=False)
    revision: int = 0
    available: bool = True

    def value(self, key: str) -> str:
        if not self.available:
            return ""
        if key == ACCOUNT_KEYS[self.marketplace]:
            return self.account_id
        return self.values.get(key, "")

    def permits(self, account_id: str, organization_id: str | None = None) -> bool:
        return (
            self.available
            and self.account_id == account_id
            and (organization_id is None or self.organization_id == organization_id)
        )


def legacy_account(provider: str, env: Mapping[str, str | None]) -> str:
    return (
        env.get(ACCOUNT_KEYS[provider])
        or (env.get("YM_CAMPAIGN_ID") if provider == "ym" else "")
        or "default"
    ).strip()


def legacy_connections(env: Mapping[str, str | None]) -> dict[str, Connection]:
    return {
        provider: Connection(
            provider,
            legacy_account(provider, env),
            "",
            "env",
            {key: configured_credential(env.get(key)) for key in keys},
        )
        for provider, keys in FIELDS.items()
    }


def _master(master_key: str) -> str:
    if not master_key.strip():
        raise SecretBoxError("marketplace credential encryption key unavailable")
    return master_key + ":marketplace-credentials:v1"


def encode(connection: Connection, master_key: str) -> str:
    return encrypt_secret(
        json.dumps(
            {
                "marketplace": connection.marketplace,
                "account_id": connection.account_id,
                "organization_id": connection.organization_id,
                "revision": connection.revision,
                "values": connection.values,
            },
            sort_keys=True,
            separators=(",", ":"),
        ),
        _master(master_key),
    )


def decode(
    provider: str, account_id: str, org: str, payload: str, revision: int, master_key: str
) -> Connection:
    try:
        data = json.loads(decrypt_secret(payload, _master(master_key)))
        values = data["values"]
        if (
            data["marketplace"] != provider
            or data["account_id"] != account_id
            or data["organization_id"] != org
            or data["revision"] != revision
            or not isinstance(values, dict)
            or set(values) != set(FIELDS[provider])
            or not all(isinstance(value, str) for value in values.values())
        ):
            raise ValueError("invalid credential binding")
    except (KeyError, TypeError, ValueError) as exc:
        raise SecretBoxError("invalid marketplace credential record") from exc
    return Connection(provider, account_id, org, "managed", values, revision)


def load_connections(
    ch: Any, env: Mapping[str, str | None], master_key: str
) -> dict[str, Connection]:
    """Read a single runtime snapshot. Query failure must never restore old env keys."""
    result = legacy_connections(env)
    owners = {
        (str(mp), str(account)): str(org)
        for mp, account, org in ch.query(
            "SELECT marketplace, account_id, organization_id FROM dim_account FINAL"
        ).result_rows
    }
    for provider, connection in result.items():
        owner = owners.get((provider, connection.account_id), "")
        result[provider] = Connection(
            provider,
            connection.account_id,
            owner,
            "env",
            connection.values,
        )
    for provider, account, org, payload, revision in ch.query(
        "SELECT marketplace, account_id, organization_id, encrypted_payload, revision "
        "FROM sys_marketplace_connection FINAL"
    ).result_rows:
        provider, account, org = str(provider), str(account), str(org)
        if provider not in FIELDS:
            continue
        try:
            connection = decode(provider, account, org, str(payload), int(revision), master_key)
        except SecretBoxError:
            connection = Connection(provider, account, org, "managed", {}, int(revision), False)
        if owners.get((provider, account)) != org:
            # Fail closed if the platform operator has moved/deleted the account.
            connection = Connection(provider, account, org, "managed", {}, int(revision), False)
        result[provider] = connection
    return result


def credential_issues(provider: str, values: Mapping[str, str]) -> list[str]:
    groups = {
        "wb": (),
        "ozon": (
            ("OZON_CLIENT_ID", "OZON_API_KEY"),
            ("OZON_PERF_CLIENT_ID", "OZON_PERF_CLIENT_SECRET"),
        ),
        "ym": (("YM_API_KEY", "YM_BUSINESS_ID", "YM_CAMPAIGN_ID"),),
    }[provider]
    issues = []
    for group in groups:
        if any(values.get(key) for key in group):
            missing = [key for key in group if not values.get(key)]
            if missing:
                issues.append("Missing " + ", ".join(missing))
    if provider == "ym":
        for key in ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID"):
            value = values.get(key, "")
            if value and (not value.isascii() or not value.isdigit() or int(value) <= 0):
                issues.append(key + " must be a positive numeric identifier")
        if any(values.get(key) for key in ("YM_API_KEY_PRICING", "YM_API_KEY_REVIEWS")) and not all(
            values.get(key) for key in ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID")
        ):
            issues.append("Yandex business and campaign identifiers are required")
    return issues


def ensure_ym_account_registered(
    ch: Any,
    account_id: str,
    organization_id: str = "default",
    title: str = "",
) -> bool:
    """Ensure a configured Yandex Market account exists in dim_account."""
    aid = account_id.strip()
    if not aid or aid == "default":
        return False
    rows = ch.query(
        "SELECT count() FROM dim_account FINAL"
        " WHERE marketplace = 'ym' AND account_id = {aid:String}",
        parameters={"aid": aid},
    ).result_rows
    if rows and int(rows[0][0] or 0) > 0:
        return False
    resolved_title = title.strip() or f"Яндекс Маркет ({aid})"
    now = datetime.now(UTC).replace(tzinfo=None)
    ch.command(
        "INSERT INTO dim_account (account_id, marketplace, organization_id, title, created_at)"
        " VALUES ({aid:String}, 'ym', {oid:String}, {title:String}, {ts:DateTime})",
        parameters={"aid": aid, "oid": organization_id, "title": resolved_title, "ts": now},
    )
    return True
