"""A host ripple Cut's delta carries everything a reload would (#6503).

Each case drives a real Cut and records the full state before, the delta, and the full
state after. ``applyDocumentUpdate.cut.test.ts`` applies each delta with the real client and
compares the page with the reload; this file keeps the recorded states true.
Rewrite them with ``python tests/test_document_host_delta.py --write``.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from actors import HOST_PERSON
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SessionSuggestion,
    SourceRecording,
    StagedTake,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import sanitize_guest_document_event, transcript_words
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_share
from podcast_mcp.services.collaboration.share_capabilities import (
    ALL_CAPABILITIES,
    GuestView,
    capabilities_for_role,
)
from podcast_mcp.services.document import LaneRecordings
from podcast_mcp.services.document_sync import DocumentSyncService, projection_delta
from podcast_mcp.services.document_sync import snapshot_cache as snapshot_module
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.page_views import PageView, page_views
from podcast_mcp.services.document_sync.projection_delta import diff_sections, split
from podcast_mcp.services.document_sync.snapshot_cache import snapshot_cache
from podcast_mcp.services.document_sync.word_views import word_views, words_inputs
from podcast_mcp.services.session_sync.hub import get_hub

FIXTURE = Path(__file__).parent / "fixtures" / "document_delta" / "host_cuts.json"
SESSIONS = FIXTURE.with_name("host_sessions.json")
SESSION_NAMES = ("cut_undo_cut", "cut_cut_correct_cut")
HTTP = FIXTURE.with_name("host_http.json")
CUTS: dict[str, tuple[list[tuple[float, float]], list[str], bool]] = {
    "early": ([(1.0, 1.5)], ["host"], False),
    "late": ([(17.0, 17.5)], ["host"], False),
    "mid_word": ([(5.25, 6.25)], ["host", "guest"], False),
    "multi_span": ([(2.0, 2.5), (8.0, 8.5), (14.0, 14.5)], ["host"], False),
    "cross_talk": ([(4.0, 5.0)], ["host", "guest"], False),
    "multi_take": ([(11.0, 11.5)], ["host"], True),
    "music_lane": ([(6.0, 8.0)], ["host", "guest", "bed"], False),
    "chapter_in_cut": ([(9.0, 11.0)], ["host", "guest"], False),
}


def command(kind: str, payload: dict[str, Any], seq: int = 1) -> DocumentCommand:
    return DocumentCommand(
        type=kind, payload=payload, client_id="host-delta", role="host", client_seq=seq
    )


def _words(prefix: str, count: int, offset: float) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            text=f"{prefix}{i}{'.' if i % 4 == 3 else ''}",
            start=round(i + offset, 3),
            end=round(i + offset + 0.3, 3),
            confidence=0.2 if i % 7 == 0 else 0.9,
        )
        for i in range(count)
    ]


def _silence(path: Path) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(bytes(2 * 8000 * 30))


def build(workspace: Path, *, take: bool = False) -> Path:
    project = EpisodeProject.create("cuts", str(workspace))
    project.ensure_dirs()
    for name in ("host", "guest", "bed", "take2"):
        _silence(workspace / "raw" / f"{name}.wav")
    project.tracks = [
        Track(
            id=ident,
            label=ident,
            role=role,
            media=MediaAsset(path=f"raw/{ident}.wav", duration_sec=30.0),
        )
        for ident, role in (
            ("host", TrackRole.DIALOGUE),
            ("guest", TrackRole.DIALOGUE),
            ("bed", TrackRole.MUSIC),
        )
    ]
    first_end = 10.0 if take else 20.0
    project.clips = [
        Clip(id="h", track_id="host", source_start=0, source_end=first_end, timeline_start=0),
        Clip(id="g", track_id="guest", source_start=0, source_end=20, timeline_start=0),
        Clip(id="m", track_id="bed", source_start=0, source_end=20, timeline_start=0),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=_words("h", 20, 0.1)),
        Transcript(track_id="guest", words=_words("g", 20, 0.6)),
    ]
    if take:
        project.sources = [SourceRecording(id="take2", path="raw/take2.wav", speaker="host")]
        project.clips.append(
            Clip(
                id="h2",
                track_id="host",
                source_start=0,
                source_end=10,
                timeline_start=10,
                source_id="take2",
            )
        )
        project.transcripts.append(
            Transcript(track_id="host", source_id="take2", words=_words("t", 10, 0.2))
        )
    rebuild_combined(project, defaults=load_defaults())
    return save_project(project)


def cut(
    path: Path, intervals: Sequence[tuple[float, float]], tracks: list[str], seq: int
) -> DocumentCommand:
    target = build_range_target(
        load_project(path), [RangeInterval(start=a, end=b) for a, b in intervals], tracks
    )
    payload = {
        "action": "cut",
        "mode": "ripple",
        "targets": [target.model_dump(mode="json")],
    }
    return command("EditSelectedRange", payload, seq)


def record(name: str, workspace: Path) -> dict[str, Any]:
    intervals, tracks, take = CUTS[name]
    path = build(workspace, take=take)
    svc = DocumentSyncService.open(path)
    svc.submit(command("AddChapter", {"time": 10.0, "title": "Middle"}), actor=HOST_PERSON)
    before = svc.document_snapshot(projection="full")
    reply = svc.submit(cut(path, intervals, tracks, 2), actor=HOST_PERSON, intent="apply")
    return {
        "before": before,
        "reply": reply["snapshot"],
        "after": svc.document_snapshot(projection="full"),
    }


def _stable(case: dict[str, Any], workspace: Path) -> dict[str, Any]:
    """The case with ids, hashes, times and file stamps in a fixed spelling."""
    seen: dict[str, str] = {}
    episode = str(workspace.resolve())

    def fixed(match: re.Match[str]) -> str:
        found = match.group(0)
        return seen.setdefault(found, f"f{len(seen):0{len(found) - 1}x}")

    def walk(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {walk(k): walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        if key in ("mtime_ns", "mtime_sec", "size"):
            return 1
        if not isinstance(value, str):
            return value
        text = value.replace(episode, "/episode")
        text = re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+(?:Z|\+00:00)?", "2026-01-01T00:00:00Z", text)
        text = text.replace("rec_", "key-")
        return re.sub(r"(?<![0-9a-z])[0-9a-f]{8,64}(?![0-9a-z])", fixed, text)

    return walk(json.loads(json.dumps(case)))


def record_session(name: str, workspace: Path) -> dict[str, Any]:
    """Several host commands in a row: the state before, each reply, and the state after."""
    path = build(workspace)
    svc = DocumentSyncService.open(path)
    before = svc.document_snapshot(projection="full")
    replies: list[Any] = []

    def send(cmd: DocumentCommand) -> None:
        replies.append(svc.submit(cmd, actor=HOST_PERSON, intent="apply")["snapshot"])

    if name == "cut_undo_cut":
        send(cut(path, [(5.0, 5.5)], ["host"], 1))
        head = load_project(path).history.head_id()
        send(command("UndoHistory", {"expected_head_id": head}, 2))
        send(cut(path, [(1.0, 1.5)], ["host"], 3))
    else:
        send(cut(path, [(9.0, 9.5)], ["host"], 1))
        send(cut(path, [(13.5, 14.0)], ["host"], 2))
        correction = {
            "track_id": "host",
            "start_word_index": 2,
            "end_word_index": 2,
            "text": "two words",
        }
        send(command("CorrectTranscriptPhrase", correction, 3))
        send(cut(path, [(1.45, 1.55)], ["host"], 4))
    return {
        "before": before,
        "replies": replies,
        "after": svc.document_snapshot(projection="full"),
    }


class Route:
    """The host's document routes, each reply checked against the service's own dict."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.client = TestClient(create_app())
        self.seq = 0

    def state(self, phase: str) -> dict[str, Any]:
        route = "comments" if phase == "comments" else "state"
        response = self.client.get(
            f"/api/document/{route}", params={"path": str(self.path), "phase": phase}
        )
        assert response.status_code == 200, response.text
        service = DocumentSyncService.open(self.path).document_snapshot(projection=phase)
        _same(response.json(), service)
        return response.json()

    def send(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        reply = self.offer(kind, payload)
        assert reply is not None
        return reply

    def offer(self, kind: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """The reply's snapshot, or None when the server refuses the command or only previews it."""
        self.seq += 1
        body = {
            "command_id": f"{self.seq:032x}",
            "client_id": "host-delta",
            "client_seq": self.seq,
            "role": "viewer",
            "type": kind,
            "payload": payload,
        }
        real = DocumentSyncService.submit
        returned: list[Any] = []

        def kept(svc: DocumentSyncService, *args: Any, **kwargs: Any) -> Any:
            returned.append(real(svc, *args, **kwargs))
            return returned[-1]

        with patch.object(DocumentSyncService, "submit", kept):
            response = self.client.post(
                "/api/document/command", params={"path": str(self.path)}, json=body
            )
        if response.status_code in (400, 409, 422):
            return None
        assert response.status_code == 200, response.text
        if "snapshot" not in response.json():
            return None
        _same(response.json()["snapshot"], returned[-1]["snapshot"])
        return response.json()["snapshot"]


def _same(wire: dict[str, Any], service: Any) -> None:
    """The response model drops no key."""
    assert wire == json.loads(json.dumps(service))


def record_http(name: str, workspace: Path) -> dict[str, Any]:
    """A page booted from the shell and detail reads, then fed the command replies."""
    path = build(workspace)
    route = Route(path)
    before = [route.state("shell"), route.state("detail")]
    steps: list[dict[str, Any]] = []
    for step in ("marker", "cut", "undo", "marker", "cut", "undo", "cut"):
        at = float(len(steps) + 1)
        if step == "marker":
            reply = route.send("AddChapter", {"time": at, "title": f"m{len(steps)}"})
        elif step == "cut":
            sent = cut(path, [(at, at + 0.25)], ["host"], 1)
            reply = route.send(sent.type, sent.payload)
        else:
            head = load_project(path).history.head_id()
            reply = route.send("UndoHistory", {"expected_head_id": head})
        steps.append({"reply": reply, "detail": route.state("detail")})
        route.state("comments")
    return {"before": before, "steps": steps, "after": route.state("full")}


def _recorded(name: str, root: Path) -> dict[str, Any]:
    snapshot_cache.__init__()
    word_views.clear()
    page_views.clear()
    if name == "http":
        return _stable(record_http(name, root / name), root / name)
    make = record_session if name in SESSION_NAMES else record
    return _stable(make(name, root / name), root / name)


@pytest.mark.parametrize("name", SESSION_NAMES)
def test_a_recorded_session_stays_true(name, tmp_path):
    recorded = json.loads(SESSIONS.read_text(encoding="utf-8"))[name]
    assert _recorded(name, tmp_path) == recorded


def test_the_http_routes_carry_what_the_service_returns(tmp_path):
    recorded = json.loads(HTTP.read_text(encoding="utf-8"))

    case = _recorded("http", tmp_path)

    assert case == recorded
    assert all(step["detail"]["history"]["entries"] for step in case["steps"])


def test_guest_reads_over_http_gain_no_host_key(tmp_path):
    path = build(tmp_path / "shared")
    premix = path.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(exist_ok=True)
    _silence(premix)
    version = ReviewService(ProjectWorkspace.open(path)).publish(label="shared")
    token = create_share(
        load_project(path),
        review_version_id=version["id"],
        capabilities=list(ALL_CAPABILITIES),
    )["token"]
    client = TestClient(create_app())
    Route(path).send("AddChapter", {"time": 1.0, "title": "A"})

    for phase in ("shell", "detail", "full"):
        body = client.get(f"/api/review/{token}/daw/document/state", params={"phase": phase}).json()

        assert body["history"]["entries"] == []
        assert "edit_boundaries" not in body.get("patch", {})


def _ops(reply: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for op in reply["delta"]["operations"]:
        out.setdefault(op["section"], []).append(op)
    return out


@pytest.mark.parametrize("name", list(CUTS))
def test_a_host_cut_sends_words_history_entries_and_changed_fields(name, tmp_path):
    case = _recorded(name, tmp_path)
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))[name]
    assert case == recorded
    ops = _ops(case["reply"])
    assert ops["words"][0]["recordings"]
    assert ops["history_entries"][0]["splices"]
    updates = [
        update
        for section, found in ops.items()
        for op in found
        if op["type"] == "rows"
        for update in op["updates"]
    ]
    assert updates and not any("value" in update for update in updates)
    for row in ops.get("clip_rows", []):
        assert all("source_start" not in update["set"] for update in row["updates"][1:])


def test_a_cut_reaches_every_guest_view_with_no_word_facts_or_history_entries(tmp_path):
    path = build(tmp_path / "guest")
    svc = DocumentSyncService.open(path)
    published: list[dict[str, Any]] = []
    with (
        patch.object(get_hub(), "publish", side_effect=lambda _k, e: published.append(e)),
        patch.object(get_hub(), "has_guest_listeners", return_value=True),
        patch.object(get_hub(), "listener_count", return_value=1),
    ):
        svc.submit(cut(path, [(1.0, 1.5)], ["host"], 1), actor=HOST_PERSON, intent="apply")
    for role in ("viewer", "commenter", "editor"):
        frame = sanitize_guest_document_event(
            published[-1], capabilities=capabilities_for_role(role)
        )
        ops = frame["snapshot"]["delta"]["operations"]
        assert "history_entries" not in {op["section"] for op in ops}
        (words,) = [op for op in ops if op["type"] == "words"]
        for recording in words["recordings"]:
            assert "facts" not in recording
            assert not any(f for splice in recording["splices"] for f in splice["insert"])
        assert '"unheard"' not in json.dumps(ops)


def test_the_cache_holds_no_words_and_a_warm_cut_builds_them_once(tmp_path):
    from podcast_mcp.services.document_sync import projection_assembler as assembler

    path = build(tmp_path / "warm")
    svc = DocumentSyncService.open(path)
    svc.submit(cut(path, [(1.0, 1.5)], ["host"], 1), actor=HOST_PERSON, intent="apply")
    for key in [k for k in snapshot_cache._data if k.projection == "shell"]:
        transcript = (snapshot_cache.get(key).get("project") or {}).get("transcript") or {}
        assert "words" not in transcript
    built: list[bool] = []
    real = assembler.map_transcript_utterances_to_timeline

    def spy(*args: Any, **kwargs: Any) -> Any:
        built.append(kwargs.get("include_words", True))
        return real(*args, **kwargs)

    with patch.object(assembler, "map_transcript_utterances_to_timeline", spy):
        reply = svc.submit(
            cut(path, [(5.0, 5.5)], ["host", "guest"], 2), actor=HOST_PERSON, intent="apply"
        )
    assert built == [True]
    assert any(op["type"] == "words" for op in reply["snapshot"]["delta"]["operations"])


def test_a_cut_after_a_shell_read_builds_the_words_it_replaces(tmp_path):
    path = build(tmp_path / "cold")
    svc = DocumentSyncService.open(path)
    shell = svc.document_snapshot()
    assert "words" not in shell["project"]["transcript"]
    word_views.clear()
    page_views.clear()
    reply = svc.submit(cut(path, [(1.0, 1.5)], ["host"], 1), actor=HOST_PERSON, intent="apply")
    words = next(op for op in reply["snapshot"]["delta"]["operations"] if op["type"] == "words")
    assert all("base_rev" in recording for recording in words["recordings"])


def test_unheard_words_of_a_row_are_those_hears_refuses(tmp_path):
    project = load_project(build(tmp_path / "heard", take=True))
    project.timeline.clips = [
        Clip(id="h", track_id="host", source_start=2.35, source_end=9.2, timeline_start=0),
        Clip(id="h1", track_id="host", source_start=9.25, source_end=12, timeline_start=6.85),
        *(clip for clip in project.timeline.clips if clip.track_id != "host"),
    ]
    heard = LaneRecordings(project)
    words = project.transcripts[0].words
    words[4].end = words[4].start
    recording = heard.for_source("host", None)
    indices = range(len(words))

    found = heard.unheard(recording, words, indices)

    assert found == [i for i in indices if not heard.hears(recording, words[i].start, words[i].end)]
    assert found and len(found) < len(words)


def test_a_marker_sends_no_words(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "marker"))
    reply = svc.submit(command("AddChapter", {"time": 0, "title": "A"}), actor=HOST_PERSON)
    assert not any(op["type"] == "words" for op in reply["snapshot"]["delta"]["operations"])


