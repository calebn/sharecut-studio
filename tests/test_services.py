from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest

from context_helpers import write_files
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_lines import TranscriptPart
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    EditMode,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    ClipService,
    EditService,
    EpisodeService,
    HistoryService,
    TimelineService,
    TranscriptService,
)
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.coded_error import CodedError, CodedValueError


@pytest.fixture(autouse=True)
def _whisper_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.services.document.transcript.require_model", lambda *a: None)


def test_edit_service_list_applied_and_render_status(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    svc = EditService(ws)
    applied = svc.list_applied_edits(track_id="host", timeline_start=0.0, timeline_end=1.0)
    assert applied["count"] == 0
    status = svc.render_status()
    assert "needs_rerender" in status


def test_edit_service_list_clips_acquires_a_fresh_secret_per_call(minimal_project, monkeypatch):
    registry = MagicMock()
    registry.recording_key_secret.side_effect = [b"a" * 32, b"b" * 32]
    monkeypatch.setattr(
        "podcast_mcp.services.document.timeline.get_share_registry", lambda: registry
    )
    workspace = ProjectWorkspace.open(minimal_project)
    workspace.project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=1.0))
    ]
    workspace.project.timeline.clips = [
        Clip(id="clip", track_id="host", source_start=0, source_end=1, timeline_start=0)
    ]
    service = TimelineService(workspace)

    first = service.list_clips()
    second = service.list_clips()
    first_rows = [row for rows in first.tracks.values() for row in rows]
    second_rows = [row for rows in second.tracks.values() for row in rows]

    assert registry.recording_key_secret.call_count == 2
    assert first_rows[0]["recording_key"] != second_rows[0]["recording_key"]


def test_edit_service_list_clips_propagates_secret_storage_failure(minimal_project, monkeypatch):
    registry = MagicMock()
    registry.recording_key_secret.side_effect = OSError("registry unavailable")
    monkeypatch.setattr(
        "podcast_mcp.services.document.timeline.get_share_registry", lambda: registry
    )

    with pytest.raises(OSError, match="registry unavailable"):
        TimelineService(ProjectWorkspace.open(minimal_project)).list_clips()


def test_edit_service_search_and_impact(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=2.0,
                text="hello world",
            )
        ]
    )
    matches = EditService(ws).search("world")
    assert matches
    report = EditService(ws).impact_report()
    assert "total_removed_sec" in report
    md = EditService(ws).impact_report(markdown=True)
    assert isinstance(md, str)
    assert "Edit impact" in md


def test_clip_service_propose(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=20.0,
                text="Why is this a great clip for social media?",
            )
        ]
    )
    clips = ClipService(ws).propose(max_clips=3)
    assert len(clips) >= 1


def test_clip_service_propose_builds_track_refs_only(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    with patch(
        "podcast_mcp.services.document.clip.ensure_project_waveforms", return_value=0
    ) as ensure:
        ClipService(ws).propose(max_clips=3)
    ensure.assert_called_once_with(ws.project, sources=False, defaults=ANY)


def test_clip_service_propose_builds_missing_track_pyramids(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=2.0)),
        Track(id="empty", label="Empty"),
    ]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host", speaker="Host", start=0.0, end=2.0, text="Why is this great?"
            )
        ]
    )
    peaks = ws.project.artifacts_dir() / "peaks"
    assert not list(peaks.glob("track-host.*.wfpk"))
    ClipService(ws).propose(max_clips=3)
    assert len(list(peaks.glob("track-host.*.wfpk"))) == 1


