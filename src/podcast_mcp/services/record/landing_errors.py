"""Why a take land or discard is refused."""

from __future__ import annotations

from podcast_mcp.services.record.state import LAND_TAKE_OPEN_MSG
from podcast_mcp.util.coded_error import CodedError


class RecordLandingError(CodedError, ValueError):
    """Refuse to land or discard a take."""

    code = "record_land_refused"


class LandBusyError(RecordLandingError):
    """Another process held this room's land lock past the wait."""


class SessionSuggestionClosedError(RecordLandingError):
    """A land into a staged session that was accepted or skipped (``code`` ``session_suggestion_closed``)."""

    code = "session_suggestion_closed"


class InsertAnchorTakenError(RecordLandingError):
    """A second pending insert session at one spot (``code`` ``insert_anchor_taken``)."""

    code = "insert_anchor_taken"


class TakeAlreadyPlacedError(RecordLandingError):
    """Discard of a take an accepted session already placed (``code`` ``take_already_placed``)."""

    code = "take_already_placed"


class TakeNotLastError(RecordLandingError):
    """Discard of a take that is not the last of a session that starts the episode."""

    code = "take_not_last"


class RecordTakeOpenError(RecordLandingError):
    """Host land refused while a take is recording or paused (``code`` ``take_open``)."""

    code = "take_open"

    def __init__(self) -> None:
        super().__init__(LAND_TAKE_OPEN_MSG)
