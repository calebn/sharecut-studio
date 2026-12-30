from __future__ import annotations

import json
import random
import struct
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import ripple_delete_range
from podcast_mcp.engines.transcript_sync import (
    apply_source_transcript_removes,
    words_follow_clips,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.stored_transcripts import (
    COLUMNS,
    TIME_FIELDS,
    WORDS_FORMAT,
    ArchivedRun,
    Column,
    Kind,
    ObjectRef,
    StoredWordsError,
    check_columns_cover,
    decode_rows,
    encode_rows,
    pack_transcript,
    pack_words,
    unpack_words,
)
from podcast_mcp.models.timeline import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    Transcript,
    TranscriptWord,
)

STATUSES = (None, "audible", "bleed", "quiet")
SOURCES = ("asr", "person", "agent", "auto", "unknown")


def _bits(value: float | None) -> bytes | None:
    return None if value is None else struct.pack("<d", value)


def _fingerprint(word: TranscriptWord) -> tuple[Any, ...]:
    """Every field with floats as their raw 8 bytes, so -0.0 differs from 0.0."""
    out: list[Any] = []
    for name in TranscriptWord.model_fields:
        value = getattr(word, name)
        if isinstance(value, float):
            out.append(_bits(value))
        elif isinstance(value, tuple):
            out.append(tuple(_bits(v) for v in value))
        else:
            out.append(value)
    return tuple(out)


def _maybe(rng: random.Random, make: Any, p: float = 0.5) -> Any:
    return make() if rng.random() < p else None


def _random_word(rng: random.Random, start: float) -> TranscriptWord:
    return TranscriptWord(
        text=rng.choice(["hello", "wörld", "", "a,b", 'quote"s', "\u2603", "x" * 40]),
        start=rng.choice([start, -0.0, 0.0, start + 1e-9]),
        end=start + rng.choice([0.2, 0.0, -0.0, 1e-7]),
        confidence=_maybe(rng, lambda: rng.choice([0.0, -0.0, 1.0, rng.random()])),
        segment_avg_logprob=_maybe(rng, lambda: -rng.random()),
        segment_no_speech_prob=_maybe(rng, rng.random),
        segment_compression_ratio=_maybe(rng, lambda: rng.uniform(1, 3)),
        suppressed=rng.random() < 0.3,
        audibility_status=rng.choice(STATUSES),
        dominant_track=_maybe(rng, lambda: rng.choice(["host", "guest"])),
        speaker_match_track=_maybe(rng, lambda: rng.choice(["host", "guest"])),
        speaker_match_score=_maybe(rng, rng.random),
        suspect_hallucination=rng.random() < 0.2,
        alignment_score=_maybe(rng, rng.random),
        trimmed_from=_maybe(rng, lambda: (start - 0.1, start + 0.4)),
        snapped_from=_maybe(rng, lambda: rng.choice([0.0, -0.0, start - 0.01])),
        timing_edited=rng.random() < 0.2,
        overlong=rng.random() < 0.2,
        ignored=rng.random() < 0.2,
        audibility_locked=rng.random() < 0.2,
        text_source=rng.choice(SOURCES),
    )


def _random_transcript_parts(
    rng: random.Random,
) -> tuple[list[TranscriptWord], list[ArchivedTranscriptWord]]:
    total = rng.randrange(0, 40)
    words = [_random_word(rng, index * 0.5) for index in range(total)]
    cut = sorted(rng.sample(range(total), rng.randrange(0, total + 1))) if total else []
    active = [w for i, w in enumerate(words) if i not in cut]
    archived = [ArchivedTranscriptWord(ordinal=i, word=words[i]) for i in cut]
    if rng.random() < 0.3:
        rng.shuffle(archived)
    return active, archived


def test_every_word_field_has_one_column() -> None:
    assert [c.name for c in COLUMNS] == list(dict.fromkeys(c.name for c in COLUMNS)), (
        "a field appears twice"
    )
    assert {c.name for c in COLUMNS} == set(TranscriptWord.model_fields)
    assert len(TranscriptWord.model_fields) == 21
    assert set(TIME_FIELDS) <= {c.name for c in COLUMNS if c.kind is Kind.DENSE}


def test_a_field_without_a_column_fails_the_guard() -> None:
    fields = [*TranscriptWord.model_fields, "brand_new_field"]
    with pytest.raises(RuntimeError, match="brand_new_field"):
        check_columns_cover(fields)
    short = [c for c in COLUMNS if c.name != "ignored"]
    with pytest.raises(RuntimeError, match="ignored"):
        check_columns_cover(TranscriptWord.model_fields, short)
    twice: list[Column] = [*COLUMNS, COLUMNS[0]]
    with pytest.raises(RuntimeError):
        check_columns_cover(TranscriptWord.model_fields, twice)


@pytest.mark.parametrize("seed", range(60))
def test_random_words_and_archive_round_trip_bit_exactly(seed: int) -> None:
    rng = random.Random(seed)
    active, archived = _random_transcript_parts(rng)

    packed = pack_words(active, archived)
    again, again_archived = unpack_words(packed.data, packed.archived, count=packed.ref.count)

    assert [_fingerprint(w) for w in again] == [_fingerprint(w) for w in active]
    assert [(a.ordinal, _fingerprint(a.word)) for a in again_archived] == [
        (a.ordinal, _fingerprint(a.word)) for a in archived
    ]
    assert pack_words(again, again_archived).data == packed.data
    assert pack_words(again, again_archived).archived == packed.archived


