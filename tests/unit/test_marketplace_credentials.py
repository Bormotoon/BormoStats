from __future__ import annotations

import pytest

from common.marketplace_credentials import FIELDS, Connection, decode, encode, load_connections
from common.secret_box import SecretBoxError
from tests.fakes import FakeClickHouse


def test_connection_binding_and_disconnect() -> None:
    values = dict.fromkeys(FIELDS["wb"], "")
    values["WB_TOKEN_STATISTICS"] = "synthetic-statistics"
    record = Connection("wb", "default", "default", "managed", values, 12)
    payload = encode(record, "synthetic-encryption-material")
    assert values["WB_TOKEN_STATISTICS"] not in payload
    assert (
        decode("wb", "default", "default", payload, 12, "synthetic-encryption-material") == record
    )
    with pytest.raises(SecretBoxError):
        decode("wb", "default", "foreign", payload, 12, "synthetic-encryption-material")

    empty = Connection("wb", "default", "default", "managed", dict.fromkeys(FIELDS["wb"], ""), 13)
    ch = (
        FakeClickHouse()
        .on(
            "FROM dim_account FINAL",
            [{"marketplace": "wb", "account_id": "default", "organization_id": "default"}],
        )
        .on(
            "FROM sys_marketplace_connection FINAL",
            [
                {
                    "marketplace": "wb",
                    "account_id": "default",
                    "organization_id": "default",
                    "encrypted_payload": encode(empty, "synthetic-encryption-material"),
                    "revision": 13,
                }
            ],
        )
    )
    result = load_connections(
        ch, {"WB_TOKEN_STATISTICS": "legacy-statistics"}, "synthetic-encryption-material"
    )
    assert result["wb"].source == "managed"
    assert result["wb"].value("WB_TOKEN_STATISTICS") == ""
    assert not result["wb"].permits("default", "foreign")
    corrupt = load_connections(ch, {"WB_TOKEN_STATISTICS": "legacy-statistics"}, "other-material")
    assert not corrupt["wb"].available
    assert corrupt["wb"].value("WB_TOKEN_STATISTICS") == ""