def test_history_service_list(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("test", force=True)
    data = HistoryService(ws).list_entries()
    assert len(data.entries) == 1
    assert len(data.groups) == 1


def test_history_service_status_goto_diff_undo(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("one", force=True)
    ws.record_snapshot("two", force=True)
    svc = HistoryService(ws)
    status = svc.status()
    assert status.cursor == 1
    listing = svc.list_entries()
    assert listing.groups
    goto = svc.goto(0)
    assert goto.cursor == 0
    ws.record_snapshot("three", force=True)
    undo = svc.undo()
    assert undo.can_redo is True
    reloaded = ProjectWorkspace.open(minimal_project)
    # the snapshots hold the same audio, so the move marks nothing stale (#424)
    assert reloaded.project.reconciliation_stale is False
    diff = svc.diff(from_index=0, to_index=1)
    assert isinstance(diff.diff, dict)
    assert isinstance(diff.summary, list)


def test_history_moves_keep_content_addressed_stem_hashes(minimal_project, sample_wav) -> None:
    from podcast_mcp.engines.play_audit import stem_hash_path, stem_is_fresh, write_stem_hash
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole, save_project

    ws = ProjectWorkspace.open(minimal_project)
    proj = ws.project
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    stem_dir = ws.project.artifacts_dir() / "tracks"
    stem_dir.mkdir(parents=True, exist_ok=True)
    (stem_dir / "host.wav").write_bytes(sample_wav.read_bytes())
    write_stem_hash(ws.project, "host", defaults=load_defaults())
    assert stem_hash_path(ws.project, "host").is_file()

    ws.mutate("before trim", "after trim", lambda p: setattr(p.clips[0], "source_end", 1.0))
    assert stem_is_fresh(ws.project, "host", defaults=load_defaults()) is False
    assert stem_hash_path(ws.project, "host").is_file()

    HistoryService(ws).undo()
    assert stem_hash_path(ws.project, "host").is_file()
    assert stem_is_fresh(ws.project, "host", defaults=load_defaults()) is True
    assert ws.project.render.invalidations == []
    assert ws.project.reconciliation_stale is True

    HistoryService(ws).redo()
    assert stem_hash_path(ws.project, "host").is_file()
    assert stem_is_fresh(ws.project, "host", defaults=load_defaults()) is False
    assert len(ws.project.render.invalidations) == 1
    inv = ws.project.render.invalidations[0]
    assert inv.track_ids == ["host"]
    assert inv.reason == "other"
    assert inv.timeline_start is None


def test_history_service_mutation_groups_and_rerender(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    media = MediaAsset(path="raw/host.wav", duration_sec=5)
    ws.project.tracks.append(Track(id="host", label="Host", media=media))
    ws.project.clips.append(
        Clip(id="c", track_id="host", source_start=0, source_end=5, timeline_start=0)
    )
    ws.save()
    EditService(ws).cut_range(0.0, 0.1, mode=EditMode.RIPPLE, track_ids=["host"])
    groups = HistoryService(ws).list_entries().groups
    mut = next(g for g in groups if g.kind == "mutation")
    assert mut.title
    assert "ripple" in mut.title.lower()
    with (
        patch("podcast_mcp.services.document.history.rerender_preview"),
        patch(
            "podcast_mcp.services.document.history.render_preview_result",
            return_value='{"ok": true}',
        ),
    ):
        out = HistoryService(ws).undo(rerender=True)
    assert out.preview == {"ok": True}
    with (
        patch("podcast_mcp.services.document.history.rerender_preview"),
        patch(
            "podcast_mcp.services.document.history.render_preview_result",
            return_value='{"ok": true}',
        ),
    ):
        out = HistoryService(ws).redo(rerender=True)
    assert out.preview == {"ok": True}


def test_history_goto_rerender_flag(minimal_project) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.record_snapshot("one", force=True)
    ws.record_snapshot("two", force=True)
    with (
        patch("podcast_mcp.services.document.history.rerender_preview") as rr,
        patch(
            "podcast_mcp.services.document.history.render_preview_result",
            return_value='{"ok": true}',
        ),
    ):
        out = HistoryService(ws).goto(0, rerender=True)
    rr.assert_called_once()
    assert out.cursor == 0
    assert out.preview == {"ok": True}


def test_transcript_service_get_formats(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hi", start=0.0, end=0.5)],
        )
    ]
    svc = TranscriptService(ws)
    assert '"hi"' in svc.read(TranscriptPart(), format="json")
    assert "0.0" in svc.read(TranscriptPart())


def test_transcript_service_resolves_model_for_standalone_transcribe(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    with (
        patch(
            "podcast_mcp.services.document.transcript.resolve_whisper_model",
            return_value="base.en",
        ) as resolve,
        patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as engine,
    ):
        assert TranscriptService(ws, model="base.en")._engine is engine.return_value

    resolve.assert_called_once_with(requested="base.en")
    engine.assert_called_once()
    assert engine.call_args.args == ("base.en",)
    assert set(engine.call_args.kwargs) <= {"defaults"}


def test_transcript_service_transcribe_fails_when_alignment_is_forced_without_the_model(
    minimal_project,
):
    """#780: `podcast transcribe` with forced alignment explicitly on and no model fails first."""
    from podcast_mcp.services.pipeline.config import config_store
    from podcast_mcp.util.model_missing import ModelMissing

    ws = ProjectWorkspace.open(minimal_project)
    store = config_store()
    store.put(ws.path, config={"transcribe": {"forced_alignment": {"enabled": True}}})
    try:
        svc = TranscriptService(ws)
        with (
            patch(
                "podcast_mcp.services.document.transcript.run_transcribe_plan",
                side_effect=AssertionError("ASR must not start"),
            ),
            pytest.raises(ModelMissing) as excinfo,
        ):
            svc.transcribe()
        assert "podcast bootstrap --component word-aligner" in str(excinfo.value)
    finally:
        store.put(ws.path, reset=True)


def test_transcript_service_transcribe_fails_when_the_forced_model_cannot_load(
    minimal_project, monkeypatch, tmp_path
):
    from model_pin_helpers import plant_pinned_word_aligner
    from podcast_mcp.engines.models.word_aligner import WordAlignerMissingError
    from podcast_mcp.services.pipeline.config import config_store

    plant_pinned_word_aligner(monkeypatch, tmp_path)
    ws = ProjectWorkspace.open(minimal_project)
    store = config_store()
    store.put(ws.path, config={"transcribe": {"forced_alignment": {"enabled": True}}})
    try:
        svc = TranscriptService(ws)
        with (
            patch(
                "podcast_mcp.services.document.transcript.run_transcribe_plan",
                side_effect=AssertionError("ASR must not start"),
            ),
            pytest.raises(WordAlignerMissingError) as excinfo,
        ):
            svc.transcribe()
        assert "failed to load" in str(excinfo.value)
    finally:
        store.put(ws.path, reset=True)


def test_transcript_service_transcribe_preload_passes_job_count(
    minimal_project, monkeypatch, tmp_path
):
    from model_pin_helpers import plant_pinned_word_aligner
    from podcast_mcp.models import TrackRole
    from podcast_mcp.services.pipeline.config import config_store

    plant_pinned_word_aligner(monkeypatch, tmp_path)
    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    ws.project.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=ws.project.tracks[0].media,
        )
    )
    ws.save()
    store = config_store()
    store.put(ws.path, config={"transcribe": {"forced_alignment": {"enabled": True}}})
    try:
        svc = TranscriptService(ws)
        with (
            patch.object(svc._engine, "load_word_aligner") as preload,
            patch(
                "podcast_mcp.services.document.transcript.run_transcribe_plan",
                return_value=[],
            ),
        ):
            svc.transcribe()
            preload.assert_called_once_with(job_count=2)
            preload.reset_mock()
            svc.transcribe("host")
            preload.assert_called_once_with(job_count=1)
    finally:
        store.put(ws.path, reset=True)


def test_transcript_service_transcribe_uses_working_set_asr_options(minimal_project):
    from podcast_mcp.services.pipeline.config import config_store

    ws = ProjectWorkspace.open(minimal_project)
    store = config_store()
    store.put(ws.path, config={"transcribe": {"vad": {"enabled": False}}})
    try:
        svc = TranscriptService(ws)
        with (
            patch(
                "podcast_mcp.services.document.transcript.dialogue_transcribe_jobs", return_value=[]
            ),
            patch("podcast_mcp.services.document.transcript.plan_transcription"),
            patch(
                "podcast_mcp.services.document.transcript.run_transcribe_plan", return_value=[]
            ) as run,
        ):
            svc.transcribe()
        make_engine = run.call_args.args[2]
        assert make_engine().options.vad_enabled is False
    finally:
        store.put(ws.path, reset=True)


def test_transcript_service_export_srt_vtt(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="line", start=0.0, end=0.4),
                TranscriptWord(text="one", start=0.5, end=1.0),
            ],
        )
    ]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="line one",
            )
        ]
    )
    result = TranscriptService(ws).export(["srt", "vtt"])
    srt, vtt = (Path(f.path) for f in result.files)
    assert srt.suffix == ".srt"
    assert vtt.suffix == ".vtt"
    assert "line one" in srt.read_text(encoding="utf-8")


