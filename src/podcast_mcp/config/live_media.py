"""Host-side live media server (SFU) settings for record rooms (#6557).

With no provider set, a record room keeps the peer-to-peer mesh and its 4-person cap. With a
provider set, live audio and video go through that media server (``docs/record-sfu.md``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

CLOUDFLARE_PROVIDER = "cloudflare"
LIVE_MEDIA_PROVIDERS: tuple[str, ...] = (CLOUDFLARE_PROVIDER,)

LIVE_MEDIA_ENV: dict[str, str] = {
    "provider": "PODCAST_LIVE_MEDIA_PROVIDER",
    "cloudflare_app_id": "PODCAST_CLOUDFLARE_SFU_APP_ID",
    "cloudflare_app_secret": "PODCAST_CLOUDFLARE_SFU_APP_SECRET",
}
LIVE_MEDIA_YAML_KEYS: frozenset[str] = frozenset(LIVE_MEDIA_ENV)
LIVE_MEDIA_YAML_SECRET_KEYS: tuple[str, ...] = ("cloudflare_app_secret",)

# Cloudflare app ids are 32 hex characters; anything else would land in a URL path.
_APP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# The secret goes in an HTTP header; spaces or control characters would be refused there
# by an error that quotes the whole header, secret included.
_SECRET_RE = re.compile(r"^[\x21-\x7e]+$")


@dataclass(frozen=True)
class LiveMediaConfig:
    """Which media server carries a record room's live audio and video, if any.

    The app secret is omitted from ``repr`` so diagnostics and tracebacks do not echo it.
    """

    provider: str = ""
    cloudflare_app_id: str = ""
    cloudflare_app_secret: str = field(default="", repr=False)

    @property
    def uses_media_server(self) -> bool:
        """Whether rooms send live media through a media server instead of the mesh."""
        return self.provider == CLOUDFLARE_PROVIDER


def _text(name: str, raw: Mapping[str, Any], environ: Mapping[str, str]) -> str:
    env_name = LIVE_MEDIA_ENV[name]
    if env_name in environ:
        return environ[env_name].strip()
    value = raw.get(name)
    return str(value).strip() if value is not None else ""


def parse_live_media_config(
    file_cfg: Mapping[str, Any],
    environ: Mapping[str, str],
    *,
    error_cls: type[ValueError],
) -> LiveMediaConfig:
    """Parse the optional ``live_media:`` YAML block with ``PODCAST_*`` overrides.

    A provider that is set but incomplete is an error, not a silent fall back to the mesh,
    so a host who meant to allow ten people finds out at start-up.
    """
    raw_block = file_cfg.get("live_media")
    if raw_block is not None and not isinstance(raw_block, dict):
        raise error_cls("live_media must be a YAML mapping")
    raw: Mapping[str, Any] = raw_block or {}
    for key in raw:
        if key not in LIVE_MEDIA_YAML_KEYS:
            raise error_cls(
                f"unknown live_media key {key!r}"
                if isinstance(key, str)
                else "unknown live_media key"
            )

    provider = _text("provider", raw, environ).lower()
    if provider in {"", "none", "mesh"}:
        return LiveMediaConfig()
    if provider not in LIVE_MEDIA_PROVIDERS:
        allowed = ", ".join(LIVE_MEDIA_PROVIDERS)
        raise error_cls(f"live_media.provider must be one of: {allowed} (or empty for the mesh)")

    app_id = _text("cloudflare_app_id", raw, environ)
    app_secret = _text("cloudflare_app_secret", raw, environ)
    if not app_id or not app_secret:
        raise error_cls(
            "live_media.provider cloudflare needs cloudflare_app_id and cloudflare_app_secret"
        )
    if not _APP_ID_RE.fullmatch(app_id):
        raise error_cls("live_media.cloudflare_app_id must be letters, digits, - or _")
    if not _SECRET_RE.fullmatch(app_secret):
        raise error_cls(
            "live_media.cloudflare_app_secret must be printable characters with no spaces"
        )
    return LiveMediaConfig(
        provider=provider,
        cloudflare_app_id=app_id,
        cloudflare_app_secret=app_secret,
    )
