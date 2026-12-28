"""CommandSpec and surface-decision types for the document command registry."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from podcast_mcp.models.agent_policy import AgentRule, Allow, AllowOwn, Hold, Refuse
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync.command_summary import (
    Describer,
    default_describer,
    generic_describer,
)
from podcast_mcp.util.coded_error import CodedValueError

Handler = Callable[[ProjectWorkspace, dict[str, Any]], Mapping[str, Any]]
PreviewHandler = Callable[[ProjectWorkspace, Mapping[str, Any]], Mapping[str, Any] | None]
Family = Literal["comments", "transcript", "structural"]
GuestCapability = Literal["comment", "reply", "action"]


HOLD = Hold()
ALREADY_A_PROPOSAL = Allow("already a proposal; the host decides it")
NOTE_ONLY = Allow("a note; changes no audio and closes nothing")
OWN_PROPOSAL = AllowOwn("withdraws the agent's own proposal")
OWN_COMMENT = AllowOwn("the agent's own comment")
HOST_DECIDES = Refuse("deciding a proposal is the host's job")
MOVES_HEAD = Refuse(
    "moves the host's history head; an agent withdraws its own work with RejectEdits"
)
OWN_PLAIN_ITEM = AllowOwn("decides only its own plain pending item; never a held command")
OWN_PENDING_ITEM = AllowOwn("updates only its own pending item")
LOOSENED_AT_OFF = "applies at off; credited to the agent and undoable in History"
NO_HISTORY_AT_OFF = Allow(
    "applies at off; credited to the agent in the command journal; writes no History step, "
    "and Undo does not reverse it"
)
OWN_HEAD_STEP = AllowOwn("moves only a history step the agent wrote or undid")
OWN_APPLIED_EDIT = AllowOwn("restores only an applied edit this agent applied")
OWN_SNAPSHOT = AllowOwn("renames or deletes only a snapshot this agent saved")
OWN_SOCIAL_CLIP = AllowOwn(
    "changes or removes only an unapproved social clip this agent created; approving stays the host's"
)
OWN_CLIP_BLEED = AllowOwn("restores bleed only on a track de-bleed this agent applied")


@dataclass(frozen=True)
class Named:
    """The surface performs the edit; ``names`` are what the checker resolves."""

    names: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.names or not all(n.strip() for n in self.names):
            raise CodedValueError(
                "a named surface decision needs at least one nonempty name",
                code="command_spec_invalid",
            )


@dataclass(frozen=True)
class Exempt:
    """The surface deliberately has no twin."""

    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise CodedValueError(
                "an exempt surface decision needs a reason", code="command_spec_invalid"
            )


@dataclass(frozen=True)
class Gap:
    """The surface lacks a twin. ``names`` are twins that cover part of the edit (``partial``)."""

    reason: str
    names: tuple[str, ...] = ()
    partial: bool = False

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise CodedValueError(
                "a gap surface decision needs a reason", code="command_spec_invalid"
            )
        if self.partial and not self.names:
            raise CodedValueError(
                "a partial gap names the twin that covers part of the edit",
                code="command_spec_invalid",
            )


Decision = Named | Exempt | Gap


def named(*names: str) -> Named:
    return Named(names)


def exempt(reason: str) -> Exempt:
    return Exempt(reason)


def gap(reason: str, *names: str, partial: bool = False) -> Gap:
    return Gap(reason, names, partial)


@dataclass(frozen=True)
class CommandSpec:
    """Everything the document plane knows about one command type.

    ``guest`` is the least review role that may submit it; ``None`` means no share role runs it
    through the document gate. ``editor_applies`` is False for a command an Editor only
    proposes. ``host_only_reason`` marks a host-only command and says why. ``family`` groups
    commands that share a projection or a guest path. ``generic_refusal`` says why
    ``submit_document_command_tool`` and ``podcast doc submit`` refuse the type (the named tool
    does something a bare submit cannot); ``None`` means the generic surfaces accept it.
    ``preview`` is an optional read-only hook returning a preview result without mutating or
    journaling, or ``None`` when the command should run as a real edit. ``agent`` is the rule for
    the host's MCP agent and has no default, so a new command cannot reach agents unchosen.
    ``agent_off`` is the rule once the host lets agents apply directly; ``None`` derives it
    (Hold, HoldIf and Propose become Allow, the rest stay).
    ``loses`` names what Undo cannot bring back, so the agent is held at both settings;
    ``None`` says Undo reverses the command or nothing is lost.
    ``render_lock`` marks a command whose handler rerenders stems: ``_submit`` and
    ``approve_held`` take the render lock before the project lock, which lock order requires.
    ``prepare`` makes the files that the command needs before the project is held, where that takes
    long; what fails there is left to the handler to refuse.
    ``background`` names the job runner Studio starts when the host approves a held command.
    ``guest_capability`` is the capability a comments-family command needs from a share.
    ``card_only`` names payload fields that only fill the held card, so asking again when they
    moved is the same request.
    ``commenter_own_only`` limits a Commenter to the author's own pending edits.
    ``describe`` summarises a payload for the host; it defaults to the generic describer.
    """

    payload: type[BaseModel]
    handler: Handler
    gui: Decision
    mcp: Decision
    cli: Decision
    guest: ReviewRole | None = None
    editor_applies: bool = True
    host_only_reason: str | None = None
    family: Family | None = None
    generic_refusal: str | None = None
    preview: PreviewHandler | None = None
    agent: AgentRule = field(kw_only=True)
    agent_off: AgentRule | None = field(default=None, kw_only=True)
    loses: Effect | None = field(default=None, kw_only=True)
    render_lock: bool = field(default=False, kw_only=True)
    reads_originals: bool = field(default=False, kw_only=True)
    prepare: Callable[[ProjectWorkspace, Mapping[str, Any]], None] | None = field(
        default=None, kw_only=True
    )
    background: Literal["debleed", "export", "pipeline", "storage"] | None = field(
        default=None, kw_only=True
    )
    guest_capability: GuestCapability | None = field(default=None, kw_only=True)
    card_only: frozenset[str] = field(default=frozenset(), kw_only=True)
    commenter_own_only: bool = field(default=False, kw_only=True)
    describe: Describer = field(default=default_describer, kw_only=True)

    def __post_init__(self) -> None:
        if self.describe is default_describer:
            object.__setattr__(self, "describe", generic_describer(self.payload.__name__))
        if self.loses is not None and (
            not isinstance(self.agent, Hold) or self.agent_off is not None
        ):
            raise CodedValueError(
                "a command that loses something is held at both settings",
                code="command_spec_invalid",
            )
        if self.guest is ReviewRole.VIEWER:
            raise CodedValueError("a Viewer runs no document command", code="command_spec_invalid")
        if self.commenter_own_only and not (
            self.guest is ReviewRole.COMMENTER and self.editor_applies
        ):
            raise CodedValueError(
                "only a command a Commenter proposes and an Editor applies can be own-only",
                code="command_spec_invalid",
            )
        if self.guest_capability is not None and self.family != "comments":
            raise CodedValueError(
                "only a comments-family command takes a guest capability",
                code="command_spec_invalid",
            )
        if self.host_only_reason is not None and not self.host_only_reason.strip():
            raise CodedValueError("a host-only command needs a reason", code="command_spec_invalid")
        if self.host_only_reason and self.guest is not None:
            raise CodedValueError(
                "a host-only command has no guest role", code="command_spec_invalid"
            )
        if self.generic_refusal is not None and not self.generic_refusal.strip():
            raise CodedValueError(
                "a refusal of generic submission needs a reason", code="command_spec_invalid"
            )
        if not self.editor_applies and self.guest is not ReviewRole.COMMENTER:
            raise CodedValueError(
                "only a Commenter-level command can be propose-only", code="command_spec_invalid"
            )
        grants = (
            self.guest is not None,
            self.host_only_reason is not None,
            self.family == "comments",
        )
        if sum(grants) != 1:
            raise CodedValueError(
                "a command needs exactly one of a guest role, a host-only reason or the comments family",
                code="command_spec_invalid",
            )
        if self.family == "comments" and self.guest is not None:
            raise CodedValueError(
                "comment commands take the comment path, not a document role",
                code="command_spec_invalid",
            )


GENERIC_MCP = "submit_document_command_tool"
GENERIC_CLI = "podcast doc submit"

GUI_SENT = named("gui/web/src")
NO_GUI_SENDER = exempt("the GUI sends no such command; agents and batch tools do")


def project_edit_surface_commands(
    commands: Mapping[str, CommandSpec],
) -> Mapping[str, Mapping[str, Any]]:
    """Every command's MCP and CLI decisions in the shape ``scripts/check_capabilities_manifest.py`` checks."""
    view: dict[str, dict[str, Any]] = {}
    for command_type in sorted(commands):
        spec = commands[command_type]
        entry: dict[str, Any] = {"mcp": [], "cli": []}
        for surface in ("mcp", "cli"):
            decision = getattr(spec, surface)
            if isinstance(decision, Named | Gap):
                entry[surface] = list(decision.names)
            if isinstance(decision, Gap):
                entry["gap"] = {"reason": decision.reason}
                if decision.partial:
                    entry["gap"]["partial"] = True
            elif isinstance(decision, Exempt):
                entry["exempt"] = {"reason": decision.reason}
        view[command_type] = entry
    return view


def check_registry_complete(
    commands: Mapping[str, CommandSpec],
    payload_models: Mapping[str, type[BaseModel]],
    command_types: set[str],
) -> None:
    if set(commands) != command_types:
        raise RuntimeError(
            "document command registry out of sync with DocumentCommandType: "
            f"missing {sorted(command_types - set(commands))}, extra {sorted(set(commands) - command_types)}"
        )
    if set(payload_models) != set(commands):
        raise RuntimeError(
            "payload models out of sync with the document command registry: "
            f"payload without a spec {sorted(set(payload_models) - set(commands))}, "
            f"spec without a payload {sorted(set(commands) - set(payload_models))}"
        )
    wrong = sorted(t for t, s in commands.items() if payload_models.get(t) is not s.payload)
    if wrong:
        raise RuntimeError(f"registry payload differs from the payloads module for {wrong}")
