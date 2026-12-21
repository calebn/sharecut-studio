"""Architecture guards: clip time math must stay in session_timeline (and Clip.timeline_end)."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "podcast_mcp"

# Modules allowed to contain source<->timeline mapping arithmetic.
_MAPPING_ALLOWLIST = frozenset(
    {
        "engines/session_timeline.py",
        "models/timeline.py",  # Clip.timeline_end property only
    }
)

# Inline mapping patterns that must not appear outside the allowlist.
_MAPPING_PATTERNS = (
    re.compile(r"source_start\s*\+\s*\([^)]*-\s*[^)]*timeline_start"),
    re.compile(r"timeline_start\s*\+\s*\([^)]*-\s*[^)]*source_start"),
    re.compile(r"timeline_start\s*\+\s*\(\s*\w+\.source_end\s*-\s*\w+\.source_start\s*\)"),
)


def _py_files() -> list[Path]:
    return sorted(SRC_ROOT.rglob("*.py"))


def test_mapping_formula_only_in_allowlist() -> None:
    """Ad-hoc clip mapping must go through session_timeline helpers."""
    violations: list[str] = []
    for path in _py_files():
        rel = path.relative_to(SRC_ROOT).as_posix()
        if rel in _MAPPING_ALLOWLIST:
            continue
        text = path.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pat in _MAPPING_PATTERNS:
                if pat.search(line):
                    violations.append(f"{rel}:{i}: {stripped[:100]}")
    assert not violations, (
        "Clip mapping arithmetic found outside session_timeline.py / Clip.timeline_end.\n"
        "Use SessionTimeline, map_timeline_spans_over_clips, or "
        "clip_timeline_overlap_to_source instead:\n" + "\n".join(violations[:20])
    )


def test_ffmpeg_seeks_only_through_media_seek() -> None:
    """A bare ``-ss`` lands an AAC read up to one frame late (#1141); use MediaSeek."""
    violations = [
        f"{path.relative_to(SRC_ROOT).as_posix()}:{i}: {line.strip()[:100]}"
        for path in _py_files()
        if path.relative_to(SRC_ROOT).as_posix() != "engines/media_seek.py"
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if re.search(r"""["']-ss["']""", line)
    ]
    assert not violations, "ffmpeg -ss outside engines/media_seek.py:\n" + "\n".join(violations)


_CAMERA_PTS_ALLOWLIST = frozenset({"engines/camera_frame.py", "models/video.py"})
_CAMERA_PTS_PATTERNS = (
    re.compile(r"lip_offset_ms\s*[-+*/]|[-+*/]\s*\w+\.lip_offset_ms"),
    re.compile(r"\b(row|sync)\w*\.(offset_sec|drift_ppm)\s*[-+*/]"),
    re.compile(r"[-+*/]\s*\(?\s*\b(row|sync)\w*\.(offset_sec|drift_ppm)\b"),
)


def test_camera_pts_math_only_in_camera_frame() -> None:
    violations = [
        f"{path.relative_to(SRC_ROOT).as_posix()}:{i}: {line.strip()[:100]}"
        for path in _py_files()
        if path.relative_to(SRC_ROOT).as_posix() not in _CAMERA_PTS_ALLOWLIST
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if not line.strip().startswith("#") and any(p.search(line) for p in _CAMERA_PTS_PATTERNS)
    ]
    assert not violations, "camera sync arithmetic outside engines/camera_frame.py:\n" + "\n".join(
        violations
    )


def test_camera_pts_guard_catches_the_arithmetic_it_names() -> None:
    caught = [
        "pts = lead + row.offset_sec",
        "scale = 1 + sync.drift_ppm / 1e6",
        "late = shift - media_sync.lip_offset_ms / 1000",
    ]
    assert all(any(p.search(line) for p in _CAMERA_PTS_PATTERNS) for line in caught)
    assert not any(p.search("x = row.offset_sec") for p in _CAMERA_PTS_PATTERNS)
