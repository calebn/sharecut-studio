"""ASGI streaming and temp-folder cleanup tests for ``podcast_mcp.gui.routes.bundle_files``."""

from __future__ import annotations

import errno
import io
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from starlette.requests import ClientDisconnect

from podcast_mcp.gui.routes import bundle_files
from podcast_mcp.gui.routes.bundle_files import (
    SEGMENT_FILE_TYPE,
    _TempDirFileResponse,
    clip_audio_response,
    export_response,
)
from podcast_mcp.util.coded_error import CodedValueError


@pytest.fixture
def scratch_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return scratch


@pytest.fixture(params=["2.3", "2.4"])
def asgi_spec_version(request: pytest.FixtureRequest) -> str:
    """Starlette listens for ``http.disconnect`` via a task group below ASGI 2.4."""
    return str(request.param)


def _http_scope(spec_version: str, *, with_pathsend: bool = True) -> dict[str, Any]:
    extensions: dict[str, Any] = {"http.response.pathsend": {}} if with_pathsend else {}
    return {
        "type": "http",
        "method": "GET",
        "headers": [],
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "extensions": extensions,
    }


def _server_receive() -> Callable[[], Awaitable[dict[str, Any]]]:
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await anyio.sleep_forever()
        raise AssertionError("unreachable")

    return receive


def _writer(payload: bytes) -> Callable[[Path], Path]:
    def build(out: Path) -> Path:
        out.write_bytes(payload)
        return out

    return build


def _headers_map(start_event: dict[str, Any]) -> dict[str, str]:
    return {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start_event["headers"]
    }


@pytest.mark.anyio
async def test_export_response_streams_bytes_headers_and_deletes_temp_folder(
    scratch_tmp: Path, asgi_spec_version: str
) -> None:
    payload = b"PK\x03\x04bundle-bytes"

    def build(out: Path) -> Path:
        out.write_bytes(payload)
        return out

    response = export_response("warm-intro.sharecutseg", build, media_type=SEGMENT_FILE_TYPE)
    folders = list(scratch_tmp.iterdir())
    assert len(folders) == 1 and folders[0].name.startswith("sharecut-export-")

    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    await response(_http_scope(asgi_spec_version), _server_receive(), send)

    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 200
    headers = _headers_map(sent[0])
    assert headers["cache-control"] == "no-store"
    assert headers["content-type"] == SEGMENT_FILE_TYPE
    assert headers["content-disposition"] == 'attachment; filename="warm-intro.sharecutseg"'
    assert all(event["type"] != "http.response.pathsend" for event in sent)
    assert b"".join(event.get("body", b"") for event in sent) == payload
    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
async def test_export_response_strips_pathsend_without_mutating_caller_scope(
    scratch_tmp: Path,
) -> None:
    payload = b"pathsend-must-not-bypass-cleanup"
    response = export_response(
        "kit.sharecutkit",
        _writer(payload),
        media_type=SEGMENT_FILE_TYPE,
    )
    scope = _http_scope("2.4", with_pathsend=True)
    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    await response(scope, _server_receive(), send)

    assert "http.response.pathsend" in scope["extensions"]
    assert all(event["type"] != "http.response.pathsend" for event in sent)
    assert b"".join(event.get("body", b"") for event in sent) == payload
    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
@pytest.mark.parametrize("error_kind", ["cancel", "client_disconnect", "os_error"])
async def test_export_response_cleans_up_temp_folder_on_mid_stream_disconnect(
    scratch_tmp: Path, asgi_spec_version: str, error_kind: str
) -> None:
    # Larger than FileResponse.chunk_size (64 KiB) so at least one body chunk streams first.
    payload = b"x" * (128 * 1024)
    response = export_response(
        "large.sharecutseg",
        _writer(payload),
        media_type=SEGMENT_FILE_TYPE,
    )
    assert len(list(scratch_tmp.iterdir())) == 1
    body_chunks = 0

    async def send(event: dict[str, Any]) -> None:
        nonlocal body_chunks
        if event["type"] == "http.response.body":
            body_chunks += 1
            if error_kind == "cancel":
                raise anyio.get_cancelled_exc_class()()
            if error_kind == "client_disconnect":
                raise ClientDisconnect()
            raise OSError(errno.ECONNRESET, "peer reset")

    if error_kind == "cancel":
        if asgi_spec_version == "2.4":
            with pytest.raises(anyio.get_cancelled_exc_class()):
                await response(_http_scope(asgi_spec_version), _server_receive(), send)
        else:
            # Below ASGI 2.4, Starlette's collapsing task group absorbs child cancellation.
            await response(_http_scope(asgi_spec_version), _server_receive(), send)
    elif error_kind == "client_disconnect":
        with pytest.raises(ClientDisconnect):
            await response(_http_scope(asgi_spec_version), _server_receive(), send)
    else:
        with pytest.raises(OSError, match="peer reset"):
            await response(_http_scope(asgi_spec_version), _server_receive(), send)

    assert body_chunks == 1
    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
async def test_export_response_cleans_up_under_cancelled_outer_scope(
    scratch_tmp: Path, asgi_spec_version: str
) -> None:
    response = export_response(
        "cancelled.sharecutseg",
        _writer(b"fLaC-data"),
        media_type=SEGMENT_FILE_TYPE,
    )

    async def send(event: dict[str, Any]) -> None:
        if event["type"] == "http.response.body":
            await anyio.sleep_forever()

    with anyio.move_on_after(0.1):
        await response(_http_scope(asgi_spec_version), _server_receive(), send)

    assert list(scratch_tmp.iterdir()) == []


