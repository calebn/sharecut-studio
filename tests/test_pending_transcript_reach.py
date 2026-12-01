"""The pending-window key hashes the transcript words approving the edit reads, not every word (#2361)."""

from __future__ import annotations

import array
import json
import math
import random
import wave
from collections.abc import Callable
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pending_preview import apply_for_suggested, resolve_pending_preview
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

DEFAULTS = load_defaults()
NOISE = {"id", "at", "applied_at", "created_at", "timestamp", "ts", "time"}
RATE, SECONDS = 8000, 60


def _cut(**changes: object) -> EditDecision:
    fields: dict[str, object] = {
        "id": "cut",
        "track_id": "host",
        "type": EditDecisionType.REMOVE,
        "start": 30.0,
        "end": 30.6,
        "scope": "session",
        "replace_gap_sec": 0.9,
        "crossfade_ms": 10,
        "review_required": True,
        "applied": False,
    }
    fields.update(changes)
    return EditDecision(**fields)


def _words(track_id: str, skip: Callable[[int], bool]) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=f"w{n}", start=n + 0.1, end=n + 0.4)
        for n in range(2, 58)
        if not skip(n)
    ]


def _tone_project(minimal_project: Path, edit: EditDecision, host_skip=lambda n: False):
    from podcast_mcp.services.app import ProjectWorkspace

    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    for index, track_id in enumerate(("host", "guest")):
        samples = array.array(
            "h",
            (
                int(
                    6000
                    * (
                        0.001
                        if any(abs(i / RATE - edge) < 0.16 for edge in (edit.start, edit.end))
                        else 1
                    )
                    * math.sin(2 * math.pi * (330 + 110 * index) * i / RATE)
                    * (0.55 + 0.45 * math.sin(2 * math.pi * 3 * i / RATE))
                )
                if track_id == "host" or not 27 * RATE <= i < 33 * RATE
                else 0
                for i in range(SECONDS * RATE)
            ),
        )
        with wave.open(str(root / "raw" / f"{track_id}.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(RATE)
            audio.writeframes(samples.tobytes())
    ws.project.tracks = [
        Track(
            id=track_id,
            label=track_id,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=SECONDS),
        )
        for track_id in ("host", "guest")
    ]
    ws.project.clips = [
        Clip(id=f"{tid}-full", track_id=tid, source_start=0, source_end=SECONDS, timeline_start=0)
        for tid in ("host", "guest")
    ]
    ws.project.timeline.duration_sec = float(SECONDS)
    ws.project.edit_decisions = [edit]
    ws.project.transcripts = [
        Transcript(track_id="host", words=_words("host", host_skip)),
        Transcript(track_id="guest", words=_words("guest", lambda n: 27 <= n < 33)),
    ]
    return ws


def _keys(ws) -> dict[str, Path]:
    from podcast_mcp.services.document import PlayService

    play = PlayService(ws)
    window = resolve_pending_preview(ws.project, "cut", pad_sec=0.5)
    return {side: play._pending_window_path(window, side) for side in ("current", "suggested")}


def _edit_word(ws, track: int, index: int, change: Callable[[TranscriptWord], None]) -> None:
    change(ws.project.transcripts[track].words[index])


def _restoring(ws, track: int, index: int, change: Callable[[TranscriptWord], None]):
    words = ws.project.transcripts[track].words
    original = words[index].model_copy(deep=True)
    change(words[index])
    return lambda: words.__setitem__(index, original)


def _shift_both(delta: float) -> Callable[[TranscriptWord], None]:
    def shift(w: TranscriptWord) -> None:
        w.start, w.end = w.start + delta, w.end + delta

    return shift


def _flip(name: str) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, name, not getattr(w, name))


def _set(name: str, value: object) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, name, value)


