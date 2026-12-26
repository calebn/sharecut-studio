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

The clipped-onset pass that ends every run (``clipped_onsets``) has its own sidecar,
``artifacts/alignment/onsets.json``: the clipped leads its audio judgment found, under
``onset_input_key`` (the lanes' timeline audio and the tolerance). It is separate from
``reuse.json`` because the judgment stands whenever the audio is unchanged, including after
a full align run that moved nothing or after a word or comment edit.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.edits.align_settle import cut_lanes
from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

# Bump whenever the planner, apply or artifact writer changes what they produce from the
# same inputs, so a sidecar an older build wrote never skips a run of the new one.
ALGO_VERSION = 23
REUSE_SUMMARY = "reused alignment (inputs unchanged)"

# Track fields later pipeline steps or the mixer write and the planner never reads.
_TRACK_FIELDS_NOT_READ = frozenset(
    {
        "gain_db",
        "balance_basis",
        "fader_db",
        "room_tone",
        "room_tone_origin",
        "room_tone_auto_extract_disabled",
        "gate_fill",
        "proxy",
    }
)
# Test and pipeline injections in ``defaults`` that change what the planner measures.
_PLANNER_INJECTIONS = ("_align_acoustic_fn", "_align_acoustic_confirm_fn")


def reuse_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/alignment/reuse.json``, next to the align artifact it vouches for."""
    return align_artifact_path(project).parent / "reuse.json"


def _audio_revisions(project: EpisodeProject) -> list[Any] | None:
    """Full stamp of every media file a dialogue clip or lane can read (None when missing).

    The stamp keeps ``ctime_ns``: a same-size rewrite that restores the mtime (``touch -r``,
    a coarse-mtime drive) still moves it. Returns None when any file cannot be resolved under
    the workspace: a clip-less lane decodes it anyway, through a path this cannot vouch for,
    so no key is made for it (nothing is read or stored).
    """
    stored = [t.media.path for t in project.tracks if t.media is not None]
    stored += [s.path for s in project.sources]
    out: list[Any] = []
    for rel in sorted(set(stored)):
        try:
            path = resolve_under_workspace(project, rel)
            revision: Any = list(file_stamp(path)) if path.is_file() else None
        except (OSError, ValueError):
            return None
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

    None means reuse is off for this run: ``align.realign`` asks for a fresh alignment, an
    injected acoustic function is not part of the project, and media that cannot be resolved
    under the workspace cannot be vouched for.
    """
    cfg = defaults.get("align") or {}
    if cfg.get("realign") or any(defaults.get(k) is not None for k in _PLANNER_INJECTIONS):
        return None
    audio = _timeline_audio_inputs(project)
    if audio is None:
        return None
    payload = {
        "algo": ALGO_VERSION,
        "align": {k: v for k, v in cfg.items() if k != "accept"},
        **audio,
        "cut_lanes": sorted(cut_lanes(project)),
        "accepted_takes": sorted(project.editorial.accepted_take_sources()),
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
    }
    return _digest(payload)


def _timeline_audio_inputs(project: EpisodeProject) -> dict[str, Any] | None:
    """What decides each lane's audio on the timeline: placements, media files, decoder.

    None when a media file cannot be resolved under the workspace (see ``_audio_revisions``).
    """
    audio = _audio_revisions(project)
    if audio is None:
        return None
    return {
        "tracks": [
            t.model_dump(mode="json", exclude=set(_TRACK_FIELDS_NOT_READ)) for t in project.tracks
        ],
        "clips": [c.model_dump(mode="json") for c in project.clips],
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "duration": project.timeline.duration_sec,
        "audio": audio,
        "decoder": _decoder_id(),
    }


def _digest(payload: dict[str, Any]) -> str:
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


# Bump whenever the clipped-onset judgment (``clipped_onsets.copy_leads`` or what it reads)
# changes what it finds from the same audio, so stored leads an older build wrote never stand.
ONSET_ALGO_VERSION = 2


def onset_sidecar_path(project: EpisodeProject) -> Path:
    """``artifacts/alignment/onsets.json``: the clipped-onset pass's audio judgment."""
    return align_artifact_path(project).parent / "onsets.json"


def onset_input_key(project: EpisodeProject, lanes: list[str], tolerance_sec: float) -> str | None:
    """Digest of everything the clipped-onset pass reads from audio to find its leads, or None.

    None means the audio cannot be vouched for (media outside the workspace): the pass
    decodes and neither reads nor stores leads.

    The lanes' audio where they now sit (clips, tracks, sources, timeline duration, media
    file revisions, decoder), which lanes are read and in what order, and the tolerance.
    Words and comments are not in it: the pass applies its leads to them on every run.
    """
    audio = _timeline_audio_inputs(project)
    if audio is None:
        return None
    return _digest(
        {"algo": ONSET_ALGO_VERSION, "lanes": lanes, "tolerance": tolerance_sec, **audio}
    )


def stored_onset_leads(project: EpisodeProject, key: str) -> list[dict[str, Any]] | None:
    """The leads a pass on ``key`` found, or None when none are stored for it."""
    try:
        data = load_json_object(onset_sidecar_path(project))
    except (ValueError, OSError):
        return None  # corrupt or unreadable: recompute
    if not data or data.get("algo") != ONSET_ALGO_VERSION or data.get("key") != key:
        return None
    leads = data.get("leads")
    if not isinstance(leads, list) or not all(isinstance(row, dict) for row in leads):
        return None
    return leads


def record_onset_leads(project: EpisodeProject, key: str, leads: list[dict[str, Any]]) -> None:
    """Store the leads a pass found on ``key``; best-effort, never fails the step.

    Nothing is stored when the decoder is unknown: the key then names no FFmpeg build, so it
    could not tell a later build from this one.
    """
    if _decoder_id() is None:
        return
    try:
        write_json_atomic(
            onset_sidecar_path(project),
            {"algo": ONSET_ALGO_VERSION, "key": key, "leads": leads},
        )
    except OSError as exc:
        log.warning("could not write the clipped-onset sidecar: %s", exc)
