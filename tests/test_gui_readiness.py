from __future__ import annotations

import shutil
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import archive_decision
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
)
from podcast_mcp.models.history import ProjectStateSnapshot
from podcast_mcp.project.history.diff import diff_snapshots
from ripple_helpers import ripple_cut

ROOT = Path(__file__).resolve().parents[1]


def _project_with_two_clips() -> EpisodeProject:
    p = EpisodeProject.create("gui_test", "/tmp/gui_test")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="a",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        ),
        Clip(
            id="b",
            track_id="host",
            source_start=2.0,
            source_end=4.0,
            timeline_start=2.0,
            join_in_mode=ClipJoinMode.FADE,
        ),
    ]
    return p


def test_list_clips_includes_join_in_mode_and_source_id() -> None:
    from podcast_mcp.edits.timeline_ops import list_clips

    p = _project_with_two_clips()
    p.clips[1].source_id = "src1"
    data = list_clips(p, track_id="host", secret=bytes(32))
    clip = data["tracks"]["host"][1]
    assert clip["join_in_mode"] == "fade"
    assert clip["source_id"] == "src1"
    assert clip["origin_track_id"] == "host"
    assert clip["join_left_clip_id"] == data["tracks"]["host"][0]["id"]
    assert data["tracks"]["host"][0]["join_left_clip_id"] is None
    assert data["tracks"]["host"][0]["join_render_mode"] is None
    assert clip["join_render_mode"] == "fade"
    assert clip["join_crossfade_ms"] == 0
    assert clip["join_crossfade_blocked"] is None


def test_archive_decision_and_list_applied() -> None:
    from podcast_mcp.edits.edit_log import list_applied_edits

    p = _project_with_two_clips()
    decision = EditDecision(
        id="d1",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=1.5,
        reason="filler:um",
        crossfade_ms=20,
    )
    archive_decision(
        p,
        decision,
        operation="approve_edits",
        timeline_start=1.0,
        timeline_end=1.5,
    )
    records = list_applied_edits(p, track_id="host")
    assert len(records) == 1
    assert records[0].reason == "filler:um"
    assert records[0].operation == "approve_edits"


def test_ripple_delete_archives_edit_log() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import list_applied_edits

    p = _project_with_two_clips()
    ripple_cut(p, 1.0, 1.5, use_inaudible_opt=False)
    records = list_applied_edits(p)
    assert len(records) == 1
    assert records[0].operation == "ripple_delete"
    assert records[0].timeline_start == 1.0
    assert records[0].params["per_track_source"] == {
        "host": [pytest.approx(1.0), pytest.approx(1.5)]
    }


def test_punch_delete_archives_per_track_source() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import _write_punch_delete

    p = _project_with_two_clips()
    _write_punch_delete(
        p,
        "host",
        2.5,
        3.0,
        defaults=load_defaults(),
    )
    records = list_applied_edits(p, track_id="host")
    assert len(records) == 1
    assert records[0].params["per_track_source"]["host"] == [
        pytest.approx(2.5),
        pytest.approx(3.0),
    ]


def test_split_clips_at_records_split_source_by_track() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import split_clips_at

    p = _project_with_two_clips()
    split_clips_at(p, 1.0, ["host"], defaults=load_defaults())
    records = list_applied_edits(p, track_id="host")
    assert records[-1].params["split_source_by_track"] == {"host": pytest.approx(1.0)}


def test_seam_source_by_track_skips_tracks_without_material() -> None:
    from podcast_mcp.edits.edit_log import seam_source_by_track

    p = _project_with_two_clips()
    assert seam_source_by_track({"host": p.clips, "empty": [], "gap": [p.clips[1]]}, 0.5, 1.5) == {
        "host": [0.5, 1.5]
    }


def test_seam_source_by_track_falls_back_to_removed_span_in_a_gap() -> None:
    from podcast_mcp.edits.edit_log import seam_source_by_track

    clip = Clip(id="c", track_id="host", source_start=4.0, source_end=8.0, timeline_start=3.0)
    assert seam_source_by_track({"host": [clip]}, 1.0, 5.0) == {"host": [4.0, 6.0]}


