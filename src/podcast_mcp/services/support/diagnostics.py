"""User-triggered sanitized diagnostics zip for support requests.

Nothing here is uploaded. The caller attaches the zip to a support request.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel

import podcast_mcp
from podcast_mcp import settings
from podcast_mcp.config.defaults import cache_dir, whisper_cache_dir
from podcast_mcp.config.distribution import runtime_distribution_metadata
from podcast_mcp.config.runtime import configured_secrets
from podcast_mcp.engines.models.whisper import resolve_whisper_model, whisper_model_is_cached
from podcast_mcp.models import EPISODE_PROJECT_FILENAME, EpisodeProject
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    ProjectVersionUnsupportedError,
)
from podcast_mcp.services.app import resolve_gui_static_root
from podcast_mcp.services.collaboration import get_share_registry
from podcast_mcp.services.pipeline import NetworkCause, component_status
from podcast_mcp.services.support.doctor import (
    ffmpeg_probe_info,
    python_runtime_info,
    run_doctor_checks,
)
from podcast_mcp.services.support.results import (
    DiagnosticsReportPayload,
    GpuFlags,
    ProjectCounts,
    RedactKwargs,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.diagnostics_bundle_contract import (
    MAX_BUNDLE_BYTES,
    diagnostics_log_archive_name,
    is_safe_diagnostics_log_name,
)
from podcast_mcp.util.hardware import accelerator_preference, hardware_profile
from podcast_mcp.util.model_assets import rnnoise_model_path
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE
from podcast_mcp.util.redact import compile_secret_redactor, sanitize

TOKEN_PREFIX_MIN = 6
LOG_TAIL_LINES = 500
LOG_TAIL_MAX_BYTES = 256 * 1024
MAX_LOG_FILES = 32
BUNDLE_NAME_PREFIX = "sharecut-diagnostics-"
BUNDLE_NAME_RE = re.compile(r"^sharecut-diagnostics-\d{8}T\d{6}Z-[0-9a-f]{6}\.zip$")
FORBIDDEN_LOG_NAMES = frozenset(
    {
        "shares.json",
        "sync.db",
        "relay.yaml",
        EPISODE_PROJECT_FILENAME,
    }
)
_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".aiff"})
ENV_ALLOWLIST = (
    "PODCAST_WHISPER_MODEL",
    "PODCAST_MCP_CACHE",
    "PODCAST_MCP_FFMPEG",
    "PODCAST_MCP_FFPROBE",
    "PODCAST_MCP_PIPELINE_DEFAULTS",
    "PODCAST_GUI_DIST",
    "PODCAST_GUI_OPENAPI",
    "PODCAST_GUI_MAX_BODY_BYTES",
    "PODCAST_SESSION_AUTHZ",
    "PODCAST_SESSION_TOKEN",
    "PODCAST_SIDECAR_BOOT_TOKEN",
    "PODCAST_SIDECAR_EPHEMERAL",
    "PODCAST_SIDECAR_LISTEN_FILE",
    "PODCAST_RATE_LIMIT",
    "PODCAST_RELAY_RATE_LIMIT",
    "PODCAST_EXTENSIONS",
    "PODCAST_BATCH",
    "PODCAST_REVIEW_CORS_ORIGINS",
    "PODCAST_PUBLIC_ORIGIN",
    "PODCAST_SHARE_ACCOUNTS",
    "PODCAST_MAGIC_LINK_PRINT",
    "PODCAST_PROGRESS_COMPLIANCE",
    "PODCAST_SHARE_REGISTRY",
)
_BOOL_VALUES = frozenset({"0", "1", "true", "false", "yes", "no", "on", "off"})
_README = f"""ShareCut Studio diagnostics bundle
=================================

This zip was created on your machine. Creation does not upload it.

Contents
--------
- report.json — versions, doctor checks, project counts (no transcript text)
- README.txt — this file
- sidecar.log and other *.log tails from the app state directory (sanitized)

