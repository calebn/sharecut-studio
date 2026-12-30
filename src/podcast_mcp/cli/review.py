from __future__ import annotations

import json
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any

import typer
from typer.core import TyperCommand

from podcast_mcp.cli.cut_speech import (
    cli_actor,
    cli_override,
    override_audio_checks_option,
    require_cut_applied,
)
from podcast_mcp.cli.record import echo_live_keys_note, echo_stale_record_room
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CliShareCreateOutcome,
    CliShareCreateRequest,
    RecordStaleLinksError,
    ReviewService,
    ShareCliUsageError,
    ShareInviteNotFoundError,
    ShareService,
    create_cli_share,
    invite_share_acl,
    revoke_project_share,
    revoke_share_acl,
)
from podcast_mcp.util.coded_error import CodedError, describe_error

review_app = typer.Typer(
    help="Review mix versions and public review links (collaboration extension).",
)


@review_app.command("publish-version")
def review_publish_version_cmd(
    project: Path = typer.Option(..., "--project"),
    label: str = typer.Option(..., "--label"),
    prefer: str = typer.Option(
        "premix",
        "--prefer",
        help="Source mix: premix or mastered",
    ),
    no_activate: bool = typer.Option(
        False,
        "--no-activate",
        help="Do not set the new version as active",
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    try:
        ver = ReviewService(ws).publish(
            label=label,
            prefer=prefer,
            set_active=not no_activate,
        )
    except (ValueError, FileNotFoundError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(ver, indent=2))


@review_app.command("list-versions")
def review_list_versions_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    rows = ReviewService(ws).list_versions()
    typer.echo(json.dumps(rows, indent=2))


@review_app.command("session-suggestions")
def review_session_suggestions_cmd(
    project: Path = typer.Option(..., "--project"),
    status: str | None = typer.Option(
        None, "--status", help="Only suggestions that are pending, skipped or accepted"
    ),
) -> None:
    """List record sessions staged for an insert or replace target.

    Accept a session with accept-session-suggestion.
    """
    from podcast_mcp.services.document import SessionSuggestionService

    ws = ProjectWorkspace.open(project)
    try:
        rows = SessionSuggestionService(ws).list(status=status)
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(rows, indent=2))


@review_app.command("skip-session-suggestion")
def review_skip_session_suggestion_cmd(
    project: Path = typer.Option(..., "--project"),
    suggestion_id: str = typer.Option(..., "--id", help="Suggestion id from session-suggestions"),
) -> None:
    """Skip a pending staged session. Its recordings stay in the project."""
    from podcast_mcp.services.document_sync import submit_host_command_result

    try:
        row = submit_host_command_result(
            project,
            "SkipSessionSuggestion",
            {"suggestion_id": suggestion_id},
            client_id=cli_actor(),
        )
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(row, indent=2))


