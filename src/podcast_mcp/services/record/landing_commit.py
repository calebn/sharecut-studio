"""Place the copied media in the project, commit it and settle the upload rows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from podcast_mcp.edits.comments import CommentContext, add_comment
from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.edits.session_suggestions import (
    session_suggestion_for,
)
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.engines.track_media import refresh_timeline_duration
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.media import schedule_track_waveforms
from podcast_mcp.services.record.landing_copy import LandingCopy
from podcast_mcp.services.record.landing_deferred import LandingDeferred
from podcast_mcp.services.record.landing_edits import (
    comment_places,
    follow_edits,
)
from podcast_mcp.services.record.landing_errors import (
    InsertAnchorTakenError,
    SessionSuggestionClosedError,
)
from podcast_mcp.services.record.landing_marks import _log_superseded
from podcast_mcp.services.record.landing_math import (
    session_landed_before,
)
from podcast_mcp.services.record.landing_place import (
    add_recovered_keeper,
    closed_message,
    number_session,
    place_keeper,
    remove_replaced_clips,
    stage_keeper,
    track_for,
)
from podcast_mcp.services.record.landing_plan import (
    LandWrite,
    PlacedMedia,
)
from podcast_mcp.services.record.landing_results import (
    LandMutation,
    LandResult,
)
from podcast_mcp.services.record.landing_rollback import (
    capture_prior,
)
from podcast_mcp.services.record.landing_room_tone import (
    session_bed_asks,
)
from podcast_mcp.services.record.landing_room_tone_beds import (
    hold_raced_beds,
    stage_bed,
)
from podcast_mcp.services.record.landing_spans import (
    ArrivedFile,
    detect_partial_conflict,
)
from podcast_mcp.services.record.landing_start import (
    open_start_gap,
)
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.record.mutation import submit_record_mutation
from podcast_mcp.services.record.recovery_results import (
    CONFLICT_PARTIAL_ALREADY_PLACED,
)
from podcast_mcp.services.record.track_match import TrackMatch
from podcast_mcp.services.record.video_audio_files import (
    follow_landed_audio,
    settle_cameras,
    shown_in_auto,
)

AlignFn = Callable[[EpisodeProject], None]


def _land_live_comments(
    project: EpisodeProject,
    rows: list[LiveCommentRow],
    places: Sequence[float],
) -> list[dict[str, Any]]:
    landed: list[dict[str, Any]] = []
    for row, timeline_s in zip(rows, places, strict=True):
        take = int(row["take_index"])
        cid = str(row["comment_id"])
        who = str(row["author"])
        existing = next((item for item in project.comments if item.id == cid), None)
        if existing is not None and existing.author != who:
            continue
        comment = add_comment(
            project,
            body=str(row["body"]),
            author=who,
            timeline_start=timeline_s,
            context=CommentContext(comment_id=cid),
        )
        if row.get("visibility") == "hosts":
            comment.visibility = "hosts"
        landed.append(
            {
                "id": comment.id,
                "body": comment.body,
                "author": comment.author,
                "take_index": take,
                "recording_ms": int(row["recording_ms"]),
                "timeline_start": comment.timeline_start,
            }
        )
    return landed


class LandingCommit(LandingCopy, LandingDeferred):
    def _place_land(
        self, project: EpisodeProject, write: LandWrite, align: AlignFn | None
    ) -> LandMutation:
        # ``mutate`` runs on the project it re-reads under the cross-process
        # project lock. It can be newer than the copy the land was planned from when a
        # non-land writer (edit, share, comment) committed meanwhile. Land and
        # discard are serialized by the session land lock, other writers are not.
        # Everything written here is re-derived from ``project`` (track ids included, below):
        # ``_copied_raw_matches``, the source/clip/track upserts, and
        # ``_land_live_comments``, which upserts by id. The earlier inputs come from
        # the record session store (``snap`` offsets, ``fallback``) or only widen what
        # is re-applied (the room-tone set from ``room_tone_missing``).
        # Re-registering a bed is an idempotent upsert, so a stale planning read
        # cannot drop or corrupt newer project state.
        inputs, staged = write.inputs, write.scope.staged
        snap = inputs.snap
        landed_before = session_landed_before(project, self.session_id)
        initial_clip_ids = {c.id for c in project.clips}
        placed = PlacedMedia()
        # Tracks are decided again on the project read under the lock (and the host's choices
        # as they are now), so an assign made while the files were copying is honoured and a
        # person's later takes follow the ones already staged. The checks after this use it too.
        matches = self._plan = self._track_matches(project, snap)
        usable = [item for item in write.copies.keepers if self._usable_copy(project, item)]
        edits = self._edits_since_landing(project, inputs, usable)
        follow_edits(usable, edits)
        comments_at = comment_places(write.comments, inputs.offsets, edits)
        shifted = (
            open_start_gap(
                project,
                self.session_id,
                usable,
                defaults=self.workspace.effective_config(),
                keep_comment_ids=self._own_comment_ids(snap),
            )
            if inputs.at_start
            else []
        )
        placed.touched.update(shifted)
        shown = shown_in_auto(project)
        for item in usable:
            track_id, item["label"] = track_for(matches, item)
            if staged:
                stage_keeper(
                    project,
                    item,
                    placed,
                    track_id=track_id,
                    session_id=self.session_id,
                    target=snap.target,
                    landed_before=landed_before,
                    history_params=write.history_params,
                    refuse_anchor=self._refuse_taken_anchor,
                )
                continue
            self._place_or_skip(
                project, item, placed, write, track_id=track_id, initial_clip_ids=initial_clip_ids
            )
        placed.touched |= self._place_room_tone_beds(
            project,
            write.copies.room_tone,
            matches,
            placed.accepted,
            write.skips.raced_beds,
            staged=staged,
        )
        if placed.clips:
            number = number_session(project, self.session_id, snap.target)
            first = not landed_before
            write.history_params.update(session_number=number, session_first=first)
            refresh_timeline_duration(project)
            if placed.touched:
                record_invalidation(project, track_ids=sorted(placed.touched), reason="other")
            if write.align_fallback and align is not None:
                align(project)
        elif placed.touched:
            record_invalidation(project, track_ids=sorted(placed.touched), reason="other")
        if usable:
            followed = follow_landed_audio(project, self._upload, self.session_id, snap.takes)
            settle_cameras(project, shown, followed)
        if staged:
            held = self._hold_comments(project, write.comments, inputs.offsets, inputs.anchor_s)
            return {
                "clips": [],
                "comments": [],
                "accepted": placed.accepted,
                "staged": placed.staged,
                "staged_comments": held,
            }
        landed_comments = _land_live_comments(project, write.comments, comments_at)
        return {
            "clips": placed.clips,
            "comments": landed_comments,
            "accepted": placed.accepted,
            "staged": [],
        }

    def _place_or_skip(
        self,
        project: EpisodeProject,
        item: dict[str, Any],
        placed: PlacedMedia,
        write: LandWrite,
        *,
        track_id: str,
        initial_clip_ids: set[str],
    ) -> None:
        conflict = detect_partial_conflict(
            project,
            ArrivedFile(
                session_id=self.session_id,
                take_index=int(item["take_index"]),
                participant_id=str(item["participant_id"]),
                source_id=str(item["source_id"]),
                same_bytes=bool(item.get("same_bytes")),
                was_land_failed=bool(item.get("was_land_failed")),
                duration_s=float(item["duration_s"]),
                spans_for=item["spans_for"],
            ),
            target_track_id=track_id,
            existing_clip_ids=initial_clip_ids,
        )
        if conflict == "duplicate":
            write.skips.duplicates.append(item)
            return
        if conflict == "partial_already_placed" and write.conflict_mode == "skip":
            write.skips.conflicts.append(item)
            return
        if write.conflict_mode == "add" and (
            conflict == "partial_already_placed" or write.scope.bypass_closed_staged
        ):
            add_recovered_keeper(project, item, placed, track_id=track_id)
            return
        replaced_rels: set[str] = set()
        if write.conflict_mode == "replace":
            replaced_rels = remove_replaced_clips(
                project,
                item,
                placed,
                session_id=self.session_id,
                initial_clip_ids=initial_clip_ids,
            )
        place_keeper(project, item, placed, track_id=track_id, replaced_rels=replaced_rels)

    def _place_room_tone_beds(
        self,
        project: EpisodeProject,
        items: Sequence[dict[str, Any]],
        matches: Mapping[str, TrackMatch],
        accepted: list[dict[str, Any]],
        raced: list[dict[str, Any]],
        *,
        staged: bool,
    ) -> set[str]:
        touched: set[str] = set()
        for item in items:
            if not self._copied_raw_matches(project, item):
                self._mark_copied_failed(item)
                continue
            if not self._ack_generation_current(item):
                _log_superseded(self.session_id, item)
                continue
            track_id, item["label"] = track_for(matches, item)
            if not staged and session_bed_asks(
                project, self._upload, track_id, self.session_id, item
            ):
                raced.append({**item, "track_id": track_id})
                continue
            rel = str(item["rel"])
            prior = capture_prior(
                project,
                track_id=track_id,
                source_id=room_tone_source_id(track_id),
                rel=rel,
                room_tone=True,
            )
            if staged:
                owner = session_suggestion_for(project, self.session_id)
                if owner is None:
                    continue
                if owner.status != "pending":
                    raise SessionSuggestionClosedError(closed_message(owner))
                stage_bed(owner, item, track_id, rel)
                accepted.append({**item, "prior": prior})
                continue
            place_room_tone(
                project,
                track_id=track_id,
                label=str(item["label"]),
                rel=rel,
                duration_s=float(item["duration_s"]),
                sample_rate=int(item["sample_rate"]),
                channels=int(item["channels"]),
            )
            touched.add(track_id)
            accepted.append({**item, "prior": prior})
        return touched

    def _commit_land(
        self,
        write: LandWrite,
        label: str,
        mutate: Callable[[EpisodeProject], LandMutation],
    ) -> tuple[LandMutation, set[tuple[str, int, int]]]:
        copies = write.copies
        with self.workspace.transaction():
            try:
                landed = submit_record_mutation(
                    self.workspace,
                    label,
                    mutate,
                    operation="record_land",
                    params=write.history_params,
                )
            except (SessionSuggestionClosedError, InsertAnchorTakenError):
                for item in copies.keepers + copies.room_tone:
                    self._discard_copy(item)
                raise
            except Exception:
                for item in copies.keepers + copies.room_tone:
                    self._mark_copied_failed(item)
                raise
            confirmed = self._settle_land(write, landed)
        return landed, confirmed

    def _settle_land(self, write: LandWrite, landed: LandMutation) -> set[tuple[str, int, int]]:
        skips = write.skips
        write.copies.asks.extend(
            hold_raced_beds(self._upload, self.session_id, skips.raced_beds, self._discard_copy)
        )
        for item in skips.duplicates:
            self._upload.mark_landed(
                session_id=self.session_id,
                take_index=int(item["take_index"]),
                participant_id=str(item["participant_id"]),
                segment_index=int(item["segment_index"]),
                expected_sha256=item.get("file_sha256"),
            )
        for item in skips.conflicts:
            self._discard_copy(item)
            self._upload.mark_land_failed(
                session_id=self.session_id,
                take_index=int(item["take_index"]),
                participant_id=str(item["participant_id"]),
                segment_index=int(item["segment_index"]),
                expected_sha256=item.get("file_sha256"),
                reason=CONFLICT_PARTIAL_ALREADY_PLACED,
            )
        confirmed: set[tuple[str, int, int]] = set()
        stale: list[dict[str, Any]] = []
        for item in landed["accepted"]:
            key = (
                str(item["participant_id"]),
                int(item["take_index"]),
                int(item["segment_index"]),
            )
            if self._mark_registered_landing(
                key[0],
                key[1],
                key[2],
                expected_sha256=item["file_sha256"],
                source_id=item.get("source_id"),
                verified=(
                    (write.workspace_dir / str(item["rel"])).resolve(),
                    item.get("raw_revision"),
                ),
            ):
                confirmed.add(key)
            elif not self._ack_generation_current(item):
                stale.append(item)
        if stale:
            self._rollback_or_defer(stale)
        return confirmed

    def _finish_land(
        self,
        write: LandWrite,
        landed: LandMutation,
        confirmed: set[tuple[str, int, int]],
    ) -> LandResult:
        from podcast_mcp.services.record.sessions import record_session_landed_origin_s

        inputs = write.inputs
        clips = [
            item
            for item in landed["clips"]
            if (str(item["participant_id"]), int(item["take_index"]), int(item["segment_index"]))
            in confirmed
        ]
        comments = list(landed["comments"])
        staged_takes = [
            item
            for item in landed["staged"]
            if (str(item["participant_id"]), int(item["take_index"]), int(item["segment_index"]))
            in confirmed
        ]
        self._comments.mark_landed(
            self.session_id,
            [str(row["id"]) for row in comments],
        )
        if (
            inputs.end_origin_s is not None
            and (clips or comments)
            and (not inputs.landed_before_planning or inputs.stored_origin_s is None)
        ):
            record_session_landed_origin_s(
                self.workspace.project, self.session_id, inputs.end_origin_s
            )
        for track_id in {str(item["track_id"]) for item in clips}:
            track = self.workspace.project.track_by_id(track_id)
            if track is not None and track.media is not None:
                schedule_track_waveforms(
                    self.workspace.project, track, defaults=self.workspace.effective_config()
                )

        return {
            "session_id": self.session_id,
            "clips": clips,
            "comments": comments,
            "staged": staged_takes,
            "align_fallback": write.align_fallback,
            "ingest_suggest": False,
            "drift_ms": write.copies.drift_ms,
            "drift": write.copies.drift,
            "deferred_rollbacks_pending": self._deferred_rollbacks_pending(),
            "room_tone_asks": write.copies.asks,
        }
