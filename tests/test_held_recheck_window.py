"""Approve all checks again each cut whose check read a held cut, by the verdict cache's own
window, so one pass of the propose check lists every hold (#2360, #1958)."""

from __future__ import annotations

import wave
from collections import Counter
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import (
    cut_application,
    cut_offers,
    cut_prefix,
    cut_source_remove,
    verdict_cache,
)
from podcast_mcp.edits.cut_inspect import source_cut_placement
from podcast_mcp.edits.decisions import HeldEdit, _source_extents
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from source_review_helpers import _cut

pytestmark = [pytest.mark.refine_gate, pytest.mark.agent_review_required]

SECONDS = 40


def _project(tmp_path: Path, *cuts) -> EpisodeProject:
    """A silent host track with a hole at 1.4 s, so a cut over it is held."""
    path = tmp_path / "raw" / "host.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"\0\0" * 16_000 * SECONDS)
    project = EpisodeProject.create("held recheck", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(
                path="raw/host.wav", duration_sec=SECONDS, sample_rate=16_000, channels=1
            ),
        )
    ]
    project.clips = [
        Clip(id="early", track_id="host", source_start=0, source_end=1.4, timeline_start=0),
        Clip(id="late", track_id="host", source_start=1.42, source_end=SECONDS, timeline_start=1.4),
    ]
    project.timeline.duration_sec = SECONDS - 0.02
    project.edit_decisions = list(cuts)
    return project


def _workspace(project: EpisodeProject) -> ProjectWorkspace:
    REFINE_GATE.mark_done(project, notes="Known synthetic transcript fixture; no real-project test")
    return ProjectWorkspace.open(save_project(project))


def _patch_source_remove(monkeypatch, spy) -> None:
    for module in (cut_source_remove, cut_application, cut_prefix, cut_offers):
        monkeypatch.setattr(module, "_apply_source_remove", spy)


def _approve_all(project: EpisodeProject, monkeypatch) -> tuple[int, list[str], Counter[str]]:
    """Approve all on ``project`` in memory: how many applied, which were held, runs per cut."""
    real = cut_source_remove._apply_source_remove
    runs: Counter[str] = Counter()

    def spy(project, edit, **kwargs):
        runs[edit.id] += 1
        return real(project, edit, **kwargs)

    _patch_source_remove(monkeypatch, spy)
    held: list[HeldEdit] = []
    ids = [e.id for e in project.edit_decisions]
    count = cut_application.approve_edits(project, ids, defaults=load_defaults(), held_out=held)
    return count, [h.edit_id for h in held], runs


def test_a_hold_outside_every_window_reruns_nothing(tmp_path, monkeypatch):
    project = _project(
        tmp_path, _cut("ok-a", 20, 20.4), _cut("held", 1.2, 1.6), _cut("ok-b", 30, 30.4)
    )

    assert _approve_all(project, monkeypatch) == (2, ["held"], {"held": 1, "ok-a": 1, "ok-b": 1})


@pytest.mark.parametrize("marks, ok_b_runs", [(24, 1), (0, 2)])
def test_a_hold_inside_a_window_reruns_the_cut_that_read_it(
    tmp_path, monkeypatch, marks, ok_b_runs
):
    # ok-a sits 1.4 s from the held cut: further than "right beside" (0.5 s), so the old rule
    # kept its verdict, though its check read the held cut as removed. The pass resumes at
    # ok-a, so ok-b, applied before it, is not checked again unless no mark was kept.
    monkeypatch.setattr(cut_application, "_RESUME_MARKS", marks)
    project = _project(
        tmp_path, _cut("ok-a", 3, 3.4), _cut("held", 1.2, 1.6), _cut("ok-b", 30, 30.4)
    )

    count, held, runs = _approve_all(project, monkeypatch)

    assert (count, held) == (2, ["held"])
    assert runs == {"held": 1, "ok-a": 2, "ok-b": ok_b_runs}


