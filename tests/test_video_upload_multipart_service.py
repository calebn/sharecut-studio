"""Service tests for multipart video upload presign, streamed complete-and-land, and abort (#6446)."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.fake_s3_server import MIB, FakeS3Server, put_url

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.models import (
    Camera,
    Clip,
    EpisodeProject,
    FrameBox,
    SourceRecording,
    Track,
    load_project,
    record_artifacts_dir,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import (
    DownloadHashMismatch,
    DownloadPaused,
    VideoSegmentSpec,
    streamed_download,
)
from podcast_mcp.services.record import (
    VIDEO_PART_BYTES,
    PresignedVideoPartsResult,
    RecordUploadError,
    VideoMultipartSegmentTarget,
    abort_video_multipart,
    complete_and_land_video_multipart,
    plan_video_multipart,
    presign_video_multipart_parts,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.object_store import MultipartPart, part_checksum_b64, upload_part_headers

_GIB = 1024**3
_SESSION = "rec_sess_6446"
_PID = "p_host"


def _make_video_workspace(tmp_path: Path) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep", name="VID-05 Multipart Ep")
    ws_root = ws.path.parent
    (ws_root / "raw").mkdir(parents=True, exist_ok=True)
    (ws_root / "raw" / "lead.wav").write_bytes(b"RIFF-lead-wav")

    def seed(project: EpisodeProject) -> None:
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
        project.timeline.tracks.append(
            Track(
                id="host",
                label="Host",
                speaker="Host",
                media=MediaAsset(path="raw/lead.wav", duration_sec=600.0),
            )
        )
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
        project.timeline.cameras.append(
            Camera(
                id="cam_host",
                label="Host Camera",
                follows_track_id="host",
                framing_default=FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0),
            )
        )

    submit_system_mutation(ws, "seed video workspace", seed, client_id="test:6446")
    return ws


def _sample_mp4_bytes(tmp_path: Path) -> bytes | None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        return None
    probe = probe_video_encoder_tier(eng)
    if probe.tier == "none":
        return None
    encoder = probe.encoder or "libopenh264"
    out = tmp_path / "fixture.mp4"
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=15:d=0.5",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
        timeout=30,
    )
    return out.read_bytes()


def _spec_for(
    *,
    sha256: str,
    declared_bytes: int,
    segment_index: int = 0,
    start_session_sec: float = 0.0,
    duration_sec: float = 30.0,
    take_id: str = "take-000",
) -> VideoSegmentSpec:
    return VideoSegmentSpec(
        take_id=take_id,
        participant_id=_PID,
        camera_id="cam_host",
        segment_index=segment_index,
        rung_id="1080p",
        width=1920,
        height=1080,
        fps=30.0,
        start_session_sec=start_session_sec,
        duration_sec=duration_sec,
        sha256=sha256,
        expected_bytes=declared_bytes,
    )


def test_end_to_end_real_mp4_plan_presign_land_and_post_ack_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mp4_bytes = _sample_mp4_bytes(tmp_path)
    if mp4_bytes is None:
        pytest.skip("FFmpeg/H.264 encoder unavailable")

    ws = _make_video_workspace(tmp_path)
    sha = hashlib.sha256(mp4_bytes).hexdigest()
    target = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha, len(mp4_bytes))

    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(mp4_bytes), _GIB, sha)
        digest_b64 = part_checksum_b64(plan.checksum, mp4_bytes)
        presigned = presign_video_multipart_parts(
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[1],
            part_digests_b64={1: digest_b64},
            checksum=plan.checksum,
        )
        assert isinstance(presigned, PresignedVideoPartsResult)
        assert presigned.uploaded_parts == ()
        assert len(presigned.presigned_parts) == 1
        part_req = presigned.presigned_parts[0]
        assert part_req.content_length == len(mp4_bytes)
        assert (
            put_url(part_req.url, mp4_bytes, upload_part_headers(checksum_sha256_b64=digest_b64))
            == 200
        )

        import podcast_mcp.services.record.video_upload_multipart as mod

        events: list[str] = []
        real_land = mod.land_video_segment
        real_delete = client.delete_object

        def tracked_land(*args: Any, **kwargs: Any) -> Any:
            events.append("land_start")
            assert client.head_object(plan.object_key) is not None
            res = real_land(*args, **kwargs)
            events.append("land_done")
            return res

        def tracked_delete(key: str) -> None:
            events.append("delete")
            real_delete(key)

        monkeypatch.setattr(mod, "land_video_segment", tracked_land)
        monkeypatch.setattr(client, "delete_object", tracked_delete)

        landed = complete_and_land_video_multipart(
            ws,
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            parts=client.list_parts(plan.object_key, plan.upload_id),
            segment=_spec_for(sha256=sha, declared_bytes=len(mp4_bytes), duration_sec=0.5),
        )
        assert events == ["land_start", "land_done", "delete"]
        assert client.head_object(plan.object_key) is None
        assert landed.durable_bytes == len(mp4_bytes)
        assert landed.sha256 == sha
        proj = load_project(ws.path)
        src = proj.source_by_id(landed.source_id)
        assert src is not None and src.video is not None
        assert src.video.width == 320 and src.video.height == 240
        assert (ws.path.parent / landed.relpath).is_file()
        staging_dir = record_artifacts_dir(ws.project.workspace_dir) / "video_direct_staging"
        assert not staging_dir.exists() or list(staging_dir.iterdir()) == []


def test_multipart_resume_skips_uploaded_parts_and_supports_minio_md5(tmp_path: Path) -> None:
    ws = _make_video_workspace(tmp_path)
    part1 = b"A" * VIDEO_PART_BYTES
    part2 = b"B" * 512
    full = part1 + part2
    sha = hashlib.sha256(full).hexdigest()
    target = VideoMultipartSegmentTarget(_SESSION, _PID, 1, 0, sha, len(full))

    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 1, 0, len(full), _GIB, sha)
        assert plan.part_count == 2
        d1 = part_checksum_b64("sha256", part1)
        d2 = part_checksum_b64("sha256", part2)
        first = presign_video_multipart_parts(
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[1, 2],
            part_digests_b64={1: d1, 2: d2},
        )
        assert [p.part_number for p in first.presigned_parts] == [1, 2]
        assert (
            put_url(
                first.presigned_parts[0].url, part1, upload_part_headers(checksum_sha256_b64=d1)
            )
            == 200
        )

        # Resume only presigns missing part 2 and returns uploaded part 1.
        resumed = presign_video_multipart_parts(
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[1, 2],
            part_digests_b64={2: d2},
        )
        assert [p.part_number for p in resumed.uploaded_parts] == [1]
        assert [p.part_number for p in resumed.presigned_parts] == [2]
        assert resumed.presigned_parts[0].content_length == len(part2)
        assert (
            put_url(
                resumed.presigned_parts[0].url, part2, upload_part_headers(checksum_sha256_b64=d2)
            )
            == 200
        )

        landed = complete_and_land_video_multipart(
            ws,
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            parts=client.list_parts(plan.object_key, plan.upload_id),
            segment=_spec_for(sha256=sha, declared_bytes=len(full), take_id="take-001"),
        )
        assert landed.durable_bytes == len(full)
        assert landed.sha256 == sha
        assert client.head_object(plan.object_key) is None

    with FakeS3Server("minio") as minio_server:
        minio_client = minio_server.client()
        small = b"M" * (6 * MIB)
        msha = hashlib.sha256(small).hexdigest()
        mtarget = VideoMultipartSegmentTarget(_SESSION, _PID, 2, 0, msha, len(small))
        mplan = plan_video_multipart(minio_client, _SESSION, _PID, 2, 0, len(small), _GIB, msha)
        assert mplan.checksum == "md5"
        md5_b64 = part_checksum_b64("md5", small)
        mpresigned = presign_video_multipart_parts(
            minio_client,
            target=mtarget,
            object_key=mplan.object_key,
            upload_id=mplan.upload_id,
            part_numbers=[1],
            part_digests_b64={1: md5_b64},
        )
        assert mpresigned.checksum == "md5"
        assert (
            put_url(
                mpresigned.presigned_parts[0].url,
                small,
                upload_part_headers(content_md5_b64=md5_b64),
            )
            == 200
        )


def test_disk_full_preserves_staged_object_and_project_then_resume_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_video_workspace(tmp_path)
    payload = b"video-bytes-disk-full-check" * 20
    sha = hashlib.sha256(payload).hexdigest()
    target = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha, len(payload))

    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(payload), _GIB, sha)
        d1 = part_checksum_b64(plan.checksum, payload)
        presigned = presign_video_multipart_parts(
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[1],
            part_digests_b64={1: d1},
            checksum=plan.checksum,
        )
        assert (
            put_url(
                presigned.presigned_parts[0].url,
                payload,
                upload_part_headers(checksum_sha256_b64=d1),
            )
            == 200
        )
        client.complete(
            plan.object_key,
            plan.upload_id,
            client.list_parts(plan.object_key, plan.upload_id),
            expected_size=len(payload),
        )
        before_proj = load_project(ws.path).model_dump(mode="json")

        monkeypatch.setattr(
            streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=0)
        )
        with pytest.raises(DownloadPaused):
            complete_and_land_video_multipart(
                ws,
                client,
                target=target,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
                parts=(),
                segment=_spec_for(sha256=sha, declared_bytes=len(payload)),
                complete_upload=False,
            )
        assert client.head_object(plan.object_key) is not None
        assert load_project(ws.path).model_dump(mode="json") == before_proj
        assert not (ws.path.parent / "media" / "video_segments").exists()

        monkeypatch.setattr(
            streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1 << 40)
        )
        landed = complete_and_land_video_multipart(
            ws,
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            parts=(),
            segment=_spec_for(sha256=sha, declared_bytes=len(payload)),
            complete_upload=False,
        )
        assert landed.durable_bytes == len(payload)
        assert client.head_object(plan.object_key) is None


def test_checksum_mismatch_deletes_corrupt_staged_object_without_landing(tmp_path: Path) -> None:
    ws = _make_video_workspace(tmp_path)
    corrupt = b"corrupt-payload" * 30
    claimed_sha = "f" * 64
    target = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, claimed_sha, len(corrupt))

    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(corrupt), _GIB, claimed_sha)
        d1 = part_checksum_b64(plan.checksum, corrupt)
        presigned = presign_video_multipart_parts(
            client,
            target=target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[1],
            part_digests_b64={1: d1},
            checksum=plan.checksum,
        )
        assert (
            put_url(
                presigned.presigned_parts[0].url,
                corrupt,
                upload_part_headers(checksum_sha256_b64=d1),
            )
            == 200
        )
        before_proj = load_project(ws.path).model_dump(mode="json")

        with pytest.raises(DownloadHashMismatch):
            complete_and_land_video_multipart(
                ws,
                client,
                target=target,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
                parts=client.list_parts(plan.object_key, plan.upload_id),
                segment=_spec_for(sha256=claimed_sha, declared_bytes=len(corrupt)),
            )
        assert client.head_object(plan.object_key) is None
        assert load_project(ws.path).model_dump(mode="json") == before_proj
        assert not (ws.path.parent / "media" / "video_segments").exists()


def test_overlap_rejection_inside_ack_preserves_staged_object_and_unlinks_orphan(
    tmp_path: Path,
) -> None:
    ws = _make_video_workspace(tmp_path)
    seg0 = b"seg0-bytes" * 40
    seg1 = b"seg1-bytes" * 40
    sha0 = hashlib.sha256(seg0).hexdigest()
    sha1 = hashlib.sha256(seg1).hexdigest()

    with FakeS3Server("s3") as server:
        client = server.client()
        p0 = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(seg0), _GIB, sha0)
        d0 = part_checksum_b64(p0.checksum, seg0)
        u0 = presign_video_multipart_parts(
            client,
            target=VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha0, len(seg0)),
            object_key=p0.object_key,
            upload_id=p0.upload_id,
            part_numbers=[1],
            part_digests_b64={1: d0},
            checksum=p0.checksum,
        )
        assert (
            put_url(u0.presigned_parts[0].url, seg0, upload_part_headers(checksum_sha256_b64=d0))
            == 200
        )
        complete_and_land_video_multipart(
            ws,
            client,
            target=VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha0, len(seg0)),
            object_key=p0.object_key,
            upload_id=p0.upload_id,
            parts=client.list_parts(p0.object_key, p0.upload_id),
            segment=_spec_for(
                sha256=sha0, declared_bytes=len(seg0), segment_index=0, start_session_sec=0.0
            ),
        )

        p1 = plan_video_multipart(client, _SESSION, _PID, 0, 1, len(seg1), _GIB, sha1)
        d1 = part_checksum_b64(p1.checksum, seg1)
        u1 = presign_video_multipart_parts(
            client,
            target=VideoMultipartSegmentTarget(_SESSION, _PID, 0, 1, sha1, len(seg1)),
            object_key=p1.object_key,
            upload_id=p1.upload_id,
            part_numbers=[1],
            part_digests_b64={1: d1},
            checksum=p1.checksum,
        )
        assert (
            put_url(u1.presigned_parts[0].url, seg1, upload_part_headers(checksum_sha256_b64=d1))
            == 200
        )
        before_overlap = load_project(ws.path).model_dump(mode="json")

        with pytest.raises(CodedValueError) as caught:
            complete_and_land_video_multipart(
                ws,
                client,
                target=VideoMultipartSegmentTarget(_SESSION, _PID, 0, 1, sha1, len(seg1)),
                object_key=p1.object_key,
                upload_id=p1.upload_id,
                parts=client.list_parts(p1.object_key, p1.upload_id),
                segment=_spec_for(
                    sha256=sha1, declared_bytes=len(seg1), segment_index=1, start_session_sec=10.0
                ),
            )
        assert caught.value.code == "conflict"
        assert client.head_object(p1.object_key) is not None
        assert load_project(ws.path).model_dump(mode="json") == before_overlap
        seg1_path = (
            ws.path.parent / "media" / "video_segments" / _SESSION / _PID / "take-0-seg-1.mp4"
        )
        assert not seg1_path.exists()


def test_cross_participant_key_tampering_validation_and_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_video_workspace(tmp_path)
    sha = "a" * 64
    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, 1024, _GIB, sha)
        presign_calls: list[Any] = []
        complete_calls: list[Any] = []
        abort_calls: list[Any] = []
        real_abort = client.abort

        monkeypatch.setattr(client, "presign_upload_part", lambda *a, **kw: presign_calls.append(a))
        monkeypatch.setattr(client, "complete", lambda *a, **kw: complete_calls.append(a))
        monkeypatch.setattr(client, "abort", lambda *a, **kw: abort_calls.append(a))

        other_target = VideoMultipartSegmentTarget(_SESSION, "p_guest", 0, 0, sha, 1024)
        with pytest.raises(RecordUploadError, match="object key"):
            presign_video_multipart_parts(
                client,
                target=other_target,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
                part_numbers=[1],
                part_digests_b64={1: "d"},
            )
        with pytest.raises(RecordUploadError, match="object key"):
            complete_and_land_video_multipart(
                ws,
                client,
                target=other_target,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
                parts=[MultipartPart(1, 1024, '"e"')],
                segment=_spec_for(sha256=sha, declared_bytes=1024),
            )
        with pytest.raises(RecordUploadError, match="object key"):
            abort_video_multipart(
                client,
                session_id=_SESSION,
                participant_id="p_guest",
                take_index=0,
                segment_index=0,
                sha256=sha,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
            )
        with pytest.raises(RecordUploadError, match=r"outside 1\.\.1"):
            presign_video_multipart_parts(
                client,
                target=VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha, 1024),
                object_key=plan.object_key,
                upload_id=plan.upload_id,
                part_numbers=[2],
                part_digests_b64={2: "d"},
            )
        assert presign_calls == []
        assert complete_calls == []
        assert abort_calls == []

        monkeypatch.setattr(client, "abort", real_abort)
        abort_video_multipart(
            client,
            session_id=_SESSION,
            participant_id=_PID,
            take_index=0,
            segment_index=0,
            sha256=sha,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
        )
        assert server.open_uploads() == []
