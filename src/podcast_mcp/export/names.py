"""Cross-platform names for files written to an episode's ``export/`` directory."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Collection, Iterable
from itertools import product
from pathlib import Path

from podcast_mcp.export.audio import AUDIO_EXPORT_MEDIA
from podcast_mcp.export.transcript import TRANSCRIPT_FORMATS
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedFileExistsError, CodedValueError
from podcast_mcp.util.hashing import short_digest

BOUNCES_DIRNAME = "bounces"
MAX_FILENAME_COMPONENT_BYTES = 255
# The longest component an export writes is the chapters sidecar's atomic temp,
# ``<stem>.chapters.<pid>.<32 hex>.partial.json``: 10 pid digits and 13 suffix bytes.
_LONGEST_EXPORT_SUFFIX_BYTES = len(".chapters.") + 10 + len(".") + 32 + len(".partial.json")
MAX_EXPORT_STEM_BYTES = MAX_FILENAME_COMPONENT_BYTES - _LONGEST_EXPORT_SUFFIX_BYTES

# ``render_atomic`` temps: ``<stem>.<pid>.<32 hex>.partial.<ext>``.
PARTIAL_TEMP = re.compile(r"\.\d+\.[0-9a-f]{32}\.partial\.")
# What an overwrite moves a file to: ``.<file>.<32 hex>.replaced``.
REPLACED_BACKUP = re.compile(r"\.(?P<file>.+)\.[0-9a-f]{32}\.replaced")
REPLACE_JOURNAL_STATES = ("swapping", "linking", "published")
_REPLACE_JOURNAL = re.compile(
    rf"\.(?P<stem>.+)\.replace-(?P<state>{'|'.join(REPLACE_JOURNAL_STATES)})\.json"
)
PART_SUFFIX_LABEL = " - Part "
# Room for the part number's digits; a number past this many digits is not reachable.
_PART_NUMBER_DIGITS = 6

_WINDOWS_RESERVED_BASENAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)
_UNSAFE_ASCII_STEM_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def _is_part_of_a_letter(mark: str) -> bool:
    """Whether *mark* is a vowel sign or an accent, and not what makes an emoji of a digit."""
    return unicodedata.category(mark) in ("Mn", "Mc") and not (
        "\ufe00" <= mark <= "\ufe0f" or mark >= "\U000e0100"
    )


def _safe_stem(name: str, replacement: str) -> str:
    """*name* with each run of characters that no file name should hold as one *replacement*.

    A mark belongs to the letter before it: the vowels of Hindi, Tamil and Thai are marks.
    """
    kept: list[str] = []
    in_run = False
    for char in unicodedata.normalize("NFC", name):
        after_letter = bool(kept) and not in_run and kept[-1] not in "_.-"
        if char.isalnum() or char in "_.-":
            kept.append(char)
            in_run = False
        elif after_letter and _is_part_of_a_letter(char):
            kept.append(char)
        elif not in_run:
            kept.append(replacement)
            in_run = True
    return "".join(kept)


def is_device_name(stem: str) -> bool:
    """Whether Windows keeps *stem* for a device, so that no file can have it (``con``)."""
    return stem.upper() in _WINDOWS_RESERVED_BASENAMES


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

    cleaned = (
        _UNSAFE_ASCII_STEM_CHARS.sub(replacement, name)
        if ascii_only
        else _safe_stem(name, replacement)
    ).strip(" ._-")
    if not cleaned:
        cleaned = fallback
    basename, dot, remainder = cleaned.partition(".")
    if is_device_name(basename):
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


_HIDDEN_CHAR_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})
_BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
_PART_NAME_RESERVED_CHARS = frozenset('/\\:*?"<>|')
_CHAPTERS_EXTENSION = "chapters.json"
_CAPTIONS_SUFFIX = " captions"
#: Every format the video studio writes a caption file in.
CAPTION_FILE_FORMATS = ("srt", "vtt", "ass")
#: Every shape of the picture it can be for, the usual one first.
CAPTION_FILE_ASPECTS = ("16:9", "9:16", "1:1", "4:5")
_FEED_EXTENSION = "feed.xml"
# Every extension a Part export can write: audio, md/srt/vtt/txt and chapters.json.
PART_EXTENSIONS: tuple[str, ...] = (
    *AUDIO_EXPORT_MEDIA,
    "md",
    "srt",
    "vtt",
    "txt",
    _CHAPTERS_EXTENSION,
)


def is_plain_file_name(name: str) -> bool:
    """False for a name with a control, bidi control or line-separator character in it."""
    return not any(
        char in _BIDI_CONTROLS or unicodedata.category(char) in _HIDDEN_CHAR_CATEGORIES
        for char in name
    )


def part_stem_number(episode_name: str, stem: str) -> int | None:
    """The N of a stem spelled exactly ``<Episode> - Part N``, else ``None`` (a custom name)."""
    match = re.fullmatch(
        rf"{re.escape(_part_prefix(episode_name))}(\d+)", stem, flags=re.IGNORECASE
    )
    return int(match.group(1)) if match else None


def replace_journal_name(stem: str, state: str) -> str:
    """The hidden journal of an overwrite of Part *stem*; the file name carries the state.

    Its 24 bytes beyond the stem fit the room ``MAX_EXPORT_STEM_BYTES`` leaves.
    """
    return f".{stem}.replace-{state}.json"


def parse_replace_journal(file_name: str) -> tuple[str, str] | None:
    """``(stem, state)`` of an overwrite journal's file name, or ``None`` for any other name."""
    match = _REPLACE_JOURNAL.fullmatch(file_name)
    return (match.group("stem"), match.group("state")) if match else None


