"""A lane of more joined clips than Python's recursion limit is measured and cut like a short one."""

from __future__ import annotations

import sys
import wave
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.engines import track_evidence
from podcast_mcp.engines.audio import (
    At,
    Audio,
    CrossfadeAudio,
    MaskAudio,
    MixAudio,
    SequenceAudio,
    SilenceAudio,
    SourceAudio,
    VarispeedAudio,
    placed_sources,
    tree_nodes,
)
from podcast_mcp.engines.audio_eval import ArrayReader, _rereads_earlier_source, plan_audio
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
)

CLIPS = sys.getrecursionlimit() + 200
RATE = 8000
STEP = 0.01


def _leaf(n: int, path: str = "/a") -> SourceAudio:
    return SourceAudio(Path(path), n * STEP, (n + 1) * STEP)


def _nested(*, overlap: float) -> Audio:
    """The tree a lane's joins build: every clip after the first wraps all those before it."""
    lane: Audio = _leaf(0)
    for n in range(1, CLIPS):
        if overlap:
            lane = CrossfadeAudio(lane, _leaf(n), overlap)
        else:
            lane = SequenceAudio(lane, (_leaf(n),))
    return lane


@pytest.mark.parametrize("overlap", [0.0, 0.002])
def test_a_long_lane_is_placed_and_read_clip_by_clip(overlap: float) -> None:
    lane = _nested(overlap=overlap)
    placed = placed_sources(lane, crossfade_curve="tri")
    assert [leaf.source for leaf in placed] == [_leaf(n) for n in range(CLIPS)]
    assert placed[-1].timeline_start == pytest.approx((CLIPS - 1) * (STEP - overlap))

    level = np.ones(round(CLIPS * STEP * RATE) + 1, dtype=np.float32)
    piece = plan_audio(
        lane, crossfade_curve="tri", reader=lambda _path: ArrayReader(level), sample_rate=RATE
    )
    assert piece is not None
    assert piece.size == round((CLIPS * STEP - (CLIPS - 1) * overlap) * RATE)
    # Two linear ramps over one level add up to it, so a join lost or read twice shows.
    np.testing.assert_allclose(piece.read(0, piece.size), 1.0, atol=1e-6)
    middle = piece.size // 2
    np.testing.assert_array_equal(
        piece.read(middle, middle + 500), piece.read(0, piece.size)[middle : middle + 500]
    )


def test_a_crossfade_longer_than_the_clip_before_reaches_the_ones_before_that() -> None:
    signal = np.arange(1, 4001, dtype=np.float32)
    first, short, last = (
        SourceAudio(Path("/a"), a, b) for a, b in ((0, 0.1), (0.2, 0.202), (0.3, 0.4))
    )
    lane = CrossfadeAudio(SequenceAudio(first, (short,)), last, 0.01)
    piece = plan_audio(
        lane, crossfade_curve="tri", reader=lambda _path: ArrayReader(signal), sample_rate=RATE
    )
    assert piece is not None
    before = np.concatenate([signal[0:800], signal[1600:1616]])
    rise = np.arange(80, dtype=np.float32) / 80
    seam = before[-80:] * (1.0 - rise) + signal[2400:2480] * rise
    expected = np.concatenate([before[:-80], seam, signal[2480:3200]])
    np.testing.assert_array_equal(piece.read(0, piece.size), expected)
    for start in (0, 700, 735, 740, 805, 815):
        np.testing.assert_array_equal(piece.read(start, start + 9), expected[start : start + 9])


class _CountedLeaf(SourceAudio):
    looks = 0

    def __getattribute__(self, name: str) -> object:
        if name == "src_start":
            _CountedLeaf.looks += 1
        return super().__getattribute__(name)


def test_a_long_crossfaded_lane_looks_at_each_clip_a_few_times() -> None:
    lane: Audio = _leaf(0)
    for n in range(1, CLIPS):
        lane = CrossfadeAudio(lane, _CountedLeaf(Path("/a"), n * STEP, (n + 1) * STEP), 0.002)
    _CountedLeaf.looks = 0
    assert not _rereads_earlier_source(lane)
    assert 0 < _CountedLeaf.looks <= 4 * CLIPS


