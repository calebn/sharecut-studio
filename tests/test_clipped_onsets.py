"""Word starts still missing from their own track after alignment (#1059)."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_reuse, clipped_onsets
from podcast_mcp.edits.clipped_onsets import flag_clipped_word_starts
from podcast_mcp.edits.comments import add_comment, add_reply, resolve_comment, update_comment
from podcast_mcp.edits.transcript_timing import WordTimingTarget
from podcast_mcp.mcp.tools.transcript import set_word_timing_tool
from podcast_mcp.models import (
    Clip,
    SpeakerIngestAlignment,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService
from podcast_mcp.services.pipeline.service import PipelineService

# A gate that opens this far into a word cuts that much of its start off.
GATE_LATE_SEC = 0.15
# A track that plays this far behind its copy on the other mic.
LANE_LATE_SEC = 0.15
# A word ASR places this far before where its own track opens.
ASR_EARLY_SEC = 0.1


def _turn_starts(direct: np.ndarray, *, first_syllable_sec: float = 0.0) -> list[float]:
    """Seconds where a gated track starts talking after at least 0.5 s of silence."""
    starts = []
    last_end = -1.0
    for first, last in bh.spurts(direct):
        syllable = bh.spurts(direct[first:last], gap_sec=0.001)[0]
        if first / bh.RATE - last_end >= 0.5 and syllable[1] / bh.RATE >= first_syllable_sec:
            starts.append(first / bh.RATE)
        last_end = last / bh.RATE
    return starts


def _word(text: str, start: float) -> TranscriptWord:
    return TranscriptWord(text=text, start=round(start, 3), end=round(start + 0.4, 3))


def _align(ws: ProjectWorkspace, **config: object) -> str:
    result = PipelineService(ws).run(
        only_step="align_tracks", unattended=True, config={"align": config} if config else None
    )
    return next(s.message for s in result.steps if s.step == "align_tracks") or ""


def _onset_comments(ws: ProjectWorkspace) -> list[tuple[float, float | None, list[str], str]]:
    return [
        (c.timeline_start, c.timeline_end, c.track_ids, c.body)
        for c in ws.project.comments
        if c.author == "Align tracks"
    ]


def _state(ws: ProjectWorkspace) -> tuple[list[dict], list[tuple]]:
    """Every word and every Align tracks comment, without timestamps."""
    words = [w.model_dump() for t in ws.project.transcripts for w in t.words]
    comments = [
        (c.id, c.body, c.timeline_start, c.timeline_end, c.track_ids, c.resolved)
        for c in ws.project.comments
        if c.author == "Align tracks"
    ]
    return words, comments


def _first_word(ws: ProjectWorkspace) -> TranscriptWord:
    return ws.project.transcript_for_track("audra").words[0]


def _demote_other_lanes(ws: ProjectWorkspace) -> None:
    for track in ws.project.tracks:
        if track.id != "audra":
            track.role = TrackRole.MUSIC
    ws.save()


def _gated_ws(
    path: Path, gate_late_sec: float = GATE_LATE_SEC, *, turn: int = 1
) -> tuple[ProjectWorkspace, float]:
    """Audra on time, but her gate opens ``gate_late_sec`` into one turn.

    The turn's first syllable is long, so the gate cuts into it: her track opens mid-word,
    straight at the word's level, in step with the copy on Caleb's mic.
    """
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    clipped = _turn_starts(audio["audra"], first_syllable_sec=0.22)[turn]
    first = round(clipped * bh.RATE)
    audio["audra"][first : first + round(gate_late_sec * bh.RATE)] = 0.0
    ws = bh.workspace(path, audio)
    normal = next(t for t in _turn_starts(audio["audra"]) if t > clipped + 10.0)
    ws.project.transcripts.append(
        Transcript(track_id="audra", words=[_word("And", clipped), _word("So", normal)])
    )
    ws.save()
    return ws, clipped


@pytest.fixture
def gated(tmp_path: Path) -> tuple[ProjectWorkspace, float, float]:
    """Audra on time, but her gate cuts the first 150 ms off one turn; Caleb's mic has it."""
    ws, clipped = _gated_ws(tmp_path)
    normal = ws.project.transcript_for_track("audra").words[1].start
    return ws, clipped, normal


