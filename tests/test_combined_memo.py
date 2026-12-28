from __future__ import annotations

import copy
import dataclasses
import operator
import pickle
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from podcast_mcp.engines.utterance_runs import merge_project_transcripts
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    CombinedUtterances,
    EpisodeProject,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models import stored_transcripts as stored_mod
from podcast_mcp.models.stored_transcripts import (
    PackedCombined,
    pack_combined,
    remember_packed_combined,
)
from podcast_mcp.models.transcript import TranscriptsSection
from podcast_mcp.models.words_revision import combined_revision, words_revision
from podcast_mcp.project.object_store import MemoryObjects
from podcast_mcp.project.transcript_objects import hydrate_section, pack_section


def _utterance(text: str = "hello", start: float = 0.0, end: float = 0.5) -> CombinedUtterance:
    return CombinedUtterance(
        track_id="host",
        source_id=None,
        speaker="Host",
        start=start,
        end=end,
        text=text,
    )


def _combined() -> CombinedTranscript:
    return CombinedTranscript(
        utterances=[
            _utterance("hello", 0.0, 0.5),
            _utterance("world", 1.0, 1.5),
        ]
    )


def test_utterances_are_tracked_after_validation_default_and_round_trip() -> None:
    combined = _combined()
    assert type(combined.utterances) is CombinedUtterances
    assert not hasattr(combined.utterances, "__dict__")
    assert type(CombinedTranscript().utterances) is CombinedUtterances
    round_tripped = CombinedTranscript.model_validate_json(combined.model_dump_json())
    assert type(round_tripped.utterances) is CombinedUtterances
    assert round_tripped.utterances == combined.utterances
    assert type(combined.model_dump()["utterances"]) is list


def test_assigning_utterances_wraps_bumps_and_never_aliases() -> None:
    a = _combined()
    b = _combined()
    words_before = words_revision()
    combined_before = combined_revision()

    a.utterances = [_utterance("solo", 0.0, 0.2)]
    assert type(a.utterances) is CombinedUtterances
    assert combined_revision() > combined_before
    assert words_revision() == words_before

    b.utterances = a.utterances
    assert b.utterances is not a.utterances
    assert b.utterances == a.utterances
    b.utterances.append(_utterance("extra", 2.0, 2.2))
    assert len(a.utterances) == 1
    assert CombinedTranscript(utterances=a.utterances).utterances is not a.utterances
    assert words_revision() == words_before


@pytest.mark.parametrize(
    "augment",
    [
        pytest.param(lambda c, u: operator.iadd(c.utterances, [u]), id="iadd"),
        pytest.param(lambda c, u: operator.imul(c.utterances, 2), id="imul"),
    ],
)
def test_augmented_utterances_assignment_keeps_list_and_bumps_once(augment: Any) -> None:
    combined = _combined()
    utterances = combined.utterances
    u = _utterance("more", 2.0, 2.2)
    words_before = words_revision()
    before = combined_revision()

    combined.utterances = augment(combined, u)
    assert combined.utterances is utterances
    assert combined_revision() == before + 1
    assert words_revision() == words_before


def test_augmented_assignment_syntax_bumps_once_and_marks_utterances_set() -> None:
    combined = CombinedTranscript()
    utterances = combined.utterances
    words_before = words_revision()
    before = combined_revision()

    combined.utterances += [_utterance("first", 0.0, 0.4)]
    assert combined.utterances is utterances
    assert len(combined.utterances) == 1
    assert combined_revision() == before + 1
    assert words_revision() == words_before
    assert "utterances" in combined.model_fields_set
    assert combined.model_dump(exclude_unset=True)["utterances"] == [
        {
            "track_id": "host",
            "source_id": None,
            "speaker": "Host",
            "start": 0.0,
            "end": 0.4,
            "text": "first",
        }
    ]


_MUTATORS = [
    pytest.param(lambda items, u: items.__setitem__(0, u), id="setitem"),
    pytest.param(lambda items, u: operator.setitem(items, slice(0, 1), [u]), id="setitem_slice"),
    pytest.param(lambda items, u: operator.delitem(items, 0), id="delitem"),
    pytest.param(lambda items, u: operator.iadd(items, [u]), id="iadd"),
    pytest.param(lambda items, u: operator.imul(items, 2), id="imul"),
    pytest.param(lambda items, u: items.append(u), id="append"),
    pytest.param(lambda items, u: items.extend([u]), id="extend"),
    pytest.param(lambda items, u: items.insert(0, u), id="insert"),
    pytest.param(lambda items, u: items.pop(), id="pop"),
    pytest.param(lambda items, u: items.remove(items[0]), id="remove"),
    pytest.param(lambda items, u: items.clear(), id="clear"),
    pytest.param(lambda items, u: items.sort(key=lambda x: -x.start), id="sort"),
    pytest.param(lambda items, u: items.reverse(), id="reverse"),
]


