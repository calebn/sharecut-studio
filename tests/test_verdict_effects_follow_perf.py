"""Parity and reuse tests for #7594: ramp fast-skip, verdict key memos, follow, copies, probe."""

from __future__ import annotations

import itertools
import json
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_effects, verdict_cache, verdict_cache_inputs
from podcast_mcp.edits.cut_effects_cache import ramps_match_in_source
from podcast_mcp.edits.cut_placement import SOURCE_GEOMETRY_TOLERANCE_SEC
from podcast_mcp.edits.project_copy import timeline_copy
from podcast_mcp.edits.timeline_follow import (
    _moved_decision,
    _waits_on_the_clock,
    follow_cuts,
    follow_moves,
    pending_decisions_in_range,
)
from podcast_mcp.edits.timeline_moves import CutOut
from podcast_mcp.engines import media_probe
from podcast_mcp.engines.audio import GainRamp, PlacedSource, SourceAudio
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import (
    CutSpeech,
    CutSpeechTrack,
    CutSpeechWord,
    ExactRangeTarget,
    RangeInterval,
)
from podcast_mcp.models.pending_ops import ChapterProposal
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.tracks import dialogue_track_ids

# --- ramps_match_in_source -------------------------------------------------------------------


def _leaf(
    *ramps: GainRamp,
    start: float = 0.0,
    src: tuple[float, float] = (10.0, 20.0),
    rate: float = 1.0,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
) -> PlacedSource:
    source = SourceAudio(Path("a.wav"), src[0], src[1], fade_in_sec=fade_in, fade_out_sec=fade_out)
    return PlacedSource(source, start, tuple(ramps), rate)


def _match(leaf: PlacedSource, before: PlacedSource) -> bool:
    return ramps_match_in_source(
        leaf,
        before,
        is_manual_long_fade=cut_effects._is_manual_long_fade,
        tolerance=SOURCE_GEOMETRY_TOLERANCE_SEC,
    )


def _ramps(shift: float = 0.0) -> tuple[GainRamp, GainRamp]:
    return (
        GainRamp(shift + 0.0, shift + 0.2, True, "tri", True),
        GainRamp(shift + 9.7, shift + 10.0, False, "tri", True),
    )


def test_a_shifted_leaf_with_the_same_source_ramps_matches() -> None:
    assert _match(_leaf(*_ramps(-3.3), start=-3.3), _leaf(*_ramps(), start=0.0))
    assert _match(_leaf(*_ramps()), _leaf(*_ramps()))
    assert _match(_leaf(), _leaf(start=4.0))


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_leaf(_ramps()[0]), id="fewer_ramps"),
        pytest.param(_leaf(*reversed(_ramps())), id="order"),
        pytest.param(_leaf(GainRamp(0.0, 0.2, False, "tri", True), _ramps()[1]), id="rising"),
        pytest.param(_leaf(GainRamp(0.0, 0.2, True, "qsin", True), _ramps()[1]), id="curve"),
        pytest.param(_leaf(GainRamp(0.0, 0.2 + 2e-6, True, "tri", True), _ramps()[1]), id="end"),
        pytest.param(_leaf(GainRamp(2e-6, 0.2, True, "tri", True), _ramps()[1]), id="start"),
    ],
)
def test_a_changed_ramp_does_not_match(other: PlacedSource) -> None:
    assert not _match(other, _leaf(*_ramps()))


def test_a_long_manual_fade_must_be_one_on_both_sides() -> None:
    manual = _leaf(GainRamp(0.0, 1.5, True, "tri", True), fade_in=1.5)
    crossfade = replace(manual, ramps=(GainRamp(0.0, 1.5, True, "tri", False),))
    assert not _match(manual, crossfade)
    assert not _match(crossfade, manual)
    # A manual long fade's shortened ramp is not compared; it is not an effect of a cut.
    shorter = replace(manual, ramps=(GainRamp(0.0, 1.2, True, "tri", True),))
    assert _match(shorter, manual)


