"""How much disk a de-bleed run needs, and the refusal when the volume cannot hold it (#6501)."""

from __future__ import annotations

import math
import shutil
from collections.abc import Sequence
from pathlib import Path

from podcast_mcp.engines.debleed_envelope import coupling_factor
from podcast_mcp.util.write_failure import DiskSpaceShortError

FILE_ROUNDING_BYTES = 1 << 18
_GB = 1e9


def scratch_need(
    lengths: Sequence[int],
    offsets: Sequence[float],
    sample_rate: int,
    *,
    reuse: bool,
) -> int:
    """Bytes of scratch files and outputs for tracks of ``lengths`` samples.

    Each track keeps its raw float32 decode and its PCM16 output at its own length. Unless the
    run reuses the stored stage, it also keeps a processed float32 file and a float32 coupling
    copy at the length of the whole timeline. ``FILE_ROUNDING_BYTES`` per track covers WAV
    headers and filesystem block rounding.
    """
    worked = 0
    if not reuse:
        start = min(offsets)
        timeline = max(
            math.ceil((o - start) * sample_rate) + n for o, n in zip(offsets, lengths, strict=True)
        )
        worked = 4 * (timeline + timeline // coupling_factor(sample_rate))
    return sum(6 * n + worked + FILE_ROUNDING_BYTES for n in lengths)


def require_scratch_space(
    directory: Path,
    durations_sec: Sequence[float | None],
    offsets: Sequence[float],
    sample_rate: int,
    *,
    reuse: bool = False,
    held: int = 0,
) -> None:
    """Refuse when the volume cannot hold :func:`scratch_need`, ``held`` bytes of it written.

    Without every duration the size is unknown and a write that runs out of space fails later.
    """
    if not durations_sec or any(d is None or not math.isfinite(d) or d <= 0 for d in durations_sec):
        return
    lengths = [math.ceil((d or 0.0) * sample_rate) for d in durations_sec]
    needed = scratch_need(lengths, offsets, sample_rate, reuse=reuse) - held
    free = shutil.disk_usage(directory).free
    if needed > free:
        raise DiskSpaceShortError(
            f"De-bleed needs about {math.ceil(needed / _GB * 10) / 10:.1f} GB of free disk space; "
            f"{math.floor(free / _GB * 10) / 10:.1f} GB is free. Free some space, then try again."
        )