def test_negative_zero_survives_in_every_float_column() -> None:
    word = TranscriptWord(
        text="z",
        start=-0.0,
        end=-0.0,
        confidence=-0.0,
        segment_avg_logprob=-0.0,
        snapped_from=-0.0,
        trimmed_from=(-0.0, -0.0),
    )
    plain = word.model_copy(
        update={
            "start": 0.0,
            "end": 0.0,
            "confidence": 0.0,
            "segment_avg_logprob": 0.0,
            "snapped_from": 0.0,
            "trimmed_from": (0.0, 0.0),
        }
    )
    packed = pack_words([word, plain], [])
    first, second = unpack_words(packed.data, [])[0]
    assert _fingerprint(first) == _fingerprint(word)
    assert _fingerprint(second) == _fingerprint(plain)
    assert _fingerprint(first) != _fingerprint(second)


def test_all_flags_none_confidence_and_trimmed_from_tuple() -> None:
    word = TranscriptWord(
        text="t",
        start=1.0,
        end=2.0,
        confidence=None,
        suppressed=True,
        suspect_hallucination=True,
        timing_edited=True,
        overlong=True,
        ignored=True,
        audibility_locked=True,
        trimmed_from=(0.9, 2.1),
        text_source="person",
    )
    words, _ = unpack_words(pack_words([word], []).data, [])
    assert words[0] == word
    assert isinstance(words[0].trimmed_from, tuple)
    assert words[0].confidence is None


def test_all_default_columns_are_left_out_and_key_order_is_fixed() -> None:
    plain = [TranscriptWord(text="a", start=0.0, end=1.0), TranscriptWord(text="b", start=1, end=2)]
    document = json.loads(pack_words(plain, []).data)
    assert list(document) == ["format", "count", "text", "start", "end"]
    assert document["format"] == WORDS_FORMAT
    rich = pack_words([plain[0].model_copy(update={"suppressed": True, "confidence": 0.5})], [])
    assert list(json.loads(rich.data)) == [
        "format",
        "count",
        "text",
        "start",
        "end",
        "confidence",
        "sparse",
    ]


def test_runs_hold_repeated_segment_metrics() -> None:
    words = [
        TranscriptWord(
            text=str(i), start=i, end=i + 0.5, segment_avg_logprob=-0.2 if i < 3 else None
        )
        for i in range(5)
    ]
    document = json.loads(pack_words(words, []).data)
    assert document["runs"] == {"segment_avg_logprob": [[-0.2, 3], [None, 2]]}


def test_rows_and_models_give_the_same_bytes() -> None:
    word = TranscriptWord(text="a", start=1, end=2, confidence=0.5, text_source="agent")
    raw = {"text": "a", "start": 1, "end": 2.0, "confidence": 0.5, "text_source": "agent"}
    assert encode_rows([raw]) == encode_rows([word.__dict__]) == pack_words([word], []).data


def test_non_finite_time_is_refused_and_non_finite_score_is_null() -> None:
    with pytest.raises(StoredWordsError):
        encode_rows([{"text": "a", "start": float("nan"), "end": 1.0}])
    data = encode_rows([{"text": "a", "start": 0.0, "end": 1.0, "confidence": float("inf")}])
    assert unpack_words(data, [])[0][0].confidence is None


def test_a_cut_leaves_the_word_blob_byte_identical() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(30)]
    transcript = Transcript(track_id="host", words=words)
    project = EpisodeProject.create("cut", "/tmp/cut-project")
    project.transcript_data.per_track = [transcript]
    before = pack_transcript(transcript)

    apply_source_transcript_removes(project, {"host": [(2.0, 4.1), (9.0, 9.2)]})
    cut = pack_transcript(project.transcript_data.per_track[0])
    assert len(project.transcript_data.per_track[0].words) < 30
    assert cut.data == before.data
    assert cut.ref == before.ref
    assert cut.archived and cut.archived != before.archived

    apply_source_transcript_removes(project, {"host": [(5.0, 5.3)]})
    again = pack_transcript(project.transcript_data.per_track[0])
    assert again.data == before.data

    restored_words, restored_archive = unpack_words(again.data, again.archived)
    assert len(restored_words) + len(restored_archive) == 30


def test_restoring_cut_words_leaves_the_word_blob_byte_identical() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(30)]
    transcript = Transcript(track_id="host", words=words)
    project = EpisodeProject.create("restore", "/tmp/restore-project")
    project.timeline.tracks.append(
        Track(id="host", label="host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/h.wav"))
    )
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0)
    ]
    project.transcript_data.per_track = [transcript]
    before = pack_transcript(transcript)

    whole, project.timeline.clips = project.timeline.clips, []
    apply_source_transcript_removes(project, {"host": [(2.0, 4.1)]})
    assert pack_transcript(project.transcript_data.per_track[0]).archived
    project.timeline.clips = whole
    with words_follow_clips(project, {"host"}):
        pass  # every clip still plays: only the words come back

    restored = pack_transcript(project.transcript_data.per_track[0])
    assert restored.data == before.data
    assert restored.archived == ()
    assert not project.transcript_data.per_track[0].archived_words


