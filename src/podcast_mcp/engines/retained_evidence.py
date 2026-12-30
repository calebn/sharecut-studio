"""Between-batch retained track evidence and shared evidence constants (#1958, #6492).

Strictly acyclic leaf module imported by :mod:`podcast_mcp.engines.track_evidence`. Holds the
between-batch ``BaseRetainedEvidence`` LRU cache of read-only spilled arrays, shared evidence
settings/constants, ``Declined``, ``Evidence``, and ``_Entry``. Never imports ``track_evidence``
or ``util.fingerprint``; dynamic hooks on ``track_evidence`` flow through :class:`RetainedDeps`.
"""

from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

import numpy as np

from podcast_mcp import settings
from podcast_mcp.engines.audio import Audio
from podcast_mcp.engines.decode_memo import RACY_SECONDS
from podcast_mcp.engines.evidence_key import EvidenceKey
from podcast_mcp.engines.level_profile import PROFILE_SAMPLE_RATE, LevelProfile, track_profile
from podcast_mcp.engines.pcm_cache import TrackRmsCache

# Keep logger aligned with track_evidence so caplog captures against track_evidence.__name__.
_LOG = logging.getLogger("podcast_mcp.engines.track_evidence")

VERIFY_ENV = "PODCAST_EVIDENCE_VERIFY"
KEEP_ENV = "PODCAST_EVIDENCE_KEEP_MB"
DEFAULT_KEEP_MB = 3072
IDLE_ENV = "PODCAST_EVIDENCE_KEEP_IDLE_S"
DEFAULT_IDLE_S = 2700.0
MAX_IDLE_S = 86400.0
MAX_DECLINED = 256
MAX_ENTRIES = 32
JUMP_SAMPLE_RATE = 8000
WAVEFORM_SAMPLE_RATE = PROFILE_SAMPLE_RATE
_RATES = (JUMP_SAMPLE_RATE, WAVEFORM_SAMPLE_RATE)


class Declined(Enum):
    """Why a track's evidence comes from the render.

    ``empty``, ``envelope`` and ``bleed_restore`` are what ``timeline_render`` reports.
    """

    EMPTY = "empty"
    ENVELOPE = "envelope"
    BLEED_RESTORE = "bleed_restore"
    MIXED_LAYOUT = "mixed_layout"
    MIXED_RATE = "mixed_rate"
    EVALUATOR = "evaluator"
    UNREADABLE = "unreadable"


Evidence = dict[int, np.ndarray]


@dataclass
class _Entry:
    samples: Evidence
    _profiles: dict[int, LevelProfile] = field(default_factory=dict)
    _profiles_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _profile_fn: Callable[[np.ndarray, int], LevelProfile] = field(
        default=track_profile, repr=False
    )

    @property
    def nbytes(self) -> int:
        return sum(array.nbytes for array in self.samples.values())

    def has(self, rates: Collection[int]) -> bool:
        return all(rate in self.samples for rate in rates)

    def cache(self, rate: int) -> TrackRmsCache:
        with self._profiles_lock:
            if rate not in self._profiles:
                self._profiles[rate] = self._profile_fn(self.samples[rate], rate)
            profile = self._profiles[rate]
        return TrackRmsCache(self.samples[rate], rate, recording_profile=profile)


class RevisionStamp(Protocol):
    """Structural file-stamp protocol so ``retained_evidence`` never imports ``fingerprint``."""

    @property
    def mtime_ns(self) -> int:
        """File modification timestamp in nanoseconds."""

    @property
    def ctime_ns(self) -> int:
        """File metadata change timestamp in nanoseconds."""


