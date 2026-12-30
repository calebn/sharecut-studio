from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator

from podcast_mcp.models import comment_anchors as _ca
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.models.comment_parts import CommentActionItem, CommentReply
from podcast_mcp.models.deliver_skip import (
    DeliverSkipOutput,
    clean_deliver_skip,
    omit_empty_deliver_skip,
)
from podcast_mcp.models.edit_inverses import (
    ClearExtractedBed,
    RejoinSplit,
    RestoreDebleed,
    RestoreGateFill,
    RestoreTrackLevels,
)
from podcast_mcp.models.pending_ops import (
    ChapterProposal,
    CommandProposal,
    DuckingProposal,
    EditTimebase,
    EnvelopeProposal,
    command_proposal_matches_type,
)
from podcast_mcp.models.project_format import serialize_edit_triage
from podcast_mcp.models.review_mix import ReviewMixVersion
from podcast_mcp.models.session_records import (
    RecordSessionRecord,
    SessionSuggestion,
    SoundActionRecord,
    SpeakerSplit,
)
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.timeline import (
    AutomationEnvelope,
    AutomationPoint,
    ChapterMarker,
    Clip,
    ClipJoinMode,
    ProcessingChain,
)
from podcast_mcp.models.video import Overlay, Shot


class EditDecisionType(StrEnum):
    REMOVE = "remove"
    MUTE = "mute"
    # Blade / razor: start == end is the cut time; timebase is usually timeline.
    SPLIT = "split"
    ADD_CHAPTER = "add_chapter"
    APPLY_DUCKING = "apply_ducking"
    SET_ENVELOPE = "set_envelope"
    COMMAND = "command"


class CutIntent(StrEnum):
    PROGRAMMATIC = "programmatic"
    HUMAN_BOUNDARIES = "human_boundaries"


class ProposalOrigin(StrEnum):
    PROGRAMMATIC = "programmatic"
    HUMAN = "human"


class EditMode(StrEnum):
    """What a trim, delete, cut or paste does to the time after it.

    ``ripple`` closes or opens time on every dialogue track (and the edited track),
    so speakers stay in sync. ``gap`` leaves silence or overwrites in place and moves
    nothing else.
    """

    RIPPLE = "ripple"
    GAP = "gap"


class RangeInterval(BaseModel):
    model_config = {"extra": "forbid", "frozen": True}

    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _ordered(self) -> RangeInterval:
        if self.end <= self.start:
            raise ValueError("range end must be after start")
        return self


class ExactRangeTarget(BaseModel):
    model_config = {"extra": "forbid", "frozen": True}

    kind: Literal["exact_range"] = "exact_range"
    intervals: list[RangeInterval] = Field(min_length=1, max_length=1000)
    track_ids: list[str] = Field(min_length=1, max_length=1000)
    clips: list[Clip] = Field(max_length=10000)
    media_seals: dict[str, str]

    @model_validator(mode="after")
    def _canonical(self) -> ExactRangeTarget:
        if len(set(self.track_ids)) != len(self.track_ids) or any(not t for t in self.track_ids):
            raise ValueError("range track IDs must be nonempty and unique")
        if any(a.end >= b.start for a, b in zip(self.intervals, self.intervals[1:], strict=False)):
            raise ValueError("range intervals must be ordered and disjoint")
        return self


class CutSpeechWord(BaseModel):
    """One transcript word a ripple would cut, on the timeline clock."""

    model_config = {"frozen": True}

    text: str
    timeline_start: float = Field(allow_inf_nan=False)
    timeline_end: float = Field(allow_inf_nan=False)


class CutSpeechTrack(BaseModel):
    """Another track's speech inside a ripple's removed span.

    ``words`` are its unsuppressed transcript words there. ``sound_spans`` are spans
    where its own sound is speech-level with no such word (own-sound evidence).
    """

    model_config = {"frozen": True}

    track_id: str
    speaker: str
    words: list[CutSpeechWord] = Field(default_factory=list)
    sound_spans: list[RangeInterval] = Field(default_factory=list)


class CutSpeech(BaseModel):
    """The other tracks' speech a ripple removes, on the timeline clock."""

    model_config = {"frozen": True}

    spans: list[RangeInterval] = Field(min_length=1)
    tracks: list[CutSpeechTrack] = Field(min_length=1)


