"""A word at a hand-over goes silent on every lane of a speaker split, and blends there stay flat."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from actors import HOST_PERSON
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_mutes import LOWER_GAIN_DB, apply_lower
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.speaker_split import LaneSpanMove, move_lane_span
from podcast_mcp.edits.timeline_clip_ops import list_clips
from podcast_mcp.edits.transcript_correct import set_words_ignored
from podcast_mcp.engines.speaker_split import RATE, SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.timeline_render import render_track_from_timeline, render_track_segment
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.export.daw_timeline import DawItem, build_daw_timeline
from podcast_mcp.models import (
    ClipJoinMode,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    SpeakerSplitCrosstalk,
    TranscriptWord,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, HistoryService
from podcast_mcp.services.document_sync.commands import INTERACTIVE_COMMAND, DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService
from test_speaker_split import _room_workspace, _split_track

DEFAULTS = load_defaults()
ANA, BEN = "room", "room_ben"
SECONDS = 8.0
HAND_OVER = 4.2
# Ben starts "well" while the lane is still Ana's. "yeah" is Ana's own, over its first bit.
WORDS = [("so", 3.4, 3.8), ("well", 4.0, 4.5), ("then", 4.6, 5.0)]
YEAH = ("yeah", 3.9, 4.08)


@pytest.fixture
def ws(tmp_path: Path) -> Iterator[ProjectWorkspace]:
    tone = 0.2 * np.sin(2 * np.pi * 200 * np.arange(int(SECONDS * RATE)) / RATE)
    words = [TranscriptWord(text=text, start=start, end=end) for text, start, end in WORDS]
    with write_grant(WriteGrantKind.DISPATCHER):
        yield _room_workspace(tmp_path, tone, words)


def _split(project: EpisodeProject, mode: SpeakerSplitCrosstalk = "owner") -> None:
    both = mode != "owner"
    turns = (
        SpeakerTurn(0.0, 3.9 if both else HAND_OVER, (0,), 0.9),
        *([SpeakerTurn(3.9, HAND_OVER, (1, 0), 0.9)] if both else []),
        SpeakerTurn(HAND_OVER, SECONDS, (1,), 0.9),
    )
    heard = SpeakerAttribution(2, SECONDS, turns, "test", "cluster")
    _split_track(project, "room", heard, names=["Ana", "Ben"], crosstalk_mode=mode)


def _sum(project: EpisodeProject, out: Path, window: tuple[float, float] | None = None):
    lanes = []
    for track in project.tracks:
        path = out / f"{track.id}.wav"
        if window is None:
            render_track_from_timeline(project, track, path, DEFAULTS)
        else:
            render_track_segment(project, track.id, *window, path, DEFAULTS)
        lanes.append(load_mono_full(path, sample_rate=RATE))
    size = min(lane.size for lane in lanes)
    return np.sum([lane[:size] for lane in lanes], axis=0)


def _level(audio: np.ndarray, start: float, end: float) -> float:
    """Loudness against the recording's, 1 for all of it."""
    part = audio[int(start * RATE) : int(end * RATE)]
    return float(np.sqrt(np.mean(part**2)) / (0.2 / np.sqrt(2)))


def _heard(project: EpisodeProject, out: Path) -> list[float]:
    """The level before "well", in its part on Ana's lane, in its part on Ben's, and after it."""
    audio = _sum(project, out)
    spans = [(3.6, 3.98), (4.09, 4.18), (4.22, 4.48), (4.6, 5.0)]
    return [round(_level(audio, *span), 2) for span in spans]


def _index(project: EpisodeProject, lane: str, text: str) -> int:
    transcript = project.transcript_for_track(lane)
    assert transcript is not None
    return [word.text for word in transcript.words].index(text)


def _mutes(project: EpisodeProject) -> list[object]:
    return [(c.track_id, [r.model_dump() for r in c.mute_regions]) for c in project.clips]


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
def test_an_ignored_word_is_silent_on_every_lane(
    ws: ProjectWorkspace, tmp_path: Path, mode: SpeakerSplitCrosstalk
) -> None:
    project = ws.project
    _split(project, mode)
    at = _index(project, BEN, "well")
    set_words_ignored(project, BEN, at, at, True)
    assert _heard(project, tmp_path)[1:3] == [0.0, 0.0]
    set_words_ignored(project, BEN, at, at, False)
    assert _heard(project, tmp_path)[2:] == [1.0, 1.0]


