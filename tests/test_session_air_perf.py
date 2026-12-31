"""Parity and cost tests for SessionAir's grouping and word-span indexes (#7551).

The references here are the linear scans the indexes replaced: a group found by
scanning every group, a carried placement matched against every group, and a word
list walked in full for every placement.
"""

from __future__ import annotations

import os
import random
import time
import wave
from pathlib import Path

import pytest

from podcast_mcp.edits import session_air as session_air_module
from podcast_mcp.edits import session_air_index
from podcast_mcp.edits.pause_floor import peer_speech_indexes
from podcast_mcp.edits.session_air import SessionAir, _Recording
from podcast_mcp.engines.lane_window import Placement
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import subtract_intervals


def _media(root: Path, *names: str) -> Path:
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for name in names:
        with wave.open(str(raw / name), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 1600)
    return raw


def _track(track_id: str, media: str | None, duration: float = 30.0) -> Track:
    return Track(
        id=track_id,
        label=track_id,
        role=TrackRole.DIALOGUE,
        speaker=track_id,
        media=None if media is None else MediaAsset(path=media, duration_sec=duration),
    )


def _words(count: int, *, step: float = 1.0, shuffled: bool = False) -> list[TranscriptWord]:
    words = [
        TranscriptWord(text=f"w{i}", start=i * step + 0.1, end=i * step + 0.1 + step * 0.6)
        for i in range(count)
    ]
    if shuffled:
        random.Random(7).shuffle(words)
    return words


def _spans(air: SessionAir) -> list[tuple[float, float, str]]:
    return list(air.placed_word_spans())


def _naive_placed(air: SessionAir, *, audible: bool) -> list[tuple[float, float, str]]:
    """Every placement against every word, as the code did before the indexes."""
    out: list[tuple[float, float, str]] = []
    for recording in air._recordings.values():
        spans = recording.live_word_spans(audible=True) if audible else recording.spoken_spans()
        spans.sort(key=lambda span: span[0])
        for placement in recording.placements:
            excl = placement.excluded_word_spans if audible else ()
            for start, end in spans:
                if end <= placement.src_start or start >= placement.src_end:
                    continue
                clamped = (max(start, placement.src_start), min(end, placement.src_end))
                for lo, hi in subtract_intervals([clamped], excl) if excl else (clamped,):
                    out.append(
                        (placement.to_session(lo), placement.to_session(hi), placement.track_id)
                    )
    return out


def _linear_lane(
    lane: list[Placement], carried: list[Placement]
) -> tuple[list[list[Placement]], list[tuple[Placement, int]]]:
    """The lane's groups and carried pairs, found by scanning every group."""
    groups: list[list[Placement]] = []
    by_key: dict[tuple[str | None, Path | None], int] = {}
    for placement in lane:
        key = (placement.source_id, placement.media)
        found = by_key.get(key) if placement.media is not None else None
        if found is None:
            found = next(
                (
                    i
                    for i, held in enumerate(groups)
                    if placement.plays_with(held[0]) or placement == held[0]
                ),
                None,
            )
        if found is None:
            groups.append([])
            found = len(groups) - 1
        if placement.media is not None:
            by_key[key] = found
        groups[found].append(placement)
    pairs = [
        (p, i)
        for i, held in enumerate(groups)
        for p in carried
        if (
            p.source_id == held[0].source_id
            and held[0].media is not None
            and p.media == held[0].media
        )
        or p.plays_with(held[0])
        or p == held[0]
    ]
    return groups, sorted(pairs, key=lambda pair: pair[0].tl_start)


def _grouping(
    air: SessionAir, track_id: str
) -> tuple[list[list[Placement]], list[tuple[Placement, int]]]:
    indexed = [rec for (tid, _), rec in air._recordings.items() if tid == track_id]
    order = {id(rec): i for i, rec in enumerate(indexed)}
    return (
        [rec.placements for rec in indexed],
        [(p, order[id(rec)]) for p, rec in air._lanes.get(track_id, [])],
    )


def _patched(
    monkeypatch: pytest.MonkeyPatch,
    lanes: dict[str, list[Placement]],
    carried: dict[str, list[Placement]] | None = None,
) -> None:
    monkeypatch.setattr(session_air_module, "lane_placements", lambda _p, track: lanes[track.id])
    monkeypatch.setattr(
        session_air_module,
        "carried_placements",
        lambda _p, track: (carried or lanes)[track.id],
    )


