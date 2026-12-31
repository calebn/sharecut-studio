"""Feature flag for unfinished guest accounts / Restricted shares.

Production defaults fail closed: no ``/auth`` mount and no minting of
``restricted`` / ``require_sign_in`` shares. Set ``PODCAST_SHARE_ACCOUNTS=1``
only for stub tests and future account UI work. Until registration verifies
email, only a source checkout that is not set up to serve other computers
honors it.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from podcast_mcp import settings
from podcast_mcp.config.runtime import (
    is_loopback_host,
    load_relay_config,
    relay_configured,
)

REGISTRATION_VERIFIES_EMAIL = False
"""Set to True only in the change that makes password registration verify email."""

_PACKAGE_DIR = Path(__file__).resolve().parents[1]
_ROADMAP_HINT = (
    "Restricted / require_sign_in shares are not production yet "
    "(see ROADMAP.md: Guest sign-in / account UI). "
    "Use a link share; PODCAST_SHARE_ACCOUNTS=1 is for local stub testing from source."
)


def _runs_from_source_checkout() -> bool:
    """True for ``<repo>/src/podcast_mcp``; wheels, app bundles and images are releases."""
    src = _PACKAGE_DIR.parent
    return src.name == "src" and (src.parent / "pyproject.toml").is_file()


def _serves_other_computers() -> bool:
    """Whether a relay or public origin points beyond this computer; unreadable config counts."""
    urls = [settings.text("PODCAST_PUBLIC_ORIGIN")]
    try:
        if relay_configured():
            relay = load_relay_config()
            urls += [relay.relay_url, relay.public_base_url]
        return any(url and not is_loopback_host(urlsplit(url).hostname) for url in urls)
    except ValueError:
        return True


def share_accounts_refusal() -> str | None:
    """Why ``PODCAST_SHARE_ACCOUNTS`` is set but ignored here, else None."""
    if not settings.flag("PODCAST_SHARE_ACCOUNTS") or REGISTRATION_VERIFIES_EMAIL:
        return None
    if _runs_from_source_checkout() and not _serves_other_computers():
        return None
    return (
        "PODCAST_SHARE_ACCOUNTS: set but ignored, because registration does not verify "
        "email yet (only a source checkout with no public relay or origin can use it)"
    )


def share_accounts_enabled() -> bool:
    return settings.flag("PODCAST_SHARE_ACCOUNTS") and share_accounts_refusal() is None


def require_share_accounts_for_restricted(
    *,
    general_access: str,
    require_sign_in: bool,
) -> None:
    """Raise ValueError when minting Restricted identity without the escape hatch."""
    if share_accounts_enabled():
        return
    ga = (general_access or "link").strip().lower()
    if ga == "restricted" or require_sign_in:
        raise ValueError(_ROADMAP_HINT)
