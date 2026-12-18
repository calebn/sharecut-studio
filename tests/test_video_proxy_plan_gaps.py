"""Gap-closing tests for proxy planning inputs, build-queue ordering, and manifest rejection."""

from __future__ import annotations

from typing import Any

import pytest
from tests.test_video_proxy_plan import _FP, _SHA_A, _SHA_B, _SHA_C

from podcast_mcp.engines.video_proxy_plan import (
    ManifestSegment,
    ManifestSpriteEntry,
    ManifestStillEntry,
    ProxyTier,
    build_video_manifest,
    compute_proxy_dimensions,
    estimate_max_segment_bytes,
    plan_proxy_build_queue,
)
from podcast_mcp.util.coded_error import CodedValueError


def _invalid(match: str, build: Any) -> None:
    with pytest.raises(CodedValueError, match=match) as exc:
        build()
    assert exc.value.code == "invalid_arguments"


def _seg(
    index: int = 0,
    start: float = 0.0,
    end: float = 10.0,
    *,
    key: str | None = None,
    size: int = 1_000_000,
) -> ManifestSegment:
    return ManifestSegment(
        index, start, end, _SHA_A, size, key or f"proxies/540p/seg_{index:05d}.mp4"
    )


def _manifest(segments: tuple[ManifestSegment, ...], **kwargs: Any) -> Any:
    return build_video_manifest(
        kwargs.pop("audience", "host"),
        _FP,
        kwargs.pop("duration_sec", 30.0),
        segments_by_tier={"proxy_540p": segments},
        **kwargs,
    )


def _indices(jobs: Any, tier: ProxyTier | None) -> list[int]:
    return [j.index for j in jobs if j.tier == tier]


def test_scalar_inputs_are_validated_with_named_fields() -> None:
    bad: Any = "yes"
    _invalid(
        "include_1080p_local must be a bool",
        lambda: plan_proxy_build_queue(_FP, 10.0, include_1080p_local=bad),
    )
    _invalid("duration_sec must be a finite number", lambda: plan_proxy_build_queue(_FP, bad))
    _invalid(
        "unsupported proxy tier 'yes'",
        lambda: compute_proxy_dimensions(1920, 1080, bad),
    )
    _invalid("spec must be a ProxyTierSpec", lambda: estimate_max_segment_bytes(bad))


def test_build_queue_walks_outward_from_playhead_at_either_end() -> None:
    at_end = plan_proxy_build_queue(_FP, 35.0, playhead_sec=35.0, tiers=("proxy_540p",))
    assert _indices(at_end, "proxy_540p") == [3, 2, 1, 0]
    assert [j.distance_from_playhead for j in at_end if j.tier == "proxy_540p"] == [0, 1, 2, 3]

    at_start = plan_proxy_build_queue(_FP, 35.0, playhead_sec=0.0, tiers=("proxy_540p",))
    assert _indices(at_start, "proxy_540p") == [0, 1, 2, 3]

    middle = plan_proxy_build_queue(_FP, 35.0, playhead_sec=15.0, tiers=("proxy_540p",))
    assert _indices(middle, "proxy_540p") == [1, 2, 0, 3]


def test_build_queue_dedupes_tiers_and_schedules_requested_1080p_last() -> None:
    jobs = plan_proxy_build_queue(
        _FP, 20.0, tiers=("proxy_540p", "proxy_540p", "proxy_1080p_local")
    )
    assert [j.priority for j in jobs] == sorted(j.priority for j in jobs)
    assert _indices(jobs, "proxy_540p") == [0, 1]
    local = [j for j in jobs if j.tier == "proxy_1080p_local"]
    assert [j.kind for j in local] == ["proxy_1080p_segment", "proxy_1080p_segment"]
    assert {j.priority for j in local} == {2}
    assert all(j.asset_key.startswith("proxies/1080p/") for j in local)

    without = plan_proxy_build_queue(_FP, 20.0, tiers=("proxy_540p",))
    assert not [j for j in without if j.tier == "proxy_1080p_local"]
    forced = plan_proxy_build_queue(_FP, 20.0, tiers=(), include_1080p_local=True)
    assert [j.kind for j in forced if j.priority == 2] == ["proxy_1080p_segment"] * 2


def test_build_queue_skips_cached_sprite_sheets_and_segments() -> None:
    full = plan_proxy_build_queue(_FP, 20.0, tiers=("proxy_540p",))
    sprite_keys = [j.asset_key for j in full if j.kind == "sprite_sheet"]
    assert sprite_keys == ["sprites/sheet_0000.jpg"]

    cached = plan_proxy_build_queue(
        _FP,
        20.0,
        tiers=("proxy_540p",),
        cached_keys=["sprites/sheet_0000.jpg", "proxies/540p/seg_00000.mp4"],
    )
    assert [j.kind for j in cached] == ["proxy_segment"]
    assert [j.index for j in cached] == [1]


def test_segment_rejects_non_increasing_bounds() -> None:
    _invalid(
        "ManifestSegment.end_sec \\(5.0\\) must be > start_sec \\(5.0\\)", lambda: _seg(0, 5.0, 5.0)
    )


def test_manifest_rejects_duplicate_and_out_of_range_segments() -> None:
    _invalid(
        "duplicate segment index 0 in tier proxy_540p",
        lambda: _manifest((_seg(0, 0.0, 10.0), _seg(0, 10.0, 20.0))),
    )
    _invalid(
        "segment 1 bounds out of order or exceed duration",
        lambda: _manifest((_seg(0, 0.0, 10.0), _seg(1, 8.0, 18.0))),
    )
    _invalid(
        "segment 0 bounds out of order or exceed duration",
        lambda: _manifest((_seg(0, 0.0, 40.0),)),
    )


def test_manifest_rejects_host_local_keys_for_non_host_audiences() -> None:
    leaked = _seg(0, key="proxies/1080p/seg_00000.mp4")
    for audience in ("share", "bucket"):
        _invalid(
            "host-local 1080p asset_key cannot be emitted",
            lambda audience=audience: _manifest((leaked,), audience=audience),
        )
    assert _manifest((leaked,), audience="host").tiers["proxy_540p"] == (leaked,)


def test_manifest_rejects_unknown_audience_duplicates_and_bad_hint() -> None:
    _invalid(
        "unsupported manifest audience 'public'", lambda: _manifest((_seg(),), audience="public")
    )
    sprite = ManifestSpriteEntry(0, _SHA_A, 1000, "sprites/sheet_0000.jpg")
    dup_sprite = ManifestSpriteEntry(0, _SHA_B, 2000, "sprites/sheet_0001.jpg")
    _invalid(
        "duplicate sprite sheet_index", lambda: _manifest((_seg(),), sprites=(sprite, dup_sprite))
    )
    still = ManifestStillEntry(500, _SHA_B, 1000, "stills/still_0000000500.jpg")
    dup_still = ManifestStillEntry(500, _SHA_C, 2000, "stills/still_0000000501.jpg")
    _invalid("duplicate still pts_ms", lambda: _manifest((_seg(),), stills=(still, dup_still)))
    _invalid(
        "host_media_hint must be a control-character-free string",
        lambda: _manifest((_seg(),), host_media_hint="line\nbreak"),
    )


def test_manifest_hint_is_trimmed_and_blank_hint_is_dropped() -> None:
    trimmed = _manifest((_seg(),), host_media_hint="  card-a  ")
    assert trimmed.host_media_hint == "card-a"
    blank = _manifest((_seg(),), host_media_hint="   ")
    assert blank.host_media_hint is None
    assert "host_media_hint" not in blank.to_dict()
    assert trimmed.manifest_version != blank.manifest_version
