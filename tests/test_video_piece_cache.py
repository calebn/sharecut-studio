"""Rendered export pieces stay inside a disk budget (#6038)."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.test_video_export_master import _PROBE, _Muxed, _render
from tests.test_video_export_master import episode as episode  # the fixture

from podcast_mcp.engines import video_cache
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_piece_cache, video_export, video_render
from podcast_mcp.services.media._video_piece_cache import (
    clear_pieces,
    other_piece_disk,
    piece_root,
    piece_storage,
    prune_pieces,
)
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
    crashed = tmp_path / ".part-crashed0.mp4"
    crashed.write_bytes(b"v")
    _age(crashed, 3)
    writing = tmp_path / ".part-writing_.mp4"
    writing.write_bytes(b"v")
    # Another export's own link to a master mixed days ago.
    held = tmp_path / ".master-1-abc.wav"
    held.write_bytes(b"v")
    _age(held, 3)
    # Not a name that a render gives.
    other = tmp_path / ".part-of my show.mp4"
    other.write_bytes(b"v")
    _age(other, 3)

    prune_pieces(tmp_path, [], disk_usage=_disk(1))

    assert mine.exists()
    assert not crashed.exists()
    assert writing.exists()
    assert held.exists()
    assert other.exists()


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


_LEFT_IN = {
    "export": (".part-a1b2c3d4.mp4",),
    "export/clips": (
        ".part-e5f6g7h8.mp4",
        ".clipchunk-i9j0k_l1.mp4",
        ".sub-12-m2n3o4p5.mp4",
        ".concat-q6r7s8t9.txt",
        ".captions-u0v1w2x3.ass",
    ),
    "cache/video_chunks": (".part-y4z5a6b7.mp4",),
}


def _killed_exports_left(workspace: Path) -> list[Path]:
    """What a computer that went off during exports leaves, a quarter of an hour ago."""
    left = [workspace / folder / name for folder, names in _LEFT_IN.items() for name in names]
    for path in left:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 10)
        _age(path, 0.01)
    return left


def _export_clip(ws: Any, runner: Any) -> None:
    service = video_render.VideoRenderService(probe=_PROBE, runner=runner, ffmpeg_bin="ffmpeg")
    service.render_project_social_clip(ws, clip_id="best", start_sec=1.0, end_sec=3.0)


@pytest.mark.parametrize("export", [_render, _export_clip])
def test_the_next_export_removes_what_a_killed_one_left(
    episode: Any, export: Callable[[Any, Any], Any]
) -> None:
    left = _killed_exports_left(episode.path.parent)
    mine = episode.path.parent / "export" / ".part-one.mp4"
    mine.write_bytes(b"v")
    _age(mine, 400)
    there: list[bool] = []

    export(
        episode, _WhileMuxing(episode, lambda: there.append(any(path.exists() for path in left)))
    )

    # Gone before the first piece, which needs the room.
    assert set(there) == {False}
    assert mine.exists()


def test_clearing_removes_what_a_killed_export_left(episode: Any) -> None:
    workspace = episode.path.parent
    left = _killed_exports_left(workspace)
    just_now = workspace / "export" / ".part-00000000.mp4"
    just_now.write_bytes(b"v")

    assert piece_storage(workspace).bytes == 10 * len(left)
    assert clear_pieces(workspace) == 10 * len(left)
    assert not any(path.exists() for path in left)
    assert just_now.exists()


@pytest.mark.parametrize("export", [_render, _export_clip])
def test_the_files_of_an_export_in_another_window_stay(
    episode: Any, export: Callable[[Any, Any], Any]
) -> None:
    workspace = episode.path.parent
    left: list[Path] = []

    def another_window() -> None:
        # As old as a file can get while FFmpeg waits for a slow drive.
        left.extend(_killed_exports_left(workspace))
        clear_pieces(workspace)
        _render(episode, _Muxed(episode))

    export(episode, _WhileMuxing(episode, another_window))

    assert left
    assert all(path.exists() for path in left)


def test_a_killed_export_is_cleaned_up_only_in_the_projects_own_folders(
    episode: Any, tmp_path: Path
) -> None:
    workspace = episode.path.parent
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    outside = elsewhere / ".part-a1b2c3d4.mp4"
    outside.write_bytes(b"v")
    _age(outside, 3)
    (workspace / "export").mkdir(exist_ok=True)
    (workspace / "export" / "clips").symlink_to(elsewhere, target_is_directory=True)
    link = workspace / "export" / ".part-e5f6g7h8.mp4"
    link.symlink_to(outside)

    assert clear_pieces(workspace) == 0
    _render(episode, _Muxed(episode))

    assert outside.exists()
    assert link.is_symlink()


def test_what_a_killed_export_left_does_not_block_the_next_one(episode: Any) -> None:
    def status() -> str:
        return video_export.check_video_export_readiness(
            episode, probe=_PROBE, disk_usage=lambda _path: SimpleNamespace(free=1_000_000)
        ).status

    assert status() == "blocked"
    left = episode.path.parent / "export" / ".part-a1b2c3d4.mp4"
    left.parent.mkdir(exist_ok=True)
    with left.open("wb") as file:
        file.truncate(50_000_000)
    _age(left, 0.01)
    assert status() != "blocked"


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


@pytest.fixture
def synced(episode: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    """The episode, which was exported once, in a folder that a cloud drive syncs."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    _render(episode, _Muxed(episode))
    folder = tmp_path / "Dropbox" / "ep"
    folder.parent.mkdir()
    episode.path.parent.rename(folder)
    return ProjectWorkspace.open(folder / episode.path.name)


