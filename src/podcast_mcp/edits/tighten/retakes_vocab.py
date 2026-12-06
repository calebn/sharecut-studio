"""Static vocabulary tables and pure lexical predicates for separated retake detection."""

from __future__ import annotations

import re
from collections.abc import Sequence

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


def _ends_sentence(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    if not stripped:
        return False
    if stripped[-1] in ("?", "!", ";", "\u2026", "\u2014", "\u2013") or stripped.endswith("--"):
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


def _ends_restart_marker(raw_text: str) -> bool:
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return bool(stripped and _RESTART_MARKER_RE.search(stripped))


def _ends_clean_sentence(raw_text: str) -> bool:
    if _ends_restart_marker(raw_text):
        return False
    return _ends_sentence(raw_text)


def _ends_clause(raw_text: str) -> bool:
    if _ends_restart_marker(raw_text):
        return False
    stripped = raw_text.strip().rstrip("\"'\u201d\u2019)]")
    return stripped.endswith((",", ":")) or _ends_sentence(raw_text)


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


def _is_closed_class_contrast_token(token: str) -> bool:
    """True for closed-class words, written numerals/ordinals, or digit-bearing tokens."""
    return token in _CLOSED_CLASS_CONTRAST_WORDS or any(ch.isdigit() for ch in token)


def _is_semantic_replace_token(token: str) -> bool:
    """True for content words and closed-class/numeral contrast tokens."""
    return token not in _NON_CONTENT_WORDS or _is_closed_class_contrast_token(token)


def _expand_contractions(tokens: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for tok in tokens:
        expanded = _CONTRACTION_EXPANSIONS.get(tok.replace("\u2019", "'"))
        if expanded is not None:
            out.extend(expanded)
        else:
            out.append(tok)
    return tuple(out)
