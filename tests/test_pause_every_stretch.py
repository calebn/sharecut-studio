"""A long pause with sounds in it is shortened in each quiet stretch, not only the longest (#2168)."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest

from pause_policy_public_helpers import RATE, configure, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.tighten_hits import why_line
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService

DURATION = 40.0
BREATH_SEC = 0.5
BREATHS = (6.0, 11.5, 17.0)
GAP = (1.5, 22.3)
FLOOR = 0.55


def _breath(audio: np.ndarray, at: float) -> None:
    lo, hi = round(at * RATE), round((at + BREATH_SEC) * RATE)
    noise = np.random.default_rng(3).normal(0, 10 ** (-52 / 20), hi - lo)
    audio[lo:hi] += noise * np.hanning(hi - lo) * 1.6


def _project(
    root: Path,
    *,
    host: tuple[float, ...] = BREATHS,
    guest: tuple[float, ...] = (),
    talk: dict[str, list[tuple[float, float]]] | None = None,
    pad: float = 0.0,
) -> EpisodeProject:
    project = EpisodeProject.create("long pause", str(root))
    talk = talk or {
        "host": [(0.5, GAP[0]), (GAP[1], 23.3), (24.0, 25.0), (26.0, 27.0)],
        "guest": [(0.0, 0.3), (33.0, 34.0), (35.0, 36.0)],
    }
    for index, (tid, breaths) in enumerate({"host": host, "guest": guest}.items()):
        audio = room(DURATION, seed=2168 + index)
        for start, end in talk[tid]:
            voice(audio, start, end)
        for at in breaths:
            _breath(audio, at)
        write_wav(root / "raw" / f"{tid}.wav", audio)
        media = MediaAsset(path=f"raw/{tid}.wav", duration_sec=DURATION, sample_rate=RATE)
        project.tracks.append(
            Track(id=tid, label=tid.title(), role=TrackRole.DIALOGUE, media=media)
        )
        project.clips.append(
            Clip(
                id=f"{tid}-main",
                track_id=tid,
                source_start=0,
                source_end=DURATION,
                timeline_start=0,
            )
        )
        project.transcripts.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(text=f"{tid}-{i}", start=max(0, start - pad), end=end + pad)
                    for i, (start, end) in enumerate(talk[tid])
                ],
            )
        )
    project.timeline.duration_sec = DURATION
    REFINE_GATE.mark_done(project, notes="synthetic scene")
    return project


def _trims(project: EpisodeProject, defaults: dict) -> list[EditDecision]:
    decisions = propose_tighten_edits(project, defaults).decisions
    return sorted((d for d in decisions if d.start < GAP[1]), key=lambda d: d.start)


def _saved(project: EpisodeProject, root: Path) -> ProjectWorkspace:
    path = root / "episode.sharecut"
    save_project(project, path)
    return ProjectWorkspace.open(path)


def _approve(ws: ProjectWorkspace, trim: EditDecision) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        assert EditService(ws).approve([trim.id]) == 1


def _length(project: EpisodeProject) -> float:
    ends = {
        round(max(c.timeline_end for c in project.clips if c.track_id == t.id), 6)
        for t in project.tracks
    }
    assert len(ends) == 1, "the tracks slid apart"
    return ends.pop()


@pytest.fixture
def defaults(monkeypatch: pytest.MonkeyPatch) -> dict:
    cfg = load_defaults()
    configure(monkeypatch, cfg)
    return cfg


def test_a_trim_for_every_long_quiet_stretch_and_none_through_a_breath(tmp_path, defaults) -> None:
    trims = _trims(_project(tmp_path), defaults)

    assert len(trims) == len(BREATHS) + 1
    assert len({t.id for t in trims}) == len(trims)
    for trim in trims:
        assert not any(trim.start < at + 0.4 and trim.end > at + 0.1 for at in BREATHS)
    for before, after in pairwise(trims):
        assert before.end < after.start
    # The longest stretch goes whole, as it always did. The others keep the pause's floor.
    longest = max(trims, key=lambda t: t.end - t.start)
    for trim, breath in zip(trims, (*BREATHS, GAP[1]), strict=True):
        if trim is not longest:
            assert breath - trim.end >= FLOOR - 0.02


@pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 2, 1, 0), (1, 3, 0, 2)])
def test_the_trims_of_one_pause_can_be_approved_one_at_a_time_in_any_order(
    tmp_path, defaults, order
) -> None:
    project = _project(tmp_path)
    trims = _trims(project, defaults)
    ws = _saved(project, tmp_path)
    removed = sum(t.end - t.start for t in trims)

    for index in order:
        _approve(ws, trims[index])

    assert _length(ws.project) == pytest.approx(DURATION - removed, abs=0.01)
    left = (GAP[1] - GAP[0]) - removed
    assert 3 * BREATH_SEC + FLOOR < left < 5.0


@pytest.mark.parametrize("approved", [0, 1, 3])
def test_proposing_again_after_one_approval_offers_the_same_other_stretches(
    tmp_path, defaults, approved
) -> None:
    project = _project(tmp_path)
    trims = _trims(project, defaults)
    ws = _saved(project, tmp_path)
    _approve(ws, trims[approved])

    again = _trims(ws.project, defaults)

    left = [t for i, t in enumerate(trims) if i != approved]
    assert [t.id for t in again] == [t.id for t in left]
    for trim, before in zip(again, left, strict=True):
        assert trim.start == pytest.approx(before.start, abs=0.05)


def test_a_quiet_stretch_too_short_to_be_a_pause_is_left_alone(tmp_path, defaults) -> None:
    # Between the breaths there is half a second of quiet, and after them 0.8 s.
    trims = _trims(_project(tmp_path, host=(20.0, 21.0)), defaults)

    assert [t.end for t in trims] == [pytest.approx(20.0, abs=0.2)]


def test_a_breath_on_the_other_track_splits_the_pause_too(tmp_path, defaults) -> None:
    trims = _trims(_project(tmp_path, host=(), guest=(14.8,)), defaults)

    assert len(trims) == 2
    assert trims[0].end <= 14.8 + 0.1
    assert trims[1].start >= 14.8 + BREATH_SEC - 0.1


def test_a_pause_with_no_sound_in_it_keeps_its_one_trim(tmp_path, defaults) -> None:
    trims = _trims(_project(tmp_path, host=()), defaults)

    assert len(trims) == 1
    assert why_line(trims[0], speaker_name="Host") == "A 20.8 s gap"


def test_each_trim_says_it_is_part_of_the_pause(tmp_path, defaults) -> None:
    trims = _trims(_project(tmp_path), defaults)

    assert {why_line(t, speaker_name="Host") for t in trims} == {"Part of a 20.8 s gap"}


def test_a_listener_does_not_trim_the_talkers_thinking_pauses(tmp_path, defaults) -> None:
    """The guest is quiet for over half a minute, but most of the quiet in it is between the host's words."""
    decisions = propose_tighten_edits(_project(tmp_path), defaults).decisions

    assert {d.track_id for d in decisions if d.start < GAP[1]} == {"host"}


