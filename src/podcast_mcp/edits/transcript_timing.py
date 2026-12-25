"""Exact-recording word timing policy; stored bounds use the source clock."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, NotRequired, cast

from pydantic import BaseModel, ConfigDict, field_serializer
from typing_extensions import TypedDict

from podcast_mcp.engines.off_record import heard_transcript, is_off_record
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.words_revision import set_word
from podcast_mcp.util.coded_error import CodedError, CodedValueError


class TranscriptTimingChangedError(CodedError, ValueError):
    """The source word or its editing context changed before Apply."""

    code = "transcript_timing_changed"


class WordTimingTargetWire(TypedDict):
    """A target on the wire: ``end_word_index`` only for a run."""

    track_id: str
    source_id: str | None
    word_index: int
    end_word_index: NotRequired[int]


@dataclass(frozen=True)
class WordTimingTarget:
    """One word, or with ``end_word_index`` the run of words through it (inclusive)."""

    track_id: str
    source_id: str | None
    word_index: int
    end_word_index: int | None = None

    def __post_init__(self) -> None:
        if self.end_word_index is not None and self.end_word_index < self.word_index:
            raise CodedValueError(
                "A run's last word comes before its first. Pass end_word_index at or after "
                "word_index.",
                code="word_run_reversed",
            )

    @property
    def last_word_index(self) -> int:
        return self.word_index if self.end_word_index is None else self.end_word_index

    @property
    def is_run(self) -> bool:
        return self.last_word_index != self.word_index

    def wire(self) -> WordTimingTargetWire:
        """A one-word target keeps its three-key wire shape; a run adds ``end_word_index``."""
        body = asdict(self)
        if self.end_word_index is None:
            del body["end_word_index"]
        return cast(WordTimingTargetWire, body)


@dataclass(frozen=True)
class WordTimingMedia:
    ref: str
    duration_sec: float | None
    sample_rate: int | None
    cache_key: str
    identity: tuple[object, ...]

    def view(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "duration_sec": self.duration_sec,
            "sample_rate": self.sample_rate,
            "cache_key": self.cache_key,
        }


class WordTimingNeighbor(BaseModel):
    """Field order is the wire key order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    word_index: int
    text: str
    start: float | int
    end: float | int


class WordTimingContext(BaseModel):
    """Field order is the wire key order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target: WordTimingTarget
    expected_token: str
    word: dict[str, Any]
    neighbors: list[WordTimingNeighbor]
    media: dict[str, Any]
    window: dict[str, Any]
    warnings: list[str]
    transcript_gate: bool

    @field_serializer("target")
    def _target_wire(self, target: WordTimingTarget) -> WordTimingTargetWire:
        return target.wire()


class WordTimingChange(BaseModel):
    """Field order is the wire key order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    changed: bool
    context: WordTimingContext


def timing_transcript(project: EpisodeProject, target: WordTimingTarget) -> Transcript:
    matches = [t for t in project.transcripts if t.key == (target.track_id, target.source_id)]
    if len(matches) != 1 or not (
        0 <= target.word_index <= target.last_word_index < len(matches[0].words)
    ):
        raise TranscriptTimingChangedError("This source word changed. Reopen Adjust timing.")
    return matches[0]


def timing_word(transcript: Transcript, target: WordTimingTarget) -> dict[str, Any]:
    """The word, or the run read as one: its words' text, the first start and the last end."""
    first = transcript.words[target.word_index]
    if not target.is_run:
        return first.model_dump(mode="json")
    words = transcript.words[target.word_index : target.last_word_index + 1]
    return {
        "text": " ".join(w.text for w in words),
        "start": first.start,
        "end": words[-1].end,
        "ignored": all(w.ignored for w in words),
    }


def timing_token(transcript: Transcript, target: WordTimingTarget, media: WordTimingMedia) -> str:
    body = {
        "target": target.wire(),
        "words": [w.model_dump(mode="json") for w in transcript.words],
        "media": asdict(media),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, allow_nan=False).encode()).hexdigest()


def timing_warnings(
    words: list[TranscriptWord], target: WordTimingTarget, start: float, end: float
) -> list[str]:
    first, last = target.word_index, target.last_word_index
    what = "These words overlap" if target.is_run else "This word overlaps"
    warnings: list[str] = []
    if first and start < words[first - 1].end:
        warnings.append(f"{what} the previous word.")
    if last + 1 < len(words) and end > words[last + 1].start:
        warnings.append(f"{what} the next word.")
    return warnings