@review_app.command("session-takes")
def review_session_takes_cmd(
    project: Path = typer.Option(..., "--project"),
    suggestion_id: str = typer.Option(..., "--id", help="Suggestion id from session-suggestions"),
) -> None:
    """List the takes of a staged session: length, words, which is picked and which is default.

    The default is the take accept-session-suggestion places when --take is not given. A take
    accept would refuse shows the reason. Change the pick with select-session-take.
    """
    from podcast_mcp.services.document import SessionSuggestionService

    ws = ProjectWorkspace.open(project)
    try:
        result = SessionSuggestionService(ws).takes(suggestion_id)
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@review_app.command("select-session-take")
def review_select_session_take_cmd(
    project: Path = typer.Option(..., "--project"),
    suggestion_id: str = typer.Option(..., "--id", help="Suggestion id from session-suggestions"),
    take: int = typer.Option(..., "--take", help="Take index from session-takes"),
) -> None:
    """Pick the take a pending replace session will place (one undo step).

    Accept and the preview then use it unless they are given another --take. Refuses a session
    that is not pending, an insert, an unknown take, a take that did not record every track and
    a range that has changed.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    try:
        result = submit_host_command_result(
            project,
            "SelectSessionTake",
            {"suggestion_id": suggestion_id, "take_index": take},
            client_id=cli_actor(),
        )
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@review_app.command("accept-session-suggestion")
def review_accept_session_suggestion_cmd(
    project: Path = typer.Option(..., "--project"),
    suggestion_id: str = typer.Option(..., "--id", help="Suggestion id from session-suggestions"),
    take: int | None = typer.Option(
        None,
        "--take",
        help="Take index to place for a replace session (default: the selected or last take)",
    ),
    override_checks: bool = override_audio_checks_option(),
) -> None:
    """Place a pending session on the timeline in one undo step.

    An insert opens the session's length at its insert point on every dialogue track. A replace
    removes its range on every dialogue track, puts one take in its place and discards the
    other takes and the comments held on them (the result counts them; undo brings them back).
    If that also removes speech of a track the take did not record, nothing changes until you
    repeat with --override-audio-checks.
    """
    from podcast_mcp.services.document_sync import submit_host_command_result

    try:
        with cli_override(override_checks):
            result = require_cut_applied(
                lambda: submit_host_command_result(
                    project,
                    "AcceptSessionSuggestion",
                    {
                        "suggestion_id": suggestion_id,
                        "take_index": take,
                        "override_audio_checks": override_checks,
                    },
                    client_id=cli_actor(),
                ),
                what="this replace",
            )
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@review_app.command("preview-session-suggestion")
def review_preview_session_suggestion_cmd(
    project: Path = typer.Option(..., "--project"),
    suggestion_id: str = typer.Option(..., "--id", help="Suggestion id from session-suggestions"),
    take: int | None = typer.Option(
        None,
        "--take",
        help="Take index to hear for a replace session (default: the selected or last take)",
    ),
    mode: str = typer.Option("ab", "--mode", help="current | suggested | ab"),
    pad: float = typer.Option(
        1.5, "--pad", help="Seconds of audio around the change, 0 to 10 (pad_sec_invalid outside)"
    ),
    gap: float = typer.Option(
        0.4, "--gap", help="Silence between A and B, 0 to 5 (gap_sec_invalid outside)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Render the WAVs; do not play"),
    player: str | None = typer.Option(None, "--player", help="Override player binary"),
    rerender: bool = typer.Option(False, "--rerender", help="Render the windows again"),
) -> None:
    """Hear a pending session before accepting it: now (A), after accepting (B), or A then B.

    B is what accept-session-suggestion would give, for the same --take. Nothing in the project
    changes, and a replace that would remove another track's speech still plays.
    """
    from podcast_mcp.services.document import SessionSuggestionService
    from podcast_mcp.services.media import restore_freed

    restore_freed(ws := ProjectWorkspace.open(project))
    try:
        result = SessionSuggestionService(ws).preview(
            suggestion_id,
            mode=mode,
            take_index=take,
            pad_sec=pad,
            gap_sec=gap,
            rerender=rerender,
            dry_run=dry_run,
            player=player,
        )
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result.model_dump(), indent=2))


@review_app.command("set-active")
def review_set_active_cmd(
    project: Path = typer.Option(..., "--project"),
    version_id: str | None = typer.Option(
        None,
        "--id",
        help="Version id; omit with --clear to unset active",
    ),
    clear: bool = typer.Option(False, "--clear", help="Clear active version"),
) -> None:
    if clear:
        version_id = None
    elif not version_id:
        typer.echo("pass --id or --clear", err=True)
        raise typer.Exit(1)
    ws = ProjectWorkspace.open(project)
    try:
        result = ReviewService(ws).set_active(version_id)
    except KeyError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


_mcp_profile_ctx: ContextVar[str | None] = ContextVar("cli_review_mcp_profile", default=None)
_listen_ctx: ContextVar[bool] = ContextVar("cli_review_listen", default=False)

_extra_profile_app = typer.Typer()


@_extra_profile_app.command()
def _mcp_profile_opt_spec(
    mcp_profile: str | None = typer.Option(
        None,
        "--mcp-profile",
        help="Scope the remote MCP URL to a named profile (edit, transcript, review, pipeline, full)",
    ),
    listen: bool = typer.Option(
        False,
        "--listen",
        help="Mint the tracked Deliver Listen link pinned to the current mastered export",
    ),
) -> None:
    pass


_EXTRA_SHARE_PARAMS = typer.main.get_command(_extra_profile_app).params


class _ReviewShareCommand(TyperCommand):
    """Attach ``--mcp-profile`` and ``--listen`` while staying within the parameter cap."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.params.extend(_EXTRA_SHARE_PARAMS)

    def invoke(self, ctx: Any) -> Any:
        profile_token = _mcp_profile_ctx.set(ctx.params.pop("mcp_profile", None))
        listen_token = _listen_ctx.set(bool(ctx.params.pop("listen", False)))
        try:
            return super().invoke(ctx)
        finally:
            _listen_ctx.reset(listen_token)
            _mcp_profile_ctx.reset(profile_token)


