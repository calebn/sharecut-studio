from __future__ import annotations

from actors import HOST_AGENT, HOST_PERSON
from pause_policy_public_helpers import (
    configure,
    defaults,
    project,
    room,
    voice,
    workspace,
    write_wav,
)
from podcast_mcp.models import TranscriptWord
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import (
    INTERACTIVE_COMMAND,
    DocumentCommand,
    DocumentSyncService,
)


def _room(tmp_path, monkeypatch):
    cfg = defaults()
    cfg["tighten"]["speech_energy_guard"].update({"enabled": True, "on_conflict": "review"})
    configure(monkeypatch, cfg)
    result = project(tmp_path, guest="quiet")
    result.transcripts[0].words.insert(1, TranscriptWord(text="um", start=1, end=1.5))
    host = room()
    for start, end in ((0, 0.2), (1.02, 1.46), (5, 5.2)):
        voice(host, start, end)
    write_wav(tmp_path / "raw" / "host.wav", host)
    peer = room(seed=1215)
    voice(peer, 1.1, 1.3)
    write_wav(tmp_path / "raw" / "guest.wav", peer)
    return workspace(result)


def _command(svc, *, action_id="over-peer"):
    target = EditService(svc.ws).selected_range_target(1.0, 1.5, ["host"])
    return DocumentCommand(
        type="EditSelectedRange",
        payload={"action": "cut", "mode": "ripple", "targets": [target.model_dump(mode="json")]},
        client_id="test",
        client_seq=None,
        role="viewer",
        command_id=action_id,
    )


def test_a_human_ripple_over_peer_speech_applies_and_records_what_it_cut(tmp_path, monkeypatch):
    svc = DocumentSyncService.open(_room(tmp_path, monkeypatch).path)
    svc.submit(
        _command(svc), trusted_context=INTERACTIVE_COMMAND, actor=HOST_PERSON, intent="apply"
    )
    (record,) = svc.ws.project.editorial.edit_log
    assert [t["track_id"] for t in record.params["cut_speech"]["tracks"]] == ["guest"]
    assert sorted(record.track_ids) == ["guest", "host"]


def test_a_programmatic_ripple_proposal_over_peer_speech_is_held_not_raised(tmp_path, monkeypatch):
    svc = DocumentSyncService.open(_room(tmp_path, monkeypatch).path)
    assert svc.submit(_command(svc), actor=HOST_AGENT)["ok"]
    [proposal] = svc.ws.project.edit_decisions
    assert (proposal.scope, proposal.review_required) == ("session", True)
    assert "acoustic_review:peer_speech" in proposal.reason
    assert not svc.ws.project.editorial.edit_log
    svc.submit(
        DocumentCommand(
            type="ApproveEdits",
            payload={"ids": [proposal.id]},
            client_id="host",
            client_seq=None,
            role="viewer",
        ),
        trusted_context=INTERACTIVE_COMMAND,
        actor=HOST_PERSON,
        intent="apply",
    )
    (record,) = svc.ws.project.editorial.edit_log
    assert record.decision_ids == [proposal.id]
    assert [t["track_id"] for t in record.params["cut_speech"]["tracks"]] == ["guest"]
