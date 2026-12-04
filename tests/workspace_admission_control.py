import contextlib
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock, ReadWriteLock, Timeout


def key(workspace):
    return hashlib.sha256(os.fsencode(os.path.normcase(workspace.resolve()))).hexdigest()


def gate_lock(root, scope):
    return FileLock(
        root / f"{scope}.admit", timeout=0, preserve_lock_file=True, fallback_to_soft=False
    )


@contextlib.contextmanager
def operation(root, workspace, expected=None):
    scope = key(workspace)
    with contextlib.ExitStack() as stack:
        with gate_lock(root, scope):
            lock = ReadWriteLock(root / f"{scope}.lease", timeout=0)
            stack.callback(lock.close)
            stack.enter_context(lock.read_lock())
        if expected is not None and (
            not workspace.is_dir() or (root / f"{scope}.epoch").read_text() != expected
        ):
            raise LookupError("stale workspace")
        yield


@contextlib.contextmanager
def exclusive(root, paths):
    with contextlib.ExitStack() as stack:
        scopes = sorted({key(path) for path in paths})
        for scope in scopes:
            stack.enter_context(gate_lock(root, scope))
        print("admission closed", flush=True)
        assert input() == "drain"
        for scope in scopes:
            lock = ReadWriteLock(root / f"{scope}.lease", timeout=0)
            stack.callback(lock.close)
            try:
                stack.enter_context(lock.write_lock(timeout=0))
            except Timeout:
                print("draining", flush=True)
                stack.enter_context(lock.write_lock(timeout=10))
        yield


def epoch(root, workspace, value):
    (root / f"{key(workspace)}.epoch").write_text(value)


if len(sys.argv) > 2:
    argv = sys.argv[1:]
    mode, root, source, *extra = argv
    root, source = Path(root), Path(source)
    if mode == "work":
        with operation(root, source):
            print("admitted", flush=True)
            assert input() == "finish"
    elif mode == "move":
        target = Path(extra[0])
        with exclusive(root, (source, target)):
            print("exclusive", flush=True)
            assert input() == "rename"
            os.rename(source, target)
            epoch(root, source, "source-retired")
            epoch(root, target, "target-adopted")
            print("renamed", flush=True)
            assert input() == "finish"
    else:
        try:
            with operation(root, source, extra[0] if extra else None):
                print("admitted")
        except Timeout:
            print("closed")
        except LookupError:
            print("stale")
    raise SystemExit


@contextlib.contextmanager
def begin(*args):
    child = subprocess.Popen(
        [sys.executable, __file__, *map(str, args)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=15)
        child.stdin.close()
        child.stdout.close()


def send(child, line):
    child.stdin.write(f"{line}\n")
    child.stdin.flush()


def read(child, line):
    assert child.stdout.readline().strip() == line


def probe(*args):
    return subprocess.check_output(
        [sys.executable, __file__, "probe", *map(str, args)], text=True, timeout=20
    ).strip()


with TemporaryDirectory(dir=sys.argv[1]) as temp:
    base = Path(temp)
    root, source, target, other = (
        base / name for name in ("authority", "source", "target", "other")
    )
    for folder in (root, source, other):
        folder.mkdir()
    (source / "episode.sharecut").write_text("unchanged")
    if os.name == "nt":
        alias = base / "." / source.name.upper()
        assert alias.samefile(source)
    else:
        alias = base / "source-alias"
        alias.symlink_to(source, target_is_directory=True)
    assert key(alias) == key(source)
    epoch(root, source, "opened")
    with begin("work", root, alias) as active:
        read(active, "admitted")
        lock_files = [root / f"{key(source)}.{name}" for name in ("admit", "lease")]
        lock_ids = [item.stat().st_ino for item in lock_files]
        with begin("move", root, source, target) as mover:
            read(mover, "admission closed")
            assert probe(root, source) == probe(root, target) == "closed"
            assert probe(root, other) == "admitted"
            send(mover, "drain")
            read(mover, "draining")
            send(active, "finish")
            assert active.wait(15) == 0
            read(mover, "exclusive")
            assert probe(root, source) == probe(root, target) == "closed"
            send(mover, "rename")
            read(mover, "renamed")
            assert probe(root, source) == probe(root, target) == "closed"
            assert probe(root, other) == "admitted"
            send(mover, "finish")
            assert mover.wait(15) == 0
    assert [item.stat().st_ino for item in lock_files] == lock_ids
    assert probe(root, source, "opened") == "stale"
    assert not source.exists()
    source.mkdir()
    epoch(root, source, "new")
    assert probe(root, source, "opened") == "stale"
    assert probe(root, source, "new") == "admitted"
    assert probe(root, target, "target-adopted") == "admitted"
    assert (target / "episode.sharecut").read_text() == "unchanged"
    print(
        "CONTROL: separate processes and one persistent authority enforced both handoff paths, alias equivalence, stale generation refusal, and independent-workspace progress."
    )
    with begin("work", root, source) as abandoned:
        read(abandoned, "admitted")
        abandoned.terminate()
        assert abandoned.wait(15) != 0
    lock = ReadWriteLock(root / f"{key(source)}.lease", timeout=0)
    try:
        with lock.write_lock():
            assert lock_files[1].stat().st_ino == lock_ids[1]
    finally:
        lock.close()
    print(
        "CONTROL: after child death an exclusive lease was obtainable and external lock inodes stayed stable.",
        flush=True,
    )
