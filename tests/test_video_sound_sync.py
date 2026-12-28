"""Finding a camera's place in the recording it follows, from both sounds (#6033)."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from podcast_mcp.engines import video_sound_sync
from podcast_mcp.engines.video_sound_sync import sync_from_sound
from podcast_mcp.engines.video_sync import (
    CameraSyncMeasurement,
    FloatArray,
    map_media_to_lead_sec,
)

RATE = 16_000


@dataclass(frozen=True)
class ArraySound:
    pcm: FloatArray

    @property
    def duration_sec(self) -> float:
        return self.pcm.size / RATE

    def read(self, start_sec: float, duration_sec: float, sample_rate: int) -> FloatArray:
        every = RATE // sample_rate
        frames = round(duration_sec * sample_rate)
        first = round(start_sec * sample_rate) * every
        out = np.zeros(frames * every)
        low, high = max(0, first), min(self.pcm.size, first + out.size)
        if high > low:
            out[low - first : high - first] = self.pcm[low:high]
        return out.reshape(frames, every).mean(axis=1)


def speech(seconds: float, seed: int) -> FloatArray:
    """Noise in the band of a voice, in syllables of uneven loudness."""
    rng = np.random.default_rng(seed)
    size = round(seconds * RATE)
    spectrum = np.fft.rfft(rng.standard_normal(size))
    hz = np.fft.rfftfreq(size, 1.0 / RATE)
    spectrum[(hz < 120.0) | (hz > 3500.0)] = 0.0
    changes = np.cumsum(rng.uniform(0.05, 0.4, round(seconds * 10)))
    loud = np.interp(np.arange(size) / RATE, changes, rng.uniform(0.0, 1.0, changes.size))
    return np.fft.irfft(spectrum, size) * loud


def heard(pcm: FloatArray, seed: int = 5) -> FloatArray:
    """The same voice from across the room, quieter, with a room's echo and its own noise."""
    rng = np.random.default_rng(seed)
    echo = pcm.copy()
    for delay, share in ((0.011, 0.5), (0.023, 0.4), (0.047, 0.3)):
        n = round(delay * RATE)
        echo[n:] += share * pcm[:-n]
    return 0.1 * echo + rng.standard_normal(pcm.size) * 0.03 * float(np.std(echo))


def sync(lead: FloatArray, camera: FloatArray, **kw: Any) -> CameraSyncMeasurement:
    return sync_from_sound(
        ArraySound(lead), ArraySound(camera), media_id="cam", lead_source_id="lead", **kw
    )


LEAD = speech(300.0, seed=1)


def lead_part(start: float, end: float) -> FloatArray:
    return LEAD[round(start * RATE) : round(end * RATE)]


@pytest.mark.parametrize(
    ("camera", "offset"),
    [
        pytest.param(lambda: heard(lead_part(70.3, 200.0)), 70.3, id="started later"),
        pytest.param(
            lambda: np.concatenate([speech(45.0, 8) * 0.1, heard(lead_part(0.0, 90.0))]),
            -45.0,
            id="started earlier",
        ),
        pytest.param(lambda: -heard(lead_part(120.0, 128.0)), 120.0, id="short, upside down"),
    ],
)
def test_the_camera_is_found_in_the_recording(camera, offset: float) -> None:
    found = sync(LEAD, camera(), lip_offset_ms=12.0)
    assert found.status == "synced" and found.method == "audio"
    assert found.offset_sec == pytest.approx(offset, abs=0.001)
    assert abs(found.drift_ppm) < 5.0 or found.drift_ppm == 0.0
    assert found.steps == () and found.lip_offset_ms == 12.0


def test_a_clock_that_runs_fast_is_measured() -> None:
    ppm = 90.0
    at = np.arange(round(200.0 * RATE)) * (1.0 + ppm * 1e-6) + 20.0 * RATE
    found = sync(LEAD, heard(np.interp(at, np.arange(LEAD.size), LEAD)))
    assert found.status == "synced"
    assert found.offset_sec == pytest.approx(20.0, abs=0.002)
    assert found.drift_ppm == pytest.approx(ppm, abs=10.0)