def test_the_other_speakers_own_word_is_kept(ws: ProjectWorkspace, tmp_path: Path) -> None:
    project = ws.project
    project.transcripts[0].words.insert(1, TranscriptWord(text=YEAH[0], start=YEAH[1], end=YEAH[2]))
    _split(project)
    at = _index(project, BEN, "well")
    set_words_ignored(project, BEN, at, at, True)
    audio = _sum(project, tmp_path)
    assert _level(audio, 4.01, 4.07) == pytest.approx(1.0, abs=0.01)
    assert _level(audio, 4.09, 4.48) == 0.0
    # Ana's word goes without taking Ben's along.
    set_words_ignored(project, BEN, at, at, False)
    at = _index(project, ANA, "yeah")
    set_words_ignored(project, ANA, at, at, True)
    assert _heard(project, tmp_path)[1:] == [1.0, 1.0, 1.0]


def _mute(ws: ProjectWorkspace, intent: str, trimmed: float = 0.0, **words: bool) -> None:
    said = RangeInterval(start=4.0 - trimmed, end=4.5 - trimmed)
    target = build_range_target(ws.project, [said], [BEN])
    payload = {"action": "mute", "targets": [target.model_dump(mode="json")], **words}
    DocumentSyncService(ws).submit(
        DocumentCommand(
            type="EditSelectedRange",
            payload={**payload, "override_audio_checks": True},
            client_id="tab",
            client_seq=1,
            role="viewer",
        ),
        actor=HOST_PERSON,
        trusted_context=INTERACTIVE_COMMAND,
        intent=intent,
    )


@pytest.mark.parametrize("intent", ["apply", "propose"])
def test_words_muted_as_a_range_are_one_step_and_one_restore(
    ws: ProjectWorkspace, tmp_path: Path, intent: str
) -> None:
    ws.mutate("before", "after", _split)
    before = _mutes(ws.project)
    _mute(ws, intent, words=True)
    if intent == "propose":
        assert _mutes(ws.project) == before
        ids = [edit.id for edit in ws.project.edit_decisions]
        EditService(ws).approve(
            ids, allow_exact=True, application_intent=CutIntent.HUMAN_BOUNDARIES
        )
    assert _heard(ws.project, tmp_path) == [1.0, 0.0, 0.0, 1.0]
    [record] = ws.project.editorial.edit_log
    assert record.track_ids == [BEN, ANA]
    muted = _mutes(ws.project)

    HistoryService(ws).undo()
    assert _mutes(ws.project) == before
    HistoryService(ws).redo()
    assert _mutes(ws.project) == muted
    assert EditService(ws).revert_applied([record.id])["status"] == "restored"
    assert _mutes(ws.project) == before


@pytest.mark.parametrize("trimmed", [0.0, 0.5, 2.0])
def test_a_waiting_word_is_muted_whole_after_its_line_moved(
    ws: ProjectWorkspace, tmp_path: Path, trimmed: float
) -> None:
    ws.project.clips[0].source_start = trimmed
    ws.mutate("before", "after", _split)
    _mute(ws, "propose", trimmed, words=True)
    line = LaneSpanMove(BEN, ANA, 4.2, 6.0)
    ws.mutate("before", "after", lambda p: move_lane_span(p, line, defaults=DEFAULTS))
    [edit] = ws.project.edit_decisions
    assert edit.track_ids == [ANA]
    EditService(ws).approve(
        [edit.id], allow_exact=True, application_intent=CutIntent.HUMAN_BOUNDARIES
    )
    audio = np.concatenate([np.zeros(int(trimmed * RATE)), _sum(ws.project, tmp_path)])
    assert _level(audio, 4.02, 4.48) == pytest.approx(0.0, abs=0.01)
    assert _level(audio, 3.6, 3.98) == _level(audio, 4.6, 5.0) == pytest.approx(1.0, abs=0.01)


def test_a_range_drawn_on_one_lane_stays_there(ws: ProjectWorkspace, tmp_path: Path) -> None:
    ws.mutate("before", "after", _split)
    _mute(ws, "apply")
    assert _heard(ws.project, tmp_path) == [1.0, 1.0, 0.0, 1.0]


