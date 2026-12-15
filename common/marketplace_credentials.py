"""Shared encrypted marketplace connection snapshots.

The existing collectors have one seller account per marketplace per instance.
Managed credentials are bound to that account and its organization. An empty
managed record is a deliberate disconnect, never a request to restore env keys.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from common.env_validation import (
    configured_credential,
)
from common.env_validation import (
    normalize_ym_campaign_ids as normalize_ym_campaign_ids,
)
from common.env_validation import (
    parse_ym_campaign_ids as parse_ym_campaign_ids,
)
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
    "ym": ("YM_BUSINESS_ID",),
}
PRESERVED_ON_DISCONNECT = {
    "wb": (),
    "ozon": ("OZON_CLIENT_ID",),
    "ym": ("YM_BUSINESS_ID", "YM_CAMPAIGN_ID"),
}
ACCOUNT_KEYS = {"wb": "WB_ACCOUNT_ID", "ozon": "OZON_ACCOUNT_ID", "ym": "YM_ACCOUNT_ID"}
FIELD_PROVIDER = {key: provider for provider, keys in FIELDS.items() for key in keys}
FIELD_PROVIDER.update({key: provider for provider, key in ACCOUNT_KEYS.items()})
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _parse_legacy_ym_account_spec(
    legacy_account_id: str, campaign_ids: Sequence[str]
) -> tuple[str, dict[str, str]]:
    raw = legacy_account_id.strip()
    if not raw:
        return "", {}
    explicit: dict[str, str] = {}
    if "," in raw or ";" in raw:
        parts = [p.strip() for p in re.split(r"[,;]+", raw) if p.strip()]
        for part in parts:
            if ":" not in part:
                raise ValueError(
                    "YM_ACCOUNT_ID mapping must use '<campaign_id>:<account_id>' entries"
                )
            cid, aid = (item.strip() for item in part.split(":", 1))
            if not cid.isascii() or not cid.isdigit() or int(cid) <= 0:
                raise ValueError("YM_ACCOUNT_ID mapping campaign_id must be positive numeric")
            if not _ACCOUNT_ID_RE.fullmatch(aid):
                raise ValueError(f"Invalid YM_ACCOUNT_ID value: {aid!r}")
            explicit[cid] = aid
        return "", explicit
    if ":" in raw:
        left, right = (item.strip() for item in raw.split(":", 1))
        if left.isascii() and left.isdigit() and int(left) > 0 and left in set(campaign_ids):
            if not _ACCOUNT_ID_RE.fullmatch(right):
                raise ValueError(f"Invalid YM_ACCOUNT_ID value: {right!r}")
            return "", {left: right}
    if not _ACCOUNT_ID_RE.fullmatch(raw):
        raise ValueError(f"Invalid YM_ACCOUNT_ID value: {raw!r}")
    return raw, {}


def build_ym_campaign_accounts(
    campaign_ids: Sequence[str],
    legacy_account_id: str = "",
    existing_map: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a stable campaign_id -> account_id mapping without collisions."""
    if not campaign_ids:
        return {}
    single_legacy, explicit = _parse_legacy_ym_account_spec(legacy_account_id, campaign_ids)
    existing_values = {v.strip() for v in existing_map.values()} if existing_map else set()
    allow_single_legacy = bool(
        single_legacy and not existing_map and single_legacy not in existing_values
    )
    result: dict[str, str] = {}
    used: set[str] = set()
    for idx, cid in enumerate(campaign_ids):
        if cid in explicit:
            aid = explicit[cid]
        elif existing_map and cid in existing_map:
            aid = existing_map[cid].strip()
        elif idx == 0 and allow_single_legacy and single_legacy not in used:
            aid = single_legacy
        else:
            aid = cid
        if not _ACCOUNT_ID_RE.fullmatch(aid):
            raise ValueError(f"Invalid account_id {aid!r} for campaign {cid}")
        if aid in used:
            raise ValueError(f"Duplicate account_id {aid!r} for YM campaigns")
        used.add(aid)
        result[cid] = aid
    return result


