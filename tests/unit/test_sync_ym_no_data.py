import pytest
from app.core.config import Settings
from app.services.sync_service import YM_DATASETS, SyncService
from test_sync_service import _FakeCh


@pytest.mark.parametrize("dataset", ["finance", "marketplace_services", "ads", "funnel"])
@pytest.mark.parametrize("kind,label", [("warning", "Предупреждение"), ("no_data", "Нет данных")])
def test_ym_notice(dataset, kind, label):
    day = "2026-11-10"
    message = label + ": тест " + day
    task = YM_DATASETS[dataset]["task"]
    rows = [(task, "r1", "success", day, day, 0, message, "{}")]
    ch = _FakeCh(task_rows=rows, has_sales=True, has_fin=False)
    status = SyncService(ch, Settings(), "default").status("ym")
    ds = next(d for d in status["datasets"] if d["dataset"] == dataset)
    assert ds["status"] == "completed"
    assert ds["notice_kind"] == kind
    assert ds["notice_message"] == message
    assert ds["status_label"] == label
    assert not ds["error_message"]
