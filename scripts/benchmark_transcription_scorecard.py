"""Score the production transcription step on an explicitly referenced fixture."""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import bundled_defaults
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.transcribe import forced_alignment_succeeded
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import MediaAsset, Track
from podcast_mcp.models.transcript import Transcript, TranscriptWord
from podcast_mcp.pipeline.steps import transcribe_tracks
from podcast_mcp.project.transcript_context import load_transcript_context
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.wer import (
    WerResult,
    accuracy_for_track,
    tokens_from_text,
    tokens_from_words,
    word_error_rate,
)


@dataclass(frozen=True)
class VocabularyScore:
    term: str
    reference_occurrences: int
    hypothesis_occurrences: int
    status: str


@dataclass(frozen=True)
class TrackScore:
    track: str
    full_track_wer: WerResult | None
    windowed_wer: WerResult | None
    vocabulary: list[VocabularyScore]
    alignment: dict[str, Any] | None
    error: str | None


def _count_term(tokens: list[str], term: list[str]) -> int:
    return sum(tokens[i : i + len(term)] == term for i in range(len(tokens) - len(term) + 1))


def _vocabulary_scores(
    terms: list[str], reference: list[str], hypothesis: list[str]
) -> list[VocabularyScore]:
    scores = []
    for term in terms:
        tokens = tokens_from_text(term)
        if not tokens:
            continue
        expected = _count_term(reference, tokens)
        actual = _count_term(hypothesis, tokens)
        if expected == 0:
            status = "absent_from_reference"
        elif actual < expected:
            status = "missed"
        else:
            status = "present"
        scores.append(VocabularyScore(term, expected, actual, status))
    return scores


def _score_track(
    track_id: str,
    transcript: Transcript | None,
    reference: list[TranscriptWord],
    terms: list[str],
    *,
    alignment_requested: bool,
    alignment: dict[str, Any] | None,
) -> TrackScore:
    if transcript is None:
        return TrackScore(track_id, None, None, [], alignment, "transcript missing")
    if alignment_requested and not (alignment and forced_alignment_succeeded(alignment)):
        return TrackScore(track_id, None, None, [], alignment, "forced alignment did not run")
    reference_tokens = tokens_from_words(reference)
    hypothesis_tokens = tokens_from_words(transcript.words)
    return TrackScore(
        track_id,
        word_error_rate(reference_tokens, hypothesis_tokens),
        accuracy_for_track(track_id=track_id, reference_words=reference, hypothesis=transcript),
        _vocabulary_scores(terms, reference_tokens, hypothesis_tokens),
        alignment,
        None,
    )


def _scratch_project(
    workspace: Path, fixture: Path, tracks: list[tuple[str, Path]]
) -> EpisodeProject:
    project = EpisodeProject.create("Transcript accuracy", str(workspace))
    project.ensure_dirs()
    for filename in ("show_glossary.yaml", "transcript_context.yaml"):
        source = fixture / filename
        if source.is_file():
            shutil.copyfile(source, workspace / filename)
    for track_id, source in tracks:
        raw = project.raw_dir() / source.name
        shutil.copyfile(source, raw)
        probe = probe_media(raw)
        if probe is None or probe.duration_sec <= 0:
            raise ValueError(f"Unreadable audio for track {track_id!r}")
        project.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                media=MediaAsset(
                    path=str(raw.relative_to(workspace)),
                    duration_sec=probe.duration_sec,
                    sample_rate=probe.sample_rate,
                    channels=probe.channels,
                ),
            )
        )
    return project


def _run_mode(
    fixture: Path,
    tracks: list[tuple[str, Path]],
    reference: dict[str, list[TranscriptWord]],
    *,
    alignment_requested: bool,
) -> dict[str, Any]:
    defaults = bundled_defaults()
    defaults["transcribe"]["forced_alignment"]["enabled"] = alignment_requested
    report: dict[str, Any] = {
        "alignment_requested": alignment_requested,
        "transcribe": defaults["transcribe"],
        "alignment": None,
        "tracks": [],
        "complete": False,
        "error": None,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="transcription-scorecard-") as temp:
            project = _scratch_project(Path(temp) / "episode", fixture, tracks)
            context = load_transcript_context(project.workspace_path())
            terms = list(dict.fromkeys([*context.terms, *context.guest_names]))
            report["vocabulary"] = {
                "terms": terms,
                "prompt_enabled": context.initial_prompt_enabled(),
                "prompt_vocabulary_truncated": context.initial_prompt_vocabulary_truncated(),
            }
            transcribe_tracks(project, defaults)
            timing = load_json_object(project.artifacts_dir() / "transcript_timing.json")
            if timing is None:
                raise ValueError("Missing production timing report")
            alignment = timing["forced_alignment"]
            report["alignment"] = alignment
            if (
                alignment["requested"] != alignment_requested
                or alignment["enabled"] != alignment_requested
            ):
                raise ValueError("Production alignment mode did not match the request")
            by_track = {job["track_id"]: job for job in alignment["jobs"]}
            transcripts = {t.track_id: t for t in project.transcripts if t.source_id is None}
            scores = [
                _score_track(
                    track_id,
                    transcripts.get(track_id),
                    reference[track_id],
                    terms,
                    alignment_requested=alignment_requested,
                    alignment=by_track.get(track_id),
                )
                for track_id, _ in tracks
            ]
            report["tracks"] = [asdict(score) for score in scores]
            report["complete"] = all(score.error is None for score in scores)
    except Exception as exc:
        report["error"] = str(exc)
    return report


def run_scorecard(
    fixture: Path,
    tracks: list[tuple[str, Path]],
    reference: dict[str, list[TranscriptWord]],
    *,
    reference_source: str,
    reference_label: str,
    output: Path,
) -> int:
    if not tracks:
        raise ValueError("No raw audio tracks found")
    if set(reference) != {track_id for track_id, _ in tracks}:
        raise ValueError("Reference track IDs must exactly match the raw audio tracks")
    for track_id, audio in tracks:
        if not audio.is_file():
            raise ValueError(f"Missing audio for track {track_id!r}")
        words = reference.get(track_id, [])
        if not tokens_from_words(words):
            raise ValueError(f"Missing or empty reference for track {track_id!r}")
        if any(word.end <= word.start for word in words):
            raise ValueError(f"Reference contains untimed words for track {track_id!r}")

    report: dict[str, Any] = {
        "created_at": datetime.now(UTC).isoformat(),
        "fixture": str(fixture),
        "reference_source": reference_source,
        "reference_label": reference_label,
        "default_config": "bundled",
        "host": host_platform.current().name,
        "backend": host_platform.current().transcription,
        "inputs": [
            {"track": track_id, "audio_sha256": sha256_file(audio)} for track_id, audio in tracks
        ],
        "runs": [
            _run_mode(fixture, tracks, reference, alignment_requested=False),
            _run_mode(fixture, tracks, reference, alignment_requested=True),
        ],
    }
    report["complete"] = all(run["complete"] for run in report["runs"])
    write_json_atomic(output, report)
    print(f"Wrote {output}")
    return 0 if report["complete"] else 1