@dataclass(frozen=True)
class Connection:
    marketplace: str
    account_id: str
    organization_id: str
    source: str
    values: dict[str, str] = field(repr=False)
    revision: int = 0
    available: bool = True
    campaign_accounts: dict[str, str] = field(default_factory=dict)

    @property
    def campaign_ids(self) -> tuple[str, ...]:
        if not self.available or self.marketplace != "ym":
            return ()
        if self.campaign_accounts:
            return tuple(self.campaign_accounts.keys())
        try:
            return parse_ym_campaign_ids(self.values.get("YM_CAMPAIGN_ID"))
        except ValueError:
            return ()

    @property
    def account_ids(self) -> tuple[str, ...]:
        if not self.available:
            return ()
        if self.marketplace == "ym" and self.campaign_accounts:
            return tuple(dict.fromkeys(self.campaign_accounts.values()))
        return (self.account_id,) if self.account_id else ()

    def account_id_for(self, campaign_id: str) -> str:
        if self.marketplace != "ym":
            return self.account_id
        cid = campaign_id.strip()
        if cid in self.campaign_accounts:
            return self.campaign_accounts[cid]
        if cid in self.campaign_ids:
            return cid
        raise KeyError(f"Unknown YM campaign_id: {campaign_id}")

    def campaign_id_for(self, account_id: str) -> str:
        if self.marketplace != "ym":
            return ""
        aid = account_id.strip()
        for cid, mapped_aid in self.campaign_accounts.items():
            if mapped_aid == aid:
                return cid
        cids = self.campaign_ids
        if aid in cids:
            return aid
        if len(cids) == 1 and aid == self.account_id:
            return cids[0]
        raise KeyError(f"Unknown YM account_id: {account_id}")

    def value(self, key: str) -> str:
        if not self.available:
            return ""
        if key == ACCOUNT_KEYS[self.marketplace]:
            return self.account_id
        return self.values.get(key, "")

    def permits(self, account_id: str, organization_id: str | None = None) -> bool:
        return (
            self.available
            and account_id in self.account_ids
            and (organization_id is None or self.organization_id == organization_id)
        )


def _ym_raw_campaigns_from_env(env: Mapping[str, str | None]) -> str:
    return configured_credential(env.get("YM_CAMPAIGN_ID")) or configured_credential(
        env.get("YM_CAMPAIGN_IDS")
    )


def legacy_account(provider: str, env: Mapping[str, str | None]) -> str:
    if provider == "ym":
        raw_acc = (env.get("YM_ACCOUNT_ID") or "").strip()
        raw_cids = _ym_raw_campaigns_from_env(env)
        try:
            cids = parse_ym_campaign_ids(raw_cids)
            mapping = build_ym_campaign_accounts(cids, raw_acc)
            if mapping:
                return next(iter(mapping.values()))
        except ValueError:
            pass
        if raw_acc and ":" not in raw_acc and "," not in raw_acc and ";" not in raw_acc:
            return raw_acc
        return "default"
    return (env.get(ACCOUNT_KEYS[provider]) or "default").strip()


def legacy_connections(env: Mapping[str, str | None]) -> dict[str, Connection]:
    result: dict[str, Connection] = {}
    for provider, keys in FIELDS.items():
        values = {key: configured_credential(env.get(key)) for key in keys}
        campaign_accounts: dict[str, str] = {}
        available = True
        if provider == "ym":
            raw_cids = values["YM_CAMPAIGN_ID"] or configured_credential(env.get("YM_CAMPAIGN_IDS"))
            values["YM_CAMPAIGN_ID"] = raw_cids
            try:
                cids = parse_ym_campaign_ids(raw_cids)
                if cids:
                    values["YM_CAMPAIGN_ID"] = ",".join(cids)
                    campaign_accounts = build_ym_campaign_accounts(
                        cids, (env.get("YM_ACCOUNT_ID") or "").strip()
                    )
            except ValueError:
                available = False
        result[provider] = Connection(
            provider,
            legacy_account(provider, env),
            "",
            "env",
            values,
            available=available,
            campaign_accounts=campaign_accounts,
        )
    return result


def _master(master_key: str) -> str:
    if not master_key.strip():
        raise SecretBoxError("marketplace credential encryption key unavailable")
    return master_key + ":marketplace-credentials:v1"


