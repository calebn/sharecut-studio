from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.models import Clip, EpisodeProject, Transcript, TranscriptWord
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
    prepare: Callable[[EpisodeProject], None] | None = None,
) -> list[str]:
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        project.transcripts.extend(transcripts)
        if prepare:
            prepare(project)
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


def _two_pairs() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(5)
    audio = {}
    for names, seed in ((("ann", "bob"), SEED), (("cat", "dan"), SEED + 100)):
        dry = dict(zip(names, map(_long, bh.voices(seed).values()), strict=False))
        for mic, other in (names, names[::-1]):
            noise = 1e-4 * rng.standard_normal(dry[mic].size)
            audio[mic] = dry[mic] + 0.1 * dry[other] + noise
    return audio


def test_two_separate_pairs_keep_the_references_pair(tmp_path: Path) -> None:
    (summary,) = _summaries(tmp_path, _two_pairs())

    assert "(ref=ann)" in summary
    assert "cat, dan: compared with each other but not with ann, bob (" in summary
    assert "ann, bob: timing not checked" not in summary
    assert "no clear reading" not in summary
    assert "changed the timing" not in summary


def _dan_later(project: EpisodeProject) -> None:
    lanes = [t.id for t in project.tracks]
    project.clips = [
        Clip(
            id=f"clip_{t}",
            track_id=t,
            source_start=0.0,
            source_end=project.track_by_id(t).media.duration_sec,
            timeline_start=0.3 if t == "dan" else 0.0,
        )
        for t in lanes
    ]


def test_a_pair_already_apart_is_told_to_get_in_time_before_moving_together(
    tmp_path: Path,
) -> None:
    (summary,) = _summaries(tmp_path, _two_pairs(), prepare=_dan_later)

    assert "changed the timing" not in summary
    assert (
        "(listen where those voices answer each other: get cat, dan in time with each other "
        "if they are not, then move their clips together)" in summary
    )


def test_a_lane_that_cannot_move_earlier_says_to_move_the_others_later(tmp_path: Path) -> None:
    for summary in _summaries(tmp_path, _two_pairs(), runs=2):
        assert summary.endswith(
            "cat, dan: a clip at 0:00 cannot move earlier (to make one earlier, move every "
            "other lane's clips later instead)"
        )


def test_lanes_clear_of_the_start_get_no_advice_about_it(tmp_path: Path) -> None:
    def later(project: EpisodeProject) -> None:
        _dan_later(project)
        for clip in project.clips:
            clip.timeline_start += 1.0

    (summary,) = _summaries(tmp_path, _two_pairs(), prepare=later)

    assert "move their clips together" in summary
    assert "0:00" not in summary


def _words_session() -> tuple[dict[str, np.ndarray], tuple[Transcript, ...]]:
    late = 0.9
    dry = {name: _long(voice) for name, voice in bh.voices(SEED).items()}
    rng = np.random.default_rng(SEED + 1)
    audio = {
        mic: dry[mic] + 0.12 * dry[other] + 0.003 * rng.standard_normal(dry[mic].size)
        for mic, other in (("caleb", "audra"), ("audra", "caleb"))
    }
    dry["lana"] = audio["lana"] = dry["lana"][round(late * bh.RATE) :]
    return audio, tuple(_words(dry[name], name) for name in bh.SPEAKERS)


def test_a_lane_words_and_pauses_move_unchecked_is_named_in_one_sentence(tmp_path: Path) -> None:
    audio, transcripts = _words_session()

    for summary in _summaries(tmp_path, audio, runs=2, transcripts=transcripts):
        assert (
            "lana: placed +0.62s by words and pauses alone and not checked against the other "
            "mics (" in summary
        )
        assert "lana: timing not checked" not in summary


def _split_lana(project: EpisodeProject) -> None:
    lana = project.track_by_id("lana")
    assert lana is not None
    assert lana.media is not None
    seconds = lana.media.duration_sec
    assert seconds is not None
    turns = (
        SpeakerTurn(0.0, seconds - 5.0, (0,), 0.9),
        SpeakerTurn(seconds - 5.0, seconds, (1,), 0.9),
    )
    split_track_by_speaker(
        project,
        "lana",
        SpeakerAttribution(2, seconds, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(lana.media),
        names=["Lana", "Mia"],
    )


def _split_lana_apart(project: EpisodeProject) -> None:
    _split_lana(project)
    lana, mia = (
        next(c for c in project.clips if c.track_id == lane) for lane in ("lana", "lana_mia")
    )
    seconds = mia.source_end
    lana.source_end = seconds - 20.0
    mia.source_start = mia.timeline_start = seconds - 5.0


def test_split_lanes_put_back_are_not_reported_as_placed(tmp_path: Path) -> None:
    audio, transcripts = _words_session()

    (summary,) = _summaries(tmp_path, audio, transcripts=transcripts, prepare=_split_lana_apart)

    assert "skipped lana (the lanes of a speaker split would come apart" in summary
    assert "placed +" not in summary
    assert "lana, lana_mia: timing not checked, no clear reading" in summary


def test_a_lane_that_follows_a_split_gets_no_note_of_its_own(tmp_path: Path) -> None:
    audio, transcripts = _words_session()

    (summary,) = _summaries(tmp_path, audio, transcripts=transcripts, prepare=_split_lana)

    assert "lana: placed +0.62s by words and pauses alone and not checked" in summary
    assert "lana_mia: placed" not in summary
    assert "lana_mia: timing not checked" not in summary


def _four_talkers(seed: int, total: float = 200.0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    names = ("audra", "caleb", "dana", "lana")
    out = {name: np.zeros(round(total * bh.RATE)) for name in names}
    at = 1.0
    while at < total - 6.0:
        name = names[int(rng.integers(len(names)))]
        end = at + rng.uniform(2.0, 5.0)
        while at < end:
            size = round(rng.uniform(0.08, 0.25) * bh.RATE)
            first = round(at * bh.RATE)
            syllable = rng.standard_normal(size) * np.hanning(size) * rng.uniform(0.1, 0.3)
            out[name][first : first + size] += syllable
            at += size / bh.RATE + rng.uniform(0.03, 0.2)
        at += rng.uniform(0.2, 0.8)
    return out


def test_a_pair_the_run_moves_apart_is_not_told_only_to_move_together(tmp_path: Path) -> None:
    dry = _four_talkers(7)
    rng = np.random.default_rng(8)
    audio, own = {}, {}
    for pair, late in ((("audra", "caleb"), 0.0), (("dana", "lana"), 1.5)):
        for mic, other in (pair, pair[::-1]):
            heard = dry[mic] + 0.1 * dry[other] + 1e-4 * rng.standard_normal(dry[mic].size)
            cut = round(late * bh.RATE)
            audio[mic], own[mic] = heard[cut:], dry[mic][cut:]
    audio["lana"] = np.pad(audio["lana"], (0, round(1.5 * bh.RATE)))
    transcripts = tuple(_words(own[name], name) for name in audio)

    (summary,) = _summaries(tmp_path, audio, transcripts=transcripts)

    assert "lana:+0.84s/gaps" in summary
    assert "held unconfirmed dana" in summary
    assert "this run changed the timing between dana and lana by 840 ms" in summary
    assert "undo the move if they were in time before" in summary
