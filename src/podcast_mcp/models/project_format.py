from __future__ import annotations

import collections.abc
import types
import typing
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from pydantic import BaseModel, SerializerFunctionWrapHandler, TypeAdapter

from podcast_mcp.models.agent_review_choice import keep_chosen_review
from podcast_mcp.models.inline_json import timeline_video_fields
from podcast_mcp.models.omitted_fields import omit_unset
from podcast_mcp.models.project_steps import (
    add_word_text_source,
    agent_suggestions_to_agent_reason,
    camera_crops_by_aspect,
    drop_comment_visibility,
    strip_legacy_bleed_fields,
    transcripts_to_objects,
)
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.models.editorial import AppliedEditRecord, EditDecision
    from podcast_mcp.models.timeline import TimelineSection, Track
    from podcast_mcp.models.transcript import TranscriptWord

SUPPORTED_PROJECT_VERSION = "2.45"

Step = Callable[[dict[str, Any]], None]


def _add_timeline_join_fade_limit(data: dict[str, Any]) -> None:
    """2.0 to 2.1: ``timeline.join_fade_max_ms`` is new and absent means the app default."""


def _add_transcript_asr_language(data: dict[str, Any]) -> None:
    """2.1 to 2.2: ``Transcript.asr_language`` is new and absent means no language was recorded."""


def _add_history_entry_authors(data: dict[str, Any]) -> None:
    """2.2 to 2.3: ``HistoryEntry.author`` and ``undone_by`` are new and absent means unknown."""


def _add_guest_post_receipts(data: dict[str, Any]) -> None:
    """2.3 to 2.4: old projects have no guest retry receipts; the model defaults to empty."""


def _add_bound_pad_pick(data: dict[str, Any]) -> None:
    """2.4 to 2.5: ``EditDecision.bound_pad`` is new and absent means the pad is not bound yet.

    A pending cut without it picks its room tone when it applies, as before, and is bound
    the next time the cuts are proposed or edited.
    """


def _add_pipeline_auto_edit_inverses(data: dict[str, Any]) -> None:
    """2.5 to 2.6: ``AppliedEditInverse`` adds typed inverses for pipeline auto-edits.

    Older files only carry ``unmute`` and ``reinsert_clips`` inverses (or none) and open as-is.
    """


def _add_split_rejoin_inverses(data: dict[str, Any]) -> None:
    """2.6 to 2.7: ``AppliedEditInverse`` adds ``RejoinSplit`` for clip splits.

    Older files carry no ``rejoin_split`` inverses and open as-is.
    """


def _add_pending_op_proposals(data: dict[str, Any]) -> None:
    """2.7 to 2.8: ``EditDecision`` adds reviewable chapter/ducking/envelope proposal fields.

    Older files only carry cut/mute/split decisions with string ``track_id`` and open as-is.
    """


def _add_room_tone_extract_intent(data: dict[str, Any]) -> None:
    """2.8 to 2.9: absent Track.room_tone_auto_extract_disabled means automatic extraction."""


def _add_transcript_word_segment_confidence(data: dict[str, Any]) -> None:
    """2.9 to 2.10: segment_avg_logprob/no_speech_prob/compression_ratio are optional on words."""


def _add_edit_triage_metadata(data: dict[str, Any]) -> None:
    """2.10 to 2.11: triage_rationale and triage_source are optional on edits and edit_log."""


def _add_chapter_anchor_audio(data: dict[str, Any]) -> None:
    del data


def _replace_legacy_bleed_with_precompression_debleed(data: dict[str, Any]) -> None:
    """2.12 to 2.13: drop legacy transcript-gate / off-speaker / retained-bleed fields (#5631)."""
    strip_legacy_bleed_fields(data)


def _add_seam_levels(data: dict[str, Any]) -> None:
    """2.31 to 2.32: ``ReinsertClips.levels`` is new; absent means the cut moved no volume points."""


def _add_seam_sessions(data: dict[str, Any]) -> None:
    """2.32 to 2.33: ``ReinsertClips.anchors`` can hold a ``session``, which a 2.32 build rejects."""


def _add_clip_timing_drift(data: dict[str, Any]) -> None:
    """2.14 to 2.15: ``ClipTiming.drift_ppm`` is new and absent means no clock drift (#5589)."""


