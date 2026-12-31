"""Linear clip scans in the timeline, cut-speech mapping and verdict key (#7568).

Each fast path keeps the answer of the scan it replaced: a frozen selected-placement index,
batched extent mapping, a skipped join expansion and batch-held key fragments.
"""

from __future__ import annotations

import json
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import verdict_cache, verdict_cache_inputs
from podcast_mcp.edits.cut_speech import (
    LaneSourceExtent,
    RecordingSourceExtent,
    SourceExtent,
    _chosen_on_timeline,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.batch_scope import batch_scope
from source_review_helpers import _cut

SR = 16_000
SECONDS = 40


def _write_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(1).normal(0.0, 0.0003, SECONDS * SR)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        handle.writeframes((noise * 32767).astype("<i2").tobytes())


def _track(track_id: str) -> Track:
    return Track(
        id=track_id,
        label=track_id,
        role=TrackRole.DIALOGUE,
        media=MediaAsset(
            path=f"raw/{track_id}.wav", duration_sec=SECONDS, sample_rate=SR, channels=1
        ),
    )


def _clip(clip_id: str, track_id: str, start: float, end: float, at: float, **kw: Any) -> Clip:
    return Clip(
        id=clip_id,
        track_id=track_id,
        source_start=start,
        source_end=end,
        timeline_start=at,
        **kw,
    )


def _multi_source_project(tmp_path: Path) -> EpisodeProject:
    """Two lanes; ``host`` plays its own media and a second source in pieces."""
    for name in ("host", "guest", "extra"):
        _write_wav(tmp_path / "raw" / f"{name}.wav")
    project = EpisodeProject.create("perf", str(tmp_path))
    project.tracks = [_track("host"), _track("guest")]
    project.sources = [SourceRecording(id="extra", path="raw/extra.wav", duration_sec=SECONDS)]
    project.clips = [
        _clip("h1", "host", 0, 10, 0),
        _clip("h2", "host", 12, 20, 10),
        _clip("x1", "host", 0, 6, 18, source_id="extra"),
        _clip("x2", "host", 8, 14, 24, source_id="extra"),
        _clip("g1", "guest", 0, 15, 0),
        _clip("gx", "guest", 2, 9, 15, source_id="extra"),
    ]
    project.timeline.duration_sec = SECONDS
    return project


# --- SessionTimeline._selected_index / map_placements_source_spans ---------------------------


def _index_signature(index: Any) -> Any:
    if index is None:
        return None
    return [
        (s.source_start, s.source_end, s.timeline_start, s.timeline_end) for s in index.by_source
    ]


def test_frozen_selected_index_matches_the_unfrozen_scan(tmp_path: Path) -> None:
    project = _multi_source_project(tmp_path)
    live = SessionTimeline(project)
    frozen = SessionTimeline(project, frozen=True)
    for track_id in ("host", "guest", "nobody"):
        for source_id in (None, "extra", "missing"):
            assert _index_signature(frozen._selected_index(track_id, source_id)) == (
                _index_signature(live._selected_index(track_id, source_id))
            ), (track_id, source_id)


def test_frozen_selected_index_keeps_project_clip_order(tmp_path: Path) -> None:
    project = _multi_source_project(tmp_path)
    project.clips = [
        _clip("late", "host", 8, 14, 24, source_id="extra"),
        _clip("early", "host", 0, 6, 18, source_id="extra"),
        _clip("other-lane", "guest", 0, 3, 0, source_id="extra"),
    ]
    index = SessionTimeline(project, frozen=True)._selected_index("host", "extra")
    assert index is not None
    assert [(s.source_start, s.source_end) for s in index.by_source] == [(0, 6), (8, 14)]


def test_map_placements_source_spans_matches_one_span_at_a_time(tmp_path: Path) -> None:
    project = _multi_source_project(tmp_path)
    timeline = SessionTimeline(project, frozen=True)
    spans = [(1.0, 2.0), (9.5, 12.5), (0.0, 20.0), (5.0, 5.0), (13.0, 14.0), (30.0, 31.0)]
    for track_id, source_ids in (
        ("host", {None}),
        ("host", {"extra"}),
        ("host", {None, "extra"}),
        ("guest", {"extra"}),
        ("host", {"unknown"}),
        ("nobody", {None}),
    ):
        batched = timeline.map_placements_source_spans(track_id, source_ids, spans)
        single = [timeline.map_placements_source_span(track_id, source_ids, a, b) for a, b in spans]
        assert batched == single, (track_id, source_ids)


# --- cut_speech._chosen_on_timeline ----------------------------------------------------------


def _single_span_reference(
    project: EpisodeProject,
    track_id: str,
    chosen: list[SourceExtent],
    start: float,
    end: float,
) -> list[tuple[float, float]]:
    """The extent-at-a-time mapping that ``_chosen_on_timeline`` batches."""
    timeline = SessionTimeline(project)
    out: list[tuple[float, float]] = []
    for extent in (e for e in chosen if e.track_id == track_id):
        if isinstance(extent, LaneSourceExtent):
            mapped = [
                span
                for source_id in {c.source_id for c in project.clips if c.track_id == track_id}
                for span in timeline.map_selected_source_span(
                    track_id, source_id, extent.start, extent.end
                )
            ]
        else:
            mapped = timeline.map_placements_source_span(
                track_id,
                project.equivalent_source_ids(track_id, extent.source_id),
                extent.start,
                extent.end,
            )
        for tl_start, tl_end in mapped:
            a, b = max(float(tl_start), start), min(float(tl_end), end)
            if b > a:
                out.append((a, b))
    from podcast_mcp.util.intervals import merge_intervals

    return merge_intervals(out, gap=1e-6)


def test_chosen_on_timeline_batches_mixed_extents_like_single_spans(tmp_path: Path) -> None:
    project = _multi_source_project(tmp_path)
    chosen: list[SourceExtent] = [
        LaneSourceExtent("host", 1, 2),
        RecordingSourceExtent("host", 9.5, 12.5, None),
        LaneSourceExtent("host", 3, 7),
        RecordingSourceExtent("host", 1, 5, "extra"),
        RecordingSourceExtent("host", 9, 10, "extra"),
        LaneSourceExtent("guest", 4, 5),
        LaneSourceExtent("host", 5, 5),
        RecordingSourceExtent("host", 13, 19, None),
    ]
    for lo, hi in ((0.0, 40.0), (1.5, 20.0), (18.5, 26.0)):
        for track_id in ("host", "guest", "nobody"):
            got = _chosen_on_timeline(project, track_id, chosen, lo, hi)
            assert got == _single_span_reference(project, track_id, chosen, lo, hi)
            assert got == _chosen_on_timeline(
                project, track_id, chosen, lo, hi, SessionTimeline(project, frozen=True)
            )


def test_chosen_on_timeline_builds_each_selected_index_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multi_source_project(tmp_path)
    chosen: list[SourceExtent] = [
        LaneSourceExtent("host", i * 0.5, i * 0.5 + 0.25) for i in range(30)
    ]
    chosen += [RecordingSourceExtent("host", i * 0.5, i * 0.5 + 0.25, "extra") for i in range(30)]
    calls: list[tuple[str, str | None]] = []
    real = SessionTimeline._selected_index

    def spy(self: SessionTimeline, track_id: str, source_id: str | None) -> Any:
        calls.append((track_id, source_id))
        return real(self, track_id, source_id)

    monkeypatch.setattr(SessionTimeline, "_selected_index", spy)
    _chosen_on_timeline(project, "host", chosen, 0.0, 40.0)
    # The lane extents ask once per source on the lane, not once per extent and source.
    assert len(calls) == len({c.source_id for c in project.clips if c.track_id == "host"})


# --- verdict_cache._join_folds ----------------------------------------------------------------


def _folds(project: EpisodeProject, track_id: str, heard: set[str]) -> Any:
    return verdict_cache._join_folds(
        project, track_id, heard, lambda: pytest.fail("no mute index"), load_defaults(), 0.0
    )


def test_join_folds_skip_the_piece_expansion_without_a_crossfade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multi_source_project(tmp_path)
    expanded: list[int] = []
    real = verdict_cache.expand_timed_clips

    def spy(clips: Any, **kwargs: Any) -> Any:
        expanded.append(len(clips))
        return real(clips, **kwargs)

    monkeypatch.setattr(verdict_cache, "expand_timed_clips", spy)
    assert _folds(project, "host", {"h1", "h2", "x1"}) == []
    assert expanded == []


def test_join_folds_still_fold_a_real_crossfade(tmp_path: Path) -> None:
    project = _multi_source_project(tmp_path)
    project.clips = [
        _clip("a", "host", 0, 10, 0, fade_out_ms=100),
        _clip("b", "host", 10, 20, 10, fade_in_ms=100, join_in_mode=ClipJoinMode.CROSSFADE),
    ]

    def mutes() -> Any:
        return verdict_cache.MuteIndex(project)

    folds = verdict_cache._join_folds(project, "host", {"a", "b"}, mutes, load_defaults(), 0.0)
    assert folds
    assert {fold.side for fold in folds} == {"in", "out"}


# --- verdict key fragments --------------------------------------------------------------------


def test_canonical_json_splices_encoded_values_byte_for_byte() -> None:
    odd = {"é": [1.0, 2, True, None, "ü\u2028"], "set": {3}, "b": {"z": 1, "a": float("inf")}}
    plain = {"tracks": odd, "n": 1, "defaults": {"x": [1, 2.5]}, "words": [[1, {"k": "v"}]]}
    spliced = dict(plain)
    for name in ("tracks", "defaults"):
        spliced[name] = verdict_cache_inputs.Encoded(plain[name])
    expected = json.dumps(plain, sort_keys=True, separators=(",", ":"), default=repr)
    assert verdict_cache_inputs.canonical_json(spliced) == expected
    assert verdict_cache._digest(spliced) == verdict_cache._digest(plain)
    assert verdict_cache._digest(spliced["tracks"]) == verdict_cache._digest(plain["tracks"])


def _keyed_project(tmp_path: Path) -> EpisodeProject:
    project = _multi_source_project(tmp_path)
    project.clips = [_clip("h", "host", 0, SECONDS, 0)]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=4.2, end=4.6),
                TranscriptWord(text="um", start=5.0, end=5.4),
                TranscriptWord(text="b", start=5.6, end=5.9),
                TranscriptWord(text="far", start=30.0, end=30.3),
            ],
        )
    ]
    project.edit_decisions = [_cut("e1", 5.0, 5.4), _cut("e2", 30.0, 30.4)]
    return project


