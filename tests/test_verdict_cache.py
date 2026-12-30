"""An approval reuses the check of a cut whose neighbourhood did not change (#1958)."""

from __future__ import annotations

import itertools
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_application, cut_policy, cut_safety, verdict_cache
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_source_remove import precompute_verdicts
from podcast_mcp.edits.cut_speech import LaneSourceExtent, UnconfirmedCutSpeech
from podcast_mcp.engines.audio import placed_sources, sources
from podcast_mcp.engines.clips_ops import crossfade_borrow_sec, join_render_fields
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.engines.track_placement import placed_track_audio
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    CutIntent,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.editorial import RangeInterval
from source_review_helpers import _cut

SR = 16_000
SECONDS = 40
IDS = ["near", "far"]


def _project(tmp_path: Path, *, cuts=((5.0, 5.4), (30.0, 30.4))) -> EpisodeProject:
    path = tmp_path / "raw" / "host.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(1).normal(0.0, 0.0003, SECONDS * SR)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        handle.writeframes((noise * 32767).astype("<i2").tobytes())
    project = EpisodeProject.create("verdict cache", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=SECONDS, sample_rate=SR, channels=1),
        )
    ]
    project.clips = [
        Clip(id="host", track_id="host", source_start=0, source_end=SECONDS, timeline_start=0)
    ]
    project.timeline.duration_sec = SECONDS
    project.edit_decisions = [_cut(i, a, b) for i, (a, b) in zip(IDS, cuts, strict=True)]
    return project


_KEY_ARGS = {
    "defaults": load_defaults(),
    "manual": False,
    "batch": (),
    "span": (5.0, 5.4),
    "base_profile": "test-base",
}


@pytest.fixture
def cache_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    monkeypatch.setattr(verdict_cache, "READ_SEC", 2.0)


def _spy_observations(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = cut_safety.observe_source_cut

    def spy(project, edit, **kwargs):
        seen.append(edit.id)
        return real(project, edit, **kwargs)

    monkeypatch.setattr(cut_safety, "observe_source_cut", spy)
    return seen


def _approve(project: EpisodeProject) -> list:
    held: list = []
    approve_edits(project, IDS, defaults=load_defaults(), held_out=held, asked_out=[])
    return held


def test_the_cache_is_on_by_default_and_off_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(verdict_cache.ENABLE_ENV, raising=False)
    monkeypatch.delenv(verdict_cache.VERIFY_ENV, raising=False)
    assert verdict_cache.enabled()
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    project = _project(tmp_path)
    assert precompute_verdicts(project, IDS, defaults=load_defaults()) == 0
    assert len(verdict_cache._STORE) == 0


def test_a_precomputed_cut_is_not_observed_again_and_decides_the_same(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain_dir, cached_dir = tmp_path / "plain", tmp_path / "cached"
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    plain = _project(plain_dir)
    _approve(plain)

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    project = _project(cached_dir)
    assert precompute_verdicts(project, IDS, defaults=load_defaults()) == 2
    assert len(verdict_cache._STORE) == 2
    seen = _spy_observations(monkeypatch)
    _approve(project)

    assert seen == []
    assert [(c.source_start, c.source_end, c.timeline_start) for c in project.clips] == [
        (c.source_start, c.source_end, c.timeline_start) for c in plain.clips
    ]
    assert [e.id for e in project.edit_decisions] == [e.id for e in plain.edit_decisions]


def test_a_cut_beside_another_is_precomputed_as_the_approval_will_see_it(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    cuts = ((5.0, 5.4), (6.0, 6.4))
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    plain = _project(tmp_path / "plain", cuts=cuts)
    _approve(plain)

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    project = _project(tmp_path / "cached", cuts=cuts)
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert seen == []
    assert [(c.source_start, c.source_end, c.timeline_start) for c in project.clips] == [
        (c.source_start, c.source_end, c.timeline_start) for c in plain.clips
    ]


def test_every_input_of_the_check_changes_the_key(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    defaults = load_defaults()

    def key(**over):
        args = {
            "defaults": defaults,
            "manual": False,
            "batch": (),
            "span": (5.0, 5.4),
            "base_profile": "test-base",
        }
        return verdict_cache.verdict_key(project, edit, **{**args, **over})

    base = key()
    assert base is not None and key() == base
    assert key(manual=True) != base
    assert key(span=(5.0, 5.5)) != base
    assert (
        key(defaults={**defaults, "tighten": {**defaults["tighten"], "filler_pad_mode": "x"}})
        != base
    )

    project.tracks[0].gain_db = -3.0
    assert key() != base
    project.tracks[0].gain_db = 0.0
    assert key() == base

    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=4, timeline_start=0),
        Clip(id="b", track_id="host", source_start=4, source_end=SECONDS, timeline_start=4),
    ]
    joined = key()
    assert joined != base
    project.clips[1].fade_in_ms = 10
    assert key() != joined
    project.clips[1].fade_in_ms = 0
    project.clips[0].fade_in_ms = 10
    assert key() != joined  # a ramp where a clip leaves the window is still assessed (#2365)
    project.clips[0].fade_in_ms = 0

    far = project.clips[0].model_copy(
        update={"id": "far", "source_start": 0, "source_end": 3, "timeline_start": 35.0}
    )
    project.clips.append(far)
    assert key() != base  # the same recording plays again somewhere else


def test_a_fade_inside_a_second_widens_the_window(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    base = verdict_cache.verdict_key(project, edit, **_KEY_ARGS)
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=12.0, timeline_start=0),
        Clip(id="b", track_id="host", source_start=12.0, source_end=SECONDS, timeline_start=12.0),
    ]
    assert base is not None
    assert verdict_cache.verdict_key(project, edit, **_KEY_ARGS) == base
    project.clips[1].fade_in_ms = 800
    widened = verdict_cache.verdict_key(project, edit, **_KEY_ARGS)
    assert widened is not None and widened != base
    project.clips[1].fade_in_ms = 1000
    assert verdict_cache.verdict_key(project, edit, **_KEY_ARGS) not in (None, widened)


def _with_guest(project: EpisodeProject) -> EpisodeProject:
    project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=SECONDS, sample_rate=SR, channels=1),
        )
    )
    return project


