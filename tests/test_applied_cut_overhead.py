from __future__ import annotations

import copy
import datetime as dt
import math
import os
import random
import sys
import typing
import uuid
import wave
from array import array
from pathlib import Path

import pytest
from pydantic import BaseModel

from podcast_mcp.edits import cut_application, cut_effects, edit_log_archive
from podcast_mcp.edits.cut_application import (
    TimelineCut,
    _apply_mute_edit,
    _checked_trim,
    _cut_copy,
    _range_candidate,
    apply_lower,
    apply_prefix_edits,
    apply_ranges,
    apply_timeline_cut,
    apply_trim,
)
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.edit_plan import apply_edit_plan
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, plan_trim
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.transcript_cuts import add_remove_decision
from podcast_mcp.engines import audio_audit, session_timeline, timeline_render
from podcast_mcp.engines.audio import PlacedSource, SourceAudio
from podcast_mcp.engines.audio_audit import (
    _without_transcript_gate,
    analyze_gate_overreach,
    build_track_rms_caches,
)
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    ChapterMarker,
    Clip,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.episode import ExactRangeTarget, RangeInterval, TranscriptWords
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.workspace_paths import resolve_under_workspace


def _recordings(tmp_path: Path) -> list[Path]:
    root = tmp_path / "media"
    (root / "sub").mkdir(parents=True)
    first = root / "a.wav"
    first.write_bytes(b"recording")
    hardlink = root / "hardlink.wav"
    os.link(first, hardlink)
    symlink = root / "symlink.wav"
    try:
        symlink.symlink_to(first)
    except OSError:
        pytest.skip("symlinks unavailable")
    twin = root / "twin.wav"
    twin.write_bytes(b"recording")
    return [
        first,
        hardlink,
        symlink,
        twin,
        root / "sub" / ".." / "a.wav",
        root / "A.WAV",
        root / "missing.wav",
        root / "sub" / ".." / "missing.wav",
    ]


def _leaf(path: Path, index: int, *, source_id=None, is_fill=False) -> PlacedSource:
    return PlacedSource(
        SourceAudio(
            path,
            float(index),
            float(index) + 0.5,
            clip_id=f"c{index}",
            source_id=source_id,
            is_fill=is_fill,
        ),
        float(index),
        (),
    )


def _naive_matches(old, source) -> list[int]:
    return [
        index
        for index, previous in enumerate(old)
        if previous.source.source_id == source.source_id
        and previous.source.is_fill == source.is_fill
        and same_recording(previous.source.path, source.path)
    ]


def _counting(monkeypatch, module) -> list[tuple[Path, Path]]:
    calls: list[tuple[Path, Path]] = []

    def counted(first, second):
        calls.append((first, second))
        return same_recording(first, second)

    monkeypatch.setattr(module, "same_recording", counted)
    return calls


@pytest.mark.parametrize("seed", range(6))
def test_leaf_matching_equals_the_all_pairs_scan(tmp_path, seed):
    paths = _recordings(tmp_path)
    rng = random.Random(seed)
    kinds = [(None, False), (None, True), ("b", False), ("b", True)]

    def random_leaf(index: int) -> PlacedSource:
        source_id, is_fill = rng.choice(kinds)
        return _leaf(rng.choice(paths), index, source_id=source_id, is_fill=is_fill)

    old = [random_leaf(i) for i in range(60)]
    matching = cut_effects._same_recording_leaves(old)
    for query in (random_leaf(100 + i).source for i in range(60)):
        assert matching(query) == _naive_matches(old, query)


def test_leaf_matching_keeps_alias_semantics_of_same_recording(tmp_path):
    first, hardlink, symlink, twin, dotted, cased, missing, dotted_missing = _recordings(tmp_path)
    old = [_leaf(path, i) for i, path in enumerate([hardlink, symlink, twin, missing, cased])]
    matching = cut_effects._same_recording_leaves(old)

    assert matching(_leaf(first, 9).source) == _naive_matches(old, _leaf(first, 9).source)
    assert matching(_leaf(dotted, 9).source) == _naive_matches(old, _leaf(dotted, 9).source)
    assert {0, 1} <= set(matching(_leaf(first, 9).source))
    assert 2 not in matching(_leaf(first, 9).source)
    assert matching(_leaf(dotted_missing, 9).source) == [3]
    assert matching(_leaf(cased, 9).source) == _naive_matches(old, _leaf(cased, 9).source)


