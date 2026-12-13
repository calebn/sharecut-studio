"""Integration tests for #5631 pre-compression de-bleed pipeline cutover."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.debleed_pipeline import (
    current_debleed_path,
    resolve_effective_source_path,
    run_project_debleed,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.project_format import SUPPORTED_PROJECT_VERSION, migrate_document
from podcast_mcp.pipeline.runner import AUDIO_AFFECTING_STEPS, STEP_NAMES
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import AnalysisService, TimelineService
from podcast_mcp.util.dsp import rms_db

ROOT = Path(__file__).resolve().parents[1]
AMI_BLEED_DIR = ROOT / "tests" / "fixtures" / "ami_bleed_60s" / "raw"


def _make_lab_bleed_workspace(tmp_path: Path) -> Path:
    ws_dir = tmp_path / "ep"
    raw_dir = ws_dir / "raw"
    raw_dir.mkdir(parents=True)
    shutil.copy2(AMI_BLEED_DIR / "host.wav", raw_dir / "host.wav")
    shutil.copy2(AMI_BLEED_DIR / "guest.wav", raw_dir / "guest.wav")

    project = EpisodeProject.create("ep", str(ws_dir))
    for tid, fname in (("host", "raw/host.wav"), ("guest", "raw/guest.wav")):
        project.timeline.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid.title(),
                media=MediaAsset(path=fname, duration_sec=60.0, sample_rate=16000, channels=1),
            )
        )
        project.timeline.clips.append(
            Clip(
                id=f"clip_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=60.0,
                timeline_start=0.0,
            )
        )
    project_file = ws_dir / EPISODE_PROJECT_FILENAME
    save_project(project, project_file)
    return project_file


def test_debleed_tracks_step_runs_pre_compression_after_align() -> None:
    assert "debleed_tracks" in STEP_NAMES
    assert "debleed_tracks" in AUDIO_AFFECTING_STEPS
    idx_align = STEP_NAMES.index("require_align_accept")
    idx_debleed = STEP_NAMES.index("debleed_tracks")
    idx_room_tone = STEP_NAMES.index("extract_room_tone_beds")
    idx_clean = STEP_NAMES.index("clean_audio")
    idx_compress = STEP_NAMES.index("compress_tracks")
    idx_balance = STEP_NAMES.index("balance_tracks")
    assert idx_align < idx_debleed < idx_room_tone < idx_clean < idx_compress < idx_balance


def test_debleed_pipeline_caches_and_supports_undo_redo_and_track_bypass(tmp_path: Path) -> None:
    project_file = _make_lab_bleed_workspace(tmp_path)
    ws = ProjectWorkspace.open(project_file)
    svc = AnalysisService(ws)

    with write_grant(WriteGrantKind.DISPATCHER):
        first = svc.debleed_tracks()
    assert first["applied_count"] >= 1
    applied_tid = next(row["track_id"] for row in first["tracks"] if row["status"] == "applied")
    victim = ws.project.track_by_id(applied_tid)
    assert victim is not None and victim.debleed is not None
    assert victim.debleed.reduction_db >= 6.0
    assert len(victim.debleed.spans) >= 1
    debleed_wav = current_debleed_path(ws.project, victim)
    assert debleed_wav is not None and debleed_wav.is_file()

    # Deterministic cache hit on identical inputs.
    with write_grant(WriteGrantKind.DISPATCHER):
        second = svc.debleed_tracks()
    assert second["applied_count"] == 0
    assert second["cached_count"] >= 1

    # History Undo / Redo round-trip.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    victim_undone = ws.project.track_by_id(applied_tid)
    assert victim_undone is not None and victim_undone.debleed is None
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    victim_redone = ws.project.track_by_id(applied_tid)
    assert victim_redone is not None and victim_redone.debleed is not None

    # Per-track manual bypass disables de-bleed cleanly.
    with write_grant(WriteGrantKind.DISPATCHER):
        bypass = svc.set_track_debleed(track_id=applied_tid, enabled=False)
    assert bypass["enabled"] is False
    assert bypass["debleed_disabled"] is True
    victim_off = ws.project.track_by_id(applied_tid)
    assert victim_off is not None and victim_off.debleed is None
    assert current_debleed_path(ws.project, victim_off) is None

    # Running debleed again skips the disabled track.
    outcomes = run_project_debleed(ws.project, load_defaults())
    by_id = {o.track_id: o for o in outcomes}
    assert by_id[applied_tid].status == "skipped"


def test_clip_bleed_restore_blends_raw_back_over_debleed_span(tmp_path: Path) -> None:
    project_file = _make_lab_bleed_workspace(tmp_path)
    ws = ProjectWorkspace.open(project_file)
    with write_grant(WriteGrantKind.DISPATCHER):
        res = AnalysisService(ws).debleed_tracks()

    applied_tid = next(row["track_id"] for row in res["tracks"] if row["status"] == "applied")
    victim = ws.project.track_by_id(applied_tid)
    assert victim is not None and victim.debleed is not None and victim.debleed.spans
    clip_id = f"clip_{applied_tid}"
    inspect = TimelineService(ws).inspect_clip_bleed(clip_id, track_id=applied_tid)
    assert inspect.regions
    target_region = inspect.regions[0]
    span_start, span_end = target_region.source.start_s, target_region.source.end_s

    # Apply manual restore bypass on the first attenuated region.
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ws).restore_clip_bleed(target_region.target)
    clip = next(c for c in ws.project.clips if c.id == clip_id)
    assert clip.bleed_restore is not None
    raw_path = (ws.project.workspace_path() / f"raw/{applied_tid}.wav").resolve()
    debleed_path = current_debleed_path(ws.project, victim)
    assert debleed_path is not None

    effective = resolve_effective_source_path(ws.project, victim, clip, raw_path)
    assert effective != debleed_path and effective.is_file()

    # Inside the restored window, blended audio matches raw; outside, it stays de-bled.
    dur = max(0.05, span_end - span_start - 0.06)
    mid_start = span_start + 0.03
    raw_seg = load_mono_window(raw_path, start_sec=mid_start, duration_sec=dur, sample_rate=16000)
    eff_seg = load_mono_window(effective, start_sec=mid_start, duration_sec=dur, sample_rate=16000)
    deb_seg = load_mono_window(
        debleed_path, start_sec=mid_start, duration_sec=dur, sample_rate=16000
    )
    assert abs(rms_db(eff_seg) - rms_db(raw_seg)) <= 0.5
    assert rms_db(eff_seg) > rms_db(deb_seg) + 3.0
    assert np.allclose(eff_seg, raw_seg, atol=2e-3)


def test_v2_12_to_v2_13_migration_strips_legacy_bleed_fields_on_load(tmp_path: Path) -> None:
    ws_dir = tmp_path / "legacy_ep"
    ws_dir.mkdir()
    legacy_doc = EpisodeProject.create("legacy", str(ws_dir)).model_dump(mode="json", by_alias=True)
    legacy_doc["version"] = "2.12"
    legacy_doc["timeline"]["tracks"] = [
        {
            "id": "host",
            "label": "Host",
            "role": "dialogue",
            "transcript_gate": True,
            "transcript_gate_scope": [{"start_s": 0.0, "end_s": 5.0}],
        }
    ]
    legacy_doc["timeline"]["clips"] = [
        {
            "id": "c1",
            "track_id": "host",
            "source_start": 0.0,
            "source_end": 5.0,
            "timeline_start": 0.0,
            "off_speaker_mute_regions": [{"start_s": 1.0, "end_s": 2.0}],
        }
    ]
    legacy_doc["editorial"]["retained_bleed_alignments"] = [
        {
            "id": "r1",
            "direct_track_id": "host",
            "bleed_track_id": "guest",
            "start_s": 0.0,
            "end_s": 2.0,
            "previous_timeline_start": 0.0,
            "timeline_start": 0.0,
        }
    ]
    raw_copy = json.loads(json.dumps(legacy_doc))
    from_ver = migrate_document(raw_copy)
    assert from_ver == "2.12"
    assert raw_copy["version"] == SUPPORTED_PROJECT_VERSION
    assert "transcript_gate" not in raw_copy["timeline"]["tracks"][0]
    assert "transcript_gate_scope" not in raw_copy["timeline"]["tracks"][0]
    assert "off_speaker_mute_regions" not in raw_copy["timeline"]["clips"][0]
    assert "retained_bleed_alignments" not in raw_copy["editorial"]

    proj_file = ws_dir / EPISODE_PROJECT_FILENAME
    proj_file.write_text(json.dumps(legacy_doc, indent=2), encoding="utf-8")
    loaded = load_project(proj_file)
    assert loaded.version == SUPPORTED_PROJECT_VERSION
    assert loaded.track_by_id("host") is not None


def test_primary_source_id_clips_use_debleed_and_secondary_sources_bypass(tmp_path: Path) -> None:
    """J1/J2 clips with primary ``clip.source_id`` must render through de-bleed; secondary sources bypass."""
    from podcast_mcp.engines.debleed_pipeline import (
        _track_timeline_offset_sec,
        is_primary_track_clip,
    )
    from podcast_mcp.engines.timeline_render import _placement_source_path, restore_applies
    from podcast_mcp.models import ClipBleedRestore, SourceRecording
    from podcast_mcp.models.episode import SourceSpan
    from podcast_mcp.services.document.bleed_inspection import inspect_clip_bleed
    from podcast_mcp.util.hashing import sha256_file

    ws_path = _make_lab_bleed_workspace(tmp_path)
    project = load_project(ws_path)
    host_track = project.track_by_id("host")
    assert host_track is not None and host_track.media is not None
    primary_src = SourceRecording(
        id="src_host_primary",
        path=host_track.media.path,
        duration_sec=host_track.media.duration_sec,
        sample_rate=host_track.media.sample_rate,
        channels=host_track.media.channels,
    )
    secondary_wav = Path(project.workspace_dir) / "raw" / "host_insert.wav"
    secondary_wav.write_bytes((Path(project.workspace_dir) / host_track.media.path).read_bytes())
    secondary_src = SourceRecording(
        id="seg_insert_01",
        path="raw/host_insert.wav",
        duration_sec=host_track.media.duration_sec,
        sample_rate=host_track.media.sample_rate,
        channels=host_track.media.channels,
    )
    project.sources.extend([primary_src, secondary_src])
    primary_clip = next(c for c in project.clips if c.track_id == "host")
    guest_clip = next(c for c in project.clips if c.track_id == "guest")
    primary_clip.source_id = primary_src.id
    primary_clip.source_start = 1.0
    primary_clip.timeline_start = 1.5
    guest_clip.source_start = 1.0
    guest_clip.timeline_start = 1.5
    secondary_clip = Clip(
        id="clip_insert",
        track_id="host",
        source_id=secondary_src.id,
        source_start=0.0,
        source_end=2.0,
        timeline_start=70.0,
    )
    project.timeline.clips.append(secondary_clip)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, ws_path)

    assert is_primary_track_clip(project, "host", primary_clip)
    assert not is_primary_track_clip(project, "host", secondary_clip)
    assert _track_timeline_offset_sec(project, host_track) == pytest.approx(0.5)

    outcomes = run_project_debleed(project, load_defaults())
    assert any(o.track_id == "host" and o.status == "applied" for o in outcomes)
    debleed_path = current_debleed_path(project, host_track)
    assert debleed_path is not None

    raw_host = (Path(project.workspace_dir) / host_track.media.path).resolve()
    assert (
        resolve_effective_source_path(project, host_track, primary_clip, raw_host) == debleed_path
    )
    assert (
        _placement_source_path(project, host_track, primary_clip, {}).resolve()
        == debleed_path.resolve()
    )
    assert (
        resolve_effective_source_path(project, host_track, secondary_clip, secondary_wav)
        == secondary_wav
    )
    assert (
        _placement_source_path(project, host_track, secondary_clip, {}).resolve()
        == secondary_wav.resolve()
    )

    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, ws_path)
    ws = ProjectWorkspace.open(ws_path)
    primary_insp = inspect_clip_bleed(ws, primary_clip.id, track_id="host")
    secondary_insp = inspect_clip_bleed(ws, secondary_clip.id, track_id="host")
    assert primary_insp.plan_state == "ready"
    assert secondary_insp.plan_state == "disabled"
    assert secondary_insp.regions == []

    # Bleed restore on a primary source_id clip blends raw back into debleed; secondary does not trigger restore_applies.
    secondary_clip.bleed_restore = ClipBleedRestore(
        source_sha256=sha256_file(secondary_wav),
        regions=[SourceSpan(start_s=0.2, end_s=0.5)],
    )
    assert not restore_applies(project, host_track)
    primary_clip.bleed_restore = ClipBleedRestore(
        source_sha256=sha256_file(raw_host),
        regions=[SourceSpan(start_s=1.2, end_s=1.6)],
    )
    assert restore_applies(project, host_track)
    restored = resolve_effective_source_path(project, host_track, primary_clip, raw_host)
    assert restored != debleed_path and restored != raw_host and restored.is_file()

    # R2-B1: secondary recording with clip=None (recording proxy) must NOT substitute primary debleed.
    assert resolve_effective_source_path(project, host_track, None, secondary_wav) == secondary_wav
    # Write a loud distinct tone into secondary_wav so proxy RMS proves Take 2 audio was rendered.
    import wave

    from podcast_mcp.edits.audition_waveform import _bleed_muted_spans
    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.engines.source_proxy_audio import (
        SourceProxySelection,
        capture_source_proxy_inputs,
        render_source_proxy_inputs,
    )
    from podcast_mcp.models import GateFill, GateFillSource

    sr = 16000
    t = np.arange(2 * sr) / sr
    tone = np.clip(np.rint(0.6 * np.sin(2 * np.pi * 440.0 * t) * 32767.0), -32768, 32767).astype(
        "<i2"
    )
    with wave.open(str(secondary_wav), "wb") as wf:
        wf.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        wf.writeframes(tone.tobytes())
    secondary_clip.bleed_restore = None
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, ws_path)
    captured = capture_source_proxy_inputs(
        project,
        SourceProxySelection(recordings=(("host", secondary_src.id),)),
        FFmpegEngine(),
        defaults=load_defaults(),
    )
    sec_proxy_out = tmp_path / "sec_proxy.wav"
    render_source_proxy_inputs(
        project,
        captured.recordings[("host", secondary_src.id)],
        sec_proxy_out,
        engine=FFmpegEngine(),
        defaults=load_defaults(),
    )
    rendered_sec = load_mono_window(sec_proxy_out, start_sec=0.1, duration_sec=1.0, sample_rate=sr)
    assert float(np.sqrt(np.mean(rendered_sec**2))) > 0.35

    # Audition waveform bleed overlay must skip secondary clips (timeline 70..72s).
    secondary_only_spans = _bleed_muted_spans(project, SessionTimeline(project), "host", 70.0, 72.0)
    assert secondary_only_spans == []

    # R2-B2: gate_fill_paths must still match primary debleed & restored derivatives, and skip secondary.
    from podcast_mcp.engines.timeline_render import gate_fill_paths

    fill_rel = "artifacts/gate_fill/host.flac"
    fill_abs = Path(project.workspace_dir) / fill_rel
    fill_abs.parent.mkdir(parents=True, exist_ok=True)
    fill_abs.write_bytes(b"fake-fill")
    raw_stat = raw_host.stat()
    host_track.gate_fill = GateFill(
        path=fill_rel,
        source=GateFillSource.COMFORT_NOISE,
        media_size=raw_stat.st_size,
        media_mtime_ns=raw_stat.st_mtime_ns,
        holes=2,
        filled_sec=1.0,
        level_db=-45.0,
        fade_ms=20.0,
    )
    got_fills = gate_fill_paths(project, host_track, [debleed_path, restored, secondary_wav])
    assert got_fills == [fill_abs.resolve(), fill_abs.resolve(), None]


def test_placement_path_cache_and_early_debleed_exit(tmp_path: Path, monkeypatch) -> None:
    """#2359: ``resolve_effective_source_path`` short-circuits when de-bleed is inactive, and
    ``track_grid`` / ``placed_track_audio`` cache effective & gate-fill paths per ``source_id``
    while keeping per-clip ``bleed_restore`` regions distinct."""
    from podcast_mcp.engines import debleed_pipeline, timeline_render
    from podcast_mcp.engines.audio import sources
    from podcast_mcp.models import ClipBleedRestore
    from podcast_mcp.models.episode import SourceSpan
    from podcast_mcp.util.hashing import sha256_file

    ws_dir = _make_lab_bleed_workspace(tmp_path)
    ws = ProjectWorkspace.open(ws_dir)
    project = ws.project
    host_track = next(t for t in project.tracks if t.id == "host")
    base_clip = next(c for c in project.clips if c.track_id == "host")
    raw_host = (Path(project.workspace_dir) / host_track.media.path).resolve()

    # 1. Early exit when de-bleed is absent: never calls _track_raw_path or same_recording.
    monkeypatch.setattr(
        debleed_pipeline,
        "_track_raw_path",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("_track_raw_path called")),
    )
    assert resolve_effective_source_path(project, host_track, base_clip, raw_host) == raw_host
    monkeypatch.undo()

    # 2. Multi-clip caching across track_grid + placed_track_audio when de-bleed is active,
    #    preserving distinct restored derivatives for clips with bleed_restore regions.
    run_project_debleed(project, defaults=load_defaults())
    host_track = next(t for t in project.tracks if t.id == "host")
    debleed_path = current_debleed_path(project, host_track)
    assert debleed_path is not None

    clips = [
        Clip(
            id=f"h_{i}",
            track_id="host",
            source_start=float(i),
            source_end=float(i) + 0.8,
            timeline_start=float(i),
        )
        for i in range(4)
    ]
    clips[2].bleed_restore = ClipBleedRestore(
        source_sha256=sha256_file(raw_host),
        regions=[SourceSpan(start_s=2.1, end_s=2.5)],
    )
    project.clips = [c for c in project.clips if c.track_id != "host"] + clips

    eff_calls = 0
    gf_calls = 0
    real_eff = debleed_pipeline.resolve_effective_source_path
    real_gf = timeline_render.gate_fill_paths

    def spy_eff(proj, trk, clp, raw):
        nonlocal eff_calls
        eff_calls += 1
        return real_eff(proj, trk, clp, raw)

    def spy_gf(proj, trk, paths):
        nonlocal gf_calls
        gf_calls += 1
        return real_gf(proj, trk, paths)

    monkeypatch.setattr(debleed_pipeline, "resolve_effective_source_path", spy_eff)
    monkeypatch.setattr(timeline_render, "gate_fill_paths", spy_gf)

    grid = timeline_render.track_grid(project, host_track, clips)
    placed = timeline_render.placed_track_audio(project, host_track, clips, grid=grid)

    # Without caching: 4 clips * (track_grid + _spans_and_borrow + placed_track_audio) = 12 eff
    # calls and 8 gf calls. With caching: 1 shared + 1 restore per pass = 4 eff, 4 gf total.
    assert eff_calls <= 5
    assert gf_calls <= 4

    srcs = [s.path.resolve() for s in sources(placed.audio)]
    assert srcs[0] == debleed_path.resolve()
    assert srcs[1] == debleed_path.resolve()
    assert srcs[3] == debleed_path.resolve()
    assert srcs[2] != debleed_path.resolve() and srcs[2] != raw_host and srcs[2].is_file()