def _add_clip_auto_reduction(data: dict[str, Any]) -> None:
    """2.15 to 2.16: ``Clip.auto_reduction`` is new and absent means True (#5910)."""


def _add_deliver_skip_and_version_edit_head(data: dict[str, Any]) -> None:
    """2.16 to 2.17: ``EditorialSection.deliver_skip`` and ``ReviewMixVersion.edit_head_id`` are optional (#5956)."""
    del data


def _add_comment_source_anchors(data: dict[str, Any]) -> None:
    """2.17 to 2.18: ``TimelineComment.source_anchors``, ``anchored_revision``, ``audio_removed`` (#3127)."""
    del data


def _add_comment_time_mentions(data: dict[str, Any]) -> None:
    """2.18 to 2.19: ``TimelineComment.time_mentions`` defaults to empty list and omits when empty (#3127)."""
    del data


def _add_project_storage(data: dict[str, Any]) -> None:
    """2.20 to 2.21: ``storage`` is new and absent means Local (#6124)."""
    del data


def _additive_only(data: dict[str, Any]) -> None:
    """A step whose new fields are optional and omitted when empty: nothing to move."""
    del data


# One entry per released format: the version it moves to, and the edit that moves a document
# there. Shared by `podcast episode upgrade` and the in-memory migration in `load_project`.
STEPS: dict[str, tuple[str, Step]] = {
    "2.0": ("2.1", _add_timeline_join_fade_limit),
    "2.1": ("2.2", _add_transcript_asr_language),
    "2.2": ("2.3", _add_history_entry_authors),
    "2.3": ("2.4", _add_guest_post_receipts),
    "2.4": ("2.5", _add_bound_pad_pick),
    "2.5": ("2.6", _add_pipeline_auto_edit_inverses),
    "2.6": ("2.7", _add_split_rejoin_inverses),
    "2.7": ("2.8", _add_pending_op_proposals),
    "2.8": ("2.9", _add_room_tone_extract_intent),
    "2.9": ("2.10", _add_transcript_word_segment_confidence),
    "2.10": ("2.11", _add_edit_triage_metadata),
    "2.11": ("2.12", _add_chapter_anchor_audio),
    "2.12": ("2.13", _replace_legacy_bleed_with_precompression_debleed),
    "2.13": ("2.14", _additive_only),
    "2.14": ("2.15", _add_clip_timing_drift),
    "2.15": ("2.16", _add_clip_auto_reduction),
    "2.16": ("2.17", _add_deliver_skip_and_version_edit_head),
    "2.17": ("2.18", _add_comment_source_anchors),
    "2.18": ("2.19", _add_comment_time_mentions),
    "2.19": ("2.20", _additive_only),
    "2.20": ("2.21", _add_project_storage),
    "2.21": ("2.22", _additive_only),
    "2.22": ("2.23", _additive_only),
    "2.23": ("2.24", agent_suggestions_to_agent_reason),
    "2.24": ("2.25", _additive_only),
    "2.25": ("2.26", add_word_text_source),
    "2.26": ("2.27", _additive_only),
    "2.27": ("2.28", _additive_only),
    "2.28": ("2.29", _additive_only),
    "2.29": ("2.30", transcripts_to_objects),
    # Snapshot files are compressed from here: a 2.30 build must refuse, or it sweeps words.
    "2.30": ("2.31", _additive_only),
    "2.31": ("2.32", _add_seam_levels),
    "2.32": ("2.33", _add_seam_sessions),
    "2.33": ("2.34", _additive_only),
    "2.34": ("2.35", camera_crops_by_aspect),
    "2.35": ("2.36", _additive_only),
    "2.36": ("2.37", _additive_only),
    "2.37": ("2.38", _additive_only),
    "2.38": ("2.39", _additive_only),
    "2.39": ("2.40", _additive_only),
    "2.40": ("2.41", _additive_only),
    "2.41": ("2.42", _additive_only),
    "2.42": ("2.43", drop_comment_visibility),
    "2.43": ("2.44", _additive_only),
    "2.44": ("2.45", _additive_only),
}


class ProjectVersionNewerError(CodedValueError):
    code = "project_version_newer"


class ProjectVersionUnsupportedError(CodedValueError):
    code = "project_version_unsupported"


