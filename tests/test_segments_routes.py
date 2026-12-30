"""``/api/segments`` over HTTP: adapters on the segment library, host only."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import segments as segments_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Clip, EpisodeProject, Track, save_project
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.project.io import RETIRED_PROJECT_FILENAME
from podcast_mcp.segments import store as store_module
from podcast_mcp.segments.model import SEGMENT_JSON
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util import fingerprint, hashing
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from segment_helpers import make_segment_dir

CODE = "X-Sharecut-Error-Code"


@pytest.fixture(autouse=True)
def _config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "config"
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(config))
    return config


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(), client=("127.0.0.1", 50000))


@pytest.fixture
def project(tmp_workspace: Path, sample_wav: Path) -> Path:
    raw = tmp_workspace / "raw"
    raw.mkdir()
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    episode = EpisodeProject.create("episode", str(tmp_workspace))
    episode.ensure_dirs()
    episode.tracks = [Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav"))]
    episode.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=1.0, timeline_start=2.0),
        Clip(id="c2", track_id="host", source_start=1.0, source_end=2.0, timeline_start=4.0),
    ]
    return save_project(episode)


def _add(tmp_path: Path, *, name: str = "Warm Intro", audio: bytes = b"fLaC-one") -> str:
    return SegmentStore().add(make_segment_dir(tmp_path / "source", name=name, audio=audio)).id


def _two_clip_segment(tmp_path: Path, second: bytes) -> str:
    folder = make_segment_dir(tmp_path / "source")
    (folder / "clip-02.flac").write_bytes(second)
    data = json.loads((folder / SEGMENT_JSON).read_text(encoding="utf-8"))
    data["clips"].append({"audio": "clip-02.flac", "offset_sec": 2.0, "duration_sec": 2.0})
    data["media"]["clip-02.flac"] = {
        "sha256": hashlib.sha256(second).hexdigest(),
        "bytes": len(second),
    }
    (folder / SEGMENT_JSON).write_text(json.dumps(data), encoding="utf-8")
    return SegmentStore().add(folder).id


def test_list_is_empty_without_a_library(client: TestClient) -> None:
    res = client.get("/api/segments")
    assert res.status_code == 200
    assert res.json() == []


def test_list_shows_versions_of_one_id(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    assert _add(tmp_path, audio=b"fLaC-two") == segment_id
    rows = client.get("/api/segments").json()
    assert len(rows) == 1
    assert rows[0]["id"] == segment_id and rows[0]["versions"] == [1, 2]
    assert rows[0]["version"] == 2


def test_list_reports_a_damaged_segment(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    (SegmentStore().path(segment_id) / "clip-01.flac").write_bytes(b"fLaC-onX")
    rows = client.get("/api/segments").json()
    assert rows[0]["id"] == segment_id and rows[0]["damaged"] is True
    assert rows[0]["code"] == "segment_hash_mismatch"


def test_a_list_reads_the_audio_once(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment_id = _add(tmp_path)
    read: list[Path] = []
    monkeypatch.setattr(
        fingerprint, "sha256_file", lambda path: read.append(path) or hashing.sha256_file(path)
    )
    for _ in range(3):
        assert client.get("/api/segments").json()[0]["id"] == segment_id
    assert len(read) <= 1


def test_show_and_unknown(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    shown = client.get(f"/api/segments/{segment_id}")
    assert shown.status_code == 200
    assert shown.json()["name"] == "Warm Intro" and shown.json()["versions"] == [1]
    missing = client.get("/api/segments/nope-aaaaaaaa")
    assert missing.status_code == 404
    assert missing.headers[CODE] == "segment_unknown"


def test_audio_bytes(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    res = client.get(f"/api/segments/{segment_id}/audio")
    assert res.status_code == 200
    assert res.content == b"fLaC-one"
    assert res.headers["content-type"] == "audio/flac"
    assert res.headers["cache-control"] == "no-store"


def test_audio_picks_a_version(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    _add(tmp_path, audio=b"fLaC-two")
    assert client.get(f"/api/segments/{segment_id}/audio?version=1").content == b"fLaC-one"
    assert client.get(f"/api/segments/{segment_id}/audio").content == b"fLaC-two"


def test_audio_refusals(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    base = f"/api/segments/{segment_id}/audio"
    out = client.get(f"{base}?clip=1")
    assert out.status_code == 404 and out.headers[CODE] == "segment_unknown"
    version = client.get(f"{base}?version=9")
    assert version.status_code == 404 and version.headers[CODE] == "segment_unknown"
    assert client.get(f"{base}?version=0").status_code == 422
    assert client.get(f"{base}?clip=-1").status_code == 422
    unknown = client.get("/api/segments/nope-aaaaaaaa/audio")
    assert unknown.status_code == 404 and unknown.headers[CODE] == "segment_unknown"


def test_audio_of_changed_media_is_a_400(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    (SegmentStore().path(segment_id) / "clip-01.flac").write_bytes(b"fLaC-onX")
    res = client.get(f"/api/segments/{segment_id}/audio")
    assert res.status_code == 400 and res.headers[CODE] == "segment_hash_mismatch"


def test_save_by_clips_then_unchanged(client: TestClient, project: Path) -> None:
    body = {"path": str(project), "name": "Warm Intro", "clip_ids": ["c1", "c2"]}
    first = client.post("/api/segments", json=body)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "added" and first.json()["version"] == 1
    again = client.post("/api/segments", json=body)
    assert again.status_code == 200 and again.json()["status"] == "unchanged"
    rows = client.get("/api/segments").json()
    assert len(rows) == 1 and rows[0]["id"] == first.json()["id"]


def test_save_by_range_with_kind(client: TestClient, project: Path) -> None:
    res = client.post(
        "/api/segments",
        json={"path": str(project), "name": "Ad", "time_range": "0:00-0:05", "kind": "sponsor"},
    )
    assert res.status_code == 200, res.text
    assert client.get(f"/api/segments/{res.json()['id']}").json()["kind"] == "sponsor"


@pytest.mark.parametrize(
    ("extra", "code", "status"),
    [
        ({}, "segment_selection_invalid", 400),
        ({"clip_ids": ["c1"], "kind": "jingle"}, "segment_kind_invalid", 400),
        ({"time_range": "banana"}, "segment_range_invalid", 400),
        ({"clip_ids": ["nope"]}, "segment_clip_unknown", 400),
        ({"clip_ids": ["c1"], "name": "   "}, "segment_name_invalid", 422),
        ({"clip_ids": ["c1"], "name": "Warm\x00Intro"}, "segment_name_invalid", 422),
    ],
)
def test_save_errors_carry_the_service_code(
    client: TestClient, project: Path, extra: dict[str, object], code: str, status: int
) -> None:
    body: dict[str, object] = {"path": str(project), "name": "Warm Intro", **extra}
    res = client.post("/api/segments", json=body)
    assert res.status_code == status, res.text
    assert res.headers[CODE] == code
    assert client.get("/api/segments").json() == []


def test_save_of_a_missing_project_is_404(client: TestClient, tmp_path: Path) -> None:
    res = client.post(
        "/api/segments",
        json={"path": str(tmp_path / "nope.sharecut"), "name": "A", "clip_ids": ["c1"]},
    )
    assert res.status_code == 404


def test_remove_then_remove_again(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    gone = client.delete(f"/api/segments/{segment_id}")
    assert gone.status_code == 200 and gone.json() == {"removed": segment_id}
    assert client.get("/api/segments").json() == []
    again = client.delete(f"/api/segments/{segment_id}")
    assert again.status_code == 404 and again.headers[CODE] == "segment_unknown"


@pytest.mark.parametrize(
    ("code", "status"),
    [("segment_busy", 409), ("segment_no_room", 507), ("segment_write_failed", 500)],
)
def test_library_failures_map_to_their_status(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, status: int
) -> None:
    segment_id = _add(tmp_path)

    def failing(self: object, _id: str) -> None:
        raise CodedValueError("refused", code=code)

    monkeypatch.setattr(store_module.SegmentStore, "remove", failing)
    res = client.delete(f"/api/segments/{segment_id}")
    assert res.status_code == status and res.headers[CODE] == code


def test_a_foreign_origin_is_refused(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    evil = {"Origin": "https://evil.example"}
    assert client.get("/api/segments", headers=evil).status_code == 403
    assert client.get(f"/api/segments/{segment_id}/audio", headers=evil).status_code == 403
    assert client.delete(f"/api/segments/{segment_id}", headers=evil).status_code == 403
    assert SegmentStore().versions(segment_id) == [1]


def test_a_relayed_request_is_refused(tmp_path: Path) -> None:
    segment_id = _add(tmp_path)
    relayed = TestClient(
        create_app(), client=("127.0.0.1", 50000), headers={RELAYED_REQUEST_HEADER: "1"}
    )
    assert relayed.get("/api/segments").status_code in (401, 403)
    assert relayed.get(f"/api/segments/{segment_id}").status_code in (401, 403)
    assert relayed.delete(f"/api/segments/{segment_id}").status_code in (401, 403)
    assert relayed.post("/api/segments", json={"path": "p", "name": "n"}).status_code in (401, 403)
    assert SegmentStore().versions(segment_id) == [1]


@pytest.mark.parametrize(
    "segment_id",
    ["..%2F..%2Fsecret", "%2E%2E", "..%5Csecret", "%2Fetc%2Fpasswd", "a%00b"],
)
def test_traversal_ids_are_404_and_serve_nothing(
    client: TestClient, tmp_path: Path, segment_id: str
) -> None:
    secret = tmp_path / "config" / "secret.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(b"top-secret")
    _add(tmp_path)
    for suffix in ("", "/audio"):
        res = client.get(f"/api/segments/{segment_id}{suffix}")
        assert res.status_code in (404, 400), res.status_code
        assert b"top-secret" not in res.content
    assert client.delete(f"/api/segments/{segment_id}").status_code in (404, 400)
    assert secret.exists()


def test_audio_serves_the_clip_asked_for(client: TestClient, tmp_path: Path) -> None:
    segment_id = _two_clip_segment(tmp_path, b"fLaC-two")
    base = f"/api/segments/{segment_id}/audio"
    assert client.get(base).content == b"fLaC-one"
    assert client.get(f"{base}?clip=1").content == b"fLaC-two"
    assert client.get(f"{base}?clip=2").status_code == 404


def test_save_pins_the_served_project(client: TestClient, project: Path) -> None:
    assert client.app.state.served_project is None
    res = client.post(
        "/api/segments", json={"path": str(project), "name": "Pin", "clip_ids": ["c1"]}
    )
    assert res.status_code == 200, res.text
    assert client.app.state.served_project == project.resolve()


def test_save_does_not_rename_a_retired_entry_file(
    client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[bool] = []
    real_open = ProjectWorkspace.open.__func__  # type: ignore[attr-defined]

    def spy(cls: type[ProjectWorkspace], path: Path | str, *, adopt: bool = True, **kw: object):
        opened.append(adopt)
        return real_open(cls, path, adopt=adopt, **kw)

    monkeypatch.setattr(ProjectWorkspace, "open", classmethod(spy))
    monkeypatch.setattr(segments_routes, "pin_served_if_allowed", lambda *_: None)
    retired = project.with_name(RETIRED_PROJECT_FILENAME)
    project.rename(retired)
    res = client.post(
        "/api/segments", json={"path": str(retired), "name": "Old", "clip_ids": ["c1"]}
    )
    assert res.status_code == 200, res.text
    assert opened == [False]
    assert retired.exists() and not project.exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="platform has no symlinks")
def test_audio_refuses_a_symlinked_media_file(client: TestClient, tmp_path: Path) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    clip = SegmentStore().path(segment_id) / "clip-01.flac"
    real = tmp_path / "elsewhere.flac"
    real.write_bytes(b"fLaC-one")
    clip.unlink()
    clip.symlink_to(real)
    res = client.get(f"/api/segments/{segment_id}/audio")
    assert res.status_code == 400 and res.headers[CODE] == "segment_hash_mismatch"


def test_audio_racing_removal_before_open_returns_404(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    real_get = SegmentStore.get

    def remove_clip_after_get(
        self: SegmentStore, seg_id: str, version: int | None = None
    ) -> object:
        segment = real_get(self, seg_id, version)
        (self.path(seg_id, segment.version) / segment.clips[0].audio).unlink()
        return segment

    monkeypatch.setattr(SegmentStore, "get", remove_clip_after_get)
    res = client.get(f"/api/segments/{segment_id}/audio")
    assert (res.status_code, res.headers[CODE]) == (404, "segment_unknown")


def test_audio_enospc_in_clip_response_returns_507_and_cleans_temp(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment_id = _add(tmp_path, audio=b"fLaC-one")
    scratch = tmp_path / "clip-tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    def full(_src: object, _dst: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", full)
    res = client.get(f"/api/segments/{segment_id}/audio")
    assert (res.status_code, res.headers[CODE]) == (507, "segment_no_room")
    assert list(scratch.iterdir()) == []
