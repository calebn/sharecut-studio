"""A source cut writes a private candidate and nothing else: the input project stays untouched.

``_cut_copy`` shares every section the write path leaves alone, so a writer that reaches one
would change the project the caller still holds (the published one, a held cut's base, the
re-pass base). These tests hash the input around each shape of cut and pin which sections
the candidate shares and which it owns.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import math
import random
import uuid
import wave
from array import array
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits import cut_application, cut_effects, edit_log_archive, transcript_cuts
from podcast_mcp.edits.audio_check_override import audio_check_override
from podcast_mcp.edits.cut_application import (
    TimelineCut,
    _apply_mute_edit,
    _apply_source_remove,
    _checked_trim,
    _range_candidate,
    apply_lower,
    apply_prefix_edits,
    apply_timeline_cut,
    apply_trim,
    approve_edits,
)
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_speech import UnconfirmedCutSpeech
from podcast_mcp.edits.edit_plan import apply_edit_plan
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, plan_trim
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.transcript_cuts import add_remove_decision
from podcast_mcp.engines import audio_audit, render_invalidations, timeline_render
from podcast_mcp.engines.audio_audit import (
    _without_transcript_gate,
    analyze_gate_overreach,
    build_track_rms_caches,
)
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.models import (
    AppliedEditRecord,
    ArchivedTranscriptWord,
    ChapterMarker,
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    MediaAsset,
    ProcessingChain,
    ProcessingEffect,
    TimelineComment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    TranscriptWords,
    save_project,
)
from podcast_mcp.models.episode import (
    ClipBleedRestore,
    ClipOffSpeakerMuteRegion,
    CutIntent,
    ExactRangeTarget,
    RangeInterval,
    RoomToneFill,
    SourceSpan,
    SpeakerIngestAlignment,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.util.coded_error import CodedValueError

RATE = 16_000
SPAN = 5
DURATION = 60


def _tone(path: Path, hz: int) -> None:
    """Speech-like bursts: 3.5 s of tone then 1.5 s of faint room noise, on both tracks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = random.Random(hz)
    samples = array(
        "h",
        (
            int(2000 * math.sin(2 * math.pi * hz * i / RATE))
            if (i / RATE) % SPAN < 3.5
            else noise.randint(-12, 12)
            for i in range(RATE * DURATION)
        ),
    )
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())


def _edit(name: str, start: float, end: float, *, reason="nl:range", **fields) -> EditDecision:
    return EditDecision(
        id=name,
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=start,
        end=end,
        reason=reason,
        applied=False,
        boundary_mode="vocal_transcript_guided",
        boundary_intent=CutIntent.PROGRAMMATIC,
        **fields,
    )


def build(tmp_path: Path, *, implicit_guest: bool = False) -> ProjectWorkspace:
    """Two bursty tracks with every kind of project state a cut could be tempted to write."""
    project = EpisodeProject.create("write scope", str(tmp_path))
    project.tracks = []
    project.clips = []
    for track_id, hz in (("host", 180), ("guest", 230)):
        _tone(tmp_path / "raw" / f"{track_id}.wav", hz)
        project.tracks.append(
            Track(
                id=track_id,
                label=track_id,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(
                    path=f"raw/{track_id}.wav",
                    duration_sec=DURATION,
                    sample_rate=RATE,
                    channels=1,
                ),
            )
        )
        if track_id == "guest" and implicit_guest:
            continue
        project.clips.extend(
            Clip(
                id=f"{track_id}{half}",
                track_id=track_id,
                source_start=half * DURATION / 2,
                source_end=(half + 1) * DURATION / 2,
                timeline_start=half * DURATION / 2,
            )
            for half in (0, 1)
        )
    project.timeline.duration_sec = DURATION
    for clip in project.clips:
        if clip.id.endswith("1"):
            clip.off_speaker_mute_regions = [ClipOffSpeakerMuteRegion(start_s=40.0, end_s=40.2)]
            clip.bleed_restore = ClipBleedRestore(
                source_sha256="c" * 64, regions=[SourceSpan(start_s=45.0, end_s=45.5)]
            )
    project.clips[1].mute_regions = [
        ClipMuteRegion(start_s=33.0, end_s=33.4, fill=RoomToneFill(start_s=1.0, end_s=1.4))
    ]
    project.meta.ingest_alignment = {"host:host": SpeakerIngestAlignment(align_method="manual")}
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(
                    text=f"w{block}_{k}",
                    start=block * SPAN + 0.25 * k + 0.02,
                    end=block * SPAN + 0.25 * k + 0.2,
                )
                for block in range(DURATION // SPAN)
                for k in range(14)
            ]
            + [
                TranscriptWord(text=f"um{block}", start=block * SPAN + 3.9, end=block * SPAN + 4.1)
                for block in range(DURATION // SPAN)
                if track_id == "host"
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=0, word=TranscriptWord(text="gone", start=0.0, end=0.01)
                )
            ],
        )
        for track_id in ("host", "guest")
    ]
    project.editorial.edit_log = [
        AppliedEditRecord(id="alog_old", applied_at="2026-01-01T00:00:00+00:00", operation="seed")
    ]
    project.chapters = [ChapterMarker(time=t, title=f"c{t}") for t in (2.0, 20.0, 50.0)]
    project.comments = [
        TimelineComment(
            id=f"k{t}",
            body="note",
            author="me",
            created_at="2026-01-01T00:00:00+00:00",
            timeline_start=t,
            timeline_end=t + 1,
        )
        for t in (1.0, 12.0, 41.0)
    ]
    project.render.last_completed_step = "propose"
    project.render.reconciliation_stale = True
    project.edit_decisions = [
        _edit("pending-a", 8.8, 9.2),
        _edit("pending-b", 33.8, 34.2),
    ]
    return ProjectWorkspace.open(save_project(project))


def digest(project: EpisodeProject) -> str:
    return hashlib.sha256(project.model_dump_json().encode()).hexdigest()


