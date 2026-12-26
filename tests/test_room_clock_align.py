"""Recordings from one room session keep the places its clock gave them."""

from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_accept_status import (
    AlignAcceptRequiredError,
    alignment_drift_report,
    load_align_artifact,
)
from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.engines.alignment_key import ingest_alignment_key
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.pipeline.steps import align_tracks

RATE = 16000
LENGTH = 150.0
SESSION = "rec-0123456789ab"
OTHER_SESSION = "rec-ba9876543210"

Turn = tuple[str, float, float]
File = tuple[str, str, float, float]
"""Who recorded it, its source id, and when it starts and ends in the session."""


def _talk(seed: int) -> tuple[dict[str, np.ndarray], list[Turn]]:
    """Two people taking turns: each one's own voice, and every word with its time."""
    rng = np.random.default_rng(seed)
    voices = {name: np.zeros(round(LENGTH * RATE), np.float32) for name in ("host", "guest")}
    words: list[Turn] = []
    now, name = 1.0, "host"
    while now < LENGTH - 8:
        end = now + rng.uniform(1.5, 7)
        while now < end:
            length = rng.uniform(0.15, 0.4)
            size, at = round(length * RATE), round(now * RATE)
            voices[name][at : at + size] = 0.2 * rng.standard_normal(size) * np.hanning(size)
            words.append((name, now, now + length))
            now += length + rng.uniform(0.02, 0.2)
        now += rng.uniform(0.2, 0.9)
        name = "guest" if name == "host" else "host"
    return voices, words


def _room(
    folder: Path, files: list[File], *, seed: int = 1, bleed: float = 0.0, shift: float = 0.0
) -> EpisodeProject:
    """The project a landing leaves: each file where the clock put it (the guest's off by shift)."""
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    voices, words = _talk(seed)
    noise = np.random.default_rng(seed + 100)
    project = EpisodeProject.create("room", folder)
    for who, source, start, end in files:
        if project.track_by_id(who) is None:
            project.tracks.append(
                Track(id=who, label=who.title(), role=TrackRole.DIALOGUE, speaker=who.title())
            )
        other = voices["guest" if who == "host" else "host"]
        sound = (voices[who] + bleed * other)[round(start * RATE) : round(end * RATE)]
        sound = sound + 5e-4 * noise.standard_normal(len(sound))
        path = f"raw/{source}.wav"
        with wave.open(str(folder / path), "wb") as out:
            out.setparams((1, 2, RATE, 0, "NONE", ""))
            out.writeframes((sound.clip(-1, 1) * 32767).astype("<i2").tobytes())
        about = {"path": path, "duration_sec": end - start, "sample_rate": RATE, "channels": 1}
        track = project.track_by_id(who)
        assert track is not None
        if track.media is None:
            track.media = MediaAsset.model_validate(about)
        project.sources.append(SourceRecording.model_validate({"id": source, **about}))
        project.clips.append(
            Clip(
                id=f"clip-{source}",
                track_id=who,
                source_id=source,
                source_start=0.0,
                source_end=end - start,
                timeline_start=start + (shift if who == "guest" else 0.0),
            )
        )
        project.transcripts.append(
            Transcript(
                track_id=who,
                source_id=source,
                words=[
                    TranscriptWord(text=f"w{i}", start=a - start, end=b - start, confidence=0.95)
                    for i, (speaker, a, b) in enumerate(words)
                    if speaker == who and a >= start and b <= end
                ],
            )
        )
    return project


def _places(project: EpisodeProject) -> dict[str, tuple[float, float, float]]:
    return {
        str(c.source_id): (c.source_start, c.source_end, c.timeline_start) for c in project.clips
    }


HOST, GUEST = f"{SESSION}-0-host", f"{SESSION}-0-p1"
SESSIONS: dict[str, list[File]] = {
    "guest joins late": [("host", f"{HOST}-0", 0, LENGTH), ("guest", f"{GUEST}-0", 12, LENGTH)],
    "guest joins a moment late": [
        ("host", f"{HOST}-0", 0, LENGTH),
        ("guest", f"{GUEST}-0", 0.4, LENGTH - 3),
    ],
    "guest rejoins": [
        ("host", f"{HOST}-0", 0, LENGTH),
        ("guest", f"{GUEST}-0", 0, 60),
        ("guest", f"{GUEST}-1", 75, LENGTH),
    ],
    "host reloads": [
        ("host", f"{HOST}-0", 0, 70),
        ("guest", f"{GUEST}-0", 0, LENGTH),
        ("host", f"{HOST}-1", 78, LENGTH),
    ],
}


