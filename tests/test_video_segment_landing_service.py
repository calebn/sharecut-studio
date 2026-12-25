"""Tests for video segment landing, continuity auditing, and reclaim ledger service."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from podcast_mcp.engines import video_segment_landing as _eng
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.engines.video_probe_parser import parse_video_probe_payload
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    FrameBox,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import video_segment_landing as svc
from podcast_mcp.services.media.video_segment_landing import (
    CameraContinuityAuditResult,
    LandVideoSegmentResult,
    SegmentReclaimEvaluationResult,
    SegmentReclaimRequest,
    SegmentTransportResult,
    VideoSegmentSpec,
    audit_camera_segment_continuity,
    evaluate_segment_reclaim,
    land_video_segment,
    select_segment_landing_transport,
)
from podcast_mcp.util.coded_error import CodedValueError


def _write_seg(workspace: Path, rel: str, payload: bytes) -> tuple[Path, str, int]:
    path = workspace / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path, hashlib.sha256(payload).hexdigest(), len(payload)


def _make_workspace(
    tmp_path: Path,
    *,
    with_video: bool = True,
    with_clips: bool = True,
    with_audio_sources: bool = True,
    with_track_media: bool = True,
    extra_file_media: bool = False,
) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep", name="VID-14 Service Ep")
    ws_root = ws.path.parent
    (ws_root / "raw").mkdir(parents=True, exist_ok=True)
    (ws_root / "raw" / "lead.wav").write_bytes(b"RIFF-lead-wav")
    if with_video:
        (ws_root / "raw" / "base_cam.mp4").write_bytes(b"base-cam-bytes")

    def seed(project: EpisodeProject) -> None:
        if with_audio_sources:
            project.sources.append(
                SourceRecording(
                    id="lead_audio",
                    path="raw/lead.wav",
                    speaker="Host",
                    duration_sec=600.0,
                    channels=1,
                    sample_rate=48000,
                )
            )
        media = MediaAsset(path="raw/lead.wav", duration_sec=600.0) if with_track_media else None
        project.timeline.tracks.append(Track(id="host", label="Host", speaker="Host", media=media))
        if with_clips and with_audio_sources:
            project.timeline.clips.append(
                Clip(
                    id="c1",
                    track_id="host",
                    source_id="lead_audio",
                    source_start=0.0,
                    source_end=600.0,
                    timeline_start=0.0,
                )
            )
        project.timeline.duration_sec = 600.0
        if with_video:
            cam_media: list[CameraMedia] = []
            if extra_file_media:
                project.sources.append(
                    SourceRecording(
                        id="base_src",
                        path="raw/base_cam.mp4",
                        duration_sec=10.0,
                        video=VideoStreamInfo(
                            codec="h264", width=1920, height=1080, fps_num=30, duration_sec=10.0
                        ),
                    )
                )
                cam_media.append(CameraMedia(id="base_media", source_id="base_src", kind="file"))
            project.timeline.cameras.append(
                Camera(
                    id="cam_host",
                    label="Host Camera",
                    follows_track_id="host",
                    framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
                    media=cam_media,
                )
            )

    submit_system_mutation(ws, "seed", seed, mode="mutate", client_id="system:test")
    return ws


class TestTransportSelection:
    def test_bucket_direct_relay_unverified_and_hold(self) -> None:
        bucket = select_segment_landing_transport(bucket_configured=True)
        assert isinstance(bucket, SegmentTransportResult)
        assert bucket.transport == "bucket_multipart"
        assert bucket.allowed_to_send is True
        assert bucket.hold_bytes_on_device is False
        assert bucket.to_dict()["notice_code"] == "bucket_ready"

        direct = select_segment_landing_transport(
            bucket_configured=False,
            local_candidate_type="host",
            remote_candidate_type="srflx",
            pair_succeeded=True,
            pair_nominated=True,
        )
        assert direct.transport == "direct_datachannel"
        assert direct.allowed_to_send is True
        assert direct.notice_code == "direct_pair_verified"

        relay = select_segment_landing_transport(
            bucket_configured=False,
            local_candidate_type="relay",
            remote_candidate_type="host",
            pair_succeeded=True,
            pair_nominated=True,
            relay_pair_detected=True,
        )
        assert relay.transport == "hold_on_device"
        assert relay.allowed_to_send is False
        assert relay.hold_bytes_on_device is True
        assert relay.notice_code == "relay_pair_refused"

        unverified = select_segment_landing_transport(
            bucket_configured=False,
            local_candidate_type="prflx",
            pair_succeeded=False,
        )
        assert unverified.transport == "hold_on_device"
        assert unverified.notice_code == "direct_pair_unverified"

        held = select_segment_landing_transport(bucket_configured=False)
        assert held.transport == "hold_on_device"
        assert held.notice_code == "no_bucket_and_no_direct_pair"


class TestAudioOnlySovereigntyAndSecurity:
    def test_refuses_audio_only_projects(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, with_video=False)
        _, sha, _ = _write_seg(ws.path.parent, "raw/segments/s0.mp4", b"seg0-payload")
        spec = VideoSegmentSpec(
            take_id="take1",
            participant_id="p_host",
            camera_id="cam_host",
            segment_index=0,
            rung_id="4k",
            width=3840,
            height=2160,
            fps=30.0,
            start_session_sec=0.0,
            duration_sec=300.0,
            sha256=sha,
        )
        for fn in (
            lambda: land_video_segment(ws, segment=spec, segment_path="raw/segments/s0.mp4"),
            lambda: audit_camera_segment_continuity(ws, camera_id="cam_host"),
            lambda: evaluate_segment_reclaim(
                ws, camera_id="cam_host", segment_index=0, take_id="take1"
            ),
        ):
            with pytest.raises(CodedValueError) as exc:
                fn()
            assert exc.value.code == "no_video"

    def test_path_containment_symlinks_missing_empty_size_and_sha_mismatch(
        self, tmp_path: Path
    ) -> None:
        ws = _make_workspace(tmp_path)
        ws_root = ws.path.parent
        _, sha, size = _write_seg(ws_root, "raw/segments/s0.mp4", b"valid-segment-bytes")
        (ws_root / "raw" / "segments" / "empty.mp4").write_bytes(b"")
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(b"outside")
        link = ws_root / "raw" / "segments" / "link.mp4"
        link.symlink_to(outside)

        def make_spec(exp_sha: str = sha, exp_bytes: int | None = None) -> VideoSegmentSpec:
            return VideoSegmentSpec(
                take_id="take1",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=exp_sha,
                expected_bytes=exp_bytes,
            )

        for bad_path in (outside, "../outside.mp4", "file:raw/segments/s0.mp4", link):
            with pytest.raises(CodedValueError) as exc:
                land_video_segment(ws, segment=make_spec(), segment_path=bad_path)
            assert exc.value.code == "invalid_path"

        with pytest.raises(CodedValueError) as missing_exc:
            land_video_segment(ws, segment=make_spec(), segment_path="raw/segments/missing.mp4")
        assert missing_exc.value.code == "missing_media"

        with pytest.raises(CodedValueError) as empty_exc:
            land_video_segment(ws, segment=make_spec(), segment_path="raw/segments/empty.mp4")
        assert empty_exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as size_bad:
            land_video_segment(
                ws, segment=make_spec(exp_bytes=size + 10), segment_path="raw/segments/s0.mp4"
            )
        assert size_bad.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as bool_bytes:
            land_video_segment(
                ws, segment=make_spec(exp_bytes=True), segment_path="raw/segments/s0.mp4"
            )
        assert bool_bytes.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as bad_hex:
            land_video_segment(
                ws, segment=make_spec(exp_sha="not-a-sha"), segment_path="raw/segments/s0.mp4"
            )
        assert bad_hex.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as mismatch:
            land_video_segment(
                ws, segment=make_spec(exp_sha="f" * 64), segment_path="raw/segments/s0.mp4"
            )
        assert mismatch.value.code == "sha256_mismatch"
        assert ws.project.timeline.cameras[0].media == []


class TestLandingContinuityAndUndo:
    def test_one_bad_segment_fails_only_its_own_take(self, tmp_path: Path) -> None:
        """A segment with no sync row blocks its own take, never another take (#6533)."""
        ws = _make_workspace(tmp_path)
        ws_root = ws.path.parent

        def spec(take: str, sha: str) -> VideoSegmentSpec:
            return VideoSegmentSpec(
                take_id=take,
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha,
            )

        _, sha_a, _ = _write_seg(ws_root, "raw/segments/a0.mp4", b"take-a-seg0")
        _, sha_b, _ = _write_seg(ws_root, "raw/segments/b0.mp4", b"take-b-seg0")
        land_video_segment(ws, segment=spec("take_a", sha_a), segment_path="raw/segments/a0.mp4")
        cam = ws.project.timeline.cameras[0]
        bad = next(m for m in cam.media if m.kind == "segment")
        bad.sync.clear()

        # Take B lands and audits although take A holds a broken segment.
        res_b = land_video_segment(
            ws, segment=spec("take_b", sha_b), segment_path="raw/segments/b0.mp4"
        )
        assert res_b.deduplicated is False
        audit_b = audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="take_b")
        assert [s.media_id for s in audit_b.spans] == [res_b.media_id]

        # Take A still fails closed on its own broken segment.
        with pytest.raises(CodedValueError, match="missing a sync row"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="take_a")

        # A segment whose take cannot be read is never silently left out:
        # it still fails closed, on the audit and on a new landing alike.
        bad.label = "not-json"
        with pytest.raises(CodedValueError, match="malformed landing metadata"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="take_b")
        _, sha_c, _ = _write_seg(ws_root, "raw/segments/c0.mp4", b"take-c-seg0")
        with pytest.raises(CodedValueError, match="malformed landing metadata"):
            land_video_segment(
                ws, segment=spec("take_c", sha_c), segment_path="raw/segments/c0.mp4"
            )

    def test_a_new_camera_is_added_only_for_its_own_segment_and_a_live_track(
        self, tmp_path: Path
    ) -> None:
        ws = _make_workspace(tmp_path)
        rel = "raw/segments/s0.mp4"
        _, sha, _ = _write_seg(ws.path.parent, rel, b"segment-bytes")

        def land(camera: Camera) -> LandVideoSegmentResult:
            spec = VideoSegmentSpec(
                take_id="take1",
                participant_id="p1",
                camera_id="cam_new",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha,
            )
            return land_video_segment(ws, segment=spec, segment_path=rel, new_camera=camera)

        def camera(cid: str, track: str) -> Camera:
            return Camera(id=cid, label="Host camera", follows_track_id=track)

        with pytest.raises(CodedValueError) as exc:
            land(camera("cam_other", "host"))
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(svc.SegmentCameraTakenError):
            land(camera("cam_new", "gone"))
        assert [c.id for c in ProjectWorkspace.open(ws.path).project.timeline.cameras] == [
            "cam_host"
        ]
        assert land(camera("cam_new", "host")).camera_id == "cam_new"
        with pytest.raises(svc.SegmentCameraTakenError):
            land(camera("cam_new", "host"))

    def test_two_people_in_one_undo_group_are_one_undo_step(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        for person in ("ann", "bo", "cy"):
            rel = f"raw/segments/{person}.mp4"
            _, sha, _ = _write_seg(ws.path.parent, rel, person.encode())
            spec = VideoSegmentSpec(
                take_id=f"s1/0/{person}",
                participant_id=person,
                camera_id=f"cam_{person}",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha,
            )
            land_video_segment(
                ws,
                segment=spec,
                segment_path=rel,
                new_camera=Camera(id=spec.camera_id, label=person, follows_track_id="host"),
                undo_group={"take": 0} if person != "cy" else None,
            )

        def undo() -> list[str]:
            with write_grant(WriteGrantKind.DISPATCHER):
                ws.undo()
            return [cam.id for cam in ws.project.timeline.cameras]

        assert undo() == ["cam_host", "cam_ann", "cam_bo"]
        assert undo() == ["cam_host"]

    def test_segment_take_id_reads_only_a_named_take(self) -> None:
        assert svc._segment_take_id('{"take_id": " t1 "}') == "t1"
        for raw in (None, "", "not-json", "[]", '{"take_id": ""}', '{"take_id": 3}'):
            assert svc._segment_take_id(raw) is None

    def test_multi_rung_landing_dedup_audit_conflicts_and_undo(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, extra_file_media=True)
        ws_root = ws.path.parent
        _, sha0, bytes0 = _write_seg(ws_root, "raw/segments/t1_0.mp4", b"seg0-4k-data")
        _, sha1, bytes1 = _write_seg(ws_root, "raw/segments/t1_1.mp4", b"seg1-1080p-data")
        _, sha2, bytes2 = _write_seg(ws_root, "raw/segments/t1_2.mp4", b"seg2-720p-gap")

        res0 = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_a",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=0,
                rung_id="4k",
                width=3840,
                height=2160,
                fps=29.97,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=sha0,
                expected_bytes=bytes0,
                ledger_anchors=(
                    _eng.SegmentLedgerAnchor(0.0, 0.25),
                    _eng.SegmentLedgerAnchor(0.0, 0.30),
                    _eng.SegmentLedgerAnchor(10.0, 10.35),
                ),
            ),
            segment_path="raw/segments/t1_0.mp4",
        )
        assert isinstance(res0, LandVideoSegmentResult)
        assert res0.deduplicated is False
        assert res0.sync_method == "ledger"
        assert res0.sync_confidence == 10.0
        assert res0.synced is True
        assert res0.relpath == "raw/segments/t1_0.mp4"
        assert project_invariant_violations(ws.project) == []

        # Re-landing identical segment is idempotent and deduplicates without mutation.
        res0_dup = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_a",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=0,
                rung_id="4k",
                width=3840,
                height=2160,
                fps=29.97,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=sha0,
                quick_fp=res0.quick_fp,
                ledger_anchors=(
                    _eng.SegmentLedgerAnchor(0.0, 0.25),
                    _eng.SegmentLedgerAnchor(10.0, 10.35),
                ),
            ),
            segment_path="raw/segments/t1_0.mp4",
        )
        assert res0_dup.deduplicated is True
        assert res0_dup.media_id == res0.media_id
        assert res0_dup.source_id == res0.source_id
        assert res0_dup.relpath == res0.relpath
        assert res0_dup.quick_fp == res0.quick_fp
        assert res0_dup.durable_bytes == res0.durable_bytes

        # Rung switch (4K -> 1080p) without ledger anchors maps session_clock -> timecode.
        res1 = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_a",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=1,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=300.0,
                duration_sec=240.0,
                sha256=sha1,
                expected_bytes=bytes1,
                lead_source_id="lead_audio",
            ),
            segment_path="raw/segments/t1_1.mp4",
            expected_segment_count=2,
        )
        assert res1.sync_method == "timecode"
        assert res1.continuity.rung_transition_count == 1
        assert res1.continuity.rung_sequence == ("4k", "1080p")
        assert res1.continuity.has_gaps is False
        assert project_invariant_violations(ws.project) == []

        # Out-of-sequence segment index 3 leaves segment 2 missing (skipped/backlog).
        res3 = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_a",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=3,
                rung_id="720p",
                width=1280,
                height=720,
                fps=30.0,
                start_session_sec=600.0,
                duration_sec=60.0,
                sha256=sha2,
                expected_bytes=bytes2,
            ),
            segment_path="raw/segments/t1_2.mp4",
            expected_segment_count=4,
        )
        assert res3.missing_segment_indices == (2,)
        assert res3.continuity.has_gaps is True
        assert res3.to_dict()["continuity"]["rung_sequence"] == ["4k", "1080p", "720p"]

        # Reload fresh from disk & audit continuity (ignoring extra kind="file" media).
        reopened = ProjectWorkspace.open(ws.path)
        # Verify real camera_frame resolution across Segment 0 (4K ledger) & Segment 1 (1080p session_clock):
        # Segment VideoStreamInfo.start_pts_sec is 0.0 and CameraSync.offset_sec maps session t -> local pts.
        st = SessionTimeline(reopened.project)
        f0 = st.camera_frame_at("cam_host", 0.25)
        f0_step = st.camera_frame_at("cam_host", 10.35)
        f1 = st.camera_frame_at("cam_host", 350.0)
        assert not isinstance(f0, type(None)) and getattr(f0, "media_id", None) == res0.media_id
        assert getattr(f0, "pts_sec", None) == pytest.approx(0.0)
        assert getattr(f0_step, "media_id", None) == res0.media_id
        assert getattr(f0_step, "pts_sec", None) == pytest.approx(10.0)
        assert getattr(f1, "media_id", None) == res1.media_id
        assert getattr(f1, "pts_sec", None) == pytest.approx(50.0)

        audit = audit_camera_segment_continuity(
            reopened, camera_id="cam_host", expected_segment_count=4, verify_disk=True
        )
        assert isinstance(audit, CameraContinuityAuditResult)
        assert audit.rung_transition_count == 2
        assert audit.missing_segment_indices == (2,)
        assert audit.total_playable_duration_sec == pytest.approx(600.0)
        assert audit.to_dict()["take_id"] == "take_a"

        # One Undo takes back every segment of the take, and Redo brings them all back.
        with write_grant(WriteGrantKind.DISPATCHER):
            reopened.undo()
        assert [m.kind for m in reopened.project.timeline.cameras[0].media].count("segment") == 0
        assert project_invariant_violations(reopened.project) == []
        with write_grant(WriteGrantKind.DISPATCHER):
            reopened.redo()
        after_redo = audit_camera_segment_continuity(reopened, camera_id="cam_host")
        assert len(after_redo.spans) == 3
        assert project_invariant_violations(reopened.project) == []

        # Conflicting SHA-256 on same segment_index raises conflict.
        _, other_sha, _ = _write_seg(ws_root, "raw/segments/other.mp4", b"different-seg1")
        with pytest.raises(CodedValueError) as conflict:
            land_video_segment(
                reopened,
                segment=VideoSegmentSpec(
                    take_id="take_a",
                    participant_id="p_host",
                    camera_id="cam_host",
                    segment_index=1,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=300.0,
                    duration_sec=100.0,
                    sha256=other_sha,
                ),
                segment_path="raw/segments/other.mp4",
            )
        assert conflict.value.code == "conflict"

    def test_lead_source_fallbacks_and_input_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Track media fallback (without clips) and fallback to first non-video source.
        ws = _make_workspace(tmp_path, with_clips=False, with_track_media=True)
        ws_root = ws.path.parent
        _, sha, _ = _write_seg(ws_root, "raw/segments/s0.mp4", b"seg0-bytes")
        spec = VideoSegmentSpec(
            take_id="t1",
            participant_id="p1",
            camera_id="cam_host",
            segment_index=0,
            rung_id="1080p",
            width=1920,
            height=1080,
            fps=30.0,
            start_session_sec=0.0,
            duration_sec=10.0,
            sha256=sha,
        )
        res = land_video_segment(ws, segment=spec, segment_path="raw/segments/s0.mp4")
        assert res.sync_method == "timecode"

        # Without track.media (and non-matching clip/track), still resolves fallback non-video source.
        ws_fb = _make_workspace(tmp_path / "fb", with_clips=False, with_track_media=False)
        ws_fb.project.timeline.tracks.append(
            Track(
                id="other_trk",
                label="Other",
                media=MediaAsset(path="raw/absent.wav", duration_sec=5.0),
            )
        )
        ws_fb.project.timeline.clips.append(
            Clip(
                id="c_other",
                track_id="other_trk",
                source_id="lead_audio",
                source_start=0.0,
                source_end=5.0,
                timeline_start=0.0,
            )
        )
        ws_fb.project.sources.append(
            SourceRecording(
                id="vid_clip_src",
                path="raw/base_cam.mp4",
                duration_sec=5.0,
                video=VideoStreamInfo(
                    codec="h264", width=640, height=480, fps_num=30, duration_sec=5.0
                ),
            )
        )
        ws_fb.project.timeline.clips.append(
            Clip(
                id="c_vid",
                track_id="host",
                source_id="vid_clip_src",
                source_start=0.0,
                source_end=5.0,
                timeline_start=5.0,
            )
        )
        ws_fb.project.timeline.cameras[0].follows_track_id = "missing_trk"
        assert (
            svc._resolve_lead_source_id(ws_fb.project, ws_fb.project.timeline.cameras[0], None)
            == "lead_audio"
        )
        ws_fb.project.timeline.cameras[0].follows_track_id = "host"
        ws_fb.project.timeline.clips[0].track_id = "host"
        # Put video clip first on host track so loop skips it (194->191) and picks audio clip.
        ws_fb.project.timeline.clips.reverse()
        assert (
            svc._resolve_lead_source_id(ws_fb.project, ws_fb.project.timeline.cameras[0], None)
            == "lead_audio"
        )
        ws_fb.project.timeline.clips.clear()

        many_anchors = [
            _eng.SegmentLedgerAnchor(float(i), float(i) + (0.5 if i % 2 else 0.1))
            for i in range(210)
        ]
        assert len(svc._sync_steps_from_anchors(many_anchors, 0.0)) == 200

        _, sha_fb, _ = _write_seg(ws_fb.path.parent, "raw/segments/s0.mp4", b"seg0-fb")
        res_fb = land_video_segment(
            ws_fb,
            segment=VideoSegmentSpec(
                take_id="t1",
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha_fb,
            ),
            segment_path="raw/segments/s0.mp4",
        )
        assert res_fb.deduplicated is False

        # Reject no-audio-source, bad lead_source_id, bad segment arg, bad codec, bad fps, bad camera.
        ws_no_audio = _make_workspace(
            tmp_path / "noaudio", with_clips=False, with_audio_sources=False, with_track_media=False
        )
        _, sha_na, _ = _write_seg(ws_no_audio.path.parent, "raw/segments/s0.mp4", b"no-audio")
        for bad_call in (
            lambda: land_video_segment(
                ws_no_audio,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha_na,
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(ws, segment="bad", segment_path="raw/segments/s0.mp4"),  # type: ignore[arg-type]
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                    codec="",
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=999.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=True,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="unknown_cam",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                    lead_source_id="  ",
                ),
                segment_path="raw/segments/s0.mp4",
            ),
            lambda: land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=0,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=0.0,
                    duration_sec=10.0,
                    sha256=sha,
                    lead_source_id="absent_lead",
                ),
                segment_path="raw/segments/s0.mp4",
            ),
        ):
            with pytest.raises(CodedValueError) as exc:
                bad_call()
            assert exc.value.code == "invalid_arguments"

        # Invariant violation inside persistence rolls back cleanly.
        monkeypatch.setattr(svc, "project_invariant_violations", lambda _p: ["bad invariant"])
        _, sha1, _ = _write_seg(ws_root, "raw/segments/s1.mp4", b"seg1-inv")
        with pytest.raises(CodedValueError, match="violated project invariants"):
            land_video_segment(
                ws,
                segment=VideoSegmentSpec(
                    take_id="t1",
                    participant_id="p1",
                    camera_id="cam_host",
                    segment_index=1,
                    rung_id="1080p",
                    width=1920,
                    height=1080,
                    fps=30.0,
                    start_session_sec=10.0,
                    duration_sec=10.0,
                    sha256=sha1,
                ),
                segment_path="raw/segments/s1.mp4",
            )


