"""Randomized parity and memo-invalidation tests for #7424 search, sync, and remap."""

from __future__ import annotations

import random
from copy import deepcopy

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_remap import (
    remap_chapters_for_cut,
    remap_comments_for_cut,
    remap_review_anchors_for_cuts,
)
from podcast_mcp.edits.transcript_search import (
    _places,
    phrase_matches,
    search_transcript,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.session_timeline import map_timeline_spans_over_clips, word_source_span
from podcast_mcp.engines.transcript_sync import (
    _archive_lost_words,
    _overlaps_sorted_intervals,
    _restore_transcript_words,
    timeline_removes_by_transcript,
)
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    ChapterMarker,
    Clip,
    CommentSourceAnchor,
    CommentTimeMention,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.words_revision import set_words


def _reference_places(forms: list[str], hidden: list[bool], asked: str) -> list[tuple[int, int]]:
    def asked_in(first: int, last: int) -> bool:
        return asked in " ".join(filter(None, forms[first : last + 1]))

    out: list[tuple[int, int]] = []
    after = 0
    for i in range(len(forms)):
        if i < after:
            continue
        for j in range(i, min(len(forms), i + 16)):
            if hidden[j]:
                break
            if asked_in(i, j):
                first = next(k for k in range(j, i - 1, -1) if asked_in(k, j))
                out.append((first, j))
                after = j + 1
                break
    return out


def test_places_fuzz_parity_200_cases() -> None:
    rng = random.Random(7424_01)
    tokens = [
        "",
        "",
        "a",
        "b",
        "c",
        "ab",
        "ba",
        "b a b",
        "a b a",
        "new",
        "new york",
        "york new york",
        " a",
        "b ",
        "  ",
        "foo",
        "bar",
    ]
    queries = ["a", "b", "ab", "a b", "b c", "new york", "foo bar", " b ", "a  b", ""]
    for _ in range(1000):
        n = rng.randint(0, 45)
        forms = [rng.choice(tokens) for _ in range(n)]
        hidden = [rng.random() < 0.15 for _ in range(n)]
        asked = rng.choice(queries)
        assert list(_places(forms, hidden, asked, False)) == _reference_places(forms, hidden, asked)

    # Explicit multi-word token shrink cases (#7424 review)
    assert list(_places(["a", "b a b"], [False, False], "a b", False)) == [(1, 1)]
    assert list(_places(["new", "york new york"], [False, False], "new york", False)) == [(1, 1)]


def test_places_span_16_boundary_with_empty_forms() -> None:
    # 15 empty strings between "a" (0) and "b" (16) -> span 16 >= 16 -> no match.
    forms_16 = ["a", *([""] * 15), "b"]
    hidden_16 = [False] * len(forms_16)
    assert list(_places(forms_16, hidden_16, "a b", False)) == []
    assert _reference_places(forms_16, hidden_16, "a b") == []

    # 14 empty strings between "a" (0) and "b" (15) -> span 15 < 16 -> matches (0, 15).
    forms_15 = ["a", *([""] * 14), "b"]
    hidden_15 = [False] * len(forms_15)
    assert list(_places(forms_15, hidden_15, "a b", False)) == [(0, 15)]

    # Distant match followed closely by valid match inside span < 16.
    forms_late = ["a", *([""] * 15), "b a", "b"]
    hidden_late = [False] * len(forms_late)
    assert list(_places(forms_late, hidden_late, "a b", False)) == _reference_places(
        forms_late, hidden_late, "a b"
    )


def test_transcript_search_and_phrase_memo_invalidation() -> None:
    defaults = load_defaults()
    p = EpisodeProject.create("memo", "/tmp/memo")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=20.0, timeline_start=0.0)
    ]
    tr = Transcript(
        track_id="host",
        words=[
            TranscriptWord(text="hello", start=0.0, end=0.4),
            TranscriptWord(text="world", start=0.5, end=0.9),
            TranscriptWord(text="coffee", start=1.0, end=1.4),
        ],
    )
    p.transcripts = [tr]

    assert [m.text for m in phrase_matches(p, "hello world")] == ["hello world"]
    assert any(m.text == "coffee" for m in search_transcript(p, "coffee", defaults=defaults))

    # In-place word text edit invalidates memos.
    tr.words[2].text = "espresso"
    assert [m.text for m in search_transcript(p, "coffee", defaults=defaults)] == []
    assert any(m.text == "espresso" for m in search_transcript(p, "espresso", defaults=defaults))

    # In-place suppression invalidates both phrase_matches and search_transcript memos.
    tr.words[1].suppressed = True
    assert phrase_matches(p, "hello world") == []
    assert any(m.text == "espresso" for m in search_transcript(p, "espresso", defaults=defaults))
    tr.words[2].suppressed = True
    assert search_transcript(p, "espresso", defaults=defaults) == []
    assert any(
        m.text == "espresso"
        for m in search_transcript(p, "espresso", include_suppressed=True, defaults=defaults)
    )

    # set_words replaces the word list and invalidates memos.
    set_words(
        tr,
        [
            TranscriptWord(text="fresh", start=0.0, end=0.4),
            TranscriptWord(text="roast", start=0.5, end=0.9),
        ],
    )
    assert [m.text for m in phrase_matches(p, "fresh roast")] == ["fresh roast"]
    assert search_transcript(p, "espresso", include_suppressed=True, defaults=defaults) == []

    # Non-fuzzy and unspaced search paths.
    set_words(
        tr,
        [
            TranscriptWord(text="Coffee", start=0.0, end=0.4),
            TranscriptWord(text="你好", start=0.5, end=0.9),
            TranscriptWord(text="世界", start=1.0, end=1.4),
        ],
    )
    assert search_transcript(p, "Coffee", fuzzy=False, defaults=defaults) == []
    assert [
        m.text
        for m in search_transcript(p, "你好世界", defaults=defaults)
        if m.word_start_index is not None
    ] == ["你好世界"]
    assert [m.text for m in phrase_matches(p, "你好世界")] == ["你好世界"]