def test_leaf_matching_compares_each_group_path_pair_once(tmp_path, monkeypatch):
    first, hardlink, _, twin, *_ = _recordings(tmp_path)
    calls = _counting(monkeypatch, cut_effects)
    old = [_leaf([first, hardlink, twin][i % 3], i) for i in range(90)]
    matching = cut_effects._same_recording_leaves(old)

    for i in range(90):
        matching(_leaf([first, hardlink, twin][i % 3], 200 + i).source)

    assert len(calls) == 9
    assert len(set(calls)) == 9


def test_leaf_matching_raises_for_the_path_an_all_pairs_scan_reaches_first(tmp_path, monkeypatch):
    first, hardlink, symlink, twin, *_ = _recordings(tmp_path)

    def refuse(left, _right):
        if left in (hardlink, symlink):
            raise ValueError(f"no identity for {left.name}")
        return False

    monkeypatch.setattr(cut_effects, "same_recording", refuse)
    old = [_leaf(twin, 0), _leaf(symlink, 1), _leaf(hardlink, 2), _leaf(symlink, 3)]
    matching = cut_effects._same_recording_leaves(old)
    with pytest.raises(ValueError, match=r"symlink\.wav"):
        matching(_leaf(first, 9).source)
    with pytest.raises(ValueError, match=r"symlink\.wav"):
        for previous in old:
            cut_effects.same_recording(previous.source.path, first)


def test_leaf_matching_surfaces_identity_errors(tmp_path, monkeypatch):
    first, hardlink, *_ = _recordings(tmp_path)

    def refuse(_first, _second):
        raise ValueError("Distinct media paths have no usable physical file identity")

    monkeypatch.setattr(cut_effects, "same_recording", refuse)
    matching = cut_effects._same_recording_leaves([_leaf(first, 0)])
    with pytest.raises(ValueError, match="physical file identity"):
        matching(_leaf(hardlink, 1).source)


@pytest.mark.parametrize("count", [3, 60])
def test_before_occurrences_binds_alike_and_compares_one_pair_per_recording(
    tmp_path, monkeypatch, count
):
    path = _recordings(tmp_path)[0]
    calls = _counting(monkeypatch, cut_effects)
    old = [_leaf(path, i) for i in range(count)]
    new = [_leaf(path, i) for i in range(count)]

    bindings = cut_effects._before_occurrences(old, new, frozenset())

    assert bindings == list(range(count))
    assert len(calls) == 1


def _timeline_project(tmp_path: Path, paths: list[Path]) -> EpisodeProject:
    project = EpisodeProject.create("scan", str(tmp_path))
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path=str(paths[0]))),
        Track(id="guest", label="Guest", media=MediaAsset(path=str(paths[3]))),
    ]
    project.sources = [
        SourceRecording(id=f"s{i}", path=str(path), duration_sec=4) for i, path in enumerate(paths)
    ]
    rng = random.Random(3)
    project.clips = [
        Clip(
            id=f"clip{i}",
            track_id=rng.choice(["host", "guest"]),
            source_id=rng.choice([None, *[f"s{n}" for n in range(len(paths))]]),
            source_start=0,
            source_end=1,
            timeline_start=float(i),
        )
        for i in range(48)
    ]
    return project


def _naive_recording_clips(project: EpisodeProject, track_id: str) -> list[Clip]:
    track = project.track_by_id(track_id)
    assert track is not None and track.media is not None
    media = resolve_under_workspace(project, track.media.path)
    found = []
    for clip in project.clips:
        if clip.source_id:
            source = project.source_by_id(clip.source_id)
            path = source.path if source is not None and source.path else None
        else:
            lane = project.track_by_id(clip.track_id)
            path = lane.media.path if lane is not None and lane.media is not None else None
        if not path:
            continue
        try:
            candidate = resolve_under_workspace(project, path)
        except ValueError:
            if clip.track_id == track_id:
                raise
            continue
        if same_recording(candidate, media):
            found.append(clip)
    return found


def test_recording_clips_equal_the_clip_by_clip_scan(tmp_path):
    paths = _recordings(tmp_path)[:5]
    project = _timeline_project(tmp_path, paths)
    for track_id in ("host", "guest"):
        assert [c.id for c in SessionTimeline(project)._recording_clips(track_id)] == [
            c.id for c in _naive_recording_clips(project, track_id)
        ]


