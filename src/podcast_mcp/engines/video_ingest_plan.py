"""Video ingest planning: storage-mode preflight, codec allowlist/RAW refusal, and media grouping."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from unicodedata import normalize

from podcast_mcp.engines.video_identity import is_video_media_path
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import free_name, name_key

StorageMode = Literal["clone", "reference", "copy"]
CodecPolicyStatus = Literal["accepted", "refused"]
HdrTransfer = Literal["sdr", "hlg", "pq", "dolby_vision_base"]
CameraFamily = Literal["gopro", "chapter_suffix", "single"]
VendorKind = Literal["riverside", "zoom", "squadcast", "zencastr", "unknown"]

REFERENCE_SIZE_THRESHOLD_BYTES: int = 1 << 30
DEFAULT_PROXY_BITRATE_BPS: int = 2_000_000
DEFAULT_SPRITE_BYTES_PER_MIN: int = 1_500_000
DEFAULT_STILL_RESERVE_BYTES: int = 5_000_000

#: The sound files that every import takes. ``gui/web/src/ingest/dropLabels.ts`` has the same list.
AUDIO_MEDIA_EXTENSIONS: frozenset[str] = frozenset(
    {".wav", ".aif", ".aiff", ".flac", ".m4a", ".mp3", ".aac", ".ogg", ".opus"}
)
REFUSED_RAW_EXTENSIONS: frozenset[str] = frozenset({".braw", ".r3d", ".ari", ".dng"})

_ACCEPTED_VIDEO_CODECS: frozenset[str] = frozenset(
    {
        "h264",
        "avc1",
        "avc",
        "hevc",
        "h265",
        "hvc1",
        "hev1",
        "prores",
        "prores_ks",
        "prores_aw",
        "vp8",
        "vp9",
        "av1",
    }
)
_DV_BASE_CODECS: frozenset[str] = frozenset({"h264", "avc1", "avc", "hevc", "h265", "hvc1", "hev1"})
_PRORES_CODECS: frozenset[str] = frozenset({"prores", "prores_ks", "prores_aw"})
_PRORES_RAW_CODECS: frozenset[str] = frozenset({"prores_raw", "prores_raw_hq"})
_PRORES_RAW_TAGS: frozenset[str] = frozenset({"aprn", "aprh"})
_BRAW_CODECS: frozenset[str] = frozenset({"braw", "blackmagic_raw"})
_OTHER_RAW_CODECS: frozenset[str] = frozenset({"r3d", "redcode", "arriraw", "cinemadng"})
_OTHER_RAW_EXTS: frozenset[str] = frozenset({".r3d", ".ari", ".dng"})

_GOPRO_HERO_RE = re.compile(r"^(?P<prefix>G[HX])(?P<chap>\d{2})(?P<num>\d{4})$", re.IGNORECASE)
_GOPRO_LEGACY_HEAD_RE = re.compile(r"^GOPR(?P<num>\d{4})$", re.IGNORECASE)
_GOPRO_LEGACY_PART_RE = re.compile(r"^GP(?P<chap>\d{2})(?P<num>\d{4})$", re.IGNORECASE)
_CHAPTER_SUFFIX_RE = re.compile(
    r"^(?P<stem>.+?)(?:[_\-. ]?(?:part|ch|chapter|seg|segment)[_\-. ]?(?P<chap>\d+))$",
    re.IGNORECASE,
)

_VENDOR_ORDER: tuple[VendorKind, ...] = ("riverside", "zoom", "squadcast", "zencastr")
_VENDOR_WORD_RE = re.compile(
    r"(?<![a-zA-Z])(?:riverside|zoom|squadcast|zencastr)(?![a-zA-Z])", re.I
)
_DATE_RE = re.compile(r"\d{4}[-_]\d{2}[-_]\d{2}")
_LONG_DIGITS_RE = re.compile(r"\d{6,}")
_PICTURE_SIZE_RE = re.compile(r"(?<!\d)\d{3,4}x\d{3,4}(?!\d)", re.IGNORECASE)
_GUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", re.IGNORECASE)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
#: What cameras and phones call their files, which names nobody. A person can add a name to it.
_CAMERA_FILE_RE = re.compile(
    r"""^(?:
        (?:\d{8}_?)?C\d{4}         # Sony
        | [A-Z]\d{3}_?(?:\d{8}_)?C\d{3}      # Blackmagic, ARRI, RED, Canon
        | (?:MVI|MOV|DSC[FN]?|CLIP)_?\d{4,5}  # Canon, Nikon, Fujifilm
        | P[0-9A-C]\d{6} | MAH\d{5}          # Panasonic, Olympus, Sony
        | DJI_\d{4,} | G[XHLP]\d{6} | GOPR\d{4}
        | IMG_?E?\d{4,}             # iPhone
        | (?:VID|PXL)_?\d{8}        # Android, Insta360
    )(?![A-Za-z0-9])""",
    re.IGNORECASE | re.VERBOSE,
)
#: What they add after it.
_CAMERA_SUFFIX_TOKENS = frozenset(
    {"ts", "mp", "mv", "ls", "hdr", "cover", "night", "canon", "copy"}
)
#: A folder that a camera makes on its card, or the name that a card has from the camera.
_CARD_FOLDER_RE = re.compile(
    r"""^(?:
        DCIM | MISC | PRIVATE | M4ROOT | XDROOT | MP_ROOT | CLIP | CONTENTS | CLIPS\d{3}
        | PANA_GRP | AVF_INFO | DJI_\d{3} | Camera\d{2}
        | [1-9]\d{2}(?:_PANA | _FUJI | _\d{4} | (?-i:[A-Z][A-Z0-9_]{4}))
        | EOS_DIGITAL | NO\ NAME | UNTITLED
    )$""",
    re.IGNORECASE | re.VERBOSE,
)
_DEVICE_TOKENS = frozenset(
    [
        "iphone",
        "ipad",
        "android",
        "pixel",
        "samsung",
        "galaxy",
        "sony",
        "canon",
        "nikon",
        "eos",
        "fujifilm",
        "fuji",
        "panasonic",
        "lumix",
        "gopro",
        "hero",
        "dji",
        "osmo",
        "pocket",
        "insta360",
        "blackmagic",
        "bmpcc",
    ]
)
_MODEL_TOKENS = frozenset(
    ["pro", "max", "mini", "plus", "ultra", "air", "mark", "ii", "iii", "iv", "fx", "zv"]
)
_NAME_WORD_RE = re.compile(
    r"[^\W\d_]{2,}(?:['\u2019][^\W\d_]+)*|[^\W\d_]['\u2019][^\W\d_]{2,}|[^\W\d_]{3,}\d{1,2}"
)
_WORD_BREAK_RE = re.compile(r"[\s_\-.()\[\]]+")
_FOLDER_NOISE_TOKENS = frozenset(
    {"card", "sd", "day", "footage", "clips", "clip", "proxy", "videos"}
)
_NO_NAME = "Camera"
#: A file name can be a whole sentence, and tracks and files are named after the person.
_NAME_MAX_CHARS = 80
_VENDOR_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "audio",
        "video",
        "cam",
        "camera",
        "track",
        "recording",
        "raw",
        "aligned",
        "synced",
        "constant",
        "cfr",
        "wav",
        "aif",
        "aiff",
        "flac",
        "m4a",
        "mp3",
        "aac",
        "ogg",
        "opus",
        "mp4",
        "mov",
        "m4v",
        "mkv",
        "webm",
        "riverside",
        "zoom",
        "squadcast",
        "zencastr",
        "gmt",
        "utc",
    }
)


@dataclass(frozen=True)
class VolumeCapabilities:
    """Filesystem capabilities between a candidate source file and workspace destination."""

    supports_clone: bool
    is_local_fixed: bool
    is_same_volume: bool
    free_bytes: int | None = None


@dataclass(frozen=True)
class VideoStreamDescriptor:
    """Normalized video stream and container metadata for codec policy checks."""

    codec_name: str
    codec_tag: str = ""
    profile: str = ""
    pix_fmt: str = ""
    color_transfer: str = ""
    color_primaries: str = ""
    color_space: str = ""
    container_ext: str = ""
    has_dolby_vision_rpu: bool = False


@dataclass(frozen=True)
class CodecPolicyDecision:
    """Result of evaluating a video stream against ShareCut's codec and HDR policy."""

    status: CodecPolicyStatus
    code: str
    reason: str
    hdr_transfer: HdrTransfer
    requires_tone_map: bool