def test_a_ripple_cut_leaves_the_word_blob_byte_identical() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(30)]
    transcript = Transcript(track_id="host", words=words)
    project = EpisodeProject.create("ripple", "/tmp/ripple-project")
    project.timeline.tracks.append(
        Track(id="host", label="host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/h.wav"))
    )
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=16.0, timeline_start=0.0)
    ]
    project.timeline.duration_sec = 16.0
    project.transcript_data.per_track = [transcript]
    before = pack_transcript(transcript)

    removal = RippleRemoval.of([TrackExtent("host", 2.0, 4.0)])
    ripple_delete_range(project, removal, defaults=dict(load_defaults()))

    after_transcript = project.transcript_data.per_track[0]
    assert after_transcript.archived_words
    after = pack_transcript(after_transcript)
    assert after.data == before.data
    assert after.ref.sha256 == before.ref.sha256


def test_editing_a_word_changes_only_that_blob() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(5)]
    transcript = Transcript(track_id="host", words=words)
    other = Transcript(track_id="guest", words=[words[0].model_copy()])
    first, other_first = pack_transcript(transcript), pack_transcript(other)
    transcript.words[2] = transcript.words[2].model_copy(update={"text": "fixed"})
    second = pack_transcript(transcript)
    assert second.data != first.data
    assert pack_transcript(other).data == other_first.data


def test_pack_is_memoized_until_the_words_or_the_archive_change() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(6)]
    transcript = Transcript(track_id="host", words=words)
    first = pack_transcript(transcript)
    assert pack_transcript(transcript) is first

    transcript.words[0].text = "changed"
    changed = pack_transcript(transcript)
    assert changed is not first
    assert pack_transcript(transcript) is changed

    moved = transcript.words[1]
    transcript.archived_words.append(ArchivedTranscriptWord(ordinal=99, word=moved))
    archived = pack_transcript(transcript)
    assert archived is not changed
    assert archived.archived == (ArchivedRun(slot=6, ordinal=99, length=1),)
    assert archived.data != changed.data


def test_archive_runs_join_consecutive_slots_and_keep_list_order() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(8)]
    archived = [ArchivedTranscriptWord(ordinal=i, word=words[i]) for i in (1, 2, 3, 6)]
    active = [words[i] for i in (0, 4, 5, 7)]
    packed = pack_words(active, archived)
    assert packed.archived == (ArchivedRun(1, 1, 3), ArchivedRun(6, 6, 1))
    assert [(a.ordinal, a.word.text) for a in unpack_words(packed.data, packed.archived)[1]] == [
        (1, "w1"),
        (2, "w2"),
        (3, "w3"),
        (6, "w6"),
    ]


def test_repeated_and_gapped_ordinals_round_trip() -> None:
    words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(5)]
    archived = [
        ArchivedTranscriptWord(ordinal=7, word=words[3]),
        ArchivedTranscriptWord(ordinal=2, word=words[4]),
        ArchivedTranscriptWord(ordinal=2, word=words[0]),
    ]
    packed = pack_words(words[1:3], archived)
    active, again = unpack_words(packed.data, packed.archived)
    assert [w.text for w in active] == ["w1", "w2"]
    assert [(a.ordinal, a.word.text) for a in again] == [(7, "w3"), (2, "w4"), (2, "w0")]


def test_ref_names_the_sha256_of_the_bytes() -> None:
    import hashlib

    packed = pack_words([TranscriptWord(text="a", start=0, end=1)], [])
    assert packed.ref == ObjectRef(sha256=hashlib.sha256(packed.data).hexdigest(), count=1)
    with pytest.raises(ValueError):
        ObjectRef(sha256="NOT-A-HASH", count=1)


def _blob(**overrides: Any) -> bytes:
    document: dict[str, Any] = {
        "format": WORDS_FORMAT,
        "count": 3,
        "text": ["a", "b", "c"],
        "start": [0.0, 1.0, 2.0],
        "end": [0.5, 1.5, 2.5],
    }
    document.update(overrides)
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    "blob",
    [
        b"not json",
        b"[]",
        _blob(format="words/0"),
        _blob(count=-1),
        _blob(count=True),
        _blob(count=10**9),
        _blob(text=["a", "b"]),
        _blob(start=[0.0, 1.0, "x"]),
        _blob(start=[0.0, 1.0, float("nan")]),
        _blob(start=[0.0, 1.0, 10**400]),
        _blob(confidence=[0.5, 10**400, None]),
        _blob(extra=[1]),
        _blob(runs={"segment_avg_logprob": [[0.1, 2]]}),
        _blob(runs={"segment_avg_logprob": [[0.1, 4]]}),
        _blob(runs={"segment_avg_logprob": [[0.1, 0], [0.2, 3]]}),
        _blob(runs={"segment_avg_logprob": [[0.1, 10**12]]}),
        _blob(runs={"text": [["x", 3]]}),
        _blob(sparse={"suppressed": [[3, True]]}),
        _blob(sparse={"suppressed": [[1, True], [1, True]]}),
        _blob(sparse={"suppressed": [[0, 1]]}),
        _blob(sparse={"text_source": [[0, "bogus"]]}),
        _blob(sparse={"trimmed_from": [[0, [1.0]]]}),
    ],
)
def test_malformed_blobs_are_refused_before_expanding(blob: bytes) -> None:
    with pytest.raises(StoredWordsError) as caught:
        unpack_words(blob, [])
    assert caught.value.code == "project_unreadable"


