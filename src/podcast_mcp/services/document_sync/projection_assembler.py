"""ProjectView construction and dump."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.models import Track
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    AnalysisService,
    EditService,
    EffectTrackListResult,
    HistoryListResult,
    HistoryService,
    LaneRecordings,
    TimelineService,
    TranscriptService,
    deliver_outputs_empty,
    heard_project,
    map_pending_edits_to_timeline,
    program_view,
)
from podcast_mcp.services.document_sync.agent_review_notice import agent_review_changed
from podcast_mcp.services.document_sync.projection_domain import (
    combined_transcript_dict,
    comments_for_view,
    range_media_seal,
    split_for_track,
    split_lane_audio_sec,
    timeline_duration_sec,
)
from podcast_mcp.services.document_sync.projection_mapper import (
    map_applied_edits_to_timeline,
    map_edit_boundaries,
    map_transcript_utterances_to_timeline,
    session_suggestions_for_view,
    social_clips_for_view,
)
from podcast_mcp.services.document_sync.projection_types import (
    ProjectView,
    TrackView,
    ViewProjection,
    parse_view_projection,
)
from podcast_mcp.services.jobs import shared_job_manager
from podcast_mcp.services.media import freed_sound_paths, proxy_render_hashes
from podcast_mcp.util.batch_scope import batch_scope, frozen_state
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import missing_cleaned_files, track_has_audio

__all__ = ["build_project_view", "dump_project_projection"]


def _workspace(source: Path | ProjectWorkspace) -> tuple[ProjectWorkspace, Path]:
    if isinstance(source, ProjectWorkspace):
        return source, source.path
    ws = ProjectWorkspace.open(source)
    return ws, ws.path


def _freshness_patch(
    ws: ProjectWorkspace,
    extra: Mapping[str, Any],
    *,
    edit: EditService | None = None,
) -> Mapping[str, Any]:
    svc = edit if edit is not None else EditService(ws)
    with frozen_state():
        status = _render_status(ws, svc)
        return {
            **extra,
            "tracks": [
                t.model_dump() for t in build_track_views(ws, edit=svc, render_status=status)
            ],
            "render_status": status,
        }


def _render_status(ws: ProjectWorkspace, edit: EditService) -> Mapping[str, Any]:
    """Stem freshness, plus ``proxy_hashes``: per track, what its proxy artifacts are built from.

    A guest's player matches proxy manifests on ``proxy_hashes`` and the clip rows, so every
    slice that ships render freshness ships them. One read-only block shares each track's
    render hash between the two.
    """
    with frozen_state():
        status: dict[str, Any] = dict(edit.render_status())
        status["proxy_hashes"] = proxy_render_hashes(ws.project, ws.effective_config())
    if freed_sound_paths(ws.project):
        status["released_originals"] = True
    until = shared_job_manager().mix_rebuild_until(ws.path)
    if until is not None:
        status["premix"] = {
            **status["premix"],
            "rebuilding": True,
            "rebuilding_until": until,
        }
    return status


def program_patch(ws: ProjectWorkspace) -> Mapping[str, Any]:
    if not ws.project.timeline.cameras:
        return {"video": None}
    return {"video": program_view(ws.project).model_dump()}


def comments_patch(ws: ProjectWorkspace) -> Mapping[str, Any]:
    return {"patch": program_patch(ws)} if ws.project.timeline.cameras else {}


def _hydration(*, transcript_words: bool, history_groups: bool) -> Mapping[str, bool]:
    return {
        "transcript_words": transcript_words,
        "history_groups": history_groups,
    }


def _raw_transcript(ws: ProjectWorkspace) -> Mapping[str, Any] | None:
    project = ws.project
    if project.transcripts:
        try:
            return combined_transcript_dict(project)
        except (ValueError, TypeError):
            return None
    if project.combined_transcript is not None:
        return project.combined_transcript.model_dump()
    return None


def _effects_by_track(ws: ProjectWorkspace) -> Mapping[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for track in ws.project.tracks:
        fx = AnalysisService(ws).list_effects(track_id=track.id)
        out[track.id] = fx.effects if isinstance(fx, EffectTrackListResult) else []
    return out


def _room_tone_kind(track: Track) -> Literal["none", "recorded", "extracted"]:
    if track.room_tone is None:
        return "none"
    return "recorded" if track.room_tone_origin is None else "extracted"


def build_track_views(
    ws: ProjectWorkspace,
    *,
    edit: EditService | None = None,
    render_status: Mapping[str, Any] | None = None,
    effects_by_track: Mapping[str, list[dict[str, Any]]] | None = None,
) -> list[TrackView]:
    project = ws.project
    svc = edit if edit is not None else EditService(ws)
    transcripts = TranscriptService(ws)
    status: Mapping[str, Any] = render_status if render_status is not None else svc.render_status()
    fx_map = effects_by_track if effects_by_track is not None else _effects_by_track(ws)
    track_views: list[TrackView] = []
    for track in project.tracks:
        stem = status.get("tracks", {}).get(track.id, {})
        split = split_for_track(project, track.id)
        track_views.append(
            TrackView(
                range_media_seal=range_media_seal(project, track.id),
                timeline_empty=track.timeline_empty,
                id=track.id,
                label=track.label,
                role=track.role.value if hasattr(track.role, "value") else str(track.role),
                speaker=track.speaker,
                gain_db=track.gain_db,
                balance_stale=stem.get("balance_stale"),
                balance_ungated=stem.get("balance_ungated"),
                balance_measured_lufs=stem.get("balance_measured_lufs"),
                fader_db=track.fader_db,
                muted=track.muted,
                duration_sec=track.media.duration_sec if track.media else None,
                fx_count=len(fx_map.get(track.id, [])),
                stem_is_fresh=stem.get("stem_is_fresh"),
                has_source_audio=track_has_audio(project, track),
                transcribed=transcripts.is_track_transcribed(track.id),
                transcript_stale=transcripts.are_words_stale(track.id),
                media_path=track.media.path if track.media else None,
                speaker_split_id=split.id if split else None,
                speaker_audio_sec=split_lane_audio_sec(project, track, split) if split else None,
                room_tone_kind=_room_tone_kind(track),
                missing_cleaned_files=missing_cleaned_files(project, track),
            )
        )
    return track_views


def _assemble_project_view_fields(
    source: Path | ProjectWorkspace,
    *,
    projection: ViewProjection | str = ViewProjection.FULL,
    history: HistoryListResult | None = None,
    audience: Literal["host", "guest"] = "host",
    transcript_words: bool = False,
) -> tuple[dict[str, Any], list[TrackView]]:
    proj = (
        projection
        if isinstance(projection, ViewProjection)
        else parse_view_projection(
            str(projection),
            default=ViewProjection.FULL,
        )
    )
    if proj not in (ViewProjection.FULL, ViewProjection.SHELL):
        raise CodedValueError(
            f"build_project_view does not support projection {proj}",
            code="projection_unsupported",
        )

    ws, project_path = _workspace(source)
    edit = EditService(ws)
    history_svc = HistoryService(ws)
    project = ws.project
    include_words = proj is ViewProjection.FULL

    with frozen_state():
        clips = TimelineService(ws).list_clips_payload(include_timing_steps=True)
        render_status = _render_status(ws, edit)
        pending = edit.list_decisions(applied=False)
        applied: dict[str, Any] = dict(edit.list_applied_edits())
        chapters = TimelineService(ws).list_chapters()
        impact: dict[str, Any] = dict(edit.impact_report())

        effects_by_track = _effects_by_track(ws)
        track_views = build_track_views(
            ws,
            edit=edit,
            render_status=render_status,
            effects_by_track=effects_by_track,
        )

        transcript = map_transcript_utterances_to_timeline(
            project,
            _raw_transcript(ws),
            include_words=include_words or transcript_words,
            is_unsure=TranscriptService(ws).unsure_predicate(),
        )

        duration = float(timeline_duration_sec(project))

        if include_words:
            listed = history if history is not None else history_svc.list_entries()
            history_payload = listed.model_dump()
        else:
            hist_status = history_svc.status()
            history_payload = {
                "cursor": hist_status.cursor,
                "head_id": hist_status.head_id,
                "can_undo": hist_status.can_undo,
                "can_redo": hist_status.can_redo,
                "entries": [],
                "groups": [],
                "snapshots": [],
            }

        meta: dict[str, Any] = {
            "name": project.meta.name,
            "workspace_dir": str(project.meta.workspace_dir),
            "hydration": _hydration(
                transcript_words=include_words,
                history_groups=include_words,
            ),
        }
        is_host = audience == "host"
        if is_host:
            meta["agent_review"] = project.meta.agent_review
            if (changed := agent_review_changed(project)) is not None:
                meta["agent_review_changed"] = changed
        raw_skip = list(project.editorial.deliver_skip)
        deliver_skip = raw_skip if is_host else [o for o in raw_skip if o in {"chapters", "feed"}]
        deliver_empty = dict(deliver_outputs_empty(ws, include_host_only=is_host))

        fields: dict[str, Any] = {
            "project_path": str(project_path.resolve()),
            "meta": meta,
            "timeline_duration_sec": duration,
            "clips": clips,
            "chapters": chapters,
            "pending_edits": LaneRecordings(heard_project(project)).mark_unheard(
                map_pending_edits_to_timeline(
                    project, pending, unsure_words=TranscriptService(ws).unsure_words_for(pending)
                ),
            ),
            "session_suggestions": session_suggestions_for_view(project),
            "edit_boundaries": map_edit_boundaries(project),
            "applied_edits": map_applied_edits_to_timeline(project, applied),
            "effects_by_track": effects_by_track,
            "envelopes": [e.model_dump() for e in project.mix.automation_envelopes],
            "social_clips": social_clips_for_view(project),
            "comments": _comments(project, is_host),
            "render_status": render_status,
            "edit_impact": impact,
            "history": history_payload,
            "transcript": transcript,
            "deliver_skip": deliver_skip,
            "deliver_empty": deliver_empty,
        }
        if is_host:
            fields.update(program_patch(ws))
        return fields, track_views


def _comments(project: Any, is_host: bool) -> list[dict[str, Any]]:
    if is_host:
        return comments_for_view(project)
    from podcast_mcp.services.collaboration import unlink_edits

    return unlink_edits(project, {"comments": comments_for_view(project)})["comments"]


def build_project_view(
    source: Path | ProjectWorkspace,
    *,
    projection: ViewProjection | str = ViewProjection.FULL,
    history: HistoryListResult | None = None,
    audience: Literal["host", "guest"] = "host",
) -> ProjectView:
    """Assemble a DAW ProjectView.

    ``FULL`` includes transcript ``words[]`` and history groups.
    ``SHELL`` omits those heavy keys and sets ``meta.hydration`` flags.
    Other projections raise — use :func:`dump_project_projection`.
    Pass ``history`` to reuse a precomputed ``HistoryService.list_entries()`` result.
    """
    fields, track_views = _assemble_project_view_fields(
        source, projection=projection, history=history, audience=audience
    )
    return ProjectView(**fields, tracks=track_views)


_DEFAULT_BUILD_PROJECT_VIEW = build_project_view


def dump_project_projection(
    source: Path | ProjectWorkspace,
    *,
    projection: ViewProjection | str = ViewProjection.SHELL,
    history: HistoryListResult | None = None,
    audience: Literal["host", "guest"] = "host",
    transcript_words: bool = False,
) -> Mapping[str, Any]:
    """Dict payload for HTTP/WS. ``SHELL``/``FULL`` are complete views; others are patches.

    Guest DETAIL is hydration flags only (no ``words[]`` or history).
    ``sanitize_guest_project_view`` only strips paths. CLIPS/FX/ENVELOPES include
    ``tracks`` + ``render_status`` so stem freshness updates with the slice; MIX
    is just those two (a fader or mute change stales the premix).
    ``TRANSCRIPT_AUDIO`` is DETAIL plus that same ``tracks``/``render_status``
    freshness patch and the clip rows (an ignored word is a mute on them), for a
    transcript-audio mutation (ignore/restore, #633) whose stem the GUI must know to
    re-render. ``transcript_words`` leaves the words on a ``SHELL`` transcript, for a
    caller that takes them off again (``word_views.view_with_words``).
    """
    proj = (
        projection
        if isinstance(projection, ViewProjection)
        else parse_view_projection(str(projection))
    )
    ws, _path = _workspace(source)
    with frozen_state():
        if proj is ViewProjection.TRACKS:
            return {"tracks": [t.model_dump() for t in build_track_views(ws)]}
        if proj is ViewProjection.COMMENTS:
            return {"comments": _comments(ws.project, audience == "host")}
        if proj is ViewProjection.PROGRAM:
            return program_patch(ws) if audience == "host" else {}
        if proj is ViewProjection.CLIPS:
            edit = EditService(ws)
            return _freshness_patch(
                ws,
                {"clips": TimelineService(ws).list_clips_payload(include_timing_steps=True)},
                edit=edit,
            )
        if proj is ViewProjection.FX:
            edit = EditService(ws)
            return _freshness_patch(ws, {"effects_by_track": _effects_by_track(ws)}, edit=edit)
        if proj is ViewProjection.MIX:
            return _freshness_patch(ws, {})
        if proj is ViewProjection.ENVELOPES:
            return _freshness_patch(
                ws,
                {"envelopes": [e.model_dump() for e in ws.project.mix.automation_envelopes]},
            )
        if proj in (ViewProjection.DETAIL, ViewProjection.TRANSCRIPT_AUDIO):
            if audience == "guest":
                base: dict[str, Any] = {
                    "meta": {
                        "hydration": _hydration(
                            transcript_words=False,
                            history_groups=False,
                        ),
                    },
                }
            else:
                hist = history if history is not None else HistoryService(ws).list_entries()
                base = {
                    "transcript": host_words_transcript(ws),
                    "history": hist.model_dump(),
                    "meta": {
                        "hydration": _hydration(transcript_words=True, history_groups=True),
                    },
                }
            if proj is ViewProjection.TRANSCRIPT_AUDIO:
                # An ignored word is a mute the render adds to the clips (``ignored_word_regions``).
                edit = EditService(ws)
                return _freshness_patch(
                    ws,
                    {
                        **base,
                        "clips": TimelineService(ws).list_clips_payload(include_timing_steps=True),
                    },
                    edit=edit,
                )
            return base
        # A view build is read-only, so each recording's path is resolved once, not per clip.
        with batch_scope():
            if build_project_view is not _DEFAULT_BUILD_PROJECT_VIEW:
                return build_project_view(
                    ws, projection=proj, history=history, audience=audience
                ).model_dump()
            fields, track_views = _assemble_project_view_fields(
                ws,
                projection=proj,
                history=history,
                audience=audience,
                transcript_words=transcript_words,
            )
            fields["tracks"] = [t.model_dump() for t in track_views]
            return fields


def host_words_transcript(ws: ProjectWorkspace) -> Mapping[str, Any] | None:
    """The host's transcript with its words, as a full view holds it."""
    with batch_scope():
        return map_transcript_utterances_to_timeline(
            ws.project,
            _raw_transcript(ws),
            include_words=True,
            is_unsure=TranscriptService(ws).unsure_predicate(),
        )


def _effective_config_digest(ws: ProjectWorkspace) -> str:
    if (
        "effective_config" not in vars(ws)
        and type(ws).effective_config is ProjectWorkspace.effective_config
    ):
        from podcast_mcp.services.document_sync.snapshot_cache import effective_defaults_digest

        return effective_defaults_digest(ws.path)
    import hashlib
    import json

    return hashlib.sha256(json.dumps(ws.effective_config(), sort_keys=True).encode()).hexdigest()


def projection_dependencies(
    ws: ProjectWorkspace,
) -> tuple[tuple[str, tuple[int, int, int, int, int] | str | None], ...]:
    from podcast_mcp.export.held_exports import held_export_files
    from podcast_mcp.models import workspace_artifacts_dir
    from podcast_mcp.project.store import history_index_path
    from podcast_mcp.services.document import feed_path, grounded_copy_path
    from podcast_mcp.services.document_sync.projection_domain import (
        premix_hash_path,
        premix_path,
        stem_hash_path,
    )
    from podcast_mcp.services.document_sync.snapshot_cache import (
        file_certificate,
        live_listen_stamp,
    )
    from podcast_mcp.services.pipeline import held_export_run_files, reconcile_pending
    from podcast_mcp.util.tracks import stem_path

    with frozen_state():
        project = ws.project
        paths = {
            history_index_path(project),
            premix_path(project),
            premix_hash_path(project),
            feed_path(project),
            grounded_copy_path(project.workspace_path()),
            workspace_artifacts_dir(project.workspace_path()) / "review" / "shares.json",
        }
        for track in project.tracks:
            paths.update((stem_path(project, track.id), stem_hash_path(project, track.id)))
            if track.media:
                paths.add(project.workspace_path() / track.media.path)
        paths.update(project.workspace_path() / source.path for source in project.sources)
        paths.update(held_export_files(project))
        paths.update(held_export_run_files(project))
        defaults = _effective_config_digest(ws)
        until = shared_job_manager().mix_rebuild_until(ws.path)
        return (
            *((str(path), file_certificate(path)) for path in sorted(paths)),
            ("defaults", defaults),
            ("mix_rebuild", None if until is None else f"{until:.6f}"),
            ("live_listen", live_listen_stamp(project.workspace_path())),
            ("reconcile_pending", "1" if reconcile_pending(ws.path) else "0"),
        )
