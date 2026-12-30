"""A guest applies a command's delta instead of reloading, and learns nothing from it.

Everything here is read off sockets, routes and replies, never off the filter's own output.
The recorded sessions are applied by the real client in ``applyDocumentUpdate.guest.test.ts``,
which compares each page with a fresh read. Rewrite them with
``python tests/test_guest_deltas.py --write``.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from actors import HOST_AGENT, HOST_PERSON
from aligned_share_world import MOODY, UNCLE, AlignedShareWorld, build_aligned_share_world
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.gui import mapper
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.editorial import RangeInterval, TimelineComment
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_share
from podcast_mcp.services.collaboration.share_capabilities import (
    GuestView,
    capabilities_for_role,
)
from podcast_mcp.services.document_sync import DocumentSyncService, submit_system_mutation
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas, filtered_views
from podcast_mcp.services.document_sync.page_views import page_views
from podcast_mcp.services.document_sync.projection_delta import split
from podcast_mcp.services.document_sync.snapshot_cache import snapshot_cache
from podcast_mcp.services.document_sync.word_views import word_views
from test_document_host_delta import _silence, _stable, build, cut

SESSIONS = Path(__file__).parent / "fixtures" / "document_delta" / "guest_sessions.json"
ROLES = ("viewer", "commenter", "editor")

STRUCK, SUPPRESSED, PATH_LIKE = 3, 5, 8
HIDDEN = {
    UNCLE: ("zyxcut", "qqqcut"),
    MOODY: ("zyxmute", "qqqmute"),
    STRUCK: ("zyxstruck", "qqqstruck"),
    SUPPRESSED: ("zyxsup", "qqqsup"),
    PATH_LIKE: ("/srv/zyxpath/a.wav", "/srv/qqqpath/b.wav"),
}
NEVER_READ = (STRUCK, SUPPRESSED, PATH_LIKE)
HOSTS_ONLY = "zyxhosts"


def _mark(path: Path, variant: int, indices: tuple[int, ...]) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(path)
        words = ws.project.transcripts[0].words
        for index in indices:
            words[index].text = HIDDEN[index][variant]
            differs_in_facts = bool(variant) and index != PATH_LIKE
            words[index].confidence = 0.11 if differs_in_facts else 0.93
            words[index].suspect_hallucination = differs_in_facts
        rebuild_combined(ws.project, defaults=ws.effective_config())
        if not ws.project.comments:
            note = TimelineComment(
                id="hostsonly",
                body=HOSTS_ONLY,
                author="Host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=4.0,
                visibility="hosts",
            )
            ws.project.comments.append(note)
        ws.save()


def _world(
    root: Path, *, variant: int = 0, differing: tuple[int, ...] = tuple(HIDDEN)
) -> AlignedShareWorld:
    links = {role: capabilities_for_role(role, with_mcp=True) for role in ROLES}
    links["pinned"] = capabilities_for_role("viewer", with_mcp=True)
    links["paused"] = capabilities_for_role("viewer", with_mcp=True)

    def before_publish(path: Path) -> None:
        _mark(path, 0, tuple(HIDDEN))
        _mark(path, variant, differing)

    world = build_aligned_share_world(
        root, links, unpinned={*ROLES, "paused"}, before_publish=before_publish
    )
    for action, word in (("cut", UNCLE), ("mute", MOODY)):
        _host(world, "EditSelectedRange", {"action": action, "targets": [world.target(word)]})
    words = {"track_id": "reference", "start_word_index": STRUCK, "end_word_index": STRUCK}
    _host(world, "SetTranscriptWordsIgnored", {**words, "ignored": True})
    suppressed = {"track_id": "reference", "word_index": SUPPRESSED, "suppressed": True}
    _host(world, "SetTranscriptWordSuppressed", suppressed)
    return world


def _host(world: AlignedShareWorld, kind: str, payload: dict[str, Any]) -> None:
    res = world.host(kind, payload)
    assert res.status_code == 200, res.text


def _ripple(world: AlignedShareWorld, word: int) -> None:
    _host(
        world,
        "EditSelectedRange",
        {"action": "cut", "mode": "ripple", "targets": [world.target(word)]},
    )


def _head(world: AlignedShareWorld) -> str:
    return load_project(world.path).history.head_id()


def _history(world: AlignedShareWorld, kind: str) -> None:
    _host(world, kind, {"expected_head_id": _head(world)})


def _go_back(world: AlignedShareWorld, entry_id: str) -> None:
    payload = {"target": {"entry_id": entry_id}, "expected_head_id": _head(world)}
    _host(world, "RestoreHistory", payload)


def _ripple_over(world: AlignedShareWorld, first: int, last: int) -> None:
    words = load_project(world.path).transcripts[0].words
    span = RangeInterval(start=words[first].start, end=words[last].end)
    target = build_range_target(load_project(world.path), [span], ["reference"])
    payload = {"action": "cut", "mode": "ripple", "targets": [target.model_dump(mode="json")]}
    _host(world, "EditSelectedRange", payload)


def _state(world: AlignedShareWorld, link: str, phase: str) -> dict[str, Any]:
    res = world.client.get(
        f"/api/review/{world.tokens[link]}/daw/document/state", params={"phase": phase}
    )
    assert res.status_code == 200, res.text
    return res.json()


@contextmanager
def _sockets(world: AlignedShareWorld, links: tuple[str, ...]) -> Iterator[dict[str, Any]]:
    if not links:
        yield {}
        return
    first, *rest = links
    with world.client.websocket_connect(f"/api/review/{world.tokens[first]}/daw/ws") as socket:
        socket.receive_json()
        socket.receive_json()
        with _sockets(world, tuple(rest)) as others:
            yield {first: socket, **others}


def _until(socket: Any, type_: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for _ in range(60):
        frame = socket.receive_json()
        if frame.get("plane") == "document":
            frames.append(frame)
            if frame["type"] == type_:
                return frames
    pytest.fail(f"no {type_} frame")


def _leaves(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)


def _sent_strings(frame: Mapping[str, Any]) -> Iterator[str]:
    for op in frame["snapshot"]["delta"]["operations"]:
        yield from _leaves(op.get("value"))
        for splice in op.get("splices", []):
            yield from _leaves(splice["insert"])
        for update in op.get("updates", []):
            yield from _leaves(update.get("set"))
            yield from _leaves(update.get("text", {}).get("insert"))
            yield from _leaves(update.get("point_edits"))
        if op["type"] == "words":
            yield from _leaves(op["recordings"])


def _without_row_paths(message: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of a read or frame with the path-like word blanked in row ``text`` alone.

    docs/gui-viewer.md keeps it there: "A file path inside a spoken sentence stays".
    """
    out = json.loads(json.dumps(message))
    snapshot = out.get("snapshot", out)
    view = snapshot.get("project") or snapshot.get("patch") or {}
    texts = [(row, "text") for row in view.get("transcript", {}).get("utterances", [])]
    for op in snapshot.get("delta", {}).get("operations", []):
        if op.get("section") != "utterances":
            continue
        inserted = [row for splice in op.get("splices", []) for row in splice["insert"]]
        texts += [(row["text"], "literal") for row in inserted]
        texts += [(u["text"], "insert") for u in op.get("updates", []) if "text" in u]
        texts += [(row, "text") for row in op.get("value", [])]
    for holder, key in texts:
        for path in HIDDEN[PATH_LIKE]:
            if holder.get(key):
                holder[key] = holder[key].replace(path, "(path)")
    return out


