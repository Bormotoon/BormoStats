"""Unit tests for MARKETPLACE_ACTIONS_ENABLED kill-switch in repricer and pricing APIs."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from app.api.v1 import pricing, repricer
from app.core.auth import AuthContext, AuthMethod, Scope
from app.models.pricing import KeepPrices
from app.models.repricer import PriceRuleCreate, PriceRuleUpdate
from app.models.user import UserRole
from fastapi import HTTPException


def _admin_auth() -> AuthContext:
    return AuthContext(
        principal_id="u1",
        role=UserRole.admin,
        organization_id="org1",
        auth_method=AuthMethod.session,
        scopes=frozenset(Scope),
    )


def test_repricer_create_rule_forces_dry_run_when_actions_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = MagicMock()
    svc.create_rule.side_effect = lambda body: body
    monkeypatch.setattr(repricer, "_svc", lambda _ch, _auth: svc)

    settings = SimpleNamespace(marketplace_actions_enabled=False)
    body = PriceRuleCreate(
        marketplace="wb",
        account_id="acc1",
        product_id="sku1",
        min_price=100.0,
        max_price=200.0,
        dry_run=False,
    )

    result = repricer.create_rule(
        body=body,
        ch=MagicMock(),
        settings=settings,  # type: ignore[arg-type]
        auth=_admin_auth(),
    )

    assert result.dry_run is True
    svc.create_rule.assert_called_once()
    assert svc.create_rule.call_args.args[0].dry_run is True


def test_repricer_update_rule_rejects_live_mode_when_actions_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = MagicMock()
    svc.get_rule.return_value = SimpleNamespace(dry_run=True)
    monkeypatch.setattr(repricer, "_svc", lambda _ch, _auth: svc)

    settings = SimpleNamespace(marketplace_actions_enabled=False)

    with pytest.raises(HTTPException) as exc_info:
        repricer.update_rule(
            rule_id="r1",
            body=PriceRuleUpdate(dry_run=False),
            ch=MagicMock(),
            settings=settings,  # type: ignore[arg-type]
            auth=_admin_auth(),
        )

    assert exc_info.value.status_code == 409
    svc.update_rule.assert_not_called()


def test_repricer_update_rule_rejects_existing_live_rule_when_actions_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = MagicMock()
    svc.get_rule.return_value = SimpleNamespace(dry_run=False)
    monkeypatch.setattr(repricer, "_svc", lambda _ch, _auth: svc)

    settings = SimpleNamespace(marketplace_actions_enabled=False)

    with pytest.raises(HTTPException) as exc_info:
        repricer.update_rule(
            rule_id="r1",
            body=PriceRuleUpdate(min_price=150.0),
            ch=MagicMock(),
            settings=settings,  # type: ignore[arg-type]
            auth=_admin_auth(),
        )

    assert exc_info.value.status_code == 409
    svc.update_rule.assert_not_called()


def test_pricing_keep_prices_rejects_keep_true_when_actions_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = MagicMock()
    monkeypatch.setattr(pricing, "_svc", lambda _ch, _auth: svc)

    settings = SimpleNamespace(marketplace_actions_enabled=False)

    with pytest.raises(HTTPException) as exc_info:
        pricing.keep_prices(
            body=KeepPrices(marketplace="wb", keep=True),
            ch=MagicMock(),
            auth=_admin_auth(),
            settings=settings,  # type: ignore[arg-type]
        )

    assert exc_info.value.status_code == 409
    svc.keep_prices.assert_not_called()


def test_pricing_keep_prices_allows_keep_false_when_actions_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = MagicMock()
    svc.keep_prices.return_value = 3
    monkeypatch.setattr(pricing, "_svc", lambda _ch, _auth: svc)

    settings = SimpleNamespace(marketplace_actions_enabled=False)
    result = pricing.keep_prices(
        body=KeepPrices(marketplace="wb", keep=False),
        ch=MagicMock(),
        auth=_admin_auth(),
        settings=settings,  # type: ignore[arg-type]
    )

    assert result.marketplace_actions_enabled is False
    svc.keep_prices.assert_called_once_with("wb", False)
