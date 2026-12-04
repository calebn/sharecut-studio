from __future__ import annotations

import collections.abc
import json
import logging
import types
import typing
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, SupportsIndex, TypeVar, cast

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from podcast_mcp.models.clip_timing import ClipTiming, VirtualPiece
from podcast_mcp.models.feed import FeedSection
from podcast_mcp.models.history import ProjectHistory
from podcast_mcp.models.project_format import SUPPORTED_PROJECT_VERSION, require_v2_document
from podcast_mcp.models.words_revision import (
    bump_words_revision,
    bumps_words_revision,
    words_revision,
)
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedError, CodedFileNotFoundError
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION
from podcast_mcp.util.workspace_admission import WorkspaceRef, creation, operation, project_ref

logger = logging.getLogger(__name__)

EPISODE_PROJECT_FILENAME = f"episode.{PROJECT_FILE_EXTENSION}"
_T = TypeVar("_T")
# Track volume fader range (dB), on top of the pipeline's staging gain_db.
FADER_MIN_DB = -60.0
FADER_MAX_DB = 12.0
CLIP_GAIN_MIN_DB = FADER_MIN_DB
CLIP_GAIN_MAX_DB = FADER_MAX_DB


class TrackRole(StrEnum):
    DIALOGUE = "dialogue"
    MUSIC = "music"
    SFX = "sfx"
    INTRO = "intro"
    OUTRO = "outro"


class EditDecisionType(StrEnum):
    REMOVE = "remove"
    MUTE = "mute"
    # Blade / razor: start == end is the cut time; timebase is usually timeline.
    SPLIT = "split"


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


class ClipJoinMode(StrEnum):
    """How an incoming clip meets the previous clip at render time."""

    FADE = "fade"
    CROSSFADE = "crossfade"
    CUT = "cut"


class FadeCurve(StrEnum):
    """The shape of a clip edge's fade. Linear is the default and is left out of the file."""

    LINEAR = "linear"
    EQUAL_POWER = "equal_power"
    S = "s"


class SourceSpan(BaseModel):
    """``[start_s, end_s)`` in source-media seconds."""

    start_s: float = Field(allow_inf_nan=False)
    end_s: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> SourceSpan:
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        return self


class RoomToneFill(SourceSpan):
    """Room tone tiled under a muted span: this stretch of ``source_id``'s audio.

    ``source_id`` names a ``sources[]`` entry (a recorded room-tone bed); ``None`` is
    air sampled from the track's own media.
    """

    start_s: float = Field(ge=0, allow_inf_nan=False)
    source_id: str | None = None


MUTE_FADE_MS = 5


