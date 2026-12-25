"""The Storage sheet's routes: who may call them, what they refuse, and that no key leaks."""

from __future__ import annotations

import json
import logging
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_storage_connect import ProbeStore
from tests.test_storage_restore import ALPHA, BRAVO, _make

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.models.storage import StorageTarget
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.jobs import restore_job
from podcast_mcp.services.media import (
    storage_connect,
    storage_modes,
    storage_release,
    storage_restore,
    storage_sync,
)
from podcast_mcp.services.media.storage_profiles import ByoCredentials, ByoProfile, ByoProfileStore
from podcast_mcp.services.record.service import claim_connection, record_hub_key
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID

SENTINEL_ID = "AKIA-SENTINEL-ID-6124"
SENTINEL = "sentinel-secret-6124-do-not-echo"
SENTINELS = (SENTINEL_ID, SENTINEL)

BUCKET = {
    "name": "studio",
    "endpoint_url": "https://s3.example.test",
    "region": "auto",
    "bucket": "media",
    "access_key_id": SENTINEL_ID,
    "secret_access_key": SENTINEL,
}


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ProbeStore:
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(tmp_path / "config"))
    store = ProbeStore()
    for module in (storage_sync, storage_restore, storage_release, storage_connect):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config, **_kw: store)
    return store


@pytest.fixture
def project(tmp_workspace: Path) -> Path:
    return _make(tmp_workspace, {"a.wav": ALPHA, "b.wav": BRAVO}, hybrid=False)


@pytest.fixture
def app(project: Path, cloud: ProbeStore) -> Any:
    return create_app(served_project=project)


@pytest.fixture
def client(app: Any) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 1234))


def _panel(client: TestClient, project: Path) -> Any:
    response = client.get("/api/project/storage", params={"path": str(project)})
    assert response.status_code == 200, response.text
    return response.json()


def _wait(app: Any, job_id: str) -> Any:
    jobs = app.state.jobs
    return jobs.wait(jobs.get_job(job_id), timeout=10)


