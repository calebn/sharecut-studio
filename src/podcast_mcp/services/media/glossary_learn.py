from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from filelock import Timeout

from podcast_mcp.edits.glossary_learn import (
    LEARNED_LIST_LIMIT,
    ExistingRule,
    GlossarySkipReason,
    Judgement,
    judge,
)
from podcast_mcp.edits.transcript_precorrect import count_glossary_hits
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    ReplacementRule,
    TranscriptContext,
    context_lock,
    load_transcript_context,
    write_learned_replacements,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.glossary_learn_results import (
    GlossaryAddResult,
    GlossaryEntryView,
    GlossaryListView,
    GlossaryRemoveResult,
    GlossarySuggestion,
)
from podcast_mcp.services.media.transcript_precorrect import TranscriptContextBusyError
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.datetime_utils import now_iso
from podcast_mcp.util.project_state import TRANSCRIPT_CONTEXT_BUSY_MESSAGE

_REASON_MESSAGES: dict[GlossarySkipReason, str] = {
    "unchanged": "Nothing changed between the two texts.",
    "case_or_punctuation_only": "Only case or punctuation changed, which the word list does not learn.",
    "no_letters": "The corrected text needs a letter, and the heard text needs a word; "
    "punctuation or digits alone are not a word-list entry.",
    "too_long": "That is too long for a word-list entry; use at most 4 words and 100 characters.",
    "expands_itself": "The corrected text contains the heard text, so the rule would apply to its own output.",
    "common_word": "That is a short or very common word, and a rule for it would rewrite correct text.",
    "preserved": "That word is on the preserve list, so the word list would never change it.",
    "already": "That rule is already in the word list.",
    "conflict": "That rule conflicts with one already in the word list.",
    "list_full": f"The word list holds {LEARNED_LIST_LIMIT} learned rules; remove one first.",
}


class GlossaryNotLearnableError(CodedError):
    code = "glossary_not_learnable"
    http_status = 422

    def __init__(self, reason: GlossarySkipReason) -> None:
        super().__init__(_REASON_MESSAGES[reason])
        self.reason = reason


class GlossaryConflictError(CodedError):
    code = "glossary_conflict"
    http_status = 409

    def __init__(self, existing: ExistingRule | None) -> None:
        message = _REASON_MESSAGES["conflict"]
        if existing is not None:
            message = f"'{existing.match}' already becomes '{existing.replace}' in the word list"
        super().__init__(message)


class GlossaryFullError(CodedError):
    code = "glossary_full"
    http_status = 409

    def __init__(self) -> None:
        super().__init__(_REASON_MESSAGES["list_full"])


def _entry_view(
    judgement: Judgement, learned: list[LearnedReplacement]
) -> GlossaryEntryView | None:
    if not judgement.match or not judgement.replace:
        return None
    stored = next((row for row in learned if row.id == judgement.id), None)
    return {
        "id": judgement.id,
        "match": judgement.match,
        "replace": judgement.replace,
        "match_type": judgement.match_type,
        "scope": "episode",
        "added_at": stored.added_at if stored is not None else "",
    }


def _row_view(row: LearnedReplacement) -> GlossaryEntryView:
    return {
        "id": row.id,
        "match": row.match,
        "replace": row.replace,
        "match_type": row.match_type,
        "scope": "episode",
        "added_at": row.added_at,
    }


class GlossaryLearnService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    @contextmanager
    def _context_lock(self) -> Iterator[None]:
        try:
            with context_lock(self.ws.project.workspace_path()):
                yield
        except Timeout as exc:
            raise TranscriptContextBusyError(TRANSCRIPT_CONTEXT_BUSY_MESSAGE) from exc

    def _load(self) -> TranscriptContext:
        return load_transcript_context(
            self.ws.project.workspace_path(), defaults=self.ws.effective_config()
        )

    def suggest(self, heard: str, corrected: str) -> GlossarySuggestion:
        ctx = self._load()
        judgement = judge(heard, corrected, ctx)
        occurrences = 0
        if judgement.match and judgement.replace:
            rule = ReplacementRule(
                judgement.match, judgement.replace, judgement.match_type, learned=True
            )
            occurrences = count_glossary_hits(self.ws.project, ctx, rule)
        return {
            "suggest": judgement.suggest,
            "reason": judgement.reason,
            "already": judgement.already,
            "entry": _entry_view(judgement, ctx.learned_replacements),
            "occurrences": occurrences,
            "scope": "episode",
        }

    def add(self, heard: str, corrected: str) -> GlossaryAddResult:
        with self._context_lock():
            ctx = self._load()
            judgement = judge(heard, corrected, ctx)
            if judgement.already:
                entry = _entry_view(judgement, ctx.learned_replacements)
                assert entry is not None
                return {
                    "added": False,
                    "already": True,
                    "entry": entry,
                    "message": _REASON_MESSAGES["already"],
                }
            if judgement.reason == "conflict":
                raise GlossaryConflictError(judgement.existing)
            if judgement.reason == "list_full":
                raise GlossaryFullError()
            if judgement.reason is not None:
                raise GlossaryNotLearnableError(judgement.reason)
            row = LearnedReplacement(
                id=judgement.id,
                match=judgement.match,
                replace=judgement.replace,
                match_type=judgement.match_type,
                added_at=now_iso(),
            )
            write_learned_replacements(
                self.ws.project.workspace_path(), [*ctx.learned_replacements, row]
            )
        return {
            "added": True,
            "already": False,
            "entry": _row_view(row),
            "message": (
                f"Added '{row.match}' -> '{row.replace}' to this episode's word list. "
                "It applies to future precorrect runs, not to existing words."
            ),
        }

    def remove(self, entry_id: str) -> GlossaryRemoveResult:
        with self._context_lock():
            ctx = self._load()
            removed = next((row for row in ctx.learned_replacements if row.id == entry_id), None)
            if removed is None:
                return {"removed": False, "entry": None}
            kept = [row for row in ctx.learned_replacements if row.id != entry_id]
            write_learned_replacements(self.ws.project.workspace_path(), kept)
        return {"removed": True, "entry": _row_view(removed)}

    def list(self) -> GlossaryListView:
        ctx = self._load()
        return {
            "scope": "episode",
            "entries": [
                {**_row_view(row), "active": ctx.learned_is_active(row)}
                for row in ctx.learned_replacements
            ],
            "limit": LEARNED_LIST_LIMIT,
        }
