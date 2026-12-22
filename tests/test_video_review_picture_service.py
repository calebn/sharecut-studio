"""Tests for backend Guest Review Picture manifest, segment diff & pinning service (#6261)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from tests.video_fixtures import follow_whole_lane

from podcast_mcp.services.media.video_review_picture import (
    GUEST_SAFE_PICTURE_TIERS,
    REVIEW_SEGMENT_DURATION_SEC,
    GuestReviewPictureRequest,
    PinnedReviewPictureVersion,
    ReviewPictureManifestEntry,
    ReviewSegmentDescriptor,
    VersionedReviewPictureManifest,
    build_guest_review_picture_payload,
    build_guest_review_picture_result,
    build_pinned_review_version,
    diff_review_segment_manifests,
    evaluate_review_egress_budget,
    is_safe_guest_picture_uri,
    plan_review_segments,
    sanitize_guest_picture_manifest,
)
from podcast_mcp.util.coded_error import CodedValueError


def _safe_entries() -> tuple[ReviewPictureManifestEntry, ...]:
    return (
        ReviewPictureManifestEntry(
            tier="proxy_360p",
            uri="/api/share/tok-1/video/360p/seg-000.mp4?h=aaa",
            segment_index=0,
            segment_hash="h0",
            bytes=120_000,
            start_sec=0.0,
            end_sec=10.0,
        ),
        ReviewPictureManifestEntry(
            tier="proxy_540p",
            uri="/api/review/tok-1/video/540p/seg-000.mp4?h=bbb",
            segment_index=0,
            segment_hash="h0-540",
            bytes=240_000,
            start_sec=0.0,
            end_sec=10.0,
        ),
        ReviewPictureManifestEntry(
            tier="full_res_still",
            uri="review/tok-1/stills/still-0.jpg",
            segment_index=0,
            segment_hash="h0-still",
            bytes=45_000,
            start_sec=0.0,
            end_sec=10.0,
        ),
    )


def test_uri_safety_and_manifest_sanitization() -> None:
    assert sorted(GUEST_SAFE_PICTURE_TIERS) == ["full_res_still", "proxy_360p", "proxy_540p"]
    assert is_safe_guest_picture_uri("/api/share/tok-1/video/360p/seg-0.mp4?h=1")
    assert is_safe_guest_picture_uri("/api/review/tok-1/stills/still-0.jpg")
    assert is_safe_guest_picture_uri("review/tok-1/stills/still-0.jpg")

    unsafe_uris = (
        "",
        "   ",
        ".",
        "./",
        "/",
        "/api/share/",
        "/api/share/?h=1",
        "/api/share/.",
        "/api/review/",
        "/api/review/?x=1",
        "/Users/host/raw/camA.mov",
        "/root/secret.mp4",
        "/etc/passwd",
        "/var/tmp/raw.mov",
        "//evil.example/track.mp4",
        "file:///Users/host/raw.mov",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://evil.example/track.mp4",
        "http://127.0.0.1:8080/video.mp4",
        "C:\\Users\\host\\raw.mov",
        "/api/share/tok-1/%2e%2e/secret.mp4",
        "%252e%252e/%252e%252e/secret.mp4",
        "%2fUsers%2fhost%2fraw.mov",
        "/api/share/tok-1/100%valid.jpg",
        "/api/share/tok-1/%zz/bad.jpg",
        "/api/share/tok-1/trailing%",
        "/api/share/tok-1/%ff/bad-utf8.jpg",
        "/api/share/tok-1/%c0%af/overlong.jpg",
        "/api/share/tok-1/ctrl%09tab.jpg",
        "review/tok-1/stills/bad\x00.jpg",
        "/api/share/tok-1/..\\secret.mp4",
        "%" + ("25" * 10) + "2e",
        123,
    )
    for bad in unsafe_uris:
        assert not is_safe_guest_picture_uri(bad), f"expected unsafe rejection for {bad!r}"
    assert is_safe_guest_picture_uri("/api/share/tok-1/clip%20name.mp4")

    dirty = (
        *_safe_entries(),
        ReviewPictureManifestEntry(tier="proxy_1080p_local", uri="/api/share/tok-1/1080p.mp4"),
        ReviewPictureManifestEntry(tier="sprite_scrub", uri="/api/share/tok-1/sprite.jpg"),
        ReviewPictureManifestEntry(tier="original_4k", uri="/api/share/tok-1/orig.mov"),
        ReviewPictureManifestEntry(
            tier="proxy_360p", uri="/api/share/tok-1/local.mp4", local_only=True
        ),
        ReviewPictureManifestEntry(
            tier="proxy_360p", uri="/api/share/tok-1/dup-seg0.mp4", segment_index=0
        ),
        ReviewPictureManifestEntry(tier="proxy_360p", uri="javascript:alert(1)"),
        ReviewPictureManifestEntry(tier="proxy_360p", uri="file:///Users/host/cam.mov"),
        ReviewPictureManifestEntry(tier="full_res_still", uri="/Users/host/still.jpg"),
    )
    sanitized = sanitize_guest_picture_manifest("mv-1", dirty)
    assert sanitized.manifest_version == "mv-1"
    assert len(sanitized.entries) == 3
    assert sanitized.stripped_count == 8
    assert [e.tier for e in sanitized.entries] == ["proxy_360p", "proxy_540p", "full_res_still"]

    wire = sanitized.to_wire()
    assert wire["manifestVersion"] == "mv-1"
    assert wire["entries"][0] == {
        "tier": "proxy_360p",
        "uri": "/api/share/tok-1/video/360p/seg-000.mp4?h=aaa",
        "segmentIndex": 0,
        "segmentHash": "h0",
        "bytes": 120_000,
        "startSec": 0.0,
        "endSec": 10.0,
    }

    with pytest.raises(CodedValueError):
        sanitize_guest_picture_manifest(
            "mv-1",
            [
                ReviewPictureManifestEntry(
                    tier="proxy_360p", uri="/api/share/tok/a.mp4", start_sec=5.0, end_sec=2.0
                )
            ],
        )
    with pytest.raises(CodedValueError):
        sanitize_guest_picture_manifest(
            "mv-1",
            [
                ReviewPictureManifestEntry(
                    tier="proxy_360p", uri="/api/share/tok/a.mp4", start_sec=-1.0
                )
            ],
        )
    with pytest.raises(CodedValueError):
        sanitize_guest_picture_manifest(" ", _safe_entries())
    non_str_ver: Any = 123
    with pytest.raises(CodedValueError):
        sanitize_guest_picture_manifest(non_str_ver, _safe_entries())

    minimal_wire = ReviewPictureManifestEntry(
        tier="full_res_still", uri="review/tok/still.jpg"
    ).to_wire()
    assert minimal_wire == {"tier": "full_res_still", "uri": "review/tok/still.jpg"}


def test_plan_review_segments_and_incremental_diff() -> None:
    assert REVIEW_SEGMENT_DURATION_SEC == 10.0
    frozen_segs = plan_review_segments(
        25.5,
        [100_000, 110_000, 55_000],
        content_tokens=["chunk-a", "chunk-b", b"chunk-c"],
    )
    assert [(s.index, s.start_sec, s.end_sec, s.bytes) for s in frozen_segs] == [
        (0, 0.0, 10.0, 100_000),
        (1, 10.0, 20.0, 110_000),
        (2, 20.0, 25.5, 55_000),
    ]
    assert all(len(s.hash) == 64 for s in frozen_segs)

    # Exact multiple produces exact count without spurious empty tail
    exact_segs = plan_review_segments(30.0, [10, 20, 30])
    assert [(s.start_sec, s.end_sec) for s in exact_segs] == [
        (0.0, 10.0),
        (10.0, 20.0),
        (20.0, 30.0),
    ]

    # Single-word edit changes only segment 1 hash while reusing segments 0 and 2
    live_segs = plan_review_segments(
        35.0,
        [100_000, 115_000, 55_000, 90_000],
        content_tokens=["chunk-a", "chunk-b-edited", b"chunk-c", "chunk-d"],
    )
    diff_add = diff_review_segment_manifests(
        VersionedReviewPictureManifest(manifest_version="mv-1", segments=frozen_segs),
        VersionedReviewPictureManifest(manifest_version="mv-2", segments=live_segs),
    )
    assert [s.index for s in diff_add.reused_segments] == [0, 2]
    assert [s.index for s in diff_add.changed_segments] == [1, 3]
    assert diff_add.removed_indices == ()
    assert diff_add.reused_bytes == 155_000
    assert diff_add.delta_bytes == 205_000
    assert diff_add.total_live_bytes == 360_000
    assert diff_add.saved_bytes == 155_000

    # Tail trim marks index 2 removed
    diff_trim = diff_review_segment_manifests(frozen_segs, frozen_segs[:2])
    assert diff_trim.removed_indices == (2,)
    assert diff_trim.delta_bytes == 0
    assert diff_trim.reused_bytes == 210_000

    for bad_call in (
        lambda: plan_review_segments(0.0, [10]),
        lambda: plan_review_segments(float("nan"), [10]),
        lambda: plan_review_segments(True, [10]),
        lambda: plan_review_segments(10.0, [0]),
        lambda: plan_review_segments(10.0, [True]),
        lambda: plan_review_segments(10.0, [100, 200]),
        lambda: plan_review_segments(10.0, [100], content_tokens=["a", "b"]),
        lambda: plan_review_segments(10.0, [100], content_tokens=[""]),
        lambda: diff_review_segment_manifests(
            [
                ReviewSegmentDescriptor(0, "h", 10, 0.0, 5.0),
                ReviewSegmentDescriptor(0, "h2", 10, 5.0, 10.0),
            ],
            frozen_segs,
        ),
        lambda: diff_review_segment_manifests(
            [ReviewSegmentDescriptor(0, "h", 10, 5.0, 2.0)],
            frozen_segs,
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_call()


def test_frozen_version_pinning_and_egress_budget() -> None:
    segs = plan_review_segments(20.0, [100_000, 100_000])
    sanitized = sanitize_guest_picture_manifest("mv-frozen", _safe_entries())
    pin = build_pinned_review_version(
        version_id="ver-1",
        version_label="Mix v1",
        manifest_version="mv-frozen",
        segments=segs,
        manifest=sanitized,
    )
    assert pin.to_wire() == {
        "versionId": "ver-1",
        "versionLabel": "Mix v1",
        "manifestVersion": "mv-frozen",
        "expectedSegmentHashes": [segs[0].hash, segs[1].hash],
    }

    with pytest.raises(CodedValueError) as bad_mver:
        build_pinned_review_version(
            version_id="ver-1",
            manifest_version="mv-other",
            segments=segs,
            manifest=sanitized,
        )
    assert bad_mver.value.code == "frozen_review_view_unavailable"

    with pytest.raises(CodedValueError) as bad_gap:
        build_pinned_review_version(
            version_id="ver-1",
            manifest_version="mv-frozen",
            segments=[ReviewSegmentDescriptor(1, "h1", 100, 10.0, 20.0)],
        )
    assert bad_gap.value.code == "frozen_review_view_unavailable"

    within = evaluate_review_egress_budget(1_000, 900, 100)
    assert within.allowed and not within.egress_exhausted and within.remaining_bytes == 100
    assert within.reason == "within_budget"

    over_next = evaluate_review_egress_budget(1_000, 900, 101)
    assert not over_next.allowed and over_next.egress_exhausted
    assert over_next.reason == "segment_exceeds_remaining_cap"

    at_cap = evaluate_review_egress_budget(1_000, 1_000)
    assert not at_cap.allowed and at_cap.egress_exhausted and at_cap.reason == "egress_cap_reached"

    zero_cap = evaluate_review_egress_budget(0, 0)
    assert not zero_cap.allowed and zero_cap.egress_exhausted

    for bad_budget in (
        lambda: evaluate_review_egress_budget(-1, 0),
        lambda: evaluate_review_egress_budget(100, -1),
        lambda: evaluate_review_egress_budget(100, 0, -5),
        lambda: evaluate_review_egress_budget(True, 0),
    ):
        with pytest.raises(CodedValueError):
            bad_budget()


def test_build_guest_review_picture_payload_gating_and_wire_contract() -> None:
    entries = (
        *_safe_entries(),
        ReviewPictureManifestEntry(tier="proxy_1080p_local", uri="/api/share/tok/1080p.mp4"),
        ReviewPictureManifestEntry(tier="proxy_360p", uri="file:///Users/host/cam.mov"),
    )
    segs = plan_review_segments(20.0, [100_000, 120_000])
    sanitized = sanitize_guest_picture_manifest("mv-pin", entries)
    pin = build_pinned_review_version(
        version_id="v1",
        version_label="Cut 1",
        manifest_version="mv-pin",
        segments=segs,
        manifest=sanitized,
    )
    frozen_m = VersionedReviewPictureManifest(
        version_id="v1", manifest_version="mv-pin", segments=segs
    )
    live_m = VersionedReviewPictureManifest(manifest_version="mv-live", segments=segs)
    budget = evaluate_review_egress_budget(80_000_000, 1_000_000, 500_000)

    # Strict omission cases
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=False, manifest_version="mv-pin", entries=entries
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True, deliver_listen=True, manifest_version="mv-pin", entries=entries
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                guest_mode="deliver_listen",
                manifest_version="mv-pin",
                entries=entries,
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                share_capabilities=["play", "download"],
                manifest_version="mv-pin",
                entries=entries,
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                picture_enabled=False,
                manifest_version="mv-pin",
                entries=entries,
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                frozen_review=True,
                pinned_version=None,
                manifest_version="mv-pin",
                entries=entries,
            )
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(video_enabled=True, manifest_version=" ", entries=entries)
        )
        is None
    )
    assert (
        build_guest_review_picture_payload(
            GuestReviewPictureRequest(
                video_enabled=True,
                manifest_version="mv-pin",
                entries=(
                    ReviewPictureManifestEntry(
                        tier="proxy_1080p_local", uri="/api/share/tok/1080p.mp4"
                    ),
                    ReviewPictureManifestEntry(tier="proxy_360p", uri="javascript:alert(1)"),
                ),
            )
        )
        is None
    )

    req = GuestReviewPictureRequest(
        video_enabled=True,
        deliver_listen=False,
        picture_enabled=True,
        manifest_version="mv-pin",
        entries=entries,
        guest_mode="view",
        share_capabilities=["play", "view"],
        pinned_version=pin,
        frozen_review=True,
        frozen_manifest=frozen_m,
        live_manifest=live_m,
        camera_id="cam_a",
        egress_budget=budget,
    )
    result = build_guest_review_picture_result(req)
    assert result is not None and result.manifest.stripped_count == 2
    wire: Mapping[str, Any] | None = build_guest_review_picture_payload(req)
    assert wire == {
        "enabled": True,
        "deliver_listen": False,
        "manifest": {
            "manifestVersion": "mv-pin",
            "entries": [
                {
                    "tier": "proxy_360p",
                    "uri": "/api/share/tok-1/video/360p/seg-000.mp4?h=aaa",
                    "segmentIndex": 0,
                    "segmentHash": "h0",
                    "bytes": 120_000,
                    "startSec": 0.0,
                    "endSec": 10.0,
                },
                {
                    "tier": "proxy_540p",
                    "uri": "/api/review/tok-1/video/540p/seg-000.mp4?h=bbb",
                    "segmentIndex": 0,
                    "segmentHash": "h0-540",
                    "bytes": 240_000,
                    "startSec": 0.0,
                    "endSec": 10.0,
                },
                {
                    "tier": "full_res_still",
                    "uri": "review/tok-1/stills/still-0.jpg",
                    "segmentIndex": 0,
                    "segmentHash": "h0-still",
                    "bytes": 45_000,
                    "startSec": 0.0,
                    "endSec": 10.0,
                },
            ],
        },
        "pinnedVersion": {
            "versionId": "v1",
            "versionLabel": "Cut 1",
            "manifestVersion": "mv-pin",
            "expectedSegmentHashes": [segs[0].hash, segs[1].hash],
        },
        "versionedManifests": {
            "frozenManifest": {
                "versionId": "v1",
                "manifestVersion": "mv-pin",
                "segments": [
                    {
                        "index": 0,
                        "hash": segs[0].hash,
                        "bytes": 100_000,
                        "startSec": 0.0,
                        "endSec": 10.0,
                    },
                    {
                        "index": 1,
                        "hash": segs[1].hash,
                        "bytes": 120_000,
                        "startSec": 10.0,
                        "endSec": 20.0,
                    },
                ],
            },
            "liveManifest": {
                "manifestVersion": "mv-live",
                "segments": [
                    {
                        "index": 0,
                        "hash": segs[0].hash,
                        "bytes": 100_000,
                        "startSec": 0.0,
                        "endSec": 10.0,
                    },
                    {
                        "index": 1,
                        "hash": segs[1].hash,
                        "bytes": 120_000,
                        "startSec": 10.0,
                        "endSec": 20.0,
                    },
                ],
            },
        },
        "cameraId": "cam_a",
        "egressBudget": {
            "capBytes": 80_000_000,
            "consumedBytes": 1_000_000,
            "nextSegmentBytes": 500_000,
        },
        "egressExhausted": False,
    }

    # Minimal payload omits optional fields cleanly without empty versionedManifests
    minimal_payload = build_guest_review_picture_payload(
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-min",
            entries=(
                ReviewPictureManifestEntry(tier="full_res_still", uri="review/tok/still.jpg"),
            ),
        )
    )
    assert minimal_payload == {
        "enabled": True,
        "deliver_listen": False,
        "manifest": {
            "manifestVersion": "mv-min",
            "entries": [{"tier": "full_res_still", "uri": "review/tok/still.jpg"}],
        },
    }

    # Trimmed pinnedVersion normalization and pin/frozen alignment mismatches fail closed
    untrimmed_pin = PinnedReviewPictureVersion(
        version_id=" v1 ",
        version_label=" Cut 1 ",
        manifest_version=" mv-pin ",
        expected_segment_hashes=(f" {segs[0].hash} ", f" {segs[1].hash} "),
    )
    normalized_wire = build_guest_review_picture_payload(
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=untrimmed_pin,
            frozen_manifest=frozen_m,
            egress_budget=evaluate_review_egress_budget(100, 100),
        )
    )
    assert normalized_wire is not None
    assert normalized_wire["pinnedVersion"] == {
        "versionId": "v1",
        "versionLabel": "Cut 1",
        "manifestVersion": "mv-pin",
        "expectedSegmentHashes": [segs[0].hash, segs[1].hash],
    }
    assert normalized_wire["egressExhausted"] is True

    # Pin without frozen_manifest (even frozen_review=False) & orphan frozen_manifest fail closed
    for bad_pin_req in (
        GuestReviewPictureRequest(
            video_enabled=True,
            frozen_review=False,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=pin,
            frozen_manifest=None,
        ),
        GuestReviewPictureRequest(
            video_enabled=True,
            frozen_review=False,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=None,
            frozen_manifest=frozen_m,
        ),
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-other",
            entries=entries,
            pinned_version=pin,
            frozen_manifest=frozen_m,
        ),
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=pin,
            frozen_manifest=VersionedReviewPictureManifest(
                version_id="v1", manifest_version="mv-mismatch", segments=segs
            ),
        ),
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=pin,
            frozen_manifest=VersionedReviewPictureManifest(
                version_id="v-other", manifest_version="mv-pin", segments=segs
            ),
        ),
        GuestReviewPictureRequest(
            video_enabled=True,
            manifest_version="mv-pin",
            entries=entries,
            pinned_version=PinnedReviewPictureVersion(
                version_id="v1",
                manifest_version="mv-pin",
                expected_segment_hashes=("tampered",),
            ),
            frozen_manifest=frozen_m,
        ),
    ):
        with pytest.raises(CodedValueError):
            build_guest_review_picture_payload(bad_pin_req)


def test_video_proxy_service_build_guest_review_picture_gating_and_sanitization(
    tmp_path: Any,
) -> None:
    from podcast_mcp.models import (
        Camera,
        CameraMedia,
        EpisodeProject,
        MediaStorage,
        SourceRecording,
        Track,
        VideoStreamInfo,
    )
    from podcast_mcp.services.media import VideoProxyService

    ws = tmp_path / "ep"
    ws.mkdir()
    fp = "abcd1234efgh5678"
    audio_only = EpisodeProject(
        meta={"name": "Audio", "workspace_dir": str(ws)},
        timeline={"tracks": [Track(id="t1", label="H")]},
    )
    cam_proj = EpisodeProject(
        meta={"name": "Video", "workspace_dir": str(ws)},
        sources=[
            SourceRecording(
                id="src_cam",
                label="Cam",
                path="raw/cam.mp4",
                duration_sec=12.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=12.0
                ),
                storage=MediaStorage(mode="copy", quick_fp=fp),
            )
        ],
        timeline={
            "tracks": [Track(id="t1", label="H")],
            "cameras": [
                Camera(
                    id="cam_main",
                    label="Main",
                    follows_track_id="t1",
                    media=[CameraMedia(id="cm1", source_id="src_cam")],
                )
            ],
        },
    )
    follow_whole_lane(cam_proj, offsets={"cm1": 0.0})
    svc = VideoProxyService(ws)
    cache_dir = svc.cache_location().cache_root / fp
    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=True,
            deliver_listen=False,
            capabilities=["play", "view"],
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )

    # Populate unsafe entries only first: must still return None.
    for rel, data in (
        ("proxies/1080p/seg_00000.mp4", b"1080p-local"),
        ("proxies/360p/part-seg_00000.mp4", b"part-temp"),
        ("sprites/sheet_0000.jpg", b"sprite-bytes"),
    ):
        p = cache_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    outside = tmp_path / "secret.mp4"
    outside.write_bytes(b"secret")
    (cache_dir / "proxies/360p/seg_00099.mp4").symlink_to(outside)

    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=True,
            deliver_listen=False,
            capabilities=["play", "view"],
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )

    # Add guest-safe 360p/540p proxies and stills (+ out-of-range segment/still filtered).
    for rel, data in (
        ("proxies/360p/seg_00000.mp4", b"360-s0"),
        ("proxies/360p/seg_00002.mp4", b"beyond-duration"),
        ("proxies/540p/seg_00000.mp4", b"540-s0"),
        ("proxies/540p/seg_00001.mp4", b"540-s1"),
        ("stills/still_0000001000.jpg", b"still-1s"),
        ("stills/still_0000005000.jpg", b"still-5s"),
        ("stills/still_0000099000.jpg", b"still-beyond"),
    ):
        p = cache_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    # Off-gate, audio-only, Deliver Listen, and missing 'view' capability return None.
    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=False,
            deliver_listen=False,
            capabilities=["play", "view"],
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )
    assert (
        svc.build_guest_review_picture(
            audio_only,
            token="tok 1",
            video_enabled=True,
            deliver_listen=False,
            capabilities=["play", "view"],
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )
    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=True,
            deliver_listen=True,
            capabilities=["play", "view"],
            guest_mode="deliver_listen",
            frozen_review=False,
        )
        is None
    )
    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=True,
            deliver_listen=False,
            capabilities=None,
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )
    assert (
        svc.build_guest_review_picture(
            cam_proj,
            token="tok 1",
            video_enabled=True,
            deliver_listen=False,
            capabilities=["play"],
            guest_mode="view",
            frozen_review=False,
        )
        is None
    )

    live = svc.build_guest_review_picture(
        cam_proj,
        token="tok 1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view", "comment"],
        guest_mode="comment",
        frozen_review=False,
        review_version_id="ver-1",
        review_version_label="Mix v1",
    )
    assert live is not None
    assert live["enabled"] is True
    assert live["deliver_listen"] is False
    assert live["cameraId"] == "cam_main"
    entries = live["manifest"]["entries"]
    assert [(e["tier"], e["segmentIndex"]) for e in entries] == [
        ("proxy_360p", 0),
        ("proxy_540p", 0),
        ("proxy_540p", 1),
        ("full_res_still", 0),
        ("full_res_still", 1),
    ]
    for e in entries:
        assert is_safe_guest_picture_uri(e["uri"])
        assert e["uri"].startswith(f"/api/review/tok%201/picture/{fp}/")
        assert "1080p" not in e["uri"] and "sprites" not in e["uri"] and "part-" not in e["uri"]
    assert [s["index"] for s in live["versionedManifests"]["liveManifest"]["segments"]] == [0, 1]
    assert "pinnedVersion" not in live

    frozen = svc.build_guest_review_picture(
        cam_proj,
        token="tok 1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=True,
        review_version_id="ver-1",
        review_version_label="Mix v1",
    )
    assert frozen is not None
    assert frozen["pinnedVersion"]["versionId"] == "ver-1"
    assert frozen["pinnedVersion"]["versionLabel"] == "Mix v1"
    assert frozen["pinnedVersion"]["manifestVersion"] == frozen["manifest"]["manifestVersion"]
    assert len(frozen["pinnedVersion"]["expectedSegmentHashes"]) == 2
    assert "liveManifest" not in frozen["versionedManifests"]

    # A published link still shows the previews that are left.
    (cache_dir / "proxies/360p/seg_00000.mp4").unlink()
    (cache_dir / "proxies/540p/seg_00000.mp4").unlink()
    gappy = svc.build_guest_review_picture(
        cam_proj,
        token="tok 1",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=True,
        review_version_id="ver-1",
    )
    assert gappy is not None
    assert len(gappy["pinnedVersion"]["expectedSegmentHashes"]) == 1


def test_video_proxy_service_multipart_camera_media_offsets_and_cross_part_gaps(
    tmp_path: Any,
) -> None:
    from podcast_mcp.models import (
        Camera,
        CameraMedia,
        EpisodeProject,
        MediaStorage,
        SourceRecording,
        Track,
        VideoStreamInfo,
    )
    from podcast_mcp.services.media import VideoProxyService

    ws = tmp_path / "ep_multi"
    ws.mkdir()
    fp1 = "1111aaaa2222bbbb"
    fp2 = "3333cccc4444dddd"
    proj = EpisodeProject(
        meta={"name": "Multipart", "workspace_dir": str(ws)},
        sources=[
            SourceRecording(
                id="src_m0",
                label="Part 0",
                path="raw/part0.mp4",
                duration_sec=10.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
                ),
                storage=MediaStorage(mode="copy", quick_fp=fp1),
            ),
            SourceRecording(
                id="src_m1",
                label="Part 1",
                path="raw/part1.mp4",
                duration_sec=12.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=12.0
                ),
                storage=MediaStorage(mode="copy", quick_fp=fp2),
            ),
        ],
        timeline={
            "tracks": [Track(id="t1", label="H")],
            "cameras": [
                Camera(
                    id="cam_multi",
                    label="Multi",
                    follows_track_id="t1",
                    media=[
                        CameraMedia(id="cm0", source_id="src_m0"),
                        CameraMedia(id="cm1", source_id="src_m1"),
                    ],
                )
            ],
        },
    )
    follow_whole_lane(proj, offsets={"cm0": 0.0, "cm1": -10.0})
    svc = VideoProxyService(ws)
    root = svc.cache_location().cache_root
    for fp, rel, data in (
        (fp1, "proxies/540p/seg_00000.mp4", b"m0-540-0"),
        (fp1, "stills/still_0000001000.jpg", b"m0-still-1s"),
        (fp2, "proxies/540p/seg_00000.mp4", b"m1-540-0"),
        (fp2, "proxies/540p/seg_00001.mp4", b"m1-540-1"),
        (fp2, "stills/still_0000002000.jpg", b"m1-still-2s"),
    ):
        p = root / fp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    live = svc.build_guest_review_picture(
        proj,
        token="tok-m",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=False,
        review_version_id="v1",
    )
    assert live is not None
    entries = live["manifest"]["entries"]
    assert [(e["tier"], e["segmentIndex"], e["startSec"], e["endSec"]) for e in entries] == [
        ("proxy_540p", 0, 0.0, 10.0),
        ("proxy_540p", 1, 10.0, 20.0),
        ("proxy_540p", 2, 20.0, 22.0),
        ("full_res_still", 0, 0.0, 10.0),
        ("full_res_still", 1, 10.0, 20.0),
    ]
    assert [s["index"] for s in live["versionedManifests"]["liveManifest"]["segments"]] == [0, 1, 2]

    frozen = svc.build_guest_review_picture(
        proj,
        token="tok-m",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=True,
        review_version_id="v1",
        review_version_label="Mix v1",
    )
    assert frozen is not None
    assert len(frozen["pinnedVersion"]["expectedSegmentHashes"]) == 3
    assert [s["index"] for s in frozen["versionedManifests"]["frozenManifest"]["segments"]] == [
        0,
        1,
        2,
    ]

    # Cross-part gap: m0 is 20s long missing seg_00001 while m1 only has seg_00000 -> [0, 2].
    proj.sources[0].duration_sec = 20.0
    assert proj.sources[0].video is not None
    proj.sources[0].video.duration_sec = 20.0
    follow_whole_lane(proj, offsets={"cm0": 0.0, "cm1": -20.0})
    (root / fp2 / "proxies/540p/seg_00001.mp4").unlink()
    with_gap = svc.build_guest_review_picture(
        proj,
        token="tok-m",
        video_enabled=True,
        deliver_listen=False,
        capabilities=["play", "view"],
        guest_mode="view",
        frozen_review=True,
        review_version_id="v1",
    )
    assert with_gap is not None
    shown = [e for e in with_gap["manifest"]["entries"] if e["tier"] == "proxy_540p"]
    assert [(e["segmentIndex"], e["startSec"], e["endSec"]) for e in shown] == [
        (0, 0.0, 10.0),
        (2, 20.0, 30.0),
    ]
    pinned = with_gap["versionedManifests"]["frozenManifest"]["segments"]
    assert [(s["index"], s["startSec"]) for s in pinned] == [(0, 0.0), (1, 20.0)]
    assert with_gap["pinnedVersion"]["expectedSegmentHashes"] == [s["hash"] for s in pinned]