@pytest.mark.parametrize("mutate", _MUTATORS)
def test_every_list_mutator_bumps_combined_invalidates_pack_and_ignores_words(mutate: Any) -> None:
    combined = _combined()
    first = pack_combined(combined)
    assert pack_combined(combined) is first

    utterances = combined.utterances
    u = _utterance("z", 3.0, 3.2)
    words_before = words_revision()
    combined_before = combined_revision()

    result = mutate(utterances, u)

    assert combined_revision() > combined_before
    assert words_revision() == words_before
    if isinstance(result, list):
        assert result is utterances
        assert isinstance(result, CombinedUtterances)
    second = pack_combined(combined)
    assert second is not first
    assert second.data != first.data


@pytest.mark.parametrize(
    ("field", "new_value"),
    [
        ("text", "updated"),
        ("start", 0.25),
        ("end", 0.75),
        ("speaker", "Guest"),
        ("track_id", "guest"),
        ("source_id", "src-1"),
    ],
)
def test_utterance_field_edit_invalidates_pack_without_moving_words_revision(
    field: str, new_value: Any
) -> None:
    combined = _combined()
    first = pack_combined(combined)
    words_before = words_revision()
    combined_before = combined_revision()

    setattr(combined.utterances[0], field, new_value)

    assert combined_revision() > combined_before
    assert words_revision() == words_before
    second = pack_combined(combined)
    assert second is not first
    assert second.data != first.data


