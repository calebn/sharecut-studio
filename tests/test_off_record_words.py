"""#6739: words on a recording that no clip plays stay out of everything that reads the transcript."""

from __future__ import annotations

import array
import json
import math
import shutil
import wave

import pytest

from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.glossary_plan import (
    apply_glossary_plan,
    count_glossary_hits,
    plan_glossary_fixes,
)
from podcast_mcp.edits.join_speech import _words_for_source
from podcast_mcp.edits.review_triage import build_review_triage_bundle
from podcast_mcp.edits.transcript_correct import list_low_confidence
from podcast_mcp.edits.transcript_lines import TranscriptPart
from podcast_mcp.edits.transcript_precorrect import (
    _scan_garble_hits,
    run_glossary_pass,
    run_precorrect_transcript,
)
from podcast_mcp.edits.transcript_refine_status import build_refine_brief
from podcast_mcp.edits.transcript_replace import plan_transcript_replacement
from podcast_mcp.edits.transcript_search import search_transcript
from podcast_mcp.edits.transcript_timing import WordTimingTarget
from podcast_mcp.engines import off_record
from podcast_mcp.engines.off_record import heard_transcript
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.engines.utterance_runs import combined_transcript_rows, merge_project_transcripts
from podcast_mcp.export.transcript import render_transcript_formats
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
from podcast_mcp.models.words_revision import bump_words_revision
from podcast_mcp.project.history.held_words import with_words_quoted
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.project.transcript_context import ReplacementRule, TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import GuestWords
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document.transcript import TranscriptService
from podcast_mcp.services.document_sync.projection_mapper import (
    map_edit_boundaries,
)
from podcast_mcp.services.media._video_export_pieces import CaptionWords
from podcast_mcp.services.media.bounce import BounceRequest, BounceService
from transcript_word_helpers import map_seated as map_transcript_utterances_to_timeline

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


def _read_json(ws) -> str:
    return TranscriptService(ws).read(TranscriptPart(), format="json")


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
    "transcript_get_raw": lambda ws: _read_json(ws),
    "transcript_get_combined": lambda ws: TranscriptService(ws).read(
        TranscriptPart(), format="json", combined=True
    ),
    "transcript_get_timestamps": lambda ws: TranscriptService(ws).read(TranscriptPart()),
    "exports": lambda ws: render_transcript_formats(
        ws.project, _defaults(ws), ("txt", "md", "readable.txt", "srt", "vtt")
    ),
    "part_exports": lambda ws: render_transcript_formats(
        ws.project, _defaults(ws), ("txt", "md", "srt", "vtt"), window=(0.0, 4.0)
    ),
    "gui_view": lambda ws: _view(ws.project),
    "guest_view": lambda ws: guest_transcript(_view(ws.project), words=GuestWords.SELECTABLE),
    "join_cutaway": lambda ws: map_edit_boundaries(ws.project),
    "video_burn_in": lambda ws: CaptionWords(SessionTimeline(ws.project), ws.project).in_piece(
        0.0, 4.0
    ),
    "low_confidence": lambda ws: list_low_confidence(ws.project, 0.5),
    "review_triage": lambda ws: build_review_triage_bundle(ws.project, defaults=_defaults(ws)),
    "audition_context": lambda ws: build_audition_context(
        ws.project,
        0.0,
        4.0,
        options=AuditionOptions(render_visual_pngs=False, include_dsp=False, include_prosody=False),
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


@pytest.mark.parametrize("surface", SURFACES)
def test_paused_words_stay_out_after_a_new_transcription(ws, surface):
    archive_unplayed_words(ws.project, {t.key for t in ws.project.transcripts})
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
    words = CaptionWords(SessionTimeline(project), project).in_piece(0.0, 8.0)
    assert SECRET not in json.dumps(words)


def test_dragging_the_audio_back_brings_the_words_back(ws):
    project = ws.project
    project.clips[0].source_end = 4.0
    assert SECRET in _read_json(ws)
    assert [m.text for m in search_transcript(project, SECRET, defaults=_defaults(ws))]
    assert SECRET in json.dumps(_view(project))


def test_word_indices_and_the_stored_words_are_unchanged(ws):
    raw = json.loads(_read_json(ws))["tracks"][0]["words"]
    assert [w["text"] for w in raw] == ["alpha", "", "omega"]
    assert ws.project.transcripts[0].words[1].text == f"{SECRET}."


def test_a_cut_names_the_words_as_they_read(ws):
    for expected in (None, "alpha omega"):
        assert EditService(ws).words_to_cut("guest", 0, 2, None, expected) == "alpha omega"


def test_a_waiting_fix_does_not_quote_a_hidden_word(ws):
    corrections = [{"word_index": n, "text": "x"} for n in (0, 1)]
    fixes = {"track_id": "guest", "corrections": corrections}
    rows = with_words_quoted(ws.project, "VerifyTranscript", fixes)["corrections"]
    assert [row.get("expected_text") for row in rows] == ["alpha", None]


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
    raw = json.loads(_read_json(ws))["tracks"][0]["words"]
    assert [w["text"] for w in raw] == ["alpha", "", ""]


def test_uploaded_recordings_only(ws):
    project = ws.project
    project.sources[0].id = "imported"
    for clip in project.clips:
        clip.source_id = "imported"
    assert SECRET in _read_json(ws)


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


def _staged(duration_s: float) -> SessionSuggestion:
    return SessionSuggestion(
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
                duration_s=duration_s,
            )
        ],
    )


