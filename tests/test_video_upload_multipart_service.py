"""Service tests for multipart video upload presign, complete, safe staging, and abort (#6446, #6040)."""

from __future__ import annotations

import errno
import hashlib
import os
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
    DownloadBusy,
    DownloadCancelled,
    DownloadHashMismatch,
    DownloadPaused,
    VideoSegmentSpec,
    land_video_segment,
    streamed_download,
)
from podcast_mcp.services.record import (
    VIDEO_PART_BYTES,
    PresignedVideoPartsResult,
    RecordUploadError,
    StagedVideoSegment,
    VideoMultipartSegmentTarget,
    abort_video_multipart,
    complete_video_multipart,
    plan_video_multipart,
    presign_video_multipart_parts,
    stage_video_segment,
    video_segment_object_key,
)
from podcast_mcp.services.record import video_upload_multipart as multipart
from podcast_mcp.services.record.video_upload_multipart import (
    VideoUploadReadiness,
    purge_video_segment_files,
    sweep_video_staging,
    video_staging_path,
    video_upload_ready,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.object_store import (
    MultipartPart,
    MultipartPartSizeError,
    MultipartUploadGoneError,
    part_checksum_b64,
    upload_part_headers,
)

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
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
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


def _stage_and_land(
    ws: ProjectWorkspace,
    client: Any,
    target: VideoMultipartSegmentTarget,
    object_key: str,
    segment: VideoSegmentSpec,
) -> tuple[StagedVideoSegment, Any]:
    landed: list[Any] = []

    def on_staged(staged: StagedVideoSegment) -> None:
        landed.append(
            land_video_segment(
                ws,
                segment=segment,
                segment_path=staged.relpath,
                expected_segment_count=None,
            )
        )

    staged = stage_video_segment(
        ws.path.parent, client, target=target, object_key=object_key, on_staged=on_staged
    )
    return staged, landed[0]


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
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(mp4_bytes), sha)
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

        events: list[str] = []
        real_delete = client.delete_object

        def tracked_land(*args: Any, **kwargs: Any) -> Any:
            events.append("land_start")
            assert client.head_object(plan.object_key) is not None
            res = land_video_segment(*args, **kwargs)
            events.append("land_done")
            return res

        def tracked_delete(key: str) -> None:
            events.append("delete")
            real_delete(key)

        monkeypatch.setattr(client, "delete_object", tracked_delete)
        complete_video_multipart(
            client, target=target, object_key=plan.object_key, upload_id=plan.upload_id
        )
        segment = _spec_for(sha256=sha, declared_bytes=len(mp4_bytes), duration_sec=0.5)

        def on_staged(staged: StagedVideoSegment) -> None:
            landed_out.append(
                tracked_land(
                    ws, segment=segment, segment_path=staged.relpath, expected_segment_count=None
                )
            )

        landed_out: list[Any] = []
        staged = stage_video_segment(
            ws.path.parent,
            client,
            target=target,
            object_key=plan.object_key,
            on_staged=on_staged,
        )
        landed = landed_out[0]
        assert staged.reused is False
        assert staged.size == len(mp4_bytes) and staged.sha256 == sha
        assert staged.relpath == (
            f"media/video_segments/{_SESSION}/{_PID}/take-0-seg-0-{sha[:16]}.mp4"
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
        plan = plan_video_multipart(client, _SESSION, _PID, 1, 0, len(full), sha)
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

        complete_video_multipart(
            client, target=target, object_key=plan.object_key, upload_id=plan.upload_id
        )
        _staged, landed = _stage_and_land(
            ws,
            client,
            target,
            plan.object_key,
            _spec_for(sha256=sha, declared_bytes=len(full), take_id="take-001"),
        )
        assert landed.durable_bytes == len(full)
        assert landed.sha256 == sha
        assert client.head_object(plan.object_key) is None

    with FakeS3Server("minio") as minio_server:
        minio_client = minio_server.client()
        small = b"M" * (6 * MIB)
        msha = hashlib.sha256(small).hexdigest()
        mtarget = VideoMultipartSegmentTarget(_SESSION, _PID, 2, 0, msha, len(small))
        mplan = plan_video_multipart(minio_client, _SESSION, _PID, 2, 0, len(small), msha)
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
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(payload), sha)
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
            _stage_and_land(
                ws,
                client,
                target,
                plan.object_key,
                _spec_for(sha256=sha, declared_bytes=len(payload)),
            )
        assert client.head_object(plan.object_key) is not None
        assert load_project(ws.path).model_dump(mode="json") == before_proj
        assert not (ws.path.parent / "media" / "video_segments").exists()

        monkeypatch.setattr(
            streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1 << 40)
        )
        _staged, landed = _stage_and_land(
            ws,
            client,
            target,
            plan.object_key,
            _spec_for(sha256=sha, declared_bytes=len(payload)),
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
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(corrupt), claimed_sha)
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
            complete_video_multipart(
                client, target=target, object_key=plan.object_key, upload_id=plan.upload_id
            )
            _stage_and_land(
                ws,
                client,
                target,
                plan.object_key,
                _spec_for(sha256=claimed_sha, declared_bytes=len(corrupt)),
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
        p0 = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(seg0), sha0)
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
        target0 = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha0, len(seg0))
        complete_video_multipart(
            client, target=target0, object_key=p0.object_key, upload_id=p0.upload_id
        )
        _stage_and_land(
            ws,
            client,
            target0,
            p0.object_key,
            _spec_for(
                sha256=sha0, declared_bytes=len(seg0), segment_index=0, start_session_sec=0.0
            ),
        )

        p1 = plan_video_multipart(client, _SESSION, _PID, 0, 1, len(seg1), sha1)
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

        target1 = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 1, sha1, len(seg1))
        complete_video_multipart(
            client, target=target1, object_key=p1.object_key, upload_id=p1.upload_id
        )
        with pytest.raises(CodedValueError) as caught:
            _stage_and_land(
                ws,
                client,
                target1,
                p1.object_key,
                _spec_for(
                    sha256=sha1, declared_bytes=len(seg1), segment_index=1, start_session_sec=10.0
                ),
            )
        assert caught.value.code == "conflict"
        assert client.head_object(p1.object_key) is not None
        assert load_project(ws.path).model_dump(mode="json") == before_overlap
        seg1_path = (
            ws.path.parent
            / "media"
            / "video_segments"
            / _SESSION
            / _PID
            / f"take-0-seg-1-{sha1[:16]}.mp4"
        )
        assert seg1_path.is_file()
        assert seg1_path.read_bytes() == seg1


