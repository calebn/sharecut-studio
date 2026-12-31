"""Row types, validation adapters, derive helpers, and row builders for feed fields."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BeforeValidator, StringConstraints, TypeAdapter

from podcast_mcp.clips.heard import clips_as_heard
from podcast_mcp.engines.timeline_render import heard_duration_sec
from podcast_mcp.export.chapters import chapters_in_show
from podcast_mcp.export.names import name_key
from podcast_mcp.feed import extras
from podcast_mcp.feed.artwork import cover_file_name
from podcast_mcp.feed.model import (
    TRANSCRIPT_FORMAT_BY_EXTENSION,
    Art,
    AudioFile,
    CommandFix,
    Credit,
    Derived,
    FeedChapter,
    FeedInputs,
    Finding,
    Fix,
    InputFix,
    Measured,
    Minted,
    Pinned,
    Resolved,
    Severity,
    ShowProfile,
    Soundbite,
    Transcript,
    inherited,
    usable_ledger,
)
from podcast_mcp.feed.notes import NotesParts, clean_text, compose_notes, transcript_href
from podcast_mcp.feed.urls import (
    audio_mime,
    check_art_ref,
    check_https_url,
    check_media_template,
    check_show_guid,
    hosted_url,
    is_local_art,
    podcast_guid,
    stem_of,
)
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.models.feed import Pin
from podcast_mcp.util.chapter_clock import chapter_clock
from podcast_mcp.util.tracks import plays_only_segments


@dataclass(frozen=True)
class Found:
    value: Any
    source: Resolved


@dataclass(frozen=True)
class Missing:
    why: str
    fix: Fix | None = None
    need: Need | None = None
    #: False where the row stays empty on purpose, so nobody is asked for it.
    needed: bool = True


Auto = Found | Missing


@dataclass
class Resolution:
    """The rows resolved so far, handed to each row's ``derive`` and ``checks``."""

    inputs: FeedInputs
    pins: Mapping[str, Pin]
    facts: dict[str, Auto] = field(default_factory=dict)
    # Pinned rows whose stored value is not the kind of value the row takes (a hand edit).
    unusable_pins: set[str] = field(default_factory=set)
    refused_pins: dict[str, str] = field(default_factory=dict)

    @property
    def show(self) -> ShowProfile | None:
        return self.inputs.show

    def value(self, key: str) -> Any:
        fact = self.facts.get(key)
        return fact.value if isinstance(fact, Found) else None

    @property
    def media_template(self) -> str | None:
        template = self.value("channel.mediaUrl")
        return template if isinstance(template, str) else None


@dataclass(frozen=True)
class AtSource:
    """A row edited where its source lives, never in the listing."""

    owner: Literal["chapters", "clips", "speakers", "transcript", "roster"]
    where: str


Edit = Literal["pin", "mint", "none"] | AtSource


@dataclass(frozen=True)
class Tag:
    """A feed tag a row feeds. ``path`` may nest with ``/``; ``attr`` makes the value an attribute."""

    path: str
    attr: str | None = None
    fixed: tuple[tuple[str, str], ...] = ()
    cdata: bool = False
    # Reads the value into the element's attributes, text and children (``extras.py``).
    shape: extras.Shape | None = None


@dataclass(frozen=True)
class Need:
    """What a missing row costs. ``message`` defaults to the row's own reason."""

    severity: Severity
    platform: str | None
    message: str | None = None


Check = Callable[["Resolution", Found], Iterable[Finding]]


@dataclass(frozen=True)
class FieldSpec:
    key: str
    scope: Literal["show", "episode"]
    label: str
    help: str
    value: TypeAdapter[Any]
    edit: Edit
    tags: tuple[Tag, ...] = ()
    derive: Callable[[Resolution], Auto] | None = None
    inherit: str | None = None
    section: Literal["art", "audio", "chapters", "credits", "transcripts", "soundbites"] | None = (
        None
    )
    missing: str = ""
    ask: bool = True
    listed: Literal["always", "known", "pinned"] = "always"
    needs: Need | None = None
    checks: tuple[Check, ...] = ()
    drift_hint: str | None = None
    pin_shape: Callable[[Resolution, Any], Any] | None = None
    # Turns a pinned value into the fact it stands for, which may be pending (hosting not known yet).
    pin_resolve: Callable[[Resolution, Any], Auto] | None = None
    # Where files live is the host's to say: a share link never pins this row.
    host_only: bool = False