def test_export_response_cleans_up_when_response_construction_raises(
    scratch_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> _TempDirFileResponse:
        raise RuntimeError("response init failed")

    monkeypatch.setattr(bundle_files, "_TempDirFileResponse", boom)
    with pytest.raises(RuntimeError, match="response init failed"):
        export_response(
            "broken.sharecutseg",
            _writer(b"data"),
            media_type=SEGMENT_FILE_TYPE,
        )

    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
async def test_export_response_cleans_up_if_built_file_vanishes_before_streaming(
    scratch_tmp: Path,
) -> None:
    response = export_response(
        "missing.sharecutseg",
        lambda out: out,
        media_type=SEGMENT_FILE_TYPE,
    )
    assert len(list(scratch_tmp.iterdir())) == 1

    async def send(_event: dict[str, Any]) -> None:
        pass

    with pytest.raises(RuntimeError, match="does not exist"):
        await response(_http_scope("2.4"), _server_receive(), send)

    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
async def test_clip_audio_response_streams_flac_headers_and_deletes_temp_folder(
    scratch_tmp: Path, asgi_spec_version: str
) -> None:
    source = io.BytesIO(b"fLaC-preview")
    response = clip_audio_response(source, clip=2)
    assert source.closed
    folders = list(scratch_tmp.iterdir())
    assert len(folders) == 1 and folders[0].name.startswith("sharecut-clip-")

    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    await response(_http_scope(asgi_spec_version), _server_receive(), send)

    assert sent[0]["status"] == 200
    headers = _headers_map(sent[0])
    assert headers["content-type"] == "audio/flac"
    assert headers["cache-control"] == "no-store"
    assert b"".join(event.get("body", b"") for event in sent) == b"fLaC-preview"
    assert list(scratch_tmp.iterdir()) == []


@pytest.mark.anyio
async def test_clip_audio_response_cleans_up_on_mid_stream_disconnect(
    scratch_tmp: Path, asgi_spec_version: str
) -> None:
    payload = b"fLaC-" + b"a" * (128 * 1024)
    response = clip_audio_response(io.BytesIO(payload), clip=0)
    assert len(list(scratch_tmp.iterdir())) == 1

    async def send(event: dict[str, Any]) -> None:
        if event["type"] == "http.response.body":
            raise anyio.get_cancelled_exc_class()()

    if asgi_spec_version == "2.4":
        with pytest.raises(anyio.get_cancelled_exc_class()):
            await response(_http_scope(asgi_spec_version), _server_receive(), send)
    else:
        await response(_http_scope(asgi_spec_version), _server_receive(), send)

    assert list(scratch_tmp.iterdir()) == []


def test_clip_audio_response_cleans_up_on_construction_and_mkdtemp_failures(
    scratch_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> _TempDirFileResponse:
        raise RuntimeError("clip response init failed")

    monkeypatch.setattr(bundle_files, "_TempDirFileResponse", boom)
    source = io.BytesIO(b"fLaC")
    with pytest.raises(RuntimeError, match="clip response init failed"):
        clip_audio_response(source, clip=0)
    assert source.closed
    assert list(scratch_tmp.iterdir()) == []

    def fail_os(*_args: Any, **_kwargs: Any) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tempfile, "mkdtemp", fail_os)
    with pytest.raises(CodedValueError) as raised:
        clip_audio_response(io.BytesIO(b"fLaC"), clip=0)
    assert raised.value.code == "segment_no_room"

    def fail_runtime(*_args: Any, **_kwargs: Any) -> str:
        raise RuntimeError("unexpected mkdtemp failure")

    monkeypatch.setattr(tempfile, "mkdtemp", fail_runtime)
    with pytest.raises(RuntimeError, match="unexpected mkdtemp failure"):
        clip_audio_response(io.BytesIO(b"fLaC"), clip=0)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="platform has no symlinks")
@pytest.mark.anyio
async def test_symlinked_tempdir_still_serves_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_tmp = tmp_path / "real-tmp"
    real_tmp.mkdir()
    link_tmp = tmp_path / "link-tmp"
    link_tmp.symlink_to(real_tmp, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(link_tmp))

    sent_export: list[dict[str, Any]] = []
    export_resp = export_response(
        "sym.sharecutseg",
        _writer(b"zip-bytes"),
        media_type=SEGMENT_FILE_TYPE,
    )
    await export_resp(_http_scope("2.4"), _server_receive(), lambda e: _append(sent_export, e))
    assert b"".join(event.get("body", b"") for event in sent_export) == b"zip-bytes"

    sent_clip: list[dict[str, Any]] = []
    clip_resp = clip_audio_response(io.BytesIO(b"flac-bytes"), clip=1)
    await clip_resp(_http_scope("2.4"), _server_receive(), lambda e: _append(sent_clip, e))
    assert b"".join(event.get("body", b"") for event in sent_clip) == b"flac-bytes"
    assert list(real_tmp.iterdir()) == []


async def _append(events: list[dict[str, Any]], event: dict[str, Any]) -> None:
    events.append(event)