def test_cross_participant_key_tampering_validation_and_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_video_workspace(tmp_path)
    sha = "a" * 64
    with FakeS3Server("s3") as server:
        client = server.client()
        plan = plan_video_multipart(client, _SESSION, _PID, 0, 0, 1024, sha)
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
            complete_video_multipart(
                client,
                target=other_target,
                object_key=plan.object_key,
                upload_id=plan.upload_id,
            )
        with pytest.raises(RecordUploadError, match="object key"):
            stage_video_segment(
                ws.path.parent,
                client,
                target=other_target,
                object_key=plan.object_key,
                on_staged=lambda _staged: None,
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


def _upload_whole(client: Any, plan: Any, payload: bytes, *, seed: bytes = b"") -> None:
    del seed
    part_bytes = plan.part_bytes
    pieces = [payload[i : i + part_bytes] for i in range(0, len(payload), part_bytes)]
    for number, piece in enumerate(pieces, start=1):
        digest = part_checksum_b64(plan.checksum, piece)
        presigned = presign_video_multipart_parts(
            client,
            target=plan.target,
            object_key=plan.object_key,
            upload_id=plan.upload_id,
            part_numbers=[number],
            part_digests_b64={number: digest},
            checksum=plan.checksum,
        )
        headers = (
            upload_part_headers(checksum_sha256_b64=digest)
            if plan.checksum == "sha256"
            else upload_part_headers(content_md5_b64=digest)
        )
        assert put_url(presigned.presigned_parts[0].url, piece, headers) == 200


class _Slot:
    def __init__(
        self, client: Any, payload: bytes, *, take: int = 0, segment: int = 0, pid: str = _PID
    ) -> None:
        self.payload = payload
        self.sha = hashlib.sha256(payload).hexdigest()
        self.target = VideoMultipartSegmentTarget(
            _SESSION, pid, take, segment, self.sha, len(payload)
        )
        planned = plan_video_multipart(client, _SESSION, pid, take, segment, len(payload), self.sha)
        self.object_key = planned.object_key
        self.upload_id = planned.upload_id
        self.checksum = planned.checksum
        self.part_bytes = planned.part_bytes

    def upload(self, client: Any) -> None:
        _upload_whole(client, self, self.payload)

    def complete(self, client: Any) -> None:
        complete_video_multipart(
            client, target=self.target, object_key=self.object_key, upload_id=self.upload_id
        )

    def stage(
        self, root: Path, client: Any, on_staged: Any = lambda _staged: None
    ) -> StagedVideoSegment:
        return stage_video_segment(
            root, client, target=self.target, object_key=self.object_key, on_staged=on_staged
        )


def _final_dir(root: Path, pid: str = _PID) -> Path:
    return root / "media" / "video_segments" / _SESSION / pid


def _staging_leftovers(root: Path) -> list[str]:
    staging = record_artifacts_dir(root) / "video_direct_staging"
    return sorted(p.name for p in staging.iterdir()) if staging.exists() else []


@pytest.mark.parametrize("profile", ["s3", "r2", "minio"])
def test_stage_works_on_every_checksum_profile(tmp_path: Path, profile: str) -> None:
    payload = (b"profile-" + profile.encode()) * 300
    with FakeS3Server(profile) as server:
        client = server.client()
        slot = _Slot(client, payload)
        assert slot.checksum == ("md5" if profile == "minio" else "sha256")
        slot.upload(client)
        slot.complete(client)
        seen: list[StagedVideoSegment] = []
        staged = slot.stage(tmp_path, client, seen.append)
        assert seen == [staged]
        assert staged.reused is False
        assert staged.sha256 == slot.sha and staged.size == len(payload)
        final = tmp_path / staged.relpath
        assert final.read_bytes() == payload
        assert final.name == f"take-0-seg-0-{slot.sha[:16]}.mp4"
        assert final.parent == _final_dir(tmp_path)
        assert client.head_object(slot.object_key) is None
        assert _staging_leftovers(tmp_path) == []


def test_a_second_sha_for_the_same_slot_leaves_the_first_file_byte_identical(
    tmp_path: Path,
) -> None:
    first_bytes = b"first-take-bytes" * 100
    second_bytes = b"second-take-bytes" * 100
    with FakeS3Server("s3") as server:
        client = server.client()
        first = _Slot(client, first_bytes)
        first.upload(client)
        first.complete(client)
        staged_first = first.stage(tmp_path, client)
        before = (tmp_path / staged_first.relpath).read_bytes()
        mtime = (tmp_path / staged_first.relpath).stat().st_mtime_ns

        second = _Slot(client, second_bytes)
        second.upload(client)
        second.complete(client)
        staged_second = second.stage(tmp_path, client)
        assert staged_second.relpath != staged_first.relpath
        assert (tmp_path / staged_first.relpath).read_bytes() == before == first_bytes
        assert (tmp_path / staged_first.relpath).stat().st_mtime_ns == mtime
        assert (tmp_path / staged_second.relpath).read_bytes() == second_bytes


def test_different_bytes_under_the_staged_name_raise_and_touch_nothing(tmp_path: Path) -> None:
    payload = b"real-bytes" * 100
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)
        final = _final_dir(tmp_path) / f"take-0-seg-0-{slot.sha[:16]}.mp4"
        final.parent.mkdir(parents=True)
        final.write_bytes(b"someone else's bytes")
        called: list[object] = []
        with pytest.raises(CodedError) as caught:
            slot.stage(tmp_path, client, called.append)
        assert caught.value.code == "video_segment_conflict"
        assert called == []
        assert final.read_bytes() == b"someone else's bytes"
        assert client.head_object(slot.object_key) is not None
        assert _staging_leftovers(tmp_path) == []


