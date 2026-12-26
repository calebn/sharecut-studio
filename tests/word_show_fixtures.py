"""Made-up shows with random cuts, moves, repeats, mutes and several recordings on a track."""

from __future__ import annotations

import os
import random
from pathlib import Path

from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

TRACKS = ("ann", "ben", "cem")


def _words(rng: random.Random, name: str, length: float) -> list[TranscriptWord]:
    words: list[TranscriptWord] = []
    at = rng.uniform(0.0, 1.0)
    while at < length:
        end = at + rng.choice((0.0, 0.12, 0.3, 0.9))
        words.append(
            TranscriptWord(
                text=f"{name}{len(words)}",
                start=round(at, 3),
                end=round(end, 3),
                suppressed=rng.random() < 0.08,
                ignored=rng.random() < 0.08,
            )
        )
        at = end + rng.choice((0.02, 0.1, 0.4, 1.5))
    return words


def _clips(
    rng: random.Random,
    track_id: str,
    parts: list[tuple[str | None, float, float]],
    count: int,
    *,
    mixed: bool,
) -> list[Clip]:
    """The kept pieces of each ``(source_id, start, end)`` part, one after the other."""
    pieces: list[tuple[str | None, float, float]] = []
    for source_id, start, stop in parts:
        cursor = start
        while cursor < stop - 0.5:
            end = min(stop, cursor + rng.uniform(0.3, 40.0 / count))
            pieces.append((source_id, cursor, end))
            cursor = end + (rng.uniform(0.05, 0.8) if rng.random() < 0.6 else 0.0)
    if mixed and rng.random() < 0.5:  # a teaser that plays again
        pieces.insert(0, rng.choice(pieces))
    if mixed and rng.random() < 0.5:  # a part that was moved
        pieces.insert(rng.randrange(len(pieces)), pieces.pop(rng.randrange(len(pieces))))
    clips: list[Clip] = []
    at = 0.0
    for n, (source_id, start, end) in enumerate(pieces):
        muted = end - start > 1.0 and rng.random() < 0.15
        clips.append(
            Clip(
                id=f"{track_id}-{n}",
                # Without a source a clip plays the track it is on.
                track_id=rng.choice(TRACKS) if source_id and rng.random() < 0.1 else track_id,
                source_id=source_id,
                source_start=start,
                source_end=end,
                timeline_start=at,
                mute_regions=[ClipMuteRegion(start_s=start + 0.1, end_s=(start + end) / 2)]
                if muted
                else [],
            )
        )
        at += end - start + (rng.uniform(0.1, 1.0) if rng.random() < 0.1 else 0.0)
    return clips


def random_word_show(
    seed: int, workspace: Path, *, clips_per_recording: int = 14
) -> EpisodeProject:
    """Three tracks. One can be uncut, and each can have a second take and other names for a file.

    Some shows play parts twice or in another order.
    """
    rng = random.Random(seed)
    raw = workspace / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("words", str(workspace))
    project.tracks = [
        Track(
            id=track_id,
            label=track_id,
            speaker=track_id.title(),
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=40.0),
            muted=rng.random() < 0.15,
        )
        for track_id in TRACKS
    ]
    mixed = rng.random() < 0.6
    for track_id in TRACKS:
        main = raw / f"{track_id}.wav"
        main.write_bytes(track_id.encode())
        parts: list[tuple[str | None, float, float]] = [(None, 0.0, 40.0)]
        if rng.random() < 0.5:
            project.sources.append(SourceRecording(id=f"{track_id}-main", path=f"raw/{main.name}"))
            parts = [(None, 0.0, 20.0), (f"{track_id}-main", 20.0, 40.0)]
        if rng.random() < 0.3:
            linked = raw / f"{track_id}-linked.wav"
            linked.unlink(missing_ok=True)
            os.link(main, linked)
            project.sources.append(
                SourceRecording(id=f"{track_id}-linked", path=f"raw/{linked.name}")
            )
            parts[-1] = (f"{track_id}-linked", parts[-1][1], 40.0)
        project.transcripts.append(Transcript(track_id=track_id, words=_words(rng, track_id, 40.0)))
        if rng.random() < 0.6:
            take = f"{track_id}-take"
            (raw / f"{take}.wav").write_bytes(take.encode())
            project.sources.append(SourceRecording(id=take, path=f"raw/{take}.wav"))
            parts.append((take, 0.0, 25.0))
            if rng.random() < 0.7:
                project.transcripts.append(
                    Transcript(track_id=track_id, source_id=take, words=_words(rng, take, 25.0))
                )
        if track_id != "cem" or rng.random() < 0.6:
            project.clips.extend(_clips(rng, track_id, parts, clips_per_recording, mixed=mixed))
    return project
