from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import podcast_mcp.pipeline.runner as runner_mod
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import write_stem_hash
from podcast_mcp.engines.reconciliation_state import (
    mark_reconciliation_fresh,
    reconciliation_status,
)
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import PipelineRunner, steps

STEM_STEPS = ["render_dialogue_stems", "assemble_timeline"]
NOOP_TEXT = "0 rendered, 1 cached (1 total)"


def _dialogue_project(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, *, with_clip: bool = True
):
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
    proj.clips = (
        [
            Clip(
                id="c1",
                track_id="host",
                source_start=0.0,
                source_end=2.0,
                timeline_start=0.0,
            )
        ]
        if with_clip
        else []
    )
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def _stale(proj) -> bool:
    return reconciliation_status(proj, defaults=load_defaults())["stale"]


@pytest.mark.parametrize("step", STEM_STEPS)
def test_real_step_all_cached_keeps_reconciliation_fresh(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, step
):
    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)

    mark_reconciliation_fresh(proj, defaults=load_defaults())
    run = PipelineRunner(defaults=load_defaults()).run(proj, only_step=step)
    assert run.steps[-1].message.startswith("1 rendered,")
    assert proj.reconciliation_stale is True

    mark_reconciliation_fresh(proj, defaults=load_defaults())
    run = PipelineRunner(defaults=load_defaults()).run(proj, only_step=step)
    assert run.steps[-1].message == NOOP_TEXT
    assert proj.reconciliation_stale is False
    assert _stale(proj) is False


@pytest.mark.parametrize("step", STEM_STEPS)
def test_fake_fresh_stems_keep_reconciliation_fresh(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, step
):
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace, with_clip=True)
    out_dir = proj.artifacts_dir() / "tracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "host.wav").write_bytes(sample_wav.read_bytes())
    write_stem_hash(proj, "host", defaults=load_defaults())
    monkeypatch.setattr(steps, "ffmpeg", MagicMock())
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)

    mark_reconciliation_fresh(proj, defaults=load_defaults())
    run = PipelineRunner(defaults=load_defaults()).run(proj, only_step=step)

    assert run.steps[-1].message == NOOP_TEXT
    assert proj.reconciliation_stale is False
    assert _stale(proj) is False


@pytest.mark.parametrize("summary", ["stub", None, ""])
def test_unrecognised_stem_summary_still_marks_stale(minimal_project, monkeypatch, summary):
    monkeypatch.setitem(runner_mod._STEP_MAP, "render_dialogue_stems", lambda _p, _d: summary)
    proj = load_project(minimal_project)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    PipelineRunner(defaults=load_defaults()).run(proj, only_step="render_dialogue_stems")
    assert _stale(proj) is True


def test_noop_text_from_other_audio_step_still_marks_stale(minimal_project, monkeypatch):
    monkeypatch.setitem(
        runner_mod._STEP_MAP, "balance_tracks", lambda _p, _d: "0 rendered, 0 cached (0 total)"
    )
    proj = load_project(minimal_project)
    mark_reconciliation_fresh(proj, defaults=load_defaults())
    PipelineRunner(defaults=load_defaults()).run(proj, only_step="balance_tracks")
    assert _stale(proj) is True


@pytest.mark.parametrize(
    ("step", "summary", "expected"),
    [
        ("assemble_timeline", steps._stem_render_summary(0, 3, 3), True),
        ("render_dialogue_stems", steps._stem_render_summary(0, 0, 0), True),
        ("assemble_timeline", steps._stem_render_summary(1, 2, 3), False),
        ("assemble_timeline", steps._stem_render_summary(10, 0, 10), False),
        ("assemble_timeline", "0 rendered; 3 cached", False),
        ("assemble_timeline", None, False),
        ("assemble_timeline", "", False),
        ("balance_tracks", steps._stem_render_summary(0, 3, 3), False),
    ],
)
def test_stem_render_was_noop_truth_table(step, summary, expected):
    assert steps.stem_render_was_noop(step, summary) is expected


@pytest.mark.parametrize("pan_changed", [True, False])
def test_cached_stems_with_moved_fingerprint_mark_stale(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, pan_changed
):
    """A pan envelope is in the audio fingerprint but not the stem hash."""
    proj = _dialogue_project(minimal_project, sample_wav, tmp_workspace)
    out_dir = proj.artifacts_dir() / "tracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.automation_envelopes = [
        AutomationEnvelope(
            track_id="host",
            parameter="pan",
            points=[AutomationPoint(id="p1", time=0.0, value=0.0)],
        )
    ]
    write_stem_hash(proj, "host", defaults=load_defaults())
    monkeypatch.setattr(steps, "ffmpeg", MagicMock())
    monkeypatch.setattr(steps, "schedule_stem_waveforms", lambda *_a, **_k: None)

    mark_reconciliation_fresh(proj, defaults=load_defaults())
    if pan_changed:
        proj.automation_envelopes[0].points[0].value = 0.5
    run = PipelineRunner(defaults=load_defaults()).run(proj, only_step="assemble_timeline")

    assert run.steps[-1].message == NOOP_TEXT
    assert proj.reconciliation_stale is pan_changed
    assert _stale(proj) is pan_changed
