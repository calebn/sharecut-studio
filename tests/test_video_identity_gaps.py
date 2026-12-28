"""Gap-closing tests for video identity: truncated reads, scan failures, and relink caches."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.engines import video_identity
from podcast_mcp.engines.video_identity import (
    QuickFingerprint,
    RelinkTarget,
    StreamHashProgress,
    compute_quick_fp,
    relink_by_quick_fp,
    stream_sha256,
)
from podcast_mcp.services.jobs.job import short_fail_message
from podcast_mcp.util.coded_error import CodedValueError


def _target_for(path: Path, media_id: str = "m", **extra: Any) -> RelinkTarget:
    fp = compute_quick_fp(path)
    return RelinkTarget(media_id=media_id, quick_fp=fp.digest, size_bytes=fp.size_bytes, **extra)


def _raise_for(
    monkeypatch: pytest.MonkeyPatch, method: str, predicate: Callable[[Path], bool]
) -> None:
    original = getattr(Path, method)

    def wrapper(self: Path, *args: Any, **kwargs: Any) -> Any:
        if predicate(self):
            raise PermissionError(f"blocked {method} {self}")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, wrapper)


def test_stream_sha256_rejects_non_positive_chunk_size(tmp_path: Path) -> None:
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"abc")
    with pytest.raises(CodedValueError, match="chunk_size must be positive") as exc:
        stream_sha256(clip, chunk_size=0)
    assert exc.value.code == "invalid_arguments"


def test_stream_sha256_empty_file_without_progress_callback(tmp_path: Path) -> None:
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    result = stream_sha256(empty)
    assert result.size_bytes == 0
    assert result.chunks_read == 0
    assert result.sha256 == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_stream_sha256_reports_final_progress_when_file_shrinks_after_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "shrunk.mp4"
    empty.write_bytes(b"")
    monkeypatch.setattr(video_identity.os, "fstat", lambda _fd: SimpleNamespace(st_size=10))
    progress: list[StreamHashProgress] = []
    result = stream_sha256(empty, on_progress=progress.append)
    assert result.chunks_read == 0
    assert result.size_bytes == 0
    assert progress == [StreamHashProgress(bytes_read=0, total_bytes=10, fraction=1.0)]


def test_quick_fp_raises_when_file_is_shorter_than_stat_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "short.mp4"
    clip.write_bytes(b"12345")
    monkeypatch.setattr(video_identity.os, "fstat", lambda _fd: SimpleNamespace(st_size=50))
    with pytest.raises(OSError, match=r"unexpected EOF reading .*short\.mp4 at offset 0"):
        compute_quick_fp(clip, window_bytes=100)


def test_relink_skips_non_video_files_and_duplicate_entries(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    video = root / "cam.mp4"
    video.write_bytes(b"video-bytes-for-relink")
    (root / "notes.txt").write_bytes(b"video-bytes-for-relink")
    alias = root / "alias.mp4"
    alias.symlink_to(video)

    matches = relink_by_quick_fp(
        [_target_for(video)],
        [root, video, tmp_path / "does-not-exist", video],
    )
    assert matches[0].status == "matched"
    assert matches[0].matched_path == video.resolve()


def test_relink_ignores_broken_symlink_inside_search_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "dangling.mp4").symlink_to(root / "gone.mp4")
    probe = tmp_path / "probe.mp4"
    probe.write_bytes(b"not-in-root")

    matches = relink_by_quick_fp([_target_for(probe)], [root])
    assert matches[0].status == "missing"
    assert matches[0].reason == (
        "The file isn't there. Only the same file counts, not a new export of it."
    )


def test_relink_skips_unreadable_file_unresolvable_file_and_failing_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    good = root / "good.mp4"
    good.write_bytes(b"good-video-bytes")
    locked = root / "locked.mp4"
    locked.write_bytes(b"good-video-bytes")
    weird = root / "weird.mp4"
    weird.write_bytes(b"good-video-bytes")
    broken_entry = tmp_path / "broken-entry"
    broken_entry.mkdir()
    bad_root = tmp_path / "bad-root"
    bad_root.mkdir()
    (bad_root / "inside.mp4").write_bytes(b"good-video-bytes")

    broken_entry.rmdir()

    _raise_for(monkeypatch, "open", lambda p: p.name == "locked.mp4")
    _raise_for(monkeypatch, "resolve", lambda p: p.name in {"weird.mp4", "bad-root"})

    unread: list[Path] = []
    matches = relink_by_quick_fp(
        [_target_for(good)], [bad_root, broken_entry, root], on_unread=unread.append
    )
    assert unread == [bad_root, broken_entry, root]
    assert matches[0].status == "matched"
    assert matches[0].matched_path == good.resolve()


def test_relink_names_a_folder_whose_files_can_not_be_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("shut/a.mp4", "shut/b.mp4", "open/c.mp4"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"video-bytes")
    (tmp_path / "open" / "loop.mp4").symlink_to("loop.mp4")
    target = _target_for(tmp_path / "shut" / "a.mp4")
    (tmp_path / "open" / "c.mp4").write_bytes(b"other")
    _raise_for(monkeypatch, "stat", lambda p: p.name in {"a.mp4", "b.mp4"})

    unread: list[Path] = []
    (match,) = relink_by_quick_fp([target], [tmp_path], on_unread=unread.append)
    assert match.nothing_fits
    assert unread == [tmp_path / "shut"]


def test_relink_treats_failed_fingerprint_as_non_match_and_caches_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    flaky = root / "flaky.mp4"
    flaky.write_bytes(b"same-size-bytes")
    target = _target_for(flaky)
    calls: list[Path] = []

    def failing_fp(path: Path, *, window_bytes: int) -> QuickFingerprint:
        calls.append(path)
        raise OSError("disk went away")

    monkeypatch.setattr(video_identity, "compute_quick_fp", failing_fp)
    second = RelinkTarget(media_id="m2", quick_fp=target.quick_fp, size_bytes=target.size_bytes)
    matches = relink_by_quick_fp([target, second], [root])
    assert [m.status for m in matches] == ["missing", "missing"]
    assert [m.media_id for m in matches] == ["m", "m2"]
    assert calls == [flaky.resolve()]


def test_relink_sha_failures_are_cached_and_mismatch_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.mp4").write_bytes(b"identical-bytes")
    (root / "b.mp4").write_bytes(b"identical-bytes")
    base = _target_for(root / "a.mp4")
    sha_calls: list[Path] = []

    def failing_sha(path: Path, **_kwargs: Any) -> Any:
        sha_calls.append(path)
        raise OSError("unreadable")

    monkeypatch.setattr(video_identity, "stream_sha256", failing_sha)
    expected = "0" * 64
    targets = [
        RelinkTarget(
            media_id=f"t{i}", quick_fp=base.quick_fp, size_bytes=base.size_bytes, sha256=expected
        )
        for i in range(2)
    ]
    matches = relink_by_quick_fp(targets, [root])
    assert [m.status for m in matches] == ["missing", "missing"]
    assert all(m.verified_by == "none" for m in matches)
    assert matches[0].reason == (
        "Check the drive or the file permissions, then try again. "
        "The right file could be root/a.mp4, root/b.mp4, which can't be read."
    )
    assert sorted(sha_calls) == sorted((root / n).resolve() for n in ("a.mp4", "b.mp4"))


def test_relink_reads_no_more_copies_after_the_right_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.mp4", "b.mp4", "cam.mp4"):
        (tmp_path / name).write_bytes(b"identical-bytes")
    cam = (tmp_path / "cam.mp4").resolve()
    known = _target_for(cam, sha256=stream_sha256(cam).sha256, original_name="cam.mp4")
    read: list[Path] = []

    def counted(path: Path, **kwargs: Any) -> Any:
        read.append(path)
        return stream_sha256(path, **kwargs)

    monkeypatch.setattr(video_identity, "stream_sha256", counted)
    (match,) = relink_by_quick_fp([known], [tmp_path])
    assert (match.matched_path, read) == (cam, [cam])


def test_relink_names_files_in_folders_of_one_name_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for day in ("monday", "tuesday"):
        folder = tmp_path / day / "DCIM"
        folder.mkdir(parents=True)
        (folder / "cam.mp4").write_bytes(b"identical-bytes")
    # Files that differ only between the parts that the short fingerprint reads.
    monkeypatch.setattr(
        video_identity, "stream_sha256", lambda path, **_: SimpleNamespace(sha256=str(path))
    )
    (match,) = relink_by_quick_fp([_target_for(folder / "cam.mp4")], [tmp_path])
    assert match.status == "ambiguous"
    assert match.reason.endswith("files: monday/DCIM/cam.mp4, tuesday/DCIM/cam.mp4.")


def test_relink_unique_hit_with_wrong_sha256_is_missing(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    clip = root / "only.mp4"
    clip.write_bytes(b"one-and-only")
    target = _target_for(clip, sha256="f" * 64)

    right = _target_for(clip, sha256=stream_sha256(clip).sha256)
    confirmed = relink_by_quick_fp([right], [root])
    assert confirmed[0].status == "matched"
    assert confirmed[0].verified_by == "sha256"
    assert confirmed[0].matched_path == clip.resolve()

    verified = relink_by_quick_fp([target], [root])
    assert verified[0].status == "missing"
    assert verified[0].matched_path is None
    assert verified[0].verified_by == "none"


def test_many_copies_are_named_by_the_first_two(tmp_path: Path) -> None:
    paths = [tmp_path / name / "ann.mov" for name in "abcde"]
    assert video_identity._named_apart(paths[:3], 80) == "a/ann.mov, b/ann.mov, c/ann.mov"
    assert video_identity._named_apart(paths, 80) == "a/ann.mov, b/ann.mov, 3 more"


def test_long_folders_and_names_are_shortened_only_as_far_as_they_must() -> None:
    card = Path("PRIVATE") / "M4ROOT" / "CLIP" / "C0001.MP4"
    days = [Path(f"/cards/{day}") / card for day in ("monday", "tuesday")]
    assert (
        video_identity._named_apart(days, 60) == "monday/\u2026/C0001.MP4, tuesday/\u2026/C0001.MP4"
    )
    # The folder that tells them apart stays, also where that is not the first one.
    deep = [Path("/x") / two / card for two in ("a/one", "a/two", "b/one")]
    said = video_identity._named_apart(deep, 70).split(", ")
    assert said == [f"{two}/\u2026/C0001.MP4" for two in ("a/one", "a/two", "b/one")]
    # A long name loses its middle, since its end can be what differs.
    long = [Path("/x") / f"Interview with Ann Lee, camera {n}" / "C0001.MP4" for n in (1, 2)]
    first, second = video_identity._named_apart(long, 60).split(", ")
    assert first.startswith("Interview") and first.endswith("camera 1/C0001.MP4")
    assert second.endswith("camera 2/C0001.MP4")


@pytest.mark.parametrize("copies", [1, 2, 3, 9])
@pytest.mark.parametrize("unreadable", [True, False])
def test_a_refusal_is_never_cut_however_long_the_names_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copies: int, unreadable: bool
) -> None:
    clip = "Interview with Ann Lee about her garden, camera left " * 3 + ".mp4"
    for n in range(copies):
        folder = tmp_path / f"{n} card from the second day of the shoot" / "PRIVATE" / "CLIP"
        folder.mkdir(parents=True)
        (folder / clip).write_bytes(b"identical-bytes")

    def read(path: Path, **_: Any) -> Any:
        if unreadable:
            raise OSError("unreadable")
        return SimpleNamespace(sha256=str(path))

    monkeypatch.setattr(video_identity, "stream_sha256", read)
    sha = "0" * 64 if unreadable or copies == 1 else None
    target = _target_for(folder / clip, sha256=sha, original_name=clip)
    (match,) = relink_by_quick_fp([target], [tmp_path])
    assert match.status == ("ambiguous" if sha is None else "missing")
    assert short_fail_message(match.reason) == match.reason
    if sha is None:
        assert match.reason.startswith("Search a folder that holds only the right file. ")
    elif unreadable:
        assert match.reason.startswith("Check the drive or the file permissions, then try again. ")
    else:
        assert match.reason.endswith("not a new export of it.")
