"""A pause trim a proposal makes is one approval accepts, whatever the intensity (#1449).

Proposing reads the sounds in the paced span and approving reads the sounds in the
trimmed span; each read opens its own window, and a sound's edges must not depend on
which window read them.
"""

from __future__ import annotations

import gc
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.edits.cut_application import CutIntent, approve_edits
from podcast_mcp.edits.cut_proof import shared_source_audio_caches
from podcast_mcp.edits.pending_ops import HeldEdit
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.session_corridor import SOUND_EDGE_TOL_SEC
from podcast_mcp.edits.sound_window import BLOCKS
from podcast_mcp.edits.tighten import propose, propose_tighten_edits
from podcast_mcp.edits.tighten_intensity import with_tighten_intensity
from podcast_mcp.edits.transcript_cuts import cut_words
from test_tighten_shift_invariance import SYNTH_RATE, _project, _scene

SCENES = [(15, "aggressive"), (8, "aggressive"), (8, "medium"), (15, "medium")]
SINGLES = [(106, "aggressive"), (106, "medium"), (105, "aggressive"), (8, "aggressive")]


def _defaults() -> dict[str, Any]:
    return {
        "tighten": {"edit_mode": "ripple", "filler_words": ["um", "uh"], "discourse_markers": []}
    }


@pytest.mark.parametrize(("seed", "intensity"), SINGLES)
def test_approving_one_proposed_pause_trim_alone_is_not_refused_for_its_air(
    tmp_path: Path, seed: int, intensity: str
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    defaults = _defaults()
    proposal = propose_tighten_edits(project, defaults, intensity=intensity)
    ids = [d.id for d in proposal.decisions if (d.reason or "").startswith("pause:")]
    assert ids
    refused = []
    for edit_id in ids:
        held: list[HeldEdit] = []
        approve_edits(
            project.model_copy(deep=True),
            [edit_id],
            defaults=with_tighten_intensity(defaults, intensity),
            held_out=held,
        )
        refused += [(h.edit_id, h.code) for h in held if "air" in f"{h.code} {h.reason}"]
    assert not refused, refused


@pytest.mark.parametrize(("seed", "intensity"), SCENES)
def test_approval_does_not_refuse_a_proposed_pause_trim_for_its_air(
    tmp_path: Path, seed: int, intensity: str
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    defaults = _defaults()
    proposal = propose_tighten_edits(project, defaults, intensity=intensity)
    ids = [d.id for d in proposal.decisions if (d.reason or "").startswith("pause:")]
    assert ids
    held: list[HeldEdit] = []
    approve_edits(project, ids, defaults=with_tighten_intensity(defaults, intensity), held_out=held)
    refused = [(h.edit_id, h.code, h.reason) for h in held if "air" in f"{h.code} {h.reason}"]
    assert not refused, refused


def test_a_sound_edge_reads_the_same_from_any_window_in_its_gap(tmp_path: Path) -> None:
    scene = _scene(5, 40.0)
    project = _project(tmp_path / "p", scene, shift_sec=0.0, rate=SYNTH_RATE)
    air = SessionAir(project, audio_caches=shared_source_audio_caches(project))
    ends = sorted(end for _samples, words in scene.values() for _text, _start, end in words)
    rng = np.random.default_rng(1)
    broad = air.sounds_in(1.0, 37.0)
    assert isinstance(broad, list) and len(broad) > 10
    worst, compared = 0.0, 0
    for sound in broad:
        for edge, side in ((sound.lo, "lo"), (sound.hi, "hi")):
            before = max((e for e in ends if e <= edge), default=0.0)
            after = min((e for e in ends if e > edge), default=edge + 1.0)
            first, last = before + 0.011, min(after, edge + 0.3) - 0.011
            reads = []
            for _ in range(25 if first < last else 0):
                a = rng.uniform(first, last)
                got = air.sounds_in(a, a + rng.uniform(0.05, 0.5))
                assert isinstance(got, list)
                reads += [
                    getattr(x, side)
                    for x in got
                    if abs(x.lo - sound.lo) < 0.02 and abs(x.hi - sound.hi) < 0.02
                ]
            if len(reads) > 1:
                worst, compared = max(worst, max(reads) - min(reads)), compared + 1
    assert compared > 20
    assert worst < 0.0001, worst


@pytest.mark.parametrize("seed", [5, 106])
def test_a_sound_edge_reads_the_same_from_any_window_whatever_words_it_spans(
    tmp_path: Path, seed: int
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 40.0), shift_sec=0.0, rate=SYNTH_RATE)
    air = SessionAir(project, audio_caches=shared_source_audio_caches(project))
    rng = np.random.default_rng(seed)
    broad = air.sounds_in(1.0, 37.0)
    assert isinstance(broad, list) and len(broad) > 10
    worst, compared = 0.0, 0
    for sound in broad:
        for edge, side in ((sound.lo, "lo"), (sound.hi, "hi")):
            reads = []
            for _ in range(25):
                a = edge + rng.uniform(-3.0, 0.3)
                b = (
                    edge + rng.uniform(0.05, 3.0)
                    if rng.random() < 0.5
                    else a + rng.uniform(0.05, 0.5)
                )
                if b <= a or edge < a - 0.4 or edge > b + 0.4:
                    continue
                got = air.sounds_in(a, b)
                assert isinstance(got, list)
                reads += [
                    getattr(x, side)
                    for x in got
                    if abs(x.lo - sound.lo) < 0.05 and abs(x.hi - sound.hi) < 0.05
                ]
            if len(reads) > 1:
                worst, compared = max(worst, max(reads) - min(reads)), compared + 1
    assert compared > 40
    assert worst < SOUND_EDGE_TOL_SEC, worst


def test_a_tighten_run_that_raises_still_gives_its_blocks_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "p", _scene(8, 50.0), shift_sec=0.0, rate=SYNTH_RATE)

    gc.collect()
    before = BLOCKS.bytes

    def fail(*args: object, **kwargs: object) -> None:
        assert BLOCKS.bytes > 0
        raise RuntimeError("apply failed")

    monkeypatch.setattr(propose, "_apply_and_coalesce_cuts", fail)
    with pytest.raises(RuntimeError, match="apply failed"):
        propose_tighten_edits(project, _defaults(), intensity="aggressive")
    assert BLOCKS.bytes <= before


