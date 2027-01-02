"""Reading each lane's clock stops on request and stays in memory on a long episode (#5589)."""

from __future__ import annotations

import itertools
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_lane_clock
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines import bleed_lag_session, bleed_latency
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.util import parallel

SEED = 21

WORKER = dedent(
    """
    import json
    import resource
    import sys

    import numpy as np

    from podcast_mcp.engines.bleed_lag_path import Blocks, Evidence, solve_path
    from podcast_mcp.engines.bleed_latency import HOP_SEC, LatencySettings

    def peak_mib():
        unit = 2**20 if sys.platform == "darwin" else 2**10
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit

    # Two hours: a phrase of 3 s every 4 s, searched as wide as a lane that long is.
    size, lags = round(7200 / HOP_SEC), 833
    firsts = np.arange(0, size - 800, 800)
    blocks = Blocks.of(firsts, firsts + 599, size)
    fit = np.zeros((blocks.count, lags))
    fit[:, 400:403] = -4.0
    evidence = Evidence(fit, np.full(fit.shape, 20.0), 0)
    before = peak_mib()
    path = solve_path(evidence, blocks, LatencySettings())
    print(json.dumps({"steps": path.steps, "growth_mib": peak_mib() - before}))
    """
)


def test_two_hours_of_one_lane_solve_in_budget() -> None:
    done = subprocess.run(
        [sys.executable, "-c", WORKER], check=True, capture_output=True, text=True
    )
    report = json.loads(done.stdout)
    assert report["steps"] == 0
    # Every rate's whole path at once took about 1.3 GiB here.
    assert report["growth_mib"] < 256, report


READER = dedent(
    """
    import json
    import resource
    import sys
    import wave
    from pathlib import Path

    import numpy as np

    from podcast_mcp.edits.align_lane_clock import _recording
    from podcast_mcp.models import Clip

    def peak_mib():
        unit = 2**20 if sys.platform == "darwin" else 2**10
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit

    # An hour: 3 s of noise every 4 s, read once to warm up on its first minute.
    rate = 8000
    phrase = np.random.default_rng(1).normal(0, 3000, 4 * rate).astype("<i2")
    phrase[3 * rate :] = 0
    paths = []
    for name, minutes in (("minute", 1), ("hour", 60)):
        paths.append(Path(sys.argv[1]) / f"{name}.wav")
        with wave.open(str(paths[-1]), "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            for _ in range(minutes * 15):
                out.writeframes(phrase.tobytes())
    clip = Clip(id="c", track_id="t", source_start=0.0, source_end=3600.0, timeline_start=0.0)
    _recording(paths[0], [clip])
    before = peak_mib()
    recording, _gain = _recording(paths[1], [clip])
    print(json.dumps({"blocks": recording.blocks.count, "growth_mib": peak_mib() - before}))
    """
)


def test_an_hour_of_one_lane_is_read_in_budget(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", READER, str(tmp_path)], check=True, capture_output=True, text=True
    )
    report = json.loads(done.stdout)
    assert report["blocks"] >= 900
    # The samples are 110 MiB. Levelling the hour as one chunk took GiBs.
    assert report["growth_mib"] < 768, report


def test_reading_the_clocks_stops_when_the_run_is_cancelled(tmp_path: Path) -> None:
    calls = 0

    def cancelled_in_the_solver() -> bool:
        nonlocal calls
        calls += 1
        # One look per track while the files are read, then one before each solve.
        return calls > len(bh.SPEAKERS) + 1

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}))
        with pytest.raises(RuntimeError, match="cancelled"):
            align_lane_clock.session_clock(
                ws.project, bleed_latency.DEFAULT_SETTINGS, None, cancelled_in_the_solver
            )
    assert calls == len(bh.SPEAKERS) + 2


def test_a_fault_in_the_solver_is_not_read_as_no_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError("solver fault")

    monkeypatch.setattr(bleed_lag_session, "solve_session", broken)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}))
        with pytest.raises(ValueError, match="solver fault"):
            run_conversation_align(ws.project, defaults=load_defaults())


