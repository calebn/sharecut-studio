"""The exported-files listing and download, on the host and Editor routes."""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.testclient import TestClient
from tests.polling import wait_for

from podcast_mcp.engines.heard_audio import heard_spans
from podcast_mcp.export.chapters import render_chapters_json
from podcast_mcp.export.held_audio import record_held_audio
from podcast_mcp.export.names import MAX_EXPORT_STEM_BYTES, caption_file_name, sanitize_export_stem
from podcast_mcp.export.render_record import write_export_render
from podcast_mcp.gui.host_reveal import reveal_in_file_manager
from podcast_mcp.gui.routes import export_files as export_files_routes
from podcast_mcp.gui.routes import export_ticket, review_editor
from podcast_mcp.gui.routes.bundle_files import BUNDLE_FILE_TYPES
from podcast_mcp.gui.routes.share_common import audio_slot
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    ChapterMarker,
    EpisodeProject,
    ReviewMixVersion,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import (
    ExportedFile,
    ExportFilesService,
    ServedFile,
    TranscriptService,
    plan_archive,
)
from podcast_mcp.services.document import export_files as export_files_module
from podcast_mcp.services.document.export_files import ExportedFileKind
from podcast_mcp.services.jobs import Job
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util.coded_error import CodedFileNotFoundError
from podcast_mcp.util.export_marker import export_marker
from podcast_mcp.util.host_platform import GENERIC_POSIX, IOS, LINUX, MACOS, WINDOWS
from podcast_mcp.util.project_state import render_lock
from podcast_mcp.util.zip_stream import ZipMemberChanged, stored_zip_length

CODE = "x-sharecut-error-code"
GUEST = "/api/review/{token}/daw/export/files"
GONE = "That file is no longer there. Refresh to see what is available."
RUNNING = "Exporting now. Download when it finishes."
MP3 = b"mp3-bytes-" * 100
WAV = bytes(range(256)) * 40


def _chapters() -> list[ChapterMarker]:
    return [ChapterMarker(time=0.0, title="Cold open"), ChapterMarker(time=61.5, title="Main")]


@pytest.fixture
def ws(tmp_workspace: Path) -> ProjectWorkspace:
    created = EpisodeProject.create("test_episode", str(tmp_workspace))
    created.ensure_dirs()
    minimal_project = save_project(created)
    proj = load_project(minimal_project)
    proj.chapters = _chapters()
    proj.review.versions = [
        ReviewMixVersion(
            id="files-version",
            label="Files",
            created_at="2026-01-01T00:00:00Z",
            audio_relpath="artifacts/review/files-version/mix.wav",
        )
    ]
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=w, start=i * 0.5, end=i * 0.5 + 0.4)
                for i, w in enumerate(["Hello", "there."])
            ],
        )
    ]
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


@pytest.fixture
def folder(ws: ProjectWorkspace) -> Path:
    export = ws.project.export_dir()
    stem = sanitize_export_stem(ws.project.name)
    export.mkdir(parents=True, exist_ok=True)
    (export / f"{stem}.wav").write_bytes(WAV)
    (export / f"{stem}.mp3").write_bytes(MP3)
    (export / f"{stem}.chapters.json").write_text(
        render_chapters_json(_chapters()), encoding="utf-8"
    )
    (export / "notes.txt").write_text("not an export", encoding="utf-8")
    (export / f"{stem}.json").write_text("{}", encoding="utf-8")
    (export / "clips").mkdir()
    (export / "clips" / "cold-open_c1.wav").write_bytes(WAV[:512])
    (export / "clips" / "cold-open_c1.json").write_text("{}", encoding="utf-8")
    (export / "bounces").mkdir()
    (export / "bounces" / "range.wav").write_bytes(WAV[:64])
    TranscriptService(ws).export(["md", "srt"])
    return export


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _ids(files: list[dict]) -> list[str]:
    return [f["id"] for f in files]


def test_the_listing_is_the_export_files_and_nothing_else(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)

    files = ExportFilesService(ws).list()

    assert [(f.id, f.kind, f.label) for f in files] == [
        (f"{stem}.mp3", "audio", "Listening file"),
        (f"{stem}.wav", "audio", "Lossless master"),
        ("clips/cold-open_c1.wav", "audio", "Clip"),
        (f"{stem}.md", "transcript", "Markdown"),
        (f"{stem}.srt", "transcript", "Captions"),
        (f"{stem}.chapters.json", "chapters", "Chapters"),
    ]
    sizes = {f.id: f.bytes for f in files}
    assert sizes[f"{stem}.mp3"] == len(MP3)
    assert sizes["clips/cold-open_c1.wav"] == 512
    assert next(f for f in files if f.id == "clips/cold-open_c1.wav").name == "cold-open_c1.wav"


def test_current_follows_what_each_writer_supports(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    assert {f.id: f.current for f in ExportFilesService(ws).list()} == {
        f"{stem}.mp3": True,
        f"{stem}.wav": True,
        "clips/cold-open_c1.wav": False,
        f"{stem}.md": True,
        f"{stem}.srt": True,
        f"{stem}.chapters.json": True,
    }

    proj = load_project(ws.path)
    proj.chapters = [ChapterMarker(time=0.0, title="Renamed")]
    proj.transcripts[0].words[0].text = "Howdy"
    save_project(proj, ws.path)
    after = {f.id: f.current for f in ExportFilesService(ProjectWorkspace.open(ws.path)).list()}

    assert after[f"{stem}.chapters.json"] is False
    assert after[f"{stem}.md"] is False
    assert after[f"{stem}.mp3"] is True


def test_a_stale_feed_file_is_listed_as_not_current(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    (folder / f"{stem}.feed.xml").write_text("<rss/>", encoding="utf-8")

    feed = next(f for f in ExportFilesService(ws).list() if f.kind == "feed")

    assert (feed.id, feed.label, feed.current) == (f"{stem}.feed.xml", "Feed file", False)


@pytest.mark.parametrize(
    "file_id", ["../notes.txt", "clips/../notes.txt", "./clips/cold-open_c1.wav"]
)
def test_an_id_is_matched_as_a_whole_never_joined_to_a_path(ws, folder, file_id) -> None:
    with pytest.raises(CodedFileNotFoundError) as refused:
        ExportFilesService(ws).open(file_id)

    assert refused.value.code == "export_file_gone"


def _bounce_ids(ws: ProjectWorkspace, **kwargs) -> list[str]:
    return [f.id for f in ExportFilesService(ws, **kwargs).list() if f.kind == "bounce"]


def test_a_host_listing_adds_the_bounces_and_skips_what_is_hidden(ws, folder) -> None:
    bounces = folder / "bounces"
    (bounces / "range.mp3").write_bytes(MP3)
    (bounces / "range.json").write_text("{}", encoding="utf-8")
    (bounces / ".range.mix.wav").write_bytes(WAV)
    (bounces / ".range.trim.wav").write_bytes(WAV)
    (bounces / f"range.4242.{'a' * 32}.partial.wav").write_bytes(WAV)
    (bounces / ".range.stems").mkdir()
    (bounces / ".range.stems" / "host.wav").write_bytes(WAV)
    (bounces / "nested").mkdir()
    (bounces / "nested" / "deep.wav").write_bytes(WAV)
    (bounces / "linked.wav").symlink_to(folder / "clips" / "cold-open_c1.wav")

    listed = ExportFilesService(ws, host_files=True).list()

    assert [(f.id, f.label, f.bytes) for f in listed if f.kind == "bounce"] == [
        ("bounces/range.mp3", "Unmastered export", len(MP3)),
        ("bounces/range.wav", "Unmastered export", 64),
    ]
    assert "bounces/range.wav" not in [f.id for f in ExportFilesService(ws).list()]


def test_the_default_service_never_lists_or_opens_a_bounce(ws, folder) -> None:
    assert _bounce_ids(ws) == []
    with pytest.raises(CodedFileNotFoundError):
        ExportFilesService(ws).open("bounces/range.wav")
    assert ExportFilesService(ws, host_files=True).open("bounces/range.wav").kind == "bounce"


@pytest.mark.parametrize(
    "file_id",
    [
        "bounces/../notes.txt",
        "bounces//range.wav",
        "./bounces/range.wav",
        "bounces/.range.trim.wav",
    ],
)
def test_a_bounce_id_is_matched_as_a_whole_never_joined(ws, folder, file_id) -> None:
    (folder / "bounces" / ".range.trim.wav").write_bytes(WAV)

    with pytest.raises(CodedFileNotFoundError) as refused:
        ExportFilesService(ws, host_files=True).open(file_id)

    assert refused.value.code == "export_file_gone"


def test_a_symlinked_bounces_folder_lists_nothing(ws, folder, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.wav").write_bytes(b"leak")
    (folder / "bounces" / "range.wav").unlink()
    (folder / "bounces").rmdir()
    (folder / "bounces").symlink_to(outside)

    assert _bounce_ids(ws, host_files=True) == []


def test_the_host_lists_and_downloads_a_bounce_with_a_ticket(ws, folder, remote) -> None:
    listed = remote.get("/api/export/files", params={"path": str(ws.path)}, headers=SESSION)
    row = next(f for f in listed.json()["files"] if f["id"] == "bounces/range.wav")
    url = "/api/export/files/bounces/range.wav"

    ticketed = remote.get(url, params={"path": str(ws.path), "ticket": row["ticket"]})
    bare = remote.get(url, params={"path": str(ws.path)})

    assert (row["kind"], row["label"], row["name"]) == ("bounce", "Unmastered export", "range.wav")
    assert (ticketed.status_code, ticketed.content) == (200, WAV[:64])
    assert ticketed.headers["content-disposition"].startswith("attachment")
    assert ticketed.headers["content-type"].startswith("audio/")
    assert bare.status_code == 403


def test_the_host_reveals_a_bounce(ws, folder, local, monkeypatch) -> None:
    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )

    res = local.post(
        "/api/export/files/reveal", json={"path": str(ws.path), "id": "bounces/range.wav"}
    )

    assert (res.status_code, res.json()) == (200, {"revealed": True})
    assert shown == [(folder / "bounces" / "range.wav").resolve()]


def test_the_host_lists_downloads_and_reveals_a_video_export(
    ws, folder, remote, local, monkeypatch
) -> None:
    (folder / "episode.mp4").write_bytes(b"video-bytes")
    (folder / "clips" / "best-hook.mp4").write_bytes(b"clip-bytes")
    (folder / "handoff.otio").write_text("{}", encoding="utf-8")
    (folder / "handoff.fcpxml").write_text("<fcpxml/>", encoding="utf-8")
    listed = remote.get("/api/export/files", params={"path": str(ws.path)}, headers=SESSION)
    rows = [f for f in listed.json()["files"] if f["kind"] == "video"]

    assert [(f["id"], f["name"], f["label"]) for f in rows] == [
        ("episode.mp4", "episode.mp4", "Video"),
        ("handoff.fcpxml", "handoff.fcpxml", "For another video editor"),
        ("handoff.otio", "handoff.otio", "For another video editor"),
        ("clips/best-hook.mp4", "best-hook.mp4", "Video clip"),
    ]
    ticketed = remote.get(
        "/api/export/files/episode.mp4", params={"path": str(ws.path), "ticket": rows[0]["ticket"]}
    )
    assert (ticketed.status_code, ticketed.content) == (200, b"video-bytes")
    assert ticketed.headers["content-disposition"].startswith("attachment")
    assert ticketed.headers["content-type"] == "video/mp4"

    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )
    revealed = local.post(
        "/api/export/files/reveal", json={"path": str(ws.path), "id": "clips/best-hook.mp4"}
    )
    assert revealed.status_code == 200
    assert shown == [(folder / "clips" / "best-hook.mp4").resolve()]


def test_a_video_export_stays_with_the_host_and_out_of_the_archive(ws, folder) -> None:
    (folder / "episode.mp4").write_bytes(b"video-bytes")
    host = ExportFilesService(ws, host_files=True)

    assert "video" not in {f.kind for f in ExportFilesService(ws).list()}
    with pytest.raises(CodedFileNotFoundError):
        ExportFilesService(ws).open("episode.mp4")
    plan = plan_archive(host.listed(), stem="x")
    assert plan is not None
    assert "episode.mp4" not in {member.name for member in plan.members}


@pytest.mark.parametrize(
    ("fmt", "aspect", "shape"),
    [("srt", "16:9", ""), ("vtt", "9:16", ", 9:16"), ("ass", "1:1", ", 1:1")],
)
def test_the_host_reveals_a_caption_file_that_the_archive_leaves_out(
    ws, folder, local, monkeypatch, fmt, aspect, shape
) -> None:
    name = caption_file_name(ws.project.name, fmt, aspect)
    (folder / name).write_text("Hello", encoding="utf-8")
    (folder / f"other captions.{fmt}").write_text("not made by an export", encoding="utf-8")
    host = ExportFilesService(ws, host_files=True)

    rows = [(row.id, row.label) for row in host.list() if row.kind == "video"]
    assert rows == [(name, f"Captions, {fmt.upper()}{shape}")]
    plan = plan_archive(host.listed(), stem="x")
    assert plan is not None
    assert name not in {member.name for member in plan.members}

    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )
    asked = {"path": str(ws.path), "id": name}
    assert local.post("/api/export/files/reveal", json=asked).status_code == 200
    assert shown == [(folder / name).resolve()]