def test_recording_clips_compare_each_stored_path_once(tmp_path, monkeypatch):
    paths = _recordings(tmp_path)[:5]
    project = _timeline_project(tmp_path, paths)
    calls = _counting(monkeypatch, session_timeline)

    SessionTimeline(project)._recording_clips("host")

    stored = set()
    for clip in project.clips:
        if clip.source_id:
            stored.add(project.source_by_id(clip.source_id).path)
        else:
            stored.add(project.track_by_id(clip.track_id).media.path)
    assert len(stored) > 1
    assert len(calls) == len(stored)


def test_recording_clips_skip_a_foreign_lane_path_outside_the_workspace_but_not_their_own(
    tmp_path,
):
    paths = _recordings(tmp_path)[:5]
    project = _timeline_project(tmp_path, paths)
    project.sources.append(SourceRecording(id="outside", path="../outside.wav", duration_sec=4))
    project.clips.append(
        Clip(
            id="foreign",
            track_id="guest",
            source_id="outside",
            source_start=0,
            source_end=1,
            timeline_start=90,
        )
    )
    timeline = SessionTimeline(project)
    assert [c.id for c in timeline._recording_clips("host")] == [
        c.id for c in _naive_recording_clips(project, "host")
    ]
    with pytest.raises(ValueError, match="path must be under workspace"):
        timeline._recording_clips("guest")
    with pytest.raises(ValueError, match="path must be under workspace"):
        timeline._recording_clips("guest")
    with pytest.raises(ValueError, match="path must be under workspace"):
        _naive_recording_clips(project, "guest")


def _project_with_words(count: int, archived: int = 0, *, tracked: bool = True) -> EpisodeProject:
    project = EpisodeProject.create("t", "/tmp/t")
    for track_id in ("a", "b"):
        words = [
            TranscriptWord(text=f"w{i}", start=i * 0.1, end=i * 0.1 + 0.05) for i in range(count)
        ]
        transcript = Transcript(track_id=track_id, words=words)
        if not tracked:
            transcript = transcript.model_copy(update={"words": list(words)})
        transcript.archived_words = [
            ArchivedTranscriptWord(
                ordinal=count + i, word=TranscriptWord(text=f"x{i}", start=i, end=i)
            )
            for i in range(archived)
        ]
        if archived:
            transcript.archived_words.append(
                ArchivedTranscriptWord(ordinal=count + archived, word=words[0])
            )
        project.transcript_data.per_track.append(transcript)
    return project


def _walked_copy(project: EpisodeProject) -> EpisodeProject:
    memo: dict[int, object] = {}
    for transcript in project.transcripts:
        for word in transcript.words:
            memo[id(word)] = word
        for archived in transcript.archived_words:
            memo[id(archived.word)] = archived.word
    return copy.deepcopy(project, memo)


@pytest.mark.parametrize(
    ("count", "archived", "tracked"),
    [(0, 0, True), (5, 0, True), (40, 3, True), (40, 3, False), (7, 1, False)],
)
def test_cut_copy_matches_a_word_by_word_shared_copy(count, archived, tracked):
    project = _project_with_words(count, archived, tracked=tracked)
    expected = _walked_copy(project)
    actual = _cut_copy(project)

    assert actual == expected
    assert actual.model_dump() == expected.model_dump()
    for source, made, reference in zip(
        project.transcripts, actual.transcripts, expected.transcripts, strict=True
    ):
        assert type(made.words) is type(reference.words)
        assert made.words is not source.words
        assert all(a is b for a, b in zip(made.words, source.words, strict=True))
        assert [
            a.word is b.word
            for a, b in zip(made.archived_words, source.archived_words, strict=True)
        ] == [True] * len(source.archived_words)
        assert made.archived_words is not source.archived_words
        assert all(a is b for a, b in zip(made.archived_words, source.archived_words, strict=True))
        if isinstance(made.words, TranscriptWords):
            assert made.words._memo == {}
            assert made.words._memo is not source.words._memo


def test_cut_copy_lists_are_independent_of_the_original():
    project = _project_with_words(6, 2)
    made = _cut_copy(project)
    made.transcripts[0].words.pop()
    made.transcripts[0].archived_words.pop()
    made.transcripts[1].words.append(TranscriptWord(text="new", start=9, end=9.5))
    assert len(project.transcripts[0].words) == 6
    assert len(project.transcripts[0].archived_words) == 3
    assert len(project.transcripts[1].words) == 6


def _deepcopy_calls(make) -> int:
    code = copy.deepcopy.__code__
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is code:
            calls += 1

    sys.setprofile(profiler)
    try:
        make()
    finally:
        sys.setprofile(None)
    return calls