def test_a_change_of_turn_keeps_its_floor_before_the_next_speaker(tmp_path, defaults) -> None:
    """The host's own gap runs on past the guest's answer, so its floor is not at the answer."""
    talk = {"host": [(0.5, GAP[0]), (24.0, 25.0)], "guest": [(0.0, 0.3), (GAP[1], 23.3)]}
    trims = _trims(_project(tmp_path, host=(), talk=talk), defaults)

    assert len(trims) == 1
    assert GAP[1] - trims[0].end >= defaults["tighten"]["min_retained_pause_sec"] - 0.001


@pytest.mark.parametrize("pad", [0.04, 0.1, 0.15])
def test_words_that_run_past_the_voice_lose_no_stretch_and_no_floor(
    tmp_path, defaults, pad
) -> None:
    trims = _trims(_project(tmp_path, pad=pad), defaults)

    assert [t.track_id for t in trims] == ["host"] * 4
    assert len({t.id for t in trims}) == 4
    assert GAP[1] - trims[-1].end >= FLOOR - 0.02


def test_many_short_quiet_stretches_are_each_trimmed(tmp_path, defaults) -> None:
    """Each takes less than a tenth of the pause, but together they shorten it by half."""
    breaths = tuple(3.5 + 2.6 * i for i in range(7))
    trims = _trims(_project(tmp_path, host=breaths), defaults)

    assert len(trims) == len(breaths) + 1
    project = _project(tmp_path / "again", host=breaths)
    ws = _saved(project, tmp_path / "again")
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.project.edit_decisions = trims
        assert EditService(ws).approve([t.id for t in trims]) == len(trims)
    assert _length(ws.project) < DURATION - 10