@pytest.mark.parametrize(
    "file_id",
    [
        "../raw/cam1.mp4",
        "clips/../../raw/cam1.mp4",
        "linked.mp4",
        ".hidden.mp4",
        f"episode.4242.{'a' * 32}.partial.mp4",
    ],
)
def test_a_video_id_never_leaves_the_export_folder(ws, folder, local, file_id) -> None:
    camera = folder.parent / "raw" / "cam1.mp4"
    camera.parent.mkdir(exist_ok=True)
    camera.write_bytes(b"camera")
    (folder / "linked.mp4").symlink_to(camera)
    (folder / ".hidden.mp4").write_bytes(b"temp")
    (folder / f"episode.4242.{'a' * 32}.partial.mp4").write_bytes(b"temp")

    with pytest.raises(CodedFileNotFoundError) as refused:
        ExportFilesService(ws, host_files=True).open(file_id)
    revealed = local.post("/api/export/files/reveal", json={"path": str(ws.path), "id": file_id})

    assert refused.value.code == "export_file_gone"
    assert revealed.status_code == 404


def test_an_empty_export_folder_lists_nothing(ws) -> None:
    assert ExportFilesService(ws).list() == []


def test_the_host_lists_and_downloads_with_no_host_path(ws, folder, client) -> None:
    res = client.get("/api/export/files", params={"path": str(ws.path)})

    assert res.status_code == 200
    assert set(res.json()["files"][0]) == {
        "id",
        "name",
        "kind",
        "label",
        "bytes",
        "current",
        "format",
        "exported_at",
        "ticket",
    }
    assert str(ws.path.parent) not in res.text


def test_the_host_listing_names_the_export_folder_by_name(ws, folder, client) -> None:
    res = client.get("/api/export/files", params={"path": str(ws.path)})

    assert res.status_code == 200
    assert res.json()["folder"] == f"{ws.project.export_dir().parent.name}/export"
    assert str(ws.path.parent) not in res.text


@pytest.mark.parametrize(
    ("export_dir", "label"),
    [
        (PurePosixPath("/srv/shows/Field Notes/export"), "Field Notes/export"),
        (PurePosixPath("/export"), None),
    ],
)
def test_the_folder_label_is_slashed_and_absent_for_a_root_workspace(export_dir, label) -> None:
    from podcast_mcp.gui.routes.export_files import export_folder_label

    stub = SimpleNamespace(project=SimpleNamespace(export_dir=lambda: export_dir))

    assert export_folder_label(stub) == label


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        "master: [\n",
        "- master\n",
        'custom: !!int ""\n',
        "custom: !!bool banana\n",
        "custom: !!timestamp invalid\n",
        "mix: [invalid]\n",
        "mix: {premix_peak_ceiling_db: []}\n",
    ],
)
@pytest.mark.parametrize("variants", ["absent", "empty"])
def test_saved_audio_remains_listed_and_ticketed_when_defaults_are_invalid(
    ws, tmp_path, client, monkeypatch, invalid_yaml, variants
) -> None:
    client = TestClient(client.app, raise_server_exceptions=False)
    stem = sanitize_export_stem(ws.project.name)
    audio = ws.project.export_dir() / f"{stem}.wav"
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(WAV)
    variant_root = ws.project.export_dir() / "variants"
    if variants == "empty":
        variant_root.mkdir()
    else:
        assert not variant_root.exists()
    params = {"path": str(ws.path)}
    initial = client.get("/api/export/files", params=params)
    assert initial.status_code == 200
    row = next(item for item in initial.json()["files"] if item["id"] == audio.name)
    invalid = tmp_path / "invalid-defaults.yaml"
    invalid.write_text(invalid_yaml, encoding="utf-8")

    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(invalid))
    listed = client.get("/api/export/files", params=params)
    downloaded = client.get(
        f"/api/export/files/{audio.name}", params={**params, "ticket": row["ticket"]}
    )

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["files"]] == [audio.name]
    assert (downloaded.status_code, downloaded.content) == (200, WAV)


@pytest.mark.parametrize("invalid_yaml", ["master: [\n", "created_at: 2026-99-99\n"])
def test_saved_transcripts_remain_listed_as_not_current_when_defaults_are_invalid(
    ws, folder, client, tmp_path, monkeypatch, invalid_yaml
) -> None:
    client = TestClient(client.app, raise_server_exceptions=False)
    invalid = tmp_path / "invalid-defaults.yaml"
    invalid.write_text(invalid_yaml, encoding="utf-8")
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(invalid))

    response = client.get("/api/export/files", params={"path": str(ws.path)})

    assert response.status_code == 200
    rows = {row["id"]: row for row in response.json()["files"]}
    assert {"test_episode.md", "test_episode.srt"} <= rows.keys()
    assert rows["test_episode.md"]["current"] is False
    assert rows["test_episode.srt"]["current"] is False
    for name in ("test_episode.md", "test_episode.srt"):
        downloaded = client.get(
            f"/api/export/files/{name}",
            params={"path": str(ws.path), "ticket": rows[name]["ticket"]},
        )
        assert (downloaded.status_code, downloaded.content) == (
            200,
            (ws.project.export_dir() / name).read_bytes(),
        )


def test_transcript_renderer_runtime_errors_propagate(ws, folder, monkeypatch) -> None:
    def fail_render(*args, **kwargs):
        raise RuntimeError("renderer programming failure")

    monkeypatch.setattr(
        "podcast_mcp.services.document.transcript.render_transcript_formats", fail_render
    )

    with pytest.raises(RuntimeError, match="renderer programming failure"):
        ExportFilesService(ws).list()


@pytest.mark.parametrize(
    "file_id",
    [
        "notes.txt",
        "test_episode.json",
        "clips/cold-open_c1.json",
        "bounces/missing.wav",
        "bounces/../notes.txt",
        "bounces/.range.trim.wav",
        "clips/../notes.txt",
        "..%2fnotes.txt",
        "/etc/passwd",
        "clips",
        "missing.mp3",
    ],
)
def test_an_unlisted_id_is_a_404_on_the_host(ws, folder, client, file_id) -> None:
    res = client.get(f"/api/export/files/{file_id}", params={"path": str(ws.path)})

    assert (res.status_code, res.headers[CODE], res.json()["detail"]) == (
        404,
        "export_file_gone",
        GONE,
    )


def test_a_symlink_cannot_reach_outside_the_export_folder(ws, folder, client, tmp_path) -> None:
    stem = sanitize_export_stem(ws.project.name)
    secret = tmp_path / "secret.mp3"
    secret.write_bytes(b"secret")
    (folder / f"{stem}.mp3").unlink()
    (folder / f"{stem}.mp3").symlink_to(secret)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "leak.wav").write_bytes(b"leak")
    (folder / "clips" / "cold-open_c1.wav").unlink()
    (folder / "clips").rename(folder / "clips-real")
    (folder / "clips").symlink_to(outside)

    ids = _ids(client.get("/api/export/files", params={"path": str(ws.path)}).json()["files"])

    assert f"{stem}.mp3" not in ids and not any(i.startswith("clips/") for i in ids)
    for file_id in (f"{stem}.mp3", "clips/leak.wav"):
        res = client.get(f"/api/export/files/{file_id}", params={"path": str(ws.path)})
        assert (res.status_code, res.headers[CODE]) == (404, "export_file_gone")
        assert b"secret" not in res.content and b"leak" not in res.content


def test_a_download_is_an_attachment_with_range_and_etag(ws, folder, client) -> None:
    stem = sanitize_export_stem(ws.project.name)
    url, params = f"/api/export/files/{stem}.wav", {"path": str(ws.path)}

    full = client.get(url, params=params)

    assert full.status_code == 200 and full.content == WAV
    assert full.headers["content-disposition"] == f'attachment; filename="{stem}.wav"'
    assert full.headers["content-type"] == "audio/wav"
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["x-content-type-options"] == "nosniff"
    assert full.headers["etag"]

    part = client.get(url, params=params, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == WAV[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(WAV)}"

    again = client.get(url, params=params, headers={"If-None-Match": full.headers["etag"]})
    assert again.status_code == 304


def test_media_types_follow_the_kind(ws, folder, client) -> None:
    stem = sanitize_export_stem(ws.project.name)
    params = {"path": str(ws.path)}

    types = {
        name: client.get(f"/api/export/files/{name}", params=params).headers["content-type"]
        for name in (
            f"{stem}.mp3",
            f"{stem}.srt",
            f"{stem}.chapters.json",
            "clips/cold-open_c1.wav",
        )
    }

    assert types[f"{stem}.mp3"] == "audio/mpeg"
    assert types[f"{stem}.srt"].startswith("application/x-subrip")
    assert types[f"{stem}.chapters.json"].startswith("application/json")
    assert types["clips/cold-open_c1.wav"] == "audio/wav"


def test_a_clip_downloads_under_its_own_file_name(ws, folder, client) -> None:
    res = client.get("/api/export/files/clips/cold-open_c1.wav", params={"path": str(ws.path)})

    assert res.status_code == 200 and res.content == WAV[:512]
    assert res.headers["content-disposition"] == 'attachment; filename="cold-open_c1.wav"'


def test_the_host_routes_refuse_a_relayed_request(ws, folder, client) -> None:
    relayed = {"x-sharecut-relayed": "1"}
    params = {"path": str(ws.path)}
    stem = sanitize_export_stem(ws.project.name)

    listed = client.get("/api/export/files", params=params, headers=relayed)
    file = client.get(f"/api/export/files/{stem}.mp3", params=params, headers=relayed)

    assert (listed.status_code, file.status_code) == (403, 403)


REMOTE = ("203.0.113.9", 5000)
SESSION = {"X-Podcast-Token": "s3cret"}


@pytest.fixture
def strict(monkeypatch) -> None:
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "s3cret")


