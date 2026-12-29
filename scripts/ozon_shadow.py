"""Read-only, single-cabinet quota simulation from completed HTTP requests.

Run as python -m scripts.ozon_shadow. The real request log does not include
the owner's ID, Retry-After or exact request start time. Use receipt time and
a conservative 60s pause after 429. This is not a forecast of throughput.
"""

import argparse
import json
import os
import re
import selectors
import signal
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

from redis import Redis

from common.ozon_gate import Gate
from common.ozon_policy import lookup

HTTP = re.compile(
    r"HTTP Request: ([A-Z]+) https://api-(seller|performance)\.ozon\.ru"
    r'(/[^\s?"]*)(?:\?[^\s"]*)? "HTTP/[0-9.]+ ([1-5]\d\d)\b'
)
JOURNAL = [
    "journalctl",
    "--user",
    "-u",
    "bormostats-v182",
    "-u",
    "bs-ozon-1225",
    "--no-pager",
    "-n",
    "0",
    "-f",
    "-o",
    "cat",
]


def timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def private_gate() -> Iterator[Gate]:
    with TemporaryDirectory(prefix="oz-shadow-") as directory:
        sock = Path(directory) / "redis.sock"
        cmd = [
            "redis-server",
            "--port",
            "0",
            "--unixsocket",
            str(sock),
            "--unixsocketperm",
            "700",
            "--dir",
            directory,
            "--save",
            "",
            "--appendonly",
            "no",
        ]
        with subprocess.Popen(cmd, stdout=subprocess.DEVNULL) as server:
            try:
                for _ in range(250):
                    if server.poll() is not None:
                        raise RuntimeError("shadow Redis exited")
                    if sock.exists():
                        break
                    time.sleep(0.02)
                with Redis(unix_socket_path=str(sock), socket_timeout=2) as redis:
                    redis.ping()
                    yield Gate(redis, "shadow")
            finally:
                server.terminate()


class Observer:
    def __init__(self, gate: Gate) -> None:
        self.gate = gate
        self.result: dict[str, Any] = dict(
            started_at=timestamp(),
            first_at=None,
            last_at=None,
            attempts=0,
            unknown=0,
            would_wait=0,
            status_codes=Counter(),
            operations={},
            state="observing",
        )

    def record(self, line: str) -> bool:
        match = HTTP.search(line)
        if not match:
            return False
        method, api, path, status = match.groups()
        data = self.result
        data["last_at"] = timestamp()
        data["first_at"] = data["first_at"] or data["last_at"]
        data["attempts"] += 1
        data["status_codes"][status] += 1
        policy = lookup(api, method, path)
        if not policy:
            data["unknown"] += 1
            return True
        key = f"{api}/{policy.group}/{policy.operation}"
        counts = data["operations"].setdefault(key, Counter())
        counts["attempts"] += 1
        counts[status] += 1
        token, wait_ms, reason = self.gate.acquire(api, policy.rules(), key, "scheduled")
        if token:
            self.gate.release(api, token)
        else:
            data["would_wait"] += 1
            counts["would_wait"] += 1
            counts["wait_" + reason] += 1
            counts["max_wait_ms"] = max(wait_ms, counts["max_wait_ms"])
        if status == "429":
            self.gate.cooldown(api, policy.operation, 60000)
        return True

    def save(self, output: Path) -> None:
        self.result["heartbeat_at"] = timestamp()
        with NamedTemporaryFile("w", dir=output.parent, delete=False) as tmp:
            json.dump(self.result, tmp, indent=2, sort_keys=True)
        os.replace(tmp.name, output)


def observe(output: Path, seconds: float, journal: list[str] = JOURNAL) -> None:
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Never overwrite a previous experiment's aggregate.
    output.touch(mode=0o600, exist_ok=False)
    with (
        private_gate() as gate,
        subprocess.Popen(journal, stdout=subprocess.PIPE, bufsize=0) as source,
        selectors.DefaultSelector() as selector,
    ):
        assert source.stdout
        selector.register(source.stdout, selectors.EVENT_READ)
        observer = Observer(gate)
        start = time.monotonic()
        deadline = start + seconds
        observer.result["duration_seconds"] = seconds
        stopped = False

        def stop(*_: Any) -> None:
            nonlocal stopped
            stopped = True

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            observer.save(output)
            pending = b""
            checkpoint = start
            while not stopped and (remaining := deadline - time.monotonic()) > 0:
                if selector.select(min(remaining, 5)):
                    chunk = os.read(source.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError("shadow journal input closed")
                    *lines, pending = (pending + chunk).split(b"\n")
                    if len(pending) > 65536:
                        pending = b""
                    changed = False
                    for line in lines:
                        changed |= observer.record(line.decode(errors="replace"))
                    if changed:
                        observer.save(output)
                        checkpoint = time.monotonic()
                if time.monotonic() - checkpoint >= 30:
                    observer.save(output)
                    checkpoint = time.monotonic()
            observer.result["state"] = "stopped" if stopped else "finished"
        finally:
            signal.signal(signal.SIGTERM, previous)
            source.terminate()
            if observer.result["state"] == "observing":
                observer.result["state"] = "interrupted"
            observer.result["elapsed_seconds"] = round(time.monotonic() - start, 2)
            observer.save(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=86400)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("duration must be positive")
    observe(args.out, args.seconds)