_MAX_PART_DIGITS = 9
_MAX_SHOWN = 24


def _version_key(version: object) -> tuple[int, ...] | None:
    if not isinstance(version, str):
        return None
    parts = version.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    # A part past nine digits is newer than any real one; never run int() on untrusted length.
    return tuple(
        int(part) if len(part) <= _MAX_PART_DIGITS else 10**_MAX_PART_DIGITS for part in parts
    )


def version_label(version: object) -> str:
    """How a refusal names *version*: a short form, or "" when it should not be echoed."""
    if isinstance(version, bool) or version is None:
        return ""
    if isinstance(version, int | float):
        text = repr(version)
    elif _version_key(version) is None:
        return ""
    else:
        text = str(version)
    return text if len(text) <= _MAX_SHOWN else text[:_MAX_SHOWN] + "…"


def _run_steps(data: dict[str, Any], version: object, original: object) -> None:
    while version != SUPPORTED_PROJECT_VERSION:
        if not isinstance(version, str) or version not in STEPS:
            raise _unsupported_version(original)
        version, step = STEPS[version]
        step(data)
        data["version"] = version


def migrate_document(data: dict[str, Any], workspace: Path) -> str:
    """Move a known older *data* document to the supported version in place.

    Returns the version it had. A document already at the supported version is unchanged.
    A newer or unknown version raises a coded refusal that says what to do. *workspace* is the
    folder the document came from, whose journal can say what an older file left out.
    """
    original = data.get("version")
    keep_chosen_review(data, workspace)
    _run_steps(data, original, original)
    return str(original)


FROZEN_UNSTAMPED_SNAPSHOT_VERSION = "2.29"
"""A snapshot file with no ``version`` key was written at 2.29 or earlier."""


def migrate_snapshot(data: dict[str, Any]) -> None:
    """Move a history or saved snapshot dict to the supported version in place.

    An unstamped snapshot gets the frozen value fixes of every older step first, then
    is treated as 2.29. A stamped one runs the steps from its own version.
    """
    from podcast_mcp.models.project_steps import migrate_snapshot_dict

    original = data.get("version")
    if original is None:
        migrate_snapshot_dict(data)
        data["version"] = original = FROZEN_UNSTAMPED_SNAPSHOT_VERSION
    _run_steps(data, original, original)


def _unsupported_version(version: object) -> CodedValueError:
    found, current = _version_key(version), _version_key(SUPPORTED_PROJECT_VERSION)
    label = version_label(version)
    if found is not None and current is not None and found > current:
        return ProjectVersionNewerError(
            f"This episode was saved by a newer version of ShareCut Studio "
            f"(project format {label}). Update the app, then open it again."
        )
    if isinstance(version, int | float) and not isinstance(version, bool):
        shown = f" ({label}, a number rather than text)"
    elif label:
        shown = f" ({label})"
    else:
        shown = " (no version)" if version is None else ""
    return ProjectVersionUnsupportedError(
        f"This episode was saved in a project format{shown} that this version of ShareCut Studio "
        "can't open. Open it with the version that saved it, or restore a backup."
    )


def require_v2_document(data: dict[str, Any], workspace: Path) -> None:
    """Bring *data* to the supported version in memory; the file on disk is not touched."""
    migrate_document(data, workspace)
    if "meta" not in data or "timeline" not in data:
        raise ValueError("Invalid project file: missing required v2 sections (meta, timeline).")


_JSON_OBJECT_ADAPTER: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])
_JSON_ANY_ADAPTER: TypeAdapter[Any] = TypeAdapter(Any)
_LINEAR_FADE_CURVE: Any = None
_enum_str = str.__str__


def _linear_fade_curve() -> Any:
    global _LINEAR_FADE_CURVE
    if _LINEAR_FADE_CURVE is None:
        from podcast_mcp.models.timeline import FadeCurve

        _LINEAR_FADE_CURVE = FadeCurve.LINEAR
    return _LINEAR_FADE_CURVE


def _bleed_restore_json_dict(bleed_restore: Any) -> dict[str, Any]:
    return {
        "source_sha256": bleed_restore.source_sha256,
        "regions": [
            {"start_s": float(region.start_s), "end_s": float(region.end_s)}
            for region in bleed_restore.regions
        ],
    }


