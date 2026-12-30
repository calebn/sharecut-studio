"""Transcript words: timing, corrections, suppression and cleanup."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.config.defaults import EffectiveConfig, unsure_word_confidence
from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.transcript_correct import (
    TranscriptTextChangedError,
    apply_transcript_corrections,
    correct_phrase,
    correct_word,
    list_low_confidence,
    require_corrections_text,
    require_word_text,
    run_user_transcript_edit,
    set_word_automatic,
    set_word_suppressed,
    set_words_ignored,
    text_source_for_writer,
    verify_words,
)
from podcast_mcp.edits.transcript_lines import (
    TranscriptPart,
    plain_line,
    timed_line,
    transcript_json_part,
    transcript_lines_part,
)
from podcast_mcp.edits.transcript_replace import (
    TranscriptReplacementMatch as TranscriptReplacementMatch,
)
from podcast_mcp.edits.transcript_replace import (
    TranscriptReplacementPreview,
    apply_transcript_replacement,
    plan_transcript_replacement,
)
from podcast_mcp.edits.transcript_reuse import (
    plan_transcription,
    requested_jobs,
    run_transcribe_plan,
    track_is_transcribed,
    track_words_are_stale,
)
from podcast_mcp.edits.transcript_timing import (
    TranscriptTimingChangedError,
    WordTimingTarget,
    apply_word_timing,
    timing_transcript,
    timing_word,
    validate_word_timing,
    word_timing_context,
)
from podcast_mcp.edits.transcript_timing import (
    WordTimingChange as WordTimingChange,
)
from podcast_mcp.edits.transcript_timing import (
    WordTimingContext as WordTimingContext,
)
from podcast_mcp.edits.unsure_words import UnsureWord, unsure_predicate, unsure_words_by_edit
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.models.registry import require_model
from podcast_mcp.engines.models.whisper import resolve_whisper_model
from podcast_mcp.engines.transcribe import (
    dialogue_transcribe_jobs,
)
from podcast_mcp.engines.transcript_sync import merge_transcripts_via_engine
from podcast_mcp.export.names import refuse_existing, transcript_files
from podcast_mcp.export.transcript import (
    READABLE_TRANSCRIPT_FORMAT,
    TRANSCRIPT_FORMATS,
    TRANSCRIPT_MIME,
    CaptionLimits,
    ReadableTranscriptEmptyError,
    ReadableTranscriptTimingError,
    captions_match,
    first_cue_sample,
    render_reading_text,
    render_transcript_formats,
    resolve_caption_limits,
    timeline_utterances,
    transcript_language,
)
from podcast_mcp.models import (
    CombinedTranscript,
    EditDecision,
    EpisodeProject,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.service_base import WorkspaceService
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.pipeline import export_config_snapshot, transcript_comparison_limits
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.atomic_render import render_atomic_all
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.project_state import (
    REQUEST_RENDER_LOCK_TIMEOUT_SEC,
    RenderBusyError,
    render_lock,
)

from .transcript_flag_results import (
    WordAutomaticResult,
    WordsIgnoredResult,
    WordSuppressedResult,
)
from .transcript_timing import word_timing_media

log = logging.getLogger(__name__)
T = TypeVar("T")


def _user_transcript_edit(
    track_id: str, fn: Callable[[EpisodeProject], T], source_id: str | None = None
) -> Callable[[EpisodeProject], T]:
    """``ws.mutate`` callback: run ``fn`` as a user edit of one of ``track_id``'s transcripts."""

    def run(p: EpisodeProject) -> T:
        return run_user_transcript_edit(p, track_id, fn, source_id)

    return run


def _user_transcript_batch(
    track_id: str, items: Iterable[Mapping[str, Any]], fn: Callable[[EpisodeProject], T]
) -> Callable[[EpisodeProject], T]:
    """:func:`_user_transcript_edit` of every transcript that *items* name."""
    for source_id in {item.get("source_id") for item in items} or {None}:
        fn = _user_transcript_edit(track_id, fn, source_id)
    return fn


PREVIEW_TURNS = 6
READ_FORMATS = ("timestamps", "text", "json")


class _ComparisonConfig(Enum):
    LOAD = "load"


class ExportBusyError(CodedError, RuntimeError):
    """Another render of this project holds the lock past the request timeout."""

    code = "export_busy"


