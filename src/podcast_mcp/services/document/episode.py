from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path

from podcast_mcp.edits.align_accept_status import ALIGN_GATE
from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.edits.handed_restore import follow_dragged_clips
from podcast_mcp.edits.handed_words import hand_words_on
from podcast_mcp.edits.track_removal import drop_track, forget_speech_suggestions
from podcast_mcp.edits.track_roles import take_back_the_mix
from podcast_mcp.engines.alignment_key import ingest_pins_kept
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone_pool import schedule_room_tone_pool
from podcast_mcp.engines.stale_audio_streams import stale_stream_files, stale_stream_lines
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.engines.track_media import (
    apply_full_span_media_asset,
    refresh_timeline_duration,
)
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.models import (
    FADER_MAX_DB,
    FADER_MIN_DB,
    PROJECT_NAME_MAX_CHARS,
    RECORD_SESSION_NAME_MAX_CHARS,
    EpisodeProject,
    Track,
    TrackRole,
)
from podcast_mcp.models.video import camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.episode_results import (
    EmptyTrackAddedResult,
    EpisodeSummary,
    ProjectRenamedResult,
    RecordSessionRenamedResult,
    StaleAudioStreams,
    StaleEpisodeSummary,
    StaleStreamFile,
    StreamsCurrentResult,
    TrackMediaSetResult,
    TrackMetaResult,
    TrackMuteResult,
    TrackRemovedResult,
    TrackReorderedResult,
    TrackVolumeResult,
)
from podcast_mcp.services.document.media_import import (
    refuse_reserved_name,
    rollback_uncommitted_raw_files,
    stage_external_audio_for_commit,
)
from podcast_mcp.services.document.speaker_rename import follow_speaker_rename, rename_split_lane
from podcast_mcp.services.media import (
    compare_new_audio,
    new_audio_distance,
    prepare_new_track,
    reserved_raw_paths,
    schedule_track_waveforms,
)
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.plain_text import is_hidden_char, trim_name
from podcast_mcp.util.project_state import project_file_revision
from podcast_mcp.util.text import is_utf8
from podcast_mcp.util.tracks import unknown_track
from podcast_mcp.util.workspace_admission import operation, project_ref


def _clean_project_name(name: str) -> str:
    cleaned = trim_name(name)
    if not cleaned:
        raise CodedValueError("project name must not be empty", code="invalid_project_name")
    if len(cleaned) > PROJECT_NAME_MAX_CHARS:
        raise CodedValueError(
            f"project name must be at most {PROJECT_NAME_MAX_CHARS} characters",
            code="invalid_project_name",
        )
    if any(is_hidden_char(char) for char in cleaned):
        raise CodedValueError(
            "project name must not contain control or invisible formatting characters",
            code="invalid_project_name",
        )
    return cleaned


def _clean_session_name(name: str) -> str | None:
    """The trimmed session name; None (back to the default heading) when nothing is left."""
    cleaned = trim_name(name)
    if len(cleaned) > RECORD_SESSION_NAME_MAX_CHARS:
        raise CodedValueError(
            f"session name must be at most {RECORD_SESSION_NAME_MAX_CHARS} characters",
            code="invalid_session_name",
        )
    if any(is_hidden_char(char) for char in cleaned):
        raise CodedValueError(
            "session name must not contain control or invisible formatting characters",
            code="invalid_session_name",
        )
    return cleaned or None


class TrackNamesChangedError(CodedError, ValueError):
    """The track got another name after the one an edit was based on."""

    code = "track_names_changed"


def _require_names_seen(
    track: Track, names: Mapping[str, str | None], seen: Mapping[str, str | None]
) -> None:
    for field, name in names.items():
        now, was = _one_line(getattr(track, field)) or "", seen.get(field)
        if name is None or was is None or now in (_one_line(was), name):
            continue
        raise TrackNamesChangedError(
            "This track was renamed after you started editing, so your name wasn't saved. "
            "Look at the newer name, then rename it again if you still want to."
        )


