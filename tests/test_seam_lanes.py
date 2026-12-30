"""SeamLanes answers like a plain read of every clip and record, without one per past cut."""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from podcast_mcp.edits import ripple, seam_lanes
from podcast_mcp.edits.seam_lanes import SRC_EPS, SeamLanes
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    ReinsertClips,
    SourceEdge,
    Track,
    TrackRole,
    TrackSeam,
)
from podcast_mcp.services.document.edit_restore import applied_edits_with_restore


def _clip(cid: str, track: str, start: float, end: float, at: float, source: str | None) -> Clip:
    return Clip(
        id=cid,
        track_id=track,
        source_start=start,
        source_end=end,
        timeline_start=at,
        source_id=source,
    )


def _record(rid: str, seams: list[TrackSeam]) -> AppliedEditRecord:
    return AppliedEditRecord(
        id=rid,
        applied_at="2026-01-01T00:00:00+00:00",
        operation="ripple_delete",
        track_ids=[seam.track_id for seam in seams],
        inverse=ReinsertClips(duration_sec=0.5, tracks=seams),
    )


def _cut_episode(cuts: int) -> EpisodeProject:
    """Two lanes of one-second clips, each 0.5 s of source apart, with the record of every cut."""
    project = EpisodeProject.create("t", "/tmp/t")
    project.tracks = [Track(id=t, label=t, role=TrackRole.DIALOGUE) for t in ("a", "b")]
    project.clips = [
        _clip(f"{t}{i}", t, i * 1.5, i * 1.5 + 1, float(i), None)
        for t in ("a", "b")
        for i in range(cuts + 1)
    ]
    project.editorial.edit_log = [
        _record(
            f"alog_{i}",
            [
                TrackSeam(
                    track_id=t,
                    pre=SourceEdge(sec=i * 1.5 + 1),
                    post=SourceEdge(sec=(i + 1) * 1.5),
                    removed=[_clip(f"cut{t}{i}", t, i * 1.5 + 1, (i + 1) * 1.5, 0.0, None)],
                )
                for t in ("a", "b")
            ],
        )
        for i in range(cuts)
    ]
    return project


@pytest.mark.parametrize("cuts", [3, 40])
def test_every_past_cut_is_checked_with_one_read_of_each_lane(cuts, monkeypatch):
    project = _cut_episode(cuts)
    reads: list[str] = []
    read = seam_lanes.clips_for_track

    def counted(project, track_id):
        reads.append(track_id)
        return read(project, track_id)

    monkeypatch.setattr(seam_lanes, "clips_for_track", counted)
    listed = applied_edits_with_restore(
        SimpleNamespace(project=project), track_id=None, timeline_start=None, timeline_end=None
    )
    assert [r["restore"]["state"] for r in listed["records"]] == ["ready"] * cuts
    assert reads == ["a", "b"]


@pytest.mark.parametrize("params", [{}, {"segment_lanes": {"ads": True}}])
def test_every_past_cut_is_checked_with_one_read_of_the_segments(params, monkeypatch):
    project = _cut_episode(40)
    project.tracks.append(Track(id="ads", label="Ads", role=TrackRole.MUSIC))
    project.clips.append(_clip("ad", "ads", 0.0, 5.0, 60.0, f"{ripple.SEGMENT_SOURCE_PREFIX}ad"))
    for record in project.editorial.edit_log:
        record.params = dict(params)
    reads: list[str] = []

    def counted(name, read):
        def call(project):
            reads.append(name)
            return read(project)

        for module in (ripple, seam_lanes):
            monkeypatch.setattr(module, name, call)

    counted("segment_lanes", ripple.segment_lanes)
    counted("talk_spans", ripple.talk_spans)
    listed = applied_edits_with_restore(
        SimpleNamespace(project=project), track_id=None, timeline_start=None, timeline_end=None
    )
    assert [r["restore"]["state"] for r in listed["records"]] == ["ready"] * 40
    assert reads.count("segment_lanes") == 1
    assert reads.count("talk_spans") <= 2


def _near(rng: random.Random, sec: float) -> float:
    return sec + rng.choice([0.0, 0.5, -0.5, 1.0, -1.0, 1.5, -1.5, 3.0]) * SRC_EPS


@pytest.mark.parametrize("seed", range(6))
def test_lookups_match_a_plain_read(seed):
    rng = random.Random(seed)
    project = EpisodeProject.create("t", "/tmp/t")
    project.tracks = [Track(id="a", label="a", role=TrackRole.DIALOGUE)]
    secs = [float(i) for i in range(6)]

    def piece(cid: str) -> Clip:
        start, end = sorted(rng.sample(secs, 2))
        at = rng.choice(secs)
        return _clip(
            cid, "a", _near(rng, start) + 1, _near(rng, end) + 1, at, rng.choice([None, "s"])
        )

    project.clips = [piece(f"c{i}") for i in range(40)]
    log = [
        _record(f"r{i}", [TrackSeam(track_id="a", removed=[piece(f"p{i}{k}") for k in range(2)])])
        for i in range(20)
    ]
    project.editorial.edit_log = log
    lanes = SeamLanes(project)
    in_order = sorted(project.clips, key=lambda c: c.timeline_start)
    skip = {c.id for c in rng.sample(project.clips, 10)}
    for _ in range(200):
        edge = SourceEdge(source_id=rng.choice([None, "s"]), sec=_near(rng, rng.choice(secs)) + 1)
        for side in ("source_start", "source_end"):
            expected = next(
                (
                    c
                    for c in in_order
                    if c.id not in skip
                    and c.source_id == edge.source_id
                    and abs(getattr(c, side) - edge.sec) <= SRC_EPS
                ),
                None,
            )
            assert lanes.find("a", edge, side, skip=skip) is expected
        assert lanes.blockers("r3", "a", edge) == tuple(
            r.id
            for r in log[4:]  # after r3
            if any(
                p.source_id == edge.source_id
                and p.source_start - SRC_EPS <= edge.sec <= p.source_end + SRC_EPS
                for p in r.inverse.tracks[0].removed
            )
        )
        start, end = sorted(rng.choices(secs, k=2))
        assert lanes.overlapping("a", start, end) == [
            c for c in in_order if c.timeline_start < end and c.timeline_end > start < end
        ]
    assert lanes.blockers("r3", "gone", SourceEdge(sec=1.0)) == ()
    assert lanes.find("gone", SourceEdge(sec=1.0), "source_end") is None
