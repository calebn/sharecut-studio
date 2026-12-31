from __future__ import annotations

import errno
import os
import time
import wave
from pathlib import Path
from typing import Any

import pytest

from combined_contract_helpers import State, open_workspace
from hold_support import head_seq, held_items, hold, host
from podcast_mcp.edits.speaker_plans import PLAN_GRACE_SEC, drop_orphan_plans, read_split_plan
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.handlers import speaker_plans as handlers
from podcast_mcp.services.media import speaker as speaker_service
from podcast_mcp.services.media import speaker_plans
from podcast_mcp.util.coded_error import CodedError
from test_combined_commit_contract import _split_seams
from test_held_speaker_plans import (
    _approve,
    _call,
    _call_error,
    _plan_files,
    _rows,
    _set_review,
)

pytestmark = pytest.mark.agent_review_required

TOOL = "speaker_split_tool"
APPLY = {"track_id": "host", "speaker_count": 2, "names": ["Ana", "Ben"], "dry_run": False}
PREVIEW = {**APPLY, "dry_run": True}


@pytest.fixture
def svc(
    tmp_path: Path, ten_second_silence_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> DocumentSyncService:
    _split_seams(monkeypatch)
    ws = open_workspace(tmp_path / "ep", ten_second_silence_wav, State.FRESH)
    return DocumentSyncService.open(ws.path)


def _lanes(svc: DocumentSyncService) -> list[str]:
    svc.ws.reload()
    splits = svc.ws.project.editorial.speaker_splits
    return splits[-1].lanes if splits else []


def _no_second_hearing(monkeypatch: pytest.MonkeyPatch) -> None:
    def heard_again(*_a: Any, **_k: Any) -> None:
        raise AssertionError("attribution ran again")

    monkeypatch.setattr("podcast_mcp.services.media.speaker.attribute_speakers", heard_again)


@pytest.mark.asyncio
async def test_an_agent_split_is_held_at_required_and_adds_no_lane(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, TOOL, **APPLY)
    assert reply["status"] == "pending_host_approval"
    assert _lanes(svc) == []
    (item,) = held_items(svc)
    assert item.command_proposal.summary == (
        "Split track host into 2 speaker lanes (2 turns), overlaps on one speaker: Ana, Ben"
    )
    assert [p.name.partition("-")[0] for p in _plan_files(svc)] == ["split"]


@pytest.mark.asyncio
async def test_an_approved_split_is_one_credited_step_with_waveforms_after_it(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled: list[tuple[str, int]] = []

    def schedule(_project: Any, track: Any, **_k: Any) -> None:
        on_disk = load_project(Path(svc.ws.path))
        scheduled.append((track.id, len(on_disk.editorial.speaker_splits)))

    monkeypatch.setattr(handlers, "schedule_track_waveforms", schedule)
    reply = await _call(svc, TOOL, **APPLY)
    _no_second_hearing(monkeypatch)
    svc.ws.reload()
    steps = len(svc.ws.project.history.entries)
    seq0 = head_seq(svc)
    result = _approve(svc, reply["proposal_ids"])
    assert result["held"] == []
    lanes = _lanes(svc)
    assert len(lanes) == 2
    added = svc.ws.project.history.entries[steps:]
    assert added[-1].label == "after split speakers"
    assert added[-1].author == "agent:claude-code"
    assert len(_rows(svc, "SplitSpeakers", seq0)) == 1
    assert [lane for lane, _ in scheduled] == lanes[1:]
    assert len(_plan_files(svc)) == 1


@pytest.mark.asyncio
async def test_a_split_applies_at_once_at_off_credited_to_the_agent(
    svc: DocumentSyncService,
) -> None:
    _set_review(svc, "off")
    reply = await _call(svc, TOOL, **APPLY)
    assert [lane["name"] for lane in reply["lanes"]] == ["Ana", "Ben"]
    assert reply["history_head_id"]
    assert held_items(svc) == []
    assert _lanes(svc) == [lane["track_id"] for lane in reply["lanes"]]
    assert svc.ws.project.history.entries[-1].author == "agent:claude-code"
    assert len(_plan_files(svc)) == 1


@pytest.mark.asyncio
async def test_a_dry_run_token_splits_with_the_voices_already_heard(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview = await _call(svc, TOOL, **PREVIEW)
    assert preview["speakers"] and _lanes(svc) == []
    token = preview["plan_token"]
    _no_second_hearing(monkeypatch)
    await _call(svc, TOOL, track_id="host", dry_run=False, plan_token=token, crosstalk_mode="both")
    svc.ws.reload()
    payload = held_items(svc)[0].command_proposal.payload
    assert payload["plan_digest"] == token
    assert payload["names"] == ["Ana", "Ben"]
    assert payload["crosstalk_mode"] == "both"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"track_id": "guest"}, "another track"),
        ({"speaker_count": 3}, "other speakers"),
        ({"names": ["Ben", "Ana"]}, "other speakers"),
        ({"plan_token": "../x"}, "not one a dry run returned"),
    ],
)
async def test_a_token_is_refused_for_anything_it_did_not_hear(
    svc: DocumentSyncService, change: dict[str, Any], said: str
) -> None:
    token = (await _call(svc, TOOL, **PREVIEW))["plan_token"]
    message = await _call_error(svc, TOOL, **{**APPLY, "plan_token": token, **change})
    assert said in message
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_an_agent_count_is_not_trusted_and_nothing_is_held(
    svc: DocumentSyncService,
) -> None:
    reply = await _call(svc, "speaker_set_count_tool", expected_speaker_count=2)
    _approve(svc, reply["proposal_ids"])
    message = await _call_error(svc, TOOL, track_id="host", dry_run=False)
    assert "needs the speaker count" in message
    assert held_items(svc) == []
    assert _plan_files(svc) == []
    host(svc, "SetExpectedSpeakerCount", count=2)
    reply = await _call(svc, TOOL, track_id="host", dry_run=False)
    assert reply["status"] == "pending_host_approval"


