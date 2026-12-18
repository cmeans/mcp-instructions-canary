"""Layout and grading. None of this needs the MCP SDK."""

from __future__ import annotations

import argparse
import io
import itertools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import canary


@pytest.fixture
def key() -> canary.Key:
    return canary.new_key()


def test_every_word_ends_at_its_position(key: canary.Key) -> None:
    for text, markers, length in (
        (canary.instructions_text(key), key.instructions, canary.INSTRUCTIONS_LENGTH),
        (canary.description_text(key), key.description, canary.DESCRIPTION_LENGTH),
    ):
        assert len(text) == length
        assert text.isascii()
        for pos, word in markers.items():
            assert text[:pos].endswith(word)
            assert word not in text[: pos - 1]


def test_words_are_fresh_and_distinct() -> None:
    a, b = canary.new_key(), canary.new_key()
    words_a = {a.control, *a.instructions.values(), *a.description.values()}
    assert len(words_a) == 1 + len(a.instructions) + len(a.description)
    assert words_a.isdisjoint({b.control, *b.instructions.values()})


def test_key_round_trips(key: canary.Key) -> None:
    assert canary.Key.from_json(key.to_json()) == key


def _answer(key: canary.Key, cut: int, control: bool = True, desc_cut: int = 0) -> str:
    """An answer listing every whole word that cuts at `cut` (instructions)
    and `desc_cut` (the tool description) keep."""
    kept = canary.words(canary.instructions_text(key)[:cut])
    kept |= canary.words(canary.description_text(key)[:desc_cut])
    found = [
        w for w in [*key.instructions.values(), *key.description.values()] if w in kept
    ]
    return "\n".join(found + ([key.control] if control else []))


@pytest.mark.parametrize(
    ("cut", "low", "high"),
    [
        (150, 150, 1000),
        (2048, 2048, 2072),
        (4096, 4096, 4120),
        (4100, 4096, 4120),
        (8192, 8192, 8216),
        (32999, 32792, 33000),
    ],
)
def test_a_cut_is_pinned_between_two_words(
    key: canary.Key, cut: int, low: int, high: int
) -> None:
    r = canary.read_positions(canary.words(_answer(key, cut)), key.instructions)
    assert (r.low, r.high, r.consistent) == (low, high, True)
    status, _ = canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")
    assert status == "partial"


def test_everything_delivered_is_yes(key: canary.Key) -> None:
    r = canary.read_positions(
        canary.words(_answer(key, canary.INSTRUCTIONS_LENGTH)), key.instructions
    )
    assert canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")[0] == "yes"


def test_a_skipped_word_is_not_read_as_a_cut(key: canary.Key) -> None:
    words = list(key.instructions.values())
    r = canary.read_positions(set(words[:3] + words[4:]), key.instructions)
    assert not r.consistent
    assert (
        canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")[0] == "unknown"
    )


def test_grade_says_no_only_with_the_control_word(
    key: canary.Key, tmp_path: Path
) -> None:
    assert "instructions.delivered: no" in canary.grade(key.control, key, tmp_path)
    assert "instructions.delivered: unknown" in canary.grade(
        "nothing here", key, tmp_path
    )


def test_grade_reports_a_partial_cut(key: canary.Key, tmp_path: Path) -> None:
    out = canary.grade(_answer(key, 4096, control=False), key, tmp_path)
    assert "instructions.delivered: partial" in out
    assert "keeps the first 4,096 to 4,119 characters" in out
    assert "No traffic logged" in out


def test_words_are_matched_whole_and_in_any_case(key: canary.Key) -> None:
    first = key.instructions[min(key.instructions)]
    r = canary.read_positions(canary.words(first.upper()), key.instructions)
    assert r.seen == [min(key.instructions)]
    r = canary.read_positions(canary.words(first[:-1]), key.instructions)
    assert r.seen == []


def test_the_last_word_ends_each_text(key: canary.Key) -> None:
    assert max(key.instructions) == canary.INSTRUCTIONS_LENGTH
    assert max(key.description) == canary.DESCRIPTION_LENGTH


@pytest.mark.parametrize("cut", [0, 100, 149])
def test_a_cut_before_the_first_word_says_how_little(key: canary.Key, cut: int) -> None:
    r = canary.read_positions(canary.words(_answer(key, cut)), key.instructions)
    status, sentence = canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")
    assert status == "no"
    assert "fewer than 150 characters" in sentence


def test_no_gap_between_words_is_wider_than_the_readme_says() -> None:
    for positions in (canary.INSTRUCTION_POSITIONS, canary.DESCRIPTION_POSITIONS):
        assert max(b - a for a, b in itertools.pairwise(positions)) <= 4744


