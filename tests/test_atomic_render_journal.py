"""A journaled Part overwrite is rolled back or finished by ``recover_replace_journals``."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from podcast_mcp.export.names import PARTIAL_TEMP, parse_replace_journal
from podcast_mcp.util import atomic_render
from podcast_mcp.util.atomic_render import recover_replace_journals, render_atomic_replace_all

STEM = "Interview"
OLD = {
    f"{STEM}.mp3": b"old-mp3",
    f"{STEM}.srt": b"old-srt",
    f"{STEM}.vtt": b"old-vtt",
    f"{STEM}.chapters.json": b"old-chapters",
}
NEW = {f"{STEM}.mp3": b"new-mp3", f"{STEM}.srt": b"new-srt", f"{STEM}.chapters.json": b"new-ch"}
OTHER = {"Other.mp3": b"other", f"{STEM} 2.mp3": b"neighbour", ".keep": b"dotfile"}

# After the swap the last backup rename is renamed[3]; linking ends at linked[2].
ROLLED_BACK = ["journal", "renamed[0]", "renamed[3]", "linking", "linked[0]", "linked[2]"]
ROLLED_FORWARD = ["published", "backup_deleted[0]"]


class _Killed(BaseException):
    pass


@pytest.fixture
def export_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "export"
    folder.mkdir()
    for name, data in {**OLD, **OTHER}.items():
        (folder / name).write_bytes(data)
    return folder


def _swap(folder: Path, *, journal_stem: str | None = STEM) -> list[Path]:
    dests = [folder / name for name in NEW]

    def render(temps: list[Path]) -> None:
        for temp, dest in zip(temps, dests, strict=True):
            temp.write_bytes(NEW[dest.name])

    replace = [folder / name for name in OLD]
    return render_atomic_replace_all(dests, render, replace=replace, journal_stem=journal_stem)


def _killed_at(monkeypatch: pytest.MonkeyPatch, folder: Path, step: str) -> Path:
    """Run a swap, copy the folder as it stands right after *step*, then stop the swap there."""
    snapshot = folder.parent / "snapshot"

    def checkpoint(reached: str) -> None:
        if reached == step:
            shutil.copytree(folder, snapshot)
            raise _Killed

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    with pytest.raises(_Killed):
        _swap(folder)
    monkeypatch.undo()
    return snapshot


def _files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _journals(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if parse_replace_journal(p.name))


def _assert_set(folder: Path, expected: dict[str, bytes], *, allow_temps: bool = False) -> None:
    found = _files(folder)
    if allow_temps:
        found = {n: b for n, b in found.items() if PARTIAL_TEMP.search(n) is None}
    assert found == {**expected, **OTHER}


@pytest.mark.parametrize("step", ROLLED_BACK + ROLLED_FORWARD)
def test_recovery_gives_the_old_bytes_or_the_new_set(monkeypatch, export_dir, step) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, step)

    settled = recover_replace_journals(snapshot)

    assert settled == [STEM]
    _assert_set(snapshot, OLD if step in ROLLED_BACK else NEW)


@pytest.mark.parametrize("step", ROLLED_BACK + ROLLED_FORWARD)
def test_an_unreadable_journal_recovers_by_file_names_alone(
    monkeypatch, export_dir, step, caplog
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, step)
    (journal,) = [p for p in snapshot.iterdir() if parse_replace_journal(p.name)]
    journal.write_bytes(b'{"version": 1, "temps": [')

    recover_replace_journals(snapshot)

    _assert_set(snapshot, OLD if step in ROLLED_BACK else NEW, allow_temps=True)
    assert not [n for n in _files(snapshot) if n.endswith(".replaced")]
    assert not _journals(snapshot)
    assert "unreadable overwrite journal" in caplog.text


@pytest.mark.parametrize("step", ROLLED_BACK + ROLLED_FORWARD)
def test_a_readable_journal_also_clears_the_temps(monkeypatch, export_dir, step) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, step)

    recover_replace_journals(snapshot)

    assert not [n for n in _files(snapshot) if PARTIAL_TEMP.search(n)]
    assert not [n for n in _files(snapshot) if n.startswith(".") and n != ".keep"]


@pytest.mark.parametrize("step", ROLLED_BACK + ROLLED_FORWARD)
def test_recovery_is_idempotent(monkeypatch, export_dir, step) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, step)
    recover_replace_journals(snapshot)
    after = _files(snapshot)

    assert recover_replace_journals(snapshot) == []
    assert _files(snapshot) == after


def test_a_torn_copy_of_a_destination_is_removed_when_linking_rolls_back(
    monkeypatch, export_dir
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linking")
    (snapshot / f"{STEM}.mp3").write_bytes(b"torn")

    recover_replace_journals(snapshot)

    _assert_set(snapshot, OLD)


def test_a_new_only_destination_is_removed_when_linking_rolls_back(monkeypatch, export_dir) -> None:
    for name in (f"{STEM}.vtt", f"{STEM}.srt"):
        (export_dir / name).unlink()
    old = {n: b for n, b in OLD.items() if n not in (f"{STEM}.vtt", f"{STEM}.srt")}
    dests = [export_dir / name for name in NEW]
    snapshot = export_dir.parent / "snapshot"

    def checkpoint(step: str) -> None:
        if step == "linked[2]":
            shutil.copytree(export_dir, snapshot)
            raise _Killed

    def render(temps: list[Path]) -> None:
        for temp, dest in zip(temps, dests, strict=True):
            temp.write_bytes(NEW[dest.name])

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    with pytest.raises(_Killed):
        render_atomic_replace_all(
            dests, render, replace=[export_dir / n for n in old], journal_stem=STEM
        )
    monkeypatch.undo()

    recover_replace_journals(snapshot)

    _assert_set(snapshot, old)


def test_a_refused_restore_keeps_the_journal_and_raises_then_a_rerun_finishes(
    monkeypatch, export_dir
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[2]")
    real = os.replace

    def refuse(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if str(src).endswith(".replaced"):
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(atomic_render.os, "replace", refuse)
    with pytest.raises(PermissionError):
        recover_replace_journals(snapshot)
    assert _journals(snapshot)
    monkeypatch.undo()

    recover_replace_journals(snapshot)

    _assert_set(snapshot, OLD)
    assert not _journals(snapshot)


def test_a_restore_that_stops_halfway_does_not_lose_the_restored_files_on_rerun(
    monkeypatch, export_dir
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[2]")
    real = os.replace
    restored: list[str] = []

    def die_on_second(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if str(src).endswith(".replaced"):
            if restored:
                raise PermissionError("in use")
            restored.append(str(dst))
        real(src, dst)

    monkeypatch.setattr(atomic_render.os, "replace", die_on_second)
    with pytest.raises(PermissionError):
        recover_replace_journals(snapshot)
    monkeypatch.undo()

    recover_replace_journals(snapshot)

    _assert_set(snapshot, OLD)


def test_recovery_touches_only_the_journaled_stem(monkeypatch, export_dir) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[0]")
    stranger = snapshot / ".Other.mp3.0123456789abcdef0123456789abcdef.replaced"
    stranger.write_bytes(b"someone else's backup")

    recover_replace_journals(snapshot)

    assert stranger.read_bytes() == b"someone else's backup"


def test_no_journal_means_nothing_is_touched(export_dir) -> None:
    before = _files(export_dir)

    assert recover_replace_journals(export_dir) == []
    assert recover_replace_journals(export_dir / "missing") == []
    assert _files(export_dir) == before


def test_the_journal_state_is_in_its_name_at_every_step(monkeypatch, export_dir) -> None:
    seen: dict[str, list[str]] = {}

    def checkpoint(step: str) -> None:
        seen[step] = _journals(export_dir)

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    _swap(export_dir)

    state = {
        "swapping": ["journal", "renamed[0]", "renamed[3]"],
        "linking": ["linking", "linked[0]", "linked[2]"],
        "published": ["published", "backup_deleted[0]", "backup_deleted[3]"],
    }
    for name, steps in state.items():
        for step in steps:
            assert seen[step] == [f".{STEM}.replace-{name}.json"], step
    assert _journals(export_dir) == []
    _assert_set(export_dir, NEW)


def test_without_a_journal_stem_no_journal_is_written(monkeypatch, export_dir) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(
        atomic_render, "_swap_checkpoint", lambda _: seen.append(_journals(export_dir))
    )

    _swap(export_dir, journal_stem=None)

    assert seen and not any(seen)
    _assert_set(export_dir, NEW)


def test_an_in_process_failure_rolls_back_and_removes_the_journal(export_dir) -> None:
    (export_dir / f"{STEM}.srt").unlink()
    (export_dir / f"{STEM}.srt").mkdir()
    dests = [export_dir / name for name in NEW]

    with pytest.raises(OSError):
        render_atomic_replace_all(
            dests,
            lambda temps: [t.write_bytes(b"x") for t in temps],
            replace=[export_dir / f"{STEM}.mp3", export_dir / f"{STEM}.vtt"],
            journal_stem=STEM,
        )

    assert not _journals(export_dir)
    assert (export_dir / f"{STEM}.mp3").read_bytes() == OLD[f"{STEM}.mp3"]
    assert (export_dir / f"{STEM}.vtt").read_bytes() == OLD[f"{STEM}.vtt"]


def test_a_backup_that_cannot_be_deleted_keeps_a_published_journal_for_recovery(
    monkeypatch, export_dir
) -> None:
    real_unlink = Path.unlink

    def stubborn(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".replaced") and self.name.startswith(f".{STEM}.mp3."):
            raise PermissionError("in use")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stubborn)
    _swap(export_dir)
    monkeypatch.undo()

    assert _journals(export_dir) == [f".{STEM}.replace-published.json"]

    recover_replace_journals(export_dir)

    _assert_set(export_dir, NEW)
    assert not _journals(export_dir)


def test_a_process_killed_after_the_first_link_is_recovered(tmp_path: Path, export_dir) -> None:
    script = textwrap.dedent(
        """
        import os, sys
        from pathlib import Path
        from podcast_mcp.util import atomic_render

        folder = Path(sys.argv[1])

        def die(step):
            if step == "linked[0]":
                os._exit(9)

        atomic_render._swap_checkpoint = die
        names = ["Interview.mp3", "Interview.srt", "Interview.chapters.json"]
        dests = [folder / n for n in names]
        atomic_render.render_atomic_replace_all(
            dests,
            lambda temps: [t.write_bytes(b"new") for t in temps],
            replace=[p for p in folder.glob("Interview.*")],
            journal_stem="Interview",
        )
        """
    )

    run = subprocess.run([sys.executable, "-c", script, str(export_dir)], check=False)

    assert run.returncode == 9
    assert _journals(export_dir) == [f".{STEM}.replace-linking.json"]
    recover_replace_journals(export_dir)
    _assert_set(export_dir, OLD)
    assert not [n for n in _files(export_dir) if n.startswith(".") and n != ".keep"]


@pytest.mark.parametrize("step", ["linking", "linked[0]", "linked[1]"])
def test_a_case_variant_of_an_old_name_does_not_leave_a_mix(
    monkeypatch, tmp_path: Path, step: str
) -> None:
    folder = tmp_path / "export"
    folder.mkdir()
    probe = folder / "Probe.MP3"
    probe.write_bytes(b"x")
    if (folder / "probe.mp3").exists():
        pytest.skip("case-insensitive folder: the variants are one file")
    probe.unlink()
    old = {"S.MP3": b"old-mp3", "S.srt": b"old-srt"}
    for name, data in old.items():
        (folder / name).write_bytes(data)
    dests = [folder / "S.mp3", folder / "S.srt"]
    snapshot = tmp_path / "snapshot"

    def checkpoint(reached: str) -> None:
        if reached == step:
            shutil.copytree(folder, snapshot)
            raise _Killed

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    with pytest.raises(_Killed):
        render_atomic_replace_all(
            dests,
            lambda temps: [t.write_bytes(b"new") for t in temps],
            replace=[folder / name for name in old],
            journal_stem="S",
        )
    monkeypatch.undo()

    recover_replace_journals(snapshot)

    assert _files(snapshot) == old


@pytest.mark.parametrize("readable", [True, False])
def test_a_stale_backup_of_the_same_stem_is_left_alone_by_a_readable_journal(
    monkeypatch, export_dir, readable: bool
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[2]")
    stale_mp3 = snapshot / f".{STEM}.mp3.{'b' * 32}.replaced"
    stale_wav = snapshot / f".{STEM}.wav.{'c' * 32}.replaced"
    stale_mp3.write_bytes(b"stale-mp3")
    stale_wav.write_bytes(b"stale-wav")
    if not readable:
        (journal,) = [p for p in snapshot.iterdir() if parse_replace_journal(p.name)]
        journal.write_bytes(b"not json")

    recover_replace_journals(snapshot)

    if readable:
        assert stale_mp3.read_bytes() == b"stale-mp3"
        assert stale_wav.read_bytes() == b"stale-wav"
        assert (snapshot / f"{STEM}.mp3").read_bytes() == OLD[f"{STEM}.mp3"]
        assert not (snapshot / f"{STEM}.wav").exists()
    else:
        assert not stale_wav.exists() and not stale_mp3.exists()
        assert (snapshot / f"{STEM}.wav").read_bytes() == b"stale-wav"


def test_a_published_journal_deletes_only_its_own_backups(monkeypatch, export_dir) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "published")
    stale = snapshot / f".{STEM}.wav.{'c' * 32}.replaced"
    stale.write_bytes(b"stale")

    recover_replace_journals(snapshot)

    assert stale.read_bytes() == b"stale"
    stale.unlink()
    _assert_set(snapshot, NEW, allow_temps=True)


def test_a_deeply_nested_journal_is_unreadable_not_a_crash(monkeypatch, export_dir, caplog) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[0]")
    (journal,) = [p for p in snapshot.iterdir() if parse_replace_journal(p.name)]
    journal.write_text("[" * 200000, encoding="utf-8")

    recover_replace_journals(snapshot)

    _assert_set(snapshot, OLD, allow_temps=True)
    assert "unreadable overwrite journal" in caplog.text


def test_recovery_with_an_episode_name_reaps_part_temps_only(export_dir) -> None:
    part = export_dir / f"Other.1.{'a' * 32}.partial.srt"
    episode = export_dir / f"Ep.1.{'b' * 32}.partial.srt"
    plain = export_dir / f"Ep.1.{'b' * 32}.partial.zzz"
    for path in (part, episode, plain):
        path.write_bytes(b"x")

    recover_replace_journals(export_dir, "Ep")

    assert not part.exists()
    assert episode.exists() and plain.exists()


def _fail_in_process_at(monkeypatch, folder: Path, step: str) -> None:
    def checkpoint(reached: str) -> None:
        if reached == step:
            raise RuntimeError("boom")

    monkeypatch.setattr(atomic_render, "_swap_checkpoint", checkpoint)
    with pytest.raises(RuntimeError):
        _swap(folder)
    monkeypatch.undo()


def test_a_refused_backup_restore_in_process_leaves_recovery_the_old_set(
    monkeypatch, export_dir
) -> None:
    real = Path.rename

    refused: list[str] = []

    def refuse(self: Path, target: Path) -> Path:
        if self.name.startswith(f".{STEM}.srt.") and self.name.endswith(".replaced"):
            refused.append(self.name)
            raise PermissionError("open elsewhere")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", refuse)
    _fail_in_process_at(monkeypatch, export_dir, "linked[2]")
    monkeypatch.undo()

    assert refused

    recover_replace_journals(export_dir)

    _assert_set(export_dir, OLD)
    assert not _journals(export_dir)


def test_a_refused_removal_in_process_puts_nothing_back_until_recovery(
    monkeypatch, export_dir
) -> None:
    real = Path.unlink

    refused: list[str] = []

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self.name == f"{STEM}.srt":
            refused.append(self.name)
            raise PermissionError("open elsewhere")
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    _fail_in_process_at(monkeypatch, export_dir, "linked[2]")
    monkeypatch.undo()
    assert refused
    assert [n for n in _files(export_dir) if n.endswith(".replaced")]
    assert _journals(export_dir) == [f".{STEM}.replace-linking.json"]

    recover_replace_journals(export_dir)

    _assert_set(export_dir, OLD)


def test_an_interrupt_right_after_the_published_rename_rolls_back_cleanly(
    monkeypatch, export_dir
) -> None:
    real = atomic_render._advance_journal

    def interrupted(journal: Path, state: str) -> Path:
        moved = real(journal, state)
        if state == "published":
            raise KeyboardInterrupt
        return moved

    monkeypatch.setattr(atomic_render, "_advance_journal", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _swap(export_dir)
    monkeypatch.undo()

    _assert_set(export_dir, OLD)
    assert not _journals(export_dir)


def test_a_published_journal_rolls_forward_even_after_the_user_deleted_a_new_file(
    monkeypatch, export_dir
) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "backup_deleted[0]")
    (snapshot / f"{STEM}.srt").unlink()

    recover_replace_journals(snapshot)

    _assert_set(snapshot, {n: b for n, b in NEW.items() if n != f"{STEM}.srt"})
    assert not _journals(snapshot)


def _interrupted_after_published(monkeypatch, then) -> None:
    """Interrupt the swap right after its ``published`` rename; *then* runs on the next advance."""
    real = atomic_render._advance_journal
    seen: list[str] = []

    def advance(journal: Path, state: str) -> Path:
        if state != "published":
            then(journal, state, seen)
        moved = real(journal, state)
        seen.append(state)
        if state == "published":
            raise KeyboardInterrupt
        return moved

    monkeypatch.setattr(atomic_render, "_advance_journal", advance)


def test_a_kill_during_the_rollback_after_the_published_step_back_recovers_the_old_set(
    monkeypatch, export_dir
) -> None:
    snapshot = export_dir.parent / "snapshot"

    def kill(journal: Path, state: str, seen: list[str]) -> None:
        if state == "swapping":
            shutil.copytree(export_dir, snapshot)
            raise _Killed

    _interrupted_after_published(monkeypatch, kill)
    with pytest.raises(_Killed):
        _swap(export_dir)
    monkeypatch.undo()

    assert _journals(snapshot) == [f".{STEM}.replace-linking.json"]
    recover_replace_journals(snapshot)
    _assert_set(snapshot, OLD)


def test_a_rollback_that_cannot_step_the_journal_back_keeps_the_new_set_whole(
    monkeypatch, export_dir
) -> None:
    def refuse(journal: Path, state: str, seen: list[str]) -> None:
        if state == "linking" and "published" in seen:
            raise PermissionError("in use")

    _interrupted_after_published(monkeypatch, refuse)
    with pytest.raises(KeyboardInterrupt):
        _swap(export_dir)
    monkeypatch.undo()

    assert _journals(export_dir) == [f".{STEM}.replace-published.json"]
    recover_replace_journals(export_dir)
    _assert_set(export_dir, NEW)


def test_recovery_reaps_a_chapters_temp_beside_a_live_journal(monkeypatch, export_dir) -> None:
    snapshot = _killed_at(monkeypatch, export_dir, "linked[0]")
    chapters = snapshot / f"{STEM}.chapters.4242.{'a' * 32}.partial.json"
    chapters.write_bytes(b"half")

    recover_replace_journals(snapshot, "Episode")

    assert not chapters.exists()
    _assert_set(snapshot, OLD, allow_temps=True)


def test_the_episodes_own_temp_is_left_alone_whatever_its_spelling(export_dir) -> None:
    own = [
        f"Caf\u00e9.chapters.1.{'a' * 32}.partial.json",
        f"Cafe\u0301.chapters.1.{'b' * 32}.partial.json",
        f"CAFE\u0301.1.{'c' * 32}.partial.mp3",
        f"café.1.{'d' * 32}.partial.feed.xml",
    ]
    for name in own:
        (export_dir / name).write_bytes(b"x")

    recover_replace_journals(export_dir, "Caf\u00e9")

    assert all((export_dir / name).exists() for name in own)
