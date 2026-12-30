"""Characterization tests for ``podcast_mcp.feed.fields`` and its split modules."""

from __future__ import annotations

from podcast_mcp.feed import field_resolvers, fields, optional_fields
from podcast_mcp.feed.artwork import cover_file_name


def test_fields_order_and_lookup_registry_are_preserved() -> None:
    keys = [spec.key for spec in fields.FIELDS]
    assert len(keys) == len(set(keys))
    assert tuple(keys) == (
        # Core show fields
        "channel.title",
        "channel.description",
        "channel.link",
        "channel.language",
        "channel.author",
        "channel.category",
        "channel.explicit",
        "channel.image",
        "channel.owner.name",
        "channel.owner.email",
        "channel.copyright",
        "channel.mediaUrl",
        "channel.feedUrl",
        "channel.podcastGuid",
        "channel.season",
        "channel.roster",
        # Core episode fields
        "item.title",
        "item.intro",
        "item.pubDate",
        "item.guid",
        "item.enclosure.url",
        "item.enclosure.length",
        "item.enclosure.type",
        "item.duration",
        "item.explicit",
        "item.season",
        "item.episode",
        "item.episodeType",
        "item.image",
        "item.audio",
        "item.chapters",
        "item.transcript",
        "item.soundbite",
        "item.person",
        "item.notes",
        # Optional Slice 5 rows
        *(spec.key for spec in optional_fields.optional_rows()),
    )
    assert {spec.key: spec for spec in fields.FIELDS} == fields.FIELD_BY_KEY


def test_optional_rows_preserve_canonical_group_order() -> None:
    rows = optional_fields.optional_rows()
    assert tuple(spec.key for spec in rows) == (
        "channel.locked",
        "channel.type",
        "channel.block",
        "channel.complete",
        "channel.newFeedUrl",
        "channel.medium",
        "channel.updateFrequency",
        "channel.trailer",
        "channel.podroll",
        "channel.publisher",
        "channel.funding",
        "channel.license",
        "channel.location",
        "channel.txt",
        "channel.socialInteract",
        "channel.chat",
        "channel.value",
        "item.funding",
        "item.license",
        "item.location",
        "item.txt",
        "item.socialInteract",
        "item.chat",
        "item.value",
        "item.alternateEnclosure",
        "item.remoteItem",
    )
    assert all(spec.listed == "known" and spec.missing == "Optional." for spec in rows)
    for key in ("channel.block", "channel.complete", "channel.newFeedUrl"):
        spec = fields.lookup(key)
        assert spec is not None and len(spec.checks) == 1


def test_show_field_policy_defaults_and_custom_flags() -> None:
    title = fields.lookup("channel.title")
    image = fields.lookup("channel.image")
    media_url = fields.lookup("channel.mediaUrl")
    feed_url = fields.lookup("channel.feedUrl")
    roster = fields.lookup("channel.roster")

    assert title is not None and title.missing == "Set once for the show."
    assert title.listed == "always" and title.edit == "pin" and not title.host_only
    assert image is not None and image.pin_resolve is field_resolvers.resolve_channel_image
    assert media_url is not None and media_url.host_only is True
    assert feed_url is not None and feed_url.host_only is True
    assert roster is not None and isinstance(roster.edit, fields.AtSource)
    assert roster.listed == "known"


def test_reexports_and_dynamic_person_lookup() -> None:
    for symbol in fields.__all__:
        assert hasattr(fields, symbol)

    assert fields.guest_pinnable("channel.title", "show", "My Show") is True
    assert (
        fields.guest_pinnable("channel.mediaUrl", "show", "https://cdn.example.test/{file}")
        is False
    )
    assert fields.guest_pinnable("channel.image", "show", "/tmp/local.jpg") is False
    assert (
        fields.guest_pinnable("channel.image", "show", "https://cdn.example.test/art.jpg") is True
    )

    ep_person = fields.lookup("item.person[Ana].href")
    show_person = fields.lookup("channel.person[Ada]")
    assert ep_person is not None and ep_person.scope == "episode"
    assert show_person is not None and show_person.scope == "show"
    assert cover_file_name("Ep One!", "/tmp/art.png") == "Ep_One.cover.png"
