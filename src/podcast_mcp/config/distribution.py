"""Validated build-time desktop distribution identity.

Distribution profiles contain public identity and trust policy only.  Runtime
credentials belong in environment variables or ``relay.yaml``.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from podcast_mcp import settings
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION

_BUNDLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+$")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*$")
_FORBIDDEN_SCHEMES = {"http", "https", "file", "javascript", "data", "tauri", "asset"}
_SECRET_KEY = re.compile(r"(?:secret|password|token|private.?key|access.?key|signing)", re.I)
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_UPDATER_KEY_CHARACTERS = re.compile(r"^[A-Za-z0-9+/=_-]+$")
_UPDATER_KEY_MAX_LENGTH = 2048
_MINISIGN_PUBLIC_KEY_BYTES = 42
_LEASE_KEY_ID = re.compile(r"^(?:dev|prod)-lease-[1-9][0-9]{0,3}$")
_LEASE_KEY_BYTES = 65
_UNCOMPRESSED_POINT = 4
_P256_PRIME = 2**256 - 2**224 + 2**192 + 2**96 - 1
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_PUBLISHED_TEST_KEY_XS = frozenset(
    {
        0xDEB85A58308B60C1F6987197D38DFDFD5A81128E5EF00F36DE8ADC96B48B29D5,
        0xA69131D996E491AA1672625E6AA9DBA29846628ECB147079281D1783B9370C43,
    }
)
_DEV_BUNDLE_SUFFIX = ".dev"
ENTITLEMENT_KEYS_ENV = "PODCAST_DISTRIBUTION_ENTITLEMENT_KEYS"


class DistributionProfileError(ValueError):
    """A distribution profile is malformed or weakens a trust boundary."""


@dataclass(frozen=True)
class DistributionMetadata:
    """Public distributor links passed from the desktop host to its sidecar."""

    support_url: str
    privacy_url: str
    repository_url: str
    release_manifest_url: str | None


_SAFE_DISTRIBUTION_METADATA = DistributionMetadata(
    support_url="https://github.com/calebn/sharecut-studio/issues",
    privacy_url="https://github.com/calebn/sharecut-studio/blob/main/PRIVACY.md",
    repository_url="https://github.com/calebn/sharecut-studio",
    release_manifest_url=None,
)
_METADATA_ENV = {
    "support_url": "PODCAST_DISTRIBUTION_SUPPORT_URL",
    "privacy_url": "PODCAST_DISTRIBUTION_PRIVACY_URL",
    "repository_url": "PODCAST_DISTRIBUTION_REPOSITORY_URL",
    "release_manifest_url": "PODCAST_DISTRIBUTION_RELEASE_MANIFEST_URL",
}


@dataclass(frozen=True)
class DistributionProfile:
    version: int
    product_name: str
    bundle_identifier: str
    deep_link_schemes: tuple[str, ...]
    allowed_https_share_origins: tuple[str, ...]
    support_url: str
    privacy_url: str
    repository_url: str
    release_manifest_url: str | None
    bootstrap_cdn_base: str | None
    updater_endpoint: str | None
    updater_public_key: str | None
    short_name: str | None = None
    project_file_association: bool = False
    entitlement_keys: dict[str, str] | None = None
    """Entitlement lease public keys by key id, as base64url uncompressed P-256 points."""


def compact_product_name(profile: DistributionProfile) -> str:
    """Return the filesystem-safe installer stem derived from a public profile."""
    return "".join(profile.product_name.split())


def icon_name(profile: DistributionProfile) -> str:
    """The name under the iOS icon: ``short_name`` when the profile sets one."""
    return profile.short_name or profile.product_name


def default_distribution_profile_path() -> Path:
    return Path(__file__).resolve().parents[3] / "config" / "distribution.dev.json"


def _validate_public_https_url(name: str, raw: Any, *, origin: bool = False) -> str:
    value = str(raw or "").strip()
    try:
        parsed = urlparse(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise DistributionProfileError(f"{name} must be an absolute HTTPS URL") from exc
    if parsed.scheme != "https" or not host:
        raise DistributionProfileError(f"{name} must be an absolute HTTPS URL")
    if parsed.username or parsed.password:
        raise DistributionProfileError(f"{name} must not contain user information")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if host.lower() == "localhost" or (address is not None and not address.is_global):
        raise DistributionProfileError(f"{name} must use a public host")
    if origin and (port is not None or parsed.path not in {"", "/"}):
        raise DistributionProfileError(f"{name} must be an exact HTTPS origin without port or path")
    if origin and (parsed.query or parsed.fragment):
        raise DistributionProfileError(f"{name} must not contain a query or fragment")
    normalized_host = f"[{host.lower()}]" if ":" in host else host.lower()
    normalized_netloc = f"{normalized_host}:{port}" if port is not None else normalized_host
    if origin:
        return f"https://{normalized_netloc}"
    return urlunparse(
        (
            "https",
            normalized_netloc,
            parsed.path.rstrip("/"),
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )


def _validate_updater_public_key(raw: Any) -> str:
    """Accept only a Tauri updater public key: base64 of a minisign public key file.

    Messages never echo the value, so a mistakenly pasted private key is not
    repeated in logs.
    """
    if not isinstance(raw, str) or not raw:
        raise DistributionProfileError("updater_public_key must be a non-empty string or null")
    if len(raw) > _UPDATER_KEY_MAX_LENGTH:
        raise DistributionProfileError(
            f"updater_public_key must be at most {_UPDATER_KEY_MAX_LENGTH} characters"
        )
    if not _UPDATER_KEY_CHARACTERS.fullmatch(raw):
        raise DistributionProfileError(
            "updater_public_key must be one line of base64 without whitespace"
        )
    try:
        decoded = base64.b64decode(raw, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise DistributionProfileError(
            "updater_public_key must be the base64 of a minisign public key file"
        ) from exc
    lines = decoded.splitlines()
    comment = lines[0].lower() if lines else ""
    if "secret key" in decoded.lower() or "private key" in decoded.lower():
        raise DistributionProfileError(
            "updater_public_key holds a private key; distribution profiles are public"
        )
    if not comment.startswith("untrusted comment:") or "public key" not in comment:
        raise DistributionProfileError(
            "updater_public_key must be the base64 of a minisign public key file"
        )
    try:
        key_bytes = base64.b64decode(lines[1], validate=True) if len(lines) > 1 else b""
    except binascii.Error:
        key_bytes = b""
    if len(key_bytes) != _MINISIGN_PUBLIC_KEY_BYTES or not key_bytes.startswith(b"Ed"):
        raise DistributionProfileError(
            "updater_public_key must be the base64 of a minisign public key file"
        )
    return raw


def _on_p256(x: int, y: int) -> bool:
    p = _P256_PRIME
    return x < p and y < p and (y * y - (x * x * x - 3 * x + _P256_B)) % p == 0


def _lease_key_point(text: object) -> bytes | None:
    if not isinstance(text, str):
        return None
    try:
        point = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        return None
    if (
        base64.urlsafe_b64encode(point).rstrip(b"=").decode("ascii") != text
        or len(point) != _LEASE_KEY_BYTES
        or point[0] != _UNCOMPRESSED_POINT
    ):
        return None
    x, y = int.from_bytes(point[1:33]), int.from_bytes(point[33:])
    if not _on_p256(x, y) or x in _PUBLISHED_TEST_KEY_XS:
        return None
    return point


def _validate_entitlement_keys(raw: object) -> dict[str, str] | None:
    """Messages never echo a value, so a pasted private key is not repeated in logs."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not raw:
        raise DistributionProfileError("entitlement_keys must be a non-empty object or null")
    keys: dict[str, str] = {}
    for kid, point in raw.items():
        if not isinstance(kid, str) or not _LEASE_KEY_ID.fullmatch(kid):
            raise DistributionProfileError(
                "entitlement_keys ids must look like prod-lease-1 or dev-lease-1"
            )
        if _lease_key_point(point) is None:
            raise DistributionProfileError(
                f"entitlement_keys.{kid} must be an uncompressed P-256 public key in base64url, "
                "not a test key"
            )
        keys[kid] = str(point)
    return keys


