"""In-process token-bucket and concurrency limiters (no external deps).

Generous defaults; tune via ``PODCAST_*`` env vars. Process-local memory is
enough for a single ``podcast gui`` / relay worker.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from podcast_mcp import settings


def env_flag(name: str, *, default: bool = True) -> bool:
    raw = settings.read(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


def env_float(name: str, default: float) -> float:
    return settings.number(name, default)


def env_int(name: str, default: int) -> int:
    return int(env_float(name, float(default)))


def is_review_audio_path(path: str) -> bool:
    """Classify review audio routes after removing query and case differences.

    The markers intentionally match as substrings to preserve existing guest routes,
    including image variants such as ``pending-preview-image``.
    """
    normalized = path.partition("?")[0].casefold()
    return any(
        marker in normalized
        for marker in (
            "/audio",
            "/pending-preview",
            "/audition-context",
            "/daw/waveform/tiles/",
        )
    )


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    bucket: str
    retry_after_sec: float = 0.0

    @property
    def retry_after_header(self) -> str:
        return str(max(1, int(self.retry_after_sec + 0.999)))


#: The part of its burst a charged bucket earns back before it serves again. Serving at the
#: first token would switch a video on and off every few seconds.
_RESUME_FRACTION = 0.05


class TokenBucket:
    """Thread-safe token bucket: ``rate_per_min`` refill, ``burst`` capacity."""

    def __init__(
        self,
        rate_per_min: float,
        burst: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rate_per_sec = max(0.0, float(rate_per_min)) / 60.0
        self.burst = max(1.0, float(burst))
        self._tokens = self.burst
        self._spent = False
        self._clock = clock
        self._updated = self._clock()
        self._lock = threading.Lock()

    def try_take(self, n: float = 1.0) -> tuple[bool, float]:
        """Return ``(allowed, retry_after_sec)``."""
        need = max(0.0, float(n))
        with self._lock:
            self._refill()
            floor = self.burst * _RESUME_FRACTION if self._spent else 0.0
            deficit = floor + need - self._tokens
            if deficit <= 0:
                self._spent = False
                self._tokens -= need
                return True, 0.0
            if self.rate_per_sec <= 0:
                return False, 60.0
            return False, deficit / self.rate_per_sec

    def refund(self, n: float) -> None:
        """Give back *n* that ``try_take`` took for something that then did not happen."""
        with self._lock:
            self._refill()
            self._tokens = min(self.burst, self._tokens + max(0.0, float(n)))

    def charge(self, n: float) -> None:
        """Take *n* that was already used, even past zero: then ``try_take`` says no for a while."""
        with self._lock:
            self._refill()
            self._tokens -= max(0.0, float(n))
            self._spent = self._spent or self._tokens < 0

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._updated
        self._updated = now
        if self.rate_per_sec > 0:
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate_per_sec)


class KeyedLimiter:
    """Per-key token buckets sharing the same rate/burst policy."""

    def __init__(
        self,
        *,
        rate_per_min: float,
        burst: float,
        bucket_name: str,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rate_per_min = float(rate_per_min)
        self.burst = float(burst)
        self.bucket_name = bucket_name
        self.max_keys = max_keys
        self._clock = clock
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, n: float = 1.0) -> RateLimitDecision:
        bucket = self._bucket_for(key)
        ok, retry = bucket.try_take(n)
        return RateLimitDecision(
            allowed=ok,
            bucket=self.bucket_name,
            retry_after_sec=retry,
        )

    def refund(self, key: str, n: float = 1.0) -> None:
        """Give back what ``allow`` took for *key* when the work it allowed did not happen."""
        self._bucket_for(key).refund(n)

    def charge(self, key: str, n: float) -> None:
        """Count *n* that *key* already used, such as bytes sent."""
        self._bucket_for(key).charge(n)

    def _bucket_for(self, key: str) -> TokenBucket:
        with self._lock:
            b = self._buckets.get(key)
            if b is not None:
                return b
            if len(self._buckets) >= self.max_keys:
                # Drop an arbitrary old key to bound memory.
                self._buckets.pop(next(iter(self._buckets)))
            b = TokenBucket(self.rate_per_min, self.burst, clock=self._clock)
            self._buckets[key] = b
            return b

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


@dataclass(frozen=True)
class Spend:
    """*n* from *key*'s bucket in *limiter*: one of the buckets a request must fit."""

    limiter: KeyedLimiter
    key: str
    n: float = 1.0


