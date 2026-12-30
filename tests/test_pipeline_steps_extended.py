from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from context_helpers import write_files
from model_pin_helpers import plant_pinned_word_aligner
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import (
    mastered_is_fresh,
    premix_stale_vs_mix,
    read_mastered_hash,
    read_premix_trim_db,
)
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.util.project_state import project_state_lock


def _blocks(value: float) -> list[tuple[float, float]]:
    return [(0.1 * i, value) for i in range(1, 61)]


def _dialogue_project(minimal_project: Path, sample_wav: Path, tmp_workspace: Path):
    proj = load_project(minimal_project)
    (tmp_workspace / "raw").mkdir(exist_ok=True)
    (tmp_workspace / "raw" / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav"),
        ),
        Track(
            id="bed",
            label="Bed",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav"),
        ),
    ]
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.0,
                text="hello",
            )
        ]
    )
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def test_analyze_focus_cuts_writes_outline(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    defaults = {**defaults, "focus": {"enabled": True, "segment_merge_gap_sec": 2.5}}
    steps.analyze_focus_cuts(proj, defaults)
    assert (proj.artifacts_dir() / "focus_outline.json").is_file()


def test_focus_from_transcript_auto_apply(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = {"focus": {"auto_apply": False}}
    steps.focus_from_transcript(proj, defaults)
    defaults["focus"]["auto_apply"] = True
    steps.focus_from_transcript(proj, defaults)


def test_reconcile_transcript_reflags_aligner_evidence_on_the_settled_placement(
    minimal_project, tmp_workspace
):
    """#780: reconcile runs after align_tracks, so it applies the full evidence gate and
    reports the tracks it re-flagged."""
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD
    from podcast_mcp.models import Transcript, TranscriptWord
    from podcast_mcp.util.hashing import sha256_file
    from two_mic_project import two_mic_project

    proj = two_mic_project(tmp_workspace)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.70, end=0.72, alignment_score=0.0),
                TranscriptWord(text="yeah", start=1.6, end=1.9, alignment_score=0.003),
            ],
            word_aligner="onnx-base",
            alignment_score_method=ALIGNMENT_SCORE_METHOD,
            audio_sha256=sha256_file(tmp_workspace / "raw" / "host.wav"),
        )
    ]
    defaults = load_defaults()
    defaults["transcribe"]["silence_filter"]["enabled"] = False
    with patch(
        "podcast_mcp.edits.transcript_reconcile.run_reconciliation",
        return_value={"suppress_count": 0},
    ):
        summary = steps.reconcile_transcript(proj, defaults)
    assert summary.endswith("0 status updates, aligner evidence re-flagged on 1 track(s)")
    assert [w.suspect_hallucination for w in proj.transcripts[0].words] == [False, True]

    with patch(
        "podcast_mcp.edits.transcript_reconcile.run_reconciliation",
        return_value={"suppress_count": 0},
    ):
        again = steps.reconcile_transcript(proj, defaults)
    assert "re-flagged" not in again


def test_reconcile_transcript_off_mode(minimal_project):
    proj = load_project(minimal_project)
    defaults = {"analysis": {"transcript_mode": "off"}}
    steps.reconcile_transcript(proj, defaults)


def test_precorrect_transcript_step(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    from podcast_mcp.models import Transcript, TranscriptWord

    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="um", start=0.0, end=0.2)],
        )
    ]
    steps.precorrect_transcript(proj, load_defaults())


def test_mix_with_music_builds_premix(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    assert (proj.artifacts_dir() / "premix.wav").is_file()
    assert read_premix_trim_db(proj) == 0.0


def test_mix_with_music_hashes_the_faded_music_stem(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.engines.play_audit import read_stem_hash, track_render_hash

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    envelope = proj.volume_envelope_for("bed")
    assert envelope is not None and len(envelope.points) == 4
    assert len({p.id for p in envelope.points}) == 4
    assert read_stem_hash(proj, "bed") == track_render_hash(proj, "bed", defaults=defaults)
    envelope.points[1].value = 0.5
    assert read_stem_hash(proj, "bed") != track_render_hash(proj, "bed", defaults=defaults)


def test_stem_uses_pre_mutation_snapshot_for_audio_and_hash(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    from podcast_mcp.engines.play_audit import read_stem_hash, track_render_hash

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips = [
        Clip(
            id="host-clip",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    ProjectWorkspace(minimal_project, proj).save()  # mutate() adopts the saved project
    before_hash = track_render_hash(proj, "host", defaults=load_defaults())
    rendered: list[tuple[float, str]] = []

    class MutatingEngine:
        def render_dialogue_track(self, render_project, track, out, defaults):
            rendered.append(
                (
                    render_project.clips[0].source_end,
                    track_render_hash(render_project, track.id, defaults=defaults),
                )
            )
            ProjectWorkspace(minimal_project, proj).mutate(
                "before cut",
                "after cut",
                lambda live: setattr(live.clips[0], "source_end", 0.5),
            )
            out.write_bytes(b"rendered from the snapshot")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    with pytest.raises(RuntimeError, match="project changed during stem rendering"):
        steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})

    assert rendered == [(1.0, before_hash)]
    assert read_stem_hash(proj, "host") == before_hash
    assert track_render_hash(proj, "host", defaults=load_defaults()) != before_hash
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()


def test_runner_stem_step_rejects_live_in_memory_edit_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips = [
        Clip(id="host-clip", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
    ]

    class MutatingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            # Uncommitted edit to the live project while the step renders its private copy.
            with project_state_lock(proj):
                proj.clips[0].source_end = 0.5
            out.write_bytes(b"old cut")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)
    with pytest.raises(RuntimeError, match="project changed during stem rendering"):
        PipelineRunner(defaults={"performance": {"max_workers": 2}}).run(
            proj, only_step="assemble_timeline"
        )
    assert proj.clips[0].source_end == 0.5
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()
    assert proj.pipeline_runs[-1].steps[-1].status == "error"


def test_stem_rejects_other_workspace_commit_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips = [
        Clip(
            id="host-clip",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    other = ProjectWorkspace.open(minimal_project)

    class MutatingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            other.mutate(
                "before cut",
                "after cut",
                lambda live: setattr(live.clips[0], "source_end", 0.5),
            )
            out.write_bytes(b"old audio")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    with pytest.raises(RuntimeError, match="project changed during stem rendering"):
        steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})
    assert proj.clips[0].source_end == 1.0
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()


def test_stem_allows_volume_saved_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips = [
        Clip(
            id="host-clip",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)
    other = ProjectWorkspace.open(minimal_project)

    class MutatingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            other.mutate(
                "before volume",
                "after volume",
                lambda live: setattr(live.track_by_id("host"), "fader_db", -6.0),
            )
            out.write_bytes(b"old audio")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})
    assert (proj.artifacts_dir() / "track_outputs.json").is_file()


def test_stem_rejects_unreadable_project_saved_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]
    proj.clips = [
        Clip(
            id="host-clip",
            track_id="host",
            source_start=0.0,
            source_end=1.0,
            timeline_start=0.0,
        )
    ]
    save_project(proj, minimal_project)

    class CorruptingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            Path(minimal_project).write_text("{", encoding="utf-8")
            out.write_bytes(b"old audio")
            return out

    monkeypatch.setattr(steps, "ffmpeg", CorruptingEngine)
    with (
        caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"),
        pytest.raises(RuntimeError, match="project changed during stem rendering"),
    ):
        steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})
    assert "saved project unreadable" in caplog.text
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()


def _stem_state(proj, defaults):
    from podcast_mcp.engines.play_audit import track_render_hash

    roles = {TrackRole.DIALOGUE, TrackRole.MUSIC}
    expected = {t.id: track_render_hash(proj, t.id, defaults=defaults) for t in proj.tracks}
    return expected, roles