def test_seam_source_by_track_gap_fallback_follows_timeline_order() -> None:
    """A cut edge in a gap reads the nearest clip in timeline order, not the source-sorted extreme."""
    import pytest

    from podcast_mcp.edits.edit_log import seam_source_by_track

    # Start in the 5-7 gap; b (src 30-34) is first inside the cut, c (src 0-10) follows.
    clips = [
        Clip(id="a", track_id="host", source_start=20.0, source_end=25.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=30.0, source_end=34.0, timeline_start=7.0),
        Clip(id="c", track_id="host", source_start=0.0, source_end=10.0, timeline_start=11.0),
    ]
    assert seam_source_by_track({"host": clips}, 6.0, 13.0) == {
        "host": [pytest.approx(30.0), pytest.approx(2.0)]
    }
    # End in the 6-8 gap; e (src 10-12) is last inside the cut, d (src 40-44) precedes it.
    clips = [
        Clip(id="d", track_id="host", source_start=40.0, source_end=44.0, timeline_start=0.0),
        Clip(id="e", track_id="host", source_start=10.0, source_end=12.0, timeline_start=4.0),
        Clip(id="f", track_id="host", source_start=0.0, source_end=5.0, timeline_start=8.0),
    ]
    assert seam_source_by_track({"host": clips}, 3.0, 7.0) == {
        "host": [pytest.approx(43.0), pytest.approx(12.0)]
    }


def test_seam_source_by_track_ignores_a_clip_that_only_grazes_the_cut() -> None:
    """Overlap below _MERGE_EPS is not material: no bogus fallback pair for the track."""
    from podcast_mcp.edits.edit_log import seam_source_by_track

    clip = Clip(
        id="c", track_id="host", source_start=10.0, source_end=12.0, timeline_start=3.0 - 5e-7
    )
    assert seam_source_by_track({"host": [clip]}, 1.0, 3.0) == {}


def _project_with_moved_clip() -> EpisodeProject:
    """W src[0,5]@0, X src[10,20]@5, Z src[30,40]@18; Y src[5,8] parked at 30."""
    p = _project_with_two_clips()
    p.timeline.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=60.0)
    p.timeline.clips = [
        Clip(id="w", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="x", track_id="host", source_start=10.0, source_end=20.0, timeline_start=5.0),
        Clip(id="z", track_id="host", source_start=30.0, source_end=40.0, timeline_start=18.0),
        Clip(id="y", track_id="host", source_start=5.0, source_end=8.0, timeline_start=30.0),
    ]
    return p


def test_ripple_across_a_moved_clip_records_the_seam_not_the_source_envelope() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import move_clips
    from podcast_mcp.engines.clips_ops import clips_for_track

    p = _project_with_moved_clip()
    move_clips(
        p, [{"clip_id": "y", "track_id": "host", "timeline_start": 15.0}], defaults=load_defaults()
    )
    ripple_cut(p, 10.0, 21.0, use_inaudible_opt=False)
    record = list_applied_edits(p)[-1]
    assert record.operation == "ripple_delete"
    # Merged source spans sort to [5, 33]; the cut actually joins X@15 to Z@33.
    assert record.params["per_track_source"] == {"host": [pytest.approx(15.0), pytest.approx(33.0)]}
    clips = clips_for_track(p, "host")
    left = next(c for c in clips if c.source_end == pytest.approx(15.0))
    right = next(c for c in clips if c.source_start == pytest.approx(33.0))
    assert left.timeline_end == pytest.approx(10.0)
    assert right.timeline_start == pytest.approx(10.0)


def test_punch_across_a_moved_clip_records_the_seam() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import _write_punch_delete, move_clips

    p = _project_with_moved_clip()
    move_clips(
        p, [{"clip_id": "y", "track_id": "host", "timeline_start": 15.0}], defaults=load_defaults()
    )
    _write_punch_delete(
        p,
        "host",
        10.0,
        21.0,
        defaults=load_defaults(),
    )
    record = list_applied_edits(p, track_id="host")[-1]
    assert record.params["per_track_source"] == {"host": [pytest.approx(15.0), pytest.approx(33.0)]}


