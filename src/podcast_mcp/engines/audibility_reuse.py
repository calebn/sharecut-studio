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
import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import numpy as np

from podcast_mcp.util.batch_scope import carry_context_var
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check

if TYPE_CHECKING:
    from pathlib import Path

    from podcast_mcp.config.defaults import EffectiveConfig
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.bleed_echo import EchoPairProfile
    from podcast_mcp.engines.lane_words import LaneTranscript
    from podcast_mcp.models import EpisodeProject
    from podcast_mcp.util.fingerprint import FileStamp


_RUNTIME_HOOK_PREFIX = "_pipeline_"
_STEM_PCM_BUDGET = 128 * 1024 * 1024
MAX_ROW_SETS = 8


class _RunRows:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: OrderedDict[Hashable, list[dict[str, Any]]] = OrderedDict()
        self.defaults: dict[str, Any] | None = None
        self.stems: dict[tuple[Path, FileStamp, Hashable], np.ndarray] = {}
        self.stem_bytes = 0
        self.echo_fact: tuple[bytes, tuple[EchoPairProfile, ...]] | None = None


_run: ContextVar[_RunRows | None] = ContextVar("audibility_run_rows", default=None)
carry_context_var(_run)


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


def _echo_key(
    audio: Mapping[str, np.ndarray], voices: Mapping[str, float], sample_rate: int
) -> bytes:
    """Digest of exactly what the default echo scan reads, in the order it reads it."""
    digest = hashlib.sha256(repr(sample_rate).encode())
    for track_id, samples in audio.items():
        header = (track_id, samples.dtype.str, samples.shape, float(voices[track_id]).hex())
        digest.update(repr(header).encode())
        digest.update(np.ascontiguousarray(samples).data)
    return digest.digest()


def shared_default_echo_pairs(
    audio: Mapping[str, np.ndarray],
    voices: Mapping[str, float],
    *,
    sample_rate: int,
    scan: Callable[[], list[EchoPairProfile]],
) -> list[EchoPairProfile]:
    """Share one default echo scan per audio state inside a run, keyed by content."""
    run = _run.get()
    if run is None:
        return scan()
    key = _echo_key(audio, voices, sample_rate)
    with run.lock:
        fact = run.echo_fact
    if fact is not None and fact[0] == key:
        raise_if_cancel_requested(current_cancel_check())
        return list(fact[1])

    pairs = scan()
    frozen = tuple(pairs)
    with run.lock:
        run.echo_fact = (key, frozen)
    return pairs


def _copy_row_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _copy_row_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy_row_value(v) for v in value]
    if isinstance(value, set):
        return {_copy_row_value(v) for v in value}
    return value


def _copy_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: _copy_row_value(v) for k, v in row.items()} for row in rows]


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
        if kept is not None:
            run.rows.move_to_end(key)
    if kept is None:
        built = build()
        kept = _copy_rows(built)
        with run.lock:
            if key in run.rows:
                run.rows.move_to_end(key)
            else:
                run.rows[key] = kept
                while len(run.rows) > MAX_ROW_SETS:
                    run.rows.popitem(last=False)
        return built
    rows = _copy_rows(kept)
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
