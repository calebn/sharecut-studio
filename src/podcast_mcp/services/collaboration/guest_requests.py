"""Pydantic request bodies shared between the guest HTTP twins and guest MCP tools.

Kept in ``services.collaboration`` (rather than ``gui.schemas``) so ``services.remote_mcp``
never reaches up into an adapter layer. Every model inherits ``GuestRequest`` (``extra="forbid"``)
and never takes a host filesystem path.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator

from podcast_mcp.feed.model import FeedEdit
from podcast_mcp.project.transcript_context import (
    VOCABULARY_MAX_ENTRIES,
    VOCABULARY_MAX_ENTRY_CHARS,
)
from podcast_mcp.services.document_sync import COMMENT_BODY_MAX, TranscriptReplacementOptions
from podcast_mcp.services.pipeline import STEP_NAMES
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.plain_text import (
    PlainText,
    is_disallowed_plain_text_char,
    require_plain_term,
    require_plain_text,
)
from podcast_mcp.util.text import has_meaningful_text


class GuestRequest(BaseModel):
    """Base for the guest request bodies that carry fields of their own: unknown fields are
    refused. Document commands use their typed payloads instead."""

    model_config = {"extra": "forbid"}


GUEST_NOTE_MAX_CHARS = 500
GUEST_SEARCH_MAX_CHARS = 200
GUEST_SEARCH_MAX_WORDS = 20
GUEST_ID_MAX_CHARS = 200
GUEST_STEP_NAME_MAX_CHARS = 64
GUEST_MAX_SPEAKERS = 8
GUEST_SPEAKER_NAME_MAX_CHARS = 80
GUEST_ENROLLMENT_SPANS_MAX = 16
GUEST_ENROLLMENT_SECONDS_PER_SPEAKER = 600.0
GUEST_ENROLLMENT_SECONDS_TOTAL = 1800.0

_ALL_GUEST_STEPS = list(dict.fromkeys(STEP_NAMES))
_RUNNABLE_GUEST_STEPS = [s for s in _ALL_GUEST_STEPS if s != "export_deliverables"]
# Validate length at the boundary while advertising STEP_NAMES in JSON/OpenAPI schemas;
# unknown step names still pass through to ``check_steps`` for owner-parity error codes.
GuestRunnableStepName = Annotated[
    str,
    Field(max_length=GUEST_STEP_NAME_MAX_CHARS, json_schema_extra={"enum": _RUNNABLE_GUEST_STEPS}),
]
GuestStepName = Annotated[
    str,
    Field(max_length=GUEST_STEP_NAME_MAX_CHARS, json_schema_extra={"enum": _ALL_GUEST_STEPS}),
]


def _plain_text(text: str) -> str:
    """Refuse control characters, bidi overrides, and invisible format characters."""
    return require_plain_text(text)


def _plain_term(term: str) -> str:
    """A vocabulary term or guest name is one line; the ends are trimmed, as the service does."""
    return require_plain_term(term)


VocabularyEntry = Annotated[
    str, Field(max_length=VOCABULARY_MAX_ENTRY_CHARS), AfterValidator(_plain_term)
]
GuestNote = Annotated[str, Field(max_length=GUEST_NOTE_MAX_CHARS), AfterValidator(_plain_text)]
TranscriptFormat = Literal["txt", "md", "readable.txt", "srt", "vtt"]
DEFAULT_TRANSCRIPT_EXPORT_FORMATS: tuple[TranscriptFormat, ...] = ("md", "srt")


class FeedGuestEditRequest(GuestRequest):
    """One show-level edit from an Editor share; the share link names the episode."""

    edit: FeedEdit


class GuestPipelineRunRequest(GuestRequest):
    """Which steps an Editor share starts; the host's working-set config decides the rest."""

    from_step: GuestRunnableStepName | None = None
    only_step: GuestRunnableStepName | None = None
    skip_steps: list[GuestStepName] | None = Field(default=None, max_length=len(STEP_NAMES))
    force_transcribe: bool = False
    retime_words: bool = False


