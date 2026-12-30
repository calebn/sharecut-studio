"""The show store: one YAML file per show, edited under a lock.

A show is the facts every episode of a podcast shares: its channel facts as pins, the
host roster, the hosting address, its permanent id and the episode-number ledger. ``<directory>/<id>.yaml``
holds one. Every change is a read-modify-write under a file lock and lands by atomic
replace, so two writers (a CLI call and the Studio app, or two exports) never lose each
other's update and a reader never sees half a file.

The project stores only the show's id (``EpisodeProject.feed.show_id``). Nothing here
knows about episodes except the ledger, which maps an episode's guid to its number, and what
its feed file last had: ``audio_files`` (the audio file's name) and ``written_numbers``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, TypeVar

import yaml
from filelock import Timeout
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
)

from podcast_mcp import settings
from podcast_mcp.feed.model import (
    EpisodeFacts,
    FeedNumber,
    Person,
    ShowId,
    ShowSummary,
    usable_ledger,
)
from podcast_mcp.feed.urls import check_show_guid
from podcast_mcp.models.feed import Pin, PinAuthor
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock

T = TypeVar("T")

TITLE_KEY = "channel.title"
LOCK_WAIT_SEC = 15.0
_SLUG_MAX = 64
_VALID_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ShowFile(BaseModel):
    """What ``<id>.yaml`` holds. It is also the profile the resolver reads."""

    model_config = ConfigDict(extra="allow")

    id: ShowId
    pins: dict[str, Pin] = Field(default_factory=dict)
    roster: list[Person] = Field(default_factory=list)
    media_url: str | None = None
    ledger: dict[str, int] = Field(default_factory=dict)
    audio_files: dict[str, str] = Field(default_factory=dict)
    written_numbers: dict[str, FeedNumber] = Field(default_factory=dict)
    podcast_guid: str | None = None

    @field_validator("written_numbers", mode="before")
    @classmethod
    def _usable_numbers(cls, value: Any) -> dict[str, Any]:
        """One entry that a hand edit damaged costs the show nothing: the next write makes it."""
        rows = value.items() if isinstance(value, dict) else ()
        return {str(guid): _usable_number(row) for guid, row in rows}

    @field_validator("podcast_guid", mode="before")
    @classmethod
    def _usable_guid(cls, value: Any) -> str | None:
        try:
            return check_show_guid(value.strip()) if isinstance(value, str) else None
        except ValueError:
            return None

    @model_serializer(mode="wrap")
    def _leave_out_unused(self, dump: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """A show written before these were kept has its file as it was until one is needed."""
        data: dict[str, Any] = dump(self)
        for name in ("audio_files", "written_numbers", "podcast_guid"):
            if not data[name]:
                del data[name]
        return data


def _usable_number(row: Any) -> FeedNumber:
    try:
        last = FeedNumber.model_validate(row)
    except ValidationError:
        return FeedNumber()
    return last if last.episode is None or last.episode > 0 else FeedNumber(season=last.season)


def show_id_for(name: str) -> ShowId:
    """The file-safe id a show name spells: ASCII letters and digits joined by single hyphens.

    A name that ASCII cannot spell in full (another alphabet, or too long) also gets a short
    hash of itself, so "東京 FM" and "大阪 FM" are not one show.
    """
    folded = unicodedata.normalize("NFKD", name)
    if not any(char.isalnum() for char in folded):
        raise CodedValueError(
            "A show needs a name with letters or digits in it.", code="feed_show_name_invalid"
        )
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower().encode("ascii", "ignore").decode()).strip("-")
    if len(slug) <= _SLUG_MAX and not any(c.isalnum() and not c.isascii() for c in folded):
        return slug
    digest = hashlib.sha256(_same_name(name).encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return f"{slug[: _SLUG_MAX - 9].strip('-') or 'show'}-{digest}"


def _same_name(name: str) -> str:
    """``name`` as compared with others: ignoring case, width and how its accents are typed."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def default_directory() -> Path:
    """``PODCAST_CONFIG_DIR/shows``, with the config directory defaulting as the app's own does."""
    return settings.config_dir() / "shows"


def _checked_id(show_id: str) -> ShowId:
    if not _VALID_ID.fullmatch(show_id) or len(show_id) > _SLUG_MAX:
        raise CodedValueError(f"{show_id!r} is not a show id.", code="feed_show_unknown")
    return show_id