def test_equal_utterance_field_assignment_is_a_noop_and_keeps_pack_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    combined = _combined()
    first = pack_combined(combined)
    before = combined_revision()
    u = combined.utterances[0]

    u.text = "hello"
    u.start = 0.0
    u.end = 0.5
    u.speaker = "Host"
    u.track_id = "host"
    u.source_id = None

    assert combined_revision() == before

    def fail_pack(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("pack_combined_rows should not be called on a cache hit")

    monkeypatch.setattr(stored_mod, "pack_combined_rows", fail_pack)
    assert pack_combined(combined) is first


def test_word_edits_do_not_bump_combined_revision_or_invalidate_pack_combined(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    combined = _combined()
    first = pack_combined(combined)
    combined_before = combined_revision()

    tr = Transcript(track_id="host", words=[TranscriptWord(text="a", start=0.0, end=0.2)])
    tr.words[0].text = "b"
    tr.words.append(TranscriptWord(text="c", start=0.3, end=0.4))

    assert combined_revision() == combined_before

    def fail_pack(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("word edits must not invalidate pack_combined")

    monkeypatch.setattr(stored_mod, "pack_combined_rows", fail_pack)
    assert pack_combined(combined) is first


def test_copies_start_with_empty_memo_and_do_not_bump(monkeypatch: pytest.MonkeyPatch) -> None:
    combined = _combined()
    first = pack_combined(combined)
    combined_before = combined_revision()
    words_before = words_revision()

    pack_calls = 0
    real_pack_rows = stored_mod.pack_combined_rows

    def counting_pack(rows: Any) -> PackedCombined:
        nonlocal pack_calls
        pack_calls += 1
        return real_pack_rows(rows)

    monkeypatch.setattr(stored_mod, "pack_combined_rows", counting_pack)

    # Original stays warm.
    assert pack_combined(combined) is first
    assert pack_calls == 0

    for label, copied in (
        ("deepcopy", copy.deepcopy(combined)),
        ("model_copy_deep", combined.model_copy(deep=True)),
        ("pickle", pickle.loads(pickle.dumps(combined))),
    ):
        assert type(copied.utterances) is CombinedUtterances, label
        assert copied.utterances is not combined.utterances, label
        assert combined_revision() == combined_before, label
        assert words_revision() == words_before, label
        before_calls = pack_calls
        repacked = pack_combined(copied)
        assert pack_calls == before_calls + 1, label
        assert repacked is not first, label
        assert repacked.data == first.data, label
        assert pack_combined(copied) is repacked, label

    # Original still did not bump or lose its memo.
    assert combined_revision() == combined_before
    assert pack_combined(combined) is first


def test_hydrate_section_remembers_packed_combined_until_mutated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    section = TranscriptsSection(per_track=[], combined=_combined())
    packed_section = pack_section(section)
    expected_ref = packed_section.stored["combined"]
    expected_bytes = packed_section.objects[expected_ref["sha256"]]

    hydrated = hydrate_section(packed_section.stored, MemoryObjects(packed_section.objects))
    assert hydrated.combined is not None
    assert type(hydrated.combined.utterances) is CombinedUtterances

    pack_rows_calls = 0
    encode_calls = 0
    real_pack_rows = stored_mod.pack_combined_rows
    real_encode_rows = stored_mod.encode_rows

    def spy_pack_rows(rows: Any) -> PackedCombined:
        nonlocal pack_rows_calls
        pack_rows_calls += 1
        return real_pack_rows(rows)

    def spy_encode_rows(*args: Any, **kwargs: Any) -> bytes:
        nonlocal encode_calls
        encode_calls += 1
        return real_encode_rows(*args, **kwargs)

    monkeypatch.setattr(stored_mod, "pack_combined_rows", spy_pack_rows)
    monkeypatch.setattr(stored_mod, "encode_rows", spy_encode_rows)

    # Warm hit straight from hydrate_section: zero re-encoding.
    cached = pack_combined(hydrated.combined)
    assert pack_rows_calls == 0
    assert encode_calls == 0
    assert cached.data is expected_bytes
    assert cached.ref.sha256 == expected_ref["sha256"]
    assert cached.ref.count == expected_ref["count"]
    assert pack_combined(hydrated.combined) is cached

    # Also zero re-encoding when packing the whole section.
    repacked_section = pack_section(hydrated)
    assert pack_rows_calls == 0
    assert encode_calls == 0
    assert repacked_section.stored["combined"] == expected_ref
    assert repacked_section.objects[expected_ref["sha256"]] is expected_bytes

    # Mutating an utterance invalidates the remembered entry and re-encodes once.
    hydrated.combined.utterances[0].text = "changed"
    fresh = pack_combined(hydrated.combined)
    assert pack_rows_calls == 1
    assert encode_calls == 1
    assert fresh is not cached
    assert fresh.data != cached.data
    assert pack_combined(hydrated.combined) is fresh
    assert pack_rows_calls == 1


def test_load_project_remembers_packed_combined_for_warm_resave(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = EpisodeProject.create("ep", str(tmp_path))
    project.combined_transcript = _combined()
    path = save_project(project, tmp_path / "episode.sharecut")

    loaded = load_project(path)
    assert loaded.combined_transcript is not None

    def fail_pack(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("warm save after load should reuse remembered PackedCombined")

    monkeypatch.setattr(stored_mod, "pack_combined_rows", fail_pack)
    save_project(loaded, path)


def test_merge_project_transcripts_produces_tracked_memoized_utterances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = EpisodeProject.create("ep", "/tmp/ep")
    project.tracks = [Track(id="host", label="Host", speaker="Host", role=TrackRole.DIALOGUE)]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.3),
                TranscriptWord(text="there", start=0.4, end=0.7),
            ],
        )
    ]

    merged = merge_project_transcripts(project)
    assert type(merged.utterances) is CombinedUtterances

    pack_calls = 0
    real_pack = stored_mod.pack_combined_rows

    def spy_pack(rows: Any) -> PackedCombined:
        nonlocal pack_calls
        pack_calls += 1
        return real_pack(rows)

    monkeypatch.setattr(stored_mod, "pack_combined_rows", spy_pack)

    first = pack_combined(merged)
    assert pack_calls == 1
    assert pack_combined(merged) is first
    assert pack_calls == 1

    merged.utterances[0].text = "edited"
    second = pack_combined(merged)
    assert pack_calls == 2
    assert second is not first
    assert second.data != first.data


def test_untracked_plain_list_bypasses_cache_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_list = [_utterance("uno", 0.0, 0.5)]
    untracked = CombinedTranscript.model_construct(utterances=raw_list)
    assert type(untracked.utterances) is list

    pack_calls = 0
    real_pack = stored_mod.pack_combined_rows

    def spy_pack(rows: Any) -> PackedCombined:
        nonlocal pack_calls
        pack_calls += 1
        return real_pack(rows)

    monkeypatch.setattr(stored_mod, "pack_combined_rows", spy_pack)

    first = pack_combined(untracked)
    remember_packed_combined(untracked, first)
    second = pack_combined(untracked)
    assert pack_calls == 2
    assert second is not first
    assert second.data == first.data

    raw_list[0].text = "dos"
    third = pack_combined(untracked)
    assert pack_calls == 3
    assert third.data != first.data

    # model_copy(update=...) also produces an untracked plain list.
    plain_copy = _combined().model_copy(update={"utterances": [_utterance("x", 0.0, 0.1)]})
    assert type(plain_copy.utterances) is list
    a = pack_combined(plain_copy)
    b = pack_combined(plain_copy)
    assert a is not b
    assert pack_calls == 5


def test_packed_combined_and_object_ref_are_immutable() -> None:
    packed: Any = pack_combined(_combined())
    with pytest.raises(dataclasses.FrozenInstanceError):
        packed.data = b"mutated"
    with pytest.raises(ValidationError):
        packed.ref.count = 999


def test_concurrent_combined_edits_never_leave_a_stale_memo() -> None:
    combined = _combined()
    before = combined_revision()
    n_mutators, n_readers, rounds = 4, 4, 250
    start = threading.Barrier(n_mutators + n_readers)
    errors: list[BaseException] = []

    def mutator(idx: int) -> None:
        try:
            start.wait()
            for _ in range(rounds):
                combined.utterances[0].start += 0.001
                combined.utterances.append(_utterance(f"m{idx}", 9.0, 9.1))
                combined.utterances.pop()
        except BaseException as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            start.wait()
            for _ in range(rounds):
                pack_combined(combined)
        except BaseException as exc:
            errors.append(exc)

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=mutator, args=(i,)) for i in range(n_mutators)]
        threads += [threading.Thread(target=reader) for _ in range(n_readers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old_interval)

    assert errors == []
    assert combined_revision() > before
    fresh = stored_mod.pack_combined_rows([u.__dict__ for u in combined.utterances])
    assert pack_combined(combined) == fresh
    assert len(combined.utterances) == 2