@dataclass(frozen=True)
class VideoPreflightInput:
    """Single source video candidate supplied to ingest preflight planning."""

    path: Path
    size_bytes: int
    duration_sec: float | None = None
    stream: VideoStreamDescriptor | None = None
    #: The project has a file with these bytes, so none are copied.
    in_project: bool = False
    #: What its sound takes in a track of its own.
    sound_bytes: int = 0


@dataclass(frozen=True)
class VideoPreflightItem:
    """Per-file storage mode, disk estimate, and codec decision produced by preflight."""

    path: Path
    size_bytes: int
    storage_mode: StorageMode | None
    storage_reason: str
    copy_bytes: int
    preview_bytes: int
    codec_decision: CodecPolicyDecision | None
    accepted: bool
    refusal_reason: str | None
    sound_bytes: int = 0


@dataclass(frozen=True)
class VideoIngestPreflight:
    """Aggregated storage-mode and disk-space preflight summary for video ingest."""

    items: tuple[VideoPreflightItem, ...]
    total_source_bytes: int
    total_copy_bytes: int
    total_preview_bytes: int
    total_additional_bytes: int
    destination_free_bytes: int | None
    has_sufficient_space: bool | None
    total_sound_bytes: int = 0


@dataclass(frozen=True)
class CameraChapterGroup:
    """Ordered group of multi-chapter camera clips or a standalone single clip."""

    group_key: str
    camera_family: CameraFamily
    files: tuple[Path, ...]
    #: Every chapter from the first to the last is there.
    complete: bool = True