# (name, edit, whether the fixture drops the guest's clip). A cut in the silence between bursts
# applies; a cut inside a burst is peer speech on the other track and is held.
SHAPES = {
    "applied": (lambda: _edit("cut", 3.8, 4.2), False),
    "held": (lambda: _edit("cut", 1.0, 1.5), False),
    "punch": (lambda: _edit("cut", 3.8, 4.2, scope="track"), False),
    "room_tone_pad": (lambda: _edit("cut", 3.8, 4.2, replace_gap_sec=0.3), False),
    "implicit_clip": (lambda: _edit("cut", 3.8, 4.2), True),
}


@pytest.mark.parametrize("record_log", [False, True])
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_source_cut_leaves_its_input_project_unchanged(tmp_path, shape, record_log):
    make, implicit = SHAPES[shape]
    ws = build(tmp_path, implicit_guest=implicit)
    project = ws.project
    before = digest(project)

    result = _apply_source_remove(
        project, make(), defaults=ws.effective_config(), batch=(), record_log=record_log
    )

    assert digest(project) == before
    assert project.render.last_completed_step == "propose"
    if shape == "held":
        assert isinstance(result, CutScopeHold)
    else:
        candidate, report = result
        assert digest(candidate) != before
        logged = len(candidate.editorial.edit_log) - len(project.editorial.edit_log)
        assert (logged > 0) is record_log
        if shape == "room_tone_pad":
            assert report[3]["pad_samples"]
        if shape == "implicit_clip":
            assert any(c.track_id == "guest" for c in candidate.clips)


@pytest.mark.parametrize("shape", sorted(set(SHAPES) - {"held"}))
def test_the_candidate_owns_the_sections_a_cut_writes_and_shares_the_rest(tmp_path, shape):
    make, implicit = SHAPES[shape]
    ws = build(tmp_path, implicit_guest=implicit)
    project = ws.project

    candidate, _ = _apply_source_remove(
        project, make(), defaults=ws.effective_config(), batch=(), record_log=False
    )

    for name in ("mix", "render", "social", "history", "document_sync"):
        assert getattr(candidate, name) is getattr(project, name), name
    for name in (
        "retained_bleed_alignments",
        "sound_actions",
        "speaker_splits",
        "record_sessions",
        "session_suggestions",
    ):
        assert getattr(candidate.editorial, name) is getattr(project.editorial, name), name
    assert candidate.review.versions is project.review.versions
    assert candidate.sources is not project.sources
    assert candidate.sources == project.sources
    assert candidate.transcript_data is not project.transcript_data
    assert candidate.timeline is not project.timeline
    assert candidate.timeline.clips is not project.timeline.clips
    assert candidate.editorial is not project.editorial
    assert candidate.editorial.edit_decisions is not project.editorial.edit_decisions
    assert candidate.editorial.chapters is not project.editorial.chapters
    assert candidate.review.comments is not project.review.comments
    assert candidate.meta.ingest_alignment is not project.meta.ingest_alignment
    original_clips = {id(clip) for clip in project.clips}
    assert not original_clips & {id(clip) for clip in candidate.clips}
    for mine, theirs in zip(candidate.transcripts, project.transcripts, strict=True):
        assert mine is not theirs
        assert mine.words is not theirs.words
        assert mine.archived_words is not theirs.archived_words
        assert mine.archived_words[0] is theirs.archived_words[0]
    host, original = candidate.transcripts[0], project.transcripts[0]
    assert len(host.archived_words) > len(original.archived_words)
    assert len(host.words) < len(original.words)
    assert host.words[0] is original.words[0]


def test_a_held_edit_still_leaves_the_pending_decisions_as_they_were(tmp_path):
    ws = build(tmp_path)
    project = ws.project
    decisions = list(project.edit_decisions)
    fields = [d.model_dump_json() for d in decisions]

    _apply_source_remove(
        project, _edit("cut", 1.0, 1.5), defaults=ws.effective_config(), batch=(), record_log=False
    )

    assert project.edit_decisions == decisions
    assert [d.model_dump_json() for d in decisions] == fields
    assert all(a is b for a, b in zip(project.edit_decisions, decisions, strict=True))


def test_a_write_to_a_decision_after_the_cut_does_not_reach_the_candidate(tmp_path):
    """``_apply_auto_removes`` rewrites the decision it was handed after the cut."""
    ws = build(tmp_path)
    project = ws.project
    pending = project.edit_decisions[0]

    candidate, _ = _apply_source_remove(
        project, _edit("cut", 3.8, 4.2), defaults=ws.effective_config(), batch=(), record_log=False
    )
    pending.replace_gap_sec = 0.9
    pending.start = 8.0

    mirrored = next(d for d in candidate.edit_decisions if d.id == pending.id)
    assert mirrored is not pending
    assert mirrored.replace_gap_sec is None
    assert mirrored.start == 8.8


def _spy_copies(monkeypatch):
    """Every ``_cut_copy`` made: (source, its copy, digest of the source at that moment)."""
    made: list[tuple[EpisodeProject, EpisodeProject, str]] = []
    real = cut_application._cut_copy

    def spy(project):
        duplicate = real(project)
        made.append((project, duplicate, digest(project)))
        return duplicate

    monkeypatch.setattr(cut_application, "_cut_copy", spy)
    return made


def _batch(ws: ProjectWorkspace, edits: list[EditDecision]) -> EpisodeProject:
    project = ws.project.model_copy(deep=True)
    project.edit_decisions = edits
    return project


