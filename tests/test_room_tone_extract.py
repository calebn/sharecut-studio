"""A bed cut from a track's own audio is written once and says where it came from (#1216)."""

from __future__ import annotations

import json
import os
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from podcast_mcp.edits.extracted_bed import register_extracted_bed
from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.engines import room_tone_extract, room_tone_floor, room_tone_recorded_bed
from podcast_mcp.engines.room_tone_extract import (
    EXTRACT_DIR,
    EXTRACTOR_REV,
    ExtractedBed,
    plan_extracted_bed,
)
from podcast_mcp.engines.room_tone_pick import SampleAbsent
from podcast_mcp.engines.room_tone_recorded_bed import RecordedBedSample, room_tone_bed
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    EpisodeProject,
    MediaAsset,
    RoomToneOrigin,
    Track,
    TrackRole,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.history import HistoryService
from podcast_mcp.services.document.room_tone_bed import RoomToneBedService
from podcast_mcp.services.record.landing_rollback import (
    capture_prior,
    prior_from_json,
    prior_to_json,
    revert_registration,
)
from podcast_mcp.services.record.landing_room_tone import room_tone_missing
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError

SR = 16000
DURATION_SEC = 10.0
FLOOR_DB = -70.0
VOICE_DB = -20.0


def _write_wav(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.round(np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes(pcm.tobytes())


def _noise(level_db: float, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, 10 ** (level_db / 20), round(DURATION_SEC * SR))


def _add_voice(samples: np.ndarray, start: float, end: float) -> None:
    i0, i1 = round(start * SR), round(end * SR)
    t = np.arange(i1 - i0) / SR
    voice = sum(np.sin(2 * np.pi * 140 * k * t) / k for k in range(1, 9))
    voice *= 10 ** (VOICE_DB / 20) / np.sqrt(np.mean(voice**2))
    ramp = round(0.01 * SR)
    envelope = np.ones(voice.size)
    envelope[:ramp] = np.linspace(0.0, 1.0, ramp)
    envelope[-ramp:] = np.linspace(1.0, 0.0, ramp)
    samples[i0:i1] += voice * envelope


def _host_audio(speech: tuple[tuple[float, float], ...]) -> np.ndarray:
    host = _noise(FLOOR_DB, seed=1216)
    for start, end in speech:
        _add_voice(host, start, end)
    return host


# Why a track with speech all through, or only scraps of room, has no bed to cut.
NO_CLEAN_STRETCH = {"no_quiet_run", "too_short", "rejected"}

# Speech up to 5 s, then a clean 5 s of room.
SPEECH_THEN_ROOM = ((1.0, 1.5), (2.6, 3.9), (4.0, 5.0))


def _project(tmp_path: Path, host: np.ndarray) -> EpisodeProject:
    project = EpisodeProject.create("extract", str(tmp_path))
    _write_wav(tmp_path / "raw" / "host.wav", host)
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=DURATION_SEC),
        )
    )
    project.clips.append(
        Clip(
            id="full",
            track_id="host",
            source_start=0.0,
            source_end=DURATION_SEC,
            timeline_start=0.0,
        )
    )
    return project


def _service(tmp_path: Path, host: np.ndarray) -> tuple[RoomToneBedService, ProjectWorkspace]:
    project = _project(tmp_path, host)
    ws = ProjectWorkspace(tmp_path / "episode.sharecut", project)
    ws.save()
    return RoomToneBedService(ws), ws


def _plan(tmp_path: Path, host: np.ndarray) -> ExtractedBed:
    plan = plan_extracted_bed(_project(tmp_path, host), "host")
    assert isinstance(plan, ExtractedBed), plan
    return plan


