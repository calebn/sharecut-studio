from __future__ import annotations

import os
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim
from podcast_mcp.edits.timeline_ops import PasteRejectedError, copy_segment, paste_segment
from podcast_mcp.engines.bleed_restore import (
    RestoreSupport,
    active_restore_regions,
    restore_gains_for_frames,
    restored_pcm,
)
from podcast_mcp.engines.clips_ops import (
    RangeEdgeFade,
    extract_clips_in_timeline_range,
    roll_clip_join,
    split_clip_at,
)
from podcast_mcp.engines.debleed_pipeline import debleed_payload
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import (
    Clip,
    DebleedSpan,
    EditMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackDebleed,
)
from podcast_mcp.project.history.manager import apply_snapshot_to_project, snapshot_from_project
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.hashing import sha256_file

RATE = 48000


def _pcm(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as source:
        return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").reshape(
            -1, source.getnchannels()
        )


def _project(tmp_path: Path) -> EpisodeProject:
    source = tmp_path / "source.wav"
    t = np.arange(RATE) / RATE
    samples = np.column_stack(
        (7000 * np.sin(2 * np.pi * 311 * t), 4500 * np.cos(2 * np.pi * 439 * t))
    ).astype("<i2")
    with wave.open(str(source), "wb") as target:
        target.setnchannels(2)
        target.setsampwidth(2)
        target.setframerate(RATE)
        target.writeframes(samples.tobytes())
    debleed = tmp_path / "artifacts" / "debleed" / "host.wav"
    debleed.parent.mkdir(parents=True, exist_ok=True)
    attenuated = samples.copy()
    attenuated[int(0.1 * RATE) : int(0.9 * RATE)] = (
        attenuated[int(0.1 * RATE) : int(0.9 * RATE)] * 0.1
    ).astype("<i2")
    with wave.open(str(debleed), "wb") as target:
        target.setnchannels(2)
        target.setsampwidth(2)
        target.setframerate(RATE)
        target.writeframes(attenuated.tobytes())
    project = EpisodeProject.create("restore", str(tmp_path))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            media=MediaAsset(path="source.wav", duration_sec=1),
            debleed=TrackDebleed(
                path="artifacts/debleed/host.wav",
                source_sha256=sha256_file(source),
                config_hash="0" * 16,
                regime="same_room",
                spans=[DebleedSpan(start_s=0.1, end_s=0.9, depth_db=20.0)],
                reduction_db=20.0,
            ),
        )
    )
    project.clips = [
        Clip(id=name, track_id="host", source_start=0, source_end=1, timeline_start=0)
        for name in ("selected", "other")
    ]
    return project


def _restore(clip: Clip, path: Path, regions: list[tuple[float, float]]) -> Clip:
    return Clip.model_validate(
        {
            **clip.model_dump(),
            "bleed_restore": {
                "source_sha256": sha256_file(path),
                "regions": [{"start_s": s, "end_s": e} for s, e in regions],
            },
        }
    )


def _render(project: EpisodeProject, out: Path) -> np.ndarray:
    render_track_from_timeline(project, project.tracks[0], out, load_defaults())
    return _pcm(out)


