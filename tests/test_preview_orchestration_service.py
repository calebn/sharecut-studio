"""Focused tests for pending-preview and session-hear service orchestration (#7041)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi.testclient import TestClient

from podcast_mcp.edits.pending_preview import PendingPreviewSpan
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    PREVIEW_POOL_WAIT_SEC,
    PlayService,
    SessionHearResult,
    SessionSuggestionService,
)
from podcast_mcp.services.document.play_support import PendingPreviewAudio, PlayResult
from podcast_mcp.services.document.session_hear_results import (
    SessionHearCurrentSide,
    SessionHearSuggestedSide,
)


def _sample_span(
    edit_id: str = "e1", mode: str = "current", pad_sec: float = 1.0
) -> PendingPreviewSpan:
    return PendingPreviewSpan(
        edit_id=edit_id,
        mode=mode,
        pad_sec=pad_sec,
        start_sec=0.0,
        end_sec=2.0,
        edit_start_sec=1.0,
        edit_end_sec=1.5,
        suggested_at_sec=2.0,
        shift_sec=0.0,
    )


def _sample_hear(
    wav: Path, *, suggestion_id: str = "s1", mode: Literal["current", "suggested", "ab"] = "ab"
) -> SessionHearResult:
    return SessionHearResult(
        suggestion_id=suggestion_id,
        kind="replace",
        mode=mode,
        take_index=0,
        pad_sec=1.5,
        wav=str(wav),
        player=None,
        current=SessionHearCurrentSide(wav=str(wav), start_s=0.0, end_s=2.0),
        suggested=SessionHearSuggestedSide(wav=str(wav), start_s=0.0, end_s=1.8, delta_s=-0.2),
        delta_s=-0.2,
        removed_s=0.2,
        span_s=1.8,
        speech=None,
        speech_message=None,
    )


def _workspace(tmp_path: Path) -> ProjectWorkspace:
    path = save_project(EpisodeProject.create("preview-orch", str(tmp_path)))
    return ProjectWorkspace.open(path)


def test_prepare_pending_preview_cache_hit_skips_lock_and_render(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _workspace(tmp_path)
    cached_wav = tmp_path / "cached.wav"
    cached_wav.write_bytes(b"RIFFdemo")
    events: list[tuple[str, object]] = []

    def wait_pools(project, *, wait_sec: float = 0.0) -> None:
        events.append(("pools", wait_sec))

    @contextmanager
    def spy_lock(_project) -> Iterator[None]:
        events.append(("render_lock", None))
        yield

    @contextmanager
    def spy_tx() -> Iterator[None]:
        events.append(("tx", None))
        yield

    monkeypatch.setattr(
        "podcast_mcp.services.document.play_pending.require_room_tone_pools", wait_pools
    )
    monkeypatch.setattr("podcast_mcp.services.document.play_pending.render_lock", spy_lock)
    monkeypatch.setattr(ws, "transaction", spy_tx)
    monkeypatch.setattr(PlayService, "pending_preview_cached_wav", lambda *_a, **_kw: cached_wav)
    monkeypatch.setattr(
        PlayService,
        "play_pending_preview",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not render on cache hit")),
    )
    span = _sample_span()
    monkeypatch.setattr(PlayService, "pending_preview_span", lambda *_a, **_kw: span)

    out = PlayService(ws).prepare_pending_preview("e1", mode="current", pad_sec=1.0)
    assert out == PendingPreviewAudio(wav_path=cached_wav, span=span)
    assert events == [("pools", PREVIEW_POOL_WAIT_SEC)]


def test_prepare_pending_preview_cache_miss_locks_and_transacts(
    tmp_path: Path, monkeypatch
) -> None:
    ws = _workspace(tmp_path)
    rendered_wav = tmp_path / "rendered.wav"
    rendered_wav.write_bytes(b"RIFFrendered")
    events: list[tuple[str, object]] = []

    @contextmanager
    def spy_lock(_project) -> Iterator[None]:
        events.append(("render_lock_enter", None))
        yield
        events.append(("render_lock_exit", None))

    @contextmanager
    def spy_tx() -> Iterator[None]:
        events.append(("tx_enter", None))
        yield
        events.append(("tx_exit", None))

    def fake_render(
        self, edit_id: str, *, mode: str = "suggested", pad_sec: float = 1.0, dry_run: bool = False
    ) -> PlayResult:
        events.append(("render", (edit_id, mode, pad_sec, dry_run)))
        return PlayResult(
            wav_path=rendered_wav,
            player_cmd=None,
            source_label=f"pending:{mode}",
            start_sec=0.0,
            end_sec=2.0,
            tier=f"pending_{mode}",
        )

    monkeypatch.setattr(
        "podcast_mcp.services.document.play_pending.require_room_tone_pools",
        lambda *_a, **_kw: None,
    )
    monkeypatch.setattr("podcast_mcp.services.document.play_pending.render_lock", spy_lock)
    monkeypatch.setattr(ws, "transaction", spy_tx)
    monkeypatch.setattr(PlayService, "pending_preview_cached_wav", lambda *_a, **_kw: None)
    monkeypatch.setattr(PlayService, "play_pending_preview", fake_render)
    span = _sample_span(mode="ab", pad_sec=2.0)
    monkeypatch.setattr(PlayService, "pending_preview_span", lambda *_a, **_kw: span)

    out = PlayService(ws).prepare_pending_preview("e1", mode="ab", pad_sec=2.0)
    assert out == PendingPreviewAudio(wav_path=rendered_wav, span=span)
    assert events == [
        ("render_lock_enter", None),
        ("tx_enter", None),
        ("render", ("e1", "ab", 2.0, True)),
        ("tx_exit", None),
        ("render_lock_exit", None),
    ]


def test_session_hear_preview_cache_hit_and_miss(tmp_path: Path, monkeypatch) -> None:
    ws = _workspace(tmp_path)
    wav = tmp_path / "session.wav"
    wav.write_bytes(b"RIFFsession")
    expected = _sample_hear(wav)
    events: list[str] = []

    @contextmanager
    def spy_lock(_project) -> Iterator[None]:
        events.append("lock")
        yield

    @contextmanager
    def spy_tx() -> Iterator[None]:
        events.append("tx")
        yield

    monkeypatch.setattr("podcast_mcp.services.document.session_suggestion.render_lock", spy_lock)
    monkeypatch.setattr(ws, "transaction", spy_tx)

    # Cache hit skips lock, transaction, and preview render.
    monkeypatch.setattr(SessionSuggestionService, "cached_preview", lambda *_a, **_kw: expected)
    monkeypatch.setattr(
        SessionSuggestionService,
        "preview",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not render cached")),
    )
    svc = SessionSuggestionService(ws)
    assert svc.hear_preview("s1", mode="ab", take_index=0, pad_sec=1.5) == expected
    assert events == []

    # Cache miss acquires lock and transaction before dry_run preview render.
    monkeypatch.setattr(SessionSuggestionService, "cached_preview", lambda *_a, **_kw: None)

    def render_preview(self, suggestion_id: str, **kwargs) -> SessionHearResult:
        events.append(f"preview:{suggestion_id}:{kwargs['dry_run']}")
        return expected

    monkeypatch.setattr(SessionSuggestionService, "preview", render_preview)
    assert svc.hear_preview("s1", mode="ab", take_index=0, pad_sec=1.5) == expected
    assert events == ["lock", "tx", "preview:s1:True"]


def test_document_routes_delegate_to_preview_services(tmp_path: Path, monkeypatch) -> None:
    ws = _workspace(tmp_path)
    wav = tmp_path / "route.wav"
    wav.write_bytes(b"RIFFroute")
    client = TestClient(create_app())

    monkeypatch.setattr(
        PlayService,
        "prepare_pending_preview",
        lambda _self, edit_id, **_kw: PendingPreviewAudio(wav_path=wav, span=_sample_span(edit_id)),
    )
    pending_res = client.get("/api/pending-preview", params={"path": str(ws.path), "edit_id": "e1"})
    assert pending_res.status_code == 200
    assert pending_res.content == b"RIFFroute"
    assert pending_res.headers["X-Preview-Edit-Id"] == "e1"

    hear_result = _sample_hear(wav)
    monkeypatch.setattr(SessionSuggestionService, "hear_preview", lambda *_a, **_kw: hear_result)
    hear_json = client.get(
        "/api/session-suggestion/hear", params={"path": str(ws.path), "suggestion_id": "s1"}
    )
    assert hear_json.status_code == 200
    assert "wav" not in hear_json.json()

    hear_wav = client.get(
        "/api/session-suggestion/hear-wav", params={"path": str(ws.path), "suggestion_id": "s1"}
    )
    assert hear_wav.status_code == 200
    assert hear_wav.content == b"RIFFroute"