@pytest.mark.parametrize("lost", [0.05, 0.2, 0.3, 0.5, 5.0, 60.0])
def test_a_camera_that_was_paused_gets_a_step(lost: float) -> None:
    camera = heard(np.concatenate([lead_part(10.0, 110.0), lead_part(110.0 + lost, 230.0)]))
    found = sync(LEAD, camera)
    assert found.status == "synced"
    assert found.offset_sec == pytest.approx(10.0, abs=0.002)
    (step,) = found.steps
    assert step.delta_sec == pytest.approx(lost, abs=0.002)
    assert step.at_sec == pytest.approx(100.0, abs=2.5)


def test_a_camera_that_holds_more_than_the_recording_gets_a_step_back() -> None:
    lead = speech(720.0, seed=4)
    parts = [lead[10 * RATE : 220 * RATE], speech(1.0, seed=8), lead[220 * RATE : 500 * RATE]]
    found = sync(lead, heard(np.concatenate(parts)))
    assert found.status == "synced"
    (step,) = found.steps
    assert step.delta_sec == pytest.approx(-1.0, abs=0.002)
    assert step.at_sec == pytest.approx(210.0, abs=2.5)


@pytest.mark.parametrize(
    "pauses",
    [
        pytest.param([(50.0, 1.0), (129.0, 30.0)], id="long parts"),
        pytest.param([(300.0, 2.0), (330.0, 60.0)], id="a short part between"),
        pytest.param([(20.0, 3.0), (560.0, 1.0)], id="near both ends"),
        pytest.param([(at, 0.5) for at in (100.0, 200.0, 300.0, 400.0)], id="often"),
        pytest.param([(300.0, 0.12), (325.0, 0.12)], id="two small ones close together"),
        pytest.param([(300.0, 3.0), (303.0, 3.0)], id="a part of 3 s"),
        pytest.param([(410.0, 0.5), (415.0, 0.5)], id="a part of 5 s, small pauses"),
        pytest.param([(390.0, 3.0), (398.0, 3.0)], id="a part of 8 s"),
        pytest.param([(200.0, 0.12), (204.0, 8.0)], id="a part of 4 s, uneven pauses"),
        pytest.param([(150.0, 1.0), (154.0, 2.0), (158.5, 0.5)], id="two short parts in a row"),
    ],
)
def test_a_camera_that_was_paused_more_than_once(pauses: list[tuple[float, float]]) -> None:
    lead = speech(720.0, seed=4)
    parts, begin, at = [], 10.0, 0.0
    for pause_at, lost in [*pauses, (600.0, 0.0)]:
        end = begin + pause_at - at
        parts.append(lead[round(begin * RATE) : round(end * RATE)])
        begin, at = end + lost, pause_at
    found = sync(lead, heard(np.concatenate(parts)))
    assert found.status == "synced" and found.offset_sec == pytest.approx(10.0, abs=0.002)
    assert [step.delta_sec for step in found.steps] == pytest.approx(
        [lost for _at, lost in pauses], abs=0.002
    )
    assert [step.at_sec for step in found.steps] == pytest.approx(
        [at for at, _lost in pauses], abs=2.5
    )


def test_a_camera_with_more_pauses_than_are_looked_for_is_not_called_synced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(video_sound_sync, "_MAX_JUMP_SEARCHES", 0)
    camera = heard(np.concatenate([lead_part(10.0, 110.0), lead_part(150.0, 280.0)]))
    assert sync(LEAD, camera).status == "unsynced"


def test_a_track_that_is_silent_for_long_still_syncs() -> None:
    """The camera hears everyone, the track only its own speaker."""
    guest = speech(300.0, seed=9)
    host = LEAD.copy()
    host[round(60 * RATE) : round(210 * RATE)] *= 0.01
    found = sync(host, heard((host + guest)[20 * RATE : 280 * RATE]))
    assert found.status == "synced" and found.steps == ()
    assert found.offset_sec == pytest.approx(20.0, abs=0.002)


def test_silence_on_both_sides_says_nothing_of_one_microphone() -> None:
    lead = np.zeros(LEAD.size)
    spoken = slice(round(150 * RATE), round(170 * RATE))
    lead[spoken] = LEAD[spoken]
    camera = lead[10 * RATE : 290 * RATE]
    ids = {"media_id": "cam", "lead_source_id": "lead"}
    found = sync_from_sound(ArraySound(lead), ArraySound(camera), same_microphone=True, **ids)
    assert found.status == "synced"
    assert found.offset_sec == pytest.approx(10.0, abs=0.002)
    assert sync(lead, camera).status == "unsynced"

    # Another voice on one side alone still speaks against it.
    camera = camera + np.where(camera == 0.0, speech(280.0, seed=78), 0.0)
    found = sync_from_sound(ArraySound(lead), ArraySound(camera), same_microphone=True, **ids)
    assert found.status == "unsynced"


