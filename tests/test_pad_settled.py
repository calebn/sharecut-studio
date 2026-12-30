"""A new cut lays only the pending cuts whose room tone it can change, with the same result."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import pad_binder
from podcast_mcp.edits.pad_binder import bind_pending_pad_picks
from podcast_mcp.edits.pad_settled import SettledCuts
from podcast_mcp.engines import room_tone
from podcast_mcp.engines.room_tone_floor import Sample
from podcast_mcp.models import Clip, EditDecision, EditDecisionType, EpisodeProject
from ripple_restore_helpers import build

DEFAULTS = load_defaults()
LENGTH = 1200.0
CUTS = 40
# Few samples, so that nearby cuts want the same one and the picks depend on each other.
POOLS = {
    "host": [Sample(at, at + 1.5, -60.0, 0.0) for at in (11.0, 311.0, 316.0, 611.0, 911.0)],
    "guest": [Sample(at, at + 1.5, -60.0, 0.0) for at in (22.0, 322.0, 622.0, 922.0)],
}
Change = Callable[[EpisodeProject], None]


def _cut(edit_id: str, track_id: str, start: float, length: float = 0.4) -> EditDecision:
    return EditDecision(
        id=edit_id,
        track_id=track_id,
        type=EditDecisionType.REMOVE,
        start=start,
        end=start + length,
        applied=False,
        review_required=True,
        replace_gap_sec=0.3,
        reason="filler:um",
    )


@pytest.fixture
def bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> EpisodeProject:
    """Forty bound cuts, one every 30 s, on two tracks that were cut once in the middle."""
    monkeypatch.setattr(room_tone, "read_room_tone_pool", lambda _project, tid: POOLS[tid])
    project = build(tmp_path)
    project.transcripts = []
    clips = []
    for track in project.tracks:
        assert track.media is not None
        track.media.duration_sec = LENGTH
        for n, (start, end, at) in enumerate(((0.0, 600.3, 0.0), (605.0, LENGTH, 600.3))):
            clips.append(
                Clip(
                    id=f"{track.id}{n}",
                    track_id=track.id,
                    source_start=start,
                    source_end=end,
                    timeline_start=at,
                )
            )
    project.timeline.clips = clips
    project.edit_decisions = [
        _cut(f"c{n:02d}", ("host", "guest")[n % 2], 5.0 + 30.0 * n) for n in range(CUTS)
    ]
    assert bind_pending_pad_picks(project, defaults=DEFAULTS) == CUTS
    return project


def _add(*cuts: EditDecision) -> Change:
    def change(project: EpisodeProject) -> None:
        project.edit_decisions = [*project.edit_decisions, *cuts]

    return change


def _drop(edit_id: str) -> Change:
    def change(project: EpisodeProject) -> None:
        project.edit_decisions = [e for e in project.edit_decisions if e.id != edit_id]

    return change


def _trim_the_first_clip(project: EpisodeProject) -> None:
    first = project.timeline.clips[0]
    project.timeline.clips = [
        first.model_copy(update={"source_end": 425.1}),
        *project.timeline.clips[1:],
    ]


def _on_what_a_pad_plays(project: EpisodeProject) -> None:
    pad = project.edit_decisions[20].bound_pad
    assert pad is not None
    _add(_cut("new", "host", pad.lanes["host"].start + 0.05, 0.1))(project)


CHANGES: dict[str, Change] = {
    "far from the others": _add(_cut("new", "host", 320.0)),
    "beside another": _add(_cut("new", "host", 305.5)),
    "over another": _add(_cut("new", "guest", 304.9, 0.7)),
    "on another track": _add(_cut("new", "guest", 610.0)),
    "two at once": _add(_cut("new", "guest", 100.0), _cut("newer", "host", 1000.0)),
    "on what a pad plays": _on_what_a_pad_plays,
    "one rejected": _drop("c20"),
    "a clip trimmed": _trim_the_first_clip,
    "nothing": lambda _project: None,
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
def test_a_pass_that_skips_settled_cuts_binds_what_laying_them_all_binds(
    bound: EpisodeProject, monkeypatch: pytest.MonkeyPatch, change: Change
) -> None:
    change(bound)
    whole = bound.model_copy(deep=True)

    changed = bind_pending_pad_picks(bound, defaults=DEFAULTS)
    monkeypatch.setattr(pad_binder, "settled_cuts", lambda *_args, **_kwargs: SettledCuts())

    assert bind_pending_pad_picks(whole, defaults=DEFAULTS) == changed
    assert [e.bound_pad for e in bound.edit_decisions] == [
        e.bound_pad for e in whole.edit_decisions
    ]


def _laid(project: EpisodeProject, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    laid: list[str] = []
    lay = pad_binder.lay_pad_for_binding

    def spy(working, edit, *args, **kwargs):
        laid.append(edit.id)
        return lay(working, edit, *args, **kwargs)

    monkeypatch.setattr(pad_binder, "lay_pad_for_binding", spy)
    bind_pending_pad_picks(project, defaults=DEFAULTS)
    return laid


def test_a_new_cut_lays_itself_and_the_cuts_it_can_hear(
    bound: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(_cut("new", "host", 320.0))(bound)
    # The cuts that play up to 120 s after it, and the seconds that they give back.
    assert _laid(bound, monkeypatch) == ["c14", "c13", "c12", "c11", "new"]


def test_a_pass_over_settled_cuts_lays_none(
    bound: EpisodeProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _laid(bound, monkeypatch) == []
