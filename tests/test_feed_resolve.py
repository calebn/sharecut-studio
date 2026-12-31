from __future__ import annotations

import errno
import hashlib
import json
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from feed_helpers import (
    EXPORTED_AT,
    add_clip,
    complete_show,
    inputs,
    make_project,
    mp3,
    pin,
    with_transcript,
)
from podcast_mcp.feed.fields import FIELDS, Found, _long_description, lookup
from podcast_mcp.feed.model import (
    CommandFix,
    ExportFile,
    ExportFiles,
    FeedEdit,
    InputFix,
    Pending,
    Person,
    ShowSummary,
)
from podcast_mcp.feed.notes import notes_html
from podcast_mcp.feed.render import render
from podcast_mcp.feed.resolve import (
    _notes_length_findings,
    checked_value,
    cleared_pins,
    digest,
    edited_pins,
    is_static_rule_message,
    resolve,
)
from podcast_mcp.models import Clip, SpeakerSplit
from podcast_mcp.models.feed import FeedSection, Pin
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest

EDIT = TypeAdapter(FeedEdit)


def _set(key: str, value: object) -> FeedEdit:
    return EDIT.validate_python({"op": "set", "key": key, "value": value})


def _unset(key: str) -> FeedEdit:
    return EDIT.validate_python({"op": "unset", "key": key})


def _findings(view, severity=None):
    return [(f.key, f.severity) for f in view.findings if severity in (None, f.severity)]


def test_fields_are_the_only_tag_list_and_keys_are_unique() -> None:
    keys = [spec.key for spec in FIELDS]

    assert len(keys) == len(set(keys))
    assert "item.title" in keys and "channel.title" in keys


