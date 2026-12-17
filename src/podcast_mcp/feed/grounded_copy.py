"""Pure domain logic for transcript-grounded show-note bullets and approved-clip copy (#4459)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.export.transcript import TimelineUtterance, format_clock
from podcast_mcp.util.chapter_clock import chapter_clock
from podcast_mcp.util.hashing import short_digest

GroundingIssueKind = Literal[
    "unsupported_name",
    "unsupported_number",
    "unsupported_claim",
    "timestamp_out_of_range",
    "missing_evidence",
]
BulletKind = Literal["bullet", "link_callout"]
ProposalStatus = Literal["pending", "accepted", "rejected"]

LOCAL_WINDOW_HALF_SEC = 45.0
CLIP_WINDOW_PAD_SEC = 3.0
CALLOUT_DEDUP_SEC = 10.0
CALLOUT_COVER_SEC = 15.0
MAX_BULLET_CHARS = 320
MAX_CLIP_TITLE_CHARS = 120
MAX_CLIP_POST_CHARS = 500


class GroundingIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: GroundingIssueKind
    token: str
    message: str


class ShowNoteBulletProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: BulletKind = "bullet"
    at_sec: float
    clock: str
    text: str
    source_quote: str | None = None
    status: ProposalStatus = "pending"
    grounding_issues: list[GroundingIssue] = Field(default_factory=list)
    grounded: bool = True
    created_at: str
    decided_at: str | None = None
    author: str = "agent"


class ClipCopyProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    clip_id: str
    title: str
    post: str
    start_sec: float
    end_sec: float
    clock: str
    status: ProposalStatus = "pending"
    grounding_issues: list[GroundingIssue] = Field(default_factory=list)
    grounded: bool = True
    created_at: str
    decided_at: str | None = None
    author: str = "agent"


class LinkCalloutHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at_sec: float
    end_sec: float
    clock: str
    speaker: str
    excerpt: str
    matched_phrase: str


class GroundedCopyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    show_notes: list[ShowNoteBulletProposal] = Field(default_factory=list)
    clip_copy: list[ClipCopyProposal] = Field(default_factory=list)


@dataclass(frozen=True)
class ShowNoteEntry:
    """Accepted show-note bullet passed into ``feed.notes.NotesParts``."""

    at: float
    text: str
    kind: BulletKind = "bullet"


_LINK_CALLOUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:links?|linked|linking)\s+(?:to\s+(?:it|that|this|them)\s+)?in\s+the\s+(?:show\s+|episode\s+)?notes\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:put|drop|add|include|leave|throw)\s+(?:a\s+link|links?|that|it|this)\s+in\s+the\s+(?:show\s+|episode\s+)?notes\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:link|links|linked)\s+(?:below|in\s+the\s+description)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:check|see|find)\s+(?:it|that|the\s+link|links?)\s+in\s+the\s+(?:show\s+|episode\s+)?notes\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:in\s+the\s+show\s+notes|in\s+the\s+episode\s+notes)\b",
        re.IGNORECASE,
    ),
)

_STOP_WORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "again",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "don",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "get",
        "got",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "him",
        "his",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "like",
        "make",
        "many",
        "may",
        "me",
        "might",
        "more",
        "most",
        "much",
        "my",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "really",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

_META_FRAMING_WORDS = frozenset(
    {
        "bullet",
        "callout",
        "clip",
        "covers",
        "cover",
        "describe",
        "describes",
        "discuss",
        "discusses",
        "discussion",
        "episode",
        "explain",
        "explains",
        "guest",
        "highlight",
        "highlights",
        "host",
        "hosts",
        "key",
        "link",
        "linked",
        "links",
        "listen",
        "mention",
        "mentioned",
        "mentions",
        "note",
        "notes",
        "podcast",
        "point",
        "resource",
        "share",
        "shares",
        "show",
        "speaker",
        "story",
        "takeaway",
        "talk",
        "talks",
        "topic",
        "walk",
        "walks",
    }
)

_NUMBER_WORDS: dict[str, str] = {
    "zero": "0",
    "one": "1",
    "first": "1",
    "two": "2",
    "second": "2",
    "three": "3",
    "third": "3",
    "four": "4",
    "fourth": "4",
    "five": "5",
    "fifth": "5",
    "six": "6",
    "sixth": "6",
    "seven": "7",
    "seventh": "7",
    "eight": "8",
    "eighth": "8",
    "nine": "9",
    "ninth": "9",
    "ten": "10",
    "tenth": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "sixty": "60",
    "seventy": "70",
    "eighty": "80",
    "ninety": "90",
    "hundred": "100",
    "thousand": "1000",
    "million": "1000000",
    "billion": "1000000000",
    "half": "0.5",
    "quarter": "0.25",
    "dozen": "12",
}

_DIGIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])[$€£]?\d+(?:,\d{3})*(?:\.\d+)?(?:%|(?:x|X|k|K|m|M|b|B|st|nd|rd|th)?\b)"
)
_URL_OR_DOMAIN_RE = re.compile(
    r"\b(?:https?://[^\s,)\]]+|(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|ai|co|app|studio|edu|gov|tv|fm)(?:/[^\s,)\]]*)?)\b",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{2,}\b")
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,}(?:-\d+|\d+)?\b")
_PROPER_SPAN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z][a-zA-Z0-9'-]+(?:\s+[A-Z][a-zA-Z0-9'-]+)*)")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")


def make_proposal_id(prefix: str, *parts: str) -> str:
    """Deterministic short id from prefix and distinguishing parts."""
    return f"{prefix}_{short_digest('|'.join(parts), 10)}"


def clean_plain_copy(text: str, *, max_chars: int) -> str:
    """Normalize whitespace and trim to ``max_chars`` on a word boundary."""
    collapsed = " ".join(text.split()).strip()
    if len(collapsed) <= max_chars:
        return collapsed
    cut = collapsed[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut}…" if cut else collapsed[: max_chars - 1] + "…"


def detect_link_callouts(utterances: Sequence[TimelineUtterance]) -> list[LinkCalloutHit]:
    """Find explicit 'link in the notes' callouts in timeline-clock utterances."""
    hits: list[LinkCalloutHit] = []
    for u in utterances:
        text = " ".join(u.text.split()).strip()
        if not text:
            continue
        matched: str | None = None
        for pattern in _LINK_CALLOUT_PATTERNS:
            m = pattern.search(text)
            if m is not None:
                matched = m.group(0)
                break
        if matched is None:
            continue
        if hits and (u.start - hits[-1].at_sec) <= CALLOUT_DEDUP_SEC:
            continue
        hits.append(
            LinkCalloutHit(
                at_sec=round(max(0.0, float(u.start)), 2),
                end_sec=round(max(float(u.start), float(u.end)), 2),
                clock=format_clock(u.start),
                speaker=u.speaker,
                excerpt=clean_plain_copy(text, max_chars=220),
                matched_phrase=matched,
            )
        )
    return hits


def extract_link_callout_bullets(
    utterances: Sequence[TimelineUtterance],
    *,
    existing_at_secs: Sequence[float] = (),
) -> list[dict[str, object]]:
    """Build pending ``link_callout`` bullet inputs for any uncovered callout in the transcript."""
    out: list[dict[str, object]] = []
    for hit in detect_link_callouts(utterances):
        if any(abs(hit.at_sec - existing) <= CALLOUT_COVER_SEC for existing in existing_at_secs):
            continue
        out.append(
            {
                "kind": "link_callout",
                "at_sec": hit.at_sec,
                "text": clean_plain_copy(hit.excerpt, max_chars=MAX_BULLET_CHARS),
                "source_quote": hit.excerpt,
            }
        )
    return out


def _stem(word: str) -> str:
    w = word.lower().strip("'-")
    if w.endswith("'s"):
        w = w[:-2]
    for suffix in ("ingly", "edly", "ing", "ied", "ies", "ed", "es", "ly", "s"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            base = w[: -len(suffix)]
            if suffix == "ies":
                return base + "y"
            if suffix == "ied":
                return base + "y"
            return base
    return w


def _canonical_number(raw: str) -> str:
    cleaned = raw.strip().lower().lstrip("$€£").replace(",", "")
    if cleaned.endswith(("st", "nd", "rd", "th")) and cleaned[:-2].isdigit():
        cleaned = cleaned[:-2]
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1]
    if cleaned.endswith("x") and len(cleaned) > 1:
        cleaned = cleaned[:-1]
    mult = 1.0
    if cleaned.endswith("k") and len(cleaned) > 1:
        cleaned, mult = cleaned[:-1], 1_000.0
    elif cleaned.endswith("m") and len(cleaned) > 1:
        cleaned, mult = cleaned[:-1], 1_000_000.0
    elif cleaned.endswith("b") and len(cleaned) > 1:
        cleaned, mult = cleaned[:-1], 1_000_000_000.0
    try:
        val = float(cleaned) * mult
    except ValueError:
        return cleaned
    if val.is_integer():
        return str(int(val))
    return f"{val:g}"


def _extract_numbers(text: str, *, ignore_clocks: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Return ``(raw_token, canonical_value)`` pairs for numeric mentions in ``text``."""
    scrubbed = text
    for clk in ignore_clocks:
        if clk:
            scrubbed = scrubbed.replace(clk, " ")
    # Strip standalone m:ss / h:mm:ss timestamps so clock citations don't trigger number checks.
    scrubbed = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", scrubbed)
    found: list[tuple[str, str]] = []
    for match in _DIGIT_RE.finditer(scrubbed):
        raw = match.group(0)
        found.append((raw, _canonical_number(raw)))
    words = [m.group(0).lower() for m in _WORD_RE.finditer(scrubbed)]
    for word in words:
        if word in _NUMBER_WORDS:
            found.append((word, _NUMBER_WORDS[word]))
    return found


