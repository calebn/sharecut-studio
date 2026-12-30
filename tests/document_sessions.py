"""Seeded random host sessions, recorded for the web client's replay.

Each session is a project driven by commands drawn from :data:`DRAWS`, with what a host page
receives (each reply) and what a page loaded at that moment holds (each full state).
``randomSessions.test.ts`` feeds the replies to the real client and compares the two.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.models import (
    Clip,
    EditMode,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.document.boundary import TrimBoundaryTarget, boundary_context

Command = tuple[str, dict[str, Any]]
Draw = Callable[[random.Random, EpisodeProject], Command | None]

# Ids a JavaScript object would list in another order than the project does.
TRACKS = (("10", TrackRole.DIALOGUE), ("2", TrackRole.DIALOGUE), ("bed", TrackRole.MUSIC))
SECONDS = 10


def build(workspace: Path, silence: Callable[[Path], None], *, take: bool) -> Path:
    project = EpisodeProject.create("session", str(workspace))
    project.ensure_dirs()
    for name in ("10", "2", "bed", "take"):
        silence(workspace / "raw" / f"{name}.wav")
    project.tracks = [
        Track(
            id=ident,
            label=ident,
            role=role,
            media=MediaAsset(path=f"raw/{ident}.wav", duration_sec=30.0),
        )
        for ident, role in TRACKS
    ]
    project.clips = [
        Clip(id=f"c{ident}", track_id=ident, source_start=0, source_end=SECONDS, timeline_start=0)
        for ident, _ in TRACKS
    ]
    project.transcripts = [
        Transcript(track_id="10", words=_words("a", 0.1)),
        Transcript(track_id="2", words=_words("b", 0.6)),
    ]
    if take:
        project.sources = [SourceRecording(id="take", path="raw/take.wav", speaker="10")]
        project.clips.append(
            Clip(
                id="ctake",
                track_id="10",
                source_start=0,
                source_end=SECONDS,
                timeline_start=SECONDS,
                source_id="take",
            )
        )
        project.transcripts.append(
            Transcript(track_id="10", source_id="take", words=_words("t", 0.2))
        )
    rebuild_combined(project, defaults=load_defaults())
    return save_project(project)


def _words(prefix: str, offset: float) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            text=f"{prefix}{i}{'.' if i % 4 == 3 else ''}",
            start=round(i + offset, 3),
            end=round(i + offset + 0.3, 3),
            confidence=0.2 if i % 3 == 0 else 0.9,
        )
        for i in range(SECONDS)
    ]


def _at(rng: random.Random, project: EpisodeProject) -> float:
    end = max((clip.timeline_end for clip in project.clips), default=2.0)
    return round(rng.uniform(0.2, max(end - 1.5, 0.3)), 2)


def _track(rng: random.Random, project: EpisodeProject) -> str:
    return rng.choice(project.tracks).id


def _word(rng: random.Random, project: EpisodeProject) -> dict[str, Any]:
    transcript = rng.choice([t for t in project.transcripts if t.words])
    source = {"source_id": transcript.source_id} if transcript.source_id else {}
    return {
        "track_id": transcript.track_id,
        "word_index": rng.randrange(len(transcript.words)),
        **source,
    }


def _span(rng: random.Random, project: EpisodeProject, length: int = 1) -> dict[str, Any]:
    word = _word(rng, project)
    first = word.pop("word_index")
    return {**word, "start_word_index": first, "end_word_index": first + length - 1}


def _cut(rng: random.Random, project: EpisodeProject) -> Command:
    at = _at(rng, project)
    starts = [at, at + 1.6, at + 3.1][: rng.choice((1, 1, 1, 3))]
    lanes = rng.choice((["10"], ["2"], ["10", "2"], ["10", "2", "bed"]))
    intervals = [RangeInterval(start=s, end=s + rng.choice((0.2, 0.5, 1.3))) for s in starts]
    target = build_range_target(project, intervals, lanes)
    targets = [target.model_dump(mode="json")]
    payload = {"action": "cut", "mode": "ripple", "targets": targets}
    return "EditSelectedRange", {**payload, "override_audio_checks": True}


def _history(kind: str) -> Draw:
    def draw(rng: random.Random, project: EpisodeProject) -> Command:
        return kind, {"expected_head_id": project.history.head_id()}

    return draw


def _go_back(rng: random.Random, project: EpisodeProject) -> Command | None:
    entries = project.history.entries
    if not entries:
        return None
    return "RestoreHistory", {
        "target": {"entry_id": rng.choice(entries).id},
        "expected_head_id": project.history.head_id(),
    }


def _clip(kind: str, fields: Callable[[random.Random], dict[str, Any]]) -> Draw:
    def draw(rng: random.Random, project: EpisodeProject) -> Command | None:
        if not project.clips:
            return None
        return kind, {"clip_id": rng.choice(project.clips).id, **fields(rng)}

    return draw


def _gain(rng: random.Random, project: EpisodeProject) -> Command:
    clip = rng.choice(project.clips)
    expected = {"gain_db": clip.gain_db or 0.0}
    gain = {"clip_id": clip.id, "gain_db": rng.choice((-2.0, 1.0)), "expected": expected}
    return "SetClipGain", gain


def _on_track(kind: str, fields: Callable[[random.Random], dict[str, Any]]) -> Draw:
    return lambda rng, project: (kind, {"track_id": _track(rng, project), **fields(rng)})


def _on_word(kind: str, fields: Callable[[random.Random], dict[str, Any]]) -> Draw:
    return lambda rng, project: (kind, {**_word(rng, project), **fields(rng)})


def _on_span(kind: str, fields: Callable[[random.Random], dict[str, Any]], length: int = 1) -> Draw:
    return lambda rng, project: (kind, {**_span(rng, project, length), **fields(rng)})


def _decide(kind: str) -> Draw:
    def draw(rng: random.Random, project: EpisodeProject) -> Command | None:
        waiting = [d.id for d in project.editorial.edit_decisions if not d.applied]
        return (kind, {"ids": [rng.choice(waiting)]}) if waiting else None

    return draw


def _restore(rng: random.Random, project: EpisodeProject) -> Command | None:
    records = project.editorial.edit_log
    return ("RestoreAppliedEdit", {"ids": [rng.choice(records).id]}) if records else None


def _delete_chapter(rng: random.Random, project: EpisodeProject) -> Command | None:
    if not project.editorial.chapters:
        return None
    chapter = rng.choice(project.editorial.chapters)
    return "DeleteChapter", {"time": chapter.time, "title": chapter.title}


def _delete_comment(rng: random.Random, project: EpisodeProject) -> Command | None:
    return (
        ("DeleteComment", {"comment_id": rng.choice(project.comments).id})
        if project.comments
        else None
    )


def _stage_range(rng: random.Random, project: EpisodeProject) -> Command:
    at = _at(rng, project)
    return "StageTimeRangeCut", {
        "track_id": rng.choice(("10", "2")),
        "start": at,
        "end": at + rng.choice((0.7, 2.2)),
        "review_required": True,
    }


def _comment(rng: random.Random, project: EpisodeProject) -> Command:
    at = _at(rng, project)
    return "AddComment", {"body": "note", "author": "me", "timeline_start": at}


def _envelope(rng: random.Random, project: EpisodeProject) -> Command:
    track = _track(rng, project)
    held = next((e for e in project.mix.automation_envelopes if e.track_id == track), None)
    points = [
        {"id": f"p{i}", "time": float(i), "value": rng.choice((0.5, 1.0))}
        for i in range(rng.randrange(1, 4))
    ]
    expected = [p.model_dump(mode="json") for p in held.points] if held else []
    return "SetEnvelope", {"track_id": track, "points": points, "expected_points": expected}


DRAWS: dict[str, Draw] = {
    "cut": _cut,
    "cut_more": _cut,
    "cut_again": _cut,
    "undo": _history("UndoHistory"),
    "redo": _history("RedoHistory"),
    "go_back": _go_back,
    "reorder": _on_track("ReorderTrack", lambda r: {"index": r.randrange(3)}),
    "fader": _on_track("SetTrackFader", lambda r: {"fader_db": r.choice((-3.0, 0.0, 2.0))}),
    "mute": _on_track("SetTrackMute", lambda r: {"muted": r.random() < 0.6}),
    "label": _on_track(
        "SetTrackMeta", lambda r: {"label": f"L{r.randrange(9)}", "speaker": f"S{r.randrange(3)}"}
    ),
    "effect": _on_track("AddEffect", lambda r: {"effect": "highpass"}),
    "bypass": _on_track(
        "SetEffectBypass", lambda r: {"effect_index": 0, "bypass": r.random() < 0.5}
    ),
    "envelope": _envelope,
    "join": _clip(
        "SetJoinMode", lambda r: {"join_in_mode": r.choice(("fade", "crossfade", "cut"))}
    ),
    "gain": _gain,
    "delete": _clip("DeleteClip", lambda r: {"mode": r.choice(("ripple", "gap"))}),
    "split": lambda r, p: ("SplitAtTime", {"at_time": _at(r, p)}),
    "gap": lambda r, p: ("InsertGap", {"at_time": _at(r, p), "duration_sec": 0.5}),
    "correct": _on_word("CorrectTranscriptWord", lambda r: {"text": f"x{r.randrange(99)}"}),
    "phrase": _on_span("CorrectTranscriptPhrase", lambda r: {"text": "two words"}),
    "join_words": _on_span("CorrectTranscriptPhrase", lambda r: {"text": "one"}, 2),
    "suppress": _on_word("SetTranscriptWordSuppressed", lambda r: {"suppressed": r.random() < 0.7}),
    "ignore": _on_span("SetTranscriptWordsIgnored", lambda r: {"ignored": r.random() < 0.7}, 2),
    "stage_words": _on_span("StageWordsCut", lambda r: {"review_required": True}, 2),
    "stage_range": _stage_range,
    "approve": _decide("ApproveEdits"),
    "reject": _decide("RejectEdits"),
    "restore": _restore,
    "chapter": lambda r, p: ("AddChapter", {"time": _at(r, p), "title": f"c{r.randrange(999)}"}),
    "delete_chapter": _delete_chapter,
    "comment": _comment,
    "delete_comment": _delete_comment,
    "social": lambda r, p: ("AddSocialClip", {"track_id": "10", "start": 1.0, "end": 3.0}),
    "skip": lambda r, p: ("SetDeliverSkip", {"output": "feed", "skip": r.random() < 0.6}),
    "rename": lambda r, p: ("RenameProject", {"name": f"n{r.randrange(99)}"}),
    "snapshot": lambda r, p: ("SaveSnapshot", {"name": f"s{r.randrange(99)}"}),
}


# A plain list, then held cuts whose unsure words later commands renumber.
OPENING: tuple[Command, ...] = (
    ("SetDeliverSkip", {"output": "chapters", "skip": True}),
    *(
        (
            "StageWordsCut",
            {
                "track_id": track,
                "start_word_index": 6,
                "end_word_index": 7,
                "review_required": True,
            },
        )
        for track in ("10", "2")
    ),
)


def _fixed(kind: str, payload: dict[str, Any]) -> Draw:
    return lambda rng, project: (kind, payload)


def _ripple_or_gap(mode: str, start: float) -> Draw:
    def draw(rng: random.Random, project: EpisodeProject) -> Command:
        interval = [RangeInterval(start=start, end=start + 0.2)]
        # One lane: a target lists its clips by id, and ids made by cuts are random.
        target = build_range_target(project, interval, ["10"])
        payload = {"action": "cut", "mode": mode, "targets": [target.model_dump(mode="json")]}
        return "EditSelectedRange", {**payload, "override_audio_checks": True}

    return draw


def _move_last(rng: random.Random, project: EpisodeProject) -> Command:
    clip = max((c for c in project.clips if c.track_id == "bed"), key=lambda c: c.timeline_start)
    move = {"clip_id": clip.id, "track_id": "bed", "timeline_start": clip.timeline_start + 20}
    return "MoveClips", {"clips": [move]}


def _trim_last(rng: random.Random, project: EpisodeProject) -> Command:
    clip = max((c for c in project.clips if c.track_id == "bed"), key=lambda c: c.timeline_start)
    target = TrimBoundaryTarget(clip_id=clip.id, edge="out", mode=EditMode.GAP)
    token = boundary_context(project, target, defaults=load_defaults()).token
    edge = {"clip_id": clip.id, "edge": "out", "source_sec": clip.source_end - 0.5}
    return "TrimClipEdge", {**edge, "mode": "gap", "expected_token": token}


def _with_undo_and_redo(*steps: Draw) -> tuple[Draw, ...]:
    return tuple(x for step in steps for x in (step, DRAWS["undo"], DRAWS["redo"]))


# Cuts that a stack of Undos takes back, more than the client's held word versions.
DEEP = 18


# A page opens after the first command. A mute leaves the open pages' rows as they were, so
# that page differs from them.
SCRIPTS: dict[Any, tuple[Command | Draw, ...]] = {
    "late": (
        ("SetTrackMute", {"track_id": "10", "muted": True}),
        ("SetTrackMute", {"track_id": "10", "muted": False}),
        ("AddChapter", {"time": 1.0, "title": "c"}),
        ("AddChapter", {"time": 2.0, "title": "d"}),
    ),
    "moves": _with_undo_and_redo(
        _ripple_or_gap("ripple", 2.0),
        _ripple_or_gap("gap", 4.0),
        _move_last,
        _trim_last,
        _fixed("SetTrackFader", {"track_id": "10", "fader_db": -3.0}),
        _fixed("AddChapter", {"time": 1.0, "title": "c"}),
        _fixed(
            "StageTimeRangeCut",
            {"track_id": "10", "start": 5.0, "end": 5.7, "review_required": True},
        ),
        _fixed("AddTrack", {"label": "new"}),
    ),
    "stack": (
        *(_ripple_or_gap("ripple", 0.3 + 0.25 * n) for n in range(DEEP)),
        *(DRAWS["undo"] for _ in range(DEEP)),
    ),
}


def draw(rng: random.Random, path: Path, step: int) -> Command | None:
    """The next command, or None when what was drawn has nothing to act on."""
    if step < len(OPENING):
        return OPENING[step]
    try:
        return DRAWS[rng.choice(list(DRAWS))](rng, load_project(path))
    except IndexError:  # no clip or word is left to choose
        return None