def _project(tmp_path: Path, tracks: list[Track]) -> EpisodeProject:
    project = EpisodeProject.create("air", str(tmp_path))
    project.tracks = tracks
    return project


def test_grouping_and_carried_ties_match_linear_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _media(tmp_path, "host.wav", "other.wav")
    link = raw / "host_link.wav"
    os.symlink(raw / "host.wav", link)
    host, other, alias = raw / "host.wav", raw / "other.wav", link
    nomedia = Placement("a", None, None, 0.0, 2.0, 0.0)
    lane = [
        Placement("a", None, host, 0.0, 4.0, 0.0),
        nomedia,
        Placement("a", None, alias, 10.0, 12.0, 10.0),  # same recording, other path
        Placement("a", "s1", host, 4.0, 6.0, 4.0),  # other source: own group
        Placement("a", "s1", alias, 20.0, 22.0, 20.0),
        Placement("a", None, other, 6.0, 8.0, 6.0),
        Placement("a", None, None, 2.0, 3.0, 2.0),
        nomedia,  # a duplicate of a placement with no media joins its group
        Placement("a", None, host, 30.0, 31.0, 30.0),
    ]
    carried = [
        Placement("a", None, alias, 30.0, 31.0, 30.0),  # tie on tl_start across groups
        Placement("a", None, host, 30.0, 32.0, 30.0),
        Placement("a", "s1", alias, 30.0, 31.5, 30.0),
        Placement("a", None, other, 30.0, 33.0, 30.0),
        nomedia,
        Placement("a", None, None, 2.0, 3.0, 2.0),
        Placement("a", None, None, 2.0, 3.5, 2.0),  # matches no group
        Placement("a", "unknown", host, 0.0, 1.0, 0.0),  # matches no group
        Placement("a", None, host, 0.0, 1.0, 0.0),
    ]
    _patched(monkeypatch, {"a": lane}, {"a": carried})
    air = SessionAir(_project(tmp_path, [_track("a", None)]))
    expected_groups, expected_lane = _linear_lane(lane, carried)
    groups, lane_pairs = _grouping(air, "a")
    assert groups == expected_groups
    assert lane_pairs == expected_lane
    assert len(groups) == 5


def test_recording_groups_found_by_lookup_not_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    placements = [Placement("a", None, None, i * 2.0, i * 2.0 + 1.0, i * 2.0) for i in range(2000)]
    _patched(monkeypatch, {"a": placements})
    calls = 0
    real = Placement.plays_with

    def counting(self: Placement, other: Placement) -> bool:
        nonlocal calls
        calls += 1
        return real(self, other)

    monkeypatch.setattr(Placement, "plays_with", counting)
    air = SessionAir(_project(tmp_path, [_track("a", None)]))
    assert len(air._recordings) == 2000
    assert len(air._lanes["a"]) == 2000
    assert calls == 0


@pytest.mark.parametrize("shuffled", [False, True])
def test_many_unlinked_clips_share_four_transcripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shuffled: bool
) -> None:
    ids = ["a", "b", "c", "d"]
    project = _project(tmp_path, [_track(i, None) for i in ids])
    project.transcripts = [
        Transcript(track_id=i, words=_words(1800, shuffled=shuffled)) for i in ids
    ]
    lanes = {
        i: [
            Placement(i, None, None, n * 2.0 + k * 0.01, n * 2.0 + k * 0.01 + 1.5, n * 2.0, scale=s)
            for n in range(900)
            for k, s in [(0, 1.0 if n % 2 else 1.25)]
        ]
        for i in ids
    }
    # A placement with a mute region, to carry an excluded span.
    lanes["a"][3] = Placement(
        "a", None, None, 6.0, 8.0, 6.0, excluded_word_spans=((6.5, 6.9), (7.2, 7.3))
    )
    _patched(monkeypatch, lanes)
    builds = 0
    real_init = session_air_index.IndexedSpans.__init__

    def counting(
        self: session_air_index.IndexedSpans, spans: list[tuple[float, float]], *, sort: bool
    ) -> None:
        nonlocal builds
        builds += 1
        real_init(self, spans, sort=sort)

    air = SessionAir(project)
    assert len(air._recordings) == 3600
    monkeypatch.setattr(session_air_index.IndexedSpans, "__init__", counting)
    got = _spans(air)
    assert builds == 4
    assert got == _naive_placed(air, audible=True)
    assert len(got) > 3600
    assert any(hi - lo < 0.6 for lo, hi, _ in got)
    builds = 0
    calibration = list(air._placed_word_spans(audible=False))
    assert builds == 4
    assert calibration == _naive_placed(air, audible=False)
    # Callers that build on the spans agree with the spans.
    peers = peer_speech_indexes(project)
    assert set(peers) == set(ids)
    assert peers["a"].overlaps(10.0, 10.2) == any(
        track != "a" and lo < 10.2 and hi > 10.0 for lo, hi, track in got
    )


