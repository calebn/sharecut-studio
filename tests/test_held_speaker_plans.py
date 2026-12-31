from __future__ import annotations

import errno
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from combined_contract_helpers import State, open_workspace
from hold_support import head_seq, held_items, hold, host, journal
from podcast_mcp.edits.speaker_plans import PLAN_DIR, PLAN_GRACE_SEC, drop_orphan_plans
from podcast_mcp.edits.speaker_split import SplitMediaIdentity, split_track_by_speaker
from podcast_mcp.engines.speaker_id import SpeakerProfile
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools.document import submit_document_command_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.command_summary import (
    describe_apply_speaker_plan,
    describe_move_lane_span,
)
from podcast_mcp.services.media import speaker_plans
from podcast_mcp.util.coded_error import CodedError
from test_combined_commit_contract import _host_friend_is_bleed, _speaker_seams

pytestmark = pytest.mark.agent_review_required

CLAUDE = Implementation(name="claude-code", version="1")
PLAN_TOOLS = [
    ("gate", "speaker_gate_track_tool", {"track_id": "host"}),
    ("attribute", "speaker_attribute_tool", {}),
]
GATE_WORDS = ("hello", "there", "friend")


@pytest.fixture
def svc(
    tmp_path: Path, ten_second_silence_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> DocumentSyncService:
    _speaker_seams(monkeypatch)
    ws = open_workspace(
        tmp_path / "ep", ten_second_silence_wav, State.FRESH, arrange=_host_friend_is_bleed
    )
    return DocumentSyncService.open(ws.path)


def _set_review(svc: DocumentSyncService, review: str) -> None:
    project = load_project(Path(svc.ws.path))
    project.meta.agent_review = review  # type: ignore[assignment]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()


async def _raw(svc: DocumentSyncService, tool: str, arguments: dict[str, Any]) -> Any:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            return await client.call_tool(tool, {"project_path": str(svc.ws.path), **arguments})


async def _call(svc: DocumentSyncService, tool: str, **arguments: Any) -> dict[str, Any]:
    reply = await _raw(svc, tool, arguments)
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


async def _call_error(svc: DocumentSyncService, tool: str, **arguments: Any) -> str:
    reply = await _raw(svc, tool, arguments)
    assert reply.is_error is True
    return str(reply.content[0].text)


def _words(svc: DocumentSyncService) -> list[tuple[str, bool, str | None]]:
    svc.ws.reload()
    host_words = svc.ws.project.transcript_for_track("host").words
    return [(w.text, w.suppressed, w.speaker_match_track) for w in host_words]


def _plan_files(svc: DocumentSyncService) -> list[Path]:
    directory = svc.ws.project.artifacts_dir() / PLAN_DIR
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def _approve(svc: DocumentSyncService, ids: list[str]) -> dict[str, Any]:
    result = host(svc, "ApproveEdits", ids=ids)
    svc.ws.reload()
    return result


def _rows(svc: DocumentSyncService, command_type: str, after: int = 0) -> list[dict[str, Any]]:
    return [r for r in journal(svc, after) if r["type"] == command_type]


def _split_host(svc: DocumentSyncService) -> str:
    attribution = SpeakerAttribution(
        speaker_count=2,
        duration=10.0,
        turns=(SpeakerTurn(0.0, 4.0, (0,), 0.9), SpeakerTurn(4.0, 10.0, (1,), 0.9)),
        backend="test",
        method="cluster",
    )

    def split(project: Any) -> None:
        split_track_by_speaker(
            project,
            "host",
            attribution,
            media_identity=SplitMediaIdentity.capture(project.track_by_id("host").media),
            names=["Host", "Ben"],
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before split", "after split", split)
    return svc.ws.project.editorial.speaker_splits[-1].lanes[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_an_agent_apply_is_held_at_required_and_changes_no_word(
    svc: DocumentSyncService, kind: str, tool: str, arguments: dict[str, Any]
) -> None:
    before = _words(svc)
    reply = await _call(svc, tool, dry_run=False, **arguments)
    assert reply["status"] == "pending_host_approval"
    assert len(reply["proposal_ids"]) == 1
    assert _words(svc) == before
    assert [e.id for e in held_items(svc)] == reply["proposal_ids"]
    assert len(_plan_files(svc)) == 1
    assert _plan_files(svc)[0].name.startswith(f"{kind}-")


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_an_approved_plan_applies_in_one_credited_step(
    svc: DocumentSyncService, kind: str, tool: str, arguments: dict[str, Any]
) -> None:
    reply = await _call(svc, tool, dry_run=False, **arguments)
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == []
    assert result["approved_ids"] == reply["proposal_ids"]
    words = {text: (suppressed, match) for text, suppressed, match in _words(svc)}
    assert words["friend"] == (True, "guest")
    added = svc.ws.project.history.entries[steps:]
    assert added[-1].label == f"after speaker {kind}"
    assert added[-1].author == "agent:claude-code"
    assert len(_rows(svc, "ApplySpeakerPlan", seq0)) == 1
    assert held_items(svc) == []
    assert len(_plan_files(svc)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_a_plan_applies_at_once_at_off_credited_to_the_agent(
    svc: DocumentSyncService, kind: str, tool: str, arguments: dict[str, Any]
) -> None:
    _set_review(svc, "off")
    seq0 = head_seq(svc)
    reply = await _call(svc, tool, dry_run=False, **arguments)
    assert "pending_host_approval" not in json.dumps(reply)
    assert reply["dry_run"] is False
    assert held_items(svc) == []
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is True
    (row,) = _rows(svc, "ApplySpeakerPlan", seq0)
    assert row["audit"]["actor_author"] == "agent:claude-code"
    svc.ws.reload()
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"
    assert len(_plan_files(svc)) == 1


@pytest.mark.asyncio
async def test_a_dry_run_returns_a_token_that_applies_exactly_that_plan(
    svc: DocumentSyncService,
) -> None:
    preview = await _call(svc, "speaker_gate_track_tool", track_id="host")
    assert preview["dry_run"] is True
    assert preview["words_suppressed"] == 0
    assert [t["words_suppressed"] for t in preview["tracks"]] == [0]
    assert preview["words_would_suppress"] >= 1
    token = preview["plan_token"]
    assert [p.name for p in _plan_files(svc)] == [f"gate-{token}.json"]
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is False
    held = await _call(
        svc, "speaker_gate_track_tool", track_id="host", dry_run=False, plan_token=token
    )
    svc.ws.reload()
    payload = held_items(svc)[0].command_proposal.payload
    assert held["status"] == "pending_host_approval"
    assert payload["plan_digest"] == token


@pytest.mark.asyncio
async def test_a_plan_token_for_another_track_is_refused(svc: DocumentSyncService) -> None:
    token = (await _call(svc, "speaker_gate_track_tool", track_id="host"))["plan_token"]
    message = await _call_error(
        svc, "speaker_gate_track_tool", track_id="guest", dry_run=False, plan_token=token
    )
    assert "another track" in message
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_a_plan_that_changes_nothing_is_answered_without_holding(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "speaker_gate_track_tool", track_id="guest", dry_run=False)
    assert reply["dry_run"] is False
    assert reply["words_suppressed"] == 0
    assert held_items(svc) == []
    assert _plan_files(svc) == []
    preview = await _call(svc, "speaker_gate_track_tool", track_id="guest")
    assert preview["plan_token"] is None


def _label(svc: DocumentSyncService) -> str:
    svc.ws.reload()
    return held_items(svc)[-1].command_proposal.summary


@pytest.mark.asyncio
async def test_the_held_labels_lead_with_the_effect_and_name_the_tracks(
    svc: DocumentSyncService,
) -> None:
    await _call(svc, "speaker_gate_track_tool", track_id="host", dry_run=False)
    assert _label(svc) == (
        "Suppress words one speaker's mic picked up from another, 3 in all: Host (3)"
    )
    await _call(svc, "speaker_attribute_tool", dry_run=False)
    assert _label(svc).startswith("Re-judge bleed words by voiceprint, 1 change")
    assert "Host (1)" in _label(svc)
    lane = _split_host(svc)
    await _call(
        svc,
        "speaker_move_lane_span_tool",
        from_lane="host",
        to_lane=lane,
        source_start=1.0,
        source_end=1.4,
    )
    assert _label(svc) == (
        f"Move 1.0s to 1.4s of the recording, audio and words, from lane host to lane {lane}"
    )


def test_a_label_over_160_characters_is_cut() -> None:
    counts = {"words": 9, "tracks": [{"track": "T" * 200, "words": 9}]}
    assert len(describe_apply_speaker_plan({"kind": "gate", "counts": counts}).text) == 160
    assert len(describe_move_lane_span({"from_lane": "a" * 300, "to_lane": "b"}).text) == 160


def _hold_gate(svc: DocumentSyncService, command_id: str = "held-gate") -> str:
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.plan("gate", track_id="host")
    digest = plans.keep(plan)
    return hold(
        svc,
        "ApplySpeakerPlan",
        command_id,
        plan_digest=digest,
        counts=plan.counts.model_dump(),
        kind="gate",
    )


def test_a_tampered_plan_is_refused_as_a_mismatch_and_stays_pending(
    svc: DocumentSyncService,
) -> None:
    item = _hold_gate(svc)
    path = _plan_files(svc)[0]
    data = json.loads(path.read_text())
    data["changes"][0]["update"]["suppressed"] = False
    path.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
    result = _approve(svc, [item])
    assert [h["code"] for h in result["held"]] == ["speaker_plan_mismatch"]
    assert [e.id for e in held_items(svc)] == [item]
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is False


def test_counts_that_are_not_the_plans_are_refused_as_a_mismatch(svc: DocumentSyncService) -> None:
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.plan("gate", track_id="host")
    digest = plans.keep(plan)
    forged = {"words": 1, "tracks": [{"track": "Somebody else", "words": 1}]}
    item = hold(svc, "ApplySpeakerPlan", plan_digest=digest, counts=forged, kind="gate")
    result = _approve(svc, [item])
    assert [h["code"] for h in result["held"]] == ["speaker_plan_mismatch"]


def test_a_deleted_plan_leaves_the_item_pending_as_missing(svc: DocumentSyncService) -> None:
    item = _hold_gate(svc)
    _plan_files(svc)[0].unlink()
    assert [h["code"] for h in _approve(svc, [item])["held"]] == ["speaker_plan_missing"]


def test_a_changed_recording_makes_the_plan_stale(svc: DocumentSyncService) -> None:
    item = _hold_gate(svc)
    stem = Path(svc.ws.project.workspace_path()) / "raw" / "host.wav"
    stat = stem.stat()
    os.utime(stem, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    result = _approve(svc, [item])
    assert [h["code"] for h in result["held"]] == ["speaker_plan_stale"]
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is False
    assert [e.id for e in held_items(svc)] == [item]


@pytest.mark.parametrize(
    ("command", "change"),
    [
        ("CorrectTranscriptWord", {"text": "howdy"}),
        ("SetTranscriptWordSuppressed", {"suppressed": True}),
    ],
)
def test_an_edit_to_the_words_makes_the_plan_stale(
    svc: DocumentSyncService, command: str, change: dict[str, Any]
) -> None:
    item = _hold_gate(svc)
    host(svc, command, track_id="host", word_index=4, **change)
    result = _approve(svc, [item])
    assert [h["code"] for h in result["held"]] == ["speaker_plan_stale"]


@pytest.mark.asyncio
async def test_a_plan_the_words_moved_past_is_refused_before_holding(
    svc: DocumentSyncService,
) -> None:
    token = (await _call(svc, "speaker_gate_track_tool", track_id="host"))["plan_token"]
    host(svc, "CorrectTranscriptWord", track_id="host", word_index=0, text="howdy")
    message = await _call_error(
        svc, "speaker_gate_track_tool", track_id="host", dry_run=False, plan_token=token
    )
    assert "changed after this plan was computed" in message
    assert held_items(svc) == []


def _profiles(holder: dict[str, SpeakerProfile], embedding: list[float]) -> None:
    for tid in ("host", "guest"):
        holder[tid] = SpeakerProfile(
            speaker_id=tid,
            track_id=tid,
            embedding=embedding if tid == "host" else [0.0, 1.0],
            enrollment_sec=30.0,
            stem_hash="contract",
            home_track_id=tid,
        )


def test_identical_labels_replay_after_a_re_enroll_and_a_new_voiceprint_makes_it_stale(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder: dict[str, SpeakerProfile] = {}
    _profiles(holder, [1.0, 0.0])
    monkeypatch.setattr("podcast_mcp.engines.speaker_id.load_all_profiles", lambda _p: holder)
    item = _hold_gate(svc)
    _profiles(holder, [1.0, 0.0])
    assert _approve(svc, [item])["approved_ids"] == [item]
    held = _hold_gate(svc, "held-gate-2")
    _profiles(holder, [0.9, 0.1])
    assert [h["code"] for h in _approve(svc, [held])["held"]] == ["speaker_plan_stale"]


def test_orphan_plans_are_dropped_only_when_old_and_unnamed(svc: DocumentSyncService) -> None:
    _hold_gate(svc)
    (named,) = _plan_files(svc)
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    old = named.with_name(f"gate-{'a' * 64}.json")
    fresh = named.with_name(f"gate-{'b' * 64}.json")
    for path in (old, fresh):
        path.write_text("{}")
    long_ago = old.stat().st_mtime - PLAN_GRACE_SEC - 10
    for path in (old, named):
        os.utime(path, (long_ago, long_ago))
    plans.keep(plans.plan("attribute"))
    assert not old.exists()
    assert fresh.exists()
    assert named.exists()


def test_a_generic_submit_of_a_plan_is_refused(svc: DocumentSyncService) -> None:
    payload = {
        "kind": "gate",
        "plan_digest": "0" * 64,
        "counts": {"words": 1, "tracks": [{"track": "Host", "words": 1}]},
    }
    with pytest.raises(CodedError) as caught:
        submit_document_command_tool(str(svc.ws.path), "ApplySpeakerPlan", payload)
    assert "speaker tools" in str(caught.value)
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_a_lane_span_move_is_held_then_computed_at_approval(
    svc: DocumentSyncService,
) -> None:
    lane = _split_host(svc)
    before = [w.text for w in svc.ws.project.transcript_for_track("host").words]
    reply = await _call(
        svc,
        "speaker_move_lane_span_tool",
        from_lane="host",
        to_lane=lane,
        source_start=0.0,
        source_end=1.45,
    )
    assert reply["status"] == "pending_host_approval"
    assert [w.text for w in svc.ws.project.transcript_for_track("host").words] == before
    seq0 = head_seq(svc)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == []
    moved = [w.text for w in svc.ws.project.transcript_for_track(lane).words]
    assert set(GATE_WORDS) <= set(moved)
    assert len(_rows(svc, "MoveLaneSpan", seq0)) == 1


@pytest.mark.asyncio
async def test_a_lane_merge_is_held_then_computed_at_approval(svc: DocumentSyncService) -> None:
    lane = _split_host(svc)
    refused = await _call_error(svc, "speaker_merge_lane_tool", from_lane="guest", to_lane="host")
    assert "same speaker split" in refused and held_items(svc) == []
    reply = await _call(svc, "speaker_merge_lane_tool", from_lane=lane, to_lane="host")
    assert reply["status"] == "pending_host_approval"
    assert _label(svc).startswith(f"Merge speaker track {lane} into host: ")
    svc.ws.reload()
    assert svc.ws.project.track_by_id(lane) is not None
    seq0 = head_seq(svc)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == [] and result["approved_ids"] == reply["proposal_ids"]
    assert held_items(svc) == []
    assert svc.ws.project.track_by_id(lane) is None
    assert svc.ws.project.editorial.speaker_splits == []
    assert len(_rows(svc, "MergeSpeakerLane", seq0)) == 1


@pytest.mark.asyncio
async def test_a_lane_span_move_applies_at_once_at_off(svc: DocumentSyncService) -> None:
    lane = _split_host(svc)
    _set_review(svc, "off")
    reply = await _call(
        svc,
        "speaker_move_lane_span_tool",
        from_lane="host",
        to_lane=lane,
        source_start=0.0,
        source_end=1.45,
    )
    assert reply["words_moved"] == 3
    assert reply["history_head_id"]
    svc.ws.reload()
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"to_lane": "host"}, "source and target lane must differ"),
        ({"to_lane": "guest"}, "both lanes must belong to the same speaker split"),
        ({"source_end": 0.0}, "source span must be non-empty"),
    ],
)
async def test_a_lane_move_that_cannot_run_is_refused_before_holding(
    svc: DocumentSyncService, arguments: dict[str, Any], code: str
) -> None:
    lane = _split_host(svc)
    base = {"from_lane": "host", "to_lane": lane, "source_start": 0.0, "source_end": 1.0}
    message = await _call_error(svc, "speaker_move_lane_span_tool", **{**base, **arguments})
    assert message == code
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_studio_reads_answer_while_a_plan_is_being_computed(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()
    real = speaker_plans.label_track_home_speaker

    def slow(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(speaker_plans, "label_track_home_speaker", slow)
    outcome: list[Any] = []
    worker = threading.Thread(
        target=lambda: outcome.append(
            speaker_plans.SpeakerPlanService(svc.ws).plan("gate", track_id="host")
        )
    )
    worker.start()
    try:
        assert started.wait(10)
        snapshot: list[Any] = []
        reader = threading.Thread(
            target=lambda: snapshot.append(
                DocumentSyncService.open(svc.ws.path).document_snapshot()
            )
        )
        reader.start()
        reader.join(10)
        assert not reader.is_alive()
        assert snapshot
    finally:
        release.set()
        worker.join()
    assert outcome and outcome[0].changes


def _engine_then(monkeypatch: pytest.MonkeyPatch, after: Any) -> list[int]:
    real = speaker_plans.label_track_home_speaker
    runs: list[int] = []

    def engine(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        runs.append(1)
        after(len(runs))
        return out

    monkeypatch.setattr(speaker_plans, "label_track_home_speaker", engine)
    return runs


def test_a_voiceprint_that_changes_during_the_run_is_computed_again(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder: dict[str, SpeakerProfile] = {}
    _profiles(holder, [1.0, 0.0])
    monkeypatch.setattr("podcast_mcp.engines.speaker_id.load_all_profiles", lambda _p: holder)
    seen: list[list[float]] = []

    def after(n: int) -> None:
        seen.append(list(holder["host"].embedding))
        if n == 1:
            _profiles(holder, [0.9, 0.1])

    _engine_then(monkeypatch, after)
    item = _hold_gate(svc)
    assert seen[-1] == [0.9, 0.1]
    assert _approve(svc, [item])["approved_ids"] == [item]


@pytest.mark.asyncio
async def test_a_voiceprint_that_keeps_changing_during_the_run_is_refused(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    holder: dict[str, SpeakerProfile] = {}
    _profiles(holder, [1.0, 0.0])
    monkeypatch.setattr("podcast_mcp.engines.speaker_id.load_all_profiles", lambda _p: holder)
    _engine_then(monkeypatch, lambda n: _profiles(holder, [1.0 - n / 10, n / 10]))
    message = await _call_error(svc, "speaker_gate_track_tool", track_id="host", dry_run=False)
    assert "kept changing" in message
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_words_the_host_edits_during_the_run_are_refused_before_holding(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def host_edit(_n: int) -> None:
        other = DocumentSyncService.open(svc.ws.path)
        host(other, "CorrectTranscriptWord", track_id="host", word_index=0, text="howdy")

    _engine_then(monkeypatch, host_edit)
    message = await _call_error(svc, "speaker_gate_track_tool", track_id="host", dry_run=False)
    assert "changed after this plan was computed" in message
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_an_attribute_dry_run_reports_no_change_made(svc: DocumentSyncService) -> None:
    preview = await _call(svc, "speaker_attribute_tool")
    assert preview["attributions_changed"] == 0
    assert preview["attributions_would_change"] >= 1


def test_a_plan_stored_under_the_other_kind_is_refused_as_a_mismatch(
    svc: DocumentSyncService,
) -> None:
    _hold_gate(svc)
    (gate,) = _plan_files(svc)
    digest = gate.stem.partition("-")[2]
    gate.rename(gate.with_name(f"attribute-{digest}.json"))
    counts = {"words": 3, "tracks": [{"track": "Host", "words": 3}]}
    item = hold(svc, "ApplySpeakerPlan", plan_digest=digest, counts=counts, kind="attribute")
    assert [h["code"] for h in _approve(svc, [item])["held"]] == ["speaker_plan_mismatch"]


@pytest.mark.asyncio
async def test_a_token_a_dry_run_did_not_return_is_refused(svc: DocumentSyncService) -> None:
    message = await _call_error(
        svc, "speaker_gate_track_tool", track_id="host", dry_run=False, plan_token="../x"
    )
    assert "not one a dry run returned" in message
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_a_dry_run_with_a_stale_token_is_refused(svc: DocumentSyncService) -> None:
    token = (await _call(svc, "speaker_gate_track_tool", track_id="host"))["plan_token"]
    host(svc, "CorrectTranscriptWord", track_id="host", word_index=0, text="howdy")
    message = await _call_error(svc, "speaker_gate_track_tool", track_id="host", plan_token=token)
    assert "changed after this plan was computed" in message


@pytest.mark.parametrize(
    ("change", "code"),
    [({"to_lane": "host"}, "lane must differ"), ({"source_end": 0.5}, "must be non-empty")],
)
def test_a_generic_lane_move_that_cannot_run_is_refused(
    svc: DocumentSyncService, change: dict[str, Any], code: str
) -> None:
    payload = {"from_lane": "host", "to_lane": "lane_b", "source_start": 1.0, "source_end": 2.0}
    with pytest.raises(CodedError) as caught:
        submit_document_command_tool(str(svc.ws.path), "MoveLaneSpan", {**payload, **change})
    assert code in str(caught.value)
    assert held_items(svc) == []


def test_cleanup_skips_a_plan_deleted_meanwhile(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hold_gate(svc)
    (named,) = _plan_files(svc)
    real_glob = Path.glob

    def listed_then_deleted(self: Path, pattern: str) -> Any:
        found = list(real_glob(self, pattern))
        named.unlink()
        return iter(found)

    monkeypatch.setattr(Path, "glob", listed_then_deleted)
    drop_orphan_plans(svc.ws.project, set())


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_an_undone_plan_approval_can_be_approved_again(
    svc: DocumentSyncService, kind: str, tool: str, arguments: dict[str, Any]
) -> None:
    ids = (await _call(svc, tool, dry_run=False, **arguments))["proposal_ids"]
    (path,) = _plan_files(svc)
    long_ago = path.stat().st_mtime - PLAN_GRACE_SEC - 10
    os.utime(path, (long_ago, long_ago))
    assert _approve(svc, ids)["approved_ids"] == ids
    drop_orphan_plans(svc.ws.project, set())
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is False
    result = _approve(svc, ids)
    assert (result["approved_ids"], result["held"]) == (ids, [])
    assert dict((t, s) for t, s, _ in _words(svc))["friend"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_a_read_only_project_previews_without_a_token_and_refuses_the_apply(
    svc: DocumentSyncService,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    def read_only(*_a: Any, **_k: Any) -> None:
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr("podcast_mcp.edits.speaker_plans.write_bytes_atomic", read_only)
    assert (await _call(svc, tool, **arguments))["plan_token"] is None
    message = await _call_error(svc, tool, dry_run=False, **arguments)
    assert "could not write to the project folder" in message
    assert held_items(svc) == []


@pytest.mark.parametrize(("kind", "_tool", "arguments"), PLAN_TOOLS)
def test_keep_writes_plan_and_protects_digest_before_dropping_orphans(
    svc: DocumentSyncService,
    monkeypatch: pytest.MonkeyPatch,
    kind: speaker_plans.PlanKind,
    _tool: str,
    arguments: dict[str, Any],
) -> None:
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.plan(kind, track_id=arguments.get("track_id"))
    digest = plans.keep(plan)
    (path,) = _plan_files(svc)
    old_mtime = path.stat().st_mtime - PLAN_GRACE_SEC - 60
    os.utime(path, (old_mtime, old_mtime))

    seen: list[tuple[bool, float, set[str]]] = []
    real_drop = speaker_plans.drop_orphan_plans

    def spy_drop(project: Any, named: Any) -> None:
        named_set = set(named)
        seen.append((path.exists(), path.stat().st_mtime, named_set))
        real_drop(project, named_set)

    monkeypatch.setattr(speaker_plans, "drop_orphan_plans", spy_drop)
    assert plans.keep(plan) == digest
    assert len(seen) == 1
    existed, mtime, named_set = seen[0]
    assert existed is True
    assert mtime > old_mtime
    assert digest in named_set
    assert path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "tool", "arguments"), PLAN_TOOLS)
async def test_stored_refreshes_grace_and_survives_interleaved_cleanup(
    svc: DocumentSyncService,
    monkeypatch: pytest.MonkeyPatch,
    kind: speaker_plans.PlanKind,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    token = (await _call(svc, tool, **arguments))["plan_token"]
    (path,) = _plan_files(svc)
    old_mtime = path.stat().st_mtime - PLAN_GRACE_SEC - 60
    os.utime(path, (old_mtime, old_mtime))

    plans = speaker_plans.SpeakerPlanService(svc.ws)
    with pytest.raises(CodedError):
        plans.stored(kind, "wrong-track", token)
    assert path.stat().st_mtime == pytest.approx(old_mtime, abs=1.0)

    plans.stored(kind, arguments.get("track_id"), token)
    refreshed_mtime = path.stat().st_mtime
    assert refreshed_mtime > old_mtime
    assert refreshed_mtime >= time.time() - PLAN_GRACE_SEC
    drop_orphan_plans(svc.ws.project, set())
    assert path.exists()

    os.utime(path, (old_mtime, old_mtime))
    other_kind: speaker_plans.PlanKind = "attribute" if kind == "gate" else "gate"
    real_refuse = speaker_plans.SpeakerPlanService.refuse_if_stale
    interleaved: list[bool] = []

    def cleanup_between_stored_and_keep(self: speaker_plans.SpeakerPlanService, plan: Any) -> None:
        drop_orphan_plans(self.ws.project, set())
        other = speaker_plans.SpeakerPlanService(self.ws)
        other.keep(other.plan(other_kind))
        interleaved.append(path.exists())
        real_refuse(self, plan)

    monkeypatch.setattr(
        speaker_plans.SpeakerPlanService, "refuse_if_stale", cleanup_between_stored_and_keep
    )
    held = await _call(svc, tool, dry_run=False, plan_token=token, **arguments)
    assert held["status"] == "pending_host_approval"
    assert interleaved == [True]
    assert path.exists()
    result = _approve(svc, held["proposal_ids"])
    assert (result["approved_ids"], result["held"]) == (held["proposal_ids"], [])
