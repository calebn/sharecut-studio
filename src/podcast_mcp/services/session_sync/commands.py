"""Typed transport commands - all writers (agent/viewer/cli) use these."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, cast, get_args
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from podcast_mcp.models.actor import AGENT_AUTHOR_PREFIX
from podcast_mcp.services.session_sync.results import (
    CommandType,
    PresenceMetaDict,
    SessionAccess,
    SyncCommandRow,
    TransportRole,
)
from podcast_mcp.util.timeline_zoom import min_viewport_span_sec

# Share-guest client ids start with this; the GUI mirrors it (presence/followSync.ts).
GUEST_CLIENT_ID_PREFIX = "guest-"


def retry_command_id(
    *,
    client_id: str,
    client_seq: int,
    role: str,
    type: str,
    payload: dict[str, Any],
    causation_id: str | None = None,
) -> str:
    """Stable identity for explicit commands whose transport omitted an ID."""
    encoded = json.dumps(
        [client_id, client_seq, role, type, payload, causation_id],
        sort_keys=True,
        separators=(",", ":"),
    )
    return "derived-" + hashlib.sha256(encoded.encode()).hexdigest()


TRANSPORT_FIELDS = frozenset(
    {
        "playhead_sec",
        "is_playing",
        "audition_mode",
        "region",
        "source",
        "track_id",
        "query",
        "match_index",
        "selection",
        "agent_selection_seq",
        "agent_audition",
        "viewer_mute",
        "solo_tracks",
        "tier",
        "dry_run",
        "wav",
        "compare_segments",
    }
)


@dataclass(frozen=True)
class AgentPlaySubmission:
    """Parameters for submitting an agent play or browser-audition command."""

    timeline_start_sec: float
    timeline_end_sec: float
    source: str
    tier: str
    dry_run: bool
    query: str | None = None
    match_index: int | None = None
    wav: str | Path | None = None
    compare_segments: list[dict[str, Any]] | None = None
    selection: dict[str, Any] | None = None


@dataclass
class SyncCommand:
    type: CommandType
    payload: dict[str, Any]
    client_id: str
    role: TransportRole
    client_seq: int | None
    command_id: str = field(default_factory=lambda: uuid4().hex)
    causation_id: str | None = None
    access: SessionAccess | None = None

    def to_row(self) -> SyncCommandRow:
        return {
            "command_id": self.command_id,
            "client_id": self.client_id,
            "client_seq": self.client_seq,
            "role": self.role,
            "type": self.type,
            "payload": self.payload,
            "causation_id": self.causation_id,
        }


def audition_mode_from_source(source: str | None) -> str:
    if not source:
        return "mix"
    if source.startswith("track:") or "track:" in source:
        return "raw"
    if (
        source.startswith("processed:")
        or "processed:" in source
        or source.startswith("follow-transcript:processed")
    ):
        return "fx"
    return "mix"


PRESENCE_COLOR_COUNT = 8
RESERVED_DISPLAY_NAMES = frozenset({"host", "agent", "daw"})
_FNV_OFFSET = 2166136261
_FNV_PRIME = 16777619
_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_NON_WORD_RE = re.compile(r"[\W_]+$")
_MAX_DISPLAY_NAME = 40
GUEST_FALLBACK_NAME = "Guest"
_GUEST_NAME_MARKUP = str.maketrans("", "", "<>")
_GUEST_NAME_INPUT_MAX = 200

PresenceSelectionKind = Literal[
    "clip",
    "track",
    "comment",
    "social",
    "chapter",
    "marker",
    "pending",
    "seam",
    "transcriptWord",
    "transcriptRange",
    "envelopePoint",
]

_ANCHOR_RE = r"^[a-z0-9][a-z0-9_.:-]{0,95}$"
PresenceTab = Literal["transcript", "history", "impact", "tighten", "pipeline", "comments"]
PRESENCE_TABS = set(get_args(PresenceTab))
PresenceMobileMode = Literal["listen", "timeline", "text", "more"]
PresenceAudition = Literal["mix", "fx", "raw"]
PresenceSec = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
_PRESENCE_SEC: TypeAdapter[float] = TypeAdapter(PresenceSec)


class PresenceCursor(BaseModel):
    model_config = ConfigDict(extra="ignore")
    t_sec: PresenceSec | None = None
    track_id: str | None = Field(default=None, max_length=64)
    lane_pos: float | None = Field(default=None, ge=0, le=512, allow_inf_nan=False)
    anchor: str | None = Field(default=None, pattern=_ANCHOR_RE)
    x: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    y: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def _shape(self) -> PresenceCursor:
        if self.anchor is None and self.t_sec is None:
            raise ValueError("cursor needs t_sec or anchor")
        return self


# Shortest viewport span a client may publish (contracts/timeline-zoom.json,
# shared with the GUI).
MIN_VIEWPORT_SPAN_SEC = min_viewport_span_sec()


class PresenceViewport(BaseModel):
    """The time window a follower should show: a padded phone timeline
    scrolled before 0 publishes ``[0, span]`` (the leader's span, so followers
    keep its zoom), which can be wider than the range actually on screen."""

    model_config = ConfigDict(extra="ignore")
    start_sec: PresenceSec
    end_sec: PresenceSec

    @model_validator(mode="after")
    def _span(self) -> PresenceViewport:
        if self.end_sec - self.start_sec < MIN_VIEWPORT_SPAN_SEC:
            raise ValueError(f"viewport span must be >= {MIN_VIEWPORT_SPAN_SEC}s")
        return self


class PresenceTransport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    playing: bool
    playhead_sec: PresenceSec
    rate: float = Field(default=1.0, ge=-4.0, le=4.0, allow_inf_nan=False)
    stamped_ns: int | None = None

    @field_validator("rate")
    @classmethod
    def _rate_speed_bounds(cls, value: float) -> float:
        if abs(value) < 0.5:
            raise ValueError("transport rate magnitude must be >= 0.5")
        return value


class PresenceSelection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: PresenceSelectionKind
    id: str | None = Field(default=None, max_length=160)
    track_id: str | None = Field(default=None, max_length=64)
    source_id: str | None = Field(default=None, max_length=64)
    time: PresenceSec | None = None
    word_index: int | None = Field(default=None, ge=0)
    word_end: int | None = Field(default=None, ge=0)


class PresenceUi(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tab: PresenceTab | None = None
    mobile_mode: PresenceMobileMode | None = None
    transcript_anchor: str | None = Field(default=None, pattern=_ANCHOR_RE)
    audition: PresenceAudition | None = None
    viewer_mute: list[str] = Field(default_factory=list, max_length=64)
    solo: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("viewer_mute", "solo")
    @classmethod
    def _ids(cls, v: list[str]) -> list[str]:
        return [s[:64] for s in v if isinstance(s, str) and s]


class PresenceEditingRegion(BaseModel):
    """Active edit range/region published while the host edits or holds a live selection."""

    model_config = ConfigDict(extra="ignore")
    start_sec: PresenceSec
    end_sec: PresenceSec
    track_id: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _range_order(self) -> PresenceEditingRegion:
        if self.end_sec < self.start_sec:
            raise ValueError("editing region end_sec must be >= start_sec")
        return self


class PresenceMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")
    display_name: str | None = Field(default=None, max_length=_MAX_DISPLAY_NAME)
    color_index: int | None = Field(default=None, ge=0, le=7)
    cursor: PresenceCursor | None = None
    selection: PresenceSelection | None = None
    editing: PresenceEditingRegion | None = None
    viewport: PresenceViewport | None = None
    transport: PresenceTransport | None = None
    following: str | None = Field(default=None, max_length=64)
    ui: PresenceUi | None = None


def presence_color_index(client_id: str) -> int:
    """Deterministic FNV-1a 32-bit hash of ``client_id`` into 0..7."""
    h = _FNV_OFFSET
    for byte in client_id.encode("utf-8"):
        h ^= byte
        h = (h * _FNV_PRIME) & 0xFFFFFFFF
    return h % PRESENCE_COLOR_COUNT


def _reserved_key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _TRAILING_NON_WORD_RE.sub("", folded)


def sanitize_display_name(raw: Any, *, guest: bool = False) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raw = str(raw)
    chars: list[str] = []
    for ch in raw:
        if unicodedata.category(ch) in {"Cc", "Cf", "Cs"}:
            continue
        chars.append(ch)
    text = _WHITESPACE_RE.sub(" ", "".join(chars)).strip()
    if not text:
        return None
    text = text[:_MAX_DISPLAY_NAME]
    key = _reserved_key(text)
    if guest and key in RESERVED_DISPLAY_NAMES:
        suffix = " (guest)"
        text = (text[: _MAX_DISPLAY_NAME - len(suffix)] + suffix)[:_MAX_DISPLAY_NAME]
    elif guest and key.startswith(AGENT_AUTHOR_PREFIX):
        text = f"{GUEST_FALLBACK_NAME} {text}"[:_MAX_DISPLAY_NAME]
    return text


def guest_display_name(raw: Any) -> str:
    """The label a guest's comment or reply carries: a display name, never a credential.

    Angle brackets, control, format (zero-width) and lone-surrogate characters
    and runs of whitespace are removed, the result is capped, a reserved name
    (Host, Agent, DAW, compared after NFKC folding and without trailing
    punctuation) is suffixed so a guest cannot pass as one, and a blank name
    falls back to ``Guest``.
    """
    text = sanitize_display_name(
        "" if raw is None else str(raw)[:_GUEST_NAME_INPUT_MAX].translate(_GUEST_NAME_MARKUP),
        guest=True,
    )
    return text or GUEST_FALLBACK_NAME


def normalize_presence_meta(raw: Any, *, guest: bool = False) -> PresenceMetaDict | None:
    """Validate presence meta. Returns None on invalid input (never raise)."""
    if raw is None or not isinstance(raw, dict):
        return None
    payload = dict(raw)
    if "display_name" in payload:
        payload["display_name"] = sanitize_display_name(payload.get("display_name"), guest=guest)
    ui = payload.get("ui")
    if isinstance(ui, dict) and "tab" in ui:
        tab = ui.get("tab")
        if tab not in PRESENCE_TABS:
            ui = dict(ui)
            ui.pop("tab", None)
            payload["ui"] = ui
    try:
        model = PresenceMeta.model_validate(payload)
    except ValidationError:
        return None
    return cast(PresenceMetaDict, model.model_dump(exclude_unset=True))


def normalize_presence_playhead(raw: Any) -> float | None:
    """Validate a playhead with the ``PresenceSec`` rule. Returns None when invalid (never raise).

    ``SyncStore.touch_client`` treats None as "no change", so an invalid value keeps the
    client's last good playhead (its ghost stays put) instead of clearing it.
    """
    if raw is None:
        return None
    try:
        return _PRESENCE_SEC.validate_python(raw)
    except ValidationError:
        return None


def track_id_from_source(source: str | None) -> str | None:
    if not source:
        return None
    if source.startswith("processed:"):
        return source.split(":", 1)[1] or None
    if source.startswith("track:"):
        return source.split(":", 1)[1] or None
    if "processed:" in source:
        return source.rsplit(":", 1)[-1] or None
    return None