Not included
------------
Audio, transcripts, {EPISODE_PROJECT_FILENAME}, shares.json, sync.db, relay.yaml,
or share tokens. Link tokens are masked twice before the zip is written: by share
route path, and by value against every token this computer knows.

How to report
-------------
1. In Help, preview the zip, describe the problem, and explicitly consent
   before submitting when a report relay is configured. The zip and description
   become public.
2. Otherwise attach this zip to a support request (Help → Open support).
3. Do not attach episode audio or project JSON.
"""


NOT_OPENED_STATEMENT = (
    "The episode could not be opened, so this report has no project counts. "
    "Job messages and log tails are sanitized, as in every report."
)


class EpisodeOpenCode(StrEnum):
    NOT_FOUND = "project_not_found"
    BUSY = PROJECT_BUSY_CODE
    OLD_FILENAME = "project_old_filename"
    UNREADABLE = ProjectUnreadableError.code
    VERSION_NEWER = ProjectVersionNewerError.code
    VERSION_UNSUPPORTED = ProjectVersionUnsupportedError.code
    FAILED = "project_open_failed"


@dataclass(frozen=True)
class UnopenedEpisode:
    """An episode the host asked about that could not be opened: why, and where its folder is."""

    code: EpisodeOpenCode
    workspace: Path


@dataclass(frozen=True)
class BundleReport:
    path: Path
    filename: str
    support_url: str
    size_bytes: int


def default_bundle_dir() -> Path:
    return host_platform.data_roots().exports


def bundle_filename(*, when: datetime | None = None, nonce: str | None = None) -> str:
    stamp = (when or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    suffix = nonce if nonce is not None else secrets.token_hex(3)
    return f"{BUNDLE_NAME_PREFIX}{stamp}-{suffix}.zip"


def is_allowed_bundle_name(name: str) -> bool:
    if not name or "/" in name or "\\" in name or ".." in name:
        return False
    return BUNDLE_NAME_RE.fullmatch(name) is not None


def resolve_bundle_file(name: str, *, extra_dirs: list[Path] | None = None) -> Path | None:
    """Return a zip under ``extra_dirs`` if the filename is allowlisted."""
    if not is_allowed_bundle_name(name):
        return None
    for directory in extra_dirs or []:
        path = directory / name
        try:
            resolved = path.resolve()
            parent = directory.expanduser().resolve()
        except OSError:
            continue
        if resolved.is_file() and resolved.parent == parent:
            return resolved
    return None


def sidecar_log_candidates() -> list[Path]:
    """Log locations from the frozen sidecar launcher (macOS / Windows / Linux)."""
    paths: list[Path] = []
    local = settings.text("LOCALAPPDATA")
    if local:
        paths.append(Path(local) / "SharecutStudio" / "sidecar.log")
    xdg = settings.text("XDG_STATE_HOME")
    if xdg:
        paths.append(Path(xdg) / "SharecutStudio" / "sidecar.log")
    paths.extend(log_dir / "sidecar.log" for log_dir in host_platform.data_roots().log_dirs)
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in paths:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def state_log_dirs() -> list[Path]:
    return list(dict.fromkeys(path.parent for path in sidecar_log_candidates()))


def _regular_log_file(path: Path, *, directory: Path | None = None) -> Path | None:
    """Return a resolved regular file, or None if it is a symlink / escape."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if Path(resolved).name in FORBIDDEN_LOG_NAMES:
        return None
    if directory is None:
        return resolved
    try:
        parent = directory.resolve()
    except (OSError, AttributeError):
        return resolved
    try:
        resolved.relative_to(parent)
    except ValueError:
        return None
    except OSError:
        return resolved
    return resolved


def _env_value(raw: str) -> str:
    stripped = raw.strip()
    if stripped.lower() in _BOOL_VALUES:
        return stripped.lower()
    if stripped.isdigit() and 1 <= int(stripped) <= 65535:
        return stripped
    return "<redacted>"


def collect_env_flags() -> Mapping[str, str]:
    out: dict[str, str] = {}
    for name in ENV_ALLOWLIST:
        if settings.is_set(name):
            out[name] = _env_value(settings.value(name))
    return out