def test_a_project_that_a_cloud_drive_syncs_keeps_its_pieces_on_this_computer(
    synced: ProjectWorkspace, tmp_path: Path
) -> None:
    folder = synced.path.parent
    [before] = (folder / "cache" / "video_chunks").glob("*.mp4")

    first = _render(synced, _Muxed(synced))
    again = _render(synced, _Muxed(synced))

    assert first.cache_hits == 0
    assert again.cache_hits == first.total_chunks > 0
    assert (folder / first.output_relpath).is_file()
    [piece] = (piece_root(folder) / "cache" / "video_chunks").glob("*.mp4")
    assert piece.is_relative_to(tmp_path / "home")
    # No export uses the one made before the project was synced.
    assert not before.exists()
    assert clear_pieces(folder) > 0
    assert not piece.exists()


def test_an_export_on_another_computer_keeps_its_files_in_a_synced_project(
    synced: ProjectWorkspace,
) -> None:
    """The cloud drive brings the half made file here, and not that its export still runs."""
    export = synced.path.parent / "export"
    theirs, crashed = export / ".part-abcd1234.mp4", export / ".part-efgh5678.mp4"
    for path, hours in ((theirs, 1), (crashed, 30)):
        path.write_bytes(b"v")
        then = time.time() - hours * 3600
        os.utime(path, (then, then))
    _render(synced, _Muxed(synced))
    clear_pieces(synced.path.parent)
    assert theirs.exists()
    assert not crashed.exists()


def test_pieces_in_a_synced_project_count_before_its_next_export(synced: ProjectWorkspace) -> None:
    folder = synced.path.parent
    [before] = (folder / "cache" / "video_chunks").glob("*.mp4")
    size = before.stat().st_size

    assert piece_storage(folder).bytes == size
    assert clear_pieces(folder) == size
    assert not before.exists()


def test_pieces_of_a_synced_project_that_is_gone_do_not_stay_for_good(
    synced: ProjectWorkspace,
) -> None:
    shelf = piece_root(synced.path.parent).parent
    gone, recent = (shelf / name / "cache" / "video_chunks" for name in ("gone", "recent"))
    for cache, days in ((gone, 40), (recent, 5)):
        cache.mkdir(parents=True)
        _piece(cache, "p", days_old=days)
    killed = int(time.time() - 40 * 86400)
    for name in (f".part-{'0' * 8}.mp4", f".master-{killed}-{'0' * 32}.wav"):
        (gone / name).write_bytes(b"v")
        _age(gone / name, 40)
    _age(gone, 40)

    _render(synced, _Muxed(synced))

    assert not (shelf / "gone").exists()
    assert len(list(recent.glob("*.mp4"))) == 1
    assert piece_storage(synced.path.parent).bytes > 0


