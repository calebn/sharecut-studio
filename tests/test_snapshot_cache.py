"""SnapshotCache warm hits, FULL projection caching, invalidation, and 2h 30k+ word latency."""

from __future__ import annotations

import statistics
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from actors import HOST_PERSON
from podcast_mcp.feed.grounded_copy_store import grounded_copy_path
from podcast_mcp.feed.inputs import feed_path
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.snapshot_cache import (
    SnapshotCache,
    SnapshotKey,
    snapshot_cache,
)
from podcast_mcp.services.jobs import shared_job_manager
from podcast_mcp.services.pipeline import config_store


def _make_command(
    command_type: str,
    payload: dict[str, Any],
    *,
    client_seq: int = 1,
    command_id: str = "cmd-1",
) -> DocumentCommand:
    return DocumentCommand(
        command_id=command_id,
        client_id="viewer-1",
        client_seq=client_seq,
        role="viewer",
        type=command_type,
        payload=payload,
    )


def _create_two_hour_episode(ws_dir: Path, *, words_per_track: int = 8000) -> Path:
    """Create a 4-track 2h episode with 32,000 hydrated transcript words."""
    project = EpisodeProject.create(name="Long Two-Hour Episode", workspace_dir=ws_dir)
    for track_idx in range(4):
        track_id = f"spk{track_idx + 1}"
        clip_id = f"clip-{track_idx + 1}"
        duration = 7200.0
        media = MediaAsset(
            path=f"raw/{track_id}.wav",
            sample_rate=48000,
            channels=1,
            duration_sec=duration,
        )
        clip = Clip(
            id=clip_id,
            track_id=track_id,
            source_id=track_id,
            source_start=0.0,
            source_end=duration,
            timeline_start=0.0,
        )
        project.tracks.append(
            Track(
                id=track_id,
                label=f"Speaker {track_idx + 1}",
                role=TrackRole.DIALOGUE,
                media=media,
                clips=[clip],
            )
        )
        step = duration / words_per_track
        words = [
            TranscriptWord(
                text=f"word{w}",
                start=round(w * step, 3),
                end=round((w + 0.8) * step, 3),
                confidence=0.98,
            )
            for w in range(words_per_track)
        ]
        project.transcripts.append(
            Transcript(
                track_id=track_id,
                words=words,
            )
        )
    project_path = ws_dir / "episode.sharecut"
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project, project_path)
    return project_path


def test_snapshot_cache_bounds_full_projections_and_evicts_full_first() -> None:
    cache = SnapshotCache(entries=3, bytes_limit=2000, full_entries=1)
    shell_a = SnapshotKey("ep_a", (1, 1, 1, 1, 1), 0, "shell", ())
    full_a = replace(shell_a, projection="full")
    full_b = SnapshotKey("ep_b", (1, 1, 1, 1, 2), 0, "full", ())
    detail_a = replace(shell_a, projection="detail")

    assert cache.put(shell_a, {"value": "shell"})
    assert cache.put(full_a, {"value": "full-a"})
    assert cache.get(full_a) == {"value": "full-a"}
    # A second FULL projection replaces/evicts the older FULL slot while keeping shell_a.
    assert cache.put(full_b, {"value": "full-b"})
    assert cache.get(full_a) is None
    assert cache.get(full_b) == {"value": "full-b"}
    assert cache.get(shell_a) == {"value": "shell"}
    # When entries limit triggers eviction, FULL is evicted before smaller projections.
    shell_c = SnapshotKey("ep_c", (1, 1, 1, 1, 3), 0, "shell", ())
    assert cache.put(detail_a, {"value": "detail"})
    assert cache.put(shell_c, {"value": "shell-c"})
    assert cache.get(full_b) is None
    assert cache.get(shell_a) == {"value": "shell"}
    assert cache.get(detail_a) == {"value": "detail"}