def _commands(world: AlignedShareWorld) -> Iterator[str]:
    """One name per command applied; a history move's name starts with ``back:``."""
    _ripple(world, 10)
    yield "cut"
    _ripple(world, 13)
    yield "second cut"
    hidden = DocumentCommand(
        type="SuggestPendingEdit",
        payload={"track_id": "reference", "start": 35.38, "end": 35.53},
        client_id="agent",
        role="agent",
        client_seq=None,
    )
    DocumentSyncService.open(world.path).submit(hidden, actor=HOST_AGENT)
    yield "hidden edit"
    _host(
        world,
        "AddComment",
        {"body": "note", "author": "Host", "timeline_start": 3.0},
    )
    yield "comment"
    _ripple(world, 16)
    yield "third cut"
    base = _head(world)
    _ripple_over(world, STRUCK - 1, PATH_LIKE + 1)
    yield "cut over hidden words"
    over = _head(world)
    _history(world, "UndoHistory")
    yield "back: undo over hidden words"
    _history(world, "RedoHistory")
    yield "back: redo over hidden words"
    _history(world, "UndoHistory")
    yield "back: undo again"
    _go_back(world, over)
    yield "back: go back to the cut"
    _go_back(world, base)
    yield "back: go back before the cut"
    _history(world, "UndoHistory")
    yield "back: undo the go back"
    mute = {"action": "mute", "targets": [world.target(12)]}
    _host(world, "EditSelectedRange", mute)
    yield "mute"
    _history(world, "UndoHistory")
    yield "back: undo mute"