def test_on_staged_raising_keeps_the_final_file_and_the_bucket_object(tmp_path: Path) -> None:
    payload = b"keep-me" * 200
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)

        def refuse(_staged: StagedVideoSegment) -> None:
            raise RuntimeError("ledger down")

        with pytest.raises(RuntimeError, match="ledger down"):
            slot.stage(tmp_path, client, refuse)
        final = _final_dir(tmp_path) / f"take-0-seg-0-{slot.sha[:16]}.mp4"
        assert final.read_bytes() == payload
        assert client.head_object(slot.object_key) is not None
        assert _staging_leftovers(tmp_path) == []


def test_a_crash_between_the_move_and_the_ledger_write_restages_without_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"crash-window" * 200
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)

        def crash(_staged: StagedVideoSegment) -> None:
            raise RuntimeError("process died")

        with pytest.raises(RuntimeError):
            slot.stage(tmp_path, client, crash)

        reads: list[object] = []
        real_get_range = client.get_range

        def counting(*args: Any, **kwargs: Any) -> Any:
            reads.append(args)
            return real_get_range(*args, **kwargs)

        monkeypatch.setattr(client, "get_range", counting)
        seen: list[StagedVideoSegment] = []
        staged = slot.stage(tmp_path, client, seen.append)
        assert reads == []
        assert staged.reused is True
        assert seen == [staged]
        assert staged.sha256 == slot.sha and staged.size == len(payload)
        assert client.head_object(slot.object_key) is None