def _clip_timing_json_dict(timing: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": timing.kind,
        "steps": [
            {
                "at": float(step.at),
                "delta_sec": float(step.delta_sec),
                "quiet": (
                    None
                    if step.quiet is None
                    else {
                        "start_s": float(step.quiet.start_s),
                        "end_s": float(step.quiet.end_s),
                    }
                ),
            }
            for step in timing.steps
        ],
        "method": timing.method,
        "evidence": timing.evidence,
    }
    if timing.drift_ppm != 0:
        data["drift_ppm"] = float(timing.drift_ppm)
    return data


def _segment_ref_json_dict(segment_ref: Any) -> dict[str, Any]:
    return {
        "segment_id": segment_ref.segment_id,
        "version": segment_ref.version,
        "content_sha256": segment_ref.content_sha256,
    }


def _clip_float(value: Any) -> float:
    return value if type(value) is float else float(value)


def _mute_region_json_dict(m: Any) -> dict[str, Any]:
    fill = m.fill
    return {
        "start_s": _clip_float(m.start_s),
        "end_s": _clip_float(m.end_s),
        "fill": (
            None
            if fill is None
            else {
                "start_s": _clip_float(fill.start_s),
                "end_s": _clip_float(fill.end_s),
                "source_id": fill.source_id,
            }
        ),
        "fade_out_ms": m.fade_out_ms,
        "fade_in_ms": m.fade_in_ms,
        "gain_db": None if m.gain_db is None else _clip_float(m.gain_db),
    }


def clip_json_dict(clip: Any) -> dict[str, Any]:
    """Serialize ``clip`` to a JSON-mode dict matching ``Clip.model_dump(mode='json')``."""
    linear = _LINEAR_FADE_CURVE or _linear_fade_curve()
    enum_str = _enum_str
    ss, se, ts = clip.source_start, clip.source_end, clip.timeline_start
    fade_in_curve, fade_out_curve = clip.fade_in_curve, clip.fade_out_curve
    gain_db, mutes = clip.gain_db, clip.mute_regions
    bleed_restore, timing, segment_ref = clip.bleed_restore, clip.timing, clip.segment_ref
    if (
        fade_in_curve is linear
        and fade_out_curve is linear
        and gain_db == 0.0
        and not mutes
        and clip.auto_reduction
        and bleed_restore is None
        and timing is None
        and segment_ref is None
        and "bleed_restore" not in clip.__pydantic_fields_set__
    ):
        return {
            "id": clip.id,
            "track_id": clip.track_id,
            "source_start": ss if type(ss) is float else float(ss),
            "source_end": se if type(se) is float else float(se),
            "timeline_start": ts if type(ts) is float else float(ts),
            "source_id": clip.source_id,
            "fade_in_ms": clip.fade_in_ms,
            "fade_out_ms": clip.fade_out_ms,
            "join_in_mode": enum_str(clip.join_in_mode),
            "mute_regions": [],
        }
    data: dict[str, Any] = {
        "id": clip.id,
        "track_id": clip.track_id,
        "source_start": ss if type(ss) is float else float(ss),
        "source_end": se if type(se) is float else float(se),
        "timeline_start": ts if type(ts) is float else float(ts),
        "source_id": clip.source_id,
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
    }
    if fade_in_curve is not linear:
        data["fade_in_curve"] = enum_str(fade_in_curve)
    if fade_out_curve is not linear:
        data["fade_out_curve"] = enum_str(fade_out_curve)
    if gain_db != 0.0:
        data["gain_db"] = gain_db if type(gain_db) is float else float(gain_db)
    data["join_in_mode"] = enum_str(clip.join_in_mode)
    data["mute_regions"] = [_mute_region_json_dict(m) for m in mutes] if mutes else []
    if not clip.auto_reduction:
        data["auto_reduction"] = False
    if bleed_restore is not None:
        data["bleed_restore"] = _bleed_restore_json_dict(bleed_restore)
    elif "bleed_restore" in clip.__pydantic_fields_set__:
        data["bleed_restore"] = None
    if timing is not None:
        data["timing"] = _clip_timing_json_dict(timing)
    if segment_ref is not None:
        data["segment_ref"] = _segment_ref_json_dict(segment_ref)
    return data


