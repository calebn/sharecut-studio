"""Media store upload helpers and GUI upload routes."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines.ffmpeg import LATE_MPEG_AUDIO_MESSAGE, FFmpegEngine, LateMpegAudioError
from podcast_mcp.engines.media_names import is_reserved_raw_path
from podcast_mcp.engines.video_ingest_plan import AUDIO_MEDIA_EXTENSIONS
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.media.import_staging import stage_complete_upload
from podcast_mcp.services.media.media_store import (
    _finalize_upload,
    claim_raw_path,
    gui_media_chunk_max_bytes,
    safe_audio_filename,
    write_complete_upload,
    write_upload_chunk,
)
from podcast_mcp.util.coded_error import CodedValueError


def test_the_browser_takes_the_same_audio_files_as_the_server() -> None:
    labels = Path(__file__).parents[1] / "gui/web/src/ingest/dropLabels.ts"
    listed = labels.read_text(encoding="utf-8").split("AUDIO_INGEST_EXTENSIONS = [")[1]
    assert set(re.findall(r'"(\.\w+)"', listed.split("]")[0])) == AUDIO_MEDIA_EXTENSIONS


@pytest.mark.parametrize(("name", "codec"), [("PTT.opus", "libopus"), ("memo.aac", "aac")])
def test_a_phone_voice_note_is_staged_at_its_own_length(
    tmp_path: Path, name: str, codec: str
) -> None:
    source = tmp_path / name
    # Loud, then silent: a raw .aac declares no length, and one guessed from its bitrate is wrong.
    sound = "aevalsrc='0.8*(random(0)*2-1)*lt(t,2)':d=12:s=48000"
    args = ["-v", "error", "-f", "lavfi", "-i", sound, "-c:a", codec, str(source)]
    subprocess.run([FFmpegEngine().ffmpeg, *args], check=True)
    staged = stage_complete_upload(
        tmp_path, batch_id="deadbeef0001", filename=name, data=source.read_bytes()
    )
    assert staged["duration_sec"] == pytest.approx(12, abs=0.1)


def test_safe_audio_filename_rejects_exe():
    with pytest.raises(ValueError, match="unsupported"):
        safe_audio_filename("evil.exe")


@pytest.mark.parametrize("name", ["", ".wav", "日本", "日本.exe"])
def test_a_name_without_an_audio_type_is_refused(name: str) -> None:
    with pytest.raises(CodedValueError, match="unsupported audio type"):
        safe_audio_filename(name)


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("...x.flac", "x.flac"),
        ("سارة.wav", "سارة.wav"),
        ("李雷.mp3", "李雷.mp3"),
        ("Интервью 01.WAV", "Интервью_01.wav"),
        ("E\N{COMBINING ACUTE ACCENT}milie.wav", "Émilie.wav"),
        ("हिन्दी.m4a", "हिन्दी.m4a"),
        ("😀.wav", "audio.wav"),
        ("My take (1).wav ", "My_take_1.wav"),
        ("../../host.wav", "host.wav"),
        ("take.wav.\u200f", "take.wav"),
        ("con.wav", "con_file.wav"),
    ],
)
def test_safe_audio_filename_keeps_the_letters_of_any_language(name, kept):
    assert safe_audio_filename(name) == kept
    assert safe_audio_filename(kept) == kept


def test_a_name_in_two_unicode_spellings_is_one_file():
    decomposed = "raw/E\N{COMBINING ACUTE ACCENT}milie.wav"
    assert is_reserved_raw_path("raw/Émilie.wav", {decomposed})


@pytest.mark.parametrize("letter", ["a", "é", "李", "𠮷"])
def test_safe_audio_filename_fits_a_long_name(letter):
    kept = safe_audio_filename(letter * 300 + ".wav")
    assert len(kept.encode()) <= 204
    assert safe_audio_filename(kept) == kept


def test_rewrite_share_html_edge_cases():
    from podcast_mcp.services.collaboration.tunnel import _rewrite_share_html

    assert _rewrite_share_html(b"", "tok") == b""
    assert _rewrite_share_html(b"<html></html>", "") == b"<html></html>"
    assert _rewrite_share_html(b"\xff\xfe", "tok") == b"\xff\xfe"
    out = _rewrite_share_html(b"<html><head></head><body></body></html>", "abc")
    assert b'<base href="/r/abc/"' in out


def test_sweep_pending_oserror_branches(minimal_project, monkeypatch, tmp_path):
    """OSError on upload entries is skipped (no global Path.stat patch — that flakes under xdist)."""
    import podcast_mcp.services.media.media_store as ms

    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    part = ms.uploads_dir(root) / "deadbeef02"
    part.mkdir(parents=True)
    (part / "chunk_00000").write_bytes(b"x")

    real_is_dir = Path.is_dir
    real_is_file = Path.is_file

    def boom_is_dir(self) -> bool:
        if "deadbeef02" in str(self):
            raise OSError("boom")
        return real_is_dir(self)

    def boom_is_file(self) -> bool:
        if "deadbeef02" in str(self):
            raise OSError("boom")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_dir", boom_is_dir)
    monkeypatch.setattr(Path, "is_file", boom_is_file)
    assert ms.sweep_stale_uploads(root, ttl_sec=0) == 0
    assert ms.pending_upload_bytes(root) == 0


def test_sweep_stale_uploads_and_quota(minimal_project, monkeypatch, tmp_path):
    from podcast_mcp.services.media.media_store import (
        pending_upload_bytes,
        sweep_stale_uploads,
        uploads_dir,
        write_upload_chunk,
    )

    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "8")
    monkeypatch.setenv("PODCAST_GUI_MEDIA_MAX_BYTES", "64")
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    assert sweep_stale_uploads(root / "missing-workspace-marker") == 0
    assert pending_upload_bytes(root / "missing-workspace-marker") == 0

    part = uploads_dir(root) / "deadbeef01"
    part.mkdir(parents=True)
    (part / "chunk_00000").write_bytes(b"x" * 4)
    # Non-dir sibling should be skipped by the sweep.
    (uploads_dir(root) / "not-a-dir.txt").write_text("x", encoding="utf-8")
    # Force mtime into the past
    old = time.time() - 7200
    os.utime(part, (old, old))
    assert sweep_stale_uploads(root, ttl_sec=3600) == 1
    assert not part.exists()

    monkeypatch.setattr(
        "podcast_mcp.services.media.media_store._PENDING_UPLOAD_QUOTA",
        10,
    )
    write_upload_chunk(
        root,
        filename="a.wav",
        data=b"a" * 4,
        upload_id="abcd1234",
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    assert pending_upload_bytes(root) >= 4
    with pytest.raises(ValueError, match="Import fewer files"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"b" * 8,
            upload_id="abcd1234",
            chunk_index=1,
            total_chunks=2,
            reserved=(),
        )


def test_write_complete_and_chunked(minimal_project, sample_wav, monkeypatch):
    probe_calls: list[tuple[Path, bool]] = []
    real_probe = FFmpegEngine.probe

    def capture_probe(engine, path: Path, *, untrusted: bool = False):
        probe_calls.append((path, untrusted))
        return real_probe(engine, path, untrusted=untrusted)

    monkeypatch.setattr(FFmpegEngine, "probe", capture_probe)
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    data = sample_wav.read_bytes()
    out = write_complete_upload(root, filename="host.wav", data=data, reserved=())
    assert out["rel_path"].startswith("raw/")
    assert (root / out["rel_path"]).is_file()
    assert out["duration_sec"] > 0
    assert probe_calls == [((root / out["rel_path"]).resolve(), True)]

    mid = len(data) // 2
    a = write_upload_chunk(
        root,
        filename="guest.wav",
        data=data[:mid],
        upload_id=None,
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    assert a["complete"] is False
    assert len(probe_calls) == 1
    uid = str(a["upload_id"])
    b = write_upload_chunk(
        root,
        filename="guest.wav",
        data=data[mid:],
        upload_id=uid,
        chunk_index=1,
        total_chunks=2,
        reserved=(),
    )
    assert b["complete"] is True
    assert (root / b["rel_path"]).is_file()
    assert probe_calls == [
        ((root / out["rel_path"]).resolve(), True),
        ((root / b["rel_path"]).resolve(), True),
    ]


def test_chunk_rejects_duplicate_index(minimal_project, sample_wav):
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    data = sample_wav.read_bytes()
    mid = len(data) // 2
    a = write_upload_chunk(
        root,
        filename="dup.wav",
        data=data[:mid],
        upload_id=None,
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    uid = str(a["upload_id"])
    with pytest.raises(ValueError, match="duplicate"):
        write_upload_chunk(
            root,
            filename="dup.wav",
            data=data[:mid],
            upload_id=uid,
            chunk_index=0,
            total_chunks=2,
            reserved=(),
        )


def test_chunk_assemble_streams_via_from_parts(minimal_project, sample_wav, monkeypatch):
    """Multi-chunk complete path must stream parts (not b"".join into RAM)."""
    import podcast_mcp.services.media.media_store as ms

    calls: list[int] = []
    real = ms.write_complete_upload_from_parts

    def spy(workspace_dir, *, filename, part_paths, reserved):
        calls.append(len(part_paths))
        return real(workspace_dir, filename=filename, part_paths=part_paths, reserved=reserved)

    monkeypatch.setattr(ms, "write_complete_upload_from_parts", spy)
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    data = sample_wav.read_bytes()
    mid = max(1, len(data) // 2)
    first = write_upload_chunk(
        root,
        filename="stream.wav",
        data=data[:mid],
        upload_id=None,
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    out = write_upload_chunk(
        root,
        filename="stream.wav",
        data=data[mid:],
        upload_id=str(first["upload_id"]),
        chunk_index=1,
        total_chunks=2,
        reserved=(),
    )
    assert out["complete"] is True
    assert calls == [2]
    assert (root / out["rel_path"]).is_file()


def test_chunk_rejects_assembled_oversize(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_MAX_BYTES", "40")
    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "24")
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    first = write_upload_chunk(
        root,
        filename="big.wav",
        data=b"a" * 24,
        upload_id=None,
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    uid = str(first["upload_id"])
    with pytest.raises(ValueError, match="over the limit"):
        write_upload_chunk(
            root,
            filename="big.wav",
            data=b"b" * 24,
            upload_id=uid,
            chunk_index=1,
            total_chunks=2,
            reserved=(),
        )


def test_host_media_upload_route(minimal_project, sample_wav):
    client = TestClient(create_app(served_project=None))
    data = sample_wav.read_bytes()
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=import.wav",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["complete"] is True
    assert body["rel_path"].startswith("raw/")


def test_host_media_upload_rejects_bad_ext(minimal_project):
    client = TestClient(create_app(served_project=None))
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=nope.txt",
        content=b"not audio",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 400


def test_host_media_upload_413_chunk(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "16")
    # Reloading env helper reads at call time
    assert gui_media_chunk_max_bytes() == 16
    client = TestClient(create_app(served_project=None))
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=a.wav&chunk_index=0&total_chunks=2",
        content=b"x" * 32,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 413


def _guest_share_client(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    from pathlib import Path

    from podcast_mcp.models import load_project, save_project
    from podcast_mcp.services.collaboration.review import ReviewService
    from podcast_mcp.services.collaboration.share import ShareService

    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="Upload")
    view_tok = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view", "mcp"],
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


def test_guest_media_upload_requires_edit(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    client, view_tok, comment_tok, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )
    data = sample_wav.read_bytes()
    for denied_tok in (view_tok, comment_tok):
        denied = client.post(
            f"/api/review/{denied_tok}/daw/media/upload?filename=g.wav",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert denied.status_code == 403
    ok = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=g.wav",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["complete"] is True
    assert ok.json()["rel_path"].startswith("raw/")


@pytest.mark.parametrize("total_chunks", [1, 2])
def test_write_upload_chunk_rejects_and_deletes_unverified_duration(
    minimal_project, tmp_path, total_chunks
):
    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    source = tmp_path / "forged.mkv"
    subprocess.run(
        [
            engine.ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=s=16x16:r=1:d=1",
            "-itsoffset",
            "700000",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:r=48000:duration=2",
            "-c:v",
            "ffv1",
            "-c:a",
            "pcm_s16le",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    data = source.read_bytes()
    split = len(data) // total_chunks
    upload_id = None

    with pytest.raises(CodedValueError):
        for index in range(total_chunks):
            result = write_upload_chunk(
                root,
                filename="forged.m4a",
                data=data[index * split :] if index == total_chunks - 1 else data[:split],
                upload_id=upload_id,
                chunk_index=index,
                total_chunks=total_chunks,
                reserved=(),
            )
            upload_id = result["upload_id"]

    assert list((root / "raw").glob("forged*.m4a")) == []


def test_upload_rejects_over_cap_declaration_without_a_packet_scan(
    minimal_project, sample_wav, monkeypatch
):
    from types import SimpleNamespace

    engine = FFmpegEngine()
    metadata = {
        "format": {"duration": "700002", "format_name": "mov,mp4,m4a"},
        "streams": [
            {"codec_type": "audio", "duration": "700002", "sample_rate": "48000", "channels": 1}
        ],
    }
    monkeypatch.setattr(
        "podcast_mcp.engines.ffmpeg.runtime.run",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=json.dumps(metadata), stderr=""),
    )

    def forbidden_scan(*_args, **_kwargs):
        pytest.fail("This fixture has a declared duration and must exercise the upload cap")

    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.runtime.popen", forbidden_scan)
    assert engine.probe(sample_wav).duration_estimated is False
    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    with pytest.raises(CodedValueError):
        write_complete_upload(
            root, filename="overcap.m4a", data=sample_wav.read_bytes(), reserved=()
        )
    assert list((root / "raw").glob("overcap*.m4a")) == []


def test_guest_upload_media_mcp_requires_edit(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    import base64

    from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc

    _client, view_tok, comment_tok, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )
    payload = {
        "filename": "g.wav",
        "data_base64": base64.b64encode(sample_wav.read_bytes()).decode("ascii"),
    }

    def _call(token: str, arguments: dict, req_id: int = 1):
        return handle_mcp_jsonrpc(
            token,
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": "guest_upload_media", "arguments": arguments},
            },
        )

    for denied_tok in (view_tok, comment_tok):
        denied = _call(denied_tok, payload)
        assert denied["error"]["code"] == -32003

    ok = _call(edit_tok, payload, req_id=2)
    assert "error" not in ok, ok
    body = json.loads(ok["result"]["content"][0]["text"])
    assert body["complete"] is True
    assert body["rel_path"].startswith("raw/")
    dumped = json.dumps(body)
    assert "/Users/" not in dumped

    bad_b64 = _call(edit_tok, {"filename": "g.wav", "data_base64": "not-base64!!"}, req_id=3)
    assert "error" in bad_b64


def test_claim_raw_path_takes_a_new_name_each_time(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    names = [claim_raw_path(root, "take.wav", ()).name for _ in range(3)]
    assert names == ["take.wav", "take_2.wav", "take_3.wav"]


def test_write_complete_rejects_empty_and_oversize(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_MAX_BYTES", "8")
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    with pytest.raises(ValueError, match="empty"):
        write_complete_upload(root, filename="a.wav", data=b"", reserved=())
    with pytest.raises(ValueError, match="over the limit"):
        write_complete_upload(root, filename="a.wav", data=b"x" * 16, reserved=())


def test_write_complete_rejects_unreadable_audio(minimal_project):
    import subprocess

    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    with pytest.raises(CodedValueError, match=r"^not a playable audio file$") as exc:
        write_complete_upload(root, filename="bad.wav", data=b"not a wav", reserved=())
    # ffprobe's error names the upload's host path: it is the cause, never the message.
    assert exc.value.code == "invalid_audio"
    assert isinstance(exc.value.__cause__, subprocess.CalledProcessError)
    raw = root / "raw"
    if raw.is_dir():
        assert list(raw.glob("bad*.wav")) == []


def test_finalize_upload_deletes_partial_and_reraises_unexpected_probe_failure(
    tmp_path, monkeypatch
):
    import podcast_mcp.services.media.media_store as ms

    dest = tmp_path / "partial.wav"
    dest.write_bytes(b"partial")
    boom = RuntimeError("probe exploded")

    class ExplodingEngine:
        def probe(self, *args, **kwargs):
            raise boom

    monkeypatch.setattr(ms, "FFmpegEngine", ExplodingEngine)
    with pytest.raises(RuntimeError) as exc:
        _finalize_upload(tmp_path, dest)
    assert exc.value is boom
    assert not dest.exists()


@pytest.fixture
def late_ts_bytes(tmp_path):
    eng = FFmpegEngine()
    if not eng.check_available()[0]:
        pytest.skip("ffmpeg not available")
    path = tmp_path / "late.ts"
    subprocess.run(
        [
            eng.ffmpeg,
            *["-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=8"],
            *["-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=440:r=44100:duration=2"],
            *["-map", "0:v", "-map", "1:a", "-c:v", "mpeg2video", "-c:a", "mp2", str(path)],
        ],
        check=True,
        capture_output=True,
    )
    return path.read_bytes()


def test_write_complete_names_a_late_mpeg_transport_stream(minimal_project, late_ts_bytes):
    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    with pytest.raises(LateMpegAudioError) as exc:
        write_complete_upload(root, filename="late.mp3", data=late_ts_bytes, reserved=())
    assert str(exc.value) == LATE_MPEG_AUDIO_MESSAGE
    assert exc.value.code == "invalid_audio"
    raw = root / "raw"
    if raw.is_dir():
        assert list(raw.glob("late*")) == []


def test_the_parts_of_a_long_file_leave_a_guest_room_for_edits(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    client, _view, _comment, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )
    counted: list[str] = []
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.review_share.rate_limit_share",
        lambda _token, kind: counted.append(kind),
    )
    for parts in (1, 2):
        client.post(
            f"/api/review/{edit_tok}/daw/media/upload?filename=g.wav&total_chunks={parts}",
            content=sample_wav.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
    assert counted == ["mutate", "guest_video_upload"]


def test_host_upload_of_a_late_mpeg_transport_stream_says_to_re_encode(
    minimal_project, late_ts_bytes
):
    client = TestClient(create_app(served_project=None))
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=late.mp3",
        content=late_ts_bytes,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == LATE_MPEG_AUDIO_MESSAGE
    assert res.headers["x-sharecut-error-code"] == "invalid_audio"
    raw = ProjectWorkspace.open(minimal_project).project.workspace_path() / "raw"
    if raw.is_dir():
        assert list(raw.glob("late*")) == []


def test_guest_upload_of_a_late_mpeg_transport_stream_stays_generic(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, late_ts_bytes
):
    client, _view, _comment, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )
    res = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=late.mp3",
        content=late_ts_bytes,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 400
    assert res.json() == {
        "detail": "This upload is not a playable audio file. Choose a supported audio file and try again."
    }
    assert res.headers["x-sharecut-error-code"] == "invalid_audio"


def test_write_complete_maps_a_probe_timeout_to_the_generic_message(
    minimal_project, sample_wav, monkeypatch
):
    def hang(self, path, untrusted=False):
        raise subprocess.TimeoutExpired([str(path), "-private"], 120.0)

    monkeypatch.setattr("podcast_mcp.services.media.media_store.FFmpegEngine.probe", hang)
    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    with pytest.raises(CodedValueError, match=r"^not a playable audio file$") as exc:
        write_complete_upload(root, filename="slow.wav", data=sample_wav.read_bytes(), reserved=())
    assert exc.value.code == "invalid_audio"
    assert isinstance(exc.value.__cause__, subprocess.TimeoutExpired)
    raw = root / "raw"
    if raw.is_dir():
        assert list(raw.glob("slow*")) == []


def test_write_complete_rejects_zero_duration(minimal_project, sample_wav, monkeypatch):
    from podcast_mcp.engines.ffmpeg import AudioProbe

    monkeypatch.setattr(
        "podcast_mcp.services.media.media_store.FFmpegEngine.probe",
        lambda self, path, untrusted=False: AudioProbe(
            duration_sec=0,
            sample_rate=48000,
            channels=1,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        ),
    )
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    with pytest.raises(CodedValueError, match="not a playable audio file"):
        write_complete_upload(
            root, filename="silent.wav", data=sample_wav.read_bytes(), reserved=()
        )


def test_write_upload_chunk_rejects_invalid_args(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "4")
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    with pytest.raises(ValueError, match="chunk exceeds"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"xxxxx",
            upload_id=None,
            chunk_index=0,
            total_chunks=2,
            reserved=(),
        )
    with pytest.raises(ValueError, match="total_chunks"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"x",
            upload_id=None,
            chunk_index=0,
            total_chunks=0,
            reserved=(),
        )
    with pytest.raises(ValueError, match="over the limit"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"x",
            upload_id=None,
            chunk_index=0,
            total_chunks=10**10,
            reserved=(),
        )
    with pytest.raises(ValueError, match="chunk_index"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"x",
            upload_id=None,
            chunk_index=2,
            total_chunks=2,
            reserved=(),
        )
    with pytest.raises(ValueError, match="invalid upload_id"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"x",
            upload_id="!!!",
            chunk_index=0,
            total_chunks=2,
            reserved=(),
        )


def test_write_upload_chunk_rejects_total_mismatch(minimal_project, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "64")
    ws = ProjectWorkspace.open(minimal_project)
    root = ws.project.workspace_path()
    first = write_upload_chunk(
        root,
        filename="a.wav",
        data=b"a" * 8,
        upload_id=None,
        chunk_index=0,
        total_chunks=2,
        reserved=(),
    )
    uid = str(first["upload_id"])
    with pytest.raises(ValueError, match="total_chunks mismatch"):
        write_upload_chunk(
            root,
            filename="a.wav",
            data=b"b" * 8,
            upload_id=uid,
            chunk_index=1,
            total_chunks=3,
            reserved=(),
        )


def test_host_media_upload_maps_probe_errors(minimal_project, monkeypatch):
    client = TestClient(create_app(served_project=None))

    def boom(*_args, **_kwargs):
        raise RuntimeError("ffprobe exploded")

    monkeypatch.setattr(
        "podcast_mcp.gui.routes.media.write_upload_chunk",
        boom,
    )
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=a.wav",
        content=b"x",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 400
    assert res.json() == {
        "detail": "This upload is not a playable audio file. Choose a supported audio file and try again."
    }
    assert "ffprobe exploded" not in res.text


def test_host_media_upload_maps_lock_timeout_to_project_busy(minimal_project, monkeypatch):
    client = TestClient(create_app(served_project=None))

    def boom(*_args, **_kwargs):
        from filelock import Timeout

        raise Timeout("/artifacts/episode.sharecut.lock")

    monkeypatch.setattr(
        "podcast_mcp.gui.routes.media.write_upload_chunk",
        boom,
    )
    res = client.post(
        f"/api/media/upload?path={minimal_project}&filename=a.wav",
        content=b"x",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 503
    assert res.headers["X-Sharecut-Error-Code"] == "project_busy"
    assert "/artifacts" not in res.json()["detail"]


def test_guest_media_upload_413_and_400(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setenv("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", "16")
    client, _view, _comment, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )
    too_big = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=a.wav",
        content=b"x" * 32,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert too_big.status_code == 413
    bad = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=nope.txt",
        content=b"x",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert bad.status_code == 400
    unreadable = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=bad.wav",
        content=b"not audio",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert unreadable.status_code == 400
    assert unreadable.json() == {
        "detail": "This upload is not a playable audio file. Choose a supported audio file and try again."
    }
    assert unreadable.headers["x-sharecut-error-code"] == "invalid_audio"


def test_guest_media_upload_probe_crashes_are_private(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, caplog
):
    client, _view, _comment, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )

    diagnostic = "ffprobe exploded with private secret phrase /private/host/upload.wav"

    def boom(*_args, **_kwargs):
        raise RuntimeError(diagnostic)

    monkeypatch.setattr(
        "podcast_mcp.services.media.write_upload_chunk",
        boom,
    )
    res = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=a.wav",
        content=b"x",
        headers={"Content-Type": "application/octet-stream"},
    )
    from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR

    assert res.status_code == 500
    assert res.json() == {"detail": GUEST_INTERNAL_ERROR}
    assert "internal error" not in res.text
    assert res.headers["x-sharecut-error-code"] == "internal_error"
    assert any(row.exc_info and diagnostic in str(row.exc_info[1]) for row in caplog.records)


def test_guest_media_upload_maps_lock_timeout_to_project_busy(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    client, _view, _comment, edit_tok = _guest_share_client(
        minimal_project, sample_wav, tmp_workspace, monkeypatch
    )

    def boom(*_args, **_kwargs):
        from filelock import Timeout

        raise Timeout("/artifacts/episode.sharecut.lock")

    monkeypatch.setattr(
        "podcast_mcp.services.media.write_upload_chunk",
        boom,
    )
    res = client.post(
        f"/api/review/{edit_tok}/daw/media/upload?filename=a.wav",
        content=b"x",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 503
    assert res.headers["X-Sharecut-Error-Code"] == "project_busy"
    assert "/artifacts" not in res.json()["detail"]


def test_write_complete_upload_from_parts_failure_leaves_no_temp_or_dest(
    minimal_project, tmp_path, monkeypatch
):
    from podcast_mcp.services.media.media_store import write_complete_upload_from_parts

    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    part_a = tmp_path / "chunk_0"
    part_b = tmp_path / "chunk_1"
    part_a.write_bytes(b"RIFF")
    part_b.write_bytes(b"WAVE")

    def fail_copy(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("podcast_mcp.services.media.media_store.shutil.copyfileobj", fail_copy)
    with pytest.raises(OSError, match="No space left on device"):
        write_complete_upload_from_parts(
            root, filename="broken.wav", part_paths=[part_a, part_b], reserved=()
        )
    assert list((root / "raw").glob("broken*.wav")) == []
    assert list((root / "raw").glob(".*.tmp")) == []


@pytest.mark.parametrize("via_guest", [False, True], ids=["host_upload", "guest_upload"])
def test_media_upload_routes_offload_project_open_and_probe_off_event_loop(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, via_guest
):
    """Concurrent ASGI requests complete while upload project-open/assembly/ffprobe wait."""
    audio_bytes = sample_wav.read_bytes()
    if via_guest:
        _client, _view, _comment, edit_tok = _guest_share_client(
            minimal_project, sample_wav, tmp_workspace, monkeypatch
        )
        upload_url = f"/api/review/{edit_tok}/daw/media/upload?filename=concurrent.wav"
    else:
        upload_url = f"/api/media/upload?path={minimal_project}&filename=concurrent.wav"

    app = create_app(served_project=None)
    real_open = ProjectWorkspace.open
    real_probe = FFmpegEngine.probe
    open_threads: list[int] = []
    probe_threads: list[int] = []
    probe_release = threading.Event()

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        probe_entered = asyncio.Event()

        def tracked_open(cls, path, *args, **kwargs):
            open_threads.append(threading.get_ident())
            return real_open(path, *args, **kwargs)

        def blocked_probe(self, path: Path, *, untrusted: bool = False):
            probe_threads.append(threading.get_ident())
            loop.call_soon_threadsafe(probe_entered.set)
            if not probe_release.wait(10.0):
                raise TimeoutError("parent coroutine did not release probe barrier")
            return real_probe(self, path, untrusted=untrusted)

        monkeypatch.setattr(ProjectWorkspace, "open", classmethod(tracked_open))
        monkeypatch.setattr(FFmpegEngine, "probe", blocked_probe)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1",
        ) as async_client:
            upload_task = asyncio.create_task(
                async_client.post(
                    upload_url,
                    content=audio_bytes,
                    headers={"Content-Type": "application/octet-stream"},
                )
            )
            entered_wait = asyncio.create_task(probe_entered.wait())
            done, _ = await asyncio.wait(
                {entered_wait, upload_task},
                timeout=10.0,
                return_when=asyncio.FIRST_COMPLETED,
            )
            assert entered_wait in done, (
                f"upload finished before probe: {upload_task.result().status_code} "
                f"{upload_task.result().text}"
                if upload_task in done
                else "timed out waiting for probe"
            )
            assert not upload_task.done()

            # /api/health must answer on the event loop before probe_release is set.
            health = await asyncio.wait_for(async_client.get("/api/health"), timeout=5.0)
            assert health.status_code == 200
            assert not upload_task.done()

            probe_release.set()
            upload_res = await asyncio.wait_for(upload_task, timeout=10.0)

        assert upload_res.status_code == 200, upload_res.text
        assert upload_res.json()["complete"] is True
        assert open_threads and all(tid != loop_thread for tid in open_threads)
        assert probe_threads and all(tid != loop_thread for tid in probe_threads)

    try:
        asyncio.run(exercise())
    finally:
        probe_release.set()
