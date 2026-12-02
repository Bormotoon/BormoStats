"""Unit tests for Redis lock TTL and LockError handling in login and organizations APIs."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from app.api.v1 import login, organizations
from app.models.organization import ShopAccountCreate
from fastapi import HTTPException
from redis.exceptions import LockError


def _fake_redis_factory(lock_mock: MagicMock) -> tuple[MagicMock, list[tuple[tuple, dict]]]:
    calls: list[tuple[tuple, dict]] = []

    class _FakeRedis:
        def __enter__(self) -> _FakeRedis:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def lock(self, *args: object, **kwargs: object) -> MagicMock:
            calls.append((args, kwargs))
            return lock_mock

    return MagicMock(return_value=_FakeRedis()), calls


def test_password_mutation_sets_timeout_and_handles_lock_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = MagicMock()
    lock.acquire.return_value = True
    lock.release.side_effect = LockError("lost")
    redis_from_url, calls = _fake_redis_factory(lock)
    monkeypatch.setattr(login.Redis, "from_url", redis_from_url)

    settings = SimpleNamespace(authenticated_redis_url="redis://localhost:6379/0")
    with (
        pytest.raises(HTTPException) as exc_info,
        login._password_mutation(settings),  # type: ignore[arg-type]
    ):
        pass

    assert exc_info.value.status_code == 503
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == 30
    assert calls[0][1]["blocking"] is False


def test_create_shop_account_sets_timeout_and_ignores_release_lock_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = MagicMock()
    lock.acquire.return_value = True
    lock.release.side_effect = LockError("connection lost")
    redis_from_url, calls = _fake_redis_factory(lock)
    monkeypatch.setattr(organizations.Redis, "from_url", redis_from_url)

    ch = MagicMock()
    ch.query.return_value = SimpleNamespace(result_rows=[])
    expected_account = SimpleNamespace(account_id="acc1", marketplace="wb")
    svc = MagicMock()
    svc.create_shop_account.return_value = expected_account
    monkeypatch.setattr(organizations, "_svc", lambda _ch: svc)

    body = ShopAccountCreate(account_id="acc1", marketplace="wb", title="WB Main")
    settings = SimpleNamespace(authenticated_redis_url="redis://localhost:6379/0")

    result = organizations.create_shop_account(
        org_id="org1",
        body=body,
        ch=ch,
        cache=None,
        settings=settings,  # type: ignore[arg-type]
    )

    assert result is expected_account
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == 30
    assert calls[0][1]["blocking"] is False
    lock.release.assert_called_once()


def test_create_shop_account_does_not_mask_inner_exception_on_lock_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock = MagicMock()
    lock.acquire.return_value = True
    lock.release.side_effect = LockError("redis down")
    redis_from_url, _ = _fake_redis_factory(lock)
    monkeypatch.setattr(organizations.Redis, "from_url", redis_from_url)

    ch = MagicMock()
    ch.query.return_value = SimpleNamespace(result_rows=[("other_org",)])
    body = ShopAccountCreate(account_id="acc1", marketplace="wb", title="WB Main")
    settings = SimpleNamespace(authenticated_redis_url="redis://localhost:6379/0")

    with pytest.raises(HTTPException) as exc_info:
        organizations.create_shop_account(
            org_id="org1",
            body=body,
            ch=ch,
            cache=None,
            settings=settings,  # type: ignore[arg-type]
        )

    assert exc_info.value.status_code == 409
