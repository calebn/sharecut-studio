from __future__ import annotations

import json
import tempfile
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import stem_is_fresh, track_render_hash
from podcast_mcp.engines.window_render import render_window_segment
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.tracks import stem_path


def window_image_path(
    ws: ProjectWorkspace, track_id: str, start: float, end: float, kind: str
) -> Path:
    project = ws.project
    track = project.track_by_id(track_id)
    content = json.dumps(
        [
            track_render_hash(project, track_id, defaults=ws.effective_config()),
            bool(track and track.muted),
        ]
    )
    artifacts = project.artifacts_dir().resolve()
    name = (
        f"shared_{'waveform' if kind == 'wave' else 'spectrogram'}"
        f"_{round(start * 1000.0)}_{round(end * 1000.0)}_{short_digest(content)}.png"
    )
    path = (artifacts / "diagnostics" / track_id / name).resolve()
    if artifacts not in path.parents:
        raise CodedPermissionError(
            "diagnostic image is outside the workspace", code="share_capability_required"
        )
    return path


def render_window_image(
    ws: ProjectWorkspace, track_id: str, start: float, end: float, kind: str
) -> Path:
    if end <= start or start < 0:
        raise CodedValueError(
            "end must be after start. Pick a later end.", code="range_end_before_start"
        )
    destination = window_image_path(ws, track_id, start, end, kind)
    if destination.is_file():
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    project = ws.project
    defaults = ws.effective_config()
    track = project.track_by_id(track_id)
    engine = FFmpegEngine()
    draw = engine.render_showwavespic if kind == "wave" else engine.render_spectrogram
    with tempfile.TemporaryDirectory(prefix=".window-", dir=destination.parent) as directory:
        window = Path(directory) / "window.wav"
        if track is not None and track.muted:
            engine.silence(window, end - start)
        elif stem_is_fresh(project, track_id, defaults=defaults):
            engine.extract_segment(stem_path(project, track_id), window, start, end)
        else:
            render_window_segment(project, track_id, start, end, window, defaults)
        render_atomic(destination, lambda temporary: draw(window, temporary))
    return destination