class ClipMuteRegion(SourceSpan):
    """Source-media span muted inside a clip (mute-in-place).

    Render fades the clip out over the span's first ``fade_out_ms`` and back in over
    its last ``fade_in_ms`` (an approved tighten mute widens the span by the padded
    cut's fades, so the cut itself is silent). ``fill`` is the room tone laid under it
    (``tighten.filler_pad_mode: room_tone``), digital silence when None. A clip cut
    through the region keeps it whole, so the span may run past the clip's source
    edges and the clip stays silent up to its cut edge.
    """

    fill: RoomToneFill | None = None
    fade_out_ms: int = Field(default=MUTE_FADE_MS, ge=0)
    fade_in_ms: int = Field(default=MUTE_FADE_MS, ge=0)
    # None: fully muted. A negative value turns the span down by that many dB instead
    # (Lower, #1434); a lowered span takes no ``fill``.
    gain_db: float | None = Field(default=None, lt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _lowered_span_takes_no_fill(self) -> ClipMuteRegion:
        if self.gain_db is not None and self.fill is not None:
            raise ValueError("a lowered mute region (gain_db) takes no room-tone fill")
        return self


class ClipOffSpeakerMuteRegion(SourceSpan):
    """An automatic SOURCE envelope, independent of ordinary mute and fill ownership."""

    model_config = {"extra": "forbid"}
    start_s: float = Field(ge=0, allow_inf_nan=False)
    fade_out_ms: int = Field(default=MUTE_FADE_MS, ge=0)
    fade_in_ms: int = Field(default=MUTE_FADE_MS, ge=0)


class MediaAsset(BaseModel):
    path: str
    duration_sec: float | None = None
    sample_rate: int | None = None
    channels: int | None = None


class TrackProxy(BaseModel):
    """Segmented FX source-clock guest proxy under artifacts/proxy/{id}/{hash}/."""

    hash: str
    chunk_sec: float = 60.0
    overlap_ms: int = 200
    chunk_count: int
    duration_sec: float
    codec: str = "mp3"
    bitrate_kbps: int = 64
    object_store_prefix: str | None = None
    object_store_uploaded_at: str | None = None


class ProxyClipBasis(BaseModel):
    track_id: str
    origin_track_id: str
    source_id: str | None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float = Field(gt=0, allow_inf_nan=False)
    timeline_start: float = Field(ge=0, allow_inf_nan=False)
    timeline_end: float = Field(gt=0, allow_inf_nan=False)


class ProxyProjectBasis(BaseModel):
    history_head_id: str = Field(min_length=1)
    render_hashes: dict[str, str]
    clips: dict[str, ProxyClipBasis]


class ProxyOccurrenceBinding(BaseModel):
    artifact_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_track_id: str
    bakes_mutes: bool


class ProxyPublishedArtifact(TrackProxy):
    hash: str = Field(pattern=r"^(?:[0-9a-f]{16}|[0-9a-f]{64})$")
    context_track_id: str
    input_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_sha256: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(min_length=1)

    @model_validator(mode="after")
    def _complete_chunks(self) -> ProxyPublishedArtifact:
        if len(self.chunk_sha256) != self.chunk_count:
            raise ValueError("Proxy chunk digests must match the declared chunk count")
        return self


class ProxyManifestGeneration(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    project_basis: ProxyProjectBasis
    tracks: dict[str, ProxyPublishedArtifact]
    artifacts: dict[str, ProxyPublishedArtifact]
    occurrences: dict[str, ProxyOccurrenceBinding]


class BalanceBasis(BaseModel):
    digest: str
    measured_lufs: float
    speech_gated: bool


class TranscriptGateScope(SourceSpan):
    """Selected source audio for a transcript gate, retained across timeline edits."""

    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    source_id: str | None = None


class GateFillSource(StrEnum):
    """Where a track's gate fill comes from, in the order tried (never another track)."""

    ROOM_TONE_BED = "room_tone_bed"
    COMFORT_NOISE = "comfort_noise"


class GateFill(BaseModel):
    """Room tone laid under the track's source-gate holes (#1111).

    A recorder's noise gate (Zoom's per-participant tracks) leaves the track at digital
    silence between words, so it drops to dead air. ``path`` is the fill on the media's
    clock: the fill inside each hole, fading in and out within it, and digital silence
    everywhere else. Render sums it under the media, so own audio is untouched and our
    own mutes, cuts and pads silence it as they silence the media. It applies only while
    the media still has ``media_size`` and ``media_mtime_ns``.
    """

    source: GateFillSource
    path: str
    media_size: int = Field(ge=0)
    media_mtime_ns: int
    holes: int = Field(ge=0)
    filled_sec: float = Field(ge=0, allow_inf_nan=False)
    level_db: float = Field(allow_inf_nan=False)
    # The track's own noise under its speech, as measured; None for a recorded bed.
    noise_db: float | None = Field(default=None, allow_inf_nan=False)
    fade_ms: int = Field(ge=0)
    # 0 for the first audio stream of multi-stream media; None where it was not recorded.
    audio_stream: int | None = Field(default=None, ge=0)


class RoomToneOrigin(BaseModel):
    """Where a track's room-tone bed was cut from, when the pipeline extracted it.

    Only an extracted bed carries this; a recorded or assigned bed has none. ``source_id``
    is the source recording the excerpt came from (None for the track's primary media) and
    ``source_start``/``source_end`` are seconds in it. ``source_path`` and ``media_sha256``
    identify the source independently of its size and modification time.
    ``file_sha256`` names the written bed. The level, speech and check fields record validation.
    """

    kind: Literal["extracted"] = "extracted"
    source_id: str | None = None
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float = Field(gt=0, allow_inf_nan=False)
    source_path: str
    media_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    media_size: int = Field(ge=0)
    media_mtime_ns: int
    extractor_rev: int = Field(ge=1)
    file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    floor_db: float = Field(allow_inf_nan=False)
    bed_rms_db: float = Field(allow_inf_nan=False)
    speech_prob: float | None = Field(default=None, allow_inf_nan=False)
    checks: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ordered(self) -> RoomToneOrigin:
        if self.source_end <= self.source_start:
            raise ValueError("room-tone origin needs source_end after source_start")
        return self


class Track(BaseModel):
    id: str
    label: str
    role: TrackRole = TrackRole.DIALOGUE
    speaker: str | None = None
    media: MediaAsset | None = None
    # Optional recorded quiet bed (raw/room-tone/{session}/{participant}.wav;
    # the older raw/room-tone/{participant}.wav path still works for existing
    # projects). Filler pads prefer this over room tone sampled from the track
    # (engines/room_tone.py) when filler_pad_mode is room_tone.
    room_tone: MediaAsset | None = None
    # Set only when the pipeline extracted that bed from the track's own audio
    # (engines/room_tone_extract.py); a recorded or assigned bed leaves it None.
    room_tone_origin: RoomToneOrigin | None = None
    # Written by the pipeline's fill_gate_holes step (engines/gate_fill.py).
    gate_fill: GateFill | None = None
    # Staging gain the pipeline's balance step writes (dialogue toward target LUFS).
    gain_db: float = 0.0
    balance_basis: BalanceBasis | None = None
    # The user's saved volume on top of the staging gain; balance never touches it.
    fader_db: float = Field(default=0.0, ge=FADER_MIN_DB, le=FADER_MAX_DB)
    # Saved mix mute: the mix, play and bounce leave the track out. Edits,
    # stems and analysis still cover it, so it stays in sync for an unmute.
    muted: bool = False
    # Attenuate verified foreign speech while preserving owner and uncertain audio.
    transcript_gate: bool = False
    transcript_gate_scope: list[TranscriptGateScope] | None = None
    proxy: TrackProxy | None = None
    timeline_empty: bool = False

    @model_validator(mode="after")
    def _origin_needs_bed(self) -> Track:
        if self.room_tone_origin is not None and self.room_tone is None:
            raise ValueError("a room-tone origin needs the room-tone bed it describes")
        return self

    @property
    def output_gain_db(self) -> float:
        """Gain the mix applies to this track: staging gain plus the fader."""
        return self.gain_db + self.fader_db


class ClipBleedRestore(BaseModel):
    """Occurrence-owned automatic attenuation choices bound to exact recording bytes."""

    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    regions: list[SourceSpan]

    @model_validator(mode="after")
    def _canonical_regions(self) -> ClipBleedRestore:
        if any(region.start_s < 0 for region in self.regions):
            raise ValueError("bleed Restore regions require nonnegative source bounds")
        self.regions = [
            SourceSpan(start_s=start, end_s=end)
            for start, end in merge_intervals((r.start_s, r.end_s) for r in self.regions)
        ]
        return self


class SegmentRef(BaseModel):
    """Where a clip came from in the segment library, kept so a later slice can see drift.

    ``content_sha256`` is the stored version's ``SegmentFile.content_sha256`` at insert time.
    """

    model_config = {"extra": "forbid", "frozen": True}

    segment_id: str
    version: int = Field(ge=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Clip(BaseModel):
    id: str
    track_id: str
    source_start: float
    source_end: float
    timeline_start: float
    source_id: str | None = None
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    fade_in_curve: FadeCurve = FadeCurve.LINEAR
    fade_out_curve: FadeCurve = FadeCurve.LINEAR
    gain_db: float = Field(
        default=0.0, ge=CLIP_GAIN_MIN_DB, le=CLIP_GAIN_MAX_DB, allow_inf_nan=False
    )
    join_in_mode: ClipJoinMode = ClipJoinMode.FADE
    # Source-media mute holes honoured at render (tighten.edit_mode=mute).
    mute_regions: list[ClipMuteRegion] = Field(default_factory=list)
    off_speaker_mute_regions: list[ClipOffSpeakerMuteRegion] = Field(default_factory=list)
    bleed_restore: ClipBleedRestore | None = None
    # Piecewise-constant shift over source time; None = one linear shift (the default).
    # Validated against source_start/source_end when the Clip is built only: code that assigns
    # those fields afterwards must re-run timing.validate_within(source_start, source_end).
    timing: ClipTiming | None = None
    # Set on clips an Insert made from a saved segment; None for every other clip.
    segment_ref: SegmentRef | None = None

    @field_validator("off_speaker_mute_regions")
    @classmethod
    def _canonical_automatic_masks(
        cls, regions: list[ClipOffSpeakerMuteRegion]
    ) -> list[ClipOffSpeakerMuteRegion]:
        keyed = {(r.start_s, r.end_s, r.fade_out_ms, r.fade_in_ms): r for r in regions}
        return [keyed[key] for key in sorted(keyed)]

    @model_serializer(mode="wrap")
    def _serialize_automatic_presence(self, handler: SerializerFunctionWrapHandler):
        data = handler(self)
        if (
            "off_speaker_mute_regions" not in self.model_fields_set
            and not self.off_speaker_mute_regions
        ):
            data.pop("off_speaker_mute_regions", None)
        if "bleed_restore" not in self.model_fields_set and self.bleed_restore is None:
            data.pop("bleed_restore", None)
        if self.gain_db == 0.0:
            data.pop("gain_db", None)
        if self.fade_in_curve is FadeCurve.LINEAR:
            data.pop("fade_in_curve", None)
        if self.fade_out_curve is FadeCurve.LINEAR:
            data.pop("fade_out_curve", None)
        if self.timing is None:
            data.pop("timing", None)
        if self.segment_ref is None:
            data.pop("segment_ref", None)
        return data

    @model_validator(mode="after")
    def _timing_within_source(self) -> Clip:
        if self.timing is not None:
            self.timing.validate_within(self.source_start, self.source_end)
        return self

    @property
    def timeline_end(self) -> float:
        end = self.timeline_start + (self.source_end - self.source_start)
        return end if self.timing is None else end + self.timing.total_delta()

    def virtual_pieces(self) -> list[VirtualPiece]:
        """``[(src_a, src_b, tl_a)]``: the constant-shift pieces this clip plays as."""
        if self.timing is None:
            return [(self.source_start, self.source_end, self.timeline_start)]
        return self.timing.pieces(self.source_start, self.source_end, self.timeline_start)

    def source_to_timeline(self, source_s: float) -> float | None:
        """Timeline second of a source second; None inside a skipped span or outside the clip.

        A step exactly at ``source_s`` belongs to the later piece; ``source_end`` maps to the end.
        """
        for src_a, src_b, tl_a in self.virtual_pieces():
            if src_a <= source_s < src_b:
                return tl_a + (source_s - src_a)
        return self.timeline_end if source_s == self.source_end else None

    def timeline_to_source(self, timeline_s: float) -> float | None:
        """Source second at a timeline second; None inside an inserted hole or outside the clip."""
        for src_a, src_b, tl_a in self.virtual_pieces():
            if tl_a <= timeline_s < tl_a + (src_b - src_a):
                return src_a + (timeline_s - tl_a)
        return None


class ChapterMarker(BaseModel):
    time: float
    title: str
    image_url: str | None = None


class TranscriptWord(BaseModel):
    text: str
    start: float
    end: float
    confidence: float | None = None
    suppressed: bool = False
    audibility_status: str | None = None
    dominant_track: str | None = None
    speaker_match_track: str | None = None
    speaker_match_score: float | None = None
    # Own-track audio under this word is digital silence (Whisper hallucination, #521).
    suspect_hallucination: bool = False
    # Mean CTC posterior (0..1) of the frames the forced aligner used for this word;
    # None = not force-aligned (Whisper's times). Near 0 = no acoustic evidence (#195).
    alignment_score: float | None = None
    # The ASR/aligner span before the word-span plausibility trim shortened it (#979).
    trimmed_from: tuple[float, float] | None = None
    # The start before align_tracks moved it onto where the speaker's own track opens,
    # because the word's start reached only another mic (#1059). Each align_tracks run
    # puts it back and judges again, so it holds only while the start is still missing.
    snapped_from: float | None = None
    # A person set this word's start and end (Adjust word timing). align_tracks never moves
    # or flags the start of a word a person timed; a pass that re-times the word clears it.
    timing_edited: bool = False
    # Over its class cap but holding more of its speaker's voice than the cap: words
    # missing from the transcript, not one stretched token. Times kept, queued for refine.
    overlong: bool = False
    # Text-and-audio hide: struck through in the transcript and muted at render time
    # without a cut, pending edit, or EditDecision (#633). Distinct from `suppressed`
    # (a bleed/wrong-mic word dropped from the combined transcript text).
    ignored: bool = False
    # A person or agent set `suppressed` on this word directly (set_word_suppressed,
    # suppress-bleed), not through an automated pass. Reconcile treats the word like
    # `ignored`: it leaves audibility_status, dominant_track and suppressed alone so a
    # later reconcile pass can't undo the decision (#768).
    audibility_locked: bool = False

    def retime(self, start: float, end: float, *, by_person: bool = False) -> None:
        """Set this word's source span, the one place a word's timing changes in place.

        The new start is the word's own: ``snapped_from`` (the start before an
        ``align_tracks`` move, #1059) no longer applies, so a later run cannot put the old
        start back. A person's timing also keeps ``align_tracks`` from judging the word.
        """
        self.start, self.end = start, end
        self.snapped_from = None
        self.timing_edited = by_person

    def resolve_auto_suppression(self, would_suppress: bool) -> bool:
        """Value an automatic suppression writer should use for `suppressed`.

        Speaker attribution (`engines/speaker_id.py`) and the low-audibility
        heuristic scan (`suppress_low_audibility_words`) route their `suppressed`
        decision through this instead of writing the field directly, so
        `audibility_locked` (a person or agent's explicit decision, #768/#781)
        can never be silently overwritten by a new writer. Reconcile
        (`engines/transcript_reconcile.py`) does not call this: it has its own
        equivalent guard, skipping a locked word (`w.ignored or w.audibility_locked`
        in `_reconcile_word`) before it ever computes a new verdict.
        """
        return self.suppressed if self.audibility_locked else would_suppress

    def __setattr__(self, name: str, value: Any) -> None:
        # In-place edits (refresh_silence_flags, word_align) must invalidate words memos (#729);
        # re-setting an equal value (the per-pass suspect_hallucination = False resets) does not.
        unchanged = name in type(self).model_fields and getattr(self, name) == value
        super().__setattr__(name, value)
        if not unchanged:
            bump_words_revision()


class ArchivedTranscriptWord(BaseModel):
    """A cut word retained with its source-clock position and original order."""

    ordinal: int = Field(ge=0)
    word: TranscriptWord


# One transcript per (track_id, source_id) within a project.
TranscriptKey = tuple[str, str | None]


class TranscriptWords(list[TranscriptWord]):
    """``Transcript.words``: a list whose every mutation bumps the words revision (#729).

    Carries a memo of values derived from these words (:meth:`memoized`); copies start
    with an empty memo and do not bump the revision. The memo lives on the list rather
    than in a module-level ``lru_cache`` keyed on ``(workspace path, track_id,
    words_revision())`` (the ``engines/asr_silence`` idiom): loading or deep-copying a
    project builds new words without moving the revision, so a path-keyed entry could
    answer for words it never saw, while a memo on the list dies with its words. Any
    value derived from one transcript's words can use it via
    :meth:`Transcript.memoize_words`.
    """

    __slots__ = ("_memo",)

    def __init__(self, words: Iterable[TranscriptWord] = ()) -> None:
        super().__init__(words)
        self._memo: dict[str, tuple[int, object]] = {}

    def __reduce_ex__(self, _protocol: SupportsIndex) -> tuple[Any, ...]:
        # deepcopy/pickle rebuild via __init__: no per-item append, so no revision bump.
        return (type(self), (list(self),))

    def memoized(self, key: str, compute: Callable[[], _T]) -> _T:
        """``compute()``, reused until any transcript words change in this process.

        The value is stored and returned by reference, so memoize only immutable values
        (``str``, ``int``, tuples); mutating a returned list or dict would corrupt the
        entry for every later reader.

        Not a lock: call it the way every project read runs, from one thread or while
        holding ``util.project_state.project_state_lock(project)`` when another thread
        may edit these words in place. Without that, ``compute()`` may see a torn list,
        but the revision is stamped before computing and the writer bumps after its
        change to a never-seen revision, so a wrong value is served only until that
        bump lands and is never revalidated after it.
        """
        revision = words_revision()  # stamp before computing: a concurrent edit then misses
        hit = self._memo.get(key)
        if hit is not None and hit[0] == revision:
            return cast(_T, hit[1])
        value = compute()
        self._memo[key] = (revision, value)
        return value

    __setitem__ = bumps_words_revision(list.__setitem__)
    __delitem__ = bumps_words_revision(list.__delitem__)
    __iadd__ = bumps_words_revision(list.__iadd__)
    __imul__ = bumps_words_revision(list.__imul__)
    append = bumps_words_revision(list.append)
    extend = bumps_words_revision(list.extend)
    insert = bumps_words_revision(list.insert)
    pop = bumps_words_revision(list.pop)
    remove = bumps_words_revision(list.remove)
    clear = bumps_words_revision(list.clear)
    sort = bumps_words_revision(list.sort)
    reverse = bumps_words_revision(list.reverse)


class Transcript(BaseModel):
    track_id: str
    language: str = "en"
    # Normalized code ASR decoded in: the explicit language, or the detected one on an auto run.
    # None = never recorded (legacy, or an auto run that reported none).
    asr_language: str | None = None
    words: list[TranscriptWord] = Field(default_factory=TranscriptWords)
    archived_words: list[ArchivedTranscriptWord] = Field(default_factory=list)
    # When set, words are source-media seconds for that sources[] row (multi-file
    # speaker track). None = whole-track / primary media transcript.
    source_id: str | None = None
    # transcript_context.yaml vocabulary_revision whose Whisper prompt produced these words.
    vocabulary_revision: str | None = None
    # Full SHA-256 of the media these words were transcribed from (None = legacy/seeded).
    audio_sha256: str | None = None
    # Size and mtime (ns) of that media when audio_sha256 was taken; both matching skips re-hashing.
    audio_size: int | None = None
    audio_mtime_ns: int | None = None
    # Fingerprint of media, silence filter settings and word spans last used to set flags.
    silence_filter_fingerprint: str | None = None
    # Forced aligner (engines.models.word_aligner catalog id) that re-timed these words; None =
    # Whisper's own times (transcribe.forced_alignment off, failed, or never run on them).
    word_aligner: str | None = None
    # ctc_forced_align.ALIGNMENT_SCORE_METHOD that produced words[].alignment_score; None = no
    # scores (Whisper's times, or re-timed before #195). A mismatch counts as not re-timed.
    alignment_score_method: str | None = None
    # True once a user/agent correction, suppression or verify changed the words.
    user_edited: bool = False

    def active_words_with_ordinals(self) -> list[tuple[int, TranscriptWord]]:
        """Place active words around archive slots without changing their list order."""
        archived = {entry.ordinal for entry in self.archived_words}
        ordinal = 0
        result: list[tuple[int, TranscriptWord]] = []
        for word in self.words:
            while ordinal in archived:
                ordinal += 1
            result.append((ordinal, word))
            ordinal += 1
        return result

    @field_validator("words", mode="after")
    @classmethod
    def _tracked_words(cls, words: list[TranscriptWord]) -> list[TranscriptWord]:
        return words if isinstance(words, TranscriptWords) else TranscriptWords(words)

    def __setattr__(self, name: str, value: Any) -> None:
        if name != "words":
            super().__setattr__(name, value)
            return
        if isinstance(value, TranscriptWords) and value is self.__dict__.get("words"):
            # `tr.words += [...]` / `*=`: the list mutator already bumped. Keep this list (and
            # its memo) but still go through pydantic so `words` joins model_fields_set.
            super().__setattr__(name, value)
            return
        # Always a fresh list: two transcripts never share one list or memo.
        super().__setattr__(name, TranscriptWords(value))
        bump_words_revision()

    def memoize_words(self, key: str, compute: Callable[[], _T]) -> _T:
        """``compute()`` cached on ``self.words`` until any transcript words change (#729).

        ``key`` names the derived value (e.g. ``"prosody.words_fingerprint"``); the value is
        returned by reference, so it must be immutable. Words that skipped validation
        (``model_copy(update=...)``) are a plain list: computed every call.
        """
        words = self.words
        if isinstance(words, TranscriptWords):
            return words.memoized(key, compute)
        return compute()

    @property
    def key(self) -> TranscriptKey:
        """Identity within a project: ``(track_id, source_id)``."""
        return (self.track_id, self.source_id)


class CombinedUtterance(BaseModel):
    track_id: str
    source_id: str | None = None
    speaker: str
    start: float
    end: float
    text: str


class CombinedTranscript(BaseModel):
    utterances: list[CombinedUtterance] = Field(default_factory=list)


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
    track_id: str
    type: EditDecisionType = EditDecisionType.REMOVE
    start: float
    end: float
    crossfade_ms: int = 10
    reason: str | None = None
    # The share guest whose document command created this decision: ``share:``
    # plus the share's opaque registry id (``share_author``). None: the host or an agent.
    author: str | None = None
    review_required: bool = False
    applied: bool = True
    cut_confidence: float | None = None
    boundary_mode: str | None = None
    # When set, apply inserts this many seconds of paced pad at the join after
    # ripple (room_tone by default; silence when tighten.filler_pad_mode says so).
    # See tighten.filler_room_tone_replace / filler_pad_mode.
    replace_gap_sec: float | None = None
    # Source time a plosive burst begins right after a padded filler cut, read from
    # the audio when it was proposed (``edits/word_onset.py``). The post-pad fade-in
    # finishes before it (``recommend_post_pad_fade_in_ms``), so the ramp never
    # attenuates the burst. None: no burst; a gradual onset (fricative, glide,
    # vowel) is not recorded because a fade-in may cover it.
    next_burst_sec: float | None = None
    # session = cross-track ripple (default). track = punch silence hole on
    # track_id only when peers are speaking (speech_energy_guard).
    scope: str = "session"
    # A suggested session ripple that cuts other speakers' speech, recorded when it
    # was suggested. Approval re-checks the speech either way; a trusted human approval of
    # a decision with this set ripples as suggested instead of a track-local punch.
    cut_speech: CutSpeech | None = None
    # Multi-track ops (split); when None, use [track_id].
    track_ids: list[str] | None = None
    # Clock for start/end. remove/mute are source; blade split is timeline.
    timebase: str = "source"
    source_id: str | None = None
    source_timeline_span: RangeInterval | None = None
    exact_range: ExactRangeTarget | None = None
    proposal_origin: ProposalOrigin = ProposalOrigin.PROGRAMMATIC
    boundary_intent: CutIntent = CutIntent.PROGRAMMATIC
    # The room tone this pending cut's pad plays, bound when it was proposed so a preview and
    # every later approve play one fill (#3600). None: not bound yet; apply picks fresh.
    bound_pad: BoundPad | None = None


class CommentActionItem(BaseModel):
    id: str
    text: str
    done: bool = False
    completed_at: str | None = None
    completed_by: str | None = None


class CommentReply(BaseModel):
    """Flat reply under a timeline comment (v1; no nested parent_reply_id)."""

    id: str
    body: str
    author: str
    created_at: str


class TimelineComment(BaseModel):
    """Review feedback anchored to the session/timeline clock."""

    id: str
    body: str
    author: str
    created_at: str
    updated_at: str | None = None
    timeline_start: float
    timeline_end: float | None = None
    timeline_spans: list[RangeInterval] = Field(default_factory=list, max_length=1000)
    track_ids: list[str] = Field(default_factory=list)
    action_items: list[CommentActionItem] = Field(default_factory=list)
    replies: list[CommentReply] = Field(default_factory=list)
    resolved: bool = False
    resolved_at: str | None = None
    resolved_by: str | None = None
    review_version_id: str | None = None
    # At most one thread per pending EditDecision (unique among comments).
    edit_decision_id: str | None = None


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
    """A comment or chapter the cut dropped or moved, by seam-relative times.

    ``start``/``end`` are the pre-cut times relative to the cut start. ``post_start`` and
    ``post_end`` are where the cut left it, None for ``post_start`` when it was dropped.
    ``comment`` or ``chapter`` holds the pre-cut object (times relative to the cut) so a
    dropped anchor can return.
    """

    kind: Literal["comment", "chapter"]
    id: str | None = None
    index: int = Field(ge=0)
    start: float = Field(allow_inf_nan=False)
    end: float | None = None
    post_start: float | None = None
    post_end: float | None = None
    comment: TimelineComment | None = None
    chapter: ChapterMarker | None = None


class ReinsertClips(BaseModel):
    """Inverse of a ripple cut: open the span again and put the removed material back."""

    kind: Literal["reinsert_clips"] = "reinsert_clips"
    duration_sec: float = Field(gt=0, allow_inf_nan=False)
    tracks: list[TrackSeam] = Field(default_factory=list)
    anchors: list[AnchorBefore] = Field(default_factory=list)
    edges: list[EdgeFade] = Field(default_factory=list)
    pad: ReinsertPad | None = None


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


AppliedEditInverse = Annotated[UnmuteSource | ReinsertClips, Field(discriminator="kind")]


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
    crossfade_ms: int | None = None
    boundary_mode: str | None = None
    cut_confidence: float | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    inverse: AppliedEditInverse | None = None


class SocialClipCandidate(BaseModel):
    id: str
    track_id: str
    start: float
    end: float
    score: float = 0.0
    reasons: list[str] = Field(default_factory=list)
    title_suggestion: str | None = None
    caption_suggestion: str | None = None
    transcript_excerpt: str | None = None
    speaker: str | None = None
    review_required: bool = True
    approved: bool = False
    exported_path: str | None = None


class AutomationPoint(BaseModel):
    id: str = Field(min_length=1, frozen=True)
    time: float = Field(ge=0, allow_inf_nan=False)
    value: float = Field(allow_inf_nan=False)


class AutomationEnvelope(BaseModel):
    track_id: str
    parameter: str = "volume"
    points: list[AutomationPoint] = Field(default_factory=list)

    @property
    def is_volume(self) -> bool:
        """True for the gain envelope that ``SetEnvelope`` and the renderer own."""
        return self.parameter == "volume"

    @model_validator(mode="after")
    def _unique_point_ids(self) -> AutomationEnvelope:
        ids = [point.id for point in self.points]
        if len(ids) != len(set(ids)):
            raise ValueError("automation envelope point IDs must be unique")
        return self


class ProcessingEffect(BaseModel):
    effect: str
    params: dict[str, Any] = Field(default_factory=dict)
    bypass: bool = False


class ProcessingChain(BaseModel):
    track_id: str
    effects: list[ProcessingEffect] = Field(default_factory=list)


class PipelineStepLog(BaseModel):
    step: str
    started_at: str
    finished_at: str | None = None
    status: str = "ok"
    message: str | None = None


class PipelineRun(BaseModel):
    id: str
    started_at: str
    steps: list[PipelineStepLog] = Field(default_factory=list)


class SpeakerIngestAlignment(BaseModel):
    session_start_in_file_sec: float = 0.0
    content_align_sec: float = 0.0
    align_method: str = "unknown"

    @property
    def source_to_timeline_shift_sec(self) -> float:
        """Timeline minus source seconds this entry places its clip at."""
        return self.content_align_sec - self.session_start_in_file_sec

    @classmethod
    def from_source_to_timeline_shift(
        cls, shift_sec: float, *, align_method: str
    ) -> SpeakerIngestAlignment:
        """Normalized entry for ``shift_sec``: one field carries it, the other is 0."""
        return cls(
            session_start_in_file_sec=max(0.0, -shift_sec),
            content_align_sec=max(0.0, shift_sec),
            align_method=align_method,
        )


PROJECT_NAME_MAX_CHARS = 120
RECORD_SESSION_NAME_MAX_CHARS = 80


class ProjectMeta(BaseModel):
    name: str
    workspace_dir: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    schema_id: str = "podcast-mcp/episode/2"
    ingest_alignment: dict[str, SpeakerIngestAlignment] | None = None
    analysis_reads_first_audio_stream: bool = False


class SourceClippingRegion(BaseModel):
    """Encoder-detected sample-peak clipping span in source seconds (recording sessions)."""

    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _end_after_start(self) -> SourceClippingRegion:
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        return self


class SourceRecording(BaseModel):
    id: str
    path: str
    speaker: str | None = None
    label: str | None = None
    offset_sec: float = 0.0
    duration_sec: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    clipping_regions: list[SourceClippingRegion] = Field(default_factory=list)
    # The encoder hit its region cap; clipping after the last region went unrecorded.
    clipping_truncated: bool = False


class TimelineSection(BaseModel):
    duration_sec: float | None = None
    tracks: list[Track] = Field(default_factory=list)
    clips: list[Clip] = Field(default_factory=list)
    join_fade_max_ms: int | None = Field(default=None, ge=0, le=200)

    @model_serializer(mode="wrap")
    def _serialize_join_fade_limit(self, handler: SerializerFunctionWrapHandler):
        data = handler(self)
        if self.join_fade_max_ms is None:
            data.pop("join_fade_max_ms", None)
        return data


class RetainedBleedAlignmentDecision(SourceSpan):
    """Source-scoped timing choice, preserved with editable project history."""

    id: str
    direct_track_id: str
    bleed_track_id: str
    source_id: str | None = None
    media_key: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    mode: Literal["auto", "manual", "declined"] = "auto"
    offset_sec: float = Field(default=0.0, allow_inf_nan=False)
    previous_timeline_start: float = Field(ge=0, allow_inf_nan=False)
    timeline_start: float = Field(ge=0, allow_inf_nan=False)
    provenance: Literal["automatic", "requested_scoped_override"] = "automatic"
    evidence_revision: int = 1


class SoundActionRecord(SourceSpan):
    """A non-speech sound Apply suggested actions already decided, kept so a re-run skips it.

    The span is source-media seconds on ``track_id`` (and ``source_id`` when the track has
    several recordings). The record outlives the lower it describes: an editor who removes
    the lower by hand has still decided the sound, so the pipeline does not lower it again.
    """

    track_id: str
    source_id: str | None = None
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    action: Literal["lower", "leave"]


class SpeakerTurnRecord(SourceSpan):
    """A stretch of a split recording and who talks in it, most likely first.

    Two or more speakers is crosstalk. The turns of one split cover the recording
    without gaps; a pause belongs to a neighbouring turn.
    """

    start_s: float = Field(ge=0, allow_inf_nan=False)
    speakers: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)

    @property
    def crosstalk(self) -> bool:
        return len(self.speakers) > 1


SpeakerSplitCrosstalk = Literal["owner", "both", "lane"]
"""Where flagged crosstalk plays: the most likely speaker's lane only, every talking
speaker's lane (twice in the mix), or only a shared crosstalk lane."""


class SpeakerSplit(BaseModel):
    """One recording split into a lane per speaker, every lane playing the same media (#1095).

    ``lanes`` are the speakers' track ids, in the order ``turns`` name them.
    ``crosstalk_lane`` is the shared lane, present exactly in ``lane`` mode.
    """

    id: str
    media_path: str
    lanes: list[str] = Field(min_length=2)
    crosstalk_mode: SpeakerSplitCrosstalk
    crosstalk_lane: str | None = None
    turns: list[SpeakerTurnRecord] = Field(default_factory=list)
    backend: str
    method: Literal["enroll", "cluster"]

    @model_validator(mode="after")
    def _crosstalk_lane_only_in_lane_mode(self) -> SpeakerSplit:
        if (self.crosstalk_mode == "lane") != (self.crosstalk_lane is not None):
            raise ValueError("crosstalk_lane is set exactly when crosstalk_mode is lane")
        return self

    def crosstalk_spans(self) -> list[tuple[float, float]]:
        return [(t.start_s, t.end_s) for t in self.turns if t.crosstalk]


class RecordSessionRecord(BaseModel):
    """A record-room session that landed on this timeline, numbered in landing order.

    The number is assigned at the session's first land and lives in the project, so undoing
    that land frees it.
    """

    session_id: str
    number: int = Field(ge=1)
    target_kind: Literal["start", "end", "insert", "replace"] = "end"
    name: str | None = Field(default=None, max_length=RECORD_SESSION_NAME_MAX_CHARS)


class StagedComment(BaseModel):
    """A live record-room comment held on a staged take until the suggestion is accepted."""

    id: str
    body: str
    author: str
    recording_ms: int = Field(ge=0)
    timeline_offset_s: float = Field(default=0.0, ge=0)


class StagedTake(BaseModel):
    """One landed keeper segment of a suggestion; its source is registered, its clip is not.

    ``offset_s`` is where the segment starts relative to the suggestion's anchor
    (insert: ``at_sec``; replace: ``from_sec``), join offset included.
    """

    take_index: int = Field(ge=0)
    track_id: str
    track_label: str
    segment_index: int = Field(ge=0)
    source_id: str
    offset_s: float = Field(ge=0)
    duration_s: float = Field(ge=0)
    comments: list[StagedComment] = Field(default_factory=list)


class StagedRoomTone(BaseModel):
    """A room-tone bed recorded in a staged session, held until the suggestion is accepted."""

    track_id: str
    track_label: str
    source_id: str
    path: str
    duration_s: float = Field(ge=0)
    sample_rate: int = Field(ge=1)
    channels: int = Field(ge=1)


class InsertAnchor(BaseModel):
    """The audio an insert point sat on when its session was first staged.

    A ``clip`` anchor names a source second on a dialogue track and finds its clip again at
    Accept, however the timeline was edited since. ``side`` picks the clip that starts there
    (``before``) or ends there (``after``) when a split leaves two. ``offset_s`` is the
    distance past the source second, which is not zero for a point in a gap. An ``end``
    anchor was at or past the end of the dialogue and resolves to the end at Accept.
    """

    kind: Literal["clip", "end"]
    at_sec: float = Field(ge=0)
    track_id: str | None = None
    source_id: str | None = None
    source_sec: float | None = Field(default=None, ge=0)
    side: Literal["before", "after"] | None = None
    offset_s: float = 0.0

    @model_validator(mode="after")
    def _clip_anchor_names_its_audio(self) -> InsertAnchor:
        named = self.track_id is not None and self.source_sec is not None and self.side is not None
        if (self.kind == "clip") != named:
            raise ValueError(
                "a clip anchor names track_id, source_sec and side; an end anchor none"
            )
        return self


class SessionSuggestion(BaseModel):
    """A record session staged for an insert or replace target, waiting for a decision.

    Staging registers the takes' sources but puts nothing on the timeline: no clips, tracks,
    room-tone beds or comments; beds are held in ``room_tone`` until Accept. Insert takes concatenate; replace takes are alternatives.
    ``anchor`` is the insert point, or the start of a replace range; ``end_anchor`` is the end of
    a replace range. Both are ``None`` for a replace whose range did not start and end on audio.
    """

    id: str
    kind: Literal["insert", "replace"]
    session_id: str
    session_number: int = Field(ge=1)
    at_sec: float | None = Field(default=None, ge=0)
    anchor: InsertAnchor | None = None
    end_anchor: InsertAnchor | None = None
    from_sec: float | None = Field(default=None, ge=0)
    to_sec: float | None = Field(default=None, ge=0)
    track_ids: list[str] = Field(default_factory=list)
    track_follows: dict[str, str] = Field(default_factory=dict)
    takes: list[StagedTake] = Field(default_factory=list)
    room_tone: list[StagedRoomTone] = Field(default_factory=list)
    selected_take: int | None = None
    status: Literal["pending", "skipped", "accepted"] = "pending"


class EditorialSection(BaseModel):
    edit_decisions: list[EditDecision] = Field(default_factory=list)
    edit_log: list[AppliedEditRecord] = Field(default_factory=list)
    chapters: list[ChapterMarker] = Field(default_factory=list)
    retained_bleed_alignments: list[RetainedBleedAlignmentDecision] = Field(default_factory=list)
    sound_actions: list[SoundActionRecord] = Field(default_factory=list)
    speaker_splits: list[SpeakerSplit] = Field(default_factory=list)
    record_sessions: list[RecordSessionRecord] = Field(default_factory=list)
    session_suggestions: list[SessionSuggestion] = Field(default_factory=list)


class TranscriptsSection(BaseModel):
    per_track: list[Transcript] = Field(default_factory=list)
    combined: CombinedTranscript | None = None


class MixSection(BaseModel):
    processing_chains: list[ProcessingChain] = Field(default_factory=list)
    automation_envelopes: list[AutomationEnvelope] = Field(default_factory=list)


class RenderArtifacts(BaseModel):
    premix: str | None = None
    mastered: str | None = None


class RenderInvalidation(BaseModel):
    """Cause journal: what dirtied stems since last fresh render (diagnostic)."""

    id: str
    track_ids: list[str] = Field(default_factory=list)
    timeline_start: float | None = None
    timeline_end: float | None = None
    reason: str = "other"
    at: str


class RenderSection(BaseModel):
    proxy_manifests: list[ProxyManifestGeneration] = Field(default_factory=list, max_length=2)
    last_completed_step: str | None = None
    pipeline_runs: list[PipelineRun] = Field(default_factory=list)
    artifacts: RenderArtifacts = Field(default_factory=RenderArtifacts)
    reconciliation_stale: bool = False
    last_reconciliation_hash: str | None = None
    invalidations: list[RenderInvalidation] = Field(default_factory=list)

    @field_validator("proxy_manifests", mode="before")
    @classmethod
    def _drop_unreadable_generations(cls, value: Any) -> Any:
        """Generations are a rebuildable cache, so one written by an older shape is dropped."""
        if not isinstance(value, list):
            return value
        kept = []
        for entry in value:
            try:
                ProxyManifestGeneration.model_validate(entry)
            except ValidationError as error:
                logger.warning(
                    "dropping unreadable proxy manifest generation (%d validation errors)",
                    error.error_count(),
                )
                continue
            kept.append(entry)
        return kept


class SocialSection(BaseModel):
    clip_candidates: list[SocialClipCandidate] = Field(default_factory=list)


class ReviewMixVersion(BaseModel):
    """Frozen review mix snapshot under artifacts/review/{id}/."""

    id: str
    label: str
    created_at: str
    audio_relpath: str
    duration_sec: float | None = None
    sha256: str | None = None
    source: str | None = None
    mp3_relpath: str | None = None
    object_store_key: str | None = None
    object_store_uploaded_at: str | None = None


class ReviewSection(BaseModel):
    comments: list[TimelineComment] = Field(default_factory=list)
    versions: list[ReviewMixVersion] = Field(default_factory=list)
    active_version_id: str | None = None


class SavedDocumentCommand(BaseModel):
    """A document-sync command saved on the same commit that applied it.

    The document-sync journal (``document.db``) is written outside the
    project-file commit, so a crash between the two can leave an edit
    applied to the project with no journal row to make a retry idempotent.
    Recording the command here, inside the same atomic commit as the
    project mutation it produced, lets the next ``submit`` reconcile the
    journal before applying anything else. See #575.

    ``payload`` is the command payload as sent, unredacted. Guests never see it
    (``ProjectView`` is an allowlist and ``sanitize_guest_project_view`` has no
    ``document_sync`` branch). Any path that dumps ``EpisodeProject`` for another
    audience (an export, a backup, a debug endpoint) must drop ``document_sync`` or
    reduce it the way ``sanitize_guest_document_event`` reduces ``command`` to ``{type}``.
    ``podcast info`` omits it.
    """

    command_id: str
    client_id: str
    client_seq: int | None = None
    role: str
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    causation_id: str | None = None
    base_server_seq: int = Field(ge=0)


class DocumentSyncSection(BaseModel):
    last_command: SavedDocumentCommand | None = None
    # Keep retry keys in the same commit as the post, outside editable history snapshots.
    guest_post_receipts: dict[str, bool] = Field(default_factory=dict)


class EpisodeProject(BaseModel):
    """Episode Project Format v2 - canonical on-disk representation."""

    # A validation error's text goes to logs and bug reports; it must not repeat the file's own
    # words (names, transcript text). The setting reaches every nested model.
    model_config = {"hide_input_in_errors": True}
    _workspace_incarnation: WorkspaceRef | None = PrivateAttr(default=None)

    version: str = SUPPORTED_PROJECT_VERSION
    meta: ProjectMeta
    sources: list[SourceRecording] = Field(default_factory=list)
    timeline: TimelineSection = Field(default_factory=TimelineSection)
    editorial: EditorialSection = Field(default_factory=EditorialSection)
    transcript_data: TranscriptsSection = Field(
        default_factory=TranscriptsSection,
        validation_alias="transcripts",
        serialization_alias="transcripts",
    )
    mix: MixSection = Field(default_factory=MixSection)
    render: RenderSection = Field(default_factory=RenderSection)
    social: SocialSection = Field(default_factory=SocialSection)
    feed: FeedSection = Field(default_factory=FeedSection)
    review: ReviewSection = Field(default_factory=ReviewSection)
    history: ProjectHistory = Field(default_factory=ProjectHistory)
    document_sync: DocumentSyncSection = Field(default_factory=DocumentSyncSection)

    @model_validator(mode="before")
    @classmethod
    def _serialized_cut_intent_is_explicit(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        editorial = value.get("editorial") or value.get("editorial_data") or {}
        decisions = editorial.get("edit_decisions", []) if isinstance(editorial, dict) else []
        for decision in decisions:
            if (
                isinstance(decision, dict)
                and not {
                    "proposal_origin",
                    "boundary_intent",
                }
                <= decision.keys()
            ):
                raise ValueError(
                    "serialized edit decisions require proposal_origin and boundary_intent"
                )
        return value

    @field_validator("history", mode="before")
    @classmethod
    def _empty_history_for_null(cls, value: Any) -> Any:
        """Files saved before history was required carry ``"history": null``."""
        return ProjectHistory() if value is None else value

    @classmethod
    def create(cls, name: str, workspace_dir: str) -> EpisodeProject:
        return cls(
            meta=ProjectMeta(
                name=name,
                workspace_dir=str(Path(workspace_dir).resolve()),
                analysis_reads_first_audio_stream=True,
            ),
        )

    @property
    def name(self) -> str:
        return self.meta.name

    @name.setter
    def name(self, value: str) -> None:
        self.meta.name = value

    @property
    def workspace_dir(self) -> str:
        return self.meta.workspace_dir

    @workspace_dir.setter
    def workspace_dir(self, value: str) -> None:
        self.meta.workspace_dir = value

    @property
    def workspace_ref(self) -> WorkspaceRef | None:
        return self._workspace_incarnation

    def bind_workspace(self, ref: WorkspaceRef) -> None:
        if self._workspace_incarnation not in (None, ref):
            raise project_not_found(project_file_path(self.workspace_path()))
        self._workspace_incarnation = ref

    @property
    def created_at(self) -> str:
        return self.meta.created_at

    @property
    def tracks(self) -> list[Track]:
        return self.timeline.tracks

    @tracks.setter
    def tracks(self, value: list[Track]) -> None:
        self.timeline.tracks = value

    @property
    def clips(self) -> list[Clip]:
        return self.timeline.clips

    @clips.setter
    def clips(self, value: list[Clip]) -> None:
        self.timeline.clips = value

    @property
    def transcripts(self) -> list[Transcript]:
        return self.transcript_data.per_track

    @transcripts.setter
    def transcripts(self, value: list[Transcript]) -> None:
        self.transcript_data.per_track = value

    def transcript_for_source(self, track_id: str, source_id: str | None) -> Transcript | None:
        fallback: Transcript | None = None
        for tr in self.transcripts:
            if tr.track_id != track_id:
                continue
            sid = getattr(tr, "source_id", None)
            if source_id and sid == source_id:
                return tr
            if sid is None and fallback is None:
                fallback = tr
        if source_id is None or fallback is None:
            return fallback
        return fallback if None in self.equivalent_source_ids(track_id, source_id) else None

    def selected_source_transcripts(self, track_id: str) -> list[tuple[str | None, Transcript]]:
        """Transcribed recordings selected on a lane, including implicit primary media."""
        source_ids = dict.fromkeys(
            clip.source_id for clip in self.clips if clip.track_id == track_id
        )
        if not source_ids:
            source_ids[None] = None
        return [
            (source_id, transcript)
            for source_id in source_ids
            if (transcript := self.transcript_for_source(track_id, source_id)) is not None
        ]

    @property
    def combined_transcript(self) -> CombinedTranscript | None:
        return self.transcript_data.combined

    @combined_transcript.setter
    def combined_transcript(self, value: CombinedTranscript | None) -> None:
        self.transcript_data.combined = value

    @property
    def edit_decisions(self) -> list[EditDecision]:
        return self.editorial.edit_decisions

    @edit_decisions.setter
    def edit_decisions(self, value: list[EditDecision]) -> None:
        self.editorial.edit_decisions = value

    @property
    def chapters(self) -> list[ChapterMarker]:
        return self.editorial.chapters

    @chapters.setter
    def chapters(self, value: list[ChapterMarker]) -> None:
        self.editorial.chapters = value

    @property
    def social_clip_candidates(self) -> list[SocialClipCandidate]:
        return self.social.clip_candidates

    @social_clip_candidates.setter
    def social_clip_candidates(self, value: list[SocialClipCandidate]) -> None:
        self.social.clip_candidates = value

    @property
    def comments(self) -> list[TimelineComment]:
        return self.review.comments

    @comments.setter
    def comments(self, value: list[TimelineComment]) -> None:
        self.review.comments = value

    @property
    def automation_envelopes(self) -> list[AutomationEnvelope]:
        return self.mix.automation_envelopes

    @automation_envelopes.setter
    def automation_envelopes(self, value: list[AutomationEnvelope]) -> None:
        self.mix.automation_envelopes = value

    def volume_envelope_for(self, track_id: str) -> AutomationEnvelope | None:
        """The track's volume/gain envelope; other parameters (e.g. ``pan``) are skipped."""
        return next(
            (e for e in self.automation_envelopes if e.track_id == track_id and e.is_volume),
            None,
        )

    @property
    def processing_chains(self) -> list[ProcessingChain]:
        return self.mix.processing_chains

    @processing_chains.setter
    def processing_chains(self, value: list[ProcessingChain]) -> None:
        self.mix.processing_chains = value

    @property
    def pipeline_runs(self) -> list[PipelineRun]:
        return self.render.pipeline_runs

    @pipeline_runs.setter
    def pipeline_runs(self, value: list[PipelineRun]) -> None:
        self.render.pipeline_runs = value

    @property
    def last_completed_step(self) -> str | None:
        return self.render.last_completed_step

    @last_completed_step.setter
    def last_completed_step(self, value: str | None) -> None:
        self.render.last_completed_step = value

    @property
    def reconciliation_stale(self) -> bool:
        return self.render.reconciliation_stale

    @reconciliation_stale.setter
    def reconciliation_stale(self, value: bool) -> None:
        self.render.reconciliation_stale = value

    @property
    def last_reconciliation_hash(self) -> str | None:
        return self.render.last_reconciliation_hash

    @last_reconciliation_hash.setter
    def last_reconciliation_hash(self, value: str | None) -> None:
        self.render.last_reconciliation_hash = value

    def workspace_path(self) -> Path:
        workspace_dir = Path(self.meta.workspace_dir)
        return scoped(("resolve", str(workspace_dir)), workspace_dir.resolve)

    def raw_dir(self) -> Path:
        return self.workspace_path() / "raw"

    def transcripts_dir(self) -> Path:
        return self.workspace_path() / "transcripts"

    def artifacts_dir(self) -> Path:
        return workspace_artifacts_dir(self.workspace_path())

    def export_dir(self) -> Path:
        return self.workspace_path() / "export"

    def track_by_id(self, track_id: str) -> Track | None:
        return next((t for t in self.timeline.tracks if t.id == track_id), None)

    def source_by_id(self, source_id: str) -> SourceRecording | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def equivalent_source_ids(self, track_id: str, source_id: str | None) -> frozenset[str | None]:
        from podcast_mcp.util.workspace_paths import resolve_under_workspace

        selected_source = self.source_by_id(source_id) if source_id is not None else None
        if source_id is not None and selected_source is None:
            return frozenset()
        selected_path = selected_source.path if selected_source is not None else None
        track = self.track_by_id(track_id)
        if source_id is None and track is not None and track.media is not None:
            selected_path = track.media.path
        if selected_path is None:
            return frozenset({source_id})

        try:
            selected_media = resolve_under_workspace(self, selected_path)
        except (OSError, ValueError):
            return frozenset()

        def names_selected_recording(path: str) -> bool:
            try:
                return same_recording(selected_media, resolve_under_workspace(self, path))
            except (OSError, ValueError):
                return False

        source_ids: set[str | None] = {source_id}
        if (
            track is not None
            and track.media is not None
            and names_selected_recording(track.media.path)
        ):
            source_ids.add(None)
        for source in self.sources:
            if names_selected_recording(source.path):
                source_ids.add(source.id)
        return frozenset(source_ids)

    def transcript_by_key(self, key: TranscriptKey) -> Transcript | None:
        """The transcript whose identity is exactly ``(track_id, source_id)``."""
        return next((t for t in self.transcript_data.per_track if t.key == key), None)

    def transcript_for_track(self, track_id: str) -> Transcript | None:
        return next(
            (t for t in self.transcript_data.per_track if t.track_id == track_id),
            None,
        )

    def history_dir(self) -> Path:
        return self.workspace_path() / "history"

    def ensure_dirs(self) -> None:
        path = self.workspace_path()
        admission = (
            creation(path)
            if self.workspace_ref is None and not path.exists()
            else operation(project_ref(self))
        )
        with admission as ref:
            self.bind_workspace(ref)
            for directory in (
                self.raw_dir(),
                self.transcripts_dir(),
                self.artifacts_dir(),
                self.export_dir(),
                self.history_dir(),
            ):
                directory.mkdir(parents=True, exist_ok=True)


def project_file_path(workspace: Path) -> Path:
    return workspace / EPISODE_PROJECT_FILENAME


def workspace_artifacts_dir(workspace: Path | str) -> Path:
    """``artifacts/`` under a workspace dir: the single definition of that layout."""
    return Path(workspace) / "artifacts"


def record_artifacts_dir(workspace: Path | str) -> Path:
    """``artifacts/record/`` in a workspace: keeper uploads, ACKed WAVs and land locks."""
    return workspace_artifacts_dir(workspace) / "record"


def project_not_found(path: Path | str) -> CodedFileNotFoundError:
    """The refusal for a project file that does not exist (raise it)."""
    return CodedFileNotFoundError(
        f"Project not found: {path}",
        code="project_not_found",
    )


class ProjectUnreadableError(CodedError, ValueError):
    """The project file exists but is not valid project JSON (damaged or truncated)."""

    code = "project_unreadable"


def _unreadable_project(reason: str) -> ProjectUnreadableError:
    return ProjectUnreadableError(
        f"The project file is damaged and could not be read ({reason}). "
        "Restore it from a backup, or open a copy of the project."
    )


def _step_into(ann: Any, part: str | int) -> tuple[Any, bool]:
    """Where ``part`` leads from the type ``ann``: the type there (``None`` when unknown) and
    whether the segment is safe to print (an index or a name the code declares)."""
    while True:
        origin = typing.get_origin(ann)
        args = typing.get_args(ann)
        if origin is typing.Annotated:
            ann = args[0]
            continue
        if origin in (typing.Union, types.UnionType):
            rest = [a for a in args if a is not type(None)]
            if len(rest) != 1:
                return None, isinstance(part, int)
            ann = rest[0]
            continue
        break
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        if isinstance(part, str):
            for name, field in ann.model_fields.items():
                va = field.validation_alias
                if part == name or part == field.alias or (isinstance(va, str) and part == va):
                    return field.annotation, True
        return None, False
    if origin in (list, set, frozenset, tuple, collections.abc.Sequence, collections.abc.Set):
        if not isinstance(part, int):
            return None, False
        if origin is tuple and args and args[-1] is not Ellipsis:
            return (args[part] if 0 <= part < len(args) else None), True
        return (args[0] if args else None), True
    if origin is dict or (isinstance(origin, type) and issubclass(origin, collections.abc.Mapping)):
        return (args[1] if len(args) == 2 else None), False
    return None, isinstance(part, int)


def _safe_location(model: type[BaseModel], loc: tuple[int | str, ...]) -> str:
    """``loc`` of a validation error with every dict key, and every segment it cannot place, as ``*``.

    A key of the file (a speaker's name under ``meta.ingest_alignment``) must not reach an
    error text or a log: only list indexes and the field names or aliases the models declare
    are kept. Past a position this cannot resolve (a union, ``Any``), a segment that is not a
    number is ``*``.
    """
    ann: Any = model
    out: list[str] = []
    for part in loc:
        ann, keep = _step_into(ann, part) if ann is not None else (None, isinstance(part, int))
        out.append(str(part) if keep else "*")
    return ".".join(out)


def load_project(path: Path) -> EpisodeProject:
    path = Path(path)
    if not path.is_file():
        raise project_not_found(path)
    with operation(path.parent) as ref:
        project = _load_admitted_project(path)
        project.bind_workspace(WorkspaceRef(ref.path, ref.generation, path.name))
        return project


def _load_admitted_project(path: Path) -> EpisodeProject:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise project_not_found(path) from exc
    except UnicodeDecodeError as exc:
        raise _unreadable_project("not text") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _unreadable_project("not valid JSON") from exc
    if not isinstance(data, dict):
        raise _unreadable_project("not a JSON object")
    require_v2_document(data)
    try:
        project = EpisodeProject.model_validate(data)
    except ValidationError as exc:
        where = _safe_location(EpisodeProject, exc.errors()[0]["loc"])
        # Not chained: pydantic's own text prints the location with the file's dict keys in
        # it (a speaker's name), and a log of the exception would carry that text.
        raise _unreadable_project(
            f"unexpected contents at {where}" if where else "unexpected contents"
        ) from None
    # Workspace is always the directory that contains episode.sharecut.
    # Do not trust committed absolute paths (machine-specific / portable clones).
    project.meta.workspace_dir = str(path.parent.resolve())
    return project


def save_project(project: EpisodeProject, path: Path | None = None) -> Path:
    out = path or project_file_path(project.workspace_path())
    bound = project.workspace_ref
    if out.parent.resolve() != project.workspace_path().resolve():
        # A portable copy snapshots the admitted source, then explicitly creates its output.
        # The two scopes do not overlap, and the caller's loaded workspace stays bound.
        with operation(project_ref(project)) if bound is not None else nullcontext():
            payload = _portable_project_json(project)
        with creation(out.parent):
            return _write_project_json(out, payload)
    admission = (
        creation(out.parent)
        if bound is None and not out.parent.exists()
        else operation(project_ref(project) if bound else out.parent)
    )
    with admission as ref:
        saved = _write_project_json(out, _portable_project_json(project))
        if bound is None or bound.entry is None:
            project.bind_workspace(WorkspaceRef(ref.path, ref.generation, out.name))
        return saved


def _portable_project_json(project: EpisodeProject) -> str:
    project.version = SUPPORTED_PROJECT_VERSION
    # Reload resolves the actual workspace, so the serialized path stays portable.
    portable_meta = project.meta.model_copy(update={"workspace_dir": "."})
    portable_project = project.model_copy(update={"meta": portable_meta})
    return portable_project.model_dump_json(indent=2, by_alias=True)


def _write_project_json(out: Path, payload: str) -> Path:
    from podcast_mcp.util.atomic_json import write_text_atomic

    out.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(out, payload, creation_mode=0o666)
    return out
