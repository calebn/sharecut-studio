from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from podcast_mcp.edits.glossary_match import (
    TokenIndex,
    build_token_index,
    corrected_text,
    find_glossary_phrase_matches,
    find_glossary_word_matches,
    normalised_preserve,
    reads_as_replaced,
)
from podcast_mcp.edits.transcript_correct import (
    CutWordFix,
    apply_corrections_to_transcript,
    rewrite_cut_words,
    said_tokens,
)
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.transcript_sync import all_words
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.transcript import TranscriptWords
from podcast_mcp.project.transcript_context import ReplacementRule, TranscriptContext


def in_skip_span(start: float, ctx: TranscriptContext) -> bool:
    return any(span.start_sec <= start < span.end_sec for span in ctx.skip_spans)


def _only_unknown(words: list[TranscriptWord]) -> bool:
    return not any(w.text_source in ("person", "agent") for w in words)


@dataclass(frozen=True)
class GlossaryHit:
    start: int
    end: int
    replacement: str


def _rule_candidates(
    tr_words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex,
    ctx: TranscriptContext,
) -> list[GlossaryHit]:
    if rule.match_type == "word":
        found = find_glossary_word_matches(tr_words, rule, preserve, index)
    else:
        found = find_glossary_phrase_matches(tr_words, rule, preserve, index)
    return [
        GlossaryHit(start, end, repl)
        for start, end, repl in found
        if not in_skip_span(tr_words[start].start, ctx)
        and not any(w.ignored for w in tr_words[start : end + 1])
    ]


def _is_held_back(tr_words: list[TranscriptWord], rule: ReplacementRule, hit: GlossaryHit) -> bool:
    return rule.learned and any(w.text_is_deliberate for w in tr_words[hit.start : hit.end + 1])


def _rule_hits(
    tr_words: list[TranscriptWord],
    rule: ReplacementRule,
    preserve: set[str],
    index: TokenIndex,
    ctx: TranscriptContext,
) -> list[GlossaryHit]:
    return [
        hit
        for hit in _rule_candidates(tr_words, rule, preserve, index, ctx)
        if not _is_held_back(tr_words, rule, hit)
    ]


def count_glossary_hits(
    project: EpisodeProject, ctx: TranscriptContext, rule: ReplacementRule
) -> int:
    preserve = normalised_preserve(ctx.preserve_tokens)
    return sum(
        len(_rule_hits(tr.words, rule, preserve, build_token_index(tr.words), ctx))
        for tr in heard_transcripts(project)
    )


@dataclass
class TranscriptFixes:
    transcript: Transcript
    word_fixes: list[dict[str, Any]] = field(default_factory=list)
    phrases: list[dict[str, Any]] = field(default_factory=list)
    bleed_words: list[dict[str, Any]] = field(default_factory=list)
    bleed_phrases: list[dict[str, Any]] = field(default_factory=list)
    cut_fixes: list[dict[str, Any]] = field(default_factory=list)
    """Those in words that a cut took out, by their place in ``all_words``: Restore brings the
    words back. They are not counted, as the Script doesn't show them."""
    hits: list[tuple[GlossaryHit, ReplacementRule]] = field(default_factory=list, repr=False)

    @property
    def count(self) -> int:
        return len(self.word_fixes) + len(self.phrases)

    @property
    def bleed_count(self) -> int:
        return len(self.bleed_words) + len(self.bleed_phrases)

    def rows(self) -> list[dict[str, Any]]:
        tr = self.transcript
        ident = {"track_id": tr.track_id, "source_id": tr.source_id}
        return [
            *({**ident, "kind": "word", **item} for item in self.word_fixes),
            *({**ident, "kind": "phrase", **item} for item in self.phrases),
        ]


def _bounds(item: Mapping[str, Any]) -> tuple[int, int]:
    if "word_index" in item:
        return int(item["word_index"]), int(item["word_index"])
    return int(item["start_word_index"]), int(item["end_word_index"])


