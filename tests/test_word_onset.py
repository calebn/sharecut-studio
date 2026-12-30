from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.word_onset import (
    OnsetKind,
    edge_decays_into_valley,
    is_one_hum,
    next_kept_word,
    next_onset,
    settled_voice_edges,
    settled_voice_end,
    settled_voice_onset,
    voice_end,
    voice_onset,
    voice_separates,
)
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.models import Transcript, TranscriptWord

RATE = 16_000


def _db(level_db: float) -> float:
    return float(10 ** (level_db / 20))


def _voice(n: int, *, f0: float = 150.0, level_db: float = -20.0) -> np.ndarray:
    t = np.arange(n) / RATE
    tone = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 6))
    return tone / np.sqrt(np.mean(tone**2)) * _db(level_db)


def _cache(
    *segments: tuple[float, np.ndarray], room_db: float = -95.0, gain_db: float = 0.0
) -> TrackAudioCache:
    """Room noise at ``room_db`` with each ``(start_sec, samples)`` segment added on top,
    all recorded ``gain_db`` hotter. A second of -20 dBFS speech after the segments is the
    track's own speech level, which the voice floor reads."""
    rng = np.random.default_rng(7)
    samples = rng.standard_normal(4 * RATE) * _db(room_db)
    for start, segment in (*segments, (3.0, _voice(RATE))):
        i = round(start * RATE)
        samples[i : i + segment.size] += segment
    track = TrackRmsCache((samples * _db(gain_db)).astype(np.float32), RATE)
    return TrackAudioCache(track, track)


def _burst(level_db: float) -> np.ndarray:
    return np.random.default_rng(3).standard_normal(round(0.008 * RATE)) * _db(level_db)


def _ramp(n: int, *, from_db: float, to_db: float, seed: int = 5) -> np.ndarray:
    """White noise whose level moves linearly in dB: the shape of a fricative's rise."""
    gain = np.power(10.0, np.linspace(from_db, to_db, n) / 20.0)
    return np.random.default_rng(seed).standard_normal(n) * gain


def _voice_envelope(*knots: tuple[float, float]) -> tuple[float, np.ndarray]:
    """One unbroken voice whose level follows ``(sec, dB)`` knots; no phase clicks."""
    (t_first, _), (t_last, _) = knots[0], knots[-1]
    times = np.arange(round((t_last - t_first) * RATE)) / RATE + t_first
    db = np.interp(times, [t for t, _ in knots], [level for _, level in knots])
    return t_first, _voice(times.size, level_db=0.0) * np.power(10.0, db / 20.0)


# A filler that decays 16 dB into a low, dark stretch with no quiet in it. The stretch
# creeps up by a dB, so its trough is where it begins (1.38).
_FILLER_DECAY = ((1.0, -20.0), (1.3, -20.0), (1.38, -36.6), (1.45, -35.4))


def test_plosive_out_of_quiet_is_a_burst_even_below_the_audibility_floor():
    burst_at = 1.42
    cache = _cache(
        (1.0, _voice(round(0.3 * RATE))),
        (burst_at, _burst(-50.0)),
        (1.45, _voice(round(0.3 * RATE), level_db=-18.0)),
    )
    onset = next_onset(cache, 1.3, 1.62)
    assert onset is not None
    assert onset.sec == pytest.approx(1.41)
    assert onset.kind is OnsetKind.BURST


def test_fricative_out_of_quiet_ramps_and_is_gradual():
    # "she" at 1441.71: the high band climbs about 4 dB per frame, not in one jump.
    ramp = _ramp(round(0.1 * RATE), from_db=-90.0, to_db=-50.0)
    cache = _cache(
        (1.0, _voice(round(0.3 * RATE))),
        (1.42, ramp),
        (1.52, _ramp(4000, from_db=-50.0, to_db=-35.0)),
    )
    onset = next_onset(cache, 1.3, 1.7)
    assert onset is not None
    assert onset.sec == pytest.approx(1.47, abs=0.03)
    assert onset.kind is OnsetKind.GRADUAL


