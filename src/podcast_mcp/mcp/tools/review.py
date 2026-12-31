from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any, cast

from mcp.server import MCPServer

from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.mcp.tools.review_approval import (
    clear_review_approval_tool,
    review_approval_status_tool,
)
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewService


def publish_review_version_tool(
    project_path: str,
    label: str,
    prefer: str = "premix",
    set_active: bool = True,
) -> str:
    """Freeze the current premix/mastered mix as a review version under artifacts/review/.

    Comments created while a version is active stamp review_version_id.
    prefer: \"premix\" (default) or \"mastered\".
    Refuses a project with no mix yet (code no_mix: Refresh first), a premix
    that's stale vs the project (Refresh first) or a master not mastered from
    the current premix (export first).

    At either agent review setting an assistant is refused unless `set_active=false` and existing links would not play the new version.
    """
    ws = ProjectWorkspace.open(project_path)
    service = ReviewService(ws)
    if must_ask(Effect.LINKS_PLAY) and service.publish_moves_links(set_active=set_active):
        refuse_host_agent(
            "publish_review_version_tool when review links would play the new version",
            "pass set_active=false (works while a version is active, or for the episode's "
            "first version), then call "
            "set_active_review_version_tool, which waits for the host in Studio's Review Queue",
        )
    return to_json(service.publish(label=label, prefer=prefer, set_active=set_active))


def list_review_versions_tool(project_path: str) -> str:
    """List frozen review mix versions (includes active flag)."""
    ws = ProjectWorkspace.open(project_path)
    return to_json(ReviewService(ws).list_versions())


def list_session_suggestions_tool(project_path: str, status: str = "") -> str:
    """List record sessions staged for an insert or replace target.

    status: pending, skipped or accepted; empty lists all. A staged session has its recordings
    registered as sources but nothing on the timeline until accept_session_suggestion_tool places
    it.
    """
    from podcast_mcp.services.document import SessionSuggestionService

    ws = ProjectWorkspace.open(project_path)
    return to_json(SessionSuggestionService(ws).list(status=status or None))


def skip_session_suggestion_tool(project_path: str, suggestion_id: str) -> str:
    """Skip a pending staged session (one undo step). Refuses one that is not pending.

    Host only: an agent call is refused.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    return to_json(
        submit_host_command_result(
            project_path,
            "SkipSessionSuggestion",
            {"suggestion_id": suggestion_id},
            client_id="mcp:host",
        )
    )


def accept_session_suggestion_tool(
    project_path: str,
    suggestion_id: str,
    take_index: int | None = None,
    override_audio_checks: bool = False,
) -> str:
    """Place a pending session on the timeline (one undo step, "Added Session N").

    Host only: an agent call is refused.

    An insert opens the session's length at its insert point on every dialogue track and places
    its takes, room-tone beds and live comments there. A replace removes its range on every
    dialogue track and puts one take in its place (take_index, else the selected or last take)
    and discards the other takes' staged segments and the live comments held on them (the
    result's discarded_takes, comments_not_placed and discard_message say what; one Undo brings
    them back; the recordings stay in the project). Its range is found again from the audio it
    was staged on. Refuses a session that is not pending, a range or insert point that is gone
    or changed (stale_anchor), an unknown take (take_not_found), a take_index on an insert
    (take_not_applicable), a track the take did not record (track_not_recorded) and pending
    edits inside the range (pending_edits_in_range).
    A replace that also removes another track's speech stays unchanged and returns
    needs_confirmation until you repeat with override_audio_checks=true (recorded).
    The result lists non-dialogue tracks that did not move (unmoved_track_ids) and the chapters
    a replace removed (dropped_chapter_titles).
    """
    from podcast_mcp.services.document import AcceptResult, SessionSuggestionService
    from podcast_mcp.services.document_sync import submit_host_command_result

    result = cast(
        AcceptResult,
        submit_host_command_result(
            project_path,
            "AcceptSessionSuggestion",
            {
                "suggestion_id": suggestion_id,
                "take_index": take_index,
                "override_audio_checks": override_audio_checks,
            },
            client_id="mcp:host",
        ),
    )
    return to_json(SessionSuggestionService.with_apply_anyway_hint(result))


def list_session_takes_tool(project_path: str, suggestion_id: str) -> str:
    """List the takes of a staged session for a take switcher (reads only).

    Per take: take_index, duration_s (and per track), word_count and speech_text (a snippet;
    null for a take nobody has transcribed), chosen (the one select_session_take_tool picked),
    default (the one accept_session_suggestion_tool places when no take_index is given) and
    refusal ({code, message}) when accepting that take would be refused. selectable is false
    for an insert (its takes play in order), a session that is not pending and a replace with
    one take.
    """
    from podcast_mcp.services.document import SessionSuggestionService

    ws = ProjectWorkspace.open(project_path)
    return to_json(SessionSuggestionService(ws).takes(suggestion_id))


def select_session_take_tool(project_path: str, suggestion_id: str, take_index: int) -> str:
    """Pick the take a pending replace session will place (one undo step).

    An agent call is held for host approval at agent review `required` (agent review off applies it).

    Accept and hear_session_suggestion_tool use it unless given another take_index. Refuses a
    session that is not pending (session_suggestion_not_pending), an unknown take
    (take_not_found), an insert (take_not_applicable), a track the take did not record
    (track_not_recorded), a range that changed (stale_anchor) and anything else accepting that
    take refuses. Choosing the take already chosen changes nothing.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    return to_json(
        submit_host_command_result(
            project_path,
            "SelectSessionTake",
            {"suggestion_id": suggestion_id, "take_index": take_index},
            client_id="mcp:host",
        )
    )


