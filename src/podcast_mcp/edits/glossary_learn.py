from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from podcast_mcp.project.transcript_context import (
    VOCABULARY_MAX_ENTRY_CHARS,
    TranscriptContext,
    clashes,
    learned_id,
    replacement_match_key,
)
from podcast_mcp.util.text import collapse_whitespace
from podcast_mcp.util.wer import normalize_token

GlossarySkipReason = Literal[
    "unchanged",
    "case_or_punctuation_only",
    "no_letters",
    "too_long",
    "expands_itself",
    "common_word",
    "preserved",
    "already",
    "conflict",
    "list_full",
]

LEARNED_LIST_LIMIT = 200
MAX_SPAN_TOKENS = 4
MIN_LETTERS_ENGLISH = 3
MIN_LETTERS_OTHER = 4
MIN_CHARS_CJK = 2
GLOSSARY_TEXT_MAX_CHARS = 200

COMMON_ENGLISH_WORDS = frozenset(
    {
        "i'm",
        "i've",
        "i'll",
        "i'd",
        "you're",
        "you've",
        "you'll",
        "you'd",
        "he's",
        "she's",
        "it's",
        "we're",
        "we've",
        "we'll",
        "we'd",
        "they're",
        "they've",
        "they'll",
        "they'd",
        "that's",
        "there's",
        "here's",
        "what's",
        "who's",
        "let's",
        "don't",
        "doesn't",
        "didn't",
        "can't",
        "won't",
        "isn't",
        "aren't",
        "wasn't",
        "weren't",
        "haven't",
        "hasn't",
        "hadn't",
        "wouldn't",
        "couldn't",
        "shouldn't",
        "a",
        "able",
        "about",
        "across",
        "actually",
        "add",
        "after",
        "again",
        "against",
        "all",
        "allow",
        "almost",
        "along",
        "already",
        "also",
        "although",
        "always",
        "am",
        "among",
        "an",
        "and",
        "another",
        "any",
        "anyone",
        "anything",
        "appear",
        "are",
        "area",
        "around",
        "as",
        "ask",
        "at",
        "back",
        "bad",
        "basically",
        "be",
        "because",
        "been",
        "before",
        "being",
        "believe",
        "best",
        "better",
        "between",
        "big",
        "body",
        "book",
        "both",
        "bring",
        "build",
        "business",
        "but",
        "buy",
        "by",
        "call",
        "can",
        "car",
        "case",
        "change",
        "child",
        "city",
        "come",
        "community",
        "company",
        "consider",
        "continue",
        "could",
        "country",
        "create",
        "cut",
        "day",
        "did",
        "die",
        "different",
        "do",
        "does",
        "doing",
        "done",
        "down",
        "during",
        "each",
        "early",
        "end",
        "enough",
        "even",
        "everyone",
        "everything",
        "expect",
        "eye",
        "face",
        "fact",
        "fall",
        "family",
        "father",
        "feel",
        "feeling",
        "few",
        "find",
        "first",
        "follow",
        "for",
        "friend",
        "from",
        "game",
        "get",
        "getting",
        "give",
        "go",
        "going",
        "good",
        "got",
        "government",
        "great",
        "group",
        "grow",
        "had",
        "hand",
        "happen",
        "has",
        "have",
        "he",
        "head",
        "hear",
        "hello",
        "her",
        "here",
        "hey",
        "high",
        "him",
        "his",
        "hold",
        "home",
        "hour",
        "house",
        "how",
        "i",
        "idea",
        "if",
        "important",
        "in",
        "include",
        "information",
        "into",
        "is",
        "issue",
        "it",
        "its",
        "job",
        "just",
        "keep",
        "kill",
        "kind",
        "know",
        "large",
        "last",
        "law",
        "lead",
        "learn",
        "least",
        "leave",
        "left",
        "less",
        "let",
        "life",
        "like",
        "line",
        "literally",
        "little",
        "live",
        "long",
        "look",
        "looking",
        "lose",
        "lot",
        "love",
        "made",
        "make",
        "man",
        "many",
        "may",
        "maybe",
        "me",
        "mean",
        "meet",
        "member",
        "might",
        "minute",
        "money",
        "month",
        "more",
        "most",
        "mother",
        "move",
        "much",
        "must",
        "my",
        "name",
        "need",
        "never",
        "new",
        "next",
        "night",
        "no",
        "not",
        "nothing",
        "now",
        "number",
        "of",
        "off",
        "offer",
        "often",
        "oh",
        "okay",
        "old",
        "on",
        "one",
        "only",
        "open",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "part",
        "pay",
        "people",
        "place",
        "play",
        "please",
        "point",
        "power",
        "president",
        "pretty",
        "problem",
        "program",
        "provide",
        "put",
        "question",
        "quite",
        "rather",
        "reach",
        "read",
        "really",
        "remain",
        "remember",
        "right",
        "room",
        "run",
        "said",
        "same",
        "say",
        "saying",
        "school",
        "see",
        "seem",
        "send",
        "serve",
        "service",
        "set",
        "shall",
        "she",
        "should",
        "show",
        "side",
        "since",
        "sit",
        "small",
        "so",
        "some",
        "someone",
        "something",
        "sorry",
        "speak",
        "spend",
        "stand",
        "state",
        "stay",
        "still",
        "stop",
        "story",
        "student",
        "such",
        "sure",
        "system",
        "take",
        "talking",
        "team",
        "tell",
        "than",
        "thanks",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "thing",
        "think",
        "thinking",
        "this",
        "those",
        "though",
        "through",
        "time",
        "to",
        "too",
        "totally",
        "toward",
        "try",
        "trying",
        "two",
        "uh",
        "um",
        "under",
        "understand",
        "until",
        "up",
        "upon",
        "us",
        "use",
        "very",
        "wait",
        "walk",
        "want",
        "was",
        "watch",
        "water",
        "way",
        "we",
        "week",
        "well",
        "went",
        "were",
        "what",
        "when",
        "where",
        "whether",
        "which",
        "while",
        "who",
        "why",
        "will",
        "win",
        "with",
        "within",
        "without",
        "woman",
        "word",
        "work",
        "world",
        "would",
        "write",
        "yeah",
        "year",
        "yes",
        "you",
        "young",
        "your",
    }
)