def test_a_camera_paused_where_the_track_is_silent_is_not_called_synced() -> None:
    guest = speech(300.0, seed=9)
    host = LEAD.copy()
    quiet = slice(round(100 * RATE), round(160 * RATE))
    host[quiet] *= 0.01
    both = host.copy()
    both[quiet] += guest[quiet]
    parts = [(10.0, 128.0), (131.0, 134.0), (137.0, 280.0)]
    camera = heard(np.concatenate([both[round(a * RATE) : round(b * RATE)] for a, b in parts]))
    assert sync(host, camera).status == "unsynced"


@pytest.mark.parametrize(
    "camera",
    [
        pytest.param(lambda: speech(120.0, seed=77), id="another conversation"),
        pytest.param(
            lambda: np.concatenate([heard(lead_part(0.0, 25.0)), 0.1 * speech(200.0, seed=78)]),
            id="another conversation after the same music",
        ),
        pytest.param(lambda: np.zeros(60 * RATE), id="silence"),
        pytest.param(
            lambda: np.random.default_rng(5).integers(-1, 2, 60 * RATE) / 32768,
            id="the rounding noise of 16 bits",
        ),
        pytest.param(lambda: np.sin(np.arange(60 * RATE) * 0.1), id="a tone"),
        pytest.param(lambda: heard(lead_part(5.0, 6.0)), id="one second"),
    ],
)
def test_a_camera_that_did_not_hear_the_recording_is_not_synced(camera) -> None:
    found = sync(LEAD, camera())
    assert found.status == "unsynced" and not found.director_eligible


def test_progress_goes_up_and_can_stop_the_search() -> None:
    shares: list[float] = []
    sound = ArraySound(heard(lead_part(70.0, 200.0)))
    ids = {"media_id": "cam", "lead_source_id": "lead"}
    sync_from_sound(ArraySound(LEAD), sound, on_progress=shares.append, **ids)
    assert shares == sorted(shares) and shares[-1] == 1.0 and len(shares) > 5

    def stop(_share: float) -> None:
        raise InterruptedError

    with pytest.raises(InterruptedError):
        sync_from_sound(ArraySound(LEAD), sound, on_progress=stop, **ids)


def with_holes(pcm: FloatArray, holes: list[tuple[float, float]]) -> FloatArray:
    """*pcm* without some milliseconds from a second on, or with silence put in for less than 0."""
    parts, last = [], 0
    for at_sec, lost_ms in holes:
        at, count = round(at_sec * RATE), round(abs(lost_ms) * RATE / 1000)
        parts += [pcm[last:at], np.zeros(0 if lost_ms > 0 else count)]
        last = at + (count if lost_ms > 0 else 0)
    return np.concatenate([*parts, pcm[last:]])


def off_ms(found: CameraSyncMeasurement, at_sec: float, offset_sec: float) -> float:
    return (map_media_to_lead_sec(at_sec, found) - at_sec - offset_sec) * 1000


@pytest.mark.parametrize("lost_ms", [12.0, 20.0, 40.0, -15.0, -30.0])
@pytest.mark.parametrize("at_sec", [4.0, 6.5, 9.0])
def test_a_few_lost_milliseconds_of_one_microphone_are_a_jump_and_no_drift(
    at_sec: float, lost_ms: float
) -> None:
    camera = with_holes(lead_part(5.0, 18.0), [(at_sec, lost_ms)])
    found = sync(lead_part(3.5, 19.5), camera, same_microphone=True)
    assert found.status == "synced" and abs(found.drift_ppm) < 20.0
    assert off_ms(found, at_sec - 1.5, 1.5) == pytest.approx(0.0, abs=0.5)
    assert off_ms(found, at_sec + 1.5, 1.5) == pytest.approx(lost_ms, abs=0.5)


