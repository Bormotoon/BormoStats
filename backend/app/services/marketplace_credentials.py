"""Manage seller credentials without exposing plaintext to the browser."""

from __future__ import annotations

import os
import time
from collections.abc import Mapping

from app.core.config import Settings
from app.models.organization import ShopAccountCreate
from app.services.organization_service import OrganizationService
from clickhouse_connect.driver import Client
from redis import Redis
from redis.exceptions import LockError

from common.env_validation import configured_credential
from common.marketplace_credentials import (
    FIELDS,
    IDENTITY_FIELDS,
    Connection,
    credential_issues,
    encode,
    load_connections,
)


class CredentialConflictError(ValueError):
    """The requested change is incompatible with the existing account binding."""


class CredentialForbiddenError(PermissionError):
    """The caller does not own the account."""


def _env(settings: Settings) -> dict[str, str]:
    # Pydantic can read .env itself (bare-metal backend), whereas workers get env.
    result = dict(os.environ)
    for name, descriptor in Settings.model_fields.items():
        if descriptor.alias and descriptor.alias in {
            key for keys in FIELDS.values() for key in keys
        } | {"WB_ACCOUNT_ID", "OZON_ACCOUNT_ID", "YM_ACCOUNT_ID"}:
            result[descriptor.alias] = str(getattr(settings, name))
    return result


def connections(ch: Client, settings: Settings) -> dict[str, Connection]:
    return load_connections(ch, _env(settings), settings.webhook_secret_key)


def status_for(connection: Connection, org: str) -> dict[str, object]:
    manageable = connection.available and (
        connection.organization_id == org
        or (connection.source == "env" and not connection.organization_id and org == "default")
    )
    return {
        "marketplace": connection.marketplace,
        "account_id": connection.account_id if manageable else "",
        "manageable": manageable,
        "source": connection.source if manageable else "unavailable",
        "revision": connection.revision if manageable else 0,
        "configured": {key: bool(connection.value(key)) for key in FIELDS[connection.marketplace]}
        if manageable
        else {},
    }


def scoped_settings(
    ch: Client, settings: Settings, organization_id: str
) -> tuple[Settings, dict[str, Connection]]:
    """Supply only credentials of the caller's account to API-side write clients."""
    snapshots = connections(ch, settings)
    by_alias = {field.alias: name for name, field in Settings.model_fields.items()}
    updates = {}
    for provider, connection in snapshots.items():
        allowed = connection.permits(connection.account_id, organization_id)
        for key in (*FIELDS[provider], f"{provider.upper()}_ACCOUNT_ID"):
            name = by_alias.get(key)
            if name:
                updates[name] = connection.value(key) if allowed else ""
    return settings.model_copy(update=updates), snapshots


def save_connection(
    ch: Client,
    settings: Settings,
    organization_id: str,
    marketplace: str,
    changes: Mapping[str, str],
    expected_revision: int,
    *,
    disconnect: bool = False,
) -> Connection:
    if marketplace not in FIELDS or any(key not in FIELDS[marketplace] for key in changes):
        raise CredentialConflictError("unknown marketplace field")
    # Serialize changes, including initial account binding. A lost lock cannot
    # accidentally re-enable credentials. A crashed writer requires operator review.
    with Redis.from_url(
        settings.authenticated_redis_url, socket_timeout=5, socket_connect_timeout=5
    ) as redis:
        lock = redis.lock(f"bormostats:marketplace-connection:{marketplace}", blocking=False)
        if not lock.acquire(blocking=False):
            raise CredentialConflictError("connection update in progress")
        try:
            current = connections(ch, settings)[marketplace]
            if not status_for(current, organization_id)["manageable"]:
                raise CredentialForbiddenError("marketplace account is not available")
            if current.revision != expected_revision:
                raise CredentialConflictError("connection changed; reload settings")
            values = dict(current.values)
            if disconnect:
                # Retain seller identifiers as a binding, but remove every API secret.
                values = {
                    key: values.get(key, "") if key in IDENTITY_FIELDS[marketplace] else ""
                    for key in FIELDS[marketplace]
                }
            else:
                for key, raw in changes.items():
                    value = configured_credential(raw)
                    if raw.strip() and not value:
                        raise CredentialConflictError("example credentials are not accepted")
                    old = values.get(key, "")
                    if key in IDENTITY_FIELDS[marketplace] and old and old != value:
                        raise CredentialConflictError(
                            "seller identity is already bound; create a separate installation "
                            "to connect a different seller"
                        )
                    values[key] = value
                issues = credential_issues(marketplace, values)
                if issues:
                    raise CredentialConflictError("; ".join(issues))

            account_id = current.account_id
            if (
                marketplace == "ym"
                and current.source == "env"
                and not current.organization_id
                and account_id == "default"
                and not os.getenv("YM_ACCOUNT_ID")
                and not settings.ym_campaign_id
                and values.get("YM_CAMPAIGN_ID")
            ):
                account_id = values["YM_CAMPAIGN_ID"]
            account_service = OrganizationService(ch)
            account = account_service.get_shop_account(account_id, marketplace)
            if account is not None and account.organization_id != organization_id:
                raise CredentialForbiddenError("marketplace account is not available")
            if account is None:
                if organization_id != "default":
                    raise CredentialForbiddenError("marketplace account is not available")
                if disconnect:
                    raise CredentialConflictError("no account has been configured")
                account_service.create_shop_account(
                    ShopAccountCreate(
                        account_id=account_id,
                        marketplace=marketplace,
                        title={"wb": "Wildberries", "ozon": "Ozon", "ym": "Яндекс Маркет"}[
                            marketplace
                        ],
                    ),
                    organization_id,
                )
            saved = Connection(
                marketplace,
                account_id,
                organization_id,
                "managed",
                values,
                max(current.revision + 1, time.time_ns()),
            )
            payload = encode(saved, settings.webhook_secret_key)
            ch.insert(
                "sys_marketplace_connection",
                [[marketplace, account_id, organization_id, payload, saved.revision]],
                column_names=[
                    "marketplace",
                    "account_id",
                    "organization_id",
                    "encrypted_payload",
                    "revision",
                ],
            )
            return saved
        finally:
            try:
                lock.release()
            except LockError:
                raise CredentialConflictError("connection lock lost") from None
