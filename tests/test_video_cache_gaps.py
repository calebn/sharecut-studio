from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.disk_usage_fake import DiskUsage, fake_disk_usage

from podcast_mcp.engines import video_cache
from podcast_mcp.engines.video_cache import (
    EvictionResult,
    VideoCacheBucketStats,
    compute_cache_budget_bytes,
    detect_cloud_sync_provider,
    ensure_cache_entry,
    evict_lru,
    inspect_cache_storage,
    resolve_video_cache_location,
    touch_entry,
)
from podcast_mcp.util.coded_error import CodedValueError


def test_to_dict_serializes_paths_tuples_and_nested_stats(tmp_path: Path) -> None:
    location = resolve_video_cache_location(tmp_path / "show")
    assert location.to_dict() == {
        "workspace_root": str((tmp_path / "show").resolve()),
        "cache_root": str(location.cache_root),
        "redirected_for_cloud_sync": False,
        "cloud_sync_provider": None,
        "workspace_key": location.workspace_key,
    }

    stats = VideoCacheBucketStats(1, 2, 3, 4, 5, 6)
    assert stats.to_dict()["total_bytes"] == 21
    assert stats.to_dict()["sprites_bytes"] == 4

    eviction = EvictionResult(("fp_a",), ("fp_b",), (), 10, 30, 20, 25)
    assert eviction.to_dict()["evicted_quick_fps"] == ["fp_a"]
    assert eviction.to_dict()["skipped_active_quick_fps"] == ["fp_b"]
    assert eviction.to_dict()["skipped_unsafe_entries"] == []

    summary = inspect_cache_storage(location, disk_usage=fake_disk_usage(1_000, 500))
    summary_dict = summary.to_dict()
    assert summary_dict["cache_root"] == str(location.cache_root)
    assert summary_dict["buckets"]["total_bytes"] == 0


def test_serialize_value_recurses_into_dicts_and_the_mixin_rejects_non_dataclasses() -> None:
    nested = {"path": Path("/a/b"), "pair": (Path("/c"), 2), "plain": 7}
    assert video_cache._serialize_value(nested) == {
        "path": "/a/b",
        "pair": ["/c", 2],
        "plain": 7,
    }
    with pytest.raises(TypeError, match="expected dataclass instance"):
        video_cache._DictMixin().to_dict()
    with pytest.raises(TypeError, match="expected dataclass instance"):
        video_cache._DictMixin.to_dict(VideoCacheBucketStats)


def test_cloudstorage_segment_without_a_known_child_falls_back_to_generic_label(
    tmp_path: Path,
) -> None:
    unknown_child = tmp_path / "Library" / "CloudStorage" / "SomeVendor-Drive" / "ep1"
    unknown_child.mkdir(parents=True)
    assert detect_cloud_sync_provider(unknown_child) == "CloudStorage"

    bare = tmp_path / "Library2" / "CloudStorage"
    bare.mkdir(parents=True)
    assert detect_cloud_sync_provider(bare) == "CloudStorage"

    assert video_cache._cloud_provider_for_segment("   ", "Dropbox") is None


def test_budget_probe_walks_up_to_the_nearest_existing_ancestor(tmp_path: Path) -> None:
    seen: list[Path] = []

    def _probe(path: Path) -> DiskUsage:
        seen.append(path)
        return DiskUsage(total=1_000, used=400, free=600)

    budget, total, free = compute_cache_budget_bytes(
        tmp_path / "missing" / "deeper" / "still", disk_usage=_probe
    )
    assert seen == [tmp_path]
    assert (budget, total, free) == (100, 1_000, 600)


def test_budget_clamps_negative_probe_values_to_zero(tmp_path: Path) -> None:
    def _probe(_path: Path) -> DiskUsage:
        return DiskUsage(total=-5, used=0, free=-9)

    assert compute_cache_budget_bytes(tmp_path, disk_usage=_probe) == (0, 0, 0)


