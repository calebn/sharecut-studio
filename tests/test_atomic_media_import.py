"""Atomic external media batch import, crash recovery, cancel cleanup, and 1-step Undo/Redo (#3115)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from actors import HOST_PERSON
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import document as mcp_document
from podcast_mcp.models import SavedDocumentCommand, load_project, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.document_sync import (
    DocumentCommand,
    DocumentSyncService,
    document_db_path,
)
from podcast_mcp.services.media.import_staging import (
    cancel_staged_batch,
    staged_batch_dir,
)
from podcast_mcp.services.media.media_store import write_upload_chunk
from podcast_mcp.services.session_sync import cached_sync_store
from podcast_mcp.util.coded_error import CodedValueError


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _empty_project(tmp_path: Path, name: str = "empty_ep") -> Path:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / name, name=name)
    return ws.path


def _edit_ops(ws: ProjectWorkspace) -> list[str]:
    return [e.operation for e in ws.project.history.entries if e.operation is not None]


def _make_wav(path: Path, *, freq: int = 440, duration_sec: float = 1.0) -> Path:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    subprocess.run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={duration_sec}",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def _make_mp3(path: Path, *, freq: int = 660, duration_sec: float = 1.2) -> Path:
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    subprocess.run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={duration_sec}",
            "-ac",
            "1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "64k",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def _stage_http(
    client: TestClient,
    project_path: Path,
    *,
    batch_id: str,
    filename: str,
    data: bytes,
    chunk_size: int | None = None,
) -> dict:
    if chunk_size is None or len(data) <= chunk_size:
        res = client.post(
            f"/api/media/upload?path={project_path}&filename={filename}&stage_only=true&batch_id={batch_id}",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert res.status_code == 200, res.text
        return res.json()
    chunks = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]
    upload_id = None
    last: dict = {}
    for idx, chunk in enumerate(chunks):
        url = (
            f"/api/media/upload?path={project_path}&filename={filename}"
            f"&chunk_index={idx}&total_chunks={len(chunks)}&stage_only=true&batch_id={batch_id}"
        )
        if upload_id:
            url += f"&upload_id={upload_id}"
        res = client.post(url, content=chunk, headers={"Content-Type": "application/octet-stream"})
        assert res.status_code == 200, res.text
        last = res.json()
        upload_id = last.get("upload_id")
    return last


def _guest_tokens(minimal_project: Path, sample_wav: Path):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="AtomicImport")
    view_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("viewer", with_mcp=True),
    )["token"]
    comment_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("commenter", with_mcp=True),
    )["token"]
    edit_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )["token"]
    return TestClient(create_app()), view_tok, comment_tok, edit_tok


def test_atomic_batch_import_single_multi_and_replace_with_1_step_undo_redo_across_restart(
    tmp_path: Path,
):
    """Single, multi-file, and replacement + extra commit in ONE history step and undo/redo cleanly across restart."""
    project_path = _empty_project(tmp_path, "ep_atomic")
    wav1 = _make_wav(tmp_path / "host.wav", freq=440, duration_sec=1.0)
    mp3_2 = _make_mp3(tmp_path / "guest.mp3", freq=660, duration_sec=1.5)
    wav3 = _make_wav(tmp_path / "host_take2.wav", freq=880, duration_sec=0.8)
    wav4 = _make_wav(tmp_path / "extra.wav", freq=520, duration_sec=0.6)

    orig_hashes = {p.name: _sha256(p) for p in (wav1, mp3_2, wav3, wav4)}
    client = TestClient(create_app(served_project=None))
    ws_root = ProjectWorkspace.open(project_path).project.workspace_path()

    # 1) Multi-file new import (including chunked upload) -> ZERO files in raw/ during staging!
    batch1 = "aa11bb22cc330001"
    st1 = _stage_http(
        client,
        project_path,
        batch_id=batch1,
        filename="host.wav",
        data=wav1.read_bytes(),
        chunk_size=32_768,
    )
    st2 = _stage_http(
        client,
        project_path,
        batch_id=batch1,
        filename="guest.mp3",
        data=mp3_2.read_bytes(),
    )
    assert st1["complete"] is True and st1["stage_id"].startswith(f"{batch1}/")
    assert st2["complete"] is True and st2["stage_id"].startswith(f"{batch1}/")
    assert "rel_path" not in st1
    assert not (ws_root / "raw").exists() or list((ws_root / "raw").iterdir()) == []
    assert staged_batch_dir(ws_root, batch1).is_dir()

    # Commit ONE ImportMediaBatch
    res = client.post(
        f"/api/document/command?path={project_path}",
        json={
            "type": "ImportMediaBatch",
            "client_id": "tab-host",
            "role": "viewer",
            "client_seq": 1,
            "command_id": "cmd-batch-1",
            "payload": {
                "batch_id": batch1,
                "items": [
                    {"stage_id": st1["stage_id"], "track_id": "host", "label": "Host"},
                    {"stage_id": st2["stage_id"], "track_id": "guest", "label": "Guest"},
                ],
            },
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert not staged_batch_dir(ws_root, batch1).exists()

    ws = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws.project.tracks] == ["host", "guest"]
    assert _edit_ops(ws) == ["import_media_batch"]
    host_track = ws.project.track_by_id("host")
    guest_track = ws.project.track_by_id("guest")
    assert host_track is not None and host_track.media is not None
    assert guest_track is not None and guest_track.media is not None
    host_orig_raw = host_track.media.path
    guest_orig_raw = guest_track.media.path
    assert _sha256(ws_root / host_orig_raw) == orig_hashes["host.wav"]
    assert _sha256(ws_root / guest_orig_raw) == orig_hashes["guest.mp3"]
    assert ws.project.timeline.duration_sec == pytest.approx(
        guest_track.media.duration_sec,
        abs=0.05,
    )

    # 2) Replacement + additional file in ONE atomic ImportMediaBatch (with duplicate track_id collision)
    batch2 = "aa11bb22cc330002"
    st3 = _stage_http(
        client, project_path, batch_id=batch2, filename="host_take2.wav", data=wav3.read_bytes()
    )
    st4 = _stage_http(
        client, project_path, batch_id=batch2, filename="extra.wav", data=wav4.read_bytes()
    )
    res2 = client.post(
        f"/api/document/command?path={project_path}",
        json={
            "type": "ImportMediaBatch",
            "client_id": "tab-host",
            "role": "viewer",
            "client_seq": 2,
            "command_id": "cmd-batch-2",
            "payload": {
                "batch_id": batch2,
                "items": [
                    {
                        "stage_id": st3["stage_id"],
                        "track_id": "host",
                        "replace_existing": True,
                    },
                    {
                        "stage_id": st4["stage_id"],
                        "track_id": "host",
                        "replace_existing": False,
                        "label": "Extra",
                    },
                ],
            },
        },
    )
    assert res2.status_code == 200, res2.text
    assert not staged_batch_dir(ws_root, batch2).exists()

    # Reopen from disk and verify state
    ws2 = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws2.project.tracks] == ["host", "guest", "host_2"]
    assert _edit_ops(ws2) == ["import_media_batch", "import_media_batch"]
    host_track2 = ws2.project.track_by_id("host")
    extra_track2 = ws2.project.track_by_id("host_2")
    assert host_track2 is not None and host_track2.media is not None
    assert extra_track2 is not None and extra_track2.media is not None
    host_new_raw = host_track2.media.path
    extra_raw = extra_track2.media.path
    assert host_new_raw != host_orig_raw
    assert (ws_root / host_orig_raw).is_file()  # historical raw preserved for Undo!
    assert _sha256(ws_root / host_new_raw) == orig_hashes["host_take2.wav"]
    assert _sha256(ws_root / extra_raw) == orig_hashes["extra.wav"]

    # 3) 1-Step Undo across fresh workspace reopen restores exact prior state!
    svc_undo = DocumentSyncService.open(project_path)
    head_after_batch2 = ws2.project.history.head_id()
    svc_undo.submit(
        DocumentCommand(
            type="UndoHistory",
            payload={"expected_head_id": head_after_batch2, "rerender": False},
            client_id="tab-host",
            role="viewer",
            client_seq=3,
        ),
        actor=HOST_PERSON,
    )
    ws_after_undo = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_after_undo.project.tracks] == ["host", "guest"]
    host_after_undo = ws_after_undo.project.track_by_id("host")
    assert host_after_undo is not None and host_after_undo.media is not None
    assert host_after_undo.media.path == host_orig_raw
    assert _sha256(ws_root / host_orig_raw) == orig_hashes["host.wav"]

    # 4) 1-Step Redo across fresh workspace reopen restores exact replacement + extra!
    svc_redo = DocumentSyncService.open(project_path)
    head_after_undo = ws_after_undo.project.history.head_id()
    svc_redo.submit(
        DocumentCommand(
            type="RedoHistory",
            payload={"expected_head_id": head_after_undo, "rerender": False},
            client_id="tab-host",
            role="viewer",
            client_seq=4,
        ),
        actor=HOST_PERSON,
    )
    ws_after_redo = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_after_redo.project.tracks] == ["host", "guest", "host_2"]
    host_after_redo = ws_after_redo.project.track_by_id("host")
    extra_after_redo = ws_after_redo.project.track_by_id("host_2")
    assert host_after_redo is not None and host_after_redo.media is not None
    assert extra_after_redo is not None and extra_after_redo.media is not None
    assert host_after_redo.media.path == host_new_raw
    assert extra_after_redo.media.path == extra_raw

    # Source files untouched (SHA-256 invariant)
    for src in (wav1, mp3_2, wav3, wav4):
        assert _sha256(src) == orig_hashes[src.name]


def test_invalid_middle_file_leaves_zero_raw_zero_tracks_zero_history_and_retry_succeeds(
    tmp_path: Path,
):
    """[valid1, corrupt, valid2] rejects corrupt in staging, cancel cleans batch, project/raw/history untouched, retry succeeds."""
    project_path = _empty_project(tmp_path, "ep_invalid_mid")
    wav1 = _make_wav(tmp_path / "good1.wav", freq=440, duration_sec=0.8)
    wav2 = _make_wav(tmp_path / "good2.wav", freq=660, duration_sec=0.8)
    client = TestClient(create_app(served_project=None))
    ws_root = ProjectWorkspace.open(project_path).project.workspace_path()

    # Pre-seed another unrelated staging batch to prove cancel never touches other batches
    other_batch = "deadbeef_0001"
    _stage_http(
        client, project_path, batch_id=other_batch, filename="keep.wav", data=wav1.read_bytes()
    )

    bad_batch = "badcafe_0001"
    ok1 = _stage_http(
        client, project_path, batch_id=bad_batch, filename="good1.wav", data=wav1.read_bytes()
    )
    assert ok1["complete"] is True
    # Corrupt middle file fails staging with invalid_audio
    res_bad = client.post(
        f"/api/media/upload?path={project_path}&filename=corrupt.wav&stage_only=true&batch_id={bad_batch}",
        content=b"not a playable wav at all",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res_bad.status_code == 400
    assert res_bad.headers["x-sharecut-error-code"] == "invalid_audio"

    # Cancel batch via DELETE route
    res_cancel = client.delete(f"/api/media/upload/{bad_batch}?path={project_path}")
    assert res_cancel.status_code == 200, res_cancel.text
    assert res_cancel.json() == {"cancelled": True, "batch_id": bad_batch}
    assert not staged_batch_dir(ws_root, bad_batch).exists()
    # Unrelated batch stays untouched!
    assert staged_batch_dir(ws_root, other_batch).is_dir()

    ws = ProjectWorkspace.open(project_path)
    assert ws.project.tracks == []
    assert _edit_ops(ws) == []
    assert not (ws_root / "raw").exists() or list((ws_root / "raw").iterdir()) == []

    # Retry cleanly with valid files -> 1 history step!
    retry_batch = "beefcafe_0001"
    r1 = _stage_http(
        client, project_path, batch_id=retry_batch, filename="good1.wav", data=wav1.read_bytes()
    )
    r2 = _stage_http(
        client, project_path, batch_id=retry_batch, filename="good2.wav", data=wav2.read_bytes()
    )
    commit = client.post(
        f"/api/document/command?path={project_path}",
        json={
            "type": "ImportMediaBatch",
            "client_id": "tab-host",
            "role": "viewer",
            "client_seq": 1,
            "payload": {
                "batch_id": retry_batch,
                "items": [
                    {"stage_id": r1["stage_id"], "label": "Good 1"},
                    {"stage_id": r2["stage_id"], "label": "Good 2"},
                ],
            },
        },
    )
    assert commit.status_code == 200, commit.text
    ws_after = ProjectWorkspace.open(project_path)
    assert len(ws_after.project.tracks) == 2
    assert _edit_ops(ws_after) == ["import_media_batch"]
    assert not staged_batch_dir(ws_root, retry_batch).exists()


def test_a_new_track_is_named_after_a_file_whose_letters_its_id_cannot_hold(tmp_path: Path):
    project_path = _empty_project(tmp_path, "ep_names")
    wav = _make_wav(tmp_path / "a.wav", freq=440, duration_sec=1.0).read_bytes()
    client = TestClient(create_app())
    items = []
    for name, track_id in (
        ("سارة", "track"),
        ("音频", "track_2"),
        ("音频", "track_3"),
        ("Sarah", "sarah"),
    ):
        staged = _stage_http(
            client, project_path, batch_id="beefcafe_0002", filename=f"{name}.wav", data=wav
        )
        items.append({"stage_id": staged["stage_id"], "track_id": track_id, "label": name})
    res = client.post(
        f"/api/document/command?path={project_path}",
        json={
            "type": "ImportMediaBatch",
            "client_id": "tab-host",
            "role": "viewer",
            "client_seq": 1,
            "payload": {"batch_id": "beefcafe_0002", "items": items},
        },
    )
    assert res.status_code == 200, res.text
    tracks = ProjectWorkspace.open(project_path).project.tracks
    assert [(t.speaker, t.media.path) for t in tracks] == [
        ("سارة", "raw/سارة.wav"),
        ("音频", "raw/音频.wav"),
        ("音频 2", "raw/音频_2.wav"),
        ("sarah", "raw/Sarah.wav"),
    ]


def test_cancel_and_path_traversal_guards_host_and_guest_editor(
    minimal_project: Path, sample_wav: Path
):
    """Host and guest Editor cancel staged batches cleanly; Viewer/Commenter refused 403; traversal fails closed."""
    client, view_tok, comment_tok, edit_tok = _guest_tokens(minimal_project, sample_wav)
    ws_root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    data = sample_wav.read_bytes()

    # Path traversal / invalid batch_id fails closed
    for bad_id in ("short", "..", "bad/slash", "../raw", "a" * 65, "invalid!chars"):
        with pytest.raises(CodedValueError) as exc:
            cancel_staged_batch(ws_root, bad_id)
        assert exc.value.code == "invalid_batch_id"
        res_host = client.delete(f"/api/media/upload/{bad_id}?path={minimal_project}")
        assert res_host.status_code in (400, 404)

    # Guest Viewer and Commenter cannot stage or cancel
    batch_guest = "abcd1234_0001"
    for denied_tok in (view_tok, comment_tok):
        r_up = client.post(
            f"/api/review/{denied_tok}/daw/media/upload?filename=g.wav&stage_only=true&batch_id={batch_guest}",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r_up.status_code == 403
        r_del = client.delete(f"/api/review/{denied_tok}/daw/media/upload/{batch_guest}")
        assert r_del.status_code == 403

    # Guest Editor stages a chunked upload partially, cancels mid-upload -> .parts removed!
    mid = len(data) // 2
    r_part = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=g.wav&chunk_index=0&total_chunks=2&stage_only=true&batch_id={batch_guest}",
        content=data[:mid],
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r_part.status_code == 200, r_part.text
    assert r_part.json()["complete"] is False
    assert staged_batch_dir(ws_root, batch_guest).is_dir()

    r_cancel = client.delete(f"/api/review/{edit_tok}/daw/media/upload/{batch_guest}")
    assert r_cancel.status_code == 200, r_cancel.text
    assert r_cancel.json() == {"cancelled": True, "batch_id": batch_guest}
    assert not staged_batch_dir(ws_root, batch_guest).exists()

    # Idempotent cancel on already-removed batch returns cancelled: False
    r_cancel2 = client.delete(f"/api/review/{edit_tok}/daw/media/upload/{batch_guest}")
    assert r_cancel2.status_code == 200
    assert r_cancel2.json() == {"cancelled": False, "batch_id": batch_guest}

    # Guest Editor stages and commits ImportMediaBatch cleanly
    batch_guest2 = "abcd1234_0002"
    r_st = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=g.wav&stage_only=true&batch_id={batch_guest2}",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r_st.status_code == 200, r_st.text
    stage_id = r_st.json()["stage_id"]
    r_cmd = client.post(
        f"/api/review/{edit_tok}/daw/document/command",
        json={
            "type": "ImportMediaBatch",
            "client_id": "guest-ed",
            "role": "guest",
            "client_seq": 1,
            "payload": {
                "batch_id": batch_guest2,
                "items": [{"stage_id": stage_id, "label": "Guest Import"}],
            },
        },
    )
    assert r_cmd.status_code == 200, r_cmd.text
    assert not staged_batch_dir(ws_root, batch_guest2).exists()
    ws_after = ProjectWorkspace.open(minimal_project)
    assert any(t.label == "Guest Import" for t in ws_after.project.tracks)


def test_commit_failure_rolls_back_only_newly_published_raw_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """If ws.mutate raises before commit lands, ONLY newly published raw files are unlinked; pre-existing raw stays intact."""
    project_path = _empty_project(tmp_path, "ep_commit_fail")
    wav1 = _make_wav(tmp_path / "existing.wav", freq=440, duration_sec=0.6)
    wav2 = _make_wav(tmp_path / "incoming.wav", freq=660, duration_sec=0.6)
    ws = ProjectWorkspace.open(project_path)
    ws_root = ws.project.workspace_path()

    # Seed pre-existing raw file
    raw_dir = ws_root / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    pre_existing = raw_dir / "existing.wav"
    pre_existing.write_bytes(wav1.read_bytes())
    pre_hash = _sha256(pre_existing)

    batch_id = "fa11c0de_0001"
    staged = write_upload_chunk(
        ws_root,
        filename="incoming.wav",
        data=wav2.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_id,
        reserved=(),
    )
    assert staged["complete"] is True

    def explode_mutate(self, *args, **kwargs):
        raise RuntimeError("simulated disk error before commit")

    monkeypatch.setattr(ProjectWorkspace, "mutate", explode_mutate)

    svc = DocumentSyncService.open(project_path)
    with pytest.raises(RuntimeError, match="simulated disk error"):
        svc.submit(
            DocumentCommand(
                type="ImportMediaBatch",
                payload={
                    "batch_id": batch_id,
                    "items": [{"stage_id": staged["stage_id"], "label": "Incoming"}],
                },
                client_id="tab-host",
                role="viewer",
                client_seq=1,
            ),
            actor=HOST_PERSON,
        )

    assert pre_existing.is_file()
    assert _sha256(pre_existing) == pre_hash
    assert list(raw_dir.glob("incoming*.wav")) == []
    ws_reopened = ProjectWorkspace.open(project_path)
    assert ws_reopened.project.tracks == []
    assert _edit_ops(ws_reopened) == []


def test_crash_point_3_saved_without_journal_reconciles_cleans_staging_and_dedupes_retry(
    tmp_path: Path,
):
    """Crash point 3: project saved with document_sync.last_command, document.db missing row, import_<batch_id> left on disk."""
    project_path = _empty_project(tmp_path, "ep_crash3")
    wav = _make_wav(tmp_path / "crash3.wav", freq=440, duration_sec=0.8)
    ws = ProjectWorkspace.open(project_path)
    ws_root = ws.project.workspace_path()
    batch_id = "c3a50003_0001"
    staged = write_upload_chunk(
        ws_root,
        filename="crash3.wav",
        data=wav.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_id,
        reserved=(),
    )
    assert staged["complete"] is True
    payload = {
        "batch_id": batch_id,
        "items": [
            {
                "stage_id": staged["stage_id"],
                "track_id": "crash3",
                "replace_existing": False,
                "label": "Crash3",
                "role": "dialogue",
                "speaker": None,
            }
        ],
    }

    # Commit via handler directly while simulating crash BEFORE journal append & BEFORE staging cleanup
    from podcast_mcp.services.document_sync.handlers.media_import import commit_media_import_batch

    ws.project.document_sync.last_command = SavedDocumentCommand(
        command_id="cmd-crash-3",
        client_id="tab-host",
        client_seq=1,
        role="viewer",
        type="ImportMediaBatch",
        payload=payload,
        causation_id=None,
        base_server_seq=0,
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        commit_media_import_batch(ws, batch_id=batch_id, items=payload["items"])
    # Recreate staging dir to simulate crash happening before post-commit cleanup
    leftover_dir = staged_batch_dir(ws_root, batch_id)
    leftover_dir.mkdir(parents=True, exist_ok=True)
    (leftover_dir / "leftover.tmp").write_bytes(b"stale")
    assert not document_db_path(ws.project).exists()

    # Reopen from disk and retry the exact same command_id
    svc = DocumentSyncService.open(project_path)
    retry = svc.submit(
        DocumentCommand(
            type="ImportMediaBatch",
            payload=payload,
            client_id="tab-host",
            role="viewer",
            client_seq=1,
            command_id="cmd-crash-3",
        ),
        actor=HOST_PERSON,
    )
    assert retry["ok"] is True
    assert retry.get("idempotent") is True
    assert not leftover_dir.exists()

    ws_reopened = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_reopened.project.tracks] == ["crash3"]
    assert _edit_ops(ws_reopened) == ["import_media_batch"]
    store = cached_sync_store(document_db_path(ws_reopened.project))
    assert store.find_by_command_id("cmd-crash-3") is not None
    snap = store.get_snapshot()
    assert snap is not None and snap["server_seq"] == 1


def test_crash_point_4_after_journal_append_retry_is_idempotent_and_cleans_staging(
    tmp_path: Path,
):
    """Crash point 4: project saved AND journaled, response lost before HTTP reply -> retry is idempotent with 1 track & 1 history step."""
    project_path = _empty_project(tmp_path, "ep_crash4")
    wav = _make_wav(tmp_path / "crash4.wav", freq=520, duration_sec=0.8)
    ws_root = ProjectWorkspace.open(project_path).project.workspace_path()
    batch_id = "c4a50004_0001"
    staged = write_upload_chunk(
        ws_root,
        filename="crash4.wav",
        data=wav.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_id,
        reserved=(),
    )
    assert staged["complete"] is True
    payload = {
        "batch_id": batch_id,
        "items": [{"stage_id": staged["stage_id"], "track_id": "crash4", "label": "Crash4"}],
    }
    svc1 = DocumentSyncService.open(project_path)
    first = svc1.submit(
        DocumentCommand(
            type="ImportMediaBatch",
            payload=payload,
            client_id="tab-host",
            role="viewer",
            client_seq=1,
            command_id="cmd-crash-4",
        ),
        actor=HOST_PERSON,
    )
    assert first["ok"] is True
    assert first.get("idempotent") is not True

    # Simulate leftover staging dir from before post-commit cleanup
    leftover_dir = staged_batch_dir(ws_root, batch_id)
    leftover_dir.mkdir(parents=True, exist_ok=True)
    (leftover_dir / "leftover.tmp").write_bytes(b"stale")

    # Reopen from disk and retry with same command_id
    svc2 = DocumentSyncService.open(project_path)
    retry = svc2.submit(
        DocumentCommand(
            type="ImportMediaBatch",
            payload=payload,
            client_id="tab-host",
            role="viewer",
            client_seq=1,
            command_id="cmd-crash-4",
        ),
        actor=HOST_PERSON,
    )
    assert retry["ok"] is True
    assert retry.get("idempotent") is True
    assert not leftover_dir.exists()

    ws_reopened = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_reopened.project.tracks] == ["crash4"]
    assert _edit_ops(ws_reopened) == ["import_media_batch"]


def test_cli_and_mcp_stage_before_commit_and_1_step_undo_redo(
    tmp_path: Path,
):
    """CLI podcast episode add-track, podcast doc submit, and MCP track_add / track_set_media_tool / submit_document_command_tool reject invalid audio with zero raw/ leak and undo/redo cleanly."""
    project_path = _empty_project(tmp_path, "ep_cli_mcp")
    wav1 = _make_wav(tmp_path / "cli_host.wav", freq=440, duration_sec=0.7)
    wav2 = _make_wav(tmp_path / "mcp_swap.wav", freq=700, duration_sec=0.9)
    corrupt = tmp_path / "broken.wav"
    corrupt.write_bytes(b"corrupt audio bytes")
    ws_root = ProjectWorkspace.open(project_path).project.workspace_path()

    # 1) Invalid audio via EpisodeService.add_track & MCP track_add leaves ZERO files in raw/ and ZERO history!
    ws = ProjectWorkspace.open(project_path)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        EpisodeService(ws).add_track("bad", str(corrupt))
    assert not (ws_root / "raw").exists() or list((ws_root / "raw").iterdir()) == []
    assert _edit_ops(ProjectWorkspace.open(project_path)) == []

    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        mcp_server.track_add(str(project_path), "bad_mcp", str(corrupt))
    assert not (ws_root / "raw").exists() or list((ws_root / "raw").iterdir()) == []
    assert _edit_ops(ProjectWorkspace.open(project_path)) == []

    # 2) Valid CLI `podcast episode add-track` -> 1 history step, undo/redo works across restart
    runner = CliRunner()
    res_cli = runner.invoke(
        cli_app,
        [
            "episode",
            "add-track",
            "--project",
            str(project_path),
            "--id",
            "host",
            "--file",
            str(wav1),
            "--label",
            "Host",
        ],
    )
    assert res_cli.exit_code == 0, res_cli.output
    ws_cli = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_cli.project.tracks] == ["host"]
    assert _edit_ops(ws_cli) == ["add_track"]
    cli_host = ws_cli.project.track_by_id("host")
    assert cli_host is not None and cli_host.media is not None
    orig_raw = cli_host.media.path

    # 3) Invalid audio on set_track_media leaves zero leaked raw/ files and preserves original track media!
    raw_before = sorted(p.name for p in (ws_root / "raw").iterdir())
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        EpisodeService(ProjectWorkspace.open(project_path)).set_track_media("host", str(corrupt))
    assert sorted(p.name for p in (ws_root / "raw").iterdir()) == raw_before

    # 4) Valid MCP track_set_media_tool -> 1 step, undo restores original media across restart
    res_swap = mcp_server.track_set_media_tool(str(project_path), "host", str(wav2))
    assert "host" in str(res_swap)
    ws_swapped = ProjectWorkspace.open(project_path)
    assert _edit_ops(ws_swapped) == ["add_track", "set_track_media"]
    swapped_host = ws_swapped.project.track_by_id("host")
    assert swapped_host is not None and swapped_host.media is not None
    swapped_raw = swapped_host.media.path
    assert swapped_raw != orig_raw

    # Undo & redo via CLI across fresh workspace reopen
    res_undo = runner.invoke(cli_app, ["undo", "--project", str(project_path)])
    assert res_undo.exit_code == 0, res_undo.output
    ws_undone = ProjectWorkspace.open(project_path)
    undone_host = ws_undone.project.track_by_id("host")
    assert undone_host is not None and undone_host.media is not None
    assert undone_host.media.path == orig_raw
    res_redo = runner.invoke(cli_app, ["redo", "--project", str(project_path)])
    assert res_redo.exit_code == 0, res_redo.output
    ws_redone = ProjectWorkspace.open(project_path)
    redone_host = ws_redone.project.track_by_id("host")
    assert redone_host is not None and redone_host.media is not None
    assert redone_host.media.path == swapped_raw

    # 5) Generic MCP submit_document_command_tool and CLI `podcast doc submit` reach ImportMediaBatch
    batch_mcp = "abcd0001_0001"
    st_mcp = write_upload_chunk(
        ws_root,
        filename="mcp_extra.wav",
        data=wav1.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_mcp,
        reserved=(),
    )
    assert st_mcp["complete"] is True
    out_mcp = json.loads(
        mcp_document.submit_document_command_tool(
            str(project_path),
            "ImportMediaBatch",
            {
                "batch_id": batch_mcp,
                "items": [{"stage_id": st_mcp["stage_id"], "label": "MCP Extra"}],
            },
        )
    )
    assert out_mcp["ok"] is True
    assert not staged_batch_dir(ws_root, batch_mcp).exists()

    batch_cli = "abcd0002_0002"
    st_cli = write_upload_chunk(
        ws_root,
        filename="cli_extra.wav",
        data=wav2.read_bytes(),
        upload_id=None,
        chunk_index=0,
        total_chunks=1,
        stage_only=True,
        batch_id=batch_cli,
        reserved=(),
    )
    assert st_cli["complete"] is True
    cli_payload = json.dumps(
        {"batch_id": batch_cli, "items": [{"stage_id": st_cli["stage_id"], "label": "CLI Extra"}]}
    )
    res_doc = runner.invoke(
        cli_app,
        [
            "doc",
            "submit",
            "ImportMediaBatch",
            "--project",
            str(project_path),
            "--payload",
            cli_payload,
        ],
    )
    assert res_doc.exit_code == 0, res_doc.output
    ws_final = ProjectWorkspace.open(project_path)
    assert [t.id for t in ws_final.project.tracks] == ["host", "mcp_extra", "cli_extra"]
    assert not staged_batch_dir(ws_root, batch_cli).exists()