def test_transcript_service_export_refuses_empty_text_without_initializing_combined(
    minimal_project,
):
    ws = ProjectWorkspace.open(minimal_project)
    assert ws.project.combined_transcript is None
    before = ws.path.read_bytes()
    with pytest.raises(CodedError, match="no transcript yet"):
        TranscriptService(ws).export(["srt"])
    assert ws.project.combined_transcript is None
    assert ws.path.read_bytes() == before
    assert not (ws.project.transcripts_dir() / "combined.json").exists()


def _host_dialogue(ws):
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    ws.project.tracks = [
        Track(
            id="host", label="Host", role=TrackRole.DIALOGUE, media=MediaAsset(path="raw/host.wav")
        )
    ]
    ws.save()


def test_transcript_service_transcribe_all_and_combined_get(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    from podcast_mcp.models import Transcript, TranscriptWord

    with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(
                track_id="host",
                words=[TranscriptWord(text="hi", start=0.0, end=0.5)],
            )
        ]
        ids = TranscriptService(ws).transcribe()
    assert ids == ["host"]
    body = TranscriptService(ws).read(TranscriptPart())
    assert "hi" in body


def test_transcript_json_keeps_every_field_of_a_word_that_is_not_its_default(minimal_project):
    import json

    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    from podcast_mcp.models import Transcript, TranscriptWord

    ws.project.transcript_data.per_track = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="wörld", start=-0.0, end=0.5, confidence=0.8, text_source="asr"
                ),
                TranscriptWord(text="exact", start=0.5, end=0.8, confidence=1.0, text_source="asr"),
                TranscriptWord(
                    text="fixed",
                    start=0.8,
                    end=1.0,
                    confidence=0.9,
                    text_source="person",
                    segment_avg_logprob=-0.25,
                ),
            ],
        )
    ]

    answer = json.loads(TranscriptService(ws).read(TranscriptPart(), format="json"))
    assert (answer["total"], answer["truncated"], answer["next_start_sec"]) == (3, False, None)
    [track] = answer["tracks"]
    assert (track["track_id"], track["source_id"], track["language"]) == ("host", None, "en")
    assert track["words"] == [
        {"index": 0, "text": "wörld", "start": 0.0, "end": 0.5, "confidence": 0.8},
        {"index": 1, "text": "exact", "start": 0.5, "end": 0.8, "confidence": 1.0},
        {
            "index": 2,
            "text": "fixed",
            "start": 0.8,
            "end": 1.0,
            "confidence": 0.9,
            "segment_avg_logprob": -0.25,
            "text_source": "person",
        },
    ]


def test_transcript_service_applies_saved_vocabulary(minimal_project):
    from podcast_mcp.project.transcript_context import DEFAULT_PROMPT_PRIMER, TranscriptContext

    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    write_files(
        TranscriptContext(terms=["Kaczynski"], vocabulary_revision="revision-one"),
        ws.project.workspace_path(),
    )
    with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[])
        ]
        TranscriptService(ws).transcribe()
        assert (
            eng_cls.return_value.transcribe_all_dialogue.call_args.kwargs["initial_prompt"]
            == f"{DEFAULT_PROMPT_PRIMER} Kaczynski"
        )
    assert ws.project.transcripts[0].vocabulary_revision == "revision-one"


def test_transcript_service_single_track_stamps_vocabulary_revision(minimal_project):
    from podcast_mcp.project.transcript_context import DEFAULT_PROMPT_PRIMER, TranscriptContext

    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    write_files(
        TranscriptContext(terms=["Kaczynski"], vocabulary_revision="revision-one"),
        ws.project.workspace_path(),
    )
    with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[])
        ]
        TranscriptService(ws).transcribe("host")
        assert (
            eng_cls.return_value.transcribe_all_dialogue.call_args.kwargs["initial_prompt"]
            == f"{DEFAULT_PROMPT_PRIMER} Kaczynski"
        )
    host = [t for t in ws.project.transcripts if t.track_id == "host"]
    assert [t.vocabulary_revision for t in host] == ["revision-one"]