@pytest.mark.parametrize("gain_db", [-18.0, -12.0, 0.0, 6.0, 12.0])
def test_next_onset_is_the_same_at_every_recording_level(gain_db):
    plosive = _cache(
        (1.0, _voice(round(0.3 * RATE))),
        (1.42, _burst(-50.0)),
        (1.45, _voice(round(0.3 * RATE), level_db=-18.0)),
        gain_db=gain_db,
    )
    fricative = _cache(
        (1.0, _voice(round(0.3 * RATE))),
        (1.42, _ramp(round(0.1 * RATE), from_db=-90.0, to_db=-50.0)),
        (1.52, _ramp(4000, from_db=-50.0, to_db=-35.0)),
        gain_db=gain_db,
    )

    burst = next_onset(plosive, 1.3, 1.62)
    ramp = next_onset(fricative, 1.3, 1.7)

    assert burst is not None
    assert (burst.sec, burst.kind) == (pytest.approx(1.41), OnsetKind.BURST)
    assert ramp is not None
    assert (ramp.sec, ramp.kind) == (pytest.approx(1.45, abs=0.011), OnsetKind.GRADUAL)


def test_onset_in_continuous_voice_is_the_foot_of_the_rise_not_the_trough():
    # "uh, we" at 706.3-706.5: the level falls into a low, dark stretch and the vowel
    # climbs out of it. The owner still heard "uh" with the cut at the trough.
    cache = _cache(_voice_envelope(*_FILLER_DECAY, (1.48, -18.0), (1.68, -18.0)))
    onset = next_onset(cache, 1.3, 1.6)
    assert onset is not None
    assert onset.sec == pytest.approx(1.43, abs=0.011)
    assert onset.kind is OnsetKind.GRADUAL


@pytest.mark.parametrize("seconds", [0.1, 0.04])
def test_continuous_voice_into_a_ramp_is_gradual(seconds):
    # 0.04 s is a 14 dB per frame climb, the pace of "we" out of its dark stretch
    # (lab 706.45): a new sound, but one a fade-in can cover.
    ramp = _ramp(round(seconds * RATE), from_db=-80.0, to_db=-40.0)
    cache = _cache(_voice_envelope(*_FILLER_DECAY, (1.65, -35.4)), (1.45, ramp))
    onset = next_onset(cache, 1.3, 1.6)
    assert onset is not None
    assert onset.sec == pytest.approx(1.44, abs=0.02)
    assert onset.kind is OnsetKind.GRADUAL


def test_plosive_in_continuous_voice_is_a_burst():
    cache = _cache(_voice_envelope(*_FILLER_DECAY, (1.65, -35.4)), (1.5, _burst(-30.0)))
    onset = next_onset(cache, 1.3, 1.6)
    assert onset is not None
    assert onset.kind is OnsetKind.BURST


def test_no_onset_before_the_planned_end():
    cache = _cache((1.0, _voice(round(0.3 * RATE))), (2.0, _voice(round(0.3 * RATE))))
    assert next_onset(cache, 1.3, 1.9) is None
    onset = next_onset(cache, 1.3, 2.1)
    assert onset is not None
    assert onset.sec == pytest.approx(1.99)


@pytest.mark.parametrize(
    ("voice_until", "expected"),
    [
        # The voice runs 80 ms past the word end: it ends with its last audible frame,
        # as a voiced run does (lab "So" at 230.78 voices until 230.98).
        (1.08, 1.099),
        # A voice that stops at the word end reports the word end.
        (1.0, 1.0),
    ],
)
def test_voice_end_walks_forward_to_the_first_quiet_frame(voice_until, expected):
    cache = _cache((0.6, _voice(round((voice_until - 0.6) * RATE))))

    assert voice_end(cache, 1.0, 1.5) == pytest.approx(expected, abs=1e-6)


