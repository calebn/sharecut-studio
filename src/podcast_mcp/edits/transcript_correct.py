from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from typing import Any, TypeVar

from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.unsure_words import is_unsure_word
from podcast_mcp.engines.lane_words import lane_transcript
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.models import CombinedTranscript, EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.models.word_text_source import TextSource, WrittenSource, next_text_source
from podcast_mcp.models.words_revision import set_word, set_words
from podcast_mcp.project.history.author import current_history_author
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.text import collapse_whitespace, has_meaningful_text
from podcast_mcp.util.word_spacing import spaced

T = TypeVar("T")

_PAUSE_SEC = 0.1
"""A gap between two words from here on is a pause, which a cut may shorten."""

_SAID_MARKS = "&%@#*/\\"


def text_source_for_writer() -> WrittenSource:
    return "agent" if agent_slug_of(current_history_author()) is not None else "person"


def run_user_transcript_edit(
    project: EpisodeProject,
    track_id: str,
    edit: Callable[[EpisodeProject], T],
    source_id: str | None = None,
) -> T:
    """Run a person's or agent's edit on one transcript of ``track_id`` and flag it ``user_edited``.

    Flags only the transcript the edit functions resolve (``lane_transcript``) and only
    when its words changed. Automated passes (precorrect, reconcile, speaker attribution,
    audio-quality and bleed suppression) call the edit functions directly and stay unflagged:
    re-running the pipeline re-derives them.
    """
    tr = lane_transcript(project, track_id, source_id)
    before = list(tr.words) if tr is not None else []
    with dropping_reworded_cuts(project):
        result = edit(project)
    after = lane_transcript(project, track_id, source_id)
    if after is not None and after.words != before:
        after.user_edited = True
    return result


class TranscriptTextChangedError(CodedError, ValueError):
    """A correction's word indices no longer hold the text the client saw (#650)."""

    code = "transcript_changed"


def require_word_text(
    project: EpisodeProject,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    expected_text: str | None,
    source_id: str | None = None,
) -> None:
    """Raise ``TranscriptTextChangedError`` unless words ``start..end`` still read ``expected_text``.

    ``None`` skips the check. Whitespace is collapsed on both sides; case and punctuation
    must match. A transcript or index range that no longer exists also raises (the caller's
    view is stale); a malformed range (negative start, end before start) is left to the
    guarded edit, which raises its usual ``ValueError``.
    """
    if expected_text is None:
        return
    if start_word_index < 0 or end_word_index < start_word_index:
        return  # malformed request, not staleness: the guarded edit raises its usual ValueError
    tr = lane_transcript(project, track_id, source_id)
    if tr is not None and end_word_index < len(tr.words):
        current = " ".join(w.text for w in tr.words[start_word_index : end_word_index + 1])
        if collapse_whitespace(current) == collapse_whitespace(expected_text):
            return
    if start_word_index == end_word_index:
        span, pronoun = f"word {start_word_index}", "it"
    else:
        span, pronoun = f"words {start_word_index}-{end_word_index}", "them"
    raise TranscriptTextChangedError(
        f"Transcript {span} on track {track_id!r} changed since you read {pronoun}, "
        "so the edit was not applied. Re-read the transcript and try again."
    )


def require_utterance_text(
    combined: CombinedTranscript, utterance_index: int, expected_text: str | None
) -> None:
    """:func:`require_word_text` for one utterance; a bad index without a text is left to the edit."""
    if expected_text is None or utterance_index < 0:
        return
    if utterance_index < len(combined.utterances):
        current = combined.utterances[utterance_index].text
        if collapse_whitespace(current) == collapse_whitespace(expected_text):
            return
    raise TranscriptTextChangedError(
        f"Utterance {utterance_index} changed since you read it, "
        "so the edit was not applied. Re-read the transcript and try again."
    )


def _require_transcript(
    project: EpisodeProject, track_id: str, source_id: str | None = None
) -> Transcript:
    transcript = lane_transcript(project, track_id, source_id)
    if transcript is None:
        raise CodedValueError(f"no transcript for track {track_id!r}", code="transcript_not_found")
    return transcript