def test_restore_roundtrip_canonical_intervals_and_independent_lifecycle(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.clips[0] = _restore(project.clips[0], tmp_path / "source.wav", [(0.4, 0.7), (0.2, 0.4)])
    restored = EpisodeProject.model_validate_json(project.model_dump_json()).clips[0]
    assert restored.model_dump()["bleed_restore"]["regions"] == [{"start_s": 0.2, "end_s": 0.7}]
    left, right = split_clip_at(restored, 0.5, defaults=load_defaults())
    assert (
        left.bleed_restore.regions == right.bleed_restore.regions == restored.bleed_restore.regions
    )
    assert left.bleed_restore is not right.bleed_restore
    extracted = extract_clips_in_timeline_range(
        [restored], 0.3, 0.6, edge_fade=RangeEdgeFade.keep_clip_fades()
    )[0]
    assert extracted.bleed_restore == restored.bleed_restore
    assert extracted.bleed_restore is not restored.bleed_restore
    clipboard = copy_segment(project, 0.3, 0.6, ["host"])
    paste_segment(
        project,
        1,
        clipboard["duration"],
        clipboard["extracts"],
        mode=EditMode.GAP,
        defaults=load_defaults(),
    )
    pasted = next(c for c in project.clips if c.timeline_start == 1 and c.bleed_restore)
    assert pasted.bleed_restore == restored.bleed_restore
    assert pasted.bleed_restore is not project.clips[0].bleed_restore


def test_restoration_changes_render_identity_without_changing_debleed_payload(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    acoustic = debleed_payload(project, project.tracks[0])
    render_hash = track_render_hash(project, "host", defaults=load_defaults())
    project.clips[0] = _restore(project.clips[0], tmp_path / "source.wav", [(0.2, 0.6)])
    assert track_render_hash(project, "host", defaults=load_defaults()) != render_hash
    assert debleed_payload(project, project.tracks[0]) == acoustic


@pytest.mark.parametrize("case", ["disabled", "empty", "outside", "changed_bytes"])
def test_inactive_restore_keeps_debleed_pcm_exact(tmp_path: Path, case: str) -> None:
    project = _project(tmp_path)
    project.clips = [project.clips[0]]
    if case == "disabled":
        project.tracks[0].debleed_disabled = True
    baseline = _render(project, tmp_path / "baseline.wav")
    regions = [] if case == "empty" else [(0.91, 0.99)] if case == "outside" else [(0.2, 0.6)]
    project.clips[0] = _restore(project.clips[0], tmp_path / "source.wav", regions)
    if case == "changed_bytes":
        with (tmp_path / "source.wav").open("ab") as source:
            source.write(b"changed recording bytes")
        # Re-render baseline after source change when debleed hash no longer matches source
        baseline = _render(
            project.model_copy(
                deep=True,
                update={"clips": [project.clips[0].model_copy(update={"bleed_restore": None})]},
            ),
            tmp_path / "baseline_after.wav",
        )
    restored = _render(project, tmp_path / "restored.wav")
    np.testing.assert_array_equal(restored, baseline)


def test_active_restore_blends_raw_audio_inside_selected_span(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.clips = [project.clips[0]]
    baseline = _render(project, tmp_path / "baseline.wav")
    project.clips[0] = _restore(project.clips[0], tmp_path / "source.wav", [(0.3, 0.6)])
    restored = _render(project, tmp_path / "restored.wav")
    # Inside [0.35, 0.55] restored audio is much louder than the attenuated debleed track.
    inner = slice(int(0.35 * RATE), int(0.55 * RATE))
    assert np.abs(restored[inner]).mean() > np.abs(baseline[inner]).mean() * 4.0
    # Outside the restore span, debleed attenuation stays intact.
    outer = slice(int(0.70 * RATE), int(0.85 * RATE))
    np.testing.assert_allclose(restored[outer], baseline[outer], atol=2)


def test_restore_pcm_widens_subtraction_saturates_and_preserves_zero_corrections() -> None:
    baseline = np.array([[30000, -30000], [123, -456], [32767, -32768]], dtype="<i2")
    whole = np.array([[32767, -32768], [123, -456], [32767, -32768]], dtype="<i2")
    without = np.array([[-32768, 32767], [-32768, 32767], [-32768, 32767]], dtype="<i2")
    actual = restored_pcm(
        baseline.tobytes(),
        whole.tobytes(),
        without.tobytes(),
        channels=2,
        gate_gains=np.array([0, 0, 1], dtype=np.float32),
        restore_gains=np.array([1, 0, 1]),
    )
    expected = np.array([[32767, -32768], [123, -456], [32767, -32768]], dtype="<i2")
    assert actual == expected.tobytes()


def test_narrow_restore_ramp_uses_saved_bounds_and_caps_each_edge() -> None:
    support = (
        RestoreSupport(
            saved_first_frame=100,
            saved_last_frame=108,
            active_first_frame=100,
            active_last_frame=108,
            source_first_frame=0,
            source_rate=1000,
            placement_frame=0,
            placement_rate=1000,
        ),
    )
    gains = restore_gains_for_frames(support, 100, 8, 1000, fade_sec=0.02)
    np.testing.assert_array_equal(gains, [0, 0.25, 0.5, 0.75, 0.75, 0.5, 0.25, 0])
    np.testing.assert_array_equal(
        restore_gains_for_frames(support, 103, 3, 1000, fade_sec=0.02), gains[3:6]
    )


def test_roll_does_not_transfer_restore_and_trim_retains_hidden_choices(tmp_path: Path) -> None:
    project = _project(tmp_path)
    left, right = split_clip_at(
        _restore(project.clips[0], tmp_path / "source.wav", [(0.2, 0.8)]),
        0.5,
        defaults=load_defaults(),
    )
    right.bleed_restore = None
    project.clips = [left, right]
    roll_clip_join(project, left.id, right.id, -0.1)
    assert left.bleed_restore is not None
    assert right.bleed_restore is None
    project.clips = [left]
    apply_trim_geometry(
        project, plan_trim(project, left.id, "out", 0.15, EditMode.GAP), defaults=load_defaults()
    )
    assert project.clips[0].source_end == 0.15
    assert project.clips[0].bleed_restore.regions[0].end_s == 0.8
    apply_trim_geometry(
        project, plan_trim(project, left.id, "out", 0.9, EditMode.GAP), defaults=load_defaults()
    )
    assert project.clips[0].source_end == 0.9
    assert project.clips[0].bleed_restore.regions[0].end_s == 0.8


def test_history_snapshot_roundtrip_restores_clip_choice(tmp_path: Path) -> None:
    project = _project(tmp_path)
    before = snapshot_from_project(project)
    project.clips[0] = _restore(project.clips[0], tmp_path / "source.wav", [(0.2, 0.6)])
    after = snapshot_from_project(project)
    apply_snapshot_to_project(project, before)
    assert project.clips[0].bleed_restore is None
    apply_snapshot_to_project(project, after)
    assert project.clips[0].bleed_restore.source_sha256 == sha256_file(tmp_path / "source.wav")
    assert project.clips[0].bleed_restore.regions[0].start_s == 0.2


@pytest.mark.parametrize(
    "restore",
    [
        {"source_sha256": "invalid", "regions": []},
        {"source_sha256": "a" * 64, "regions": [{"start_s": -0.1, "end_s": 0.2}]},
        {"source_sha256": "a" * 64, "regions": [{"start_s": 0.2, "end_s": 0.2}]},
        {"source_sha256": "a" * 64, "regions": [{"start_s": 0.2, "end_s": float("inf")}]},
    ],
)
def test_clip_boundary_rejects_invalid_restore(restore: dict) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Clip.model_validate(
            {
                "id": "clip",
                "track_id": "host",
                "source_start": 0,
                "source_end": 1,
                "timeline_start": 0,
                "bleed_restore": restore,
            }
        )


def test_invalid_restore_clipboard_refuses_without_mutating_project(tmp_path: Path) -> None:
    project = _project(tmp_path)
    clipboard = copy_segment(project, 0.3, 0.6, ["host"])
    clipboard["extracts"][0]["bleed_restore"] = {"source_sha256": "invalid", "regions": []}
    before = project.model_dump_json()
    with pytest.raises(PasteRejectedError):
        paste_segment(
            project,
            1,
            clipboard["duration"],
            clipboard["extracts"],
            mode=EditMode.GAP,
            defaults=load_defaults(),
        )
    assert project.model_dump_json() == before


def test_content_memo_observes_atomic_replacement_with_same_size_and_mtime(tmp_path: Path) -> None:
    project = _project(tmp_path)
    source = tmp_path / "source.wav"
    clip = _restore(project.clips[0], source, [(0.2, 0.6)])
    previous = source.stat()
    replacement = tmp_path / "replacement.wav"
    replacement.write_bytes(source.read_bytes()[:-2] + b"\x00\x00")
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    with batch_scope():
        assert active_restore_regions(clip, source)
        replacement.replace(source)
        assert sha256_file(source) != clip.bleed_restore.source_sha256
        assert active_restore_regions(clip, source) == ()
