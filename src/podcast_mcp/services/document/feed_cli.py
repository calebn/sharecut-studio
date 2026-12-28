"""CLI-oriented orchestration, file input, and text presentation for ``podcast feed``."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.feed.grounded_copy import ProposalStatus
from podcast_mcp.feed.model import FeedView
from podcast_mcp.feed.writer import FeedWrite
from podcast_mcp.models.actor import writer_label
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.feed import FeedService, describe_fields
from podcast_mcp.services.document.grounded_copy import (
    GroundedCopyCheckResult,
    GroundedCopyDecideResult,
    GroundedCopyListResult,
    GroundedCopyProposeResult,
    GroundedCopyService,
)
from podcast_mcp.util.coded_error import CodedValueError

FeedShowMode = Literal["json", "xml", "item", "notes", "shows"]

_STATUS_MAP: dict[str, ProposalStatus] = {
    "pending": "pending",
    "accepted": "accepted",
    "rejected": "rejected",
}

# What to type for the fixes the GUI offers as buttons; an empty text prints no hint.
_COMMAND_FIXES: dict[str, str] = {
    "create_show": 'podcast feed set show "<title>"',
    "link_show": "podcast feed set show <title or id>",
    "choose_art": "podcast feed set channel.image <https address or .jpg or .png file>",
    "export_episode": "podcast pipeline export-audio",
    "write_feed": "podcast feed write",
}

_SOURCE_FIXES: dict[str, str] = {
    "item.chapters": (
        "To fix chapters, run podcast edit list-chapters --project <dir>.\n"
        "Use the exact stored title and start time in seconds from that list:\n"
        "  podcast edit update-chapter --project <dir> --title '<stored title>' "
        "--at-time <seconds> --new-title '<new title>'\n"
        "For an empty stored title, use --title ''. "
        "To move a chapter, use --new-time <seconds> instead of --new-title."
    ),
}


class FeedShowResponse(TypedDict):
    output: str
    trailing_newline: bool
    warning: str | None
    exit_code: int


class FeedShowEditWire(TypedDict):
    key: str
    show: Any


class FeedFactEditWire(TypedDict):
    key: str
    fact: Any


FeedEditWire = FeedShowEditWire | FeedFactEditWire


def read_feed_text_value(text: str) -> str:
    """Resolve ``@file`` to its UTF-8 contents so notes and intros can outgrow shell args."""
    if not text.startswith("@"):
        return text
    path = Path(text[1:]).expanduser()
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CodedValueError(
            f"Cannot read {path} as UTF-8 text", code="feed_file_unreadable"
        ) from exc


def _fix_text(fix: Mapping[str, Any] | None) -> str:
    if fix is None:
        return ""
    if fix["kind"] == "edit":
        edit = fix["edit"]
        return f"podcast feed {edit['op']} {edit['key']}" + (
            f" {edit['value']}" if edit["op"] == "set" else ""
        )
    if fix["kind"] == "input":
        return f"podcast feed set {fix['key']} <value>"
    return _COMMAND_FIXES.get(fix["command"], "")


def format_feed_report(view: Mapping[str, Any]) -> str:
    """Format a serialized ``FeedView.wire()`` mapping into the CLI status report."""
    lines = [f"File: {view['file']}"]
    for scope in ("channel", "item"):
        for key, fact in view[scope].items():
            source = fact["source"]
            if source["kind"] == "pending":
                lines.append(f"{key}: (missing) {source['why']}")
                continue
            note = source.get("rule") or source.get("file") or source.get("from") or source["kind"]
            if source["kind"] == "pinned":
                note = f"{source['by']} pin" + (", changed since" if source["drifted"] else "")
            lines.append(f"{key}: {fact['value']}  [{note}]")
    for name, fact in view["sections"].items():
        lines.append(
            f"{name}: {'(missing) ' + fact['source']['why'] if fact['value'] is None else fact['source'].get('rule') or fact['source']['kind']}"
        )
    source_fixes: dict[str, str] = {}
    for finding in view["findings"]:
        where = f" {finding['platform']}" if finding["platform"] else ""
        fix = _fix_text(finding["fix"])
        if not fix and (source_fix := _SOURCE_FIXES.get(finding["key"])):
            source_fixes[finding["key"]] = source_fix
        lines.append(
            f"{finding['severity']}{where}: {finding['message']}" + (f"  ({fix})" if fix else "")
        )
    lines.extend(source_fixes.values())
    return "\n".join(lines)


def format_feed_fields(*, as_json: bool = False) -> str:
    """Render field documentation as JSON or human-readable lines."""
    rows = describe_fields()
    if as_json:
        return json.dumps(rows, indent=2)
    return "\n".join(
        f"{row['key']}  [{row['scope']}] {row['edit']}\n    {row['help']}" for row in rows
    )


def feed_edit_wire(view: FeedView, key: str) -> FeedEditWire:
    """Extract the edited show or fact slice from a ``FeedView`` for CLI feedback."""
    wire = view.wire()
    if key == "show":
        return FeedShowEditWire(key=key, show=wire["show"])
    fact = wire["item"].get(key) or wire["channel"].get(key)
    if fact is None and key.startswith("channel.person["):
        fact = wire["channel"].get("channel.roster")
    elif fact is None and ".person[" in key:
        fact = wire["sections"].get("credits")
    return FeedFactEditWire(key=key, fact=fact)


def build_feed_show_response(
    project: Path,
    *,
    mode: FeedShowMode | None = None,
    check: bool = False,
    strict: bool = False,
) -> FeedShowResponse:
    """Build the rendered output, optional stderr warning, and exit code for ``feed show``."""
    service = FeedService(ProjectWorkspace.open(project))
    view = service.read()
    trailing_newline = True
    match mode:
        case "json":
            output = json.dumps(view.wire(), indent=2, ensure_ascii=False)
        case "xml":
            output = str(service.present("feed_xml"))
            trailing_newline = False
            blockers = sum(f.severity == "blocker" for f in view.findings)
            if blockers:
                return FeedShowResponse(
                    output=output,
                    trailing_newline=False,
                    warning=(
                        f"Warning: this feed is not valid yet ({blockers} blocker"
                        f"{'' if blockers == 1 else 's'}). Run `podcast feed show` to see them."
                    ),
                    exit_code=1,
                )
        case "item":
            output = str(service.present("item_xml"))
            trailing_newline = False
        case "notes":
            output = view.notes_html
        case "shows":
            output = json.dumps(service.present("show"), indent=2)
        case _:
            output = format_feed_report(view.wire())
    failing = {"blocker", "warn"} if strict else {"blocker"}
    drifted = set(view.drift_detail or ()) if strict else set()
    failed = check and any(f.severity in failing or f.key in drifted for f in view.findings)
    return FeedShowResponse(
        output=output,
        trailing_newline=trailing_newline,
        warning=None,
        exit_code=1 if failed else 0,
    )


def set_feed_field_for_person(project: Path, key: str, raw_value: str) -> FeedEditWire:
    """Pin or update a feed listing field as the person host, supporting ``@file`` values."""
    view = FeedService(ProjectWorkspace.open(project)).set(
        key, read_feed_text_value(raw_value), writer_label("person")
    )
    return feed_edit_wire(view, key)


def unset_feed_field_for_person(project: Path, key: str) -> FeedEditWire:
    """Unpin a feed listing field as the person host."""
    view = FeedService(ProjectWorkspace.open(project)).unset(key, writer_label("person"))
    return feed_edit_wire(view, key)


def write_feed_for_project(project: Path) -> FeedWrite:
    """Write the project's feed file via ``FeedService``."""
    return FeedService(ProjectWorkspace.open(project)).write()