class TestContinuityAuditAndReclaim:
    def test_continuity_audit_errors_and_metadata_validation(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        ws_root = ws.path.parent
        _, sha_a, _ = _write_seg(ws_root, "raw/segments/a0.mp4", b"take-a-0")
        _, sha_b, _ = _write_seg(ws_root, "raw/segments/b0.mp4", b"take-b-0")

        with pytest.raises(CodedValueError, match="verify_disk must be a bool"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", verify_disk="yes")  # type: ignore[arg-type]

        with pytest.raises(CodedValueError, match="no landed segments"):
            audit_camera_segment_continuity(ws, camera_id="cam_host")

        with pytest.raises(CodedValueError, match="take_id must be"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id=" ")

        land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_a",
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha_a,
            ),
            segment_path="raw/segments/a0.mp4",
        )
        land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_b",
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha_b,
            ),
            segment_path="raw/segments/b0.mp4",
        )

        # Ambiguous without take_id when multiple takes exist; succeeds with explicit take_id.
        with pytest.raises(CodedValueError, match="multiple takes"):
            audit_camera_segment_continuity(ws, camera_id="cam_host")
        with pytest.raises(CodedValueError, match="no landed segments for take"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="take_c")

        audit_b = audit_camera_segment_continuity(
            ws, camera_id="cam_host", take_id="take_b", verify_disk=True
        )
        assert audit_b.take_id == "take_b"

        # Tampering bytes on disk trips sha256_mismatch; removing trips missing_media.
        (ws_root / "raw" / "segments" / "b0.mp4").write_bytes(b"corrupted")
        with pytest.raises(CodedValueError) as bad_disk:
            audit_camera_segment_continuity(
                ws, camera_id="cam_host", take_id="take_b", verify_disk=True
            )
        assert bad_disk.value.code == "sha256_mismatch"

        (ws_root / "raw" / "segments" / "b0.mp4").unlink()
        with pytest.raises(CodedValueError) as gone_disk:
            audit_camera_segment_continuity(
                ws, camera_id="cam_host", take_id="take_b", verify_disk=True
            )
        assert gone_disk.value.code == "missing_media"

    def test_decode_segment_meta_and_project_corruption_guards(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        for bad_raw in (
            None,
            "",
            "not-json",
            "[]",
            '{"v":2}',
            '{"v":1,"segment_index":true}',
            '{"v":1,"segment_index":0,"take_id":""}',
            '{"v":1,"segment_index":0,"take_id":"t","participant_id":"p","rung_id":"4k","sync_method":"bad"}',
            '{"v":1,"segment_index":0,"take_id":"t","participant_id":"p","rung_id":"4k","sync_method":"ledger","anchors":"bad"}',
            '{"v":1,"segment_index":0,"take_id":"t","participant_id":"p","rung_id":"4k","sync_method":"ledger","anchors":[[0.0]]}',
            '{"v":1,"segment_index":0,"take_id":"t","participant_id":"p","rung_id":"4k","sync_method":"ledger","anchors":[],"start_session_sec":-1.0,"sync_offset_sec":0.0,"sync_confidence":3.0}',
            '{"v":1,"segment_index":0,"take_id":"t","participant_id":"p","rung_id":"4k","sync_method":"ledger","anchors":[],"start_session_sec":true,"sync_offset_sec":0.0,"sync_confidence":3.0}',
        ):
            with pytest.raises(CodedValueError):
                svc._decode_segment_meta(bad_raw, "m1")

        # Corrupted source/storage/sync rows inside a CameraMedia segment fail closed.
        ws_root = ws.path.parent
        _, sha, _ = _write_seg(ws_root, "raw/segments/s0.mp4", b"seg0")
        land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="t1",
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=10.0,
                sha256=sha,
            ),
            segment_path="raw/segments/s0.mp4",
        )
        cam = ws.project.timeline.cameras[0]
        media = cam.media[0]
        media.sync.clear()
        with pytest.raises(CodedValueError, match="missing a sync row"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="t1")

        src = ws.project.source_by_id(media.source_id)
        assert src is not None and src.storage is not None
        src.storage.sha256 = None
        with pytest.raises(CodedValueError, match="missing sha256"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="t1")

        src.video = None
        with pytest.raises(CodedValueError, match="missing video source"):
            audit_camera_segment_continuity(ws, camera_id="cam_host", take_id="t1")

    def test_evaluate_segment_reclaim_fail_closed_and_verified(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path, extra_file_media=True)
        ws_root = ws.path.parent
        seg_file, sha0, bytes0 = _write_seg(ws_root, "raw/segments/r0.mp4", b"reclaim-seg0")

        # Parameter guards
        for fn in (
            lambda: evaluate_segment_reclaim(
                ws,
                camera_id="cam_host",
                segment_index=0,
                take_id="t1",
                reclaim="bad",  # type: ignore[arg-type]
            ),
            lambda: evaluate_segment_reclaim(
                ws,
                camera_id="cam_host",
                segment_index=0,
                take_id="t1",
                reclaim=SegmentReclaimRequest(verify_disk_sha256="yes"),  # type: ignore[arg-type]
            ),
            lambda: evaluate_segment_reclaim(ws, camera_id="cam_host", segment_index=0, take_id=""),
            lambda: evaluate_segment_reclaim(
                ws, camera_id="cam_host", segment_index=True, take_id="t1"
            ),
        ):
            with pytest.raises(CodedValueError) as exc:
                fn()
            assert exc.value.code == "invalid_arguments"

        # 1. Segment never landed in project -> fail-closed
        unlanded = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True, durable_bytes=bytes0),
        )
        assert isinstance(unlanded, SegmentReclaimEvaluationResult)
        assert unlanded.reclaimable is False
        assert unlanded.host_landed is False
        assert set(unlanded.blocking_reasons) == {
            "not_host_landed",
            "sha256_unverified",
            "missing_landed_media_id",
            "sync_row_missing",
        }

        # 2. Land segment properly
        res = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="t1",
                participant_id="p1",
                camera_id="cam_host",
                segment_index=0,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=30.0,
                start_session_sec=0.0,
                duration_sec=300.0,
                sha256=sha0,
            ),
            segment_path="raw/segments/r0.mp4",
        )

        # Missing file_ack_received -> blocked
        no_ack = evaluate_segment_reclaim(ws, camera_id="cam_host", segment_index=0, take_id="t1")
        assert no_ack.reclaimable is False
        assert no_ack.blocking_reasons == ("missing_file_ack",)

        # Active capture -> blocked
        active = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True, is_active_capture=True),
        )
        assert active.reclaimable is False
        assert "active_capture_segment" in active.blocking_reasons

        # Already reclaimed -> idempotent 0 bytes, no errors
        done = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True, already_reclaimed=True),
        )
        assert done.reclaimable is False
        assert done.reclaimable_bytes == 0
        assert done.blocking_reasons == ()

        # Genuine two-gate verified -> reclaimable!
        ok = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True),
        )
        assert ok.reclaimable is True
        assert ok.reclaimable_bytes == bytes0
        assert ok.landed_media_id == res.media_id
        assert ok.sha256_verified is True
        assert ok.sync_row_recorded is True
        assert ok.to_dict()["reclaimable_bytes"] == bytes0

        # Non-disk mode & unsynced row
        seg_media = next(m for m in ws.project.timeline.cameras[0].media if m.kind == "segment")
        orig_sync = list(seg_media.sync)
        seg_media.sync = [
            CameraSync(
                id="sync_unsynced",
                lead_source_id="lead_audio",
                offset_sec=0.0,
                method="timecode",
                confidence=1.0,
                confirmed=False,
            )
        ]
        unsynced = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True, verify_disk_sha256=False),
        )
        assert unsynced.reclaimable is False
        assert unsynced.blocking_reasons == ("sync_row_missing",)
        seg_media.sync = orig_sync

        # Corrupted / missing / escaped disk file blocks reclaim via sha256_unverified
        seg_file.write_bytes(b"corrupted-on-disk")
        corrupt = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True),
        )
        assert corrupt.reclaimable is False
        assert corrupt.blocking_reasons == ("sha256_unverified",)

        seg_file.unlink()
        missing = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True),
        )
        assert missing.reclaimable is False
        assert missing.blocking_reasons == ("sha256_unverified",)

        src = ws.project.source_by_id(seg_media.source_id)
        assert src is not None and src.storage is not None
        orig_path = src.path
        src.path = "../outside.mp4"
        bad_path = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True),
        )
        assert bad_path.reclaimable is False
        assert bad_path.blocking_reasons == ("sha256_unverified",)

        # Querying another segment index when segment 0 is present also returns not_host_landed.
        other_idx = evaluate_segment_reclaim(
            ws, camera_id="cam_host", segment_index=99, take_id="t1"
        )
        assert other_idx.host_landed is False
        assert "not_host_landed" in other_idx.blocking_reasons

        # Caller durable_bytes mismatch against persisted size_bytes fails closed as sha256_unverified.
        size_mismatch = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(
                file_ack_received=True, durable_bytes=bytes0 + 1, verify_disk_sha256=False
            ),
        )
        assert size_mismatch.reclaimable is False
        assert size_mismatch.blocking_reasons == ("sha256_unverified",)

        # Bad hex format in persisted storage.sha256 fails closed even when verify_disk_sha256=False.
        src.path = orig_path
        src.storage.sha256 = "not-a-sha"
        bad_hex = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True, verify_disk_sha256=False),
        )
        assert bad_hex.reclaimable is False
        assert bad_hex.blocking_reasons == ("sha256_unverified",)

        src.storage.sha256 = None
        no_sha = evaluate_segment_reclaim(
            ws,
            camera_id="cam_host",
            segment_index=0,
            take_id="t1",
            reclaim=SegmentReclaimRequest(file_ack_received=True),
        )
        assert no_sha.reclaimable is False
        assert no_sha.blocking_reasons == ("sha256_unverified",)


