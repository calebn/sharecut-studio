"""Cross-run per-track reuse for ``fill_gate_holes`` via ``artifacts/gate_fill/reuse.json`` (#2890)."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.edits import gate_fill_reuse
from podcast_mcp.engines import gate_fill as gate_fill_engine
from podcast_mcp.engines import room_tone_floor, room_tone_recorded_bed
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    GateFillSource,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.project.store import WriteGrantKind, save_project, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.service import PipelineService
from podcast_mcp.util.coded_error import CodedValueError
from test_gate_fill import DURATION_SEC, ROOM_DB, SR, _defaults, _gated_track, _write_wav


def _clean_room_track(seed: int = 2222) -> np.ndarray:
    """Continuous room-floor track with no digital silence (0 gate holes)."""
    rng = np.random.default_rng(seed)
    return rng.normal(0.0, 10 ** (-70 / 20), round(DURATION_SEC * SR))


def _multi_track_project(
    tmp_path: Path,
    *,
    tracks_audio: dict[str, np.ndarray],
) -> EpisodeProject:
    project = EpisodeProject.create("gate_fill_reuse", str(tmp_path))
    for tid, samples in tracks_audio.items():
        _write_wav(tmp_path / "raw" / f"{tid}.wav", samples)
        project.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{tid}.wav",
                    duration_sec=DURATION_SEC,
                    sample_rate=SR,
                    channels=1,
                ),
            )
        )
        project.clips.append(
            Clip(
                id=f"c_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=DURATION_SEC,
                timeline_start=0.0,
            )
        )
    return project


def _attach_room_tone_bed(
    project: EpisodeProject, track_id: str, *, freq_hz: float = 220.0
) -> Path:
    t = np.arange(SR) / SR
    bed = 10 ** (-60 / 20) * np.sqrt(2) * np.sin(2 * np.pi * freq_hz * t)
    rel = f"raw/room-tone/{track_id}.wav"
    bed_path = project.workspace_path() / rel
    _write_wav(bed_path, bed)
    track = project.track_by_id(track_id)
    assert track is not None
    track.room_tone = MediaAsset(path=rel, duration_sec=1.0)
    existing = project.source_by_id(room_tone_recorded_bed.room_tone_source_id(track_id))
    if existing is None:
        project.sources.append(
            SourceRecording(id=room_tone_recorded_bed.room_tone_source_id(track_id), path=rel)
        )
    else:
        existing.path = rel
    return bed_path


class _SpyCalls:
    def __init__(self) -> None:
        self.planned: list[str] = []
        self.detected: list[Path] = []

    def reset(self) -> None:
        self.planned.clear()
        self.detected.clear()


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _SpyCalls:
    calls = _SpyCalls()
    real_plan = gate_fill_engine.plan_gate_fill
    real_detect = gate_fill_engine.detect_gate_holes

    def counted_plan(project: EpisodeProject, track: Track, *, fade_ms: int) -> Any:
        calls.planned.append(track.id)
        return real_plan(project, track, fade_ms=fade_ms)

    def counted_detect(path: Path) -> Any:
        calls.detected.append(path)
        return real_detect(path)

    monkeypatch.setattr(gate_fill_engine, "plan_gate_fill", counted_plan)
    monkeypatch.setattr(gate_fill_engine, "detect_gate_holes", counted_detect)
    return calls


def _read_sidecar(project: EpisodeProject) -> dict[str, Any]:
    return json.loads(gate_fill_reuse.reuse_sidecar_path(project).read_text(encoding="utf-8"))


def _write_sidecar(project: EpisodeProject, payload: Any) -> None:
    path = gate_fill_reuse.reuse_sidecar_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_unchanged_rerun_skips_plan_and_detect_and_preserves_artifacts(
    tmp_path: Path, spy: _SpyCalls
) -> None:
    project = _multi_track_project(
        tmp_path,
        tracks_audio={
            "guest": _gated_track(seed=11),
            "bed_speaker": _gated_track(seed=22),
            "clean": _clean_room_track(seed=33),
        },
    )
    _attach_room_tone_bed(project, "bed_speaker")
    defaults = _defaults()

    first_summary = pipeline_steps.fill_gate_holes(project, defaults)
    assert spy.planned == ["guest", "bed_speaker", "clean"]
    assert len(spy.detected) == 3

    guest_fill = project.track_by_id("guest").gate_fill
    bed_fill = project.track_by_id("bed_speaker").gate_fill
    clean_fill = project.track_by_id("clean").gate_fill
    assert guest_fill is not None and guest_fill.source is GateFillSource.COMFORT_NOISE
    assert bed_fill is not None and bed_fill.source is GateFillSource.ROOM_TONE_BED
    assert clean_fill is None

    guest_flac = tmp_path / guest_fill.path
    bed_flac = tmp_path / bed_fill.path
    guest_before = (guest_flac.read_bytes(), guest_flac.stat().st_mtime_ns)
    bed_before = (bed_flac.read_bytes(), bed_flac.stat().st_mtime_ns)
    sidecar_path = gate_fill_reuse.reuse_sidecar_path(project)
    assert sidecar_path.is_file()
    sidecar_mtime_before = sidecar_path.stat().st_mtime_ns

    spy.reset()
    second_summary = pipeline_steps.fill_gate_holes(project, defaults)

    assert spy.planned == []
    assert spy.detected == []
    assert second_summary == first_summary
    assert project.track_by_id("guest").gate_fill == guest_fill
    assert project.track_by_id("bed_speaker").gate_fill == bed_fill
    assert project.track_by_id("clean").gate_fill is None
    assert (guest_flac.read_bytes(), guest_flac.stat().st_mtime_ns) == guest_before
    assert (bed_flac.read_bytes(), bed_flac.stat().st_mtime_ns) == bed_before
    assert sidecar_path.stat().st_mtime_ns == sidecar_mtime_before


def test_cross_run_persistence_across_workspace_reload(tmp_path: Path, spy: _SpyCalls) -> None:
    project = _multi_track_project(
        tmp_path,
        tracks_audio={"guest": _gated_track(seed=11), "clean": _clean_room_track(seed=33)},
    )
    project.ensure_dirs()
    project_file = save_project(project)

    with write_grant(WriteGrantKind.DISPATCHER):
        ws1 = ProjectWorkspace.open(project_file)
        r1 = PipelineService(ws1).run(only_step="fill_gate_holes", unattended=True)
        assert spy.planned == ["guest", "clean"]
        s1 = next(s.message for s in r1.steps if s.step == "fill_gate_holes")

        spy.reset()
        ws2 = ProjectWorkspace.open(project_file)
        r2 = PipelineService(ws2).run(only_step="fill_gate_holes", unattended=True)
        s2 = next(s.message for s in r2.steps if s.step == "fill_gate_holes")

    assert spy.planned == []
    assert spy.detected == []
    assert s2 == s1
    assert ws2.project.track_by_id("guest").gate_fill == ws1.project.track_by_id("guest").gate_fill


def test_partial_per_track_reuse_recomputes_only_changed_media_or_bed(
    tmp_path: Path, spy: _SpyCalls
) -> None:
    project = _multi_track_project(
        tmp_path,
        tracks_audio={
            "guest": _gated_track(seed=11),
            "host": _gated_track(seed=44),
        },
    )
    bed_path = _attach_room_tone_bed(project, "host", freq_hz=220.0)
    defaults = _defaults()

    pipeline_steps.fill_gate_holes(project, defaults)
    guest_fill_1 = project.track_by_id("guest").gate_fill
    host_fill_1 = project.track_by_id("host").gate_fill
    assert guest_fill_1 is not None and host_fill_1 is not None
    guest_flac = tmp_path / guest_fill_1.path
    host_flac = tmp_path / host_fill_1.path
    guest_mtime = guest_flac.stat().st_mtime_ns
    host_mtime = host_flac.stat().st_mtime_ns

    # 1. Change only guest media -> host must be reused, only guest recomputed.
    _write_wav(tmp_path / "raw" / "guest.wav", _gated_track(room_db=-62.0, seed=99))
    spy.reset()
    pipeline_steps.fill_gate_holes(project, defaults)
    assert spy.planned == ["guest"]
    assert project.track_by_id("host").gate_fill == host_fill_1
    assert host_flac.stat().st_mtime_ns == host_mtime
    assert project.track_by_id("guest").gate_fill != guest_fill_1

    guest_fill_2 = project.track_by_id("guest").gate_fill
    assert guest_fill_2 is not None
    guest_mtime_2 = (tmp_path / guest_fill_2.path).stat().st_mtime_ns

    # 2. Change only host room-tone bed -> guest must be reused, only host recomputed.
    t = np.arange(SR) / SR
    _write_wav(bed_path, 10 ** (-58 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 330.0 * t))
    spy.reset()
    pipeline_steps.fill_gate_holes(project, defaults)
    assert spy.planned == ["host"]
    assert project.track_by_id("guest").gate_fill == guest_fill_2
    assert (tmp_path / guest_fill_2.path).stat().st_mtime_ns == guest_mtime_2
    assert guest_flac.stat().st_mtime_ns == guest_mtime


def _replace_with_same_size_and_mtime(path: Path, new_bytes: bytes | None = None) -> None:
    st = path.stat()
    payload = path.read_bytes() if new_bytes is None else new_bytes
    assert len(payload) == st.st_size
    tmp = path.with_suffix(path.suffix + ".tmp_replace")
    tmp.write_bytes(payload)
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    tmp.replace(path)


def test_invalidation_triggers_recompute_cleanly(
    tmp_path: Path, spy: _SpyCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A reusable setup helper per trigger so each trigger is tested independently.
    def fresh_armed(*, with_bed: bool = False) -> tuple[EpisodeProject, dict[str, Any]]:
        sub = tmp_path / f"case_{len(list(tmp_path.iterdir()))}"
        proj = _multi_track_project(sub, tracks_audio={"guest": _gated_track(seed=11)})
        if with_bed:
            _attach_room_tone_bed(proj, "guest")
        cfg = _defaults()
        pipeline_steps.fill_gate_holes(proj, cfg)
        spy.reset()
        return proj, cfg

    # 1. Media bytes changed (affects comfort noise / speech + holes)
    proj, cfg = fresh_armed()
    _write_wav(proj.workspace_path() / "raw" / "guest.wav", _gated_track(room_db=-60.0, seed=55))
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 2. Media mtime changed (even with identical bytes)
    proj, cfg = fresh_armed()
    media = proj.workspace_path() / "raw" / "guest.wav"
    st = media.stat()
    os.utime(media, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 3. Media ctime changed (same size + same mtime via atomic replace)
    proj, cfg = fresh_armed()
    media = proj.workspace_path() / "raw" / "guest.wav"
    _replace_with_same_size_and_mtime(media)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 4. gate_fill.fade_ms changed
    proj, cfg = fresh_armed()
    pipeline_steps.fill_gate_holes(proj, {"gate_fill": {"mode": "auto", "fade_ms": 20}})
    assert spy.planned == ["guest"]
    assert proj.track_by_id("guest").gate_fill is not None
    assert proj.track_by_id("guest").gate_fill.fade_ms == 20

    # 5. gate_fill.mode switched off -> auto
    proj, cfg = fresh_armed()
    off_summary = pipeline_steps.fill_gate_holes(proj, _defaults("off"))
    assert "off (gate_fill.mode)" in off_summary
    assert proj.track_by_id("guest").gate_fill is None
    assert not gate_fill_reuse.reuse_sidecar_path(proj).exists()
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]
    assert proj.track_by_id("guest").gate_fill is not None

    # 6. track.room_tone bed added, changed, and removed
    proj, cfg = fresh_armed(with_bed=False)
    _attach_room_tone_bed(proj, "guest", freq_hz=220.0)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]
    assert proj.track_by_id("guest").gate_fill.source is GateFillSource.ROOM_TONE_BED

    spy.reset()
    bed_path = _attach_room_tone_bed(proj, "guest", freq_hz=330.0)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    spy.reset()
    _replace_with_same_size_and_mtime(bed_path)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    spy.reset()
    proj.track_by_id("guest").room_tone = None
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]
    assert proj.track_by_id("guest").gate_fill.source is GateFillSource.COMFORT_NOISE

    # 7. FLAC file deleted
    proj, cfg = fresh_armed()
    flac = proj.workspace_path() / proj.track_by_id("guest").gate_fill.path
    flac.unlink()
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]
    assert flac.is_file()

    # 8. FLAC file tampered (same size + restored mtime -> ctime mismatch)
    proj, cfg = fresh_armed()
    flac = proj.workspace_path() / proj.track_by_id("guest").gate_fill.path
    _replace_with_same_size_and_mtime(flac, b"\x00" * flac.stat().st_size)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 9. FLAC file symlinked (to a real file inside workspace or dangling)
    proj, cfg = fresh_armed()
    flac = proj.workspace_path() / proj.track_by_id("guest").gate_fill.path
    copy_target = proj.workspace_path() / "raw" / "copy.flac"
    copy_target.write_bytes(flac.read_bytes())
    flac.unlink()
    flac.symlink_to(copy_target)
    pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 10. FFmpeg build ID changed
    proj, cfg = fresh_armed()
    with monkeypatch.context() as mp:
        mp.setattr(gate_fill_reuse, "ffmpeg_build_id", lambda: ("ffmpeg", "99.0", "new"))
        pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 11. ALGO_VERSION mismatch
    proj, cfg = fresh_armed()
    with monkeypatch.context() as mp:
        mp.setattr(gate_fill_reuse, "ALGO_VERSION", gate_fill_reuse.ALGO_VERSION + 1)
        pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]

    # 12. VAD availability changed when a room-tone bed is configured
    proj, cfg = fresh_armed(with_bed=True)
    with monkeypatch.context() as mp:
        mp.setattr(room_tone_floor, "_voice_detector_missing", lambda: True)
        mp.setattr(room_tone_recorded_bed, "_voice_detector_missing", lambda: True)
        pipeline_steps.fill_gate_holes(proj, cfg)
    assert spy.planned == ["guest"]


@pytest.mark.parametrize(
    "corrupt_payload",
    [
        "{not json",
        "[]",
        "null",
        json.dumps({"version": True, "tracks": {}}),
        json.dumps({"version": 999, "tracks": {}}),
        json.dumps({"version": 1, "tracks": []}),
    ],
    ids=["bad-json", "list", "null", "bool-version", "wrong-version", "bad-tracks"],
)
def test_corrupt_or_wrong_version_sidecar_recomputes_cleanly(
    tmp_path: Path, spy: _SpyCalls, corrupt_payload: str
) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})
    defaults = _defaults()
    pipeline_steps.fill_gate_holes(project, defaults)
    spy.reset()

    sidecar = gate_fill_reuse.reuse_sidecar_path(project)
    sidecar.write_text(corrupt_payload, encoding="utf-8")

    pipeline_steps.fill_gate_holes(project, defaults)
    assert spy.planned == ["guest"]
    assert _read_sidecar(project)["version"] == gate_fill_reuse.GATE_FILL_REUSE_VERSION


def test_malformed_or_bool_track_entries_are_rejected_and_recomputed(
    tmp_path: Path, spy: _SpyCalls
) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})
    defaults = _defaults()
    pipeline_steps.fill_gate_holes(project, defaults)
    valid = _read_sidecar(project)

    def mutate_and_check(mutator: Any) -> None:
        data = json.loads(json.dumps(valid))
        mutator(data["tracks"]["guest"])
        _write_sidecar(project, data)
        spy.reset()
        pipeline_steps.fill_gate_holes(project, defaults)
        assert spy.planned == ["guest"]

    mutate_and_check(lambda e: e.update({"holes": True}))
    mutate_and_check(lambda e: e.update({"holes": -1}))
    mutate_and_check(lambda e: e["fill"].update({"fade_ms": True}))
    mutate_and_check(lambda e: e["fill"].update({"holes": True}))
    mutate_and_check(lambda e: e.update({"fill_stamp": [True, 1, 1]}))
    mutate_and_check(lambda e: e.update({"fill_stamp": [1, 2]}))
    mutate_and_check(lambda e: e.update({"fill": None, "fill_stamp": [1, 2, 3]}))
    mutate_and_check(lambda e: e["fill"].update({"path": "../raw/guest.wav"}))
    mutate_and_check(lambda e: e["fill"].update({"path": "raw/guest.wav"}))


def test_unresolvable_or_symlinked_inputs_fail_closed_without_caching(
    tmp_path: Path, spy: _SpyCalls
) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})
    real_media = tmp_path / "raw" / "guest.wav"
    link_media = tmp_path / "raw" / "guest_link.wav"
    link_media.symlink_to(real_media)
    track = project.track_by_id("guest")
    track.media.path = "raw/guest_link.wav"

    assert gate_fill_reuse.gate_fill_track_input_key(project, track, fade_ms=10) is None
    pipeline_steps.fill_gate_holes(project, _defaults())
    assert spy.planned == ["guest"]
    assert _read_sidecar(project)["tracks"] == {}

    # Outside workspace also fails closed.
    track.media.path = "../outside.wav"
    assert gate_fill_reuse.gate_fill_track_input_key(project, track, fade_ms=10) is None

    # Symlinked room-tone bed fails closed too.
    track.media.path = "raw/guest.wav"
    bed = _attach_room_tone_bed(project, "guest")
    bed_link = tmp_path / "raw" / "room-tone" / "guest_link.wav"
    bed_link.symlink_to(bed)
    project.source_by_id(
        room_tone_recorded_bed.room_tone_source_id("guest")
    ).path = "raw/room-tone/guest_link.wav"
    assert gate_fill_reuse.gate_fill_track_input_key(project, track, fade_ms=10) is None


def test_failure_mid_loop_leaves_tracks_and_sidecar_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multi_track_project(
        tmp_path,
        tracks_audio={"guest": _gated_track(seed=11), "host": _gated_track(seed=44)},
    )
    defaults = _defaults()
    pipeline_steps.fill_gate_holes(project, defaults)
    guest_fill_before = project.track_by_id("guest").gate_fill
    host_fill_before = project.track_by_id("host").gate_fill
    sidecar = gate_fill_reuse.reuse_sidecar_path(project)
    sidecar_bytes_before = sidecar.read_bytes()

    # Invalidate both tracks so both must plan, and fail on the second track.
    _write_wav(tmp_path / "raw" / "guest.wav", _gated_track(room_db=-60.0, seed=77))
    _write_wav(tmp_path / "raw" / "host.wav", _gated_track(room_db=-60.0, seed=88))
    real_plan = gate_fill_engine.plan_gate_fill

    def failing_plan(proj: EpisodeProject, track: Track, *, fade_ms: int) -> Any:
        if track.id == "host":
            raise RuntimeError("boom on host")
        return real_plan(proj, track, fade_ms=fade_ms)

    monkeypatch.setattr(gate_fill_engine, "plan_gate_fill", failing_plan)

    with pytest.raises(RuntimeError, match="boom on host"):
        pipeline_steps.fill_gate_holes(project, defaults)

    assert project.track_by_id("guest").gate_fill == guest_fill_before
    assert project.track_by_id("host").gate_fill == host_fill_before
    assert sidecar.read_bytes() == sidecar_bytes_before


def test_invalid_config_raises_coded_error_and_leaves_sidecar_untouched(tmp_path: Path) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})
    pipeline_steps.fill_gate_holes(project, _defaults())
    sidecar_before = gate_fill_reuse.reuse_sidecar_path(project).read_bytes()

    with pytest.raises(CodedValueError) as exc_info:
        pipeline_steps.fill_gate_holes(project, _defaults("invalid"))
    assert exc_info.value.code == "pipeline_config_value_invalid"

    with pytest.raises(CodedValueError) as exc_fade:
        pipeline_steps.fill_gate_holes(project, {"gate_fill": {"mode": "auto", "fade_ms": -1}})
    assert exc_fade.value.code == "pipeline_config_value_invalid"
    assert gate_fill_reuse.reuse_sidecar_path(project).read_bytes() == sidecar_before


def test_sidecar_write_failure_does_not_fail_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})

    def enospc(*_a: Any, **_k: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(gate_fill_reuse, "write_json_atomic", enospc)
    summary = pipeline_steps.fill_gate_holes(project, _defaults())

    assert "comfort noise" in summary
    assert project.track_by_id("guest").gate_fill is not None
    assert not gate_fill_reuse.reuse_sidecar_path(project).exists()


def test_byte_identical_parity_between_reused_and_forced_fresh_run(
    tmp_path: Path, spy: _SpyCalls
) -> None:
    defaults = _defaults()
    proj = _multi_track_project(
        tmp_path,
        tracks_audio={
            "guest": _gated_track(seed=11),
            "host": _gated_track(seed=22),
            "clean": _clean_room_track(seed=33),
        },
    )
    _attach_room_tone_bed(proj, "host")
    proj.transcripts.append(
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="hello", start=0.6, end=1.0, confidence=0.95)],
        )
    )

    pipeline_steps.fill_gate_holes(proj, defaults)
    # Non-gate-fill edits (transcript word + clip + gain) must still preserve byte-identical parity.
    proj.transcripts[0].words[0].text = "hi"
    proj.track_by_id("guest").gain_db = -3.0
    proj.clips[0].timeline_start = 1.5

    reused_proj = proj.model_copy(deep=True)
    reused_proj.track_by_id("guest").gate_fill = None
    reused_proj.track_by_id("host").gate_fill = None

    spy.reset()
    reused_summary = pipeline_steps.fill_gate_holes(reused_proj, defaults)
    assert spy.planned == []

    reused_flacs = {
        tid: (
            reused_proj.workspace_path() / reused_proj.track_by_id(tid).gate_fill.path
        ).read_bytes()
        for tid in ("guest", "host")
    }

    # Remove existing FLACs and sidecar so the fresh run executes from scratch on the same media.
    for tid in ("guest", "host"):
        (proj.workspace_path() / reused_proj.track_by_id(tid).gate_fill.path).unlink()
    gate_fill_reuse.reuse_sidecar_path(proj).unlink()

    fresh_proj = proj.model_copy(deep=True)
    fresh_proj.track_by_id("guest").gate_fill = None
    fresh_proj.track_by_id("host").gate_fill = None
    fresh_summary = gate_fill_engine.fill_gate_holes(fresh_proj, defaults)

    assert reused_summary == fresh_summary
    assert len(reused_proj.editorial.edit_log) == len(proj.editorial.edit_log) + 1
    assert reused_proj.model_dump(
        mode="json", exclude={"editorial": {"edit_log"}}
    ) == fresh_proj.model_dump(mode="json", exclude={"editorial": {"edit_log"}})
    for tid in ("guest", "host"):
        f_fill = fresh_proj.track_by_id(tid).gate_fill
        assert f_fill is not None
        assert (fresh_proj.workspace_path() / f_fill.path).read_bytes() == reused_flacs[tid]


def test_media_changed_while_read_is_not_recorded_in_reuse_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multi_track_project(tmp_path, tracks_audio={"guest": _gated_track(seed=11)})
    media = tmp_path / "raw" / "guest.wav"
    replacement = tmp_path / "raw" / "guest.replacement"
    _write_wav(replacement, _gated_track(seed=11) * 0.5)
    st = media.stat()
    assert replacement.stat().st_size == st.st_size
    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))

    real_write = gate_fill_engine._write_fill

    def replace_during_write(*args: Any, **kwargs: Any) -> str:
        rel = real_write(*args, **kwargs)
        replacement.replace(media)
        return rel

    monkeypatch.setattr(gate_fill_engine, "_write_fill", replace_during_write)
    summary = pipeline_steps.fill_gate_holes(project, _defaults())

    assert "media changed while read" in summary
    assert project.track_by_id("guest").gate_fill is None
    assert _read_sidecar(project)["tracks"] == {}
    assert ROOM_DB < 0
