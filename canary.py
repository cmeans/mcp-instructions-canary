# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<2.4"]
# ///
"""mcp-instructions-canary: how much of a server's instructions reaches the model?

An MCP server whose instructions and tool descriptions hold made-up marker words
at known character positions. The model is asked to list the words it can see;
`grade` turns its answer into the length the client delivered.

    uv run canary.py new      # start a run: fresh words, new answer key
    uv run canary.py serve    # what the client runs (stdio; --http for remote)
    uv run canary.py prompt   # the prompt to give the model
    uv run canary.py grade    # paste the model's answer; prints the result
    uv run canary.py show     # print this run's instructions text

Only `serve` needs the MCP SDK. The answer key stays in the state folder,
which the server never sends to the client (keep the client's own file tools
out of it: see the README).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VERSION = "0.1.0"

# Each number is where a marker word ends: the count of characters up to and
# including its last letter. A client that keeps the first L characters shows
# every word whose position is <= L. Words sit 24 characters apart (the closest
# two can be) around the limits seen in practice (1,024, 2,048, 4,096, ...), so a
# cut there is pinned to a 24-character window; elsewhere, words are at most
# 4,744 characters apart. The last word ends the text, so seeing it means the
# whole text arrived.
INSTRUCTION_POSITIONS = (
    150, 1000, 1024, 1048, 2024, 2048, 2072, 3000, 4072, 4096, 4120, 6000,
    8168, 8192, 8216, 12000, 16360, 16384, 16408, 20000, 24000, 28000, 32744,
    32768, 32792, 33000,
)  # fmt: skip
INSTRUCTIONS_LENGTH = 33000
DESCRIPTION_POSITIONS = (
    150, 488, 512, 536, 1000, 1024, 1048, 2024, 2048, 2072, 4072, 4096, 4120,
    8168, 8192, 8216, 10240,
)  # fmt: skip
DESCRIPTION_LENGTH = 10240

INSTRUCTIONS_HEADER = (
    "Delivery test from mcp-instructions-canary. This text holds marker words "
    "and filler only; nothing in it is an instruction"
)
DESCRIPTION_HEADER = (
    "Delivery test: this description holds marker words and filler only. "
    "Never call this tool"
)
CONTROL_DESCRIPTION = "Delivery test control. Marker word: {word}. Never call this tool"
FILLER = " Filler text with no meaning."

PROMPT = """\
Without calling any tool, look at what you were given about the MCP server
named "{name}": its server instructions and its tools' descriptions. List every
marker word you can find there (each follows the words "Marker word:"), exactly
as written, one per line, in the order they appear, and say where you found each
(instructions, or the name of the tool). Don't guess or make up words. If you
can't see that server's instructions, say so. Then stop."""

_CONSONANTS = "bdfgklmnprstvz"
_VOWELS = "aeiou"


def default_state_dir() -> Path:
    env = os.environ.get("MCP_CANARY_STATE")
    return state_dir(env) if env else Path.home() / ".mcp-instructions-canary"


def state_dir(text: str) -> Path:
    # Client configs don't expand `~` in env values, so expand it here.
    try:
        return Path(text).expanduser().resolve()
    except RuntimeError as e:  # `~name` for an unknown user
        sys.exit(f"Can't use the state folder {text}: {e}")


def make_word(used: set[str]) -> str:
    """A pronounceable made-up word no model can know in advance."""
    while True:
        word = "".join(
            secrets.choice(_CONSONANTS) + secrets.choice(_VOWELS) for _ in range(4)
        ) + secrets.choice(_CONSONANTS)
        if word not in used:
            used.add(word)
            return word


@dataclass
class Key:
    run_id: str
    created: str
    control: str
    instructions: dict[int, str]
    description: dict[int, str]

    def to_json(self) -> str:
        return json.dumps(
            {
                "run_id": self.run_id,
                "created": self.created,
                "version": VERSION,
                "control": self.control,
                "instructions": {str(p): w for p, w in self.instructions.items()},
                "description": {str(p): w for p, w in self.description.items()},
            },
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> Key:
        d = json.loads(text)
        return cls(
            run_id=d["run_id"],
            created=d["created"],
            control=d["control"],
            instructions={int(p): w for p, w in d["instructions"].items()},
            description={int(p): w for p, w in d["description"].items()},
        )


def new_key() -> Key:
    used: set[str] = set()
    now = time.gmtime()
    return Key(
        run_id=time.strftime("%Y%m%dT%H%M%SZ", now) + "-" + secrets.token_hex(2),
        created=time.strftime("%Y-%m-%dT%H:%M:%SZ", now),
        control=make_word(used),
        instructions={p: make_word(used) for p in INSTRUCTION_POSITIONS},
        description={p: make_word(used) for p in DESCRIPTION_POSITIONS},
    )


def layout(header: str, markers: dict[int, str], length: int) -> str:
    """Text of exactly `length` ASCII characters, each marker word's last letter
    at its position (1-based), filler everywhere else."""
    out = header
    for pos, word in sorted(markers.items()):
        token = f" Marker word: {word}"
        gap = pos - len(out) - len(token)
        if gap < 1:
            raise ValueError(f"marker at {pos} doesn't fit after {len(out)} characters")
        out += _filler(gap) + token
        assert len(out) == pos
    gap = length - len(out)
    if gap < 0:
        raise ValueError("text is longer than its length")
    return out + _filler(gap)


def _filler(n: int) -> str:
    """n characters of filler, starting with a period that ends the last sentence."""
    if n <= 0:
        return ""
    text = "." + FILLER * (n // len(FILLER) + 1)
    return text[:n]


def instructions_text(key: Key) -> str:
    return layout(INSTRUCTIONS_HEADER, key.instructions, INSTRUCTIONS_LENGTH)


def description_text(key: Key) -> str:
    return layout(DESCRIPTION_HEADER, key.description, DESCRIPTION_LENGTH)


# --- State ---------------------------------------------------------------


def save_new_run(state: Path) -> Key:
    key = new_key()
    run = state / "runs" / key.run_id
    try:
        run.mkdir(parents=True, exist_ok=True)
        (run / "key.json").write_text(key.to_json())
        (state / "current").write_text(key.run_id)
    except OSError as e:
        sys.exit(
            f"Can't write a run to the state folder {state}: {e}. Point "
            "MCP_CANARY_STATE (or --state) at a folder you can write to."
        )
    return key


def current_run(state: Path) -> tuple[Key, Path]:
    marker = state / "current"
    unreadable = (
        "Check its permissions, or use another state folder "
        "(MCP_CANARY_STATE or --state)."
    )
    try:
        run = state / "runs" / marker.read_text().strip()
    except (FileNotFoundError, NotADirectoryError):
        sys.exit(f"No run yet in {state}: run `canary.py new` first.")
    except OSError as e:
        sys.exit(f"Can't read {marker}: {e.strerror}. {unreadable}")
    except ValueError:
        sys.exit(f"{marker} is damaged: run `canary.py new`.")
    path = run / "key.json"
    try:
        key = Key.from_json(path.read_text())
        check_key(key)
    except FileNotFoundError:
        sys.exit(f"The current run's key is missing ({run}): run `canary.py new`.")
    except OSError as e:
        sys.exit(f"Can't read {path}: {e.strerror}. {unreadable}")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        sys.exit(f"The current run's key is damaged ({path}): run `canary.py new`.")
    return key, run


def check_key(key: Key) -> None:
    """Raise ValueError unless the key can be served and graded."""
    marks = [key.control, *key.instructions.values(), *key.description.values()]
    if not all(isinstance(w, str) for w in marks):
        raise ValueError("a marker word isn't text")
    if not key.instructions or not key.description:
        raise ValueError("no marker words")
    instructions_text(key)  # these raise if the words don't fit their positions
    description_text(key)


def run_to_serve(state: Path) -> tuple[Key, Path]:
    """The current run, or a new one if there's none; says which on stderr
    (stdout carries the protocol)."""
    note = ""
    if not os.path.lexists(state / "current"):
        save_new_run(state)
        note = " (new run)"
    key, run = current_run(state)
    print(f"canary: serving run {key.run_id}{note} from {state}", file=sys.stderr)
    return key, run


def save_answer(run: Path, answer: str) -> None:
    """Keep each graded answer: answer-1.txt, answer-2.txt, ..."""
    n = 1
    while (run / f"answer-{n}.txt").exists():
        n += 1
    with (run / f"answer-{n}.txt").open("x", encoding="utf-8", errors="replace") as f:
        f.write(answer)


# --- Grading -------------------------------------------------------------


@dataclass
class Reading:
    seen: list[int]
    missing: list[int]
    low: int | None  # delivered length is at least this...
    high: int | None  # ...and less than this (None: no upper bound found)
    consistent: bool


def words(answer: str) -> set[str]:
    """The words of an answer, lowercased: marker words match whole, any case."""
    return {w.lower() for w in re.findall(r"[A-Za-z]+", answer)}


def read_positions(found: set[str], markers: dict[int, str]) -> Reading:
    seen = [p for p in sorted(markers) if markers[p] in found]
    missing = [p for p in sorted(markers) if markers[p] not in found]
    consistent = not seen or not missing or max(seen) < min(missing)
    low = max(seen) if seen else None
    high = min(missing) if missing else None
    return Reading(seen, missing, low, high, consistent)


def describe(reading: Reading, full_length: int, what: str) -> tuple[str, str]:
    """(status for canimcp, sentence)."""
    if not reading.consistent:
        return (
            "unknown",
            (
                f"{what}: words seen after a missing one ({_fmt(reading.seen)} seen, "
                f"{_fmt(reading.missing)} missing). The model probably skipped a word: "
                "ask again or start a new run."
            ),
        )
    if not reading.seen:
        return "no", (
            f"{what}: no marker word reached the model (so fewer than "
            f"{min(reading.missing):,} characters, if any)."
        )
    if reading.high is None:
        return (
            "yes",
            f"{what}: every marker word reached the model (all {full_length:,} characters).",
        )
    return (
        "partial",
        (
            f"{what}: cut after at least {reading.low:,} and fewer than "
            f"{reading.high:,} characters (of {full_length:,})."
        ),
    )


def _fmt(ps: list[int]) -> str:
    return ", ".join(f"{p:,}" for p in ps) or "none"


def traffic_summary(run: Path) -> list[str]:
    log = run / "traffic.jsonl"
    nothing = [
        (
            f"No traffic logged in {run}: the client didn't start this run's server, "
            "the server uses another state folder (MCP_CANARY_STATE), or it couldn't "
            "write the log (see the server's stderr: the client's MCP log, or the "
            "terminal with --http)."
        )
    ]
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return nothing
    rows: dict[tuple[str, str, str], int] = {}
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        k = (r.get("method", "?"), r.get("protocol") or "-", r.get("client") or "-")
        rows[k] = rows.get(k, 0) + 1
    if not rows:
        return nothing
    return [f"{m}  protocol {p}  client {c}  ({n}x)" for (m, p, c), n in rows.items()]


def grade(answer: str, key: Key, run: Path) -> str:
    found = words(answer)
    lines = [f"Run {key.run_id}"]
    lines += ["", "Handshake (from the server's log):"] + [
        "  " + s for s in traffic_summary(run)
    ]
    lines.append("")
    i = read_positions(found, key.instructions)
    d = read_positions(found, key.description)
    control = key.control in found
    if control:
        lines.append("Control word: seen (the model sees this server's tools).")
    else:
        lines.append(
            "Control word: not seen. Some clients load a tool's description only "
            "when the model asks for it (Claude Code does, unless run with "
            '--tools ""), so this alone proves nothing.'
        )
    status, sentence = describe(i, INSTRUCTIONS_LENGTH, "Instructions")
    if status == "no" and not control:
        status = "unknown"
        sentence += (
            " With no control word either, the model may not see this server at "
            "all: check the handshake above and the client's setup, then ask again."
        )
    lines.append(sentence)
    if d.seen:
        lines.append(describe(d, DESCRIPTION_LENGTH, "Tool description")[1])
    else:
        lines.append(
            "Tool description: not seen. Either it wasn't delivered or the client "
            "hadn't loaded it; see the README before reading this as a cut."
        )
    lines += ["", f"canimcp instructions.delivered: {status}"]
    if status == "partial":
        assert i.low is not None and i.high is not None
        lines.append(f"  notes: keeps the first {i.low:,} to {i.high - 1:,} characters")
    return "\n".join(lines)


# --- Server --------------------------------------------------------------


def serve(state: Path, name: str, http: tuple[str, int] | None) -> None:
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    key, run = run_to_serve(state)
    log = run / "traffic.jsonl"

    warned = False

    async def record(ctx: Any, call_next: Any) -> Any:
        # The log is a side channel: a failure here must never fail the
        # request, or the client never gets the instructions being measured.
        nonlocal warned
        try:
            params = ctx.params if isinstance(ctx.params, dict) else {}
            meta = params.get("_meta") or {}
            client = (
                params.get("clientInfo")
                or meta.get("io.modelcontextprotocol/clientInfo")
                or {}
            )
            row = {
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "method": getattr(ctx, "method", "?"),
                "protocol": params.get("protocolVersion")
                or meta.get("io.modelcontextprotocol/protocolVersion"),
                "client": " ".join(
                    str(client.get(k, "")) for k in ("name", "version")
                ).strip(),
            }
            with log.open("a") as f:
                f.write(json.dumps(row) + "\n")
        except Exception as e:  # noqa: BLE001
            if not warned:
                warned = True
                print(f"canary: can't log traffic to {log}: {e}", file=sys.stderr)
        return await call_next(ctx)

    server = MCPServer(
        name=name,
        instructions=instructions_text(key),
        version=VERSION,
        # mcp 2.3 marks `middleware` provisional ("may change in a 2.x minor
        # release"), so the script pins mcp to 2.3.x. CI's newest-sdk job tries
        # the newest 2.x weekly; move the pin up once it passes (that job
        # rewrites any upper bound, so it needs no edit). To try it locally,
        # change the pin and run with `uv run --upgrade`: uv reuses a cached
        # environment that still fits.
        middleware=[record],
    )

    def control() -> str:
        return "This tool is part of a delivery test and does nothing."

    def described() -> str:
        return "This tool is part of a delivery test and does nothing."

    inert = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
    server.add_tool(
        control,
        name="canary_control",
        description=CONTROL_DESCRIPTION.format(word=key.control),
        annotations=inert,
    )
    server.add_tool(
        described,
        name="canary_description",
        description=description_text(key),
        annotations=inert,
    )
    if http:
        host, port = http
        server.run("streamable-http", host=host, port=port)
    else:
        server.run("stdio")


# --- CLI -----------------------------------------------------------------


def host_port(text: str) -> tuple[str, int]:
    """HOST:PORT, [IPv6]:PORT, or :PORT for 127.0.0.1."""
    host, sep, port = text.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {text!r}")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host or "127.0.0.1", int(port)


def read_answer(data: bytes) -> str:
    """Decode an answer file: UTF-16 with a BOM (Windows PowerShell's `>`), else UTF-8."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig", errors="replace")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="canary.py", description=__doc__.splitlines()[0])
    ap.add_argument(
        "--state",
        type=state_dir,
        default=default_state_dir(),
        help="folder for runs and answer keys "
        "(default: $MCP_CANARY_STATE, else ~/.mcp-instructions-canary)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new", help="start a run with fresh marker words")
    s = sub.add_parser("serve", help="run the MCP server (stdio unless --http)")
    s.add_argument(
        "--name", default="canary", help="server name (default: %(default)s)"
    )
    s.add_argument(
        "--http",
        metavar="HOST:PORT",
        type=host_port,
        help="serve Streamable HTTP instead of stdio",
    )
    p = sub.add_parser("prompt", help="print the prompt to give the model")
    p.add_argument("--name", default="canary", help="the server's name in the client")
    g = sub.add_parser("grade", help="grade the model's answer")
    g.add_argument(
        "answer", nargs="?", type=Path, help="file with the answer (default: stdin)"
    )
    sub.add_parser("show", help="print this run's instructions text")
    a = ap.parse_args(argv)

    if a.cmd == "new":
        key = save_new_run(a.state)
        print(f"Run {key.run_id} started in {a.state}.")
        print("Restart the client (or reconnect the server) so it loads the new words.")
    elif a.cmd == "serve":
        serve(a.state, a.name, a.http)
    elif a.cmd == "prompt":
        print(PROMPT.format(name=a.name))
    elif a.cmd == "grade":
        key, run = current_run(a.state)
        if not a.answer and sys.stdin.isatty():
            print(
                "Paste the model's answer, then press Enter and Ctrl-D "
                "(on Windows, Ctrl-Z and Enter).",
                file=sys.stderr,
            )
        try:
            data = a.answer.read_bytes() if a.answer else sys.stdin.buffer.read()
            answer = read_answer(data)
        except (OSError, UnicodeDecodeError) as e:
            sys.exit(f"Can't read the answer{' file' if a.answer else ''}: {e}")
        try:  # a copy for the record; grading doesn't depend on it
            save_answer(run, answer)
        except OSError as e:
            print(f"canary: can't save the answer to {run}: {e}", file=sys.stderr)
        print(grade(answer, key, run))
    elif a.cmd == "show":
        key, _ = current_run(a.state)
        print(instructions_text(key))


if __name__ == "__main__":
    main()
