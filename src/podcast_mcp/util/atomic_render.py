"""Publish rendered cache artifacts without exposing partial output."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, cast

from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import (
    fsync_directory,
    fsync_file,
    is_windows_sharing_error,
    publish_completed_file,
    retry_windows_sharing,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedPermissionError

log = logging.getLogger(__name__)

_PARTIAL_OF = re.compile(r"(?P<stem>.+)\.\d+\.[0-9a-f]{32}\.partial\.(?P<ext>.+)")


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


def _held(dest: Path) -> CodedPermissionError:
    return CodedPermissionError(
        f"'{dest.name}' could not be replaced. It may be open in another program, which you can "
        "close, or be read-only.",
        code="export_file_held",
    )


def _refuse_held(dest: Path) -> None:
    """Refuse a file that Windows won't replace. What else can go wrong shows at the publish."""
    if not dest.is_file():
        return
    if not os.access(dest, os.W_OK):
        raise _held(dest)
    try:
        # A file renamed to its own name asks for the right that a replace needs.
        retry_windows_sharing(partial(os.rename, dest, dest))
    except OSError as exc:
        if is_windows_sharing_error(exc):
            raise _held(dest) from exc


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
    no temp is left behind. ``reap_partials`` as in ``render_atomic``. A file that Windows
    can't replace because a program has it open raises ``export_file_held``, before the render
    when it is open by then.
    """
    if host_platform.current().is_nt:
        for dest in dests:
            _refuse_held(dest)
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if reap_partials:
            remove_partials(dest)
    temps = [_partial_path(dest) for dest in dests]
    try:
        render(temps)
        if before_publish is not None:
            before_publish()
        for tmp, dest in zip(temps, dests, strict=True):
            try:
                publish_completed_file(tmp, dest)
            except PermissionError as exc:
                if is_windows_sharing_error(exc):
                    raise _held(dest) from exc
                raise
        return list(dests)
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


def _rollback_swap(
    directory: Path,
    journal_stem: str | None,
    published: list[Path],
    renamed: list[tuple[Path, Path]],
    journal: Path | None,
) -> None:
    # An interrupt can land between a journal rename and the rebinding of ``journal``.
    if journal_stem is not None:
        journal = _find_journal(directory, journal_stem)
    # ``published`` means a complete committed set: step back to ``linking`` before any new
    # file goes, and if that fails keep the new set whole.
    if journal is not None and journal.name.endswith(".replace-published.json"):
        try:
            journal = _advance_journal(journal, "linking")
        except OSError:
            return
    gone = True
    for dest in published:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            gone = False
    # With a journal, a new file left in place must not meet restored old files: recovery
    # would take the restored ones for new. So nothing is put back unless every new file
    # is gone and the journal says rollback-only (``swapping``); otherwise recovery does it.
    if journal is None or gone:
        restored = gone
        try:
            if journal is not None:
                journal = _advance_journal(journal, "swapping")
        except OSError:
            restored = False
        else:
            for old, backup in reversed(renamed):
                try:
                    backup.rename(old)
                except OSError:
                    restored = False
        fsync_directory(directory)
        if journal is not None and restored:
            with contextlib.suppress(OSError):
                journal.unlink()


def _cleanup_swap_backups(
    directory: Path, journal: Path | None, renamed: list[tuple[Path, Path]]
) -> None:
    # The set is published; a backup that cannot be deleted is left hidden, not rolled back.
    leftover = False
    for index, (_, backup) in enumerate(renamed):
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            leftover = True
        _swap_checkpoint(f"backup_deleted[{index}]")
    fsync_directory(directory)
    if journal is not None and not leftover:
        with contextlib.suppress(OSError):
            journal.unlink()
            fsync_directory(directory)


def render_atomic_replace_all(
    dests: Sequence[Path],
    render: Callable[[list[Path]], object],
    *,
    replace: Sequence[Path] = (),
    before_publish: Callable[[], object] | None = None,
    journal_stem: str | None = None,
) -> list[Path]:
    """Publish ``dests`` without clobbering, first moving the files in ``replace`` aside.

    Once every temp is rendered and ``before_publish`` has passed, each file of ``replace`` is
    renamed to a hidden backup, the destinations are linked in (a name another writer took raises
    ``FileExistsError``), and the backups are deleted. On any failure or cancel the published
    files are removed and the backups restored, so the old set comes back byte for byte (unless
    the system refuses a restore, or, with a journal, a removal: recovery then finishes it); a
    backup rename the system refuses raises ``export_part_replace_failed``. A reader sees no
    snapshot in between.

    With *journal_stem* (a Part's stem, all files in one folder) the swap is journaled in a hidden
    ``.<stem>.replace-<state>.json`` so a process that dies mid-swap is recovered by
    ``recover_replace_journals``. Without it a crash leaves the old files as hidden ``.replaced``
    backups.
    """
    for dest in dests:
        dest.parent.mkdir(parents=True, exist_ok=True)
    temps = [_partial_path(dest) for dest in dests]
    directory = dests[0].parent
    published: list[Path] = []
    backups: list[tuple[Path, Path]] = [(old, _backup_path(old)) for old in replace]
    renamed: list[tuple[Path, Path]] = []
    journal: Path | None = None
    try:
        try:
            render(temps)
            if before_publish is not None:
                before_publish()
            if journal_stem is not None:
                payload = {
                    "version": 1,
                    "dests": [dest.name for dest in dests],
                    "temps": [tmp.name for tmp in temps],
                    "backups": [[old.name, backup.name] for old, backup in backups],
                }
                journal = _journal_file(directory, journal_stem, "swapping")
                write_json_atomic(journal, payload)
                fsync_directory(directory)
            _swap_checkpoint("journal")
            for index, (old, backup) in enumerate(backups):
                try:
                    retry_windows_sharing(partial(old.rename, backup))
                except OSError as exc:
                    raise CodedPermissionError(
                        f"'{old.name}' could not be replaced; it may be open in another program. "
                        "The earlier export is unchanged.",
                        code="export_part_replace_failed",
                    ) from exc
                renamed.append((old, backup))
                _swap_checkpoint(f"renamed[{index}]")
            fsync_directory(directory)
            if journal is not None:
                journal = _advance_journal(journal, "linking")
            _swap_checkpoint("linking")
            for index, (tmp, dest) in enumerate(zip(temps, dests, strict=True)):
                _link_new(tmp, dest)
                published.append(dest)
                _swap_checkpoint(f"linked[{index}]")
            fsync_directory(directory)
            if journal is not None:
                journal = _advance_journal(journal, "published")
        except BaseException:
            _rollback_swap(directory, journal_stem, published, renamed, journal)
            raise
        _swap_checkpoint("published")
        _cleanup_swap_backups(directory, journal, renamed)
    finally:
        for tmp in temps:
            tmp.unlink(missing_ok=True)
    return list(dests)


def _swap_checkpoint(step: str) -> None:
    """Called after each step of a swap; a test replaces it to stop the swap at that point."""


def _journal_file(directory: Path, stem: str, state: str) -> Path:
    # Imported late: export.audio imports this module, so export.names cannot load at import time.
    from podcast_mcp.export.names import replace_journal_name

    return directory / replace_journal_name(stem, state)


def _find_journal(directory: Path, stem: str) -> Path | None:
    from podcast_mcp.export.names import REPLACE_JOURNAL_STATES

    for state in REPLACE_JOURNAL_STATES:
        path = _journal_file(directory, stem, state)
        if path.exists():
            return path
    return None


def _advance_journal(journal: Path, state: str) -> Path:
    from podcast_mcp.export.names import parse_replace_journal

    parsed = parse_replace_journal(journal.name)
    assert parsed is not None
    target = _journal_file(journal.parent, parsed[0], state)
    os.replace(journal, target)
    fsync_directory(journal.parent)
    return target


def recover_replace_journals(export_dir: Path, episode_name: str | None = None) -> list[str]:
    """Finish or undo every interrupted journaled swap in *export_dir*; the stems it settled.

    Callers hold ``render_lock``, so no swap is live. A ``published`` journal means the new set is
    complete: its backups are dropped. A ``swapping`` or ``linking`` one rolls back to the old
    set. The journal's ``backups`` list (exact old and backup names) says what to restore or
    drop; only when the journal is unreadable does recovery fall back to the ``.replaced`` names
    of the Part. There ``replace`` was every existing file of the Part's names, so a name with no
    backup is an old file in ``swapping`` and a new (possibly torn) one in ``linking``. Safe to
    repeat. An ``OSError`` leaves the journal in place for the next run.

    With *episode_name*, ``render_atomic`` temps a crashed writer left for a Part's names are
    deleted too; the episode's own files are never a Part's, so their temps are left to their
    writer.
    """
    from podcast_mcp.export.names import parse_replace_journal

    if not export_dir.is_dir():
        return []
    settled: list[str] = []
    for entry in sorted(export_dir.iterdir()):
        parsed = parse_replace_journal(entry.name)
        if parsed is None or not entry.is_file():
            continue
        _recover_journal(export_dir, entry, *parsed)
        settled.append(parsed[0])
    if episode_name is not None:
        _reap_part_temps(export_dir, episode_name)
    return settled


def _reap_part_temps(export_dir: Path, episode_name: str) -> None:
    from podcast_mcp.export.names import episode_file_names, is_part_file_name, name_key

    reserved = {name_key(name) for name in episode_file_names(episode_name)}
    for path in export_dir.iterdir():
        match = _PARTIAL_OF.fullmatch(path.name)
        if match is None or not path.is_file() or path.is_symlink():
            continue
        original = f"{match.group('stem')}.{match.group('ext')}"
        if is_part_file_name(original) and name_key(original) not in reserved:
            path.unlink(missing_ok=True)


def _recover_journal(export_dir: Path, journal: Path, stem: str, state: str) -> None:
    from podcast_mcp.export.names import (
        PARTIAL_TEMP,
        REPLACE_JOURNAL_STATES,
        REPLACED_BACKUP,
        name_key,
        part_file_names,
    )

    content = _read_journal(journal)
    wanted = {name_key(name) for name in part_file_names(stem)}
    entries = list(export_dir.iterdir())
    present = {path.name for path in entries}
    # A readable journal names its backups exactly; a stale ``.replaced`` of the same stem from an
    # older crash is not one of them. Only an unreadable journal falls back to the name pattern.
    pairs: list[tuple[str, str]] = []
    if content is not None:
        for old, backup in content["backups"]:
            match = REPLACED_BACKUP.fullmatch(backup)
            if (
                match is not None
                and match.group("file") == old
                and name_key(old) in wanted
                and backup in present
            ):
                pairs.append((backup, old))
    else:
        for name in present:
            match = REPLACED_BACKUP.fullmatch(name)
            if match is not None and name_key(match.group("file")) in wanted:
                pairs.append((name, match.group("file")))
    if state == "published":
        for backup, _ in pairs:
            (export_dir / backup).unlink(missing_ok=True)
    else:
        if state == "linking":
            # Exact names: on a case-insensitive folder ``S.MP3`` and ``S.mp3`` are one file, but
            # on a case-sensitive one a new ``S.mp3`` is not the old ``S.MP3`` being restored.
            restoring = {old for _, old in pairs}
            for path in entries:
                if (
                    name_key(path.name) in wanted
                    and path.name not in restoring
                    and path.is_file()
                    and not path.is_symlink()
                ):
                    path.unlink(missing_ok=True)
            fsync_directory(export_dir)
            # Once the new files are gone a rerun must only restore, never delete again.
            journal = _advance_journal(journal, "swapping")
        for backup, original in pairs:
            os.replace(export_dir / backup, export_dir / original)
    if content is not None:
        for name in content["temps"]:
            if Path(name).name == name and PARTIAL_TEMP.search(name) is not None:
                (export_dir / name).unlink(missing_ok=True)
    journal.unlink(missing_ok=True)
    # ``atomic_write`` names its temp ``.<journal name>.<16 hex>.tmp``.
    journal_names = tuple(
        f".{_journal_file(export_dir, stem, s).name}." for s in REPLACE_JOURNAL_STATES
    )
    for path in entries:
        if path.name.startswith(journal_names) and path.name.endswith(".tmp"):
            path.unlink(missing_ok=True)
    fsync_directory(export_dir)


def _read_journal(journal: Path) -> dict[str, Any] | None:
    """The journal's content, or ``None`` (with a warning) when it cannot be trusted."""
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
        if (
            data["version"] == 1
            and isinstance(data["temps"], list)
            and all(isinstance(name, str) for name in data["temps"])
            and isinstance(data["dests"], list)
            and all(isinstance(name, str) for name in data["dests"])
            and isinstance(data["backups"], list)
            and all(
                isinstance(pair, list) and len(pair) == 2 and all(isinstance(n, str) for n in pair)
                for pair in data["backups"]
            )
        ):
            return cast("dict[str, Any]", data)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    log.warning("unreadable overwrite journal %s; recovering from file names alone", journal.name)
    return None


def _backup_path(dest: Path) -> Path:
    """A hidden sibling for the file a replace moves aside (at most 246 bytes for a 255-byte name)."""
    return dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.replaced")


def _link_new(temp: Path, dest: Path) -> None:
    fsync_file(temp)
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