def pinned_lease_keys(environ: Mapping[str, str] | None = None) -> dict[str, bytes]:
    """The lease public keys the desktop host or packaged launcher passed to this process, by key id.

    Empty when the build pins none or the value is not valid, so no lease verifies.
    """
    source = environ if environ is not None else settings.environ()
    try:
        keys = _validate_entitlement_keys(json.loads(source.get(ENTITLEMENT_KEYS_ENV) or "null"))
    except (ValueError, RecursionError):
        return {}
    return {kid: point for kid, text in (keys or {}).items() if (point := _lease_key_point(text))}


def _safe_runtime_url(raw: str | None, fallback: str | None) -> str | None:
    """Accept only public HTTPS values from the native host's environment."""
    if raw is None:
        return fallback
    try:
        return _validate_public_https_url("distribution metadata", raw)
    except DistributionProfileError:
        return fallback


def runtime_distribution_metadata(
    environ: Mapping[str, str] | None = None,
) -> DistributionMetadata:
    """Return sidecar metadata, falling closed to safe upstream public links.

    The desktop host injects these public build constants for each sidecar
    process. CLI and source runs use the same safe upstream values. Build identity
    never comes from ``relay.yaml`` or user preferences. Invalid or
    missing optional release metadata is deliberately unavailable.
    """
    source = environ if environ is not None else settings.environ()
    return DistributionMetadata(
        support_url=_safe_runtime_url(
            source.get(_METADATA_ENV["support_url"]),
            _SAFE_DISTRIBUTION_METADATA.support_url,
        )
        or _SAFE_DISTRIBUTION_METADATA.support_url,
        privacy_url=_safe_runtime_url(
            source.get(_METADATA_ENV["privacy_url"]),
            _SAFE_DISTRIBUTION_METADATA.privacy_url,
        )
        or _SAFE_DISTRIBUTION_METADATA.privacy_url,
        repository_url=_safe_runtime_url(
            source.get(_METADATA_ENV["repository_url"]),
            _SAFE_DISTRIBUTION_METADATA.repository_url,
        )
        or _SAFE_DISTRIBUTION_METADATA.repository_url,
        release_manifest_url=_safe_runtime_url(
            source.get(_METADATA_ENV["release_manifest_url"]),
            None,
        ),
    )