def test_ramps_are_compared_clamped_to_the_leaf_and_through_its_rate() -> None:
    # Both ends clamp to [src_start, src_end], so ramps reaching past it agree there.
    wide = _leaf(GainRamp(-2.0, 0.2, True, "tri", True))
    wider = _leaf(GainRamp(-5.0, 0.2, True, "tri", True))
    assert _match(wide, wider)
    # A different rate moves where a timeline ramp lands on the source clock.
    slow = _leaf(*_ramps(), rate=1.01)
    assert not _match(slow, _leaf(*_ramps()))
    assert _match(slow, _leaf(*_ramps(50.0), rate=1.01, start=50.0))


def _ramp_project(root: Path, shift: float, *, crossfade: bool) -> tuple[Any, Any]:
    project = EpisodeProject.create("ramps", str(root))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60),
        )
    ]
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=10, timeline_start=0),
        Clip(
            id="b",
            track_id="host",
            source_start=10.1,
            source_end=30.3,
            timeline_start=10,
            fade_in_ms=200,
            fade_out_ms=300,
            join_in_mode=ClipJoinMode.CROSSFADE if crossfade else ClipJoinMode.FADE,
        ),
        Clip(
            id="c",
            track_id="host",
            source_start=31,
            source_end=40,
            timeline_start=30.2,
            fade_in_ms=150,
        ),
    ]
    candidate = project.model_copy(deep=True)
    candidate.clips[0].source_end = 10 - shift
    candidate.clips[1].timeline_start = 10 - shift
    candidate.clips[2].timeline_start = 30.2 - shift
    return project, candidate


@pytest.mark.parametrize("crossfade", [False, True])
@pytest.mark.parametrize("shift", [0.3, 1.1, 3.7])
def test_a_shifted_downstream_leaf_skips_its_envelopes_with_the_same_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shift: float, crossfade: bool
) -> None:
    project, candidate = _ramp_project(tmp_path, shift, crossfade=crossfade)
    real = cut_effects._leaf_effect_envelopes
    calls: list[PlacedSource] = []

    def counting(leaf: PlacedSource) -> Any:
        calls.append(leaf)
        return real(leaf)

    monkeypatch.setattr(cut_effects, "_leaf_effect_envelopes", counting)
    fast = cut_effects.completed_audio_effects(
        project, candidate, frozenset({"remove"}), defaults={}
    )
    fast_calls = len(calls)
    calls.clear()
    monkeypatch.setattr(cut_effects, "ramps_match_in_source", lambda *_a, **_k: False)
    slow = cut_effects.completed_audio_effects(
        project, candidate, frozenset({"remove"}), defaults={}
    )
    assert fast == slow
    assert fast_calls < len(calls)


# --- verdict key -----------------------------------------------------------------------------

SR, DUR, CUT = 16_000, 120, 43.041


def _wav(root: Path) -> None:
    rng = np.random.default_rng(3)
    audio = rng.normal(0.0, 0.0003, DUR * SR)
    path = root / "raw" / "host.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, SR, 0, "NONE", "NONE"))
        handle.writeframes((audio * 32767).astype("<i2").tobytes())


def _key_project(root: Path) -> EpisodeProject:
    _wav(root)
    project = EpisodeProject.create("keys", str(root))
    project.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=DUR, sample_rate=SR, channels=1),
        )
    ]
    bounds = [0, 20, 29.88, 51.49, 60, 70, 80, 91.11, 100, 110, 120]
    project.clips = [
        Clip(
            id=f"h{i}",
            track_id="host",
            source_start=a,
            source_end=b,
            timeline_start=a,
            fade_in_ms=40 + 10 * (i % 4),
            fade_out_ms=20 * (i % 3),
            gain_db=-1.5 if i == 6 else 0.0,
            fade_in_curve=FadeCurve.LINEAR if i % 5 else FadeCurve.EQUAL_POWER,
        )
        for i, (a, b) in enumerate(itertools.pairwise(bounds))
    ]
    words = [
        TranscriptWord(text=f"w{i}", start=round(t, 3), end=round(t + 0.35, 3))
        for i, t in enumerate(np.arange(1.0, DUR - 2, 0.9))
    ]
    project.transcripts = [Transcript(track_id="host", words=words)]
    project.timeline.duration_sec = DUR
    return project


def _edit() -> EditDecision:
    return EditDecision(
        id="e",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=CUT,
        end=round(CUT + 0.35, 3),
        reason="filler:um",
        applied=False,
    )