@pytest.fixture
def computed(monkeypatch):
    calls = []
    compute = off_record._off_record_indices

    def counting(transcript, spans):
        calls.append(spans)
        return compute(transcript, spans)

    monkeypatch.setattr(off_record, "_off_record_indices", counting)
    bump_words_revision()
    return calls


def _heard_texts(project):
    return [word.text for word in heard_transcript(project, project.transcripts[0]).words]


def test_unchanged_reads_reuse_one_hidden_set(ws, computed):
    project = ws.project
    first = heard_transcript(project, project.transcripts[0])
    rows = combined_transcript_rows(project)
    assert heard_transcript(project, project.transcripts[0]) is first
    assert combined_transcript_rows(project) is rows
    map_edit_boundaries(project)
    assert len(computed) == 1


def test_a_clip_edit_updates_the_hidden_set(ws, computed):
    project = ws.project
    assert _heard_texts(project) == ["alpha", "", "omega"]
    project.clips[0].source_end = 4.0
    assert _heard_texts(project) == ["alpha", f"{SECRET}.", "omega"]
    project.clips[0].source_end = 2.0
    assert _heard_texts(project) == ["alpha", "", "omega"]
    assert len(computed) == 3


def test_a_staged_change_updates_the_hidden_set(ws, computed):
    project = ws.project
    project.clips = []
    project.editorial.session_suggestions = [_staged(2.0)]
    assert _heard_texts(project) == ["alpha", "", ""]
    project.editorial.session_suggestions[0].takes[0].duration_s = 4.0
    assert _heard_texts(project) == ["alpha", f"{SECRET}.", ""]
    project.editorial.session_suggestions = []
    assert _heard_texts(project) == ["", "", ""]
    assert len(computed) == 3


def test_a_word_edit_updates_the_hidden_set(ws, computed):
    project = ws.project
    assert _heard_texts(project) == ["alpha", "", "omega"]
    project.transcripts[0].words[1].retime(5.1, 5.4)
    assert _heard_texts(project) == ["alpha", f"{SECRET}.", "omega"]
    project.transcripts[0].words.append(TranscriptWord(text="late", start=3.0, end=3.4))
    assert _heard_texts(project) == ["alpha", f"{SECRET}.", "omega", ""]
    assert len(computed) == 3


def test_a_reassigned_transcript_field_reaches_the_heard_view(ws):
    project = ws.project
    stored = project.transcripts[0]
    assert not heard_transcript(project, stored).user_edited
    stored.user_edited = True
    assert heard_transcript(project, stored).user_edited


def test_a_project_without_record_recordings_does_no_work(ws, computed, monkeypatch):
    project = ws.project
    project.sources[0].id = "imported"
    monkeypatch.setattr(
        type(project), "equivalent_source_ids", lambda *a: pytest.fail("looked up recordings")
    )
    assert heard_transcript(project, project.transcripts[0]) is project.transcripts[0]
    assert computed == []


def test_audition_context_skips_a_word_that_barely_plays(ws):
    ws.project.transcripts[0].words[1].retime(1.9, 2.6)
    out = SURFACES["audition_context"](ws)
    assert SECRET not in json.dumps(out, default=str)


def _zebra_rule() -> TranscriptContext:
    return TranscriptContext(replacements=[ReplacementRule(SECRET, "horse", "word")])


def test_glossary_passes_neither_count_nor_change_hidden_words(ws):
    project = ws.project
    ctx = _zebra_rule()
    assert count_glossary_hits(project, ctx, ctx.glossary_rules()[0]) == 0
    assert plan_glossary_fixes(project, ctx).count == 0
    apply_glossary_plan(plan_glossary_fixes(project, ctx))
    assert run_glossary_pass(project, ctx, dry_run=False)["count"] == 0
    assert project.transcripts[0].words[1].text == f"{SECRET}."


def test_glossary_plan_writes_the_stored_transcript(ws):
    project = ws.project
    ctx = TranscriptContext(replacements=[ReplacementRule("alpha", "delta", "word")])
    apply_glossary_plan(plan_glossary_fixes(project, ctx))
    assert [w.text for w in project.transcripts[0].words] == ["delta", f"{SECRET}.", "omega"]


def test_precorrect_report_leaves_hidden_words_out(ws):
    project = ws.project
    project.transcripts[0].words[1].overlong = True
    result = run_precorrect_transcript(
        project, dry_run=False, context=TranscriptContext(), defaults=_defaults(ws)
    )
    assert SECRET not in json.dumps(result.report, default=str)
    assert project.transcripts[0].words[1].audibility_status is None
