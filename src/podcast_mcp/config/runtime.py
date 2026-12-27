"""Validated host runtime configuration for self-hosted collaboration.

Runtime settings belong to the machine running ShareCut.  They are deliberately
separate from the build-time desktop distribution profile.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from podcast_mcp import settings
from podcast_mcp.config.ice import (
    ICE_YAML_SECRET_KEYS,
    IceConfig,
    parse_ice_config,
)
from podcast_mcp.config.live_media import (
    LIVE_MEDIA_YAML_SECRET_KEYS,
    LiveMediaConfig,
    parse_live_media_config,
)
from podcast_mcp.util import host_platform

DEFAULT_RELAY_URL = "ws://127.0.0.1:8080/tunnel"
DEFAULT_PUBLIC_BASE_URL = "http://127.0.0.1:8080"
DEFAULT_LOCAL_GUI_URL = "http://127.0.0.1:8765"
RELAY_HOST_ID_FILENAME = "relay_host_id"

# host_id is the ``host_id:`` prefix in PODCAST_RELAY_HOST_TOKENS, so it must not
# contain the ``:`` / ``,`` separators that map is parsed with.
_HOST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

log = logging.getLogger(__name__)


class RuntimeConfigError(ValueError):
    """A runtime config file or override is unsafe or malformed."""


@dataclass(frozen=True)
class ObjectStoreConfig:
    """S3-compatible object storage used as an optional media bypass."""

    endpoint_url: str
    region: str
    bucket: str
    access_key_id: str
    secret_access_key: str = field(repr=False)
    cdn_endpoint: str | None = None


@dataclass
class RelayConfig:
    relay_url: str = DEFAULT_RELAY_URL
    host_token: str = field(default="", repr=False)
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL
    local_gui_url: str = DEFAULT_LOCAL_GUI_URL
    # Stable per-install identity (see persisted_relay_host_id); a fresh uuid per
    # process would never match a ``host_id:secret`` entry on the relay.
    host_id: str = field(default_factory=lambda: persisted_relay_host_id())


@dataclass(frozen=True)
class HostRuntimeConfig:
    relay: RelayConfig
    object_store: ObjectStoreConfig | None = None
    ice: IceConfig = field(default_factory=IceConfig)
    live_media: LiveMediaConfig = field(default_factory=LiveMediaConfig)


_RELAY_ENV = {
    "relay_url": "PODCAST_RELAY_URL",
    "host_token": "PODCAST_RELAY_HOST_TOKEN",
    "public_base_url": "PODCAST_RELAY_PUBLIC_BASE_URL",
    "local_gui_url": "PODCAST_RELAY_LOCAL_GUI_URL",
    "host_id": "PODCAST_RELAY_HOST_ID",
}

_OBJECT_STORE_ENV = {
    "endpoint_url": "PODCAST_OBJECT_STORE_ENDPOINT_URL",
    "region": "PODCAST_OBJECT_STORE_REGION",
    "bucket": "PODCAST_OBJECT_STORE_BUCKET",
    "access_key_id": "PODCAST_OBJECT_STORE_ACCESS_KEY_ID",
    "secret_access_key": "PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY",
    "cdn_endpoint": "PODCAST_OBJECT_STORE_CDN_ENDPOINT",
}

_RELAY_YAML_KEYS = frozenset(_RELAY_ENV)
_OBJECT_STORE_YAML_KEYS = frozenset(_OBJECT_STORE_ENV)
_TOP_LEVEL_YAML_KEYS = _RELAY_YAML_KEYS | {"object_store", "ice", "live_media"}


def default_relay_config_path() -> Path:
    override = settings.text("PODCAST_RELAY_CONFIG")
    if override:
        return Path(override).expanduser()
    return host_platform.data_roots().config / "relay.yaml"


def relay_host_id_path(config_path: Path | None = None) -> Path:
    """Per-install relay host identity file, stored next to ``relay.yaml``."""
    return (config_path or default_relay_config_path()).with_name(RELAY_HOST_ID_FILENAME)


def relay_configured() -> bool:
    """Whether this machine has online sharing set up: a ``relay.yaml`` or relay env vars."""
    if default_relay_config_path().is_file():
        return True
    return any(settings.text(_RELAY_ENV[key]) for key in ("relay_url", "host_token"))


def persisted_relay_host_id(config_path: Path | None = None) -> str:
    """Return this install's relay ``host_id``, minting a uuid once on first use.

    Used when neither ``PODCAST_RELAY_HOST_ID`` nor the ``host_id`` YAML key is
    set, so a restarted host presents the same identity (and keeps its relay
    token bindings / ``host_id:secret`` mapping).
    """
    path = relay_host_id_path(config_path)
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    minted = uuid.uuid4().hex
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another process minted it first; use theirs.
        return path.read_text(encoding="utf-8").strip() or minted
    except OSError:
        log.warning(
            "Cannot persist relay host_id at %s; using an ephemeral id. "
            "Set PODCAST_RELAY_HOST_ID for a stable identity.",
            path,
        )
        return minted
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(minted + "\n")
    return minted


def _read_mapping(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        raise RuntimeConfigError(f"cannot read relay config {path}") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        location = ""
        if mark is not None:
            location = f" at line {mark.line + 1}, column {mark.column + 1}"
        raise RuntimeConfigError(f"cannot parse relay config {path}{location}") from exc
    if not isinstance(loaded, dict):
        raise RuntimeConfigError(f"relay config {path} must contain a YAML mapping")
    return loaded


def _unknown_key_error(scope: str, key: object) -> RuntimeConfigError:
    if isinstance(key, str):
        return RuntimeConfigError(f"unknown {scope} key {key!r}")
    return RuntimeConfigError(f"unknown {scope} key")


def _validate_top_level_keys(file_cfg: Mapping[str, Any]) -> None:
    for key in file_cfg:
        if key not in _TOP_LEVEL_YAML_KEYS:
            raise _unknown_key_error("top-level", key)


def _validate_object_store_keys(raw: Mapping[str, Any]) -> None:
    for key in raw:
        if key not in _OBJECT_STORE_YAML_KEYS:
            raise _unknown_key_error("object_store", key)


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _select(
    name: str,
    *,
    explicit: str | None,
    environ: Mapping[str, str],
    file_cfg: Mapping[str, Any],
    default: str,
) -> str:
    if explicit is not None:
        return explicit.strip()
    env_name = _RELAY_ENV[name]
    if env_name in environ:
        return environ[env_name].strip()
    if name in file_cfg:
        return _clean(file_cfg[name])
    return default


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_url(
    name: str,
    value: str,
    *,
    secure_scheme: str,
    loopback_scheme: str,
    required_path: str | None = None,
    exact_origin: bool = False,
) -> str:
    try:
        parsed = urlparse(value)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise RuntimeConfigError(
            f"{name} must be an absolute URL with a valid host and port"
        ) from exc
    if parsed.username or parsed.password:
        raise RuntimeConfigError(f"{name} must not contain user information")
    if not host:
        raise RuntimeConfigError(f"{name} must be an absolute URL")
    loopback = is_loopback_host(host)
    allowed = parsed.scheme == secure_scheme or (loopback and parsed.scheme == loopback_scheme)
    if not allowed:
        raise RuntimeConfigError(
            f"{name} must use {secure_scheme} (or {loopback_scheme} on loopback)"
        )
    if parsed.query or parsed.fragment:
        raise RuntimeConfigError(f"{name} must not contain a query or fragment")
    if exact_origin and parsed.path not in {"", "/"}:
        raise RuntimeConfigError(f"{name} must be an origin without a path")
    if required_path is not None and parsed.path.rstrip("/") != required_path.rstrip("/"):
        raise RuntimeConfigError(f"{name} path must be {required_path}")
    if exact_origin:
        normalized_host = f"[{host.lower()}]" if ":" in host else host.lower()
        default_port = {"https": 443, "http": 80, "wss": 443, "ws": 80}.get(parsed.scheme.lower())
        normalized_port = f":{port}" if port is not None and port != default_port else ""
        return f"{parsed.scheme.lower()}://{normalized_host}{normalized_port}"
    return value.rstrip("/") if required_path is None else value


def normalize_exact_origin(name: str, value: str) -> str:
    """Return ``value`` as a lowercase ``scheme://host[:port]`` browser origin.

    ``https`` only, or ``http`` on loopback. A trailing ``/`` is dropped; a path,
    query, fragment, user info, or wildcard raises ``RuntimeConfigError`` naming
    ``name``. The message never echoes ``value``.
    """
    if "*" in value:
        raise RuntimeConfigError(f"{name} must list exact origins, not wildcards")
    return _validate_url(
        name,
        value,
        secure_scheme="https",
        loopback_scheme="http",
        exact_origin=True,
    )


def validate_relay_config(config: RelayConfig) -> RelayConfig:
    relay_url = _validate_url(
        "relay_url",
        config.relay_url,
        secure_scheme="wss",
        loopback_scheme="ws",
        required_path="/tunnel",
    )
    public_base_url = normalize_exact_origin("public_base_url", config.public_base_url)
    local_gui_url = _validate_url(
        "local_gui_url",
        config.local_gui_url,
        secure_scheme="https",
        loopback_scheme="http",
    )
    local_host = urlparse(local_gui_url).hostname
    if not is_loopback_host(local_host):
        raise RuntimeConfigError("local_gui_url must use a loopback host")
    if not _HOST_ID_RE.match(config.host_id):
        raise RuntimeConfigError(
            "host_id must be 1-128 characters of letters, digits, '.', '_' or '-'"
        )
    return RelayConfig(
        relay_url=relay_url,
        host_token=config.host_token,
        public_base_url=public_base_url,
        local_gui_url=local_gui_url,
        host_id=config.host_id,
    )


def _object_store_value(
    name: str,
    raw: Mapping[str, Any],
    environ: Mapping[str, str],
) -> str:
    env_name = _OBJECT_STORE_ENV[name]
    if env_name in environ:
        return environ[env_name].strip()
    return _clean(raw.get(name))


def _load_object_store(
    file_cfg: Mapping[str, Any],
    environ: Mapping[str, str],
) -> ObjectStoreConfig | None:
    raw = file_cfg.get("object_store")
    if raw is not None and not isinstance(raw, dict):
        raise RuntimeConfigError("object_store must be a YAML mapping")
    raw = raw or {}
    _validate_object_store_keys(raw)
    values = {name: _object_store_value(name, raw, environ) for name in _OBJECT_STORE_ENV}
    if not any(values.values()):
        return None
    required = ("endpoint_url", "region", "bucket", "access_key_id", "secret_access_key")
    missing = [name for name in required if not values[name]]
    if missing:
        raise RuntimeConfigError(
            "object_store is incomplete; missing " + ", ".join(sorted(missing))
        )
    endpoint = _validate_url(
        "object_store.endpoint_url",
        values["endpoint_url"],
        secure_scheme="https",
        loopback_scheme="http",
    )
    cdn = values["cdn_endpoint"]
    if cdn:
        cdn = _validate_url(
            "object_store.cdn_endpoint",
            cdn,
            secure_scheme="https",
            loopback_scheme="http",
        )
    return ObjectStoreConfig(
        endpoint_url=endpoint,
        region=values["region"],
        bucket=values["bucket"],
        access_key_id=values["access_key_id"],
        secret_access_key=values["secret_access_key"],
        cdn_endpoint=cdn or None,
    )


def _load_relay_config(
    file_cfg: Mapping[str, Any],
    *,
    config_path: Path,
    relay_url: str | None,
    host_token: str | None,
    public_base_url: str | None,
    local_gui_url: str | None,
    environ: Mapping[str, str],
) -> RelayConfig:
    return validate_relay_config(
        RelayConfig(
            relay_url=_select(
                "relay_url",
                explicit=relay_url,
                environ=environ,
                file_cfg=file_cfg,
                default=DEFAULT_RELAY_URL,
            ),
            host_token=_select(
                "host_token",
                explicit=host_token,
                environ=environ,
                file_cfg=file_cfg,
                default="",
            ),
            public_base_url=_select(
                "public_base_url",
                explicit=public_base_url,
                environ=environ,
                file_cfg=file_cfg,
                default=DEFAULT_PUBLIC_BASE_URL,
            ),
            local_gui_url=_select(
                "local_gui_url",
                explicit=local_gui_url,
                environ=environ,
                file_cfg=file_cfg,
                default=DEFAULT_LOCAL_GUI_URL,
            ),
            host_id=_select(
                "host_id",
                explicit=None,
                environ=environ,
                file_cfg=file_cfg,
                default="",
            )
            or persisted_relay_host_id(config_path),
        )
    )


def load_relay_config(
    config_path: Path | None = None,
    *,
    relay_url: str | None = None,
    host_token: str | None = None,
    public_base_url: str | None = None,
    local_gui_url: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> RelayConfig:
    """Load relay settings without requiring optional object-store settings to validate."""
    env = settings.environ() if environ is None else environ
    path = config_path or default_relay_config_path()
    file_cfg = _read_mapping(path)
    _validate_top_level_keys(file_cfg)
    return _load_relay_config(
        file_cfg,
        config_path=path,
        relay_url=relay_url,
        host_token=host_token,
        public_base_url=public_base_url,
        local_gui_url=local_gui_url,
        environ=env,
    )


_NON_ENROLLING_RELAYS: set[str] = set()


def note_relay_does_not_enroll(relay_url: str) -> None:
    """Remember, until restart, a named relay that answered 404 to a first enrollment (it has no signing key).

    First enrollment only: a host that already holds a lease never calls this, so a renew 404 cannot
    turn a signed-in host into "not set up".
    """
    _NON_ENROLLING_RELAYS.add(relay_url)


def forget_non_enrolling_relays() -> None:
    _NON_ENROLLING_RELAYS.clear()


def _relay_url_is_explicit() -> bool:
    """A host signs in on its own only to a relay it named, never to the loopback default."""
    if settings.text(_RELAY_ENV["relay_url"]):
        return True
    try:
        return bool(_clean(_read_mapping(default_relay_config_path()).get("relay_url")))
    except RuntimeConfigError:
        return False


def ready_relay_config(*, local_gui_url: str | None = None) -> RelayConfig | None:
    """``relay_configured`` is checked first so an unconfigured host never mints a host-id file."""
    if not relay_configured():
        return None
    try:
        cfg = load_relay_config(local_gui_url=local_gui_url)
    except ValueError:
        return None
    if cfg.host_token:
        return cfg
    named = _relay_url_is_explicit() and cfg.relay_url not in _NON_ENROLLING_RELAYS
    return cfg if named else None


def load_host_runtime_config(
    config_path: Path | None = None,
    *,
    relay_url: str | None = None,
    host_token: str | None = None,
    public_base_url: str | None = None,
    local_gui_url: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> HostRuntimeConfig:
    """Load host config with explicit relay overrides, then env, YAML, and defaults."""
    env = settings.environ() if environ is None else environ
    path = config_path or default_relay_config_path()
    file_cfg = _read_mapping(path)
    _validate_top_level_keys(file_cfg)
    relay = _load_relay_config(
        file_cfg,
        config_path=path,
        relay_url=relay_url,
        host_token=host_token,
        public_base_url=public_base_url,
        local_gui_url=local_gui_url,
        environ=env,
    )
    object_store = _load_object_store(file_cfg, env)
    ice = parse_ice_config(file_cfg, env, validate_url=_validate_url, error_cls=RuntimeConfigError)
    live_media = parse_live_media_config(file_cfg, env, error_cls=RuntimeConfigError)
    return HostRuntimeConfig(relay=relay, object_store=object_store, ice=ice, live_media=live_media)


SECRET_ENV_NAMES = (
    "PODCAST_RELAY_HOST_TOKEN",
    "PODCAST_OBJECT_STORE_ACCESS_KEY_ID",
    "PODCAST_OBJECT_STORE_SECRET_ACCESS_KEY",
    "PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID",
    "PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY",
    "PODCAST_STORAGE_ACCESS_KEY_ID",
    "PODCAST_STORAGE_SECRET_ACCESS_KEY",
    "PODCAST_SESSION_TOKEN",
    "PODCAST_SIDECAR_BOOT_TOKEN",
    "PODCAST_GOOGLE_OAUTH_CLIENT_SECRET",
    "PODCAST_GITHUB_OAUTH_CLIENT_SECRET",
    "PODCAST_REPORT_GITHUB_TOKEN",
    "PODCAST_RELAY_HOST_TOKENS",
    "PODCAST_RELAY_MASTER_KEY",
    "PODCAST_TURN_SECRET",
    "PODCAST_TURN_PROVIDER_TOKEN",
    "PODCAST_CLOUDFLARE_SFU_APP_SECRET",
)
_MIN_SECRET_LENGTH = 8
RELAY_ADMIN_FILENAME = "relay-admin.yaml"
# Bare secrets and ``host_id:secret`` pairs (the relay's own parser); the host id is not a secret.
_PAIR_ENV_NAMES = frozenset({"PODCAST_RELAY_HOST_TOKENS"})
# OAuth client JSON files (env name, default file name in the config directory).
_OAUTH_FILE_ENV = (
    ("PODCAST_GOOGLE_OAUTH_CLIENT_FILE", "google-oauth-client.json"),
    ("PODCAST_GITHUB_OAUTH_CLIENT_FILE", "github-oauth.json"),
)
_RELAY_YAML_SECRET_KEYS = (
    "host_token",
    "access_key_id",
    "secret_access_key",
    *ICE_YAML_SECRET_KEYS,
    *LIVE_MEDIA_YAML_SECRET_KEYS,
)
_ADMIN_YAML_SECRET_KEYS = ("access_key_id", "secret_access_key")


def _yaml_secret_values(path: Path, keys: tuple[str, ...]) -> list[object]:
    """Secret scalars of one YAML file: parsed when it is valid, else line-scanned."""
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError:
        loaded = None
    if isinstance(loaded, dict):
        values: list[object] = [loaded.get(key) for key in keys]
        for section in ("object_store", "ice", "live_media"):
            block = loaded.get(section)
            if isinstance(block, Mapping):
                values += [block.get(key) for key in keys]
        return values
    # A file that does not parse as a whole still holds readable secret lines.
    pattern = re.compile(rf"^\s*(?:{'|'.join(keys)})\s*:\s*(.*?)\s*$", re.MULTILINE)
    return [_unquote_scalar(match.group(1)) for match in pattern.finditer(text)]


def _unquote_scalar(raw: str) -> str:
    if raw[:1] in {"'", '"'}:
        end = raw.find(raw[0], 1)
        return raw[1:end] if end > 0 else raw[1:]
    if raw[:1] in {"[", "{", "|", ">", "&", "*", "!"}:  # flow, block or anchor syntax
        return ""
    return raw.split(" #", 1)[0].strip()


def _oauth_file_secret(path: Path) -> list[object]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    web = data.get("web")
    return [data.get("client_secret"), web.get("client_secret") if isinstance(web, dict) else None]


# Same file as services/media/storage_profiles.SECRETS_FILENAME (config cannot import services).
_STORAGE_SECRETS_FILE = "storage-profile-secrets.json"
# Same file as services/collaboration/enrollment.LEASE_FILENAME (config cannot import services).
_LEASE_FILENAME = "relay_lease.json"
_LEASE_SECRET_KEYS = ("lease", "claim_key")


def _storage_profile_secrets(path: Path) -> list[object]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.values() if isinstance(data, dict) else []
    return [
        value
        for row in rows
        if isinstance(row, dict)
        for value in (row.get("access_key_id"), row.get("secret_access_key"))
    ]


def _lease_file_secrets(path: Path) -> list[object]:
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    return [data.get(key) for key in _LEASE_SECRET_KEYS]


def configured_secrets(
    config_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Secret values configured in the environment or on disk, for redaction.

    Read-only and best effort: it never raises, never mints ``relay_host_id`` and
    returns what it could read. Each source is read on its own, so one that cannot be
    read costs only itself: the environment, ``relay.yaml`` (line-scanned when it does
    not parse), ``relay-admin.yaml``, ``relay_lease.json``, the OAuth client JSON files
    and the bring-your-own bucket keys. Every source is listed, not just the winning one,
    because a stale value can reach a log. Values shorter than eight characters are skipped
    so a placeholder cannot mask ordinary text.
    """
    found: dict[str, None] = {}

    def add(value: object) -> None:
        text = _clean(value)
        if len(text) >= _MIN_SECRET_LENGTH:
            found[text] = None

    def source(read: Callable[[], Iterable[object]]) -> None:
        try:
            for value in read():
                add(value)
        except Exception:
            log.debug("could not read a configured secret source", exc_info=True)

    env = settings.environ() if environ is None else environ

    def from_env() -> Iterator[object]:
        for name in SECRET_ENV_NAMES:
            value = env.get(name)
            if name in _PAIR_ENV_NAMES:
                from podcast_mcp.util.relay_protocol.share_claims import parse_host_token_map

                shared, by_host = parse_host_token_map(value or "")
                yield from shared
                yield from by_host.values()
            else:
                yield value

    def relay_path() -> Path:
        return config_path or default_relay_config_path()

    source(from_env)
    source(lambda: _yaml_secret_values(relay_path(), _RELAY_YAML_SECRET_KEYS))
    source(
        lambda: _yaml_secret_values(
            relay_path().with_name(RELAY_ADMIN_FILENAME), _ADMIN_YAML_SECRET_KEYS
        )
    )
    source(lambda: _lease_file_secrets(relay_path().with_name(_LEASE_FILENAME)))
    source(lambda: _lease_file_secrets(settings.config_dir() / _LEASE_FILENAME))

    def oauth_file(env_name: str, default_file: str) -> Iterator[object]:
        yield from _oauth_file_secret(
            Path(env.get(env_name) or settings.config_dir() / default_file).expanduser()
        )

    for env_name, default_file in _OAUTH_FILE_ENV:
        source(partial(oauth_file, env_name, default_file))
    source(lambda: _storage_profile_secrets(settings.config_dir() / _STORAGE_SECRETS_FILE))
    return tuple(found)