def _assert_restore_requires_history(project, record_id):
    from podcast_mcp.edits.edit_log import plan_restore
    from restore_helpers import HISTORY_ONLY_MESSAGE

    before = project.model_dump(mode="json")
    refused = plan_restore(
        project, next(r for r in project.editorial.edit_log if r.id == record_id)
    )
    assert refused.code == "local_restore_requires_history"
    assert refused.record_id == record_id
    assert refused.message == HISTORY_ONLY_MESSAGE
    assert project.model_dump(mode="json") == before


def test_revert_refuses_a_punch_whose_seam_does_not_span_the_hole() -> None:
    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import _write_punch_delete, move_clips
    from podcast_mcp.engines.clips_ops import clips_for_track

    p = _project_with_moved_clip()
    move_clips(
        p, [{"clip_id": "y", "track_id": "host", "timeline_start": 15.0}], defaults=load_defaults()
    )
    _write_punch_delete(
        p,
        "host",
        10.0,
        21.0,
        defaults=load_defaults(),
    )
    record = list_applied_edits(p, track_id="host")[-1]
    assert record.params["scope"] == "track"
    record.source_start = 10.0
    record.source_end = 21.0
    before = [c.model_dump() for c in clips_for_track(p, "host")]
    # [15, 33] is 18 s of source for an 11 s hole.
    _assert_restore_requires_history(p, record.id)
    assert [c.model_dump() for c in clips_for_track(p, "host")] == before
    assert record in p.editorial.edit_log


def test_punch_restore_refuses_and_history_undo_restores_the_whole_action(
    tmp_path, sixty_second_silence_wav
) -> None:
    import pytest

    from podcast_mcp.engines.clips_ops import clips_for_track, update_timeline_duration
    from podcast_mcp.models import save_project
    from podcast_mcp.project.history.manager import snapshot_from_project
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import EditService, HistoryService

    p = EpisodeProject.create("gui_test", "/tmp/gui_test")
    p.timeline.tracks = [
        Track(
            id=tid,
            label=tid,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=60.0),
        )
        for tid in ("host", "guest")
    ]
    p.timeline.clips = [
        Clip(id=f"c_{tid}", track_id=tid, source_start=0.0, source_end=10.0, timeline_start=0.0)
        for tid in ("host", "guest")
    ]
    p.edit_decisions = [
        EditDecision(
            id="k",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.0,
            end=3.0,
            reason="nl:test",
            review_required=True,
            scope="track",
        )
    ]
    p.meta.workspace_dir = str(tmp_path)
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    for tid in ("host", "guest"):
        shutil.copyfile(sixty_second_silence_wav, raw / f"{tid}.wav")
    update_timeline_duration(p)
    ws = ProjectWorkspace.open(save_project(p))
    p = ws.project
    original = snapshot_from_project(p).model_dump(mode="json")
    assert EditService(ws).approve(["k"]) == 1
    record = p.editorial.edit_log[-1]
    assert record.params["scope"] == "track"
    guest_before = [c.model_dump() for c in clips_for_track(p, "guest")]
    _assert_restore_requires_history(p, record.id)
    assert [
        (c.source_start, c.source_end, c.timeline_start) for c in clips_for_track(p, "host")
    ] == [(0.0, 2.0, 0.0), (3.0, 10.0, 3.0)]
    HistoryService(ws).undo(expected_head_id=HistoryService(ws).status().head_id)
    assert snapshot_from_project(p).model_dump(mode="json") == original
    assert [
        (c.source_start, c.source_end, c.timeline_start) for c in clips_for_track(p, "host")
    ] == [(0.0, 10.0, 0.0)]
    assert [c.model_dump() for c in clips_for_track(p, "guest")] == guest_before
    assert p.timeline.duration_sec == pytest.approx(10.0)
    assert p.editorial.edit_log == []