_PLAIN_JSON_SCALARS = frozenset({str, int, float, bool, type(None)})


def _json_param_value(value: Any) -> Any:
    t = type(value)
    if t in _PLAIN_JSON_SCALARS:
        return value
    if t is dict:
        out: dict[str, Any] = {}
        scalars = _PLAIN_JSON_SCALARS
        for k, v in value.items():
            if type(k) is not str:
                return _JSON_ANY_ADAPTER.dump_python(value, mode="json")
            out[k] = v if type(v) in scalars else _json_param_value(v)
        return out
    if t is list or t is tuple:
        scalars = _PLAIN_JSON_SCALARS
        return [v if type(v) in scalars else _json_param_value(v) for v in value]
    return _JSON_ANY_ADAPTER.dump_python(value, mode="json")


def history_json_dict(history: Any) -> dict[str, Any]:
    """Serialize ``history`` to a JSON-mode dict matching ``ProjectHistory.model_dump(mode='json')``."""
    return {
        "cursor": history.cursor,
        "entries": [
            {
                "id": e.id,
                "label": e.label,
                "created_at": e.created_at,
                "snapshot_file": e.snapshot_file,
                "operation": e.operation,
                "params": None if e.params is None else _json_param_value(e.params),
                "author": e.author,
                "undone_by": e.undone_by,
            }
            for e in history.entries
        ],
        "snapshots": [
            {
                "id": s.id,
                "name": s.name,
                "created_at": s.created_at,
                "author": s.author,
                "entry_id": s.entry_id,
                "snapshot_file": s.snapshot_file,
                "deleted_at": s.deleted_at,
            }
            for s in history.snapshots
        ],
    }


