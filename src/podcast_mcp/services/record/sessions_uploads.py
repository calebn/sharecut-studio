"""Where one participant's audio uploads stand in a record session's list."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from podcast_mcp.edits.session_suggestions import session_suggestion_for
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.landing_math import record_source_prefix
from podcast_mcp.services.record.recovery_results import RecoveryStatus


def landed_segments_in_project(
    project: EpisodeProject, session_id: str, participant_id: str
) -> set[tuple[int, int]]:
    """``(take_index, segment_index)`` pairs present as clips or staged takes for this participant."""
    prefix = record_source_prefix(session_id)
    pat = re.compile(rf"^(\d+)-{re.escape(participant_id)}-(\d+)(?:-|$)")
    found: set[tuple[int, int]] = set()
    for clip in project.clips:
        src = clip.source_id or ""
        if src.startswith(prefix) and (match := pat.match(src[len(prefix) :])):
            found.add((int(match.group(1)), int(match.group(2))))
    suggestion = session_suggestion_for(project, session_id)
    if suggestion is not None:
        for staged in suggestion.takes:
            src = staged.source_id or ""
            if src.startswith(prefix) and (match := pat.match(src[len(prefix) :])):
                found.add((int(match.group(1)), int(match.group(2))))
    return found


@dataclass
class UploadRowSet:
    land_failed: set[tuple[int, int]] = field(default_factory=set)
    sending: set[tuple[int, int]] = field(default_factory=set)
    landed: set[tuple[int, int]] = field(default_factory=set)
    have_max_by_take: dict[int, int] = field(default_factory=dict)
    held: set[tuple[int, int]] = field(default_factory=set)
    conflict_reason: str | None = None


def classify_upload_rows(rows: Sequence[Mapping[str, Any]]) -> UploadRowSet:
    """Sort one participant's upload rows into failed, sending, landed and held segments.

    A held row (a guest inbox file that has not landed) is only counted as held, though it still
    raises the take's segment count.
    """
    out = UploadRowSet()
    for seg in rows:
        take_idx = int(seg["take_index"])
        seg_idx = int(seg["segment_index"])
        out.have_max_by_take[take_idx] = max(out.have_max_by_take.get(take_idx, -1), seg_idx)
        if seg.get("held"):
            out.held.add((take_idx, seg_idx))
            continue
        if seg.get("land_failed"):
            out.land_failed.add((take_idx, seg_idx))
            if out.conflict_reason is None and seg.get("land_conflict_reason"):
                out.conflict_reason = str(seg["land_conflict_reason"])
        elif seg.get("landed"):
            out.landed.add((take_idx, seg_idx))
        elif seg.get("file_ack") or seg.get("acked_parts"):
            out.sending.add((take_idx, seg_idx))
    return out


@dataclass
class TakeLists:
    landed: list[int] = field(default_factory=list)
    land_failed: list[int] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)
    sending: list[int] = field(default_factory=list)
    not_recorded: list[int] = field(default_factory=list)
    undone: list[int] = field(default_factory=list)


def sort_takes(
    rowset: UploadRowSet,
    landed_segs: set[tuple[int, int]],
    consented: Sequence[int],
    owed: Mapping[int, int],
    reported_none: set[int],
    undone: Collection[int] = (),
    excluded: Collection[tuple[int, int]] = (),
) -> TakeLists:
    """Put each of one participant's takes in its list.

    ``owed`` is how many segments each consented take is expected to have, ``reported_none``
    the takes the device said it opened no segment for, ``undone`` the takes that landed and left
    the project since, by Undo or an older version. Such a
    take is missing too when a segment of it never arrived. A take with a held segment is missing,
    consented or not.
    """
    out = TakeLists()
    failed = {t for t, _ in rowset.land_failed}
    sending = {t for t, _ in rowset.sending}
    held = {t for t, _ in rowset.held}
    for take in sorted(set(consented) | {t for t, _ in landed_segs} | failed | sending | held):
        have = {s for t, s in landed_segs if t == take}
        count = owed.get(take, 0)
        have_audio = bool(have)
        have.update(s for t, s in excluded if t == take)
        if take in failed or take in sending:
            (out.land_failed if take in failed else out.sending).append(take)
            if take in consented or take in held:
                out.missing.append(take)
        elif take in held:
            out.missing.append(take)
        elif take in undone:
            out.undone.append(take)
            if any(seg not in have for seg in range(count)):
                out.missing.append(take)
        elif count > 0:
            complete = all(seg in have for seg in range(count))
            if complete and not have_audio:
                out.not_recorded.append(take)
            else:
                (out.landed if complete else out.missing).append(take)
        elif have:
            out.landed.append(take)
        elif take in reported_none:
            # It may have recorded elsewhere, so the link stays offered.
            out.not_recorded.append(take)
    return out


def recovery_status(
    land_failed_takes: list[int],
    sending_takes: list[int],
    missing_takes: list[int],
    undone_takes: list[int],
    not_recorded_takes: list[int],
) -> RecoveryStatus:
    """Pick the worst state across a participant's takes."""
    if land_failed_takes:
        return "needs_attention"
    if sending_takes:
        return "sending"
    if missing_takes:
        return "incomplete"
    if undone_takes:
        return "undone"
    if not_recorded_takes:
        return "not_recorded"
    return "received"