def test_a_batch_with_held_applied_and_padded_cuts_never_changes_the_project_it_approves(
    tmp_path, monkeypatch
):
    ws = build(tmp_path)
    ids = ["applied", "held", "padded", "punch"]
    project = _batch(
        ws,
        [
            _edit("applied", 3.8, 4.2),
            _edit("held", 31.0, 31.5),
            _edit("padded", 23.8, 24.2, replace_gap_sec=0.3),
            _edit("punch", 43.8, 44.2, scope="track"),
        ],
    )
    published = digest(project)
    made = _spy_copies(monkeypatch)
    held: list = []

    applied = approve_edits(project, ids, defaults=ws.effective_config(), held_out=held)

    assert applied == 3
    assert [h.edit_id for h in held] == ["held"]
    assert made[0][0] is project
    for source, _copy, source_digest in made[1:]:
        assert digest(source) == source_digest
    assert digest(project) != published


def test_a_forced_re_pass_leaves_the_mute_base_it_restarts_from_unchanged(tmp_path, monkeypatch):
    """An applied cut beside a newly held one starts the pass over from ``mute_base``."""
    ws = build(tmp_path)
    ids = ["near-applied", "near-held"]
    project = _batch(ws, [_edit("near-applied", 3.8, 4.2), _edit("near-held", 2.9, 3.4)])
    made = _spy_copies(monkeypatch)
    held: list = []

    approve_edits(project, ids, defaults=ws.effective_config(), held_out=held)

    base = made[1][1]
    restarts = [entry for entry in made if entry[0] is base]
    assert len(restarts) >= 2, "the held cut beside an applied one must force a second pass"
    assert {digest(src) for src, _c, _d in restarts} == {restarts[0][2]}
    assert digest(base) == restarts[0][2]
    assert {h.edit_id for h in held} == {"near-held", "near-applied"}


@pytest.mark.parametrize("shape", ["applied", "punch", "room_tone_pad", "implicit_clip"])
def test_a_cut_adds_archive_entries_without_touching_the_ones_it_shares(tmp_path, shape):
    """Words and archive entries are shared objects, so a cut must only append and replace."""
    make, implicit = SHAPES[shape]
    ws = build(tmp_path, implicit_guest=implicit)
    project = ws.project
    entries = [list(t.archived_words) for t in project.transcripts]
    entry_dumps = [[e.model_dump() for e in group] for group in entries]
    word_dumps = [[w.model_dump() for w in t.words] for t in project.transcripts]

    candidate, _ = _apply_source_remove(
        project, make(), defaults=ws.effective_config(), batch=(), record_log=True
    )

    for mine, shared, dumps in zip(candidate.transcripts, entries, entry_dumps, strict=True):
        assert all(a is b for a, b in zip(mine.archived_words, shared, strict=False))
        assert [e.model_dump() for e in shared] == dumps
    host = candidate.transcripts[0]
    assert len(host.archived_words) > len(entries[0])
    assert [[w.model_dump() for w in t.words] for t in project.transcripts] == word_dumps
    survivors = {id(w) for t in project.transcripts for w in t.words}
    assert all(id(w) in survivors for t in candidate.transcripts for w in t.words)


_WORD_LIST_WRITERS = (
    "__setitem__",
    "__delitem__",
    "__iadd__",
    "__imul__",
    "append",
    "extend",
    "insert",
    "pop",
    "remove",
    "clear",
    "sort",
    "reverse",
)


def _guard_list_writer(name: str, live: set[int]) -> Callable[..., Any]:
    real = getattr(TranscriptWords, name)

    def guarded(self, *args, **kwargs):
        if id(self) in live:
            raise AssertionError(f"a live word list took {name} during approve")
        return real(self, *args, **kwargs)

    return guarded


@contextmanager
def _no_word_writes(monkeypatch, project: EpisodeProject) -> Iterator[None]:
    """Fail on any attribute write to a word, or in-place edit of a word list of ``project``."""
    live = {id(t.words) for t in project.transcripts}

    def refuse_word(self, name, value):
        raise AssertionError(f"word {self.text!r}: {name} written during approve")

    monkeypatch.setattr(TranscriptWord, "__setattr__", refuse_word)
    for name in _WORD_LIST_WRITERS:
        monkeypatch.setattr(TranscriptWords, name, _guard_list_writer(name, live))
    yield


def _word_state(project: EpisodeProject) -> list[tuple[Any, str]]:
    """Every word and archived word object of ``project`` with its dump."""
    return [
        (obj, obj.model_dump_json())
        for t in project.transcripts
        for obj in (*t.words, *(a.word for a in t.archived_words))
    ]


def _unchanged_words(state: list[tuple[Any, str]]) -> bool:
    return all(obj.model_dump_json() == dumped for obj, dumped in state)


def _exact_range_edit(ws: ProjectWorkspace, name: str) -> EditDecision:
    spans = [RangeInterval(start=13.8, end=14.2)]
    target = ExactRangeTarget(
        intervals=spans,
        track_ids=["host"],
        clips=range_geometry(ws.project, spans, ["host"]),
        media_seals={"host": range_media_seal(ws.project, "host")},
    )
    return _edit(name, 13.8, 14.2).model_copy(
        update={"exact_range": target, "timebase": "timeline"}
    )


def _mute(name: str, start: float, end: float) -> EditDecision:
    return _edit(name, start, end).model_copy(update={"type": EditDecisionType.MUTE})


def _split(name: str, at: float) -> EditDecision:
    return _edit(name, at, at).model_copy(
        update={"type": EditDecisionType.SPLIT, "timebase": "timeline"}
    )