def _key(project: EpisodeProject, cut: float = CUT) -> str | None:
    return verdict_cache.verdict_key(
        project,
        _edit(),
        defaults=load_defaults(),
        manual=False,
        batch=[],
        span=(cut, round(cut + 0.35, 3)),
        base_profile="base",
    )


def _reference_ramps(
    clip: Clip, near: Callable[..., Any], opens: bool, closes: bool
) -> tuple[str, str] | None:
    ramps = verdict_cache_inputs._outside_ramps(clip, near, opens, closes)
    return None if not ramps else (repr(ramps), verdict_cache_inputs._dumps(ramps))


def _downstream(project: EpisodeProject) -> verdict_cache_inputs.Encoded:
    near = verdict_cache._words_near(project)
    scan = verdict_cache._scan_window_clips(project, _edit(), (CUT - 6, CUT + 6, 30, 60), near)
    assert scan is not None
    return scan.downstream


def _reference_downstream(project: EpisodeProject, lo: float = CUT - 6, hi: float = CUT + 6) -> str:
    near = verdict_cache._words_near(project)
    found: list[Any] = []
    for c in project.clips:
        in_window = c.timeline_start < hi and c.timeline_end > lo
        if in_window or c.timeline_end >= lo:
            ramps = verdict_cache_inputs._outside_ramps(
                c,
                near,
                c.timeline_start < lo or not in_window,
                c.timeline_end > hi or not in_window,
            )
            if ramps:
                found.append(ramps)
    found.sort(key=repr)
    return verdict_cache.canonical_json(found)


def test_downstream_is_the_json_of_the_sorted_outside_ramps(tmp_path: Path) -> None:
    project = _key_project(tmp_path)
    expected = _reference_downstream(project)
    assert _downstream(project).raw == expected
    with batch_scope():
        assert _downstream(project).raw == expected
        assert _downstream(project).raw == expected


def test_a_batch_reuses_each_clips_ramps_and_misses_when_words_or_the_clip_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _key_project(tmp_path)
    real = verdict_cache_inputs._outside_ramps
    made: list[str] = []

    def counting(clip: Any, near: Callable[..., Any], opens: bool, closes: bool) -> Any:
        made.append(clip.id)
        return real(clip, near, opens, closes)

    monkeypatch.setattr(verdict_cache_inputs, "_outside_ramps", counting)

    def checked() -> tuple[str, int]:
        """The batch's downstream JSON, how many ramps it made, and its equality to a cold scan."""
        raw = _downstream(project).raw
        made_now = len(made)
        assert raw == _reference_downstream(project)
        return raw, made_now

    with batch_scope():
        first, built = checked()
        assert built
        assert _downstream(project).raw == first
        assert len(made) == built * 2  # only the reference above made more
        made.clear()
        # A ripple moves downstream clips on the timeline and leaves their ramps alone.
        for clip in project.clips[7:]:
            clip.timeline_start += 1.25
        assert checked()[1] == 0
        made.clear()
        # A word an edge reads changes: its ramps are made again.
        word = next(w for w in project.transcripts[0].words if 69 < w.start < 71)
        word.text = "changed"
        after_word, rebuilt = checked()
        assert rebuilt
        assert after_word != first
        made.clear()
        # A clip's fade or gain changes: that clip's ramps are made again.
        project.clips[6].fade_out_ms += 30
        project.clips[7].gain_db = -3.0
        assert checked()[1]
    made.clear()
    assert checked()[1] == built


def test_a_replaced_word_list_misses_the_memo(tmp_path: Path) -> None:
    project = _key_project(tmp_path)
    with batch_scope():
        before = _downstream(project).raw
        transcript = project.transcripts[0]
        transcript.words = [
            w.model_copy(update={"text": "new"}) if 69 < w.start < 71 else w
            for w in transcript.words
        ]
        assert _downstream(project).raw == _reference_downstream(project)
        assert _downstream(project).raw != before


def test_the_key_is_the_same_with_and_without_the_memos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _key_project(tmp_path)
    keys = [_key(project, cut) for cut in (CUT, 44.5, 31.0, 90.3)]
    assert all(keys)
    with batch_scope():
        assert [_key(project, cut) for cut in (CUT, 44.5, 31.0, 90.3)] == keys
        assert [_key(project, cut) for cut in (CUT, 44.5, 31.0, 90.3)] == keys
    # The reference builds each clip's ramps without any memo and sorts them as before.
    monkeypatch.setattr(verdict_cache, "outside_ramps_encoded", _reference_ramps)
    assert [_key(project, cut) for cut in (CUT, 44.5, 31.0, 90.3)] == keys