@pytest.mark.parametrize(
    ("desc_cut", "expected"),
    [
        (9000, "cut after at least 8,216 and fewer than 10,240 characters"),
        (10240, "every marker word reached the model (all 10,240 characters)"),
        (0, "not seen"),
    ],
)
def test_grade_reads_the_tool_description(
    key: canary.Key, tmp_path: Path, desc_cut: int, expected: str
) -> None:
    out = canary.grade(_answer(key, 4096, desc_cut=desc_cut), key, tmp_path)
    line = next(x for x in out.splitlines() if x.startswith("Tool description"))
    assert expected in line


def test_traffic_summary_counts_each_kind_of_request(tmp_path: Path) -> None:
    rows = [
        {"method": "initialize", "protocol": "2025-06-18", "client": "c 1"},
        {"method": "tools/list", "protocol": None, "client": ""},
        {"method": "tools/list", "protocol": None, "client": ""},
    ]
    (tmp_path / "traffic.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows) + "not json\n"
    )
    assert canary.traffic_summary(tmp_path) == [
        "initialize  protocol 2025-06-18  client c 1  (1x)",
        "tools/list  protocol -  client -  (2x)",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("127.0.0.1:8000", ("127.0.0.1", 8000)),
        ("[::1]:8000", ("::1", 8000)),
        (":9000", ("127.0.0.1", 9000)),
    ],
)
def test_host_port(text: str, expected: tuple[str, int]) -> None:
    assert canary.host_port(text) == expected


@pytest.mark.parametrize("text", ["127.0.0.1", "host:", "host:http", "host:70000"])
def test_host_port_refuses(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        canary.host_port(text)


@pytest.mark.parametrize(
    "data",
    [
        "Marker word budibudop".encode("utf-16"),  # PowerShell 5.1's `>`
        "Marker word budibudop".encode("utf-16-be").join([b"\xfe\xff", b""]),
        b"\xef\xbb\xbfMarker word budibudop",
        b"Marker word budibudop",
    ],
)
def test_read_answer_decodes_common_encodings(data: bytes) -> None:
    assert canary.read_answer(data) == "Marker word budibudop"


def test_state_folder_expands_tilde(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MCP_CANARY_STATE", "~/from-env")
    assert canary.default_state_dir() == tmp_path / "from-env"
    canary.main(["--state", "~/from-flag", "new"])
    assert (tmp_path / "from-flag" / "current").exists()


def test_grade_exits_cleanly_on_a_missing_answer_or_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    canary.main(["--state", str(tmp_path), "new"])
    with pytest.raises(SystemExit, match="Can't read the answer file"):
        canary.main(["--state", str(tmp_path), "grade", str(tmp_path / "nope.txt")])
    (tmp_path / "current").write_text("gone")
    with pytest.raises(SystemExit, match="current run's key is missing"):
        canary.main(["--state", str(tmp_path), "grade", str(tmp_path / "nope.txt")])


def test_an_empty_or_unreadable_log_reads_as_no_traffic(tmp_path: Path) -> None:
    (tmp_path / "traffic.jsonl").write_text("")
    assert "No traffic logged" in canary.traffic_summary(tmp_path)[0]
    (tmp_path / "traffic.jsonl").unlink()
    (tmp_path / "traffic.jsonl").mkdir()
    assert "No traffic logged" in canary.traffic_summary(tmp_path)[0]


def _refuse(*args: object) -> None:
    raise PermissionError("no")


def test_grade_still_grades_when_it_cant_save_the_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    canary.main(["--state", str(tmp_path), "new"])
    monkeypatch.setattr(canary, "save_answer", _refuse)
    answer = tmp_path / "a.txt"
    answer.write_text("nothing \u2192 here", encoding="utf-8")
    canary.main(["--state", str(tmp_path), "grade", str(answer)])
    out, err = capsys.readouterr()
    assert "canimcp instructions.delivered:" in out
    assert "can't save the answer" in err


def test_grade_exits_cleanly_on_truncated_utf16(tmp_path: Path) -> None:
    canary.main(["--state", str(tmp_path), "new"])
    answer = tmp_path / "a.txt"
    answer.write_bytes(b"\xff\xfeM\x00a")
    with pytest.raises(SystemExit, match="Can't read the answer file"):
        canary.main(["--state", str(tmp_path), "grade", str(answer)])


def test_grade_keeps_every_answer(tmp_path: Path) -> None:
    key = canary.save_new_run(tmp_path)
    answer = tmp_path / "a.txt"
    for text in ("first", "second"):
        answer.write_text(text)
        canary.main(["--state", str(tmp_path), "grade", str(answer)])
    run = tmp_path / "runs" / key.run_id
    assert (run / "answer-1.txt").read_text() == "first"
    assert (run / "answer-2.txt").read_text() == "second"


@pytest.mark.parametrize(
    "damaged",
    ["", "{", "[]", "{}", '{"run_id": "x"}', b"\xff\xfe"],
)
@pytest.mark.parametrize("command", ["grade", "show"])
def test_a_damaged_key_exits_cleanly(
    tmp_path: Path, damaged: str | bytes, command: str
) -> None:
    key = canary.save_new_run(tmp_path)
    path = tmp_path / "runs" / key.run_id / "key.json"
    path.write_bytes(damaged if isinstance(damaged, bytes) else damaged.encode())
    with pytest.raises(SystemExit, match=r"key is damaged .*key\.json.*canary\.py new"):
        canary.main(["--state", str(tmp_path), command])


@pytest.mark.parametrize(
    "change",
    [
        {"instructions": []},
        {"instructions": {}},
        {"description": {}},
        {"instructions": {"5": "x"}},  # doesn't fit at its position
        {"description": {"150": "x" * 200}},
        {"control": ["x"]},
    ],
)
def test_a_key_that_cant_be_served_is_damaged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], change: dict
) -> None:
    key = canary.save_new_run(tmp_path)
    path = tmp_path / "runs" / key.run_id / "key.json"
    path.write_text(json.dumps({**json.loads(key.to_json()), **change}))
    with pytest.raises(SystemExit, match="key is damaged"):
        canary.run_to_serve(tmp_path)
    assert "serving" not in capsys.readouterr().err


