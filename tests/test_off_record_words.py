"""#6739: words on a recording that no clip plays stay out of everything that reads the transcript."""

from __future__ import annotations

import array
import json
import math
import shutil
import wave

import pytest

from podcast_mcp.edits.audition_context import build_audition_context
from podcast_mcp.edits.join_speech import _words_for_source
from podcast_mcp.edits.review_triage import build_review_triage_bundle
from podcast_mcp.edits.transcript_correct import list_low_confidence
from podcast_mcp.edits.transcript_precorrect import _scan_garble_hits
from podcast_mcp.edits.transcript_refine_status import build_refine_brief
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.edits.transcript_search import search_transcript
from podcast_mcp.edits.transcript_timing import WordTimingTarget
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import combined_transcript_rows, merge_project_transcripts
from podcast_mcp.export.transcript import render_transcript_formats
from podcast_mcp.gui.mapper import (
    GuestWords,
    guest_transcript,
    map_edit_boundaries,
    map_transcript_utterances_to_timeline,
)
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    SessionSuggestion,
    SourceRecording,
    StagedTake,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.transcript import TranscriptService
from podcast_mcp.services.media._video_export_pieces import piece_relative_words
from podcast_mcp.services.media.bounce import BounceRequest, BounceService

SECRET = "zebrasecret"
SOURCE = "rec-0123456789ab-0-guest-0"


@pytest.fixture
def ws(minimal_project, sample_wav):
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    rel = f"raw/{SOURCE}.wav"
    shutil.copy(sample_wav, project.workspace_path() / rel)
    project.tracks = [
        Track(
            id="guest",
            label="Guest",
            speaker="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=rel, duration_sec=7.0, sample_rate=48000, channels=1),
        )
    ]
    project.sources = [SourceRecording(id=SOURCE, path=rel, speaker="Guest", label=SOURCE)]
    project.clips = [
        _clip("a", 0.0, 2.0, 0.0),
        _clip("b", 5.0, 7.0, 2.0),
    ]
    project.transcripts = [
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="alpha", start=1.4, end=1.8, confidence=0.1),
                TranscriptWord(
                    text=f"{SECRET}.",
                    start=2.2,
                    end=2.6,
                    confidence=0.1,
                    suspect_hallucination=True,
                ),
                TranscriptWord(text="omega", start=5.5, end=6.0, confidence=0.1),
            ],
        )
    ]
    project.combined_transcript = merge_project_transcripts(project)
    return ws


def _clip(clip_id: str, start: float, end: float, at: float) -> Clip:
    return Clip(
        id=clip_id,
        track_id="guest",
        source_id=SOURCE,
        source_start=start,
        source_end=end,
        timeline_start=at,
    )


def _defaults(ws):
    return ws.effective_config()


def _view(project):
    return map_transcript_utterances_to_timeline(
        project,
        {"utterances": [u.model_dump() for u in merge_project_transcripts(project).utterances]},
    )


SURFACES = {
    "stored_combined": lambda ws: ws.project.combined_transcript.model_dump(),
    "combined_rows": lambda ws: combined_transcript_rows(ws.project),
    "search": lambda ws: [
        m.text for m in search_transcript(ws.project, SECRET, defaults=_defaults(ws))
    ],
    "transcript_get_raw": lambda ws: TranscriptService(ws).get(),
    "transcript_get_combined": lambda ws: TranscriptService(ws).get(combined=True),
    "transcript_get_timestamps": lambda ws: TranscriptService(ws).get(format="timestamps"),
    "exports": lambda ws: render_transcript_formats(
        ws.project, _defaults(ws), ("txt", "md", "readable.txt", "srt", "vtt")
    ),
    "part_exports": lambda ws: render_transcript_formats(
        ws.project, _defaults(ws), ("txt", "md", "srt", "vtt"), window=(0.0, 4.0)
    ),
    "gui_view": lambda ws: _view(ws.project),
    "guest_view": lambda ws: guest_transcript(_view(ws.project), words=GuestWords.SELECTABLE),
    "join_cutaway": lambda ws: map_edit_boundaries(ws.project),
    "video_burn_in": lambda ws: piece_relative_words(
        SessionTimeline(ws.project), ws.project, 0.0, 4.0
    ),
    "low_confidence": lambda ws: list_low_confidence(ws.project, 0.5),
    "review_triage": lambda ws: build_review_triage_bundle(ws.project, defaults=_defaults(ws)),
    "audition_context": lambda ws: build_audition_context(
        ws.project,
        0.0,
        4.0,
        render_visual_pngs=False,
        include_dsp=False,
        include_prosody=False,
        defaults=_defaults(ws),
    ),
    "word_timing_neighbors": lambda ws: TranscriptService(ws).word_timing_context(
        WordTimingTarget("guest", None, 0)
    ),
    "garble_hits": lambda ws: _scan_garble_hits(ws.project, ["zebra"]),
    "join_neighbour_words": lambda ws: [
        w.text for w in _words_for_source(ws.project, "guest", SOURCE)
    ],
    "refine_brief": lambda ws: build_refine_brief(ws.project, _defaults(ws)),
    "replace_preview": lambda ws: [
        m.record() for m in plan_transcript_replacement(ws.project, SECRET, "x").matches
    ],
}


