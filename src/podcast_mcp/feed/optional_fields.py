"""Slice 5 optional Apple and Podcasting 2.0 listing rows."""

from __future__ import annotations

from typing import Literal

from pydantic import TypeAdapter

from podcast_mcp.feed import extras
from podcast_mcp.feed.field_resolvers import (
    TEXT_ADAPTER,
    FieldSpec,
    Https,
    advice_check,
    optional_field,
    yes_only,
)

_SHOW: Literal["show"] = "show"
_EPISODE: Literal["episode"] = "episode"


def _show_apple_optional_rows() -> tuple[FieldSpec, ...]:
    return (
        optional_field(
            _SHOW,
            "locked",
            "locked",
            "Whether other hosts may import this feed.",
            "yes or no",
            "podcast:locked",
            extras.locked,
            value=TypeAdapter(bool),
        ),
        optional_field(
            _SHOW,
            "type",
            "show type",
            "episodic (newest first) or serial (oldest first).",
            "episodic or serial",
            "itunes:type",
            extras.plain,
            value=TypeAdapter(Literal["episodic", "serial"]),
        ),
        optional_field(
            _SHOW,
            "block",
            "hidden from Apple",
            "Keeps the show out of Apple Podcasts.",
            "yes",
            "itunes:block",
            extras.flag,
            value=yes_only(),
            checks=(
                advice_check(
                    "channel.block", "Apple Podcasts hides the show while this is on.", "Apple"
                ),
            ),
        ),
        optional_field(
            _SHOW,
            "complete",
            "finished",
            "Says the show will have no more episodes.",
            "yes",
            "itunes:complete",
            extras.flag,
            value=yes_only(),
            checks=(
                advice_check(
                    "channel.complete",
                    "Apple stops looking for new episodes of a finished show.",
                    "Apple",
                ),
            ),
        ),
        optional_field(
            _SHOW,
            "newFeedUrl",
            "new feed address",
            "Where the show's feed has moved to.",
            "https://example.test/feed.xml",
            "itunes:new-feed-url",
            extras.plain,
            value=TypeAdapter(Https),
            checks=(
                advice_check(
                    "channel.newFeedUrl",
                    "Apps move listeners to the new address. Keep this feed up for a few weeks.",
                    "Apple",
                ),
            ),
        ),
    )


def _show_podcast_optional_rows() -> tuple[FieldSpec, ...]:
    return (
        optional_field(
            _SHOW,
            "medium",
            "medium",
            "What the show is: podcast, music, video, film, audiobook, newsletter or blog.",
            "podcast",
            "podcast:medium",
            extras.plain,
            value=TypeAdapter(
                Literal["podcast", "music", "video", "film", "audiobook", "newsletter", "blog"]
            ),
        ),
        optional_field(
            _SHOW,
            "updateFrequency",
            "update schedule",
            "How often new episodes come, in your words.",
            "Weekly",
            "podcast:updateFrequency",
            extras.short,
        ),
        optional_field(
            _SHOW,
            "trailer",
            "trailer",
            "A short preview of the show.",
            "https://example.test/trailer.mp3 2026-11-01T09:00:00Z Trailer title",
            "podcast:trailer",
            extras.trailer,
        ),
        optional_field(
            _SHOW,
            "podroll",
            "recommended shows",
            "Shows you recommend, one feed per line.",
            "feed-guid [https://example.test/feed.xml]",
            "podcast:podroll",
            extras.podroll,
        ),
        optional_field(
            _SHOW,
            "publisher",
            "publisher",
            "The company that publishes this show.",
            "feed-guid [https://example.test/feed.xml]",
            "podcast:publisher",
            extras.publisher,
        ),
    )


def _scoped_optional_rows(scope: Literal["show", "episode"]) -> tuple[FieldSpec, ...]:
    return (
        optional_field(
            scope,
            "funding",
            "funding link",
            "Where listeners can give money.",
            "https://example.test/give [message]",
            "podcast:funding",
            extras.funding,
        ),
        optional_field(
            scope,
            "license",
            "license",
            "The license the content is under.",
            "cc-by-4.0 [https://example.test/license]",
            "podcast:license",
            extras.license_,
        ),
        optional_field(
            scope,
            "location",
            "location",
            "The place the content is about.",
            "",
            "podcast:location",
            extras.plain,
            value=TEXT_ADAPTER,
        ),
        optional_field(
            scope,
            "txt",
            "note for apps",
            "A short text note for apps and hosts.",
            "",
            "podcast:txt",
            extras.plain,
            value=TEXT_ADAPTER,
        ),
        optional_field(
            scope,
            "socialInteract",
            "social thread",
            "The post listeners reply to.",
            "activitypub https://example.test/@show/1 [@show@example.test]",
            "podcast:socialInteract",
            extras.social_interact,
        ),
        optional_field(
            scope,
            "chat",
            "chat room",
            "A live chat room for the show.",
            "irc irc.example.test [space]",
            "podcast:chat",
            extras.chat,
        ),
        optional_field(
            scope,
            "value",
            "payment address",
            "A Lightning node that listeners can send to.",
            "node-address [name]",
            "podcast:value",
            extras.value_node,
        ),
    )


def _episode_optional_rows() -> tuple[FieldSpec, ...]:
    return (
        optional_field(
            _EPISODE,
            "alternateEnclosure",
            "another format",
            "Another file of this episode, such as video.",
            "https://example.test/ep.ogg [audio/ogg]",
            "podcast:alternateEnclosure",
            extras.alternate_enclosure,
        ),
        optional_field(
            _EPISODE,
            "remoteItem",
            "related episode",
            "An episode of another feed this one belongs with.",
            "feed-guid [item-guid]",
            "podcast:remoteItem",
            extras.remote_item,
        ),
    )


def optional_rows() -> tuple[FieldSpec, ...]:
    """Slice 5 of the feed: the rest of the Apple and Podcasting 2.0 elements, all optional."""
    return (
        *_show_apple_optional_rows(),
        *_show_podcast_optional_rows(),
        *_scoped_optional_rows(_SHOW),
        *_scoped_optional_rows(_EPISODE),
        *_episode_optional_rows(),
    )