@pytest.mark.parametrize("lowered", [False, True])
def test_a_suggested_mute_or_lower_takes_the_whole_word(
    ws: ProjectWorkspace, tmp_path: Path, lowered: bool
) -> None:
    ws.mutate("before", "after", _split)
    before = _mutes(ws.project)
    edit = EditDecision(
        id="well",
        track_id=BEN,
        type=EditDecisionType.MUTE,
        start=4.0,
        end=4.5,
        scope="track",
        applied=False,
    )

    def apply(project: EpisodeProject) -> None:
        human = {"application_intent": CutIntent.HUMAN_BOUNDARIES, "defaults": DEFAULTS}
        if lowered:
            assert apply_lower(project, edit, **human)
        else:
            project.edit_decisions = [edit]
            assert approve_edits(project, [edit.id], **human) == 1

    ws.mutate("before", "after", apply)
    level = round(10 ** (LOWER_GAIN_DB / 20), 2) if lowered else 0.0
    if not lowered:
        # The whole word has room tone under it on Ben's lane, so Ana's part needs none.
        fills = [[r.fill is not None for r in c.mute_regions] for c in ws.project.clips]
        assert fills == [[False], [False, True]]
        for region in ws.project.clips[1].mute_regions:
            region.fill = None
    audio = _sum(ws.project, tmp_path)
    for at in range(403, 447):
        assert _level(audio, at / 100, at / 100 + 0.01) == pytest.approx(level, abs=0.02), at
    ws.reload()
    [record] = ws.project.editorial.edit_log
    assert record.track_ids == [BEN, ANA]
    assert EditService(ws).revert_applied([record.id])["status"] == "restored"
    assert _mutes(ws.project) == before


@pytest.mark.parametrize("split_first", [False, True])
@pytest.mark.parametrize("cut", [(3.2, 4.18), (3.2, 4.22), (4.18, 5.1), (4.22, 5.1)])
def test_a_blend_beside_a_hand_over_stays_flat(
    ws: ProjectWorkspace, tmp_path: Path, cut: tuple[float, float], split_first: bool
) -> None:
    project = ws.project
    if split_first:
        _split(project)
    removed = cut[1] - cut[0]
    for clip in list(project.clips):
        later = clip.model_copy(
            deep=True,
            update={
                "id": f"{clip.id}_later",
                "source_start": cut[1],
                "timeline_start": cut[0],
                "join_in_mode": ClipJoinMode.CROSSFADE,
                "fade_in_ms": 200,
            },
        )
        # A cut keeps the mutes that a piece overlaps.
        later.mute_regions = [r for r in clip.mute_regions if r.end_s > cut[1]]
        clip.mute_regions = [r for r in clip.mute_regions if r.start_s < cut[0]]
        clip.source_end, clip.fade_out_ms = cut[0], 200
        project.clips.append(later)
    whole = None if split_first else _sum(project, tmp_path)
    if not split_first:
        _split(project)

    audio = _sum(project, tmp_path)
    levels = [_level(audio, cut[0] + step / 50, cut[0] + (step + 1) / 50) for step in range(-8, 8)]
    assert removed == pytest.approx(round(removed * 200) / 200)  # whole periods, so in phase
    assert levels == pytest.approx([1.0] * 16, abs=0.01)
    if whole is not None:
        assert np.abs(audio - whole).max() < 1e-3
    # The window preview, the browser's rows and a DAW session have the same blend.
    window = (cut[0] - 0.2, cut[0] + 0.2)
    part = _sum(project, tmp_path, window)
    start = round(window[0] * RATE)
    assert np.abs(part - audio[start : start + part.size]).max() < 1e-3
    rows = list_clips(project, secret=b"x")["tracks"]
    assert [rows[lane][1]["join_borrow_sec"] for lane in (ANA, BEN)] == [0.1, 0.1]
    assert _daw_gain(project, cut[0]) == pytest.approx([1.0] * 9, abs=0.03)


def _daw_gain(project: EpisodeProject, join: float) -> list[float]:
    """What the items of a DAW session add up to around the join."""
    timeline = build_daw_timeline(project)

    def gain(item: DawItem, at: float) -> float:
        inside = (at - item.position_sec) * 1000
        left = item.length_sec * 1000 - inside
        if inside < 0 or left <= 0:
            return 0.0
        return min(1.0, inside / (item.fade_in_ms or 1e-9), left / (item.fade_out_ms or 1e-9))

    items = [item for track in timeline.tracks for item in track.items]
    return [sum(gain(item, join + step / 50) for item in items) for step in range(-4, 5)]