def test_transcript_combined_get_does_not_change_unsaved_project(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    ws.save()
    assert ws.project.combined_transcript is None
    assert "hi" in TranscriptService(ws).read(TranscriptPart(), format="json", combined=True)
    assert ws.project.combined_transcript is None


def test_transcript_combined_get_projects_current_words_without_repairing_stale_combined(
    minimal_project,
):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="current", start=0.0, end=0.5)])
    ]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0.0, end=0.5, text="previous")
        ]
    )
    ws.save()
    stored = ws.project.combined_transcript
    before = ws.path.read_bytes()
    body = TranscriptService(ws).read(TranscriptPart())
    assert "current" in body and "previous" not in body
    assert ws.project.combined_transcript == stored
    assert ws.path.read_bytes() == before


def test_transcript_service_single_track_returns_only_processed_id(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [Transcript(track_id="guest", words=[])]
    _host_dialogue(ws)

    with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[])
        ]
        ids = TranscriptService(ws).transcribe("host")

    assert ids == ["host"]
    assert [transcript.track_id for transcript in ws.project.transcripts] == ["guest", "host"]


def test_transcript_service_keeps_other_sources_and_warns_on_edited(minimal_project, caplog):
    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="mine", start=0, end=0.5)],
            user_edited=True,
        ),
        Transcript(
            track_id="host", source_id="b", words=[TranscriptWord(text="src", start=0, end=0.5)]
        ),
    ]
    ws.save()
    with (
        patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as eng_cls,
        caplog.at_level("WARNING"),
    ):
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[TranscriptWord(text="asr", start=0, end=0.5)])
        ]
        assert TranscriptService(ws).transcribe("host") == ["host"]
    keys = {t.key: t for t in ws.project.transcripts}
    assert set(keys) == {("host", None), ("host", "b")}
    assert keys[("host", None)].words[0].text == "asr" and not keys[("host", None)].user_edited
    assert keys[("host", "b")].words[0].text == "src"
    assert "overwrites edited transcript" in caplog.text


def test_transcript_service_export_md_and_vtt(minimal_project):
    from podcast_mcp.models import CombinedTranscript, CombinedUtterance

    ws = ProjectWorkspace.open(minimal_project)
    combined = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="line",
            )
        ]
    )
    ws.project.transcripts = []
    with patch(
        "podcast_mcp.services.document.transcript.TranscriptionEngine.merge_transcripts",
        return_value=combined,
    ):
        result = TranscriptService(ws).export(["md", "vtt"])
    assert [f.format for f in result.files] == ["md", "vtt"]
    assert all(Path(f.path).is_file() for f in result.files)