def _require_word_index(tr: Transcript, word_index: int) -> None:
    if word_index < 0 or word_index >= len(tr.words):
        raise CodedValueError(
            f"word_index out of range: {word_index}", code="word_index_out_of_range"
        )


def _require_word_range(tr: Transcript, start_word_index: int, end_word_index: int) -> None:
    if start_word_index < 0 or end_word_index >= len(tr.words):
        raise CodedValueError(
            f"word index range out of bounds: {start_word_index}-{end_word_index}",
            code="word_index_out_of_range",
        )
    if end_word_index < start_word_index:
        raise CodedValueError("end_word_index must be >= start_word_index", code="invalid_range")


def require_words(
    project: EpisodeProject, track_id: str, spans: Iterable[tuple[int, int]], source_id: str | None
) -> None:
    """Raise what an edit of these words would: no transcript, or an index that isn't there."""
    tr = _require_transcript(project, track_id, source_id)
    for first, last in spans:
        if first == last:
            _require_word_index(tr, first)
        else:
            _require_word_range(tr, first, last)


def correct_word(
    project: EpisodeProject,
    track_id: str,
    word_index: int,
    new_text: str,
    source_id: str | None = None,
) -> None:
    fix_transcript_word(
        _require_transcript(project, track_id, source_id),
        word_index,
        new_text,
        source=text_source_for_writer(),
    )


def fix_transcript_word(
    tr: Transcript,
    word_index: int,
    new_text: str,
    *,
    source: WrittenSource,
    keep_evidence: bool = False,
    override_deliberate: bool = False,
) -> None:
    """Fix one word, which becomes several where the text has several ("alot" to "a lot").

    They share the word's time and all else that is known of it. Kept as one, nothing that goes
    word by word would find them.
    """
    correct_transcript_word(
        tr,
        word_index,
        new_text,
        source=source,
        keep_evidence=keep_evidence,
        override_deliberate=override_deliberate,
    )
    tokens = said_tokens(new_text)
    if len(tokens) < 2:
        return
    word = tr.words[word_index]
    parts = [
        word.model_copy(
            update={
                "text": token,
                "start": start,
                "end": end,
                "snapped_from": None if n else word.snapped_from,
            }
        )
        for n, (token, (start, end)) in enumerate(
            zip(tokens, _word_times([word], len(tokens)), strict=True)
        )
    ]
    set_words(tr, [*tr.words[:word_index], *parts, *tr.words[word_index + 1 :]])


def _is_unsaid_mark(token: str) -> bool:
    """Whether *token* is only punctuation that nobody says, unlike "&" or "%"."""
    return all(char not in _SAID_MARKS and unicodedata.category(char)[0] in "PC" for char in token)


def said_tokens(text: str) -> list[str]:
    """The words of *text*. A mark on its own is not said, so it stays with the word beside it."""
    tokens: list[str] = []
    start = 0
    said = False
    for found in re.finditer(r"\S+", text):
        if not has_meaningful_text(found.group()):
            continue
        mark = _is_unsaid_mark(found.group())
        if tokens and (mark or not said):
            tokens[-1] = text[start : found.end()]
        else:
            start = found.start()
            tokens.append(found.group())
        said = said or not mark
    return tokens


def correct_transcript_word(
    tr: Transcript,
    word_index: int,
    new_text: str,
    *,
    source: WrittenSource,
    keep_evidence: bool = False,
    override_deliberate: bool = False,
) -> None:
    _require_word_index(tr, word_index)
    if not has_meaningful_text(new_text):
        raise CodedValueError("correction text must not be empty", code="empty_text")
    w = tr.words[word_index]
    set_word(
        tr,
        word_index,
        w.rewritten(
            new_text,
            source=source,
            keep_evidence=keep_evidence,
            override_deliberate=override_deliberate,
        ),
    )


def correct_phrase(
    project: EpisodeProject,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    new_text: str,
    source_id: str | None = None,
) -> None:
    correct_transcript_phrase(
        _require_transcript(project, track_id, source_id),
        start_word_index,
        end_word_index,
        new_text,
        source=text_source_for_writer(),
    )


