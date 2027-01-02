"""Tests for #7632: outside_ramps O(1) WordIndex guard, _wav_window_header cache, CutWordIndex flags."""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import verdict_cache, verdict_cache_inputs, windowed_source_cache
from podcast_mcp.edits.inaudible_cut_words import CutWordIndex
from podcast_mcp.edits.verdict_cache_inputs import (
    _WordIndex,
    _words_near,
    outside_ramps_encoded,
)
from podcast_mcp.edits.windowed_source_cache import (
    HELD_WINDOW_MARGIN_SEC,
    MAX_WINDOWED_RECORDING_FRACTION,
    MIN_WINDOWED_RECORDING_SEC,
    _wav_window_eligible,
    _wav_window_header,
)
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    FadeCurve,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope

SR = 16_000


def _write_pcm_wav(
    path: Path,
    duration_sec: float,
    *,
    sample_rate: int = SR,
    channels: int = 1,
    sampwidth: int = 2,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    nframes = round(duration_sec * sample_rate)
    raw = b"\x00" * (nframes * channels * sampwidth)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sampwidth)
        handle.setframerate(sample_rate)
        handle.writeframes(raw)
    return path


def _ramp_project(root: Path, *, words: list[TranscriptWord] | None = None) -> EpisodeProject:
    _write_pcm_wav(root / "raw" / "host.wav", 80.0)
    project = EpisodeProject.create("ramp_cache", str(root))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=80.0, sample_rate=SR, channels=1),
        )
    ]
    project.clips = [
        Clip(
            id="c0",
            track_id="host",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
            fade_in_ms=50,
            fade_out_ms=60,
        ),
        Clip(
            id="c1",
            track_id="host",
            source_start=25.0,
            source_end=50.0,
            timeline_start=20.0,
            fade_in_ms=40,
            fade_out_ms=80,
            gain_db=-1.5,
            fade_in_curve=FadeCurve.EQUAL_POWER,
        ),
        Clip(
            id="c2",
            track_id="host",
            source_start=60.0,
            source_end=78.0,
            timeline_start=45.0,
            fade_in_ms=30,
            fade_out_ms=40,
        ),
    ]
    if words is not None:
        project.transcripts = [Transcript(track_id="host", words=words)]
    project.timeline.duration_sec = 63.0
    return project


# --- outside_ramps_encoded / verdict_key --------------------------------------------------------


def test_outside_ramps_skips_dumped_overlapping_when_word_index_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = [
        TranscriptWord(text="intro", start=0.1, end=0.4),
        TranscriptWord(text="mid", start=19.8, end=20.1),
        TranscriptWord(text="late", start=49.9, end=50.2),
    ]
    project = _ramp_project(tmp_path, words=words)
    clip = project.clips[1]

    dumped_calls = 0
    real_dumped = _WordIndex.dumped_overlapping

    def counting_dumped(self: _WordIndex, first: float, last: float) -> list[dict[str, Any]]:
        nonlocal dumped_calls
        dumped_calls += 1
        return real_dumped(self, first, last)

    monkeypatch.setattr(_WordIndex, "dumped_overlapping", counting_dumped)

    with batch_scope():
        first = outside_ramps_encoded(clip, _words_near(project), True, True)
        assert first is not None
        assert dumped_calls == 2  # ramp_in + ramp_out

        dumped_calls = 0
        # Fresh _words_near instance simulates the next verdict_key() call in the batch.
        second = outside_ramps_encoded(clip, _words_near(project), True, True)
        assert second == first
        assert dumped_calls == 0

        # Full verdict_key across two cuts reuses downstream clip ramps without dumped_overlapping.
        defaults = load_defaults()
        e1 = EditDecision(
            id="e1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=5.0,
            end=5.3,
            reason="filler:um",
        )
        e2 = EditDecision(
            id="e2",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=6.0,
            end=6.3,
            reason="filler:um",
        )
        k1 = verdict_cache.verdict_key(
            project,
            e1,
            defaults=defaults,
            manual=False,
            batch=(),
            span=(5.0, 5.3),
            base_profile="b",
        )
        assert k1 is not None
        dumped_calls = 0
        k2 = verdict_cache.verdict_key(
            project,
            e2,
            defaults=defaults,
            manual=False,
            batch=(),
            span=(6.0, 6.3),
            base_profile="b",
        )
        assert k2 is not None
        # Only the in-window heard clips query words; downstream outside ramps skip dumped_overlapping.
        assert dumped_calls <= len(project.clips)


