"""Host-side WebRTC ICE (STUN/TURN) runtime configuration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

DEFAULT_ICE_STUN_URLS: tuple[str, ...] = ("stun:stun.l.google.com:19302",)
DEFAULT_TURN_TTL_SECONDS = 3600
MIN_TURN_TTL_SECONDS = 60
MAX_TURN_TTL_SECONDS = 86400

ICE_ENV: dict[str, str] = {
    "stun_urls": "PODCAST_ICE_STUN_URLS",
    "turn_urls": "PODCAST_TURN_URLS",
    "turn_secret": "PODCAST_TURN_SECRET",
    "turn_ttl_seconds": "PODCAST_TURN_TTL_SECONDS",
    "turn_provider_url": "PODCAST_TURN_PROVIDER_URL",
    "turn_provider_token": "PODCAST_TURN_PROVIDER_TOKEN",
}
ICE_YAML_KEYS: frozenset[str] = frozenset(ICE_ENV)
ICE_YAML_SECRET_KEYS: tuple[str, ...] = ("turn_secret", "turn_provider_token")


@dataclass(frozen=True)
class IceConfig:
    """Host-side STUN/TURN settings for live recording rooms.

    Secrets are omitted from ``repr`` so diagnostics and tracebacks do not echo them.
    """

    stun_urls: tuple[str, ...] = DEFAULT_ICE_STUN_URLS
    turn_urls: tuple[str, ...] = ()
    turn_secret: str = field(default="", repr=False)
    turn_ttl_seconds: int = DEFAULT_TURN_TTL_SECONDS
    turn_provider_url: str = ""
    turn_provider_token: str = field(default="", repr=False)


def clamp_turn_ttl(ttl_seconds: int) -> int:
    """Clamp TURN credential lifetime into the safe ``60..86400`` second window."""
    return max(MIN_TURN_TTL_SECONDS, min(MAX_TURN_TTL_SECONDS, ttl_seconds))


def _split_csv_urls(raw: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _parse_url_list(
    name: str,
    raw: Mapping[str, Any],
    environ: Mapping[str, str],
    *,
    default: tuple[str, ...],
    error_cls: type[ValueError],
) -> tuple[str, ...]:
    env_name = ICE_ENV[name]
    if env_name in environ:
        return _split_csv_urls(environ[env_name])
    if name not in raw or raw[name] is None:
        return default
    value = raw[name]
    if isinstance(value, str):
        return _split_csv_urls(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(item.strip() for item in value if item.strip())
    raise error_cls(f"ice.{name} must be a list of URLs or a comma-separated string")


def _parse_text(name: str, raw: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    env_name = ICE_ENV[name]
    if env_name in environ:
        return environ[env_name].strip()
    value = raw.get(name)
    return str(value).strip() if value is not None else ""


def _parse_ttl(
    raw: Mapping[str, Any],
    environ: Mapping[str, str],
    *,
    error_cls: type[ValueError],
) -> int:
    env_name = ICE_ENV["turn_ttl_seconds"]
    if env_name in environ:
        raw_val: object = environ[env_name].strip()
        if raw_val == "":
            return DEFAULT_TURN_TTL_SECONDS
    elif "turn_ttl_seconds" in raw and raw["turn_ttl_seconds"] is not None:
        raw_val = raw["turn_ttl_seconds"]
    else:
        return DEFAULT_TURN_TTL_SECONDS
    if isinstance(raw_val, bool):
        raise error_cls("ice.turn_ttl_seconds must be an integer")
    try:
        parsed = int(str(raw_val).strip())
    except ValueError as exc:
        raise error_cls("ice.turn_ttl_seconds must be an integer") from exc
    return clamp_turn_ttl(parsed)


def parse_ice_config(
    file_cfg: Mapping[str, Any],
    environ: Mapping[str, str],
    *,
    validate_url: Callable[..., str],
    error_cls: type[ValueError],
) -> IceConfig:
    """Parse optional ``ice:`` YAML mapping and ``PODCAST_ICE_*`` / ``PODCAST_TURN_*`` overrides."""
    raw_block = file_cfg.get("ice")
    if raw_block is not None and not isinstance(raw_block, dict):
        raise error_cls("ice must be a YAML mapping")
    raw: Mapping[str, Any] = raw_block or {}
    for key in raw:
        if key not in ICE_YAML_KEYS:
            if isinstance(key, str):
                raise error_cls(f"unknown ice key {key!r}")
            raise error_cls("unknown ice key")

    stun_urls = _parse_url_list(
        "stun_urls", raw, environ, default=DEFAULT_ICE_STUN_URLS, error_cls=error_cls
    )
    turn_urls = _parse_url_list("turn_urls", raw, environ, default=(), error_cls=error_cls)
    turn_secret = _parse_text("turn_secret", raw, environ)
    turn_ttl_seconds = _parse_ttl(raw, environ, error_cls=error_cls)
    provider_url = _parse_text("turn_provider_url", raw, environ)
    if provider_url:
        provider_url = validate_url(
            "ice.turn_provider_url",
            provider_url,
            secure_scheme="https",
            loopback_scheme="http",
        )
    provider_token = _parse_text("turn_provider_token", raw, environ)
    return IceConfig(
        stun_urls=stun_urls,
        turn_urls=turn_urls,
        turn_secret=turn_secret,
        turn_ttl_seconds=turn_ttl_seconds,
        turn_provider_url=provider_url,
        turn_provider_token=provider_token,
    )