def test_many_losses_of_one_microphone_in_a_long_file() -> None:
    holes = [(20.0 + 9.0 * n, 6.0 + 4.0 * (n % 4)) for n in range(25)]
    camera = with_holes(lead_part(10.0, 290.0), holes)
    found = sync(lead_part(8.5, 292.0), camera, same_microphone=True)
    assert found.status == "synced" and abs(found.drift_ppm) < 1.0
    lost = sum(ms for _at, ms in holes)
    assert off_ms(found, 15.0, 1.5) == pytest.approx(0.0, abs=0.5)
    assert off_ms(found, 270.0, 1.5) == pytest.approx(lost, abs=10.0)


def test_sound_that_comes_and_goes_by_a_few_milliseconds_cuts_no_picture() -> None:
    camera = with_holes(lead_part(10.0, 130.0), [(4.0 + 3 * n, 6.0 * (-1) ** n) for n in range(38)])
    found = sync(lead_part(8.5, 131.5), camera, same_microphone=True)
    assert found.status == "synced" and found.steps == ()
    assert off_ms(found, 60.0, 1.5) == pytest.approx(0.0, abs=10.0)


@pytest.mark.parametrize(
    ("ppm", "same_microphone"),
    [(20.0, False), (100.0, False), (-500.0, False), (20.0, True), (-200.0, True)],
)
def test_a_real_drift_stays_one(ppm: float, same_microphone: bool) -> None:
    at = np.arange(round(60.0 * RATE)) * (1.0 + ppm * 1e-6) + 1.5 * RATE
    camera = np.interp(at, np.arange(LEAD.size), LEAD)
    found = sync(
        lead_part(0.0, 64.0),
        camera if same_microphone else heard(camera),
        same_microphone=same_microphone,
    )
    assert found.status == "synced" and found.steps == ()
    assert found.drift_ppm == pytest.approx(ppm, abs=25.0)


@pytest.mark.parametrize(
    ("seconds", "at_sec", "lost_ms"), [(13.0, 6.0, 20.0), (30.0, 15.0, 20.0), (60.0, 30.0, 30.0)]
)
def test_a_small_jump_in_a_short_camera_file_is_no_drift(
    seconds: float, at_sec: float, lost_ms: float
) -> None:
    camera = with_holes(lead_part(40.0, 40.0 + seconds), [(at_sec, lost_ms)])
    found = sync(LEAD, heard(camera))
    assert found.status == "synced" and found.drift_ppm == 0.0
    assert off_ms(found, 1.0, 40.0) == pytest.approx(0.0, abs=1.0)
    assert off_ms(found, seconds - 2.0, 40.0) == pytest.approx(lost_ms, abs=1.0)


def test_sound_that_a_busy_computer_stamps_late_for_a_while_is_no_clock() -> None:
    room = room_with_beeps(40.0, 3)
    camera = room[4 * RATE : round(18.2 * RATE)]
    # Its stamps fall behind for nine seconds, catch up at once and fall behind again.
    at = np.arange(camera.size) / RATE
    late = np.interp(at, [0.0, 8.9, 8.95, 14.2], [0.0, 0.012, -0.001, 0.005])
    camera = np.interp(at + late, at, camera)
    found = sync(room[round(3.8 * RATE) : 20 * RATE], camera, same_microphone=True)
    assert found.status == "synced" and found.drift_ppm == 0.0
    for at_sec in np.arange(1.0, 13.5, 0.5):
        lost_ms = float(np.interp(at_sec, at, late)) * 1000
        assert off_ms(found, float(at_sec), 0.2) == pytest.approx(lost_ms, abs=15.0)


@pytest.mark.parametrize("lost_ms", [20.0, 30.0])
def test_a_small_jump_in_a_pause_of_the_talk_still_syncs(lost_ms: float) -> None:
    lead = LEAD.copy()
    lead[np.arange(LEAD.size) / RATE % 7.0 > 3.5] *= 1e-3
    lead += np.random.default_rng(4).standard_normal(LEAD.size) * 1e-4
    camera = with_holes(lead[40 * RATE : 85 * RATE], [(15.0, lost_ms)])
    found = sync(lead, heard(camera))
    assert found.status == "synced"
    assert off_ms(found, 1.0, 40.0) == pytest.approx(0.0, abs=1.0)
    assert off_ms(found, 43.0, 40.0) == pytest.approx(lost_ms, abs=1.0)


