"""Setting a track to Music takes what was found in its speech out of the show (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pause_policy_public_helpers import room, write_wav
from podcast_mcp.edits.pause_excess import played_pauses
from podcast_mcp.edits.transcript_search import phrase_matches
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import combined_transcript_rows, merge_project_transcripts
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.gui.assembler import build_project_view
from podcast_mcp.models import (
    EditDecision,
    EpisodeProject,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, EpisodeService
from podcast_mcp.services.media._video_export_pieces import CaptionWords

pytestmark = pytest.mark.unscoped_ok


@pytest.fixture
def ws(minimal_project: Path) -> ProjectWorkspace:
    project = load_project(minimal_project)
    project.tracks = [
        Track(id=tid, label=tid, media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=10.0))
        for tid in ("host", "song")
    ]
    project.transcripts = [
        Transcript(track_id=tid, words=[TranscriptWord(text=text, start=1.0, end=1.5)])
        for tid, text in (("host", "hello"), ("song", "la"))
    ]
    project.combined_transcript = merge_project_transcripts(project)
    project.edit_decisions = [
        EditDecision(id=f"{tid}-{n}", track_id=tid, start=2.0, end=2.3, applied=False, reason=why)
        for tid in ("host", "song")
        for n, why in enumerate(("filler:um", "pause:2.90s", "too loud here"))
    ]
    for seed, track in enumerate(project.tracks):
        write_wav(Path(project.workspace_dir) / track.media.path, room(10.0, seed=seed))
    save_project(project, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _texts(ws: ProjectWorkspace) -> tuple[list[str], list[str], list[str]]:
    combined = ws.project.combined_transcript
    return (
        [row[5] for row in combined_transcript_rows(ws.project)],
        [word.word.text for _run, words in heard_word_runs(ws.project) for word in words],
        [u.text for u in combined.utterances] if combined is not None else [],
    )


def _set_role(ws: ProjectWorkspace, role: str) -> None:
    EpisodeService(ws).set_track_meta("song", role=role)


def test_lyrics_leave_the_script_and_the_captions_until_the_track_is_a_voice_again(ws) -> None:
    _set_role(ws, "music")
    assert _texts(ws) == (["hello"], ["hello"], ["hello"])
    assert [t.track_id for t in ws.project.transcripts] == ["host", "song"]
    _set_role(ws, "dialogue")
    assert [sorted(texts) for texts in _texts(ws)] == [["hello", "la"]] * 3


def test_what_tighten_found_in_it_leaves_the_queue(ws) -> None:
    everything = {edit.id for edit in ws.project.edit_decisions}
    EpisodeService(ws).set_track_meta("song", label="Theme")
    assert {edit.id for edit in ws.project.edit_decisions} == everything
    _set_role(ws, "music")
    left = {edit.id for edit in ws.project.edit_decisions}
    assert left == everything - {"song-0", "song-1"}
    ws.undo()
    assert {edit.id for edit in ws.project.edit_decisions} == everything


def test_tighten_leaves_the_song_alone(ws) -> None:
    _set_role(ws, "music")
    ws.mutate("before", "um", lambda p: _say(p, "um"))
    EditService(ws).propose_tighten_unchecked()
    assert "song" not in {e.track_id for e in ws.project.edit_decisions if e.reason == "filler:um"}


def test_shorten_gaps_looks_at_voices_only(ws) -> None:
    ws.mutate("before", "later", lambda p: _say(p, "later"))

    def excess() -> set[str]:
        return {track for track, _, _ in played_pauses(SessionTimeline(ws.project), 1.0)}

    assert "song" in excess()
    _set_role(ws, "music")
    assert "song" not in excess()


def test_burned_in_captions_leave_the_lyrics_out(ws) -> None:
    def shown() -> list[str]:
        words = CaptionWords(SessionTimeline(ws.project), ws.project)
        return [text for _track, _start, _end, text in words.in_piece(0.0, 10.0)]

    assert sorted(shown()) == ["hello", "la"]
    _set_role(ws, "music")
    assert shown() == ["hello"]


def test_search_finds_lyrics_only_on_their_own_track(ws) -> None:
    _set_role(ws, "music")
    assert phrase_matches(ws.project, "la") == []
    for named in ({"track_id": "song"}, {"speaker": "song"}):
        assert [m.track_id for m in phrase_matches(ws.project, "la", **named)] == ["song"]


def test_a_song_silenced_as_bleed_stays_out_of_the_script(ws) -> None:
    ws.mutate("before", "suppress", lambda p: _suppress(p))
    assert "song" in _script_tracks(ws)
    _set_role(ws, "music")
    assert "song" not in _script_tracks(ws)


def _say(project: EpisodeProject, text: str) -> None:
    for transcript in project.transcripts:
        transcript.words.append(TranscriptWord(text=text, start=4.0, end=4.4))


def _suppress(project: EpisodeProject) -> None:
    for word in project.transcripts[1].words:
        word.suppressed = True


def _script_tracks(ws: ProjectWorkspace) -> set[str]:
    view = build_project_view(ws).model_dump()
    return {row["track_id"] for row in view["transcript"]["utterances"]}