def test_cut_copy_visits_no_word_individually():
    small = _project_with_words(20)
    large = _project_with_words(4000)

    few = _deepcopy_calls(lambda: _cut_copy(small))

    assert few > 0
    assert _deepcopy_calls(lambda: _cut_copy(large)) == few


def test_cut_copy_runs_inside_a_batch_scope_unchanged():
    project = _project_with_words(10, 1)
    with batch_scope():
        assert _cut_copy(project) == _walked_copy(project)


def test_transcript_words_are_held_only_by_the_lists_that_cut_copy_shares():
    holders: set[str] = set()
    seen: set[type] = set()

    def mentions_word(annotation) -> bool:
        if annotation is TranscriptWord:
            return True
        return any(mentions_word(arg) for arg in typing.get_args(annotation))

    def walk(model: type[BaseModel]) -> None:
        if model in seen:
            return
        seen.add(model)
        for name, field in model.model_fields.items():
            if mentions_word(field.annotation):
                holders.add(f"{model.__name__}.{name}")

            def nested(annotation):
                if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                    walk(annotation)
                for arg in typing.get_args(annotation):
                    nested(arg)

            nested(field.annotation)

    walk(EpisodeProject)
    assert holders == {"Transcript.words", "ArchivedTranscriptWord.word"}, (
        "a new field holds TranscriptWord objects; _cut_copy shares words only through "
        "Transcript.words and ArchivedTranscriptWord.word, so it must seed this field too"
    )


def _write_burst_wav(path: Path, hz: int, duration_sec: int = 40) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = 16_000
    noise = random.Random(hz)
    samples = array(
        "h",
        (
            int(2000 * math.sin(2 * math.pi * hz * i / rate))
            if (i / rate) % 5 < 3.5
            else noise.randint(-12, 12)
            for i in range(rate * duration_sec)
        ),
    )
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


def _audio_project(tmp_path: Path, words_per_track: int) -> ProjectWorkspace:
    duration_sec = 40
    project = EpisodeProject.create("overhead", str(tmp_path))
    project.tracks = []
    project.clips = []
    for track_id, hz in (("host", 180), ("guest", 230)):
        _write_burst_wav(tmp_path / "raw" / f"{track_id}.wav", hz, duration_sec)
        project.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{track_id}.wav",
                    duration_sec=duration_sec,
                    sample_rate=16_000,
                    channels=1,
                ),
            )
        )
        project.clips.extend(
            Clip(
                id=f"{track_id}{half}",
                track_id=track_id,
                source_start=half * duration_sec / 2,
                source_end=(half + 1) * duration_sec / 2,
                timeline_start=half * duration_sec / 2,
            )
            for half in (0, 1)
        )
    project.timeline.duration_sec = duration_sec
    step = 3.2 / max(words_per_track, 1)
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text=f"w{i}", start=0.1 + i * step, end=0.1 + i * step + 0.5 * step)
                for i in range(words_per_track)
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=0, word=TranscriptWord(text="old", start=0.0, end=0.005)
                )
            ],
        )
        for track_id in ("host", "guest")
    ]
    project.chapters = [ChapterMarker(time=2.0, title="Ch1"), ChapterMarker(time=25.0, title="Ch2")]
    project.comments = [
        TimelineComment(
            id="k1",
            body="note",
            author="me",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=12.0,
            timeline_end=13.0,
        )
    ]
    return ProjectWorkspace.open(save_project(project))


def _decision(
    edit_id: str,
    start: float,
    end: float,
    *,
    kind: EditDecisionType = EditDecisionType.REMOVE,
    reason: str = "filler:um",
    review_required: bool = False,
) -> EditDecision:
    return EditDecision(
        id=edit_id,
        track_id="host",
        type=kind,
        start=start,
        end=end,
        reason=reason,
        review_required=review_required,
        applied=False,
        boundary_mode="vocal_transcript_guided",
        boundary_intent=CutIntent.PROGRAMMATIC,
    )


def test_apply_prefix_edits_mute_visits_no_word_individually(tmp_path):
    ws_small = _audio_project(tmp_path / "small", 20)
    ws_large = _audio_project(tmp_path / "large", 2000)
    ws_small.project.edit_decisions = [_decision("m1", 3.8, 4.2, kind=EditDecisionType.MUTE)]
    ws_large.project.edit_decisions = [_decision("m1", 3.8, 4.2, kind=EditDecisionType.MUTE)]
    defaults_s = ws_small.effective_config()
    defaults_l = ws_large.effective_config()

    few = _deepcopy_calls(
        lambda: apply_prefix_edits(
            ws_small.project, "filler:", config_key="tighten", defaults=defaults_s
        )
    )
    many = _deepcopy_calls(
        lambda: apply_prefix_edits(
            ws_large.project, "filler:", config_key="tighten", defaults=defaults_l
        )
    )

    assert few > 0
    assert many == few