def test_the_policy_input_hashes_as_the_plain_list_did(tmp_path: Path) -> None:
    project = _key_project(tmp_path)
    edit = _edit()
    span = (CUT, round(CUT + 0.35, 3))
    args = (project, edit, load_defaults(), False, [], span, "base")
    payload = verdict_cache._payload(*args)
    assert payload is not None
    plain = dict(payload, policy=json.loads(payload["policy"].raw))
    assert verdict_cache._digest(payload) == verdict_cache._digest(plain)
    with batch_scope():
        again = verdict_cache._payload(*args)
        assert again is not None
        assert again["policy"].raw == payload["policy"].raw


# --- timeline follow -------------------------------------------------------------------------


def _follow_project() -> EpisodeProject:
    project = EpisodeProject.create("follow", "/tmp/follow-7594")
    project.tracks = [
        Track(id="host", label="Host", role=TrackRole.DIALOGUE),
        Track(id="guest", label="Guest", role=TrackRole.DIALOGUE),
        Track(id="music", label="Music", role=TrackRole.MUSIC),
    ]
    return project


def _decisions() -> list[EditDecision]:
    span = RangeInterval(start=40.0, end=41.0)
    speech = CutSpeech(
        spans=[span],
        tracks=[
            CutSpeechTrack(
                track_id="guest",
                speaker="G",
                words=[CutSpeechWord(text="hi", timeline_start=40.1, timeline_end=40.3)],
            )
        ],
    )
    exact = ExactRangeTarget(intervals=[span], track_ids=["host"], clips=[], media_seals={})
    clocks: dict[str, dict[str, Any]] = {
        "timeline": {"timebase": "timeline", "start": 50.0, "end": 51.0},
        "source": {"timebase": "source", "start": 50.0, "end": 51.0},
        "exact": {"exact_range": exact, "start": 40.0, "end": 41.0},
        "chapter": {"chapter_proposal": ChapterProposal(time=60.0, title="C", end=62.0)},
        "span": {"source_timeline_span": RangeInterval(start=70.0, end=71.0)},
        "speech": {"cut_speech": speech, "start": 40.0, "end": 41.0},
        "plain": {"start": 55.0, "end": 56.0},
    }
    named: dict[str, dict[str, Any]] = {
        "none": {},
        "host": {"track_id": "host"},
        "ids": {"track_ids": ["host", "guest"]},
        "music": {"track_id": "music"},
        "gone": {"track_id": "nobody"},
    }
    flags: dict[str, dict[str, Any]] = {"waits": {"applied": False}, "applied": {"applied": True}}
    found = []
    for (cn, clock), (nn, name), (fn, flag) in itertools.product(
        clocks.items(), named.items(), flags.items()
    ):
        found.append(
            EditDecision(
                id=f"{cn}-{nn}-{fn}",
                type=EditDecisionType.REMOVE,
                reason="filler:um",
                **{"start": 0.0, "end": 0.0, **clock, **name, **flag},
            )
        )
    return found


def _reference_on_moved(project: EpisodeProject, edit: EditDecision, track_ids: Any) -> bool:
    named = edit.track_ids or ([edit.track_id] if edit.track_id else [])
    tracks = named or dialogue_track_ids(project) or [track.id for track in project.tracks]
    return bool(tracks) and set(tracks) <= set(track_ids)


def _reference_follow_moves(
    project: EpisodeProject, decisions: list[EditDecision], moves: list[Any]
) -> list[EditDecision]:
    from podcast_mcp.edits.move_places import Chain

    after = list(decisions)
    for tracks, group in itertools.groupby(moves, key=lambda move: move[0]):
        chain = Chain([move for _, move in group])
        after = [
            _moved_decision(project, edit, chain)
            if _waits_on_the_clock(edit) and _reference_on_moved(project, edit, tracks)
            else edit
            for edit in after
        ]
    return after