# name -> (batch edits given the workspace, keep held_out, outcome)
APPROVE_SHAPES: dict[str, tuple[Callable[[ProjectWorkspace], list[EditDecision]], bool, str]] = {
    "remove_only": (lambda ws: [_edit("x", 3.8, 4.2)], False, "applies"),
    "held": (lambda ws: [_edit("x", 1.0, 1.5)], False, "raises_scope"),
    "held_partial": (
        lambda ws: [_edit("x", 3.8, 4.2), _edit("y", 31.0, 31.5)],
        True,
        "applies",
    ),
    "partial_mix": (
        lambda ws: [
            _edit("x", 3.8, 4.2),
            _edit("held", 31.0, 31.5),
            _edit("padded", 23.8, 24.2, replace_gap_sec=0.3),
            _edit("punch", 43.8, 44.2, scope="track"),
        ],
        True,
        "applies",
    ),
    "mute_mix": (
        lambda ws: [_mute("m", 13.8, 14.2), _edit("x", 3.8, 4.2), _edit("z", 33.8, 34.2)],
        False,
        "applies",
    ),
    "exact_range": (
        lambda ws: [_exact_range_edit(ws, "r"), _edit("x", 3.8, 4.2)],
        False,
        "applies",
    ),
    "split": (lambda ws: [_split("s", 30.5), _edit("x", 3.8, 4.2)], False, "applies"),
    "padded": (lambda ws: [_edit("x", 3.8, 4.2, replace_gap_sec=0.3)], False, "applies"),
    "pause": (
        lambda ws: [_edit("x", 3.8, 4.2, reason="pause:long", replace_gap_sec=0.3)],
        True,
        "applies",
    ),
    "stale_partial": (
        lambda ws: [_edit("stale", 3.8, 4.2), _edit("ok", 33.8, 34.2)],
        True,
        "applies",
    ),
    "stale_raises": (lambda ws: [_edit("stale", 3.8, 4.2)], False, "raises_stale"),
    "receipts_raise": (lambda ws: [_edit("x", 3.8, 4.2)], False, "raises_receipts"),
}


def _approve_shape(ws: ProjectWorkspace, shape: str, monkeypatch):
    """Approve the shape's batch under the write barrier: (batch project, result, word state)."""
    make, partial, outcome = APPROVE_SHAPES[shape]
    project = _batch(ws, make(ws))
    if shape.startswith("stale"):
        project.clips = [c for c in project.clips if c.id != "host0"]
    if outcome == "raises_receipts":
        real = cut_effects.complete_effect_receipts

        def last_check_fails(before, candidate, *args, **kwargs):
            if before is project:
                return [CutScopeHold("x", (), "operation_scope")]
            return real(before, candidate, *args, **kwargs)

        monkeypatch.setattr(cut_effects, "complete_effect_receipts", last_check_fails)
    state = _word_state(project)
    ids = [e.id for e in project.edit_decisions]
    held_out: list | None = [] if partial else None
    with _no_word_writes(monkeypatch, project):
        if outcome.startswith("raises"):
            with pytest.raises((ScopeChangedAtApproval, CodedValueError)) as raised:
                approve_edits(project, ids, defaults=ws.effective_config(), held_out=held_out)
            return project, raised.value, state
        applied = approve_edits(project, ids, defaults=ws.effective_config(), held_out=held_out)
    return project, applied, state


@pytest.mark.parametrize("shape", sorted(APPROVE_SHAPES))
def test_approving_writes_no_word_or_word_list_it_shares_with_the_project(
    tmp_path, monkeypatch, shape
):
    ws = build(tmp_path)

    _project, result, state = _approve_shape(ws, shape, monkeypatch)

    assert state
    assert _unchanged_words(state)
    if APPROVE_SHAPES[shape][2] == "applies":
        assert result >= 1


@pytest.mark.parametrize(
    "shape", sorted(s for s, (_m, _p, outcome) in APPROVE_SHAPES.items() if outcome != "applies")
)
def test_a_hold_or_raise_leaves_the_published_project_as_it_was(tmp_path, monkeypatch, shape):
    ws = build(tmp_path)
    make, _partial, _outcome = APPROVE_SHAPES[shape]
    probe = _batch(ws, make(ws))
    if shape.startswith("stale"):
        probe.clips = [c for c in probe.clips if c.id != "host0"]
    expected = digest(probe)
    del probe

    project, error, _state = _approve_shape(ws, shape, monkeypatch)

    assert digest(project) == expected
    assert isinstance(error, ScopeChangedAtApproval | CodedValueError)


def test_a_retry_on_the_snapshot_after_a_raise_matches_a_first_try_on_a_fresh_one(tmp_path):
    """``apply_for_suggested`` approves again on the snapshot it just saw raise."""
    ws = build(tmp_path)
    fresh = _batch(ws, [_edit("x", 1.0, 1.5)])
    retried = copy.deepcopy(fresh)
    defaults = ws.effective_config()

    with audio_check_override("preview", "preview"):
        approve_edits(fresh, ["x"], defaults=defaults)
    with pytest.raises(ScopeChangedAtApproval):
        approve_edits(retried, ["x"], defaults=defaults)
    with audio_check_override("preview", "preview"):
        approve_edits(retried, ["x"], defaults=defaults)

    assert [t.model_dump_json() for t in retried.transcripts] == [
        t.model_dump_json() for t in fresh.transcripts
    ]
    assert [c.model_dump_json(exclude={"id"}) for c in retried.clips] == [
        c.model_dump_json(exclude={"id"}) for c in fresh.clips
    ]


def _prefix_batch(ws: ProjectWorkspace) -> EpisodeProject:
    return _batch(
        ws,
        [
            _mute("filler-mute", 13.8, 14.2).model_copy(update={"reason": "filler:um"}),
            _edit("filler-ok", 3.8, 4.2, reason="filler:uh"),
            _edit("filler-held", 31.0, 31.5, reason="filler:er"),
            _edit("filler-review", 23.8, 24.2, reason="filler:um").model_copy(
                update={"review_required": True}
            ),
            _edit("nl-kept", 43.8, 44.2, reason="nl:range"),
        ],
    )


