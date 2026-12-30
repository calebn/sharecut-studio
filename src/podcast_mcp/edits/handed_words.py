"""The words of a clip that plays on another lane than the one it was recorded on."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from podcast_mcp.engines.clip_origin import lane_player, origin_resolver
from podcast_mcp.engines.transcript_sync import (
    all_words,
    archive_unplayed_words,
    set_all_words,
    words_come_back,
)
from podcast_mcp.models import Clip, EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.tracks import wordless_tracks


def _add_missing(own: Transcript, said: Transcript) -> None:
    """Give *own* the words of *said* that were said where it has none.

    Two people split from one recording leave their words one after the other.
    """
    has = all_words(own)
    new = [
        (word, cut)
        for word, cut in all_words(said)
        if not any(w.start <= (word.start + word.end) / 2.0 <= w.end for w, _ in has)
    ]
    if new:
        set_all_words(own, sorted([*has, *new], key=lambda entry: entry[0].start))


def _give(
    project: EpisodeProject, said: Transcript, lane: str, source_id: str | None
) -> tuple[str, str | None]:
    copy = said.model_copy(deep=True, update={"track_id": lane, "source_id": source_id})
    own = next((t for t in project.transcripts if t.key == copy.key), None)
    if own is None:
        project.transcripts.append(copy)
    else:
        _add_missing(own, copy)
    return copy.key


def _make_room(
    project: EpisodeProject, own: Transcript, said: Transcript, clip: Clip, leaving: Collection[str]
) -> None:
    """Drop the words of *own* that *said* has too under *clip*, unless a clip that stays reads them."""
    reads = lane_player(project)
    read = [
        (c.source_start, c.source_end)
        for c in project.clips
        if c.source_id == clip.source_id and c.id not in leaving and reads(c, own.track_id)
    ]

    others = [(word.start, word.end) for word, _ in all_words(said)]

    def goes(word: TranscriptWord) -> bool:
        at = (word.start + word.end) / 2.0
        under = clip.source_start <= at <= clip.source_end
        if not under or any(start <= at <= end for start, end in read):
            return False
        return any(start < word.end and word.start < end for start, end in others)

    set_all_words(own, [entry for entry in all_words(own) if not goes(entry[0])])


def _take_along(
    project: EpisodeProject,
    clip: Clip,
    lane: str,
    before: Mapping[tuple[str, str | None], Transcript],
    leaving: Collection[str],
) -> set[tuple[str, str | None]]:
    """Copy the words a clip was handed where it sits to *lane*, where it goes.

    Lanes that were handed the words of one recording each have their own copy, with their own
    corrections and mutes, so the clip's version replaces what *lane* has there and doesn't play.
    *before* has the words as they were before any of the *leaving* clips moved. Returns the
    transcripts of both.
    """
    said = before.get((clip.track_id, clip.source_id))
    if said is None or lane == clip.track_id or lane in wordless_tracks(project):
        return set()
    source_id = said.source_id
    made_on = origin_resolver(project)(clip)
    if made_on != clip.track_id and project.transcript_for_source(made_on, clip.source_id):
        return set()  # it reads the lane it was recorded on, wherever it goes
    if any(None in project.equivalent_source_ids(t, clip.source_id) for t in (clip.track_id, lane)):
        return set()  # it leaves that lane, or comes back to it
    own = next((t for t in project.transcripts if t.key == (lane, source_id)), None)
    if own is not None:
        _make_room(project, own, said, clip, leaving)
    return {said.key, _give(project, said, lane, source_id)}


@contextmanager
def words_follow_moves(
    project: EpisodeProject, moves: Sequence[Mapping[str, Any]], joined: set[str]
) -> Iterator[None]:
    """Move clips to other lanes with the words they have. *joined* are the lanes that get one."""
    clips = {clip.id: clip for clip in project.clips}
    lanes = {str(move["clip_id"]): str(move["track_id"]) for move in moves}
    leaving = {clip_id for clip_id, lane in lanes.items() if clips[clip_id].track_id != lane}
    taken: set[tuple[str, str | None]] = set()
    if leaving:
        left = {(clips[clip_id].track_id, clips[clip_id].source_id) for clip_id in leaving}
        copies = Counter(t.source_id for t in project.transcripts if t.source_id is not None)
        before = {
            t.key: t.model_copy(deep=True)
            for t in project.transcripts
            if t.source_id is not None and t.key in left and copies[t.source_id] > 1
        }
        if before:
            for clip_id, lane in lanes.items():
                taken |= _take_along(project, clips[clip_id], lane, before, leaving)
    with words_come_back(project, joined):
        yield
    if taken:
        archive_unplayed_words(project, taken)
        played = {(clip.track_id, clip.source_id) for clip in project.clips}
        for transcript in project.transcripts:
            if transcript.key in taken - played:
                set_all_words(transcript, [(word, True) for word, _ in all_words(transcript)])


def hand_words_on(project: EpisodeProject, track_id: str) -> set[tuple[str, str | None]]:
    """Copy the words of *track_id* to each other lane that plays a clip recorded on it.

    Returns the transcripts that got some. They may hold words that no clip there plays.
    """
    made_on = origin_resolver(project)
    plays = lane_player(project, made_on)
    away = {
        (clip.track_id, clip.source_id)
        for clip in project.clips
        if clip.track_id != track_id
        and clip.source_id is not None
        and (made_on(clip) == track_id or plays(clip, track_id))
    }
    handed: set[tuple[str, str | None]] = set()
    for lane, source_id in sorted(away):
        said = project.transcript_for_source(track_id, source_id)
        if said is None:
            continue
        handed.add(_give(project, said, lane, source_id))
    return handed
