"""A cut over audio that already lost a part takes what is left, and undo brings that back."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.transcript_cuts import cut_words
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.util.coded_error import CodedError
from source_review_helpers import _cut, _exact_optimizer, _project

WORDS = ["a", "b", "c", "d", "e", "f"]


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ProjectWorkspace]:
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_cuts.optimize_source_cut_range", _exact_optimizer
    )
    project = _project(tmp_path)
    words = [TranscriptWord(text=w, start=i, end=i + 0.9) for i, w in enumerate(WORDS)]
    project.transcripts = [Transcript(track_id="host", words=words)]
    with write_grant(WriteGrantKind.DISPATCHER):
        yield ProjectWorkspace.open(save_project(project))


def _layout(ws: ProjectWorkspace) -> list[tuple[float, float, float]]:
    """Each run of the recording that plays, whatever clips it is split into."""
    ws.reload()
    runs: list[tuple[float, float, float]] = []
    for clip in sorted(ws.project.clips, key=lambda c: c.timeline_start):
        start, end, at = clip.source_start, clip.source_end, clip.timeline_start
        if runs and abs(runs[-1][1] - start) < 1e-6 and abs(runs[-1][2] - (at - start)) < 1e-6:
            start = runs.pop()[0]
        runs.append((round(start, 6), round(end, 6), round(at - clip.source_start, 6)))
    return runs


def _said(ws: ProjectWorkspace) -> str:
    return " ".join(w.text for w in ws.project.transcripts[0].words)


def _by_words(svc: EditService, *, apply_now: bool) -> None:
    svc.cut_words("host", 1, 3, use_inaudible_opt=False, apply_now=apply_now)


def _by_time(svc: EditService, *, apply_now: bool) -> None:
    svc.cut_time_range("host", 1, 4.9, use_inaudible_opt=False, apply_now=apply_now)


def _by_plan(svc: EditService, *, apply_now: bool) -> None:
    entry = {"track_id": "host", "start": 1, "end": 4.9, "applied": apply_now}
    svc.apply_plan([entry], use_inaudible_opt=False, leave_held_pending=apply_now)


@pytest.mark.parametrize("waits", [False, True])
@pytest.mark.parametrize("cut", [_by_words, _by_time, _by_plan])
def test_a_cut_takes_what_an_earlier_cut_left_and_undo_gives_that_back(
    ws: ProjectWorkspace, cut: Callable[..., None], waits: bool
) -> None:
    whole, svc = _layout(ws), EditService(ws)
    svc.cut_words("host", 2, 2, use_inaudible_opt=False, apply_now=True)
    small = _layout(ws)
    assert _said(ws) == "a b d e f"

    cut(svc, apply_now=not waits)
    if waits:
        assert _layout(ws) == small
        assert svc.approve([ws.project.edit_decisions[0].id]) == 1
    # The seconds of the small cut are inside the big one, and so is the pause it left.
    after = _layout(ws)
    assert [clip[:2] for clip in after] == [(0, 1), (4.9, 6)]
    assert _said(ws) == "a f"

    first, second = ws.project.editorial.edit_log
    assert svc.revert_applied([first.id])["status"] == "conflict"
    assert svc.revert_applied([second.id])["status"] == "restored"
    assert _layout(ws) == small
    assert _said(ws) == "a b d e f"
    assert svc.revert_applied([first.id])["status"] == "restored"
    assert _said(ws) == "a b c d e f"
    assert _layout(ws) == whole


def _apart(project: EpisodeProject) -> None:
    project.clips[1].timeline_start += 1


def _apart_by_less_than_the_cut(project: EpisodeProject) -> None:
    project.clips[1].timeline_start += 0.3


def _apart_by_the_pad_of_a_cut_inside_a_cut(project: EpisodeProject) -> None:
    project.clips[1].timeline_start += 0.4
    project.editorial.edit_log += [
        AppliedEditRecord(
            id=f"pad-{start}",
            applied_at="2026-12-30T00:00:00Z",
            operation="cut",
            track_ids=["host"],
            source_start=start,
            source_end=end,
            params={"replace_gap_sec": 0.3},
        )
        for start, end in ((2.3, 2.6), (2.2, 2.7))
    ]


def _reordered(project: EpisodeProject) -> None:
    project.clips[0].timeline_start, project.clips[1].timeline_start = 3.8, 0


def _with_a_line_between(project: EpisodeProject) -> None:
    project.clips[1].timeline_start += 0.2
    line = Clip(id="line", track_id="host", source_start=5.5, source_end=5.7, timeline_start=2.2)
    project.clips.append(line)


def _with_room_tone_between(project: EpisodeProject) -> None:
    project.clips[1].timeline_start += 0.2
    tone = {"source_start": 0, "source_end": 0.2, "timeline_start": 2.2}
    project.clips.append(Clip(id="tone", track_id="host", source_id="room-tone-host", **tone))


@pytest.mark.parametrize(
    "change",
    [
        _apart,
        _apart_by_less_than_the_cut,
        _apart_by_the_pad_of_a_cut_inside_a_cut,
        _reordered,
        _with_a_line_between,
    ],
)
def test_a_cut_over_parts_that_were_moved_is_still_refused(
    ws: ProjectWorkspace, change: Callable[[EpisodeProject], None]
) -> None:
    project = ws.project
    project.clips = [
        Clip(id="early", track_id="host", source_start=0, source_end=2.2, timeline_start=0),
        Clip(id="late", track_id="host", source_start=2.7, source_end=6, timeline_start=2.2),
    ]
    toned = project.model_copy(deep=True)
    _with_room_tone_between(toned)
    row = cut_words(toned, "host", 1, 3, defaults=load_defaults())
    assert row.source_timeline_span is not None
    assert row.source_timeline_span.end == pytest.approx(3.6)
    change(project)
    with pytest.raises(ScopeChangedAtApproval, match="Cut each part by its own words"):
        cut_words(project, "host", 1, 3, defaults=load_defaults())
    assert project.edit_decisions == []


def test_a_range_past_the_end_of_the_recording_is_not_cut_short(ws: ProjectWorkspace) -> None:
    with pytest.raises(CodedError, match="4 to 7 is not in the recording of host") as refused:
        EditService(ws).cut_time_range("host", 4, 7, apply_now=True)
    assert refused.value.code == "range_outside_recording"
    assert ws.project.editorial.edit_log == []


def test_a_cut_that_nobody_asked_for_around_a_hole_stays_held(ws: ProjectWorkspace) -> None:
    svc = EditService(ws)
    svc.cut_words("host", 2, 2, use_inaudible_opt=False, apply_now=True)
    ws.project.edit_decisions = [_cut("generated", 1, 3.9)]
    with pytest.raises(ScopeChangedAtApproval):
        svc.approve(["generated"])
