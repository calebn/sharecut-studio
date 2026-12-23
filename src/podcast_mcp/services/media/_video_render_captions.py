"""ASS caption shifting, lower-third ASS overlays, and social sidecar sync helpers (VID-11)."""

from __future__ import annotations

import hashlib
import math
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_overlays as _vol
from podcast_mcp.engines.video_captions import KeepClear, escape_ass_text, format_ass_timestamp
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._lower_third_name import lower_third_name
from podcast_mcp.services.media._video_render_sources import ResolvedSlice
from podcast_mcp.services.media.video_reframe import render_project_captions
from podcast_mcp.util.coded_error import CodedValueError

_ASS_TIME_RE = re.compile(r"\A(\d+):(\d{2}):(\d{2})\.(\d{2})\Z")
_ASS_BRACE_RE = re.compile(r"\{[^}]*\}")
_KARAOKE_TAG_RE = re.compile(r"(\\(?:kf|ko|k))(\d+)", re.IGNORECASE)
_HEX_RE = re.compile(r"\A#([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?\Z")
_CTL_RE = re.compile(r"[\x00-\x1f\x7f]")
_LT_EPS = 1e-9
_ALIGN_NUM = {"left": 1, "center": 2, "right": 3}
_DEFAULT_FADE_MS = 250
#: Raise this with the files in ``podcast_mcp/fonts/video``, so that pieces with text are made again.
_FONTS_REV = "inter-4.0"
_LT_STYLE_FIELDS = (
    "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
    "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
)


@dataclass(frozen=True)
class ResolvedLowerThird:
    """One validated timeline ``lower_third`` resolved for chunked ASS rendering."""

    overlay_id: str
    speaker_ref: str
    display_text: str
    row: int
    start_sec: float
    end_sec: float
    rect: _vol.OverlayRect
    alignment_num: int
    margin_l: int
    margin_r: int
    margin_v: int
    pos_x: int | None = None
    pos_y: int | None = None
    fade_ms: int = _DEFAULT_FADE_MS

    @property
    def keep_clear(self) -> KeepClear:
        """The rows it covers while it is up."""
        bottom = self.rect.y + self.rect.height if self.pos_y is None else self.pos_y
        return KeepClear(self.start_sec, self.end_sec, bottom - self.rect.height, bottom)


@lru_cache(maxsize=2)
def _timed_lines(ass_text: str) -> tuple[tuple[str, float | None, float | None], ...]:
    """The lines of *ass_text*, each ``Dialogue:`` line with its times.

    A long episode asks for a window of the same captions once per piece and shot, so its
    thousands of lines are read once.
    """
    out: list[tuple[str, float | None, float | None]] = []
    for line in ass_text.splitlines():
        start = end = None
        if line.startswith("Dialogue:"):
            parts = line.split(",", 3)
            if len(parts) == 4:
                start, end = parse_ass_timestamp(parts[1]), parse_ass_timestamp(parts[2])
        out.append((line, start, end))
    return tuple(out)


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


def _shift_dialogue_line(
    line: str, cue_s: float, cue_e: float, *, start_sec: float, end_sec: float
) -> str | None:
    clamped_s = max(cue_s, start_sec)
    clamped_e = min(cue_e, end_sec)
    if clamped_e <= clamped_s:
        return None
    rel_s = format_ass_timestamp(max(0.0, clamped_s - start_sec))
    rel_e = format_ass_timestamp(max(0.0, clamped_e - start_sec))
    if rel_s == rel_e:
        return None
    parts = line.split(",", 9)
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
    for line, cue_s, cue_e in _timed_lines(ass_text):
        if not line.startswith("Dialogue:"):
            out_lines.append(line)
            continue
        if cue_s is None or cue_e is None:
            continue
        shifted = _shift_dialogue_line(line, cue_s, cue_e, start_sec=start_sec, end_sec=end_sec)
        if shifted is not None:
            out_lines.append(shifted)
    return ("\n".join(out_lines) + "\n") if ass_text.endswith("\n") or out_lines else ""


