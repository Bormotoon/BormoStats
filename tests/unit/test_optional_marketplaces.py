"""Marketplace integration checks do not require any seller credentials."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from common.env_validation import (
    MARKETPLACE_CREDENTIAL_KEYS,
    collect_bootstrap_issues,
    collect_worker_startup_issues,
)
from scripts import check_tokens

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def infrastructure(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    env = {
        "APP_ENV": "prod",
        "CH_USER": "analytics_app",
        "CH_PASSWORD": "synthetic-database-password",
        "BOOTSTRAP_CH_ADMIN_USER": "bootstrap_admin",
        "BOOTSTRAP_CH_ADMIN_PASSWORD": "synthetic-bootstrap-password",
        "REDIS_PASSWORD": "synthetic-redis-password",
        "ADMIN_API_KEY": "synthetic-admin-key",
        "WEBHOOK_SECRET_KEY": "synthetic-webhook-key",
        "PUBLIC_READ_API": "false",
        "WEBHOOK_ALLOW_PRIVATE_TARGETS": "false",
        "CH_RO_USER": "",
        "CH_RO_PASSWORD": "",
        "YM_STOCK_MODE": "grouped",
    }
    for key in MARKETPLACE_CREDENTIAL_KEYS:
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key + "_FILE", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("WB_TOKEN_CREATED_AT", raising=False)
    monkeypatch.setattr(check_tokens, "load_file_secrets", lambda: [])
    return env


@pytest.mark.parametrize("environment", ["dev", "stage", "prod"])
def test_init_env_generates_valid_empty_install(tmp_path: Path, environment: str) -> None:
    target = tmp_path / ".env"
    result = subprocess.run(
        [sys.executable, "scripts/init_env.py", "--env", environment, "--output", str(target)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    from scripts.init_env import parse_env

    env = parse_env(target.read_text())
    assert all(not env.get(key) for key in MARKETPLACE_CREDENTIAL_KEYS)
    assert not collect_bootstrap_issues(env)
    assert not collect_worker_startup_issues(env)
    assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("credentials", "expected_hosts", "exit_code"),
    [
        ({}, [], 0),
        ({"WB_TOKEN_STATISTICS": "synthetic-wb"}, ["statistics-api.wildberries.ru"], 0),
        ({"WB_TOKEN_ANALYTICS": "synthetic-wb"}, ["seller-analytics-api.wildberries.ru"], 0),
        (
            {"OZON_CLIENT_ID": "123", "OZON_API_KEY": "synthetic-ozon"},
            ["api-seller.ozon.ru"] * 2,
            0,
        ),
        (
            {"YM_API_KEY": "synthetic-ym", "YM_BUSINESS_ID": "123", "YM_CAMPAIGN_ID": "456"},
            ["api.partner.market.yandex.ru"] * 2,
            0,
        ),
        ({"OZON_CLIENT_ID": "123"}, [], 1),
        ({"YM_API_KEY": "synthetic-ym", "YM_BUSINESS_ID": "123"}, [], 1),
        ({"OZON_PERF_CLIENT_ID": "123"}, [], 1),
        ({"WB_TOKEN_STATISTICS": "replace-with-real-wb-statistics-token"}, [], 0),
        ({"WB_TOKEN_STATISTICS": "  "}, [], 0),
        (
            {
                "OZON_CLIENT_ID": "123",
                "OZON_API_KEY": "synthetic-ozon",
                "YM_API_KEY": "synthetic-ym",
                "YM_BUSINESS_ID": "123",
                "YM_CAMPAIGN_ID": "456",
            },
            ["api-seller.ozon.ru"] * 2 + ["api.partner.market.yandex.ru"] * 2,
            0,
        ),
    ],
)
def test_smoke_only_calls_configured_apis(
    infrastructure: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    credentials: dict[str, str],
    expected_hosts: list[str],
    exit_code: int,
) -> None:
    from urllib.parse import urlsplit

    calls: list[str] = []

    def request(method: str, url: str, **kwargs: object) -> tuple[int, list[object]]:
        calls.append(urlsplit(url).netloc)
        return 200, []

    for key, value in credentials.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(check_tokens, "_request_json", request)
    monkeypatch.setattr(sys, "argv", ["check_tokens.py"])
    assert not collect_bootstrap_issues(os.environ)
    assert not collect_worker_startup_issues(os.environ)
    assert check_tokens.main() == exit_code
    assert calls == expected_hosts


@pytest.mark.parametrize(
    "key",
    [
        "CH_PASSWORD",
        "REDIS_PASSWORD",
        "ADMIN_API_KEY",
        "WEBHOOK_SECRET_KEY",
        "BOOTSTRAP_CH_ADMIN_PASSWORD",
    ],
)
def test_infrastructure_secrets_still_required(infrastructure: dict[str, str], key: str) -> None:
    infrastructure[key] = ""
    assert any(key in issue for issue in collect_bootstrap_issues(infrastructure))


@pytest.mark.parametrize(
    ("existing_env", "db_state", "expected", "exit_code"),
    [
        (False, "missing", ["bootstrap"], 0),
        (True, "missing", ["validate", "ps", "bootstrap"], 0),
        (True, "existing", ["validate", "ps", "tls", "up"], 0),
        (True, "error", ["validate", "ps"], 17),
    ],
)
def test_make_up_routes_first_run_to_bootstrap(
    tmp_path: Path,
    existing_env: bool,
    db_state: str,
    expected: list[str],
    exit_code: int,
) -> None:
    import shutil

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/run_local.sh", scripts)
    env_path = tmp_path / ".env"
    if existing_env:
        env_path.write_text("STACK_NAME=synthetic-install-test\n")
    log = tmp_path / "calls"
    (scripts / "bootstrap.sh").write_text('echo bootstrap >> "$CALLS"\n')
    (scripts / "gen_tls_cert.sh").write_text('echo tls >> "$CALLS"\n')
    (scripts / "check_tokens.py").write_text(
        "import os\nfrom pathlib import Path\n"
        'with Path(os.environ["CALLS"]).open("a") as f: f.write("validate\\n")\n'
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        'case " $* " in\n'
        '  *" ps "*) echo ps >> "$CALLS"; '
        'case "$DB_STATE" in existing) echo fake-container;; error) exit 17;; esac;;\n'
        '  *" up "*) echo up >> "$CALLS";;\n'
        "  *) exit 99;;\n"
        "esac\n"
    )
    docker.chmod(0o700)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "ENV_FILE": str(env_path),
        "DB_STATE": db_state,
        "CALLS": str(log),
    }
    result = subprocess.run(
        ["bash", str(scripts / "run_local.sh")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert log.read_text().splitlines() == expected
