"""Start the server and run each handshake with tools/list, over stdio and over
Streamable HTTP: the legacy `initialize`, and the 2026-07-28 `server/discover`
that Claude Code sends. Check what it serves (instructions, tool descriptions and
annotations) and that it logged the handshake; then check it still serves when the
traffic log can't be written. Run: uv run tests/smoke.py"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parent.parent
# For one server, start to exit. Generous: the first start may download the SDK.
DEADLINE = float(os.environ.get("SMOKE_DEADLINE", "120"))
LEGACY = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "smoke", "version": "1"},
        },
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
]

# 2026-07-28 has no session: every request carries the client's details in
# _meta (the SDK refuses one without clientCapabilities, -32602).
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "smoke", "version": "2"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
DISCOVER = [
    {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": META}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": META}},
]


class Server:
    """`canary.py serve`, killed at DEADLINE. Output we don't read as it comes
    (stderr, and stdout with --http) goes to a file, so it can't fill a pipe and
    block the server."""

    def __init__(self, state: str, *args: str) -> None:
        self.timed_out = False
        self._out = tempfile.TemporaryFile("w+")  # noqa: SIM115
        self.proc = subprocess.Popen(
            ["uv", "run", "-q", str(ROOT / "canary.py"), "serve", *args],
            stdin=subprocess.PIPE,
            stdout=self._out if "--http" in args else subprocess.PIPE,
            stderr=self._out,
            text=True,
            env={**os.environ, "MCP_CANARY_STATE": state},
            # Its own process group: killing only `uv` would leave the server
            # running, holding the pipe we read.
            start_new_session=True,
        )
        self._timer = threading.Timer(DEADLINE, self._expire)
        self._timer.start()

    def _expire(self) -> None:
        self.timed_out = True
        self.kill()

    def kill(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def output(self) -> str:
        self._out.seek(0)
        return self._out.read()

    def fail(self, what: str, why: str = "server exited") -> NoReturn:
        if self.timed_out:
            why = f"no answer in {DEADLINE:g} s"
        sys.exit(f"{what}: {why}\n{self.output()}")

    def close(self) -> None:
        self._timer.cancel()
        self.kill()
        self.proc.wait()
        self._out.close()


@contextmanager
def serving(state: str, *args: str) -> Iterator[Server]:
    server = Server(state, *args)
    try:
        yield server
    finally:
        server.close()


def result(server: Server, message: dict, reply: dict) -> dict:
    if "result" not in reply:
        server.fail(message["method"], str(reply))
    return reply["result"]


def over_stdio(state: str, messages: list[dict]) -> tuple[dict, str]:
    """Run messages against a fresh server; return the replies and its stderr."""
    replies: dict[int, dict] = {}
    with serving(state) as server:
        proc = server.proc
        assert proc.stdin and proc.stdout
        for message in messages:
            try:
                proc.stdin.write(json.dumps(message) + "\n")
                proc.stdin.flush()
            except BrokenPipeError:
                server.fail(message["method"])
            while "id" in message and message["id"] not in replies:
                line = proc.stdout.readline()
                if not line.endswith("\n"):  # ended, perhaps mid-reply
                    server.fail(message["method"])
                reply = json.loads(line)
                if "id" in reply:
                    replies[reply["id"]] = result(server, message, reply)
        proc.stdin.close()  # a client's goodbye: the server exits by itself
        if proc.wait() != 0:
            server.fail("exit after stdin closed")
        return replies, server.output()


def over_http(state: str, messages: list[dict]) -> tuple[dict, str]:
    """The same over Streamable HTTP, on a free port."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    replies: dict[int, dict] = {}
    session: dict[str, str] = {}
    # No proxy: urllib would send even 127.0.0.1 through $http_proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with serving(state, "--http", f"127.0.0.1:{port}") as server:
        while True:  # until it listens
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                if server.proc.poll() is not None:
                    server.fail("listening")
                time.sleep(0.1)
        for message in messages:
            meta = message.get("params", {}).get("_meta", {})
            version = meta.get("io.modelcontextprotocol/protocolVersion")
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **({"MCP-Protocol-Version": version} if version else {}),
                **({"Mcp-Method": message["method"]} if version else {}),
                **session,
            }
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp", json.dumps(message).encode(), headers
            )
            try:
                with opener.open(request, timeout=DEADLINE) as response:
                    if sid := response.headers.get("Mcp-Session-Id"):
                        session["Mcp-Session-Id"] = sid
                    body = response.read().decode()
            except urllib.error.HTTPError as e:
                server.fail(message["method"], f"HTTP {e.code} {e.read().decode()}")
            except (OSError, http.client.HTTPException) as e:
                server.fail(message["method"], f"connection failed: {e!r}")
            if "id" not in message:
                continue
            # One JSON object, or an event stream with it on a `data:` line.
            lines = [x[5:] for x in body.splitlines() if x.startswith("data:")]
            for reply in (json.loads(x) for x in lines or [body] if x.strip()):
                if reply.get("id") == message["id"]:
                    replies[message["id"]] = result(server, message, reply)
            if message["id"] not in replies:
                server.fail(message["method"], f"no reply in {body!r}")
        return replies, server.output()


def check_served(replies: dict) -> None:
    assert len(replies[1]["instructions"]) == 33000, replies[1]
    tools = {t["name"]: t for t in replies[2]["tools"]}
    assert set(tools) == {"canary_control", "canary_description"}, tools
    assert len(tools["canary_description"]["description"]) == 10240
    # Inert tools: a client may skip the permission prompt for them.
    for tool in tools.values():
        hints = tool.get("annotations") or {}
        assert hints.get("readOnlyHint") is True, tool
        assert hints.get("idempotentHint") is True, tool
        assert hints.get("openWorldHint") is False, tool


def first_logged(state: str) -> dict:
    log = next(Path(state, "runs").iterdir()) / "traffic.jsonl"
    return json.loads(log.read_text().splitlines()[0])


for transport in (over_stdio, over_http):
    # grade's handshake line quotes the logged protocol and client; each handshake
    # carries them in a different place (params, or _meta).
    with tempfile.TemporaryDirectory() as state:
        replies, _ = transport(state, LEGACY)
        check_served(replies)
        first = first_logged(state)
        assert first["method"] == "initialize", first
        assert first["protocol"] == "2025-06-18" and first["client"] == "smoke 1", first

    with tempfile.TemporaryDirectory() as state:
        replies, _ = transport(state, DISCOVER)
        check_served(replies)
        first = first_logged(state)
        assert first["method"] == "server/discover", first
        assert first["protocol"] == "2026-07-28" and first["client"] == "smoke 2", first

# A log that can't be written (here a folder where the file should be) must not
# fail the requests: the log is a side channel, the instructions are the test.
with tempfile.TemporaryDirectory() as state:
    over_stdio(state, [])  # makes a run
    run = next(Path(state, "runs").iterdir())
    (run / "traffic.jsonl").mkdir()
    replies, err = over_stdio(state, LEGACY)
    check_served(replies)
    assert err.count("can't log traffic") == 1, err

print("smoke: ok", file=sys.stderr)
