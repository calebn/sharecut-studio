"""Concurrency and slot-cap tests for shared segment and kit import staging."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from podcast_mcp.segments import import_staging
from podcast_mcp.segments.bundle import export_segments
from podcast_mcp.segments.import_staging import (
    KIT_KIND,
    MAX_STAGED,
    PARTIAL_SUFFIX,
    SEGMENT_KIND,
    STAGED_TTL_SEC,
    ImportStaging,
    StagedKind,
    Upload,
)
from podcast_mcp.segments.kit import KitStore
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.util.coded_error import CodedValueError
from segment_helpers import make_segment_dir

KINDS = [SEGMENT_KIND, KIT_KIND]


def _make_staging(tmp_path: Path, kind: StagedKind) -> ImportStaging:
    store: SegmentStore | KitStore = (
        SegmentStore(tmp_path / "segments") if kind is SEGMENT_KIND else KitStore(tmp_path / "kits")
    )
    return ImportStaging(store, kind)


def _stage_finished(staging: ImportStaging, *, mtime: float | None = None) -> str:
    upload = staging.begin(None)
    staging.open_partial(upload).close()
    staging.finish(upload)
    if mtime is not None:
        os.utime(staging.directory / f"{upload.token}{staging.kind.suffix}", (mtime, mtime))
    return upload.token


def _slot_names(staging: ImportStaging) -> list[str]:
    if not staging.directory.is_dir():
        return []
    return sorted(
        entry.name for entry in staging.directory.iterdir() if staging._is_slot(entry.name)
    )


def _locked_slot_count(staging: ImportStaging) -> int:
    with import_staging._BEGIN:
        return len(_slot_names(staging))


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_finish_is_serialized_behind_waiting_scan_and_respects_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: StagedKind
) -> None:
    """Hosted #5334 race: a concurrent finish() must wait for begin()'s slot scan."""
    staging = _make_staging(tmp_path, kind)
    base = time.time() - 100
    pre_staged = [_stage_finished(staging, mtime=base + idx) for idx in range(MAX_STAGED - 1)]
    in_flight = staging.begin(None)
    staging.open_partial(in_flight).close()

    entered_waiting = threading.Event()
    finish_started = threading.Event()
    finish_done = threading.Event()
    finished_during_waiting = threading.Event()
    errors: list[BaseException] = []

    def finisher() -> None:
        if not entered_waiting.wait(timeout=2.0):
            return
        finish_started.set()
        try:
            staging.finish(in_flight)
        except BaseException as exc:
            errors.append(exc)
        finally:
            finish_done.set()

    real_waiting = staging._waiting
    first_scan = True

    def gated_waiting() -> list[Path]:
        nonlocal first_scan
        if first_scan:
            first_scan = False
            entered_waiting.set()
            assert finish_started.wait(timeout=2.0)
            if finish_done.wait(timeout=0.05):
                finished_during_waiting.set()
        return real_waiting()

    monkeypatch.setattr(staging, "_waiting", gated_waiting)

    thread = threading.Thread(target=finisher)
    thread.start()
    try:
        fifth = staging.begin(None)
    finally:
        thread.join(timeout=2.0)

    assert not thread.is_alive()
    assert errors == []
    assert not finished_during_waiting.is_set()

    staging.open_partial(fifth).close()
    staging.finish(fifth)

    slots = _slot_names(staging)
    assert len(slots) == MAX_STAGED
    assert f"{pre_staged[0]}{kind.suffix}" not in slots
    assert f"{in_flight.token}{kind.suffix}" in slots
    assert f"{fifth.token}{kind.suffix}" in slots


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
@pytest.mark.parametrize("stem", ["busy", "no_room", "write_failed"])
def test_claimed_file_holds_slot_and_put_back_never_exceeds_cap(
    tmp_path: Path, kind: StagedKind, stem: str
) -> None:
    staging = _make_staging(tmp_path, kind)
    base = time.time() - 100
    token_a = _stage_finished(staging, mtime=base)
    code = kind.code(stem)

    arrived: list[str] = []
    with pytest.raises(CodedValueError) as raised:
        with staging.claim(token_a) as claimed:
            assert claimed.name == f".claim-{token_a}"
            for idx in range(MAX_STAGED):
                arrived.append(_stage_finished(staging, mtime=base + 10 + idx))
            assert claimed.exists()
            assert f"{arrived[0]}{kind.suffix}" not in _slot_names(staging)
            assert len(_slot_names(staging)) == MAX_STAGED
            raise CodedValueError("retry later", code=code)

    assert raised.value.code == code
    slots = _slot_names(staging)
    assert len(slots) == MAX_STAGED
    assert f"{token_a}{kind.suffix}" in slots
    assert f"{arrived[0]}{kind.suffix}" not in slots

    with staging.claim(token_a) as retried:
        assert retried.is_file()

    assert len(_slot_names(staging)) == MAX_STAGED - 1


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_all_slots_held_by_partials_and_claims_refuses_until_slot_frees_or_puts_back(
    tmp_path: Path, kind: StagedKind
) -> None:
    staging = _make_staging(tmp_path, kind)
    token_a = _stage_finished(staging)
    partials = [staging.begin(None) for _ in range(MAX_STAGED - 1)]

    with staging.claim(token_a):
        with pytest.raises(CodedValueError) as full:
            staging.begin(None)
        assert full.value.code == kind.code("staging_full")

    # Claim completed normally -> slot freed so begin() succeeds.
    replacement = staging.begin(None)
    staging.drop_partial(replacement)

    # Non-retryable CodedValueError frees the slot.
    token_b = _stage_finished(staging)
    with pytest.raises(CodedValueError) as bad:
        with staging.claim(token_b):
            with pytest.raises(CodedValueError) as full:
                staging.begin(None)
            assert full.value.code == kind.code("staging_full")
            raise CodedValueError("bad hash", code=kind.code("hash_mismatch"))
    assert bad.value.code == kind.code("hash_mismatch")
    replacement = staging.begin(None)
    staging.drop_partial(replacement)

    # Unexpected BaseException frees the slot.
    token_c = _stage_finished(staging)
    with pytest.raises(RuntimeError, match="boom"):
        with staging.claim(token_c):
            with pytest.raises(CodedValueError) as full:
                staging.begin(None)
            assert full.value.code == kind.code("staging_full")
            raise RuntimeError("boom")
    replacement = staging.begin(None)
    staging.drop_partial(replacement)

    # Retryable put-back returns token_d to an evictable waiting slot, so begin() evicts it.
    token_d = _stage_finished(staging)
    with pytest.raises(CodedValueError) as busy:
        with staging.claim(token_d):
            with pytest.raises(CodedValueError) as full:
                staging.begin(None)
            assert full.value.code == kind.code("staging_full")
            raise CodedValueError("busy", code=kind.code("busy"))
    assert busy.value.code == kind.code("busy")

    evicting = staging.begin(None)
    assert f"{token_d}{kind.suffix}" not in _slot_names(staging)
    assert len(_slot_names(staging)) == MAX_STAGED

    for upload in [*partials, evicting]:
        staging.drop_partial(upload)
    assert _slot_names(staging) == []


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_expired_claim_is_swept_and_missing_claim_does_not_mask_retryable_error(
    tmp_path: Path, kind: StagedKind
) -> None:
    staging = _make_staging(tmp_path, kind)
    token_a = _stage_finished(staging)
    partials = [staging.begin(None) for _ in range(MAX_STAGED - 1)]

    with pytest.raises(CodedValueError) as busy:
        with staging.claim(token_a) as claimed:
            expired = time.time() - STAGED_TTL_SEC - 60
            os.utime(claimed, (expired, expired))
            # Sweeping removes the stale .claim- so begin() is not wedged.
            replacement = staging.begin(None)
            assert not claimed.exists()
            assert len(_slot_names(staging)) == MAX_STAGED
            staging.drop_partial(replacement)
            raise CodedValueError("busy", code=kind.code("busy"))

    assert busy.value.code == kind.code("busy")
    assert not (staging.directory / f"{token_a}{kind.suffix}").exists()

    for upload in partials:
        staging.drop_partial(upload)
    assert _slot_names(staging) == []


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_stray_non_token_files_do_not_count_as_slots_or_stall_eviction(
    tmp_path: Path, kind: StagedKind
) -> None:
    staging = _make_staging(tmp_path, kind)
    staging.directory.mkdir(parents=True, exist_ok=True)
    strays = [
        staging.directory / f"not-a-token{kind.suffix}",
        staging.directory / f"not-a-token{PARTIAL_SUFFIX}",
        staging.directory / ".claim-not-a-token",
        staging.directory / f"{'a' * 32}.clip-0.flac",
        staging.directory / f".drop-{'b' * 32}",
    ]
    for path in strays:
        path.write_bytes(b"stray")

    base = time.time() - 100
    tokens = [_stage_finished(staging, mtime=base + idx) for idx in range(MAX_STAGED + 2)]

    assert _slot_names(staging) == sorted(f"{t}{kind.suffix}" for t in tokens[-MAX_STAGED:])
    for path in strays:
        assert path.exists()


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_parallel_begin_finish_claim_and_cancel_never_exceed_cap(
    tmp_path: Path, kind: StagedKind
) -> None:
    staging = _make_staging(tmp_path, kind)
    max_observed = 0
    max_lock = threading.Lock()
    tokens_lock = threading.Lock()
    recent_tokens: list[str] = []

    def record_slots() -> None:
        nonlocal max_observed
        count = _locked_slot_count(staging)
        with max_lock:
            if count > max_observed:
                max_observed = count

    def worker(worker_id: int) -> None:
        for step in range(8):
            upload: Upload | None = None
            try:
                upload = staging.begin(None)
                record_slots()
                staging.open_partial(upload).close()
                if (worker_id + step) % 5 == 0:
                    staging.drop_partial(upload)
                    upload = None
                    record_slots()
                    continue
                staging.finish(upload)
                token = upload.token
                upload = None
                with tokens_lock:
                    recent_tokens.append(token)
                record_slots()
            except CodedValueError as exc:
                assert exc.code == kind.code("staging_full")
                if upload is not None:
                    staging.drop_partial(upload)
                continue

            action = (worker_id + step) % 4
            if action == 0:
                try:
                    with staging.claim(token):
                        record_slots()
                except CodedValueError as exc:
                    assert exc.code == kind.code("import_unknown")
            elif action == 1:
                try:
                    with staging.claim(token):
                        record_slots()
                        raise CodedValueError("busy", code=kind.code("busy"))
                except CodedValueError as exc:
                    assert exc.code in {kind.code("busy"), kind.code("import_unknown")}
            elif action == 2:
                try:
                    staging.cancel(token)
                except CodedValueError as exc:
                    assert exc.code == kind.code("import_committing")
            record_slots()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(worker, range(8)))

    assert max_observed <= MAX_STAGED
    assert _locked_slot_count(staging) <= MAX_STAGED
    assert recent_tokens


