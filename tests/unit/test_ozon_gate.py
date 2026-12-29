"""Integration tests. Redis has no TCP port, external data, or persistence."""

import multiprocessing
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import redis

from common.ozon_gate import Gate

RULE = {"seller": (100, 60000, 0, 1)}


@pytest.fixture(scope="module")
def socket_path(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    path = tmp_path_factory.mktemp("ozon")
    sock = str(path / "r.sock")
    with subprocess.Popen(
        [
            "redis-server",
            "--port",
            "0",
            "--unixsocket",
            sock,
            "--unixsocketperm",
            "700",
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            str(path),
        ],
        stdout=subprocess.DEVNULL,
    ) as server:
        try:
            for _ in range(200):
                if Path(sock).exists():
                    break
                time.sleep(0.01)
            assert Path(sock).exists()
            yield sock
        finally:
            server.terminate()
            server.wait(timeout=5)


@pytest.fixture
def gate(socket_path: str) -> Gate:
    return Gate(redis.Redis(unix_socket_path=socket_path), uuid4().hex)


def _race(sock: str, barrier: Any, out: Any) -> None:
    gate = Gate(redis.Redis(unix_socket_path=sock))
    barrier.wait(timeout=10)
    out.put(gate.acquire("a", {"seller": (10, 6000, 0, 2)}, "same", "scheduled"))


def test_atomic_across_processes(socket_path: str) -> None:
    ctx = multiprocessing.get_context("spawn")
    barrier, out = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=_race, args=(socket_path, barrier, out)) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(15)
        assert w.exitcode == 0
    results = [out.get(timeout=2) for _ in workers]
    assert sorted(r[2] for r in results) == ["", "duplicate"]
    assert sum(bool(r[0]) for r in results) == 1


def test_all_or_none(gate: Gate) -> None:
    a, b = {"a": (1, 60000, 0, 1)}, {"b": (1, 30000, 0, 1)}
    token, _, _ = gate.acquire("s", a, "first", "manual")
    assert gate.release("s", token)
    denied, wait, reason = gate.acquire("s", b | a, "next", "manual")
    assert not denied and 55000 < wait <= 60000 and reason == "window"
    assert gate.acquire("s", b, "next", "manual")[0]
    assert gate.acquire("other", a, "first", "manual")[0]


def test_fair(gate: Gate) -> None:
    winners = []
    for turn in range(20):
        active = []
        for priority in ("manual", "scheduled", "history"):
            token, _, _ = gate.acquire("s", RULE, f"{turn}-{priority}", priority)
            if token:
                active.append(token)
                winners.append(priority)
        assert len(active) == 1
        assert gate.release("s", active[0])
    assert Counter(winners) == {"manual": 15, "scheduled": 4, "history": 1}
    assert all(winners[i] == "scheduled" for i in range(4, 20, 5))
    for i in range(25):
        t, _, _ = gate.acquire("lone", RULE, str(i), "history")
        assert t and gate.release("lone", t)


def test_stale_owner(gate: Gate) -> None:
    t, _, _ = gate.acquire("s", RULE, "u", "scheduled", lease_ms=80)
    assert gate.acquire("s", RULE, "other", "scheduled")[2] == "concurrency"
    time.sleep(0.10)
    new, _, _ = gate.acquire("s", RULE, "u", "scheduled")
    assert new and new != t
    assert not gate.release("s", t)
    assert not gate.release("another", new)
    assert not gate.acquire("s", RULE, "u", "manual")[0]
    assert gate.release("s", new)


def test_pause_and_interval(gate: Gate) -> None:
    assert gate.cooldown("s", "seller", 120000) == 120000
    assert gate.cooldown("s", "seller", 100) > 110000
    token, wait, reason = gate.acquire("s", RULE, "u", "manual")
    assert not token and wait > 110000 and reason == "cooldown"
    independent = {"ads": (10, 20000, 15000, 1)}
    token, _, _ = gate.acquire("s", independent, "other", "manual")
    assert token and gate.release("s", token)
    assert gate.acquire("s", independent, "next", "manual")[2] == "interval"


def test_no_fail_open(tmp_path: Path) -> None:
    with pytest.raises(redis.ConnectionError):
        Gate(redis.Redis(unix_socket_path=str(tmp_path / "missing"))).acquire(
            "s", RULE, "u", "manual"
        )


def test_unready_manual_does_not_block_sibling(gate: Gate) -> None:
    gate.cooldown("s", "blocked", 60000)
    blocked = RULE | {"blocked": (1, 1000, 0, 1)}
    assert gate.acquire("s", blocked, "first", "manual")[2] == "cooldown"
    assert gate.acquire("s", RULE, "second", "history")[0]


