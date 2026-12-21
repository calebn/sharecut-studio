from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SavedDocumentCommand(BaseModel):
    """A document-sync command saved on the same commit that applied it.

    The document-sync journal (``document.db``) is written outside the
    project-file commit, so a crash between the two can leave an edit
    applied to the project with no journal row to make a retry idempotent.
    Recording the command here, inside the same atomic commit as the
    project mutation it produced, lets the next ``submit`` reconcile the
    journal before applying anything else. See #575.

    ``payload`` is the command payload as sent, unredacted. Guests never see it
    (``ProjectView`` is an allowlist and ``sanitize_guest_project_view`` has no
    ``document_sync`` branch). Any path that dumps ``EpisodeProject`` for another
    audience (an export, a backup, a debug endpoint) must drop ``document_sync`` or
    reduce it the way ``sanitize_guest_document_event`` reduces ``command`` to ``{type}``.
    ``podcast info`` omits it.
    """

    command_id: str
    client_id: str
    client_seq: int | None = None
    role: str
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    causation_id: str | None = None
    base_server_seq: int = Field(ge=0)


class DocumentSyncSection(BaseModel):
    last_command: SavedDocumentCommand | None = None
    # Keep retry keys in the same commit as the post, outside editable history snapshots.
    guest_post_receipts: dict[str, bool] = Field(default_factory=dict)
