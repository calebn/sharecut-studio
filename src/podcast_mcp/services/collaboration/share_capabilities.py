"""Capability constants and helpers for review share tokens."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum, StrEnum
from typing import Any

from podcast_mcp.edits.review_gate import ShareSource
from podcast_mcp.models.actor import SHARE_AUTHOR_PREFIX
from podcast_mcp.util.coded_error import CodedValueError

CAP_VIEW = "view"
CAP_PLAY = "play"
CAP_COMMENT = "comment"
CAP_REPLY = "reply"
CAP_ACTION = "action"
CAP_SUGGEST = "suggest"
CAP_EDIT = "edit"
CAP_MCP = "mcp"
CAP_JOIN = "join"
CAP_MONITOR = "monitor"
CAP_RECOVER = "recover"
CAP_VIDEO = "video"

ALL_CAPABILITIES: list[str] = [
    CAP_VIEW,
    CAP_PLAY,
    CAP_COMMENT,
    CAP_REPLY,
    CAP_ACTION,
    CAP_SUGGEST,
    CAP_EDIT,
    CAP_MCP,
    CAP_JOIN,
    CAP_MONITOR,
    CAP_RECOVER,
    CAP_VIDEO,
]


class ReviewRole(StrEnum):
    """Review-link roles, as in Google Docs (communication philosophy § Terminology)."""

    VIEWER = "viewer"
    COMMENTER = "commenter"
    EDITOR = "editor"


# The one role table (#1050). Each role holds the previous role's capabilities and
# more: a Commenter comments and suggests, and suggestions wait for an Editor or
# the host. Every gate (document commands, guest MCP tools, guest mode) derives
# from it.
REVIEW_ROLE_CAPABILITIES: Mapping[ReviewRole, tuple[str, ...]] = {
    ReviewRole.VIEWER: (CAP_PLAY, CAP_VIEW),
    ReviewRole.COMMENTER: (
        CAP_PLAY,
        CAP_VIEW,
        CAP_COMMENT,
        CAP_REPLY,
        CAP_ACTION,
        CAP_SUGGEST,
    ),
    ReviewRole.EDITOR: (
        CAP_PLAY,
        CAP_VIEW,
        CAP_COMMENT,
        CAP_REPLY,
        CAP_ACTION,
        CAP_SUGGEST,
        CAP_EDIT,
    ),
}

# A share minted without naming capabilities is a Commenter link.
DEFAULT_CAPABILITIES: list[str] = list(REVIEW_ROLE_CAPABILITIES[ReviewRole.COMMENTER])

_KNOWN = frozenset(ALL_CAPABILITIES)

RECORD_ROLE_GUEST = "guest"
RECORD_ROLE_PRODUCER = "producer"
RECORD_ROLE_RECOVERY = "recovery"
RECORD_ROLE_PRESETS: dict[str, list[str]] = {
    RECORD_ROLE_GUEST: [CAP_JOIN, CAP_MONITOR, CAP_COMMENT],
    RECORD_ROLE_PRODUCER: [CAP_MONITOR, CAP_COMMENT],
    RECORD_ROLE_RECOVERY: [CAP_RECOVER],
}
_RECORD_ROLES = frozenset(RECORD_ROLE_PRESETS)
_LIVE_RECORD_ROLES = frozenset({RECORD_ROLE_GUEST, RECORD_ROLE_PRODUCER})


def is_live_record_role(role: object) -> bool:
    """True for live-room record roles (including legacy/untyped rows); False for recovery links."""
    key = str(role or "").strip().lower()
    return not key or key in _LIVE_RECORD_ROLES


def is_recovery_record_role(role: object) -> bool:
    """True for scoped post-session upload recovery links."""
    return str(role or "").strip().lower() == RECORD_ROLE_RECOVERY


def record_capabilities_for_role(role: str, *, with_video: bool = False) -> list[str]:
    """Expand a record-session role to a capability list.

    When *with_video* is true, appends ``video`` for live record roles
    (``guest``, ``producer``); ``recovery`` links never receive ``video``.
    """
    key = str(role or "").strip().lower()
    if key not in _RECORD_ROLES:
        raise CodedValueError(
            f"unknown record role {role!r}; expected one of {sorted(_RECORD_ROLES)}",
            code="share_role_invalid",
        )
    caps = list(RECORD_ROLE_PRESETS[key])
    if with_video and key in _LIVE_RECORD_ROLES:
        caps.append(CAP_VIDEO)
    return caps


def record_role_for_capabilities(caps: list[str] | None) -> str | None:
    """Return ``guest`` if join, ``producer`` if monitor without join, ``recovery`` if recover only."""
    s = set(caps or [])
    if CAP_JOIN in s:
        return RECORD_ROLE_GUEST
    if CAP_MONITOR in s:
        return RECORD_ROLE_PRODUCER
    if CAP_RECOVER in s:
        return RECORD_ROLE_RECOVERY
    return None


def capabilities_for_role(role: str, *, with_mcp: bool = False) -> list[str]:
    """Expand a review-link role name to its capability list.

    Raises ``ValueError`` for unknown roles. When *with_mcp* is true, appends
    ``mcp`` (the opt-in MCP URL is orthogonal to the role).
    """
    try:
        key = ReviewRole(str(role or "").strip().lower())
    except ValueError:
        raise CodedValueError(
            f"unknown share role {role!r}; expected one of {[r.value for r in ReviewRole]}",
            code="share_role_invalid",
        ) from None
    caps = list(REVIEW_ROLE_CAPABILITIES[key])
    if with_mcp:
        caps.append(CAP_MCP)
    return caps


def review_role_for_capabilities(caps: list[str] | None) -> ReviewRole | None:
    """The highest review role whose whole capability set *caps* holds, else ``None``.

    ``mcp`` plays no part. A set that holds no role in full (a listen-only link
    without ``view``, a record link) has no review role.
    """
    for role in reversed(ReviewRole):
        if all(has_capability(caps, cap) for cap in REVIEW_ROLE_CAPABILITIES[role]):
            return role
    return None


def normalize_capabilities(caps: list[str] | str | None) -> list[str]:
    """Return a deduplicated, validated capability list.

    ``None`` (capabilities omitted) is the explicit default, a Commenter link
    (``DEFAULT_CAPABILITIES``). Anything else must name at least one capability and
    only known ones: an empty list or an unknown name raises ``ValueError`` rather
    than minting a link with powers nobody asked for. String input is split on
    commas. ``view`` implies ``play`` for streaming.
    """
    if caps is None:
        return list(DEFAULT_CAPABILITIES)
    raw = [c.strip() for c in caps.split(",") if c.strip()] if isinstance(caps, str) else list(caps)
    if not raw:
        raise CodedValueError(
            f"share capabilities are empty; expected some of {ALL_CAPABILITIES}. Grant at least one.",
            code="share_capabilities_invalid",
        )
    unknown = sorted({c for c in raw if c not in _KNOWN})
    if unknown:
        raise CodedValueError(
            f"unknown share capabilities {unknown}; expected some of {ALL_CAPABILITIES}. Remove the unknown ones.",
            code="share_capabilities_invalid",
        )
    out = list(dict.fromkeys(raw))
    if CAP_VIEW in out and CAP_PLAY not in out:
        out.insert(0, CAP_PLAY)
    return out


def has_capability(caps: list[str] | None, cap: str) -> bool:
    """Return True if *cap* is granted (with view→play and comment→reply aliases)."""
    s = set(caps or [])
    if cap == CAP_PLAY and CAP_VIEW in s:
        return True
    if cap == CAP_REPLY and CAP_COMMENT in s:
        return True
    return cap in s


_ROLE_GUEST_MODE: Mapping[ReviewRole, str] = {
    ReviewRole.VIEWER: "view",
    ReviewRole.COMMENTER: "comment",
    ReviewRole.EDITOR: "edit",
}


def guest_mode(caps: list[str] | None) -> str:
    """Guest UI mode: ``edit``, ``comment`` or ``view`` from the review role.

    A link with no review role (no ``view``, so no page to open) is ``none``.
    """
    role = review_role_for_capabilities(caps)
    return _ROLE_GUEST_MODE[role] if role is not None else "none"


def guest_reads_transcript_words(caps: list[str] | None) -> bool:
    """A link with a review role (Viewer, Commenter or Editor) may receive timed
    transcript words to read; a link with no role reads none.

    Reading is not selecting: ``guest_selects_transcript_words`` asks the
    document-command gate. Neither is a capability of its own.
    """
    return review_role_for_capabilities(caps) is not None


class GuestWords(StrEnum):
    NONE = "none"
    READING = "reading"
    SELECTABLE = "selectable"

    @classmethod
    def of(cls, value: object) -> GuestWords:
        """*value* when it is a member, else ``NONE``: words need an explicit grant."""
        return value if isinstance(value, cls) else cls.NONE


class GuestView(Enum):
    """The ways a share link's page sees a project: which words, and whether cut ones too."""

    VIEWER = (GuestWords.READING, False)
    COMMENTER = (GuestWords.SELECTABLE, False)
    EDITOR = (GuestWords.SELECTABLE, True)

    @property
    def words(self) -> GuestWords:
        return self.value[0]

    @property
    def cut_words(self) -> bool:
        return self.value[1]


SHARE_ACTOR_PREFIX = SHARE_AUTHOR_PREFIX


def share_id_of(share: Mapping[str, Any]) -> str:
    """The share's registry id: what logs and edit authorship name a link by.

    The id is minted at random when the share is created, so it reveals nothing
    about the token, and a coolname recycled from cooldown gets a new one. A
    share without an id has no safe name.
    """
    share_id = share.get("id")
    if not share_id:
        raise KeyError("invalid or revoked share token")
    return str(share_id)


def share_log_id(share: Mapping[str, Any]) -> str:
    """The share's id for a log line: ``unknown`` instead of raising, so a handler can finish."""
    return str(share.get("id") or "unknown")


def share_author(share: Mapping[str, Any]) -> str:
    """``EditDecision.author`` for a share guest: ``share:`` plus the share's registry id."""
    return f"{SHARE_ACTOR_PREFIX}{share_id_of(share)}"


def share_review_source(share: Mapping[str, Any]) -> ShareSource:
    """The review-gate ``source`` for a share guest: the same actor string as ``share_author``."""
    return ShareSource(share_author(share))