def test_apply_prefix_edits_retry_and_abort_visits_no_word_individually(tmp_path, monkeypatch):
    ws_small = _audio_project(tmp_path / "small", 20)
    ws_large = _audio_project(tmp_path / "large", 2000)
    batch = [
        _decision("m1", 13.8, 14.2, kind=EditDecisionType.MUTE),
        _decision("r-ok", 3.8, 4.2, reason="filler:uh"),
        _decision("r-held", 31.0, 31.5, reason="filler:er"),
    ]
    ws_small.project.edit_decisions = [d.model_copy() for d in batch]
    ws_large.project.edit_decisions = [d.model_copy() for d in batch]
    defaults_s = ws_small.effective_config()
    defaults_l = ws_large.effective_config()
    real = cut_effects.complete_effect_receipts

    def abort_on_publish(before_proj, candidate, *args, **kwargs):
        if before_proj in (ws_small.project, ws_large.project):
            return [CutScopeHold("r-ok", (), "operation_scope")]
        return real(before_proj, candidate, *args, **kwargs)

    monkeypatch.setattr(cut_effects, "complete_effect_receipts", abort_on_publish)

    def run(ws: ProjectWorkspace, defaults: dict) -> None:
        with pytest.raises(ScopeChangedAtApproval):
            apply_prefix_edits(ws.project, "filler:", config_key="tighten", defaults=defaults)

    few = _deepcopy_calls(lambda: run(ws_small, defaults_s))
    many = _deepcopy_calls(lambda: run(ws_large, defaults_l))

    assert few > 0
    assert many == few


def test_converted_cut_application_paths_visit_no_word_individually(tmp_path):
    ws_small = _audio_project(tmp_path / "small", 20)
    ws_large = _audio_project(tmp_path / "large", 2000)
    defaults_s = ws_small.effective_config()
    defaults_l = ws_large.effective_config()

    mute_edit = _decision("m", 3.8, 4.2, kind=EditDecisionType.MUTE)
    assert _deepcopy_calls(
        lambda: _apply_mute_edit(ws_large.project, mute_edit, defaults=defaults_l)
    ) == _deepcopy_calls(lambda: _apply_mute_edit(ws_small.project, mute_edit, defaults=defaults_s))

    trim_s = plan_trim(ws_small.project, "host0", "out", 18.8, EditMode.RIPPLE)
    trim_l = plan_trim(ws_large.project, "host0", "out", 18.8, EditMode.RIPPLE)
    assert _deepcopy_calls(
        lambda: _checked_trim(
            ws_large.project, trim_l, application_intent=CutIntent.PROGRAMMATIC, defaults=defaults_l
        )
    ) == _deepcopy_calls(
        lambda: _checked_trim(
            ws_small.project, trim_s, application_intent=CutIntent.PROGRAMMATIC, defaults=defaults_s
        )
    )

    spans = [RangeInterval(start=13.8, end=14.2)]
    range_s = _decision("r", 13.8, 14.2).model_copy(
        update={
            "timebase": "timeline",
            "exact_range": ExactRangeTarget(
                intervals=spans,
                track_ids=["host"],
                clips=range_geometry(ws_small.project, spans, ["host"]),
                media_seals={"host": range_media_seal(ws_small.project, "host")},
            ),
        }
    )
    range_l = _decision("r", 13.8, 14.2).model_copy(
        update={
            "timebase": "timeline",
            "exact_range": ExactRangeTarget(
                intervals=spans,
                track_ids=["host"],
                clips=range_geometry(ws_large.project, spans, ["host"]),
                media_seals={"host": range_media_seal(ws_large.project, "host")},
            ),
        }
    )
    assert _deepcopy_calls(
        lambda: _range_candidate(ws_large.project, [range_l], defaults=defaults_l)
    ) == _deepcopy_calls(lambda: _range_candidate(ws_small.project, [range_s], defaults=defaults_s))

    held_lower = _decision("low", 1.0, 1.5)
    assert _deepcopy_calls(
        lambda: apply_lower(ws_large.project, held_lower, defaults=defaults_l)
    ) == _deepcopy_calls(lambda: apply_lower(ws_small.project, held_lower, defaults=defaults_s))