def _reject_secret_fields(value: Any, path: str = "profile") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if _SECRET_KEY.search(str(key)):
                raise DistributionProfileError(
                    f"{path}.{key} looks like a secret; distribution profiles are public"
                )
            _reject_secret_fields(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_secret_fields(child, f"{path}[{index}]")


def distribution_profile_from_mapping(raw: dict[str, Any]) -> DistributionProfile:
    _reject_secret_fields(raw)
    allowed_keys = {
        "$schema",
        "version",
        "product_name",
        "bundle_identifier",
        "deep_link_schemes",
        "allowed_https_share_origins",
        "support_url",
        "privacy_url",
        "repository_url",
        "release_manifest_url",
        "bootstrap_cdn_base",
        "updater_endpoint",
        "updater_public_key",
        "short_name",
        "project_file_association",
        "entitlement_keys",
    }
    unknown = sorted(set(raw) - allowed_keys)
    if unknown:
        raise DistributionProfileError("unknown distribution profile fields: " + ", ".join(unknown))
    if raw.get("version") != 1:
        raise DistributionProfileError("distribution profile version must be 1")
    product_name = str(raw.get("product_name") or "").strip()
    if not product_name or len(product_name) > 64:
        raise DistributionProfileError("product_name must contain 1-64 characters")
    if _CONTROL_CHARACTER.search(product_name):
        raise DistributionProfileError("product_name must not contain control characters")
    short_name: str | None = None
    if "short_name" in raw:
        short_name = str(raw["short_name"] or "").strip()
        if not 1 <= len(short_name) <= 15:
            raise DistributionProfileError("short_name must contain 1-15 characters")
        if _CONTROL_CHARACTER.search(short_name):
            raise DistributionProfileError("short_name must not contain control characters")
    project_file_association = raw.get("project_file_association", False)
    if not isinstance(project_file_association, bool):
        raise DistributionProfileError("project_file_association must be a boolean")
    bundle_id = str(raw.get("bundle_identifier") or "").strip()
    if not _BUNDLE_ID.fullmatch(bundle_id):
        raise DistributionProfileError("bundle_identifier must use reverse-DNS syntax")

    entitlement_keys = _validate_entitlement_keys(raw.get("entitlement_keys"))
    if not bundle_id.endswith(_DEV_BUNDLE_SUFFIX) and any(
        kid.startswith("dev-") for kid in entitlement_keys or ()
    ):
        raise DistributionProfileError(
            "entitlement_keys holds a dev key; only a bundle_identifier ending in .dev may"
        )

    scheme_rows = raw.get("deep_link_schemes")
    if not isinstance(scheme_rows, list):
        raise DistributionProfileError("deep_link_schemes must be an array")
    schemes: list[str] = []
    for item in scheme_rows:
        scheme = str(item).strip()
        if not _SCHEME.fullmatch(scheme) or scheme in _FORBIDDEN_SCHEMES:
            raise DistributionProfileError(f"invalid custom deep-link scheme: {scheme!r}")
        if scheme not in schemes:
            schemes.append(scheme)

    origin_rows = raw.get("allowed_https_share_origins")
    if not isinstance(origin_rows, list):
        raise DistributionProfileError("allowed_https_share_origins must be an array")
    origins: list[str] = []
    for index, item in enumerate(origin_rows):
        origin = _validate_public_https_url(
            f"allowed_https_share_origins[{index}]", item, origin=True
        )
        if origin not in origins:
            origins.append(origin)
    if schemes and not origins:
        raise DistributionProfileError(
            "deep_link_schemes require at least one allowed_https_share_origin"
        )

    for name in ("updater_endpoint", "updater_public_key"):
        if name not in raw:
            raise DistributionProfileError(f"{name} is required (use null to disable updates)")
    endpoint_raw = raw["updater_endpoint"]
    key_raw = raw["updater_public_key"]
    if (endpoint_raw is None) != (key_raw is None):
        raise DistributionProfileError(
            "updater_endpoint and updater_public_key must both be set or both be null"
        )

    release_raw = raw.get("release_manifest_url")
    cdn_raw = raw.get("bootstrap_cdn_base")
    return DistributionProfile(
        version=1,
        product_name=product_name,
        bundle_identifier=bundle_id,
        deep_link_schemes=tuple(schemes),
        allowed_https_share_origins=tuple(origins),
        support_url=_validate_public_https_url("support_url", raw.get("support_url")),
        privacy_url=_validate_public_https_url("privacy_url", raw.get("privacy_url")),
        repository_url=_validate_public_https_url("repository_url", raw.get("repository_url")),
        release_manifest_url=(
            _validate_public_https_url("release_manifest_url", release_raw)
            if release_raw is not None
            else None
        ),
        bootstrap_cdn_base=(
            _validate_public_https_url("bootstrap_cdn_base", cdn_raw)
            if cdn_raw is not None
            else None
        ),
        updater_endpoint=(
            _validate_public_https_url("updater_endpoint", endpoint_raw)
            if endpoint_raw is not None
            else None
        ),
        updater_public_key=(_validate_updater_public_key(key_raw) if key_raw is not None else None),
        short_name=short_name,
        project_file_association=project_file_association,
        entitlement_keys=entitlement_keys,
    )


def load_distribution_profile(path: Path | None = None) -> DistributionProfile:
    source = path or default_distribution_profile_path()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DistributionProfileError(
            f"cannot parse distribution profile {source}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise DistributionProfileError(f"distribution profile {source} must be a JSON object")
    return distribution_profile_from_mapping(raw)


def tauri_distribution_overlay(profile: DistributionProfile) -> dict[str, Any]:
    """Return the Tauri config fragment generated from one validated profile.

    The overlay carries no updater data: ``build.rs`` bakes the profile's updater
    fields into the host, and updater bundles are signed after the build by
    ``scripts/desktop/sign_updater_artifacts.sh``, so builds never hold the private key.
    """
    mobile: list[dict[str, Any]] = []
    for origin in profile.allowed_https_share_origins:
        mobile.append(
            {
                "scheme": ["https"],
                "host": urlparse(origin).hostname,
                "pathPrefix": ["/r/", "/rec/"],
                "appLink": False,
            }
        )
    mobile.extend({"scheme": [scheme], "appLink": False} for scheme in profile.deep_link_schemes)
    plugins: dict[str, Any] = {
        "deep-link": {
            "desktop": {"schemes": list(profile.deep_link_schemes)},
            "mobile": mobile,
        }
    }
    overlay: dict[str, Any] = {
        "productName": profile.product_name,
        "identifier": profile.bundle_identifier,
        "app": {
            "windows": [
                {
                    "label": "main",
                    "title": profile.product_name,
                    "width": 1280,
                    "height": 800,
                    "resizable": True,
                    "fullscreen": False,
                }
            ]
        },
        "plugins": plugins,
    }
    if profile.project_file_association:
        overlay["bundle"] = {"fileAssociations": [_project_file_association(profile)]}
    return overlay


def _project_file_association(profile: DistributionProfile) -> dict[str, Any]:
    return {
        "ext": [PROJECT_FILE_EXTENSION],
        "name": "ShareCut project",
        "description": "ShareCut Studio episode",
        "role": "Editor",
        "mimeType": "application/vnd.sharecut.project+json",
        "exportedType": {
            # Named from the bundle identifier, so a fork never exports upstream's type.
            "identifier": f"{profile.bundle_identifier}.project",
            "conformsTo": ["public.json"],
        },
    }


def macos_document_types_plist(profile: DistributionProfile) -> dict[str, Any] | None:
    """The release build's macOS document types, with a document icon the system draws.

    Tauri writes ``CFBundleDocumentTypes`` from ``fileAssociations`` but has no document
    icon option, so Finder shows .sharecut files with a blank icon. macOS 11 and later
    draws a document icon from the app icon when the type sets
    ``CFBundleTypeIconSystemGenerated``; the approved symbol is then used as is (#6013).
    A merged Info.plist replaces a top-level key whole, so this repeats the entry Tauri
    writes and adds that key. The shared ``src-tauri/Info.plist`` cannot carry it: it also
    ships in development builds, which must not claim the extension. ``None`` when the
    profile does not claim the extension.
    """
    if not profile.project_file_association:
        return None
    association = _project_file_association(profile)
    return {
        "CFBundleDocumentTypes": [
            {
                "CFBundleTypeExtensions": association["ext"],
                "LSItemContentTypes": [association["exportedType"]["identifier"]],
                "CFBundleTypeName": association["name"],
                "CFBundleTypeRole": association["role"],
                "LSHandlerRank": association.get("rank", "Default"),
                "CFBundleTypeIconSystemGenerated": 1,
            }
        ]
    }
