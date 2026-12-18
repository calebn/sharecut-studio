"""podcast relay - check and set up the object-store bucket that online sharing uses."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import typer

from podcast_mcp import settings
from podcast_mcp.config.runtime import (
    ObjectStoreConfig,
    RuntimeConfigError,
    is_loopback_host,
    load_object_store_config,
    load_relay_config,
    normalize_exact_origin,
)
from podcast_mcp.services.media import (
    ABORT_MPU_DAYS,
    EXPIRE_REC_UPLOADS_RULE_ID,
    REC_UPLOADS_EXPIRE_DAYS,
    REC_UPLOADS_PREFIX,
    AdminCredentials,
    BucketSetupError,
    admin_config_path,
    check_bucket_cors,
    check_bucket_lifecycle,
    cors_blocked_message,
    guest_check,
    load_admin_credentials,
    make_admin_client,
    part_checksum_support,
    setup_bucket_cors,
    setup_bucket_lifecycle,
)
from podcast_mcp.util.relay_protocol.report_lookup import (
    format_report_lookup,
    lookup_report_by_reference,
)

relay_app = typer.Typer(help="Check and set up the object-store bucket used for online sharing.")

_CONFIG = typer.Option(
    None,
    "--config",
    help="Relay config YAML path (default: ~/.config/podcast_mcp/relay.yaml).",
)
_ORIGIN = typer.Option(
    None,
    "--origin",
    help="Public share origin guests load the page from (default: public_base_url).",
)
_ADMIN_CONFIG = typer.Option(
    None,
    "--admin-config",
    help="Admin key YAML, used instead of the environment "
    "(default: the environment, then relay-admin.yaml next to relay.yaml, mode 0600).",
)


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


def _bucket_and_origin(config: Path | None, origin: str | None) -> tuple[ObjectStoreConfig, str]:
    try:
        store = load_object_store_config(config)
        relay = load_relay_config(config)
    except RuntimeConfigError as exc:
        raise _fail(f"Invalid relay configuration: {exc}", 2) from exc
    if store is None:
        raise _fail(
            "No object store is configured. Put an object_store section in relay.yaml "
            "(docs/host-online-relay.md, Object-store bucket setup).",
            2,
        )
    try:
        share_origin = normalize_exact_origin("origin", origin or relay.public_base_url)
    except RuntimeConfigError as exc:
        raise _fail(f"Invalid origin: {exc}", 2) from exc
    if origin is None and is_loopback_host(urlparse(share_origin).hostname):
        raise _fail(
            f"public_base_url is {share_origin} (loopback), not a public share origin. Set "
            "public_base_url in relay.yaml or pass --origin https://your.share.domain.",
            2,
        )
    return store, share_origin


def _interactive() -> bool:
    return sys.stdin.isatty()


def _admin_credentials(
    config: Path | None, admin_config: Path | None, *, prompt: bool
) -> AdminCredentials | None:
    try:
        creds = load_admin_credentials(path=admin_config, relay_config_path=config)
    except BucketSetupError as exc:
        raise _fail(str(exc), 2) from exc
    if creds is not None or not prompt or not _interactive():
        return creds
    typer.echo(
        "No admin key found. The upload key in relay.yaml cannot set bucket CORS; paste an "
        "admin key (it is used for this call only and not saved).",
        err=True,
    )
    key_id = typer.prompt("Admin access key id").strip()
    secret = typer.prompt("Admin secret access key", hide_input=True).strip()
    return AdminCredentials(key_id, secret) if key_id and secret else None


_LIFECYCLE_SUMMARY = (
    f"abort incomplete multipart uploads after {ABORT_MPU_DAYS} days, "
    f"expire {REC_UPLOADS_PREFIX} after {REC_UPLOADS_EXPIRE_DAYS} days"
)


def _lifecycle_line(admin_client: object | None, store: ObjectStoreConfig) -> str:
    if admin_client is None:
        return "Lifecycle: unknown (needs an admin key)."
    try:
        missing = check_bucket_lifecycle(admin_client, store.bucket)
    except BucketSetupError as exc:
        return f"Lifecycle: unknown ({exc})"
    if not missing:
        return f"Lifecycle: set ({_LIFECYCLE_SUMMARY})."
    if len(missing) == 2:
        which = "no cleanup rules for staged uploads"
    elif missing == [EXPIRE_REC_UPLOADS_RULE_ID]:
        which = f"no rule expiring {REC_UPLOADS_PREFIX}"
    else:
        which = "no rule aborting incomplete multipart uploads"
    return f"Lifecycle: {which}. Add it with: podcast relay bucket-setup"


def _checksum_line(store: ObjectStoreConfig) -> str:
    try:
        return f"Part checksum: {part_checksum_support(store)}"
    except BucketSetupError as exc:
        return f"Part checksum: unknown ({exc})"


@relay_app.command("bucket-check")
def bucket_check_cmd(
    config: Path | None = _CONFIG,
    origin: str | None = _ORIGIN,
    admin_config: Path | None = _ADMIN_CONFIG,
) -> None:
    """Report whether the bucket lets guests on the public origin read media.

    With an admin key (environment or relay-admin.yaml) this reads the bucket's CORS rules and
    lifecycle rules. Without one it asks the bucket the way a guest's browser does, using the
    upload key, and reports lifecycle as unknown. It also reports the per-part checksum the
    store supports for video uploads (sha256 or md5). Only CORS decides the exit code.
    """
    store, share_origin = _bucket_and_origin(config, origin)
    creds = _admin_credentials(config, admin_config, prompt=False)
    admin_client = None
    try:
        if creds is not None:
            admin_client = make_admin_client(store, creds)
        if admin_client is not None:
            ok = check_bucket_cors(admin_client, store.bucket, share_origin)
            how = "bucket CORS rules"
            detail = ""
        else:
            probe = guest_check(store, share_origin)
            if probe.status == "unknown":
                raise _fail(f"Could not reach bucket {store.bucket}: {probe.detail}.")
            ok = probe.status == "ok"
            how = "a guest's request, origin only; use an admin key to check the whole rule"
            detail = probe.detail
    except BucketSetupError as exc:
        raise _fail(str(exc)) from exc
    extra = [_lifecycle_line(admin_client, store), _checksum_line(store)]
    if ok:
        typer.echo(f"Bucket {store.bucket} allows {share_origin} ({how}).")
        typer.echo("\n".join(extra))
        return
    typer.echo("\n".join(extra))
    suffix = f" ({detail})" if detail else ""
    typer.echo(
        f"Bucket {store.bucket} does not allow {share_origin}{suffix}.\n"
        "Fix it with: podcast relay bucket-setup\n\n" + cors_blocked_message(share_origin),
        err=True,
    )
    raise typer.Exit(1)


@relay_app.command("bucket-setup")
def bucket_setup_cmd(
    config: Path | None = _CONFIG,
    origin: str | None = _ORIGIN,
    admin_config: Path | None = _ADMIN_CONFIG,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would change; do not write to the bucket."
    ),
) -> None:
    """Add the CORS rule and the upload cleanup rules to the bucket. Safe to run again.

    A bucket that already allows the public origin is left as it is, and any other rule on the
    bucket is kept. The lifecycle rules abort incomplete multipart uploads after 3 days and
    expire rec-uploads/ after 14 days; a rule that already does the same job is not duplicated.
    --dry-run covers both. Uses an admin key: PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID and
    PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY, or relay-admin.yaml next to relay.yaml
    (mode 0600), or a prompt when run in a terminal.
    """
    store, share_origin = _bucket_and_origin(config, origin)
    creds = _admin_credentials(config, admin_config, prompt=True)
    if creds is None:
        raise _fail(
            "No admin key. Set PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID and "
            "PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY, or create "
            f"{admin_config or admin_config_path(config)} (mode 0600) with access_key_id and "
            "secret_access_key. See docs/host-online-relay.md, Object-store bucket setup.",
            2,
        )
    try:
        admin_client = make_admin_client(store, creds)
        result = setup_bucket_cors(admin_client, store.bucket, share_origin, dry_run=dry_run)
    except BucketSetupError as exc:
        raise _fail(str(exc)) from exc
    others = f"{result.kept} other rule{'s' if result.kept != 1 else ''} kept"
    if result.state == "already_set":
        typer.echo(f"Bucket {result.bucket} already allows {result.origin}. Nothing changed.")
        if result.missing_expose:
            typer.echo(
                "Its rule does not expose "
                + ", ".join(result.missing_expose)
                + ", which the guest player reads for ranged media; it was left as is.",
                err=True,
            )
    elif result.state == "would_add":
        typer.echo(
            f"Would add a CORS rule for {result.origin} to bucket {result.bucket} ({others})."
        )
    else:
        typer.echo(
            f"Added a CORS rule for {result.origin} to bucket {result.bucket} ({others}). "
            "Verified by reading it back."
        )
    try:
        lifecycle = setup_bucket_lifecycle(admin_client, store.bucket, dry_run=dry_run)
    except BucketSetupError as exc:
        raise _fail(f"CORS is done, but the lifecycle rules were not: {exc}") from exc
    kept = f"{lifecycle.kept} other rule{'s' if lifecycle.kept != 1 else ''} kept"
    if lifecycle.state == "already_set":
        typer.echo(f"Bucket {lifecycle.bucket} already cleans up staged uploads. Nothing changed.")
    elif lifecycle.state == "would_add":
        typer.echo(
            f"Would add lifecycle rules to bucket {lifecycle.bucket} ({_LIFECYCLE_SUMMARY}; {kept})."
        )
    else:
        typer.echo(
            f"Added lifecycle rules to bucket {lifecycle.bucket} ({_LIFECYCLE_SUMMARY}; {kept}). "
            "Verified by reading them back."
        )


@relay_app.command("report-lookup")
def report_lookup_cmd(
    reference: str = typer.Argument(..., help="Support reference receipt (R-XXXX-XXXX)."),
    store: Path | None = typer.Option(
        None,
        "--store",
        help="Relay report store directory (default: PODCAST_REPORT_STORE).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the lookup result as JSON.",
    ),
) -> None:
    """Resolve an operator support reference in a relay diagnostics store."""
    store_dir = store or (
        Path(env_store) if (env_store := settings.text("PODCAST_REPORT_STORE")) else None
    )
    if store_dir is None:
        raise _fail(
            "No report store configured. Pass --store or set PODCAST_REPORT_STORE.",
            2,
        )
    result = lookup_report_by_reference(store_dir, reference)
    typer.echo(json.dumps(result) if json_output else format_report_lookup(result))
    outcome = result["outcome"]
    if outcome == "invalid_reference":
        raise typer.Exit(2)
    if outcome != "found":
        raise typer.Exit(1)