@dataclass(frozen=True)
class RetainedDeps:
    """Dynamic hooks into :mod:`podcast_mcp.engines.track_evidence` module globals."""

    is_windows: Callable[[], bool]
    now_ns: Callable[[], int]
    monotonic: Callable[[], float]
    build_id: Callable[[], tuple[object, ...] | None]
    stamps: Callable[[Audio], tuple[RevisionStamp, ...]]
    spill_allowed: Callable[[int], bool]
    spill: Callable[[np.ndarray], np.ndarray]
    verify: Callable[[_Entry, Evidence | Declined | _Entry], None]
    make_entry: Callable[[Evidence], _Entry]
    max_entries: Callable[[], int]


def keep_bytes() -> int:
    """The disk cap on retained evidence now in force; read live. ``0`` (or less) keeps nothing.

    A value that is not finite is the default, as an unparsable one is.
    """
    megabytes = settings.number(KEEP_ENV, DEFAULT_KEEP_MB)
    if not math.isfinite(megabytes):
        megabytes = DEFAULT_KEEP_MB
    return max(0, int(megabytes * (1 << 20)))


def idle_seconds() -> float:
    """The idle time before retained evidence is released; read live. ``0`` or less never releases.

    A value that is not finite is the default; one above ``MAX_IDLE_S`` is ``MAX_IDLE_S``, since
    a longer wait would overflow the timer.
    """
    seconds = settings.number(IDLE_ENV, DEFAULT_IDLE_S)
    return min(seconds, MAX_IDLE_S) if math.isfinite(seconds) else DEFAULT_IDLE_S


def _superseded(old: EvidenceKey, new: EvidenceKey) -> bool:
    """Whether ``old`` is the same tree and curve as ``new`` over other revisions of the sources."""
    return old.nodes == new.nodes and old.curve == new.curve and old.revisions != new.revisions


def sources_unchanged(
    key: EvidenceKey,
    tree: Audio,
    started: int,
    stamps_fn: Callable[[Audio], tuple[RevisionStamp, ...]],
) -> bool:
    """Whether the sources still have the key's stamps and, at ``started``, were not racy.

    ``started`` is the clock before the build read them: a rewrite after a read that shares
    its stamp is only ruled out by a source that was already old then.
    """
    try:
        stamps = stamps_fn(tree)
    except OSError:
        return False
    return stamps == key.revisions and all(
        started - max(stamp.mtime_ns, stamp.ctime_ns) >= RACY_SECONDS * 1e9 for stamp in stamps
    )