class BoundPadLane(BaseModel):
    """One lane's room-tone pick for a pending pad, held so that every preview and approve plays it.

    ``start``/``end`` are the source span the fill plays: the track's own recording
    (``kind`` ``own``), its recorded bed or a synthesised file (``source_id``, and for
    ``synth`` the file's ``rel_path`` and ``file_sec``). ``near_sec``, ``near_source_id`` and
    ``request_sec`` are the seam and request the pick answered, ``seed_sec`` orders its tiles,
    and ``digest`` names the room-tone inputs it read (``edits/pad_binding.py``).
    """

    model_config = {"extra": "forbid", "frozen": True}

    kind: Literal["own", "bed", "synth"]
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    near_sec: float = Field(allow_inf_nan=False)
    near_source_id: str | None = None
    request_sec: float = Field(allow_inf_nan=False)
    seed_sec: float = Field(allow_inf_nan=False)
    digest: str
    source_id: str | None = None
    rel_path: str | None = None
    file_sec: float | None = Field(default=None, allow_inf_nan=False)
    rms_db: float | None = Field(default=None, allow_inf_nan=False)
    speech_prob: float | None = Field(default=None, allow_inf_nan=False)
    bed_failure: str | None = None
    bed_rejected_checks: list[str] = Field(default_factory=list)


class BoundPad(BaseModel):
    """The room tone a pending padded cut plays on each lane, bound to the edit as it was bound.

    ``geometry`` names the edit fields the pick depended on. A binding whose geometry no
    longer matches its edit, or whose lane no longer matches what the apply would ask,
    is not used (``edits/pad_binding.py``).
    """

    model_config = {"extra": "forbid", "frozen": True}

    geometry: str
    lanes: dict[str, BoundPadLane] = Field(default_factory=dict)


class EditDecision(BaseModel):
    id: str
    track_id: str | None = None
    type: EditDecisionType = EditDecisionType.REMOVE
    start: float
    end: float
    crossfade_ms: int = 10
    reason: str | None = None
    author: str | None = None
    queued_under: AgentReview | None = None
    review_required: bool = False
    applied: bool = True
    cut_confidence: float | None = None
    boundary_mode: str | None = None
    replace_gap_sec: float | None = None  # paced pad inserted at ripple join (room_tone/silence)
    next_burst_sec: float | None = None  # source time of post-pad plosive burst onset
    scope: str = "session"  # "session" ripple vs "track" punch silence hole
    cut_speech: CutSpeech | None = None  # peer speech removed by suggested session ripple
    track_ids: list[str] | None = None  # multi-track ops (split); None uses [track_id]
    timebase: str = EditTimebase.SOURCE
    source_id: str | None = None
    source_timeline_span: RangeInterval | None = None
    exact_range: ExactRangeTarget | None = None
    proposal_origin: ProposalOrigin = ProposalOrigin.PROGRAMMATIC
    boundary_intent: CutIntent = CutIntent.PROGRAMMATIC
    bound_pad: BoundPad | None = None  # bound room-tone fill for pending padded cut (#3600)
    chapter_proposal: ChapterProposal | None = None
    ducking_proposal: DuckingProposal | None = None
    envelope_proposal: EnvelopeProposal | None = None
    command_proposal: CommandProposal | None = None
    triage_rationale: str | None = None
    triage_source: Literal["agent", "human"] | None = None
    _serialize_triage = model_serializer(mode="wrap")(
        lambda self, handler: serialize_edit_triage(self, handler)
    )
    _command_proposal_matches_type = model_validator(mode="after")(command_proposal_matches_type)


