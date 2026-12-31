"""Parity, isolation, revision, and regression tests for fast deep-copy & adopt (#7486)."""

from __future__ import annotations

import copy
import pickle
import time

from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    ClipBleedRestore,
    ClipMuteRegion,
    CombinedTranscript,
    CombinedUtterance,
    CombinedUtterances,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    TranscriptWords,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.models.timeline import _CLIP_COPY_FIELDS, SegmentRef, SourceSpan
from podcast_mcp.models.words_revision import combined_revision, words_revision
from podcast_mcp.project.merge import adopt_project_state


def _rich_clip(clip_id: str = "c1") -> Clip:
    return Clip(
        id=clip_id,
        track_id="t0",
        source_id="s0",
        source_start=0.0,
        source_end=10.0,
        timeline_start=0.0,
        fade_in_ms=0,
        mute_regions=[ClipMuteRegion(start_s=1.0, end_s=2.0)],
        bleed_restore=ClipBleedRestore(
            source_sha256="a" * 64,
            regions=[SourceSpan(start_s=3.0, end_s=4.0)],
        ),
        timing=ClipTiming(steps=[TimingStep(at=5.0, delta_sec=0.25)], scale=1.01),
        segment_ref=SegmentRef(segment_id="intro", version=2, content_sha256="b" * 64),
    )