def test_long_gap_survives_repeated_checks(gate: Gate) -> None:
    rules = {"poll": (1, 5, 60000, 1)}
    token, _, _ = gate.acquire("s", rules, "u", "manual")
    assert gate.release("s", token)
    time.sleep(0.01)
    for _ in range(2):
        assert gate.acquire("s", rules, "u", "manual")[2] == "interval"


def test_owner_scoped_modes(monkeypatch):
    from common.ozon_policy import mode, owner_key

    monkeypatch.setenv("OZON_QUOTA_STOCKS", "enforce")
    monkeypatch.setenv("OZON_QUOTA_OWNER_KEYS", owner_key("pilot"))
    assert mode("stocks", "pilot") == "enforce"
    assert mode("stocks", "other") == "legacy"
    assert mode("stocks", scope=owner_key("pilot")) == "enforce"
    assert mode("stocks") == "legacy"


def test_performance_report_quotas(socket_path):
    import common.ozon_report_quota as quota

    r = redis.Redis(unix_socket_path=socket_path)
    org = uuid4().hex
    token, _, _ = quota.reserve(r, "account-a", org, 10, 10)
    assert token
    assert quota.reserve(r, "account-a", org, 1, 10)[2] == "report_busy"
    quota.bind(r, "account-a", "uuid", token)
    quota.release(r, "account-a", org, "uuid")
    assert quota.reserve(r, "account-a", org, 10, 10)[0]
    for i in range(4):
        assert quota.reserve(r, "other-" + str(i), org, 1, 10)[0]
    assert quota.reserve(r, "sixth", org, 1, 10)[2] == "report_busy"


def test_performance_daily_campaign_quota(socket_path):
    import common.ozon_report_quota as quota

    r = redis.Redis(unix_socket_path=socket_path)
    org = uuid4().hex
    for i in range(24):
        token, _, _ = quota.reserve(r, "account", org, 10, 1)
        assert token
        quota.bind(r, "account", str(i), token)
        quota.release(r, "account", org, str(i))
    assert quota.reserve(r, "account", org, 1, 1)[2] == "daily"


def test_performance_transport_releases_report_slot(socket_path, monkeypatch, tmp_path):
    import httpx

    from common import ozon_transport as transport
    from common.ozon_policy import lookup

    r = redis.Redis(unix_socket_path=socket_path)
    monkeypatch.setenv("OZON_QUOTA_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("OZON_PERFORMANCE_ORG_ID", uuid4().hex)
    monkeypatch.setenv("OZON_PERFORMANCE_ACTIVE_CAMPAIGNS", "10")
    instance = Gate(r, uuid4().hex)
    monkeypatch.setattr(transport, "gate", lambda: instance)

    class Client:
        base_url = "https://example.test"
        quota_owner = uuid4().hex

        def request(self, method, url, **kwargs):
            body = {"UUID": "test-uuid"} if method == "POST" else {"state": "OK"}
            return httpx.Response(
                200, json=body, request=httpx.Request(method, self.base_url + url)
            )

    c = Client()
    c._client = c
    create = lookup("performance", "POST", "/api/client/statistics/json")
    poll = lookup("performance", "GET", "/api/client/statistics/test-uuid")
    assert (
        transport.execute(
            c, create, "POST", "/api/client/statistics/json", {}, None, {"campaigns": ["1"]}
        )["UUID"]
        == "test-uuid"
    )
    assert (
        transport.execute(c, poll, "GET", "/api/client/statistics/test-uuid", {}, None, None)[
            "state"
        ]
        == "OK"
    )
    import common.ozon_report_quota as quota

    assert not r.zcard(
        quota.keys(c.quota_owner, __import__("os").environ["OZON_PERFORMANCE_ORG_ID"])[2]
    )


def test_stock_analytics_conservative_interval():
    from common.ozon_policy import lookup

    policy = lookup("seller", "POST", "/v1/analytics/stocks")
    assert policy.interval_ms == 60000


def test_stock_backoff():
    import httpx

    from common.ozon_transport import retry_delay

    throttled = httpx.Response(429)
    failure = httpx.Response(500)
    assert [retry_delay(throttled, i, stocks=True) for i in range(3)] == [120, 240, 480]
    assert [retry_delay(failure, i, stocks=True) for i in range(2)] == [15, 45]
    assert retry_delay(httpx.Response(429, headers={"Retry-After": "600"}), 0, stocks=True) == 600
