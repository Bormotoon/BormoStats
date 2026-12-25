"""YM finance POST scheduling. No external API or broker required."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from app.tasks import ym_collect as ym


class RedisStub:
    def __init__(self):
        self.data = {}

    def eval(self, script, n, key, *args):
        current = self.data.get(key, 0)
        if len(args) == 2:
            self.data[key] = max(current, args[0])
            return self.data[key]
        now, interval, _ = args
        if current > now:
            return [0, current]
        self.data[key] = now + interval
        return [1, self.data[key]]

    def set(self, key, value, **kwargs):
        if kwargs.get("nx") and key in self.data:
            return False
        self.data[key] = value
        return True


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setenv("YM_FINANCE_QUOTA", "1")
    monkeypatch.setenv("YM_TARIFF_TIER", "base")
    monkeypatch.setattr(ym.credentials, "organization_id", lambda provider: "test")
    monkeypatch.setattr(ym, "_business_id", lambda: "42")
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr(ym, "_utc_now", lambda: now[0])
    return now


@pytest.mark.parametrize(("tier", "gap"), [("base", 120), ("medium", 60)])
def test_netting_and_two_months_share_generation_slots(clock, monkeypatch, tier, gap):
    monkeypatch.setenv("YM_TARIFF_TIER", tier)
    redis = RedisStub()
    sent = Mock()
    monkeypatch.setattr(ym.celery_app, "send_task", sent)
    monkeypatch.setattr(ym, "log_task_run", Mock())
    with ym._finance_slot(redis, "united-netting", "42"):
        pass
    with ym._finance_slot(redis, "united-marketplace-services", "42"):
        pass
    with ym._finance_slot(redis, "united-netting", "43"):
        pass
    for month in (10, 11):
        with (
            pytest.raises(ym._FinanceQuotaWaitError) as err,
            ym._finance_slot(redis, "united-netting", "42"),
        ):
            pytest.fail("No slot for another POST")
        res = ym._handle_ym_rate_limit(
            None,
            redis,
            exc=err.value,
            task_name="tasks.ym_collect.ym_netting_bonuses_month",
            run_id=str(month),
            started=clock[0],
            source="ym_netting_bonuses",
            account_id="a",
            total_inserted=0,
            completed_from=None,
            completed_to=None,
            requested_from=None,
            requested_to=None,
            retry_kwargs={"year": 2025, "month": month},
        )
        assert res["retry_attempts"] == 0 and res["reason"] == "quota_wait"
    assert [c.kwargs["kwargs"]["month"] for c in sent.call_args_list] == [10, 11]
    assert all(c.kwargs["countdown"] == gap for c in sent.call_args_list)
    assert not any(key.startswith("ratelimit:attempts") for key in redis.data)
    clock[0] += timedelta(seconds=gap)
    with ym._finance_slot(redis, "united-netting", "42"):
        pass


@pytest.mark.parametrize(("delay", "expected"), [(75, 120), (180, 180)])
def test_shared_cooldown(clock, delay, expected):
    redis = RedisStub()
    with (
        pytest.raises(ym.YmRateLimitError) as http,
        ym._finance_slot(redis, "united-marketplace-services", "42"),
    ):
        raise ym.YmRateLimitError("420", retry_after_seconds=delay)
    assert http.value.retry_after_seconds == expected
    with (
        pytest.raises(ym._FinanceQuotaWaitError) as blocked,
        ym._finance_slot(redis, "united-marketplace-services", "42"),
    ):
        pytest.fail("No POST during shared cooldown")
    assert blocked.value.retry_after_seconds == expected


def test_atomic_reservation_required_only_for_opted_in_methods(clock, monkeypatch):
    with pytest.raises(RuntimeError, match="Redis"), ym._finance_slot(None, "united-netting", "42"):
        pytest.fail("Fail closed")
    with ym._finance_slot(None, "shows-sales", "42"):
        pass
    monkeypatch.delenv("YM_FINANCE_QUOTA")
    with ym._finance_slot(None, "united-netting", "42"):
        pass
