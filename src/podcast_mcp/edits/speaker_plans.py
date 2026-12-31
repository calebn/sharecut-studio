"""Speaker plans: the word changes or the lane split the host reviews before it applies."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from podcast_mcp.edits.speaker_split import SplitMediaIdentity, ensure_splittable
from podcast_mcp.engines import speaker_id
from podcast_mcp.engines.speaker_id_audio import resolve_source_audio
from podcast_mcp.engines.speaker_split import SpeakerAttribution
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.words_revision import set_word
from podcast_mcp.util.atomic_json import write_bytes_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import file_revision_key
from podcast_mcp.util.tracks import dialogue_track_ids

PlanKind = Literal["gate", "attribute"]
StoredKind = Literal[PlanKind, "split"]
PLAN_DIR = "held_plans"
PLAN_GRACE_SEC = 24 * 3600
MISMATCH = "speaker_plan_mismatch"
STALE = "speaker_plan_stale"
MISSING = "speaker_plan_missing"
_Plan = TypeVar("_Plan", bound=BaseModel)


VoiceSamples = dict[int, list[tuple[float, float]]]


class PlanInputs(BaseModel):
    """What a plan was computed from; any change makes the plan stale."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    track_id: str | None
    stems: dict[str, str | None]
    words: dict[str, str]
    profiles: str


class WordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str
    source_id: str | None
    index: int
    update: dict[str, Any]


class TrackCount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track: str
    words: int


class PlanCounts(BaseModel):
    """What a plan changes, by track name, as the host reads it."""

    model_config = ConfigDict(extra="forbid")

    words: int
    tracks: list[TrackCount]


class SpeakerPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: PlanKind
    inputs: PlanInputs
    changes: list[WordChange]
    counts: PlanCounts
    report: dict[str, Any]


class SplitCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speakers: int
    turns: int


