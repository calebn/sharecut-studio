"""An approval never loses what the person wrote or added after the suggestion was made."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from actors import HOST_PERSON
from late_view import Show
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import map_pending_edits_to_timeline
from test_held_times import _approve, _submit, _suggest

pytestmark = pytest.mark.agent_review_required


@pytest.fixture
def show(minimal_project) -> Show:
    return Show(minimal_project)


def _add_clip(show: Show) -> dict[str, Any]:
    payload = {"start": 10, "end": 30, "track_id": "host", "title_suggestion": "Teaser"}
    _submit(show, "AddSocialClip", payload, HOST_PERSON)
    (clip,) = show.sync.ws.project.social_clip_candidates
    return {"id": clip.id}


def _clip_title(show: Show) -> object:
    clips = show.sync.ws.project.social_clip_candidates
    return clips[0].title_suggestion if clips else None


def _notes(show: Show) -> object:
    pin = show.sync.ws.project.feed.pins.get("item.notes")
    return pin and pin.value


def _label(show: Show) -> object:
    return next(t.label for t in show.sync.ws.project.tracks if t.id == "host")


CASES: list[Any] = [
    pytest.param("SetFeedField", {"key": "item.notes", "value": "Theirs"}, _notes, id="notes"),
    pytest.param("ClearFeedField", {"key": "item.notes"}, _notes, id="clear notes"),
    pytest.param("SetTrackMeta", {"track_id": "host", "label": "Theirs"}, _label, id="track name"),
    pytest.param("UpdateSocialClipDetails", {"title": "Theirs"}, _clip_title, id="clip title"),
    pytest.param("DeleteSocialClip", {}, _clip_title, id="clip"),
    pytest.param(
        "RenameProject", {"name": "Theirs"}, lambda s: s.sync.ws.project.meta.name, id="name"
    ),
]
WRITES: dict[str, tuple[str, dict[str, Any]]] = {
    "ClearFeedField": ("SetFeedField", {"key": "item.notes", "value": "Mine"}),
    "DeleteSocialClip": ("UpdateSocialClipDetails", {"title": "Mine"}),
    "RenameProject": ("RenameProject", {"name": "Mine"}),
    "SetFeedField": ("SetFeedField", {"key": "item.notes", "value": "Mine"}),
    "SetTrackMeta": ("SetTrackMeta", {"track_id": "host", "label": "Mine"}),
    "UpdateSocialClipDetails": ("UpdateSocialClipDetails", {"title": "Mine"}),
}


@pytest.mark.parametrize(("kind", "payload", "read"), CASES)
def test_what_was_written_since_stays(
    show, kind: str, payload: dict[str, Any], read: Callable[[Show], object]
) -> None:
    clip = _add_clip(show) if "SocialClip" in kind else {}
    if kind == "ClearFeedField":
        _submit(show, *WRITES[kind], HOST_PERSON)
    item = _suggest(show, kind, **clip, **payload)
    mine, text = WRITES[kind]
    text = {name: "Mine, again" if value == "Mine" else value for name, value in text.items()}
    _submit(show, mine, {**clip, **text}, HOST_PERSON)

    assert _approve(show, item) == {item: "held_times_changed"}
    assert read(show) == "Mine, again"


@pytest.mark.parametrize(("kind", "payload", "read"), CASES)
def test_an_edit_elsewhere_does_not_hold_it_back(
    show, kind: str, payload: dict[str, Any], read: Callable[[Show], object]
) -> None:
    clip = _add_clip(show) if "SocialClip" in kind else {}
    if kind == "ClearFeedField":
        _submit(show, *WRITES[kind], HOST_PERSON)
    item = _suggest(show, kind, **clip, **payload)
    show.cut(2, 4)

    assert _approve(show, item) == {}
    assert read(show) == ("Theirs" if set(payload) - {"key"} else None)


@pytest.mark.parametrize(
    ("kind", "target", "field", "read"),
    [
        ("SetFeedField", {"key": "item.notes"}, "value", _notes),
        ("RenameProject", {}, "name", lambda show: show.sync.ws.project.meta.name),
        ("SetTrackMeta", {"track_id": "host"}, "label", _label),
    ],
)
def test_the_next_text_of_an_assistant_replaces_its_last_one(
    show, kind: str, target: dict[str, Any], field: str, read: Callable[[Show], object]
) -> None:
    first = _suggest(show, kind, **target, **{field: "Draft"})
    second = _suggest(show, kind, **target, **{field: "Better"})
    third = _suggest(show, kind, **target, **{field: "Late"})
    assert _approve(show, first, second) == {}
    assert read(show) == "Better"

    _submit(show, kind, {**target, field: "Mine"}, HOST_PERSON)
    assert _approve(show, third) == {third: "held_times_changed"}
    assert read(show) == "Mine"


def test_a_clip_that_was_named_since_is_not_rejected(show) -> None:
    clip = _add_clip(show)
    item = _suggest(show, "RejectSocialClips", ids=[clip["id"]])
    _submit(show, "UpdateSocialClipDetails", {**clip, "title": "Mine"}, HOST_PERSON)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _clip_title(show) == "Mine"


def test_an_assistants_change_next_to_it_does_not_give_it_away(show) -> None:
    old = _suggest(show, "SetTrackMeta", track_id="host", label="Theirs", speaker="Theirs")
    speaker = _suggest(show, "SetTrackMeta", track_id="host", speaker="Ana")
    _submit(show, "SetTrackMeta", {"track_id": "host", "label": "Mine"}, HOST_PERSON)
    assert _approve(show, speaker) == {}

    assert _approve(show, old) == {old: "held_times_changed"}
    assert _label(show) == "Mine"


def test_a_clip_that_the_person_named_is_kept_next_to_one_that_an_assistant_named(show) -> None:
    _add_clip(show)
    payload = {"start": 40, "end": 60, "track_id": "host", "title_suggestion": "Second"}
    _submit(show, "AddSocialClip", payload, HOST_PERSON)
    ids = [clip.id for clip in show.sync.ws.project.social_clip_candidates]
    reject = _suggest(show, "RejectSocialClips", ids=ids)
    rename = _suggest(show, "UpdateSocialClipDetails", id=ids[1], title="Theirs")
    _submit(show, "UpdateSocialClipDetails", {"id": ids[0], "title": "Mine"}, HOST_PERSON)
    assert _approve(show, rename) == {}

    assert _approve(show, reject) == {reject: "held_times_changed"}
    titles = {c.title_suggestion for c in show.sync.ws.project.social_clip_candidates}
    assert titles == {"Mine", "Theirs"}


def test_an_answer_of_no_is_as_safe_as_a_text(show) -> None:
    item = _suggest(show, "SetFeedField", key="item.explicit", value=True)
    _submit(show, "SetFeedField", {"key": "item.explicit", "value": False}, HOST_PERSON)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert show.sync.ws.project.feed.pins["item.explicit"].value is False


def test_a_guests_text_is_as_safe(show) -> None:
    item = _suggest(show, "SetFeedField", key="item.notes", value="Theirs")
    _submit(show, "SetFeedField", {"key": "item.notes", "value": "Ana", "by": "guest"}, HOST_PERSON)
    assert _approve(show, item) == {item: "held_times_changed"}


@pytest.mark.parametrize("path", [None, "raw/old.wav"], ids=["empty", "with a file"])
def test_a_track_with_audio_put_on_it_since_is_not_removed(show, path: str | None) -> None:
    ws = show.sync.ws
    _submit(show, "AddTrack", {"label": "Extra", "role": "music"}, HOST_PERSON)
    extra = next(t.id for t in ws.project.tracks if t.label == "Extra")

    def put(new: str) -> None:
        def change(project: EpisodeProject) -> None:
            track = next(t for t in project.tracks if t.id == extra)
            track.media = MediaAsset(path=new, duration_sec=5)
            clip = Clip(id="mine", track_id=extra, source_start=0, source_end=5, timeline_start=0)
            project.clips = [c for c in project.clips if c.id != "mine"] + [clip]

        with write_grant(WriteGrantKind.DISPATCHER):
            ws.mutate("before put audio", "after put audio", change)

    if path is not None:
        put(path)
    item = _suggest(show, "RemoveTrack", track_id=extra)
    put("raw/new.wav")
    assert _approve(show, item) == {item: "held_times_changed"}
    assert any(c.id == "mine" for c in ws.project.clips)


@pytest.mark.parametrize(
    ("kind", "payload", "count"),
    [
        ("SetFeedField", {"key": "item.notes", "value": "Mine"}, 1),
        ("SplitAtTime", {"at_time": 12, "track_id": "host"}, 1),
        ("AddChapter", {"time": 20, "title": "Rivers"}, 1),
        ("ReorderTrack", {"track_id": "host", "index": 1}, 1),
        ("SetTrackMeta", {"track_id": "host", "label": "Commentary"}, 1),
        ("AddComment", {"body": "Nice", "timeline_start": 5, "author": "Mine"}, 0),
    ],
)
def test_the_card_counts_every_edit_and_no_note(show, kind, payload, count) -> None:
    _suggest(show, "RenameProject", name="Theirs")
    _submit(show, kind, payload, HOST_PERSON)
    project = show.sync.ws.project
    (row,) = map_pending_edits_to_timeline(project, project.edit_decisions)
    assert row["changes_since"] == count


def test_fades_for_clips_that_were_split_since_stay_pending(show) -> None:
    clip = next(c.id for c in show.sync.ws.project.clips if c.track_id == "host")
    item = _suggest(show, "ApplyFadeRecommendationList", recommendations=[{"clip_id": clip}])
    at = next(c for c in show.sync.ws.project.clips if c.id == clip).timeline_start + 2
    show.send("SplitAtTime", {"at_time": at, "track_ids": ["host"]})
    assert clip not in {c.id for c in show.sync.ws.project.clips}

    assert _approve(show, item) == {item: "clip_not_found"}