def serialize_transcript_word(
    word: TranscriptWord, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(word)
    if word.segment_avg_logprob is None:
        data.pop("segment_avg_logprob", None)
    if word.segment_no_speech_prob is None:
        data.pop("segment_no_speech_prob", None)
    if word.segment_compression_ratio is None:
        data.pop("segment_compression_ratio", None)
    if word.text_source == "asr" and word.confidence != 1.0:
        data.pop("text_source", None)
    return data


def serialize_edit_triage(
    record: EditDecision | AppliedEditRecord, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(record)
    omit_unset(record, data)
    return data


def serialize_track_intent(track: Track, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
    data: dict[str, Any] = handler(track)
    if not track.room_tone_auto_extract_disabled:
        data.pop("room_tone_auto_extract_disabled", None)
    if track.debleed is None:
        data.pop("debleed", None)
    if not track.debleed_disabled:
        data.pop("debleed_disabled", None)
    return data


def serialize_timeline_join_fade(
    section: TimelineSection, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(section)
    if section.join_fade_max_ms is None:
        data.pop("join_fade_max_ms", None)
    return data


def timeline_json_dict(timeline: Any) -> dict[str, Any]:
    """Serialize ``timeline`` to a JSON-mode dict matching ``TimelineSection.model_dump(mode='json')``."""
    duration = timeline.duration_sec
    data: dict[str, Any] = {
        "duration_sec": None if duration is None else float(duration),
        "tracks": [track.model_dump(mode="json") for track in timeline.tracks],
        "clips": [clip_json_dict(clip) for clip in timeline.clips],
    }
    if timeline.join_fade_max_ms is not None:
        data["join_fade_max_ms"] = timeline.join_fade_max_ms
    data.update(timeline_video_fields(timeline))
    return data


@dataclass(slots=True)
class _CommitArtifacts:
    project_id: int
    timeline_obj: Any
    transcript_data_obj: Any
    timeline: dict[str, Any] | None = None
    packed_transcripts: Any = None


_COMMIT_ARTIFACTS: ContextVar[_CommitArtifacts | None] = ContextVar(
    "commit_artifacts", default=None
)


@contextmanager
def reuse_commit_artifacts(project: Any) -> Iterator[None]:
    """Reuse ``timeline_json_dict`` and ``pack_section`` from ``record(after)`` in ``commit``."""
    token = _COMMIT_ARTIFACTS.set(
        _CommitArtifacts(
            project_id=id(project),
            timeline_obj=project.timeline,
            transcript_data_obj=project.transcript_data,
        )
    )
    try:
        yield
    finally:
        _COMMIT_ARTIFACTS.reset(token)


@dataclass(frozen=True, slots=True)
class PackedProject:
    """A project as written: compact JSON bytes plus the blobs they refer to (publish those first)."""

    data: bytes
    objects: dict[str, bytes]


def pack_project(project: Any) -> PackedProject:
    """Serialize ``project`` to compact UTF-8 JSON in its stored form. Pure; writes nothing."""
    from podcast_mcp.project.transcript_objects import pack_section

    project.version = SUPPORTED_PROJECT_VERSION
    artifacts = _COMMIT_ARTIFACTS.get()
    if (
        artifacts is not None
        and artifacts.project_id == id(project)
        and artifacts.timeline_obj is project.timeline
        and artifacts.transcript_data_obj is project.transcript_data
        and artifacts.timeline is not None
        and artifacts.packed_transcripts is not None
    ):
        packed = artifacts.packed_transcripts
        timeline_dict = artifacts.timeline
        artifacts.timeline = None
        artifacts.packed_transcripts = None
    else:
        packed = pack_section(project.transcript_data)
        timeline_dict = timeline_json_dict(project.timeline)
    payload: dict[str, Any] = {}
    for name, field in type(project).model_fields.items():
        key = field.serialization_alias or name
        if name == "version":
            payload[key] = SUPPORTED_PROJECT_VERSION
        elif name == "meta":
            payload[key] = project.meta.model_copy(update={"workspace_dir": "."})
        elif name == "timeline":
            payload[key] = timeline_dict
        elif name == "transcript_data":
            payload[key] = packed.stored
        elif name == "history":
            payload[key] = history_json_dict(project.history)
        elif (name == "storage" and project.storage is None) or (
            name == "setup" and project.setup.is_empty()
        ):
            continue
        else:
            payload[key] = getattr(project, name)
    return PackedProject(_JSON_OBJECT_ADAPTER.dump_json(payload, by_alias=True), packed.objects)


def write_json_chunks_atomic(
    path: Path, chunks: Sequence[bytes], *, creation_mode: int = 0o666
) -> Path:
    """Atomically write pre-serialized UTF-8 JSON byte chunks to ``path``."""

    def _write(handle: IO[bytes]) -> None:
        for chunk in chunks:
            handle.write(chunk)

    return atomic_write(path, _write, creation_mode=creation_mode)


def snapshot_editable_state(project: Any) -> tuple[dict[str, Any], dict[str, bytes]]:
    """The undo/redo snapshot payload of ``project`` in JSON form, and the blobs it refers to.

    ``transcripts`` is the stored form (references, never inline words). Pure: nothing is
    written, so the caller publishes the blobs before the snapshot file that names them.
    """
    from podcast_mcp.project.transcript_objects import pack_section

    meta: dict[str, Any] = {"name": project.meta.name}
    if project.meta.ingest_alignment is not None:
        meta["ingest_alignment"] = {
            k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v
            for k, v in project.meta.ingest_alignment.items()
        }
    packed = pack_section(project.transcript_data)
    timeline_dict = timeline_json_dict(project.timeline)
    artifacts = _COMMIT_ARTIFACTS.get()
    if (
        artifacts is not None
        and artifacts.project_id == id(project)
        and artifacts.timeline_obj is project.timeline
        and artifacts.transcript_data_obj is project.transcript_data
    ):
        artifacts.timeline = timeline_dict
        artifacts.packed_transcripts = packed
    state: dict[str, Any] = {
        "version": SUPPORTED_PROJECT_VERSION,
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "timeline": timeline_dict,
        "editorial": project.editorial.model_dump(mode="json"),
        "transcripts": packed.stored,
        "mix": project.mix.model_dump(mode="json"),
        "social": project.social.model_dump(mode="json"),
        "feed": project.feed.model_dump(mode="json"),
        "review": project.review.model_dump(mode="json"),
        "render_last_completed_step": project.render.last_completed_step,
        "meta": meta,
        "setup": project.setup.model_dump(mode="json"),
    }
    return state, packed.objects


def apply_editable_snapshot(
    project: Any,
    snap: dict[str, Any],
    objects: Any,
    *,
    keep_review_versions: bool = False,
) -> None:
    """Restore every editable section from ``snap``.

    A history move passes ``keep_review_versions``. The project keeps its own review versions
    and active choice, and the snapshot's are not read. Comments follow the snapshot.
    """
    from podcast_mcp.models.editorial import (
        EditorialSection,
        MixSection,
        ReviewSection,
        SocialSection,
    )
    from podcast_mcp.models.feed import FeedSection
    from podcast_mcp.models.storage_carry import keep_remote_copies
    from podcast_mcp.models.timeline import TimelineSection
    from podcast_mcp.project.transcript_objects import hydrate_section

    transcripts = hydrate_section(
        snap["transcripts"] or {}, objects, existing=getattr(project, "transcript_data", None)
    )
    project.sources = keep_remote_copies(project.sources, snap.get("sources", []))
    project.timeline = TimelineSection.model_validate(snap["timeline"])
    project.editorial = EditorialSection.model_validate(snap["editorial"])
    project.transcript_data = transcripts
    project.mix = MixSection.model_validate(snap["mix"])
    project.social = SocialSection.model_validate(snap["social"])
    restored = FeedSection.model_validate(snap.get("feed") or {})
    # The guid and first export time are made once: going back in history never takes them away.
    kept = getattr(project, "feed", None)
    if kept is not None:
        restored.guid = kept.guid or restored.guid
        restored.first_exported_at = kept.first_exported_at or restored.first_exported_at
    project.feed = restored
    restored_review = snap.get("review") or {"comments": []}
    if keep_review_versions:
        restored_review = {
            "comments": restored_review.get("comments", []),
            "versions": project.review.versions,
            "active_version_id": project.review.active_version_id,
        }
    project.review = ReviewSection.model_validate(restored_review)
    project.render.last_completed_step = snap.get("render_last_completed_step")
    project.setup = type(project.setup).model_validate(snap.get("setup") or {})
    meta = snap.get("meta")
    if meta and "name" in meta:
        project.meta.name = meta["name"]
    if meta:
        from podcast_mcp.models.episode import SpeakerIngestAlignment

        aligned = meta.get("ingest_alignment")
        project.meta.ingest_alignment = (
            None
            if aligned is None
            else {k: SpeakerIngestAlignment.model_validate(v) for k, v in aligned.items()}
        )


def _step_into(ann: Any, part: str | int) -> tuple[Any, bool]:
    """Where ``part`` leads from the type ``ann``: the type there (``None`` when unknown) and
    whether the segment is safe to print (an index or a name the code declares)."""
    while True:
        origin = typing.get_origin(ann)
        args = typing.get_args(ann)
        if origin is typing.Annotated:
            ann = args[0]
            continue
        if origin in (typing.Union, types.UnionType):
            rest = [a for a in args if a is not type(None)]
            if len(rest) != 1:
                return None, isinstance(part, int)
            ann = rest[0]
            continue
        break
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        if isinstance(part, str):
            for name, field in ann.model_fields.items():
                va = field.validation_alias
                if part == name or part == field.alias or (isinstance(va, str) and part == va):
                    return field.annotation, True
        return None, False
    if origin in (list, set, frozenset, tuple, collections.abc.Sequence, collections.abc.Set):
        if not isinstance(part, int):
            return None, False
        if origin is tuple and args and args[-1] is not Ellipsis:
            return (args[part] if 0 <= part < len(args) else None), True
        return (args[0] if args else None), True
    if origin is dict or (isinstance(origin, type) and issubclass(origin, collections.abc.Mapping)):
        return (args[1] if len(args) == 2 else None), False
    return None, isinstance(part, int)


def safe_location(model: type[BaseModel], loc: tuple[int | str, ...]) -> str:
    """``loc`` of a validation error with every dict key, and every segment it cannot place, as ``*``.

    A key of the file (a speaker's name under ``meta.ingest_alignment``) must not reach an
    error text or a log: only list indexes and the field names or aliases the models declare
    are kept. Past a position this cannot resolve (a union, ``Any``), a segment that is not a
    number is ``*``.
    """
    ann: Any = model
    out: list[str] = []
    for part in loc:
        ann, keep = _step_into(ann, part) if ann is not None else (None, isinstance(part, int))
        out.append(str(part) if keep else "*")
    return ".".join(out)