class SplitPlan(BaseModel):
    """The voices heard in one recording, and the media they were heard in."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["split"] = "split"
    track_id: str
    media: SplitMediaIdentity
    recording: str | None
    names: list[str]
    attribution: SpeakerAttribution
    # Voice samples by the speaker's place in ``names``; None in a plan that predates them.
    samples: VoiceSamples | None = None
    # The models that listened; None in a plan that predates it.
    heard_by: str | None = None

    def counts(self) -> SplitCounts:
        return SplitCounts(speakers=len(self.names), turns=len(self.attribution.turns))


def _key(transcript: Transcript) -> str:
    return f"{transcript.track_id}:{transcript.source_id or ''}"


def _scope(project: EpisodeProject, kind: PlanKind, track_id: str | None) -> list[Transcript]:
    if kind == "attribute":
        return list(project.transcripts)
    ids = [track_id] if track_id else dialogue_track_ids(project)
    found = (project.transcript_for_track(i) for i in ids)
    return [t for t in found if t is not None]


def _stem_key(project: EpisodeProject, track_id: str, source_id: str | None) -> str | None:
    path, _ = resolve_source_audio(project, track_id, source_id)
    return file_revision_key(path) if path is not None else None


def _words_digest(transcript: Transcript) -> str:
    digest = hashlib.sha256()
    for word in transcript.words:
        digest.update(word.model_dump_json().encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _profiles_digest(project: EpisodeProject) -> str:
    profiles = speaker_id.load_all_profiles(project)
    rows = [profiles[name].to_dict() for name in sorted(profiles)]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def current_inputs(project: EpisodeProject, kind: PlanKind, track_id: str | None) -> PlanInputs:
    """The inputs a plan of ``kind`` over ``track_id`` would be computed from right now."""
    scope = _scope(project, kind, track_id)
    return PlanInputs(
        track_id=track_id,
        stems={_key(t): _stem_key(project, t.track_id, t.source_id) for t in scope},
        words={_key(t): _words_digest(t) for t in scope},
        profiles=_profiles_digest(project),
    )


def diff_changes(before: EpisodeProject, after: EpisodeProject) -> list[WordChange]:
    """Every word ``after`` holds differently from ``before``, as the fields that changed."""
    fields = TranscriptWord.model_fields
    changes: list[WordChange] = []
    for old, new in zip(before.transcripts, after.transcripts, strict=True):
        for index, (was, now) in enumerate(zip(old.words, new.words, strict=True)):
            if was == now:
                continue
            update = {k: getattr(now, k) for k in fields if getattr(was, k) != getattr(now, k)}
            changes.append(
                WordChange(
                    track_id=old.track_id, source_id=old.source_id, index=index, update=update
                )
            )
    return changes


def count_changes(project: EpisodeProject, changes: Iterable[WordChange]) -> PlanCounts:
    per_track: dict[str, int] = {}
    for change in changes:
        track = project.track_by_id(change.track_id)
        name = (track.speaker or track.label) if track is not None else None
        label = name or change.track_id
        per_track[label] = per_track.get(label, 0) + 1
    return PlanCounts(
        words=sum(per_track.values()),
        tracks=[TrackCount(track=t, words=n) for t, n in per_track.items()],
    )


def apply_changes(project: EpisodeProject, changes: Iterable[WordChange]) -> None:
    """Write each change onto the word it names; a word that is gone makes the plan stale."""
    for change in changes:
        transcript = project.transcript_by_key((change.track_id, change.source_id))
        if transcript is None or change.index >= len(transcript.words):
            raise CodedValueError("A word this plan changes is gone", code=STALE)
        word = transcript.words[change.index]
        set_word(transcript, change.index, word.model_copy(update=change.update))


def check_current(project: EpisodeProject, plan: SpeakerPlan) -> None:
    """Refuse a plan whose transcripts, recordings or voiceprints moved since it was computed."""
    if current_inputs(project, plan.kind, plan.inputs.track_id) != plan.inputs:
        raise CodedValueError(
            "The words, a recording or a voiceprint changed after this plan was computed; "
            "it needs computing again",
            code=STALE,
        )


def recording_key(project: EpisodeProject, track_id: str) -> str | None:
    return _stem_key(project, track_id, None)


def check_split_current(project: EpisodeProject, plan: SplitPlan) -> None:
    """Refuse a split whose track was split, or whose recording changed, since it was heard."""
    track, _ = ensure_splittable(project, plan.track_id)
    if plan.recording is None:
        raise CodedValueError(
            "The track's recording is not a file inside the project folder, so a change to it "
            "cannot be checked; import it into the project first",
            code=STALE,
        )
    if (
        track.media is None
        or not plan.media.matches(track.media)
        or recording_key(project, plan.track_id) != plan.recording
    ):
        raise CodedValueError(
            "The track's recording changed after this plan was computed; it needs computing again",
            code=STALE,
        )


def _plan_bytes(plan: SpeakerPlan | SplitPlan) -> bytes:
    return json.dumps(plan.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()


def plan_path(project: EpisodeProject, kind: StoredKind, digest: str) -> Path:
    return project.artifacts_dir() / PLAN_DIR / f"{kind}-{digest}.json"


def write_plan(project: EpisodeProject, plan: SpeakerPlan | SplitPlan) -> str:
    """Store ``plan`` under its own sha256 and return that digest."""
    data = _plan_bytes(plan)
    digest = hashlib.sha256(data).hexdigest()
    path = plan_path(project, plan.kind, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(path, data)
    return digest


def _read_bytes(project: EpisodeProject, kind: StoredKind, digest: str) -> bytes:
    try:
        data = plan_path(project, kind, digest).read_bytes()
    except FileNotFoundError as exc:
        raise CodedValueError(
            "The plan this item names is gone; it needs computing again", code=MISSING
        ) from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise CodedValueError("The stored plan does not match its digest", code=MISMATCH)
    return data


def _parse(model: type[_Plan], data: bytes) -> _Plan:
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        raise CodedValueError("The stored plan cannot be read", code=MISMATCH) from exc


def read_plan(project: EpisodeProject, kind: PlanKind, digest: str) -> SpeakerPlan:
    """The plan stored under ``digest``, checked against it byte for byte."""
    plan = _parse(SpeakerPlan, _read_bytes(project, kind, digest))
    if plan.kind != kind:
        raise CodedValueError("The stored plan is for another speaker tool", code=MISMATCH)
    return plan


def read_split_plan(project: EpisodeProject, digest: str) -> SplitPlan:
    return _parse(SplitPlan, _read_bytes(project, "split", digest))


def split_plan_heard(
    project: EpisodeProject, track_id: str, *, count: int, samples: VoiceSamples, heard_by: str
) -> SplitPlan | None:
    """The latest stored plan that heard this recording for as many speakers, from the same samples.

    Names and cuts don't matter: the recording is heard whole, and a name is given to a voice.
    """
    track, _ = ensure_splittable(project, track_id)
    recording = recording_key(project, track_id)
    if recording is None or track.media is None:
        return None
    kept: list[tuple[float, str]] = []
    for path in (project.artifacts_dir() / PLAN_DIR).glob("split-*.json"):
        with suppress(FileNotFoundError):
            kept.append((path.stat().st_mtime, path.stem.partition("-")[2]))
    for written, digest in sorted(kept, reverse=True):
        if written < time.time() - PLAN_GRACE_SEC:
            break
        try:
            plan = read_split_plan(project, digest)
        except CodedValueError:
            continue
        if (
            (plan.track_id, plan.recording, plan.samples) == (track_id, recording, samples)
            and (len(plan.names), plan.heard_by) == (count, heard_by)
            and plan.media.matches(track.media)
        ):
            return plan
    return None


def restart_grace(project: EpisodeProject, kind: StoredKind, digest: str) -> None:
    """Keep an applied plan for the grace period, so an undone approval can be approved again."""
    with suppress(OSError):
        os.utime(plan_path(project, kind, digest))


def drop_orphan_plans(project: EpisodeProject, named: Iterable[str]) -> None:
    """Delete stored plans no pending item names, once they are older than the grace period."""
    directory = project.artifacts_dir() / PLAN_DIR
    keep = set(named)
    cutoff = time.time() - PLAN_GRACE_SEC
    for path in directory.glob("*.json") if directory.is_dir() else ():
        digest = path.stem.partition("-")[2]
        try:
            old = path.stat().st_mtime < cutoff
        except FileNotFoundError:
            continue
        if digest not in keep and old:
            path.unlink(missing_ok=True)