def test_voice_end_is_none_when_the_voice_runs_through_the_ceiling():
    cache = _cache((0.6, _voice(round(0.8 * RATE))))

    assert voice_end(cache, 1.0, 1.3) is None
    assert voice_end(cache, 1.0, 1.5) == pytest.approx(1.419, abs=1e-6)


def test_voice_onset_walks_back_to_the_last_quiet_frame():
    # The next word voices 110 ms before its word start.
    cache = _cache((1.49, _voice(round(0.4 * RATE))))

    assert voice_onset(cache, 1.6, 1.0) == pytest.approx(1.471, abs=1e-6)
    assert voice_onset(cache, 1.6, 1.55) is None


@pytest.mark.parametrize(
    ("room_db", "floor_db"),
    [
        # 27 dB under the speech level (the 90th percentile of live 10 ms frames).
        (-95.0, -47.0),
        # Never within 6 dB of the room (the 10th percentile): a noisy track.
        (-45.0, -39.0),
    ],
)
def test_voice_floor_is_relative_to_the_tracks_speech_and_room(room_db, floor_db):
    # Speech fills 0.9 of 3 s, so the 90th percentile is the speech and the 10th the room.
    cache = _cache((1.0, _voice(round(0.9 * RATE))), room_db=room_db)

    assert cache.profile.voice_floor_db == pytest.approx(floor_db, abs=1.0)


def test_a_track_of_digital_silence_is_quiet_everywhere():
    track = TrackRmsCache(np.zeros(3 * RATE, dtype=np.float32), RATE)
    cache = TrackAudioCache(track, track)

    assert cache.profile.voice_floor_db == np.inf
    assert voice_end(cache, 1.0, 1.5) == 1.0
    assert voice_onset(cache, 1.6, 1.0) == 1.6


def test_voice_floor_of_a_gated_track_reads_its_digital_silence_as_room():
    # A noise gate holds the track at digital zero between words (Zoom), and the
    # speech is only 0.3 s of it: the quietest live frames are the words' soft edges.
    samples = np.zeros(3 * RATE)
    for start in (0.5, 1.5):
        word = _voice(round(0.15 * RATE)) * np.hanning(round(0.15 * RATE))
        samples[round(start * RATE) : round(start * RATE) + word.size] = word
    track = TrackRmsCache(samples.astype(np.float32), RATE)

    # 27 dB under the words' 90th percentile, not 6 dB over their faded edges.
    assert TrackAudioCache(track, track).profile.voice_floor_db == pytest.approx(-47.0, abs=1.0)


def _noise_envelope(*knots: tuple[float, float]) -> tuple[float, np.ndarray]:
    """Unvoiced noise (a fricative) whose level follows ``(sec, dB)`` knots."""
    (t_first, _), (t_last, _) = knots[0], knots[-1]
    times = np.arange(round((t_last - t_first) * RATE)) / RATE + t_first
    db = np.interp(times, [t for t, _ in knots], [level for _, level in knots])
    return t_first, _ramp(times.size, from_db=0.0, to_db=0.0) * np.power(10.0, db / 20.0)


def _so_then_ss_uh(*, gain_db: float = 0.0, ss_db: float = -28.0, dip_db: float = -48.0):
    """Two owner cases on one track, speech at -20 dB, so the voice floor is -47 dBFS.

    "So" (lab 230.78): its word time ends at 0.50, its voice holds full level to 0.60
    and then decays at 220 dB/s, as the lab vowel does, into the room.
    "digress." -> "uh" (lab 705.8-706.3): the "ss" at ``ss_db`` from 1.45, a 20 ms dip
    to ``dip_db`` at 1.69, then the "uh" voices; its word time starts late, at 1.95.
    """
    return _cache(
        _voice_envelope((0.2, -80.0), (0.23, -20.0), (0.6, -20.0), (0.6 + 75 / 220, -95.0)),
        _noise_envelope(
            (1.45, -95.0), (1.47, ss_db), (1.62, ss_db), (1.69, dip_db), (1.72, dip_db)
        ),
        _voice_envelope(
            (1.70, dip_db), (1.71, dip_db), (1.74, -30.0), (1.85, -20.0), (2.3, -20.0), (2.4, -90.0)
        ),
        gain_db=gain_db,
    )