def _built_by(run: Any) -> list[bool]:
    """``include_words`` of each transcript mapping that *run* makes."""
    from podcast_mcp.services.document_sync import projection_assembler as assembler

    built: list[bool] = []
    real = assembler.map_transcript_utterances_to_timeline

    def spy(*args: Any, **kwargs: Any) -> Any:
        built.append(kwargs.get("include_words", True))
        return real(*args, **kwargs)

    with patch.object(assembler, "map_transcript_utterances_to_timeline", spy):
        run()
    return built


def test_a_second_marker_builds_no_words(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "reuse"))
    svc.submit(command("AddChapter", {"time": 0, "title": "A"}, 1), actor=HOST_PERSON)

    second = command("AddChapter", {"time": 1, "title": "B"}, 2)

    assert _built_by(lambda: svc.submit(second, actor=HOST_PERSON)) == [False]


def test_a_warm_cut_on_one_lane_hashes_one_recording(tmp_path):
    path = build(tmp_path / "rev")
    svc = DocumentSyncService.open(path)
    svc.submit(cut(path, [(1.0, 1.5)], ["host"], 1), actor=HOST_PERSON, intent="apply")
    real = transcript_words.facts_rev
    hashed: list[int] = []

    def counted(facts: Any) -> str:
        hashed.append(len(facts))
        return real(facts)

    with patch.object(transcript_words, "facts_rev", counted):
        svc.submit(cut(path, [(16.5, 17.0)], ["host"], 2), actor=HOST_PERSON, intent="apply")

    assert len(hashed) == 1


