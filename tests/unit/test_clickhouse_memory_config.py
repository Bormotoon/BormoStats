"""Regression tests for ClickHouse container memory & spill-to-disk configuration."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CH_CONFIG_DIR = REPO_ROOT / "infra" / "docker" / "clickhouse"
COMPOSE_FILE = REPO_ROOT / "infra" / "docker" / "docker-compose.yml"


def test_clickhouse_memory_xml_configs_are_valid_and_bounded() -> None:
    server_xml = ET.parse(CH_CONFIG_DIR / "config.d" / "memory.xml").getroot()
    assert server_xml.tag == "clickhouse"
    assert int(server_xml.findtext("mark_cache_size") or "0") <= 512 * 1024 * 1024
    assert int(server_xml.findtext("uncompressed_cache_size") or "0") <= 128 * 1024 * 1024
    assert float(server_xml.findtext("max_server_memory_usage_to_ram_ratio") or "1") <= 0.9

    users_xml = ET.parse(CH_CONFIG_DIR / "users.d" / "memory.xml").getroot()
    profile = users_xml.find("./profiles/default")
    assert profile is not None
    assert int(profile.findtext("max_bytes_before_external_group_by") or "0") > 0
    assert int(profile.findtext("max_bytes_before_external_sort") or "0") > 0
    assert profile.findtext("do_not_merge_across_partitions_select_final") == "1"
    assert profile.findtext("join_algorithm") == "auto"


def test_docker_compose_mounts_clickhouse_memory_configs_and_defaults_to_4g() -> None:
    compose = COMPOSE_FILE.read_text(encoding="utf-8")
    assert (
        "./clickhouse/config.d/memory.xml:/etc/clickhouse-server/config.d/memory.xml:ro" in compose
    )
    assert "./clickhouse/users.d/memory.xml:/etc/clickhouse-server/users.d/memory.xml:ro" in compose
    assert "${CLICKHOUSE_MEMORY_LIMIT:-4g}" in compose