PERTURBATIONS: dict[str, Callable[[TranscriptWord], None]] = {
    "start-0.3": lambda w: setattr(w, "start", w.start - 0.3),
    "end+0.3": lambda w: setattr(w, "end", w.end + 0.3),
    "both+0.1": _shift_both(0.1),
    "both-2": _shift_both(-2.0),
    "suppressed": _flip("suppressed"),
    "hallucination": _flip("suspect_hallucination"),
    "text-um": _set("text", "um"),
    "confidence": _set("confidence", 0.05),
    "audibility": _set("audibility_status", "inaudible"),
    "dominant": _set("dominant_track", "guest"),
    "speaker": _set("speaker_match_track", "guest"),
    "timing": _set("timing_edited", True),
}


def test_a_transcript_edit_anywhere_leaves_the_current_window_key(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["current"]
    for track, index, change in (
        (1, 2, _shift_both(0.05)),
        (1, -2, _set("text", "changed")),
        (0, 28, _set("text", "changed")),
        (0, 28, _shift_both(0.05)),
        (0, 27, _flip("suspect_hallucination")),
        (0, 5, _set("audibility_status", "inaudible")),
    ):
        _edit_word(ws, track, index, change)
        assert _keys(ws)["current"] == before


def test_a_far_word_edit_leaves_the_suggested_window_key(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["suggested"]
    for track, index, change in (
        (1, 2, _shift_both(0.05)),
        (1, 2, _flip("suppressed")),
        (1, -2, _set("text", "changed")),
        (0, 2, _set("text", "changed")),
        (0, -2, _shift_both(0.1)),
    ):
        _edit_word(ws, track, index, change)
        assert _keys(ws)["suggested"] == before


def test_a_far_word_reuses_the_cached_windows_and_a_fresh_render_is_the_same_file(
    minimal_project: Path,
) -> None:
    from podcast_mcp.services.document import PlayService

    ws = _tone_project(minimal_project, _cut())
    play = PlayService(ws)
    play.warm_pending_preview("cut")
    cached = {
        mode: play.pending_preview_cached_wav("cut", mode=mode) for mode in ("current", "suggested")
    }
    assert all(cached.values())
    before = {mode: path.read_bytes() for mode, path in cached.items()}
    words = ws.project.transcripts[1].words
    words[2].start += 0.05
    words[2].suppressed = True
    words[-2].text = "changed"
    again = {
        mode: play.pending_preview_cached_wav("cut", mode=mode) for mode in ("current", "suggested")
    }
    assert again == cached
    for mode in ("current", "suggested"):
        fresh = play.play_pending_preview("cut", mode=mode, dry_run=True, rerender=True)
        assert fresh.wav_path == cached[mode]
        assert fresh.wav_path.read_bytes() == before[mode]


def test_a_word_beside_the_cut_moves_the_suggested_key(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["suggested"]
    for index in (28, 30):
        for name in ("both+0.1", "suppressed"):
            restore = _restoring(ws, 0, index, PERTURBATIONS[name])
            assert _keys(ws)["suggested"] != before
            restore()
            assert _keys(ws)["suggested"] == before


def test_a_word_beside_the_cut_leaves_the_current_window_key(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["current"]
    for index in (28, 30):
        for name in ("both+0.1", "suppressed"):
            restore = _restoring(ws, 0, index, PERTURBATIONS[name])
            assert _keys(ws)["current"] == before
            restore()


def test_a_gated_track_keys_both_windows_on_a_far_suppressed_flip(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    guest = ws.project.track_by_id("guest")
    assert guest is not None
    guest.transcript_gate = True
    before = _keys(ws)
    _edit_word(ws, 1, 2, _flip("suppressed"))
    after = _keys(ws)
    assert after["current"] != before["current"]
    assert after["suggested"] != before["suggested"]


def test_a_changed_ignored_word_moves_both_window_keys(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)
    _edit_word(ws, 1, 2, _flip("ignored"))
    after = _keys(ws)
    assert after["current"] != before["current"]
    assert after["suggested"] != before["suggested"]


def test_a_replaced_transcript_moves_the_suggested_key_when_it_changes_a_near_word(
    minimal_project: Path,
) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["suggested"]
    words = [w.model_copy(deep=True) for w in ws.project.transcripts[0].words]
    words[28].end += 0.05
    ws.project.transcripts = [Transcript(track_id="host", words=words), ws.project.transcripts[1]]
    assert _keys(ws)["suggested"] != before


@pytest.mark.parametrize("change", ({"type": EditDecisionType.MUTE}, {"timebase": "timeline"}))
def test_an_edit_the_narrow_key_does_not_cover_keys_every_word(
    minimal_project: Path, change: dict[str, object]
) -> None:
    ws = _tone_project(minimal_project, _cut(**change))
    before = _keys(ws)["suggested"]
    _edit_word(ws, 1, 2, _flip("suppressed"))
    assert _keys(ws)["suggested"] != before


def test_a_multi_source_project_keys_every_word(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    ws.project.transcripts[0].source_id = "s1"
    before = _keys(ws)["suggested"]
    _edit_word(ws, 1, 2, _flip("suppressed"))
    assert _keys(ws)["suggested"] != before


def _approved(project: EpisodeProject) -> str:
    copy = project.model_copy(deep=True)
    try:
        window = resolve_pending_preview(copy, "cut", pad_sec=0.5)
        end = apply_for_suggested(copy, window, defaults=DEFAULTS)
    except Exception as error:
        return json.dumps(["raised", type(error).__name__, str(error)])
    dump = copy.model_dump(mode="json", exclude={"transcript_data"})

    def strip(value: object) -> object:
        if isinstance(value, dict):
            return {k: strip(v) for k, v in sorted(value.items()) if k not in NOISE}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    return json.dumps([round(end, 6), strip(dump)], sort_keys=True, default=str)


def test_every_transcript_change_that_alters_the_approved_cut_moves_the_suggested_key(
    minimal_project: Path,
) -> None:
    ws = _tone_project(minimal_project, _cut(reason="filler:acoustic"))
    approved, key = _approved(ws.project), _keys(ws)["suggested"]
    rng = random.Random(7)
    cases = [
        (track, index, name)
        for track in (0, 1)
        for index in range(len(ws.project.transcripts[track].words))
        if abs(ws.project.transcripts[track].words[index].start - 30.0) < 8.0
        for name in rng.sample(sorted(PERTURBATIONS), 4)
    ]
    moved = []
    for track, index, name in cases:
        restore = _restoring(ws, track, index, PERTURBATIONS[name])
        if _approved(ws.project) != approved and _keys(ws)["suggested"] == key:
            moved.append((track, index, name))
        restore()
    assert moved == []


def test_the_kept_word_after_a_filler_is_keyed_however_far_it_lies(minimal_project: Path) -> None:
    edit = _cut(reason="filler:acoustic", start=42.0, end=42.4)
    ws = _tone_project(minimal_project, edit, host_skip=lambda n: 41 <= n < 56)
    before = _keys(ws)["suggested"]
    host = ws.project.transcripts[0].words
    after = next(i for i, w in enumerate(host) if w.start >= edit.end)
    for name in ("both+0.1", "suppressed"):
        restore = _restoring(ws, 0, after, PERTURBATIONS[name])
        assert _keys(ws)["suggested"] != before
        restore()


@pytest.mark.parametrize("spanning", (False, True))
def test_the_nearest_kept_word_left_of_the_window_is_keyed_beside_a_spanning_word(
    minimal_project: Path, spanning: bool
) -> None:
    from podcast_mcp.edits.pending_preview import approve_transcript_inputs

    ws = _tone_project(minimal_project, _cut(reason="filler:acoustic"))
    if spanning:
        bleed = TranscriptWord(text="bleed", start=21.0, end=25.0, suppressed=True)
        ws.project.transcripts[0].words = sorted(
            [*ws.project.transcripts[0].words, bleed], key=lambda w: w.start
        )
    words = ws.project.transcripts[0].words
    index = next(i for i, w in enumerate(words) if abs(w.start - 22.1) < 1e-6)
    edit = ws.project.edit_decisions[0]
    before = approve_transcript_inputs(ws.project, edit, defaults=DEFAULTS)
    key = _keys(ws)["suggested"]
    restore = _restoring(ws, 0, index, PERTURBATIONS["end+0.3"])
    assert approve_transcript_inputs(ws.project, edit, defaults=DEFAULTS) != before
    assert _keys(ws)["suggested"] != key
    restore()
