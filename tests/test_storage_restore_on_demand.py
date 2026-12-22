from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_storage_release import _release, _remote, _sync
from tests.test_storage_restore import KEY_ID, SECRET, MemStore
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.edits.range_target import RangeInterval, build_range_target
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.mcp.tools import play as mcp_play
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.episode import SourceRecording
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.media import (
    SourceRestoringError,
    restore_freed,
    restore_on_demand,
    storage_release,
    storage_restore,
    storage_sync,
)
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_paths import SourceReleasedError
from polling import wait_for
from source_review_helpers import _cut

runner = CliRunner()
Freed = tuple[Path, Path, bytes]


@pytest.fixture(autouse=True)
def _dispatcher_grant() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


@pytest.fixture
def store() -> MemStore:
    return MemStore()


@pytest.fixture
def profiles(tmp_path: Path) -> ByoProfileStore:
    made = ByoProfileStore(tmp_path / "profiles")
    made.add(
        ByoProfile("studio", "https://s3.example.test", "auto", "media"),
        ByoCredentials(KEY_ID, SECRET),
    )
    return made


@pytest.fixture
def host(
    profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> ByoProfileStore:
    for module in (storage_sync, storage_restore, storage_release):
        monkeypatch.setattr(module, "ByoProfileStore", lambda: profiles)
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config: store)
    return profiles


@pytest.fixture
def freed(
    tmp_path: Path,
    sample_wav: Path,
    host: ByoProfileStore,
    store: MemStore,
    profiles: ByoProfileStore,
) -> tuple[Path, Path, bytes]:
    path = Path(mcp_server.episode_create(str(tmp_path / "ws")))
    mcp_server.track_add(str(path), "host", str(sample_wav), role="dialogue")
    made = load_project(path)
    original = made.raw_dir() / "orig.wav"
    shutil.copyfile(sample_wav, original)
    made.sources.append(SourceRecording(id="orig", path="raw/orig.wav"))
    made.clips[0].source_id = "orig"
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    save_project(made)
    data = original.read_bytes()
    _sync(path, profiles, store)
    assert _release(path, profiles, store).wire()["released"] == 1
    assert not original.exists()
    return path, original, data


def _leftovers(original: Path) -> list[str]:
    return sorted(p.name for p in original.parent.iterdir() if p.name.startswith("."))


def _released(path: Path) -> bool:
    remote = _remote(path, "orig")
    return remote is not None and remote.released


def _source(path: Path) -> SourceRecording:
    source = load_project(path).source_by_id("orig")
    assert source is not None
    return source


def _settle() -> None:
    assert wait_for(lambda: not restore_on_demand._running, timeout=60)


def _untouched(freed: Freed, store: MemStore) -> None:
    path, original, _ = freed
    _settle()
    assert store.downloads == [] and not original.exists() and _released(path)


def _restored(freed: Freed, store: MemStore) -> None:
    path, original, data = freed
    _settle()
    assert original.read_bytes() == data
    assert len(store.downloads) == 1
    assert not _released(path)
    assert _leftovers(original) == []


def _cli(*words: str) -> Callable[[Path], Any]:
    def run(path: Path) -> None:
        result = runner.invoke(app, [*words, "--project", str(path)])
        assert result.exit_code == 0, result.output
        assert SECRET not in result.output and KEY_ID not in result.output

    return run


def _mcp(call: Callable[[str], Any]) -> Callable[[Path], Any]:
    return lambda path: call(str(path))


RENDERS: dict[str, Callable[[Path], Any]] = {
    "mcp bounce": _mcp(lambda p: mcp_pipeline.bounce_audio_tool(p, formats=["wav"])),
    "mcp export": _mcp(lambda p: mcp_pipeline.export_audio_tool(p)),
    "mcp render_preview": _mcp(lambda p: mcp_pipeline.render_preview(p)),
    "mcp render_final": _mcp(lambda p: mcp_pipeline.render_final(p)),
    "mcp play processed": _mcp(
        lambda p: mcp_play.play_audio_tool(p, source="processed:host", end_sec=1.0, dry_run=True)
    ),
    "mcp play raw": _mcp(
        lambda p: mcp_play.play_audio_tool(p, source="track:host", end_sec=1.0, dry_run=True)
    ),
    "mcp play compose": _mcp(
        lambda p: mcp_play.play_compose_tool(p, ["host"], 0.0, 1.0, dry_run=True)
    ),
    "cli bounce": _cli("pipeline", "bounce"),
    "cli export-audio": _cli("pipeline", "export-audio"),
    "cli render-preview": _cli("render-preview"),
    "cli play": _cli(
        "play", "--source", "processed:host", "--start", "0", "--end", "1", "--dry-run"
    ),
    "cli play compose": _cli(
        "play", "compose", "--track-ids", "host", "--start", "0", "--end", "1", "--dry-run"
    ),
    "cli pipeline run": _cli("pipeline", "run", "--only", "render_dialogue_stems"),
}