@pytest.mark.parametrize(
    "groups",
    [
        [(("host", "guest"), CutOut(((10.0, 12.0),)))],
        [(("host",), CutOut(((10.0, 12.0),))), (("host", "guest"), CutOut(((20.0, 21.0),)))],
        [((), CutOut(((10.0, 12.0),)))],
        [(("guest", "host", "music"), CutOut(((45.0, 50.5),)))],
    ],
)
def test_follow_moves_equals_the_unfiltered_pass(groups: list[Any]) -> None:
    moves = bool(groups[0][0])
    project, decisions = _follow_project(), _decisions()
    assert follow_moves(project, decisions, groups) == _reference_follow_moves(
        project, decisions, groups
    )
    moved = follow_moves(project, decisions, groups)
    assert any(a is not b for a, b in zip(moved, decisions, strict=True)) is moves


@pytest.mark.parametrize("tracks", [None, ["host"], ["host", "guest"], []])
def test_follow_cuts_equals_the_unfiltered_pass(tracks: list[str] | None) -> None:
    from podcast_mcp.edits.move_places import Chain

    project, reference = _follow_project(), _follow_project()
    project.editorial.edit_decisions = _decisions()
    reference.editorial.edit_decisions = _decisions()
    follow_cuts(project, [(10.0, 12.0), (30.0, 33.0)], tracks)
    chain = Chain([CutOut(((10.0, 12.0), (30.0, 33.0)))])
    moved = set(dialogue_track_ids(reference) if tracks is None else tracks)
    reference.editorial.edit_decisions = [
        _moved_decision(reference, edit, chain)
        if _waits_on_the_clock(edit) and _reference_on_moved(reference, edit, moved)
        else edit
        for edit in reference.editorial.edit_decisions
    ]
    assert project.editorial.edit_decisions == reference.editorial.edit_decisions


def test_pending_decisions_in_range_names_the_same_decisions() -> None:
    project = _follow_project()
    project.editorial.edit_decisions = _decisions()
    found = pending_decisions_in_range(project, 49.0, 52.0, ["host", "guest"])
    expected = [
        e.id
        for e in project.editorial.edit_decisions
        if not e.applied
        and e.timebase == "timeline"
        and e.exact_range is None
        and _reference_on_moved(project, e, ["host", "guest"])
        and e.start < 52.0 - 1e-9
        and e.end > 49.0 + 1e-9
    ]
    assert found == expected
    assert found


# --- copies and probe ------------------------------------------------------------------------


def test_timeline_copy_gives_each_track_its_own_nested_state() -> None:
    project = _follow_project()
    project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=5)
    copied = timeline_copy(project.timeline)
    assert copied.tracks == project.tracks
    assert all(a is not b for a, b in zip(copied.tracks, project.tracks, strict=True))
    assert copied.tracks[0].media is not project.tracks[0].media
    assert copied.tracks[0].model_fields_set == project.tracks[0].model_fields_set
    copied.tracks[0].label = "changed"
    assert copied.tracks[0].media is not None
    copied.tracks[0].media.duration_sec = 9
    assert project.tracks[0].label == "Host"
    assert project.tracks[0].media is not None
    assert project.tracks[0].media.duration_sec == 5


def test_a_batch_reads_a_files_riff_head_once_for_the_audio_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    reads: list[Path] = []
    real = media_probe._is_riff_wave

    def counting(path: Path) -> bool:
        reads.append(path)
        return real(path)

    monkeypatch.setattr(media_probe, "_is_riff_wave", counting)
    with batch_scope():
        assert [media_probe.audio_start_sec(wav) for _ in range(5)] == [0.0] * 5
        assert not media_probe.has_several_audio_streams(wav)
    assert reads == [wav]
    assert media_probe.audio_start_sec(wav) == 0.0
    assert reads == [wav, wav]
    # A rewritten file misses.
    with batch_scope():
        assert media_probe.audio_start_sec(wav) == 0.0
        wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"x" * 8)
        assert media_probe.audio_start_sec(wav) == 0.0
    assert len(reads) == 4


def test_a_missing_file_still_falls_through_to_the_probe_message(tmp_path: Path) -> None:
    with batch_scope(), pytest.raises(Exception, match="missing"):
        media_probe.audio_start_sec(tmp_path / "gone.m4a")
