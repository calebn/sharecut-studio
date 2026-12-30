"""Imported audio is an original like a recording: copied, freed, fetched back, never overwritten."""

from __future__ import annotations

import errno
import json
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.polling import wait_for
from tests.test_storage_release import _release, _sync
from tests.test_storage_restore import KEY_ID, SECRET, MemStore
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.waveform_media import MediaKind, ensure_project_waveforms
from podcast_mcp.ingest.consolidate import AlignmentResult, ConsolidateResult, SpeakerAlignment
from podcast_mcp.ingest.manifest import IngestManifest, SpeakerGroup
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.mcp.tools import storage as storage_tools
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.project.snapshot_objects import encode_snapshot, read_snapshot_document
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_playback import (
    share_daw_waveform_status,
    share_daw_waveform_tiles,
)
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.document_sync import submit_host_history_command
from podcast_mcp.services.document_sync.handlers.media_import import commit_media_import_batch
from podcast_mcp.services.media import (
    media_store,
    storage_release,
    storage_restore,
    storage_sync,
    write_upload_chunk,
)
from podcast_mcp.services.media.ingest import IngestService
from podcast_mcp.services.media.media_store import record_raw_path
from podcast_mcp.services.media.results import ReadyWaveformEntry, WaveformEntry
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import sync_project
from podcast_mcp.services.media.waveform import pcm_block, tile_bytes, waveform_status
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.write_failure import ProjectWriteFailedError

runner = CliRunner()
BATCH = "beefbeefbeef"


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def store() -> MemStore:
    return MemStore()


@pytest.fixture
def profiles(tmp_path: Path, store: MemStore, monkeypatch: pytest.MonkeyPatch) -> ByoProfileStore:
    made = ByoProfileStore(tmp_path / "profiles")
    made.add(
        ByoProfile("studio", "https://s3.example.test", "auto", "media"),
        ByoCredentials(KEY_ID, SECRET),
    )
    for module in (storage_sync, storage_restore, storage_release):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: made)
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)
    return made


def _hybrid(path: Path) -> None:
    made = load_project(path)
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    save_project(made, path)


@pytest.fixture
def episode(tmp_path: Path, profiles: ByoProfileStore) -> Path:
    path = Path(mcp_server.episode_create(str(tmp_path / "ws")))
    _hybrid(path)
    return path


def _wav(tmp_path: Path, sample_wav: Path, name: str, tail: bytes = b"") -> Path:
    """A playable file called ``name``; ``tail`` makes its bytes differ from the sample's."""
    folder = tmp_path / f"in{len(list(tmp_path.glob('in*')))}"
    folder.mkdir()
    out = folder / name
    out.write_bytes(sample_wav.read_bytes() + tail)
    return out


def _add(path: Path, track: str, audio: Path) -> str:
    EpisodeService(ProjectWorkspace.open(path)).add_track(track, str(audio))
    return _media(path, track)


def _media(path: Path, track: str) -> str:
    made = load_project(path)
    found = made.track_by_id(track)
    assert found is not None and found.media is not None
    return found.media.path


def _sources(path: Path) -> list[SourceRecording]:
    return load_project(path).sources


def _file(path: Path, rel: str) -> Path:
    return load_project(path).workspace_path() / rel


def _reserved(ws: ProjectWorkspace) -> set[str]:
    from podcast_mcp.services.media.media_store import reserved_raw_paths

    return reserved_raw_paths(ws.project)


def _batch(path: Path, audio: Path, track: str) -> str:
    ws = ProjectWorkspace.open(path)
    staged = write_upload_chunk(
        ws.project.workspace_path(),
        filename=audio.name,
        data=audio.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=BATCH,
        reserved=_reserved(ws),
    )
    commit_media_import_batch(
        ws,
        batch_id=BATCH,
        items=[{"stage_id": staged["stage_id"], "track_id": track}],
    )
    return _media(path, track)


def _set_media(path: Path, audio: Path, track: str) -> str:
    EpisodeService(ProjectWorkspace.open(path)).set_track_media(track, str(audio))
    return _media(path, track)


def _copy_and_free(path: Path, profiles: ByoProfileStore, store: MemStore) -> None:
    assert _sync(path, profiles, store).wire()["failed"] == 0
    assert _release(path, profiles, store).wire()["released"] >= 1