def _reference_timeline_removes_by_transcript(
    project: EpisodeProject,
    clips: list[Clip],
    timeline_removes: list[tuple[float, float]],
) -> dict[tuple[str, str | None], list[tuple[float, float]]]:
    from podcast_mcp.engines.dragged_clips import RecordingTranscripts

    if not clips or not timeline_removes:
        return {}
    min_tl_start = min(start for start, _ in timeline_removes) + SPAN_EPS_S
    max_tl_end = max(end for _, end in timeline_removes) - SPAN_EPS_S
    if max_tl_end <= min_tl_start:
        return {}
    ranges: dict[tuple[str, str | None], list[tuple[float, float]]] = {}
    read = RecordingTranscripts(project)
    for clip in clips:
        if clip.timeline_end <= min_tl_start or clip.timeline_start >= max_tl_end:
            continue
        transcripts = read.of(clip)
        if not transcripts:
            continue
        for timeline_span in timeline_removes:
            tl_start, tl_end = timeline_span
            if (
                clip.timeline_end <= tl_start + SPAN_EPS_S
                or clip.timeline_start >= tl_end - SPAN_EPS_S
            ):
                continue
            spans = map_timeline_spans_over_clips([clip], [timeline_span], merge_gap=SPAN_EPS_S)
            for transcript in transcripts if spans else ():
                ranges.setdefault(transcript.key, []).extend(
                    (float(start), float(end)) for start, end in spans
                )
    return ranges


def test_timeline_removes_by_transcript_fuzz_parity() -> None:
    rng = random.Random(7424_02)
    for _ in range(80):
        p = EpisodeProject.create("sync-fuzz", "/tmp/sync-fuzz")
        p.sources = [SourceRecording(id="s2", path="raw/host_s2.wav", duration_sec=200.0)]
        p.timeline.tracks = [
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=200.0),
            ),
            Track(
                id="guest",
                label="Guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/guest.wav", duration_sec=200.0),
            ),
        ]
        p.transcripts = [
            Transcript(track_id="host", source_id=None, words=[]),
            Transcript(track_id="host", source_id="s2", words=[]),
            Transcript(track_id="guest", source_id=None, words=[]),
        ]
        clips: list[Clip] = []
        cursor = 0.0
        for idx in range(rng.randint(1, 20)):
            tid = "host" if idx % 2 == 0 else "guest"
            sid = "s2" if tid == "host" and rng.random() < 0.4 else None
            dur = rng.uniform(0.5, 6.0)
            src_s = rng.uniform(0.0, 50.0)
            clips.append(
                Clip(
                    id=f"c{idx}",
                    track_id=tid,
                    source_id=sid,
                    source_start=src_s,
                    source_end=src_s + dur,
                    timeline_start=cursor,
                )
            )
            cursor += dur + rng.uniform(0.0, 1.5)
        p.timeline.clips = clips

        removes: list[tuple[float, float]] = []
        for _ in range(rng.randint(1, 25)):
            a = rng.uniform(0.0, cursor + 2.0)
            kind = rng.random()
            if kind < 0.15:
                removes.append((a, a))
            elif kind < 0.25:
                removes.append((a + 0.5, a))
            elif kind < 0.35:
                removes.append((a, a + SPAN_EPS_S * 0.5))
            else:
                removes.append((a, a + rng.uniform(0.1, 8.0)))

        got = timeline_removes_by_transcript(p, clips, removes)
        expected = _reference_timeline_removes_by_transcript(p, clips, removes)
        assert list(got.items()) == list(expected.items())