@pytest.mark.parametrize(
    "cuts",
    [
        # ok-a read the held cut: the pass resumes at ok-a.
        (("ok-a", 3, 3.4), ("held", 1.2, 1.6), ("ok-b", 30, 30.4)),
        # lean sits right beside the held cut: it is checked again, then waits with it.
        (("lean", 1.7, 2.0), ("held", 1.2, 1.6), ("ok-b", 30, 30.4)),
    ],
)
def test_a_resumed_pass_leaves_what_a_replayed_pass_leaves(tmp_path, monkeypatch, cuts):
    def approved(marks: int) -> tuple:
        monkeypatch.setattr(cut_application, "_RESUME_MARKS", marks)
        project = _project(tmp_path / str(marks), *(_cut(*c) for c in cuts))
        count, held, runs = _approve_all(project, monkeypatch)
        clips = [
            (c.track_id, c.source_start, c.source_end, c.timeline_start) for c in project.clips
        ]
        log = [(r.decision_ids, r.operation) for r in project.editorial.edit_log]
        return count, held, runs["ok-b"], clips, [e.id for e in project.edit_decisions], log

    resumed, replayed = approved(24), approved(0)
    assert resumed[2] == 1
    assert resumed[:2] + resumed[3:] == replayed[:2] + replayed[3:]


def test_the_propose_check_lists_every_hold_in_one_pass(tmp_path, monkeypatch):
    ws = _workspace(
        _project(tmp_path, _cut("ok-a", 3, 3.4), _cut("held", 1.2, 1.6), _cut("ok-b", 30, 30.4))
    )
    real = EditService.held_by_checks
    calls: list[list[str]] = []

    def spy(self, ids=None):
        calls.append(list(ids))
        return real(self, ids)

    monkeypatch.setattr(EditService, "held_by_checks", spy)
    service = EditService(ws)

    reasons, checked = service.check_proposed(["ok-a", "held", "ok-b"])
    assert checked
    assert list(reasons) == ["held"]
    assert calls == [["ok-a", "held", "ok-b"]]

    # Verify mode approves the rest too, and finds nothing more.
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")
    calls.clear()
    assert service.check_proposed(["ok-a", "held", "ok-b"]) == (reasons, True)
    assert calls == [["ok-a", "held", "ok-b"], ["ok-a", "ok-b"]]


def test_verify_mode_fails_when_approving_the_rest_holds_more(tmp_path, monkeypatch):
    ws = _workspace(_project(tmp_path, _cut("a", 20, 20.4), _cut("b", 30, 30.4)))

    def listing(self, ids=None):
        return [HeldEdit(ids[0], "cut", "held for the test")], []

    monkeypatch.setattr(EditService, "held_by_checks", listing)
    monkeypatch.setenv(verdict_cache.VERIFY_ENV, "1")

    with pytest.raises(AssertionError, match="#2360"):
        EditService(ws).check_proposed(["a", "b"])


@pytest.mark.parametrize(
    "other", [(20.6, 21.0), (24.0, 24.4), (26.2, 26.6), (27.5, 27.9), (35, 36)]
)
def test_the_cuts_a_check_reads_are_the_ones_its_key_hashes(tmp_path, other):
    edit, neighbour = _cut("cut", 20, 20.4), _cut("other", *other)
    far = _cut("far", 38, 38.4)
    project = _project(tmp_path, edit, neighbour, far)
    defaults = load_defaults()
    batch = _source_extents([edit, neighbour, far])
    span = source_cut_placement(project, edit)[1]

    def key(*ids: str) -> str | None:
        return verdict_cache.verdict_key(
            project,
            edit,
            defaults=defaults,
            manual=False,
            batch=tuple(batch[i] for i in ids),
            span=span,
            base_profile="test-base",
        )

    read = verdict_cache.batch_cuts_read(project, edit, span, defaults, batch)
    assert read is not None
    whole = key("cut", "other", "far")
    assert whole is not None
    assert ("other" in read) == (key("cut", "far") != whole)
    assert ("far" in read) == (key("cut", "other") != whole)
    assert "cut" not in read