@pytest.mark.parametrize("name", sorted(RENDERS))
def test_a_render_entry_point_restores_the_freed_original_first(
    name: str, freed: Freed, store: MemStore
) -> None:
    RENDERS[name](freed[0])

    _restored(freed, store)


def test_a_project_with_nothing_freed_never_touches_the_network(
    freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    mcp_pipeline.bounce_audio_tool(str(path), formats=["wav"])
    store.downloads.clear()
    store.objects.clear()

    mcp_pipeline.bounce_audio_tool(str(path), formats=["wav"])

    assert store.downloads == []


def test_concurrent_renders_share_one_restore(freed: Freed, store: MemStore) -> None:
    path = freed[0]
    errors: list[BaseException] = []

    def run() -> None:
        try:
            restore_freed(ProjectWorkspace.open(path))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert errors == []
    _restored(freed, store)


def _missing_remote(store: MemStore, _profiles: ByoProfileStore, _mp: pytest.MonkeyPatch) -> None:
    store.objects.clear()


def _mismatch(store: MemStore, _profiles: ByoProfileStore, _mp: pytest.MonkeyPatch) -> None:
    store.swap = b"y" * 10


def _offline(store: MemStore, _profiles: ByoProfileStore, mp: pytest.MonkeyPatch) -> None:
    def head(_key: str) -> Any:
        raise ConnectionError("no network")

    mp.setattr(store, "head_object", head)


def _no_profile(_store: MemStore, profiles: ByoProfileStore, mp: pytest.MonkeyPatch) -> None:
    empty = ByoProfileStore(Path(_store.__class__.__name__) / "no-such-profiles")
    mp.setattr(storage_restore, "ByoProfileStore", lambda: empty)


@pytest.mark.parametrize(
    ("break_it", "reason"),
    [
        (_missing_remote, "missing_remote"),
        (_mismatch, "checksum_mismatch"),
        (_offline, "offline"),
        (_no_profile, "profile_unavailable"),
    ],
)
def test_a_failed_restore_says_why_and_leaves_nothing(
    break_it: Callable[..., None],
    reason: str,
    freed: Freed,
    store: MemStore,
    profiles: ByoProfileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, original, _ = freed
    break_it(store, profiles, monkeypatch)

    with pytest.raises(SourceReleasedError) as raised:
        mcp_pipeline.bounce_audio_tool(str(path), formats=["wav"])

    assert raised.value.code == "source_released"
    assert f"({reason})" in str(raised.value)
    assert not original.exists() and _released(path)
    assert _leftovers(original) == []


def test_release_frees_nothing_while_a_restore_runs(
    freed: Freed, store: MemStore, profiles: ByoProfileStore
) -> None:
    path, original, _ = freed
    real = store.download_file
    refusals: list[str] = []

    def download(key: str, dest: Any) -> None:
        def release() -> None:
            try:
                _release(path, profiles, store)
            except CodedError as exc:
                refusals.append(exc.code)

        other = threading.Thread(target=release)
        other.start()
        other.join(30)
        real(key, dest)

    store.download_file = download  # type: ignore[method-assign]

    restore_freed(ProjectWorkspace.open(path))

    assert refusals == ["storage_release_restoring"]
    assert original.exists()


def _edit_then_undo(path: Path) -> None:
    mcp_server.track_set_volume_tool(str(path), "host", -3.0)
    undone = runner.invoke(app, ["undo", "--project", str(path)])
    assert undone.exit_code == 0, undone.output


def test_an_undo_then_a_play_keeps_redo(freed: Freed, store: MemStore) -> None:
    path = freed[0]
    _edit_then_undo(path)
    before = load_project(path).history
    assert before.can_redo()

    mcp_play.play_audio_tool(str(path), source="processed:host", end_sec=1.0, dry_run=True)

    after = load_project(path).history
    assert after.head_id() == before.head_id()
    assert [e.id for e in after.entries] == [e.id for e in before.entries]
    assert after.can_redo()
    _restored(freed, store)


def test_a_history_ab_play_keeps_history(freed: Freed, store: MemStore) -> None:
    path = freed[0]
    mcp_server.track_set_volume_tool(str(path), "host", -3.0)
    before = load_project(path).history
    last = len(before.entries) - 1

    mcp_play.play_ab_tool(str(path), last - 1, last, end_sec=1.0, dry_run=True)

    after = load_project(path).history
    assert [e.id for e in after.entries] == [e.id for e in before.entries]
    _restored(freed, store)


def test_a_room_tone_bed_render_has_its_originals(freed: Freed, store: MemStore) -> None:
    path = freed[0]
    project = load_project(path)
    clip = project.clips[0]
    project.clips = [
        clip.model_copy(update={"source_end": 0.4, "timeline_end": 0.4}),
        clip.model_copy(
            update={
                "id": "later",
                "source_start": 0.8,
                "timeline_start": 0.8,
            }
        ),
    ]
    save_project(project)

    mcp_pipeline.render_preview(str(path))

    assert load_project(path).artifacts_dir().joinpath("premix.wav").is_file()
    _restored(freed, store)


@pytest.fixture
def api(freed: Freed, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "t")
    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    with TestClient(create_app(served_project=freed[0]), headers={"X-Podcast-Token": "t"}) as c:
        yield c


def _range_body(path: Path) -> dict[str, Any]:
    target = build_range_target(load_project(path), [RangeInterval(start=0.0, end=1.0)], ["host"])
    return {"target": target.model_dump(mode="json")}


def test_the_audio_route_answers_503_then_200(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    gate = threading.Event()
    real = store.download_file

    def download(key: str, dest: Any) -> None:
        assert gate.wait(30)
        real(key, dest)

    store.download_file = download  # type: ignore[method-assign]
    query = {"path": str(path), "kind": "raw", "track_id": "host"}

    first = api.get("/api/audio", params=query)
    again = api.get("/api/audio", params=query)
    gate.set()
    _settle()
    done = api.get("/api/audio", params=query)

    assert [first.status_code, again.status_code, done.status_code] == [503, 503, 200]
    assert first.headers["X-Sharecut-Error-Code"] == "source_restoring"
    assert first.headers["Retry-After"] == "2"
    _restored(freed, store)


def test_a_failed_background_restore_is_answered_with_its_reason(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    store.objects.clear()
    query = {"path": str(path), "kind": "raw", "track_id": "host"}

    assert api.get("/api/audio", params=query).status_code == 503
    _settle()
    reply = api.get("/api/audio", params=query)

    assert reply.status_code == 404
    assert reply.headers["X-Sharecut-Error-Code"] == "source_released"
    assert "missing_remote" in reply.text


def test_the_range_audio_route_answers_503_then_asks_for_a_new_selection(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    body = _range_body(path)

    first = api.post("/api/range-audio", params={"path": str(path)}, json=body)
    _settle()
    stale = api.post("/api/range-audio", params={"path": str(path)}, json=body)
    done = api.post("/api/range-audio", params={"path": str(path)}, json=_range_body(path))

    assert (first.status_code, stale.status_code, done.status_code) == (503, 409, 200), done.text
    _restored(freed, store)


def _share_token(path: Path, sample: Path) -> str:
    ws = ProjectWorkspace.open(path)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sample, premix)
    version = ReviewService(ws).publish(label="v")
    share = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=["play", "view", "edit"],
        follow_latest=True,
    )
    return str(share["token"])


def test_a_guest_pending_preview_answers_503_with_guest_copy(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = freed[0]
    project = load_project(path)
    project.edit_decisions = [_cut("c1", 0.3, 0.5)]
    save_project(project)
    token = _share_token(path, sample_wav)
    url = f"/api/review/{token}/daw/pending-preview"

    first = api.get(url, params={"edit_id": "c1", "mode": "current"})
    _settle()
    done = api.get(url, params={"edit_id": "c1", "mode": "current"})

    assert first.status_code == 503, first.text
    assert first.json()["detail"] == SourceRestoringError("x").guest_message()
    assert done.status_code == 200, done.text
    _restored(freed, store)


def test_reads_say_whether_originals_are_freed_and_download_nothing(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]

    view = api.get("/api/project", params={"path": str(path)})

    assert view.status_code == 200
    assert view.json()["render_status"]["released_originals"] is True
    _untouched(freed, store)