def test_a_huge_run_length_is_refused_without_allocating() -> None:
    blob = _blob(runs={"segment_avg_logprob": [[0.1, 2**62]]})
    with pytest.raises(StoredWordsError):
        decode_rows(blob)


def test_the_ref_count_must_match_the_blob() -> None:
    with pytest.raises(StoredWordsError):
        unpack_words(_blob(), [], count=4)


@pytest.mark.parametrize(
    "runs",
    [
        [(0, 0, 4)],
        [(-1, 0, 1)],
        [(2, 0, 2)],
        [(0, 0, 2), (1, 5, 2)],
        [(0, -1, 1)],
        [(0, 0, 0)],
        [(0, 0)],
        [(0.5, 0, 1)],
    ],
)
def test_bad_archive_ranges_are_refused(runs: list[Any]) -> None:
    with pytest.raises(StoredWordsError):
        unpack_words(_blob(), runs)


def test_decode_rows_fast_paths_preserve_negative_zero_unicode_and_errors() -> None:
    from podcast_mcp.models.stored_transcripts import COMBINED, unpack_combined

    # Consecutive 0.0 / -0.0 float runs must stay distinct (-0.0 sign bit preserved).
    words = [
        TranscriptWord(
            text="wörld",
            start=0.0,
            end=0.5,
            confidence=0.9,
            segment_avg_logprob=0.0,
        ),
        TranscriptWord(
            text="😀",
            start=0.5,
            end=1.0,
            confidence=0.8,
            segment_avg_logprob=-0.0,
        ),
    ]
    packed_w = pack_words(words, [])
    decoded_w, _ = unpack_words(packed_w.data, packed_w.archived, count=packed_w.ref.count)
    assert [_fingerprint(w) for w in decoded_w] == [_fingerprint(w) for w in words]

    # Combined rows without and with source_id preserve exact fields and repeated string runs.
    combined_no_src = {
        "format": COMBINED.format,
        "count": 3,
        "text": ["wörld", "there", "again"],
        "start": [0, 1.0, 2.0],
        "end": [0.5, 1.5, 2.5],
        "runs": {
            "track_id": [["host", 1], ["host", 1], ["guest", 1]],
            "speaker": [["Host", 2], ["Guest", 1]],
        },
    }
    res_no_src = unpack_combined(json.dumps(combined_no_src).encode(), count=3)
    assert [
        (u.track_id, u.source_id, u.speaker, u.text, u.start) for u in res_no_src.utterances
    ] == [
        ("host", None, "Host", "wörld", 0.0),
        ("host", None, "Host", "there", 1.0),
        ("guest", None, "Guest", "again", 2.0),
    ]

    combined_with_src = {
        **combined_no_src,
        "runs": {**combined_no_src["runs"], "source_id": [["s1", 2], [None, 1]]},
    }
    res_with_src = unpack_combined(json.dumps(combined_with_src).encode(), count=3)
    assert [u.source_id for u in res_with_src.utterances] == ["s1", "s1", None]

    # Bad sparse confidence/bool coercion is refused cleanly.
    with pytest.raises(StoredWordsError):
        unpack_words(_blob(confidence=[0.5, True, None]), [])


def _reference_ident(value: Any) -> Any:
    if isinstance(value, float):
        return ("f", value.hex())
    if isinstance(value, tuple):
        return tuple(_reference_ident(item) for item in value)
    return value