def _gpu_flags() -> GpuFlags:
    """Accelerators ONNX Runtime can use here: ``cuda`` (CUDA provider), ``coreml`` (Core ML)."""
    try:
        import onnxruntime
    except ImportError:
        return {"cuda": False, "coreml": False}
    providers = set(onnxruntime.get_available_providers())
    return {
        "cuda": "CUDAExecutionProvider" in providers,
        "coreml": "CoreMLExecutionProvider" in providers,
    }


def _project_counts(project: EpisodeProject | None) -> ProjectCounts | None:
    if project is None:
        return None
    return {
        "schema_version": project.version,
        "tracks": len(project.tracks),
        "clips": len(project.clips),
        "decisions": len(project.edit_decisions),
        "comments": len(project.comments),
    }


def _disk_free_bytes(path: Path) -> int | None:
    try:
        return int(shutil.disk_usage(path).free)
    except OSError:
        return None


_NAMES_CACHE: tuple[int, frozenset[str]] | None = None


def _model_field_names() -> frozenset[str]:
    """The field names and aliases of every pydantic model this package defines.

    ``sanitize`` keeps these in a validation error's location and masks the rest, which are
    keys of the document. Read from the models loaded now (a model nobody imported cannot be in
    a log), and kept until another model is defined.
    """
    global _NAMES_CACHE
    models: list[type[BaseModel]] = []
    pending = [BaseModel]
    while pending:
        for sub in pending.pop().__subclasses__():
            pending.append(sub)
            if sub.__module__.split(".")[0] == "podcast_mcp":
                models.append(sub)
    if _NAMES_CACHE is not None and _NAMES_CACHE[0] == len(models):
        return _NAMES_CACHE[1]
    names: set[str] = set()
    for model in models:
        for name, field in model.model_fields.items():
            names.add(name)
            for alias in (field.alias, field.validation_alias, field.serialization_alias):
                if isinstance(alias, str):
                    names.add(alias)
    _NAMES_CACHE = (len(models), frozenset(names))
    return _NAMES_CACHE[1]


def _redact_kwargs(*, home: Path, workspace: Path | None) -> RedactKwargs:
    extra: list[tuple[Path, str]] = []
    for path, token in (
        (cache_dir(), "<cache>"),
        (whisper_cache_dir(), "<whisper-cache>"),
        (rnnoise_model_path(), "<rnnoise-model>"),
    ):
        try:
            extra.append((path, token))
        except OSError:
            continue
    raw = settings.text("PODCAST_MCP_CACHE")
    if raw:
        extra.append((Path(raw).expanduser(), "<cache>"))
    return {
        "home": home,
        "workspace": workspace,
        "extra": extra,
        "field_names": _model_field_names(),
    }


def _gui_dist_present() -> bool:
    return (resolve_gui_static_root() / "index.html").is_file()


def _report_job_snapshots(
    snapshots: list[dict[str, Any]] | None, *, limit: int = 10
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for snap in (snapshots or [])[:limit]:
        steps = snap.get("steps") or []
        phase = None
        if steps:
            last = steps[-1] if isinstance(steps[-1], dict) else {}
            phase = last.get("name")
        message = snap.get("message")
        row = {
            "kind": snap.get("kind"),
            "status": snap.get("status"),
            "phase": phase,
            "elapsed_sec": snap.get("elapsed_sec"),
            "message": str(message) if message else None,
        }
        failure = snap.get("failure")
        cause = failure.get("cause") if isinstance(failure, dict) else None
        if cause in get_args(NetworkCause):
            row["cause"] = cause
        rows.append(row)
    return rows


def _read_log_tail(
    path: Path, *, lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES
) -> str:
    size = 0
    to_read = 0
    data = b""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size <= 0:
                return ""
            to_read = min(size, max_bytes)
            handle.seek(size - to_read)
            data = handle.read(to_read)
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    if to_read < size:
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :]
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