def test_saved_stem_inputs_changed_missing_saved_project_is_stale(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    expected, roles = _stem_state(proj, defaults)
    Path(minimal_project).unlink()
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        assert steps._saved_stem_inputs_changed(proj, expected, roles, defaults) is True
    assert "saved project unreadable" in caplog.text


def test_saved_stem_inputs_changed_corrupt_saved_project_is_stale(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    expected, roles = _stem_state(proj, defaults)
    Path(minimal_project).write_text("{", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        assert steps._saved_stem_inputs_changed(proj, expected, roles, defaults) is True
    assert "saved project unreadable" in caplog.text


def test_saved_stem_inputs_changed_readable_project_defers_to_stem_inputs_changed(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    expected, roles = _stem_state(proj, defaults)
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        assert steps._saved_stem_inputs_changed(proj, expected, roles, defaults) is False

        proj.track_by_id("host").fader_db = -6.0
        proj.track_by_id("host").muted = True
        save_project(proj, minimal_project)
        assert steps._saved_stem_inputs_changed(proj, expected, roles, defaults) is False

        proj.tracks = proj.tracks[:1]
        save_project(proj, minimal_project)
        assert steps._saved_stem_inputs_changed(proj, expected, roles, defaults) is True
    assert "saved project unreadable" not in caplog.text


def test_stem_rejects_track_added_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = proj.tracks[:1]

    class MutatingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            # Pipeline steps can change their in-memory project before commit.
            proj.tracks.append(
                Track(
                    id="late",
                    label="Late",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(path="raw/host.wav"),
                )
            )
            out.write_bytes(b"old track set")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    with pytest.raises(RuntimeError, match="project changed during stem rendering"):
        steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()


def test_stem_step_with_every_stem_fresh_copies_no_project(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Every stem fresh: the step decides from fingerprints and never deep-copies (#358)."""
    from podcast_mcp.engines.play_audit import write_stem_hash

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    out_dir = proj.artifacts_dir() / "tracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    for track_id in ("host", "bed"):
        (out_dir / f"{track_id}.wav").write_bytes(b"RIFF")
        write_stem_hash(proj, track_id, defaults=load_defaults())

    monkeypatch.setattr(
        "podcast_mcp.util.project_state.snapshot_project",
        MagicMock(side_effect=AssertionError("stale path copied the project")),
    )
    monkeypatch.setattr(steps, "ffmpeg", MagicMock())
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)

    result = steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})

    assert result == "0 rendered, 2 cached (2 total)"
    assert (proj.artifacts_dir() / "track_outputs.json").is_file()


def test_stem_rejects_edit_to_a_cached_stem_during_render(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """A stem found fresh (and so never re-rendered) still guards its fingerprint hash."""
    from podcast_mcp.engines.play_audit import write_stem_hash

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    out_dir = proj.artifacts_dir() / "tracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "bed.wav").write_bytes(b"RIFF")
    write_stem_hash(proj, "bed", defaults=load_defaults())

    class MutatingEngine:
        def render_dialogue_track(self, _snapshot, _track, out, _defaults):
            with project_state_lock(proj):
                proj.track_by_id("bed").gain_db = 3.0
            out.write_bytes(b"host audio")
            return out

    monkeypatch.setattr(steps, "ffmpeg", MutatingEngine)
    with pytest.raises(RuntimeError, match="project changed during stem rendering"):
        steps.assemble_timeline(proj, {"performance": {"max_workers": 2}})
    assert not (proj.artifacts_dir() / "track_outputs.json").exists()


def test_export_deliverables_with_chapters(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.chapters = [ChapterMarker(time=0.0, title="Start"), ChapterMarker(time=1.5, title="Two")]
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    summary = steps.export_deliverables(proj, defaults)
    chapters = json.loads((proj.export_dir() / f"{proj.name}.chapters.json").read_text("utf-8"))
    assert chapters == {
        "version": "1.2.0",
        "chapters": [{"startTime": 0, "title": "Start"}, {"startTime": 1.5, "title": "Two"}],
    }
    assert summary.startswith("2 audio files, 2 chapters, SRT+MD")
    assert (proj.export_dir() / f"{proj.name}.srt").is_file()


def test_export_deliverables_validates_captions_before_writing_audio(
    minimal_project, sample_wav, tmp_workspace
):
    """A bad export.captions value fails before any file lands in export/ (#816): audio
    formats used to write first, with only the later SRT step catching a bad config."""
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    bad_defaults = {
        **defaults,
        "export": {
            **defaults.get("export", {}),
            "captions": {"max_duration_sec": 7.0, "min_duration_sec": 9.0},
        },
    }
    with pytest.raises(ValueError, match="min_duration_sec"):
        steps.export_deliverables(proj, bad_defaults)
    assert list(proj.export_dir().glob("*")) == []


@pytest.mark.parametrize("with_music", [False, True])
def test_export_qc_ok_on_clean_run(minimal_project, sample_wav, tmp_workspace, with_music):
    """Reconcile pass 2 then mix -> master -> export stays ok, with or without a bed (#621)."""
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    if not with_music:
        proj.tracks = [t for t in proj.tracks if t.role != TrackRole.MUSIC]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4),
                TranscriptWord(text="uh", start=0.5, end=0.5),  # Whisper zero-duration word
            ],
        )
    ]
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    mark_reconciliation_fresh(proj, defaults=defaults)  # stands in for reconcile_transcript pass 2
    PipelineRunner(defaults=defaults).run(proj, only_step="mix_with_music")
    steps.master_loudness(proj, defaults)
    steps.export_deliverables(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "export_qc.json").read_text(encoding="utf-8"))
    assert qc["reconciliation"]["stale"] is False
    assert qc["issues"] == []
    assert qc["ok"] is True
    assert qc["timebase"]["tracks"]["host"]["zero_length_words"] == 1
    assert "unmapped_words" not in qc["timebase"]["tracks"]["host"]


def test_premix_rebuild_leaves_reconciliation_to_the_fingerprint(
    minimal_project, sample_wav, tmp_workspace
):
    """ensure_current_premix's inline assemble does not false-stale reconciliation (#621)."""
    from podcast_mcp.engines.play_audit import premix_path
    from podcast_mcp.engines.reconciliation_state import (
        mark_reconciliation_fresh,
        reconciliation_status,
    )

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    mark_reconciliation_fresh(proj, defaults=defaults)
    steps.mix_with_music(proj, defaults)

    with patch.object(steps, "assemble_timeline", wraps=steps.assemble_timeline) as assemble:
        premix_path(proj).unlink()  # missing premix: rebuilt
        steps.ensure_current_premix(proj, defaults)
        proj.track_by_id("bed").fader_db = -6.0  # music-only mix change: rebuilt
        steps.ensure_current_premix(proj, defaults)
    assert assemble.call_count == 2
    assert premix_path(proj).is_file()
    assert reconciliation_status(proj, defaults=defaults)["stale"] is False

    proj.track_by_id("host").gain_db = 3.0  # dialogue change: the fingerprint catches it
    steps.ensure_current_premix(proj, defaults)
    assert reconciliation_status(proj, defaults=defaults)["stale"] is True


