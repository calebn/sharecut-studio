"""Service orchestration for single-call review triage bundles and auditable pre-resolution."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, TypeVar

from typing_extensions import TypedDict

from podcast_mcp.edits.decisions import HeldEdit
from podcast_mcp.edits.review_triage import (
    EditChecks,
    build_review_triage_bundle,
    word_fingerprint,
)
from podcast_mcp.edits.suggested_actions import reject_and_remember
from podcast_mcp.models import EditDecision, EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.words_revision import set_word
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.audio_clip import (
    BoundedAudioClip,
    extract_bounded_audio_clip,
)
from podcast_mcp.services.document.edit import EditService
from podcast_mcp.services.document.timeline import TimelineService
from podcast_mcp.services.document_sync import (
    DROPPED,
    SystemHistorySpec,
    submit_system_mutation,
    with_held_shown,
)
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.text import collapse_whitespace
from podcast_mcp.util.workspace_paths import SourceReleasedError

log = logging.getLogger(__name__)

MAX_TRIAGE_AUDIO_CLIPS = 5
_CLIP_PAD_SEC = 1.0
_EDIT_ACTIONS = frozenset({"clear_unsure", "corroborate", "dismiss", "reject"})
_WORD_ACTIONS = frozenset({"keep_word", "suppress_word", "correct_word"})
_FINGERPRINT_RE = re.compile(r"[0-9a-f]{10}")

_T = TypeVar("_T")


class EditTriageClearedResult(TypedDict):
    """Wire result for clearing or corroborating a pending edit during triage."""

    operation: Literal["resolve_triage_item"]
    item_id: str
    edit_id: str
    action: str
    review_required: bool
    triage_source: Literal["agent", "human"]
    triage_rationale: str


class EditTriageDismissedResult(TypedDict):
    """Wire result for dismissing or rejecting a pending edit during triage."""

    operation: Literal["resolve_triage_item"]
    item_id: str
    edit_id: str
    action: str
    rejected_count: int
    triage_source: Literal["agent", "human"]
    triage_rationale: str


class WordTriageResolvedResult(TypedDict):
    """Wire result for keeping, suppressing, or correcting a transcript word during triage."""

    operation: Literal["resolve_triage_item"]
    item_id: str
    action: str
    track_id: str
    source_id: str | None
    word_index: int
    text: str
    suppressed: bool
    audibility_status: str | None
    fingerprint_checked: bool
    triage_source: Literal["agent", "human"]
    triage_rationale: str


EditTriageResolvedResult = EditTriageClearedResult | EditTriageDismissedResult
TriageResolutionResult = EditTriageResolvedResult | WordTriageResolvedResult


def _parse_edit_id(item_id: str) -> str:
    return item_id.removeprefix("edit:") if item_id.startswith("edit:") else item_id


def _strip_item_ref(item_id: str) -> str:
    return item_id.partition("#")[0]


def _parse_word_ref(item_id: str) -> tuple[str, str | None, int, str | None]:
    if not item_id.startswith("word:"):
        raise CodedValueError(
            f"Word action requires item_id starting with 'word:', got {item_id!r}",
            code="invalid_arguments",
        )
    fingerprint: str | None = None
    if "#" in item_id:
        item_id, _, fingerprint = item_id.rpartition("#")
        if not _FINGERPRINT_RE.fullmatch(fingerprint):
            raise CodedValueError(
                f"Malformed word fingerprint {fingerprint!r}; use item_ref from the listing",
                code="invalid_arguments",
            )
    parts = item_id.split(":")
    if len(parts) == 3:
        track_id, source_id, idx_str = parts[1], None, parts[2]
    elif len(parts) == 4:
        track_id, source_id, idx_str = parts[1], parts[2] or None, parts[3]
    else:
        raise CodedValueError(f"Malformed word item_id: {item_id!r}", code="invalid_arguments")
    try:
        word_index = int(idx_str)
    except ValueError as exc:
        raise CodedValueError(
            f"Malformed word index in {item_id!r}", code="invalid_arguments"
        ) from exc
    if word_index < 0:
        raise CodedValueError(f"Word index must be >= 0 in {item_id!r}", code="invalid_arguments")
    return track_id, source_id, word_index, fingerprint


def _resolve_transcript(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> Transcript:
    tr = project.transcript_for_source(track_id, source_id)
    if tr is None and source_id is None:
        tr = project.transcript_for_track(track_id)
    if tr is None:
        raise CodedValueError(
            f"Transcript not found for track {track_id!r}", code="triage_item_not_found"
        )
    return tr


def _stale_word_error(
    track_id: str, word_index: int, item_id: str, word: TranscriptWord | None
) -> CodedValueError:
    now = f"now {word.text!r} at {word.start:.3f}s" if word is not None else "now past the end"
    return CodedValueError(
        f"Word {word_index} on track {track_id!r} no longer matches item {item_id} ({now}); "
        "re-run triage_review_queue_tool and use the new item_ref.",
        code="triage_item_stale",
    )


def _find_pending_edit(project: EpisodeProject, edit_id: str) -> EditDecision:
    for edit in project.edit_decisions:
        if edit.id == edit_id and not edit.applied:
            return edit
    raise CodedValueError(f"Pending edit not found: {edit_id}", code="triage_item_not_found")


def _require_not_exact_range(edit: EditDecision) -> None:
    if edit.exact_range is not None:
        raise CodedPermissionError(
            "Only the interactive host or an Editor can decide exact range proposals",
            code="exact_range_needs_editor",
        )


class ReviewTriageService:
    """Build ranked review triage bundles and record auditable pre-resolutions."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def _check(self, edit_ids: list[str]) -> EditChecks:
        if not edit_ids:
            return EditChecks()
        held, unvouched = self._advisory_held_reasons(edit_ids)
        return EditChecks(held, unvouched, self._advisory_join_qa(edit_ids))

    def _advisory_held_reasons(
        self, pending_ids: list[str]
    ) -> tuple[Mapping[str, str], Mapping[str, str]]:
        """Hold reasons, and why the preview vouches for neither a hold nor a clean approval."""
        commands = [
            e.id
            for e in self.ws.project.edit_decisions
            if e.command_proposal is not None and e.id not in pending_ids
        ]
        skipped: list[HeldEdit] = []
        try:
            held, asked = EditService(self.ws).held_by_checks(
                [*pending_ids, *commands], unchecked_out=skipped, skip_unsure=True
            )
            reasons: dict[str, str] = {
                eid: f"cuts_other_speech: {group.confirmation.message}"
                for group in asked
                for eid in group.edit_ids
            }
            for item in held:
                reasons[item.edit_id] = f"{item.code}: {item.reason}" if item.code else item.reason
            unvouched = {
                item.edit_id: f"{'Dropped' if item.code == DROPPED else 'Not checked'}: {item.reason}"
                for item in skipped
            }
            return reasons, unvouched
        except SourceReleasedError as exc:
            return {eid: f"{exc.code}: {exc}" for eid in pending_ids}, {}
        except Exception:
            log.debug("Advisory held_by_checks skipped during triage", exc_info=True)
            return {}, dict.fromkeys(pending_ids, "Not checked: the approval preview failed")

    def _advisory_join_qa(self, edit_ids: list[str]) -> Mapping[str, dict[str, Any]]:
        wanted = set(edit_ids)
        pending = [e for e in self.ws.project.edit_decisions if e.id in wanted and e.track_id]
        svc = TimelineService(self.ws)
        out: dict[str, dict[str, Any]] = {}
        for edit in pending:
            if edit.timebase != "source" or edit.end <= edit.start:
                continue
            try:
                report = svc.join_quality(
                    track_id=edit.track_id,
                    cut_start=edit.start,
                    cut_end=edit.end,
                    timebase="source",
                )
                out[edit.id] = report.model_dump()
            except Exception:
                log.debug(
                    "Advisory join_quality skipped for edit %s during triage",
                    edit.id,
                    exc_info=True,
                )
                continue
        return out

    def _extract_item_clip(self, item: Mapping[str, Any], *, boost_db: float) -> BoundedAudioClip:
        tl_start = max(0.0, float(item["timeline_start_sec"]) - _CLIP_PAD_SEC)
        tl_end = max(tl_start + 0.1, float(item["timeline_end_sec"]) + _CLIP_PAD_SEC)
        tid = item.get("track_id")
        try:
            return extract_bounded_audio_clip(
                self.ws,
                tl_start,
                tl_end,
                track_id=tid,
                timebase="timeline",
                boost_db=boost_db,
                clamp_duration=True,
            )
        except Exception:
            log.debug(
                "Timeline audio clip extraction failed for %s; falling back to source audio",
                item.get("item_id"),
                exc_info=True,
            )
            src_start = max(0.0, float(item["start_sec"]) - _CLIP_PAD_SEC)
            src_end = max(src_start + 0.1, float(item["end_sec"]) + _CLIP_PAD_SEC)
            return extract_bounded_audio_clip(
                self.ws,
                src_start,
                src_end,
                track_id=tid,
                timebase="source",
                boost_db=boost_db,
                clamp_duration=True,
            )

    def triage(
        self,
        *,
        limit: int = 50,
        buckets: Sequence[str] | None = None,
        include_audio: bool = False,
        boost_db: float = 0.0,
        audio_item_ids: Sequence[str] | None = None,
        max_audio_clips: int = 3,
    ) -> tuple[dict[str, Any], list[BoundedAudioClip]]:
        """Build the ranked triage bundle and optional bounded audio clips.

        The audio checks run on at most ``limit`` edits; Approve all itself checks every one.
        """
        if include_audio and (max_audio_clips < 1 or max_audio_clips > MAX_TRIAGE_AUDIO_CLIPS):
            raise CodedValueError(
                f"max_audio_clips must be in [1, {MAX_TRIAGE_AUDIO_CLIPS}]",
                code="invalid_arguments",
            )
        with batch_scope():
            bundle = build_review_triage_bundle(
                with_held_shown(self.ws.project),
                defaults=self.ws.effective_config(),
                limit=limit,
                buckets=buckets,
                check=self._check,
            )
            if not include_audio:
                return bundle, []

            items = bundle["items"]
            if audio_item_ids is not None:
                by_id = {row["item_id"]: row for row in items}
                audio_item_ids = [_strip_item_ref(iid) for iid in audio_item_ids]
                missing = [iid for iid in audio_item_ids if iid not in by_id]
                if missing:
                    raise CodedValueError(
                        f"Unknown audio_item_ids: {', '.join(missing)}",
                        code="triage_item_not_found",
                    )
                targets = [
                    by_id[iid] for iid in list(dict.fromkeys(audio_item_ids))[:max_audio_clips]
                ]
            else:
                targets = items[:max_audio_clips]

            clips: list[BoundedAudioClip] = []
            clip_index: list[dict[str, Any]] = []
            for idx, item in enumerate(targets):
                clip = self._extract_item_clip(item, boost_db=boost_db)
                clips.append(clip)
                clip_index.append({"index": idx, "item_id": item["item_id"], **clip.summary()})
            bundle["audio_clips"] = clip_index
            return bundle, clips

    def resolve_item(
        self,
        item_id: str,
        action: str,
        rationale: str,
        *,
        replacement_text: str | None = None,
        expected_text: str | None = None,
        source: str = "agent",
    ) -> TriageResolutionResult:
        """Record an auditable pre-resolution via ProjectWorkspace.mutate()."""
        clean_rationale = (rationale or "").strip()
        if not clean_rationale:
            raise CodedValueError(
                "rationale must be a non-empty explanation of the supporting evidence",
                code="invalid_arguments",
            )
        if source not in ("agent", "human"):
            raise CodedValueError(f"Unsupported triage source {source!r}", code="invalid_arguments")
        validated_source: Literal["agent", "human"] = "human" if source == "human" else "agent"
        if action in _EDIT_ACTIONS:
            return self._resolve_edit(item_id, action, clean_rationale, source=validated_source)
        if action in _WORD_ACTIONS:
            return self._resolve_word(
                item_id,
                action,
                clean_rationale,
                replacement_text=replacement_text,
                expected_text=expected_text,
                source=validated_source,
            )
        allowed = ", ".join(sorted(_EDIT_ACTIONS | _WORD_ACTIONS))
        raise CodedValueError(
            f"Unknown triage action {action!r}; use one of: {allowed}",
            code="invalid_arguments",
        )

    def _commit_resolution(
        self,
        item_id: str,
        action: str,
        rationale: str,
        source: Literal["agent", "human"],
        mutate: Callable[[EpisodeProject], _T],
    ) -> _T:
        return submit_system_mutation(
            self.ws,
            f"resolve triage item {item_id}",
            mutate,
            mode="mutate",
            client_id="mcp:host",
            projection="full",
            history=SystemHistorySpec(
                before="before resolve triage item",
                after="after resolve triage item",
                operation="resolve_triage_item",
                params={
                    "item_id": item_id,
                    "action": action,
                    "triage_source": source,
                    "triage_rationale": rationale,
                },
            ),
        )

    def _resolve_edit(
        self,
        item_id: str,
        action: str,
        rationale: str,
        *,
        source: Literal["agent", "human"],
    ) -> EditTriageResolvedResult:
        edit_id = _parse_edit_id(item_id)
        pending = _find_pending_edit(self.ws.project, edit_id)
        _require_not_exact_range(pending)
        if action in ("clear_unsure", "corroborate"):
            held, asked = EditService(self.ws).held_by_checks([edit_id])
            asked_ids = {eid for group in asked for eid in group.edit_ids}
            safety_held = [h for h in held if h.edit_id == edit_id and h.code != "unsure_word"]
            if pending.cut_speech is not None or edit_id in asked_ids or safety_held:
                raise CodedValueError(
                    "Cannot pre-clear an edit with speech_crosses_cut risk; "
                    "use explicit override_audio_checks=true after audition.",
                    code="speech_crosses_cut_requires_override",
                )

            def _clear(project: EpisodeProject) -> EditTriageClearedResult:
                edit = _find_pending_edit(project, edit_id)
                _require_not_exact_range(edit)
                edit.triage_rationale = rationale
                edit.triage_source = source
                return {
                    "operation": "resolve_triage_item",
                    "item_id": f"edit:{edit.id}",
                    "edit_id": edit.id,
                    "action": action,
                    "review_required": edit.review_required,
                    "triage_source": source,
                    "triage_rationale": rationale,
                }

            return self._commit_resolution(f"edit:{edit_id}", action, rationale, source, _clear)

        def _dismiss(project: EpisodeProject) -> EditTriageDismissedResult:
            edit = _find_pending_edit(project, edit_id)
            _require_not_exact_range(edit)
            removed = reject_and_remember(project, [edit.id])
            return {
                "operation": "resolve_triage_item",
                "item_id": f"edit:{edit.id}",
                "edit_id": edit.id,
                "action": action,
                "rejected_count": removed,
                "triage_source": source,
                "triage_rationale": rationale,
            }

        return self._commit_resolution(f"edit:{edit_id}", action, rationale, source, _dismiss)

    def _resolve_word(
        self,
        item_id: str,
        action: str,
        rationale: str,
        *,
        replacement_text: str | None,
        expected_text: str | None,
        source: Literal["agent", "human"],
    ) -> WordTriageResolvedResult:
        track_id, source_id, word_index, fingerprint = _parse_word_ref(item_id)
        guarded = fingerprint is not None or expected_text is not None
        if action == "correct_word" and not (replacement_text or "").strip():
            raise CodedValueError(
                "correct_word requires non-empty replacement_text", code="invalid_arguments"
            )

        def _mutate(project: EpisodeProject) -> WordTriageResolvedResult:
            tr = _resolve_transcript(project, track_id, source_id)
            if word_index >= len(tr.words):
                if guarded:
                    raise _stale_word_error(track_id, word_index, item_id, None)
                raise CodedValueError(
                    f"Word index {word_index} out of range on track {track_id!r}",
                    code="triage_item_not_found",
                )
            word = tr.words[word_index]
            if (fingerprint is not None and word_fingerprint(word) != fingerprint) or (
                expected_text is not None
                and collapse_whitespace(expected_text) != collapse_whitespace(word.text)
            ):
                raise _stale_word_error(track_id, word_index, item_id, word)
            if action == "keep_word":
                confirmer = "agent" if source == "agent" else "person"
                updated = word.model_copy(
                    update={
                        "text_source": (
                            word.text_source if word.text_source == "person" else confirmer
                        ),
                        "suppressed": False,
                        "audibility_status": "audible",
                        "audibility_locked": True,
                        "suspect_hallucination": False,
                        "confidence": 1.0,
                    }
                )
            elif action == "suppress_word":
                status = (
                    "bleed"
                    if word.dominant_track and word.dominant_track != track_id
                    else "inaudible"
                )
                updated = word.model_copy(
                    update={
                        "suppressed": True,
                        "audibility_status": status,
                        "audibility_locked": True,
                    }
                )
            else:
                new_text = (replacement_text or "").strip()
                updated = word.rewritten(
                    new_text,
                    source="agent" if source == "agent" else "person",
                    keep_evidence=False,
                ).model_copy(
                    update={
                        "suspect_hallucination": False,
                        "suppressed": False,
                        "audibility_status": "audible",
                    }
                )
            tr.user_edited = True
            set_word(tr, word_index, updated)
            return {
                "operation": "resolve_triage_item",
                "item_id": item_id,
                "action": action,
                "track_id": track_id,
                "source_id": tr.source_id,
                "word_index": word_index,
                "text": updated.text,
                "suppressed": updated.suppressed,
                "audibility_status": updated.audibility_status,
                "fingerprint_checked": guarded,
                "triage_source": source,
                "triage_rationale": rationale,
            }

        return self._commit_resolution(item_id, action, rationale, source, _mutate)
