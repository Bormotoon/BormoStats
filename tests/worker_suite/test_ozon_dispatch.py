from types import SimpleNamespace

import httpx
import pytest
from app.utils import ozon_dispatch as dispatch

from collectors.ozon.client import OzonApiClient
from common import ozon_jobs as j
from common import ozon_transport as t


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("OZON_QUOTA_DB", str(tmp_path / "quota.db"))
    monkeypatch.setenv("OZON_QUOTA_STOCKS", "enforce")
    monkeypatch.setattr(
        t,
        "gate",
        lambda: SimpleNamespace(
            acquire=lambda *a, **kw: ("ok", 0, ""),
            release=lambda *a: True,
            cooldown=lambda *a: None,
        ),
    )


def enqueue(request, priority="scheduled", org="a"):
    return j.enqueue(
        org, "default", "scope", "tasks.ozon_collect.ozon_stocks_snapshot", {}, priority, request
    )


def test_merge():
    jid = enqueue("x")
    assert enqueue("y", "manual") == jid
    assert enqueue("z", org="b") != jid
    job = j.claim(jid)
    assert job["priority"] == "manual" and not j.claim(jid)
    assert j.status_for("other", "default") == {}
    j.finish(job, "waiting_quota", "pending", 60)
    assert jid not in j.due_jobs()


def test_lease(monkeypatch):
    jid = enqueue("x")
    old = j.claim(jid)
    with j.transaction() as db:
        db.execute("UPDATE jobs SET lease=0,first=?,done=1", (j.time.time() - 3600,))
    new = j.claim(jid)
    assert new["done"] == 0 and new["version"] > old["version"]
    with pytest.raises(RuntimeError):
        j.finish(old, "success")


def test_retry(monkeypatch):
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs["url"])
        return httpx.Response(
            429,
            headers={"Retry-After": "120"},
            request=httpx.Request("POST", "https://example.test/"),
        )

    with OzonApiClient("client", "key") as c:
        monkeypatch.setattr(c.http._client, "request", invoke)
        result = dispatch.perform(j.claim(enqueue("a")), lambda: c.fbo_stocks([5]))
        assert result["status"] == "waiting_quota"
        assert len(calls) == 1
        assert j.status_for("a", "default")["stocks"]["reason_code"] == "http_429"


def test_resume_cache_and_publish(monkeypatch):
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs["url"])
        return httpx.Response(
            200,
            json={"items": [{"sku": 1}]},
            request=httpx.Request("POST", "https://example.test/"),
        )

    with OzonApiClient("client", "key") as c:
        monkeypatch.setattr(c.http._client, "request", invoke)
        jid = enqueue("a")
        with j.context(j.claim(jid)):
            assert c.fbo_stocks([1]) == c.fbo_stocks([1])
        assert len(calls) == 1
        with j.transaction() as db:
            db.execute("UPDATE jobs SET lease=0")
        published = []
        app = SimpleNamespace(send_task=lambda *a, **kw: published.append(kw))
        dispatch.recover(app)
        dispatch.recover(app)
        assert len(published) == 1
        assert j.claim(jid)


def test_rebuild_redelivery():
    jid = enqueue("x")
    result = dispatch.perform(j.claim(jid), lambda: {"status": "success"})
    assert result["status"] == "success"
    assert j.status_for("a", "default")["stocks"]["reason_code"] == "rebuild_pending"
    assert j.claim(jid) is None
    rebuild = j.claim(jid, rebuilding=True)
    assert rebuild and not j.claim(jid, rebuilding=True)
    j.finish(rebuild, "success")
    assert not j.due_jobs()


def test_no_repeat_on_write_timeout(monkeypatch):
    from collectors.common.http_client import JsonHttpClient

    monkeypatch.setenv("OZON_QUOTA_WRITES", "enforce")
    monkeypatch.setenv("MARKETPLACE_ACTIONS_ENABLED", "true")
    calls = []

    def invoke(**kwargs):
        calls.append(kwargs["url"])
        raise httpx.ReadTimeout("timeout")

    with JsonHttpClient("https://example.test", marketplace="ozon") as client:
        monkeypatch.setattr(client._client, "request", invoke)
        with pytest.raises(RuntimeError, match="outcome_unknown"):
            client.post("/v2/products/stocks", headers={"Client-Id": "fake"}, json={})
    assert len(calls) == 1


def test_outage(monkeypatch):
    from redis import RedisError

    def fail():
        raise RedisError()

    monkeypatch.setattr(t, "gate", fail)
    with OzonApiClient("client", "key") as c:
        monkeypatch.setattr(c.http._client, "request", lambda **kw: pytest.fail("network"))
        result = dispatch.perform(j.claim(enqueue("a")), lambda: c.fbo_stocks([5]))
    assert result["reason"] == "redis_unavailable"


def test_rebuild_preserves_expired_snapshot():
    jid = enqueue("rebuild")
    job = j.claim(jid)
    j.finish(job, "queued", "rebuild_pending", 1)
    with j.transaction() as db:
        db.execute("UPDATE jobs SET first=?,due=0,done=3 WHERE id=?", (j.time.time() - 7200, jid))
    rebuild = j.claim(jid, rebuilding=True)
    assert rebuild["done"] == 3 and rebuild["reason"] == "rebuild_pending"
