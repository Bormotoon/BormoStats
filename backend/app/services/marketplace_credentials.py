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
    PRESERVED_ON_DISCONNECT,
    Connection,
    build_ym_campaign_accounts,
    credential_issues,
    encode,
    load_connections,
    normalize_ym_campaign_ids,
    parse_ym_campaign_ids,
)


class CredentialConflictError(ValueError):
    """The requested change is incompatible with the existing account binding."""


class CredentialForbiddenError(PermissionError):
    """The caller does not own the account."""


class CredentialExternalAuthError(RuntimeError):
    """Marketplace API rejected the supplied credentials."""


class CredentialRateLimitError(RuntimeError):
    """Marketplace API rate limit reached."""


class CredentialUpstreamError(RuntimeError):
    """Marketplace API returned an upstream/network error."""


def _env(settings: Settings) -> dict[str, str]:
    # Pydantic can read .env itself (bare-metal backend), whereas workers get env.
    result = dict(os.environ)
    for name, descriptor in Settings.model_fields.items():
        if (
            descriptor.alias
            and descriptor.alias
            in {key for keys in FIELDS.values() for key in keys}
            | {"WB_ACCOUNT_ID", "OZON_ACCOUNT_ID", "YM_ACCOUNT_ID", "YM_CAMPAIGN_IDS"}
            and hasattr(settings, name)
        ):
            result[descriptor.alias] = str(getattr(settings, name))
    return result


def connections(ch: Client, settings: Settings) -> dict[str, Connection]:
    return load_connections(ch, _env(settings), getattr(settings, "webhook_secret_key", ""))


def _ym_campaigns_summary(ch: Client | None, connection: Connection) -> list[dict[str, str]]:
    if connection.marketplace != "ym" or not connection.campaign_ids:
        return []
    aids = list(connection.account_ids)
    placement_by_cid: dict[str, str] = {}
    title_by_aid: dict[str, str] = {}
    if ch is not None and aids:
        try:
            for cid, ctype in ch.query(
                "SELECT campaign_id, campaign_type FROM raw_ym_campaigns FINAL"
                " WHERE account_id IN {aids:Array(String)}",
                parameters={"aids": aids},
            ).result_rows:
                placement_by_cid[str(cid)] = str(ctype or "")
        except Exception:
            pass
        try:
            for aid, title in ch.query(
                "SELECT account_id, title FROM dim_account FINAL"
                " WHERE marketplace = 'ym' AND account_id IN {aids:Array(String)}",
                parameters={"aids": aids},
            ).result_rows:
                title_by_aid[str(aid)] = str(title or "")
        except Exception:
            pass
    out: list[dict[str, str]] = []
    for cid in connection.campaign_ids:
        aid = connection.account_id_for(cid)
        out.append(
            {
                "campaign_id": cid,
                "account_id": aid,
                "placement_type": placement_by_cid.get(cid, ""),
                "title": title_by_aid.get(aid, ""),
            }
        )
    return out


def status_for(connection: Connection, org: str, ch: Client | None = None) -> dict[str, object]:
    manageable = connection.available and (
        connection.organization_id == org
        or (connection.source == "env" and not connection.organization_id and org == "default")
    )
    payload: dict[str, object] = {
        "marketplace": connection.marketplace,
        "account_id": connection.account_id if manageable else "",
        "account_ids": list(connection.account_ids) if manageable else [],
        "campaign_ids": list(connection.campaign_ids) if manageable else [],
        "manageable": manageable,
        "source": connection.source if manageable else "unavailable",
        "revision": connection.revision if manageable else 0,
        "configured": {key: bool(connection.value(key)) for key in FIELDS[connection.marketplace]}
        if manageable
        else {},
    }
    if manageable and connection.marketplace == "ym":
        payload["campaigns"] = _ym_campaigns_summary(ch, connection)
    return payload


