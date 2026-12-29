"""Broker redelivery and recovery with a private in-memory Celery broker."""

from threading import Event

from app.utils.ozon_dispatch import recover
from celery import Celery
from celery.contrib.testing.worker import start_worker

from common import ozon_jobs as jobs


def test_recover_delivers_once(monkeypatch, tmp_path):
    monkeypatch.setenv("OZON_QUOTA_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("OZON_QUOTA_STOCKS", "enforce")
    monkeypatch.delenv("OZON_QUOTA_OWNER_KEYS", raising=False)
    app = Celery("quota-test", broker="memory://", backend="cache+memory://")
    app.conf.update(
        task_default_queue="quota-test", broker_transport_options={"polling_interval": 0.1}
    )
    delivered = Event()
    name = "quota_test.ozon_stocks_snapshot"

    @app.task(name=name, bind=True, shared=False, lazy=False)
    def resume(self, account_id):
        jid = self.request.headers["ozon_resume"]
        job = jobs.claim(jid)
        if job:
            jobs.finish(job, "success")
            delivered.set()

    jobs.enqueue("org", "acc", "scope", name, {"account_id": "acc"}, "scheduled", "request")
    try:
        with start_worker(app, pool="solo", perform_ping_check=False, shutdown_timeout=10):
            recover(app)
            recover(app)
            assert delivered.wait(10)
        assert not jobs.due_jobs()
        assert jobs.status_for("org", "acc")["stocks"]["status"] == "success"
    finally:
        app.close()