def _three_hour_project() -> EpisodeProject:
    proj = EpisodeProject.create("perf3h", "/tmp/perf3h")
    for ti in range(4):
        proj.sources.append(
            SourceRecording(id=f"s{ti}", path=f"raw/t{ti}.wav", duration_sec=10800.0)
        )
        proj.tracks.append(
            Track(
                id=f"t{ti}",
                label=f"T{ti}",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/t{ti}.wav", duration_sec=10800.0),
            )
        )
    for i in range(3600):
        ti = i % 4
        s = (i // 4) * 12.0
        proj.clips.append(
            Clip(
                id=f"c{i}",
                track_id=f"t{ti}",
                source_id=f"s{ti}",
                source_start=s,
                source_end=s + 11.5,
                timeline_start=s,
            )
        )
    for ti in range(4):
        words = [
            TranscriptWord(
                text="um" if w % 7 == 0 else "word",
                start=w * 1.5,
                end=w * 1.5 + 0.4,
                confidence=0.95,
            )
            for w in range(7200)
        ]
        proj.transcripts.append(Transcript(track_id=f"t{ti}", source_id=f"s{ti}", words=words))
    return proj


def test_clip_and_word_schema_guards() -> None:
    assert set(Clip.model_fields) == _CLIP_COPY_FIELDS
    assert set(TranscriptWord.model_fields) == {
        "text",
        "start",
        "end",
        "confidence",
        "segment_avg_logprob",
        "segment_no_speech_prob",
        "segment_compression_ratio",
        "suppressed",
        "audibility_status",
        "dominant_track",
        "speaker_match_track",
        "speaker_match_score",
        "suspect_hallucination",
        "alignment_score",
        "trimmed_from",
        "snapped_from",
        "timing_edited",
        "overlong",
        "ignored",
        "audibility_locked",
        "text_source",
    }


def test_transcript_word_archived_and_combined_deepcopy_parity_and_isolation() -> None:
    w = TranscriptWord(
        text="hello",
        start=1.0,
        end=1.4,
        trimmed_from=(0.9, 1.5),
        snapped_from=0.95,
        suppressed=False,
    )
    arch = ArchivedTranscriptWord(ordinal=3, word=w)
    utt = CombinedUtterance(
        track_id="t0", source_id="s0", speaker="Host", start=1.0, end=1.4, text="hello"
    )
    tr = Transcript(
        track_id="t0",
        source_id="s0",
        words=[w, w],
        archived_words=[arch, arch],
    )
    cb = CombinedTranscript(utterances=[utt, utt])

    word_calls = 0
    comb_calls = 0

    def _word_val() -> int:
        nonlocal word_calls
        word_calls += 1
        return word_calls

    def _comb_val() -> int:
        nonlocal comb_calls
        comb_calls += 1
        return comb_calls

    tr.memoize_words("k", _word_val)
    cb.utterances.memoized("k", _comb_val)
    wrev_before = words_revision()
    crev_before = combined_revision()

    tr_copy = copy.deepcopy(tr)
    cb_copy = copy.deepcopy(cb)

    assert words_revision() == wrev_before
    assert combined_revision() == crev_before
    assert tr_copy == tr
    assert cb_copy == cb
    assert isinstance(tr_copy.words, TranscriptWords)
    assert isinstance(cb_copy.utterances, CombinedUtterances)
    assert tr_copy.words._memo == {}
    assert cb_copy.utterances._memo == {}
    assert tr_copy.words[0] is not tr.words[0]
    assert tr_copy.words[0] is tr_copy.words[1]
    assert tr_copy.archived_words[0] is not tr.archived_words[0]
    assert tr_copy.archived_words[0] is tr_copy.archived_words[1]
    assert tr_copy.archived_words[0].word is tr_copy.words[0]
    assert tr_copy.words[0].model_fields_set == w.model_fields_set
    assert cb_copy.utterances[0] is not cb.utterances[0]
    assert cb_copy.utterances[0] is cb_copy.utterances[1]

    tr_copy.words[0].text = "changed"
    cb_copy.utterances[0].text = "changed"
    assert tr.words[0].text == "hello"
    assert cb.utterances[0].text == "hello"

    roundtrip = pickle.loads(pickle.dumps(tr))
    assert roundtrip == tr
    assert isinstance(roundtrip.words, TranscriptWords)


def test_clip_deepcopy_isolation_fields_set_and_subclass_fallback() -> None:
    empty = Clip(id="c0", track_id="t0", source_start=0.0, source_end=2.0, timeline_start=0.0)
    rich = _rich_clip("c1")
    shared_empty: list[ClipMuteRegion] = []
    aliased_a = empty.model_copy(update={"mute_regions": shared_empty})
    aliased_b = empty.model_copy(update={"mute_regions": shared_empty})

    copied_pair = copy.deepcopy([aliased_a, aliased_b])
    assert copied_pair[0].mute_regions is not shared_empty
    assert copied_pair[0].mute_regions is copied_pair[1].mute_regions

    rich_copy = rich.model_copy(deep=True)
    assert rich_copy == rich
    assert rich_copy is not rich
    assert rich_copy.model_fields_set == rich.model_fields_set
    assert rich_copy.mute_regions is not rich.mute_regions
    assert rich_copy.bleed_restore is not rich.bleed_restore
    assert rich_copy.timing is not rich.timing
    assert rich_copy.segment_ref == rich.segment_ref

    rich_copy.mute_regions.append(ClipMuteRegion(start_s=5.0, end_s=6.0))
    assert rich_copy.bleed_restore is not None and rich.bleed_restore is not None
    rich_copy.bleed_restore.regions.append(SourceSpan(start_s=7.0, end_s=8.0))
    assert len(rich.mute_regions) == 1
    assert len(rich.bleed_restore.regions) == 1

    class SubWord(TranscriptWord):
        tag: str = "sub"

    class SubClip(Clip):
        tag: str = "sub"

    sw = SubWord(text="a", start=0.0, end=0.2, tag="custom")
    sc = SubClip(
        id="s", track_id="t", source_start=0.0, source_end=1.0, timeline_start=0.0, tag="custom"
    )
    sw_c = copy.deepcopy(sw)
    sc_c = copy.deepcopy(sc)
    assert sw_c == sw and sw_c is not sw and sw_c.tag == "custom"
    assert sc_c == sc and sc_c is not sc and sc_c.tag == "custom"


def test_adopt_project_state_reuses_unchanged_elements_and_isolates_edits() -> None:
    target = _three_hour_project()
    target.transcript_data.combined = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="t0", source_id="s0", speaker="S0", start=0.0, end=1.0, text="one"
            ),
            CombinedUtterance(
                track_id="t1", source_id="s1", speaker="S1", start=1.5, end=2.5, text="two"
            ),
        ]
    )
    memo_hits: dict[str, int] = {"t0": 0, "t1": 0}
    target.transcripts[0].memoize_words(
        "tag", lambda: memo_hits.__setitem__("t0", memo_hits["t0"] + 1) or "v0"
    )
    target.transcripts[1].memoize_words(
        "tag", lambda: memo_hits.__setitem__("t1", memo_hits["t1"] + 1) or "v1"
    )

    unchanged_src = target.model_copy(deep=True)
    tl_before = target.timeline
    td_before = target.transcript_data
    adopt_project_state(target, unchanged_src)
    assert target.timeline is tl_before
    assert target.transcript_data is td_before
    assert target.transcripts[0].peek_memoized_words("tag")[0] is True
    assert target.transcripts[1].peek_memoized_words("tag")[0] is True

    # Single-clip + single-word + combined edit reuses all 3599 clips, 3 tracks, and 7199 words on track 0.
    edited = target.model_copy(deep=True)
    old_clips = list(target.clips)
    old_tr1 = target.transcripts[1]
    old_tr0_words = list(target.transcripts[0].words)
    edited.clips[100] = edited.clips[100].model_copy(update={"gain_db": -3.0})
    edited.transcripts[0].words[42] = (
        edited.transcripts[0].words[42].model_copy(update={"text": "edited"})
    )
    assert edited.combined_transcript is not None
    edited.combined_transcript.utterances[0] = edited.combined_transcript.utterances[0].model_copy(
        update={"text": "edited-utt"}
    )

    adopt_project_state(target, edited)
    assert target == edited
    assert target.clips[100] is not edited.clips[100]
    assert target.clips[100].gain_db == -3.0
    assert sum(1 for a, b in zip(target.clips, old_clips, strict=True) if a is b) == 3599
    assert target.transcripts[1] is old_tr1
    assert target.transcripts[1].peek_memoized_words("tag")[0] is True
    assert target.transcripts[0].peek_memoized_words("tag")[0] is False
    assert isinstance(target.transcripts[0].words, TranscriptWords)
    assert target.transcripts[0].words[42] is not edited.transcripts[0].words[42]
    assert target.transcripts[0].words[42].text == "edited"
    assert (
        sum(1 for a, b in zip(target.transcripts[0].words, old_tr0_words, strict=True) if a is b)
        == 7199
    )
    assert target.combined_transcript is not None
    assert target.combined_transcript.utterances[0] is not edited.combined_transcript.utterances[0]
    assert target.combined_transcript.utterances[0].text == "edited-utt"

    # Mutating source afterwards must never leak into target.
    edited.clips[100].gain_db = -9.0
    edited.transcripts[0].words[42].text = "leak"
    assert target.clips[100].gain_db == -3.0
    assert target.transcripts[0].words[42].text == "edited"