def test_land_video_segment_probes_real_rotated_mp4_metadata(tmp_path: Path) -> None:
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    probe = probe_video_encoder_tier(eng)
    if probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    encoder = probe.encoder or "libopenh264"

    ws = _make_workspace(tmp_path)
    seg_path = ws.path.parent / "raw/segments/rot90.mp4"
    seg_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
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
            "color=c=navy:s=320x240:r=15:d=0.5",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(seg_path),
        ],
        check=True,
        timeout=30,
    )
    meta = parse_video_probe_payload(eng.probe_video_json(seg_path))
    assert meta.rotation_deg == 90

    raw_bytes = seg_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    res = land_video_segment(
        ws,
        segment=VideoSegmentSpec(
            take_id="take_rot",
            participant_id="p_host",
            camera_id="cam_host",
            segment_index=0,
            rung_id="1080p",
            width=1920,
            height=1080,
            fps=30.0,
            start_session_sec=0.0,
            duration_sec=0.5,
            sha256=sha,
            codec="vp9",
            expected_bytes=len(raw_bytes),
        ),
        segment_path=seg_path,
    )
    src = ws.project.source_by_id(res.source_id)
    assert src is not None and src.video is not None
    assert src.video.rotation == 90
    assert src.video.codec == "h264"
    assert src.video.width == 320
    assert src.video.height == 240
    assert src.video.pix_fmt == "yuv420p"
    assert src.video.fps_num == 15 and src.video.fps_den == 1
    assert src.video.duration_sec == 0.5
    assert src.video.frame_count is not None and src.video.frame_count >= 5
    assert res.continuity.spans[0].width == 320
    assert res.continuity.spans[0].height == 240
    assert res.continuity.spans[0].fps == 15.0
    assert res.continuity == audit_camera_segment_continuity(
        ws, camera_id="cam_host", take_id="take_rot"
    )
    assert project_invariant_violations(ProjectWorkspace.open(ws.path).project) == []


