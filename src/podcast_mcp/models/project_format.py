from __future__ import annotations

import collections.abc
import types
import typing
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, SerializerFunctionWrapHandler, TypeAdapter

from podcast_mcp.models.inline_json import dump_indented, timeline_video_fields
from podcast_mcp.models.project_steps import agent_suggestions_to_agent_reason
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.models.episode import (
        AppliedEditRecord,
        EditDecision,
        TimelineSection,
        Track,
        TranscriptWord,
    )

SUPPORTED_PROJECT_VERSION = "2.25"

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


def strip_legacy_bleed_fields(data: dict[str, Any]) -> None:
    """Strip retired acoustic bleed fields from a project or history snapshot dict in place."""
    timeline = data.get("timeline")
    if isinstance(timeline, dict):
        for track in timeline.get("tracks", ()):
            if isinstance(track, dict):
                track.pop("transcript_gate", None)
                track.pop("transcript_gate_scope", None)
        for clip in timeline.get("clips", ()):
            if isinstance(clip, dict):
                clip.pop("off_speaker_mute_regions", None)
    editorial = data.get("editorial")
    if isinstance(editorial, dict):
        editorial.pop("retained_bleed_alignments", None)


def _replace_legacy_bleed_with_precompression_debleed(data: dict[str, Any]) -> None:
    """2.12 to 2.13: drop legacy transcript-gate / off-speaker / retained-bleed fields (#5631)."""
    strip_legacy_bleed_fields(data)


def _add_saved_snapshots(data: dict[str, Any]) -> None:
    del data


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
    "2.13": ("2.14", _add_saved_snapshots),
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


def migrate_document(data: dict[str, Any]) -> str:
    """Move a known older *data* document to the supported version in place.

    Returns the version it had. A document already at the supported version is unchanged.
    A newer or unknown version raises a coded refusal that says what to do.
    """
    original = data.get("version")
    version = original
    while version != SUPPORTED_PROJECT_VERSION:
        if not isinstance(version, str) or version not in STEPS:
            raise _unsupported_version(original)
        version, step = STEPS[version]
        step(data)
        data["version"] = version
    return str(original)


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


def require_v2_document(data: dict[str, Any]) -> None:
    """Bring *data* to the supported version in memory; the file on disk is not touched."""
    migrate_document(data)
    if "meta" not in data or "timeline" not in data:
        raise ValueError("Invalid project file: missing required v2 sections (meta, timeline).")


_JSON_OBJECT_ADAPTER: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])
_TRANSCRIPT_MEMO_KEY = "project_format.transcript_json"
_TRANSCRIPT_ADAPTER: TypeAdapter[Any] | None = None
_TRANSCRIPT_SCALAR_FIELDS: tuple[str, ...] | None = None
_INDENT_LEVEL_3 = b"      "


@dataclass(frozen=True, slots=True)
class _TranscriptJsonCache:
    meta_sig: tuple[Any, ...]
    json_dict: dict[str, Any] | None = None
    indented_bytes: bytes | None = None


@dataclass(frozen=True, slots=True)
class SnapshotTranscriptEntry:
    transcript: Any
    words_rev: int
    meta_sig: tuple[Any, ...]
    indented_bytes: bytes | None


@dataclass(frozen=True, slots=True)
class SnapshotTranscriptHint:
    transcripts_dict: dict[str, Any]
    per_track_list: list[Any]
    entries: tuple[SnapshotTranscriptEntry, ...]


def _transcript_adapter() -> TypeAdapter[Any]:
    global _TRANSCRIPT_ADAPTER
    if _TRANSCRIPT_ADAPTER is None:
        from podcast_mcp.models.episode import Transcript

        _TRANSCRIPT_ADAPTER = TypeAdapter(Transcript)
    return _TRANSCRIPT_ADAPTER


def _transcript_scalar_fields() -> tuple[str, ...]:
    global _TRANSCRIPT_SCALAR_FIELDS
    if _TRANSCRIPT_SCALAR_FIELDS is None:
        from podcast_mcp.models.episode import Transcript

        _TRANSCRIPT_SCALAR_FIELDS = tuple(
            name for name in Transcript.model_fields if name not in ("words", "archived_words")
        )
    return _TRANSCRIPT_SCALAR_FIELDS


def _transcript_meta_sig(transcript: Any) -> tuple[Any, ...]:
    scalars = tuple(
        (type(value := getattr(transcript, field)), value) for field in _transcript_scalar_fields()
    )
    archived = tuple((entry.ordinal, id(entry.word)) for entry in transcript.archived_words)
    return (scalars, archived)


