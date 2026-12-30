from __future__ import annotations

import pytest

from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    EditMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    TimelineService,
    TranscriptService,
)


def _ws_with_audio(tmp_path, sample_wav) -> ProjectWorkspace:
    ws_dir = tmp_path / "ep"
    raw = ws_dir / "raw"
    raw.mkdir(parents=True)
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    p = EpisodeProject.create("tl_svc", str(ws_dir))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="full",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=0.0,
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hi", start=0.0, end=0.5, confidence=0.5)],
        )
    ]
    p.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=0.5,
                text="hi",
            )
        ]
    )
    from podcast_mcp.models import save_project

    save_project(p, ws_dir / "episode.sharecut")
    return ProjectWorkspace.open(ws_dir / "episode.sharecut")


def test_edit_service_timeline_and_transcript(tmp_path, sample_wav) -> None:
    ws = _ws_with_audio(tmp_path, sample_wav)
    svc = EditService(ws)

    # List before timeline ops - later remaps may drop words depending on cut opts.
    low = TranscriptService(svc.ws).low_confidence_words(0.8)
    assert low

    r = svc.cut_range(0.5, 1.0, mode=EditMode.RIPPLE)
    assert r.operation == "ripple_delete"

    TimelineService(svc.ws).insert_gap(1.0, 0.5)
    faded = TimelineService(svc.ws).fade_joins(dry_run=True)
    assert faded.operation == "fade_joins"
    applied = TimelineService(svc.ws).fade_joins(fade_ms=10)
    assert applied.operation == "fade_joins"
    cross = TimelineService(svc.ws).crossfade_joins(fade_ms=25)
    assert cross.operation == "crossfade_joins"
    clips = TimelineService(svc.ws).list_clips(track_id="host")
    clip_id = clips.tracks["host"][0]["id"]
    joined = TimelineService(svc.ws).set_join_mode(clip_id, "fade")
    assert joined.operation == "set_clip_join_mode"
    TimelineService(svc.ws).add_chapter(0.0, "Intro")
    assert TimelineService(svc.ws).list_chapters()
    assert TimelineService(svc.ws).remove_chapter("Intro").removed is True
    assert TimelineService(svc.ws).list_chapters() == []
    if ws.project.transcripts and ws.project.transcripts[0].words:
        TranscriptService(svc.ws).correct_word("host", 0, "hello")
    AnalysisService(svc.ws).add_effect(speaker="Host", effect="agate")
    fx = AnalysisService(svc.ws).list_effects(speaker="Host")
    assert fx.model_dump()["effects"]
    AnalysisService(svc.ws).remove_effect(speaker="Host", effect="agate")


def test_held_cut_preserves_workspace_stamp_while_external_or_non_restored_failure_invalidates(
    tmp_path, sample_wav, monkeypatch
) -> None:
    from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
    from podcast_mcp.models import EditMode, save_project
    from podcast_mcp.project.store import ProjectStore
    from podcast_mcp.util.fingerprint import file_stamp

    ws_dir = tmp_path / "ep_held"
    raw = ws_dir / "raw"
    raw.mkdir(parents=True)
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    (raw / "guest.wav").write_bytes(sample_wav.read_bytes())
    p = EpisodeProject.create("held_stamp", str(ws_dir))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=2.0),
        ),
    ]
    p.timeline.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(id="g1", track_id="guest", source_start=0.0, source_end=2.0, timeline_start=0.0),
    ]
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="um", start=0.5, end=0.9)]),
        Transcript(track_id="guest", words=[TranscriptWord(text="important", start=0.5, end=0.9)]),
    ]
    REFINE_GATE.mark_waived(p, reason="test")
    project_path = save_project(p, ws_dir / "episode.sharecut")
    ws = ProjectWorkspace.open(project_path)
    svc = EditService(ws)

    load_calls = 0
    real_load = ProjectStore.load

    def counted_load(self: ProjectStore) -> EpisodeProject:
        nonlocal load_calls
        load_calls += 1
        return real_load(self)

    monkeypatch.setattr(ProjectStore, "load", counted_load)

    sig_before = ws.loaded_file_revision
    assert sig_before is not None
    # PROGRAMMATIC ripple without guest in track_ids hits UnconfirmedCutSpeech -> held, RESTORED.
    held = svc.cut_range(
        0.4, 1.0, mode=EditMode.RIPPLE, track_ids=["host"], use_inaudible_opt=False
    )
    assert held.needs_confirmation is not None
    assert ws.loaded_file_revision == sig_before
    assert load_calls == 0

    # Subsequent cut_range sees preserved stamp and performs ZERO ProjectStore.load disk reloads.
    held2 = svc.cut_range(
        0.4, 1.0, mode=EditMode.RIPPLE, track_ids=["host"], use_inaudible_opt=False
    )
    assert held2.needs_confirmation is not None
    assert load_calls == 0

    # Simulated external modification during a failed mutate invalidates the stamp and reloads.
    def external_touch_then_fail(proj: EpisodeProject) -> None:
        other_copy = real_load(ProjectStore(project_path))
        other_copy.meta.name = "external-edit"
        save_project(other_copy, project_path)
        raise RuntimeError("boom after external write")

    with pytest.raises(RuntimeError, match="boom after external write"):
        ws.mutate("before ext", "after ext", external_touch_then_fail)
    assert ws.loaded_file_revision is None
    with ws.transaction():
        assert load_calls == 1
        assert ws.project.meta.name == "external-edit"
        assert ws.loaded_file_stamp == file_stamp(project_path)

    # Non-RESTORED failure (e.g. exception before rolled_back_on_failure) invalidates the stamp.
    with monkeypatch.context() as mp:
        mp.setattr(
            "podcast_mcp.services.app.workspace.run_mutation",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("pre-rollback boom")),
        )
        with pytest.raises(RuntimeError, match="pre-rollback boom"):
            ws.mutate("before fail", "after fail", lambda proj: None)
    assert ws.loaded_file_revision is None