class GuestExportRequest(GuestRequest):
    """Which deliverables an Editor share exports; each name is a format the host fixes."""

    formats: list[Literal["mp3", "flac", "m4a"]] | None = Field(
        default=None, min_length=1, max_length=3
    )

    @field_validator("formats")
    @classmethod
    def _distinct(cls, formats: list[str] | None) -> list[str] | None:
        if formats is not None and len(set(formats)) != len(formats):
            raise ValueError("formats must not repeat")
        return formats


class GuestJobRequest(GuestRequest):
    """Which of the share's jobs a guest MCP job tool reads or cancels."""

    job_id: str = Field(min_length=1, max_length=GUEST_ID_MAX_CHARS)


class GuestEditImpactRequest(GuestRequest):
    """Whether an Editor share's edit impact read answers as Markdown text instead of fields."""

    markdown: bool = False


class GuestSocialClipsRequest(GuestRequest):
    """Which of the project's social clip candidates an Editor share lists."""

    approved: bool | None = None
    review_required: bool | None = None


class GuestVocabularyPutRequest(GuestRequest):
    """Save the project's vocabulary from an Editor share; the share names the project."""

    terms: list[VocabularyEntry] = Field(max_length=VOCABULARY_MAX_ENTRIES)
    guest_names: list[VocabularyEntry] = Field(max_length=VOCABULARY_MAX_ENTRIES)
    base_revision: str | None = Field(max_length=64)


class GuestRefineDoneRequest(GuestRequest):
    """Mark the transcript checked; the share, not the body, says who did it."""

    notes: GuestNote | None = None
    expected_fingerprint: str | None = Field(default=None, max_length=64)


class GuestRefineWaiveRequest(GuestRequest):
    """Waive the transcript check; the share, not the body, says who did it."""

    reason: GuestNote = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, reason: str) -> str:
        if not reason.strip():
            raise ValueError("reason must not be blank")
        return reason


class GuestReplacementPreviewRequest(GuestRequest, TranscriptReplacementOptions):
    """Preview a find-and-replace on the share's transcript; the search is shorter than the host's."""

    search: PlainText = Field(min_length=1, max_length=GUEST_SEARCH_MAX_CHARS)

    @field_validator("search")
    @classmethod
    def _few_words(cls, search: str) -> str:
        if len(search.split()) > GUEST_SEARCH_MAX_WORDS:
            raise ValueError("search has too many words")
        return search


class GuestWordTimingTarget(GuestRequest):
    track_id: str = Field(min_length=1, max_length=200)
    source_id: str | None = Field(..., min_length=1, max_length=200)
    word_index: int = Field(ge=0)


class GuestExpectedTimingWord(GuestRequest):
    text: PlainText = Field(max_length=200)
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)


class GuestWordTimingContextRequest(GuestRequest):
    target: GuestWordTimingTarget
    expected_word: GuestExpectedTimingWord


class GuestTranscriptExportRequest(GuestRequest):
    """Write or preview the share's transcript files; each name is a format the host fixes."""

    formats: list[TranscriptFormat] = Field(
        default=list(DEFAULT_TRANSCRIPT_EXPORT_FORMATS), min_length=1, max_length=5
    )
    dry_run: bool = False
    with_text: bool = False

    @field_validator("formats")
    @classmethod
    def _distinct(cls, formats: list[str]) -> list[str]:
        if len(set(formats)) != len(formats):
            raise ValueError("formats must not repeat")
        return formats


def _visible_speaker_name(name: str) -> str:
    if (
        not has_meaningful_text(name)
        or any(is_disallowed_plain_text_char(c, allow_newlines=False) for c in name)
        or any(unicodedata.category(c).startswith("C") and c not in "\u200c\u200d" for c in name)
    ):
        raise CodedValueError(
            "a name needs visible text and no control characters", code="invalid_request"
        )
    return name


