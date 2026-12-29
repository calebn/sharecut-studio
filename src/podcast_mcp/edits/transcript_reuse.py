"""Decide which transcription jobs reuse a stored transcript and which run ASR."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.edits.muted_words import keep_muted_words
from podcast_mcp.edits.split_transcribe import lane_transcripts, recording_job, recording_jobs
from podcast_mcp.engines.asr_loops import drop_looped_words, guard_transcript
from podcast_mcp.engines.asr_options import AsrOptions, normalize_language
from podcast_mcp.engines.asr_silence import (
    SpeechLevels,
    evidence_terms,
    refresh_silence_flags,
    silence_filter_fingerprint,
)
from podcast_mcp.engines.ctc_forced_align import ALIGNMENT_SCORE_METHOD
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.models.word_aligner import WordAlignerModel, word_aligner_model
from podcast_mcp.engines.transcribe import (
    TranscribeJob,
    TranscriptionEngine,
    cached_audio_keys,
    dialogue_transcribe_jobs,
    forced_alignment_succeeded,
    track_transcribe_job,
)
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptKey
from podcast_mcp.project.transcript_context import TranscriptContext, load_transcript_context
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)


class TranscriptOverwriteRefused(CodedError, RuntimeError):
    """An unattended run would replace a hand-edited transcript."""

    code = "transcript_overwrite_refused"

    def __init__(self, message: str, refused: Sequence[TranscribeJob] = ()) -> None:
        super().__init__(message)
        self.refused = tuple(refused)


@dataclass
class TranscribePlan:
    overwrite: bool
    audio_hashes: dict[TranscriptKey, str] = field(default_factory=dict)
    audio_stats: dict[TranscriptKey, tuple[int, int]] = field(default_factory=dict)
    run: list[TranscribeJob] = field(default_factory=list)
    reused: list[TranscribeJob] = field(default_factory=list)
    adopted: list[TranscriptKey] = field(default_factory=list)
    language_kept_edited: list[str] = field(default_factory=list)
    overwrite_edited: list[str] = field(default_factory=list)
    retime: list[TranscribeJob] = field(default_factory=list)
    retime_skipped_edited: list[str] = field(default_factory=list)
    retime_skipped_no_cache: list[str] = field(default_factory=list)
    # Members of `retime` whose ASR cache was found under the pre-primer prompt (#769):
    # a project transcribed before the priming default still keys its cache by
    # `context.full_prompt_text()` alone. run_transcribe_plan tries these under that
    # prompt again (the cache found here may be gone by run time, #804), falling back
    # to the current primed one on a miss so a real decode is never sent unprimed.
    retime_fallback: list[TranscribeJob] = field(default_factory=list)
    # The context plan_retime built its ASR-cache prompt from; run_transcribe_plan reuses it so
    # the prompt, cache key and vocabulary_revision all come from one load.
    context: TranscriptContext | None = None


class HasAudioIdentity(Protocol):
    """Anything that records the audio hash/size/mtime an ASR-style cache reused."""

    audio_sha256: str | None
    audio_size: int | None
    audio_mtime_ns: int | None


def audio_identity(
    job: TranscribeJob, current: HasAudioIdentity | None
) -> tuple[str, tuple[int, int]]:
    """Hash ``job.audio`` unless its size and mtime match what ``current`` recorded.

    Shared by transcript reuse and prosody profile reuse (both cache a per-track
    analysis keyed on the same track's primary media).
    """
    stats = file_stamp(job.audio).content
    if (
        current is not None
        and current.audio_sha256
        and (current.audio_size, current.audio_mtime_ns) == stats
    ):
        return current.audio_sha256, stats
    return sha256_file(job.audio), stats


def _audio_matches(
    project: EpisodeProject,
    job: TranscribeJob,
    current: Transcript,
    sha: str | Callable[[], str],
) -> bool:
    """Whether ``current``'s words came from the media hashed as ``sha``.

    A legacy or seeded transcript has no hash: trust it unless the ASR caches show this
    job was only ever transcribed from other audio (re-trimmed or re-aligned since).
    """
    if current.audio_sha256 is not None:
        digest = sha() if callable(sha) else sha
        return current.audio_sha256 == digest
    seen = cached_audio_keys(project, job.cache_id)
    if not seen:
        return True
    digest = sha() if callable(sha) else sha
    return digest[:16] in seen


_SHA_MEMO_LIMIT = 256
_sha_memo: dict[tuple[Path, int, int], str] = {}


def _current_sha(job: TranscribeJob, current: Transcript) -> str:
    """The audio's sha256, remembered per (path, size, mtime) so a read-only view hashes a file once."""
    size, mtime_ns = file_stamp(job.audio).content
    if current.audio_sha256 and (current.audio_size, current.audio_mtime_ns) == (size, mtime_ns):
        return current.audio_sha256
    key = (job.audio, size, mtime_ns)
    sha = _sha_memo.get(key)
    if sha is None:
        sha = sha256_file(job.audio)
        if len(_sha_memo) >= _SHA_MEMO_LIMIT:
            _sha_memo.pop(next(iter(_sha_memo)))
        _sha_memo[key] = sha
    return sha


def track_is_transcribed(project: EpisodeProject, track_id: str) -> bool:
    """Whether a stored transcript, even one with no words, belongs to the track's current audio."""
    return _is_of_current_audio(project, track_id) is True


def track_words_are_stale(project: EpisodeProject, track_id: str) -> bool:
    """Whether the track's words were said in another file than the one it plays now.

    They stay after a swap, so that a muted word is still muted where a cleaned copy says it,
    until the new file is transcribed.
    """
    return _is_of_current_audio(project, track_id) is False


def _is_of_current_audio(project: EpisodeProject, track_id: str) -> bool | None:
    """Whether the stored transcript came from the track's file, or ``None`` when that can't be told."""
    track = project.track_by_id(track_id)
    current = project.transcript_by_key((track_id, None))
    if track is None or track.media is None or current is None:
        return None
    if current.audio_sha256 is None and not current.words:
        return None
    try:
        job = TranscribeJob(track_id, None, resolve_under_workspace(project, track.media.path))
        if not job.audio.is_file():
            return None
        return _audio_matches(project, job, current, lambda: _current_sha(job, current))
    except (ValueError, OSError):
        return None


def language_changed(recorded: str | None, requested: str | None) -> bool:
    """Whether ASR ran in a language other than the explicit one now requested.

    Auto (None, "", "auto", any non-string) never changes a language; a ``recorded`` of None
    fails open. ``plan_transcription`` passes a legacy transcript's ``Transcript.language``.
    """
    recorded_code = normalize_language(recorded)
    requested_code = normalize_language(requested)
    return (
        recorded_code is not None and requested_code is not None and recorded_code != requested_code
    )


def requested_jobs(project: EpisodeProject, track_ids: Sequence[str] | None) -> list[TranscribeJob]:
    """The primary media of each named track (any role), else every dialogue job."""
    if not track_ids:
        return dialogue_transcribe_jobs(project)
    return [track_transcribe_job(project, track_id) for track_id in track_ids]


def _refusal_message(forced: list[str], changed: list[str]) -> str:
    reasons: list[str] = []
    if changed:
        reasons.append(
            "the audio changed since these edited transcripts were made, so their word "
            "times are stale: " + ", ".join(changed)
        )
    if forced:
        reasons.append(
            "re-transcription was requested for these edited transcripts: " + ", ".join(forced)
        )
    return (
        "refusing to replace edited transcripts in an unattended run; "
        + "; ".join(reasons)
        + ". Run attended (turn off Batch mode in Studio, or drop --unattended / PODCAST_BATCH) "
        "or in Studio choose Prepare, Advanced, More on Transcribe each track, Run again from here."
    )


def plan_transcription(
    project: EpisodeProject,
    jobs: list[TranscribeJob],
    *,
    overwrite: bool,
    unattended: bool,
    allow_edited: bool = False,
    language: str | None = None,
) -> TranscribePlan:
    """Reuse stored transcripts unless overwrite is requested, the audio changed or the language did.

    Replacing a ``user_edited`` transcript is refused when ``unattended`` unless
    ``allow_edited`` (an explicit confirmation such as Studio Re-transcribe). An explicit
    ``language`` that differs from the one a transcript was made in re-runs it, except an
    edited one, which is kept and listed on ``language_kept_edited`` unless ``allow_edited``.
    A legacy transcript (no ``asr_language``) is compared by its ``Transcript.language``
    (default ``en``) and is never stamped with the requested language.
    """
    existing = {t.key: t for t in project.transcripts}
    plan = TranscribePlan(overwrite=overwrite)
    refused_forced: list[str] = []
    refused_changed: list[str] = []
    refused: list[TranscribeJob] = []
    for job in jobs:
        current = existing.get(job.key)
        sha, stats = audio_identity(job, current)
        plan.audio_hashes[job.key] = sha
        plan.audio_stats[job.key] = stats
        if current is None or (current.audio_sha256 is None and not current.words):
            plan.run.append(job)
            continue
        matches = _audio_matches(project, job, current, sha)
        stale_language = matches and language_changed(
            current.asr_language or current.language, language
        )
        if stale_language and current.user_edited and not overwrite and not allow_edited:
            plan.reused.append(job)
            plan.language_kept_edited.append(job.label)
            continue
        if matches and not overwrite and not stale_language:
            plan.reused.append(job)
            if current.audio_sha256 is None:
                plan.adopted.append(job.key)
            continue
        if current.user_edited:
            if unattended and not allow_edited:
                (refused_forced if matches else refused_changed).append(job.label)
                refused.append(job)
                continue
            plan.overwrite_edited.append(job.track_id)
        plan.run.append(job)
    if refused:
        raise TranscriptOverwriteRefused(_refusal_message(refused_forced, refused_changed), refused)
    return plan


def needs_retime(transcript: Transcript, model: WordAlignerModel) -> bool:
    """Words ``model`` could re-time that it has not, or scored by another score method (#195).

    Transcripts re-timed before scores existed have no ``alignment_score_method``.
    """
    return (
        bool(transcript.words)
        and model.supports_language(transcript.language)
        and (
            transcript.word_aligner != model.id
            or transcript.alignment_score_method != ALIGNMENT_SCORE_METHOD
        )
    )


def plan_retime(
    project: EpisodeProject,
    plan: TranscribePlan,
    engine: TranscriptionEngine,
    *,
    language: str | None,
    allow_edited: bool,
) -> None:
    """Move reused jobs whose ASR cache is on disk into ``plan.run`` so only alignment runs.

    ``run_transcribe_plan`` then reads Whisper's cached words (``use_cache`` stays true) and
    re-aligns them, replacing the stored transcript. Hand-edited transcripts move only with
    ``allow_edited`` (Studio's confirmation); jobs with no ASR cache for the current model,
    language, vocabulary prompt and decode options stay reused and are reported.

    Tries the current (primed) prompt first, then the pre-primer vocabulary-only prompt
    (``full_prompt_text() or None``): a project transcribed before #769 still keys its cache
    by the older prompt, and re-time only reuses cached words, so which prompt produced them
    does not matter as long as the audio and model match. A job whose cache only hits under
    the fallback is recorded on ``plan.retime_fallback`` so ``run_transcribe_plan`` sends it
    that same prompt, not the current one (which would miss again and re-run Whisper).

    The context loaded here is kept on ``plan.context`` and reused by ``run_transcribe_plan``,
    so a vocabulary save during the step cannot turn a re-time into a Whisper run. The
    re-timed transcripts are stamped with this load's revision and show as stale in Studio.
    """
    model = word_aligner_model()
    stored = {t.key: t for t in project.transcripts}
    plan.context = load_transcript_context(project.workspace_path())
    primed_prompt = plan.context.transcription_vocabulary().initial_prompt
    fallback_prompt = plan.context.full_prompt_text() or None
    kept: list[TranscribeJob] = []
    for job in plan.reused:
        current = stored.get(job.key)
        if current is None or not needs_retime(current, model):
            kept.append(job)
            continue
        if current.user_edited and not allow_edited:
            plan.retime_skipped_edited.append(job.label)
            kept.append(job)
            continue
        _, cached = engine.read_asr_cache(
            project,
            recording_job(project, job),
            language=language,
            initial_prompt=primed_prompt,
            audio_sha256=plan.audio_hashes[job.key],
            guard=False,
        )
        used_fallback = False
        if cached is None and fallback_prompt != primed_prompt:
            _, cached = engine.read_asr_cache(
                project,
                recording_job(project, job),
                language=language,
                initial_prompt=fallback_prompt,
                audio_sha256=plan.audio_hashes[job.key],
                guard=False,
            )
            used_fallback = cached is not None
        if cached is None:
            plan.retime_skipped_no_cache.append(job.label)
            kept.append(job)
            continue
        if current.user_edited:
            plan.overwrite_edited.append(job.track_id)
        plan.retime.append(job)
        plan.run.append(job)
        if used_fallback:
            plan.retime_fallback.append(job)
    plan.reused = kept


def retimed_labels(
    project: EpisodeProject, plan: TranscribePlan, align_jobs: Iterable[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """The labels of ``plan.retime`` whose alignment worked, and of those where it failed."""
    aligned = {job["label"] for job in align_jobs if forced_alignment_succeeded(job)}
    worked: list[str] = []
    failed: list[str] = []
    for job in plan.retime:
        (worked if recording_job(project, job).label in aligned else failed).append(job.label)
    return worked, failed


def merge_transcripts_by_key(project: EpisodeProject, new: list[Transcript]) -> None:
    """Replace stored transcripts that share a ``(track, source)`` key with ``new``.

    Other transcripts keep their order; transcripts with a new key are appended.
    """
    by_key = {t.key: t for t in project.transcripts}
    for t in new:
        by_key[t.key] = t
    project.transcripts = list(by_key.values())


def stamp_audio_identity(project: EpisodeProject, plan: TranscribePlan) -> None:
    """Record hash, size and mtime on transcripts that now match this run's media.

    Adopted legacy/seeded transcripts get the hash; reused and freshly transcribed ones
    (whose hash already matches) get the size and mtime that let the next run skip hashing.
    """
    adopted = set(plan.adopted)
    for t in project.transcripts:
        sha = plan.audio_hashes.get(t.key)
        if sha is None:
            continue
        if t.key in adopted:
            t.audio_sha256 = sha
        if t.audio_sha256 == sha:
            t.audio_size, t.audio_mtime_ns = plan.audio_stats[t.key]


def run_transcribe_plan(
    project: EpisodeProject,
    plan: TranscribePlan,
    make_engine: Callable[[], TranscriptionEngine],
    *,
    use_cache: bool,
    **asr_options: Any,
) -> list[Transcript]:
    """Run ASR for ``plan.run``, apply the results to ``project`` and return them.

    Warns for each edited transcript being replaced, stamps the vocabulary revision the
    prompt came from, merges by ``(track, source)`` key, then records audio identity on
    every planned transcript (reused ones too). ``make_engine`` is called only when ASR
    runs; ``asr_options`` (``language``, ``max_word_sec``) go to ``transcribe_all_dialogue``.

    ``plan.retime_fallback`` jobs (#769) get the pre-primer prompt ``plan_retime`` found
    their cache under, so their cache hits again instead of Whisper re-running; everything
    else gets the current primed prompt. The cache found at plan time can be gone by now
    (evicted, cleaned up, a concurrent run), so each fallback job's cache is re-checked
    here before deciding: a miss falls through to the primed prompt so a real decode
    never runs unprimed, which would recreate #769 for that track (#804).
    """
    for track_id in plan.overwrite_edited:
        log.warning("re-transcribing overwrites edited transcript for track %s", track_id)
    transcripts: list[Transcript] = []
    if plan.run:
        ctx = plan.context or load_transcript_context(project.workspace_path())
        vocabulary = ctx.transcription_vocabulary()
        engine = make_engine()
        stored = {t.key: t for t in project.transcripts}
        changed = {
            job.key
            for job in plan.run
            if (old := stored.get(job.key)) is not None
            and not _audio_matches(project, job, old, plan.audio_hashes[job.key])
        }
        fallback_prompt = ctx.full_prompt_text() or None
        fallback_keys = {job.key for job in plan.retime_fallback}
        primed_jobs: list[TranscribeJob] = []
        fallback_jobs: list[TranscribeJob] = []
        hashes = {
            recording_job(project, job).key: sha
            for job in plan.run
            if (sha := plan.audio_hashes.get(job.key)) is not None
        }

        def transcribe(jobs: list[TranscribeJob], prompt: str | None) -> list[Transcript]:
            heard = engine.transcribe_all_dialogue(
                project,
                initial_prompt=prompt,
                jobs=recording_jobs(project, jobs),
                audio_hashes=hashes,
                use_cache=use_cache,
                **asr_options,
            )
            return lane_transcripts(project, jobs, heard)

        for job in plan.run:
            if job.key in fallback_keys:
                _, cached = engine.read_asr_cache(
                    project,
                    recording_job(project, job),
                    language=asr_options.get("language"),
                    initial_prompt=fallback_prompt,
                    audio_sha256=plan.audio_hashes[job.key],
                    guard=False,
                )
                if cached is not None:
                    fallback_jobs.append(job)
                    continue
            primed_jobs.append(job)
        # Prompt and vocabulary_revision must come from this one load: a concurrent
        # edit mints a newer revision, so these transcripts stay stale in Studio.
        if primed_jobs:
            if ctx.initial_prompt_vocabulary_truncated():
                log.warning(
                    "Whisper prompt for this run drops saved vocabulary to fit "
                    "transcribe.initial_prompt_max_chars alongside the punctuation primer "
                    "(#769); shorten the saved terms/guest names or raise the limit"
                )
            transcripts += transcribe(primed_jobs, vocabulary.initial_prompt)
        if fallback_jobs:
            transcripts += transcribe(fallback_jobs, fallback_prompt)
        for t in transcripts:
            t.vocabulary_revision = vocabulary.revision
        # A correction saved to one of these transcripts during ASR is not lost: the
        # runner's save_merged merges words as one value, so both changing them conflicts.
        keep_muted_words(project, transcripts, changed=changed)
        merge_transcripts_by_key(project, transcripts)
    stamp_audio_identity(project, plan)
    return transcripts


def _refresh_silence_flags(
    project: EpisodeProject,
    jobs: Iterable[TranscribeJob],
    audio_hash_for: Callable[[TranscribeJob], str | None],
    options: AsrOptions,
    *,
    bleed_check: bool,
) -> tuple[list[str], int]:
    """Re-flag stored transcripts whose fingerprint no longer matches; see the two callers.

    The evidence scope is part of the fingerprint. Before placement is settled
    (``bleed_check`` off) a transcript already flagged under the full gate with current
    gains, placement, and selected-media revisions is left alone, so a later
    ``transcribe_tracks`` run does not undo reconcile's bleed flags; with ``bleed_check`` on
    only that full-gate fingerprint counts, so evidence from older inputs is recomputed.
    Returns (labels whose audio could not be decoded, transcripts re-flagged).
    """
    stored = {t.key: t for t in project.transcripts}
    skipped: list[str] = []
    refreshed = 0
    levels: SpeechLevels | None = None
    for job in jobs:
        transcript = stored.get(job.key)
        if transcript is None:
            continue
        audio_hash = audio_hash_for(job)
        if audio_hash is None:
            continue
        current = transcript.silence_filter_fingerprint
        accepted = evidence_terms(
            project,
            job.track_id,
            transcript.words,
            options,
            bleed_check=bleed_check,
            source_id=job.source_id,
        )
        first_stream = has_several_audio_streams(job.audio)
        if current is not None and any(
            current
            == silence_filter_fingerprint(
                transcript.words, audio_hash, options, evidence=t, first_stream=first_stream
            )
            for t in accepted
        ):
            continue
        evidence: SpeechLevels | None = None
        term = "own"
        if accepted != ("own",):
            if levels is None:
                levels = SpeechLevels.for_project(project, options, bleed_check=bleed_check)
            evidence = levels
            term = levels.fingerprint_term(job.track_id)
        refreshed += 1
        flagged = refresh_silence_flags(
            transcript.words, job.audio, options, evidence=evidence, track_id=job.track_id
        )
        if flagged is None:
            skipped.append(job.label)
            transcript.silence_filter_fingerprint = None
        else:
            transcript.silence_filter_fingerprint = silence_filter_fingerprint(
                transcript.words, audio_hash, options, evidence=term, first_stream=first_stream
            )
    return skipped, refreshed


def _renumber_archived(transcript: Transcript, kept_ordinals: list[int]) -> None:
    """Move each archive slot to its place among the words that were kept."""
    for rank, entry in enumerate(sorted(transcript.archived_words, key=lambda e: e.ordinal)):
        entry.ordinal = rank + sum(1 for o in kept_ordinals if o < entry.ordinal)


def repair_reused_loops(project: EpisodeProject, plan: TranscribePlan) -> list[dict[str, Any]]:
    """Drop a repetition loop from each stored ``plan.reused`` transcript.

    A transcript stored before the loop guard existed is reused as it is, so the loop
    would survive every plain re-run. This runs the guard's own-text test on it (no
    window ratios are stored). Archive slots keep their place: their ordinals count the
    active words, so they are renumbered around the dropped ones. A transcript with
    ``user_edited`` or a person's decision on any word (locked, ignored or re-timed) is
    left alone, with a warning when it holds a loop; so is one with a word written on
    purpose inside the loop. Returns one entry per repaired job
    in the shape of ``asr_loop_drops``; a repaired transcript has no loop left, so a
    later run returns nothing.
    """
    stored = {t.key: t for t in project.transcripts}
    entries: list[dict[str, Any]] = []
    for job in plan.reused:
        transcript = stored.get(job.key)
        if transcript is None or not transcript.words:
            continue
        preview = drop_looped_words(transcript.words)
        if (
            transcript.user_edited
            or any(
                w.audibility_locked
                or w.ignored
                or w.timing_edited
                or w.text_source in ("person", "agent")
                for w in transcript.words
            )
            or any(w.text_is_deliberate for w in preview.dropped)
        ):
            if preview.dropped:
                log.warning("kept a loop in %s: it holds edited words", job.label)
            continue
        ordinals = {id(w): o for o, w in transcript.active_words_with_ordinals()}
        report = guard_transcript(transcript)
        if report is None or not report.dropped:
            continue
        _renumber_archived(transcript, [ordinals[id(w)] for w in report.kept])
        entries.append(report.as_entry(job.label, job.track_id))
    return entries


def refresh_reused_silence_flags(
    project: EpisodeProject, plan: TranscribePlan, options: AsrOptions
) -> list[str]:
    """Re-flag ``suspect_hallucination`` on ``plan.reused`` transcripts from ``options``.

    Reused transcripts skip ASR. Decode an envelope only when their stored flags do not
    match the current media, settings, word spans and flag state. Legacy transcripts
    have no fingerprint and are checked once. Placement is not settled yet, so the aligner
    gate applies its own-track half only. Returns labels whose audio could not be decoded;
    their fingerprint is cleared so the next run retries (their evidence flags still apply).
    """
    skipped, _ = _refresh_silence_flags(
        project,
        plan.reused,
        lambda job: plan.audio_hashes.get(job.key),
        options,
        bleed_check=False,
    )
    return skipped


def refresh_settled_silence_flags(
    project: EpisodeProject, options: AsrOptions
) -> tuple[list[str], int]:
    """Re-flag every stored dialogue transcript under the full aligner gate (#780).

    Called by ``reconcile_transcript``, after ``align_tracks`` has placed the tracks on one
    session clock, so the bleed half of the gate reads a settled placement. Transcripts
    already flagged under the current placement are left alone (their fingerprint matches).
    Returns (labels whose audio could not be decoded, transcripts re-flagged).
    """
    from podcast_mcp.engines.transcribe import dialogue_transcribe_jobs

    stored = {t.key: t for t in project.transcripts}

    def audio_hash_for(job: TranscribeJob) -> str | None:
        transcript = stored.get(job.key)
        return transcript.audio_sha256 if transcript is not None else None

    return _refresh_silence_flags(
        project, dialogue_transcribe_jobs(project), audio_hash_for, options, bleed_check=True
    )