def _args(defaults: dict[str, Any], span: tuple[float, float] = (5.0, 5.4)) -> dict[str, Any]:
    return {
        "defaults": defaults,
        "manual": False,
        "batch": (),
        "span": span,
        "base_profile": "base",
    }


def _keys(project: EpisodeProject, defaults: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for edit, span in zip(project.edit_decisions, ((5.0, 5.4), (30.0, 30.4)), strict=True):
        args = _args(defaults, span)
        out[edit.id] = (
            verdict_cache.verdict_key(project, edit, **args),
            verdict_cache.key_parts(project, edit, **args),
        )
    return out


def _naive_disk_stamps(project: EpisodeProject) -> list[list[str]]:
    from podcast_mcp.util.fingerprint import file_stamp
    from podcast_mcp.util.hashing import short_digest

    workspace = project.workspace_path()
    files = sorted((project.artifacts_dir() / "speaker_profiles").glob("*.json"))
    files += [workspace / "show_glossary.yaml", workspace / "transcript_context.yaml"]
    stamps = [[str(f), repr(file_stamp(f).revision) if f.is_file() else ""] for f in files]
    settings = {k: leaf.model_dump(mode="json") for k, leaf in project.setup.context.items()}
    return [*stamps, ["setup.context", short_digest(json.dumps(settings, sort_keys=True))]]


def _naive_keys(
    monkeypatch: pytest.MonkeyPatch, project: EpisodeProject, defaults: dict[str, Any]
) -> dict[str, Any]:
    with monkeypatch.context() as patch:
        patch.setattr(
            verdict_cache,
            "encoded_models",
            lambda _key, models: [m.model_dump(mode="json") for m in models],
        )
        patch.setattr(verdict_cache, "encoded_value", lambda _key, value: value)
        patch.setattr(verdict_cache, "_disk_stamps", _naive_disk_stamps)
        return _keys(project, defaults)


def test_keys_match_naive_serialization_in_and_out_of_a_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _keyed_project(tmp_path)
    defaults = load_defaults()
    naive = _naive_keys(monkeypatch, project, defaults)
    assert all(key is not None and parts for key, parts in naive.values())
    assert _keys(project, defaults) == naive
    with batch_scope():
        assert _keys(project, defaults) == naive
        assert _keys(project, defaults) == naive


def test_a_batch_dumps_unchanged_inputs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _keyed_project(tmp_path)
    defaults = load_defaults()
    dumps: list[str] = []
    for model in (Track, SourceRecording, TranscriptWord):
        real = model.model_dump

        def counting(self: Any, *a: Any, _real: Any = real, **kw: Any) -> Any:
            dumps.append(type(self).__name__)
            return _real(self, *a, **kw)

        monkeypatch.setattr(model, "model_dump", counting)
    with batch_scope():
        first = _keys(project, defaults)
        seen = list(dumps)
        for _ in range(3):
            assert _keys(project, defaults) == first
    assert seen.count("Track") == len(project.tracks)
    assert seen.count("SourceRecording") == len(project.sources)
    assert dumps == seen


def test_inputs_changed_inside_a_batch_move_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _keyed_project(tmp_path)
    defaults = load_defaults()
    with batch_scope():
        base = _keys(project, defaults)

        def moved() -> dict[str, Any]:
            now = _keys(project, defaults)
            assert now == _naive_keys(monkeypatch, project, defaults)
            return now

        project.tracks[0].gain_db = -3.0
        assert moved()["e1"] != base["e1"]
        project.tracks[0].gain_db = 0.0
        assert moved() == base

        project.sources.append(SourceRecording(id="new", path="raw/extra.wav", duration_sec=1))
        assert moved()["e1"] != base["e1"]
        project.sources.pop()
        assert moved() == base

        project.transcripts[0].words[1].text = "uh"
        assert moved()["e1"] != base["e1"]
        project.transcripts[0].words[1].text = "um"
        assert moved() == base

        project.transcripts[0].words.append(TranscriptWord(text="new", start=5.1, end=5.2))
        assert moved()["e1"] != base["e1"]
        project.transcripts[0].words.pop()
        assert moved() == base

        profiles = project.artifacts_dir() / "speaker_profiles"
        profiles.mkdir(parents=True, exist_ok=True)
        (profiles / "host.json").write_text("{}", encoding="utf-8")
        assert moved()["e1"] != base["e1"]
        (profiles / "host.json").unlink()


def test_a_defaults_change_inside_a_batch_moves_the_key_even_when_it_compares_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _keyed_project(tmp_path)
    one = {**load_defaults(), "probe": 1}
    with batch_scope():
        keys = {}
        for probe in (1, True, 1.0, 1):
            defaults = {**one, "probe": probe}
            keys[repr(probe)] = _keys(project, defaults)["e1"]
            assert keys[repr(probe)] == _naive_keys(monkeypatch, project, defaults)["e1"]
        assert keys["1"] != keys["True"]
        assert keys["1"] != keys["1.0"]
        one["probe"] = 2
        assert _keys(project, one)["e1"] != keys["1"]
        assert _keys(project, one) == _naive_keys(monkeypatch, project, one)


def test_a_word_is_dumped_once_across_overlapping_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _keyed_project(tmp_path)
    dumps: list[str] = []
    real = TranscriptWord.model_dump

    def counting(self: TranscriptWord, *a: Any, **kw: Any) -> Any:
        dumps.append(self.text)
        return real(self, *a, **kw)

    monkeypatch.setattr(TranscriptWord, "model_dump", counting)
    near = verdict_cache_inputs._words_near(project)
    first = near("host", None, 4.0, 6.0)
    again = near("host", None, 5.0, 31.0)
    assert [w["text"] for w in first] == ["a", "um", "b"]
    assert [w["text"] for w in again] == ["um", "b", "far"]
    assert sorted(dumps) == ["a", "b", "far", "um"]
    project.transcripts[0].words.append(TranscriptWord(text="z", start=5.2, end=5.3))
    assert [
        w["text"] for w in verdict_cache_inputs._words_near(project)("host", None, 5.0, 5.5)
    ] == ["um", "z"]
