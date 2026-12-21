from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from actors import HOST_PERSON
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audition_waveform import _bleed_muted_spans
from podcast_mcp.edits.clip_auto_reduction import (
    ClipAutoReductionBaseline,
    ClipAutoReductionChangedError,
)
from podcast_mcp.edits.split_restorer import _pair_exact
from podcast_mcp.edits.timeline_ops import (
    PasteRejectedError,
    copy_segment,
    list_clips,
    paste_segment,
    split_clip,
)
from podcast_mcp.engines import debleed_pipeline
from podcast_mcp.engines.bleed_restore import active_restore_regions
from podcast_mcp.engines.clips_ops import RangeEdgeFade, extract_clips_in_timeline_range
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import stem_is_fresh, track_render_hash
from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint
from podcast_mcp.engines.render_invalidations import reason_for_operation
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.source_proxy_audio import (
    SourceProxyInputs,
    render_source_proxy_inputs,
)
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.edit_inverses import DebleedSpan, SplitClipPair, TrackDebleed
from podcast_mcp.models.editorial import EditMode
from podcast_mcp.models.timeline import ClipBleedRestore, SourceSpan
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import bleed_diagnose, bleed_inspection
from podcast_mcp.services.media import proxy_variants
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file

DEFAULTS = load_defaults()


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _clip(cid="a", start=0.0, end=1.0, at=0.0, **extra) -> Clip:
    return Clip(
        id=cid, track_id="host", source_start=start, source_end=end, timeline_start=at, **extra
    )


def _seed(minimal_project: Path, *clips: Clip) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(minimal_project)
    if not ws.project.tracks:
        ws.project.timeline.tracks = [
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
            )
        ]
    ws.project.timeline.clips = list(clips) or [_clip("a"), _clip("b", 1.0, 2.0, 1.0)]
    ws.save()
    return ProjectWorkspace.open(minimal_project)


def _flags(minimal_project: Path) -> list[bool]:
    return [c.auto_reduction for c in load_project(minimal_project).clips]