@dataclass(frozen=True)
class VendorPersonMedia:
    """Audio and video tracks paired to one speaker in a vendor export folder."""

    speaker_label: str
    audio_paths: tuple[Path, ...]
    video_paths: tuple[Path, ...]


@dataclass(frozen=True)
class VendorFolderPlan:
    """Detected vendor and per-speaker audio/video pairing for an import folder."""

    vendor: VendorKind
    people: tuple[VendorPersonMedia, ...]
    unmatched_paths: tuple[Path, ...]


class _DarwinStatFS(ctypes.Structure):
    _fields_ = [
        ("f_bsize", ctypes.c_uint32),
        ("f_iosize", ctypes.c_int32),
        ("f_blocks", ctypes.c_uint64),
        ("f_bfree", ctypes.c_uint64),
        ("f_bavail", ctypes.c_uint64),
        ("f_files", ctypes.c_uint64),
        ("f_ffree", ctypes.c_uint64),
        ("f_fsid", ctypes.c_int32 * 2),
        ("f_owner", ctypes.c_uint32),
        ("f_type", ctypes.c_uint32),
        ("f_flags", ctypes.c_uint32),
        ("f_fssubtype", ctypes.c_uint32),
        ("f_fstypename", ctypes.c_char * 16),
        ("f_mntonname", ctypes.c_char * 1024),
        ("f_mntfromname", ctypes.c_char * 1024),
        ("f_flags_ext", ctypes.c_uint32),
        ("f_reserved", ctypes.c_uint32 * 7),
    ]


def _first_existing_parent(path: Path) -> Path:
    current = path
    while not current.exists() and current.parent != current:
        current = current.parent
    return current