def test_reuse_deletes_the_object_only_after_on_staged_returns(tmp_path: Path) -> None:
    payload = b"order" * 300
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)
        with pytest.raises(RuntimeError):
            slot.stage(tmp_path, client, lambda _s: (_ for _ in ()).throw(RuntimeError("x")))
        present: list[bool] = []
        slot.stage(
            tmp_path,
            client,
            lambda _s: present.append(client.head_object(slot.object_key) is not None),
        )
        assert present == [True]
        assert client.head_object(slot.object_key) is None


def test_hash_mismatch_removes_partials_and_the_object_but_never_a_final_file(
    tmp_path: Path,
) -> None:
    payload = b"mismatch-bytes" * 100
    claimed = hashlib.sha256(b"something else entirely").hexdigest()
    with FakeS3Server("s3") as server:
        client = server.client()
        planned = plan_video_multipart(client, _SESSION, _PID, 0, 0, len(payload), claimed)
        digest = part_checksum_b64(planned.checksum, payload)
        target = VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, claimed, len(payload))
        presigned = presign_video_multipart_parts(
            client,
            target=target,
            object_key=planned.object_key,
            upload_id=planned.upload_id,
            part_numbers=[1],
            part_digests_b64={1: digest},
            checksum=planned.checksum,
        )
        assert (
            put_url(
                presigned.presigned_parts[0].url,
                payload,
                upload_part_headers(checksum_sha256_b64=digest),
            )
            == 200
        )
        complete_video_multipart(
            client, target=target, object_key=planned.object_key, upload_id=planned.upload_id
        )
        sibling = _final_dir(tmp_path) / "take-0-seg-0-keepme.mp4"
        sibling.parent.mkdir(parents=True)
        sibling.write_bytes(b"neighbour")
        called: list[object] = []
        with pytest.raises(DownloadHashMismatch):
            stage_video_segment(
                tmp_path,
                client,
                target=target,
                object_key=planned.object_key,
                on_staged=called.append,
            )
        assert called == []
        assert client.head_object(planned.object_key) is None
        assert sorted(p.name for p in _final_dir(tmp_path).iterdir()) == [sibling.name]
        assert sibling.read_bytes() == b"neighbour"
        assert _staging_leftovers(tmp_path) == []