def test_a_listener_stands_in_when_the_talkers_own_trim_is_not_offered(tmp_path, defaults) -> None:
    """A hidden word at 3 s keeps the host's own gaps from being offered."""
    talk = {
        "host": [(0.5, GAP[0]), (3.0, 3.2), (GAP[1], 23.3)],
        "guest": [(0.0, 0.3), (33.0, 34.0)],
    }
    project = _project(tmp_path, host=(), talk=talk)
    project.transcripts[0].words[1].suppressed = True

    trims = _trims(project, defaults)

    assert [t.track_id for t in trims] == ["guest"]
    assert GAP[1] - trims[0].end == pytest.approx(FLOOR, abs=0.02)


def test_a_cut_already_in_the_pause_hides_no_quiet_on_either_side(tmp_path, defaults) -> None:
    """A cough was cut out at 8 s, and there is a breath just before the next word."""
    project = _project(tmp_path, host=(21.3,))
    for clip in list(project.clips):
        clip.source_end = 8.0
        project.clips.append(
            Clip(
                id=f"{clip.track_id}-rest",
                track_id=clip.track_id,
                source_start=8.5,
                source_end=DURATION,
                timeline_start=8.0,
            )
        )
    project.timeline.duration_sec = DURATION - 0.5

    trims = _trims(project, defaults)

    assert [t.track_id for t in trims] == ["host", "host"]
    assert trims[0].end <= 8.0 <= trims[1].start
    assert sum(t.end - t.start for t in trims) > 18.0


@pytest.mark.parametrize("split", [8.0, 14.0])
def test_a_split_that_cuts_nothing_does_not_end_the_trim(tmp_path, defaults, split) -> None:
    project = _project(tmp_path, host=())
    whole = _trims(project, defaults)
    clip = project.clips[0]
    clip.source_end = split
    project.clips.append(
        Clip(
            id="host-rest",
            track_id="host",
            source_start=split,
            source_end=DURATION,
            timeline_start=split,
        )
    )

    trims = _trims(project, defaults)

    assert [t.track_id for t in trims] == ["host"]
    assert trims[0].end == pytest.approx(whole[0].end, abs=0.02)


def test_a_floor_does_not_hand_the_trim_to_a_shorter_stretch(tmp_path, defaults) -> None:
    """The guest answers after 0.33 s and then waits 0.48 s, less than half of it past the floor.

    Asked for all of the host's gap up to that floor, the gate would take the 0.33 s whole.
    """
    talk = {"host": [(0.5, 2.0), (4.63, 5.6)], "guest": [(0.0, 0.3), (2.33, 3.21), (3.69, 4.39)]}
    project = _project(tmp_path, host=(), talk=talk)
    defaults["tighten"].update(max_pause_sec=0.8, min_retained_solo_pause_sec=0.3)

    trims = [t for t in _trims(project, defaults) if 2.0 < t.start < 4.63]

    assert trims
    assert min(t.start for t in trims) > 3.2