@pytest.mark.asyncio
async def test_a_changed_recording_is_refused_at_approval_and_before_holding(
    svc: DocumentSyncService,
) -> None:
    token = (await _call(svc, TOOL, **PREVIEW))["plan_token"]
    reply = await _call(svc, TOOL, **APPLY)

    def longer(project: Any) -> None:
        project.track_by_id("host").media.duration_sec = 99.0

    svc.ws.reload()
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before media", "after media", longer)
    result = _approve(svc, reply["proposal_ids"])
    assert [h["code"] for h in result["held"]] == ["speaker_plan_stale"]
    assert _lanes(svc) == []
    message = await _call_error(svc, TOOL, **APPLY, plan_token=token)
    assert "recording changed" in message


def test_names_that_are_not_the_plans_are_refused_as_a_mismatch(svc: DocumentSyncService) -> None:
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.split_plan("host", speaker_count=2, names=["Ana", "Ben"])
    item = hold(
        svc,
        "SplitSpeakers",
        track_id="host",
        plan_digest=plans.keep(plan),
        counts=plan.counts().model_dump(),
        names=["Ana", "Somebody else"],
    )
    assert [h["code"] for h in _approve(svc, [item])["held"]] == ["speaker_plan_mismatch"]
    assert _lanes(svc) == []


@pytest.mark.asyncio
async def test_a_pending_split_plan_outlives_the_orphan_sweep(svc: DocumentSyncService) -> None:
    await _call(svc, TOOL, **APPLY)
    (path,) = _plan_files(svc)
    long_ago = path.stat().st_mtime - PLAN_GRACE_SEC - 10
    os.utime(path, (long_ago, long_ago))
    svc.ws.reload()
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plans.keep(plans.plan("attribute"))
    assert path.exists()
    assert read_split_plan(svc.ws.project, path.stem.partition("-")[2]).names == ["Ana", "Ben"]