def test_a_pending_take_is_one_of_the_word_inputs(tmp_path):
    ws = ProjectWorkspace.open(build(tmp_path / "staged"))
    take = StagedTake(
        take_index=0,
        track_id="host",
        track_label="host",
        segment_index=0,
        source_id="rec-0123456789ab-1-host",
        offset_s=0,
        duration_s=5,
    )
    staged = SessionSuggestion(
        id="s1", kind="insert", session_id="x", session_number=1, at_sec=1, takes=[take]
    )
    ws.project.editorial.session_suggestions = [staged]
    pending = words_inputs(ws)
    staged.status = "skipped"

    assert words_inputs(ws) != pending


def test_detail_sends_history_entries_once(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "once"))
    svc.submit(command("AddChapter", {"time": 0, "title": "A"}), actor=HOST_PERSON)

    for projection in ("detail", "transcript_audio"):
        snap = svc.document_snapshot(projection=projection)

        assert snap["history"]["entries"]
        assert "entries" not in snap["patch"]["history"]


def test_words_are_held_for_two_states_of_each_of_two_projects(tmp_path):
    def cuts(name: str, count: int) -> str:
        path = build(tmp_path / name)
        svc = DocumentSyncService.open(path)
        for seq in range(1, count + 1):
            interval = [(seq * 2.5 + 0.5, seq * 2.5 + 1.0)]
            svc.submit(cut(path, interval, ["host"], seq), actor=HOST_PERSON, intent="apply")
        return str(path.resolve())

    word_views.clear()
    page_views.clear()
    first = cuts("first", 3)
    assert len(word_views._data[first]) == 2

    second = cuts("second", 1)

    assert set(word_views._data) == {first, second}