def _noise(sec: float, at: float = 0.0, talk: float | None = None) -> np.ndarray:
    """``sec`` of a silent file with ``talk`` seconds of noise from ``at`` (all of it by default)."""
    out = np.zeros(round(sec * bh.RATE))
    first = round(at * bh.RATE)
    size = out.size - first if talk is None else round(talk * bh.RATE)
    out[first : first + size] = 0.2 * np.random.default_rng(SEED).standard_normal(size)
    return out


NO_TALK = {
    "silent": np.zeros(10 * bh.RATE),
    "shorter than a frame": _noise(0.01),
    "no samples": np.zeros(0),
}


@pytest.mark.parametrize("lane", NO_TALK)
@pytest.mark.parametrize("others", [(), ("talks",), ("talks", "answers")])
def test_a_lane_with_no_talk_to_read_is_left_off_the_clocks(
    tmp_path: Path, lane: str, others: tuple[str, ...]
) -> None:
    spoken = {"talks": _noise(10, 1, 2), "answers": _noise(10, 5, 2)}
    audio = {"quiet": NO_TALK[lane]} | {name: spoken[name] for name in others}
    sizes = {name: max(samples.size / bh.RATE, 1.0) for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        clock = align_lane_clock.session_clock(project, bleed_latency.DEFAULT_SETTINGS, None)
        run_conversation_align(project, defaults=load_defaults())
    assert clock is None or "quiet" not in (clock.reference, *clock.lanes)


@pytest.mark.parametrize("sec", [0.03, 0.045, 0.5])
def test_lanes_of_a_few_frames_are_aligned_without_a_fault(tmp_path: Path, sec: float) -> None:
    audio = {"quiet": _noise(sec), "talks": _noise(10, 1, 2), "answers": _noise(sec)}
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        run_conversation_align(project, defaults=load_defaults())


def test_a_full_band_read_that_hears_no_talk_keeps_the_lanes_silences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []

    class Deaf:
        def stream_mono_f32(self, path: Path, *, sample_rate: int) -> Iterator[np.ndarray]:
            asked.append(path)
            yield np.zeros(sample_rate, dtype=np.float32)

    monkeypatch.setattr(align_lane_clock, "FFmpegEngine", Deaf)
    audio = bh.call(
        latency={"caleb": 0.0, "audra": 0.1, "lana": 0.145},
        steps={"audra": 0.2},
        gated=("audra",),
        repeats=1,
    )
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        clock = align_lane_clock.session_clock(project, bleed_latency.DEFAULT_SETTINGS, None)
    assert asked
    assert clock is not None and clock.lanes["audra"].path.steps


def _stepping_workspace(tmp_path: Path):
    audio = bh.call(
        latency={"caleb": 0.0, "audra": 0.1, "lana": 0.145},
        steps={"audra": 0.2},
        gated=("audra",),
        repeats=1,
    )
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    return bh.workspace(tmp_path, audio, duration_sec=sizes)


def _read(clock: bleed_lag_session.SessionClock) -> object:
    return clock.reference, {
        track: (
            lane.path.levels.tolist(),
            lane.path.rate,
            lane.blocks.bounds.tolist(),
            lane.unsure_sec,
            lane.uncut_sec,
        )
        for track, lane in clock.lanes.items()
    }


def test_the_clocks_read_the_same_on_one_core_as_on_several(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded_on: list[int] = []
    decode = align_lane_clock.FFmpegEngine.stream_mono_f32

    def noted(self, path: Path, **kwargs):
        decoded_on.append(threading.get_ident())
        return decode(self, path, **kwargs)

    monkeypatch.setattr(align_lane_clock.FFmpegEngine, "stream_mono_f32", noted)
    read = []
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = _stepping_workspace(tmp_path)
        for cores in (1, 4):
            monkeypatch.setattr(parallel, "cpu_budget", lambda cores=cores: cores)
            decoded_on.clear()
            clock = align_lane_clock.session_clock(ws.project, bleed_latency.DEFAULT_SETTINGS, None)
            assert clock is not None
            elsewhere = set(decoded_on) - {threading.get_ident()}
            assert decoded_on
            assert bool(elsewhere) == (cores > 1)
            read.append(_read(clock))
    assert read[0] == read[1]


def test_cancelling_during_the_early_decode_ends_its_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoding, closed = threading.Event(), threading.Event()

    class Endless:
        def stream_mono_f32(self, path: Path, *, sample_rate: int) -> Iterator[np.ndarray]:
            try:
                while True:
                    decoding.set()
                    yield np.zeros(64, dtype=np.float32)
            finally:
                closed.set()

    monkeypatch.setattr(align_lane_clock, "FFmpegEngine", Endless)
    monkeypatch.setattr(parallel, "cpu_budget", lambda: 4)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = _stepping_workspace(tmp_path)
        with pytest.raises(RuntimeError, match="cancelled"):
            align_lane_clock.session_clock(
                ws.project, bleed_latency.DEFAULT_SETTINGS, None, decoding.is_set
            )
    assert closed.is_set()


@pytest.mark.parametrize("cut", [False, True])
def test_two_other_lanes_are_compared_only_when_one_lacks_the_usual_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    audio = bh.call(latency={"caleb": 0.0, "audra": 0.1, "lana": 0.145}, repeats=1)
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    compared: list[tuple[float, float]] = []
    link = bleed_lag_session.link

    def noted(lane, other, *args, **kwargs):
        compared.append((lane.reference_db, other.reference_db))
        if cut and len(compared) == 1:
            return None
        return link(lane, other, *args, **kwargs)

    monkeypatch.setattr(bleed_lag_session, "link", noted)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=sizes)
        clock = align_lane_clock.session_clock(ws.project, bleed_latency.DEFAULT_SETTINGS, None)

    assert clock is not None and clock.steady
    assert len(clock.lanes) == 2
    assert len(compared) == (4 if cut else 2)


@pytest.mark.parametrize(
    ("third", "skipped"),
    [({"ppm": {"lana": -150.0}}, True), ({"steps": {"lana": 0.2}, "gated": ("lana",)}, False)],
    ids=["drifting", "stepping"],
)
def test_skipping_a_lane_pair_reads_the_same_as_comparing_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    third: dict[str, Any],
    skipped: bool,
) -> None:
    class NeverSkipped(str):
        def __ne__(self, other: object) -> bool:
            return False

    audio = bh.call(
        latency={"caleb": 0.0, "audra": 0.1, "lana": 0.145},
        repeats=1,
        tail_sec={"caleb": 5.0},
        **third,
    )
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    link = bleed_lag_session.link
    compared: list[object] = []

    def noted(*args, **kwargs):
        compared.append(args[0])
        return link(*args, **kwargs)

    monkeypatch.setattr(bleed_lag_session, "link", noted)
    every_pair = SimpleNamespace(
        combinations=lambda tracks, size: (
            (NeverSkipped(first), second) for first, second in itertools.combinations(tracks, size)
        ),
        pairwise=itertools.pairwise,
    )
    read, links = [], []
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=sizes)
        for tools in (itertools, every_pair):
            monkeypatch.setattr(bleed_lag_session, "itertools", tools)
            compared.clear()
            clock = align_lane_clock.session_clock(ws.project, bleed_latency.DEFAULT_SETTINGS, None)
            assert clock is not None and not clock.steady
            assert clock.reference == "caleb"
            mutual = {track: lane.mutual for track, lane in clock.lanes.items()}
            read.append((_read(clock), mutual, clock.stepping, clock.set_aside))
            links.append(len(compared))

    assert read[0] == read[1]
    assert (links[0] < links[1]) == skipped