def test_source_remove_spy_intercepts_cut_source_remove_and_siblings(tmp_path, monkeypatch):
    project = _project(
        tmp_path, _cut("ok-a", 20, 20.4), _cut("held", 1.2, 1.6), _cut("ok-b", 30, 30.4)
    )
    real = cut_source_remove._apply_source_remove
    runs: Counter[str] = Counter()

    def spy(proj, edit, **kwargs):
        runs[edit.id] += 1
        return real(proj, edit, **kwargs)

    _patch_source_remove(monkeypatch, spy)
    monkeypatch.setenv(verdict_cache.ENABLE_ENV, "1")
    defaults = load_defaults()

    checked = cut_source_remove.precompute_verdicts(
        project, [e.id for e in project.edit_decisions], defaults=defaults
    )
    assert checked == 3
    assert runs == {"ok-b": 1, "held": 1, "ok-a": 1}

    cut_offers.assess_offer(project, project.edit_decisions[0], defaults=defaults)
    assert runs["ok-a"] == 2

    held: list[HeldEdit] = []
    applied = cut_application.approve_edits(
        project, [e.id for e in project.edit_decisions], defaults=defaults, held_out=held
    )
    assert applied == 2
    assert [h.edit_id for h in held] == ["held"]
    assert runs == {"ok-b": 2, "held": 2, "ok-a": 3}


def test_batch_cuts_read_randomized_parity_against_brute_force(tmp_path: Path) -> None:
    import random

    from podcast_mcp.edits.cut_speech import (
        LaneSourceExtent,
        RecordingSourceExtent,
        _chosen_on_timeline,
    )
    from podcast_mcp.engines.session_timeline import SessionTimeline
    from podcast_mcp.models import SourceRecording
    from podcast_mcp.models.clip_timing import ClipTiming, TimingStep

    defaults = load_defaults()
    rng = random.Random(7426)

    for seed in range(25):
        ws = tmp_path / f"case_{seed}"
        raw = ws / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for name in ("host", "guest", "alt"):
            (raw / f"{name}.wav").write_bytes(b"\0\0" * 100)
        proj = EpisodeProject.create(f"parity-{seed}", str(ws))
        proj.tracks = [
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=200.0),
            ),
            Track(
                id="guest",
                label="Guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/guest.wav", duration_sec=200.0),
            ),
            Track(
                id="unclipped",
                label="Unclipped",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/alt.wav", duration_sec=200.0),
            ),
        ]
        proj.sources = [
            SourceRecording(id="s_host", path="raw/host.wav", duration_sec=200.0),
            SourceRecording(id="s_guest", path="raw/guest.wav", duration_sec=200.0),
            SourceRecording(id="s_alt", path="raw/alt.wav", duration_sec=200.0),
        ]
        # Include non-monotonic placements, moved clip (origin != track_id), and ClipTiming.
        proj.clips = [
            Clip(
                id="h1",
                track_id="host",
                source_id="s_host",
                source_start=40.0,
                source_end=60.0,
                timeline_start=0.0,
            ),
            Clip(
                id="h2",
                track_id="host",
                source_id="s_host",
                source_start=5.0,
                source_end=25.0,
                timeline_start=20.0,
                timing=ClipTiming(
                    steps=[TimingStep(at=15.0, delta_sec=1.5)],
                    drift_ppm=250.0,
                ),
            ),
            Clip(
                id="h3",
                track_id="host",
                source_id=None,
                source_start=70.0,
                source_end=90.0,
                timeline_start=45.0,
            ),
            # Moved clip: plays s_host on guest track (origin == "host" != "guest")
            Clip(
                id="moved",
                track_id="guest",
                source_id="s_host",
                source_start=100.0,
                source_end=120.0,
                timeline_start=10.0,
            ),
            Clip(
                id="g1",
                track_id="guest",
                source_id="s_guest",
                source_start=0.0,
                source_end=30.0,
                timeline_start=32.0,
            ),
        ]
        edit = _cut("target", 45.0, 46.0)
        span = (5.0, 6.0)
        reach = verdict_cache.check_reach_sec(proj, edit, span, defaults)
        lo, hi = span[0] - reach, span[1] + reach

        batch: dict[str, LaneSourceExtent | RecordingSourceExtent] = {
            "target": _source_extents([edit])["target"]
        }
        # Deterministic boundary touches around mapped edges + random extents
        boundary_points = [0.0, 5.0, 15.0, 25.0, 40.0, 45.0, 51.0, 60.0, 70.0, 100.0, 110.0]
        for idx, pt in enumerate(boundary_points):
            for delta in (-1e-6, 0.0, 1e-6):
                tid = rng.choice(["host", "guest", "unclipped", "missing"])
                sid = rng.choice([None, "s_host", "s_guest", "s_alt"])
                if (idx + int(delta * 1e6)) % 2 == 0:
                    batch[f"b_{idx}_{delta}"] = LaneSourceExtent(tid, pt + delta - 0.3, pt + delta)
                else:
                    batch[f"b_{idx}_{delta}"] = RecordingSourceExtent(
                        tid, pt + delta, pt + delta + 0.3, sid
                    )
        for k in range(30):
            tid = rng.choice(["host", "guest", "unclipped", "missing"])
            s0 = rng.uniform(-2.0, 125.0)
            s1 = s0 + rng.uniform(0.0, 8.0)
            if k % 2 == 0:
                batch[f"r_{k}"] = LaneSourceExtent(tid, s0, s1)
            else:
                batch[f"r_{k}"] = RecordingSourceExtent(
                    tid, s0, s1, rng.choice([None, "s_host", "s_guest", "s_alt"])
                )
        # Duplicate extent under distinct id
        batch["dup_copy"] = batch["r_0"]

        got = verdict_cache.batch_cuts_read(proj, edit, span, defaults, batch)
        tl = SessionTimeline(proj)
        expected = frozenset(
            cid
            for cid, ext in batch.items()
            if cid != edit.id and _chosen_on_timeline(proj, ext.track_id, (ext,), lo, hi, tl)
        )
        assert got == expected


