"""A lane align cannot check, or reads off without moving it, is named to the host (#5589)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.models import Transcript, TranscriptWord
from podcast_mcp.project.store import WriteGrantKind, write_grant

SEED = 21


def _session(faint: float, late: float, *, others: float = 0.12) -> dict[str, np.ndarray]:
    """Three talkers; lana is gated, ``late``, and reaches the other mics at ``faint``."""
    dry = {n: np.concatenate([v, v, v[: v.size // 2]]) for n, v in bh.voices(SEED).items()}
    levels = {
        "caleb": {"caleb": 1.0, "audra": others, "lana": faint},
        "audra": {"caleb": others, "audra": 1.0, "lana": faint},
        "lana": {"caleb": 0.06, "audra": 0.15, "lana": 1.0},
    }
    rng = np.random.default_rng(SEED + 1)
    out = {}
    for mic in bh.SPEAKERS:
        heard = sum(gain * dry[voice] for voice, gain in levels[mic].items())
        heard = heard + 0.003 * rng.standard_normal(dry[mic].size)
        if mic == "lana":
            heard[dry[mic] == 0] = 0.0
            heard = np.concatenate([np.zeros(round(late * bh.RATE)), heard])
        out[mic] = heard
    return out


def _long(voice: np.ndarray) -> np.ndarray:
    return np.concatenate([voice, voice, voice[: voice.size // 2]])


def _words(dry: np.ndarray, name: str) -> Transcript:
    words = [
        TranscriptWord(
            text=name + "".join(chr(97 + int(digit)) for digit in str(i)),
            start=start / bh.RATE,
            end=end / bh.RATE,
        )
        for i, (start, end) in enumerate(bh.spurts(dry, gap_sec=0.02))
    ]
    return Transcript(track_id=name, words=words)


def _summaries(
    tmp_path: Path,
    audio: dict[str, np.ndarray],
    runs: int = 1,
    transcripts: tuple[Transcript, ...] = (),
) -> list[str]:
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        project.transcripts.extend(transcripts)
        return [
            run_conversation_align(project, defaults=load_defaults()).summary()
            for _run in range(runs)
        ]


def test_a_lane_no_other_mic_hears_is_named_as_not_checked(tmp_path: Path) -> None:
    for summary in _summaries(tmp_path, _session(0.005, 0.23), runs=2):
        assert "lana: timing not checked, no clear reading against the other mics" in summary
        assert "move the clips of one that sounds early or late" in summary


def test_a_lane_faint_bleed_reads_off_but_does_not_move_is_named(tmp_path: Path) -> None:
    for summary in _summaries(tmp_path, _session(0.006, 0.23), runs=2):
        assert "audra and lana may be about 230 ms out of step; " in summary
        assert "caleb and lana may be about 230 ms out of step (" in summary
        assert "out of step with" not in summary


@pytest.mark.parametrize("faint", [0.006, 0.01, 0.1])
def test_lanes_in_step_and_heard_get_no_timing_warning(tmp_path: Path, faint: float) -> None:
    (summary,) = _summaries(tmp_path, _session(faint, 0.0))
    assert "timing not checked" not in summary
    assert "out of step" not in summary


def test_recordings_that_share_no_sound_get_no_timing_warning(tmp_path: Path) -> None:
    audio = _session(0.0, 0.0, others=0.0)
    audio["lana"] = bh.voices(SEED)["lana"]
    (summary,) = _summaries(tmp_path, audio)
    assert "timing not checked" not in summary


def test_a_lane_the_run_moves_off_a_confirmed_place_is_named_as_moved(tmp_path: Path) -> None:
    seed, early = 7, 0.6
    own = {name: _long(voice) for name, voice in bh.voices(seed).items()}
    own["lana"] = np.roll(own["lana"], -round(early * bh.RATE))
    levels = {
        "caleb": {"caleb": 1.0, "audra": 0.12, "lana": 0.006},
        "audra": {"caleb": 0.12, "audra": 1.0, "lana": 0.006},
        "lana": {"caleb": 0.06, "audra": 0.15, "lana": 1.0},
    }
    rng = np.random.default_rng(seed + 1)
    audio = {}
    for mic in bh.SPEAKERS:
        heard = sum(gain * own[voice] for voice, gain in levels[mic].items())
        heard = heard + 0.003 * rng.standard_normal(own[mic].size)
        if mic == "lana":
            heard[own[mic] == 0] = 0.0
            heard = heard[: -3 * bh.RATE]
        audio[mic] = heard
    transcripts = tuple(_words(own[name][: audio[name].size], name) for name in bh.SPEAKERS)

    (summary,) = _summaries(tmp_path, audio, transcripts=transcripts)

    assert "lana:+0.30s/gaps" in summary
    assert "caleb and lana may be about 300 ms out of step (this run moved lana off" in summary
    assert "nothing was moved" not in summary


def test_two_separate_pairs_keep_the_references_pair(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    audio = {}
    for names, seed in ((("ann", "bob"), SEED), (("cat", "dan"), SEED + 100)):
        dry = dict(zip(names, map(_long, bh.voices(seed).values()), strict=False))
        for mic, other in (names, names[::-1]):
            noise = 1e-4 * rng.standard_normal(dry[mic].size)
            audio[mic] = dry[mic] + 0.1 * dry[other] + noise

    (summary,) = _summaries(tmp_path, audio)

    assert "(ref=ann)" in summary
    assert "cat, dan: compared with each other but not with ann, bob (" in summary
    assert "ann, bob: timing not checked" not in summary
    assert "no clear reading" not in summary


def test_a_lane_words_and_pauses_move_unchecked_is_named_in_one_sentence(tmp_path: Path) -> None:
    late = 0.9
    dry = {name: _long(voice) for name, voice in bh.voices(SEED).items()}
    rng = np.random.default_rng(SEED + 1)
    audio = {
        mic: dry[mic] + 0.12 * dry[other] + 0.003 * rng.standard_normal(dry[mic].size)
        for mic, other in (("caleb", "audra"), ("audra", "caleb"))
    }
    dry["lana"] = audio["lana"] = dry["lana"][round(late * bh.RATE) :]
    transcripts = tuple(_words(dry[name], name) for name in bh.SPEAKERS)

    for summary in _summaries(tmp_path, audio, runs=2, transcripts=transcripts):
        assert (
            "lana: placed +0.62s by words and pauses alone and not checked against the other "
            "mics (" in summary
        )
        assert "lana: timing not checked" not in summary