def test_disk_full_keeps_the_object_and_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"disk-full" * 200
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)
        monkeypatch.setattr(
            streamed_download.shutil, "disk_usage", lambda _p: SimpleNamespace(free=0)
        )
        with pytest.raises(DownloadPaused):
            slot.stage(tmp_path, client)
        assert client.head_object(slot.object_key) is not None
        assert not _final_dir(tmp_path).exists()
        assert _staging_leftovers(tmp_path) == []
        monkeypatch.undo()
        assert slot.stage(tmp_path, client).sha256 == slot.sha


def test_complete_twice_succeeds_and_the_object_stays_whole(tmp_path: Path) -> None:
    payload = b"twice" * 400
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        slot.upload(client)
        slot.complete(client)
        slot.complete(client)
        head = client.head_object(slot.object_key)
        assert head is not None and head.size == len(payload)
        assert slot.stage(tmp_path, client).size == len(payload)


def test_complete_with_a_missing_part_refuses_and_keeps_the_upload_open(tmp_path: Path) -> None:
    part1 = b"P" * VIDEO_PART_BYTES
    part2 = b"Q" * 1024
    full = part1 + part2
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, full)
        digest = part_checksum_b64(slot.checksum, part1)
        presigned = presign_video_multipart_parts(
            client,
            target=slot.target,
            object_key=slot.object_key,
            upload_id=slot.upload_id,
            part_numbers=[1],
            part_digests_b64={1: digest},
            checksum=slot.checksum,
        )
        assert (
            put_url(
                presigned.presigned_parts[0].url,
                part1,
                upload_part_headers(checksum_sha256_b64=digest),
            )
            == 200
        )
        with pytest.raises(CodedError) as caught:
            slot.complete(client)
        assert caught.value.code == "video_parts_missing"
        assert client.head_object(slot.object_key) is None
        assert [u.upload_id for u in client.list_multipart_uploads(slot.object_key)] == [
            slot.upload_id
        ]


def test_complete_for_an_upload_that_is_gone_without_an_object_says_it_is_gone(
    tmp_path: Path,
) -> None:
    payload = b"gone" * 200
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        client.abort(slot.object_key, slot.upload_id)
        with pytest.raises(CodedError) as caught:
            slot.complete(client)
        assert caught.value.code == "video_upload_gone"


class _Stub:
    def __init__(
        self,
        *,
        numbers: tuple[int, ...] = (1,),
        part_size: int = 1024,
        head_size: int | None = None,
        list_error: Exception | None = None,
        complete_error: Exception | None = None,
    ) -> None:
        self.numbers = numbers
        self.part_size = part_size
        self.head_size = head_size
        self.list_error = list_error
        self.complete_error = complete_error
        self.completed: list[list[int]] = []

    def list_parts(self, _key: str, _upload_id: str) -> list[MultipartPart]:
        if self.list_error is not None:
            raise self.list_error
        return [MultipartPart(n, self.part_size, f"e{n}") for n in self.numbers]

    def complete(self, _key: str, _upload_id: str, parts: Any, *, expected_size: int) -> str:
        self.completed.append([part.part_number for part in parts])
        if self.complete_error is not None:
            raise self.complete_error
        return "etag"

    def head_object(self, _key: str) -> Any:
        return None if self.head_size is None else SimpleNamespace(size=self.head_size)


def _stub_target(declared: int = 1024) -> tuple[VideoMultipartSegmentTarget, str]:
    sha = hashlib.sha256(b"stub").hexdigest()
    key = video_segment_object_key(_SESSION, _PID, 0, 0, sha)
    return VideoMultipartSegmentTarget(_SESSION, _PID, 0, 0, sha, declared), key


