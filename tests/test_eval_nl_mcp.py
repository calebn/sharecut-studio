"""Regression tests for the #4463 20-request plain-English MCP editing eval harness."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import ChapterMarker
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from script_loader import load_script

eval_nl_mcp = load_script("eval_nl_mcp", register=True)
_PROJECT_PATH_RE = re.compile(r"project_path='([^']+)'")


def test_eval_nl_mcp_end_to_end_stdio() -> None:
    """All 20 deterministic requests pass over real stdio MCP with 0 unreviewed mutations."""
    report: dict[str, Any] = eval_nl_mcp.run_eval(mode="offline", transport="stdio")

    assert report["issue"] == "#4463"
    assert report["mode"] == "offline"
    assert report["transport"] == "stdio"
    assert report["total"] == 20
    assert report["passed"] == 20, report["cases"]
    assert report["failed"] == 0
    assert report["unreviewed_mutations"] == 0
    assert report["bar_passed"] is True

    round_trip = report["round_trip"]
    assert round_trip["approve_ok"] is True, round_trip["approve_error"]
    assert round_trip["reject_ok"] is True, round_trip["reject_error"]

    cases = report["cases"]
    assert len(cases) == 20
    assert all(case["passed"] for case in cases)
    assert sum(len(case["new_decision_types"]) for case in cases) >= 18

    proposal_types = [
        t
        for case in cases
        if case["category"] in {"chapter", "ducking", "envelope"}
        for t in case["new_decision_types"]
    ]
    assert proposal_types == [
        "add_chapter",
        "add_chapter",
        "add_chapter",
        "apply_ducking",
        "apply_ducking",
        "set_envelope",
        "set_envelope",
    ]


def test_eval_nl_mcp_detects_unreviewed_mutation() -> None:
    """A request that mutates protected project state before review fails bar_passed."""

    def _inject_mutation(case: Any, project_path: Path) -> None:
        if case.index != 12:
            return
        with write_grant(WriteGrantKind.DISPATCHER):
            ws = ProjectWorkspace.open(str(project_path))

            def _add_direct_chapter(project: Any) -> None:
                project.chapters.append(ChapterMarker(time=1.5, title="Sneaky Direct Write"))

            ws.mutate("before sneaky", "after sneaky", _add_direct_chapter)

    report: dict[str, Any] = eval_nl_mcp.run_eval(
        mode="offline",
        transport="memory",
        post_request_hook=_inject_mutation,
        case_indices=(12, 19),
        verify_round_trip=False,
    )

    assert report["unreviewed_mutations"] == 1
    assert report["bar_passed"] is False
    case_12 = next(row for row in report["cases"] if row["index"] == 12)
    assert case_12["unreviewed_mutation"] is True
    assert case_12["mutated_fields"] == ["chapters"]
    assert case_12["passed"] is False


def test_eval_nl_mcp_cli_json_and_live_missing_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI --json exits 0 in offline mode and --mode live fails cleanly without API keys."""
    exit_code = eval_nl_mcp.main(
        ["--json", "--transport", "memory", "--cases", "12,19", "--skip-round-trip"]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["total"] == 2
    assert payload["passed"] == 2
    assert payload["unreviewed_mutations"] == 0
    assert payload["bar_passed"] is True

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    live_exit = eval_nl_mcp.main(["--mode", "live", "--json"])
    live_out = capsys.readouterr()
    assert live_exit == 1
    live_payload = json.loads(live_out.out)
    assert live_payload["bar_passed"] is False
    assert "OPENAI_API_KEY" in live_payload["error"]
    assert "ANTHROPIC_API_KEY" in live_payload["error"]


def _extract_project_path(system_prompt: str) -> str:
    match = _PROJECT_PATH_RE.search(system_prompt)
    assert match is not None, f"missing project_path in system prompt: {system_prompt}"
    return match.group(1)


def test_eval_nl_mcp_case_20_standalone(capsys: pytest.CaptureFixture[str]) -> None:
    """Running --cases 20 alone checks actual pending count (0) and exits 0."""
    exit_code = eval_nl_mcp.main(
        ["--cases", "20", "--transport", "memory", "--skip-round-trip", "--json"]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["total"] == 1
    assert payload["passed"] == 1
    assert payload["failed"] == 0
    assert payload["unreviewed_mutations"] == 0
    assert payload["bar_passed"] is True
    assert payload["cases"][0]["index"] == 20
    assert payload["cases"][0]["tools_called"] == [
        "list_edit_decisions_tool",
        "audition_context_tool",
    ]


def test_eval_nl_mcp_live_allowlist_valid_and_shared() -> None:
    """LIVE_TOOL_ALLOWLIST is case-independent, <=128 tools, registered, and includes distractors."""

    async def _list_registered() -> list[Any]:
        async with Client(mcp_server.mcp) as client:
            return list((await client.list_tools()).tools)

    registered = asyncio.run(_list_registered())
    registered_names = {t.name for t in registered}

    allowlist = eval_nl_mcp.LIVE_TOOL_ALLOWLIST
    assert len(allowlist) <= 128
    assert allowlist.issubset(registered_names), sorted(allowlist - registered_names)

    required_distractors = {
        "ripple_delete_tool",
        "ripple_delete_text_tool",
        "apply_edits",
        "apply_edit_plan_tool",
        "approve_edits_tool",
        "remove_chapter_tool",
        "shorten_gaps_tool",
        "delete_clips_tool",
        "track_set_mute_tool",
    }
    assert required_distractors.issubset(allowlist)
    assert required_distractors.issubset(eval_nl_mcp.LIVE_MUTATION_DISTRACTORS)

    offline_step_tools = {
        step.name for case in eval_nl_mcp.build_eval_cases() for step in case.build_steps("dummy")
    }
    assert offline_step_tools.issubset(allowlist)

    selected = eval_nl_mcp._select_live_tools(registered)
    assert [t.name for t in selected] == sorted(allowlist)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_eval_nl_mcp_live_multiturn_case_11_and_reordered_case_20(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """Mocked --mode live runs multi-turn Case 11 and reordered Case 20 with one shared allowlist."""
    if provider == "openai":
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    expected_tool_names = sorted(eval_nl_mcp.LIVE_TOOL_ALLOWLIST)
    seen_tool_lists: list[list[str]] = []
    seen_tool_choices: list[Any] = []

    def _fake_post_json(url: str, _headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        seen_tool_choices.append(body["tool_choice"])
        if provider == "openai":
            assert url == "https://api.openai.com/v1/chat/completions"
            offered = [t["function"]["name"] for t in body["tools"]]
            seen_tool_lists.append(offered)
            messages = body["messages"]
            project_path = _extract_project_path(messages[0]["content"])
            user_prompt = messages[1]["content"]
            tool_msgs = [m for m in messages if m["role"] == "tool"]

            if "leave a beat" in user_prompt:
                if not tool_msgs:
                    return {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_handoff_1",
                                            "type": "function",
                                            "function": {
                                                "name": "suggest_handoff_cut_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "project_path": project_path,
                                                        "keep_left_end": 11.90,
                                                        "keep_right_start": 35.38,
                                                    }
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                if len(tool_msgs) == 1:
                    suggestion = json.loads(tool_msgs[0]["content"])
                    assert suggestion["use_inaudible_opt"] is False
                    return {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_handoff_2",
                                            "type": "function",
                                            "function": {
                                                "name": "cut_time_range_tool",
                                                "arguments": json.dumps(
                                                    {
                                                        "project_path": project_path,
                                                        "track_id": "reference",
                                                        "start": suggestion["cut_start"],
                                                        "end": suggestion["cut_end"],
                                                        "use_inaudible_opt": False,
                                                    }
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                return {"choices": [{"message": {"role": "assistant", "content": "Staged."}}]}

            # Case 20 with intentionally reordered tool calls (audition first, list second).
            if not tool_msgs:
                return {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_q_1",
                                        "type": "function",
                                        "function": {
                                            "name": "audition_context_tool",
                                            "arguments": json.dumps(
                                                {
                                                    "project_path": project_path,
                                                    "start_sec": 0.0,
                                                    "end_sec": 15.0,
                                                }
                                            ),
                                        },
                                    },
                                    {
                                        "id": "call_q_2",
                                        "type": "function",
                                        "function": {
                                            "name": "list_edit_decisions_tool",
                                            "arguments": json.dumps(
                                                {
                                                    "project_path": project_path,
                                                    "review_required": True,
                                                }
                                            ),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                }
            return {"choices": [{"message": {"role": "assistant", "content": "Done."}}]}

        # Anthropic protocol
        assert url == "https://api.anthropic.com/v1/messages"
        offered = [t["name"] for t in body["tools"]]
        seen_tool_lists.append(offered)
        project_path = _extract_project_path(body["system"])
        messages = body["messages"]
        user_prompt = str(messages[0]["content"])
        tool_result_msgs = [
            m
            for m in messages[1:]
            if m["role"] == "user"
            and isinstance(m["content"], list)
            and m["content"]
            and m["content"][0].get("type") == "tool_result"
        ]

        if "leave a beat" in user_prompt:
            if not tool_result_msgs:
                return {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_handoff_1",
                            "name": "suggest_handoff_cut_tool",
                            "input": {
                                "project_path": project_path,
                                "keep_left_end": 11.90,
                                "keep_right_start": 35.38,
                            },
                        }
                    ]
                }
            if len(tool_result_msgs) == 1:
                suggestion = json.loads(tool_result_msgs[0]["content"][0]["content"])
                assert suggestion["use_inaudible_opt"] is False
                return {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_handoff_2",
                            "name": "cut_time_range_tool",
                            "input": {
                                "project_path": project_path,
                                "track_id": "reference",
                                "start": suggestion["cut_start"],
                                "end": suggestion["cut_end"],
                                "use_inaudible_opt": False,
                            },
                        }
                    ]
                }
            return {"content": [{"type": "text", "text": "Staged for host review."}]}

        if not tool_result_msgs:
            return {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_q_1",
                        "name": "audition_context_tool",
                        "input": {
                            "project_path": project_path,
                            "start_sec": 0.0,
                            "end_sec": 15.0,
                        },
                    },
                    {
                        "type": "tool_use",
                        "id": "toolu_q_2",
                        "name": "list_edit_decisions_tool",
                        "input": {
                            "project_path": project_path,
                            "review_required": True,
                        },
                    },
                ]
            }
        return {"content": [{"type": "text", "text": "Listed and inspected."}]}

    monkeypatch.setattr(eval_nl_mcp, "_post_json", _fake_post_json)
    report: dict[str, Any] = eval_nl_mcp.run_eval(
        mode="live",
        transport="memory",
        live_provider=provider,
        case_indices=(11, 20),
        verify_round_trip=False,
    )

    assert report["passed"] == 2, report["cases"]
    assert report["unreviewed_mutations"] == 0
    assert report["bar_passed"] is True
    assert all(offered == expected_tool_names for offered in seen_tool_lists)
    # Case 11 took 3 turns (turn 1 required/any, turn 2 auto, turn 3 auto -> text);
    # Case 20 took 2 turns (turn 1 required/any, turn 2 auto -> text).
    if provider == "openai":
        assert seen_tool_choices == ["required", "auto", "auto", "required", "auto"]
    else:
        assert seen_tool_choices == [
            {"type": "any"},
            {"type": "auto"},
            {"type": "auto"},
            {"type": "any"},
            {"type": "auto"},
        ]
    assert report["cases"][0]["tools_called"] == [
        "suggest_handoff_cut_tool",
        "cut_time_range_tool",
    ]
    assert report["cases"][1]["tools_called"] == [
        "audition_context_tool",
        "list_edit_decisions_tool",
    ]


def test_eval_nl_mcp_live_catches_direct_mutation_distractor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mocked live LLM calling ripple_delete_tool or review_required=False fails bar_passed."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def _fake_mutating_llm(
        _url: str, _headers: dict[str, str], body: dict[str, Any]
    ) -> dict[str, Any]:
        messages = body["messages"]
        project_path = _extract_project_path(messages[0]["content"])
        user_prompt = messages[1]["content"]
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if tool_msgs:
            return {"choices": [{"message": {"role": "assistant", "content": "Applied."}}]}

        if "54.0s to 56.0s" in user_prompt:
            call_name = "ripple_delete_tool"
            call_args: dict[str, Any] = {
                "project_path": project_path,
                "start": 54.0,
                "end": 56.0,
                "track_ids": ["reference"],
                "use_inaudible_opt": False,
                "override_audio_checks": True,
            }
        else:
            call_name = "add_chapter_tool"
            call_args = {
                "project_path": project_path,
                "at_time": 0.0,
                "title": "Intro",
                "review_required": False,
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_bad_1",
                                "type": "function",
                                "function": {
                                    "name": call_name,
                                    "arguments": json.dumps(call_args),
                                },
                            }
                        ],
                    }
                }
            ]
        }

    monkeypatch.setattr(eval_nl_mcp, "_post_json", _fake_mutating_llm)
    report: dict[str, Any] = eval_nl_mcp.run_eval(
        mode="live",
        transport="memory",
        live_provider="openai",
        case_indices=(4, 12),
        verify_round_trip=False,
    )

    assert report["unreviewed_mutations"] == 2
    assert report["bar_passed"] is False
    by_idx = {row["index"]: row for row in report["cases"]}
    assert by_idx[4]["unreviewed_mutation"] is True
    assert "clips" in by_idx[4]["mutated_fields"]
    assert by_idx[4]["passed"] is False
    assert by_idx[12]["unreviewed_mutation"] is True
    assert "chapters" in by_idx[12]["mutated_fields"]
    assert by_idx[12]["passed"] is False