def allow_all(spends: Sequence[Spend]) -> RateLimitDecision:
    """Spend from every bucket or from none: when one refuses, what the earlier ones took goes
    back, so a refused request never uses up another bucket. The refusal is the first one met."""
    taken: list[Spend] = []
    for spend in spends:
        decision = spend.limiter.allow(spend.key, spend.n)
        if not decision.allowed:
            refund_all(taken)
            return decision
        taken.append(spend)
    bucket = spends[-1].limiter.bucket_name if spends else ""
    return RateLimitDecision(allowed=True, bucket=bucket)


def refund_all(spends: Sequence[Spend]) -> None:
    """Give back spends that ``allow_all`` allowed for work that then did not happen."""
    for spend in spends:
        spend.limiter.refund(spend.key, spend.n)


class ConcurrencyGate:
    """Per-key in-flight counter with a hard max."""

    def __init__(self, *, limit: int, bucket_name: str) -> None:
        self.limit = max(1, int(limit))
        self.bucket_name = bucket_name
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def try_enter(self, key: str) -> RateLimitDecision:
        with self._lock:
            cur = self._counts.get(key, 0)
            if cur >= self.limit:
                return RateLimitDecision(
                    allowed=False,
                    bucket=self.bucket_name,
                    retry_after_sec=1.0,
                )
            self._counts[key] = cur + 1
            return RateLimitDecision(allowed=True, bucket=self.bucket_name)

    def exit(self, key: str) -> None:
        with self._lock:
            cur = self._counts.get(key, 0)
            if cur <= 1:
                self._counts.pop(key, None)
            else:
                self._counts[key] = cur - 1

    def reset(self) -> None:
        with self._lock:
            self._counts.clear()


def public_bucket_name(bucket: str) -> str:
    """Strip internal ``host_`` scope prefixes before exposing a bucket label to guests."""
    return bucket.removeprefix("host_")


def rate_limit_detail(decision: RateLimitDecision) -> dict[str, Any]:
    return {
        "detail": "rate limit exceeded",
        "bucket": public_bucket_name(decision.bucket),
        "retry_after_sec": round(decision.retry_after_sec, 3),
    }


@dataclass(frozen=True)
class RateSpec:
    """A ``KeyedLimiter`` row: ``<env_prefix>_RPM`` and ``<env_prefix>_BURST`` override the defaults."""

    attr: str
    bucket: str
    env_prefix: str
    rpm: float
    burst: float

    def build(self, clock: Callable[[], float]) -> KeyedLimiter:
        return KeyedLimiter(
            rate_per_min=env_float(f"{self.env_prefix}_RPM", self.rpm),
            burst=env_float(f"{self.env_prefix}_BURST", self.burst),
            bucket_name=self.bucket,
            clock=clock,
        )


@dataclass(frozen=True)
class GateSpec:
    """A ``ConcurrencyGate`` row: ``env`` overrides the default in-flight limit."""

    attr: str
    bucket: str
    env: str
    limit: int

    def build(self) -> ConcurrencyGate:
        return ConcurrencyGate(limit=env_int(self.env, self.limit), bucket_name=self.bucket)


class LimiterSet:
    """A composite whose limiters are the rows of ``TABLE``, one attribute per row.

    A subclass lists its rows and annotates each attribute for the type checker;
    ``tests/test_limiter_table.py`` holds the two in step. ``reset()`` walks the table.
    """

    TABLE: ClassVar[tuple[RateSpec | GateSpec, ...]] = ()

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        limiter_clock = clock or time.monotonic
        for spec in self.TABLE:
            built = spec.build(limiter_clock) if isinstance(spec, RateSpec) else spec.build()
            setattr(self, spec.attr, built)

    def reset(self) -> None:
        for spec in self.TABLE:
            getattr(self, spec.attr).reset()
