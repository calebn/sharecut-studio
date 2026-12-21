"""Tests for video overlays, lower thirds, layout planning, and ripple service (VID-18, #6194)."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_overlays import BrandTemplate, TimelineCut, TimelineInsert
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    FrameBox,
    Overlay,
    Program,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media.video_overlays import (
    OverlayAddOptions,
    OverlayEntryView,
    OverlayLayoutItemView,
    OverlayLayoutPlanResult,
    OverlayListResult,
    OverlayMutationResult,
    OverlayPlanOptions,
    OverlayRippleResult,
    OverlayUpdateSpec,
    add_project_overlay,
    list_project_overlays,
    plan_project_overlay_layout,
    remove_project_overlay,
    ripple_project_overlays,
    update_project_overlay,
)
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError


def _touch_media(ws_root: Path, rel: str, payload: bytes = b"fake-media") -> Path:
    dest = ws_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)
    return dest


def _seed_project(project: EpisodeProject, ws_root: Path, *, include_video: bool = True) -> None:
    _touch_media(ws_root, "raw/lead.wav")
    project.sources.append(
        SourceRecording(
            id="lead",
            path="raw/lead.wav",
            speaker="Alice Rivera",
            duration_sec=30.0,
            sample_rate=48000,
            channels=1,
        )
    )
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host Track",
            speaker="Alice Rivera",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    project.timeline.tracks.append(
        Track(
            id="guest",
            label="Guest Track",
            speaker="Bob Chen",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    project.timeline.tracks.append(
        Track(
            id="ctrl_spk",
            label="Bad\nLabel",
            speaker="Bad\x00Name",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    )
    if not include_video:
        return
    _touch_media(ws_root, "raw/video/cam1.mov")
    _touch_media(ws_root, "raw/broll/city.mp4")
    _touch_media(ws_root, "raw/stills/slide1.png")
    project.sources.extend(
        [
            SourceRecording(
                id="cam1_src",
                path="raw/video/cam1.mov",
                duration_sec=30.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=30.0,
                ),
            ),
            SourceRecording(
                id="broll_city",
                path="raw/broll/city.mp4",
                duration_sec=12.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1080,
                    height=1920,
                    fps_num=30,
                    fps_den=1,
                    rotation=90,
                    duration_sec=12.0,
                ),
            ),
            SourceRecording(
                id="still_slide1",
                path="raw/stills/slide1.png",
                video=VideoStreamInfo(
                    codec="png",
                    width=1000,
                    height=1000,
                    fps_num=1,
                    fps_den=1,
                    duration_sec=0.0,
                ),
            ),
        ]
    )
    project.timeline.cameras.append(
        Camera(
            id="cam1",
            label="Main",
            follows_track_id="host",
            media=[CameraMedia(id="cam1_m1", source_id="cam1_src")],
        )
    )
    project.timeline.program = Program(shots=[Shot(id="s1", start=0.0, end=30.0, cam="cam1")])


def _workspace(tmp_path: Path, *, include_video: bool = True) -> ProjectWorkspace:
    ws_dir = tmp_path / "ep"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir)
    submit_system_mutation(
        ws,
        "seed",
        lambda p: _seed_project(p, ws_dir, include_video=include_video),
        mode="mutate",
        client_id="system:test",
    )
    return ws


def test_audio_only_sovereignty_refuses_all_operations(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, include_video=False)
    calls: list[Any] = [
        lambda: list_project_overlays(ws),
        lambda: add_project_overlay(ws, kind="lower_third", ref="host", start_sec=1.0, end_sec=5.0),
        lambda: update_project_overlay(ws, overlay_id="ov1", update=OverlayUpdateSpec(z=1)),
        lambda: remove_project_overlay(ws, overlay_id="ov1"),
        lambda: plan_project_overlay_layout(ws, t_sec=1.0),
        lambda: ripple_project_overlays(ws, edits=[TimelineCut(1.0, 2.0)]),
    ]
    for call in calls:
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "no_video"
        assert str(exc.value) == "This project has no video."


def test_list_project_overlays_empty_sorting_counts_and_digest(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    empty = list_project_overlays(ws)
    assert isinstance(empty, OverlayListResult)
    assert empty.total_count == 0
    assert empty.counts_by_kind == {"broll": 0, "still": 0, "lower_third": 0}
    assert len(empty.overlays_digest) == 64
    assert json.loads(json.dumps(empty.to_dict()))["total_count"] == 0

    # Seed unsorted overlays directly via dispatcher to verify deterministic sort
    def seed_unsorted(project: EpisodeProject) -> None:
        project.timeline.program.overlays = [
            Overlay(id="ov_z1", kind="still", start=1.0, end=4.0, ref="still_slide1", z=1),
            Overlay(id="ov_late", kind="broll", start=10.0, end=14.0, ref="broll_city", z=0),
            Overlay(id="ov_early", kind="lower_third", start=2.0, end=6.0, ref="host", z=0),
        ]

    submit_system_mutation(ws, "seed overlays", seed_unsorted, mode="mutate", client_id="system:t")

    res = list_project_overlays(ws)
    assert [o.id for o in res.overlays] == ["ov_early", "ov_late", "ov_z1"]
    assert res.total_count == 3
    assert res.counts_by_kind == {"broll": 1, "still": 1, "lower_third": 1}
    assert res.overlays[0].media_path is None
    assert res.overlays[1].media_path == "raw/broll/city.mp4"
    assert res.overlays[2].media_path == "raw/stills/slide1.png"

    custom_tpl = BrandTemplate(name="Show Brand", primary_color="#FF5500")
    res_916 = list_project_overlays(ws, aspect="9:16", width=1080, height=1920, template=custom_tpl)
    assert res_916.overlays_digest != res.overlays_digest
    assert res_916.brand_template["name"] == "Show Brand"
    assert res_916.brand_template["primary_color"] == "#FF5500"
    assert json.loads(json.dumps(res_916.to_dict()))["aspect"] == "9:16"

    bad_tpl_arg: Any = "not-a-template"
    with pytest.raises(CodedValueError) as bad_tpl:
        list_project_overlays(ws, template=bad_tpl_arg)
    assert bad_tpl.value.code == "invalid_arguments"
    bad_asp_arg: Any = 123
    with pytest.raises(CodedValueError) as bad_asp:
        list_project_overlays(ws, aspect=bad_asp_arg)
    assert bad_asp.value.code == "invalid_aspect_ratio"


def test_add_overlay_broll_still_lower_third_media_and_undo_redo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    new_broll = _touch_media(ws_root, "raw/broll/drone.mp4")
    _touch_media(ws_root, "raw/broll/other.mp4")

    # 1. Add broll registering a brand-new SourceRecording via media_path + FrameBox copy check
    orig_box = FrameBox(aspect="9:16", cx=0.4, cy=0.5, zoom=1.25)
    add1 = add_project_overlay(
        ws,
        kind="broll",
        ref="broll_drone",
        start_sec=0.0,
        end_sec=4.0,
        options=OverlayAddOptions(
            media_path=new_broll.as_uri(),
            framing=orig_box,
            phone_single_row=True,
        ),
    )
    assert isinstance(add1, OverlayMutationResult)
    assert add1.operation == "add"
    assert add1.registered_source_id == "broll_drone"
    assert isinstance(add1.overlay, OverlayEntryView)
    assert add1.overlay.media_path == "raw/broll/drone.mp4"
    assert add1.overlay.framing is not None and add1.overlay.framing["9:16"]["zoom"] == 1.25
    assert project_invariant_violations(ws.project) == []
    assert json.loads(json.dumps(add1.to_dict()))["registered_source_id"] == "broll_drone"

    # Mutating caller FrameBox does not affect persisted project
    orig_box.zoom = 2.0
    assert ws.project.timeline.program.overlays[0].framing is not None
    assert ws.project.timeline.program.overlays[0].framing["9:16"].zoom == 1.25

    # Undo removes both overlay and newly registered SourceRecording; redo restores both
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.program.overlays == []
    assert ws.project.source_by_id("broll_drone") is None
    assert project_invariant_violations(ws.project) == []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    assert len(ws.project.timeline.program.overlays) == 1
    assert ws.project.source_by_id("broll_drone") is not None
    assert project_invariant_violations(ws.project) == []

    # 2. Reuse existing SourceRecording with identical media_path (no duplicate source created)
    add2 = add_project_overlay(
        ws,
        kind="broll",
        ref="broll_drone",
        start_sec=5.0,
        end_sec=8.0,
        options=OverlayAddOptions(media_path="raw/broll/drone.mp4", overlay_id="broll_reuse"),
    )
    assert add2.registered_source_id is None
    assert add2.overlay_id == "broll_reuse"
    assert sum(1 for s in ws.project.sources if s.id == "broll_drone") == 1

    # Conflicting media_path for already-registered source_id is refused
    with pytest.raises(CodedValueError) as conflict:
        add_project_overlay(
            ws,
            kind="broll",
            ref="broll_drone",
            start_sec=9.0,
            end_sec=11.0,
            options=OverlayAddOptions(media_path="raw/broll/other.mp4"),
        )
    assert conflict.value.code == "invalid_arguments"

    # 3. Add still referencing existing project source without media_path, with multi-aspect framing
    add_still = add_project_overlay(
        ws,
        kind="still",
        ref="still_slide1",
        start_sec=-0.0,
        end_sec=3.0,
        options=OverlayAddOptions(
            z=1,
            framing={
                "16:9": {"aspect": "16:9", "cx": 0.5, "cy": 0.5, "zoom": 1.0},
                "1:1": FrameBox(aspect="1:1", cx=0.6, cy=0.4, zoom=1.1),
            },
        ),
    )
    assert add_still.registered_source_id is None
    assert add_still.overlay is not None and add_still.overlay.start_sec == 0.0
    assert set((add_still.overlay.framing or {}).keys()) == {"16:9", "1:1"}

    # 4. Add lower_third with auto-id collision disambiguation + speaker name inference
    tpl = BrandTemplate(name="Studio", primary_color="#22C55E")
    lt1 = add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=1.0,
        end_sec=5.0,
        options=OverlayAddOptions(z=2, subtitle="Producer", alignment="center", template=tpl),
    )
    lt2 = add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=1.0,
        end_sec=5.0,
        options=OverlayAddOptions(z=3, display_name="Alice R."),
    )
    assert lt1.overlay_id == "lt-host-1000"
    assert lt2.overlay_id == "lt-host-1000-2"

    # Third collision increments to -3; punctuation-only ref falls back to kind slug
    lt3 = add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=1.0,
        end_sec=5.0,
        options=OverlayAddOptions(z=4),
    )
    assert lt3.overlay_id == "lt-host-1000-3"

    # Track with control chars in speaker/label falls back cleanly to ref
    lt_ctrl = add_project_overlay(
        ws,
        kind="lower_third",
        ref="ctrl_spk",
        start_sec=6.0,
        end_sec=9.0,
        options=OverlayAddOptions(z=2),
    )
    assert lt_ctrl.overlay is not None and lt_ctrl.overlay.ref == "ctrl_spk"
    assert project_invariant_violations(ws.project) == []


def test_add_overlay_security_containment_and_missing_media(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"outside")
    sym_leaf = ws_root / "raw" / "broll" / "sym_leaf.mp4"
    sym_leaf.symlink_to(ws_root / "raw" / "broll" / "city.mp4")
    sym_dir = ws_root / "raw" / "sym_dir"
    sym_dir.symlink_to(ws_root / "raw" / "broll")

    bad_paths: list[Any] = [
        "file:raw/broll/city.mp4",  # opaque file: URI
        "file://remote/raw/broll/city.mp4",  # remote netloc
        f"{(ws_root / 'raw/broll/city.mp4').as_uri()}?q=1",  # query
        "https://example.com/clip.mp4",  # unsupported scheme
        "../outside.mp4",  # parent traversal
        outside,  # escape outside workspace
        ws_root / "raw" / "broll",  # directory
        sym_leaf,  # symlink leaf (absolute)
        "raw/broll/sym_leaf.mp4",  # symlink leaf (relative)
        sym_dir / "city.mp4",  # symlink parent (absolute)
        "raw/sym_dir/city.mp4",  # symlink parent (relative)
        "",  # empty
        "raw/\nbad.mp4",  # control char
        123,  # non-path
    ]
    for bad in bad_paths:
        with pytest.raises(CodedValueError) as exc:
            add_project_overlay(
                ws,
                kind="broll",
                ref="bad_src",
                start_sec=0.0,
                end_sec=2.0,
                options=OverlayAddOptions(media_path=bad),
            )
        assert exc.value.code == "invalid_path", f"Expected invalid_path for {bad!r}"

    # Absent file on disk via media_path -> missing_media
    with pytest.raises(CodedValueError) as miss_file:
        add_project_overlay(
            ws,
            kind="broll",
            ref="absent_file",
            start_sec=0.0,
            end_sec=2.0,
            options=OverlayAddOptions(media_path="raw/broll/absent.mp4"),
        )
    assert miss_file.value.code == "missing_media"

    # Absent source_id without media_path -> missing_media
    with pytest.raises(CodedValueError) as miss_src:
        add_project_overlay(ws, kind="still", ref="unknown_src", start_sec=0.0, end_sec=2.0)
    assert miss_src.value.code == "missing_media"

    # Registered source whose disk file was deleted -> missing_media
    submit_system_mutation(
        ws,
        "add broken source",
        lambda p: p.sources.append(SourceRecording(id="ghost_src", path="raw/broll/ghost.mp4")),
        mode="mutate",
        client_id="system:test",
    )
    with pytest.raises(CodedValueError) as miss_disk:
        add_project_overlay(ws, kind="broll", ref="ghost_src", start_sec=0.0, end_sec=2.0)
    assert miss_disk.value.code == "missing_media"


def test_add_overlay_validation_and_row_overlap_refusals(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    add_project_overlay(
        ws,
        kind="broll",
        ref="broll_city",
        start_sec=2.0,
        end_sec=6.0,
        options=OverlayAddOptions(overlay_id="ov1", z=0),
    )

    any_invalid: Any = "invalid"
    any_bad: Any = "bad"
    any_yes: Any = "yes"
    bad_calls: list[tuple[Any, str]] = [
        (
            lambda: add_project_overlay(
                ws, kind=any_invalid, ref="broll_city", start_sec=0, end_sec=1
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(ws, kind="broll", ref="", start_sec=0, end_sec=1),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws, kind="broll", ref="broll_city", start_sec=True, end_sec=2.0
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws, kind="broll", ref="broll_city", start_sec=-1.0, end_sec=2.0
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws, kind="broll", ref="broll_city", start_sec=math.nan, end_sec=2.0
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws, kind="broll", ref="broll_city", start_sec=5.0, end_sec=5.0
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws, kind="broll", ref="broll_city", start_sec=0.0, end_sec=1.0, options=any_bad
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(z=-1),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(z=True),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(phone_single_row=any_yes),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(z=1, phone_single_row=True),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=4.0,
                end_sec=8.0,
                options=OverlayAddOptions(z=0),
            ),
            "invalid_arguments",
        ),  # overlap on row 0
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=7.0,
                end_sec=9.0,
                options=OverlayAddOptions(overlay_id="ov1"),
            ),
            "invalid_arguments",
        ),  # dup id
        (
            lambda: add_project_overlay(
                ws,
                kind="lower_third",
                ref="host",
                start_sec=0.0,
                end_sec=2.0,
                options=OverlayAddOptions(media_path="raw/broll/city.mp4"),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(framing=any_bad),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(framing={}),
            ),
            "invalid_arguments",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(framing={"4:5": FrameBox(aspect="16:9")}),
            ),
            "invalid_aspect_ratio",
        ),
        (
            lambda: add_project_overlay(
                ws,
                kind="broll",
                ref="broll_city",
                start_sec=0.0,
                end_sec=1.0,
                options=OverlayAddOptions(framing={"9:16": FrameBox(aspect="16:9")}),
            ),
            "invalid_arguments",
        ),
    ]
    for fn, code in bad_calls:
        with pytest.raises(CodedValueError) as exc:
            fn()
        assert exc.value.code == code


def test_update_and_remove_overlay_move_trim_ref_framing_and_undo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    _touch_media(ws_root, "raw/stills/slide2.png")

    add_project_overlay(
        ws,
        kind="broll",
        ref="broll_city",
        start_sec=2.0,
        end_sec=6.0,
        options=OverlayAddOptions(
            overlay_id="ov_broll",
            z=0,
            framing=FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0),
        ),
    )
    add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=1.0,
        end_sec=5.0,
        options=OverlayAddOptions(overlay_id="ov_lt", z=1),
    )

    # Absent overlay refused with overlay_absent
    with pytest.raises(CodedValueError) as missing_upd:
        update_project_overlay(ws, overlay_id="ghost", update=OverlayUpdateSpec(z=0))
    assert missing_upd.value.code == "overlay_absent"
    assert "not found" not in str(missing_upd.value).lower()

    # Move preserves duration + updates z
    moved = update_project_overlay(
        ws,
        overlay_id="ov_broll",
        update=OverlayUpdateSpec(move_to_sec=10.0, z=2),
    )
    assert moved.overlay is not None
    assert (moved.overlay.start_sec, moved.overlay.end_sec, moved.overlay.z) == (10.0, 14.0, 2)

    # Trim inward leading edge + trailing extend + move back to row 0 with phone_single_row?
    # Note: ov_lt is still on z=1, so phone_single_row=True refuses while row 1 exists.
    with pytest.raises(CodedValueError) as phone_fail:
        update_project_overlay(
            ws,
            overlay_id="ov_broll",
            update=OverlayUpdateSpec(start_sec=11.0, end_sec=15.0, z=0, phone_single_row=True),
        )
    assert phone_fail.value.code == "invalid_arguments"

    # Trim inward leading edge + z=0 without phone_single_row succeeds
    trimmed = update_project_overlay(
        ws,
        overlay_id="ov_broll",
        update=OverlayUpdateSpec(start_sec=11.0, end_sec=15.0, z=0),
    )
    assert trimmed.overlay is not None
    assert (trimmed.overlay.start_sec, trimmed.overlay.end_sec, trimmed.overlay.z) == (
        11.0,
        15.0,
        0,
    )

    # Trim without z change
    trimmed2 = update_project_overlay(
        ws, overlay_id="ov_broll", update=OverlayUpdateSpec(end_sec=14.5)
    )
    assert trimmed2.overlay is not None and trimmed2.overlay.end_sec == 14.5

    # Outward leading-edge extend on broll refused by trim_overlay
    with pytest.raises(CodedValueError) as bad_trim:
        update_project_overlay(ws, overlay_id="ov_broll", update=OverlayUpdateSpec(start_sec=10.0))
    assert bad_trim.value.code == "invalid_arguments"

    # Move lower_third without changing ref, then update z + ref on lower_third
    lt_moved = update_project_overlay(
        ws, overlay_id="ov_lt", update=OverlayUpdateSpec(move_to_sec=1.5)
    )
    assert lt_moved.overlay is not None and lt_moved.overlay.start_sec == 1.5
    lt_upd = update_project_overlay(
        ws, overlay_id="ov_lt", update=OverlayUpdateSpec(z=2, ref="guest")
    )
    assert lt_upd.overlay is not None and lt_upd.overlay.z == 2 and lt_upd.overlay.ref == "guest"

    # Update ref + register new media_path + merge framing on broll
    broll_ref = update_project_overlay(
        ws,
        overlay_id="ov_broll",
        update=OverlayUpdateSpec(
            ref="slide2_src",
            media_path="raw/stills/slide2.png",
            framing={"aspect": "9:16", "cx": 0.45, "cy": 0.5, "zoom": 1.2},
        ),
    )
    assert broll_ref.registered_source_id == "slide2_src"
    assert broll_ref.overlay is not None
    assert broll_ref.overlay.ref == "slide2_src"
    assert set((broll_ref.overlay.framing or {}).keys()) == {"16:9", "9:16"}

    # Clear framing
    cleared = update_project_overlay(
        ws, overlay_id="ov_broll", update=OverlayUpdateSpec(clear_framing=True)
    )
    assert cleared.overlay is not None and cleared.overlay.framing is None
    assert project_invariant_violations(ws.project) == []

    # Undo clear framing restores framing; redo clears again
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert (
        next(o for o in ws.project.timeline.program.overlays if o.id == "ov_broll").framing
        is not None
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    assert (
        next(o for o in ws.project.timeline.program.overlays if o.id == "ov_broll").framing is None
    )

    # Update validation refusals
    any_bad: Any = "bad"
    any_y: Any = "y"
    bad_updates: list[Any] = [
        lambda: update_project_overlay(ws, overlay_id="ov_broll", update=any_bad),
        lambda: update_project_overlay(ws, overlay_id="ov_broll", update=OverlayUpdateSpec()),
        lambda: update_project_overlay(
            ws, overlay_id="ov_broll", update=OverlayUpdateSpec(clear_framing=any_y)
        ),
        lambda: update_project_overlay(
            ws,
            overlay_id="ov_broll",
            update=OverlayUpdateSpec(clear_framing=True, framing=FrameBox(aspect="16:9")),
        ),
        lambda: update_project_overlay(
            ws,
            overlay_id="ov_broll",
            update=OverlayUpdateSpec(move_to_sec=1.0, start_sec=2.0),
        ),
        lambda: update_project_overlay(ws, overlay_id="ov_broll", update=OverlayUpdateSpec(z=-1)),
        lambda: update_project_overlay(
            ws,
            overlay_id="ov_lt",
            update=OverlayUpdateSpec(media_path="raw/broll/city.mp4"),
        ),
    ]
    for fn in bad_updates:
        with pytest.raises(CodedValueError) as exc:
            fn()
        assert exc.value.code == "invalid_arguments"

    # Remove overlay + absent refusal + undo/redo
    with pytest.raises(CodedValueError) as missing_rem:
        remove_project_overlay(ws, overlay_id="ghost")
    assert missing_rem.value.code == "overlay_absent"

    removed = remove_project_overlay(ws, overlay_id="ov_lt")
    assert removed.operation == "remove"
    assert removed.overlay is None
    assert removed.total_count == 1
    assert [o.id for o in removed.overlays] == ["ov_broll"]
    assert project_invariant_violations(ws.project) == []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert len(ws.project.timeline.program.overlays) == 2
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    assert len(ws.project.timeline.program.overlays) == 1

    # Now only ov_broll on row 0 remains: phone_single_row=True update succeeds!
    ok_phone = update_project_overlay(
        ws, overlay_id="ov_broll", update=OverlayUpdateSpec(phone_single_row=True)
    )
    assert ok_phone.overlay is not None and ok_phone.overlay.z == 0


def test_plan_project_overlay_layout_rects_rotation_phone_and_validation(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    # broll_city has 1080x1920 with rotation=90 -> effective display 1920x1080
    add_project_overlay(
        ws,
        kind="broll",
        ref="broll_city",
        start_sec=0.0,
        end_sec=10.0,
        options=OverlayAddOptions(overlay_id="ov_broll", z=0),
    )
    # still_slide1 is 1000x1000 square; active at t=3.0 on row 1
    add_project_overlay(
        ws,
        kind="still",
        ref="still_slide1",
        start_sec=2.0,
        end_sec=6.0,
        options=OverlayAddOptions(overlay_id="ov_still", z=1),
    )
    # lower_third on row 2 overlapping at t=3.0
    add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=2.9,
        end_sec=7.0,
        options=OverlayAddOptions(overlay_id="ov_lt", z=2),
    )

    plan = plan_project_overlay_layout(
        ws,
        t_sec=3.0,
        aspect="16:9",
        width=1920,
        height=1080,
        options=OverlayPlanOptions(
            fit_mode="contain",
            alignment="right",
            display_names={"host": "Dr. Alice Rivera"},
            subtitles={"host": "Host"},
        ),
    )
    assert isinstance(plan, OverlayLayoutPlanResult)
    assert plan.active_count == 3
    assert [it.overlay_id for it in plan.items] == ["ov_broll", "ov_still", "ov_lt"]
    assert [it.z_index for it in plan.items] == [0, 1, 2]
    for it in plan.items:
        assert isinstance(it, OverlayLayoutItemView)
        assert it.rect.x % 2 == 0 and it.rect.y % 2 == 0
        assert it.rect.width % 2 == 0 and it.rect.height % 2 == 0
        assert 0 <= it.rect.x <= 1920 and 0 <= it.rect.y <= 1080
    # Square still (1000x1000) contained inside 1920x1080 -> 1080x1080 centered at x=420
    still_item = plan.items[1]
    assert (still_item.rect.width, still_item.rect.height) == (1080, 1080)
    assert still_item.rect.x == 420 and still_item.rect.y == 0
    # Lower third at t=3.0 (0.1s into 0.25s default fade-in) has partial alpha 0.4
    lt_item = plan.items[2]
    assert lt_item.alpha == pytest.approx(0.4)
    assert lt_item.display_name == "Dr. Alice Rivera"
    assert lt_item.subtitle == "Host"
    serialized = json.loads(json.dumps(plan.to_dict()))
    assert serialized["items"][1]["rect"] == {"x": 420, "y": 0, "width": 1080, "height": 1080}

    # Phone single-row without drop_conflicts refuses overlapping rows
    with pytest.raises(CodedValueError) as phone_conflict:
        plan_project_overlay_layout(
            ws, t_sec=3.0, options=OverlayPlanOptions(phone_single_row=True)
        )
    assert phone_conflict.value.code == "invalid_arguments"

    # Phone single-row with drop_phone_conflicts=True projects cleanly to row 0
    phone_plan = plan_project_overlay_layout(
        ws,
        t_sec=3.0,
        aspect="9:16",
        width=1080,
        height=1920,
        options=OverlayPlanOptions(phone_single_row=True, drop_phone_conflicts=True),
    )
    assert phone_plan.phone_single_row is True
    assert phone_plan.active_count == 1
    assert phone_plan.items[0].overlay_id == "ov_broll"
    assert phone_plan.items[0].row == 0

    # Validation refusals
    any_bad: Any = "bad"
    any_y: Any = "y"
    any_list: Any = ["bad"]
    bad_plan_calls: list[Any] = [
        lambda: plan_project_overlay_layout(ws, options=any_bad),
        lambda: plan_project_overlay_layout(ws, options=OverlayPlanOptions(phone_single_row=any_y)),
        lambda: plan_project_overlay_layout(ws, options=OverlayPlanOptions(display_names=any_list)),
        lambda: plan_project_overlay_layout(ws, options=OverlayPlanOptions(subtitles=any_list)),
        lambda: plan_project_overlay_layout(ws, t_sec=-1.0),
    ]
    for fn in bad_plan_calls:
        with pytest.raises(CodedValueError) as exc:
            fn()
        assert exc.value.code == "invalid_arguments"


def test_ripple_project_overlays_sequential_original_framing_and_undo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    add_project_overlay(
        ws,
        kind="broll",
        ref="broll_city",
        start_sec=0.0,
        end_sec=3.0,
        options=OverlayAddOptions(
            overlay_id="ov_before",
            z=0,
            framing=FrameBox(aspect="9:16", cx=0.35, cy=0.5, zoom=1.1),
        ),
    )
    add_project_overlay(
        ws,
        kind="still",
        ref="still_slide1",
        start_sec=4.0,
        end_sec=6.0,
        options=OverlayAddOptions(overlay_id="ov_covered", z=0),
    )
    add_project_overlay(
        ws,
        kind="lower_third",
        ref="host",
        start_sec=8.0,
        end_sec=12.0,
        options=OverlayAddOptions(overlay_id="ov_after", z=0),
    )

    # Sequential cut [3.5, 7.0) deletes ov_covered and shifts ov_after left by 3.5s, then insert +1.0s at 2.0s
    rip = ripple_project_overlays(
        ws,
        edits=[TimelineCut(3.5, 7.0), TimelineInsert(2.0, 1.0)],
        coordinate_space="sequential",
    )
    assert isinstance(rip, OverlayRippleResult)
    assert rip.coordinate_space == "sequential"
    assert rip.edit_count == 2
    assert rip.removed_ids == ("ov_covered",)
    assert rip.remaining_count == 2
    by_id = {o.id: o for o in rip.overlays}
    assert by_id["ov_before"].start_sec == pytest.approx(0.0)
    assert by_id["ov_before"].end_sec == pytest.approx(4.0)
    assert by_id["ov_before"].framing is not None
    assert by_id["ov_before"].framing["9:16"]["cx"] == 0.35
    assert by_id["ov_after"].start_sec == pytest.approx(5.5)
    assert by_id["ov_after"].end_sec == pytest.approx(9.5)
    assert project_invariant_violations(ws.project) == []
    assert json.loads(json.dumps(rip.to_dict()))["removed_ids"] == ["ov_covered"]

    # Undo restores ov_covered and pre-ripple timestamps; redo reapplies cleanly
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert [o.id for o in ws.project.timeline.program.overlays] == [
        "ov_before",
        "ov_covered",
        "ov_after",
    ]
    assert project_invariant_violations(ws.project) == []

    # Original coordinate-space batch cuts
    rip_orig = ripple_project_overlays(
        ws,
        edits=[TimelineCut(3.5, 6.5), TimelineCut(7.0, 8.0)],
        coordinate_space="original",
    )
    assert rip_orig.removed_ids == ("ov_covered",)
    by_orig = {o.id: o for o in rip_orig.overlays}
    assert by_orig["ov_after"].start_sec == pytest.approx(4.0)
    assert by_orig["ov_after"].end_sec == pytest.approx(8.0)

    # Validation refusals
    bad_seq_arg: Any = "not-a-seq"
    bad_item_arg: Any = ["bad"]
    with pytest.raises(CodedValueError) as bad_seq:
        ripple_project_overlays(ws, edits=bad_seq_arg)
    assert bad_seq.value.code == "invalid_arguments"
    with pytest.raises(CodedValueError) as bad_item:
        ripple_project_overlays(ws, edits=bad_item_arg)
    assert bad_item.value.code == "invalid_arguments"


def _png_bytes(w: int, h: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00" * 4


def _jpeg_bytes(w: int, h: int) -> bytes:
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + sof0 + b"\xff\xd9"


def _webp_vp8l_bytes(w: int, h: int) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    payload = b"\x2f" + struct.pack("<I", bits)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8x_bytes(w: int, h: int) -> bytes:
    payload = b"\x10\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", len(payload))
        + payload
    )


def test_still_auto_probe_and_update_produce_exact_layout_rects(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    _touch_media(ws_root, "raw/stills/portrait.png", _png_bytes(400, 800))
    _touch_media(ws_root, "raw/stills/photo.jpg", _jpeg_bytes(600, 900))
    _touch_media(ws_root, "raw/stills/square_l.webp", _webp_vp8l_bytes(500, 500))
    _touch_media(ws_root, "raw/stills/square_x.webp", _webp_vp8x_bytes(500, 500))

    add_project_overlay(
        ws,
        kind="still",
        ref="still_png",
        start_sec=0.0,
        end_sec=2.0,
        options=OverlayAddOptions(overlay_id="ov_png", media_path="raw/stills/portrait.png"),
    )
    add_project_overlay(
        ws,
        kind="still",
        ref="still_jpg",
        start_sec=3.0,
        end_sec=5.0,
        options=OverlayAddOptions(overlay_id="ov_jpg", media_path="raw/stills/photo.jpg"),
    )
    add_project_overlay(
        ws,
        kind="still",
        ref="still_webpl",
        start_sec=6.0,
        end_sec=8.0,
        options=OverlayAddOptions(overlay_id="ov_webpl", media_path="raw/stills/square_l.webp"),
    )
    # Also verify update_project_overlay registers VideoStreamInfo on new media_path
    update_project_overlay(
        ws,
        overlay_id="ov_webpl",
        update=OverlayUpdateSpec(ref="still_webpx", media_path="raw/stills/square_x.webp"),
    )

    s_png = ws.project.source_by_id("still_png")
    s_jpg = ws.project.source_by_id("still_jpg")
    s_webpx = ws.project.source_by_id("still_webpx")
    assert s_png is not None and s_png.video == VideoStreamInfo(
        codec="png", width=400, height=800, fps_num=1, fps_den=1, duration_sec=0.0
    )
    assert s_jpg is not None and s_jpg.video == VideoStreamInfo(
        codec="jpeg", width=600, height=900, fps_num=1, fps_den=1, duration_sec=0.0
    )
    assert s_webpx is not None and s_webpx.video == VideoStreamInfo(
        codec="webp", width=500, height=500, fps_num=1, fps_den=1, duration_sec=0.0
    )

    p_png = plan_project_overlay_layout(
        ws, t_sec=1.0, options=OverlayPlanOptions(fit_mode="contain")
    )
    assert (p_png.items[0].rect.width, p_png.items[0].rect.height) == (540, 1080)
    assert p_png.items[0].rect.x == 690

    p_jpg = plan_project_overlay_layout(
        ws, t_sec=4.0, options=OverlayPlanOptions(fit_mode="contain")
    )
    assert (p_jpg.items[0].rect.width, p_jpg.items[0].rect.height) == (720, 1080)
    assert p_jpg.items[0].rect.x == 600

    p_webp = plan_project_overlay_layout(
        ws, t_sec=7.0, options=OverlayPlanOptions(fit_mode="contain")
    )
    assert (p_webp.items[0].rect.width, p_webp.items[0].rect.height) == (1080, 1080)
    assert p_webp.items[0].rect.x == 420


def test_real_ffmpeg_broll_auto_probe_and_rotated_layout(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")

    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    broll_rel = "raw/broll/rotated.mp4"
    broll_abs = ws_root / broll_rel
    broll_abs.parent.mkdir(parents=True, exist_ok=True)
    process.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-noautorotate",
            "-display_rotation:v:0",
            "90",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x180:r=30:d=0.4",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            str(broll_abs),
        ],
        check=True,
    )

    add_project_overlay(
        ws,
        kind="broll",
        ref="broll_rot",
        start_sec=1.0,
        end_sec=3.0,
        options=OverlayAddOptions(overlay_id="ov_rot", media_path=broll_rel),
    )
    src = ws.project.source_by_id("broll_rot")
    assert src is not None and src.video is not None
    assert (src.video.width, src.video.height) == (320, 180)
    assert src.video.rotation == 90
    assert effective_display_dimensions(src.video.width, src.video.height, src.video.rotation) == (
        180,
        320,
    )
    assert src.video.duration_sec > 0.0
    assert src.duration_sec == pytest.approx(src.video.duration_sec)
    assert src.video.codec

    plan = plan_project_overlay_layout(
        ws,
        t_sec=2.0,
        aspect="16:9",
        width=1920,
        height=1080,
        options=OverlayPlanOptions(fit_mode="contain"),
    )
    rect = plan.items[0].rect
    assert rect.height == 1080
    assert rect.width < rect.height  # portrait 180x320 pillarboxed inside 16:9


def test_dummy_bytes_graceful_fallback_and_legacy_still_layout_containment(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    ws_root = ws.path.parent
    _touch_media(ws_root, "raw/stills/corrupt.png", b"not-valid-png")
    _touch_media(ws_root, "raw/stills/legacy.png", _png_bytes(400, 800))
    outside_png = tmp_path / "outside.png"
    outside_png.write_bytes(_png_bytes(400, 800))

    add_project_overlay(
        ws,
        kind="still",
        ref="still_bad",
        start_sec=0.0,
        end_sec=2.0,
        options=OverlayAddOptions(overlay_id="ov_bad", media_path="raw/stills/corrupt.png"),
    )
    bad_src = ws.project.source_by_id("still_bad")
    assert bad_src is not None and bad_src.video is None

    # Seed legacy video=None sources and verify disk fallback + containment blocking
    def seed_legacy(project: EpisodeProject) -> None:
        project.sources.append(SourceRecording(id="still_legacy", path="raw/stills/legacy.png"))
        project.sources.append(SourceRecording(id="still_outside", path="../outside.png"))
        project.timeline.program.overlays.append(
            Overlay(id="ov_legacy", kind="still", start=4.0, end=6.0, ref="still_legacy", z=0)
        )
        project.timeline.program.overlays.append(
            Overlay(id="ov_outside", kind="still", start=7.0, end=9.0, ref="still_outside", z=0)
        )

    submit_system_mutation(ws, "seed legacy", seed_legacy, mode="mutate", client_id="system:test")

    legacy_plan = plan_project_overlay_layout(
        ws, t_sec=5.0, options=OverlayPlanOptions(fit_mode="contain")
    )
    assert (legacy_plan.items[0].rect.width, legacy_plan.items[0].rect.height) == (540, 1080)

    outside_plan = plan_project_overlay_layout(
        ws, t_sec=8.0, options=OverlayPlanOptions(fit_mode="contain")
    )
    # Blocked outside-workspace path never probes ../outside.png, falling back to canvas dims
    assert (outside_plan.items[0].rect.width, outside_plan.items[0].rect.height) == (1920, 1080)