@pytest.mark.parametrize("gain_db", [-18.0, -12.0, 0.0, 6.0, 12.0])
def test_voice_edges_are_the_same_at_every_recording_level(gain_db):
    level = _so_then_ss_uh()
    scaled = _so_then_ss_uh(gain_db=gain_db)

    so_end = voice_end(level, 0.5, 1.4)
    uh_onset = voice_onset(level, 1.95, 1.45)

    # "So" voices on past its word time until its decay is 27 dB under the speech;
    # the "uh" voices from the dip.
    assert so_end == pytest.approx(0.6 + 27 / 220, abs=0.02)
    assert uh_onset == pytest.approx(1.682, abs=0.002)
    assert voice_end(scaled, 0.5, 1.4) == pytest.approx(so_end, abs=0.002)
    assert voice_onset(scaled, 1.95, 1.45) == pytest.approx(uh_onset, abs=0.002)


@pytest.mark.parametrize(
    ("ss_db", "dip_db", "onset"),
    [
        # A dip 1 dB over the -47 dBFS floor is still the valley between the "ss" and
        # the "uh", 18 and 26 dB under them (lab 706.00: 19 and 28 dB).
        (-28.0, -46.0, 1.68),
        # So is a dip under the floor.
        (-28.0, -50.0, 1.695),
        # A valley 7 dB over the floor is not where a voice ends, deep as it is: walks
        # would stop at stop closures inside words. The "uh" runs on from "digress.".
        (-22.0, -40.0, None),
        # Nor is a dip the "ss" barely falls into.
        (-28.0, -43.0, None),
    ],
)
def test_a_valley_near_the_floor_ends_a_voice(ss_db, dip_db, onset):
    cache = _so_then_ss_uh(ss_db=ss_db, dip_db=dip_db)

    assert cache.profile.voice_floor_db == pytest.approx(-47.0, abs=0.5)
    found = voice_onset(cache, 1.95, 1.45)
    assert found == (None if onset is None else pytest.approx(onset, abs=0.002))


@pytest.mark.parametrize(
    ("dip_db", "separated"),
    [
        # A valley 20 dB under the words either side, far over the floor (lab 753.16:
        # -30 dBFS between "well," and "that").
        (-40.0, True),
        # Level within a few dB from word to word (Whisper's "that" at 752.72-752.90,
        # inside the voice of "well,").
        (-23.0, False),
    ],
)
def test_voice_separates_at_any_deep_valley(dip_db, separated):
    _, word = _voice_envelope(
        (1.0, -20.0), (1.4, -20.0), (1.45, dip_db), (1.5, -20.0), (1.9, -20.0)
    )
    cache = _cache((1.0, word))

    assert voice_separates(cache, 1.3, 1.7) is separated
    assert voice_end(cache, 1.3, 1.7) is None


def test_a_ripple_on_the_slope_into_a_dip_is_not_a_valley():
    from podcast_mcp.edits.word_onset import _voice_breaks

    # Lab 705.95-706.03: the "ss" falls through -40 dBFS, eases by half a dB, then
    # dips to -41, 1 dB over the floor, before the "uh". Only the bottom ends "digress.".
    levels = np.array([-24.0, -30.0, -37.0, -40.0, -39.5, -41.0, -41.0, -32.0, -15.0, -15.0])

    breaks = _voice_breaks(levels, -42.3, valley_max_db=-39.3, depth_db=15.0)

    assert breaks.tolist() == [False] * 5 + [True, True] + [False] * 3