def stem_of(file_name: str, extension: str) -> str:
    """*file_name* without its ``.<extension>``."""
    return file_name[: -len(extension) - 1]


def name_key(name: str) -> str:
    """The form two file names are compared in: NFC, case-folded."""
    return unicodedata.normalize("NFC", name).casefold()


def part_file_names(stem: str) -> list[str]:
    """``D(stem)``: the file name a Part of this *stem* could have for each extension."""
    return [f"{stem}.{ext}" for ext in PART_EXTENSIONS]


def is_part_file_name(file_name: str) -> bool:
    """Whether *file_name* is ``<stem>.<ext>`` with an extension a Part export writes."""
    key = name_key(file_name)
    return any(key.endswith(f".{ext}") and len(key) > len(ext) + 1 for ext in PART_EXTENSIONS)


def caption_file_name(episode_name: str, fmt: str, aspect: str = "16:9", *, nth: int = 1) -> str:
    """``<Episode> captions.<fmt>``, or ``<Episode> captions 9x16.<fmt>`` for another shape.

    The shapes break their lines at other words, so each has a file. *nth* is above 1 where a
    Part has the name (``part_record.caption_file_names``).
    """
    suffix = _CAPTIONS_SUFFIX
    if aspect != CAPTION_FILE_ASPECTS[0]:
        suffix += f" {aspect.replace(':', 'x')}"
    if nth > 1:
        suffix += f" ({nth})"
    stem = sanitize_export_stem(episode_name, max_bytes=MAX_EXPORT_STEM_BYTES - len(suffix))
    return f"{stem}{suffix}.{fmt}"


def episode_audio_file_names(episode_name: str) -> list[str]:
    """What the episode's exports write from its sound: audio, transcripts, chapters and feed."""
    stem = sanitize_export_stem(episode_name)
    extensions = (*AUDIO_EXPORT_MEDIA, *TRANSCRIPT_FORMATS, _CHAPTERS_EXTENSION, _FEED_EXTENSION)
    return [f"{stem}.{ext}" for ext in extensions]


def episode_file_names(episode_name: str) -> list[str]:
    """``E``: every file the episode's own exports write, with the video studio's captions."""
    captions = product(CAPTION_FILE_ASPECTS, CAPTION_FILE_FORMATS)
    return [
        *episode_audio_file_names(episode_name),
        *(caption_file_name(episode_name, fmt, aspect) for aspect, fmt in captions),
    ]


def _invalid_name(reason: str) -> CodedValueError:
    return CodedValueError(f"That name cannot be used: {reason}.", code="export_part_name_invalid")