def scoped_settings(
    ch: Client, settings: Settings, organization_id: str
) -> tuple[Settings, dict[str, Connection]]:
    """Supply only credentials of the caller's account to API-side write clients."""
    snapshots = connections(ch, settings)
    by_alias = {field.alias: name for name, field in Settings.model_fields.items()}
    updates = {}
    for provider, connection in snapshots.items():
        allowed = bool(connection.account_ids) and connection.permits(
            connection.account_ids[0], organization_id
        )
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
                preserved = PRESERVED_ON_DISCONNECT[marketplace]
                values = {
                    key: values.get(key, "") if key in preserved else ""
                    for key in FIELDS[marketplace]
                }
            else:
                for key, raw in changes.items():
                    value = configured_credential(raw)
                    if raw.strip() and not value:
                        raise CredentialConflictError("example credentials are not accepted")
                    if marketplace == "ym" and key == "YM_CAMPAIGN_ID" and value:
                        try:
                            value = normalize_ym_campaign_ids(value)
                        except ValueError as exc:
                            raise CredentialConflictError(str(exc)) from None
                    old = values.get(key, "")
                    if key in IDENTITY_FIELDS[marketplace] and old and old != value:
                        raise CredentialConflictError(
                            "seller identity is already bound; create a separate installation "
                            "to connect a different seller"
                        )
                    values[key] = value
                if marketplace == "ym" and values.get("YM_CAMPAIGN_ID"):
                    try:
                        values["YM_CAMPAIGN_ID"] = normalize_ym_campaign_ids(
                            values["YM_CAMPAIGN_ID"]
                        )
                    except ValueError as exc:
                        raise CredentialConflictError(str(exc)) from None
                issues = credential_issues(marketplace, values)
                if issues:
                    raise CredentialConflictError("; ".join(issues))

            account_id = current.account_id
            campaign_accounts: dict[str, str] = {}
            if marketplace == "ym":
                if disconnect:
                    campaign_accounts = dict(current.campaign_accounts)
                else:
                    cids = parse_ym_campaign_ids(values.get("YM_CAMPAIGN_ID", ""))
                    is_fresh_env = (
                        current.source == "env"
                        and not current.organization_id
                        and account_id == "default"
                        and not os.getenv("YM_ACCOUNT_ID")
                        and not settings.ym_campaign_id
                    )
                    legacy_acc = (
                        ""
                        if (
                            is_fresh_env or current.source == "managed" or current.campaign_accounts
                        )
                        else (os.getenv("YM_ACCOUNT_ID", "").strip() or current.account_id)
                    )
                    try:
                        campaign_accounts = build_ym_campaign_accounts(
                            cids,
                            legacy_account_id=legacy_acc,
                            existing_map=current.campaign_accounts,
                        )
                    except ValueError as exc:
                        raise CredentialConflictError(str(exc)) from None
                    if campaign_accounts and (
                        is_fresh_env or account_id not in campaign_accounts.values()
                    ):
                        account_id = next(iter(campaign_accounts.values()))

            target_accounts = (
                list(dict.fromkeys(campaign_accounts.values()))
                if marketplace == "ym" and campaign_accounts
                else [account_id]
            )
            account_service = OrganizationService(ch)
            for aid in target_accounts:
                account = account_service.get_shop_account(aid, marketplace)
                if account is not None and account.organization_id != organization_id:
                    raise CredentialForbiddenError("marketplace account is not available")
                if account is None:
                    owns_connection = (
                        organization_id == "default" or current.organization_id == organization_id
                    )
                    if not owns_connection:
                        raise CredentialForbiddenError("marketplace account is not available")
                    if disconnect:
                        raise CredentialConflictError("no account has been configured")
                    default_title = (
                        "Яндекс Маркет"
                        if marketplace == "ym" and aid == "default"
                        else f"Яндекс Маркет ({aid})"
                        if marketplace == "ym"
                        else {"wb": "Wildberries", "ozon": "Ozon"}[marketplace]
                    )
                    account_service.create_shop_account(
                        ShopAccountCreate(
                            account_id=aid,
                            marketplace=marketplace,
                            title=default_title,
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
                campaign_accounts=campaign_accounts,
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


def discover_ym_campaigns(
    ch: Client,
    settings: Settings,
    organization_id: str,
    *,
    api_key_override: str = "",
    business_id_override: str = "",
) -> list[dict[str, str]]:
    """Fetch campaigns for the organization's Yandex Market Business ID."""
    current = connections(ch, settings)["ym"]
    if not status_for(current, organization_id)["manageable"]:
        raise CredentialForbiddenError("marketplace account is not available")
    api_key = configured_credential(api_key_override) or current.value("YM_API_KEY")
    bound_business_id = current.value("YM_BUSINESS_ID")
    requested_business_id = configured_credential(business_id_override)
    if bound_business_id and requested_business_id and requested_business_id != bound_business_id:
        raise CredentialConflictError("YM_BUSINESS_ID cannot be changed once bound")
    business_id = requested_business_id or bound_business_id
    if not api_key:
        raise CredentialConflictError("YM_API_KEY is required")
    if business_id and (
        not business_id.isascii() or not business_id.isdigit() or int(business_id) <= 0
    ):
        raise CredentialConflictError("YM_BUSINESS_ID must be a positive numeric identifier")
    import httpx

    from collectors.ym.client import YmClient
    from collectors.ym.errors import YmApiError, YmAuthError, YmRateLimitError

    client = YmClient(api_key)
    try:
        rows = client.campaigns()
    except YmAuthError as exc:
        raise CredentialExternalAuthError("Yandex Market rejected YM_API_KEY") from exc
    except YmRateLimitError as exc:
        raise CredentialRateLimitError("Yandex Market rate limit exceeded") from exc
    except (httpx.HTTPError, YmApiError) as exc:
        raise CredentialUpstreamError("Yandex Market API request failed") from exc
    finally:
        client.close()
    discovered: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        biz = row.get("business")
        if (
            business_id
            and isinstance(biz, dict)
            and biz.get("id") is not None
            and str(biz.get("id")) != business_id
        ):
            continue
        cid = str(row.get("id") or "").strip()
        if not cid:
            continue
        discovered.append(
            {
                "campaign_id": cid,
                "placement_type": str(row.get("placementType") or ""),
                "domain": str(row.get("domain") or ""),
            }
        )
    return discovered