def _reference_encode_rows(rows: list[dict[str, Any]], table: Any) -> bytes:
    document: dict[str, Any] = {"format": table.format, "count": len(rows)}
    for column in table.of_kind(Kind.DENSE):
        values = [column.coerce(row.get(column.name, column.default)) for row in rows]
        if column.required or any(
            _reference_ident(v) != _reference_ident(column.default) for v in values
        ):
            document[column.name] = values
    runs: dict[str, Any] = {}
    for column in table.of_kind(Kind.RUNS):
        encoded: list[list[Any]] = []
        previous: Any = None
        for row in rows:
            value = column.coerce(row.get(column.name, column.default))
            ident = _reference_ident(value)
            if encoded and ident == previous:
                encoded[-1][1] += 1
            else:
                encoded.append([list(value) if isinstance(value, tuple) else value, 1])
                previous = ident
        all_default = len(encoded) == 1 and _reference_ident(encoded[0][0]) == _reference_ident(
            column.default
        )
        if rows and (column.required or not all_default):
            runs[column.name] = encoded
    if runs:
        document["runs"] = runs
    sparse: dict[str, Any] = {}
    for column in table.of_kind(Kind.SPARSE):
        pairs = [
            [slot, list(value) if isinstance(value, tuple) else value]
            for slot, row in enumerate(rows)
            if _reference_ident(value := column.coerce(row.get(column.name, column.default)))
            != _reference_ident(column.default)
        ]
        if pairs:
            sparse[column.name] = pairs
    if sparse:
        document["sparse"] = sparse
    return json.dumps(document, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode(
        "ascii"
    )


def test_encode_rows_is_byte_identical_to_reference_across_edge_values() -> None:
    from podcast_mcp.models.stored_transcripts import WORDS, _same_bit_value

    assert not _same_bit_value(0.0, -0.0)
    assert not _same_bit_value(0, 0.0)
    assert not _same_bit_value((0.0, 1.0), (-0.0, 1.0))
    assert _same_bit_value((-0.0, 1.0), (-0.0, 1.0))
    assert _same_bit_value("asr", "asr")
    assert not _same_bit_value(None, False)

    rng = random.Random(7366)
    for _ in range(30):
        rows = [_random_word(rng, idx * 0.5).__dict__ for idx in range(rng.randrange(0, 40))]
        assert encode_rows(rows) == _reference_encode_rows(rows, WORDS)

    edge_rows: list[dict[str, Any]] = [
        {
            "text": "wörld",
            "start": 0,
            "end": -0.0,
            "confidence": -0.0,
            "segment_avg_logprob": 0.0,
            "trimmed_from": (-0.0, 0.0),
            "snapped_from": -0.0,
            "text_source": "asr",
        },
        {
            "text": "😀",
            "start": -0.0,
            "end": 1,
            "confidence": 0.0,
            "segment_avg_logprob": -0.0,
            "trimmed_from": (0.0, -0.0),
            "snapped_from": 0.0,
            "suppressed": True,
            "text_source": "person",
        },
        {
            "text": "inf",
            "start": 1.0,
            "end": 2.0,
            "confidence": float("inf"),
            "snapped_from": float("nan"),
        },
    ]
    assert encode_rows(edge_rows) == _reference_encode_rows(edge_rows, WORDS)


def test_track_list_edits_keep_other_tracks_pack_memo_while_word_attr_and_global_bump_invalidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits.project_copy import adopt_cut_copy, cut_copy
    from podcast_mcp.models import stored_transcripts as stored_mod
    from podcast_mcp.models.transcript import CombinedTranscript, CombinedUtterance
    from podcast_mcp.models.words_revision import (
        bump_combined_revision,
        bump_words_revision,
        set_words,
        word_attr_revision,
        words_revision,
    )

    t0 = Transcript(
        track_id="t0",
        words=[TranscriptWord(text=f"a{i}", start=i * 0.5, end=i * 0.5 + 0.3) for i in range(5)],
    )
    t1 = Transcript(
        track_id="t1",
        words=[TranscriptWord(text=f"b{i}", start=i * 0.5, end=i * 0.5 + 0.3) for i in range(5)],
    )
    p0_first = pack_transcript(t0)
    p1_first = pack_transcript(t1)

    pack_calls = 0
    real_pack_words = stored_mod.pack_words

    def spy_pack_words(words: Any, archived: Any) -> Any:
        nonlocal pack_calls
        pack_calls += 1
        return real_pack_words(words, archived)

    monkeypatch.setattr(stored_mod, "pack_words", spy_pack_words)

    # Splicing or replacing t0's word list bumps global words_revision() but leaves t1 cached.
    rev_before = words_revision()
    attr_before = word_attr_revision()
    t0.words.append(TranscriptWord(text="extra", start=5.0, end=5.3))
    assert words_revision() > rev_before
    assert word_attr_revision() == attr_before
    assert pack_transcript(t1) is p1_first
    assert pack_calls == 0

    # Replacing t0's word list back to the exact base words reuses _packed_base with 0 full packs;
    # changing the word list repacks t0 while leaving t1 cached.
    set_words(t0, list(t0.words[:-1]))
    assert pack_transcript(t1) is p1_first
    assert pack_calls == 0
    assert pack_transcript(t0).data == p0_first.data
    assert pack_calls == 0

    t0.words.append(TranscriptWord(text="extra2", start=5.5, end=5.8))
    assert pack_transcript(t1) is p1_first
    assert pack_calls == 0
    assert pack_transcript(t0).data != p0_first.data
    assert pack_calls == 1

    # cut_copy + adopt_cut_copy preserves untouched t1's memo across a cut on t0.
    project = EpisodeProject.create("iso", "/tmp/iso")
    project.transcript_data.per_track = [t0, t1]
    copy_proj = cut_copy(project)
    set_words(
        copy_proj.transcript_data.per_track[0],
        list(copy_proj.transcript_data.per_track[0].words[:-1]),
    )
    adopt_cut_copy(project, copy_proj)
    assert pack_transcript(project.transcript_data.per_track[1]) is p1_first
    assert pack_calls == 1

    # In-place TranscriptWord attribute edit invalidates ALL transcripts safely.
    project.transcript_data.per_track[0].words[0].suppressed = True
    assert word_attr_revision() > attr_before
    assert pack_transcript(project.transcript_data.per_track[1]) is not p1_first
    assert pack_calls == 2

    # Manual bump_words_revision() also invalidates ALL transcripts safely.
    p1_second = pack_transcript(project.transcript_data.per_track[1])
    assert pack_calls == 2
    bump_words_revision()
    assert pack_transcript(project.transcript_data.per_track[1]) is not p1_second
    assert pack_calls == 3

    # CombinedUtterances follows the same per-list + global-attr isolation rule.
    c0 = CombinedTranscript(
        utterances=[CombinedUtterance(track_id="t0", speaker="A", start=0.0, end=1.0, text="hi")]
    )
    c1 = CombinedTranscript(
        utterances=[CombinedUtterance(track_id="t1", speaker="B", start=0.0, end=1.0, text="yo")]
    )
    pc1 = stored_mod.pack_combined(c1)
    c0.utterances.append(
        CombinedUtterance(track_id="t0", speaker="A", start=1.0, end=2.0, text="next")
    )
    assert stored_mod.pack_combined(c1) is pc1
    c0.utterances[0].text = "edited"
    assert stored_mod.pack_combined(c1) is not pc1
    pc1_after = stored_mod.pack_combined(c1)
    bump_combined_revision()
    assert stored_mod.pack_combined(c1) is not pc1_after


def test_incremental_pack_transcript_parity_and_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.models import stored_transcripts as stored_mod
    from podcast_mcp.models.stored_transcripts import remember_packed
    from podcast_mcp.models.words_revision import set_words

    words = [TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.3) for i in range(12)]
    tr = Transcript(track_id="host", words=words)
    full_pack_words = 0
    real_pack_words = stored_mod.pack_words

    def spy_pack_words(w: Any, a: Any) -> Any:
        nonlocal full_pack_words
        full_pack_words += 1
        return real_pack_words(w, a)

    monkeypatch.setattr(stored_mod, "pack_words", spy_pack_words)

    base_packed = pack_transcript(tr)
    assert full_pack_words == 1

    # Out-of-order archive cuts (5..6 then 1..2) + set_words reuse base without calling pack_words.
    tr.archived_words.extend(
        [
            ArchivedTranscriptWord(ordinal=5, word=words[5]),
            ArchivedTranscriptWord(ordinal=6, word=words[6]),
            ArchivedTranscriptWord(ordinal=1, word=words[1]),
            ArchivedTranscriptWord(ordinal=2, word=words[2]),
        ]
    )
    set_words(tr, [words[i] for i in (0, 3, 4, 7, 8, 9, 10, 11)])
    cut_packed = pack_transcript(tr)
    assert full_pack_words == 1
    assert cut_packed == real_pack_words(tr.words, tr.archived_words)
    assert cut_packed.data == base_packed.data
    assert cut_packed.ref == base_packed.ref
    assert cut_packed.archived == (ArchivedRun(5, 5, 2), ArchivedRun(1, 1, 2))

    # Restore moves (back to original order) also reuse base with 0 pack_words calls.
    tr.archived_words = [ArchivedTranscriptWord(ordinal=2, word=words[2])]
    set_words(tr, [words[i] for i in range(12) if i != 2])
    restored = pack_transcript(tr)
    assert full_pack_words == 1
    assert restored == real_pack_words(tr.words, tr.archived_words)

    # model_copy() isolates _packed_base and preserves == and model_dump().
    fresh = Transcript(
        track_id="host",
        words=[w.model_copy() for w in tr.words],
        archived_words=[
            ArchivedTranscriptWord(ordinal=a.ordinal, word=a.word.model_copy())
            for a in tr.archived_words
        ],
    )
    assert fresh._packed_base is None
    assert tr == fresh
    assert tr.model_dump() == fresh.model_dump()
    copied = tr.model_copy()
    set_words(copied, [copied.words[0].model_copy(update={"text": "edited"}), *copied.words[1:]])
    copied_packed = pack_transcript(copied)
    assert full_pack_words == 2
    assert copied_packed.data != base_packed.data
    assert pack_transcript(tr) == restored
    assert full_pack_words == 2

    # In-place word attribute edit invalidates _packed_base and repacks.
    tr.words[0].suppressed = True
    assert pack_transcript(tr) == real_pack_words(tr.words, tr.archived_words)
    assert full_pack_words == 3

    # Word reorder / insert / delete / replacement invalidates _packed_base cleanly.
    set_words(tr, list(reversed(tr.words)))
    assert pack_transcript(tr) == real_pack_words(tr.words, tr.archived_words)
    assert full_pack_words == 4

    # remember_packed populates _packed_base for contiguous transcripts, ignores gapped ones.
    gapped_tr = Transcript(
        track_id="g",
        words=[words[0], words[2]],
        archived_words=[ArchivedTranscriptWord(ordinal=7, word=words[1])],
    )
    gapped_packed = real_pack_words(gapped_tr.words, gapped_tr.archived_words)
    remember_packed(gapped_tr, gapped_packed)
    assert gapped_tr._packed_base is None
    assert pack_transcript(gapped_tr) == gapped_packed


