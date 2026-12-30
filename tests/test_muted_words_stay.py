"""Words muted in the Script stay silent through a new transcription and a cut."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.muted_words import keep_muted_words
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.edits.transcript_correct import correct_phrase, set_words_ignored
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.models.editorial import ReinsertClips
from ripple_restore_helpers import build
from test_transcribe_after_cut import _by_pipeline, _by_service, _heard_everything, _texts


def _silent(project: EpisodeProject, track_id: str = "guest") -> list[tuple[float, float]]:
    regions = IgnoredWordRegions(project)
    return [
        (max(m.start_s, clip.source_start), min(m.end_s, clip.source_end))
        for clip in project.clips
        if clip.track_id == track_id
        for m in regions.for_clip(clip)
    ]


@pytest.fixture
def muted(tmp_path: Path) -> EpisodeProject:
    project = _by_pipeline(build(tmp_path))
    set_words_ignored(project, "guest", 3, 4, True)
    return project


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("transcribe", [_by_service, _by_pipeline])
def test_a_new_transcription_keeps_them_silent(muted: EpisodeProject, transcribe) -> None:
    [guest] = [t for t in muted.transcripts if t.track_id == "guest"]
    guest.words[3].text = "Secret"

    project = transcribe(muted)

    assert _silent(project) == [(3.2, 3.8), (4.2, 4.8)]
    assert _silent(project, "host") == []
    assert _texts(project)["guest"] == [
        "w0",
        "w1",
        "w2",
        "Secret",
        *(f"w{i}" for i in range(4, 12)),
    ]


def test_a_cut_through_one_keeps_its_rest_silent(muted: EpisodeProject) -> None:
    removal = RippleRemoval.of([TrackExtent("host", 4.5, 7.0), TrackExtent("guest", 4.5, 7.0)])
    _write_ripple_delete(muted, removal, defaults=load_defaults())
    assert _silent(muted) == [(3.2, 3.8), (4.2, 4.5)]

    project = _by_pipeline(muted)

    assert _silent(project) == [(3.2, 3.8), (4.2, 4.5)]
    record = project.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _silent(project) == [(3.2, 3.8), (4.2, 4.5), (4.5, 4.8)]
    assert _texts(project)["guest"] == [f"w{i}" for i in range(12)]


def _said(*words: tuple[str, float, float], ignored: bool = False) -> Transcript:
    listed = [TranscriptWord(text=t, start=a, end=b, ignored=ignored) for t, a, b in words]
    return Transcript(track_id="host", words=listed)


def test_what_was_heard_beside_one_stays(tmp_path: Path) -> None:
    project = build(tmp_path)
    project.transcripts = [_said(("gone", 8.0, 8.4), ("name", 2.0, 2.5), ignored=True)]
    new = _said(
        ("my", 1.6, 2.1),
        ("naim", 2.1, 2.6),
        ("dot", 2.2, 2.2),
        ("is", 2.4, 3.0),
        ("stop", 3.0, 3.0),
    )

    keep_muted_words(project, [new])

    assert [w.text for w in new.words] == ["my", "name", "is", "stop", "gone"]
    assert [w.ignored for w in new.words] == [False, True, False, False, True]


@pytest.mark.parametrize(("start", "end"), [(1.7, 2.9), (2.4, 3.0), (2.2, 2.6), (0.5, 6.5)])
def test_the_same_audio_is_silent_when_the_word_is_timed_otherwise(
    tmp_path: Path, start: float, end: float
) -> None:
    project = build(tmp_path)
    project.transcripts = [_said(("name", 2.0, 2.5), ignored=True)]
    new = _said(("Name,", start, end))

    keep_muted_words(project, [new])

    [word] = new.words
    assert (word.text, word.start, word.end, word.ignored) == ("name", 2.0, 2.5, True)


def test_a_word_said_three_times_is_muted_once(tmp_path: Path) -> None:
    project = build(tmp_path)
    project.transcripts = [_said(("no", 2.0, 2.3), ignored=True)]
    new = _said(("no", 1.85, 2.15), ("no", 2.15, 2.45), ("no", 2.45, 2.75), ("no", 1.55, 1.85))
    new.words[0].start = 1.8

    keep_muted_words(project, [new])

    assert [(w.start, w.ignored) for w in new.words] == [
        (1.55, False),
        (1.8, False),
        (2.0, True),
        (2.45, False),
    ]


def test_the_second_of_a_word_said_twice_stays_heard(tmp_path: Path) -> None:
    project = build(tmp_path)
    project.transcripts = [_said(("um", 2.0, 2.2), ("um", 2.24, 2.4))]
    project.transcripts[0].words[0].ignored = True
    new = _said(("um", 2.24, 2.4))

    keep_muted_words(project, [new])

    assert [(w.start, w.ignored) for w in new.words] == [(2.0, True), (2.24, False)]


@pytest.mark.parametrize(("same", "kept"), [(12, True), (6, True), (5, False), (0, False)])
def test_a_cleaned_copy_keeps_them_and_another_recording_does_not(
    muted: EpisodeProject, same: int, kept: bool
) -> None:
    said = _heard_everything()
    for transcript in said:
        for word in transcript.words[same:]:
            word.text = f"other {word.text}"

    keep_muted_words(muted, said, changed={("guest", None)})

    muted.transcripts = said
    assert _silent(muted) == ([(3.2, 3.8), (4.2, 4.8)] if kept else [])


@pytest.mark.unscoped_ok
def test_another_file_on_disk_lets_go_of_them(muted: EpisodeProject, tmp_path: Path) -> None:
    for transcript in muted.transcripts:
        transcript.audio_sha256 = "0" * 64
        for word in transcript.words:
            word.text = f"other {word.text}"

    assert _silent(_by_service(muted)) == []


def test_a_corrected_phrase_stays_silent(muted: EpisodeProject) -> None:
    correct_phrase(muted, "guest", 3, 4, "a longer phrase")
    assert _silent(muted) == [pytest.approx((3.2, 3.8)), pytest.approx((4.2, 4.8))]

    silent = _silent(muted)
    correct_phrase(muted, "guest", 2, 3, "partly muted")
    assert _silent(muted) == silent
    correct_phrase(muted, "guest", 2, 3, "all of it")
    assert _silent(muted)[0][0] < 3.0