def test_transcript_precorrect_service_dry_run(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    result = TranscriptPrecorrectService(ws).precorrect(dry_run=True)
    assert isinstance(result, dict)


def test_pipeline_service_set_envelope(envelope_project):
    ws = ProjectWorkspace.open(envelope_project)
    n = PipelineService(ws).set_envelope(
        "host",
        [{"time": 0.0, "value": 0.0}, {"time": 5.0, "value": -6.0}],
    )
    assert n == 2
    assert ws.project.automation_envelopes[0].track_id == "host"
    ids = [point.id for point in ws.project.automation_envelopes[0].points]
    assert all(ids)
    assert len(ids) == len(set(ids))


def test_pipeline_service_preserves_explicit_envelope_point_id(envelope_project):
    ws = ProjectWorkspace.open(envelope_project)
    PipelineService(ws).set_envelope("host", [{"id": "stable-point", "time": 0.0, "value": 0.0}])
    assert ws.project.automation_envelopes[0].points[0].id == "stable-point"


def test_pipeline_service_rejects_duplicate_envelope_point_ids(envelope_project):
    ws = ProjectWorkspace.open(envelope_project)
    with pytest.raises(ValueError, match="point IDs must be unique"):
        PipelineService(ws).set_envelope(
            "host",
            [
                {"id": "same", "time": 0.0, "value": 0.0},
                {"id": "same", "time": 5.0, "value": 1.0},
            ],
        )


def test_pipeline_service_rejects_blank_envelope_point_id(envelope_project):
    ws = ProjectWorkspace.open(envelope_project)
    with pytest.raises(ValueError, match="at least 1 character"):
        PipelineService(ws).set_envelope("host", [{"id": "", "time": 0.0, "value": 0.0}])


def test_speaker_service_doctor_and_profiles(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    doc = SpeakerService(ws).doctor()
    assert "available_backends" in doc
    assert SpeakerService.doctor_static() == doc
    assert SpeakerService(ws).profiles() == []


def test_speaker_service_score_error(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    with patch("podcast_mcp.services.media.speaker.score_window", return_value=None):
        result = SpeakerService(ws).score("host", 0.0, 1.0)
    assert result["error"] == "could not score window"


def test_episode_service_add_track(minimal_project, sample_wav, tmp_path):
    ws = ProjectWorkspace.open(minimal_project)
    msg = EpisodeService(ws).add_track("guest", str(sample_wav), speaker="Guest")
    assert "guest" in msg
    track = ws.project.track_by_id("guest")
    assert track is not None
    assert track.media is not None
    assert track.media.duration_sec is not None and track.media.duration_sec > 0
    clips = [c for c in ws.project.clips if c.track_id == "guest"]
    assert len(clips) == 1
    assert clips[0].source_start == 0.0
    assert clips[0].source_end == track.media.duration_sec
    from podcast_mcp.engines.waveform_pyramid import wait_pyramid_jobs

    wait_pyramid_jobs()
    assert len(list((ws.project.artifacts_dir() / "peaks").glob("track-guest.*.wfpk"))) == 1


def test_adding_a_track_under_a_taken_id_changes_nothing(minimal_project, sample_wav):
    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("Guest", str(sample_wav), speaker="Ana")
    before = ws.project.model_dump()
    with pytest.raises(CodedValueError, match="already exists: guest") as caught:
        EpisodeService(ws).add_track("guest", str(sample_wav), speaker="Ben")
    assert caught.value.code == "track_exists"
    assert ProjectWorkspace.open(minimal_project).project.model_dump() == before


def test_episode_service_add_track_returns_before_waveform(minimal_project, sample_wav):
    from unittest.mock import patch

    from podcast_mcp.engines import waveform_pyramid
    from podcast_mcp.engines.waveform_pyramid import wait_pyramid_jobs

    ws = ProjectWorkspace.open(minimal_project)
    release = threading.Event()
    started = threading.Event()
    real_decode = waveform_pyramid.decode_media

    def _gated_decode(path, **kwargs):
        started.set()
        assert release.wait(timeout=5.0)
        return real_decode(path, **kwargs)

    with patch.object(waveform_pyramid, "decode_media", side_effect=_gated_decode):
        EpisodeService(ws).add_track("slow", str(sample_wav), speaker="Slow")
        assert started.wait(timeout=5.0)
        assert not release.is_set()
        release.set()
        wait_pyramid_jobs()
    assert list((ws.project.artifacts_dir() / "peaks").glob("track-slow.*.wfpk"))


def test_episode_service_empty_set_meta_remove(minimal_project, sample_wav):
    from podcast_mcp.engines.clips_ops import clips_for_track

    ws = ProjectWorkspace.open(minimal_project)
    svc = EpisodeService(ws)
    out = svc.add_empty_track("narrator", label="Narrator", speaker="Narrator")
    assert out.track_id == "narrator"
    assert ws.project.track_by_id("narrator").media is None
    assert clips_for_track(ws.project, "narrator") == []

    media = svc.set_track_media("narrator", str(sample_wav))
    assert media.duration_sec and media.duration_sec > 0
    assert len(clips_for_track(ws.project, "narrator")) == 1
    from podcast_mcp.engines.waveform_pyramid import read_meta, wait_pyramid_jobs

    wait_pyramid_jobs()
    (pyramid,) = (ws.project.artifacts_dir() / "peaks").glob("track-narrator.*.wfpk")
    assert read_meta(pyramid).total_frames > 0

    meta = svc.set_track_meta("narrator", label="Voiceover", role="sfx")
    assert meta.label == "Voiceover"
    assert meta.role == "sfx"

    removed = svc.remove_track("narrator")
    assert removed.removed is True
    assert ws.project.track_by_id("narrator") is None
    assert clips_for_track(ws.project, "narrator") == []


def test_episode_service_reorder_track(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    svc = EpisodeService(ws)
    svc.add_empty_track("a", label="A")
    svc.add_empty_track("b", label="B")
    svc.add_empty_track("c", label="C")
    assert [t.id for t in ws.project.tracks] == ["a", "b", "c"]

    out = svc.reorder_track("c", 0)
    assert out.model_dump() == {"track_id": "c", "index": 0, "track_ids": ["c", "a", "b"]}

    out = svc.reorder_track("b", 1)
    assert out.track_ids == ["c", "b", "a"]
    assert out.index == 1

    out = svc.reorder_track("a", 99)
    assert out.track_ids == ["c", "b", "a"]
    assert out.index == 2


def test_episode_service_add_empty_duplicate_raises(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    svc = EpisodeService(ws)
    svc.add_empty_track("solo")
    try:
        svc.add_empty_track("solo")
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "already exists" in str(exc)


def test_pipeline_service_render_preview_no_rerender(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    info = PipelineService(ws).render_preview(rerender=False)
    assert info["ok"] is False


def test_pipeline_service_export_audio_creates_master(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import MediaAsset, Track, TrackRole, save_project

    ws = ProjectWorkspace.open(minimal_project)
    raw = ws.project.workspace_path() / "raw"
    raw.mkdir(exist_ok=True)
    wav = raw / "host.wav"
    wav.write_bytes(sample_wav.read_bytes())
    ws.project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    save_project(ws.project, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    premix = ws.project.artifacts_dir() / "premix.wav"
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())

    def _master(project, defaults):
        mastered.write_bytes(sample_wav.read_bytes())

    with (
        patch(
            "podcast_mcp.services.pipeline.service.pipeline_steps.master_loudness",
            side_effect=_master,
        ),
        patch("podcast_mcp.export.episode.export_episode_deliverables") as export,
    ):
        export.return_value = [ws.project.export_dir() / "demo.mp3"]
        paths = PipelineService(ws).export_audio([{"ext": "mp3"}]).paths
    assert paths
    assert mastered.is_file()
    export.assert_called_once()


def test_pipeline_service_export_audio_emits_progress(minimal_project):
    from podcast_mcp.util.progress import RecordingProgress, bind_progress

    ws = ProjectWorkspace.open(minimal_project)
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.parent.mkdir(parents=True, exist_ok=True)
    mastered.write_bytes(b"RIFF")
    rec = RecordingProgress()
    with (
        patch("podcast_mcp.services.pipeline.service.pipeline_steps.master_loudness"),
        patch(
            "podcast_mcp.export.episode.export_episode_deliverables",
            return_value=[ws.project.export_dir() / "demo.wav"],
        ),
        bind_progress(rec),
    ):
        PipelineService(ws).export_audio()
    assert any(e.task_id == "export" and e.kind == "start" for e in rec.events)
    assert any(e.phase == "encode" for e in rec.events)


def test_pipeline_service_render_final(minimal_project, sample_wav):
    ws = ProjectWorkspace.open(minimal_project)
    with patch("podcast_mcp.services.pipeline.service.PipelineRunner") as runner:
        runner.return_value.run = MagicMock()
        out = PipelineService(ws).render_final()
    assert out == ws.project.export_dir()


def _with_words(ws):
    from podcast_mcp.models import Transcript, TranscriptWord

    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="teh", start=0.0, end=0.5),
                TranscriptWord(text="end", start=0.5, end=1.0),
            ],
        )
    ]


def test_edit_service_transcript_edits_flag_user_edited(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    assert ws.project.transcripts[0].user_edited is False
    svc.correct_word("host", 0, "the")
    assert ws.project.transcripts[0].user_edited is True
    ws.project.transcripts[0].user_edited = False
    svc.set_word_suppressed("host", 1, True)
    assert ws.project.transcripts[0].user_edited is True
    ws.project.transcripts[0].user_edited = False
    svc.set_words_ignored("host", 1, 1, True)
    assert ws.project.transcripts[0].user_edited is True


def test_edit_service_set_words_ignored_undo_restores_flag(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    out = svc.set_words_ignored("host", 1, 1, True)
    assert out.changed == 1
    assert ws.project.transcripts[0].words[1].ignored is True

    HistoryService(ws).undo()
    reloaded = ProjectWorkspace.open(minimal_project)
    assert reloaded.project.transcripts[0].words[1].ignored is False


def test_edit_service_set_word_suppressed_stale_expected_text_raises(minimal_project):
    from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError

    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)

    with pytest.raises(TranscriptTextChangedError, match="changed since you read it"):
        svc.set_word_suppressed("host", 0, True, expected_text="the")
    assert ws.project.transcripts[0].words[0].suppressed is False

    out = svc.set_word_suppressed("host", 0, True, expected_text="teh")
    assert out.suppressed is True
    assert ws.project.transcripts[0].words[0].suppressed is True


def test_edit_service_set_word_automatic_clears_lock_only(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    svc.set_word_suppressed("host", 0, True)
    assert ws.project.transcripts[0].words[0].audibility_locked is True

    out = svc.set_word_automatic("host", 0)
    assert out.audibility_locked is False
    # suppressed is untouched by the unlock; only a later reconcile changes it.
    assert out.suppressed is True
    word = ws.project.transcripts[0].words[0]
    assert word.audibility_locked is False
    assert word.suppressed is True


def test_edit_service_set_word_automatic_undo_restores_lock(minimal_project):
    """Undo puts the word back to locked, mirroring any other mutate() edit (#824)."""
    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    svc.set_word_suppressed("host", 0, True)
    svc.set_word_automatic("host", 0)
    assert ws.project.transcripts[0].words[0].audibility_locked is False

    HistoryService(ws).undo()
    reloaded = ProjectWorkspace.open(minimal_project)
    restored = reloaded.project.transcripts[0].words[0]
    assert restored.audibility_locked is True
    assert restored.suppressed is True


def test_edit_service_set_word_automatic_stale_expected_text_raises(minimal_project):
    from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError

    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    svc.set_word_suppressed("host", 0, True)

    with pytest.raises(TranscriptTextChangedError, match="changed since you read it"):
        svc.set_word_automatic("host", 0, expected_text="nope")
    assert ws.project.transcripts[0].words[0].audibility_locked is True

    out = svc.set_word_automatic("host", 0, expected_text="teh")
    assert out.audibility_locked is False


def test_edit_service_set_words_ignored_stale_expected_text_raises(minimal_project):
    from podcast_mcp.edits.transcript_correct import TranscriptTextChangedError

    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)

    with pytest.raises(TranscriptTextChangedError, match="changed since you read"):
        svc.set_words_ignored("host", 0, 1, True, expected_text="nope")
    assert not any(w.ignored for w in ws.project.transcripts[0].words)

    out = svc.set_words_ignored("host", 0, 1, True, expected_text="teh end")
    assert out.changed == 2


def test_word_flag_results_are_frozen(minimal_project):
    from pydantic import ValidationError

    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)

    suppressed = svc.set_word_suppressed("host", 0, True)
    automatic = svc.set_word_automatic("host", 0)
    ignored = svc.set_words_ignored("host", 0, 1, True)

    for result in (suppressed, automatic, ignored):
        with pytest.raises(ValidationError):
            result.track_id = "guest"


def test_edit_service_noop_edits_leave_transcript_unflagged(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    svc = TranscriptService(ws)
    assert svc.verify_transcript("host", []) == 0
    assert svc.apply_transcript_cleanup("host", words=[], phrases=[]) == 0
    assert ws.project.transcripts[0].user_edited is False


def test_edit_service_failed_edit_leaves_transcript_unflagged(minimal_project):
    import pytest

    ws = ProjectWorkspace.open(minimal_project)
    _with_words(ws)
    with pytest.raises(ValueError):
        TranscriptService(ws).correct_word("host", 99, "x")
    assert ws.project.transcripts[0].user_edited is False


@pytest.mark.parametrize("language", ["en", "es", None])
def test_transcript_service_uses_pipeline_language(minimal_project, language):
    from podcast_mcp.services.pipeline.config import config_store

    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    store = config_store()
    store.put(ws.path, config={"transcribe": {"language": language}})
    try:
        with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as engine:
            engine.return_value.transcribe_all_dialogue.return_value = [
                Transcript(track_id="host", words=[])
            ]
            TranscriptService(ws).transcribe()
            assert (
                engine.return_value.transcribe_all_dialogue.call_args.kwargs["language"] == language
            )
    finally:
        store.put(ws.path, reset=True)


def test_transcript_service_defaults_to_english(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    _host_dialogue(ws)
    with patch("podcast_mcp.services.document.transcript.TranscriptionEngine") as engine:
        engine.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[])
        ]
        TranscriptService(ws).transcribe()
        assert engine.return_value.transcribe_all_dialogue.call_args.kwargs["language"] == "en"


@pytest.mark.parametrize("speaker", ["Mira", "Guest", ""])
def test_speaker_meta_updates_all_track_turns_and_undo_preserves_sources(
    minimal_project, sample_wav, speaker
):
    ws = ProjectWorkspace.open(minimal_project)
    EpisodeService(ws).add_track("host", str(sample_wav), speaker="Host")
    ws.project.tracks.append(Track(id="guest", label="Guest", role="dialogue", speaker="Guest"))
    ws.project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.5),
                TranscriptWord(text="again", start=2.0, end=2.5),
            ],
        ),
        Transcript(track_id="guest", words=[TranscriptWord(text="reply", start=1.0, end=1.5)]),
    ]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0, end=0.5, text="hello"),
            CombinedUtterance(track_id="guest", speaker="Guest", start=1, end=1.5, text="reply"),
            CombinedUtterance(track_id="host", speaker="Host", start=2, end=2.5, text="again"),
        ]
    )
    ws.save()
    before_transcripts = [
        transcript.model_dump(mode="json") for transcript in ws.project.transcripts
    ]
    before_sources = [source.model_dump(mode="json") for source in ws.project.sources]
    before_media = ws.project.tracks[0].media.model_dump(mode="json")
    EpisodeService(ws).set_track_meta("host", speaker=speaker)
    assert ws.project.tracks[0].speaker == speaker
    assert [row.speaker for row in ws.project.combined_transcript.utterances] == [
        speaker or "host",
        "Guest",
        speaker or "host",
    ]
    assert [
        transcript.model_dump(mode="json") for transcript in ws.project.transcripts
    ] == before_transcripts
    assert [source.model_dump(mode="json") for source in ws.project.sources] == before_sources
    assert ws.project.tracks[0].media.model_dump(mode="json") == before_media
    HistoryService(ws).undo(rerender=False)
    assert ws.project.tracks[0].speaker == "Host"
    assert [row.speaker for row in ws.project.combined_transcript.utterances] == [
        "Host",
        "Guest",
        "Host",
    ]