def test_active_words_with_ordinals_matches_naive_set_probe() -> None:
    def naive(tr: Transcript) -> list[tuple[int, TranscriptWord]]:
        archived = {entry.ordinal for entry in tr.archived_words}
        ordinal = 0
        out: list[tuple[int, TranscriptWord]] = []
        for word in tr.words:
            while ordinal in archived:
                ordinal += 1
            out.append((ordinal, word))
            ordinal += 1
        return out

    words = [TranscriptWord(text=f"w{i}", start=i, end=i + 0.5) for i in range(10)]
    cases = [
        [],
        [0, 1, 2],
        [1, 3, 4, 9],
        [7, 2, 2, 0, 15],
        list(range(10)),
    ]
    for ords in cases:
        tr = Transcript(
            track_id="host",
            words=list(words),
            archived_words=[ArchivedTranscriptWord(ordinal=o, word=words[0]) for o in ords],
        )
        assert tr.active_words_with_ordinals() == naive(tr)


def test_coerce_dense_values_edge_cases() -> None:
    from podcast_mcp.models.stored_transcripts import (
        _coerce_dense_values,
        _optional_float,
        _optional_text,
        _text,
        _time,
    )

    # _text: ASCII fast path, UTF-8 fallback, and invalid inputs.
    assert _coerce_dense_values(["hello", "world"], _text) == ["hello", "world"]
    assert _coerce_dense_values(["hello", "wörld", "😀"], _text) == ["hello", "wörld", "😀"]
    with pytest.raises(StoredWordsError):
        _coerce_dense_values(["ok", "\ud800"], _text)
    with pytest.raises(StoredWordsError):
        _coerce_dense_values(["ok", None], _text)

    # _time: finite floats (incl. -0.0), sum overflow on finite 1e308, int->float, and errors.
    neg_zero = _coerce_dense_values([-0.0, 1.5], _time)
    assert [_bits(v) for v in neg_zero] == [_bits(-0.0), _bits(1.5)]
    assert _coerce_dense_values([1e308, 1e308], _time) == [1e308, 1e308]
    ints = _coerce_dense_values([1, 2.0], _time)
    assert ints == [1.0, 2.0] and all(type(v) is float for v in ints)
    for bad in ([True, 1.0], [float("nan")], [float("inf")], [float("-inf")], ["1.0"]):
        with pytest.raises(StoredWordsError):
            _coerce_dense_values(bad, _time)

    # _optional_float: all-None, finite + None, NaN/inf -> None, 1e308 overflow, int, bool error.
    assert _coerce_dense_values([None, None], _optional_float) == [None, None]
    opt_neg = _coerce_dense_values([None, -0.0, 0.5], _optional_float)
    assert [_bits(v) for v in opt_neg] == [None, _bits(-0.0), _bits(0.5)]
    assert _coerce_dense_values(
        [0.25, float("nan"), float("inf"), float("-inf"), None], _optional_float
    ) == [0.25, None, None, None, None]
    assert _coerce_dense_values([1e308, 1e308, None], _optional_float) == [1e308, 1e308, None]
    opt_int = _coerce_dense_values([1, None], _optional_float)
    assert opt_int == [1.0, None] and type(opt_int[0]) is float
    with pytest.raises(StoredWordsError):
        _coerce_dense_values([None, False], _optional_float)

    # _optional_text: all-None, ASCII + None, non-ASCII + None, lone surrogate, non-str error.
    assert _coerce_dense_values([None, None], _optional_text) == [None, None]
    assert _coerce_dense_values(["ok", None], _optional_text) == ["ok", None]
    assert _coerce_dense_values([None, "wörld", "😀"], _optional_text) == [None, "wörld", "😀"]
    with pytest.raises(StoredWordsError):
        _coerce_dense_values([None, "\ud800"], _optional_text)
    with pytest.raises(StoredWordsError):
        _coerce_dense_values([None, 123], _optional_text)


