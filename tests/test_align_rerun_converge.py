"""A re-run of align_tracks over its own output changes nothing a person reviewed (#5038)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_reuse, clipped_onsets
from podcast_mcp.edits.align_accept_status import (
    ALIGN_GATE,
    AlignAcceptRequiredError,
    _accept_covers_current_artifact,
    _plan_digest,
)
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.models import EpisodeProject, ProjectMeta, Transcript, TranscriptWord
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TimelineService
from podcast_mcp.services.pipeline.service import PipelineService
from sign_off_helpers import keep

# Audra's track plays this far behind her copy on Caleb's mic.
LAG_SEC = 0.12
# Her gate opens this far into the first syllable of one turn.
GATE_LATE_SEC = 0.15
# Audra is silent from 152.5 s to 212.9 s; her latency steps when she resumes.
RESUMES_SEC = 212.9
# Below the lane's 0.12 s move, so the gate counts it as a large one.
SMALL_LARGE_MOVE_SEC = 0.05
# Under the 0.02 s the lane still sits off the reference after a 0.1 s nudge back.
RESIDUAL_LARGE_MOVE_SEC = 0.01
# Seconds cut off the end of each lane's file.
TAIL_SEC = {"caleb": 0, "audra": 5, "lana": 9}


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _workspace(tmp_path: Path, audio: dict[str, np.ndarray]) -> ProjectWorkspace:
    """The lanes' files differ in length, so the scorer runs instead of the same-length hold."""
    audio = {k: v[: v.size - TAIL_SEC[k] * bh.RATE] for k, v in audio.items()}
    ws = bh.workspace(tmp_path, audio)
    for track in ws.project.tracks:
        assert track.media is not None
        track.media.duration_sec = audio[track.id].size / bh.RATE
    for clip in ws.project.clips:
        clip.source_end = audio[clip.track_id].size / bh.RATE
    ws.save()
    return ws


def _lagged(tmp_path: Path) -> ProjectWorkspace:
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, latency={"audra": LAG_SEC}, gated=("audra",))
    return _workspace(tmp_path, audio)


def _stepped(tmp_path: Path) -> ProjectWorkspace:
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    audio["audra"] = bh.relatency(audio["audra"], lambda t: LAG_SEC if t < RESUMES_SEC else 0.2)
    return bh.workspace(tmp_path, audio)


def _word(text: str, start: float) -> TranscriptWord:
    return TranscriptWord(text=text, start=round(start, 3), end=round(start + 0.4, 3))


def _snapped(tmp_path: Path) -> ProjectWorkspace:
    """Audra's gate cuts a turn's start off and her whole track trails Caleb's copy."""
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    voiced = bh.spurts(audio["audra"])
    turns = [
        a
        for (_p, last), (a, b) in pairwise(voiced)
        if a / bh.RATE > 20.0
        and (a - last) / bh.RATE >= 0.5
        and bh.spurts(audio["audra"][a:b], gap_sec=0.001)[0][1] / bh.RATE >= 0.22
    ]
    cut = turns[0]
    audio["audra"][cut : cut + round(GATE_LATE_SEC * bh.RATE)] = 0.0
    audio["audra"] = bh.delay(audio["audra"], LAG_SEC)
    ws = _workspace(tmp_path, audio)
    word = _word("And", cut / bh.RATE + LAG_SEC)
    ws.project.transcripts.append(Transcript(track_id="audra", words=[word]))
    ws.save()
    return ws


SCENES: dict[str, Callable[[Path], ProjectWorkspace]] = {
    "lagged": _lagged,
    "stepped": _stepped,
    "snapped": _snapped,
}


def _align(ws: ProjectWorkspace, **config: object) -> str:
    result = PipelineService(ws).run(
        only_step="align_tracks", unattended=True, config={"align": config} if config else None
    )
    return next(s.message for s in result.steps if s.step == "align_tracks") or ""


