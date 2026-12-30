from __future__ import annotations

import contextlib
import math
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from podcast_mcp.edits.speaker_split import (
    CROSSTALK_MODES as CROSSTALK_MODES,
)
from podcast_mcp.edits.speaker_split import (
    LOW_CONFIDENCE,
    LaneSpanMove,
    SplitMediaIdentity,
    ensure_splittable,
    move_lane_span,
    own_clips,
    split_track_by_speaker,
)
from podcast_mcp.engines.agent_files import refuse_agent_voiceprint
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.debleed_samples import Samples, SampleScratch
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.speaker_id import (
    SPEAKER_UNAVAILABLE_MESSAGE,
    SpeakerBackend,
    compare_window,
    enroll_segment,
    enroll_track,
    label_track_home_speaker,
    label_window,
    list_profiles,
    resolve_speaker_backend,
    run_speaker_attribution,
    score_window,
    speaker_doctor,
)
from podcast_mcp.engines.speaker_split import RATE, SpeakerAttribution, attribute_speakers
from podcast_mcp.engines.voice_preview import voice_preview
from podcast_mcp.engines.waveform_media import schedule_track_waveforms
from podcast_mcp.models import EpisodeProject, SpeakerSplitCrosstalk
from podcast_mcp.models.actor import writer_label
from podcast_mcp.project.transcript_context import (
    TranscriptContext,
    load_transcript_context,
    store_context,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.context_write import ContextChange, write_context
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.speaker_results import (
    AttributionSummary,
    AttributionTurn,
    CompareError,
    PairComparison,
    SpeakerCountSaved,
    SpeakerDoctor,
    SpeakerEnrollment,
    SpeakerVoiceSample,
    TimelineSpanSummary,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import (
    ProgressReporter,
    raise_if_cancel_requested,
    resolve_progress,
    resolve_progress_task,
)
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.write_failure import DiskSpaceShortError, is_disk_full, is_not_writable


def _doctor_report() -> SpeakerDoctor:
    report = speaker_doctor()
    return {
        "available_backends": report["available_backends"],
        "recommended": report["recommended"],
    }


class SpeakerService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    @staticmethod
    def doctor_static() -> SpeakerDoctor:
        return _doctor_report()

    def doctor(self) -> SpeakerDoctor:
        return _doctor_report()

    def _load_context(self) -> TranscriptContext:
        return load_transcript_context(self.ws.project, defaults=self.ws.effective_config())

    def profiles(self) -> list[dict[str, Any]]:
        return list_profiles(self.ws.project)

    def set_expected_speaker_count(
        self,
        count: int,
        *,
        source: str | None = None,
    ) -> SpeakerCountSaved:
        return write_context(self.ws, self.speaker_count_change(count, source=source)).result

    def speaker_count_change(
        self, count: int, *, source: str | None = None
    ) -> ContextChange[SpeakerCountSaved]:
        source = source or writer_label("user")

        def apply(project: EpisodeProject) -> SpeakerCountSaved:
            defaults = self.ws.effective_config()
            ctx = load_transcript_context(project, defaults=defaults)
            ctx.speaker_id = replace(
                ctx.speaker_id,
                expected_speaker_count=count,
                speaker_count_source=source,
            )
            store_context(project, ctx, defaults=defaults)
            return {"expected_speaker_count": count, "speaker_count_source": source}

        return ContextChange("set speaker count", "set_expected_speaker_count", apply)

    def enroll(
        self,
        *,
        track_id: str | None = None,
        speaker_id: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        home_track_id: str | None = None,
        progress: ProgressReporter | None = None,
    ) -> SpeakerEnrollment:
        chosen = speaker_id and track_id and start_sec is not None and end_sec is not None
        tracks = [track_id] if track_id else [t.id for t in self.ws.project.tracks if t.media]
        refuse_agent_voiceprint(self.ws.project, [(speaker_id if chosen else t, t) for t in tracks])
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        enrolled: list[str] = []

        if speaker_id and track_id and start_sec is not None and end_sec is not None:
            prof = enroll_segment(
                self.ws.project,
                speaker_id,
                track_id,
                start_sec,
                end_sec,
                ctx.speaker_id,
                backend,
                home_track_id=home_track_id,
                progress=progress,
            )
            if prof:
                enrolled.append(prof.speaker_id)
            return {"enrolled": enrolled, "backend": backend.name()}

        with resolve_progress_task(
            "speaker-enroll",
            "Speaker enrollment",
            total=len(tracks),
            prefer_parent=True,
            progress=progress,
        ) as task:
            for tid in tracks:
                prof = enroll_track(
                    self.ws.project,
                    tid,
                    ctx.speaker_id,
                    backend,
                    progress=None,
                )
                if prof:
                    enrolled.append(prof.speaker_id)
                task.advance(1, total=len(tracks))
        return {"enrolled": enrolled, "backend": backend.name()}

    def score(
        self,
        track_id: str,
        start_sec: float,
        end_sec: float,
    ) -> Mapping[str, Any]:
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        ws = score_window(
            self.ws.project,
            track_id,
            start_sec,
            end_sec,
            ctx.speaker_id,
            backend,
        )
        if ws is None:
            return {"error": "could not score window"}
        return ws.to_dict()

    def compare_window(
        self,
        start_sec: float,
        end_sec: float,
        *,
        track_ids: list[str] | None = None,
    ) -> Mapping[str, Any]:
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        return compare_window(
            self.ws.project,
            start_sec,
            end_sec,
            ctx.speaker_id,
            backend,
            track_ids=track_ids,
        )

    def compare_pair(
        self,
        track_a: str,
        start_a: float,
        end_a: float,
        track_b: str,
        start_b: float,
        end_b: float,
    ) -> PairComparison | CompareError:
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        wa = score_window(self.ws.project, track_a, start_a, end_a, ctx.speaker_id, backend)
        wb = score_window(self.ws.project, track_b, start_b, end_b, ctx.speaker_id, backend)
        if wa is None or wb is None:
            return {"error": "could not score one or both windows"}
        same = wa.best_track_id == wb.best_track_id
        return {
            "same_speaker_likely": same,
            "window_a": wa.to_dict(),
            "window_b": wb.to_dict(),
        }

    def label(
        self,
        track_id: str,
        start_sec: float,
        end_sec: float,
    ) -> Mapping[str, Any]:
        """Preview what labelling the window would change; writes nothing.

        Applying goes through the ``LabelSpeakerWindow`` document command (#1849).
        """
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        return label_window(
            self.ws.project,
            track_id,
            start_sec,
            end_sec,
            ctx.speaker_id,
            backend,
            dry_run=True,
        )

    def gate_track(
        self,
        *,
        track_id: str | None = None,
        dry_run: bool = True,
        progress: ProgressReporter | None = None,
    ) -> Mapping[str, Any]:
        ctx = self._load_context()
        restore_freed(self.ws)
        backend = resolve_speaker_backend()
        track_ids = [track_id] if track_id else None

        def mutate(p: EpisodeProject) -> Mapping[str, Any]:
            return label_track_home_speaker(
                p,
                ctx.speaker_id,
                backend,
                track_ids=track_ids,
                dry_run=False,
                progress=resolve_progress(progress),
            )

        if dry_run:
            return label_track_home_speaker(
                self.ws.project,
                ctx.speaker_id,
                backend,
                track_ids=track_ids,
                dry_run=True,
                progress=resolve_progress(progress),
            )
        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        return submit_system_mutation(
            self.ws,
            "speaker gate",
            mutate,
            mode="mutate",
            client_id="system:speaker",
            projection="full",
            history=SystemHistorySpec(
                before="before speaker gate",
                after="after speaker gate",
            ),
        )

    def attribute(
        self,
        *,
        dry_run: bool = True,
        progress: ProgressReporter | None = None,
    ) -> Mapping[str, Any]:
        ctx = self._load_context()
        restore_freed(self.ws)

        def mutate(p: EpisodeProject) -> Mapping[str, Any]:
            return run_speaker_attribution(
                p,
                ctx,
                dry_run=False,
                progress=resolve_progress(progress),
            )

        if dry_run:
            return run_speaker_attribution(
                self.ws.project,
                ctx,
                dry_run=True,
                progress=resolve_progress(progress),
            )
        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        return submit_system_mutation(
            self.ws,
            "speaker attribute",
            mutate,
            mode="mutate",
            client_id="system:speaker",
            projection="full",
            history=SystemHistorySpec(
                before="before speaker attribute",
                after="after speaker attribute",
            ),
        )

    def check_split(
        self,
        track_id: str,
        *,
        speaker_count: int | None = None,
        names: Sequence[str] | None = None,
        enrollment: Mapping[str, Sequence[tuple[float, float]]] | None = None,
    ) -> tuple[list[str], SpeakerBackend]:
        """The speaker names and embedding backend a split of ``track_id`` would use.

        Raises what ``split_speakers`` raises before it reads any audio, so a caller can
        refuse a split that cannot run without waiting for attribution.
        """
        ensure_splittable(self.ws.project, track_id)
        ctx = self._load_context()
        count = speaker_count or (
            ctx.speaker_id.expected_speaker_count
            if ctx.speaker_id.speaker_count_source == "user"
            else None
        )
        if not count:
            raise CodedValueError(
                "a speaker split needs the speaker count: pass it, or set it with set-speaker-count",
                code="speaker_split_count_required",
            )
        for name, spans in (enrollment or {}).items():
            if not spans:
                raise CodedValueError(
                    f"{name} has no voice sample. Pick a stretch where only {name} is talking, "
                    f"or leave {name} out.",
                    code="enrollment_empty",
                )
            for start, end in spans:
                if not (math.isfinite(end) and 0 <= start < end):
                    raise _span_invalid(name, f"{start:g} to {end:g}")
        speakers = _speaker_names(count, names, list(enrollment or {}))
        backend = resolve_speaker_backend()
        if backend.name() == "mock":
            raise CodedValueError(
                SPEAKER_UNAVAILABLE_MESSAGE,
                code="speaker_backend_unavailable",
            )
        return speakers, backend

    def attribute_split(
        self,
        track_id: str,
        *,
        speaker_count: int | None = None,
        names: Sequence[str] | None = None,
        enrollment: Mapping[str, Sequence[tuple[float, float]]] | None = None,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[list[str], SplitMediaIdentity, SpeakerAttribution]:
        """Check the split can run, then hear who speaks when; no lock, nothing saved."""
        restore_freed(self.ws, cancel_check=cancel_check)
        project = self.ws.project
        speakers, backend = self.check_split(
            track_id,
            speaker_count=speaker_count,
            names=names,
            enrollment=enrollment,
        )
        source_track = project.track_by_id(track_id)
        if source_track is None or source_track.media is None:
            raise CodedValueError(
                f"track {track_id} has no media to split",
                code="speaker_split_no_media",
            )
        media_identity = SplitMediaIdentity.capture(source_track.media)
        media_path = track_audio_path(project, track_id)
        with SampleScratch(_scratch_dir(project)) as scratch:
            attribution = attribute_speakers(
                _decode_to_scratch(scratch, media_path),
                speaker_count=len(speakers),
                backend=backend,
                enrollment={
                    speakers.index(name): list(spans) for name, spans in (enrollment or {}).items()
                },
                progress=resolve_progress(progress),
                cancel_check=cancel_check,
            )
        return speakers, media_identity, attribution

    def preview_split(
        self, track_id: str, attribution: SpeakerAttribution, speakers: list[str]
    ) -> AttributionSummary:
        timeline = SessionTimeline(self.ws.project, frozen=True)

        def _map_span(start_sec: float, end_sec: float) -> list[TimelineSpanSummary]:
            return [
                {"start_s": float(start), "end_s": float(end)}
                for start, end in timeline.map_source_span(
                    track_id, SourceSec(start_sec), SourceSec(end_sec)
                )
            ]

        return _attribution_summary(attribution, speakers, timeline_mapper=_map_span)

    def split_speakers(
        self,
        track_id: str,
        *,
        speaker_count: int | None = None,
        names: Sequence[str] | None = None,
        enrollment: Mapping[str, Sequence[tuple[float, float]]] | None = None,
        crosstalk_mode: SpeakerSplitCrosstalk = "owner",
        room_tone_fill: bool = False,
        dry_run: bool = True,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> Mapping[str, Any]:
        """Attribute ``track_id``'s recording to its speakers, then split it into lanes.

        The speaker count is the caller's or the one the user set
        (``set_expected_speaker_count``); it is never guessed. ``enrollment`` maps a
        speaker's name to source spans of only that speaker, for some or all of them;
        the rest are clustered. ``names`` sets the order (it must hold every enrolled
        name); without it, enrolled speakers come first. Attribution runs before the
        project lock is taken; the split is one undoable mutation.
        """
        speakers, media_identity, attribution = self.attribute_split(
            track_id,
            speaker_count=speaker_count,
            names=names,
            enrollment=enrollment,
            progress=progress,
            cancel_check=cancel_check,
        )
        if dry_run:
            return self.preview_split(track_id, attribution, speakers)
        raise_if_cancel_requested(cancel_check)
        count = len(speakers)

        def apply_split(p: EpisodeProject) -> Mapping[str, Any]:
            if before_commit is not None:
                before_commit()
            return split_track_by_speaker(
                p,
                track_id,
                attribution,
                media_identity=media_identity,
                names=speakers,
                crosstalk_mode=crosstalk_mode,
                room_tone_fill=room_tone_fill,
            )

        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        result = submit_system_mutation(
            self.ws,
            "split speakers",
            apply_split,
            mode="mutate",
            client_id="system:speaker",
            projection="full",
            history=SystemHistorySpec(
                before="before split speakers",
                after="after split speakers",
                operation="split_speakers",
                params={
                    "track_id": track_id,
                    "speaker_count": count,
                    "crosstalk_mode": crosstalk_mode,
                    "room_tone_fill": room_tone_fill,
                },
            ),
        )
        for lane in result["lanes"][1:]:
            track = self.ws.project.track_by_id(lane["track_id"])
            if track is not None:
                schedule_track_waveforms(
                    self.ws.project, track, defaults=self.ws.effective_config()
                )
        return {
            **result,
            "history_head_id": self.ws.project.history.head_id(),
        }

    def move_lane_span(
        self,
        from_lane: str,
        to_lane: str,
        *,
        source_start: float | None = None,
        source_end: float | None = None,
        timeline_start: float | None = None,
        timeline_end: float | None = None,
    ) -> Mapping[str, Any]:
        """Move a source span from one speaker-split lane to a sibling lane (one undo step)."""
        project = self.ws.project
        if source_start is None or source_end is None:
            if timeline_start is None or timeline_end is None:
                raise CodedValueError(
                    "pass source_start and source_end or timeline_start and timeline_end",
                    code="speaker_move_lane_span_range_required",
                )
            takes = project.editorial.accepted_take_sources()
            own = {clip.id for clip in own_clips(project, from_lane)}
            added = {
                clip.source_id
                for clip in clips_for_track(project, from_lane)
                if clip.id not in own
                and clip.timeline_start < timeline_end - 1e-6
                and clip.timeline_end > timeline_start + 1e-6
            }
            if added:
                raise CodedValueError(
                    "timeline range plays audio that is not part of the split",
                    code="speaker_move_lane_span_take"
                    if added & takes
                    else "speaker_move_lane_span_timeline",
                )
            mapped = SessionTimeline(project).map_timeline_span(
                from_lane,
                TimelineSec(timeline_start),
                TimelineSec(timeline_end),
            )
            if len(mapped) != 1:
                raise CodedValueError(
                    "timeline range must map to one continuous source span on the lane",
                    code="speaker_move_lane_span_timeline",
                )
            source_start, source_end = float(mapped[0][0]), float(mapped[0][1])
        move = LaneSpanMove(from_lane, to_lane, source_start, source_end)
        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        result = submit_system_mutation(
            self.ws,
            "move lane span",
            lambda p: move_lane_span(p, move),
            mode="mutate",
            client_id="system:speaker",
            projection="full",
            history=SystemHistorySpec(
                before=f"before move lane span on {from_lane}",
                after=f"after move lane span to {to_lane}",
                operation="move_lane_span",
                params=asdict(move),
            ),
        )
        return {
            **result,
            "history_head_id": self.ws.project.history.head_id(),
        }

    @classmethod
    def run_job(
        cls,
        ws: ProjectWorkspace,
        cfg: Mapping[str, Any],
        *,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Execute one ``kind=split_speakers`` GUI job in preview or apply mode."""
        dry_run = bool(cfg.get("dry_run", False))
        split = cls(ws).split_speakers(
            cfg["track_id"],
            speaker_count=cfg["speaker_count"],
            names=cfg.get("names"),
            enrollment=coerce_enrollment(cfg.get("enrollment")),
            dry_run=dry_run,
            progress=progress,
            cancel_check=cancel_check,
            before_commit=before_commit if not dry_run else None,
        )
        return ("Split preview ready" if dry_run else "Split complete"), dict(split)


@contextlib.contextmanager
def _disk_full_said_plainly() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        if not is_disk_full(exc):
            raise
        raise DiskSpaceShortError(
            "The disk filled up while the speaker split was reading the recording. "
            "Free some space, then try again."
        ) from exc


@_disk_full_said_plainly()
def _scratch_dir(project: EpisodeProject) -> Path:
    """The project's artifacts folder, or the system's temporary one when that can't be written.

    A preview changes nothing, so it also works on a project in a read-only folder.
    """
    directory = project.artifacts_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        tempfile.TemporaryFile(dir=directory).close()
    except OSError as exc:
        if not is_not_writable(exc):
            raise
        return Path(tempfile.gettempdir())
    return directory


@_disk_full_said_plainly()
def _decode_to_scratch(scratch: SampleScratch, path: Path) -> Samples:
    """``path`` as mono samples at ``RATE`` in a temporary file, so a long recording is not in RAM."""
    return scratch.decode(path, RATE)


def coerce_enrollment(
    raw: Mapping[str, Sequence[Sequence[float]]] | None,
) -> Mapping[str, list[tuple[float, float]]] | None:
    """An enrollment map from JSON-shaped ``[[start, end], ...]`` spans to what ``split_speakers`` takes."""
    if not raw:
        return None
    for name, spans in raw.items():
        for span in spans:
            if len(span) != 2:
                raise _span_invalid(name, repr(span))
    return {name: [(float(s), float(e)) for s, e in spans] for name, spans in raw.items()}


def _span_invalid(name: str, shown: str) -> CodedValueError:
    return CodedValueError(
        f"{name}'s voice sample {shown} isn't a usable time range. Give a start and end in "
        "seconds, at 0 or later, with the start before the end.",
        code="enrollment_span_invalid",
    )


def _speaker_names(count: int, names: Sequence[str] | None, enrolled: list[str]) -> list[str]:
    if names:
        if len(names) != count:
            raise CodedValueError(
                f"expected {count} speaker names, got {len(names)}",
                code="speaker_names_count_mismatch",
            )
        if len(set(names)) != len(names) or not all(name.strip() for name in names):
            raise CodedValueError(
                "speaker names must be different and not blank", code="speaker_names_invalid"
            )
        missing = [name for name in enrolled if name not in names]
        if missing:
            raise CodedValueError(
                f"enrolled speaker {missing[0]!r} is not one of the names",
                code="speaker_enrolled_name_unknown",
            )
        return list(names)
    if len(enrolled) > count:
        raise CodedValueError(
            f"{len(enrolled)} speakers enrolled but the speaker count is {count}",
            code="speaker_enrolled_count_mismatch",
        )
    return enrolled + [f"Speaker {i + 1}" for i in range(len(enrolled), count)]


_VOICE_CLIP_MAX_SEC = 5.0


def _voice_clips(
    attribution: SpeakerAttribution,
    speakers: list[str],
    map_span: Callable[[float, float], list[TimelineSpanSummary]],
) -> list[SpeakerVoiceSample]:
    """Pick each speaker's clearest up-to-5s sample for pre-apply voice auditioning."""
    clips: list[SpeakerVoiceSample] = []
    for index, speaker in enumerate(speakers):
        owned = [t for t in attribution.turns if t.speakers and t.speakers[0] == index]
        if not owned:
            continue
        best = max(
            owned,
            key=lambda t: (
                0 if t.crosstalk else 1,
                round(t.confidence, 4),
                min(t.end - t.start, _VOICE_CLIP_MAX_SEC),
            ),
        )
        start_sec = round(best.start, 2)
        end_sec = round(min(best.end, best.start + _VOICE_CLIP_MAX_SEC), 2)
        raw_end = min(best.end, best.start + _VOICE_CLIP_MAX_SEC)
        if end_sec <= start_sec:
            continue
        clips.append(
            {
                "speaker": speaker,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "confidence": round(best.confidence, 3),
                "timeline_spans": map_span(best.start, raw_end),
            }
        )
    return clips


def _attribution_summary(
    attribution: SpeakerAttribution,
    speakers: list[str],
    *,
    timeline_mapper: Callable[[float, float], list[TimelineSpanSummary]] | None = None,
) -> AttributionSummary:
    map_span: Callable[[float, float], list[TimelineSpanSummary]] = (
        timeline_mapper
        if timeline_mapper is not None
        else lambda s, e: [{"start_s": round(s, 2), "end_s": round(e, 2)}]
    )
    seconds = dict.fromkeys(speakers, 0.0)
    crosstalk = 0.0
    turn_details: list[AttributionTurn] = []
    for turn in attribution.turns:
        seconds[speakers[turn.speakers[0]]] += turn.end - turn.start
        if turn.crosstalk:
            crosstalk += turn.end - turn.start
        turn_details.append(
            {
                "start_sec": round(turn.start, 2),
                "end_sec": round(turn.end, 2),
                "speakers": [speakers[v] for v in turn.speakers],
                "confidence": round(turn.confidence, 3),
                "unsure": turn.confidence < LOW_CONFIDENCE,
                "overlapping": turn.crosstalk,
                "timeline_spans": map_span(turn.start, turn.end),
            }
        )
    return {
        "dry_run": True,
        "speakers": speakers,
        "method": attribution.method,
        "backend": attribution.backend,
        "turns": len(attribution.turns),
        "seconds_by_speaker": {name: round(sec, 2) for name, sec in seconds.items()},
        "crosstalk_sec": round(crosstalk, 2),
        "low_confidence_sec": round(
            sum(t.end - t.start for t in attribution.turns if t.confidence < LOW_CONFIDENCE), 2
        ),
        "preview": [
            {
                "start_sec": round(clip.start, 2),
                "end_sec": round(clip.end, 2),
                "speakers": [speakers[v] for v in clip.voices],
            }
            for clip in voice_preview(attribution.turns, attribution.duration)
        ],
        "turn_details": turn_details,
        "voice_clips": _voice_clips(attribution, speakers, map_span),
    }