def test_ingest_waveform_failure_tolerated(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch(
        "podcast_mcp.pipeline.steps.ensure_project_waveforms",
        return_value=0,
    ):
        summary = steps.ingest_tracks(proj, load_defaults())
    assert proj.track_by_id("host").media.duration_sec
    assert "0 waveforms" in summary


def test_transcribe_tracks_mock(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    from podcast_mcp.project.transcript_context import (
        DEFAULT_PROMPT_PRIMER,
        TranscriptContext,
        load_transcript_context,
    )

    ctx = TranscriptContext(terms=["Kaczynski"], vocabulary_revision="revision-one")
    write_files(ctx, proj.workspace_path())
    mock_tr = MagicMock()
    mock_tr.track_id = "host"
    mock_tr.words = []
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [mock_tr]
        steps.transcribe_tracks(proj, load_defaults())
        assert (
            eng_cls.return_value.transcribe_all_dialogue.call_args.kwargs["initial_prompt"]
            == f"{DEFAULT_PROMPT_PRIMER} Kaczynski"
        )
    assert proj.transcripts
    assert mock_tr.vocabulary_revision == "revision-one"
    assert load_transcript_context(proj).vocabulary_revision == "revision-one"


def test_transcribe_tracks_reruns_a_transcript_made_in_another_language(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.transcripts = [
        Transcript(
            track_id="host",
            asr_language="en",
            words=[TranscriptWord(text="hi", start=0, end=0.5)],
        )
    ]
    defaults = load_defaults()
    defaults["transcribe"]["language"] = "de"
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = []
        summary = steps.transcribe_tracks(proj, defaults).summary
    kwargs = eng_cls.return_value.transcribe_all_dialogue.call_args.kwargs
    assert ([j.track_id for j in kwargs["jobs"]], kwargs["language"]) == (["host"], "de")
    assert "0 reused" in summary


def test_transcribe_keeps_revision_stale_when_vocabulary_changes_during_run(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.project.transcript_context import TranscriptContext, load_transcript_context

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    write_files(
        TranscriptContext(terms=["Old"], vocabulary_revision="revision-one"), proj.workspace_path()
    )

    def transcribe(*_args, **_kwargs):
        write_files(
            TranscriptContext(terms=["New"], vocabulary_revision="revision-two"),
            proj.workspace_path(),
        )
        return []

    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.side_effect = transcribe
        steps.transcribe_tracks(proj, load_defaults())

    ctx = load_transcript_context(proj)
    assert ctx.terms == ["New"]
    assert ctx.vocabulary_revision == "revision-two"
    assert all(t.vocabulary_revision is None for t in proj.transcripts)


def test_transcribe_records_started_revision_when_vocabulary_changes_during_run(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Transcript
    from podcast_mcp.project.transcript_context import TranscriptContext, load_transcript_context

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    write_files(
        TranscriptContext(terms=["Old"], vocabulary_revision="revision-one"), proj.workspace_path()
    )

    def transcribe(*_args, **_kwargs):
        write_files(
            TranscriptContext(terms=["New"], vocabulary_revision="revision-two"),
            proj.workspace_path(),
        )
        return [Transcript(track_id="host", words=[])]

    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.side_effect = transcribe
        steps.transcribe_tracks(proj, load_defaults())

    assert [t.vocabulary_revision for t in proj.transcripts if t.track_id == "host"] == [
        "revision-one"
    ]
    assert load_transcript_context(proj).vocabulary_revision == "revision-two"


def test_transcribe_tracks_trims_a_stretched_word_onto_its_audio(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    stretched = Transcript(
        track_id="host",
        words=[TranscriptWord(text="don't", start=1.0, end=10.0)],
    )
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [stretched]
        summary = steps.transcribe_tracks(proj, load_defaults()).summary

    word = proj.transcript_for_track("host").words[0]
    assert (word.start, round(word.end, 2), word.trimmed_from) == (1.0, 2.0, (1.0, 10.0))
    assert "1 implausible word span(s) trimmed" in summary
    data = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    assert data["flag_count"] == 0


def test_transcribe_tracks_writes_timing_report(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    # An undecodable recording leaves the stretched word to the anomalous-duration flag.
    (tmp_workspace / "raw" / "host.wav").write_bytes(b"not audio")
    stretched = Transcript(
        track_id="host",
        words=[TranscriptWord(text="don't", start=1.0, end=10.0)],
    )
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [stretched]
        steps.transcribe_tracks(proj, load_defaults())
    timing = proj.artifacts_dir() / "transcript_timing.json"
    assert timing.is_file()
    data = json.loads(timing.read_text(encoding="utf-8"))
    assert data["flag_count"] == 1
    assert data["flags"][0]["reason"] == "anomalous_word_duration"
    assert data["flags"][0]["end"] == 10.0
    assert data["forced_alignment"] == {
        "enabled": False,
        "model": None,
        "requested": None,
        "installed": False,
        "blocked": False,
        "reason": (
            "unavailable: word aligner 'onnx-base' is not downloaded "
            "(podcast bootstrap --component word-aligner)"
        ),
        "jobs": [],
    }
    assert data["punctuation_flags"] == []


def _two_track_dialogue_words(punctuated: int, total: int = 100) -> list:
    from podcast_mcp.models import TranscriptWord

    return [
        TranscriptWord(text=("word." if i < punctuated else "word"), start=float(i), end=i + 0.4)
        for i in range(total)
    ]


def test_transcribe_tracks_flags_low_punctuation_track_against_peers(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Transcript

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    (tmp_workspace / "raw" / "guest.wav").write_bytes(sample_wav.read_bytes())
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav"),
        )
    )
    save_project(proj, minimal_project)
    proj = load_project(minimal_project)

    host_transcript = Transcript(track_id="host", words=_two_track_dialogue_words(1))
    guest_transcript = Transcript(track_id="guest", words=_two_track_dialogue_words(18))
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            host_transcript,
            guest_transcript,
        ]
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "low punctuation rate on host" in summary
    data = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8"))
    assert [f["track_id"] for f in data["punctuation_flags"]] == ["host"]


def test_ingest_skips_track_without_media(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks.append(Track(id="empty", label="Empty", role=TrackRole.DIALOGUE, media=None))
    with patch("podcast_mcp.pipeline.steps.ffmpeg") as ff:
        steps.ingest_tracks(proj, load_defaults())
    probed_paths = [call.args[0].name for call in ff.return_value.probe.call_args_list]
    assert "host.wav" in probed_paths
    assert all("empty" not in str(p) for p in probed_paths)


def test_ingest_raises_when_media_missing(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.track_by_id("host").media.path = "raw/missing.wav"
    with pytest.raises(FileNotFoundError):
        steps.ingest_tracks(proj, load_defaults())


def test_clean_audio_skips_non_dialogue_and_existing_highpass(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="highpass", params={"frequency": 80})],
        )
    ]
    steps.clean_audio(proj, load_defaults())
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    assert len(chain.effects) == 1


def test_balance_tracks_skips_non_dialogue_and_none_loudness(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks[0].media = None
    proj.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/host.wav"),
        )
    )
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=[]):
        steps.balance_tracks(proj, load_defaults())
    assert proj.track_by_id("host").gain_db == 0.0


def test_compress_tracks_skips_non_dialogue(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks = [t for t in proj.tracks if t.role != TrackRole.DIALOGUE]
    steps.compress_tracks(proj, load_defaults())
    assert not proj.processing_chains


def test_render_stems_skips_unsupported_role_and_no_media(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    ghost = Track(id="ghost", label="Ghost", role=TrackRole.DIALOGUE, media=None)
    ghost.role = "unknown"  # type: ignore[assignment]
    proj.tracks.append(ghost)
    with patch("podcast_mcp.pipeline.steps.ffmpeg") as ff:
        ff.return_value.render_dialogue_track = MagicMock(
            side_effect=lambda _p, _t, out, _d: out.write_bytes(b"RIFF") or out
        )
        steps.render_dialogue_stems(proj, load_defaults())
    ff.return_value.render_dialogue_track.assert_called()


def test_mix_with_music_assembles_when_meta_missing(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    meta = proj.artifacts_dir() / "track_outputs.json"
    if meta.is_file():
        meta.unlink()
    steps.mix_with_music(proj, defaults)
    assert meta.is_file()
    assert (proj.artifacts_dir() / "premix.wav").is_file()


def test_mix_with_music_skips_muted_track(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.assemble_timeline(proj, defaults)
    proj.track_by_id("host").muted = True
    steps.mix_with_music(proj, defaults)
    assert (proj.artifacts_dir() / "premix.wav").is_file()


def test_master_loudness_mixes_when_no_premix(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    premix = proj.artifacts_dir() / "premix.wav"
    if premix.is_file():
        premix.unlink()
    steps.master_loudness(proj, defaults)
    assert (proj.artifacts_dir() / "mastered.wav").is_file()


def test_master_loudness_writes_qc_report(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.master_loudness(proj, defaults)
    qc_path = proj.artifacts_dir() / "master_qc.json"
    assert qc_path.is_file()
    qc = json.loads(qc_path.read_text(encoding="utf-8"))
    assert qc["target_integrated_lufs"] == -16.0
    assert qc["target_true_peak_db"] == -1.5
    assert "issues" in qc
    assert (qc["plan"], qc["normalization_type"], qc["limiter"]) == ("loudnorm", "linear", None)


def test_master_loudness_qc_flags_out_of_tolerance(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    with patch(
        "podcast_mcp.engines.ffmpeg.FFmpegEngine.measure_loudness_full",
        return_value={"integrated_lufs": -10.0, "true_peak_db": 0.0, "lra": 5.0},
    ):
        steps.master_loudness(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "master_qc.json").read_text(encoding="utf-8"))
    assert qc["within_tolerance"] is False
    assert len(qc["issues"]) == 2


def test_master_loudness_reports_both_passes_on_one_bar(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.util import progress as progress_mod
    from podcast_mcp.util.progress import RecordingProgress, bind_progress
    from podcast_mcp.util.progress import task as task_mod

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)

    t = [0.0]

    def _tick() -> float:
        t[0] += progress_mod.PROGRESS_UPDATE_MIN_INTERVAL_SEC
        return t[0]

    rec = RecordingProgress()
    with patch.object(task_mod, "_update_clock", _tick), bind_progress(rec):
        steps.master_loudness(proj, defaults)

    loudnorm_updates = [
        e for e in rec.events if e.task_id == "master_loudnorm" and e.kind == "update"
    ]
    assert loudnorm_updates
    currents = [e.current for e in loudnorm_updates]
    assert currents == sorted(currents)
    totals = {e.total for e in loudnorm_updates if e.total is not None}
    assert len(totals) == 1
    (total,) = totals
    assert total % 2 == 0
    assert currents[-1] == total
    messages = [e.message or "" for e in loudnorm_updates]
    assert any(m.startswith("Measuring loudness") for m in messages)
    assert any(m.startswith("Normalizing loudness") for m in messages)

    qc_updates = [e for e in rec.events if e.task_id == "master_qc_measure" and e.kind == "update"]
    assert qc_updates
    assert all((e.message or "").startswith("Checking master loudness") for e in qc_updates)


def test_media_seconds_reporter_names_a_restarted_decode_so_its_text_never_counts_back():
    """DA-04: the limiter reuses one callback for several renders; each restart is a new pass."""
    task = MagicMock()
    report = steps._media_seconds_reporter(
        task, verb="Normalizing loudness", pass_index=1, passes=2
    )
    for done in (0.0, 30.2, 60.0, 0.4, 59.0, 60.0, 0.0, 55.0, 60.0):
        report(done, 60.0)
    messages = [c.kwargs["message"] for c in task.advance_to.call_args_list]
    assert messages == [
        "Normalizing loudness 0 of 60 s",
        "Normalizing loudness 30 of 60 s",
        "Normalizing loudness 60 of 60 s",
        "Normalizing loudness (pass 2) 0 of 60 s",
        "Normalizing loudness (pass 2) 59 of 60 s",
        "Normalizing loudness (pass 2) 60 of 60 s",
        "Normalizing loudness (pass 3) 0 of 60 s",
        "Normalizing loudness (pass 3) 55 of 60 s",
        "Normalizing loudness (pass 3) 60 of 60 s",
    ]
    assert {c.kwargs["total"] for c in task.advance_to.call_args_list} == {120}


def test_media_seconds_reporter_ignores_a_one_second_step_back():
    """DA-04: -progress jitter of a second is neither a new pass nor a count back."""
    task = MagicMock()
    report = steps._media_seconds_reporter(task, verb="Measuring loudness")
    for done in (10.0, 9.6, 11.0, 61.5, 59.9, 60.0):
        report(done, 60.0)
    messages = [c.kwargs["message"] for c in task.advance_to.call_args_list]
    assert messages == [
        "Measuring loudness 10 of 60 s",
        "Measuring loudness 11 of 60 s",
        "Measuring loudness 60 of 60 s",
    ]


def test_master_loudness_limits_a_peaky_premix_onto_the_target(
    minimal_project, peaky_wav, tmp_workspace
):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, peaky_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    summary = steps.master_loudness(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "master_qc.json").read_text(encoding="utf-8"))
    assert summary == "mastered to \u221216.0 LUFS (gain + limiter, within tolerance)"
    assert qc["issues"] == []
    assert qc["within_tolerance"] is True
    # The real premix stats, not a processed intermediate: +7.6 dB would put
    # its -1.0 dBTP peaks at +6.6 dBTP (music bed is staged under dialogue).
    # ffmpeg builds round ebur128 readings differently by a tenth or two, so
    # measured values get that slack; the plan and the outcome stay exact.
    measured = pytest.approx
    assert qc["premix_input"] == {
        "input_i": measured(-23.6, abs=0.2),
        "input_tp": measured(-1.0, abs=0.2),
        "input_lra": measured(0.8, abs=0.2),
        "input_thresh": measured(-33.6, abs=0.2),
        "target_offset": 0.0,
    }
    assert qc["plan"] == "limit"
    assert qc["normalization_type"] is None
    assert qc["limiter"] == {
        "gain_db": measured(7.6, abs=0.2),
        "drive_db": measured(9.7, abs=0.3),
        "limit_db": -2.0,
        "renders": 2,
        "converged": True,
        "trim_db": measured(0.2, abs=0.2),
        "peak_reduction_db": measured(10.7, abs=0.3),
        "loudness_reduction_lu": measured(2.3, abs=0.3),
    }
    assert qc["measured"]["integrated_lufs"] == measured(-16.0, abs=0.1)
    assert qc["measured"]["true_peak_db"] <= -1.5


def test_master_loudness_qc_says_when_the_limiter_did_not_converge(
    minimal_project, dense_clicks_wav, tmp_workspace
):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, dense_clicks_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    summary = steps.master_loudness(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "master_qc.json").read_text(encoding="utf-8"))
    assert summary == "mastered to \u221217.7 LUFS (gain + limiter, 1 QC issues)"
    assert qc["within_tolerance"] is False
    assert qc["issues"] == ["Limiter did not converge after 3 renders (-17.7 LUFS, target -16.0)"]
    assert qc["limiter"]["converged"] is False


def test_export_deliverables_without_combined_transcript(
    minimal_project, sample_wav, tmp_workspace
):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.combined_transcript = None
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    steps.export_deliverables(proj, defaults)
    assert not (proj.export_dir() / f"{proj.name}.srt").is_file()


def test_utterances_to_srt_empty(minimal_project):
    from podcast_mcp.export.transcript import utterances_to_srt

    proj = load_project(minimal_project)
    proj.combined_transcript = None
    assert utterances_to_srt(proj) == ""


def test_analyze_focus_cuts_skips_outline_when_disabled(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = {**load_defaults(), "focus": {"enabled": False}}
    steps.analyze_focus_cuts(proj, defaults)
    assert not (proj.artifacts_dir() / "focus_outline.json").is_file()


def test_balance_tracks_absolute_path_and_none_measurement(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    host = proj.track_by_id("host")
    host.media.path = str((proj.workspace_path() / "raw" / "host.wav").resolve())
    with patch.object(FFmpegEngine, "measure_loudness_blocks", side_effect=[_blocks(-22.0)]):
        steps.balance_tracks(proj, load_defaults())
    assert host.gain_db != 0.0


def test_balance_tracks_skips_when_loudness_missing(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=[]):
        steps.balance_tracks(proj, load_defaults())
    assert proj.track_by_id("host").gain_db == 0.0


def test_render_stems_skips_track_without_media(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.track_by_id("bed").media = None
    with (
        patch("podcast_mcp.pipeline.steps.ffmpeg") as ff,
        patch("podcast_mcp.pipeline.steps.schedule_stem_waveforms") as waveforms,
    ):
        ff.return_value.render_dialogue_track = MagicMock(
            side_effect=lambda _p, _t, out, _d: out.write_bytes(b"RIFF") or out
        )
        steps.assemble_timeline(proj, load_defaults())
    assert ff.return_value.render_dialogue_track.call_count == 1
    assert waveforms.call_args.args[1] == ["host"]


def test_pass_one_stems_queue_no_waveform_pyramids(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with (
        patch("podcast_mcp.pipeline.steps.ffmpeg") as ff,
        patch("podcast_mcp.pipeline.steps.schedule_stem_waveforms") as waveforms,
    ):
        ff.return_value.render_dialogue_track = MagicMock(
            side_effect=lambda _p, _t, out, _d: out.write_bytes(b"RIFF") or out
        )
        steps.render_dialogue_stems(proj, load_defaults())
    assert ff.return_value.render_dialogue_track.call_count >= 1
    waveforms.assert_not_called()


def test_mix_with_music_skips_music_without_media(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.track_by_id("bed").media = None
    defaults = load_defaults()
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    assert (proj.artifacts_dir() / "premix.wav").is_file()


def test_export_deliverables_creates_master_when_missing(
    minimal_project, sample_wav, tmp_workspace
):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    mastered = proj.artifacts_dir() / "mastered.wav"
    if mastered.is_file():
        mastered.unlink()
    steps.export_deliverables(proj, defaults)
    assert mastered.is_file()


def test_export_deliverables_remasters_after_a_remix(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    before = read_mastered_hash(proj)
    assert before is not None
    proj.track_by_id("host").fader_db = -6.0
    steps.export_deliverables(proj, defaults)
    assert premix_stale_vs_mix(proj, defaults=defaults) is False
    assert mastered_is_fresh(proj)
    assert read_mastered_hash(proj) != before


def test_export_deliverables_writes_qc_stale_warning(minimal_project, sample_wav, tmp_workspace):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    steps.export_deliverables(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "export_qc.json").read_text(encoding="utf-8"))
    assert qc["reconciliation"]["stale"] is True
    assert qc["ok"] is False
    assert any("reconciliation is stale" in issue.lower() for issue in qc["issues"])


def test_export_deliverables_writes_qc_ok_when_reconciled_and_within_tolerance(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    mark_reconciliation_fresh(proj, defaults=defaults)
    steps.export_deliverables(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "export_qc.json").read_text(encoding="utf-8"))
    assert qc["reconciliation"]["stale"] is False
    assert qc["ok"] is True
    assert qc["issues"] == []


def test_export_deliverables_qc_rolls_up_master_qc_issues(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh

    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.ingest_tracks(proj, defaults)
    steps.assemble_timeline(proj, defaults)
    steps.mix_with_music(proj, defaults)
    steps.master_loudness(proj, defaults)
    mark_reconciliation_fresh(proj, defaults=defaults)
    master_qc_path = proj.artifacts_dir() / "master_qc.json"
    master_qc = json.loads(master_qc_path.read_text(encoding="utf-8"))
    master_qc.update(measured=None, within_tolerance=False, issues=["True peak exceeds target"])
    master_qc_path.write_text(json.dumps(master_qc), encoding="utf-8")
    steps.export_deliverables(proj, defaults)
    qc = json.loads((proj.artifacts_dir() / "export_qc.json").read_text(encoding="utf-8"))
    assert qc["ok"] is False
    assert "True peak exceeds target" in qc["issues"]
    assert qc["master_qc"]["within_tolerance"] is False


def test_write_export_qc_tolerates_corrupt_master_qc(minimal_project, tmp_workspace):
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh

    proj = load_project(minimal_project)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    (proj.artifacts_dir() / "master_qc.json").write_text("not json", encoding="utf-8")
    qc = steps.write_export_qc(proj, defaults=load_defaults())
    assert qc["master_qc"] is None
    assert qc["ok"] is True
    assert "timebase" in qc
    assert "tracks" in qc["timebase"]


def test_write_export_qc_timebase_issues(minimal_project, tmp_workspace):
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh
    from podcast_mcp.models import Clip, Transcript, TranscriptWord

    proj = load_project(minimal_project)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    proj.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=60.0,
            timeline_start=0.0,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=90.0,
            source_end=200.0,
            timeline_start=60.0,
        ),
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="gap", start=70.0, end=72.0)],
        )
    ]
    qc = steps.write_export_qc(proj, defaults=load_defaults())
    assert qc["timebase"]["ok"] is False
    assert not qc["ok"]


def test_write_export_qc_flags_stacked_same_source_clips(minimal_project, tmp_workspace):
    from podcast_mcp.engines.reconciliation_state import mark_reconciliation_fresh
    from podcast_mcp.models import Clip

    proj = load_project(minimal_project)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    proj.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=60.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=0.0, source_end=60.0, timeline_start=0.0),
    ]
    qc = steps.write_export_qc(proj, defaults=load_defaults())
    assert not qc["ok"]
    assert any("stacked" in i for i in qc["timebase"]["issues"])


def test_ingest_tracks_resolves_relative_media_path(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    host = proj.track_by_id("host")
    host.media.path = str((proj.workspace_path() / "raw" / "host.wav").resolve())
    with patch("podcast_mcp.pipeline.steps.ensure_project_waveforms", return_value=0):
        steps.ingest_tracks(proj, load_defaults())
    assert host.media.duration_sec is not None


def test_transcribe_tracks_keeps_old_revision_on_rows_not_rerun(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.models import Transcript
    from podcast_mcp.project.transcript_context import TranscriptContext

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.transcripts = [Transcript(track_id="guest", words=[], vocabulary_revision="revision-zero")]
    write_files(
        TranscriptContext(terms=["New"], vocabulary_revision="revision-one"), proj.workspace_path()
    )
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[])
        ]
        steps.transcribe_tracks(proj, load_defaults())
    revisions = {t.track_id: t.vocabulary_revision for t in proj.transcripts}
    assert revisions == {"guest": "revision-zero", "host": "revision-one"}


def _asr_result():
    from podcast_mcp.models import Transcript, TranscriptWord

    return Transcript(track_id="", words=[TranscriptWord(text="teh", start=0.0, end=0.5)])


def test_transcribe_tracks_second_run_reuses_and_keeps_corrections(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        first = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "1 processed, 0 reused" in first
    assert proj.transcripts[0].audio_sha256
    assert proj.transcripts[0].audio_size == (tmp_workspace / "raw" / "host.wav").stat().st_size
    proj.transcripts[0].words[0].text = "the"
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        second = steps.transcribe_tracks(proj, load_defaults()).summary
    eng_cls.assert_not_called()
    assert "0 processed, 1 reused" in second
    assert proj.transcripts[0].words[0].text == "the"


def test_transcribe_tracks_honours_input_keyed_cache(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.models import Transcript, TranscriptWord
    from podcast_mcp.project.transcript_context import TranscriptContext

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    write_files(TranscriptContext(transcribe={"initial_prompt": False}), proj.workspace_path())
    engine = Engine(defaults=load_defaults())
    cache = engine.cache_path(proj, "host", tmp_workspace / "raw" / "host.wav", language="en")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        Transcript(
            track_id="host", words=[TranscriptWord(text="old", start=0, end=0.5)]
        ).model_dump_json(),
        encoding="utf-8",
    )
    defaults = load_defaults()
    with patch.object(Engine, "transcribe_file") as asr:
        summary = steps.transcribe_tracks(proj, defaults).summary
    asr.assert_not_called()
    assert "1 processed, 0 reused" in summary
    assert proj.transcripts[0].words[0].text == "old"


def test_transcribe_tracks_builds_engine_from_yaml_options(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.asr_options import AsrOptions

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    defaults["transcribe"]["vad"]["threshold"] = 0.25
    seen: list[AsrOptions] = []

    def fake(self, *a, **k):
        seen.append(self.options)
        return _asr_result()

    with patch.object(Engine, "transcribe_file", fake):
        steps.transcribe_tracks(proj, defaults)
    assert seen and seen[0].vad_threshold == 0.25


def test_transcribe_tracks_force_bypasses_asr_cache(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", side_effect=lambda *a, **k: _asr_result()) as asr:
        steps.transcribe_tracks(proj, load_defaults())
        assert any(proj.transcripts_dir().glob("host_*.json"))
        summary = steps.transcribe_tracks(proj, transcribe_run_config(None, force=True)).summary
    assert asr.call_count == 2
    assert "1 processed, 0 reused" in summary


def test_transcribe_tracks_confirmed_overwrite_replaces_edited_in_batch(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _edited_stale_transcript(proj)
    defaults = {
        **transcribe_run_config(None, force=True, overwrite_edited=True),
        "_pipeline_unattended": True,
    }
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        summary = steps.transcribe_tracks(proj, defaults).summary
    assert "1 edited overwritten" in summary
    assert proj.transcripts[0].words[0].text == "teh"


def _edited_stale_transcript(proj):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="mine", start=0, end=0.5)],
            audio_sha256="0" * 64,
            user_edited=True,
        )
    ]


def test_transcribe_tracks_refuses_edited_overwrite_unattended(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.edits.transcript_reuse import TranscriptOverwriteRefused

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _edited_stale_transcript(proj)
    defaults = {**load_defaults(), "_pipeline_unattended": True}
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        with pytest.raises(TranscriptOverwriteRefused):
            steps.transcribe_tracks(proj, defaults)
    eng_cls.assert_not_called()
    assert proj.transcripts[0].words[0].text == "mine"


def test_transcribe_tracks_attended_overwrite_warns(
    minimal_project, sample_wav, tmp_workspace, caplog, monkeypatch
):
    from podcast_mcp.engines import TranscriptionEngine as Engine

    monkeypatch.delenv("PODCAST_BATCH", raising=False)
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _edited_stale_transcript(proj)
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        caplog.at_level("WARNING"),
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "1 edited overwritten" in summary
    assert "overwrites edited transcript" in caplog.text
    assert proj.transcripts[0].words[0].text == "teh"


def _words_project(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import Transcript, TranscriptWord

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    words = [TranscriptWord(text=f"w{i}", start=1.0 + i, end=2.0 + i) for i in range(5)]
    words.append(TranscriptWord(text="bleed", start=10.0, end=15.0, suppressed=True))
    proj.transcript_data.per_track = [Transcript(track_id="host", words=words)]
    return proj


def test_balance_measures_through_the_track_chain(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(effect="highpass", params={"frequency": 80}),
                ProcessingEffect(effect="acompressor", params={"threshold_db": -20, "ratio": 3}),
            ],
        )
    ]
    with patch.object(
        FFmpegEngine, "measure_loudness_blocks", return_value=_blocks(-20.0)
    ) as measure:
        steps.balance_tracks(proj, load_defaults())
    af = measure.call_args[0][1]
    assert "highpass=f=" in af and "acompressor=" in af


def test_balance_gates_to_own_non_suppressed_words(minimal_project, sample_wav, tmp_workspace):
    proj = _words_project(minimal_project, sample_wav, tmp_workspace)
    blocks = (
        [(1.2 + 0.1 * i, -20.0) for i in range(50)]
        + [(10.2 + 0.1 * i, -30.0) for i in range(50)]
        + [(20.0 + 0.1 * i, -60.0) for i in range(50)]
    )
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=blocks):
        summary = steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    assert proj.track_by_id("host").gain_db == 0.0
    assert "speech-gated" in summary
    assert "host -20 LUFS (+0.0 dB)" in summary


def test_balance_reports_ungated_without_a_transcript(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=_blocks(-24.0)):
        summary = steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    assert "ungated" in summary


def test_balance_keeps_gain_and_names_an_unmeasured_track(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.track_by_id("host").gain_db = 4.0
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=[]):
        summary = steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    assert proj.track_by_id("host").gain_db == 4.0
    assert "not measured, gain kept: host" in summary


def test_balance_cancel_midway_changes_no_gain(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.util.progress import CancelledProgress

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/host.wav"),
        )
    )
    with (
        patch.object(
            FFmpegEngine,
            "measure_loudness_blocks",
            side_effect=[_blocks(-26.0), CancelledProgress()],
        ),
        pytest.raises(CancelledProgress),
    ):
        steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    assert proj.track_by_id("host").gain_db == 0.0
    assert proj.track_by_id("guest").gain_db == 0.0


def test_balance_gates_to_words_the_clips_keep(minimal_project, sample_wav, tmp_workspace):
    proj = _words_project(minimal_project, sample_wav, tmp_workspace)  # words 1.0-6.0
    proj.clips = [
        Clip(id="c_host", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0)
    ]
    blocks = [(1.5 + 0.1 * i, -20.0) for i in range(30)] + [
        (5.5 + 0.1 * i, -30.0) for i in range(10)
    ]
    with patch.object(FFmpegEngine, "measure_loudness_blocks", return_value=blocks):
        summary = steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    assert proj.track_by_id("host").gain_db == 0.0  # the cut -30 LUFS words don't count
    assert "speech-gated" in summary


def test_balance_keeps_gain_when_every_word_is_cut(minimal_project, sample_wav, tmp_workspace):
    proj = _words_project(minimal_project, sample_wav, tmp_workspace)  # words 1.0-6.0
    proj.track_by_id("host").gain_db = 3.0
    proj.clips = [
        Clip(id="c_host", track_id="host", source_start=20.0, source_end=30.0, timeline_start=0.0)
    ]
    with patch.object(
        FFmpegEngine, "measure_loudness_blocks", return_value=_blocks(-30.0)
    ) as measure:
        summary = steps.balance_tracks(proj, {"balance": {"dialogue_lufs": -20.0}})
    measure.assert_not_called()
    assert proj.track_by_id("host").gain_db == 3.0
    assert "not measured, gain kept: host" in summary
    assert "speech-gated" not in summary


def test_transcribe_tracks_summary_counts_suspect_hallucinations(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.models import Transcript, TranscriptWord

    def _flag_first(words, path):
        words[0].suspect_hallucination = True
        return 1

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    asr = Transcript(track_id="", words=[TranscriptWord(text="ghost", start=0.0, end=0.5)])
    with (
        patch.object(Engine, "transcribe_file", return_value=asr),
        patch("podcast_mcp.engines.asr_silence.flag_silent_words_in_file", side_effect=_flag_first),
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "1 suspect hallucinations" in summary


@pytest.fixture
def aligner_installed(monkeypatch, tmp_path):
    """A complete fake onnx-base snapshot, so forced alignment resolves on (#780)."""
    return plant_pinned_word_aligner(monkeypatch, tmp_path)


def _first_pass(proj):
    from podcast_mcp.engines import TranscriptionEngine as Engine

    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch("podcast_mcp.engines.word_align.WordAligner.load", side_effect=RuntimeError("stub")),
    ):
        steps.transcribe_tracks(proj, load_defaults())


def test_transcribe_tracks_reuses_silence_flags_without_decoding(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    assert proj.transcripts[0].silence_filter_fingerprint
    with patch("podcast_mcp.engines.asr_silence.flag_silent_words_in_file") as decode:
        steps.transcribe_tracks(proj, load_defaults())
    decode.assert_not_called()


def test_transcribe_tracks_rechecks_same_span_phrase_correction(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.edits.transcript_correct import correct_phrase
    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)

    def _flag(words, path):
        words[0].suspect_hallucination = True
        return 1

    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch("podcast_mcp.engines.asr_silence.flag_silent_words_in_file", side_effect=_flag),
    ):
        steps.transcribe_tracks(proj, load_defaults())
    transcript = proj.transcripts[0]
    original_fingerprint = transcript.silence_filter_fingerprint
    assert transcript.words[0].suspect_hallucination

    correct_phrase(proj, "host", 0, 0, "fixed")
    assert (transcript.words[0].start, transcript.words[0].end) == (0.0, 0.5)
    assert not transcript.words[0].suspect_hallucination
    with (
        patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as engine,
        patch(
            "podcast_mcp.engines.asr_silence.flag_silent_words_in_file", side_effect=_flag
        ) as decode,
    ):
        steps.transcribe_tracks(proj, load_defaults())
        steps.transcribe_tracks(proj, load_defaults())
    engine.assert_not_called()
    decode.assert_called_once()
    assert transcript.words[0].suspect_hallucination
    assert transcript.silence_filter_fingerprint == original_fingerprint


def test_transcribe_tracks_rechecks_legacy_and_changed_word_spans(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    transcript = proj.transcripts[0]
    transcript.silence_filter_fingerprint = None
    with patch(
        "podcast_mcp.engines.asr_silence.flag_silent_words_in_file", return_value=0
    ) as decode:
        steps.transcribe_tracks(proj, load_defaults())
        transcript.words[0].start += 0.01
        steps.transcribe_tracks(proj, load_defaults())
    assert decode.call_count == 2


def test_transcribe_tracks_disabled_filter_clears_reused_flags(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    proj.transcripts[0].words[0].suspect_hallucination = True
    defaults = load_defaults()
    defaults["transcribe"]["silence_filter"]["enabled"] = False
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine"):
        second = steps.transcribe_tracks(proj, defaults).summary
    assert proj.transcripts[0].words[0].suspect_hallucination is False
    assert "suspect hallucinations" not in second


def test_transcribe_tracks_reused_decode_failure_reports_skip(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    proj.transcripts[0].silence_filter_fingerprint = None
    with (
        patch("podcast_mcp.pipeline.steps.TranscriptionEngine"),
        patch("podcast_mcp.engines.asr_silence.flag_silent_words_in_file", return_value=None),
    ):
        second = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "silence filter skipped on 1 track(s)" in second


def test_transcribe_tracks_summary_reports_silence_filter_skip(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch("podcast_mcp.engines.asr_silence.flag_silent_words_in_file", return_value=None),
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "silence filter skipped on 1 track(s)" in summary


def test_transcribe_tracks_reports_forced_alignment(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True

    align_jobs = [
        {
            "label": "Track host",
            "status": "aligned",
            "aligned_words": 3,
            "unaligned_words": 0,
        },
        {
            "label": "Track guest",
            "status": "failed",
            "reason": "x",
            "aligned_words": 0,
            "unaligned_words": 2,
        },
    ]
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            _asr_result(),
            _asr_result(),
        ]
        eng_cls.return_value.forced_alignment_jobs = align_jobs
        eng_cls.return_value.silence_filter_skipped = []
        summary = steps.transcribe_tracks(proj, defaults).summary

    timing = proj.artifacts_dir() / "transcript_timing.json"
    data = json.loads(timing.read_text(encoding="utf-8"))
    assert data["forced_alignment"] == {
        "enabled": True,
        "model": "onnx-base",
        "requested": True,
        "installed": True,
        "blocked": False,
        "reason": "on: transcribe.forced_alignment.enabled is true",
        "jobs": align_jobs,
    }
    assert "3 words re-timed" in summary
    assert "forced alignment kept Whisper timestamps on 1 track(s)" in summary
    assert "not re-timed" not in summary
    assert "acoustic evidence" not in summary


def test_transcribe_tracks_reports_no_evidence_words(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True

    align_jobs = [
        {
            "label": "Track host",
            "status": "aligned",
            "aligned_words": 3,
            "unaligned_words": 0,
            "no_evidence_words": 2,
        },
        {
            "label": "Track guest",
            "status": "failed",
            "reason": "x",
            "aligned_words": 0,
            "unaligned_words": 2,
        },
    ]
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [
            _asr_result(),
            _asr_result(),
        ]
        eng_cls.return_value.forced_alignment_jobs = align_jobs
        eng_cls.return_value.silence_filter_skipped = []
        summary = steps.transcribe_tracks(proj, defaults).summary

    assert "2 aligned word(s) with no acoustic evidence" in summary


def test_transcribe_tracks_flag_on_reports_reused_tracks_not_retimed(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        summary = steps.transcribe_tracks(proj, defaults).summary
    eng_cls.assert_not_called()
    assert "0 processed, 1 reused" in summary
    assert "0 words re-timed" in summary
    assert "1 reused track(s) not re-timed (Re-time words to re-time)" in summary


@pytest.mark.parametrize(
    "asr",
    [
        pytest.param({"language": "de"}, id="unsupported-language"),
        pytest.param({"words": []}, id="no-words"),
    ],
)
def test_transcribe_tracks_flag_on_skips_reused_tracks_the_aligner_cannot_place(
    minimal_project, sample_wav, tmp_workspace, asr, aligner_installed
):
    import copy

    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.models import Transcript, TranscriptWord

    fields = {"words": [TranscriptWord(text="teh", start=0.0, end=0.5)], **asr}
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with (
        patch.object(Engine, "transcribe_file", return_value=Transcript(track_id="", **fields)),
        patch("podcast_mcp.engines.word_align.WordAligner.load", side_effect=RuntimeError("stub")),
    ):
        steps.transcribe_tracks(proj, load_defaults())
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        summary = steps.transcribe_tracks(proj, defaults).summary
    eng_cls.assert_not_called()
    assert "0 processed, 1 reused" in summary
    assert "not re-timed" not in summary


def test_transcribe_tracks_flag_on_twice_does_not_report_retimed_reuse(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD, RetimeStats
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.word_align import WordAlignResult

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True
    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(
        [(0.1, 0.4)], RetimeStats(1, 0, 1, 0), 0.01, (0.9,)
    )
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        first = steps.transcribe_tracks(proj, defaults).summary
    assert "1 words re-timed" in first
    assert proj.transcripts[0].word_aligner == "onnx-base"
    assert proj.transcripts[0].alignment_score_method == ALIGNMENT_SCORE_METHOD
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        second = steps.transcribe_tracks(proj, defaults).summary
    eng_cls.assert_not_called()
    assert "0 processed, 1 reused" in second
    assert "not re-timed" not in second


def test_transcribe_tracks_retime_words_realigns_reused_from_asr_cache_without_whisper(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD, RetimeStats
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.word_align import WordAlignResult
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        _first_pass(proj)
    assert proj.transcripts[0].word_aligner is None
    assert proj.transcripts[0].alignment_score_method is None

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(
        [(0.1, 0.4)], RetimeStats(1, 0, 1, 0), 0.01, (0.9,)
    )
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        outcome = steps.transcribe_tracks(proj, defaults)

    assert outcome.reuse is None
    summary = outcome.summary
    assert "0 processed, 0 reused" in summary
    assert "1 reused track(s) re-timed from the ASR cache" in summary
    assert "1 words re-timed" in summary
    assert proj.transcripts[0].word_aligner == "onnx-base"
    assert proj.transcripts[0].alignment_score_method == ALIGNMENT_SCORE_METHOD

    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["retime"]["retimed"] == ["Track host"]
    assert timing["forced_alignment"]["retime"]["failed"] == []


def test_transcribe_tracks_retime_words_falls_back_to_pre_primer_cache(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    """#769: a project transcribed before the priming default still re-times, not re-runs ASR.

    Its ASR cache is keyed by the old (unprompted) prompt; plan_retime must fall back to it
    when the current primed prompt misses, and run_transcribe_plan must send that same
    fallback prompt on the real run, or the cache misses again and Whisper re-runs.
    """
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD, RetimeStats
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.word_align import WordAlignResult
    from podcast_mcp.project.transcript_context import TranscriptContext
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    write_files(TranscriptContext(transcribe={"initial_prompt": False}), proj.workspace_path())
    _first_pass(proj)
    # The project is re-opened under today's default (primed) prompt, as an older project
    # would be: nothing chose to disable priming, it simply predates #769.
    write_files(TranscriptContext(), proj.workspace_path())

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(
        [(0.1, 0.4)], RetimeStats(1, 0, 1, 0), 0.01, (0.9,)
    )
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        summary = steps.transcribe_tracks(proj, defaults).summary

    assert "0 processed, 0 reused" in summary
    assert "1 reused track(s) re-timed from the ASR cache" in summary
    assert "1 words re-timed" in summary
    assert proj.transcripts[0].word_aligner == "onnx-base"
    assert proj.transcripts[0].alignment_score_method == ALIGNMENT_SCORE_METHOD

    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["retime"]["retimed"] == ["Track host"]
    assert timing["forced_alignment"]["retime"]["failed"] == []


def test_transcribe_tracks_retime_words_skips_edited_without_confirmation(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD, RetimeStats
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.word_align import WordAlignResult
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)
    proj.transcripts[0].user_edited = True

    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(
        [(0.1, 0.4)], RetimeStats(1, 0, 1, 0), 0.01, (0.9,)
    )

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        summary = steps.transcribe_tracks(proj, defaults).summary
    assert "1 edited track(s) not re-timed" in summary
    assert proj.transcripts[0].word_aligner is None
    assert proj.transcripts[0].alignment_score_method is None

    confirmed = transcribe_run_config(
        load_defaults(), force=False, retime_words=True, overwrite_edited=True
    )
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        summary2 = steps.transcribe_tracks(proj, confirmed).summary
    assert "1 edited overwritten" in summary2
    assert proj.transcripts[0].word_aligner == "onnx-base"
    assert proj.transcripts[0].alignment_score_method == ALIGNMENT_SCORE_METHOD


def test_transcribe_tracks_retime_words_reports_missing_asr_cache(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        _first_pass(proj)
    for cache_file in proj.transcripts_dir().glob("host_*.json"):
        cache_file.unlink()

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch(
            "podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner
        ) as load_aligner,
    ):
        summary = steps.transcribe_tracks(proj, defaults).summary
    assert "1 track(s) with no ASR cache not re-timed (Re-transcribe to re-time)" in summary
    # nothing to re-time or transcribe: the aligner is not loaded (no pin hash)
    load_aligner.assert_not_called()


def test_transcribe_tracks_retime_words_fails_fast_without_the_word_aligner(
    minimal_project, sample_wav, tmp_workspace
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.services.pipeline.config import transcribe_run_config
    from podcast_mcp.util.model_missing import ModelMissing

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        _first_pass(proj)
    before = [(w.text, w.start, w.end) for w in proj.transcripts[0].words]

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
    ):
        with pytest.raises(ModelMissing):
            steps.transcribe_tracks(proj, defaults)

    assert proj.transcripts[0].word_aligner is None
    assert proj.transcripts[0].alignment_score_method is None
    after = [(w.text, w.start, w.end) for w in proj.transcripts[0].words]
    assert after == before


def _stub_aligner(spans=((0.1, 0.4),)):
    from podcast_mcp.engines.ctc_forced_align import RetimeStats
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.engines.word_align import WordAlignResult

    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(
        list(spans), RetimeStats(1, 0, len(spans), 0), 0.01, tuple(0.9 for _ in spans)
    )
    return aligner


def test_transcribe_tracks_aligns_by_default_when_the_word_aligner_is_installed(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    """#780: no config change; the installed model turns forced alignment on."""
    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    assert load_defaults()["transcribe"]["forced_alignment"]["enabled"] is None
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=_stub_aligner()),
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary

    assert proj.transcripts[0].word_aligner == "onnx-base"
    assert [(w.start, w.end) for w in proj.transcripts[0].words] == [(0.1, 0.4)]
    assert "1 words re-timed" in summary
    assert "forced alignment unavailable" not in summary
    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["enabled"] is True
    assert timing["forced_alignment"]["requested"] is None
    assert timing["forced_alignment"]["installed"] is True
    assert timing["forced_alignment"]["reason"] == (
        "on by default: word aligner 'onnx-base' is installed"
    )
    assert timing["forced_alignment"]["jobs"][0]["status"] == "aligned"


def test_transcribe_tracks_reports_alignment_unavailable_without_the_word_aligner(
    minimal_project, sample_wav, tmp_workspace
):
    """#780: the default without the model is unavailable, not failed; Whisper's times stay."""
    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch(
            "podcast_mcp.engines.word_align.WordAligner.load",
            side_effect=AssertionError("the aligner must not load when it is not installed"),
        ),
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary

    assert proj.transcripts[0].word_aligner is None
    assert [(w.start, w.end) for w in proj.transcripts[0].words] == [(0.0, 0.5)]
    assert (
        "forced alignment unavailable: word aligner 'onnx-base' is not downloaded "
        "(podcast bootstrap --component word-aligner)"
    ) in summary
    assert "failed" not in summary
    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["enabled"] is False
    assert timing["forced_alignment"]["installed"] is False
    assert timing["forced_alignment"]["blocked"] is False
    assert timing["forced_alignment"]["jobs"] == []


def test_transcribe_tracks_explicit_false_keeps_whisper_times_with_the_model_installed(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    from podcast_mcp.engines import TranscriptionEngine as Engine

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = False
    with (
        patch.object(Engine, "transcribe_file", return_value=_asr_result()),
        patch(
            "podcast_mcp.engines.word_align.WordAligner.load",
            side_effect=AssertionError("explicit false must not load the aligner"),
        ),
    ):
        summary = steps.transcribe_tracks(proj, defaults).summary

    assert proj.transcripts[0].word_aligner is None
    assert "forced alignment off: transcribe.forced_alignment.enabled is false" in summary
    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"] == {
        "enabled": False,
        "model": None,
        "requested": False,
        "installed": True,
        "blocked": False,
        "reason": "off: transcribe.forced_alignment.enabled is false",
        "jobs": [],
    }


def test_transcribe_tracks_explicit_true_without_the_word_aligner_fails_before_asr(
    minimal_project, sample_wav, tmp_workspace
):
    """#780: explicitly on without the model never falls back to Whisper's times silently."""
    import copy

    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.util.model_missing import ModelMissing

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        pytest.raises(ModelMissing) as excinfo,
    ):
        steps.transcribe_tracks(proj, defaults)

    assert "podcast bootstrap --component word-aligner" in str(excinfo.value)
    assert proj.transcripts == []
    assert not (proj.artifacts_dir() / "transcript_timing.json").exists()


def test_transcribe_tracks_explicit_true_with_a_corrupt_snapshot_fails_before_asr(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    """#780: `true` with a present model that cannot load fails the run; the default reports."""
    import copy

    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.models.word_aligner import WordAlignerMissingError

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True
    # The planted snapshot's vocab.json is not JSON, so the real load fails.
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        pytest.raises(WordAlignerMissingError) as excinfo,
    ):
        steps.transcribe_tracks(proj, defaults)
    assert "failed to load" in str(excinfo.value)
    assert "podcast bootstrap --component word-aligner --upgrade" in str(excinfo.value)
    assert proj.transcripts == []

    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert proj.transcripts[0].word_aligner is None
    assert "forced alignment kept Whisper timestamps on 1 track(s)" in summary
    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["enabled"] is True
    assert timing["forced_alignment"]["jobs"][0]["status"] == "failed"
    assert "failed to load" in timing["forced_alignment"]["jobs"][0]["reason"]


def test_transcribe_tracks_retime_words_reports_alignment_failure_as_not_retimed(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    from podcast_mcp.engines import TranscriptionEngine as Engine
    from podcast_mcp.engines.models.word_aligner import word_aligner_model
    from podcast_mcp.services.pipeline.config import transcribe_run_config

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch.object(Engine, "transcribe_file", return_value=_asr_result()):
        _first_pass(proj)

    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    aligner = MagicMock()
    aligner.model = word_aligner_model()
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.side_effect = RuntimeError("decode failed")
    with (
        patch.object(Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")),
        patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner),
    ):
        summary = steps.transcribe_tracks(proj, defaults).summary

    assert "1 track(s) not re-timed (forced alignment failed)" in summary
    assert "re-timed from the ASR cache" not in summary

    timing = json.loads(
        (proj.artifacts_dir() / "transcript_timing.json").read_text(encoding="utf-8")
    )
    assert timing["forced_alignment"]["retime"]["retimed"] == []
    assert timing["forced_alignment"]["retime"]["failed"] == ["Track host"]


def test_transcribe_tracks_retime_words_ignored_for_flag_off_config(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    _first_pass(proj)

    defaults = load_defaults()
    defaults["transcribe"]["retime_words"] = True
    defaults["transcribe"]["forced_alignment"]["enabled"] = False
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        summary = steps.transcribe_tracks(proj, defaults).summary
    eng_cls.assert_not_called()
    assert "0 processed, 1 reused" in summary


def _loop_entry(**fields):
    return {
        "label": "Track vicky",
        "track_id": "vicky",
        "dropped": 221,
        "start": 299.84,
        "end": 299.96,
        "dense_words": 0,
        "looped_segments": 0,
        **fields,
    }


def test_transcribe_tracks_reports_dropped_looped_words(minimal_project, sample_wav, tmp_workspace):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    entry = _loop_entry()
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [_asr_result()]
        eng_cls.return_value.asr_loop_drops = [entry]
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "dropped 221 looped word(s) at 299.84-299.96s on vicky" in summary
    data = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    assert data["asr_loops"] == [entry]


def test_transcribe_tracks_collapses_looped_word_reports_past_three_tracks(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    entries = [_loop_entry(track_id=f"t{i}", dropped=10 * (i + 1)) for i in range(4)]
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [_asr_result()]
        eng_cls.return_value.asr_loop_drops = entries
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "dropped 100 looped word(s) on 4 tracks, first at 299.84-299.96s on t0" in summary


def test_dropped_loops_summary_shows_two_decimals() -> None:
    entry = _loop_entry(dropped=5, start=299.85, end=299.96, track_id="t")
    assert (
        steps._dropped_loops_summary([entry]) == "dropped 5 looped word(s) at 299.85-299.96s on t"
    )
    entries = [_loop_entry(track_id=f"t{i}", dropped=1, start=299.85, end=299.96) for i in range(4)]
    assert steps._dropped_loops_summary(entries) == (
        "dropped 4 looped word(s) on 4 tracks, first at 299.85-299.96s on t0"
    )


def test_dropped_loops_summary_span_matches_the_log(caplog) -> None:
    from podcast_mcp.engines.asr_loops import guard_transcript

    words = [
        TranscriptWord(text="no", start=299.84 + i * 0.0005, end=299.8405 + i * 0.0005)
        for i in range(221)
    ]
    with caplog.at_level(logging.WARNING):
        report = guard_transcript(Transcript(track_id="vicky", words=words))
    assert report is not None
    span = f"{report.start:.2f}-{report.end:.2f}s"
    entry = _loop_entry(dropped=len(report.dropped), start=report.start, end=report.end)
    assert span in caplog.text
    assert f"at {span} on vicky" in steps._dropped_loops_summary([entry])


def test_transcribe_tracks_keeps_dense_words_out_of_the_summary_but_in_the_timing_file(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    entry = _loop_entry(dropped=0, start=None, end=None, dense_words=20)
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [_asr_result()]
        eng_cls.return_value.asr_loop_drops = [entry]
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "looped word" not in summary
    data = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    assert data["asr_loops"] == [entry]


def test_transcribe_tracks_without_looped_words_says_nothing_of_them(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng_cls.return_value.transcribe_all_dialogue.return_value = [_asr_result()]
        eng_cls.return_value.asr_loop_drops = []
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    assert "looped word" not in summary
    data = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    assert data["asr_loops"] == []


def test_transcribe_tracks_preload_passes_planned_job_count_to_word_aligner(
    minimal_project, sample_wav, tmp_workspace, aligner_installed
):
    import copy

    from podcast_mcp.models import MediaAsset, Track, TrackRole, Transcript

    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    guest_wav = tmp_workspace / "raw" / "guest.wav"
    guest_wav.write_bytes(sample_wav.read_bytes())
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav"),
        )
    )
    defaults = copy.deepcopy(load_defaults())
    defaults["transcribe"]["forced_alignment"]["enabled"] = True

    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls:
        eng = eng_cls.return_value
        eng.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=[]),
            Transcript(track_id="guest", words=[]),
        ]
        eng.asr_loop_drops = []
        eng.forced_alignment_jobs = []
        eng.silence_filter_skipped = []
        steps.transcribe_tracks(proj, defaults)

    eng.load_word_aligner.assert_called_once_with(job_count=2)