@pytest.mark.parametrize("seed", range(25))
def test_unpack_words_and_combined_randomized_parity_with_adapters(seed: int) -> None:
    from pydantic import TypeAdapter

    from podcast_mcp.models.stored_transcripts import COMBINED, unpack_combined
    from podcast_mcp.models.transcript import CombinedTranscript, CombinedUtterance

    words_adapter = TypeAdapter(list[TranscriptWord])
    utterances_adapter = TypeAdapter(list[CombinedUtterance])
    rng = random.Random(seed + 7446)

    # Mix integer times, -0.0, NaN/inf optional floats (encoded via raw JSON), Unicode, sparse flags.
    count = rng.randrange(0, 45)
    raw_words = [_random_word(rng, i * 0.4) for i in range(count)]
    cut_indices = sorted(rng.sample(range(count), rng.randrange(0, count + 1))) if count else []
    active = [w for i, w in enumerate(raw_words) if i not in cut_indices]
    archived = [ArchivedTranscriptWord(ordinal=i, word=raw_words[i]) for i in cut_indices]
    packed = pack_words(active, archived)

    got_active, got_archived = unpack_words(packed.data, packed.archived, count=packed.ref.count)
    decoded_rows = decode_rows(packed.data, count=packed.ref.count)
    ref_words = words_adapter.validate_python(decoded_rows)
    cut_mask = [False] * count
    for run in packed.archived:
        for offset in range(run.length):
            cut_mask[run.slot + offset] = True
    ref_active = [w for w, c in zip(ref_words, cut_mask, strict=True) if not c]
    ref_archived = [
        ArchivedTranscriptWord(ordinal=run.ordinal + offset, word=ref_words[run.slot + offset])
        for run in packed.archived
        for offset in range(run.length)
    ]

    assert got_active == ref_active
    assert got_archived == ref_archived
    for got_w, ref_w in zip(got_active, ref_active, strict=True):
        assert _fingerprint(got_w) == _fingerprint(ref_w)
        assert got_w.model_fields_set == ref_w.model_fields_set
        assert got_w.model_dump() == ref_w.model_dump()
        assert got_w.model_dump(mode="json") == ref_w.model_dump(mode="json")
        assert repr(got_w) == repr(ref_w)
    if len(got_active) >= 2:
        was_suppressed = got_active[1].suppressed
        before_set_1 = set(got_active[1].model_fields_set)
        got_active[0].suppressed = not got_active[0].suppressed
        assert "suppressed" in got_active[0].model_fields_set
        assert got_active[1].suppressed is was_suppressed
        assert got_active[1].model_fields_set == before_set_1

    # Also test int-as-float and raw JSON with sparse subsets on unpack_words.
    raw_doc: dict[str, Any] = {
        "format": WORDS_FORMAT,
        "count": 3,
        "text": ["wörld", "😀", "ok"],
        "start": [0, -0.0, 2],
        "end": [1, 1.5, 3.0],
        "confidence": [1, None, -0.0],
        "sparse": {"suppressed": [[1, True]], "text_source": [[2, "person"]]},
    }
    raw_blob = json.dumps(raw_doc).encode("ascii")
    raw_got, _ = unpack_words(raw_blob, [], count=3)
    raw_ref = words_adapter.validate_python(decode_rows(raw_blob, count=3))
    for gw, rw in zip(raw_got, raw_ref, strict=True):
        assert _fingerprint(gw) == _fingerprint(rw)
        assert gw.model_fields_set == rw.model_fields_set
        assert gw.model_dump(mode="json") == rw.model_dump(mode="json")

    # Combined utterances parity (including empty count=0 and alternating runs).
    u_count = 0 if seed == 0 else rng.randrange(1, 35)
    u_rows = [
        {
            "track_id": rng.choice(["host", "guest1", "guest2"]),
            "source_id": rng.choice([None, "src1", "src2"]),
            "speaker": rng.choice(["Host", "Guest 1", "wörld"]),
            "start": rng.choice([0, -0.0, i * 0.5]),
            "end": i * 0.5 + 0.4,
            "text": rng.choice(["hello", "wörld", "😀"]),
        }
        for i in range(u_count)
    ]
    c_blob = encode_rows(u_rows, COMBINED)
    got_combined = unpack_combined(c_blob, count=u_count)
    ref_combined = CombinedTranscript(
        utterances=utterances_adapter.validate_python(
            decode_rows(c_blob, count=u_count, table=COMBINED)
        )
    )
    assert got_combined == ref_combined
    for gu, ru in zip(got_combined.utterances, ref_combined.utterances, strict=True):
        assert gu.model_fields_set == ru.model_fields_set
        assert gu.model_dump() == ru.model_dump()
        assert repr(gu) == repr(ru)


