"""Previews in the project folder when the project moves, and when a cloud drive syncs it (#6034)."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from podcast_mcp.engines import video_cache_project
from podcast_mcp.engines.video_cache import ensure_cache_entry, resolve_video_cache_location
from podcast_mcp.engines.video_cache_project import (
    drop_everywhere,
    link_location,
    move_previews,
)

FP, FP_BOTH = "onlyhere1234", "bothplaces12"
SEG = "proxies/540p/seg_00000.mp4"


def _cache(workspace: Path, local: Path) -> Path:
    return resolve_video_cache_location(workspace, local_cache_base=local).cache_root


def _preview(root: Path, quick_fp: str, data: bytes) -> Path:
    file = ensure_cache_entry(root, quick_fp) / SEG
    file.write_bytes(data)
    return file


@pytest.mark.parametrize(
    ("old", "new"),
    [("plain", "Dropbox"), ("Dropbox", "plain"), ("Dropbox", "OneDrive"), ("plain", "other")],
)
def test_previews_follow_a_moved_project(tmp_path: Path, old: str, new: str) -> None:
    before, after, local = tmp_path / old / "show", tmp_path / new / "show", tmp_path / "local"
    before.mkdir(parents=True)
    after.parent.mkdir()
    _preview(_cache(before, local), FP, b"made before the move")

    before.rename(after)
    move_previews(before, after, local_cache_base=local)

    assert (_cache(after, local) / FP / SEG).read_bytes() == b"made before the move"
    assert len(list(tmp_path.rglob("seg_*"))) == 1


def test_a_move_takes_only_real_entries_and_removes_nothing(tmp_path: Path) -> None:
    before, after, local = tmp_path / "show", tmp_path / "Dropbox" / "show", tmp_path / "local"
    in_project = after / "artifacts" / "video"
    _preview(in_project, FP, b"moves")
    _preview(in_project, FP_BOTH, b"stays")
    made_since = _preview(_cache(after, local), FP_BOTH, b"made since")
    titles = in_project / "opening-titles" / "final.mov"
    titles.parent.mkdir()
    titles.write_bytes(b"mine")
    elsewhere = _preview(tmp_path / "elsewhere", "linkedentry1", b"not ours").parents[2]
    (in_project / "linkedentry1").symlink_to(elsewhere)

    move_previews(before, after, local_cache_base=local)

    assert (_cache(after, local) / FP / SEG).read_bytes() == b"moves"
    assert not (in_project / FP).exists()
    assert (in_project / FP_BOTH / SEG).read_bytes() == b"stays"
    assert made_since.read_bytes() == b"made since"
    assert titles.read_bytes() == b"mine"
    assert (in_project / "linkedentry1").is_symlink() and (elsewhere / SEG).exists()


def _whole_and_part(whole: Path, part: Path) -> None:
    _preview(whole, FP, b"whole")
    (whole / FP / SEG).with_name("seg_00001.mp4").write_bytes(b"whole")
    _preview(part, FP, b"part")


def test_a_move_out_of_a_synced_folder_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, after, local = tmp_path / "Dropbox" / "show", tmp_path / "show", tmp_path / "local"
    in_cache, in_project = _cache(before, local), after / "artifacts" / "video"
    _whole_and_part(in_cache, in_project)
    _preview(in_cache, FP_BOTH, b"same")
    ensure_cache_entry(in_cache, "stillonly123")
    _preview(in_project, FP_BOTH, b"same")
    rename = Path.rename

    def other_disk(self: Path, target: Path) -> Path:
        if self.is_relative_to(local):
            raise OSError(errno.EXDEV, "another disk")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", other_disk)
    monkeypatch.setattr(video_cache_project, "_same_disk", lambda *_paths: False)
    killed = in_project / ".previews-killed" / FP
    killed.mkdir(parents=True)
    with monkeypatch.context() as full:
        full.setattr(video_cache_project, "missing_free_bytes", lambda _root: 0)
        move_previews(before, after, local_cache_base=local)
    # Nothing gives way to a copy that can't be made.
    assert (in_project / FP / SEG).read_bytes() == b"part"
    assert (in_cache / FP / SEG).read_bytes() == b"whole"
    assert (in_cache / "stillonly123").exists() and not killed.exists()
    monkeypatch.setattr(video_cache_project, "missing_free_bytes", lambda _root: -1_000_000)
    move_previews(before, after, local_cache_base=local)

    files = sorted(file.read_bytes() for file in in_project.rglob("seg_*"))
    assert files == [b"same", b"whole", b"whole"]
    assert not list(local.rglob("seg_*"))
    assert {path.name for path in in_project.iterdir()} == {FP, FP_BOTH, "stillonly123"}


def test_a_move_on_one_disk_needs_no_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before, after, local = tmp_path / "Dropbox" / "show", tmp_path / "show", tmp_path / "local"
    in_project = after / "artifacts" / "video"
    _whole_and_part(_cache(before, local), in_project)
    monkeypatch.setattr(video_cache_project, "missing_free_bytes", lambda _root: 1)
    move_previews(before, after, local_cache_base=local)
    assert [file.read_bytes() for file in tmp_path.rglob("seg_*")] == [b"whole", b"whole"]
    assert (in_project / FP / SEG).exists()


def test_a_link_reads_the_fuller_previews_whatever_stills_there_are(tmp_path: Path) -> None:
    workspace = tmp_path / "Dropbox" / "show"
    location = resolve_video_cache_location(workspace, local_cache_base=tmp_path / "local")
    in_project = workspace / "artifacts" / "video"
    _whole_and_part(location.cache_root, in_project)
    still = in_project / FP / "stills" / "still_0000001000.jpg"
    still.parent.mkdir(exist_ok=True)
    still.write_bytes(b"still")
    assert link_location(location, FP) == location
    drop_everywhere(location, FP)
    assert not list(tmp_path.rglob("seg_*"))


def test_a_move_leaves_what_it_cannot_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    after = tmp_path / "Dropbox" / "show"
    preview = _preview(after / "artifacts" / "video", FP, b"stays")

    def other_disk(_self: Path, _target: Path) -> None:
        raise OSError(errno.EXDEV, "another disk")

    monkeypatch.setattr(Path, "rename", other_disk)
    move_previews(tmp_path / "show", after, local_cache_base=tmp_path / "local")
    assert preview.read_bytes() == b"stays"
