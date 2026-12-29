import json
import sys

import pytest

from scripts.ozon_shadow import Observer, observe, private_gate


def test_observer(tmp_path):
    with private_gate() as gate:
        observer = Observer(gate)
        line = 'HTTP Request: POST https://api-seller.ozon.ru/v1/analytics/stocks "HTTP/1.1 200 OK"'
        assert observer.record(line)
        assert observer.record(line.replace("200 OK", "429 Too Many Requests"))
        assert observer.record(line)
        assert observer.record(
            "HTTP Request: GET https://api-performance.ozon.ru/"
            'api/client/statistics/not_an_id?foo=secret "HTTP/2 500"'
        )
        assert observer.record(
            'HTTP Request: GET https://api-seller.ozon.ru/other-secret "HTTP/1.1 400"'
        )
        assert not observer.record(line.replace("ozon.ru/", "ozon.ru.invalid/"))
        out = tmp_path / "shadow.json"
        observer.save(out)
        s = out.read_text()
        assert "secret" not in s and "not_an_id" not in s and "https" not in s
        assert out.stat().st_mode & 0o777 == 0o600
        data = json.loads(s)
        assert data["attempts"] == 5
        assert data["unknown"] == 1
        assert data["would_wait"] == 2
        assert data["status_codes"] == {"200": 2, "429": 1, "500": 1, "400": 1}
        assert data["operations"]["seller/stocks/POST:/v1/analytics/stocks"]["wait_cooldown"] == 1


def test_independent_lifetime(tmp_path):
    out = tmp_path / "experiment.json"
    observe(out, 0.15, [sys.executable, "-c", "import time; time.sleep(2)"])
    assert json.loads(out.read_text())["state"] == "finished"
    with pytest.raises(FileExistsError):
        observe(out, 1, [])


def test_closed_stream(tmp_path):
    out = tmp_path / "experiment.json"
    with pytest.raises(RuntimeError, match="input closed"):
        observe(out, 10, [sys.executable, "-c", "pass"])
    assert json.loads(out.read_text())["state"] == "interrupted"
