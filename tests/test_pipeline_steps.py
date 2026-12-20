from __future__ import annotations

import logging
import math
import wave
from array import array
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.effects.presets import add_effect, apply_preset_to_chain
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import (
    Clip,
    GateFill,
    GateFillSource,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.util.timebase import SourceSec
from source_review_helpers import finite_primary_recording


def _project_with_host(minimal_project, sample_wav, tmp_workspace):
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
        )
    ]
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def test_merge_transcript_step(minimal_project, sample_wav, tmp_workspace):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="Hi", start=0.0, end=0.2)],
        )
    ]
    defaults = load_defaults()
    steps.merge_transcript(proj, defaults)
    assert proj.combined_transcript is not None
    assert not (proj.transcripts_dir() / "combined.json").is_file()


def test_clean_and_compress_steps(minimal_project, sample_wav, tmp_workspace):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.clean_audio(proj, defaults)
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    assert any(e.effect == "highpass" for e in chain.effects)
    steps.compress_tracks(proj, defaults)
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    comp = next(e for e in chain.effects if e.effect == "acompressor")
    assert comp.params["attack_ms"] == defaults["compression"]["attack_ms"]
    assert comp.params["release_ms"] == defaults["compression"]["release_ms"]
    assert comp.params["makeup_db"] == defaults["compression"]["makeup_db"]


def test_fresh_clean_dialogue_keeps_empty_chain(minimal_project, tmp_workspace):
    source = Path(__file__).parent / "fixtures/word_boundary/6241-61943-0003.wav"
    proj = _project_with_host(minimal_project, source, tmp_workspace)
    assert "clean" in steps.clean_audio(proj, load_defaults())
    assert "clean" in steps.compress_tracks(proj, load_defaults())
    assert not proj.processing_chains


@pytest.mark.parametrize("explicit", ["fx", "compression", "gated", "alternate"])
def test_clean_source_does_not_override_explicit_or_ambiguous_setup(
    minimal_project, tmp_workspace, explicit
):
    source = Path(__file__).parent / "fixtures/word_boundary/6241-61943-0003.wav"
    proj = _project_with_host(minimal_project, source, tmp_workspace)
    defaults = load_defaults()
    if explicit == "fx":
        proj.processing_chains = [
            ProcessingChain(
                track_id="host",
                effects=[
                    ProcessingEffect(effect="agate", params={"threshold_db": -44}, bypass=True),
                ],
            )
        ]
    elif explicit == "compression":
        defaults["compression"]["ratio"] = 2
    else:
        proj.clips = [
            Clip(
                id="other",
                track_id="host",
                source_id="other",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        ]
    steps.clean_audio(proj, defaults)
    steps.compress_tracks(proj, defaults)
    effects = proj.processing_chains[0].effects
    assert effects[0].effect == "highpass" and effects[-1].effect == "acompressor"
    if explicit == "fx":
        assert effects[1].effect == "agate" and effects[1].bypass
    if explicit == "compression":
        assert effects[-1].params["ratio"] == 2


@pytest.mark.parametrize("state", ["filled", "empty", "stale", "missing-gated"])
def test_active_source_gate_fill_retains_cleanup(minimal_project, tmp_workspace, state):
    source = Path(__file__).parent / "fixtures/word_boundary/6241-61943-0003.wav"
    proj = _project_with_host(minimal_project, source, tmp_workspace)
    track = proj.tracks[0]
    media = tmp_workspace / "raw" / "host.wav"
    if state == "missing-gated":
        with wave.open(str(media), "rb") as wav:
            params = wav.getparams()
            speech = wav.readframes(8000)
        with wave.open(str(media), "wb") as wav:
            wav.setparams(params)
            wav.writeframes(speech + b"\0" * (2 * (params.nframes - 8000)))
    revision = media.stat()
    path = tmp_workspace / "fill.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * 32000)
    if state == "missing-gated":
        path.unlink()
    track.gate_fill = GateFill(
        source=GateFillSource.ROOM_TONE_BED,
        path="fill.wav",
        media_size=revision.st_size,
        media_mtime_ns=revision.st_mtime_ns - int(state == "stale"),
        holes=0 if state == "empty" else 1,
        filled_sec=0 if state == "empty" else 0.1,
        level_db=-65,
        fade_ms=10,
    )
    before = track.gate_fill
    steps.clean_audio(proj, load_defaults())
    steps.compress_tracks(proj, load_defaults())
    assert bool(proj.processing_chains) == (state in ("filled", "missing-gated"))
    assert track.gate_fill == before


def test_clean_audio_preserves_existing_chain(minimal_project, sample_wav, tmp_workspace):
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(
                    effect="agate",
                    params={"threshold_db": -44, "release_ms": 120},
                )
            ],
        )
    ]
    steps.clean_audio(proj, load_defaults())
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    effects = [e.effect for e in chain.effects]
    assert effects == ["highpass", "agate"]


