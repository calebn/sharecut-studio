"""A pass over an episode's words finds out once which recording each clip plays."""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.program_direct import _turns
from podcast_mcp.edits.transcript_search import combined_transcript_dict, search_transcript
from podcast_mcp.engines import clip_origin, session_timeline
from podcast_mcp.engines.clip_origin import origin_track_id_for_clip
from podcast_mcp.engines.frozen_lookup import FrozenLookups
from podcast_mcp.engines.off_record import heard_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline, SourceSec
from podcast_mcp.export.heard_runs import heard_word_runs, turns_play_in_pieces
from podcast_mcp.export.transcript import (
    readable_transcript_entries,
    timeline_utterances,
    utterances_to_srt,
)
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.services.media._video_export_pieces import CaptionWords
from podcast_mcp.services.media.video_reframe import _timeline_caption_words
from transcript_word_helpers import map_seated as map_transcript_utterances_to_timeline
from word_show_fixtures import random_word_show

Pass = Callable[[EpisodeProject], object]

PASSES: dict[str, Pass] = {
    "captions": _timeline_caption_words,
    "heard words": heard_word_runs,
    "subtitles": utterances_to_srt,
    "utterances": lambda p: timeline_utterances(p, load_defaults()),
    "a part": lambda p: timeline_utterances(p, load_defaults(), (3.0, 21.0)),
    "reading copy": readable_transcript_entries,
    "director": lambda p: _turns(SessionTimeline(p, frozen=True), p, 0.0, 1e9),
    "search": lambda p: search_transcript(p, "ann1", defaults=load_defaults()),
}


def _transcript_view(project: EpisodeProject) -> object:
    return map_transcript_utterances_to_timeline(project, combined_transcript_dict(project))


def _ask_for_each_clip(patch: pytest.MonkeyPatch) -> None:
    """Forget everything between two clips, as when each one built a resolver of its own."""

    def resolver(project: EpisodeProject) -> Callable[[Clip], str]:
        return lambda clip: origin_track_id_for_clip(project, clip)

    def player(project: EpisodeProject, _origin: object = None) -> Callable[[Clip, str], bool]:
        def plays(clip: Clip, track_id: str) -> bool:
            return origin_track_id_for_clip(project, clip) == track_id or any(
                clip.source_id is not None
                and tr.track_id == track_id
                and tr.source_id == clip.source_id
                for tr in project.transcripts
            )

        return plays

    keep_nothing = FrozenLookups.__init__
    patch.setattr(
        FrozenLookups, "__init__", lambda self, *, frozen: keep_nothing(self, frozen=False)
    )
    patch.setattr(session_timeline, "origin_resolver", resolver)
    patch.setattr(session_timeline, "lane_player", player)


@pytest.mark.parametrize("seed", range(12))
def test_a_pass_says_what_asking_for_each_clip_says(
    seed: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = random_word_show(seed, tmp_path, clips_per_recording=8)
    passes = {**PASSES, "view": _transcript_view, "out of order": turns_play_in_pieces}
    together = {name: run(project) for name, run in passes.items()}
    with monkeypatch.context() as patch:
        _ask_for_each_clip(patch)
        apart = {name: run(project) for name, run in passes.items()}
    assert together == apart
    assert together["captions"] and together["reading copy"]


def test_the_random_shows_cover_every_kind_of_track(tmp_path: Path) -> None:
    shows = [random_word_show(seed, tmp_path / str(seed)) for seed in range(12)]
    assert all(turns_play_in_pieces(show) for show in shows)
    whole = random_word_show(3, tmp_path / "whole", clips_per_recording=1)
    assert not turns_play_in_pieces(whole)
    assert {len(show.transcripts) for show in shows} >= {3, 4, 5}
    assert any({c.track_id for c in show.clips} < {t.id for t in show.tracks} for show in shows)


@pytest.mark.parametrize("name", PASSES)
def test_a_pass_builds_one_resolver(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = random_word_show(3, tmp_path)
    assert len(project.clips) > 40
    built = 0
    build = clip_origin.origin_resolver

    def counted(project: EpisodeProject) -> Callable[[Clip], str]:
        nonlocal built
        built += 1
        return build(project)

    for module in (clip_origin, session_timeline):
        monkeypatch.setattr(module, "origin_resolver", counted)
    PASSES[name](project)
    # Utterances first look for a repeated part, which is a pass of its own.
    assert built == (2 if name == "utterances" else 1)


@pytest.mark.parametrize("seed", range(4))
def test_a_clip_maps_alone_as_an_episode_of_only_that_clip_does(seed: int, tmp_path: Path) -> None:
    project = random_word_show(seed, tmp_path)
    words = [(w.start, w.end) for t in project.transcripts for w in t.words]
    clips = project.clips
    for clip in clips[::5]:
        project.clips = [clip]
        track_id = origin_track_id_for_clip(project, clip)
        alone = SessionTimeline(project)
        spelled = {clip.source_id}
        assert SessionTimeline.map_clip_word_spans(clip, words) == alone.map_placements_word_spans(
            track_id, spelled, words
        )
        for start, end in words[::20]:
            span = SourceSec(start), SourceSec(end)
            assert SessionTimeline.map_clip_source_span(
                clip, *span
            ) == alone.map_placements_source_span(track_id, spelled, *span)


def _words_of_one_piece(
    timeline: SessionTimeline, project: EpisodeProject, start: float, end: float
) -> list[tuple[str, float, float, str]]:
    """Every word mapped for this piece alone. The hashes of pieces that people have hold these."""
    rows = []
    for transcript in heard_transcripts(project):
        for word in transcript.words:
            if word.suppressed or word.ignored:
                continue
            for a, b in timeline.map_source_span(
                transcript.track_id, SourceSec(word.start), SourceSec(word.end)
            ):
                if b > start + 1e-9 and a < end - 1e-9:
                    low = round(max(0.0, a - start), 6)
                    high = round(min(end - start, b - start), 6)
                    if high > low + 1e-9:
                        rows.append((transcript.track_id, low, high, word.text))
    return sorted(rows)


@pytest.mark.parametrize("seed", range(8))
def test_a_piece_gets_the_words_that_it_got_from_a_look_of_its_own(
    seed: int, tmp_path: Path
) -> None:
    project = random_word_show(seed, tmp_path)
    timeline = SessionTimeline(project, frozen=True)
    words = CaptionWords(timeline, project)
    edges = [0.0, 7.3, 7.31, 30.0, 31.7, 75.5, 400.0, 500.0]
    word_edges = [float(row[1]) for row in words.in_piece(0.0, 400.0)[::9]]
    pieces = [*pairwise(edges), *((at, at + 5.0) for at in word_edges)]
    for start, end in pieces:
        assert words.in_piece(start, end) == _words_of_one_piece(timeline, project, start, end)
