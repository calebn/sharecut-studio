"""ASS caption shifting, karaoke trimming, and social sidecar sync helpers (VID-11)."""

from __future__ import annotations

import math
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.video_captions import format_ass_timestamp
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_reframe import render_project_captions

_ASS_TIME_RE = re.compile(r"\A(\d+):(\d{2}):(\d{2})\.(\d{2})\Z")
_ASS_BRACE_RE = re.compile(r"\{[^}]*\}")
_KARAOKE_TAG_RE = re.compile(r"(\\(?:kf|ko|k))(\d+)", re.IGNORECASE)


def parse_ass_timestamp(raw: str) -> float | None:
    """Parse ``H:MM:SS.cc`` ASS timestamp into seconds, or ``None`` if malformed."""
    match = _ASS_TIME_RE.fullmatch(raw.strip())
    if match is None:
        return None
    hrs, mins, secs, cs = (int(group) for group in match.groups())
    return hrs * 3600.0 + mins * 60.0 + secs + cs / 100.0


def trim_karaoke_tags(text: str, trim_cs: int) -> str:
    """Consume ``trim_cs`` centiseconds across leading ``{\\k}``/``{\\kf}``/``{\\ko}`` tags."""
    if trim_cs <= 0 or "{" not in text:
        return text
    remaining = trim_cs

    def _replace_tag(match: re.Match[str]) -> str:
        nonlocal remaining
        if remaining <= 0:
            return match.group(0)
        tag, raw_cs = match.group(1), int(match.group(2))
        used = min(remaining, raw_cs)
        remaining -= used
        return f"{tag}{raw_cs - used}"

    def _replace_brace(brace_match: re.Match[str]) -> str:
        if remaining <= 0:
            return brace_match.group(0)
        return _KARAOKE_TAG_RE.sub(_replace_tag, brace_match.group(0))

    return _ASS_BRACE_RE.sub(_replace_brace, text)


def _shift_dialogue_line(line: str, *, start_sec: float, end_sec: float) -> str | None:
    parts = line.split(",", 9)
    if len(parts) < 4:
        return None
    cue_s = parse_ass_timestamp(parts[1])
    cue_e = parse_ass_timestamp(parts[2])
    if cue_s is None or cue_e is None:
        return None
    clamped_s = max(cue_s, start_sec)
    clamped_e = min(cue_e, end_sec)
    if clamped_e <= clamped_s:
        return None
    rel_s = format_ass_timestamp(max(0.0, clamped_s - start_sec))
    rel_e = format_ass_timestamp(max(0.0, clamped_e - start_sec))
    if rel_s == rel_e:
        return None
    parts[1] = rel_s
    parts[2] = rel_e
    if len(parts) == 10 and clamped_s > cue_s:
        trim_cs = math.floor((clamped_s - cue_s) * 100.0 + 0.5)
        if trim_cs > 0:
            parts[9] = trim_karaoke_tags(parts[9], trim_cs)
    return ",".join(parts)


def shift_ass_text(ass_text: str, *, start_sec: float, end_sec: float) -> str:
    """Filter, clamp, and shift ASS ``Dialogue:`` lines into ``[0.0, end_sec - start_sec]``."""
    out_lines: list[str] = []
    for line in ass_text.splitlines():
        if not line.startswith("Dialogue:"):
            out_lines.append(line)
            continue
        shifted = _shift_dialogue_line(line, start_sec=start_sec, end_sec=end_sec)
        if shifted is not None:
            out_lines.append(shifted)
    return ("\n".join(out_lines) + "\n") if ass_text.endswith("\n") or out_lines else ""


def render_clip_ass_text(
    ws: ProjectWorkspace,
    preset: _vp.VideoExportPreset,
    avail: _vp.PresetAvailability,
    *,
    highlight_active_word: bool,
) -> str:
    """Render project ASS captions once for shifting across one or more clip sub-slices."""
    return render_project_captions(
        ws,
        fmt="ass",
        aspect=preset.aspect,
        width=avail.effective_width,
        height=avail.effective_height,
        highlight_active_word=highlight_active_word,
    ).text


def write_shifted_ass_text(
    ass_text: str,
    chunk: _vp.ExportChunk,
    *,
    dest_dir: Path,
) -> Path:
    """Shift pre-rendered ASS *ass_text* into *chunk* and write a temp ``.ass`` file."""
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".captions-",
        suffix=".ass",
        dir=dest_dir,
        delete=False,
    ) as tf:
        ass_path = Path(tf.name)
        tf.write(shift_ass_text(ass_text, start_sec=chunk.start_sec, end_sec=chunk.end_sec))
    return ass_path


def sync_social_sidecar(
    base_sidecar: Mapping[str, Any],
    avail: _vp.PresetAvailability,
    *,
    burn_captions: bool,
) -> Mapping[str, Any]:
    """Return a sidecar copy updated with the effective encoder and caption state."""
    tier: Literal["hw", "openh264"] = "hw" if avail.encoder_tier == "hw" else "openh264"
    enc_name = avail.encoder_name or ""
    codec: _vp.VideoCodec = "hevc" if enc_name.startswith("hevc_") else "h264"
    cand = _vo.EncoderCandidate(tier=tier, codec=codec, encoder_name=enc_name)
    out = dict(base_sidecar)
    out["encoder"] = cand.to_dict()
    out["captions_format"] = "burned_in" if burn_captions else "none"
    return out
