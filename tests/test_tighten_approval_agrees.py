"""A pause trim a proposal makes is one approval accepts, whatever the intensity (#1449).

Proposing reads the sounds in the paced span and approving reads the sounds in the
trimmed span; each read opens its own window, and a sound's edges must not depend on
which window read them.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_proof import shared_source_audio_caches
from podcast_mcp.edits.pending_ops import HeldEdit
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.tighten_intensity import with_tighten_intensity
from test_tighten_shift_invariance import SYNTH_RATE, _project, _scene

SCENES = [(15, "aggressive"), (8, "aggressive"), (8, "medium"), (15, "medium")]


@pytest.mark.parametrize(("seed", "intensity"), SCENES)
def test_approval_does_not_refuse_a_proposed_pause_trim_for_its_air(
    tmp_path: Path, seed: int, intensity: str
) -> None:
    project = _project(tmp_path / "p", _scene(seed, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    defaults = {
        "tighten": {"edit_mode": "ripple", "filler_words": ["um", "uh"], "discourse_markers": []}
    }
    proposal = propose_tighten_edits(project, defaults, intensity=intensity)
    ids = [d.id for d in proposal.decisions if (d.reason or "").startswith("pause:")]
    assert ids
    held: list[HeldEdit] = []
    approve_edits(project, ids, defaults=with_tighten_intensity(defaults, intensity), held_out=held)  # type: ignore[arg-type]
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
