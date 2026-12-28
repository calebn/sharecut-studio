"""A lane with jitter-buffer steps and clock drift together lands on the others (#5589)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_artifact import align_artifact_path
from podcast_mcp.edits.align_plan import AlignResult
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines.bleed_lag_path import running_max
from podcast_mcp.models import EpisodeProject, SpeakerIngestAlignment
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.util.progress import bind_progress
from podcast_mcp.util.progress.reporters import RecordingProgress

LATENCY = {"caleb": 0.0, "audra": 0.1, "lana": 0.145}
SEED = 21


def _places(project, mic: str, spoken: np.ndarray, delay: np.ndarray, ppm: float) -> np.ndarray:
    clip = next(c for c in project.clips if c.track_id == mic)
    heard = (spoken + delay[spoken] + ppm * 1e-6 * spoken) / bh.RATE
    return np.array([clip.source_to_timeline(sec) or np.nan for sec in heard])


@pytest.mark.parametrize("ppm", [0.0, 80.0, -80.0])
def test_stepping_and_drifting_lane_lands_and_stays(tmp_path: Path, ppm: float) -> None:
    step = 0.2
    audio = bh.call(
        latency=LATENCY, ppm={"audra": ppm}, steps={"audra": step}, gated=("audra",), repeats=1
    )
    voice = bh.voices(SEED)["audra"]
    voice = np.concatenate([voice, voice[: voice.size // 2]])
    voiced = np.flatnonzero(voice)
    delay = np.full(voice.size, LATENCY["audra"] * bh.RATE)
    # ``bleed_helpers.call``: later from every other long silence, back at the next.
    for k, last in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * bh.RATE)[::2]):
        delay[voiced[last] + bh.RATE // 2 :] = (LATENCY["audra"] + step * (k % 2 == 0)) * bh.RATE
    spoken = voiced[np.linspace(0, voiced.size - 1, 400).astype(int)]

    with write_grant(WriteGrantKind.DISPATCHER):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        run_conversation_align(project, defaults=load_defaults())
        lane = _places(project, "audra", spoken, delay, ppm)
        still = _places(project, "caleb", spoken, np.zeros(voice.size), 0.0)
        assert np.mean(np.abs(lane - still) > 0.04) < 0.02

        run_conversation_align(project, defaults=load_defaults())
        assert _places(project, "audra", spoken, delay, ppm) == pytest.approx(lane, abs=1e-6)


def _align_pinned(
    tmp_path: Path,
    audio: dict[str, np.ndarray],
    *,
    pinned: str | None,
    host: bool = True,
    realign: bool = False,
) -> tuple[EpisodeProject, AlignResult, dict]:
    """Align with ``pinned``'s offset set by the ingest manifest; also the artifact written."""
    with write_grant(WriteGrantKind.DISPATCHER):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        if host:
            project.tracks[0].label = "Host"
        if pinned:
            pin = SpeakerIngestAlignment(
                session_start_in_file_sec=0.0, content_align_sec=0.0, align_method="manual"
            )
            project.meta.ingest_alignment = {pinned.title(): pin}
        defaults = load_defaults()
        defaults["align"]["realign"] = realign
        result = run_conversation_align(project, defaults=defaults)
    return project, result, json.loads(align_artifact_path(project).read_text())


def _stepping_call() -> dict[str, np.ndarray]:
    return bh.call(latency=LATENCY, steps={"audra": 0.2}, gated=("audra",), repeats=1)


@pytest.mark.parametrize(
    ("audio", "pinned", "shift"),
    [
        (lambda: bh.recorders(latency_sec=0.3, ppm=100.0), "audra", -0.35),
        (_stepping_call, "lana", -0.145),
    ],
    ids=["the-drifting-lane-is-pinned", "another-lane-steps"],
)
def test_a_pinned_late_lane_keeps_its_proposal_under_the_lane_clocks(
    tmp_path: Path, audio, pinned: str, shift: float
) -> None:
    project, result, artifact = _align_pinned(tmp_path, audio(), pinned=pinned)

    plan = next(p for p in result.plans if p.track_id == pinned)
    assert plan.method == "manual"
    assert plan.candidate_offset_sec == pytest.approx(shift, abs=0.01)
    assert plan.proposal == "manifest pin kept; align.realign to apply"
    assert f"{pinned}: bleed lag {plan.candidate_offset_sec:+.2f}s proposed" in result.summary()
    clip = next(c for c in project.clips if c.track_id == pinned)
    assert (clip.source_start, clip.timeline_start, clip.timing) == (0.0, 0.0, None)
    decided = {t["track_id"]: t["decision"] for t in artifact["bleed_latency"]["tracks"]}
    assert decided[pinned] == "apply"


def test_a_pinned_stepping_lane_is_not_reported_as_stepped(tmp_path: Path) -> None:
    project, result, artifact = _align_pinned(
        tmp_path, _stepping_call(), pinned="audra", host=False
    )

    assert "audra: bleed lag steps" not in result.summary()
    assert "audra" not in artifact["bleed_lag_segments"]
    assert next(c for c in project.clips if c.track_id == "audra").timing is None


