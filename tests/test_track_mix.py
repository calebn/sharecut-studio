"""Saved track mix state (#386): the volume fader and the mix mute.

The fader sits on top of the pipeline's staging gain (output = gain_db +
fader_db), balance never touches it, and it's applied at mix time, so a
volume or mute change stales the premix without staling any stem. Both are
listening choices: edits, the audio audit and render caches ignore them.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import subprocess
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from actors import HOST_PERSON
from play_patch import patch_play
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import play_audit
from podcast_mcp.engines.audio_audit import _rms_for_track_at_timeline
from podcast_mcp.engines.balance import balance_basis_digest
from podcast_mcp.engines.mastering import LoudnormPlan, MasterResult
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.play_audit import (
    mastered_is_fresh,
    mastered_path,
    mix_gains,
    mix_render_hash,
    premix_hash_path,
    premix_is_stale,
    premix_path,
    premix_stale_vs_mix,
    premix_stale_vs_stems,
    read_mastered_hash,
    read_premix_ceiling_db,
    read_premix_hash,
    read_premix_trim_db,
    track_render_hash,
    write_premix_hash,
    write_stem_hash,
)
from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint
from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.mcp.server import track_set_mute_tool, track_set_volume_tool
from podcast_mcp.models import (
    AutomationEnvelope,
    Clip,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import FADER_MAX_DB, FADER_MIN_DB
from podcast_mcp.pipeline import steps
from podcast_mcp.project.history.summary import format_history_group_title
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    EpisodeService,
    HistoryService,
)
from podcast_mcp.services.document.play import PlayRequest, PlayService, _compose_gain_db
from podcast_mcp.services.document_sync import DocumentSyncService, submit_host_command_result
from podcast_mcp.services.document_sync.capabilities import authorize_document_command
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.projections import projection_for_command
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util import atomic_render
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.project_state import render_lock, render_lock_path
from podcast_mcp.util.tracks import stem_path
from render_lock_signal import render_contention_signal
from ripple_helpers import ripple_cut

ROOT = Path(__file__).resolve().parents[1]


def _two_tracks(minimal_project: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
            gain_db=-2.0,
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        ),
    ]
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _mix_wav(payload: bytes = b"\0\0") -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 48_000, 0, "NONE", "not compressed"))
        audio.writeframes(payload + b"\0" * (len(payload) % 2))
    return buffer.getvalue()


def _mixed_tracks(path: Path) -> list[str]:
    with wave.open(str(path), "rb") as audio:
        return json.loads(audio.readframes(audio.getnframes()).rstrip(b"\0"))


def _fake_premix(ws: ProjectWorkspace) -> None:
    premix = premix_path(ws.project)
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(_mix_wav())


def _fake_rendered_stems(project) -> dict[str, str]:
    """Pretend the stem step ran: ``track_outputs.json`` lists every track."""
    tracks_dir = project.artifacts_dir() / "tracks"
    tracks_dir.mkdir(parents=True, exist_ok=True)
    rendered = {t.id: str(tracks_dir / f"{t.id}.wav") for t in project.tracks}
    (project.artifacts_dir() / "track_outputs.json").write_text(json.dumps(rendered))
    return rendered


def _mixing_engine() -> MagicMock:
    """An ffmpeg stand-in whose mix writes the file it's asked for."""
    eng = MagicMock()
    eng.mix_tracks.side_effect = lambda inputs, out, **_kw: (
        out.write_bytes(_mix_wav(b"MIX!")) or out
    )
    eng.mix_peak_db.return_value = 1.5
    return eng


def _fresh_stems(project) -> dict[str, str]:
    """Rendered stems whose hashes match the project."""
    rendered = _fake_rendered_stems(project)
    for track_id, path in rendered.items():
        Path(path).write_bytes(b"RIFF")
        write_stem_hash(project, track_id, defaults=load_defaults())
    return rendered


def _mastering_engine() -> MagicMock:
    """Mix writes the track ids it mixed; master copies the premix; loudness unmeasured."""
    eng = MagicMock()
    eng.mix_tracks.side_effect = lambda inputs, out, **_kw: out.write_bytes(
        _mix_wav(json.dumps(sorted(Path(p).stem for p, _gain in inputs)).encode())
    )

    def _fake_master(src, dst, **_kw):
        shutil.copyfile(src, dst)
        return MasterResult(Path(dst), LoudnormPlan(two_pass=False), None, "dynamic", None)

    eng.master_loudness.side_effect = _fake_master
    eng.mix_peak_db.return_value = 1.5
    eng.measure_loudness_full.return_value = None
    return eng


def _retargeted(defaults: dict[str, Any]) -> dict[str, Any]:
    return {**defaults, "master": {**defaults["master"], "integrated_lufs": -19.0}}


def _export(ws: ProjectWorkspace, eng: MagicMock) -> MagicMock:
    with (
        patch.object(steps, "ffmpeg", return_value=eng),
        patch("podcast_mcp.services.pipeline.service.ffmpeg", return_value=eng),
        patch("podcast_mcp.export.episode.export_episode_deliverables", return_value=[]) as export,
    ):
        PipelineService(ws).export_audio([{"ext": "mp3"}])
    return export


def _shipped(export: MagicMock) -> list[str]:
    return _mixed_tracks(Path(export.call_args.args[2]))


def test_export_after_mute_and_refresh_ships_the_new_mix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
        assert _mixed_tracks(mastered_path(ws.project)) == ["guest", "host"]
        EpisodeService(ws).set_track_mute("guest", True)
        steps.mix_with_music(ws.project, defaults)
    export = _export(ws, eng)
    assert _shipped(export) == ["host"]
    assert mastered_is_fresh(ws.project)