def _refuse_taken_id(project: EpisodeProject, track_id: str) -> None:
    if project.track_by_id(track_id) is not None:
        raise CodedValueError(
            f"track already exists: {track_id}. Add this one under another id, or use Replace "
            "audio in Studio (track_set_media for an assistant) to change the track's file.",
            code="track_exists",
        )


def _one_line(name: str | None) -> str | None:
    """A track's name as it is shown and exported: no line breaks, and no spaces around it."""
    return None if name is None else " ".join(name.split())


def _validate_track_names(*, label: str | None, speaker: str | None) -> None:
    for field, value in (("track label", label), ("speaker name", speaker)):
        if value is not None and not is_utf8(value):
            raise CodedValueError(
                f"The {field} contains a character that cannot be saved. "
                f"Re-enter the {field} and try again.",
                code="invalid_request",
            )


def _refuse_followed(project: EpisodeProject, track_id: str) -> None:
    """A camera shows where it was by the clips of its track, so it can't lose that track."""
    names = [
        camera_name(camera, project.timeline.cameras)
        for camera in project.timeline.cameras
        if camera.follows_track_id == track_id
    ]
    if not names:
        return
    one = len(names) == 1
    raise CodedValueError(
        f"{'The camera' if one else 'The cameras'} {', '.join(names)} "
        f"{'follows' if one else 'follow'} this track. In Cameras, pick another track under "
        f"Follows or remove {'it' if one else 'them'}, then delete the track.",
        code="track_followed_by_camera",
    )


