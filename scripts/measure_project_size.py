#!/usr/bin/env python3
"""Measure what a one-hour, three-track project costs on disk and in time (#6495).

Builds a disposable project with ``build_large_project_fixture`` (one hour, three
tracks), gives every track realistic words (a skewed vocabulary, sentence-sized
segments with shared ASR metrics, sparse audibility flags), saves it, then runs
20 edits through ``ProjectWorkspace.mutate`` (word corrections, cuts and comments).

It prints the project file size, the ``transcripts/`` mirror size, the object store
size, per-snapshot size, history growth over the edits, and load and save time. It
uses only the public workspace API, so the same script gives the before and after
numbers across the format change. Output goes to a new directory below the system
temp folder (or ``--out``) and is removed unless ``--keep`` is given.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
DURATION_SEC = 3600.0
TRACK_COUNT = 3
WORDS_PER_TRACK = 3500
EDIT_COUNT = 20
SEED = 6495
WORDS_PER_SEGMENT = 12
UTTERANCE_WORDS = 14
LOAD_REPEATS = 3
# Skewed like speech: a few very common words, a long tail of rarer ones.
COMMON = [
    "the",
    "and",
    "to",
    "of",
    "a",
    "in",
    "that",
    "is",
    "it",
    "so",
    "you",
    "i",
    "we",
    "this",
    "was",
    "for",
    "on",
    "but",
    "with",
    "have",
    "they",
    "are",
    "not",
    "just",
    "like",
    "about",
    "be",
    "at",
    "as",
    "or",
    "if",
    "what",
    "all",
    "there",
    "when",
    "out",
    "one",
    "can",
    "think",
    "know",
    "really",
    "right",
    "going",
    "well",
    "yeah",
    "okay",
    "actually",
    "because",
    "people",
    "thing",
    "time",
]
RARE = [
    "podcast",
    "episode",
    "transcript",
    "microphone",
    "recording",
    "editor",
    "timeline",
    "waveform",
    "compression",
    "listeners",
    "producer",
    "interview",
    "schedule",
    "sponsor",
    "audience",
    "question",
    "conversation",
    "audio",
    "guest",
    "host",
    "remote",
    "studio",
    "latency",
    "session",
    "noise",
    "level",
    "mix",
    "chapter",
    "announcement",
    "experience",
    "company",
    "product",
    "community",
    "project",
    "future",
    "question",
    "answer",
    "story",
    "moment",
    "decision",
    "problem",
    "solution",
    "example",
    "research",
]
AUDIBILITY = ("audible", "audible", "audible", "bleed", "quiet")


def _load_builder() -> Any:
    sys.path.insert(0, str(SCRIPTS))
    try:
        import build_large_project_fixture  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(SCRIPTS))
    return build_large_project_fixture


def _word_text(rng: random.Random) -> str:
    pool = COMMON if rng.random() < 0.7 else RARE
    text = rng.choice(pool)
    return text + rng.choice(("", "", "", ",", ".")) if rng.random() < 0.15 else text


def _track_words(rng: random.Random, count: int, duration_sec: float) -> list[Any]:
    from podcast_mcp.models.transcript import TranscriptWord

    span = duration_sec / count
    words: list[Any] = []
    logprob = no_speech = compression = 0.0
    status = "audible"
    for index in range(count):
        if index % WORDS_PER_SEGMENT == 0:
            logprob = round(rng.uniform(-0.9, -0.05), 4)
            no_speech = round(rng.uniform(0.0, 0.2), 4)
            compression = round(rng.uniform(1.0, 2.2), 4)
            status = rng.choice(AUDIBILITY)
        start = round(index * span + rng.uniform(0.0, span * 0.2), 3)
        end = round(start + rng.uniform(0.12, span * 0.7), 3)
        words.append(
            TranscriptWord(
                text=_word_text(rng),
                start=start,
                end=end,
                confidence=round(rng.uniform(0.4, 1.0), 4),
                audibility_status=status,
                suppressed=status == "bleed",
                segment_avg_logprob=logprob,
                segment_no_speech_prob=no_speech,
                segment_compression_ratio=compression,
            )
        )
    return words


def _combined(per_track: list[Any]) -> Any:
    from podcast_mcp.models.transcript import CombinedTranscript, CombinedUtterance

    utterances = []
    for transcript in per_track:
        words = transcript.words
        for first in range(0, len(words), UTTERANCE_WORDS):
            chunk = words[first : first + UTTERANCE_WORDS]
            utterances.append(
                CombinedUtterance(
                    track_id=transcript.track_id,
                    speaker=transcript.track_id,
                    start=chunk[0].start,
                    end=chunk[-1].end,
                    text=" ".join(word.text for word in chunk),
                )
            )
    utterances.sort(key=lambda row: (row.start, row.track_id))
    return CombinedTranscript(utterances=utterances)


def _dir_bytes(path: Path, *, pattern: str = "*") -> int:
    if not path.is_dir():
        return 0
    return sum(item.stat().st_size for item in path.rglob(pattern) if item.is_file())


def _snapshot_sizes(workspace: Path) -> list[int]:
    folder = workspace / "history" / "snapshots"
    return sorted(item.stat().st_size for item in folder.glob("*.json")) if folder.is_dir() else []


def _sizes(workspace: Path) -> dict[str, int]:
    snapshots = _snapshot_sizes(workspace)
    transcripts = workspace / "transcripts"
    mirror = (
        sum(item.stat().st_size for item in transcripts.glob("*.json"))
        if transcripts.is_dir()
        else 0
    )
    return {
        "project_file_bytes": (workspace / "episode.sharecut").stat().st_size,
        "mirror_bytes": mirror,
        "objects_bytes": _dir_bytes(workspace / "objects"),
        "history_bytes": _dir_bytes(workspace / "history"),
        "snapshot_count": len(snapshots),
        "snapshot_median_bytes": int(statistics.median(snapshots)) if snapshots else 0,
        "snapshot_max_bytes": snapshots[-1] if snapshots else 0,
    }


def _seed_words(project_path: Path, rng: random.Random, words_per_track: int) -> None:
    from podcast_mcp.models.transcript import Transcript
    from podcast_mcp.services.app.workspace import ProjectWorkspace

    ws = ProjectWorkspace.open(project_path)
    with ws.transaction() as project:
        per_track = [
            Transcript(
                track_id=track.id,
                language="en",
                words=_track_words(rng, words_per_track, DURATION_SEC),
            )
            for track in project.timeline.tracks
        ]
        project.transcript_data.per_track = per_track
        project.transcript_data.combined = _combined(per_track)
        ws.save()


def _edits(rng: random.Random, count: int) -> list[tuple[str, Callable[[Any], None]]]:
    """Corrections (one track), cuts (all tracks' words in a range) and comments, in rotation."""
    from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes
    from podcast_mcp.models.editorial import TimelineComment

    edits: list[tuple[str, Callable[[Any], None]]] = []
    for step in range(count):
        kind = ("correct", "cut", "comment")[step % 3]
        if kind == "correct":
            slot = rng.randrange(WORDS_PER_TRACK)
            track_slot = rng.randrange(TRACK_COUNT)

            def correct(project: Any, slot: int = slot, track_slot: int = track_slot) -> None:
                transcript = project.transcript_data.per_track[track_slot]
                word = transcript.words[slot % len(transcript.words)]
                transcript.words[slot % len(transcript.words)] = word.rewritten(
                    "corrected", source="person", keep_evidence=True
                )
                transcript.user_edited = True

            edits.append((f"correct {step}", correct))
        elif kind == "cut":
            start = round(rng.uniform(0, DURATION_SEC - 10), 3)

            def cut(project: Any, start: float = start) -> None:
                ranges = {track.id: [(start, start + 3.0)] for track in project.timeline.tracks}
                apply_source_transcript_removes(project, ranges)

            edits.append((f"cut {step}", cut))
        else:

            def comment(project: Any, step: int = step) -> None:
                project.comments = [
                    *project.comments,
                    TimelineComment(
                        id=f"measure-{step}",
                        body=f"note {step}",
                        author="measure",
                        created_at="2026-01-01T00:00:00+00:00",
                        timeline_start=float(step),
                    ),
                ]

            edits.append((f"comment {step}", comment))
    return edits


def measure(
    out: Path,
    *,
    words_per_track: int = WORDS_PER_TRACK,
    edit_count: int = EDIT_COUNT,
) -> dict[str, Any]:
    """Build, edit and measure one project under ``out`` (a new directory)."""
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    with write_grant(WriteGrantKind.DISPATCHER):
        return _measure(out, words_per_track, edit_count)


def _measure(out: Path, words_per_track: int, edit_count: int) -> dict[str, Any]:
    from podcast_mcp.services.app.workspace import ProjectWorkspace

    rng = random.Random(SEED)
    builder = _load_builder()
    project_path = builder.build_project(
        out,
        duration=DURATION_SEC,
        clip_count=600,
        utterance_count=4000,
        track_count=TRACK_COUNT,
        history_steps=0,
    )
    workspace = project_path.parent
    _seed_words(project_path, rng, words_per_track)
    seeded = _sizes(workspace)

    load_times = []
    for _ in range(LOAD_REPEATS):
        started = time.perf_counter()
        ProjectWorkspace.open(project_path)
        load_times.append(time.perf_counter() - started)

    ws = ProjectWorkspace.open(project_path)
    mutate_times = []
    for label, edit in _edits(rng, edit_count):
        started = time.perf_counter()
        ws.mutate(f"before {label}", f"after {label}", edit)
        mutate_times.append(time.perf_counter() - started)
    edited = _sizes(workspace)

    started = time.perf_counter()
    with ws.transaction():
        ws.save()
    save_seconds = time.perf_counter() - started
    growth = edited["history_bytes"] - seeded["history_bytes"]
    return {
        "words_per_track": words_per_track,
        "tracks": TRACK_COUNT,
        "edits": edit_count,
        "seeded": seeded,
        "after_edits": edited,
        "history_growth_bytes": growth,
        "history_growth_per_edit_bytes": growth // max(edit_count, 1),
        "load_seconds_median": round(statistics.median(load_times), 4),
        "mutate_seconds_median": round(statistics.median(mutate_times), 4),
        "mutate_seconds_max": round(max(mutate_times), 4),
        "plain_save_seconds": round(save_seconds, 4),
    }


def _print(result: dict[str, Any]) -> None:
    for key, value in result.items():
        if isinstance(value, dict):
            print(f"{key}:")
            for inner, number in value.items():
                print(f"  {inner}: {number}")
        else:
            print(f"{key}: {value}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="new output directory (default: a temp dir)")
    parser.add_argument("--keep", action="store_true", help="keep the generated project")
    parser.add_argument("--words-per-track", type=int, default=WORDS_PER_TRACK)
    parser.add_argument("--edits", type=int, default=EDIT_COUNT)
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = parser.parse_args()
    parent = args.out.parent if args.out else Path(tempfile.mkdtemp(prefix="measure-size-"))
    out = args.out or parent / "project"
    try:
        result = measure(out, words_per_track=args.words_per_track, edit_count=args.edits)
    finally:
        if not args.keep and not args.out:
            shutil.rmtree(parent, ignore_errors=True)
    print(json.dumps(result, indent=2) if args.json else "", end="\n" if args.json else "")
    if not args.json:
        _print(result)


if __name__ == "__main__":
    main()
