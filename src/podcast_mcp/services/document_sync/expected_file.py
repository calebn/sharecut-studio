"""Client-file precondition guard (``expected_file`` → 409 ``client_outdated``)."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from pydantic import BaseModel, Field, StrictInt
from typing_extensions import TypedDict

from podcast_mcp.services.document_sync.errors import DocumentConflictError

CLIENT_OUTDATED_CODE = "client_outdated"

# Largest integer JavaScript represents losslessly in IEEE-754 float64 (2^53 - 1).
_MAX_SAFE_JS_INT = (1 << 53) - 1


class FileStampWire(TypedDict):
    """Wire shape of ``episode.sharecut``'s ``{mtime_ns, size}`` stamp."""

    mtime_ns: int
    size: int


class FileStampBody(BaseModel):
    """Client's last observed ``episode.sharecut`` file stamp (``{mtime_ns, size}``)."""

    model_config = {"extra": "forbid"}

    mtime_ns: StrictInt = Field(ge=0)
    size: StrictInt = Field(ge=0)


def expected_file_wire(stamp: FileStampBody | None) -> FileStampWire | None:
    """Convert a validated ``FileStampBody`` into the wire dict carried on ``DocumentCommand``."""
    return None if stamp is None else {"mtime_ns": stamp.mtime_ns, "size": stamp.size}


def same_file_stamp(
    expected: FileStampWire | Mapping[str, int],
    current: FileStampWire | Mapping[str, int],
) -> bool:
    """Compare wire ``{mtime_ns, size}`` stamps, tolerating JS float64 round-trip on ``mtime_ns``.

    Epoch ``mtime_ns`` (~1.8e18) exceeds ``Number.MAX_SAFE_INTEGER`` (2^53 - 1). A browser
    parses the JSON integer into an IEEE-754 float64 and serializes it back as the shortest
    decimal for ``float(mtime_ns)`` (``~256 ns`` step, the same precision
    ``gui/web/src/document/cursor.ts`` compares at). Accepting exact integer equality or the
    exact float64 round-trip lets browser and Python callers both match without false 409s.
    """
    if expected["size"] != current["size"]:
        return False
    exp_ns = expected["mtime_ns"]
    cur_ns = current["mtime_ns"]
    if exp_ns == cur_ns:
        return True
    if cur_ns <= _MAX_SAFE_JS_INT:
        return False
    cur_f = float(cur_ns)
    return exp_ns in (int(cur_f), int(Decimal(repr(cur_f))))


def check_expected_file(
    expected_file: FileStampWire | Mapping[str, int] | None,
    current_file: FileStampWire | Mapping[str, int] | None,
) -> None:
    """Refuse with 409 ``client_outdated`` when ``expected_file`` does not match the file on disk."""
    if expected_file is None:
        return
    if current_file is None or not same_file_stamp(expected_file, current_file):
        raise DocumentConflictError(
            "The project changed on disk since your view loaded. Reload and try again.",
            code=CLIENT_OUTDATED_CODE,
        )