def _artifact(ws: ProjectWorkspace) -> dict[str, Any]:
    return json.loads(align_artifact_path(ws.project).read_text())


def _rows(ws: ProjectWorkspace) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in row.items() if k not in ("detail", "proposal")}
        for row in _artifact(ws)["plans"]
    ]


def _state(ws: ProjectWorkspace) -> dict[str, Any]:
    project = ws.project
    return {
        "clips": [c.model_dump() for c in project.clips],
        "ingest": {
            k: v.model_dump() for k, v in sorted((project.meta.ingest_alignment or {}).items())
        },
        "words": [w.model_dump() for t in project.transcripts for w in t.words],
        "comments": [
            (c.id, c.body, c.timeline_start, c.timeline_end)
            for c in project.comments
            if c.author == "Align tracks"
        ],
    }


def _audra(ws: ProjectWorkspace):
    return next(c for c in ws.project.clips if c.track_id == "audra")


def _gate(ws: ProjectWorkspace) -> dict[str, Any]:
    data = ALIGN_GATE.load(ws.project)
    assert data is not None
    return data


@pytest.fixture
def lagged(tmp_path: Path) -> ProjectWorkspace:
    return _lagged(tmp_path)


def test_rerun_reproduces_methods_and_summary(lagged: ProjectWorkspace) -> None:
    first = _align(lagged)
    rows, artifact = _rows(lagged), _artifact(lagged)
    methods = {p["track_id"]: p["method"] for p in rows}
    ingest = {k: v.align_method for k, v in (lagged.project.meta.ingest_alignment or {}).items()}

    second = _align(lagged)

    assert methods["audra"] == "bleed_lag"
    assert _rows(lagged) == rows
    assert second == first
    assert _plan_digest(_artifact(lagged)) == _plan_digest(artifact)
    assert {
        k: v.align_method for k, v in (lagged.project.meta.ingest_alignment or {}).items()
    } == ingest


def test_unattended_rerun_does_not_waive_an_unreviewed_bleed_lag_move(
    lagged: ProjectWorkspace,
) -> None:
    defaults = load_defaults()

    def waive() -> str:
        return ALIGN_GATE.require_or_waive_unattended(
            lagged.project, defaults=defaults, unattended=True
        )

    _align(lagged, large_move_sec=SMALL_LARGE_MOVE_SEC)
    with pytest.raises(AlignAcceptRequiredError):
        waive()

    _align(lagged, large_move_sec=SMALL_LARGE_MOVE_SEC)

    with pytest.raises(AlignAcceptRequiredError):
        waive()
    assert _gate(lagged)["status"] == "pending"


def test_rerun_keeps_a_persons_accept(lagged: ProjectWorkspace) -> None:
    _align(lagged)
    ALIGN_GATE.mark_done(lagged.project, source="cli", notes="listened")
    keep(lagged.project)
    accepted = _gate(lagged)
    assert ALIGN_GATE.is_clear(lagged.project)

    _align(lagged)

    assert _gate(lagged) == accepted
    assert ALIGN_GATE.is_clear(lagged.project)


def test_rerun_keeps_a_persons_waiver(lagged: ProjectWorkspace) -> None:
    _align(lagged)
    ALIGN_GATE.mark_waived(lagged.project, reason="sounds fine", source="user")
    keep(lagged.project)
    waived = _gate(lagged)

    _align(lagged)

    assert _gate(lagged) == waived
    assert ALIGN_GATE.is_clear(lagged.project)


def _accept(ws: ProjectWorkspace) -> dict[str, Any]:
    _align(ws)
    ALIGN_GATE.mark_done(ws.project, source="cli")
    keep(ws.project)
    return _gate(ws)


def _nudge(ws: ProjectWorkspace, by: float) -> None:
    _audra(ws).timeline_start += by
    ws.save()


def _trim_front(ws: ProjectWorkspace, by: float) -> None:
    _audra(ws).source_start -= by
    ws.save()