def test_compress_tracks_rerun_keeps_one_compressor(minimal_project, sample_wav, tmp_workspace):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.clean_audio(proj, defaults)
    steps.compress_tracks(proj, defaults)
    steps.compress_tracks(proj, defaults)
    steps.compress_tracks(proj, defaults)
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    assert [e.effect for e in chain.effects] == ["highpass", "acompressor"]


def test_compress_tracks_rerun_applies_new_params_and_keeps_bypass(
    minimal_project, sample_wav, tmp_workspace
):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.compress_tracks(proj, defaults)
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    comp = next(e for e in chain.effects if e.effect == "acompressor")
    comp.bypass = True

    d = load_defaults()
    d = {**d, "compression": {**d["compression"], "ratio": 5.0}}
    steps.compress_tracks(proj, d)

    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    compressors = [e for e in chain.effects if e.effect == "acompressor"]
    assert len(compressors) == 1
    assert compressors[0].params["ratio"] == 5.0
    assert compressors[0].bypass is True


def test_compress_tracks_heals_stacked_compressors(minimal_project, sample_wav, tmp_workspace):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    proj.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[
                ProcessingEffect(effect="highpass", params={"frequency": 90}),
                ProcessingEffect(effect="acompressor", params={"ratio": 2}),
                ProcessingEffect(effect="acompressor", params={"ratio": 3}),
                ProcessingEffect(effect="agate", params={}),
                ProcessingEffect(effect="acompressor", params={"ratio": 4}),
            ],
        )
    ]
    steps.compress_tracks(proj, load_defaults())
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    assert [e.effect for e in chain.effects] == ["highpass", "acompressor", "agate"]


