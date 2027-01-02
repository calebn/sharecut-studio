"""Tests for #7457: mapper, word_recordings, word_spacing, word_views, and assembler parity/perf."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.unsure_words import unsure_predicate
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import merge_project_transcripts
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    RoomToneFill,
    SourceClippingRegion,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import transcript_words as tw
from podcast_mcp.services.document import (
    LaneRecording,
    LaneRecordings,
    heard_project,
    is_off_record,
)
from podcast_mcp.services.document.mapper_rows import utterance_group_key
from podcast_mcp.services.document_sync import projection_assembler as assembler
from podcast_mcp.services.document_sync import projection_mapper as mapper_mod
from podcast_mcp.services.document_sync.projection_mapper import (
    map_transcript_utterances_to_timeline,
)
from podcast_mcp.services.document_sync.word_views import (
    _reused_or_built,
    words_inputs,
)
from podcast_mcp.services.pipeline import config_store
from podcast_mcp.util.word_spacing import is_unspaced


def _reference_word_recordings(
    rows: Sequence[dict[str, Any]],
    row_recordings: Sequence[LaneRecording],
    row_ordinals: Sequence[Sequence[int]],
    row_unheard: Sequence[Sequence[int]],
    timeline: SessionTimeline,
    is_unsure: Callable[[Any], bool] | None = None,
) -> tw.TranscriptWords:
    """Uncached reference implementation matching ``origin/develop`` ``word_recordings``."""
    slots: dict[tuple[str, str | None, bool], int] = {}
    used: list[tuple[str, LaneRecording]] = []
    facts: list[dict[int, tw.Fact]] = []
    runs: list[list[tw.Run]] = []
    for row, recording, ordinals in zip(rows, row_recordings, row_ordinals, strict=True):
        if not ordinals:
            runs.append([])
            continue
        tr = recording.transcript
        known: list[tw.Fact | None] = (
            []
            if tr is None
            else [
                None
                if is_off_record(w)
                else [
                    w.text,
                    float(w.start),
                    float(w.end),
                    w.confidence,
                    (
                        (tw.UNSURE if is_unsure and is_unsure(w) else 0)
                        | (tw.SUPPRESSED if w.suppressed else 0)
                        | (tw.IGNORED if w.ignored else 0)
                        | (tw.SUSPECT_HALLUCINATION if w.suspect_hallucination else 0)
                        | (tw.AUDIBILITY_LOCKED if w.audibility_locked else 0)
                    ),
                ]
                for w in tr.words
            ]
        )
        row_runs: list[tw.Run] = []
        cur_start = -1
        cur_count = 0
        slot = slots.get(recording.key, -1)
        for index in ordinals:
            fact = known[index]
            if fact is None:
                continue
            if slot < 0:
                slot = slots[recording.key] = len(used)
                used.append((str(row["track_id"]), recording))
                facts.append({})
            facts[slot][index] = fact
            if cur_count and cur_start + cur_count == index:
                cur_count += 1
            else:
                if cur_count:
                    row_runs.append([slot, cur_start, cur_count])
                cur_start = index
                cur_count = 1
        if cur_count:
            row_runs.append([slot, cur_start, cur_count])
        runs.append(row_runs)
    recordings: list[tw.Recording] = []
    for (track_id, recording), named in zip(used, facts, strict=True):
        played, main = recording.clock_spans(timeline)
        recordings.append(
            tw.sent_recording(
                track_id,
                recording.source_id,
                named,
                {"kind": "clips", "played": played, "main": main},
            )
        )
    return {
        "detail": "full",
        "recordings": recordings,
        "runs": runs,
        "unheard": [list(indices) for indices in row_unheard],
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", False),
        ("hello world 123 !@#", False),
        ("café naïve résumé", False),
        ("привет мир", False),
        ("안녕하세요 반갑습니다", False),
        ("我们今天聊播客", True),
        ("こんにちは世界", True),
        ("วันนี้เราคุยกัน", True),
        ("hello 世界", True),
        ("mix ไทย text", True),
    ],
)
def test_is_unspaced_ascii_fast_path_and_non_ascii_parity(text: str, expected: bool) -> None:
    assert is_unspaced(text) is expected


def test_utterance_group_key_validation_and_numeric_variants() -> None:
    base = {
        "track_id": "t1",
        "source_id": None,
        "speaker": "Host",
        "start": 0,
        "end": 1.5,
        "text": "hello",
    }
    key = utterance_group_key([base])
    assert key == (("t1", None, "Host", 0.0, 1.5, "hello"),)
    assert type(key[0][3]) is float and type(key[0][4]) is float

    assert utterance_group_key([{**base, "extra": 1}]) is None
    assert utterance_group_key([{k: v for k, v in base.items() if k != "text"}]) is None
    assert utterance_group_key([{"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "f": 6}]) is None
    assert utterance_group_key([{**base, "start": True}]) is None
    assert utterance_group_key([{**base, "end": False}]) is None
    assert utterance_group_key([{**base, "start": math.nan}]) is None
    assert utterance_group_key([{**base, "end": math.inf}]) is None
    assert utterance_group_key([{**base, "track_id": 123}]) is None
    assert utterance_group_key([{**base, "source_id": 123}]) is None


def test_word_recordings_subset_non_hashable_unsure_and_mutation_isolation() -> None:
    project = EpisodeProject.create("subset", "/tmp/subset")
    project.tracks = [Track(id="a", label="A", role=TrackRole.DIALOGUE)]
    project.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(text="zero", start=0.1, end=0.3, confidence=0.2),
                TranscriptWord(text="", start=0.4, end=0.5, suppressed=True),
                TranscriptWord(text="two", start=0.6, end=0.9, confidence=0.9),
                TranscriptWord(text="three", start=1.0, end=1.3, confidence=0.3),
            ],
        )
    ]
    heard = heard_project(project)
    rec = LaneRecordings(heard).for_source("a", None)
    tl = SessionTimeline(heard)
    rows = [{"track_id": "a"}, {"track_id": "a"}]

    # Strict subset (omits word 3) + unhashable callable must match reference exactly.
    class UnhashableUnsure:
        def __eq__(self, other: object) -> bool:
            return self is other

        def __call__(self, word: Any) -> bool:
            return word.confidence is not None and word.confidence < 0.5

    unsure_fn = UnhashableUnsure()
    actual_sub = tw.word_recordings(rows, [rec, rec], [[0, 1], [2]], [[], []], tl, unsure_fn)
    expected_sub = _reference_word_recordings(
        rows, [rec, rec], [[0, 1], [2]], [[], []], tl, unsure_fn
    )
    assert actual_sub == expected_sub

    # Full set (seen_unique == non_none_count) + mutating returned facts/runs/unheard does not poison cache.
    pred = unsure_predicate(0.5)
    full_ords = [[0, 1, 2], [3]]
    first = tw.word_recordings(rows, [rec, rec], full_ords, [[0], []], tl, pred)
    expected_full = _reference_word_recordings(rows, [rec, rec], full_ords, [[0], []], tl, pred)
    assert first == expected_full

    first["recordings"][0]["facts"][0] = ["POISON", 0.0, 0.1, 0.1, 0]
    first["runs"][0].append([99, 0, 1])
    first["unheard"][0].append(999)

    second = tw.word_recordings(rows, [rec, rec], full_ords, [[0], []], tl, pred)
    assert second == expected_full

    # Length mismatch raises ValueError (strict=True parity).
    with pytest.raises(ValueError):
        tw.word_recordings(rows, [rec], full_ords, [[0], []], tl, pred)


def test_word_recordings_recomputes_clock_after_timeline_edit() -> None:
    project = EpisodeProject.create("clock-fresh", "/tmp/clock-fresh")
    project.tracks = [Track(id="a", label="A", role=TrackRole.DIALOGUE)]
    project.clips = [
        Clip(id="c1", track_id="a", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    project.transcripts = [
        Transcript(track_id="a", words=[TranscriptWord(text="hi", start=0.2, end=0.6)])
    ]
    rec = LaneRecordings(heard_project(project)).for_source("a", None)
    rows = [{"track_id": "a"}]

    before = tw.word_recordings(rows, [rec], [[0]], [[]], SessionTimeline(project))
    assert before["recordings"][0]["clock"]["played"] == [(0.0, 0.0, 2.0, 1.0)]

    project.clips[0].timeline_start = 5.0
    after = tw.word_recordings(rows, [rec], [[0]], [[]], SessionTimeline(project))
    assert after["recordings"][0]["clock"]["played"] == [(5.0, 0.0, 2.0, 1.0)]
    assert after["recordings"][0]["rev"] == before["recordings"][0]["rev"]


def _build_complex_random_project(seed: int) -> EpisodeProject:
    rng = random.Random(seed)
    project = EpisodeProject.create(f"rand-{seed}", f"/tmp/rand-{seed}")
    project.sources = [
        SourceRecording(
            id="s_host",
            path="raw/host.wav",
            duration_sec=60.0,
            clipping_regions=[SourceClippingRegion(start_s=1.0, end_s=1.2)],
        ),
        SourceRecording(id="take2", path="raw/take2.wav", duration_sec=60.0),
        SourceRecording(id="s_cjk", path="raw/cjk.wav", duration_sec=60.0),
        SourceRecording(id="s_thai", path="raw/thai.wav", duration_sec=60.0),
        SourceRecording(id="s_supp", path="raw/supp.wav", duration_sec=60.0),
    ]
    project.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        ),
        Track(
            id="cjk",
            label="CJK",
            speaker="CJK",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/cjk.wav", duration_sec=60.0),
        ),
        Track(
            id="thai",
            label="Thai",
            speaker="Thai",
            role=TrackRole.DIALOGUE,
            muted=rng.random() < 0.3,
            media=MediaAsset(path="raw/thai.wav", duration_sec=60.0),
        ),
        Track(
            id="supp",
            label="Supp",
            speaker="Supp",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/supp.wav", duration_sec=60.0),
        ),
    ]

    # Multi-take + crossfade + mute + timing clips on host
    host_c1 = Clip(
        id="h1",
        track_id="host",
        source_id="s_host",
        source_start=0.0,
        source_end=12.0,
        timeline_start=0.0,
        fade_out_ms=40,
        join_in_mode=ClipJoinMode.CROSSFADE if rng.random() < 0.7 else ClipJoinMode.FADE,
        mute_regions=[
            ClipMuteRegion(
                start_s=2.0,
                end_s=3.2,
                fill=RoomToneFill(start_s=0.1, end_s=0.5, source_id=None),
            )
        ],
        timing=ClipTiming(
            steps=[TimingStep(at=6.0, delta_sec=-0.2, quiet=QuietSpan(start_s=5.8, end_s=6.5))],
            drift_ppm=150.0,
        ),
    )
    host_c2 = Clip(
        id="h2",
        track_id="host",
        source_id="take2",
        source_start=0.0,
        source_end=8.0,
        timeline_start=12.0,
        fade_in_ms=40,
        join_in_mode=ClipJoinMode.CROSSFADE,
    )
    cjk_c = Clip(
        id="cjk1",
        track_id="cjk",
        source_id="s_cjk",
        source_start=0.0,
        source_end=10.0,
        timeline_start=0.0,
    )
    thai_c = Clip(
        id="thai1",
        track_id="thai",
        source_id="s_thai",
        source_start=0.0,
        source_end=6.0,
        timeline_start=0.0,
    )
    supp_c = Clip(
        id="supp1",
        track_id="supp",
        source_id="s_supp",
        source_start=0.0,
        source_end=10.0,
        timeline_start=0.0,
    )
    project.timeline.clips = [host_c1, host_c2, cjk_c, thai_c, supp_c]

    def flag_kwargs(idx: int) -> dict[str, Any]:
        roll = rng.random()
        if roll < 0.15:
            return {"suppressed": True}
        if roll < 0.30:
            return {"ignored": True}
        if roll < 0.42:
            return {"audibility_locked": True}
        return {}

    host_words = [
        TranscriptWord(
            text=f"w{i}",
            start=round(i * 0.6 + 0.1, 3),
            end=round(i * 0.6 + 0.4, 3),
            confidence=round(rng.uniform(0.2, 0.95), 2),
            **flag_kwargs(i),
        )
        for i in range(18)
    ]
    # Include a zero-width boundary word
    host_words.append(TranscriptWord(text="zw", start=host_words[-1].end, end=host_words[-1].end))
    take2_words = [
        TranscriptWord(text=f"t2_{i}", start=0.5 + i * 2.0, end=1.1 + i * 2.0, confidence=0.8)
        for i in range(4)
    ]
    cjk_tokens = ["我们", "今天", "聊", "播客", "剪辑", "测试", "一下", "效果"]
    cjk_words = [
        TranscriptWord(
            text=tok,
            start=round(i * 0.7 + 0.2, 3),
            end=round(i * 0.7 + 0.5, 3),
            confidence=0.9,
            **flag_kwargs(i),
        )
        for i, tok in enumerate(cjk_tokens)
    ]
    thai_tokens = ["วันนี้", "เรา", "คุย", "กัน", "เรื่อง", "เสียง", "ครับ", "ผม"]
    thai_words = [
        TranscriptWord(
            text=tok,
            start=round(i * 0.9 + 0.1, 3),
            end=round(i * 0.9 + 0.6, 3),
            confidence=0.85,
            **flag_kwargs(i),
        )
        for i, tok in enumerate(thai_tokens)
    ]
    supp_words = [
        TranscriptWord(text="bleed1", start=1.0, end=1.4, suppressed=True),
        TranscriptWord(text="bleed2", start=4.0, end=4.4, suppressed=True),
    ]
    project.transcripts = [
        Transcript(track_id="host", source_id=None, words=host_words),
        Transcript(track_id="host", source_id="take2", words=take2_words),
        Transcript(track_id="cjk", source_id="s_cjk", words=cjk_words),
        Transcript(track_id="thai", source_id="s_thai", words=thai_words),
        Transcript(track_id="supp", source_id="s_supp", words=supp_words),
    ]
    project.transcript_data.combined = merge_project_transcripts(project)
    return project


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_random_multitrack_crossfade_cjk_thai_multitake_deep_parity(seed: int) -> None:
    project = _build_complex_random_project(seed)
    assert project.transcript_data.combined is not None
    raw = project.transcript_data.combined.model_dump()
    pred = unsure_predicate(0.5)

    for include_words in (True, False):
        mapper_mod._MAPPED_RECORDING_CACHE.clear()
        tw._RECORDING_WORDS_CACHE.clear()
        cold = map_transcript_utterances_to_timeline(
            project, raw, include_words=include_words, is_unsure=pred
        )
        warm = map_transcript_utterances_to_timeline(
            project, raw, include_words=include_words, is_unsure=pred
        )
        assert cold is not None and warm is not None
        assert json.dumps(warm, sort_keys=True) == json.dumps(cold, sort_keys=True)

    # Verify full["words"] deep-equals the uncached reference word_recordings implementation.
    mapper_mod._MAPPED_RECORDING_CACHE.clear()
    tw._RECORDING_WORDS_CACHE.clear()
    cold_false = map_transcript_utterances_to_timeline(
        project, raw, include_words=False, is_unsure=pred
    )
    full = map_transcript_utterances_to_timeline(project, raw, include_words=True, is_unsure=pred)
    assert cold_false is not None and full is not None
    heard = heard_project(project)
    recs = LaneRecordings(heard)
    tl = SessionTimeline(heard, frozen=True)
    # Use full["utterances"] and reconstruct ordinals/unheard via reference mapper path
    # by verifying every recording's facts, rev, clock, runs, and unheard match _reference_word_recordings.
    words_block = full["words"]
    assert all(
        row_shell == row_full
        for row_shell, row_full in zip(cold_false["utterances"], full["utterances"], strict=True)
    )
    # Re-run _reference_word_recordings over the exact same ordinals extracted from runs + unheard
    row_recs = [recs.for_row(u) for u in full["utterances"]]
    rec_to_ords: list[list[int]] = []
    for row_runs in words_block["runs"]:
        ords: list[int] = []
        for _slot, first, count in row_runs:
            ords.extend(range(first, first + count))
        rec_to_ords.append(ords)
    ref_words = _reference_word_recordings(
        full["utterances"], row_recs, rec_to_ords, words_block["unheard"], tl, pred
    )
    assert json.dumps(words_block, sort_keys=True) == json.dumps(ref_words, sort_keys=True)

    # Also test word_recordings directly with suppressed/off-record indices in row_ordinals.
    direct_ords = [
        list(range(len(rec.transcript.words))) if rec.transcript is not None else []
        for rec in row_recs
    ]
    tw._RECORDING_WORDS_CACHE.clear()
    direct_actual = tw.word_recordings(
        full["utterances"], row_recs, direct_ords, words_block["unheard"], tl, pred
    )
    direct_ref = _reference_word_recordings(
        full["utterances"], row_recs, direct_ords, words_block["unheard"], tl, pred
    )
    assert json.dumps(direct_actual, sort_keys=True) == json.dumps(direct_ref, sort_keys=True)


def test_mapper_cache_hit_skips_remap_and_protects_cached_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _build_complex_random_project(42)
    assert project.transcript_data.combined is not None
    raw = project.transcript_data.combined.model_dump()
    pred = unsure_predicate(0.5)

    mapper_mod._MAPPED_RECORDING_CACHE.clear()
    cold_false = map_transcript_utterances_to_timeline(
        project, raw, include_words=False, is_unsure=pred
    )
    assert cold_false is not None

    monkeypatch.setattr(
        mapper_mod,
        "collect_mapped_rows",
        lambda *a, **kw: pytest.fail("warm include_words=False must reuse cached rows"),
    )
    monkeypatch.setattr(
        mapper_mod,
        "finalize_recording_rows",
        lambda *a, **kw: pytest.fail("warm include_words=False must reuse cached rows"),
    )
    shared_false = map_transcript_utterances_to_timeline(
        project, raw, include_words=False, is_unsure=pred
    )
    assert shared_false is not None
    assert json.dumps(shared_false, sort_keys=True) == json.dumps(cold_false, sort_keys=True)

    # Mutate returned rows and verify subsequent hit is uncorrupted.
    shared_false["utterances"][0]["timeline_spans"].append({"start": 999.0, "end": 1000.0})
    for key in ("ignored_word_indices", "locked_word_indices", "edge_suppressed_word_indices"):
        for row in shared_false["utterances"]:
            if key in row:
                row[key].append(9999)
    again_false = map_transcript_utterances_to_timeline(
        project, raw, include_words=False, is_unsure=pred
    )
    assert json.dumps(again_false, sort_keys=True) == json.dumps(cold_false, sort_keys=True)


def test_word_views_reused_or_built_and_effective_config_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {"utterances": [{"start": 0.0}], "words": {"recordings": []}, "extra": "ok"}
    assert (
        _reused_or_built(held, {"utterances": [{"start": 0.0}], "extra": "ok"}, lambda: "rebuilt")
        is held
    )
    assert (
        _reused_or_built(held, {"utterances": [{"start": 0.0}], "extra": "no"}, lambda: "rebuilt")
        == "rebuilt"
    )
    assert (
        _reused_or_built(held, {"utterances": [{"start": 1.0}], "extra": "ok"}, lambda: "rebuilt")
        == "rebuilt"
    )
    assert (
        _reused_or_built(
            held, {"utterances": [{"start": 0.0}], "extra": "ok", "words": {}}, lambda: "rebuilt"
        )
        == "rebuilt"
    )

    project = _build_complex_random_project(9)
    p = tmp_path / "ep" / "episode.sharecut"
    p.parent.mkdir(parents=True, exist_ok=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, p)
    ws = ProjectWorkspace.open(p)

    # words_inputs invalidates on RoomToneFill change
    before_fill = words_inputs(ws)
    ws.project.timeline.clips[0].mute_regions[0].fill = RoomToneFill(start_s=0.2, end_s=0.6)
    assert words_inputs(ws) != before_fill

    # projection_dependencies reflects staged config edits
    deps0 = assembler.projection_dependencies(ws)
    config_store().put(ws.path, config={"analysis": {"unsure_word_confidence": 0.42}})
    deps1 = assembler.projection_dependencies(ws)
    assert deps1 != deps0

    # Custom ws.effective_config override still flows through
    monkeypatch.setattr(ws, "effective_config", lambda: {"custom": 123})
    deps2 = assembler.projection_dependencies(ws)
    assert deps2 != deps1


def test_effective_defaults_digest_invalidates_on_whisper_prefs_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.config.defaults import load_defaults
    from podcast_mcp.engines.models.whisper import persist_whisper_model
    from podcast_mcp.services.document_sync.snapshot_cache import (
        defaults_digest,
        effective_defaults_digest,
    )

    cache_root = tmp_path / "cache"
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    monkeypatch.delenv("PODCAST_WHISPER_MODEL", raising=False)
    proj = tmp_path / "ep" / "episode.sharecut"
    proj.parent.mkdir(parents=True, exist_ok=True)

    # Cold call populates _DEFAULTS_DIGEST_CACHE; warm hit avoids load_defaults() / cache_dir().
    d0 = effective_defaults_digest(proj)
    assert d0 == defaults_digest(load_defaults())
    from podcast_mcp.config import defaults as defaults_mod

    monkeypatch.setattr(
        defaults_mod, "cache_dir", lambda: pytest.fail("warm hit must not call cache_dir")
    )
    assert effective_defaults_digest(proj) == d0
    monkeypatch.undo()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    monkeypatch.delenv("PODCAST_WHISPER_MODEL", raising=False)

    persist_whisper_model("small")
    d_small = defaults_digest(load_defaults())
    assert effective_defaults_digest(proj) == d_small

    persist_whisper_model("base")
    d_base = defaults_digest(load_defaults())
    assert d_base != d_small
    assert effective_defaults_digest(proj) == d_base

    # Removing prefs.yaml restores the non-prefs digest cleanly.
    (cache_root / "prefs.yaml").unlink()
    assert effective_defaults_digest(proj) == defaults_digest(load_defaults())


def test_mapper_word_recordings_and_deps_thread_safety(tmp_path: Path) -> None:
    project = _build_complex_random_project(77)
    p = tmp_path / "ep_threads" / "episode.sharecut"
    p.parent.mkdir(parents=True, exist_ok=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, p)
    ws = ProjectWorkspace.open(p)
    assert project.transcript_data.combined is not None
    raw = project.transcript_data.combined.model_dump()
    pred = unsure_predicate(0.5)

    mapper_mod._MAPPED_RECORDING_CACHE.clear()
    tw._RECORDING_WORDS_CACHE.clear()
    expected_full = json.dumps(
        map_transcript_utterances_to_timeline(project, raw, include_words=True, is_unsure=pred),
        sort_keys=True,
    )
    expected_shell = json.dumps(
        map_transcript_utterances_to_timeline(project, raw, include_words=False, is_unsure=pred),
        sort_keys=True,
    )
    expected_deps = assembler.projection_dependencies(ws)

    def worker(idx: int) -> None:
        inc = (idx % 2) == 0
        got = map_transcript_utterances_to_timeline(project, raw, include_words=inc, is_unsure=pred)
        assert json.dumps(got, sort_keys=True) == (expected_full if inc else expected_shell)
        assert assembler.projection_dependencies(ws) == expected_deps

    mapper_mod._MAPPED_RECORDING_CACHE.clear()
    tw._RECORDING_WORDS_CACHE.clear()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(worker, i) for i in range(16)]
        for fut in futures:
            fut.result()
