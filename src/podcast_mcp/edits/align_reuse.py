"""Step-level reuse for ``align_tracks``: skip the plan when its inputs are what a no-op run saw.

A full run plans every dialogue clip (bleed scoring, acoustic xcorr, bleed latency), applies
the plans and writes ``artifacts/alignment/conversation_align.json``. The planner is a pure
function of what it reads, so a run whose inputs equal an earlier run's makes the same plans.

The sidecar ``artifacts/alignment/reuse.json`` records the input key a finished run left
behind and whether that run changed any of its own inputs (``moved``). Reuse needs all of:

* the stored run changed none of its inputs (its key before == its key after), so the state
  it left is the state it planned on;
* the input key now equals the stored one;
* the align artifact is on disk with the bytes that run wrote.

Then a full run now would plan on exactly the input the stored run planned on, apply nothing
and write the same artifact, so skipping it is exact. No fixed-point claim is needed: a run
that moved a clip (or relabelled ``meta.ingest_alignment``, or changed a word start) is
never reused; the next run recomputes and, if that one changes nothing, arms reuse.

The key covers everything the planner reads (``align_input_key``). Anything else that can
change its output bumps ``ALGO_VERSION``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.conversation_align import align_artifact_path
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

# Bump whenever the planner, apply or artifact writer changes what they produce from the
# same inputs, so a sidecar an older build wrote never skips a run of the new one.
ALGO_VERSION = 1
REUSE_SUMMARY = "reused alignment (inputs unchanged)"

# Track fields later pipeline steps or the mixer write and the planner never reads.
_TRACK_FIELDS_NOT_READ = frozenset(
    {
        "gain_db",
        "balance_basis",
        "fader_db",
        "room_tone",
        "room_tone_origin",
        "gate_fill",
        "proxy",
    }
)
# Test and pipeline injections in ``defaults`` that change what the planner measures.
_PLANNER_INJECTIONS = ("_align_acoustic_fn", "_align_acoustic_confirm_fn")


def reuse_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/alignment/reuse.json``, next to the align artifact it vouches for."""
    return align_artifact_path(project).parent / "reuse.json"


def _audio_revisions(project: EpisodeProject) -> list[Any]:
    """Revision of every media file a dialogue clip or lane can read (None when missing)."""
    stored = [t.media.path for t in project.tracks if t.media is not None]
    stored += [s.path for s in project.sources]
    out: list[Any] = []
    for rel in sorted(set(stored)):
        try:
            path = resolve_under_workspace(project, rel)
            revision: Any = list(file_revision(path)) if path.is_file() else None
        except (OSError, ValueError):
            revision = "unresolvable"
        out.append([rel, revision])
    return out


def _decoder_id() -> tuple[object, ...] | None:
    """The FFmpeg build the planner decodes with, so a decoder change recomputes."""
    try:
        return ffmpeg_build_id()
    except (FFmpegPairResolutionError, OSError):
        return None


def align_input_key(project: EpisodeProject, defaults: EffectiveConfig) -> str | None:
    """Digest of everything ``plan_conversation_alignment`` and its apply read, or None.

    None means reuse is off for this run: ``align.realign`` asks for a fresh alignment, and an
    injected acoustic function is not part of the project.
    """
    cfg = defaults.get("align") or {}
    if cfg.get("realign") or any(defaults.get(k) is not None for k in _PLANNER_INJECTIONS):
        return None
    payload = {
        "algo": ALGO_VERSION,
        "align": cfg,
        "tracks": [
            t.model_dump(mode="json", exclude=set(_TRACK_FIELDS_NOT_READ)) for t in project.tracks
        ],
        "clips": [c.model_dump(mode="json") for c in project.clips],
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "duration": project.timeline.duration_sec,
        "ingest_alignment": {
            k: v.model_dump(mode="json")
            for k, v in sorted((project.meta.ingest_alignment or {}).items())
        },
        "transcripts": [
            [
                t.track_id,
                t.source_id,
                [[w.text, w.start, w.end, w.confidence, w.suppressed] for w in t.words],
            ]
            for t in project.transcripts
        ],
        "audio": _audio_revisions(project),
        "decoder": _decoder_id(),
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class StoredAlignRun:
    """What a reusable run reported: its planner skip reason (gate) and its summary."""

    skipped_reason: str | None
    summary: str


def reusable_run(project: EpisodeProject, key: str | None) -> StoredAlignRun | None:
    """The stored run when its result stands for a run on ``key`` now, else None."""
    if key is None:
        return None
    try:
        data = load_json_object(reuse_sidecar_path(project))
    except (ValueError, OSError):
        return None  # corrupt or unreadable sidecar: recompute
    if not data or data.get("algo") != ALGO_VERSION or data.get("moved") is not False:
        return None
    if data.get("key") != key:
        return None
    artifact = align_artifact_path(project)
    try:
        if not artifact.is_file() or sha256_file(artifact) != data.get("artifact_sha256"):
            return None
    except OSError:
        return None
    skipped = data.get("skipped_reason")
    summary = data.get("summary")
    if (skipped is not None and not isinstance(skipped, str)) or not isinstance(summary, str):
        return None
    return StoredAlignRun(skipped_reason=skipped, summary=summary)


def forget_run(project: EpisodeProject) -> None:
    """Drop the sidecar before a full run, so a failed one never leaves it vouching."""
    try:
        reuse_sidecar_path(project).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove the align reuse sidecar: %s", exc)


def record_run(
    project: EpisodeProject,
    *,
    key_before: str | None,
    key_after: str | None,
    skipped_reason: str | None,
    summary: str,
) -> None:
    """Write the sidecar after a full run; ``moved`` when the run changed its own inputs."""
    artifact = align_artifact_path(project)
    if key_before is None or key_after is None or not artifact.is_file():
        return
    try:
        write_json_atomic(
            reuse_sidecar_path(project),
            {
                "algo": ALGO_VERSION,
                "key": key_after,
                "moved": key_before != key_after,
                "artifact_sha256": sha256_file(artifact),
                "skipped_reason": skipped_reason,
                "summary": summary,
            },
        )
    except OSError as exc:
        log.warning("could not write the align reuse sidecar: %s", exc)
