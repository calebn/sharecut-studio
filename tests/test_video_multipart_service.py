"""Tests for video multipart upload, resumable streamed download, and bucket lifecycle service."""

from __future__ import annotations

import errno
import hashlib
import os
from collections.abc import Mapping
from pathlib import Path

import pytest

from podcast_mcp.engines import video_multipart as eng
from podcast_mcp.engines import video_object_store_plan as obj
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import video_multipart as svc
from podcast_mcp.util.coded_error import CodedValueError


def _open_ws(workspace: Path) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    proj_path = workspace / "podcast.json"
    save_project(EpisodeProject.create("Multipart Ep", str(workspace)), proj_path)
    return ProjectWorkspace.open(proj_path)


def _sha_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _md5_hex(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def test_plan_recording_multipart_upload_sha256_resume_and_complete() -> None:
    part1 = b"A" * 10
    part2 = b"B" * 6
    target = svc.MultipartRecordingKeySpec(
        session_id="sess_01",
        participant_id="host_alice",
        take_id="take_2",
        segment_index=3,
    )
    expected = {1: _sha_hex(part1), 2: _sha_hex(part2)}

    # Missing part 2 initially
    partial = svc.plan_recording_multipart_upload(
        target,
        svc.MultipartUploadRequest(
            total_bytes=16,
            projected_session_bytes=100,
            committed_bytes=20,
            part_size_bytes=10,
            uploaded_parts=(
                eng.UploadedPartRecord(
                    part_number=1, size_bytes=10, etag='"e1"', checksum=_sha_hex(part1)
                ),
            ),
            expected_checksums=expected,
        ),
    )
    assert partial.object_key == "rec-uploads/sess_01/host_alice/take_2/seg-00003.mp4"
    assert partial.checksum_mode == "sha256"
    assert partial.part_count == 2
    assert partial.quota.allowed is True
    assert [p.part_number for p in partial.missing_parts] == [2]
    assert partial.ready_to_complete is False
    assert partial.complete_manifest == ()
    partial_dict = partial.to_dict()
    assert isinstance(partial_dict["quota"], Mapping)
    assert partial_dict["ready_to_complete"] is False

    # Completing with both valid SHA-256 parts
    complete = svc.plan_recording_multipart_upload(
        target,
        svc.MultipartUploadRequest(
            total_bytes=16,
            projected_session_bytes=100,
            committed_bytes=20,
            part_size_bytes=10,
            uploaded_parts=(
                eng.UploadedPartRecord(
                    part_number=2, size_bytes=6, etag="e2", checksum=_sha_hex(part2)
                ),
                eng.UploadedPartRecord(
                    part_number=1, size_bytes=10, etag='"e1"', checksum=_sha_hex(part1)
                ),
            ),
            expected_checksums=expected,
        ),
    )
    assert complete.ready_to_complete is True
    assert complete.missing_parts == ()
    assert [m.part_number for m in complete.complete_manifest] == [1, 2]
    assert complete.complete_manifest[0].etag == '"e1"'
    assert complete.complete_manifest[0].checksum_sha256 is not None
    assert complete.to_dict()["complete_manifest"][1]["part_number"] == 2


def test_plan_recording_multipart_upload_md5_quota_and_validation() -> None:
    part1 = b"AUDIO_BYTES_"
    target = svc.MultipartRecordingKeySpec("s1", "g1", "t1", 0, ext="m4a")

    md5_plan = svc.plan_recording_multipart_upload(
        target,
        svc.MultipartUploadRequest(
            total_bytes=len(part1),
            projected_session_bytes=100,
            media_kind="audio",
            bucket_supports_sha256=False,
            part_size_bytes=64,
            uploaded_parts=(
                eng.UploadedPartRecord(
                    part_number=1, size_bytes=len(part1), etag="etag1", checksum=_md5_hex(part1)
                ),
            ),
        ),
    )
    assert md5_plan.checksum_mode == "content_md5"
    assert md5_plan.ready_to_complete is True
    assert md5_plan.complete_manifest[0].checksum_sha256 is None

    # Quota exceeded fails closed when enforce_quota=True, passes inspection when enforce_quota=False
    over_req = svc.MultipartUploadRequest(
        total_bytes=50,
        projected_session_bytes=40,
        committed_bytes=40,
        in_flight_bytes=0,
    )
    with pytest.raises(CodedValueError) as exc:
        svc.plan_recording_multipart_upload(target, over_req, enforce_quota=True)
    assert exc.value.code == "quota_exceeded"

    dry_plan = svc.plan_recording_multipart_upload(target, over_req, enforce_quota=False)
    assert dry_plan.quota.allowed is False
    assert dry_plan.quota.reason == "session_quota_exceeded"

    for bad_fn in (
        lambda: svc.plan_recording_multipart_upload("bad", over_req),  # type: ignore[arg-type]
        lambda: svc.plan_recording_multipart_upload(target, "bad"),  # type: ignore[arg-type]
        lambda: svc.plan_recording_multipart_upload(target, over_req, enforce_quota="yes"),  # type: ignore[arg-type]
    ):
        with pytest.raises(CodedValueError):
            bad_fn()


def test_verify_and_assemble_streamed_download_success_and_atomic_replace(tmp_path: Path) -> None:
    ws = _open_ws(tmp_path / "ep_dl")
    payload = b"0123456789abcdefXYZ"
    sha = _sha_hex(payload)
    seen_headers: list[Mapping[str, str]] = []
    lifecycle_events: list[str] = []

    # Pre-populate existing file to confirm atomic overwrite succeeds cleanly
    existing = ws.path.parent / "raw" / "segments" / "clip.mp4"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"stale-bytes")

    def fetcher(rng: eng.DownloadRangeSpec, headers: Mapping[str, str]) -> svc.RangeChunkResponse:
        seen_headers.append(dict(headers))
        chunk = payload[rng.start_byte : rng.end_byte_inclusive + 1]
        return svc.RangeChunkResponse(
            status_code=206,
            content_range_header=f"bytes {rng.start_byte}-{rng.end_byte_inclusive}/{len(payload)}",
            response_etag='"etag-123"',
            payload=chunk,
        )

    res = svc.verify_and_assemble_streamed_download(
        ws,
        target_path="raw/segments/clip.mp4",
        spec=svc.StreamedDownloadSpec(
            total_bytes=len(payload),
            expected_sha256=sha,
            expected_etag="etag-123",
            range_size_bytes=8,
            max_buffered_ranges=2,
            overwrite=True,
        ),
        fetch_range=fetcher,
        on_ack=lambda p, rel: lifecycle_events.append(f"ack:{rel}:{p.read_bytes() == payload}"),
        on_delete_remote=lambda: lifecycle_events.append("deleted_remote"),
    )
    assert res.status == "completed"
    assert res.relpath == "raw/segments/clip.mp4"
    assert res.verified_sha256 == sha
    assert res.etag == "etag-123"
    assert res.state == "completed"
    assert res.ranges_planned == 3
    assert res.ranges_fetched == 3
    assert res.project_mutated is True
    assert existing.read_bytes() == payload
    assert lifecycle_events == ["ack:raw/segments/clip.mp4:True", "deleted_remote"]
    assert seen_headers == [
        {"Range": "bytes=0-7", "If-Match": '"etag-123"'},
        {"Range": "bytes=8-15", "If-Match": '"etag-123"'},
        {"Range": "bytes=16-18", "If-Match": '"etag-123"'},
    ]
    assert list(existing.parent.glob("*.part")) == []
    assert res.to_dict()["status"] == "completed"