def test_converted_hot_paths_never_call_project_deep_model_copy(tmp_path, monkeypatch):
    ws = _audio_project(tmp_path, 40)
    defaults = ws.effective_config()
    deep_callers: list[str] = []
    real_model_copy = EpisodeProject.model_copy

    def guard_deep(self, *, update=None, deep=False):
        if deep:
            deep_callers.append(sys._getframe(1).f_code.co_filename)
        return real_model_copy(self, update=update, deep=deep)

    monkeypatch.setattr(EpisodeProject, "model_copy", guard_deep)

    p1 = copy.deepcopy(ws.project)
    p1.edit_decisions = [
        _decision("m1", 13.8, 14.2, kind=EditDecisionType.MUTE),
        _decision("r1", 3.8, 4.2),
        _decision("r2", 31.0, 31.5),
    ]
    assert apply_prefix_edits(p1, "filler:", config_key="tighten", defaults=defaults) == 2

    p2 = copy.deepcopy(ws.project)
    apply_trim(
        p2,
        plan_trim(p2, "host0", "out", 19.1, EditMode.RIPPLE),
        application_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=defaults,
    )

    p3 = copy.deepcopy(ws.project)
    apply_timeline_cut(
        p3,
        TimelineCut(RippleRemoval.of([TrackExtent("host", 3.8, 4.2)]), EditMode.RIPPLE),
        application_intent=CutIntent.PROGRAMMATIC,
        params={},
        defaults=defaults,
    )

    p4 = copy.deepcopy(ws.project)
    assert apply_lower(p4, _decision("low", 3.8, 4.2), defaults=defaults)

    p5 = copy.deepcopy(ws.project)
    spans = [RangeInterval(start=13.8, end=14.2)]
    range_edit = _decision("r", 13.8, 14.2).model_copy(
        update={
            "timebase": "timeline",
            "exact_range": ExactRangeTarget(
                intervals=spans,
                track_ids=["host"],
                clips=range_geometry(p5, spans, ["host"]),
                media_seals={"host": range_media_seal(p5, "host")},
            ),
        }
    )
    apply_ranges(p5, [range_edit], defaults=defaults)

    assert deep_callers == []

    p6 = copy.deepcopy(ws.project)
    plan_defaults = copy.deepcopy(defaults)
    plan_defaults["tighten"]["min_gap_after_filler_sec"] = 0.0
    apply_edit_plan(
        p6,
        [{"track_id": "host", "start": 3.8, "end": 4.2, "applied": True, "review_required": False}],
        use_inaudible_opt=False,
        defaults=plan_defaults,
    )

    assert not any(path.endswith("cut_application.py") for path in deep_callers)


def test_apply_prefix_edits_cut_copy_matches_deep_copy_output(tmp_path, monkeypatch):
    ws = _audio_project(tmp_path, 200)
    ws.project.edit_decisions = [
        _decision("m1", 13.8, 14.2, kind=EditDecisionType.MUTE, reason="filler:um"),
        _decision("r-ok", 3.8, 4.2, reason="filler:uh"),
        _decision("r-held", 31.0, 31.5, reason="filler:er"),
        _decision("r-review", 23.8, 24.2, reason="filler:um", review_required=True),
        _decision("nl-other", 8.8, 9.2, reason="nl:range"),
    ]
    via_cut_copy = copy.deepcopy(ws.project)
    via_deep_copy = copy.deepcopy(ws.project)
    defaults = ws.effective_config()
    fixed_now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    class FixedDatetime:
        @staticmethod
        def now(_tz=None):
            return fixed_now

    monkeypatch.setattr(edit_log_archive, "datetime", FixedDatetime)

    def run_deterministic(project: EpisodeProject) -> int:
        counter = 0

        def next_uuid() -> uuid.UUID:
            nonlocal counter
            counter += 1
            return uuid.UUID(int=counter << 96)

        monkeypatch.setattr(uuid, "uuid4", next_uuid)
        return apply_prefix_edits(project, "filler:", config_key="tighten", defaults=defaults)

    applied_cut = run_deterministic(via_cut_copy)

    monkeypatch.setattr(cut_application, "_cut_copy", lambda proj: proj.model_copy(deep=True))
    applied_deep = run_deterministic(via_deep_copy)

    assert applied_cut == applied_deep == 2
    assert via_cut_copy.model_dump() == via_deep_copy.model_dump()


