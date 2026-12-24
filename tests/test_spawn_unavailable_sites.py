"""A host that cannot start media tools maps to each site's existing error or degrade (#3810)."""

from __future__ import annotations

import errno
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines import align, alignment_audit, audio_audit, render_clock
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.media_store import write_complete_upload
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.host_platform import IOS

CODE = "X-Sharecut-Error-Code"
GRAPH = ["[0:a]adelay@pin_0=1000:all=1[out]"]


def _refuse(*_args: Any, **_kwargs: Any) -> None:
    raise process.SpawnUnavailableError(errno.ENOSYS, "This device can't start other programs.")


@pytest.fixture
def spawn_refused(
    host: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> Callable[[], process.SpawnUnavailableError]:
    """Switch to the iOS row with no way to start a program; call after building the engine."""
    refusal = process.SpawnUnavailableError(errno.ENOSYS, "This device can't start other programs.")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise refusal

    def apply() -> process.SpawnUnavailableError:
        host(IOS)
        monkeypatch.setattr(process, "_spawn", refuse)
        return refusal

    return apply


@pytest.fixture
def decode_by_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send ``load_mono_window`` past its WAV reader and its start probe to the ffmpeg decode."""

    def unreadable(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("not a WAV")

    monkeypatch.setattr(align, "read_wav_mono_window", unreadable)
    monkeypatch.setattr(align, "audio_start_sec", lambda _path: 0.0)


@pytest.fixture
def audio_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.m4a"
    path.write_bytes(b"not decodable")
    return path


def test_pending_preview_is_the_coded_render_failure(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The IOS row also demands an owner cookie, so only the spawn refusal is applied here."""

    def render(*_args: Any, **_kwargs: Any) -> None:
        process.run(["ffmpeg", "-version"])

    monkeypatch.setattr(
        "podcast_mcp.services.document.PlayService.pending_preview_cached_wav",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr("podcast_mcp.services.document.PlayService.play_pending_preview", render)
    client = TestClient(create_app(), raise_server_exceptions=False)
    monkeypatch.setattr(process, "_spawn", _refuse)
    res = client.get("/api/pending-preview", params={"path": str(minimal_project), "edit_id": "e1"})
    assert res.status_code == 500, res.text
    assert res.headers[CODE] == "pending_preview_render_failed"


def test_upload_is_refused_as_media_tools_unavailable_and_unlinked(
    minimal_project: Path,
    sample_wav: Path,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = ProjectWorkspace.open(minimal_project).project.workspace_path()
    before = set((root / "raw").glob("*")) if (root / "raw").exists() else set()
    refusal = spawn_refused()
    with caplog.at_level(logging.WARNING), pytest.raises(CodedValueError) as error:
        write_complete_upload(root, filename="host.wav", data=sample_wav.read_bytes(), reserved=())
    assert error.value.code == "media_tools_unavailable"
    assert str(error.value) == host_platform.MEDIA_UNAVAILABLE
    assert error.value.__cause__ is refusal
    after = set((root / "raw").glob("*")) if (root / "raw").exists() else set()
    assert after == before
    assert "media tools are unavailable" in caplog.text


def test_negotiated_rates_is_render_rate_unresolved(
    tmp_path: Path, audio_file: Path, spawn_refused: Callable[[], process.SpawnUnavailableError]
) -> None:
    engine = FFmpegEngine()
    refusal = spawn_refused()
    with pytest.raises(CodedValueError) as error:
        render_clock.negotiated_rates(
            engine.ffmpeg, engine.ffprobe, GRAPH, (audio_file,), ["adelay@pin_0"]
        )
    assert error.value.code == "render_rate_unresolved"
    assert isinstance(error.value.__cause__, render_clock._NoDecodedFrame)
    assert error.value.__cause__.__cause__ is refusal


def test_native_format_is_no_decoded_frame(
    audio_file: Path, spawn_refused: Callable[[], process.SpawnUnavailableError]
) -> None:
    engine = FFmpegEngine()
    refusal = spawn_refused()
    with pytest.raises(render_clock._NoDecodedFrame) as error:
        render_clock._native_format(engine.ffmpeg, audio_file)
    assert error.value.__cause__ is refusal


def test_missing_binary_still_propagates_from_negotiated_rates(
    audio_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FFmpegEngine()
    missing = FileNotFoundError(errno.ENOENT, "No such file or directory")

    def run(*_args: Any, **_kwargs: Any) -> None:
        raise missing

    monkeypatch.setattr(render_clock, "run", run)
    with pytest.raises(FileNotFoundError) as unchanged:
        render_clock.negotiated_rates(
            engine.ffmpeg, engine.ffprobe, GRAPH, (audio_file,), ["adelay@pin_0"]
        )
    assert unchanged.value is missing


def test_overlay_png_degrades_to_false(
    tmp_path: Path,
    audio_file: Path,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = FFmpegEngine()
    spawn_refused()
    with caplog.at_level(logging.WARNING):
        assert engine._overlay_png(audio_file, tmp_path / "out.png", "null") is False
    assert "media tools are unavailable" in caplog.text


@pytest.mark.parametrize("with_progress", [False, True], ids=["plain", "progress"])
def test_measure_loudness_full_degrades_to_none(
    audio_file: Path,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
    with_progress: bool,
) -> None:
    engine = FFmpegEngine()
    spawn_refused()
    progress = (lambda _done, _total: None) if with_progress else None
    with caplog.at_level(logging.WARNING):
        assert engine.measure_loudness_full(audio_file, on_progress=progress, total_sec=1.0) is None
    assert "media tools are unavailable" in caplog.text


def test_measure_loudness_full_degrades_when_the_progress_probe_is_refused(
    audio_file: Path,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = FFmpegEngine()
    spawn_refused()
    with caplog.at_level(logging.WARNING):
        assert engine.measure_loudness_full(audio_file, on_progress=lambda _d, _t: None) is None
    assert "media tools are unavailable" in caplog.text


def test_measure_loudness_full_still_raises_the_progress_callback_error(
    audio_file: Path, spawn_refused: Callable[[], process.SpawnUnavailableError]
) -> None:
    engine = FFmpegEngine()
    refusal = spawn_refused()

    def cancelled(_done: float, _total: float) -> None:
        raise refusal

    def run_with_progress(*_args: Any, **kwargs: Any) -> str:
        kwargs["on_progress"](0.0, 1.0)
        return ""

    engine._run_with_progress = run_with_progress  # type: ignore[method-assign]
    with pytest.raises(process.SpawnUnavailableError):
        engine.measure_loudness_full(audio_file, on_progress=cancelled, total_sec=1.0)


@pytest.mark.parametrize(
    "measure", [audio_audit.measure_window_rms_db, audio_audit._speech_rms_from_file]
)
def test_window_level_degrades_to_none(
    audio_file: Path,
    decode_by_spawn: None,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
    measure: Callable[..., float | None],
) -> None:
    spawn_refused()
    with caplog.at_level(logging.WARNING):
        assert measure(audio_file, 0.0, 1.0) is None
    assert "media tools are unavailable" in caplog.text


def test_session_start_score_has_no_peak(
    audio_file: Path,
    decode_by_spawn: None,
    monkeypatch: pytest.MonkeyPatch,
    spawn_refused: Callable[[], process.SpawnUnavailableError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(alignment_audit, "vad_speech_intervals", lambda *_a, **_k: [])
    spawn_refused()
    with caplog.at_level(logging.WARNING):
        score = alignment_audit.score_session_start_candidate(
            audio_file, audio_file, session_start_source=0.0
        )
    assert score.correlation_peak is None
    assert "media tools are unavailable" in caplog.text