def test_streamed_download_pauses_cleanly_on_interruption_and_disk_full(tmp_path: Path) -> None:
    ws = _open_ws(tmp_path / "ep_pause")
    payload = b"ABCDEFGHIJKLMNOP"
    sha = _sha_hex(payload)

    def interrupt_after_first(
        rng: eng.DownloadRangeSpec, _headers: Mapping[str, str]
    ) -> svc.RangeChunkResponse | None:
        if rng.range_index > 0:
            return None
        chunk = payload[:6]
        return svc.RangeChunkResponse(206, f"bytes 0-5/{len(payload)}", '"e1"', chunk)

    paused = svc.verify_and_assemble_streamed_download(
        ws,
        target_path="raw/segments/paused.mp4",
        spec=svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=6),
        fetch_range=interrupt_after_first,
    )
    assert paused.status == "paused"
    assert paused.project_mutated is False
    assert paused.pause_snapshot is not None
    assert paused.pause_snapshot.resume_from_byte == 6
    assert paused.pause_snapshot.reason == "interrupted"
    assert not (ws.path.parent / "raw" / "segments" / "paused.mp4").exists()
    assert list((ws.path.parent / "raw" / "segments").glob("*.part")) == []

    def disk_full_fetch(
        _rng: eng.DownloadRangeSpec, _headers: Mapping[str, str]
    ) -> svc.RangeChunkResponse | None:
        raise OSError(errno.ENOSPC, "No space left on device")

    full_res = svc.verify_and_assemble_streamed_download(
        ws,
        target_path="raw/segments/full.mp4",
        spec=svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=6),
        fetch_range=disk_full_fetch,
    )
    assert full_res.status == "paused"
    assert full_res.pause_snapshot is not None
    assert full_res.pause_snapshot.reason == "disk_full"
    assert not (ws.path.parent / "raw" / "segments" / "full.mp4").exists()