def test_caller_and_audit_paths_visit_no_word_individually(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_warm = _audio_project(tmp_path / "warm", 20)
    ws_warm.effective_config()

    # 1. EditService.held_by_checks
    ws_s_held = _audio_project(tmp_path / "held_s", 20)
    ws_l_held = _audio_project(tmp_path / "held_l", 2000)
    held_batch = [
        _decision("ok", 3.8, 4.2, reason="filler:uh", review_required=True),
        _decision("held", 31.0, 31.5, reason="filler:er", review_required=True),
    ]
    ws_s_held.project.edit_decisions = [d.model_copy() for d in held_batch]
    ws_l_held.project.edit_decisions = [d.model_copy() for d in held_batch]
    defaults_s_held = ws_s_held.effective_config()
    defaults_l_held = ws_l_held.effective_config()
    monkeypatch.setattr(ws_s_held, "effective_config", lambda: defaults_s_held)
    monkeypatch.setattr(ws_l_held, "effective_config", lambda: defaults_l_held)

    few_held = _deepcopy_calls(lambda: EditService(ws_s_held).held_by_checks())
    many_held = _deepcopy_calls(lambda: EditService(ws_l_held).held_by_checks())
    assert few_held > 0
    assert many_held == few_held

    # 2. EditService.apply_auto
    ws_s_auto = _audio_project(tmp_path / "auto_s", 20)
    ws_l_auto = _audio_project(tmp_path / "auto_l", 2000)
    auto_batch = [
        _decision("m1", 13.8, 14.2, kind=EditDecisionType.MUTE),
        _decision("r1", 3.8, 4.2, reason="filler:uh"),
        _decision("r-held", 31.0, 31.5, reason="filler:er"),
    ]
    ws_s_auto.project.edit_decisions = [d.model_copy() for d in auto_batch]
    ws_l_auto.project.edit_decisions = [d.model_copy() for d in auto_batch]
    defaults_s_auto = ws_s_auto.effective_config()
    defaults_l_auto = ws_l_auto.effective_config()
    monkeypatch.setattr(ws_s_auto, "effective_config", lambda: defaults_s_auto)
    monkeypatch.setattr(ws_l_auto, "effective_config", lambda: defaults_l_auto)

    with write_grant(WriteGrantKind.DISPATCHER):
        few_auto = _deepcopy_calls(lambda: EditService(ws_s_auto).apply_auto())
        many_auto = _deepcopy_calls(lambda: EditService(ws_l_auto).apply_auto())
    assert few_auto > 0
    assert many_auto == few_auto

    # 3. add_remove_decision (with coalescing)
    ws_s_add = _audio_project(tmp_path / "add_s", 20)
    ws_l_add = _audio_project(tmp_path / "add_l", 2000)
    adj = _decision("adj", 3.7, 3.82, reason="nl:range")
    ws_s_add.project.edit_decisions = [adj.model_copy()]
    ws_l_add.project.edit_decisions = [adj.model_copy()]
    defaults_s_add = ws_s_add.effective_config()
    defaults_l_add = ws_l_add.effective_config()
    defaults_s_add["tighten"]["min_gap_after_filler_sec"] = 0.0
    defaults_l_add["tighten"]["min_gap_after_filler_sec"] = 0.0

    few_add = _deepcopy_calls(
        lambda: add_remove_decision(
            ws_s_add.project,
            "host",
            3.8,
            4.2,
            reason="nl:range",
            use_inaudible_opt=False,
            defaults=defaults_s_add,
        )
    )
    many_add = _deepcopy_calls(
        lambda: add_remove_decision(
            ws_l_add.project,
            "host",
            3.8,
            4.2,
            reason="nl:range",
            use_inaudible_opt=False,
            defaults=defaults_l_add,
        )
    )
    assert few_add == many_add

    # 4. audio_audit per-track helpers (_without_transcript_gate, build_track_rms_caches, analyze_gate_overreach)
    ws_s_aud = _audio_project(tmp_path / "aud_s", 20)
    ws_l_aud = _audio_project(tmp_path / "aud_l", 2000)
    for ws in (ws_s_aud, ws_l_aud):
        ws.project.timeline.tracks[0].transcript_gate = True
        ws.project.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[ProcessingEffect(effect="agate", params={})],
            )
        ]
    defaults_s_aud = ws_s_aud.effective_config()
    defaults_l_aud = ws_l_aud.effective_config()

    few_helper = _deepcopy_calls(lambda: _without_transcript_gate(ws_s_aud.project, "host"))
    many_helper = _deepcopy_calls(lambda: _without_transcript_gate(ws_l_aud.project, "host"))
    assert few_helper == many_helper

    monkeypatch.setattr(
        timeline_render,
        "render_track_from_timeline",
        lambda snap, track, out, _cfg: (
            out.write_bytes((snap.workspace_path() / "raw" / "host.wav").read_bytes()) and out
        ),
    )
    few_cache = _deepcopy_calls(
        lambda: build_track_rms_caches(
            ws_s_aud.project,
            before_transcript_gate=True,
            track_ids=["host"],
            private_copy=True,
            unprocessed=False,
            defaults=defaults_s_aud,
        )
    )
    many_cache = _deepcopy_calls(
        lambda: build_track_rms_caches(
            ws_l_aud.project,
            before_transcript_gate=True,
            track_ids=["host"],
            private_copy=True,
            unprocessed=False,
            defaults=defaults_l_aud,
        )
    )
    assert few_cache == many_cache

    monkeypatch.setattr(
        audio_audit,
        "_pre_transcript_gate_cache",
        lambda proj, _tid, **_k: TrackRmsCache.from_recording(
            proj.workspace_path() / "raw" / "host.wav"
        ),
    )
    for ws in (ws_s_aud, ws_l_aud):
        stem = ws.project.artifacts_dir() / "tracks" / "host.wav"
        stem.parent.mkdir(parents=True, exist_ok=True)
        stem.write_bytes((ws.project.workspace_path() / "raw" / "host.wav").read_bytes())

    few_gate = _deepcopy_calls(
        lambda: analyze_gate_overreach(ws_s_aud.project, "host", defaults=defaults_s_aud)
    )
    many_gate = _deepcopy_calls(
        lambda: analyze_gate_overreach(ws_l_aud.project, "host", defaults=defaults_l_aud)
    )
    assert few_gate == many_gate