def test_document_snapshot_hits_cache_for_same_service_and_full_projection(
    minimal_project: Path,
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    first_full = svc.document_snapshot(projection="full")
    with patch(
        "podcast_mcp.gui.assembler.dump_project_projection",
        side_effect=AssertionError("warm full hit must not reassemble"),
    ):
        second_full = svc.document_snapshot(projection="full")
    assert second_full == first_full


def test_http_state_and_comments_skip_load_project_and_model_validate_on_warm_hits(
    minimal_project: Path,
) -> None:
    client = TestClient(create_app())
    for phase in ("shell", "full", "detail"):
        cold = client.get(
            "/api/document/state", params={"path": str(minimal_project), "phase": phase}
        )
        assert cold.status_code == 200
        with (
            patch(
                "podcast_mcp.project.store.ProjectStore.load",
                side_effect=AssertionError("warm hit loaded project"),
            ),
            patch.object(
                TranscriptWord,
                "model_validate",
                side_effect=AssertionError("warm hit validated TranscriptWord"),
            ),
            patch(
                "podcast_mcp.gui.routes.document._ENCODE_STATE_WIRE",
                side_effect=AssertionError("warm hit re-validated response_model"),
            ),
        ):
            warm = client.get(
                "/api/document/state", params={"path": str(minimal_project), "phase": phase}
            )
        assert warm.status_code == 200
        assert warm.content == cold.content
        assert warm.json() == cold.json()

    cold_comments = client.get("/api/document/comments", params={"path": str(minimal_project)})
    assert cold_comments.status_code == 200
    with patch(
        "podcast_mcp.project.store.ProjectStore.load",
        side_effect=AssertionError("warm comments hit loaded project"),
    ):
        warm_comments = client.get("/api/document/comments", params={"path": str(minimal_project)})
    assert warm_comments.status_code == 200
    assert warm_comments.content == cold_comments.content


def test_http_warm_hit_validates_prepopulated_internal_cache_and_stays_byte_exact(
    minimal_project: Path,
) -> None:
    client = TestClient(create_app())
    # Pre-populate cache via internal Python caller (wire bytes start unset).
    DocumentSyncService.open(minimal_project).document_snapshot(projection="full")
    with patch(
        "podcast_mcp.project.store.ProjectStore.load",
        side_effect=AssertionError("first HTTP read after internal cache must skip load_project"),
    ):
        first_http = client.get(
            "/api/document/state", params={"path": str(minimal_project), "phase": "full"}
        )
    assert first_http.status_code == 200
    # History snapshots field dropped by DocumentStateResponse must still be excluded on HTTP.
    assert "snapshots" not in first_http.json()["history"]
    with patch(
        "podcast_mcp.gui.routes.document._ENCODE_STATE_WIRE",
        side_effect=AssertionError("second HTTP hit must serve stored wire bytes"),
    ):
        second_http = client.get(
            "/api/document/state", params={"path": str(minimal_project), "phase": "full"}
        )
    assert second_http.status_code == 200
    assert second_http.content == first_http.content


def test_http_cache_invalidates_on_edit_external_write_and_dependencies(
    minimal_project: Path,
) -> None:
    client = TestClient(create_app())

    def fetch(phase: str = "shell") -> dict[str, Any]:
        res = client.get(
            "/api/document/state", params={"path": str(minimal_project), "phase": phase}
        )
        assert res.status_code == 200
        return res.json()

    base = fetch("full")

    # 1. Document command edit invalidates both seq and file revision.
    DocumentSyncService.open(minimal_project).submit(
        _make_command("AddComment", {"body": "c1", "author": "host", "timeline_start": 1.0}),
        actor=HOST_PERSON,
    )
    after_edit = fetch("full")
    assert after_edit["server_seq"] == base["server_seq"] + 1
    assert len(after_edit["comments"]) == 1

    # 2. External workspace mutation invalidates even without reload.
    ws = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("rename", "Rename Outside", lambda p: setattr(p.meta, "name", "Renamed Outside"))
    after_ext = fetch("full")
    assert after_ext["project"]["meta"]["name"] == "Renamed Outside"
    assert after_ext["state_token"] != after_edit["state_token"]

    # 3. Journal-only ExternalMutate advances server_seq without modifying episode.sharecut.
    DocumentSyncService.open(minimal_project).publish_document_changed(projection="shell")
    after_seq = fetch("shell")
    assert after_seq["server_seq"] == after_ext["server_seq"] + 1

    # 4. Dependency file creation (feed.xml / grounded_copy.json) invalidates deliver_empty.
    project = load_project(minimal_project)
    fp = feed_path(project)
    fp.write_text("<rss/>", encoding="utf-8")
    after_feed = fetch("shell")
    assert after_feed["project"]["deliver_empty"]["feed"] is False
    assert after_feed["state_token"] != after_seq["state_token"]

    gc = grounded_copy_path(project.workspace_path())
    gc.parent.mkdir(parents=True, exist_ok=True)
    gc.write_text("{}", encoding="utf-8")
    assert fetch("shell")["state_token"] != after_feed["state_token"]

    # 5. Staged effective_config() change invalidates defaults digest.
    token_before_cfg = fetch("shell")["state_token"]
    store = config_store()
    store.apply_patches(minimal_project, {"tighten": {"max_pause_sec": 4.5}})
    assert fetch("shell")["state_token"] != token_before_cfg

    # 6. mix_rebuild_until invalidates mix_rebuild dependency.
    from podcast_mcp.services.jobs.job import Job

    token_before_mix = fetch("shell")["state_token"]
    mgr = shared_job_manager()
    previous_job = mgr._catalog._job
    try:
        mgr._catalog._job = Job(
            id="mix-cache-test",
            project_path=str(minimal_project.resolve()),
            kind="render_preview",
            status="running",
            started_wall_at=time.time(),
        )
        assert fetch("shell")["state_token"] != token_before_mix
    finally:
        mgr._catalog._job = previous_job


def test_host_cache_never_leaks_to_guest_snapshot(minimal_project: Path) -> None:
    svc = DocumentSyncService.open(minimal_project)
    host_full = svc.document_snapshot(projection="full")
    guest = svc.guest_document_state(projection="full")
    assert guest["snapshot"]["state_token"] == host_full["state_token"]
    assert guest["snapshot"] is not host_full
    # Host cache remains untouched after guest unlink_edits runs.
    assert svc.document_snapshot(projection="full") == host_full


def test_two_hour_four_track_warm_state_latency_and_zero_word_validation(
    tmp_path: Path,
) -> None:
    project_path = _create_two_hour_episode(tmp_path / "ep_2h", words_per_track=8000)
    client = TestClient(create_app())

    identity = {"Accept-Encoding": "identity"}
    for phase in ("full", "shell"):
        t0 = time.perf_counter()
        cold = client.get(
            "/api/document/state",
            params={"path": str(project_path), "phase": phase},
            headers=identity,
        )
        cold_elapsed = time.perf_counter() - t0
        assert cold.status_code == 200
        cold_payload = cold.json()
        if phase == "full":
            total_words = sum(
                len(utt.get("words") or [])
                for utt in cold_payload["project"]["transcript"]["utterances"]
            )
            assert total_words == 32000

        warm_times: list[float] = []
        with (
            patch(
                "podcast_mcp.project.store.ProjectStore.load",
                side_effect=AssertionError("warm load"),
            ),
            patch.object(
                TranscriptWord,
                "model_validate",
                side_effect=AssertionError("warm TranscriptWord.model_validate"),
            ),
        ):
            for _ in range(10):
                wt0 = time.perf_counter()
                warm = client.get(
                    "/api/document/state",
                    params={"path": str(project_path), "phase": phase},
                    headers=identity,
                )
                warm_times.append(time.perf_counter() - wt0)
                assert warm.status_code == 200
                assert warm.content == cold.content

        warm_p50 = statistics.median(warm_times)
        speedup = cold_elapsed / max(warm_p50, 1e-9)
        assert speedup >= 10.0, (
            f"{phase}: cold={cold_elapsed:.4f}s warm_p50={warm_p50:.4f}s (speedup={speedup:.1f}x)"
        )

    # Confirm an edit invalidates the warm 32,000-word cache immediately.
    DocumentSyncService.open(project_path).submit(
        _make_command(
            "AddComment", {"body": "edit check", "author": "host", "timeline_start": 5.0}
        ),
        actor=HOST_PERSON,
    )
    updated = client.get("/api/document/state", params={"path": str(project_path), "phase": "full"})
    assert updated.status_code == 200
    assert len(updated.json()["comments"]) == 1
    assert (
        snapshot_cache.get(DocumentSyncService.open(project_path)._snapshot_key("full")) is not None
    )
