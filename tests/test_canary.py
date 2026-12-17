"""Layout and grading. None of this needs the MCP SDK."""

from __future__ import annotations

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


def _answer(key: canary.Key, cut: int, control: bool = True) -> str:
    """What a model sees, as an answer: every word a cut at `cut` keeps."""
    text = canary.instructions_text(key)[:cut]
    words = [w for w in key.instructions.values() if w in text]
    return "\n".join(words + ([key.control] if control else []))


@pytest.mark.parametrize(
    ("cut", "low", "high"),
    [(2048, 2048, 2072), (4096, 4096, 4120), (4100, 4096, 4120), (8192, 8192, 8216)],
)
def test_a_cut_is_pinned_between_two_words(
    key: canary.Key, cut: int, low: int, high: int
) -> None:
    r = canary.read_positions(
        _answer(key, cut), key.instructions, canary.INSTRUCTIONS_LENGTH
    )
    assert (r.low, r.high, r.consistent) == (low, high, True)
    status, _ = canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")
    assert status == "partial"


def test_everything_delivered_is_yes(key: canary.Key) -> None:
    r = canary.read_positions(
        _answer(key, canary.INSTRUCTIONS_LENGTH),
        key.instructions,
        canary.INSTRUCTIONS_LENGTH,
    )
    assert canary.describe(r, canary.INSTRUCTIONS_LENGTH, "Instructions")[0] == "yes"


def test_a_skipped_word_is_not_read_as_a_cut(key: canary.Key) -> None:
    words = list(key.instructions.values())
    r = canary.read_positions(
        "\n".join(words[:3] + words[4:]), key.instructions, canary.INSTRUCTIONS_LENGTH
    )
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
    r = canary.read_positions(
        first.upper(), key.instructions, canary.INSTRUCTIONS_LENGTH
    )
    assert r.seen == [min(key.instructions)]
    r = canary.read_positions(first[:-1], key.instructions, canary.INSTRUCTIONS_LENGTH)
    assert r.seen == []
