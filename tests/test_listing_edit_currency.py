"""Filling in the podcast listing after an export doesn't ask for another export."""

from __future__ import annotations

from typing import Any

import pytest

from late_view import Show


@pytest.mark.parametrize(
    ("command", "payload", "edits"),
    [
        ("SetFeedField", {"key": "item.intro", "value": "We talk about rivers."}, False),
        ("SetFeedField", {"key": "item.episode", "value": 4}, False),
        ("ReorderTrack", {"track_id": "guest", "index": 0}, False),
        ("SetFeedField", {"key": "item.title", "value": "Rivers"}, True),
        ("SetTrackFader", {"track_id": "guest", "fader_db": -3.0}, True),
    ],
)
def test_only_what_the_audio_holds_counts_as_an_edit(
    minimal_project, command: str, payload: dict[str, Any], edits: bool
) -> None:
    show = Show(minimal_project)

    def heads() -> tuple[str | None, str | None]:
        history = show.sync.ws.project.history
        return history.head_id(), history.edit_head_id()

    head, edit_head = heads()
    show.send(command, payload)
    assert heads()[0] != head
    assert (heads()[1] != edit_head) is edits
    if command == "SetFeedField" and not edits:
        show.send("ClearFeedField", {"key": payload["key"]})
        assert heads()[1] == edit_head