def test_placed_word_spans_respect_suppressed_ignored_and_zero_length(tmp_path: Path) -> None:
    _media(tmp_path, "a.wav")
    project = _project(tmp_path, [_track("a", "raw/a.wav")])
    project.clips = [
        Clip(
            id="c1",
            track_id="a",
            source_start=0.0,
            source_end=12.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=2.0, end_s=3.5)],
            timing=ClipTiming(steps=[TimingStep(at=6.0, delta_sec=1.0)]),
        ),
        Clip(id="c2", track_id="a", source_start=2.0, source_end=5.0, timeline_start=20.0),
    ]
    words = _words(12)
    words[2].suppressed = True
    words[3].ignored = True
    words[4] = TranscriptWord(text="zero", start=4.2, end=4.2)
    project.transcripts = [Transcript(track_id="a", words=words)]
    air = SessionAir(project)
    got = _spans(air)
    assert got == _naive_placed(air, audible=True)
    assert got
    assert not any(abs(hi - lo) < 1e-12 for lo, hi, _ in got)


def test_symlink_alias_and_source_clips_share_recordings(tmp_path: Path) -> None:
    raw = _media(tmp_path, "host.wav", "guest.wav")
    os.symlink(raw / "host.wav", raw / "host_link.wav")
    project = _project(tmp_path, [_track("host", "raw/host.wav"), _track("guest", "raw/guest.wav")])
    project.sources = [SourceRecording(id="alias", path="raw/host_link.wav", duration_sec=30.0)]
    project.clips = [
        Clip(id="h1", track_id="host", source_start=0.0, source_end=8.0, timeline_start=0.0),
        Clip(
            id="g1",
            track_id="guest",
            source_id="alias",
            source_start=2.0,
            source_end=6.0,
            timeline_start=1.0,
        ),
        Clip(
            id="g2",
            track_id="guest",
            source_id="alias",
            source_start=10.0,
            source_end=12.0,
            timeline_start=14.0,
        ),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=_words(20)),
        Transcript(track_id="guest", words=_words(5)),
    ]
    air = SessionAir(project)
    # The guest's alias clips are the host's recording, read with the host's transcript.
    assert air.transcript_of("guest", "alias", raw / "host_link.wav") is project.transcripts[0]
    got = _spans(air)
    assert got == _naive_placed(air, audible=True)
    assert {track for *_, track in got} == {"host", "guest"}
    assert sorted(set(got)) == sorted(set(_naive_placed(SessionAir(project), audible=True)))


def test_transcript_ambiguity_still_raises_and_is_not_cached(tmp_path: Path) -> None:
    raw = _media(tmp_path, "room.wav", "x.wav")
    os.symlink(raw / "room.wav", raw / "room_link.wav")
    project = _project(
        tmp_path,
        [_track("a", "raw/room.wav"), _track("b", "raw/room_link.wav"), _track("c", "raw/x.wav")],
    )
    project.transcripts = [Transcript(track_id="a", words=_words(3))]
    air = SessionAir(project)
    for _ in range(2):
        with pytest.raises(CodedValueError) as caught:
            air.transcript_of("c", "src", raw / "room.wav")
        assert caught.value.code == "transcript_source_ambiguous"
    assert air.transcript_of("c", "src", raw / "x.wav") is None
    assert air.transcript_of("a", None, None) is project.transcripts[0]


def test_primary_media_resolved_once_per_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _media(tmp_path, "a.wav", "b.wav")
    project = _project(tmp_path, [_track("a", "raw/a.wav"), _track("b", "raw/b.wav")])
    project.sources = [SourceRecording(id="s", path="raw/b.wav", duration_sec=30.0)]
    project.clips = [
        Clip(
            id=f"c{i}",
            track_id="a",
            source_id="s",
            source_start=float(i),
            source_end=i + 0.5,
            timeline_start=float(i),
        )
        for i in range(200)
    ]
    project.transcripts = [Transcript(track_id="b", words=_words(300))]
    calls: list[str] = []
    real = session_air_module.primary_media

    def counting(proj: EpisodeProject, track: Track) -> Path | None:
        calls.append(track.id)
        return real(proj, track)

    monkeypatch.setattr(session_air_module, "primary_media", counting)
    air = SessionAir(project)
    got = _spans(air)
    assert got
    assert air._origin_track(raw / "a.wav") == "a"
    assert air._origin_track(raw / "b.wav") == "b"
    assert air.recording_cache(raw / "b.wav") is None
    assert sorted(calls) == ["a", "b"]


