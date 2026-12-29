"""Runs the real uvicorn command of the production image: every line it writes must be JSON.

uvicorn logs its own errors through the standard library, so without the bridge in
``core/logging.py`` they reach Cloud Logging as plain text, one entry per traceback line.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

SERVICE_ROOT = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT_SECONDS = 30.0
OUTPUT_FILE = "server-output.txt"
PROBE_APP = """
from spawnops_analytics.main import create_app

app = create_app()


@app.get("/boom")
async def boom() -> None:
    raise RuntimeError("probe failure")
"""
SETTINGS = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/unused",
    "OPERATOR_API_TOKEN": "token-for-unit-tests",
    "PUBSUB_OIDC_VERIFY": "false",
}


def _production_flags() -> list[str]:
    """The uvicorn flags of the Dockerfile ``CMD``, without the app and the bind address."""
    dockerfile = (SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^CMD (\[.*?\])", dockerfile, re.MULTILINE | re.DOTALL)
    assert match is not None
    command: list[str] = json.loads(match.group(1).replace("\\\n", ""))
    assert command[:2] == ["uvicorn", "spawnops_analytics.main:app"]
    assert (command[2], command[4]) == ("--host", "--port")
    return command[6:]


def _start(app: str, port: int, settings: dict[str, str], cwd: Path) -> subprocess.Popen[bytes]:
    # Only what Python needs from the host, so local service settings cannot change the result.
    inherited = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT"}}
    env = {**inherited, "PYTHONPATH": str(SERVICE_ROOT / "src"), "PYTHONUTF8": "1", **settings}
    argv = [sys.executable, "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(port)]
    # A file, not a pipe: one traceback fills the pipe buffer on Windows and blocks the server.
    with (cwd / OUTPUT_FILE).open("wb") as output:
        return subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            [*argv, *_production_flags()],
            cwd=cwd,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def _wait_until_listening(server: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline and server.poll() is None:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            time.sleep(0.1)
        else:
            return
    raise AssertionError(f"uvicorn did not listen on port {port}")


def _json_entries(cwd: Path) -> list[dict[str, Any]]:
    output = (cwd / OUTPUT_FILE).read_text(encoding="utf-8")
    entries: list[dict[str, Any]] = []
    plain_text: list[str] = []
    for line in filter(None, output.splitlines()):
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            plain_text.append(line)
    assert plain_text == []
    return entries


def test_running_server_writes_only_json(tmp_path: Path) -> None:
    (tmp_path / "probe_app.py").write_text(PROBE_APP, encoding="utf-8")
    port = _free_port()
    server = _start("probe_app:app", port, SETTINGS, tmp_path)
    try:
        _wait_until_listening(server, port)
        assert httpx.get(f"http://127.0.0.1:{port}/boom", timeout=10).status_code == 500
        with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
            raw.sendall(b"not http\r\n\r\n")
            assert raw.recv(64).startswith(b"HTTP/1.1 400")
    finally:
        server.kill()
        server.wait(timeout=10)

    from_uvicorn = {
        entry["event"].strip(): entry
        for entry in _json_entries(tmp_path)
        if entry["logger_name"] == "uvicorn.error"
    }
    crash = from_uvicorn["Exception in ASGI application"]
    assert crash["severity"] == "ERROR"
    assert "RuntimeError: probe failure" in crash["exception"]
    assert from_uvicorn["Invalid HTTP request received."]["severity"] == "WARNING"


def test_startup_failure_is_a_json_entry(tmp_path: Path) -> None:
    """A missing setting stops the process: Cloud Logging is the only place that says why."""
    server = _start("spawnops_analytics.main:app", _free_port(), {}, tmp_path)
    try:
        assert server.wait(timeout=STARTUP_TIMEOUT_SECONDS) != 0
    finally:
        server.kill()
        server.wait(timeout=10)

    (entry,) = _json_entries(tmp_path)
    assert (entry["event"], entry["severity"]) == ("uncaught_exception", "CRITICAL")
    assert entry["error_type"] == "ValidationError"
    assert "DATABASE_URL" in entry["exception"].upper()