def correct_transcript_phrase(
    tr: Transcript,
    start_word_index: int,
    end_word_index: int,
    new_text: str,
    *,
    source: WrittenSource,
    keep_evidence: bool = False,
    carry_suppression: bool = False,
    override_deliberate: bool = False,
) -> None:
    _require_word_range(tr, start_word_index, end_word_index)
    if new_text.strip() and not has_meaningful_text(new_text):
        raise CodedValueError("correction text must not be empty", code="empty_text")

    old_words = tr.words[start_word_index : end_word_index + 1]
    replacement = build_phrase_replacement(
        old_words,
        new_text,
        source=source,
        keep_evidence=keep_evidence,
        preserve_audibility_lock=keep_evidence,
        carry_suppression=carry_suppression,
        override_deliberate=override_deliberate,
    )
    set_words(tr, tr.words[:start_word_index] + replacement + tr.words[end_word_index + 1 :])


def build_phrase_replacement(
    old_words: Sequence[TranscriptWord],
    new_text: str,
    *,
    source: WrittenSource,
    keep_evidence: bool = False,
    preserve_audibility_lock: bool = False,
    carry_suppression: bool = False,
    override_deliberate: bool = False,
) -> list[TranscriptWord]:
    tokens = said_tokens(new_text)
    if not tokens:
        return []

    score: float | None = None
    flag = False
    if keep_evidence:
        scores = [w.alignment_score for w in old_words if w.alignment_score is not None]
        score = min(scores) if scores else None
        flag = any(w.suspect_hallucination for w in old_words)

    locked = preserve_audibility_lock and any(word.audibility_locked for word in old_words)
    dominant = next((w.dominant_track for w in old_words if w.dominant_track is not None), None)
    timed, snaps = _carried_timing(old_words)
    text_source: TextSource = next_text_source(
        [w.text_source for w in old_words],
        source=source,
        same_text=len(old_words) == 1 and new_text == old_words[0].text,
        override_deliberate=override_deliberate,
    )
    replacement: list[TranscriptWord] = []
    for tok, (s, e) in zip(tokens, _word_times(old_words, len(tokens)), strict=True):
        replacement.append(
            TranscriptWord(
                text=tok,
                start=s,
                end=e,
                confidence=1.0,
                alignment_score=score,
                suspect_hallucination=flag,
                audibility_locked=locked,
                ignored=all(word.ignored for word in old_words),
                timing_edited=timed,
                snapped_from=snaps.get(s),
                suppressed=carry_suppression,
                text_source=text_source,
                audibility_status="bleed" if carry_suppression else None,
                dominant_track=dominant if carry_suppression else None,
            )
        )
    return replacement


def _word_times(old_words: Sequence[TranscriptWord], count: int) -> list[tuple[float, float]]:
    """When each of *count* words that replace *old_words* is said.

    They share the seconds in which the old words were said. None goes into a pause between
    them, where it would be lost with the pause once that is shortened.
    """
    runs = [[old_words[0].start, old_words[0].end]]
    for word in old_words[1:]:
        if word.start - runs[-1][1] > _PAUSE_SEC:
            runs.append([word.start, word.end])
        else:
            runs[-1][1] = word.end
    while len(runs) > count:
        at = min(range(1, len(runs)), key=lambda n: runs[n][0] - runs[n - 1][1])
        runs[at - 1 : at + 1] = [[runs[at - 1][0], runs[at][1]]]
    shares = [1] * len(runs)
    for _ in range(count - len(runs)):
        shares[max(range(len(runs)), key=lambda n: (runs[n][1] - runs[n][0]) / shares[n])] += 1
    times: list[tuple[float, float]] = []
    for (start, end), share in zip(runs, shares, strict=True):
        if end <= start:
            times += [(start, end)] * share
            continue
        step = max(1e-6, end - start) / share
        times += [(start + n * step, start + (n + 1) * step) for n in range(share - 1)]
        times.append((start + (share - 1) * step, end))
    return times


