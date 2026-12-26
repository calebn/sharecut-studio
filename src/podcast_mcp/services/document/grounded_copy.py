"""Orchestration for transcript-grounded show-note bullets and approved-clip copy (#4459)."""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.clips.social import _clean_clip_title
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.transcript import TimelineUtterance, format_clock, timeline_utterances
from podcast_mcp.feed.grounded_copy import (
    MAX_BULLET_CHARS,
    MAX_CLIP_POST_CHARS,
    MAX_CLIP_TITLE_CHARS,
    BulletKind,
    ClipCopyProposal,
    GroundedCopyDocument,
    GroundingIssue,
    ProposalStatus,
    StoredShowNote,
    check_bullet_grounding,
    check_clip_copy_grounding,
    clean_plain_copy,
    detect_link_callouts,
    extract_link_callout_bullets,
    make_proposal_id,
)
from podcast_mcp.feed.grounded_copy_places import (
    bullets_where_they_play,
    passage_audio,
    with_new_notes,
)
from podcast_mcp.feed.grounded_copy_store import mutate_grounded_copy, read_grounded_copy
from podcast_mcp.feed.notes import INTRO_KEY, NOTES_KEY
from podcast_mcp.models import SocialClipCandidate
from podcast_mcp.project.transcript_context import load_transcript_context
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)


class ApprovedClipSummary(TypedDict):
    id: str
    start_sec: float
    end_sec: float
    clock: str
    title_suggestion: str | None
    speaker: str | None


class GroundedCopyListResult(TypedDict):
    show_notes: list[dict[str, Any]]
    clip_copy: list[dict[str, Any]]
    link_callouts_detected: list[dict[str, Any]]
    approved_clips: list[ApprovedClipSummary]
    notes_pinned: bool
    intro_pinned: bool


class GroundedCopyProposeResult(TypedDict):
    proposed_show_notes: list[dict[str, Any]]
    proposed_clip_copy: list[dict[str, Any]]
    ungrounded_count: int
    notes_pinned: bool


class GroundedCopyCheckResult(TypedDict):
    show_notes: list[dict[str, Any]]
    clip_copy: list[dict[str, Any]]
    ungrounded_count: int


class GroundedCopyDecideResult(TypedDict):
    accepted_ids: list[str]
    rejected_ids: list[str]
    notes_pinned: bool
    intro_pinned: bool
    feed_notes_html: str


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _parse_at_sec(raw_val: Any) -> float:
    if isinstance(raw_val, bool):
        raise CodedValueError(
            f"invalid at_sec timestamp: {raw_val!r}",
            code="invalid_timestamp",
        )
    try:
        at_sec = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise CodedValueError(
            f"invalid at_sec timestamp: {raw_val!r}",
            code="invalid_timestamp",
        ) from exc
    if not math.isfinite(at_sec) or at_sec < 0.0:
        raise CodedValueError(
            f"at_sec timestamp must be a finite number >= 0, got {raw_val!r}",
            code="invalid_timestamp",
        )
    return at_sec


def _validate_mapping_items(items: Sequence[Any] | None, *, field: str) -> list[Mapping[str, Any]]:
    if items is None:
        return []
    if isinstance(items, str | bytes):
        raise CodedValueError(f"{field!r} must be a list of objects", code="invalid_payload")
    out: list[Mapping[str, Any]] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            raise CodedValueError(
                f"every item in {field!r} must be a JSON object",
                code="invalid_payload",
            )
        out.append(entry)
    return out


