"""CLI view and orchestration helpers for ``podcast relay`` commands."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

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
    BucketCorsResult,
    BucketLifecycleResult,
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

_LIFECYCLE_SUMMARY = (
    f"abort incomplete multipart uploads after {ABORT_MPU_DAYS} days, "
    f"expire {REC_UPLOADS_PREFIX} after {REC_UPLOADS_EXPIRE_DAYS} days"
)


@dataclass(frozen=True)
class RelayCliView:
    """Ordered output lines ``(text, err)``, optional JSON payload, and exit code."""

    lines: tuple[tuple[str, bool], ...] = ()
    json_payload: object | None = None
    exit_code: int = 0


def _err_view(message: str, code: int = 1) -> RelayCliView:
    return RelayCliView(lines=((message, True),), exit_code=code)


def _plural_other_rules(kept: int) -> str:
    return f"{kept} other rule{'s' if kept != 1 else ''} kept"


def _load_bucket_and_origin(
    config: Path | None, origin: str | None
) -> tuple[ObjectStoreConfig, str] | RelayCliView:
    """Load and validate object-store config and public share origin."""
    try:
        store = load_object_store_config(config)
        relay = load_relay_config(config)
    except RuntimeConfigError as exc:
        return _err_view(f"Invalid relay configuration: {exc}", 2)
    if store is None:
        return _err_view(
            "No object store is configured. Put an object_store section in relay.yaml "
            "(docs/host-online-relay.md, Object-store bucket setup).",
            2,
        )
    try:
        share_origin = normalize_exact_origin("origin", origin or relay.public_base_url)
    except RuntimeConfigError as exc:
        return _err_view(f"Invalid origin: {exc}", 2)
    if origin is None and is_loopback_host(urlparse(share_origin).hostname):
        return _err_view(
            f"public_base_url is {share_origin} (loopback), not a public share origin. Set "
            "public_base_url in relay.yaml or pass --origin https://your.share.domain.",
            2,
        )
    return store, share_origin


def _resolve_admin_credentials(
    config: Path | None,
    admin_config: Path | None,
    prompt_credentials: Callable[[], tuple[str, str] | None] | None = None,
) -> AdminCredentials | RelayCliView | None:
    try:
        creds = load_admin_credentials(path=admin_config, relay_config_path=config)
    except BucketSetupError as exc:
        return _err_view(str(exc), 2)
    if creds is not None or prompt_credentials is None:
        return creds
    entered = prompt_credentials()
    if entered is None:
        return None
    key_id, secret = entered
    return AdminCredentials(key_id, secret) if key_id and secret else None


def format_lifecycle_line(admin_client: object | None, store: ObjectStoreConfig) -> str:
    """Format the bucket lifecycle diagnostic line for ``bucket-check``."""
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


def format_checksum_line(store: ObjectStoreConfig) -> str:
    """Format the part checksum capability diagnostic line for ``bucket-check``."""
    try:
        return f"Part checksum: {part_checksum_support(store)}"
    except BucketSetupError as exc:
        return f"Part checksum: unknown ({exc})"


def _format_cors_setup_lines(result: BucketCorsResult) -> list[tuple[str, bool]]:
    others = _plural_other_rules(result.kept)
    if result.state == "already_set":
        lines: list[tuple[str, bool]] = [
            (f"Bucket {result.bucket} already allows {result.origin}. Nothing changed.", False)
        ]
        if result.missing_expose:
            lines.append(
                (
                    "Its rule does not expose "
                    + ", ".join(result.missing_expose)
                    + ", which the guest player reads for ranged media; it was left as is.",
                    True,
                )
            )
        return lines
    if result.state == "would_add":
        return [
            (
                f"Would add a CORS rule for {result.origin} to bucket {result.bucket} ({others}).",
                False,
            )
        ]
    return [
        (
            f"Added a CORS rule for {result.origin} to bucket {result.bucket} ({others}). "
            "Verified by reading it back.",
            False,
        )
    ]


def _format_lifecycle_setup_line(lifecycle: BucketLifecycleResult) -> tuple[str, bool]:
    kept = _plural_other_rules(lifecycle.kept)
    if lifecycle.state == "already_set":
        return (
            f"Bucket {lifecycle.bucket} already cleans up staged uploads. Nothing changed.",
            False,
        )
    if lifecycle.state == "would_add":
        return (
            f"Would add lifecycle rules to bucket {lifecycle.bucket} ({_LIFECYCLE_SUMMARY}; {kept}).",
            False,
        )
    return (
        f"Added lifecycle rules to bucket {lifecycle.bucket} ({_LIFECYCLE_SUMMARY}; {kept}). "
        "Verified by reading them back.",
        False,
    )


def _check_bucket(
    config: Path | None, origin: str | None, admin_config: Path | None
) -> RelayCliView:
    loaded = _load_bucket_and_origin(config, origin)
    if isinstance(loaded, RelayCliView):
        return loaded
    store, share_origin = loaded
    creds = _resolve_admin_credentials(config, admin_config)
    if isinstance(creds, RelayCliView):
        return creds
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
                return _err_view(f"Could not reach bucket {store.bucket}: {probe.detail}.")
            ok = probe.status == "ok"
            how = "a guest's request, origin only; use an admin key to check the whole rule"
            detail = probe.detail
    except BucketSetupError as exc:
        return _err_view(str(exc))
    extra = "\n".join((format_lifecycle_line(admin_client, store), format_checksum_line(store)))
    if ok:
        return RelayCliView(
            lines=(
                (f"Bucket {store.bucket} allows {share_origin} ({how}).", False),
                (extra, False),
            ),
        )
    suffix = f" ({detail})" if detail else ""
    failure = (
        f"Bucket {store.bucket} does not allow {share_origin}{suffix}.\n"
        "Fix it with: podcast relay bucket-setup\n\n" + cors_blocked_message(share_origin)
    )
    return RelayCliView(lines=((extra, False), (failure, True)), exit_code=1)


def _setup_bucket(
    config: Path | None,
    origin: str | None,
    admin_config: Path | None,
    *,
    dry_run: bool = False,
    prompt_credentials: Callable[[], tuple[str, str] | None] | None = None,
) -> RelayCliView:
    loaded = _load_bucket_and_origin(config, origin)
    if isinstance(loaded, RelayCliView):
        return loaded
    store, share_origin = loaded
    creds = _resolve_admin_credentials(config, admin_config, prompt_credentials=prompt_credentials)
    if isinstance(creds, RelayCliView):
        return creds
    if creds is None:
        return _err_view(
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
        return _err_view(str(exc))
    lines = _format_cors_setup_lines(result)
    try:
        lifecycle = setup_bucket_lifecycle(admin_client, store.bucket, dry_run=dry_run)
    except BucketSetupError as exc:
        lines.append((f"CORS is done, but the lifecycle rules were not: {exc}", True))
        return RelayCliView(lines=tuple(lines), exit_code=1)
    lines.append(_format_lifecycle_setup_line(lifecycle))
    return RelayCliView(lines=tuple(lines))


def _lookup_report(reference: str, *, store: Path | None = None) -> RelayCliView:
    store_dir = store or (
        Path(env_store) if (env_store := settings.text("PODCAST_REPORT_STORE")) else None
    )
    if store_dir is None:
        return _err_view("No report store configured. Pass --store or set PODCAST_REPORT_STORE.", 2)
    result = lookup_report_by_reference(store_dir, reference)
    outcome = result["outcome"]
    exit_code = 2 if outcome == "invalid_reference" else (0 if outcome == "found" else 1)
    return RelayCliView(
        lines=((format_report_lookup(result), False),),
        json_payload=result,
        exit_code=exit_code,
    )


class RelayCliService:
    """Service facade for ``podcast relay`` CLI commands."""

    @staticmethod
    def check_bucket(
        config: Path | None = None,
        origin: str | None = None,
        admin_config: Path | None = None,
    ) -> RelayCliView:
        """Check bucket CORS, lifecycle rules, and part checksum support."""
        return _check_bucket(config, origin, admin_config)

    @staticmethod
    def setup_bucket(
        config: Path | None = None,
        origin: str | None = None,
        admin_config: Path | None = None,
        *,
        dry_run: bool = False,
        prompt_credentials: Callable[[], tuple[str, str] | None] | None = None,
    ) -> RelayCliView:
        """Add missing bucket CORS and staged-upload lifecycle rules."""
        return _setup_bucket(
            config,
            origin,
            admin_config,
            dry_run=dry_run,
            prompt_credentials=prompt_credentials,
        )

    @staticmethod
    def lookup_report(reference: str, *, store: Path | None = None) -> RelayCliView:
        """Resolve an operator support reference in the relay diagnostics store."""
        return _lookup_report(reference, store=store)