def _carried_timing(old_words: Sequence[TranscriptWord]) -> tuple[bool, dict[float, float]]:
    """What a rebuilt phrase keeps of its words' timing provenance (#1059).

    The rebuilt words split the old words' span, so the span is a person's when any old
    word's timing was (``timing_edited``): every rebuilt word carries the mark and none
    carries a snap, since ``align_tracks`` never moves a person's start. Otherwise an old
    word's ``snapped_from`` moves to the rebuilt word that starts where it starts (the
    first rebuilt word always starts on the first old word), keyed here by that start, so
    the next ``align_tracks`` run can still put the start back. A snapped word with no
    rebuilt word on its start loses the snap with its start.
    """
    if any(word.timing_edited for word in old_words):
        return True, {}
    return False, {w.start: w.snapped_from for w in old_words if w.snapped_from is not None}


def set_word_suppressed(
    project: EpisodeProject,
    track_id: str,
    word_index: int,
    suppressed: bool,
    source_id: str | None = None,
) -> dict[str, Any]:
    """Toggle suppressed on one per-track word.

    A direct call locks the word (#768): later reconcile passes leave it alone
    instead of recomputing audibility over the decision.
    """
    tr = _require_transcript(project, track_id, source_id)
    _require_word_index(tr, word_index)
    w = tr.words[word_index]
    set_word(
        tr,
        word_index,
        w.model_copy(update={"suppressed": bool(suppressed), "audibility_locked": True}),
    )
    return {
        "track_id": track_id,
        "source_id": tr.source_id,
        "word_index": word_index,
        "suppressed": tr.words[word_index].suppressed,
        "text": tr.words[word_index].text,
    }


def set_word_automatic(
    project: EpisodeProject,
    track_id: str,
    word_index: int,
    source_id: str | None = None,
) -> dict[str, Any]:
    """Clear ``audibility_locked`` on one word; ``suppressed`` is untouched (#824).

    Returns the word to automatic: the next reconcile pass (acoustic or text-match)
    computes its target the same as any word that was never locked, instead of
    honoring the stale explicit decision forever. Does not rebuild the combined
    transcript: ``suppressed`` does not change here, only its later reconcile.
    """
    tr = _require_transcript(project, track_id, source_id)
    _require_word_index(tr, word_index)
    w = tr.words[word_index]
    set_word(tr, word_index, w.model_copy(update={"audibility_locked": False}))
    return {
        "track_id": track_id,
        "source_id": tr.source_id,
        "word_index": word_index,
        "suppressed": tr.words[word_index].suppressed,
        "audibility_locked": tr.words[word_index].audibility_locked,
        "text": tr.words[word_index].text,
    }


def set_words_ignored(
    project: EpisodeProject,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    ignored: bool,
    source_id: str | None = None,
) -> dict[str, Any]:
    """Toggle ``ignored`` on ``[start_word_index, end_word_index]`` (#633).

    Text-and-audio hide, not text-only suppression: the combined transcript is not
    rebuilt, since ignored words stay in the transcript text (only muted at render).

    ``source_id`` names the take whose words ``word_index`` counts (required on a
    multi-take lane). Render (``IgnoredWordRegions``) applies a transcript's ignored
    spans only to clips whose ``source_id`` resolves to it via ``transcript_for_source``,
    so an extra source's clip on a multi-source track is never muted by another
    source's word times.
    """
    tr = _require_transcript(project, track_id, source_id)
    _require_word_range(tr, start_word_index, end_word_index)

    changed = 0
    for i in range(start_word_index, end_word_index + 1):
        w = tr.words[i]
        if w.ignored != ignored:
            set_word(tr, i, w.model_copy(update={"ignored": ignored}))
            changed += 1
    return {
        "track_id": track_id,
        "source_id": tr.source_id,
        "start_word_index": start_word_index,
        "end_word_index": end_word_index,
        "ignored": ignored,
        "changed": changed,
    }


def transcript_word_record(transcript: Transcript, index: int) -> dict[str, Any]:
    """Identity and timing of one word for review lists (source-media seconds)."""
    w = transcript.words[index]
    return {
        "track_id": transcript.track_id,
        "source_id": transcript.source_id,
        "word_index": index,
        "text": w.text,
        "start": w.start,
        "end": w.end,
    }