def _uh_decaying_into_a_word(depth_db: float, gain_db: float = 0.0) -> TrackAudioCache:
    """One unbroken voice: an "uh" from 1.0 that falls ``depth_db`` to a valley at 1.40-1.44
    and a word rising out of it by 1.50 (word time 1.52). The valley stays over the floor."""
    _, voice = _voice_envelope(
        (0.98, -80.0),
        (1.0, -20.0),
        (1.25, -20.0),
        (1.40, -20.0 - depth_db),
        (1.44, -20.0 - depth_db),
        (1.50, -20.0),
        (1.9, -20.0),
        (1.92, -95.0),
    )
    return _cache((0.98, voice), gain_db=gain_db)


@pytest.mark.parametrize("gain_db", [-18.0, -12.0, 0.0, 6.0, 12.0])
@pytest.mark.parametrize(
    ("depth_db", "onset"),
    [
        # A ripple or a dip inside one sound is not a boundary: the word's voice walks
        # back through it to the "uh" onset.
        (4.0, 1.0),
        (8.0, 1.0),
        # A valley this far under the sound either side is heard as a boundary at any
        # level over the floor (27 dB under the speech) and at every recording level:
        # the walk stops at the frame after its bottom.
        (14.0, 1.42),
        (20.0, 1.42),
    ],
)
def test_voice_onset_stops_at_a_valley_heard_apart_only_when_asked(depth_db, onset, gain_db):
    cache = _uh_decaying_into_a_word(depth_db, gain_db)

    assert cache.profile.voice_floor_db == pytest.approx(-47.0 + gain_db, abs=0.5)
    # Without it the walk runs back through any valley that stays over the floor.
    assert voice_onset(cache, 1.52, 0.9) == pytest.approx(1.0, abs=0.03)
    assert voice_onset(cache, 1.52, 0.9, heard_apart=True) == pytest.approx(onset, abs=0.03)


@pytest.mark.parametrize("gain_db", [-18.0, 0.0, 12.0])
@pytest.mark.parametrize(("depth_db", "runs"), [(8.0, 1), (14.0, 2)])
def test_voiced_runs_split_at_a_valley_heard_apart_only_when_asked(depth_db, runs, gain_db):
    from podcast_mcp.edits.voiced_runs import voiced_runs

    cache = _uh_decaying_into_a_word(depth_db, gain_db)
    floor_db = cache.profile.voice_floor_db

    whole = voiced_runs(cache.waveform, 0.5, 2.2, floor_db=floor_db)
    split = voiced_runs(cache.waveform, 0.5, 2.2, floor_db=floor_db, split_at_valleys=True)

    assert len(whole) == 1
    assert len(split) == runs
    if runs == 2:
        # The valley's lower half (to -27 dBFS here, 1.33-1.47) belongs to neither run; the bottom (1.40-1.44) surely does not.
        assert 1.30 < split[0][1] <= 1.40
        assert 1.44 <= split[1][0] < 1.50


@pytest.mark.parametrize("gain_db", [-18.0, 0.0, 12.0])
def test_a_sustained_hum_is_one_sound_and_two_syllables_are_not(gain_db):
    _, hum = _voice_envelope(
        (0.98, -80.0), (1.0, -20.0), (1.3, -20.0), (1.4, -40.0), (1.5, -80.0), (1.52, -95.0)
    )
    _, syllables = _voice_envelope(
        (0.98, -80.0),
        (1.0, -20.0),
        (1.1, -20.0),
        (1.14, -29.0),
        (1.18, -20.0),
        (1.3, -20.0),
        (1.4, -40.0),
        (1.5, -80.0),
        (1.52, -95.0),
    )

    assert is_one_hum(_cache((0.98, hum), gain_db=gain_db), 0.98, 1.45)
    assert not is_one_hum(_cache((0.98, syllables), gain_db=gain_db), 0.98, 1.45)