def test_adopt_project_state_length_change_metadata_and_aliasing_safety() -> None:
    target = _three_hour_project()
    # Metadata-only change preserves target.transcripts[0].words memo via copy_preserving_memo.
    calls = 0

    def _compute() -> str:
        nonlocal calls
        calls += 1
        return "cached"

    assert target.transcripts[0].memoize_words("meta_test", _compute) == "cached"
    assert calls == 1

    src = target.model_copy(deep=True)
    src.transcripts[0] = src.transcripts[0].model_copy(update={"vocabulary_revision": "rev-2"})
    # Length change on track 1 (insertion) and clips (removal).
    src.transcripts[1].words.insert(500, TranscriptWord(text="inserted", start=750.0, end=750.2))
    del src.clips[10]

    old_t1_words = list(target.transcripts[1].words)
    old_clips = list(target.clips)
    adopt_project_state(target, src)

    assert target == src
    assert target.transcripts[0].vocabulary_revision == "rev-2"
    assert target.transcripts[0].memoize_words("meta_test", _compute) == "cached"
    assert calls == 1
    assert target.transcripts[1].words[:500] == old_t1_words[:500]
    assert all(
        a is b for a, b in zip(target.transcripts[1].words[:500], old_t1_words[:500], strict=True)
    )
    assert all(
        a is b for a, b in zip(target.transcripts[1].words[501:], old_t1_words[500:], strict=True)
    )
    assert target.transcripts[1].words[500] is not src.transcripts[1].words[500]
    assert all(a is b for a, b in zip(target.clips[:10], old_clips[:10], strict=True))
    assert all(a is b for a, b in zip(target.clips[10:], old_clips[11:], strict=True))

    # Shared / aliased sections with keeps_source=True must still break aliases cleanly.
    aliased_source = EpisodeProject.model_construct(
        **{fname: getattr(target, fname) for fname in EpisodeProject.model_fields}
    )
    adopt_project_state(target, aliased_source, keeps_source=True)
    assert target.timeline is not aliased_source.timeline
    assert target.transcript_data is not aliased_source.transcript_data
    assert target.clips[0] is not aliased_source.clips[0]
    assert target.transcripts[0].words[0] is not aliased_source.transcripts[0].words[0]

    # keeps_source=False shares sections directly when changed.
    fresh_src = target.model_copy(deep=True)
    fresh_src.meta.name = "adopted-direct"
    adopt_project_state(target, fresh_src, keeps_source=False)
    assert target.meta is fresh_src.meta