def test_a_host_delta_covers_what_the_command_projection_leaves_out(tmp_path):
    path = build(tmp_path / "wide")
    svc = DocumentSyncService.open(path)
    staged = {"track_id": "host", "start_word_index": 6, "end_word_index": 7}
    svc.submit(command("StageWordsCut", {**staged, "review_required": True}), actor=HOST_PERSON)
    phrase = {"track_id": "host", "start_word_index": 1, "end_word_index": 1, "text": "two words"}
    guests: list[dict[str, Any]] = []

    with (
        patch.object(get_hub(), "publish", side_effect=lambda _k, e: guests.append(e)),
        patch.object(get_hub(), "has_guest_listeners", return_value=True),
    ):
        reply = svc.submit(command("CorrectTranscriptPhrase", phrase, 2), actor=HOST_PERSON)

    assert "pending_edits" in _ops(reply["snapshot"])
    assert reply["snapshot"]["delta"]["projection"] == "shell"
    deltas = guests[-1]["_guest_deltas"]
    assert deltas.envelope["projection"] == "shell"
    assert deltas.for_view(GuestView.EDITOR)["resync"]


def test_a_host_gets_render_tracks_whole(tmp_path):
    path = build(tmp_path / "tracks")
    svc = DocumentSyncService.open(path)
    svc.submit(command("ReorderTrack", {"track_id": "guest", "index": 0}), actor=HOST_PERSON)

    reply = svc.submit(cut(path, [(1.0, 1.5)], ["host"], 2), actor=HOST_PERSON, intent="apply")

    (tracks,) = _ops(reply["snapshot"])["render_tracks"]
    assert tracks["type"] == "replace"
    assert [row["key"] for row in tracks["value"]] == ["guest", "host"]


