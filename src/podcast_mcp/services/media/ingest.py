from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.edits.align_clips import ingest_alignment_meta_key
from podcast_mcp.engines.agent_files import refuse_agent_replace
from podcast_mcp.engines.alignment_audit import (
    SessionStartScore,
    VADWindowRMSCache,
    check_drift,
    render_comparison_waveforms,
    simultaneous_speech_sec,
    sweep_content_offset,
    sweep_session_starts,
    vad_speech_intervals,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.media_names import reserved_raw_paths
from podcast_mcp.engines.session_timeline import (
    clip_source_to_timeline_shift,
    clip_timeline_overlap_to_source,
    shift_at,
)
from podcast_mcp.ingest.consolidate import (
    AlignMode,
    ConsolidateResult,
    IngestFiles,
    consolidate_speakers,
    require_speaker_audio,
    session_content_offset,
    speaker_ids,
    videos_cut,
)
from podcast_mcp.ingest.import_folder import (
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_TOTAL_DURATION_SEC,
    scan_recorder_folder,
)
from podcast_mcp.ingest.manifest import IngestManifest
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    workspace_artifacts_dir,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.ingest_listen import drift_window, suggest_reach_sec
from podcast_mcp.services.media.ingest_manifest import (
    AppliedConsolidation as AppliedConsolidation,
)
from podcast_mcp.services.media.ingest_manifest import (
    ImportFolderReport as ImportFolderReport,
)
from podcast_mcp.services.media.ingest_manifest import (
    SuggestCandidate as SuggestCandidate,
)
from podcast_mcp.services.media.ingest_manifest import (
    SuggestResult as SuggestResult,
)
from podcast_mcp.services.media.ingest_manifest import (
    VerifyResult as VerifyResult,
)
from podcast_mcp.services.media.ingest_manifest import (
    _apply_speaker_overrides,
    _file_row,
    _frange,
    _import_warnings,
    _manifest_from_scan,
    _manual_session_start,
    _next_steps,
    _normalize_speakers_override,
    _write_ingest_manifest,
    _yaml_snippet_for_manifest,
)
from podcast_mcp.services.media.ingest_manifest import (
    import_folder_report_to_dict as import_folder_report_to_dict,
)
from podcast_mcp.services.media.ingest_manifest import (
    suggest_result_to_dict as suggest_result_to_dict,
)
from podcast_mcp.services.media.ingest_manifest import (
    verify_result_to_dict as verify_result_to_dict,
)
from podcast_mcp.services.media.ingest_results import VerifySegment
from podcast_mcp.services.media.ingest_sources import (
    CamerasBefore,
    compare_extracted_again,
    consolidated_sources,
    kept_sources,
)
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.video_sound_file import (
    video_wavs,
    wavs_to_hear,
)
from podcast_mcp.services.media.waveform import schedule_track_waveforms
from podcast_mcp.util.binaries import FFmpegPair, resolve_ffmpeg_pair
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task
from podcast_mcp.util.project_state import project_file_revision
from podcast_mcp.util.workspace_paths import resolve_under_workspace, resolve_within
from podcast_mcp.util.write_failure import full_disk_told

_ALIGN_MODES: dict[str, AlignMode] = {"auto": "auto", "audio": "audio", "transcript": "transcript"}


def _timeline_vad_intervals(
    project: EpisodeProject,
    track: Track,
    *,
    window_start_sec: float,
    window_end_sec: float,
) -> list[tuple[float, float]]:
    """Speech intervals on the timeline clock, read through the track's clips."""
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path

    clips = clips_for_track(project, track.id)
    if not clips:
        assert track.media is not None
        return vad_speech_intervals(
            resolve_under_workspace(project, track.media.path),
            start_sec=window_start_sec,
            duration_sec=window_end_sec - window_start_sec,
        )
    out: list[tuple[float, float]] = []
    for clip in clips:
        for src_a, src_b, shift, drift in _window_pieces(clip, window_start_sec, window_end_sec):
            for a, b in vad_speech_intervals(
                resolve_clip_audio_path(project, track, clip),
                start_sec=src_a,
                duration_sec=src_b - src_a,
            ):
                out.append((a + shift + a * drift, b + shift + b * drift))
    return out


def _window_pieces(
    clip: Clip, window_start_sec: float, window_end_sec: float
) -> Iterator[tuple[float, float, float, float]]:
    """Stretches of ``clip`` in the window: source ``s`` plays at ``s + shift + s * drift``."""
    if clip.timing is None:
        mapped = clip_timeline_overlap_to_source(clip, window_start_sec, window_end_sec)
        if mapped is not None:
            yield mapped[0], mapped[1], clip_source_to_timeline_shift(clip), 0.0
        return
    scale = clip.time_scale
    drift, back = scale - 1.0, 1.0 - 1.0 / scale  # both 0.0 without clock drift (#5589)
    for src_a, src_b, tl_a in clip.virtual_pieces():
        shift = tl_a - src_a
        lo, hi = max(window_start_sec, tl_a), min(window_end_sec, tl_a + (src_b - src_a) * scale)
        if hi - lo > 1e-6:
            a, b = lo - shift - (lo - tl_a) * back, hi - shift - (hi - tl_a) * back
            yield a, b, shift - src_a * drift, drift


def _waveform_file_start(project: EpisodeProject, track: Track) -> float:
    """File time of timeline 0 on the track's first clip (0 when unclipped).

    Negative when the clip starts after timeline 0; the waveform renderer then pads
    the window head with silence. Only the first clip is read: the stack shows the
    primary file.
    """
    clips = clips_for_track(project, track.id)
    if not clips:
        return 0.0
    return -shift_at(clips[0], clips[0].source_start)


class IngestService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    @staticmethod
    def import_recorder_folder(
        audio_dir: Path,
        *,
        out_manifest: Path | None = None,
        speakers_override: dict[str, str] | None = None,
        dry_run: bool = False,
        max_files: int = DEFAULT_MAX_FILES,
        max_total_duration_sec: float = DEFAULT_MAX_TOTAL_DURATION_SEC,
    ) -> ImportFolderReport:
        """Scan a recorder export folder and write ``ingest.yaml`` (no audio copy)."""
        dest = (out_manifest or (audio_dir / "ingest.yaml")).expanduser()
        if not dry_run:
            refuse_agent_replace(dest, "Name a new one, or ask the host to import.")
        overrides = _normalize_speakers_override(speakers_override)

        with resolve_progress_task(
            "ingest.import",
            "Importing recorder folder",
            prefer_parent=True,
        ) as prog:
            prog.set_phase("scanning", "Scanning recorder folder…")

            def on_probe(index: int, total: int, name: str) -> None:
                if index == 1:
                    prog.set_phase("probing", "Probing audio files…")
                    if prog.total is None:
                        prog.total = total + 1
                prog.advance(1, message=f"Probed {name} ({index}/{total})")

            scan = scan_recorder_folder(
                audio_dir,
                max_files=max_files,
                max_total_duration_sec=max_total_duration_sec,
                named=overrides or (),
                on_probe=on_probe,
            )
            labels = _apply_speaker_overrides(scan, overrides)
            manifest = _manifest_from_scan(scan, labels)
            warnings = _import_warnings(scan, dest, dry_run=dry_run)
            written = False
            prog.set_phase("writing", "Writing ingest.yaml…" if not dry_run else "Dry run")
            if not dry_run:
                _write_ingest_manifest(dest, manifest)
                written = True
            prog.advance(1, message="Wrote ingest.yaml" if written else "Dry run — not writing")

        return ImportFolderReport(
            audio_dir=str(scan.audio_dir),
            out_manifest=str(dest),
            dry_run=dry_run,
            vendor_hint=scan.vendor_hint,
            files=[_file_row(row, labels[row.filename]) for row in scan.files],
            skipped=[_file_row(row, row.speaker_label) for row in scan.skipped],
            warnings=warnings,
            next_steps=_next_steps(scan.audio_dir, dest, dry_run=dry_run),
            written=written,
        )

    def consolidate_to_dialogue_tracks(
        self,
        manifest: IngestManifest,
        audio_dir: Path,
        *,
        analysis_start_sec: float = 60.0,
        analysis_duration_sec: float = 90.0,
        extract_start_sec: float | None = None,
        extract_duration_sec: float | None = None,
        align_mode: str = "auto",
        transcript_path: Path | None = None,
    ) -> ConsolidateResult:
        if (parsed_align_mode := _ALIGN_MODES.get(align_mode)) is None:
            raise CodedValueError(
                "align_mode must be auto, audio, or transcript", code="ingest_align_mode_invalid"
            )
        restore_freed(self.ws)
        raw_dir = Path(self.ws.project.workspace_dir) / "raw"
        groups = manifest.resolve_sources(audio_dir)
        cut = videos_cut(groups, extract_start_sec, extract_duration_sec)
        with full_disk_told(raw_dir), video_wavs(groups, raw_dir, cut) as videos:
            result = consolidate_speakers(
                manifest,
                audio_dir,
                raw_dir,
                files=IngestFiles(reserved_raw_paths(self.ws.project), videos.wavs),
                analysis_start_sec=analysis_start_sec,
                analysis_duration_sec=analysis_duration_sec,
                extract_start_sec=extract_start_sec,
                extract_duration_sec=extract_duration_sec,
                align_mode=parsed_align_mode,
                transcript_path=transcript_path,
            )
            result.sound_notes = videos.notes
        return result

    def verify_alignment(
        self,
        *,
        window_start_sec: float = 0.0,
        window_end_sec: float = 90.0,
        overlap_warn_sec: float = 20.0,
        overlap_fail_sec: float = 35.0,
        write_waveforms: bool = True,
        diag_dir: Path | None = None,
    ) -> VerifyResult:
        dialogue = [t for t in self.ws.project.tracks if t.role == TrackRole.DIALOGUE and t.media]
        if len(dialogue) < 2:
            raise CodedValueError(
                "verify requires at least two dialogue tracks",
                code="ingest_verify_needs_two_tracks",
            )

        duration = window_end_sec - window_start_sec
        intervals: dict[str, list[tuple[float, float]]] = {}
        segments_out: list[VerifySegment] = []

        for track in dialogue:
            assert track.media is not None
            iv = _timeline_vad_intervals(
                self.ws.project,
                track,
                window_start_sec=window_start_sec,
                window_end_sec=window_end_sec,
            )
            intervals[track.id] = iv
            if iv:
                segments_out.append(
                    {
                        "track_id": track.id,
                        "speaker": track.speaker,
                        "first_speech_sec": round(iv[0][0], 2),
                        "last_speech_sec": round(iv[-1][1], 2),
                        "segment_count": len(iv),
                    }
                )

        ids = [t.id for t in dialogue]
        total_overlap = 0.0
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                total_overlap += simultaneous_speech_sec(intervals[a], intervals[b])

        warnings: list[str] = []
        if total_overlap >= overlap_fail_sec:
            status = "fail"
            warnings.append(
                f"VAD simultaneous speech {total_overlap:.1f}s in "
                f"{window_start_sec}-{window_end_sec}s exceeds fail threshold"
            )
        elif total_overlap >= overlap_warn_sec:
            status = "warn"
            warnings.append(f"VAD simultaneous speech {total_overlap:.1f}s exceeds warn threshold")
        else:
            status = "pass"

        proj_path = str(self.ws.path)
        play_commands = [
            f"podcast play --project {proj_path!r} --source track:{t.id} "
            f"--start {window_start_sec} --end {window_end_sec}"
            for t in dialogue
        ]
        play_commands.append(
            f"podcast play --project {proj_path!r} --compare "
            f"--start {window_start_sec} --end {window_end_sec}"
        )

        waveform_paths: list[str] = []
        if write_waveforms:
            out_dir = diag_dir or (self.ws.project.artifacts_dir() / "alignment")
            track_triples: list[tuple[str, Path, float]] = []
            for track in dialogue:
                assert track.media is not None
                media_path = resolve_under_workspace(self.ws.project, track.media.path)
                file_start = _waveform_file_start(self.ws.project, track)
                track_triples.append((track.speaker or track.id, media_path, file_start))
            wf = render_comparison_waveforms(
                track_triples,
                out_dir,
                window_start_sec=window_start_sec,
                window_duration_sec=duration,
            )
            if wf.stack_path:
                waveform_paths.append(str(wf.stack_path))
            waveform_paths.extend(str(p) for p in wf.per_speaker.values())

        return VerifyResult(
            status=status,
            simultaneous_speech_sec=round(total_overlap, 2),
            window_start_sec=window_start_sec,
            window_end_sec=window_end_sec,
            per_track_segments=segments_out,
            warnings=warnings,
            play_commands=play_commands,
            waveform_paths=waveform_paths,
        )

    def apply_consolidated_tracks(self, result: ConsolidateResult) -> AppliedConsolidation:
        """Make *result* the episode's tracks. The files it wrote go again when that fails."""
        from podcast_mcp.services.document import rollback_uncommitted_raw_files

        before = project_file_revision(self.ws.project)
        try:
            return self._apply_consolidated_tracks(result)
        except BaseException:  # Ctrl-C too
            rollback_uncommitted_raw_files(self.ws.project, before, list(result.written))
            raise

    def _apply_consolidated_tracks(self, result: ConsolidateResult) -> AppliedConsolidation:
        from podcast_mcp.engines.ffmpeg import FFmpegEngine
        from podcast_mcp.engines.track_media import media_asset_from_path

        warnings: list[str] = []
        engine = FFmpegEngine()
        source_durations = {
            source.source: engine.probe(source.source).require_duration_sec()
            for alignment in result.alignments
            for source in alignment.sources
        }
        ws_path = self.ws.project.workspace_path().resolve()
        track_ids = speaker_ids(result.speaker_tracks)
        media_by_speaker = {}
        for name, wav in result.speaker_tracks.items():
            try:
                resolved = resolve_within(ws_path, str(wav))
            except ValueError:
                raise CodedValueError(
                    f"consolidated track must be under workspace: {wav}",
                    code="ingest_track_outside_workspace",
                ) from None
            rel = str(resolved.relative_to(ws_path)).replace("\\", "/")
            media_by_speaker[name] = media_asset_from_path(resolved, store_path=rel)

        compare_extracted_again(self.ws.project, result, ws_path, source_durations)

        def mutate(p: EpisodeProject) -> None:
            warnings[:] = result.sound_notes
            from podcast_mcp.edits.ingest_placement import place_ingest_sources
            from podcast_mcp.engines.clips_ops import new_clip_id, set_track_clips
            from podcast_mcp.engines.track_media import (
                full_span_clip,
                record_audio,
                refresh_timeline_duration,
            )

            ws_path = p.workspace_path().resolve()
            kept, cameras = kept_sources(p), CamerasBefore.of(p)
            warnings.extend(_removed_tracks(p, set(track_ids.values())))
            p.timeline.tracks = []
            p.timeline.clips = []
            align_meta: dict[str, SpeakerIngestAlignment] = {}
            p.sources = consolidated_sources(result, ws_path, source_durations, kept)
            for made in p.sources:
                record_audio(p, made.path)

            for name, media in media_by_speaker.items():
                tid = track_ids[name]
                track = Track(id=tid, label=name, role=TrackRole.DIALOGUE, speaker=name)
                p.timeline.tracks.append(track)
                track.media = media

                speaker_sources = [s for s in p.sources if s.speaker == name]
                durations = [float(src.duration_sec or 0.0) for src in speaker_sources]
                recorded = SpeakerIngestAlignment(
                    session_start_in_file_sec=result.session_start_in_file_sec.get(name, 0.0),
                    content_align_sec=session_content_offset(
                        result.cross_speaker_offsets.get(name, 0.0),
                        result.cross_speaker_align_method.get(name, "unknown"),
                    ),
                    align_method=result.cross_speaker_align_method.get(name, "unknown"),
                )
                placement_sec = (
                    None if result.session_trimmed else recorded.source_to_timeline_shift_sec
                )
                placed = place_ingest_sources(name, durations, placement_sec=placement_sec)
                warnings.extend(placed.warnings)
                multi = len(speaker_sources) > 1
                clips = []
                for src, geo in zip(speaker_sources, placed.geometry, strict=True):
                    clip = Clip(
                        id=new_clip_id(),
                        track_id=tid,
                        source_start=geo.source_start,
                        source_end=geo.source_end,
                        timeline_start=geo.timeline_start,
                        source_id=src.id,
                    )
                    clips.append(clip)
                    meta_key = ingest_alignment_meta_key(p, track, clip, multi_clip=multi)
                    align_meta[meta_key] = recorded.model_copy()
                if not clips:
                    assert media.duration_sec is not None
                    set_track_clips(p, tid, [full_span_clip(tid, media.duration_sec)])
                    align_meta[name] = recorded.model_copy()
                else:
                    set_track_clips(p, tid, clips)
                refresh_timeline_duration(p)
            p.sources.extend(kept)
            warnings.extend(cameras.follow(p, trimmed=result.session_trimmed))
            p.meta.ingest_alignment = align_meta or None

        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        submit_system_mutation(
            self.ws,
            "ingest consolidate",
            mutate,
            mode="mutate",
            client_id="system:ingest",
            projection="full",
            history=SystemHistorySpec(
                before="before ingest consolidate",
                after="after ingest consolidate",
            ),
        )
        for track in self.ws.project.tracks:
            schedule_track_waveforms(self.ws.project, track, defaults=self.ws.effective_config())
        return AppliedConsolidation(
            track_ids=[t.id for t in self.ws.project.tracks], warnings=list(warnings)
        )


def _removed_tracks(project: EpisodeProject, stay: set[str]) -> list[str]:
    """The line for the tracks that a consolidate doesn't make again, such as music."""
    gone = [t.label or t.speaker or t.id for t in project.tracks if t.id not in stay]
    if not gone:
        return []
    return [
        f"Removed {len(gone)} other {'track' if len(gone) == 1 else 'tracks'}: "
        f"{', '.join(gone)}. Undo brings {'it' if len(gone) == 1 else 'them'} back."
    ]


def suggest_alignment_for_manifest(
    manifest: IngestManifest,
    audio_dir: Path,
    *,
    analysis_start_sec: float = 0.0,
    analysis_duration_sec: float = 90.0,
    sweep_start_min: float = 0.0,
    sweep_start_max: float = 240.0,
    sweep_step: float = 5.0,
    waveform_top_n: int = 3,
    diag_dir: Path | None = None,
) -> SuggestResult:
    groups = manifest.resolve_sources(audio_dir)
    ref_name = manifest.reference_speaker_name()
    if all(name == ref_name for name, _paths in groups):
        raise CodedValueError(
            "ingest suggest requires at least one non-reference speaker",
            code="ingest_suggest_needs_speaker",
        )
    require_speaker_audio(groups)
    candidates_raw = _frange(sweep_start_min, sweep_start_max, sweep_step)
    starts = [*candidates_raw, _manual_session_start(manifest, ref_name)]
    reach = suggest_reach_sec(starts, analysis_start_sec, analysis_duration_sec)
    with (
        wavs_to_hear((paths[0] for _name, paths in groups), reach) as videos,
        resolve_progress_task(
            "ingest.suggest",
            "Suggesting ingest alignment",
            prefer_parent=True,
        ) as progress,
    ):
        to_read = [(name, videos.to_read(paths[0])) for name, paths in groups]
        return _suggest_alignment_for_manifest(
            manifest,
            audio_dir,
            ref_name=ref_name,
            ref_path=next(path for name, path in to_read if name == ref_name),
            guests=[(name, path) for name, path in to_read if name != ref_name],
            options=_SuggestAlignmentOptions(
                candidates_raw=candidates_raw,
                analysis_start_sec=analysis_start_sec,
                analysis_duration_sec=analysis_duration_sec,
                waveform_top_n=waveform_top_n,
                diag_dir=diag_dir,
            ),
            progress=progress,
            rms_cache=VADWindowRMSCache(),
        )


@dataclass(frozen=True)
class _SuggestAlignmentOptions:
    candidates_raw: list[float]
    analysis_start_sec: float
    analysis_duration_sec: float
    waveform_top_n: int
    diag_dir: Path | None


@dataclass(frozen=True)
class _SuggestAlignmentContext:
    ref_name: str
    ref_path: Path
    ref_start: float
    guest_count: int
    options: _SuggestAlignmentOptions
    progress: ProgressTask
    rms_cache: VADWindowRMSCache
    ffmpeg_pair: FFmpegPair


def _score_guest_alignment(
    ctx: _SuggestAlignmentContext,
    guest_index: int,
    guest_name: str,
    guest_path: Path,
) -> tuple[float, float, list[SuggestCandidate]]:
    options = ctx.options
    ctx.progress.set_phase("candidate_scoring", f"Scoring {guest_name} candidates…")
    with ctx.progress.child(
        f"ingest.suggest.candidates.{guest_index}",
        f"Scoring {guest_name} session-start candidates",
        total=len(options.candidates_raw),
    ) as scoring_progress:
        scoring_progress.set_phase(
            "candidate_scoring",
            f"Scoring guest {guest_index}/{ctx.guest_count}: {guest_name}",
        )

        def report_candidate(
            index: int,
            _score: SessionStartScore,
            guest_name: str = guest_name,
            guest_index: int = guest_index,
            scoring_progress: ProgressTask = scoring_progress,
        ) -> None:
            scoring_progress.advance(
                1,
                message=(
                    f"Scored {guest_name} candidate {index}/{len(options.candidates_raw)} "
                    f"(guest {guest_index}/{ctx.guest_count})"
                ),
            )

        scored = sweep_session_starts(
            ctx.ref_path,
            guest_path,
            options.candidates_raw,
            session_start_reference=ctx.ref_start,
            window_start_sec=options.analysis_start_sec,
            window_duration_sec=options.analysis_duration_sec,
            rms_cache=ctx.rms_cache,
            ffmpeg_pair=ctx.ffmpeg_pair,
            on_candidate_complete=report_candidate,
        )
    best_start = scored[0].session_start_in_file_sec if scored else 0.0
    ctx.progress.set_phase("content_offsets", f"Estimating {guest_name} content offset…")
    content_align = sweep_content_offset(
        ctx.ref_path,
        guest_path,
        session_start_reference=ctx.ref_start,
        session_start_source=best_start,
        window_start_sec=options.analysis_start_sec,
        window_duration_sec=options.analysis_duration_sec,
        rms_cache=ctx.rms_cache,
        ffmpeg_pair=ctx.ffmpeg_pair,
    )
    guest_candidates: list[SuggestCandidate] = []
    for s in scored[: max(options.waveform_top_n, 1)]:
        ctx.progress.set_phase("content_offsets", f"Estimating {guest_name} candidate offsets…")
        ca = sweep_content_offset(
            ctx.ref_path,
            guest_path,
            session_start_reference=ctx.ref_start,
            session_start_source=s.session_start_in_file_sec,
            window_start_sec=options.analysis_start_sec,
            window_duration_sec=options.analysis_duration_sec,
            rms_cache=ctx.rms_cache,
            ffmpeg_pair=ctx.ffmpeg_pair,
        )
        guest_candidates.append(
            SuggestCandidate(
                session_start_in_file_sec=s.session_start_in_file_sec,
                content_align_sec=ca,
                simultaneous_speech_sec=s.simultaneous_speech_sec,
                correlation_peak=s.correlation_peak,
            )
        )
    return best_start, content_align, guest_candidates


def _primary_guest_diagnostics(
    ctx: _SuggestAlignmentContext,
    guest_name: str,
    guest_path: Path,
    best_start: float,
    guest_candidates: list[SuggestCandidate],
    out_dir: Path,
) -> tuple[str | None, list[str]]:
    options = ctx.options
    ctx.progress.set_phase("drift", "Checking alignment drift…")
    drift_start, drift_length = drift_window(
        options.analysis_start_sec, options.analysis_duration_sec
    )
    drift_warning = check_drift(
        ctx.ref_path,
        guest_path,
        session_start_reference=ctx.ref_start,
        session_start_source=best_start,
        window_duration_sec=drift_length,
        window_a_start=options.analysis_start_sec,
        window_b_start=drift_start,
        rms_cache=ctx.rms_cache,
        ffmpeg_pair=ctx.ffmpeg_pair,
    ).warning
    waveform_paths: list[str] = []
    if options.waveform_top_n > 0:
        ctx.progress.set_phase("waveforms", "Rendering alignment comparison waveforms…")
        for cand in guest_candidates[: options.waveform_top_n]:
            sub = out_dir / f"sweep_{guest_name}_{int(cand.session_start_in_file_sec)}"
            tracks = [
                (ctx.ref_name, ctx.ref_path, ctx.ref_start),
                (guest_name, guest_path, cand.session_start_in_file_sec),
            ]
            wf = render_comparison_waveforms(
                tracks,
                sub,
                window_start_sec=options.analysis_start_sec,
                window_duration_sec=min(options.analysis_duration_sec, 60.0),
                stack_name=f"alignment_sweep_{guest_name}_{int(cand.session_start_in_file_sec)}.png",
            )
            if wf.stack_path:
                waveform_paths.append(str(wf.stack_path))
    return drift_warning, waveform_paths


def _suggest_alignment_for_manifest(
    manifest: IngestManifest,
    audio_dir: Path,
    *,
    ref_name: str,
    ref_path: Path,
    guests: list[tuple[str, Path]],
    options: _SuggestAlignmentOptions,
    progress: ProgressTask,
    rms_cache: VADWindowRMSCache,
) -> SuggestResult:
    ref_start = _manual_session_start(manifest, ref_name)
    out_dir = options.diag_dir or (workspace_artifacts_dir(audio_dir.parent) / "alignment")

    session_starts: dict[str, float] = {ref_name: ref_start}
    content_offsets: dict[str, float] = {ref_name: 0.0}
    suggest_candidates: list[SuggestCandidate] = []
    waveform_paths: list[str] = []
    drift_warning: str | None = None
    primary_guest = guests[0][0]
    progress.set_phase("preflight", "Checking the selected FFmpeg/FFprobe pair…")
    ctx = _SuggestAlignmentContext(
        ref_name=ref_name,
        ref_path=ref_path,
        ref_start=ref_start,
        guest_count=len(guests),
        options=options,
        progress=progress,
        rms_cache=rms_cache,
        ffmpeg_pair=resolve_ffmpeg_pair(),
    )
    progress.set_phase("candidate_scoring", "Scoring session-start candidates…")

    for guest_index, (guest_name, guest_path) in enumerate(guests, 1):
        best_start, content_align, guest_candidates = _score_guest_alignment(
            ctx, guest_index, guest_name, guest_path
        )
        session_starts[guest_name] = best_start
        content_offsets[guest_name] = content_align

        # Candidates, drift and waveforms stay on the first guest; every guest gets a start.
        if guest_name == primary_guest:
            suggest_candidates = guest_candidates
            drift_warning, waveform_paths = _primary_guest_diagnostics(
                ctx, guest_name, guest_path, best_start, guest_candidates, out_dir
            )

    progress.set_phase("finalizing", "Preparing suggested manifest fragment…")
    yaml_snippet = _yaml_snippet_for_manifest(
        manifest, session_starts, content_offsets, primary_guest
    )

    return SuggestResult(
        reference_speaker=ref_name,
        source_speaker=primary_guest,
        recommended_session_starts=session_starts,
        recommended_content_offsets=content_offsets,
        candidates=suggest_candidates,
        yaml_snippet=yaml_snippet,
        waveform_paths=waveform_paths,
        drift_warning=drift_warning,
    )