@pytest.mark.parametrize(
    ("audio", "rereads"),
    [
        (CrossfadeAudio(_leaf(0), _leaf(1), 0.002), False),
        (CrossfadeAudio(_leaf(1), _leaf(1), 0.002), True),
        (CrossfadeAudio(_leaf(1), _leaf(0), 0.002), True),
        (CrossfadeAudio(_leaf(1), _leaf(0, "/b"), 0.002), False),
        (SequenceAudio(_leaf(1), (_leaf(0),)), False),
        # The latest start on the left meets the earliest on the right, wherever each sits.
        (
            CrossfadeAudio(
                SequenceAudio(_leaf(5), (SilenceAudio(1.0), _leaf(1))),
                MixAudio(At(0.0, _leaf(9)), (At(0.0, _leaf(4)),)),
                0.002,
            ),
            True,
        ),
        (
            CrossfadeAudio(
                CrossfadeAudio(_leaf(1), _leaf(8, "/b"), 0.002),
                VarispeedAudio(SequenceAudio(_leaf(2), (_leaf(7, "/b"),)), 1.0, STEP),
                0.002,
            ),
            True,
        ),
        (
            SequenceAudio(
                CrossfadeAudio(_leaf(4), _leaf(5), 0.002),
                (CrossfadeAudio(_leaf(1), _leaf(2), 0.002),),
            ),
            False,
        ),
    ],
)
def test_a_crossfade_back_into_the_same_file_is_left_to_the_render(
    audio: Audio, rereads: bool
) -> None:
    assert _rereads_earlier_source(audio) is rereads


def test_two_long_lanes_share_evidence_only_when_they_are_the_same() -> None:
    def key(lane: Audio) -> track_evidence.EvidenceKey:
        return track_evidence.EvidenceKey(lane, "tri", ())

    lane = _nested(overlap=0.0)
    assert key(lane) == key(_nested(overlap=0.0))
    assert len({key(lane), key(_nested(overlap=0.0)), key(_nested(overlap=0.002))}) == 2
    assert key(lane) != track_evidence.EvidenceKey(lane, "qsin", ())


def test_every_difference_between_two_trees_shows_in_their_nodes() -> None:
    a, b, c = (_leaf(n) for n in range(3))
    trees: list[Audio] = [
        a,
        replace(a, gain_db=1.0),
        SilenceAudio(1.0),
        SequenceAudio(a, (b, c)),
        SequenceAudio(SequenceAudio(a, (b,)), (c,)),
        SequenceAudio(a, (SequenceAudio(b, (c,)),)),
        CrossfadeAudio(a, b, 0.01),
        CrossfadeAudio(a, b, 0.02),
        MixAudio(At(0.0, a), (At(1.0, b),)),
        MixAudio(At(0.0, a), (At(2.0, b),)),
        MaskAudio(a, 0.0, ((0.0, 1.0),)),
        MaskAudio(a, 0.0, ((0.0, 2.0),)),
        VarispeedAudio(a, 1.0001, 1.0),
        VarispeedAudio(a, 1.0002, 1.0),
    ]
    for tree in trees:
        assert [tree_nodes(tree) == tree_nodes(other) for other in trees] == [
            tree == other for other in trees
        ]


def test_a_cut_is_approved_on_a_long_lane(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    raw = project.workspace_path() / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    seconds = CLIPS * 0.2 + 1
    noise = np.random.default_rng(6503).normal(0, 3000, round(seconds * RATE)).astype("<i2")
    with wave.open(str(raw / "host.wav"), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(noise.tobytes())
    project.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds),
        )
    ]
    # Every other clip starts 10 ms further on, so no two are one recording played through.
    project.clips = [
        Clip(
            id=f"c{n}",
            track_id="host",
            source_start=round(0.2 * n + 0.01 * (n % 2), 3),
            source_end=round(0.2 * n + 0.2 + 0.01 * (n % 2), 3),
            timeline_start=round(0.2 * n, 3),
        )
        for n in range(CLIPS)
    ]
    project.edit_decisions = [
        EditDecision(
            id="cut",
            type=EditDecisionType.REMOVE,
            track_id="host",
            start=21.45,
            end=21.55,
            timebase="source",
            applied=False,
        )
    ]
    defaults = load_defaults()
    assert track_evidence.rms(project, "host", defaults).samples.size == pytest.approx(
        CLIPS * 0.2 * RATE, abs=RATE
    )
    approve_edits(project, ["cut"], defaults=defaults)
    assert len(project.clips) == CLIPS + 1
