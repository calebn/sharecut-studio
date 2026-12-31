from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from filelock import Timeout
from typer.testing import CliRunner

from actors import NAMED_AGENT
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.edits.glossary_learn import learned_id
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import Transcript, TranscriptWord, load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import DocumentConflictError, HeldForHost
from podcast_mcp.services.document_sync.capabilities import authorize_document_command
from podcast_mcp.services.media import GlossaryLearnService
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.mcp_profiles import host_profile_tools, remote_profile_tools
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from podcast_mcp.util.tool_refusal import tool_refusal

pytestmark = pytest.mark.agent_review_required

CODE = "X-Sharecut-Error-Code"
runner = CliRunner()
TOOLS = (
    "suggest_glossary_entry_tool",
    "add_glossary_entry_tool",
    "remove_glossary_entry_tool",
    "list_glossary_entries_tool",
)
APPLY_TOOL = "apply_glossary_entries_tool"


@pytest.fixture
def project(minimal_project: Path) -> Path:
    loaded = load_project(minimal_project)
    loaded.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=t, start=i * 0.5, end=i * 0.5 + 0.4, confidence=0.8)
                for i, t in enumerate(["so", "wazoo,", "won", "again"])
            ],
        )
    ]
    save_project(loaded)
    return minimal_project


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _cli(*args: str) -> Any:
    return runner.invoke(cli_app, ["transcript", "glossary", *args])


def _cli_json(*args: str) -> dict[str, Any]:
    result = _cli(*args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_cli_and_mcp_return_the_same_json_for_every_verb(project: Path) -> None:
    path = str(project)
    suggested = _cli_json("suggest", "--project", path, "--heard", "wazoo", "--corrected", "Wazzu")
    assert suggested["suggest"] is True
    assert suggested == json.loads(mcp_server.suggest_glossary_entry_tool(path, "wazoo", "Wazzu"))

    added = _cli_json("add", "--project", path, "--heard", "wazoo", "--corrected", "Wazzu")
    assert added["added"] is True
    assert added["entry"]["id"] == learned_id("wazoo", "Wazzu")
    again = json.loads(mcp_server.add_glossary_entry_tool(path, "wazoo", "Wazzu"))
    assert again["already"] is True and again["added"] is False

    listed = _cli_json("list", "--project", path)
    assert listed == json.loads(mcp_server.list_glossary_entries_tool(path))
    assert [row["id"] for row in listed["entries"]] == [added["entry"]["id"]]

    removed = _cli_json("remove", "--project", path, "--id", added["entry"]["id"])
    assert removed["removed"] is True
    assert json.loads(mcp_server.remove_glossary_entry_tool(path, added["entry"]["id"])) == {
        "removed": False,
        "entry": None,
    }
    assert _cli_json("list", "--project", path)["entries"] == []


def test_cli_and_mcp_refuse_with_the_same_code(project: Path) -> None:
    path = str(project)
    refused = _cli("add", "--project", path, "--heard", "the", "--corrected", "Thea")
    assert refused.exit_code != 0
    assert "glossary_not_learnable" in refused.output

    GlossaryLearnService(ProjectWorkspace.open(project)).add("wazoo", "Wazzu")
    conflict = _cli("add", "--project", path, "--heard", "wazoo", "--corrected", "Wazu")
    assert conflict.exit_code != 0
    assert "glossary_conflict" in conflict.output

    with pytest.raises(CodedError) as raised:
        mcp_server.add_glossary_entry_tool(path, "wazoo", "Wazu")
    assert raised.value.code == "glossary_conflict"
    refusal = tool_refusal(raised.value)
    assert refusal is not None and refusal.code == "glossary_conflict"


def test_cli_and_mcp_bound_the_input_length(project: Path) -> None:
    path = str(project)
    long_text = "Wazzu " + "y" * 200
    refused = _cli("add", "--project", path, "--heard", "wazoo", "--corrected", long_text)
    assert refused.exit_code != 0
    assert "glossary_not_learnable" in refused.output
    offer = json.loads(mcp_server.suggest_glossary_entry_tool(path, "wazoo", long_text))
    assert (offer["suggest"], offer["reason"], offer["entry"]) == (False, "too_long", None)
    with pytest.raises(CodedError) as raised:
        mcp_server.add_glossary_entry_tool(path, long_text, "Wazzu")
    assert raised.value.code == "glossary_not_learnable"


def test_the_tools_are_host_only_in_the_transcript_profile() -> None:
    host = host_profile_tools("transcript")
    remote = remote_profile_tools("transcript")
    assert host is not None and remote is not None
    assert {
        "audibility_map_tool",
        "gate_overreach_tool",
        "list_exported_transcripts",
        "add_glossary_entry_tool",
    } <= host
    assert (
        not {
            "suggest_glossary_entry_tool",
            "list_glossary_entries_tool",
            "remove_glossary_entry_tool",
        }
        & host
    )
    for name in TOOLS:
        assert name not in remote
        assert not name.startswith("guest_")


def test_http_round_trip_returns_200_for_already_and_removed_false(project: Path, client) -> None:
    body = {"path": str(project), "heard": "wazoo", "corrected": "Wazzu"}
    suggest = client.post("/api/transcript/glossary/suggest", json=body)
    assert suggest.status_code == 200
    assert suggest.json()["suggest"] is True and suggest.json()["occurrences"] == 1

    added = client.post("/api/transcript/glossary", json=body)
    assert added.status_code == 200 and added.json()["added"] is True
    entry_id = added.json()["entry"]["id"]
    assert client.post("/api/transcript/glossary", json=body).json()["already"] is True

    listed = client.get("/api/transcript/glossary", params={"path": str(project)})
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["entries"]] == [entry_id]
    assert [row["active"] for row in listed.json()["entries"]] == [True]
    assert listed.json() == json.loads(mcp_server.list_glossary_entries_tool(str(project)))

    for expected in (True, False):
        gone = client.delete(f"/api/transcript/glossary/{entry_id}", params={"path": str(project)})
        assert gone.status_code == 200
        assert gone.json()["removed"] is expected