def test_a_gate_that_cuts_off_a_word_s_start_flags_it_and_snaps_its_start(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, clipped, _normal = gated

    summary = _align(ws)

    [(start, end, tracks, body)] = _onset_comments(ws)
    assert start == pytest.approx(clipped, abs=0.04)
    assert end == pytest.approx(clipped + GATE_LATE_SEC, abs=0.04)
    assert tracks == ["audra"]
    assert body.startswith("Audra's “And” starts ")
    assert body.endswith(
        " ms before Audra's track opens. That start is only on Caleb's mic, and another "
        "mic is never used as Audra's audio, so the word may sound clipped. Listen, then "
        "re-record it, keep it, or edit around it."
    )
    word = ws.project.transcript_for_track("audra").words[0]
    assert word.start == pytest.approx(clipped + GATE_LATE_SEC, abs=0.03)
    assert (word.snapped_from, word.trimmed_from) == (round(clipped, 3), None)
    assert "1 word start missing from its own track (see comments)" in summary


def test_word_whose_track_opens_with_its_voice_is_not_flagged(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, _clipped, normal = gated

    _align(ws)

    assert [c for c in _onset_comments(ws) if abs(c[0] - normal) < 1.0] == []
    word = ws.project.transcript_for_track("audra").words[1]
    assert (word.start, word.snapped_from) == (normal, None)


def _late_word_ws(path: Path) -> tuple[ProjectWorkspace, float]:
    """One of Audra's turns is whole on her track but plays ``LANE_LATE_SEC`` late there.

    Her track opens with the word's own attack; its sound matches Caleb's copy shifted back
    by the lead. Her words sit where her own track has them.
    """
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    turn = _turn_starts(audio["audra"], first_syllable_sec=0.22)[1]
    audio["audra"] = bh.relatency(
        audio["audra"], lambda start: LANE_LATE_SEC if abs(start - turn) < 1e-3 else 0.0
    )
    ws = bh.workspace(path, audio)
    ws.project.transcripts.append(
        Transcript(track_id="audra", words=[_word("And", turn + LANE_LATE_SEC)])
    )
    ws.save()
    return ws, turn


def test_a_word_whole_but_late_on_its_own_track_is_not_flagged(tmp_path: Path) -> None:
    """Its sound matches the copy shifted back by the lead, so nothing of it is missing."""
    ws, turn = _late_word_ws(tmp_path)

    lanes = [t.id for t in ws.project.tracks if t.role == TrackRole.DIALOGUE]
    levels = clipped_onsets.timeline_levels(ws.project, lanes)
    leads = clipped_onsets.copy_leads(levels, clipped_onsets.copy_paths(levels), tolerance_sec=0.04)
    report = flag_clipped_word_starts(ws.project, defaults=load_defaults())

    [lead] = [x for x in leads if x.track_id == "audra" and abs(x.copy_sec - turn) < 0.04]
    assert lead.late_sec == pytest.approx(LANE_LATE_SEC, abs=0.01)
    assert lead.missing_sec < 0.04
    assert (report.flagged, report.note(), ws.project.comments) == ([], "", [])
    word = ws.project.transcript_for_track("audra").words[0]
    assert (word.start, word.snapped_from) == (round(turn + LANE_LATE_SEC, 3), None)


def test_rerun_keeps_one_comment_and_the_snapped_start(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, clipped, _normal = gated

    _align(ws)
    first = [(c.id, c.created_at, c.updated_at) for c in ws.project.comments]
    snapped = ws.project.transcript_for_track("audra").words[0].model_dump()
    _align(ws)

    assert len(first) == 1
    assert [(c.id, c.created_at, c.updated_at) for c in ws.project.comments] == first
    assert snapped["start"] > clipped
    assert ws.project.transcript_for_track("audra").words[0].model_dump() == snapped


@pytest.mark.parametrize("touch", ["reply", "resolve"])
def test_a_moved_opening_keeps_an_answered_comment_and_adds_none(
    tmp_path: Path, touch: str
) -> None:
    """The comment follows the word, not where its track happens to open this run."""
    # This turn opens at 142.35 s with an 80 ms gate and at 142.38 s with a 110 ms one.
    ws, _clipped = _gated_ws(tmp_path / "a", gate_late_sec=0.08, turn=2)
    _align(ws)
    [comment] = ws.project.comments
    if touch == "reply":
        add_reply(ws.project, comment.id, body="Keeping it.", author="Host")
    else:
        resolve_comment(ws.project, comment.id, by="Host")
    ws.save()
    # The same take, but the gate opens 30 ms later.
    later, _ = _gated_ws(tmp_path / "b", gate_late_sec=0.11, turn=2)
    later_audio = Path(later.project.meta.workspace_dir) / "raw" / "audra.wav"
    (Path(ws.project.meta.workspace_dir) / "raw" / "audra.wav").write_bytes(
        later_audio.read_bytes()
    )

    _align(ws)

    [kept] = ws.project.comments
    assert (kept.id, kept.body, kept.timeline_start) == (
        comment.id,
        comment.body,
        comment.timeline_start,
    )
    assert (len(kept.replies), kept.resolved) == ((1, False) if touch == "reply" else (0, True))


def _unsolved_ws(path: Path) -> tuple[ProjectWorkspace, list[float]]:
    """Audra's whole track plays 150 ms late and her manifest pin keeps it there.

    Her words start ``ASR_EARLY_SEC`` before her track opens, as ASR often places them.
    """
    audio = bh.tracks(
        bleed={"caleb": {"audra": 0.0}}, latency={"audra": LANE_LATE_SEC}, gated=("audra",)
    )
    turns = _turn_starts(audio["audra"])[2:5]
    ws = bh.workspace(path, audio)
    ws.project.meta.ingest_alignment = {
        "Audra": SpeakerIngestAlignment(
            session_start_in_file_sec=0.0, content_align_sec=0.0, align_method="manual"
        )
    }
    ws.project.transcripts.append(
        Transcript(
            track_id="audra",
            words=[_word(f"w{i}", t - ASR_EARLY_SEC) for i, t in enumerate(turns)],
        )
    )
    ws.save()
    return ws, turns


@pytest.fixture
def unsolved(tmp_path: Path) -> tuple[ProjectWorkspace, list[float]]:
    return _unsolved_ws(tmp_path)


def test_a_lane_left_late_flags_nothing_and_moves_no_word(
    unsolved: tuple[ProjectWorkspace, list[float]],
) -> None:
    ws, turns = unsolved

    summary = _align(ws)

    assert _onset_comments(ws) == []
    words = ws.project.transcript_for_track("audra").words
    assert [(w.start, w.snapped_from) for w in words] == [
        (round(t - ASR_EARLY_SEC, 3), None) for t in turns
    ]
    assert "word start" not in summary


def test_a_flag_no_longer_found_keeps_its_resolved_comment(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, clipped, _normal = gated
    _align(ws)
    kept = ws.project.comments[0]
    kept.resolved, kept.resolved_by = True, "host"
    _demote_other_lanes(ws)

    _align(ws)

    assert [(c.id, c.resolved) for c in ws.project.comments] == [(kept.id, True)]
    assert (_first_word(ws).start, _first_word(ws).snapped_from) == (round(clipped, 3), None)


def test_default_then_realign_equals_a_fresh_realign(tmp_path: Path) -> None:
    rerun, turns = _unsolved_ws(tmp_path / "rerun")
    fresh, _ = _unsolved_ws(tmp_path / "fresh")

    _align(rerun)
    _align(rerun, realign=True)
    _align(fresh, realign=True)

    assert [c.model_dump() for c in rerun.project.clips] == [
        c.model_dump() for c in fresh.project.clips
    ]
    assert _state(rerun) == _state(fresh)
    words = rerun.project.transcript_for_track("audra").words
    assert [(w.start, w.snapped_from) for w in words] == [
        (round(t - ASR_EARLY_SEC, 3), None) for t in turns
    ]


def _place_audra(ws: ProjectWorkspace, *, aligned: bool) -> None:
    """Audra's clip on her copy on Caleb's mic, or 150 ms early, where no copy leads her."""
    shift = 0.0 if aligned else 0.15
    ws.project.clips = [
        c
        if c.track_id != "audra"
        else Clip(
            id=c.id,
            track_id="audra",
            source_start=shift,
            source_end=bh.DURATION_SEC,
            timeline_start=0.0,
        )
        for c in ws.project.clips
    ]


@pytest.mark.parametrize("first_aligned", [False, True])
def test_the_pass_depends_only_on_where_the_lanes_sit_now(
    tmp_path: Path, first_aligned: bool
) -> None:
    rerun, _ = _gated_ws(tmp_path / "rerun")
    fresh, _ = _gated_ws(tmp_path / "fresh")

    _place_audra(rerun, aligned=first_aligned)
    flag_clipped_word_starts(rerun.project, defaults=load_defaults())
    _place_audra(rerun, aligned=not first_aligned)
    flag_clipped_word_starts(rerun.project, defaults=load_defaults())
    _place_audra(fresh, aligned=not first_aligned)
    flag_clipped_word_starts(fresh.project, defaults=load_defaults())

    assert _state(rerun) == _state(fresh)
    # Only the aligned placement shows the clipped start.
    assert len(_state(fresh)[1]) == (0 if first_aligned else 1)


def test_fewer_than_two_dialogue_tracks_withdraws_open_flags_and_restores_starts(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, clipped, _normal = gated
    _align(ws)
    _demote_other_lanes(ws)

    _align(ws)

    assert _onset_comments(ws) == []
    word = ws.project.transcript_for_track("audra").words[0]
    assert (word.start, word.snapped_from) == (round(clipped, 3), None)


def test_unreadable_audio_leaves_flags_and_starts_alone(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, _clipped, _normal = gated
    _align(ws)
    before = _state(ws)
    (Path(ws.project.meta.workspace_dir) / "raw" / "caleb.wav").write_bytes(b"not audio")

    report = flag_clipped_word_starts(ws.project, defaults=load_defaults())
    assert report.flagged == []
    assert _state(ws) == before


def test_a_failing_pass_restores_the_clips_align_moved(
    unsolved: tuple[ProjectWorkspace, list[float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _turns = unsolved
    before = [c.model_dump() for c in ws.project.clips]

    def fail(*_args: object) -> list:
        raise RuntimeError("boom")

    monkeypatch.setattr(clipped_onsets, "flag_clipped_word_starts", fail)
    with pytest.raises(RuntimeError):
        steps.align_tracks(ws.project, {"align": {"realign": True}})

    assert [c.model_dump() for c in ws.project.clips] == before


def _crosstalk_ws(path: Path, *, mic_word: bool) -> tuple[ProjectWorkspace, float]:
    """Caleb makes a quiet sound, at his copy of Audra's level, that runs into her turn."""
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0}}, gated=("audra",))
    turn = _turn_starts(audio["audra"])[3]
    first, last = round((turn - 0.25) * bh.RATE), round((turn + 0.1) * bh.RATE)
    noise = np.random.default_rng(3).standard_normal(last - first)
    audio["caleb"][first:last] += noise * np.hanning(last - first) * 0.02
    ws = bh.workspace(path, audio)
    ws.project.transcripts.append(Transcript(track_id="audra", words=[_word("Right", turn)]))
    if mic_word:
        ws.project.transcripts.append(
            Transcript(
                track_id="caleb",
                words=[TranscriptWord(text="Mm.", start=round(turn - 0.25, 3), end=round(turn, 3))],
            )
        )
    ws.save()
    return ws, turn


@pytest.mark.parametrize("mic_word", [True, False])
def test_the_mics_own_sound_before_the_turn_is_not_flagged(tmp_path: Path, mic_word: bool) -> None:
    """Audra's track opens with her word's own attack, so the earlier sound isn't its start."""
    ws, turn = _crosstalk_ws(tmp_path, mic_word=mic_word)

    _align(ws)

    assert [c for c in _onset_comments(ws) if abs(c[0] - turn) < 1.0] == []
    assert ws.project.transcript_for_track("audra").words[0].snapped_from is None


def test_a_transcribed_copy_of_the_same_word_still_flags(
    tmp_path: Path,
) -> None:
    """ASR on the other mic often writes the copy down too; same word, so still a copy."""
    ws, clipped = _gated_ws(tmp_path)
    ws.project.transcripts.append(
        Transcript(
            track_id="caleb",
            words=[
                TranscriptWord(text="and,", start=round(clipped, 3), end=round(clipped + 0.4, 3))
            ],
        )
    )
    ws.save()

    _align(ws)

    assert [round(c[0], 1) for c in _onset_comments(ws)] == [pytest.approx(clipped, abs=0.1)]


def test_a_third_speaker_in_the_lead_is_not_flagged(tmp_path: Path) -> None:
    """Lana talks just before Audra's turn; Caleb's mic hears Lana's copy, not Audra's."""
    audio = bh.tracks(bleed={"caleb": {"audra": 0.0, "lana": 0.0}}, gated=("audra",))
    turn = _turn_starts(audio["audra"])[3]
    first, last = round((turn - 0.25) * bh.RATE), round((turn + 0.05) * bh.RATE)
    burst = np.random.default_rng(5).standard_normal(last - first) * np.hanning(last - first) * 0.2
    audio["lana"][first:last] += burst
    audio["caleb"][first:last] += 0.1 * burst
    ws = bh.workspace(tmp_path, audio)
    ws.project.transcripts.append(Transcript(track_id="audra", words=[_word("Right", turn)]))
    ws.save()

    _align(ws)

    assert [c for c in _onset_comments(ws) if abs(c[0] - turn) < 1.0] == []


def _edit_by_service(ws: ProjectWorkspace, start: float, end: float) -> None:
    target = WordTimingTarget("audra", None, 0)
    service = TranscriptService(ws)
    context = service.word_timing_context(target).model_dump()
    service.set_word_timing(target, context["expected_token"], start, end)


def _edit_by_mcp_tool(ws: ProjectWorkspace, start: float, end: float) -> None:
    set_word_timing_tool(str(ws.path), "audra", 0, start, end)


@pytest.mark.parametrize("edit", [_edit_by_service, _edit_by_mcp_tool])
@pytest.mark.parametrize("after_opening", [True, False])
def test_a_person_s_word_timing_survives_the_next_align_run(
    gated: tuple[ProjectWorkspace, float, float], edit, after_opening: bool
) -> None:
    ws, clipped, _normal = gated
    _align(ws)
    snapped = _first_word(ws)
    assert snapped.snapped_from is not None and len(_onset_comments(ws)) == 1
    # Either side of where the track opens: the pass must not move the person's start.
    start = round(snapped.start + 0.05, 3) if after_opening else round(clipped - 0.02, 3)
    end = round(start + 0.4, 3)

    edit(ws, start, end)
    ws = ProjectWorkspace.open(ws.path)
    align_reuse.forget_run(ws.project)  # the run under test is a full one, not a reuse
    _align(ws)
    ws = ProjectWorkspace.open(ws.path)

    word = _first_word(ws)
    assert (word.start, word.end) == (start, end)
    assert word.snapped_from is None
    assert _onset_comments(ws) == []
    _align(ws)
    assert (_first_word(ws).start, _first_word(ws).snapped_from) == (start, None)


def test_a_reused_run_leaves_what_a_full_run_leaves_after_the_onset_pass_flagged_a_word(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, _clipped, _normal = gated
    sidecar = align_reuse.reuse_sidecar_path(ws.project)
    for _ in range(3):
        _align(ws)
        if json.loads(sidecar.read_text())["moved"] is False:
            break
    else:
        pytest.fail("align_tracks never reached a run that changed nothing")
    assert _first_word(ws).snapped_from is not None and len(_onset_comments(ws)) == 1
    stored = json.loads(sidecar.read_text())["summary"]

    reused = _align(ws)
    after_reuse = (_state(ws), [c.model_dump() for c in ws.project.clips])
    align_reuse.forget_run(ws.project)
    full = _align(ws)

    assert reused.startswith(f"{align_reuse.REUSE_SUMMARY}; {stored}")
    assert not full.startswith(align_reuse.REUSE_SUMMARY)
    assert (_state(ws), [c.model_dump() for c in ws.project.clips]) == after_reuse


def test_a_pass_that_retimes_a_word_clears_its_snap_and_a_persons_edit_mark() -> None:
    from podcast_mcp.engines.word_align import apply_word_spans

    word = TranscriptWord(text="And", start=2.0, end=2.4, snapped_from=1.9, timing_edited=True)

    apply_word_spans([word], [(2.1, 2.5)])

    assert (word.start, word.end, word.snapped_from, word.timing_edited) == (2.1, 2.5, None, False)


def _gated_with_filler(path: Path) -> tuple[ProjectWorkspace, float]:
    """The gated fixture with a filler right after the clipped "And", for merging edits."""
    ws, clipped = _gated_ws(path)
    ws.project.transcript_for_track("audra").words.insert(1, _word("um", clipped + 0.45))
    ws.save()
    return ws, clipped


def _correct_phrase(ws: ProjectWorkspace, last_index: int, text: str) -> None:
    TranscriptService(ws).correct_phrase("audra", 0, last_index, text)


def _find_replace(ws: ProjectWorkspace, search: str, text: str) -> None:
    service = TranscriptService(ws)
    preview = service.preview_transcript_replacement(search, text, match_case=True)
    assert service.replace_transcript_matches(search, text, preview.preview_token, match_case=True)


# Each rebuilds the clipped "And": one word, split into more words, or merged with the next.
PHRASE_EDITS = {
    "correct-phrase-same": lambda ws: _correct_phrase(ws, 0, "and"),
    "correct-phrase-more": lambda ws: _correct_phrase(ws, 0, "And then"),
    "correct-phrase-fewer": lambda ws: _correct_phrase(ws, 1, "And"),
    "replace-more": lambda ws: _find_replace(ws, "And", "And then"),
    "replace-fewer": lambda ws: _find_replace(ws, "And um", "And"),
}


@pytest.mark.parametrize("edit", PHRASE_EDITS.values(), ids=PHRASE_EDITS.keys())
def test_a_phrase_edit_keeps_a_persons_word_timing_through_the_next_align(
    tmp_path: Path, edit
) -> None:
    ws, _clipped = _gated_with_filler(tmp_path)
    _align(ws)
    start = round(_first_word(ws).start + 0.05, 3)
    _edit_by_service(ws, start, round(start + 0.3, 3))

    edit(ProjectWorkspace.open(ws.path))
    ws = ProjectWorkspace.open(ws.path)
    assert (_first_word(ws).start, _first_word(ws).timing_edited) == (start, True)
    _align(ws)
    ws = ProjectWorkspace.open(ws.path)

    word = _first_word(ws)
    assert (word.start, word.snapped_from, word.timing_edited) == (start, None, True)
    assert _onset_comments(ws) == []


@pytest.mark.parametrize("edit", PHRASE_EDITS.values(), ids=PHRASE_EDITS.keys())
def test_a_phrase_edit_keeps_a_snap_that_the_next_runs_restore(tmp_path: Path, edit) -> None:
    ws, clipped = _gated_with_filler(tmp_path)
    _align(ws)
    snapped = (_first_word(ws).start, round(clipped, 3))
    [comment] = _onset_comments(ws)

    edit(ProjectWorkspace.open(ws.path))
    ws = ProjectWorkspace.open(ws.path)
    assert (_first_word(ws).start, _first_word(ws).snapped_from) == snapped
    _align(ws)
    ws = ProjectWorkspace.open(ws.path)

    # Judged again from the original start: the same snap and the same one comment.
    assert (_first_word(ws).start, _first_word(ws).snapped_from) == snapped
    assert [c[:3] for c in _onset_comments(ws)] == [comment[:3]]
    _demote_other_lanes(ws)
    _align(ws)
    ws = ProjectWorkspace.open(ws.path)
    # Nothing flags it any more, so the start goes back to where it was before any snap.
    assert (_first_word(ws).start, _first_word(ws).snapped_from) == (round(clipped, 3), None)


def test_a_rebuilt_phrase_carries_timing_provenance_by_rule() -> None:
    from podcast_mcp.edits.transcript_correct import build_phrase_replacement

    snapped = TranscriptWord(text="And", start=2.0, end=2.4, snapped_from=1.9)
    later = TranscriptWord(text="so", start=2.4, end=2.8, snapped_from=2.3)
    timed = TranscriptWord(text="um", start=2.8, end=3.2, timing_edited=True)

    split = build_phrase_replacement([snapped, later], ["And", "then", "so"], source="person")
    merged = build_phrase_replacement([snapped, later], ["And"], source="person")
    with_person = build_phrase_replacement([snapped, timed], ["And", "um"], source="person")

    # A snap moves to the rebuilt word on its start; one with no such word ends with it.
    assert [(w.snapped_from, w.timing_edited) for w in split] == [
        (1.9, False),
        (None, False),
        (None, False),
    ]
    assert [(w.snapped_from, w.timing_edited) for w in merged] == [(1.9, False)]
    # Any person-timed word makes the whole rebuilt span the person's, with no snap.
    assert [(w.snapped_from, w.timing_edited) for w in with_person] == [(None, True)] * 2


# --- The stored audio judgment (#2890) -------------------------------------------------


class _Decodes:
    def __init__(self) -> None:
        self.count = 0


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> _Decodes:
    """Counts the pass's decodes of the lanes (``timeline_levels``)."""
    counted = _Decodes()
    real = clipped_onsets.timeline_levels

    def counting(*args: Any, **kwargs: Any) -> Any:
        counted.count += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(clipped_onsets, "timeline_levels", counting)
    return counted


def _audra_words(ws: ProjectWorkspace) -> list[TranscriptWord]:
    transcript = ws.project.transcript_for_track("audra")
    assert transcript is not None
    return transcript.words


def _before_the_pass(ws: ProjectWorkspace) -> None:
    """Undo what the pass did to words and comments, as if it had never run."""
    for word in _audra_words(ws):
        if word.snapped_from is not None:
            word.start, word.snapped_from = word.snapped_from, None
    ws.project.comments = [c for c in ws.project.comments if c.author != "Align tracks"]


def _resolve_flag(ws: ProjectWorkspace) -> None:
    [comment] = ws.project.comments
    resolve_comment(ws.project, comment.id, by="Host")


def _answer_flag(ws: ProjectWorkspace) -> None:
    [comment] = ws.project.comments
    add_reply(ws.project, comment.id, body="Keeping it.", author="Host")


def _drop_flag(ws: ProjectWorkspace) -> None:
    ws.project.comments = []


def _retime_word(ws: ProjectWorkspace) -> None:
    word = _first_word(ws)
    word.start, word.snapped_from, word.timing_edited = round(word.start + 0.05, 3), None, True


def _suppress_word(ws: ProjectWorkspace) -> None:
    _first_word(ws).suppressed = True


def _mix_only_edit(ws: ProjectWorkspace) -> None:
    track = ws.project.track_by_id("audra")
    assert track is not None
    track.gain_db = -3.0


@pytest.mark.parametrize(
    "touch",
    [
        _before_the_pass,
        lambda _ws: None,
        _resolve_flag,
        _answer_flag,
        _drop_flag,
        _retime_word,
        _suppress_word,
        _mix_only_edit,
    ],
    ids=[
        "fresh",
        "unchanged",
        "resolved",
        "answered",
        "dropped",
        "retimed",
        "suppressed",
        "mix-only",
    ],
)
def test_a_stored_judgment_leaves_what_a_full_pass_leaves(
    gated: tuple[ProjectWorkspace, float, float], decodes: _Decodes, touch
) -> None:
    """Words and comments are not in the key: the pass applies its leads to them as they are."""
    ws, _clipped, _normal = gated
    _align(ws)
    assert _first_word(ws).snapped_from is not None and len(_onset_comments(ws)) == 1
    touch(ws)
    words = [w.model_copy(deep=True) for w in _audra_words(ws)]
    comments = [c.model_copy(deep=True) for c in ws.project.comments]
    decodes.count = 0

    stored = flag_clipped_word_starts(ws.project, defaults=load_defaults())
    from_store = (
        _state(ws),
        [c.model_dump(exclude={"created_at", "updated_at"}) for c in ws.project.comments],
    )
    assert decodes.count == 0
    _audra_words(ws)[:] = words
    ws.project.comments = comments
    align_reuse.onset_sidecar_path(ws.project).unlink()
    full = flag_clipped_word_starts(ws.project, defaults=load_defaults())

    assert decodes.count == 1
    assert stored == full
    assert from_store == (
        _state(ws),
        [c.model_dump(exclude={"created_at", "updated_at"}) for c in ws.project.comments],
    )
    if touch is _before_the_pass:
        assert len(full.flagged) == 1 and _first_word(ws).snapped_from is not None


def test_an_unchanged_align_rerun_decodes_no_lane_for_the_pass(
    gated: tuple[ProjectWorkspace, float, float], decodes: _Decodes
) -> None:
    ws, _clipped, _normal = gated
    first = _align(ws)
    after_first = _state(ws)
    assert decodes.count == 1
    assert "1 word start missing" in first

    again = _align(ws)

    assert decodes.count == 1
    assert again.endswith("1 word start missing from its own track (see comments)")
    assert _state(ws) == after_first


def _rewrite_lane(ws: ProjectWorkspace) -> dict:
    path = Path(ws.project.meta.workspace_dir) / "raw" / "caleb.wav"
    path.write_bytes(path.read_bytes())
    return {}


def _nudge_clip(ws: ProjectWorkspace) -> dict:
    clip = next(c for c in ws.project.clips if c.track_id == "caleb")
    clip.timeline_start += 0.01
    return {}


def _demote_lane(ws: ProjectWorkspace) -> dict:
    track = ws.project.track_by_id("lana")
    assert track is not None
    track.role = TrackRole.MUSIC
    return {}


def _restore_mtime_rewrite(ws: ProjectWorkspace) -> dict:
    """Same size, same mtime, same inode: only ctime moves."""
    path = Path(ws.project.meta.workspace_dir) / "raw" / "caleb.wav"
    before = path.stat()
    head = path.read_bytes()[:16]
    after = before
    while after.st_ctime_ns == before.st_ctime_ns:  # until the clock has ticked past the stamp
        with path.open("r+b") as handle:
            handle.write(head)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    return {}


def _reorder_lanes(ws: ProjectWorkspace) -> dict:
    ws.project.tracks.reverse()
    return {}


def _rename_speaker_in_key(ws: ProjectWorkspace) -> dict:
    _rename_speaker(ws)
    return {}


def _move_source_path(ws: ProjectWorkspace) -> dict:
    raw = Path(ws.project.meta.workspace_dir) / "raw"
    shutil.copyfile(raw / "caleb.wav", raw / "caleb_copy.wav")
    track = ws.project.track_by_id("caleb")
    assert track is not None and track.media is not None
    track.media.path = "raw/caleb_copy.wav"
    return {}


def _wider_tolerance(_ws: ProjectWorkspace) -> dict:
    return {"align": {"bleed_lag_tolerance_sec": 0.05}}


def _corrupt_sidecar(ws: ProjectWorkspace) -> dict:
    align_reuse.onset_sidecar_path(ws.project).write_text("{not json")
    return {}


def _wrong_lead_types(ws: ProjectWorkspace) -> dict:
    path = align_reuse.onset_sidecar_path(ws.project)
    data = json.loads(path.read_text())
    data["leads"][0]["open_sec"] = int(data["leads"][0]["open_sec"])
    path.write_text(json.dumps(data))
    return {}


def _extra_lead_field(ws: ProjectWorkspace) -> dict:
    path = align_reuse.onset_sidecar_path(ws.project)
    data = json.loads(path.read_text())
    data["leads"][0]["extra"] = 1.0
    path.write_text(json.dumps(data))
    return {}


def _not_clipped_row(ws: ProjectWorkspace) -> dict:
    """A well-typed row that is no clipped lead (not abrupt) never stands."""
    path = align_reuse.onset_sidecar_path(ws.project)
    data = json.loads(path.read_text())
    data["leads"][0]["abrupt"] = False
    path.write_text(json.dumps(data))
    return {}


def _older_algorithm(ws: ProjectWorkspace) -> dict:
    path = align_reuse.onset_sidecar_path(ws.project)
    data = json.loads(path.read_text())
    data["algo"] = align_reuse.ONSET_ALGO_VERSION - 1
    path.write_text(json.dumps(data))
    return {}


@pytest.mark.parametrize(
    "change",
    [
        _rewrite_lane,
        _restore_mtime_rewrite,
        _nudge_clip,
        _demote_lane,
        _reorder_lanes,
        _rename_speaker_in_key,
        _move_source_path,
        _wider_tolerance,
        _corrupt_sidecar,
        _wrong_lead_types,
        _extra_lead_field,
        _not_clipped_row,
        _older_algorithm,
    ],
)
def test_any_audio_or_tolerance_change_decodes_again(
    gated: tuple[ProjectWorkspace, float, float], decodes: _Decodes, change
) -> None:
    ws, _clipped, _normal = gated
    flag_clipped_word_starts(ws.project, defaults=load_defaults())
    assert json.loads(align_reuse.onset_sidecar_path(ws.project).read_text())["leads"]
    defaults = load_defaults()
    decodes.count = 0

    overrides = change(ws)
    defaults["align"] = {**defaults.get("align", {}), **overrides.get("align", {})}
    flag_clipped_word_starts(ws.project, defaults=defaults)

    assert decodes.count == 1


def test_a_changed_decoder_decodes_again(
    gated: tuple[ProjectWorkspace, float, float],
    decodes: _Decodes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, _clipped, _normal = gated
    flag_clipped_word_starts(ws.project, defaults=load_defaults())
    decodes.count = 0
    monkeypatch.setattr(align_reuse, "ffmpeg_build_id", lambda: ("ffmpeg", "9.9", "other"))

    flag_clipped_word_starts(ws.project, defaults=load_defaults())

    assert decodes.count == 1


def test_an_unknown_decoder_stores_nothing(
    gated: tuple[ProjectWorkspace, float, float],
    decodes: _Decodes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, _clipped, _normal = gated
    monkeypatch.setattr(align_reuse, "_decoder_id", lambda: None)

    reports = [flag_clipped_word_starts(ws.project, defaults=load_defaults()) for _ in range(2)]

    assert not align_reuse.onset_sidecar_path(ws.project).exists()
    assert decodes.count == 2
    assert [len(r.flagged) for r in reports] == [1, 1]


def test_media_outside_the_workspace_has_no_key_and_is_decoded_every_time(
    gated: tuple[ProjectWorkspace, float, float], decodes: _Decodes, tmp_path: Path
) -> None:
    """A clip-less lane decodes any path, so a rewrite there cannot go unseen: no key at all.

    The key used to hold the constant ``"unresolvable"`` for such a file, which a rewrite
    never changed, so the stale leads stood.
    """
    ws, _clipped, _normal = gated
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / "caleb.wav"
    shutil.copyfile(Path(ws.project.meta.workspace_dir) / "raw" / "caleb.wav", external)
    caleb = ws.project.track_by_id("caleb")
    assert caleb is not None and caleb.media is not None
    caleb.media.path = str(external)
    ws.project.clips = [c for c in ws.project.clips if c.track_id != "caleb"]
    lanes = [t.id for t in ws.project.tracks if t.role == TrackRole.DIALOGUE]

    assert align_reuse.onset_input_key(ws.project, lanes, 0.04) is None
    assert align_reuse.align_input_key(ws.project, load_defaults()) is None
    assert len(flag_clipped_word_starts(ws.project, defaults=load_defaults()).flagged) == 1
    assert not align_reuse.onset_sidecar_path(ws.project).exists()

    silence = np.zeros(round(bh.DURATION_SEC * bh.RATE), dtype=np.float32)
    replacement = outside / "new.wav"
    bh.write_wav(replacement, silence)
    os.replace(replacement, external)
    _before_the_pass(ws)
    decodes.count = 0

    assert flag_clipped_word_starts(ws.project, defaults=load_defaults()).flagged == []
    assert decodes.count == 1


def test_audio_unchanged_but_unreadable_now_keeps_the_stored_judgment(
    gated: tuple[ProjectWorkspace, float, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documented (pipeline.md Reuse): a full run would report nothing here, the cache flags."""
    ws, _clipped, _normal = gated
    first = flag_clipped_word_starts(ws.project, defaults=load_defaults())
    assert len(first.flagged) == 1
    _before_the_pass(ws)

    def unreadable(*_a: object, **_k: object) -> None:
        raise OSError(5, "transient read error")

    monkeypatch.setattr(clipped_onsets, "timeline_levels", unreadable)
    again = flag_clipped_word_starts(ws.project, defaults=load_defaults())

    assert again == first
    assert _first_word(ws).snapped_from is not None


def test_realign_decodes_afresh_and_still_stores(
    gated: tuple[ProjectWorkspace, float, float], decodes: _Decodes
) -> None:
    ws, _clipped, _normal = gated
    flag_clipped_word_starts(ws.project, defaults=load_defaults())
    path = align_reuse.onset_sidecar_path(ws.project)
    stored = path.read_text()
    path.write_text(json.dumps({**json.loads(stored), "leads": []}))  # a stale judgment
    _before_the_pass(ws)
    decodes.count = 0
    defaults = load_defaults()
    defaults["align"] = {**defaults.get("align", {}), "realign": True}

    report = flag_clipped_word_starts(ws.project, defaults=defaults)

    assert decodes.count == 1 and len(report.flagged) == 1
    assert path.read_text() == stored


def test_stored_lead_fields_are_the_copy_lead_fields() -> None:
    assert list(clipped_onsets._LEAD_FIELDS) == [f.name for f in fields(clipped_onsets.CopyLead)]
    assert {f.name: f.type for f in fields(clipped_onsets.CopyLead)} == {
        name: kind.__name__ for name, kind in clipped_onsets._LEAD_FIELDS.items()
    }


GOLDEN_LEADS: list[dict[str, Any]] = [
    {
        "track_id": "audra",
        "mic_track_id": "caleb",
        "closed_sec": 95.4,
        "copy_sec": 100.65,
        "open_sec": 100.77,
        "late_sec": 0.0,
        "match_r": 0.975733195254356,
        "abrupt": True,
    }
]


def test_the_fixture_audio_gives_exactly_the_pinned_leads(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    """Pins the judgment the onset cache stores, so a code change cannot leave stale leads.

    The stored leads are keyed on inputs, not on the code that reads them. If this fails,
    the judgment (``copy_leads`` or what it reads: ``bleed_latency.measure_pair``,
    ``envelope_lag``, ``level_profile``, ``sample_grid``, the mono downmix) now finds something
    else on this audio: bump ``align_reuse.ONSET_ALGO_VERSION`` so sidecars an older build
    wrote recompute, then update the leads below.
    """
    ws, _clipped, _normal = gated
    lanes = [t.id for t in ws.project.tracks if t.role == TrackRole.DIALOGUE]

    leads = clipped_onsets.clipped_leads(ws.project, lanes, 0.04)

    assert leads is not None
    rows = [asdict(lead) for lead in leads]
    # Every field exact, except the correlation: a float from a numpy reduction, so it
    # may differ in its last digits between platforms.
    assert [{**r, "match_r": 0.0} for r in rows] == [{**g, "match_r": 0.0} for g in GOLDEN_LEADS]
    assert [r["match_r"] for r in rows] == pytest.approx([g["match_r"] for g in GOLDEN_LEADS])


def _enospc(*_a: object, **_k: object) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("broken", ["write_json_atomic", "load_json_object"])
def test_a_sidecar_io_error_never_fails_the_pass(
    gated: tuple[ProjectWorkspace, float, float],
    decodes: _Decodes,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    ws, _clipped, _normal = gated
    monkeypatch.setattr(align_reuse, broken, _enospc)

    reports = [flag_clipped_word_starts(ws.project, defaults=load_defaults()) for _ in range(2)]

    assert decodes.count == 2
    assert [len(r.flagged) for r in reports] == [1, 1]
    assert reports[0] == reports[1]


def test_an_unwritable_sidecar_path_never_fails_the_step(
    gated: tuple[ProjectWorkspace, float, float],
) -> None:
    ws, _clipped, _normal = gated
    sidecar = align_reuse.onset_sidecar_path(ws.project)
    (sidecar / "inside").mkdir(parents=True)  # a non-empty directory: read and write both fail

    assert "1 word start missing" in _align(ws)
    assert "1 word start missing" in _align(ws)
    assert sidecar.is_dir()


def test_audio_that_changes_during_the_decode_is_not_stored(
    gated: tuple[ProjectWorkspace, float, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _clipped, _normal = gated
    real = clipped_onsets.timeline_levels

    def rewritten_meanwhile(*args: Any, **kwargs: Any) -> Any:
        levels = real(*args, **kwargs)
        _rewrite_lane(ws)
        return levels

    monkeypatch.setattr(clipped_onsets, "timeline_levels", rewritten_meanwhile)

    flag_clipped_word_starts(ws.project, defaults=load_defaults())

    assert not align_reuse.onset_sidecar_path(ws.project).exists()


# --- align_tracks parity with a forced full run (#2890) ----------------------------------

_ONSET_NOTE = re.compile(r"\d+ word starts? missing from (?:its|their) own tracks?.*$")


def _onset_note(summary: str) -> str:
    found = _ONSET_NOTE.search(summary)
    return found.group(0) if found else ""


def _full_state(ws: ProjectWorkspace) -> dict:
    project = ws.project
    return {
        "words": [
            [t.track_id, t.source_id, [w.model_dump() for w in t.words]]
            for t in project.transcripts
        ],
        "comments": [
            c.model_dump(exclude={"created_at", "updated_at", "anchored_revision"})
            for c in project.comments
        ],
        "clips": [c.model_dump() for c in project.clips],
    }


def _flag_comment_id(ws: ProjectWorkspace) -> str:
    [comment] = [c for c in ws.project.comments if c.author == "Align tracks"]
    return comment.id


def _edit_flag_body(ws: ProjectWorkspace) -> None:
    update_comment(ws.project, _flag_comment_id(ws), body="A person rewrote this flag.")


def _delete_flag(ws: ProjectWorkspace) -> None:
    ws.project.comments = [c for c in ws.project.comments if c.author != "Align tracks"]


def _rename_speaker(ws: ProjectWorkspace) -> None:
    track = ws.project.track_by_id("audra")
    assert track is not None
    track.speaker = "Audrey"


def _edit_word(ws: ProjectWorkspace) -> None:
    _audra_words(ws)[1].text = "So,"


def _unrelated_comment(ws: ProjectWorkspace) -> None:
    add_comment(ws.project, body="Nice take.", author="Host", timeline_start=3.0)


def _arm_align_reuse(ws: ProjectWorkspace) -> None:
    """Run until the reuse sidecars exist; the word is flagged and snapped by then."""
    for _ in range(3):
        _align(ws)
    ws.reload()
    assert _first_word(ws).snapped_from is not None
    # Without the stored judgment the next run is not the cached path and parity proves nothing.
    assert align_reuse.onset_sidecar_path(ws.project).is_file()


@pytest.mark.parametrize(
    "change",
    [_edit_flag_body, _delete_flag, _edit_word, _unrelated_comment],
    ids=[
        "onset-comment-edited",
        "onset-comment-deleted",
        "word-edited",
        "unrelated-comment",
    ],
)
def test_align_tracks_with_a_stored_judgment_equals_a_forced_full_run(
    gated: tuple[ProjectWorkspace, float, float],
    decodes: _Decodes,
    change: Callable[[ProjectWorkspace], None],
) -> None:
    """The cached run decodes nothing; otherwise it would compare a full pass with a full pass.

    (A speaker rename is in the key, so it decodes again: see the invalidation test.)
    """
    ws, _clipped, _normal = gated
    _arm_align_reuse(ws)
    change(ws)
    ws.save()
    before = ws.project.model_copy(deep=True)

    decodes.count = 0
    cached_summary = _align(ws)
    assert decodes.count == 0
    ws.reload()
    cached = _full_state(ws)

    restored = before.model_copy(deep=True)
    ws.project.transcripts = restored.transcripts
    ws.project.comments = restored.comments
    ws.project.clips = restored.clips
    ws.project.tracks = restored.tracks
    ws.save()
    directory = Path(ws.project.meta.workspace_dir) / "artifacts" / "alignment"
    for name in ("reuse.json", "onsets.json"):
        (directory / name).unlink(missing_ok=True)
    full_summary = _align(ws)
    ws.reload()

    assert _onset_note(cached_summary) == _onset_note(full_summary)
    assert cached == _full_state(ws)


def test_a_failed_decode_stores_nothing_and_the_next_readable_run_flags_the_word(
    gated: tuple[ProjectWorkspace, float, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, clipped, _normal = gated
    real = clipped_onsets.timeline_levels

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(5, "transient read error")

    monkeypatch.setattr(clipped_onsets, "timeline_levels", unreadable)
    for _ in range(3):
        _align(ws)
    ws.reload()

    assert not align_reuse.onset_sidecar_path(ws.project).exists()
    assert _first_word(ws).snapped_from is None
    assert _onset_comments(ws) == []

    monkeypatch.setattr(clipped_onsets, "timeline_levels", real)
    summary = _align(ws)
    ws.reload()

    assert "1 word start missing" in summary
    assert _first_word(ws).snapped_from is not None and _first_word(ws).start > clipped
    assert len(_onset_comments(ws)) == 1