def test_adopt_project_state_preserves_fields_set_and_handles_duplicate_keys_and_combined_none() -> (
    None
):
    # No-op adopt must not add unset scalar/None fields (e.g. version, storage) to model_fields_set.
    p = EpisodeProject.create("m", "/tmp/m")
    fields_before = set(p.model_fields_set)
    unset_before = p.model_dump(exclude_unset=True)
    adopt_project_state(p, p.model_copy(deep=True))
    assert p.model_fields_set == fields_before
    assert p.model_dump(exclude_unset=True) == unset_before

    # Duplicate-key transcripts in source must never alias slots in target.
    p.transcripts = [
        Transcript(
            track_id="t0",
            source_id="s0",
            words=[TranscriptWord(text="one", start=0.0, end=0.2)],
        )
    ]
    dup_src = p.model_copy(deep=True)
    dup_src.transcripts = [
        Transcript(
            track_id="t0",
            source_id="s0",
            words=[TranscriptWord(text="one", start=0.0, end=0.2)],
        ),
        Transcript(
            track_id="t0",
            source_id="s0",
            words=[TranscriptWord(text="two", start=0.3, end=0.5)],
        ),
    ]
    adopt_project_state(p, dup_src)
    assert p == dup_src
    assert len(p.transcripts) == 2
    assert p.transcripts[0] is not p.transcripts[1]
    assert p.transcripts[0].words is not p.transcripts[1].words
    p.transcripts[0].words[0].text = "mut"
    assert p.transcripts[1].words[0].text == "two"

    # None <-> CombinedTranscript transitions.
    cb_src = p.model_copy(deep=True)
    cb_src.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="t0", source_id="s0", speaker="H", start=0.0, end=0.2, text="a"
            )
        ]
    )
    adopt_project_state(p, cb_src)
    assert p.combined_transcript == cb_src.combined_transcript
    assert p.combined_transcript is not cb_src.combined_transcript
    none_cb_src = p.model_copy(deep=True)
    none_cb_src.combined_transcript = None
    adopt_project_state(p, none_cb_src)
    assert p.combined_transcript is None

    # Middle-span replacement + shallow-aliased tracks/archived_words breaking.
    p.tracks = [Track(id="t0", label="T0", role=TrackRole.DIALOGUE)]
    p.transcripts = [
        Transcript(
            track_id="t0",
            source_id="s0",
            words=[
                TranscriptWord(text=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.2) for i in range(10)
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=0, word=TranscriptWord(text="arch", start=0.0, end=0.1)
                )
            ],
        )
    ]
    alias_src = EpisodeProject.model_construct(
        **{fname: getattr(p, fname) for fname in EpisodeProject.model_fields}
    )
    alias_src.timeline = p.timeline.model_copy()
    alias_src.transcript_data = p.transcript_data.model_copy()
    alias_src.transcripts = [p.transcripts[0].model_copy()]
    adopt_project_state(p, alias_src)
    assert p.tracks is not alias_src.tracks
    assert p.transcripts[0].archived_words is not alias_src.transcripts[0].archived_words
    assert p.transcripts[0].words is not alias_src.transcripts[0].words

    old_words = list(p.transcripts[0].words)
    mid_src = p.model_copy(deep=True)
    mid_src.transcripts[0].words[3:7] = [
        TranscriptWord(text="rep1", start=1.5, end=1.7),
        TranscriptWord(text="rep2", start=1.8, end=2.0),
    ]
    adopt_project_state(p, mid_src)
    assert p == mid_src
    assert all(a is b for a, b in zip(p.transcripts[0].words[:3], old_words[:3], strict=True))
    assert all(a is b for a, b in zip(p.transcripts[0].words[5:], old_words[7:], strict=True))


def test_three_hour_deep_copy_and_adopt_perf_smoke() -> None:
    proj = _three_hour_project()
    t0 = time.perf_counter()
    src = proj.model_copy(deep=True)
    copy_s = time.perf_counter() - t0
    src.clips[0] = src.clips[0].model_copy(update={"gain_db": -1.5})
    src.transcripts[0].words[0] = src.transcripts[0].words[0].model_copy(update={"text": "smoke"})
    t1 = time.perf_counter()
    adopt_project_state(proj, src)
    adopt_s = time.perf_counter() - t1
    assert copy_s < 2.0
    assert adopt_s < 1.0
    assert proj.clips[0].gain_db == -1.5
    assert proj.transcripts[0].words[0].text == "smoke"