def test_apply_prefix_edits_empty_fast_path_makes_no_copies(tmp_path, monkeypatch):
    ws = build(tmp_path)
    project = _batch(
        ws,
        [
            _edit("review", 3.8, 4.2, reason="filler:um").model_copy(
                update={"review_required": True}
            ),
            _edit("other", 8.8, 9.2, reason="nl:range"),
            _edit("unplayed", 900.0, 901.0, reason="filler:um"),
        ],
    )
    before = digest(project)
    made = _spy_copies(monkeypatch)
    deep_calls: list[bool] = []
    real_model_copy = EpisodeProject.model_copy

    def spy_model_copy(self, *, update=None, deep=False):
        if deep:
            deep_calls.append(True)
        return real_model_copy(self, update=update, deep=deep)

    monkeypatch.setattr(EpisodeProject, "model_copy", spy_model_copy)

    assert (
        apply_prefix_edits(project, "filler:", config_key="tighten", defaults=ws.effective_config())
        == 0
    )
    assert made == []
    assert deep_calls == []
    assert digest(project) == before

    project.edit_decisions = []
    assert (
        apply_prefix_edits(project, "filler:", config_key="tighten", defaults=ws.effective_config())
        == 0
    )
    assert made == []
    assert deep_calls == []


def test_apply_prefix_edits_writes_no_shared_words_and_leaves_no_aliasing(tmp_path, monkeypatch):
    ws = build(tmp_path)
    project = _prefix_batch(ws)
    before = digest(project)
    state = _word_state(project)
    made = _spy_copies(monkeypatch)

    with _no_word_writes(monkeypatch, project):
        applied = apply_prefix_edits(
            project, "filler:", config_key="tighten", defaults=ws.effective_config()
        )

    assert applied == 2
    assert state and _unchanged_words(state)
    assert digest(project) != before
    assert made[0][0] is project
    for _src, cpy, _src_digest in made:
        cpy.clips.clear()
        cpy.transcripts.clear()
        cpy.edit_decisions.clear()
    assert [e.id for e in project.edit_decisions] == ["filler-held", "filler-review", "nl-kept"]
    assert len(project.clips) >= 2
    assert len(project.transcripts) == 2


def test_apply_prefix_edits_scope_abort_leaves_published_project_untouched(tmp_path, monkeypatch):
    ws = build(tmp_path)
    project = _prefix_batch(ws)
    before = digest(project)
    state = _word_state(project)
    real = cut_effects.complete_effect_receipts

    def final_check_fails(before_proj, candidate, *args, **kwargs):
        if before_proj is project:
            return [CutScopeHold("filler-ok", (), "operation_scope")]
        return real(before_proj, candidate, *args, **kwargs)

    monkeypatch.setattr(cut_effects, "complete_effect_receipts", final_check_fails)

    with _no_word_writes(monkeypatch, project), pytest.raises(ScopeChangedAtApproval):
        apply_prefix_edits(project, "filler:", config_key="tighten", defaults=ws.effective_config())

    assert _unchanged_words(state)
    assert digest(project) == before


def test_checked_trim_and_apply_trim_keep_input_shared_sections_untouched(tmp_path, monkeypatch):
    ws = build(tmp_path)
    defaults = ws.effective_config()

    held_project = _batch(ws, [])
    held_before = digest(held_project)
    held_plan = plan_trim(held_project, "host0", "out", 26.5, EditMode.RIPPLE)
    with _no_word_writes(monkeypatch, held_project):
        with pytest.raises(UnconfirmedCutSpeech):
            _checked_trim(
                held_project,
                held_plan,
                application_intent=CutIntent.PROGRAMMATIC,
                defaults=defaults,
            )
        assert digest(held_project) == held_before
        with pytest.raises(UnconfirmedCutSpeech):
            apply_trim(
                held_project,
                held_plan,
                application_intent=CutIntent.PROGRAMMATIC,
                defaults=defaults,
            )
    assert digest(held_project) == held_before

    receipt_project = _batch(ws, [])
    receipt_before = digest(receipt_project)
    receipt_plan = plan_trim(receipt_project, "host0", "out", 28.8, EditMode.RIPPLE)
    real = cut_effects.complete_effect_receipts
    monkeypatch.setattr(
        cut_effects,
        "complete_effect_receipts",
        lambda before_proj, candidate, *args, **kwargs: (
            [CutScopeHold("host0", (), "operation_scope")]
            if before_proj is receipt_project
            else real(before_proj, candidate, *args, **kwargs)
        ),
    )
    with _no_word_writes(monkeypatch, receipt_project):
        candidate, _report, holds = _checked_trim(
            receipt_project,
            receipt_plan,
            application_intent=CutIntent.PROGRAMMATIC,
            defaults=defaults,
        )
        assert holds
        assert digest(receipt_project) == receipt_before
        assert candidate.mix is receipt_project.mix
        with pytest.raises(ScopeChangedAtApproval):
            apply_trim(
                receipt_project,
                receipt_plan,
                application_intent=CutIntent.PROGRAMMATIC,
                defaults=defaults,
            )
    assert digest(receipt_project) == receipt_before
    monkeypatch.undo()

    ok_project = _batch(ws, [])
    ok_state = _word_state(ok_project)
    ok_plan = plan_trim(ok_project, "host0", "out", 28.8, EditMode.RIPPLE)
    with _no_word_writes(monkeypatch, ok_project):
        apply_trim(
            ok_project,
            ok_plan,
            application_intent=CutIntent.HUMAN_BOUNDARIES,
            defaults=defaults,
        )
    assert _unchanged_words(ok_state)
    assert ok_project.timeline.duration_sec < DURATION