def test_restore_brings_back_a_session_cut_across_a_late_joining_track() -> None:
    import pytest

    from podcast_mcp.edits.edit_log import apply_restores, list_applied_edits, plan_restores
    from podcast_mcp.engines.clips_ops import clips_for_track

    p = _project_with_two_clips()
    p.timeline.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=20.0)
    p.timeline.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=20.0),
        )
    )
    p.timeline.clips = [
        Clip(id="h", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        # Guest recorder joined 3 s late.
        Clip(id="g", track_id="guest", source_start=0.0, source_end=8.0, timeline_start=3.0),
    ]

    def spans() -> dict[str, list[tuple[float, float, float]]]:
        return {
            tid: [(c.source_start, c.source_end, c.timeline_start) for c in clips_for_track(p, tid)]
            for tid in ("host", "guest")
        }

    before = spans()
    ripple_cut(p, 1.0, 5.0, use_inaudible_opt=False)
    record = list_applied_edits(p)[-1]
    assert record.params["per_track_source"] == {
        "host": [pytest.approx(1.0), pytest.approx(5.0)],
        "guest": [pytest.approx(0.0), pytest.approx(2.0)],
    }
    assert spans() != before

    plans, conflicts = plan_restores(p, [record.id], defaults=load_defaults())
    assert conflicts == []
    apply_restores(p, plans, defaults=load_defaults())

    merged = {tid: [(rows[0][0], rows[-1][1], rows[0][2])] for tid, rows in spans().items()}
    assert merged == before
    assert p.editorial.edit_log == []


def test_applied_edit_source_clocks_still_bind_after_chained_edits() -> None:
    """Recorded clocks stay within the GUI's APPLIED_EDGE_EPS_SEC through ripple/split/trim/roll."""
    import re

    from podcast_mcp.edits.edit_log import list_applied_edits
    from podcast_mcp.edits.timeline_ops import roll_clip_join, split_clips_at
    from podcast_mcp.engines.clips_ops import clips_for_track
    from ripple_helpers import trim

    ticks_ts = (ROOT / "gui/web/src/timeline/appliedEditTicks.ts").read_text(encoding="utf-8")
    match = re.search(r"export const APPLIED_EDGE_EPS_SEC = ([\d.e-]+);", ticks_ts)
    assert match
    eps = float(match.group(1))

    p = _project_with_two_clips()
    p.timeline.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=60.0)
    p.timeline.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="b", track_id="host", source_start=10.0, source_end=20.0, timeline_start=10.0),
    ]
    ripple_cut(p, 2.1, 3.37, use_inaudible_opt=False)
    first = list_applied_edits(p)[-1]
    split_clips_at(p, 6.123, defaults=load_defaults())
    clips = clips_for_track(p, "host")
    trim(p, clips[-1].id, "out", 19.5)
    clips = clips_for_track(p, "host")
    roll_clip_join(p, clips[1].id, clips[2].id, 0.237, defaults=load_defaults())
    ripple_cut(p, 0.5, 1.1, use_inaudible_opt=False)

    pre, post = first.params["per_track_source"]["host"]
    clips = clips_for_track(p, "host")
    left = [c for c in clips if abs(c.source_end - pre) <= eps]
    right = [c for c in clips if abs(c.source_start - post) <= eps]
    assert len(left) == 1 and len(right) == 1
    assert abs(left[0].timeline_end - right[0].timeline_start) <= eps


def _edit_log_operations() -> set[str]:
    """Every literal ``operation=`` passed to an ``edit_log`` archive writer under ``src/``."""
    import ast

    writers = {"archive_timeline_op", "archive_decision"}
    ops: set[str] = set()
    for path in (ROOT / "src/podcast_mcp").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name not in writers:
                continue
            for kw in node.keywords:
                if kw.arg == "operation" and isinstance(kw.value, ast.Constant):
                    ops.add(str(kw.value.value))
    return ops


def test_every_edit_log_operation_has_an_applied_tick_case() -> None:
    """The GUI's ``recordAnchors`` names each server operation; none rides the default (#527)."""
    import re

    ticks_ts = (ROOT / "gui/web/src/timeline/appliedEditTicks.ts").read_text(encoding="utf-8")
    cases = set(re.findall(r'case "([a-z_]+)":', ticks_ts))
    ops = _edit_log_operations()
    assert {"ripple_delete", "approve_edits", "trim_clip_edge", "fill_with_room_tone"} <= ops
    assert ops - cases == set()