def _collect_logs(*, include_logs: bool, home: Path, workspace: Path | None) -> Mapping[str, str]:
    if not include_logs:
        return {}
    collected: dict[str, str] = {}
    used_names: set[str] = set()
    sidecar_seen: set[Path] = set()
    for path in sidecar_log_candidates():
        key = _regular_log_file(path, directory=path.parent)
        if key is None or key in sidecar_seen:
            continue
        sidecar_seen.add(key)
        name = diagnostics_log_archive_name("sidecar.log", used_names)
        used_names.add(name)
        collected[name] = sanitize(
            _read_log_tail(path),
            **_redact_kwargs(home=home, workspace=workspace),
        )
    for directory in state_log_dirs():
        if not directory.is_dir():
            continue
        if len(collected) >= MAX_LOG_FILES:
            break
        try:
            children = list(directory.glob("*.log"))
        except OSError:
            continue
        ranked: list[tuple[float, Path, Path]] = []
        for path in children:
            if path.suffix.lower() in _AUDIO_SUFFIXES:
                continue
            resolved = _regular_log_file(path, directory=directory)
            if resolved is None:
                continue
            try:
                mtime = path.lstat().st_mtime
            except OSError:
                mtime = 0.0
            ranked.append((mtime, path, resolved))
        ranked.sort(key=lambda row: row[0], reverse=True)
        for _mtime, path, resolved in ranked:
            if len(collected) >= MAX_LOG_FILES:
                break
            if resolved in sidecar_seen:
                continue
            sidecar_seen.add(resolved)
            preferred_name = (
                f"{directory.name}-{path.name}" if path.name in used_names else path.name
            )
            name = diagnostics_log_archive_name(preferred_name, used_names)
            used_names.add(name)
            collected[name] = sanitize(
                _read_log_tail(path),
                **_redact_kwargs(home=home, workspace=workspace),
            )
    return collected


def _truncate_logs(logs: Mapping[str, str], *, budget: int) -> Mapping[str, str]:
    """Keep logs under ``budget`` bytes, dropping oldest lines first."""
    encoded = {name: body.encode("utf-8") for name, body in logs.items()}
    total = sum(len(b) for b in encoded.values())
    if total <= budget:
        return logs
    # Drop from the largest log until we fit.
    names = sorted(encoded, key=lambda n: len(encoded[n]), reverse=True)
    for name in names:
        overflow = total - budget
        if overflow <= 0:
            break
        blob = encoded[name]
        keep = max(0, len(blob) - overflow)
        encoded[name] = blob[-keep:] if keep else b""
        total = sum(len(b) for b in encoded.values())
    return {name: blob.decode("utf-8", errors="replace") for name, blob in encoded.items()}


