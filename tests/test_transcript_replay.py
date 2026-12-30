"""Real document commands, then their replies: the words a reader builds equal a fresh read (#6503).

``transcriptReplay.test.ts`` applies the captured replies with the real client. This file
checks the same run on the server side and writes the capture:
``python tests/test_transcript_replay.py --write``.
"""

from __future__ import annotations

import json
import random
import re
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_PERSON
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.speaker_plans import SplitPlan, recording_key
from podcast_mcp.edits.speaker_split import SplitMediaIdentity
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration import sanitize_guest_document_event
from podcast_mcp.services.document import HistoryService, TranscriptService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.media.speaker_plans import SpeakerPlanService

CAPTURE = Path(__file__).parent / "fixtures" / "transcript_words" / "replay.json"
SEED = 6503


def _project(workspace: Path) -> Path:
    (workspace / "raw").mkdir(parents=True)
    project = EpisodeProject.create("replay", str(workspace))
    project.ensure_dirs()
    for track, text in (
        ("host", "one two three four five six seven eight nine ten"),
        ("guest", "red orange yellow green blue violet"),
    ):
        with wave.open(str(workspace / "raw" / f"{track}.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(b"\x01\x00" * 80_000)
        project.timeline.tracks.append(
            Track(
                id=track,
                label=track.title(),
                media=MediaAsset(path=f"raw/{track}.wav", duration_sec=10.0),
            )
        )
        project.timeline.clips.append(
            Clip(id=f"c-{track}", track_id=track, source_start=0, source_end=10, timeline_start=0)
        )
        words = [
            TranscriptWord(
                text=word,
                start=round(0.2 + i * 0.9, 3),
                end=round(0.8 + i * 0.9, 3),
                confidence=0.4 if i % 4 == 1 else 0.9,
            )
            for i, word in enumerate(text.split())
        ]
        project.transcripts.append(Transcript(track_id=track, words=words))
    rebuild_combined(project, defaults=load_defaults())
    return save_project(project)


def _split_payload(path: Path) -> dict[str, Any]:
    ws = ProjectWorkspace.open(path)
    plan = SplitPlan(
        track_id="host",
        media=SplitMediaIdentity.capture(ws.project.track_by_id("host").media),
        recording=recording_key(ws.project, "host"),
        names=["Host", "Ben"],
        attribution=SpeakerAttribution(
            speaker_count=2,
            duration=10.0,
            turns=(SpeakerTurn(0.0, 4.0, (0,), 0.9), SpeakerTurn(4.0, 10.0, (1,), 0.9)),
            backend="replay",
            method="cluster",
        ),
    )
    return {
        "track_id": "host",
        "plan_digest": SpeakerPlanService(ws).keep(plan),
        "counts": plan.counts().model_dump(),
        "names": plan.names,
        "crosstalk_mode": "owner",
        "room_tone_fill": False,
    }


class _Run:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.service = DocumentSyncService.open(path)
        self.steps: list[dict[str, Any]] = []
        self.seq = 0

    def reads(self) -> dict[str, Any]:
        return {
            phase: self.service.document_snapshot(projection=phase)
            for phase in ("full", "detail", "shell")
        }

    def step(
        self, name: str, kind: str, payload: dict[str, Any], *, sends: str = "delta"
    ) -> dict[str, Any]:
        self.seq += 1
        command = DocumentCommand(
            type=kind, payload=payload, client_id="replay", role="host", client_seq=self.seq
        )
        reply = self.service.submit(command, audience="host", actor=HOST_PERSON)
        assert sends in reply["snapshot"], (name, reply["snapshot"].keys())
        self.steps.append({"name": name, "reply": reply["snapshot"], **self.reads()})
        return reply["snapshot"]

    def head(self) -> str:
        return HistoryService(ProjectWorkspace.open(self.path)).status().head_id or "root"

    def move(self, name: str, kind: str, sends: str = "delta") -> dict[str, Any]:
        """Undo or redo: a delta, or a replacement (``project``) when a word changed."""
        return self.step(name, kind, {"expected_head_id": self.head()}, sends=sends)

    def cut(self, name: str, start: float, end: float) -> None:
        target = build_range_target(
            load_project(self.path), [RangeInterval(start=start, end=end)], ["host"]
        )
        self.step(
            name,
            "EditSelectedRange",
            {"action": "cut", "targets": [target.model_dump(mode="json")]},
        )

    def correct(self, name: str, track: str, index: int, text: str) -> None:
        self.step(
            name, "CorrectTranscriptWord", {"track_id": track, "word_index": index, "text": text}
        )


def _words(path: Path, track: str) -> list[TranscriptWord]:
    return load_project(path).transcript_for_track(track).words


def capture(workspace: Path) -> dict[str, Any]:
    path = _project(workspace)
    run = _Run(path)
    start = run.reads()
    run.correct("word edit", "host", 0, "One")
    run.cut("cut", 1.0, 1.9)
    run.correct("word edit after a cut", "host", 4, "Five")
    run.step("shell delta", "AddChapter", {"time": 0.0, "title": "Start"})
    run.correct("word edit after a shell delta", "guest", 1, "Orange")
    run.step(
        "suppress",
        "SetTranscriptWordSuppressed",
        {"track_id": "guest", "word_index": 2, "suppressed": True},
    )
    run.step("split speakers", "SplitSpeakers", _split_payload(path))
    run.correct("word edit after a split", "guest", 0, "Red")
    lane = load_project(path).editorial.speaker_splits[-1].lanes[1]
    run.step(
        "move lane span",
        "MoveLaneSpan",
        {"from_lane": "host", "to_lane": lane, "source_start": 2.0, "source_end": 2.6},
    )
    threshold = TranscriptService.unsure_threshold
    TranscriptService.unsure_threshold = lambda self: 0.95
    try:
        run.service = DocumentSyncService.open(path)
        run.correct("word edit after the unsure line moved", "guest", 3, "Green")
    finally:
        TranscriptService.unsure_threshold = threshold
    pick = random.Random(SEED)
    for number in range(4):
        track = "guest"
        index = pick.randrange(len(_words(path, track)))
        if number % 4 == 3:
            end = round(load_project(path).timeline.clips[-1].timeline_end - 0.2, 3)
            run.cut(f"random {number}: cut", end - 0.3, end)
        else:
            run.correct(f"random {number}: word edit", track, index, f"w{number}")
    unsure = next(i for i, w in enumerate(_words(path, "guest")) if w.confidence == 0.4)
    run.correct("looks right", "guest", unsure, _words(path, "guest")[unsure].text)
    run.move("undo looks right", "UndoHistory", "project")
    last = len(_words(path, "guest")) - 1
    run.step(
        "suppress the edge word",
        "SetTranscriptWordSuppressed",
        {"track_id": "guest", "word_index": last, "suppressed": True},
    )
    before = run.head()
    run.correct("edit the hidden edge word", "guest", last, "hidden")
    run.step(
        "go back to before the hidden edit",
        "RestoreHistory",
        {"target": {"entry_id": before}, "expected_head_id": run.head()},
        sends="project",
    )
    run.correct("word edit after going back", "guest", 0, "last")
    return {"start": start, "steps": run.steps}


def _public(captured: str) -> str:
    """Each digest renamed to a counter, so no secret scanner reads one as a credential."""
    names: dict[str, str] = {}

    def name(found: re.Match[str]) -> str:
        width = len(found[0])
        return names.setdefault(found[0], str(len(names) + 1).zfill(width))

    return re.sub(r"(?<![0-9a-f])[0-9a-f]{32,}(?![0-9a-f])", name, captured)


def _facts(words: dict[str, Any]) -> list[list[Any]]:
    return [recording["facts"] for recording in words["recordings"]]


def test_every_words_op_rebuilds_the_words_of_a_fresh_read(tmp_path):
    """The server's own check of the op; the client's is in ``transcriptReplay.test.ts``."""
    result = capture(tmp_path / "ws")
    held: dict[str, list[Any]] = {}

    def keep(words: dict[str, Any]) -> None:
        held.update({r["rev"]: r["facts"] for r in words["recordings"]})

    keep(result["start"]["full"]["project"]["transcript"]["words"])
    ops = 0
    for step in result["steps"]:
        fresh = step["full"]["project"]["transcript"]["words"]
        for op in step["reply"].get("delta", {"operations": []})["operations"]:
            if op["type"] != "words":
                continue
            ops += 1
            built = []
            for recording in op["recordings"]:
                if "facts" in recording:
                    facts = list(recording["facts"])
                else:
                    if recording["base_rev"] not in held:
                        built = None
                        break
                    facts = list(held[recording["base_rev"]])
                    for edit in reversed(recording["splices"]):
                        facts[edit["index"] : edit["index"] + edit["delete"]] = edit["insert"]
                built.append(facts)
            if built is not None:
                assert built == _facts(fresh), step["name"]
                assert op["runs"] == fresh["runs"], step["name"]
        keep(fresh)
    assert ops >= 8


def test_an_undo_sends_the_words_only_when_a_word_changed(tmp_path):
    run = _Run(_project(tmp_path / "ws"))
    run.correct("looks right", "host", 1, "two")
    run.step("chapter", "AddChapter", {"time": 0.0, "title": "Start"})

    chapter = run.move("undo chapter", "UndoHistory")["delta"]["operations"]
    word = run.move("undo looks right", "UndoHistory", "project")["project"]["transcript"]

    assert [op for op in chapter if op["type"] == "words"] == []
    assert word["words"]["recordings"][0]["facts"][1][3] == 0.4
    guest = sanitize_guest_document_event({"snapshot": run.steps[-1]["reply"]})["snapshot"]
    assert "words" not in guest["project"]["transcript"]
    assert guest["project"]["meta"]["hydration"]["transcript_words"] is False


@pytest.mark.parametrize("phase", ["full", "detail"])
def test_the_capture_reads_the_words_once(phase):
    steps = json.loads(CAPTURE.read_text(encoding="utf-8"))["steps"]
    for step in steps:
        view = step[phase].get("project") or step[phase]["patch"]
        assert all("words" not in row for row in view["transcript"]["utterances"])
        assert view["transcript"]["words"]["recordings"]


if __name__ == "__main__" and "--write" in sys.argv:
    with tempfile.TemporaryDirectory() as folder:
        written = json.dumps(capture(Path(folder) / "ws"), separators=(",", ":"), sort_keys=True)
        CAPTURE.write_text(_public(written.replace(folder, "/replay")) + "\n", encoding="utf-8")
