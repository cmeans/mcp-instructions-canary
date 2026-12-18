"""Start the server over stdio, run the legacy handshake and tools/list, check
what it serves and that it logged the handshake; then check it still serves
when the traffic log can't be written. Run: uv run tests/smoke.py"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MESSAGES = [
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


def canary(state: str, *args: str, **kw: object) -> subprocess.Popen[str]:
    env = {**os.environ, "MCP_CANARY_STATE": state}
    return subprocess.Popen(
        ["uv", "run", "-q", str(ROOT / "canary.py"), *args], text=True, env=env, **kw
    )


def handshake(state: str) -> tuple[dict, str]:
    """Run MESSAGES against a fresh server; return the replies and its stderr."""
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
        for message in MESSAGES:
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
    tools = {t["name"]: t["description"] for t in replies[2]["tools"]}
    assert set(tools) == {"canary_control", "canary_description"}, tools
    assert len(tools["canary_description"]) == 10240


with tempfile.TemporaryDirectory() as state:
    replies, _ = handshake(state)
    check_served(replies)
    log = next(Path(state, "runs").iterdir()) / "traffic.jsonl"
    first = json.loads(log.read_text().splitlines()[0])
    assert first["method"] == "initialize" and first["protocol"] == "2025-06-18", first
    # grade's handshake line quotes this; middleware changes could lose it.
    assert first["client"] == "smoke 1", first

# A log that can't be written (here a folder where the file should be) must not
# fail the requests: the log is a side channel, the instructions are the test.
with tempfile.TemporaryDirectory() as state:
    assert canary(state, "new", stdout=subprocess.DEVNULL).wait(timeout=60) == 0
    run = next(Path(state, "runs").iterdir())
    (run / "traffic.jsonl").mkdir()
    replies, err = handshake(state)
    check_served(replies)
    assert err.count("can't log traffic") == 1, err

print("smoke: ok", file=sys.stderr)