def _print_share_create_outcome(outcome: CliShareCreateOutcome) -> None:
    if outcome.kind == "record_token":
        typer.echo(json.dumps(outcome.row, indent=2))
        echo_live_keys_note({})
        typer.echo(f"\nShare URL: {outcome.row['url']}", err=True)
        _echo_expiry(outcome.row)
        return
    if outcome.kind == "record_room":
        room = outcome.room
        typer.echo(json.dumps(room, indent=2))
        if room.get("warning"):
            hint = " Add --land-first to save first." if room.get("land_first_possible") else ""
            typer.echo(f"\nWarning: {room['warning']}{hint}", err=True)
        warned: set[str] = set()
        for warning in [
            *(room["guest"].get("warnings") or []),
            *(room["producer"].get("warnings") or []),
        ]:
            if warning["code"] not in warned:
                warned.add(warning["code"])
                typer.echo(f"\nWarning: {warning.get('message') or warning['code']}", err=True)
        echo_live_keys_note(room)
        typer.echo(f"\nGuest URL: {room['guest']['url']}", err=True)
        typer.echo(
            f"Producer URL: {room['producer']['url']} "
            "(intended silent monitor; not recorded — keep private)",
            err=True,
        )
        _echo_expiry(room["guest"])
        return
    typer.echo(json.dumps(outcome.payload, indent=2))
    _print_review_share_notes(outcome.payload)


def _echo_expiry(row: Mapping[str, Any]) -> None:
    """Say when the link ends in local time; the JSON above has it in UTC."""
    if row.get("expires_at"):
        ends = datetime.fromisoformat(str(row["expires_at"])).astimezone()
        typer.echo(f"Stops working: {ends:%Y-%m-%d %H:%M} (UTC{ends:%z})", err=True)


def _print_review_share_notes(row: Mapping[str, Any]) -> None:
    for warning in row.get("warnings") or []:
        typer.echo(f"\nWarning: {warning.get('message') or warning['code']}", err=True)
    typer.echo(f"\nShare URL: {row.get('link_hidden') or row['url']}", err=True)
    _echo_expiry(row)
    if row.get("follow_latest"):
        typer.echo(
            "Follows the latest published version (--pin or --version freezes a link).",
            err=True,
        )
    else:
        typer.echo(
            f"Frozen on {row.get('review_version_label') or row['review_version_id']}.", err=True
        )
    if row.get("mcp_url"):
        typer.echo(f"MCP URL: {row['mcp_url']}", err=True)
        if row.get("general_access") == "restricted" or row.get("require_sign_in"):
            typer.echo(
                "Restricted/sign-in share: agents need a user-bound Bearer "
                "(POST /auth/agent-credential after sign-in); coolname alone is not enough.",
                err=True,
            )
        else:
            typer.echo(
                "Cursor remote MCP: set url to the MCP URL above (host: podcast tunnel).",
                err=True,
            )
            typer.echo(
                "Claude.ai custom connector: paste the MCP URL "
                "(/mcp/<token>/mcp), leave OAuth Client ID blank (authless). "
                "Do not use the Share URL with /mcp appended - prefer the MCP URL "
                "(/r/<token>/mcp is also accepted as an alias).",
                err=True,
            )


