"""Pure domain logic for transcript-grounded show-note bullets and approved-clip copy (#4459)."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.export.transcript import TimelineUtterance, format_clock
from podcast_mcp.feed.grounded_copy_lexicon import (
    LINK_CALLOUT_PATTERNS as _LINK_CALLOUT_PATTERNS,
)
from podcast_mcp.feed.grounded_copy_lexicon import (
    META_FRAMING_WORDS as _META_FRAMING_WORDS,
)
from podcast_mcp.feed.grounded_copy_lexicon import (
    NUMBER_WORDS as _NUMBER_WORDS,
)
from podcast_mcp.feed.grounded_copy_lexicon import (
    ONES_WORDS as _ONES_WORDS,
)
from podcast_mcp.feed.grounded_copy_lexicon import (
    STOP_WORDS as _STOP_WORDS,
)
from podcast_mcp.feed.grounded_copy_lexicon import (
    TENS_WORDS as _TENS_WORDS,
)
from podcast_mcp.util.chapter_clock import chapter_clock
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.text import cut_at_word
from podcast_mcp.util.word_spacing import compared_parts, is_unspaced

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
    removed: bool = False
    """Whether the passage it is about was cut, which keeps it out of the show notes."""


class PassageAudio(BaseModel):
    """Recorded audio that plays *lead* seconds after a bullet's time."""

    model_config = ConfigDict(extra="forbid")

    track_id: str
    source_id: str | None = None
    """None for the track's own recording, so the name holds when a cleaned copy replaces it."""
    path: str | None = None
    """The recording's file, which finds it under another name or on another track."""
    source_start: float = Field(ge=0, allow_inf_nan=False)
    source_end: float = Field(ge=0, allow_inf_nan=False)
    lead: float = Field(ge=0, allow_inf_nan=False)


class StoredShowNote(ShowNoteBulletProposal):
    """A bullet as the store keeps it."""

    passage: list[PassageAudio] = Field(default_factory=list)
    """The audio the note is about, which its time is read from."""
    removed: bool = Field(default=False, exclude=True)

    def wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"passage"}) | {"removed": self.removed}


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
    show_notes: list[StoredShowNote] = Field(default_factory=list)
    clip_copy: list[ClipCopyProposal] = Field(default_factory=list)


@dataclass(frozen=True)
class ShowNoteEntry:
    """Accepted show-note bullet passed into ``feed.notes.NotesParts``."""

    at: float
    text: str
    kind: BulletKind = "bullet"


_DIGIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])([$€£]?\d+(?:,\d{3})*(?:\.\d+)?)(%|(?:st|nd|rd|th)(?![A-Za-z0-9])|[A-Za-z]+)?"
)
_URL_OR_DOMAIN_RE = re.compile(
    r"\b(?:https?://[^\s,)\]]+|(?:[A-Za-z0-9-]+\.)+(?:com|org|net|io|dev|ai|co|app|studio|edu|gov|tv|fm)(?:/[^\s,)\]]*)?)\b",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{2,}\b")
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,}(?:-\d+|\d+)?\b")
#: Python's ``\w`` leaves out the vowel signs of these alphabets, and an accent of its own.
_VOWEL_SIGNS = (
    "\u0300-\u036f\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670\u0900-\u0dff"
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"
)
_IN_WORD = f"(?:[^\\W_]|['{_VOWEL_SIGNS}-])"
_CAPITAL = "A-Z" + "".join(
    letter for letter in map(chr, [*range(0xC0, 0x530), *range(0x1E00, 0x2000)]) if letter.isupper()
)
_PROPER_SPAN_RE = re.compile(
    f"(?<![^\\W_])([{_CAPITAL}]{_IN_WORD}+(?:\\s+[{_CAPITAL}]{_IN_WORD}+)*)"
)
#: Two letters with a Japanese kana are most often an ending or a particle, as any sentence has.
_GRAMMAR_RE = re.compile("[\u3041-\u309f].?|.[\u3041-\u309f]")
_WORD_RE = re.compile(f"[^\\W\\d_]{_IN_WORD}*")


def make_proposal_id(prefix: str, *parts: str) -> str:
    """Deterministic short id from prefix and distinguishing parts."""
    return f"{prefix}_{short_digest('|'.join(parts), 10)}"


