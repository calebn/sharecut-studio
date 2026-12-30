"""Listen-first previews and audition context for share guests."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.edits.pending_preview import DEFAULT_PAD_SEC, PendingPreviewSpan
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import guest_scope, preview_urls
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.guest_images import (
    render_window_image,
    window_image_path,
)
from podcast_mcp.services.collaboration.share_access import require_share_cap
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_PLAY,
    CAP_VIEW,
    has_capability,
)
from podcast_mcp.services.document import (
    LaneRecordings,
    heard_project,
)
from podcast_mcp.services.document_sync import (
    edit_commands_allowed,
)
from podcast_mcp.services.media import (
    restore_freed,
)
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger("podcast_mcp.services.collaboration.share")


_PENDING_PREVIEW_MODES = frozenset({"current", "suggested", "ab"})


_PENDING_PREVIEW_IMAGE_KINDS = frozenset({"wave", "spec"})


_AUDITION_IMAGE_KINDS = frozenset({"wave", "spec"})


_GUEST_VISUAL_ERROR = "diagnostics failed"


_GUEST_PROSODY_ERROR = "prosody unavailable"


_GUEST_PROSODY_KEYS = frozenset({"status", "segments", "truncated"})


_GUEST_PROSODY_SEGMENT_KEYS = frozenset(
    {
        "source_start",
        "source_end",
        "timeline_start",
        "timeline_end",
        "f0",
        "rate",
        "pauses",
        "energy",
        "voice_quality",
        "prominent_words",
        "boundaries",
        "line",
    }
)


def _require_pending_preview_caps(
    token: str, edit_id: str | None = None
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    row, ws = require_share_cap(token, CAP_PLAY)
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError("share does not allow view", code="share_capability_required")
    _sp.refuse_frozen_or_paused(row, ws, "Previewing live audio")
    if edit_id is not None:
        guest_scope.refuse_unseen_edit(ws.project, edit_id)
    return row, ws


def _normalize_pending_preview_mode(mode: str | None) -> str:
    kind = (mode or "suggested").strip().lower()
    if kind not in _PENDING_PREVIEW_MODES:
        raise CodedValueError("mode must be current, suggested, or ab", code="invalid_mode")
    return kind


def _render_pending_preview_png(wav: Path, kind: str) -> Path:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    png = preview_urls.png_path(wav, kind)
    if png.is_file():
        return png
    eng = FFmpegEngine()
    if kind == "wave":
        return render_atomic(png, lambda tmp: eng.render_showwavespic(wav, tmp))
    return render_atomic(png, lambda tmp: eng.render_spectrogram(wav, tmp))


def share_pending_preview_wav_cached(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> Path | None:
    """Return cached listen-first WAV if present. Requires ``play`` + ``view``.

    Raises ``RoomToneMeasuringError`` while room tone is still being measured (#4874), at
    once: the guest's player asks again after ``Retry-After``, so no guest request holds a
    host thread while it waits (the host's own preview waits a few seconds).
    """
    from podcast_mcp.engines.room_tone_pool import require_room_tone_pools
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    require_room_tone_pools(ws.project, wait_sec=0.0)
    return PlayService(ws).pending_preview_cached_wav(edit_id, mode=kind, pad_sec=pad_sec)


def share_pending_preview_wav(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> Path:
    """Current / Suggested / A/B WAV for a pending edit (Suggested is the approved result).

    Uses ``PlayService.play_pending_preview`` with ``dry_run=True`` and
    ``rerender=False``. Never plays host speakers. Requires ``play`` + ``view``.
    """
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    premix = premix_path(ws.project)
    if not premix.is_file():
        raise CodedFileNotFoundError("premix.wav not found", code="no_mix")
    restore_freed(ws, wait=False, guest=True)
    result = PlayService(ws, records_renders=False).play_pending_preview(
        edit_id,
        mode=kind,
        pad_sec=pad_sec,
        dry_run=True,
        rerender=False,
    )
    return result.wav_path


def share_pending_preview_span(
    token: str,
    *,
    edit_id: str,
    wav: Path,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
) -> PendingPreviewSpan:
    """Where the rendered ``wav`` sits on its timeline. Requires ``play`` + ``view``."""
    from podcast_mcp.services.document import PlayService

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    return PlayService(ws).pending_preview_span(edit_id, wav, mode=kind, pad_sec=pad_sec)


def share_pending_preview_image_cached(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    kind: str = "wave",
) -> Path | None:
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _PENDING_PREVIEW_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    wav = share_pending_preview_wav_cached(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec)
    if wav is None:
        return None
    png = preview_urls.png_path(wav, image_kind)
    return png if png.is_file() else None


def share_pending_preview_image(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    kind: str = "wave",
) -> Path:
    """Waveform or spectrogram PNG of the listen-first extract. Requires ``play`` + ``view``."""
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _PENDING_PREVIEW_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    wav = share_pending_preview_wav(token, edit_id=edit_id, mode=mode, pad_sec=pad_sec)
    return _render_pending_preview_png(wav, image_kind)


def share_pending_preview_info(
    token: str,
    *,
    edit_id: str,
    mode: str = "suggested",
    pad_sec: float = DEFAULT_PAD_SEC,
    visual: bool = False,
) -> _sr.SharePendingPreviewInfo:
    """Guest-safe JSON for MCP: relative share URLs only (no host paths)."""
    from podcast_mcp.edits.pending_preview import resolve_pending_preview

    kind = _normalize_pending_preview_mode(mode)
    _, ws = _require_pending_preview_caps(token, edit_id)
    with operation(project_ref(ws.project)):
        window = resolve_pending_preview(ws.project, edit_id, pad_sec=pad_sec)
        wav = share_pending_preview_wav(token, edit_id=edit_id, mode=kind, pad_sec=pad_sec)
        span = share_pending_preview_span(
            token, edit_id=edit_id, mode=kind, pad_sec=pad_sec, wav=wav
        )
        out: _sr.SharePendingPreviewInfo = {
            "audio_path": preview_urls.audio_url(token, edit_id, kind, pad_sec),
            "edit_id": edit_id,
            "mode": kind,
            "pad_sec": pad_sec,
            "play_start": window.play_start,
            "play_end": window.play_end,
            "start_sec": round(span.start_sec, 3),
            "end_sec": round(span.end_sec, 3),
            "timeline_start": window.timeline_start,
            "timeline_end": window.timeline_end,
            "suggest_reason": window.suggest_reason,
            "note": (
                "Stream via the share HTTP URLs (or relay public origin). "
                "Remote MCP does not play audio on the host machine."
            ),
        }
        if visual:
            share_pending_preview_image(
                token, edit_id=edit_id, mode=kind, kind="wave", pad_sec=pad_sec
            )
            share_pending_preview_image(
                token, edit_id=edit_id, mode=kind, kind="spec", pad_sec=pad_sec
            )
            out["wave_path"] = preview_urls.image_url(token, edit_id, kind, "wave", pad_sec)
            out["spec_path"] = preview_urls.image_url(token, edit_id, kind, "spec", pad_sec)
        return out


def _audition_context_image_url(
    token: str,
    start: float,
    end: float,
    track_id: str,
    kind: str,
) -> str:
    from urllib.parse import urlencode

    qs = urlencode(
        {
            "start": start,
            "end": end,
            "track_id": track_id,
            "kind": kind,
        }
    )
    return f"/api/review/{token}/daw/audition-context-image?{qs}"


def share_audition_context_cached(
    token: str,
    *,
    start: float,
    end: float,
) -> bool:
    """True when diagnostic PNGs for the window already exist."""
    _, ws = _require_pending_preview_caps(token)
    from podcast_mcp.util.tracks import dialogue_track_ids

    return all(
        window_image_path(ws, tid, start, end, kind).is_file()
        for tid in dialogue_track_ids(ws.project)
        for kind in _AUDITION_IMAGE_KINDS
    )


def share_audition_context_image_cached(
    token: str,
    *,
    start: float,
    end: float,
    track_id: str,
    kind: str = "wave",
) -> Path | None:
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _AUDITION_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    _, ws = _require_pending_preview_caps(token)
    if ws.project.track_by_id(track_id) is None:
        return None
    dest = window_image_path(ws, track_id, start, end, image_kind)
    return dest if dest.is_file() else None


def _guest_prosody(prosody: Mapping[str, Any]) -> Mapping[str, Any]:
    """Guest-safe prosody window: allowlisted fields only (no host rerun hint, no exception text)."""
    out = {k: v for k, v in prosody.items() if k in _GUEST_PROSODY_KEYS}
    segments = out.get("segments")
    if isinstance(segments, list):
        out["segments"] = [
            {k: v for k, v in seg.items() if k in _GUEST_PROSODY_SEGMENT_KEYS}
            for seg in segments
            if isinstance(seg, dict)
        ]
    if prosody.get("status") == "unavailable":
        out["error"] = _GUEST_PROSODY_ERROR
    return out


def _guest_tracks(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for track in tracks:
        row = {k: v for k, v in track.items() if k != "acoustics"}
        if isinstance(row.get("prosody"), dict):
            row["prosody"] = _guest_prosody(row["prosody"])
        out.append(row)
    return out


def share_audition_context_info(
    token: str,
    *,
    start: float,
    end: float,
    visual: bool = True,
) -> Mapping[str, Any]:
    """Guest-safe windowed hear context: captions + relative PNG URLs."""
    from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
    from podcast_mcp.services.pipeline import prosody_params_for
    from podcast_mcp.util.tracks import dialogue_track_ids

    row, ws = _require_pending_preview_caps(token)
    with operation(project_ref(ws.project)):
        shown = guest_scope.guest_visible_project(ws.project)
        if not edit_commands_allowed(row.get("capabilities")):
            shown = LaneRecordings(heard_project(shown)).heard_only()
        ctx = build_audition_context(
            shown,
            start,
            end,
            detail="summary",
            options=AuditionOptions(prosody_params=prosody_params_for(ws.path)),
            defaults=ws.effective_config(),
        )
        out: dict[str, Any] = {
            "timeline_start": ctx.get("timeline_start"),
            "timeline_end": ctx.get("timeline_end"),
            "mid_sec": ctx.get("mid_sec"),
            "detail": "visual" if visual else ctx.get("detail"),
            "tracks": _guest_tracks(ctx.get("tracks") or []),
            "clip_skew": ctx.get("clip_skew"),
            "comments": ctx.get("comments"),
            "edits": ctx.get("edits"),
            "render_status": ctx.get("render_status"),
            "warnings": ctx.get("warnings") or [],
            "summary": ctx.get("summary"),
            "prosody_notes": ctx.get("prosody_notes") or [],
            "note": (
                "Stream PNGs via the share HTTP URLs (or relay public origin). "
                "Remote MCP does not play audio on the host machine."
            ),
        }
        if not visual:
            return out
        visuals_out: list[dict[str, Any]] = []
        for tid in dialogue_track_ids(ws.project):
            entry: dict[str, Any] = {"track_id": tid}
            try:
                share_audition_context_image(token, start=start, end=end, track_id=tid, kind="wave")
                share_audition_context_image(token, start=start, end=end, track_id=tid, kind="spec")
                entry["wave_path"] = _audition_context_image_url(token, start, end, tid, "wave")
                entry["spec_path"] = _audition_context_image_url(token, start, end, tid, "spec")
            except Exception:
                log.debug(
                    "Share audition context visual generation failed for %s",
                    tid,
                    exc_info=True,
                )
                entry["error"] = _GUEST_VISUAL_ERROR
            visuals_out.append(entry)
        out["visuals"] = visuals_out
        return out


def share_audition_context_image(
    token: str,
    *,
    start: float,
    end: float,
    track_id: str,
    kind: str = "wave",
) -> Path:
    """Waveform or spectrogram PNG of what plays in a timeline window (``play`` + ``view``)."""
    image_kind = (kind or "wave").strip().lower()
    if image_kind not in _AUDITION_IMAGE_KINDS:
        raise CodedValueError("kind must be wave or spec", code="invalid_image_kind")
    _, ws = _require_pending_preview_caps(token)
    with operation(project_ref(ws.project)):
        if track_id not in {t.id for t in ws.project.tracks}:
            raise CodedKeyError("track not found", code="track_not_found")
        return render_window_image(ws, track_id, start, end, image_kind)
