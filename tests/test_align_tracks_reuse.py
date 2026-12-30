"""``align_tracks`` reuses a run whose inputs it would see again, and only then (#2890)."""

from __future__ import annotations

import errno
import json
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_acoustic, align_reuse
from podcast_mcp.edits import conversation_align as _ca
from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.models import (
    SourceRecording,
    SpeakerIngestAlignment,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline.service import PipelineService
from sign_off_helpers import keep

# Seconds cut off the end of each lane's file, so the scorer runs instead of the hold.
TAIL_SEC = {"caleb": 0, "audra": 5, "lana": 9}


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


class _Calls:
    def __init__(self) -> None:
        self.plan = 0
        self.acoustic = 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    counted = _Calls()
    plan, acoustic = _ca.plan_conversation_alignment, align_acoustic.acoustic_clip_offset

    def count_plan(*args: Any, **kwargs: Any) -> Any:
        counted.plan += 1
        return plan(*args, **kwargs)

    def count_acoustic(*args: Any, **kwargs: Any) -> Any:
        counted.acoustic += 1
        return acoustic(*args, **kwargs)

    monkeypatch.setattr(_ca, "plan_conversation_alignment", count_plan)
    monkeypatch.setattr(align_acoustic, "acoustic_clip_offset", count_acoustic)
    return counted


def _phrases(offset: float) -> list[TranscriptWord]:
    """Eight distinct three-word phrases, so bleed matches and asks for acoustic confirmation."""
    return [
        TranscriptWord(
            text=f"{word}{k}",
            start=round(offset + 20.0 * k + 0.4 * j, 3),
            end=round(offset + 20.0 * k + 0.4 * j + 0.35, 3),
            confidence=0.9,
        )
        for k in range(8)
        for j, word in enumerate(("alpha", "beta", "gamma"))
    ]


def _workspace(tmp_path: Path, audio: dict[str, Any]) -> ProjectWorkspace:
    audio = {k: v[: v.size - TAIL_SEC[k] * bh.RATE] for k, v in audio.items()}
    ws = bh.workspace(tmp_path, audio)
    for track in ws.project.tracks:
        assert track.media is not None
        track.media.duration_sec = audio[track.id].size / bh.RATE
    for clip in ws.project.clips:
        clip.source_end = audio[clip.track_id].size / bh.RATE
    ws.save()
    return ws


def _steady(tmp_path: Path) -> ProjectWorkspace:
    """Audra bleeds onto Caleb's mic in time: the aligner keeps every lane where it is."""
    ws = _workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}))
    ws.project.transcripts.append(Transcript(track_id="caleb", words=_phrases(10.0)))
    ws.project.transcripts.append(Transcript(track_id="audra", words=_phrases(10.0)))
    ws.save()
    return ws


def _lagged(tmp_path: Path) -> ProjectWorkspace:
    """Audra's track plays behind her copy on Caleb's mic: the first run moves her clip."""
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, latency={"audra": 0.12}, gated=("audra",))
    return _workspace(tmp_path, audio)


def _align(ws: ProjectWorkspace, **config: object) -> str:
    result = PipelineService(ws).run(
        only_step="align_tracks", unattended=True, config={"align": config} if config else None
    )
    return next(s.message for s in result.steps if s.step == "align_tracks") or ""


def _sidecar(ws: ProjectWorkspace) -> dict[str, Any]:
    return json.loads(align_reuse.reuse_sidecar_path(ws.project).read_text())


def _armed(tmp_path: Path) -> ProjectWorkspace:
    """A steady project after runs until one changed nothing, so the next can reuse it."""
    ws = _steady(tmp_path)
    for _ in range(3):
        _align(ws)
        if _sidecar(ws)["moved"] is False:
            return ws
    pytest.fail("align_tracks never reached a run that changed nothing")


def _state(ws: ProjectWorkspace) -> dict[str, Any]:
    project = ws.project
    gate = dict(ALIGN_GATE.load(project) or {})
    gate.pop("updated_at", None)
    return {
        "clips": [c.model_dump() for c in project.clips],
        "duration": project.timeline.duration_sec,
        "ingest": {
            k: v.model_dump() for k, v in sorted((project.meta.ingest_alignment or {}).items())
        },
        "words": [w.model_dump() for t in project.transcripts for w in t.words],
        "comments": [c.model_dump() for c in project.comments],
        "gate": gate,
        "artifact": align_artifact_path(project).read_bytes(),
    }


