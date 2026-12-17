"""Tests for source-term changed bands and per-track level/FX diffs on audio_basis."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.audio_basis import audio_basis
from podcast_mcp.engines.audio_basis_diff import (
    _canonical_source,
    capture_audio_basis_snapshot,
    diff_audio_basis,
)
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    remove_timeline_range_from_clips,
    set_track_clips,
)
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

DEFAULTS = load_defaults()


def _write_wav(path: Path, seconds: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(range(256)) * (8000 * 2 * seconds // 256))


def _make_multitrack(ws: Path) -> EpisodeProject:
    _write_wav(ws / "raw" / "host.wav", seconds=20)
    _write_wav(ws / "raw" / "guest.wav", seconds=20)
    project = EpisodeProject.create("bands-ep", str(ws))
    project.sources = [
        SourceRecording(id="src-host", path="raw/host.wav", duration_sec=20.0),
        SourceRecording(id="src-guest", path="raw/guest.wav", duration_sec=20.0),
    ]
    project.timeline.tracks = [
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
    project.timeline.clips = [
        Clip(
            id="c-host",
            track_id="host",
            source_id="src-host",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c-guest",
            track_id="guest",
            source_id="src-guest",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        ),
    ]
    project.timeline.duration_sec = 20.0
    project.transcript_data.per_track = [
        Transcript(
            track_id="host",
            source_id="src-host",
            words=[
                TranscriptWord(text="hello", start=1.0, end=1.5),
                TranscriptWord(text="um", start=6.0, end=6.4),
            ],
        )
    ]
    return project


def test_upstream_ripple_cut_flags_only_cut_source_interval(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep")
    # Put an early clip [0, 1.5) and a downstream clip [5.0, 20.0) on Guest so cutting
    # Host [2.0, 4.0) shifts Guest's downstream clip earlier across the gap without cutting Guest.
    project.timeline.clips = [
        *[c for c in project.timeline.clips if c.track_id != "guest"],
        Clip(
            id="g-head",
            track_id="guest",
            source_id="src-guest",
            source_start=0.0,
            source_end=1.5,
            timeline_start=0.0,
        ),
        Clip(
            id="g-tail",
            track_id="guest",
            source_id="src-guest",
            source_start=5.0,
            source_end=20.0,
            timeline_start=5.0,
        ),
    ]
    snap = capture_audio_basis_snapshot(project, defaults=DEFAULTS)

    edited = project.model_copy(deep=True)
    host_after = remove_timeline_range_from_clips(
        clips_for_track(edited, "host"), 2.0, 4.0, defaults=DEFAULTS
    )
    set_track_clips(edited, "host", host_after)
    for c in edited.timeline.clips:
        if c.id == "g-tail":
            c.timeline_start = 3.0

    bands = diff_audio_basis(snap, edited, defaults=DEFAULTS)
    assert len(bands) == 1
    assert bands[0]["track_id"] == "host"
    assert bands[0]["kind"] == "audio"
    assert bands[0]["source_id"] == "src-host"
    assert bands[0]["source"] == "raw/host.wav"
    assert bands[0]["source_intervals"] == [[2.0, 4.0]]
    assert bands[0]["summary"] == "Host · raw/host.wav 0:02-0:04"
    # Never expose OS absolute paths.
    assert str(tmp_path) not in bands[0]["summary"]


def test_ignored_words_and_clip_mute_regions_report_source_intervals(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep")
    snap = capture_audio_basis_snapshot(project, defaults=DEFAULTS)

    edited = project.model_copy(deep=True)
    edited.transcript_data.per_track[0].words[1].ignored = True
    edited.timeline.clips[1].mute_regions.append(ClipMuteRegion(start_s=10.0, end_s=12.0))

    bands = diff_audio_basis(snap, edited, defaults=DEFAULTS)
    by_track = {b["track_id"]: b for b in bands}
    assert by_track["host"]["kind"] == "audio"
    assert by_track["host"]["source_intervals"] == [[6.0, 6.4]]
    assert by_track["host"]["summary"] == "Host · raw/host.wav 0:06-0:06.4"
    assert by_track["guest"]["kind"] == "audio"
    assert by_track["guest"]["source_intervals"] == [[10.0, 12.0]]
    assert by_track["guest"]["summary"] == "Guest · raw/guest.wav 0:10-0:12"


def test_level_fx_envelope_and_mute_emit_track_level_fx_changed(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep")
    snap = capture_audio_basis_snapshot(project, defaults=DEFAULTS)

    edited = project.model_copy(deep=True)
    edited.timeline.tracks[0].fader_db = -3.0
    edited.processing_chains.append(
        ProcessingChain(track_id="guest", effects=[ProcessingEffect(effect="highpass")])
    )
    edited.mix.automation_envelopes.append(
        AutomationEnvelope(
            track_id="host",
            parameter="volume",
            points=[
                AutomationPoint(id="a1", time=0.0, value=0.8),
                AutomationPoint(id="a2", time=5.0, value=0.8),
            ],
        )
    )

    bands = diff_audio_basis(snap, edited, defaults=DEFAULTS)
    assert [b["summary"] for b in bands] == [
        "Host: level/FX changed",
        "Guest: level/FX changed",
    ]
    assert all(b["kind"] == "level_fx" for b in bands)

    muted_case = project.model_copy(deep=True)
    muted_case.timeline.tracks[1].muted = True
    mute_bands = diff_audio_basis(snap, muted_case, defaults=DEFAULTS)
    assert [b["summary"] for b in mute_bands] == ["Guest: level/FX changed"]


def test_clip_move_without_cut_flags_only_moved_track_as_timing(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep")
    snap = capture_audio_basis_snapshot(project, defaults=DEFAULTS)

    moved = project.model_copy(deep=True)
    moved.timeline.clips[1].timeline_start = 22.0

    bands = diff_audio_basis(
        snap,
        moved,
        defaults=DEFAULTS,
        approved_digest=audio_basis(project, defaults=DEFAULTS),
        current_digest=audio_basis(moved, defaults=DEFAULTS),
    )
    assert len(bands) == 1
    assert bands[0]["track_id"] == "guest"
    assert bands[0]["kind"] == "timing"
    assert bands[0]["summary"] == "Guest: timing changed"


def test_copy_touch_and_move_preserve_digest_and_emit_zero_bands(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep1")
    snap = capture_audio_basis_snapshot(project, defaults=DEFAULTS)
    digest1 = audio_basis(project, defaults=DEFAULTS)

    copy_dir = tmp_path / "moved" / "ep2"
    shutil.copytree(project.workspace_path(), copy_dir, copy_function=shutil.copy2)
    relocated = project.model_copy(deep=True)
    relocated.meta.workspace_dir = str(copy_dir.resolve())

    digest2 = audio_basis(relocated, defaults=DEFAULTS)
    assert digest1 == digest2
    assert (
        diff_audio_basis(
            snap,
            relocated,
            defaults=DEFAULTS,
            approved_digest=digest1,
            current_digest=digest2,
        )
        == []
    )


def test_formatting_fallbacks_track_add_remove_and_mix_ceiling(tmp_path: Path) -> None:
    project = _make_multitrack(tmp_path / "ep_cov")
    # Invalid / missing snapshots return cleanly.
    assert diff_audio_basis(None, project, defaults=DEFAULTS) == []
    assert diff_audio_basis({"tracks": "bad"}, project, defaults=DEFAULTS) == []

    # Exercise >=1h formatting + >3 intervals summary + track.media fallback + outside .. path normalization.
    long_proj = _make_multitrack(tmp_path / "ep_long")
    long_proj.sources = [
        SourceRecording(id="src-rel", path="sub/../../outside.wav", duration_sec=4000.0),
    ]
    long_proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=4000.0),
        ),
        Track(
            id="media-only",
            label="Fallback",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/guest.wav", duration_sec=20.0),
        ),
    ]
    long_proj.timeline.clips = [
        Clip(
            id="ch-long",
            track_id="host",
            source_id="src-rel",
            source_start=0.0,
            source_end=4000.0,
            timeline_start=0.0,
        ),
        Clip(
            id="cm-1",
            track_id="media-only",
            source_id=None,
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        ),
    ]
    snap_long = capture_audio_basis_snapshot(long_proj, defaults=DEFAULTS)

    edited_long = long_proj.model_copy(deep=True)
    # Four separate mutes -> 4 intervals -> (+1 more), plus hours whole & tenths timestamps.
    edited_long.timeline.clips[0].mute_regions = [
        ClipMuteRegion(start_s=10.0, end_s=12.0),
        ClipMuteRegion(start_s=20.0, end_s=22.0),
        ClipMuteRegion(start_s=3665.0, end_s=3668.4),
        ClipMuteRegion(start_s=3700.0, end_s=3705.0),
    ]
    # Trim clip on media-only (uses track.media fallback).
    edited_long.timeline.clips[1].source_end = 8.0
    # Add a third audible track -> curr_audible without prev_entry triggers audio band.
    edited_long.timeline.tracks.append(
        Track(
            id="added",
            label="Added",
            role=TrackRole.SFX,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    )
    edited_long.timeline.clips.append(
        Clip(
            id="ca-1",
            track_id="added",
            source_id="src-unknown",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
        )
    )

    bands_long = diff_audio_basis(snap_long, edited_long, defaults=DEFAULTS)
    summaries = {b["track_id"]: b["summary"] for b in bands_long}
    assert "outside.wav" in summaries["host"]
    assert "1:01:05-1:01:08.4" in summaries["host"]
    assert "(+1 more)" in summaries["host"]
    assert "raw/guest.wav 0:08-0:10" in summaries["media-only"]
    assert summaries["added"] == "Added · raw/host.wav 0:00-0:03"
    # Direct fallback check when track.media and source are both absent -> returns source_id.
    orphan_clip = Clip(
        id="c-orphan",
        track_id="host",
        source_id="src-orphan",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    assert _canonical_source(edited_long, None, orphan_clip) == "src-orphan"
    # Direct fallback via recording_audio_path when source_id is None and track.media is None.
    no_media_track = Track(id="host", label="Host", role=TrackRole.DIALOGUE)
    fallback_clip = Clip(
        id="c-fb",
        track_id="host",
        source_id=None,
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
    )
    assert _canonical_source(edited_long, no_media_track, fallback_clip) == "raw/host.wav"

    # Track removed completely without audible clips emits level_fx, and clip fade change emits timing.
    no_clips = _make_multitrack(tmp_path / "ep_empty_track")
    no_clips.timeline.clips = [no_clips.timeline.clips[0]]
    snap_empty = capture_audio_basis_snapshot(no_clips, defaults=DEFAULTS)
    removed_track = no_clips.model_copy(deep=True)
    removed_track.timeline.tracks = [removed_track.timeline.tracks[0]]
    assert [
        b["summary"] for b in diff_audio_basis(snap_empty, removed_track, defaults=DEFAULTS)
    ] == ["Guest: level/FX changed"]

    fade_changed = no_clips.model_copy(deep=True)
    fade_changed.timeline.clips[0].fade_in_ms = 75.0
    assert [
        b["summary"] for b in diff_audio_basis(snap_empty, fade_changed, defaults=DEFAULTS)
    ] == ["Host: timing changed"]

    # Digest mismatch with changed peak ceiling emits Mix fallback band.
    fake_prev = dict(snap_empty)
    fake_prev["peak_ceiling_db"] = -6.0
    mix_bands = diff_audio_basis(
        fake_prev,
        no_clips,
        defaults=DEFAULTS,
        approved_digest="old",
        current_digest="new",
    )
    assert [b["summary"] for b in mix_bands] == ["Mix: level/FX changed"]