def test_standalone_transcribe_trims_stretched_word_spans(tmp_path):
    """#979: the MCP/CLI transcribe path trims like the transcribe_tracks step."""
    from podcast_mcp.models import EpisodeProject, MediaAsset, Track, TrackRole, save_project
    from test_word_spans import _track, _write_wav

    _write_wav(tmp_path / "raw" / "lana.wav", _track(9.0, (7.6, 8.0)))
    project = EpisodeProject.create("trim", str(tmp_path))
    project.tracks.append(
        Track(
            id="lana",
            label="Lana",
            role=TrackRole.DIALOGUE,
            speaker="Lana",
            media=MediaAsset(path="raw/lana.wav"),
        )
    )
    project_file = tmp_path / "episode.sharecut"
    save_project(project, project_file)
    ws = ProjectWorkspace.open(project_file)
    stretched = Transcript(
        track_id="lana", words=[TranscriptWord(text="-huh.", start=2.0, end=8.0)]
    )

    def plan_ran(project, *_args, **_kwargs):
        project.transcripts = [stretched]
        return [stretched]

    with (
        patch("podcast_mcp.services.document.transcript.TranscriptionEngine"),
        patch("podcast_mcp.services.document.transcript.run_transcribe_plan", side_effect=plan_ran),
    ):
        TranscriptService(ws).transcribe()

    (word,) = ws.project.transcripts[0].words
    assert (word.start, word.end, word.trimmed_from) == (7.581, 8.019, (2.0, 8.0))


