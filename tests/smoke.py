"""Start the server over stdio and run each handshake with tools/list: the
legacy `initialize`, and the 2026-07-28 `server/discover` that Claude Code
sends. Check what it serves (instructions, tool descriptions and annotations)
and that it logged the handshake; then check it still serves when the traffic
log can't be written. Run: uv run tests/smoke.py"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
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


def canary(state: str, *args: str, **kw: object) -> subprocess.Popen[str]:
    env = {**os.environ, "MCP_CANARY_STATE": state}
    return subprocess.Popen(
        ["uv", "run", "-q", str(ROOT / "canary.py"), *args], text=True, env=env, **kw
    )


def handshake(state: str, messages: list[dict]) -> tuple[dict, str]:
    """Run messages against a fresh server; return the replies and its stderr."""
    proc = canary(
        state,
        "serve",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    replies = {}
    try:
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
            if "id" in message:  # wait for its reply before sending more
                while message["id"] not in replies:
                    line = proc.stdout.readline()
                    if not line:
                        sys.exit(f"server exited before answering {message['method']}")
                    reply = json.loads(line)
                    if "id" in reply:
                        if "result" not in reply:
                            sys.exit(f"{message['method']} failed: {reply}")
                        replies[reply["id"]] = reply["result"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=60)
    return replies, proc.stderr.read()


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


# grade's handshake line quotes the logged protocol and client; each handshake
# carries them in a different place (params, or _meta).
with tempfile.TemporaryDirectory() as state:
    replies, _ = handshake(state, LEGACY)
    check_served(replies)
    first = first_logged(state)
    assert first["method"] == "initialize" and first["protocol"] == "2025-06-18", first
    assert first["client"] == "smoke 1", first

with tempfile.TemporaryDirectory() as state:
    replies, _ = handshake(state, DISCOVER)
    check_served(replies)
    first = first_logged(state)
    assert first["method"] == "server/discover", first
    assert first["protocol"] == "2026-07-28" and first["client"] == "smoke 2", first

# A log that can't be written (here a folder where the file should be) must not
# fail the requests: the log is a side channel, the instructions are the test.
with tempfile.TemporaryDirectory() as state:
    assert canary(state, "new", stdout=subprocess.DEVNULL).wait(timeout=60) == 0
    run = next(Path(state, "runs").iterdir())
    (run / "traffic.jsonl").mkdir()
    replies, err = handshake(state, LEGACY)
    check_served(replies)
    assert err.count("can't log traffic") == 1, err

print("smoke: ok", file=sys.stderr)
