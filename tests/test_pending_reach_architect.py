"""The pending-window key hashes the transcript words approving the edit reads, not every word (#2361).

A word the approval can read must move the key of the Suggested window; a word it cannot read
must not, and the cached window must then be what a fresh render writes.
"""

from __future__ import annotations

import itertools
import json
import random
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import verdict_cache
from podcast_mcp.edits.pending_preview import (
    apply_for_suggested,
    approve_transcript_inputs,
    resolve_pending_preview,
)
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)

SR, DUR = 16_000, 70
DEFAULTS = load_defaults()
NOISE = {"id", "at", "applied_at", "created_at", "timestamp", "ts", "time"}
FADES = [0, 10, 50, 200, 500]


def _write_wav(path: Path, seed: int, words: list[TranscriptWord]) -> None:
    audio = np.random.default_rng(seed).normal(0.0, 0.0003, DUR * SR)
    for word in words:
        if word.text != "um":
            first, count = round(word.start * SR), round(0.35 * SR)
            audio[first : first + count] += 0.2 * np.sin(2 * np.pi * 180 * np.arange(count) / SR)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, SR, 0, "NONE", "NONE"))
        handle.writeframes((audio * 32767).astype("<i2").tobytes())


def _build(seed: int, root: Path, kind: str) -> EpisodeProject:
    rng = random.Random(seed)
    project = EpisodeProject.create("reach", str(root))
    project.timeline.duration_sec = DUR
    for index, track_id in enumerate(("host", "guest", "third")):
        words: list[TranscriptWord] = []
        at = rng.uniform(1, 4)
        gaps = [0.2, 0.7, 1.5, 2.5, 6.0] if kind != "pause" else [0.2, 0.7, 1.5]
        while at < DUR - 4:
            words.append(
                TranscriptWord(text=f"w{len(words)}", start=round(at, 3), end=round(at + 0.35, 3))
            )
            at += 0.35 + rng.choice(gaps)
        if kind == "pause" and track_id == "host":
            words = [w for w in words if not 31.0 < w.start < 48.0]
        if kind == "fillergap" and track_id == "host":
            words = [w for w in words if not 40.8 < w.start < 56.0]
        if kind == "filler" and track_id == "host":
            middle = [w for w in words if 30 < w.start < 42]
            middle[len(middle) // 2].text = "um"
        _write_wav(root / "raw" / f"{track_id}.wav", seed * 10 + index, words)
        media = MediaAsset(path=f"raw/{track_id}.wav", duration_sec=DUR, sample_rate=SR, channels=1)
        project.tracks.append(
            Track(id=track_id, label=track_id, role=TrackRole.DIALOGUE, media=media)
        )
        project.transcripts.append(Transcript(track_id=track_id, words=words))
        joins = sorted(round(rng.uniform(3, DUR - 3), 2) for _ in range(rng.randint(2, 6)))
        edges = [0.0, *joins, float(DUR)]
        fades = [rng.choice(FADES) for _ in edges]
        project.clips += [
            Clip(
                id=f"{track_id}{i}",
                track_id=track_id,
                source_start=a,
                source_end=b,
                timeline_start=a,
                fade_in_ms=fades[i],
                fade_out_ms=fades[i + 1],
            )
            for i, (a, b) in enumerate(itertools.pairwise(edges))
        ]
    host = project.transcripts[0].words
    middle = [w for w in host if 30 < w.start < 42]
    if kind == "fillergap":
        start, end, reason = 42.0, 42.4, "filler:acoustic"
    elif kind == "filler":
        um = next(w for w in host if w.text == "um")
        start, end, reason = um.start, um.end, "filler:um"
    elif kind == "pause":
        start, end, reason = 40.0, 40.4, "pause:long"
    else:
        start, end, reason = middle[1].start, middle[2].end, "nl:range"
    project.edit_decisions = [
        EditDecision(
            id="cut",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=start,
            end=end,
            reason=reason,
            applied=False,
            boundary_mode="vocal_transcript_guided",
        )
    ]
    return project


def _strip(value: object) -> object:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in sorted(value.items()) if k not in NOISE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def _approved(project: EpisodeProject) -> str:
    """What approving the cut leaves for the Suggested render to read, minus the transcripts."""
    copy = project.model_copy(deep=True)
    try:
        window = resolve_pending_preview(copy, "cut", pad_sec=0.5)
        end = apply_for_suggested(copy, window, defaults=DEFAULTS)
    except Exception as error:
        return json.dumps(["raised", type(error).__name__, str(error)])
    dump = copy.model_dump(mode="json", exclude={"transcript_data"})
    return json.dumps([round(end, 6), _strip(dump)], sort_keys=True, default=str)


def _key(project: EpisodeProject) -> str:
    inputs = approve_transcript_inputs(project, project.edit_decisions[0], defaults=DEFAULTS)
    if inputs is None:
        return "all:" + project.transcript_data.model_dump_json()
    return json.dumps(inputs, sort_keys=True, default=str)


def _shift_start(delta: float) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, "start", max(0.0, w.start + delta))