def hear_session_suggestion_tool(
    project_path: str,
    suggestion_id: str,
    take_index: int | None = None,
    mode: str = "ab",
    pad_sec: float = 1.5,
    gap_sec: float = 0.4,
    rerender: bool = False,
    dry_run: bool = False,
) -> str:
    """Hear a pending session before accepting it: the place as it is, after accepting, or both.

    mode: current (the window as it is), suggested (the same window after
    accept_session_suggestion_tool, take_index chosen as there) or ab (current, a gap, then
    suggested; the default). pad_sec is the audio kept each side of the change (0 to 10 s,
    else pad_sec_invalid) and gap_sec the silence between A and B (0 to 5 s, else
    gap_sec_invalid). Nothing in the
    project, its history or the session changes, and a replace that would remove another
    track's speech still plays; the result's speech names the words. Refuses what accepting
    refuses, with the same codes: a session that is not pending, a range or insert point that
    changed (stale_anchor), an unknown take (take_not_found), a take_index on an insert
    (take_not_applicable), a track the take did not record (track_not_recorded) and pending
    edits inside the range (pending_edits_in_range). dry_run renders the WAVs without playing.
    """
    from podcast_mcp.services.document import SessionSuggestionService
    from podcast_mcp.services.media import restore_freed

    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = SessionSuggestionService(ws).preview(
        suggestion_id,
        mode=mode,
        take_index=take_index,
        pad_sec=pad_sec,
        gap_sec=gap_sec,
        rerender=rerender,
        dry_run=dry_run,
    )
    return to_json(result.model_dump())