def validate_part_name(raw: str, episode_name: str) -> str:
    """The Part name *raw* in NFC, or ``export_part_name_invalid``.

    Nothing else is rewritten: what the user typed is what they get, so they can type it again.
    The name is the file stem, without an extension.
    """
    name = unicodedata.normalize("NFC", raw)
    if not name.strip():
        raise _invalid_name("it is empty")
    if name != name.strip():
        raise _invalid_name("it cannot start or end with a space")
    bad = sorted({char for char in name if char in _PART_NAME_RESERVED_CHARS})
    if bad:
        raise _invalid_name(f"it cannot contain {' '.join(bad)}")
    if not is_plain_file_name(name) or any(unicodedata.category(char) == "Cf" for char in name):
        raise _invalid_name("it cannot contain invisible, control or direction characters")
    if name.startswith(".") or name.endswith("."):
        raise _invalid_name("it cannot start or end with a dot")
    basename = unicodedata.normalize("NFKC", name.partition(".")[0]).rstrip(" ").upper()
    if is_device_name(basename):
        raise _invalid_name("it is a reserved Windows device name")
    if len(name.encode("utf-8")) > MAX_EXPORT_STEM_BYTES:
        raise _invalid_name(f"it is longer than {MAX_EXPORT_STEM_BYTES} bytes")
    key = name_key(name)
    if any(key.endswith(f".{ext}") for ext in PART_EXTENSIONS):
        raise _invalid_name("give the name without an extension")
    if any(PARTIAL_TEMP.search(file_name) for file_name in part_file_names(name)):
        raise _invalid_name("it looks like an unfinished export file")
    numbered = re.fullmatch(rf"{re.escape(name_key(_part_prefix(episode_name)))}(\d+)(\..*)?", key)
    if numbered is not None:
        default = part_export_stem(episode_name, int(numbered.group(1)))
        if name != default:
            raise _invalid_name(
                f"it reads as Part {numbered.group(1)}; spell it exactly '{default}' or pick another name"
            )
    return name


def classify_part_name(export_dir: Path, episode_name: str, stem: str) -> list[Path]:
    """The existing regular files of ``D(stem)`` in *export_dir*, compared by ``name_key``.

    Raises ``export_part_name_reserved`` when a name of ``D(stem)`` is one of the episode's own
    files or exists as anything but a regular file.
    """
    wanted = {name_key(name) for name in part_file_names(stem)}
    if wanted & {name_key(name) for name in episode_file_names(episode_name)}:
        raise CodedFileExistsError(
            "That name belongs to the episode's own files, which a Part never replaces.",
            code="export_part_name_reserved",
        )
    found: list[Path] = []
    if not export_dir.is_dir():
        return found
    for path in sorted(export_dir.iterdir()):
        if path.name.startswith(".") or PARTIAL_TEMP.search(path.name) is not None:
            continue
        if name_key(path.name) not in wanted:
            continue
        if not path.is_file() or path.is_symlink():
            raise CodedFileExistsError(
                f"'{path.name}' is not an ordinary file, so a Part cannot take that name.",
                code="export_part_name_reserved",
            )
        found.append(path)
    return found


class ExportFilesExistError(CodedValueError):
    """An export would replace a file it may not."""


def on_disk(paths: Iterable[Path]) -> list[Path]:
    """The ``paths`` already taken, a link to a missing target included."""
    return [path for path in paths if os.path.lexists(path)]


def refuse_existing(paths: Iterable[Path], replaceable: Collection[str] = ()) -> None:
    """Refuse a write over a file whose name is not in ``replaceable``."""
    taken = [path.name for path in on_disk(paths) if path.name not in replaceable]
    if taken:
        raise ExportFilesExistError(
            f"Already in the export folder: {', '.join(taken)}.", code="export_files_exist"
        )


def transcript_files(project: EpisodeProject, formats: Iterable[str]) -> list[Path]:
    """The files a transcript export of ``formats`` writes."""
    stem = sanitize_export_stem(project.name)
    return [project.export_dir() / f"{stem}.{fmt}" for fmt in formats]