def test_setting_aside_the_usual_reference_decodes_only_it_at_full_band(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded_paths: list[Path] = []
    decode = align_lane_clock.FFmpegEngine.stream_mono_f32

    def noted(self, path: Path, **kwargs):
        decoded_paths.append(path)
        return decode(self, path, **kwargs)

    monkeypatch.setattr(align_lane_clock.FFmpegEngine, "stream_mono_f32", noted)
    audio = bh.call(
        latency={"caleb": 0.0, "audra": 0.1, "lana": 0.145},
        steps={"caleb": 0.2},
        gated=("caleb",),
        tail_sec={"caleb": 5.0},
        repeats=1,
    )
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    read = []
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, audio, duration_sec=sizes)
        for cores in (1, 4):
            monkeypatch.setattr(parallel, "cpu_budget", lambda cores=cores: cores)
            decoded_paths.clear()
            clock = align_lane_clock.session_clock(ws.project, bleed_latency.DEFAULT_SETTINGS, None)
            assert clock is not None and not clock.steady
            assert clock.set_aside == "caleb"
            assert clock.reference != "caleb"
            assert [path.stem for path in decoded_paths] == ["caleb"]
            read.append(_read(clock))
    assert read[0] == read[1]


@pytest.mark.parametrize(
    ("stepping", "pinned", "expected_early", "expected_full"),
    [
        ("u", False, ["u"], ["u"]),
        ("a", False, ["a"], ["a"]),
        ("b", False, ["b"], ["b"]),
        ("u", True, ["a", "b", "c"], ["a", "b", "c"]),
    ],
    ids=[
        "set-aside-usual",
        "steady-usual-with-first-guest-stepping",
        "steady-usual-with-later-guest-stepping",
        "pinned-usual",
    ],
)
def test_solve_session_schedules_early_decode_only_where_needed(
    monkeypatch: pytest.MonkeyPatch,
    stepping: str,
    pinned: bool,
    expected_early: list[str],
    expected_full: list[str],
) -> None:
    from podcast_mcp.engines.bleed_lag_path import Blocks, Evidence, LagPath

    size = 800
    blocks = Blocks.of(np.array([2, 450]), np.array([200, 700]), size)
    blocks_count = blocks.count
    assert blocks_count == 2
    level = np.full(size, -20.0, dtype=np.float32)
    wave = np.zeros(size * 2, dtype=np.float32)
    shift = np.zeros(size, dtype=np.float32)
    names = ("u", "a", "b", "c")
    recordings = {
        name: bleed_lag_session.Recording(level, blocks, float(idx), wave, shift)
        for idx, name in enumerate(names)
    }
    by_ref = {float(idx): name for idx, name in enumerate(names)}
    steady_path = LagPath(
        levels=np.zeros(blocks_count, dtype=int),
        rate=0.0,
        origin_sec=0.0,
        gain=5.0,
        correlation=0.9,
        step_cost=0.5,
        weight=np.ones(blocks_count, dtype=float),
        unsure=np.zeros(blocks_count, dtype=bool),
        uncut=np.zeros(blocks_count, dtype=bool),
    )
    stepped_path = LagPath(
        levels=np.array([0, 4], dtype=int),
        rate=0.0,
        origin_sec=0.0,
        gain=5.0,
        correlation=0.9,
        step_cost=0.5,
        weight=np.ones(blocks_count, dtype=float),
        unsure=np.zeros(blocks_count, dtype=bool),
        uncut=np.zeros(blocks_count, dtype=bool),
    )
    fit = np.zeros((blocks_count, 11), dtype=float)
    fit[:, 5] = -5.0
    evidence = Evidence(fit, np.ones_like(fit), 0)
    events: list[tuple[str, object]] = []

    def fake_link(lane, other, thirds, settings, check):
        del thirds, settings, check
        pair = (by_ref[lane.reference_db], by_ref[other.reference_db])
        events.append(("link", pair))
        path = stepped_path if stepping in pair else steady_path
        return bleed_lag_session.Link(evidence, path, 0, mutual=True)

    monkeypatch.setattr(bleed_lag_session, "link", fake_link)
    clock = bleed_lag_session.solve_session(
        recordings,
        names,
        bleed_latency.DEFAULT_SETTINGS,
        pinned=pinned,
        full_band=lambda track: events.append(("full", track)) or blocks,
        expect=lambda track: events.append(("expect", track)),
    )

    early = [item for kind, item in events if kind == "expect"]
    full = [item for kind, item in events if kind == "full"]
    assert early == expected_early
    assert full == expected_full
    if stepping == "u" and not pinned:
        assert clock.set_aside == "u"
        assert events.index(("expect", "u")) < events.index(("link", ("c", "a")))
