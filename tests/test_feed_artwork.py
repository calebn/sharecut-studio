"""The show's artwork file: when its copy is out of date, and pictures podcast apps refuse."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed.artwork import artwork_problem, cover_file_name
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.app.recent_projects import duplicate_project
from podcast_mcp.services.document.export_files import ARCHIVE_KINDS, ExportFilesService
from test_feed_write import _complete, _export, _service, episode, store  # noqa: F401


def _png(width: int, height: int, rest: bytes = b"", colors: int = 2, clear: bytes = b"") -> bytes:
    size = struct.pack(">IIBB", width, height, 8, colors)
    return (
        b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + size + clear + b"IDAT" + rest + b"\0\0\0\0IEND\xaeB`\x82"
    )


def _jpeg(width: int, height: int, colors: int = 3) -> bytes:
    app = b"\xff\xe1" + struct.pack(">H", 2002) + b"\xff\xc0" * 1000
    frame = (
        b"\xff\xff\xc2" + struct.pack(">HBHH", 17, 8, height, width) + bytes([colors]) + b"\0" * 9
    )
    return b"\xff\xd8" + app + frame + b"\xff\xd9"


def _write(project: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        _service(project).write()


def test_a_new_picture_under_the_same_name_makes_the_feed_stale(
    episode: Path,  # noqa: F811
    store,  # noqa: F811
    tmp_path: Path,
) -> None:
    _complete(store)
    _export(episode, mp3=b"m")
    art = tmp_path / "cover.png"
    art.write_bytes(_png(1400, 1400, b"old"))
    _service(episode).set("channel.image", str(art), "person")
    _write(episode)
    assert _service(episode).read().file == "current"
    art.write_bytes(_png(1400, 1400, b"newer"))
    assert _service(episode).read().file == "stale"
    _write(episode)
    assert _service(episode).read().file == "current"
    art.unlink()
    assert _service(episode).read().file == "stale"  # Its address is gone from the file.


@pytest.mark.parametrize(
    ("picture", "says"),
    [
        (_png(300, 120), "The artwork is 300 by 120 pixels."),
        (b"not a picture", "cover.png can't be read as a picture."),
        (_png(1400, 1400), None),
        (_png(1400, 1400, colors=6), "The artwork has a transparent layer."),
        (_png(1400, 1400, colors=3, clear=b"tRNS"), "The artwork has a transparent layer."),
    ],
)
def test_a_picture_that_apps_refuse_gets_a_warning(
    episode: Path,  # noqa: F811
    store,  # noqa: F811
    tmp_path: Path,
    picture: bytes,
    says: str | None,
) -> None:
    _complete(store)
    art = tmp_path / "cover.png"
    art.write_bytes(picture)
    _service(episode).set("channel.image", str(art), "person")
    found = [f for f in _service(episode).read().findings if f.key == "channel.image"]
    if says is None:
        assert found == []
    else:
        assert [f.severity for f in found] == ["warn"]
        assert found[0].message.startswith(says)


def test_a_picture_is_judged_by_its_header_and_its_end(tmp_path: Path) -> None:
    art = tmp_path / "art.jpg"

    def problem(picture: bytes) -> str:
        art.write_bytes(picture)
        return artwork_problem(art) or ""

    assert problem(_jpeg(3000, 3000)) == ""
    assert problem(_png(3000, 3000, b"tRNS", colors=3)) == ""
    for after in (b"more", b"a phone's film" * 20_000):
        assert problem(_jpeg(3000, 3000) + after) == problem(_png(3000, 3000) + after) == ""
    assert "3000 by 2999 pixels" in problem(_jpeg(3000, 2999))
    assert "print (CMYK)" in problem(_jpeg(3000, 3000, colors=4))
    small_in_header = b"\xff\xd8\xff\xe1\0\x04\xff\xd9" + _jpeg(3000, 3000)[2:-2]
    assert problem(small_in_header + b"\xff\xd9") == ""
    cut_off = (small_in_header, _jpeg(3000, 3000)[:-2], _png(3000, 3000)[:-8])
    for broken in (*cut_off, _jpeg(3000, 3000)[:1500], b"\xff\xd8", b"\xff\xd8\xff\xe0\0\0", b""):
        assert "can't be read as a picture" in problem(broken)
    assert "can't be read" in (artwork_problem(tmp_path / "gone.png") or "")


def test_the_copy_is_named_for_what_it_holds(tmp_path: Path) -> None:
    for name, picture, ending in (
        ("a.jpg", _png(1400, 1400), ".png"),
        ("a.png", _jpeg(1400, 1400), ".jpg"),
        ("a.jpeg", b"?", ".jpg"),
    ):
        (tmp_path / name).write_bytes(picture)
        assert cover_file_name("Ep", str(tmp_path / name)) == f"Ep.cover{ending}"


def test_the_cover_goes_with_the_feed_when_its_files_are_downloaded(
    episode: Path,  # noqa: F811
    store,  # noqa: F811
    tmp_path: Path,
) -> None:
    _complete(store)
    _export(episode, mp3=b"m")

    def covers() -> list[tuple[str, str, bool]]:
        files = ExportFilesService(ProjectWorkspace.open(episode)).list()
        return [(f.id, f.kind, f.current) for f in files if f.label == "Cover picture"]

    stem = sanitize_export_stem(load_project(episode).name)
    folder = load_project(episode).export_dir()
    assert covers() == []
    for name, picture in (("a.png", _png(1400, 1400)), ("a.jpg", _jpeg(1400, 1400))):
        (tmp_path / name).write_bytes(picture)
        _service(episode).set("channel.image", str(tmp_path / name), "person")
        _write(episode)
        ending = name[1:]
        assert covers() == [(f"{stem}.cover{ending}", "feed", True)]
        assert [path.suffix for path in folder.glob("*.cover.*")] == [ending]
    assert "feed" in ARCHIVE_KINDS
    # The show's own picture may be the copy an older version named by its ending.
    own = folder / f"{stem}.cover.jpg"
    own.write_bytes(_png(1400, 1400))
    _service(episode).set("channel.image", str(own), "person")
    _write(episode)
    assert sorted(path.suffix for path in folder.glob("*.cover.*")) == [".jpg", ".png"]
    _service(episode).set("channel.image", "https://example.com/a.jpg", "person")
    _write(episode)
    assert covers() == []


def test_a_duplicate_takes_its_own_episode_number(
    episode: Path,  # noqa: F811
    store,  # noqa: F811
) -> None:
    _complete(store)
    _export(episode, mp3=b"m")
    _service(episode).set("item.episode", 12, "person")
    _write(episode)
    copied, name = duplicate_project(episode)
    exports = load_project(copied).export_dir()
    stem = sanitize_export_stem(name)
    (exports / f"{stem}.mp3").write_bytes(b"n")
    _write(copied)
    written = re.search(r"<itunes:episode>(\d+)", (exports / f"{stem}.feed.xml").read_text())
    assert written is not None and written[1] == "13"