def load_object_store_config(
    config_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> ObjectStoreConfig | None:
    """Load optional object-store settings without validating relay settings."""
    env = settings.environ() if environ is None else environ
    path = config_path or default_relay_config_path()
    file_cfg = _read_mapping(path)
    _validate_top_level_keys(file_cfg)
    return _load_object_store(file_cfg, env)


def load_ice_config(
    config_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> IceConfig:
    """Load optional ICE (STUN/TURN) settings without validating relay or object-store blocks."""
    env = settings.environ() if environ is None else environ
    path = config_path or default_relay_config_path()
    file_cfg = _read_mapping(path)
    _validate_top_level_keys(file_cfg)
    return parse_ice_config(file_cfg, env, validate_url=_validate_url, error_cls=RuntimeConfigError)


def load_live_media_config(
    config_path: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> LiveMediaConfig:
    """Load the optional media server (SFU) settings without validating other blocks."""
    env = settings.environ() if environ is None else environ
    path = config_path or default_relay_config_path()
    file_cfg = _read_mapping(path)
    _validate_top_level_keys(file_cfg)
    return parse_live_media_config(file_cfg, env, error_cls=RuntimeConfigError)


_LIVE_MEDIA_SETTINGS: list[LiveMediaConfig] = []


def live_media_settings() -> LiveMediaConfig:
    """The media server settings, read once per process: they change only with a restart, so
    the room's bootstrap and the host's media server calls always agree."""
    if not _LIVE_MEDIA_SETTINGS:
        _LIVE_MEDIA_SETTINGS.append(load_live_media_config())
    return _LIVE_MEDIA_SETTINGS[0]


def reset_live_media_settings_for_tests() -> None:
    _LIVE_MEDIA_SETTINGS.clear()