class TimelineComment(BaseModel):
    """Review feedback anchored to the session/timeline clock (and source recordings)."""

    id: str
    body: str
    author: str
    created_at: str
    updated_at: str | None = None
    timeline_start: float
    timeline_end: float | None = None
    timeline_spans: list[RangeInterval] = Field(default_factory=list, max_length=1000)
    track_ids: list[str] = Field(default_factory=list)
    source_anchors: list[_ca.CommentSourceAnchor] = Field(default_factory=list, max_length=256)
    anchored_revision: str | None = None
    audio_removed: bool = False
    time_mentions: list[_ca.CommentTimeMention] = Field(default_factory=list)
    action_items: list[CommentActionItem] = Field(default_factory=list)
    replies: list[CommentReply] = Field(default_factory=list)
    resolved: bool = False
    resolved_at: str | None = None
    resolved_by: str | None = None
    review_version_id: str | None = None
    # At most one thread per pending EditDecision (unique among comments).
    edit_decision_id: str | None = None
    visibility: Literal["hosts"] | None = Field(default=None, exclude_if=lambda v: v is None)
    _serialize_anchors = model_serializer(mode="wrap")(lambda self, h: _ca.omit_anchors(self, h))


class SourceEdge(BaseModel):
    """A clip edge by its source clock, which later ripples never move."""

    source_id: str | None = None
    sec: float = Field(ge=0, allow_inf_nan=False)


class EdgeFade(BaseModel):
    """Fade state of one clip edge, located by source clock: ``out`` is a clip's end, ``in`` its start."""

    track_id: str
    side: Literal["out", "in"]
    source_id: str | None = None
    source_sec: float = Field(ge=0, allow_inf_nan=False)
    fade_ms: int
    join_in_mode: ClipJoinMode | None = None


class TrackSeam(BaseModel):
    """One track at a ripple cut: the clips it lost and the source edges that now meet.

    ``pre`` is the source clock where the clip left of the seam ends and ``post`` where the
    clip right of it starts. A side is None when no clip met the seam there (track start or
    end, or a hole). ``removed`` is the material that left, timeline starts relative to the cut.
    """

    track_id: str
    pre: SourceEdge | None = None
    post: SourceEdge | None = None
    removed: list[Clip] = Field(default_factory=list)


class ReinsertPad(BaseModel):
    """The replace-gap pad a cut inserted ``offset_from_seam`` seconds from its seam."""

    kind: Literal["room_tone", "silence"]
    sec: float = Field(gt=0, allow_inf_nan=False)
    clip_ids: list[str] = Field(default_factory=list)
    offset_from_seam: float = Field(default=0.0, allow_inf_nan=False)


class AnchorBefore(BaseModel):
    """What the cut dropped or moved besides audio, by seam-relative times.

    ``start``/``end`` are the pre-cut times relative to the cut start. ``post_start`` and
    ``post_end`` are where the cut left it, None for ``post_start`` when it was dropped.
    The field named like its ``kind``, which a ``session`` has none of, holds the pre-cut object
    (times relative to the cut) so a dropped anchor can return. A chapter the collapse dropped
    outside the cut also keeps ``track_id`` and ``source``, the dialogue audio it sat on, so it
    returns with that audio. A comment that sat on no audio stays at the seam, and its pre-cut
    object says where it was.
    """

    kind: Literal["comment", "chapter", "session", "social_clip", "shot", "overlay"]
    id: str | None = None
    index: int = Field(ge=0)
    start: float = Field(allow_inf_nan=False)
    end: float | None = None
    post_start: float | None = None
    post_end: float | None = None
    comment: TimelineComment | None = None
    chapter: ChapterMarker | None = None
    social_clip: SocialClipCandidate | None = None
    shot: Shot | None = None
    overlay: Overlay | None = None
    track_id: str | None = None
    source: SourceEdge | None = None


class SeamLevels(BaseModel):
    """One track's volume curve over the span a ripple cut took out.

    ``points`` lay inside it, times relative to the cut, and ``first`` and ``last`` are the
    levels at its two ends. ``level_out`` and ``level_in`` are the levels just outside it, before
    and after, without the dips under speech. ``after`` names the points at the
    seam that came from the cut's end, a generated one as if it were at time zero.
    With ``decision_id`` it is the curve of a volume change that was waiting for approval.
    """

    track_id: str
    parameter: str = "volume"
    points: list[AutomationPoint] = Field(default_factory=list)
    first: float = Field(allow_inf_nan=False)
    last: float = Field(allow_inf_nan=False)
    level_out: float = Field(allow_inf_nan=False)
    level_in: float = Field(allow_inf_nan=False)
    after: list[str] = Field(default_factory=list)
    decision_id: str | None = None


