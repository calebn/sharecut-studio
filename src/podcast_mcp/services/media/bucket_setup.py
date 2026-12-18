"""Set and check the object-store bucket's CORS rule and lifecycle rules from the terminal (#1760).

The upload key in ``relay.yaml`` reads and writes objects only, so it cannot read or set bucket
CORS. ``podcast relay bucket-setup`` uses a separate admin credential for that one call: from the
environment, from ``relay-admin.yaml`` next to ``relay.yaml`` (mode 0600), or typed at a prompt.
The admin credential never reaches the runtime upload config.

Setting the rule is idempotent and only ever adds: a bucket that already allows the relay origin
is left untouched, and any other rule on the bucket is kept as it is.

Lifecycle rules follow the same contract. Two rules, both filtered to ``rec-uploads/``, abort
incomplete multipart uploads after 3 days and expire staged objects after 14 days. A lifecycle
PUT replaces the whole configuration, so every existing rule is sent back unchanged.
"""

from __future__ import annotations

import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal

from podcast_mcp import settings
from podcast_mcp.config.runtime import (
    RELAY_ADMIN_FILENAME,
    ObjectStoreConfig,
    default_relay_config_path,
)
from podcast_mcp.services.media.object_store_cors import (
    CorsProbe,
    Fetcher,
    cors_rule,
    probe_guest_cors,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.object_store import PartChecksumMode, s3_client_config

ADMIN_ID_ENV = "PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID"
ADMIN_SECRET_ENV = "PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY"
ADMIN_FILENAME = RELAY_ADMIN_FILENAME
_ADMIN_YAML_KEYS = frozenset({"access_key_id", "secret_access_key"})

_NEEDED_METHODS = frozenset({"GET", "HEAD", "PUT"})
_NEEDED_EXPOSE = frozenset({"content-range", "content-length", "accept-ranges"})
_PROBE_KEY = "review/.cors-probe"

REC_UPLOADS_PREFIX = "rec-uploads/"
ABORT_MPU_DAYS = 3
REC_UPLOADS_EXPIRE_DAYS = 14
ABORT_MPU_RULE_ID = "sharecut-abort-incomplete-mpu"
EXPIRE_REC_UPLOADS_RULE_ID = "sharecut-expire-rec-uploads"


class BucketSetupError(RuntimeError):
    """The bucket could not be read or changed; the message says what to do next."""


@dataclass(frozen=True)
class AdminCredentials:
    """An object-store key that may read and set bucket CORS (not the upload key)."""

    access_key_id: str
    secret_access_key: str = field(repr=False)


@dataclass(frozen=True)
class CorsPlan:
    """What ``bucket-setup`` would write: the full rule list, and whether it differs."""

    rules: list[dict[str, Any]]
    kept: int
    changed: bool


@dataclass(frozen=True)
class BucketCorsResult:
    bucket: str
    origin: str
    state: Literal["already_set", "added", "would_add"]
    kept: int
    missing_expose: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LifecyclePlan:
    """What ``bucket-setup`` would write: every rule to send, ours to add, foreign rules kept."""

    rules: list[dict[str, Any]]
    kept: int
    added_ids: list[str]

    @property
    def changed(self) -> bool:
        return bool(self.added_ids)


@dataclass(frozen=True)
class BucketLifecycleResult:
    bucket: str
    state: Literal["already_set", "added", "would_add"]
    kept: int
    added_ids: list[str] = field(default_factory=list)


def admin_config_path(relay_config_path: Path | None = None) -> Path:
    """``relay-admin.yaml`` lives next to ``relay.yaml`` and is never read by the GUI."""
    return (relay_config_path or default_relay_config_path()).with_name(ADMIN_FILENAME)


def load_admin_credentials(
    *,
    environ: Mapping[str, str] | None = None,
    path: Path | None = None,
    relay_config_path: Path | None = None,
) -> AdminCredentials | None:
    """Admin credentials from the environment, else ``relay-admin.yaml``; ``None`` if neither."""
    if path is not None:  # an explicit file beats the environment
        if not path.is_file():
            raise BucketSetupError(f"{path} does not exist")
        return _read_admin_file(path)
    env = settings.environ() if environ is None else environ
    key_id = env.get(ADMIN_ID_ENV, "").strip()
    secret = env.get(ADMIN_SECRET_ENV, "").strip()
    if key_id or secret:
        if not (key_id and secret):
            raise BucketSetupError(f"Set both {ADMIN_ID_ENV} and {ADMIN_SECRET_ENV}, or neither.")
        return AdminCredentials(key_id, secret)
    file_path = admin_config_path(relay_config_path)
    if not file_path.is_file():
        return None
    return _read_admin_file(file_path)


def _read_admin_file(path: Path) -> AdminCredentials:
    if host_platform.current().is_posix and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise BucketSetupError(f"{path} is readable by other users. Run: chmod 600 {path}")
    import yaml

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise BucketSetupError(f"Could not read {path}: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise BucketSetupError(f"{path} must be a YAML mapping")
    for key in raw:
        if key not in _ADMIN_YAML_KEYS:
            raise BucketSetupError(f"{path}: unknown key {key!r}")
    key_id = str(raw.get("access_key_id") or "").strip()
    secret = str(raw.get("secret_access_key") or "").strip()
    if not (key_id and secret):
        raise BucketSetupError(f"{path} needs access_key_id and secret_access_key")
    return AdminCredentials(key_id, secret)


def _origin_allowed(rule: Mapping[str, Any], origin: str) -> bool:
    for allowed in rule.get("AllowedOrigins") or []:
        if allowed == origin or (("*" in allowed) and fnmatchcase(origin, allowed)):
            return True
    return False


def rule_covers(rule: Mapping[str, Any], origin: str) -> bool:
    """Whether one bucket rule already lets guests on ``origin`` read ranged media and upload."""
    if not _origin_allowed(rule, origin):
        return False
    methods = {str(m).upper() for m in rule.get("AllowedMethods") or []}
    headers = {str(h).lower() for h in rule.get("AllowedHeaders") or []}
    return methods >= _NEEDED_METHODS and ("*" in headers or {"range", "content-type"} <= headers)


def cors_covers(rules: list[dict[str, Any]] | None, origin: str) -> bool:
    """Whether any rule lets ``origin`` GET and HEAD with a ``Range`` header.

    S3 takes the first rule that matches origin, method and headers together.
    """
    return any(rule_covers(rule, origin) for rule in rules or [])


def missing_expose_headers(rules: list[dict[str, Any]] | None, origin: str) -> list[str]:
    """Range headers the covering rule does not expose; reported, never rewritten."""
    for rule in rules or []:
        if rule_covers(rule, origin):
            have = {str(h).lower() for h in rule.get("ExposeHeaders") or []}
            return sorted(_NEEDED_EXPOSE - have)
    return []


def plan_cors(existing: list[dict[str, Any]] | None, origin: str) -> CorsPlan:
    """Keep every existing rule; put ours first only if no rule serves ``origin`` yet."""
    current = list(existing or [])
    if cors_covers(current, origin):
        return CorsPlan(current, len(current), False)
    return CorsPlan([*cors_rule(origin), *current], len(current), True)


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or "")
    return ""


def _denied(bucket: str, action: str, exc: Exception) -> BucketSetupError:
    return BucketSetupError(
        f"The key was refused {action} on bucket {bucket}. The upload key in relay.yaml cannot "
        f"do this; use an admin key ({ADMIN_FILENAME} or {ADMIN_ID_ENV}). "
        f"See docs/host-online-relay.md, Object-store bucket setup. ({_error_code(exc)})"
    )


def read_bucket_cors(client: Any, bucket: str) -> list[dict[str, Any]] | None:
    """The bucket's CORS rules, or ``None`` when it has none."""
    try:
        return list(client.get_bucket_cors(Bucket=bucket).get("CORSRules") or [])
    except Exception as exc:
        code = _error_code(exc)
        if code in {"NoSuchCORSConfiguration", "NoSuchCORS"}:
            return None
        if code in {"AccessDenied", "403", "Forbidden"}:
            raise _denied(bucket, "reading CORS", exc) from exc
        raise BucketSetupError(f"Could not read CORS on bucket {bucket}: {exc}") from exc


def make_admin_client(cfg: ObjectStoreConfig, creds: AdminCredentials) -> Any:
    try:
        import boto3
    except ImportError as exc:
        raise BucketSetupError(
            "boto3 is required; install with: pip install 'podcast-mcp[object-store]'"
        ) from exc
    return boto3.client(
        "s3",
        endpoint_url=cfg.endpoint_url,
        region_name=cfg.region,
        aws_access_key_id=creds.access_key_id,
        aws_secret_access_key=creds.secret_access_key,
        config=s3_client_config(),
    )


def setup_bucket_cors(
    client: Any, bucket: str, origin: str, *, dry_run: bool = False
) -> BucketCorsResult:
    """Make the bucket allow ``origin``; change nothing if it already does."""
    plan = plan_cors(read_bucket_cors(client, bucket), origin)
    if not plan.changed:
        return BucketCorsResult(
            bucket, origin, "already_set", plan.kept, missing_expose_headers(plan.rules, origin)
        )
    if dry_run:
        return BucketCorsResult(bucket, origin, "would_add", plan.kept)
    try:
        client.put_bucket_cors(Bucket=bucket, CORSConfiguration={"CORSRules": plan.rules})
    except Exception as exc:
        if _error_code(exc) in {"AccessDenied", "403", "Forbidden"}:
            raise _denied(bucket, "setting CORS", exc) from exc
        raise BucketSetupError(f"Could not set CORS on bucket {bucket}: {exc}") from exc
    if not cors_covers(read_bucket_cors(client, bucket), origin):
        raise BucketSetupError(
            f"Set CORS on bucket {bucket}, but reading it back does not show a rule for {origin}."
        )
    return BucketCorsResult(bucket, origin, "added", plan.kept)


def check_bucket_cors(client: Any, bucket: str, origin: str) -> bool:
    """Authoritative check with an admin key: does the bucket's own rule serve ``origin``?"""
    return cors_covers(read_bucket_cors(client, bucket), origin)


def our_lifecycle_rules() -> list[dict[str, Any]]:
    """The two rules ``bucket-setup`` owns, always with ``Filter`` (R2 rejects a bare ``Prefix``)."""
    return [
        {
            "ID": ABORT_MPU_RULE_ID,
            "Status": "Enabled",
            "Filter": {"Prefix": REC_UPLOADS_PREFIX},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": ABORT_MPU_DAYS},
        },
        {
            "ID": EXPIRE_REC_UPLOADS_RULE_ID,
            "Status": "Enabled",
            "Filter": {"Prefix": REC_UPLOADS_PREFIX},
            "Expiration": {"Days": REC_UPLOADS_EXPIRE_DAYS},
        },
    ]


def _rule_prefix(rule: Mapping[str, Any]) -> str | None:
    """The plain prefix a rule is limited to, or ``None`` when tags or sizes also limit it."""
    rule_filter = rule.get("Filter")
    if not rule_filter:
        return str(rule.get("Prefix") or "")
    if set(rule_filter) <= {"Prefix"}:
        return str(rule_filter.get("Prefix") or "")
    return None


def _action_days(rule: Mapping[str, Any], rule_id: str) -> int | None:
    if rule_id == ABORT_MPU_RULE_ID:
        value = (rule.get("AbortIncompleteMultipartUpload") or {}).get("DaysAfterInitiation")
    else:
        value = (rule.get("Expiration") or {}).get("Days")
    return int(value) if value is not None else None


def lifecycle_covers(rules: list[dict[str, Any]] | None, rule_id: str) -> bool:
    """Whether an enabled rule already does this rule's job for ``rec-uploads/`` as fast or faster."""
    ours = next(r for r in our_lifecycle_rules() if r["ID"] == rule_id)
    limit = _action_days(ours, rule_id)
    for rule in rules or []:
        prefix = _rule_prefix(rule)
        days = _action_days(rule, rule_id)
        if (
            rule.get("Status") == "Enabled"
            and prefix is not None
            and REC_UPLOADS_PREFIX.startswith(prefix)
            and days is not None
            and limit is not None
            and 0 < days <= limit
        ):
            return True
    return False


def plan_lifecycle(existing: list[dict[str, Any]] | None) -> LifecyclePlan:
    """Keep every existing rule verbatim; add or repair only our own rules by ID."""
    current = list(existing or [])
    rules = list(current)
    added: list[str] = []
    for ours in our_lifecycle_rules():
        rule_id = str(ours["ID"])
        if lifecycle_covers(current, rule_id):
            continue
        added.append(rule_id)
        slot = next((i for i, r in enumerate(rules) if r.get("ID") == rule_id), None)
        if slot is None:
            rules.append(ours)
        else:
            rules[slot] = ours
    foreign = [
        r for r in current if r.get("ID") not in {ours["ID"] for ours in our_lifecycle_rules()}
    ]
    return LifecyclePlan(rules, len(foreign), added)


def read_bucket_lifecycle(client: Any, bucket: str) -> list[dict[str, Any]] | None:
    """The bucket's lifecycle rules, or ``None`` when it has none."""
    try:
        return list(client.get_bucket_lifecycle_configuration(Bucket=bucket).get("Rules") or [])
    except Exception as exc:
        code = _error_code(exc)
        if code in {"NoSuchLifecycleConfiguration", "NoSuchLifecycle"}:
            return None
        if code in {"AccessDenied", "403", "Forbidden"}:
            raise _denied(bucket, "reading lifecycle rules", exc) from exc
        raise BucketSetupError(f"Could not read lifecycle rules on bucket {bucket}: {exc}") from exc


def setup_bucket_lifecycle(
    client: Any, bucket: str, *, dry_run: bool = False
) -> BucketLifecycleResult:
    """Make the bucket clean up staged uploads; change nothing if it already does."""
    plan = plan_lifecycle(read_bucket_lifecycle(client, bucket))
    if not plan.changed:
        return BucketLifecycleResult(bucket, "already_set", plan.kept)
    if dry_run:
        return BucketLifecycleResult(bucket, "would_add", plan.kept, plan.added_ids)
    try:
        client.put_bucket_lifecycle_configuration(
            Bucket=bucket, LifecycleConfiguration={"Rules": plan.rules}
        )
    except Exception as exc:
        if _error_code(exc) in {"AccessDenied", "403", "Forbidden"}:
            raise _denied(bucket, "setting lifecycle rules", exc) from exc
        raise BucketSetupError(f"Could not set lifecycle rules on bucket {bucket}: {exc}") from exc
    if check_bucket_lifecycle(client, bucket):
        raise BucketSetupError(
            f"Set lifecycle rules on bucket {bucket}, but reading them back does not show them."
        )
    return BucketLifecycleResult(bucket, "added", plan.kept, plan.added_ids)


def check_bucket_lifecycle(client: Any, bucket: str) -> list[str]:
    """IDs of our rules the bucket still lacks, judged by action and prefix, not by shape."""
    return plan_lifecycle(read_bucket_lifecycle(client, bucket)).added_ids


def part_checksum_support(cfg: ObjectStoreConfig) -> PartChecksumMode:
    """Whether the store echoes a per-part SHA-256, probed with the upload key alone."""
    from podcast_mcp.util.object_store import ObjectStoreClient

    try:
        return ObjectStoreClient(cfg).probe_part_checksum_mode()
    except RuntimeError as exc:
        raise BucketSetupError(str(exc)) from exc


def guest_check(
    cfg: ObjectStoreConfig,
    origin: str,
    *,
    presign: Any = None,
    fetch: Fetcher | None = None,
) -> CorsProbe:
    """Check with the upload key alone: ask the store the way a guest's browser does."""
    if presign is None:
        from podcast_mcp.util.object_store import ObjectStoreClient

        try:
            presign = ObjectStoreClient(cfg).presigned_get_url
        except RuntimeError as exc:
            raise BucketSetupError(str(exc)) from exc
    return probe_guest_cors(presign(_PROBE_KEY, expires_in=60), origin, fetch=fetch)


__all__ = [
    "ABORT_MPU_DAYS",
    "ABORT_MPU_RULE_ID",
    "ADMIN_FILENAME",
    "ADMIN_ID_ENV",
    "ADMIN_SECRET_ENV",
    "EXPIRE_REC_UPLOADS_RULE_ID",
    "REC_UPLOADS_EXPIRE_DAYS",
    "REC_UPLOADS_PREFIX",
    "AdminCredentials",
    "BucketCorsResult",
    "BucketLifecycleResult",
    "BucketSetupError",
    "CorsPlan",
    "LifecyclePlan",
    "admin_config_path",
    "check_bucket_cors",
    "check_bucket_lifecycle",
    "cors_covers",
    "guest_check",
    "lifecycle_covers",
    "load_admin_credentials",
    "make_admin_client",
    "missing_expose_headers",
    "our_lifecycle_rules",
    "part_checksum_support",
    "plan_cors",
    "plan_lifecycle",
    "read_bucket_cors",
    "read_bucket_lifecycle",
    "rule_covers",
    "setup_bucket_cors",
    "setup_bucket_lifecycle",
]
