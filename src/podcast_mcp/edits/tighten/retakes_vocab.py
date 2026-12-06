"""Static vocabulary tables and pure text helpers for separated retake detection."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from difflib import SequenceMatcher

_RESTART_MARKER_RE = re.compile(r"(?:[-\u2013\u2014]|\.\.\.|\u2026)$")

_ABBREVIATIONS = frozenset(
    {
        "mr.",
        "mrs.",
        "ms.",
        "dr.",
        "prof.",
        "sr.",
        "jr.",
        "st.",
        "vs.",
        "etc.",
        "e.g.",
        "i.e.",
        "u.s.",
        "u.k.",
        "a.m.",
        "p.m.",
        "inc.",
        "ltd.",
        "fig.",
        "no.",
    }
)

_EXPLICIT_RETAKE_PHRASES: tuple[tuple[str, ...], ...] = (
    ("let", "me", "try", "that", "again"),
    ("let", "me", "say", "that", "again"),
    ("let", "me", "do", "that", "again"),
    ("let", "me", "take", "that", "again"),
    ("let's", "try", "that", "again"),
    ("let's", "say", "that", "again"),
    ("let's", "do", "that", "again"),
    ("let's", "take", "that", "again"),
    ("let", "me", "try", "again"),
    ("let", "me", "redo", "that"),
    ("let", "me", "start", "over"),
    ("let's", "try", "again"),
    ("let's", "redo", "that"),
    ("let's", "start", "over"),
    ("one", "more", "time"),
    ("from", "the", "top"),
    ("try", "that", "again"),
    ("say", "that", "again"),
    ("do", "that", "again"),
    ("scratch", "that"),
    ("redo", "that"),
    ("take", "two"),
    ("take", "three"),
    ("take", "four"),
    ("start", "over"),
)

_BASE_CUE_PHRASES: tuple[tuple[str, ...], ...] = (
    *_EXPLICIT_RETAKE_PHRASES,
    ("hold", "on"),
    ("hang", "on"),
    ("never", "mind"),
    ("excuse", "me"),
    ("pardon", "me"),
    ("my", "bad"),
    ("i", "mean"),
    ("or", "rather"),
)

_NEGATIVE_ANSWER_WORDS = frozenset({"no", "nope", "nah"})

_HESITATION_CUE_WORDS = frozenset(
    {
        "um",
        "uh",
        "er",
        "ah",
        "erm",
        "uhm",
        "hmm",
        "hm",
    }
)

_REPAIR_CUE_WORDS = frozenset(
    {
        "wait",
        "sorry",
        "oops",
        "whoops",
        "actually",
        "no",
        "nope",
        "nah",
        "redo",
        "retry",
        "again",
        "restart",
        "nevermind",
        "pardon",
    }
)

_BASE_CUE_WORDS = _HESITATION_CUE_WORDS | _REPAIR_CUE_WORDS

_TRAILING_STUMBLE_STOPWORDS = frozenset({"i", "we", "you", "it", "the", "a", "an", "to", "that"})

_TRAILING_CONTRAST_NEGATORS = frozenset({"not", "no", "never", "neither", "nor"})

_NEGATION_WORDS = frozenset(
    {
        "no",
        "not",
        "never",
        "none",
        "neither",
        "nor",
        "cannot",
        "ain't",
        "aint",
        "aren't",
        "arent",
        "can't",
        "cant",
        "couldn't",
        "couldnt",
        "didn't",
        "didnt",
        "doesn't",
        "doesnt",
        "don't",
        "dont",
        "hadn't",
        "hadnt",
        "hasn't",
        "hasnt",
        "haven't",
        "havent",
        "isn't",
        "isnt",
        "mustn't",
        "mustnt",
        "needn't",
        "neednt",
        "shan't",
        "shant",
        "shouldn't",
        "shouldnt",
        "wasn't",
        "wasnt",
        "weren't",
        "werent",
        "won't",
        "wont",
        "wouldn't",
        "wouldnt",
    }
)

_CLOSED_CLASS_CONTRAST_WORDS = frozenset(
    {
        "i",
        "me",
        "my",
        "mine",
        "you",
        "your",
        "yours",
        "we",
        "us",
        "our",
        "ours",
        "they",
        "them",
        "their",
        "theirs",
        "he",
        "him",
        "his",
        "she",
        "her",
        "hers",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "here",
        "there",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "whose",
        "why",
        "how",
        "am",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "do",
        "does",
        "did",
        "doing",
        "done",
        "have",
        "has",
        "had",
        "having",
        "can",
        "could",
        "will",
        "would",
        "shall",
        "should",
        "may",
        "might",
        "must",
        "and",
        "or",
        "but",
        "if",
        "then",
        "than",
        "because",
        "while",
        "although",
        "though",
        "unless",
        "until",
        "since",
        "whether",
        "for",
        "by",
        "of",
        "at",
        "as",
        "in",
        "into",
        "out",
        "on",
        "onto",
        "off",
        "up",
        "down",
        "to",
        "from",
        "before",
        "after",
        "with",
        "without",
        "over",
        "under",
        "above",
        "below",
        "inside",
        "outside",
        "between",
        "through",
        "during",
        "about",
        "around",
        "against",
        "across",
        "toward",
        "towards",
        "all",
        "some",
        "every",
        "each",
        "no",
        "any",
        "more",
        "less",
        "most",
        "least",
        "many",
        "few",
        "both",
        "either",
        "neither",
        "none",
        "just",
        "so",
        "too",
        "very",
    }
)

_CONTRACTION_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "i'm": ("i", "am"),
    "im": ("i", "am"),
    "you're": ("you", "are"),
    "youre": ("you", "are"),
    "we're": ("we", "are"),
    "they're": ("they", "are"),
    "theyre": ("they", "are"),
    "he's": ("he", "is"),
    "hes": ("he", "is"),
    "she's": ("she", "is"),
    "shes": ("she", "is"),
    "it's": ("it", "is"),
    "that's": ("that", "is"),
    "thats": ("that", "is"),
    "there's": ("there", "is"),
    "theres": ("there", "is"),
    "here's": ("here", "is"),
    "heres": ("here", "is"),
    "what's": ("what", "is"),
    "whats": ("what", "is"),
    "who's": ("who", "is"),
    "whos": ("who", "is"),
    "where's": ("where", "is"),
    "wheres": ("where", "is"),
    "when's": ("when", "is"),
    "whens": ("when", "is"),
    "how's": ("how", "is"),
    "hows": ("how", "is"),
    "i've": ("i", "have"),
    "ive": ("i", "have"),
    "you've": ("you", "have"),
    "youve": ("you", "have"),
    "we've": ("we", "have"),
    "weve": ("we", "have"),
    "they've": ("they", "have"),
    "theyve": ("they", "have"),
    "i'll": ("i", "will"),
    "you'll": ("you", "will"),
    "we'll": ("we", "will"),
    "they'll": ("they", "will"),
    "he'll": ("he", "will"),
    "she'll": ("she", "will"),
    "it'll": ("it", "will"),
    "i'd": ("i", "would"),
    "you'd": ("you", "would"),
    "we'd": ("we", "would"),
    "they'd": ("they", "would"),
    "he'd": ("he", "would"),
    "she'd": ("she", "would"),
    "let's": ("let", "us"),
    "lets": ("let", "us"),
    "cannot": ("can", "not"),
    "can't": ("can", "not"),
    "cant": ("can", "not"),
    "don't": ("do", "not"),
    "dont": ("do", "not"),
    "won't": ("will", "not"),
    "wont": ("will", "not"),
    "isn't": ("is", "not"),
    "isnt": ("is", "not"),
    "wasn't": ("was", "not"),
    "wasnt": ("was", "not"),
    "aren't": ("are", "not"),
    "arent": ("are", "not"),
    "weren't": ("were", "not"),
    "werent": ("were", "not"),
    "didn't": ("did", "not"),
    "didnt": ("did", "not"),
    "doesn't": ("does", "not"),
    "doesnt": ("does", "not"),
    "haven't": ("have", "not"),
    "havent": ("have", "not"),
    "hasn't": ("has", "not"),
    "hasnt": ("has", "not"),
    "hadn't": ("had", "not"),
    "hadnt": ("had", "not"),
    "wouldn't": ("would", "not"),
    "wouldnt": ("would", "not"),
    "couldn't": ("could", "not"),
    "couldnt": ("could", "not"),
    "shouldn't": ("should", "not"),
    "shouldnt": ("should", "not"),
    "mustn't": ("must", "not"),
    "mustnt": ("must", "not"),
    "needn't": ("need", "not"),
    "neednt": ("need", "not"),
    "shan't": ("shall", "not"),
    "shant": ("shall", "not"),
    "ain't": ("is", "not"),
    "aint": ("is", "not"),
}

_STOPWORDS = (
    frozenset(
        {
            "a",
            "an",
            "and",
            "are",
            "as",
            "at",
            "be",
            "been",
            "being",
            "but",
            "by",
            "can",
            "could",
            "did",
            "do",
            "does",
            "doing",
            "done",
            "for",
            "from",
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
            "i",
            "i'd",
            "i'll",
            "i'm",
            "i've",
            "if",
            "in",
            "into",
            "is",
            "it",
            "it's",
            "its",
            "just",
            "let's",
            "lets",
            "me",
            "my",
            "of",
            "on",
            "or",
            "our",
            "ours",
            "out",
            "she",
            "so",
            "some",
            "that",
            "that's",
            "the",
            "their",
            "theirs",
            "them",
            "then",
            "there",
            "there's",
            "these",
            "they",
            "they're",
            "this",
            "those",
            "to",
            "too",
            "up",
            "us",
            "very",
            "was",
            "we",
            "we'd",
            "we'll",
            "we're",
            "we've",
            "were",
            "what",
            "when",
            "where",
            "which",
            "who",
            "will",
            "with",
            "would",
            "you",
            "you'd",
            "you'll",
            "you're",
            "you've",
            "your",
            "yours",
        }
    )
    | _HESITATION_CUE_WORDS
)

_INTERJECTION_WORDS = (
    frozenset(
        {
            "oh",
            "ooh",
            "aw",
            "aww",
            "wow",
            "whoa",
            "huh",
            "mhm",
            "mm",
            "mmm",
            "uh-huh",
            "uh-uh",
            "mm-hmm",
            "mm-hm",
            "yeah",
            "yea",
            "yep",
            "yup",
            "yes",
            "nah",
            "nope",
            "no",
            "okay",
            "ok",
            "alright",
            "right",
            "sure",
            "well",
        }
    )
    | _HESITATION_CUE_WORDS
)

_NON_CONTENT_WORDS = _STOPWORDS | _INTERJECTION_WORDS


def _ends_sentence(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    if not stripped:
        return False
    if stripped[-1] in ("?", "!"):
        return True
    if stripped[-1] != ".":
        return False
    if stripped.endswith("..."):
        return True
    lower = stripped.lower()
    if lower in _ABBREVIATIONS:
        return False
    return not (len(stripped) == 2 and stripped[0].isalpha())


def _ends_question(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return bool(stripped) and (stripped[-1] == "?" or stripped.endswith("?!"))


def _ends_clean_sentence(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    if not stripped or _RESTART_MARKER_RE.search(stripped):
        return False
    return _ends_sentence(raw_text)


def _contains_phrase(tokens: tuple[str, ...], phrases: tuple[tuple[str, ...], ...]) -> bool:
    n = len(tokens)
    for phrase in phrases:
        plen = len(phrase)
        if plen > n:
            continue
        for start in range(n - plen + 1):
            if tokens[start : start + plen] == phrase:
                return True
    return False


def _contains_explicit_retake_phrase(cue_tokens: tuple[str, ...]) -> bool:
    return _contains_phrase(cue_tokens, _EXPLICIT_RETAKE_PHRASES)


def _contains_repair_cue(cue_tokens: tuple[str, ...], *, ends_question: bool) -> bool:
    if not cue_tokens:
        return False
    if _contains_phrase(cue_tokens, _BASE_CUE_PHRASES):
        return True
    repair_words = (
        _REPAIR_CUE_WORDS - _NEGATIVE_ANSWER_WORDS if ends_question else _REPAIR_CUE_WORDS
    )
    return any(tok in repair_words for tok in cue_tokens)


def _is_negation_token(token: str) -> bool:
    return token in _NEGATION_WORDS or token.endswith(("n't", "n\u2019t"))


def _expand_contractions(tokens: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for tok in tokens:
        expanded = _CONTRACTION_EXPANSIONS.get(tok.replace("\u2019", "'"))
        if expanded is not None:
            out.extend(expanded)
        else:
            out.append(tok)
    return tuple(out)


def _has_negation_mismatch(
    tokens_a: Sequence[str],
    tokens_b: Sequence[str],
    *,
    take1_clean_end: bool = False,
) -> bool:
    exp_a = _expand_contractions(tokens_a)
    exp_b = _expand_contractions(tokens_b)
    opcodes = SequenceMatcher(None, exp_a, exp_b, autojunk=False).get_opcodes()
    last_idx = len(opcodes) - 1
    for idx, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            continue
        if idx == last_idx and tag == "insert" and i1 == len(exp_a):
            if take1_clean_end and j1 < j2 and exp_b[j1] in _TRAILING_CONTRAST_NEGATORS:
                return True
            continue
        neg_a = sum(1 for tok in exp_a[i1:i2] if _is_negation_token(tok))
        neg_b = sum(1 for tok in exp_b[j1:j2] if _is_negation_token(tok))
        if neg_a != neg_b:
            return True
    return False


def _has_closed_class_contrast(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> bool:
    exp_a = _expand_contractions(tokens_a)
    exp_b = _expand_contractions(tokens_b)
    counts_a = Counter(exp_a)
    counts_b = Counter(exp_b)
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, exp_a, exp_b, autojunk=False).get_opcodes():
        if tag != "replace":
            continue
        dropped = {
            tok
            for tok in exp_a[i1:i2]
            if tok in _CLOSED_CLASS_CONTRAST_WORDS and counts_a[tok] > counts_b[tok]
        }
        added = {
            tok
            for tok in exp_b[j1:j2]
            if tok in _CLOSED_CLASS_CONTRAST_WORDS and counts_b[tok] > counts_a[tok]
        }
        if dropped and added:
            return True
    return False


def _ordered_coverage(tokens_a: Sequence[str], tokens_b: Sequence[str]) -> float:
    if not tokens_a:
        return 0.0
    blocks = SequenceMatcher(None, tokens_a, tokens_b, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks) / len(tokens_a)


def _has_opening_anchor(
    tokens_a: Sequence[str], tokens_b: Sequence[str], content_a: Sequence[str]
) -> bool:
    if tokens_a[:2] == tokens_b[:2]:
        return True
    return bool(content_a) and content_a[0] in tokens_b[:4]


def _count_non_shared_after_prefix(
    tokens: Sequence[str], other_non_stop: Sequence[str], prefix_len: int
) -> int:
    remaining = Counter(other_non_stop)
    for tok in tokens[:prefix_len]:
        if tok not in _STOPWORDS and remaining[tok] > 0:
            remaining[tok] -= 1
    non_shared = 0
    for tok in tokens[prefix_len:]:
        if tok in _STOPWORDS:
            continue
        if remaining[tok] > 0:
            remaining[tok] -= 1
        else:
            non_shared += 1
    return non_shared


def _is_excluded_or_interjection_unit(
    word_indices: Sequence[int],
    tokens: Sequence[str],
    excluded_word_indexes: frozenset[int],
) -> bool:
    """True when every word in a unit is a filler/backchannel lexicon hit or interjection."""
    return bool(tokens) and all(
        idx in excluded_word_indexes or tok in _INTERJECTION_WORDS
        for idx, tok in zip(word_indices, tokens, strict=True)
    )


def _has_modality_flip(
    take1_meta: Sequence[tuple[str, bool]],
    take2_meta: Sequence[tuple[str, bool]],
    *,
    take1_clean_end: bool,
    has_explicit_retake_phrase: bool,
) -> bool:
    """True when clean-ending units flip between declarative (.) and interrogative (?).

    Each metadata entry is ``(last_raw_text, ends_question)``. Incomplete Take 1 units
    (``take1_clean_end=False``) and explicit retake phrases bypass this guard.
    """
    if has_explicit_retake_phrase:
        return False
    _, t1_last_q = take1_meta[-1]
    t2_last_raw, t2_last_q = take2_meta[-1]
    if take1_clean_end and t1_last_q and not t2_last_q:
        return True
    if take1_clean_end and _ends_clean_sentence(t2_last_raw) and (t1_last_q != t2_last_q):
        return True
    return any(
        _ends_clean_sentence(raw1) and _ends_clean_sentence(raw2) and (q1 != q2)
        for (raw1, q1), (raw2, q2) in zip(take1_meta, take2_meta, strict=False)
    )
