"""render_atomic_replace_all swaps a whole set of files, and restores the old set on any failure."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.util import atomic_render
from podcast_mcp.util.atomic_render import render_atomic_replace_all
from podcast_mcp.util.coded_error import CodedPermissionError


def _write(content: dict[str, bytes], dests: list[Path]):
    def render(temps: list[Path]) -> None:
        for temp, dest in zip(temps, dests, strict=True):
            temp.write_bytes(content[dest.name])

    return render


@pytest.fixture
def old_set(tmp_path: Path) -> list[Path]:
    old = [tmp_path / "a.mp3", tmp_path / "a.srt", tmp_path / "a.chapters.json"]
    for path in old:
        path.write_bytes(b"old-" + path.suffix.encode())
    return old


def _assert_untouched(tmp_path: Path, old: list[Path]) -> None:
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in old)
    assert all(p.read_bytes() == b"old-" + p.suffix.encode() for p in old)


def test_an_empty_replace_is_the_no_clobber_publish(tmp_path: Path) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]
    (tmp_path / "a.srt").write_bytes(b"theirs")

    with pytest.raises(FileExistsError):
        render_atomic_replace_all(dests, _write({"a.mp3": b"1", "a.srt": b"2"}, dests))

    assert [p.name for p in tmp_path.iterdir()] == ["a.srt"]


def test_the_whole_old_set_is_replaced_and_a_stale_member_goes(
    tmp_path: Path, old_set: list[Path]
) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]

    written = render_atomic_replace_all(
        dests, _write({"a.mp3": b"new1", "a.srt": b"new2"}, dests), replace=old_set
    )

    assert written == dests
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp3", "a.srt"]
    assert [d.read_bytes() for d in dests] == [b"new1", b"new2"]


def test_a_failed_render_leaves_the_old_set(tmp_path: Path, old_set: list[Path]) -> None:
    dests = [tmp_path / "a.mp3"]

    def render(temps: list[Path]) -> None:
        temps[0].write_bytes(b"half")
        raise RuntimeError("encode failed")

    with pytest.raises(RuntimeError, match="encode failed"):
        render_atomic_replace_all(dests, render, replace=old_set)

    _assert_untouched(tmp_path, old_set)


def test_a_cancel_before_publish_leaves_the_old_set(tmp_path: Path, old_set: list[Path]) -> None:
    dests = [tmp_path / "a.mp3"]

    def cancel() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        render_atomic_replace_all(
            dests, _write({"a.mp3": b"new"}, dests), replace=old_set, before_publish=cancel
        )

    _assert_untouched(tmp_path, old_set)


def test_a_refused_backup_rename_restores_the_old_set(tmp_path: Path, old_set: list[Path]) -> None:
    dests = [tmp_path / "a.mp3"]
    real = Path.rename
    calls: list[Path] = []

    def rename(self: Path, target):
        calls.append(self)
        if len(calls) == 2 and not self.name.endswith(".replaced"):
            raise PermissionError("in use")
        return real(self, target)

    with patch.object(Path, "rename", rename):
        with pytest.raises(CodedPermissionError) as refused:
            render_atomic_replace_all(dests, _write({"a.mp3": b"new"}, dests), replace=old_set)

    assert refused.value.code == "export_part_replace_failed"
    _assert_untouched(tmp_path, old_set)


def test_a_failing_second_publish_restores_the_old_set(tmp_path: Path, old_set: list[Path]) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]
    real = atomic_render._link_new
    calls: list[Path] = []

    def link(temp: Path, dest: Path) -> None:
        calls.append(dest)
        if len(calls) == 2:
            raise OSError("disk full")
        real(temp, dest)

    with patch.object(atomic_render, "_link_new", link):
        with pytest.raises(OSError, match="disk full"):
            render_atomic_replace_all(
                dests, _write({"a.mp3": b"n1", "a.srt": b"n2"}, dests), replace=old_set
            )

    _assert_untouched(tmp_path, old_set)


def test_a_racer_taking_a_destination_after_the_backup_restores_the_old_set(
    tmp_path: Path, old_set: list[Path]
) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "b.srt"]
    real = atomic_render._link_new

    def link(temp: Path, dest: Path) -> None:
        if dest.name == "b.srt":
            dest.write_bytes(b"theirs")
        real(temp, dest)

    with patch.object(atomic_render, "_link_new", link):
        with pytest.raises(FileExistsError):
            render_atomic_replace_all(
                dests, _write({"a.mp3": b"n1", "b.srt": b"n2"}, dests), replace=old_set
            )

    assert (tmp_path / "b.srt").read_bytes() == b"theirs"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [p.name for p in old_set] + ["b.srt"]
    )
    assert all(p.read_bytes() == b"old-" + p.suffix.encode() for p in old_set)


def test_a_backup_that_cannot_be_deleted_does_not_undo_the_published_set(
    tmp_path: Path, old_set: list[Path]
) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]
    real = Path.unlink
    seen: list[str] = []

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".replaced"):
            seen.append(self.name)
            if len(seen) == 2:
                raise OSError("cannot delete")
        real(self, missing_ok=missing_ok)

    with patch.object(Path, "unlink", unlink):
        written = render_atomic_replace_all(
            dests, _write({"a.mp3": b"new1", "a.srt": b"new2"}, dests), replace=old_set
        )

    assert written == dests
    assert [d.read_bytes() for d in dests] == [b"new1", b"new2"]
    assert not (tmp_path / "a.chapters.json").exists()


def test_a_published_file_that_cannot_be_removed_does_not_stop_the_restore(
    tmp_path: Path, old_set: list[Path]
) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "b.srt"]
    real = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "a.mp3" and self.read_bytes() == b"new1":
            raise PermissionError("cannot remove")
        real(self, missing_ok=missing_ok)

    def render(temps: list[Path]) -> None:
        temps[0].write_bytes(b"new1")
        temps[1].write_bytes(b"new2")

    (tmp_path / "b.srt").write_bytes(b"taken")
    with patch.object(Path, "unlink", unlink), pytest.raises(FileExistsError):
        render_atomic_replace_all(dests, render, replace=old_set)

    assert all(p.read_bytes() == b"old-" + p.suffix.encode() for p in old_set)
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".replaced")]


def test_a_backup_name_stays_within_the_file_name_limit(tmp_path: Path) -> None:
    from podcast_mcp.export.names import MAX_EXPORT_STEM_BYTES

    name = "x" * MAX_EXPORT_STEM_BYTES + ".chapters.json"

    backup = atomic_render._backup_path(tmp_path / name)

    assert len(backup.name.encode()) <= 255 and backup.name.startswith(".")
    assert os.path.dirname(backup) == str(tmp_path)