class ShowStore:
    """Shows on this machine, in ``directory`` (``PODCAST_CONFIG_DIR/shows``)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, show_id: ShowId) -> Path:
        return self.directory / f"{show_id}.yaml"

    @contextmanager
    def _lock(self, show_id: ShowId) -> Iterator[None]:
        with ExitStack() as stack:
            try:
                stack.enter_context(
                    hold_shared_file_lock(
                        self.directory / f".{show_id}.lock", timeout=LOCK_WAIT_SEC
                    )
                )
            except Timeout as exc:
                raise CodedValueError(
                    f"The show {show_id} is being changed by another program. Try again in a moment.",
                    code="feed_show_busy",
                ) from exc
            yield

    def _ids(self) -> list[ShowId]:
        if not self.directory.is_dir():
            return []
        return sorted(
            path.stem
            for path in self.directory.glob("*.yaml")
            if not path.name.startswith(".") and _VALID_ID.fullmatch(path.stem)
        )

    def _read(self, show_id: ShowId) -> ShowFile | None:
        path = self._path(show_id)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise self._unreadable(path, "it cannot be read") from exc
        try:
            show = ShowFile.model_validate(yaml.safe_load(text) or {})
        except (yaml.YAMLError, ValidationError) as exc:
            raise self._unreadable(path, "it is not a show file") from exc
        if show.id != show_id:
            raise self._unreadable(path, f"it says it is {show.id!r}")
        return show

    @staticmethod
    def _unreadable(path: Path, why: str) -> CodedValueError:
        return CodedValueError(
            f"The show file {path.name} cannot be used: {why}. Fix or remove it.",
            code="feed_show_unreadable",
        )

    def _write(self, show: ShowFile) -> None:
        text = yaml.safe_dump(
            show.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100
        )
        write_text_atomic(self._path(show.id), text, creation_mode=0o600)

    def shows(self) -> Sequence[ShowSummary]:
        """Every show that can be read, by id. A file that cannot be read is in ``problems``."""
        found: list[ShowSummary] = []
        for show_id in self._ids():
            try:
                show = self._read(show_id)
            except CodedValueError:
                continue
            title = show.pins.get(TITLE_KEY) if show else None
            found.append(ShowSummary(show_id, str(title.value) if title else show_id))
        return found

    def named(self, name: str) -> ShowId:
        """The show ``name`` is the id or the title of, else the id a new show of that name gets."""
        shows = self.shows()
        spelled = show_id_for(name)
        if any(show.id == name for show in shows):
            return name
        titled = [show.id for show in shows if _same_name(show.title) == _same_name(name)]
        if len(titled) > 1 and spelled not in titled:
            raise CodedValueError(
                f"{len(titled)} shows have that name. Choose one by its id: {', '.join(titled)}.",
                code="feed_show_ambiguous",
            )
        return spelled if spelled in titled or not titled else titled[0]

    def problems(self) -> list[str]:
        """One sentence for each show file that cannot be used, naming the file."""
        found: list[str] = []
        for show_id in self._ids():
            try:
                self._read(show_id)
            except CodedValueError as exc:
                found.append(str(exc))
        return found

    def profile(self, show_id: ShowId) -> ShowFile | None:
        if not _VALID_ID.fullmatch(show_id):
            return None
        return self._read(show_id)

    def create(self, name: str, by: PinAuthor = "person") -> ShowFile:
        """Make the show ``name`` spells, titled ``name`` by ``by``. An existing show is never replaced."""
        show_id = show_id_for(name)
        with self._lock(show_id):
            if self._path(show_id).exists():
                raise CodedValueError(
                    f"There is already a show called {show_id}.", code="feed_show_exists"
                )
            show = ShowFile(id=show_id, pins={TITLE_KEY: Pin(value=name.strip(), by=by)})
            self._write(show)
            return show

    def update(self, show_id: ShowId, change: Callable[[ShowFile], T]) -> T:
        """Read the show, let ``change`` edit it and save the result, all under the show's lock.

        Nothing is written when ``change`` raises or leaves the show as it was.
        """
        _checked_id(show_id)
        with self._lock(show_id):
            show = self._read(show_id)
            if show is None:
                raise CodedValueError(
                    f"There is no show called {show_id}.", code="feed_show_unknown"
                )
            before = show.model_dump(mode="json")
            result = change(show)
            if show.model_dump(mode="json") != before:
                self._write(show)
            return result

    def record_episode(self, show_id: ShowId, guid: str, facts: EpisodeFacts) -> int | None:
        """The episode number ``guid`` holds in this show, assigned once.

        A new full episode takes the pinned number when no other episode holds it. Otherwise it
        is the one after the highest of its season, or of the show for the first of a season, so
        a show that starts each season at 1 needs that number set only once. Zero, negative and
        repeated numbers in a hand-edited ledger are ignored.
        """

        def record(show: ShowFile) -> int | None:
            show.podcast_guid = show.podcast_guid or facts.podcast_guid
            show.audio_files.pop(guid, None)
            if facts.audio:
                show.audio_files[guid] = facts.audio
            if not facts.numbered:
                show.written_numbers.pop(guid, None)
                if guid in show.ledger:
                    show.written_numbers[guid] = FeedNumber(season=facts.season)
                return None
            number = usable_ledger(show.ledger, show.written_numbers).get(guid)
            if number is None:
                show.ledger.pop(guid, None)
                show.written_numbers.pop(guid, None)
                number = show.ledger[guid] = _next_number(show, facts)
            written = facts.pinned if facts.pinned and facts.pinned > 0 else number
            show.written_numbers[guid] = FeedNumber(season=facts.season, episode=written)
            return number

        return self.update(show_id, record)


def _next_number(show: ShowFile, facts: EpisodeFacts) -> int:
    """The pinned number if it is free in the season, else the one after the season's highest.

    The first episode of a season goes on from the show's highest number. An older build kept no
    season, so its episodes count for every season, until one began again at 1 after them.
    """
    held, written = usable_ledger(show.ledger, show.written_numbers), show.written_numbers
    last = {guid: number.episode for guid, number in written.items() if number.episode}
    season = {g for g, number in written.items() if g in last and number.season == facts.season}
    in_season = {last[guid] for guid in season}
    unplaced = [guid for guid in held if guid not in written]
    old = {held[guid] for guid in unplaced}
    # A trailer that was a full episode can want its number back: passed over, never counted.
    kept = {
        held[guid]
        for guid, number in written.items()
        if guid in held and not number.episode and number.season == facts.season
    }
    taken = in_season | kept | (set() if facts.season is not None else old)
    if facts.pinned and facts.pinned > 0 and facts.pinned not in taken:
        return facts.pinned
    since = list(show.ledger)[list(show.ledger).index(unplaced[-1]) + 1 :] if unplaced else []
    if not season:
        counted = set(last.values()) | old
    elif any(guid in season and last[guid] == 1 for guid in since):
        counted = in_season
    else:
        counted = in_season | old
    number = max(counted, default=0) + 1
    while number in kept:
        number += 1
    return number