class TranscriptEmptyError(CodedError, ValueError):
    """The edited episode has no transcript turns to write."""

    code = "transcript_empty"


class TranscriptMissingError(TranscriptEmptyError):
    """The episode has no words yet: nobody transcribed it."""

    code = "transcript_missing"


@dataclass
class TranscriptPreviewTurn:
    speaker: str
    start_sec: float
    text: str


@dataclass
class TranscriptExportFile:
    format: str
    path: str
    name: str
    bytes: int
    language: str
    written: bool
    current: bool


@dataclass
class TranscriptExport:
    """Result of :meth:`TranscriptService.export`; the same JSON on every surface."""

    language: str
    turns: int
    duration_sec: float
    preview: list[TranscriptPreviewTurn]
    cue_sample: str | None
    files: list[TranscriptExportFile]
    text: str | None


@dataclass
class ExportedTranscript:
    format: str
    path: str
    name: str
    mime: str
    language: str
    bytes: int
    modified: str
    current: bool


def _validated_formats(formats: Sequence[str]) -> tuple[str, ...]:
    bad = [f for f in formats if f not in TRANSCRIPT_FORMATS]
    if bad:
        raise CodedValueError(
            f"Unknown transcript format {bad[0]!r}; use one of {', '.join(TRANSCRIPT_FORMATS)}.",
            code="invalid_format",
        )
    if not formats:
        raise CodedValueError("Choose at least one transcript format.", code="invalid_format")
    return tuple(dict.fromkeys(formats))


def _same_transcript(fmt: str, data: bytes, fresh: str, project: EpisodeProject) -> bool:
    if fmt in ("srt", "vtt"):
        return captions_match(data.decode("utf-8", errors="replace"), project)
    return data.replace(b"\r\n", b"\n") == fresh.replace("\r\n", "\n").encode("utf-8")


def _configured_limits(defaults: EffectiveConfig) -> CaptionLimits:
    return resolve_caption_limits(defaults.get("export", {}))


