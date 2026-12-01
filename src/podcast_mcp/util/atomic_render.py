"""Publish rendered cache artifacts without exposing partial output."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from podcast_mcp.util.atomic_file import _fsync_directory, publish_completed_file
from podcast_mcp.util.coded_error import CodedPermissionError


def remove_partials(dest: Path) -> int:
    """Delete ``render_atomic`` temps of ``dest`` (``<stem>.<pid>.<hex>.partial<suffix>``).

    Only safe while holding the lock that serializes every writer of ``dest``
    (``render_lock`` for stems, premix and master): a live writer's temp matches too.
    """
    if not dest.parent.is_dir():
        return 0
    pattern = re.compile(
        rf"{re.escape(dest.stem)}\.\d+\.[0-9a-f]{{32}}\.partial{re.escape(dest.suffix)}"
    )
    removed = 0
    for path in dest.parent.iterdir():
        if pattern.fullmatch(path.name):
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def render_atomic(
    dest: Path,
    render: Callable[[Path], object],
    *,
    before_replace: Callable[[], object] | None = None,
    reap_partials: bool = False,
) -> Path:
    """Render to a unique sibling path and atomically replace ``dest`` on success.

    ``before_replace`` runs after a successful render, right before the swap (a stem
    drops its hash there so no reader pairs the old hash with the new bytes).
    ``reap_partials`` first deletes temps a crashed writer of ``dest`` left (see
    ``remove_partials``; only under the writers' lock).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if reap_partials:
        remove_partials(dest)
    tmp = _partial_path(dest)
    try:
        render(tmp)
        return publish_completed_file(tmp, dest, before_replace=before_replace)
    finally:
        tmp.unlink(missing_ok=True)


def render_atomic_all(
    dests: Sequence[Path],
    render: Callable[[list[Path]], object],
    *,
    before_publish: Callable[[], object] | None = None,
    reap_partials: bool = False,
) -> list[Path]:
    """Render every ``dests[i]`` to its own temp; replace them only once all are rendered.

    ``render`` receives the temps in ``dests`` order. If it (or ``before_publish``, run
    once before the first replace) raises, every ``dest`` keeps its previous contents and
    no temp is left behind. ``reap_partials`` as in ``render_atomic``.
    """
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if reap_partials:
            remove_partials(dest)
    temps = [_partial_path(dest) for dest in dests]
    try:
        render(temps)
        if before_publish is not None:
            before_publish()
        return [publish_completed_file(tmp, dest) for tmp, dest in zip(temps, dests, strict=True)]
    finally:
        for tmp in temps:
            tmp.unlink(missing_ok=True)


def render_atomic_new_all(
    dests: Sequence[Path],
    render: Callable[[list[Path]], object],
    *,
    before_publish: Callable[[], object] | None = None,
) -> list[Path]:
    """``render_atomic_replace_all`` for files that must not exist yet: nothing is overwritten."""
    return render_atomic_replace_all(dests, render, replace=(), before_publish=before_publish)


def render_atomic_replace_all(
    dests: Sequence[Path],
    render: Callable[[list[Path]], object],
    *,
    replace: Sequence[Path] = (),
    before_publish: Callable[[], object] | None = None,
) -> list[Path]:
    """Publish ``dests`` without clobbering, first moving the files in ``replace`` aside.

    Once every temp is rendered and ``before_publish`` has passed, each file of ``replace`` is
    renamed to a hidden backup, the destinations are linked in (a name another writer took raises
    ``FileExistsError``), and the backups are deleted. On any failure or cancel the published
    files are removed and the backups restored, so the old set comes back byte for byte; a backup
    rename the system refuses raises ``export_part_replace_failed``. A reader sees no snapshot in
    between, and a process crash leaves the old files as hidden ``.replaced`` backups: recovery is
    not automatic.
    """
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
    temps = [_partial_path(dest) for dest in dests]
    published: list[Path] = []
    backups: list[tuple[Path, Path]] = []
    try:
        render(temps)
        if before_publish is not None:
            before_publish()
        for old in replace:
            backup = _backup_path(old)
            try:
                old.rename(backup)
            except OSError as exc:
                raise CodedPermissionError(
                    f"'{old.name}' could not be replaced; it may be open in another program. "
                    "The earlier export is unchanged.",
                    code="export_part_replace_failed",
                ) from exc
            backups.append((old, backup))
        for tmp, dest in zip(temps, dests, strict=True):
            _link_new(tmp, dest)
            published.append(dest)
    except BaseException:
        for dest in published:
            with contextlib.suppress(OSError):
                dest.unlink(missing_ok=True)
        for old, backup in reversed(backups):
            with contextlib.suppress(OSError):
                backup.rename(old)
        if backups:
            for directory in {old.parent for old, _ in backups}:
                _fsync_directory(directory)
        raise
    finally:
        for tmp in temps:
            tmp.unlink(missing_ok=True)
    # The set is published; a backup that cannot be deleted is left hidden, not rolled back.
    for _, backup in backups:
        with contextlib.suppress(OSError):
            backup.unlink(missing_ok=True)
    return list(dests)


def _backup_path(dest: Path) -> Path:
    """A hidden sibling for the file a replace moves aside (at most 246 bytes for a 255-byte name)."""
    return dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.replaced")


def _link_new(temp: Path, dest: Path) -> None:
    with temp.open("rb") as handle:
        os.fsync(handle.fileno())
    try:
        os.link(temp, dest)
        return
    except OSError:
        pass
    # A folder without hard links (some external drives), or a name taken meanwhile: copy under
    # an exclusive create, which refuses a name that exists and leaves its file alone.
    out = dest.open("xb")
    try:
        with out, temp.open("rb") as source:
            shutil.copyfileobj(source, out)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            dest.unlink(missing_ok=True)
        raise


def _partial_path(dest: Path) -> Path:
    return dest.with_name(f"{dest.stem}.{os.getpid()}.{uuid.uuid4().hex}.partial{dest.suffix}")
