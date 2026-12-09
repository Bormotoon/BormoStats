"""Comprehensive unit tests for the BormoStats Zero-Host-Dependency Docker appliance."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from scripts import docker_migrate

ROOT = Path(__file__).resolve().parents[2]


def test_docker_compose_migrator_and_network_topology() -> None:
    compose = yaml.safe_load((ROOT / "infra/docker/docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert "migrator" in services
    migrator = services["migrator"]
    assert migrator["restart"] == "no"
    assert migrator["command"] == ["python", "/app/scripts/docker_migrate.py"]
    assert migrator["depends_on"]["clickhouse"]["condition"] == "service_healthy"
    assert migrator["depends_on"]["redis"]["condition"] == "service_healthy"
    assert "private" in migrator["networks"]

    for svc_name in ("backend", "worker", "beat"):
        svc = services[svc_name]
        assert svc["depends_on"]["migrator"]["condition"] == "service_completed_successfully"
        assert "image" in svc

    # backend must have ops network for outbound marketplace/LLM HTTPS & DNS
    assert set(services["backend"]["networks"]) >= {"ops", "private"}

    # redis must remain internal-only with no published ports
    assert services["redis"]["networks"] == ["private"]
    assert "ports" not in services["redis"]


def test_dockerignore_and_dockerfiles_include_scripts() -> None:
    ignore_lines = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for required_script in (
        "scripts/docker_migrate.py",
        "scripts/provision_clickhouse_users.py",
        "scripts/check_tokens.py",
        "scripts/init_env.py",
    ):
        assert (ROOT / required_script).is_file()
        assert not any(
            pattern.rstrip("/") == "scripts" or pattern == required_script
            for pattern in ignore_lines
        ), f"{required_script} must not be excluded by .dockerignore"

    backend_df = (ROOT / "backend/Dockerfile").read_text(encoding="utf-8")
    workers_df = (ROOT / "workers/Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chown=app:app scripts/ ./scripts/" in backend_df
    assert "COPY --chown=app:app scripts/ ./scripts/" in workers_df
    assert "COPY --chown=app:app . ." not in workers_df


def test_migration_0062_system_tables_ttl_and_rollback() -> None:
    fwd = (ROOT / "warehouse/migrations/0062_system_tables_ttl.sql").read_text(encoding="utf-8")
    rb = (ROOT / "warehouse/migrations/rollbacks/0062_system_tables_ttl.sql").read_text(
        encoding="utf-8"
    )

    assert "ALTER TABLE sys_task_runs MODIFY TTL started_at + INTERVAL 90 DAY;" in fwd
    assert "ALTER TABLE sys_audit_log MODIFY TTL event_ts + INTERVAL 365 DAY;" in fwd
    assert "ALTER TABLE sys_task_runs REMOVE TTL;" in rb
    assert "ALTER TABLE sys_audit_log REMOVE TTL;" in rb


def test_docker_migrate_missing_file_secret_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CH_PASSWORD_FILE", "/nonexistent/secret/file")
    monkeypatch.delenv("CH_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="missing file"):
        docker_migrate.main()


def test_docker_migrate_retry_and_success(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        "APP_ENV": "prod",
        "BOOTSTRAP_CH_ADMIN_USER": "bormostats_admin",
        "BOOTSTRAP_CH_ADMIN_PASSWORD": "strong-admin-password-123",
        "CH_HOST": "clickhouse",
        "CH_PORT": "8123",
        "CH_DB": "mp_analytics",
        "CH_USER": "bormostats_app",
        "CH_PASSWORD": "strong-app-password-123",
        "REDIS_PASSWORD": "strong-redis-password-123",
        "ADMIN_API_KEY": "strong-admin-api-key-1234567890",
        "WEBHOOK_SECRET_KEY": "strong-webhook-secret-1234567890",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    fake_client = MagicMock()
    fake_client.query.return_value.result_rows = [(t,) for t in docker_migrate.REQUIRED_TABLES]

    with (
        patch.object(docker_migrate, "wait_for_clickhouse") as mock_wait,
        patch.object(docker_migrate, "provision_clickhouse_users") as mock_prov,
        patch.object(docker_migrate, "apply_migrations", return_value=[]) as mock_apply,
        patch.object(docker_migrate.clickhouse_connect, "get_client", return_value=fake_client),
    ):
        rc = docker_migrate.main()

    assert rc == 0
    mock_wait.assert_called_once()
    mock_prov.assert_called_once()
    mock_apply.assert_called_once()


def test_upgrade_script_syntax_and_dry_run(tmp_path: Path) -> None:
    syntax = subprocess.run(
        ["bash", "-n", str(ROOT / "scripts/upgrade.sh")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax.returncode == 0, syntax.stderr

    # Dry-run upgrade.sh with mocked docker & curl
    import shutil

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/upgrade.sh", scripts)
    (scripts / "check_tokens.py").write_text("print('ok')\n")
    (scripts / "backup.sh").write_text('echo backup >> "$CALLS"\n')

    env_file = tmp_path / ".env"
    env_file.write_text("STACK_NAME=test-upgrade\nBACKEND_TLS_HOST_PORT=18443\n")
    calls = tmp_path / "calls"

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        'case " $* " in\n'
        '  *" ps "*) echo fake-ch;;\n'
        '  *" build "*) echo build >> "$CALLS";;\n'
        '  *" run --rm migrator "*) echo migrate >> "$CALLS";;\n'
        '  *" up -d --remove-orphans "*) echo up >> "$CALLS";;\n'
        '  *) echo "other:$*" >> "$CALLS";;\n'
        "esac\n"
    )
    docker.chmod(0o700)

    curl = fake_bin / "curl"
    curl.write_text('#!/bin/bash\necho curl >> "$CALLS"\nexit 0\n')
    curl.chmod(0o700)

    res = subprocess.run(
        ["bash", str(scripts / "upgrade.sh")],
        cwd=tmp_path,
        env={
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "ENV_FILE": str(env_file),
            "CALLS": str(calls),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls.read_text().splitlines() == ["backup", "build", "migrate", "up", "curl"]


def test_check_tokens_skip_api_works_without_httpx() -> None:
    """scripts/check_tokens.py --skip-api must work on stdlib Python without httpx."""
    code = (
        "import runpy, sys; "
        "sys.modules['httpx'] = None; "
        "sys.argv = ['scripts/check_tokens.py', '--skip-api', '--allow-placeholder']; "
        "runpy.run_path('scripts/check_tokens.py', run_name='__main__')"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Skipping API smoke checks (--skip-api)." in res.stdout
