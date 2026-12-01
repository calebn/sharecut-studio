"""Cross-platform names for files written to an episode's ``export/`` directory."""

from __future__ import annotations

import re
from pathlib import Path

from podcast_mcp.util.hashing import short_digest

BOUNCES_DIRNAME = "bounces"
MAX_FILENAME_COMPONENT_BYTES = 255
# The longest component an export writes is the chapters sidecar's atomic temp,
# ``<stem>.chapters.<pid>.<32 hex>.partial.json``: 10 pid digits and 13 suffix bytes.
_LONGEST_EXPORT_SUFFIX_BYTES = len(".chapters.") + 10 + len(".") + 32 + len(".partial.json")
MAX_EXPORT_STEM_BYTES = MAX_FILENAME_COMPONENT_BYTES - _LONGEST_EXPORT_SUFFIX_BYTES

# ``render_atomic`` temps: ``<stem>.<pid>.<32 hex>.partial.<ext>``.
PARTIAL_TEMP = re.compile(r"\.\d+\.[0-9a-f]{32}\.partial\.")
PART_SUFFIX_LABEL = " - Part "
# Room for the part number's digits; a number past this many digits is not reachable.
_PART_NUMBER_DIGITS = 6

_WINDOWS_RESERVED_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)
_UNSAFE_STEM_CHARS = re.compile(r"[^\w.-]+", flags=re.UNICODE)
_UNSAFE_ASCII_STEM_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def _truncate_utf8(value: str, max_bytes: int) -> str:
    """Truncate at a UTF-8 character boundary, preserving a stable suffix."""
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value

    digest = short_digest(value, 12)
    suffix = f"-{digest}"
    prefix_budget = max_bytes - len(suffix.encode("ascii"))
    prefix: list[str] = []
    used = 0
    for char in value:
        char_bytes = len(char.encode("utf-8"))
        if used + char_bytes > prefix_budget:
            break
        prefix.append(char)
        used += char_bytes
    return "".join(prefix).rstrip(" ._-") + suffix


def sanitize_export_stem(
    name: str,
    *,
    fallback: str = "episode",
    max_bytes: int = MAX_EXPORT_STEM_BYTES,
    replacement: str = "_",
    ascii_only: bool = False,
) -> str:
    """Return a portable export filename stem with a bounded UTF-8 byte length.

    The result is one safe filename component: it cannot be a dot path, end in
    a Windows-trimmed dot/space, or resolve to a Windows device name. Long names
    retain a deterministic digest suffix, preventing truncation collisions.
    ``max_bytes`` intentionally reserves room for the file extension.
    ``replacement`` is restricted to the established export (``_``) and bounce
    (``-``) separators; ``ascii_only`` preserves legacy bounce naming.
    """
    if max_bytes <= 13:
        raise ValueError("max_bytes must leave room for the truncation hash")
    if replacement not in {"_", "-"}:
        raise ValueError("replacement must be '_' or '-'")

    unsafe_chars = _UNSAFE_ASCII_STEM_CHARS if ascii_only else _UNSAFE_STEM_CHARS
    cleaned = unsafe_chars.sub(replacement, name).strip(" ._-")
    if not cleaned:
        cleaned = fallback
    basename, dot, remainder = cleaned.partition(".")
    if basename.upper() in _WINDOWS_RESERVED_BASENAMES:
        cleaned = f"{basename}_file{dot}{remainder}"
    return _truncate_utf8(cleaned, max_bytes)


def _part_prefix(name: str) -> str:
    """``<Episode> - Part ``, the episode name shortened to leave room for the number."""
    base = sanitize_export_stem(
        name, max_bytes=MAX_EXPORT_STEM_BYTES - len(PART_SUFFIX_LABEL) - _PART_NUMBER_DIGITS
    )
    return f"{base}{PART_SUFFIX_LABEL}"


def part_export_stem(name: str, number: int) -> str:
    """``<Episode> - Part <number>``: the stem every file of one Part export shares.

    The episode name is shortened to leave room for the suffix, so "Part N" is never cut.
    """
    return f"{_part_prefix(name)}{number}"


def parse_part_file(name: str, filename: str) -> tuple[int, str] | None:
    """``(number, extension)`` of a Part file of episode *name*, or ``None`` for any other name.

    The extension is everything after the number (``mp3``, ``chapters.json``). The match ignores
    case, like ``classify_part_name``, so a hand-placed ``ep - part 2.mp3`` holds its number. An
    unfinished temp is not a Part file.
    """
    match = re.fullmatch(
        rf"{re.escape(_part_prefix(name))}(\d+)\.(.+)", filename, flags=re.IGNORECASE
    )
    if match is None or PARTIAL_TEMP.search(filename) is not None:
        return None
    return int(match.group(1)), match.group(2)


def next_part_number(export_dir: Path, name: str) -> int:
    """One more than the highest Part number any file in *export_dir* already carries.

    Every extension counts, and unfinished temps do not. The next number is one above the
    highest Part that exists, so a deleted Part 2 leaves Part 3 in place and the next export is
    Part 4, but deleting the highest Part frees its number again. The match ignores case, so a
    hand-placed ``ep - part 2.mp3`` holds its number.
    """
    highest = 0
    if export_dir.is_dir():
        for path in export_dir.iterdir():
            parsed = parse_part_file(name, path.name)
            if parsed is not None:
                highest = max(highest, parsed[0])
    return highest + 1
