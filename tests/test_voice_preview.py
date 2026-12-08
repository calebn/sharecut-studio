from __future__ import annotations

from podcast_mcp.engines.speaker_split import SpeakerTurn
from podcast_mcp.engines.voice_preview import PreviewClip, voice_preview


def turn(start: float, end: float, *speakers: int, confidence: float = 0.9) -> SpeakerTurn:
    return SpeakerTurn(start, end, speakers, confidence)


def test_two_voices_get_the_most_balanced_hand_over_window() -> None:
    """The first hand-over gives Ben 2 s; the later one gives each voice 5 s."""
    turns = (
        turn(0.0, 30.0, 0),
        turn(30.0, 32.0, 1),
        turn(32.0, 50.0, 0),
        turn(50.0, 70.0, 1),
    )
    assert voice_preview(turns, 70.0) == (PreviewClip(45.0, 55.0, (0, 1)),)


def test_voices_come_in_the_order_they_are_heard_in_the_window() -> None:
    turns = (turn(0.0, 20.0, 1), turn(20.0, 40.0, 0))
    (clip,) = voice_preview(turns, 40.0)
    assert clip.voices == (1, 0)
    assert clip.end - clip.start == 10.0


def test_monologues_with_no_shared_window_get_a_clip_of_each_voice() -> None:
    """A 20 s pause between two long monologues: no 10 s window holds 3 s of both."""
    turns = (turn(0.0, 60.0, 0), turn(80.0, 140.0, 1))
    assert voice_preview(turns, 140.0) == (
        PreviewClip(0.0, 5.0, (0,)),
        PreviewClip(80.0, 85.0, (1,)),
    )


def test_three_voices_get_a_clip_each_in_the_order_first_heard() -> None:
    turns = (
        turn(0.0, 6.0, 2),
        turn(6.0, 12.0, 0),
        turn(12.0, 18.0, 1),
        turn(18.0, 24.0, 2),
    )
    clips = voice_preview(turns, 24.0)
    assert [c.voices for c in clips] == [(2,), (0,), (1,)]
    assert [c.end - c.start for c in clips] == [5.0, 5.0, 5.0]
    # each clip holds only its own voice where a turn allows it
    assert clips[1] == PreviewClip(6.0, 11.0, (0,))


def test_crosstalk_and_unsure_turns_are_not_counted_as_a_voice() -> None:
    """Ben is heard alone only in crosstalk or unsure turns, so only Ann gets a clip."""
    turns = (
        turn(0.0, 10.0, 0),
        turn(10.0, 20.0, 1, 0),
        turn(20.0, 30.0, 1, confidence=0.3),
    )
    assert voice_preview(turns, 30.0) == (PreviewClip(0.0, 5.0, (0,)),)


def test_the_hand_over_window_avoids_crosstalk_when_the_balance_ties() -> None:
    """Both hand-overs give each voice at most 4 s alone; only the first has crosstalk."""
    turns = (
        turn(1.0, 5.0, 0),
        turn(5.0, 7.0, 0, 1),
        turn(7.0, 11.0, 1),
        turn(30.0, 34.0, 0),
        turn(34.0, 38.0, 1),
        turn(40.0, 60.0, 0),
    )
    assert voice_preview(turns, 60.0) == (PreviewClip(28.0, 38.0, (0, 1)),)


def test_a_short_recording_fits_the_window_to_its_length() -> None:
    turns = (turn(0.0, 3.5, 0), turn(3.5, 7.0, 1))
    assert voice_preview(turns, 7.0) == (PreviewClip(0.0, 7.0, (0, 1)),)


def test_nothing_to_hear_gives_no_clips() -> None:
    assert voice_preview((), 60.0) == ()
    assert voice_preview((turn(0.0, 1.0, 0),), 60.0) == ()
    assert voice_preview((turn(0.0, 10.0, 0),), 0.0) == ()


def test_ties_hold_on_times_that_are_not_whole_seconds() -> None:
    """Float noise from the boundary arithmetic must not pick the later of two equal windows."""
    turns = (turn(30.3, 34.3, 0), turn(34.3, 38.3, 1), turn(40.3, 60.3, 0))
    (clip,) = voice_preview(turns, 60.3)
    assert (clip.start, clip.end) == (28.3, 38.3)


def test_voice_order_does_not_depend_on_turn_order() -> None:
    turns = (
        turn(30.0, 40.0, 0),
        turn(0.0, 10.0, 1),
        turn(10.0, 20.0, 0),
        turn(20.0, 25.0, 2),
    )
    assert [c.voices for c in voice_preview(turns, 40.0)] == [(1,), (0,), (2,)]


def test_confidence_at_the_cut_off_counts_as_clear() -> None:
    turns = (turn(0.0, 10.0, 0, confidence=0.5), turn(10.0, 20.0, 1, confidence=0.49))
    assert voice_preview(turns, 20.0) == (PreviewClip(0.0, 5.0, (0,)),)


def test_a_voice_needs_two_seconds_alone_for_its_own_clip() -> None:
    """Ben's 1.9 s alone is too little; Cal's 2 s, heard only at the end, is enough."""
    turns = (
        turn(0.0, 10.0, 0),
        turn(30.0, 31.9, 1),
        turn(50.0, 58.0, 0),
        turn(58.0, 60.0, 2),
    )
    assert voice_preview(turns, 60.0) == (
        PreviewClip(0.0, 5.0, (0,)),
        PreviewClip(55.0, 60.0, (2,)),
    )
