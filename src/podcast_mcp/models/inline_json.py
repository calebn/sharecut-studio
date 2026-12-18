from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter

from podcast_mcp.models.video import Program

ROW_LIST_KEYS = ("cameras",)
PROGRAM_ROW_LIST_KEYS = ("shots", "overlays")
_OBJECT_ADAPTER: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


@dataclass(frozen=True, slots=True)
class InlineSection:
    needle: bytes
    value: Any
    rows: bool


def _compact(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode(
        "utf-8"
    )


def _token(sections: list[InlineSection], value: Any, *, rows: bool) -> str:
    token = f"__sc_inline_{uuid.uuid4().hex}__"
    sections.append(InlineSection(f'"{token}"'.encode("ascii"), value, rows))
    return token


def _tokenize_program(program: dict[str, Any], sections: list[InlineSection]) -> dict[str, Any]:
    out = dict(program)
    for key in PROGRAM_ROW_LIST_KEYS:
        if isinstance(out.get(key), list) and out[key]:
            out[key] = _token(sections, out[key], rows=True)
    return out


def _tokenize_timeline(timeline: dict[str, Any], sections: list[InlineSection]) -> dict[str, Any]:
    out = dict(timeline)
    for key in ROW_LIST_KEYS:
        if isinstance(out.get(key), list) and out[key]:
            out[key] = _token(sections, out[key], rows=True)
    if isinstance(out.get("program"), dict):
        out["program"] = _tokenize_program(out["program"], sections)
    return out


def _tokenize_source(source: Any, sections: list[InlineSection]) -> Any:
    if isinstance(source, dict):
        has_video = isinstance(source.get("video"), dict)
        row = source
    else:
        has_video = getattr(source, "video", None) is not None
        row = source.model_dump(mode="json") if has_video else source
    return _token(sections, row, rows=False) if has_video else source


def extract_inline_sections(payload: dict[str, Any]) -> tuple[dict[str, Any], list[InlineSection]]:
    sections: list[InlineSection] = []
    out = dict(payload)
    if isinstance(out.get("timeline"), dict):
        out["timeline"] = _tokenize_timeline(out["timeline"], sections)
    if isinstance(out.get("sources"), list):
        out["sources"] = [_tokenize_source(source, sections) for source in out["sources"]]
    return out, sections


def _render_rows(rows: list[Any], depth: int) -> bytes:
    pad = b" " * (depth + 2)
    body = b",\n".join(pad + _compact(row) for row in rows)
    return b"[\n" + body + b"\n" + b" " * depth + b"]"


def _render(raw: bytes, position: int, section: InlineSection) -> bytes:
    if not section.rows:
        return _compact(section.value)
    line_start = raw.rfind(b"\n", 0, position) + 1
    key_line = raw[line_start:position]
    return _render_rows(section.value, len(key_line) - len(key_line.lstrip(b" ")))


def restore_inline_sections(raw: bytes, sections: list[InlineSection]) -> bytes:
    if not sections:
        return raw
    found: list[tuple[int, InlineSection]] = []
    for section in sections:
        position = raw.find(section.needle)
        if position == -1:
            raise ValueError("inline section placeholder was not written")
        found.append((position, section))
    found.sort(key=lambda item: item[0])
    pieces: list[bytes] = []
    cursor = 0
    for position, section in found:
        pieces.append(raw[cursor:position])
        pieces.append(_render(raw, position, section))
        cursor = position + len(section.needle)
    pieces.append(raw[cursor:])
    return b"".join(pieces)


def dump_indented(payload: dict[str, Any], *, by_alias: bool) -> bytes:
    tokenized, sections = extract_inline_sections(payload)
    raw = _OBJECT_ADAPTER.dump_json(tokenized, indent=2, by_alias=by_alias)
    return restore_inline_sections(raw, sections)


def timeline_video_fields(timeline: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if timeline.cameras:
        data["cameras"] = [camera.model_dump(mode="json") for camera in timeline.cameras]
    if timeline.program != Program():
        data["program"] = timeline.program.model_dump(mode="json")
    return data