class TranscriptService(WorkspaceService):
    def __init__(self, workspace: ProjectWorkspace, *, model: str | None = None) -> None:
        super().__init__(workspace)
        self._model = model
        self._asr: TranscriptionEngine | None = None

    @property
    def _engine(self) -> TranscriptionEngine:
        """The ASR engine, built on first use so word edits never resolve a Whisper model."""
        if self._asr is None:
            self._asr = TranscriptionEngine(
                resolve_whisper_model(requested=self._model), defaults=self.ws.effective_config()
            )
        return self._asr

    def is_track_transcribed(self, track_id: str) -> bool:
        return track_is_transcribed(self.ws.project, track_id)

    def are_words_stale(self, track_id: str) -> bool:
        return track_words_are_stale(self.ws.project, track_id)

    def transcribe(self, track_id: str | None = None) -> list[str]:
        from podcast_mcp.edits.word_spans import settle_new_words
        from podcast_mcp.services.pipeline import asr_options_for, run_defaults_for

        # Same transcribe.* settings as pipeline_run (staged working set, else defaults).
        self._engine.options = asr_options_for(self.ws.path)
        require_model("whisper", self._engine.model_size)
        defaults = dict(run_defaults_for(self.ws.path))
        # Same fail-fast as transcribe_tracks: forced alignment explicitly on needs a model
        # that verifies and loads, before any transcript changes.
        self._engine.options.forced_alignment.require()
        restore_freed(self.ws)
        if self._engine.options.forced_alignment.requested is True:
            job_count = 1 if track_id else len(dialogue_transcribe_jobs(self.ws.project))
            self._engine.load_word_aligner(job_count=job_count)

        def mutate(p: EpisodeProject) -> list[str]:
            jobs = requested_jobs(p, [track_id] if track_id else None)
            # An explicit transcribe is an attended overwrite: edited transcripts are
            # replaced with a warning, never silently, and nothing else is touched.
            plan = plan_transcription(p, jobs, overwrite=True, unattended=False)
            # The ASR disk cache still counts (docs/transcript-workflow.md): unchanged
            # audio, model and prompt reuse it.
            with dropping_reworded_cuts(p):
                transcripts = run_transcribe_plan(
                    p,
                    plan,
                    lambda: self._engine,
                    use_cache=True,
                    language=self._engine.options.language,
                )
                # Word times are final here, as at the end of the transcribe_tracks step.
                settle_new_words(p, transcripts, defaults)
            return list(dict.fromkeys(t.track_id for t in transcripts))

        return self.ws.mutate("before transcribe", "after transcribe", mutate)

    def seed(self, canned: dict[str, Any]) -> list[str]:
        """Replace the transcripts with canned ``per_track`` JSON (plus ``combined`` when given)."""
        per = [Transcript.model_validate(t) for t in canned.get("per_track", [])]
        with self.ws.transaction() as p:
            p.transcripts = per
            combined = canned.get("combined")
            p.combined_transcript = (
                CombinedTranscript.model_validate(combined)
                if combined
                else merge_transcripts_via_engine(
                    p, defaults=self.ws.effective_config(), engine_cls=TranscriptionEngine
                )
            )
            self.ws.save()
        return [t.track_id for t in per]

    def read(
        self, part: TranscriptPart, *, format: str = "timestamps", combined: bool = False
    ) -> str:
        """``part`` of the transcript for an assistant, which its size keeps short enough to read."""
        if format not in READ_FORMATS:
            raise CodedValueError(
                f"Unknown format {format!r}; use one of {', '.join(READ_FORMATS)}. "
                "export_transcript writes captions and documents.",
                code="invalid_format",
            )
        p = self.ws.project
        part.check(p)
        defaults = self.ws.effective_config()
        if format == "json":
            return json.dumps(transcript_json_part(p, part, combined=combined, defaults=defaults))
        line = timed_line if format == "timestamps" else plain_line
        return transcript_lines_part(p, part, line, defaults=defaults)

    def export(
        self,
        formats: Sequence[str],
        *,
        dry_run: bool = False,
        with_text: bool = False,
        limits: CaptionLimits | None = None,
        replaceable: Collection[str] | None = None,
    ) -> TranscriptExport:
        """Write the edited episode's transcript in selected formats, or preview it.

        Files land in ``export_dir()`` next to the audio, written to temporary files first, and a
        destination that is not a file is refused before any file is replaced. ``dry_run``
        takes no lock, writes nothing and returns the preview only; ``with_text`` adds the
        reading text. A real write of an episode with no turns raises ``transcript_empty``,
        or ``transcript_missing`` when nobody transcribed it;
        a render held by another writer past the request timeout raises ``export_busy``.
        ``replaceable`` names the files the write may replace; it raises
        ``ExportFilesExistError`` if another of its files is already there. ``None`` replaces any.
        """
        wanted = _validated_formats(formats)
        if dry_run:
            project = self.ws.project.model_copy(deep=True)
            if READABLE_TRANSCRIPT_FORMAT in wanted:
                readable = render_transcript_formats(
                    project,
                    self.ws.effective_config(),
                    [READABLE_TRANSCRIPT_FORMAT],
                    limits,
                )[READABLE_TRANSCRIPT_FORMAT]
                if not readable.strip():
                    raise ReadableTranscriptEmptyError(
                        "No readable transcript text remains to export."
                    )
            return self._export_result(project, with_text, limits)
        try:
            with (
                render_lock(self.ws.project, timeout=REQUEST_RENDER_LOCK_TIMEOUT_SEC),
                self.ws.transaction() as p,
            ):
                result = self._write_files(p, wanted, with_text, limits, replaceable)
        except RenderBusyError as exc:
            raise ExportBusyError(
                "Another export of this project is running. Try again when it finishes."
            ) from exc
        return result

    def _write_files(
        self,
        p: EpisodeProject,
        formats: tuple[str, ...],
        with_text: bool,
        limits: CaptionLimits | None,
        replaceable: Collection[str] | None,
    ) -> TranscriptExport:
        defaults = self.ws.effective_config()
        limits = limits or _configured_limits(defaults)
        result = self._export_result(p, with_text, limits)
        if result.turns == 0:
            has_per_track = any(row.words for row in p.transcript_data.per_track)
            has_combined = bool(
                p.transcript_data.combined and p.transcript_data.combined.utterances
            )
            if not (has_per_track or has_combined):
                raise TranscriptMissingError(
                    "This episode has no transcript yet. Transcribe it, then export."
                )
            raise TranscriptEmptyError("Every word is cut or muted. Nothing to export.")
        rendered = render_transcript_formats(p, defaults, formats, limits)
        if (
            READABLE_TRANSCRIPT_FORMAT in rendered
            and not rendered[READABLE_TRANSCRIPT_FORMAT].strip()
        ):
            raise ReadableTranscriptEmptyError("No readable transcript text remains to export.")
        dests = transcript_files(p, rendered)
        blocked = next((d for d in dests if d.exists() and not d.is_file()), None)
        if blocked is not None:
            raise CodedValueError(
                f"{blocked.name} in the export folder is not a file; move it and export again.",
                code="export_target_not_file",
            )
        if replaceable is not None:
            refuse_existing(dests, replaceable)

        def render(temps: list[Path]) -> None:
            for tmp, content in zip(temps, rendered.values(), strict=True):
                write_text_atomic(tmp, content)

        render_atomic_all(dests, render, reap_partials=True)
        result.files = [
            TranscriptExportFile(
                format=fmt,
                path=str(dest),
                name=dest.name,
                bytes=dest.stat().st_size,
                language=result.language,
                written=True,
                current=True,
            )
            for fmt, dest in zip(rendered, dests, strict=True)
        ]
        return result

    def _export_result(
        self,
        p: EpisodeProject,
        with_text: bool,
        limits: CaptionLimits | None,
    ) -> TranscriptExport:
        defaults = self.ws.effective_config()
        limits = limits or _configured_limits(defaults)
        turns = timeline_utterances(p, defaults)
        return TranscriptExport(
            language=transcript_language(p),
            turns=len(turns),
            duration_sec=max((u.end for u in turns), default=0.0),
            preview=[
                TranscriptPreviewTurn(speaker=u.speaker, start_sec=u.start, text=u.text)
                for u in turns[:PREVIEW_TURNS]
            ],
            cue_sample=first_cue_sample(p, limits),
            files=[],
            text=render_reading_text(p, defaults) if with_text else None,
        )

    def exported(
        self, config: EffectiveConfig | _ComparisonConfig | None = _ComparisonConfig.LOAD
    ) -> list[ExportedTranscript]:
        """Transcript files in ``export_dir()`` for this project, read-only (no lock, no save).

        Only known transcript files directly in the folder count, so ``bounces/`` and ``clips/``
        never appear. ``current`` compares each file with a fresh render; captions compare by their
        words and cue start times, since the file does not record the cue limits.
        Omitted config selects a private working snapshot. Explicit None means comparison
        inputs are unavailable and never reloads settings.
        """
        p = self.ws.project
        found = [
            (fmt, path)
            for fmt, path in zip(
                TRANSCRIPT_FORMATS, transcript_files(p, TRANSCRIPT_FORMATS), strict=True
            )
            if path.is_file()
        ]
        if not found:
            return []
        fresh = p.model_copy(deep=True)
        defaults = (
            export_config_snapshot(self.ws.effective_config)
            if config is _ComparisonConfig.LOAD
            else config
        )
        limits = transcript_comparison_limits(fresh, defaults, [fmt for fmt, _ in found])
        other_formats = [fmt for fmt, _ in found if fmt != READABLE_TRANSCRIPT_FORMAT]
        rendered = (
            render_transcript_formats(fresh, defaults, other_formats, limits)
            if other_formats and defaults is not None and limits is not None
            else {}
        )
        if (
            defaults is not None
            and limits is not None
            and any(fmt == READABLE_TRANSCRIPT_FORMAT for fmt, _ in found)
        ):
            try:
                rendered[READABLE_TRANSCRIPT_FORMAT] = render_transcript_formats(
                    fresh, defaults, [READABLE_TRANSCRIPT_FORMAT], limits
                )[READABLE_TRANSCRIPT_FORMAT]
            except ReadableTranscriptTimingError:
                rendered[READABLE_TRANSCRIPT_FORMAT] = ""
        language = transcript_language(fresh)
        out: list[ExportedTranscript] = []
        for fmt, path in found:
            try:
                data = path.read_bytes()
                mtime = path.stat().st_mtime
            except FileNotFoundError:
                continue
            out.append(
                ExportedTranscript(
                    format=fmt,
                    path=str(path),
                    name=path.name,
                    mime=TRANSCRIPT_MIME[fmt],
                    language=language,
                    bytes=len(data),
                    modified=datetime.fromtimestamp(mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    current=(
                        False
                        if fmt not in rendered
                        or (fmt == READABLE_TRANSCRIPT_FORMAT and not rendered[fmt])
                        else _same_transcript(fmt, data, rendered[fmt], fresh)
                    ),
                )
            )
        return out

    def _guarded_transcript_edit(
        self,
        label: str,
        track_id: str,
        start_word_index: int,
        end_word_index: int,
        expected_text: str | None,
        edit: Callable[[EpisodeProject], T],
        source_id: str | None = None,
    ) -> T:
        """Check ``expected_text`` (#650) and apply ``edit`` in one transaction.

        ``transaction()`` is reentrant, so ``require_word_text`` and the nested ``mutate``
        share one critical section; a stale text raises before mutation or history. Returns
        ``edit``'s result.
        """
        with self.ws.transaction() as project:
            require_word_text(
                project, track_id, start_word_index, end_word_index, expected_text, source_id
            )
            return self.ws.mutate(
                f"before {label}",
                f"after {label}",
                _user_transcript_edit(track_id, edit, source_id),
            )

    def word_timing_context(
        self,
        target: WordTimingTarget,
        *,
        expected_text: str | None = None,
        expected_start: float | None = None,
        expected_end: float | None = None,
    ) -> WordTimingContext:
        """Timing context and token for one word or run; each given expected value must still hold."""
        with self.ws.transaction() as project:
            word = timing_word(timing_transcript(project, target), target)
            expected = (expected_text, expected_start, expected_end)
            actual = (word["text"], word["start"], word["end"])
            if any(e is not None and e != a for e, a in zip(expected, actual, strict=True)):
                raise TranscriptTimingChangedError(
                    "This word changed. Select it again before adjusting timing."
                )
            return word_timing_context(project, target, word_timing_media(project, target))

    def set_word_timing(
        self, target: WordTimingTarget, expected_token: str, start: float, end: float
    ) -> WordTimingChange:
        with self.ws.transaction() as project:
            timing_transcript(project, target)
            try:
                media = word_timing_media(project, target)
            except (OSError, KeyError) as exc:
                raise TranscriptTimingChangedError(
                    "This recording is unavailable. Reopen Adjust timing."
                ) from exc
            changed = validate_word_timing(project, target, media, expected_token, start, end)
            if changed:
                self.ws.mutate(
                    "before adjust word timing",
                    "after adjust word timing",
                    lambda p: apply_word_timing(p, target, start, end),
                )
            return WordTimingChange(
                changed=changed, context=word_timing_context(project, target, media)
            )

    def preview_transcript_replacement(
        self, search: str, replacement: str, *, match_case: bool = False
    ) -> TranscriptReplacementPreview:
        with self.ws.transaction() as project:
            return plan_transcript_replacement(
                project, search, replacement, match_case=match_case
            ).preview()

    def replace_transcript_matches(
        self,
        search: str,
        replacement: str,
        preview_token: str,
        *,
        match_case: bool = False,
        only: int | None = None,
    ) -> int:
        with self.ws.transaction() as project:
            plan = plan_transcript_replacement(project, search, replacement, match_case=match_case)
            if plan.token != preview_token:
                raise TranscriptTextChangedError(
                    "Transcript changed since the preview. Preview again before replacing."
                )
            if only is not None:
                if not 0 <= only < len(plan.matches):
                    raise CodedValueError(
                        "That match is no longer in the preview. Preview again before replacing.",
                        code="replacement_match_out_of_range",
                    )
                plan = replace(plan, matches=(plan.matches[only],), cut_matches=())
            if not plan.matches:
                return 0
            return self.ws.mutate(
                "before replace transcript matches",
                "after replace transcript matches",
                lambda p: apply_transcript_replacement(p, plan),
            )

    def correct_word(
        self,
        track_id: str,
        word_index: int,
        new_text: str,
        *,
        expected_text: str | None = None,
        source_id: str | None = None,
    ) -> None:
        """Fix one word's text. ``expected_text`` guards against a stale index (#650)."""
        self._guarded_transcript_edit(
            "correct word",
            track_id,
            word_index,
            word_index,
            expected_text,
            lambda p: correct_word(p, track_id, word_index, new_text, source_id),
            source_id,
        )

    def correct_phrase(
        self,
        track_id: str,
        start_word_index: int,
        end_word_index: int,
        new_text: str,
        *,
        expected_text: str | None = None,
        source_id: str | None = None,
    ) -> None:
        """Replace a word range's text. ``expected_text`` guards against stale indices (#650)."""
        self._guarded_transcript_edit(
            "correct phrase",
            track_id,
            start_word_index,
            end_word_index,
            expected_text,
            lambda p: correct_phrase(
                p,
                track_id,
                start_word_index,
                end_word_index,
                new_text,
                source_id,
            ),
            source_id,
        )

    def set_word_suppressed(
        self,
        track_id: str,
        word_index: int,
        suppressed: bool,
        *,
        expected_text: str | None = None,
        source_id: str | None = None,
    ) -> WordSuppressedResult:
        """Toggle suppressed on one word. ``expected_text`` guards against a stale index (#744)."""
        return WordSuppressedResult(
            **self._guarded_transcript_edit(
                "set word suppressed",
                track_id,
                word_index,
                word_index,
                expected_text,
                lambda p: set_word_suppressed(p, track_id, word_index, suppressed, source_id),
                source_id,
            )
        )

    def set_word_automatic(
        self,
        track_id: str,
        word_index: int,
        *,
        expected_text: str | None = None,
        source_id: str | None = None,
    ) -> WordAutomaticResult:
        """Clear a word's suppression lock; ``suppressed`` waits for the next reconcile (#824).

        ``expected_text`` guards against a stale index the same as ``set_word_suppressed``.
        """
        return WordAutomaticResult(
            **self._guarded_transcript_edit(
                "return word to automatic",
                track_id,
                word_index,
                word_index,
                expected_text,
                lambda p: set_word_automatic(p, track_id, word_index, source_id),
                source_id,
            )
        )

    def set_words_ignored(
        self,
        track_id: str,
        start_word_index: int,
        end_word_index: int,
        ignored: bool,
        *,
        expected_text: str | None = None,
        source_id: str | None = None,
    ) -> WordsIgnoredResult:
        """Text-and-audio hide for a word range, muted at render without a cut (#633).

        ``expected_text`` guards against a stale index range (#744).
        """
        return WordsIgnoredResult(
            **self._guarded_transcript_edit(
                "set words ignored",
                track_id,
                start_word_index,
                end_word_index,
                expected_text,
                lambda p: set_words_ignored(
                    p, track_id, start_word_index, end_word_index, ignored, source_id
                ),
                source_id,
            )
        )

    def low_confidence_words(self, threshold: float | None = None) -> list[dict[str, Any]]:
        """Unsure words; ``None`` uses the project's ``analysis.unsure_word_confidence``."""
        return list_low_confidence(
            self.ws.project, self.unsure_threshold() if threshold is None else threshold
        )

    def unsure_threshold(self) -> float:
        """The project's one unsure-word line (``analysis.unsure_word_confidence``)."""
        return unsure_word_confidence(self.ws.effective_config())

    def unsure_words_for(self, decisions: list[EditDecision]) -> Mapping[str, list[UnsureWord]]:
        """Each pending cut's unsure transcript words, by edit id (the ProjectView's `unsure_words`)."""
        return unsure_words_by_edit(self.ws.project, decisions, self.unsure_threshold())

    def unsure_predicate(self) -> Callable[[TranscriptWord], bool]:
        """Whether a word is unsure at :meth:`unsure_threshold`, for mapping many words."""
        return unsure_predicate(self.unsure_threshold())

    def verify_transcript(self, track_id: str, corrections: list[dict[str, Any]]) -> int:
        with self.ws.transaction() as project:
            require_corrections_text(project, track_id, corrections)
            return self.ws.mutate(
                "before verify transcript",
                "after verify transcript",
                _user_transcript_batch(
                    track_id, corrections, lambda p: verify_words(p, track_id, corrections)
                ),
            )

    def apply_transcript_cleanup(
        self,
        track_id: str,
        *,
        words: list[dict[str, Any]] | None = None,
        phrases: list[dict[str, Any]] | None = None,
    ) -> int:
        """History-safe batch: word + phrase corrections in one undo step."""

        def mutate(p: EpisodeProject) -> int:
            return apply_transcript_corrections(
                p, track_id, source=text_source_for_writer(), words=words, phrases=phrases
            )

        items = [*(words or []), *(phrases or [])]
        with self.ws.transaction() as project:
            require_corrections_text(project, track_id, items)
            return self.ws.mutate(
                "before transcript cleanup",
                "after transcript cleanup",
                _user_transcript_batch(track_id, items, mutate),
            )