def test_history_diff_detects_clip_change() -> None:
    before = ProjectStateSnapshot(
        timeline={
            "clips": [
                {
                    "id": "a",
                    "track_id": "host",
                    "source_start": 0.0,
                    "source_end": 2.0,
                    "timeline_start": 0.0,
                    "fade_in_ms": 0,
                    "fade_out_ms": 0,
                    "join_in_mode": "fade",
                }
            ],
            "tracks": [],
        }
    )
    after = ProjectStateSnapshot(
        timeline={
            "clips": [
                {
                    "id": "a",
                    "track_id": "host",
                    "source_start": 0.0,
                    "source_end": 2.0,
                    "timeline_start": 0.0,
                    "fade_in_ms": 10,
                    "fade_out_ms": 0,
                    "join_in_mode": "fade",
                }
            ],
            "tracks": [],
        }
    )
    diff = diff_snapshots(before, after)
    assert diff["clips"]["changed"][0]["id"] == "a"


def test_meta_snapshot_round_trip() -> None:
    from podcast_mcp.models.project_format import (
        apply_editable_snapshot,
        snapshot_editable_state,
    )
    from podcast_mcp.project.object_store import MemoryObjects

    p = _project_with_two_clips()
    p.meta.ingest_alignment = {
        "host": SpeakerIngestAlignment(
            session_start_in_file_sec=1.5,
            content_align_sec=0.1,
            align_method="vad",
        )
    }
    snap, blobs = snapshot_editable_state(p)
    assert snap["meta"]["ingest_alignment"]["host"]["session_start_in_file_sec"] == 1.5
    p2 = EpisodeProject.create("other", "/tmp/other")
    apply_editable_snapshot(p2, snap, MemoryObjects(blobs))
    assert p2.meta.ingest_alignment is not None
    assert p2.meta.ingest_alignment["host"].session_start_in_file_sec == 1.5


def test_history_entry_operation_params() -> None:
    from podcast_mcp.project.history.manager import HistoryManager

    p = _project_with_two_clips()
    ws = p.workspace_path()
    ws.mkdir(parents=True, exist_ok=True)
    from podcast_mcp.project.store import ProjectStore

    store = ProjectStore(ws / "episode.sharecut")
    store.commit(p)
    mgr = HistoryManager(ProjectStore(ws / "episode.sharecut"))
    entry = mgr.record(
        p,
        "after ripple delete",
        force=True,
        operation="ripple_delete",
        params={"timeline_start": 1.0, "timeline_end": 2.0},
    )
    assert entry.operation == "ripple_delete"
    assert entry.params["timeline_start"] == 1.0


def test_render_status_report() -> None:
    from podcast_mcp.engines.render_status import render_status_report

    p = _project_with_two_clips()
    report = render_status_report(p, defaults=load_defaults())
    assert "tracks" in report
    assert "premix" in report
    assert report["needs_rerender"] is True


def test_render_status_report_with_premix(tmp_path) -> None:
    from podcast_mcp.engines.render_status import render_status_report

    p = EpisodeProject.create("gui_test2", str(tmp_path))
    base = _project_with_two_clips()
    p.timeline.tracks = base.timeline.tracks
    p.timeline.clips = base.timeline.clips
    premix = p.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(b"RIFF")
    report = render_status_report(p, defaults=load_defaults())
    assert report["premix"]["exists"] is True
    assert report["premix"]["size_bytes"] == 4


def test_render_status_reports_duration_mismatch(tmp_path, sample_wav) -> None:
    from podcast_mcp.engines.play_audit import write_stem_hash
    from podcast_mcp.engines.render_status import render_status_report
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    p = EpisodeProject.create("dur_mismatch", str(tmp_path))
    p.ensure_dirs()
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    stem = p.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(sample_wav.read_bytes())
    write_stem_hash(p, "host", defaults=load_defaults())
    premix = p.artifacts_dir() / "premix.wav"
    premix.write_bytes(b"RIFF")
    report = render_status_report(p, defaults=load_defaults())
    assert report["tracks"]["host"]["duration_mismatch"] is True
    assert report["tracks"]["host"]["stem_is_fresh"] is False
    assert report["needs_rerender"] is True