def word_timing_context(
    project: EpisodeProject, target: WordTimingTarget, media: WordTimingMedia
) -> WordTimingContext:
    transcript = timing_transcript(project, target)
    word = timing_word(transcript, target)
    first, last = target.word_index, target.last_word_index
    start = max(0.0, min(word["start"], word["end"]) - 1.0)
    end = max(start + 1.0, word["start"], word["end"]) + 1.0
    if media.duration_sec is not None:
        end = min(end, media.duration_sec)
        start = min(start, max(0.0, end - 1.0))
    track = project.track_by_id(target.track_id)
    return WordTimingContext(
        target=target,
        expected_token=timing_token(transcript, target, media),
        word=word,
        neighbors=[
            WordTimingNeighbor(word_index=i, text=w.text, start=w.start, end=w.end)
            for i, w in enumerate(
                heard_transcript(project, transcript).words[max(0, first - 3) : last + 4],
                start=max(0, first - 3),
            )
            if not is_off_record(w)
        ],
        media=media.view(),
        window={"start": start, "end": end},
        warnings=timing_warnings(transcript.words, target, word["start"], word["end"]),
        transcript_gate=bool(track and track.debleed is not None and not track.debleed_disabled),
    )


def validate_word_timing(
    project: EpisodeProject,
    target: WordTimingTarget,
    media: WordTimingMedia,
    expected_token: str,
    start: float,
    end: float,
) -> bool:
    transcript = timing_transcript(project, target)
    if timing_token(transcript, target, media) != expected_token:
        raise TranscriptTimingChangedError(
            "The transcript or recording changed. Reopen Adjust timing before saving."
        )
    if not math.isfinite(start) or not math.isfinite(end):
        raise CodedValueError(
            "Word times must be finite source seconds. Pass finite start and end seconds.",
            code="word_time_not_finite",
        )
    if media.duration_sec is None:
        raise CodedValueError(
            "Recording duration is unavailable. Wait for its waveform, then reopen Adjust timing.",
            code="recording_duration_unavailable",
        )
    minimum = 1 / media.sample_rate if media.sample_rate else 1e-6
    if start < 0 or end > media.duration_sec or end - start < minimum - 1e-12:
        raise CodedValueError(
            "Word timing must have a positive span within this recording.",
            code="word_timing_invalid",
        )
    first = transcript.words[target.word_index]
    last = transcript.words[target.last_word_index]
    # Only an edge that moves is held to its limit, so a run whose edge word is shorter than
    # a sample can still have its other edge moved.
    start_crosses = start != first.start and start > first.end - minimum + 1e-12
    end_crosses = end != last.end and end < last.start + minimum - 1e-12
    if target.is_run and (start_crosses or end_crosses):
        raise CodedValueError(
            "A run's start must stay before its first word ends, and its end after its "
            "last word starts. Move the inner words one at a time.",
            code="word_run_timing_invalid",
        )
    return first.start != start or last.end != end


def apply_word_timing(
    project: EpisodeProject, target: WordTimingTarget, start: float, end: float
) -> None:
    """Retime the word, or a run's outer edges: its first start and last end; inner bounds stay."""
    transcript = timing_transcript(project, target)
    if not target.is_run:
        _retime(transcript, target.word_index, start, end)
    else:
        first = transcript.words[target.word_index]
        last = transcript.words[target.last_word_index]
        if first.start != start:
            _retime(transcript, target.word_index, start, first.end)
        if last.end != end:
            _retime(transcript, target.last_word_index, last.start, end)
    transcript.silence_filter_fingerprint = None
    transcript.user_edited = True


def _retime(transcript: Transcript, index: int, start: float, end: float) -> None:
    word = transcript.words[index]
    fields: dict[str, Any] = {
        "alignment_score": None,
        "suspect_hallucination": False,
    }
    if not word.audibility_locked and not word.ignored:
        fields.update(
            suppressed=False,
            audibility_status=None,
            dominant_track=None,
            speaker_match_track=None,
            speaker_match_score=None,
        )
    edited = word.model_copy(update=fields)
    edited.retime(start, end, by_person=True)
    set_word(transcript, index, edited)
