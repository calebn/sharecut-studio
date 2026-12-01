from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_bleed_mute import apply_transcript_bleed_mute
from podcast_mcp.engines.envelope_lag import LEVEL_FLOOR_DB
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.transcript_gated_play import apply_track_transcript_gate
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.project_state import render_lock
from podcast_mcp.util.wav import open_wav

pytestmark = pytest.mark.usefixtures("one_phrase_copy_evidence")

RATE = 48_000


def _write_pcm(path: Path, samples: np.ndarray) -> None:
    """Mono from a 1-D array, or one channel per column of a (frames, channels) array."""
    path.parent.mkdir(parents=True, exist_ok=True)
    channels = 1 if samples.ndim == 1 else samples.shape[1]
    with wave.open(str(path), "wb") as output:
        output.setparams((channels, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(samples * 32767).astype("<i2").tobytes())


def _read_pcm(path: Path) -> np.ndarray:
    """Samples per frame: 1-D for mono, (frames, channels) otherwise."""
    with open_wav(path) as source:
        assert source.getframerate() == RATE
        data = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        channels = source.getnchannels()
    return data if channels == 1 else data.reshape(-1, channels)


def _episode(tmp_path: Path, style: str = "voiced") -> EpisodeProject:
    project = EpisodeProject.create("speech and bleed", str(tmp_path))
    project.ensure_dirs()
    clock = np.arange(4 * RATE) / RATE
    owner = np.zeros(clock.size)
    owner_mask = (clock >= 0.4) & (clock < 1.2)
    if style == "unvoiced":
        owner[owner_mask] = np.random.default_rng(1).normal(0, 0.035, owner_mask.sum())
    else:
        amplitude = 0.007 if style == "quiet" else 0.2
        owner[owner_mask] = amplitude * np.sin(2 * np.pi * (173 * clock[owner_mask]))
    omitted = (clock >= 3.1) & (clock < 3.5)
    owner[omitted] = 0.09 * np.sin(2 * np.pi * 257 * clock[omitted])
    peer = np.zeros(clock.size)
    foreign = (clock >= 2.0) & (clock < 2.6)
    peer[foreign] = np.random.default_rng(2).normal(0, 0.15, foreign.sum())
    owner += peer * 0.12
    for track_id, samples in (("host", owner), ("guest", peer)):
        raw = tmp_path / "raw" / f"{track_id}.wav"
        _write_pcm(raw, samples)
        project.timeline.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=4.0),
                role=TrackRole.DIALOGUE,
                transcript_gate=track_id == "host",
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"clip-{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=4.0,
                timeline_start=0.0,
            )
        )
        stem = project.artifacts_dir() / "tracks" / f"{track_id}.wav"
        stem.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(raw, stem)
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="owner", start=0.55, end=1.0),
                TranscriptWord(
                    text="foreign",
                    start=2.0,
                    end=2.6,
                    suppressed=True,
                    audibility_status="bleed",
                    dominant_track="guest",
                ),
            ],
        ),
        Transcript(track_id="guest", words=[TranscriptWord(text="foreign", start=2.0, end=2.6)]),
    ]
    write_stem_hash(project, "host", defaults=load_defaults())
    write_stem_hash(project, "guest", defaults=load_defaults())
    return project


@pytest.mark.parametrize("style", ["voiced", "unvoiced", "quiet"])
def test_gate_preserves_own_speech_and_reduces_confirmed_foreign_audio(
    tmp_path: Path, style: str
) -> None:
    project = _episode(tmp_path, style)
    source = tmp_path / "raw" / "host.wav"
    output = tmp_path / "gated.wav"
    shutil.copyfile(source, output)
    apply_track_transcript_gate(
        project, "host", output, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )
    before, after = _read_pcm(source), _read_pcm(output)
    np.testing.assert_allclose(
        after[int(0.4 * RATE) : int(1.2 * RATE)], before[int(0.4 * RATE) : int(1.2 * RATE)], atol=1
    )
    np.testing.assert_allclose(
        after[int(3.1 * RATE) : int(3.5 * RATE)], before[int(3.1 * RATE) : int(3.5 * RATE)], atol=1
    )
    foreign = slice(int(2.05 * RATE), int(2.55 * RATE))
    np.testing.assert_array_equal(after[foreign], 0)