def _restore(path: Path) -> None:
    assert restore_local(str(path)).wire()["failed"] == 0


@pytest.mark.parametrize("how", ["add", "set", "batch"])
def test_an_import_registers_one_source_and_leaves_clips_alone(
    how: str, episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    audio = _wav(tmp_path, sample_wav, "host.wav")
    if how == "add":
        rel = _add(episode, "host", audio)
    elif how == "set":
        EpisodeService(ProjectWorkspace.open(episode)).add_empty_track("host")
        rel = _set_media(episode, audio, "host")
    else:
        rel = _batch(episode, audio, "host")

    [row] = _sources(episode)
    assert (row.path, row.id.startswith("src_")) == (rel, True)
    assert row.storage == MediaStorage(
        mode="copy", quick_fp=compute_quick_fp(_file(episode, rel)).digest
    )
    assert row.duration_sec and row.sample_rate and row.channels
    assert [clip.source_id for clip in load_project(episode).clips] == [None]


def test_importing_the_same_file_in_the_project_adds_no_second_row(
    episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))

    _set_media(episode, _file(episode, rel), "host")

    assert [s.path for s in _sources(episode)] == [rel]


@pytest.mark.parametrize("folder", ["artifacts", "export"])
def test_audio_imported_from_a_regenerated_folder_is_copied_into_raw(
    folder: str, episode: Path, sample_wav: Path
) -> None:
    derived = _file(episode, f"{folder}/mix.wav")
    derived.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sample_wav, derived)

    rel = _add(episode, "host", derived)

    assert rel == "raw/mix.wav"
    assert [s.path for s in _sources(episode)] == ["raw/mix.wav"]


def _play(path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "play",
            "--source",
            "track:host",
            "--start",
            "0",
            "--end",
            "1",
            "--dry-run",
            "--project",
            str(path),
        ],
    )
    assert result.exit_code == 0, result.output


def _bounce(path: Path) -> None:
    assert not mcp_pipeline.bounce_audio_tool(str(path), formats=["wav"]).startswith("Error")