def test_a_host_reloads_when_the_words_of_a_side_are_not_held(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "unheld"))
    marker = command("AddChapter", {"time": 0, "title": "A"})
    with patch.object(word_views, "get", return_value=None):
        reply = svc.submit(marker, actor=HOST_PERSON)

    assert reply["snapshot"] == {"server_seq": 1, "resync": True}


FADER = ("SetTrackFader", {"track_id": "host", "fader_db": -3.0})


def _marker(at: float, seq: int) -> DocumentCommand:
    return command("AddChapter", {"time": at, "title": f"m{at}"}, seq)


def test_a_small_command_builds_only_its_own_projection_after(tmp_path):
    from podcast_mcp.services.document_sync import projection_assembler as assembler

    svc = DocumentSyncService.open(build(tmp_path / "small"))
    svc.document_snapshot(projection="full")
    real = assembler.dump_project_projection
    built: list[str] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        built.append(str(kwargs["projection"]))
        return real(*args, **kwargs)

    with patch.object(assembler, "dump_project_projection", spy):
        reply = svc.submit(command(*FADER), actor=HOST_PERSON)

    assert built == ["mix"]
    assert reply["snapshot"]["delta"]["projection"] == "mix"


def test_a_host_reloads_when_its_page_was_forgotten(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "first"))
    svc.document_snapshot(projection="full")
    for name in ("second", "third"):
        DocumentSyncService.open(build(tmp_path / name)).document_snapshot(projection="full")

    forgotten = svc.submit(command(*FADER), actor=HOST_PERSON)["snapshot"]
    svc.document_snapshot(projection="full")
    reloaded = svc.submit(_marker(1.0, 2), actor=HOST_PERSON)["snapshot"]

    assert forgotten == {"server_seq": 1, "resync": True}
    assert "delta" in reloaded


