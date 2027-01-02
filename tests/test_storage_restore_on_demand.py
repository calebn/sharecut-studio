from __future__ import annotations

import itertools
import json
import logging
import shutil
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation
from tests.test_storage_release import _release, _remote, _sync
from tests.test_storage_restore import KEY_ID, SECRET, MemStore
from tests.test_video_export_master import _PROBE, _Muxed
from tests.test_video_export_master import episode as episode  # the fixture
from typer.testing import CliRunner

from hold_support import held_items
from hold_support import host as host_command
from podcast_mcp.cli.main import app
from podcast_mcp.clips import clip_outputs
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import RangeInterval, build_range_target
from podcast_mcp.edits.speaker_split import SplitMediaIdentity
from podcast_mcp.engines.models import registry
from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.gui.server import create_app
from podcast_mcp.ingest.manifest import IngestManifest, SpeakerGroup
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.mcp.tools import play as mcp_play
from podcast_mcp.mcp.tools import speaker as mcp_speaker
from podcast_mcp.mcp.tools.clips import export_social_clips_tool
from podcast_mcp.mcp.tools.segments import segment_save_tool
from podcast_mcp.models import Transcript, TranscriptWord, load_project, save_project
from podcast_mcp.models.actor import AgentSlug, HostAgent, HostPerson, acting_as, without_actor
from podcast_mcp.models.episode import SourceRecording
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import (
    REVIEW_ROLE_CAPABILITIES,
    ReviewRole,
)
from podcast_mcp.services.document import ClipService, TranscriptService
from podcast_mcp.services.document import transcript as transcript_service
from podcast_mcp.services.document.boundary import (
    TrimBoundaryEdit,
    TrimBoundaryTarget,
    boundary_context,
)
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    HeldForHost,
    submit_host_command_result,
)
from podcast_mcp.services.jobs import manager as jobs_manager
from podcast_mcp.services.jobs import shared_job_manager
from podcast_mcp.services.media import (
    IngestService,
    RestoreUnderLockError,
    SocialClipRequest,
    SourceRestoringError,
    SpeakerPlanService,
    SpeakerService,
    VideoExportRequest,
    restore_freed,
    speaker_plans,
    storage_release,
    storage_restore,
    storage_sync,
    video_render,
)
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_paths import SourceReleasedError
from polling import wait_for
from source_review_helpers import _cut

pytestmark = pytest.mark.agent_review_required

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
    made.sources = [SourceRecording(id="orig", path="raw/orig.wav")]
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
    assert wait_for(lambda: not shared_job_manager().status()["running"], timeout=60)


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


def _export_daw(command: str) -> Callable[[Path], Any]:
    def run(path: Path) -> None:
        _cli("episode", command, "--output", str(path.parent / command))(path)

    return run


def _daw_job(path: Path) -> None:
    manager = shared_job_manager()
    job = manager.start_daw_export(path, DawFormat.RPP)
    manager.wait(job, timeout=60)
    assert job.status == "ok", job.message


def _approved_social_clip(path: Path) -> None:
    ws = ProjectWorkspace.open(path)
    made = ClipService(ws).add_manual(track_id="host", start=0.1, end=1.0, title="hook")
    ClipService(ws).approve([made.id])


def _social(call: Callable[[Path], Any]) -> Callable[[Path], Any]:
    def run(path: Path) -> None:
        _approved_social_clip(path)
        call(path)
        assert list((path.parent / "export" / "clips").glob("*.wav"))

    return run