def _stage_real_segment(
    staging: ImportStaging,
    tmp_path: Path,
    *,
    audio: bytes = b"fLaC-clip",
    mtime: float | None = None,
) -> str:
    source_lib = SegmentStore(tmp_path / f"src-{time.time_ns()}")
    added = source_lib.add(make_segment_dir(tmp_path / f"in-{time.time_ns()}", audio=audio))
    bundle_path = export_segments(source_lib, [added.id], tmp_path / f"seg-{time.time_ns()}.zip")
    upload = staging.begin(None)
    with staging.open_partial(upload) as handle:
        handle.write(bundle_path.read_bytes())
    staging.finish(upload)
    if mtime is not None:
        os.utime(staging.directory / f"{upload.token}{staging.kind.suffix}", (mtime, mtime))
    return upload.token


@pytest.mark.parametrize("method", ["clip", "open_clip"])
@pytest.mark.parametrize("cause", ["cancel", "evict", "commit"])
@pytest.mark.parametrize("remove_before_read", [False, True])
def test_clip_extraction_racing_removal_returns_unknown_and_leaves_no_stray_clip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    cause: str,
    remove_before_read: bool,
) -> None:
    staging = _make_staging(tmp_path, SEGMENT_KIND)
    token = _stage_real_segment(staging, tmp_path, mtime=time.time() - 500)
    real_staged_clip = import_staging.staged_clip

    def trigger_removal() -> None:
        if cause == "cancel":
            staging.cancel(token)
        elif cause == "commit":
            with staging.claim(token):
                pass
        else:
            base = time.time() - 100
            for idx in range(MAX_STAGED):
                _stage_finished(staging, mtime=base + idx)

    def racing_staged_clip(source: Path, index: int, dest: Path) -> Path:
        if remove_before_read:
            trigger_removal()
            return real_staged_clip(source, index, dest)
        out = real_staged_clip(source, index, dest)
        trigger_removal()
        return out

    monkeypatch.setattr(import_staging, "staged_clip", racing_staged_clip)

    with pytest.raises(CodedValueError) as raised:
        if method == "clip":
            staging.clip(token, 0)
        else:
            staging.open_clip(token, 0)

    assert raised.value.code == "segment_import_unknown"
    entries = sorted(entry.name for entry in staging.directory.iterdir())
    assert not any(
        name.startswith(f"{token}.clip-") or name.startswith(".clip-") for name in entries
    )


