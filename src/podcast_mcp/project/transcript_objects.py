"""The one boundary between a project's transcripts in memory and on disk (#6495).

In memory a transcript holds ``list[TranscriptWord]``. On disk the project file (and, from
format 2.30, every history snapshot) holds a reference instead:

    "transcripts": {
      "per_track": [{"track_id": "host", ..., "words_ref": {"sha256": "9f..", "count": 3500},
                     "archived": [[120, 120, 7]]}],
      "combined": {"sha256": "c1..", "count": 675}}

The words live in ``objects/<sha256>`` (``project/object_store.py``), packed by
``models/stored_transcripts.py``. This module owns the three crossings and nothing else
reads or writes the stored form:

* ``pack_section`` turns a ``TranscriptsSection`` into the JSON-native stored dict plus the
  blobs a writer must publish *before* the file that refers to them.
* ``hydrate_section`` turns a stored dict back into a ``TranscriptsSection``, reading blobs
  from any ``ObjectReader``. It is the only decoder.
* ``pack_raw_document`` is the format step 2.29 to 2.30: it packs the inline words of an
  old project or snapshot dict. The blobs wait in memory under ``MIGRATED_OBJECTS_KEY`` (a
  transient key no writer ever emits) so the loader never sees inline words.

None of this is a pydantic serializer: ``Transcript.model_dump`` stays inline, so merge,
fingerprints, MCP output and the web wire do not change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, NonNegativeInt, StrictInt, TypeAdapter, ValidationError

from podcast_mcp.models.packed_words_base import (
    PackedWordBase,
    contiguous_slots,
    slots_match_by_identity,
)
from podcast_mcp.models.stored_transcripts import (
    COMBINED,
    ArchivedRun,
    ObjectRef,
    PackedCombined,
    PackedWords,
    StoredWordsError,
    accepted_rows,
    check_archive,
    pack_combined,
    pack_combined_rows,
    pack_rows,
    pack_transcript,
    remember_packed,
    remember_packed_combined,
    unpack_combined,
    unpack_words,
)
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterances,
    Transcript,
    TranscriptsSection,
    TranscriptWord,
    TranscriptWords,
)
from podcast_mcp.models.words_revision import word_attr_revision
from podcast_mcp.project.object_store import (
    LayeredObjects,
    MemoryObjects,
    ObjectReader,
    ObjectStore,
    ObjectUnavailableError,
)

MIGRATED_OBJECTS_KEY = "__migrated_objects__"
_WORD_KEYS = ("words", "archived_words")
SCALAR_FIELDS = tuple(name for name in Transcript.model_fields if name not in _WORD_KEYS)
ArchivedRunJson = tuple[StrictInt, StrictInt, StrictInt]
_ORDINAL = TypeAdapter(NonNegativeInt)


class StoredTranscript(BaseModel):
    """One transcript as stored: its scalar fields, a reference to its words, its cut ranges."""

    track_id: str
    language: str = "en"
    asr_language: str | None = None
    source_id: str | None = None
    vocabulary_revision: str | None = None
    audio_sha256: str | None = None
    audio_size: int | None = None
    audio_mtime_ns: int | None = None
    silence_filter_fingerprint: str | None = None
    word_aligner: str | None = None
    alignment_score_method: str | None = None
    user_edited: bool = False
    words_ref: ObjectRef
    archived: list[ArchivedRunJson] = Field(default_factory=list)


class StoredTranscripts(BaseModel):
    """``EpisodeProject.transcripts`` as stored. ``combined`` null means never initialized."""

    per_track: list[StoredTranscript] = Field(default_factory=list)
    combined: ObjectRef | None = None


def _check_shapes() -> None:
    stored = tuple(
        name for name in StoredTranscript.model_fields if name not in ("words_ref", "archived")
    )
    if stored != SCALAR_FIELDS:
        raise RuntimeError(
            "StoredTranscript must list every scalar Transcript field in order "
            f"(model {SCALAR_FIELDS}, stored {stored})"
        )


_check_shapes()


@dataclass(frozen=True, slots=True)
class PackedSection:
    stored: dict[str, Any]
    objects: dict[str, bytes]


def _ref_json(ref: ObjectRef) -> dict[str, Any]:
    return {"sha256": ref.sha256, "count": ref.count}


def referenced_objects(document: Mapping[str, Any]) -> set[str]:
    """The blobs a parsed project document names; a pre-2.30 document (inline words) names none."""
    section = document.get("transcripts")
    if not isinstance(section, dict):
        return set()
    refs = [row.get("words_ref") for row in section.get("per_track") or ()]
    refs.append(section.get("combined"))
    return {ref["sha256"] for ref in refs if isinstance(ref, dict) and "sha256" in ref}


def pack_section(section: TranscriptsSection) -> PackedSection:
    """The stored dict of ``section`` and the blobs it refers to. Pure; reads and writes no file."""
    objects: dict[str, bytes] = {}
    per_track: list[dict[str, Any]] = []
    for transcript in section.per_track:
        packed = pack_transcript(transcript)
        objects[packed.ref.sha256] = packed.data
        row: dict[str, Any] = {name: getattr(transcript, name) for name in SCALAR_FIELDS}
        row["words_ref"] = _ref_json(packed.ref)
        row["archived"] = [list(run) for run in packed.archived]
        per_track.append(row)
    combined: dict[str, Any] | None = None
    if section.combined is not None:
        packed_combined = pack_combined(section.combined)
        objects[packed_combined.ref.sha256] = packed_combined.data
        combined = _ref_json(packed_combined.ref)
    return PackedSection({"per_track": per_track, "combined": combined}, objects)


_SAFE_NAMES = frozenset(
    {*StoredTranscripts.model_fields, *StoredTranscript.model_fields, *ObjectRef.model_fields}
)


def _damaged_location(error: ValidationError) -> StoredWordsError:
    # Not chained and never echoing input: a transcript's own text must not reach an error.
    loc = ".".join(
        str(part) if isinstance(part, int) or part in _SAFE_NAMES else "*"
        for part in error.errors()[0]["loc"]
    )
    return StoredWordsError(
        "The project file is damaged and could not be read "
        f"(unexpected contents at transcripts.{loc}). "
        "Restore it from a backup, or open a copy of the project."
    )


def _read(objects: ObjectReader, ref: ObjectRef, what: str) -> bytes:
    try:
        return objects.get(ref.sha256)
    except ObjectUnavailableError as exc:
        raise ObjectUnavailableError(
            f"The project's stored data is damaged or incomplete ({what}: {exc.args[0]}) "
            "Restore the project folder from a backup, or open a copy of it."
        ) from None


def _index_existing_transcripts(
    existing: TranscriptsSection | None,
) -> dict[tuple[str, int], list[tuple[Transcript, PackedWords]]]:
    if existing is None:
        return {}
    indexed: dict[tuple[str, int], list[tuple[Transcript, PackedWords]]] = {}
    for transcript in existing.per_track:
        packed = pack_transcript(transcript)
        key = (packed.ref.sha256, packed.ref.count)
        indexed.setdefault(key, []).append((transcript, packed))
    return indexed


def _recover_slots(prev: Transcript, count: int) -> tuple[TranscriptWord, ...] | None:
    base = prev._packed_base
    if (
        isinstance(base, PackedWordBase)
        and base.word_attr_rev == word_attr_revision()
        and slots_match_by_identity(base.slots, prev.words, prev.archived_words)
    ):
        slots: tuple[TranscriptWord, ...] | None = base.slots
    else:
        slots = contiguous_slots(prev.words, prev.archived_words)
    if slots is None or len(slots) != count:
        return None
    return slots


def _reuse_transcript(
    row: StoredTranscript,
    data: bytes,
    existing_index: Mapping[tuple[str, int], list[tuple[Transcript, PackedWords]]],
) -> Transcript | None:
    if not existing_index:
        return None
    candidates = existing_index.get((row.words_ref.sha256, row.words_ref.count))
    if not candidates:
        return None
    runs = tuple(ArchivedRun(*run) for run in row.archived)
    scalars = {name: getattr(row, name) for name in SCALAR_FIELDS}
    for idx, (_, cand_packed) in enumerate(candidates):
        if cand_packed.archived == runs and cand_packed.data == data:
            prev, prev_packed = candidates.pop(idx)
            words = (
                prev.words.copy_preserving_memo()
                if isinstance(prev.words, TranscriptWords)
                else TranscriptWords(prev.words)
            )
            transcript = prev.model_copy(
                update={
                    **scalars,
                    "words": words,
                    "archived_words": list(prev.archived_words),
                }
            )
            remember_packed(transcript, prev_packed)
            return transcript
    for idx, (prev, cand_packed) in enumerate(candidates):
        if cand_packed.data != data:
            continue
        if not all(run.slot == run.ordinal for run in cand_packed.archived):
            continue
        cut = check_archive(runs, row.words_ref.count)
        slots = _recover_slots(prev, row.words_ref.count)
        if slots is None:
            continue
        candidates.pop(idx)
        active = [w for w, is_cut in zip(slots, cut, strict=True) if not is_cut]
        cut_words = [
            ArchivedTranscriptWord.model_construct(
                ordinal=run.ordinal + offset,
                word=slots[run.slot + offset],
            )
            for run in runs
            for offset in range(run.length)
        ]
        transcript = prev.model_copy(
            update={
                **scalars,
                "words": TranscriptWords(active),
                "archived_words": cut_words,
            }
        )
        remember_packed(transcript, PackedWords(data, row.words_ref, runs))
        return transcript
    return None


def _reuse_combined(
    ref: ObjectRef,
    data: bytes,
    existing: TranscriptsSection | None,
) -> CombinedTranscript | None:
    if existing is None or existing.combined is None:
        return None
    prev = existing.combined
    prev_packed = pack_combined(prev)
    if prev_packed.ref != ref or prev_packed.data != data:
        return None
    utterances = (
        prev.utterances.copy_preserving_memo()
        if isinstance(prev.utterances, CombinedUtterances)
        else CombinedUtterances(prev.utterances)
    )
    combined = prev.model_copy(update={"utterances": utterances})
    remember_packed_combined(combined, prev_packed)
    return combined


def hydrate_section(
    stored: Any,
    objects: ObjectReader,
    *,
    existing: TranscriptsSection | None = None,
) -> TranscriptsSection:
    """The ``TranscriptsSection`` a stored dict names, decoded from ``objects``.

    A missing, damaged or hostile blob is a coded ``project_unreadable`` refusal that names
    the transcript's position; it is never an empty transcript. When ``existing`` is passed,
    unchanged blobs reuse its hydrated word/utterance models (transferring ownership to the
    returned section, as ``apply_editable_snapshot`` does when replacing ``project.transcript_data``).
    """
    try:
        model = StoredTranscripts.model_validate(stored)
    except ValidationError as exc:
        raise _damaged_location(exc) from None
    existing_index = _index_existing_transcripts(existing)
    per_track: list[Transcript] = []
    for position, row in enumerate(model.per_track, start=1):
        data = _read(objects, row.words_ref, f"the words of transcript {position}")
        reused = _reuse_transcript(row, data, existing_index)
        if reused is not None:
            per_track.append(reused)
            continue
        words, cut_words = unpack_words(data, row.archived, count=row.words_ref.count)
        scalars = {name: getattr(row, name) for name in SCALAR_FIELDS}
        transcript = Transcript(**scalars, words=words, archived_words=cut_words)
        runs = tuple(ArchivedRun(*run) for run in row.archived)
        remember_packed(transcript, PackedWords(data, row.words_ref, runs))
        per_track.append(transcript)
    combined = None
    if model.combined is not None:
        data = _read(objects, model.combined, "the combined transcript")
        combined = _reuse_combined(model.combined, data, existing)
        if combined is None:
            combined = unpack_combined(data, count=model.combined.count)
            remember_packed_combined(combined, PackedCombined(data, model.combined))
    return TranscriptsSection(per_track=per_track, combined=combined)


def _raw_rows(value: Any, what: str) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise StoredWordsError(f"A stored transcript is damaged ({what} is not a list of objects).")
    return value


def _raw_archived(value: Any) -> list[tuple[int, Mapping[str, Any]]]:
    pairs: list[tuple[int, Mapping[str, Any]]] = []
    for entry in _raw_rows(value, "its archived words"):
        word = entry.get("word")
        try:
            ordinal = _ORDINAL.validate_python(entry.get("ordinal"))
        except ValidationError:
            ordinal = None
        if ordinal is None or not isinstance(word, dict):
            raise StoredWordsError("A stored transcript is damaged (an archived word is invalid).")
        pairs.append((ordinal, word))
    return pairs


def _pack_raw_words(raw: Mapping[str, Any]) -> PackedWords:
    """The packed words of one raw transcript, reading a value as the models do when it is not plain."""
    rows = _raw_rows(raw.get("words"), "its words")
    archived = _raw_archived(raw.get("archived_words"))
    try:
        return pack_rows(rows, archived)
    except StoredWordsError:
        cut = accepted_rows(row for _, row in archived)
        pairs = [(ordinal, row) for (ordinal, _), row in zip(archived, cut, strict=True)]
        return pack_rows(accepted_rows(rows), pairs)


def _pack_raw_combined(raw: Mapping[str, Any]) -> PackedCombined:
    rows = _raw_rows(raw.get("utterances"), "its utterances")
    try:
        return pack_combined_rows(rows)
    except StoredWordsError:
        return pack_combined_rows(accepted_rows(rows, COMBINED))


def pack_raw_document(data: dict[str, Any]) -> None:
    """Format step 2.29 to 2.30 on a raw project or snapshot dict: inline words become refs.

    Reads plain rows, never the live models, so the step keeps working whatever the models
    become. The blobs are left in ``data[MIGRATED_OBJECTS_KEY]`` for ``take_migrated_objects``.
    """
    section = data.get("transcripts")
    if not isinstance(section, dict):
        return
    blobs = data[MIGRATED_OBJECTS_KEY] = _migrated_blobs(data)
    per_track = section.get("per_track")
    if per_track is not None and not isinstance(per_track, list):
        raise StoredWordsError("A stored transcript is damaged (the transcript list is invalid).")
    packed_tracks: list[dict[str, Any]] = []
    for raw in per_track or ():
        if not isinstance(raw, dict):
            raise StoredWordsError("A stored transcript is damaged (a transcript is invalid).")
        packed = _pack_raw_words(raw)
        blobs[packed.ref.sha256] = packed.data
        row = {key: value for key, value in raw.items() if key not in _WORD_KEYS}
        row["words_ref"] = _ref_json(packed.ref)
        row["archived"] = [list(run) for run in packed.archived]
        packed_tracks.append(row)
    section["per_track"] = packed_tracks
    combined = section.get("combined")
    if combined is not None:
        if not isinstance(combined, dict):
            raise StoredWordsError("A stored transcript is damaged (the combined part is invalid).")
        packed_combined = _pack_raw_combined(combined)
        blobs[packed_combined.ref.sha256] = packed_combined.data
        section["combined"] = _ref_json(packed_combined.ref)


def _migrated_blobs(data: Mapping[str, Any]) -> dict[str, bytes]:
    """The blobs under the transient key. A file can carry the key, but JSON holds no bytes."""
    blobs = data.get(MIGRATED_OBJECTS_KEY, {})
    if not isinstance(blobs, dict) or not all(isinstance(v, bytes) for v in blobs.values()):
        raise StoredWordsError("A stored transcript is damaged (it has a reserved key).")
    return blobs


def take_migrated_objects(data: dict[str, Any]) -> MemoryObjects:
    """The blobs a migration packed into ``data``; removes the transient key."""
    blobs = _migrated_blobs(data)
    data.pop(MIGRATED_OBJECTS_KEY, None)
    return MemoryObjects(blobs)


def hydrate_document(data: dict[str, Any], workspace: Path) -> None:
    """Replace ``data["transcripts"]`` (stored form, migrated or current) by its decoded section.

    The one decode of a project file: blobs a migration packed in memory win over the
    workspace's ``objects/`` folder. Nothing is written.
    """
    objects = LayeredObjects(take_migrated_objects(data), ObjectStore(workspace))
    if "transcripts" in data:
        data["transcripts"] = hydrate_section(data["transcripts"], objects)


__all__ = [
    "MIGRATED_OBJECTS_KEY",
    "PackedSection",
    "StoredTranscript",
    "StoredTranscripts",
    "hydrate_document",
    "hydrate_section",
    "pack_raw_document",
    "pack_section",
    "referenced_objects",
    "take_migrated_objects",
]