def test_an_unchanged_rerun_skips_the_plan_and_every_acoustic_check(
    tmp_path: Path, calls: _Calls
) -> None:
    ws = _steady(tmp_path)
    _align(ws)
    assert calls.plan == 1 and calls.acoustic > 0
    ws = _armed(tmp_path / "armed")
    calls.plan = calls.acoustic = 0

    summary = _align(ws)

    assert summary.startswith(align_reuse.REUSE_SUMMARY)
    assert calls.plan == 0
    assert calls.acoustic == 0


def test_a_stricter_accept_mode_reuses_the_run(tmp_path: Path, calls: _Calls) -> None:
    ws = _armed(tmp_path)
    calls.plan = 0
    _align(ws, accept={"mode": "require"})
    assert calls.plan == 0


def test_a_reused_run_leaves_what_a_full_run_leaves(tmp_path: Path, calls: _Calls) -> None:
    ws = _armed(tmp_path)
    stored = _sidecar(ws)["summary"]
    calls.plan = 0

    reused = _align(ws)
    after_reuse = _state(ws)
    assert calls.plan == 0
    align_reuse.forget_run(ws.project)
    full = _align(ws)
    after_full = _state(ws)

    assert calls.plan == 1
    assert reused == f"{align_reuse.REUSE_SUMMARY}; {stored}"
    assert full == stored
    assert after_reuse == after_full


def test_a_reused_run_pends_an_unattended_waiver_as_a_full_run_does(tmp_path: Path) -> None:
    ws = _armed(tmp_path)
    ALIGN_GATE.require_or_waive_unattended(ws.project, defaults=load_defaults(), unattended=True)
    assert (ALIGN_GATE.load(ws.project) or {})["source"] == "unattended"

    assert _align(ws).startswith(align_reuse.REUSE_SUMMARY)

    assert (ALIGN_GATE.load(ws.project) or {})["status"] == "pending"


@pytest.mark.parametrize("older_cache", [False, True], ids=["reused", "older-algorithm"])
def test_unchanged_alignment_keeps_a_persons_accept(tmp_path: Path, older_cache: bool) -> None:
    ws = _armed(tmp_path)
    ALIGN_GATE.mark_done(ws.project, source="cli", notes="listened")
    keep(ws.project)
    accepted = ALIGN_GATE.load(ws.project)
    if older_cache:
        _older_algorithm(ws)

    summary = _align(ws)

    assert summary.startswith(align_reuse.REUSE_SUMMARY) == (not older_cache)
    assert ALIGN_GATE.load(ws.project) == accepted
    assert ALIGN_GATE.is_clear(ws.project)


def test_a_run_that_moves_a_clip_does_not_arm_reuse(tmp_path: Path, calls: _Calls) -> None:
    ws = _lagged(tmp_path)
    before = [c.model_dump() for c in ws.project.clips]

    _align(ws)

    assert [c.model_dump() for c in ws.project.clips] != before
    assert _sidecar(ws)["moved"] is True
    summary = _align(ws)
    assert calls.plan == 2
    assert not summary.startswith(align_reuse.REUSE_SUMMARY)


def _nudge_clip(ws: ProjectWorkspace) -> dict[str, Any]:
    next(c for c in ws.project.clips if c.track_id == "audra").timeline_start += 0.3
    ws.save()
    return {}


def _hand_edit_clip(ws: ProjectWorkspace) -> dict[str, Any]:
    """A person edits the project file outside the app after the sidecar was written."""
    data = json.loads(ws.path.read_text())
    clip = next(c for c in data["timeline"]["clips"] if c["track_id"] == "lana")
    clip["source_start"] = round(clip["source_start"] + 0.25, 3)
    ws.path.write_text(json.dumps(data))
    ws.reload()
    return {}


def _rewrite_audio(ws: ProjectWorkspace) -> dict[str, Any]:
    """Same bytes, new file: an audio revision change the key must see."""
    path = Path(ws.project.meta.workspace_dir) / "raw" / "audra.wav"
    copy = path.with_suffix(".new")
    shutil.copyfile(path, copy)
    os.replace(copy, path)
    return {}


def _change_config(_ws: ProjectWorkspace) -> dict[str, Any]:
    return {"fine_step_sec": 0.01}


def _realign(_ws: ProjectWorkspace) -> dict[str, Any]:
    return {"realign": True}