def _write_constant_wav(path: Path, value: float, *, rate: int = 16000, sec: float = 2.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.full(round(rate * sec), round(value * 32767.0), dtype="<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def test_clip_defaults_and_omits_true_when_serialized(minimal_project: Path) -> None:
    ws = _seed(minimal_project)
    raw = json.loads(minimal_project.read_text(encoding="utf-8"))
    assert all("auto_reduction" not in c for c in raw["timeline"]["clips"])
    assert _flags(minimal_project) == [True, True]

    ws.project.clips[0].auto_reduction = False
    ws.save()
    raw_after = json.loads(minimal_project.read_text(encoding="utf-8"))
    assert raw_after["timeline"]["clips"][0]["auto_reduction"] is False
    assert "auto_reduction" not in raw_after["timeline"]["clips"][1]
    assert _flags(minimal_project) == [False, True]


def test_hash_and_invalidation_track_clip_auto_reduction(minimal_project: Path) -> None:
    ws = _seed(minimal_project)
    project = ws.project
    base_hash = track_render_hash(project, "host", defaults=DEFAULTS)
    base_fp = audio_state_fingerprint(project, defaults=DEFAULTS)

    project.clips[0].auto_reduction = False
    assert track_render_hash(project, "host", defaults=DEFAULTS) != base_hash
    assert audio_state_fingerprint(project, defaults=DEFAULTS) != base_fp

    project.clips[0].auto_reduction = True
    assert track_render_hash(project, "host", defaults=DEFAULTS) == base_hash
    assert audio_state_fingerprint(project, defaults=DEFAULTS) == base_fp
    assert reason_for_operation("set_clip_auto_reduction") == "clip"


def test_service_and_stale_baseline_and_undo(minimal_project: Path) -> None:
    from podcast_mcp.services.document import HistoryService, TimelineService

    ws = _seed(minimal_project)
    stale_ws = ProjectWorkspace.open(minimal_project)
    result = TimelineService(ws).set_clip_auto_reduction(
        "a", False, expected=ClipAutoReductionBaseline(True)
    )
    assert result["operation"] == "set_clip_auto_reduction"
    assert _flags(minimal_project) == [False, True]

    before = minimal_project.read_bytes()
    with pytest.raises(ClipAutoReductionChangedError, match="Nothing was saved") as refusal:
        TimelineService(stale_ws).set_clip_auto_reduction(
            "a", True, expected=ClipAutoReductionBaseline(True)
        )
    assert refusal.value.code == "clip_auto_reduction_changed"
    assert minimal_project.read_bytes() == before

    HistoryService(ProjectWorkspace.open(minimal_project)).undo()
    assert _flags(minimal_project) == [True, True]
    HistoryService(ProjectWorkspace.open(minimal_project)).redo()
    assert _flags(minimal_project) == [False, True]


def test_document_sync_submit_mcp_and_cli(minimal_project: Path) -> None:
    from podcast_mcp.mcp.server import mcp, set_clip_auto_reduction_tool
    from podcast_mcp.mcp.tools.timeline import list_clips_tool
    from podcast_mcp.services.document_sync import DocumentSyncService
    from podcast_mcp.services.document_sync.commands import DocumentCommand
    from podcast_mcp.services.document_sync.errors import DocumentConflictError
    from podcast_mcp.services.document_sync.payloads import validate_payload
    from podcast_mcp.services.document_sync.projections import CLIP_SLICE_COMMANDS

    assert "SetClipAutoReduction" in CLIP_SLICE_COMMANDS
    names = {tool.name for tool in mcp._tool_manager.list_tools()}
    assert "set_clip_auto_reduction_tool" in names

    validate_payload(
        "SetClipAutoReduction",
        {"clip_id": "a", "auto_reduction": False, "expected": {"auto_reduction": True}},
    )
    for bad in (
        {"clip_id": "a", "auto_reduction": "false", "expected": {"auto_reduction": True}},
        {"clip_id": "a", "auto_reduction": False, "expected": {"auto_reduction": "true"}},
        {"clip_id": "a", "auto_reduction": False, "expected": {"auto_reduction": 1}},
    ):
        with pytest.raises(ValidationError):
            validate_payload("SetClipAutoReduction", bad)

    _seed(minimal_project)
    out = json.loads(set_clip_auto_reduction_tool(str(minimal_project), "a", False))
    assert out["operation"] == "set_clip_auto_reduction"
    rows = json.loads(list_clips_tool(str(minimal_project)))
    assert [row.get("auto_reduction") for row in rows["tracks"]["host"]] == [False, None]

    cli_res = CliRunner().invoke(
        app,
        [
            "--no-progress",
            "edit",
            "set-clip-auto-reduction",
            "--project",
            str(minimal_project),
            "--clip",
            "b",
            "--disabled",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert _flags(minimal_project) == [False, False]

    svc = DocumentSyncService.open(minimal_project)
    with pytest.raises(DocumentConflictError) as refusal:
        svc.submit(
            DocumentCommand(
                type="SetClipAutoReduction",
                payload={
                    "clip_id": "a",
                    "auto_reduction": True,
                    "expected": {"auto_reduction": True},
                },
                client_id="c",
                role="host",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )
    assert refusal.value.code == "clip_auto_reduction_changed"

    with pytest.raises(CodedValueError, match="unknown clip_id"):
        set_clip_auto_reduction_tool(str(minimal_project), "missing", False)


def test_copy_paste_extract_split_and_rejoin_preserve_auto_reduction(
    minimal_project: Path,
) -> None:
    ws = _seed(minimal_project, _clip("a", 0.0, 2.0, 0.0, auto_reduction=False))
    clipboard = copy_segment(ws.project, 0.0, 2.0)
    assert clipboard["extracts"][0]["auto_reduction"] is False

    extracted = extract_clips_in_timeline_range(
        ws.project.clips, 0.5, 1.5, edge_fade=RangeEdgeFade.keep_clip_fades()
    )
    assert [c.auto_reduction for c in extracted] == [False]

    paste_segment(
        ws.project,
        4.0,
        clipboard["duration"],
        clipboard["extracts"],
        mode=EditMode.GAP,
        defaults=DEFAULTS,
    )
    pasted = [c for c in ws.project.clips if c.id != "a"]
    assert [c.auto_reduction for c in pasted] == [False]

    bad_clipboard = copy_segment(ws.project, 0.0, 2.0)
    bad_clipboard["extracts"][0]["auto_reduction"] = "no"
    with pytest.raises(PasteRejectedError):
        paste_segment(
            ws.project,
            8.0,
            bad_clipboard["duration"],
            bad_clipboard["extracts"],
            mode=EditMode.GAP,
            defaults=DEFAULTS,
        )

    ws2 = _seed(minimal_project, _clip("s", 0.0, 2.0, 0.0, auto_reduction=False))
    split_clip(ws2.project, "host", 1.0, defaults=DEFAULTS)
    left, right = ws2.project.clips
    assert left.auto_reduction is False and right.auto_reduction is False
    pair = SplitClipPair(
        track_id="host",
        original_clip_id="s",
        left_clip_id=left.id,
        right_clip_id=right.id,
        split_source_sec=1.0,
        expected_gap_sec=0.0,
    )
    assert _pair_exact(ws2.project, pair, left, right)
    left.auto_reduction = True
    assert not _pair_exact(ws2.project, pair, left, right)

    rows = list_clips(ws2.project, secret=b"s")
    assert [r.get("auto_reduction") for r in rows["tracks"]["host"]] == [None, False]


def test_debleed_resolution_waveform_diagnose_inspection_and_proxy_routing(
    tmp_path: Path, sample_wav: Path
) -> None:
    ws_dir = tmp_path / "ws"
    raw = ws_dir / "raw" / "host.wav"
    debleed = ws_dir / "artifacts" / "debleed" / "host.wav"
    _write_constant_wav(raw, 0.5)
    _write_constant_wav(debleed, 0.1)
    raw_sha = sha256_file(raw)

    project = EpisodeProject.create("debleed", str(ws_dir))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0, sample_rate=16000, channels=1),
            debleed=TrackDebleed(
                path="artifacts/debleed/host.wav",
                source_sha256=raw_sha,
                config_hash="cfg",
                regime="r3_hybrid_deep",
                spans=[
                    DebleedSpan(start_s=0.2, end_s=0.8, depth_db=20.0),
                    DebleedSpan(start_s=1.2, end_s=1.8, depth_db=20.0),
                ],
            ),
        )
    ]
    c_on = Clip(
        id="on",
        track_id="host",
        source_start=0.0,
        source_end=1.0,
        timeline_start=0.0,
        auto_reduction=True,
    )
    c_off = Clip(
        id="off",
        track_id="host",
        source_start=1.0,
        source_end=2.0,
        timeline_start=1.0,
        auto_reduction=False,
        bleed_restore=ClipBleedRestore(
            source_sha256=raw_sha,
            regions=[SourceSpan(start_s=1.2, end_s=1.5)],
        ),
    )
    project.timeline.clips = [c_on, c_off]
    path = save_project(project, ws_dir / "episode.sharecut")
    loaded = load_project(path)
    track = loaded.tracks[0]

    cache: dict[object, object] = {}
    resolved_off = debleed_pipeline.placement_source_path(
        loaded, track, loaded.clips[1], cache, lambda: raw
    )
    resolved_on = debleed_pipeline.placement_source_path(
        loaded, track, loaded.clips[0], cache, lambda: raw
    )
    assert resolved_off == raw
    assert resolved_on == debleed
    assert not debleed_pipeline.track_has_active_restore(loaded, track)
    assert active_restore_regions(loaded.clips[1], raw) == ()

    timeline = SessionTimeline(loaded)
    assert _bleed_muted_spans(loaded, timeline, "host", 0.0, 2.0) == [{"start": 0.2, "end": 0.8}]

    ctx = bleed_diagnose._build_attribution_context(loaded, "host", "host", DEFAULTS)
    assert (1.0, 2.0) in ctx.bleed_restore_spans

    ws = ProjectWorkspace.open(path)
    insp_off = bleed_inspection.inspect_clip_bleed(ws, "off", track_id="host")
    assert insp_off.auto_reduction is False

    selection = proxy_variants.select_manifest(loaded)
    assert selection.restored == ("off",)

    eng = FFmpegEngine()
    shutil.copyfile(sample_wav, ws_dir / "raw" / "host.wav")
    raw_sha2 = sha256_file(raw)
    shutil.copyfile(sample_wav, debleed)
    loaded.tracks[0].debleed = TrackDebleed(
        path="artifacts/debleed/host.wav",
        source_sha256=raw_sha2,
        config_hash="cfg",
        regime="r3_hybrid_deep",
    )
    loaded.clips[1].bleed_restore = None
    save_project(loaded, path)
    ws = ProjectWorkspace.open(path)
    off_inputs = SourceProxyInputs.capture_occurrence(ws.project, "off", eng, defaults=DEFAULTS)
    assert off_inputs.identity_payload.get("auto_reduction") is False
    if eng.check_available()[0]:
        out_wav = ws_dir / "artifacts" / "proxy_off.wav"
        render_source_proxy_inputs(ws.project, off_inputs, out_wav, engine=eng, defaults=DEFAULTS)
        assert out_wav.is_file()


def test_timeline_render_and_stem_staleness_honor_clip_auto_reduction(
    tmp_path: Path,
) -> None:
    from podcast_mcp.pipeline import steps
    from podcast_mcp.services.document import TimelineService

    if not FFmpegEngine().check_available()[0]:
        pytest.skip("ffmpeg not available")
    ws_dir = tmp_path / "ws_render"
    raw = ws_dir / "raw" / "host.wav"
    debleed = ws_dir / "artifacts" / "debleed" / "host.wav"
    _write_constant_wav(raw, 0.5, sec=1.0)
    _write_constant_wav(debleed, 0.05, sec=1.0)
    raw_sha = sha256_file(raw)

    project = EpisodeProject.create("render", str(ws_dir))
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0, sample_rate=16000, channels=1),
            debleed=TrackDebleed(
                path="artifacts/debleed/host.wav",
                source_sha256=raw_sha,
                config_hash="cfg",
                regime="r3_hybrid_deep",
            ),
        )
    ]
    project.timeline.clips = [_clip("c1", 0.0, 1.0, 0.0, auto_reduction=True)]
    path = save_project(project, ws_dir / "episode.sharecut")
    loaded = load_project(path)

    steps.render_dialogue_stems(loaded, DEFAULTS)
    assert stem_is_fresh(loaded, "host", defaults=DEFAULTS)
    stem_on_path = render_track_from_timeline(
        loaded, loaded.tracks[0], ws_dir / "stem_on.wav", defaults=DEFAULTS
    )

    with wave.open(str(stem_on_path), "rb") as w:
        on_rms = float(
            np.sqrt(
                np.mean(
                    np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64) ** 2
                )
            )
        )

    TimelineService(ProjectWorkspace.open(path)).set_clip_auto_reduction("c1", False)
    after = load_project(path)
    assert not stem_is_fresh(after, "host", defaults=DEFAULTS)
    assert any(inv.reason == "clip" for inv in after.render.invalidations)

    stem_off_path = render_track_from_timeline(
        after, after.tracks[0], ws_dir / "stem_off.wav", defaults=DEFAULTS
    )
    with wave.open(str(stem_off_path), "rb") as w:
        off_rms = float(
            np.sqrt(
                np.mean(
                    np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float64) ** 2
                )
            )
        )
    assert off_rms > on_rms * 5.0