def _first_word_edits() -> dict[str, Any]:
    def cut(project: Any, track: str, cfg: Any) -> None:
        made = cut_words(project, track, 0, 0, defaults=cfg)
        approve_edits(
            project, [made.id], defaults=cfg, application_intent=CutIntent.HUMAN_BOUNDARIES
        )

    def retime(project: Any, track: str, cfg: Any) -> None:
        (transcript,) = [t for t in project.transcripts if t.track_id == track]
        transcript.words[0].end += 0.0073

    def retime_late(project: Any, track: str, cfg: Any) -> None:
        (transcript,) = [t for t in project.transcripts if t.track_id == track]
        transcript.words[0].end += 0.0075

    def drop(project: Any, track: str, cfg: Any) -> None:
        (transcript,) = [t for t in project.transcripts if t.track_id == track]
        transcript.words.pop(0)

    return {"cut": cut, "retime": retime, "retime_late": retime_late, "drop": drop}


@pytest.mark.parametrize(
    ("seed", "track", "edit"),
    [
        (seed, track, edit)
        for seed, track in [(15, "guest"), (31, "host"), (105, "guest")]
        for edit in ["cut", "retime", "drop"]
    ]
    + [(16, "host", "retime"), (16, "host", "retime_late")],
)
def test_a_pause_trim_is_approved_after_the_first_word_of_a_track_is_edited(
    tmp_path: Path, seed: int, track: str, edit: str
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    defaults = _defaults()
    proposal = propose_tighten_edits(project, defaults, intensity="aggressive")
    ids = [d.id for d in proposal.decisions if (d.reason or "").startswith("pause:")]
    cfg = with_tighten_intensity(defaults, "aggressive")
    _first_word_edits()[edit](project, track, cfg)
    refused = []
    for edit_id in ids:
        held: list[HeldEdit] = []
        approve_edits(project.model_copy(deep=True), [edit_id], defaults=cfg, held_out=held)
        refused += [(h.edit_id, h.code) for h in held if "air" in f"{h.code} {h.reason}"]
    assert not refused, refused


def _air_refusals(project: Any, cfg: Any, ids: list[str]) -> list[tuple[str, str]]:
    refused = []
    for edit_id in ids:
        held: list[HeldEdit] = []
        approve_edits(project.model_copy(deep=True), [edit_id], defaults=cfg, held_out=held)
        refused += [(h.edit_id, h.code) for h in held if "air" in f"{h.code} {h.reason}"]
    return refused


@pytest.mark.parametrize(
    ("seed", "side", "sign"), [(16, "prev", 1), (16, "next", -1), (15, "next", 1), (31, "next", 1)]
)
def test_a_pause_trim_is_approved_after_the_word_beside_it_is_retimed(
    tmp_path: Path, seed: int, side: str, sign: int
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    defaults = _defaults()
    proposal = propose_tighten_edits(project, defaults, intensity="aggressive")
    cfg = with_tighten_intensity(defaults, "aggressive")
    refused: list[tuple[str, str]] = []
    for decision in proposal.decisions:
        if not (decision.reason or "").startswith("pause:"):
            continue
        (transcript,) = [t for t in project.transcripts if t.track_id == decision.track_id]
        if side == "prev":
            beside = [w for w in transcript.words if w.end <= decision.start + 0.05]
        else:
            beside = [w for w in transcript.words if w.start >= decision.end - 0.05]
        if not beside:
            continue
        moved = project.model_copy(deep=True)
        (copy,) = [t for t in moved.transcripts if t.track_id == decision.track_id]
        word = copy.words[transcript.words.index(beside[-1] if side == "prev" else beside[0])]
        if side == "prev":
            word.end += sign * 0.0073
        else:
            word.start += sign * 0.0073
        refused += _air_refusals(moved, cfg, [decision.id])
    assert not refused, refused


@pytest.mark.parametrize(
    ("seed", "rate", "track", "word"),
    [
        (31, 48_000, "host", 16),
        (8, 48_000, "host", 16),
        (7, 16_000, "guest", 17),
        (31, 48_000, "guest", 6),
        (31, 48_000, "guest", 10),
    ],
)
def test_a_pause_trim_is_approved_after_a_cut_elsewhere_is_approved(
    tmp_path: Path, seed: int, rate: int, track: str, word: int
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=rate)
    defaults = _defaults()
    proposal = propose_tighten_edits(project, defaults, intensity="aggressive")
    ids = [d.id for d in proposal.decisions if (d.reason or "").startswith("pause:")]
    cfg = with_tighten_intensity(defaults, "aggressive")
    made = cut_words(project, track, word, word, defaults=cfg)
    approve_edits(project, [made.id], defaults=cfg, application_intent=CutIntent.HUMAN_BOUNDARIES)
    assert _air_refusals(project, cfg, ids) == []