def test_apply_timeline_cut_keeps_input_untouched_on_abort_and_succeeds_without_word_writes(
    tmp_path, monkeypatch
):
    ws = build(tmp_path)
    defaults = ws.effective_config()

    held_project = _batch(ws, [])
    held_before = digest(held_project)
    held_req = TimelineCut(RippleRemoval.of([TrackExtent("host", 1.0, 1.5)]), EditMode.RIPPLE)
    with (
        _no_word_writes(monkeypatch, held_project),
        pytest.raises((ScopeChangedAtApproval, UnconfirmedCutSpeech)),
    ):
        apply_timeline_cut(
            held_project,
            held_req,
            application_intent=CutIntent.PROGRAMMATIC,
            params={},
            defaults=defaults,
        )
    assert digest(held_project) == held_before

    ok_project = _batch(ws, [])
    ok_state = _word_state(ok_project)
    ok_req = TimelineCut(RippleRemoval.of([TrackExtent("host", 3.8, 4.2)]), EditMode.RIPPLE)
    with _no_word_writes(monkeypatch, ok_project):
        apply_timeline_cut(
            ok_project,
            ok_req,
            application_intent=CutIntent.PROGRAMMATIC,
            params={},
            defaults=defaults,
        )
    assert _unchanged_words(ok_state)
    assert ok_project.timeline.duration_sec < DURATION


def test_apply_mute_edit_and_range_candidate_and_apply_lower_preserve_input_project(
    tmp_path, monkeypatch
):
    ws = build(tmp_path)
    defaults = ws.effective_config()

    mute_proj = _batch(ws, [])
    mute_before = digest(mute_proj)
    with _no_word_writes(monkeypatch, mute_proj):
        held_mute = _apply_mute_edit(mute_proj, _mute("m-held", 1.0, 1.5), defaults=defaults)
        assert isinstance(held_mute, CutScopeHold)
        candidate, _report = _apply_mute_edit(mute_proj, _mute("m-ok", 3.8, 4.2), defaults=defaults)
    assert digest(mute_proj) == mute_before
    assert candidate.mix is mute_proj.mix
    assert candidate.clips[0] is not mute_proj.clips[0]

    range_proj = _batch(ws, [])
    range_before = digest(range_proj)
    with _no_word_writes(monkeypatch, range_proj):
        range_cand = _range_candidate(range_proj, [_exact_range_edit(ws, "r")], defaults=defaults)
    assert digest(range_proj) == range_before
    assert range_cand.mix is range_proj.mix
    assert range_cand.clips[0] is not range_proj.clips[0]

    lower_proj = _batch(ws, [])
    lower_before = digest(lower_proj)
    with _no_word_writes(monkeypatch, lower_proj):
        assert not apply_lower(lower_proj, _edit("low-held", 1.0, 1.5), defaults=defaults)
        assert digest(lower_proj) == lower_before
        assert apply_lower(lower_proj, _edit("low-ok", 3.8, 4.2), defaults=defaults)
    assert digest(lower_proj) != lower_before


def test_apply_edit_plan_leaves_input_untouched_on_abort_and_writes_no_shared_words(
    tmp_path, monkeypatch
):
    ws = build(tmp_path)
    defaults = ws.effective_config()
    defaults["tighten"]["min_gap_after_filler_sec"] = 0.0

    abort_proj = _batch(ws, [])
    abort_before = digest(abort_proj)
    real = cut_effects.complete_effect_receipts

    def fail_receipts(before_proj, candidate, *args, **kwargs):
        if len(candidate.editorial.edit_log) > len(before_proj.editorial.edit_log):
            return [CutScopeHold("x", (), "operation_scope")]
        return real(before_proj, candidate, *args, **kwargs)

    monkeypatch.setattr(cut_effects, "complete_effect_receipts", fail_receipts)
    with _no_word_writes(monkeypatch, abort_proj), pytest.raises(ScopeChangedAtApproval):
        apply_edit_plan(
            abort_proj,
            [
                {
                    "track_id": "host",
                    "start": 3.8,
                    "end": 4.2,
                    "applied": True,
                    "review_required": False,
                }
            ],
            use_inaudible_opt=False,
            defaults=defaults,
        )
    assert digest(abort_proj) == abort_before

    monkeypatch.undo()
    ok_proj = _batch(ws, [])
    ok_state = _word_state(ok_proj)
    with _no_word_writes(monkeypatch, ok_proj):
        created = apply_edit_plan(
            ok_proj,
            [
                {
                    "track_id": "host",
                    "start": 3.8,
                    "end": 4.2,
                    "applied": True,
                    "review_required": False,
                }
            ],
            use_inaudible_opt=False,
            defaults=defaults,
        )
    assert len(created) == 1 and created[0].applied
    assert _unchanged_words(ok_state)


def _deterministic_ids_and_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed_now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    class FixedDatetime:
        @staticmethod
        def now(_tz=None):
            return fixed_now

    monkeypatch.setattr(edit_log_archive, "datetime", FixedDatetime)
    monkeypatch.setattr(render_invalidations, "datetime", FixedDatetime)
    counter = 0

    def next_uuid() -> uuid.UUID:
        nonlocal counter
        counter += 1
        return uuid.UUID(int=counter << 96)

    monkeypatch.setattr(uuid, "uuid4", next_uuid)


def test_edit_service_held_by_checks_preserves_workspace_and_matches_deep_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = build(tmp_path)
    edits = [
        _edit("ok", 3.8, 4.2, reason="filler:uh").model_copy(update={"review_required": True}),
        _edit("held", 31.0, 31.5, reason="filler:er").model_copy(update={"review_required": True}),
        _edit("asked", 1.0, 1.5, reason="filler:um").model_copy(update={"review_required": True}),
    ]
    ws.project.edit_decisions = [d.model_copy(deep=True) for d in edits]
    ws_deep = ProjectWorkspace.open(
        save_project(_batch(ws, [d.model_copy(deep=True) for d in edits]))
    )
    ws_deep.project.meta.workspace_dir = ws.project.meta.workspace_dir

    before = digest(ws.project)
    state = _word_state(ws.project)
    with _no_word_writes(monkeypatch, ws.project):
        held_cut, asked_cut = EditService(ws).held_by_checks()
    assert digest(ws.project) == before
    assert _unchanged_words(state)

    with monkeypatch.context() as mp:
        mp.setattr(cut_application, "_cut_copy", lambda proj: proj.model_copy(deep=True))
        held_deep, asked_deep = EditService(ws_deep).held_by_checks()
    assert held_cut == held_deep
    assert asked_cut == asked_deep
    assert ws.project.model_dump() == ws_deep.project.model_dump()

    # Exercise the ScopeChangedAtApproval exception handler in held_by_checks.
    ws_abort = build(tmp_path / "abort")
    ws_abort.project.edit_decisions = [
        _edit("lean", 3.8, 4.2, reason="filler:uh").model_copy(update={"review_required": True}),
        _edit("adjacent-held", 4.1, 4.3, reason="filler:um").model_copy(
            update={"review_required": True}
        ),
    ]
    abort_before = digest(ws_abort.project)
    abort_state = _word_state(ws_abort.project)
    with _no_word_writes(monkeypatch, ws_abort.project):
        held_abort, asked_abort = EditService(ws_abort).held_by_checks()
    assert held_abort
    assert asked_abort == []
    assert digest(ws_abort.project) == abort_before
    assert _unchanged_words(abort_state)