@pytest.mark.parametrize("lost_ms", [300.0, 450.0, 800.0])
@pytest.mark.parametrize("at_sec", [4.0, 6.5, 9.0])
def test_more_lost_sound_in_a_short_file_of_one_microphone_is_a_jump_too(
    at_sec: float, lost_ms: float
) -> None:
    camera = with_holes(lead_part(5.0, 18.0), [(at_sec, lost_ms)])
    found = sync(lead_part(3.5, 19.5), camera, same_microphone=True)
    assert found.status == "synced"
    assert off_ms(found, at_sec - 1.5, 1.5) == pytest.approx(0.0, abs=0.5)
    assert off_ms(found, at_sec + 1.5, 1.5) == pytest.approx(lost_ms, abs=0.5)


@pytest.mark.parametrize("near_end", [False, True], ids=["the start", "the end"])
@pytest.mark.parametrize("seconds", [5.0, 13.0, 30.0, 70.0])
def test_a_file_of_one_microphone_that_only_speaks_near(seconds: float, near_end: bool) -> None:
    lead = speech(seconds + 3.0, seed=7) * 1e-3
    said = round((1.5 + (seconds - 1.8 if near_end else 0.0)) * RATE)
    lead[said : said + round(1.8 * RATE)] *= 1e3
    # The two files round the quiet room differently, and nothing else is in it.
    size = round(seconds * RATE)
    rounding = np.random.default_rng(3).standard_normal(size) * float(np.std(lead)) * 0.01
    camera = lead[round(1.5 * RATE) :][:size] + rounding
    found = sync(lead, camera, same_microphone=True)
    assert found.status == "synced"
    assert found.offset_sec == pytest.approx(1.5, abs=0.001)


@pytest.mark.parametrize("seconds", [13.0, 30.0])
@pytest.mark.parametrize("later_sec", [0.05, 0.12])
def test_a_short_camera_is_not_put_at_an_echo_that_is_louder_than_the_voice(
    later_sec: float, seconds: float
) -> None:
    voice = lead_part(40.0, 40.0 + seconds)
    camera = voice.copy()
    count = round(later_sec * RATE)
    camera[count:] += 1.1 * voice[:-count]
    camera += np.random.default_rng(3).standard_normal(voice.size) * 0.02
    assert sync(LEAD, camera).status == "unsynced"


def room_with_beeps(seconds: float, seed: int) -> FloatArray:
    """A hum that comes back every 11 seconds, and seven beeps over and over."""
    hum = (np.random.default_rng(seed).random(11 * RATE) - 0.5) * 0.004
    pcm = np.resize(hum, round(seconds * RATE))
    at_sec, t = 1.0, np.arange(round(0.12 * RATE)) / RATE
    for k in itertools.count():
        first = round(at_sec * RATE)
        if first + t.size > pcm.size:
            return pcm
        low = 500 + 150 * (k % 7)
        pcm[first : first + t.size] += 0.5 * np.sin(
            2 * np.pi * (low * t + (3000 - low) / 0.24 * t**2)
        )
        at_sec += (1.0, 1.31, 0.87, 1.53, 1.17, 0.79)[k % 6]


@pytest.mark.parametrize("clock_off_sec", [-1.1, 0.0, 1.1])
def test_a_sound_that_comes_back_is_found_near_where_the_clock_has_it(
    clock_off_sec: float,
) -> None:
    room, clock_sec = room_with_beeps(40.0, 7), 0.2 + clock_off_sec
    rng = np.random.default_rng(4)
    for start in range(4, 16, 2):
        lead = room[start * RATE : (start + 14) * RATE]
        camera = room[round((start + 0.2) * RATE) : round((start + 13.5) * RATE)]
        # A busy computer loses a little here and there, and stamps the rest late.
        lost = [(at, float(rng.choice([10, 20, -5, -10]))) for at in np.arange(1.0, 12.5, 0.8)]
        found = sync(
            lead,
            with_holes(camera, lost),
            same_microphone=True,
            offsets=(clock_sec - 1.5, clock_sec + 1.5),
        )
        assert found.director_eligible
        assert found.offset_sec == pytest.approx(0.2, abs=0.04)


def test_a_camera_that_ran_long_before_the_recording_is_found_near_its_place() -> None:
    camera = heard(lead_part(0.0, 200.0))
    found = sync(lead_part(90.0, 200.0), camera, same_microphone=True, offsets=(-91.0, -88.0))
    assert found.director_eligible
    assert found.offset_sec == pytest.approx(-90.0, abs=0.005)