def test_history_diff_empty_and_out_of_range(minimal_project):
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import HistoryService

    ws = ProjectWorkspace.open(minimal_project)
    svc = HistoryService(ws)
    assert svc.diff().model_dump() == {
        "diff": {},
        "summary": [],
        "from_index": None,
        "to_index": None,
    }
    ws.record_snapshot("only", force=True)
    try:
        svc.diff(from_index=0, to_index=99)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for out-of-range diff")


def test_job_manager_mix_rebuild_until_lifecycle_and_expiry(minimal_project, tmp_path):
    import time

    from podcast_mcp.services.jobs.job import Job
    from podcast_mcp.services.jobs.manager import JobManager
    from podcast_mcp.services.jobs.mix_rebuild import MIX_REBUILD_MAX_SEC

    mgr = JobManager()
    assert mgr.mix_rebuild_until(minimal_project) is None

    other = tmp_path / "other.sharecut"
    other.write_text("{}")
    job = Job(
        id="j1",
        project_path=str(minimal_project.resolve()),
        kind="render_preview",
        status="running",
        started_wall_at=time.time(),
    )
    mgr._catalog._job = job
    until = mgr.mix_rebuild_until(minimal_project)
    assert until is not None and until > time.time()
    assert mgr.mix_rebuild_until(other) is None

    job.kind = "pipeline"
    assert mgr.mix_rebuild_until(minimal_project) is None
    job.kind = "render_preview"

    job.started_wall_at = time.time() - MIX_REBUILD_MAX_SEC - 1.0
    assert mgr.mix_rebuild_until(minimal_project) is None

    job.started_wall_at = time.time()
    for terminal in ("ok", "error", "cancelled"):
        job.status = terminal
        assert mgr.mix_rebuild_until(minimal_project) is None


def test_assembler_render_status_reflects_live_mix_rebuild_and_clears(minimal_project, monkeypatch):
    import threading
    import time

    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document_sync import projection_assembler as assembler
    from podcast_mcp.services.jobs import shared_job_manager

    jobs = shared_job_manager(reset=True)
    ws = ProjectWorkspace.open(minimal_project)
    idle = assembler.dump_project_projection(ws, projection="mix")["render_status"]["premix"]
    assert idle["rebuilding"] is False
    assert "rebuilding_until" not in idle
    idle_deps = assembler.projection_dependencies(ws)

    entered = threading.Event()
    release = threading.Event()

    def fake_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        entered.set()
        release.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview", fake_preview
    )
    job = jobs.start_render_preview(minimal_project)
    try:
        assert entered.wait(timeout=5)
        live = assembler.dump_project_projection(ws, projection="mix")["render_status"]["premix"]
        assert live["rebuilding"] is True
        assert live["rebuilding_until"] > time.time()
        assert assembler.projection_dependencies(ws) != idle_deps
    finally:
        release.set()
    jobs.wait(job, timeout=5)

    after = assembler.dump_project_projection(ws, projection="mix")["render_status"]["premix"]
    assert after["rebuilding"] is False
    assert "rebuilding_until" not in after
    assert assembler.projection_dependencies(ws) == idle_deps

    entered.clear()
    release.clear()

    def failing_preview(
        self, *, rerender=True, progress=None, cancel_check=None, defer_reconcile=False
    ):
        entered.set()
        release.wait(timeout=5)
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "podcast_mcp.services.pipeline.PipelineService.render_preview", failing_preview
    )
    bad = jobs.start_render_preview(minimal_project)
    try:
        assert entered.wait(timeout=5)
        assert (
            assembler.dump_project_projection(ws, projection="mix")["render_status"]["premix"][
                "rebuilding"
            ]
            is True
        )
    finally:
        release.set()
    jobs.wait(bad, timeout=5)
    assert (
        assembler.dump_project_projection(ws, projection="mix")["render_status"]["premix"][
            "rebuilding"
        ]
        is False
    )