@pytest.mark.parametrize("gain_db", [-18.0, 0.0, 12.0])
def test_a_quiet_plateau_then_a_louder_syllable_is_not_a_hum_that_decays(gain_db):
    # One burst by the burst measure (the level only rises), but a decaying hum never
    # steps up: the plateau is 16 dB under the syllable and lasts longer than it does.
    _, step = _voice_envelope(
        (0.98, -80.0), (1.0, -40.0), (1.5, -40.0), (1.52, -20.0), (1.62, -20.0), (1.7, -45.0)
    )
    # The same loudest frame reached by an onset ramp and held is a hum.
    _, ramp = _voice_envelope(
        (0.98, -80.0), (1.0, -40.0), (1.06, -20.0), (1.4, -20.0), (1.5, -45.0)
    )

    assert not is_one_hum(_cache((0.98, step), gain_db=gain_db), 0.98, 1.7)
    assert is_one_hum(_cache((0.98, ramp), gain_db=gain_db), 0.98, 1.5)


@pytest.mark.parametrize("depth_db", [11.0, 14.0, 20.0])
@pytest.mark.parametrize("gain_db", [-18.0, 0.0, 12.0])
def test_an_edge_the_plan_places_in_a_valley_is_one_the_voiced_edge_check_reads_as_in_it(
    depth_db, gain_db
):
    """The plan flags an edge with ``edge_in_valley`` over its own window of frames; the
    voiced-edge check splits the runs over a wider one. For every edge the flag admits,
    near either end of the valley and from any start, no split run may straddle it."""
    from podcast_mcp.edits.cut_safety import EDGE_NUDGE_MAX_SEC, VOICE_EDGE_PAD_SEC
    from podcast_mcp.edits.voiced_runs import FRAME_SEC, HOP_SEC, run_straddling, voiced_runs
    from podcast_mcp.edits.word_onset import edge_in_valley

    cache = _uh_decaying_into_a_word(depth_db, gain_db)
    floor_db = cache.profile.voice_floor_db
    reach = EDGE_NUDGE_MAX_SEC + VOICE_EDGE_PAD_SEC + FRAME_SEC
    flagged = 0
    for start in (0.95, 1.0, 1.1, 1.2):
        for step in range(0, 25):
            edge = 1.30 + step * HOP_SEC
            if not edge_in_valley(cache, start, edge, 1.52):
                continue
            flagged += 1
            runs = voiced_runs(
                cache.waveform,
                start - reach,
                edge + reach,
                floor_db=floor_db,
                split_at_valleys=True,
            )
            assert run_straddling(runs, edge) is None, (start, edge)
    # The flag is not vacuous: the valley's bottom half (about 1.35-1.47) is flagged.
    assert flagged >= 4 * 5


@pytest.mark.parametrize(("edge", "decays"), [(1.40, True), (1.45, True), (1.15, False)])
def test_an_edge_decays_into_the_valley_only_when_it_lies_in_the_valley(edge, decays):
    # The sound from 1.0 is one hum that decays into the valley before the word at 1.52,
    # so the plan would end a cut there. An edge in the hum, before the valley, is not it.
    cache = _uh_decaying_into_a_word(20.0)

    assert edge_decays_into_valley(cache, 1.0, edge, 1.52) is decays


def _words(*spans: tuple[str, float, float, bool]) -> Transcript:
    return Transcript(
        track_id="t",
        words=[TranscriptWord(text=t, start=a, end=b, suppressed=s) for t, a, b, s in spans],
    )


def test_the_next_kept_word_starts_at_or_after_the_end_and_is_not_suppressed():
    transcript = _words(
        ("before", 0.5, 0.9, False),
        ("at", 1.0, 1.25, False),
        ("later", 1.5, 1.75, False),
    )

    assert next_kept_word(transcript, 1.0).text == "at"
    assert next_kept_word(transcript, 1.25).text == "later"
    assert next_kept_word(transcript, 1.75) is None
    assert next_kept_word(None, 0.0) is None

    hidden = _words(("hidden", 1.0, 1.25, True), ("kept", 1.5, 1.75, False))

    assert next_kept_word(hidden, 0.0).text == "kept"


