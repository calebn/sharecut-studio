from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from actors import HOST_AGENT, HOST_PERSON
from fixtures.command_samples import SAMPLES
from podcast_mcp.models import EditDecisionType
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.payloads import validate_payload

HELD_ID = "held-1"


def open_cell(template: Path, tmp_path: Path) -> DocumentSyncService:
    target = tmp_path / "cell"
    shutil.copytree(template.parent, target)
    return DocumentSyncService.open(target / template.name)


def agent_command(
    svc: DocumentSyncService, command_type: str, command_id: str | None = None, **override: Any
) -> DocumentCommand:
    payload = {**SAMPLES[command_type](svc.ws.project), **override}
    extra = {"command_id": command_id} if command_id else {}
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id="agent",
        client_seq=None,
        role="agent",
        **extra,
    )


def hold(
    svc: DocumentSyncService,
    command_type: str = "SetEnvelope",
    command_id: str | None = None,
    **override: Any,
) -> str:
    svc.hold_for_test(
        agent_command(svc, command_type, command_id or f"{HELD_ID}-{command_type}", **override),
        HOST_AGENT,
    )
    return held_items(svc)[-1].id


def held_items(svc: DocumentSyncService) -> list[Any]:
    return [e for e in svc.ws.project.edit_decisions if e.type == EditDecisionType.COMMAND]


def host_reply(
    svc: DocumentSyncService,
    command_type: str,
    *,
    client_id: str = "host",
    command_id: str | None = None,
    **payload: Any,
) -> dict[str, Any]:
    extra = {"command_id": command_id} if command_id else {}
    command = DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id=client_id,
        client_seq=None,
        role="editor",
        **extra,
    )
    return dict(svc.submit(command, actor=HOST_PERSON, intent="apply"))


def host(svc: DocumentSyncService, command_type: str, **payload: Any) -> dict[str, Any]:
    return dict(host_reply(svc, command_type, **payload)["command"]["payload"]["result"])


def envelope_points(svc: DocumentSyncService) -> list[Any]:
    return [
        p for env in svc.ws.project.automation_envelopes if env.track_id == "a" for p in env.points
    ]


def journal(svc: DocumentSyncService, after: int = 0) -> list[dict[str, Any]]:
    return list(svc.store.commands_after(after))


def head_seq(svc: DocumentSyncService) -> int:
    rows = journal(svc)
    return int(rows[-1]["server_seq"]) if rows else 0
