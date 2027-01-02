from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON
from join_placement_helpers import force_placement
from pause_policy_public_helpers import configure, defaults
from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.models import EditMode, load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import UNSURE_WORD_REASON, EpisodeService, PlayService
from podcast_mcp.services.document.boundary import TrimBoundaryTarget, boundary_context
from podcast_mcp.services.document.review_triage import ReviewTriageService
from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result
from podcast_mcp.services.document_sync.held_preview import REPLAYABLE
from podcast_mcp.util.coded_error import CodedValueError
from test_cut_range_wire import _applied, _build, _held

pytestmark = pytest.mark.refine_gate


def _review_episode(path: str) -> Path:
    episode = Path(path)
    project = load_project(episode)
    project.meta.agent_review = "required"
    save_project(project)
    return episode


def _queue(path, start, end):
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(path, "CutRange", {"start": start, "end": end, "mode": "ripple"})
    return held.value.envelope["proposal_ids"][0]


def _held_json(path):
    out = CliRunner().invoke(app, ["edit", "held", "--project", str(path), "--json"])
    assert out.exit_code == 0, out.output
    return json.loads(out.stdout)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    configure(monkeypatch, defaults())
    force_placement(monkeypatch, 2)


def _approve_all(path):
    with acting_as(HOST_PERSON):
        out = CliRunner().invoke(app, ["edit", "approve", "--project", str(path), "--all"])
    assert out.exit_code in (0, 1), out.output
    return {e.id for e in load_project(path).edit_decisions}


def test_edit_held_lists_the_held_commands_that_approval_holds(tmp_path):
    episode = _review_episode(_held(tmp_path))
    ids = [_queue(episode, 0.2, 0.65), _queue(episode, 0.75, 0.95)]

    with _writes_nothing(episode):
        rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [(i, "held") for i in ids]
    assert all("cuts Guest's speech" in r["reason"] for r in rows)
    assert _approve_all(episode) == set(ids)


def test_edit_held_only_reports_on_the_requested_ids(tmp_path):
    episode = _review_episode(_held(tmp_path))
    cut = _queue(episode, 0.2, 0.65)
    rename = _hold(episode, "RenameProject", {"name": "Renamed"})

    with _writes_nothing(episode):
        out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode), "--ids", rename])

    assert out.exit_code == 0, out.output
    assert "No holds found for the requested IDs." in out.output
    assert "approve --all" not in out.output
    assert _approve_all(episode) == {cut}


def test_edit_held_follows_an_earlier_queued_cut_as_approval_does(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    ids = [_queue(episode, 0.2, 0.65), _queue(episode, 2.5, 2.95)]

    assert _held_json(episode) == []
    out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)])
    assert "Nothing is held" in out.output
    assert not _approve_all(episode) & set(ids)


def test_edit_held_names_the_commands_it_does_not_check(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(episode, "AddEffect", {"track_id": "host", "preset": "eq_warm"})
    edit_id = held.value.envelope["proposal_ids"][0]

    out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)])

    assert "approve --all would apply every pending proposal" not in out.output
    assert f"Not checked {edit_id}:" in out.output
    assert [(r["id"], r["status"]) for r in _held_json(episode)] == [(edit_id, "not_checked")]


def test_play_context_claims_no_check_for_a_command_it_does_not_check(tmp_path):
    episode = _review_episode(_held(tmp_path))
    cut = _queue(episode, 0.2, 0.65)
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(
            episode,
            "SetEnvelope",
            {
                "track_id": "host",
                "points": [{"id": "p1", "time": 0.4, "value": 0.5}],
                "expected_points": [],
            },
        )
    envelope = held.value.envelope["proposal_ids"][0]

    ctx = PlayService(ProjectWorkspace.open(episode)).audition_context(0.0, 2.0, include_dsp=False)
    rows = {row["id"]: row for row in ctx["edits"]["pending"]}

    assert rows[cut]["audio_check"]["status"] == "held"
    assert "audio_check" not in rows[envelope]


