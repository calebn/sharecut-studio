from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.disk_usage_fake import fake_disk_usage

from podcast_mcp.engines.video_cache import (
    CACHE_BUCKET_RELPATHS,
    MAX_CACHE_BUDGET_BYTES,
    CacheBucket,
    compute_cache_budget_bytes,
    detect_cloud_sync_provider,
    ensure_cache_entry,
    evict_lru,
    inspect_cache_storage,
    resolve_cache_bucket_path,
    resolve_video_cache_location,
    touch_entry,
    validate_cache_filename,
    validate_quick_fp,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

GIB = 1024 * 1024 * 1024

FP_OLD = "oldentry1234"


def _manifest(entry_dir: Path) -> dict[str, Any]:
    return dict(json.loads((entry_dir / "manifest.json").read_text(encoding="utf-8")))


def _seed_bucket_file(
    cache_root: Path,
    quick_fp: str,
    bucket: CacheBucket,
    filename: str,
    size: int,
    *,
    now_ms: int,
) -> Path:
    ensure_cache_entry(cache_root, quick_fp, now_ms=now_ms)
    touch_entry(cache_root, quick_fp, now_ms=now_ms)
    target = resolve_cache_bucket_path(cache_root, quick_fp, bucket, filename)
    with open(target, "wb") as handle:
        handle.write(b"x" * size)
    return target


@pytest.mark.parametrize(
    ("rel_parts", "expected_provider"),
    [
        (("Dropbox", "Shows", "ep1"), "Dropbox"),
        (("Library", "Mobile Documents", "com~apple~CloudDocs", "ep1"), "iCloud Drive"),
        (("iCloud Drive", "Shows", "ep1"), "iCloud Drive"),
        (("OneDrive - Acme Studio", "Podcasts", "ep1"), "OneDrive"),
        (("Google Drive", "My Drive", "ep1"), "Google Drive"),
        (("Library", "CloudStorage", "Box-Box", "ep1"), "Box"),
        (("pCloud Drive", "ep1"), "pCloud"),
        (("Nextcloud", "ep1"), "Nextcloud"),
        (("Syncthing", "ep1"), "Syncthing"),
    ],
)
def test_cloud_sync_workspace_redirects_to_local_cache(
    tmp_path: Path, rel_parts: tuple[str, ...], expected_provider: str
) -> None:
    workspace = tmp_path.joinpath(*rel_parts)
    workspace.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "home"

    with host_platform.using(replace(host_platform.MACOS, app_container=True)):
        location = resolve_video_cache_location(workspace, home=home)

    assert detect_cloud_sync_provider(workspace) == expected_provider
    assert location.redirected_for_cloud_sync is True
    assert location.cloud_sync_provider == expected_provider
    expected_base = (home / "Library" / "Caches" / "ShareCut" / "video").resolve()
    assert location.cache_root.is_relative_to(expected_base)
    assert not location.cache_root.is_relative_to(workspace.resolve())


def test_local_workspace_uses_artifacts_video_without_false_positives(tmp_path: Path) -> None:
    # "sandbox_project" / "nextcloud_notes" must NOT trigger false-positive cloud sync redirect.
    for folder_name in ("sandbox_project", "nextcloud_notes", "pcloud_local"):
        workspace = tmp_path / folder_name / "ep42"
        workspace.mkdir(parents=True, exist_ok=True)

        location = resolve_video_cache_location(workspace, home=tmp_path / "home")
        assert detect_cloud_sync_provider(workspace) is None
        assert location.redirected_for_cloud_sync is False
        assert location.cloud_sync_provider is None
        assert location.cache_root == workspace.resolve() / "artifacts" / "video"


def test_quick_fp_and_filename_validation_rejects_traversal() -> None:
    assert validate_quick_fp("a1b2c3d4e5f60708") == "a1b2c3d4e5f60708"
    for bad_fp in ("", ".", "..", "../raw", "a/b/cdef", "abc", "-badprefix", "with space_1"):
        with pytest.raises(ValueError, match="invalid quick_fp"):
            validate_quick_fp(bad_fp)

    assert validate_cache_filename("proxy_540p.mp4") == "proxy_540p.mp4"
    for bad_name in ("", ".", "..", "../secret.txt", "sub/file.mp4", "a\\b.mp4"):
        with pytest.raises(ValueError, match="invalid cache filename"):
            validate_cache_filename(bad_name)


def test_layout_creation_atomic_manifest_and_1080p_local_only(tmp_path: Path) -> None:
    cache_root = tmp_path / "artifacts" / "video"
    quick_fp = "qfp_0123456789ab"
    entry_dir = ensure_cache_entry(cache_root, quick_fp, now_ms=1_000)

    for rel_parts in CACHE_BUCKET_RELPATHS.values():
        assert entry_dir.joinpath(*rel_parts).is_dir()

    manifest = _manifest(entry_dir)
    assert manifest["quick_fp"] == quick_fp
    assert manifest["last_accessed_ms"] == 1_000
    assert manifest["buckets"]["proxies_1080p"]["local_only"] is True
    assert manifest["buckets"]["proxies_540p"]["local_only"] is False

    updated = touch_entry(cache_root, quick_fp, now_ms=9_500)
    assert updated["last_accessed_ms"] == 9_500
    assert _manifest(entry_dir)["last_accessed_ms"] == 9_500


def test_budget_formula_caps_at_min_20gib_or_10_percent_volume(tmp_path: Path) -> None:
    budget_small, total_small, free_small = compute_cache_budget_bytes(
        tmp_path, disk_usage=fake_disk_usage(100 * GIB, 40 * GIB)
    )
    assert budget_small == 10 * GIB
    assert total_small == 100 * GIB
    assert free_small == 40 * GIB

    budget_large, _, _ = compute_cache_budget_bytes(
        tmp_path, disk_usage=fake_disk_usage(1000 * GIB, 500 * GIB)
    )
    assert budget_large == MAX_CACHE_BUDGET_BYTES


def test_lru_eviction_preserves_pinned_active_entries_and_evicts_oldest(tmp_path: Path) -> None:
    ws = tmp_path / "show"
    location = resolve_video_cache_location(ws)

    # Budget = 10% of 1_000_000 bytes = 100_000 bytes (swamps small manifest.json sidecars).
    probe = fake_disk_usage(1_000_000, 500_000)

    fp_oldest_pinned = "fp_oldest_pinned1"
    fp_mid = "fp_middle_evict2"
    fp_newest = "fp_newest_keep33"

    _seed_bucket_file(
        location.cache_root, fp_oldest_pinned, "proxies_540p", "seg.mp4", 60_000, now_ms=100
    )
    _seed_bucket_file(location.cache_root, fp_mid, "proxies_540p", "seg.mp4", 50_000, now_ms=200)
    _seed_bucket_file(location.cache_root, fp_newest, "sprites", "sheet.jpg", 30_000, now_ms=300)

    # Touch fp_newest later so fp_mid is the oldest non-pinned entry (> 100_000 budget).
    touch_entry(location.cache_root, fp_newest, now_ms=400)
    before = inspect_cache_storage(location, active_quick_fps=[fp_oldest_pinned], disk_usage=probe)
    mid_total = (
        before.total_used_bytes
        - 60_000
        - 30_000
        - (before.pinned_bytes - 60_000)
        - (before.reclaimable_bytes - 50_000 - 30_000)
    )

    result = evict_lru(
        location.cache_root,
        active_quick_fps=[fp_oldest_pinned],
        disk_usage=probe,
        workspace_root=location.workspace_root,
    )
    assert result.budget_bytes == 100_000
    assert result.bytes_before == before.total_used_bytes
    assert result.evicted_quick_fps == (fp_mid,)
    assert result.skipped_active_quick_fps == (fp_oldest_pinned,)
    assert result.bytes_freed >= 50_000
    assert result.bytes_freed == mid_total or result.bytes_after <= result.budget_bytes
    assert result.bytes_after <= result.budget_bytes
    assert (location.cache_root / fp_oldest_pinned).exists()
    assert not (location.cache_root / fp_mid).exists()
    assert (location.cache_root / fp_newest).exists()


def test_the_1080p_files_of_active_cameras_go_last_and_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = resolve_video_cache_location(tmp_path / "show")
    root = location.cache_root
    probe = fake_disk_usage(1_000_000, 500_000)
    for fp, now in (("fp_active_older", 100), ("fp_active_newer", 200)):
        _seed_bucket_file(root, fp, "proxies_1080p", "seg_00002.mp4", 60_000, now_ms=now)
        _seed_bucket_file(root, fp, "proxies_540p", "seg.mp4", 5_000, now_ms=now)
    _seed_bucket_file(root, "fp_unused_entry", "proxies_1080p", "seg_00002.mp4", 5_000, now_ms=300)
    active = ["fp_active_older", "fp_active_newer"]

    def large(fp: str) -> bool:
        return (root / fp / "proxies" / "1080p" / "seg_00002.mp4").exists()

    kept = inspect_cache_storage(location, active_quick_fps=active, disk_usage=probe)
    loose = inspect_cache_storage(
        location, active_quick_fps=active, disk_usage=probe, keep_1080p=False
    )
    assert loose.reclaimable_bytes == kept.reclaimable_bytes + 120_000
    assert loose.pinned_bytes == kept.pinned_bytes - 120_000

    evict_lru(root, active_quick_fps=active, disk_usage=probe)
    assert not (root / "fp_unused_entry").exists()
    assert large("fp_active_older")

    one = evict_lru(root, active_quick_fps=active, disk_usage=probe, keep_1080p=False)
    assert one.bytes_freed == 60_000
    assert (large("fp_active_older"), large("fp_active_newer")) == (False, True)

    # A build is writing one file, and Windows will not delete one that is playing.
    folder = root / "fp_active_newer" / "proxies" / "1080p"
    for name in ("part-seg_00001.mp4", "seg_00000.mp4"):
        (folder / name).write_bytes(b"x")
    real_unlink = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path.name == "seg_00000.mp4":
            raise PermissionError(path.name)
        real_unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    evict_lru(root, target_bytes=0, active_quick_fps=active, disk_usage=probe, keep_1080p=False)
    assert sorted(file.name for file in folder.iterdir()) == ["part-seg_00001.mp4", "seg_00000.mp4"]
    assert all((root / fp / "proxies" / "540p" / "seg.mp4").exists() for fp in active)


def test_a_linked_1080p_folder_is_left_alone(tmp_path: Path) -> None:
    location = resolve_video_cache_location(tmp_path / "show")
    root = location.cache_root
    _seed_bucket_file(root, "fp_active_link", "proxies_540p", "seg.mp4", 5_000, now_ms=100)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.mp4").write_bytes(b"x")
    folder = root / "fp_active_link" / "proxies" / "1080p"
    if folder.exists():
        folder.rmdir()
    folder.symlink_to(outside, target_is_directory=True)
    evict_lru(root, target_bytes=0, active_quick_fps=["fp_active_link"], keep_1080p=False)
    assert (outside / "keep.mp4").exists()


def test_eviction_skips_an_entry_that_a_build_is_writing_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = resolve_video_cache_location(tmp_path / "show")
    root = location.cache_root
    _seed_bucket_file(root, "fp_being_built", "proxies_540p", "seg.mp4", 400, now_ms=100)
    _seed_bucket_file(root, "fp_idle_entry", "proxies_540p", "seg.mp4", 300, now_ms=200)
    busy_dir = root / "fp_being_built" / "proxies" / "540p"
    late = busy_dir / "part-late.mp4"
    real_rmdir = Path.rmdir

    def rmdir(self: Path) -> None:
        if self == busy_dir:
            late.write_bytes(b"x" * 50)  # published between the listing and the rmdir
        real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", rmdir)
    result = evict_lru(root, target_bytes=0, disk_usage=fake_disk_usage(10_000, 5_000))

    assert result.evicted_quick_fps == ("fp_idle_entry",)
    assert result.skipped_unsafe_entries == ("fp_being_built",)
    assert late.exists()
    # Its manifest goes last, so the next eviction still knows it.
    left = 50 + (root / "fp_being_built" / "manifest.json").stat().st_size
    assert result.bytes_after == left
    assert result.bytes_freed == result.bytes_before - left


def test_eviction_never_touches_protected_paths_or_symlinks(tmp_path: Path) -> None:
    ws = tmp_path / "show_protected"
    protected_files: list[Path] = []
    for rel in (
        "raw/camera_a.mov",
        "export/final_4k.mp4",
        "exports/podcast.mp3",
        "staging/chunk_01.part",
        "artifacts/review/guest.mp4",
        "artifacts/session/host.wav",
    ):
        target = ws / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(b"important-data")
        protected_files.append(target)

    location = resolve_video_cache_location(ws)
    fp_real = "fp_real_cached_01"
    _seed_bucket_file(location.cache_root, fp_real, "proxies_540p", "p.mp4", 400, now_ms=100)
    _seed_bucket_file(location.cache_root, fp_real, "proxies_1080p", "hd.mp4", 300, now_ms=100)

    # Plant adversarial symlinks inside cache_root pointing to protected files/dirs.
    symlink_entry = location.cache_root / "fp_symlink_entry"
    symlink_entry.symlink_to(ws / "raw")

    nested_dir_link = location.cache_root / fp_real / "sprites" / "escape_dir"
    nested_dir_link.symlink_to(ws / "export")

    nested_file_link = location.cache_root / fp_real / "stills" / "escape_file.mov"
    nested_file_link.symlink_to(ws / "raw" / "camera_a.mov")

    # Symlink entry cannot be opened via bucket path resolution.
    with pytest.raises(ValueError, match="refusing symlinked cache entry"):
        resolve_cache_bucket_path(location.cache_root, "fp_symlink_entry", "sprites", "a.jpg")

    with pytest.raises(CodedValueError, match="refusing symlinked cache path"):
        resolve_cache_bucket_path(location.cache_root, fp_real, "stills", "escape_file.mov")

    probe = fake_disk_usage(10_000, 5_000)
    freed = evict_lru(location.cache_root, target_bytes=0, workspace_root=ws, disk_usage=probe)

    assert freed.evicted_quick_fps == (fp_real,)
    assert freed.bytes_freed >= 700
    assert not (location.cache_root / fp_real).exists()
    # Symlinked root entry is skipped cleanly; every protected file stays untouched.
    assert symlink_entry.is_symlink()
    for path in protected_files:
        assert path.exists()
        with open(path, "rb") as handle:
            assert handle.read() == b"important-data"

    # Refusing a cache_root located inside a protected directory fails closed.
    raw_evict = evict_lru(ws / "raw", target_bytes=0, workspace_root=ws, disk_usage=probe)
    assert raw_evict.evicted_quick_fps == ()
    assert (ws / "raw" / "camera_a.mov").exists()


def test_inspect_storage_breakdown(tmp_path: Path) -> None:
    ws = tmp_path / "Dropbox" / "My Show"
    local_base = tmp_path / "local_caches"
    location = resolve_video_cache_location(ws, local_cache_base=local_base)
    probe = fake_disk_usage(10_000, 4_000)

    fp_pin = "fp_active_clip01"
    fp_old = "fp_old_clip00002"
    fp_new = "fp_new_clip00003"

    _seed_bucket_file(location.cache_root, fp_pin, "proxies_540p", "540.mp4", 200, now_ms=50)
    _seed_bucket_file(location.cache_root, fp_pin, "proxies_1080p", "1080.mp4", 350, now_ms=50)
    _seed_bucket_file(location.cache_root, fp_old, "proxies_360p", "360.mp4", 400, now_ms=100)
    _seed_bucket_file(location.cache_root, fp_new, "sprites", "spr.jpg", 150, now_ms=200)
    _seed_bucket_file(location.cache_root, fp_new, "stills", "still.jpg", 50, now_ms=200)

    summary = inspect_cache_storage(location, active_quick_fps=[fp_pin], disk_usage=probe)
    assert summary.redirected_for_cloud_sync is True
    assert summary.cloud_sync_provider == "Dropbox"
    assert summary.budget_bytes == 1_000
    assert summary.over_budget is True
    assert summary.entry_count == 3
    assert summary.buckets.proxies_540p_bytes == 200
    assert summary.buckets.proxies_1080p_bytes == 350
    assert summary.buckets.proxies_360p_bytes == 400
    assert summary.buckets.sprites_bytes == 150
    assert summary.buckets.stills_bytes == 50
    assert summary.pinned_bytes >= 550
    assert summary.reclaimable_bytes >= 600


def test_cache_root_and_intermediate_dir_symlinks_fail_closed(tmp_path: Path) -> None:
    # B1 regression: symlinked <ws>/artifacts/video or <ws>/artifacts MUST NOT touch victim files.
    victim = tmp_path / "victim_documents"
    (victim / "tax_2026").mkdir(parents=True)
    w2 = victim / "tax_2026" / "w2.pdf"
    with open(w2, "wb") as handle:
        handle.write(b"tax-secret")

    ws1 = tmp_path / "ws_link_leaf"
    (ws1 / "artifacts").mkdir(parents=True)
    (ws1 / "artifacts" / "video").symlink_to(victim)
    loc1 = resolve_video_cache_location(ws1)
    freed1 = evict_lru(
        loc1.cache_root,
        target_bytes=0,
        workspace_root=ws1,
        disk_usage=fake_disk_usage(10_000, 5_000),
    )
    assert freed1.evicted_quick_fps == ()
    assert w2.exists()

    ws2 = tmp_path / "ws_link_parent"
    ws2.mkdir()
    victim_parent = tmp_path / "victim_parent"
    (victim_parent / "video" / "fp_0123456789").mkdir(parents=True)
    victim_file = victim_parent / "video" / "fp_0123456789" / "keep.txt"
    with open(victim_file, "wb") as handle:
        handle.write(b"keep-me")
    (ws2 / "artifacts").symlink_to(victim_parent)
    loc2 = resolve_video_cache_location(ws2)
    freed2 = evict_lru(
        loc2.cache_root,
        target_bytes=0,
        workspace_root=ws2,
        disk_usage=fake_disk_usage(10_000, 5_000),
    )
    assert freed2.evicted_quick_fps == ()
    assert victim_file.exists()

    # B2 regression: symlinked intermediate <entry>/proxies -> <ws>/raw MUST NOT create <ws>/raw/540p.
    ws3 = tmp_path / "ws_inter_link"
    (ws3 / "raw").mkdir(parents=True)
    loc3 = resolve_video_cache_location(ws3)
    entry_dir = ensure_cache_entry(loc3.cache_root, "fp_safe_entry01")
    for sub in ("540p", "360p", "1080p"):
        (entry_dir / "proxies" / sub).rmdir()
    (entry_dir / "proxies").rmdir()
    (entry_dir / "proxies").symlink_to(ws3 / "raw")

    with pytest.raises(CodedValueError, match="refusing symlinked cache path"):
        ensure_cache_entry(loc3.cache_root, "fp_safe_entry01", workspace_root=ws3)
    assert not (ws3 / "raw" / "540p").exists()
    with pytest.raises(CodedValueError, match="refusing symlinked cache path"):
        resolve_cache_bucket_path(
            loc3.cache_root, "fp_safe_entry01", "proxies_540p", "seg.mp4", workspace_root=ws3
        )


def test_an_eviction_removes_what_a_killed_build_left_half_made(tmp_path: Path) -> None:
    location = resolve_video_cache_location(tmp_path / "show")
    entry = ensure_cache_entry(location.cache_root, FP_OLD)
    left, running = (entry / "proxies/540p" / f"part-seg_0000{n}-77.mp4" for n in (0, 1))
    for part in (left, running):
        part.write_bytes(b"half")
    yesterday = time.time() - 24 * 60 * 60
    os.utime(left, (yesterday, yesterday))
    evict_lru(location.cache_root, active_quick_fps=(FP_OLD,))
    assert not left.exists() and running.exists()


def test_an_entry_that_could_not_go_whole_still_counts_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = resolve_video_cache_location(tmp_path / "show").cache_root
    _seed_bucket_file(root, FP_OLD, "proxies_540p", "seg_00000.mp4", 100, now_ms=1)
    real_unlink = Path.unlink

    def in_use(self: Path, missing_ok: bool = False) -> None:
        if self.name == "seg_00000.mp4":
            raise PermissionError("a player has it open")
        real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", in_use)
        assert evict_lru(root, target_bytes=0).evicted_quick_fps == ()
    assert evict_lru(root, target_bytes=0).evicted_quick_fps == (FP_OLD,)