def test_the_bed_is_cut_from_the_clean_stretch_and_describes_its_source(tmp_path: Path) -> None:
    plan = _plan(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    assert plan.rel.startswith(f"{EXTRACT_DIR}/host-")
    assert plan.path.is_file()
    assert plan.duration_sec >= room_tone_recorded_bed.BED_MIN_USABLE_SEC
    # Speech, transcribed or not, ends at 5 s: the bed is all room.
    assert plan.origin.source_start >= 5.0
    assert plan.origin.source_end <= DURATION_SEC
    assert plan.origin.extractor_rev == EXTRACTOR_REV
    assert plan.origin.source_id is None
    assert plan.origin.media_size == (tmp_path / "raw" / "host.wav").stat().st_size
    assert plan.origin.checks == [name for name, _ in room_tone_floor.CHECKS]


def test_the_same_audio_gives_the_same_file_and_it_is_not_written_twice(tmp_path: Path) -> None:
    host = _host_audio(SPEECH_THEN_ROOM)
    project = _project(tmp_path, host)
    first = plan_extracted_bed(project, "host")
    assert isinstance(first, ExtractedBed)
    stamp = first.path.stat().st_mtime_ns

    second = plan_extracted_bed(project, "host")

    assert isinstance(second, ExtractedBed)
    assert second.rel == first.rel
    assert second.origin == first.origin
    assert second.path.stat().st_mtime_ns == stamp


def test_speech_everywhere_leaves_the_track_without_a_bed(tmp_path: Path) -> None:
    host = _host_audio(((0.2, 9.8),))

    absent = plan_extracted_bed(_project(tmp_path, host), "host")

    assert isinstance(absent, SampleAbsent)
    assert absent.cause in NO_CLEAN_STRETCH


def test_a_clean_stretch_too_short_to_tile_is_not_a_bed(tmp_path: Path) -> None:
    speech = tuple((float(s), float(s) + 1.7) for s in range(0, 10, 2))
    absent = plan_extracted_bed(_project(tmp_path, _host_audio(speech)), "host")

    assert isinstance(absent, SampleAbsent)
    assert absent.cause in NO_CLEAN_STRETCH


def test_digital_silence_is_not_a_bed(tmp_path: Path) -> None:
    host = np.zeros(round(DURATION_SEC * SR))

    assert plan_extracted_bed(_project(tmp_path, host), "host") == SampleAbsent("digital_silence")


def test_no_bed_is_cut_without_a_voice_detector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(room_tone_extract, "_voice_detector_missing", lambda: True)
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    assert plan_extracted_bed(project, "host") == SampleAbsent("voice_detector_missing")
    assert not (tmp_path / EXTRACT_DIR).exists()


def test_a_track_without_media_has_no_bed(tmp_path: Path) -> None:
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    project.tracks[0].media = None

    assert plan_extracted_bed(project, "host") == SampleAbsent("missing_media")
    assert plan_extracted_bed(project, "nobody") == SampleAbsent("missing_track")


def test_the_service_registers_a_usable_bed(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    result = service.extract_room_tone_bed(track_id="host")

    assert result["extracted"] is True
    track = ws.project.track_by_id("host")
    assert track is not None
    assert track.room_tone is not None
    assert track.room_tone.path == result["path"]
    assert track.room_tone_origin is not None
    assert track.room_tone_origin.source_start == result["source_start"]
    source = ws.project.source_by_id("room-tone-host")
    assert source is not None
    assert source.path == result["path"]
    assert isinstance(room_tone_bed(ws.project, "host"), RecordedBedSample)


def test_a_rerun_on_unchanged_audio_changes_nothing(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    service.extract_room_tone_bed(track_id="host")
    before = ws.project.model_dump_json()

    again = service.extract_room_tone_bed(track_id="host")

    assert again == {"track_id": "host", "extracted": False, "reason": "already_extracted"}
    assert ws.project.model_dump_json() == before


def test_the_origin_survives_save_and_reload(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    service.extract_room_tone_bed(track_id="host")
    ws.save()

    reloaded = ProjectWorkspace.open(tmp_path / "episode.sharecut")

    track = reloaded.project.track_by_id("host")
    assert track is not None
    assert track.room_tone_origin == ws.project.track_by_id("host").room_tone_origin  # type: ignore[union-attr]
    assert isinstance(room_tone_bed(reloaded.project, "host"), RecordedBedSample)


def test_a_recorded_bed_is_never_replaced(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    _write_wav(tmp_path / "raw" / "room-tone" / "host.wav", _noise(-62.0, seed=7)[: 2 * SR])
    place_room_tone(
        ws.project,
        track_id="host",
        label="Host",
        rel="raw/room-tone/host.wav",
        duration_s=2.0,
        sample_rate=SR,
        channels=1,
    )
    before = ws.project.model_dump_json()

    result = service.extract_room_tone_bed(track_id="host")

    assert result == {"track_id": "host", "extracted": False, "reason": "has_bed"}
    assert ws.project.model_dump_json() == before


def test_changed_audio_replaces_only_an_extracted_bed(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    # The recording is replaced with one whose clean room starts earlier.
    _write_wav(tmp_path / "raw" / "host.wav", _host_audio(((1.0, 1.5),)))

    second = service.extract_room_tone_bed(track_id="host")

    assert second["extracted"] is True
    assert second["path"] != first["path"]
    track = ws.project.track_by_id("host")
    assert track is not None
    assert track.room_tone is not None
    assert track.room_tone.path == second["path"]
    assert track.room_tone_origin is not None
    assert track.room_tone_origin.source_start < 2.0
    # The first bed's file stays: history may still refer to it.
    assert (tmp_path / first["path"]).is_file()


def test_no_clean_audio_leaves_the_track_untouched_and_says_why(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(((0.2, 9.8),)))
    before = ws.project.model_dump_json()

    result = service.extract_room_tone_bed(track_id="host")

    assert result["extracted"] is False
    assert result["reason"] in NO_CLEAN_STRETCH
    assert ws.project.model_dump_json() == before


def _origin() -> RoomToneOrigin:
    return RoomToneOrigin(
        source_path="raw/host.wav",
        media_sha256="1" * 64,
        source_start=5.0,
        source_end=9.0,
        media_size=10,
        media_mtime_ns=1,
        extractor_rev=EXTRACTOR_REV,
        file_sha256="0" * 64,
        floor_db=-70.0,
        bed_rms_db=-70.0,
    )


def test_an_origin_needs_the_bed_it_describes() -> None:
    with pytest.raises(ValidationError):
        Track(id="host", label="Host", room_tone_origin=_origin())
    Track(
        id="host",
        label="Host",
        room_tone=MediaAsset(path="raw/room-tone-extracted/h.wav", duration_sec=4.0),
        room_tone_origin=_origin(),
    )


def test_an_origin_must_end_after_it_starts() -> None:
    data = _origin().model_dump()
    data["source_end"] = data["source_start"]
    with pytest.raises(ValidationError):
        RoomToneOrigin.model_validate(data)


def test_a_recorded_bed_clears_the_extracted_origin(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    service.extract_room_tone_bed(track_id="host")
    place_room_tone(
        ws.project,
        track_id="host",
        label="Host",
        rel="raw/room-tone/s1/host.wav",
        duration_s=2.0,
        sample_rate=SR,
        channels=1,
    )

    track = ws.project.track_by_id("host")
    assert track is not None
    assert track.room_tone is not None
    assert track.room_tone.path == "raw/room-tone/s1/host.wav"
    assert track.room_tone_origin is None


def test_a_recorded_bed_still_lands_over_an_extracted_one(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    assert room_tone_missing(ws.project, "s1", "host")
    service.extract_room_tone_bed(track_id="host")

    assert room_tone_missing(ws.project, "s1", "host")
    place_room_tone(
        ws.project,
        track_id="host",
        label="Host",
        rel="raw/room-tone/s1/host.wav",
        duration_s=2.0,
        sample_rate=SR,
        channels=1,
    )
    assert not room_tone_missing(ws.project, "s1", "host")


def test_rolling_a_landing_back_restores_the_extracted_origin(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    service.extract_room_tone_bed(track_id="host")
    project = ws.project
    extracted = project.track_by_id("host").room_tone_origin  # type: ignore[union-attr]
    rel = "raw/room-tone/s1/host.wav"
    prior = capture_prior(
        project, track_id="host", source_id="room-tone-host", rel=rel, room_tone=True
    )
    place_room_tone(
        project, track_id="host", label="Host", rel=rel, duration_s=2.0, sample_rate=SR, channels=1
    )
    assert project.track_by_id("host").room_tone_origin is None  # type: ignore[union-attr]

    assert revert_registration(project, prior_from_json(prior_to_json(prior)))

    track = project.track_by_id("host")
    assert track is not None
    assert track.room_tone_origin == extracted
    assert track.room_tone is not None
    assert track.room_tone.path != rel


def test_a_deleted_extracted_file_is_cut_again(tmp_path: Path) -> None:
    service, _ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    (tmp_path / first["path"]).unlink()

    second = service.extract_room_tone_bed(track_id="host")

    assert second["extracted"] is True
    assert (tmp_path / second["path"]).is_file()


def test_media_gone_from_disk_is_reported_not_raised(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    (tmp_path / "raw" / "host.wav").unlink()

    result = service.extract_room_tone_bed(track_id="host")

    assert result["extracted"] is False
    assert result["reason"] == "missing_media"
    assert ws.project.track_by_id("host").room_tone is None


def test_a_failed_cut_is_reported_and_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("ffmpeg died")

    monkeypatch.setattr(FFmpegEngine, "extract_segment", boom)
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    result = service.extract_room_tone_bed(track_id="host")

    assert result["reason"] == "unreadable_file"
    assert ws.project.track_by_id("host").room_tone is None
    folder = tmp_path / "raw" / "room-tone-extracted"
    assert not folder.exists() or not any(folder.iterdir())


def test_audio_changed_between_plan_and_register_is_not_registered(tmp_path: Path) -> None:
    _svc, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    plan = plan_extracted_bed(ws.project, "host")
    assert isinstance(plan, ExtractedBed)
    _write_wav(tmp_path / "raw" / "host.wav", _host_audio(((1.0, 1.5),)))

    result = ws.mutate(
        "before",
        "after",
        lambda p: register_extracted_bed(p, "host", plan),
        operation="extract_room_tone_bed",
        params={"track_id": "host"},
    )

    assert result["reason"] == "source_changed"
    assert ws.project.track_by_id("host").room_tone is None


def test_a_recorded_bed_landing_between_plan_and_register_wins(tmp_path: Path) -> None:
    _svc, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    plan = plan_extracted_bed(ws.project, "host")
    assert isinstance(plan, ExtractedBed)
    place_room_tone(
        ws.project,
        track_id="host",
        rel=plan.rel,
        duration_s=3.0,
        sample_rate=SR,
        channels=1,
        label="r",
    )

    result = ws.mutate(
        "before",
        "after",
        lambda p: register_extracted_bed(p, "host", plan),
        operation="extract_room_tone_bed",
        params={"track_id": "host"},
    )

    assert result["reason"] == "has_bed"
    assert ws.project.track_by_id("host").room_tone_origin is None


def test_placing_an_extracted_bed_on_an_unknown_track_is_a_coded_refusal(tmp_path: Path) -> None:
    from podcast_mcp.edits.record_placement import place_extracted_room_tone

    plan = _plan(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    with pytest.raises(CodedValueError) as refusal:
        place_extracted_room_tone(
            project,
            track_id="nobody",
            rel=plan.rel,
            duration_s=plan.duration_sec,
            sample_rate=plan.sample_rate,
            channels=plan.channels,
            origin=plan.origin,
        )

    assert refusal.value.code == "track_not_found"


@pytest.mark.parametrize("change", ["path", "bytes"])
def test_same_stat_source_changes_get_a_new_bed(tmp_path: Path, change: str) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    source = tmp_path / "raw/host.wav"
    stamp = source.stat()
    replacement = tmp_path / "raw/replacement.wav" if change == "path" else source
    _write_wav(replacement, _host_audio(((1.0, 1.5),)))
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert replacement.stat().st_size == stamp.st_size
    if change == "path":
        ws.project.tracks[0].media.path = "raw/replacement.wav"
        ws.save()

    second = service.extract_room_tone_bed(track_id="host")

    assert second["extracted"] is True
    assert second["path"] != first["path"]
    assert ws.project.tracks[0].room_tone_origin.source_start < 2.0
    assert (tmp_path / first["path"]).is_file()


@pytest.mark.parametrize("damage", ["clean_replacement", "truncated", "silence"])
def test_a_changed_extracted_bed_is_reported_without_blessing_it(
    tmp_path: Path, damage: str
) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    bed = tmp_path / first["path"]
    if damage == "truncated":
        bed.write_bytes(bed.read_bytes()[:64])
    else:
        audio = _noise(-70.0, seed=9) if damage == "clean_replacement" else np.zeros(SR * 4)
        _write_wav(bed, audio)
    before = ws.project.model_dump_json()
    damaged = bed.read_bytes()

    result = service.extract_room_tone_bed(track_id="host")

    assert result == {"track_id": "host", "extracted": False, "reason": "bed_changed"}
    assert ws.project.model_dump_json() == before
    assert bed.read_bytes() == damaged


@pytest.mark.parametrize("change", ["source_path", "source_bytes", "bed_missing", "bed_bytes"])
def test_changed_assets_between_plan_and_registration_are_refused(
    tmp_path: Path, change: str
) -> None:
    _service_instance, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    plan = plan_extracted_bed(ws.project, "host")
    assert isinstance(plan, ExtractedBed)
    source = tmp_path / "raw/host.wav"
    stamp = source.stat()
    if change.startswith("source"):
        replacement = tmp_path / "raw/replacement.wav" if change == "source_path" else source
        _write_wav(replacement, _host_audio(((1.0, 1.5),)))
        os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if change == "source_path":
            ws.project.tracks[0].media.path = "raw/replacement.wav"
    elif change == "bed_missing":
        plan.path.unlink()
    else:
        _write_wav(plan.path, _noise(-70.0, seed=9))
    before = ws.project.model_dump_json()

    result = register_extracted_bed(ws.project, "host", plan)

    assert result["extracted"] is False
    assert result["reason"] == ("source_changed" if change.startswith("source") else "bed_changed")
    assert ws.project.model_dump_json() == before


@pytest.mark.parametrize("held", [False, True])
def test_replanning_same_stat_audio_uses_its_new_quiet_runs(tmp_path: Path, held: bool) -> None:
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    source = tmp_path / "raw/host.wav"
    with batch_scope():
        if held:
            load_mono_full(source, sample_rate=room_tone_floor.SAMPLE_RATE)
        first = plan_extracted_bed(project, "host")
        assert isinstance(first, ExtractedBed)
        stamp = source.stat()
        _write_wav(source, _host_audio(((1.0, 1.5),)))
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

        second = plan_extracted_bed(project, "host")

    assert isinstance(second, ExtractedBed)
    assert second.origin.source_start < 2.0
    assert second.rel != first.rel
    with wave.open(str(source), "rb") as recording, wave.open(str(second.path), "rb") as bed:
        recording.setpos(round(second.origin.source_start * SR))
        assert bed.readframes(bed.getnframes()) == recording.readframes(bed.getnframes())


def test_direct_planning_does_not_bless_a_replaced_cached_bed(tmp_path: Path) -> None:
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = plan_extracted_bed(project, "host")
    assert isinstance(first, ExtractedBed)
    _write_wav(first.path, _noise(-70.0, seed=9))
    damaged = first.path.read_bytes()

    second = plan_extracted_bed(project, "host")

    assert second == SampleAbsent("bed_changed")
    assert first.path.read_bytes() == damaged


def test_a_concurrent_bed_publication_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_link = os.link
    competing = _noise(-70.0, seed=9)
    published = []

    def publish_first(source: Path, destination: Path) -> None:
        _write_wav(destination, competing)
        published.append(destination.read_bytes())
        real_link(source, destination)

    monkeypatch.setattr(room_tone_extract.os, "link", publish_first)
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    result = plan_extracted_bed(project, "host")

    assert result == SampleAbsent("bed_changed")
    assert [p.read_bytes() for p in (tmp_path / EXTRACT_DIR).glob("*.wav")] == published


def test_extraction_is_one_undoable_step_and_preserves_original_geometry(tmp_path: Path) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    original_bytes = (tmp_path / "raw/host.wav").read_bytes()
    original_clips = [clip.model_dump() for clip in ws.project.clips]
    original_track = ws.project.tracks[0].model_dump()
    before_count = len(ws.project.history.entries)

    result = service.extract_room_tone_bed(track_id="host")

    assert result["extracted"] is True
    assert len(ws.project.history.entries) == before_count + 2
    assert [clip.model_dump() for clip in ws.project.clips] == original_clips
    extracted = ws.project.tracks[0].model_dump()
    assert {k: v for k, v in extracted.items() if k not in {"room_tone", "room_tone_origin"}} == {
        k: v for k, v in original_track.items() if k not in {"room_tone", "room_tone_origin"}
    }
    origin = ws.project.tracks[0].room_tone_origin
    service.extract_room_tone_bed(track_id="host")
    assert len(ws.project.history.entries) == before_count + 2
    history = HistoryService(ws)
    history.undo()
    assert ws.project.tracks[0].room_tone is None
    assert ws.project.tracks[0].room_tone_origin is None
    assert ws.project.source_by_id("room-tone-host") is None
    history.redo()
    assert ws.project.tracks[0].room_tone_origin == origin
    assert (tmp_path / result["path"]).is_file()
    assert (tmp_path / "raw/host.wav").read_bytes() == original_bytes
    assert [clip.model_dump() for clip in ws.project.clips] == original_clips
    reloaded = ProjectWorkspace.open(tmp_path / "episode.sharecut")
    assert reloaded.project.tracks[0].room_tone_origin == origin


def test_populated_origin_is_described_and_validated_by_the_public_schema(tmp_path: Path) -> None:
    import jsonschema

    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    ws.project.combined_transcript = CombinedTranscript(utterances=[])
    ws.save()
    assert service.extract_room_tone_bed(track_id="host")["extracted"] is True
    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "schemas/episode.project.schema.json").read_text()
    )
    assert "room_tone_origin" in schema["$defs"]["Track"]["properties"]
    persisted = json.loads(ws.path.read_text())
    jsonschema.validate(persisted, schema)
    invalid = persisted
    invalid["timeline"]["tracks"][0]["room_tone_origin"]["media_sha256"] = "invalid"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(invalid, schema)


def test_a_different_source_path_with_identical_bytes_has_distinct_provenance(
    tmp_path: Path,
) -> None:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    shutil.copy2(tmp_path / "raw/host.wav", tmp_path / "raw/copy.wav")
    ws.project.tracks[0].media.path = "raw/copy.wav"
    ws.save()

    second = service.extract_room_tone_bed(track_id="host")

    assert second["extracted"] is True
    assert second["path"] != first["path"]
    assert ws.project.tracks[0].room_tone_origin.source_path == "raw/copy.wav"


def test_extracted_source_identity_survives_workspace_relocation(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.mkdir()
    service, _ws = _service(original, _host_audio(SPEECH_THEN_ROOM))
    first = service.extract_room_tone_bed(track_id="host")
    copied = tmp_path / "copied"
    shutil.copytree(original, copied)
    reopened = ProjectWorkspace.open(copied / "episode.sharecut")
    reopened.project.workspace_dir = str(copied)
    reopened.save()
    origin = reopened.project.tracks[0].room_tone_origin

    result = RoomToneBedService(reopened).extract_room_tone_bed(track_id="host")

    assert result["reason"] == "already_extracted"
    assert reopened.project.tracks[0].room_tone_origin == origin
    assert (copied / first["path"]).is_file()


def test_stereo_native_rate_excerpt_preserves_source_samples(tmp_path: Path) -> None:
    host = _host_audio(SPEECH_THEN_ROOM)
    project = _project(tmp_path, host)
    samples = np.column_stack((np.repeat(host, 3), np.repeat(host * 0.7, 3)))
    pcm = np.round(np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    source = tmp_path / "raw/host.wav"
    with wave.open(str(source), "wb") as writer:
        writer.setnchannels(2)
        writer.setsampwidth(2)
        writer.setframerate(48000)
        writer.writeframes(pcm.tobytes())
    before = source.read_bytes()

    plan = plan_extracted_bed(project, "host")

    assert isinstance(plan, ExtractedBed)
    assert (plan.sample_rate, plan.channels) == (48000, 2)
    with wave.open(str(source), "rb") as recording, wave.open(str(plan.path), "rb") as bed:
        recording.setpos(round(plan.origin.source_start * 48000))
        assert bed.readframes(bed.getnframes()) == recording.readframes(bed.getnframes())
    assert source.read_bytes() == before


def test_unsupported_no_replace_publication_leaves_no_bed_or_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(_source: Path, _destination: Path) -> None:
        raise OSError("filesystem does not support hard links")

    monkeypatch.setattr(room_tone_extract.os, "link", unsupported)
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    original = (tmp_path / "raw/host.wav").read_bytes()
    before = ws.project.model_dump_json()

    result = service.extract_room_tone_bed(track_id="host")

    assert result["reason"] == "unreadable_file"
    assert ws.project.model_dump_json() == before
    assert not any((tmp_path / EXTRACT_DIR).iterdir())
    assert (tmp_path / "raw/host.wav").read_bytes() == original


@pytest.mark.parametrize("change", ["source_bytes", "bed_bytes", "bed_missing"])
def test_service_refuses_asset_changes_at_the_registration_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from podcast_mcp.services.document import room_tone_bed

    service, _ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    plan = room_tone_bed.plan_extracted_bed

    def changed(project: EpisodeProject, track_id: str) -> ExtractedBed | SampleAbsent:
        result = plan(project, track_id)
        assert isinstance(result, ExtractedBed)
        if change == "bed_missing":
            result.path.unlink()
        elif change == "bed_bytes":
            _write_wav(result.path, _noise(-70.0, seed=9))
        else:
            source = tmp_path / "raw/host.wav"
            stamp = source.stat()
            _write_wav(source, _host_audio(((1.0, 1.5),)))
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return result

    monkeypatch.setattr(room_tone_bed, "plan_extracted_bed", changed)

    result = service.extract_room_tone_bed(track_id="host")

    assert result["extracted"] is False
    assert result["reason"] == ("source_changed" if change == "source_bytes" else "bed_changed")
    reopened = ProjectWorkspace.open(tmp_path / "episode.sharecut")
    assert reopened.project.tracks[0].room_tone is None
    assert reopened.project.tracks[0].room_tone_origin is None
    assert reopened.project.source_by_id("room-tone-host") is None


STEP = "extract_room_tone_beds"
ON = {"room_tone": {"extract_bed": True}}
OFF = {"room_tone": {"extract_bed": False}}


def _add_track(project: EpisodeProject, tid: str, role: TrackRole, audio: np.ndarray) -> None:
    root = Path(project.workspace_path())
    _write_wav(root / "raw" / f"{tid}.wav", audio)
    project.tracks.append(
        Track(
            id=tid,
            label=tid,
            role=role,
            media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=DURATION_SEC),
        )
    )


def _episode(tmp_path: Path) -> EpisodeProject:
    """Host and guest with clean room to cut, a track with a recorded bed, and a music track."""
    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    _add_track(project, "guest", TrackRole.DIALOGUE, _host_audio(SPEECH_THEN_ROOM))
    _add_track(project, "recorded", TrackRole.DIALOGUE, _host_audio(SPEECH_THEN_ROOM))
    _add_track(project, "score", TrackRole.MUSIC, _host_audio(SPEECH_THEN_ROOM))
    _write_wav(tmp_path / "raw" / "recorded-bed.wav", _noise(FLOOR_DB, seed=7))
    place_room_tone(
        project,
        track_id="recorded",
        rel="raw/recorded-bed.wav",
        duration_s=DURATION_SEC,
        sample_rate=SR,
        channels=1,
        label="recorded",
    )
    return project


def _step(project: EpisodeProject, config: dict) -> str | None:
    from podcast_mcp.pipeline.steps import extract_room_tone_beds

    return extract_room_tone_beds(project, config)


def test_the_step_is_on_by_default_and_names_its_switch() -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.pipeline.meta import step_meta, step_noop_reason
    from podcast_mcp.services.pipeline.config import default_enabled_steps

    assert step_meta(STEP).enabled_by_default is True
    assert step_noop_reason(STEP, load_defaults()) is None
    assert step_noop_reason(STEP, OFF) == "room_tone.extract_bed=false"
    assert STEP in default_enabled_steps(load_defaults())


def test_the_default_run_fills_bedless_voices_and_leaves_recorded_and_music_alone(
    tmp_path: Path,
) -> None:
    from podcast_mcp.config.defaults import load_defaults

    project = _episode(tmp_path)
    recorded = project.track_by_id("recorded").model_dump_json()
    score = project.track_by_id("score").model_dump_json()

    summary = _step(project, load_defaults())

    assert summary is not None
    assert summary.startswith("2 beds extracted")
    for tid in ("host", "guest"):
        assert project.track_by_id(tid).room_tone_origin is not None
    assert project.track_by_id("recorded").model_dump_json() == recorded
    assert project.track_by_id("score").model_dump_json() == score
    assert not list((tmp_path / EXTRACT_DIR).glob("score-*"))
    assert not list((tmp_path / EXTRACT_DIR).glob("recorded-*"))


def test_a_digitally_silent_track_is_refused_and_the_other_tracks_still_get_beds(
    tmp_path: Path,
) -> None:
    project = _episode(tmp_path)
    _add_track(project, "silent", TrackRole.DIALOGUE, np.zeros(round(DURATION_SEC * SR)))

    summary = _step(project, ON)

    assert summary is not None
    assert summary.startswith("2 beds extracted")
    assert "silent: digital_silence" in summary
    assert project.track_by_id("silent").room_tone is None
    assert project.track_by_id("silent").room_tone_origin is None
    for tid in ("host", "guest"):
        assert project.track_by_id(tid).room_tone_origin is not None
    assert not list((tmp_path / EXTRACT_DIR).glob("silent-*"))


def test_a_mostly_gated_track_is_refused_and_the_other_tracks_still_get_beds(
    tmp_path: Path,
) -> None:
    project = _episode(tmp_path)
    gated = np.zeros(round(DURATION_SEC * SR))
    live = round(3.0 * SR)
    gated[:live] = _noise(FLOOR_DB, seed=3655)[:live]
    _add_track(project, "gated", TrackRole.DIALOGUE, gated)

    summary = _step(project, ON)

    assert summary is not None
    assert summary.startswith("2 beds extracted")
    assert "gated: gated_live" in summary
    assert project.track_by_id("gated").room_tone is None
    assert project.track_by_id("gated").room_tone_origin is None
    for tid in ("host", "guest"):
        assert project.track_by_id(tid).room_tone_origin is not None
    assert not list((tmp_path / EXTRACT_DIR).glob("gated-*"))


def test_the_step_off_decodes_nothing_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _episode(tmp_path)
    before = project.model_dump_json()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("decoded audio with room_tone.extract_bed off")

    monkeypatch.setattr(room_tone_extract, "plan_extracted_bed", forbidden)

    for config in (OFF, {}):
        assert _step(project, config) == "skipped (room_tone.extract_bed=false)"
    assert project.model_dump_json() == before
    assert not (tmp_path / EXTRACT_DIR).exists()


def test_the_step_on_gives_each_bedless_dialogue_track_one_bed(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    recorded = project.track_by_id("recorded").model_dump_json()

    summary = _step(project, ON)

    assert summary is not None
    assert summary.startswith("2 beds extracted (host ")
    for tid in ("host", "guest"):
        track = project.track_by_id(tid)
        assert track.room_tone is not None
        assert track.room_tone_origin is not None
        assert track.room_tone_origin.source_start >= 5.0
        assert (tmp_path / track.room_tone.path).is_file()
    assert len(list((tmp_path / EXTRACT_DIR).glob("*.wav"))) == 2
    assert project.track_by_id("recorded").model_dump_json() == recorded
    assert "recorded: has_bed" in summary


def test_the_step_skips_tracks_that_are_not_dialogue(tmp_path: Path) -> None:
    project = _episode(tmp_path)

    summary = _step(project, ON)

    score = project.track_by_id("score")
    assert score.room_tone is None
    assert score.room_tone_origin is None
    assert "score" not in (summary or "")
    assert not list((tmp_path / EXTRACT_DIR).glob("score-*"))


def test_a_second_run_adds_no_bed_and_changes_nothing(tmp_path: Path) -> None:
    project = _episode(tmp_path)
    _step(project, ON)
    after_first = project.model_dump_json()
    files = sorted(p.name for p in (tmp_path / EXTRACT_DIR).glob("*.wav"))

    summary = _step(project, ON)

    assert summary is not None
    assert summary.startswith("0 beds extracted")
    assert "host: already_extracted" in summary
    assert project.model_dump_json() == after_first
    assert sorted(p.name for p in (tmp_path / EXTRACT_DIR).glob("*.wav")) == files


def test_a_track_with_no_clean_stretch_stays_bedless_and_the_rest_still_extract(
    tmp_path: Path,
) -> None:
    project = _episode(tmp_path)
    _add_track(project, "talker", TrackRole.DIALOGUE, _host_audio(((0.2, 9.8),)))

    summary = _step(project, ON)

    assert summary is not None
    assert summary.startswith("2 beds extracted")
    talker = project.track_by_id("talker")
    assert talker.room_tone is None
    assert talker.room_tone_origin is None
    assert any(f"talker: {cause}" in summary for cause in NO_CLEAN_STRETCH)


def test_a_bed_recorded_after_the_run_began_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util import project_state

    project = _episode(tmp_path)
    live = project.model_copy(deep=True)
    place_room_tone(
        live,
        track_id="guest",
        rel="raw/recorded-bed.wav",
        duration_s=DURATION_SEC,
        sample_rate=SR,
        label="recorded",
        channels=1,
    )
    with project_state.step_copy(live, project):
        summary = _step(project, ON)

    assert summary is not None
    assert "guest: has_bed" in summary
    assert project.track_by_id("guest").room_tone is None
    assert project.track_by_id("host").room_tone is not None


def test_the_step_in_a_run_lands_one_history_entry_and_undo_removes_the_beds(
    tmp_path: Path,
) -> None:
    from podcast_mcp.models import load_project
    from podcast_mcp.services.pipeline import PipelineService

    project = _episode(tmp_path)
    project.ensure_dirs()
    project_file = save_project(project)
    ws = ProjectWorkspace.open(project_file)

    result = PipelineService(ws).run(only_step=STEP, config=ON)

    assert result.steps[-1].step == STEP
    assert "2 beds extracted" in (result.steps[-1].message or "")
    extracted = load_project(project_file)
    assert extracted.track_by_id("host").room_tone is not None
    assert extracted.source_by_id("room-tone-host") is not None

    HistoryService(ProjectWorkspace.open(project_file)).undo()

    undone = load_project(project_file)
    for tid in ("host", "guest"):
        assert undone.track_by_id(tid).room_tone is None
        assert undone.track_by_id(tid).room_tone_origin is None
        assert not undone.track_by_id(tid).room_tone_auto_extract_disabled
        assert undone.source_by_id(f"room-tone-{tid}") is None


def test_live_explicit_clear_during_automatic_planning_is_kept(tmp_path: Path) -> None:
    from podcast_mcp.edits.extracted_bed import register_extracted_bed, remove_extracted_bed
    from podcast_mcp.util import project_state

    project = _episode(tmp_path)
    live = project.model_copy(deep=True)
    plan = plan_extracted_bed(live, "host")
    assert isinstance(plan, ExtractedBed)
    assert register_extracted_bed(live, "host", plan, explicit=True)["extracted"]
    assert remove_extracted_bed(live, "host")["cleared"]

    with project_state.step_copy(live, project):
        summary = _step(project, ON)

    assert summary is not None and "host: auto_extract_disabled" in summary
    assert project.track_by_id("host").room_tone is None
    assert project.track_by_id("guest").room_tone is not None
    assert live.track_by_id("host").room_tone_auto_extract_disabled


def test_explicit_clear_after_automatic_plan_recheck_cannot_publish_bed(tmp_path: Path) -> None:
    from podcast_mcp.edits.extracted_bed import register_extracted_bed, remove_extracted_bed
    from podcast_mcp.pipeline.runner import _run_step_published
    from podcast_mcp.project.merge import ProjectMergeConflict

    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))

    def later_clear(work: EpisodeProject, defaults: dict) -> str | None:
        summary = _step(work, defaults)
        plan = plan_extracted_bed(project, "host")
        assert isinstance(plan, ExtractedBed)
        assert register_extracted_bed(project, "host", plan, explicit=True)["extracted"]
        assert remove_extracted_bed(project, "host")["cleared"]
        return summary

    with pytest.raises(ProjectMergeConflict):
        _run_step_published(project, STEP, later_clear, ON)

    track = project.track_by_id("host")
    assert track.room_tone is None and track.room_tone_origin is None
    assert track.room_tone_auto_extract_disabled
    assert "host: auto_extract_disabled" in (_step(project, ON) or "")


def test_recorded_bed_does_not_reset_removal_intent(tmp_path: Path) -> None:
    from podcast_mcp.edits.extracted_bed import register_extracted_bed, remove_extracted_bed
    from podcast_mcp.models import load_project

    project = _project(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    plan = plan_extracted_bed(project, "host")
    assert isinstance(plan, ExtractedBed)
    assert register_extracted_bed(project, "host", plan, explicit=True)["extracted"]
    assert remove_extracted_bed(project, "host")["cleared"]
    assert register_extracted_bed(project, "host", plan)["reason"] == "auto_extract_disabled"
    before = project.model_dump_json()
    plan.path.unlink()
    assert register_extracted_bed(project, "host", plan, explicit=True)["reason"] == "bed_changed"
    assert project.model_dump_json() == before
    _write_wav(tmp_path / "raw" / "recorded.wav", _noise(FLOOR_DB, seed=7))
    place_room_tone(
        project,
        track_id="host",
        label="Host",
        rel="raw/recorded.wav",
        duration_s=DURATION_SEC,
        sample_rate=SR,
        channels=1,
    )
    loaded = load_project(save_project(project))
    track = loaded.track_by_id("host")
    assert track.room_tone_auto_extract_disabled
    before = track.model_dump_json()
    assert "host: has_bed" in (_step(loaded, ON) or "")
    assert track.model_dump_json() == before


def _fail_on(monkeypatch: pytest.MonkeyPatch, failing: str, error: Exception) -> None:
    real = room_tone_extract.plan_extracted_bed

    def plan(project: EpisodeProject, track_id: str) -> ExtractedBed | SampleAbsent:
        if track_id == failing:
            raise error
        return real(project, track_id)

    monkeypatch.setattr(room_tone_extract, "plan_extracted_bed", plan)


@pytest.mark.parametrize("failing", ["host", "guest"])
def test_one_track_raising_does_not_stop_the_run_or_leave_a_bed_without_its_inverse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    from podcast_mcp.models import load_project
    from podcast_mcp.models.edit_inverses import ClearExtractedBed
    from podcast_mcp.services.pipeline import PipelineService

    other = "guest" if failing == "host" else "host"
    project = _episode(tmp_path)
    project.ensure_dirs()
    project_file = save_project(project)
    ws = ProjectWorkspace.open(project_file)
    _fail_on(monkeypatch, failing, RuntimeError("unexpected"))

    result = PipelineService(ws).run(only_step=STEP, config=ON)

    log = result.steps[-1]
    assert (log.step, log.status) == (STEP, "ok")
    assert f"{failing}: step_error" in (log.message or "")
    assert (log.message or "").startswith("1 beds extracted")
    done = load_project(project_file)
    assert done.track_by_id(failing).room_tone is None
    assert done.track_by_id(other).room_tone_origin is not None
    inverses = [
        r.inverse for r in done.editorial.edit_log if r.operation == STEP and r.inverse is not None
    ]
    assert [type(i) for i in inverses] == [ClearExtractedBed]
    assert [e.track_id for e in inverses[0].tracks] == [other]


def _reason(tmp_path: Path) -> str:
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    before = ws.project.model_dump_json()
    result = service.extract_room_tone_bed(track_id="host")
    assert result["extracted"] is False
    assert ws.project.model_dump_json() == before
    folder = tmp_path / EXTRACT_DIR
    assert not folder.exists() or not any(folder.iterdir())
    return str(result["reason"])


def test_a_symlinked_raw_folder_is_reported_as_an_unsafe_path(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "raw"
    service, ws = _service(tmp_path, _host_audio(SPEECH_THEN_ROOM))
    shutil.move(tmp_path / "raw", outside)
    (tmp_path / "raw").symlink_to(outside, target_is_directory=True)

    result = service.extract_room_tone_bed(track_id="host")

    assert result["reason"] == "unsafe_path"
    assert ws.project.track_by_id("host").room_tone is None
    assert not any(outside.glob("room-tone-extracted/*"))


def _ffmpeg_failed(stderr: str) -> Exception:
    import subprocess

    return subprocess.CalledProcessError(228, ["ffmpeg"], stderr=stderr)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (PermissionError(13, "Permission denied"), "access_denied"),
        (_ffmpeg_failed("Error opening output file x.wav: Permission denied"), "access_denied"),
        (OSError(28, "No space left on device"), "disk_full"),
        (_ffmpeg_failed("Error writing trailer: No space left on device"), "disk_full"),
        (OSError(122, "Disk quota exceeded"), "disk_full"),
        (RuntimeError("ffmpeg died"), "unreadable_file"),
        (OSError("filesystem does not support hard links"), "unreadable_file"),
    ],
)
def test_a_failed_write_gets_the_reason_for_what_went_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    def fail(*_a: object, **_k: object) -> None:
        raise error

    monkeypatch.setattr(FFmpegEngine, "extract_segment", fail)

    assert _reason(tmp_path) == reason


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (PermissionError(13, "Permission denied"), "access_denied"),
        (OSError(28, "No space left on device"), "disk_full"),
    ],
)
def test_a_failed_publish_gets_the_reason_for_what_went_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, reason: str
) -> None:
    def fail(_source: Path, _destination: Path) -> None:
        raise error

    monkeypatch.setattr(room_tone_extract.os, "link", fail)

    assert _reason(tmp_path) == reason


def test_a_symlinked_raw_folder_keeps_an_extracted_bed_from_being_called_current(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from podcast_mcp.edits.extracted_bed import bedless_reason

    outside = tmp_path_factory.mktemp("outside") / "raw"
    project = _episode(tmp_path)
    plan = plan_extracted_bed(project, "host")
    assert isinstance(plan, ExtractedBed)
    assert register_extracted_bed(project, "host", plan)["extracted"]
    shutil.move(tmp_path / "raw", outside)
    (tmp_path / "raw").symlink_to(outside, target_is_directory=True)

    assert bedless_reason(project, "host") == "unsafe_path"