def render_burned_captions(
    ws: ProjectWorkspace,
    preset: _vp.VideoExportPreset,
    avail: _vp.PresetAvailability,
    *,
    lower_thirds: Sequence[ResolvedLowerThird] = (),
    highlight_active_word: bool = False,
) -> str:
    """Render the captions to burn in once, for shifting across every piece and shot.

    They move up while one of *lower_thirds* is in their place.
    """
    return render_project_captions(
        ws,
        fmt="ass",
        aspect=preset.aspect,
        width=avail.effective_width,
        height=avail.effective_height,
        highlight_active_word=highlight_active_word,
        keep_clear=[lt.keep_clear for lt in lower_thirds],
    ).text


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


def hex_to_ass_color(hex_color: str, *, opacity: float | None = None) -> str:
    """Convert ``#RRGGBB`` or ``#RRGGBBAA`` CSS hex into uppercase ASS ``&HAABBGGRR``."""
    if not isinstance(hex_color, str):
        raise CodedValueError("hex_color must be a string", code="invalid_arguments")
    match = _HEX_RE.fullmatch(hex_color.strip())
    if match is None:
        raise CodedValueError(f"invalid hex color {hex_color!r}", code="invalid_arguments")
    rgb, aa = match.group(1), match.group(2)
    r, g, b = int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16)
    hex_alpha = 1.0 if aa is None else int(aa, 16) / 255.0
    if opacity is None:
        eff_opacity = hex_alpha
    else:
        if isinstance(opacity, bool) or not isinstance(opacity, (int, float)):
            raise CodedValueError("opacity must be a number", code="invalid_arguments")
        if not math.isfinite(float(opacity)):
            raise CodedValueError("opacity must be finite", code="invalid_arguments")
        clamped = max(0.0, min(1.0, float(opacity)))
        eff_opacity = clamped if aa is None else min(hex_alpha, clamped)
    ass_alpha = max(0, min(255, 255 - round(eff_opacity * 255.0)))
    return f"&H{ass_alpha:02X}{b:02X}{g:02X}{r:02X}"


def _clean_ass_field(value: str, fallback: str) -> str:
    cleaned = _CTL_RE.sub("", value).replace(",", " ").replace("{", "").replace("}", "")
    return " ".join(cleaned.split()) or fallback


def _title_font_size(height: int) -> int:
    return max(18, min(56, round(height * 0.036)))


def _text_width(text: str) -> float:
    """About how wide the title font draws *text*, in font sizes, rather too wide than too narrow."""

    def of(char: str) -> float:
        if char > "\u024f" or char in "MWmw@%":
            return 1.0
        return 0.3 if char in " ijltI.,'" else 0.65 if char.isupper() else 0.52

    return sum(map(of, text)) or 1.0


def _title_text(name: str, subtitle: str | None, *, height: int, width: int) -> str:
    """The name with a smaller line under it, each made small enough to fit in *width*."""
    full = _title_font_size(height)
    size = min(full, int(width / _text_width(name)))
    tag = "" if size == full else f"{{\\fs{size}}}"
    text = tag + escape_ass_text(name)
    if subtitle:
        under = min(round(size * 0.72), int(width / _text_width(subtitle)))
        text += f"\\N{{\\fs{under}}}{escape_ass_text(subtitle)}"
    return text


def resolve_project_lower_thirds(
    ws: ProjectWorkspace,
    *,
    preset: _vp.VideoExportPreset,
    availability: _vp.PresetAvailability,
    window: tuple[float, float] | None = None,
) -> tuple[ResolvedLowerThird, ...]:
    """Resolve sorted timeline ``lower_third`` overlays within optional ``[w0, w1]``."""
    canvas = (availability.effective_width, availability.effective_height, preset.aspect)
    return lower_thirds_on_canvas(ws.project, canvas, window=window)


