"""Tests for audition_context per-track acoustics, LevelProfile, contour, and join QA (#5604)."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
from pydantic import TypeAdapter

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_context import build_audition_context
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_preview import share_audition_context_info
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document.play_compose_results import AuditionContextReport

_REPORT_ADAPTER = TypeAdapter(AuditionContextReport)
_ALIGNED_FIXTURE = Path(__file__).parent / "fixtures" / "aligned_dialogue"


def _write_wav(path: Path, samples: np.ndarray, sr: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _project_with_synthetic_click_join(
    minimal_project: Path, tmp_workspace: Path
) -> EpisodeProject:
    sr = 16_000
    t = np.arange(int(4.0 * sr), dtype=np.float64) / sr
    # First segment: low room tone + quiet speech; second segment: abrupt high-amplitude DC/tone jump
    sig = np.zeros_like(t)
    # Loud speech around 0.2..1.0 so LevelProfile has clear contrast
    sig[int(0.2 * sr) : int(1.0 * sr)] = 0.25 * np.sin(
        2 * np.pi * 220.0 * t[int(0.2 * sr) : int(1.0 * sr)]
    )
    # Room tone around 1.0..2.0
    rng = np.random.default_rng(7)
    sig[int(1.0 * sr) : int(2.0 * sr)] = 0.002 * rng.normal(size=sr)
    # Abrupt DC + loud step starting at 2.5s (spliced directly against 1.5s -> hard click/jump)
    sig[int(2.5 * sr) : int(3.8 * sr)] = 0.45 * np.cos(
        2 * np.pi * 440.0 * t[int(2.5 * sr) : int(3.8 * sr)]
    )

    wav_path = tmp_workspace / "raw" / "host.wav"
    _write_wav(wav_path, sig, sr=sr)

    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4.0),
        )
    ]
    # Hard cut join at timeline_sec=1.5 (abuts source 1.5s directly onto source 2.5s)
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=1.5, timeline_start=0.0),
        Clip(
            id="c2",
            track_id="host",
            source_start=2.5,
            source_end=3.8,
            timeline_start=1.5,
            join_in_mode="cut",
        ),
    ]
    save_project(project, minimal_project)
    return project


def test_audition_context_full_exposes_acoustics_level_profile_contour_and_join_qa_without_pngs(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _project_with_synthetic_click_join(minimal_project, tmp_workspace)

    report = build_audition_context(
        project,
        0.5,
        2.5,
        detail="full",
        defaults=load_defaults(),
    )
    _REPORT_ADAPTER.validate_python(report)

    # No PNG files written on disk in detail="full"
    assert "visuals" not in report
    pngs = list(tmp_workspace.rglob("*.png"))
    assert pngs == []

    acoustics = report["tracks"][0]["acoustics"]
    assert acoustics["rms_level_db"] is not None
    assert acoustics["peak_level_db"] is not None
    assert isinstance(acoustics["hum_detected"], bool)

    lp = acoustics["level_profile"]
    assert lp["speech_db"] is not None
    assert lp["room_db"] is not None
    assert lp["audibility_floor_db"] is not None
    assert lp["floor_margin_db"] is not None

    contour = acoustics["energy_contour"]
    assert contour["step_sec"] > 0
    assert len(contour["levels_db"]) >= 10

    joins = report["join_continuity"]
    assert len(joins) == 1
    j = joins[0]
    assert j["track_id"] == "host"
    assert j["join_sec"] == 1.5
    assert j["verdict"] in ("review", "fail")
    assert j["join_in_mode"] == "cut"
    assert j["fade_out_ms"] == 0.0
    assert j["fade_in_ms"] == 0.0
    assert j["gate_fill_active"] is False
    assert j["level_jump_db"] > 10.0
    assert j["click_spike_over_rms"] > 0.0


def test_audition_context_summary_exposes_acoustics_without_contour_or_join_continuity(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _project_with_synthetic_click_join(minimal_project, tmp_workspace)
    report = build_audition_context(
        project,
        0.5,
        2.5,
        detail="summary",
        defaults=load_defaults(),
    )
    _REPORT_ADAPTER.validate_python(report)

    acoustics = report["tracks"][0]["acoustics"]
    assert acoustics["rms_level_db"] is not None
    assert acoustics["peak_level_db"] is not None
    assert "level_profile" in acoustics
    assert "energy_contour" not in acoustics
    assert "join_continuity" not in report


def test_audition_context_full_on_real_human_speech_fixture_join(tmp_path: Path) -> None:
    work = tmp_path / "aligned"
    shutil.copytree(_ALIGNED_FIXTURE, work)
    proj_path = work / "episode.sharecut"
    project = load_project(proj_path)

    # Create a real splice join on the first dialogue track at timeline_sec=3.0
    first_tid = next(t.id for t in project.tracks if t.role == TrackRole.DIALOGUE)
    first_clip = next(c for c in project.clips if c.track_id == first_tid)
    other_clips = [c for c in project.clips if c.track_id != first_tid]
    project.clips = [
        *other_clips,
        Clip(
            id="s1",
            track_id=first_tid,
            source_id=first_clip.source_id,
            source_start=first_clip.source_start,
            source_end=first_clip.source_start + 3.0,
            timeline_start=0.0,
        ),
        Clip(
            id="s2",
            track_id=first_tid,
            source_id=first_clip.source_id,
            source_start=first_clip.source_start + 4.5,
            source_end=min(first_clip.source_end, first_clip.source_start + 7.5),
            timeline_start=3.0,
            join_in_mode="fade",
            fade_in_ms=15.0,
        ),
    ]
    save_project(project, proj_path)

    report = build_audition_context(
        project,
        2.0,
        4.0,
        detail="full",
        defaults=load_defaults(),
    )
    _REPORT_ADAPTER.validate_python(report)
    assert list(work.rglob("*.png")) == []

    track_row = next(r for r in report["tracks"] if r["track_id"] == first_tid)
    acoustics = track_row["acoustics"]
    assert acoustics["rms_level_db"] is not None
    assert acoustics["peak_level_db"] is not None
    assert acoustics["level_profile"]["speech_db"] is not None
    assert acoustics["level_profile"]["room_db"] is not None
    assert acoustics["level_profile"]["audibility_floor_db"] is not None
    assert len(acoustics["energy_contour"]["levels_db"]) >= 10

    joins = [j for j in report["join_continuity"] if j["track_id"] == first_tid]
    assert len(joins) == 1
    assert joins[0]["join_sec"] == 3.0
    assert joins[0]["join_in_mode"] == "fade"
    assert joins[0]["fade_in_ms"] == 15.0
    assert joins[0]["verdict"] in ("pass", "review", "fail")


def test_guest_share_audition_context_strips_track_acoustics_and_join_continuity(
    minimal_project: Path, tmp_workspace: Path, live_review_view
) -> None:
    _project_with_synthetic_click_join(minimal_project, tmp_workspace)
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes((tmp_workspace / "raw" / "host.wav").read_bytes())
    ver = ReviewService(ws).publish(label="acoustics-privacy")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=["play", "view", "mcp"],
    )
    info = share_audition_context_info(share["token"], start=0.5, end=2.5, visual=False)
    assert "join_continuity" not in info
    assert all("acoustics" not in row for row in info["tracks"])


def test_source_contour_preserves_timeline_order_gaps_room_tone_pads_and_secondary_takes(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    sr = 16_000
    t = np.arange(int(4.0 * sr), dtype=np.float64) / sr
    # Primary: loud [0.2..1.2], quiet [2.5..3.5]
    primary = np.zeros_like(t)
    primary[int(0.2 * sr) : int(1.2 * sr)] = 0.25 * np.sin(2 * np.pi * 220.0 * t[:sr])
    primary[int(2.5 * sr) : int(3.5 * sr)] = 0.005 * np.sin(2 * np.pi * 220.0 * t[:sr])
    _write_wav(tmp_workspace / "raw" / "host.wav", primary, sr=sr)

    # Room-tone pad: quiet steady tone (-52 dB)
    pad = 0.0025 * np.sin(2 * np.pi * 180.0 * np.arange(int(2.0 * sr)) / sr)
    _write_wav(tmp_workspace / "raw" / "room_tone.wav", pad, sr=sr)

    # Secondary take: loud tone (-15 dB)
    take2 = 0.25 * np.sin(2 * np.pi * 330.0 * np.arange(int(2.0 * sr)) / sr)
    _write_wav(tmp_workspace / "raw" / "take2.wav", take2, sr=sr)

    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4.0),
        )
    ]
    project.sources = [
        SourceRecording(id="room_tone:host", path="raw/room_tone.wav", duration_sec=2.0),
        SourceRecording(id="take-2", path="raw/take2.wav", duration_sec=2.0),
    ]

    # Case 1: Reordered clips — quiet [2.5..3.5] at [0.0..1.0], loud [0.2..1.2] at [1.0..2.0]
    project.clips = [
        Clip(id="c-quiet", track_id="host", source_start=2.5, source_end=3.5, timeline_start=0.0),
        Clip(id="c-loud", track_id="host", source_start=0.2, source_end=1.2, timeline_start=1.0),
    ]
    rep_reordered = build_audition_context(
        project, 0.0, 2.0, detail="full", defaults=load_defaults()
    )
    levels = rep_reordered["tracks"][0]["acoustics"]["energy_contour"]["levels_db"]
    assert len(levels) == 20
    assert max(levels[:10]) < min(levels[10:]) - 20

    # Case 2: Room-tone pad at [0.5..1.5] + secondary take at [1.5..2.5] after primary [0.0..0.5]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.2, source_end=0.7, timeline_start=0.0),
        Clip(
            id="c-pad",
            track_id="host",
            source_id="room_tone:host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.5,
        ),
        Clip(
            id="c-take2",
            track_id="host",
            source_id="take-2",
            source_start=0.0,
            source_end=1.0,
            timeline_start=1.5,
        ),
    ]
    rep_pad = build_audition_context(project, 0.0, 2.5, detail="full", defaults=load_defaults())
    pad_levels = rep_pad["tracks"][0]["acoustics"]["energy_contour"]["levels_db"]
    assert len(pad_levels) == 25
    # [0.0..0.5] loud, [0.5..1.5] quiet room tone, [1.5..2.5] loud secondary take
    assert min(pad_levels[:5]) > max(pad_levels[5:15]) + 20
    assert min(pad_levels[15:]) > max(pad_levels[5:15]) + 20

    # Case 3: Leading silence gap [0.0..1.5] before loud clip at [1.5..2.5]
    project.clips = [
        Clip(id="c-late", track_id="host", source_start=0.2, source_end=1.2, timeline_start=1.5),
    ]
    rep_gap = build_audition_context(project, 0.0, 2.5, detail="full", defaults=load_defaults())
    gap_levels = rep_gap["tracks"][0]["acoustics"]["energy_contour"]["levels_db"]
    assert len(gap_levels) == 25
    assert max(gap_levels[:15]) <= -90
    assert min(gap_levels[15:]) >= -25


def test_join_continuity_never_passes_when_speech_crosses_cut_fires(
    minimal_project: Path, tmp_workspace: Path, monkeypatch
) -> None:
    from dataclasses import replace as dc_replace

    from podcast_mcp.edits import audition_acoustics

    sr = 16_000
    t = np.arange(int(3.0 * sr), dtype=np.float64) / sr
    # Room tone + voiced harmonic complex across [0.4..2.4] so cutting out [0.8..1.6] cuts mid-voice
    rng = np.random.default_rng(11)
    sig = 0.001 * rng.normal(size=t.size)
    voice_t = t[int(0.4 * sr) : int(2.4 * sr)]
    voiced = sum(np.sin(2 * np.pi * 150.0 * k * voice_t) / k for k in range(1, 7))
    sig[int(0.4 * sr) : int(2.4 * sr)] += 0.25 * voiced / 2.45
    _write_wav(tmp_workspace / "raw" / "host.wav", sig, sr=sr)

    project = load_project(minimal_project)
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=3.0),
        )
    ]
    # Smooth 20ms crossfade at mid-speech join_sec=0.8 where speech_crosses_cut fires
    project.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=0.8,
            timeline_start=0.0,
            fade_out_ms=20.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=1.6,
            source_end=2.8,
            timeline_start=0.8,
            join_in_mode="crossfade",
            fade_in_ms=20.0,
        ),
    ]

    # Force the underlying texture score to "pass" to prove speech_crosses_cut elevates pass -> review.
    orig_assess = audition_acoustics._assess_existing_join

    def _low_risk_pass(*args, **kwargs):
        rep = orig_assess(*args, **kwargs)
        return dc_replace(rep, verdict="pass", risk=0.12, invisibility=0.88, reasons=[])

    monkeypatch.setattr(audition_acoustics, "_assess_existing_join", _low_risk_pass)
    report = build_audition_context(project, 0.2, 1.4, detail="full", defaults=load_defaults())
    _REPORT_ADAPTER.validate_python(report)

    assert any(h["code"] == "speech_crosses_cut" for h in report["hypotheses"])
    [join] = report["join_continuity"]
    assert join["join_sec"] == 0.8
    assert join["verdict"] == "review"
    assert any("voiced speech cut through this join" in r for r in join["reasons"])


def test_compare_edit_id_surfaces_suggested_join_continuity(
    minimal_project: Path, tmp_workspace: Path
) -> None:
    project = _project_with_synthetic_click_join(minimal_project, tmp_workspace)
    # Single clean clip [0.0..2.0] with a pending remove of [0.6..1.0]
    assert project.tracks[0].media is not None
    project.tracks[0].media.duration_sec = 2.0
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    project.edit_decisions = [
        EditDecision(
            id="cut-mid",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.6,
            end=1.0,
            applied=False,
            reason="filler",
        )
    ]
    save_project(project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)

    report = PlayService(ws).audition_context(0.0, 2.0, fresh=True, compare_edit_id="cut-mid")
    _REPORT_ADAPTER.validate_python(report)

    assert report["join_continuity"] == []
    suggested_joins = report["comparison"]["suggested"]["join_continuity"]
    assert len(suggested_joins) >= 1
    assert suggested_joins[0]["track_id"] == "host"


def test_audition_context_full_surfaces_join_qa_for_dialogue_segment_lane(
    minimal_project: Path,
) -> None:
    sr = 16_000
    t = np.arange(sr, dtype=np.float64) / sr
    audio = np.concatenate(
        [0.02 * np.sin(2.0 * np.pi * 220.0 * t), 0.5 * np.sin(2.0 * np.pi * 440.0 * t)]
    )
    project = load_project(minimal_project)
    seg_wav = project.workspace_path() / "raw" / "segments" / "sponsor.wav"
    _write_wav(seg_wav, audio, sr=sr)
    project.tracks = [
        Track(id="sponsor", label="Sponsor", role=TrackRole.DIALOGUE, speaker="Sponsor"),
    ]
    project.sources = [SourceRecording(id="seg_s1", path="raw/segments/sponsor.wav")]
    ref = SegmentRef(segment_id="sponsor", version=1, content_sha256="d" * 64)
    project.clips = [
        Clip(
            id="s1",
            track_id="sponsor",
            source_id="seg_s1",
            source_start=0.0,
            source_end=0.8,
            timeline_start=0.0,
            segment_ref=ref,
        ),
        Clip(
            id="s2",
            track_id="sponsor",
            source_id="seg_s1",
            source_start=1.2,
            source_end=2.0,
            timeline_start=0.8,
            segment_ref=ref,
        ),
    ]
    save_project(project, minimal_project)

    report = build_audition_context(
        load_project(minimal_project), 0.2, 1.4, detail="full", defaults=load_defaults()
    )
    _REPORT_ADAPTER.validate_python(report)

    assert len(report["join_continuity"]) == 1
    assert report["join_continuity"][0]["track_id"] == "sponsor"
    assert report["join_continuity"][0]["verdict"] in ("review", "fail")
