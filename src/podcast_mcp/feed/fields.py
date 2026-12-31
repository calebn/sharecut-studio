"""FIELDS: the one list of listing rows.

A row says where a fact comes from, how it is edited, which feed tags carry it and what
to check. The resolver, the XML renderer, the CLI help, the MCP schema and the docs table
all read this list, so adding a tag is adding a row and touches no adapter.

Rows resolve in list order, so a row may read any row above it through ``Resolution``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, StringConstraints, TypeAdapter

from podcast_mcp.feed import extras
from podcast_mcp.feed.chapter_checks import CHAPTER_CHECKS, late_chapters
from podcast_mcp.feed.field_resolvers import (
    BOOL_ADAPTER,
    CHOOSE_ART,
    COUNT_RANGE_RULE,
    EPISODE_TYPE_ADAPTER,
    EXPORT,
    MAX_NUMBER,
    MOMENT_ADAPTER,
    NAME_MAX,
    NUMBER_ADAPTER,
    PERSON_ATTRS,
    PERSON_KEY,
    TEXT_ADAPTER,
    ArtRef,
    AtSource,
    Auto,
    Check,
    Edit,
    Email,
    FieldSpec,
    Found,
    Https,
    Language,
    Missing,
    Need,
    Resolution,
    ShowGuid,
    ShowPolicy,
    Tag,
    Template,
    Text,
    art_for,
    canonical_role,
    check_audio_name_is_its_own,
    check_exported_chapters,
    check_exported_length,
    check_long_description,
    check_long_title,
    check_number_is_its_own,
    check_soundbite_lengths,
    check_unmatched_guests,
    credited,
    derive_art,
    derive_audio,
    derive_chapters,
    derive_credits,
    derive_duration,
    derive_enclosure_length,
    derive_enclosure_type,
    derive_enclosure_url,
    derive_episode_number,
    derive_episode_type,
    derive_feed_url,
    derive_guid,
    derive_language,
    derive_media_url,
    derive_notes,
    derive_podcast_guid,
    derive_pub_date,
    derive_roster_names,
    derive_soundbites,
    derive_title,
    derive_transcripts,
    effective_template,
    iso_z,
    named_roster,
    parse_moment,
    person_key,
    resolve_channel_image,
    show_field,
    show_person_key,
    speakers,
    transcript_feed_language,
)
from podcast_mcp.feed.optional_fields import optional_rows
from podcast_mcp.feed.urls import is_local_art

__all__ = [
    "CHOOSE_ART",
    "COUNT_RANGE_RULE",
    "EXPORT",
    "FIELDS",
    "FIELD_BY_KEY",
    "MAX_NUMBER",
    "NAME_MAX",
    "PERSON_ATTRS",
    "PERSON_KEY",
    "SHOW_PERSON_KEY",
    "TAXONOMY_ROLES",
    "ArtRef",
    "AtSource",
    "Auto",
    "Check",
    "Edit",
    "Email",
    "FieldSpec",
    "Found",
    "Https",
    "Language",
    "Missing",
    "Need",
    "Resolution",
    "Tag",
    "Template",
    "Text",
    "credited",
    "effective_template",
    "guest_pinnable",
    "iso_z",
    "lookup",
    "named_roster",
    "parse_moment",
    "person_key",
    "person_spec",
    "show_person_key",
    "speakers",
    "transcript_feed_language",
]

_long_description = check_long_description

_CORE_FIELDS: tuple[FieldSpec, ...] = (
    show_field(
        "channel.title",
        "show title",
        "The show's name.",
        TEXT_ADAPTER,
        Tag("title"),
        needs=Need("blocker", "RSS", "The feed needs a show title."),
    ),
    show_field(
        "channel.description",
        "show description",
        "What the show is about, plain text.",
        TEXT_ADAPTER,
        Tag("description"),
        needs=Need("blocker", "RSS", "The feed needs a show description."),
        checks=(check_long_description,),
    ),
    show_field(
        "channel.link",
        "website",
        "The show's website address.",
        TypeAdapter(Https),
        Tag("link"),
        needs=Need("blocker", "RSS", "The feed needs a website address."),
    ),
    show_field(
        "channel.language",
        "language",
        "Language code such as en or pt-BR.",
        TypeAdapter(Language),
        Tag("language"),
        needs=Need("warn", "Apple", "Apple needs the show's language."),
        derive=derive_language,
    ),
    show_field(
        "channel.author",
        "author",
        "Who makes the show, as listeners see it.",
        TEXT_ADAPTER,
        Tag("itunes:author"),
        needs=Need("info", "Apple", "No author. Apple shows it under the title."),
    ),
    show_field(
        "channel.category",
        "category",
        "An Apple Podcasts category such as Society & Culture.",
        TEXT_ADAPTER,
        Tag("itunes:category", attr="text"),
        needs=Need("warn", "Apple", "Apple needs a category."),
    ),
    show_field(
        "channel.explicit",
        "explicit",
        "Whether the show has explicit content.",
        BOOL_ADAPTER,
        Tag("itunes:explicit"),
        needs=Need("warn", "Apple", "Apple needs to know if the show is explicit."),
    ),
    show_field(
        "channel.image",
        "artwork",
        "Square show artwork, 1400 to 3000 pixels: an https address, or a .jpg or .png file here that the export copies beside the audio.",
        TypeAdapter(ArtRef),
        Tag("itunes:image", attr="href"),
        needs=Need("warn", "Apple", "Apple needs show artwork of at least 1400 by 1400 pixels."),
        policy=ShowPolicy(pin_resolve=resolve_channel_image),
    ),
    show_field(
        "channel.owner.name",
        "owner name",
        "Who owns the show. Public in the feed.",
        TEXT_ADAPTER,
        Tag("itunes:owner/itunes:name"),
        policy=ShowPolicy(listed="known"),
    ),
    show_field(
        "channel.owner.email",
        "owner email",
        "Where Spotify and YouTube send the ownership check. Public in the feed.",
        TypeAdapter(Email),
        Tag("itunes:owner/itunes:email"),
        needs=Need(
            "info",
            "Spotify",
            "No owner email. Spotify and YouTube verify ownership by emailing it.",
        ),
    ),
    show_field(
        "channel.copyright",
        "copyright",
        "A copyright line without the word Copyright.",
        TEXT_ADAPTER,
        Tag("copyright"),
        policy=ShowPolicy(listed="known"),
    ),
    show_field(
        "channel.mediaUrl",
        "hosting address template",
        "Where files will live, with {file} where the file name goes.",
        TypeAdapter(Template),
        derive=derive_media_url,
        policy=ShowPolicy(host_only=True),
    ),
    show_field(
        "channel.feedUrl",
        "feed address",
        "The address of the show's feed. Until it is set, where this episode's feed file will live.",
        TypeAdapter(Https),
        Tag("atom:link", attr="href", fixed=(("rel", "self"), ("type", "application/rss+xml"))),
        derive=derive_feed_url,
        policy=ShowPolicy(host_only=True),
    ),
    show_field(
        "channel.podcastGuid",
        "podcast guid",
        "The show's permanent Podcasting 2.0 id. Set it when the show already has one.",
        TypeAdapter(ShowGuid),
        Tag("podcast:guid"),
        derive=derive_podcast_guid,
        policy=ShowPolicy(host_only=True),
    ),
    show_field(
        "channel.season",
        "season",
        "The season every episode of the show is in until an episode sets its own.",
        NUMBER_ADAPTER,
        policy=ShowPolicy(listed="known"),
    ),
    show_field(
        "channel.roster",
        "hosts",
        "The people who host the show, matched to speakers by name.",
        TypeAdapter(list[str]),
        derive=derive_roster_names,
        policy=ShowPolicy(
            edit=AtSource(
                "roster", "Set a person with channel.person[Name].role, group, img or href."
            ),
            listed="known",
        ),
    ),
    FieldSpec(
        key="item.title",
        scope="episode",
        label="title",
        help="The episode title. Defaults to the project name.",
        value=TEXT_ADAPTER,
        edit="pin",
        tags=(Tag("title"),),
        derive=derive_title,
        checks=(check_long_title,),
        drift_hint="The project name changed since you set this title.",
    ),
    FieldSpec(
        key="item.intro",
        scope="episode",
        label="intro",
        help="A line or two about this episode. Leads the show notes.",
        value=TEXT_ADAPTER,
        edit="pin",
        missing="Say what this episode is about.",
        needs=Need("warn", "Apple", "Apple shows the intro as the episode description."),
    ),
    FieldSpec(
        key="item.pubDate",
        scope="episode",
        label="publish date",
        help="When the episode goes out, as an ISO 8601 time. Defaults to the first export.",
        value=MOMENT_ADAPTER,
        edit="pin",
        tags=(Tag("pubDate"),),
        derive=derive_pub_date,
        drift_hint="The first export time changed since you set this date.",
    ),
    FieldSpec(
        key="item.guid",
        scope="episode",
        label="guid",
        help="The episode's permanent id. Made once and never edited.",
        value=TEXT_ADAPTER,
        edit="mint",
        tags=(Tag("guid", fixed=(("isPermaLink", "false"),)),),
        derive=derive_guid,
        needs=Need("info", "RSS", "Created when you write the feed file."),
    ),
    FieldSpec(
        key="item.enclosure.url",
        scope="episode",
        label="episode hosting address",
        help="The full https address of the audio file. Defaults to the show's hosting address.",
        value=TypeAdapter(Https),
        edit="pin",
        tags=(Tag("enclosure", attr="url"),),
        derive=derive_enclosure_url,
        needs=Need("blocker", "RSS", "The feed needs an address for the audio file."),
        drift_hint="The hosting address or the exported file changed since you set this address.",
        checks=(check_audio_name_is_its_own,),
    ),
    FieldSpec(
        key="item.enclosure.length",
        scope="episode",
        label="file size",
        help="Bytes of the exported audio file.",
        value=TypeAdapter(int),
        edit="none",
        tags=(Tag("enclosure", attr="length"),),
        derive=derive_enclosure_length,
        needs=Need("blocker", "RSS"),
    ),
    FieldSpec(
        key="item.enclosure.type",
        scope="episode",
        label="file type",
        help="The audio file's media type.",
        value=TEXT_ADAPTER,
        edit="none",
        tags=(Tag("enclosure", attr="type"),),
        derive=derive_enclosure_type,
    ),
    FieldSpec(
        key="item.duration",
        scope="episode",
        label="duration",
        help="Seconds, read from the exported WAV.",
        value=TypeAdapter(int),
        edit="none",
        tags=(Tag("itunes:duration"),),
        derive=derive_duration,
        checks=(check_exported_length,),
    ),
    FieldSpec(
        key="item.explicit",
        scope="episode",
        label="explicit",
        help="Whether this episode is explicit. Defaults to the show.",
        value=BOOL_ADAPTER,
        edit="pin",
        tags=(Tag("itunes:explicit"),),
        inherit="channel.explicit",
        listed="known",
    ),
    FieldSpec(
        key="item.season",
        scope="episode",
        label="season",
        help="The season number.",
        value=NUMBER_ADAPTER,
        edit="pin",
        tags=(Tag("itunes:season"),),
        inherit="channel.season",
        listed="known",
    ),
    FieldSpec(
        key="item.episode",
        scope="episode",
        label="episode number",
        help="The episode number.",
        value=NUMBER_ADAPTER,
        edit="pin",
        tags=(Tag("itunes:episode"),),
        derive=derive_episode_number,
        listed="known",
        needs=Need("info", "Apple", "No episode number. Apple groups numbered episodes."),
        checks=(check_number_is_its_own,),
    ),
    FieldSpec(
        key="item.episodeType",
        scope="episode",
        label="episode type",
        help="full, trailer or bonus.",
        value=EPISODE_TYPE_ADAPTER,
        edit="pin",
        tags=(Tag("itunes:episodeType"),),
        derive=derive_episode_type,
        listed="known",
    ),
    FieldSpec(
        key="item.image",
        scope="episode",
        label="artwork",
        help="Episode artwork at an https address. Defaults to the show's.",
        value=TypeAdapter(Https),
        edit="pin",
        tags=(Tag("itunes:image", attr="href"),),
        derive=derive_art,
        section="art",
        pin_shape=lambda res, src: art_for(res, src),
    ),
    FieldSpec(
        key="item.audio",
        scope="episode",
        label="audio file",
        help="The exported audio file, by name and size.",
        value=TEXT_ADAPTER,
        edit="none",
        derive=derive_audio,
        section="audio",
        checks=(check_exported_chapters,),
    ),
    FieldSpec(
        key="item.chapters",
        scope="episode",
        label="chapters",
        help="Chapter markers, shown in the notes and linked as a chapters file.",
        value=TEXT_ADAPTER,
        edit=AtSource("chapters", "Edit chapters in the Chapters list."),
        tags=(Tag("podcast:chapters"),),
        derive=derive_chapters,
        section="chapters",
        checks=(*CHAPTER_CHECKS, late_chapters),
    ),
    FieldSpec(
        key="item.transcript",
        scope="episode",
        label="transcripts",
        help="The exported VTT and SRT captions and the canonical TXT transcript.",
        value=TEXT_ADAPTER,
        edit=AtSource("transcript", "Choose transcript formats in the Transcript section."),
        tags=(Tag("podcast:transcript"),),
        derive=derive_transcripts,
        section="transcripts",
    ),
    FieldSpec(
        key="item.soundbite",
        scope="episode",
        label="soundbites",
        help="Approved clips, offered to apps as highlights.",
        value=TEXT_ADAPTER,
        edit=AtSource("clips", "Approve clips in the Clips row."),
        tags=(Tag("podcast:soundbite"),),
        derive=derive_soundbites,
        section="soundbites",
        checks=(check_soundbite_lengths,),
    ),
    FieldSpec(
        key="item.person",
        scope="episode",
        label="people",
        help="Speakers matched to the show's host list. Pin item.person[Name].role, group, img, href or exclude to change one.",
        value=TEXT_ADAPTER,
        edit=AtSource("speakers", "Name speakers in the Edit stage."),
        tags=(Tag("podcast:person"),),
        derive=derive_credits,
        section="credits",
        checks=(check_unmatched_guests,),
    ),
    FieldSpec(
        key="item.notes",
        scope="episode",
        label="notes",
        help="Show notes. Left alone they are the intro, chapters, credits and transcript link. Setting them pins the whole text.",
        value=TypeAdapter(Annotated[str, AfterValidator(extras.utf8_text)]),
        edit="pin",
        tags=(Tag("description", cdata=True), Tag("content:encoded", cdata=True)),
        derive=derive_notes,
        listed="pinned",
        drift_hint="The intro, chapters or credits changed since you edited the notes.",
    ),
)

FIELDS: tuple[FieldSpec, ...] = (*_CORE_FIELDS, *optional_rows())

FIELD_BY_KEY: Mapping[str, FieldSpec] = {spec.key: spec for spec in FIELDS}

TAXONOMY_ROLES = (
    "host",
    "co-host",
    "guest",
    "guest host",
    "voice actor",
    "narrator",
    "announcer",
    "reporter",
    "author",
    "editorial director",
    "co-writer",
    "writing staff",
    "songwriter",
    "guest writer",
    "story editor",
    "managing editor",
    "script editor",
    "script coordinator",
    "researcher",
    "editor",
    "fact checker",
    "translator",
    "transcriber",
    "logger",
    "studio coordinator",
    "technical director",
    "technical manager",
    "audio engineer",
    "remote recording engineer",
    "post production engineer",
    "audio editor",
    "sound designer",
    "foley artist",
    "composer",
    "theme music",
    "music production",
    "music contributor",
    "production coordinator",
    "booking coordinator",
    "production assistant",
    "content manager",
    "marketing manager",
    "sales representative",
    "sales manager",
    "graphic designer",
    "cover art designer",
    "social media manager",
    "consultant",
    "intern",
    "camera operator",
    "lighting designer",
    "camera grip",
    "assistant camera",
    "producer",
    "executive producer",
    "senior producer",
    "supervising producer",
    "associate producer",
    "director",
    "assistant director",
    "creative director",
    "art director",
    "community manager",
    "moderator",
)


def _taxonomy_role(value: str) -> str:
    role = canonical_role(value)
    if role not in TAXONOMY_ROLES:
        raise extras.err(f"must be a Podcast Taxonomy role: {', '.join(TAXONOMY_ROLES)}")
    return role


_PERSON_TEXT = TypeAdapter(
    Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]
)
_PERSON_VALUES: Mapping[str, TypeAdapter[Any]] = {
    "role": TypeAdapter(Annotated[str, AfterValidator(_taxonomy_role)]),
    "group": _PERSON_TEXT,
    "img": TypeAdapter(Https),
    "href": TypeAdapter(Https),
    "exclude": BOOL_ADAPTER,
}
SHOW_PERSON_KEY = re.compile(
    rf"^channel\.person\[(?P<name>[^\]]{{1,{NAME_MAX}}})\](?:\.(?P<attr>role|group|img|href))?$"
)
_SHOW_PERSON_PIN = FieldSpec(
    key="channel.person[*]",
    scope="show",
    label="host",
    help="One attribute of one person on the show's host list.",
    value=TEXT_ADAPTER,
    edit="pin",
)
_PERSON_PIN = FieldSpec(
    key="item.person[*]",
    scope="episode",
    label="person",
    help="One attribute of one person.",
    value=TEXT_ADAPTER,
    edit="pin",
)


def guest_pinnable(key: str, scope: Literal["show", "episode"], value: Any = None) -> bool:
    """Whether a share link may pin ``key`` to ``value``: a row of ``scope`` that a pin edits and the host has not kept.

    The one place the host-only rules live. Artwork named by a file path on the host's machine is
    the host's too, so a non-blank ``value`` for ``channel.image`` that is not an https address
    is refused here; a blank one is an unset, which any editor may do.
    """
    spec = lookup(key)
    if spec is None or spec.scope != scope or spec.edit != "pin" or spec.host_only:
        return False
    return not (
        key == "channel.image"
        and isinstance(value, str)
        and bool(value.strip())
        and is_local_art(value)
    )


def person_spec(scope: Literal["show", "episode"], key: str, attr: str) -> FieldSpec:
    base = _SHOW_PERSON_PIN if scope == "show" else _PERSON_PIN
    return replace(base, key=key, value=_PERSON_VALUES[attr])


def lookup(key: str) -> FieldSpec | None:
    """The row for ``key``, including a per-person attribute such as ``item.person[Ana].href``."""
    if (spec := FIELD_BY_KEY.get(key)) is not None:
        return spec
    if (match := PERSON_KEY.match(key)) is not None:
        return person_spec("episode", key, match["attr"])
    if (match := SHOW_PERSON_KEY.match(key)) is not None:
        return person_spec("show", key, match["attr"] or "role")
    return None
