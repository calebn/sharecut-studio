"""The transcript rows a guest link may read."""

from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.services.collaboration.share_capabilities import GuestWords

GUEST_UTTERANCE_FIELDS = (
    "track_id",
    "source_id",
    "speaker",
    "start",
    "end",
    "text",
    "timeline_start",
    "timeline_end",
    "timeline_spans",
    "mappable",
    "edge_suppressed_word_indices",
    "ignored_word_indices",
    "locked_word_indices",
)


READING_WORD_FIELDS = (
    "text",
    "start",
    "end",
    "timeline_start",
    "timeline_end",
    "mappable",
    "word_index",
    "ignored",
)


class GuestTranscript(TypedDict):
    utterances: list[dict[str, Any]]


def guest_transcript(
    transcript: dict[str, Any] | None,
    *,
    words: GuestWords = GuestWords.NONE,
    cut_words: bool = False,
) -> GuestTranscript | None:
    """A combined-transcript dict for guests: exactly ``{"utterances": [...]}``.

    The transcript and its rows are allowlists, so no other key crosses. Anything
    that is not a dict with an ``utterances`` list gives None.
    Keeps the utterance fields the guest reads or compares across projections.
    ``text`` leaves out the host's struck (ignored) words (``text_without_ignored``).
    Drops view-only ``suppressed_only`` rows (#758): their text is suppressed words,
    which guests never see. ``NONE`` drops per-word timings. ``READING`` keeps them
    cut to ``READING_WORD_FIELDS``. ``SELECTABLE`` keeps the full word shape.
    Both timed modes omit suppressed and struck words, preserving source indices
    for the remaining words.
    """
    utterances = transcript.get("utterances") if isinstance(transcript, dict) else None
    if not isinstance(utterances, list):
        return None
    words = GuestWords.of(words)
    slim: list[dict[str, Any]] = []
    for utterance in utterances:
        if not isinstance(utterance, dict):
            continue
        if utterance.get("suppressed_only") or (not cut_words and utterance.get("unheard")):
            continue
        row = {key: utterance[key] for key in GUEST_UTTERANCE_FIELDS if key in utterance}
        shown = utterance.get("text_without_ignored")
        if not cut_words:
            shown = utterance.get("heard_text", shown)
        if isinstance(shown, str):
            # A guest never sees struck words, so their text stays out of the row (#3798).
            row["text"] = shown
        timed = utterance.get("words")
        if words is not GuestWords.NONE and isinstance(timed, list):
            kept = [
                {k: v for k, v in w.items() if k != "unheard"} if isinstance(w, dict) else w
                for w in timed
                if not (
                    isinstance(w, dict)
                    and (
                        w.get("suppressed")
                        or w.get("ignored")
                        or (not cut_words and w.get("unheard"))
                    )
                )
            ]
            row["words"] = (
                kept
                if words is GuestWords.SELECTABLE
                else [
                    {k: w[k] for k in READING_WORD_FIELDS if k in w}
                    for w in kept
                    if isinstance(w, dict)
                ]
            )
        slim.append(row)
    return {"utterances": slim}
