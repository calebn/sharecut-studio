"""Acoustic confirm on real microphone audio: chance peaks between unrelated speech.

The lab_bleed clips are real recordings. Each clip's audra and caleb tracks hear the
same room, so they correlate through bleed. Tracks from different clips are unrelated
speech, so any offset found between them is a chance peak (#5589).
"""

from __future__ import annotations

import itertools
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.edits.conversation_align import acoustic_clip_offset
from podcast_mcp.engines.align import AlignmentResult, estimate_offset_from_arrays
from podcast_mcp.engines.ffmpeg import FFmpegEngine

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "lab_bleed"
# Clips whose two tracks share audible bleed. caleb_direct is left out: its bleed is too
# faint to confirm either way.
BLEED_CLIPS = (
    "audra_lana_overlap",
    "audra_only_intro",
    "observed_sound_not_to_keep",
    "unwanted_mic_noise",
)
ALL_CLIPS = (*BLEED_CLIPS, "caleb_direct")


def _wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / audio.getframerate()


@pytest.fixture(scope="module")
def mono_wavs(tmp_path_factory: pytest.TempPathFactory) -> dict[tuple[str, str], Path]:
    out_dir = tmp_path_factory.mktemp("lab_bleed_mono")
    engine = FFmpegEngine()
    wavs: dict[tuple[str, str], Path] = {}
    for clip in ALL_CLIPS:
        for track in ("audra", "caleb"):
            decoded = out_dir / f"{clip}-{track}-decoded.wav"
            engine.extract_segment(FIXTURE_DIR / f"{clip}-{track}.flac", decoded, 0.0, 10_000.0)
            with wave.open(str(decoded), "rb") as audio:
                rate = audio.getframerate()
                channels = audio.getnchannels()
                pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
            mono = pcm.reshape(-1, channels).mean(axis=1).astype("<i2")
            path = out_dir / f"{clip}-{track}.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(rate)
                audio.writeframes(mono.tobytes())
            wavs[(clip, track)] = path
    return wavs


@pytest.fixture(autouse=True)
def _stdlib_durations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.probe_wav_duration_sec", _wav_duration
    )


def test_unrelated_recordings_confirm_no_offset(
    mono_wavs: dict[tuple[str, str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs = [
        (mono_wavs[(ref_clip, "audra")], mono_wavs[(src_clip, "caleb")])
        for ref_clip, src_clip in itertools.permutations(ALL_CLIPS, 2)
    ]
    for ref, src in pairs:
        assert acoustic_clip_offset(ref, src) is None, (ref.name, src.name)
    monkeypatch.setattr("podcast_mcp.edits.conversation_align.ACOUSTIC_MIN_PEAK_Z", 0.0)
    raw_only_moves = sum(acoustic_clip_offset(ref, src) is not None for ref, src in pairs)
    # The raw 0.05 peak floor alone trusts some of these chance peaks.
    assert raw_only_moves > 0


def test_real_bleed_still_confirms(mono_wavs: dict[tuple[str, str], Path]) -> None:
    offsets = []
    for clip in BLEED_CLIPS:
        found = acoustic_clip_offset(mono_wavs[(clip, "audra")], mono_wavs[(clip, "caleb")])
        assert found is not None, clip
        offsets.append(found.offset_sec)
    # One room, one recorder chain: every clip finds the same lag.
    assert max(offsets) - min(offsets) < 0.04


def test_peak_z_separates_a_delayed_copy_from_independent_noise() -> None:
    rng = np.random.default_rng(5589)
    rate = 8000
    talk = rng.standard_normal(4 * rate)
    other = rng.standard_normal(4 * rate)
    path = Path("unused.wav")

    def estimate(src: np.ndarray) -> AlignmentResult:
        return estimate_offset_from_arrays(
            talk, src, max_lag_sec=1.0, sample_rate=rate, reference=path, source=path
        )

    bleed = estimate(other + 0.1 * np.roll(talk, 800))
    unrelated = estimate(other)
    assert bleed.peak_z is not None and bleed.peak_z > 10.0
    assert bleed.offset_sec == pytest.approx(0.1, abs=1 / rate)
    assert unrelated.peak_z is not None and unrelated.peak_z < 10.0
