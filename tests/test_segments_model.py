"""The segment file format."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from podcast_mcp.segments.model import (
    SegmentFile,
    is_segment_id,
    parse_segment,
    segment_id_for,
    segment_json,
    segment_kind,
)
from podcast_mcp.util.coded_error import CodedValueError

SHA = "a" * 64
GOLDEN_CONTENT_SHA256 = "1a61bc320f961975cbc0e8c4e0d87fd74cfd5fc7c7d0a365df9f0cdf2b56a9ac"


def _data(**changes: object) -> dict:
    data: dict = {
        "schema_version": 1,
        "id": segment_id_for("Warm Intro"),
        "name": "Warm Intro",
        "kind": "intro",
        "role": "intro",
        "clips": [{"audio": "a.flac", "offset_sec": 0, "duration_sec": 2.5}],
        "media": {"a.flac": {"sha256": SHA, "bytes": 10}},
    }
    data.update(changes)
    return data


def test_id_is_a_slug_plus_a_short_hash_of_the_exact_name() -> None:
    first = segment_id_for("Warm Intro")
    assert first.startswith("warm-intro-")
    assert len(first.rsplit("-", 1)[1]) == 8
    assert segment_id_for("Warm  Intro") != first
    assert segment_id_for("  Warm Intro ") == first


def test_ids_of_names_that_have_a_slug_are_pinned() -> None:
    assert segment_id_for("Warm Intro") == "warm-intro-24d48cba"
    # The slug branch hashes the exact text: composed and decomposed "Café" stay two ids.
    assert segment_id_for("Caf\u00e9") == "cafe-73473dcc"
    assert segment_id_for("Cafe\u0301") == "cafe-c42cc7a1"
    assert segment_id_for("\u30a4\u30f3\u30c8\u30ed Intro") == "intro-f3ea0f07"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("\u30a4\u30f3\u30c8\u30ed", "segment-0b528ed0"),
        ("\U0001f3b5", "segment-bd51e4b3"),
        ("\u0645\u0642\u062f\u0645\u0629", "segment-82b13cbf"),
        ("\u041f\u0440\u0438\u0432\u0435\u0442", "segment-dd679c0b"),
        ("\u65e5\u672c\u8a9e", "segment-77710aed"),
    ],
)
def test_a_name_with_no_latin_letter_gets_a_fallback_id(name: str, expected: str) -> None:
    assert segment_id_for(name) == expected
    assert segment_id_for(f"  {name} ") == expected
    assert is_segment_id(expected)


def test_one_non_latin_name_typed_two_ways_is_one_id() -> None:
    assert segment_id_for("\u304c") == segment_id_for("\u304b\u3099") == "segment-e3b21956"
    assert segment_id_for("\uff72\uff9d\uff84\uff9b") == segment_id_for("\u30a4\u30f3\u30c8\u30ed")


@pytest.mark.parametrize("name", ["\u0661\u0662\u0663", "\u0967"])
def test_a_name_of_non_ascii_digits_alone_is_accepted(name: str) -> None:
    assert segment_id_for(name).startswith("segment-")


def test_the_fallback_hash_is_taken_after_stripping_the_folded_text() -> None:
    assert segment_id_for("\u00a8\u65e5\u672c") == segment_id_for("\u0308\u65e5\u672c")
    assert segment_id_for("\u00a8\u65e5\u672c") == segment_id_for(" \u0308\u65e5\u672c ")


def test_a_fallback_id_differs_from_the_id_of_the_word_segment() -> None:
    assert segment_id_for("segment") == "segment-03e71c6d"
    assert segment_id_for("\u65e5\u672c\u8a9e") != segment_id_for("segment")


@pytest.mark.parametrize(
    "name", ["", "   ", "\u3000", "!!!", "\u200b", "\u3002\u3002\u3002", "\x01", "\u200d"]
)
def test_a_name_with_no_letter_digit_or_symbol_is_refused(name: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        segment_id_for(name)
    assert raised.value.code == "segment_name_invalid"
    assert "from a to z" not in str(raised.value)
    assert "letter, digit or symbol" in str(raised.value)


def test_a_valid_segment_round_trips_through_json() -> None:
    segment = parse_segment(json.dumps(_data()))
    assert parse_segment(segment_json(segment)) == segment
    assert segment.duration_sec == 2.5
    assert segment.transcript_words is None


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_segment(json.dumps(_data(extra=1)))
    assert raised.value.code == "segment_invalid"


@pytest.mark.parametrize("version", [True, 1.0, "1", None, 2])
def test_only_the_integer_one_is_a_known_schema_version(version: object) -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_segment(json.dumps(_data(schema_version=version)))
    assert raised.value.code == "segment_schema_unsupported"
    with pytest.raises(ValidationError):
        SegmentFile.model_validate(_data(schema_version=version))


def test_another_schema_version_is_unsupported() -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_segment(json.dumps(_data(schema_version=2)))
    assert raised.value.code == "segment_schema_unsupported"


@pytest.mark.parametrize("raw", ["not json", "[1]"])
def test_unreadable_json_is_invalid(raw: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        parse_segment(raw)
    assert raised.value.code == "segment_invalid"


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "jingle"},
        {"version": 0},
        {"clips": []},
        {"id": "Bad Id"},
        {"clips": [{"audio": "missing.flac", "offset_sec": 0, "duration_sec": 1}]},
        {"clips": [{"audio": "a.flac", "offset_sec": -1, "duration_sec": 1}]},
        {"clips": [{"audio": "a.flac", "offset_sec": 0, "duration_sec": 0}]},
        {"media": {"../a.flac": {"sha256": SHA, "bytes": 1}}},
        {"media": {"a.flac": {"sha256": "xyz", "bytes": 1}}},
        {"media": {"segment.json": {"sha256": SHA, "bytes": 1}}},
    ],
)
def test_invalid_segments_are_refused(changes: dict) -> None:
    with pytest.raises((CodedValueError, ValidationError)):
        parse_segment(json.dumps(_data(**changes)))


def test_transcript_words_are_validated() -> None:
    words = [{"text": "hello", "start": 0.1, "end": 0.4}]
    assert parse_segment(json.dumps(_data(transcript_words=words))).transcript_words
    backwards = [{"text": "hello", "start": 0.5, "end": 0.4}]
    with pytest.raises(CodedValueError):
        parse_segment(json.dumps(_data(transcript_words=backwards)))


def test_content_hash_ignores_name_and_version_but_not_audio_or_layout() -> None:
    base = SegmentFile.model_validate(_data())
    renamed = SegmentFile.model_validate(_data(name="Other", id=segment_id_for("Other"), version=3))
    other_audio = SegmentFile.model_validate(
        _data(media={"a.flac": {"sha256": "b" * 64, "bytes": 10}})
    )
    other_layout = SegmentFile.model_validate(_data(fader_db=-3.0))
    assert renamed.content_sha256 == base.content_sha256
    assert other_audio.content_sha256 != base.content_sha256
    assert other_layout.content_sha256 != base.content_sha256


def test_segment_kind_names_the_five_kinds() -> None:
    assert segment_kind("sting") == "sting"
    with pytest.raises(CodedValueError) as raised:
        segment_kind("jingle")
    assert raised.value.code == "segment_kind_invalid"


def test_content_hash_is_pinned() -> None:
    """A field added to the model changes every stored hash: this fails until that is a choice."""
    segment = SegmentFile.model_validate(_data())
    assert segment.content_sha256 == GOLDEN_CONTENT_SHA256


@pytest.mark.parametrize("name", ["\u65e5\ud800", "a\ud800", "\ud800 b", "\ud800"])
def test_a_name_with_a_lone_surrogate_is_refused_with_a_code(name: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        segment_id_for(name)
    assert raised.value.code == "segment_name_invalid"


@pytest.mark.parametrize("name", ["Warm\x00Intro", "\x00", "\x00\x01"])
def test_a_name_with_a_nul_is_refused_with_a_code(name: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        segment_id_for(name)
    assert raised.value.code == "segment_name_invalid"
    assert "NUL" in str(raised.value)