def test_land_video_segment_probe_fallback_and_dedup_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    ws = _make_workspace(tmp_path)
    seg0_path, sha0, bytes0 = _write_seg(
        ws.path.parent, "raw/segments/s0.mp4", b"synthetic-bytes-0"
    )
    res0 = land_video_segment(
        ws,
        segment=VideoSegmentSpec(
            take_id="take_fb",
            participant_id="p_host",
            camera_id="cam_host",
            segment_index=0,
            rung_id="720p",
            width=1280,
            height=720,
            fps=24.0,
            start_session_sec=0.0,
            duration_sec=4.0,
            sha256=sha0,
            codec="h264",
            expected_bytes=bytes0,
        ),
        segment_path=seg0_path,
    )
    src0 = ws.project.source_by_id(res0.source_id)
    assert src0 is not None and src0.video is not None
    assert src0.video.width == 1280 and src0.video.height == 720
    assert src0.video.rotation == 0 and src0.video.fps_num == 24

    def _no_ffprobe() -> FFmpegEngine:
        raise FFmpegPairResolutionError("ffprobe unavailable")

    monkeypatch.setattr(svc, "FFmpegEngine", _no_ffprobe)
    seg1_path, sha1, bytes1 = _write_seg(
        ws.path.parent, "raw/segments/s1.mp4", b"synthetic-bytes-1"
    )
    res1 = land_video_segment(
        ws,
        segment=VideoSegmentSpec(
            take_id="take_fb",
            participant_id="p_host",
            camera_id="cam_host",
            segment_index=1,
            rung_id="720p",
            width=1280,
            height=720,
            fps=24.0,
            start_session_sec=4.0,
            duration_sec=4.0,
            sha256=sha1,
            codec="hevc",
            expected_bytes=bytes1,
        ),
        segment_path=seg1_path,
    )
    src1 = ws.project.source_by_id(res1.source_id)
    assert src1 is not None and src1.video is not None
    assert src1.video.codec == "hevc" and src1.video.width == 1280

    # Deduplicated re-landing skips FFprobe entirely.
    def _must_not_probe() -> FFmpegEngine:
        raise AssertionError("FFprobe must not be called on deduplicated re-landing")

    monkeypatch.setattr(svc, "FFmpegEngine", _must_not_probe)
    dedup_res = land_video_segment(
        ws,
        segment=VideoSegmentSpec(
            take_id="take_fb",
            participant_id="p_host",
            camera_id="cam_host",
            segment_index=1,
            rung_id="720p",
            width=1280,
            height=720,
            fps=24.0,
            start_session_sec=4.0,
            duration_sec=4.0,
            sha256=sha1,
            codec="hevc",
            expected_bytes=bytes1,
        ),
        segment_path=seg1_path,
    )
    assert dedup_res.deduplicated is True