class EpisodeService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def rename_project(self, name: str) -> ProjectRenamedResult:
        """Set the project's display name; the folder and files keep their names."""
        cleaned = _clean_project_name(name)

        def mutate(p: EpisodeProject) -> None:
            p.meta.name = cleaned

        self.ws.mutate(
            "before rename project",
            "after rename project",
            mutate,
            operation="rename_project",
            params={"name": cleaned},
        )
        return ProjectRenamedResult(name=self.ws.project.meta.name)

    def set_record_session_name(self, session_id: str, name: str) -> RecordSessionRenamedResult:
        """Name a landed record session, or clear its name with an empty one."""
        cleaned = _clean_session_name(name)
        if not any(
            row.session_id == session_id for row in self.ws.project.editorial.record_sessions
        ):
            raise CodedValueError(
                f"no landed record session: {session_id}", code="record_session_unknown"
            )

        def mutate(p: EpisodeProject) -> None:
            for row in p.editorial.record_sessions:
                if row.session_id == session_id:
                    row.name = cleaned

        self.ws.mutate(
            "before rename session",
            "after rename session",
            mutate,
            operation="rename_session",
            params={"session_id": session_id, "name": cleaned},
        )
        return RecordSessionRenamedResult(session_id=session_id, name=cleaned)

    def add_track(
        self,
        track_id: str,
        file_path: str,
        *,
        role: str = "dialogue",
        speaker: str | None = None,
        label: str | None = None,
    ) -> str:
        track_id = slug_track_id(track_id)
        _refuse_taken_id(self.ws.project, track_id)
        _validate_track_names(label=label, speaker=speaker)
        label, speaker = _one_line(label), _one_line(speaker)
        with operation(project_ref(self.ws.project)):
            audio, store, media, copied, note = stage_external_audio_for_commit(
                Path(self.ws.project.workspace_dir),
                file_path,
                reserved_raw_paths(self.ws.project),
            )
            rev_before = project_file_revision(self.ws.project)

            def mutate(p: EpisodeProject) -> None:
                _refuse_taken_id(p, track_id)
                if copied:
                    refuse_reserved_name(p, store)
                track = Track(
                    id=track_id,
                    label=label or track_id,
                    role=TrackRole(role),
                    speaker=speaker or track_id,
                )
                p.tracks.append(track)
                apply_full_span_media_asset(p, track, media)
                record_invalidation(p, track_ids=[track_id], reason="other")

            from podcast_mcp.services.document_sync import (
                SystemHistorySpec,
                submit_system_mutation,
            )

            try:
                submit_system_mutation(
                    self.ws,
                    f"add track {track_id}",
                    mutate,
                    mode="mutate",
                    client_id="system:episode",
                    projection="full",
                    history=SystemHistorySpec(
                        before=f"before add track {track_id}",
                        after=f"after add track {track_id}",
                        operation="add_track",
                        params={"track_id": track_id, "file_path": store},
                    ),
                )
            except BaseException:
                if copied:
                    rollback_uncommitted_raw_files(self.ws.project, rev_before, [audio])
                raise
            prepare_new_track(self.ws, track_id)
            return f"Added track {track_id}. {note}" if note else f"Added track {track_id}"

    def add_empty_track(
        self,
        track_id: str,
        *,
        role: str = "dialogue",
        speaker: str | None = None,
        label: str | None = None,
    ) -> EmptyTrackAddedResult:
        track_id = slug_track_id(track_id)
        _refuse_taken_id(self.ws.project, track_id)
        _validate_track_names(label=label, speaker=speaker)
        label, speaker = _one_line(label), _one_line(speaker)

        def mutate(p: EpisodeProject) -> None:
            p.tracks.append(
                Track(
                    id=track_id,
                    label=label or track_id,
                    role=TrackRole(role),
                    speaker=speaker or track_id,
                    media=None,
                )
            )

        self.ws.mutate(
            f"before add empty track {track_id}",
            f"after add empty track {track_id}",
            mutate,
            operation="add_empty_track",
            params={"track_id": track_id},
        )
        return EmptyTrackAddedResult(track_id=track_id, label=label or track_id, role=role)

    def set_track_media(self, track_id: str, file_path: str) -> TrackMediaSetResult:
        """Replace the media backing ``track_id`` and route the commit through ``submit_system``."""
        return self._apply_set_track_media(track_id, file_path, dispatch_system=True)

    def set_track_media_dispatched(self, track_id: str, file_path: str) -> TrackMediaSetResult:
        """Replace track media inside an active ``DocumentSyncService.submit`` transaction."""
        return self._apply_set_track_media(track_id, file_path, dispatch_system=False)

    def _apply_set_track_media(
        self, track_id: str, file_path: str, *, dispatch_system: bool
    ) -> TrackMediaSetResult:
        if self.ws.project.track_by_id(track_id) is None:
            raise unknown_track(track_id)
        with operation(project_ref(self.ws.project)):
            audio, store, media, copied, note = stage_external_audio_for_commit(
                Path(self.ws.project.workspace_dir),
                file_path,
                reserved_raw_paths(self.ws.project),
                locked=not dispatch_system,
            )
            rev_before = project_file_revision(self.ws.project)
            out_of_sync: list[str] = []

            def mutate(p: EpisodeProject) -> None:
                track = p.track_by_id(track_id)
                if track is None:
                    raise unknown_track(track_id)
                if copied:
                    refuse_reserved_name(p, store)
                later = new_audio_distance(p, track_id, audio)
                out_of_sync[:] = replace_track_audio(p, track, media, later_sec=later)
                record_invalidation(p, track_ids=[track_id], reason="other")

            try:
                compare_new_audio(self.ws.project, track_id, audio)
                if dispatch_system:
                    from podcast_mcp.services.document_sync import (
                        SystemHistorySpec,
                        submit_system_mutation,
                    )

                    submit_system_mutation(
                        self.ws,
                        f"set track media {track_id}",
                        mutate,
                        mode="mutate",
                        client_id="system:episode",
                        projection="full",
                        history=SystemHistorySpec(
                            before=f"before set track media {track_id}",
                            after=f"after set track media {track_id}",
                            operation="set_track_media",
                            params={"track_id": track_id, "file_path": store},
                        ),
                    )
                else:
                    self.ws.mutate(
                        f"before set track media {track_id}",
                        f"after set track media {track_id}",
                        mutate,
                        operation="set_track_media",
                        params={"track_id": track_id, "file_path": store},
                    )
            except BaseException:
                if copied:
                    rollback_uncommitted_raw_files(self.ws.project, rev_before, [audio])
                raise
            track = self.ws.project.track_by_id(track_id)
            assert track is not None and track.media is not None
            schedule_track_waveforms(self.ws.project, track, defaults=self.ws.effective_config())
            if track.role == TrackRole.DIALOGUE:
                schedule_room_tone_pool(self.ws.project, track_id)
            return TrackMediaSetResult(
                track_id=track_id,
                media_path=track.media.path,
                duration_sec=track.media.duration_sec,
                note=note,
                cameras_to_sync=out_of_sync,
            )

    def set_track_meta(
        self,
        track_id: str,
        *,
        label: str | None = None,
        role: str | None = None,
        speaker: str | None = None,
        expected: Mapping[str, str | None] | None = None,
    ) -> TrackMetaResult:
        if self.ws.project.track_by_id(track_id) is None:
            raise unknown_track(track_id)
        if label is None and role is None and speaker is None:
            raise CodedValueError(
                "set_track_meta requires at least one of label, role, speaker",
                code="missing_argument",
            )
        _validate_track_names(label=label, speaker=speaker)
        label, speaker = _one_line(label), _one_line(speaker)

        def mutate(p: EpisodeProject) -> None:
            track = p.track_by_id(track_id)
            if track is None:
                raise unknown_track(track_id)
            _require_names_seen(track, {"label": label, "speaker": speaker}, expected or {})
            ALIGN_GATE.restamp(p)
            with ingest_pins_kept(p):
                if label is not None:
                    track.label = label
                if role is not None:
                    was, track.role = track.role, TrackRole(role)
                    if TrackRole.DIALOGUE in {was, track.role} and was is not track.role:
                        if was is TrackRole.DIALOGUE:
                            forget_speech_suggestions(p, track_id)
                        else:
                            take_back_the_mix(p, track)
                if speaker is not None:
                    before, track.speaker = track.speaker, speaker
                    if label is None:
                        rename_split_lane(p, track, before)
                    follow_speaker_rename(p, track_id, before)
            if speaker is not None and p.combined_transcript is not None and not p.transcripts:
                for utterance in p.combined_transcript.utterances:
                    if utterance.track_id == track_id:
                        utterance.speaker = speaker or track_id

        self.ws.mutate(
            f"before set track meta {track_id}",
            f"after set track meta {track_id}",
            mutate,
            operation="set_track_meta",
            params={"track_id": track_id, "label": label, "role": role, "speaker": speaker},
        )
        track = self.ws.project.track_by_id(track_id)
        assert track is not None
        return TrackMetaResult(
            track_id=track_id,
            label=track.label,
            role=track.role.value if hasattr(track.role, "value") else str(track.role),
            speaker=track.speaker,
        )

    def set_track_volume(self, track_id: str, fader_db: float) -> TrackVolumeResult:
        """Set a track's saved volume: the mix plays it at ``gain_db + fader_db``."""
        if self.ws.project.track_by_id(track_id) is None:
            raise unknown_track(track_id)
        value = float(fader_db)
        if not math.isfinite(value) or not FADER_MIN_DB <= value <= FADER_MAX_DB:
            raise CodedValueError(
                f"fader_db must be between {FADER_MIN_DB:g} and {FADER_MAX_DB:g} dB, got {fader_db}",
                code="out_of_range",
            )
        value = round(value, 2)

        def mutate(p: EpisodeProject) -> None:
            track = p.track_by_id(track_id)
            if track is None:
                raise unknown_track(track_id)
            track.fader_db = value

        self.ws.mutate(
            f"before set track volume {track_id}",
            f"after set track volume {track_id}",
            mutate,
            operation="set_track_volume",
            params={"track_id": track_id, "fader_db": value},
        )
        track = self.ws.project.track_by_id(track_id)
        assert track is not None
        return TrackVolumeResult(
            track_id=track_id,
            fader_db=track.fader_db,
            output_gain_db=track.output_gain_db,
        )

    def set_track_mute(
        self, track_id: str, muted: bool, more: Sequence[str] = ()
    ) -> TrackMuteResult:
        """Set a track's saved mix mute: the mix, play and bounce leave it out.

        The track stays on the timeline, so edits, stems and analysis cover it. *more* tracks
        are set the same way, in one undo step.
        """
        ids = list(dict.fromkeys([track_id, *more]))

        def mutate(p: EpisodeProject) -> None:
            for tid in ids:
                track = p.track_by_id(tid)
                if track is None:
                    raise unknown_track(tid)
                track.muted = bool(muted)

        for tid in ids:
            if self.ws.project.track_by_id(tid) is None:
                raise unknown_track(tid)
        verb = "mute" if muted else "unmute"
        what = f"track {track_id}" if len(ids) == 1 else f"{len(ids)} tracks"
        self.ws.mutate(
            f"before {verb} {what}",
            f"after {verb} {what}",
            mutate,
            operation="set_track_mute",
            params={
                "track_id": track_id,
                "muted": bool(muted),
                **({"track_ids": ids} if len(ids) > 1 else {}),
            },
        )
        track = self.ws.project.track_by_id(track_id)
        assert track is not None
        return TrackMuteResult(track_id=track_id, muted=track.muted)

    def remove_track(self, track_id: str) -> TrackRemovedResult:
        track = self.ws.project.track_by_id(track_id)
        if track is None:
            raise unknown_track(track_id)
        _refuse_followed(self.ws.project, track_id)
        label = track.label or None

        def mutate(p: EpisodeProject) -> None:
            kept = follow_dragged_clips(p, track_id)
            handed = hand_words_on(p, track_id)
            drop_track(p, track_id, kept=kept)
            archive_unplayed_words(p, handed)
            refresh_timeline_duration(p)
            record_invalidation(p, track_ids=[track_id], reason="other")

        self.ws.mutate(
            f"before remove track {track_id}",
            f"after remove track {track_id}",
            mutate,
            operation="remove_track",
            params={"track_id": track_id, **({"track_label": label} if label else {})},
        )
        return TrackRemovedResult(track_id=track_id, removed=True)

    def summary(self) -> EpisodeSummary:
        """Compact project overview for ``podcast info`` (default output).

        ``podcast info`` used to dump the whole project JSON (2+ MB on a real
        episode) with nothing to orient an agent; this is what it prints by
        default now, with ``--json`` still available for the full dump.
        """
        p = self.ws.project
        base = EpisodeSummary(
            name=p.name,
            duration_sec=p.timeline.duration_sec,
            tracks=[t.id for t in p.tracks],
            clip_count=len(p.timeline.clips),
            pending_edits=sum(1 for d in p.edit_decisions if d.review_required),
            chapters=len(p.editorial.chapters),
            applied_edits=len(p.editorial.edit_log),
            reconciliation_stale=p.render.reconciliation_stale,
            agent_review=p.meta.agent_review,
        )
        found = stale_stream_files(p)
        if not found:
            return base
        return StaleEpisodeSummary(
            **base.model_dump(),
            stale_audio_streams=StaleAudioStreams(
                files=[
                    StaleStreamFile(
                        path=f.path,
                        tracks=list(f.track_ids),
                        audio_streams=f.audio_streams,
                        old_pick=f.old_pick,
                    )
                    for f in found
                ],
                rerun=stale_stream_lines(p, found)[0],
            ),
        )

    def mark_streams_current(self) -> StreamsCurrentResult:
        """Record that the user re-ran the steps listed for stale multi-stream media."""
        with self.ws.transaction() as p:
            p.meta.analysis_reads_first_audio_stream = True
            self.ws.save()
        return StreamsCurrentResult(analysis_reads_first_audio_stream=True)

    def reorder_track(self, track_id: str, index: int) -> TrackReorderedResult:
        """Move ``track_id`` to 0-based position ``index`` in ``timeline.tracks``."""
        if self.ws.project.track_by_id(track_id) is None:
            raise unknown_track(track_id)

        def mutate(p: EpisodeProject) -> None:
            tracks = list(p.tracks)
            current = next(i for i, t in enumerate(tracks) if t.id == track_id)
            track = tracks.pop(current)
            dest = max(0, min(int(index), len(tracks)))
            tracks.insert(dest, track)
            p.tracks = tracks

        self.ws.mutate(
            f"before reorder track {track_id}",
            f"after reorder track {track_id}",
            mutate,
            operation="reorder_track",
            params={"track_id": track_id, "index": index},
        )
        order = [t.id for t in self.ws.project.tracks]
        return TrackReorderedResult(
            track_id=track_id,
            index=order.index(track_id),
            track_ids=order,
        )
