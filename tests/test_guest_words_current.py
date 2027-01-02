from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aligned_share_world import UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    SourceRecording,
    TimelineSection,
    Track,
    Transcript,
    TranscriptsSection,
    TranscriptWord,
    load_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.frozen_view import frozen_guest_event
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import LaneRecordings
from podcast_mcp.services.document_sync.projection_mapper import (
    map_transcript_utterances_to_timeline,
)
from podcast_mcp.services.remote_mcp.protocol import handle_mcp_jsonrpc
from test_guest_mix_current import _get, _pause, _publish, _undo
from test_share_frozen_timeline import _cut
from transcript_word_helpers import seated

MUTED = 6
#: Made up, because a share's own token is three words of ``coolname``, animals too.
CUT_WORD = "zyxcut"
MUTED_WORD = "zyxmute"


def _mark(path: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(path)
        words = ws.project.transcripts[0].words
        words[UNCLE].text = CUT_WORD
        words[MUTED].text = MUTED_WORD
        rebuild_combined(ws.project, defaults=ws.effective_config())
        ws.save()


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    links = {
        role: capabilities_for_role(role, with_mcp=True)
        for role in ("viewer", "commenter", "editor")
    }
    links["paused"] = capabilities_for_role("viewer", with_mcp=True)
    return build_aligned_share_world(
        tmp_path,
        links,
        unpinned={"viewer", "commenter", "editor", "paused"},
        before_publish=_mark,
    )


def _remove_words(world: AlignedShareWorld) -> None:
    _cut(world)
    res = world.host("EditSelectedRange", {"action": "mute", "targets": [world.target(MUTED)]})
    assert res.status_code == 200, res.text


def _mcp(world: AlignedShareWorld, link: str, tool: str, arguments: dict[str, Any]) -> str:
    return json.dumps(
        handle_mcp_jsonrpc(
            world.tokens[link],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            },
        )
    )


