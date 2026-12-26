"""Which previews to keep when a show's cameras need more room than there is (#6034).

Previews are worth most near the playhead. The smaller playback files are kept for the whole
show before the larger ones, so that every place has a picture where that fits. The larger ones
follow outward from the playhead, and the 1080p files come last.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import fmean

from podcast_mcp.engines.video_cache import CacheBucket
from podcast_mcp.engines.video_proxy_plan import DEFAULT_SEGMENT_DURATION_SEC

#: Distances are in playback files of ten seconds. Up to two minutes from the playhead both small
#: sizes come first, and what is there is never removed: it may be playing now.
_NEAR_FILES = 12.0
#: A preview that is missing this close to the playhead can't wait.
_SOON_FILES = 6.0
#: How much closer a file has to be than one that is there to take its room. Without it, two
#: places a few seconds apart would take turns to throw each other's files away.
_CLOSER_BY_FILES = 6.0
#: Of the 1080p files, the one that plays and the ones beside it stay.
_PLAYING_FILES = 1.0
#: The most of the room that is left free for files that turn out larger than the ones before.
_SLACK_FRACTION = 0.05
_SMALL: frozenset[CacheBucket] = frozenset({"proxies_360p", "proxies_540p"})


@dataclass(frozen=True, slots=True)
class PreviewPlace:
    """The playhead, for one camera file."""

    #: The second of the file at the playhead, or the closest one to it that the show uses.
    sec: float = 0.0
    #: How far the show is from using the file.
    away_sec: float = 0.0

    @property
    def away_files(self) -> float:
        return self.away_sec / DEFAULT_SEGMENT_DURATION_SEC


@dataclass(frozen=True, slots=True)
class PreviewFile:
    """One preview, there or still to be made."""

    quick_fp: str
    asset_key: str
    bucket: CacheBucket
    #: How many playback files lie between it and the playhead.
    distance: float
    #: 0 for one that is still to be made.
    size: int
    #: Whether the show uses it. One that it doesn't goes first.
    needed: bool = True
    #: It stays, whatever is missing.
    stays: bool = False


@dataclass(frozen=True, slots=True)
class PreviewRoomPlan:
    """What to make, what there is no room for, and what can go to make room, first to last."""

    build: tuple[PreviewFile, ...] = ()
    left_out: tuple[PreviewFile, ...] = ()
    spare: tuple[PreviewFile, ...] = ()
    #: About how much the next files take.
    coming_bytes: int = 0

    def worth_a_run(self, files_ahead: int) -> bool:
        """Whether a build that had stopped should go on for this.

        While the show plays, the playhead comes closer to a few files all the time. Those wait
        until there are *files_ahead* of them, so that the host works in a few runs.
        """
        return bool(self.build) and (
            not self.left_out
            or len(self.build) >= files_ahead
            or any(file.bucket in _SMALL and file.distance <= _SOON_FILES for file in self.build)
        )


@dataclass(slots=True)
class _Sizes:
    """What a file takes, going by the ones that are there."""

    by_file: dict[tuple[str, CacheBucket], float] = field(default_factory=dict)
    by_bucket: dict[CacheBucket, float] = field(default_factory=dict)
    playback: float = 1.0

    @classmethod
    def of(cls, files: Sequence[PreviewFile]) -> _Sizes:
        sizes: dict[tuple[str, CacheBucket], list[int]] = {}
        for file in files:
            if file.size:
                sizes.setdefault((file.quick_fp, file.bucket), []).append(file.size)
        by_bucket: dict[CacheBucket, list[int]] = {}
        for (_fp, bucket), found in sizes.items():
            by_bucket.setdefault(bucket, []).extend(found)
        playback = [size for bucket in _SMALL for size in by_bucket.get(bucket, ())]
        return cls(
            {key: fmean(found) for key, found in sizes.items()},
            {bucket: fmean(found) for bucket, found in by_bucket.items()},
            fmean(playback) if playback else 1.0,
        )

    def guess(self, file: PreviewFile) -> float:
        own = self.by_file.get((file.quick_fp, file.bucket))
        return own if own is not None else self.by_bucket.get(file.bucket, self.playback)


def _order(file: PreviewFile) -> tuple[int, float, str, str]:
    """The files worth most sort first. Those worth 0 are never removed."""
    distance = file.distance - _CLOSER_BY_FILES if file.size else file.distance
    small = file.bucket in _SMALL
    near = file.distance <= (_NEAR_FILES if small else _PLAYING_FILES)
    if file.bucket == "sprites" or (file.size and (file.stays or (near and file.needed))):
        worth = 0
    elif not file.needed:
        worth = 5
    elif not small:
        worth = 4
    elif near:
        worth = 1
    else:
        worth = 2 if file.bucket == "proxies_360p" else 3
    return worth, distance, file.quick_fp, file.asset_key


def plan_preview_room(
    files: Sequence[PreviewFile], room_bytes: int, *, files_ahead: int
) -> PreviewRoomPlan:
    """Fit *files* into *room_bytes*, the ones worth most first.

    *files_ahead* is how many files are made before the next plan. Nothing that is spare here is
    also to be made: what the plan makes is always worth more than all that can go for it.
    """
    sizes = _Sizes.of(files)
    ordered = sorted((*_order(file), i) for i, file in enumerate(files))
    largest = max((sizes.guess(file) for file in files if not file.size), default=0.0)
    ahead = files_ahead * largest
    slack = min(ahead, room_bytes * _SLACK_FRACTION)
    build: list[PreviewFile] = []
    left_out: list[PreviewFile] = []
    spare: list[PreviewFile] = []
    taken = 0.0
    for worth, *_rest, i in ordered:
        file = files[i]
        if file.size:
            taken += file.size
            if worth > 0 and (left_out or taken > room_bytes):
                spare.append(file)
        elif file.needed:
            taken += sizes.guess(file)
            if left_out or taken > room_bytes - slack:
                left_out.append(file)
            else:
                build.append(file)
    coming = min(ahead, sum(sizes.guess(file) for file in build))
    return PreviewRoomPlan(tuple(build), tuple(left_out), tuple(reversed(spare)), round(coming))


__all__ = [
    "PreviewFile",
    "PreviewPlace",
    "PreviewRoomPlan",
    "plan_preview_room",
]