def test_a_lane_the_clocks_place_carries_no_older_proposal(tmp_path: Path) -> None:
    """``zed`` neither hears nor is heard, so the older solve speaks for every lane first."""
    audio = bh.call(latency=LATENCY, ppm={"audra": -80.0}, steps={"audra": 0.2}, repeats=2)
    audio["zed"] = np.resize(bh.voices(SEED + 1)["lana"], audio["caleb"].size)
    _project, result, _artifact = _align_pinned(tmp_path, audio, pinned=None, host=False)

    plan = next(p for p in result.plans if p.track_id == "audra")
    assert "audra: bleed lag steps" in result.summary()
    assert (plan.proposal, plan.candidate_offset_sec) == (None, None)
    assert "audra: bleed lag -" not in result.summary()


@pytest.mark.parametrize(("realign", "reference"), [(False, "audra"), (True, "lana")])
def test_a_pinned_longest_file_stays_the_reference_until_realign(
    tmp_path: Path, realign: bool, reference: str
) -> None:
    audio = bh.call(
        latency=LATENCY,
        ppm={"audra": 80.0},
        steps={"audra": 0.2},
        tail_sec={"audra": 1.0},
        repeats=2,
    )
    project, result, _artifact = _align_pinned(
        tmp_path, audio, pinned="audra", host=False, realign=realign
    )

    assert result.reference_track_id == reference
    # Second 5 is before the pinned file's first step.
    said = {c.track_id: c.source_to_timeline(5.0 + LATENCY[c.track_id]) for c in project.clips}
    assert said["caleb"] == pytest.approx(said["audra"], abs=0.04)
    assert said["lana"] == pytest.approx(said["audra"], abs=0.04)


def test_a_lane_that_steps_back_after_long_pauses_stays_on_the_next_run(tmp_path: Path) -> None:
    """Its clip steps late in each pause, so half of a pause still plays at the older latency."""
    dry = bh.voices(SEED)
    phrase = sum(dry.values())[bh.RATE : 5 * bh.RATE]
    guest = np.zeros(round(bh.DURATION_SEC) * bh.RATE)
    host = np.zeros(guest.size)
    for turn in range(0, guest.size - 40 * bh.RATE, 40 * bh.RATE):
        for sec in (0, 6, 12, 32):
            guest[turn + sec * bh.RATE :][: phrase.size] = phrase
        host[turn + 18 * bh.RATE :][: phrase.size] = phrase[::-1]
    # Later after each turn's first phrase, back in its 16 s pause.
    late = bh._recorded(guest, guest, latency_sec=0.12, ppm=0.0, step_sec=0.2)
    noise = 1e-4 * np.random.default_rng(SEED).standard_normal(host.size)
    audio = {"caleb": host + 0.1 * guest + noise, "audra": late}
    with write_grant(WriteGrantKind.DISPATCHER):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        project.tracks[0].label = "Host"
        run_conversation_align(project, defaults=load_defaults())
        placed = [clip.model_dump() for clip in project.clips]
        again = run_conversation_align(project, defaults=load_defaults()).summary()
    assert "audra: bleed lag steps" in again
    assert [clip.model_dump() for clip in project.clips] == placed


def test_a_stepping_run_writes_every_lane_latency_decision(tmp_path: Path) -> None:
    _project, result, artifact = _align_pinned(tmp_path, _stepping_call(), pinned=None, host=False)

    assert "audra: bleed lag steps" in result.summary()
    assert "latency steps are not corrected for the others" not in result.summary()
    latency = artifact["bleed_latency"]
    assert latency["reference_track_id"] == result.reference_track_id
    assert {t["track_id"]: (t["decision"], t["reason"]) for t in latency["tracks"]} == {
        "caleb": ("apply", "latency"),
        "audra": ("apply", "latency"),
        "lana": ("keep", "reference"),
    }


def test_the_lane_clocks_keep_the_word_on_a_stepping_reference(tmp_path: Path) -> None:
    audio = bh.call(latency=LATENCY, ppm={"caleb": 80.0}, steps={"caleb": 0.2}, repeats=3)
    _project, result, _artifact = _align_pinned(tmp_path, audio, pinned=None)

    note = "caleb is the reference and its latency steps are not corrected for the others"
    assert f"{note} (listen after pauses)" in result.summary()


@pytest.mark.parametrize(
    ("steps", "cancel_at"),
    [({"audra": 0.2}, "Comparing "), ({}, "Looking for latency steps")],
)
def test_align_names_what_it_is_doing_and_stops_when_cancelled(
    tmp_path: Path, steps: dict[str, float], cancel_at: str
) -> None:
    audio = bh.call(latency=LATENCY, steps=steps, gated=tuple(steps), repeats=1)
    heard = RecordingProgress()

    def reached() -> bool:
        return any((event.message or "").startswith(cancel_at) for event in heard.events)

    with write_grant(WriteGrantKind.DISPATCHER), bind_progress(heard):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        before = [clip.model_dump() for clip in project.clips]
        with pytest.raises(RuntimeError, match="cancelled"):
            run_conversation_align(
                project, defaults=load_defaults() | {"_pipeline_cancel_check": reached}
            )
    assert [clip.model_dump() for clip in project.clips] == before
    assert reached()


@pytest.mark.parametrize("width", [1, 2, 3, 7, 16, 40])
def test_the_path_search_window_maximum_is_every_full_window(width: int) -> None:
    values = np.random.default_rng(SEED).standard_normal((3, 40))
    windows = np.lib.stride_tricks.sliding_window_view(values, width, axis=-1)
    assert np.array_equal(running_max(values, width), windows.max(axis=-1))