@dataclass(frozen=True, slots=True)
class ShowPolicy:
    """Editing, listing, and host-only rules for a show-scoped field."""

    edit: Edit = "pin"
    listed: Literal["always", "known", "pinned"] = "always"
    missing: str = "Set once for the show."
    pin_resolve: Callable[[Resolution, Any], Auto] | None = None
    host_only: bool = False


ShowGuid = Annotated[str, AfterValidator(check_show_guid)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Https = Annotated[str, AfterValidator(check_https_url)]
ArtRef = Annotated[str, AfterValidator(check_art_ref)]
Template = Annotated[str, AfterValidator(check_media_template)]
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*")


def _check_email(value: str) -> str:
    if _EMAIL.fullmatch(value) is None:
        raise extras.err("must be an email address with a name, an @ and a domain")
    return value


def _check_language(value: str) -> str:
    if _LANGUAGE_CODE.fullmatch(value) is None:
        raise extras.err("must be a language code of two or three letters, with an optional region")
    return value


Email = Annotated[str, StringConstraints(max_length=254), AfterValidator(_check_email)]
Language = Annotated[str, AfterValidator(_check_language)]

TEXT_ADAPTER = TypeAdapter(Text)
BOOL_ADAPTER = TypeAdapter(bool)


MAX_NUMBER = 999_999
NAME_MAX = 128


COUNT_RANGE_RULE = f"must be between 1 and {MAX_NUMBER}"


def _count(value: int) -> int:
    if not 1 <= value <= MAX_NUMBER:
        raise extras.err(COUNT_RANGE_RULE)
    return value


def _not_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise extras.err("must be a whole number")
    return value


NUMBER_ADAPTER = TypeAdapter(Annotated[int, BeforeValidator(_not_bool), AfterValidator(_count)])
EPISODE_TYPE_ADAPTER = TypeAdapter(Literal["full", "trailer", "bonus"])


def iso_z(moment: datetime) -> str:
    aware = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return aware.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_moment(value: str) -> datetime:
    """An ISO 8601 date or time as UTC: a bare time is UTC and a bare date is midnight UTC."""
    moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


def _check_iso(value: str) -> str:
    """The moment in UTC, or the date alone when no time was given: a page shows that day as it
    is, where midnight UTC would be the evening before in America."""
    try:
        moment = iso_z(parse_moment(value))
    except (ValueError, OverflowError):
        raise extras.err("must be an ISO 8601 date or time") from None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return moment


MOMENT_ADAPTER = TypeAdapter(Annotated[str, AfterValidator(_check_iso)])

EXPORT = CommandFix(command="export_episode")
# A mix can end a little after the last clip, and the duration is in whole seconds.
_EXPORTED_LENGTH_SLACK_SEC = 1.0
CHOOSE_ART = CommandFix(command="choose_art")


def derive_title(res: Resolution) -> Auto:
    name = clean_text(res.inputs.project.name).strip()
    if not name:
        return Missing("The episode needs a name.", InputFix(key="item.title"))
    return Found(name, Derived(rule="the project name"))


def derive_pub_date(res: Resolution) -> Auto:
    first = res.inputs.project.feed.first_exported_at
    if first is None:
        return Missing("Set when you export.", EXPORT)
    return Found(iso_z(parse_moment(first)), Derived(rule="the first export"))


def derive_guid(res: Resolution) -> Auto:
    feed = res.inputs.project.feed
    if feed.guid is None:
        return Missing("Created when you write the feed file.", None)
    if not feed.guid.strip() or clean_text(feed.guid) != feed.guid:
        return Missing(
            "Restore the episode's original guid before writing the feed file.",
            need=Need("blocker", "RSS"),
        )
    at = iso_z(parse_moment(feed.first_exported_at)) if feed.first_exported_at else ""
    return Found(feed.guid, Minted(at=at))


def _audio_missing(res: Resolution) -> Missing:
    if res.inputs.files.wav is not None:
        return Missing("Only a WAV was exported. Hosts need an MP3 or M4A.", EXPORT)
    return Missing("Size and length come from the export.", EXPORT)


def derive_enclosure_url(res: Resolution) -> Auto:
    template = res.media_template
    if template is None:
        return Missing("Where will this be hosted?", InputFix(key="item.enclosure.url"))
    audio = res.inputs.files.audio
    if audio is None:
        return _audio_missing(res)
    return Found(
        hosted_url(template, audio.name), Derived(rule="the hosting address and the export")
    )


def check_audio_name_is_its_own(res: Resolution, found: Found) -> Iterable[Finding]:
    """Two episodes called "Bonus" would both be ``Bonus.mp3`` at the show's hosting address."""
    audio, show = res.inputs.files.audio, res.show
    if isinstance(found.source, Pinned) or audio is None or show is None:
        return
    own = res.inputs.project.feed.guid
    if any(
        guid != own and name_key(name) == name_key(audio.name)
        for guid, name in show.audio_files.items()
    ):
        yield Finding(
            key="item.enclosure.url",
            severity="warn",
            platform=None,
            message=f"Another episode of this show uses the file name {audio.name} too. "
            "Uploading this one would replace its audio. Rename this episode, then export it again.",
            fix=None,
        )


def derive_enclosure_length(res: Resolution) -> Auto:
    audio = res.inputs.files.audio
    if audio is None:
        return _audio_missing(res)
    return Found(audio.bytes, Measured(file=audio.name))


def derive_enclosure_type(res: Resolution) -> Auto:
    audio = res.inputs.files.audio
    mime = audio_mime(audio.name) if audio else None
    if mime is None:
        return _audio_missing(res)
    return Found(mime, Derived(rule="the audio format"))


def derive_duration(res: Resolution) -> Auto:
    wav = res.inputs.files.wav
    if wav is None or wav.seconds is None:
        return Missing("Measured from the export.", None)
    return Found(round(wav.seconds), Measured(file=wav.name))


def derive_episode_type(_: Resolution) -> Auto:
    return Found("full", Derived(rule="the default"))


def derive_art(res: Resolution) -> Auto:
    src = res.value("channel.image")
    if not isinstance(src, str):
        return Missing("Artwork comes from your show.", CHOOSE_ART)
    return Found(art_for(res, src), inherited("channel.image"))


def art_for(res: Resolution, src: str) -> Art:
    show = res.value("channel.title")
    return Art(src=src, alt=f"{show} cover art" if isinstance(show, str) else "Cover art")


def derive_audio(res: Resolution) -> Auto:
    audio = res.inputs.files.audio
    mime = audio_mime(audio.name) if audio else None
    if audio is None or mime is None:
        return _audio_missing(res)
    return Found(AudioFile(mime=mime, bytes=audio.bytes), Measured(file=audio.name))


def _plural(count: int, noun: str) -> str:
    return "none" if count == 0 else f"{count} {noun}{'' if count == 1 else 's'}"


def derive_chapters(res: Resolution) -> Auto:
    marks = sorted(chapters_in_show(res.inputs.project), key=lambda c: c.time)
    chapters = [FeedChapter(at=c.time, title=clean_text(c.title)) for c in marks]
    return Found(chapters, Derived(rule=_plural(len(chapters), "chapter")))


def transcript_feed_language(project: EpisodeProject) -> str | None:
    if not project.transcripts:
        return None
    value = project.transcripts[0].language
    return value if value.strip() and clean_text(value) == value else None


def derive_transcripts(res: Resolution) -> Auto:
    project = res.inputs.project
    language = (transcript_feed_language(project) or "") if project.transcripts else "en"
    formats = TRANSCRIPT_FORMAT_BY_EXTENSION
    found = [
        Transcript(format=fmt, language=language)
        for file in res.inputs.files.transcripts
        if (fmt := formats.get(Path(file.name).suffix[1:].lower())) is not None
    ]
    rule = "the exported transcripts" if found else "none"
    return Found(found, Derived(rule=rule))


def derive_soundbites(res: Resolution) -> Auto:
    project = res.inputs.project
    ends = heard_duration_sec(project)
    approved = [
        c for c in project.social_clip_candidates if c.approved and (ends <= 0 or c.start < ends)
    ]
    clips = [
        Soundbite(title=clean_text(c.title_suggestion or "")[:NAME_MAX], start=c.start, end=c.end)
        for c in clips_as_heard(project, approved)
    ]
    return Found(clips, Derived(rule=_plural(len(clips), "approved clip")))


PERSON_ATTRS = ("role", "group", "img", "href", "exclude")
PERSON_KEY = re.compile(
    r"^item\.person\[(?P<name>.+)\]\.(?P<attr>" + "|".join(PERSON_ATTRS) + ")$", re.DOTALL
)


def person_key(name: str, attr: str) -> str:
    return f"item.person[{name}].{attr}"


def _roster(res: Resolution) -> dict[str, Any]:
    return {clean_text(p.name).casefold(): p for p in (res.show.roster if res.show else ())}


def speakers(res: Resolution, *, heard: bool = False) -> list[str]:
    """The people who talk: no lane of a saved segment, nor the one for words said over each other.

    *heard* leaves out who is on muted tracks only.
    """
    project = res.inputs.project
    crosstalk = {split.crosstalk_lane for split in project.editorial.speaker_splits}
    seen: dict[str, str] = {}
    for track in project.tracks:
        name = clean_text(track.speaker or "").strip()
        if (
            track.role is TrackRole.DIALOGUE
            and name
            and not (heard and track.muted)
            and track.id not in crosstalk
            and not plays_only_segments(project, track.id)
        ):
            seen.setdefault(name.casefold(), name)
    return list(seen.values())


def credited(res: Resolution) -> list[str]:
    """The speakers to list: who is heard, unless ``exclude`` was set for them by hand."""
    heard = {name.casefold() for name in speakers(res, heard=True)}
    by_hand = {n: p.value for n in speakers(res) if (p := res.pins.get(person_key(n, "exclude")))}
    return [n for n in speakers(res) if by_hand.get(n, n.casefold() not in heard) is not True]


def show_person_key(name: str, attr: str) -> str:
    return f"channel.person[{clean_text(name)}].{attr}"


_LISTED_DEFAULTS = {"role": "host", "group": "cast", "img": None, "href": None}


def _listed_value(res: Resolution, person: Any, attr: str) -> Any:
    """A host-list value once cleaned; its default when it is empty then or its rule refuses it."""
    value = getattr(person, attr)
    if not isinstance(value, str):
        return _LISTED_DEFAULTS[attr]
    key = show_person_key(person.name, attr)
    if key in res.refused_pins or key in res.unusable_pins or not clean_text(value):
        return _LISTED_DEFAULTS[attr]
    return value


def canonical_role(value: str) -> str:
    return " ".join(value.split()).casefold()


def derive_credits(res: Resolution) -> Auto:
    roster = _roster(res)
    people: list[Credit] = []
    for name in credited(res):
        listed = roster.get(name.casefold())
        base = (
            {a: _listed_value(res, listed, a) for a in _LISTED_DEFAULTS}
            if listed
            else {"role": "guest", "group": "cast", "img": None, "href": None}
        )
        withheld = res.refused_pins.keys() | res.unusable_pins
        pinned = {
            a: p.value
            for a in base
            if (p := res.pins.get(key := person_key(name, a))) and key not in withheld
        }
        merged = {**base, **pinned}
        people.append(
            Credit(
                name=name,
                role=canonical_role(clean_text(str(merged["role"]))),
                group=None if merged["group"] == "cast" else clean_text(str(merged["group"])),
                img=clean_text(merged["img"]) if isinstance(merged["img"], str) else None,
                href=clean_text(merged["href"]) if isinstance(merged["href"], str) else None,
            )
        )
    return Found(people, Derived(rule=_plural(len(people), "speaker")))


def check_unmatched_guests(res: Resolution, found: Found) -> Iterable[Finding]:
    roster = _roster(res)
    for credit in found.value:
        if credit.name.casefold() in roster or person_key(credit.name, "role") in res.pins:
            continue
        key = person_key(credit.name, "role")
        yield Finding(
            key=key,
            severity="warn",
            platform="Podcasting 2.0",
            message=f"{credit.name} is not on your show's host list, so they are listed as a guest.",
            fix=None,
        )


def check_exported_length(res: Resolution, found: Found) -> Iterable[Finding]:
    """The chapters, notes and soundbites follow the edit, and the audio only a new export."""
    now = res.inputs.edited_seconds
    if now is not None and abs(now - found.value) > _EXPORTED_LENGTH_SLACK_SEC:
        yield Finding(
            key="item.duration",
            severity="warn",
            platform=None,
            message=f"The exported audio lasts {chapter_clock(found.value)}, and the episode "
            f"{chapter_clock(round(now))} since your last edits. Export it again.",
            fix=EXPORT,
        )


def check_exported_chapters(res: Resolution, _: Found) -> Iterable[Finding]:
    """The feed links to the chapters file, which only an export writes."""
    if not res.inputs.files.chapters_current:
        yield Finding(
            key="item.duration",
            severity="warn",
            platform=None,
            message="Your chapters changed since the last export. Export it again.",
            fix=EXPORT,
        )


def check_soundbite_lengths(_: Resolution, found: Found) -> Iterable[Finding]:
    for clip in found.value:
        if not 15 <= clip.end - clip.start <= 120:
            yield Finding(
                key="item.soundbite",
                severity="warn",
                platform="Podcasting 2.0",
                message=f"The soundbite “{clip.title}” is outside the 15 to 120 seconds apps expect.",
                fix=None,
            )


def check_long_title(_: Resolution, found: Found) -> Iterable[Finding]:
    if len(found.value) > 100:
        yield Finding(
            key="item.title",
            severity="info",
            platform="Spotify",
            message="Spotify shows only the first 100 characters of a title.",
            fix=None,
        )


def check_long_description(_: Resolution, found: Found) -> Iterable[Finding]:
    if len(found.value.encode(errors="ignore")) > 4000:
        yield Finding(
            key="channel.description",
            severity="warn",
            platform="Apple",
            message="Apple reads at most 4000 bytes of the show description.",
            fix=None,
        )


def _notes_parts(res: Resolution) -> NotesParts:
    audio, intro = res.inputs.files.audio, res.value("item.intro")
    name = audio.name if audio else None
    href = transcript_href(res.media_template, name, res.value("item.transcript") or ())
    return NotesParts(
        intro if isinstance(intro, str) else None,
        res.value("item.chapters") or (),
        res.value("item.person") or (),
        href,
        res.inputs.show_note_bullets,
    )


def derive_notes(res: Resolution) -> Auto:
    return Found(compose_notes(_notes_parts(res)), Derived(rule="the intro, chapters and credits"))


def derive_language(res: Resolution) -> Auto:
    language = transcript_feed_language(res.inputs.project)
    if language is None:
        return Missing("Set once for the show.", InputFix(key="channel.language"))
    return Found(language, Derived(rule="the transcript language"))


def effective_template(res: Resolution) -> str | None:
    """The show's hosting address: a ``channel.mediaUrl`` pin written by hand wins over the stored one."""
    pinned = res.show.pins.get("channel.mediaUrl") if res.show else None
    if pinned is not None and isinstance(pinned.value, str):
        return pinned.value
    return res.show.media_url if res.show else None


def derive_media_url(res: Resolution) -> Auto:
    if "channel.mediaUrl" in res.refused_pins or "channel.mediaUrl" in res.unusable_pins:
        return Missing(
            "The show's hosting address cannot be used.", InputFix(key="channel.mediaUrl")
        )
    template = res.show.media_url if res.show else None
    if template is None:
        return Missing("Where will this be hosted?", InputFix(key="channel.mediaUrl"))
    return Found(template, Derived(rule="the show's hosting address"))


def derive_feed_url(res: Resolution) -> Auto:
    audio = res.inputs.files.audio
    if res.media_template is None or audio is None:
        return Missing("The feed address needs the hosting address and an export.", None)
    return Found(
        hosted_url(res.media_template, f"{stem_of(audio.name)}.feed.xml"),
        Derived(rule="the hosting address"),
    )


def resolve_channel_image(res: Resolution, value: str) -> Auto:
    """Show artwork named by an address stands as is; a file here is hosted beside the audio."""
    if not is_local_art(value) or "channel.image" in res.refused_pins:
        return Found(value, Derived(rule="the address"))
    if res.inputs.show_art is None:
        return Missing(f"The artwork file {Path(value).name} is missing.", CHOOSE_ART)
    template = effective_template(res)
    if (
        template is None
        or "channel.mediaUrl" in res.refused_pins
        or "channel.mediaUrl" in res.unusable_pins
    ):
        return Missing("Where will this be hosted?", InputFix(key="channel.mediaUrl"))
    name = cover_file_name(res.inputs.project.name, value)
    return Found(
        hosted_url(template, name), Derived(rule="the artwork file and the hosting address")
    )


def named_roster(res: Resolution) -> list[Any]:
    return [p for p in (res.show.roster if res.show else ()) if clean_text(p.name).strip()]


def derive_roster_names(res: Resolution) -> Auto:
    roster = named_roster(res)
    if not roster:
        return Missing("Add the people who host the show.", None)
    return Found(
        [clean_text(f"{p.name} ({canonical_role(_listed_value(res, p, 'role'))})") for p in roster],
        Derived(rule="the show's host list"),
    )


def derive_episode_number(res: Resolution) -> Auto:
    guid = res.inputs.project.feed.guid
    if not _is_numbered(res):
        return Missing("A trailer or a bonus episode has no number.", needed=False)
    ledger = usable_ledger(res.show.ledger, res.show.written_numbers) if res.show else {}
    number = ledger.get(guid) if guid else None
    if number is None:
        return Missing("Numbered when the feed file is first written.", None)
    return Found(number, Derived(rule="the show's episode count"))


def has_number(episode_type: object) -> bool:
    """Whether an episode of this type gets a number of its own accord: a full one does."""
    return episode_type not in ("trailer", "bonus")


def _is_numbered(res: Resolution) -> bool:
    pin = res.pins.get("item.episodeType")
    return pin is None or has_number(pin.value)


def check_number_is_its_own(res: Resolution, found: Found) -> Iterable[Finding]:
    """A bonus can share the number of the episode it goes with; two full episodes can't."""
    show, own = res.show, res.inputs.project.feed.guid
    if show is None or not _is_numbered(res):
        return
    here = (res.value("item.season"), found.value)
    if any(
        guid != own and (n.season, n.episode) == here for guid, n in show.written_numbers.items()
    ):
        yield Finding(
            key="item.episode",
            severity="warn",
            platform=None,
            message=f"Another episode of this show has number {found.value} too. "
            "Podcast apps can't put the two in order. Give one of them another number.",
            fix=None,
        )


def derive_podcast_guid(res: Resolution) -> Auto:
    """Kept in the show once made. Until then, what the show's own feed address makes.

    The address of this episode's feed file has the episode's name in it, so it is never used.
    """
    if res.show and res.show.podcast_guid:
        return Found(res.show.podcast_guid, Derived(rule="the show's first feed file"))
    feed = res.facts.get("channel.feedUrl")
    if isinstance(feed, Found) and isinstance(feed.source, Pinned):
        url = feed.value
    elif res.media_template is not None:
        url = hosted_url(res.media_template, "feed.xml")
    else:
        return Missing("Made from the feed address.", None)
    try:
        return Found(podcast_guid(url), Derived(rule="the feed address"))
    except ValueError:  # a feed address too malformed to read; no guid is made from it
        return Missing("Made from the feed address.", None)


def show_field(
    key: str,
    label: str,
    help_: str,
    value: TypeAdapter[Any],
    *tags: Tag,
    needs: Need | None = None,
    derive: Callable[[Resolution], Auto] | None = None,
    checks: tuple[Check, ...] = (),
    policy: ShowPolicy = ShowPolicy(),
) -> FieldSpec:
    """Build a show-scoped ``FieldSpec`` with shared defaults."""
    return FieldSpec(
        key=key,
        scope="show",
        label=label,
        help=help_,
        value=value,
        edit=policy.edit,
        tags=tags,
        derive=derive,
        missing=policy.missing,
        needs=needs,
        checks=checks,
        listed=policy.listed,
        pin_resolve=policy.pin_resolve,
        host_only=policy.host_only,
    )


def optional_field(
    scope: Literal["show", "episode"],
    name: str,
    label: str,
    help_: str,
    usage: str,
    path: str,
    shape: extras.Shape,
    *,
    value: TypeAdapter[Any] | None = None,
    checks: tuple[Check, ...] = (),
) -> FieldSpec:
    """An optional namespace row: absent unless pinned, and a pin renders exactly as it was checked."""
    prefix = "channel" if scope == "show" else "item"
    adapter = value or TypeAdapter(Annotated[str, AfterValidator(extras.checked(shape))])
    return FieldSpec(
        key=f"{prefix}.{name}",
        scope=scope,
        label=label,
        help=f"{help_} Written as {usage}." if usage else help_,
        value=adapter,
        edit="pin",
        tags=(Tag(path, shape=shape),),
        listed="known",
        missing="Optional.",
        checks=checks,
    )


def yes_only() -> TypeAdapter[Any]:
    return TypeAdapter(Annotated[bool, AfterValidator(extras.yes_only)])


def advice_check(key: str, message: str, platform: str) -> Check:
    def check(_: Resolution, found: Found) -> Iterable[Finding]:
        yield Finding(key=key, severity="info", platform=platform, message=message, fix=None)

    return check