@dataclass
class GlossaryPlan:
    transcripts: list[TranscriptFixes] = field(default_factory=list)
    held_back: int = 0
    held_back_unknown: int = 0
    learned_ids: tuple[str, ...] = ()
    token: str = ""

    @property
    def count(self) -> int:
        return sum(fixes.count for fixes in self.transcripts)

    @property
    def bleed_count(self) -> int:
        return sum(fixes.bleed_count for fixes in self.transcripts)

    def rows(self) -> list[dict[str, Any]]:
        return [row for fixes in self.transcripts for row in fixes.rows()]


def _plan_token(plan: GlossaryPlan) -> str:
    entries = []
    for fixes in plan.transcripts:
        tr = fixes.transcript
        for item in (*fixes.word_fixes, *fixes.phrases, *fixes.bleed_words, *fixes.bleed_phrases):
            first, last = _bounds(item)
            before = " ".join(w.text for w in tr.words[first : last + 1])
            entry = [tr.track_id, tr.source_id or "", first, last, before, item["text"]]
            entries.append([*entry, "bleed"] if item.get("bleed") else entry)
    entries.sort()
    body = json.dumps([entries, sorted(plan.learned_ids)], ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def plan_transcript(
    tr: Transcript,
    rules: list[ReplacementRule],
    preserve: set[str],
    ctx: TranscriptContext,
    token_index: TokenIndex,
    *,
    only_learned: bool,
) -> tuple[TranscriptFixes, int, int]:
    fixes = TranscriptFixes(tr)
    held = 0
    held_unknown = 0
    held_words: set[int] = set()
    claimed: set[int] = set()
    for rule in rules:
        learned_mark: dict[str, Any] = {"learned": True} if rule.learned else {}
        for hit in _rule_candidates(tr.words, rule, preserve, token_index, ctx):
            span = range(hit.start, hit.end + 1)
            if any(i in claimed for i in span):
                continue
            if _is_held_back(tr.words, rule, hit):
                if held_words.isdisjoint(span):
                    held += 1
                    held_unknown += _only_unknown(tr.words[hit.start : hit.end + 1])
                held_words.update(span)
                continue
            claimed.update(span)
            if only_learned and not rule.learned:
                continue
            fixes.hits.append((hit, rule))
            if rule.match_type == "word":
                fixes.word_fixes.append(
                    {
                        "word_index": hit.start,
                        "text": hit.replacement,
                        "match": rule.match,
                        **learned_mark,
                    }
                )
            else:
                fixes.phrases.append(
                    {
                        "start_word_index": hit.start,
                        "end_word_index": hit.end,
                        "text": hit.replacement,
                        "match": rule.match,
                        **learned_mark,
                    }
                )
    if fixes.count and tr.archived_words:
        fixes.cut_fixes = _cut_word_fixes(tr, rules, preserve, ctx, only_learned=only_learned)
    return fixes, held, held_unknown


def _cut_word_fixes(
    tr: Transcript,
    rules: list[ReplacementRule],
    preserve: set[str],
    ctx: TranscriptContext,
    *,
    only_learned: bool,
) -> list[dict[str, Any]]:
    entries = all_words(tr)
    words = TranscriptWords(word for word, _cut in entries)
    whole = tr.model_copy(update={"words": words, "archived_words": []})
    found, _held, _unknown = plan_transcript(
        whole, rules, preserve, ctx, build_token_index(words), only_learned=only_learned
    )
    return [
        item
        for item in (*found.word_fixes, *found.phrases)
        if all(entries[at][1] for at in range(_bounds(item)[0], _bounds(item)[1] + 1))
    ]


def learned_ids(ctx: TranscriptContext) -> tuple[str, ...]:
    return tuple(row.id for row in ctx.learned_replacements if ctx.learned_is_active(row))


def _is_bleed_copy(word: TranscriptWord, track_id: str) -> bool:
    return (
        word.suppressed
        and word.audibility_status == "bleed"
        and word.dominant_track == track_id
        and not word.ignored
    )


def _find_bleed_twin(
    other: Transcript,
    index: TokenIndex,
    source: Transcript,
    hit: GlossaryHit,
    old_tokens: list[str],
    ctx: TranscriptContext,
    used: set[int],
) -> int | None:
    n = len(old_tokens)
    first, last = source.words[hit.start], source.words[hit.end]
    for i in index.positions.get(old_tokens[0], []):
        span = other.words[i : i + n]
        if len(span) < n or index.tokens[i : i + n] != old_tokens:
            continue
        if not all(_is_bleed_copy(w, source.track_id) for w in span):
            continue
        if not (span[0].start < last.end and span[-1].end > first.start):
            continue
        if in_skip_span(span[0].start, ctx) or not used.isdisjoint(range(i, i + n)):
            continue
        return i
    return None


def _plan_bleed_twins(
    transcripts: list[Transcript],
    by_transcript: dict[int, TranscriptFixes],
    indexes: dict[int, TokenIndex],
    ctx: TranscriptContext,
    plan: GlossaryPlan,
) -> None:
    used: dict[int, set[int]] = {}
    for fixes in list(by_transcript.values()):
        source = fixes.transcript
        for hit, rule in fixes.hits:
            old_tokens = indexes[id(source)].tokens[hit.start : hit.end + 1]
            for other in transcripts:
                if other.track_id == source.track_id:
                    continue
                taken = used.setdefault(id(other), set())
                at = _find_bleed_twin(
                    other, indexes[id(other)], source, hit, old_tokens, ctx, taken
                )
                if at is None:
                    continue
                end = at + len(old_tokens) - 1
                old = other.words[at : end + 1]
                text = corrected_text(other.words, at, end, rule)
                taken.update(range(at, end + 1))
                if text == " ".join(w.text for w in old) or reads_as_replaced(
                    indexes[id(other)], at, end, rule
                ):
                    continue
                if any(w.text_is_deliberate for w in old):
                    plan.held_back += 1
                    plan.held_back_unknown += _only_unknown(old)
                    continue
                target = by_transcript.setdefault(id(other), TranscriptFixes(other))
                if rule.match_type == "word":
                    target.bleed_words.append(
                        {"word_index": at, "text": text, "match": rule.match, "bleed": True}
                    )
                else:
                    target.bleed_phrases.append(
                        {
                            "start_word_index": at,
                            "end_word_index": end,
                            "text": text,
                            "match": rule.match,
                            "bleed": True,
                        }
                    )


def plan_glossary_fixes(
    project: EpisodeProject, ctx: TranscriptContext, *, only_learned: bool = False
) -> GlossaryPlan:
    preserve = normalised_preserve(ctx.preserve_tokens)
    rules = ctx.glossary_rules()
    plan = GlossaryPlan(learned_ids=learned_ids(ctx))
    heard = heard_transcripts(project)
    stored = {id(view): tr for view, tr in zip(heard, project.transcripts, strict=True)}
    indexes = {id(tr): build_token_index(tr.words) for tr in heard}
    by_transcript: dict[int, TranscriptFixes] = {}
    for tr in heard:
        fixes, held, held_unknown = plan_transcript(
            tr, rules, preserve, ctx, indexes[id(tr)], only_learned=only_learned
        )
        plan.held_back += held
        plan.held_back_unknown += held_unknown
        if fixes.count:
            by_transcript[id(tr)] = fixes
    if only_learned:
        _plan_bleed_twins(heard, by_transcript, indexes, ctx, plan)
    plan.transcripts = [by_transcript[id(tr)] for tr in heard if id(tr) in by_transcript]
    for fixes in plan.transcripts:
        fixes.transcript = stored[id(fixes.transcript)]
    plan.token = _plan_token(plan)
    return plan


def _hand_rule_override(item: dict[str, Any]) -> dict[str, Any]:
    return item if item.get("learned") else {**item, "override_deliberate": True}


def apply_glossary_plan(plan: GlossaryPlan) -> None:
    for fixes in plan.transcripts:
        # First, as the other fixes go by the places of the words that no cut took.
        if fixes.cut_fixes:
            cut = [
                CutWordFix(*_bounds(item), said_tokens(item["text"]), not item.get("learned"))
                for item in fixes.cut_fixes
            ]
            rewrite_cut_words(fixes.transcript, cut, source="auto", keep_evidence=True)
        apply_corrections_to_transcript(
            fixes.transcript,
            source="auto",
            words=[*map(_hand_rule_override, fixes.word_fixes), *fixes.bleed_words],
            phrases=[*map(_hand_rule_override, fixes.phrases), *fixes.bleed_phrases],
            keep_evidence=True,
        )