def test_a_nudge_after_the_accept_pends_the_gate(lagged: ProjectWorkspace) -> None:
    _accept(lagged)
    _nudge(lagged, 0.3)
    assert not ALIGN_GATE.is_clear(lagged.project)

    _align(lagged)

    assert _gate(lagged)["status"] == "pending"


def test_realign_pends_an_accepted_gate(lagged: ProjectWorkspace) -> None:
    _accept(lagged)

    _align(lagged, realign=True)

    assert _gate(lagged)["status"] == "pending"


def test_an_unattended_waiver_is_not_a_persons_accept(lagged: ProjectWorkspace) -> None:
    _align(lagged)
    ALIGN_GATE.require_or_waive_unattended(
        lagged.project, defaults=load_defaults(), unattended=True
    )
    assert _gate(lagged)["source"] == "unattended"

    _align(lagged)

    assert _gate(lagged)["status"] == "pending"


def test_a_skipped_run_s_done_is_not_a_persons_accept(lagged: ProjectWorkspace) -> None:
    _align(lagged)
    ALIGN_GATE.mark_done(lagged.project, source="align", notes="skipped: <2 dialogue clips")
    assert ALIGN_GATE.is_clear(lagged.project)

    _align(lagged)

    assert _gate(lagged)["status"] == "pending"


def test_an_accept_a_nudge_made_stale_does_not_return_when_align_moves_the_lane_back(
    lagged: ProjectWorkspace,
) -> None:
    accepted = _accept(lagged)
    home = _audra(lagged).model_dump()
    _trim_front(lagged, LAG_SEC)
    assert not ALIGN_GATE.is_clear(lagged.project)

    _align(lagged)

    assert _audra(lagged).model_dump() == home
    assert ALIGN_GATE.data_is_clear(lagged.project, accepted)
    assert _gate(lagged)["status"] == "pending"


def test_an_accept_survives_a_nudge_that_was_undone_before_the_run(
    lagged: ProjectWorkspace,
) -> None:
    accepted = _accept(lagged)
    _nudge(lagged, 0.3)
    _nudge(lagged, -0.3)
    assert ALIGN_GATE.is_clear(lagged.project)

    _align(lagged)

    assert _gate(lagged) == accepted


