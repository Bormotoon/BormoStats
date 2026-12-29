"""Resolve managed credentials once per collector task, without modifying process env."""

from __future__ import annotations

import inspect
import os
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from typing import ParamSpec, TypeVar, cast

from app.utils.runtime import get_ch_client

from common.marketplace_credentials import (
    FIELD_PROVIDER,
    Connection,
    legacy_connections,
    load_connections,
)

P = ParamSpec("P")
R = TypeVar("R")
_CURRENT: ContextVar[dict[str, Connection] | None] = ContextVar(
    "marketplace_connections", default=None
)


def snapshot() -> dict[str, Connection]:
    return load_connections(get_ch_client(), os.environ, os.getenv("WEBHOOK_SECRET_KEY", ""))


def value(key: str, default: str = "") -> str:
    current = _CURRENT.get()
    if current is None:
        return os.getenv(key) or default
    provider = FIELD_PROVIDER[key]
    return current[provider].value(key)


def _connection(provider: str) -> Connection:
    current = _CURRENT.get()
    if current is not None:
        return current[provider]
    return legacy_connections(os.environ)[provider]


def account_id(provider: str, legacy: str) -> str:
    current = _CURRENT.get()
    return current[provider].account_id if current is not None else legacy


def primary_account_id(provider: str, fallback: str = "default") -> str:
    conn = _connection(provider)
    aids = conn.account_ids
    return aids[0] if aids else (conn.account_id or fallback)


def organization_id(provider: str, fallback: str = "default") -> str:
    conn = _connection(provider)
    return conn.organization_id or fallback


def campaign_ids(provider: str) -> tuple[str, ...]:
    return _connection(provider).campaign_ids


def account_ids(provider: str) -> tuple[str, ...]:
    return _connection(provider).account_ids


def campaign_id_for(provider: str, account: str) -> str:
    return _connection(provider).campaign_id_for(account)


def account_id_for(provider: str, campaign_id: str) -> str:
    return _connection(provider).account_id_for(campaign_id)


def ym_targets(
    account_id: str | None = None, campaign_id: str | None = None
) -> list[tuple[str, str]]:
    """Return [(campaign_id, account_id), ...] for YM, optionally filtered."""
    conn = _connection("ym")
    if not conn.available:
        return []
    targets = [(cid, conn.account_id_for(cid)) for cid in conn.campaign_ids]
    if account_id is not None and account_id != "":
        if not permits("ym", account_id):
            raise ValueError(f"YM account_id {account_id!r} is not permitted")
        targets = [(cid, aid) for cid, aid in targets if aid == account_id]
    if campaign_id is not None and campaign_id != "":
        targets = [(cid, aid) for cid, aid in targets if cid == campaign_id.strip()]
    return targets


def permits(provider: str, account: str, organization: str | None = None) -> bool:
    current = _CURRENT.get()
    if current is None:
        return True
    connection = current[provider]
    # Preserve the pre-existing legacy account behaviour when no UI-managed row exists.
    # When an owner is known, enforce it for both legacy and managed credentials.
    if connection.source == "env":
        return (
            connection.available
            and account in connection.account_ids
            and (
                not organization
                or not connection.organization_id
                or organization == connection.organization_id
            )
        )
    return connection.permits(account, organization)


def marketplace_task(provider: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Wrap all marketplace-facing task entrypoints, including direct CLI invocations.

    Nested collector calls inherit one snapshot. No fallback to env after DB errors.
    """

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        signature = inspect.signature(fn)

        @wraps(fn)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            existing = _CURRENT.get()
            current = existing if existing is not None else snapshot()
            token = _CURRENT.set(current)
            try:
                if provider:
                    connection = current[provider]
                    if not connection.available:
                        return cast(
                            R, {"status": "skipped", "reason": "marketplace account unavailable"}
                        )
                    bound = signature.bind(*args, **kwargs)
                    if "account_id" in signature.parameters:
                        param_default = signature.parameters["account_id"].default
                        if "account_id" not in bound.arguments:
                            if param_default is not None:
                                bound.arguments["account_id"] = connection.account_id
                        else:
                            arg_val = bound.arguments["account_id"]
                            if (
                                arg_val is not None
                                and arg_val != ""
                                and not permits(provider, str(arg_val))
                            ):
                                return cast(
                                    R,
                                    {
                                        "status": "skipped",
                                        "reason": "marketplace account mismatch",
                                    },
                                )
                        if provider == "ozon":
                            from app.utils.ozon_dispatch import dispatch

                            return cast(
                                R, dispatch(fn, dict(bound.arguments), connection, get_ch_client)
                            )
                        return fn(*bound.args, **bound.kwargs)
                return fn(*args, **kwargs)
            finally:
                _CURRENT.reset(token)

        return wrapped

    return decorate