def _edit_ingest_alignment(ws: ProjectWorkspace) -> dict[str, Any]:
    meta = dict(ws.project.meta.ingest_alignment or {})
    meta["Guest Z"] = SpeakerIngestAlignment.from_source_to_timeline_shift(0.5, align_method="gap")
    ws.project.meta.ingest_alignment = meta
    ws.save()
    return {}


def _edit_word(ws: ProjectWorkspace) -> dict[str, Any]:
    word = next(t for t in ws.project.transcripts if t.track_id == "audra").words[0]
    word.start = round(word.start + 0.05, 3)
    ws.save()
    return {}


def _remove_track(ws: ProjectWorkspace) -> dict[str, Any]:
    ws.project.clips = [c for c in ws.project.clips if c.track_id != "lana"]
    ws.project.tracks = [t for t in ws.project.tracks if t.id != "lana"]
    ws.save()
    return {}


def _drop_artifact(ws: ProjectWorkspace) -> dict[str, Any]:
    align_artifact_path(ws.project).unlink()
    return {}


def _edit_artifact(ws: ProjectWorkspace) -> dict[str, Any]:
    path = align_artifact_path(ws.project)
    path.write_text(path.read_text().replace('"plans"', '"plans" ', 1))
    return {}


def _corrupt_sidecar(ws: ProjectWorkspace) -> dict[str, Any]:
    align_reuse.reuse_sidecar_path(ws.project).write_text("{not json")
    return {}


def _drop_sidecar(ws: ProjectWorkspace) -> dict[str, Any]:
    align_reuse.reuse_sidecar_path(ws.project).unlink()
    return {}


def _rename_speaker(ws: ProjectWorkspace) -> dict[str, Any]:
    """A full run would key ``ingest_alignment`` under the new speaker label."""
    track = next(t for t in ws.project.tracks if t.id == "audra")
    track.speaker = f"{track.speaker or track.label} Renamed"
    ws.save()
    return {}


def _change_timeline_duration(ws: ProjectWorkspace) -> dict[str, Any]:
    """A full run's ``refresh_timeline_duration`` would reset it."""
    ws.project.timeline.duration_sec = ws.project.timeline.duration_sec + 7.0
    ws.save()
    return {}


def _older_algorithm(ws: ProjectWorkspace) -> dict[str, Any]:
    path = align_reuse.reuse_sidecar_path(ws.project)
    data = json.loads(path.read_text())
    data["algo"] = align_reuse.ALGO_VERSION - 1
    path.write_text(json.dumps(data))
    return {}


CHANGES: dict[str, Callable[[ProjectWorkspace], dict[str, Any]]] = {
    "clip edit": _nudge_clip,
    "hand-edited clip": _hand_edit_clip,
    "audio revision": _rewrite_audio,
    "align config": _change_config,
    "realign": _realign,
    "ingest alignment": _edit_ingest_alignment,
    "transcript word": _edit_word,
    "track removed": _remove_track,
    "missing artifact": _drop_artifact,
    "edited artifact": _edit_artifact,
    "corrupt sidecar": _corrupt_sidecar,
    "missing sidecar": _drop_sidecar,
    "older algorithm": _older_algorithm,
    "speaker renamed": _rename_speaker,
    "timeline duration changed": _change_timeline_duration,
}


@pytest.mark.parametrize("change", list(CHANGES), ids=list(CHANGES))
def test_any_input_change_recomputes(tmp_path: Path, calls: _Calls, change: str) -> None:
    ws = _armed(tmp_path)
    calls.plan = 0

    config = CHANGES[change](ws)
    summary = _align(ws, **config)

    assert calls.plan == 1
    assert not summary.startswith(align_reuse.REUSE_SUMMARY)


def test_a_run_stored_before_the_clock_drift_note_is_not_replayed(
    tmp_path: Path, calls: _Calls
) -> None:
    """Algorithm 16 stored summaries without the note (#5589), so they must not come back."""
    ws = _armed(tmp_path)
    path = align_reuse.reuse_sidecar_path(ws.project)
    path.write_text(json.dumps({**_sidecar(ws), "algo": 16}))
    calls.plan = 0

    summary = _align(ws)

    assert calls.plan == 1
    assert not summary.startswith(align_reuse.REUSE_SUMMARY)