def test_overlaps_sorted_intervals_and_archive_restore_boundaries() -> None:
    intervals = [(1.0, 2.0), (4.0, 5.0), (7.0, 8.0)]
    assert not _overlaps_sorted_intervals(0.0, 1.0, intervals)  # w_end == lo
    assert not _overlaps_sorted_intervals(2.0, 3.0, intervals)  # w_start == hi
    assert not _overlaps_sorted_intervals(2.0, 4.0, intervals)  # touches both sides
    assert not _overlaps_sorted_intervals(8.0, 9.0, intervals)  # past end
    assert not _overlaps_sorted_intervals(1.0, 2.0, [])
    assert _overlaps_sorted_intervals(1.5, 2.5, intervals)
    assert _overlaps_sorted_intervals(4.0, 5.0, [(4.0, 5.0)])

    words = [TranscriptWord(text=f"w{i}", start=float(i), end=float(i) + 0.8) for i in range(12)]
    tr = Transcript(track_id="host", words=list(words))
    before = [(0.0, 12.0)]
    after = [(0.0, 2.0), (5.0, 7.0), (9.0, 12.0)]
    _archive_lost_words(tr, before, after)
    archived_texts = [entry.word.text for entry in tr.archived_words]
    assert archived_texts == ["w2", "w3", "w4", "w7", "w8"]
    assert [w.text for w in tr.words] == ["w0", "w1", "w5", "w6", "w9", "w10", "w11"]

    # Boundary word touching restored span at exact edge is NOT restored; overlapping word IS.
    tr.archived_words.append(
        ArchivedTranscriptWord(ordinal=99, word=TranscriptWord(text="edge", start=7.0, end=8.0))
    )
    _restore_transcript_words(tr, after, [(0.0, 2.0), (5.0, 8.0), (9.0, 12.0)])
    assert any(w.text == "edge" for w in tr.words)
    assert all(entry.word.text != "edge" for entry in tr.archived_words)
    # Words still in unplayed [2, 5) remain archived.
    assert [entry.word.text for entry in tr.archived_words] == ["w2", "w3", "w4", "w8"]
    # Sanity check word_source_span invariant on archived boundary word.
    assert word_source_span(2.0, 2.8) == (2.0, 2.8)


def _reference_remap_anchors(
    project: EpisodeProject,
    cuts: list[tuple[float, float]],
    *,
    collapse: bool,
) -> tuple[list[TimelineComment], list[ChapterMarker]]:
    comments = list(project.review.comments)
    chapters = list(project.editorial.chapters)
    for cut_start, cut_end in sorted(cuts, key=lambda r: r[0], reverse=True):
        comments = remap_comments_for_cut(comments, cut_start, cut_end)
        chapters = remap_chapters_for_cut(chapters, cut_start, cut_end, collapse=collapse)
    return comments, chapters