def _dict_matches_transcript_meta_sig(data: Any, meta_sig: tuple[Any, ...]) -> bool:
    if not isinstance(data, dict):
        return False
    expected_scalars, expected_archived = meta_sig
    scalar_fields = _transcript_scalar_fields()
    for field, expected in zip(scalar_fields, expected_scalars, strict=True):
        if field not in data:
            return False
        value = data[field]
        if (type(value), value) != expected:
            return False
    archived = data.get("archived_words")
    if not isinstance(archived, list) or len(archived) != len(expected_archived):
        return False
    for item, (expected_ordinal, _) in zip(archived, expected_archived, strict=True):
        if not isinstance(item, dict) or item.get("ordinal") != expected_ordinal:
            return False
    return True


def _indent_json_bytes(raw: bytes, prefix: bytes) -> bytes:
    return prefix + raw.replace(b"\n", b"\n" + prefix)


def _cached_transcript_entry(
    transcript: Any,
) -> tuple[int, tuple[Any, ...], _TranscriptJsonCache | None]:
    from podcast_mcp.models.episode import TranscriptWords

    words = transcript.words
    if not isinstance(words, TranscriptWords):
        return -1, (), None
    rev = words_revision()
    sig = _transcript_meta_sig(transcript)
    hit = words._memo.get(_TRANSCRIPT_MEMO_KEY)
    if (
        hit is not None
        and hit[0] == rev
        and isinstance(hit[1], _TranscriptJsonCache)
        and hit[1].meta_sig == sig
    ):
        return rev, sig, hit[1]
    return rev, sig, None


def _store_transcript_cache(
    transcript: Any, rev: int, sig: tuple[Any, ...], entry: _TranscriptJsonCache
) -> None:
    from podcast_mcp.models.episode import TranscriptWords

    words = transcript.words
    if (
        isinstance(words, TranscriptWords)
        and words_revision() == rev
        and _transcript_meta_sig(transcript) == sig
    ):
        words._memo[_TRANSCRIPT_MEMO_KEY] = (rev, entry)


def _transcript_json_dict_and_entry(
    transcript: Any,
) -> tuple[dict[str, Any], SnapshotTranscriptEntry | None]:
    rev, sig, cached = _cached_transcript_entry(transcript)
    if rev >= 0 and cached is not None and cached.json_dict is not None:
        return (
            dict(cached.json_dict),
            SnapshotTranscriptEntry(transcript, rev, sig, cached.indented_bytes),
        )
    dumped = transcript.model_dump(mode="json", by_alias=True)
    if rev < 0:
        return dumped, None
    indented = cached.indented_bytes if cached is not None else None
    _store_transcript_cache(
        transcript,
        rev,
        sig,
        _TranscriptJsonCache(meta_sig=sig, json_dict=dumped, indented_bytes=indented),
    )
    return dict(dumped), SnapshotTranscriptEntry(transcript, rev, sig, indented)


def transcript_indented_json_bytes(transcript: Any) -> bytes:
    """UTF-8 JSON bytes of ``transcript`` indented at depth 3 (6 spaces), memoized on words."""
    rev, sig, cached = _cached_transcript_entry(transcript)
    if rev >= 0 and cached is not None and cached.indented_bytes is not None:
        return cached.indented_bytes
    indented = _indent_json_bytes(
        _transcript_adapter().dump_json(transcript, indent=2, by_alias=True),
        _INDENT_LEVEL_3,
    )
    if rev >= 0:
        json_dict = cached.json_dict if cached is not None else None
        _store_transcript_cache(
            transcript,
            rev,
            sig,
            _TranscriptJsonCache(meta_sig=sig, json_dict=json_dict, indented_bytes=indented),
        )
    return indented


def clip_json_dict(clip: Any) -> dict[str, Any]:
    """Serialize ``clip`` to a JSON-mode dict matching ``Clip.model_dump(mode='json')``."""
    from podcast_mcp.models.episode import FadeCurve

    linear = FadeCurve.LINEAR
    mutes = clip.mute_regions
    data: dict[str, Any] = {
        "id": clip.id,
        "track_id": clip.track_id,
        "source_start": float(clip.source_start),
        "source_end": float(clip.source_end),
        "timeline_start": float(clip.timeline_start),
        "source_id": clip.source_id,
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
    }
    if clip.fade_in_curve is not linear:
        data["fade_in_curve"] = str(clip.fade_in_curve)
    if clip.fade_out_curve is not linear:
        data["fade_out_curve"] = str(clip.fade_out_curve)
    if clip.gain_db != 0.0:
        data["gain_db"] = float(clip.gain_db)
    data["join_in_mode"] = str(clip.join_in_mode)
    data["mute_regions"] = [m.model_dump(mode="json") for m in mutes] if mutes else []
    if not clip.auto_reduction:
        data["auto_reduction"] = False
    fields_set = clip.__pydantic_fields_set__
    bleed_restore = clip.bleed_restore
    if bleed_restore is not None or "bleed_restore" in fields_set:
        data["bleed_restore"] = (
            None if bleed_restore is None else bleed_restore.model_dump(mode="json")
        )
    timing = clip.timing
    if timing is not None:
        data["timing"] = timing.model_dump(mode="json")
    segment_ref = clip.segment_ref
    if segment_ref is not None:
        data["segment_ref"] = segment_ref.model_dump(mode="json")
    return data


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
    return data