def _filler_then_word(gap: float, *, burst: bool) -> tuple[TrackAudioCache, float]:
    """A filler at -20 dB that ends at 1.3 with a 60 ms tail falling 30 dB, then a word
    ``gap`` seconds after the tail's end: a plosive burst into voice, or voice alone."""
    tail_end = 1.36
    word = tail_end + gap
    segments = [_voice_envelope((1.0, -20.0), (1.3, -20.0), (tail_end, -50.0))]
    if burst:
        segments.append((word - 0.01, _burst(-28.0)))
    segments.append(_voice_envelope((word, -24.0), (word + 0.2, -22.0)))
    return _cache(*segments), word


@pytest.mark.parametrize("burst", [False, True])
@pytest.mark.parametrize("gap", [0.02, 0.05, 0.1, 0.2])
def test_a_word_right_after_a_fillers_tail_is_still_an_onset(gap, burst):
    cache, word = _filler_then_word(gap, burst=burst)
    onset = next_onset(cache, 1.3, word + 0.1)
    assert onset is not None
    assert word - 0.04 <= onset.sec <= word + 0.01
    assert onset.kind is (OnsetKind.BURST if burst else onset.kind)


def test_a_click_in_the_fillers_own_falling_tail_is_not_an_onset():
    cache = _cache(
        _voice_envelope((1.0, -20.0), (1.3, -20.0), (1.36, -45.0)),
        (1.29, _burst(-42.0)),
    )
    assert next_onset(cache, 1.34, 1.6) is None


def test_a_gradual_onset_below_a_valleys_fade_in_cap_moves_the_edge_and_leaves_the_cap():
    from dataclasses import replace

    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.edits.tighten.candidate import _CutCandidate
    from podcast_mcp.edits.tighten.plan import _CutPlan, _shrink_to_next_onset

    cache = _cache(
        (1.0, _voice(round(0.3 * RATE))),
        (1.42, _ramp(round(0.1 * RATE), from_db=-90.0, to_db=-50.0)),
        (1.52, _ramp(4000, from_db=-50.0, to_db=-35.0)),
    )
    candidate = _CutCandidate(
        track_id="host", start=1.0, end=1.4, reason="filler:acoustic", cut_kind="filler"
    )
    plan = replace(
        _CutPlan.for_cut(1.0, 1.5, mute=True, pad=None, reason="filler:fixture"), next_burst=1.52
    )

    shrunk = _shrink_to_next_onset(plan, candidate, audio_cache=cache, defaults=load_defaults())

    assert isinstance(shrunk, _CutPlan)
    assert shrunk.end == pytest.approx(1.46, abs=0.03)
    assert shrunk.end < plan.end
    assert shrunk.next_burst == 1.52


@pytest.mark.parametrize("gap", [0.0, 0.02, 0.05])
def test_a_word_louder_than_the_filler_is_an_onset_from_any_filler_end(gap):
    word = 1.36 + gap
    cache = _cache(
        _voice_envelope((1.0, -30.0), (1.3, -30.0), (1.36, -42.0)),
        _voice_envelope((word, -42.0), (word + 0.015, -22.0), (word + 0.3, -22.0)),
    )
    for step in range(12):
        onset = next_onset(cache, 1.3 + 0.001 * step, word + 0.15)
        assert onset is not None, step
        assert word - 0.04 <= onset.sec <= word + 0.02, (step, onset)


@pytest.mark.parametrize("nudge", [-0.0073, -0.004, 0.004, 0.0073])
def test_a_settled_voice_edge_does_not_follow_the_word_time_within_the_voice(nudge):
    cache = _cache((1.0, _voice(round(0.3 * RATE))))
    onset = settled_voice_onset(cache, 1.1, 0.5, 0.2)
    end = settled_voice_end(cache, 1.2, 1.8, 0.2)
    assert onset == pytest.approx(0.981, abs=0.0015)
    assert end == pytest.approx(1.319, abs=0.0015)
    assert settled_voice_onset(cache, 1.1 + nudge, 0.5, 0.2) == pytest.approx(onset, abs=1e-9)
    assert settled_voice_end(cache, 1.2 + nudge, 1.8, 0.2) == pytest.approx(end, abs=1e-9)