def _complete_stub(stub: _Stub, declared: int = 1024) -> None:
    target, key = _stub_target(declared)
    complete_video_multipart(stub, target=target, object_key=key, upload_id="up-1")


def test_a_wrong_part_size_is_a_rejected_object_and_not_a_missing_part() -> None:
    stub = _Stub(complete_error=MultipartPartSizeError("every part but the last must be 16 MiB"))
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub)
    assert caught.value.code == "video_object_rejected"


def test_a_wrong_size_after_complete_is_a_rejected_object() -> None:
    stub = _Stub(complete_error=MultipartPartSizeError("completed object size differs"))
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub)
    assert caught.value.code == "video_object_rejected"


def test_a_gone_upload_with_a_whole_object_is_success() -> None:
    stub = _Stub(complete_error=MultipartUploadGoneError("gone"), head_size=1024)
    _complete_stub(stub)


def test_a_gone_upload_with_an_object_of_another_size_is_a_rejected_object() -> None:
    stub = _Stub(complete_error=MultipartUploadGoneError("gone"), head_size=999)
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub)
    assert caught.value.code == "video_object_rejected"


def test_a_gone_upload_found_while_listing_parts_without_an_object_is_gone() -> None:
    stub = _Stub(list_error=MultipartUploadGoneError("gone"))
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub)
    assert caught.value.code == "video_upload_gone"


def test_a_missing_number_in_the_range_is_a_missing_part() -> None:
    stub = _Stub(numbers=(1, 3))
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub, declared=VIDEO_PART_BYTES + 1)
    assert caught.value.code == "video_parts_missing"
    assert stub.completed == []


def test_extra_trailing_parts_are_excluded_and_valid_parts_are_sorted() -> None:
    stub = _Stub(numbers=(1, 2), complete_error=MultipartPartSizeError("too many bytes"))
    with pytest.raises(CodedError) as caught:
        _complete_stub(stub)
    assert caught.value.code == "video_object_rejected"
    assert stub.completed == [[1]]
    ok = _Stub(numbers=(3, 2, 1))
    _complete_stub(ok, declared=VIDEO_PART_BYTES + 1)
    assert ok.completed == [[1, 2]]


def test_presigning_for_an_aborted_upload_says_it_is_gone() -> None:
    payload = b"aborted" * 100
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        client.abort(slot.object_key, slot.upload_id)
        digest = part_checksum_b64(slot.checksum, payload)
        with pytest.raises(CodedError) as caught:
            presign_video_multipart_parts(
                client,
                target=slot.target,
                object_key=slot.object_key,
                upload_id=slot.upload_id,
                part_numbers=[1],
                part_digests_b64={1: digest},
                checksum=slot.checksum,
            )
        assert caught.value.code == "video_upload_gone"


def _final_for(root: Path, slot: Any) -> Path:
    return _final_dir(root) / f"take-0-seg-0-{slot.sha[:16]}.mp4"


def _uploaded_slot(client: Any, payload: bytes) -> Any:
    slot = _Slot(client, payload)
    slot.upload(client)
    slot.complete(client)
    return slot


def test_a_link_that_loses_a_race_to_other_bytes_keeps_those_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"racing-link" * 100)
        final = _final_for(tmp_path, slot)

        def link(_src: Any, dst: Any, **_kw: Any) -> None:
            Path(dst).write_bytes(b"other bytes")
            raise FileExistsError(errno.EEXIST, "exists", str(dst))

        monkeypatch.setattr(os, "link", link)
        with pytest.raises(CodedError) as caught:
            slot.stage(tmp_path, client)
        assert caught.value.code == "video_segment_conflict"
        assert final.read_bytes() == b"other bytes"
        assert client.head_object(slot.object_key) is not None
        assert _staging_leftovers(tmp_path) == []


def _no_hard_links(_src: Any, _dst: Any, **_kw: Any) -> None:
    raise PermissionError(errno.EPERM, "no hard links here")


