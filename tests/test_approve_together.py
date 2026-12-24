"""Suggestions that Tighten makes together can be approved together (#1449)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pause_policy_public_helpers import configure
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.session_air import SessionAir, SessionSound
from podcast_mcp.edits.shared_pause import PauseClaim, trims_beside_word_cuts
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.tighten.apply import _clear_word_cuts
from podcast_mcp.edits.tighten.candidate import _AnalyzedCut
from podcast_mcp.edits.tighten_reasons import FILLER_REASON_PREFIX, PAUSE_REASON_PREFIX
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService
from test_pause_every_stretch import BREATHS, _project, _saved


@pytest.fixture
def defaults(monkeypatch: pytest.MonkeyPatch) -> dict:
    cfg = load_defaults()
    configure(monkeypatch, cfg)
    return cfg


def _name(project: EpisodeProject, track_id: str, start: float, text: str) -> None:
    transcript = next(t for t in project.transcripts if t.track_id == track_id)
    next(w for w in transcript.words if w.start == start).text = text
    REFINE_GATE.mark_done(project, notes="synthetic scene")


def _approve_all(project: EpisodeProject, defaults: dict, root) -> tuple[list, EpisodeProject]:
    decisions = propose_tighten_edits(project, defaults).decisions
    ws = _saved(project, root)
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(ws).approve([d.id for d in decisions]) == len(decisions)
    return decisions, ws.project


def test_a_trim_leaves_the_silent_tail_of_another_persons_word(tmp_path, defaults) -> None:
    """The words of both run 80 ms past the voice, where the other one's pause starts."""
    talk = {"host": [(0.5, 2.0), (14.0, 15.0)], "guest": [(2.5, 3.2), (20.0, 21.0)]}
    project = _project(tmp_path, host=(), talk=talk, pad=0.08)

    decisions, after = _approve_all(project, defaults, tmp_path)

    assert len(decisions) == 2
    for transcript in after.transcripts:
        assert [w.text for w in transcript.words] == [
            f"{transcript.track_id}-{i}" for i in range(len(talk[transcript.track_id]))
        ]


def test_a_pause_trim_goes_when_a_filler_cut_takes_the_same_silence(tmp_path, defaults) -> None:
    talk = {"host": [(0.5, 2.0), (2.2, 2.6), (4.2, 5.5)], "guest": [(0.0, 0.3), (20.0, 21.0)]}
    project = _project(tmp_path, host=(), talk=talk)
    _name(project, "host", 2.2, "um")

    proposal = propose_tighten_edits(project, defaults)
    beside = [d for d in proposal.decisions if d.start < 4.2]

    assert [d.reason.split(":")[0] for d in beside] == ["filler"]
    assert proposal.skip_counts["replaced_pause"] == 1
    _approve_all(project, defaults, tmp_path)


def test_a_pause_trim_moves_off_a_filler_cut_that_only_touches_it(tmp_path) -> None:
    project = _project(tmp_path)
    cut = PauseClaim("guest", 4.0, 5.04)
    trims = {
        3: PauseClaim("host", 5.0, 9.0),
        5: PauseClaim("host", 1.0, 4.02),
        7: PauseClaim("host", 4.9, 5.1),
        9: PauseClaim("host", 5.04, 9.0),
        11: PauseClaim("host", 3.0, 12.0),
        13: PauseClaim("host", 3.5, 6.0),
    }

    left = trims_beside_word_cuts(project, trims, [cut])

    assert left == {
        3: (pytest.approx(5.04), 9.0),
        5: (1.0, pytest.approx(4.0)),
        7: None,
        11: (pytest.approx(5.04), 12.0),
        13: None,
    }


@pytest.mark.parametrize(("pause_kept", "left"), [(0.3, (5.04, 12.0)), (6.9, None)])
def test_a_moved_pause_trim_has_to_pass_its_checks_again(tmp_path, pause_kept, left) -> None:
    """With 6.9 seconds put back, what is left of the trim would shorten nothing to hear."""

    def cut(track: str, start: float, end: float, reason: str, **fields) -> _AnalyzedCut:
        return _AnalyzedCut(
            hit_id=f"{track}{start}",
            track_id=track,
            start=start,
            end=end,
            reason=reason,
            review_required=True,
            crossfade_ms=5,
            cut_confidence=0.9,
            boundary_mode="word",
            **fields,
        )

    pause = cut("host", 3.0, 12.0, PAUSE_REASON_PREFIX, pause_sec=9.2, replace_gap_sec=pause_kept)
    pairs: list = [
        (SimpleNamespace(cut_kind="pause"), pause),
        (SimpleNamespace(cut_kind="filler"), cut("guest", 4.0, 5.04, FILLER_REASON_PREFIX)),
    ]
    dropped: set[int] = set()
    skipped: dict[str, int] = {}

    _clear_word_cuts(_project(tmp_path), pairs, dropped, skipped, None)

    if left is None:
        assert (dropped, skipped) == ({0}, {"replaced_pause": 1})
    else:
        assert (pairs[0][1].start, pairs[0][1].end) == (pytest.approx(left[0]), left[1])
        assert not dropped


@pytest.mark.parametrize(("moved_sec", "held"), [(0.008, False), (0.014, True)])
def test_an_approval_allows_for_a_sound_edge_that_moved_a_few_milliseconds(
    tmp_path, defaults, monkeypatch, moved_sec, held
) -> None:
    """Every other approved cut moves the line between room and sound a little."""
    project = _project(tmp_path)
    trim = next(
        d for d in propose_tighten_edits(project, defaults).decisions if d.start > BREATHS[0]
    )
    ws = _saved(project, tmp_path)
    read = SessionAir.sounds_in

    def moved(self, lo, hi, **kw):
        sounds = read(self, lo, hi, **kw)
        return [SessionSound(s.lo - moved_sec, s.hi + moved_sec, s.removable) for s in sounds]

    monkeypatch.setattr(SessionAir, "sounds_in", moved)

    found, _asked = EditService(ws).held_by_checks([trim.id])

    assert [h.code for h in found] == (["pause_air"] if held else [])
