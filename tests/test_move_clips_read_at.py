"""Clips dragged in a view that an edit has changed by the time the move arrives."""

from __future__ import annotations

from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, Swapped, starts_after
from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService


class _Show:
    """Host: d 0-30, c 60-65, e 100-105. Guest: g 0-30."""

    def __init__(self, root) -> None:
        self._sent = 0
        with write_grant(WriteGrantKind.DISPATCHER):
            ws = ProjectWorkspace.open(root)
            ws.project.timeline.tracks = [
                Track(
                    id=name,
                    label=name,
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path=f"raw/{name}.wav", duration_sec=400.0),
                )
                for name in ("host", "guest")
            ]
            ws.project.timeline.tracks.append(
                Track(id="music", label="music", role=TrackRole.MUSIC)
            )
            ws.project.timeline.clips = [
                Clip(
                    id=name,
                    track_id=track,
                    source_start=start,
                    source_end=start + long,
                    timeline_start=start,
                )
                for name, track, start, long in (
                    ("d", "host", 0.0, 30.0),
                    ("c", "host", 60.0, 5.0),
                    ("e", "host", 100.0, 5.0),
                    ("g", "guest", 0.0, 30.0),
                )
            ]
            ws.save()
        self.sync = DocumentSyncService(ws)
        self.send("SetTrackFader", {"track_id": "guest", "fader_db": -1.0})
        self.seen = self.sync.ws.project.history.head_id()

    def send(self, kind: str, payload: dict[str, Any]) -> None:
        self._sent += 1
        reply = self.sync.submit(
            DocumentCommand(
                type=kind,
                payload=payload,
                client_id="one-window",
                client_seq=self._sent,
                role="viewer",
            ),
            actor=HOST_PERSON,
        )
        assert reply["ok"], reply

    def cut(self, start: float, end: float) -> None:
        self.send(
            "CutRange",
            {
                "start": start,
                "end": end,
                "mode": "ripple",
                "track_ids": ["host", "guest"],
                "use_inaudible_opt": False,
                "override_audio_checks": True,
            },
        )

    def move(self, head: str | None = "seen", track: str = "host", **starts: float) -> list[float]:
        self.send(
            "MoveClips",
            {
                "clips": [
                    {"clip_id": name, "timeline_start": at, "track_id": track}
                    for name, at in starts.items()
                ],
                "times_head_id": self.seen if head == "seen" else head,
            },
        )
        return [self.start(name) for name in starts]

    def start(self, name: str) -> float:
        return next(c.timeline_start for c in self.sync.ws.project.clips if c.id == name)


@pytest.fixture
def show(minimal_project) -> _Show:
    return _Show(minimal_project)


@pytest.mark.parametrize(
    ("cut", "asked", "lands"),
    [
        pytest.param((40, 50), 60.2, 50.2, id="nudge-after-the-cut"),
        pytest.param((10, 12), 30, 28, id="onto-the-end-of-the-clip-that-was-cut"),
        pytest.param((40, 45), 30, 30, id="dropped-before-the-cut"),
        pytest.param((28, 33), 30, 28, id="dropped-where-the-cut-was"),
        pytest.param((70, 80), 95, 85, id="dropped-past-a-cut-behind-it"),
    ],
)
def test_a_drop_goes_along_with_a_cut_made_since(show, cut, asked, lands) -> None:
    show.cut(*cut)
    assert show.move(c=asked) == pytest.approx([lands])


def test_each_clip_of_a_group_goes_with_what_is_around_it(show) -> None:
    show.cut(70, 80)
    assert show.move(c=61, e=101) == pytest.approx([61, 91])


def test_a_group_dropped_where_the_cut_was_keeps_its_spacing(show) -> None:
    show.cut(35, 55)
    assert show.move(c=40, e=40.3) == pytest.approx([35, 35.3])


def test_a_group_dropped_across_the_cut_starts_at_it(show) -> None:
    show.cut(35, 55)
    assert show.move(c=40, e=80) == pytest.approx([35, 60])


def test_music_stays_where_it_was_put_like_all_music_does_in_a_cut(show) -> None:
    show.cut(40, 50)
    assert show.move(track="music", c=60.2) == pytest.approx([60.2])


def test_a_clip_that_someone_moved_by_hand_does_not_move_twice(show) -> None:
    show.move(head=None, c=95)
    assert show.move(c=95) == pytest.approx([95])


def test_a_neighbour_moved_by_hand_does_not_pull_the_drop(show) -> None:
    show.move(head=None, d=5)
    assert show.move(c=30) == pytest.approx([30])


def test_an_undone_cut_does_not_count(show) -> None:
    show.cut(40, 50)
    show.send("UndoHistory", {"expected_head_id": show.sync.ws.project.history.head_id()})
    assert show.move(c=60.2) == pytest.approx([60.2])


@pytest.mark.parametrize("head", [None, "no-such-step"])
def test_a_start_with_no_known_step_is_taken_as_it_is(show, head) -> None:
    show.cut(40, 50)
    assert show.move(head=head, c=60.2) == pytest.approx([60.2])


@pytest.mark.parametrize(
    ("move", "starts", "lands"),
    [
        (Opened(10, 5), [9, 10, 20], [9, 15, 25]),
        (Opened(10, -4), [5, 7, 7.5, 20], [5, 6, 6.5, 16]),
        (Swapped(10, 20, 4), [10, 15, 30], [10, 10, 24]),
        (CutOut(((35, 55),)), [36, 54, 60], [35, 40, 40]),
        (Moved(10, 20, 30), [5, 12, 25, 45], [5, 32, 15, 45]),
        (CutOut(((1, 9), (20, 30))), [2, 10, 25, 40], [1, 2, 12, 22]),
    ],
    ids=["gap-opened", "gap-closed", "replaced", "across-a-cut", "moved", "two-cuts"],
)
def test_starts_go_along_with_every_kind_of_move(move, starts, lands) -> None:
    assert starts_after(starts, [move]) == pytest.approx(lands)