def test_streamed_download_fail_closed_security_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _open_ws(tmp_path / "ep_sec")
    payload = b"trusted-video-payload"
    sha = _sha_hex(payload)
    outside = tmp_path / "outside.mp4"
    sym_dir = ws.path.parent / "raw" / "sym"
    sym_dir.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path, sym_dir)

    spec = svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=100, overwrite=False)

    def ok_fetcher(rng: eng.DownloadRangeSpec, _h: Mapping[str, str]) -> svc.RangeChunkResponse:
        return svc.RangeChunkResponse(
            206, f"bytes 0-{len(payload) - 1}/{len(payload)}", '"e1"', payload
        )

    # Containment & input checks
    for bad_path in (
        "../outside.mp4",
        str(outside),
        "raw/sym/secret.mp4",
        "file:raw/segments/s0.mp4",
        "https://example.com/s0.mp4",
    ):
        with pytest.raises(CodedValueError) as exc:
            svc.verify_and_assemble_streamed_download(
                ws, target_path=bad_path, spec=spec, fetch_range=ok_fetcher
            )
        assert exc.value.code == "invalid_path"

    # overwrite=False conflict
    existing = ws.path.parent / "raw" / "existing.mp4"
    existing.write_bytes(b"keep-me")
    with pytest.raises(CodedValueError) as conflict_exc:
        svc.verify_and_assemble_streamed_download(
            ws, target_path="raw/existing.mp4", spec=spec, fetch_range=ok_fetcher
        )
    assert conflict_exc.value.code == "conflict"
    assert existing.read_bytes() == b"keep-me"

    # Rolling SHA-256 mismatch does NOT write target and cleans partial
    bad_sha_spec = svc.StreamedDownloadSpec(len(payload), "f" * 64, "e1", range_size_bytes=100)
    with pytest.raises(CodedValueError) as sha_exc:
        svc.verify_and_assemble_streamed_download(
            ws, target_path="raw/bad_sha.mp4", spec=bad_sha_spec, fetch_range=ok_fetcher
        )
    assert sha_exc.value.code == "checksum_mismatch"
    assert not (ws.path.parent / "raw" / "bad_sha.mp4").exists()
    assert list((ws.path.parent / "raw").glob("*.part")) == []

    # Disk SHA-256 mismatch check (before promote) rejects even if rolling matched
    monkeypatch.setattr(svc, "sha256_file", lambda _p: "a" * 64)
    with pytest.raises(CodedValueError) as disk_exc:
        svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/bad_disk.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=100),
            fetch_range=ok_fetcher,
        )
    assert disk_exc.value.code == "checksum_mismatch"
    assert not (ws.path.parent / "raw" / "bad_disk.mp4").exists()
    assert list((ws.path.parent / "raw").glob("*.part")) == []

    # 412 remote object mutated, EIO non-disk-full, invalid return type, invalid callbacks/specs
    def changed_fetcher(
        _rng: eng.DownloadRangeSpec, _h: Mapping[str, str]
    ) -> svc.RangeChunkResponse:
        return svc.RangeChunkResponse(412, None, None, b"")

    with pytest.raises(CodedValueError) as pre_exc:
        svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/changed.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=100),
            fetch_range=changed_fetcher,
        )
    assert pre_exc.value.code == "conflict"

    def eio_fetcher(_rng: eng.DownloadRangeSpec, _h: Mapping[str, str]) -> svc.RangeChunkResponse:
        raise OSError(errno.EIO, f"Read error at {tmp_path}/secret")

    with pytest.raises(CodedValueError) as io_exc:
        svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/eio.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1", range_size_bytes=100),
            fetch_range=eio_fetcher,
        )
    assert io_exc.value.code == "download_range_failed"
    assert str(tmp_path) not in str(io_exc.value)

    for bad_call in (
        lambda: svc.verify_and_assemble_streamed_download(
            "bad",  # type: ignore[arg-type]
            target_path="raw/x.mp4",
            spec=spec,
            fetch_range=ok_fetcher,
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec="bad",  # type: ignore[arg-type]
            fetch_range=ok_fetcher,
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec=svc.StreamedDownloadSpec(10, sha, "e1", overwrite="yes"),  # type: ignore[arg-type]
            fetch_range=ok_fetcher,
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec=spec,
            fetch_range="bad",  # type: ignore[arg-type]
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1"),
            fetch_range=lambda _r, _h: "bad",  # type: ignore[arg-type,return-value]
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1"),
            fetch_range=ok_fetcher,
            on_ack="bad",  # type: ignore[arg-type]
        ),
        lambda: svc.verify_and_assemble_streamed_download(
            ws,
            target_path="raw/x.mp4",
            spec=svc.StreamedDownloadSpec(len(payload), sha, "e1"),
            fetch_range=ok_fetcher,
            on_delete_remote="bad",  # type: ignore[arg-type]
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_call()


def test_evaluate_recording_bucket_capabilities_and_lifecycle() -> None:
    canonical = eng.build_bucket_lifecycle_rules()
    healthy = svc.evaluate_recording_bucket(
        svc.BucketEvaluationRequest(
            provider="r2",
            supports_multipart=True,
            supports_sha256_checksum=True,
            supports_content_md5=True,
            cors_allowed_methods=("PUT", "GET", "HEAD"),
            cors_expose_headers=("ETag",),
            cors_allowed_origins=("https://app.sharecut.studio",),
            existing_lifecycle_rules=canonical,
        )
    )
    assert healthy.ready is True
    assert healthy.checksum_mode == "sha256"
    assert healthy.cors_ok is True
    assert healthy.lifecycle_ok is True
    assert healthy.lifecycle_status == "up_to_date"
    assert healthy.missing_rule_ids == ()
    assert healthy.expected_rules[0].days_after_initiation == 3
    assert healthy.expected_rules[1].expiration_days == 14
    assert "lifecycle_rules_need_setup" not in healthy.warnings
    assert healthy.to_dict()["ready"] is True

    # Missing rules + content_md5 fallback + custom prefix & retention
    drifted = svc.evaluate_recording_bucket(
        svc.BucketEvaluationRequest(
            provider="s3",
            supports_multipart=True,
            supports_sha256_checksum=False,
            supports_content_md5=True,
            cors_allowed_methods=("PUT", "GET", "HEAD"),
            cors_expose_headers=("ETag",),
            cors_allowed_origins=("*",),
            existing_lifecycle_rules=[
                {"ID": "user-keep", "Status": "Enabled", "Filter": {"Prefix": "other/"}},
            ],
            prefix="custom-rec/",
            abort_incomplete_days=5,
            expire_days=30,
        )
    )
    assert drifted.ready is True
    assert drifted.checksum_mode == "content_md5"
    assert drifted.lifecycle_ok is False
    assert drifted.lifecycle_status == "needs_update"
    assert drifted.lifecycle_prefix == "custom-rec/"
    assert drifted.preserved_rule_count == 1
    assert drifted.merged_rules_count == 3
    assert "user-keep" in drifted.merged_rule_ids
    assert "lifecycle_rules_need_setup" in drifted.warnings
    assert "sha256_checksum_unavailable_using_content_md5" in drifted.warnings

    # Unready bucket
    bad = svc.evaluate_recording_bucket(
        svc.BucketEvaluationRequest(
            provider="minio",
            supports_multipart=False,
            supports_sha256_checksum=False,
            supports_content_md5=False,
            cors_allowed_methods=("GET",),
            cors_expose_headers=(),
            cors_allowed_origins=(),
            part_limits=obj.BucketPartLimits(max_part_count=100, min_part_size_bytes=64 * 1024**2),
        )
    )
    assert bad.ready is False
    assert "multipart_uploads_unsupported" in bad.blockers
    assert "no_supported_part_checksum" in bad.blockers
    assert "part_size_16mib_out_of_bucket_limits" in bad.blockers

    with pytest.raises(CodedValueError):
        svc.evaluate_recording_bucket("bad")  # type: ignore[arg-type]
