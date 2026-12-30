"""Transcript word and bleed suppression document-command payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from podcast_mcp.services.document_sync.payloads_fields import EXPECTED_TEXT_DESCRIPTION
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope
from podcast_mcp.util.plain_text import PlainText, require_plain_text
from podcast_mcp.util.text import has_meaningful_text


class WordKeyItem(BaseModel):
    track_id: str
    source_id: str | None = None
    word_index: int = Field(ge=0)

    @model_serializer(mode="wrap")
    def _keep_source_id_absent(self, handler: SerializerFunctionWrapHandler) -> Mapping[str, Any]:
        out = handler(self)
        if "source_id" not in self.model_fields_set:
            out.pop("source_id", None)
        return out


class SuppressBleedPayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    words: list[WordKeyItem] | None = Field(
        default=None, description="Limit to these word keys; omit for every bleed word in scope."
    )
    exclude_words: list[WordKeyItem] | None = None
    start_sec: float | None = None
    end_sec: float | None = None


class SuppressLowAudibilityPayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    words: list[WordKeyItem] | None = Field(
        default=None, description="Limit to these word keys; omit for every low-audibility word."
    )


class TranscriptReplacementOptions(BaseModel):
    search: PlainText = Field(min_length=1, max_length=500)
    replacement: PlainText = Field(min_length=1, max_length=500)
    match_case: bool = False


class ReplaceTranscriptMatchesPayload(TranscriptReplacementOptions):
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    only: StrictInt | None = Field(
        default=None,
        description=(
            "Replace only the match at this 0-based position in the preview's matches. "
            "Omit to replace every match. A position outside the preview is refused with "
            "replacement_match_out_of_range."
        ),
    )


_SOURCE_ID_DESCRIPTION = (
    "The recording whose words word_index counts. Required on a track recorded as several "
    "takes (refused with word_source_required); optional on a track with one transcript."
)


class _CorrectionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
        exclude_if=lambda value: value is None,
    )
    expected_text: str | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
        exclude_if=lambda value: value is None,
    )


class WordCorrectionItem(_CorrectionItem):
    word_index: int
    text: str


class PhraseCorrectionItem(_CorrectionItem):
    start_word_index: int
    end_word_index: int
    text: str


class ApplyTranscriptCleanupPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str
    words: list[WordCorrectionItem] | None = None
    phrases: list[PhraseCorrectionItem] | None = None


class PrecorrectTranscriptPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VerifyTranscriptPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str
    corrections: list[WordCorrectionItem]


class CorrectTranscriptWordPayload(BaseModel):
    track_id: str
    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
    )
    word_index: int
    text: str = Field(
        min_length=1,
        description="Correction text containing at least one visible character.",
    )
    expected_text: PlainText | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
    )

    @field_validator("text")
    @classmethod
    def _text_contains_visible_content(cls, value: str) -> str:
        if not has_meaningful_text(value):
            raise ValueError("correction text must not be empty")
        return require_plain_text(value)


class CorrectTranscriptPhrasePayload(BaseModel):
    track_id: str
    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
    )
    start_word_index: int
    end_word_index: int
    text: str
    expected_text: str | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
    )


class WordTimingTargetPayload(BaseModel):
    track_id: str = Field(min_length=1)
    source_id: str | None = Field(..., min_length=1)
    word_index: int = Field(ge=0)
    end_word_index: int | None = Field(
        None,
        ge=0,
        exclude_if=lambda end: end is None,
        description="Last word of a run (inclusive): moves only its first start and last end.",
    )

    @model_validator(mode="after")
    def _run_ends_after_start(self) -> WordTimingTargetPayload:
        if self.end_word_index is not None and self.end_word_index < self.word_index:
            raise ValueError("end_word_index must not be before word_index")
        return self


class SetTranscriptWordTimingPayload(BaseModel):
    target: WordTimingTargetPayload
    expected_token: str = Field(min_length=1)
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)


class LabelSpeakerWindowPayload(BaseModel):
    """Label the words of one track that overlap ``start_sec``..``end_sec`` with their speaker."""

    track_id: str = Field(min_length=1)
    start_sec: float = Field(ge=0, allow_inf_nan=False)
    end_sec: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> LabelSpeakerWindowPayload:
        if self.end_sec <= self.start_sec:
            raise ValueError("end_sec must be after start_sec")
        return self


class SetTranscriptWordSuppressedPayload(BaseModel):
    track_id: str
    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
    )
    word_index: int
    suppressed: bool
    expected_text: str | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
    )


class SetTranscriptWordAutomaticPayload(BaseModel):
    track_id: str
    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
    )
    word_index: int
    expected_text: str | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
    )


class SetTranscriptWordsIgnoredPayload(BaseModel):
    track_id: str
    source_id: str | None = Field(
        default=None,
        min_length=1,
        description=_SOURCE_ID_DESCRIPTION,
    )
    start_word_index: int = Field(ge=0)
    end_word_index: int = Field(ge=0)
    ignored: bool
    expected_text: str | None = Field(
        default=None,
        description=EXPECTED_TEXT_DESCRIPTION,
    )


class SuppressBleedCommand(DocumentCommandEnvelope):
    type: Literal["SuppressBleed"] = "SuppressBleed"
    payload: SuppressBleedPayload


class SuppressLowAudibilityCommand(DocumentCommandEnvelope):
    type: Literal["SuppressLowAudibility"] = "SuppressLowAudibility"
    payload: SuppressLowAudibilityPayload


class ReplaceTranscriptMatchesCommand(DocumentCommandEnvelope):
    type: Literal["ReplaceTranscriptMatches"] = "ReplaceTranscriptMatches"
    payload: ReplaceTranscriptMatchesPayload


class ApplyTranscriptCleanupCommand(DocumentCommandEnvelope):
    type: Literal["ApplyTranscriptCleanup"] = "ApplyTranscriptCleanup"
    payload: ApplyTranscriptCleanupPayload


class PrecorrectTranscriptCommand(DocumentCommandEnvelope):
    type: Literal["PrecorrectTranscript"] = "PrecorrectTranscript"
    payload: PrecorrectTranscriptPayload


class VerifyTranscriptCommand(DocumentCommandEnvelope):
    type: Literal["VerifyTranscript"] = "VerifyTranscript"
    payload: VerifyTranscriptPayload


class CorrectTranscriptWordCommand(DocumentCommandEnvelope):
    type: Literal["CorrectTranscriptWord"] = "CorrectTranscriptWord"
    payload: CorrectTranscriptWordPayload


class CorrectTranscriptPhraseCommand(DocumentCommandEnvelope):
    type: Literal["CorrectTranscriptPhrase"] = "CorrectTranscriptPhrase"
    payload: CorrectTranscriptPhrasePayload


class SetTranscriptWordTimingCommand(DocumentCommandEnvelope):
    type: Literal["SetTranscriptWordTiming"] = "SetTranscriptWordTiming"
    payload: SetTranscriptWordTimingPayload


class LabelSpeakerWindowCommand(DocumentCommandEnvelope):
    type: Literal["LabelSpeakerWindow"] = "LabelSpeakerWindow"
    payload: LabelSpeakerWindowPayload


class SetTranscriptWordSuppressedCommand(DocumentCommandEnvelope):
    type: Literal["SetTranscriptWordSuppressed"] = "SetTranscriptWordSuppressed"
    payload: SetTranscriptWordSuppressedPayload


class SetTranscriptWordAutomaticCommand(DocumentCommandEnvelope):
    type: Literal["SetTranscriptWordAutomatic"] = "SetTranscriptWordAutomatic"
    payload: SetTranscriptWordAutomaticPayload


class SetTranscriptWordsIgnoredCommand(DocumentCommandEnvelope):
    type: Literal["SetTranscriptWordsIgnored"] = "SetTranscriptWordsIgnored"
    payload: SetTranscriptWordsIgnoredPayload