def test_land_video_segment_constant_fractional_fps_has_no_false_rung_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path)

    class _FakeProbeEngine:
        def probe_video_json(self, _path: Path) -> dict[str, object]:
            return {
                "format": {"duration": "4.0"},
                "streams": [
                    {
                        "index": 0,
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1920,
                        "height": 1080,
                        "r_frame_rate": "30000/1001",
                        "avg_frame_rate": "30000/1001",
                        "pix_fmt": "yuv420p",
                        "nb_frames": "120",
                    }
                ],
            }

    monkeypatch.setattr(svc, "FFmpegEngine", _FakeProbeEngine)

    for idx in (0, 1):
        seg_path, sha, nbytes = _write_seg(
            ws.path.parent, f"raw/segments/ntsc_{idx}.mp4", f"ntsc-bytes-{idx}".encode()
        )
        res = land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_ntsc",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=idx,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=29.97,
                start_session_sec=float(idx * 4),
                duration_sec=4.0,
                sha256=sha,
                expected_bytes=nbytes,
            ),
            segment_path=seg_path,
        )
    assert res.continuity.rung_transition_count == 0
    assert all(not span.is_rung_transition for span in res.continuity.spans)

    # Overlapping next segment must fail BEFORE persisting to project or wedging continuity audit.
    sources_before = len(ws.project.sources)
    cam_media_before = len(ws.project.timeline.cameras[0].media)
    bad_seg, bad_sha, bad_bytes = _write_seg(
        ws.path.parent, "raw/segments/ntsc_overlap.mp4", b"ntsc-bytes-overlap"
    )
    with pytest.raises(CodedValueError) as exc_overlap:
        land_video_segment(
            ws,
            segment=VideoSegmentSpec(
                take_id="take_ntsc",
                participant_id="p_host",
                camera_id="cam_host",
                segment_index=2,
                rung_id="1080p",
                width=1920,
                height=1080,
                fps=29.97,
                start_session_sec=6.0,
                duration_sec=4.0,
                sha256=bad_sha,
                expected_bytes=bad_bytes,
            ),
            segment_path=bad_seg,
        )
    assert exc_overlap.value.code == "conflict"
    assert len(ws.project.sources) == sources_before
    assert len(ws.project.timeline.cameras[0].media) == cam_media_before
    reloaded = ProjectWorkspace.open(ws.path)
    assert len(reloaded.project.sources) == sources_before
    audit_after = audit_camera_segment_continuity(
        reloaded, camera_id="cam_host", take_id="take_ntsc"
    )
    assert len(audit_after.spans) == 2