class BaseRetainedEvidence:
    """Whole-track evidence kept between batches as read-only maps of unlinked temp files.

    A batch store asks this one on a miss. An entry is kept only when every source still has the
    stamp the key names after the build and none is recent enough to share it with a rewrite.
    The disk cap, the entry bound and the idle release are the settings above; a failed spill
    or an unsuitable temp directory hands the caller the RAM arrays and keeps nothing.
    """

    def __init__(self, deps: RetainedDeps) -> None:
        self._deps = deps
        self._entries: OrderedDict[EvidenceKey, _Entry] = OrderedDict()
        self._declined: OrderedDict[EvidenceKey, Declined] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._building: dict[EvidenceKey, threading.Lock] = {}
        self._timer: threading.Timer | None = None
        self._active = 0.0
        self._ffmpeg: tuple[object, ...] | None = None

    def get_or_build(
        self,
        key: EvidenceKey,
        tree: Audio,
        build: Callable[[], Evidence | Declined],
        rates: tuple[int, ...] = _RATES,
    ) -> Evidence | Declined | _Entry:
        """The kept evidence of ``key`` at ``rates``, else ``build()`` of those, kept when that is exact and fits."""
        cap = keep_bytes()
        if cap == 0 or self._deps.is_windows():
            self.clear()
            return build()
        with self._lock:
            known = self._find(key, rates)
            builder = (
                None if known is not None else self._building.setdefault(key, threading.Lock())
            )
        if known is not None:
            return self._hit(known, build)
        assert builder is not None
        with builder:
            try:
                with self._lock:
                    known = self._find(key, rates)
                if known is not None:
                    return self._hit(known, build)
                return self._keep(key, tree, build, cap)
            finally:
                with self._lock:
                    if self._building.get(key) is builder:
                        del self._building[key]

    def _hit(
        self, known: _Entry | Declined, build: Callable[[], Evidence | Declined]
    ) -> _Entry | Declined:
        if isinstance(known, _Entry) and settings.flag(VERIFY_ENV):
            self._deps.verify(known, build())
        return known

    def _keep(
        self, key: EvidenceKey, tree: Audio, build: Callable[[], Evidence | Declined], cap: int
    ) -> Evidence | Declined | _Entry:
        build_id = self._deps.build_id()
        with self._lock:
            if build_id is not None and self._ffmpeg not in (None, build_id):
                self._drop_all()
            self._ffmpeg = build_id or self._ffmpeg
        started = self._deps.now_ns()
        built = build()
        if (
            build_id is None
            or self._deps.build_id() != build_id
            or not sources_unchanged(key, tree, started, self._deps.stamps)
        ):
            return built
        if isinstance(built, Declined):
            with self._lock:
                self._declined[key] = built
                while len(self._declined) > MAX_DECLINED:
                    self._declined.popitem(last=False)
            return built
        size = sum(array.nbytes for array in built.values())
        if size > cap or not self._deps.spill_allowed(size):
            return built
        try:
            entry = self._deps.make_entry(
                {rate: self._deps.spill(array) for rate, array in built.items()}
            )
        except Exception as exc:
            _LOG.info("evidence not retained: the spill failed (%s)", exc)
            return built
        with self._lock:
            for old in [k for k in self._entries if _superseded(k, key)]:
                self._bytes -= self._entries.pop(old).nbytes
            for old in [k for k in self._declined if _superseded(k, key)]:
                del self._declined[old]
            if (replaced := self._entries.pop(key, None)) is not None:
                self._bytes -= replaced.nbytes
            self._entries[key] = entry
            self._bytes += entry.nbytes
            max_entries = self._deps.max_entries()
            while len(self._entries) > 1 and (
                self._bytes > cap or len(self._entries) > max_entries
            ):
                _, oldest = self._entries.popitem(last=False)
                self._bytes -= oldest.nbytes
            self._touch()
        return entry

    def _find(self, key: EvidenceKey, rates: Collection[int]) -> _Entry | Declined | None:
        entry = self._entries.get(key)
        found: _Entry | Declined | None
        if entry is not None and entry.has(rates):
            self._entries.move_to_end(key)
            found = entry
        else:
            found = self._declined.get(key)
        if found is not None:
            self._touch()
        return found

    def _touch(self) -> None:
        """Note activity and arm the idle timer if none is pending; the lock is held."""
        self._active = self._deps.monotonic()
        idle = idle_seconds()
        if self._timer is None and (self._entries or self._declined) and idle > 0:
            self._arm(idle)

    def _arm(self, delay: float) -> None:
        timer = threading.Timer(delay, self._fire)
        timer.daemon = True
        self._timer = timer
        try:
            timer.start()
        except RuntimeError:
            self._timer = None

    def _fire(self) -> None:
        """The timer's callback; a timer that ``clear`` or a newer arm replaced does nothing."""
        with self._lock:
            if self._timer is threading.current_thread():
                self._release_locked()

    def _release_if_idle(self) -> None:
        with self._lock:
            self._release_locked()

    def _release_locked(self) -> None:
        """Drop everything if idle long enough and nothing is building, else look again.

        The lock is held.
        """
        self._timer = None
        idle = idle_seconds()
        if not (self._entries or self._declined) or idle <= 0:
            return
        remaining = idle - (self._deps.monotonic() - self._active)
        if self._building or remaining > 0:
            self._arm(max(remaining, 0.0) or idle)
            return
        self._drop_all()

    def _drop_all(self) -> None:
        self._entries.clear()
        self._declined.clear()
        self._bytes = 0

    def clear(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._drop_all()

    def held_bytes(self) -> int:
        with self._lock:
            return self._bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