def list_low_confidence(project: EpisodeProject, threshold: float) -> list[dict[str, Any]]:
    """Unsure words (``is_unsure_word`` at ``threshold``, the ``analysis.unsure_word_confidence`` line).

    Suppressed words are not listed.
    """
    out: list[dict[str, Any]] = []
    for tr in heard_transcripts(project):
        for i, w in enumerate(tr.words):
            if not is_unsure_word(w, threshold):
                continue
            conf = float(w.confidence or 0.0)
            ctx_before = spaced([x.text for x in tr.words[max(0, i - 3) : i] if x.text])
            ctx_after = spaced(
                [x.text for x in tr.words[i + 1 : min(len(tr.words), i + 4)] if x.text]
            )
            out.append(
                {
                    **transcript_word_record(tr, i),
                    "confidence": conf,
                    "context_before": ctx_before,
                    "context_after": ctx_after,
                }
            )
    return out


def verify_words(
    project: EpisodeProject,
    track_id: str,
    corrections: list[dict[str, Any]],
) -> int:
    """Batch correct: each entry {word_index, text}."""
    return apply_transcript_corrections(
        project, track_id, words=corrections, source=text_source_for_writer()
    )


def apply_transcript_corrections(
    project: EpisodeProject,
    track_id: str,
    *,
    source: WrittenSource,
    words: list[dict[str, Any]] | None = None,
    phrases: list[dict[str, Any]] | None = None,
    keep_evidence: bool = False,
    source_id: str | None = None,
) -> int:
    """Apply word and phrase fixes on one track in a single mutation.

    ``source_id`` names the take whose indices these are (see ``lane_transcript``).

    Indices refer to the transcript **at batch start**. A phrase wins over a word inside it,
    and the last of two fixes of one word counts. Each entry: words ``{word_index, text}``; phrases
    ``{start_word_index, end_word_index, text}``.

    ``keep_evidence`` (automated precorrect passes) keeps each word's ``alignment_score``
    and ``suspect_hallucination`` when its text changes; a phrase's new words get the
    lowest old score and the flag if any old word had it. Person/agent corrections leave
    it False and drop the stale evidence.
    """
    return apply_corrections_to_transcript(
        _require_transcript(project, track_id, source_id),
        source=source,
        words=words,
        phrases=phrases,
        keep_evidence=keep_evidence,
    )


def apply_corrections_to_transcript(
    tr: Transcript,
    *,
    source: WrittenSource,
    words: list[dict[str, Any]] | None = None,
    phrases: list[dict[str, Any]] | None = None,
    keep_evidence: bool = False,
) -> int:
    spans = [(int(p["start_word_index"]), int(p["end_word_index"])) for p in phrases or []]
    single = {int(item["word_index"]): item for item in words or []}
    ranges = [(int(item["start_word_index"]), item) for item in phrases or []]
    ranges += [
        (at, item)
        for at, item in single.items()
        if not any(first <= at <= last for first, last in spans)
    ]
    # From the end, as one that becomes more or fewer words moves the ones after it.
    for start, item in sorted(ranges, key=lambda row: row[0], reverse=True):
        if "word_index" in item:
            _fix_listed_word(tr, item, source, keep_evidence)
            continue
        correct_transcript_phrase(
            tr,
            start,
            int(item["end_word_index"]),
            str(item["text"]),
            source=source,
            keep_evidence=keep_evidence,
            carry_suppression=bool(item.get("bleed")),
            override_deliberate=bool(item.get("override_deliberate")),
        )
    return len(words or []) + len(phrases or [])


def _fix_listed_word(
    tr: Transcript, item: dict[str, Any], source: WrittenSource, keep_evidence: bool
) -> None:
    fix_transcript_word(
        tr,
        int(item["word_index"]),
        str(item["text"]),
        source=source,
        keep_evidence=keep_evidence,
        override_deliberate=bool(item.get("override_deliberate")),
    )