def test_export_after_a_mute_without_refresh_remixes_first(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
    EpisodeService(ws).set_track_mute("guest", True)
    with patch.object(steps, "assemble_timeline") as assemble:
        export = _export(ws, eng)
    assert assemble.called
    assert _shipped(export) == ["host"]


def test_real_wav_export_refreshes_music_fx_and_media_once(
    tmp_path: Path, sample_wav: Path
) -> None:
    project = EpisodeProject.create("music freshness", str(tmp_path / "episode"))
    project.ensure_dirs()
    path = save_project(project)
    other = tmp_path / "other.wav"
    subprocess.run(
        [
            resolve_ffmpeg(),
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=2",
            "-ar",
            "48000",
            str(other),
        ],
        check=True,
    )
    ws = ProjectWorkspace.open(path)
    episode = EpisodeService(ws)
    episode.add_track("voice", str(sample_wav), role="dialogue")
    episode.add_track("music", str(other), role="music")
    service = PipelineService(ws)

    first = service.export_audio([{"ext": "wav"}]).paths[0].read_bytes()
    first_premix = premix_path(ws.project).read_bytes()
    AnalysisService(ws).add_effect(track_id="music", effect="highpass", params={"frequency": 3000})
    assert premix_is_stale(ws.project, defaults=load_defaults()) is True
    assert EditService(ws).render_status()["needs_rerender"] is True
    second = service.export_audio([{"ext": "wav"}]).paths[0].read_bytes()
    assert second != first
    assert premix_path(ws.project).read_bytes() != first_premix
    assert premix_is_stale(ws.project, defaults=load_defaults()) is False

    episode.set_track_media("music", str(sample_wav))
    assert premix_is_stale(ws.project, defaults=load_defaults()) is True
    third = service.export_audio([{"ext": "wav"}]).paths[0].read_bytes()
    assert third != second
    assert premix_is_stale(ws.project, defaults=load_defaults()) is False
    revision = premix_path(ws.project).stat().st_mtime_ns
    reopened = ProjectWorkspace.open(path)
    PipelineService(reopened).export_audio([{"ext": "wav"}])
    assert premix_path(reopened.project).stat().st_mtime_ns == revision


def test_an_unchanged_project_reuses_the_master(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
    _export(ws, eng)
    _export(ws, eng)
    assert eng.master_loudness.call_count == 1


def test_a_stem_behind_its_edits_stales_the_premix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    rendered = _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        assert premix_is_stale(ws.project, defaults=defaults) is False
        ws.project.track_by_id("guest").gain_db = 4.0
        assert premix_is_stale(ws.project, defaults=defaults) is True
        ws.project.track_by_id("guest").muted = True
        steps.mix_with_music(ws.project, defaults)
        ws.project.track_by_id("guest").gain_db = 5.0
        assert premix_is_stale(ws.project, defaults=defaults) is False
        ws.project.track_by_id("guest").muted = False
        ws.project.track_by_id("guest").gain_db = 0.0
        steps.mix_with_music(ws.project, defaults)
        Path(rendered["guest"]).unlink()
        assert premix_is_stale(ws.project, defaults=defaults) is False


def test_the_status_carries_the_premix_answer_a_guest_reads(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()

    def premix_status() -> dict:
        return render_status_report(ws.project, defaults=defaults)["premix"]

    assert premix_status()["is_stale"] is False
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        assert premix_status()["is_stale"] is False
        ws.project.track_by_id("guest").gain_db = 4.0
        status = premix_status()
        assert status["is_stale"] is True
        assert status["is_stale"] == premix_is_stale(ws.project, defaults=defaults)
        assert render_status_report(ws.project, defaults=defaults)["needs_rerender"] is True


@pytest.mark.parametrize("role", [TrackRole.MUSIC, TrackRole.INTRO, TrackRole.OUTRO, TrackRole.SFX])
def test_a_non_dialogue_stem_behind_its_effects_stales_the_premix(
    minimal_project: Path, role: TrackRole
) -> None:
    ws = _two_tracks(minimal_project)
    bed = ws.project.track_by_id("guest")
    assert bed is not None
    bed.role = role
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    eng.probe.return_value.duration_sec = 6.0
    eng.render_dialogue_track.side_effect = lambda _project, _track, out, **_kw: out.write_bytes(
        b"RIFF"
    )
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, load_defaults())
    assert premix_is_stale(ws.project, defaults=load_defaults()) is False

    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    ws.project.processing_chains.append(
        ProcessingChain(
            track_id="guest",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": 3000})],
        )
    )
    assert premix_is_stale(ws.project, defaults=load_defaults()) is True
    assert render_status_report(ws.project, defaults=load_defaults())["needs_rerender"] is True

    bed.muted = True
    assert premix_is_stale(ws.project, defaults=load_defaults()) is True
    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    assert premix_is_stale(ws.project, defaults=load_defaults()) is False
    ws.project.processing_chains[-1].effects[0].params["frequency"] = 4000
    assert premix_is_stale(ws.project, defaults=load_defaults()) is False


def test_a_master_without_a_matching_hash_is_stale(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        mastered_path(ws.project).write_bytes(b"RIFF")
        assert mastered_is_fresh(ws.project) is False
        steps.master_loudness(ws.project, defaults)
        assert mastered_is_fresh(ws.project) is True
        eng.master_loudness.side_effect = RuntimeError("ffmpeg died")
        with pytest.raises(RuntimeError):
            steps.master_loudness(ws.project, _retargeted(defaults))
    assert read_mastered_hash(ws.project) is None
    assert mastered_is_fresh(ws.project) is False


def test_output_gain_adds_the_fader_to_the_staging_gain() -> None:
    track = Track(id="a", label="A", gain_db=-2.0, fader_db=-3.5)
    assert track.output_gain_db == -5.5
    with pytest.raises(ValidationError):
        Track(id="a", label="A", fader_db=12.5)
    with pytest.raises(ValidationError):
        Track(id="a", label="A", fader_db=-61)


def test_the_volume_range_matches_the_schema() -> None:
    schema = json.loads((ROOT / "schemas/episode.project.schema.json").read_text(encoding="utf-8"))
    fader = schema["$defs"]["Track"]["properties"]["fader_db"]
    assert (fader["minimum"], fader["maximum"]) == (FADER_MIN_DB, FADER_MAX_DB)


def test_set_track_volume_saves_rounds_and_undoes(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    out = EpisodeService(ws).set_track_volume("host", -3.337)
    assert out.model_dump() == {"track_id": "host", "fader_db": -3.34, "output_gain_db": -5.34}
    assert load_project(minimal_project).track_by_id("host").fader_db == -3.34

    HistoryService(ws).undo()
    assert ws.project.track_by_id("host").fader_db == 0.0


@pytest.mark.parametrize("bad", [12.01, -60.5, float("nan"), float("inf")])
def test_set_track_volume_rejects_values_outside_the_range(minimal_project, bad) -> None:
    ws = _two_tracks(minimal_project)
    with pytest.raises(ValueError, match="between -60 and 12 dB"):
        EpisodeService(ws).set_track_volume("host", bad)


def test_several_tracks_are_muted_in_one_undo_step(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)

    def muted() -> list[bool]:
        return [t.muted for t in load_project(minimal_project).tracks]

    with pytest.raises(ValueError, match="nobody"):
        EpisodeService(ws).set_track_mute("guest", True, ["nobody"])
    assert not any(muted())
    submit_host_command_result(
        minimal_project,
        "SetTrackMute",
        {"track_id": "guest", "muted": True, "track_ids": ["host"]},
    )
    assert all(muted())
    HistoryService(ProjectWorkspace.open(minimal_project)).undo()
    assert not any(muted())


def test_set_track_mute_saves_and_undoes(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    assert EpisodeService(ws).set_track_mute("guest", True).model_dump() == {
        "track_id": "guest",
        "muted": True,
    }
    assert load_project(minimal_project).track_by_id("guest").muted is True
    HistoryService(ws).undo()
    assert ws.project.track_by_id("guest").muted is False


def test_unknown_tracks_are_rejected(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    with pytest.raises(ValueError, match="unknown track"):
        EpisodeService(ws).set_track_volume("nobody", 0.0)
    with pytest.raises(ValueError, match="unknown track"):
        EpisodeService(ws).set_track_mute("nobody", True)


def test_balance_never_touches_the_fader(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    ws.project.track_by_id("host").fader_db = -4.0
    eng = MagicMock()
    eng.measure_loudness_blocks.return_value = [(0.1 * i, -26.0) for i in range(1, 60)]
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
    host = ws.project.track_by_id("host")
    assert host.gain_db == 6.0
    assert host.fader_db == -4.0
    assert host.balance_basis is not None
    assert host.balance_basis.measured_lufs == -26.0
    assert (
        render_status_report(ws.project, defaults=load_defaults())["tracks"]["host"][
            "balance_stale"
        ]
        is False
    )


def test_balance_basis_tracks_measured_inputs_only(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    initial = balance_basis_digest(ws.project, "host")
    host.gain_db = 4.0
    host.fader_db = -3.0
    host.muted = True
    ws.project.automation_envelopes.append(AutomationEnvelope(track_id="host"))
    assert balance_basis_digest(ws.project, "host") == initial
    media_path = ws.project.workspace_path() / "raw" / "host.wav"
    media_path.write_bytes(media_path.read_bytes() + b"revision")
    assert balance_basis_digest(ws.project, "host") != initial
    initial = balance_basis_digest(ws.project, "host")
    ws.project.processing_chains.append(
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="highpass")])
    )
    assert balance_basis_digest(ws.project, "host") != initial


def test_balance_basis_changes_when_kept_source_speech_changes(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="first", start=1.0, end=1.5),
                TranscriptWord(text="second", start=3.0, end=3.5),
            ],
        )
    ]
    ws.project.timeline.clips = [
        Clip(id="first", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(id="second", track_id="host", source_start=3.0, source_end=4.0, timeline_start=3.0),
    ]
    initial = balance_basis_digest(ws.project, "host")
    ws.project.timeline.clips[1].timeline_start = 8.0
    ws.project.transcripts[0].words[0].text = "rewritten"
    assert balance_basis_digest(ws.project, "host") == initial
    ws.project.timeline.clips[1].source_end = 3.25
    assert balance_basis_digest(ws.project, "host") != initial


def test_balance_stale_status_does_not_invalidate_render_or_mix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    eng = MagicMock()
    eng.measure_loudness_blocks.return_value = [(0.1 * i, -26.0) for i in range(1, 60)]
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
    _fake_premix(ws)
    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    host = ws.project.track_by_id("host")
    host.balance_basis.measured_lufs = -25.0
    report = render_status_report(ws.project, defaults=load_defaults())
    assert report["tracks"]["host"]["balance_stale"] is False
    assert report["tracks"]["host"]["balance_measured_lufs"] == -25.0
    assert report["needs_rerender"] is False


def test_effect_change_marks_balance_stale_until_rebalanced(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    eng = MagicMock()
    eng.measure_loudness_blocks.return_value = [(0.1 * i, -26.0) for i in range(1, 60)]
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
        assert (
            render_status_report(ws.project, defaults=load_defaults())["tracks"]["host"][
                "balance_stale"
            ]
            is False
        )
        ws.project.processing_chains.append(
            ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="highpass")])
        )
        assert (
            render_status_report(ws.project, defaults=load_defaults())["tracks"]["host"][
                "balance_stale"
            ]
            is True
        )
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
    assert (
        render_status_report(ws.project, defaults=load_defaults())["tracks"]["host"][
            "balance_stale"
        ]
        is False
    )


def test_unmeasured_balance_leaves_prior_basis_and_gain(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    host.gain_db = 3.0
    from podcast_mcp.models.edit_inverses import BalanceBasis

    previous_basis = BalanceBasis(digest="previous", measured_lufs=-19.0, speech_gated=True)
    host.balance_basis = previous_basis
    eng = MagicMock()
    eng.measure_loudness_blocks.return_value = []
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
    assert host.gain_db == 3.0
    assert host.balance_basis == previous_basis
    assert (
        render_status_report(ws.project, defaults=load_defaults())["tracks"]["host"][
            "balance_stale"
        ]
        is True
    )


def test_cancelled_balance_keeps_gain_and_provenance(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    from podcast_mcp.models.edit_inverses import BalanceBasis

    previous_basis = BalanceBasis(digest="previous", measured_lufs=-19.0, speech_gated=True)
    host.gain_db = 3.0
    host.balance_basis = previous_basis
    eng = MagicMock()
    eng.measure_loudness_blocks.side_effect = [
        [(0.1 * i, -26.0) for i in range(1, 60)],
        RuntimeError("cancelled"),
    ]
    with (
        patch.object(steps, "ffmpeg", return_value=eng),
        pytest.raises(RuntimeError, match="cancelled"),
    ):
        steps.balance_tracks(ws.project, {"balance": {"dialogue_lufs": -20.0}})
    assert host.gain_db == 3.0
    assert host.balance_basis == previous_basis


def test_a_peak_ceiling_change_stales_the_premix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    write_premix_hash(
        ws.project,
        mix_gains(ws.project),
        peak_ceiling_db=-1.0,
        trim_db=0.0,
        defaults=load_defaults(),
    )
    same = {"mix": {"premix_peak_ceiling_db": -1.0}}
    lower = {"mix": {"premix_peak_ceiling_db": -3.0}}
    assert premix_stale_vs_mix(ws.project, same) is False
    assert premix_stale_vs_mix(ws.project, lower) is True
    assert premix_is_stale(ws.project, lower) is True


def test_revision_two_premix_requires_a_remix_without_changing_stems(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    stem_hashes = {
        track.id: track_render_hash(ws.project, track.id, defaults=load_defaults())
        for track in ws.project.tracks
    }
    with monkeypatch.context() as old_mix:
        old_mix.setattr(play_audit, "MIX_SEMANTICS_REV", 2)
        write_premix_hash(
            ws.project,
            mix_gains(ws.project),
            peak_ceiling_db=-1.0,
            trim_db=0.0,
            defaults=load_defaults(),
        )
    assert (
        render_status_report(ws.project, defaults=load_defaults())["premix"]["stale_vs_mix"] is True
    )
    write_premix_hash(
        ws.project,
        mix_gains(ws.project),
        peak_ceiling_db=-1.0,
        trim_db=0.0,
        defaults=load_defaults(),
    )
    assert (
        render_status_report(ws.project, defaults=load_defaults())["premix"]["stale_vs_mix"]
        is False
    )
    assert {
        track.id: track_render_hash(ws.project, track.id, defaults=load_defaults())
        for track in ws.project.tracks
    } == (stem_hashes)


def test_the_premix_is_judged_by_the_requests_effective_ceiling(
    minimal_project: Path,
) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    write_premix_hash(
        ws.project,
        mix_gains(ws.project),
        peak_ceiling_db=-3.0,
        trim_db=0.0,
        defaults=load_defaults(),
    )
    assert read_premix_ceiling_db(ws.project) == -3.0
    assert read_premix_hash(ws.project) == mix_render_hash(
        mix_gains(ws.project), -3.0, defaults=load_defaults()
    )
    # A per-project override lives in the working set, so the effective config carries it.
    override = {"mix": {"premix_peak_ceiling_db": -3.0}}
    assert premix_stale_vs_mix(ws.project, defaults=override) is False
    assert premix_is_stale(ws.project, defaults=override) is False
    assert render_status_report(ws.project, defaults=override)["premix"]["stale_vs_mix"] is False
    # A config with another ceiling reads the premix as stale.
    assert premix_stale_vs_mix(ws.project, {"mix": {"premix_peak_ceiling_db": -1.0}}) is True
    # A saved volume change still stales it.
    ws.project.track_by_id("host").fader_db = -2.0
    assert premix_stale_vs_mix(ws.project, defaults=override) is True


def test_a_premix_hash_without_a_ceiling_reads_the_default(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    premix_hash_path(ws.project).write_text(
        mix_render_hash(mix_gains(ws.project), -1.0, defaults=load_defaults()) + "\n",
        encoding="utf-8",
    )
    assert read_premix_ceiling_db(ws.project) is None
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False


def test_the_mix_applies_output_gain_skips_muted_and_hashes_the_mix(
    minimal_project: Path,
) -> None:
    ws = _two_tracks(minimal_project)
    project = ws.project
    project.track_by_id("host").fader_db = -3.0
    project.track_by_id("guest").muted = True
    rendered = _fake_rendered_stems(project)
    eng = _mixing_engine()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(project, load_defaults())
    eng.mix_peak_db.assert_called_once_with([(Path(rendered["host"]), -5.0)], -1.0)
    (inputs, _out), _kw = eng.mix_tracks.call_args
    assert _kw == {"trim_db": -2.5}
    assert inputs == [(Path(rendered["host"]), -5.0)]
    assert premix_path(project).read_bytes() == _mix_wav(b"MIX!")
    assert read_premix_hash(project) == mix_render_hash(
        {"host": -5.0}, -1.0, defaults=load_defaults()
    )
    assert read_premix_trim_db(project) == -2.5
    assert premix_stale_vs_mix(project, defaults=load_defaults()) is False


def test_a_failed_mix_leaves_the_old_premix_whole(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    write_premix_hash(ws.project, {"old": 0.0}, trim_db=0.0, defaults=load_defaults())
    _fake_rendered_stems(ws.project)
    eng = MagicMock()
    eng.mix_peak_db.return_value = None
    eng.mix_tracks.side_effect = RuntimeError("ffmpeg died")
    with patch.object(steps, "ffmpeg", return_value=eng), pytest.raises(RuntimeError):
        steps.mix_with_music(ws.project, load_defaults())
    assert premix_path(ws.project).read_bytes() == _mix_wav()
    assert read_premix_hash(ws.project) == mix_render_hash({"old": 0.0}, defaults=load_defaults())


def test_a_mix_drops_the_premix_hash_before_swapping_the_premix(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        assert premix_hash_path(ws.project).is_file()
        real_replace = atomic_render.os.replace
        hash_at_swap: list[bool] = []

        def spy(src, dst):
            if Path(dst) == premix_path(ws.project):
                hash_at_swap.append(premix_hash_path(ws.project).exists())
            real_replace(src, dst)

        monkeypatch.setattr(atomic_render.os, "replace", spy)
        ws.project.tracks[0].fader_db = -3.0
        steps.mix_with_music(ws.project, defaults)
    assert hash_at_swap == [False]
    assert premix_hash_path(ws.project).is_file()
    assert list(ws.project.artifacts_dir().glob("*.partial.wav")) == []


@pytest.mark.parametrize(
    ("muted", "has_stems", "message"),
    [(True, True, "every track is muted"), (False, False, "no tracks to mix")],
)
def test_an_empty_mix_says_why(
    minimal_project: Path, muted: bool, has_stems: bool, message: str
) -> None:
    ws = _two_tracks(minimal_project)
    for track in ws.project.tracks:
        track.muted = muted
    if has_stems:
        _fake_rendered_stems(ws.project)
    else:
        for track in ws.project.tracks:
            track.media = None
        (ws.project.artifacts_dir()).mkdir(parents=True, exist_ok=True)
        (ws.project.artifacts_dir() / "track_outputs.json").write_text("{}")
    eng = _mixing_engine()
    with (
        patch.object(steps, "ffmpeg", return_value=eng),
        pytest.raises(ValueError, match=message),
    ):
        steps.mix_with_music(ws.project, load_defaults())
    eng.mix_tracks.assert_not_called()
    assert read_premix_hash(ws.project) is None


def test_volume_and_mute_stale_the_premix_but_no_stem(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False
    stem_hashes = {
        t.id: track_render_hash(ws.project, t.id, defaults=load_defaults())
        for t in ws.project.tracks
    }
    fingerprint = audio_state_fingerprint(ws.project, defaults=load_defaults())

    def unchanged() -> bool:
        hashes = {
            t.id: track_render_hash(ws.project, t.id, defaults=load_defaults())
            for t in ws.project.tracks
        }
        return (
            hashes == stem_hashes
            and audio_state_fingerprint(ws.project, defaults=load_defaults()) == fingerprint
        )

    EpisodeService(ws).set_track_volume("host", -6.0)
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is True
    assert unchanged()
    report = render_status_report(ws.project, defaults=load_defaults())
    assert report["premix"]["stale_vs_mix"] is True
    assert report["needs_rerender"] is True

    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False
    EpisodeService(ws).set_track_mute("guest", True)
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is True
    # No stem, no reconciliation and no invalidation for a mix-only change.
    assert unchanged()
    assert ws.project.render.invalidations == []
    assert ws.project.reconciliation_stale is False


def test_render_status_keeps_reporting_a_muted_track(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    EpisodeService(ws).set_track_mute("guest", True)
    assert set(render_status_report(ws.project, defaults=load_defaults())["tracks"]) == {
        "host",
        "guest",
    }


def test_gui_track_view_carries_balance_status(minimal_project: Path) -> None:
    from podcast_mcp.engines.balance import balance_basis_digest
    from podcast_mcp.models.edit_inverses import BalanceBasis
    from podcast_mcp.services.document_sync.projection_assembler import build_track_views

    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    host.balance_basis = BalanceBasis(
        digest=balance_basis_digest(ws.project, "host") or "missing",
        measured_lufs=-23.5,
        speech_gated=False,
    )
    view = {track.id: track for track in build_track_views(ws)}["host"]
    assert view.balance_stale is False
    assert view.balance_ungated is True
    assert view.balance_measured_lufs == -23.5


def test_render_status_tool_returns_balance_status(minimal_project: Path) -> None:
    from podcast_mcp.engines.balance import balance_basis_digest
    from podcast_mcp.mcp.tools.timeline import render_status_tool
    from podcast_mcp.models.edit_inverses import BalanceBasis

    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    digest = balance_basis_digest(ws.project, "host")
    assert digest is not None
    host.balance_basis = BalanceBasis(digest=digest, measured_lufs=-22.0, speech_gated=True)
    save_project(ws.project, minimal_project)
    tracks = json.loads(render_status_tool(str(minimal_project)))["tracks"]
    assert tracks["host"]["balance_stale"] is False
    assert tracks["host"]["balance_measured_lufs"] == -22.0


def test_a_muted_stem_newer_than_the_premix_doesnt_stale_it(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    rendered = _fake_rendered_stems(ws.project)
    for path in rendered.values():
        Path(path).write_bytes(b"RIFF")
    _fake_premix(ws)
    later = premix_path(ws.project).stat().st_mtime + 10
    os.utime(rendered["guest"], (later, later))
    assert (
        render_status_report(ws.project, defaults=load_defaults())["premix"]["stale_vs_stems"]
        is True
    )
    assert premix_stale_vs_stems(ws.project) is True
    ws.project.track_by_id("guest").muted = True
    assert (
        render_status_report(ws.project, defaults=load_defaults())["premix"]["stale_vs_stems"]
        is False
    )
    assert premix_stale_vs_stems(ws.project) is False


def test_the_mix_hash_covers_only_what_the_mix_plays(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    ws.project.tracks.reverse()
    ws.project.tracks.append(Track(id="empty", label="Empty", fader_db=-6.0, muted=True))
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False
    # The same output gain from a different split is the same mix.
    host = ws.project.track_by_id("host")
    host.gain_db, host.fader_db = -1.0, -1.0
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False
    # A premix that left out a track with media is stale.
    write_premix_hash(ws.project, {"host": -2.0}, trim_db=0.0, defaults=load_defaults())
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is True


def test_undoing_a_volume_change_keeps_every_stem_fresh(minimal_project: Path) -> None:
    """Undoing a mix-only (fader_db) change stales only the premix, not the stems (#424)."""
    from podcast_mcp.engines.play_audit import stem_hash_path

    ws = _two_tracks(minimal_project)
    EpisodeService(ws).set_track_volume("host", -6.0)

    _fresh_stems(ws.project)
    _fake_premix(ws)
    write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=load_defaults())
    assert render_status_report(ws.project, defaults=load_defaults())["needs_rerender"] is False

    HistoryService(ws).undo()

    report = render_status_report(ws.project, defaults=load_defaults())
    assert all(t["stem_is_fresh"] for t in report["tracks"].values())
    assert report["premix"]["stale_vs_mix"] is True
    assert report["needs_rerender"] is True

    assert ws.project.reconciliation_stale is False
    assert ws.project.render.invalidations == []
    assert stem_hash_path(ws.project, "host").is_file()
    assert stem_hash_path(ws.project, "guest").is_file()


@pytest.mark.parametrize(
    ("change", "stale"),
    [({}, False), ({"fader_db": 1.5}, True), ({"muted": True}, True)],
)
def test_a_premix_from_before_the_hash_is_stale_once_the_mix_is_saved(
    minimal_project: Path, change: dict, stale: bool
) -> None:
    ws = _two_tracks(minimal_project)
    _fake_premix(ws)
    assert not premix_hash_path(ws.project).exists()
    for field, value in change.items():
        setattr(ws.project.track_by_id("guest"), field, value)
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is stale


def test_no_premix_is_never_stale_vs_mix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    EpisodeService(ws).set_track_volume("host", -1.0)
    assert premix_stale_vs_mix(ws.project, defaults=load_defaults()) is False


def test_the_audio_audit_hears_the_recording_not_the_mix(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    host = ws.project.track_by_id("host")
    caches = TrackRmsCacheSet(caches={"host": MagicMock(**{"rms_db.return_value": -30.0})})
    before = _rms_for_track_at_timeline(
        ws.project, "host", 0.0, 1.0, caches=caches, defaults=load_defaults()
    )
    host.fader_db, host.muted = -20.0, True
    after = _rms_for_track_at_timeline(
        ws.project, "host", 0.0, 1.0, caches=caches, defaults=load_defaults()
    )
    assert before == after == -32.0


def test_a_cut_ripples_a_muted_track_too(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    project = ws.project
    project.timeline.clips = [
        Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=10.0, timeline_start=0.0)
        for tid in ("host", "guest")
    ]
    project.track_by_id("guest").muted = True
    ripple_cut(project, 2.0, 5.0, use_inaudible_opt=False)
    ends = {
        tid: max(c.timeline_end for c in project.clips if c.track_id == tid)
        for tid in ("host", "guest")
    }
    assert ends == {"host": 7.0, "guest": 7.0}


def test_compose_adds_only_the_gain_a_tier_has_not_baked() -> None:
    track = Track(id="a", label="A", gain_db=-2.0, fader_db=-3.0)
    # Segment renders bake the staging gain; stems and raw audio don't.
    assert _compose_gain_db(track, "segment_render") == -3.0
    assert _compose_gain_db(track, "segment_cache") == -3.0
    assert _compose_gain_db(track, "stem") == -5.0
    assert _compose_gain_db(track, "raw") == -5.0
    assert _compose_gain_db(None, "stem") == 0.0


def test_the_gated_play_mix_plays_each_track_at_its_output_gain(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)  # host gain_db -2.0, guest 0.0
    ws.project.track_by_id("guest").fader_db = -3.0
    cache = ws.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True, exist_ok=True)
    # The host plays from a stem (nothing baked), the guest from a segment render (staging baked).
    audio = {"host": (cache / "host.wav", "stem"), "guest": (cache / "guest.wav", "segment_render")}
    for path, _tier in audio.values():
        path.write_bytes(b"RIFF")
    calls: list[dict[str, float]] = []

    def _render(stems, out, **kw):
        calls.append({path.stem: gain for path, gain in stems})
        out.write_bytes(b"RIFF")
        return out

    def _play() -> None:
        PlayService(ws).play(
            PlayRequest(source="premix", start_sec=0.0, end_sec=1.0, follow_transcript=True),
            dry_run=True,
            publish_audition=False,
        )

    with (
        patch.object(
            PlayService,
            "_follow_transcript_audio",
            side_effect=lambda tid, start, end, *, rerender: (*audio[tid], start, end),
        ),
        patch_play("word_intervals", return_value=[]),
        patch("podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks", side_effect=_render),
    ):
        _play()
        _play()  # an unchanged mix replays from play_cache
        ws.project.track_by_id("guest").fader_db = -6.0
        _play()  # a volume change is a new gated mix
    assert calls == [{"host": -2.0, "guest": -3.0}, {"host": -2.0, "guest": -6.0}]


def test_gated_single_and_compare_takes_play_at_output_gain(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    ws.project.track_by_id("guest").fader_db = -3.0
    cache = ws.project.artifacts_dir() / "play_cache"
    cache.mkdir(parents=True, exist_ok=True)
    audio = {"host": (cache / "host.wav", "stem"), "guest": (cache / "guest.wav", "segment_render")}
    for path, _tier in audio.values():
        path.write_bytes(b"RIFF")
    calls: list[tuple[tuple[tuple[str, float], ...], float | None]] = []

    def _mix(segs, out, *, peak_ceiling_db=None):
        calls.append((tuple((path.name, gain) for path, gain in segs), peak_ceiling_db))
        out.write_bytes(b"RIFF")
        return out

    def _play(**req) -> None:
        PlayService(ws).play(
            PlayRequest(start_sec=0.0, end_sec=1.0, follow_transcript=True, **req),
            dry_run=True,
            publish_audition=False,
        )

    with (
        patch.object(
            PlayService,
            "_follow_transcript_audio",
            side_effect=lambda tid, start, end, *, rerender: (*audio[tid], start, end),
        ),
        patch_play("word_intervals", return_value=[]),
        patch_play(
            "dialogue_tracks_for_play",
            return_value=["host", "guest"],
        ),
        patch("podcast_mcp.engines.ffmpeg.FFmpegEngine.mix_tracks", side_effect=_mix),
    ):
        _play(source="premix", compare=True)
        single_track_calls = [call[0][0] for call in calls if len(call[0]) == 1]
        assert sorted(single_track_calls) == [("guest.wav", -3.0), ("host.wav", -2.0)]
        calls.clear()
        ws.project.track_by_id("guest").fader_db = -6.0
        _play(source="processed:guest")
        assert calls == [((("guest.wav", -6.0),), -1.0)]


def test_document_commands_apply_and_send_a_mix_delta(minimal_project: Path) -> None:
    _two_tracks(minimal_project)
    svc = DocumentSyncService.open(minimal_project)
    fader = svc.submit(
        DocumentCommand(
            type="SetTrackFader",
            payload={"track_id": "host", "fader_db": -4.5},
            client_id="c1",
            role="viewer",
            client_seq=1,
        ),
        actor=HOST_PERSON,
    )
    assert fader["ok"]
    assert fader["snapshot"]["delta"]["projection"] == "mix"
    patch_body = svc.document_snapshot(projection="mix")["patch"]
    assert set(patch_body) == {"tracks", "render_status"}
    host = next(t for t in patch_body["tracks"] if t["id"] == "host")
    assert host["fader_db"] == -4.5

    mute = svc.submit(
        DocumentCommand(
            type="SetTrackMute",
            payload={"track_id": "guest", "muted": True},
            client_id="c1",
            role="viewer",
            client_seq=2,
        ),
        actor=HOST_PERSON,
    )
    assert mute["ok"]
    guest = next(
        t for t in svc.document_snapshot(projection="mix")["patch"]["tracks"] if t["id"] == "guest"
    )
    assert guest["muted"] is True
    assert projection_for_command("SetTrackFader") is ViewProjection.MIX
    assert projection_for_command("SetTrackMute") is ViewProjection.MIX


@pytest.mark.parametrize("command", ["SetTrackFader", "SetTrackMute"])
def test_only_the_host_and_editors_may_change_the_mix(command: str) -> None:
    authorize_document_command(capabilities_for_role("editor"), command)
    for caps in (["suggest"], ["view"], ["comment"], []):
        with pytest.raises(PermissionError):
            authorize_document_command(caps, command)


def test_mcp_tools_set_volume_and_mute(minimal_project: Path) -> None:
    _two_tracks(minimal_project)
    out = track_set_volume_tool(str(minimal_project), "host", -2.0)
    assert out["fader_db"] == -2.0
    assert track_set_mute_tool(str(minimal_project), "host", True)["muted"] is True
    host = load_project(minimal_project).track_by_id("host")
    assert (host.fader_db, host.muted) == (-2.0, True)


def test_cli_sets_volume_and_mute(minimal_project: Path) -> None:
    _two_tracks(minimal_project)
    runner = CliRunner()
    volume = runner.invoke(
        app,
        [
            "episode",
            "set-track-volume",
            "--project",
            str(minimal_project),
            "--id",
            "host",
            "--db",
            "-7",
        ],
    )
    assert volume.exit_code == 0, volume.output
    assert json.loads(volume.output)["fader_db"] == -7.0
    muted = runner.invoke(
        app,
        ["episode", "set-track-mute", "--project", str(minimal_project), "--id", "host", "--muted"],
    )
    assert muted.exit_code == 0, muted.output
    assert load_project(minimal_project).track_by_id("host").muted is True


def test_history_titles_name_volume_and_mute() -> None:
    fader = format_history_group_title(
        kind="mutation",
        operation="set_track_volume",
        params={"track_id": "host", "fader_db": -3.0},
    )
    assert fader.startswith("set track volume")
    assert "-3.0 dB" in fader
    mute = format_history_group_title(
        kind="mutation",
        operation="set_track_mute",
        params={"track_id": "host", "muted": False},
    )
    assert "unmuted" in mute


def test_premix_is_stale_checks_each_mixed_stem_once(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, load_defaults())
    with patch(
        "podcast_mcp.engines.play_audit.stem_is_fresh", wraps=play_audit.stem_is_fresh
    ) as fresh:
        assert premix_is_stale(ws.project, defaults=load_defaults()) is False
    assert fresh.call_count == 2


def test_a_stem_vanishing_mid_check_is_unknown_not_an_error(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    with patch.object(steps, "ffmpeg", return_value=_mastering_engine()):
        steps.mix_with_music(ws.project, load_defaults())
    real_stat = Path.stat

    def racing_stat(self: Path, *args, **kwargs):
        if self.name == "guest.wav":
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    with patch.object(Path, "stat", racing_stat):
        assert premix_stale_vs_stems(ws.project) is False
        assert premix_is_stale(ws.project, defaults=load_defaults()) is False


def test_a_premix_swapped_mid_master_leaves_the_master_stale(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()

    def master_then_refresh(src, dst, **_kw):
        shutil.copyfile(src, dst)
        # A concurrent Refresh swaps the premix while loudnorm runs.
        premix = premix_path(ws.project)
        st = premix.stat()
        os.utime(premix, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        return MasterResult(Path(dst), LoudnormPlan(two_pass=False), None, "dynamic", None)

    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        eng.master_loudness.side_effect = master_then_refresh
        steps.master_loudness(ws.project, defaults)
    assert mastered_path(ws.project).is_file()
    assert read_mastered_hash(ws.project) is None
    assert mastered_is_fresh(ws.project) is False


def test_a_failed_master_keeps_the_last_master_and_drops_its_qc(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    art = ws.project.artifacts_dir()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
        before = mastered_path(ws.project).read_bytes()
        assert (art / "master_qc.json").is_file()

        def half_written(src, dst, **_kw):
            Path(dst).write_bytes(b"half")
            raise RuntimeError("ffmpeg died")

        eng.master_loudness.side_effect = half_written
        with pytest.raises(RuntimeError):
            steps.master_loudness(ws.project, _retargeted(defaults))
    assert mastered_path(ws.project).read_bytes() == before
    assert not (art / "master_qc.json").exists()
    assert list(art.glob("*.partial.wav")) == []
    assert read_mastered_hash(ws.project) is None


def test_master_after_a_fresh_mix_does_not_mix_again(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        with (
            patch.object(steps, "assemble_timeline") as assemble,
            patch.object(steps, "mix_with_music") as mix,
        ):
            steps.master_loudness(ws.project, defaults)
    assert not assemble.called
    assert not mix.called
    assert eng.mix_tracks.call_count == 1


def test_exporting_an_unchanged_project_checks_the_premix_once(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
    with patch(
        "podcast_mcp.engines.play_audit.premix_is_stale", wraps=play_audit.premix_is_stale
    ) as check:
        _export(ws, eng)
    assert check.call_count == 1
    assert eng.master_loudness.call_count == 1


def test_a_premix_that_stays_stale_after_a_rebuild_warns(
    minimal_project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        with (
            patch.object(steps, "assemble_timeline"),
            patch(
                "podcast_mcp.engines.play_audit.stem_is_fresh",
                side_effect=lambda _p, tid, **_kw: tid != "guest",
            ),
            caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"),
        ):
            steps.ensure_current_premix(ws.project, defaults)
    assert "stems that stay stale: guest" in caplog.text


def test_render_lock_is_reentrant_and_serializes_threads(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    held, release, order = threading.Event(), threading.Event(), []
    errors: list[BaseException] = []

    def holder() -> None:
        with render_lock(ws.project), render_lock(ws.project):
            held.set()
            assert release.wait(5)

    def waiter() -> None:
        with render_lock(ws.project):
            order.append("b")

    def run(fn) -> None:
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)

    with render_contention_signal(ws.project.workspace_path()) as contended:
        a = threading.Thread(target=run, args=(holder,))
        a.start()
        b = None
        try:
            assert held.wait(5)
            b = threading.Thread(target=run, args=(waiter,))
            b.start()
            assert contended.wait(5)
            assert order == []
        finally:
            release.set()
            a.join(10)
            if b is not None:
                b.join(10)
            if errors:
                raise errors[0]
    assert not a.is_alive()
    assert b is None or not b.is_alive()
    assert order == ["b"]
    assert render_lock_path(ws.project).is_file()


def test_export_and_render_preview_serialize_their_mix(minimal_project):
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    ws.save()
    eng = _mastering_engine()
    original = eng.mix_tracks.side_effect
    counter = threading.Lock()
    state = {"active": 0, "max": 0}
    in_mix, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def slow_mix(inputs, out, **kw):
        with counter:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            first = not in_mix.is_set()
        if first:
            in_mix.set()
            assert release.wait(5)
        try:
            return original(inputs, out, **kw)
        finally:
            with counter:
                state["active"] -= 1

    eng.mix_tracks.side_effect = slow_mix

    def run(fn) -> None:
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)

    with (
        patch.object(steps, "ffmpeg", return_value=eng),
        patch("podcast_mcp.services.pipeline.service.ffmpeg", return_value=eng),
        patch("podcast_mcp.export.episode.export_episode_deliverables", return_value=[]),
        patch.object(steps, "schedule_stem_waveforms"),
        patch("podcast_mcp.services.pipeline.preview.maybe_auto_reconcile", return_value={}),
        render_contention_signal(ws.project.workspace_path()) as contended,
    ):
        te = threading.Thread(
            target=run,
            args=(
                lambda: PipelineService(ProjectWorkspace.open(minimal_project)).export_audio(
                    [{"ext": "mp3"}]
                ),
            ),
        )
        te.start()
        tr = None
        try:
            assert in_mix.wait(5)
            tr = threading.Thread(
                target=run,
                args=(
                    lambda: PipelineService(
                        ProjectWorkspace.open(minimal_project)
                    ).render_preview(),
                ),
            )
            tr.start()
            assert contended.wait(5)
            assert eng.mix_tracks.call_count == 1
        finally:
            release.set()
            te.join(10)
            if tr is not None:
                tr.join(10)
            if errors:
                raise errors[0]
    assert not te.is_alive()
    assert tr is None or not tr.is_alive()
    assert errors == []
    assert state["max"] == 1
    assert eng.mix_tracks.call_count == 1
    assert eng.master_loudness.call_count == 1


def test_master_qc_records_normalization_type(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        summary = steps.master_loudness(ws.project, defaults)
    qc = json.loads((ws.project.artifacts_dir() / "master_qc.json").read_text(encoding="utf-8"))
    assert qc["plan"] == "loudnorm"
    assert qc["normalization_type"] == "dynamic"
    assert qc["premix_input"] is None
    assert qc["limiter"] is None
    assert summary is not None


def _stamps(ws: ProjectWorkspace) -> dict[str, tuple[int, bytes]]:
    art = ws.project.artifacts_dir()
    names = ["premix.wav", "premix.hash", "mastered.wav", "mastered.hash", "master_qc.json"]
    return {n: ((art / n).stat().st_mtime_ns, (art / n).read_bytes()) for n in names}


def _mixed_and_mastered(minimal_project: Path) -> tuple[ProjectWorkspace, MagicMock, dict]:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mastering_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        steps.master_loudness(ws.project, defaults)
    return ws, eng, defaults


def test_an_unchanged_project_reuses_the_mix_and_the_master_in_the_pipeline(
    minimal_project: Path,
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    before = _stamps(ws)
    with patch.object(steps, "ffmpeg", return_value=eng):
        mixed = steps.mix_with_music(ws.project, defaults)
        mastered = steps.master_loudness(ws.project, defaults)
    assert mixed.startswith("reused premix.wav")
    assert mastered.startswith("reused mastered.wav")
    assert (eng.mix_tracks.call_count, eng.master_loudness.call_count) == (1, 1)
    assert _stamps(ws) == before


Change = Callable[[ProjectWorkspace, dict[str, Any]], dict[str, Any]]


def _fader(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    ws.project.tracks[0].fader_db = -3.0
    return defaults


def _mute(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    ws.project.tracks[0].muted = True
    return defaults


def _ceiling(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    return {**defaults, "mix": {**defaults["mix"], "premix_peak_ceiling_db": -2.5}}


def _stem_mtime(ws: ProjectWorkspace, offset_ns: int) -> None:
    premix_ns = premix_path(ws.project).stat().st_mtime_ns
    stem = stem_path(ws.project, ws.project.tracks[0].id)
    os.utime(stem, ns=(premix_ns, premix_ns + offset_ns))


def _newer_stem(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    _stem_mtime(ws, 10**9)
    return defaults


def _same_tick_stem(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    _stem_mtime(ws, 0)
    return defaults


def _stale_stem(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    ws.project.tracks[0].gain_db += 2.0
    return defaults


def _missing_stem(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    stem_path(ws.project, ws.project.tracks[0].id).unlink()
    return defaults


def _no_premix_hash(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    premix_hash_path(ws.project).unlink()
    return defaults


def _no_trim_line(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    path = premix_hash_path(ws.project)
    path.write_text("\n".join(path.read_text().splitlines()[:2]) + "\n", encoding="utf-8")
    return defaults


def _no_premix(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    premix_path(ws.project).unlink()
    return defaults


@pytest.mark.parametrize(
    "change",
    [
        _fader,
        _mute,
        _ceiling,
        _newer_stem,
        _same_tick_stem,
        _stale_stem,
        _missing_stem,
        _no_premix_hash,
        _no_trim_line,
        _no_premix,
    ],
)
def test_each_input_of_the_mix_makes_the_pipeline_mix_again(
    minimal_project: Path, change: Change
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    defaults = change(ws, defaults)
    with patch.object(steps, "ffmpeg", return_value=eng):
        summary = steps.mix_with_music(ws.project, defaults)
    assert not summary.startswith("reused")
    assert eng.mix_tracks.call_count == 2


@pytest.mark.parametrize("role", [TrackRole.MUSIC, TrackRole.INTRO, TrackRole.OUTRO])
def test_a_project_with_a_music_track_always_mixes(minimal_project: Path, role: TrackRole) -> None:
    ws, _eng, defaults = _mixed_and_mastered(minimal_project)
    rendered = json.loads((ws.project.artifacts_dir() / "track_outputs.json").read_text())
    ws.project.tracks[0].role = role
    with patch.object(play_audit, "premix_is_stale", return_value=False):
        assert steps._reusable_premix_summary(ws.project, defaults, rendered) is None


def _touch_premix(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    premix = premix_path(ws.project)
    stat = premix.stat()
    os.utime(premix, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    return defaults


def _no_master_qc(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    (ws.project.artifacts_dir() / "master_qc.json").unlink()
    return defaults


def _no_master_hash(ws: ProjectWorkspace, defaults: dict[str, Any]) -> dict[str, Any]:
    (ws.project.artifacts_dir() / "mastered.hash").unlink()
    return defaults


@pytest.mark.parametrize(
    "key,value", [("integrated_lufs", -19.0), ("true_peak_db", -3.0), ("lra", 7.0)]
)
def test_each_master_target_makes_the_pipeline_master_again(
    minimal_project: Path, key: str, value: float
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    retargeted = {**defaults, "master": {**defaults["master"], key: value}}
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.master_loudness(ws.project, retargeted)
    assert eng.master_loudness.call_count == 2


@pytest.mark.parametrize("change", [_touch_premix, _no_master_qc, _no_master_hash])
def test_each_input_of_the_master_makes_the_pipeline_master_again(
    minimal_project: Path, change: Change
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    defaults = change(ws, defaults)
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.master_loudness(ws.project, defaults)
    assert eng.master_loudness.call_count == 2


def test_a_master_step_that_rebuilt_the_premix_masters_it(minimal_project: Path) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    premix_path(ws.project).unlink()
    with patch.object(steps, "ffmpeg", return_value=eng):
        summary = steps.master_loudness(ws.project, defaults)
    assert not summary.startswith("reused")
    assert eng.master_loudness.call_count == 2


def test_a_mastering_revision_bump_masters_again(minimal_project: Path) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    with (
        patch.object(play_audit, "MASTER_SEMANTICS_REV", play_audit.MASTER_SEMANTICS_REV + 1),
        patch.object(steps, "ffmpeg", return_value=eng),
    ):
        steps.master_loudness(ws.project, defaults)
    assert eng.master_loudness.call_count == 2


def test_a_master_step_after_a_stale_premix_masters_the_rebuilt_mix(minimal_project: Path) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    ws.project.tracks[0].fader_db = -3.0
    with patch.object(steps, "ffmpeg", return_value=eng):
        summary = steps.master_loudness(ws.project, defaults)
    assert not summary.startswith("reused")
    assert eng.mix_tracks.call_count == 2
    assert mastered_is_fresh(ws.project) is True


def test_a_qc_tolerance_change_re_judges_a_reused_master(minimal_project: Path) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    qc_path = ws.project.artifacts_dir() / "master_qc.json"
    qc = json.loads(qc_path.read_text())
    qc.update(measured={"integrated_lufs": -17.2, "true_peak_db": -3.0}, issues=[])
    qc_path.write_text(json.dumps(qc))
    strict = {**defaults, "master": {**defaults["master"], "qc_lufs_tolerance_lu": 0.1}}
    with patch.object(steps, "ffmpeg", return_value=eng):
        summary = steps.master_loudness(ws.project, strict)
    assert summary.startswith("reused mastered.wav: \u221217.2 LUFS")
    assert eng.master_loudness.call_count == 1
    assert json.loads(qc_path.read_text())["within_tolerance"] is False


@pytest.mark.parametrize("damage", ["zero", "header", "nonempty", "partial", "signature"])
@pytest.mark.parametrize("operation", ["mix", "master", "direct-master", "export"])
def test_damaged_cached_wavs_are_rebuilt(
    minimal_project: Path, damage: str, operation: str
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    target = (
        premix_path(ws.project)
        if operation in ("mix", "direct-master")
        else mastered_path(ws.project)
    )
    expected = target.read_bytes()
    corrupt = {
        "zero": b"",
        "header": expected[:44],
        "nonempty": expected[:46],
        "partial": expected[:-1],
        "signature": b"NOPE" + expected[4:],
    }[damage]
    target.write_bytes(corrupt)
    with patch.object(steps, "ffmpeg", return_value=eng):
        if operation == "mix":
            summary = steps.mix_with_music(ws.project, defaults)
        elif operation == "export":
            _export(ws, eng)
            summary = "exported"
        else:
            summary = steps.master_loudness(ws.project, defaults)
    assert target.read_bytes() == expected
    assert not summary.startswith("reused")
    assert (
        mastered_is_fresh(ws.project)
        if operation != "mix"
        else not premix_is_stale(ws.project, defaults)
    )


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"measured": "bad"},
        {"measured": {"integrated_lufs": "x"}},
        {"measured": {"true_peak_db": True}},
        {"measured": {"integrated_lufs": float("nan")}},
        {"measured": {"true_peak_db": float("inf")}},
        b"\xff",
    ],
)
@pytest.mark.parametrize("operation", ["direct", "export"])
def test_invalid_master_qc_is_regenerated(
    minimal_project: Path, payload: dict[str, Any] | bytes, operation: str
) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    path = ws.project.artifacts_dir() / "master_qc.json"
    expected = json.loads(path.read_text())
    before = _stamps(ws)
    if isinstance(payload, bytes):
        path.write_bytes(payload)
    else:
        path.write_text(json.dumps(payload))
    with patch.object(steps, "ffmpeg", return_value=eng):
        if operation == "direct":
            steps.master_loudness(ws.project, defaults)
        else:
            _export(ws, eng)
    assert json.loads(path.read_text()) == expected
    assert eng.master_loudness.call_count == 2
    assert _stamps(ws)["premix.wav"] == before["premix.wav"]
    assert mastered_path(ws.project).read_bytes() == before["mastered.wav"][1]


def test_valid_unmeasured_master_qc_reuses_audio_and_metadata(minimal_project: Path) -> None:
    ws, eng, defaults = _mixed_and_mastered(minimal_project)
    path = ws.project.artifacts_dir() / "master_qc.json"
    assert json.loads(path.read_text())["measured"] is None
    before = _stamps(ws)
    with patch.object(steps, "ffmpeg", return_value=eng):
        summary = steps.master_loudness(ws.project, defaults)
        _export(ws, eng)
    assert summary == "reused mastered.wav (loudness unmeasured)"
    assert eng.master_loudness.call_count == 1
    assert _stamps(ws) == before


def test_an_unmeasured_peak_premix_is_not_reused(minimal_project: Path) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mixing_engine()
    eng.mix_peak_db.return_value = None
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        assert read_premix_trim_db(ws.project) is None
        eng.mix_peak_db.return_value = 1.5
        summary = steps.mix_with_music(ws.project, defaults)
    assert not summary.startswith("reused")
    assert eng.mix_tracks.call_count == 2
    assert read_premix_trim_db(ws.project) == -2.5


def test_a_revision_three_premix_with_zero_trim_is_mixed_again(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _two_tracks(minimal_project)
    _fresh_stems(ws.project)
    eng = _mixing_engine()
    defaults = load_defaults()
    with patch.object(steps, "ffmpeg", return_value=eng):
        steps.mix_with_music(ws.project, defaults)
        with monkeypatch.context() as old_mix:
            old_mix.setattr(play_audit, "MIX_SEMANTICS_REV", 3)
            write_premix_hash(ws.project, mix_gains(ws.project), trim_db=0.0, defaults=defaults)
        summary = steps.mix_with_music(ws.project, defaults)
    assert not summary.startswith("reused")
    assert eng.mix_tracks.call_count == 2
    assert read_premix_trim_db(ws.project) == -2.5


def test_a_held_mute_names_every_track() -> None:
    label = COMMANDS["SetTrackMute"].describe
    several = label({"track_id": "host", "muted": True, "track_ids": ["guest", "host"]})
    assert several.text == "Mute tracks host, guest in the mix"
    assert several.track_ids == ("host", "guest")
    assert label({"track_id": "host", "muted": False}).text == "Unmute track host in the mix"