def lower_thirds_on_canvas(
    project: EpisodeProject,
    canvas: tuple[int, int, _vp.AspectRatio],
    *,
    window: tuple[float, float] | None = None,
) -> tuple[ResolvedLowerThird, ...]:
    """:func:`resolve_project_lower_thirds` for a frame of *canvas* width, height and aspect."""
    cw, ch, aspect = canvas
    win_start, win_end = window if window is not None else (None, None)
    raw = sorted(
        (ov for ov in project.timeline.program.overlays if ov.kind == "lower_third"),
        key=lambda o: (o.z, o.start, o.end, o.id),
    )
    side = _vol.resolve_overlay_rect(
        "lower_third", aspect=aspect, canvas_width=cw, canvas_height=ch, alignment="left"
    ).x
    resolved: list[ResolvedLowerThird] = []
    for ov in raw:
        s0 = ov.start if win_start is None else max(win_start, ov.start)
        s1 = ov.end if win_end is None else min(win_end, ov.end)
        if s1 <= s0 + _LT_EPS:
            continue
        base_rect = _vol.resolve_overlay_rect(
            "lower_third",
            aspect=aspect,
            canvas_width=cw,
            canvas_height=ch,
            alignment=ov.align,
        )
        margin_l = base_rect.x
        margin_r = max(0, cw - base_rect.x - base_rect.width)
        margin_v = max(0, ch - base_rect.y - base_rect.height)
        box = ov.framing.get(aspect) if ov.framing and aspect in ("16:9", "9:16", "1:1") else None
        if box is not None:
            safe_x = side
            safe_top = max(8, round(ch * 0.06))
            safe_bot = max(safe_top + base_rect.height, ch - max(8, round(ch * 0.06)))
            half_w = min(base_rect.width // 2, max(0, cw // 2 - safe_x))
            pos_x: int | None = max(safe_x + half_w, min(cw - safe_x - half_w, round(cw * box.cx)))
            pos_y: int | None = max(
                safe_top + base_rect.height // 2, min(safe_bot, round(ch * box.cy))
            )
            align = 2
        else:
            pos_x, pos_y, align = None, None, _ALIGN_NUM[ov.align]
        room = cw - 2 * side if pos_x is None else 2 * (min(pos_x, cw - pos_x) - side)
        resolved.append(
            ResolvedLowerThird(
                overlay_id=ov.id,
                speaker_ref=ov.ref,
                display_text=_title_text(
                    lower_third_name(project, ov), ov.subtitle, height=ch, width=room
                ),
                row=ov.z,
                start_sec=s0,
                end_sec=s1,
                rect=base_rect,
                alignment_num=align,
                margin_l=margin_l,
                margin_r=margin_r,
                margin_v=margin_v,
                pos_x=pos_x,
                pos_y=pos_y,
            )
        )
    return tuple(resolved)


def lower_thirds_for_slices(
    lower_thirds: Sequence[ResolvedLowerThird],
    slices: Sequence[ResolvedSlice],
) -> tuple[ResolvedLowerThird, ...]:
    """Return resolved lower thirds overlapping any slice in *slices*."""
    if not lower_thirds or not slices:
        return ()
    win_start = min(sl.chunk.start_sec for sl in slices)
    win_end = max(sl.chunk.end_sec for sl in slices)
    return tuple(
        lt
        for lt in lower_thirds
        if lt.start_sec < win_end - _LT_EPS and lt.end_sec > win_start + _LT_EPS
    )


def chunk_lower_third_cache_key(
    base_key: str,
    active_lower_thirds: Sequence[ResolvedLowerThird],
    brand_template: _vol.BrandTemplate | None = None,
    *,
    piece_start_sec: float = 0.0,
) -> str:
    """Fold active lower thirds (piece-relative) and ``BrandTemplate`` styling into cache key."""
    if not active_lower_thirds:
        return base_key
    tpl = brand_template if brand_template is not None else _vol.BrandTemplate()
    tokens: list[str] = [
        base_key,
        _FONTS_REV,
        tpl.font_family,
        tpl.primary_color,
        tpl.secondary_color,
        tpl.text_color,
        tpl.background_color,
        f"{tpl.background_opacity:.6f}",
        str(tpl.corner_radius_px),
    ]
    for lt in active_lower_thirds:
        rel_s = round(lt.start_sec - piece_start_sec, 6)
        rel_e = round(lt.end_sec - piece_start_sec, 6)
        tokens.extend(
            (
                lt.overlay_id,
                lt.speaker_ref,
                lt.display_text,
                str(lt.row),
                f"{rel_s:.6f}",
                f"{rel_e:.6f}",
                f"{lt.rect.x},{lt.rect.y},{lt.rect.width},{lt.rect.height}",
                f"{lt.alignment_num},{lt.margin_l},{lt.margin_r},{lt.margin_v}",
                "" if lt.pos_x is None else f"{lt.pos_x},{lt.pos_y}",
                str(lt.fade_ms),
            )
        )
    return hashlib.sha256("\0".join(tokens).encode("utf-8")).hexdigest()


def chunk_caption_cache_key(
    base_key: str, captions_ass: str | None, slices: Sequence[ResolvedSlice]
) -> str:
    """Fold the captions a piece shows (piece-relative) into its cache key.

    A piece without a caption keeps its key, so turning captions on doesn't render it again.
    """
    if captions_ass is None or not slices:
        return base_key
    shown = shift_ass_text(
        captions_ass,
        start_sec=min(sl.chunk.start_sec for sl in slices),
        end_sec=max(sl.chunk.end_sec for sl in slices),
    )
    if "\nDialogue:" not in shown:
        return base_key
    return hashlib.sha256(f"{base_key}\0{_FONTS_REV}\0{shown}".encode()).hexdigest()


def _format_lower_third_style_line(
    tpl: _vol.BrandTemplate,
    *,
    width: int,
    height: int,
    aspect: _vp.AspectRatio | str,
) -> str:
    rect = _vol.resolve_overlay_rect(
        "lower_third",
        aspect=aspect,
        canvas_width=width,
        canvas_height=height,
        alignment="left",
    )
    font_size = _title_font_size(height)
    padding_px = max(6, round(font_size * 0.28))
    font_name = _clean_ass_field(tpl.font_family, "Inter")
    primary = hex_to_ass_color(tpl.text_color)
    secondary = hex_to_ass_color(tpl.primary_color)
    outline_col = hex_to_ass_color(tpl.secondary_color, opacity=tpl.background_opacity)
    back_col = hex_to_ass_color(tpl.background_color, opacity=tpl.background_opacity)
    ml = rect.x
    mr = max(0, width - rect.x - rect.width)
    mv = max(0, height - rect.y - rect.height)
    return (
        f"Style: LowerThird,{font_name},{font_size},{primary},{secondary},{outline_col},{back_col},"
        # Style 4 draws one box around all of the text, with the shadow as its padding.
        f"-1,0,0,0,100,100,0,0,4,0,{padding_px},1,{ml},{mr},{mv},1"
    )


def _format_lower_third_events(
    lower_thirds: Sequence[ResolvedLowerThird],
    *,
    start_sec: float,
    end_sec: float,
) -> tuple[str, ...]:
    events: list[str] = []
    for lt in lower_thirds:
        clamped_s = max(lt.start_sec, start_sec)
        clamped_e = min(lt.end_sec, end_sec)
        if clamped_e <= clamped_s + _LT_EPS:
            continue
        rel_s = format_ass_timestamp(max(0.0, clamped_s - start_sec))
        rel_e = format_ass_timestamp(max(0.0, clamped_e - start_sec))
        if rel_s == rel_e:
            continue
        span_ms = max(1, round((clamped_e - clamped_s) * 1000.0))
        fi = lt.fade_ms if abs(clamped_s - lt.start_sec) <= 0.015 else 0
        fo = lt.fade_ms if abs(clamped_e - lt.end_sec) <= 0.015 else 0
        if fi + fo > span_ms:
            fi = min(fi, span_ms // 2)
            fo = min(fo, span_ms - fi)
        pos_tag = "" if lt.alignment_num == 1 else f"\\an{lt.alignment_num}"
        if lt.pos_x is not None and lt.pos_y is not None:
            pos_tag += f"\\pos({lt.pos_x},{lt.pos_y})"
        tags = f"{{{pos_tag}\\fad({fi},{fo})}}"
        layer = 1 + max(0, min(50, lt.row))
        actor = _clean_ass_field(lt.speaker_ref, "")
        events.append(
            f"Dialogue: {layer},{rel_s},{rel_e},LowerThird,{actor},"
            f"{lt.margin_l},{lt.margin_r},{lt.margin_v},,{tags}{lt.display_text}"
        )
    return tuple(events)


def build_chunk_ass_text(
    base_caption_ass: str | None,
    lower_thirds: Sequence[ResolvedLowerThird],
    brand_template: _vol.BrandTemplate | None,
    chunk: _vp.ExportChunk,
    *,
    geometry: tuple[int, int, _vp.AspectRatio | str],
) -> str | None:
    """Merge caption cues and overlapping chunk lower thirds into one chunk-local ASS doc."""
    events = _format_lower_third_events(
        lower_thirds, start_sec=chunk.start_sec, end_sec=chunk.end_sec
    )
    if base_caption_ass is None and not events:
        return None
    tpl = brand_template if brand_template is not None else _vol.BrandTemplate()
    width, height, aspect = geometry
    style_line = _format_lower_third_style_line(tpl, width=width, height=height, aspect=aspect)
    if base_caption_ass is None:
        doc_lines = [
            "[Script Info]\nTitle: ShareCut Overlays",
            "ScriptType: v4.00+\nWrapStyle: 2\nScaledBorderAndShadow: yes",
            f"PlayResX: {width}\nPlayResY: {height}",
            f"\n[V4+ Styles]\nFormat: {_LT_STYLE_FIELDS}",
            style_line,
            "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            *events,
        ]
        return "\n".join(doc_lines) + "\n"

    shifted = shift_ass_text(base_caption_ass, start_sec=chunk.start_sec, end_sec=chunk.end_sec)
    if not events:
        return shifted
    lines = shifted.splitlines()
    out: list[str] = []
    inserted_style = False
    for line in lines:
        if not inserted_style and line.strip() == "[Events]":
            out.append(style_line)
            out.append("")
            inserted_style = True
        out.append(line)
    if not inserted_style:
        out.extend(("", "[V4+ Styles]", f"Format: {_LT_STYLE_FIELDS}", style_line))
    out.extend(events)
    return "\n".join(out) + "\n"


def write_chunk_ass_text(
    base_caption_ass: str | None,
    lower_thirds: Sequence[ResolvedLowerThird],
    brand_template: _vol.BrandTemplate | None,
    chunk: _vp.ExportChunk,
    *,
    dest_dir: Path,
    geometry: tuple[int, int, _vp.AspectRatio | str],
) -> Path | None:
    """Write a temp chunk ``.ass`` file if captions or lower thirds are active for *chunk*."""
    ass_doc = build_chunk_ass_text(
        base_caption_ass,
        lower_thirds,
        brand_template,
        chunk,
        geometry=geometry,
    )
    if ass_doc is None:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".captions-",
        suffix=".ass",
        dir=dest_dir,
        delete=False,
    ) as tf:
        ass_path = Path(tf.name)
        tf.write(ass_doc)
    return ass_path