def test_indexed_spans_window_keeps_order_and_never_misses() -> None:
    spans = [(5.0, 6.0), (1.0, 20.0), (2.0, 3.0), (30.0, 31.0)]
    unsorted = session_air_index.IndexedSpans(list(spans), sort=False)
    assert not unsorted.ordered
    assert list(unsorted.window(10.0, 12.0)) == spans  # order untouched, every span offered
    ordered = session_air_index.IndexedSpans(list(spans), sort=True)
    assert ordered.spans == sorted(spans)
    window = list(ordered.window(10.0, 12.0))
    assert (1.0, 20.0) in window
    assert (30.0, 31.0) not in window
    assert (2.0, 3.0) not in window or (1.0, 20.0) in window


def _naive_pause(air: SessionAir, lo: float, hi: float) -> list[tuple[str, float, float]]:
    out: list[tuple[str, float, float]] = []
    dt = session_air_module.LEVEL_FRAME_SEC
    for tid in air._lanes:
        for placement, recording in air._lane_overlapping(tid, lo - dt, hi + dt):
            for a, b in recording.live_word_spans():
                if a >= placement.src_end or b <= placement.src_start:
                    continue
                voice = recording.voice_anchors(a, b)  # no decode here: the placement's edges
                assert voice.onset is None and voice.release is None
                start = placement.to_session(placement.src_start)
                end = placement.to_session(placement.src_end)
                if start < hi and end > lo:
                    out.append((placement.track_id, start, end))
    return out


@pytest.mark.parametrize("shuffled", [False, True])
def test_pause_observation_geometric_matches_full_word_scan(tmp_path: Path, shuffled: bool) -> None:
    _media(tmp_path, "a.wav", "b.wav")
    project = _project(tmp_path, [_track("a", "raw/a.wav", 600.0), _track("b", "raw/b.wav", 600.0)])
    project.clips = [
        Clip(
            id=f"{t}{n}",
            track_id=t,
            source_start=n * 10.0,
            source_end=n * 10.0 + 8.0,
            timeline_start=n * 12.0,
        )
        for t in "ab"
        for n in range(40)
    ]
    project.transcripts = [
        Transcript(track_id=t, words=_words(400, shuffled=shuffled)) for t in "ab"
    ]
    air = SessionAir(project)
    for lo, hi in [
        (0.0, 3.0),
        (11.5, 12.6),
        (100.0, 100.4),
        (250.0, 300.0),
        (470.0, 479.0),
        (900, 901),
    ]:
        got = air.pause_observation(lo, hi, acoustic=False)
        assert [(a.track_id, a.lo, a.hi) for a in got.activity] == _naive_pause(air, lo, hi)
    assert any(air.pause_observation(0.0, 3.0, acoustic=False).activity)


def test_three_hour_four_track_session_air_stays_linear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = ["t0", "t1", "t2", "t3"]
    _media(tmp_path, *[f"{i}.wav" for i in ids])
    project = _project(tmp_path, [_track(i, f"raw/{i}.wav", 10800.0) for i in ids])
    project.clips = [
        Clip(
            id=f"{i}-c{n}",
            track_id=i,
            source_start=n * 12.0,
            source_end=n * 12.0 + 11.0,
            timeline_start=n * 12.0,
        )
        for i in ids
        for n in range(900)
    ]
    project.transcripts = [Transcript(track_id=i, words=_words(7200, step=1.5)) for i in ids]
    primaries = 0
    real = session_air_module.primary_media

    def counting(proj: EpisodeProject, track: Track) -> Path | None:
        nonlocal primaries
        primaries += 1
        return real(proj, track)

    monkeypatch.setattr(session_air_module, "primary_media", counting)
    started = time.perf_counter()
    air = SessionAir(project)
    spans = _spans(air)
    peer_speech_indexes(project)
    assert time.perf_counter() - started < 20.0
    assert len(spans) > 4 * 7000
    assert primaries <= 2 * len(ids)
    assert all(isinstance(rec, _Recording) for rec in air._recordings.values())