_ROOM_TONE = {"path": "raw/room-tone/audra.wav"}
_MIX_VALUES: dict[str, Any] = {
    "gain_db": -3.0,
    "fader_db": 2.0,
    "room_tone": _ROOM_TONE,
    "room_tone_auto_extract_disabled": True,
    "room_tone_origin": {
        "source_start": 1.0,
        "source_end": 3.0,
        "source_path": "raw/audra.wav",
        "media_sha256": "0" * 64,
        "media_size": 1,
        "media_mtime_ns": 1,
        "extractor_rev": 1,
        "file_sha256": "1" * 64,
        "floor_db": -60.0,
        "bed_rms_db": -55.0,
    },
    "gate_fill": {
        "source": "room_tone_bed",
        "path": "artifacts/gate_fill/audra.wav",
        "media_size": 1,
        "media_mtime_ns": 1,
        "holes": 2,
        "filled_sec": 1.0,
        "level_db": -60.0,
        "fade_ms": 5,
    },
    "proxy": {"hash": "abc", "chunk_count": 1, "duration_sec": 5.0},
    "balance_basis": {"digest": "d", "measured_lufs": -20.0, "speech_gated": True},
}


@pytest.mark.parametrize("field", sorted(align_reuse._TRACK_FIELDS_NOT_READ))
def test_the_key_ignores_mix_fields_later_steps_write(tmp_path: Path, field: str) -> None:
    assert set(_MIX_VALUES) == set(align_reuse._TRACK_FIELDS_NOT_READ)
    ws = _steady(tmp_path)
    defaults = load_defaults()
    key = align_reuse.align_input_key(ws.project, defaults)
    track = ws.project.tracks[0]
    extra = {"room_tone": _ROOM_TONE} if field == "room_tone_origin" else {}

    ws.project.tracks[0] = type(track).model_validate(
        {**track.model_dump(), **extra, field: _MIX_VALUES[field]}
    )

    assert getattr(ws.project.tracks[0], field) is not None
    assert key is not None
    assert align_reuse.align_input_key(ws.project, defaults) == key


def _suppress_word(ws: ProjectWorkspace) -> None:
    ws.project.transcripts[0].words[0].suppressed = True


def _lower_confidence(ws: ProjectWorkspace) -> None:
    ws.project.transcripts[0].words[0].confidence = 0.2


def _change_role(ws: ProjectWorkspace) -> None:
    ws.project.tracks[0].role = TrackRole.MUSIC


def _empty_timeline(ws: ProjectWorkspace) -> None:
    ws.project.tracks[0].timeline_empty = True


def _add_source(ws: ProjectWorkspace) -> None:
    ws.project.sources.append(SourceRecording(id="take2", path="raw/audra.wav"))


def _move_source(ws: ProjectWorkspace) -> None:
    _add_source(ws)
    ws.project.sources[0].offset_sec = 1.5


def _rewrite_source(ws: ProjectWorkspace) -> None:
    _add_source(ws)
    ws.project.sources[0].path = "raw/take2.wav"
    path = Path(ws.project.meta.workspace_dir) / "raw"
    shutil.copyfile(path / "audra.wav", path / "take2.wav")


KEYED_EDITS: dict[str, Callable[[ProjectWorkspace], None]] = {
    "word suppressed": _suppress_word,
    "word confidence": _lower_confidence,
    "track role": _change_role,
    "track timeline_empty": _empty_timeline,
    "source added": _add_source,
    "source offset": _move_source,
}


@pytest.mark.parametrize("edit", list(KEYED_EDITS), ids=list(KEYED_EDITS))
def test_the_key_sees_what_the_planner_reads(tmp_path: Path, edit: str) -> None:
    ws = _steady(tmp_path)
    defaults = load_defaults()
    key = align_reuse.align_input_key(ws.project, defaults)

    KEYED_EDITS[edit](ws)

    assert align_reuse.align_input_key(ws.project, defaults) != key


def test_the_key_sees_a_sources_file_change(tmp_path: Path) -> None:
    ws = _steady(tmp_path)
    defaults = load_defaults()
    _rewrite_source(ws)
    key = align_reuse.align_input_key(ws.project, defaults)
    path = Path(ws.project.meta.workspace_dir) / "raw" / "take2.wav"
    copy = path.with_suffix(".new")
    shutil.copyfile(path, copy)
    os.replace(copy, path)

    assert align_reuse.align_input_key(ws.project, defaults) != key


def test_the_key_sees_the_ffmpeg_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _steady(tmp_path)
    defaults = load_defaults()
    key = align_reuse.align_input_key(ws.project, defaults)

    monkeypatch.setattr(align_reuse, "ffmpeg_build_id", lambda: ("ffmpeg", "9.9", "other"))

    assert align_reuse.align_input_key(ws.project, defaults) != key


