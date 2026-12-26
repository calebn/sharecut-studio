"""Signed tickets for video parts that a guest's page hands to the host's page (#6041).

A ticket stands in for a bucket's presigned part URL: it names one part of one upload, with
its digest, length and expiry, and only this process can make one. The key lives in memory,
as for export download tickets, so a restarted Studio takes none of the old ones and the guest
asks for new ones. Tickets are never logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import astuple, dataclass
from pathlib import Path

from podcast_mcp.services.record.video_upload_caps import VideoTicketInvalidError

_KEY = secrets.token_bytes(32)


@dataclass(frozen=True)
class PartTicket:
    #: Names the session, the person, the take, the segment and its sha256.
    object_key: str
    #: Belongs to one sha256: a segment replaced by other bytes gets a new upload.
    upload_id: str
    part_number: int
    digest_b64: str
    byte_length: int
    expires: int


def _now() -> float:
    return time.time()


def _sign(workspace: Path, body: str) -> str:
    # The folder is signed but not written into the ticket, which the guest can read.
    message = f"video-part\0{workspace.expanduser().resolve()}\0{body}".encode()
    return hmac.new(_KEY, message, hashlib.sha256).hexdigest()


def mint_part_ticket(
    workspace: Path,
    *,
    object_key: str,
    upload_id: str,
    part_number: int,
    digest_b64: str,
    byte_length: int,
    expires_in: int,
) -> str:
    ticket = PartTicket(
        object_key, upload_id, part_number, digest_b64, byte_length, int(_now()) + expires_in
    )
    fields = json.dumps(astuple(ticket), separators=(",", ":")).encode()
    body = base64.urlsafe_b64encode(fields).decode("ascii")
    return f"{body}.{_sign(workspace, body)}"


def read_part_ticket(workspace: Path, text: str) -> PartTicket:
    """The part *text* is for, once its signature and expiry hold."""
    body, _, signature = text.partition(".")
    if not hmac.compare_digest(signature.encode(), _sign(workspace, body).encode()):
        raise VideoTicketInvalidError("This ticket is not one of this Studio's.")
    ticket = PartTicket(*json.loads(base64.urlsafe_b64decode(body)))
    if _now() > ticket.expires:
        raise VideoTicketInvalidError("This ticket has expired. The guest asks for a new one.")
    return ticket


__all__ = ["PartTicket", "mint_part_ticket", "read_part_ticket"]