def test_caller_and_audit_paths_never_call_project_deep_model_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep_callers: list[str] = []
    real_model_copy = EpisodeProject.model_copy

    def guard_deep(self, *, update=None, deep=False):
        if deep:
            deep_callers.append(sys._getframe(1).f_code.co_filename)
        return real_model_copy(self, update=update, deep=deep)

    monkeypatch.setattr(EpisodeProject, "model_copy", guard_deep)

    ws_held = _audio_project(tmp_path / "held", 40)
    ws_held.project.edit_decisions = [
        _decision("ok", 3.8, 4.2, reason="filler:uh", review_required=True),
        _decision("held", 31.0, 31.5, reason="filler:er", review_required=True),
    ]
    EditService(ws_held).held_by_checks()

    ws_auto = _audio_project(tmp_path / "auto", 40)
    ws_auto.project.edit_decisions = [
        _decision("m1", 13.8, 14.2, kind=EditDecisionType.MUTE),
        _decision("r1", 3.8, 4.2, reason="filler:uh"),
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(ws_auto).apply_auto() == 2

    ws_add = _audio_project(tmp_path / "add", 40)
    add_defaults = ws_add.effective_config()
    add_defaults["tighten"]["min_gap_after_filler_sec"] = 0.0
    add_remove_decision(
        ws_add.project,
        "host",
        3.8,
        4.2,
        reason="nl:range",
        use_inaudible_opt=False,
        defaults=add_defaults,
    )

    ws_aud = _audio_project(tmp_path / "aud", 40)
    ws_aud.project.timeline.tracks[0].transcript_gate = True
    ws_aud.project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="agate", params={})],
        )
    ]
    aud_defaults = ws_aud.effective_config()
    monkeypatch.setattr(
        timeline_render,
        "render_track_from_timeline",
        lambda snap, track, out, _cfg: (
            out.write_bytes((snap.workspace_path() / "raw" / "host.wav").read_bytes()) and out
        ),
    )
    build_track_rms_caches(
        ws_aud.project,
        before_transcript_gate=True,
        track_ids=["host"],
        private_copy=True,
        unprocessed=False,
        defaults=aud_defaults,
    )
    monkeypatch.setattr(
        audio_audit,
        "_pre_transcript_gate_cache",
        lambda proj, _tid, **_k: TrackRmsCache.from_recording(
            proj.workspace_path() / "raw" / "host.wav"
        ),
    )
    stem = ws_aud.project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes((ws_aud.project.workspace_path() / "raw" / "host.wav").read_bytes())
    analyze_gate_overreach(ws_aud.project, "host", defaults=aud_defaults)

    assert deep_callers == []