class GroundedCopyService:
    """Propose, validate, list, and accept/reject grounded show notes and approved-clip copy."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self.ws = ws

    def _utterances(self) -> list[TimelineUtterance]:
        return timeline_utterances(self.ws.project, self.ws.effective_config())

    def _duration_sec(self, utterances: Sequence[TimelineUtterance]) -> float:
        st_dur = float(timeline_duration_sec(self.ws.project))
        ut_dur = max((u.end for u in utterances), default=0.0)
        return max(st_dur, ut_dur)

    def _allowed_names(self) -> list[str]:
        project = self.ws.project
        names: list[str] = []
        if project.name:
            names.append(project.name)
        for track in project.tracks:
            if track.speaker:
                names.append(track.speaker)
            if track.label:
                names.append(track.label)
        try:
            ctx = load_transcript_context(
                project.workspace_path(), defaults=self.ws.effective_config()
            )
            if ctx.show_title:
                names.append(ctx.show_title)
            names.extend(ctx.terms)
            names.extend(ctx.guest_names)
            names.extend(ctx.preserve_tokens)
            names.extend(r.replace for r in ctx.glossary_rules() if r.replace)
        except OSError:
            pass
        try:
            view = FeedService(self.ws).read()
            for credit in view.sections.credits.value or ():
                if credit.name:
                    names.append(credit.name)
        except (CodedValueError, OSError) as exc:
            log.debug("Skipping feed credit roster during grounding: %s", exc)
        return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))

    def _validated_show_note(
        self,
        raw: Mapping[str, Any],
        utterances: Sequence[TimelineUtterance],
        *,
        timeline: SessionTimeline,
        duration_sec: float,
        allowed_names: Sequence[str],
        author: str,
        now: str,
    ) -> StoredShowNote:
        raw_kind = str(raw.get("kind", "bullet")).strip()
        if raw_kind not in ("bullet", "link_callout"):
            raise CodedValueError(
                f"invalid show-note bullet kind {raw_kind!r}; use 'bullet' or 'link_callout'",
                code="invalid_bullet_kind",
            )
        kind: BulletKind = "link_callout" if raw_kind == "link_callout" else "bullet"
        if "at_sec" not in raw:
            raise CodedValueError(
                "every show-note bullet must include a timeline timestamp 'at_sec'",
                code="missing_timestamp",
            )
        at_sec = _parse_at_sec(raw["at_sec"])
        text = clean_plain_copy(str(raw.get("text", "")), max_chars=MAX_BULLET_CHARS, field="text")
        quote_raw = raw.get("source_quote")
        source_quote = (
            clean_plain_copy(str(quote_raw), max_chars=240, field="source_quote")
            if isinstance(quote_raw, str) and quote_raw.strip()
            else None
        )
        issues = check_bullet_grounding(
            text,
            at_sec,
            utterances,
            duration_sec=duration_sec,
            allowed_names=allowed_names,
        )
        at_rounded = round(at_sec, 2)
        prop_id = make_proposal_id("sn", kind, f"{at_rounded:.2f}", text.lower())
        return StoredShowNote(
            id=prop_id,
            kind=kind,
            at_sec=at_rounded,
            clock=format_clock(at_rounded),
            text=text,
            source_quote=source_quote,
            status="pending",
            grounding_issues=issues,
            grounded=len(issues) == 0,
            created_at=now,
            author=author,
            passage=passage_audio(timeline, at_rounded),
        )

    def _validated_clip_copy(
        self,
        raw: Mapping[str, Any],
        utterances: Sequence[TimelineUtterance],
        *,
        allowed_names: Sequence[str],
        author: str,
        now: str,
    ) -> ClipCopyProposal:
        clip_id = str(raw.get("clip_id", "")).strip()
        if not clip_id:
            raise CodedValueError("clip copy requires 'clip_id'", code="missing_clip_id")
        clips_by_id = {c.id: c for c in self.ws.project.social_clip_candidates}
        clip = clips_by_id.get(clip_id)
        if clip is None:
            raise CodedValueError(
                f"social clip not found: {clip_id!r}",
                code="social_clip_not_found",
            )
        if not clip.approved:
            raise CodedValueError(
                f"social clip {clip_id!r} must be approved before proposing clip copy",
                code="clip_not_approved",
            )
        title = clean_plain_copy(
            str(raw.get("title", "")), max_chars=MAX_CLIP_TITLE_CHARS, field="title"
        )
        if title:
            _clean_clip_title(title)
        post = clean_plain_copy(
            str(raw.get("post", "")), max_chars=MAX_CLIP_POST_CHARS, field="post"
        )
        issues = check_clip_copy_grounding(
            title,
            post,
            float(clip.start),
            float(clip.end),
            utterances,
            allowed_names=allowed_names,
        )
        prop_id = make_proposal_id("cc", clip_id, title.lower(), post.lower())
        return ClipCopyProposal(
            id=prop_id,
            clip_id=clip_id,
            title=title,
            post=post,
            start_sec=round(float(clip.start), 2),
            end_sec=round(float(clip.end), 2),
            clock=f"{format_clock(clip.start)}-{format_clock(clip.end)}",
            status="pending",
            grounding_issues=issues,
            grounded=len(issues) == 0,
            created_at=now,
            author=author,
        )

    def list_proposals(
        self,
        *,
        status: ProposalStatus | None = None,
        detect_callouts: bool = True,
    ) -> GroundedCopyListResult:
        """List stored show-note and clip-copy proposals alongside pin & approved-clip status."""
        with operation(project_ref(self.ws.project)):
            self.ws.reload()
            doc = read_grounded_copy(self.ws.project.workspace_path())
            show_notes = [
                b.wire()
                for b in bullets_where_they_play(self.ws.project, doc.show_notes)
                if status is None or b.status == status
            ]
            clip_copy = [
                c.model_dump(mode="json")
                for c in doc.clip_copy
                if status is None or c.status == status
            ]
            pins = self.ws.project.feed.pins
            approved_clips: list[ApprovedClipSummary] = [
                {
                    "id": c.id,
                    "start_sec": round(float(c.start), 2),
                    "end_sec": round(float(c.end), 2),
                    "clock": f"{format_clock(c.start)}-{format_clock(c.end)}",
                    "title_suggestion": c.title_suggestion,
                    "speaker": c.speaker,
                }
                for c in self.ws.project.social_clip_candidates
                if c.approved
            ]
            callouts = (
                [h.model_dump(mode="json") for h in detect_link_callouts(self._utterances())]
                if detect_callouts
                else []
            )
            return {
                "show_notes": show_notes,
                "clip_copy": clip_copy,
                "link_callouts_detected": callouts,
                "approved_clips": approved_clips,
                "notes_pinned": NOTES_KEY in pins,
                "intro_pinned": INTRO_KEY in pins,
            }

    def propose(
        self,
        *,
        show_notes: Sequence[Mapping[str, Any]] | None = None,
        clip_copy: Sequence[Mapping[str, Any]] | None = None,
        include_detected_callouts: bool = True,
        replace_pending: bool = False,
        author: str = "agent",
    ) -> GroundedCopyProposeResult:
        """Validate and persist pending show-note bullets and/or approved-clip copy proposals.

        An agent's ``replace_pending`` drops only agent-authored pending rows; the host's drops
        every pending row.
        """
        note_rows = _validate_mapping_items(show_notes, field="show_notes")
        clip_rows = _validate_mapping_items(clip_copy, field="clip_copy")
        with operation(project_ref(self.ws.project)):
            self.ws.reload()
            utterances = self._utterances()
            duration_sec = self._duration_sec(utterances)
            allowed_names = self._allowed_names()
            timeline = SessionTimeline(self.ws.project, frozen=True)
            now = _now_iso()

            def owned(item: StoredShowNote | ClipCopyProposal) -> bool:
                return author == "person" or item.author == author

            def replaced(item: StoredShowNote | ClipCopyProposal) -> bool:
                return replace_pending and item.status == "pending" and owned(item)

            existing_doc = read_grounded_copy(self.ws.project.workspace_path())
            stored_note_times = [
                n.at_sec
                for n in bullets_where_they_play(self.ws.project, existing_doc.show_notes)
                if not replaced(n) and not n.removed
            ]

            new_notes = [
                self._validated_show_note(
                    raw,
                    utterances,
                    timeline=timeline,
                    duration_sec=duration_sec,
                    allowed_names=allowed_names,
                    author=author,
                    now=now,
                )
                for raw in note_rows
            ]
            if include_detected_callouts and (show_notes is not None or clip_copy is None):
                detected_rows = extract_link_callout_bullets(
                    utterances,
                    existing_at_secs=[*stored_note_times, *(n.at_sec for n in new_notes)],
                )
                new_notes.extend(
                    self._validated_show_note(
                        raw,
                        utterances,
                        timeline=timeline,
                        duration_sec=duration_sec,
                        allowed_names=allowed_names,
                        author=author,
                        now=now,
                    )
                    for raw in detected_rows
                )
            new_clips = [
                self._validated_clip_copy(
                    raw,
                    utterances,
                    allowed_names=allowed_names,
                    author=author,
                    now=now,
                )
                for raw in clip_rows
            ]

            saved_notes: list[StoredShowNote] = []
            saved_clips: list[ClipCopyProposal] = []

            def _apply(doc: GroundedCopyDocument) -> GroundedCopyDocument:
                saved_notes.clear()
                saved_clips.clear()
                kept_notes = [
                    n
                    for n in bullets_where_they_play(self.ws.project, doc.show_notes)
                    if not replaced(n)
                ]
                kept_notes, notes = with_new_notes(kept_notes, new_notes, owned)
                saved_notes.extend(notes)

                kept_clips = [c for c in doc.clip_copy if not replaced(c)]
                by_clip_id = {c.id: c for c in kept_clips}
                for clip_item in new_clips:
                    prior_clip = by_clip_id.get(clip_item.id)
                    if prior_clip is not None and (
                        prior_clip.status != "pending" or not owned(prior_clip)
                    ):
                        saved_clips.append(prior_clip)
                        continue
                    if prior_clip is not None:
                        kept_clips = [clip_item if c.id == clip_item.id else c for c in kept_clips]
                    else:
                        kept_clips.append(clip_item)
                    by_clip_id[clip_item.id] = clip_item
                    saved_clips.append(clip_item)
                return GroundedCopyDocument(show_notes=kept_notes, clip_copy=kept_clips)

            mutate_grounded_copy(self.ws.project.workspace_path(), _apply)
            return {
                "proposed_show_notes": [n.wire() for n in saved_notes],
                "proposed_clip_copy": [c.model_dump(mode="json") for c in saved_clips],
                "ungrounded_count": sum(1 for n in saved_notes if not n.grounded)
                + sum(1 for c in saved_clips if not c.grounded),
                "notes_pinned": NOTES_KEY in self.ws.project.feed.pins,
            }

    def check(self, *, ids: Sequence[str] | None = None) -> GroundedCopyCheckResult:
        """Re-check stored proposals against the current audible timeline transcript and clips."""
        with operation(project_ref(self.ws.project)):
            self.ws.reload()
            utterances = self._utterances()
            duration_sec = self._duration_sec(utterances)
            allowed_names = self._allowed_names()
            clips_by_id = {c.id: c for c in self.ws.project.social_clip_candidates}
            id_filter = set(ids) if ids else None

            def _recheck(doc: GroundedCopyDocument) -> GroundedCopyDocument:
                next_notes: list[StoredShowNote] = []
                for note_item in bullets_where_they_play(self.ws.project, doc.show_notes):
                    if note_item.removed or (
                        id_filter is not None and note_item.id not in id_filter
                    ):
                        next_notes.append(note_item)
                        continue
                    issues = check_bullet_grounding(
                        note_item.text,
                        note_item.at_sec,
                        utterances,
                        duration_sec=duration_sec,
                        allowed_names=allowed_names,
                    )
                    next_notes.append(
                        note_item.model_copy(
                            update={"grounding_issues": issues, "grounded": len(issues) == 0}
                        )
                    )
                next_clips: list[ClipCopyProposal] = []
                for clip_item in doc.clip_copy:
                    if id_filter is not None and clip_item.id not in id_filter:
                        next_clips.append(clip_item)
                        continue
                    live_clip = clips_by_id.get(clip_item.clip_id)
                    if live_clip is None or not live_clip.approved:
                        missing_msg = (
                            f"Social clip {clip_item.clip_id!r} no longer exists."
                            if live_clip is None
                            else f"Social clip {clip_item.clip_id!r} is no longer approved."
                        )
                        clip_issues = [
                            GroundingIssue(
                                kind="missing_evidence",
                                token=clip_item.clip_id,
                                message=missing_msg,
                            )
                        ]
                        next_clips.append(
                            clip_item.model_copy(
                                update={"grounding_issues": clip_issues, "grounded": False}
                            )
                        )
                        continue
                    start_sec = round(float(live_clip.start), 2)
                    end_sec = round(float(live_clip.end), 2)
                    clip_issues = check_clip_copy_grounding(
                        clip_item.title,
                        clip_item.post,
                        start_sec,
                        end_sec,
                        utterances,
                        allowed_names=allowed_names,
                    )
                    next_clips.append(
                        clip_item.model_copy(
                            update={
                                "start_sec": start_sec,
                                "end_sec": end_sec,
                                "clock": f"{format_clock(start_sec)}-{format_clock(end_sec)}",
                                "grounding_issues": clip_issues,
                                "grounded": len(clip_issues) == 0,
                            }
                        )
                    )
                return GroundedCopyDocument(show_notes=next_notes, clip_copy=next_clips)

            updated = mutate_grounded_copy(self.ws.project.workspace_path(), _recheck)
            notes = [n for n in updated.show_notes if id_filter is None or n.id in id_filter]
            clips = [c for c in updated.clip_copy if id_filter is None or c.id in id_filter]
            return {
                "show_notes": [n.wire() for n in notes],
                "clip_copy": [c.model_dump(mode="json") for c in clips],
                "ungrounded_count": sum(1 for n in notes if not n.grounded)
                + sum(1 for c in clips if not c.grounded),
            }

    def _decide_show_notes(
        self,
        items: Sequence[StoredShowNote],
        *,
        accept_set: set[str],
        reject_set: set[str],
        utterances: Sequence[TimelineUtterance],
        duration_sec: float,
        allowed_names: Sequence[str],
        allow_ungrounded: bool,
        now: str,
    ) -> tuple[list[StoredShowNote], list[str], list[str]]:
        next_notes: list[StoredShowNote] = []
        accepted: list[str] = []
        rejected: list[str] = []
        for item in items:
            if item.id in accept_set:
                issues = (
                    item.grounding_issues
                    if item.removed
                    else check_bullet_grounding(
                        item.text,
                        item.at_sec,
                        utterances,
                        duration_sec=duration_sec,
                        allowed_names=allowed_names,
                    )
                )
                if issues and not allow_ungrounded:
                    raise CodedValueError(
                        f"proposal {item.id!r} has grounding issues: "
                        + "; ".join(i.message for i in issues),
                        code="ungrounded_proposal",
                    )
                accepted.append(item.id)
                next_notes.append(
                    item.model_copy(
                        update={
                            "status": "accepted",
                            "decided_at": now,
                            "grounding_issues": issues,
                            "grounded": len(issues) == 0,
                        }
                    )
                )
            elif item.id in reject_set:
                rejected.append(item.id)
                next_notes.append(item.model_copy(update={"status": "rejected", "decided_at": now}))
            else:
                next_notes.append(item)
        return next_notes, accepted, rejected

    def _decide_clip_copy(
        self,
        items: Sequence[ClipCopyProposal],
        *,
        accept_set: set[str],
        reject_set: set[str],
        clips_by_id: Mapping[str, SocialClipCandidate],
        utterances: Sequence[TimelineUtterance],
        allowed_names: Sequence[str],
        allow_ungrounded: bool,
        now: str,
    ) -> tuple[list[ClipCopyProposal], list[ClipCopyProposal], list[str], list[str]]:
        next_clips: list[ClipCopyProposal] = []
        accepted_clips: list[ClipCopyProposal] = []
        accepted: list[str] = []
        rejected: list[str] = []
        newly_accepted_targets: set[str] = set()
        for item in items:
            if item.id in accept_set:
                if item.clip_id in newly_accepted_targets:
                    raise CodedValueError(
                        f"cannot accept multiple clip-copy proposals for clip {item.clip_id!r} at once",
                        code="conflicting_decision",
                    )
                live_clip = clips_by_id.get(item.clip_id)
                if live_clip is None:
                    raise CodedValueError(
                        f"social clip not found: {item.clip_id!r}",
                        code="social_clip_not_found",
                    )
                if not live_clip.approved:
                    raise CodedValueError(
                        f"social clip {item.clip_id!r} must be approved before accepting clip copy",
                        code="clip_not_approved",
                    )
                clean_title = clean_plain_copy(
                    item.title, max_chars=MAX_CLIP_TITLE_CHARS, field="title"
                )
                if clean_title:
                    _clean_clip_title(clean_title)
                start_sec = round(float(live_clip.start), 2)
                end_sec = round(float(live_clip.end), 2)
                issues = check_clip_copy_grounding(
                    clean_title,
                    item.post,
                    start_sec,
                    end_sec,
                    utterances,
                    allowed_names=allowed_names,
                )
                if issues and not allow_ungrounded:
                    raise CodedValueError(
                        f"proposal {item.id!r} has grounding issues: "
                        + "; ".join(i.message for i in issues),
                        code="ungrounded_proposal",
                    )
                accepted_item = item.model_copy(
                    update={
                        "title": clean_title,
                        "start_sec": start_sec,
                        "end_sec": end_sec,
                        "clock": f"{format_clock(start_sec)}-{format_clock(end_sec)}",
                        "status": "accepted",
                        "decided_at": now,
                        "grounding_issues": issues,
                        "grounded": len(issues) == 0,
                    }
                )
                accepted.append(item.id)
                accepted_clips.append(accepted_item)
                newly_accepted_targets.add(item.clip_id)
                next_clips.append(accepted_item)
            elif item.id in reject_set:
                rejected.append(item.id)
                next_clips.append(item.model_copy(update={"status": "rejected", "decided_at": now}))
            else:
                next_clips.append(item)
        if newly_accepted_targets:
            next_clips = [
                c.model_copy(update={"status": "rejected", "decided_at": now})
                if (
                    c.clip_id in newly_accepted_targets
                    and c.status == "accepted"
                    and c.id not in accept_set
                )
                else c
                for c in next_clips
            ]
        return next_clips, accepted_clips, accepted, rejected

    def decide(
        self,
        *,
        accept_ids: Sequence[str] = (),
        reject_ids: Sequence[str] = (),
        allow_ungrounded: bool = False,
    ) -> GroundedCopyDecideResult:
        """Accept or reject pending proposals without overwriting pinned feed text."""
        accept_set = {i.strip() for i in accept_ids if i and i.strip()}
        reject_set = {i.strip() for i in reject_ids if i and i.strip()}
        overlap = accept_set & reject_set
        if overlap:
            raise CodedValueError(
                f"cannot both accept and reject ids: {sorted(overlap)}",
                code="conflicting_decision",
            )
        if not accept_set and not reject_set:
            raise CodedValueError(
                "pass at least one id in accept_ids or reject_ids",
                code="empty_decision",
            )

        with operation(project_ref(self.ws.project)):
            self.ws.reload()
            utterances = self._utterances()
            duration_sec = self._duration_sec(utterances)
            allowed_names = self._allowed_names()
            clips_by_id = {c.id: c for c in self.ws.project.social_clip_candidates}
            now = _now_iso()
            accepted_clips: list[ClipCopyProposal] = []
            accepted_ids: list[str] = []
            rejected_ids: list[str] = []

            def _decide(doc: GroundedCopyDocument) -> GroundedCopyDocument:
                accepted_clips.clear()
                accepted_ids.clear()
                rejected_ids.clear()
                known_ids = {n.id for n in doc.show_notes} | {c.id for c in doc.clip_copy}
                missing = sorted((accept_set | reject_set) - known_ids)
                if missing:
                    raise CodedValueError(
                        f"unknown proposal id(s): {missing}",
                        code="proposal_not_found",
                    )
                next_notes, note_acc, note_rej = self._decide_show_notes(
                    bullets_where_they_play(self.ws.project, doc.show_notes),
                    accept_set=accept_set,
                    reject_set=reject_set,
                    utterances=utterances,
                    duration_sec=duration_sec,
                    allowed_names=allowed_names,
                    allow_ungrounded=allow_ungrounded,
                    now=now,
                )
                next_clips, clip_objs, clip_acc, clip_rej = self._decide_clip_copy(
                    doc.clip_copy,
                    accept_set=accept_set,
                    reject_set=reject_set,
                    clips_by_id=clips_by_id,
                    utterances=utterances,
                    allowed_names=allowed_names,
                    allow_ungrounded=allow_ungrounded,
                    now=now,
                )
                accepted_ids.extend(note_acc)
                accepted_ids.extend(clip_acc)
                rejected_ids.extend(note_rej)
                rejected_ids.extend(clip_rej)
                accepted_clips.extend(clip_objs)
                return GroundedCopyDocument(show_notes=next_notes, clip_copy=next_clips)

            mutate_grounded_copy(self.ws.project.workspace_path(), _decide)

            if accepted_clips:
                from podcast_mcp.services.document_sync import submit_host_command_result

                for accepted in accepted_clips:
                    clip = clips_by_id.get(accepted.clip_id)
                    if (
                        clip is not None
                        and clip.approved
                        and accepted.title
                        and clip.title_suggestion != accepted.title
                    ):
                        submit_host_command_result(
                            str(self.ws.project.workspace_path()),
                            "UpdateSocialClipDetails",
                            {"id": accepted.clip_id, "title": accepted.title},
                        )
                self.ws.reload()

            feed_view = FeedService(self.ws).read()
            pins = self.ws.project.feed.pins
            return {
                "accepted_ids": accepted_ids,
                "rejected_ids": rejected_ids,
                "notes_pinned": NOTES_KEY in pins,
                "intro_pinned": INTRO_KEY in pins,
                "feed_notes_html": feed_view.notes_html,
            }
