"""Scratch relocation and source evidence for the golden-ear harness."""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.engines.play_audit import PREMIX_HASH_NAME, PREMIX_NAME
from podcast_mcp.engines.premix_record import read_premix_record, write_premix_record
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME, workspace_artifacts_dir
from podcast_mcp.project.io import (
    copy_relocated_workspace,
    require_episode_project_file,
    rewrite_workspace_dir,
)
from podcast_mcp.util.atomic_json import copy_file_atomic, load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp

from .golden_ear_results import SourceFingerprint

SOURCE_FP_NAME = ".golden_ear_source.json"


def source_fingerprint(src_file: Path) -> SourceFingerprint:
    path = src_file.resolve()
    size, mtime_ns = file_stamp(path).content
    return {"path": str(path), "mtime_ns": mtime_ns, "size": size}


def _copy_premix(src_ws: Path, dest_ws: Path) -> None:
    """Copy ``premix.wav`` and the hash of the mix it was made from.

    The copy has no stems, and a stem's hash names its workspace, so the stems stay unrecorded.
    """
    premix = workspace_artifacts_dir(src_ws) / PREMIX_NAME
    if not premix.is_file():
        return
    dest_dir = workspace_artifacts_dir(dest_ws)
    copy_file_atomic(premix, dest_dir / PREMIX_NAME)
    mix_hash = workspace_artifacts_dir(src_ws) / PREMIX_HASH_NAME
    if mix_hash.is_file():
        record = replace(read_premix_record(mix_hash), stems=None)
        write_premix_record(dest_dir / PREMIX_HASH_NAME, record)


def copy_relocated_project(src_project: Path, dest_workspace: Path) -> Path:
    """Copy an episode tree with partial-dir publish, fingerprint, and samefile guard."""
    src_file = require_episode_project_file(src_project)
    src_ws = src_file.parent.resolve()
    dest_ws = dest_workspace.expanduser().resolve()
    dest_file = dest_ws / EPISODE_PROJECT_FILENAME
    if dest_ws.exists() and dest_ws.samefile(src_ws):
        raise CodedValueError(
            "output workspace must not be the source project", code="golden_ear_output_is_source"
        )
    if dest_file.is_file() and dest_file.samefile(src_file):
        raise CodedValueError(
            "output workspace must not be the source project", code="golden_ear_output_is_source"
        )
    if dest_ws == src_ws or src_ws in dest_ws.parents:
        raise CodedValueError(
            "output workspace must not be inside the source project",
            code="golden_ear_output_inside_source",
        )
    fp = source_fingerprint(src_file)
    marker = dest_ws / SOURCE_FP_NAME
    if dest_file.is_file():
        stored = load_json_object(marker) or {}
        if stored == fp:
            return dest_file
        raise FileExistsError(f"workspace exists with a different source fingerprint: {dest_ws}")
    if dest_ws.exists():
        raise FileExistsError(f"workspace exists without project file: {dest_ws}")
    partial = dest_ws.with_name(dest_ws.name + ".partial")
    if partial.exists():
        shutil.rmtree(partial)
    copy_relocated_workspace(src_file, partial)
    _copy_premix(src_ws, partial)
    write_json_atomic(partial / SOURCE_FP_NAME, dict(fp))
    os.replace(partial, dest_ws)
    # The relocated copy deliberately excludes source history. Keep its new
    # proposal baseline honest rather than leaving a dangling source cursor.
    return rewrite_workspace_dir(dest_file, reset_excluded_history=True)


def _reuse_workspace(src_file: Path, prev_ws: Path, dest_ws: Path) -> Path | None:
    dest_file = dest_ws / EPISODE_PROJECT_FILENAME
    prev_file = prev_ws / EPISODE_PROJECT_FILENAME
    if not prev_file.is_file():
        return None
    src_ws = src_file.parent.resolve()
    if prev_ws.exists() and prev_ws.samefile(src_ws):
        return None
    if prev_file.samefile(src_file):
        return None
    stored = load_json_object(prev_ws / SOURCE_FP_NAME) or {}
    if stored != source_fingerprint(src_file):
        return None
    if dest_ws.exists():
        shutil.rmtree(dest_ws)
    shutil.copytree(prev_ws, dest_ws)
    return rewrite_workspace_dir(dest_file, source=src_file)


def _prepare_workspace(src_file: Path, out: Path, staging: Path) -> Path:
    dest_ws = staging / "workspace"
    dest_file = _reuse_workspace(src_file, out / "workspace", dest_ws)
    if dest_file is None:
        dest_file = copy_relocated_project(src_file, dest_ws)
    # A reused workspace can hold an older refine decision, which is input evidence.
    # Keep exactly the source's current one, in the project and in the older sidecar;
    # the ordinary EditService gate still checks its status and fingerprint.
    rewrite_workspace_dir(dest_file, source_setup_from=src_file)
    source_refine = workspace_artifacts_dir(src_file.parent) / REFINE_GATE.filename
    scratch_refine = workspace_artifacts_dir(dest_ws) / REFINE_GATE.filename
    if source_refine.is_file():
        copy_file_atomic(source_refine, scratch_refine)
    else:
        scratch_refine.unlink(missing_ok=True)
    return dest_file


def _publish_build_workspace(staging: Path, out: Path) -> None:
    """Publish the complete staged pack and repoint its disposable project."""
    old: Path | None = None
    if out.exists():
        old = out.parent / f".{out.name}.old"
        if old.exists():
            shutil.rmtree(old)
        os.replace(out, old)
    os.replace(staging, out)
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)
    rewrite_workspace_dir(out / "workspace" / EPISODE_PROJECT_FILENAME)
