"""Unit worker tests use synthetic credentials and never touch a real warehouse."""

from __future__ import annotations

import os

import pytest
from app.utils import marketplace_credentials as credentials

from common.marketplace_credentials import legacy_connections


@pytest.fixture(autouse=True)
def synthetic_marketplace_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    def snapshot():
        # Existing tests exercise the legacy collector path with fake clients.
        from app.tasks import ym_collect

        env = {
            **os.environ,
            "YM_BUSINESS_ID": ym_collect.YM_BUSINESS_ID,
            "YM_CAMPAIGN_ID": ym_collect.YM_CAMPAIGN_ID,
            "YM_ACCOUNT_ID": ym_collect.YM_ACCOUNT_ID,
        }
        return legacy_connections(env)

    monkeypatch.setattr(credentials, "snapshot", snapshot)