def set_active_review_version_tool(
    project_path: str,
    version_id: str | None = None,
) -> str:
    """Set or clear review.active_version_id (pass null/omit to clear).

    At either agent review setting an assistant's call waits for the host: the reply is `pending_host_approval` and nothing changes until the host approves, so stop and do not retry.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    ws = ProjectWorkspace.open(project_path)
    plan = ReviewService.version_plan(ws.project, version_id or None)
    if plan["version_id"] == plan["active_version_id"]:
        return to_json({"active_version_id": plan["active_version_id"]})
    return to_json(
        submit_host_command_result(
            project_path, "SetActiveReviewVersion", plan, client_id="mcp:host"
        )
    )


def create_review_share_tool(
    project_path: str,
    version_id: str = "",
    public_base_url: str = "http://127.0.0.1:8765",
    role: str = "commenter",
    with_mcp: bool = False,
    mcp_profile: str = "full",
    general_access: str = "link",
    require_sign_in: bool = False,
    invite_emails: str = "",
    pin: bool = False,
    **options: bool,
) -> str:
    """Create a review share URL (Anyone with the link by default).

    version_id: freeze the link on this review version. Leave empty and the link
    follows the latest published version, so a fix never needs a new URL.
    pin: freeze the link on the active version when no version_id is given.
    listen: mint the episode's tracked Deliver Listen link pinned to the current
    mastered export (raises ``no_export`` / ``stale_export`` / ``export_running``
    / ``listen_conflicts`` when not ready or one already exists).

    role: review-link role, as in Google Docs. viewer views and plays; commenter
    also comments and suggests edits that wait for an editor or the host; editor
    also edits directly and approves or rejects suggestions.
    with_mcp: also mint an MCP URL ({base}/mcp/{token}/mcp) with the role's powers.
    mcp_profile: scope the minted MCP URL to a named profile (edit, transcript,
    review, pipeline, or full default). Requires with_mcp=True when not full.
    general_access: link (default) or restricted (ACL + sign-in).
    require_sign_in: force login even on link shares.
    invite_emails: comma-separated emails to add to the ACL.

    A link an assistant makes carries ``minted_by``: what is done through it has the assistant's
    limits, whoever holds it. For someone who must approve, export or edit freely, ask the host
    to make the link in Studio.
    """
    from podcast_mcp.services.collaboration import (
        ShareService,
        capabilities_for_role,
        validate_listen_create_options,
    )
    from podcast_mcp.services.jobs import current_job_manager
    from podcast_mcp.services.share_auth import get_identity_store

    if unexpected := set(options) - {"listen"}:
        first = sorted(unexpected)[0]
        raise TypeError(f"create_review_share_tool() got an unexpected keyword argument {first!r}")
    listen = bool(options.get("listen", False))

    ws = ProjectWorkspace.open(project_path)
    service = ShareService(ws)
    if listen:
        validate_listen_create_options(
            role=None if role == "commenter" else role,
            version_id=version_id,
            pin=pin,
            with_mcp=with_mcp,
            mcp_profile=mcp_profile,
            invite_emails=invite_emails,
            general_access=general_access,
            require_sign_in=require_sign_in,
        )
        jobs = current_job_manager()
        return to_json(
            service.create_for_host(
                listen=True,
                public_base_url=public_base_url,
                export_running=(None if jobs is None else jobs.export_running(ws)),
            )
        )
    caps = capabilities_for_role(role, with_mcp=with_mcp)
    row = service.create(
        review_version_id=service.resolve_start_version(version_id or None),
        public_base_url=public_base_url,
        capabilities=caps,
        general_access=general_access,
        require_sign_in=require_sign_in,
        follow_latest=not (version_id or pin),
        mcp_profile=mcp_profile,
    )
    out: Mapping[str, Any] = row
    emails = [e.strip() for e in invite_emails.split(",") if e.strip()]
    if emails:
        store = get_identity_store()
        out = {
            **row,
            "invites": [store.invite_to_share(row["token"], email=e, role=role) for e in emails],
        }
    return to_json(out)


# Expose listen on the public MCP/inspect signature while keeping the 10-param AST cap
# after #4462 added mcp_profile.
_CREATE_REVIEW_SHARE_SIG = inspect.signature(create_review_share_tool)
cast(Any, create_review_share_tool).__signature__ = _CREATE_REVIEW_SHARE_SIG.replace(
    parameters=[
        *[
            p
            for p in _CREATE_REVIEW_SHARE_SIG.parameters.values()
            if p.kind != inspect.Parameter.VAR_KEYWORD
        ],
        inspect.Parameter(
            "listen",
            inspect.Parameter.KEYWORD_ONLY,
            default=False,
            annotation=bool,
        ),
    ]
)


def create_record_room_tool(
    project_path: str,
    public_base_url: str = "http://127.0.0.1:8765",
    expires_at: str | None = None,
    target: str | None = None,
    land_first: bool = False,
) -> str:
    """Mint a recording room: guest + producer /rec/ links; revokes earlier rooms' links (docs/recording-session.md).

    If the current room has a stopped take not saved to the episode, the result says so (``unlanded_take``, ``unlanded_takes``, ``unlanded_saving``, ``unlanded_stalled``, ``land_first_possible``, ``warning``) and the mint still happens. Pass ``land_first`` to save that take first (result adds ``landed_first``; audio that never finished uploading cannot be saved; every mint that leaves audio the server detected as never finished reports ``left_behind`` (a count) and ``left_behind_message``). Land-first mints nothing and keeps the old links when uploads are still saving (wait until 10 minutes pass with no upload and no rejoin from that person since Stop, or mint without it), when the room's staged session was already accepted or skipped and something is landable or saving, or when the land leaves a take unsaved.

    ``target`` is where the session lands: ``end`` (the default), ``start`` (the front of the episode), or an ``insert``/``replace`` JSON object
    that stages the session as a suggestion.

    ``expires_at`` ends the links: a date (through that day) or an ISO 8601 time, in the host computer's time zone unless it names one. A time that has passed is refused. The result has the moment in UTC.
    """
    from podcast_mcp.services.collaboration import ShareService

    ws = ProjectWorkspace.open(project_path)
    return to_json(
        ShareService(ws).create_record_room(
            public_base_url=public_base_url,
            expires_at=expires_at,
            target=target,
            land_first=land_first,
        )
    )


def revoke_record_room_tool(project_path: str, session_id: str) -> str:
    """End a recording room: revoke guest and producer tokens."""
    from podcast_mcp.services.collaboration import ShareService

    ws = ProjectWorkspace.open(project_path)
    return to_json(ShareService(ws).revoke_room(session_id))


def register_core(mcp: MCPServer) -> None:
    """Local review mix freeze tools (FOSS core - no share minting)."""
    for fn in (
        accept_session_suggestion_tool,
        hear_session_suggestion_tool,
        publish_review_version_tool,
        list_review_versions_tool,
        list_session_suggestions_tool,
        list_session_takes_tool,
        select_session_take_tool,
        set_active_review_version_tool,
        skip_session_suggestion_tool,
    ):
        mcp.tool()(fn)


def update_listen_link_tool(
    project_path: str,
    token: str,
    version_id: str = "",
    public_base_url: str = "http://127.0.0.1:8765",
) -> str:
    """Repin an existing Deliver Listen link (*token*) to the current export (or *version_id*).

    At either agent review setting an assistant is refused (`actor_not_permitted`): the host uses Update link in Studio for the current export; a chosen *version_id* is the host's from the command line.
    """
    from podcast_mcp.services.collaboration import ShareService
    from podcast_mcp.services.jobs import current_job_manager

    ws = ProjectWorkspace.open(project_path)
    if must_ask(Effect.LINKS_PLAY):
        refuse_host_agent(
            "update_listen_link_tool",
            "ask the host to use Update link on the Listen link in Studio "
            "(Deliver, or the Invite sheet) for the current export; a chosen version_id is "
            "the host's from the command line",
        )
    jobs = current_job_manager()
    return to_json(
        ShareService(ws).update_listen_link(
            token,
            version_id=version_id or None,
            restorable_for=0.0,
            public_base_url=public_base_url,
            export_running=(None if jobs is None else jobs.export_running(ws)),
        )
    )


def set_review_share_paused_tool(
    project_path: str,
    token: str,
    paused: bool = True,
    public_base_url: str = "http://127.0.0.1:8765",
) -> str:
    """Pause or resume live updates for an unpinned live review link (*token*).

    paused: True to freeze the link on a snapshot while keeping comments live;
    False to resume live sync without rotating or revoking the link.
    A pause that cannot save audio the live link can build fails with share_pause_audio_unavailable
    and leaves the link as it was. With a recording missing or freed, the paused link has no saved
    proxy audio, so its web timeline does not play; a premix saved at pause is still served.
    """
    from podcast_mcp.services.collaboration import ShareService

    ws = ProjectWorkspace.open(project_path)
    return to_json(
        ShareService(ws).set_paused(token, paused=paused, public_base_url=public_base_url)
    )


def deliver_review_share_tool(
    project_path: str,
    role: str = "editor",
    public_base_url: str = "",
    lan_host: str = "",
    lan_port: int = 8765,
    tls: bool = True,
    with_mcp: bool = False,
    version_id: str = "",
    pin: bool = False,
    existing_token: str = "",
) -> str:
    """Deliver a verified role-scoped HTTPS review/editor link and QR code.

    Checks live reachability and reports relay capacity truthfully. Plain HTTP
    LAN links and links returning HTTP 503 never report ``ok=True``. Pass
    ``lan_host`` (with ``tls=True``) to launch an explicit host-authorized HTTPS
    LAN listener via the shared delegated-sharing policy (which honors active
    scoped host approvals or waits in Studio's Review Queue without rerunning).
    The host's approval of a held call only opens the listener, so call again for the
    link; the stdio server refuses that call while Studio serves this episode on a
    network address.
    """
    from podcast_mcp.services.collaboration import (
        ReviewShareDeliveryRequest,
        deliver_review_share,
    )

    ws = ProjectWorkspace.open(project_path)
    return to_json(
        deliver_review_share(
            ws,
            ReviewShareDeliveryRequest(
                role=role,
                public_base_url=public_base_url or None,
                lan_host=lan_host or None,
                lan_port=lan_port,
                tls=tls,
                with_mcp=with_mcp,
                review_version_id=version_id or None,
                pin=pin,
                existing_token=existing_token or None,
                surface="mcp",
            ),
        )
    )


def deliver_record_invite_tool(
    project_path: str,
    role: str = "guest",
    public_base_url: str = "",
    lan_host: str = "",
    lan_port: int = 8765,
    tls: bool = True,
    reuse_existing: bool = True,
    create_if_missing: bool = True,
    with_video: bool = False,
) -> str:
    """Deliver a verified HTTPS keyed recording-room invite (`#e2ee=...`) and QR code.

    Reuses the existing active working recording room by default without replacing it.
    When the room's invite is one a person made, you get your own link into that room.
    Obtains live E2EE media keys ephemerally from the active hosting browser without
    exposing private signing keys, persisting secrets, or sending keys to any relay.
    Refuses delegated assistants requesting ``role="producer"`` (host-only) and returns
    ``host_browser_keys_unavailable`` with no QR when no active hosting browser is open.
    ``lan_host`` launches an HTTPS LAN listener under the delegated-sharing policy. The
    host's approval of a held call only opens the listener, so call again for the invite;
    the stdio server refuses that call while Studio serves this episode on a network
    address.
    """
    from podcast_mcp.services.collaboration import (
        RecordInviteDeliveryRequest,
        deliver_record_invite,
    )

    ws = ProjectWorkspace.open(project_path)
    return to_json(
        deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                role=role,
                public_base_url=public_base_url or None,
                lan_host=lan_host or None,
                lan_port=lan_port,
                tls=tls,
                reuse_existing=reuse_existing,
                create_if_missing=create_if_missing,
                with_video=with_video,
                surface="mcp",
            ),
        )
    )


def register_share(mcp: MCPServer) -> None:
    """Share minting - registered only when the collaboration extension loads."""
    mcp.tool()(create_review_share_tool)
    mcp.tool()(deliver_review_share_tool)
    mcp.tool()(deliver_record_invite_tool)
    mcp.tool()(update_listen_link_tool)
    mcp.tool()(set_review_share_paused_tool)
    mcp.tool()(create_record_room_tool)
    mcp.tool()(revoke_record_room_tool)
    mcp.tool()(review_approval_status_tool)
    mcp.tool()(clear_review_approval_tool)