def _safe_disk_free(path: Path) -> int | None:
    try:
        return shutil.disk_usage(_first_existing_parent(path)).free
    except OSError:
        return None


def _is_darwin_apfs(path: Path) -> bool:
    try:
        if host_platform.syscall_kernel() != "darwin":
            return False
    except host_platform.ForeignKernelError:
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        statfs_fn = getattr(libc, "statfs64", None) or getattr(libc, "statfs", None)
        if statfs_fn is None:
            return False
        statfs_fn.argtypes = (ctypes.c_char_p, ctypes.POINTER(_DarwinStatFS))
        statfs_fn.restype = ctypes.c_int
        buf = _DarwinStatFS()
        if statfs_fn(os.fsencode(path), ctypes.byref(buf)) != 0:
            return False
        return bytes(buf.f_fstypename).split(b"\x00", 1)[0].lower() == b"apfs"
    except OSError:
        return False


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def probe_volume_capabilities(source: Path, destination_dir: Path) -> VolumeCapabilities:
    """Inspect source and destination volumes safely without mutating ``source``."""
    kernel = host_platform.current().kernel
    dest_existing = _first_existing_parent(destination_dir)
    free_bytes = _safe_disk_free(dest_existing)
    try:
        is_same_volume = source.stat().st_dev == dest_existing.stat().st_dev
    except OSError:
        is_same_volume = False

    src_resolved = _safe_resolve(source)
    if kernel == "darwin":
        is_local_fixed = is_same_volume or not str(src_resolved).startswith("/Volumes/")
        supports_clone = is_same_volume and _is_darwin_apfs(dest_existing)
    else:
        is_unc = str(source).startswith(("\\\\", "//")) or str(src_resolved).startswith(
            ("\\\\", "//")
        )
        is_local_fixed = is_same_volume or not is_unc
        supports_clone = False

    return VolumeCapabilities(
        supports_clone=supports_clone,
        is_local_fixed=is_local_fixed,
        is_same_volume=is_same_volume,
        free_bytes=free_bytes,
    )


def choose_storage_mode(
    *,
    size_bytes: int,
    volume: VolumeCapabilities,
    reference_threshold_bytes: int = REFERENCE_SIZE_THRESHOLD_BYTES,
) -> tuple[StorageMode, str]:
    """Select ``clone``, ``reference``, or ``copy`` for an ingested video file."""
    if size_bytes < 0:
        raise CodedValueError("size_bytes must be non-negative", code="invalid_arguments")
    if reference_threshold_bytes < 0:
        raise CodedValueError(
            "reference_threshold_bytes must be non-negative", code="invalid_arguments"
        )
    if volume.supports_clone and volume.is_same_volume:
        return ("clone", "Same-volume copy-on-write clone (zero extra disk).")
    if size_bytes > reference_threshold_bytes and volume.is_local_fixed:
        return (
            "reference",
            "Large file (> 1 GiB) on local fixed storage referenced in place without silent copy.",
        )
    if size_bytes <= reference_threshold_bytes:
        return ("copy", "File at or below 1 GiB threshold copied into episode workspace.")
    return (
        "copy",
        "Large file on removable or network storage copied into workspace after space preflight.",
    )


