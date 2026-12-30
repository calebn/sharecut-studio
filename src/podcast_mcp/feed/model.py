"""Wire and domain types for the podcast listing.

``FeedView`` serializes to the shape ``gui/web/src/types/feedView.ts`` declares:
``FeedView.wire()`` is the one place that spells it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from podcast_mcp.feed.grounded_copy import ShowNoteEntry
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.feed import FieldValue, Pin, PinAuthor

FieldKey = str
ShowId = str

T = TypeVar("T")


class WireModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class SetEdit(WireModel):
    op: Literal["set"] = "set"
    key: FieldKey
    value: FieldValue
    link: bool = False
    """For ``show`` only: ``value`` is the id of a show that must exist; it is never taken as a name."""


class UnsetEdit(WireModel):
    op: Literal["unset"] = "unset"
    key: FieldKey


FeedEdit = Annotated[SetEdit | UnsetEdit, Field(discriminator="op")]

FeedCommand = Literal["export_episode", "create_show", "link_show", "choose_art", "write_feed"]


class EditFix(WireModel):
    kind: Literal["edit"] = "edit"
    edit: FeedEdit


class InputFix(WireModel):
    """Only a person can supply the value for ``key``; a surface asks, then sends a set."""

    kind: Literal["input"] = "input"
    key: FieldKey


class CommandFix(WireModel):
    kind: Literal["command"] = "command"
    command: FeedCommand
    args: dict[str, str] | None = None


Fix = Annotated[EditFix | InputFix | CommandFix, Field(discriminator="kind")]


class Derived(WireModel):
    kind: Literal["derived"] = "derived"
    rule: str


class Inherited(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    kind: Literal["inherited"] = "inherited"
    from_: FieldKey = Field(alias="from")


def inherited(from_key: FieldKey) -> Inherited:
    return Inherited.model_validate({"from": from_key})


class Measured(WireModel):
    kind: Literal["measured"] = "measured"
    file: str


class Minted(WireModel):
    kind: Literal["minted"] = "minted"
    at: str


class Pinned(WireModel):
    kind: Literal["pinned"] = "pinned"
    by: PinAuthor
    drifted: bool = False


class Pending(WireModel):
    kind: Literal["pending"] = "pending"
    why: str
    fix: Fix | None = None


Resolved = Derived | Inherited | Measured | Minted | Pinned
Provenance = Annotated[Resolved | Pending, Field(discriminator="kind")]


class Fact(WireModel, Generic[T]):
    value: T | None
    source: Provenance

    @model_validator(mode="after")
    def _value_iff_known(self) -> Fact[T]:
        if (self.value is None) != isinstance(self.source, Pending):
            raise ValueError("a fact has a value exactly when it is not pending")
        return self


class Art(WireModel):
    src: str
    alt: str


class FeedChapter(WireModel):
    at: float
    title: str


class Credit(WireModel):
    name: str
    role: str
    group: str | None = None
    img: str | None = None
    href: str | None = None


TranscriptFormat = Literal["VTT", "SRT", "TXT"]

# Order of the supported exports in the feed and the preference for the notes link.
TRANSCRIPT_FORMAT_BY_EXTENSION: dict[str, TranscriptFormat] = {
    "vtt": "VTT",
    "srt": "SRT",
    "txt": "TXT",
}


class Transcript(WireModel):
    format: TranscriptFormat
    language: str


class Soundbite(WireModel):
    title: str
    start: float
    end: float


class AudioFile(WireModel):
    mime: str
    bytes: int


class Sections(WireModel):
    art: Fact[Art]
    audio: Fact[AudioFile]
    chapters: Fact[list[FeedChapter]]
    credits: Fact[list[Credit]]
    transcripts: Fact[list[Transcript]]
    soundbites: Fact[list[Soundbite]]


class ShowSuggestion(WireModel):
    language: str
    hosts: list[Credit]


class NoShow(WireModel):
    kind: Literal["none"] = "none"
    suggest: ShowSuggestion


class ShowChoice(WireModel):
    id: ShowId
    title: str


class ChooseShow(WireModel):
    kind: Literal["choose"] = "choose"
    shows: list[ShowChoice]


class ReadyShow(WireModel):
    kind: Literal["ready"] = "ready"
    id: ShowId


ShowState = Annotated[NoShow | ChooseShow | ReadyShow, Field(discriminator="kind")]

Severity = Literal["blocker", "warn", "info"]
FileState = Literal["none", "current", "stale"]


class Finding(WireModel):
    key: FieldKey | None
    severity: Severity
    platform: str | None
    message: str
    fix: Fix | None
    chapter_at: float | None = Field(default=None, alias="chapterAt")


ScalarFact = Fact[FieldValue]


class FeedView(WireModel):
    show: ShowState
    channel: dict[FieldKey, ScalarFact]
    item: dict[FieldKey, ScalarFact]
    sections: Sections
    notes_html: str = Field(alias="notesHtml")
    drift_detail: dict[FieldKey, str] | None = Field(default=None, alias="driftDetail")
    findings: list[Finding]
    file: FileState

    def wire(self) -> dict[str, Any]:
        """The JSON object the web app and every adapter exchange (camelCase, absent when unset)."""
        data = self.model_dump(mode="json", by_alias=True)
        if not data["driftDetail"]:
            del data["driftDetail"]
        return _drop_unset_wire_keys(data)


_OPTIONAL_WIRE_KEYS = frozenset({"args", "group", "img", "href", "chapterAt"})


def _drop_unset_wire_keys(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            key: _drop_unset_wire_keys(value)
            for key, value in node.items()
            if not (key in _OPTIONAL_WIRE_KEYS and value is None)
        }
    if isinstance(node, list):
        return [_drop_unset_wire_keys(item) for item in node]
    return node


@dataclass(frozen=True)
class Person:
    name: str
    role: str = "host"
    group: str = "cast"
    img: str | None = None
    href: str | None = None


class FeedNumber(BaseModel):
    """The season and episode number that an episode's feed file last had.

    An episode that lost its number, such as one that became a trailer, has no ``episode``: the
    ledger keeps the number for the day it is a full episode again.
    """

    season: int | None = None
    episode: int | None = None


def usable_ledger(
    ledger: Mapping[str, int], written: Mapping[str, FeedNumber] | None = None
) -> dict[str, int]:
    """The ledger entries that are positive and, unless a feed file had them, not repeated.

    A number that a feed file had stays the episode's: each season can have its own 1.
    """
    kept: dict[str, int] = {}
    held: set[int] = set()
    for guid, number in ledger.items():
        if number > 0 and (number not in held or guid in (written or {})):
            kept[guid] = number
            held.add(number)
    return kept


@dataclass(frozen=True)
class ShowSummary:
    id: ShowId
    title: str


class ShowProfile(Protocol):
    """What a show contributes to a listing: channel pins, a roster and the hosting template."""

    @property
    def id(self) -> ShowId: ...

    @property
    def pins(self) -> Mapping[str, Pin]: ...

    @property
    def roster(self) -> Sequence[Person]: ...

    @property
    def media_url(self) -> str | None: ...

    @property
    def ledger(self) -> Mapping[str, int]:
        """Episode numbers by guid, assigned when each episode's feed file is first written."""
        ...

    @property
    def audio_files(self) -> Mapping[str, str]:
        """The name of each episode's audio file by guid, as its feed file last named it."""
        ...

    @property
    def written_numbers(self) -> Mapping[str, FeedNumber]:
        """The season and number of each full episode by guid, as its feed file last had them."""
        ...

    @property
    def podcast_guid(self) -> str | None:
        """The show's permanent id, made when its first feed file is written."""
        ...


