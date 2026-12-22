"""Rendered export pieces stay inside a disk budget (#6038)."""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.test_video_export_master import _Muxed, _render
from tests.test_video_export_master import episode as episode  # the fixture

from podcast_mcp.engines import video_cache
from podcast_mcp.services.media import _video_piece_cache
from podcast_mcp.services.media._video_piece_cache import clear_pieces, piece_storage, prune_pieces
from podcast_mcp.services.media._video_render_chunks import mux_chunks_to_dest
from podcast_mcp.util.coded_error import CodedValueError


def _disk(budget: int) -> Any:
    """A volume whose budget (a tenth of it) is *budget* bytes."""
    return lambda _path: SimpleNamespace(total=budget * 10, used=0, free=budget * 10)


def _piece(cache: Path, name: str, *, days_old: float, size: int = 100) -> Path:
    path = cache / f"{hashlib.sha256(name.encode()).hexdigest()}.mp4"
    path.write_bytes(b"v" * size)
    _age(path, days_old)
    return path


def _age(path: Path, days: float) -> None:
    when = time.time() - days * 86400
    os.utime(path, (when, when))


def test_the_longest_unused_pieces_go_first(tmp_path: Path) -> None:
    used = _piece(tmp_path, "used", days_old=90)
    oldest = _piece(tmp_path, "oldest", days_old=60)
    older = _piece(tmp_path, "older", days_old=30)
    recent = _piece(tmp_path, "recent", days_old=1)

    prune_pieces(tmp_path, [used], disk_usage=_disk(250))

    assert [p.exists() for p in (used, oldest, older, recent)] == [True, False, False, True]


def test_nothing_goes_while_the_pieces_fit(tmp_path: Path) -> None:
    pieces = [_piece(tmp_path, f"p{i}", days_old=400) for i in range(3)]
    prune_pieces(tmp_path, [], disk_usage=_disk(300))
    assert all(p.exists() for p in pieces)


def test_the_export_that_just_ran_keeps_its_pieces_over_budget(tmp_path: Path) -> None:
    used = [_piece(tmp_path, f"u{i}", days_old=10) for i in range(3)]
    unused = _piece(tmp_path, "unused", days_old=0)

    prune_pieces(tmp_path, used, disk_usage=_disk(150))

    assert all(p.exists() for p in used)
    assert not unused.exists()
    # Used again just now, so a later export of another version drops others before them.
    assert all(time.time() - p.stat().st_mtime < 60 for p in used)


def test_only_pieces_and_old_part_files_are_removed(tmp_path: Path) -> None:
    mine = tmp_path / "holiday.mp4"
    mine.write_bytes(b"v" * 500)
    _age(mine, 400)
    crashed = tmp_path / ".part-crashed.mp4"
    crashed.write_bytes(b"v")
    _age(crashed, 3)
    writing = tmp_path / ".part-now.mp4"
    writing.write_bytes(b"v")
    # Another export's own link to a master mixed days ago.
    held = tmp_path / ".master-1-abc.wav"
    held.write_bytes(b"v")
    _age(held, 3)

    prune_pieces(tmp_path, [], disk_usage=_disk(1))

    assert mine.exists()
    assert not crashed.exists()
    assert writing.exists()
    assert held.exists()


def test_an_export_tidies_up_and_the_next_one_still_reuses_its_pieces(
    episode: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = episode.path.parent / "cache" / "video_chunks"
    cache.mkdir(parents=True)
    stale = _piece(cache, "an older edit", days_old=5)
    monkeypatch.setattr(video_cache, "MAX_CACHE_BUDGET_BYTES", 10)

    first = _render(episode, _Muxed(episode))
    assert not stale.exists()
    again = _render(episode, _Muxed(episode))

    assert first.chunks_rendered == first.total_chunks
    assert again.cache_hits == again.total_chunks


def test_a_finished_export_survives_a_failed_cleanup(
    episode: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError("cache folder")

    monkeypatch.setattr(_video_piece_cache, "compute_cache_budget_bytes", broken)
    result = _render(episode, _Muxed(episode))
    assert (episode.path.parent / result.output_relpath).is_file()


class _WhileMuxing(_Muxed):
    """Calls *then* before each FFmpeg run; with every piece reused that is only the mux."""

    def __init__(self, ws: Any, then: Callable[[], None]) -> None:
        super().__init__(ws)
        self.then = then

    def __call__(self, argv: list[str]) -> None:
        self.then()
        super().__call__(argv)


def test_a_reused_piece_counts_as_used_from_the_start(episode: Any) -> None:
    _render(episode, _Muxed(episode))
    cache = episode.path.parent / "cache" / "video_chunks"
    [piece] = cache.glob("*.mp4")
    _age(piece, 5)
    ages: list[float] = []
    _render(
        episode, _WhileMuxing(episode, lambda: ages.append(time.time() - piece.stat().st_mtime))
    )
    assert ages
    assert max(ages) < 60


def test_clearing_waits_while_an_export_counts_on_the_pieces(episode: Any) -> None:
    workspace = episode.path.parent
    _render(episode, _Muxed(episode))
    size = piece_storage(workspace).bytes
    assert size > 0
    mine = workspace / "cache" / "video_chunks" / "holiday.mp4"
    mine.write_bytes(b"v")
    seen: list[tuple[bool, int]] = []

    def try_to_clear() -> None:
        seen.append((piece_storage(workspace).in_use, clear_pieces(workspace)))

    again = _render(episode, _WhileMuxing(episode, try_to_clear))
    assert set(seen) == {(True, 0)}
    assert again.cache_hits == again.total_chunks

    assert not piece_storage(workspace).in_use
    assert clear_pieces(workspace) == size
    assert piece_storage(workspace).bytes == 0
    assert mine.exists()


def test_a_linked_folder_never_reaches_another_projects_pieces(tmp_path: Path) -> None:
    other = tmp_path / "a" / "cache" / "video_chunks"
    other.mkdir(parents=True)
    piece = _piece(other, "kept", days_old=1)
    (tmp_path / "b" / "cache").mkdir(parents=True)
    (tmp_path / "b" / "cache" / "video_chunks").symlink_to(other, target_is_directory=True)

    assert piece_storage(tmp_path / "b").bytes == 0
    assert clear_pieces(tmp_path / "b") == 0
    assert piece.exists()


def test_a_project_that_never_exported_has_nothing_to_clear(tmp_path: Path) -> None:
    assert piece_storage(tmp_path).bytes == 0
    assert clear_pieces(tmp_path) == 0
    assert not list(tmp_path.iterdir())


def test_a_piece_that_went_missing_stops_the_export(episode: Any) -> None:
    gone = episode.path.parent / "gone.mp4"
    out = episode.path.parent / "out.mp4"
    with pytest.raises(CodedValueError, match="went missing"):
        mux_chunks_to_dest(
            lambda _argv: None,
            "ffmpeg",
            [gone],
            episode.path.parent / "raw" / "lead.wav",
            out,
            gone.parent,
        )
    assert not out.exists()