def test_ensure_cache_entry_creates_missing_workspace_segments(tmp_path: Path) -> None:
    ws = tmp_path / "ws_fresh"
    ws.mkdir()
    cache_root = ws / "artifacts" / "video"

    entry_dir = ensure_cache_entry(cache_root, "fp_fresh_entry01", workspace_root=ws, now_ms=5)

    assert entry_dir == (cache_root / "fp_fresh_entry01").resolve()
    assert (entry_dir / "manifest.json").is_file()


def test_cache_root_escaping_workspace_lexically_is_rejected(tmp_path: Path) -> None:
    ws = tmp_path / "ws_escape"
    ws.mkdir()
    outside = tmp_path / "outside_cache"
    outside.mkdir()

    with pytest.raises(CodedValueError, match="cache path escapes workspace") as excinfo:
        ensure_cache_entry(ws / ".." / "outside_cache", "fp_escape_entry1", workspace_root=ws)

    assert excinfo.value.code == "unsafe_video_cache_path"
    assert list(outside.iterdir()) == []


def test_symlinked_parent_directory_of_cache_root_is_rejected(tmp_path: Path) -> None:
    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    link_parent.symlink_to(real_parent)

    with pytest.raises(CodedValueError, match="symlinked video cache parent") as excinfo:
        ensure_cache_entry(link_parent / "video", "fp_parent_link01")

    assert excinfo.value.code == "unsafe_video_cache_path"
    assert list(real_parent.iterdir()) == []


def test_cache_root_swapped_for_a_symlink_while_being_created_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    cache_root = tmp_path / "cache_root"
    real_mkdir = Path.mkdir

    def _racing_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self == cache_root:
            self.symlink_to(victim)
            return
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "mkdir", _racing_mkdir)

    with pytest.raises(CodedValueError, match="refusing symlinked video cache root") as excinfo:
        ensure_cache_entry(cache_root, "fp_race_entry001")

    assert excinfo.value.code == "unsafe_video_cache_path"
    assert list(victim.iterdir()) == []


