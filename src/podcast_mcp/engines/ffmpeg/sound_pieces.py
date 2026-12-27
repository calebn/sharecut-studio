from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete, ProbeInvalidData
from podcast_mcp.engines.ffmpeg.runtime import _UNTRUSTED_PROTOCOLS
from podcast_mcp.util.process import CalledProcessError, TimeoutExpired

_SCAN_TIMEOUT_SEC = 120.0


class SoundPiece(NamedTuple):
    #: When the file plays it.
    at_sec: float
    length_sec: float


def read_sound_pieces(ffprobe: str, path: Path) -> tuple[str, list[SoundPiece]]:
    """The codec of the first audio stream of *path*, and the pieces that decoding it gives."""
    cmd = [ffprobe, "-v", "error", "-protocol_whitelist", _UNTRUSTED_PROTOCOLS]
    cmd += ["-select_streams", "a:0", "-show_entries"]
    cmd += ["stream=codec_name,sample_rate:frame=pts_time,nb_samples", "-of", "json", str(path)]
    try:
        done = runtime.run(
            cmd, capture_output=True, text=True, check=True, timeout=_SCAN_TIMEOUT_SEC
        )
    except (TimeoutExpired, CalledProcessError, OSError) as exc:
        raise ProbeIncomplete(f"the sound scan failed for {path.name}") from exc
    try:
        found = json.loads(done.stdout)
        [stream] = found["streams"]
        rate = int(stream["sample_rate"])
        pieces = [
            SoundPiece(float(row["pts_time"]), row["nb_samples"] / rate)
            for row in found["frames"]
            if row["nb_samples"]
        ]
    except (ValueError, LookupError, TypeError, ArithmeticError) as exc:
        raise ProbeInvalidData("the sound has no times") from exc
    if not pieces:
        raise ProbeInvalidData("the sound is empty")
    return str(stream.get("codec_name")), pieces


__all__ = ["SoundPiece", "read_sound_pieces"]
