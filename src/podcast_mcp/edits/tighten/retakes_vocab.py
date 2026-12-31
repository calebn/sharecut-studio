"""Static vocabulary tables and pure lexical predicates for separated retake detection."""

from __future__ import annotations

import re
from collections.abc import Sequence

from podcast_mcp.util.sentences import ends_sentence

_RESTART_MARKER_RE = re.compile(r"(?:[-\u2013\u2014]|\.\.\.|\u2026)$")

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
    ("try", "again"),
    ("start", "again"),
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
    ("wait", "actually"),
    ("actually", "wait"),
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
        "no",
        "nope",
        "nah",
        "redo",
        "retry",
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

_NUMERAL_CONTRAST_WORDS = frozenset(
    {
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
        "hundred",
        "thousand",
        "million",
        "billion",
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
        "sixth",
        "seventh",
        "eighth",
        "ninth",
        "tenth",
        "eleventh",
        "twelfth",
        "thirteenth",
        "fourteenth",
        "fifteenth",
        "sixteenth",
        "seventeenth",
        "eighteenth",
        "nineteenth",
        "twentieth",
        "thirtieth",
        "fortieth",
        "fiftieth",
        "sixtieth",
        "seventieth",
        "eightieth",
        "ninetieth",
        "hundredth",
        "last",
        "next",
        "previous",
        "once",
        "twice",
        "thrice",
    }
)

_CLOSED_CLASS_CONTRAST_WORDS = (
    frozenset(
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
    | _NUMERAL_CONTRAST_WORDS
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


def _index_phrases(
    phrases: tuple[tuple[str, ...], ...],
) -> dict[str, tuple[tuple[str, ...], ...]]:
    """Group phrase tuples by first token for O(1) prefix lookup."""
    grouped: dict[str, list[tuple[str, ...]]] = {}
    for phrase in phrases:
        grouped.setdefault(phrase[0], []).append(phrase)
    return {first: tuple(items) for first, items in grouped.items()}


_EXPLICIT_RETAKE_PHRASES_BY_FIRST = _index_phrases(_EXPLICIT_RETAKE_PHRASES)
_BASE_CUE_PHRASES_BY_FIRST = _index_phrases(_BASE_CUE_PHRASES)


def _ends_question(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return bool(stripped) and (stripped[-1] == "?" or stripped.endswith("?!"))


def _ends_restart_marker(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return bool(stripped and _RESTART_MARKER_RE.search(stripped))


def _ends_clean_sentence(raw_text: str) -> bool:
    if _ends_restart_marker(raw_text):
        return False
    return ends_sentence(raw_text)


def _ends_clause(raw_text: str) -> bool:
    if _ends_restart_marker(raw_text):
        return False
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return stripped.endswith((",", ":")) or ends_sentence(raw_text)


def _unit_end_flags(raw_text: str) -> tuple[bool, bool, bool, bool]:
    """Return ``(ends_question, ends_clean_sentence, ends_clause, ends_restart_marker)`` in one pass."""
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    ends_question = bool(stripped) and (stripped[-1] == "?" or stripped.endswith("?!"))
    ends_restart = bool(stripped and _RESTART_MARKER_RE.search(stripped))
    if ends_restart:
        return ends_question, False, False, True
    ends_sent = ends_sentence(raw_text)
    ends_clause = ends_sent or stripped.endswith((",", ":"))
    return ends_question, ends_sent, ends_clause, False


def _contains_phrase(
    tokens: tuple[str, ...],
    phrases: tuple[tuple[str, ...], ...],
    *,
    by_first: dict[str, tuple[tuple[str, ...], ...]] | None = None,
) -> bool:
    n = len(tokens)
    if n == 0:
        return False
    if by_first is not None:
        for pos, tok in enumerate(tokens):
            candidates = by_first.get(tok)
            if candidates is None:
                continue
            for phrase in candidates:
                plen = len(phrase)
                if pos + plen <= n and tokens[pos : pos + plen] == phrase:
                    return True
        return False
    for phrase in phrases:
        plen = len(phrase)
        if plen > n:
            continue
        for start in range(n - plen + 1):
            if tokens[start : start + plen] == phrase:
                return True
    return False


def _contains_explicit_retake_phrase(cue_tokens: tuple[str, ...]) -> bool:
    return _contains_phrase(
        cue_tokens, _EXPLICIT_RETAKE_PHRASES, by_first=_EXPLICIT_RETAKE_PHRASES_BY_FIRST
    )


def _contains_repair_cue(cue_tokens: tuple[str, ...], *, ends_question: bool) -> bool:
    if not cue_tokens:
        return False
    if _contains_phrase(cue_tokens, _BASE_CUE_PHRASES, by_first=_BASE_CUE_PHRASES_BY_FIRST):
        return True
    repair_words = (
        _REPAIR_CUE_WORDS - _NEGATIVE_ANSWER_WORDS if ends_question else _REPAIR_CUE_WORDS
    )
    return any(tok in repair_words for tok in cue_tokens)


def _is_negation_token(token: str) -> bool:
    return token in _NEGATION_WORDS or token.endswith(("n't", "n\u2019t"))


def _is_closed_class_contrast_token(token: str) -> bool:
    """True for closed-class words, written numerals/ordinals, or digit-bearing tokens."""
    return token in _CLOSED_CLASS_CONTRAST_WORDS or any(ch.isdigit() for ch in token)


def _is_semantic_replace_token(token: str) -> bool:
    """True for content words and closed-class/numeral contrast tokens."""
    return token not in _NON_CONTENT_WORDS or _is_closed_class_contrast_token(token)


def _expand_contractions(tokens: Sequence[str]) -> tuple[str, ...]:
    out: list[str] | None = None
    for idx, tok in enumerate(tokens):
        key = tok.replace("\u2019", "'") if "\u2019" in tok else tok
        expanded = _CONTRACTION_EXPANSIONS.get(key)
        if expanded is not None:
            if out is None:
                out = list(tokens[:idx])
            out.extend(expanded)
        elif out is not None:
            out.append(tok)
    if out is None:
        return tokens if isinstance(tokens, tuple) else tuple(tokens)
    return tuple(out)