SpeakerName = Annotated[
    str,
    Field(min_length=1, max_length=GUEST_SPEAKER_NAME_MAX_CHARS),
    AfterValidator(_visible_speaker_name),
]
EnrollmentSpans = Annotated[
    list[tuple[float, float]], Field(min_length=1, max_length=GUEST_ENROLLMENT_SPANS_MAX)
]


def _merged(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


class GuestSpeakerSplitRequest(GuestRequest):
    """Split one of the share's tracks into a lane per speaker; spans are source seconds."""

    track_id: str = Field(min_length=1, max_length=GUEST_ID_MAX_CHARS)
    speaker_count: int = Field(ge=2, le=GUEST_MAX_SPEAKERS)
    names: list[SpeakerName] | None = Field(default=None, max_length=GUEST_MAX_SPEAKERS)
    enrollment: dict[SpeakerName, EnrollmentSpans] | None = Field(
        default=None, max_length=GUEST_MAX_SPEAKERS
    )

    @field_validator("enrollment")
    @classmethod
    def _bounded_samples(
        cls, value: dict[str, list[tuple[float, float]]] | None
    ) -> Mapping[str, list[tuple[float, float]]] | None:
        """Overlapping spans merge, so a speaker's samples cost what they cover, once."""
        merged: dict[str, list[tuple[float, float]]] = {}
        for name, spans in (value or {}).items():
            if not all(0 <= start < end < float("inf") for start, end in spans):
                raise ValueError(f"{name}: each span needs 0 <= start < end")
            merged[name] = _merged(spans)
            if (
                sum(end - start for start, end in merged[name])
                > GUEST_ENROLLMENT_SECONDS_PER_SPEAKER
            ):
                raise ValueError(f"{name}: voice samples are over the length allowed")
        total = sum(end - start for spans in merged.values() for start, end in spans)
        if total > GUEST_ENROLLMENT_SECONDS_TOTAL:
            raise ValueError("voice samples are over the length allowed")
        return merged or value


class GuestSpeakerMoveLaneSpanRequest(GuestRequest):
    """Move a timeline range between two lanes of one speaker split."""

    from_lane: str = Field(min_length=1, max_length=GUEST_ID_MAX_CHARS)
    to_lane: str = Field(min_length=1, max_length=GUEST_ID_MAX_CHARS)
    timeline_start: float = Field(allow_inf_nan=False)
    timeline_end: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def _forward(self) -> Self:
        if self.timeline_end <= self.timeline_start:
            raise ValueError("the range must end after it starts")
        return self


class ShareActionDoneRequest(GuestRequest):
    """Guest HTTP twin for MCP guest_set_action_done (no project path)."""

    done: bool = True
    by: str = Field(default="guest", max_length=GUEST_ID_MAX_CHARS)


_CLIENT_POST_ID_PATTERN = r"^[0-9a-f]{32}$"


class ShareCommentRequest(GuestRequest):
    timeline_spans: list[dict[str, float]] | None = Field(default=None, max_length=1000)
    body: PlainText = Field(max_length=COMMENT_BODY_MAX)
    author: str = Field(max_length=GUEST_ID_MAX_CHARS)
    timeline_start: float
    timeline_end: float | None = None
    edit_decision_id: str | None = None
    track_ids: list[str] | None = None
    times_head_id: str | None = Field(
        default=None,
        max_length=GUEST_ID_MAX_CHARS,
        description="The History head that the times were read at. Edits made since take them along.",
    )
    comment_id: str | None = Field(
        default=None,
        pattern=_CLIENT_POST_ID_PATTERN,
        description="A repeat of this key returns the comment it already made.",
    )


class ShareReplyRequest(GuestRequest):
    body: PlainText = Field(max_length=COMMENT_BODY_MAX)
    author: str = Field(max_length=GUEST_ID_MAX_CHARS)
    reply_id: str | None = Field(
        default=None,
        pattern=_CLIENT_POST_ID_PATTERN,
        description="A repeat of this key returns the reply it already made.",
    )
    times_head_id: str | None = Field(
        default=None,
        max_length=GUEST_ID_MAX_CHARS,
        description="The History head that the times in it were read at, as for a comment.",
    )