def test_http_maps_refusals_to_422_and_409_with_the_code_header(project: Path, client) -> None:
    path = str(project)
    refused = client.post(
        "/api/transcript/glossary", json={"path": path, "heard": "the", "corrected": "Thea"}
    )
    assert refused.status_code == 422
    assert refused.headers[CODE] == "glossary_not_learnable"
    assert refused.json()["detail"] == {
        "detail": "That is a short or very common word, and a rule for it would rewrite correct text.",
        "reason": "common_word",
    }

    client.post(
        "/api/transcript/glossary", json={"path": path, "heard": "wazoo", "corrected": "Wazzu"}
    )
    conflict = client.post(
        "/api/transcript/glossary", json={"path": path, "heard": "wazoo", "corrected": "Wazu"}
    )
    assert conflict.status_code == 409
    assert conflict.headers[CODE] == "glossary_conflict"
    assert "'wazoo' already becomes 'Wazzu'" in conflict.json()["detail"]


def test_http_maps_a_full_list_to_409_glossary_full(
    project: Path, client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("podcast_mcp.edits.glossary_learn.LEARNED_LIST_LIMIT", 0)
    monkeypatch.setattr("podcast_mcp.services.media.glossary_learn.LEARNED_LIST_LIMIT", 0)
    res = client.post(
        "/api/transcript/glossary",
        json={"path": str(project), "heard": "wazoo", "corrected": "Wazzu"},
    )
    assert res.status_code == 409
    assert res.headers[CODE] == "glossary_full"


def test_http_maps_a_lock_timeout_to_503_project_busy(
    project: Path, client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_args: object, **_kwargs: object) -> None:
        raise Timeout("/secret/episode.sharecut.lock")

    monkeypatch.setattr(GlossaryLearnService, "add", busy)
    monkeypatch.setattr(GlossaryLearnService, "remove", busy)
    add = client.post(
        "/api/transcript/glossary",
        json={"path": str(project), "heard": "wazoo", "corrected": "Wazzu"},
    )
    gone = client.delete("/api/transcript/glossary/abc", params={"path": str(project)})
    for res in (add, gone):
        assert res.status_code == 503
        assert res.headers[CODE] == "project_busy"


def test_http_rejects_unknown_fields_and_overlong_text(project: Path, client) -> None:
    base = {"path": str(project), "heard": "wazoo", "corrected": "Wazzu"}
    assert client.post("/api/transcript/glossary", json={**base, "extra": 1}).status_code == 422
    long = client.post("/api/transcript/glossary/suggest", json={**base, "heard": "x" * 201})
    assert long.status_code == 422


GUARDED = [
    ("POST", "/api/transcript/glossary/suggest"),
    ("POST", "/api/transcript/glossary"),
    ("DELETE", "/api/transcript/glossary/abc"),
    ("GET", "/api/transcript/glossary"),
]


@pytest.mark.parametrize(("method", "url"), GUARDED)
def test_a_relayed_caller_is_refused(project: Path, method: str, url: str) -> None:
    body = {"path": str(project), "heard": "wazoo", "corrected": "Wazzu"}
    json_body = body if method == "POST" else None
    relayed = TestClient(
        create_app(), client=("127.0.0.1", 50000), headers={RELAYED_REQUEST_HEADER: "1"}
    )
    res = relayed.request(method, url, params={"path": str(project)}, json=json_body)
    assert res.status_code == 403
    assert res.headers[CODE] == "authz_denied"


def test_the_capability_is_host_gated_and_names_all_four_tools() -> None:
    manifest = json.loads(Path("contracts/capabilities.manifest.json").read_text(encoding="utf-8"))
    row = next(c for c in manifest["capabilities"] if c["id"] == "daw.transcript.learnWordFix")
    assert row["effect"] == "project"
    assert row["gates"] == ["host"]
    assert row["surfaces"]["mcp"] == list(TOOLS)
    assert row["omit"]["guest"] is True


def _host_texts(path: Path) -> list[str]:
    return [w.text for w in load_project(path).transcripts[0].words]


def test_the_mcp_apply_tool_previews_by_default_and_changes_nothing(project: Path) -> None:
    path = str(project)
    GlossaryLearnService(ProjectWorkspace.open(project)).add("wazoo", "Wazzu")
    before = project.read_bytes()

    preview = json.loads(mcp_server.apply_glossary_entries_tool(path))

    assert preview["dry_run"] is True and preview["changed"] == 1
    assert preview["plan_token"] and preview["held_back"] == 0
    assert project.read_bytes() == before


def test_an_agents_apply_is_held_with_the_describer_text_while_its_preview_is_not(
    project: Path,
) -> None:
    path = str(project)
    GlossaryLearnService(ProjectWorkspace.open(project)).add("wazoo", "Wazzu")
    before = _host_texts(project)

    with acting_as(NAMED_AGENT):
        preview = json.loads(mcp_server.apply_glossary_entries_tool(path))
        with pytest.raises(HeldForHost) as held:
            mcp_server.apply_glossary_entries_tool(path, dry_run=False)

    assert preview["dry_run"] is True and preview["changed"] == 1
    assert held.value.envelope["status"] == "pending_host_approval"
    assert len(held.value.envelope["proposal_ids"]) == 1
    assert held.value.envelope["summary"] == "Apply the word list to the transcript"
    assert _host_texts(project) == before


def test_the_mcp_apply_tool_applies_with_dry_run_false_and_honours_the_token(
    project: Path,
) -> None:
    path = str(project)
    loaded = load_project(project)
    loaded.transcripts[0].words.append(TranscriptWord(text="zyzzyva", start=2.0, end=2.4))
    save_project(loaded)
    service = GlossaryLearnService(ProjectWorkspace.open(project))
    service.add("wazoo", "Wazzu")
    token = json.loads(mcp_server.apply_glossary_entries_tool(path))["plan_token"]
    service.add("zyzzyva", "Zyzyva")

    with pytest.raises(DocumentConflictError) as stale:
        mcp_server.apply_glossary_entries_tool(path, dry_run=False, expected_plan_token=token)
    assert stale.value.code == "word_list_plan_stale"
    assert _host_texts(project) == ["so", "wazoo,", "won", "again", "zyzzyva"]

    fresh = json.loads(mcp_server.apply_glossary_entries_tool(path))["plan_token"]
    applied = json.loads(
        mcp_server.apply_glossary_entries_tool(path, dry_run=False, expected_plan_token=fresh)
    )
    assert applied["dry_run"] is False and applied["changed"] == 2
    assert _host_texts(project) == ["so", "Wazzu,", "won", "again", "Zyzyva"]


def test_the_cli_apply_verb_applies_and_dry_run_previews(project: Path) -> None:
    path = str(project)
    GlossaryLearnService(ProjectWorkspace.open(project)).add("wazoo", "Wazzu")

    preview = _cli_json("apply", "--project", path, "--dry-run")
    assert preview["dry_run"] is True and preview["changed"] == 1
    assert _host_texts(project)[1] == "wazoo,"

    stale = _cli("apply", "--project", path, "--plan-token", "0" * 8)
    assert stale.exit_code != 0
    assert "word_list_plan_stale" in stale.output
    assert _host_texts(project)[1] == "wazoo,"

    applied = _cli_json("apply", "--project", path, "--plan-token", preview["plan_token"])
    assert applied["dry_run"] is False and applied["changed"] == 1
    assert _host_texts(project)[1] == "Wazzu,"
    assert _cli_json("apply", "--project", path)["changed"] == 0


def test_the_apply_tool_is_full_profile_only_and_no_guest_tool() -> None:
    host = host_profile_tools("transcript")
    remote = remote_profile_tools("transcript")
    assert host is not None and remote is not None
    assert APPLY_TOOL not in host and APPLY_TOOL not in remote
    assert len(host) <= 40
    assert host_profile_tools("full") is None


@pytest.mark.parametrize("role", ["viewer", "commenter", "editor"])
def test_every_guest_role_is_refused_the_apply_command(role: str) -> None:
    for caps in (capabilities_for_role(role), capabilities_for_role(role, with_mcp=True)):
        with pytest.raises(PermissionError) as raised:
            authorize_document_command(caps, "ApplyWordList")
        assert raised.value.code == "share_capability_required"


def test_the_apply_capability_is_host_gated_and_names_the_tool_and_verb() -> None:
    manifest = json.loads(Path("contracts/capabilities.manifest.json").read_text(encoding="utf-8"))
    row = next(c for c in manifest["capabilities"] if c["id"] == "daw.transcript.applyWordList")
    assert row["gates"] == ["hostProjectLoaded"]
    assert row["surfaces"]["mcp"] == [APPLY_TOOL]
    assert row["surfaces"]["cli"] == "podcast transcript glossary apply"
    assert row["omit"]["guest"] is True
    assert row["surfaces"]["gui"] == ["prepare.applyWordList"]