_WRITES = ("os.rename", "os.remove", "os.mkdir", "os.rmdir", "os.truncate", "os.link", "os.symlink")
_watch: list[tuple[Path, list[str]]] = []


def _audit(event, args):
    if not _watch or not args or not isinstance(args[0], str | bytes | os.PathLike):
        return
    root, seen = _watch[0]
    writes = event in _WRITES
    if event == "open":
        writes = bool(args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
    if writes and os.fsdecode(args[0]).startswith(str(root)):
        seen.append(f"{event} {os.fsdecode(args[0])}")


sys.addaudithook(_audit)


@contextmanager
def _writes_nothing(path):
    before = _snapshot(path)
    seen: list[str] = []
    _watch.append((path.parent, seen))
    try:
        yield
    finally:
        _watch.clear()
    assert seen == []
    assert _snapshot(path) == before


def _rows(db):
    with closing(sqlite3.connect(db)) as connection:
        return list(connection.iterdump())


def _snapshot(path):
    """Every file under the episode; a journal database by its rows, not by how it is paged."""
    return {
        p: _rows(p) if p.suffix == ".db" else p.read_bytes()
        for p in path.parent.rglob("*")
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    }


def _hold(path, command_type, payload):
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost) as held:
        submit_host_command_result(path, command_type, payload)
    return held.value.envelope["proposal_ids"][0]


def _person(path, command_type, payload):
    with acting_as(HOST_PERSON):
        return submit_host_command_result(path, command_type, payload)


def _chapter(path):
    _person(path, "AddChapter", {"time": 1.0, "title": "Intro"})
    return {"time": 1.0, "title": "Intro"}


def _pending_cut(path, start, end):
    old = {e.id for e in load_project(path).edit_decisions}
    _person(path, "StageTimeRangeCut", {"track_id": "host", "start": start, "end": end})
    (new,) = {e.id for e in load_project(path).edit_decisions} - old
    return new


def _pending_update(path):
    edit_id = _pending_cut(path, 2.0, 2.4)
    edit = next(e for e in load_project(path).edit_decisions if e.id == edit_id)
    fields = ("track_id", "type", "timebase", "start", "end")
    expected = edit.model_dump(mode="json", include=set(fields))
    return {"id": edit_id, "start": 2.0, "end": 2.6, "expected": expected}


def _trim(path):
    token = boundary_context(
        load_project(path),
        TrimBoundaryTarget(clip_id="host-0", edge="out", mode=EditMode.GAP),
        defaults=load_defaults(),
    ).token
    return {
        "clip_id": "host-0",
        "edge": "out",
        "source_sec": 5.5,
        "mode": "gap",
        "expected_token": token,
    }


_SPAN = {"source_start": 2.0, "source_end": 2.5, "insert_at": 4.0}
_CASES = {
    "AddChapter": lambda _: {"time": 1.0, "title": "One"},
    "AddTrack": lambda _: {"label": "Extra"},
    "CutRange": lambda _: {"start": 2.0, "end": 2.5, "mode": "ripple"},
    "DeleteChapter": _chapter,
    "DuplicateSegment": lambda _: _SPAN,
    "InsertGap": lambda _: {"at_time": 2.0},
    "MoveByText": lambda _: {"source_query": "h1 h2", "destination_query": "g1"},
    "MoveClips": lambda _: {
        "clips": [{"clip_id": "guest", "timeline_start": 20.0, "track_id": "guest"}]
    },
    "MoveSegment": lambda _: _SPAN,
    "RemoveTrack": lambda _: {"track_id": "guest"},
    "RenameProject": lambda _: {"name": "Renamed"},
    "ReorderTrack": lambda _: {"track_id": "guest", "index": 0},
    "RippleDeleteText": lambda _: {"query": "h1 h2"},
    "SetClipFade": lambda _: {
        "clip_id": "host-0",
        "fade_in_ms": 20,
        "fade_out_ms": 20,
        "expected": {"fade_in_ms": 0, "fade_out_ms": 0},
    },
    "SetClipGain": lambda _: {"clip_id": "host-0", "gain_db": -3.0, "expected": {"gain_db": 0.0}},
    "SetEnvelope": lambda _: {
        "track_id": "host",
        "points": [{"id": "p1", "time": 0.4, "value": 0.5}],
        "expected_points": [],
    },
    "SetTrackFader": lambda _: {"track_id": "host", "fader_db": -3.0},
    "SetTrackMeta": lambda _: {"track_id": "host", "label": "Main"},
    "SetTrackMute": lambda _: {"track_id": "host", "muted": True},
    "ShortenWordGaps": lambda _: {"max_gap_sec": 0.5},
    "TrimClipEdge": _trim,
    "UpdateChapter": lambda path: {
        "old_time": _chapter(path)["time"],
        "old_title": "Intro",
        "time": 1.5,
        "title": "Later",
    },
    "UpdatePendingEdit": _pending_update,
}