def test_the_stored_skip_reason_is_replayed_as_a_full_run_leaves_it(
    tmp_path: Path, calls: _Calls
) -> None:
    ws = _steady(tmp_path)
    ws.project.clips = [c for c in ws.project.clips if c.track_id == "caleb"]
    ws.project.tracks = [t for t in ws.project.tracks if t.id == "caleb"]
    ws.save()
    for _ in range(2):
        _align(ws)
    stored = _sidecar(ws)
    assert stored["moved"] is False and stored["skipped_reason"]
    calls.plan = 0

    reused = _align(ws)
    after_reuse = _state(ws)
    align_reuse.forget_run(ws.project)
    full = _align(ws)

    assert calls.plan == 1
    assert reused == f"{align_reuse.REUSE_SUMMARY}; {stored['summary']}"
    assert full == stored["summary"]
    assert after_reuse == _state(ws)
    assert (ALIGN_GATE.load(ws.project) or {})["notes"] == f"skipped: {stored['skipped_reason']}"


def _enospc(*_a: Any, **_k: Any) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_sidecar_write_failure_does_not_fail_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _steady(tmp_path)
    monkeypatch.setattr(align_reuse, "write_json_atomic", _enospc)

    summary = _align(ws)

    assert summary and not summary.startswith(align_reuse.REUSE_SUMMARY)
    assert not align_reuse.reuse_sidecar_path(ws.project).exists()
    assert align_artifact_path(ws.project).is_file()


def test_an_unreadable_artifact_recomputes_instead_of_failing(
    tmp_path: Path, calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _armed(tmp_path)
    calls.plan = 0
    monkeypatch.setattr(align_reuse, "sha256_file", _enospc)

    summary = _align(ws)

    assert calls.plan == 1
    assert not summary.startswith(align_reuse.REUSE_SUMMARY)


def test_an_unreadable_sidecar_recomputes_instead_of_failing(
    tmp_path: Path, calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _armed(tmp_path)
    calls.plan = 0
    monkeypatch.setattr(align_reuse, "load_json_object", _enospc)

    assert not _align(ws).startswith(align_reuse.REUSE_SUMMARY)
    assert calls.plan == 1


def test_an_unremovable_sidecar_does_not_fail_the_step(tmp_path: Path) -> None:
    ws = _steady(tmp_path)
    sidecar = align_reuse.reuse_sidecar_path(ws.project)
    (sidecar / "inside").mkdir(parents=True)  # a non-empty directory: unlink and write both fail

    summary = _align(ws)

    assert summary and not summary.startswith(align_reuse.REUSE_SUMMARY)
    assert sidecar.is_dir()


def _break_onset_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("onset pass failed")

    monkeypatch.setattr("podcast_mcp.edits.clipped_onsets.flag_clipped_word_starts", boom)


def test_an_interrupted_full_run_leaves_no_armed_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _armed(tmp_path)
    assert align_reuse.reuse_sidecar_path(ws.project).is_file()
    _nudge_clip(ws)  # inputs changed, so the next run is a full one
    _break_onset_pass(monkeypatch)

    with pytest.raises(RuntimeError, match="onset pass failed"):
        _align(ws)

    assert not align_reuse.reuse_sidecar_path(ws.project).exists()


def test_a_reused_run_keeps_the_sidecar_armed(tmp_path: Path, calls: _Calls) -> None:
    ws = _armed(tmp_path)
    calls.plan = 0
    stored = _sidecar(ws)

    assert _align(ws).startswith(align_reuse.REUSE_SUMMARY)
    assert _sidecar(ws) == stored
    assert _align(ws).startswith(align_reuse.REUSE_SUMMARY)

    assert calls.plan == 0


def test_the_clipped_onset_step_still_runs_on_reuse(
    tmp_path: Path, calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import clipped_onsets

    ws = _armed(tmp_path)
    calls.plan = 0
    seen: list[int] = []
    real = clipped_onsets.flag_clipped_word_starts

    def counted(*args: Any, **kwargs: Any) -> Any:
        seen.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(clipped_onsets, "flag_clipped_word_starts", counted)

    assert _align(ws).startswith(align_reuse.REUSE_SUMMARY)

    assert calls.plan == 0
    assert seen == [1]