def test_compress_tracks_overwrites_preset_compressor_and_warns(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    apply_preset_to_chain(proj, "host", "podcast_standard", defaults=load_defaults())
    d = load_defaults()
    d = {**d, "compression": {**d["compression"], "ratio": 5.0}}
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        summary = steps.compress_tracks(proj, d)
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    assert [e.effect for e in chain.effects] == ["highpass", "acompressor", "loudnorm"]
    assert chain.effects[1].params["ratio"] == 5.0
    assert "overwrote params on 1" in summary
    assert "overwriting acompressor params on track host" in caplog.text


def test_compress_tracks_collapses_user_serial_compressors(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    add_effect(proj, "host", "acompressor", {"ratio": 8})
    add_effect(proj, "host", "acompressor", {"ratio": 8})
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        summary = steps.compress_tracks(proj, load_defaults())
    chain = next(c for c in proj.processing_chains if c.track_id == "host")
    compressors = [e for e in chain.effects if e.effect == "acompressor"]
    assert len(compressors) == 1
    assert compressors[0].params["ratio"] == load_defaults()["compression"]["ratio"]
    assert "removed 1 extra" in summary
    assert "removed 1 extra acompressor(s) on track host" in caplog.text


def test_compress_tracks_rerun_same_params_is_quiet(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project_with_host(minimal_project, sample_wav, tmp_workspace)
    defaults = load_defaults()
    steps.compress_tracks(proj, defaults)
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.pipeline.steps"):
        summary = steps.compress_tracks(proj, defaults)
    assert summary == "compressor on 1 dialogue tracks"
    assert "compress_tracks:" not in caplog.text


@pytest.mark.parametrize("placed", [True, False, "primary"])
def test_analyze_and_tighten_steps(minimal_project, placed, tmp_path):
    proj = load_project(minimal_project)
    proj.tracks = [Track(id="host", label="Host")]
    if placed is not False:
        finite_primary_recording(proj, 2.2)
        samples = array("h", [1]) * 35_200
        for start, end in ((1_760, 2_400), (31_840, 35_040)):
            for frame in range(start, end):
                samples[frame] = int(6000 * math.sin(2 * math.pi * 440 * (frame - start) / 16_000))
        for boundary in (1_600, 3_200, 23_200):
            samples[boundary - 16 : boundary + 16] = array("h", [0]) * 32
        with wave.open(str(proj.workspace_path() / "raw" / "host.wav"), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16_000)
            handle.writeframes(samples.tobytes())
    if placed is True:
        proj.clips = [
            Clip(
                id="host-main",
                track_id="host",
                source_start=0.0,
                source_end=2.2,
                timeline_start=0.0,
            )
        ]
        proj.timeline.duration_sec = 2.2
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.1, end=0.2),
                TranscriptWord(text="hi", start=2.0, end=2.2),
            ],
        )
    ]
    defaults = load_defaults()
    defaults["tighten"]["breath_handling"]["enabled"] = False
    defaults.setdefault("tighten", {})["enabled"] = True
    before = proj.model_dump(mode="json")
    steps.analyze_fillers_pauses(proj, defaults)
    if placed is False:
        assert proj.model_dump(mode="json") == before
        assert steps.tighten_from_transcript(proj, defaults) == "0 tighten cuts applied"
        assert proj.model_dump(mode="json") == before
        return
    assert [e.reason for e in proj.edit_decisions] == ["filler:um", "pause:1.80s:solo"]
    assert all(not e.review_required for e in proj.edit_decisions)
    offered = {e.id: (e.start, e.end) for e in proj.edit_decisions}
    before_audio = tmp_path / "before.wav"
    render_track_from_timeline(proj, proj.tracks[0], before_audio, defaults)
    summary = steps.tighten_from_transcript(proj, defaults)
    assert summary == "2 tighten cuts applied"
    assert proj.edit_decisions == []
    assert proj.timeline.duration_sec == pytest.approx(0.879, abs=2e-4)
    assert sorted((c.source_start, c.source_end, c.timeline_start) for c in proj.clips) == [
        pytest.approx((0, 0.1, 0)),
        pytest.approx((1.421, 2.2, 0.1), abs=2e-4),
    ]
    assert [record.reason for record in proj.editorial.edit_log] == [
        "pause:1.80s:solo",
        "filler:um",
    ]
    assert {
        record.decision_ids[0]: (record.source_start, record.source_end)
        for record in proj.editorial.edit_log
    } == offered
    assert [record.params.get("replace_gap_sec") for record in proj.editorial.edit_log] == [
        None,
        None,
    ]
    assert all(record.params["pad_samples"] == [] for record in proj.editorial.edit_log)
    assert [(w.text, w.start, w.end) for w in proj.transcripts[0].words] == [("hi", 2.0, 2.2)]
    assert [
        (entry.ordinal, entry.word.text, entry.word.start, entry.word.end)
        for entry in proj.transcripts[0].archived_words
    ] == [(0, "um", 0.1, 0.2)]
    timeline = SessionTimeline(proj)
    kept_from = max(clip.source_start for clip in proj.clips)
    quiet = timeline.exact_source_span("host", SourceSec(kept_from), SourceSec(2.0))
    assert quiet == pytest.approx((0.1, 0.679), abs=2e-4)
    assert quiet[1] - quiet[0] >= defaults["tighten"]["min_retained_solo_pause_sec"]
    onset, end = timeline.exact_source_span("host", SourceSec(1.99), SourceSec(2.2))
    assert onset - quiet[0] == pytest.approx(0.569, abs=2e-4)
    after_audio = tmp_path / "after.wav"
    render_track_from_timeline(proj, proj.tracks[0], after_audio, defaults)
    with wave.open(str(before_audio)) as original, wave.open(str(after_audio)) as rendered:
        assert original.getframerate() == rendered.getframerate() == 16_000
        rendered.setpos(round(quiet[0] * 16_000))
        quiet_pcm = array("h", rendered.readframes(round((onset - quiet[0]) * 16_000)))
        assert len(quiet_pcm) == pytest.approx(9104, abs=3)
        assert max(abs(sample) for sample in quiet_pcm) <= 1
        original.setpos(round(1.99 * 16_000))
        rendered.setpos(round(onset * 16_000))
        assert rendered.readframes(round((end - onset) * 16_000)) == original.readframes(3360)
    applied = proj.model_dump(mode="json")
    assert steps.tighten_from_transcript(proj, defaults) == "0 tighten cuts applied"
    assert proj.model_dump(mode="json") == applied


def test_tighten_steps_skip_when_disabled(minimal_project):
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.1, end=0.2),
                TranscriptWord(text="hi", start=2.0, end=2.2),
            ],
        )
    ]
    defaults = load_defaults()
    defaults.setdefault("tighten", {})["enabled"] = False
    assert steps.analyze_fillers_pauses(proj, defaults) == "skipped (tighten.enabled=false)"
    assert steps.tighten_from_transcript(proj, defaults) == "skipped (tighten.enabled=false)"
    assert proj.edit_decisions == []