def test_outside_ramps_unrelated_word_edit_falls_back_and_refreshes_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Word at 70s is far outside clip c1's ramp windows (around 25s and 50s), so lookups hold [].
    words = [TranscriptWord(text="far", start=70.0, end=70.3)]
    project = _ramp_project(tmp_path, words=words)
    clip = project.clips[1]

    dumped_calls = 0
    real_dumped = _WordIndex.dumped_overlapping

    def counting_dumped(self: _WordIndex, first: float, last: float) -> list[dict[str, Any]]:
        nonlocal dumped_calls
        dumped_calls += 1
        return real_dumped(self, first, last)

    outside_calls = 0
    real_outside = verdict_cache_inputs._outside_ramps

    def counting_outside(c: Any, near: Any, opens: bool, closes: bool) -> Any:
        nonlocal outside_calls
        outside_calls += 1
        return real_outside(c, near, opens, closes)

    monkeypatch.setattr(_WordIndex, "dumped_overlapping", counting_dumped)
    monkeypatch.setattr(verdict_cache_inputs, "_outside_ramps", counting_outside)

    with batch_scope():
        first = outside_ramps_encoded(clip, _words_near(project), True, True)
        assert first is not None
        assert dumped_calls == 2
        assert outside_calls == 1

        # Edit an unrelated word: bumps TranscriptWords revision -> new _WordIndex object.
        project.transcripts[0].words[0].text = "far_edited"
        dumped_calls = 0
        outside_calls = 0
        second = outside_ramps_encoded(clip, _words_near(project), True, True)
        assert second == first
        assert dumped_calls == 2  # fallback verified [] == []
        assert outside_calls == 0  # did not rebuild ramps

        # Guard was refreshed to the new _WordIndex, so the next hit is O(1) again.
        dumped_calls = 0
        third = outside_ramps_encoded(clip, _words_near(project), True, True)
        assert third == first
        assert dumped_calls == 0


def test_outside_ramps_word_edit_inside_ramp_window_misses_and_updates(tmp_path: Path) -> None:
    words = [TranscriptWord(text="edge", start=49.8, end=50.1)]
    project = _ramp_project(tmp_path, words=words)
    clip = project.clips[1]

    with batch_scope():
        before = outside_ramps_encoded(clip, _words_near(project), False, True)
        assert before is not None
        assert "edge" in before[1]

        project.transcripts[0].words[0].text = "updated_edge"
        after = outside_ramps_encoded(clip, _words_near(project), False, True)
        assert after is not None
        assert after != before
        assert "updated_edge" in after[1]

        expected = verdict_cache_inputs._outside_ramps(clip, _words_near(project), False, True)
        assert after == (repr(expected), verdict_cache_inputs._dumps(expected))


@pytest.mark.parametrize(
    "words",
    [
        pytest.param([], id="empty_transcript"),
        pytest.param([TranscriptWord(text="near", start=25.0, end=25.2)], id="overlapping_word"),
    ],
)
def test_outside_ramps_none_and_transcript_transitions(
    tmp_path: Path, words: list[TranscriptWord]
) -> None:
    project = _ramp_project(tmp_path, words=None)
    clip = project.clips[1]

    with batch_scope():
        none_first = outside_ramps_encoded(clip, _words_near(project), True, False)
        assert none_first is not None
        assert outside_ramps_encoded(clip, _words_near(project), True, False) == none_first

        # None -> Transcript transition must miss even if Transcript has no words in the window.
        project.transcripts = [Transcript(track_id="host", words=words)]
        with_tr = outside_ramps_encoded(clip, _words_near(project), True, False)
        assert with_tr is not None
        assert with_tr != none_first
        expected_tr = verdict_cache_inputs._outside_ramps(clip, _words_near(project), True, False)
        assert with_tr == (repr(expected_tr), verdict_cache_inputs._dumps(expected_tr))

        # Subsequent call with Transcript hits O(1).
        assert outside_ramps_encoded(clip, _words_near(project), True, False) == with_tr

        # Transcript -> None transition must also miss and revert.
        project.transcripts = []
        back_to_none = outside_ramps_encoded(clip, _words_near(project), True, False)
        assert back_to_none == none_first


