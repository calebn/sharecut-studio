"""The transcript rows a guest link may read."""

from __future__ import annotations

from typing import Any, NotRequired, cast

from typing_extensions import TypedDict

from podcast_mcp.services.collaboration.share_capabilities import GuestWords
from podcast_mcp.services.collaboration.transcript_words import (
    TranscriptWords,
    guest_words_view,
    parse_transcript_words,
)
from podcast_mcp.util.word_spacing import is_unspaced

GUEST_UTTERANCE_FIELDS = (
    "track_id",
    "source_id",
    "speaker",
    "start",
    "end",
    "text",
    "word_split",
    "timeline_start",
    "timeline_end",
    "timeline_spans",
    "mappable",
    "edge_suppressed_word_indices",
    "ignored_word_indices",
    "locked_word_indices",
)


class GuestTranscript(TypedDict):
    utterances: list[dict[str, Any]]
    words: NotRequired[TranscriptWords]


def guest_transcript(
    transcript: dict[str, Any] | None,
    *,
    words: GuestWords = GuestWords.NONE,
    cut_words: bool = False,
    built_words: bool = False,
) -> GuestTranscript | None:
    """A combined-transcript dict for guests: ``utterances``, and ``words`` under a grant.

    The transcript, its rows and its words are allowlists, so no other key crosses. Anything
    that is not a dict with an ``utterances`` list gives None. Without ``cut_words`` (an
    Editor's) the rows and words the shared timeline does not play are left out.
    Keeps the utterance fields the guest reads or compares across projections.
    ``text`` leaves out the host's struck (ignored) words (``text_without_ignored``), and so
    does ``word_split``.
    Drops view-only ``suppressed_only`` rows (#758): their text is suppressed words,
    which guests never see. ``NONE`` drops the words. ``READING`` keeps text and times,
    ``SELECTABLE`` the full facts (``guest_words_view``). Words that do not match their rows
    are dropped whole. ``built_words`` words are the server's own, so only their row count
    is checked.
    """
    utterances = transcript.get("utterances") if isinstance(transcript, dict) else None
    if not isinstance(utterances, list):
        return None
    words = GuestWords.of(words)
    slim: list[dict[str, Any]] = []
    kept: list[int] = []
    for position, utterance in enumerate(utterances):
        if not isinstance(utterance, dict):
            continue
        if utterance.get("suppressed_only") or (not cut_words and utterance.get("unheard")):
            continue
        row = {key: utterance[key] for key in GUEST_UTTERANCE_FIELDS if key in utterance}
        shown = utterance.get("text_without_ignored")
        split = utterance.get("shown_word_split")
        if not cut_words:
            shown = utterance.get("heard_text", shown)
            split = utterance.get("heard_word_split", split)
        if split is not None:
            row["word_split"] = split
        if isinstance(shown, str):
            # A guest never sees struck words, so their text stays out of the row (#3798).
            row["text"] = shown
        if not is_unspaced(str(row.get("text") or "")):
            # The host's text may need the value for a struck word that this guest never sees.
            row.pop("word_split", None)
        slim.append(row)
        kept.append(position)
    out: GuestTranscript = {"utterances": slim}
    if words is not GuestWords.NONE:
        held = cast(dict[str, Any], transcript).get("words")
        if not built_words:
            parsed = parse_transcript_words(held, len(utterances))
        elif held is not None and len(held["runs"]) == len(utterances):
            parsed = cast(TranscriptWords, held)
        else:
            parsed = None
        view = guest_words_view(parsed, kept, words, cut_words=cut_words) if parsed else None
        if view is not None:
            out["words"] = view
    return out