def encode(connection: Connection, master_key: str) -> str:
    payload_dict: dict[str, Any] = {
        "marketplace": connection.marketplace,
        "account_id": connection.account_id,
        "organization_id": connection.organization_id,
        "revision": connection.revision,
        "values": connection.values,
    }
    if connection.campaign_accounts:
        payload_dict["campaign_accounts"] = connection.campaign_accounts
    return encrypt_secret(
        json.dumps(
            payload_dict,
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
        raw_ca = data.get("campaign_accounts")
        if raw_ca is not None:
            if not isinstance(raw_ca, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in raw_ca.items()
            ):
                raise ValueError("invalid campaign_accounts binding")
            if provider == "ym":
                expected_cids = set(parse_ym_campaign_ids(values.get("YM_CAMPAIGN_ID")))
                if set(raw_ca.keys()) != expected_cids:
                    raise ValueError("invalid campaign_accounts keys")
                if not all(_ACCOUNT_ID_RE.fullmatch(v) for v in raw_ca.values()):
                    raise ValueError("invalid campaign_accounts values")
                if len(set(raw_ca.values())) != len(raw_ca):
                    raise ValueError("duplicate campaign_accounts values")
                if raw_ca and account_id not in raw_ca.values():
                    raise ValueError("account_id missing from campaign_accounts")
            elif raw_ca:
                raise ValueError("unexpected campaign_accounts for non-ym provider")
            campaign_accounts = dict(raw_ca)
        elif provider == "ym":
            try:
                cids = parse_ym_campaign_ids(values.get("YM_CAMPAIGN_ID"))
            except ValueError:
                cids = ()
            campaign_accounts = (
                build_ym_campaign_accounts(cids, legacy_account_id=account_id) if cids else {}
            )
        else:
            campaign_accounts = {}
    except (KeyError, TypeError, ValueError) as exc:
        raise SecretBoxError("invalid marketplace credential record") from exc
    return Connection(
        provider, account_id, org, "managed", values, revision, campaign_accounts=campaign_accounts
    )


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
        if provider == "ym" and connection.account_ids:
            found_owners = {owners.get((provider, aid), "") for aid in connection.account_ids}
            non_empty = {o for o in found_owners if o}
            if len(non_empty) > 1:
                result[provider] = Connection(
                    provider,
                    connection.account_id,
                    "",
                    "env",
                    {},
                    available=False,
                )
                continue
            owner = next(iter(non_empty), "")
        else:
            owner = owners.get((provider, connection.account_id), "")
        result[provider] = Connection(
            provider,
            connection.account_id,
            owner,
            "env",
            connection.values,
            available=connection.available,
            campaign_accounts=connection.campaign_accounts,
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
        required_accounts = connection.account_ids or (account,)
        if any(owners.get((provider, aid)) != org for aid in required_accounts):
            # Fail closed if the platform operator has moved/deleted any account.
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
        biz = values.get("YM_BUSINESS_ID", "")
        if biz and (not biz.isascii() or not biz.isdigit() or int(biz) <= 0):
            issues.append("YM_BUSINESS_ID must be a positive numeric identifier")
        raw_cids = values.get("YM_CAMPAIGN_ID", "")
        parsed_cids: tuple[str, ...] = ()
        if raw_cids:
            try:
                parsed_cids = parse_ym_campaign_ids(raw_cids)
            except ValueError as exc:
                issues.append(str(exc))
        if any(values.get(key) for key in ("YM_API_KEY_PRICING", "YM_API_KEY_REVIEWS")) and (
            not biz or not parsed_cids
        ):
            issues.append("Yandex business and campaign identifiers are required")
    return issues


def ensure_ym_account_registered(
    ch: Any,
    account_id: str,
    organization_id: str = "default",
    title: str = "",
    placement_type: str = "",
) -> bool:
    """Ensure a configured Yandex Market account exists in dim_account."""
    aid = account_id.strip()
    if not aid or aid == "default":
        return False
    model = placement_type.strip()
    rows = ch.query(
        "SELECT title, organization_id, created_at FROM dim_account FINAL"
        " WHERE marketplace = 'ym' AND account_id = {aid:String}",
        parameters={"aid": aid},
    ).result_rows
    if rows:
        existing_title = str(rows[0][0] or "").strip()
        existing_org = str(rows[0][1] or organization_id)
        raw_created = rows[0][2]
        if isinstance(raw_created, datetime):
            created_at = (
                raw_created.astimezone(UTC).replace(tzinfo=None)
                if raw_created.tzinfo is not None
                else raw_created
            )
        else:
            created_at = datetime.now(UTC).replace(tzinfo=None)
        if model and existing_title in ("", "Яндекс Маркет", f"Яндекс Маркет ({aid})"):
            enriched_title = title.strip() or f"Яндекс Маркет {model} ({aid})"
            if enriched_title != existing_title:
                next_ts = max(
                    datetime.now(UTC).replace(tzinfo=None),
                    created_at + timedelta(seconds=1),
                )
                ch.command(
                    "INSERT INTO dim_account"
                    " (account_id, marketplace, organization_id, title, created_at)"
                    " VALUES ({aid:String}, 'ym', {oid:String}, {title:String}, {ts:DateTime})",
                    parameters={
                        "aid": aid,
                        "oid": existing_org,
                        "title": enriched_title,
                        "ts": next_ts,
                    },
                )
                return True
        return False
    resolved_title = title.strip() or (
        f"Яндекс Маркет {model} ({aid})" if model else f"Яндекс Маркет ({aid})"
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    ch.command(
        "INSERT INTO dim_account (account_id, marketplace, organization_id, title, created_at)"
        " VALUES ({aid:String}, 'ym', {oid:String}, {title:String}, {ts:DateTime})",
        parameters={"aid": aid, "oid": organization_id, "title": resolved_title, "ts": now},
    )
    return True
