from __future__ import annotations

from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock

import pytest
from app.api.v1 import login
from app.core.config import get_settings
from app.db.ch import utc_now
from app.services.session_service import SessionService
from fastapi import HTTPException

from tests.fakes import FakeClickHouse


def test_setup_can_only_create_first_user(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = FakeClickHouse().on("SELECT count() FROM dim_user FINAL", [{"count": 0}])
    assert login.setup_status(ch) == {"required": True}
    users = Mock()
    users.create_user.return_value.user_id = "synthetic-owner"
    sessions = Mock()
    monkeypatch.setattr(login, "UserService", lambda _: users)
    monkeypatch.setattr(login, "SessionService", lambda _: sessions)
    monkeypatch.setattr(login, "_password_mutation", lambda _: nullcontext())
    body = login.FirstOwnerRequest(
        name="Owner", email="owner@example.test", password="demo-password-123"
    )
    assert login.setup_owner(body, ch, get_settings()) == {"created": True}
    sessions.set_password.assert_called_once_with("synthetic-owner", body.password)
    existing = FakeClickHouse().on("SELECT count() FROM dim_user FINAL", [{"count": 1}])
    assert login.setup_status(existing) == {"required": False}
    with pytest.raises(HTTPException) as exc:
        login.setup_owner(body, existing, get_settings())
    assert exc.value.status_code == 409
    assert users.create_user.call_count == 1


def test_old_generation_cannot_authenticate() -> None:
    ch = FakeClickHouse().on(
        "INNER JOIN (SELECT user_id, credential_generation",
        [
            {
                "user_id": "owner",
                "hash": "unused",
                "expires": utc_now() + timedelta(days=1),
                "revoked": None,
                "issued_generation": 1,
                "current_generation": 2,
            },
        ],
    )
    assert not SessionService(ch).is_current("bss_abc_demo")


def test_recovery_replaces_password_and_revokes_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    ch = FakeClickHouse().on("SELECT user_id FROM dim_user FINAL", [{"user_id": "owner"}])
    sessions = Mock()
    monkeypatch.setattr(login, "SessionService", lambda _: sessions)
    monkeypatch.setattr(login, "_password_mutation", lambda _: nullcontext())
    body = login.RecoveryRequest(email="owner@example.test", password="replacement-password")
    assert login.recover_password(body, ch, get_settings()) == {"changed": True}
    sessions.set_password.assert_called_once_with("owner", body.password)
    sessions.revoke_all_for_user.assert_called_once_with("owner")
