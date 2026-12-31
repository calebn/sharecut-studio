"""Tests proving all 6 services/media/* modules route project writes through submit_system (#3115)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from podcast_mcp.engines.speaker_split import SpeakerAttribution
from podcast_mcp.ingest.consolidate import ConsolidateResult
from podcast_mcp.models import (
    Clip,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.project.transcript_context import ReplacementRule, TranscriptContext
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.document_sync import (
    SYSTEM_MUTATION,
    DocumentSyncService,
    submit_system_mutation,
)
from podcast_mcp.services.media import proxy_variants
from podcast_mcp.services.media.ingest import IngestService
from podcast_mcp.services.media.proxy_media import (
    delete_proxy_objects_if_unused,
    upload_track_proxy_to_object_store,
)
from podcast_mcp.services.media.review_media import (
    delete_object_store_object_if_unused,
    ensure_version_mp3,
    upload_review_version_to_object_store,
)
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService
from podcast_mcp.util.object_store import ObjectStoreConfig


def _assert_system_row(row: dict[str, Any], *, client_id: str, label: str, projection: str) -> None:
    assert row["type"] == SYSTEM_MUTATION
    assert row["client_id"] == client_id
    assert row["role"] == "agent"
    assert row["payload"] == {"label": label, "projection": projection}
    audit = row["audit"]
    assert audit["actor_kind"] == "system"
    assert audit["outcome"] == "applied"
    assert audit["file_before"] != audit["file_after"]


def test_system_submit_evaluates_cert_stale_inside_transaction_and_preserves_nested_tx(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    seen_inside_lock: list[bool] = []
    original_transaction = svc.ws.transaction

    def observe_transaction(*, force_reload_if: Any = None):
        assert force_reload_if is not None
        seen_inside_lock.append(True)
        return original_transaction(force_reload_if=force_reload_if)

    monkeypatch.setattr(svc.ws, "transaction", observe_transaction)

    # Mutate file externally while svc keeps its old certificate.
    external = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        external.mutate(
            "before external",
            "after external",
            lambda p: setattr(p.timeline, "duration_sec", 42.0),
        )
    reset_write_counts_for_tests()

    svc.submit_system(
        "reload under lock",
        lambda p: setattr(p.meta, "name", "Adopted"),
        mode="save",
        client_id="system:cert",
    )
    assert seen_inside_lock == [True]
    reloaded = load_project(minimal_project)
    assert reloaded.timeline.duration_sec == 42.0
    assert reloaded.meta.name == "Adopted"

    # Re-entrant call inside ws.transaction() must NOT reload or wipe unsaved in-memory edits.
    svc2 = DocumentSyncService.open(minimal_project)
    svc2._certificate = (0, 0, 0, 0, 0)
    with svc2.ws.transaction() as current:
        current.meta.name = "InTx"
        submit_system_mutation(
            svc2.ws,
            "nested save",
            lambda _p: None,
            mode="save",
            client_id="system:nested",
        )
        assert current.meta.name == "InTx"
    assert load_project(minimal_project).meta.name == "InTx"


def test_review_media_routes_all_writes_through_submit_system(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewService(ws).publish(label="v1")
    ver_id = str(ver["id"])

    # Drop mp3_relpath + file so ensure_version_mp3 has real work to encode and mutate.
    mp3_path = art / "review" / ver_id / "mix.mp3"
    mp3_path.unlink(missing_ok=True)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate(
            "before clear mp3",
            "after clear mp3",
            lambda p: setattr(get_version(p, ver_id), "mp3_relpath", None),
        )
    before_seq = DocumentSyncService.open(minimal_project).store.commands_after(0)[-1]["server_seq"]

    reset_write_counts_for_tests()
    encoded = ensure_version_mp3(ws, ver_id)
    assert encoded.is_file()
    assert write_counts() == {"dispatcher": 1}

    fake_store = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="test-bucket",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.review_media.ObjectStoreClient",
        lambda _cfg: fake_store,
    )
    reset_write_counts_for_tests()
    key = upload_review_version_to_object_store(ws, ver_id, object_store=cfg)
    assert key is not None
    assert write_counts() == {"dispatcher": 1}

    reset_write_counts_for_tests()
    assert delete_object_store_object_if_unused(ws, ver_id, object_store=cfg) is True
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(int(before_seq))
    assert len(rows) == 3
    _assert_system_row(
        rows[0], client_id="system:review_media", label="encode review mp3", projection="full"
    )
    _assert_system_row(
        rows[1],
        client_id="system:review_media",
        label="object store upload review mp3",
        projection="full",
    )
    _assert_system_row(
        rows[2],
        client_id="system:review_media",
        label="clear object store review key",
        projection="full",
    )


def test_ingest_consolidate_routes_through_submit_system(
    minimal_project: Path, sample_wav: Path
) -> None:
    assert write_guard_mode() == "strict"
    ws = ProjectWorkspace.open(minimal_project)
    audio_dir = ws.project.workspace_path() / "raw"
    audio_dir.mkdir(parents=True, exist_ok=True)
    host_wav = audio_dir / "host.wav"
    host_wav.write_bytes(sample_wav.read_bytes())

    reset_write_counts_for_tests()
    applied = IngestService(ws).apply_consolidated_tracks(
        ConsolidateResult(
            speaker_tracks={"Host": host_wav},
            alignments=[],
            cross_speaker_offsets={},
        )
    )
    assert applied.track_ids == ["host"]
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 1
    _assert_system_row(
        rows[0], client_id="system:ingest", label="ingest consolidate", projection="full"
    )


def test_proxy_variants_and_proxy_media_route_through_submit_system(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    proj = load_project(minimal_project)
    raw = proj.workspace_path() / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=1.0),
        )
    ]
    proj.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=1.0, timeline_start=0.0)
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    reset_write_counts_for_tests()
    generation = proxy_variants.ensure_proxy_manifest(ws)
    assert generation.tracks["host"].chunk_count >= 1
    assert write_counts() == {"dispatcher": 1}

    fake_store = MagicMock()
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="test-bucket",
        access_key_id="k",
        secret_access_key="s",
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.proxy_media.ObjectStoreClient",
        lambda _cfg: fake_store,
    )
    reset_write_counts_for_tests()
    prefix = upload_track_proxy_to_object_store(ws, "host", object_store=cfg)
    assert prefix is not None
    assert write_counts() == {"dispatcher": 1}

    reset_write_counts_for_tests()
    assert delete_proxy_objects_if_unused(ws, "host", object_store=cfg) is True
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 3
    _assert_system_row(
        rows[0], client_id="system:proxy", label="save proxy manifest", projection="shell"
    )
    _assert_system_row(
        rows[1],
        client_id="system:proxy",
        label="object store upload track proxy",
        projection="shell",
    )
    _assert_system_row(
        rows[2],
        client_id="system:proxy",
        label="clear object store proxy keys",
        projection="shell",
    )


def test_transcript_precorrect_routes_through_named_command(minimal_project: Path) -> None:
    assert write_guard_mode() == "strict"
    proj = load_project(minimal_project)
    proj.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="teh", start=0.0, end=0.2)],
        )
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    svc = TranscriptPrecorrectService(ws)
    svc.set_context(TranscriptContext(replacements=[ReplacementRule("teh", "the", "word")]))

    reset_write_counts_for_tests()
    outcome = svc.precorrect(dry_run=False)
    assert outcome["glossary_applied"] == 1
    assert write_counts() == {"dispatcher": 1}

    journal = DocumentSyncService.open(minimal_project).store.commands_after(0)
    rows = [row for row in journal if row["type"] == "PrecorrectTranscript"]
    assert len(rows) == 1
    assert rows[0]["payload"] == {
        "result": {"report_id": outcome["report_id"], "report_version": 1}
    }
    assert rows[0]["command_id"] == outcome["command_id"]
    assert outcome["report_status"] == "available"
    assert outcome["report"]["glossary"]["count"] == 1


def test_speaker_service_routes_all_four_writers_through_submit_system(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert write_guard_mode() == "strict"
    proj = load_project(minimal_project)
    raw = proj.workspace_path() / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "host.wav").write_bytes(sample_wav.read_bytes())
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=2.0),
        )
    ]
    proj.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=2.0, timeline_start=0.0)
    ]
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    speaker_svc = SpeakerService(ws)

    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.label_track_home_speaker",
        lambda p, *_a, **_k: (setattr(p.meta, "name", "Gated"), {"words_suppressed": 1})[1],
    )
    reset_write_counts_for_tests()
    assert speaker_svc.gate_track(dry_run=False)["words_suppressed"] == 1
    assert write_counts() == {"dispatcher": 1}

    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.run_speaker_attribution",
        lambda p, *_a, **_k: (setattr(p.meta, "name", "Attributed"), {"attributions_changed": 1})[
            1
        ],
    )
    reset_write_counts_for_tests()
    assert speaker_svc.attribute(dry_run=False)["attributions_changed"] == 1
    assert write_counts() == {"dispatcher": 1}

    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.resolve_speaker_backend",
        lambda name=None: SimpleNamespace(name=lambda: "mock-non-dummy"),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.SampleScratch.decode",
        lambda *_a, **_k: MagicMock(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.attribute_speakers",
        lambda *_a, **_k: SpeakerAttribution(2, 1.0, (), "mock-non-dummy", "cluster"),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.split_track_by_speaker",
        lambda p, *_a, **_k: (
            setattr(p.meta, "name", "Split"),
            {"lanes": [{"track_id": "host"}, {"track_id": "host_2"}]},
        )[1],
    )
    reset_write_counts_for_tests()
    split_out = speaker_svc.split_speakers("host", speaker_count=2, dry_run=False)
    assert split_out["history_head_id"] == ws.project.history.head_id()
    assert write_counts() == {"dispatcher": 1}

    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.move_lane_span",
        lambda p, *_a, **_k: (setattr(p.meta, "name", "Moved"), {"moved": True})[1],
    )
    reset_write_counts_for_tests()
    move_out = speaker_svc.move_lane_span("host", "host_2", source_start=0.0, source_end=0.5)
    assert move_out["moved"] is True
    assert write_counts() == {"dispatcher": 1}

    rows = DocumentSyncService.open(minimal_project).store.commands_after(0)
    assert len(rows) == 4
    _assert_system_row(rows[0], client_id="system:speaker", label="speaker gate", projection="full")
    _assert_system_row(
        rows[1], client_id="system:speaker", label="speaker attribute", projection="full"
    )
    _assert_system_row(
        rows[2], client_id="system:speaker", label="split speakers", projection="full"
    )
    _assert_system_row(
        rows[3], client_id="system:speaker", label="move lane span", projection="full"
    )


def test_gui_schemas_and_media_modules_import_without_starlette() -> None:
    """Importing gui.schemas and migrated media services must not pull in starlette.

    frontend-suite runs scripts/export_project_types.py in a minimal Python env without
    starlette installed; top-level document_sync imports in services/media/* would drag in
    starlette through document_sync -> document.episode -> media_store -> body_limits.
    """
    probe = """
import sys

class _BlockStarlette:
    def find_spec(self, name, path, target=None):
        if name == "starlette" or name.startswith("starlette."):
            raise ModuleNotFoundError("No module named 'starlette'")
        return None

sys.meta_path.insert(0, _BlockStarlette())
import podcast_mcp.gui.schemas
import podcast_mcp.services.media.ingest
import podcast_mcp.services.media.proxy_media
import podcast_mcp.services.media.proxy_variants
import podcast_mcp.services.media.review_media
import podcast_mcp.services.media.speaker
import podcast_mcp.services.media.transcript_precorrect
print("OK without starlette")
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK without starlette"