def test_a_state_folder_that_cant_be_created_exits_cleanly(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    state = tmp_path / "file" / "state"  # its parent is a file
    with pytest.raises(SystemExit, match="Can't write a run to the state folder"):
        canary.main(["--state", str(state), "new"])
    with pytest.raises(SystemExit, match="No run yet"):
        canary.main(["--state", str(state), "show"])


def test_an_unreadable_current_run_exits_cleanly(tmp_path: Path) -> None:
    show = ["--state", str(tmp_path), "show"]
    key = canary.save_new_run(tmp_path)
    path = tmp_path / "runs" / key.run_id / "key.json"
    path.unlink()
    path.mkdir()  # can't be read as a file
    with pytest.raises(SystemExit, match=r"Can't read .*key\.json.*permissions"):
        canary.main(show)
    (tmp_path / "current").write_bytes(b"\xff\xfe")
    with pytest.raises(SystemExit, match=r"current is damaged: run `canary\.py new`"):
        canary.main(show)
    (tmp_path / "current").unlink()
    (tmp_path / "current").mkdir()
    with pytest.raises(SystemExit, match=r"Can't read .*current.*permissions"):
        canary.main(show)


def test_serve_says_which_run_and_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key, _ = canary.run_to_serve(tmp_path)
    line = f"canary: serving run {key.run_id}"
    out, err = capsys.readouterr()
    assert (out, err) == ("", f"{line} (new run) from {tmp_path}\n")
    assert canary.run_to_serve(tmp_path)[0] == key
    out, err = capsys.readouterr()
    assert (out, err) == ("", f"{line} from {tmp_path}\n")


@pytest.mark.parametrize("terminal", [True, False])
def test_grade_says_how_to_end_a_pasted_answer(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
) -> None:
    canary.save_new_run(tmp_path)
    stdin = io.TextIOWrapper(io.BytesIO(b"nothing"))
    monkeypatch.setattr(stdin, "isatty", lambda: terminal, raising=False)
    monkeypatch.setattr(sys, "stdin", stdin)
    canary.main(["--state", str(tmp_path), "grade"])
    assert ("Ctrl-D" in capsys.readouterr().err) is terminal


def test_grade_decodes_a_piped_answer_like_a_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    key = canary.save_new_run(tmp_path)
    piped = io.TextIOWrapper(io.BytesIO(key.control.encode("utf-16")))
    monkeypatch.setattr(sys, "stdin", piped)
    canary.main(["--state", str(tmp_path), "grade"])
    assert "Control word: seen" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"\xff\xfea")))
    with pytest.raises(SystemExit, match="Can't read the answer: "):
        canary.main(["--state", str(tmp_path), "grade"])


def test_a_log_line_that_isnt_an_object_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "traffic.jsonl").write_text('[]\n5\n{"method": "ping"}\n')
    assert canary.traffic_summary(tmp_path) == ["ping  protocol -  client -  (1x)"]


def test_an_unknown_user_in_the_state_folder_exits_cleanly() -> None:
    with pytest.raises(SystemExit, match="Can't use the state folder ~nosuchuser/x"):
        canary.main(["--state", "~nosuchuser/x", "new"])