def test_a_host_reloads_after_a_patch_it_may_have_laid_over_anything(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "patched"))
    svc.document_snapshot(projection="full")
    svc.publish_document_changed(projection="tracks")

    assert svc.submit(_marker(1.0, 1), actor=HOST_PERSON)["snapshot"]["resync"]


def test_another_server_process_names_the_same_state_differently(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "restart"))
    key = svc._snapshot_key("shell")
    token = snapshot_module.state_token(key)

    with patch.object(snapshot_module, "_PROCESS", "another"):
        assert snapshot_module.state_token(key) != token


def test_pages_that_differ_are_sent_the_section_whole():
    def sections(**view: Any) -> Any:
        return split({"chapters": [{"id": "a", "t": 1}], "tracks": [], **view})

    held = PageView(1, frozenset({"x"}), sections())
    late = sections(chapters=[{"id": "a", "t": 2}])
    after = sections(chapters=[{"id": "a", "t": 2}, {"id": "b", "t": 3}])

    joined = held.joined("x", late)

    assert joined.sections is not None
    assert joined.sections[("tracks", None)] == []
    assert diff_sections(joined.sections, after) == [
        {
            "type": "replace",
            "section": "chapters",
            "parent": None,
            "value": after[("chapters", None)],
        }
    ]


def test_a_guest_who_was_not_listening_when_a_command_built_reloads(tmp_path):
    svc = DocumentSyncService.open(build(tmp_path / "late"))
    published: list[dict[str, Any]] = []
    with (
        patch.object(get_hub(), "publish", side_effect=lambda _k, e: published.append(e)),
        patch.object(get_hub(), "has_guest_listeners", return_value=False),
    ):
        reply = svc.submit(command(*FADER), actor=HOST_PERSON)

    assert "delta" in reply["snapshot"]
    frame = sanitize_guest_document_event(
        published[-1], capabilities=capabilities_for_role("editor")
    )
    assert frame["snapshot"] == {"server_seq": 1, "resync": True}