def _shift_end(delta: float) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, "end", max(w.start + 0.01, w.end + delta))


def _shift_both(delta: float) -> Callable[[TranscriptWord], None]:
    def shift(w: TranscriptWord) -> None:
        w.start, w.end = max(0.0, w.start + delta), w.end + delta

    return shift


def _flip(name: str) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, name, not getattr(w, name))


def _set(name: str, value: object) -> Callable[[TranscriptWord], None]:
    return lambda w: setattr(w, name, value)


PERTURBATIONS: list[tuple[str, Callable[[TranscriptWord], None]]] = [
    ("start-2", _shift_start(-2.0)),
    ("start+0.05", _shift_start(0.05)),
    ("start+2", _shift_start(2.0)),
    ("end-0.3", _shift_end(-0.3)),
    ("end+0.3", _shift_end(0.3)),
    ("end+2", _shift_end(2.0)),
    ("both-3", _shift_both(-3.0)),
    ("both+0.1", _shift_both(0.1)),
    ("both+3", _shift_both(3.0)),
    ("suppressed", _flip("suppressed")),
    ("ignored", _flip("ignored")),
    ("hallucination", _flip("suspect_hallucination")),
    ("text-um", _set("text", "um")),
    ("text-so", _set("text", "so")),
    ("confidence", _set("confidence", 0.05)),
    ("alignment", _set("alignment_score", 0.0)),
    ("audibility", _set("audibility_status", "inaudible")),
    ("dominant", _set("dominant_track", "guest")),
    ("speaker", _set("speaker_match_track", "guest")),
    ("overlong", _set("overlong", True)),
    ("locked", _set("audibility_locked", True)),
    ("timing", _set("timing_edited", True)),
]


def _distance(project: EpisodeProject, word: TranscriptWord) -> float:
    edit = project.edit_decisions[0]
    return max(edit.start - word.end, word.start - edit.end, 0.0)


@pytest.mark.parametrize(
    ("kind", "seed"), [("range", 1), ("filler", 1), ("fillergap", 1), ("pause", 1)]
)
def test_a_transcript_change_that_alters_the_approved_cut_moves_the_key(
    tmp_path: Path, kind: str, seed: int
) -> None:
    base = _build(seed, tmp_path, kind)
    approved, key = _approved(base), _key(base)
    assert _approved(base) == approved
    assert not key.startswith("all:")
    rng = random.Random(seed)
    edit = base.edit_decisions[0]
    host = base.transcripts[0].words
    beside = [
        host.index(max((w for w in host if w.end <= edit.start), key=lambda w: w.end)),
        host.index(min((w for w in host if w.start >= edit.end), key=lambda w: w.start)),
    ]
    named = dict(PERTURBATIONS)
    cases = [
        (0, i, name, named[name])
        for i in beside
        for name in ("both+0.1", "suppressed", "ignored", "start+2")
    ]
    near = [
        (t, i, name, fn)
        for t, transcript in enumerate(base.transcripts)
        for i, word in enumerate(transcript.words)
        if _distance(base, word) < 9.0
        for name, fn in rng.sample(PERTURBATIONS, 3)
    ]
    far = [
        (t, i, name, fn)
        for t, transcript in enumerate(base.transcripts)
        for i, word in enumerate(transcript.words)
        if _distance(base, word) >= 9.0
        for name, fn in rng.sample(PERTURBATIONS, 1)
    ]
    cases += rng.sample(near, min(len(near), 24)) + rng.sample(far, min(len(far), 6))
    moved = [
        (base.transcripts[t].track_id, i, name)
        for t, i, name, fn in cases
        if _approved(changed := _perturbed(base, t, i, fn)) != approved and _key(changed) == key
    ]
    assert moved == []


def _perturbed(
    project: EpisodeProject, track: int, index: int, change: Callable[[TranscriptWord], None]
) -> EpisodeProject:
    copy = project.model_copy(deep=True)
    change(copy.transcripts[track].words[index])
    return copy