@pytest.mark.parametrize("collapse", [True, False])
def test_remap_review_anchors_for_cuts_fuzz_parity(collapse: bool) -> None:
    rng = random.Random(7424_03 + int(collapse))
    for case_idx in range(60):
        p = EpisodeProject.create("remap-fuzz", "/tmp/remap-fuzz")
        p.timeline.tracks = [
            Track(
                id="host",
                label="Host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=500.0),
            )
        ]
        p.timeline.clips = [
            Clip(id="c1", track_id="host", source_start=0.0, source_end=500.0, timeline_start=0.0)
        ]
        comments: list[TimelineComment] = []
        for i in range(rng.randint(1, 20)):
            start = round(rng.uniform(0.0, 120.0), 4)
            has_end = rng.random() < 0.65
            end = round(start + rng.uniform(0.05, 8.0), 4) if has_end else None
            spans = [
                RangeInterval(start=s, end=round(s + rng.uniform(0.05, 4.0), 4))
                for s in sorted(round(rng.uniform(0.0, 120.0), 4) for _ in range(rng.randint(0, 3)))
            ]
            mentions = [
                CommentTimeMention(
                    char_start=0,
                    char_end=4,
                    original_text="0:01",
                    timeline_sec=round(rng.uniform(0.0, 120.0), 4),
                    audio_removed=rng.random() < 0.25,
                    source_anchors=(
                        [CommentSourceAnchor(track_id="host", source_start=1.0, source_end=1.5)]
                        if rng.random() < 0.7
                        else []
                    ),
                )
                for _ in range(rng.randint(0, 3))
            ]
            comments.append(
                TimelineComment(
                    id=f"c{i}",
                    body="0:01 note",
                    author="host",
                    created_at="2026-01-01T00:00:00Z",
                    timeline_start=start,
                    timeline_end=end,
                    timeline_spans=spans,
                    audio_removed=rng.random() < 0.2,
                    time_mentions=mentions,
                )
            )
        p.review.comments = comments
        p.editorial.chapters = [
            ChapterMarker(time=round(rng.uniform(0.0, 120.0), 4), title=f"Ch {i}")
            for i in range(rng.randint(0, 12))
        ]

        cuts: list[tuple[float, float]] = []
        if case_idx % 3 == 0:
            # Strictly disjoint (some touching) cuts.
            cur = rng.uniform(0.0, 5.0)
            for _ in range(rng.randint(1, 25)):
                dur = rng.uniform(0.1, 4.0)
                cuts.append((round(cur, 4), round(cur + dur, 4)))
                cur += dur + (0.0 if rng.random() < 0.2 else rng.uniform(0.01, 5.0))
        elif case_idx % 3 == 1:
            # Overlapping / unsorted / degenerate cuts.
            for _ in range(rng.randint(1, 20)):
                a = round(rng.uniform(0.0, 120.0), 4)
                dur = 0.0 if rng.random() < 0.15 else round(rng.uniform(0.1, 10.0), 4)
                cuts.append((a, a + dur))
        else:
            # Many small disjoint cuts + boundary-adjacent coordinates.
            cur = 0.0
            for _ in range(40):
                cuts.append((round(cur + 0.5, 4), round(cur + 1.1, 4)))
                cur += 3.0
            if p.review.comments:
                c0 = p.review.comments[0]
                p.review.comments[0] = c0.model_copy(
                    update={"timeline_start": cuts[5][0], "timeline_end": cuts[5][1]}
                )
            if len(p.review.comments) > 1:
                c1 = p.review.comments[1]
                p.review.comments[1] = c1.model_copy(
                    update={
                        "timeline_start": cuts[5][1] - 0.5e-9,
                        "timeline_end": cuts[5][1] + 2.0,
                        "timeline_spans": [
                            RangeInterval(start=cuts[5][1] + 0.5e-9, end=cuts[5][1] + 1.0)
                        ],
                    }
                )

        ref_comments, ref_chapters = _reference_remap_anchors(deepcopy(p), cuts, collapse=collapse)
        remap_review_anchors_for_cuts(p, cuts, collapse=collapse, sync=False)

        assert len(p.review.comments) == len(ref_comments)
        for got_c, ref_c in zip(p.review.comments, ref_comments, strict=True):
            assert got_c.audio_removed is ref_c.audio_removed
            assert got_c.timeline_start == pytest.approx(ref_c.timeline_start, abs=1e-11)
            if ref_c.timeline_end is None:
                assert got_c.timeline_end is None
            else:
                assert got_c.timeline_end == pytest.approx(ref_c.timeline_end, abs=1e-11)
            assert len(got_c.timeline_spans) == len(ref_c.timeline_spans)
            for gs, rs in zip(got_c.timeline_spans, ref_c.timeline_spans, strict=True):
                assert gs.start == pytest.approx(rs.start, abs=1e-11)
                assert gs.end == pytest.approx(rs.end, abs=1e-11)
            assert len(got_c.time_mentions) == len(ref_c.time_mentions)
            for gm, rm in zip(got_c.time_mentions, ref_c.time_mentions, strict=True):
                assert gm.audio_removed is rm.audio_removed
                assert gm.timeline_sec == pytest.approx(rm.timeline_sec, abs=1e-11)

        assert [ch.title for ch in p.editorial.chapters] == [ch.title for ch in ref_chapters]
        for got_ch, ref_ch in zip(p.editorial.chapters, ref_chapters, strict=True):
            assert got_ch.time == pytest.approx(ref_ch.time, abs=1e-11)
