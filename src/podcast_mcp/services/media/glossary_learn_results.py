from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.edits.glossary_learn import GlossarySkipReason

GlossaryScope = Literal["episode"]


class GlossaryEntryView(TypedDict):
    id: str
    match: str
    replace: str
    match_type: str
    scope: GlossaryScope
    added_at: str


class GlossaryListEntryView(GlossaryEntryView):
    active: bool


class GlossarySuggestion(TypedDict):
    suggest: bool
    reason: GlossarySkipReason | None
    already: bool
    entry: GlossaryEntryView | None
    occurrences: int
    scope: GlossaryScope


class GlossaryAddResult(TypedDict):
    added: bool
    already: bool
    entry: GlossaryEntryView
    message: str


class GlossaryRemoveResult(TypedDict):
    removed: bool
    entry: GlossaryEntryView | None


class GlossaryListView(TypedDict):
    scope: GlossaryScope
    entries: list[GlossaryListEntryView]
    limit: int


class GlossaryApplyTranscript(TypedDict):
    track_id: str
    source_id: str | None
    name: str
    changed: int


class GlossaryApplyResult(TypedDict):
    changed: int
    transcripts: list[GlossaryApplyTranscript]
    bleed_copies: int
    held_back: int
    held_back_unknown: int
    refine_stale: bool
    plan_token: str
    dry_run: bool