def _surfaces(world: AlignedShareWorld, link: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for phase in ("shell", "detail", "full"):
        res = _get(world, link, f"daw/document/state?phase={phase}")
        assert res.status_code == 200, res.text
        out[phase] = res.text
    for name, route in (
        ("daw-project", "daw/project"),
        ("project", "project"),
        ("audition", "daw/audition-context?start=2&end=6"),
    ):
        res = _get(world, link, route)
        assert res.status_code == 200, res.text
        out[name] = res.text
    with world.client.websocket_connect(f"/api/review/{world.tokens[link]}/daw/ws") as socket:
        out["ws-hello"] = json.dumps([socket.receive_json(), socket.receive_json()])
    out["mcp-project"] = _mcp(world, link, "guest_get_project", {})
    out["mcp-search"] = _mcp(world, link, "guest_search_transcript", {"query": "delighted"})
    out["mcp-audition"] = _mcp(
        world, link, "guest_audition_context", {"start": 2, "end": 6, "visual": False}
    )
    return out


def _leaks(surfaces: dict[str, str]) -> dict[str, list[str]]:
    found = {
        name: [word for word in (CUT_WORD, MUTED_WORD) if word in text]
        for name, text in surfaces.items()
    }
    return {name: words for name, words in found.items() if words}


@pytest.mark.parametrize("link", ["viewer", "commenter"])
def test_a_guest_reads_no_cut_or_muted_word_until_undo(world: AlignedShareWorld, link: str) -> None:
    assert CUT_WORD in _surfaces(world, link)["full"]

    _remove_words(world)
    assert _leaks(_surfaces(world, link)) == {}
    shell = _get(world, link, "daw/document/state?phase=shell").json()["project"]
    assert any("delighted" in row["text"] for row in shell["transcript"]["utterances"])

    _undo(world)
    _undo(world)
    restored = _surfaces(world, link)["full"]
    assert CUT_WORD in restored
    assert MUTED_WORD in restored


@pytest.mark.parametrize(
    ("action", "word", "text"), [("mute", MUTED, MUTED_WORD), ("cut", UNCLE, CUT_WORD)]
)
def test_cached_rows_hide_a_word_muted_or_gap_cut_since_the_last_build(
    world: AlignedShareWorld, action: str, word: int, text: str
) -> None:
    before = _surfaces(world, "viewer")
    assert text in before["full"]

    res = world.host("EditSelectedRange", {"action": action, "targets": [world.target(word)]})
    assert res.status_code == 200, res.text

    assert [name for name, shown in _surfaces(world, "viewer").items() if text in shown] == []


def test_an_editor_still_reads_the_words_it_can_restore(world: AlignedShareWorld) -> None:
    _remove_words(world)

    view = _get(world, "editor", "daw/document/state?phase=full").json()["project"]
    words = {w["text"] for row in seated(view["transcript"])["utterances"] for w in row["words"]}
    assert {CUT_WORD, MUTED_WORD} <= words
    cutaway = [w["text"] for b in view["edit_boundaries"] for w in b["cutaway_word_ids"]]
    assert CUT_WORD in cutaway
    assert "unheard" not in json.dumps(view)


def test_the_host_view_keeps_every_word(world: AlignedShareWorld) -> None:
    _remove_words(world)

    res = world.client.get("/api/project", params={"path": str(world.path)})

    assert CUT_WORD in res.text
    assert MUTED_WORD in res.text


def test_a_muted_track_has_no_words_for_a_viewer(world: AlignedShareWorld) -> None:
    res = world.host("SetTrackMute", {"track_id": "reference", "muted": True})
    assert res.status_code == 200, res.text

    assert _leaks(_surfaces(world, "viewer")) == {}


@pytest.mark.parametrize("link", ["viewer", "editor"])
def test_live_deltas_follow_the_role(world: AlignedShareWorld, link: str) -> None:
    with world.client.websocket_connect(f"/api/review/{world.tokens[link]}/daw/ws") as socket:
        socket.receive_json()
        socket.receive_json()
        _cut(world)
        for _ in range(20):
            frame = socket.receive_json()
            if frame["plane"] == "document" and frame["type"] == "Applied":
                break
        else:
            pytest.fail("no document update")

    delta = json.dumps(frame["snapshot"]["delta"])
    assert (CUT_WORD in delta) is (link == "editor")
    assert "unheard" not in delta


def test_a_commenter_reply_holds_no_cut_word(world: AlignedShareWorld) -> None:
    _remove_words(world)

    res = world.guest(
        "commenter", "EditSelectedRange", {"action": "cut", "targets": [world.target(3)]}
    )

    assert res.status_code == 200, res.text
    assert _leaks({"reply": res.text}) == {}


def test_published_and_paused_views_hold_no_word_the_timeline_did_not_play(
    world: AlignedShareWorld,
) -> None:
    struck, suppressed = 3, 5
    flagged = ("zyxstruck", "zyxsup")
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        ws.project.transcripts[0].words[struck].text = flagged[0]
        ws.project.transcripts[0].words[suppressed].text = flagged[1]
        rebuild_combined(ws.project, defaults=ws.effective_config())
        ws.save()
    words = {"track_id": "reference", "start_word_index": struck, "end_word_index": struck}
    res = world.host("SetTranscriptWordsIgnored", {**words, "ignored": True})
    assert res.status_code == 200, res.text
    target = {"track_id": "reference", "word_index": suppressed, "suppressed": True}
    res = world.host("SetTranscriptWordSuppressed", target)
    assert res.status_code == 200, res.text
    _remove_words(world)
    version = _publish(world)
    directory = load_project(world.path).artifacts_dir() / "review" / version
    published = (directory / "timeline.json").read_text()
    assert _leaks({"published": published}) == {}
    assert not any(word in published for word in flagged)
    with write_grant(WriteGrantKind.DISPATCHER):
        pinned = ShareService(ProjectWorkspace.open(world.path)).create(
            review_version_id=version,
            capabilities=capabilities_for_role("viewer", with_mcp=True),
        )
    world.tokens["pinned"] = pinned["token"]

    _pause(world, "paused")
    _undo(world)
    _undo(world)
    for link in ("pinned", "paused"):
        surfaces = _surfaces_of_frozen(world, link)
        assert _leaks(surfaces) == {}
        assert not any(word in text for word in flagged for text in surfaces.values())


def _surfaces_of_frozen(world: AlignedShareWorld, link: str) -> dict[str, str]:
    out = {}
    for route in ("daw/document/state?phase=full", "daw/project", "project"):
        res = _get(world, link, route)
        assert res.status_code == 200, res.text
        out[route] = res.text
    out["mcp-search"] = _mcp(world, link, "guest_search_transcript", {"query": "delighted"})
    return out


def _applied_frame(world: AlignedShareWorld, link: str) -> dict[str, Any]:
    with world.client.websocket_connect(f"/api/review/{world.tokens[link]}/daw/ws") as socket:
        socket.receive_json()
        socket.receive_json()
        _cut(world)
        for _ in range(20):
            frame = socket.receive_json()
            if frame["plane"] == "document" and frame["type"] == "Applied":
                return frame
    pytest.fail("no document update")


@pytest.mark.parametrize("link", ["viewer", "commenter", "editor", "pinned"])
def test_a_frozen_link_receives_no_timeline_delta(world: AlignedShareWorld, link: str) -> None:
    if link == "pinned":
        version = load_project(world.path).review.versions[0].id
        with write_grant(WriteGrantKind.DISPATCHER):
            world.tokens[link] = ShareService(ProjectWorkspace.open(world.path)).create(
                review_version_id=version,
                capabilities=capabilities_for_role("viewer", with_mcp=True),
            )["token"]
    else:
        _pause(world, link)

    frame = _applied_frame(world, link)

    assert not {"delta", "patch", "project"} & set(frame["snapshot"])
    assert CUT_WORD not in json.dumps(frame)
    assert '"runs"' not in json.dumps(frame) and '"clock"' not in json.dumps(frame)
    assert {"server_seq", "state_token", "comments", "file", "file_before"} <= set(
        frame["snapshot"]
    )


def test_a_frozen_event_drops_every_private_key_it_does_not_name() -> None:
    owners, hidden = object(), frozenset({"e1"})
    out = frozen_guest_event(
        {
            "type": "Applied",
            "_history_owners": owners,
            "_hidden_edit_ids": hidden,
            "_guest_snapshot": {},
            "_editor_snapshot": {},
            "_frozen_snapshot": {},
            "_another_audience_snapshot": {},
        }
    )

    assert {k for k in out if k.startswith("_")} == {"_history_owners", "_hidden_edit_ids"}


def test_unsure_detail_of_a_muted_word_reaches_only_an_editor(world: AlignedShareWorld) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(world.path)
        ws.project.transcripts[0].words[MUTED].confidence = 0.01
        ws.save()
    word = load_project(world.path).transcripts[0].words[MUTED]
    proposed = world.guest(
        "commenter",
        "SuggestPendingEdit",
        {"track_id": "reference", "start": word.start, "end": word.end},
    )
    assert proposed.status_code == 200, proposed.text
    assert MUTED_WORD in json.dumps(_pending(world, "commenter"))

    res = world.host("EditSelectedRange", {"action": "mute", "targets": [world.target(MUTED)]})
    assert res.status_code == 200, res.text

    [row] = _pending(world, "commenter")
    assert row["unsure_words"] == []
    assert row["unsure_count"] == 1
    [row] = _pending(world, "editor")
    assert [w["text"] for w in row["unsure_words"]] == [MUTED_WORD]
    assert "unheard" not in row["unsure_words"][0]


def _pending(world: AlignedShareWorld, link: str) -> list[dict[str, Any]]:
    res = _get(world, link, "daw/document/state?phase=full")
    assert res.status_code == 200, res.text
    return res.json()["project"]["pending_edits"]


def _lane_project(
    *, clips: list[Clip], muted: bool = False, emptied: bool = False
) -> EpisodeProject:
    return EpisodeProject(
        meta=ProjectMeta(name="lane", workspace_dir="/nowhere"),
        sources=[SourceRecording(id="spare", path="raw/spare.wav")],
        timeline=TimelineSection(
            tracks=[
                Track(
                    id="host",
                    label="Host",
                    media=MediaAsset(path="raw/host.wav"),
                    muted=muted,
                    timeline_empty=emptied,
                )
            ],
            clips=clips,
        ),
        transcripts=TranscriptsSection(
            per_track=[
                Transcript(track_id="host", words=[TranscriptWord(text="used", start=1, end=2)]),
                Transcript(
                    track_id="host",
                    source_id="spare",
                    words=[TranscriptWord(text="spare", start=1, end=2)],
                ),
            ]
        ),
    )


def _heard_texts(project: EpisodeProject) -> list[str]:
    return [w.text for t in LaneRecordings(project).heard_only().transcripts for w in t.words]


def test_a_take_no_clip_plays_has_no_heard_words() -> None:
    clip = Clip(id="c1", track_id="host", source_start=0, source_end=5, timeline_start=0)

    assert _heard_texts(_lane_project(clips=[clip])) == ["used"]


@pytest.mark.parametrize(("muted", "emptied"), [(True, False), (False, True)])
def test_a_muted_or_emptied_lane_without_clips_has_no_heard_words(
    muted: bool, emptied: bool
) -> None:
    assert _heard_texts(_lane_project(clips=[], muted=muted, emptied=emptied)) == []


@pytest.mark.parametrize(("source_end", "heard"), [(5, True), (1.8, False), (0.5, False)])
def test_a_row_without_timed_words_needs_its_whole_span_played(
    source_end: float, heard: bool
) -> None:
    clip = Clip(id="c1", track_id="host", source_start=0, source_end=source_end, timeline_start=0)
    project = _lane_project(clips=[clip])
    project.transcript_data = TranscriptsSection()
    rows = {"utterances": [{"track_id": "host", "start": 1.0, "end": 2.0, "text": "legacy"}]}

    shown = guest_transcript(map_transcript_utterances_to_timeline(project, rows))

    assert [row["text"] for row in shown["utterances"]] == (["legacy"] if heard else [])