def estimate_preview_disk_bytes(*, duration_sec: float | None, size_bytes: int) -> int:
    """Estimate proxy, sprite, and still cache bytes required for a video asset."""
    if size_bytes < 0:
        raise CodedValueError("size_bytes must be non-negative", code="invalid_arguments")
    if duration_sec is not None and duration_sec > 0:
        proxy_bytes = int(duration_sec * (DEFAULT_PROXY_BITRATE_BPS / 8.0))
        sprite_bytes = int((duration_sec / 60.0) * DEFAULT_SPRITE_BYTES_PER_MIN)
        return proxy_bytes + sprite_bytes + DEFAULT_STILL_RESERVE_BYTES
    return max(DEFAULT_STILL_RESERVE_BYTES, min(size_bytes // 10, 256 * 1024 * 1024))


def _classify_hdr(codec: str, stream: VideoStreamDescriptor) -> tuple[HdrTransfer, bool]:
    transfer = stream.color_transfer.strip().lower()
    if stream.has_dolby_vision_rpu and codec in _DV_BASE_CODECS:
        return ("dolby_vision_base", True)
    if transfer in {"arib-std-b67", "hlg"}:
        return ("hlg", True)
    if transfer in {"smpte2084", "pq"}:
        return ("pq", True)
    return ("sdr", False)


def _refuse_codec(code: str, reason: str) -> CodecPolicyDecision:
    return CodecPolicyDecision(
        status="refused",
        code=code,
        reason=reason,
        hdr_transfer="sdr",
        requires_tone_map=False,
    )


def check_video_codec_policy(stream: VideoStreamDescriptor) -> CodecPolicyDecision:
    """Enforce camera-RAW refusal first, then codec allowlist and HDR classification."""
    codec = stream.codec_name.strip().lower()
    tag = stream.codec_tag.strip().lower()
    profile = stream.profile.strip().lower()
    ext = stream.container_ext.strip().lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"

    if (
        codec in _PRORES_RAW_CODECS
        or tag in _PRORES_RAW_TAGS
        or (codec in _PRORES_CODECS and "raw" in profile)
    ):
        return _refuse_codec(
            "unsupported_codec_prores_raw",
            "Apple ProRes RAW is a camera-RAW format and cannot be imported directly. "
            "Transcode to ProRes 422 HQ, H.264, or HEVC first.",
        )
    if codec in _BRAW_CODECS or tag == "braw" or ext == ".braw":
        return _refuse_codec(
            "unsupported_codec_braw",
            "Blackmagic RAW (BRAW) is a camera-RAW format and cannot be imported directly. "
            "Transcode to ProRes 422 HQ, H.264, or HEVC first.",
        )
    if codec in _OTHER_RAW_CODECS or ext in _OTHER_RAW_EXTS:
        return _refuse_codec(
            "unsupported_codec_camera_raw",
            f"Camera-RAW format ({codec or ext}) cannot be imported directly. "
            "Transcode to ProRes 422 HQ, H.264, or HEVC first.",
        )
    if codec not in _ACCEPTED_VIDEO_CODECS:
        display = stream.codec_name.strip() or "<unknown>"
        return _refuse_codec(
            "unsupported_video_codec",
            f"Unsupported video codec {display!r}. "
            "Accepted codecs: H.264, HEVC, ProRes 422/4444, VP8, VP9, AV1.",
        )

    hdr_transfer, requires_tone_map = _classify_hdr(codec, stream)
    return CodecPolicyDecision(
        status="accepted",
        code="accepted",
        reason=f"Accepted video codec {stream.codec_name} ({hdr_transfer}).",
        hdr_transfer=hdr_transfer,
        requires_tone_map=requires_tone_map,
    )


def _evaluate_input_codec(item: VideoPreflightInput) -> CodecPolicyDecision | None:
    ext = item.path.suffix.lower()
    if item.stream is not None:
        stream = (
            item.stream if item.stream.container_ext else replace(item.stream, container_ext=ext)
        )
        return check_video_codec_policy(stream)
    if ext in REFUSED_RAW_EXTENSIONS:
        return check_video_codec_policy(VideoStreamDescriptor(codec_name="", container_ext=ext))
    return None


def plan_video_ingest_preflight(
    inputs: Sequence[VideoPreflightInput],
    destination_dir: Path,
    *,
    volume_probe: Callable[[Path, Path], VolumeCapabilities] | None = None,
    reference_threshold_bytes: int = REFERENCE_SIZE_THRESHOLD_BYTES,
    requested_mode: StorageMode | None = None,
) -> VideoIngestPreflight:
    """Compute per-file storage decisions, codec refusals, and destination space preflight.

    ``requested_mode`` replaces the automatic choice for every file. A requested clone
    becomes a copy where the volume cannot clone, and its bytes count against free space.
    """
    if reference_threshold_bytes < 0:
        raise CodedValueError(
            "reference_threshold_bytes must be non-negative", code="invalid_arguments"
        )
    probe = volume_probe or probe_volume_capabilities
    planned_items: list[VideoPreflightItem] = []
    dest_free: int | None = None

    for item in inputs:
        if item.size_bytes < 0:
            raise CodedValueError("size_bytes must be non-negative", code="invalid_arguments")
        decision = _evaluate_input_codec(item)
        if decision is not None and decision.status == "refused":
            planned_items.append(
                VideoPreflightItem(
                    item.path, item.size_bytes, None, "", 0, 0, decision, False, decision.reason
                )
            )
            continue

        vol = probe(item.path, destination_dir)
        if dest_free is None and vol.free_bytes is not None:
            dest_free = vol.free_bytes
        mode, reason = choose_storage_mode(
            size_bytes=item.size_bytes,
            volume=vol,
            reference_threshold_bytes=reference_threshold_bytes,
        )
        if requested_mode == "clone" and not (vol.supports_clone and vol.is_same_volume):
            mode, reason = "copy", "This volume cannot clone files, so the file is copied."
        elif requested_mode is not None:
            mode, reason = requested_mode, "Chosen for this import."
        copy_bytes = item.size_bytes if mode == "copy" and not item.in_project else 0
        preview_bytes = estimate_preview_disk_bytes(
            duration_sec=item.duration_sec, size_bytes=item.size_bytes
        )
        planned_items.append(
            VideoPreflightItem(
                item.path,
                item.size_bytes,
                mode,
                reason,
                copy_bytes,
                preview_bytes,
                decision,
                True,
                None,
                item.sound_bytes,
            )
        )

    if dest_free is None and volume_probe is None:
        dest_free = _safe_disk_free(destination_dir)

    total_source_bytes = sum(row.size_bytes for row in planned_items if row.accepted)
    total_copy_bytes = sum(row.copy_bytes for row in planned_items)
    total_preview_bytes = sum(row.preview_bytes for row in planned_items)
    total_sound_bytes = sum(row.sound_bytes for row in planned_items)
    total_additional_bytes = total_copy_bytes + total_preview_bytes + total_sound_bytes
    has_sufficient_space = None if dest_free is None else dest_free >= total_additional_bytes

    return VideoIngestPreflight(
        items=tuple(planned_items),
        total_source_bytes=total_source_bytes,
        total_copy_bytes=total_copy_bytes,
        total_preview_bytes=total_preview_bytes,
        total_additional_bytes=total_additional_bytes,
        destination_free_bytes=dest_free,
        has_sufficient_space=has_sufficient_space,
        total_sound_bytes=total_sound_bytes,
    )


@dataclass(frozen=True)
class _ChapterEntry:
    kind: CameraFamily
    bucket_id: tuple[Path, str, str] | None
    key_str: str
    path: Path


def _match_gopro(path: Path) -> tuple[str, int] | None:
    stem = path.stem
    hero = _GOPRO_HERO_RE.match(stem)
    if hero is not None:
        return (
            f"gopro:{hero.group('prefix').upper()}:{hero.group('num')}",
            int(hero.group("chap")),
        )
    legacy_head = _GOPRO_LEGACY_HEAD_RE.match(stem)
    if legacy_head is not None:
        return (f"gopro:GOPR:{legacy_head.group('num')}", 0)
    legacy_part = _GOPRO_LEGACY_PART_RE.match(stem)
    if legacy_part is not None:
        return (f"gopro:GOPR:{legacy_part.group('num')}", int(legacy_part.group("chap")))
    return None


def group_camera_chapters(paths: Sequence[Path]) -> list[CameraChapterGroup]:
    """Group multi-chapter GoPro and explicit chapter-suffix clips while keeping singles separate."""
    buckets: dict[tuple[CameraFamily, tuple[Path, str, str]], list[tuple[int, Path]]] = {}
    entries: list[_ChapterEntry] = []

    for path in paths:
        gopro_hit = _match_gopro(path)
        if gopro_hit is not None:
            key_str, chap_num = gopro_hit
            bucket_id = (path.parent, key_str, path.suffix.lower())
            buckets.setdefault(("gopro", bucket_id), []).append((chap_num, path))
            entries.append(_ChapterEntry("gopro", bucket_id, key_str, path))
            continue

        suffix_hit = _CHAPTER_SUFFIX_RE.match(path.stem)
        if suffix_hit is not None:
            stem_key = name_key(suffix_hit.group("stem"))
            suffix_id = (path.parent, stem_key, path.suffix.lower())
            buckets.setdefault(("chapter_suffix", suffix_id), []).append(
                (int(suffix_hit.group("chap")), path)
            )
            entries.append(
                _ChapterEntry(
                    "chapter_suffix", suffix_id, f"chapter:{stem_key}{path.suffix.lower()}", path
                )
            )
            continue

        entries.append(_ChapterEntry("single", None, f"single:{path.name}", path))

    groups: list[CameraChapterGroup] = []
    emitted: set[tuple[CameraFamily, tuple[Path, str, str]]] = set()
    for entry in entries:
        if entry.bucket_id is not None:
            token = (entry.kind, entry.bucket_id)
            bucket = buckets[token]
            if entry.kind == "gopro" or len(bucket) >= 2:
                if token in emitted:
                    continue
                emitted.add(token)
                rows = sorted(bucket, key=lambda row: (row[0], str(row[1])))
                ordered = tuple(path for _, path in rows)
                numbers = [chapter for chapter, _ in rows]
                complete = numbers == list(range(numbers[0], numbers[0] + len(numbers)))
                groups.append(CameraChapterGroup(entry.key_str, entry.kind, ordered, complete))
                continue
        groups.append(CameraChapterGroup(f"single:{entry.path.name}", "single", (entry.path,)))
    return groups


def _detect_vendor(folder_name: str, paths: Sequence[Path]) -> VendorKind:
    blob = " ".join([folder_name, *(p.name for p in paths)]).lower()
    for vendor in _VENDOR_ORDER:
        if vendor in blob:
            return vendor
    return "unknown"


def _title_word(word: str) -> str:
    if any(ch.isupper() for ch in word[1:]):
        return word
    return word[:1].upper() + word[1:].lower()


def _normalize_speaker_label(stem: str, noise: frozenset[str] = _VENDOR_NOISE_TOKENS) -> str | None:
    stem = _GUID_RE.sub(" ", normalize("NFC", stem))
    stem = _DATE_RE.sub(" ", stem)
    stem = _LONG_DIGITS_RE.sub(" ", stem)
    stem = _PICTURE_SIZE_RE.sub(" ", stem)
    stem = _VENDOR_WORD_RE.sub(" ", stem)
    stem = _CAMEL_RE.sub(" ", stem)
    raw_parts = [p for p in _WORD_BREAK_RE.split(stem) if p]
    words = [p for p in raw_parts if p.lower() not in noise and not p.isdigit()]
    if not words:
        return None
    return " ".join(_title_word(w) for w in words)


def short_name(name: str) -> str:
    """*name* as it is shown and stored: of a long one the start and the end, which can differ."""
    half = _NAME_MAX_CHARS // 2
    is_long = len(name) > _NAME_MAX_CHARS
    return f"{name[: half - 1].rstrip()}…{name[-half:].lstrip()}" if is_long else name


def shown_key(name: str) -> str:
    """The :func:`name_key` of a name of the show, which can be longer than a file's as shown."""
    return name_key(short_name(name.strip()))


def is_card_folder(name: str) -> bool:
    """Whether a camera made a folder of this *name*, so that it says nothing about its files."""
    return _CARD_FOLDER_RE.match(name) is not None


def _folder_name(name: str) -> str | None:
    """The name in a folder's, without the card or the device: ``Alex iPhone 15`` is Alex."""
    words = _WORD_BREAK_RE.split(name)
    if any(word.lower() in _DEVICE_TOKENS for word in words):
        words = [
            word
            for word in words
            if word.lower() not in _DEVICE_TOKENS | _MODEL_TOKENS
            and not any(ch.isdigit() for ch in word)
        ]
    label = _normalize_speaker_label(" ".join(words), _VENDOR_NOISE_TOKENS | _FOLDER_NOISE_TOKENS)
    return label if label is not None and len(label) > 1 else None  # "Card A", "A Cam"


def _folder_label(path: Path, root: Path | None) -> str:
    """Whose files a folder holds, by the nearest name on the way up to *root* that says so."""
    for folder in path.parents:
        if root is not None and not folder.is_relative_to(root):
            break
        label = None if is_card_folder(folder.name) else _folder_name(folder.name)
        if label is not None:
            return label
        if root is None:
            break
    return _NO_NAME


def _video_label(path: Path, root: Path | None) -> str:
    camera = _CAMERA_FILE_RE.match(path.stem)
    if camera is None:
        return _normalize_speaker_label(path.stem) or _folder_label(path, root)
    # One letter is a lens (DJI), and digits before letters are a reel.
    added = filter(_NAME_WORD_RE.fullmatch, _WORD_BREAK_RE.split(path.stem[camera.end() :]))
    names = [word for word in added if word.lower() not in _CAMERA_SUFFIX_TOKENS]
    return _normalize_speaker_label(" ".join(names)) or _folder_label(path, root)


def video_person(path: Path) -> str:
    """Whose video *path* is, by its name or by that of the folder it is in, however long."""
    return _video_label(path, None)


def person_of(group: CameraChapterGroup) -> str:
    """Whose recording *group* is, by the name of its first file, however long."""
    path = group.files[0]
    chapter = _CHAPTER_SUFFIX_RE.match(path.stem) if group.camera_family != "gopro" else None
    if chapter is not None and len(group.files) > 1:
        path = path.with_stem(chapter.group("stem"))
    return video_person(path)


def pair_vendor_folder_media(
    paths: Sequence[Path], *, folder_name: str = "", root: Path | None = None
) -> VendorFolderPlan:
    """Detect recording vendor and pair audio and video files by normalized speaker label.

    A video that a camera named takes the label of its folder, looked for up to *root*.
    """
    vendor = _detect_vendor(folder_name, paths)
    audio_by_speaker: dict[str, list[Path]] = {}
    video_by_speaker: dict[str, list[Path]] = {}
    labels_by_key: dict[str, str] = {}
    unmatched: list[Path] = []

    for path in paths:
        is_audio = path.suffix.lower() in AUDIO_MEDIA_EXTENSIONS
        is_video = is_video_media_path(path)
        if not is_audio and not is_video:
            unmatched.append(path)
            continue
        label = _video_label(path, root) if is_video else _normalize_speaker_label(path.stem)
        if label is None:
            unmatched.append(path)
            continue
        key = name_key(label)
        labels_by_key.setdefault(key, label)
        (audio_by_speaker if is_audio else video_by_speaker).setdefault(key, []).append(path)

    taken: set[str] = set()
    people = tuple(
        VendorPersonMedia(
            speaker_label=free_name(short_name(labels_by_key[key]), taken),
            audio_paths=tuple(sorted(audio_by_speaker.get(key, ()), key=str)),
            video_paths=tuple(sorted(video_by_speaker.get(key, ()), key=str)),
        )
        for key in sorted(labels_by_key)
    )
    return VendorFolderPlan(vendor=vendor, people=people, unmatched_paths=tuple(unmatched))
