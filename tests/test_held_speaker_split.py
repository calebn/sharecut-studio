from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from combined_contract_helpers import State, open_workspace
from hold_support import head_seq, held_items, hold, host
from podcast_mcp.edits.speaker_plans import PLAN_GRACE_SEC, read_split_plan
from podcast_mcp.models import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.handlers import speaker_plans as handlers
from podcast_mcp.services.media import speaker_plans
from test_combined_commit_contract import _split_seams
from test_held_speaker_plans import (
    _approve,
    _call,
    _call_error,
    _plan_files,
    _rows,
    _set_review,
)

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
        "Split track host into 2 speaker lanes, overlaps on one speaker: Ana, Ben"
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
    assert _plan_files(svc) == []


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
    assert _plan_files(svc) == []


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
    _set_review(svc, "off")
    await _call(svc, "speaker_set_count_tool", expected_speaker_count=2)
    _set_review(svc, "required")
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
    assert [h["code"] for h in result["held"]] == ["speaker_split_media_changed"]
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
