"""Apply-vs-propose policy for structural and selected-range document commands.

Host (``caps is None``) and Editors **apply** immediately (undo via History) and
may approve or reject pending decisions. Commenters only **propose** pending
decisions for an Editor or the host. Viewers are denied. A guest's review role
(``capabilities``) decides on every surface (DAW, transcript, guest MCP); only
the host's own agents are told apart by surface.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from podcast_mcp.edits.edit_reasons import GUEST_SUGGEST_REASON
from podcast_mcp.services.document_sync.capabilities import (
    STRUCTURAL_COMMANDS,
    edit_commands_allowed,
    suggestions_allowed,
)
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

# Commands that receive the submitter's author in ``_author``. All but ``ShortenWordGaps`` record
# it on the edit; ``ShortenWordGaps`` only skips the host audio-check override when it is set.
AUTHORED_COMMANDS: frozenset[str] = frozenset(
    {
        "SuggestPendingEdit",
        "ProposeChapter",
        "ProposeDucking",
        "ProposeEnvelope",
        "EditSelectedRange",
        "ShortenWordGaps",
        *STRUCTURAL_COMMANDS,
    }
)


class StructuralMutationMode(StrEnum):
    APPLY = "apply"
    PROPOSE = "propose"


def resolve_structural_mode(
    caps: list[str] | None,
    requested: str | None = None,
) -> StructuralMutationMode:
    """Return apply/propose for structural commands, or raise PermissionError.

    ``requested == "propose"`` forces PROPOSE for the host, Commenters and
    Editors (offline demotion path).
    """
    if requested == StructuralMutationMode.PROPOSE.value:
        if caps is None or suggestions_allowed(caps):
            return StructuralMutationMode.PROPOSE
        raise CodedPermissionError(
            "share capabilities do not allow structural timeline mutations",
            code="share_capability_required",
        )
    if caps is None or edit_commands_allowed(caps):
        return StructuralMutationMode.APPLY
    if suggestions_allowed(caps):
        return StructuralMutationMode.PROPOSE
    raise CodedPermissionError(
        "share capabilities do not allow structural timeline mutations",
        code="share_capability_required",
    )


def resolve_range_mode(
    caps: list[str] | None,
    range_policy: str,
    requested: str | None = None,
) -> StructuralMutationMode:
    """Apply/propose for ``EditSelectedRange``.

    A guest follows the structural policy on every surface: an Editor applies and
    a Commenter proposes. The host applies from the interactive DAW
    (``range_policy == "apply"``); the host's own MCP/CLI agents always propose.
    """
    if caps is None and range_policy != "apply":
        return StructuralMutationMode.PROPOSE
    return resolve_structural_mode(caps, requested)


def may_decide_exact_range(caps: list[str] | None, range_policy: str) -> bool:
    """Whether ``ApproveEdits`` / ``RejectEdits`` may decide exact range proposals.

    Approving applies the edit, so the interactive host and Editors (any surface)
    may; the host's own MCP/CLI agents may not.
    """
    if caps is None:
        return range_policy == "apply"
    return edit_commands_allowed(caps)


def must_skip_unsure(caps: list[str] | None, ids: object, requested: bool) -> bool:
    """Whether ``ApproveEdits`` must hold the cuts that cover an unsure word.

    The host's CLI, MCP and the Studio Review Queue's Cut all ask for it (``skip_unsure``). A guest
    never gets to choose: a guest approve of more than one edit always
    holds them, so a share link cannot cut unsure words in bulk by leaving the flag off. One
    edit by name still cuts.
    """
    if requested:
        return True
    return caps is not None and isinstance(ids, list) and len(set(map(str, ids))) > 1


def must_skip_unsure_suggested(caps: list[str] | None, requested: bool) -> bool:
    """Whether ``ApplySuggestedActions`` must hold the cuts that cover an unsure word.

    The host's CLI and MCP ask for it (``skip_unsure``) on the all-suggested path and for
    several ids; no Studio verb sends it yet. A guest never gets to choose: every guest apply
    holds them, so a share link cannot cut unsure words in bulk by leaving the flag off.
    """
    return requested or caps is not None


def authorize_pending_update(
    caps: list[str] | None, author: str | None, edit_author: str | None
) -> None:
    """Raise PermissionError unless *caps* / *author* may retime a pending edit.

    Host and Editors retime any pending edit. A Commenter retimes only the
    suggestions its own share made (``edit_author == author``); an edit with no
    author belongs to no guest.
    """
    if caps is None or edit_commands_allowed(caps):
        return
    if suggestions_allowed(caps) and author is not None and edit_author == author:
        return
    raise CodedPermissionError(
        "Commenters may retime only their own suggestions", code="share_capability_required"
    )


def range_reason(
    caps: list[str] | None,
    range_policy: str,
    mode: StructuralMutationMode,
) -> str:
    """Reason code stamped on a selected-range decision."""
    if caps is not None:
        return "guest:range" if mode is StructuralMutationMode.APPLY else GUEST_SUGGEST_REASON
    return "host:range" if range_policy == "apply" else "agent:range"


def structural_mode_from_payload(payload: Mapping[str, Any]) -> StructuralMutationMode:
    """Read injected ``_structural_mode`` (set by DocumentSyncService.submit)."""
    raw = payload.get("_structural_mode", StructuralMutationMode.APPLY.value)
    try:
        return StructuralMutationMode(str(raw))
    except ValueError as exc:
        raise CodedValueError(
            f"invalid _structural_mode: {raw!r}", code="structural_mode_invalid"
        ) from exc