def _guest_clips(head: float, fade_in_ms: int) -> list[Clip]:
    return [
        Clip(id="g0", track_id="guest", source_start=0, source_end=head, timeline_start=0),
        Clip(
            id="g1",
            track_id="guest",
            source_start=head,
            source_end=SECONDS,
            timeline_start=head,
            fade_in_ms=fade_in_ms,
        ),
    ]


@pytest.mark.parametrize("track", ["host", "guest"])
def test_a_ramp_over_a_second_in_the_window_refuses_the_key_and_one_outside_keeps_it(
    tmp_path: Path, track: str
) -> None:
    project = _with_guest(_project(tmp_path))
    edit = project.edit_decisions[0]
    host = [Clip(id="h", track_id="host", source_start=0, source_end=SECONDS, timeline_start=0)]

    def key(head: float, fade_in_ms: int) -> str | None:
        if track == "host":
            project.clips = _host_clips(head, fade_in={1: fade_in_ms}) + _guest_clips(1.0, 0)
        else:
            project.clips = host + _guest_clips(head, fade_in_ms)
        return verdict_cache.verdict_key(project, edit, **_KEY_ARGS)

    assert key(6.0, 1000) is not None
    assert key(6.0, 1001) is None
    assert verdict_cache.key_parts(project, edit, **_KEY_ARGS) is None
    assert key(20.0, 1001) is not None
    assert verdict_cache.key_parts(project, edit, **_KEY_ARGS) is not None