def refuse_lone_surrogates(text: str, *, field: str = "text") -> None:
    """Reject lone UTF-16 surrogates cleanly with a coded error before serialization."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CodedValueError(
            f"{field} contains invalid Unicode surrogate characters",
            code="invalid_text",
        ) from exc


def clean_plain_copy(text: str, *, max_chars: int, field: str = "text") -> str:
    """Reject lone surrogates, strip control/format chars, normalize whitespace, and trim."""
    refuse_lone_surrogates(text, field=field)
    stripped = "".join(
        " " if ch in "\r\n\t" else ("" if unicodedata.category(ch) in ("Cc", "Cf") else ch)
        for ch in text
    )
    collapsed = " ".join(stripped.split()).strip()
    if len(collapsed) <= max_chars:
        return collapsed
    cut = cut_at_word(collapsed, max_chars - 1).rstrip(" ,;:-")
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


def _words(text: str) -> list[str]:
    return [part for word in _WORD_RE.findall(text) for part in compared_parts(word)]


def _stem(word: str) -> str:
    w = word.lower().removesuffix("'s").strip("'-")
    for suffix in ("ingly", "edly", "ing", "ied", "ies", "ed", "es", "ly", "s"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            base = w[: -len(suffix)]
            if suffix in ("ies", "ied"):
                return base + "y"
            return base
    return w


_KOREAN_RE = re.compile("[\uac00-\ud7a3]")
_ARABIC_ARTICLE_RE = re.compile("^(?:\u0648?[\u0628\u0643]?\u0627\u0644|\u0644\u0644)(?=...)")


def _stems(word: str) -> frozenset[str]:
    """The forms of *word* to look for: two words are the same when they share one.

    Outside English that is any start of two thirds of it, as other languages have endings of
    their own, and Korean puts its particles there.
    """
    if word.isascii() or is_unspaced(word):
        return frozenset({_stem(word)})
    whole = _ARABIC_ARTICLE_RE.sub("", word.lower().strip("'-"))
    least = 2 if _KOREAN_RE.match(whole) else max(3, len(whole) * 2 // 3)
    return frozenset({whole, *(whole[:end] for end in range(least, len(whole)))})


def _canonical_number(num_part: str, suffix: str) -> str:
    cleaned = num_part.strip().lower().lstrip("$€£").replace(",", "")
    suf = suffix.lower()
    mult = 1.0
    if suf == "k":
        mult = 1_000.0
    elif suf == "m":
        mult = 1_000_000.0
    elif suf == "b":
        mult = 1_000_000_000.0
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
        num_part = match.group(1)
        suffix = match.group(2) or ""
        raw = match.group(0)
        found.append((raw, _canonical_number(num_part, suffix)))
    words = [m.group(0).lower() for m in _WORD_RE.finditer(scrubbed)]
    for idx, word in enumerate(words):
        if "-" in word:
            parts = word.split("-")
            if len(parts) == 2 and parts[0] in _TENS_WORDS and parts[1] in _ONES_WORDS:
                found.append((word, str(_TENS_WORDS[parts[0]] + _ONES_WORDS[parts[1]])))
                continue
        if word in _TENS_WORDS and idx + 1 < len(words) and words[idx + 1] in _ONES_WORDS:
            found.append(
                (f"{word} {words[idx + 1]}", str(_TENS_WORDS[word] + _ONES_WORDS[words[idx + 1]]))
            )
            continue
        if word in _NUMBER_WORDS:
            if idx > 0 and words[idx - 1] in _TENS_WORDS and word in _ONES_WORDS:
                continue
            found.append((word, _NUMBER_WORDS[word]))
    return found


def _absorb_chunk(
    chunk: str,
    raw_tokens: set[str],
    stems: set[str],
    numbers: set[str],
    phrases: set[str],
) -> None:
    low = chunk.lower()
    phrases.add(low)
    for url in _URL_OR_DOMAIN_RE.findall(chunk):
        raw_tokens.add(url.lower().rstrip(".,;:!?"))
    for handle in _HANDLE_RE.findall(chunk):
        raw_tokens.add(handle.lower())
    for w in _words(chunk):
        wl = w.lower()
        raw_tokens.add(wl)
        if wl.endswith("'s"):
            raw_tokens.add(wl[:-2])
        stems |= _stems(wl)
    for _, canon in _extract_numbers(chunk):
        numbers.add(canon)


def _utterance_lexicon(
    utterances: Sequence[TimelineUtterance],
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Build lexicon strictly from spoken utterance text (excluding speaker/roster names)."""
    raw_tokens: set[str] = set()
    stems: set[str] = set()
    numbers: set[str] = set()
    phrases: set[str] = set()
    for u in utterances:
        _absorb_chunk(u.text, raw_tokens, stems, numbers, phrases)
    return raw_tokens, stems, numbers, phrases


def _roster_lexicon(
    utterances: Sequence[TimelineUtterance],
    allowed_names: Iterable[str] = (),
) -> tuple[set[str], set[str], set[str]]:
    """Build grounded name tokens/stems/phrases from speaker labels and episode/show roster."""
    raw_tokens: set[str] = set()
    stems: set[str] = set()
    numbers: set[str] = set()
    phrases: set[str] = set()
    for u in utterances:
        if u.speaker:
            _absorb_chunk(u.speaker, raw_tokens, stems, numbers, phrases)
    for name in allowed_names:
        if name:
            _absorb_chunk(name, raw_tokens, stems, numbers, phrases)
    return raw_tokens, stems, phrases