@pytest.mark.parametrize("realign", [False, True])
@pytest.mark.parametrize("name", SESSIONS)
def test_line_up_leaves_room_recordings_in_place(tmp_path: Path, name: str, realign: bool) -> None:
    project = _room(tmp_path, SESSIONS[name])
    before = _places(project)
    defaults = load_defaults()
    defaults["align"]["realign"] = realign

    for step in ("align_tracks", "require_align_accept"):
        PipelineRunner(defaults).run(project, only_step=step, unattended=True)

    assert _places(project) == before
    report = alignment_drift_report(project, defaults=load_defaults())
    assert report["checked"] and not report["issues"]


@pytest.mark.parametrize("realign", [False, True])
def test_bleed_still_corrects_a_room_recording(tmp_path: Path, realign: bool) -> None:
    project = _room(tmp_path, SESSIONS["guest joins late"], bleed=0.1, shift=0.12)
    defaults = load_defaults()
    defaults["align"]["realign"] = realign

    align_tracks(project, defaults)

    assert _places(project)[f"{GUEST}-0"][2] == pytest.approx(12.0, abs=0.02)


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("cleaned", ["host", "guest"])
@pytest.mark.parametrize("realign", [False, True])
def test_a_cleaned_copy_keeps_the_place_of_the_file_it_replaces(
    tmp_path: Path, cleaned: str, realign: bool
) -> None:
    project = _room(tmp_path, SESSIONS["guest joins late"])
    track = project.track_by_id(cleaned)
    assert track is not None and track.media is not None
    copy = track.media.model_copy(update={"path": "raw/cleaned.wav"})
    shutil.copyfile(tmp_path / track.media.path, tmp_path / copy.path)
    replace_track_audio(project, track, copy)
    before = [(c.track_id, c.source_start, c.source_end, c.timeline_start) for c in project.clips]
    defaults = load_defaults()
    defaults["align"]["realign"] = realign

    align_tracks(project, defaults)

    after = [(c.track_id, c.source_start, c.source_end, c.timeline_start) for c in project.clips]
    assert after == before


def test_sound_that_proves_another_place_still_moves_a_file_from_elsewhere(tmp_path: Path) -> None:
    files: list[File] = [
        ("host", f"{HOST}-0", 0, LENGTH),
        ("guest", f"{OTHER_SESSION}-0-p1-0", 0, 140),
    ]
    project = _room(tmp_path, files, bleed=0.1, shift=3.0)

    align_tracks(project, load_defaults())

    assert _places(project)[f"{OTHER_SESSION}-0-p1-0"][2] == pytest.approx(0.0, abs=0.02)


def _gate(project: EpisodeProject) -> None:
    PipelineRunner(load_defaults()).run(project, only_step="require_align_accept", unattended=True)


def test_a_late_guests_small_correction_asks_nobody(tmp_path: Path) -> None:
    project = _room(tmp_path, SESSIONS["guest joins late"], bleed=0.1, shift=0.12)

    for moved in ("1 moved (guest:-0.12s/bleed_lag)", "all near identity"):
        assert moved in str(align_tracks(project, load_defaults()))
        report = alignment_drift_report(project, defaults=load_defaults())
        assert not report["issues"]
        _gate(project)


def test_a_file_from_elsewhere_still_asks_a_person_when_words_put_it_elsewhere(
    tmp_path: Path,
) -> None:
    project = _room(
        tmp_path, [("host", f"{HOST}-0", 0, LENGTH), ("guest", "own", 40, 146)], shift=-40
    )

    align_tracks(project, load_defaults())

    assert _places(project)["own"][2] == 0.0
    with pytest.raises(AlignAcceptRequiredError):
        _gate(project)


def test_an_unsure_file_beside_a_reloaded_host_stays_on_every_run(tmp_path: Path) -> None:
    files: list[File] = [
        ("host", f"{HOST}-0", 0, 70),
        ("host", f"{HOST}-1", 78, LENGTH),
        ("guest", "own", 80, 140),
    ]
    project = _room(tmp_path, files)

    for _run in range(3):
        align_tracks(project, load_defaults())
        assert _places(project)["own"][2] == 80.0


def test_a_place_that_an_older_line_up_guessed_is_not_the_rooms(tmp_path: Path) -> None:
    """It moved the guest to the reloaded host's start and said so; that warning stays."""
    project = _room(tmp_path, SESSIONS["host reloads"], shift=78.0)
    track, clip = project.tracks[1], project.clips[1]
    project.meta.ingest_alignment = {
        ingest_alignment_key(
            track, clip, per_clip=True
        ): SpeakerIngestAlignment.from_source_to_timeline_shift(
            78.0, align_method="unconfirmed_hold"
        )
    }

    align_tracks(project, load_defaults())

    artifact = load_align_artifact(project)
    assert artifact is not None
    [plan] = [p for p in artifact["plans"] if p["track_id"] == "guest"]
    assert plan["method"] != "hold" and "room_offset_sec" not in plan