@pytest.mark.parametrize("surface", SURFACES)
def test_paused_words_stay_out(ws, surface):
    assert SECRET not in json.dumps(SURFACES[surface](ws), default=str)


def test_bounces_carry_none_of_the_hidden_audio(ws):
    project = ws.project
    frames = array.array(
        "h",
        (
            int(12000 * math.sin(i * 0.05)) if 2.5 * 48000 <= i < 4.5 * 48000 else 0
            for i in range(7 * 48000)
        ),
    )
    with wave.open(str(project.workspace_path() / project.sources[0].path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(48000)
        out.writeframes(frames.tobytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    (bounced,) = BounceService(ws).bounce(BounceRequest(formats=["wav"]))
    with wave.open(str(bounced), "rb") as result:
        assert set(result.readframes(result.getnframes())) == {0}


def test_burned_in_captions_skip_words_another_recording_would_place(ws):
    project = ws.project
    other = "rec-0123456789ab-1-guest-0"
    rel = f"raw/{other}.wav"
    shutil.copy(project.workspace_path() / project.sources[0].path, project.workspace_path() / rel)
    project.sources.append(SourceRecording(id=other, path=rel, speaker="Guest", label=other))
    project.clips.append(_clip("c", 2.0, 5.0, 4.0).model_copy(update={"source_id": other}))
    words = piece_relative_words(SessionTimeline(project), project, 0.0, 8.0)
    assert SECRET not in json.dumps(words)


def test_dragging_the_audio_back_brings_the_words_back(ws):
    project = ws.project
    project.clips[0].source_end = 4.0
    assert SECRET in TranscriptService(ws).get()
    assert [m.text for m in search_transcript(project, SECRET, defaults=_defaults(ws))]
    assert SECRET in json.dumps(_view(project))


def test_word_indices_and_the_stored_words_are_unchanged(ws):
    raw = json.loads(TranscriptService(ws).get())[0]["words"]
    assert [w["text"] for w in raw] == ["alpha", "", "omega"]
    assert ws.project.transcripts[0].words[1].text == f"{SECRET}."


def test_words_of_a_staged_take_stay_readable_up_to_its_on_record_length(ws):
    project = ws.project
    project.clips = []
    project.editorial.session_suggestions = [
        SessionSuggestion(
            id="s1",
            kind="insert",
            session_id="0123456789ab",
            session_number=1,
            at_sec=0.0,
            takes=[
                StagedTake(
                    take_index=0,
                    track_id="guest",
                    track_label="Guest",
                    segment_index=0,
                    source_id=SOURCE,
                    offset_s=0.0,
                    duration_s=2.0,
                )
            ],
        )
    ]
    raw = json.loads(TranscriptService(ws).get())[0]["words"]
    assert [w["text"] for w in raw] == ["alpha", "", ""]


def test_uploaded_recordings_only(ws):
    project = ws.project
    project.sources[0].id = "imported"
    for clip in project.clips:
        clip.source_id = "imported"
    assert SECRET in TranscriptService(ws).get()


@pytest.mark.parametrize("replacement", ["delta", "delta echo"])
def test_replacing_a_heard_word_saves_it_and_keeps_the_hidden_words(ws, replacement):
    service = TranscriptService(ws)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
        preview = service.preview_transcript_replacement("alpha", replacement)
        assert service.replace_transcript_matches("alpha", replacement, preview.preview_token) == 1
    ws.reload()
    texts = [word.text for word in ws.project.transcripts[0].words]
    assert texts == [*replacement.split(), f"{SECRET}.", "omega"]