@pytest.mark.parametrize("render", [_play, _bounce], ids=["play", "bounce"])
def test_a_freed_import_is_fetched_back_byte_for_byte_before_a_render(
    render: Callable[[Path], None],
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    data = _file(episode, rel).read_bytes()
    _copy_and_free(episode, profiles, store)
    assert not _file(episode, rel).exists()

    render(episode)

    assert _file(episode, rel).read_bytes() == data
    assert store.downloads


@pytest.mark.parametrize("how", ["add", "batch", "upload"])
def test_a_freed_originals_name_is_never_reused(
    how: str,
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    first = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    first_bytes = _file(episode, first).read_bytes()
    _copy_and_free(episode, profiles, store)
    other = _wav(tmp_path, sample_wav, "Host.wav", tail=b"\0\0\0\0")

    if how == "add":
        second = _add(episode, "guest", other)
    elif how == "batch":
        second = _batch(episode, other, "guest")
    else:
        ws = ProjectWorkspace.open(episode)
        out = write_upload_chunk(
            ws.project.workspace_path(),
            filename="Host.wav",
            data=other.read_bytes(),
            upload_id=None,
            chunk_index=0,
            total_chunks=1,
            reserved=_reserved(ws),
        )
        second = out["rel_path"]

    assert second.casefold() != first.casefold()
    assert not _file(episode, first).exists()
    _restore(episode)
    assert _file(episode, first).read_bytes() == first_bytes


def test_reimporting_a_freed_original_keeps_both_restorable(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    audio = _wav(tmp_path, sample_wav, "host.wav")
    first = _add(episode, "host", audio)
    _copy_and_free(episode, profiles, store)

    second = _add(episode, "again", audio)
    _copy_and_free(episode, profiles, store)
    _restore(episode)

    assert first != second
    assert _file(episode, first).read_bytes() == _file(episode, second).read_bytes()
    assert _file(episode, first).read_bytes() == audio.read_bytes()


def _remote_released(path: Path, rel: str) -> list[bool]:
    return [
        s.storage.remote.released
        for s in _sources(path)
        if s.path == rel and s.storage is not None and s.storage.remote is not None
    ]


def test_undo_and_redo_around_an_import_keep_its_bucket_record(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    data = _file(episode, rel).read_bytes()
    _copy_and_free(episode, profiles, store)

    HistoryService(ProjectWorkspace.open(episode)).undo()
    assert load_project(episode).track_by_id("host") is None
    assert _remote_released(episode, rel) == [True]

    HistoryService(ProjectWorkspace.open(episode)).redo()
    assert _media(episode, "host") == rel
    assert _remote_released(episode, rel) == [True]

    _play(episode)
    assert _file(episode, rel).read_bytes() == data


def test_after_undoing_a_freed_import_a_new_import_takes_another_name(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    data = _file(episode, rel).read_bytes()
    _copy_and_free(episode, profiles, store)
    HistoryService(ProjectWorkspace.open(episode)).undo()

    second = _add(episode, "guest", _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0"))

    assert second != rel
    _restore(episode)
    assert _file(episode, rel).read_bytes() == data


def _consolidated(path: Path, sample_wav: Path, speaker: str) -> ConsolidateResult:
    out = _file(path, f"raw/{speaker}.wav")
    shutil.copyfile(sample_wav, out)
    aligned = AlignmentResult(reference=out, source=out, offset_sec=0.0, correlation_peak=1.0)
    return ConsolidateResult(
        speaker_tracks={speaker: out},
        alignments=[SpeakerAlignment(name=speaker, reference=out, sources=[aligned])],
        cross_speaker_offsets={},
    )


def test_ingest_consolidate_keeps_the_record_of_a_freed_import(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0"))
    data = _file(episode, rel).read_bytes()
    _copy_and_free(episode, profiles, store)

    IngestService(ProjectWorkspace.open(episode)).apply_consolidated_tracks(
        _consolidated(episode, sample_wav, "alice")
    )

    assert _remote_released(episode, rel) == [True]
    ids = [s.id for s in _sources(episode)]
    assert len(ids) == len(set(ids)) == 2
    _restore(episode)
    assert _file(episode, rel).read_bytes() == data


def _consolidate(path: Path, audio: Path, speaker: str = "alice") -> str:
    """``ingest consolidate`` of one tape for ``speaker``; the raw path it extracted to."""
    service = IngestService(ProjectWorkspace.open(path))
    result = service.consolidate_to_dialogue_tracks(
        IngestManifest(speakers=[SpeakerGroup(name=speaker, sources=[audio.name])]), audio.parent
    )
    service.apply_consolidated_tracks(result)
    return _media(path, speaker)


@pytest.mark.parametrize("copied", ["not copied", "freed"])
def test_consolidate_never_overwrites_an_imported_file(
    copied: str,
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    first = _add(episode, "host", _wav(tmp_path, sample_wav, "alice.wav"))
    if copied == "freed":
        _copy_and_free(episode, profiles, store)
    second = _add(episode, "guest", _wav(tmp_path, sample_wav, "alice.wav", tail=b"\0\0"))
    data = _file(episode, second).read_bytes()
    assert (first, second) == ("raw/alice.wav", "raw/alice_2.wav")

    out = _consolidate(episode, _wav(tmp_path, sample_wav, "tape.wav"))

    assert out not in (first, second)
    assert _file(episode, second).read_bytes() == data


def test_undo_of_a_second_consolidate_plays_the_first_ones_audio(
    episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    first = _consolidate(episode, _wav(tmp_path, sample_wav, "tape.wav"))
    data = _file(episode, first).read_bytes()

    other = _wav(tmp_path, sample_wav, "other.wav", tail=b"\0\0" * 800)
    assert (first, _consolidate(episode, other)) == ("raw/alice.wav", "raw/alice_2.wav")

    HistoryService(ProjectWorkspace.open(episode)).undo()
    assert _media(episode, "alice") == first
    assert _file(episode, first).read_bytes() == data


@pytest.mark.parametrize(
    ("fails", "kept"),
    [
        ("podcast_mcp.project.store.save_project", []),
        ("podcast_mcp.services.media.ingest.schedule_track_waveforms", ["alice.wav"]),
    ],
    ids=["before the save", "after the save"],
)
def test_a_consolidate_that_the_project_does_not_take_leaves_no_files(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
    kept: list[str],
) -> None:
    def full(*_a: object, **_k: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    tape = _wav(tmp_path, sample_wav, "tape.wav")
    before = {path.name for path in (episode.parent / "raw").iterdir()}
    monkeypatch.setattr(fails, full)
    with pytest.raises((OSError, ProjectWriteFailedError)):
        _consolidate(episode, tape)
    assert sorted({p.name for p in (episode.parent / "raw").iterdir()} - before) == kept


def test_consolidate_names_the_other_tracks_that_it_removes(
    episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    tape = _wav(tmp_path, sample_wav, "tape.wav")
    _consolidate(episode, tape)
    _add(episode, "music", _wav(tmp_path, sample_wav, "jingle.wav", tail=b"\0\0"))
    names = {track.label or track.id for track in load_project(episode).tracks} - {"alice"}
    assert len(names) == 1

    service = IngestService(ProjectWorkspace.open(episode))
    manifest = IngestManifest(speakers=[SpeakerGroup(name="alice", sources=["tape.wav"])])
    result = service.consolidate_to_dialogue_tracks(manifest, tape.parent)
    warnings = service.apply_consolidated_tracks(result).warnings
    assert f"Removed 1 other track: {names.pop()}. Undo brings it back." in warnings


def test_consolidate_leaves_a_file_no_source_names(
    episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    kept = _file(episode, "raw/alice.wav")
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(b"mine")

    assert _consolidate(episode, _wav(tmp_path, sample_wav, "tape.wav")) == "raw/alice_2.wav"
    assert kept.read_bytes() == b"mine"


def _render(path: Path) -> None:
    PipelineService(ProjectWorkspace.open(path)).render_preview()


def _can_redo(path: Path) -> bool:
    return HistoryService(ProjectWorkspace.open(path)).status().can_redo


@pytest.mark.parametrize("prior", ["from empty", "after an import"])
def test_undo_of_a_consolidate_drops_its_alignment_and_a_render_keeps_redo(
    prior: str, episode: Path, tmp_path: Path, sample_wav: Path
) -> None:
    if prior == "after an import":
        _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0"))
    _consolidate(episode, _wav(tmp_path, sample_wav, "tape.wav"))
    aligned = load_project(episode).meta.ingest_alignment
    assert aligned

    HistoryService(ProjectWorkspace.open(episode)).undo()

    assert load_project(episode).meta.ingest_alignment is None
    if prior == "after an import":
        _render(episode)
        assert _can_redo(episode)
    HistoryService(ProjectWorkspace.open(episode)).redo()
    assert load_project(episode).meta.ingest_alignment == aligned


def _waveforms(path: Path, kind: MediaKind = "raw") -> dict[str, WaveformEntry]:
    return waveform_status(path, kind).media


def _build_waveforms(path: Path) -> None:
    ws = ProjectWorkspace.open(path)
    ensure_project_waveforms(ws.project, defaults=ws.effective_config())
    wait_for(lambda: all(e.status != "generating" for e in _waveforms(path).values()))


def _key(entry: WaveformEntry) -> str:
    assert isinstance(entry, ReadyWaveformEntry), entry
    return entry.key


def test_a_freed_original_keeps_its_waveform(
    episode: Path, tmp_path: Path, sample_wav: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    _build_waveforms(episode)
    key = _key(_waveforms(episode)["track:host"])
    tiles = tile_bytes(episode, "track:host", key, 0, 0, 1)

    _copy_and_free(episode, profiles, store)

    assert not _file(episode, rel).exists()
    assert _key(_waveforms(episode)["track:host"]) == key
    assert tile_bytes(episode, "track:host", key, 0, 0, 1) == tiles
    with pytest.raises(LookupError):
        pcm_block(episode, "track:host", key, 0)


def test_a_touched_original_keeps_its_waveform_when_freed_again(
    episode: Path, tmp_path: Path, sample_wav: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    _copy_and_free(episode, profiles, store)
    _restore(episode)
    os.utime(_file(episode, rel), ns=(1_000_000_000, 1_000_000_000))
    _build_waveforms(episode)
    key = _key(_waveforms(episode)["track:host"])

    assert _release(episode, profiles, store).wire()["released"] == 1

    assert _key(_waveforms(episode)["track:host"]) == key


@pytest.mark.parametrize("gone", ["freed with no pyramid", "deleted by hand"])
def test_a_missing_original_has_no_waveform(
    gone: str,
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    _build_waveforms(episode)
    if gone == "freed with no pyramid":
        for pyramid in (load_project(episode).artifacts_dir() / "peaks").glob("*.wfpk"):
            pyramid.unlink()
        _copy_and_free(episode, profiles, store)
    else:
        assert _sync(episode, profiles, store).wire()["failed"] == 0
        _file(episode, rel).unlink()

    assert _waveforms(episode)["track:host"].status == "unavailable"


def test_a_guest_still_sees_the_waveform_of_a_freed_original(
    episode: Path, tmp_path: Path, sample_wav: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    _build_waveforms(episode)
    key = _key(_waveforms(episode)["track:host"])
    _render(episode)
    version = ReviewService(ProjectWorkspace.open(episode)).publish(label="v1")
    token = ShareService(ProjectWorkspace.open(episode)).create(review_version_id=version["id"])[
        "token"
    ]

    _copy_and_free(episode, profiles, store)

    assert _key(share_daw_waveform_status(token).media["track:host"]) == key
    assert share_daw_waveform_tiles(token, ref="track:host", key=key, level=0, start=0, count=1)


@pytest.mark.parametrize("rows", ["from import", "from backfill", "backfilled after the undo"])
def test_a_render_after_undo_keeps_redo(
    rows: str,
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    _add(episode, "guest", _wav(tmp_path, sample_wav, "guest.wav"))
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0"))
    data = _file(episode, rel).read_bytes()
    if rows != "from import":
        _forget_rows_everywhere(episode)
    if rows == "backfilled after the undo":
        HistoryService(ProjectWorkspace.open(episode)).undo()
        assert sync_project(str(episode)).wire()["failed"] == 0
    else:
        _copy_and_free(episode, profiles, store)
        HistoryService(ProjectWorkspace.open(episode)).undo()
    history = _history(episode)

    _render(episode)

    assert _history(episode) == history
    assert _can_redo(episode)
    HistoryService(ProjectWorkspace.open(episode)).redo()
    assert _media(episode, "host") == rel
    _play(episode)
    assert _file(episode, rel).read_bytes() == data


@pytest.mark.parametrize("how", ["add", "upload"])
def test_an_import_that_races_another_of_the_same_name_keeps_both_files(
    how: str,
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = _wav(tmp_path, sample_wav, "host.wav")
    theirs = _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0")
    name = "copy_file_atomic" if how == "add" else "write_bytes_atomic"
    real = getattr(media_store, name)
    raced: list[str] = []

    def other_import_first(*args: Any) -> Any:
        monkeypatch.setattr(media_store, name, real)
        raced.append(_add(episode, "a", theirs))
        return real(*args)

    monkeypatch.setattr(media_store, name, other_import_first)

    if how == "add":
        second = _add(episode, "b", mine)
    else:
        ws = ProjectWorkspace.open(episode)
        second = write_upload_chunk(
            ws.project.workspace_path(),
            filename=mine.name,
            data=mine.read_bytes(),
            upload_id=None,
            chunk_index=0,
            total_chunks=1,
            reserved=_reserved(ws),
        )["rel_path"]

    [first] = raced
    assert first != second
    assert _file(episode, first).read_bytes() == theirs.read_bytes()
    assert _file(episode, second).read_bytes() == mine.read_bytes()


@pytest.mark.parametrize(
    ("freed_sha", "expected"),
    [(None, "rec_a.wav"), ("a" * 64, "rec_a.wav"), ("b" * 64, "rec_a_2.wav")],
    ids=["never freed", "same bytes", "other bytes"],
)
def test_a_lost_recording_lands_again_at_its_own_path(
    freed_sha: str | None, expected: str, episode: Path
) -> None:
    project = load_project(episode)
    storage = None
    if freed_sha is not None:
        remote = RemoteCopy(
            profile="studio",
            key="k",
            sha256=freed_sha,
            size_bytes=1,
            verified_at="2026-01-01T00:00:00+00:00",
            released=True,
        )
        storage = MediaStorage(mode="copy", sha256=freed_sha, size_bytes=1, remote=remote)
    project.sources = [SourceRecording(id="rec_a", path="raw/rec_a.wav", storage=storage)]

    assert record_raw_path(project, "rec_a", "a" * 64).name == expected


def _unregister(path: Path) -> None:
    made = load_project(path)
    made.sources = []
    save_project(made, path)


def _history(path: Path) -> list[str]:
    return [e.id for e in load_project(path).history.entries]


def _forget_rows_everywhere(path: Path) -> None:
    """The project as a build without import rows left it: none in the file or its history."""
    _unregister(path)
    for snapshot in (path.parent / "history" / "snapshots").glob("*.json"):
        data = read_snapshot_document(snapshot)
        data["sources"] = []
        snapshot.write_bytes(encode_snapshot(json.dumps(data).encode()))


def _files(path: Path) -> Any:
    return json.loads(storage_tools.storage_status_tool(str(path)))["files"]


def test_sync_registers_audio_imported_before_imports_had_sources(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    data = _file(episode, rel).read_bytes()
    _unregister(episode)
    history = _history(episode)
    assert (_files(episode)["here"]["count"], "imported" in _files(episode)) == (1, False)

    assert sync_project(str(episode), verify_only=True).wire()["items"] == []
    assert _sources(episode) == []

    assert sync_project(str(episode)).wire()["uploaded"] == 1
    assert [s.path for s in _sources(episode)] == [rel]
    assert _history(episode) == history
    saved = load_project(episode).model_dump_json()
    assert sync_project(str(episode)).wire()["already_stored"] == 1
    assert load_project(episode).model_dump_json() == saved

    assert _release(episode, profiles, store).wire()["released"] == 1
    _play(episode)
    assert _file(episode, rel).read_bytes() == data


def test_history_still_moves_both_ways_after_a_backfill(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    rel = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav"))
    _unregister(episode)
    _copy_and_free(episode, profiles, store)

    HistoryService(ProjectWorkspace.open(episode)).undo()
    assert load_project(episode).track_by_id("host") is None
    HistoryService(ProjectWorkspace.open(episode)).redo()

    assert _media(episode, "host") == rel
    assert _remote_released(episode, rel) == [True]


def test_backfill_leaves_missing_and_outside_audio_unregistered_and_reported(
    episode: Path, tmp_path: Path, sample_wav: Path, profiles: ByoProfileStore
) -> None:
    gone = _add(episode, "gone", _wav(tmp_path, sample_wav, "gone.wav"))
    _add(episode, "away", _wav(tmp_path, sample_wav, "away.wav"))
    _unregister(episode)
    _file(episode, gone).unlink()
    made = load_project(episode)
    away = made.track_by_id("away")
    assert away is not None and away.media is not None
    away.media.path = str(_wav(tmp_path, sample_wav, "outside.wav"))
    save_project(made, episode)

    assert sync_project(str(episode)).wire()["items"] == []

    assert _sources(episode) == []
    files = _files(episode)
    assert (files["missing"]["count"], files["outside"]["count"]) == (1, 1)


def test_a_snapshot_never_moves_a_bucket_record_onto_another_consolidated_file(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    first = _consolidate(episode, _wav(tmp_path, sample_wav, "one.wav"))
    one = _file(episode, first).read_bytes()
    named = HistoryService(ProjectWorkspace.open(episode)).save_snapshot("one")
    HistoryService(ProjectWorkspace.open(episode)).undo()
    second = _consolidate(episode, _wav(tmp_path, sample_wav, "two.wav", tail=b"\0\0"))
    two = _file(episode, second).read_bytes()
    assert (first, second) == ("raw/alice.wav", "raw/alice_2.wav")
    _copy_and_free(episode, profiles, store)

    submit_host_history_command(
        episode,
        "RestoreHistory",
        {
            "target": {"snapshot_id": named.id},
            "expected_head_id": load_project(episode).history.head_id(),
        },
    )

    assert _remote_released(episode, first) == []
    assert _remote_released(episode, second) == [True]
    _restore(episode)
    assert _file(episode, first).read_bytes() == one
    assert _file(episode, second).read_bytes() == two


def test_ingest_consolidate_lists_kept_records_after_the_recordings_it_made(
    episode: Path,
    tmp_path: Path,
    sample_wav: Path,
    profiles: ByoProfileStore,
    store: MemStore,
) -> None:
    kept = _add(episode, "host", _wav(tmp_path, sample_wav, "host.wav", tail=b"\0\0"))
    _copy_and_free(episode, profiles, store)

    made = _consolidate(episode, _wav(tmp_path, sample_wav, "tape.wav"))

    assert [s.path for s in _sources(episode)] == [made, kept]
