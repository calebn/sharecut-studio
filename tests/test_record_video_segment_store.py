from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

import podcast_mcp.services.record as record_pkg
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import video_upload_caps as caps
from podcast_mcp.services.record.upload import (
    RecordUploadError,
    RecordUploadService,
    RecordUploadStore,
    sha256_hex,
)
from podcast_mcp.services.record.upload_direct import (
    video_segment_object_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_segment_states import VideoRefusal
from podcast_mcp.services.record.video_segment_store import (
    StagedFile,
    VideoSegmentKey,
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentStore,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_admission import project_ref

GIB = 1024**3
SESSION = "rec_sess_6040"
PID = "p_guestone"


_TABLE_BEFORE_FILE_STAMP = """
CREATE TABLE record_video_segments (
  session_id TEXT NOT NULL, take_index INTEGER NOT NULL, participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL, sha256 TEXT NOT NULL, declared_bytes INTEGER NOT NULL,
  object_key TEXT NOT NULL, upload_id TEXT, start_session_sec REAL NOT NULL,
  duration_sec REAL NOT NULL, rung_id TEXT NOT NULL, state TEXT NOT NULL, reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, retry_after_ns INTEGER NOT NULL DEFAULT 0,
  probe_json TEXT, relpath TEXT, media_id TEXT, created_ns INTEGER NOT NULL,
  updated_ns INTEGER NOT NULL, acked_ns INTEGER, landed_ns INTEGER,
  resumed_ns INTEGER NOT NULL DEFAULT 0, purge_owed INTEGER NOT NULL DEFAULT 0,
  land_attempts INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
)
"""


#: A stopped take long enough that no test meets its limit by accident.
_LONG_TAKE = caps.TakeSpan(86_400.0, live=False)


def _sha(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def _key(
    segment: int = 0, *, take: int = 0, pid: str = PID, session: str = SESSION
) -> VideoSegmentKey:
    return VideoSegmentKey(session, take, pid, segment)


def _reserve(
    store: VideoSegmentStore,
    key: VideoSegmentKey,
    *,
    seed: str = "a",
    declared: int = 1024,
    start: float = 0.0,
    duration: float = 30.0,
    rung: str = "1080p",
    now_ns: int | None = None,
    aborted: str | None = None,
    take_span: caps.TakeSpan | None = _LONG_TAKE,
) -> object:
    sha = _sha(seed)
    return store.reserve(
        key,
        sha256=sha,
        declared_bytes=declared,
        object_key=video_segment_object_key(
            key.session_id, key.participant_id, key.take_index, key.segment_index, sha
        ),
        start_session_sec=start,
        duration_sec=duration,
        rung_id=rung,
        now_ns=now_ns,
        aborted_upload_id=aborted,
        take_span=take_span,
    )


@pytest.fixture
def store(tmp_path: Path) -> VideoSegmentStore:
    opened = VideoSegmentStore(tmp_path / "sync.db")
    yield opened
    opened.close()


def _state(store: VideoSegmentStore, key: VideoSegmentKey) -> VideoSegmentState:
    row = store.get(key)
    assert row is not None
    return VideoSegmentState(row.state)


def _relpath(key: VideoSegmentKey, seed: str = "a") -> str:
    return video_segment_relpath(
        key.session_id, key.participant_id, key.take_index, key.segment_index, _sha(seed)
    )


_PATH = (
    VideoSegmentState.COMPLETING,
    VideoSegmentState.UPLOADED,
    VideoSegmentState.STAGED,
    VideoSegmentState.LANDED,
)


def _walk(
    store: VideoSegmentStore, key: VideoSegmentKey, sha: str, last: VideoSegmentState
) -> None:
    previous = VideoSegmentState.OPEN
    for target in _PATH[: _PATH.index(last) + 1]:
        result = store.transition(
            key,
            sha,
            previous,
            target,
            relpath=_relpath(key) if target is VideoSegmentState.STAGED else None,
            media_id="vid_walk" if target is VideoSegmentState.LANDED else None,
        )
        assert result.applied, (previous, target)
        previous = target


def test_limits_are_the_design_constants() -> None:
    assert caps.VIDEO_SEGMENT_MAX_BYTES == 4 * GIB
    assert caps.VIDEO_MAX_BYTES_PER_SEC == 2 * 50_000_000 // 8
    assert caps.VIDEO_SEGMENT_OVERHEAD_BYTES == 16 * 1024**2
    assert caps.VIDEO_DURATION_MAX_SEC == 900.0
    assert caps.VIDEO_INDEX_MAX == 4095
    assert caps.VIDEO_OPEN_EXPIRY_S == 3 * 24 * 3600
    assert caps.VIDEO_MAX_ATTEMPTS == 3


def test_reserve_creates_an_open_row_with_the_server_built_key(store: VideoSegmentStore) -> None:
    result = _reserve(store, _key(2, take=1), declared=4096, start=12.5, duration=7.0)
    assert result.created is True
    row = result.row
    assert row.state == "open"
    assert row.upload_id is None
    assert row.declared_bytes == 4096
    assert row.start_session_sec == 12.5
    assert row.duration_sec == 7.0
    assert row.rung_id == "1080p"
    assert row.attempts == 0
    assert row.object_key == video_segment_object_key(SESSION, PID, 1, 2, _sha("a"))
    assert store.get(_key(2, take=1)) == row
    assert store.rows_for_participant(SESSION, PID) == [row]


def test_reserve_again_with_the_same_sha_resumes_the_same_row(store: VideoSegmentStore) -> None:
    first = _reserve(store, _key(), declared=2048)
    again = _reserve(store, _key(), declared=2048)
    assert again.created is False
    assert again.row.object_key == first.row.object_key
    assert again.row.created_ns == first.row.created_ns
    assert len(store.rows_for_participant(SESSION, PID)) == 1


def test_set_upload_id_records_once_and_a_second_id_changes_nothing(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    first = store.set_upload_id(_key(), sha, "upload-1")
    assert first.applied and first.row.upload_id == "upload-1"
    other = store.set_upload_id(_key(), sha, "upload-2")
    assert other.applied is False and other.row.upload_id == "upload-1"
    wrong_sha = store.set_upload_id(_key(), _sha("zzz"), "upload-3")
    assert wrong_sha.applied is False and wrong_sha.row.upload_id == "upload-1"
    missing = store.set_upload_id(_key(9), sha, "upload-4")
    assert missing.applied is False and missing.row is None


def test_a_dead_upload_id_is_replaced_only_by_naming_it(store: VideoSegmentStore) -> None:
    _reserve(store, _key(), now_ns=1_000)
    sha = _sha("a")
    store.set_upload_id(_key(), sha, "dead")
    wrong = store.set_upload_id(_key(), sha, "fresh", expected="other")
    assert wrong.applied is False and wrong.row.upload_id == "dead"
    unset = store.set_upload_id(_key(), sha, "fresh")
    assert unset.applied is False and unset.row.upload_id == "dead"
    swapped = store.set_upload_id(_key(), sha, "fresh", expected="dead")
    assert swapped.applied and swapped.row.upload_id == "fresh"
    assert swapped.row.resumed_ns == 1_000
    assert store.set_upload_id(_key(), sha, "later", expected="dead").applied is False


def test_expecting_an_id_when_none_is_stored_is_not_applied(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    result = store.set_upload_id(_key(), _sha("a"), "fresh", expected="dead")
    assert result.applied is False and result.row.upload_id is None


def test_an_upload_id_is_only_set_while_the_row_is_open(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    store.set_upload_id(_key(), sha, "up")
    store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    result = store.set_upload_id(_key(), sha, "fresh", expected="up")
    assert result.applied is False and result.row.upload_id == "up"


def test_two_racing_replacements_of_a_dead_id_apply_once(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    seed = VideoSegmentStore(db)
    _reserve(seed, _key())
    seed.set_upload_id(_key(), _sha("a"), "dead")
    stores = [VideoSegmentStore(db) for _ in range(6)]
    gate = threading.Barrier(len(stores))
    outcomes: list[bool] = []

    def race(index: int) -> None:
        gate.wait()
        outcomes.append(
            stores[index]
            .set_upload_id(_key(), _sha("a"), f"fresh-{index}", expected="dead")
            .applied
        )

    threads = [threading.Thread(target=race, args=(index,)) for index in range(len(stores))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count(True) == 1
    for opened in (seed, *stores):
        opened.close()


@pytest.mark.parametrize(
    "bad_index", [-1, 4096, True, False, "1", 1.5, None], ids=lambda v: repr(v)
)
def test_indexes_outside_the_range_or_not_integers_are_refused(
    store: VideoSegmentStore, bad_index: object
) -> None:
    with pytest.raises(RecordUploadError):
        _reserve(store, VideoSegmentKey(SESSION, 0, PID, bad_index))
    with pytest.raises(RecordUploadError):
        _reserve(store, VideoSegmentKey(SESSION, bad_index, PID, 0))
    assert store.rows_for_participant(SESSION, PID) == []


def test_the_highest_allowed_index_is_accepted(store: VideoSegmentStore) -> None:
    assert _reserve(store, _key(4095, take=4095)).created is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"declared": 0},
        {"declared": caps.VIDEO_SEGMENT_MAX_BYTES + 1},
        {"start": -1.0},
        {"start": 86_401.0},
        {"start": float("nan")},
        {"duration": 0.0},
        {"duration": 900.5},
        {"duration": float("inf")},
        {"rung": ""},
        {"rung": "10 80p"},
        {"rung": "a/b"},
    ],
    ids=lambda o: next(iter(o)) + "=" + repr(next(iter(o.values()))),
)
def test_out_of_range_facts_are_refused_and_store_nothing(
    store: VideoSegmentStore, overrides: dict[str, object]
) -> None:
    with pytest.raises(RecordUploadError):
        _reserve(store, _key(), **overrides)
    assert store.rows_for_participant(SESSION, PID) == []


def test_a_key_that_does_not_match_the_slot_is_refused(store: VideoSegmentStore) -> None:
    sha = _sha("a")
    wrong = video_segment_object_key(SESSION, "p_other", 0, 0, sha)
    with pytest.raises(RecordUploadError):
        store.reserve(
            _key(),
            sha256=sha,
            declared_bytes=10,
            object_key=wrong,
            start_session_sec=0.0,
            duration_sec=1.0,
            rung_id="1080p",
            take_span=None,
        )
    assert store.rows_for_participant(SESSION, PID) == []


def test_a_new_sha_replaces_the_row_while_it_is_open(store: VideoSegmentStore) -> None:
    first = _reserve(store, _key(), seed="a")
    store.set_upload_id(_key(), _sha("a"), "upload-1")
    before = store.get(_key())
    with pytest.raises(caps.VideoUploadNotAbortedError) as refused:
        _reserve(store, _key(), seed="b", declared=4096)
    assert refused.value.row == before == store.get(_key())
    second = _reserve(store, _key(), seed="b", declared=4096, aborted="upload-1")
    assert second.created is True
    assert second.replaced is not None
    assert second.replaced.upload_id == "upload-1"
    assert second.replaced.object_key == first.row.object_key
    assert second.row.sha256 == _sha("b")
    assert second.row.upload_id is None
    assert second.row.declared_bytes == 4096
    assert len(store.rows_for_participant(SESSION, PID)) == 1


@pytest.mark.parametrize("last", _PATH, ids=lambda s: s.value)
def test_a_new_sha_is_refused_once_the_upload_is_past_open(
    store: VideoSegmentStore, last: VideoSegmentState
) -> None:
    _reserve(store, _key(), seed="a")
    _walk(store, _key(), _sha("a"), last)
    before = store.get(_key())
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), seed="b")
    assert caught.value.code == "video_segment_conflict"
    assert store.get(_key()) == before


def test_a_new_sha_replaces_a_failed_or_expired_row(store: VideoSegmentStore) -> None:
    _reserve(store, _key(0), seed="a")
    _walk(store, _key(0), _sha("a"), VideoSegmentState.UPLOADED)
    failed = store.transition(
        _key(0),
        _sha("a"),
        VideoSegmentState.UPLOADED,
        VideoSegmentState.FAILED,
        reason=VideoSegmentReason.SHA256_MISMATCH,
    )
    assert failed.applied and failed.row.attempts == 1
    replaced = _reserve(store, _key(0), seed="b")
    assert replaced.created is True and replaced.row.state == "open"

    _reserve(store, _key(1), seed="c", now_ns=1_000)
    expired = store.expire_open(now_ns=1_000 + caps.VIDEO_OPEN_EXPIRY_S * 10**9 + 1)
    assert [row.key for row in expired] == [_key(1)]
    store.mark_purged(_key(1), _sha("c"), VideoSegmentState.EXPIRED)
    again = _reserve(store, _key(1), seed="d")
    assert again.created is True and again.row.state == "open"


def test_a_failed_row_reopens_with_the_same_sha_until_the_attempt_limit(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    for attempt in range(1, caps.VIDEO_MAX_ATTEMPTS + 1):
        store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
        store.transition(_key(), sha, VideoSegmentState.COMPLETING, VideoSegmentState.UPLOADED)
        failed = store.transition(
            _key(),
            sha,
            VideoSegmentState.UPLOADED,
            VideoSegmentState.FAILED,
            reason=VideoSegmentReason.OBJECT_REJECTED,
        )
        assert failed.row.attempts == attempt
        if attempt < caps.VIDEO_MAX_ATTEMPTS:
            reopened = _reserve(store, _key())
            assert reopened.row.state == "open"
            assert reopened.row.reason is None
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key())
    assert caught.value.code == "video_attempts_exceeded"
    assert _state(store, _key()) is VideoSegmentState.FAILED


def test_the_happy_path_walks_every_state_and_stamps_the_marks(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    done = store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    assert done.applied
    uploaded = store.transition(
        _key(), sha, VideoSegmentState.COMPLETING, VideoSegmentState.UPLOADED
    )
    assert uploaded.row.acked_ns is None and not uploaded.row.file_ack
    staged = store.transition(
        _key(),
        sha,
        VideoSegmentState.UPLOADED,
        VideoSegmentState.STAGED,
        relpath=_relpath(_key()),
        staged=StagedFile(json.dumps({"fps": 30.0}), "4096:17"),
    )
    assert staged.applied
    assert staged.row.file_ack is True
    assert staged.row.acked_ns is not None
    assert staged.row.relpath == _relpath(_key())
    assert json.loads(staged.row.probe_json or "{}") == {"fps": 30.0}
    landed = store.transition(
        _key(), sha, VideoSegmentState.STAGED, VideoSegmentState.LANDED, media_id="vid_1"
    )
    assert landed.applied
    assert landed.row.landed is True and landed.row.landed_ns is not None
    assert landed.row.file_ack is True
    assert landed.row.media_id == "vid_1"


def test_staging_without_a_stored_path_changes_nothing(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.UPLOADED)
    before = store.get(_key())
    result = store.transition(_key(), sha, VideoSegmentState.UPLOADED, VideoSegmentState.STAGED)
    assert result.applied is False
    assert store.get(_key()) == before


def test_land_failed_keeps_file_ack_and_goes_back_to_staged(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.STAGED)
    failed = store.transition(
        _key(),
        sha,
        VideoSegmentState.STAGED,
        VideoSegmentState.LAND_FAILED,
        reason=VideoSegmentReason.SEGMENT_OVERLAP,
    )
    assert failed.row.file_ack is True and failed.row.land_failed is True
    assert failed.row.landed is False
    back = store.transition(_key(), sha, VideoSegmentState.LAND_FAILED, VideoSegmentState.STAGED)
    assert back.applied and back.row.reason is None and back.row.file_ack is True


def test_completing_goes_back_to_open_when_parts_are_missing(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    back = store.transition(_key(), sha, VideoSegmentState.COMPLETING, VideoSegmentState.OPEN)
    assert back.applied and back.row.state == "open"


_S = VideoSegmentState
_ALLOWED = {
    _S.OPEN: {_S.COMPLETING, _S.EXPIRED, _S.REFUSED, _S.DISCARDED},
    _S.COMPLETING: {_S.UPLOADED, _S.OPEN, _S.FAILED, _S.REFUSED, _S.DISCARDED},
    _S.UPLOADED: {_S.STAGED, _S.FAILED, _S.REFUSED, _S.DISCARDED},
    _S.STAGED: {_S.LANDED, _S.LAND_FAILED, _S.FAILED, _S.DISCARDED},
    _S.LAND_FAILED: {_S.STAGED, _S.FAILED, _S.DISCARDED},
    _S.FAILED: {_S.REFUSED, _S.DISCARDED},
    _S.EXPIRED: {_S.REFUSED, _S.DISCARDED},
    _S.LANDED: {_S.STAGED},
    _S.REFUSED: set(),
    _S.DISCARDED: set(),
}


@pytest.mark.parametrize("target", list(_S), ids=lambda s: s.value)
@pytest.mark.parametrize("source", list(_S), ids=lambda s: s.value)
def test_every_pair_of_states_follows_the_written_table(
    tmp_path: Path, source: VideoSegmentState, target: VideoSegmentState
) -> None:
    opened = VideoSegmentStore(tmp_path / "sync.db")
    _reserve(opened, _key())
    with sqlite3.connect(tmp_path / "sync.db") as raw:
        raw.execute(
            "UPDATE record_video_segments SET state = ?, relpath = ?, media_id = NULL",
            (source.value, _relpath(_key())),
        )
    before = opened.get(_key())
    outcome = opened.transition(
        _key(), _sha("a"), source, target, relpath=_relpath(_key()), media_id="vid_m"
    )
    after = opened.get(_key())
    if target in _ALLOWED[source]:
        assert outcome.applied is True
        assert after.state is target
    else:
        assert outcome.applied is False
        assert outcome.row == before and after == before
    opened.close()


@pytest.mark.parametrize("closed", ["failed", "expired"])
def test_a_closed_row_cannot_be_reopened_around_the_quota(
    store: VideoSegmentStore, closed: str
) -> None:
    _reserve(store, _key(0))
    with sqlite3.connect(store.db_path) as raw:
        raw.execute("UPDATE record_video_segments SET state = ? WHERE segment_index = 0", (closed,))
    before = store.rows_for_participant(SESSION, PID)
    result = store.transition(_key(0), _sha("a"), VideoSegmentState(closed), VideoSegmentState.OPEN)
    assert result.applied is False
    assert store.rows_for_participant(SESSION, PID) == before
    assert _state(store, _key(0)) is VideoSegmentState(closed)


def test_two_failed_landing_rounds_count_as_landing_tries_and_not_as_attempts(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.STAGED)
    for _ in range(2):
        failed = store.transition(
            _key(),
            sha,
            VideoSegmentState.STAGED,
            VideoSegmentState.LAND_FAILED,
            reason=VideoSegmentReason.PROJECT_BUSY,
        )
        assert failed.applied
        store.transition(_key(), sha, VideoSegmentState.LAND_FAILED, VideoSegmentState.STAGED)
    row = store.get(_key())
    assert row.land_attempts == 2 and row.attempts == 0


def test_a_segment_that_fails_while_completing_is_closed_with_an_attempt(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    failed = store.transition(
        _key(),
        sha,
        VideoSegmentState.COMPLETING,
        VideoSegmentState.FAILED,
        reason=VideoSegmentReason.OBJECT_REJECTED,
    )
    assert failed.applied and failed.row.attempts == 1 and failed.row.reason == "object_rejected"


def test_a_lost_race_returns_the_current_row_and_does_not_raise(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    won = store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    lost = store.transition(_key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    assert won.applied and not lost.applied
    assert lost.row == won.row
    wrong_sha = store.transition(
        _key(), _sha("b"), VideoSegmentState.COMPLETING, VideoSegmentState.UPLOADED
    )
    assert wrong_sha.applied is False and wrong_sha.row == won.row
    missing = store.transition(_key(5), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    assert missing.applied is False and missing.row is None


def test_concurrent_transitions_apply_exactly_once(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    seed = VideoSegmentStore(db)
    _reserve(seed, _key())
    stores = [VideoSegmentStore(db) for _ in range(8)]
    outcomes: list[bool] = []
    gate = threading.Barrier(len(stores))

    def race(opened: VideoSegmentStore) -> None:
        gate.wait()
        outcomes.append(
            opened.transition(
                _key(), _sha("a"), VideoSegmentState.OPEN, VideoSegmentState.COMPLETING
            ).applied
        )

    threads = [threading.Thread(target=race, args=(opened,)) for opened in stores]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count(True) == 1
    for opened in (seed, *stores):
        opened.close()


def test_wait_reasons_keep_the_state_and_back_off(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.UPLOADED)
    waited = store.defer(
        _key(),
        sha,
        VideoSegmentState.UPLOADED,
        reason=VideoSegmentReason.TAKE_OPEN,
        retry_after_ns=5_000,
    )
    assert waited.applied
    assert waited.row.state == "uploaded"
    assert waited.row.reason == "take_open"
    assert waited.row.retry_after_ns == 5_000
    assert waited.row.attempts == 0
    other_state = store.defer(
        _key(),
        sha,
        VideoSegmentState.STAGED,
        reason=VideoSegmentReason.DISK_FULL,
        retry_after_ns=1,
    )
    assert other_state.applied is False
    assert other_state.row.reason == "take_open"


def test_a_table_from_before_file_stamp_gains_the_column(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    with sqlite3.connect(db) as raw:
        raw.execute(_TABLE_BEFORE_FILE_STAMP)
        raw.execute(
            "INSERT INTO record_video_segments (session_id, take_index, participant_id, "
            "segment_index, sha256, declared_bytes, object_key, start_session_sec, duration_sec, "
            "rung_id, state, relpath, created_ns, updated_ns) "
            "VALUES (?, 0, ?, 0, ?, 4096, 'k', 0.0, 2.0, '720p', 'staged', ?, 1, 1)",
            (SESSION, PID, _sha("a"), _relpath(_key())),
        )
    opened = VideoSegmentStore(db)
    row = opened.get(_key())
    assert row is not None
    assert (row.state, row.relpath, row.file_stamp) == ("staged", _relpath(_key()), None)
    opened.close()


def test_a_saved_files_stamp_is_kept_until_the_file_is_given_up(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.UPLOADED)
    saved = store.transition(
        _key(),
        _sha("a"),
        VideoSegmentState.UPLOADED,
        VideoSegmentState.STAGED,
        relpath=_relpath(_key()),
        staged=StagedFile("{}", "4096:17"),
    )
    assert saved.row is not None and saved.row.file_stamp == "4096:17"
    gone = store.transition(_key(), _sha("a"), VideoSegmentState.STAGED, VideoSegmentState.FAILED)
    assert gone.row is not None and (gone.row.relpath, gone.row.file_stamp) == (None, None)


@pytest.mark.parametrize("saved", [VideoSegmentState.STAGED, VideoSegmentState.LAND_FAILED])
def test_a_row_with_a_saved_file_cannot_be_refused(
    store: VideoSegmentStore, saved: VideoSegmentState
) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.STAGED)
    if saved is VideoSegmentState.LAND_FAILED:
        moved = store.transition(_key(), _sha("a"), VideoSegmentState.STAGED, saved)
        assert moved.applied
    refused = store.transition(
        _key(),
        _sha("a"),
        saved,
        VideoSegmentState.REFUSED,
        reason=VideoSegmentReason.CONSENT_WITHDRAWN,
    )
    assert refused.applied is False
    assert refused.row.relpath == _relpath(_key())


def test_an_open_row_can_be_refused_or_discarded(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0))
    refused = store.transition(
        _key(0),
        _sha("a"),
        VideoSegmentState.OPEN,
        VideoSegmentState.REFUSED,
        reason=VideoSegmentReason.CONSENT_WITHDRAWN,
    )
    assert refused.applied and refused.row.reason == "consent_withdrawn"
    assert refused.row.file_ack is False
    _reserve(store, _key(1))
    discarded = store.transition(
        _key(1), _sha("a"), VideoSegmentState.OPEN, VideoSegmentState.DISCARDED
    )
    assert discarded.applied


def test_a_take_discarded_while_its_camera_lands_again_keeps_the_file_for_undo(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0, take=1))
    _walk(store, _key(0, take=1), _sha("a"), VideoSegmentState.LANDED)
    assert store.transition(
        _key(0, take=1), _sha("a"), VideoSegmentState.LANDED, VideoSegmentState.STAGED
    ).applied
    assert store.mark_take_discarded(SESSION, 1) == 1
    assert store.rows_owing_purge(SESSION) == []


def test_mark_take_discarded_moves_every_row_of_that_take_including_landed(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0, take=1))
    _walk(store, _key(0, take=1), _sha("a"), VideoSegmentState.LANDED)
    _reserve(store, _key(1, take=1))
    _reserve(store, _key(2, take=1))
    store.transition(
        _key(2, take=1),
        _sha("a"),
        VideoSegmentState.OPEN,
        VideoSegmentState.REFUSED,
        reason=VideoSegmentReason.NOT_RECORDED_ROLE,
    )
    _reserve(store, _key(0, take=2))
    assert store.mark_take_discarded(SESSION, 1) == 2
    assert _state(store, _key(0, take=1)) is VideoSegmentState.DISCARDED
    assert _state(store, _key(1, take=1)) is VideoSegmentState.DISCARDED
    assert _state(store, _key(2, take=1)) is VideoSegmentState.REFUSED
    assert _state(store, _key(0, take=2)) is VideoSegmentState.OPEN
    assert store.mark_take_discarded(SESSION, 1) == 0
    assert store.mark_take_discarded("rec_sess_other", 1) == 0


def test_a_discarded_slot_cannot_be_reserved_again_with_another_sha(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    store.mark_take_discarded(SESSION, 0)
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), seed="b")
    assert caught.value.code == "video_segment_conflict"
    same = _reserve(store, _key())
    assert same.created is False and same.row.state == "discarded"


def test_expire_open_only_touches_old_open_rows(store: VideoSegmentStore) -> None:
    window = caps.VIDEO_OPEN_EXPIRY_S * 10**9
    _reserve(store, _key(0), now_ns=1_000)
    _reserve(store, _key(1), now_ns=2_000)
    store.transition(
        _key(1), _sha("a"), VideoSegmentState.OPEN, VideoSegmentState.COMPLETING, now_ns=2_000
    )
    _reserve(store, _key(2), now_ns=window)
    expired = store.expire_open(now_ns=1_000 + window + 1)
    assert [row.key for row in expired] == [_key(0)]
    assert _state(store, _key(0)) is VideoSegmentState.EXPIRED
    assert _state(store, _key(1)) is VideoSegmentState.COMPLETING
    assert _state(store, _key(2)) is VideoSegmentState.OPEN
    assert store.expire_open(now_ns=1_000 + window + 1) == []


def test_resuming_an_open_row_pushes_its_expiry_out(store: VideoSegmentStore) -> None:
    window = caps.VIDEO_OPEN_EXPIRY_S * 10**9
    _reserve(store, _key(), now_ns=1_000)
    _reserve(store, _key(), now_ns=window)
    assert store.expire_open(now_ns=1_000 + window + 1) == []


def test_rows_are_listed_by_participant_and_non_terminal_rows_skip_finished_ones(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(1, take=1))
    _reserve(store, _key(0, take=1))
    _reserve(store, _key(0, take=0))
    _reserve(store, _key(0, pid="p_guesttwo"))
    assert [row.key for row in store.rows_for_participant(SESSION, PID)] == [
        _key(0, take=0),
        _key(0, take=1),
        _key(1, take=1),
    ]
    assert store.rows_for_participant("rec_sess_other", PID) == []
    assert len(store.non_terminal_rows()) == 4
    assert len(store.non_terminal_rows(SESSION)) == 4
    assert store.non_terminal_rows("rec_sess_other") == []
    store.transition(
        _key(0, take=0),
        _sha("a"),
        VideoSegmentState.OPEN,
        VideoSegmentState.REFUSED,
        reason=VideoSegmentReason.PERSON_REMOVED,
    )
    store.mark_take_discarded(SESSION, 1)
    remaining = {row.key for row in store.non_terminal_rows()}
    assert remaining == {_key(0, pid="p_guesttwo")}


def test_failed_and_expired_rows_wait_for_the_guest_and_are_not_worker_work(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0), now_ns=1_000)
    store.expire_open(now_ns=10**18)
    _reserve(store, _key(1))
    sha = _sha("a")
    _walk(store, _key(1), sha, VideoSegmentState.UPLOADED)
    store.transition(
        _key(1),
        sha,
        VideoSegmentState.UPLOADED,
        VideoSegmentState.FAILED,
        reason=VideoSegmentReason.NOT_VIDEO,
    )
    assert store.non_terminal_rows() == []


def _clock(lasted_sec: float, *, live: bool = False) -> caps.TakeSpan:
    return caps.TakeSpan(lasted_sec, live=live)


@pytest.mark.parametrize("duration", [0.5, 2.0, 300.0])
def test_a_segment_holds_at_most_twice_the_top_rate_and_the_overhead(
    store: VideoSegmentStore, duration: float
) -> None:
    most = int(duration * 12_500_000) + 16 * 1024**2
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=most + 1, duration=duration)
    assert caught.value.code == "video_segment_too_large"
    assert store.get(_key()) is None
    assert _reserve(store, _key(), declared=most, duration=duration).created is True


def test_a_long_segment_still_stops_at_four_gib(store: VideoSegmentStore) -> None:
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=4 * GIB + 1, duration=900.0)
    assert caught.value.code == "video_segment_too_large"
    assert _reserve(store, _key(), declared=4 * GIB, duration=900.0).created is True


def test_an_open_segment_cannot_be_shortened_under_its_bytes(store: VideoSegmentStore) -> None:
    _reserve(store, _key(), declared=GIB, duration=300.0)
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=GIB, duration=1.0)
    assert caught.value.code == "video_segment_too_large"
    assert store.get(_key()).duration_sec == 300.0


_QUOTA_CODE = {"session": "video_session_full", "live_take": "video_quota_exceeded"}


@pytest.mark.parametrize(("live", "limit"), [(False, "session"), (True, "live_take")])
def test_lengths_add_to_at_most_what_the_take_lasted_and_one_segment(
    store: VideoSegmentStore, live: bool, limit: str
) -> None:
    clock = _clock(600.0, live=live)
    _reserve(store, _key(0), duration=900.0, take_span=clock)
    _reserve(store, _key(1), duration=600.0, take_span=clock)
    with pytest.raises(caps.VideoQuotaExceededError) as caught:
        _reserve(store, _key(2), duration=0.5, take_span=clock)
    assert (caught.value.code, caught.value.limit) == (_QUOTA_CODE[limit], limit)
    assert store.get(_key(2)) is None


def test_a_segment_over_a_running_take_goes_in_once_it_has_lasted_longer(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0), duration=900.0, take_span=_clock(0.0, live=True))
    with pytest.raises(caps.VideoQuotaExceededError):
        _reserve(store, _key(1), duration=300.0, take_span=_clock(299.0, live=True))
    again = _reserve(store, _key(1), duration=300.0, take_span=_clock(300.0, live=True))
    assert again.created is True


def test_the_length_limit_is_per_person_and_per_take(store: VideoSegmentStore) -> None:
    clock = _clock(0.0)
    _reserve(store, _key(0), duration=900.0, take_span=clock)
    for other in (_key(0, take=1), _key(0, pid="p_guesttwo"), _key(0, session="rec_sess_other")):
        assert _reserve(store, other, duration=900.0, take_span=clock).created is True


def _fill_the_room(store: VideoSegmentStore, take_span: caps.TakeSpan) -> None:
    """Ten people, the most a room records, each with all one person may add to an hour."""
    for person in range(10):
        for index in range(5):
            _reserve(
                store, _key(index, pid=f"p_guest{person}"), duration=900.0, take_span=take_span
            )


@pytest.mark.parametrize(("live", "limit"), [(False, "session"), (True, "live_take")])
def test_everyone_together_adds_to_at_most_what_a_full_room_could(
    store: VideoSegmentStore, live: bool, limit: str
) -> None:
    clock = _clock(3600.0, live=live)
    _fill_the_room(store, clock)
    with pytest.raises(caps.VideoQuotaExceededError) as caught:
        _reserve(store, _key(pid="p_guestmore"), duration=0.5, take_span=clock)
    assert (caught.value.code, caught.value.limit) == (_QUOTA_CODE[limit], limit)
    assert store.get(_key(pid="p_guestmore")) is None
    held = _key(4, pid="p_guest9")
    assert _reserve(store, held, duration=900.0, take_span=clock).created is False
    for other in (_key(pid="p_guestmore", take=1), _key(pid="p_guestmore", session="rec_other")):
        assert _reserve(store, other, duration=900.0, take_span=clock).created is True


def test_the_hosts_own_video_takes_none_of_the_rooms_length(store: VideoSegmentStore) -> None:
    clock = _clock(3600.0)
    for index in range(6):
        _reserve(store, _key(index, pid="p_host"), duration=900.0, take_span=None)
    _fill_the_room(store, clock)


def test_an_open_segment_cannot_grow_past_the_rooms_length(store: VideoSegmentStore) -> None:
    clock = _clock(3600.0)
    _fill_the_room(store, _clock(3600.0))
    _reserve(store, _key(pid="p_guestlate"), duration=1.0, take_span=_clock(7200.0))
    with pytest.raises(caps.VideoQuotaExceededError):
        _reserve(store, _key(pid="p_guestlate"), duration=1.0, take_span=clock)


def test_an_open_segment_is_charged_only_its_own_length_again(store: VideoSegmentStore) -> None:
    clock = _clock(0.0)
    _reserve(store, _key(0), duration=600.0, take_span=clock)
    _reserve(store, _key(1), duration=300.0, take_span=clock)
    assert _reserve(store, _key(1), duration=300.0, take_span=clock).created is False
    assert _reserve(store, _key(1), duration=300.0, take_span=clock, seed="b").created is True
    for seed in ("b", "c"):
        with pytest.raises(caps.VideoQuotaExceededError):
            _reserve(store, _key(1), duration=301.0, take_span=clock, seed=seed)
    held = store.get(_key(1))
    assert (held.sha256, held.duration_sec) == (_sha("b"), 300.0)


def _put_in(store: VideoSegmentStore, state: str) -> None:
    """Make segment 0, of 900 s, end up as *state* says."""
    key, sha = _key(0), _sha("a")
    _reserve(store, key, duration=900.0, now_ns=1)
    if state == "expired":
        assert store.expire_open(now_ns=10**18)
    elif state in {"refused", "discarded"}:
        assert store.transition(key, sha, VideoSegmentState.OPEN, VideoSegmentState(state)).applied
    elif state == "failed":
        _walk(store, key, sha, VideoSegmentState.UPLOADED)
        assert store.transition(
            key, sha, VideoSegmentState.UPLOADED, VideoSegmentState.FAILED
        ).applied
    elif state == "land_failed":
        _walk(store, key, sha, VideoSegmentState.STAGED)
        assert store.transition(
            key, sha, VideoSegmentState.STAGED, VideoSegmentState.LAND_FAILED
        ).applied
    elif state == "deleted_by_host":
        _walk(store, key, sha, VideoSegmentState.LANDED)
        assert store.delete_held(key, sha, VideoSegmentState.LANDED, remove=lambda: None).applied
    elif state != "open":
        _walk(store, key, sha, VideoSegmentState(state))


@pytest.mark.parametrize(
    "state", ["open", "completing", "uploaded", "staged", "land_failed", "landed"]
)
def test_video_held_or_on_its_way_counts_toward_the_length(
    store: VideoSegmentStore, state: str
) -> None:
    _put_in(store, state)
    with pytest.raises(caps.VideoQuotaExceededError):
        _reserve(store, _key(1), duration=1.0, take_span=_clock(0.0))


@pytest.mark.parametrize("state", ["refused", "discarded", "failed", "expired", "deleted_by_host"])
def test_video_given_up_does_not_count_toward_the_length(
    store: VideoSegmentStore, state: str
) -> None:
    _put_in(store, state)
    assert _reserve(store, _key(1), duration=900.0, take_span=_clock(0.0)).created is True


def test_a_failed_landing_stays_work(store: VideoSegmentStore) -> None:
    _put_in(store, "land_failed")
    assert [row.key for row in store.non_terminal_rows()] == [_key()]


def test_no_byte_total_is_set_for_a_person_or_a_session(store: VideoSegmentStore) -> None:
    for person in range(5):
        for index in range(17):
            key = _key(index, pid=f"p_guest{person}")
            _reserve(store, key, declared=4 * GIB, duration=900.0)
    assert len(store.rows_for_session(SESSION)) == 85


def test_the_hosts_own_file_is_held_to_no_take_length(store: VideoSegmentStore) -> None:
    for index in range(3):
        key = _key(index, pid="p_host")
        made = _reserve(store, key, declared=4 * GIB, duration=1.0, take_span=None)
        assert made.created is True


def test_the_file_ack_time_does_not_move_when_a_landing_is_tried_again(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.STAGED)
    acked = store.get(_key()).acked_ns
    assert acked is not None
    store.transition(_key(), sha, VideoSegmentState.STAGED, VideoSegmentState.LAND_FAILED)
    back = store.transition(
        _key(), sha, VideoSegmentState.LAND_FAILED, VideoSegmentState.STAGED, now_ns=acked + 10**9
    )
    assert back.applied and back.row.acked_ns == acked


def _race(
    make: Callable[[int], VideoSegmentStore], jobs: list[tuple[VideoSegmentKey, int]]
) -> list[bool]:
    outcomes: list[bool] = [False] * len(jobs)
    gate = threading.Barrier(len(jobs))

    def run(slot: int) -> None:
        opened = make(slot)
        key, declared = jobs[slot]
        gate.wait()
        try:
            _reserve(opened, key, declared=declared, duration=300.0, take_span=_clock(300.0))
            outcomes[slot] = True
        except CodedError as exc:
            assert exc.code == "video_session_full"

    threads = [threading.Thread(target=run, args=(slot,)) for slot in range(len(jobs))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def _race_on_fresh_stores(tmp_path: Path, jobs: list[tuple[VideoSegmentKey, int]]) -> list[bool]:
    db = tmp_path / "sync.db"
    VideoSegmentStore(db).close()
    opened: list[VideoSegmentStore] = []

    def make(_slot: int) -> VideoSegmentStore:
        fresh = VideoSegmentStore(db)
        opened.append(fresh)
        return fresh

    outcomes = _race(make, jobs)
    for fresh in opened:
        fresh.close()
    return outcomes


def test_threads_racing_one_person_never_pass_what_the_take_lasted(tmp_path: Path) -> None:
    outcomes = _race_on_fresh_stores(tmp_path, [(_key(index), 1024) for index in range(12)])
    assert outcomes.count(True) == 4
    check = VideoSegmentStore(tmp_path / "sync.db")
    assert sum(row.duration_sec for row in check.rows_for_participant(SESSION, PID)) == 1200.0
    check.close()


def test_threads_sharing_one_store_also_stay_inside_the_limit(store: VideoSegmentStore) -> None:
    jobs = [(_key(index), 1024) for index in range(12)]
    outcomes = _race(lambda _slot: store, jobs)
    assert outcomes.count(True) == 4


def test_a_database_from_before_this_table_gains_it_and_keeps_the_audio_rows(
    tmp_path: Path,
) -> None:
    db = tmp_path / "sync.db"
    old = RecordUploadStore(db)
    data = b"pcm"
    assert old.put_part(
        session_id=SESSION,
        take_index=0,
        participant_id=PID,
        segment_index=0,
        part_seq=0,
        digest=sha256_hex(data),
        byte_length=len(data),
    )
    old.close()
    raw = sqlite3.connect(db)
    raw.execute(
        "INSERT INTO record_upload_files (session_id, take_index, participant_id, segment_index, "
        "file_sha256, byte_length, acked_ns) VALUES (?, 0, ?, 0, ?, 3, 99)",
        (SESSION, PID, sha256_hex(data)),
    )
    raw.commit()

    def snapshot() -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
        parts = raw.execute("SELECT * FROM record_upload_parts ORDER BY 1, 2, 3, 4, 5").fetchall()
        files = raw.execute("SELECT * FROM record_upload_files ORDER BY 1, 2, 3, 4").fetchall()
        return parts, files

    tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "record_video_segments" not in tables
    before = snapshot()
    opened = VideoSegmentStore(db)
    _reserve(opened, _key())
    opened.close()
    tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "record_video_segments" in tables
    assert snapshot() == before
    reopened = VideoSegmentStore(db)
    assert len(reopened.rows_for_participant(SESSION, PID)) == 1
    reopened.close()
    raw.close()
    again = RecordUploadStore(db)
    assert again.part_sha256(
        session_id=SESSION, take_index=0, participant_id=PID, segment_index=0, part_seq=0
    ) == sha256_hex(data)
    again.close()


def _workspace(tmp_path: Path) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        return ProjectWorkspace.create(tmp_path / "ep", name="Video ledger guard")


def test_audio_status_and_pending_counts_ignore_video_rows(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    service = RecordUploadService(ws.project)
    data = b"keeper-pcm" * 10
    service.ingest_part(
        session_id=SESSION,
        take_index=0,
        participant_id=PID,
        segment_index=0,
        part_seq=0,
        data=data,
        digest=sha256_hex(data),
    )
    from podcast_mcp.models import record_artifacts_dir
    from podcast_mcp.services.record.upload_sweep import pending_record_upload_bytes

    uploads = record_artifacts_dir(ws.project.workspace_dir) / "uploads"
    status_before = service.status(session_id=SESSION)
    status_for_before = service.status(session_id=SESSION, participant_id=PID)
    pending_before = pending_record_upload_bytes(uploads)
    assert status_before["segments"]

    video = VideoSegmentStore(sync_db_path(ws.project), workspace_ref=project_ref(ws.project))
    for index in range(3):
        _reserve(video, _key(index), declared=4096)
    _walk(video, _key(0), _sha("a"), VideoSegmentState.LANDED)
    video.mark_take_discarded(SESSION, 9)

    assert service.status(session_id=SESSION) == status_before
    assert service.status(session_id=SESSION, participant_id=PID) == status_for_before
    assert pending_record_upload_bytes(uploads) == pending_before
    video.close()


def test_the_package_dropped_the_landing_function() -> None:
    assert hasattr(record_pkg, "stage_video_segment")
    assert not hasattr(record_pkg, "complete_and_land_video_multipart")


def test_the_segment_path_is_built_beside_the_object_key() -> None:
    sha = _sha("a")
    assert video_segment_relpath(SESSION, PID, 2, 7, sha) == (
        f"media/video_segments/{SESSION}/{PID}/take-2-seg-7-{sha[:16]}.mp4"
    )
    with pytest.raises(RecordUploadError):
        video_segment_relpath(SESSION, PID, 0, 0, "not-a-sha")
    assert hasattr(record_pkg, "video_segment_relpath")


def test_an_uppercase_sha_is_read_as_lowercase_by_every_call(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    upper = _sha("a").upper()
    set_id = store.set_upload_id(_key(), upper, "upload-1")
    assert set_id.applied and set_id.row.upload_id == "upload-1"
    deferred = store.defer(
        _key(),
        upper,
        VideoSegmentState.OPEN,
        reason=VideoSegmentReason.TAKE_OPEN,
        retry_after_ns=5,
    )
    assert deferred.applied and deferred.row.reason == "take_open"
    moved = store.transition(_key(), upper, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    assert moved.applied and moved.row.state == "completing"


def test_a_padded_session_id_reads_the_same_rows_everywhere(store: VideoSegmentStore) -> None:
    _reserve(store, _key(0, take=1))
    _reserve(store, _key(1, take=1))
    padded = f"  {SESSION} "
    assert store.rows_for_session(padded) == store.rows_for_session(SESSION)
    assert store.rows_for_participant(padded, f" {PID} ") == store.rows_for_participant(
        SESSION, PID
    )
    assert len(store.non_terminal_rows(padded)) == 2
    assert store.mark_take_discarded(padded, 1) == 2
    assert _state(store, _key(0, take=1)) is VideoSegmentState.DISCARDED


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.get(VideoSegmentKey(SESSION, 0, "bad id", 0)),
        lambda s: s.set_upload_id(_key(), None, "upload-1"),
        lambda s: s.set_upload_id(_key(), _sha("a"), None),
        lambda s: s.set_upload_id(_key(), _sha("a"), "   "),
        lambda s: s.transition(_key(), None, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING),
        lambda s: s.defer(
            _key(),
            "xyz",
            VideoSegmentState.OPEN,
            reason=VideoSegmentReason.TAKE_OPEN,
            retry_after_ns=1,
        ),
        lambda s: s.rows_for_participant("bad id", PID),
        lambda s: s.non_terminal_rows("bad id"),
        lambda s: s.mark_take_discarded(SESSION, -1),
        lambda s: s.mark_take_discarded(None, 0),
    ],
    ids=range(10),
)
def test_bad_input_raises_a_coded_error_and_never_an_attribute_error(
    store: VideoSegmentStore, call: Callable[[VideoSegmentStore], object]
) -> None:
    _reserve(store, _key())
    before = store.get(_key())
    with pytest.raises(RecordUploadError):
        call(store)
    assert store.get(_key()) == before


def test_a_missing_sha_or_rung_and_a_huge_start_are_refused_by_reserve(
    store: VideoSegmentStore,
) -> None:
    sha = _sha("a")
    object_key = video_segment_object_key(SESSION, PID, 0, 0, sha)
    good = {
        "declared_bytes": 10,
        "object_key": object_key,
        "start_session_sec": 0.0,
        "duration_sec": 1.0,
        "rung_id": "1080p",
        "take_span": None,
    }
    for override in ({"sha256": None}, {"rung_id": None}, {"start_session_sec": 10**400}):
        arguments = {"sha256": sha, **good, **override}
        with pytest.raises(RecordUploadError):
            store.reserve(_key(), **arguments)
    assert store.rows_for_participant(SESSION, PID) == []


@pytest.mark.parametrize(
    ("overrides", "target"),
    [
        ({"reason": "/home/x"}, VideoSegmentState.REFUSED),
        ({"reason": 5}, VideoSegmentState.REFUSED),
        ({"relpath": "../../etc/x"}, VideoSegmentState.STAGED),
        ({"relpath": ""}, VideoSegmentState.STAGED),
    ],
    ids=["reason-path", "reason-int", "relpath-escape", "relpath-blank"],
)
def test_free_text_the_ledger_would_store_is_refused(
    store: VideoSegmentStore, overrides: dict[str, object], target: VideoSegmentState
) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.UPLOADED)
    source = VideoSegmentState.UPLOADED
    before = store.get(_key())
    with pytest.raises(RecordUploadError):
        store.transition(_key(), _sha("a"), source, target, **overrides)
    assert store.get(_key()) == before


def test_a_wait_reason_must_be_a_known_reason(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    before = store.get(_key())
    with pytest.raises(RecordUploadError):
        store.defer(_key(), _sha("a"), VideoSegmentState.OPEN, reason="/home/x", retry_after_ns=1)
    assert store.get(_key()) == before


def test_a_path_that_belongs_to_another_slot_is_refused(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.UPLOADED)
    with pytest.raises(RecordUploadError):
        store.transition(
            _key(),
            _sha("a"),
            VideoSegmentState.UPLOADED,
            VideoSegmentState.STAGED,
            relpath=_relpath(_key(1)),
        )
    assert _state(store, _key()) is VideoSegmentState.UPLOADED


def test_landing_without_a_media_id_changes_nothing(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.STAGED)
    before = store.get(_key())
    for blank in (None, "", "  "):
        result = store.transition(
            _key(), _sha("a"), VideoSegmentState.STAGED, VideoSegmentState.LANDED, media_id=blank
        )
        assert result.applied is False
        assert store.get(_key()) == before


_BEFORE_THIS_ROUND = """
CREATE TABLE record_video_segments (
  session_id TEXT NOT NULL,
  take_index INTEGER NOT NULL,
  participant_id TEXT NOT NULL,
  segment_index INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  declared_bytes INTEGER NOT NULL,
  object_key TEXT NOT NULL,
  upload_id TEXT,
  start_session_sec REAL NOT NULL,
  duration_sec REAL NOT NULL,
  rung_id TEXT NOT NULL,
  state TEXT NOT NULL,
  reason TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry_after_ns INTEGER NOT NULL DEFAULT 0,
  probe_json TEXT,
  relpath TEXT,
  media_id TEXT,
  created_ns INTEGER NOT NULL,
  updated_ns INTEGER NOT NULL,
  acked_ns INTEGER,
  landed_ns INTEGER,
  PRIMARY KEY (session_id, take_index, participant_id, segment_index)
);
"""


def test_a_table_from_before_the_new_columns_gains_them_on_open(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    raw = sqlite3.connect(db)
    raw.executescript(_BEFORE_THIS_ROUND)
    sha = _sha("a")
    raw.execute(
        "INSERT INTO record_video_segments (session_id, take_index, participant_id, "
        "segment_index, sha256, declared_bytes, object_key, upload_id, start_session_sec, "
        "duration_sec, rung_id, state, created_ns, updated_ns) "
        "VALUES (?, 0, ?, 0, ?, 99, ?, 'up-old', 1.0, 2.0, '1080p', 'open', 5, 77)",
        (SESSION, PID, sha, video_segment_object_key(SESSION, PID, 0, 0, sha)),
    )
    raw.commit()
    raw.close()
    opened = VideoSegmentStore(db)
    row = opened.get(_key())
    assert row is not None
    assert (row.upload_id, row.updated_ns, row.resumed_ns) == ("up-old", 77, 77)
    assert (row.purge_owed, row.land_attempts) == (False, 0)
    again = _reserve(opened, _key(), declared=99)
    assert again.created is False
    opened.close()
    reopened = VideoSegmentStore(db)
    assert reopened.get(_key()) is not None
    reopened.close()


def _indexes(db: Path) -> set[str]:
    with sqlite3.connect(db) as raw:
        rows = raw.execute("PRAGMA index_list(record_video_segments)").fetchall()
    return {str(row[1]) for row in rows}


def test_an_old_table_gains_the_state_and_purge_indexes(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    raw = sqlite3.connect(db)
    raw.executescript(_BEFORE_THIS_ROUND)
    raw.commit()
    raw.close()
    VideoSegmentStore(db).close()
    assert {"record_video_segments_state", "record_video_segments_purge"} <= _indexes(db)
    VideoSegmentStore(db).close()


@pytest.mark.parametrize("source", [VideoSegmentState.STAGED, VideoSegmentState.LAND_FAILED])
def test_a_missing_file_clears_the_ack_and_lets_the_slot_presign_again(
    store: VideoSegmentStore, source: VideoSegmentState
) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.STAGED)
    if source is VideoSegmentState.LAND_FAILED:
        store.transition(
            _key(),
            sha,
            VideoSegmentState.STAGED,
            VideoSegmentState.LAND_FAILED,
            reason=VideoSegmentReason.PROJECT_REFUSED,
        )
    gone = store.transition(
        _key(), sha, source, VideoSegmentState.FAILED, reason=VideoSegmentReason.FILE_MISSING
    )
    assert gone.applied is True
    row = gone.row
    assert row is not None
    assert (row.relpath, row.acked_ns, row.probe_json) == (None, None, None)
    assert row.reason == "file_missing" and row.file_ack is False and row.attempts == 1
    again = _reserve(store, _key())
    assert again.created is True and again.row.state == "open"


def test_the_two_new_reasons_are_accepted(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.UPLOADED)
    for reason in (VideoSegmentReason.PROBE_UNREADABLE, VideoSegmentReason.FILE_MISSING):
        deferred = store.defer(
            _key(), sha, VideoSegmentState.UPLOADED, reason=reason, retry_after_ns=9
        )
        assert deferred.applied and deferred.row.reason == reason.value


def test_expire_open_with_a_key_expires_only_that_row_after_the_age_test(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0), now_ns=1)
    _reserve(store, _key(1), now_ns=1)
    day = 86400 * 10**9
    _reserve(store, _key(1), now_ns=10 * day)
    expired = store.expire_open(now_ns=4 * day, max_age_s=3 * 86400, key=_key(1))
    assert expired == []
    expired = store.expire_open(now_ns=40 * day, max_age_s=3 * 86400, key=_key(0))
    assert [row.segment_index for row in expired] == [0]
    other = store.get(_key(1))
    assert other is not None and other.state == "open"
    mine = store.get(_key(0))
    assert mine is not None and mine.state == "expired" and mine.purge_owed is True


def test_a_new_table_has_the_columns_for_the_clock_the_purge_and_the_landing_tries(
    store: VideoSegmentStore,
) -> None:
    row = _reserve(store, _key(), now_ns=123).row
    assert row.resumed_ns == 123
    assert row.purge_owed is False
    assert row.land_attempts == 0


def test_the_same_sha_with_a_new_size_is_a_replacement_charged_to_the_quota(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(), declared=1, duration=900.0)
    store.set_upload_id(_key(), _sha("a"), "upload-1")
    bigger = _reserve(store, _key(), declared=4 * GIB, duration=900.0, aborted="upload-1")
    assert bigger.created is True
    assert bigger.row.declared_bytes == 4 * GIB
    assert bigger.row.upload_id is None
    assert bigger.replaced is not None
    assert bigger.replaced.declared_bytes == 1 and bigger.replaced.upload_id == "upload-1"
    assert store.get(_key()) == bigger.row


def test_a_new_length_that_does_not_fit_leaves_the_row_alone(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(1), duration=800.0, take_span=_clock(0.0))
    _reserve(store, _key(), declared=1, take_span=_clock(0.0))
    store.set_upload_id(_key(), _sha("a"), "upload-1")
    before = store.get(_key())
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=GIB, duration=101.0, take_span=_clock(0.0))
    assert caught.value.code == "video_session_full"
    assert store.get(_key()) == before


@pytest.mark.parametrize("closed", ["failed", "expired"])
def test_reopening_a_closed_row_with_a_new_length_is_checked_again(
    store: VideoSegmentStore, closed: str
) -> None:
    _reserve(store, _key(1), duration=800.0, take_span=_clock(0.0))
    _reserve(store, _key(), declared=1, now_ns=1_000, take_span=_clock(0.0))
    with sqlite3.connect(store.db_path) as raw:
        raw.execute("UPDATE record_video_segments SET state = ? WHERE segment_index = 0", (closed,))
    before = store.get(_key())
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=GIB, duration=101.0, take_span=_clock(0.0))
    assert caught.value.code == "video_session_full"
    assert store.get(_key()) == before
    reopened = _reserve(store, _key(), declared=1)
    assert reopened.created is True and reopened.row.state == "open"
    assert reopened.replaced is not None and reopened.replaced.state == closed


@pytest.mark.parametrize("last", _PATH, ids=lambda s: s.value)
def test_a_new_size_is_refused_once_the_upload_is_past_open(
    store: VideoSegmentStore, last: VideoSegmentState
) -> None:
    _reserve(store, _key(), declared=10)
    _walk(store, _key(), _sha("a"), last)
    before = store.get(_key())
    with pytest.raises(CodedError) as caught:
        _reserve(store, _key(), declared=11)
    assert caught.value.code == "video_segment_conflict"
    assert store.get(_key()) == before


def test_a_resume_stores_the_new_timing_and_rung_and_keeps_the_upload_id(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(), start=1.0, duration=2.0, rung="1080p", now_ns=1_000)
    store.set_upload_id(_key(), _sha("a"), "upload-1")
    resumed = _reserve(store, _key(), start=9.0, duration=4.0, rung="720p", now_ns=5_000)
    assert resumed.created is False and resumed.replaced is None
    row = store.get(_key())
    assert resumed.row == row
    assert (row.start_session_sec, row.duration_sec, row.rung_id) == (9.0, 4.0, "720p")
    assert row.upload_id == "upload-1"
    assert row.resumed_ns == 5_000 and row.created_ns == 1_000


def test_a_resume_past_open_changes_nothing(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    _walk(store, _key(), _sha("a"), VideoSegmentState.UPLOADED)
    before = store.get(_key())
    again = _reserve(store, _key(), start=9.0, duration=4.0, rung="720p", now_ns=10**15)
    assert again.created is False
    assert again.row == before and store.get(_key()) == before


def test_a_reopened_row_starts_with_clean_counters(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    sha = _sha("a")
    _walk(store, _key(), sha, VideoSegmentState.UPLOADED)
    store.transition(_key(), sha, VideoSegmentState.UPLOADED, VideoSegmentState.FAILED)
    reopened = _reserve(store, _key(), now_ns=9_000)
    assert reopened.row.upload_id is None
    assert (reopened.row.land_attempts, reopened.row.attempts) == (0, 1)
    assert reopened.row.resumed_ns == 9_000
    assert reopened.row.purge_owed is False


def test_deferring_an_open_row_does_not_keep_it_from_expiring(store: VideoSegmentStore) -> None:
    window = caps.VIDEO_OPEN_EXPIRY_S * 10**9
    half_hour = 30 * 60 * 10**9
    _reserve(store, _key(), now_ns=1_000)
    tick = 1_000
    while tick < 1_000 + window + half_hour:
        tick += half_hour
        deferred = store.defer(
            _key(),
            _sha("a"),
            VideoSegmentState.OPEN,
            reason=VideoSegmentReason.TAKE_OPEN,
            retry_after_ns=tick,
            now_ns=tick,
        )
        assert deferred.applied
    expired = store.expire_open(now_ns=tick)
    assert [row.key for row in expired] == [_key()]


def test_going_back_from_completing_does_not_restart_the_expiry_clock(
    store: VideoSegmentStore,
) -> None:
    window = caps.VIDEO_OPEN_EXPIRY_S * 10**9
    _reserve(store, _key(), now_ns=1_000)
    sha = _sha("a")
    store.transition(
        _key(), sha, VideoSegmentState.OPEN, VideoSegmentState.COMPLETING, now_ns=window
    )
    store.transition(
        _key(), sha, VideoSegmentState.COMPLETING, VideoSegmentState.OPEN, now_ns=window + 5
    )
    assert [row.key for row in store.expire_open(now_ns=1_000 + window + 1)] == [_key()]


def test_expire_open_leaves_an_old_uploaded_row_alone(store: VideoSegmentStore) -> None:
    _reserve(store, _key(), now_ns=1_000)
    _walk(store, _key(), _sha("a"), VideoSegmentState.UPLOADED)
    assert store.expire_open(now_ns=10**18) == []
    assert _state(store, _key()) is VideoSegmentState.UPLOADED


def _take_with_three_rows(store: VideoSegmentStore) -> None:
    _reserve(store, _key(0, take=1))
    _walk(store, _key(0, take=1), _sha("a"), VideoSegmentState.STAGED)
    _reserve(store, _key(1, take=1))
    store.set_upload_id(_key(1, take=1), _sha("a"), "upload-1")
    _reserve(store, _key(2, take=1))
    _walk(store, _key(2, take=1), _sha("a"), VideoSegmentState.LANDED)


def test_discarding_a_take_marks_a_purge_owed_for_every_row_but_the_landed_one(
    store: VideoSegmentStore,
) -> None:
    _take_with_three_rows(store)
    assert store.mark_take_discarded(SESSION, 1) == 3
    staged = store.get(_key(0, take=1))
    opened = store.get(_key(1, take=1))
    landed = store.get(_key(2, take=1))
    assert staged.purge_owed and staged.relpath == _relpath(_key(0, take=1))
    assert opened.purge_owed and opened.upload_id == "upload-1"
    assert landed.state is VideoSegmentState.DISCARDED and not landed.purge_owed
    assert {row.key for row in store.rows_owing_purge()} == {_key(0, take=1), _key(1, take=1)}
    assert {row.key for row in store.rows_owing_purge(SESSION)} == {
        _key(0, take=1),
        _key(1, take=1),
    }
    assert store.rows_owing_purge("rec_sess_other") == []


def test_a_purge_owed_survives_closing_and_reopening_the_store(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    first = VideoSegmentStore(db)
    _take_with_three_rows(first)
    first.mark_take_discarded(SESSION, 1)
    first.close()
    second = VideoSegmentStore(db)
    assert len(second.rows_owing_purge()) == 2
    second.close()


def test_marking_a_purge_done_clears_one_row_once(store: VideoSegmentStore) -> None:
    _take_with_three_rows(store)
    store.mark_take_discarded(SESSION, 1)
    done = store.mark_purged(_key(0, take=1), _sha("a").upper(), VideoSegmentState.DISCARDED)
    assert done.applied and done.row.purge_owed is False
    assert done.row.relpath == _relpath(_key(0, take=1))
    again = store.mark_purged(_key(0, take=1), _sha("a"), VideoSegmentState.DISCARDED)
    assert again.applied is False
    assert [row.key for row in store.rows_owing_purge()] == [_key(1, take=1)]
    wrong_state = store.mark_purged(_key(1, take=1), _sha("a"), VideoSegmentState.EXPIRED)
    assert wrong_state.applied is False and wrong_state.row.purge_owed
    wrong_sha = store.mark_purged(_key(1, take=1), _sha("b"), VideoSegmentState.DISCARDED)
    assert wrong_sha.applied is False
    assert store.mark_purged(_key(9), _sha("a"), VideoSegmentState.DISCARDED).row is None


def test_refused_and_expired_rows_owe_a_purge(store: VideoSegmentStore) -> None:
    _reserve(store, _key(0))
    store.transition(
        _key(0),
        _sha("a"),
        VideoSegmentState.OPEN,
        VideoSegmentState.REFUSED,
        reason=VideoSegmentReason.CONSENT_WITHDRAWN,
    )
    _reserve(store, _key(1))
    store.transition(_key(1), _sha("a"), VideoSegmentState.OPEN, VideoSegmentState.DISCARDED)
    _reserve(store, _key(2), now_ns=1_000)
    store.expire_open(now_ns=10**18)
    owing = {row.key: row.state for row in store.rows_owing_purge()}
    assert owing == {
        _key(0): VideoSegmentState.REFUSED,
        _key(1): VideoSegmentState.DISCARDED,
        _key(2): VideoSegmentState.EXPIRED,
    }


def test_a_failed_row_owes_nothing_and_a_landed_row_is_never_flagged(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(0))
    _walk(store, _key(0), _sha("a"), VideoSegmentState.UPLOADED)
    store.transition(_key(0), _sha("a"), VideoSegmentState.UPLOADED, VideoSegmentState.FAILED)
    _reserve(store, _key(1))
    _walk(store, _key(1), _sha("a"), VideoSegmentState.LANDED)
    assert store.rows_owing_purge() == []


def test_an_expired_row_is_not_reopened_until_its_purge_is_done(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key(), now_ns=1_000)
    store.expire_open(now_ns=10**18)
    before = store.get(_key())
    for seed in ("a", "b"):
        with pytest.raises(caps.VideoStoreUnavailableError) as refused:
            _reserve(store, _key(), seed=seed, now_ns=10**18 + 1)
        assert refused.value.code == "video_store_error"
    assert store.get(_key()) == before
    assert store.mark_purged(_key(), _sha("a"), VideoSegmentState.EXPIRED).applied
    _reserve(store, _key(), now_ns=10**18 + 2)
    assert store.get(_key()).state is VideoSegmentState.OPEN


def test_an_owed_purge_is_set_again_only_on_an_ended_row(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    assert store.owe_purge(_key(), _sha("a")) is False
    store.mark_take_discarded(SESSION, 0)
    assert store.mark_purged(_key(), _sha("a"), VideoSegmentState.DISCARDED).applied
    assert store.owe_purge(_key(), _sha("b")) is False
    assert store.owe_purge(_key(), _sha("a")) is True
    assert store.get(_key()).purge_owed is True


def test_a_move_that_names_another_upload_is_not_applied(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    store.set_upload_id(_key(), _sha("a"), "upload-1")
    moved = store.transition(
        _key(),
        _sha("a"),
        VideoSegmentState.OPEN,
        VideoSegmentState.COMPLETING,
        upload_id="upload-2",
    )
    assert moved.applied is False and moved.row.state == "open"


def _refuse(
    store: VideoSegmentStore,
    key: VideoSegmentKey,
    reason: VideoRefusal = VideoRefusal.STORE_UNREACHABLE,
    *,
    seed: str = "a",
    duration: float = 30.0,
    now_ns: int | None = None,
) -> None:
    store.note_refusal(key, sha256=_sha(seed), reason=reason, duration_sec=duration, now_ns=now_ns)


def _refusals(store: VideoSegmentStore) -> list[tuple[str, int, int, str, float, int]]:
    with sqlite3.connect(store.db_path) as conn:
        return conn.execute(
            "SELECT participant_id, take_index, segment_index, reason, duration_sec, refused_ns "
            "FROM record_video_refusals ORDER BY participant_id, take_index, segment_index"
        ).fetchall()


def test_the_same_refusal_again_is_read_and_not_written(store: VideoSegmentStore) -> None:
    _refuse(store, _key(), now_ns=5)
    written = store._conn.total_changes
    for attempt in range(1_000):
        _refuse(store, _key(), now_ns=10 + attempt)
    assert store._conn.total_changes == written
    assert _refusals(store) == [(PID, 0, 0, "store_unreachable", 30.0, 5)]


def test_a_refusal_keeps_its_first_time_until_the_answer_or_the_bytes_change(
    store: VideoSegmentStore,
) -> None:
    _refuse(store, _key(), now_ns=5)
    _refuse(store, _key(), duration=12.0, now_ns=6)
    assert _refusals(store) == [(PID, 0, 0, "store_unreachable", 12.0, 5)]
    _refuse(store, _key(), VideoRefusal.SESSION_FULL, now_ns=7)
    assert _refusals(store) == [(PID, 0, 0, "session_full", 30.0, 7)]
    _refuse(store, _key(), VideoRefusal.SESSION_FULL, seed="b", now_ns=8)
    assert _refusals(store)[0][5] == 8


def test_a_stored_refusal_with_a_removed_reason_is_dropped_on_open(tmp_path: Path) -> None:
    db = tmp_path / "sync.db"
    old = VideoSegmentStore(db)
    _refuse(old, _key(0))
    _refuse(old, _key(1))
    old.close()
    with sqlite3.connect(db) as raw:
        raw.execute(
            "UPDATE record_video_refusals SET reason = 'pending_full' WHERE segment_index = 0"
        )
    opened = VideoSegmentStore(db)
    totals = opened.session_totals(SESSION, ended=True)
    assert [(item.reason, item.duration_sec) for item in totals.refusals] == [
        (VideoRefusal.STORE_UNREACHABLE, 30.0)
    ]
    assert [row[2] for row in _refusals(opened)] == [1]
    _refuse(opened, _key(0))
    assert [row[2] for row in _refusals(opened)] == [0, 1]
    opened.close()


def test_clearing_a_refusal_frees_only_that_slot(store: VideoSegmentStore) -> None:
    _refuse(store, _key(0))
    _refuse(store, _key(1))
    store.clear_refusal(_key(0))
    store.clear_refusal(_key(5))
    assert [row[2] for row in _refusals(store)] == [1]


def test_refusals_stop_at_the_row_caps_and_existing_slots_still_update(
    store: VideoSegmentStore,
) -> None:
    for segment in range(caps.VIDEO_PARTICIPANT_MAX_ROWS + 1):
        _refuse(store, _key(segment))
    assert len(_refusals(store)) == 512
    _refuse(store, _key(0), VideoRefusal.TOO_LARGE)
    assert _refusals(store)[0][3] == "too_large"
    for person in range(1, 9):
        for segment in range(caps.VIDEO_PARTICIPANT_MAX_ROWS):
            _refuse(store, _key(segment, pid=f"p_other{person}"))
    assert len(_refusals(store)) == caps.VIDEO_SESSION_MAX_ROWS
    assert _reserve(store, _key(0, pid="p_last")).created is True


def test_discarding_a_take_deletes_its_refusals(store: VideoSegmentStore) -> None:
    _refuse(store, _key(0, take=0))
    _refuse(store, _key(0, take=1))
    store.mark_take_discarded(SESSION, 0)
    assert [row[1] for row in _refusals(store)] == [1]


def test_an_older_database_gains_the_refusal_table(tmp_path: Path) -> None:
    first = VideoSegmentStore(tmp_path / "sync.db")
    first._conn.execute("DROP TABLE record_video_refusals")
    first._conn.commit()
    first.close()
    reopened = VideoSegmentStore(tmp_path / "sync.db")
    _refuse(reopened, _key())
    assert len(_refusals(reopened)) == 1
    reopened.close()


def _counted(store: VideoSegmentStore, **kwargs: int) -> tuple[list[tuple], list[tuple]]:
    totals = store.session_totals(SESSION, **kwargs)
    return (
        [(t.state.value, t.duration_sec) for t in totals.segments],
        [(t.reason.value, t.duration_sec) for t in totals.refusals],
    )


@pytest.mark.parametrize("state", list(VideoSegmentState))
def test_the_latest_answer_wins_for_the_same_bytes_and_other_bytes_count_too(
    store: VideoSegmentStore, state: VideoSegmentState
) -> None:
    _reserve(store, _key())
    store._conn.execute("UPDATE record_video_segments SET state = ?", (state.value,))
    store._conn.commit()
    replaceable = state.value in {"open", "failed", "expired"}
    _refuse(store, _key(), VideoRefusal.TOO_LARGE)
    assert _counted(store) == (
        ([], [("too_large", 30.0)]) if replaceable else ([(state.value, 30.0)], [])
    )
    store.clear_refusal(_key())
    _refuse(store, _key(), VideoRefusal.TOO_LARGE, seed="b")
    assert _counted(store) == (
        ([], [("too_large", 30.0)])
        if replaceable
        else ([(state.value, 30.0)], [("too_large", 30.0)])
    )


def test_an_unreachable_bucket_counts_only_after_a_minute(store: VideoSegmentStore) -> None:
    _reserve(store, _key())
    now = 10**18
    _refuse(store, _key(), now_ns=now)
    assert _counted(store, now_ns=now + 59 * 10**9) == ([("open", 30.0)], [])
    assert _counted(store, now_ns=now + 61 * 10**9) == ([], [("store_unreachable", 30.0)])


def test_an_unreachable_bucket_counts_at_once_when_the_session_has_ended(
    store: VideoSegmentStore,
) -> None:
    _reserve(store, _key())
    now = 10**18
    _refuse(store, _key(), now_ns=now)
    assert _counted(store, now_ns=now + 10**9) == ([("open", 30.0)], [])
    assert _counted(store, ended=True, now_ns=now + 10**9) == (
        [],
        [("store_unreachable", 30.0)],
    )


def _reserve_open(
    store: VideoSegmentStore,
    key: VideoSegmentKey,
    *,
    declared: int = 16 * 1024**2,
    start: float = 0.0,
    duration: float = 30.0,
    rung: str = "1080p",
    peer: bool = False,
    now_ns: int | None = None,
    aborted: str | None = None,
    take_span: caps.TakeSpan | None = _LONG_TAKE,
) -> object:
    return store.reserve(
        key,
        sha256=None,
        declared_bytes=declared,
        object_key=video_segment_object_key(
            key.session_id, key.participant_id, key.take_index, key.segment_index, None, peer=peer
        ),
        start_session_sec=start,
        duration_sec=duration,
        rung_id=rung,
        now_ns=now_ns,
        aborted_upload_id=aborted,
        take_span=take_span,
    )


def test_open_reserve_grows_in_place_and_enforces_quotas(store: VideoSegmentStore) -> None:
    key = _key(0)
    first = _reserve_open(store, key, declared=16 * 1024**2, duration=10.0, now_ns=1_000)
    assert first.created is True
    assert first.row.sha256 == ""
    assert first.row.object_key.endswith("/0-open.mp4")
    attached = store.set_upload_id(key, "", "up-open")
    assert attached.applied and attached.row.upload_id == "up-open"

    grown = _reserve_open(store, key, declared=32 * 1024**2, duration=20.0, now_ns=2_000)
    assert grown.created is False
    assert grown.row.upload_id == "up-open"
    assert grown.row.sha256 == ""
    assert (grown.row.declared_bytes, grown.row.duration_sec) == (32 * 1024**2, 20.0)
    assert (grown.row.created_ns, grown.row.resumed_ns) == (1_000, 2_000)

    with pytest.raises(caps.VideoSegmentTooLargeError):
        _reserve_open(store, key, declared=400 * 1024**2, duration=20.0, now_ns=3_000)
    _reserve_open(store, _key(1), declared=16 * 1024**2, duration=890.0, now_ns=2_500)
    with pytest.raises(caps.VideoQuotaExceededError):
        _reserve_open(
            store,
            key,
            declared=32 * 1024**2,
            duration=25.0,
            take_span=caps.TakeSpan(0.0, live=False),
            now_ns=3_000,
        )
    assert store.get(key).declared_bytes == 32 * 1024**2


@pytest.mark.parametrize(
    "change",
    [
        {"declared": 8 * 1024**2},
        {"duration": 5.0},
        {"start": 1.0},
        {"rung": "720p30"},
        {"peer": True},
    ],
    ids=["shrank_bytes", "shrank_duration", "start_changed", "rung_changed", "store_switched"],
)
def test_open_reserve_shrink_or_metadata_change_aborts_and_rereserves(
    store: VideoSegmentStore, change: dict[str, object]
) -> None:
    key = _key(0)
    _reserve_open(store, key, declared=32 * 1024**2, start=0.0, duration=20.0, rung="1080p")
    store.set_upload_id(key, "", "up-open")
    params = {"declared": 32 * 1024**2, "start": 0.0, "duration": 20.0, "rung": "1080p", **change}
    with pytest.raises(caps.VideoUploadNotAbortedError) as exc:
        _reserve_open(store, key, **params)
    assert exc.value.row.upload_id == "up-open"
    replaced = _reserve_open(store, key, aborted="up-open", **params)
    assert replaced.created is True
    assert replaced.row.upload_id is None
    assert replaced.replaced is not None and replaced.replaced.upload_id == "up-open"


@pytest.mark.parametrize(
    ("final_bytes", "final_dur"),
    [(36 * 1024**2, 24.0), (24 * 1024**2, 15.0)],
    ids=["grew_on_seal", "cut_late_end_shrink"],
)
def test_sealing_open_row_transitions_in_place_and_keeps_upload_id(
    store: VideoSegmentStore, final_bytes: int, final_dur: float
) -> None:
    key = _key(0)
    opened = _reserve_open(store, key, declared=32 * 1024**2, duration=20.0, now_ns=1_000)
    store.set_upload_id(key, "", "up-open")
    digest = _sha("sealed")
    sealed = store.reserve(
        key,
        sha256=digest,
        declared_bytes=final_bytes,
        object_key=opened.row.object_key,
        start_session_sec=0.0,
        duration_sec=final_dur,
        rung_id="1080p",
        take_span=_LONG_TAKE,
        now_ns=2_000,
    )
    assert sealed.created is False
    assert sealed.row.sha256 == digest
    assert sealed.row.object_key == opened.row.object_key
    assert sealed.row.upload_id == "up-open"
    assert (sealed.row.declared_bytes, sealed.row.duration_sec) == (final_bytes, final_dur)


def test_sealing_open_row_with_switched_store_or_changed_rung_aborts_first(
    store: VideoSegmentStore,
) -> None:
    key = _key(0)
    _reserve_open(store, key, declared=32 * 1024**2, duration=20.0, rung="1080p", peer=False)
    store.set_upload_id(key, "", "up-open")
    digest = _sha("sealed-peer")
    peer_key = video_segment_object_key(SESSION, PID, 0, 0, digest, peer=True)
    with pytest.raises(caps.VideoUploadNotAbortedError) as exc:
        store.reserve(
            key,
            sha256=digest,
            declared_bytes=32 * 1024**2,
            object_key=peer_key,
            start_session_sec=0.0,
            duration_sec=20.0,
            rung_id="1080p",
            take_span=_LONG_TAKE,
        )
    assert exc.value.row.upload_id == "up-open"
    reopened = store.reserve(
        key,
        sha256=digest,
        declared_bytes=32 * 1024**2,
        object_key=peer_key,
        start_session_sec=0.0,
        duration_sec=20.0,
        rung_id="1080p",
        take_span=_LONG_TAKE,
        aborted_upload_id="up-open",
    )
    assert reopened.created is True
    assert reopened.row.upload_id is None
    assert reopened.row.object_key == peer_key


@pytest.mark.parametrize(
    "state",
    [
        VideoSegmentState.OPEN,
        VideoSegmentState.COMPLETING,
        VideoSegmentState.UPLOADED,
        VideoSegmentState.STAGED,
        VideoSegmentState.LANDED,
    ],
    ids=lambda s: s.value,
)
def test_open_presign_cannot_downgrade_a_sealed_row(
    store: VideoSegmentStore, state: VideoSegmentState
) -> None:
    key = _key(0)
    _reserve(store, key, seed="a")
    if state is not VideoSegmentState.OPEN:
        _walk(store, key, _sha("a"), state)
    with pytest.raises(caps.VideoSegmentConflictError):
        _reserve_open(store, key)


def test_unsealed_row_rejects_completing_transition_but_allows_refusal_and_expiry(
    store: VideoSegmentStore,
) -> None:
    key = _key(0)
    _reserve_open(store, key, now_ns=1_000)
    with pytest.raises(RecordUploadError, match="invalid sha256"):
        store.transition(key, "", VideoSegmentState.OPEN, VideoSegmentState.COMPLETING)
    store.note_refusal(key, sha256="", reason=VideoRefusal.HOST_AWAY, duration_sec=10.0)
    expired = store.expire_open(now_ns=1_000 + caps.VIDEO_OPEN_EXPIRY_S * 10**9 + 1, key=key)
    assert [row.key for row in expired] == [key]
    purged = store.mark_purged(key, "", VideoSegmentState.EXPIRED)
    assert purged.applied and purged.row.purge_owed is False
    reopened = _reserve_open(store, key, now_ns=2_000)
    assert reopened.created is True and reopened.row.state is VideoSegmentState.OPEN