_CJK = re.compile("[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_EDGE_LEAD = re.compile(r"^[^\w']+")
_EDGE_TRAIL = re.compile(r"[^\w']+$")


@dataclass(frozen=True)
class ExistingRule:
    match: str
    replace: str
    learned: bool


@dataclass(frozen=True)
class Judgement:
    suggest: bool
    reason: GlossarySkipReason | None
    match: str
    replace: str
    match_type: str
    id: str
    existing: ExistingRule | None = None

    @property
    def already(self) -> bool:
        return self.reason == "already"


def _strip_edges(text: str) -> str:
    return _EDGE_TRAIL.sub("", _EDGE_LEAD.sub("", text)).strip()


def _trim_to_difference(heard: list[str], corrected: list[str]) -> tuple[list[str], list[str]]:
    start = 0
    while (
        start < len(heard)
        and start < len(corrected)
        and normalize_token(heard[start]) == normalize_token(corrected[start])
    ):
        start += 1
    heard, corrected = heard[start:], corrected[start:]
    while heard and corrected and normalize_token(heard[-1]) == normalize_token(corrected[-1]):
        heard, corrected = heard[:-1], corrected[:-1]
    return heard, corrected


def _bare(token: str) -> str:
    return normalize_token(token).replace("'", "")


def _contains_sequence(haystack: list[str], needle: list[str]) -> bool:
    size = len(needle)
    return any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def _is_english(ctx: TranscriptContext) -> bool:
    return any(lang.lower().split("-")[0] == "en" for lang in ctx.languages)


def _is_common(heard_tokens: list[str], ctx: TranscriptContext) -> bool:
    english = _is_english(ctx)
    if len(heard_tokens) == 1:
        token = heard_tokens[0]
        letters = sum(ch.isalpha() for ch in token)
        if _CJK.search(token):
            minimum = MIN_CHARS_CJK
        else:
            minimum = MIN_LETTERS_ENGLISH if english else MIN_LETTERS_OTHER
        if letters < minimum:
            return True
    fillers = {replacement_match_key(t) for t in ctx.filler_tokens}
    if " ".join(heard_tokens) in fillers:
        return True
    return english and all(tok in COMMON_ENGLISH_WORDS for tok in heard_tokens)


def _existing_rules(ctx: TranscriptContext) -> list[ExistingRule]:
    hand = [ExistingRule(r.match, r.replace, False) for r in ctx.replacements]
    learned = [ExistingRule(r.match, r.replace, True) for r in ctx.learned_replacements]
    return [*hand, *learned]


def _clash(
    key: str, replace: str, ctx: TranscriptContext
) -> tuple[GlossarySkipReason, ExistingRule] | None:
    replace_key = replacement_match_key(replace)
    chained: ExistingRule | None = None
    for rule in _existing_rules(ctx):
        rule_key = replacement_match_key(rule.match)
        if rule_key == key:
            return ("already" if rule.replace.strip() == replace else "conflict"), rule
        if chained is None and clashes(key, replace_key, rule):
            chained = rule
    return ("conflict", chained) if chained is not None else None


def _same_pair(key: str, replace: str, ctx: TranscriptContext) -> ExistingRule | None:
    for rule in _existing_rules(ctx):
        if replacement_match_key(rule.match) == key and rule.replace.strip() == replace:
            return rule
    return None


def judge(
    heard: str,
    corrected: str,
    ctx: TranscriptContext,
) -> Judgement:
    match = ""
    replace = ""

    def verdict(
        reason: GlossarySkipReason | None, existing: ExistingRule | None = None
    ) -> Judgement:
        key = replacement_match_key(match)
        return Judgement(
            suggest=reason is None,
            reason=reason,
            match=match,
            replace=replace,
            match_type="word" if len(match.split()) == 1 else "homophone",
            id=learned_id(key, replace),
            existing=existing,
        )

    if max(len(heard), len(corrected)) > GLOSSARY_TEXT_MAX_CHARS:
        return verdict("too_long")
    heard_text = collapse_whitespace(heard)
    corrected_text = collapse_whitespace(corrected)
    heard_tokens, corrected_tokens = _trim_to_difference(heard_text.split(), corrected_text.split())
    match = _strip_edges(" ".join(heard_tokens))
    replace = _strip_edges(" ".join(corrected_tokens))
    if heard_text == corrected_text:
        return verdict("unchanged")
    if not heard_text.strip():
        match, replace = "", _strip_edges(corrected_text)
        return verdict("no_letters")
    if not heard_tokens and not corrected_tokens:
        match, replace = heard_text, corrected_text
        return verdict("case_or_punctuation_only")
    if not heard_tokens:
        match, replace = _strip_edges(heard_text), _strip_edges(corrected_text)
        return verdict("expands_itself")
    if [_bare(t) for t in heard_tokens] == [_bare(t) for t in corrected_tokens]:
        return verdict("case_or_punctuation_only")
    if not any(ch.isalpha() for ch in replace) or not replacement_match_key(match):
        return verdict("no_letters")
    if (
        max(len(match.split()), len(replace.split())) > MAX_SPAN_TOKENS
        or max(len(match), len(replace)) > VOCABULARY_MAX_ENTRY_CHARS
    ):
        return verdict("too_long")
    key = replacement_match_key(match)
    if _contains_sequence(replacement_match_key(replace).split(), key.split()):
        return verdict("expands_itself")
    same = _same_pair(key, replace, ctx)
    if same is not None:
        return verdict("already", same)
    if _is_common(key.split(), ctx):
        return verdict("common_word")
    preserved = {normalize_token(t) for t in ctx.preserve_tokens}
    if preserved.intersection(key.split()):
        return verdict("preserved")
    clash = _clash(key, replace, ctx)
    if clash is not None:
        return verdict(clash[0], clash[1])
    if len(ctx.learned_replacements) >= LEARNED_LIST_LIMIT:
        return verdict("list_full")
    return verdict(None)