def review_share_cmd(
    project: Path = typer.Option(..., "--project"),
    version: str | None = typer.Option(
        None,
        "--version",
        help=(
            "Review mix version id to freeze the link on. Without it a review link "
            "follows the latest published version"
        ),
    ),
    pin: bool = typer.Option(
        False,
        "--pin",
        help="Freeze the link on the active version (or --version) instead of following the latest",
    ),
    base_url: str = typer.Option(
        "http://127.0.0.1:8765",
        "--base-url",
        help="Public origin for the printed share URL",
    ),
    kind: str = typer.Option(
        "review",
        "--kind",
        help="review, listen (tracked Deliver Listen link), or record (studio room)",
    ),
    session_id: str | None = typer.Option(
        None,
        "--session-id",
        help="Record room id (re-invite an extra guest or producer token)",
    ),
    expires_at: str | None = typer.Option(
        None,
        "--expires-at",
        help=(
            "When the minted link(s) stop working: a date (through the end of that day) or an "
            "ISO 8601 time, in this computer's time zone unless it names one; without it they "
            "never expire"
        ),
    ),
    role: str | None = typer.Option(
        None,
        "--role",
        help=(
            "review: viewer (view, play), commenter (default; also comment and "
            "suggest edits), or editor (also edit and approve suggestions); "
            "record: guest|producer (only with --session-id)"
        ),
    ),
    with_mcp: bool = typer.Option(
        False,
        "--with-mcp/--no-with-mcp",
        help="Also mint an MCP URL with this link's permissions",
    ),
    general_access: str = typer.Option(
        "link",
        "--general-access",
        help="link (Anyone with the link) or restricted (ACL + sign-in)",
    ),
    require_sign_in: bool = typer.Option(
        False,
        "--require-sign-in/--no-require-sign-in",
        help="Force sign-in even on link shares (high-sensitivity)",
    ),
    invite: list[str] | None = typer.Option(
        None,
        "--invite",
        help="Invite email(s) onto the ACL (useful with --general-access restricted)",
    ),
    target: str | None = typer.Option(
        None,
        "--target",
        help=(
            "record: where the session lands: end (default), start, or a JSON object for "
            'insert {"kind":"insert","at_sec":12.5} or replace '
            '{"kind":"replace","from_sec":12.5,"to_sec":20,"track_ids":["p_host"]}'
        ),
    ),
    land_first: bool = typer.Option(
        False,
        "--land-first",
        help=(
            "record: save the current room's stopped take to the episode, then mint the new "
            "room. Without it a new room still starts, and warns when it knows of unsaved takes"
        ),
    ),
) -> None:
    """Create a review link (Anyone with the link; login-free by default)."""
    request = CliShareCreateRequest(
        project=project,
        base_url=base_url,
        kind=kind,
        listen=_listen_ctx.get(),
        pin=pin,
        version=version,
        session_id=session_id,
        expires_at=expires_at,
        role=role,
        with_mcp=with_mcp,
        mcp_profile=_mcp_profile_ctx.get(),
        general_access=general_access,
        require_sign_in=require_sign_in,
        invite=invite or (),
        target=target,
        land_first=land_first,
    )
    try:
        outcome = create_cli_share(request)
    except ShareCliUsageError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except RecordStaleLinksError as exc:
        echo_stale_record_room(exc)
        raise typer.Exit(1) from None
    except (KeyError, ValueError, CodedError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    _print_share_create_outcome(outcome)


def review_list_shares_cmd(
    project: Path = typer.Option(..., "--project"),
    tracked: bool | None = typer.Option(
        None,
        "--tracked/--no-tracked",
        help="Filter to tracked Deliver Listen links (or non-tracked links)",
    ),
    older: bool | None = typer.Option(
        None,
        "--older/--no-older",
        help="Filter to tracked Deliver Listen links older than the current export",
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    if tracked is None and older is None:
        typer.echo(json.dumps(ShareService(ws).list(), indent=2))
        return
    typer.echo(json.dumps(ShareService(ws).list_presented(tracked=tracked, older=older), indent=2))


def review_update_listen_link_cmd(
    project: Path = typer.Option(..., "--project"),
    token: str = typer.Option(..., "--token"),
    version: str | None = typer.Option(
        None,
        "--version",
        "--version-id",
        help="Optional review version id to repin to (e.g., previous_version_id to undo)",
    ),
    base_url: str = typer.Option(
        "http://127.0.0.1:8765", "--base-url", help="Public origin for the printed share URL"
    ),
) -> None:
    """Repin an existing Deliver Listen link to the current export (or ``--version``)."""
    ws = ProjectWorkspace.open(project)
    try:
        result = ShareService(ws).update_listen_link(
            token, version_id=version, restorable_for=0.0, public_base_url=base_url
        )
    except (KeyError, ValueError, CodedError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


def review_invite_share_cmd(
    token: str = typer.Option(..., "--token"),
    email: str = typer.Option(..., "--email"),
    role: str = typer.Option(
        "commenter",
        "--role",
        help="ACL role label: viewer, commenter, or editor",
    ),
) -> None:
    """Add an email to a Restricted share ACL (does not rotate the coolname)."""
    try:
        invited = invite_share_acl(token, email=email, role=role)
    except CodedError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(invited, indent=2))


def review_revoke_invite_cmd(
    token: str = typer.Option(..., "--token"),
    email: str = typer.Option(..., "--email"),
) -> None:
    """Remove a person from a share ACL without rotating the coolname."""
    try:
        result = revoke_share_acl(token, email=email)
    except ShareInviteNotFoundError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


def review_revoke_share_cmd(
    project: Path = typer.Option(..., "--project"),
    token: str | None = typer.Option(None, "--token"),
    session_id: str | None = typer.Option(
        None,
        "--session-id",
        help="Revoke every token in a record room",
    ),
) -> None:
    try:
        result = revoke_project_share(project, token=token, session_id=session_id)
    except ShareCliUsageError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except KeyError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


def review_backup_registry_cmd(
    dest: Path | None = typer.Option(
        None,
        "--dest",
        help="New backup file in an existing trusted private directory (default: timestamp + random suffix)",
    ),
) -> None:
    """Create a new private standalone registry backup; existing destinations are refused."""
    from podcast_mcp.services.collaboration import (
        backup_share_registry,
        default_share_registry_db_path,
    )

    src = default_share_registry_db_path()
    try:
        out = backup_share_registry(dest)
    except CodedError:
        raise
    except OSError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps({"source": str(src), "backup": str(out)}, indent=2))


def review_deliver_cmd(
    project: Path = typer.Option(..., "--project"),
    role: str = typer.Option(
        "editor",
        "--role",
        help="Review link role: viewer, commenter, or editor (default: editor)",
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help="Explicit HTTPS public origin (defaults to configured relay origin)",
    ),
    lan_host: str | None = typer.Option(
        None,
        "--lan-host",
        help="Explicit LAN IP/host to launch Studio on for direct HTTPS delivery",
    ),
    lan_port: int = typer.Option(8765, "--lan-port", help="Port for explicit HTTPS LAN launch"),
    tls: bool = typer.Option(
        True,
        "--tls/--no-tls",
        help="Use local HTTPS certificate for --lan-host (required for iPhone Safari playback)",
    ),
    with_mcp: bool = typer.Option(
        False,
        "--with-mcp/--no-with-mcp",
        help="Also mint an MCP URL with this link's permissions",
    ),
    version: str | None = typer.Option(
        None,
        "--version",
        help="Review mix version id to freeze the link on",
    ),
    pin: bool = typer.Option(False, "--pin", help="Freeze the link on the active version"),
    existing_token: str | None = typer.Option(
        None,
        "--existing-token",
        help="Verify and generate a QR code for an existing review share token",
    ),
) -> None:
    """Deliver a verified role-scoped HTTPS editor link + QR code with truthful reachability."""
    from podcast_mcp.services.collaboration import (
        ReviewShareDeliveryRequest,
        deliver_review_share,
    )

    try:
        ws = ProjectWorkspace.open(project)
        result = deliver_review_share(
            ws,
            ReviewShareDeliveryRequest(
                role=role,
                public_base_url=base_url,
                lan_host=lan_host,
                lan_port=lan_port,
                tls=tls,
                with_mcp=with_mcp,
                review_version_id=version,
                pin=pin,
                existing_token=existing_token,
                surface="cli",
            ),
        )
    except (KeyError, ValueError, CodedError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))
    if result.get("qr_text"):
        typer.echo(f"\nShare URL ({result['role']}): {result['url']}", err=True)
        typer.echo(f"\n{result['qr_text']}", err=True)
    else:
        typer.echo(
            f"\nDelivery not ready ({result['code']}): {result.get('error') or ''}", err=True
        )
        typer.echo(f"Relay capacity: {result['relay_capacity']['summary']}", err=True)
        if result.get("hint"):
            typer.echo(f"Hint: {result['hint']}", err=True)
    raise typer.Exit(0 if result["ok"] else 1)


_SHARE_HELP = (
    "Create a review, listen or record link. One a coding agent makes has the agent's limits for anyone who holds "
    "it; make it in Studio for someone who must approve, export or edit freely."
)


def register_share_cli(review_typer: typer.Typer | None = None) -> None:
    """Mount share mint/ACL commands (collaboration / ``share.cli`` only)."""
    from podcast_mcp.cli.review_deliver_record import review_deliver_record_cmd
    from podcast_mcp.cli.review_pause import review_pause_share_cmd

    app = review_typer if review_typer is not None else review_app
    existing = {command.name for command in app.registered_commands}
    commands = (
        ("share", review_share_cmd),
        ("deliver", review_deliver_cmd),
        ("deliver-record", review_deliver_record_cmd),
        ("list-shares", review_list_shares_cmd),
        ("update-listen-link", review_update_listen_link_cmd),
        ("pause-share", review_pause_share_cmd),
        ("invite-share", review_invite_share_cmd),
        ("revoke-invite", review_revoke_invite_cmd),
        ("revoke-share", review_revoke_share_cmd),
        ("backup-registry", review_backup_registry_cmd),
    )
    for name, callback in commands:
        if name not in existing:
            if name == "share":
                app.command(name, cls=_ReviewShareCommand, help=_SHARE_HELP)(callback)
            else:
                app.command(name)(callback)
    if "approval" not in {group.name for group in app.registered_groups}:
        from podcast_mcp.cli.review_approval import approval_app

        app.add_typer(approval_app, name="approval")


def register_share_cli_on_host(typer_root: object) -> None:
    """Mount share commands on the review group owned by ``typer_root``."""
    for group in getattr(typer_root, "registered_groups", ()):
        if group.name == "review" and group.typer_instance is not None:
            register_share_cli(group.typer_instance)
            return
    raise RuntimeError("host Typer app must register the review command group first")