def test_one_cap_holds_for_host_and_guest_deltas(tmp_path):
    path = build(tmp_path / "cap")
    svc = DocumentSyncService.open(path)
    published: list[dict[str, Any]] = []
    with (
        patch.object(get_hub(), "publish", side_effect=lambda _k, e: published.append(e)),
        patch.object(get_hub(), "has_guest_listeners", return_value=True),
    ):
        with patch.object(projection_delta, "DELTA_MAX", 1000):
            reply = svc.submit(
                cut(path, [(1.0, 1.5)], ["host"], 1), actor=HOST_PERSON, intent="apply"
            )
        assert reply["snapshot"] == {"server_seq": 1, "resync": True}
        svc.submit(cut(path, [(5.0, 5.5)], ["host", "guest"], 2), actor=HOST_PERSON, intent="apply")
        with patch.object(projection_delta, "DELTA_MAX", 1):
            frame = sanitize_guest_document_event(
                published[-1], capabilities=capabilities_for_role("viewer")
            )
    assert frame["snapshot"]["resync"]


if __name__ == "__main__" and sys.argv[1:] == ["--write"]:
    with tempfile.TemporaryDirectory() as root:
        cases = {name: _recorded(name, Path(root)) for name in CUTS}
        sessions = {name: _recorded(name, Path(root)) for name in SESSION_NAMES}
        http = _recorded("http", Path(root))
    for fixture, recorded in ((FIXTURE, cases), (SESSIONS, sessions), (HTTP, http)):
        fixture.write_text(json.dumps(recorded, separators=(",", ":")) + "\n", encoding="utf-8")