@pytest.mark.parametrize("grid", [0.2, 0.2004, 0.2011, 0.2019])
def test_a_settled_voice_edge_reads_the_same_whatever_grid_it_is_laid_on(grid):
    cache = _cache((1.0, _voice(round(0.3 * RATE))))
    assert settled_voice_onset(cache, 1.1, 0.5, grid) == pytest.approx(0.981, abs=0.0021)
    assert settled_voice_end(cache, 1.2, 1.8, grid) == pytest.approx(1.319, abs=0.0021)


def test_a_settled_voice_edge_keeps_the_word_time_where_no_voice_holds_it():
    cache = _cache((1.0, _voice(round(0.3 * RATE))))
    assert settled_voice_onset(cache, 0.9, 0.5, 0.2) == pytest.approx(0.9)
    assert settled_voice_end(cache, 1.5, 1.8, 0.2) == pytest.approx(1.5)


def test_a_release_guard_is_the_voiced_frames_end_where_the_word_end_is_the_release():
    cache = _cache((1.0, _voice(round(0.3 * RATE))))
    inside = settled_voice_edges(cache, 0.2, 0.5, 1.8, 1.1, 1.2)
    assert inside.release == pytest.approx(1.319, abs=0.0015)
    assert inside.release_guard == inside.release
    exact = settled_voice_edges(cache, 0.2, 0.5, 1.8, 1.0, 1.3)
    assert exact.release == pytest.approx(1.3, abs=1e-9)
    assert exact.release_guard == pytest.approx(1.319, abs=0.0015)
    assert settled_voice_edges(cache, 0.2, 0.5, 1.8, 1.0, 1.4).release_guard == pytest.approx(1.4)


def test_overlapping_speech_words_cold_vs_warm_and_batch_parity() -> None:
    from podcast_mcp.edits.word_onset import _SpeechWordIndex, overlapping_speech_words

    words = [
        TranscriptWord(text="late_unsorted", start=12.0, end=12.4),
        TranscriptWord(text="a", start=1.0, end=1.4),
        TranscriptWord(text="zero", start=1.5, end=1.5),
        TranscriptWord(text="bleed", start=2.0, end=2.4, suppressed=True),
        TranscriptWord(text="ignored", start=2.5, end=2.8, ignored=True),
        TranscriptWord(text="halluc", start=3.0, end=3.4, suspect_hallucination=True),
        TranscriptWord(text="b", start=4.0, end=4.4),
        TranscriptWord(text="c", start=6.0, end=6.5),
    ]
    queries_list = [
        [],
        [[(0.0, 0.5)]],
        [[(1.5, 1.5)]],
        [[(1.2, 3.5)]],
        [[(1.0, 1.4)], [(4.2, 6.2)], [(11.5, 12.1)]],
        [[(i * 1.0, i * 1.0 + 0.3)] for i in range(12)],  # > 8 batch threshold
    ]
    for queries in queries_list:
        cold_tr = Transcript(track_id="host", words=[w.model_copy() for w in words])
        warm_tr = Transcript(track_id="host", words=[w.model_copy() for w in words])
        _SpeechWordIndex.from_transcript(warm_tr)
        cold_res = overlapping_speech_words(cold_tr, queries)
        warm_res = overlapping_speech_words(warm_tr, queries)
        assert [(w.text, s, e) for w, s, e in cold_res] == [(w.text, s, e) for w, s, e in warm_res]
        if len(queries) <= 8:
            assert not cold_tr.peek_memoized_words("word_onset.speech_word_index")[0]
        else:
            assert cold_tr.peek_memoized_words("word_onset.speech_word_index")[0]
