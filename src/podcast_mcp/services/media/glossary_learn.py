from __future__ import annotations

from podcast_mcp.edits.glossary_learn import (
    LEARNED_LIST_LIMIT,
    ExistingRule,
    GlossarySkipReason,
    Judgement,
    judge,
)
from podcast_mcp.edits.glossary_plan import (
    GlossaryPlan,
    count_glossary_hits,
    plan_glossary_fixes,
)
from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    ReplacementRule,
    TranscriptContext,
    load_transcript_context,
    store_context,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.context_write import ContextChange, write_context
from podcast_mcp.services.media.glossary_learn_results import (
    GlossaryAddResult,
    GlossaryApplyResult,
    GlossaryEntryView,
    GlossaryListView,
    GlossaryRemoveResult,
    GlossarySuggestion,
)
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.datetime_utils import now_iso
from podcast_mcp.util.export_marker import merge_base_in_progress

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


class WordListPlanStaleError(CodedError, ValueError):
    code = "word_list_plan_stale"
    http_status = 409

    def __init__(self) -> None:
        super().__init__(
            "The transcript or word list changed since this was previewed, so nothing was "
            "applied. Preview again and apply the new plan."
        )


JOB_RUNNING_MESSAGE = "Wait for the run or export to finish, then apply the word list."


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
        self.history_head_id: str | None = None
        """The History step of the last add or remove; None when it changed nothing."""

    def _load(self, project: EpisodeProject | None = None) -> TranscriptContext:
        return load_transcript_context(
            project or self.ws.project, defaults=self.ws.effective_config()
        )

    def _store_learned(
        self, project: EpisodeProject, ctx: TranscriptContext, rows: list[LearnedReplacement]
    ) -> None:
        ctx.learned_replacements = rows
        store_context(project, ctx, defaults=self.ws.effective_config())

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

    def _plan_add(
        self, ctx: TranscriptContext, heard: str, corrected: str
    ) -> GlossaryAddResult | LearnedReplacement:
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
        return LearnedReplacement(
            id=judgement.id,
            match=judgement.match,
            replace=judgement.replace,
            match_type=judgement.match_type,
            added_at=now_iso(),
        )

    def preflight_add(self, heard: str, corrected: str) -> GlossaryAddResult | None:
        """Refuse what ``add`` would refuse, or return the reply for a rule already there."""
        plan = self._plan_add(self._load(), heard, corrected)
        return plan if isinstance(plan, dict) else None

    def entry(self, entry_id: str) -> GlossaryEntryView | None:
        row = next((r for r in self._load().learned_replacements if r.id == entry_id), None)
        return None if row is None else _row_view(row)

    def add(self, heard: str, corrected: str) -> GlossaryAddResult:
        written = write_context(self.ws, self.add_change(heard, corrected))
        self.history_head_id = written.history_head_id
        return written.result

    def add_change(self, heard: str, corrected: str) -> ContextChange[GlossaryAddResult]:
        def apply(project: EpisodeProject) -> GlossaryAddResult:
            ctx = self._load(project)
            plan = self._plan_add(ctx, heard, corrected)
            if isinstance(plan, dict):
                return plan
            self._store_learned(project, ctx, [*ctx.learned_replacements, plan])
            return {
                "added": True,
                "already": False,
                "entry": _row_view(plan),
                "message": (
                    f"Added '{plan.match}' -> '{plan.replace}' to this episode's word list. "
                    "It applies to future precorrect runs; apply_glossary_entries_tool fixes "
                    "the words already in the transcript."
                ),
            }

        return ContextChange("add to word list", "add_glossary_entry", apply)

    def remove(self, entry_id: str) -> GlossaryRemoveResult:
        written = write_context(self.ws, self.remove_change(entry_id))
        self.history_head_id = written.history_head_id
        return written.result

    def remove_change(
        self, entry_id: str, *, expected: tuple[str, str] | None = None
    ) -> ContextChange[GlossaryRemoveResult]:
        """``expected`` is the rule's ``match`` and ``replace``, refused when they moved."""

        def apply(project: EpisodeProject) -> GlossaryRemoveResult:
            ctx = self._load(project)
            removed = next((row for row in ctx.learned_replacements if row.id == entry_id), None)
            if removed is None:
                return {"removed": False, "entry": None}
            if expected is not None and (removed.match, removed.replace) != expected:
                raise CodedValueError(
                    "The entry does not match the rule this item names",
                    code="glossary_entry_mismatch",
                )
            kept = [row for row in ctx.learned_replacements if row.id != entry_id]
            self._store_learned(project, ctx, kept)
            return {"removed": True, "entry": _row_view(removed)}

        return ContextChange("remove from word list", "remove_glossary_entry", apply)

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

    def require_idle(self) -> None:
        if merge_base_in_progress(self.ws.project.workspace_path()):
            raise CodedValueError(JOB_RUNNING_MESSAGE, code="job_running")

    def plan_apply(self, project: EpisodeProject, expected_plan_token: str | None) -> GlossaryPlan:
        plan = plan_glossary_fixes(project, self._load(), only_learned=True)
        if expected_plan_token is not None and expected_plan_token != plan.token:
            raise WordListPlanStaleError()
        return plan

    def apply_result(
        self, plan: GlossaryPlan, *, dry_run: bool, applied: bool
    ) -> GlossaryApplyResult:
        project = self.ws.project
        gate = REFINE_GATE.report(project, self.ws.effective_config())
        return {
            "changed": plan.count,
            "transcripts": [
                {
                    "track_id": fixes.transcript.track_id,
                    "source_id": fixes.transcript.source_id,
                    "name": self._transcript_name(fixes.transcript.track_id),
                    "changed": fixes.count,
                }
                for fixes in plan.transcripts
                if fixes.count
            ],
            "bleed_copies": plan.bleed_count,
            "held_back": plan.held_back,
            "held_back_unknown": plan.held_back_unknown,
            "refine_stale": bool(gate["stale"] or (gate["clear"] and plan.count and not applied)),
            "plan_token": plan.token,
            "dry_run": dry_run,
        }

    def _transcript_name(self, track_id: str) -> str:
        track = self.ws.project.track_by_id(track_id)
        return track.label if track is not None and track.label else track_id
