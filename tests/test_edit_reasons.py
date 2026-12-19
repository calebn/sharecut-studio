from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from actors import HOST_PERSON, NAMED_AGENT
from podcast_mcp.config.defaults import repo_root
from podcast_mcp.edits.cut_policy import ReviewKind, review_kind
from podcast_mcp.edits.edit_reasons import (
    AGENT_SUGGEST_REASON,
    GUEST_HOST_EDIT_REASON,
    GUEST_SUGGEST_REASON,
    LABELLED_REASON_CODES,
    LABELLED_REASON_PREFIXES,
    guest_edit_reason,
)
from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project
from podcast_mcp.models.actor import Actor, acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_host_command_result

_UTILS = repo_root() / "gui" / "web" / "src" / "utils"


def test_every_backend_reason_code_has_a_gui_label() -> None:
    ts = (_UTILS / "pendingEditLabels.ts").read_text(encoding="utf-8")
    for code in LABELLED_REASON_CODES:
        assert f'"{code}":' in ts, code
    for prefix in LABELLED_REASON_PREFIXES:
        assert f'startsWith("{prefix}")' in ts, prefix


def _web(rel: str) -> str:
    return (repo_root() / "gui" / "web" / "src" / rel).read_text(encoding="utf-8")


def test_every_backend_tighten_prefix_maps_to_a_non_other_review_kind() -> None:
    for prefix in ("filler:", "pause:", "repetition:", "restart:"):
        assert review_kind(f"{prefix}x") != "other", prefix
    # Acoustic hits are `filler:` reasons, grouped as the Sound chip.
    assert review_kind("filler:acoustic") == "sound"


def test_gui_pending_kind_union_matches_the_backend_review_kinds() -> None:
    ts = _web("types/project.ts")
    union = ts[ts.index("export type PendingKind =") :].split(";", 1)[0]
    assert sorted(re.findall(r'"([\w-]+)"', union)) == sorted(get_args(ReviewKind))


def test_gui_queue_groups_are_the_non_other_review_kinds() -> None:
    ts = _web("review/reviewQueueModel.ts")
    block = ts[ts.index("const QUEUE_KIND") :].split("};", 1)[0]
    kinds = re.findall(r'^\s+"?([\w-]+)"?: kind\("[^"]+", "suggestions"', block, re.M)
    assert sorted(k for k in kinds if k not in ("suggestion", "pickup")) == sorted(
        k for k in get_args(ReviewKind) if k != "other"
    )


@pytest.fixture
def project_with_clip(minimal_project: Path) -> Path:
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    ws.project.clips = [
        Clip(id="c1", track_id="host", source_start=0, source_end=10, timeline_start=0)
    ]
    save_project(ws.project, minimal_project)
    return minimal_project


def _suggest_reason(project: Path, actor: Actor, **extra: object) -> str | None:
    payload = {"track_id": "host", "start": 1.0, "end": 2.0, **extra}
    before = {e.id for e in load_project(project).edit_decisions}
    with acting_as(actor):
        submit_host_command_result(str(project), "SuggestPendingEdit", payload)
    (added,) = [e for e in load_project(project).edit_decisions if e.id not in before]
    return added.reason


def test_an_agent_suggestion_without_a_reason_is_stored_as_agent_suggest(
    project_with_clip: Path,
) -> None:
    assert (
        _suggest_reason(project_with_clip, NAMED_AGENT) == AGENT_SUGGEST_REASON == "agent:suggest"
    )


def test_an_agent_suggestion_keeps_a_reason_it_was_given(project_with_clip: Path) -> None:
    assert _suggest_reason(project_with_clip, NAMED_AGENT, reason="breath") == "breath"


@pytest.mark.parametrize("reason", ["", GUEST_SUGGEST_REASON])
def test_an_agent_suggestion_never_stores_the_guest_code(
    project_with_clip: Path, reason: str
) -> None:
    assert _suggest_reason(project_with_clip, NAMED_AGENT, reason=reason) == AGENT_SUGGEST_REASON


def test_a_host_suggestion_without_a_reason_stays_guest_suggest(project_with_clip: Path) -> None:
    assert _suggest_reason(project_with_clip, HOST_PERSON) == GUEST_SUGGEST_REASON


def test_an_agent_suggestion_reads_to_a_guest_as_an_edit_by_the_host() -> None:
    assert guest_edit_reason(AGENT_SUGGEST_REASON) == GUEST_HOST_EDIT_REASON