class SpokenWords(NamedTuple):
    """The words of an episode, and the names of who and what is in it."""

    spoken: tuple[set[str], set[str], set[str], set[str]]
    roster: tuple[set[str], set[str], set[str]]

    @classmethod
    def of(cls, utterances: Sequence[TimelineUtterance], names: Iterable[str]) -> SpokenWords:
        return cls(_utterance_lexicon(utterances), _roster_lexicon(utterances, names))


def _sentence_starts(text: str) -> set[int]:
    starts = {0}
    for m in re.finditer(r"(?:^|[.!?\u2026]\s+|\n+)([\u00ab\u00bf\u00a1]*)", text):
        starts |= {m.start(1), m.end()}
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


def _phrase_contains_word(phrase: str, needle: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])", phrase) is not None


def _is_name_supported(
    candidate: str,
    raw_tokens: set[str],
    stems: set[str],
    phrases: set[str],
) -> bool:
    low = candidate.lower().rstrip(".,;:!?")
    if low in raw_tokens or any(_phrase_contains_word(p, low) for p in phrases):
        return True
    base = low.removesuffix("'s")
    if base != low and base in raw_tokens:
        return True
    parts = [w.lower().removesuffix("'s") for w in _words(candidate)]
    if not parts:
        return True
    meaningful = [p for p in parts if p not in _STOP_WORDS]
    if not meaningful:
        return True
    return all(p in raw_tokens or _stems(p) & stems for p in meaningful)


def _content_stems(text: str, *, exclude_stems: set[str]) -> list[tuple[str, frozenset[str]]]:
    out: list[tuple[str, frozenset[str]]] = []
    seen: set[frozenset[str]] = set()
    skip = exclude_stems | _STOP_WORDS | _META_FRAMING_WORDS
    for raw in _words(text):
        low = raw.lower()
        if (
            _GRAMMAR_RE.fullmatch(low)
            or len(low) < (2 if is_unspaced(low) or _KOREAN_RE.match(low) else 3)
            or low in _STOP_WORDS
            or low in _META_FRAMING_WORDS
            or low in _NUMBER_WORDS
        ):
            continue
        stems = _stems(low)
        if stems & skip or stems in seen:
            continue
        seen.add(stems)
        out.append((raw, stems))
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
    episode: SpokenWords,
    *,
    ignore_clocks: Iterable[str] = (),
    require_local_numbers: bool = False,
) -> list[GroundingIssue]:
    issues: list[GroundingIssue] = []
    local_raw, local_stems, local_nums, local_phrases = _utterance_lexicon(local_utterances)
    ep_raw, ep_stems, ep_nums, ep_phrases = episode.spoken
    roster_raw, roster_stems, roster_phrases = episode.roster

    # 1. Numbers (strictly from spoken utterances, never roster names)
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

    # 2. Proper names, domains, handles, acronyms (spoken utterances + speaker/glossary roster)
    name_raw = (local_raw if require_local_numbers else ep_raw) | roster_raw
    name_stems = (local_stems if require_local_numbers else ep_stems) | roster_stems
    name_phrases = (local_phrases if require_local_numbers else ep_phrases) | roster_phrases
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
        for w in _words(cand):
            flagged_name_stems |= _stems(w)

    # 3. Local claim grounding: exclude roster-only names so mentioning Maya/show title alone cannot mask a fabricated claim.
    roster_only_stems = roster_stems - local_stems
    content = _content_stems(text, exclude_stems=roster_only_stems)
    if content:
        matched_local = [raw for raw, stems in content if stems & local_stems]
        missing_everywhere = [
            raw
            for raw, stems in content
            if not (stems & local_stems or stems & ep_stems or stems & flagged_name_stems)
        ]
        ratio = len(matched_local) / len(content)
        # Of letters taken two at a time, some stand across two words, which no one says.
        enough = 0.25 if is_unspaced(text) else 0.35
        if len(matched_local) == 0 or (len(content) >= 3 and ratio < enough and missing_everywhere):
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
    episode: SpokenWords | None = None,
) -> list[GroundingIssue]:
    """Validate a proposed show-note bullet and timestamp against audible timeline utterances.

    Pass one *episode* of the same utterances and names to check many bullets.
    """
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
    if (
        isinstance(at_sec, bool)
        or not math.isfinite(at_sec)
        or at_sec < 0.0
        or (upper > 0.0 and at_sec > upper + 1.0)
    ):
        return [
            GroundingIssue(
                kind="timestamp_out_of_range",
                token=str(at_sec),
                message=f"Timestamp {at_sec!r} is outside the episode timeline (0-{upper:.1f}s).",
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
        episode or SpokenWords.of(utterances, allowed_names),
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
        SpokenWords.of(local, allowed_names),
        ignore_clocks=(
            format_clock(start_sec),
            format_clock(end_sec),
            chapter_clock(start_sec),
            chapter_clock(end_sec),
        ),
        require_local_numbers=True,
    )