def test_encode_and_decode_runs_alternating_strings_and_sparse_defaults_parity() -> None:
    from podcast_mcp.models.stored_transcripts import COMBINED, WORDS, unpack_combined

    rows: list[dict[str, Any]] = []
    for i in range(400):
        rows.append(
            {
                "text": "wörld" if i % 2 else "😀",
                "start": -0.0 if i % 4 == 0 else (0 if i % 4 == 1 else float(i)),
                "end": float(i) + 0.5,
                "confidence": float("nan") if i % 7 == 0 else (-0.0 if i % 3 == 0 else 0.9),
                "segment_avg_logprob": -0.0 if i % 2 == 0 else 0.0,
                "audibility_status": "audible" if i % 2 == 0 else "bleed",
                "dominant_track": "host" if i % 2 == 0 else "guest1",
                "speaker_match_track": None if i % 3 == 0 else "host",
                "suppressed": i % 11 == 0,
                "snapped_from": float("inf") if i % 13 == 0 else (-0.0 if i % 17 == 0 else None),
                "trimmed_from": (-0.0, 0.0) if i % 19 == 0 else None,
                "text_source": "asr" if i % 5 else "person",
            }
        )
    encoded = encode_rows(rows)
    assert encoded == _reference_encode_rows(rows, WORDS)
    decoded_words, _ = unpack_words(encoded, [], count=len(rows))
    assert pack_words(decoded_words, []).data == encoded

    # Verify decode_rows fast shape ("text", "start", "end", "confidence", "alignment_score").
    dense5 = [
        {"text": "a", "start": 0.0, "end": 0.5, "confidence": 0.9, "alignment_score": 0.8},
        {"text": "b", "start": 0.5, "end": 1.0, "confidence": None, "alignment_score": 0.7},
    ]
    assert decode_rows(encode_rows(dense5)) == dense5

    # Combined alternating strings across 300 rows (hits _encode_runs_column / _expand_runs_column cache).
    c_rows = [
        {
            "track_id": "host" if i % 2 == 0 else "guest1",
            "source_id": None if i % 3 == 0 else "s1",
            "speaker": "Host" if i % 2 == 0 else "Guest 1",
            "start": -0.0 if i == 0 else float(i),
            "end": float(i) + 0.5,
            "text": "ok",
        }
        for i in range(300)
    ]
    c_encoded = encode_rows(c_rows, COMBINED)
    assert c_encoded == _reference_encode_rows(c_rows, COMBINED)
    c_unpacked = unpack_combined(c_encoded, count=len(c_rows))
    assert [u.track_id for u in c_unpacked.utterances] == [r["track_id"] for r in c_rows]
    assert [u.speaker for u in c_unpacked.utterances] == [r["speaker"] for r in c_rows]
    assert [u.source_id for u in c_unpacked.utterances] == [r["source_id"] for r in c_rows]

    # Surrogate in runs fails cleanly.
    with pytest.raises(StoredWordsError):
        encode_rows([{**c_rows[0], "speaker": "\ud800"}], COMBINED)
