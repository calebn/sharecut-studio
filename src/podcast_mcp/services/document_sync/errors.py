"""Document sync errors."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic import ValidationError

from podcast_mcp.edits.comments import COMMENT_BODY_MAX
from podcast_mcp.models import FADER_MAX_DB, FADER_MIN_DB
from podcast_mcp.util.coded_error import CodedError, CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.document_sync.commands import DocumentCommand


class DocumentConflictError(CodedError, ValueError):
    """Raised when a command target no longer exists (offline rebase conflict).

    ``code`` is ``document_conflict`` unless a stale-target ``CodedError`` passes its own
    (for example ``history_stale``), which the HTTP adapter sends as
    ``X-Sharecut-Error-Code``.
    """

    code = "document_conflict"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message, code=code)
        self.conflict = True

    @classmethod
    def wrapping(cls, cause: CodedError, *, code: str | None = None) -> DocumentConflictError:
        """Wrap a refusal about a moved target, retaining its host diagnostic and effective code."""
        return cls(str(cause), code=code)


class DocumentSequenceConflictError(DocumentConflictError):
    """``(client_id, client_seq)`` or ``command_id`` already names a different edit (#377)."""


# A command whose target has gone (a clip, track, comment or edit deleted since the client
# read it) is an offline-rebase conflict, not a bad request. Decided by the refusal's code,
# never by its wording. A crop worked out over one that has been changed since is the same, and so is a
# time in a part of the show that has been cut, an effect that is no longer where it was, and a new
# name for a camera that got another one.
_MISSING_TARGET_CODES = frozenset(
    {
        "track_has_no_media",
        "crop_changed",
        "camera_name_changed",
        "times_cut",
        "times_unknown",
        "effect_changed",
    }
)


def names_missing_target(exc: BaseException) -> TypeGuard[CodedError]:
    """True for a ``CodedError`` whose code says its target no longer exists or changed."""
    if not isinstance(exc, CodedError):
        return False
    return exc.code.endswith("_not_found") or exc.code in _MISSING_TARGET_CODES


CODED_PAYLOAD_TYPES = frozenset(
    {
        "SuppressBleed",
        "SuppressLowAudibility",
        "FillRoomTone",
        "ApplyEditPlan",
        "ShortenWordGaps",
        "StripSilence",
        "ProposeTighten",
        "MoveClips",
        "AddComment",
        "UpdateComment",
        "ResolveComment",
        "DeleteComment",
        "AddReply",
        "SetActionDone",
        "AddAction",
        "AddTrack",
        "SetTrackMeta",
        "SetTrackFader",
        "SetTrackMute",
        "RemoveTrack",
        "ReorderTrack",
        "ApproveSocialClips",
        "RejectSocialClips",
        "UpdatePendingEdit",
        "RestoreHistory",
        "SaveSnapshot",
        "RenameSnapshot",
        "DeleteSnapshot",
        "UndeleteSnapshot",
        "SetProgramMode",
        "SetDirectorParams",
        "SetCameraWide",
        "SetCameraFollows",
        "SetCameraLabel",
        "PinShot",
        "UnpinShots",
        "SetShotAngle",
        "MarkShotsReviewed",
        "AddOverlay",
        "MoveOverlay",
        "TrimOverlay",
        "UpdateOverlay",
        "RemoveOverlay",
        "SetShotFraming",
        "SetCameraFraming",
        "AutoFrameShots",
        "SetCaptions",
        "SetVideoColors",
        "SetVideoFont",
        "SetOutputs",
        "ApplyTranscriptCleanup",
        "VerifyTranscript",
    }
)


def coded_payload_error(command_type: str, exc: ValidationError) -> CodedValueError:
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    if (
        command_type == "SetTrackFader"
        and errors
        and all(
            err["loc"] == ("fader_db",)
            and err["type"] in ("greater_than_equal", "less_than_equal", "finite_number")
            for err in errors
        )
    ):
        return CodedValueError(
            f"fader_db must be between {FADER_MIN_DB:g} and {FADER_MAX_DB:g} dB",
            code="out_of_range",
        )
    if (
        command_type == "MoveClips"
        and errors
        and all(err["loc"] == ("clips",) and err["type"] == "too_short" for err in errors)
    ):
        return CodedValueError(
            "clips must be a non-empty list. Pass at least one clip to move.",
            code="missing_argument",
        )
    if (
        command_type in ("AddComment", "UpdateComment", "AddReply")
        and errors
        and all(err["loc"] == ("body",) and err["type"] == "string_too_long" for err in errors)
    ):
        kind = "reply" if command_type == "AddReply" else "comment"
        return CodedValueError(
            f"{kind} body exceeds {COMMENT_BODY_MAX} characters", code="text_too_long"
        )
    problems = "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or 'payload'}: {err['msg']}" for err in errors
    )
    return CodedValueError(f"{command_type}: {problems}", code="invalid_payload")


def _edit_key(command_type: str, payload: dict[str, Any]) -> str:
    """Canonical edit comparison key: type + payload excluding stored ``result``."""
    body = {key: value for key, value in payload.items() if key != "result"}
    if command_type == "StripSilence":
        from podcast_mcp.services.document_sync.payloads import validate_payload

        body = dict(validate_payload(command_type, body))
    return json.dumps(
        {"type": command_type, "payload": body}, sort_keys=True, separators=(",", ":")
    )


def same_command_edit(row: Mapping[str, Any], command: DocumentCommand) -> bool:
    return _edit_key(str(row["type"]), dict(row["payload"])) == _edit_key(
        command.type, command.payload
    )