def test_every_replayable_command_has_a_case():
    assert set(_CASES) == REPLAYABLE


@pytest.mark.parametrize("command_type", sorted(_CASES))
def test_a_replayed_command_writes_nothing_and_matches_approval(tmp_path, command_type):
    episode = _review_episode(_applied(tmp_path))
    command = _hold(episode, command_type, _CASES[command_type](episode))

    with _writes_nothing(episode):
        rows = _held_json(episode)

    held = {r["id"] for r in rows if r["status"] == "held"}
    assert [r for r in rows if r["status"] == "not_checked"] == []
    assert held == _approve_all(episode) & {command}


def test_a_pending_cut_that_an_earlier_held_cut_takes_out_is_dropped(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    _queue(episode, 2.0, 2.95)
    cut = _pending_cut(episode, 2.2, 2.6)

    with _writes_nothing(episode):
        rows = _held_json(episode)
        out = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)])

    assert [(r["id"], r["status"]) for r in rows] == [(cut, "dropped")]
    assert f"Dropped {cut}:" in out.output
    assert "Nothing is held" not in out.output
    ctx = PlayService(ProjectWorkspace.open(episode)).audition_context(0.0, 6.0, include_dsp=False)
    assert "audio_check" not in {r["id"]: r for r in ctx["edits"]["pending"]}[cut]
    assert cut not in _approve_all(episode)
    assert not any(cut in r.decision_ids for r in load_project(episode).editorial.edit_log)


def test_items_after_a_command_that_is_not_replayed_are_not_checked(tmp_path):
    episode = _review_episode(_held(tmp_path))
    before = _queue(episode, 0.2, 0.65)
    effect = _hold(episode, "AddEffect", {"track_id": "host", "preset": "eq_warm"})
    after = _queue(episode, 0.75, 0.95)
    pending = _pending_cut(episode, 2.0, 2.4)

    rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [
        (before, "held"),
        (effect, "not_checked"),
        (after, "not_checked"),
        (pending, "not_checked"),
    ]
    assert all(effect in r["reason"] for r in rows[2:])
    ctx = PlayService(ProjectWorkspace.open(episode)).audition_context(0.0, 6.0, include_dsp=False)
    checks = {r["id"]: r.get("audio_check", {}).get("status") for r in ctx["edits"]["pending"]}
    assert checks[before] == "held"
    assert [checks.get(i) for i in (after, pending)] == [None, None]


def test_a_cut_after_a_replayed_track_removal_is_judged_without_the_track(tmp_path):
    episode = _review_episode(_held(tmp_path))
    removal = _hold(episode, "RemoveTrack", {"track_id": "guest"})
    cut = _queue(episode, 0.2, 0.65)

    held = {r["id"] for r in _held_json(episode) if r["status"] == "held"}

    assert held == _approve_all(episode) & {removal, cut}