def test_a_failing_onset_pass_after_an_unchanged_run_leaves_the_gate_as_it_was(
    lagged: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted = _accept(lagged)
    state = _state(lagged)

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("onset pass failed")

    monkeypatch.setattr(clipped_onsets, "flag_clipped_word_starts", boom)
    with pytest.raises(RuntimeError, match="onset pass failed"):
        steps.align_tracks(lagged.project, load_defaults())

    assert _gate(lagged) == accepted
    assert _state(lagged) == state


@pytest.mark.parametrize("scene", sorted(SCENES))
def test_three_runs_agree_on_state_plans_summary_and_digest(tmp_path: Path, scene: str) -> None:
    ws = SCENES[scene](tmp_path)
    messages, states, rows, digests = [], [], [], []
    for _ in range(3):
        messages.append(_align(ws))
        states.append(_state(ws))
        rows.append(_rows(ws))
        digests.append(_plan_digest(_artifact(ws)))

    assert states[1] == states[0] and states[2] == states[1]
    assert rows[1] == rows[0] and rows[2] == rows[1]
    assert messages[1] == messages[0]
    # The first run moved a clip, the second recomputed and moved nothing, so the third reuses it.
    assert messages[2] == f"{align_reuse.REUSE_SUMMARY}; {messages[1]}"
    assert len(set(digests)) == 1
    assert any(r["method"] == "bleed_lag" for r in rows[0])
    align_reuse.forget_run(ws.project)
    assert _align(ws) == messages[1]  # a fourth, full run agrees with the second
    assert _state(ws) == states[1] and _rows(ws) == rows[1]
    if scene == "stepped":
        assert _audra(ws).timing is not None


def _row(**over: Any) -> dict[str, Any]:
    return {
        "track_id": "a",
        "clip_id": "c1",
        "method": "bleed_lag",
        "offset_sec": -0.12,
        "candidate_offset_sec": None,
        "skipped_reason": None,
        "timing_steps": [{"at": 1.0, "delta_sec": -0.08}],
        "detail": "measured at 0.12 s",
        "proposal": None,
        **over,
    }


def _digest(*rows: dict[str, Any]) -> str:
    return _plan_digest({"plans": list(rows)})


def _legacy(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_the_plan_digest_ignores_detail_and_proposal() -> None:
    assert _digest(_row()) == _digest(
        _row(detail="measured at 0.14 s; kept instead of bleed", proposal="a copy arrives later")
    )


@pytest.mark.parametrize(
    "change",
    [
        {"method": "bleed_lag_kept"},
        {"offset_sec": -0.1200001},
        {"candidate_offset_sec": 0.3},
        {"timing_steps": [{"at": 1.0, "delta_sec": -0.09}]},
        {"skipped_reason": "clip would leave its source file"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_the_plan_digest_follows_every_other_field(change: dict[str, Any]) -> None:
    assert _digest(_row(**change)) != _digest(_row())


def test_the_plan_digest_follows_the_plan_order_and_count() -> None:
    other = _row(clip_id="c2")
    assert _digest(_row(), other) != _digest(other, _row())
    assert _digest(_row(), other) != _digest(_row())


def _artifact_project(tmp_path: Path, rows: list[dict[str, Any]]) -> EpisodeProject:
    project = EpisodeProject(meta=ProjectMeta(name="g", workspace_dir=str(tmp_path)))
    project.ensure_dirs()
    path = align_artifact_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"plans": rows}), encoding="utf-8")
    return project


def test_an_accept_recorded_with_the_whole_row_digest_still_covers(tmp_path: Path) -> None:
    rows = [_row()]
    project = _artifact_project(tmp_path, rows)

    assert _accept_covers_current_artifact(project, {"accepted_plan_digest": _legacy(rows)})
    assert _accept_covers_current_artifact(project, {"accepted_plan_digest": _digest(*rows)})
    assert not _accept_covers_current_artifact(
        project, {"accepted_plan_digest": _legacy([_row(offset_sec=1.0)])}
    )


def test_only_the_prose_free_digest_is_written(tmp_path: Path) -> None:
    rows = [_row()]
    project = _artifact_project(tmp_path, rows)

    payload = ALIGN_GATE.mark_done(project)

    assert payload["accepted_plan_digest"] == _digest(*rows)
    assert payload["accepted_plan_digest"] != _legacy(rows)


@pytest.fixture
def held(tmp_path: Path) -> ProjectWorkspace:
    """Equal-length files: the same-length lock plans `hold` and the latency stage moves it."""
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, latency={"audra": LAG_SEC}, gated=("audra",))
    return bh.workspace(tmp_path, audio)


def _audra_row(ws: ProjectWorkspace) -> dict[str, Any]:
    return next(r for r in _rows(ws) if r["track_id"] == "audra")


def test_a_held_lane_rerun_reproduces_method_offset_summary_and_digest(
    held: ProjectWorkspace,
) -> None:
    first = _align(held)
    row, digest = _audra_row(held), _plan_digest(_artifact(held))

    second = _align(held)

    assert (row["method"], row["offset_sec"]) == ("bleed_lag", pytest.approx(-LAG_SEC))
    assert _audra_row(held) == row
    assert second == first
    assert _plan_digest(_artifact(held)) == digest


def test_an_unattended_rerun_does_not_waive_a_held_lane_s_bleed_lag_move(
    held: ProjectWorkspace,
) -> None:
    defaults = load_defaults()
    for _ in range(2):
        _align(held, large_move_sec=SMALL_LARGE_MOVE_SEC)
        with pytest.raises(AlignAcceptRequiredError):
            ALIGN_GATE.require_or_waive_unattended(held.project, defaults=defaults, unattended=True)


def test_an_accept_made_between_held_lane_runs_survives_the_second(held: ProjectWorkspace) -> None:
    accepted = _accept(held)

    _align(held)

    assert _gate(held) == accepted
    assert ALIGN_GATE.is_clear(held.project)


def test_a_held_lane_never_moved_by_bleed_lag_stays_hold_at_zero(tmp_path: Path) -> None:
    ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",)))
    for _ in range(2):
        _align(ws)
        row = _audra_row(ws)
        assert (row["method"], row["offset_sec"]) == ("hold", 0.0)


def test_a_nudge_and_a_wide_deadband_do_not_launder_a_bleed_lag_move_into_a_locked_record(
    lagged: ProjectWorkspace,
) -> None:
    defaults = load_defaults()

    def waive() -> str:
        return ALIGN_GATE.require_or_waive_unattended(
            lagged.project, defaults=defaults, unattended=True
        )

    _align(lagged, large_move_sec=RESIDUAL_LARGE_MOVE_SEC)
    with pytest.raises(AlignAcceptRequiredError):
        waive()
    clip = _audra(lagged)
    TimelineService(lagged).move_clips(
        [{"clip_id": clip.id, "track_id": "audra", "timeline_start": clip.timeline_start + 0.1}]
    )

    _align(lagged, large_move_sec=RESIDUAL_LARGE_MOVE_SEC, bleed_lag_deadband_sec=0.5)

    methods = {k: v.align_method for k, v in (lagged.project.meta.ingest_alignment or {}).items()}
    assert "bleed_lag" in methods.values()
    assert "bleed_lag_kept" not in methods.values()
    with pytest.raises(AlignAcceptRequiredError):
        waive()


@pytest.fixture
def locked(tmp_path: Path) -> ProjectWorkspace:
    """Equal-length files with no lag: the same-length lock keeps every lane at `hold`."""
    return bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",)))


def test_swapping_a_stem_for_one_of_the_same_duration_keeps_a_persons_accept(
    locked: ProjectWorkspace,
) -> None:
    accepted = _accept(locked)
    other = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",), seed=11)
    bh.write_wav(Path(locked.project.meta.workspace_dir) / "raw" / "audra.wav", other["audra"])

    _align(locked)

    assert _audra_row(locked)["method"] == "hold"
    assert _gate(locked) == accepted


def test_a_hold_lane_at_a_virgin_clip_with_a_bleed_lag_record_is_relabelled_and_repends(
    locked: ProjectWorkspace,
) -> None:
    accepted = _accept(locked)
    clip = _audra(locked)
    assert (clip.source_start, clip.timeline_start) == (0.0, 0.0)
    meta = locked.project.meta
    for key, entry in (meta.ingest_alignment or {}).items():
        if entry.align_method == "hold":
            (meta.ingest_alignment or {})[key] = entry.model_copy(
                update={"align_method": "bleed_lag"}
            )
    locked.save()
    assert not ALIGN_GATE.is_clear(locked.project)

    _align(locked)

    row = _audra_row(locked)
    assert (row["method"], row["offset_sec"]) == ("bleed_lag", pytest.approx(0.0))
    assert _gate(locked)["status"] == "pending"
    assert accepted["status"] == "done"


def test_an_accept_over_a_relabelled_virgin_hold_lane_survives_the_next_run(
    locked: ProjectWorkspace,
) -> None:
    _align(locked)
    meta = locked.project.meta
    for key, entry in (meta.ingest_alignment or {}).items():
        if entry.align_method == "hold":
            (meta.ingest_alignment or {})[key] = entry.model_copy(
                update={"align_method": "bleed_lag"}
            )
    locked.save()
    _align(locked)
    assert _audra_row(locked)["method"] == "bleed_lag"
    accepted = _accept(locked)

    align_reuse.forget_run(locked.project)  # the run under test is a full one, not a reuse
    _align(locked)

    assert _gate(locked) == accepted