@pytest.fixture
def remote(strict) -> TestClient:
    return TestClient(create_app(), client=REMOTE)


def _tickets(client: TestClient, ws: ProjectWorkspace) -> dict[str, str]:
    res = client.get("/api/export/files", params={"path": str(ws.path)}, headers=SESSION)
    assert res.status_code == 200
    return {f["id"]: f["ticket"] for f in res.json()["files"]}


def test_a_ticket_downloads_a_file_where_no_session_token_is_sent(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    url = f"/api/export/files/{stem}.mp3"

    res = remote.get(url, params={"path": str(ws.path), "ticket": ticket})
    bare = remote.get(url, params={"path": str(ws.path)})

    assert (res.status_code, res.content) == (200, MP3)
    assert res.headers["content-disposition"].startswith("attachment")
    assert bare.status_code == 403
    assert remote.head(url, params={"path": str(ws.path), "ticket": "junk"}).status_code == 403


def test_a_ticket_opens_only_its_own_file(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    tickets = _tickets(remote, ws)

    res = remote.get(
        f"/api/export/files/{stem}.wav",
        params={"path": str(ws.path), "ticket": tickets[f"{stem}.mp3"]},
    )

    assert (res.status_code, res.headers[CODE]) == (403, "export_ticket_invalid")


def test_a_ticket_does_not_open_the_listing_or_reveal(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]

    listed = remote.get("/api/export/files", params={"path": str(ws.path), "ticket": ticket})
    revealed = remote.post(
        "/api/export/files/reveal",
        params={"ticket": ticket},
        json={"path": str(ws.path), "id": f"{stem}.mp3"},
    )

    assert (listed.status_code, revealed.status_code) == (403, 403)


def test_a_changed_signature_is_refused(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    forged = ticket[:-1] + ("0" if ticket[-1] != "0" else "1")

    res = remote.get(
        f"/api/export/files/{stem}.mp3", params={"path": str(ws.path), "ticket": forged}
    )

    assert (res.status_code, res.headers[CODE]) == (403, "export_ticket_invalid")


def test_an_expired_ticket_is_a_410(ws, folder, remote, monkeypatch) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    monkeypatch.setattr(
        export_ticket, "_now", lambda: time.time() + export_ticket.TICKET_TTL_SEC + 5
    )

    res = remote.get(
        f"/api/export/files/{stem}.mp3", params={"path": str(ws.path), "ticket": ticket}
    )

    assert (res.status_code, res.headers[CODE]) == (410, "export_ticket_expired")


def test_a_file_rewritten_after_the_listing_voids_its_ticket(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    (folder / f"{stem}.mp3").write_bytes(MP3 + b"more")

    res = remote.get(
        f"/api/export/files/{stem}.mp3", params={"path": str(ws.path), "ticket": ticket}
    )

    assert (res.status_code, res.headers[CODE]) == (410, "export_file_changed")


def test_a_ticket_is_refused_on_a_relayed_request(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]

    res = remote.get(
        f"/api/export/files/{stem}.mp3",
        params={"path": str(ws.path), "ticket": ticket},
        headers={"x-sharecut-relayed": "1"},
    )

    assert res.status_code == 403


def test_the_session_token_header_downloads_without_a_ticket_and_query_is_refused(
    ws, folder, remote
) -> None:
    stem = sanitize_export_stem(ws.project.name)
    url = f"/api/export/files/{stem}.mp3"

    query_res = remote.get(url, params={"path": str(ws.path), "token": "s3cret"})
    assert query_res.status_code == 403

    header_res = remote.get(
        url,
        params={"path": str(ws.path)},
        headers={"X-Podcast-Token": "s3cret"},
    )
    assert (header_res.status_code, header_res.content) == (200, MP3)


def test_a_ticket_lives_thirty_minutes(ws, folder, remote, monkeypatch) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    params = {"path": str(ws.path), "ticket": ticket}
    url = f"/api/export/files/{stem}.mp3"
    issued = int(ticket.partition(".")[0]) - export_ticket.TICKET_TTL_SEC

    monkeypatch.setattr(export_ticket, "_now", lambda: issued + 30 * 60 - 1)
    inside = remote.get(url, params=params)
    monkeypatch.setattr(export_ticket, "_now", lambda: issued + 30 * 60 + 1)
    outside = remote.get(url, params=params)

    assert (inside.status_code, outside.status_code) == (200, 410)


def test_an_unresolvable_path_with_a_ticket_is_a_403(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    version = ExportFilesService(ws).open(f"{stem}.mp3").version
    minted = export_ticket.mint(ws.path, f"{stem}.mp3", version)

    res = remote.get(
        f"/api/export/files/{stem}.mp3", params={"path": "~nosuchuser/x", "ticket": minted}
    )

    assert (res.status_code, res.headers[CODE]) == (403, "export_ticket_invalid")


@pytest.mark.parametrize("ticket", ["x", ".", "..", "1.2.é", "é.2.sig", "9" * 5000 + ".2.sig", ""])
def test_a_junk_ticket_is_a_403_before_anything_else_is_read(ws, folder, remote, ticket) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _run_export(remote.app, ws)

    res = remote.get(
        f"/api/export/files/{stem}.mp3", params={"path": str(ws.path), "ticket": ticket}
    )

    assert (res.status_code, res.headers[CODE]) == (403, "export_ticket_invalid")


def test_a_ticket_belongs_to_one_project(ws, folder, tmp_path) -> None:
    stem = sanitize_export_stem(ws.project.name)
    version = ExportFilesService(ws).open(f"{stem}.mp3").version
    ticket = export_ticket.mint(ws.path, f"{stem}.mp3", version)

    with pytest.raises(HTTPException) as refused:
        export_ticket.verified_version(ticket, str(tmp_path / "other.json"), f"{stem}.mp3")

    assert refused.value.status_code == 403


def _run_export(app, ws: ProjectWorkspace, status: str = "running") -> None:
    app.state.jobs._catalog._job = Job(
        id="export-1", kind="export", status=status, project_path=str(ws.path)
    )


def test_a_download_is_a_409_while_an_export_runs_and_the_list_still_loads(
    ws, folder, client
) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _run_export(client.app, ws)

    res = client.get(f"/api/export/files/{stem}.mp3", params={"path": str(ws.path)})
    listed = client.get("/api/export/files", params={"path": str(ws.path)})

    assert (res.status_code, res.headers[CODE], res.json()["detail"]) == (
        409,
        "export_running",
        RUNNING,
    )
    assert listed.status_code == 200

    _run_export(client.app, ws, status="done")
    assert (
        client.get(f"/api/export/files/{stem}.mp3", params={"path": str(ws.path)}).status_code
        == 200
    )


def test_an_export_this_server_did_not_start_still_holds_downloads(ws, folder, client) -> None:
    """The CLI or the stdio MCP exports in another process; its marker is what the server sees."""
    stem = sanitize_export_stem(ws.project.name)
    url = f"/api/export/files/{stem}.mp3"

    with export_marker(ws.project):
        res = client.get(url, params={"path": str(ws.path)})
        archive = client.get("/api/export/archive", params={"path": str(ws.path)})

    assert (res.status_code, res.headers[CODE]) == (409, "export_running")
    assert (archive.status_code, archive.headers[CODE]) == (409, "export_running")
    assert client.get(url, params={"path": str(ws.path)}).status_code == 200


def _exported_from_current_edit(ws: ProjectWorkspace, folder: Path) -> None:
    stem = sanitize_export_stem(ws.project.name)
    head = ws.project.history.edit_head_id()
    audio = [folder / f"{stem}.wav", folder / f"{stem}.mp3"]
    write_export_render(ws.project, head, audio)
    record_held_audio(
        ws.project, [*audio, folder / "clips" / "cold-open_c1.wav"], heard_spans(ws.project)
    )


@pytest.fixture
def world(ws, folder):
    _exported_from_current_edit(ws, folder)
    review = "files-version"
    tokens = {
        role: ShareService(ws).create(
            review_version_id=review, capabilities=capabilities_for_role(role)
        )["token"]
        for role in ("viewer", "commenter", "editor")
    }
    app = create_app()
    return SimpleNamespace(
        client=TestClient(app), app=app, ws=ws, tokens=tokens, share=ShareService(ws)
    )


def test_an_editor_lists_and_downloads_without_the_render_opt_in(world, monkeypatch) -> None:
    monkeypatch.delenv("PODCAST_GUEST_RENDER", raising=False)
    base = GUEST.format(token=world.tokens["editor"])
    stem = sanitize_export_stem(world.ws.project.name)

    listed = world.client.get(base)
    file = world.client.get(f"{base}/{stem}.mp3", headers={"Range": "bytes=0-9"})
    clip = world.client.get(f"{base}/clips/cold-open_c1.wav")

    assert listed.status_code == 200 and f"{stem}.mp3" in _ids(listed.json()["files"])
    assert all("ticket" not in f for f in listed.json()["files"])
    assert "folder" not in listed.json()
    assert str(world.ws.path.parent) not in listed.text
    assert (file.status_code, file.content) == (206, MP3[:10])
    assert file.headers["content-disposition"].startswith("attachment;")
    assert (clip.status_code, clip.content) == (200, WAV[:512])


@pytest.mark.parametrize("fmt", ["srt", "vtt", "ass"])
def test_a_guest_neither_sees_nor_fetches_the_video_caption_file(world, fmt) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    name = caption_file_name(world.ws.project.name, fmt)
    (world.ws.project.export_dir() / name).write_text("Hello", encoding="utf-8")
    assert name in {row.id for row in ExportFilesService(world.ws, host_files=True).list()}

    listed = world.client.get(base)
    assert listed.status_code == 200 and name not in _ids(listed.json()["files"])
    for refused in (world.client.get(f"{base}/{name}"), world.client.head(f"{base}/{name}")):
        assert (refused.status_code, refused.headers[CODE]) == (404, "export_file_gone")


@pytest.mark.parametrize("name", ["episode.mp4", "clips/best-hook.mp4"])
def test_a_guest_neither_sees_nor_fetches_a_video_export(world, name) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    path = world.ws.project.export_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video-with-sound")
    assert name in {row.id for row in ExportFilesService(world.ws, host_files=True).list()}

    listed = world.client.get(base)
    assert listed.status_code == 200 and name not in _ids(listed.json()["files"])
    for refused in (world.client.get(f"{base}/{name}"), world.client.head(f"{base}/{name}")):
        assert (refused.status_code, refused.headers[CODE]) == (404, "export_file_gone")


@pytest.mark.parametrize("container", [".", "clips", "variants"])
def test_a_guest_refresh_lists_only_after_export_publication(world, container, monkeypatch) -> None:
    output = world.ws.project.export_dir() / container
    output.mkdir(parents=True, exist_ok=True)
    base = GUEST.format(token=world.tokens["editor"])
    listed = world.client.get(base, params={"after": ""})
    assert listed.status_code == 200
    revision = listed.json()["revision"]
    assert len(revision) == 64
    assert listed.json()["files"]
    assert "folder" not in listed.json()

    calls = 0
    original = ExportFilesService.listed

    def count_list(service):
        nonlocal calls
        calls += 1
        return original(service)

    monkeypatch.setattr(ExportFilesService, "listed", count_list)
    same = world.client.get(base, params={"after": revision})
    assert same.json() == {"revision": revision}
    assert calls == 0

    staged = world.ws.project.export_dir().parent / "staged-export"
    if container == "variants":
        staged.mkdir()
    else:
        staged.write_bytes(WAV)
    staged.replace(output / "next-export.wav")

    next_listing = world.client.get(base, params={"after": revision})
    assert next_listing.status_code == 200
    assert next_listing.json()["revision"] != revision
    assert "files" in next_listing.json()
    assert calls == 1


def test_a_publication_during_listing_is_seen_on_the_next_check(world, folder, monkeypatch) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    original = ExportFilesService.listed
    published = folder / "clips" / "new.wav"

    def list_then_publish(service):
        listing = original(service)
        published.write_bytes(WAV)
        return listing

    monkeypatch.setattr(ExportFilesService, "listed", list_then_publish)
    initial = world.client.get(base, params={"after": ""}).json()
    assert "clips/new.wav" not in _ids(initial["files"])

    monkeypatch.setattr(ExportFilesService, "listed", original)
    refreshed = world.client.get(base, params={"after": initial["revision"]}).json()
    assert "clips/new.wav" in _ids(refreshed["files"])


def test_an_editor_never_sees_or_opens_a_bounce(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])

    listed = world.client.get(base)
    opened = world.client.get(f"{base}/bounces/range.wav")

    assert not any(f["kind"] == "bounce" for f in listed.json()["files"])
    assert (opened.status_code, opened.headers[CODE]) == (404, "export_file_gone")


def test_an_editor_never_sees_or_opens_a_part(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    stem = sanitize_export_stem(world.ws.project.name)
    (world.ws.project.export_dir() / f"{stem} - Part 1.mp3").write_bytes(MP3)

    listed = world.client.get(base)
    opened = world.client.get(f"{base}/{stem} - Part 1.mp3")

    assert not any(f["kind"] == "part" for f in listed.json()["files"])
    assert (opened.status_code, opened.headers[CODE]) == (404, "export_file_gone")


def test_the_host_lists_and_downloads_a_part_with_a_ticket(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    (folder / f"{stem} - Part 2.mp3").write_bytes(MP3)
    listed = remote.get("/api/export/files", params={"path": str(ws.path)}, headers=SESSION)
    row = next(f for f in listed.json()["files"] if f["kind"] == "part")
    url = f"/api/export/files/{stem} - Part 2.mp3"

    ticketed = remote.get(url, params={"path": str(ws.path), "ticket": row["ticket"]})

    assert (row["id"], row["label"], row["format"]) == (f"{stem} - Part 2.mp3", "Part 2", "mp3")
    assert (ticketed.status_code, ticketed.content) == (200, MP3)
    assert ticketed.headers["content-disposition"].startswith("attachment")


@pytest.mark.parametrize("role", ["viewer", "commenter"])
def test_a_lesser_role_is_refused_on_both_routes(world, role) -> None:
    base = GUEST.format(token=world.tokens[role])
    stem = sanitize_export_stem(world.ws.project.name)

    for url in (base, f"{base}?after=", f"{base}/{stem}.mp3"):
        res = world.client.get(url)
        assert (res.status_code, res.headers[CODE]) == (403, "share_capability_required")
        assert MP3 not in res.content


def test_an_editor_is_refused_an_unlisted_id_and_a_revoked_link(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])

    for file_id in ("notes.txt", "..%2ftest_episode.sharecut", "bounces/range.wav"):
        res = world.client.get(f"{base}/{file_id}")
        assert (res.status_code, res.headers[CODE], res.json()["detail"]) == (
            404,
            "export_file_gone",
            GONE,
        )

    world.share.revoke(world.tokens["editor"])
    assert world.client.get(base).headers[CODE] == "share_not_found"
    assert world.client.get(base, params={"after": ""}).headers[CODE] == "share_not_found"


def test_an_editor_download_is_a_409_while_an_export_runs(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    stem = sanitize_export_stem(world.ws.project.name)
    _run_export(world.app, world.ws)

    res = world.client.get(f"{base}/{stem}.mp3")

    assert (res.status_code, res.headers[CODE], res.json()["detail"]) == (
        409,
        "export_running",
        RUNNING,
    )
    assert world.client.get(base).status_code == 200


def test_an_editor_listing_says_whether_an_export_runs_and_the_poll_sees_it_flip(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])

    at_rest = world.client.get(base).json()
    assert at_rest["exporting"] is False
    rest_revision = world.client.get(base, params={"after": ""}).json()["revision"]
    assert world.client.get(base, params={"after": rest_revision}).json() == {
        "revision": rest_revision
    }

    _run_export(world.app, world.ws)
    running = world.client.get(base).json()
    flipped = world.client.get(base, params={"after": rest_revision}).json()
    assert running["exporting"] is True
    assert flipped["exporting"] is True
    assert flipped["revision"] != rest_revision
    assert flipped["files"] == running["files"]
    assert world.client.get(base, params={"after": flipped["revision"]}).json() == {
        "revision": flipped["revision"]
    }

    _run_export(world.app, world.ws, status="done")
    finished = world.client.get(base, params={"after": flipped["revision"]}).json()
    assert finished["exporting"] is False
    assert finished["revision"] == rest_revision


def test_an_editor_sees_exporting_now_for_an_export_from_another_process(world) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    stem = sanitize_export_stem(world.ws.project.name)

    with export_marker(world.ws.project):
        listed = world.client.get(base).json()
        download = world.client.get(f"{base}/{stem}.mp3")

    assert listed["exporting"] is True
    assert (download.status_code, download.headers[CODE], download.json()["detail"]) == (
        409,
        "export_running",
        RUNNING,
    )
    assert world.client.get(base).json()["exporting"] is False


def test_an_editor_listing_says_whether_the_host_allows_exports_and_the_poll_sees_it_flip(
    world, monkeypatch
) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    monkeypatch.delenv("PODCAST_GUEST_RENDER", raising=False)

    off = world.client.get(base).json()
    off_revision = world.client.get(base, params={"after": ""}).json()
    assert off["guest_render"] is False and off_revision["guest_render"] is False
    assert world.client.get(base, params={"after": off_revision["revision"]}).json() == {
        "revision": off_revision["revision"]
    }

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    flipped = world.client.get(base, params={"after": off_revision["revision"]}).json()
    assert flipped["guest_render"] is True
    assert flipped["revision"] != off_revision["revision"]
    assert world.client.get(base).json()["guest_render"] is True
    assert world.client.get(base, params={"after": flipped["revision"]}).json() == {
        "revision": flipped["revision"]
    }


@pytest.fixture
def one_stream_per_link(monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_AUDIO_CONCURRENT", "1")
    reset_host_limiters_for_tests()
    yield
    reset_host_limiters_for_tests()


def test_an_editor_past_the_stream_cap_gets_a_429_until_a_slot_frees(
    world, one_stream_per_link
) -> None:
    token = world.tokens["editor"]
    url = f"{GUEST.format(token=token)}/{sanitize_export_stem(world.ws.project.name)}.mp3"
    release = audio_slot(token)
    assert release is not None

    held = world.client.get(url)
    release()
    freed = world.client.get(url)

    assert (held.status_code, held.headers[CODE]) == (429, "rate_limited")
    assert held.headers["retry-after"]
    assert MP3 not in held.content
    assert (freed.status_code, freed.content) == (200, MP3)


def test_only_an_audio_download_takes_a_slot_and_a_304_gives_it_back(
    world, one_stream_per_link
) -> None:
    token = world.tokens["editor"]
    base = GUEST.format(token=token)
    stem = sanitize_export_stem(world.ws.project.name)
    release = audio_slot(token)
    assert release is not None

    text = world.client.get(f"{base}/{stem}.chapters.json")
    release()
    etag = world.client.get(f"{base}/{stem}.mp3").headers["etag"]
    cached = world.client.get(f"{base}/{stem}.mp3", headers={"If-None-Match": etag})

    assert text.status_code != 429
    assert cached.status_code == 304
    assert world.client.get(f"{base}/{stem}.mp3").status_code == 200


def test_a_finished_or_refused_download_gives_its_slot_back(world, one_stream_per_link) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    stem = sanitize_export_stem(world.ws.project.name)

    assert world.client.get(f"{base}/{stem}.mp3").status_code == 200
    assert world.client.get(f"{base}/notes.txt").status_code == 404
    _run_export(world.app, world.ws)
    assert world.client.get(f"{base}/{stem}.mp3").status_code == 409
    _run_export(world.app, world.ws, status="done")

    assert world.client.get(f"{base}/{stem}.mp3").status_code == 200


@pytest.fixture
def local() -> TestClient:
    return TestClient(create_app(), client=("127.0.0.1", 50000))


def test_reveal_shows_a_listed_file_and_refuses_everything_else(
    ws, folder, local, client, monkeypatch
) -> None:
    shown: list[Path] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.reveal_in_file_manager",
        lambda path: shown.append(path) or True,
    )
    stem = sanitize_export_stem(ws.project.name)
    url = "/api/export/files/reveal"

    ok = local.post(url, json={"path": str(ws.path), "id": f"{stem}.mp3"})
    gone = local.post(url, json={"path": str(ws.path), "id": "notes.txt"})
    relayed = local.post(
        url, json={"path": str(ws.path), "id": f"{stem}.mp3"}, headers={"x-sharecut-relayed": "1"}
    )
    lan = client.post(url, json={"path": str(ws.path), "id": f"{stem}.mp3"})

    assert (ok.status_code, ok.json()) == (200, {"revealed": True})
    assert shown == [(folder / f"{stem}.mp3").resolve()]
    assert (gone.status_code, gone.headers[CODE]) == (404, "export_file_gone")
    assert (relayed.status_code, lan.status_code) == (403, 403)
    assert lan.headers[CODE] == "reveal_not_allowed"
    assert len(shown) == 1


def test_reveal_reports_a_computer_with_no_file_manager(ws, folder, local, monkeypatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.reveal_in_file_manager", lambda path: False
    )
    stem = sanitize_export_stem(ws.project.name)

    res = local.post("/api/export/files/reveal", json={"path": str(ws.path), "id": f"{stem}.mp3"})

    assert (res.status_code, res.headers[CODE]) == (409, "reveal_unavailable")


@pytest.mark.parametrize(
    ("row", "argv"),
    [
        (MACOS, ["open", "-R", "/x/e/a.mp3"]),
        (WINDOWS, ["explorer", "/select,/x/e/a.mp3"]),
        (LINUX, ["xdg-open", "/x/e"]),
    ],
)
def test_the_file_manager_is_launched_with_an_argv_list(monkeypatch, host, row, argv) -> None:
    calls: list[list[str]] = []

    def run(args, **_kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("podcast_mcp.gui.host_reveal.process.run", run)

    host(row)
    assert reveal_in_file_manager(Path("/x/e/a.mp3")) is True
    assert calls == [argv]
    host(GENERIC_POSIX)
    assert reveal_in_file_manager(Path("/x/e/a.mp3")) is False
    host(IOS)
    assert reveal_in_file_manager(Path("/x/e/a.mp3")) is False
    assert calls == [argv]


@pytest.mark.parametrize(("row", "opened"), [(MACOS, False), (LINUX, False), (WINDOWS, True)])
def test_a_failed_file_manager_exit_is_reported_except_for_explorers_odd_code(
    monkeypatch, host, row, opened
) -> None:
    monkeypatch.setattr(
        "podcast_mcp.gui.host_reveal.process.run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 1),
    )

    host(row)
    assert reveal_in_file_manager(Path("/x/e/a.mp3")) is opened


def test_a_name_with_a_control_or_bidi_character_is_not_listed(ws, folder) -> None:
    clips = folder / "clips"
    for name in (
        "flip\u202ecod.wav",
        "bell\x07.wav",
        "split\u2028line.wav",
        "plain.wav",
        "fam\U0001f468\u200d\U0001f469.wav",
    ):
        (clips / name).write_bytes(WAV[:512])

    ids = [f.id for f in ExportFilesService(ws).list()]

    assert "clips/plain.wav" in ids
    assert "clips/fam\U0001f468\u200d\U0001f469.wav" in ids
    assert not [i for i in ids if any(c in i for c in "\u202e\x07\u2028")]


def test_a_file_that_vanishes_between_the_scan_and_the_stat_is_skipped(
    ws, folder, monkeypatch
) -> None:
    stem = sanitize_export_stem(ws.project.name)
    service = ExportFilesService(ws)

    def gone(_path):
        raise FileNotFoundError

    monkeypatch.setattr("podcast_mcp.services.document.export_files.file_stamp", gone)
    assert service.list() == []
    with pytest.raises(CodedFileNotFoundError) as caught:
        service.open(f"{stem}.mp3")
    assert caught.value.code == "export_file_gone"


def test_the_listing_skips_a_found_file_whose_size_cannot_be_read(ws, folder, monkeypatch) -> None:
    service = ExportFilesService(ws)
    missing = ServedFile("x.mp3", "audio", folder / "missing.mp3", "audio/mpeg", 1, 1)
    monkeypatch.setattr(service, "_found", lambda: [missing])

    assert service.listed() == []


def test_a_head_request_answers_with_the_headers_and_no_body(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    ticket = _tickets(remote, ws)[f"{stem}.mp3"]
    url = f"/api/export/files/{stem}.mp3"
    params = {"path": str(ws.path), "ticket": ticket}

    head = remote.head(url, params=params)
    get = remote.get(url, params=params)
    bare = remote.head(url, params={"path": str(ws.path)})

    assert (head.status_code, head.content) == (200, b"")
    assert head.headers["content-length"] == str(len(MP3))
    assert head.headers["content-disposition"] == get.headers["content-disposition"]
    assert head.headers["etag"] == get.headers["etag"]
    assert bare.status_code == 403
    assert remote.head(url, params={"path": str(ws.path), "ticket": "junk"}).status_code == 403


def test_the_head_route_stays_out_of_the_openapi_schema(remote) -> None:
    paths = remote.get("/openapi.json").json()["paths"]

    assert set(paths["/api/export/files/{file_id}"]) == {"get"}


def _row(id: str, kind: ExportedFileKind, size: int, current: bool, mtime_ns: int = 7) -> tuple:
    entry = ExportedFile(id, Path(id).name, kind, "label", size, current)
    return entry, ServedFile(id, kind, Path("/export") / id, "x/y", mtime_ns, size)


def test_the_archive_plan_packs_current_packable_rows_but_skips_parts() -> None:
    listed = [
        _row("ep.mp3", "audio", 10, True),
        _row("clips/old.wav", "audio", 5, False),
        _row("clips/new.wav", "audio", 6, True),
        _row("bounces/range.wav", "bounce", 3, True),
        _row("ep - Part 1.mp3", "part", 7, True),
        _row("ep.md", "transcript", 4, True),
        _row("ep.srt", "transcript", 4, False),
        _row("ep.chapters.json", "chapters", 2, True),
        _row("ep.feed.xml", "feed", 1, True),
        _row("daw-0123456789ab/session.zip", "daw", 9, True),
        _row("variants/v1/ep.mp3", "audio", 8, True),
    ]

    plan = plan_archive(listed, stem="field-notes")

    assert plan is not None
    assert plan.name == "field-notes-export.zip"
    assert [(m.name, m.size) for m in plan.members] == [
        ("ep.mp3", 10),
        ("clips/new.wav", 6),
        ("ep.md", 4),
        ("ep.chapters.json", 2),
        ("ep.feed.xml", 1),
        ("variants/v1/ep.mp3", 8),
    ]
    assert plan.bytes == stored_zip_length(plan.members)
    assert len(plan.digest) == 32 and set(plan.digest) <= set("0123456789abcdef")


def _digest(rows: list[tuple]) -> str:
    plan = plan_archive(rows, stem="s")
    assert plan is not None
    return plan.digest


def test_the_archive_plan_digest_follows_any_change_to_a_member() -> None:
    base = [_row("ep.mp3", "audio", 10, True)]

    digests = {
        _digest(rows)
        for rows in (
            base,
            [_row("ep.mp3", "audio", 11, True)],
            [_row("ep.mp3", "audio", 10, True, mtime_ns=8)],
            [_row("ep.wav", "audio", 10, True)],
            [*base, _row("ep.md", "transcript", 1, True)],
        )
    }

    assert len(digests) == 5


def test_the_archive_plan_counts_and_sizes_only_what_it_packs() -> None:
    listed = [
        _row("ep.mp3", "audio", 10, True),
        _row("ep.mp3", "audio", 99, True),
        _row("bad\0name.wav", "audio", 7, True),
        _row("\udcff.wav", "audio", 7, True),
        _row("ep.md", "transcript", 4, True),
    ]

    plan = plan_archive(listed, stem="s")

    assert plan is not None
    assert [(m.name, m.size) for m in plan.members] == [("ep.mp3", 10), ("ep.md", 4)]
    assert plan.bytes == stored_zip_length(plan.members)


def test_the_archive_plan_is_none_when_nothing_current_can_be_packed() -> None:
    assert plan_archive([], stem="s") is None
    stale = [_row("ep.mp3", "audio", 10, False), _row("range.wav", "bounce", 3, True)]
    assert plan_archive(stale, stem="s") is None


ARCHIVE = "/api/export/archive"


def _archive_entry(client: TestClient, ws: ProjectWorkspace) -> dict:
    res = client.get("/api/export/files", params={"path": str(ws.path)}, headers=SESSION)
    assert res.status_code == 200
    return res.json()["archive"]


def _archive_params(ws: ProjectWorkspace, archive: dict) -> dict[str, str]:
    return {"path": str(ws.path), "ticket": archive["ticket"]}


def _zip_members(body: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        assert {info.compress_type for info in zf.infolist()} <= {zipfile.ZIP_STORED}
        return {name: zf.read(name) for name in zf.namelist()}


def test_download_all_packs_exactly_the_current_listing(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    (folder / "daw-0123456789ab").mkdir()
    (folder / "daw-0123456789ab" / "session-reaper.zip").write_bytes(b"daw")
    (folder / "clips" / f"cold-open_c2.1234.{'a' * 32}.partial.wav").write_bytes(WAV)
    archive = _archive_entry(remote, ws)

    res = remote.get(ARCHIVE, params=_archive_params(ws, archive))

    members = _zip_members(res.content)
    assert list(members) == [
        f"{stem}.mp3",
        f"{stem}.wav",
        f"{stem}.md",
        f"{stem}.srt",
        f"{stem}.chapters.json",
    ]
    assert members[f"{stem}.mp3"] == MP3
    assert members[f"{stem}.wav"] == WAV
    assert members[f"{stem}.chapters.json"] == (folder / f"{stem}.chapters.json").read_bytes()
    assert members[f"{stem}.md"] == (folder / f"{stem}.md").read_bytes()
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/zip"
    assert res.headers["content-length"] == str(len(res.content)) == str(archive["bytes"])
    assert res.headers["content-disposition"] == f'attachment; filename="{stem}-export.zip"'
    assert (archive["name"], archive["count"]) == (f"{stem}-export.zip", 5)


def test_a_stale_row_is_left_out_of_the_archive(ws, folder, remote) -> None:
    stem = sanitize_export_stem(ws.project.name)
    proj = load_project(ws.path)
    proj.chapters = [ChapterMarker(time=0.0, title="Renamed")]
    save_project(proj, ws.path)
    archive = _archive_entry(remote, ws)

    res = remote.get(ARCHIVE, params=_archive_params(ws, archive))

    assert f"{stem}.chapters.json" not in _zip_members(res.content)
    assert archive["count"] == 4


def test_the_listing_offers_the_archive_only_when_something_current_exists(
    ws, client, folder
) -> None:
    stem = sanitize_export_stem(ws.project.name)

    host = client.get("/api/export/files", params={"path": str(ws.path)}).json()["archive"]

    assert set(host) == {"name", "count", "bytes", "ticket"}
    assert (host["name"], host["count"]) == (f"{stem}-export.zip", 5)
    for path in folder.rglob("*"):
        if path.is_file():
            path.unlink()
    nothing = client.get("/api/export/files", params={"path": str(ws.path)}).json()
    assert nothing == {
        "files": [],
        "archive": None,
        "last_exported_at": None,
        "folder": f"{ws.project.export_dir().parent.name}/export",
    }


def test_download_all_head_answers_the_length_with_no_body(ws, folder, remote) -> None:
    archive = _archive_entry(remote, ws)
    params = _archive_params(ws, archive)

    head = remote.head(ARCHIVE, params=params)
    get = remote.get(ARCHIVE, params=params)

    assert (head.status_code, head.content) == (200, b"")
    assert head.headers["content-length"] == str(archive["bytes"]) == get.headers["content-length"]
    assert head.headers["content-disposition"] == get.headers["content-disposition"]
    assert remote.head(ARCHIVE, params={"path": str(ws.path)}).status_code == 403


def test_download_all_waits_for_a_running_export_and_is_gone_when_nothing_is_current(
    ws, folder, remote
) -> None:
    archive = _archive_entry(remote, ws)
    params = _archive_params(ws, archive)
    _run_export(remote.app, ws)

    running = remote.get(ARCHIVE, params=params)
    _run_export(remote.app, ws, status="done")
    for path in folder.rglob("*"):
        if path.is_file():
            path.unlink()
    gone = remote.get(ARCHIVE, params=params)

    assert (running.status_code, running.headers[CODE], running.json()["detail"]) == (
        409,
        "export_running",
        RUNNING,
    )
    assert (gone.status_code, gone.headers[CODE], gone.json()["detail"]) == (
        404,
        "export_file_gone",
        GONE,
    )


def test_an_archive_ticket_opens_the_archive_and_nothing_else(
    ws, folder, remote, monkeypatch
) -> None:
    stem = sanitize_export_stem(ws.project.name)
    archive = _archive_entry(remote, ws)
    ticket = archive["ticket"]
    params = {"path": str(ws.path)}
    file_ticket = _tickets(remote, ws)[f"{stem}.mp3"]

    on_file = remote.get(f"/api/export/files/{stem}.mp3", params={**params, "ticket": ticket})
    on_null_id = remote.get("/api/export/files/%00archive", params={**params, "ticket": ticket})
    file_on_archive = remote.get(ARCHIVE, params={**params, "ticket": file_ticket})
    forged = remote.get(ARCHIVE, params={**params, "ticket": ticket[:-1] + "0x"})
    elsewhere = remote.get(ARCHIVE, params={"path": str(ws.path.parent), "ticket": ticket})
    listing = remote.get("/api/export/files", params={**params, "ticket": ticket})
    relayed = remote.get(
        ARCHIVE, params={**params, "ticket": ticket}, headers={"x-sharecut-relayed": "1"}
    )

    assert [r.status_code for r in (on_file, file_on_archive, forged)] == [403] * 3
    assert (on_null_id.status_code, on_null_id.headers[CODE]) == (404, "export_file_gone")
    assert (elsewhere.status_code, listing.status_code, relayed.status_code) == (403, 403, 403)
    assert on_file.headers[CODE] == file_on_archive.headers[CODE] == "export_ticket_invalid"

    (folder / f"{stem}.mp3").write_bytes(MP3 + b"more")
    changed = remote.get(ARCHIVE, params={**params, "ticket": ticket})
    assert (changed.status_code, changed.headers[CODE]) == (410, "export_file_changed")

    monkeypatch.setattr(
        export_ticket, "_now", lambda: time.time() + export_ticket.TICKET_TTL_SEC + 5
    )
    expired = remote.get(ARCHIVE, params={**params, "ticket": ticket})
    assert (expired.status_code, expired.headers[CODE]) == (410, "export_ticket_expired")


def test_symlinked_members_and_folders_are_never_packed(ws, folder, remote, tmp_path) -> None:
    stem = sanitize_export_stem(ws.project.name)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (folder / f"{stem}.srt").unlink()
    (folder / f"{stem}.srt").symlink_to(secret)
    (folder / "clips" / "linked.wav").symlink_to(folder / f"{stem}.wav")
    archive = _archive_entry(remote, ws)

    res = remote.get(ARCHIVE, params=_archive_params(ws, archive))

    assert f"{stem}.srt" not in _zip_members(res.content)
    assert b"secret" not in res.content
    assert "clips/linked.wav" not in _zip_members(res.content)


def test_a_member_rewritten_mid_stream_fails_the_download(ws, folder, remote, monkeypatch) -> None:
    stem = sanitize_export_stem(ws.project.name)
    archive = _archive_entry(remote, ws)
    real = export_files_routes.stored_zip_chunks

    def rewriting(members):
        chunks = real(members)
        yield next(chunks)
        (folder / f"{stem}.wav").write_bytes(WAV + b"more")
        yield from chunks

    monkeypatch.setattr(export_files_routes, "stored_zip_chunks", rewriting)

    with pytest.raises(ZipMemberChanged):
        remote.get(ARCHIVE, params=_archive_params(ws, archive))


ARCHIVE_GUEST = "/api/review/{token}/daw/export/archive"


def test_an_editor_downloads_the_same_archive_as_the_host(world) -> None:
    editor = world.tokens["editor"]
    stem = sanitize_export_stem(world.ws.project.name)

    listed = world.client.get(GUEST.format(token=editor)).json()
    res = world.client.get(ARCHIVE_GUEST.format(token=editor))
    host = world.client.get("/api/export/files", params={"path": str(world.ws.path)}).json()[
        "archive"
    ]

    assert listed["archive"] == {k: v for k, v in host.items() if k != "ticket"}
    assert listed["archive"]["bytes"] == len(res.content)
    assert res.headers["content-length"] == str(len(res.content))
    assert list(_zip_members(res.content)) == [
        f"{stem}.mp3",
        f"{stem}.wav",
        f"{stem}.md",
        f"{stem}.srt",
        f"{stem}.chapters.json",
    ]
    assert _zip_members(res.content)[f"{stem}.mp3"] == MP3


@pytest.mark.parametrize("role", ["viewer", "commenter"])
def test_a_lesser_role_is_refused_the_archive_and_a_revoked_link_is_gone(world, role) -> None:
    res = world.client.get(ARCHIVE_GUEST.format(token=world.tokens[role]))
    world.share.revoke(world.tokens["editor"])
    revoked = world.client.get(ARCHIVE_GUEST.format(token=world.tokens["editor"]))

    assert (res.status_code, res.headers[CODE]) == (403, "share_capability_required")
    assert MP3 not in res.content
    assert (revoked.status_code, revoked.headers[CODE]) == (404, "share_not_found")


def test_an_editor_archive_waits_for_a_running_export(world) -> None:
    url = ARCHIVE_GUEST.format(token=world.tokens["editor"])
    _run_export(world.app, world.ws)

    running = world.client.get(url)

    assert (running.status_code, running.headers[CODE]) == (409, "export_running")


def _guest_urls(world, role: str = "editor") -> dict[str, str]:
    token = world.tokens[role]
    stem = sanitize_export_stem(world.ws.project.name)
    return {
        "file": f"{GUEST.format(token=token)}/{stem}.mp3",
        "archive": ARCHIVE_GUEST.format(token=token),
    }


@pytest.fixture
def slots(monkeypatch) -> SimpleNamespace:
    counter = SimpleNamespace(taken=0, given_back=0)

    def count_slot(token):
        counter.taken += 1

        def release() -> None:
            counter.given_back += 1

        return release

    monkeypatch.setattr(review_editor, "audio_slot", count_slot)
    return counter


def test_guest_head_file_matches_get_headers_with_no_body(world) -> None:
    url = _guest_urls(world)["file"]

    got = world.client.get(url)
    head = world.client.head(url)

    assert (got.status_code, head.status_code) == (200, 200)
    assert head.content == b""
    assert head.headers["content-length"] == got.headers["content-length"] == str(len(MP3))
    for name in ("content-type", "content-disposition", "etag", "accept-ranges"):
        assert head.headers[name] == got.headers[name]


def test_guest_head_archive_matches_get_length_with_no_body(world, monkeypatch) -> None:
    url = _guest_urls(world)["archive"]
    got = world.client.get(url)
    streamed = 0
    real = export_files_routes.stored_zip_chunks

    def counting(members):
        nonlocal streamed
        streamed += 1
        return real(members)

    monkeypatch.setattr(export_files_routes, "stored_zip_chunks", counting)
    head = world.client.head(url)

    assert (got.status_code, head.status_code) == (200, 200)
    assert head.content == b""
    assert head.headers["content-length"] == got.headers["content-length"]
    assert head.headers["content-type"] == got.headers["content-type"] == "application/zip"
    assert streamed == 0


def test_guest_head_takes_no_audio_slot_and_get_still_does(world, slots) -> None:
    urls = _guest_urls(world)

    heads = [world.client.head(url) for url in urls.values()]
    assert [h.status_code for h in heads] == [200, 200]
    assert slots.taken == 0

    assert world.client.get(urls["file"]).status_code == 200
    assert (slots.taken, slots.given_back) == (1, 1)


def test_guest_head_is_409_while_an_export_runs_and_takes_no_slot(world, slots) -> None:
    urls = _guest_urls(world)
    _run_export(world.app, world.ws)

    for url in urls.values():
        head = world.client.head(url)
        assert (head.status_code, head.headers[CODE]) == (409, "export_running")
        assert head.content == b""
    assert slots.taken == 0


def test_guest_head_is_404_for_an_unlisted_file_and_an_empty_archive(world, slots) -> None:
    base = GUEST.format(token=world.tokens["editor"])
    missing = f"{base}/not-listed.mp3"

    head = world.client.head(missing)
    got = world.client.get(missing)

    assert (head.status_code, head.headers[CODE]) == (404, "export_file_gone")
    assert (got.status_code, got.headers[CODE]) == (404, "export_file_gone")
    assert slots.taken == 0

    for path in world.ws.project.export_dir().iterdir():
        path.unlink() if path.is_file() else None
    archive = _guest_urls(world)["archive"]
    assert world.client.head(archive).status_code == world.client.get(archive).status_code == 404


@pytest.mark.parametrize("role", ["viewer", "commenter"])
@pytest.mark.parametrize("kind", ["file", "archive"])
def test_guest_head_is_refused_for_a_lesser_role_exactly_like_get(world, slots, role, kind) -> None:
    url = _guest_urls(world, role)[kind]

    got = world.client.get(url)
    head = world.client.head(url)

    assert (got.status_code, got.headers[CODE]) == (403, "share_capability_required")
    assert (head.status_code, head.headers[CODE]) == (403, "share_capability_required")
    assert slots.taken == 0


@pytest.mark.parametrize("kind", ["file", "archive"])
def test_guest_head_on_a_revoked_link_is_gone_like_get(world, kind) -> None:
    url = _guest_urls(world)[kind]
    world.share.revoke(world.tokens["editor"])

    got = world.client.get(url)
    head = world.client.head(url)

    assert (got.status_code, got.headers[CODE]) == (404, "share_not_found")
    assert (head.status_code, head.headers[CODE]) == (404, "share_not_found")


def test_download_all_holds_one_audio_slot_and_gives_it_back(world, one_stream_per_link) -> None:
    token = world.tokens["editor"]
    url = ARCHIVE_GUEST.format(token=token)
    release = audio_slot(token)
    assert release is not None

    held = world.client.get(url)
    release()
    freed = world.client.get(url)
    again = world.client.get(url)

    assert (held.status_code, held.headers[CODE]) == (429, "rate_limited")
    assert (freed.status_code, again.status_code) == (200, 200)


def test_a_failed_archive_stream_gives_its_slot_back(
    world, one_stream_per_link, monkeypatch
) -> None:
    token = world.tokens["editor"]
    url = ARCHIVE_GUEST.format(token=token)
    stem = sanitize_export_stem(world.ws.project.name)
    (world.ws.project.export_dir() / f"{stem}.mp3").write_bytes(MP3)
    real = export_files_routes.stored_zip_chunks

    def failing(members):
        chunks = real(members)
        yield next(chunks)
        raise ZipMemberChanged("changed")

    monkeypatch.setattr(export_files_routes, "stored_zip_chunks", failing)
    with pytest.raises(ZipMemberChanged):
        world.client.get(url)
    monkeypatch.setattr(export_files_routes, "stored_zip_chunks", real)

    assert world.client.get(url).status_code == 200


def test_the_gzip_middleware_is_told_never_to_compress_an_archive() -> None:
    gzip = next(m for m in create_app().user_middleware if m.cls is GZipMiddleware)

    assert "application/zip" in gzip.kwargs["exclude_content_types"]
    assert set(BUNDLE_FILE_TYPES) <= set(gzip.kwargs["exclude_content_types"])


async def _call_asgi(app, path: str, *, vanish_after: int) -> list[dict]:
    sent: list[dict] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
        "state": {},
    }

    async def receive() -> dict:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body" and len(sent) > vanish_after:
            raise OSError("client went away")
        sent.append(message)

    with pytest.raises(OSError, match="went away"):
        await app(scope, receive, send)
    return sent


def test_a_client_that_disconnects_mid_archive_gives_its_slot_back(
    world, one_stream_per_link
) -> None:
    token = world.tokens["editor"]
    path = ARCHIVE_GUEST.format(token=token)

    sent = asyncio.run(_call_asgi(world.app, path, vanish_after=1))

    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"]
    release = audio_slot(token)
    assert release is not None
    release()


@contextlib.contextmanager
def _serving(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        assert wait_for(lambda: server.started), "uvicorn did not start"
        yield sock.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_a_member_vanishing_mid_stream_closes_the_connection_short_of_its_length(
    world, monkeypatch
) -> None:
    stem = sanitize_export_stem(world.ws.project.name)
    url = ARCHIVE_GUEST.format(token=world.tokens["editor"])
    real = export_files_routes.stored_zip_chunks
    first_piece_sent = threading.Event()
    member_gone = threading.Event()

    def waiting(members):
        chunks = real(members)
        yield next(chunks)
        first_piece_sent.set()
        assert wait_for(member_gone.is_set)
        yield from chunks

    monkeypatch.setattr(export_files_routes, "stored_zip_chunks", waiting)

    with _serving(world.app) as port:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", url, headers={"Accept-Encoding": "gzip"})
        res = conn.getresponse()
        declared = int(res.headers["Content-Length"])
        head = res.read(8)
        assert wait_for(first_piece_sent.is_set)
        (world.ws.project.export_dir() / f"{stem}.wav").unlink()
        member_gone.set()
        with pytest.raises(http.client.IncompleteRead) as cut:
            res.read()
        conn.close()

    assert (res.status, res.headers["Content-Type"]) == (200, "application/zip")
    assert "Content-Encoding" not in res.headers
    assert head.startswith(b"PK")
    assert 8 + len(cut.value.partial) < declared


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("ep-export.zip", 'attachment; filename="ep-export.zip"'),
        (
            "Café Ünï-export.zip",
            "attachment; filename=\"Caf_ _n_-export.zip\"; filename*=utf-8''Caf%C3%A9%20%C3%9Cn%C3%AF-export.zip",
        ),
    ],
)
def test_the_archive_name_has_an_ascii_fallback_beside_its_utf8_name(name, header) -> None:
    assert export_files_routes.attachment_disposition(name) == header


# --- canonical audio currentness follows the recorded edit head (#2806) ---------------------
# The record is artifacts/export_render.json: {"version": 1, "edit_head_id": str,
# "files": {"<export-relative name>": [size, mtime_ns]}}. It is written here by hand so the
# listing judge is tested on its own; the writer is tested in tests/test_export_audio.py.


def _edit(ws: ProjectWorkspace) -> None:
    from podcast_mcp.models import MediaAsset, Track, TrackRole

    def add_track(project: EpisodeProject) -> None:
        project.tracks.append(
            Track(
                id="host",
                label="host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav"),
                fader_db=-6.0,
            )
        )

    ws.mutate("edit", "edit", add_track)


def _record(
    ws: ProjectWorkspace,
    head: str | None = None,
    names: tuple[str, ...] = ("wav", "mp3"),
) -> Path:
    stem = sanitize_export_stem(ws.project.name)
    files = {}
    for ext in names:
        stat = (ws.project.export_dir() / f"{stem}.{ext}").stat()
        files[f"{stem}.{ext}"] = [stat.st_size, stat.st_mtime_ns]
    body = {
        "version": 1,
        "edit_head_id": head if head is not None else ws.project.history.edit_head_id(),
        "files": files,
    }
    path = ws.project.artifacts_dir() / "export_render.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def _audio_current(ws: ProjectWorkspace) -> dict[str, bool]:
    stem = sanitize_export_stem(ws.project.name)
    rows = {f.id: f.current for f in ExportFilesService(ws).list()}
    return {ext: rows[f"{stem}.{ext}"] for ext in ("wav", "mp3")}


def test_audio_without_a_record_stays_current_after_an_edit(ws, folder) -> None:
    _edit(ws)

    assert _audio_current(ws) == {"wav": True, "mp3": True}


def test_audio_is_current_while_the_edit_head_matches_the_record(ws, folder) -> None:
    _record(ws)

    assert _audio_current(ws) == {"wav": True, "mp3": True}


def test_an_edit_after_the_export_makes_only_the_audio_rows_stale(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _record(ws)
    before = {f.id: f.current for f in ExportFilesService(ws).list()}

    _edit(ws)
    after = {f.id: f.current for f in ExportFilesService(ws).list()}

    assert (after[f"{stem}.wav"], after[f"{stem}.mp3"]) == (False, False)
    assert after["clips/cold-open_c1.wav"] == before["clips/cold-open_c1.wav"]
    for name in (f"{stem}.md", f"{stem}.srt", f"{stem}.chapters.json"):
        assert after[name] == before[name]


def test_undo_makes_the_audio_current_again_and_redo_stale(ws, folder) -> None:
    _record(ws)
    _edit(ws)
    assert _audio_current(ws) == {"wav": False, "mp3": False}

    ws.undo()
    assert _audio_current(ws) == {"wav": True, "mp3": True}

    ws.redo()
    assert _audio_current(ws) == {"wav": False, "mp3": False}


def test_a_render_preview_entry_does_not_make_the_audio_stale(ws, folder) -> None:
    from podcast_mcp.project.history import HistoryManager
    from podcast_mcp.project.store import ProjectStore

    _edit(ws)
    _record(ws)
    project = load_project(ws.path)
    HistoryManager(ProjectStore(ws.path)).record(
        project, "render", force=True, operation="render_preview"
    )
    save_project(project, ws.path)

    reopened = ProjectWorkspace.open(ws.path)
    assert reopened.project.history.edit_head_id() == ws.project.history.edit_head_id()
    assert _audio_current(reopened) == {"wav": True, "mp3": True}


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        json.dumps({"version": 2, "edit_head_id": "x", "files": {}}),
        json.dumps({"version": 1, "files": {}}),
    ],
    ids=["corrupt", "unknown-version", "missing-edit-head"],
)
def test_an_unusable_record_leaves_the_audio_current(ws, folder, body) -> None:
    _edit(ws)
    (ws.project.artifacts_dir() / "export_render.json").write_text(body, encoding="utf-8")

    assert _audio_current(ws) == {"wav": True, "mp3": True}


def test_a_file_rewritten_after_the_record_is_not_current_with_a_valid_record(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _record(ws)
    (folder / f"{stem}.wav").write_bytes(WAV + b"rewritten")

    assert _audio_current(ws) == {"wav": False, "mp3": True}


def test_a_file_with_only_a_changed_mtime_is_not_current_with_a_valid_record(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _record(ws)
    stat = (folder / f"{stem}.mp3").stat()
    os.utime(folder / f"{stem}.mp3", ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))

    assert _audio_current(ws) == {"wav": True, "mp3": False}


def test_a_file_absent_from_a_valid_record_is_not_current(ws, folder) -> None:
    _record(ws, names=("wav",))

    assert _audio_current(ws) == {"wav": True, "mp3": False}


def test_stale_audio_drops_out_of_download_all(ws, folder) -> None:
    stem = sanitize_export_stem(ws.project.name)
    _record(ws)
    _edit(ws)

    plan = plan_archive(ExportFilesService(ws).listed(), stem=stem)

    assert plan is not None
    names = {member.name for member in plan.members}
    assert f"{stem}.wav" not in names
    assert f"{stem}.mp3" not in names
    assert f"{stem}.chapters.json" in names


def test_a_relocated_workspace_lists_its_audio_as_current(ws, folder, tmp_path) -> None:
    from podcast_mcp.project.io import copy_relocated_workspace

    _record(ws)
    _edit(ws)
    assert _audio_current(ws) == {"wav": False, "mp3": False}

    copied = copy_relocated_workspace(ws.path, tmp_path / "relocated")

    relocated = ProjectWorkspace.open(copied)
    assert not (relocated.project.artifacts_dir() / "export_render.json").exists()
    assert _audio_current(relocated) == {"wav": True, "mp3": True}


STEM_PART = "test_episode - Part 1"
OLD_PART = b"old-part-mp3"


def _interrupted_swap(export: Path, state: str = "linking") -> None:
    """A Part overwrite a dead process left: the old file as a backup, a torn new one in place."""
    backup = export / f".{STEM_PART}.mp3.{'a' * 32}.replaced"
    backup.write_bytes(OLD_PART)
    (export / f"{STEM_PART}.mp3").write_bytes(b"torn")
    (export / f".{STEM_PART}.replace-{state}.json").write_text(
        json.dumps(
            {
                "version": 1,
                "dests": [f"{STEM_PART}.mp3"],
                "temps": [],
                "backups": [[f"{STEM_PART}.mp3", backup.name]],
            }
        ),
        encoding="utf-8",
    )


def _hidden(export: Path) -> list[str]:
    return sorted(p.name for p in export.iterdir() if p.name.startswith(f".{STEM_PART}."))


def test_a_listing_rolls_back_an_interrupted_part_overwrite_when_no_render_runs(ws, folder) -> None:
    _interrupted_swap(folder)

    listed = ExportFilesService(ws, host_files=True).listed()

    assert (folder / f"{STEM_PART}.mp3").read_bytes() == OLD_PART
    assert _hidden(folder) == []
    assert f"{STEM_PART}.mp3" in [entry.name for entry, _ in listed]


def test_a_listing_without_host_files_leaves_the_journal_alone(ws, folder) -> None:
    _interrupted_swap(folder)

    ExportFilesService(ws).listed()

    assert (folder / f"{STEM_PART}.mp3").read_bytes() == b"torn"
    assert len(_hidden(folder)) == 2


def test_a_listing_skips_recovery_while_another_thread_renders(ws, folder) -> None:
    _interrupted_swap(folder)
    holding, release = threading.Event(), threading.Event()

    def render() -> None:
        with render_lock(ws.project):
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=render)
    thread.start()
    try:
        assert holding.wait(10)
        ExportFilesService(ws, host_files=True).listed()
        assert (folder / f"{STEM_PART}.mp3").read_bytes() == b"torn"
        assert len(_hidden(folder)) == 2
    finally:
        release.set()
        thread.join()


def test_a_listing_skips_recovery_while_this_thread_holds_the_render_lock(ws, folder) -> None:
    _interrupted_swap(folder)

    with render_lock(ws.project):
        ExportFilesService(ws, host_files=True).listed()

    assert (folder / f"{STEM_PART}.mp3").read_bytes() == b"torn"
    assert len(_hidden(folder)) == 2


def test_a_listing_skips_recovery_while_another_process_renders(ws, folder) -> None:
    _interrupted_swap(folder)
    script = (
        "import sys\n"
        "from podcast_mcp.services.app import ProjectWorkspace\n"
        "from podcast_mcp.util.project_state import render_lock\n"
        "with render_lock(ProjectWorkspace.open(sys.argv[1]).project):\n"
        "    print('held', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", script, str(ws.path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        ExportFilesService(ws, host_files=True).listed()
        assert (folder / f"{STEM_PART}.mp3").read_bytes() == b"torn"
    finally:
        assert holder.stdin is not None
        holder.stdin.write("\n")
        holder.stdin.close()
        holder.wait(10)


def test_a_listing_with_no_journal_takes_no_lock_and_writes_nothing(
    ws, folder, monkeypatch
) -> None:
    def forbidden(*_a, **_k):
        raise AssertionError("the render lock must not be taken")

    monkeypatch.setattr(export_files_module, "render_lock", forbidden)
    before = {p.name: p.stat().st_mtime_ns for p in folder.iterdir()}

    ExportFilesService(ws, host_files=True).listed()

    assert {p.name: p.stat().st_mtime_ns for p in folder.iterdir()} == before


def test_a_listing_logs_and_carries_on_when_recovery_is_refused(
    ws, folder, monkeypatch, caplog
) -> None:
    _interrupted_swap(folder)

    def refuse(*_args: object) -> list[str]:
        raise PermissionError("in use")

    monkeypatch.setattr(export_files_module, "recover_replace_journals", refuse)

    listed = ExportFilesService(ws, host_files=True).listed()

    assert listed
    assert "could not recover an interrupted part export" in caplog.text
    assert len(_hidden(folder)) == 2


def test_a_listing_that_recovers_also_removes_a_crashed_parts_temp(ws, folder) -> None:
    _interrupted_swap(folder)
    crashed = folder / f"{STEM_PART}.4242.{'a' * 32}.partial.mp3"
    episode_temp = folder / f"test_episode.4242.{'c' * 32}.partial.mp3"
    crashed.write_bytes(b"half")
    episode_temp.write_bytes(b"half")

    ExportFilesService(ws, host_files=True).listed()

    assert not crashed.exists()
    assert episode_temp.exists()


def test_host_listing_exposes_last_exported_at_from_newest_canonical_audio(
    ws, folder, client
) -> None:
    stem = sanitize_export_stem(ws.project.name)
    older_ns = 1_700_000_000 * 1_000_000_000
    newer_ns = 1_700_007_200 * 1_000_000_000
    clip_newer_ns = 1_700_099_999 * 1_000_000_000
    os.utime(folder / f"{stem}.wav", ns=(older_ns, older_ns))
    os.utime(folder / f"{stem}.mp3", ns=(newer_ns, newer_ns))
    os.utime(folder / "clips" / "cold-open_c1.wav", ns=(clip_newer_ns, clip_newer_ns))
    os.utime(folder / "bounces" / "range.wav", ns=(clip_newer_ns, clip_newer_ns))

    res = client.get("/api/export/files", params={"path": str(ws.path)})

    assert res.status_code == 200
    body = res.json()
    assert body["last_exported_at"] == "2023-11-15T00:13:20Z"
    assert str(ws.path.parent) not in res.text


def test_host_listing_sets_last_exported_at_none_without_canonical_audio(ws, client) -> None:
    export = ws.project.export_dir()
    stem = sanitize_export_stem(ws.project.name)
    export.mkdir(parents=True, exist_ok=True)
    (export / f"{stem}.chapters.json").write_text(
        render_chapters_json(_chapters()), encoding="utf-8"
    )
    (export / "clips").mkdir()
    (export / "clips" / "cold-open_c1.wav").write_bytes(WAV[:512])
    (export / "bounces").mkdir()
    (export / "bounces" / "range.wav").write_bytes(WAV[:64])
    (export / f"{stem} - Part 1.mp3").write_bytes(MP3)
    TranscriptService(ws).export(["md", "srt"])

    res = client.get("/api/export/files", params={"path": str(ws.path)})

    assert res.status_code == 200
    body = res.json()
    assert body["files"]
    assert body["last_exported_at"] is None


def test_editor_listing_exposes_last_exported_at_and_updates_revision_on_audio_mtime_change(
    world,
) -> None:
    stem = sanitize_export_stem(world.ws.project.name)
    export = world.ws.project.export_dir()
    first_ns = 1_700_000_000 * 1_000_000_000
    second_ns = 1_700_003_600 * 1_000_000_000
    os.utime(export / f"{stem}.wav", ns=(first_ns, first_ns))
    os.utime(export / f"{stem}.mp3", ns=(first_ns, first_ns))

    host_body = world.client.get("/api/export/files", params={"path": str(world.ws.path)}).json()
    base = GUEST.format(token=world.tokens["editor"])
    guest_initial = world.client.get(base, params={"after": ""}).json()

    assert guest_initial["last_exported_at"] == host_body["last_exported_at"]
    assert guest_initial["last_exported_at"] == "2023-11-14T22:13:20Z"

    os.utime(export / f"{stem}.mp3", ns=(second_ns, second_ns))
    guest_updated = world.client.get(base, params={"after": guest_initial["revision"]}).json()

    assert guest_updated["revision"] != guest_initial["revision"]
    assert guest_updated["last_exported_at"] == "2023-11-14T23:13:20Z"


def test_desktop_save_copy_renames_overwrites_atomically_and_guards_export_dir(
    ws, folder, local, client, tmp_path, monkeypatch
) -> None:
    from podcast_mcp.gui.host_file_dialog import HOST_PICK_LOCK, HostPickResult

    destination_dir = tmp_path / "chosen"
    destination_dir.mkdir()
    renamed = destination_dir / "custom-name.mp3"
    seen_defaults: list[str] = []
    next_result: list[HostPickResult] = [HostPickResult(path=str(renamed))]

    def picker(default_name: str, *, title: str = "Save a copy") -> HostPickResult:
        assert title == "Save a copy"
        seen_defaults.append(default_name)
        return next_result[0]

    monkeypatch.setattr("podcast_mcp.gui.routes.export_files.pick_save_path", picker)
    name = f"{sanitize_export_stem(ws.project.name)}.mp3"
    payload = {"path": str(ws.path), "id": name}
    route = "/api/export/files/save-copy"
    original = (folder / name).read_bytes()

    assert client.post(route, json=payload).status_code == 403
    with HOST_PICK_LOCK:
        busy = local.post(route, json=payload)
    assert (busy.status_code, busy.headers[CODE]) == (409, "file_dialog_open")
    assert seen_defaults == []

    # Save with rename outside export/
    saved = local.post(route, json=payload)
    assert (saved.status_code, saved.json()) == (200, {"saved": True})
    assert seen_defaults == [name]
    assert renamed.read_bytes() == original
    assert list(destination_dir.iterdir()) == [renamed]

    # Overwrite an existing file outside export/ atomically
    renamed.write_bytes(b"existing bytes")
    overwritten = local.post(route, json=payload)
    assert (overwritten.status_code, overwritten.json()) == (200, {"saved": True})
    assert renamed.read_bytes() == original
    assert (folder / name).read_bytes() == original
    assert list(destination_dir.iterdir()) == [renamed]

    # Refuse direct path inside canonical export/
    next_result[0] = HostPickResult(path=str(folder / "new-copy.mp3"))
    refused_direct = local.post(route, json=payload)
    assert (refused_direct.status_code, refused_direct.headers[CODE]) == (
        409,
        "export_copy_in_export_dir",
    )
    assert not (folder / "new-copy.mp3").exists()

    # Refuse symlink outside export/ resolving into canonical export/
    symlink_into_export = destination_dir / "link-into-export.mp3"
    symlink_into_export.symlink_to(folder / name)
    next_result[0] = HostPickResult(path=str(symlink_into_export))
    refused_symlink = local.post(route, json=payload)
    assert (refused_symlink.status_code, refused_symlink.headers[CODE]) == (
        409,
        "export_copy_in_export_dir",
    )
    assert (folder / name).read_bytes() == original

    # Refuse symlink inside export/ pointing outside export/
    outside_target = destination_dir / "outside-target.mp3"
    outside_target.write_bytes(b"keep me")
    symlink_in_export = folder / "link-out.mp3"
    symlink_in_export.symlink_to(outside_target)
    next_result[0] = HostPickResult(path=str(symlink_in_export))
    refused_in_export_link = local.post(route, json=payload)
    assert (refused_in_export_link.status_code, refused_in_export_link.headers[CODE]) == (
        409,
        "export_copy_in_export_dir",
    )
    assert outside_target.read_bytes() == b"keep me"

    # Refuse directory target and missing parent directory
    next_result[0] = HostPickResult(path=str(destination_dir))
    refused_dir = local.post(route, json=payload)
    assert (refused_dir.status_code, refused_dir.headers[CODE]) == (409, "export_copy_failed")

    next_result[0] = HostPickResult(path=str(tmp_path / "missing-parent" / "copy.mp3"))
    refused_missing = local.post(route, json=payload)
    assert (refused_missing.status_code, refused_missing.headers[CODE]) == (
        409,
        "export_copy_failed",
    )

    # Picker unavailable maps to export_copy_no_picker
    next_result[0] = HostPickResult(unavailable=True, detail="no dialog")
    no_picker = local.post(route, json=payload)
    assert (no_picker.status_code, no_picker.headers[CODE]) == (409, "export_copy_no_picker")
    assert no_picker.json()["detail"] == "This computer couldn't open a save dialog."


def test_desktop_save_copy_cancel_does_not_write(ws, folder, local, monkeypatch) -> None:
    from podcast_mcp.gui.host_file_dialog import HostPickResult

    monkeypatch.setattr(
        "podcast_mcp.gui.routes.export_files.pick_save_path",
        lambda *_args, **_kwargs: HostPickResult(cancelled=True),
    )
    name = f"{sanitize_export_stem(ws.project.name)}.mp3"
    contents = list(folder.iterdir())
    response = local.post("/api/export/files/save-copy", json={"path": str(ws.path), "id": name})
    assert (response.status_code, response.json()) == (200, {"saved": False})
    assert list(folder.iterdir()) == contents


@pytest.mark.parametrize("suffix", [".mp3", ".chapters.json"])
def test_save_copy_accepts_maximum_export_stem(ws, tmp_path, suffix: str) -> None:
    name = "a" * MAX_EXPORT_STEM_BYTES + suffix
    source = tmp_path / name
    source.write_bytes(b"synthetic export")
    stamp = source.stat()
    listed = ServedFile(
        name, "audio", source, "application/octet-stream", stamp.st_mtime_ns, stamp.st_size
    )
    destination = tmp_path / "chosen"
    destination.mkdir()
    target = destination / name

    ExportFilesService(ws, host_files=True).save_copy(listed, target)

    assert target.read_bytes() == source.read_bytes()
    assert list(destination.iterdir()) == [target]


def test_save_copy_preserves_existing_file_when_source_changes_mid_copy(ws, tmp_path) -> None:
    source = tmp_path / "source.mp3"
    source.write_bytes(b"original export")
    stamp = source.stat()
    listed = ServedFile(
        "source.mp3", "audio", source, "application/octet-stream", stamp.st_mtime_ns, stamp.st_size
    )
    destination_dir = tmp_path / "chosen"
    destination_dir.mkdir()
    target = destination_dir / "copy.mp3"
    target.write_bytes(b"keep existing bytes")
    source.write_bytes(b"changed export content")

    with pytest.raises(CodedFileNotFoundError) as exc_info:
        ExportFilesService(ws, host_files=True).save_copy(listed, target)

    assert exc_info.value.code == "export_copy_changed"
    assert target.read_bytes() == b"keep existing bytes"
    assert list(destination_dir.iterdir()) == [target]