def test_a_word_beyond_every_read_leaves_the_key_and_a_near_word_moves_it(tmp_path: Path) -> None:
    project = _build(1, tmp_path, "range")
    edit = project.edit_decisions[0]
    base = _key(project)
    reach = verdict_cache.check_reach_sec(project, edit, (edit.start, edit.end), DEFAULTS)
    ramps = [c.timeline_start for c in project.clips] + [c.timeline_end for c in project.clips]
    quiet = [
        (t, i)
        for t, transcript in enumerate(project.transcripts)
        for i, word in enumerate(transcript.words)
        if _distance(project, word) > reach + 2.0
        and all(abs(word.start - edge) > 3.0 and abs(word.end - edge) > 3.0 for edge in ramps)
    ]
    assert quiet
    for t, i in quiet:
        assert _key(_perturbed(project, t, i, _flip("suppressed"))) == base
        assert _key(_perturbed(project, t, i, _shift_both(0.1))) == base
    inside = [
        (t, i)
        for t, transcript in enumerate(project.transcripts)
        for i, word in enumerate(transcript.words)
        if _distance(project, word) < reach - 1.0
    ]
    assert inside
    for t, i in inside:
        assert _key(_perturbed(project, t, i, _shift_both(0.1))) != base


def test_a_remove_that_is_not_an_ordinary_source_remove_keys_every_word(tmp_path: Path) -> None:
    project = _build(1, tmp_path, "range")
    edit = project.edit_decisions[0]
    assert approve_transcript_inputs(project, edit, defaults=DEFAULTS) is not None
    for change in (
        {"type": EditDecisionType.MUTE},
        {"timebase": "timeline"},
        {"source_id": "s1"},
    ):
        assert (
            approve_transcript_inputs(project, edit.model_copy(update=change), defaults=DEFAULTS)
            is None
        )
    project.transcripts[0].source_id = "s1"
    assert approve_transcript_inputs(project, edit, defaults=DEFAULTS) is None


def test_the_word_lookup_sorts_a_transcript_once_until_its_words_change(tmp_path: Path) -> None:
    project = _build(1, tmp_path, "range")
    edit = project.edit_decisions[0]
    words = project.transcripts[0].words
    first = approve_transcript_inputs(project, edit, defaults=DEFAULTS)
    memo = words._memo[verdict_cache.NEAR_INDEX_MEMO]
    assert approve_transcript_inputs(project, edit, defaults=DEFAULTS) == first
    assert words._memo[verdict_cache.NEAR_INDEX_MEMO] is memo
    words[0].suppressed = not words[0].suppressed
    approve_transcript_inputs(project, edit, defaults=DEFAULTS)
    assert words._memo[verdict_cache.NEAR_INDEX_MEMO] is not memo


def test_the_kept_word_after_a_filler_is_keyed_however_far_it_lies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.edits import cut_safety

    project = _build(1, tmp_path, "fillergap")
    edit = project.edit_decisions[0]
    host = project.transcripts[0].words
    after = next(w for w in host if w.start >= edit.end and w.text != "um")
    reach = verdict_cache.check_reach_sec(project, edit, (edit.start, edit.end), DEFAULTS)
    assert after.start - edit.end > reach + 5.0
    heard: list[float] = []
    real = cut_safety.edge_decays_into_valley

    def spy(cache, start, edge, word_start):
        heard.append(word_start)
        return real(cache, start, edge, word_start)

    monkeypatch.setattr(cut_safety, "edge_decays_into_valley", spy)
    _approved(project)
    assert after.start in heard
    base = _key(project)
    index = host.index(after)
    assert _key(_perturbed(project, 0, index, _shift_both(0.1))) != base
    assert _key(_perturbed(project, 0, index, _flip("suppressed"))) != base


def _words(*spans: tuple[float, float, dict[str, bool]]) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=f"w{n}", start=a, end=b, **flags)
        for n, (a, b, flags) in enumerate(spans)
    ]


def _outside(words: list[TranscriptWord], first: float, last: float) -> list[str]:
    project = EpisodeProject.create("near", "/tmp/near")
    project.transcripts.append(Transcript(track_id="host", words=words))
    return [w["text"] for w in verdict_cache._to_nearest_kept(project, "host", None, first, last)]


def test_the_left_scan_reaches_a_kept_word_beside_a_word_spanning_the_window_edge() -> None:
    words = _words((0.5, 9, {"suppressed": True}), (2, 2.4, {}), (10, 10.4, {}))
    assert _outside(words, 5.0, 6.0) == ["w1", "w2"]


def test_the_left_scan_passes_zero_length_and_ignored_words_to_a_kept_word() -> None:
    words = _words((1, 1.4, {}), (2, 2.0, {}), (3, 3.4, {"ignored": True}), (8, 8.4, {}))
    assert _outside(words, 5.0, 6.0) == ["w2", "w1", "w0", "w3"]