def test_outside_ramps_supports_custom_near_without_index_for(tmp_path: Path) -> None:
    project = _ramp_project(tmp_path, words=None)
    clip = project.clips[1]
    word_dict = {"text": "stable", "start": 25.0, "end": 25.2}
    calls: list[tuple[Any, ...]] = []
    current: list[dict[str, Any]] | None = [word_dict]

    def custom_near(*args: Any) -> list[dict[str, Any]] | None:
        calls.append(args)
        return current

    with batch_scope():
        first = outside_ramps_encoded(clip, custom_near, True, False)
        assert first is not None
        assert len(calls) == 1

        # Same dict identity returns cached output via _same_found fallback.
        second = outside_ramps_encoded(clip, custom_near, True, False)
        assert second == first
        assert len(calls) == 2

        # Different dict object misses and updates output.
        current = [{"text": "changed", "start": 25.0, "end": 25.2}]
        third = outside_ramps_encoded(clip, custom_near, True, False)
        assert third != first
        assert third is not None and "changed" in third[1]


def test_outside_ramps_discriminates_int_float_and_bool_on_mock_clips() -> None:
    def mock_clip(
        *,
        source_start: Any = 10.0,
        fade_in_ms: Any = 50,
        source_end: Any = 20.0,
        fade_out_ms: Any = 50,
        gain_db: Any = 0.0,
    ) -> Any:
        return SimpleNamespace(
            track_id="host",
            source_id=None,
            source_start=source_start,
            fade_in_ms=fade_in_ms,
            join_in_mode=ClipJoinMode.FADE,
            fade_in_curve=FadeCurve.LINEAR,
            source_end=source_end,
            fade_out_ms=fade_out_ms,
            fade_out_curve=FadeCurve.LINEAR,
            gain_db=gain_db,
        )

    def near(*_args: Any) -> list[Any]:
        return []

    variants = [
        mock_clip(source_start=1, fade_in_ms=1, source_end=1, fade_out_ms=1, gain_db=1),
        mock_clip(source_start=1.0, fade_in_ms=1, source_end=1.0, fade_out_ms=1, gain_db=1.0),
        mock_clip(
            source_start=True, fade_in_ms=True, source_end=True, fade_out_ms=True, gain_db=True
        ),
        mock_clip(source_start=0, fade_in_ms=1, source_end=0, fade_out_ms=1, gain_db=0),
        mock_clip(source_start=0.0, fade_in_ms=1, source_end=0.0, fade_out_ms=1, gain_db=0.0),
        mock_clip(source_start=False, fade_in_ms=1, source_end=False, fade_out_ms=1, gain_db=False),
    ]
    with batch_scope():
        results = [outside_ramps_encoded(clip, near, True, True) for clip in variants]
        expected = [
            (
                repr(verdict_cache_inputs._outside_ramps(clip, near, True, True)),
                verdict_cache_inputs._dumps(
                    verdict_cache_inputs._outside_ramps(clip, near, True, True)
                ),
            )
            for clip in variants
        ]
        assert results == expected
        assert len({res[1] for res in results if res is not None}) == len(variants)
        assert (
            outside_ramps_encoded(mock_clip(fade_in_ms=0, fade_out_ms=0), near, True, True) is None
        )


