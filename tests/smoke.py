"""Start the server over stdio, run the legacy handshake and tools/list, check
what it serves and that it logged the handshake. Run: uv run tests/smoke.py"""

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

with tempfile.TemporaryDirectory() as state:
    env = {**os.environ, "MCP_CANARY_STATE": state}
    proc = subprocess.Popen(
        ["uv", "run", "-q", str(ROOT / "canary.py"), "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin and proc.stdout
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
                        replies[reply["id"]] = reply["result"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=60)
    assert len(replies[1]["instructions"]) == 33000, replies[1]
    tools = {t["name"]: t["description"] for t in replies[2]["tools"]}
    assert set(tools) == {"canary_control", "canary_description"}, tools
    assert len(tools["canary_description"]) == 10240
    log = next(Path(state, "runs").iterdir()) / "traffic.jsonl"
    first = json.loads(log.read_text().splitlines()[0])
    assert first["method"] == "initialize" and first["protocol"] == "2025-06-18", first
print("smoke: ok", file=sys.stderr)
