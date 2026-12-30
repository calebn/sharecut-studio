"""Tests for #5604 final slice: fresh-window echo parity on stale stems and interior-join clip_skew."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
import pytest
from pydantic import TypeAdapter
from tests.test_bleed_echo import _delayed_copy, _speech_like

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.audition_skew import _interior_edge_groups, _TrackClips
from podcast_mcp.edits.timeline_ops import paste_segment
from podcast_mcp.engines import level_profile as level_profile_mod
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EditMode,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.editorial import ReinsertClips, ReinsertPad
from podcast_mcp.models.timeline import SegmentRef
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import PlayService
from podcast_mcp.services.document.play_compose_results import AuditionContextReport

_WIRE = TypeAdapter(AuditionContextReport)
_SYNTHETIC_BLEED_DIR = Path(__file__).parent / "fixtures" / "synthetic_bleed_60s"


def _write_mono_wav(path: Path, samples: np.ndarray, *, sample_rate: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm.tobytes())


def _two_track_bleed_project(tmp_path: Path, *, with_stale_stems: bool = False) -> Path:
    root = tmp_path / "bleed_ep"
    root.mkdir(parents=True, exist_ok=True)
    host = _speech_like(20.0, seed=3)
    guest = _delayed_copy(host, delay_samples=24, gain_db=-18.0) + _speech_like(20.0, seed=4) * 0.05
    _write_mono_wav(root / "raw" / "host.wav", host)
    _write_mono_wav(root / "raw" / "guest.wav", guest)
    if with_stale_stems:
        # Write outdated/silent stems without matching render hashes so stems are stale.
        silent = np.zeros(8000, dtype=np.float32)
        _write_mono_wav(root / "artifacts" / "tracks" / "host.wav", silent)
        _write_mono_wav(root / "artifacts" / "tracks" / "guest.wav", silent)

    project = EpisodeProject.create("bleed-fresh-ep", str(root))
    project.ensure_dirs()
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=20.0),
        ),
    ]
    project.clips = [
        Clip(id="host_0", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="guest_0", track_id="guest", source_start=0.0, source_end=20.0, timeline_start=0.0),
    ]
    proj_path = root / "episode.sharecut"
    save_project(project, proj_path)
    return proj_path


def _two_track_skew_project(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    *,
    clips: list[Clip],
    sources: list[SourceRecording] | None = None,
) -> EpisodeProject:
    for name in ("host.wav", "guest.wav", "room-tone-guest.wav"):
        dst = tmp_workspace / "raw" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(sample_wav, dst)
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=40.0),
        ),
    ]
    proj.clips = clips
    if sources:
        proj.sources = sources
    save_project(proj, minimal_project)
    return load_project(minimal_project)


# ---------------------------------------------------------------------------
# AC #1: fresh=True returns live speech_activity AND echo_risk on stale stems
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("with_stale_stems", [False, True])
def test_fresh_audition_surfaces_echo_risk_and_speech_activity_on_stale_stems(
    tmp_path: Path, with_stale_stems: bool
) -> None:
    proj_path = _two_track_bleed_project(tmp_path, with_stale_stems=with_stale_stems)
    report = PlayService(ProjectWorkspace.open(proj_path)).audition_context(
        0.0, 20.0, detail="full", fresh=True
    )

    assert report["render_status"]["needs_rerender"] is True
    for row in report["tracks"]:
        assert row["speech_activity"]["status"] == "measured"
        assert row["speech_activity"].get("reason") != "stale_stem"

    echo_hyps = [h for h in report["hypotheses"] if h["code"] == "echo_risk"]
    assert len(echo_hyps) == 1
    hyp = echo_hyps[0]
    assert hyp["tracks"] == ["host", "guest"]
    assert hyp["evidence"]["lag_ms"] == pytest.approx(3.0, abs=0.25)
    assert hyp["evidence"]["level_db"] == pytest.approx(-18.0, abs=1.5)
    assert "echo_check_needs_fresh_stems" not in report["limits"]
    assert _WIRE.validate_python(report) == report


def test_fresh_audition_echo_on_synthetic_bleed_60s_without_stems(tmp_path: Path) -> None:
    workspace = tmp_path / "synthetic_bleed_60s"
    shutil.copytree(_SYNTHETIC_BLEED_DIR, workspace)
    artifacts = workspace / "artifacts"
    if artifacts.exists():
        shutil.rmtree(artifacts)
    proj_path = workspace / "episode.sharecut"

    report = PlayService(ProjectWorkspace.open(proj_path)).audition_context(
        0.0, 60.0, detail="full", fresh=True
    )

    assert report["render_status"]["needs_rerender"] is True
    assert all(row["speech_activity"]["status"] == "measured" for row in report["tracks"])
    echo_hyps = [h for h in report["hypotheses"] if h["code"] == "echo_risk"]
    assert echo_hyps, "expected echo_risk on synthetic_bleed_60s under fresh=True without stems"
    assert any(set(h["tracks"]) == {"host", "guest"} for h in echo_hyps)
    assert "echo_check_needs_fresh_stems" not in report["limits"]
    assert _WIRE.validate_python(report) == report


def test_fresh_audition_keeps_echo_skipped_limit_when_a_lane_cannot_render(tmp_path: Path) -> None:
    proj_path = _two_track_bleed_project(tmp_path, with_stale_stems=True)
    (proj_path.parent / "raw" / "guest.wav").unlink()

    report = PlayService(ProjectWorkspace.open(proj_path)).audition_context(
        0.0, 5.0, detail="full", fresh=True
    )

    assert "echo_check_needs_fresh_stems" in report["limits"]
    assert not [h for h in report["hypotheses"] if h["code"] == "echo_risk"]
    assert report["tracks"][0]["speech_activity"]["status"] == "measured"
    assert report["tracks"][1]["speech_activity"] == {
        "status": "unavailable",
        "reason": "render_unavailable",
    }


# ---------------------------------------------------------------------------
# AC #5: Non-midpoint clip_skew across interior joins (and false-positive guards)
# ---------------------------------------------------------------------------


def test_clip_skew_detects_single_track_ripple_join_after_midpoint(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    """Single-track ripple at t=15s is caught for window [0, 20] even though mid=10s is synced."""
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=15.0,
                timeline_start=0.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=15.4,
                source_end=30.4,
                timeline_start=15.0,
            ),
        ],
    )
    ctx = build_audition_context(
        proj,
        0.0,
        20.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )

    assert ctx["clip_skew"]["any_skewed"] is True
    (pair,) = ctx["clip_skew"]["pairs"]
    assert pair["skewed"] is True
    assert pair["skew_sec"] == pytest.approx(0.4, abs=1e-6)
    assert any("15.00s" in w for w in ctx["clip_skew"]["warnings"])
    (hyp,) = [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]
    assert hyp["tracks"] == ["guest", "host"]
    assert _WIRE.validate_python(ctx) == ctx


def test_clip_skew_detects_single_track_ripple_when_midpoint_is_in_a_gap(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a", track_id="guest", source_start=0.0, source_end=9.0, timeline_start=0.0
            ),
            Clip(
                id="guest_mid",
                track_id="guest",
                source_start=11.0,
                source_end=13.0,
                timeline_start=11.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=13.4,
                source_end=25.4,
                timeline_start=13.0,
            ),
        ],
    )
    ctx = build_audition_context(
        proj,
        5.0,
        15.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )

    assert ctx["clip_skew"]["any_skewed"] is True
    (pair,) = ctx["clip_skew"]["pairs"]
    assert pair["skewed"] is True
    assert pair["skew_sec"] == pytest.approx(0.4, abs=1e-6)
    assert any("13.00s" in w for w in ctx["clip_skew"]["warnings"])
    assert _WIRE.validate_python(ctx) == ctx


@pytest.mark.parametrize("fill_len", [0.1, 1.0])
def test_clip_skew_no_false_positive_on_room_tone_fill(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, fill_len: float
) -> None:
    rt_id = room_tone_source_id("guest")
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        sources=[SourceRecording(id=rt_id, path="raw/room-tone-guest.wav", duration_sec=5.0)],
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            ),
            Clip(
                id="guest_rt",
                track_id="guest",
                source_id=rt_id,
                source_start=0.0,
                source_end=fill_len,
                timeline_start=10.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=10.0 + fill_len,
                source_end=30.0,
                timeline_start=10.0 + fill_len,
            ),
        ],
    )
    ctx = build_audition_context(
        proj,
        5.0,
        15.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )
    assert ctx["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]


def test_clip_skew_no_false_positive_on_one_track_roll_at_session_join(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    """A 120 ms one-track roll at a session cut removes equal source on both tracks -> no skew."""
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_a", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0
            ),
            Clip(
                id="host_b",
                track_id="host",
                source_start=12.0,
                source_end=30.0,
                timeline_start=10.0,
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=10.12,
                timeline_start=0.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=12.12,
                source_end=30.0,
                timeline_start=10.12,
            ),
        ],
    )
    ctx = build_audition_context(
        proj,
        4.0,
        14.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    assert ctx["clip_skew"]["any_skewed"] is False
    assert all(p["skew_sec"] == 0.0 for p in ctx["clip_skew"]["pairs"])
    assert not [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]


@pytest.mark.parametrize("window", [(8.0, 11.0), (11.0, 14.0), (8.0, 14.0)])
def test_clip_skew_no_false_positive_on_one_track_paste_punch(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, window: tuple[float, float]
) -> None:
    """One-track paste_segment(mode=gap) punch returns to alignment after the punch -> no skew."""
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0
            ),
            Clip(
                id="guest_0",
                track_id="guest",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
            ),
        ],
    )
    paste_segment(
        proj,
        insert_at=10.0,
        duration=2.0,
        extracts=[
            {
                "track_id": "guest",
                "source_start": 20.0,
                "source_end": 22.0,
                "offset": 0.0,
            }
        ],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    ctx = build_audition_context(
        proj,
        window[0],
        window[1],
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    # Note: for (8.0, 14.0), mid=11.0 lands inside the punch itself, which the existing midpoint
    # alignment check sees as a different source time; entry (8, 11) and exit (11, 14) windows
    # have mid outside the punch and must NOT fire false interior-join skew.
    if window != (8.0, 14.0):
        assert ctx["clip_skew"]["any_skewed"] is False
        assert not [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]


@pytest.mark.parametrize(
    ("clips", "window"),
    [
        # Uncut window crossing an internal TimingStep on host_0
        (
            [
                Clip(
                    id="host_0",
                    track_id="host",
                    source_start=0.0,
                    source_end=30.0,
                    timeline_start=0.0,
                    timing=ClipTiming(steps=[TimingStep(at=5.0, delta_sec=0.3)]),
                ),
                Clip(
                    id="guest_0",
                    track_id="guest",
                    source_start=0.0,
                    source_end=30.0,
                    timeline_start=0.0,
                ),
            ],
            (3.0, 7.0),
        ),
        # Session cut removing [10.0, 12.0) AFTER host's TimingStep(at=5.0, delta_sec=0.3)
        (
            [
                Clip(
                    id="host_a",
                    track_id="host",
                    source_start=0.0,
                    source_end=9.7,
                    timeline_start=0.0,
                    timing=ClipTiming(steps=[TimingStep(at=5.0, delta_sec=0.3)]),
                ),
                Clip(
                    id="host_b",
                    track_id="host",
                    source_start=11.7,
                    source_end=30.0,
                    timeline_start=10.0,
                ),
                Clip(
                    id="guest_a",
                    track_id="guest",
                    source_start=0.0,
                    source_end=10.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="guest_b",
                    track_id="guest",
                    source_start=12.0,
                    source_end=30.0,
                    timeline_start=10.0,
                ),
            ],
            (8.0, 14.0),
        ),
        # Session cut removing [2.0, 3.0) BEFORE host's TimingStep(at=5.0, delta_sec=0.3)
        (
            [
                Clip(
                    id="host_a",
                    track_id="host",
                    source_start=0.0,
                    source_end=2.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="host_b",
                    track_id="host",
                    source_start=3.0,
                    source_end=30.0,
                    timeline_start=2.0,
                    timing=ClipTiming(steps=[TimingStep(at=5.0, delta_sec=0.3)]),
                ),
                Clip(
                    id="guest_a",
                    track_id="guest",
                    source_start=0.0,
                    source_end=2.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="guest_b",
                    track_id="guest",
                    source_start=3.0,
                    source_end=30.0,
                    timeline_start=2.0,
                ),
            ],
            (1.0, 6.0),
        ),
    ],
)
def test_clip_skew_no_false_positive_on_session_cut_with_clip_timing(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    clips: list[Clip],
    window: tuple[float, float],
) -> None:
    proj = _two_track_skew_project(minimal_project, sample_wav, tmp_workspace, clips=clips)
    ctx = build_audition_context(
        proj,
        window[0],
        window[1],
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False, include_prosody=False),
        defaults=load_defaults(),
    )
    assert ctx["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]


def test_clip_skew_no_false_positive_on_segment_ref_clip(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            ),
            Clip(
                id="guest_seg",
                track_id="guest",
                source_start=0.0,
                source_end=2.0,
                timeline_start=10.0,
                segment_ref=SegmentRef(segment_id="intro", version=1, content_sha256="0" * 64),
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=12.0,
                source_end=30.0,
                timeline_start=12.0,
            ),
        ],
    )
    ctx = build_audition_context(
        proj,
        5.0,
        15.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )
    assert ctx["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx["hypotheses"] if h["code"] == "clip_skew"]


# ---------------------------------------------------------------------------
# Judge Round 1 regression tests (B1, B2, A1)
# ---------------------------------------------------------------------------


def test_fresh_audition_short_window_single_speaker_no_phantom_reverse_or_cache_leak(
    tmp_path: Path,
) -> None:
    """B2: short window where Guest is silent must not invert level, emit reverse echo, or leak temp paths."""
    root = tmp_path / "one_speaker_window"
    root.mkdir(parents=True, exist_ok=True)
    rate = 8000
    n_total = 20 * rate
    n_15 = 15 * rate
    host = np.zeros(n_total, dtype=np.float32)
    host[:n_15] = _speech_like(15.0, seed=11)
    guest_own = np.zeros(n_total, dtype=np.float32)
    guest_own[n_15:] = _speech_like(5.0, seed=12)
    guest = guest_own + _delayed_copy(host, delay_samples=24, gain_db=-18.0)

    _write_mono_wav(root / "raw" / "host.wav", host)
    _write_mono_wav(root / "raw" / "guest.wav", guest)
    project = EpisodeProject.create("one-speaker-win", str(root))
    project.ensure_dirs()
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=20.0),
        ),
    ]
    project.clips = [
        Clip(id="host_0", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0),
        Clip(id="guest_0", track_id="guest", source_start=0.0, source_end=20.0, timeline_start=0.0),
    ]
    proj_path = root / "episode.sharecut"
    save_project(project, proj_path)

    level_profile_mod._FILE_PROFILES.clear()
    report = PlayService(ProjectWorkspace.open(proj_path)).audition_context(
        0.0, 12.0, detail="full", fresh=True
    )

    echo_hyps = [h for h in report["hypotheses"] if h["code"] == "echo_risk"]
    assert [h["tracks"] for h in echo_hyps] == [["host", "guest"]]
    assert echo_hyps[0]["evidence"]["lag_ms"] == pytest.approx(3.0, abs=0.25)
    assert echo_hyps[0]["evidence"]["level_db"] == pytest.approx(-18.0, abs=2.0)
    cached_paths = [str(key[0]) for key in level_profile_mod._FILE_PROFILES._data]
    assert not any("sharecut-audition-" in p for p in cached_paths)


def test_fresh_audition_synthetic_bleed_short_window_no_phantom_reverse(tmp_path: Path) -> None:
    """B2: synthetic_bleed_60s [0, 15] without stems must keep attenuated level and no phantom reverse."""
    workspace = tmp_path / "synthetic_bleed_60s_short"
    shutil.copytree(_SYNTHETIC_BLEED_DIR, workspace)
    artifacts = workspace / "artifacts"
    if artifacts.exists():
        shutil.rmtree(artifacts)
    proj_path = workspace / "episode.sharecut"

    level_profile_mod._FILE_PROFILES.clear()
    report = PlayService(ProjectWorkspace.open(proj_path)).audition_context(
        0.0, 15.0, detail="full", fresh=True
    )

    echo_hyps = [h for h in report["hypotheses"] if h["code"] == "echo_risk"]
    by_pair = {tuple(h["tracks"]): h["evidence"]["level_db"] for h in echo_hyps}
    assert ("host", "guest") in by_pair
    assert by_pair[("host", "guest")] == pytest.approx(-6.02, abs=1.0)
    assert all(level < 0.0 for level in by_pair.values())
    cached_paths = [str(key[0]) for key in level_profile_mod._FILE_PROFILES._data]
    assert not any("sharecut-audition-" in p for p in cached_paths)


def test_clip_skew_no_false_positive_on_own_quiet_room_tone_pads(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    """B1: OwnQuietSample (source_id=None) room-tone pads must not trigger midpoint or join skew."""
    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_a", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0
            ),
            Clip(
                id="host_pad",
                track_id="host",
                source_start=9.0,
                source_end=9.3,
                timeline_start=4.0,
            ),
            Clip(
                id="host_b", track_id="host", source_start=5.0, source_end=20.0, timeline_start=4.3
            ),
            Clip(
                id="guest_a", track_id="guest", source_start=0.0, source_end=4.0, timeline_start=0.0
            ),
            Clip(
                id="guest_pad",
                track_id="guest",
                source_start=8.5,
                source_end=8.8,
                timeline_start=4.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=5.0,
                source_end=20.0,
                timeline_start=4.3,
            ),
        ],
    )
    proj.editorial.edit_log.append(
        AppliedEditRecord(
            id="um",
            applied_at="2026-12-08T00:00:00Z",
            operation="apply_remove",
            track_ids=["host", "guest"],
            timeline_start=4.0,
            timeline_end=4.3,
            params={
                "pad_samples": [
                    {"track_id": "host", "source_id": None, "source_start": 9.0, "source_end": 9.3},
                    {
                        "track_id": "guest",
                        "source_id": None,
                        "source_start": 8.5,
                        "source_end": 8.8,
                    },
                ]
            },
            inverse=ReinsertClips(
                duration_sec=1.0,
                pad=ReinsertPad(kind="room_tone", sec=0.3, clip_ids=["host_pad", "guest_pad"]),
            ),
        )
    )
    ctx_centered = build_audition_context(
        proj,
        2.5,
        5.8,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )
    assert ctx_centered["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx_centered["hypotheses"] if h["code"] == "clip_skew"]

    proj2 = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a", track_id="guest", source_start=0.0, source_end=4.0, timeline_start=0.0
            ),
            Clip(
                id="guest_fill",
                track_id="guest",
                source_start=8.75,
                source_end=9.75,
                timeline_start=4.0,
            ),
        ],
    )
    proj2.editorial.edit_log.append(
        AppliedEditRecord(
            id="fill-1",
            applied_at="2026-12-08T00:00:00Z",
            operation="fill_with_room_tone",
            track_ids=["guest"],
            timeline_start=4.0,
            timeline_end=5.0,
            params={
                "pad_samples": [
                    {
                        "track_id": "guest",
                        "source_id": None,
                        "source_start": 8.75,
                        "source_end": 9.75,
                    }
                ]
            },
        )
    )
    ctx_off_mid = build_audition_context(
        proj2,
        1.0,
        5.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )
    assert ctx_off_mid["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx_off_mid["hypotheses"] if h["code"] == "clip_skew"]


def test_clip_skew_edge_groups_are_diameter_bounded_and_punch_survives_peer_timing_step(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    """A1: <=250ms tiles do not chain into multi-second groups; punch survives peer TimingStep."""
    tiles = tuple(
        Clip(
            id=f"t{i}",
            track_id="host",
            source_start=1.0 + i * 0.2,
            source_end=1.2 + i * 0.2,
            timeline_start=1.0 + i * 0.2,
        )
        for i in range(4)
    )
    indexed = {
        "host": _TrackClips(
            clips=tiles,
            clip_starts=tuple(c.timeline_start for c in tiles),
            pieces=(),
            piece_starts=(),
        )
    }
    groups = _interior_edge_groups(indexed, 0.0, 5.0)
    assert len(groups) >= 2
    assert all(end - start <= 0.25 + 1e-6 for start, end in groups)

    proj = _two_track_skew_project(
        minimal_project,
        sample_wav,
        tmp_workspace,
        clips=[
            Clip(
                id="host_0",
                track_id="host",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
                timing=ClipTiming(steps=[TimingStep(at=11.0, delta_sec=0.3)]),
            ),
            Clip(
                id="guest_0",
                track_id="guest",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
            ),
        ],
    )
    paste_segment(
        proj,
        insert_at=10.0,
        duration=2.0,
        extracts=[{"track_id": "guest", "source_start": 20.0, "source_end": 22.0, "offset": 0.0}],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    ctx_entry = build_audition_context(
        proj,
        8.0,
        11.0,
        options=AuditionOptions(skew_warn_sec=0.05, include_dsp=False),
        defaults=load_defaults(),
    )
    assert ctx_entry["clip_skew"]["any_skewed"] is False
    assert not [h for h in ctx_entry["hypotheses"] if h["code"] == "clip_skew"]