def test_a_held_clip_export_downloads_nothing_until_it_is_approved(
    freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    _approved_social_clip(path)
    (output,) = clip_outputs(load_project(path), None)
    output.sidecar.parent.mkdir(parents=True, exist_ok=True)
    output.sidecar.write_text("earlier", encoding="utf-8")

    with acting_as(HostAgent("claude-code", "cli")), pytest.raises(HeldForHost):
        export_social_clips_tool(str(path))

    _untouched(freed, store)
    ids = [e.id for e in held_items(DocumentSyncService.open(path))]
    with acting_as(HostPerson("cli", "test")):
        result = submit_host_command_result(path, "ApproveEdits", {"ids": ids})
    assert result["approved_ids"] == ids, result
    _restored(freed, store)
    assert output.wav.is_file()


def _speaker_words(path: Path) -> None:
    project = load_project(path)
    words = [TranscriptWord(text="um", start=0.1 + i, end=0.9 + i) for i in range(2)]
    project.transcripts = [Transcript(track_id="host", source_id="orig", words=words)]
    save_project(project)


def _enroll(path: Path) -> None:
    _speaker_words(path)
    assert SpeakerService(ProjectWorkspace.open(path)).enroll()["enrolled"] == ["host"]


def _attribute(path: Path) -> None:
    _speaker_words(path)
    assert SpeakerService(ProjectWorkspace.open(path)).attribute()["profiles"] == ["host"]


def _gate_track(path: Path) -> None:
    _speaker_words(path)
    SpeakerService(ProjectWorkspace.open(path)).gate_track(track_id="host", dry_run=True)


def _consolidate(path: Path) -> None:
    manifest = IngestManifest(speakers=[SpeakerGroup(name="Ana", sources=["orig.wav"])])
    IngestService(ProjectWorkspace.open(path)).consolidate_to_dialogue_tracks(
        manifest, path.parent / "raw"
    )


def _undo_and_rerender(path: Path) -> None:
    ClipService(ProjectWorkspace.open(path)).add_manual(track_id="host", start=0.1, end=1.0)
    _cli("undo", "--rerender")(path)


def _redo_and_rerender(path: Path) -> None:
    ClipService(ProjectWorkspace.open(path)).add_manual(track_id="host", start=0.1, end=1.0)
    _cli("undo")(path)
    _cli("redo", "--rerender")(path)


def _profiled(call: Callable[[str], Any]) -> Callable[[Path], Any]:
    """Enroll while the original is here, free it again, then run ``call``."""

    def run(path: Path) -> None:
        _speaker_words(path)
        SpeakerService(ProjectWorkspace.open(path)).enroll()
        profiles = storage_release.ByoProfileStore()
        store = storage_release.ObjectStoreClient(None)
        _sync(path, profiles, store)
        assert _release(path, profiles, store).wire()["released"] == 1
        store.downloads.clear()
        reply = call(str(path))
        assert "could not score" not in reply and '"profiles": []' not in reply, reply

    return run


def _approve_held_speaker_label(project_path: str) -> str:
    """The replay runs under the approval's locks, so the fetch happens ahead of them."""
    payload = {"track_id": "host", "start_sec": 0.1, "end_sec": 0.9}
    with acting_as(HostAgent(AgentSlug("bot"), "bot")), pytest.raises(HeldForHost):
        submit_host_command_result(project_path, "LabelSpeakerWindow", payload)
    decisions = load_project(project_path).edit_decisions
    held = [e.id for e in decisions if e.command_proposal is not None]
    with acting_as(HostPerson("cli", "test")):
        result = submit_host_command_result(project_path, "ApproveEdits", {"ids": held})
    assert result["approved_ids"] == held, result
    return str(result)


RENDERS: dict[str, Callable[[Path], Any]] = {
    "cli export-reaper": _export_daw("export-reaper"),
    "cli export-audition": _export_daw("export-audition"),
    "daw export job": _daw_job,
    "cli clips export": _social(_cli("clips", "export")),
    "mcp clips export": _social(lambda path: export_social_clips_tool(str(path))),
    "cli segment save": _cli("segment", "save", "--name", "sting", "--range", "0:00-0:01"),
    "mcp segment save": _mcp(lambda p: segment_save_tool(p, "sting", time_range="0:00-0:01")),
    "cli debleed": _cli("edit", "debleed"),
    "cli room-tone extract": _cli("track", "room-tone", "extract", "--track", "host"),
    "speaker enroll": _enroll,
    "speaker attribute": _attribute,
    "speaker gate-track": _gate_track,
    "ingest consolidate": _consolidate,
    "history undo with rerender": _undo_and_rerender,
    "history redo with rerender": _redo_and_rerender,
    "mcp speaker score": _profiled(lambda p: mcp_speaker.speaker_score_tool(p, "host", 0.1, 0.9)),
    "mcp speaker compare": _profiled(
        lambda p: mcp_speaker.speaker_compare_window_tool(p, 0.1, 0.9)
    ),
    "mcp speaker compare pair": _profiled(
        lambda p: mcp_speaker.speaker_compare_pair_tool(p, "host", 0.1, 0.9, "host", 1.1, 1.9)
    ),
    "mcp speaker label": _profiled(lambda p: mcp_speaker.speaker_label_tool(p, "host", 0.1, 0.9)),
    "cli speaker label apply": _profiled(
        lambda p: (
            runner.invoke(
                app,
                [
                    *[
                        "speaker",
                        "label",
                        "--track",
                        "host",
                        "--start",
                        "0.1",
                        "--end",
                        "0.9",
                        "--apply",
                        "--project",
                    ],
                    p,
                ],
                catch_exceptions=False,
            ).output
        )
    ),
    "approve held speaker label": _profiled(_approve_held_speaker_label),
    "mcp speaker gate": _profiled(lambda p: mcp_speaker.speaker_gate_track_tool(p)),
    "mcp speaker attribute": _profiled(lambda p: mcp_speaker.speaker_attribute_tool(p)),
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


def test_transcribe_fetches_the_freed_original_before_reading_it(
    freed: Freed, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, original, data = freed
    made = load_project(path)
    made.tracks[0].media.path = "raw/orig.wav"
    save_project(made)
    read: list[bytes] = []
    monkeypatch.setattr(transcript_service, "require_model", lambda *a, **k: None)
    monkeypatch.setattr(
        transcript_service,
        "run_transcribe_plan",
        lambda *a, **k: read.append(original.read_bytes()) or [],
    )

    TranscriptService(ProjectWorkspace.open(path)).transcribe()

    assert read == [data]
    _restored(freed, store)


def test_the_studio_save_segment_route_answers_503_then_saves(
    freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    body = {"path": str(path), "name": "sting", "time_range": "0:00-0:01"}
    with TestClient(create_app(served_project=path)) as client:
        first = client.post("/api/segments", json=body)
        _settle()
        done = client.post("/api/segments", json=body)

    assert first.status_code == 503, first.text
    assert first.headers["X-Sharecut-Error-Code"] == "source_restoring"
    assert done.status_code == 200, done.text
    _restored(freed, store)


def test_join_quality_says_the_original_is_freed_instead_of_scoring_silence(
    freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    made = load_project(path)
    made.tracks[0].media.path = "raw/orig.wav"
    save_project(made)

    result = runner.invoke(
        app, ["edit", "join-quality", "--track", "host", "--join", "1.0", "--project", str(path)]
    )

    assert "code source_released" in result.output, result.output
    _untouched(freed, store)


@pytest.mark.parametrize("name", sorted(RENDERS))
def test_a_render_entry_point_restores_the_freed_original_first(
    name: str, freed: Freed, store: MemStore, caplog: pytest.LogCaptureFixture
) -> None:
    RENDERS[name](freed[0])

    _restored(freed, store)
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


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


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ignores the mode bits")
def test_a_fetch_that_never_starts_does_not_blame_a_download(
    freed: Freed, store: MemStore, profiles: ByoProfileStore
) -> None:
    profiles.secrets_path.chmod(0o644)

    with pytest.raises(SourceReleasedError) as raised:
        mcp_pipeline.bounce_audio_tool(str(freed[0]), formats=["wav"])

    assert store.downloads == []
    assert "(failed)" in str(raised.value)
    assert "download" not in str(raised.value)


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


def test_an_undo_without_rerender_downloads_nothing(freed: Freed, store: MemStore) -> None:
    _edit_then_undo(freed[0])

    _untouched(freed, store)


def test_an_undo_with_rerender_moves_nothing_when_the_original_cannot_be_fetched(
    freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    ClipService(ProjectWorkspace.open(path)).add_manual(track_id="host", start=0.1, end=1.0)
    head = load_project(path).history.head_id()

    def offline(key: str, dest: Any) -> None:
        raise OSError("offline")

    store.download_file = offline  # type: ignore[method-assign]
    result = runner.invoke(app, ["undo", "--rerender", "--project", str(path)])

    assert result.exit_code != 0, result.output
    assert load_project(path).history.head_id() == head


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


def test_the_range_audio_route_answers_503_then_200_for_the_same_selection(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    body = _range_body(path)

    first = api.post("/api/range-audio", params={"path": str(path)}, json=body)
    _settle()
    done = api.post("/api/range-audio", params={"path": str(path)}, json=body)

    assert (first.status_code, done.status_code) == (503, 200), done.text
    _restored(freed, store)


def test_a_boundary_token_from_freed_originals_needs_one_reload(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    project = load_project(path)
    target = TrimBoundaryTarget(clip_id=project.clips[0].id, edge="out")
    geometry = boundary_context(project, target, defaults=load_defaults()).geometry
    load = {
        "path": str(path),
        "target": target.model_dump(),
        "expected_geometry": [item.model_dump() for item in geometry],
    }

    def audition(token: str) -> Any:
        edit = TrimBoundaryEdit(**target.model_dump(), source_sec=1.5)
        body = {
            "path": str(path),
            "target": target.model_dump(),
            "edit": edit.model_dump(),
            "expected_token": token,
        }
        return api.post("/api/boundary/audition", json=body)

    freed_token = api.post("/api/boundary/context", json=load).json()["token"]
    first = audition(freed_token)
    _settle()
    stale = audition(freed_token)
    reloaded = api.post("/api/boundary/context", json=load)
    done = audition(reloaded.json()["token"])

    assert (first.status_code, stale.status_code, done.status_code) == (503, 409, 200), done.text
    assert stale.headers["X-Sharecut-Error-Code"] == "boundary_changed"
    _restored(freed, store)


def _share_token(path: Path, sample: Path, caps: tuple[str, ...] = ("play", "view", "edit")) -> str:
    ws = ProjectWorkspace.open(path)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sample, premix)
    version = ReviewService(ws).publish(label="v")
    share = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=list(caps),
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


JOB_HEADER = "X-Sharecut-Restore-Job"


class _Gate:
    def __init__(self, store: MemStore, *, after: int = 2000) -> None:
        self.reached = threading.Event()
        self.open = threading.Event()
        real = store.download_file

        def download(key: str, dest: Any) -> None:
            written = 0
            gate = self

            class Sink:
                def write(self, data: bytes) -> int:
                    nonlocal written
                    if written >= after:
                        gate.reached.set()
                        assert gate.open.wait(30)
                    written += len(data)
                    return dest.write(data)

            real(key, Sink())

        store.download_file = download  # type: ignore[method-assign]


def _raw_query(path: Path) -> dict[str, str]:
    return {"path": str(path), "kind": "raw", "track_id": "host"}


def _job(api: TestClient, path: Path, job_id: str) -> dict[str, Any]:
    status = api.get("/api/pipeline/status", params={"path": str(path)}).json()
    return next(job for job in status["jobs"] if job["id"] == job_id)


def test_a_restore_job_reports_its_bytes_and_file(
    api: TestClient, freed: Freed, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _, data = freed
    ticks = itertools.count()
    monkeypatch.setattr("podcast_mcp.util.progress.task._update_clock", lambda: float(next(ticks)))
    gate = _Gate(store)

    job_id = api.get("/api/audio", params=_raw_query(path)).headers[JOB_HEADER]
    assert gate.reached.wait(30)
    running = _job(api, path, job_id)
    gate.open.set()
    _settle()

    assert (running["kind"], running["status"], running["total"]) == (
        "storage_restore",
        "running",
        len(data),
    )
    assert 0 < running["current"] <= len(data)
    assert running["message"].startswith("Fetching original 1 of 1: orig.wav")
    assert _job(api, path, job_id)["status"] == "ok"


def test_cancelling_a_restore_leaves_no_partial_file_and_it_can_start_again(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path, original, _ = freed
    gate = _Gate(store)

    job_id = api.get("/api/audio", params=_raw_query(path)).headers[JOB_HEADER]
    assert gate.reached.wait(30)
    assert api.post("/api/pipeline/cancel", json={"job_id": job_id}).status_code == 200
    gate.open.set()
    _settle()

    assert _job(api, path, job_id)["status"] == "cancelled"
    assert not original.exists() and _leftovers(original) == [] and _released(path)

    again = api.get("/api/audio", params=_raw_query(path))
    _settle()

    assert again.status_code == 503 and again.headers[JOB_HEADER] != job_id
    assert original.exists()


def test_a_guest_does_not_restart_a_restore_the_host_cancelled(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path, original, _ = freed
    project = load_project(path)
    project.edit_decisions = [_cut("c1", 0.3, 0.5)]
    save_project(project)
    url = f"/api/review/{_share_token(path, sample_wav)}/daw/pending-preview"
    params = {"edit_id": "c1", "mode": "current"}
    gate = _Gate(store)

    first = api.get(url, params=params)
    assert gate.reached.wait(30)
    assert JOB_HEADER not in first.headers
    assert shared_job_manager().cancel() is not None
    gate.open.set()
    _settle()
    again = api.get(url, params=params)

    assert again.headers["X-Sharecut-Error-Code"] == "source_released"
    assert not original.exists()


def test_other_jobs_wait_for_a_restore_instead_of_refusing_as_busy(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    gate = _Gate(store)

    job_id = api.get("/api/audio", params=_raw_query(path)).headers[JOB_HEADER]
    assert gate.reached.wait(30)
    reply = api.post("/api/export/deliverables", json={"path": str(path)})
    gate.open.set()
    _settle()

    assert reply.status_code == 503, reply.text
    assert reply.headers[JOB_HEADER] == job_id


def test_cancel_keeps_the_verified_files_and_leaves_the_rest_released(
    freed: Freed, store: MemStore, profiles: ByoProfileStore, sample_wav: Path
) -> None:
    path = freed[0]
    restore_freed(ProjectWorkspace.open(path))
    made = load_project(path)
    second = made.raw_dir() / "second.wav"
    shutil.copyfile(sample_wav, second)
    made.sources.append(SourceRecording(id="second", path="raw/second.wav"))
    save_project(made)
    _sync(path, profiles, store)
    assert _release(path, profiles, store).wire()["released"] == 2

    seen: list[int] = []
    with pytest.raises(CancelledProgress):
        storage_restore.restore_local(
            str(path),
            on_step=lambda step: seen.append(step.index),
            cancel_check=lambda: bool(seen) and seen[-1] == 2,
        )

    assert (made.raw_dir() / "orig.wav").is_file()
    assert not second.exists()
    assert _remote(path, "orig").released is False
    assert _remote(path, "second").released is True
    assert [p for p in second.parent.iterdir() if p.name.startswith(".")] == []


def test_ctrl_c_during_a_cli_restore_leaves_a_consistent_project(
    freed: Freed, store: MemStore
) -> None:
    path, original, _ = freed
    real = store.download_file

    def interrupted(key: str, dest: Any) -> None:
        dest.write(b"part")
        raise KeyboardInterrupt

    store.download_file = interrupted  # type: ignore[method-assign]
    runner.invoke(app, ["pipeline", "bounce", "--project", str(path)])

    assert not original.exists() and _leftovers(original) == [] and _released(path)

    store.download_file = real  # type: ignore[method-assign]
    restore_freed(ProjectWorkspace.open(path))

    assert original.exists() and not _released(path)


@pytest.mark.parametrize(
    "words",
    [("pipeline", "bounce", "--project"), ("storage", "restore-local")],
    ids=["render", "restore-local"],
)
def test_the_cli_prints_one_line_per_fetched_file(words: tuple[str, ...], freed: Freed) -> None:
    result = runner.invoke(app, [*words, str(freed[0])])

    assert result.exit_code == 0, result.output
    lines = [line for line in result.stderr.splitlines() if line.startswith("Fetching original")]
    assert len(lines) == 1 and lines[0].startswith("Fetching original 1 of 1: orig.wav")


def test_cancelling_an_export_job_stops_its_restore(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path, original, _ = freed
    gate = _Gate(store)

    job = api.post("/api/export/bounce", json={"path": str(path), "formats": ["wav"]})
    assert job.status_code == 200, job.text
    assert gate.reached.wait(30)
    shared_job_manager().cancel()
    gate.open.set()
    _settle()

    assert not original.exists() and _leftovers(original) == [] and _released(path)


def test_a_guest_play_does_not_restart_a_download_cancelled_with_an_export(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path, original, _ = freed
    url = _manifest_url(_share_token(path, sample_wav))
    gate = _Gate(store)

    job = api.post("/api/export/bounce", json={"path": str(path), "formats": ["wav"]})
    assert job.status_code == 200, job.text
    assert gate.reached.wait(30)
    assert shared_job_manager().cancel() is not None
    gate.open.set()
    _settle()
    again = api.get(url, params={"restore": "true"})
    _settle()

    assert again.headers["X-Sharecut-Error-Code"] == "source_released", again.text
    assert len(store.downloads) == 1
    assert not original.exists()


def test_a_guest_waits_for_an_export_started_after_a_cancelled_one(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = freed[0]
    url = _manifest_url(_share_token(path, sample_wav))
    first = _Gate(store)
    export = {"path": str(path), "formats": ["wav"]}

    assert api.post("/api/export/bounce", json=export).status_code == 200
    assert first.reached.wait(30)
    shared_job_manager().cancel()
    first.open.set()
    _settle()
    second = _Gate(store)
    assert api.post("/api/export/bounce", json=export).status_code == 200
    assert second.reached.wait(30)
    during = api.get(url, params={"restore": "true"})
    second.open.set()
    _settle()

    assert during.headers["X-Sharecut-Error-Code"] == "source_restoring", during.text


def test_a_guest_who_cancelled_their_export_fetches_again_when_they_press_play(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = freed[0]
    token = _share_token(path, sample_wav, REVIEW_ROLE_CAPABILITIES[ReviewRole.EDITOR])
    other = _share_token(path, sample_wav)
    gate = _Gate(store)
    export = f"/api/review/{token}/daw/export"

    first_press = {"restore": "true", "play": "press-before-cancel"}
    job = api.post(export, json={"formats": ["flac"]})
    assert job.status_code == 202, job.text
    assert gate.reached.wait(30)
    during = api.get(_manifest_url(token), params=first_press)
    cancelled = api.post(f"{export}/jobs/{job.json()['job']['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    gate.open.set()
    _settle()
    fetching = _Gate(store)
    resent = api.get(_manifest_url(token), params=first_press)
    pressed = api.get(
        _manifest_url(token), params={"restore": "true", "play": "press-after-cancel"}
    )
    theirs = api.get(_manifest_url(other), params={"restore": "true"})
    fetching.open.set()
    _settle()

    assert during.headers["X-Sharecut-Error-Code"] == "source_restoring", during.text
    # The page resends the earlier press while it waits; that is not a new Play.
    assert resent.headers["X-Sharecut-Error-Code"] == "source_cancelled", resent.text
    assert pressed.headers["X-Sharecut-Error-Code"] == "source_restoring", pressed.text
    assert theirs.headers["X-Sharecut-Error-Code"] == "source_restoring", theirs.text


def _free_the_track_media(path: Path, profiles: ByoProfileStore, store: MemStore) -> None:
    restore_freed(ProjectWorkspace.open(path))
    made = load_project(path)
    media = made.tracks[0].media
    assert media is not None
    made.clips[0].source_id = None
    made.sources = [SourceRecording(id="media", path=media.path)]
    save_project(made)
    _sync(path, profiles, store)
    assert _release(path, profiles, store).wire()["released"] == 1
    store.downloads.clear()


@pytest.mark.parametrize("freed_file", ["clip source", "track media"])
@pytest.mark.parametrize("mode", ["edited", "original"])
def test_the_proxy_manifest_fetches_only_when_the_person_asks_to_play(
    mode: str,
    freed_file: str,
    api: TestClient,
    freed: Freed,
    store: MemStore,
    profiles: ByoProfileStore,
) -> None:
    path = freed[0]
    if freed_file == "track media":
        _free_the_track_media(path, profiles, store)
    query = {"path": str(path), "mode": mode}

    opened = api.get("/api/proxy/manifest", params=query)

    assert opened.status_code == 404, opened.text
    assert opened.headers["X-Sharecut-Error-Code"] == "source_released"
    _settle()
    assert store.downloads == []

    asked = api.get("/api/proxy/manifest", params={**query, "restore": "true"})
    _settle()
    done = api.get("/api/proxy/manifest", params=query)

    assert (asked.status_code, done.status_code) == (503, 200), done.text
    _settle()
    assert len(store.downloads) == 1


def test_a_request_behind_another_job_is_not_given_that_job_to_cancel(
    api: TestClient, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    gate = _Gate(store)

    job = api.post("/api/export/bounce", json={"path": str(path), "formats": ["wav"]})
    assert job.status_code == 200, job.text
    assert gate.reached.wait(30)
    reply = api.get("/api/audio", params=_raw_query(path))
    gate.open.set()
    _settle()

    assert reply.status_code == 503, reply.text
    assert reply.headers["Retry-After"] == "2"
    assert JOB_HEADER not in reply.headers


@pytest.fixture
def freed_video(
    episode: ProjectWorkspace,
    host: ByoProfileStore,
    store: MemStore,
    profiles: ByoProfileStore,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(video_render, "_default_runner", _Muxed(episode))
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: _PROBE)
    made = load_project(episode.path)
    made.storage = ProjectStorage(
        mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
    )
    save_project(made, episode.path)
    _sync(episode.path, profiles, store)
    assert _release(episode.path, profiles, store).wire()["released"] == 1
    return episode.path


@pytest.mark.parametrize(
    "request_",
    [VideoExportRequest(), VideoExportRequest(clip=SocialClipRequest("best", 1.0, 3.0))],
    ids=["episode", "social clip"],
)
def test_a_video_export_job_restores_the_freed_original_first(
    request_: VideoExportRequest, freed_video: Path, store: MemStore
) -> None:
    manager = shared_job_manager()

    job = manager.start_video_export(freed_video, request_)
    manager.wait(job, timeout=60)

    assert job.status == "ok", job.message
    assert len(store.downloads) == 1
    assert (freed_video.parent / "raw" / "lead.wav").is_file()


def test_the_video_handoff_route_restores_the_freed_original_first(
    freed_video: Path, store: MemStore
) -> None:
    url = "/api/video/export/handoff"
    with TestClient(create_app(served_project=freed_video)) as client:
        first = client.post(url, json={"fmt": "otio"})
        _settle()
        done = client.post(url, json={"fmt": "otio"})

    assert first.headers.get("X-Sharecut-Error-Code") == "source_restoring", first.text
    assert done.status_code == 200, done.text
    assert len(store.downloads) == 1


def _manifest_url(token: str) -> str:
    return f"/api/review/{token}/daw/proxy/manifest"


def test_a_guest_proxy_manifest_fetches_only_when_the_guest_asks_to_play(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    url = _manifest_url(_share_token(freed[0], sample_wav))

    opened = api.get(url)

    assert opened.status_code == 404, opened.text
    assert opened.headers["X-Sharecut-Error-Code"] == "source_released"
    _untouched(freed, store)

    asked = api.get(url, params={"restore": "true"})
    _settle()
    done = api.get(url)

    assert (asked.status_code, done.status_code) == (503, 200), done.text
    assert asked.headers["X-Sharecut-Error-Code"] == "source_restoring"
    assert asked.headers["Retry-After"] == "2"
    assert JOB_HEADER not in asked.headers
    assert asked.json()["detail"] == SourceRestoringError("x").guest_message()
    _restored(freed, store)


def test_a_guest_play_does_not_restart_a_restore_the_host_cancelled(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path, original, _ = freed
    url = _manifest_url(_share_token(path, sample_wav))
    gate = _Gate(store)

    assert api.get(url, params={"restore": "true"}).status_code == 503
    assert gate.reached.wait(30)
    assert shared_job_manager().cancel() is not None
    gate.open.set()
    _settle()
    again = api.get(url, params={"restore": "true"})

    assert again.status_code == 404, again.text
    assert again.headers["X-Sharecut-Error-Code"] == "source_released"
    assert not original.exists()


@pytest.mark.parametrize("kind", ["pinned", "paused", "no-view"])
def test_a_guest_link_that_cannot_play_the_live_edit_fetches_nothing(
    kind: str, api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = freed[0]
    token = _share_token(path, sample_wav)
    shares = ShareService(ProjectWorkspace.open(path))
    if kind == "paused":
        shares.set_paused(token, paused=True)
    else:
        version = ReviewService(shares.ws).publish(label="other")
        token = str(
            shares.create(
                review_version_id=version["id"],
                capabilities=["play"] if kind == "no-view" else ["play", "view"],
                follow_latest=kind == "no-view",
            )["token"]
        )

    reply = api.get(_manifest_url(token), params={"restore": "true"})

    assert reply.status_code != 503, reply.text
    _untouched(freed, store)


def test_a_pinned_guest_link_plays_its_published_mp3_with_the_originals_freed(
    api: TestClient, freed: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = freed[0]
    _share_token(path, sample_wav)
    ws = ProjectWorkspace.open(path)
    version = ReviewService(ws).publish(label="pinned")
    token = ShareService(ws).create(
        review_version_id=version["id"], capabilities=["play", "view"], follow_latest=False
    )["token"]

    played = api.get(f"/api/review/{token}/audio", follow_redirects=False)

    assert played.status_code in (200, 302), played.text
    served = played.headers.get("location") or played.headers["content-type"]
    assert "mp3" in served or "mpeg" in served, served
    _untouched(freed, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("job", [False, True])
async def test_an_agent_run_restores_originals_before_checking_edited_transcripts(
    freed: Freed, store: MemStore, monkeypatch: pytest.MonkeyPatch, job: bool, changed: bool
) -> None:
    path, _, _ = freed
    made = load_project(path)
    made.tracks[0].media.path = "raw/orig.wav"
    words = [TranscriptWord(text="HAND", start=0.1, end=0.3)]
    made.transcripts = [
        Transcript(
            track_id="host",
            words=words,
            user_edited=True,
            audio_sha256="0" * 64 if changed else None,
        )
    ]
    save_project(made)
    monkeypatch.setattr(registry, "require_model", lambda *a, **k: None)
    monkeypatch.setattr(jobs_manager, "_SHARED_JOBS", None)
    if job:
        shared_job_manager(reset=True, studio_host=True)

    with without_actor():
        async with Client(mcp_server.mcp, client_info=Implementation(name="x", version="1")) as c:
            reply = await c.call_tool(
                "pipeline_run", {"project_path": str(path), "only_step": "transcribe_tracks"}
            )

    assert not reply.is_error, reply.content[0].text
    held = json.loads(reply.content[0].text)
    assert held["status"] == "pending_host_approval"
    assert store.downloads == [] and _released(path)

    manager = shared_job_manager() if job else shared_job_manager(reset=True, studio_host=True)
    item = held["proposal_ids"][0]
    svc = DocumentSyncService.open(path)
    assert host_command(svc, "ApproveEdits", ids=[item])["held"][0]["code"] == "running"
    run = manager.get_job()
    assert run is not None
    manager.wait(run, timeout=60)

    _restored(freed, store)
    assert load_project(path).transcripts[0].words[0].text == "HAND"
    pending = [e.id for e in held_items(DocumentSyncService.open(path))]
    if changed:
        assert (run.status, run.error_code) == ("error", "actor_not_permitted")
        assert pending == [item] and run.steps == []
    else:
        assert run.status == "ok", run.error
        assert pending == [] and run.result_steps


def _extract_bed(path: Path) -> Any:
    return submit_host_command_result(path, "ExtractRoomToneBed", {"track_id": "host"})


def _undo_rerender_command(path: Path) -> Any:
    result = runner.invoke(app, ["undo", "--rerender", "--project", str(path)])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("command", [_extract_bed, _undo_rerender_command])
def test_a_command_during_a_running_restore_waits_without_holding_the_project(
    command: Callable[[Path], Any], freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    ClipService(ProjectWorkspace.open(path)).add_manual(track_id="host", start=0.1, end=1.0)
    downloading, go = threading.Event(), threading.Event()
    real = store.download_file

    def slow(key: str, dest: Any) -> None:
        downloading.set()
        assert go.wait(30)
        real(key, dest)

    store.download_file = slow  # type: ignore[method-assign]
    with pytest.raises(SourceRestoringError):
        restore_freed(ProjectWorkspace.open(path), wait=False)
    assert downloading.wait(30)
    done: list[BaseException | None] = []

    def run() -> None:
        try:
            with acting_as(HostPerson("cli", "test")):
                command(path)
        except BaseException as exc:
            done.append(exc)
        else:
            done.append(None)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(1)
    try:
        assert worker.is_alive()
        with ProjectWorkspace.open(path).transaction():
            pass
    finally:
        go.set()
    worker.join(30)

    assert done == [None]
    _restored(freed, store)


def test_restore_refuses_to_run_under_the_project_lock(freed: Freed, store: MemStore) -> None:
    ws = ProjectWorkspace.open(freed[0])

    with ws.transaction(), pytest.raises(RestoreUnderLockError):
        restore_freed(ws)

    _untouched(freed, store)


@pytest.mark.parametrize("command_type", ["UndoHistory", "ExtractRoomToneBed"])
def test_the_studio_command_route_answers_503_then_applies(
    command_type: str, freed: Freed, store: MemStore
) -> None:
    path = freed[0]
    ClipService(ProjectWorkspace.open(path)).add_manual(track_id="host", start=0.1, end=1.0)
    head = load_project(path).history.head_id()
    payload = (
        {"rerender": True, "expected_head_id": head}
        if command_type == "UndoHistory"
        else {"track_id": "host"}
    )
    body = {
        "type": command_type,
        "payload": payload,
        "client_id": "tab",
        "role": "viewer",
        "command_id": "once",
        "client_seq": 1,
    }
    with TestClient(create_app(served_project=path)) as client:
        first = client.post("/api/document/command", params={"path": str(path)}, json=body)
        assert load_project(path).history.head_id() == head
        _settle()
        done = client.post("/api/document/command", params={"path": str(path)}, json=body)

    assert first.status_code == 503, first.text
    assert first.headers["X-Sharecut-Error-Code"] == "source_restoring"
    assert done.status_code == 200, done.text
    _restored(freed, store)


def test_a_split_plan_records_the_recording_it_fetched(
    freed: Freed, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = freed[0]
    made = load_project(path)
    made.tracks[0].media.path = "raw/orig.wav"
    save_project(made)
    monkeypatch.setattr(
        SpeakerService,
        "attribute_split",
        lambda self, *a, **k: (
            restore_freed(self.ws),
            (
                ["a", "b"],
                SplitMediaIdentity.capture(self.ws.project.tracks[0].media),
                SimpleNamespace(backend="fake"),
            ),
        )[1],
    )
    monkeypatch.setattr(speaker_plans, "SplitPlan", lambda **fields: fields)

    plan = SpeakerPlanService(ProjectWorkspace.open(path)).split_plan("host", speaker_count=2)

    assert plan["recording"] is not None
    _restored(freed, store)


def test_join_quality_reads_a_recording_linked_from_outside_the_project(
    tmp_path: Path, sample_wav: Path
) -> None:
    path = Path(mcp_server.episode_create(str(tmp_path / "linked")))
    mcp_server.track_add(str(path), "host", str(sample_wav), role="dialogue")
    linked = path.parent / load_project(path).tracks[0].media.path
    linked.unlink()
    linked.symlink_to(sample_wav)

    result = runner.invoke(
        app, ["edit", "join-quality", "--track", "host", "--join", "1.0", "--project", str(path)]
    )

    assert result.exit_code == 0, result.output