def parse_proposal_status(status: str | None) -> ProposalStatus | None:
    """Validate and normalize an optional copy-proposal status filter."""
    if status is None:
        return None
    mapped = _STATUS_MAP.get(status)
    if mapped is None:
        raise CodedValueError(
            "status must be pending, accepted, or rejected",
            code="invalid_proposal_status",
        )
    return mapped


def load_grounded_copy_proposal_file(
    from_file: Path | None,
) -> tuple[Sequence[Mapping[str, Any]] | None, Sequence[Mapping[str, Any]] | None]:
    """Read and shape-validate a JSON file containing ``show_notes`` and/or ``clip_copy`` lists."""
    payload: dict[str, Any] = {}
    if from_file is not None:
        try:
            raw_payload = json.loads(from_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodedValueError(
                f"Cannot read JSON proposal file {from_file}: {exc}",
                code="invalid_input_file",
            ) from exc
        if not isinstance(raw_payload, dict):
            raise CodedValueError(
                "input file must contain a JSON object",
                code="invalid_input_file",
            )
        payload = raw_payload
    show_notes = payload.get("show_notes")
    clip_copy = payload.get("clip_copy")
    if show_notes is not None and not isinstance(show_notes, list):
        raise CodedValueError("'show_notes' must be a JSON list", code="invalid_input_file")
    if clip_copy is not None and not isinstance(clip_copy, list):
        raise CodedValueError("'clip_copy' must be a JSON list", code="invalid_input_file")
    return show_notes, clip_copy


def list_grounded_copy_for_project(
    project: Path,
    *,
    status: ProposalStatus | None = None,
    detect_callouts: bool = True,
) -> GroundedCopyListResult:
    """List stored grounded-copy proposals for a project."""
    return GroundedCopyService(ProjectWorkspace.open(project)).list_proposals(
        status=status,
        detect_callouts=detect_callouts,
    )


def propose_grounded_copy_from_file(
    project: Path,
    *,
    from_file: Path | None = None,
    include_callouts: bool = True,
    replace_pending: bool = False,
) -> GroundedCopyProposeResult:
    """Load/validate proposals from ``from_file`` and propose them as the person host."""
    show_notes, clip_copy = load_grounded_copy_proposal_file(from_file)
    return GroundedCopyService(ProjectWorkspace.open(project)).propose(
        show_notes=show_notes,
        clip_copy=clip_copy,
        include_detected_callouts=include_callouts,
        replace_pending=replace_pending,
        author=writer_label("person"),
    )


def check_grounded_copy_for_project(
    project: Path,
    *,
    ids: list[str] | None = None,
) -> GroundedCopyCheckResult:
    """Re-run grounding checks for stored proposals in a project."""
    return GroundedCopyService(ProjectWorkspace.open(project)).check(ids=ids)


def decide_grounded_copy_for_project(
    project: Path,
    *,
    accept_ids: Sequence[str] | None = None,
    reject_ids: Sequence[str] | None = None,
    allow_ungrounded: bool = False,
) -> GroundedCopyDecideResult:
    """Accept or reject stored grounded-copy proposals in a project."""
    return GroundedCopyService(ProjectWorkspace.open(project)).decide(
        accept_ids=accept_ids or (),
        reject_ids=reject_ids or (),
        allow_ungrounded=allow_ungrounded,
    )


__all__ = [
    "FeedEditWire",
    "FeedFactEditWire",
    "FeedShowEditWire",
    "FeedShowMode",
    "FeedShowResponse",
    "build_feed_show_response",
    "check_grounded_copy_for_project",
    "decide_grounded_copy_for_project",
    "feed_edit_wire",
    "format_feed_fields",
    "format_feed_report",
    "list_grounded_copy_for_project",
    "load_grounded_copy_proposal_file",
    "parse_proposal_status",
    "propose_grounded_copy_from_file",
    "read_feed_text_value",
    "set_feed_field_for_person",
    "unset_feed_field_for_person",
    "write_feed_for_project",
]
