"""render_atomic_new_all publishes without overwriting, linking or copying."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.util.atomic_render import render_atomic_new_all


def _write(content: dict[str, bytes], dests: list[Path]):
    def render(temps: list[Path]) -> None:
        for temp, dest in zip(temps, dests, strict=True):
            temp.write_bytes(content[dest.name])

    return render


def test_publishes_every_file_and_leaves_no_temp(tmp_path: Path) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]

    render_atomic_new_all(dests, _write({"a.mp3": b"1", "a.srt": b"2"}, dests))

    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp3", "a.srt"]


def test_copies_when_the_folder_cannot_link(tmp_path: Path) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]

    with patch.object(os, "link", side_effect=OSError("no hard links")):
        render_atomic_new_all(dests, _write({"a.mp3": b"1", "a.srt": b"2"}, dests))

    assert [d.read_bytes() for d in dests] == [b"1", b"2"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp3", "a.srt"]


@pytest.mark.parametrize("links", [True, False])
def test_a_taken_name_is_kept_and_this_runs_files_are_removed(tmp_path: Path, links: bool) -> None:
    dests = [tmp_path / "a.mp3", tmp_path / "a.srt"]
    (tmp_path / "a.srt").write_bytes(b"theirs")
    patcher = patch.object(os, "link", side_effect=OSError("no hard links")) if not links else None

    def run() -> None:
        with pytest.raises(FileExistsError):
            render_atomic_new_all(dests, _write({"a.mp3": b"1", "a.srt": b"2"}, dests))

    if patcher:
        with patcher:
            run()
    else:
        run()

    assert [p.name for p in tmp_path.iterdir()] == ["a.srt"]
    assert (tmp_path / "a.srt").read_bytes() == b"theirs"