def test_without_hard_links_other_bytes_that_appear_before_the_claim_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"racing-claim" * 100)
        final = _final_for(tmp_path, slot)
        real_open = os.open

        def open_after_other_bytes(path: Any, flags: int, *args: Any, **kw: Any) -> int:
            if Path(path) == final and flags & os.O_EXCL:
                final.write_bytes(b"other bytes")
            return real_open(path, flags, *args, **kw)

        monkeypatch.setattr(os, "link", _no_hard_links)
        monkeypatch.setattr(os, "open", open_after_other_bytes)
        with pytest.raises(CodedError) as caught:
            slot.stage(tmp_path, client)
        assert caught.value.code == "video_segment_conflict"
        assert final.read_bytes() == b"other bytes"
        assert client.head_object(slot.object_key) is not None
        assert _staging_leftovers(tmp_path) == []


def test_without_hard_links_the_bytes_install_when_nothing_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"no-links" * 100
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, payload)
        monkeypatch.setattr(os, "link", _no_hard_links)
        staged = slot.stage(tmp_path, client)
        assert staged.reused is False
        assert _final_for(tmp_path, slot).read_bytes() == payload
        assert _staging_leftovers(tmp_path) == []


def test_an_empty_final_file_is_an_abandoned_claim_and_is_replaced(tmp_path: Path) -> None:
    payload = b"after-a-crash" * 100
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, payload)
        final = _final_for(tmp_path, slot)
        final.parent.mkdir(parents=True)
        final.write_bytes(b"")
        staged = slot.stage(tmp_path, client)
        assert staged.reused is False and staged.size == len(payload)
        assert final.read_bytes() == payload


def test_a_failed_move_after_the_claim_leaves_no_empty_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"fails-to-move" * 100)
        monkeypatch.setattr(os, "link", _no_hard_links)

        def replace(_src: Any, _dst: Any, **_kw: Any) -> None:
            raise OSError(errno.EIO, "io")

        monkeypatch.setattr(os, "replace", replace)
        with pytest.raises(OSError, match="io"):
            slot.stage(tmp_path, client)
        assert not _final_for(tmp_path, slot).exists()
        assert client.head_object(slot.object_key) is not None


def test_a_full_disk_while_linking_is_raised_and_nothing_is_claimed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"disk-full-link" * 100)

        def link(_src: Any, _dst: Any, **_kw: Any) -> None:
            raise OSError(errno.ENOSPC, "full")

        monkeypatch.setattr(os, "link", link)
        with pytest.raises(OSError, match="full"):
            slot.stage(tmp_path, client)
        assert not _final_for(tmp_path, slot).exists()
        assert client.head_object(slot.object_key) is not None


def test_the_staging_file_has_a_name_made_from_the_slot(tmp_path: Path) -> None:
    sha = hashlib.sha256(b"x").hexdigest()
    path = video_staging_path(
        tmp_path,
        session_id=_SESSION,
        participant_id=_PID,
        take_index=2,
        segment_index=3,
        sha256=sha,
    )
    assert path.name == f"{_SESSION}-{_PID}-t2-s3-{sha[:16]}.stage"
    assert path.parent == record_artifacts_dir(tmp_path) / "video_direct_staging"


def test_a_cancelled_download_keeps_only_its_partial_and_the_object(tmp_path: Path) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"cancel-me" * 300)
        with pytest.raises(DownloadCancelled):
            stage_video_segment(
                tmp_path,
                client,
                target=slot.target,
                object_key=slot.object_key,
                on_staged=lambda _s: None,
                cancel=lambda: True,
            )
        partial, note = _staging_leftovers(tmp_path)
        assert (partial.endswith(".stage.partial"), note) == (True, f"{partial}.meta")
        staging = record_artifacts_dir(tmp_path) / "video_direct_staging"
        assert (staging / partial).stat().st_size == 0
        assert not _final_for(tmp_path, slot).exists()
        assert client.head_object(slot.object_key) is not None