def test_the_hidden_words_are_there_to_leak(tmp_path: Path, tmp_workspace: Path) -> None:
    world = _world(tmp_path)
    res = world.client.get(f"/api/document/state?path={quote(str(world.path))}&phase=detail")

    assert any(res.json()["patch"]["transcript"]["words"]["unheard"])
    for text, _ in HIDDEN.values():
        assert text in res.text


def test_no_frame_or_reply_holds_what_the_links_own_read_does_not(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _world(tmp_path)
    links = (*ROLES, "pinned", "paused")
    applied: dict[str, int] = dict.fromkeys(ROLES, 0)
    returned: dict[str, int] = dict.fromkeys(ROLES, 0)
    _pause(world, "paused")

    with _sockets(world, links) as sockets:
        steps = _commands(world)
        while True:
            before = {link: _state(world, link, "full") for link in links}
            if (name := next(steps, None)) is None:
                break
            after = {link: _state(world, link, "full") for link in links}
            for link, socket in sockets.items():
                frame = _until(socket, "Applied")[-1]
                snapshot = frame["snapshot"]
                if link in ("pinned", "paused"):
                    assert not {"delta", "patch", "project"} & snapshot.keys()
                text = json.dumps(frame)
                (held_edit,) = load_project(world.path).editorial.edit_decisions or [None]
                assert HOSTS_ONLY not in text, (link, name)
                assert held_edit is None or held_edit.id not in text, (link, name)
                if link in ROLES and name.startswith("back:"):
                    assert "delta" in snapshot, (link, name)
                    own = _own_facts(world, link)
                    for key, fact in _inserted_facts(frame):
                        assert fact in own[key], (link, name, fact)
                        never = [HIDDEN[i][0] for i in NEVER_READ]
                        assert fact[0] not in never, (link, name, fact)
                        returned[link] += 1
                sent_text = json.dumps(_without_row_paths(frame))
                read_text = {r: json.dumps(_without_row_paths(after[r])) for r in ROLES}
                for index, (secret, _) in HIDDEN.items():
                    if link != "editor" or index in NEVER_READ:
                        assert secret not in sent_text, (link, secret)
                        if link in ROLES:
                            assert secret not in read_text[link], (link, name, secret)
                if "delta" not in snapshot:
                    continue
                applied[link] += 1
                held = {*_leaves(before[link]), *_leaves(after[link])}
                for sent in _sent_strings(frame):
                    assert any(sent in leaf for leaf in held), (link, sent)

    assert all(count >= 3 for count in applied.values()), applied
    assert all(returned.values()), returned

    res = world.guest(
        "editor",
        "EditSelectedRange",
        {"action": "cut", "mode": "ripple", "targets": [world.target(19)]},
    )
    assert res.status_code == 200, res.text
    reply = res.json()
    held = {*_leaves(before["editor"]), *_leaves(_state(world, "editor", "full"))}
    assert reply["snapshot"]["delta"]["audience"] == "guest"
    for sent in _sent_strings(reply):
        assert any(sent in leaf for leaf in held), sent


def _comparable(value: Any) -> str:
    seen: dict[str, str] = {}
    stamps = ("state_token", "base_token", "file", "file_before", "paused_at", "mtime_sec")
    stamps += ("media_seals",)  # each copy of the episode has its own file stamps

    def name(match: re.Match[str]) -> str:
        return seen.setdefault(match.group(0), f"id{len(seen)}")

    def scrub(node: Any) -> Any:
        if isinstance(node, dict):
            return {scrub(k): scrub(v) for k, v in sorted(node.items()) if k not in stamps}
        if isinstance(node, list):
            return [scrub(item) for item in node]
        if isinstance(node, str):
            node = re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+(?:Z|\+00:00)?", "T", node)
            return re.sub(r"(?<![0-9a-z])[0-9a-f]{8,32}(?![0-9a-z])", name, node)
        return node

    return json.dumps(scrub(value))


def _facts(recording: Mapping[str, Any]) -> Iterator[list[Any]]:
    inserted = [f for splice in recording.get("splices", ()) for f in splice["insert"]]
    yield from (fact for fact in [*recording.get("facts", ()), *inserted] if fact is not None)


def _inserted_facts(frame: Mapping[str, Any]) -> Iterator[tuple[tuple[str, Any], list[Any]]]:
    for op in frame["snapshot"]["delta"]["operations"]:
        if op["type"] == "words":
            for recording in op["recordings"]:
                key = (recording["track_id"], recording["source_id"])
                yield from ((key, fact) for fact in _facts(recording))


def _own_facts(world: AlignedShareWorld, link: str) -> dict[tuple[str, Any], list[Any]]:
    words = _state(world, link, "detail")["patch"]["transcript"]["words"]
    return {(r["track_id"], r["source_id"]): r["facts"] for r in words["recordings"]}


def _pause(world: AlignedShareWorld, link: str) -> None:
    url = f"/api/shares/{world.tokens[link]}/pause"
    res = world.client.post(url, json={"path": str(world.path), "paused": True})
    assert res.status_code == 200, res.text


def _run(world: AlignedShareWorld) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {role: [] for role in ROLES}
    with _sockets(world, ROLES) as sockets:
        for _ in _commands(world):
            for role, socket in sockets.items():
                frame = _until(socket, "Applied")[-1]
                out[role].append(_comparable(_without_row_paths(frame)["snapshot"]))
    for role in ("commenter", "editor"):
        res = world.guest(
            role,
            "SuggestPendingEdit",
            {"track_id": "reference", "start": 35.97, "end": 36.56},
        )
        assert res.status_code == 200, res.text
        out[role].append(_comparable(_without_row_paths(res.json())["snapshot"]))
    return out


@pytest.mark.parametrize(
    ("differing", "roles"),
    [(tuple(HIDDEN), ("viewer", "commenter")), (NEVER_READ, ROLES)],
)
def test_words_a_view_may_not_read_change_nothing_it_is_sent(
    differing: tuple[int, ...],
    roles: tuple[str, ...],
    tmp_path: Path,
    tmp_workspace: Path,
) -> None:
    one = _run(_world(tmp_path / "one", differing=differing))
    other = _run(_world(tmp_path / "two", variant=1, differing=differing))

    for role in roles:
        assert one[role] == other[role], role
    assert any('"delta"' in frame for frame in one[roles[0]])


def test_without_the_unheard_list_a_guest_gets_no_words_and_no_delta(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    real = mapper.word_recordings

    def unlisted(*args: Any, **kwargs: Any) -> Any:
        words = dict(real(*args, **kwargs))
        del words["unheard"]
        return words

    with patch.object(mapper, "word_recordings", unlisted):
        world = _world(tmp_path)
        with _sockets(world, ("viewer", "editor")) as sockets:
            _ripple(world, 10)
            viewer = _until(sockets["viewer"], "Applied")[-1]
            editor = _until(sockets["editor"], "Applied")[-1]
        detail = _state(world, "viewer", "detail")

    assert viewer["snapshot"]["resync"]
    assert "delta" in editor["snapshot"]
    assert "words" not in detail["patch"]["transcript"]


def test_an_undo_without_the_unheard_list_gives_back_no_word(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    real = mapper.word_recordings

    def unlisted(*args: Any, **kwargs: Any) -> Any:
        words = dict(real(*args, **kwargs))
        del words["unheard"]
        return words

    with patch.object(mapper, "word_recordings", unlisted):
        world = _world(tmp_path)
        _ripple(world, 10)
        with _sockets(world, ("viewer", "commenter")) as sockets:
            _history(world, "UndoHistory")
            frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    for role, frame in frames.items():
        assert frame["snapshot"] == {"server_seq": frame["server_seq"], "resync": True}, role


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        (
            "SetTranscriptWordSuppressed",
            {"track_id": "reference", "word_index": 12, "suppressed": True},
        ),
        ("SuppressBleed", {"words": [{"track_id": "reference", "word_index": 12}]}),
        (
            "SetTranscriptWordsIgnored",
            {
                "track_id": "reference",
                "start_word_index": 12,
                "end_word_index": 12,
                "ignored": True,
            },
        ),
        (
            "CorrectTranscriptPhrase",
            {
                "track_id": "reference",
                "start_word_index": 12,
                "end_word_index": 12,
                "text": "nearly",
            },
        ),
    ],
    ids=["suppression", "de-bleed", "strike", "correction"],
)
def test_a_history_move_over_a_changed_word_is_no_delta(
    kind: str, payload: dict[str, Any], tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _world(tmp_path)
    before = _head(world)
    _host(world, kind, payload)
    after = _head(world)

    with _sockets(world, ROLES) as sockets:
        for move in (
            lambda: _history(world, "UndoHistory"),
            lambda: _history(world, "RedoHistory"),
            lambda: _go_back(world, before),
            lambda: _go_back(world, after),
        ):
            move()
            for role, socket in sockets.items():
                snapshot = _until(socket, "Applied")[-1]["snapshot"]
                assert "delta" not in snapshot, role


def test_a_restored_cut_that_is_no_history_move_still_resyncs_a_guest(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _world(tmp_path)
    _ripple(world, 10)
    record = load_project(world.path).editorial.edit_log[-1]

    with _sockets(world, ROLES) as sockets:
        _host(world, "RestoreAppliedEdit", {"ids": [record.id]})
        frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    assert [role for role, frame in frames.items() if not frame["snapshot"].get("resync")] == []


def test_a_system_write_that_returns_a_word_still_resyncs_a_guest(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _world(tmp_path)
    uncut = load_project(world.path)

    def uncut_the_episode(project: EpisodeProject) -> None:
        project.timeline = uncut.timeline
        project.editorial = uncut.editorial
        project.transcripts = uncut.transcripts

    with _sockets(world, ROLES) as sockets:
        _ripple(world, 10)
        for socket in sockets.values():
            _until(socket, "Applied")
        submit_system_mutation(
            ProjectWorkspace.open(world.path),
            "uncut",
            uncut_the_episode,
            client_id="system:pipeline",
            projection="full",
        )
        frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    assert [role for role, frame in frames.items() if not frame["snapshot"].get("resync")] == []


@pytest.mark.parametrize(
    ("hide", "span"),
    [
        (("EditSelectedRange", "mute"), (2.0, 2.55)),
        (("SetTranscriptWordsIgnored", 2), (1.0, 2.55)),
    ],
)
def test_a_ripple_cut_over_a_hidden_word_still_reaches_a_guest_as_a_delta(
    hide: tuple[str, Any], span: tuple[float, float], tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _recorded_world(tmp_path)
    kind, what = hide
    if kind == "EditSelectedRange":
        sent = cut(world.path, [(2.0, 2.5)], ["host"], 1)
        _host(world, kind, {"action": what, "targets": sent.payload["targets"]})
    else:
        words = {"track_id": "host", "start_word_index": what, "end_word_index": what}
        _host(world, kind, {**words, "ignored": True})
    ripple = cut(world.path, [span], ["host", "guest"], 2)

    with _sockets(world, ROLES) as sockets:
        _host(world, ripple.type, ripple.payload)
        frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    assert [role for role, frame in frames.items() if "delta" not in frame["snapshot"]] == []


def test_a_guest_who_selects_words_keeps_each_cuts_unsure_words_after_an_undo(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _recorded_world(tmp_path)
    staged = {"track_id": "host", "start_word_index": 6, "end_word_index": 7}
    _host(world, "StageWordsCut", {**staged, "review_required": True})
    _host(world, "AddChapter", {"time": 1.0, "title": "c"})

    def rows(role: str) -> list[dict[str, Any]]:
        return _state(world, role, "full")["project"]["pending_edits"]

    with _sockets(world, ROLES) as sockets:

        def applied(kind: str) -> dict[str, list[dict[str, Any]]]:
            _history(world, kind)
            frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}
            return {
                role: [
                    op
                    for op in frame["snapshot"]["delta"]["operations"]
                    if op["section"] == "pending_edits"
                ]
                for role, frame in frames.items()
            }

        held = {role: rows(role) for role in ROLES}
        # Undoing the chapter leaves each page its row, unsure words and all.
        assert applied("UndoHistory") == {role: [] for role in ROLES}
        for role in ROLES:
            assert rows(role) == held[role], role
        applied("UndoHistory")  # the staged cut leaves
        redone = applied("RedoHistory")

    for role in ROLES:
        ((splice,),) = [op["splices"] for op in redone[role]]
        (row,) = splice["insert"]
        (read,) = rows(role)
        assert row.get("unsure_words") == read.get("unsure_words"), role
        assert ("unsure_words" in row) is (role != "viewer"), role


def test_a_new_word_is_never_put_on_a_page_by_a_delta(tmp_path: Path, tmp_workspace: Path) -> None:
    world = _world(tmp_path)
    fix = {"track_id": "reference", "start_word_index": 11, "end_word_index": 11, "text": "nearly"}

    with _sockets(world, ROLES) as sockets:
        _host(world, "CorrectTranscriptPhrase", fix)
        frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    for role, frame in frames.items():
        assert frame["snapshot"]["resync"], role
        assert "nearly" not in json.dumps(frame), role


def test_guest_resync_phase_full_recovers_word_correction_in_one_read(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _recorded_world(tmp_path)
    staged = {"track_id": "host", "start_word_index": 6, "end_word_index": 7}
    _host(world, "StageWordsCut", {**staged, "review_required": True})
    _host(world, "AddComment", {"body": "room note", "author": "Host", "timeline_start": 1.0})
    fix = {"track_id": "host", "start_word_index": 2, "end_word_index": 2, "text": "two words"}

    with _sockets(world, ROLES) as sockets:
        _host(world, "CorrectTranscriptPhrase", fix)
        frames = {role: _until(s, "Applied")[-1] for role, s in sockets.items()}

    for role in ROLES:
        assert frames[role]["snapshot"]["resync"], role
        full = _state(world, role, "full")
        shell = _state(world, role, "shell")
        detail = _state(world, role, "detail")
        project = full["project"]
        assert project["meta"]["hydration"]["transcript_words"] is True, role
        words = project["transcript"]["words"]
        assert words["detail"] == ("reading" if role == "viewer" else "full"), role
        assert words == detail["patch"]["transcript"]["words"], role
        assert project["transcript"] == detail["patch"]["transcript"], role
        assert project["clips"] == shell["project"]["clips"], role
        assert "two words" in json.dumps(project["transcript"]), role
        assert "room note" in json.dumps(project), role
        assert str(tmp_path) not in json.dumps(project), role
        (pending_row,) = project["pending_edits"]
        assert ("unsure_words" in pending_row) is (role != "viewer"), role

    pinned_full = _state(world, "pinned", "full")["project"]
    assert pinned_full["meta"]["hydration"]["transcript_words"] is True
    assert pinned_full["transcript"]["words"]["detail"] == "reading"
    assert "two words" not in json.dumps(pinned_full["transcript"])

    from podcast_mcp.services.collaboration import sanitize_guest_document_event

    none_snap = sanitize_guest_document_event(
        {"snapshot": DocumentSyncService.open(world.path).document_snapshot(projection="full")},
        reading=[],
    )["snapshot"]
    assert none_snap["project"]["meta"]["hydration"]["transcript_words"] is False
    assert "words" not in none_snap["project"]["transcript"]


def test_a_pinned_viewers_facts_hold_text_and_times_only(
    tmp_path: Path, tmp_workspace: Path
) -> None:
    world = _world(tmp_path)

    words = _state(world, "pinned", "detail")["patch"]["transcript"]["words"]

    facts = [f for r in words["recordings"] for f in r["facts"] if f is not None]
    assert words["detail"] == "reading"
    assert facts and all(len(fact) == 3 for fact in facts)


def test_each_side_is_filtered_with_the_edits_hidden_on_that_side() -> None:
    comment = {"id": "c1", "body": "note", "edit_decision_id": "e1"}
    sections = split({"comments": [comment]})
    deltas = GuestDeltas(
        path="hidden-sides",
        before=sections,
        after=sections,
        hidden=(frozenset({"e1"}), frozenset()),
        envelope={"server_seq": 2, "base_seq": 1, "base_token": "t", "projection": "shell"},
    )

    (op,) = deltas.for_view(GuestView.VIEWER)["delta"]["operations"]

    assert op["section"] == "comments"
    assert '"edit_decision_id": "e1"' in json.dumps(op)


def test_different_projects_build_guest_deltas_in_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from podcast_mcp.services.document_sync import guest_deltas as mod

    filtered_views.clear()
    real_filtered = mod._filtered
    barrier = Barrier(2, timeout=2.0)
    entered: set[str] = set()

    def synced_filtered(
        sections: Any,
        hidden: frozenset[str],
        view: GuestView,
    ) -> Any:
        comments = sections.get("comments", ())
        tag = comments[0]["id"] if comments else ""
        if tag in ("proj-a", "proj-b") and tag not in entered:
            entered.add(tag)
            # Both projects must be inside _filtered concurrently; a single global lock deadlocks.
            barrier.wait()
        return real_filtered(sections, hidden, view)

    monkeypatch.setattr(mod, "_filtered", synced_filtered)

    deltas_a = GuestDeltas(
        path="parallel-proj-a",
        before=split({"comments": []}),
        after=split({"comments": [{"id": "proj-a", "body": "hello a"}]}),
        hidden=(frozenset(), frozenset()),
        envelope={"server_seq": 2, "base_seq": 1, "base_token": "ta", "projection": "shell"},
    )
    deltas_b = GuestDeltas(
        path="parallel-proj-b",
        before=split({"comments": []}),
        after=split({"comments": [{"id": "proj-b", "body": "hello b"}]}),
        hidden=(frozenset(), frozenset()),
        envelope={"server_seq": 2, "base_seq": 1, "base_token": "tb", "projection": "shell"},
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(deltas_a.for_view, GuestView.VIEWER)
        fb = pool.submit(deltas_b.for_view, GuestView.VIEWER)
        res_a = fa.result(timeout=5.0)
        res_b = fb.result(timeout=5.0)

    assert res_a["delta"]["operations"][0]["section"] == "comments"
    assert res_b["delta"]["operations"][0]["section"] == "comments"
    assert not mod._PROJECT_LOCKS


def test_same_project_concurrent_views_build_once_and_release_lock_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from podcast_mcp.services.document_sync import guest_deltas as mod

    filtered_views.clear()
    real_build = GuestDeltas._build
    build_started = Event()
    release_build = Event()
    calls = 0

    def slow_build(self: GuestDeltas, view: GuestView) -> Any:
        nonlocal calls
        calls += 1
        build_started.set()
        release_build.wait(timeout=2.0)
        return real_build(self, view)

    monkeypatch.setattr(GuestDeltas, "_build", slow_build)

    deltas = GuestDeltas(
        path="same-proj-dedup",
        before=split({"comments": []}),
        after=split({"comments": [{"id": "c1", "body": "shared"}]}),
        hidden=(frozenset(), frozenset()),
        envelope={"server_seq": 2, "base_seq": 1, "base_token": "t", "projection": "shell"},
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(deltas.for_view, GuestView.VIEWER)
        assert build_started.wait(timeout=2.0)
        second = pool.submit(deltas.for_view, GuestView.VIEWER)
        release_build.set()
        out1 = first.result(timeout=5.0)
        out2 = second.result(timeout=5.0)

    assert calls == 1
    assert out1 is out2
    assert not mod._PROJECT_LOCKS

    # Unexpected exception must still release and evict the per-project lock slot.
    def boom(self: GuestDeltas, view: GuestView) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(GuestDeltas, "_build", boom)
    broken = GuestDeltas(
        path="same-proj-error",
        before=split({"comments": []}),
        after=split({"comments": []}),
        hidden=(frozenset(), frozenset()),
        envelope={"server_seq": 2, "base_seq": 1, "base_token": "t", "projection": "shell"},
    )
    with pytest.raises(RuntimeError, match="boom"):
        broken.for_view(GuestView.VIEWER)
    assert not mod._PROJECT_LOCKS


def test_multi_project_guest_deltas_load_under_cache_eviction() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from podcast_mcp.services.document_sync import guest_deltas as mod

    filtered_views.clear()
    views = tuple(GuestView)

    def run_project(proj_idx: int) -> None:
        path = f"load-proj-{proj_idx}"
        prev = split({"comments": []})
        for step in range(1, 25):
            nxt = split({"comments": [{"id": f"c-{proj_idx}-{step}", "body": f"note {step}"}]})
            deltas = GuestDeltas(
                path=path,
                before=prev,
                after=nxt,
                hidden=(frozenset(), frozenset()),
                envelope={
                    "server_seq": step + 1,
                    "base_seq": step,
                    "base_token": f"t-{step}",
                    "projection": "shell",
                },
            )
            for view in views:
                reply = deltas.for_view(view)
                assert "delta" in reply
                assert reply["delta"]["operations"][0]["section"] == "comments"
            if step % 8 == 0 and proj_idx == 0:
                filtered_views.clear()
            prev = nxt

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(run_project, i) for i in range(6)]
        for fut in futures:
            fut.result(timeout=15.0)

    assert not mod._PROJECT_LOCKS


LINKS = ("viewer", "commenter", "editor", "paused", "pinned")


def _recorded_world(workspace: Path) -> AlignedShareWorld:
    path = build(workspace)
    premix = path.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(exist_ok=True)
    _silence(premix)
    version = ReviewService(ProjectWorkspace.open(path)).publish(label="shared")
    tokens = {
        link: create_share(
            load_project(path),
            review_version_id=version["id"],
            capabilities=capabilities_for_role(link if link in ROLES else "viewer"),
            follow_latest=link != "pinned",
        )["token"]
        for link in LINKS
    }
    return AlignedShareWorld(TestClient(create_app()), path, tokens)


def _record(workspace: Path) -> dict[str, Any]:
    world = _recorded_world(workspace)
    path = world.path
    seq = 0

    def host(kind: str, payload: dict[str, Any], actor: Any = HOST_PERSON) -> None:
        nonlocal seq
        seq += 1
        command = DocumentCommand(
            type=kind, payload=payload, client_id="host", role="host", client_seq=seq
        )
        command.command_id = uuid.UUID(int=seq).hex
        DocumentSyncService.open(path).submit(command, actor=actor, intent="apply")

    def ripple(start: float, end: float) -> None:
        sent = cut(path, [(start, end)], ["host", "guest"], 1)
        host(sent.type, sent.payload)

    def agent_edit() -> str:
        (edit,) = load_project(path).editorial.edit_decisions
        return edit.id

    def note_on_edit() -> None:
        note = {"body": "note", "author": "Host", "timeline_start": 2.0}
        host("AddComment", {**note, "edit_decision_id": agent_edit()})

    def pause(paused: bool) -> None:
        url = f"/api/shares/{world.tokens['paused']}/pause"
        res = world.client.post(url, json={"path": str(path), "paused": paused})
        assert res.status_code == 200, res.text

    def reads(link: str) -> dict[str, Any]:
        return {phase: _state(world, link, phase) for phase in ("shell", "detail")}

    def history(kind: str, **payload: Any) -> None:
        host(kind, {**payload, "expected_head_id": load_project(path).history.head_id()})

    def go_back() -> None:
        # The last deep cut: undone by now, so its words leave the pages again.
        history("RestoreHistory", target={"entry_id": deep})

    deep = ""
    fix = {"track_id": "host", "start_word_index": 2, "end_word_index": 2, "text": "two words"}
    staged = {"track_id": "host", "start": 14.0, "end": 14.3}
    steps = (
        ("cut", lambda: ripple(1.0, 1.5)),
        ("second cut", lambda: ripple(3.0, 3.5)),
        ("phrase fix", lambda: host("CorrectTranscriptPhrase", fix)),
        ("cut after a fix", lambda: ripple(6.0, 6.5)),
        ("hidden edit", lambda: host("SuggestPendingEdit", staged, HOST_AGENT)),
        ("note on a hidden edit", note_on_edit),
        ("hidden edit rejected", lambda: host("RejectEdits", {"ids": [agent_edit()]})),
        ("marker", lambda: host("AddChapter", {"time": 1.0, "title": "A"})),
        ("pause", lambda: pause(True)),
        ("cut while paused", lambda: ripple(8.0, 8.5)),
        ("resume", lambda: pause(False)),
        ("cut after resume", lambda: ripple(10.0, 10.5)),
        ("undo", lambda: history("UndoHistory")),
        ("redo", lambda: history("RedoHistory")),
        ("undo again", lambda: history("UndoHistory")),
        *((f"deep cut {n}", lambda n=n: ripple(0.3 + n * 0.8, 0.45 + n * 0.8)) for n in range(12)),
        *((f"deep undo {n}", lambda: history("UndoHistory")) for n in range(12)),
        ("go back", go_back),
    )
    boot = {link: reads(link) for link in LINKS}
    recorded: list[dict[str, Any]] = []
    with _sockets(world, LINKS) as sockets:
        for name, run in steps:
            run()
            if name == "deep cut 11":
                deep = load_project(path).history.head_id()
            step: dict[str, Any] = {"name": name, "frames": {}}
            for link, socket in sockets.items():
                if name in ("pause", "resume") and link == "paused":
                    frames = _until(socket, "SharePauseState")[:-1]
                elif name == "resume":
                    continue
                else:
                    frames = [_until(socket, "Applied")[-1]]
                step["frames"][link] = frames
            # The stack is read at its two ends; every step still has to apply.
            if not name.startswith("deep") or name.endswith(" 11"):
                step["reads"] = {link: reads(link) for link in LINKS}
            recorded.append(step)
    return {"boot": boot, "steps": recorded}


def _recorded(root: Path) -> dict[str, Any]:
    snapshot_cache.__init__()
    word_views.clear()
    page_views.clear()
    filtered_views.clear()
    case = _record(root / "guest")
    for step in case["steps"]:
        for frames in step["frames"].values():
            for frame in frames:
                if frame.get("paused_at"):
                    frame["paused_at"] = "2026-01-01T00:00:00Z"
    case = _stable(case, root / "guest")
    bodies: list[str] = []

    def body_index(body: Any) -> int:
        text = json.dumps(body)
        if text not in bodies:
            bodies.append(text)
        return bodies.index(text)

    for reads in (case["boot"], *(s["reads"] for s in case["steps"] if "reads" in s)):
        for link, found in reads.items():
            reads[link] = {phase: body_index(body) for phase, body in found.items()}
    return {**case, "bodies": [json.loads(text) for text in bodies]}


def test_the_recorded_guest_session_stays_true(tmp_path: Path) -> None:
    case = _recorded(tmp_path)

    assert case == json.loads(SESSIONS.read_text(encoding="utf-8"))
    frames = {
        step["name"]: {
            link: "delta" in found[-1]["snapshot"] for link, found in step["frames"].items()
        }
        for step in case["steps"]
    }
    moves = [name for name in frames if "undo" in name or name in ("redo", "go back")]
    assert len(moves) == 16
    for name in ("cut", "second cut", "cut after a fix", *moves):
        assert all(frames[name][role] for role in ROLES), name


if __name__ == "__main__" and sys.argv[1:] == ["--write"]:
    with tempfile.TemporaryDirectory() as root:
        SESSIONS.write_text(
            json.dumps(_recorded(Path(root)), separators=(",", ":")) + "\n", encoding="utf-8"
        )
