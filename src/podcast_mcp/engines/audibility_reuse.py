"""One word-audibility map per audio revision inside a pipeline run (#2890).

Reconcile, precorrect and the post-FX reconcile each measure every word against the same
decoded dialogue audio. The measurement reads a word's source-clock span, the placement of
its recording and the audio itself; its text and ``suppressed`` flag only pass through to the
row. So a run keeps the measured rows under the audio revision, the analysis policy and the
words' placement and time spans, and re-stamps the two pass-through fields from the words in
hand. Every reader gets its own copy of the rows.
"""

from __future__ import annotations

import copy
import math
import threading
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.tracks import dialogue_track_ids

if TYPE_CHECKING:
    from pathlib import Path

    import numpy as np

    from podcast_mcp.config.defaults import EffectiveConfig
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.bleed_echo import EchoPairProfile
    from podcast_mcp.engines.lane_words import LaneTranscript
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.util.fingerprint import FileStamp

    _EchoTrackInput = tuple[str, np.ndarray, int, float, float]


_RUNTIME_HOOK_PREFIX = "_pipeline_"
_STEM_PCM_BUDGET = 128 * 1024 * 1024
_MAX_SHARED_ECHO_TRACKS = 8
_EchoKey = tuple[int, tuple[tuple[str, int, int, str, str], ...]]


class _RunRows:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: dict[Hashable, list[dict[str, Any]]] = {}
        self.defaults: dict[str, Any] | None = None
        self.stems: dict[tuple[Path, FileStamp, Hashable], np.ndarray] = {}
        self.stem_bytes = 0
        self.echo_fact: tuple[_EchoKey, tuple[EchoPairProfile, ...]] | None = None


_run: ContextVar[_RunRows | None] = ContextVar("audibility_run_rows", default=None)


@contextmanager
def audibility_run_scope() -> Iterator[None]:
    """Share audibility rows, published stem samples, and echo facts for one run.

    A nested scope shares the outer one.
    """
    if _run.get() is not None:
        yield
        return
    token = _run.set(_RunRows())
    try:
        yield
    finally:
        _run.reset(token)


def scope_active() -> bool:
    return _run.get() is not None


def _same_stem(path: Path, resolved: Path, stamp: FileStamp) -> bool:
    try:
        return path.resolve(strict=True) == resolved and file_stamp(resolved) == stamp
    except (OSError, RuntimeError):
        return False


def shared_stem_pcm(
    path: Path,
    resolved: Path,
    stamp: FileStamp,
    decoder: Hashable,
    decode: Callable[[], np.ndarray],
) -> np.ndarray | None:
    """Read one published stem under this run's byte limit, or defer to the caller's reader."""
    run = _run.get()
    if run is None:
        return None
    key = (resolved, stamp, decoder)
    with run.lock:
        kept = run.stems.get(key)
    if not _same_stem(path, resolved, stamp):
        return None
    if kept is not None:
        raise_if_cancel_requested(current_cancel_check())
        return kept

    samples = decode()
    if _same_stem(path, resolved, stamp):
        with run.lock:
            if key not in run.stems and 0 < samples.nbytes <= _STEM_PCM_BUDGET - run.stem_bytes:
                samples.flags.writeable = False
                run.stems[key] = samples
                run.stem_bytes += samples.nbytes
    return samples


def shared_default_echo_pairs(
    tracks: tuple[_EchoTrackInput, ...],
    *,
    sample_rate: int,
    scan: Callable[[], list[EchoPairProfile]],
) -> list[EchoPairProfile]:
    """Share one default echo scan for ordered, already retained published stems."""
    run = _run.get()
    if run is None or not 2 <= len(tracks) <= _MAX_SHARED_ECHO_TRACKS:
        return scan()
    if any(
        samples.flags.writeable
        or not samples.flags.c_contiguous
        or samples.ndim != 1
        or samples.dtype != "float32"
        or not math.isfinite(gain)
        or not math.isfinite(reference)
        for _, samples, _, gain, reference in tracks
    ):
        return scan()

    key = (
        sample_rate,
        tuple(
            (track_id, id(samples), track_rate, float(gain).hex(), float(reference).hex())
            for track_id, samples, track_rate, gain, reference in tracks
        ),
    )
    with run.lock:
        retained_ids = {id(samples) for samples in run.stems.values()}
        admitted = all(id(samples) in retained_ids for _, samples, _, _, _ in tracks)
        fact = run.echo_fact
    if not admitted:
        return scan()
    if fact is not None and fact[0] == key:
        raise_if_cancel_requested(current_cancel_check())
        return list(fact[1])

    pairs = scan()
    frozen = tuple(pairs)
    with run.lock:
        run.echo_fact = (key, frozen)
    return pairs