def test_batch_play_context_claims_what_the_single_window_does(tmp_path):
    episode = _review_episode(_held(tmp_path))
    cut = _queue(episode, 0.2, 0.65)
    envelope = _hold(episode, "SetEnvelope", _CASES["SetEnvelope"](episode))
    service = PlayService(ProjectWorkspace.open(episode))

    batch = service.audition_context_batch(windows=[(0.0, 2.0)], include_dsp=False)

    rows = {row["id"]: row for row in batch["windows"][0]["edits"]["pending"]}
    assert rows[cut]["audio_check"]["status"] == "held"
    assert "audio_check" not in rows[envelope]


def test_a_later_cut_follows_what_an_earlier_replayed_command_moved(tmp_path):
    episode = _review_episode(_held(tmp_path))
    gap = _hold(episode, "InsertGap", {"at_time": 0.0, "duration_sec": 2.0})
    cut = _queue(episode, 0.2, 0.65)

    rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [(cut, "held")]
    assert "cuts Guest's speech" in rows[0]["reason"]
    assert _approve_all(episode) & {gap, cut} == {cut}


def test_a_replay_that_fails_leaves_no_change_behind(tmp_path, monkeypatch):
    episode = _review_episode(_held(tmp_path))

    def torn(self, name):
        self.ws.project.clips = []
        raise CodedValueError("torn", code="torn")

    broken = _hold(episode, "RenameProject", {"name": "Renamed"})
    cut = _queue(episode, 0.2, 0.65)
    monkeypatch.setattr(EpisodeService, "rename_project", torn)

    rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [(broken, "held"), (cut, "held")]
    assert "cuts Guest's speech" in rows[1]["reason"]


def _pause_cut(path, start, end):
    old = {e.id for e in load_project(path).edit_decisions}
    _person(
        path,
        "StageTimeRangeCut",
        {"track_id": "host", "start": start, "end": end, "reason": "pause:long"},
    )
    (new,) = {e.id for e in load_project(path).edit_decisions} - old
    return new


def _long_pause(tmp_path):
    return _review_episode(_build(tmp_path, ([(0, 0.2), (5, 5.2)], [(0, 0.2), (5, 5.2)]), "quiet"))


def _triage(path, **kw):
    ws = ProjectWorkspace.open(path)
    bundle, _ = ReviewTriageService(ws).triage(**kw)
    return {row["edit"]["id"]: row for row in bundle["items"] if row["edit"] is not None}


@pytest.mark.parametrize(
    ("command_type", "payload", "says"),
    [
        ("AddEffect", {"track_id": "host", "preset": "eq_warm"}, "Not checked"),
        ("CutRange", {"start": 0.9, "end": 3.6, "mode": "ripple"}, "Dropped"),
    ],
)
def test_triage_never_clears_an_item_the_preview_could_not_vouch_for(
    tmp_path, command_type, payload, says
):
    episode = _long_pause(tmp_path)
    alone = _pause_cut(episode, 1.0, 3.5)
    assert _triage(episode)[alone]["bucket"] == "auto_clearable"
    _person(episode, "RejectEdits", {"ids": [alone]})
    _hold(episode, command_type, payload)
    cut = _pause_cut(episode, 1.0, 3.5)

    row = _triage(episode)[cut]

    assert row["bucket"] == "agent_triage"
    assert says in row["recommendation"]
    assert "no safety holds" not in row["recommendation"]
    assert cut not in _triage(episode, buckets=["auto_clearable"], limit=1)


def test_a_pending_cut_approval_refuses_is_held_and_nothing_after_it_is_checked(tmp_path):
    episode = _long_pause(tmp_path)
    removal = _hold(episode, "RemoveTrack", {"track_id": "guest"})
    cut = _pause_cut(episode, 1.0, 3.5)
    rename = _hold(episode, "RenameProject", {"name": "Renamed"})

    with _writes_nothing(episode):
        rows = _held_json(episode)
        text = CliRunner().invoke(app, ["edit", "held", "--project", str(episode)]).output
        contexts = list(_play_checks(episode))
        row = _triage(episode)[cut]

    assert [(r["id"], r["status"]) for r in rows] == [(cut, "held"), (rename, "not_checked")]
    assert "Transcript refine is required" in rows[0]["reason"]
    assert "approval stops" in rows[1]["reason"]
    assert "--override-audio-checks" not in text
    assert "still runs what was not checked" not in text
    assert "Nothing is held" not in text
    for checks in contexts:
        assert checks[cut] == {"status": "held", "reason": rows[0]["reason"]}
        assert checks.get(rename) is None
    assert row["bucket"] != "auto_clearable"
    assert "Transcript refine is required" in row["recommendation"]
    assert removal not in _approve_all(episode)
    assert {cut, rename} <= {e.id for e in load_project(episode).edit_decisions}