@dataclass(frozen=True)
class EpisodeFacts:
    """What a feed file that is about to be written tells its show.

    ``numbered`` is false for a trailer or a bonus episode. ``audio`` is the name of the audio
    file, or None for one that isn't at the show's hosting address. ``podcast_guid`` becomes the
    show's when it has none.
    """

    numbered: bool = True
    season: int | None = None
    pinned: int | None = None
    audio: str | None = None
    podcast_guid: str | None = None


class ShowSource(Protocol):
    """Where shows come from: the show store on a machine, ``NoShows`` when there is none."""

    def shows(self) -> Sequence[ShowSummary]: ...

    def profile(self, show_id: ShowId) -> ShowProfile | None: ...

    def problems(self) -> Sequence[str]:
        """One sentence for each show file that cannot be used."""
        ...

    def record_episode(self, show_id: ShowId, guid: str, facts: EpisodeFacts) -> int | None:
        """Keep what the show needs of the episode, and answer its number, or None without one."""
        ...


class NoShows:
    """A source with no shows: it has nothing to read and nothing to number."""

    def shows(self) -> Sequence[ShowSummary]:
        return ()

    def profile(self, show_id: ShowId) -> ShowProfile | None:
        return None

    def problems(self) -> Sequence[str]:
        return ()

    def record_episode(self, show_id: ShowId, guid: str, facts: EpisodeFacts) -> int | None:
        return None


@dataclass(frozen=True)
class ExportFile:
    name: str
    bytes: int
    seconds: float | None = None


@dataclass(frozen=True)
class ExportFiles:
    """What the export directory holds for this episode, gathered once per read."""

    audio: ExportFile | None = None
    wav: ExportFile | None = None
    transcripts: tuple[ExportFile, ...] = ()
    feed_xml: str | None = None
    chapters_current: bool = True
    """Whether the chapters file holds the chapters the episode has now, if it has any."""


@dataclass(frozen=True)
class FeedInputs:
    project: EpisodeProject
    show: ShowProfile | None = None
    shows: Sequence[ShowSummary] = ()
    files: ExportFiles = field(default_factory=ExportFiles)
    # The show's artwork file on this machine, when the show names one instead of an address.
    show_art: ExportFile | None = None
    # Why podcast apps would refuse that picture, and whether the copy in the export is it.
    show_art_problem: str | None = None
    show_art_copied: bool = True
    # Show files that could not be used, one sentence each naming the file.
    show_problems: tuple[str, ...] = ()
    # Why the show this episode is linked to cannot be used, when its file is unreadable.
    show_unreadable: str | None = None
    # Accepted transcript-grounded show-note bullets & link callouts (#4459).
    show_note_bullets: tuple[ShowNoteEntry, ...] = ()
    # How long the show is now, when it was edited since the exported audio was made.
    edited_seconds: float | None = None
