"""Equivalence, partial-batch hold, and O(E + C log C + L) tests for receipt verification."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    approval_batch,
    cut_application,
    cut_effects,
    cut_source_remove,
    receipt_index,
)
from podcast_mcp.edits.cut_effects import (
    PadEffect,
    TailReceiptState,
    complete_effect_receipts,
    unremoved_source_holds,
)
from podcast_mcp.edits.receipt_index import find_unremoved_sources
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.timeline_ops import RoomTonePad
from podcast_mcp.engines.clip_origin import lane_player
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
)
from podcast_mcp.util.batch_scope import batch_scope


def _naive_removed_source_still_present(
    before: EpisodeProject,
    candidate: EpisodeProject,
    edit: EditDecision,
    row: AppliedEditRecord,
    pad_origins: dict[str, PadEffect],
    written_by_edit: dict[str, AppliedEditRecord],
) -> bool:
    if (
        edit.type is not EditDecisionType.REMOVE
        or edit.exact_range is not None
        or edit.track_id is None
        or row.params.get("mute")
    ):
        return False
    source_ids = before.equivalent_source_ids(edit.track_id, edit.source_id)
    plays = lane_player(candidate)
    return any(
        clip.source_id in source_ids
        and plays(clip, edit.track_id)
        and min(edit.end, clip.source_end) - max(edit.start, clip.source_start) > 1e-6
        and not receipt_index.is_recorded_pad(clip, pad_origins, written_by_edit)
        for clip in candidate.clips
    )


def _row(
    row_id: str,
    decision_id: str,
    track_id: str,
    src_start: float,
    src_end: float,
    *,
    tl_start: float = 0.0,
    tl_end: float = 0.5,
    params: dict | None = None,
) -> AppliedEditRecord:
    return AppliedEditRecord(
        id=row_id,
        applied_at="2026-01-01T00:00:00Z",
        operation="approve_edits",
        decision_ids=[decision_id],
        track_ids=[track_id],
        source_start=src_start,
        source_end=src_end,
        timeline_start=tl_start,
        timeline_end=tl_end,
        params=params or {},
    )


def _multitrack_project(tmp_path: Path) -> EpisodeProject:
    for name in ("host.wav", "guest.wav", "take2.wav"):
        path = tmp_path / "raw" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"RIFFdemo")
    project = EpisodeProject.create("receipt-index", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=30.0),
        ),
    ]
    project.sources = [
        SourceRecording(id="src-host-alias", path="raw/host.wav", duration_sec=30.0),
        SourceRecording(id="src-take2", path="raw/take2.wav", duration_sec=30.0),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=[]),
        Transcript(track_id="host", source_id="src-take2", words=[]),
        Transcript(track_id="guest", words=[]),
    ]
    return project


def test_indexed_source_absence_matches_naive_scan_across_moved_takes_pads_and_tolerances(
    tmp_path: Path,
) -> None:
    before = _multitrack_project(tmp_path)
    candidate = before.model_copy(deep=True)
    # Candidate contains:
    # - a clip moved onto the guest lane whose source_id resolves to host media
    # - a take clip belonging to host via transcript source_id
    # - a boundary clip overlapping by <= 1e-6 (allowed) and one by > 1e-6 (held)
    # - a recorded native pad clip and an unrecorded pad clip
    candidate.clips = [
        Clip(
            id="moved-host",
            track_id="guest",
            source_id="src-host-alias",
            source_start=2.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
        Clip(
            id="take2-clip",
            track_id="guest",
            source_id="src-take2",
            source_start=5.0,
            source_end=6.0,
            timeline_start=3.0,
        ),
        Clip(
            id="edge-tol",
            track_id="host",
            source_id=None,
            source_start=10.9999995,
            source_end=12.0,
            timeline_start=5.0,
        ),
        Clip(
            id="edge-over",
            track_id="host",
            source_id=None,
            source_start=13.999995,
            source_end=15.0,
            timeline_start=6.0,
        ),
        Clip(
            id="pad-recorded",
            track_id="host",
            source_id="src-host-alias",
            source_start=20.0,
            source_end=20.2,
            timeline_start=8.0,
        ),
        Clip(
            id="pad-unrecorded",
            track_id="host",
            source_id="src-host-alias",
            source_start=22.0,
            source_end=22.2,
            timeline_start=9.0,
        ),
    ]

    edits = [
        EditDecision(
            id="e-moved",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.2,
            end=2.6,
            applied=False,
        ),
        EditDecision(
            id="e-take2",
            track_id="host",
            source_id="src-take2",
            type=EditDecisionType.REMOVE,
            start=5.1,
            end=5.4,
            applied=False,
        ),
        EditDecision(
            id="e-tol-ok",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=10.0,
            end=11.0,
            applied=False,
        ),
        EditDecision(
            id="e-tol-bad",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=13.0,
            end=14.0,
            applied=False,
        ),
        EditDecision(
            id="e-tiny",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=14.0,
            end=14.0 + 5e-7,
            applied=False,
        ),
        EditDecision(
            id="e-pad-ok",
            track_id="host",
            source_id="src-host-alias",
            type=EditDecisionType.REMOVE,
            start=20.0,
            end=20.2,
            replace_gap_sec=0.2,
            applied=False,
        ),
        EditDecision(
            id="e-pad-bad",
            track_id="host",
            source_id="src-host-alias",
            type=EditDecisionType.REMOVE,
            start=22.0,
            end=22.2,
            replace_gap_sec=0.2,
            applied=False,
        ),
    ]
    rows = [
        _row("r1", "e-moved", "host", 2.2, 2.6, tl_start=0.0, tl_end=0.4),
        _row("r2", "e-take2", "host", 5.1, 5.4, tl_start=3.0, tl_end=3.3),
        _row("r3", "e-tol-ok", "host", 10.0, 11.0, tl_start=5.0, tl_end=6.0),
        _row("r4", "e-tol-bad", "host", 13.0, 14.0, tl_start=6.0, tl_end=7.0),
        _row("r5", "e-tiny", "host", 14.0, 14.0 + 5e-7, tl_start=7.0, tl_end=7.0),
        _row(
            "r6",
            "e-pad-ok",
            "host",
            20.0,
            20.2,
            tl_start=8.0,
            tl_end=8.0,
            params={
                "replace_gap_sec": 0.2,
                "pad_samples": [
                    {
                        "track_id": "host",
                        "source_id": "src-host-alias",
                        "source_start": 20.0,
                        "source_end": 20.2,
                    }
                ],
            },
        ),
        _row(
            "r7",
            "e-pad-bad",
            "host",
            22.0,
            22.2,
            tl_start=9.0,
            tl_end=9.0,
            params={"replace_gap_sec": 0.2, "pad_samples": []},
        ),
    ]
    candidate.editorial.edit_log = rows
    written_by_edit = {row.decision_ids[0]: row for row in rows}

    with batch_scope():
        origins = cut_effects.native_pad_origins()
        origins["pad-recorded"] = PadEffect(
            edit_id="e-pad-ok",
            plan=RoomTonePad(at_time=8.0, seconds=0.2, lanes=()),
            clip_ids=frozenset({"pad-recorded"}),
        )

        for edit in edits:
            expected = _naive_removed_source_still_present(
                before, candidate, edit, written_by_edit[edit.id], origins, written_by_edit
            )
            actual = find_unremoved_sources(before, candidate, [edit], written_by_edit, origins)
            assert actual == ({edit.id} if expected else set()), f"mismatch for {edit.id}"

        holds = complete_effect_receipts(before, candidate, edits)
        assert [h.edit_id for h in holds] == ["e-moved", "e-pad-bad", "e-take2", "e-tol-bad"]
        assert [h.edit_id for h in unremoved_source_holds(before, candidate, edits)] == [
            "e-moved",
            "e-pad-bad",
            "e-take2",
            "e-tol-bad",
        ]


def test_tail_receipt_state_catches_collisions_and_prefix_mismatch(tmp_path: Path) -> None:
    before = _multitrack_project(tmp_path)
    prior = _row("log-0", "prior-edit", "host", 0.0, 0.5)
    before.editorial.edit_log = [prior]
    edit = EditDecision(
        id="e1",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=1.5,
        applied=False,
    )

    candidate = before.model_copy(deep=True)
    candidate.editorial.edit_log.append(_row("log-0", "e1", "host", 1.0, 1.5))
    tail_state = TailReceiptState({"log-0"}, {"prior-edit"})
    assert [
        h.edit_id
        for h in complete_effect_receipts(before, candidate, [edit], tail_state=tail_state)
    ] == ["e1"]

    candidate_dup_decision = before.model_copy(deep=True)
    candidate_dup_decision.editorial.edit_log.append(_row("log-1", "prior-edit", "host", 1.0, 1.5))
    bad_edit = edit.model_copy(update={"id": "prior-edit"})
    assert [
        h.edit_id
        for h in complete_effect_receipts(
            before, candidate_dup_decision, [bad_edit], tail_state=tail_state
        )
    ] == ["prior-edit"]

    # Full prefix check at publish catches tampered prefix row even if tail matches.
    tampered = before.model_copy(deep=True)
    tampered.editorial.edit_log[0] = prior.model_copy(update={"operation": "tampered"})
    tampered.editorial.edit_log.append(_row("log-1", "e1", "host", 1.0, 1.5))
    assert [h.edit_id for h in complete_effect_receipts(before, tampered, [edit])] == ["e1"]


def test_partial_batch_holds_unremoved_source_without_aborting_clean_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multitrack_project(tmp_path)
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="g1", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    project.timeline.duration_sec = 10.0
    bad_edit = EditDecision(
        id="bad",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=1.4,
        scope="session",
        boundary_mode="exact",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        applied=False,
    )
    ok_edit = EditDecision(
        id="ok",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=5.0,
        end=5.4,
        scope="session",
        boundary_mode="exact",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        applied=False,
    )
    project.edit_decisions = [bad_edit, ok_edit]

    real_write = cut_source_remove._write_source_remove

    def leave_unremoved_copy(candidate: EpisodeProject, edit: EditDecision, **kwargs):
        res = real_write(candidate, edit, **kwargs)
        if edit.id == "bad":
            candidate.clips.append(
                Clip(
                    id="leftover",
                    track_id="host",
                    source_start=1.0,
                    source_end=1.4,
                    timeline_start=candidate.timeline.duration_sec,
                )
            )
        return res

    monkeypatch.setattr(cut_source_remove, "_write_source_remove", leave_unremoved_copy)
    held: list = []
    applied = cut_application.approve_edits(
        project,
        ["bad", "ok"],
        defaults=load_defaults(),
        application_intent=CutIntent.HUMAN_BOUNDARIES,
        held_out=held,
    )
    assert applied == 1
    assert [h.edit_id for h in held] == ["bad"]
    assert [h.code for h in held] == ["source_geometry"]
    assert [e.id for e in project.edit_decisions] == ["bad"]

    # Without held_out, ScopeChangedAtApproval is raised with detail="source_receipt".
    snapshot = copy.deepcopy(project)
    with pytest.raises(ScopeChangedAtApproval) as raised:
        cut_application.approve_edits(
            project,
            ["bad"],
            defaults=load_defaults(),
            application_intent=CutIntent.HUMAN_BOUNDARIES,
            held_out=None,
        )
    assert [h.detail for h in raised.value.held] == ["source_receipt"]
    assert project.model_dump() == snapshot.model_dump()


def test_receipt_index_and_batch_lookup_scale_without_quadratic_scans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_scaled(num_edits: int, num_clips: int, num_prior: int) -> tuple[int, int]:
        project = _multitrack_project(tmp_path / f"s_{num_edits}")
        clip_len = 5.0
        project.clips = [
            Clip(
                id=f"c_{i}",
                track_id="host" if i % 2 == 0 else "guest",
                source_start=2000.0 + i * clip_len,
                source_end=2000.0 + (i + 1) * clip_len,
                timeline_start=i * clip_len,
            )
            for i in range(num_clips)
        ]
        project.editorial.edit_log = [
            _row(f"old_{k}", f"old_d_{k}", "host", 0.0, 0.1) for k in range(num_prior)
        ]
        edits = [
            EditDecision(
                id=f"e_{i}",
                track_id="host",
                type=EditDecisionType.REMOVE,
                start=float(i * 2),
                end=float(i * 2) + 0.4,
                applied=False,
            )
            for i in range(num_edits)
        ]
        cand = project.model_copy(deep=True)
        cand.editorial.edit_log.extend(
            _row(f"new_{i}", f"e_{i}", "host", float(i * 2), float(i * 2) + 0.4)
            for i in range(num_edits)
        )

        equiv_calls = 0
        real_equiv = EpisodeProject.equivalent_source_ids

        def counted_equiv(self: EpisodeProject, track_id: str, source_id: str | None):
            nonlocal equiv_calls
            equiv_calls += 1
            return real_equiv(self, track_id, source_id)

        origin_calls = 0
        real_origin_resolver = receipt_index.origin_resolver

        def counted_origin_resolver(proj: EpisodeProject):
            resolver = real_origin_resolver(proj)

            def wrapped(clip: Clip) -> str:
                nonlocal origin_calls
                origin_calls += 1
                return resolver(clip)

            return wrapped

        with monkeypatch.context() as mp:
            mp.setattr(EpisodeProject, "equivalent_source_ids", counted_equiv)
            mp.setattr(receipt_index, "origin_resolver", counted_origin_resolver)
            assert complete_effect_receipts(project, cand, edits) == []
        return equiv_calls, origin_calls

    eq_small, orig_small = run_scaled(30, 150, 100)
    eq_large, orig_large = run_scaled(120, 600, 400)

    # equivalent_source_ids cached per unique (track_id, source_id) -> constant (1), not O(E)
    assert eq_small == 1
    assert eq_large == 1
    # origin(clip) called once per clip (C), not O(E * C)
    assert orig_small == 150
    assert orig_large == 600


def test_apply_removes_avoids_per_edit_as_moved_calls_with_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multitrack_project(tmp_path)
    project.clips = [
        Clip(id="h0", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0),
        Clip(id="g0", track_id="guest", source_start=0.0, source_end=30.0, timeline_start=0.0),
    ]
    project.timeline.duration_sec = 30.0
    edits = [
        EditDecision(
            id=f"e_{i}",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=3.0 + i * 3.0,
            end=3.3 + i * 3.0,
            scope="session",
            boundary_mode="exact",
            boundary_intent=CutIntent.HUMAN_BOUNDARIES,
            applied=False,
        )
        for i in range(6)
    ]
    project.edit_decisions = edits

    as_moved_calls = 0
    real_as_moved = approval_batch.as_moved

    def counted_as_moved(proj: EpisodeProject, items):
        nonlocal as_moved_calls
        as_moved_calls += 1
        return real_as_moved(proj, items)

    monkeypatch.setattr(cut_application, "as_moved", counted_as_moved)
    applied = cut_application.approve_edits(
        project,
        [e.id for e in edits],
        defaults=load_defaults(),
        application_intent=CutIntent.HUMAN_BOUNDARIES,
    )
    assert applied == 6
    # Only _publish_approval calls as_moved once for splits/pending; _apply_batch_remove calls it 0 times.
    assert as_moved_calls == 1

    # Out-of-order edit_decisions safely falls back to as_moved.
    moved_edit = edits[0].model_copy(update={"start": 99.0, "end": 99.5})
    reordered = project.model_copy(deep=False)
    reordered.editorial = project.editorial.model_copy(update={"edit_decisions": [moved_edit]})
    run = cut_application._RemoveRun(reordered, set(), decision_indices={edits[0].id: 5})
    assert run.current_decision(reordered, edits[0]).start == 99.0