class ReinsertClips(BaseModel):
    """Inverse of a ripple cut: open the span again and put the removed material back.

    ``levels`` is None for a cut made before volume points moved with their audio.
    ``still_curves`` names the tracks for b-roll sound whose volume curve the cut left where it was.
    """

    kind: Literal["reinsert_clips"] = "reinsert_clips"
    duration_sec: float = Field(gt=0, allow_inf_nan=False)
    tracks: list[TrackSeam] = Field(default_factory=list)
    anchors: list[AnchorBefore] = Field(default_factory=list)
    edges: list[EdgeFade] = Field(default_factory=list)
    pad: ReinsertPad | None = None
    levels: list[SeamLevels] | None = None
    still_curves: list[str] = Field(default_factory=list)


class UnmuteSpan(BaseModel):
    """One track's source-media span an applied mute silenced, fades included."""

    track_id: str
    source_id: str | None = None
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> UnmuteSpan:
        if self.end <= self.start:
            raise ValueError("end must be greater than start")
        return self


class UnmuteSource(BaseModel):
    """Inverse of a mute: subtract these spans from the tracks' ``mute_regions``."""

    kind: Literal["unmute"] = "unmute"
    spans: list[UnmuteSpan] = Field(min_length=1)


AppliedEditInverse = Annotated[
    UnmuteSource
    | ReinsertClips
    | RestoreTrackLevels
    | ClearExtractedBed
    | RestoreGateFill
    | RestoreDebleed
    | RejoinSplit,
    Field(discriminator="kind"),
]


class AppliedEditRecord(BaseModel):
    id: str
    applied_at: str
    operation: str
    decision_ids: list[str] = Field(default_factory=list)
    track_ids: list[str] = Field(default_factory=list)
    source_start: float | None = None
    source_end: float | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None
    reason: str | None = None
    applied_by: str | None = None
    crossfade_ms: int | None = None
    boundary_mode: str | None = None
    cut_confidence: float | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    inverse: AppliedEditInverse | None = None
    triage_rationale: str | None = None
    triage_source: Literal["agent", "human"] | None = None
    _serialize_triage = model_serializer(mode="wrap")(
        lambda self, handler: serialize_edit_triage(self, handler)
    )


class EditorialSection(BaseModel):
    edit_decisions: list[EditDecision] = Field(default_factory=list)
    edit_log: list[AppliedEditRecord] = Field(default_factory=list)
    chapters: list[ChapterMarker] = Field(default_factory=list)
    sound_actions: list[SoundActionRecord] = Field(default_factory=list)
    speaker_splits: list[SpeakerSplit] = Field(default_factory=list)
    record_sessions: list[RecordSessionRecord] = Field(default_factory=list)
    session_suggestions: list[SessionSuggestion] = Field(default_factory=list)
    deliver_skip: list[DeliverSkipOutput] = Field(default_factory=list)

    @field_validator("deliver_skip", mode="before")
    @classmethod
    def _clean_deliver_skip(cls, value: Any) -> Any:
        return clean_deliver_skip(value)

    def accepted_take_sources(self) -> frozenset[str]:
        """The recordings of takes a person accepted into the episode.

        Accept placed them where the person wanted them, and their seconds say nothing about
        the clock of the recording they were put in.
        """
        return frozenset(
            take.source_id
            for row in self.session_suggestions
            if row.status == "accepted"
            for take in row.takes
        )

    # Omit return annotation so Pydantic keeps EditorialSection's schema.
    _serialize_deliver_skip = model_serializer(mode="wrap")(
        lambda self, handler: omit_empty_deliver_skip(self, handler)
    )


class MixSection(BaseModel):
    processing_chains: list[ProcessingChain] = Field(default_factory=list)
    automation_envelopes: list[AutomationEnvelope] = Field(default_factory=list)


class SocialSection(BaseModel):
    clip_candidates: list[SocialClipCandidate] = Field(default_factory=list)


class ReviewSection(BaseModel):
    comments: list[TimelineComment] = Field(default_factory=list)
    versions: list[ReviewMixVersion] = Field(default_factory=list)
    active_version_id: str | None = None
