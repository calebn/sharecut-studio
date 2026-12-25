"""Social clip and clip-bleed ownership enforcement at ``agent_review: off`` (#6334)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON, HTTP_AGENT, NAMED_AGENT
from fixtures.command_samples import build_fixture_project
from hold_support import agent_command, held_items, host
from podcast_mcp.models import (
    AppliedEditRecord,
    DebleedSpan,
    RestoreDebleed,
    SocialClipCandidate,
    TrackDebleed,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import HostAgent, agent_slug_of, author_of, parse_agent_slug
from podcast_mcp.models.agent_policy import AgentReview, Verdict
from podcast_mcp.models.edit_inverses import DebleedBefore
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document.bleed_inspection import inspect_clip_bleed
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.actor_policy import verdict
from podcast_mcp.util.coded_error import CodedPermissionError
from podcast_mcp.util.hashing import sha256_file

OWN_SOCIAL_COMMANDS = (
    "UpdateSocialClip",
    "UpdateSocialClipDetails",
    "RejectSocialClips",
    "DeleteSocialClip",
)
AGENT = author_of(NAMED_AGENT)
OTHER_AGENT = HostAgent(parse_agent_slug("other-agent"), "other-client")


def _open_workspace(tmp_path: Path, review: AgentReview = "off") -> DocumentSyncService:
    root = tmp_path / "ws"
    with write_grant(WriteGrantKind.DISPATCHER):
        project_path = build_fixture_project(root)
        project = load_project(project_path)
        project.meta.agent_review = review
        save_project(project)
    return DocumentSyncService.open(project_path)


def _submit(
    svc: DocumentSyncService,
    actor: Any,
    command_type: str,
    **payload: Any,
) -> dict[str, Any]:
    reply = svc.submit(agent_command(svc, command_type, **payload), actor=actor)
    return dict(reply["command"]["payload"]["result"])


def _expect_refused(
    svc: DocumentSyncService, actor: Any, command_type: str, **payload: Any
) -> None:
    with pytest.raises(CodedPermissionError) as err:
        _submit(svc, actor, command_type, **payload)
    assert err.value.code == "actor_not_permitted"


def _add_clip(
    svc: DocumentSyncService,
    actor: Any,
    *,
    start: float = 2.0,
    end: float = 6.0,
    title: str = "Hook",
) -> str:
    res = _submit(svc, actor, "AddSocialClip", track_id="a", start=start, end=end, title=title)
    return str(res["id"])


def test_social_clip_and_bleed_verdicts_switch_to_allow_own_at_off() -> None:
    for command_type in (*OWN_SOCIAL_COMMANDS, "RestoreClipBleed"):
        assert verdict("host_agent", command_type, agent_review="required") is Verdict.HOLD
        assert verdict("host_agent", command_type, agent_review="off") is Verdict.ALLOW_OWN
    assert verdict("host_agent", "ApproveSocialClips", agent_review="off") is Verdict.REFUSE


def test_add_and_propose_stamp_creator_author_and_omit_when_unset(tmp_path: Path) -> None:
    svc = _open_workspace(tmp_path, "off")
    host_clip_id = _add_clip(svc, HOST_PERSON, start=1.0, end=3.0, title="Host clip")
    agent_clip_id = _add_clip(svc, NAMED_AGENT, start=4.0, end=6.0, title="Agent clip")

    before_propose = load_project(svc.ws.path)
    before_ids = {c.id: c for c in before_propose.social_clip_candidates}
    assert before_ids["social-1"].author is None
    assert before_ids[host_clip_id].author == "host"
    assert before_ids[agent_clip_id].author == AGENT
    raw_before = json.loads(svc.ws.path.read_text(encoding="utf-8"))
    raw_before_by_id = {c["id"]: c for c in raw_before["social"]["clip_candidates"]}
    assert "author" not in raw_before_by_id["social-1"]
    assert raw_before_by_id[host_clip_id]["author"] == "host"
    assert raw_before_by_id[agent_clip_id]["author"] == AGENT

    _submit(svc, NAMED_AGENT, "ProposeSocialClips")
    loaded = load_project(svc.ws.path)
    by_id = {c.id: c for c in loaded.social_clip_candidates}
    assert by_id[host_clip_id].author == "host"
    assert by_id[agent_clip_id].author == AGENT
    proposed = [c for cid, c in by_id.items() if cid not in before_ids]
    assert all(c.author == AGENT for c in proposed)

    # Adding while required then host-approving ProposeSocialClips still credits the proposer.
    with write_grant(WriteGrantKind.DISPATCHER):
        p = load_project(svc.ws.path)
        p.meta.agent_review = "required"
        # Ensure an unapproved auto candidate exists so ProposeSocialClips triggers HoldIf.
        p.social.clip_candidates.append(
            SocialClipCandidate(id="unapproved-auto", track_id="a", start=12.0, end=14.0)
        )
        save_project(p)
    svc_req = DocumentSyncService.open(svc.ws.path)
    _submit(svc_req, NAMED_AGENT, "ProposeSocialClips")
    proposal_ids = [item.id for item in held_items(svc_req) if item.command_proposal is not None]
    assert len(proposal_ids) == 1
    host(svc_req, "ApproveEdits", ids=proposal_ids)
    after = load_project(svc_req.ws.path)
    new_clips = [
        c for c in after.social_clip_candidates if c.id not in by_id and c.id != "unapproved-auto"
    ]
    assert all(c.author == AGENT for c in new_clips)


def test_agent_cannot_approve_or_unapprove_any_clip_via_update_details(tmp_path: Path) -> None:
    svc = _open_workspace(tmp_path, "off")
    host_clip = _add_clip(svc, HOST_PERSON, start=1.0, end=3.0, title="Host clip")
    agent_clip = _add_clip(svc, NAMED_AGENT, start=4.0, end=6.0, title="Agent clip")

    # Self-approval (or mixed title + approval) on the agent's own clip is refused atomically.
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=agent_clip, approved=True)
    _expect_refused(
        svc,
        NAMED_AGENT,
        "UpdateSocialClipDetails",
        id=agent_clip,
        title="Smuggled title",
        approved=True,
    )
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=agent_clip, approved=False)

    # Host approves the host clip; agent cannot unapprove or approve host clips either.
    host(svc, "ApproveSocialClips", ids=[host_clip])
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=host_clip, approved=False)
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=host_clip, approved=True)

    by_id = {c.id: c for c in load_project(svc.ws.path).social_clip_candidates}
    assert by_id[agent_clip].approved is False
    assert by_id[agent_clip].title_suggestion == "Agent clip"
    assert by_id[host_clip].approved is True


def test_agent_can_edit_and_remove_only_its_own_unapproved_clips_at_off(tmp_path: Path) -> None:
    svc = _open_workspace(tmp_path, "off")
    host_clip = _add_clip(svc, HOST_PERSON, start=1.0, end=3.0, title="Host")
    other_clip = _add_clip(svc, OTHER_AGENT, start=3.5, end=5.5, title="Other")
    own_clip = _add_clip(svc, NAMED_AGENT, start=6.0, end=8.0, title="Own")
    own_keep = _add_clip(svc, NAMED_AGENT, start=8.5, end=10.0, title="OwnKeep")

    # Host, other-agent, and pre-2.27 (author=None) clips are off limits across all 4 commands.
    for foreign in (host_clip, other_clip, "social-1"):
        _expect_refused(svc, NAMED_AGENT, "UpdateSocialClip", id=foreign, start=1.2, end=2.8)
        _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=foreign, title="Taken")
        _expect_refused(svc, NAMED_AGENT, "RejectSocialClips", ids=[foreign])
        _expect_refused(svc, NAMED_AGENT, "DeleteSocialClip", id=foreign)

    # A mixed batch naming both own and foreign fails closed with zero deletions.
    _expect_refused(svc, NAMED_AGENT, "RejectSocialClips", ids=[own_clip, host_clip])

    # Own unapproved clip works cleanly for retime, retitle, reject, and delete.
    _submit(svc, NAMED_AGENT, "UpdateSocialClip", id=own_clip, start=6.2, end=7.8)
    _submit(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=own_clip, title="Better own")
    _submit(svc, NAMED_AGENT, "RejectSocialClips", ids=[own_clip])

    # Host approves own_keep -> host decision now, so agent can no longer retime, retitle, or remove it.
    host(svc, "ApproveSocialClips", ids=[own_keep])
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClip", id=own_keep, start=8.6, end=9.9)
    _expect_refused(svc, NAMED_AGENT, "UpdateSocialClipDetails", id=own_keep, title="Hijack")
    _expect_refused(svc, NAMED_AGENT, "RejectSocialClips", ids=[own_keep])
    _expect_refused(svc, NAMED_AGENT, "DeleteSocialClip", id=own_keep)

    # Host's own Undo on another test clip vs delete flow on second unapproved agent clip:
    own_del = _add_clip(svc, NAMED_AGENT, start=10.5, end=12.0, title="OwnDel")
    _submit(svc, NAMED_AGENT, "DeleteSocialClip", id=own_del)
    remaining_ids = {c.id for c in load_project(svc.ws.path).social_clip_candidates}
    assert {host_clip, other_clip, "social-1", own_keep} <= remaining_ids
    assert own_clip not in remaining_ids
    assert own_del not in remaining_ids


@pytest.mark.parametrize("unnamed", [HOST_AGENT, HTTP_AGENT])
def test_unnamed_agents_own_no_social_clips_at_off(tmp_path: Path, unnamed: HostAgent) -> None:
    svc = _open_workspace(tmp_path, "off")
    clip_id = _add_clip(svc, unnamed, start=12.0, end=14.0, title="Unnamed")
    clip = next(c for c in load_project(svc.ws.path).social_clip_candidates if c.id == clip_id)
    assert agent_slug_of(clip.author) == unnamed.slug
    _expect_refused(svc, unnamed, "UpdateSocialClipDetails", id=clip_id, title="Nope")
    _expect_refused(svc, unnamed, "DeleteSocialClip", id=clip_id)


def _setup_track_debleed(
    svc: DocumentSyncService,
    *,
    applied_by: str | None,
    with_edit_log: bool = True,
) -> dict[str, Any]:
    project = load_project(svc.ws.path)
    raw_b = project.workspace_path() / "raw" / "b.wav"
    debleed_b = project.artifacts_dir() / "debleed" / "b.wav"
    debleed_b.parent.mkdir(parents=True, exist_ok=True)
    debleed_b.write_bytes(raw_b.read_bytes())
    track_b = project.track_by_id("b")
    assert track_b is not None
    debleed = TrackDebleed(
        path="artifacts/debleed/b.wav",
        source_sha256=sha256_file(raw_b),
        config_hash="0" * 16,
        regime="same_room",
        spans=[DebleedSpan(start_s=1.0, end_s=2.0, depth_db=12.0)],
        reduction_db=12.0,
    )
    track_b.debleed = debleed
    if with_edit_log:
        project.editorial.edit_log.append(
            AppliedEditRecord(
                id="debleed-b",
                operation="debleed_tracks",
                applied_at="2026-01-01T00:00:00Z",
                track_ids=["b"],
                applied_by=applied_by,
                inverse=RestoreDebleed(
                    tracks=[
                        DebleedBefore(
                            track_id="b",
                            prev_debleed=None,
                            applied_debleed=debleed.model_copy(deep=True),
                        )
                    ]
                ),
            )
        )
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    reopened = DocumentSyncService.open(svc.ws.path)
    inspection = inspect_clip_bleed(reopened.ws, "moved", track_id="b")
    assert inspection.regions[0].target is not None
    return inspection.regions[0].target.model_dump(mode="json")


@pytest.mark.parametrize("credit", ["host", "system", author_of(OTHER_AGENT), None])
def test_restore_clip_bleed_refuses_foreign_or_uncredited_debleed_at_off(
    tmp_path: Path, credit: str | None
) -> None:
    svc = _open_workspace(tmp_path, "off")
    target = _setup_track_debleed(svc, applied_by=credit, with_edit_log=True)
    reopened = DocumentSyncService.open(svc.ws.path)
    _expect_refused(reopened, NAMED_AGENT, "RestoreClipBleed", target=target)


def test_restore_clip_bleed_refuses_missing_edit_log_and_allows_agent_own_at_off(
    tmp_path: Path,
) -> None:
    svc = _open_workspace(tmp_path, "off")
    missing_log_target = _setup_track_debleed(svc, applied_by=AGENT, with_edit_log=False)
    reopened = DocumentSyncService.open(svc.ws.path)
    _expect_refused(reopened, NAMED_AGENT, "RestoreClipBleed", target=missing_log_target)

    # Now add the matching RestoreDebleed record applied by NAMED_AGENT.
    own_target = _setup_track_debleed(reopened, applied_by=AGENT, with_edit_log=True)
    reopened2 = DocumentSyncService.open(svc.ws.path)
    _submit(reopened2, NAMED_AGENT, "RestoreClipBleed", target=own_target)
    clip = next(c for c in load_project(svc.ws.path).clips if c.id == "moved")
    assert clip.bleed_restore is not None and len(clip.bleed_restore.regions) == 1


def test_pre_2_27_project_with_uncredited_clip_upgrades_cleanly_without_author(
    tmp_path: Path,
) -> None:
    svc = _open_workspace(tmp_path, "off")
    raw = json.loads(svc.ws.path.read_text(encoding="utf-8"))
    raw["version"] = "2.26"
    assert "author" not in raw["social"]["clip_candidates"][0]
    svc.ws.path.write_text(json.dumps(raw), encoding="utf-8")

    upgraded = load_project(svc.ws.path)
    assert upgraded.version == "2.35"
    assert upgraded.social_clip_candidates[0].author is None
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(upgraded)
    resaved = json.loads(svc.ws.path.read_text(encoding="utf-8"))
    assert resaved["version"] == "2.35"
    assert "author" not in resaved["social"]["clip_candidates"][0]

    reopened = DocumentSyncService.open(svc.ws.path)
    _expect_refused(reopened, NAMED_AGENT, "UpdateSocialClipDetails", id="social-1", title="Old")