def test_edit_service_apply_auto_preserves_words_and_matches_deep_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Zero applied path leaves ws.project untouched.
    ws_zero = build(tmp_path / "zero")
    ws_zero.project.edit_decisions = [
        _edit("review", 3.8, 4.2, reason="filler:um").model_copy(update={"review_required": True}),
        _edit("nl", 8.8, 9.2, reason="nl:range"),
    ]
    zero_before = digest(ws_zero.project)
    zero_state = _word_state(ws_zero.project)
    with _no_word_writes(monkeypatch, ws_zero.project):
        assert EditService(ws_zero).apply_auto() == 0
    assert digest(ws_zero.project) == zero_before
    assert _unchanged_words(zero_state)

    # ScopeChangedAtApproval abort path leaves ws.project untouched.
    ws_abort = build(tmp_path / "abort")
    ws_abort.project.edit_decisions = [_edit("filler-ok", 3.8, 4.2, reason="filler:uh")]
    abort_before = digest(ws_abort.project)
    abort_state = _word_state(ws_abort.project)
    real_receipts = cut_effects.complete_effect_receipts

    def fail_final_receipts(before_proj, candidate, *args, **kwargs):
        if len(candidate.edit_decisions) < len(before_proj.edit_decisions):
            return [CutScopeHold("filler-ok", (), "operation_scope")]
        return real_receipts(before_proj, candidate, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(cut_effects, "complete_effect_receipts", fail_final_receipts)
        with _no_word_writes(mp, ws_abort.project), pytest.raises(ScopeChangedAtApproval):
            EditService(ws_abort).apply_auto()
    assert digest(ws_abort.project) == abort_before
    assert _unchanged_words(abort_state)

    # Success parity: cut_copy vs full model_copy(deep=True) produce identical project dumps.
    ws_cut = build(tmp_path / "cut")
    ws_deep = build(tmp_path / "deep")
    ws_deep.project.meta.created_at = ws_cut.project.meta.created_at
    for ws in (ws_cut, ws_deep):
        ws.project.edit_decisions = [
            _mute("filler-mute", 13.8, 14.2).model_copy(update={"reason": "filler:um"}),
            _edit("filler-ok", 3.8, 4.2, reason="filler:uh"),
            _edit("filler-held", 31.0, 31.5, reason="filler:er"),
            _edit("nl-kept", 43.8, 44.2, reason="nl:range"),
        ]
    cut_state = _word_state(ws_cut.project)
    _deterministic_ids_and_clock(monkeypatch)
    with write_grant(WriteGrantKind.DISPATCHER), _no_word_writes(monkeypatch, ws_cut.project):
        applied_cut = EditService(ws_cut).apply_auto()
    assert _unchanged_words(cut_state)

    _deterministic_ids_and_clock(monkeypatch)
    with monkeypatch.context() as mp:
        mp.setattr(cut_application, "_cut_copy", lambda proj: proj.model_copy(deep=True))
        with write_grant(WriteGrantKind.DISPATCHER):
            applied_deep = EditService(ws_deep).apply_auto()

    assert applied_cut == applied_deep == 2
    cut_dump = ws_cut.project.model_dump()
    deep_dump = ws_deep.project.model_dump()
    cut_dump["meta"]["workspace_dir"] = deep_dump["meta"]["workspace_dir"] = ""
    cut_dump["history"] = deep_dump["history"] = {}
    assert cut_dump == deep_dump


def test_add_remove_decision_preserves_input_on_abort_and_matches_deep_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_abort = build(tmp_path / "abort")
    abort_proj = _batch(ws_abort, [_edit("adj", 3.7, 3.82, reason="nl:range")])
    abort_before = digest(abort_proj)
    abort_state = _word_state(abort_proj)

    def boom_coalesce(*_args, **_kwargs):
        raise RuntimeError("coalesce failed")

    with monkeypatch.context() as mp:
        mp.setattr(transcript_cuts, "coalesce_edits", boom_coalesce)
        with _no_word_writes(mp, abort_proj), pytest.raises(RuntimeError, match="coalesce failed"):
            add_remove_decision(
                abort_proj,
                "host",
                3.8,
                4.2,
                reason="nl:range",
                use_inaudible_opt=False,
                defaults=ws_abort.effective_config(),
            )
    assert digest(abort_proj) == abort_before
    assert _unchanged_words(abort_state)

    ws_cut = build(tmp_path / "cut")
    seed = [_edit("adj", 3.7, 3.82, reason="nl:range"), _edit("other", 23.8, 24.2)]
    proj_cut = _batch(ws_cut, [d.model_copy(deep=True) for d in seed])
    proj_deep = proj_cut.model_copy(deep=True)

    defaults = ws_cut.effective_config()
    defaults["tighten"]["min_gap_after_filler_sec"] = 0.0
    cut_state = _word_state(proj_cut)

    _deterministic_ids_and_clock(monkeypatch)
    with _no_word_writes(monkeypatch, proj_cut):
        survivor_cut = add_remove_decision(
            proj_cut,
            "host",
            3.8,
            4.2,
            reason="nl:range",
            use_inaudible_opt=False,
            defaults=defaults,
        )
    assert _unchanged_words(cut_state)

    def deep_stage(project: EpisodeProject, extra: EditDecision) -> EpisodeProject:
        staged = project.model_copy(deep=True)
        staged.edit_decisions.append(extra)
        return staged

    _deterministic_ids_and_clock(monkeypatch)
    monkeypatch.setattr(transcript_cuts, "_stage_edit_decisions", deep_stage)
    survivor_deep = add_remove_decision(
        proj_deep,
        "host",
        3.8,
        4.2,
        reason="nl:range",
        use_inaudible_opt=False,
        defaults=defaults,
    )

    assert survivor_cut.model_dump() == survivor_deep.model_dump()
    assert proj_cut.model_dump() == proj_deep.model_dump()


def test_audio_audit_gate_helpers_preserve_input_and_match_deep_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = build(tmp_path)
    project = ws.project
    project.timeline.tracks[0].transcript_gate = True
    project.processing_chains = [
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="agate", params={})],
        )
    ]
    defaults = ws.effective_config()
    before = digest(project)
    state = _word_state(project)

    noise_copy = _without_transcript_gate(project, "host")
    assert digest(project) == before
    assert project.track_by_id("host").transcript_gate is True
    assert noise_copy.track_by_id("host").transcript_gate is False
    assert noise_copy.track_by_id("guest") is project.track_by_id("guest")
    assert noise_copy.transcript_data is project.transcript_data
    assert noise_copy.timeline.clips is project.timeline.clips

    deep_noise = project.model_copy(deep=True)
    deep_track = deep_noise.track_by_id("host")
    assert deep_track is not None
    deep_track.transcript_gate = False
    assert noise_copy.model_dump() == deep_noise.model_dump()
    assert noise_copy.model_dump(exclude_unset=True) == deep_noise.model_dump(exclude_unset=True)

    full_bleed_copy = _without_transcript_gate(project, "host", clear_off_speaker_mutes=True)
    assert digest(project) == before
    assert project.track_by_id("host").transcript_gate is True
    assert any(c.off_speaker_mute_regions for c in project.clips if c.track_id == "host")
    assert full_bleed_copy.track_by_id("host").transcript_gate is False
    assert all(
        not c.off_speaker_mute_regions for c in full_bleed_copy.clips if c.track_id == "host"
    )
    assert full_bleed_copy.track_by_id("guest") is project.track_by_id("guest")
    assert full_bleed_copy.clips[0] is project.clips[0]
    assert [c for c in full_bleed_copy.clips if c.track_id == "guest"] == [
        c for c in project.clips if c.track_id == "guest"
    ]
    deep_bleed = deep_noise.model_copy(deep=True)
    for clip in deep_bleed.clips:
        if clip.track_id == "host" and clip.off_speaker_mute_regions:
            clip.off_speaker_mute_regions = []
    assert full_bleed_copy.model_dump() == deep_bleed.model_dump()
    assert full_bleed_copy.model_dump(exclude_unset=True) == deep_bleed.model_dump(
        exclude_unset=True
    )

    # Parity and immutability on build_track_rms_caches(..., before_transcript_gate=True, private_copy=True).
    ungated_src = tmp_path / "raw" / "host.wav"

    def fake_render(snap: EpisodeProject, track: Track, out: Path, _cfg: Any) -> Path:
        assert snap.track_by_id(track.id) is track
        assert track.transcript_gate is False
        out.write_bytes(ungated_src.read_bytes())
        return out

    with monkeypatch.context() as mp:
        mp.setattr(timeline_render, "render_track_from_timeline", fake_render)
        with _no_word_writes(mp, project):
            caches_light = build_track_rms_caches(
                project,
                before_transcript_gate=True,
                track_ids=["host"],
                private_copy=True,
                unprocessed=False,
                defaults=defaults,
            )
        assert digest(project) == before
        assert _unchanged_words(state)

        def deep_without_gate(proj: EpisodeProject, tid: str) -> EpisodeProject:
            cpy = proj.model_copy(deep=True)
            t = cpy.track_by_id(tid)
            assert t is not None
            t.transcript_gate = False
            return cpy

        mp.setattr(audio_audit, "_without_transcript_gate", deep_without_gate)
        caches_deep = build_track_rms_caches(
            project,
            before_transcript_gate=True,
            track_ids=["host"],
            private_copy=True,
            unprocessed=False,
            defaults=defaults,
        )
    assert caches_light.get("host") is not None
    assert caches_deep.get("host") is not None
    assert (caches_light.get("host").samples == caches_deep.get("host").samples).all()

    # Parity and immutability on analyze_gate_overreach (noise-gate branch).
    monkeypatch.setattr(
        audio_audit,
        "_pre_transcript_gate_cache",
        lambda *_a, **_k: TrackRmsCache.from_recording(ungated_src),
    )
    stem = project.artifacts_dir() / "tracks" / "host.wav"
    stem.parent.mkdir(parents=True, exist_ok=True)
    stem.write_bytes(ungated_src.read_bytes())

    with _no_word_writes(monkeypatch, project):
        report_light = analyze_gate_overreach(project, "host", defaults=defaults)
    assert digest(project) == before
    assert _unchanged_words(state)

    monkeypatch.setattr(audio_audit, "_without_transcript_gate", deep_without_gate)
    report_deep = analyze_gate_overreach(project, "host", defaults=defaults)
    assert report_light == report_deep

    # Abort path when _pre_transcript_gate_cache raises still leaves input untouched.
    monkeypatch.setattr(
        audio_audit,
        "_pre_transcript_gate_cache",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("evidence missing")),
    )
    report_err = analyze_gate_overreach(project, "host", defaults=defaults)
    assert report_err["risk"] == "unknown"
    assert digest(project) == before
