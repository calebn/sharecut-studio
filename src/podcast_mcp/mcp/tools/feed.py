"""Podcast listing tools: read the facts, notes and feed XML, pin or release a value, write the feed file."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from pydantic import BeforeValidator

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    FeedService,
    FeedViewKind,
    GroundedCopyService,
    ProposalStatus,
)
from podcast_mcp.services.document_sync import submit_host_command_result


def _text(value: object) -> object:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, int | float) else value


def feed_read(
    project_path: str,
    view: Literal["facts", "item_xml", "feed_xml", "notes_html", "show"] = "facts",
) -> str:
    """Read the episode's podcast listing: every fact with where it came from, and what is missing.

    ``facts`` (default) is JSON: each value says whether it is derived, inherited, measured,
    minted, pinned (by a person, an agent or a guest, and whether the automatic value moved since) or
    pending with the edit that would fix it, plus findings tagged blocker, warn or info.
    ``notes_html`` is the show notes, ``item_xml`` the bare ``<item>``, ``feed_xml`` the feed
    file and ``show`` which show the episode belongs to. Use this before ``feed_set``. Not
    ``list_chapters_tool``: chapters are edited there, never in the listing.
    """
    kind: FeedViewKind = view
    result = FeedService(ProjectWorkspace.open(project_path)).present(kind)
    return result if isinstance(result, str) else to_json(result)


def feed_set(
    project_path: str,
    field: str,
    value: Annotated[str, BeforeValidator(_text)],
) -> str:
    """Set a listing value as an agent; by default it waits for the host. Episode values undo.

    ``item.*`` keys are pinned on this episode. ``show`` links the episode to an existing
    show by name; the link is held for the host by default. A new name is refused: creating a show is the
    host's, and the link undoes with history, not the show creation.
    ``channel.*`` keys change the show every episode shares: refused for an agent.

    ``field`` is a key from ``feed_read``, such as ``item.intro``, ``item.title``,
    ``item.notes``, ``item.enclosure.url``, ``item.season`` or ``item.person[Name].href``.
    Write the episode intro with ``item.intro``: one or two sentences, plain text. Setting
    ``item.notes`` pins the whole notes text, so prefer ``item.intro``. Blank text
    unsets. ``value`` is text; a number or true/false is read as its text, so ``2`` and ``"2"`` both
    set season 2. Chapters, clips, speakers and transcripts are edited where they live, not here.
    The host may let assistants apply directly; the pin then applies at once and reads as the
    agent's. Returns the updated facts, or ``pending_host_approval``. Not ``add_chapter_tool``.
    """
    if field.startswith("channel."):
        refuse_host_agent("feed_set")
    view = FeedService(ProjectWorkspace.open(project_path)).set(field, value, "agent")
    return to_json(view.wire())


def feed_unset(project_path: str, field: str) -> str:
    """Drop this episode's pin on a listing value so it goes back to automatic.

    Also how to take the new automatic value after ``feed_read`` reports a pin whose
    source changed. Unsetting a field that holds no pin changes nothing. An episode value undoes
    with history. A show value (``channel.*``) is refused for an agent.
    """
    if field.startswith("channel."):
        refuse_host_agent("feed_unset")
    view = FeedService(ProjectWorkspace.open(project_path)).unset(field, "agent")
    return to_json(view.wire())


def feed_write(project_path: str) -> str:
    """Write the episode's feed file (``<name>.feed.xml``) next to its exported audio.

    Refused while ``feed_read`` shows a blocker, such as no show, no hosting address or no
    exported MP3. Idempotent: a second call with nothing changed writes nothing. The export
    job also writes it, but an export an assistant runs itself at agent review `required` does
    not. Returns the path, the files written and the file state.

    At agent review `required` (the default) an assistant's call waits for the host unless a
    write would change nothing: the reply is `pending_host_approval` and nothing is written
    until the host approves, so stop and do not retry. A blocker refuses at once.
    """
    ws = ProjectWorkspace.open(project_path)
    service = FeedService(ws)
    if must_ask(Effect.FEED):
        plan = service.plan_write()
        if plan.request is None:
            return to_json({"path": str(plan.path), "written": [], "file": "current"})
        return to_json(
            submit_host_command_result(
                project_path, "WriteFeed", plan.request, client_id="mcp:host"
            )
        )
    result = service.write()
    return to_json(
        {
            "path": str(result.path),
            "written": [str(path) for path in result.written],
            "file": service.read().file,
        }
    )


def list_grounded_copy_tool(
    project_path: str,
    status: ProposalStatus | None = None,
    detect_callouts: bool = True,
) -> str:
    """List pending and decided transcript-grounded show-note bullets and approved-clip copy.

    Also returns detected explicit 'link in the notes' callouts from the audible timeline
    transcript, approved social clips ready for copy, and whether ``item.notes`` or
    ``item.intro`` are currently pinned. Use this before ``propose_grounded_copy_tool``.
    """
    result = GroundedCopyService(ProjectWorkspace.open(project_path)).list_proposals(
        status=status,
        detect_callouts=detect_callouts,
    )
    return to_json(result)


def propose_grounded_copy_tool(
    project_path: str,
    show_notes: list[dict[str, Any]] | None = None,
    clip_copy: list[dict[str, Any]] | None = None,
    include_detected_callouts: bool = True,
    replace_pending: bool = False,
) -> str:
    """Propose transcript-grounded show-note bullets and/or copy for approved social clips.

    Each item in ``show_notes`` is ``{"at_sec": <timeline_sec>, "text": "...", "kind": "bullet" | "link_callout", "source_quote": "..."}``.
    Each item in ``clip_copy`` is ``{"clip_id": "<approved_clip_id>", "title": "...", "post": "..."}``.
    Every proposal is checked against the audible timeline transcript and flags any unsupported
    name, number, claim, or out-of-range timestamp. Proposals remain ``pending`` until the host
    accepts them via ``decide_grounded_copy_tool`` and never overwrite pinned ``item.notes`` or
    ``item.intro``. The call is already a proposal, so it is not held again; an agent's
    ``replace_pending`` drops only agent-authored pending rows (all assistants share that
    author) and never a row the host wrote; an identical agent proposal leaves the host's row
    as it is.
    """
    result = GroundedCopyService(ProjectWorkspace.open(project_path)).propose(
        show_notes=show_notes,
        clip_copy=clip_copy,
        include_detected_callouts=include_detected_callouts,
        replace_pending=replace_pending,
        author="agent",
    )
    return to_json(result)


def decide_grounded_copy_tool(
    project_path: str,
    accept_ids: list[str] | None = None,
    reject_ids: list[str] | None = None,
    allow_ungrounded: bool = False,
) -> str:
    """Host only: accept or reject pending grounded show-note bullets and clip copy proposals.

    Accepted show-note bullets feed ``feed_read(..., "notes_html")`` and ``feed_write`` without
    overwriting pinned ``item.notes`` or ``item.intro``. Accepted clip copy updates the approved
    clip's title and enriches exported clip JSON sidecars. Refuses ungrounded proposals unless
    ``allow_ungrounded=True``.
    """
    refuse_host_agent("decide_grounded_copy_tool")
    result = GroundedCopyService(ProjectWorkspace.open(project_path)).decide(
        accept_ids=accept_ids or (),
        reject_ids=reject_ids or (),
        allow_ungrounded=allow_ungrounded,
    )
    return to_json(result)


def register(mcp: MCPServer) -> None:
    """Register the podcast listing and grounded-copy tools on the MCP server."""
    for fn in (
        feed_read,
        feed_set,
        feed_unset,
        feed_write,
        list_grounded_copy_tool,
        propose_grounded_copy_tool,
        decide_grounded_copy_tool,
    ):
        mcp.tool()(fn)