def serialize_edit_triage(
    record: EditDecision | AppliedEditRecord, handler: SerializerFunctionWrapHandler
) -> dict[str, Any]:
    data: dict[str, Any] = handler(record)
    for name in [
        "triage_rationale",
        "triage_source",
        "command_proposal",
        "queued_under",
        "applied_by",
    ]:
        if getattr(record, name, False) is None:
            data.pop(name, None)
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


def _splice_per_track_chunks(
    payload: dict[str, Any],
    transcripts_section: dict[str, Any],
    per_track_bytes: Sequence[bytes],
) -> tuple[bytes, ...]:
    if not per_track_bytes:
        return (dump_indented(payload, by_alias=True),)
    spliced_payload = dict(payload)
    while True:
        token = f"__sc_pt_{uuid.uuid4().hex}__"
        needle = f'"{token}"'.encode("ascii")
        spliced_payload["transcripts"] = {
            "per_track": token,
            "combined": transcripts_section["combined"],
        }
        raw = dump_indented(spliced_payload, by_alias=True)
        idx = raw.find(needle)
        if idx != -1 and raw.find(needle, idx + len(needle)) == -1:
            break
    chunks: list[bytes] = [raw[:idx], b"[\n"]
    for index, item_bytes in enumerate(per_track_bytes):
        if index:
            chunks.append(b",\n")
        chunks.append(item_bytes)
    chunks.append(b"\n    ]")
    chunks.append(raw[idx + len(needle) :])
    return tuple(chunks)


def portable_project_json_chunks(project: Any) -> tuple[bytes, ...]:
    """Serialize ``project`` to portable UTF-8 JSON byte chunks matching ``model_dump_json(indent=2, by_alias=True)``."""
    project.version = SUPPORTED_PROJECT_VERSION
    per_track = project.transcript_data.per_track
    per_track_bytes = [transcript_indented_json_bytes(tr) for tr in per_track]
    transcripts_placeholder: dict[str, Any] = {
        "per_track": [],
        "combined": project.transcript_data.combined,
    }
    payload: dict[str, Any] = {}
    for name, field in type(project).model_fields.items():
        key = field.serialization_alias or name
        if name == "version":
            payload[key] = SUPPORTED_PROJECT_VERSION
        elif name == "meta":
            payload[key] = project.meta.model_copy(update={"workspace_dir": "."})
        elif name == "timeline":
            payload[key] = timeline_json_dict(project.timeline)
        elif name == "transcript_data":
            payload[key] = transcripts_placeholder
        elif name == "storage" and project.storage is None:
            continue
        else:
            payload[key] = getattr(project, name)
    return _splice_per_track_chunks(payload, transcripts_placeholder, per_track_bytes)


def serialize_normalized_snapshot_chunks(
    snapshot_dict: dict[str, Any],
    hint: SnapshotTranscriptHint | None = None,
) -> tuple[bytes, ...]:
    """Serialize a JSON-normalized snapshot dict to indented UTF-8 byte chunks."""
    if hint is not None:
        transcripts_section = snapshot_dict.get("transcripts")
        if (
            transcripts_section is hint.transcripts_dict
            and isinstance(transcripts_section, dict)
            and list(transcripts_section.keys()) == ["per_track", "combined"]
        ):
            per_track = transcripts_section["per_track"]
            if (
                per_track is hint.per_track_list
                and len(per_track) == len(hint.entries)
                and hint.entries
            ):
                resolved: list[bytes] = []
                for tr_dict, entry in zip(per_track, hint.entries, strict=True):
                    if not _dict_matches_transcript_meta_sig(tr_dict, entry.meta_sig):
                        resolved = []
                        break
                    if entry.indented_bytes is not None:
                        resolved.append(entry.indented_bytes)
                    elif (
                        words_revision() == entry.words_rev
                        and _transcript_meta_sig(entry.transcript) == entry.meta_sig
                    ):
                        resolved.append(transcript_indented_json_bytes(entry.transcript))
                    else:
                        resolved = []
                        break
                if resolved:
                    return _splice_per_track_chunks(snapshot_dict, transcripts_section, resolved)
    return (dump_indented(snapshot_dict, by_alias=False),)