def test_corrupt_staged_bundle_still_reports_invalid_when_file_remains(
    tmp_path: Path,
) -> None:
    staging = _make_staging(tmp_path, SEGMENT_KIND)
    token = _stage_finished(staging)

    with pytest.raises(CodedValueError) as raised:
        staging.open_clip(token, 0)

    assert raised.value.code == "segment_bundle_invalid"
    entries = sorted(entry.name for entry in staging.directory.iterdir())
    assert entries == [f"{token}.sharecutseg"]


@pytest.mark.parametrize("cause", ["cancel", "evict", "commit"])
def test_open_clip_stays_readable_after_concurrent_removal(tmp_path: Path, cause: str) -> None:
    staging = _make_staging(tmp_path, SEGMENT_KIND)
    token = _stage_real_segment(staging, tmp_path, audio=b"fLaC-survives", mtime=time.time() - 500)

    with staging.open_clip(token, 0) as handle:
        if cause == "cancel":
            staging.cancel(token)
        elif cause == "commit":
            with staging.claim(token):
                pass
        else:
            base = time.time() - 100
            for idx in range(MAX_STAGED):
                _stage_finished(staging, mtime=base + idx)
        assert not (staging.directory / f"{token}.clip-0.flac").exists()
        assert handle.read() == b"fLaC-survives"


