"""The pending-window key hashes the transcript words approving the edit reads, not every word (#2361)."""

from __future__ import annotations

import array
import math
import wave
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pending_preview import resolve_pending_preview
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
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


def test_a_far_word_edit_moves_the_suggested_window_key(minimal_project: Path) -> None:
    ws = _tone_project(minimal_project, _cut())
    before = _keys(ws)["suggested"]
    for track, index, change in (
        (1, 2, _shift_both(0.05)),
        (1, 2, _flip("suppressed")),
        (1, -2, _set("text", "changed")),
        (0, 2, _set("text", "changed")),
        (0, -2, _shift_both(0.1)),
    ):
        restore = _restoring(ws, track, index, change)
        assert _keys(ws)["suggested"] != before
        restore()
        assert _keys(ws)["suggested"] == before


def test_a_far_word_reuses_the_cached_current_window_and_a_fresh_render_is_the_same_file(
    minimal_project: Path,
) -> None:
    from podcast_mcp.services.document import PlayService

    ws = _tone_project(minimal_project, _cut())
    play = PlayService(ws)
    play.warm_pending_preview("cut")
    cached = play.pending_preview_cached_wav("cut", mode="current")
    assert cached is not None
    assert play.pending_preview_cached_wav("cut", mode="suggested") is not None
    before = cached.read_bytes()
    words = ws.project.transcripts[1].words
    words[2].start += 0.05
    words[2].suppressed = True
    words[-2].text = "changed"
    assert play.pending_preview_cached_wav("cut", mode="current") == cached
    assert play.pending_preview_cached_wav("cut", mode="suggested") is None
    fresh = play.play_pending_preview("cut", mode="current", dry_run=True, rerender=True)
    assert fresh.wav_path == cached
    assert fresh.wav_path.read_bytes() == before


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


def test_current_preview_uses_the_stem_rebuilt_after_a_suppressed_flip(
    minimal_project: Path,
) -> None:
    from fastapi.testclient import TestClient

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.models.episode import ProcessingChain, ProcessingEffect
    from podcast_mcp.project.store import WriteGrantKind, write_grant
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document import PlayService

    ws = _tone_project(minimal_project, _cut())
    host = ws.project.track_by_id("host")
    assert host is not None
    host.transcript_gate = True
    ws.project.processing_chains = [
        ProcessingChain(track_id="host", effects=[ProcessingEffect(effect="loudnorm")])
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    params = {"path": str(minimal_project), "edit_id": "cut", "mode": "current"}

    def stems() -> list[str]:
        play = PlayService(ProjectWorkspace.open(minimal_project))
        return play._stem_window_tracks(play.project)

    with TestClient(create_app()) as client:
        assert client.get("/api/pending-preview", params=params).status_code == 200
        assert stems() == ["host"]

        change = client.post(
            "/api/document/command",
            params={"path": str(minimal_project)},
            json={
                "type": "SetTranscriptWordSuppressed",
                "payload": {"track_id": "host", "word_index": 2, "suppressed": True},
                "client_id": "studio-test",
                "client_seq": 1,
            },
        )
        assert change.status_code == 200
        assert change.json()["command"]["payload"]["result"]["suppressed"] is True
        assert stems() == []

        with write_grant(WriteGrantKind.DISPATCHER):
            cold_preview = client.get("/api/pending-preview", params=params)
        assert cold_preview.status_code == 200
        assert stems() == ["host"]
        warm_preview = client.get("/api/pending-preview", params=params)
        assert warm_preview.status_code == 200
        assert cold_preview.content == warm_preview.content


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