def test_a_new_episode_names_what_each_missing_fact_needs(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    project.feed = FeedSection()

    view = resolve(inputs(project, files=ExportFiles()), {})

    assert view.item["item.title"].source.kind == "derived"
    intro = view.item["item.intro"].source
    assert isinstance(intro, Pending) and intro.fix == InputFix(key="item.intro")
    assert view.item["item.pubDate"].source == Pending(
        why="Set when you export.", fix=CommandFix(command="export_episode")
    )
    assert view.item["item.enclosure.url"].source.why == "Where will this be hosted?"
    assert view.sections.audio.source.fix == CommandFix(command="export_episode")
    assert view.file == "none"


def test_the_show_fact_is_none_choose_or_ready(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Mira Calder"))
    two = [ShowSummary("a", "Alpha"), ShowSummary("b", "Beta")]

    none = resolve(inputs(project), {}).show
    choose = resolve(inputs(project, shows=two), {}).show
    ready = resolve(inputs(project, show=complete_show()), {}).show

    assert none.kind == "none" and none.suggest.language == "English"
    assert [h.name for h in none.suggest.hosts] == ["Ana Reyes", "Mira Calder"]
    assert [s.id for s in choose.shows] == ["a", "b"]
    assert ready.id == "long-river"


def test_a_new_show_suggests_the_default_when_the_transcript_language_cannot_be_displayed(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    with_transcript(project, "fr\ud800-CA")

    view = resolve(inputs(project), {}).wire()

    assert view["show"]["suggest"]["language"] == "English"


def test_without_a_show_one_blocker_stands_in_for_every_show_fact(tmp_path: Path) -> None:
    project = make_project(tmp_path)

    view = resolve(inputs(project), {})
    chosen = resolve(inputs(project, shows=[ShowSummary("a", "A"), ShowSummary("b", "B")]), {})

    assert next((f.key, f.severity, f.fix) for f in view.findings if f.severity == "blocker") == (
        None,
        "blocker",
        CommandFix(command="create_show"),
    )
    assert chosen.findings[0].fix == CommandFix(command="link_show")
    assert not [f for f in view.findings if (f.key or "").startswith("channel.")]
    assert view.channel["channel.title"].source.fix == CommandFix(command="create_show")


def test_a_complete_episode_has_no_blockers_or_warnings(tmp_path: Path) -> None:
    project = make_project(tmp_path)

    view = resolve(inputs(project, show=complete_show()), {"item.intro": pin("A walk.")})

    assert _findings(view, "blocker") == [] and _findings(view, "warn") == []
    assert [f.key for f in view.findings] == ["item.episode"]
    assert view.item["item.enclosure.url"].value.endswith("nobody_asked_the_river.mp3")
    assert view.item["item.enclosure.length"].value == 49_920_000


def test_findings_are_ordered_blockers_then_warnings_then_info(tmp_path: Path) -> None:
    project = make_project(tmp_path)

    view = resolve(inputs(project, show=complete_show(media_url=None)), {})

    assert [f.severity for f in view.findings] == ["blocker", "warn", "info"]
    blocker = view.findings[0]
    assert (blocker.key, blocker.platform, blocker.fix) == (
        "item.enclosure.url",
        "RSS",
        InputFix(key="item.enclosure.url"),
    )
    assert view.findings[1].platform == "Apple"


def test_a_wav_only_export_is_a_blocker_that_sends_the_person_to_export(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    files = ExportFiles(wav=ExportFile("nobody_asked_the_river.wav", 10, 3120.0))

    view = resolve(inputs(project, show=complete_show(), files=files), {})

    blocker = next(f for f in view.findings if f.key == "item.enclosure.length")
    assert "WAV" in blocker.message and blocker.fix == CommandFix(command="export_episode")
    assert view.item["item.duration"].value == 3120
    assert view.item["item.duration"].source.kind == "measured"


def test_a_pin_wins_and_a_matching_auto_value_is_not_drift(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())
    pins = edited_pins(world, {}, _set("item.title", "New name"), "agent")

    view = resolve(world, pins)

    fact = view.item["item.title"]
    assert fact.value == "New name"
    assert (fact.source.kind, fact.source.by, fact.source.drifted) == ("pinned", "agent", False)
    assert pins["item.title"].basis == digest("Nobody asked the river")


def test_a_pin_drifts_when_the_value_it_replaced_moves_and_keep_mine_resets_the_basis(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())
    project.feed.pins = edited_pins(world, {}, _set("item.title", "Mine"), "person")

    project.name = "Renamed upstream"
    drifted = resolve(world, project.feed.pins)

    assert drifted.item["item.title"].source.drifted is True
    assert "title" in drifted.drift_detail["item.title"]
    assert ("item.title", "info") in _findings(drifted)
    kept = edited_pins(world, project.feed.pins, _set("item.title", "Mine"), "person")
    assert resolve(world, kept).item["item.title"].source.drifted is False
    used_new = edited_pins(world, project.feed.pins, _unset("item.title"), "person")
    assert resolve(world, used_new).item["item.title"].value == "Renamed upstream"


def test_notes_drift_when_a_chapter_changes_after_they_were_pinned(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())
    pins = edited_pins(world, {}, _set("item.notes", "My notes."), "person")
    assert "item.notes" in resolve(world, pins).item
    assert resolve(world, pins).item["item.notes"].source.drifted is False

    project.chapters[1].title = "The new mill"

    view = resolve(world, pins)
    assert view.item["item.notes"].source.drifted is True
    assert view.notes_html == "<p>My notes.</p>"


def test_notes_are_composed_and_hidden_until_pinned(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Dr. Mira Calder"))
    with_transcript(project)
    world = inputs(
        project,
        show=complete_show(),
        files=ExportFiles(audio=mp3(), transcripts=(ExportFile("nobody_asked_the_river.vtt", 5),)),
    )

    view = resolve(world, {"item.intro": pin("A walk & a <talk>.")})

    assert "item.notes" not in view.item
    assert view.notes_html == (
        "<p>A walk &amp; a &lt;talk&gt;.</p>"
        "<p>Chapters</p><ol><li>0:00 Cold open</li><li>5:12 The old mill</li></ol>"
        "<p>With</p><ul><li>Ana Reyes, host</li><li>Dr. Mira Calder, guest</li></ul>"
        '<p><a href="https://cdn.example.test/long-river/nobody_asked_the_river.vtt">Transcript</a></p>'
    )


def test_a_long_chapter_list_uses_hours_in_the_notes(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    project.chapters[1].time = 3723.2

    view = resolve(inputs(project, show=complete_show()), {})

    assert "<li>1:02:03 The old mill</li>" in view.notes_html


def test_an_unmatched_speaker_is_a_guest_with_a_warning_that_a_pin_resolves(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Mira Calder"))
    world = inputs(project, show=complete_show())

    view = resolve(world, {})

    assert [(c.name, c.role) for c in view.sections.credits.value] == [
        ("Ana Reyes", "host"),
        ("Mira Calder", "guest"),
    ]
    warn = next(f for f in view.findings if f.key == "item.person[Mira Calder].role")
    assert (warn.severity, warn.platform) == ("warn", "Podcasting 2.0")
    pins = edited_pins(
        world, {}, _set("item.person[Mira Calder].href", "https://mira.example.test"), "person"
    )
    pins = edited_pins(world, pins, _set("item.person[Mira Calder].role", "guest"), "person")
    after = resolve(world, pins)
    assert after.sections.credits.value[1].href == "https://mira.example.test"
    assert not [f for f in after.findings if (f.key or "").startswith("item.person")]


def test_a_person_can_be_left_out_of_the_listing(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Mira Calder"))
    world = inputs(project, show=complete_show())
    pins = edited_pins(world, {}, _set("item.person[Mira Calder].exclude", True), "person")

    names = [c.name for c in resolve(world, pins).sections.credits.value]

    assert names == ["Ana Reyes"]


def test_speakers_come_from_dialogue_tracks_by_name_once(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "ana reyes", " "))

    view = resolve(inputs(project, show=complete_show()), {})

    assert [c.name for c in view.sections.credits.value] == ["Ana Reyes"]
    assert view.sections.credits.source.rule == "1 speaker"


def test_who_is_on_a_muted_track_only_is_credited_when_listed_by_hand(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Ben", "Mira Calder", "ben"))
    project.tracks[1].muted = project.tracks[2].muted = True
    world = inputs(project, show=complete_show())

    def names(pins: dict[str, Pin]) -> list[str]:
        return [c.name for c in resolve(world, pins).sections.credits.value]

    assert names({}) == ["Ana Reyes", "Ben"]
    refused = {"item.person[Mira Calder].img": Pin(value="ftp://x")}
    assert not _findings(resolve(world, refused), "blocker")
    by_hand = edited_pins(world, {}, _set("item.person[Mira Calder].exclude", False), "person")
    assert names(by_hand) == ["Ana Reyes", "Ben", "Mira Calder"]


def test_an_ad_and_the_lane_for_crosstalk_are_no_people(tmp_path: Path) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", "Ben", "Crosstalk", "Sponsor read"))
    ana, ben, both, ad = (track.id for track in project.tracks)
    project.clips = [
        Clip(
            id=lane,
            track_id=lane,
            source_id=source,
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        )
        for lane, source in (
            (ana, None),
            (ben, "seg_1"),
            (ben, "rec-1"),
            (both, None),
            (ad, "seg_1"),
        )
    ]
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="s",
            media_path="raw/room.wav",
            lanes=[ana, ben],
            crosstalk_mode="lane",
            crosstalk_lane=both,
            backend="x",
            method="cluster",
        )
    ]

    view = resolve(inputs(project, show=complete_show()), {})

    assert [c.name for c in view.sections.credits.value] == ["Ana Reyes", "Ben"]


def test_soundbites_are_the_approved_clips_and_odd_lengths_warn(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    add_clip(project, 612, 653, "Nobody asked the river")

    ok = resolve(inputs(project, show=complete_show()), {})
    add_clip(project, 10, 14, "Too short")
    short = resolve(inputs(project, show=complete_show()), {})

    assert [(s.title, s.start, s.end) for s in ok.sections.soundbites.value] == [
        ("Nobody asked the river", 612, 653)
    ]
    assert ok.sections.soundbites.source.rule == "1 approved clip"
    assert not [f for f in ok.findings if f.key == "item.soundbite"]
    assert [f.severity for f in short.findings if f.key == "item.soundbite"] == ["warn"]


def test_transcripts_are_the_exported_files_with_the_transcript_language(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    with_transcript(project, "pt-BR")
    files = ExportFiles(
        audio=mp3(),
        transcripts=(ExportFile("x.vtt", 1), ExportFile("x.srt", 2)),
    )

    view = resolve(inputs(project, show=complete_show(), files=files), {})

    assert [(t.format, t.language) for t in view.sections.transcripts.value] == [
        ("VTT", "pt-BR"),
        ("SRT", "pt-BR"),
    ]


def test_explicit_and_art_are_inherited_from_the_show_until_pinned(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())

    view = resolve(world, {})
    own = resolve(
        world,
        edited_pins(world, {}, _set("item.image", "https://cdn.example.test/ep.jpg"), "person"),
    )

    assert view.item["item.explicit"].source.from_ == "channel.explicit"
    assert view.sections.art.source.from_ == "channel.image"
    assert view.sections.art.value.alt == "The Long River cover art"
    assert own.sections.art.value.src == "https://cdn.example.test/ep.jpg"
    assert own.sections.art.source.kind == "pinned"


def test_the_channel_language_follows_the_transcript_until_the_show_sets_one(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    with_transcript(project, "es")
    show = complete_show()
    pins = {k: v for k, v in show.pins.items() if k != "channel.language"}

    view = resolve(inputs(project, show=complete_show(pins=pins)), {})

    assert view.channel["channel.language"].value == "es"
    assert view.channel["channel.language"].source.kind == "derived"


def test_a_show_pin_is_read_from_the_show_not_the_episode(tmp_path: Path) -> None:
    project = make_project(tmp_path)

    view = resolve(inputs(project, show=complete_show()), {"channel.title": pin("Ignored")})

    assert view.channel["channel.title"].value == "The Long River"


def test_notes_over_the_platform_limits_warn_by_platform(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())

    four_k = resolve(world, {"item.notes": pin("x" * 4001)})
    ten_k = resolve(world, {"item.notes": pin("x" * 10_001)})

    assert [f.platform for f in four_k.findings if f.key == "item.notes"] == ["PSP-1"]
    assert sorted(f.platform for f in ten_k.findings if f.key == "item.notes") == ["Apple", "PSP-1"]


def test_a_long_title_is_an_info_for_spotify(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    project.name = "T" * 101

    view = resolve(inputs(project, show=complete_show()), {})

    assert ("item.title", "info") in _findings(view)


def test_file_state_compares_the_rendered_feed_with_the_file_on_disk(tmp_path: Path) -> None:
    from podcast_mcp.feed.render import render

    project = make_project(tmp_path)
    world = inputs(project, show=complete_show())
    xml = render(resolve(world, {}))
    on_disk = inputs(project, show=complete_show(), files=ExportFiles(audio=mp3(), feed_xml=xml))

    assert resolve(on_disk, {}).file == "current"
    assert resolve(on_disk, {"item.intro": pin("New")}).file == "stale"
    assert resolve(world, {}).file == "none"


def test_the_empty_string_unsets_and_unsetting_nothing_changes_nothing(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())
    pins = {"item.intro": pin("Hello")}

    assert edited_pins(world, pins, _set("item.intro", ""), "person") == {}
    assert edited_pins(world, pins, _unset("item.title"), "person") == pins
    assert edited_pins(world, pins, _unset("item.nope"), "agent") == pins


@pytest.mark.parametrize(
    ("key", "value", "code"),
    [
        ("item.nope", "x", "feed_field_unknown"),
        ("item.guid", "urn:uuid:other", "feed_field_not_editable"),
        ("item.duration", 5, "feed_field_not_editable"),
        ("item.chapters", "x", "feed_field_edit_at_source"),
        ("item.enclosure.url", "http://cdn.example.test/a.mp3", "feed_value_invalid"),
        ("item.enclosure.url", "https://cdn.example.test/é.mp3", "feed_value_invalid"),
        ("item.season", 0, "feed_value_invalid"),
        ("item.pubDate", "next tuesday", "feed_value_invalid"),
        ("item.person[Ana].href", "ftp://x", "feed_value_invalid"),
        ("item.explicit", "maybe", "feed_value_invalid"),
    ],
)
def test_a_bad_edit_is_refused_with_a_code(
    tmp_path: Path, key: str, value: object, code: str
) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    with pytest.raises(CodedValueError) as raised:
        edited_pins(world, {}, _set(key, value), "person")

    assert raised.value.code == code


def test_lookup_knows_fields_and_person_attributes_only() -> None:
    assert lookup("item.title") is FIELDS[[s.key for s in FIELDS].index("item.title")]
    assert lookup("item.person[Ana Reyes].img").key == "item.person[Ana Reyes].img"
    assert lookup("item.person[Ana].nickname") is None
    assert lookup("nothing") is None


def test_identity_is_minted_once() -> None:
    feed = FeedSection()

    assert feed.mint_identity(EXPORTED_AT) is True
    guid, first = feed.guid, feed.first_exported_at
    assert guid.startswith("urn:uuid:") and first == "2026-10-23T09:00:00Z"
    assert feed.mint_identity(EXPORTED_AT.replace(year=2030)) is False
    assert (feed.guid, feed.first_exported_at) == (guid, first)


def test_the_hosted_audio_address_follows_the_template_and_the_export(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    show = complete_show(media_url="https://cdn.example.test/{file}")
    files = ExportFiles(audio=mp3("Episode 12 ü.mp3"))

    view = resolve(inputs(project, show=show, files=files), {})

    assert (
        view.item["item.enclosure.url"].value
        == "https://cdn.example.test/Episode%2012%20%C3%BC.mp3"
    )
    assert view.item["item.enclosure.type"].value == "audio/mpeg"
    assert (
        resolve(inputs(project, show=show, files=ExportFiles(audio=mp3("e.m4a"))), {})
        .item["item.enclosure.type"]
        .value
        == "audio/x-m4a"
    )


def test_every_person_in_the_roster_keeps_their_attributes(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    roster = (
        Person(
            "Ana Reyes",
            role="host",
            group="cast",
            img="https://i.example.test/a.jpg",
            href="https://a.example.test",
        ),
    )

    view = resolve(inputs(project, show=complete_show(roster=roster)), {})

    credit = view.sections.credits.value[0]
    assert (credit.img, credit.href, credit.group) == (
        "https://i.example.test/a.jpg",
        "https://a.example.test",
        None,
    )


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2026-10-23T09:00:00Z", "2026-10-23T09:00:00Z"),
        ("2026-10-23T09:00:00+02:00", "2026-10-23T07:00:00Z"),
        ("2026-10-23T09:00:00-05:30", "2026-10-23T14:30:00Z"),
        ("2026-10-23T09:00:00", "2026-10-23T09:00:00Z"),
        ("2026-10-23 09:00", "2026-10-23T09:00:00Z"),
        ("2026-10-23", "2026-10-23"),
        ("20261023", "2026-10-23"),
    ],
)
def test_a_publish_date_is_stored_as_utc_and_renders_as_rfc_2822(
    tmp_path: Path, given: str, stored: str
) -> None:
    from email.utils import parsedate_to_datetime

    from podcast_mcp.feed.render import render

    world = inputs(make_project(tmp_path), show=complete_show())

    pins = edited_pins(world, {}, _set("item.pubDate", given), "person")

    assert pins["item.pubDate"].value == stored
    xml = render(resolve(world, pins), item_only=True)
    date = xml.split("<pubDate>")[1].split("</pubDate>")[0]
    assert date.endswith(" GMT")
    assert parsedate_to_datetime(date).isoformat().startswith(stored[:19])


@pytest.mark.parametrize("given", ["garbage", "2026-13-45", "0001-01-01T00:00:00+14:00", "  "])
def test_a_publish_date_that_is_not_a_time_is_refused_or_unset(tmp_path: Path, given: str) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    if given.strip():
        with pytest.raises(CodedValueError) as raised:
            edited_pins(world, {}, _set("item.pubDate", given), "person")
        assert raised.value.code == "feed_value_invalid"
    else:
        assert (
            edited_pins(
                world,
                {"item.pubDate": pin("2026-10-23T09:00:00Z")},
                _set("item.pubDate", given),
                "person",
            )
            == {}
        )


def test_a_stored_pin_that_is_not_a_time_never_breaks_the_render(tmp_path: Path) -> None:
    from podcast_mcp.feed.render import render

    world = inputs(make_project(tmp_path), show=complete_show())
    view = resolve(world, {"item.pubDate": pin("garbage")})

    assert "<pubDate>" not in render(view)
    assert "<title>" in render(view, item_only=True)


def test_blank_text_is_an_unset_not_an_invalid_value(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())
    pins = {"item.intro": pin("Hello"), "item.season": pin(2)}

    assert edited_pins(world, pins, _set("item.intro", "   \n\t"), "person") == {
        "item.season": pins["item.season"]
    }


@pytest.mark.parametrize("value", [True, False, 0, 1_000_000, "x", 2.5])
def test_season_and_episode_are_whole_numbers_in_range(tmp_path: Path, value: object) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    for key in ("item.season", "item.episode"):
        with pytest.raises(CodedValueError) as raised:
            edited_pins(world, {}, _set(key, value), "person")
        assert raised.value.code == "feed_value_invalid"


def test_a_number_may_arrive_as_text(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    assert edited_pins(world, {}, _set("item.season", "3"), "person")["item.season"].value == 3
    assert (
        edited_pins(world, {}, _set("item.season", 999_999), "person")["item.season"].value
        == 999_999
    )


def test_the_channel_language_keeps_its_case(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    with_transcript(project, "pt-BR")

    pins = {k: v for k, v in complete_show().pins.items() if k != "channel.language"}

    view = resolve(inputs(project, show=complete_show(pins=pins)), {})

    assert view.channel["channel.language"].value == "pt-BR"


def test_a_missing_guid_is_a_finding_that_blocks_nothing(tmp_path: Path) -> None:
    from podcast_mcp.feed.render import render

    project = make_project(tmp_path)
    project.feed.guid = None

    view = resolve(inputs(project, show=complete_show()), {})

    finding = next(f for f in view.findings if f.key == "item.guid")
    assert (finding.severity, finding.message) == ("info", "Created when you write the feed file.")
    assert "<guid" not in render(view)
    assert not [f for f in view.findings if f.severity == "blocker"]


def test_a_minted_guid_has_no_finding(tmp_path: Path) -> None:
    view = resolve(inputs(make_project(tmp_path), show=complete_show()), {})

    assert [f for f in view.findings if f.key == "item.guid"] == []


@pytest.mark.parametrize("name", ["Ana [host]", "Ana]", "[x]", "A].role"])
def test_a_speaker_whose_name_holds_a_bracket_can_be_pinned_and_excluded(
    tmp_path: Path, name: str
) -> None:
    project = make_project(tmp_path, speakers=(name,))
    world = inputs(project, show=complete_show())
    key = f"item.person[{name}].href"

    pins = edited_pins(world, {}, _set(key, "https://a.example.test"), "person")
    hidden = edited_pins(world, pins, _set(f"item.person[{name}].exclude", True), "person")

    assert lookup(key).key == key
    assert resolve(world, pins).sections.credits.value[0].href == "https://a.example.test"
    assert resolve(world, hidden).sections.credits.value == []


def test_a_person_pin_needs_a_speaker_but_a_stale_one_can_still_be_cleared(
    tmp_path: Path,
) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())
    key = "item.person[Nobody].role"

    with pytest.raises(CodedValueError) as set_raised:
        edited_pins(world, {}, _set(key, "host"), "person")
    with pytest.raises(CodedValueError) as unset_raised:
        cleared_pins(world, {}, key)

    assert (set_raised.value.code, unset_raised.value.code) == ("feed_field_unknown",) * 2
    assert cleared_pins(world, {key: pin("host")}, key) == {}


def test_a_role_must_come_from_the_podcast_taxonomy(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())
    key = "item.person[Ana Reyes].role"

    pins = edited_pins(world, {}, _set(key, "  Co-Host "), "person")
    with pytest.raises(CodedValueError) as raised:
        edited_pins(world, {}, _set(key, "bogus role"), "person")

    assert pins[key].value == "co-host"
    assert raised.value.code == "feed_value_invalid" and "guest host" in str(raised.value)


def test_person_text_and_soundbite_titles_are_capped(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    add_clip(project, 0, 30, "t" * 500)
    world = inputs(project, show=complete_show())

    with pytest.raises(CodedValueError):
        edited_pins(world, {}, _set("item.person[Ana Reyes].group", "g" * 129), "person")
    assert len(resolve(world, {}).sections.soundbites.value[0].title) == 128


@pytest.mark.parametrize("edit", [_set("channel.title", "X"), _unset("channel.title")])
def test_show_settings_are_refused_for_every_edit_before_any_pin_is_written(
    tmp_path: Path, edit: FeedEdit
) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    with pytest.raises(CodedValueError) as raised:
        edited_pins(world, {}, edit, "person")

    assert raised.value.code == "feed_show_unavailable"


def test_unsetting_a_key_that_names_nothing_is_refused(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    with pytest.raises(CodedValueError) as raised:
        cleared_pins(world, {}, "item.nope")

    assert raised.value.code == "feed_field_unknown"
    assert cleared_pins(world, {}, "item.title") == {}


def test_pinned_notes_never_use_a_line_break_element() -> None:
    from podcast_mcp.feed.notes import pinned_notes_html

    html = pinned_notes_html("line1\nline2\n\n  \nline3 <b>")

    assert html == "<p>line1</p><p>line2</p><p>line3 &lt;b&gt;</p>"


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2026-10-23T09:00:00Z", "2026-10-23T09:00:00Z"),
        ("2026-10-23T09:00:00+02:00", "2026-10-23T07:00:00Z"),
        ("2026-10-23T09:00:00", "2026-10-23T09:00:00Z"),
        ("2026-10-23", "2026-10-23T00:00:00Z"),
    ],
)
def test_the_first_export_time_is_stored_as_utc_text(given: str, stored: str) -> None:
    assert FeedSection(first_exported_at=given).first_exported_at == stored


@pytest.mark.parametrize("bad", ["", "yesterday", "2026-13-45T00:00:00Z"])
def test_a_hand_edited_first_export_time_that_is_not_a_time_is_rejected_at_load(bad: str) -> None:
    with pytest.raises(ValueError, match="ISO 8601"):
        FeedSection.model_validate({"first_exported_at": bad})


def test_minting_with_a_naive_time_means_utc_not_this_machines_zone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from datetime import datetime

    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    try:
        feed = FeedSection()
        feed.mint_identity(datetime(2026, 10, 23, 9, 0, 0))
    finally:
        monkeypatch.undo()
        time.tzset()

    assert feed.first_exported_at == "2026-10-23T09:00:00Z"


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("channel.title", "x" * 5000, "Show title is too long."),
        ("channel.podroll", "ftp://x", "Recommended shows must start with a feed guid"),
        ("channel.explicit", "maybe", "That isn't the kind of value the explicit setting takes."),
        (
            "channel.link",
            "https://a.example.test/a b",
            "Website must be an https address with no spaces or special characters.",
        ),
        (
            "channel.link",
            "https://a.example.test/" + "a" * 2000,
            "Website must be at most 2000 characters.",
        ),
        (
            "channel.owner.email",
            "not-an-email",
            "Owner email must be an email address with a name, an @ and a domain.",
        ),
        (
            "channel.language",
            "zzzz",
            "Language must be a language code of two or three letters, with an optional region.",
        ),
        (
            "channel.person[Ana].href",
            "nope",
            "A host's link must be an https address with no spaces or special characters.",
        ),
        (
            "channel.person[Ana].img",
            "nope",
            "A host's picture must be an https address with no spaces or special characters.",
        ),
        (
            "item.person[Ana].href",
            "nope",
            "A person's link must be an https address with no spaces or special characters.",
        ),
        (
            "channel.mediaUrl",
            "https://cdn.example.test/a.mp3",
            "must have exactly one place for the file name.",
        ),
    ],
)
def test_a_refusal_names_the_problem_without_echoing_input_examples_or_placeholders(
    key: str, value: object, expected: str
) -> None:
    from podcast_mcp.feed.model import SetEdit
    from podcast_mcp.feed.resolve import FeedValueInvalidError, checked_value
    from podcast_mcp.util.coded_error import guest_message_for_code

    with pytest.raises(FeedValueInvalidError) as raised:
        checked_value(SetEdit(key=key, value=value))

    sentence = str(raised.value)
    assert expected in sentence
    assert str(value) not in sentence
    for leaked in ("example.test", "{", "}", "2026-"):
        assert leaked not in sentence
    assert raised.value.guest_message() == guest_message_for_code("feed_value_invalid")


@pytest.mark.parametrize(
    "key", ["channel.trailer", "channel.podroll", "channel.publisher", "channel.value"]
)
def test_a_malformed_extra_names_its_label_and_never_shows_an_example_line(key: str) -> None:
    from podcast_mcp.feed.model import SetEdit
    from podcast_mcp.feed.resolve import FeedValueInvalidError, checked_value

    with pytest.raises(FeedValueInvalidError) as raised:
        checked_value(SetEdit(key=key, value="ftp://not-this"))

    sentence = str(raised.value)
    assert sentence.endswith(".") and "ftp://not-this" not in sentence
    assert "example.test" not in sentence and "{" not in sentence


def test_the_two_hosting_addresses_have_distinct_labels() -> None:
    assert lookup("channel.mediaUrl").label == "hosting address template"  # type: ignore[union-attr]
    assert lookup("item.enclosure.url").label == "episode hosting address"  # type: ignore[union-attr]


def test_the_guest_sentence_of_a_refusal_uses_the_code_copy_and_never_carries_a_host_path() -> None:
    from podcast_mcp.feed.resolve import FeedValueInvalidError
    from podcast_mcp.util.coded_error import guest_message_for_code

    leaky = FeedValueInvalidError("Artwork /Users/host/Podcasts/private/cover.png is not valid.")
    plain = FeedValueInvalidError("Show title is too long.")

    expected_guest = guest_message_for_code("feed_value_invalid")
    assert "/Users/host" not in leaky.guest_message()
    assert leaky.guest_message() == expected_guest
    assert plain.guest_message() == expected_guest
    assert str(plain) == "Show title is too long."


HTTP_URL = "http://cdn.example.test/private/ep.mp3?token=SECRET"
LONG_URL = "https://cdn.example.test/" + "a" * 2004


def _blockers(view, key: str):
    return [f for f in view.findings if f.key == key and f.severity == "blocker"]


def _stored(tmp_path: Path, key: str, value: object):
    project = make_project(tmp_path)
    if key.startswith("channel."):
        base = complete_show()
        show = complete_show(pins={**base.pins, key: pin(value)})
        return resolve(inputs(project, show=show), {})
    return resolve(inputs(project, show=complete_show()), {key: pin(value)})


@pytest.mark.parametrize("value", [HTTP_URL, LONG_URL], ids=["http", "over-2000"])
def test_a_stored_enclosure_address_the_field_refuses_is_a_blocker_and_stays_pinned(
    tmp_path: Path, value: str
) -> None:
    view = _stored(tmp_path, "item.enclosure.url", value)

    found = _blockers(view, "item.enclosure.url")
    assert len(found) == 1
    assert "The stored episode hosting address is not valid: " in found[0].message
    assert found[0].message.endswith("Set it again or unset it.")
    assert "SECRET" not in found[0].message and "cdn.example.test" not in found[0].message
    assert view.item["item.enclosure.url"].value == value


def test_the_blocker_names_the_https_rule_and_the_length_rule(tmp_path: Path) -> None:
    http = _blockers(_stored(tmp_path, "item.enclosure.url", HTTP_URL), "item.enclosure.url")
    long = _blockers(_stored(tmp_path, "item.enclosure.url", LONG_URL), "item.enclosure.url")

    assert "https address" in http[0].message
    assert "at most 2000 characters" in long[0].message


def test_a_stored_enclosure_address_of_exactly_2000_characters_is_fine(tmp_path: Path) -> None:
    value = "https://cdn.example.test/" + "a" * (2000 - len("https://cdn.example.test/"))
    assert len(value) == 2000

    view = _stored(tmp_path, "item.enclosure.url", value)

    assert _blockers(view, "item.enclosure.url") == []
    assert view.item["item.enclosure.url"].value == value


def test_a_valid_stored_enclosure_address_stays_pinned_without_a_finding(tmp_path: Path) -> None:
    value = "https://cdn.example.test/ep.mp3"

    view = _stored(tmp_path, "item.enclosure.url", value)

    assert [f for f in view.findings if f.key == "item.enclosure.url"] == []
    assert view.item["item.enclosure.url"].value == value


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("channel.link", HTTP_URL),
        ("channel.language", "not a code " + HTTP_URL),
        ("channel.image", HTTP_URL),
        ("channel.owner.email", "nope " + HTTP_URL),
        ("channel.mediaUrl", "https://cdn.example.test/SECRET-no-slot"),
        ("channel.newFeedUrl", HTTP_URL),
        ("item.enclosure.url", HTTP_URL),
        ("item.image", HTTP_URL),
    ],
    ids=lambda v: v if v.startswith(("channel.", "item.")) else "",
)
def test_a_stored_value_its_field_refuses_is_exactly_one_blocker_that_never_echoes_it(
    tmp_path: Path, key: str, value: str
) -> None:
    view = _stored(tmp_path, key, value)

    found = _blockers(view, key)
    assert len(found) == 1
    assert "is not valid: " in found[0].message
    assert "SECRET" not in found[0].message and "cdn.example.test" not in found[0].message


def test_a_stored_art_file_that_is_gone_is_reported_missing_not_refused(tmp_path: Path) -> None:
    view = _stored(tmp_path, "channel.image", str(tmp_path / "gone.png"))

    assert _blockers(view, "channel.image") == []
    assert "gone.png is missing" in view.channel["channel.image"].source.why


def test_a_stored_art_file_that_exists_is_not_refused(tmp_path: Path) -> None:
    art = tmp_path / "cover.png"
    art.write_bytes(b"png")
    project = make_project(tmp_path)
    base = complete_show()
    show = complete_show(pins={**base.pins, "channel.image": pin(str(art))})
    view = resolve(replace(inputs(project, show=show), show_art=ExportFile("cover.png", 3)), {})

    assert _blockers(view, "channel.image") == []
    assert not any("missing" in f.message for f in view.findings if f.key == "channel.image")
    assert "is missing" not in getattr(view.channel["channel.image"].source, "why", "")


def test_a_stored_art_file_with_a_wrong_extension_is_refused_even_when_it_exists(
    tmp_path: Path,
) -> None:
    art = tmp_path / "cover.gif"
    art.write_bytes(b"gif")

    view = _stored(tmp_path, "channel.image", str(art))

    found = _blockers(view, "channel.image")
    assert len(found) == 1
    assert "is not valid: " in found[0].message


@pytest.mark.parametrize(
    "value",
    [
        " https://cdn.example.test/x.jpg?token=SECRET",
        "ftp://cdn.example.test/x.jpg?token=SECRET",
        "javascript:alert(1)//x.png?token=SECRET",
        "http:cdn.example.test/x.png?token=SECRET",
        "/tmp/x.png?token=SECRET",
        "/tmp/x.png#SECRET",
        "/tmp/x.png ",
    ],
)
def test_a_stored_art_value_that_is_not_a_plain_local_path_is_refused_and_never_leaks(
    tmp_path: Path, value: str
) -> None:
    view = _stored(tmp_path, "channel.image", value)

    found = _blockers(view, "channel.image")
    assert len(found) == 1
    assert all("SECRET" not in f.message for f in view.findings)
    assert "SECRET" not in getattr(view.channel["channel.image"].source, "why", "")


@pytest.mark.parametrize("value", ["//[x.png", "//a\u2100b/x.png"])
def test_a_stored_art_value_urlsplit_cannot_parse_is_a_blocker_not_a_crash(
    tmp_path: Path, value: str
) -> None:
    view = _stored(tmp_path, "channel.image", value)

    assert len(_blockers(view, "channel.image")) == 1


def test_a_stored_art_path_for_a_home_that_does_not_exist_is_a_blocker_that_never_leaks(
    tmp_path: Path,
) -> None:
    view = _stored(tmp_path, "channel.image", "~nouser/SECRETDIR/x.png")

    assert len(_blockers(view, "channel.image")) == 1
    assert all("SECRETDIR" not in f.message for f in view.findings)


@pytest.mark.parametrize("key", ["channel.image", "item.image"])
def test_a_stored_art_path_the_filesystem_refuses_is_a_blocker_that_never_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    """The failure is forced, so the result does not depend on the filesystem's name limit
    or on how a Python version treats the error (3.14's ``is_file`` swallows it)."""
    real_stat = Path.stat

    def refuse(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if "SECRETDIR" in str(self):
            raise OSError(errno.ENAMETOOLONG, f"File name too long: '{self}'")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", refuse)

    view = _stored(tmp_path, key, "/SECRETDIR/x.png")

    assert len(_blockers(view, key)) == 1
    assert all("SECRETDIR" not in f.message for f in view.findings)
    shown = view.channel.get(key)
    assert "SECRETDIR" not in getattr(getattr(shown, "source", None), "why", "")


HOSTILE = [
    "https://tokx:secx\uff03@h.example/a.png?t=SECRETQ",
    "https://tokx:secx@h.example/a.png?token=SECRETQ",
    "https://h.example/a.png?token=SECRETQ ",
    "https://h.example/\u00e9SECRETQ",
    "https://h.example/SECRETQ/" + "a" * 2100,
    "//[SECRETQ.png",
    "https://[SECRETQ/x",
    "ftp://tokx:secx@h.example/SECRETQ",
]


@pytest.mark.parametrize("value", HOSTILE)
@pytest.mark.parametrize(
    "key",
    [
        "channel.link",
        "channel.newFeedUrl",
        "channel.image",
        "channel.mediaUrl",
        "item.enclosure.url",
        "item.image",
    ],
)
def test_no_stored_url_refusal_holds_any_part_of_the_stored_value(
    tmp_path: Path, key: str, value: str
) -> None:
    view = _stored(tmp_path, key, value)

    texts = [f.message for f in view.findings]
    texts += [getattr(r.source, "why", "") or "" for r in {**view.channel, **view.item}.values()]
    for secret in ("tokx", "secx", "SECRETQ", "h.example", "\uff03"):
        assert all(secret not in t for t in texts), (key, value, secret)


def test_every_message_a_field_rule_raises_is_on_the_refusal_allow_list() -> None:
    import ast

    from podcast_mcp.feed import resolve as module

    root = Path(module.__file__).parent
    unlisted = []
    scanned = [
        root / name
        for name in (
            "extras.py",
            "field_resolvers.py",
            "fields.py",
            "optional_fields.py",
            "urls.py",
        )
    ]
    scanned.append(root.parent / "models" / "feed.py")
    for path in scanned:
        for node in ast.walk(ast.parse(path.read_text())):
            if not (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and getattr(node.exc.func, "id", "") == "ValueError"
                and node.exc.args
            ):
                continue
            arg = node.exc.args[0]
            if isinstance(arg, ast.Constant):
                text = str(arg.value)
            elif isinstance(arg, ast.JoinedStr):
                text = "".join(
                    str(p.value) if isinstance(p, ast.Constant) else "1" for p in arg.values
                )
            else:
                continue
            if not module.is_static_rule_message(text):
                unlisted.append((path.name, text))
    assert not unlisted, unlisted
    assert module.is_static_rule_message("netloc 'x' contains invalid characters") is False


def test_a_local_path_in_the_episode_image_is_not_exempt(tmp_path: Path) -> None:
    view = _stored(tmp_path, "item.image", str(tmp_path / "gone.png"))

    assert len(_blockers(view, "item.image")) == 1


@pytest.mark.parametrize("key", ["item.funding", "item.value", "channel.chat", "channel.trailer"])
def test_an_optional_row_the_shape_check_already_blocks_gets_no_second_blocker(
    tmp_path: Path, key: str
) -> None:
    value = "http://cdn.example.test/SECRET"

    view = _stored(tmp_path, key, value)

    found = _blockers(view, key)
    assert len(found) == 1
    assert "SECRET" not in found[0].message


def test_a_stored_pub_date_that_is_not_a_time_is_a_blocker_and_is_not_rendered(
    tmp_path: Path,
) -> None:
    from podcast_mcp.feed.render import render

    view = _stored(tmp_path, "item.pubDate", "garbage")

    found = _blockers(view, "item.pubDate")
    assert len(found) == 1 and "is not valid: " in found[0].message
    assert "<pubDate>" not in render(view)


@pytest.mark.parametrize(
    ("key", "value", "phrase"),
    [
        ("item.season", 0, "outside the allowed range"),
        ("item.title", "T" * 5000, "is too long"),
        ("item.intro", "  ", "is blank"),
        ("item.title", 5, "not the kind of value"),
        ("item.enclosure.url", 5, "not the kind of value"),
    ],
)
def test_the_other_stored_refusals_keep_their_words(
    tmp_path: Path, key: str, value: object, phrase: str
) -> None:
    found = _blockers(_stored(tmp_path, key, value), key)

    assert len(found) == 1 and phrase in found[0].message


def _shown_everywhere(view) -> list[str]:
    """Every place a guest could read the view: the facts, the item XML, the feed XML and the notes.

    Each one must also be writable as UTF-8."""
    shown = [
        json.dumps(view.wire(), default=str, ensure_ascii=False),
        render(view, item_only=True),
        render(view),
        notes_html(view),
    ]
    for text in shown:
        text.encode()
    return shown


@pytest.mark.parametrize(
    ("key", "value_pattern"),
    [
        ("channel.link", "{address}"),
        ("channel.image", "{address}"),
        ("item.image", "{address}"),
        ("channel.newFeedUrl", "{address}"),
        ("item.funding", "{address} Support the show"),
        ("channel.license", "cc-by-4.0 {address}"),
        ("item.alternateEnclosure", "{address} audio/mpeg"),
        pytest.param("item.enclosure.url", "{address}" + "x" * 2000, id="overlong-enclosure"),
        ("channel.link", "{malformed_address}"),
        ("channel.mediaUrl", "{address}"),
        pytest.param("item.funding", "{address} " + "x" * 128, id="overlong-message"),
        ("channel.trailer", "{address} not-a-date Trailer"),
        ("item.alternateEnclosure", "{address}"),
        ("channel.publisher", "invalid-guid {address}"),
        ("channel.chat", "matrix {address} lobby"),
        (
            "channel.podroll",
            "invalid-guid https://cdn.example.test/feed.xml\n"
            "11111111-1111-1111-1111-111111111111 {address}",
        ),
    ],
)
def test_credentials_in_other_feed_url_fields_are_withheld(
    tmp_path: Path, key: str, value_pattern: str
) -> None:
    private_marker = uuid4().hex
    parts = urlsplit("https://cdn.example.test/episode")
    address = parts._replace(netloc=f"{private_marker}@{parts.netloc}").geturl()
    malformed = parts._replace(netloc=f"{private_marker}@[").geturl()
    view = _stored(
        tmp_path, key, value_pattern.format(address=address, malformed_address=malformed)
    )

    findings = _blockers(view, key)
    assert len(findings) == 1 and "without credentials" in findings[0].message
    disclosed = any(private_marker in text for text in _shown_everywhere(view))
    assert not disclosed


def test_a_funding_message_keeps_text_distinct_from_the_address(tmp_path: Path) -> None:
    parts = urlsplit("https://cdn.example.test/reader")
    text_example = parts._replace(netloc=f"{uuid4().hex}@{parts.netloc}").geturl()
    choice = f"https://cdn.example.test/give Text example {text_example}"

    view = _stored(tmp_path, "item.funding", choice)

    assert not _blockers(view, "item.funding")
    preserved = view.item["item.funding"].value == choice
    assert preserved


@pytest.mark.parametrize("server", ["chat.example.test", "https://chat.example.test/lobby"])
def test_chat_keeps_the_existing_server_forms(tmp_path: Path, server: str) -> None:
    value = f"matrix {server} lobby"

    view = _stored(tmp_path, "channel.chat", value)

    assert not _blockers(view, "channel.chat")
    assert view.channel["channel.chat"].value == value
    assert f'server="{server}"' in render(view)


@pytest.mark.parametrize("key", ["channel.image", "item.image"])
@pytest.mark.parametrize(
    "where",
    ["cover.gif", "SECRETDIR/cover.gif", "SECRETDIR/cover.png?t=1", "SECRETDIR/cover.jpg "],
    ids=["gif-here", "gif-in-secret-dir", "query-in-secret-dir", "space-in-secret-dir"],
)
def test_a_refused_local_art_path_never_reaches_the_facts_or_the_feed_xml(
    tmp_path: Path, key: str, where: str
) -> None:
    target = tmp_path / where.rstrip(" ").split("?")[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"gif")
    value = str(tmp_path / where)

    view = _stored(tmp_path, key, value)

    assert len(_blockers(view, key)) == 1
    for text in _shown_everywhere(view):
        assert "SECRETDIR" not in text and str(tmp_path) not in text
    assert all(str(tmp_path) not in f.message for f in view.findings)


def test_a_missing_art_file_with_a_wrong_extension_is_refused(tmp_path: Path) -> None:
    view = _stored(tmp_path, "channel.image", str(tmp_path / "cover.gif"))

    found = _blockers(view, "channel.image")
    assert len(found) == 1 and "is not valid: " in found[0].message
    assert "gone" not in getattr(view.channel["channel.image"].source, "why", "")


@pytest.mark.parametrize(
    ("key", "value", "secret"),
    [
        ("channel.link", "https://[SECRETQ/x", "SECRETQ"),
        ("channel.image", "~nouser/SECRETDIR/x.png", "SECRETDIR"),
        ("channel.image", "//[SECRETQ.png", "SECRETQ"),
    ],
)
def test_a_set_the_parser_cannot_read_gives_the_rule_and_never_the_value(
    key: str, value: str, secret: str
) -> None:
    from podcast_mcp.feed.model import SetEdit
    from podcast_mcp.feed.resolve import FeedValueInvalidError, checked_value

    with pytest.raises(FeedValueInvalidError) as raised:
        checked_value(SetEdit(key=key, value=value))

    sentence = str(raised.value)
    assert secret not in sentence and "~nouser" not in sentence
    assert "must be an https address" in sentence


def test_an_art_check_the_system_cannot_complete_gives_the_art_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.feed import urls

    def refuse(self: Path, *args: Any, **kwargs: Any) -> Path:
        raise OSError(errno.ELOOP, f"Too many levels of symbolic links: '{self}'")

    monkeypatch.setattr(Path, "resolve", refuse)

    with pytest.raises(ValueError) as raised:
        urls.check_art_ref("/SECRETDIR/x.png")
    assert str(raised.value) == urls.ART_RULE

    def loop(self: Path, *args: Any, **kwargs: Any) -> Path:
        raise RuntimeError(f"Symlink loop from '{self}'")

    monkeypatch.setattr(Path, "resolve", loop)

    with pytest.raises(ValueError) as raised:
        urls.check_art_ref("/SECRETDIR/x.png")
    assert str(raised.value) == urls.ART_RULE


@pytest.mark.parametrize(
    "template",
    ["https://[x/{file}", "https://a℀b/{file}", "http://cdn.example.test/{file}"],
    ids=["bracket", "nfkc-netloc", "http"],
)
def test_a_stored_hosting_address_the_show_cannot_use_is_a_blocker_and_makes_no_guid(
    tmp_path: Path, template: str
) -> None:
    from podcast_mcp.feed.render import render

    project = make_project(tmp_path)
    view = resolve(inputs(project, show=complete_show(media_url=template)), {})

    found = _blockers(view, "channel.mediaUrl")
    assert len(found) == 1
    assert found[0].message.startswith("The stored hosting address template is not valid: ")
    assert "cdn.example.test" not in found[0].message and "[x" not in found[0].message
    assert "podcast:guid" not in render(view)


def test_the_art_and_https_rules_are_on_the_allow_list_and_a_refused_art_path_says_the_art_rule(
    tmp_path: Path,
) -> None:
    from podcast_mcp.feed import resolve as module
    from podcast_mcp.feed.urls import ART_RULE, HTTPS_RULE

    assert module.is_static_rule_message(ART_RULE) and module.is_static_rule_message(HTTPS_RULE)
    assert module.is_static_rule_message("must be a Podcast Taxonomy role: co-host, co-writer")

    found = _blockers(
        _stored(tmp_path, "channel.image", str(tmp_path / "cover.gif")), "channel.image"
    )

    assert ART_RULE in found[0].message


LONE = "a\ud800b"
SURROGATE_KEYS = ["item.notes", "item.license", "channel.license", "channel.updateFrequency"]


@pytest.mark.parametrize("key", SURROGATE_KEYS)
def test_setting_text_with_a_lone_surrogate_is_refused_with_a_static_sentence(key: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        checked_value(_set(key, LONE))

    assert raised.value.code == "feed_value_invalid"
    assert "lone surrogate" in str(raised.value)
    str(raised.value).encode()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("item.notes", "a\x00b"),
        ("item.notes", "caf\u00e9 \U0001f399 \u8a71"),
        ("item.notes", " a\nb "),
        ("channel.updateFrequency", "a\x00b"),
        ("channel.updateFrequency", "caf\u00e9 \U0001f399"),
        ("item.license", "a\x00b"),
        ("channel.license", "a\x00b"),
    ],
)
def test_text_utf8_can_store_is_still_accepted_as_typed(key: str, value: str) -> None:
    assert checked_value(_set(key, value))[1] == value


def test_the_surrogate_refusal_is_on_the_static_message_allow_list() -> None:
    with pytest.raises(ValidationError) as raised:
        lookup("item.notes").value.validate_python(LONE)

    message = str(raised.value.errors()[0]["msg"]).removeprefix("Value error, ")
    assert is_static_rule_message(message)


@pytest.mark.parametrize("key", SURROGATE_KEYS)
def test_a_stored_lone_surrogate_is_an_unusable_pin_that_never_raises(
    tmp_path: Path, key: str
) -> None:
    view = _stored(tmp_path, key, LONE)

    found = _blockers(view, key)
    assert len(found) == 1
    assert "is not the kind of value this setting takes" in found[0].message
    assert all("\ud800" not in f.message for f in view.findings)
    fact = (view.item | view.channel).get(key)
    assert fact is None or (fact.source.kind != "pinned" and fact.value != LONE)
    _shown_everywhere(view)


def test_a_stored_lone_surrogate_in_the_show_description_is_unusable_too(tmp_path: Path) -> None:
    view = _stored(tmp_path, "channel.description", LONE)

    assert any("kind of value" in f.message for f in _blockers(view, "channel.description"))
    _shown_everywhere(view)


def test_a_stored_non_text_value_is_still_unusable_as_before(tmp_path: Path) -> None:
    view = _stored(tmp_path, "item.notes", 5)

    assert len(_blockers(view, "item.notes")) == 1
    _shown_everywhere(view)


def test_a_chapter_title_and_a_speaker_with_a_lone_surrogate_compose_like_the_xml(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path, speakers=("Ana Reyes", LONE))
    project.chapters[1].title = LONE

    view = resolve(inputs(project, show=complete_show()), {})

    notes = notes_html(view)
    assert "0:00 Cold open" in notes and "5:12 ab</li>" in notes and "ab, guest" in notes
    assert [c.title for c in view.sections.chapters.value][1] == "ab"
    assert [c.name for c in view.sections.credits.value][1] == "ab"
    _shown_everywhere(view)


def test_pinned_notes_with_a_nul_print_without_it_like_the_xml(tmp_path: Path) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())
    view = resolve(world, {"item.notes": pin("a\x00b\nc")})

    assert notes_html(view) == "<p>ab</p><p>c</p>"


def test_the_byte_counts_cannot_raise_on_text_that_skipped_the_field_rules() -> None:
    assert _notes_length_findings(LONE) == []
    assert list(_long_description(None, Found(LONE * 3000, None))) != []
    assert [f.platform for f in _notes_length_findings("\u00e9" * 2002)] == ["PSP-1"]


def _roster_world(**person: str):
    return lambda project: inputs(
        project, show=complete_show(roster=(Person("Ana Reyes", **person),))
    )


def _named(project):
    project.name = LONE
    return inputs(project, show=complete_show())


def _clipped(project):
    add_clip(project, 10, 40, LONE)
    return inputs(project, show=complete_show())


DERIVED = {
    "project name": _named,
    "clip title": _clipped,
    "roster name": lambda project: inputs(project, show=complete_show(roster=(Person(LONE),))),
    "roster role": _roster_world(role=LONE),
    "roster group": _roster_world(group=LONE),
    "roster img": _roster_world(img=LONE),
    "roster href": _roster_world(href=LONE),
    "show id": lambda project: inputs(project, show=complete_show(id=LONE)),
    "picker title": lambda project: inputs(
        project, shows=[ShowSummary("a", LONE), ShowSummary("b", "B")]
    ),
    "picker id": lambda project: inputs(
        project, shows=[ShowSummary(LONE, "A"), ShowSummary("b", "B")]
    ),
}


@pytest.mark.parametrize("scenario", DERIVED)
def test_a_stored_lone_surrogate_in_derived_text_never_raises_on_any_surface(
    tmp_path: Path, scenario: str
) -> None:
    project = make_project(tmp_path)
    world = DERIVED[scenario](project)
    view = resolve(world, {})

    _shown_everywhere(view)
    for finding in view.findings:
        finding.message.encode()


def test_a_pin_over_a_stored_title_with_a_lone_surrogate_reads_and_edits(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    project.name = LONE
    world = inputs(project, show=complete_show())
    pins = {"item.title": pin("Mine", basis=digest(LONE))}

    _shown_everywhere(resolve(world, pins))
    assert edited_pins(world, {}, _set("item.title", "Fine"), "person")["item.title"].basis


def test_a_digest_of_non_encodable_text_hashes_the_surrogate_and_normal_text_keeps_its_digest() -> (
    None
):
    assert short_digest("caf\u00e9") == "850f7dc43910ff89"
    assert short_digest(LONE) == hashlib.sha256(b"a\xed\xa0\x80b").hexdigest()[:16]


@pytest.mark.parametrize(
    "key",
    ["item.nope\ud800", "item.person[a\ud800b].role", "show\ud800"],
    ids=["unknown-key", "person-key", "show-key"],
)
def test_a_refusal_never_echoes_a_key_with_a_lone_surrogate(tmp_path: Path, key: str) -> None:
    world = inputs(make_project(tmp_path), show=complete_show())

    for call in (
        lambda: edited_pins(world, {}, _set(key, "x"), "person"),
        lambda: cleared_pins(world, {}, key),
    ):
        with pytest.raises(CodedValueError) as raised:
            call()
        message = str(raised.value)
        assert raised.value.code.startswith("feed_")
        assert "\ud800" not in message and key not in message
        message.encode()


SECRET = "SECRETBEARER123"
ANA = "Ana Reyes"
HTTPS_RULE_TEXT = "must be an https address with no spaces or special characters"
LONG_HTTPS = "https://x.example.test/" + "a" * 2100
TAXONOMY_HEAD = "must be a Podcast Taxonomy role: "


def _people_world(
    tmp_path: Path,
    pins: dict[str, object] | None = None,
    roster: tuple[Person, ...] | None = None,
    show_pins: dict[str, object] | None = None,
    speakers: tuple[str, ...] = (ANA,),
    **show: object,
):
    project = make_project(tmp_path, speakers=speakers)
    overrides = dict(show)
    if roster is not None:
        overrides["roster"] = roster
    if show_pins:
        overrides["pins"] = {**complete_show().pins, **{k: pin(v) for k, v in show_pins.items()}}
    world = inputs(project, show=complete_show(**overrides))
    return world, {k: pin(v) for k, v in (pins or {}).items()}


def _people(tmp_path: Path, **kwargs: Any):
    world, pins = _people_world(tmp_path, **kwargs)
    return resolve(world, pins)


def _person_tags(view) -> list[str]:
    return re.findall(r"<podcast:person[^>]*>[^<]*</podcast:person>", render(view, item_only=True))


def _person_blockers(view) -> list[tuple[str | None, str]]:
    return [(f.key, f.message) for f in view.findings if f.severity == "blocker"]


def _blocker_text(noun: str, phrase: str) -> str:
    return f"The stored {noun} {phrase}. Set it again or unset it."


IMG_REFUSED = {
    "ftp": "ftp://x.example.test/a.png",
    "javascript": "javascript:alert(1)",
    "http": "http://x.example.test/a.png",
    "relative": "/a.png",
    "newline": "https://x.example.test/a\n.png",
}
HREF_REFUSED = {
    "mailto": "mailto:a@b.example",
    "http": "http://x.example.test/a",
    "relative": "a/b",
    "newline": "https://x.example.test/a\nb",
}


@pytest.mark.parametrize(
    ("attr", "word", "value", "phrase"),
    [
        *[("img", "picture", v, f"is not valid: {HTTPS_RULE_TEXT}") for v in IMG_REFUSED.values()],
        ("img", "picture", LONG_HTTPS, "is not valid: must be at most 2000 characters"),
        *[("href", "link", v, f"is not valid: {HTTPS_RULE_TEXT}") for v in HREF_REFUSED.values()],
        ("href", "link", LONG_HTTPS, "is not valid: must be at most 2000 characters"),
    ],
    ids=[
        *[f"img-{k}" for k in IMG_REFUSED],
        "img-over-2000",
        *[f"href-{k}" for k in HREF_REFUSED],
        "href-over-2000",
    ],
)
def test_a_stored_episode_person_picture_or_link_the_rule_refuses_is_a_blocker_and_is_dropped(
    tmp_path: Path, attr: str, word: str, value: str, phrase: str
) -> None:
    key = f"item.person[{ANA}].{attr}"

    view = _people(tmp_path, pins={key: value})

    assert _person_blockers(view) == [(key, _blocker_text(f"person's {word}", phrase))]
    assert getattr(view.sections.credits.value[0], attr) is None
    assert f"{attr}=" not in _person_tags(view)[0]
    assert view.sections.credits.value[0].name == ANA


@pytest.mark.parametrize(
    "value",
    ["Wizard", "guest" * 200, "host\nguest"],
    ids=["unknown-role", "over-long", "newline"],
)
@pytest.mark.parametrize("listed", [None, "producer"], ids=["unlisted", "roster-producer"])
def test_a_stored_episode_person_role_the_rule_refuses_falls_back_to_the_roster_then_guest(
    tmp_path: Path, value: str, listed: str | None
) -> None:
    key = f"item.person[{ANA}].role"
    roster = (Person(ANA, role=listed),) if listed else ()

    view = _people(tmp_path, pins={key: value}, roster=roster)

    found = _person_blockers(view)
    assert [k for k, _ in found] == [key]
    assert found[0][1].startswith("The stored person's role is not valid: ")
    assert found[0][1].endswith("Set it again or unset it.")
    assert view.sections.credits.value[0].role == (listed or "guest")
    assert f'role="{listed or "guest"}"' in _person_tags(view)[0]
    for text in _shown_everywhere(view):
        assert "Wizard" not in text


def test_a_stored_episode_person_group_over_the_limit_is_a_blocker_and_is_dropped(
    tmp_path: Path,
) -> None:
    key = f"item.person[{ANA}].group"

    view = _people(tmp_path, pins={key: "x" * 200})

    assert _person_blockers(view) == [
        (key, "The stored person's group is too long. Set it again or unset it.")
    ]
    assert view.sections.credits.value[0].group is None
    assert "group=" not in _person_tags(view)[0]


def test_a_refused_episode_img_over_a_valid_roster_img_shows_the_roster_img(
    tmp_path: Path,
) -> None:
    key = f"item.person[{ANA}].img"
    listed = "https://roster.example.test/ana.png"

    view = _people(
        tmp_path, pins={key: "ftp://x.example.test/a.png"}, roster=(Person(ANA, img=listed),)
    )

    assert [k for k, _ in _person_blockers(view)] == [key]
    assert view.sections.credits.value[0].img == listed
    assert f'img="{listed}"' in _person_tags(view)[0]


@pytest.mark.parametrize(
    ("attr", "value"),
    [("img", 5), ("role", "a\ud800b"), ("group", ["x"]), ("href", "https://h.example/\ud800")],
    ids=["int-img", "surrogate-role", "list-group", "surrogate-href"],
)
def test_a_stored_person_pin_of_the_wrong_kind_is_an_unusable_blocker_that_never_raises(
    tmp_path: Path, attr: str, value: object
) -> None:
    key = f"item.person[{ANA}].{attr}"

    view = _people(tmp_path, pins={key: value})

    assert _person_blockers(view) == [
        (
            key,
            f"The stored person's {'picture' if attr == 'img' else 'link' if attr == 'href' else attr} "
            "is not the kind of value this setting takes. Set it again or unset it.",
        )
    ]
    for text in _shown_everywhere(view):
        assert "ud800" not in text and "&#x27;x" not in text
    assert f'{attr}="5"' not in _person_tags(view)[0]


def test_a_pin_for_someone_who_is_not_a_speaker_is_ignored_and_blocks_nothing(
    tmp_path: Path,
) -> None:
    pins = {"item.person[Mx Absent].img": "ftp://x", "item.person[Mx Absent].role": "Wizard"}

    view = _people(tmp_path, pins=pins)

    assert _person_blockers(view) == []
    assert all("Absent" not in text for text in _shown_everywhere(view))


def test_a_roster_entry_the_rules_refuse_is_a_blocker_per_attribute_and_falls_back_to_the_default(
    tmp_path: Path,
) -> None:
    bad = Person(
        ANA,
        role="Wizard",
        group="x" * 200,
        img="ftp://x.example.test/a.png",
        href="mailto:a@b.example",
    )
    other = Person("Bo Chen", role="Wizard")

    view = _people(tmp_path, roster=(bad, other))

    blockers = dict(_person_blockers(view))
    assert set(blockers) == {
        f"channel.person[{ANA}].role",
        f"channel.person[{ANA}].group",
        f"channel.person[{ANA}].img",
        f"channel.person[{ANA}].href",
        "channel.person[Bo Chen].role",
    }
    assert blockers[f"channel.person[{ANA}].group"] == (
        "The stored host's group is too long. Set it again or unset it."
    )
    assert blockers[f"channel.person[{ANA}].img"].startswith(
        "The stored host's picture is not valid: "
    )
    assert blockers[f"channel.person[{ANA}].href"].startswith(
        "The stored host's link is not valid: "
    )
    assert blockers[f"channel.person[{ANA}].role"].startswith(
        "The stored host's role is not valid: "
    )
    credit = view.sections.credits.value[0]
    assert (credit.role, credit.group, credit.img, credit.href) == ("host", None, None, None)
    assert view.channel["channel.roster"].value == [f"{ANA} (host)", "Bo Chen (host)"]
    assert _person_tags(view) == [f'<podcast:person role="host">{ANA}</podcast:person>']
    for text in _shown_everywhere(view):
        assert "Wizard" not in text


@pytest.mark.parametrize(
    "person",
    [
        Person(ANA, img="https://h.example/a\ud800b.png"),
        Person(ANA, img="\ud800"),
        Person(ANA, href="\ud800"),
        Person(ANA, role="\ud800"),
        Person(ANA, group="\ud800"),
    ],
    ids=["img-valid-after-cleaning", "img-empty", "href-empty", "role-empty", "group-empty"],
)
def test_a_roster_value_cleaned_first_is_checked_and_an_empty_one_is_unset(
    tmp_path: Path, person: Person
) -> None:
    view = _people(tmp_path, roster=(person,))

    assert _person_blockers(view) == []
    _shown_everywhere(view)


def test_a_roster_value_that_is_invalid_only_after_cleaning_is_refused(tmp_path: Path) -> None:
    view = _people(tmp_path, roster=(Person(ANA, role="gu\ud800est!"),))

    assert [k for k, _ in _person_blockers(view)] == [f"channel.person[{ANA}].role"]


MEDIA_PIN_REFUSED = {
    "http": "http://cdn.example.test/r/{file}",
    "ftp": "ftp://cdn.example.test/r/{file}",
    "no-slot": "https://cdn.example.test/r/",
    "over-2000": "https://cdn.example.test/" + "a" * 2100 + "/{file}",
    "newline": "https://cdn.example.test/r\n/{file}",
    "relative": "/r/{file}",
    "javascript": "javascript:alert(1)//{file}",
    "non-ascii-host": "https://café.example.test/{file}",
}


def _hosted_world(tmp_path: Path, **kwargs: Any):
    project = make_project(tmp_path)
    with_transcript(project)
    world = inputs(
        project,
        show=complete_show(**kwargs),
        files=ExportFiles(audio=mp3(), transcripts=(ExportFile("nobody_asked_the_river.vtt", 5),)),
    )
    return world


@pytest.mark.parametrize("value", list(MEDIA_PIN_REFUSED.values()), ids=list(MEDIA_PIN_REFUSED))
def test_a_stored_channel_media_url_pin_the_rule_refuses_is_missing_and_hosts_nothing(
    tmp_path: Path, value: str
) -> None:
    from podcast_mcp.feed.resolve import _resolve_rows

    base = complete_show()
    pinned = _hosted_world(
        tmp_path, pins={**base.pins, "channel.mediaUrl": pin(value)}, media_url=None
    )
    res, _ = _resolve_rows(pinned, {})

    assert res.facts["channel.mediaUrl"].why == "The show's hosting address cannot be used."
    for key in ("item.enclosure.url", "channel.feedUrl", "channel.podcastGuid"):
        assert not isinstance(res.facts[key], Found), key
    view = resolve(pinned, {})
    xml, item_xml = render(view), render(view, item_only=True)
    for text in (xml, item_xml):
        assert "<enclosure url=" not in text and "podcast:guid" not in text
        assert "podcast:chapters" not in text and "podcast:transcript" not in text
        assert "atom:link" not in text
    assert (
        "cdn.example.test" not in notes_html(view) and "transcript" not in notes_html(view).lower()
    )
    ours = [f for f in view.findings if f.message.startswith("The stored hosting address")]
    assert len(ours) == 1 and ours[0].key == "channel.mediaUrl"

    stored = resolve(_hosted_world(tmp_path, media_url=value), {})
    assert [(f.key, f.severity, f.message) for f in view.findings] == [
        (f.key, f.severity, f.message) for f in stored.findings
    ]


def test_a_refused_media_url_pin_never_falls_back_to_the_valid_stored_address(
    tmp_path: Path,
) -> None:
    from podcast_mcp.feed.resolve import _resolve_rows

    base = complete_show()
    pins = {**base.pins, "channel.mediaUrl": pin("http://cdn.example.test/r/{file}")}

    res, _ = _resolve_rows(_hosted_world(tmp_path, pins=pins), {})

    assert res.facts["channel.mediaUrl"].why == "The show's hosting address cannot be used."
    assert not isinstance(res.facts["item.enclosure.url"], Found)


def test_a_valid_media_url_pin_beats_a_bad_stored_address_and_hosts_the_artwork(
    tmp_path: Path,
) -> None:
    base = complete_show()
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")
    pins = {
        **base.pins,
        "channel.mediaUrl": pin("https://pinned.example.test/r/{file}"),
        "channel.image": pin(str(cover)),
    }
    world = _hosted_world(tmp_path, pins=pins, media_url="http://bad.example.test/{file}")
    world = replace(world, show_art=ExportFile("cover.png", 3))

    view = resolve(world, {})

    assert [f for f in view.findings if "hosting address" in f.message] == []
    xml = render(view)
    assert "https://pinned.example.test/r/nobody_asked_the_river.mp3" in xml
    assert "https://pinned.example.test/r/Nobody_asked_the_river.cover.png" in xml
    assert "bad.example.test" not in xml


CANARY_WORLDS = {
    "episode-img": (
        dict(pins={f"item.person[{ANA}].img": f"ftp://{SECRET}.example.test/a"}),
        f"item.person[{ANA}].img",
    ),
    "episode-href": (
        dict(pins={f"item.person[{ANA}].href": f"https://{SECRET}.example.test/a b"}),
        f"item.person[{ANA}].href",
    ),
    "episode-role": (dict(pins={f"item.person[{ANA}].role": SECRET}), f"item.person[{ANA}].role"),
    "episode-group": (
        dict(pins={f"item.person[{ANA}].group": SECRET * 20}),
        f"item.person[{ANA}].group",
    ),
    "roster-img": (
        dict(roster=(Person(ANA, img=f"ftp://{SECRET}.example.test/a"),)),
        f"channel.person[{ANA}].img",
    ),
    "roster-href": (
        dict(roster=(Person(ANA, href=f"mailto:{SECRET}@x.example"),)),
        f"channel.person[{ANA}].href",
    ),
    "roster-role": (dict(roster=(Person(ANA, role=SECRET),)), f"channel.person[{ANA}].role"),
    "media-pin": (
        dict(show_pins={"channel.mediaUrl": f"http://cdn.example.test/{SECRET}/{{file}}"}),
        "channel.mediaUrl",
    ),
}


@pytest.mark.parametrize("world", list(CANARY_WORLDS))
def test_a_refused_stored_person_or_hosting_value_never_reaches_any_surface_or_message(
    tmp_path: Path, world: str
) -> None:
    kwargs, expected_key = dict(CANARY_WORLDS[world][0]), CANARY_WORLDS[world][1]
    if "show_pins" in kwargs:
        kwargs["media_url"] = None
    view = _people(tmp_path, **kwargs)

    assert [f.key for f in view.findings if f.severity == "blocker" and f.key == expected_key] == [
        expected_key
    ]
    for text in _shown_everywhere(view):
        assert SECRET not in text
    assert all(SECRET not in f.message and SECRET not in (f.key or "") for f in view.findings)


FINDING_SHAPE = re.compile(
    r"The stored (?:person|host)'s (?:picture|link|role|group) "
    r"(?:is too long|is not valid: (?P<rule>.+)|is not the kind of value this setting takes)\. "
    r"Set it again or unset it\."
)


def test_every_new_person_and_hosting_finding_uses_a_static_allow_listed_rule(
    tmp_path: Path,
) -> None:
    from podcast_mcp.feed.urls import check_media_template

    bad = Person(ANA, role="Wizard", group="x" * 200, img="ftp://x", href="mailto:a@b.example")
    view = _people(
        tmp_path,
        roster=(bad,),
        pins={f"item.person[{ANA}].img": "http://x", f"item.person[{ANA}].role": 3},
    )
    messages = [m for _, m in _person_blockers(view)]
    assert len(messages) == 6
    for message in messages:
        match = FINDING_SHAPE.fullmatch(message)
        assert match, message
        if match["rule"] is not None:
            assert is_static_rule_message(match["rule"].removesuffix("."))
    from podcast_mcp.feed.fields import _PERSON_VALUES

    for attr in ("role", "img", "href"):
        with pytest.raises(ValidationError) as raised:
            _PERSON_VALUES[attr].validate_python("ftp://x" if attr != "role" else "Wizard")
        assert is_static_rule_message(
            str(raised.value.errors()[0]["msg"]).removeprefix("Value error, ")
        )
    for bad_template in ("https://x.example.test/", "http://x.example.test/{file}"):
        with pytest.raises(ValueError) as template:
            check_media_template(bad_template)
        assert is_static_rule_message(str(template.value))


def test_a_set_of_a_refused_person_attribute_still_answers_feed_value_invalid(
    tmp_path: Path,
) -> None:
    world, _ = _people_world(tmp_path)

    for attr, value, sentence in [
        ("img", "ftp://x.example.test/a.png", f"A person's picture {HTTPS_RULE_TEXT}."),
        ("href", "mailto:a@b.example", f"A person's link {HTTPS_RULE_TEXT}."),
    ]:
        with pytest.raises(CodedValueError, match="person's") as raised:
            edited_pins(world, {}, _set(f"item.person[{ANA}].{attr}", value), "person")
        assert raised.value.code == "feed_value_invalid" and str(raised.value) == sentence
    with pytest.raises(CodedValueError) as role:
        edited_pins(world, {}, _set(f"item.person[{ANA}].role", "Wizard"), "person")
    assert role.value.code == "feed_value_invalid"
    assert str(role.value).startswith("A person's role must be a Podcast Taxonomy role: ")
    with pytest.raises(CodedValueError) as template:
        checked_value(_set("channel.mediaUrl", "http://cdn.example.test/{file}"))
    assert template.value.code == "feed_value_invalid"


def test_a_valid_set_succeeds_beside_a_bad_roster_value_and_an_unset_clears_the_blocker(
    tmp_path: Path,
) -> None:
    world, _ = _people_world(tmp_path, roster=(Person(ANA, href="mailto:a@b.example"),))
    key = f"item.person[{ANA}].img"

    pins = edited_pins(world, {}, _set(key, "https://x.example.test/a.png"), "person")
    assert pins[key].value == "https://x.example.test/a.png"

    bad = {f"item.person[{ANA}].href": pin("ftp://x")}
    assert sorted(k for k, _ in _person_blockers(resolve(world, bad))) == [
        f"channel.person[{ANA}].href",
        f"item.person[{ANA}].href",
    ]
    cleared = cleared_pins(world, bad, f"item.person[{ANA}].href")
    assert [k for k, _ in _person_blockers(resolve(world, cleared))] == [
        f"channel.person[{ANA}].href"
    ]


def test_valid_stored_person_values_and_a_2000_character_picture_render_as_before(
    tmp_path: Path,
) -> None:
    edge = "https://x.example.test/" + "a" * (2000 - len("https://x.example.test/"))
    assert len(edge) == 2000
    pins = {
        f"item.person[{ANA}].role": "co-host",
        f"item.person[{ANA}].group": "crew",
        f"item.person[{ANA}].img": edge,
        f"item.person[{ANA}].href": "https://x.example.test/ana",
    }

    view = _people(
        tmp_path, pins=pins, roster=(Person(ANA, role="host", href="https://r.example.test/a"),)
    )

    assert _person_blockers(view) == []
    assert [f.key for f in view.findings if f.key and "person" in f.key] == []
    assert _person_tags(view) == [
        f'<podcast:person role="co-host" group="crew" img="{edge}" href="https://x.example.test/ana">{ANA}</podcast:person>'
    ]


UNADDRESSABLE_NAMES = {
    "bracket": "Ana]B",
    "over-128": "A" * 130,
    "padded": " Ana Reyes ",
    "nul": "Ana\x00Reyes",
}


@pytest.mark.parametrize("name", list(UNADDRESSABLE_NAMES.values()), ids=list(UNADDRESSABLE_NAMES))
def test_a_roster_entry_the_edit_routes_cannot_address_is_a_warning_not_a_blocker(
    tmp_path: Path, name: str
) -> None:
    view = _people(
        tmp_path, roster=(Person(ANA), Person(name, img=f"ftp://{SECRET}.example.test/a"))
    )

    assert _person_blockers(view) == []
    warned = [f for f in view.findings if f.severity == "warn" and f.key is None]
    assert len(warned) == 1
    assert "show file" in warned[0].message and "by hand" in warned[0].message
    assert SECRET not in warned[0].message and name.strip()[:3] not in warned[0].message
    for text in _shown_everywhere(view):
        assert SECRET not in text


def test_roster_entries_that_differ_only_in_case_are_a_warning_and_never_block(
    tmp_path: Path,
) -> None:
    roster = (Person(ANA, img="https://r.example.test/a.png"), Person(ANA.lower(), img="ftp://x"))

    view = _people(tmp_path, roster=roster)

    assert _person_blockers(view) == []
    assert len([f for f in view.findings if f.severity == "warn" and f.key is None]) == 1


def test_a_refused_attribute_of_an_excluded_speaker_blocks_nothing(tmp_path: Path) -> None:
    pins = {f"item.person[{ANA}].img": "ftp://x", f"item.person[{ANA}].exclude": True}

    view = _people(tmp_path, pins=pins)

    assert _person_blockers(view) == []
    assert view.sections.credits.value == []


@pytest.mark.parametrize(
    ("pinned", "stored"),
    [
        ("\ud800", None),
        (5, None),
        (True, "http://bad.example.test/{file}"),
        ("\ud800", "http://b/{file}"),
    ],
    ids=["surrogate", "int", "bool-over-bad-address", "surrogate-over-bad-address"],
)
def test_an_unusable_hosting_pin_is_one_blocker_on_its_key(
    tmp_path: Path, pinned: object, stored: str | None
) -> None:
    view = _people(tmp_path, show_pins={"channel.mediaUrl": pinned}, media_url=stored)

    assert len(_blockers(view, "channel.mediaUrl")) == 1
    assert "not the kind of value" in _blockers(view, "channel.mediaUrl")[0].message


@pytest.mark.parametrize("pinned", [7, ["x"], True], ids=["int", "list", "bool"])
def test_an_unusable_hosting_pin_never_falls_back_to_the_stored_address(
    tmp_path: Path, pinned: object
) -> None:
    from podcast_mcp.feed.resolve import _resolve_rows

    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")
    base = complete_show()
    pins = {
        **base.pins,
        "channel.mediaUrl": pin(pinned),
        "channel.image": pin(str(cover)),
    }
    world = _hosted_world(tmp_path, pins=pins, media_url="https://stored-host.example.test/{file}")
    world = replace(world, show_art=ExportFile("cover.png", 3))

    res, _ = _resolve_rows(world, {})
    view = resolve(world, {})

    assert res.facts["channel.mediaUrl"].why == "The show's hosting address cannot be used."
    for key in ("item.enclosure.url", "channel.feedUrl", "channel.podcastGuid", "channel.image"):
        assert not isinstance(res.facts[key], Found), key
    assert len(_blockers(view, "channel.mediaUrl")) == 1
    for text in _shown_everywhere(view):
        assert "stored-host" not in text


def test_a_refused_host_list_value_of_an_excluded_speaker_is_withheld_without_a_finding(
    tmp_path: Path,
) -> None:
    roster = (
        Person(ANA, role=SECRET, img=f"ftp://{SECRET}.example.test/a"),
        Person("Bo Chen", role="Wizard"),
    )

    view = _people(tmp_path, roster=roster, pins={f"item.person[{ANA}].exclude": True})

    assert [k for k, _ in _person_blockers(view)] == ["channel.person[Bo Chen].role"]
    assert view.channel["channel.roster"].value == [f"{ANA} (host)", "Bo Chen (host)"]
    for text in _shown_everywhere(view):
        assert SECRET not in text
    assert all(SECRET not in f.message for f in view.findings)


def test_roster_twins_are_counted_on_the_cleaned_name_like_the_key(tmp_path: Path) -> None:
    roster = (Person("Zed\x01", role="Wizard"), Person("Zed"))

    view = _people(tmp_path, roster=roster)

    assert _person_blockers(view) == []
    assert len([f for f in view.findings if f.severity == "warn" and f.key is None]) == 1


@pytest.mark.parametrize("name", ["", "   ", "\x01 "], ids=["empty", "spaces", "control-and-space"])
def test_a_host_list_entry_with_a_blank_name_is_ignored_and_never_listed(
    tmp_path: Path, name: str
) -> None:
    view = _people(tmp_path, roster=(Person(ANA), Person(name, role="Wizard", img="ftp://x")))

    assert _person_blockers(view) == []
    assert [f for f in view.findings if f.severity == "warn" and f.key is None] == []
    assert view.channel["channel.roster"].value == [f"{ANA} (host)"]


def test_a_host_list_name_with_a_character_the_feed_can_carry_still_gets_a_blocker(
    tmp_path: Path,
) -> None:
    view = _people(tmp_path, roster=(Person(ANA), Person("Ana\tB", img="ftp://x")))

    assert [k for k, _ in _person_blockers(view)] == ["channel.person[Ana\tB].img"]
    assert [f for f in view.findings if f.severity == "warn" and f.key is None] == []