def test_assert_safe_rel_segments_rejects_dotdot_escape(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()

    with pytest.raises(CodedValueError, match="cache path escaped root") as excinfo:
        video_cache._assert_safe_rel_segments(base, ("..",))

    assert excinfo.value.code == "unsafe_video_cache_path"


def test_storage_counts_unbucketed_files_and_ignores_special_files(tmp_path: Path) -> None:
    location = resolve_video_cache_location(tmp_path / "show_other")
    entry = ensure_cache_entry(location.cache_root, "fp_other_bytes01")
    manifest_bytes = (entry / "manifest.json").stat().st_size
    (entry / "stray.bin").write_bytes(b"y" * 123)
    os.mkfifo(entry / "pipe.fifo")

    summary = inspect_cache_storage(location, disk_usage=fake_disk_usage(1_000_000, 500_000))

    assert summary.entry_count == 1
    assert summary.buckets.other_bytes == 123 + manifest_bytes
    assert summary.buckets.proxies_540p_bytes == 0
    assert summary.total_used_bytes == 123 + manifest_bytes


def test_storage_treats_unreadable_directories_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = resolve_video_cache_location(tmp_path / "show_oserror")
    fp = "fp_unreadable001"
    ensure_cache_entry(location.cache_root, fp, now_ms=1)
    sprite_file = location.cache_root / fp / "sprites" / "sheet.jpg"
    sprite_file.write_bytes(b"s" * 40)
    blocked = (location.cache_root / fp / "stills").resolve()
    real_scandir = os.scandir

    def _scandir(path: str | os.PathLike[str]) -> object:
        if Path(path) == blocked:
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(video_cache.os, "scandir", _scandir)

    summary = inspect_cache_storage(location, disk_usage=fake_disk_usage(1_000_000, 500_000))

    assert summary.buckets.sprites_bytes == 40
    assert summary.buckets.stills_bytes == 0


@pytest.mark.parametrize("manifest_kind", ["symlink", "corrupt", "missing", "another name"])
def test_only_a_folder_whose_manifest_has_its_name_is_an_entry(
    tmp_path: Path, manifest_kind: str
) -> None:
    location = resolve_video_cache_location(tmp_path / f"show_{manifest_kind}")
    probe = fake_disk_usage(1_000, 500)
    bad_fp = "fp_bad_manifest01"
    good_fp = "fp_good_manifest1"
    for fp in (bad_fp, good_fp):
        ensure_cache_entry(location.cache_root, fp, now_ms=900)
        (location.cache_root / fp / "stills" / "s.jpg").write_bytes(b"z" * 60)
    touch_entry(location.cache_root, good_fp, now_ms=950)

    manifest = location.cache_root / bad_fp / "manifest.json"
    manifest.unlink()
    if manifest_kind == "symlink":
        decoy = tmp_path / "decoy_manifest.json"
        decoy.write_text('{"last_accessed_ms": 999999, "created_ms": 999999}')
        manifest.symlink_to(decoy)
    elif manifest_kind == "corrupt":
        manifest.write_text("{not json")
    elif manifest_kind == "another name":
        manifest.write_text((location.cache_root / good_fp / "manifest.json").read_text())

    assert inspect_cache_storage(location, disk_usage=probe).entry_count == 1

    result = evict_lru(
        location.cache_root,
        target_bytes=0,
        disk_usage=probe,
        workspace_root=location.workspace_root,
    )

    assert (result.evicted_quick_fps, result.skipped_unsafe_entries) == ((good_fp,), (bad_fp,))
    assert (location.cache_root / bad_fp / "stills" / "s.jpg").exists()
    if manifest_kind != "symlink":  # building there again makes it one
        touch_entry(location.cache_root, bad_fp)
        assert inspect_cache_storage(location, disk_usage=probe).entry_count == 1


def test_evict_on_missing_cache_root_is_a_no_op(tmp_path: Path) -> None:
    missing_root = tmp_path / "never_created" / "video"

    result = evict_lru(missing_root, target_bytes=0, disk_usage=fake_disk_usage(2_000, 1_000))

    assert result.evicted_quick_fps == ()
    assert result.skipped_unsafe_entries == ()
    assert result.bytes_before == 0
    assert result.bytes_freed == 0
    assert result.budget_bytes == 200


def test_safe_delete_refuses_non_directories_and_foreign_entries(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    stray_file = root / "fp_not_a_dir0001"
    stray_file.write_bytes(b"data")
    assert video_cache._safe_delete_cache_entry(root.resolve(), stray_file, None) is False
    assert stray_file.exists()

    foreign_root = tmp_path / "foreign_root"
    foreign_entry = foreign_root / "fp_foreign_entry1"
    foreign_entry.mkdir(parents=True)
    (foreign_entry / "keep.bin").write_bytes(b"keep")
    assert video_cache._safe_delete_cache_entry(root.resolve(), foreign_entry, None) is False
    assert (foreign_entry / "keep.bin").exists()


def test_eviction_reports_entries_it_could_not_delete_as_unsafe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = resolve_video_cache_location(tmp_path / "show_undeletable")
    fp = "fp_undeletable001"
    ensure_cache_entry(location.cache_root, fp, now_ms=1)
    (location.cache_root / fp / "sprites" / "s.jpg").write_bytes(b"q" * 80)
    monkeypatch.setattr(video_cache, "_safe_delete_cache_entry", lambda *_a, **_k: False)

    result = evict_lru(
        location.cache_root,
        target_bytes=0,
        disk_usage=fake_disk_usage(1_000, 500),
        workspace_root=location.workspace_root,
    )

    assert result.evicted_quick_fps == ()
    assert result.skipped_unsafe_entries == (fp,)
    assert result.bytes_freed == 0
    assert (location.cache_root / fp / "sprites" / "s.jpg").exists()