def test_a_busy_slot_leaves_the_winners_files_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"busy-slot" * 300)
        staging = video_staging_path(
            tmp_path,
            session_id=_SESSION,
            participant_id=_PID,
            take_index=0,
            segment_index=0,
            sha256=slot.sha,
        )
        staging.parent.mkdir(parents=True)
        winner = staging.with_name(staging.name + ".partial")
        winner.write_bytes(b"winner")

        def busy(*_args: Any, **_kw: Any) -> Any:
            raise DownloadBusy("busy")

        monkeypatch.setattr(multipart, "download_object_to_file", busy)
        with pytest.raises(DownloadBusy):
            slot.stage(tmp_path, client)
        assert winner.read_bytes() == b"winner"
        assert client.head_object(slot.object_key) is not None


def test_the_sweep_clears_everything_left_in_the_staging_folder(tmp_path: Path) -> None:
    staging = record_artifacts_dir(tmp_path) / "video_direct_staging"
    staging.mkdir(parents=True)
    (staging / "a.stage").write_bytes(b"1")
    (staging / "a.stage.partial").write_bytes(b"2")
    (staging / "a.stage.partial.lock").write_bytes(b"")
    assert sweep_video_staging(tmp_path) == 3
    assert _staging_leftovers(tmp_path) == []
    assert sweep_video_staging(tmp_path / "nowhere") == 0


def test_new_parent_folders_are_synced_when_the_file_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[Path] = []
    real = multipart._fsync_dir
    monkeypatch.setattr(multipart, "_fsync_dir", lambda path: (synced.append(path), real(path)))
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _uploaded_slot(client, b"sync-parents" * 100)
        slot.stage(tmp_path, client)
    session_dir = tmp_path / "media" / "video_segments" / _SESSION
    assert session_dir in synced
    assert session_dir.parent in synced
    assert _final_dir(tmp_path) in synced


def test_purge_removes_the_slot_files_and_can_keep_the_final_one(tmp_path: Path) -> None:
    sha = hashlib.sha256(b"purge").hexdigest()
    final = _final_dir(tmp_path) / f"take-0-seg-0-{sha[:16]}.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"final")
    mismatch = final.with_name(final.name + ".mismatch")
    mismatch.write_bytes(b"bad")
    staging = video_staging_path(
        tmp_path,
        session_id=_SESSION,
        participant_id=_PID,
        take_index=0,
        segment_index=0,
        sha256=sha,
    )
    staging.parent.mkdir(parents=True)
    staging.write_bytes(b"s")
    slot = {
        "session_id": _SESSION,
        "participant_id": _PID,
        "take_index": 0,
        "segment_index": 0,
        "sha256": sha,
    }
    purge_video_segment_files(tmp_path, keep_final=True, **slot)
    assert final.exists() and not mismatch.exists() and not staging.exists()
    purge_video_segment_files(tmp_path, **slot)
    assert not final.exists()
    purge_video_segment_files(tmp_path, **slot)


def test_ready_missing_and_gone_are_told_apart_without_changing_the_upload() -> None:
    payload = b"r" * (VIDEO_PART_BYTES + 5)
    with FakeS3Server("s3") as server:
        client = server.client()
        slot = _Slot(client, payload)
        assert (
            video_upload_ready(
                client, target=slot.target, object_key=slot.object_key, upload_id=slot.upload_id
            )
            is VideoUploadReadiness.MISSING
        )
        slot.upload(client)
        ready = video_upload_ready(
            client, target=slot.target, object_key=slot.object_key, upload_id=slot.upload_id
        )
        assert ready is VideoUploadReadiness.READY
        assert client.head_object(slot.object_key) is None
        slot.complete(client)
        assert (
            video_upload_ready(
                client, target=slot.target, object_key=slot.object_key, upload_id=slot.upload_id
            )
            is VideoUploadReadiness.READY
        )
        client.delete_object(slot.object_key)
        assert (
            video_upload_ready(
                client, target=slot.target, object_key=slot.object_key, upload_id=slot.upload_id
            )
            is VideoUploadReadiness.GONE
        )