@pytest.mark.asyncio
async def test_a_dry_run_on_a_read_only_project_previews_without_a_token(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read_only(*_a: Any, **_k: Any) -> None:
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr("podcast_mcp.edits.speaker_plans.write_bytes_atomic", read_only)
    preview = await _call(svc, TOOL, **PREVIEW)
    assert preview["plan_token"] is None
    assert len(preview["speakers"]) == 2
    message = await _call_error(svc, TOOL, **APPLY)
    assert "could not write to the project folder" in message
    assert held_items(svc) == []


def _replace_recording(svc: DocumentSyncService) -> None:
    path = Path(svc.ws.path).parent / svc.ws.project.track_by_id("host").media.path
    with wave.open(str(path), "rb") as was:
        params, size = was.getparams(), was.getnframes() * was.getnchannels() * was.getsampwidth()
    fresh = path.with_suffix(".new")
    with wave.open(str(fresh), "wb") as now:
        now.setparams(params)
        now.writeframes(bytes([1]) * size)
    fresh.replace(path)


@pytest.mark.asyncio
async def test_a_replaced_file_of_the_same_length_is_refused_everywhere(
    svc: DocumentSyncService,
) -> None:
    token = (await _call(svc, TOOL, **PREVIEW))["plan_token"]
    ids = (await _call(svc, TOOL, **APPLY))["proposal_ids"]
    svc.ws.reload()
    _replace_recording(svc)
    assert [h["code"] for h in _approve(svc, ids)["held"]] == ["speaker_plan_stale"]
    assert _lanes(svc) == []
    assert "recording changed" in await _call_error(svc, TOOL, **APPLY, plan_token=token)


@pytest.mark.asyncio
async def test_a_recording_replaced_while_it_is_heard_is_not_held(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    hear = speaker_service.attribute_speakers

    def replaced_meanwhile(*a: Any, **k: Any) -> Any:
        _replace_recording(svc)
        return hear(*a, **k)

    monkeypatch.setattr(speaker_service, "attribute_speakers", replaced_meanwhile)
    assert "recording changed" in await _call_error(svc, TOOL, **APPLY)
    assert held_items(svc) == []


@pytest.mark.asyncio
async def test_a_recording_that_leaves_the_project_is_not_held_or_approved(
    svc: DocumentSyncService, tmp_path: Path
) -> None:
    raw = Path(svc.ws.path).parent / svc.ws.project.track_by_id("host").media.path
    outside = raw.replace(tmp_path / "outside.wav")
    raw.symlink_to(outside)
    assert "not a file inside the project" in await _call_error(svc, TOOL, **APPLY)
    assert held_items(svc) == []
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.split_plan("host", speaker_count=2, names=["Ana", "Ben"])
    item = hold(
        svc,
        "SplitSpeakers",
        track_id="host",
        plan_digest=plans.keep(plan),
        counts=plan.counts().model_dump(),
        names=plan.names,
    )
    assert [h["code"] for h in _approve(svc, [item])["held"]] == ["speaker_plan_stale"]
    assert _lanes(svc) == []


@pytest.mark.asyncio
async def test_an_undone_split_approval_can_be_approved_again(svc: DocumentSyncService) -> None:
    ids = (await _call(svc, TOOL, **APPLY))["proposal_ids"]
    (path,) = _plan_files(svc)
    long_ago = path.stat().st_mtime - PLAN_GRACE_SEC - 10
    os.utime(path, (long_ago, long_ago))
    assert _approve(svc, ids)["approved_ids"] == ids
    drop_orphan_plans(svc.ws.project, set())
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _lanes(svc) == []
    result = _approve(svc, ids)
    assert (result["approved_ids"], result["held"]) == (ids, [])
    assert len(_lanes(svc)) == 2


@pytest.mark.asyncio
async def test_an_apply_at_off_keeps_the_plan_a_held_item_names(svc: DocumentSyncService) -> None:
    token = (await _call(svc, TOOL, **PREVIEW))["plan_token"]
    ids = (await _call(svc, TOOL, **APPLY, plan_token=token))["proposal_ids"]
    _set_review(svc, "off")
    await _call(svc, TOOL, **APPLY, plan_token=token, crosstalk_mode="both")
    svc.ws.reload()
    host(svc, "UndoHistory", expected_head_id=svc.ws.project.history.head_id())
    assert _approve(svc, ids)["held"] == []
    assert len(_lanes(svc)) == 2


def test_keep_writes_split_plan_and_protects_digest_before_dropping_orphans(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = speaker_plans.SpeakerPlanService(svc.ws)
    plan = plans.split_plan("host", speaker_count=2, names=["Ana", "Ben"])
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
async def test_stored_split_refreshes_grace_and_survives_interleaved_cleanup(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = (await _call(svc, TOOL, **PREVIEW))["plan_token"]
    (path,) = _plan_files(svc)
    old_mtime = path.stat().st_mtime - PLAN_GRACE_SEC - 60
    os.utime(path, (old_mtime, old_mtime))

    plans = speaker_plans.SpeakerPlanService(svc.ws)
    with pytest.raises(CodedError):
        plans.stored_split("host", token, speaker_count=3)
    assert path.stat().st_mtime == pytest.approx(old_mtime, abs=1.0)

    plans.stored_split("host", token, speaker_count=2, names=["Ana", "Ben"])
    refreshed_mtime = path.stat().st_mtime
    assert refreshed_mtime > old_mtime
    assert refreshed_mtime >= time.time() - PLAN_GRACE_SEC
    drop_orphan_plans(svc.ws.project, set())
    assert path.exists()

    os.utime(path, (old_mtime, old_mtime))
    real_refuse = speaker_plans.SpeakerPlanService.refuse_if_split_stale
    interleaved: list[bool] = []

    def cleanup_between_stored_and_keep(self: speaker_plans.SpeakerPlanService, plan: Any) -> None:
        drop_orphan_plans(self.ws.project, set())
        other = speaker_plans.SpeakerPlanService(self.ws)
        other.keep(other.plan("attribute"))
        interleaved.append(path.exists())
        real_refuse(self, plan)

    monkeypatch.setattr(
        speaker_plans.SpeakerPlanService,
        "refuse_if_split_stale",
        cleanup_between_stored_and_keep,
    )
    _no_second_hearing(monkeypatch)
    held = await _call(svc, TOOL, **APPLY, plan_token=token)
    assert held["status"] == "pending_host_approval"
    assert interleaved == [True]
    assert path.exists()
    result = _approve(svc, held["proposal_ids"])
    assert (result["approved_ids"], result["held"]) == (held["proposal_ids"], [])
    assert len(_lanes(svc)) == 2


@pytest.mark.asyncio
async def test_a_track_that_was_named_since_is_not_split_over_its_name(
    svc: DocumentSyncService,
) -> None:
    held = await _call(svc, TOOL, **APPLY)
    host(svc, "SetTrackMeta", track_id="host", label="Anna-Lee", speaker="Anna-Lee")
    result = _approve(svc, held["proposal_ids"])
    assert result["approved_ids"] == []
    assert result["held"][0]["code"] == "held_times_changed"
    svc.ws.reload()
    assert svc.ws.project.track_by_id("host").label == "Anna-Lee"