def test_open_clip_refuses_kit_kind(tmp_path: Path) -> None:
    staging = _make_staging(tmp_path, KIT_KIND)
    with pytest.raises(AssertionError):
        staging.open_clip("a" * 32, 0)


@pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.name)
def test_begin_enforces_caller_supplied_max_bytes_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: StagedKind
) -> None:
    staging = _make_staging(tmp_path, kind)

    # Non-positive cap is a programmer error, never silently accepted.
    for bad_cap in (0, -1):
        with pytest.raises(CodedValueError, match="max_bytes must be positive") as bad_limit:
            staging.begin(None, max_bytes=bad_cap)
        assert bad_limit.value.code == "out_of_range"

    # Smaller than kind.max_bytes: rejects declared_bytes > max_bytes with upload_too_large
    # and formats sub-MiB limits in bytes rather than "0 MiB".
    with pytest.raises(CodedValueError) as too_big:
        staging.begin(1001, max_bytes=1000)
    assert too_big.value.code == kind.code("upload_too_large")
    assert "1000 bytes" in str(too_big.value)
    assert "0 MiB" not in str(too_big.value)
    assert not staging.directory.exists()

    # Smaller cap permits declared_bytes <= max_bytes and checks room against declared_bytes.
    monkeypatch.setattr(import_staging.bundle, "free_bytes", lambda _p: 3000)
    upload = staging.begin(1000, max_bytes=1000)
    staging.drop_partial(upload)

    # Larger than kind.max_bytes: allows declared_bytes up to caller's max_bytes and
    # checks room against 3 * min(declared_bytes, max_bytes) instead of clamping to kind.max_bytes.
    higher_cap = kind.max_bytes + 4096
    declared = kind.max_bytes + 2048
    monkeypatch.setattr(import_staging.bundle, "free_bytes", lambda _p: 3 * kind.max_bytes + 100)
    with pytest.raises(CodedValueError) as no_room:
        staging.begin(declared, max_bytes=higher_cap)
    assert no_room.value.code == kind.code("no_room")

    monkeypatch.setattr(import_staging.bundle, "free_bytes", lambda _p: 3 * declared)
    large_upload = staging.begin(declared, max_bytes=higher_cap)
    staging.drop_partial(large_upload)