def _canonical_snapshot_without_document_sync(ws: ProjectWorkspace) -> dict[Path, object]:
    import json

    from test_export_variant import _canonical_snapshot

    snap: dict[Path, object] = dict(_canonical_snapshot(ws))
    raw = snap.get(ws.path)
    if isinstance(raw, bytes):
        parsed = json.loads(raw.decode("utf-8"))
        parsed.pop("document_sync", None)
        snap[ws.path] = parsed
    return snap


def test_export_cached_unmeasured_master_keeps_success_with_unusable_evidence(
    minimal_project, sample_wav, monkeypatch
):
    from podcast_mcp.services.pipeline import config_store, read_export_settings
    from podcast_mcp.services.pipeline import service as pipeline
    from test_export_variant import _current_mix, _FakeEngine

    ws = _current_mix(minimal_project, sample_wav)

    class Engine(_FakeEngine):
        def measure_loudness_full(self, path, **kwargs):
            return None

    engine = Engine(sample_wav)
    monkeypatch.setattr(pipeline.pipeline_steps, "ffmpeg", lambda: engine)
    monkeypatch.setattr(pipeline, "ffmpeg", lambda: engine)
    service = PipelineService(ws)
    first = service.export_audio([{"ext": "flac"}])
    assert first.applied_settings.to_record()["audio_formats"] == ["wav", "flac"]
    assert first.master["measured"] is None
    before = _canonical_snapshot_without_document_sync(ws)
    store = config_store()
    store.apply_patches(minimal_project, {"master": {"qc_lufs_tolerance_lu": "unusable"}})
    cached = service.export_audio([{"ext": "flac"}])
    assert cached.paths == first.paths
    assert cached.master == first.master
    assert cached.applied_settings is None
    assert "applied_settings" not in cached.job_result()
    assert engine.master_calls == 1
    assert _canonical_snapshot_without_document_sync(ws) == before
    assert read_export_settings(minimal_project, [{"ext": "flac"}]) == {
        "status": "unavailable",
        "code": "export_settings_unavailable",
    }
    store.apply_patches(minimal_project, {"master": {"qc_lufs_tolerance_lu": 0.5}})
    assert service.export_audio([{"ext": "flac"}]).applied_settings is not None
    assert _canonical_snapshot_without_document_sync(ws) == before