def test_a_new_user_connects_switches_copies_and_gets_originals_back(
    app: Any,
    client: TestClient,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    seen: list[str] = []

    def keep(response: Any) -> Any:
        seen.append(response.text + json.dumps(dict(response.headers)))
        return response

    first = _panel(client, project)
    assert (first["status"]["stored_mode"], first["buckets"], first["job"]) == ("local", [], None)
    assert first["can_manage_keys"] is True

    saved = keep(client.post("/api/storage/buckets", json=BUCKET))
    assert saved.json() == {"name": "studio", "has_key": True}
    assert saved.headers["cache-control"] == "no-store"
    body = {"path": str(project), "mode": "hybrid", "byo_profile": "studio"}
    assert keep(client.post("/api/project/storage/mode", json=body)).json()["changed"] is True

    copy = keep(client.post("/api/project/storage/copy", json={"path": str(project)}))
    assert copy.status_code == 202
    job = _wait(app, copy.json()["job_id"])
    assert job.message == "Copied 2 originals."
    panel = keep(client.get("/api/project/storage", params={"path": str(project)})).json()
    assert panel["status"]["files"]["copied"]["count"] == 2
    assert panel["buckets"][0]["has_key"] is True

    original = load_project(project).workspace_path() / "raw" / "a.wav"
    original.unlink()
    assert _panel(client, project)["status"]["files"]["cloud_only"]["count"] == 1
    fetch = client.post("/api/project/storage/fetch", json={"path": str(project)})
    assert fetch.status_code == 202
    assert _wait(app, fetch.json()["job_id"]).message == "Originals are back on this computer"
    assert original.read_bytes() == ALPHA

    keep(client.post("/api/storage/buckets/studio/check"))
    keep(client.get("/api/pipeline/status"))
    snapshots = repr(app.state.jobs.recent_snapshots())
    everything = "".join(seen) + caplog.text + snapshots + project.read_text()
    for secret in SENTINELS:
        assert secret not in everything
    assert "s3.example.test" not in snapshots

    bundle = client.post("/api/diagnostics/bundle", json={"path": str(project)})
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(bundle.json()["path"]) as archive:
        packed = b"".join(archive.read(name) for name in archive.namelist())
    for secret in SENTINELS:
        assert secret not in bundle.text
        assert secret.encode() not in packed


def test_no_refusal_echoes_the_key(
    client: TestClient,
    project: Path,
    cloud: ProbeStore,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cloud.fail = "write"
    failed = client.post("/api/storage/buckets", json=BUCKET)
    assert (failed.status_code, failed.headers["x-sharecut-error-code"]) == (
        409,
        "storage_check_failed",
    )
    invalid = client.post("/api/storage/buckets", json={**BUCKET, "endpoint_url": "nope"})
    extra = client.post("/api/storage/buckets", json={**BUCKET, "region": ["x"]})
    assert invalid.status_code == extra.status_code == 422

    def explode(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("podcast_mcp.gui.routes.storage.connect_profile", explode)
    crashed = TestClient(client.app, client=("127.0.0.1", 1), raise_server_exceptions=False).post(
        "/api/storage/buckets", json=BUCKET
    )
    assert crashed.status_code == 500
    everything = failed.text + invalid.text + extra.text + crashed.text + caplog.text
    for secret in SENTINELS:
        assert secret not in everything
    assert ByoProfileStore().list() == []


def test_a_lan_browser_reads_the_sheet_but_may_not_touch_keys(
    app: Any, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "lan-token")
    lan = TestClient(app, client=("192.168.1.20", 5000), headers={"X-Podcast-Token": "lan-token"})

    assert _panel(lan, project)["can_manage_keys"] is False
    for response in (
        lan.post("/api/storage/buckets", json=BUCKET),
        lan.delete("/api/storage/buckets/studio", params={"path": str(project)}),
    ):
        assert response.status_code == 403
        assert response.headers["x-sharecut-error-code"] == "storage_keys_local_only"
    assert ByoProfileStore().list() == []


ROUTES = [
    ("get", "/api/project/storage?path={p}", None),
    ("post", "/api/project/storage/mode", {"mode": "local"}),
    ("post", "/api/project/storage/copy", {}),
    ("post", "/api/project/storage/fetch", {}),
    ("post", "/api/project/storage/free", {}),
    ("post", "/api/storage/buckets", BUCKET),
    ("delete", "/api/storage/buckets/studio?path={p}", None),
    ("post", "/api/storage/buckets/studio/check", None),
]


@pytest.mark.parametrize(("method", "url", "body"), ROUTES)
def test_a_relayed_request_is_refused_on_every_route(
    client: TestClient, project: Path, method: str, url: str, body: Any
) -> None:
    ByoProfileStore().add(
        ByoProfile("studio", "https://s3.example.test", "auto", "media"),
        ByoCredentials(SENTINEL_ID, SENTINEL),
    )
    extra = {} if body is None else {"json": {"path": str(project), **body}}

    response = client.request(
        method, url.format(p=project), headers={"X-Sharecut-Relayed": "1"}, **extra
    )

    assert response.status_code == 403
    assert ByoProfileStore().get("studio") is not None


def test_a_held_bucket_names_the_episodes_and_is_not_removed(
    client: TestClient, project: Path, cloud: ProbeStore
) -> None:
    _connected(client, project)
    storage_sync.sync_project(str(project))
    storage_release.release_local(str(project), apply=True)

    refused = _remove(client, project)

    assert refused.status_code == 409
    assert refused.headers["x-sharecut-error-code"] == "storage_released_sources"
    assert refused.json()["detail"]["projects"] == [project.parent.name]
    assert (
        client.delete("/api/storage/buckets/nope", params={"path": str(project)}).status_code == 404
    )


class HeldUpload(ProbeStore):
    """Holds a real upload (not the connect probe) until ``release`` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    def upload_file(self, local_path: Path, object_key: str, **kwargs: Any) -> None:
        if not object_key.startswith("sharecut-probe/"):
            self.started.set()
            self.release.wait(10)
        super().upload_file(local_path, object_key, **kwargs)


def _connected(client: TestClient, project: Path) -> None:
    """A connected episode, set up outside the mode route so Studio starts no copy of its own."""
    assert client.post("/api/storage/buckets", json=BUCKET).status_code == 200
    storage_modes.set_mode(
        str(project),
        storage_modes.parse_mode("hybrid"),
        target=StorageTarget.BYO,
        byo_profile="studio",
        apply=True,
    )


def _remove(client: TestClient, project: Path) -> Any:
    return client.delete("/api/storage/buckets/studio", params={"path": str(project)})


def test_a_bucket_is_not_removed_while_a_copy_runs(
    app: Any, client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldUpload()
    for module in (storage_sync, storage_connect):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config, **_kw: held)
    _connected(client, project)
    copy = client.post("/api/project/storage/copy", json={"path": str(project)})
    assert held.started.wait(10)

    refused = _remove(client, project)
    held.release.set()
    _wait(app, copy.json()["job_id"])

    assert refused.status_code == 409, refused.text
    assert refused.headers["x-sharecut-error-code"] == "storage_job_running"
    assert ByoProfileStore().get("studio") is not None


def test_a_bucket_with_the_only_copy_of_a_missing_original_is_not_removed(
    app: Any, client: TestClient, project: Path
) -> None:
    _connected(client, project)
    copy = client.post("/api/project/storage/copy", json={"path": str(project)})
    _wait(app, copy.json()["job_id"])
    (load_project(project).workspace_path() / "raw" / "a.wav").unlink()

    refused = _remove(client, project)

    assert refused.status_code == 409, refused.text
    assert refused.headers["x-sharecut-error-code"] == "storage_released_sources"
    assert refused.json()["detail"]["projects"] == [project.parent.name]
    assert ByoProfileStore().get("studio") is not None


def test_a_copy_of_another_episode_is_named(
    app: Any,
    client: TestClient,
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = HeldUpload()
    for module in (storage_sync, storage_connect):
        monkeypatch.setattr(module, "ObjectStoreClient", lambda _config, **_kw: held)
    _connected(client, project)
    elsewhere = tmp_path / "second"
    elsewhere.mkdir()
    other = _make(elsewhere, {"c.wav": ALPHA})
    running = app.state.jobs.start_copy(other)
    assert held.started.wait(10)

    panel = _panel(client, project)
    copy = client.post("/api/project/storage/copy", json={"path": str(project)})
    removal = _remove(client, project)
    held.release.set()
    app.state.jobs.wait(running, timeout=10)

    assert panel["other_copy"] == other.parent.name
    for response in (copy, removal):
        assert response.status_code == 409, response.text
        assert response.headers["x-sharecut-error-code"] == "storage_copy_elsewhere"
        assert response.json()["detail"]["projects"] == [other.parent.name]


def test_the_panel_holds_copy_only_while_the_room_is_in_use(
    client: TestClient, project: Path
) -> None:
    ShareService(ProjectWorkspace.open(project)).create_record_room()
    hub = record_hub_key(load_project(project))
    # The host's own Studio tab joins the room as soon as a link exists.
    claim_connection(HOST_PARTICIPANT_ID, "host-1", hub_key=hub)
    assert _panel(client, project)["recording_open"] is False

    claim_connection("p_guest", "conn-1", hub_key=hub)
    assert _panel(client, project)["recording_open"] is True


def test_get_originals_back_joining_a_narrower_fetch_still_gets_everything(
    app: Any, client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connected(client, project)
    copy = client.post("/api/project/storage/copy", json={"path": str(project)})
    _wait(app, copy.json()["job_id"])
    root = load_project(project).workspace_path()
    (root / "raw" / "a.wav").unlink()
    started, release = threading.Event(), threading.Event()
    real = restore_job.run_restore_job

    def held(ws: Any, cancel_check: Any, *, everything: bool = False) -> None:
        started.set()
        release.wait(10)
        real(ws, cancel_check, everything=everything)

    monkeypatch.setattr(restore_job, "run_restore_job", held)
    narrow = app.state.jobs.start_restore(project)
    assert started.wait(10)

    joined = client.post("/api/project/storage/fetch", json={"path": str(project)})
    release.set()
    job = _wait(app, narrow)

    assert joined.json()["job_id"] == narrow
    assert (root / "raw" / "a.wav").read_bytes() == ALPHA
    assert job.result == {"remaining": 0}