def write_json_chunks_atomic(
    path: Path, chunks: Sequence[bytes], *, creation_mode: int = 0o666
) -> Path:
    """Atomically write pre-serialized UTF-8 JSON byte chunks to ``path``."""

    def _write(handle: IO[bytes]) -> None:
        for chunk in chunks:
            handle.write(chunk)

    return atomic_write(path, _write, creation_mode=creation_mode)


def snapshot_editable_state_with_hint(
    project: Any,
) -> tuple[dict[str, Any], SnapshotTranscriptHint | None]:
    """Extract JSON-mode editable snapshot payload plus memoized transcript byte hints."""
    meta: dict[str, Any] = {"name": project.meta.name}
    if project.meta.ingest_alignment is not None:
        meta["ingest_alignment"] = {
            k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v
            for k, v in project.meta.ingest_alignment.items()
        }
    per_track_dicts: list[dict[str, Any]] = []
    entries: list[SnapshotTranscriptEntry] = []
    all_tracked = True
    for transcript in project.transcript_data.per_track:
        tr_dict, entry = _transcript_json_dict_and_entry(transcript)
        per_track_dicts.append(tr_dict)
        if entry is None:
            all_tracked = False
        else:
            entries.append(entry)
    combined = project.transcript_data.combined
    transcripts_dict: dict[str, Any] = {
        "per_track": per_track_dicts,
        "combined": None if combined is None else combined.model_dump(mode="json"),
    }
    state: dict[str, Any] = {
        "sources": [s.model_dump(mode="json") for s in project.sources],
        "timeline": timeline_json_dict(project.timeline),
        "editorial": project.editorial.model_dump(mode="json"),
        "transcripts": transcripts_dict,
        "mix": project.mix.model_dump(mode="json"),
        "social": project.social.model_dump(mode="json"),
        "feed": project.feed.model_dump(mode="json"),
        "review": project.review.model_dump(mode="json"),
        "render_last_completed_step": project.render.last_completed_step,
        "meta": meta,
    }
    hint = (
        SnapshotTranscriptHint(transcripts_dict, per_track_dicts, tuple(entries))
        if all_tracked and entries
        else None
    )
    return state, hint


def snapshot_editable_state(
    project: Any, *, mode: Literal["python", "json"] = "python"
) -> dict[str, Any]:
    """Extract undo/redo snapshot payload from EpisodeProject."""
    if mode == "json":
        state, _ = snapshot_editable_state_with_hint(project)
        return state
    meta: dict[str, Any] = {"name": project.meta.name}
    if project.meta.ingest_alignment is not None:
        meta["ingest_alignment"] = {
            k: v.model_dump(mode=mode) if hasattr(v, "model_dump") else v
            for k, v in project.meta.ingest_alignment.items()
        }
    return {
        "sources": [s.model_dump(mode=mode) for s in project.sources],
        "timeline": project.timeline.model_dump(mode=mode),
        "editorial": project.editorial.model_dump(mode=mode),
        "transcripts": project.transcript_data.model_dump(mode=mode),
        "mix": project.mix.model_dump(mode=mode),
        "social": project.social.model_dump(mode=mode),
        "feed": project.feed.model_dump(mode="json"),
        "review": project.review.model_dump(mode=mode),
        "render_last_completed_step": project.render.last_completed_step,
        "meta": meta,
    }


def apply_editable_snapshot(
    project: Any, snap: dict[str, Any], *, keep_review_versions: bool = False
) -> None:
    """Restore every editable section from ``snap``.

    A history move passes ``keep_review_versions``. The project keeps its own review versions
    and active choice, and the snapshot's are not read. Comments follow the snapshot.
    """
    from podcast_mcp.models.episode import (
        EditorialSection,
        MixSection,
        ReviewSection,
        SocialSection,
        SourceRecording,
        TimelineSection,
        TranscriptsSection,
    )
    from podcast_mcp.models.feed import FeedSection

    project.sources = [SourceRecording.model_validate(s) for s in snap.get("sources", [])]
    project.timeline = TimelineSection.model_validate(snap["timeline"])
    project.editorial = EditorialSection.model_validate(snap["editorial"])
    project.transcript_data = TranscriptsSection.model_validate(snap["transcripts"])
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
    meta = snap.get("meta")
    if meta and "name" in meta:
        project.meta.name = meta["name"]
    if meta and "ingest_alignment" in meta:
        from podcast_mcp.models.episode import SpeakerIngestAlignment

        project.meta.ingest_alignment = {
            k: SpeakerIngestAlignment.model_validate(v) for k, v in meta["ingest_alignment"].items()
        }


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
