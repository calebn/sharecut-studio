from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, TypeVar

from pydantic import TypeAdapter
from typing_extensions import TypedDict

from podcast_mcp.edits.transcript_precorrect import PrecorrectOutcome, run_precorrect_transcript
from podcast_mcp.edits.transcript_reuse import language_changed
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.asr_options import normalize_language
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.io import open_project, read_transcript_vocabulary_state
from podcast_mcp.project.precorrect_report import (
    PrecorrectReportReference,
    load_precorrect_report,
    precorrect_report_reference,
    save_precorrect_report,
)
from podcast_mcp.project.store import TranscriptVocabularyState
from podcast_mcp.project.transcript_context import (
    DEFAULT_PROMPT_PRIMER,
    VOCABULARY_MAX_ENTRIES,
    VOCABULARY_MAX_ENTRY_CHARS,
    TranscriptContext,
    TranscriptContextView,
    context_from_dict,
    context_over_files,
    context_to_dict,
    load_transcript_context,
    new_vocabulary_revision,
    store_context,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.context_write import ContextChange, write_context
from podcast_mcp.services.media.transcript_precorrect_results import TranscriptVocabularyView
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.plain_text import require_plain_term
from podcast_mcp.util.progress import ProgressReporter, bind_progress, resolve_progress


class StaleTrackRow(TypedDict):
    track_id: str
    name: str
    recorded: str


class LanguageStatus(TypedDict):
    language: str | None
    stale_tracks: list[StaleTrackRow]
    edited_stale_tracks: list[StaleTrackRow]


class VocabularyConflictError(CodedError):
    """Saved vocabulary changed after the caller read it (stale base_revision)."""

    code = "vocabulary_conflict"
    http_status = 409


@dataclass(frozen=True)
class VocabularyPlan:
    terms: list[str]
    guest_names: list[str]
    base_revision: str | None
    base_terms: list[str]
    base_guest_names: list[str]
    #: Other settings the same update would change. The vocabulary command cannot carry them.
    beyond_vocabulary: tuple[str, ...]


_LABELS = {
    "set_transcript_vocabulary": "set names and terms",
    "set_transcript_context": "set transcript settings",
}

T = TypeVar("T", bound=Mapping[str, Any])


def _settings_change(operation: str, apply: Callable[[EpisodeProject], T]) -> ContextChange[T]:
    return ContextChange(_LABELS[operation], operation, apply)


_VOCABULARY_FIELDS = {"terms", "guest_names"}
_SET_BY_SAVE = {"vocabulary_revision", "learned_replacements"}


class TranscriptPrecorrectService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def load_context(self) -> TranscriptContext:
        return load_transcript_context(self.ws.project, defaults=self.ws.effective_config())

    def get_context(self) -> TranscriptContextView:
        return context_to_dict(self.load_context())

    def set_context(self, ctx: TranscriptContext) -> None:
        """Keep the settings of ``ctx`` that differ from what the episode reads now.

        Raises ValueError when changed vocabulary would be truncated in the Whisper prompt.
        """

        def apply(project: EpisodeProject) -> Mapping[str, Any]:
            self._store(project, ctx, self._read(project))
            return {}

        write_context(self.ws, _settings_change("set_transcript_context", apply))

    def _read(self, project: EpisodeProject) -> TranscriptContext:
        return load_transcript_context(project, defaults=self.ws.effective_config())

    def _store(
        self, project: EpisodeProject, ctx: TranscriptContext, current: TranscriptContext
    ) -> None:
        ctx.learned_replacements = list(current.learned_replacements)
        if (ctx.terms, ctx.guest_names, ctx.initial_prompt_text()) != (
            current.terms,
            current.guest_names,
            current.initial_prompt_text(),
        ):
            _ensure_prompt_covers_vocabulary(ctx)
            ctx.vocabulary_revision = new_vocabulary_revision()
        else:
            ctx.vocabulary_revision = current.vocabulary_revision
        store_context(project, ctx, defaults=self.ws.effective_config())

    def update_context(
        self,
        *,
        values: dict[str, Any] | None = None,
        terms: list[str] | None = None,
        guest_names: list[str] | None = None,
        remove_terms: list[str] | None = None,
        remove_guest_names: list[str] | None = None,
    ) -> None:
        """Merge values, append terms/names, then remove entries, as one History step.

        Raises ValueError when changed vocabulary would be truncated in the Whisper prompt,
        or when changed terms or guest names break the entry limits.
        """

        def apply(project: EpisodeProject) -> Mapping[str, Any]:
            current = self._read(project)
            merged = _merged_context(
                current, values or {}, terms, guest_names, remove_terms, remove_guest_names
            )
            self._store(project, merged, current)
            return {}

        operation = "set_transcript_context" if values else "set_transcript_vocabulary"
        write_context(self.ws, _settings_change(operation, apply))

    def plan_vocabulary(
        self,
        *,
        values: dict[str, Any] | None = None,
        terms: list[str] | None = None,
        guest_names: list[str] | None = None,
        remove_terms: list[str] | None = None,
        remove_guest_names: list[str] | None = None,
    ) -> VocabularyPlan:
        """What ``update_context`` would save with these arguments, writing nothing."""
        current = self.load_context()
        merged = _merged_context(
            current, values or {}, terms, guest_names, remove_terms, remove_guest_names
        )
        return VocabularyPlan(
            terms=merged.terms,
            guest_names=merged.guest_names,
            base_revision=current.vocabulary_revision,
            base_terms=_as_text(current.terms),
            base_guest_names=_as_text(current.guest_names),
            beyond_vocabulary=tuple(
                f.name
                for f in fields(TranscriptContext)
                if f.name not in _VOCABULARY_FIELDS | _SET_BY_SAVE
                and getattr(merged, f.name) != getattr(current, f.name)
            ),
        )

    def saved_lists(self) -> tuple[list[str], list[str]]:
        """The saved terms and guest names, which a hand edit changes without a new revision."""
        current = self.load_context()
        return _as_text(current.terms), _as_text(current.guest_names)

    def get_vocabulary(self) -> TranscriptVocabularyView:
        return self._view(self.ws.project)

    def _view(self, project: EpisodeProject) -> TranscriptVocabularyView:
        return _vocabulary_response(
            self._read(project), TranscriptVocabularyState.from_project(project)
        )

    @staticmethod
    def vocabulary_status(project_path: Path | str) -> TranscriptVocabularyView:
        state = read_transcript_vocabulary_state(project_path)
        return _vocabulary_response(context_over_files(state.workspace, state.context), state)

    @staticmethod
    def language_status(project_path: Path | str, language: str | None) -> LanguageStatus:
        """Tracks whose transcript was made in a language other than ``language``.

        ``edited_stale_tracks`` is the subset with hand fixes, which a run keeps unless the
        person confirms replacing them. Judged with ``language_changed`` like the run itself.

        Judged by language alone: a track whose audio also changed is still listed, though a run
        refuses or replaces an edited one then. Several transcripts of one track (``source_id``)
        collapse to one row, edited if any of them is, and the first recorded language is reported.
        """
        project = open_project(project_path)[1]
        stale: dict[str, StaleTrackRow] = {}
        edited: set[str] = set()
        by_id = {t.id: t for t in project.tracks}
        for transcript in project.transcripts:
            recorded = normalize_language(transcript.asr_language or transcript.language)
            track = by_id.get(transcript.track_id)
            if recorded is None or track is None or not language_changed(recorded, language):
                continue
            stale.setdefault(
                track.id,
                {
                    "track_id": track.id,
                    "name": (track.speaker or "").strip() or track.label,
                    "recorded": recorded,
                },
            )
            if transcript.user_edited:
                edited.add(track.id)
        rows = [stale[t.id] for t in project.tracks if t.id in stale]
        return {
            "language": normalize_language(language),
            "stale_tracks": rows,
            "edited_stale_tracks": [row for row in rows if row["track_id"] in edited],
        }

    def set_vocabulary(
        self,
        *,
        terms: list[str],
        guest_names: list[str],
        base_revision: str | None,
        base_terms: list[str] | None = None,
        base_guest_names: list[str] | None = None,
    ) -> TranscriptVocabularyView:
        """Save terms and guest names, as one History step.

        Raises ValueError for invalid or prompt-overflowing vocabulary, and
        VocabularyConflictError when ``base_revision`` or a given base list is not what is
        saved.
        """
        change = self.vocabulary_change(
            terms=terms,
            guest_names=guest_names,
            base_revision=base_revision,
            base_terms=base_terms,
            base_guest_names=base_guest_names,
        )
        return write_context(self.ws, change).result

    def vocabulary_change(
        self,
        *,
        terms: list[str],
        guest_names: list[str],
        base_revision: str | None,
        base_terms: list[str] | None = None,
        base_guest_names: list[str] | None = None,
    ) -> ContextChange[TranscriptVocabularyView]:
        def apply(project: EpisodeProject) -> TranscriptVocabularyView:
            ctx, current = self._staged_vocabulary(project, terms, guest_names, base_revision)
            if (ctx.terms, ctx.guest_names) != (current.terms, current.guest_names):
                for base, saved in (
                    (base_terms, current.terms),
                    (base_guest_names, current.guest_names),
                ):
                    if base is not None and base != _as_text(saved):
                        raise VocabularyConflictError(
                            "The terms or guest names changed after this was asked for. "
                            "Reject it and ask again"
                        )
                self._store(project, ctx, current)
            return self._view(project)

        return _settings_change("set_transcript_vocabulary", apply)

    def check_vocabulary(
        self, *, terms: list[str], guest_names: list[str], base_revision: str | None
    ) -> bool:
        """Refuse what ``set_vocabulary`` would refuse, writing nothing; False when a no-op."""
        ctx, current = self._staged_vocabulary(self.ws.project, terms, guest_names, base_revision)
        if (ctx.terms, ctx.guest_names) == (current.terms, current.guest_names):
            return False
        _ensure_prompt_covers_vocabulary(ctx)
        return True

    def _staged_vocabulary(
        self,
        project: EpisodeProject,
        terms: list[str],
        guest_names: list[str],
        base_revision: str | None,
    ) -> tuple[TranscriptContext, TranscriptContext]:
        current = self._read(project)
        # A list left as saved is not judged, as in ``update_context``.
        cleaned_terms = terms if terms == current.terms else _clean_vocabulary(terms)
        cleaned_names = (
            guest_names if guest_names == current.guest_names else _clean_vocabulary(guest_names)
        )
        same = (cleaned_terms, cleaned_names) == (current.terms, current.guest_names)
        if base_revision != current.vocabulary_revision and not same:
            raise VocabularyConflictError(
                "Vocabulary changed in another window; reload it before saving"
            )
        ctx = deepcopy(current)
        ctx.terms = cleaned_terms
        ctx.guest_names = cleaned_names
        return ctx, current

    def precorrect(
        self,
        *,
        dry_run: bool = True,
        progress: ProgressReporter | None = None,
        client_id: str | None = None,
    ) -> Mapping[str, Any]:
        if dry_run:
            defaults = self.ws.effective_config()
            result = run_precorrect_transcript(
                self.ws.project,
                dry_run=True,
                policy=AnalysisPolicy.from_defaults(defaults),
                progress=resolve_progress(progress),
                context=self.load_context(),
                defaults=defaults,
            )
            return result.to_dict()

        from podcast_mcp.services.document_sync import submit_host_document_command

        with bind_progress(resolve_progress(progress)):
            reply = submit_host_document_command(
                self.ws.path,
                "PrecorrectTranscript",
                {},
                client_id=client_id,
                include_snapshot=False,
            )
        self.ws.reload()
        return self.report(str(reply["command"]["command_id"]))

    def apply_named(self, project: EpisodeProject, command_id: str) -> PrecorrectReportReference:
        """Compute the correction and stage its report inside the named mutation."""
        defaults = self.ws.effective_config()
        result = run_precorrect_transcript(
            project,
            dry_run=False,
            policy=AnalysisPolicy.from_defaults(defaults),
            progress=resolve_progress(),
            context=self.load_context(),
            defaults=defaults,
        )
        return save_precorrect_report(project, command_id, dict(result.to_dict()))

    def report(self, command_id: str) -> Mapping[str, Any]:
        """Read an already-applied result; failure never reruns the edit."""
        from podcast_mcp.services.document_sync import DocumentSyncService

        self.ws.reload()
        ref = precorrect_report_reference(command_id)
        if not DocumentSyncService(self.ws).has_precorrect_report(command_id):
            raise CodedValueError("Correction report not found", code="precorrect_report_unknown")
        try:
            raw = load_precorrect_report(self.ws.project, command_id)
            report = None if raw is None else TypeAdapter(PrecorrectOutcome).validate_python(raw)
        except ValueError:
            report = None
        identity = {**ref, "command_id": command_id}
        if report is None:
            return {**identity, "report_status": "unavailable"}
        return {**report, **identity, "report_status": "available"}


def _merged_context(
    current: TranscriptContext,
    values: dict[str, Any],
    terms: list[str] | None,
    guest_names: list[str] | None,
    remove_terms: list[str] | None,
    remove_guest_names: list[str] | None,
) -> TranscriptContext:
    merged: dict[str, Any] = {**context_to_dict(current), **values}
    for key, added, removals in (
        ("terms", terms, remove_terms),
        ("guest_names", guest_names, remove_guest_names),
    ):
        if added:
            merged[key] = [*(merged.get(key) or []), *added]
        if removals:
            removed = set(_clean_vocabulary(removals))
            merged[key] = [
                str(value).strip()
                for value in merged.get(key) or []
                if str(value).strip() not in removed
            ]
        if merged.get(key) != getattr(current, key):
            merged[key] = _clean_vocabulary([str(v) for v in merged.get(key) or []])
    return context_from_dict(merged)


def _as_text(values: list[Any]) -> list[str]:
    return [str(value) for value in values]


def _clean_vocabulary(values: list[str]) -> list[str]:
    cleaned = [require_plain_term(value) for value in values]
    if len(cleaned) > VOCABULARY_MAX_ENTRIES or any(
        not value or len(value) > VOCABULARY_MAX_ENTRY_CHARS for value in cleaned
    ):
        raise CodedValueError(
            f"Vocabulary allows up to {VOCABULARY_MAX_ENTRIES} non-empty entries of "
            f"{VOCABULARY_MAX_ENTRY_CHARS} characters each",
            code="vocabulary_empty",
        )
    return list(dict.fromkeys(cleaned))


def _ensure_prompt_covers_vocabulary(ctx: TranscriptContext) -> None:
    """Raise ValueError when the Whisper prompt would truncate saved vocabulary.

    Skipped when prompting is disabled: terms and names still feed the refine
    glossary even though no prompt is sent. Compares against what the prompt
    actually sends (``initial_prompt_vocabulary_truncated``), not the untruncated
    primer-plus-vocabulary length: a limit below the primer's own length (27
    characters) always drops the vocabulary and sends the primer alone, which is
    not a rejectable overflow when the vocabulary itself is empty (#804).
    """
    if not ctx.initial_prompt_enabled():
        return
    if not ctx.initial_prompt_vocabulary_truncated():
        return
    used = len(ctx.primed_prompt_text())
    limit = ctx.initial_prompt_limit()
    raise CodedValueError(
        f"Vocabulary needs {used} Whisper prompt characters but the prompt limit is "
        f"{limit}; remove terms or guest names, or raise "
        "transcribe.initial_prompt_max_chars",
        code="vocabulary_prompt_too_long",
    )


def _vocabulary_response(
    ctx: TranscriptContext, state: TranscriptVocabularyState
) -> TranscriptVocabularyView:
    return {
        "terms": ctx.terms,
        "guest_names": ctx.guest_names,
        "show_title": ctx.show_title,
        "prompt_limit": ctx.initial_prompt_limit() if ctx.initial_prompt_enabled() else None,
        "prompt_primer": DEFAULT_PROMPT_PRIMER,
        "revision": ctx.vocabulary_revision,
        # No transcripts means nothing to re-transcribe; otherwise any row
        # produced with another revision (or before revisions) is stale.
        "needs_retranscription": any(
            t.vocabulary_revision != ctx.vocabulary_revision for t in state.transcripts
        ),
        # Studio Re-transcribe names these and asks before replacing their hand edits.
        "edited_tracks": list(
            dict.fromkeys(t.track_id for t in state.transcripts if t.user_edited)
        ),
    }