def test_a_pending_cut_on_a_stale_refine_is_held_without_any_held_command(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    cut = _pause_cut(episode, 2.2, 2.6)
    _person(episode, "RemoveTrack", {"track_id": "guest"})

    rows = _held_json(episode)

    assert [(r["id"], r["status"]) for r in rows] == [(cut, "held")]
    assert "Transcript refine is required" in rows[0]["reason"]
    assert cut in _approve_all(episode)


def _play_checks(episode):
    play = PlayService(ProjectWorkspace.open(episode))
    single = play.audition_context(0.0, 6.0, include_dsp=False)
    batch = play.audition_context_batch(windows=[(0.0, 6.0)], include_dsp=False)
    for ctx in (single, batch["windows"][0]):
        yield {row["id"]: row.get("audio_check") for row in ctx["edits"]["pending"]}


def test_edit_held_lists_a_cut_bulk_approval_leaves_for_an_unsure_word(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    project = load_project(episode)
    for transcript in project.transcripts:
        if transcript.track_id == "host":
            for word in transcript.words:
                word.confidence = 0.01
    save_project(project)
    command = _hold(episode, "RenameProject", {"name": "Renamed"})
    unsure = _pending_cut(episode, 0.95, 1.25)
    clear = _pending_cut(episode, 2.2, 2.6)

    rows = _held_json(episode)

    assert [(r["id"], r["reason"]) for r in rows] == [(unsure, UNSURE_WORD_REASON)]
    for checks in _play_checks(episode):
        assert checks[unsure] == {"status": "held", "reason": UNSURE_WORD_REASON}
        assert checks[clear] == {"status": "clean"}
    assert _approve_all(episode) & {command, unsure, clear} == {unsure}


def test_edit_held_keeps_a_command_that_overrides_the_audio_checks(tmp_path):
    episode = _review_episode(_held(tmp_path))
    cut = _hold(
        episode,
        "CutRange",
        {"start": 0.2, "end": 0.65, "mode": "ripple", "override_audio_checks": True},
    )

    assert _held_json(episode) == []
    for checks in _play_checks(episode):
        assert checks[cut] is None
    assert cut not in _approve_all(episode)


def test_triage_never_clears_a_pause_cut_that_approval_holds(tmp_path):
    episode = _review_episode(_applied(tmp_path))
    cut = _pause_cut(episode, 2.2, 2.6)

    (held,) = _held_json(episode)
    row = _triage(episode)[cut]

    assert held["id"] == cut
    assert row["bucket"] == "agent_triage"
    assert "approval holds this" in row["recommendation"]
    assert cut in _approve_all(episode)


def test_a_stale_gain_change_never_suggests_an_audio_override(tmp_path):
    episode = _review_episode(_held(tmp_path))
    gain = _CASES["SetClipGain"](episode)
    first = _hold(episode, "SetClipGain", gain)
    stale = _hold(episode, "SetClipGain", {**gain, "gain_db": -4.0})

    runner = CliRunner()
    project = ["--project", str(episode)]
    preview = runner.invoke(app, ["edit", "held", *project])
    with acting_as(HOST_PERSON):
        approval = runner.invoke(app, ["edit", "approve", *project, "--all"])

    for result in (preview, approval):
        assert result.exit_code == 0, result.output
        assert stale in result.output
        assert "--override-audio-checks" not in result.output
    pending = {e.id for e in load_project(episode).edit_decisions}
    assert pending & {first, stale} == {stale}