def _transcript_lexicon(
    utterances: Sequence[TimelineUtterance],
    allowed_names: Iterable[str] = (),
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Build ``(raw_lower_tokens, stemmed_tokens, number_values, phrase_texts)``."""
    raw_tokens: set[str] = set()
    stems: set[str] = set()
    numbers: set[str] = set()
    phrases: set[str] = set()

    def absorb(chunk: str) -> None:
        low = chunk.lower()
        phrases.add(low)
        for url in _URL_OR_DOMAIN_RE.findall(chunk):
            raw_tokens.add(url.lower().rstrip(".,;:!?"))
        for handle in _HANDLE_RE.findall(chunk):
            raw_tokens.add(handle.lower())
        for w in _WORD_RE.findall(chunk):
            wl = w.lower()
            raw_tokens.add(wl)
            if wl.endswith("'s"):
                raw_tokens.add(wl[:-2])
            stems.add(_stem(wl))
        for _, canon in _extract_numbers(chunk):
            numbers.add(canon)

    for u in utterances:
        absorb(u.text)
        if u.speaker:
            absorb(u.speaker)
    for name in allowed_names:
        if name:
            absorb(name)
    return raw_tokens, stems, numbers, phrases


def _sentence_starts(text: str) -> set[int]:
    starts = {0}
    for m in re.finditer(r"(?:[.!?]\s+|\n+)", text):
        starts.add(m.end())
    return starts


def _extract_name_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        cleaned = token.strip(" .,;:!?()[]\"'")
        if not cleaned or cleaned.lower() in seen:
            return
        seen.add(cleaned.lower())
        candidates.append(cleaned)

    for m in _URL_OR_DOMAIN_RE.finditer(text):
        add(m.group(0))
    for m in _HANDLE_RE.finditer(text):
        add(m.group(0))
    for m in _ACRONYM_RE.finditer(text):
        tok = m.group(0)
        if tok not in {"I", "A", "US", "UK", "OK"}:
            add(tok)

    starts = _sentence_starts(text)
    for m in _PROPER_SPAN_RE.finditer(text):
        span = m.group(1)
        words = span.split()
        is_start = m.start() in starts
        if len(words) >= 2:
            # Drop leading sentence-start stop word ("The Acme Corp" -> "Acme Corp").
            if is_start and words[0].lower() in (_STOP_WORDS | _META_FRAMING_WORDS):
                span = " ".join(words[1:])
                words = span.split()
            if len(words) >= 2 or (words and words[0].lower() not in _STOP_WORDS):
                add(span)
        elif not is_start:
            low = words[0].lower()
            if low not in _STOP_WORDS and low not in _META_FRAMING_WORDS and len(low) >= 2:
                add(words[0])
    return candidates


def _is_name_supported(
    candidate: str,
    raw_tokens: set[str],
    stems: set[str],
    phrases: set[str],
) -> bool:
    low = candidate.lower().rstrip(".,;:!?")
    if low in raw_tokens or any(low in p for p in phrases):
        return True
    if low.endswith("'s") and low[:-2] in raw_tokens:
        return True
    parts = [w.lower().rstrip("'s") for w in _WORD_RE.findall(candidate)]
    if not parts:
        return True
    # Every substantive part of a multi-word proper noun must appear in the grounded lexicon.
    meaningful = [p for p in parts if p not in _STOP_WORDS]
    if not meaningful:
        return True
    return all(p in raw_tokens or _stem(p) in stems for p in meaningful)


def _content_stems(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in _WORD_RE.finditer(text):
        raw = m.group(0)
        low = raw.lower()
        if len(low) < 3 or low in _STOP_WORDS or low in _META_FRAMING_WORDS or low in _NUMBER_WORDS:
            continue
        st = _stem(low)
        if st in _STOP_WORDS or st in _META_FRAMING_WORDS or st in seen:
            continue
        seen.add(st)
        out.append((raw, st))
    return out


def _window_utterances(
    utterances: Sequence[TimelineUtterance],
    start_sec: float,
    end_sec: float,
) -> list[TimelineUtterance]:
    return [u for u in utterances if u.end >= start_sec and u.start <= end_sec]


def _check_text_against_window(
    text: str,
    local_utterances: Sequence[TimelineUtterance],
    episode_utterances: Sequence[TimelineUtterance],
    *,
    allowed_names: Iterable[str] = (),
    ignore_clocks: Iterable[str] = (),
    require_local_numbers: bool = False,
) -> list[GroundingIssue]:
    issues: list[GroundingIssue] = []
    local_raw, local_stems, local_nums, local_phrases = _transcript_lexicon(
        local_utterances, allowed_names
    )
    ep_raw, ep_stems, ep_nums, ep_phrases = _transcript_lexicon(episode_utterances, allowed_names)

    # 1. Numbers
    allowed_nums = local_nums if require_local_numbers else (local_nums | ep_nums)
    seen_num: set[str] = set()
    for raw_num, canon in _extract_numbers(text, ignore_clocks=ignore_clocks):
        if canon in allowed_nums or canon in seen_num:
            continue
        seen_num.add(canon)
        scope = "this clip's transcript" if require_local_numbers else "the transcript"
        issues.append(
            GroundingIssue(
                kind="unsupported_number",
                token=raw_num,
                message=f"Number {raw_num!r} does not appear in {scope}.",
            )
        )

    # 2. Proper names, domains, handles, acronyms
    name_raw = local_raw if require_local_numbers else ep_raw
    name_stems = local_stems if require_local_numbers else ep_stems
    name_phrases = local_phrases if require_local_numbers else ep_phrases
    flagged_name_stems: set[str] = set()
    for cand in _extract_name_candidates(text):
        if _is_name_supported(cand, name_raw, name_stems, name_phrases):
            continue
        scope = "this clip's transcript" if require_local_numbers else "the transcript or roster"
        issues.append(
            GroundingIssue(
                kind="unsupported_name",
                token=cand,
                message=f"Name or reference {cand!r} is not supported by {scope}.",
            )
        )
        for w in _WORD_RE.findall(cand):
            flagged_name_stems.add(_stem(w))

    # 3. Local claim grounding (meaningful content word overlap)
    content = _content_stems(text)
    if content:
        matched_local = [raw for raw, st in content if st in local_stems]
        missing_everywhere = [
            raw
            for raw, st in content
            if st not in local_stems and st not in ep_stems and st not in flagged_name_stems
        ]
        ratio = len(matched_local) / len(content)
        if len(matched_local) == 0 or (len(content) >= 3 and ratio < 0.25 and missing_everywhere):
            sample = ", ".join(missing_everywhere[:4] or [raw for raw, _ in content[:3]])
            issues.append(
                GroundingIssue(
                    kind="unsupported_claim",
                    token=sample,
                    message=(
                        f"Claim terms ({sample}) are not supported by the transcript at this timestamp."
                    ),
                )
            )
    return issues


def check_bullet_grounding(
    text: str,
    at_sec: float,
    utterances: Sequence[TimelineUtterance],
    *,
    duration_sec: float | None = None,
    allowed_names: Iterable[str] = (),
) -> list[GroundingIssue]:
    """Validate a proposed show-note bullet and timestamp against audible timeline utterances."""
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return [
            GroundingIssue(
                kind="missing_evidence",
                token="",
                message="Show-note bullet text is empty.",
            )
        ]
    max_end = max((u.end for u in utterances), default=0.0)
    upper = max(max_end, duration_sec or 0.0)
    if not math.isfinite(at_sec) or at_sec < 0.0 or (upper > 0.0 and at_sec > upper + 1.0):
        return [
            GroundingIssue(
                kind="timestamp_out_of_range",
                token=str(at_sec),
                message=f"Timestamp {at_sec:.1f}s is outside the episode timeline (0-{upper:.1f}s).",
            )
        ]
    local = _window_utterances(
        utterances,
        max(0.0, at_sec - LOCAL_WINDOW_HALF_SEC),
        at_sec + LOCAL_WINDOW_HALF_SEC,
    )
    if not local:
        return [
            GroundingIssue(
                kind="missing_evidence",
                token=format_clock(at_sec),
                message=f"No audible transcript found near {format_clock(at_sec)}.",
            )
        ]
    return _check_text_against_window(
        cleaned,
        local,
        utterances,
        allowed_names=allowed_names,
        ignore_clocks=(format_clock(at_sec), chapter_clock(at_sec)),
        require_local_numbers=False,
    )


def check_clip_copy_grounding(
    title: str,
    post: str,
    start_sec: float,
    end_sec: float,
    utterances: Sequence[TimelineUtterance],
    *,
    allowed_names: Iterable[str] = (),
) -> list[GroundingIssue]:
    """Validate proposed clip title and short post against that clip's transcript span."""
    combined_title = " ".join(title.split()).strip()
    combined_post = " ".join(post.split()).strip()
    if not combined_title or not combined_post:
        return [
            GroundingIssue(
                kind="missing_evidence",
                token="",
                message="Clip copy requires both a non-empty title and a short post.",
            )
        ]
    local = _window_utterances(
        utterances,
        max(0.0, start_sec - CLIP_WINDOW_PAD_SEC),
        end_sec + CLIP_WINDOW_PAD_SEC,
    )
    if not local:
        return [
            GroundingIssue(
                kind="missing_evidence",
                token=f"{format_clock(start_sec)}-{format_clock(end_sec)}",
                message=(
                    f"No audible transcript found in clip span "
                    f"{format_clock(start_sec)}-{format_clock(end_sec)}."
                ),
            )
        ]
    combined = f"{combined_title}. {combined_post}"
    return _check_text_against_window(
        combined,
        local,
        local,
        allowed_names=allowed_names,
        ignore_clocks=(
            format_clock(start_sec),
            format_clock(end_sec),
            chapter_clock(start_sec),
            chapter_clock(end_sec),
        ),
        require_local_numbers=True,
    )