def test_tighten_steps_skip_when_enabled_key_missing(minimal_project):
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="um", start=0.1, end=0.2),
                TranscriptWord(text="hi", start=2.0, end=2.2),
            ],
        )
    ]
    defaults = load_defaults()
    defaults.setdefault("tighten", {}).pop("enabled", None)
    assert steps.analyze_fillers_pauses(proj, defaults) == "skipped (tighten.enabled=false)"
    assert steps.tighten_from_transcript(proj, defaults) == "skipped (tighten.enabled=false)"
    assert proj.edit_decisions == []


def test_analyze_fillers_summary_counts_discourse_skips(minimal_project):
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.2, confidence=0.95),
                TranscriptWord(text="like", start=0.25, end=0.4, confidence=0.95),
                TranscriptWord(text="said", start=0.45, end=0.7, confidence=0.95),
                TranscriptWord(text="like", start=1.0, end=1.2, confidence=0.95),
                TranscriptWord(text="world", start=1.3, end=1.5, confidence=0.95),
            ],
        )
    ]
    defaults = load_defaults()
    defaults.setdefault("tighten", {})["enabled"] = True
    defaults["tighten"]["max_pause_sec"] = 99.0
    summary = steps.analyze_fillers_pauses(proj, defaults)
    assert "2 discourse kept" in (summary or "")
    assert not any((e.reason or "").startswith("filler:like") for e in proj.edit_decisions)


def test_analyze_prosody_step_skips_when_disabled(minimal_project):
    proj = load_project(minimal_project)
    defaults = load_defaults()
    defaults.setdefault("prosody", {})["enabled"] = False
    assert steps.analyze_prosody(proj, defaults) == "skipped (prosody.enabled=false)"


def test_analyze_prosody_step_summarizes_no_dialogue_tracks(minimal_project):
    proj = load_project(minimal_project)
    defaults = load_defaults()
    defaults.setdefault("prosody", {})["enabled"] = True
    summary = steps.analyze_prosody(proj, defaults)
    assert summary is not None
    assert "0 computed" in summary
    assert "0 reused" in summary


def test_analyze_prosody_step_noop_when_unavailable(minimal_project, monkeypatch):
    from podcast_mcp.edits import prosody_profile as prosody_profile_mod

    monkeypatch.setattr(prosody_profile_mod, "parselmouth_version", lambda: None)
    proj = load_project(minimal_project)
    defaults = load_defaults()
    defaults.setdefault("prosody", {})["enabled"] = True
    summary = steps.analyze_prosody(proj, defaults)
    assert summary is not None
    assert "not installed" in summary


def test_analyze_fillers_step_honours_config_intensity(minimal_project):
    def hits(intensity: str) -> list[str]:
        proj = load_project(minimal_project)
        finite_primary_recording(proj, 2.2)
        proj.transcripts = [
            Transcript(
                track_id="host",
                words=[
                    TranscriptWord(text="hello", start=0.0, end=0.3, confidence=0.95),
                    TranscriptWord(text="world", start=1.8, end=2.1, confidence=0.95),
                ],
            )
        ]
        defaults = load_defaults()
        defaults["tighten"]["breath_handling"]["enabled"] = False
        defaults["tighten"]["enabled"] = True
        defaults["tighten"]["intensity"] = intensity
        steps.analyze_fillers_pauses(proj, defaults)
        return [e.reason or "" for e in proj.edit_decisions]

    assert any(r.startswith("pause:") for r in hits("medium"))
    assert not any(r.startswith("pause:") for r in hits("light"))


def test_analyze_step_summary_names_the_english_only_probe_skip(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from podcast_mcp.edits.tighten.propose import format_tighten_propose_summary

    counts = {"word_probe:language_unsupported": 1}
    proposed = SimpleNamespace(summary=lambda: format_tighten_propose_summary([], counts))
    monkeypatch.setattr(steps, "propose_tighten_edits", lambda *a, **k: proposed)
    monkeypatch.setattr(steps, "_record_level_profiles", lambda project: None)
    monkeypatch.setattr(steps, "bind_pending_pad_picks", lambda project, defaults: None)
    monkeypatch.setattr(
        "podcast_mcp.edits.transcript_refine_status.REFINE_GATE.assert_clear",
        lambda *a, **k: None,
    )
    defaults = load_defaults()
    defaults["tighten"]["enabled"] = True

    out = steps.analyze_fillers_pauses(SimpleNamespace(), defaults)

    assert "word_probe:" not in out
    assert "word probe skipped on 1 track(s): the model reads English only" in out