def test_an_export_of_any_project_removes_what_a_gone_synced_one_left(
    episode: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    shelf = piece_root(tmp_path / "Dropbox" / "gone").parent
    cache = shelf / "gone" / "cache" / "video_chunks"
    cache.mkdir(parents=True)
    _piece(cache, "p", days_old=40)
    _age(cache, 40)

    _render(episode, _Muxed(episode))

    assert not (shelf / "gone").exists()
    assert piece_storage(episode.path.parent).bytes > 0


def test_a_link_among_the_pieces_of_synced_projects_is_not_followed(
    synced: ProjectWorkspace, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    piece = _piece(outside, "kept", days_old=90)
    linked = piece_root(synced.path.parent).parent / "linked" / "cache"
    linked.mkdir(parents=True)
    (linked / "video_chunks").symlink_to(outside, target_is_directory=True)

    _render(synced, _Muxed(synced))

    assert piece.exists()


def test_the_other_disk_is_named_only_when_the_pieces_go_to_one(
    synced: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, home = synced.path.parent, tmp_path / "home"
    home.mkdir(exist_ok=True)
    assert other_piece_disk(folder) is None

    real = Path.stat

    def stat(path: Path, **options: Any) -> Any:
        info = real(path, **options)
        on_home = path.is_relative_to(home)
        return SimpleNamespace(st_dev=1 if on_home else 2, st_mode=info.st_mode)

    monkeypatch.setattr(Path, "stat", stat)
    found = other_piece_disk(folder)
    monkeypatch.undo()
    assert found is not None
    assert found.is_relative_to(home)


def test_readiness_looks_at_the_disk_that_takes_the_pieces(
    synced: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(video_export, "other_piece_disk", lambda _workspace: home)

    def warnings(home_free: int) -> tuple[str, ...]:
        free = {home: home_free}
        return video_export.check_video_export_readiness(
            synced,
            probe=_PROBE,
            disk_usage=lambda path: SimpleNamespace(free=free.get(path, 12_000_000)),
        ).warnings

    assert any("on the disk with your home folder" in line for line in warnings(1000))
    assert not any("disk" in line for line in warnings(10**12))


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
            picture_sec=1.0,
        )
    assert not out.exists()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("audio_from", [None, 0.5, 4.0])
@pytest.mark.parametrize("frames", [90, 91])  # 91 last a third of a frame longer than the sound
def test_sound_that_ends_early_does_not_cut_the_picture(
    tmp_path: Path, audio_from: float | None, frames: int
) -> None:
    piece, sound, out = tmp_path / "piece.mp4", tmp_path / "sound.wav", tmp_path / "out.mp4"
    red, tone = f"color=red:s=64x64:r=30,trim=end_frame={frames}", "sine=440:r=48000:d=1"
    for source, codec, made in ((red, "mpeg4", piece), (tone, "pcm_s16le", sound)):
        _run("ffmpeg", "-f", "lavfi", "-i", source, "-c", codec, str(made))
    mux_chunks_to_dest(
        lambda argv: _run(*argv) and None,
        "ffmpeg",
        [piece],
        sound,
        out,
        tmp_path,
        picture_sec=(frames - 0.35) / 30 if frames == 91 else 3.0,
        audio_from=audio_from,
    )
    asked = ("-show_entries", "stream=codec_type,nb_frames,duration", "-of", "csv=p=0")
    picture, sound_out = (line.split(",") for line in _run("ffprobe", *asked, str(out)).split())
    assert picture[::2] == ["video", str(frames)]
    assert float(sound_out[1]) == pytest.approx(frames / 30, abs=0.03)


def _run(*argv: str) -> str:
    return subprocess.run(
        [argv[0], "-v", "error", *argv[1:]], check=True, capture_output=True, text=True
    ).stdout