def _redact_report_value(value: Any, redact_text: Callable[[str], str]) -> Any:
    if isinstance(value, dict):
        return {
            redact_text(key) if isinstance(key, str) else key: _redact_report_value(
                item, redact_text
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact_report_value(item, redact_text) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_text(str(value))


def _build_report_json(
    project: EpisodeProject | None,
    *,
    workspace: Path | None,
    job_snapshots: list[dict[str, Any]] | None,
    unopened: UnopenedEpisode | None = None,
) -> DiagnosticsReportPayload:
    doctor = run_doctor_checks(project)
    model = resolve_whisper_model()
    disk_target = workspace if workspace is not None else Path.home()
    disk_free = _disk_free_bytes(disk_target)
    if disk_free is None and unopened is not None:
        disk_free = _disk_free_bytes(Path.home())
    return {
        "app_version": podcast_mcp.__version__,
        "python": python_runtime_info(),
        "os": {
            "system": host_platform.current().system_label,
            "release": host_platform.release(),
            "machine": host_platform.machine(),
        },
        "ffmpeg": ffmpeg_probe_info(),
        "whisper": {
            "model": model,
            "cached": whisper_model_is_cached(model, memoize=True),
        },
        "gpu": _gpu_flags(),
        "hardware": hardware_profile().to_dict(accelerator_preference()),
        "gui_dist_present": _gui_dist_present(),
        "doctor": doctor.to_json(),
        "bootstrap": component_status(),
        "disk_free_bytes": disk_free,
        "project": _project_counts(project),
        "jobs": _report_job_snapshots(job_snapshots),
        "env": collect_env_flags(),
        "created_at": datetime.now(UTC).isoformat(),
    }


class DiagnosticsService:
    """Build a sanitized diagnostics zip (CLI + host GUI)."""

    def build_bundle(
        self,
        project: EpisodeProject | None,
        *,
        out_dir: Path,
        include_logs: bool = True,
        job_snapshots: list[dict[str, Any]] | None = None,
        unopened: UnopenedEpisode | None = None,
    ) -> BundleReport:
        home = Path.home()
        workspace: Path | None = None
        if project is not None and project.workspace_dir:
            workspace = Path(project.workspace_dir)
        elif unopened is not None:
            workspace = unopened.workspace
        out_dir = out_dir.expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)

        with resolve_progress_task(
            "diagnostics",
            "Diagnostics bundle",
            total=3,
            prefer_parent=True,
        ) as task:
            task.set_phase("collecting", "Collecting environment…")
            payload = _build_report_json(
                project,
                workspace=workspace,
                job_snapshots=job_snapshots,
                unopened=unopened,
            )
            task.advance(1, message="Collected")

            task.set_phase("redacting", "Redacting logs…")
            logs = _collect_logs(include_logs=include_logs, home=home, workspace=workspace)
            redaction = _redact_kwargs(home=home, workspace=workspace)
            README = sanitize(
                _README + (f"\n{NOT_OPENED_STATEMENT}\n" if unopened is not None else ""),
                **redaction,
            )
            redact_tokens = compile_secret_redactor(
                sorted(get_share_registry().known_tokens()), min_prefix=TOKEN_PREFIX_MIN
            )
            # Configured values are human-chosen, so only the exact value is masked: a
            # prefix rule would also hide ordinary text such as "change" or "podcast".
            redact_configured = compile_secret_redactor(configured_secrets())

            def redact_collected_text(text: str) -> str:
                return sanitize(redact_configured(redact_tokens(text)), **redaction)

            def redact_report_text(text: str) -> str:
                return redact_collected_text(sanitize(text, **redaction))

            safe_payload: DiagnosticsReportPayload = _redact_report_value(
                payload, redact_report_text
            )
            if unopened is not None:
                safe_payload["episode_not_opened"] = {
                    "code": unopened.code.value,
                    "statement": redact_report_text(NOT_OPENED_STATEMENT),
                }
            report_text = json.dumps(safe_payload, indent=2)
            logs = {name: redact_collected_text(body) for name, body in logs.items()}
            fixed = len(report_text.encode("utf-8")) + len(README.encode("utf-8"))
            log_budget = max(0, MAX_BUNDLE_BYTES - fixed - 64_000)
            logs = _truncate_logs(logs, budget=log_budget)
            task.advance(1, message="Redacted")

            task.set_phase("zipping", "Writing zip…")
            filename = bundle_filename()
            zip_path = out_dir / filename
            tmp_fd, tmp_name = tempfile.mkstemp(
                prefix=BUNDLE_NAME_PREFIX, suffix=".zip", dir=out_dir
            )
            os.close(tmp_fd)
            tmp_path = Path(tmp_name)
            try:
                with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr("report.json", report_text)
                    zf.writestr("README.txt", README)
                    for name, body in logs.items():
                        if not is_safe_diagnostics_log_name(name):
                            continue
                        zf.writestr(name, body)
                size = tmp_path.stat().st_size
                if size > MAX_BUNDLE_BYTES:
                    raise RuntimeError("diagnostics bundle exceeded 5 MB after truncation")
                publish_completed_file(tmp_path, zip_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            task.advance(1, message="Zipped")

        return BundleReport(
            path=zip_path,
            filename=filename,
            support_url=runtime_distribution_metadata().support_url,
            size_bytes=size,
        )