def test_midword_segment_matches_full_gate(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    source = tmp_path / "raw" / "host.wav"
    whole = tmp_path / "whole.wav"
    segment = tmp_path / "segment.wav"
    shutil.copyfile(source, whole)
    raw = _read_pcm(source)
    _write_pcm(segment, raw[int(0.7 * RATE) : int(0.9 * RATE)] / 32767)
    apply_track_transcript_gate(
        project, "host", whole, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )
    apply_track_transcript_gate(
        project, "host", segment, timeline_start=0.7, timeline_end=0.9, defaults=load_defaults()
    )
    np.testing.assert_allclose(
        _read_pcm(segment), _read_pcm(whole)[int(0.7 * RATE) : int(0.9 * RATE)], atol=1
    )


def test_scoped_apply_survives_reopen_and_render(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    project.track_by_id("host").transcript_gate = False
    write_stem_hash(project, "host", defaults=load_defaults())
    with render_lock(project):
        result = apply_transcript_bleed_mute(
            project,
            track_id="host",
            start_sec=2.05,
            end_sec=2.35,
            dry_run=False,
            defaults=load_defaults(),
        )
    assert result["applied_count"] == 1
    reopened = EpisodeProject.model_validate(project.model_dump(by_alias=True))
    output = tmp_path / "rerendered.wav"
    render_track_from_timeline(reopened, reopened.track_by_id("host"), output, {})
    raw = _read_pcm(tmp_path / "raw" / "host.wav")
    actual = _read_pcm(output)
    np.testing.assert_allclose(actual[: int(2.05 * RATE)], raw[: int(2.05 * RATE)], atol=1)
    np.testing.assert_allclose(actual[int(2.35 * RATE) :], raw[int(2.35 * RATE) :], atol=1)
    inside = slice(int(2.1 * RATE), int(2.3 * RATE))
    np.testing.assert_array_equal(actual[inside], 0)


def test_reapplying_gate_does_not_multiply_an_existing_fade(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    project.track_by_id("host").transcript_gate = False
    write_stem_hash(project, "host", defaults=load_defaults())
    with render_lock(project):
        apply_transcript_bleed_mute(
            project, track_id="host", dry_run=False, defaults=load_defaults()
        )
        first = _read_pcm(project.artifacts_dir() / "tracks" / "host.wav")
        apply_transcript_bleed_mute(
            project, track_id="host", dry_run=False, defaults=load_defaults()
        )
    np.testing.assert_array_equal(_read_pcm(project.artifacts_dir() / "tracks" / "host.wav"), first)


@pytest.mark.parametrize("status", ["inaudible", "deferred", "unknown"])
def test_lane_word_status_does_not_decide_whether_a_verified_copy_is_reduced(
    tmp_path: Path, status: str
) -> None:
    project = _episode(tmp_path)
    project.transcript_for_track("host").words[1].audibility_status = status
    source = tmp_path / "raw" / "host.wav"
    output = tmp_path / "unknown.wav"
    shutil.copyfile(source, output)
    apply_track_transcript_gate(
        project, "host", output, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )
    np.testing.assert_array_equal(_read_pcm(output)[int(2.05 * RATE) : int(2.55 * RATE)], 0)


def test_periodic_peer_similarity_is_not_foreign_only_evidence(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    clock = np.arange(4 * RATE) / RATE
    tone = np.sin(2 * np.pi * 211 * clock)
    _write_pcm(tmp_path / "raw" / "host.wav", tone * 0.02)
    _write_pcm(tmp_path / "raw" / "guest.wav", tone * 0.2)
    source = tmp_path / "raw" / "host.wav"
    output = tmp_path / "periodic.wav"
    shutil.copyfile(source, output)
    project.transcript_for_track("host").words = [project.transcript_for_track("host").words[1]]
    apply_track_transcript_gate(
        project, "host", output, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )
    assert output.read_bytes() == source.read_bytes()


def test_scoped_gate_moves_with_selected_source_audio(tmp_path: Path) -> None:
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan, gate_scope_for_window

    project = _episode(tmp_path)
    project.track_by_id("host").transcript_gate_scope = gate_scope_for_window(
        project, "host", 2.05, 2.35
    )
    for clip in project.clips:
        clip.source_start = 1.5
        clip.timeline_start = 0.0
    plan = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    assert plan.attenuation_spans == ((pytest.approx(0.55), pytest.approx(0.85)),)


def test_missing_selected_source_keeps_uncertain_audio(tmp_path: Path) -> None:
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan

    project = _episode(tmp_path)
    (tmp_path / "raw" / "guest.wav").unlink()
    plan = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    assert plan.attenuation_spans == ()
    assert plan.reasons == ("unavailable_peer_source",)


def test_source_proxy_does_not_gate_primary_using_other_selected_media(tmp_path: Path) -> None:
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan

    project = _episode(tmp_path)
    alternate = tmp_path / "raw" / "alternate.wav"
    shutil.copyfile(tmp_path / "raw" / "host.wav", alternate)
    project.sources.append(SourceRecording(id="alternate", path="raw/alternate.wav"))
    project.clips[0].source_id = "alternate"
    plan = build_bleed_gate_plan(project, "host", source_clock=True, defaults=load_defaults())
    assert plan.attenuation_spans == ()
    assert plan.reasons == ("unsupported_source_proxy_layout",)


def test_scoped_preview_and_apply_count_only_effective_attenuation(tmp_path):
    project = _episode(tmp_path)
    project.track_by_id("host").transcript_gate = False
    write_stem_hash(project, "host", defaults=load_defaults())
    preview = apply_transcript_bleed_mute(
        project, track_id="host", start_sec=0, end_sec=1, dry_run=True, defaults=load_defaults()
    )
    assert preview["candidates"][0]["attenuation_count"] == 0
    with render_lock(project):
        actual = apply_transcript_bleed_mute(
            project,
            track_id="host",
            start_sec=0,
            end_sec=1,
            dry_run=False,
            defaults=load_defaults(),
        )
    assert actual["applied"][0]["attenuation_count"] == 0


def test_preview_reports_each_lanes_resolved_reduction(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    preview = apply_transcript_bleed_mute(
        project, track_id="host", dry_run=True, defaults=load_defaults()
    )
    candidate = preview["candidates"][0]
    assert (candidate["bleed_reduction"], candidate["bleed_bed_db"]) == ("mute", LEVEL_FLOOR_DB)


def test_segment_beginning_inside_attenuation_fade_matches_full_render(tmp_path):
    project = _episode(tmp_path)
    raw = _read_pcm(tmp_path / "raw" / "host.wav")
    whole, segment = tmp_path / "full.wav", tmp_path / "fade-window.wav"
    _write_pcm(whole, raw / 32767)
    start, end = 2.005, 2.018
    _write_pcm(segment, raw[round(start * RATE) : round(end * RATE)] / 32767)
    apply_track_transcript_gate(
        project, "host", whole, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )
    apply_track_transcript_gate(
        project, "host", segment, timeline_start=start, timeline_end=end, defaults=load_defaults()
    )
    np.testing.assert_allclose(
        _read_pcm(segment), _read_pcm(whole)[round(start * RATE) : round(end * RATE)], atol=1
    )


def _recut_host_lane(project, variant):
    from podcast_mcp.models import ClipJoinMode

    first = project.clips[0]
    guest = project.clips[1]
    project.timeline.clips[:] = [guest]
    start = {"cut": 1.5, "touching": 1.5, "gap": 1.52, "overlap": 1.4}[variant]
    left = first.model_copy(update={"id": "host-a", "source_start": 0.0, "source_end": 1.5})
    right = first.model_copy(
        update={"id": "host-b", "source_start": 1.6, "source_end": 4.0, "timeline_start": start}
    )
    if variant != "cut":
        right.join_in_mode = ClipJoinMode.CROSSFADE
        right.fade_in_ms = 100
        left.fade_out_ms = 100
    project.timeline.clips.extend([left, right])
    return project


def _plan(project):
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan

    return build_bleed_gate_plan(project, "host", defaults=load_defaults())


def _render_host(project, tmp_path, name):
    out = tmp_path / name
    render_track_from_timeline(project, project.track_by_id("host"), out, {})
    return out


def _raw_length(project):
    from podcast_mcp.engines.ungated_audio import raw_timeline_samples

    return len(raw_timeline_samples(project, "host", sample_rate=RATE))


CLOCK_REASON = "unsupported_crossfade_evidence_clock"


def test_a_join_across_a_gap_plays_plain_fades_and_gates(tmp_path):
    cut = _recut_host_lane(_episode(tmp_path / "cut"), "cut")
    project = _recut_host_lane(_episode(tmp_path / "gap"), "gap")
    plan = _plan(project)
    assert CLOCK_REASON not in plan.reasons
    assert plan.attenuation_spans
    cut_render = _read_pcm(_render_host(cut, tmp_path, "cut.wav"))
    gap_render = _read_pcm(_render_host(project, tmp_path, "gap.wav"))
    before = np.arange(len(cut_render)) / RATE < 1.2
    assert np.array_equal(cut_render[before], gap_render[: len(cut_render)][before])


def test_touching_blended_crossfade_does_not_abstain_and_keeps_the_clock(tmp_path):
    cut = _recut_host_lane(_episode(tmp_path / "cut"), "cut")
    blended = _recut_host_lane(_episode(tmp_path / "blend"), "touching")
    plan = _plan(blended)
    assert CLOCK_REASON not in plan.reasons
    assert plan.attenuation_spans
    assert plan.attenuation_spans == _plan(cut).attenuation_spans
    cut_render = _read_pcm(_render_host(cut, tmp_path, "cut.wav"))
    blend_render = _read_pcm(_render_host(blended, tmp_path, "blend.wav"))
    assert len(blend_render) == _raw_length(blended)
    assert len(blend_render) == len(cut_render)
    far = np.abs(np.arange(len(cut_render)) / RATE - 1.5) > 0.3
    assert np.array_equal(cut_render[far], blend_render[far])


def test_overlapped_blended_crossfade_abstains_because_the_render_loses_the_clock(tmp_path):
    project = _recut_host_lane(_episode(tmp_path), "overlap")
    assert _plan(project).reasons == (CLOCK_REASON,)
    render = _read_pcm(_render_host(project, tmp_path, "overlap.wav"))
    assert len(render) != _raw_length(project)


def test_crossfade_layout_preserves_audio_and_explains_gate_abstention(tmp_path):
    project = _recut_host_lane(_episode(tmp_path), "overlap")
    plan = _plan(project)
    assert plan.attenuation_spans == ()
    assert plan.reasons == (CLOCK_REASON,)
    before = (project.artifacts_dir() / "tracks" / "host.wav").read_bytes()
    snapshot = project.model_dump(mode="json")
    with render_lock(project):
        result = apply_transcript_bleed_mute(
            project,
            track_id="host",
            start_sec=0.1,
            end_sec=0.2,
            dry_run=False,
            defaults=load_defaults(),
        )
    assert result["applied_count"] == 0
    assert result["skipped"][0]["reason"] == CLOCK_REASON
    assert (project.artifacts_dir() / "tracks" / "host.wav").read_bytes() == before
    assert project.model_dump(mode="json") == snapshot


def test_lone_crossfade_mode_first_clip_does_not_abstain(tmp_path):
    from podcast_mcp.models import ClipJoinMode

    project = _episode(tmp_path)
    project.clips[0].join_in_mode = ClipJoinMode.CROSSFADE
    project.clips[0].fade_in_ms = 500
    plan = _plan(project)
    assert CLOCK_REASON not in plan.reasons
    assert plan.attenuation_spans


def _hash(project):
    from podcast_mcp.engines.play_audit import track_render_hash

    return track_render_hash(project, "host", defaults=load_defaults())


def _abstaining_layout(monkeypatch):
    monkeypatch.setattr(
        "podcast_mcp.engines.bleed_gate.raw_evidence_layout_reason", lambda *_args: CLOCK_REASON
    )


def test_touching_blend_hash_differs_from_the_abstaining_layouts_hash(tmp_path, monkeypatch):
    project = _recut_host_lane(_episode(tmp_path), "touching")
    now = _hash(project)
    _abstaining_layout(monkeypatch)
    assert _hash(project) != now


def test_flipping_an_overlapped_blend_into_a_touching_one_changes_the_layout_key(tmp_path):
    from podcast_mcp.engines.bleed_gate import bleed_gate_payload

    project = _recut_host_lane(_episode(tmp_path), "overlap")
    defaults = load_defaults()
    assert bleed_gate_payload(project, "host", defaults=defaults)["layout"]["host"] == CLOCK_REASON
    project.clips[1].timeline_start = 1.5
    assert bleed_gate_payload(project, "host", defaults=defaults)["layout"]["host"] is None


def test_peer_lane_overlapped_blend_is_part_of_the_hosts_layout_key(tmp_path):
    from podcast_mcp.engines.bleed_gate import bleed_gate_payload
    from podcast_mcp.models import ClipJoinMode

    project = _episode(tmp_path)
    plain = bleed_gate_payload(project, "host", defaults=load_defaults())
    guest = project.clips[1]
    left = guest.model_copy(update={"id": "g-a", "source_end": 1.5, "fade_out_ms": 100})
    right = guest.model_copy(
        update={
            "id": "g-b",
            "source_start": 1.6,
            "timeline_start": 1.4,
            "join_in_mode": ClipJoinMode.CROSSFADE,
            "fade_in_ms": 100,
        }
    )
    project.timeline.clips[:] = [project.clips[0], left, right]
    payload = bleed_gate_payload(project, "host", defaults=load_defaults())
    assert "layout" not in plain
    assert payload["layout"] == {"guest": CLOCK_REASON, "host": None}


def test_a_lane_without_a_crossfade_clip_keeps_its_hash_whatever_the_layout_says(
    tmp_path, monkeypatch
):
    from podcast_mcp.engines.bleed_gate import bleed_gate_payload

    project = _recut_host_lane(_episode(tmp_path), "cut")
    assert "layout" not in bleed_gate_payload(project, "host", defaults=load_defaults())
    before = _hash(project)
    _abstaining_layout(monkeypatch)
    assert _hash(project) == before


def test_a_stem_written_for_the_abstaining_layout_is_stale_after_the_flip(tmp_path, monkeypatch):
    from podcast_mcp.engines.play_audit import stem_is_fresh

    project = _recut_host_lane(_episode(tmp_path), "touching")
    defaults = load_defaults()
    with monkeypatch.context() as old:
        _abstaining_layout(old)
        write_stem_hash(project, "host", defaults=defaults)
        assert stem_is_fresh(project, "host", defaults=defaults)
    assert not stem_is_fresh(project, "host", defaults=defaults)
    write_stem_hash(project, "host", defaults=defaults)
    assert stem_is_fresh(project, "host", defaults=defaults)


def _gate_warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.levelname == "WARNING"
        and ("unsupported_" in record.getMessage() or "unavailable_" in record.getMessage())
    ]


def _apply_gate(project, tmp_path):
    wav = _render_host(project, tmp_path, "gated.wav")
    apply_track_transcript_gate(
        project, "host", wav, timeline_start=0, timeline_end=4, defaults=load_defaults()
    )


def test_gate_warns_when_the_plan_is_empty_with_an_unsupported_reason(tmp_path, caplog):
    project = _recut_host_lane(_episode(tmp_path), "overlap")
    plan = _plan(project)
    assert plan.attenuation_spans == ()
    assert plan.reasons == (CLOCK_REASON,)
    with caplog.at_level("WARNING"):
        _apply_gate(project, tmp_path)
    assert any(CLOCK_REASON in record.getMessage() for record in _gate_warnings(caplog))


def test_gate_warns_once_per_track_and_reasons(tmp_path, caplog):
    project = _recut_host_lane(_episode(tmp_path), "overlap")
    with caplog.at_level("WARNING"):
        _apply_gate(project, tmp_path)
        _apply_gate(project, tmp_path)
    assert len([r for r in _gate_warnings(caplog) if CLOCK_REASON in r.getMessage()]) == 1


def test_gate_is_silent_when_the_plan_has_spans(tmp_path, caplog):
    project = _episode(tmp_path)
    assert _plan(project).attenuation_spans
    with caplog.at_level("WARNING"):
        _apply_gate(project, tmp_path)
    assert _gate_warnings(caplog) == []


def _stub_plan(monkeypatch, reasons):
    from podcast_mcp.engines import transcript_gated_play
    from podcast_mcp.engines.bleed_gate import BleedGatePlan

    monkeypatch.setattr(
        transcript_gated_play,
        "build_bleed_gate_plan",
        lambda *args, **kwargs: BleedGatePlan(reasons=reasons),
    )


def test_gate_is_silent_when_the_empty_plan_reason_is_not_unsupported(
    tmp_path, caplog, monkeypatch
):
    project = _episode(tmp_path)
    _stub_plan(monkeypatch, ("uncertain_foreign_ownership",))
    with caplog.at_level("WARNING"):
        _apply_gate(project, tmp_path)
    assert [r for r in caplog.records if r.levelname == "WARNING"] == []


def test_gate_warns_when_the_empty_plan_reason_is_unavailable(tmp_path, caplog, monkeypatch):
    project = _episode(tmp_path)
    _stub_plan(monkeypatch, ("unavailable_evidence",))
    with caplog.at_level("WARNING"):
        _apply_gate(project, tmp_path)
    assert any("unavailable_evidence" in r.getMessage() for r in _gate_warnings(caplog))


def test_other_lane_origin_copy_cannot_protect_selected_lane_foreign_audio(tmp_path):
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan
    from podcast_mcp.engines.play_audit import track_render_hash

    project = _episode(tmp_path)
    project.sources.append(SourceRecording(id="parked-host", path="raw/host.wav"))
    project.tracks.append(Track(id="parking", label="Parking", role=TrackRole.MUSIC))
    copy = Clip(
        id="parked",
        track_id="parking",
        source_id="parked-host",
        source_start=0.55,
        source_end=1.0,
        timeline_start=3.1,
    )
    project.clips.append(copy)
    plan = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    before = track_render_hash(project, "host", defaults=load_defaults())
    copy.timeline_start = 2
    after = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    assert after == plan
    assert after.attenuation_spans == ((1.7, 2.75),)
    assert not any(start < 2.6 and end > 2.0 for start, end in after.protected_spans)
    assert track_render_hash(project, "host", defaults=load_defaults()) == before
    next(clip for clip in project.clips if clip.track_id == "host").timeline_start = 0.1
    assert build_bleed_gate_plan(project, "host", defaults=load_defaults()) != after
    assert track_render_hash(project, "host", defaults=load_defaults()) != before


def test_implicit_primary_gate_words_do_not_follow_other_lane_origin_copy(tmp_path: Path) -> None:
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan

    project = _episode(tmp_path)
    project.clips = [clip for clip in project.clips if clip.track_id != "host"]
    project.sources.append(SourceRecording(id="parked-host", path="raw/host.wav"))
    project.tracks.append(Track(id="parking", label="Parking", role=TrackRole.MUSIC))
    project.clips.append(
        Clip(
            id="parked-foreign-region",
            track_id="parking",
            source_id="parked-host",
            source_start=2.0,
            source_end=2.6,
            timeline_start=0.4,
        )
    )
    before = project.model_dump(mode="json")
    plan = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    assert plan.attenuation_spans == ((1.7, 2.75),)
    assert any(start <= 0.55 and end >= 1.0 for start, end in plan.protected_spans)
    assert project.model_dump(mode="json") == before


@pytest.mark.parametrize(
    ("source_start", "source_end", "timeline_start", "foreign_probe"),
    [
        pytest.param(0.0, 4.0, 0.0, None, id="full-overlap"),
        pytest.param(2.2, 2.4, 2.2, (2.04, 2.12), id="partial-overlap"),
        pytest.param(2.0, 2.6, 4.4, (2.1, 2.5), id="disjoint-unknown"),
    ],
)
def test_untranscribed_placement_is_preserved_without_blocking_disjoint_bleed(
    tmp_path: Path,
    source_start: float,
    source_end: float,
    timeline_start: float,
    foreign_probe: tuple[float, float] | None,
) -> None:
    from podcast_mcp.engines.bleed_gate import build_bleed_gate_plan
    from podcast_mcp.engines.transcript_gated_play import apply_bleed_gate_plan
    from podcast_mcp.engines.ungated_audio import raw_timeline_samples

    project = _episode(tmp_path)
    unknown_path = tmp_path / "raw" / "unknown.wav"
    _write_pcm(unknown_path, _read_pcm(tmp_path / "raw" / "guest.wav") / 32767 * 0.1)
    project.sources.append(SourceRecording(id="unknown", path="raw/unknown.wav"))
    project.timeline.clips.append(
        Clip(
            id="unknown-placement",
            track_id="host",
            source_id="unknown",
            source_start=source_start,
            source_end=source_end,
            timeline_start=timeline_start,
        )
    )
    assert project.transcript_for_source("host", "unknown") is None
    output = tmp_path / "summed-lane.wav"
    _write_pcm(output, raw_timeline_samples(project, "host", sample_rate=RATE))
    before = _read_pcm(output).copy()
    plan = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    apply_bleed_gate_plan(output, plan, timeline_start=0, timeline_end=len(before) / RATE)
    after = _read_pcm(output)
    unknown_end = timeline_start + source_end - source_start
    unknown = slice(round(timeline_start * RATE), round(unknown_end * RATE))
    assert np.any(before[unknown])
    np.testing.assert_array_equal(after[unknown], before[unknown])
    if foreign_probe is not None:
        foreign = slice(round(foreign_probe[0] * RATE), round(foreign_probe[1] * RATE))
        assert np.any(before[foreign])
        np.testing.assert_array_equal(after[foreign], 0)
        assert plan.attenuation_spans
    else:
        assert not plan.attenuation_spans
    assert "untranscribed_source_protected" in plan.reasons
    assert any(lo <= timeline_start and hi >= unknown_end for lo, hi in plan.protected_spans)


def test_empty_source_transcript_enrollment_invalidates_gated_stem(tmp_path: Path) -> None:
    from podcast_mcp.engines.bleed_gate import bleed_gate_payload, build_bleed_gate_plan
    from podcast_mcp.engines.play_audit import track_render_hash

    project = _episode(tmp_path)
    unknown_path = tmp_path / "raw" / "unknown.wav"
    _write_pcm(unknown_path, _read_pcm(tmp_path / "raw" / "guest.wav") / 32767 * 0.1)
    project.sources.append(SourceRecording(id="unknown", path="raw/unknown.wav"))
    project.clips.append(
        Clip(
            id="unknown-overlap",
            track_id="host",
            source_id="unknown",
            source_start=0,
            source_end=4,
            timeline_start=0,
        )
    )
    protected = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    protected_payload = bleed_gate_payload(project, "host", defaults=load_defaults())
    protected_hash = track_render_hash(project, "host", defaults=load_defaults())
    assert not protected.attenuation_spans
    project.transcripts.append(Transcript(track_id="host", source_id="unknown", words=[]))
    enrolled = build_bleed_gate_plan(project, "host", defaults=load_defaults())
    assert enrolled.attenuation_spans
    assert bleed_gate_payload(project, "host", defaults=load_defaults()) != protected_payload
    assert track_render_hash(project, "host", defaults=load_defaults()) != protected_hash
    project.transcripts.pop()
    assert build_bleed_gate_plan(project, "host", defaults=load_defaults()) == protected
    assert bleed_gate_payload(project, "host", defaults=load_defaults()) == protected_payload
    assert track_render_hash(project, "host", defaults=load_defaults()) == protected_hash