def test_outside_ramps_word_removal_reuses_surviving_word_dumps_across_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    words = [
        TranscriptWord(text="cut_me", start=5.0, end=5.3),
        TranscriptWord(text="ramp_in_word", start=25.0, end=25.2),
        TranscriptWord(text="ramp_out_word", start=49.9, end=50.1),
    ]
    project = _ramp_project(tmp_path, words=words)
    clip = project.clips[1]

    dump_calls = 0
    real_dump = TranscriptWord.model_dump

    def counting_dump(self: TranscriptWord, *args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal dump_calls
        dump_calls += 1
        return real_dump(self, *args, **kwargs)

    outside_calls = 0
    real_outside = verdict_cache_inputs._outside_ramps

    def counting_outside(c: Any, near: Any, opens: bool, closes: bool) -> Any:
        nonlocal outside_calls
        outside_calls += 1
        return real_outside(c, near, opens, closes)

    monkeypatch.setattr(TranscriptWord, "model_dump", counting_dump)
    monkeypatch.setattr(verdict_cache_inputs, "_outside_ramps", counting_outside)

    with batch_scope():
        first_near = _words_near(project)
        first = outside_ramps_encoded(clip, first_near, True, True)
        assert first is not None
        assert dump_calls == 2
        assert outside_calls == 1
        first_idx = first_near.index_for("host", None)
        assert first_idx is not None
        first_in_dump = first_idx.dumped_overlapping(24.0, 26.0)[0]

        # Removing an earlier word bumps words_revision (rebuilding _WordIndex) without
        # bumping word_attr_revision, so vc_word_dumps preserves dict object identity.
        del project.transcripts[0].words[0]
        dump_calls = 0
        outside_calls = 0

        second_near = _words_near(project)
        second = outside_ramps_encoded(clip, second_near, True, True)
        assert second == first
        assert dump_calls == 0
        assert outside_calls == 0

        second_idx = second_near.index_for("host", None)
        assert second_idx is not None and second_idx is not first_idx
        assert second_idx.dumped_overlapping(24.0, 26.0)[0] is first_in_dump

        # O(1) guard is refreshed to second_idx on the next call.
        assert outside_ramps_encoded(clip, _words_near(project), True, True) == first
        assert dump_calls == 0
        assert outside_calls == 0


@pytest.mark.parametrize("mutation", ["text", "retime"])
def test_outside_ramps_in_place_word_mutation_invalidates_vc_word_dumps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    words = [TranscriptWord(text="edge_word", start=25.0, end=25.2)]
    project = _ramp_project(tmp_path, words=words)
    clip = project.clips[1]
    target_word = project.transcripts[0].words[0]
    word_id = id(target_word)

    dump_calls = 0
    real_dump = TranscriptWord.model_dump

    def counting_dump(self: TranscriptWord, *args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal dump_calls
        dump_calls += 1
        return real_dump(self, *args, **kwargs)

    monkeypatch.setattr(TranscriptWord, "model_dump", counting_dump)

    with batch_scope():
        near1 = _words_near(project)
        before = outside_ramps_encoded(clip, near1, True, False)
        assert before is not None
        assert dump_calls == 1
        idx1 = near1.index_for("host", None)
        assert idx1 is not None
        old_dump = idx1.dumped_overlapping(24.0, 26.0)[0]

        if mutation == "text":
            target_word.text = "mutated_edge"
        else:
            target_word.retime(25.05, 25.25)
        assert id(target_word) == word_id

        dump_calls = 0
        near2 = _words_near(project)
        after = outside_ramps_encoded(clip, near2, True, False)
        assert after is not None
        assert after != before
        assert dump_calls == 1
        idx2 = near2.index_for("host", None)
        assert idx2 is not None
        new_dump = idx2.dumped_overlapping(24.0, 26.0)[0]
        assert new_dump is not old_dump
        expected = verdict_cache_inputs._outside_ramps(clip, _words_near(project), True, False)
        assert after == (repr(expected), verdict_cache_inputs._dumps(expected))


# --- _wav_window_header / _wav_window_eligible --------------------------------------------------


def test_wav_window_header_opens_once_in_batch_and_invalidates_on_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = _write_pcm_wav(tmp_path / "host.wav", 90.0)
    opens: list[Path] = []
    real_open = windowed_source_cache.open_wav

    def counting_open(path: Path) -> Any:
        opens.append(path)
        return real_open(path)

    monkeypatch.setattr(windowed_source_cache, "open_wav", counting_open)

    with batch_scope():
        for offset in (10.0, 20.0, 30.0, 40.0, 50.0):
            assert _wav_window_eligible(wav, offset, offset + 1.0) is True
        assert _wav_window_header(wav) == (SR, 1, 2, 90 * SR, "NONE")
        assert opens == [wav]

        # Rewriting the file (size + mtime change) invalidates the header cache.
        _write_pcm_wav(wav, 30.0)
        assert _wav_window_eligible(wav, 10.0, 11.0) is False
        assert len(opens) == 2

    # Outside a batch scope, every call reads the WAV header directly.
    _write_pcm_wav(wav, 90.0)
    assert _wav_window_eligible(wav, 10.0, 11.0) is True
    assert _wav_window_eligible(wav, 20.0, 21.0) is True
    assert len(opens) == 4


def test_wav_window_eligible_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-WAV suffix skips open_wav.
    mp3 = tmp_path / "host.mp3"
    mp3.write_bytes(b"not-a-wav")
    assert _wav_window_eligible(mp3, 10.0, 11.0) is False

    # Missing file returns False both outside and inside batch_scope().
    missing = tmp_path / "missing.wav"
    assert _wav_window_eligible(missing, 10.0, 11.0) is False
    with batch_scope():
        assert _wav_window_eligible(missing, 10.0, 11.0) is False
        assert _wav_window_header(missing) is None

    # Corrupt WAV bytes return False and open only once inside batch_scope().
    corrupt = tmp_path / "corrupt.wav"
    corrupt.write_bytes(b"RIFFbadwavdata" * 16)
    opens = 0
    real_open = windowed_source_cache.open_wav

    def counting_open(path: Path) -> Any:
        nonlocal opens
        opens += 1
        return real_open(path)

    monkeypatch.setattr(windowed_source_cache, "open_wav", counting_open)
    with batch_scope():
        assert _wav_window_eligible(corrupt, 10.0, 11.0) is False
        assert _wav_window_eligible(corrupt, 20.0, 21.0) is False
    assert opens == 1

    # Short recording (<= MIN_WINDOWED_RECORDING_SEC) and wide window (>= MAX_WINDOWED_RECORDING_FRACTION).
    short_wav = _write_pcm_wav(tmp_path / "short.wav", MIN_WINDOWED_RECORDING_SEC)
    assert _wav_window_eligible(short_wav, 10.0, 11.0) is False

    stereo_24 = _write_pcm_wav(tmp_path / "stereo24.wav", 90.0, channels=2, sampwidth=3)
    assert _wav_window_eligible(stereo_24, 20.0, 21.0) is True
    max_span = 90.0 * MAX_WINDOWED_RECORDING_FRACTION - 2 * HELD_WINDOW_MARGIN_SEC
    assert _wav_window_eligible(stereo_24, 10.0, 10.0 + max_span - 0.1) is True
    assert _wav_window_eligible(stereo_24, 10.0, 10.0 + max_span) is False

    # Unsupported header fields (compressed, 3 channels, 8-bit, zero rate, zero frames).
    for bad_header in [
        (SR, 1, 2, 90 * SR, "ALAW"),
        (SR, 3, 2, 90 * SR, "NONE"),
        (SR, 1, 1, 90 * SR, "NONE"),
        (0, 1, 2, 90 * SR, "NONE"),
        (SR, 1, 2, 0, "NONE"),
    ]:

        def fake_header(_p: Path, h: tuple[int, int, int, int, str] = bad_header) -> Any:
            return h

        monkeypatch.setattr(windowed_source_cache, "_wav_window_header", fake_header)
        assert _wav_window_eligible(stereo_24, 20.0, 21.0) is False


# --- CutWordIndex._index_words ------------------------------------------------------------------


def _reference_cut_word_index(words: list[TranscriptWord], track_id: str) -> CutWordIndex:
    n = len(words)
    boundaries = tuple(
        sorted(
            (float(b), o)
            for i, w in enumerate(words)
            if not w.suppressed
            for o, b in ((2 * i, w.start), (2 * i + 1, w.end))
        )
    )
    retained = tuple(
        sorted(
            (float(b), float(w.start), float(w.end))
            for w in words
            if not w.suppressed
            for b in (w.start, w.end)
        )
    )
    original_starts = tuple(float(w.start) for w in words)
    order = sorted(range(n), key=lambda i: float(words[i].start))
    starts = tuple(float(words[i].start) for i in order)
    first_live = [
        min(
            (order[k] for k in range(pos, n) if words[order[k]].end > words[order[k]].start),
            default=n,
        )
        for pos in range(n)
    ]
    first_audible = [
        min(
            (
                order[k]
                for k in range(pos, n)
                if words[order[k]].end > words[order[k]].start and not words[order[k]].suppressed
            ),
            default=n,
        )
        for pos in range(n)
    ]
    live_spans = tuple(
        (float(w.start), float(w.end)) for w in words if not w.suppressed and w.end > w.start
    )
    bleed = tuple(
        (float(w.start), float(w.end))
        for w in words
        if w.audibility_status == "bleed"
        or (w.speaker_match_track and w.speaker_match_track != track_id)
    )
    return CutWordIndex(
        boundaries=boundaries,
        retained=retained,
        starts=starts,
        first_live=tuple(first_live),
        first_audible=tuple(first_audible),
        original_starts=original_starts,
        live_spans=live_spans,
        _bleed_spans=bleed,
    )


def _assert_cut_word_index_matches(actual: CutWordIndex, expected: CutWordIndex) -> None:
    assert actual.boundaries == expected.boundaries
    assert actual.retained == expected.retained
    assert actual.starts == expected.starts
    assert actual.first_live == expected.first_live
    assert actual.first_audible == expected.first_audible
    assert actual.original_starts == expected.original_starts
    assert actual.live_spans == expected.live_spans
    assert actual._bleed_spans == expected._bleed_spans
    assert actual.bleed_index == expected.bleed_index


def test_cut_word_index_matches_reference_across_sorted_unsorted_and_edge_words(
    tmp_path: Path,
) -> None:
    sorted_words = [
        TranscriptWord(text="z0", start=0.5, end=0.5),  # we == ws, unsuppressed
        TranscriptWord(text="a", start=1.0, end=1.3),
        TranscriptWord(
            text="sup_zero", start=1.4, end=1.4, suppressed=True
        ),  # we == ws, suppressed
        TranscriptWord(text="sup_live", start=1.6, end=1.9, suppressed=True),
        TranscriptWord(text="bleed_status", start=2.0, end=2.4, audibility_status="bleed"),
        TranscriptWord(text="bleed_speaker", start=2.6, end=2.9, speaker_match_track="guest"),
        TranscriptWord(text="own_speaker", start=3.0, end=3.4, speaker_match_track="host"),
        TranscriptWord(text="int_span", start=6, end=7),
        TranscriptWord(text="tail_sup", start=8.0, end=8.3, suppressed=True),
        TranscriptWord(text="tail_zero", start=9.0, end=9.0),
    ]
    unsorted_words = [
        sorted_words[4],
        sorted_words[0],
        sorted_words[6],
        sorted_words[2],
        sorted_words[7],
        sorted_words[1],
        sorted_words[5],
        sorted_words[3],
        sorted_words[9],
        sorted_words[8],
    ]
    tied_unsorted = [
        TranscriptWord(text="t2", start=2.0, end=2.3, suppressed=True),
        TranscriptWord(text="t1", start=1.0, end=1.2),
        TranscriptWord(text="t2b", start=2.0, end=2.5),
        TranscriptWord(text="t0", start=0.5, end=0.5),
        TranscriptWord(text="t1b", start=1.0, end=1.0, suppressed=True),
    ]
    project = EpisodeProject.create("cut_idx", str(tmp_path))

    for words in ([], sorted_words, unsorted_words, tied_unsorted):
        actual = CutWordIndex._index_words(words, "host")
        expected = _reference_cut_word_index(words, "host")
        _assert_cut_word_index_matches(actual, expected)
        for threshold in (0.0, 1.0, 1.5, 2.0, 3.5, 8.5, 9.5):
            assert actual.next_start(project, "host", threshold) == expected.next_start(
                project, "host", threshold
            )
            assert actual.next_start(
                project, "host", threshold, audible=True
            ) == expected.next_start(project, "host", threshold, audible=True)