def test_export_metadata_failure_cannot_fail_publication(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.services.pipeline import export_config
    from podcast_mcp.services.pipeline import service as pipeline
    from test_export_variant import _current_mix, _FakeEngine

    ws = _current_mix(minimal_project, sample_wav)

    class Engine(_FakeEngine):
        def measure_loudness_full(self, path, **kwargs):
            return super().measure_loudness_full(path)

    engine = Engine(sample_wav)
    monkeypatch.setattr(pipeline.pipeline_steps, "ffmpeg", lambda: engine)
    monkeypatch.setattr(pipeline, "ffmpeg", lambda: engine)

    def failed_encoding(value):
        raise RuntimeError("private metadata failure")

    monkeypatch.setattr(export_config, "_typed_recipe", failed_encoding)
    result = PipelineService(ws).export_audio([{"ext": "flac"}])
    assert result.applied_settings is None
    assert [path.read_bytes() for path in result.paths] == [
        sample_wav.read_bytes(),
        b"encoded variant",
    ]
    assert result.master["within_tolerance"] is True


def test_canonical_evidence_preserves_files_feed_history_and_cached_measured_qc(
    minimal_project, sample_wav, monkeypatch
):
    from feed_helpers import complete_show
    from podcast_mcp.export import episode
    from podcast_mcp.feed.inputs import feed_path
    from podcast_mcp.feed.show_store import ShowStore, default_directory
    from podcast_mcp.models import (
        ChapterMarker,
        CombinedTranscript,
        CombinedUtterance,
        load_project,
        save_project,
    )
    from podcast_mcp.services.pipeline import config_store
    from podcast_mcp.services.pipeline import service as pipeline
    from test_export_variant import (
        _current_mix,
        _FakeEngine,
        _seed_canonical_outputs,
    )

    ws = _current_mix(minimal_project, sample_wav)
    _seed_canonical_outputs(ws)
    ws.project.chapters = [ChapterMarker(time=0, title="Opening")]
    ws.project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0, end=1, text="Hello.")
        ]
    )
    save_project(ws.project, ws.path)
    ws = ProjectWorkspace.open(ws.path)
    shows = ShowStore(default_directory())
    show = shows.create("The Long River")
    complete = complete_show()

    def fill(profile):
        profile.pins.update(complete.pins)
        profile.roster.extend(complete.roster)
        profile.media_url = complete.media_url

    shows.update(show.id, fill)

    class Engine(_FakeEngine):
        def measure_loudness_full(self, path, **kwargs):
            return super().measure_loudness_full(path)

    engine = Engine(sample_wav)
    monkeypatch.setattr(pipeline.pipeline_steps, "ffmpeg", lambda: engine)
    monkeypatch.setattr(pipeline, "ffmpeg", lambda: engine)
    composer = episode.export_episode_deliverables

    def without_capture(*args, **kwargs):
        kwargs.pop("capture_audio_plan")
        return composer(*args, **kwargs)

    monkeypatch.setattr(episode, "export_episode_deliverables", without_capture)
    service = PipelineService(ws)
    baseline = service.export_audio([{"ext": "mp3"}])
    assert baseline.applied_settings is None
    assert load_project(ws.path).feed.guid is not None
    assert b"<rss" in feed_path(ws.project).read_bytes()
    assert {path.suffix for path in baseline.paths} == {".wav", ".mp3", ".md", ".srt", ".json"}
    before = _canonical_snapshot_without_document_sync(ws)
    output_before = {path: path.read_bytes() for path in baseline.paths}
    monkeypatch.setattr(episode, "export_episode_deliverables", composer)
    enriched = service.export_audio([{"ext": "mp3"}])
    assert enriched.applied_settings.to_record()["audio_formats"] == ["wav", "mp3"]
    assert enriched.edit_head_id == baseline.edit_head_id == "preserve01"
    assert _canonical_snapshot_without_document_sync(ws) == before
    assert {path: path.read_bytes() for path in enriched.paths} == output_before
    config_store().apply_patches(ws.path, {"master": {"qc_lufs_tolerance_lu": 0.1}})
    rejudged = service.export_audio([{"ext": "mp3"}])
    assert rejudged.applied_settings.to_record()["qc_limits"]["lufs_tolerance_lu"] == 0.1
    assert rejudged.applied_settings.basis != enriched.applied_settings.basis
    assert _canonical_snapshot_without_document_sync(ws) == before
    assert engine.master_calls == 1
