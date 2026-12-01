"""Resolve managed credentials once per collector task, without modifying process env."""

from __future__ import annotations

import inspect
import os
from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
from typing import ParamSpec, TypeVar, cast

from app.utils.runtime import get_ch_client

from common.marketplace_credentials import FIELD_PROVIDER, Connection, load_connections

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


def account_id(provider: str, legacy: str) -> str:
    current = _CURRENT.get()
    return current[provider].account_id if current is not None else legacy


def permits(provider: str, account: str, organization: str | None = None) -> bool:
    current = _CURRENT.get()
    if current is None:
        return True
    connection = current[provider]
    # Preserve the pre-existing legacy account behaviour when no UI-managed row exists.
    # When an owner is known, enforce it for both legacy and managed credentials.
    if connection.source == "env":
        return account == connection.account_id and (
            not organization
            or not connection.organization_id
            or organization == connection.organization_id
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
                        if "account_id" not in bound.arguments:
                            bound.arguments["account_id"] = connection.account_id
                        elif not permits(provider, str(bound.arguments["account_id"])):
                            return cast(
                                R, {"status": "skipped", "reason": "marketplace account mismatch"}
                            )
                        return fn(*bound.args, **bound.kwargs)
                return fn(*args, **kwargs)
            finally:
                _CURRENT.reset(token)

        return wrapped

    return decorate