def audio_identity(
    project: EpisodeProject, *, unprocessed: bool, defaults: EffectiveConfig
) -> Hashable | None:
    """What the decoded dialogue audio of a cache set was read from, or ``None`` if unshareable.

    ``None`` outside a run scope and for a project with a transcript-gated dialogue track,
    whose evidence is rendered from the suppressed words and not named by the audio state.
    ``unprocessed`` only changes the audio of a track with an active effects chain, so
    without one the two build modes share an identity.
    """
    if not scope_active():
        return None
    from podcast_mcp.engines.audio_audit import _fresh_stem_path, has_active_chain
    from podcast_mcp.engines.reconciliation_state import audio_state_fingerprint

    track_ids = sorted(dialogue_track_ids(project))
    if any(
        (track := project.track_by_id(tid)) is not None and track.transcript_gate
        for tid in track_ids
    ):
        return None
    stems = []
    for tid in track_ids:
        stem = _fresh_stem_path(project, tid, defaults=defaults)
        stems.append((tid, file_stamp(stem).revision if stem is not None else None))
    chained = unprocessed and any(has_active_chain(project, tid) for tid in track_ids)
    return (chained, audio_state_fingerprint(project, defaults=defaults), tuple(stems))


def _words_signature(lanes: list[LaneTranscript]) -> Hashable:
    return tuple(
        (
            lane.transcript.key,
            lane.placement_source_ids,
            lane.placements,
            tuple((w.start, w.end) for w in lane.transcript.words),
        )
        for lane in lanes
    )


def shared_rows(
    project: EpisodeProject,
    lanes: list[LaneTranscript],
    *,
    identity: Hashable | None,
    policy: AnalysisPolicy,
    defaults: EffectiveConfig,
    build: Callable[[], list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """``build()``, or this run's earlier rows for the same audio, policy and word spans.

    The returned rows belong to the caller; the run keeps its own. The run is bound to the
    first ``defaults`` it serves, less the per-step runtime hooks (``_pipeline_*``: persist,
    cancel check), which are fresh closures each step: the audio identity names only part of that config, so a
    reader with different defaults builds its own rows. A lane with no clip of its own is
    timed through clips on other tracks that neither the identity nor the signature names,
    so a run with one never shares.
    """
    run = _run.get()
    if run is None or identity is None or not all(lane.placed for lane in lanes):
        return build()
    config = {k: v for k, v in defaults.items() if not k.startswith(_RUNTIME_HOOK_PREFIX)}
    with run.lock:
        if run.defaults is None:
            run.defaults = copy.deepcopy(config)
            same = True
        else:
            try:
                same = bool(run.defaults == config)
            except (TypeError, ValueError):
                same = False
    if not same:
        return build()
    key = (identity, policy, _words_signature(lanes))
    with run.lock:
        kept = run.rows.get(key)
    if kept is None:
        built = build()
        kept = copy.deepcopy(built)
        with run.lock:
            run.rows.setdefault(key, kept)
        return built
    rows = copy.deepcopy(kept)
    words = {tr.key: tr.words for tr in project.transcripts}
    try:
        stamped = [
            (row, words[(row["track_id"], row["source_id"])][row["word_index"]]) for row in rows
        ]
    except (KeyError, IndexError):
        return build()
    for row, word in stamped:
        row["text"] = word.text
        row["suppressed"] = word.suppressed
    return rows