def test_batch_cuts_read_preserves_ulp_clip_end_and_merge_eps_seam_bridge(tmp_path: Path) -> None:
    from podcast_mcp.edits.cut_speech import LaneSourceExtent, _chosen_on_timeline
    from podcast_mcp.edits.verdict_cache_inputs import chosen_by_track_in_window
    from podcast_mcp.models import SourceRecording

    defaults = load_defaults()
    raw = tmp_path / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "host.wav").write_bytes(b"\0\0" * 100)
    proj = EpisodeProject.create("ulp-edge", str(tmp_path))
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=40.0),
        )
    ]
    proj.sources = [SourceRecording(id="s_host", path="raw/host.wav", duration_sec=40.0)]
    # Case 1: 1-ULP clip-end overshoot in _map_source_span: (0.1 + (4.1 - 0.3)) + (8.01 - 4.1) > 7.81
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="s_host",
            source_start=0.3,
            source_end=8.01,
            timeline_start=0.1,
        )
    ]
    e1 = _cut("e1", 4.1, 8.01)
    e2 = _cut("e2", 14.0, 14.5)
    reach = verdict_cache.check_reach_sec(proj, e2, (e2.start, e2.end), defaults)
    span2 = (7.81 + reach, 7.81 + reach + 0.5)
    batch = _source_extents([e1, e2])
    assert verdict_cache.batch_cuts_read(proj, e2, span2, defaults, batch) == frozenset({"e1"})
    payload_batch = chosen_by_track_in_window(
        proj, ["host"], [batch["e1"]], 7.81, 7.81 + reach + 1.0, _chosen_on_timeline
    )
    assert payload_batch == {
        "host": _chosen_on_timeline(proj, "host", [batch["e1"]], 7.81, 7.81 + reach + 1.0)
    }

    # Case 2: <= _MERGE_EPS (1e-6) gap bridged by _map_source_span inside [5.0000002, 5.0000006)
    proj.clips = [
        Clip(
            id="g_left",
            track_id="host",
            source_id="s_host",
            source_start=4.0,
            source_end=5.0,
            timeline_start=4.0,
        ),
        Clip(
            id="g_right",
            track_id="host",
            source_id="s_host",
            source_start=5.0000008,
            source_end=6.0000008,
            timeline_start=5.0000008,
        ),
    ]
    seam_ext = LaneSourceExtent("host", 4.0, 6.0)
    seam_lo, seam_hi = 5.0000002, 5.0000006
    got_bridge = chosen_by_track_in_window(
        proj, ["host"], [seam_ext], seam_lo, seam_hi, _chosen_on_timeline
    )
    assert got_bridge == {"host": [(seam_lo, seam_hi)]}
    assert got_bridge == {"host": _chosen_on_timeline(proj, "host", [seam_ext], seam_lo, seam_hi)}