def test_a_short_clip_whose_fade_runs_into_the_window_keys_on_its_length(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    near, far = project.edit_decisions

    def key(edit: EditDecision, clips: list[Clip]) -> str:
        project.clips = clips
        span = (edit.start, edit.end)
        found = verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": span})
        assert found is not None
        return found

    assert key(near, _host_clips(11.3, 12.9, fade_in={1: 1000})) != key(
        near, _host_clips(11.3, 13.5, fade_in={1: 1000})
    )
    assert key(far, _host_clips(22.6, 24.4, fade_out={1: 1000})) != key(
        far, _host_clips(21.0, 24.4, fade_out={1: 1000})
    )
    assert key(near, _host_clips(11.3, 14.0, fade_in={1: 1000})) == key(
        near, _host_clips(11.3, 15.0, fade_in={1: 1000})
    )


def _host_clips(
    *edges: float,
    offset: float = 0.0,
    fade_in: dict[int, int] | None = None,
    fade_out: dict[int, int] | None = None,
) -> list[Clip]:
    bounds = [0.0, *edges, float(SECONDS)]
    return [
        Clip(
            id=f"h{i}",
            track_id="host",
            source_start=a,
            source_end=b,
            timeline_start=a + offset,
            fade_in_ms=(fade_in or {}).get(i, 0),
            fade_out_ms=(fade_out or {}).get(i, 0),
        )
        for i, (a, b) in enumerate(itertools.pairwise(bounds))
    ]


@pytest.mark.parametrize(
    "clips",
    [
        _host_clips(5.4, fade_in={1: 3000}),
        _host_clips(7.0, fade_out={0: 3000}),
    ],
    ids=["ramp-from-the-cut-edge", "ramp-through-the-cut"],
)
def test_a_long_fade_that_plays_into_a_cut_s_window_is_checked_again(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch, clips: list[Clip]
) -> None:
    project = _project(tmp_path)
    project.clips = clips
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert seen == ["near"]


def test_a_long_fade_far_from_both_cuts_leaves_their_checks_cached(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    project.clips = _host_clips(15.0, fade_out={0: 3000}, fade_in={1: 3000})
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert seen == []


def test_a_far_long_fade_changed_after_the_warm_is_never_served_from_the_cache(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    project.clips = _host_clips(15.0, fade_out={0: 3000})
    precompute_verdicts(project, IDS, defaults=load_defaults())
    project.clips[0].fade_out_ms = 2500
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert seen == ["far", "near"]


def test_a_long_fade_is_found_on_the_timeline_when_the_clips_sit_later_than_their_source(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    project.clips = _host_clips(5.4, offset=50.0, fade_in={1: 3000})
    project.timeline.duration_sec = SECONDS + 50.0
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert seen == ["near"]


def test_a_cut_far_from_the_window_does_not_change_the_key(tmp_path: Path, cache_on: None) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "batch": (),
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.verdict_key(project, edit, **kwargs)
    project.clips = [
        Clip(id="host", track_id="host", source_start=0, source_end=30, timeline_start=0),
        Clip(id="tail", track_id="host", source_start=30.4, source_end=40, timeline_start=30),
    ]
    assert verdict_cache.verdict_key(project, edit, **kwargs) == base


def test_a_changed_recording_is_not_served_from_the_cache(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    precompute_verdicts(project, IDS, defaults=load_defaults())
    path = tmp_path / "raw" / "host.wav"
    data = path.read_bytes()
    path.write_bytes(data[:-2] + b"\x01\x00")
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert sorted(seen) == ["far", "near"]


def test_an_outcome_read_through_an_unreadable_file_is_not_remembered() -> None:
    with verdict_cache.recording() as marks:
        verdict_cache.mark_unstable()
    entry = verdict_cache.CachedVerdict(None, None, "", "")  # type: ignore[arg-type]
    verdict_cache.store("k", entry, marks)
    assert verdict_cache.lookup("k") is None
    verdict_cache.store("k", entry, [])
    assert verdict_cache.lookup("k") is entry


def test_verify_mode_rechecks_every_hit_and_agrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    monkeypatch.setattr(verdict_cache, "READ_SEC", 2.0)
    project = _project(tmp_path)
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    _approve(project)
    assert set(seen) == {"far", "near"}


def test_verify_mode_fails_when_an_entry_is_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    monkeypatch.setattr(verdict_cache, "READ_SEC", 2.0)
    project = _project(tmp_path)
    precompute_verdicts(project, IDS, defaults=load_defaults())
    with verdict_cache._STORE.lock:
        for key in list(verdict_cache._STORE._data):
            good = verdict_cache._STORE._data[key]
            verdict_cache._STORE._data[key] = verdict_cache.CachedVerdict(
                good.observation, good.outcome, "tampered", good.pads
            )
    with pytest.raises(AssertionError, match="differs from a full check"):
        _approve(project)


def test_cut_application_names_the_cache_module() -> None:
    assert cut_application.verdict_cache is verdict_cache


def test_the_production_window_sees_a_change_four_seconds_away(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "batch": (),
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.verdict_key(project, edit, **kwargs)
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=9.4, timeline_start=0),
        Clip(id="b", track_id="host", source_start=9.4, source_end=SECONDS, timeline_start=9.4),
    ]
    assert verdict_cache.verdict_key(project, edit, **kwargs) != base


def test_a_batch_cut_changes_the_key_only_when_it_maps_into_the_window(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.verdict_key(project, edit, batch=(), **kwargs)
    near = (LaneSourceExtent("host", 6.0, 6.4),)
    far = (LaneSourceExtent("host", 35.0, 35.4),)
    elsewhere = (LaneSourceExtent("host", 36.0, 36.4),)
    assert verdict_cache.verdict_key(project, edit, batch=near, **kwargs) != base
    assert verdict_cache.verdict_key(project, edit, batch=far, **kwargs) == (
        verdict_cache.verdict_key(project, edit, batch=elsewhere, **kwargs)
    )


def test_the_policy_tables_are_part_of_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "batch": (),
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.verdict_key(project, edit, **kwargs)
    monkeypatch.setattr(cut_policy, "CUT_EDGE_CHECKS", {})
    assert verdict_cache.verdict_key(project, edit, **kwargs) != base


def test_a_changed_word_near_the_cut_changes_the_key(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hello", start=4.6, end=5.0)])
    ]
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "batch": (),
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.verdict_key(project, edit, **kwargs)
    project.transcripts[0].words[0].text = "hullo"
    assert verdict_cache.verdict_key(project, edit, **kwargs) != base


@pytest.mark.parametrize("initially_suppressed", [False, True])
def test_a_cached_approval_observes_changed_speech_on_a_timed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initially_suppressed: bool
) -> None:
    project = _project(tmp_path)
    # Timeline 30.0 to 30.4 maps to peer source 18.0 to 18.4 after the timing step.
    project.clips[0].source_id = "host-recording"
    project.clips.append(
        Clip(
            id="peer",
            track_id="peer",
            source_id="peer-recording",
            source_start=0,
            source_end=SECONDS,
            timeline_start=0,
            timing=ClipTiming(steps=[TimingStep(at=5, delta_sec=12)]),
        )
    )
    peer_wav = tmp_path / "raw" / "peer.wav"
    peer_wav.write_bytes((tmp_path / "raw" / "host.wav").read_bytes())
    peer_media = MediaAsset(path="raw/peer.wav", duration_sec=SECONDS, sample_rate=SR, channels=1)
    project.tracks.append(Track(id="peer", label="Peer", role=TrackRole.DIALOGUE, media=peer_media))
    project.sources = [
        SourceRecording(id="host-recording", path="raw/host.wav", duration_sec=SECONDS),
        SourceRecording(id="peer-recording", path="raw/peer.wav", duration_sec=SECONDS),
    ]
    project.transcripts = [
        Transcript(track_id="peer", words=[TranscriptWord(text="primary", start=30.1, end=30.3)]),
        Transcript(
            track_id="peer",
            source_id="peer-recording",
            words=[TranscriptWord(text="peer speech", start=18.1, end=18.3)],
        ),
    ]
    edit = _cut(
        "selected",
        30,
        30.4,
        source_id="host-recording",
        source_timeline_span=RangeInterval(start=30, end=30.4),
    )
    project.edit_decisions = [edit]
    defaults = load_defaults()
    defaults["tighten"]["speech_energy_guard"]["enabled"] = False
    peer_word = project.transcripts[1].words[0]

    def approve(suppressed: bool) -> str:
        peer_word.suppressed = suppressed
        candidate = project.model_copy(deep=True)
        try:
            assert approve_edits(candidate, [edit.id], defaults=defaults) == 1
        except UnconfirmedCutSpeech as exc:
            return str(exc)
        return "applied"

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "0")
    before = approve(initially_suppressed)
    after = approve(not initially_suppressed)
    assert (before == "applied") is initially_suppressed
    assert (after == "applied") is not initially_suppressed
    assert "peer speech" in (after if initially_suppressed else before)

    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    assert approve(initially_suppressed) == before
    assert len(verdict_cache._STORE) > 0
    assert approve(not initially_suppressed) == after


def test_a_verdict_is_not_cached_when_its_window_is_inside_a_timing_hole(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[1]
    project.clips[0].timing = ClipTiming(steps=[TimingStep(at=20, delta_sec=20)])
    assert (
        verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": (edit.start, edit.end)})
        is None
    )


def test_a_transcript_with_no_words_still_gets_a_verdict_key(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.transcripts = [Transcript(track_id="host", words=[])]
    key = verdict_cache.verdict_key(
        project,
        project.edit_decisions[0],
        defaults=load_defaults(),
        manual=False,
        batch=(),
        span=(5.0, 5.4),
        base_profile="test-base",
    )
    assert key is not None


def test_key_parts_name_the_input_that_moved_the_key(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    kwargs = {
        "defaults": load_defaults(),
        "manual": False,
        "batch": (),
        "span": (5.0, 5.4),
        "base_profile": "test-base",
    }
    base = verdict_cache.key_parts(project, edit, **kwargs)
    assert base is not None and "heard" in base
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=4, timeline_start=0),
        Clip(id="b", track_id="host", source_start=4, source_end=SECONDS, timeline_start=4),
    ]
    moved = verdict_cache.key_parts(project, edit, **kwargs)
    assert moved is not None
    assert {name for name in base if base[name] != moved[name]} == {"heard"}


def test_the_host_approval_reuses_the_checks_warmed_in_the_background(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.document.edit import EditService

    project = _project(tmp_path)
    for edit in project.edit_decisions:
        edit.review_required = True
    ws = SimpleNamespace(project=project, effective_config=load_defaults)
    assert EditService(ws).warm_approval_checks() == 2  # type: ignore[arg-type]
    seen = _spy_observations(monkeypatch)
    approve_edits(
        project,
        IDS,
        defaults=load_defaults(),
        held_out=[],
        asked_out=[],
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert seen == []


def test_a_programmatic_check_is_not_reused_by_the_host_approval(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The intent decides how a cut is checked, so a check made for one is never served to the other.
    project = _project(tmp_path)
    precompute_verdicts(project, IDS, defaults=load_defaults())
    seen = _spy_observations(monkeypatch)
    approve_edits(
        project,
        IDS,
        defaults=load_defaults(),
        held_out=[],
        asked_out=[],
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert sorted(seen) == sorted(IDS)


def test_the_background_warm_stops_when_an_approval_is_running(
    tmp_path: Path, cache_on: None
) -> None:
    project = _project(tmp_path)
    with verdict_cache.approving():
        assert (
            precompute_verdicts(project, IDS, defaults=load_defaults(), yield_to_approval=True) == 0
        )
        assert len(verdict_cache._STORE) == 0
    assert not verdict_cache.approval_running()
    precompute_verdicts(project, IDS, defaults=load_defaults(), yield_to_approval=True)
    assert len(verdict_cache._STORE) == 2


def test_an_approval_starting_mid_warm_stops_the_warm_and_reuses_what_it_finished(
    tmp_path: Path, cache_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from podcast_mcp.models import save_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import EditService

    ids = [f"c{i}" for i in range(12)]
    cuts = tuple((3.0 + 2.5 * i, 3.4 + 2.5 * i) for i in range(12))
    base = _project(tmp_path)
    base.edit_decisions = [_cut(i, a, b) for i, (a, b) in zip(ids, cuts, strict=True)]
    for edit in base.edit_decisions:
        edit.review_required = True
    path = save_project(base)
    monkeypatch.setattr(EditService, "_require_refine_clear", lambda self: None)

    calls: list[tuple[str, str]] = []
    two_warmed, approval_began = threading.Event(), threading.Event()
    real_observe = cut_safety.observe_source_cut
    real_approving = verdict_cache.approving

    def approving():
        approval_began.set()
        return real_approving()

    def spy(project, edit, **kwargs):
        who = threading.current_thread().name
        calls.append((who, edit.id))
        if who == "warm" and sum(1 for n, _ in calls if n == "warm") == 2:
            two_warmed.set()
            approval_began.wait(5)  # the approval is under way before the warm's next cut
        return real_observe(project, edit, **kwargs)

    monkeypatch.setattr(cut_safety, "observe_source_cut", spy)
    monkeypatch.setattr(verdict_cache, "approving", approving)
    result: dict[str, int] = {}

    def warm() -> None:
        result["warmed"] = EditService(ProjectWorkspace.open(path)).warm_approval_checks()

    thread = threading.Thread(target=warm, name="warm")
    thread.start()
    assert two_warmed.wait(10)
    ws = ProjectWorkspace.open(path)
    EditService(ws).approve(
        ids, application_intent=CutIntent.HUMAN_BOUNDARIES, held_out=[], asked_out=[]
    )
    thread.join(10)

    by_warm = [i for n, i in calls if n == "warm"]
    by_approval = [i for n, i in calls if n != "warm"]
    assert len(by_warm) <= 3  # it stopped once the approval was running
    assert len(set(by_warm) | set(by_approval)) == len(ids)
    assert len(by_warm) + len(by_approval) <= len(ids) + 1  # at most the cut in flight twice
    assert result["warmed"] <= 3


def test_a_long_fade_on_a_far_clip_does_not_widen_the_read_window(tmp_path: Path) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[0]
    span = (5.0, 5.4)
    base = verdict_cache._reach_sec(project, edit, span, load_defaults(), None)
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=12.0, timeline_start=0),
        Clip(
            id="b",
            track_id="host",
            source_start=12.0,
            source_end=SECONDS,
            timeline_start=12.0,
            fade_in_ms=800,
        ),
    ]
    assert verdict_cache._reach_sec(project, edit, span, load_defaults(), None) == base
    project.clips[0].source_end = 5.0
    project.clips[0].fade_out_ms = 800
    assert verdict_cache._reach_sec(project, edit, span, load_defaults(), None) > base + 0.5


def _neighbour_key(
    project: EpisodeProject,
    neighbour_start: float,
    join: ClipJoinMode,
    neighbour_fade_out_ms: int = 400,
) -> str:
    """Key of the second cut; h2 starts at ``edge`` and h1, wholly before the window, is its neighbour."""
    edit = project.edit_decisions[1]
    edge = 22.6
    project.clips = [
        Clip(
            id="h0", track_id="host", source_start=0, source_end=neighbour_start, timeline_start=0
        ),
        Clip(
            id="h1",
            track_id="host",
            source_start=neighbour_start,
            source_end=edge,
            timeline_start=neighbour_start,
            fade_out_ms=neighbour_fade_out_ms,
        ),
        Clip(
            id="h2",
            track_id="host",
            source_start=edge,
            source_end=24.2,
            timeline_start=edge,
            fade_in_ms=400,
            fade_out_ms=1000,
            join_in_mode=join,
        ),
        Clip(
            id="h3",
            track_id="host",
            source_start=24.2,
            source_end=float(SECONDS),
            timeline_start=24.2,
        ),
    ]
    found = verdict_cache.verdict_key(
        project, edit, **{**_KEY_ARGS, "span": (edit.start, edit.end)}
    )
    assert found is not None
    return found


def test_a_neighbour_before_the_window_that_sets_a_crossfade_borrow_changes_the_key(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    # The neighbour ends before the window; a quarter of it caps the borrow into the clip that
    # the window's fade-out shortens by, so 0.4 s and 4.2 s of it borrow differently.
    short = _neighbour_key(project, 22.2, ClipJoinMode.CROSSFADE)
    long = _neighbour_key(project, 18.4, ClipJoinMode.CROSSFADE)
    assert short != long


def test_a_neighbour_fade_before_the_window_that_changes_the_overlap_changes_the_key(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    # The neighbour is so short that a quarter of it caps the borrow at 0.1 s either way, so
    # only the overlap (400 ms against 500 ms) differs.
    short = _neighbour_key(project, 22.2, ClipJoinMode.CROSSFADE, 400)
    longer = _neighbour_key(project, 22.2, ClipJoinMode.CROSSFADE, 1000)
    assert short != longer


def test_a_neighbour_before_the_window_that_does_not_blend_leaves_the_key(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert _neighbour_key(project, 22.2, ClipJoinMode.FADE) == _neighbour_key(
        project, 20.4, ClipJoinMode.FADE
    )


def _duplicate_mute_key(
    project: EpisodeProject, muted_at: float | None, *, duplicate_source: tuple[float, float]
) -> str:
    edit = project.edit_decisions[0]
    project.clips = [
        Clip(id="a", track_id="host", source_start=0, source_end=5.0, timeline_start=0),
        Clip(
            id="b",
            track_id="host",
            source_start=5.0,
            source_end=20.0,
            timeline_start=5.0,
            join_in_mode=ClipJoinMode.CROSSFADE,
            fade_in_ms=100,
            fade_out_ms=0,
        ),
        Clip(
            id="dup",
            track_id="host",
            source_start=duplicate_source[0],
            source_end=duplicate_source[1],
            timeline_start=60.0,
            mute_regions=[]
            if muted_at is None
            else [ClipMuteRegion(start_s=muted_at, end_s=muted_at + 0.5)],
        ),
    ]
    project.clips[0].fade_out_ms = 100
    found = verdict_cache.verdict_key(project, edit, **_KEY_ARGS)
    assert found is not None
    return found


def test_a_duplicate_clip_s_mute_that_cuts_a_join_s_borrow_in_the_window_changes_the_key(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    # The duplicate plays the same recording elsewhere on the timeline; its mute starts 2 ms
    # past the join, which leaves the crossfade no room to borrow.
    clear = _duplicate_mute_key(project, None, duplicate_source=(4.0, 8.0))
    cut = _duplicate_mute_key(project, 5.002, duplicate_source=(4.0, 8.0))
    assert clear != cut


def test_a_duplicate_clip_s_mute_far_from_the_window_leaves_the_key(tmp_path: Path) -> None:
    project = _project(tmp_path)
    clear = _duplicate_mute_key(project, None, duplicate_source=(30.0, 38.0))
    far = _duplicate_mute_key(project, 33.0, duplicate_source=(30.0, 38.0))
    assert clear == far


def _out_join_key(project: EpisodeProject, next_end: float) -> str:
    """Key of the first cut; the clip in its window crossfades into a next clip far past it."""
    edit = project.edit_decisions[0]
    project.clips = [
        Clip(
            id="window",
            track_id="host",
            source_start=0,
            source_end=20.0,
            timeline_start=0,
            fade_out_ms=400,
        ),
        Clip(
            id="beyond",
            track_id="host",
            source_start=20.0,
            source_end=next_end,
            timeline_start=20.0,
            join_in_mode=ClipJoinMode.CROSSFADE,
            fade_in_ms=400,
        ),
    ]
    found = verdict_cache.verdict_key(project, edit, **_KEY_ARGS)
    assert found is not None
    return found


def test_a_next_clip_past_the_window_that_sets_a_crossfade_borrow_changes_the_key(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    # Nothing but the out-side join sees this: the window has no clip before it, the next clip
    # has no fade-out to hash and keeps its start and fade-in, and a quarter of its length caps
    # the borrow at 0.1 s (0.4 s long) or at the 0.2 s that the 400 ms fades give (4 s long).
    short = _out_join_key(project, 20.4)
    long = _out_join_key(project, 24.0)
    assert short != long


def test_the_rendered_tail_of_a_timed_neighbour_changes_the_crossfade_key(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _neighbour_key(project, 18.4, ClipJoinMode.CROSSFADE)
    edit = project.edit_decisions[1]
    left, right = project.clips[1:3]
    left.timeline_start -= 0.125

    def observe(step_at: float) -> tuple[float, str | None]:
        left.timing = ClipTiming(steps=[TimingStep(at=step_at, delta_sec=0.125)])
        placed = placed_track_audio(project, project.tracks[0], project.clips, grid=None)
        borrow = next(leaf.reach_in for leaf in sources(placed.audio) if leaf.clip_id == right.id)
        key = verdict_cache.verdict_key(
            project, edit, **{**_KEY_ARGS, "span": (edit.start, edit.end)}
        )
        return borrow, key

    long_borrow, long_key = observe(20.0)
    short_borrow, short_key = observe(22.4)
    assert long_borrow > short_borrow > 0
    assert long_key is not None and short_key is not None
    assert long_key != short_key

    right.join_in_mode = ClipJoinMode.FADE
    assert observe(20.0) == observe(22.4)


@pytest.mark.parametrize("separate_track", [False, True])
def test_a_crossfade_entirely_before_the_window_can_borrow_into_it(
    tmp_path: Path, separate_track: bool
) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[1]
    span = (edit.start, edit.end)
    defaults = _KEY_ARGS["defaults"]
    lo = span[0] - verdict_cache.check_reach_sec(project, edit, span, defaults)
    edge = lo - 0.012
    track = project.tracks[0]
    if separate_track:
        track = track.model_copy(update={"id": "peer"})
        project.tracks.append(track)
    left = Clip(
        id="left",
        track_id=track.id,
        source_start=1,
        source_end=3,
        timeline_start=edge - 2,
        fade_out_ms=40,
    )
    right = Clip(
        id="right",
        track_id=track.id,
        source_start=6,
        source_end=6.1,
        timeline_start=edge,
        fade_in_ms=40,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    project.clips = [
        left,
        right,
        Clip(
            id="window",
            track_id="host",
            source_start=lo + 1,
            source_end=39,
            timeline_start=lo + 1,
        ),
    ]
    assert left.timeline_end < lo
    assert span[0] - verdict_cache.check_reach_sec(project, edit, span, defaults) == lo

    def observe(fade_in: int) -> tuple[float, str | None]:
        right.fade_in_ms = fade_in
        graph = placed_track_audio(
            project,
            track,
            [left, right],
            grid=track_grid(project, track, [left, right]),
        )
        leaf = next(
            entry
            for entry in placed_sources(graph.audio, crossfade_curve="tri")
            if entry.source.clip_id == right.id
        )
        key = verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": span})
        return leaf.ramps[0].end, key

    long_end, long_key = observe(40)
    short_end, short_key = observe(20)
    assert short_end < lo < long_end
    assert short_key is not None and long_key is not None
    assert long_key != short_key


def test_an_outside_crossfade_can_enter_the_window_on_the_sample_grid(tmp_path: Path) -> None:
    project = _project(tmp_path)
    track = project.tracks[0]
    rate = 44_100
    pcm = np.full(rate * SECONDS, 12_000, dtype="<i2")
    pcm[rate * 4 :] = -12_000
    with wave.open(str(tmp_path / "raw" / "host.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    track.media.sample_rate = rate
    edit = project.edit_decisions[1]
    span = (edit.start + 0.25 / rate, edit.end)
    defaults = _KEY_ARGS["defaults"]
    window_start = span[0] - verdict_cache.check_reach_sec(project, edit, span, defaults)
    seam = window_start - 0.015 - 1e-6
    window_frame = round(window_start * rate)
    left = Clip(
        id="left",
        track_id=track.id,
        source_start=1,
        source_end=3,
        timeline_start=seam - 2,
        fade_out_ms=30,
    )
    right = Clip(
        id="right",
        track_id=track.id,
        source_start=6,
        source_end=6.1,
        timeline_start=seam,
        fade_in_ms=30,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    project.clips = [
        left,
        right,
        Clip(
            id="window",
            track_id=track.id,
            source_start=window_start + 1,
            source_end=39,
            timeline_start=window_start + 1,
        ),
    ]

    def key() -> str | None:
        return verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": span})

    def observe(fade_in: int) -> tuple[int, int, str | None]:
        right.fade_in_ms = fade_in
        borrow = join_render_fields(left, right, project)["join_borrow_sec"]
        assert left.timeline_end + borrow < window_start
        grid = track_grid(project, track, [left, right])
        assert grid is not None and grid.rate == rate
        graph = placed_track_audio(project, track, [left, right], grid=grid)
        leaf = next(
            placed
            for placed in placed_sources(graph.audio, crossfade_curve="tri")
            if placed.source.clip_id == right.id
        )
        wav = tmp_path / f"render-{fade_in}.wav"
        render_track_from_timeline(project, track, wav, defaults)
        with wave.open(str(wav), "rb") as handle:
            assert handle.getframerate() == rate
            handle.setpos(window_frame)
            sample = int(np.frombuffer(handle.readframes(1), dtype="<i2")[0])
        return round(leaf.ramps[0].end * rate), sample, key()

    short_tail, short_sample, short_key = observe(20)
    long_tail, long_sample, long_key = observe(30)
    assert short_tail < window_frame
    assert long_tail == window_frame + 1
    assert long_sample != short_sample
    assert short_key is not None and long_key is not None
    assert long_key != short_key


@pytest.mark.parametrize("separate_track", [False, True])
def test_an_overlapped_crossfade_whose_tail_reaches_the_window_slack_declines_the_key(
    tmp_path: Path, separate_track: bool
) -> None:
    """The right clip ends before the window, the left tail within 1 ms of it (grid rounding)."""
    project = _project(tmp_path)
    edit = project.edit_decisions[1]
    span = (edit.start, edit.end)
    defaults = _KEY_ARGS["defaults"]
    lo = span[0] - verdict_cache.check_reach_sec(project, edit, span, defaults)
    track = project.tracks[0]
    if separate_track:
        track = track.model_copy(update={"id": "peer"})
        project.tracks.append(track)

    def key_with_left_end(left_end: float) -> tuple[float, str | None]:
        left = Clip(
            id="left",
            track_id=track.id,
            source_start=1,
            source_end=3,
            timeline_start=left_end - 2,
            fade_out_ms=100,
        )
        right = Clip(
            id="right",
            track_id=track.id,
            source_start=6,
            source_end=6.2003,
            timeline_start=left_end - 0.15,
            fade_in_ms=100,
            join_in_mode=ClipJoinMode.CROSSFADE,
        )
        project.clips = [
            left,
            right,
            Clip(
                id="window",
                track_id="host",
                source_start=lo + 1,
                source_end=39,
                timeline_start=lo + 1,
            ),
        ]
        assert right.timeline_end < lo
        borrow = crossfade_borrow_sec(project, left, right)
        assert borrow == pytest.approx(0.05)
        key = verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": span})
        return left.timeline_end + borrow, key

    tail, key = key_with_left_end(lo - 0.0508)
    assert lo - 0.001 <= tail < lo
    assert key is None

    tail, key = key_with_left_end(lo - 0.0608)
    assert tail < lo - 0.001
    assert key is not None


@pytest.mark.parametrize("separate_track", [False, True])
def test_a_crossfade_ending_with_the_left_clip_does_not_borrow_into_the_window(
    tmp_path: Path, separate_track: bool
) -> None:
    project = _project(tmp_path)
    edit = project.edit_decisions[1]
    span = (edit.start, edit.end)
    defaults = _KEY_ARGS["defaults"]
    lo = span[0] - verdict_cache.check_reach_sec(project, edit, span, defaults)
    edge = lo - 0.012
    track = project.tracks[0]
    if separate_track:
        track = track.model_copy(update={"id": "peer"})
        project.tracks.append(track)
    left = Clip(
        id="left",
        track_id=track.id,
        source_start=1,
        source_end=3,
        timeline_start=edge - 2,
        fade_out_ms=40,
    )
    right = Clip(
        id="right",
        track_id=track.id,
        source_start=6,
        source_end=6.08,
        timeline_start=edge - 0.08,
        fade_in_ms=40,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    project.clips = [
        left,
        right,
        Clip(
            id="window",
            track_id="host",
            source_start=lo + 1,
            source_end=39,
            timeline_start=lo + 1,
        ),
    ]
    assert max(left.timeline_end, right.timeline_end) < lo
    assert crossfade_borrow_sec(project, left, right) == 0.0
    assert verdict_cache.verdict_key(project, edit, **{**_KEY_ARGS, "span": span}) is not None


def test_chosen_by_track_in_window_matches_brute_force_and_preview_words_invalidate(
    tmp_path: Path,
) -> None:
    from podcast_mcp.edits.cut_speech import RecordingSourceExtent, _chosen_on_timeline
    from podcast_mcp.edits.verdict_cache_inputs import chosen_by_track_in_window

    project = _project(tmp_path)
    (tmp_path / "raw" / "alt.wav").write_bytes(b"\0\0" * 100)
    project.tracks.append(
        Track(
            id="unclipped",
            label="Unclipped",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/alt.wav", duration_sec=SECONDS, sample_rate=SR, channels=1),
        )
    )
    project.sources = [
        SourceRecording(id="s_host", path="raw/host.wav", duration_sec=SECONDS),
        SourceRecording(id="s_alt", path="raw/alt.wav", duration_sec=SECONDS),
    ]
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="s_host",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_id="s_host",
            source_start=20.0,
            source_end=SECONDS,
            timeline_start=20.0,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            source_id="s_host",
            words=[
                TranscriptWord(text="a", start=4.5, end=4.8),
                TranscriptWord(text="um", start=5.0, end=5.4),
                TranscriptWord(text="b", start=5.7, end=6.0),
            ],
        )
    ]
    batch = (
        LaneSourceExtent("host", 4.0, 4.3),
        RecordingSourceExtent("host", 5.5, 6.2, "s_host"),
        LaneSourceExtent("host", 35.0, 36.0),
        RecordingSourceExtent("unclipped", 5.0, 5.5, "s_alt"),
        LaneSourceExtent("missing", 5.0, 5.5),
    )
    track_ids = [t.id for t in project.tracks]
    lo, hi = 3.0, 8.0
    got = chosen_by_track_in_window(project, track_ids, batch, lo, hi, _chosen_on_timeline)
    expected = {
        tid: _chosen_on_timeline(project, tid, batch, lo, hi)
        for tid in track_ids
        if any(e.track_id == tid for e in batch)
    }
    assert got == expected

    # suggested_preview_words requires all non-empty media tracks to be clipped
    project.tracks = [t for t in project.tracks if t.id != "unclipped"]
    edit = project.edit_decisions[0]
    defaults = _KEY_ARGS["defaults"]
    w1 = verdict_cache.suggested_preview_words(project, edit, (5.0, 5.4), defaults)
    assert w1 is not None
    assert {w.text for w in w1} >= {"a", "um", "b"}
    project.transcripts[0].words.append(TranscriptWord(text="added", start=5.45, end=5.55))
    w2 = verdict_cache.suggested_preview_words(project, edit, (5.0, 5.4), defaults)
    assert w2 is not None and "added" in {w.text for w in w2}
    project.transcripts[0].words[0].suppressed = True
    w3 = verdict_cache.suggested_preview_words(project, edit, (5.0, 5.4), defaults)
    assert w3 is not None
    project.transcripts[0].words = [TranscriptWord(text="only", start=5.1, end=5.2)]
    w4 = verdict_cache.suggested_preview_words(project, edit, (5.0, 5.4), defaults)
    assert w4 is not None and [w.text for w in w4] == ["only"]


def test_chosen_by_track_in_window_preserves_merge_eps_seam_bridge(tmp_path: Path) -> None:
    from podcast_mcp.edits.cut_speech import LaneSourceExtent, _chosen_on_timeline
    from podcast_mcp.edits.verdict_cache_inputs import chosen_by_track_in_window

    project = _project(tmp_path)
    project.clips = [
        Clip(
            id="s1",
            track_id="host",
            source_id="s_host",
            source_start=4.0,
            source_end=5.0,
            timeline_start=4.0,
        ),
        Clip(
            id="s2",
            track_id="host",
            source_id="s_host",
            source_start=5.0000008,
            source_end=10.0000008,
            timeline_start=5.0000008,
        ),
    ]
    ext = LaneSourceExtent("host", 4.0, 6.0)
    lo, hi = 5.0000002, 5.0000006
    got = chosen_by_track_in_window(project, ["host"], [ext], lo, hi, _chosen_on_timeline)
    assert got == {"host": [(lo, hi)]}
    assert got == {"host": _chosen_on_timeline(project, "host", [ext], lo, hi)}
