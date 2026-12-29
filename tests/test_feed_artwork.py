"""The show's artwork file: when its copy is out of date, and pictures podcast apps refuse."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.feed.artwork import artwork_problem, picture_size
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.recent_projects import duplicate_project
from test_feed_write import _complete, _export, _service, episode, store  # noqa: F401


def _png(width: int, height: int, rest: bytes = b"") -> bytes:
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", width, height) + rest


def _jpeg(width: int, height: int) -> bytes:
    app = b"\xff\xe1" + struct.pack(">H", 2002) + b"\xff\xc0" * 1000
    frame = b"\xff\xff\xc2" + struct.pack(">HBHH", 17, 8, height, width) + b"\0" * 10
    return b"\xff\xd8" + app + frame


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


def test_picture_sizes_come_from_the_header(tmp_path: Path) -> None:
    art = tmp_path / "art.jpg"
    art.write_bytes(_jpeg(3000, 2999))
    assert picture_size(art) == (3000, 2999)
    art.write_bytes(_jpeg(3000, 3000))
    assert artwork_problem(art) is None
    for broken in (_jpeg(3000, 3000)[:1500], b"\xff\xd8", b"\xff\xd8\xff\xe0\0\0", b""):
        art.write_bytes(broken)
        assert picture_size(art) is None
    assert picture_size(tmp_path / "gone.png") is None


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
