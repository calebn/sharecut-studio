"""SnapshotCache warm hits, FULL projection caching, invalidation, and 2h 30k+ word latency."""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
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
    state_token,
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


def test_full_eviction_never_evicts_same_path_shell_under_slot_or_byte_pressure() -> None:
    # 1. With entries=4 and (ep_a, shell) as oldest, FULL must evict ep_b, never ep_a's shell.
    slot_cache = SnapshotCache(entries=4, bytes_limit=4096, full_entries=1)
    rev = (1, 1, 1, 1, 1)
    shell_a = SnapshotKey("ep_a", rev, 0, "shell", ())
    comments_a = SnapshotKey("ep_a", rev, 0, "comments", ())
    detail_a = SnapshotKey("ep_a", rev, 0, "detail", ())
    shell_b = SnapshotKey("ep_b", (1, 1, 1, 1, 2), 0, "shell", ())
    full_a = SnapshotKey("ep_a", rev, 0, "full", ())
    for key in (shell_a, comments_a, detail_a, shell_b):
        assert slot_cache.put(key, {"k": key.projection})
    assert slot_cache.put(full_a, {"k": "full"})
    assert slot_cache.get(shell_a) is not None
    assert slot_cache.get(detail_a) is not None
    assert slot_cache.get(shell_b) is not None
    assert slot_cache.get(full_a) is not None
    assert slot_cache.get(comments_a) is None

    # 2. If 4 same-path smaller slices exist, FULL evicts an unprotected slice rather than shell.
    summary_a = SnapshotKey("ep_a", rev, 0, "summary", ())
    all_a_cache = SnapshotCache(entries=4, bytes_limit=4096, full_entries=1)
    for key in (shell_a, comments_a, detail_a, summary_a):
        assert all_a_cache.put(key, {"k": key.projection})
    assert all_a_cache.put(full_a, {"k": "full"})
    assert all_a_cache.get(shell_a) is not None
    assert all_a_cache.get(full_a) is not None
    assert all_a_cache.get(comments_a) is None

    # 3. Under tight byte budget across ep_a + ep_b, FULL evicts ep_b and keeps ep_a's shell.
    payload_small = {"v": "x" * 20}
    payload_full = {"v": "y" * 60}
    small_size = len(json.dumps(payload_small, separators=(",", ":")).encode())
    full_size = len(json.dumps(payload_full, separators=(",", ":")).encode())
    tight_cache = SnapshotCache(entries=4, bytes_limit=small_size + full_size + 4, full_entries=1)
    assert tight_cache.put(shell_a, payload_small)
    assert tight_cache.put(shell_b, payload_small)
    assert tight_cache.put(full_a, payload_full)
    assert tight_cache.get(shell_a) is not None
    assert tight_cache.get(full_a) is not None
    assert tight_cache.get(shell_b) is None

    # 4. Oversized attach_wire fails closed without evicting ep_a's shell or dropping encoded FULL.
    tight_cache.attach_wire("ep_a", "full", state_token(full_a), b"z" * (small_size + full_size))
    assert tight_cache.get(shell_a) is not None
    assert tight_cache.get(full_a) is not None


def test_document_snapshot_hits_cache_for_same_service_and_full_projection(
    minimal_project: Path,
) -> None:
    svc = DocumentSyncService.open(minimal_project)
    first_full = svc.document_snapshot(projection="full")
    with patch(
        "podcast_mcp.services.document_sync.projection_assembler.dump_project_projection",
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
    assert first_http.json()["history"]["snapshots"] == []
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
    sample_wav: Path,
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

    # 7. reconcile_pending toggles render_status.reconciliation.pending on warm paths.
    from podcast_mcp.services.pipeline import reconcile_background

    before_rec = fetch("shell")
    assert before_rec["project"]["render_status"]["reconciliation"]["pending"] is False
    assert reconcile_background.reserve_reconcile(minimal_project, "fp-test")
    try:
        during_rec = fetch("shell")
        assert during_rec["project"]["render_status"]["reconciliation"]["pending"] is True
        assert during_rec["state_token"] != before_rec["state_token"]
    finally:
        with reconcile_background._lock:
            reconcile_background._running.discard(reconcile_background._key(minimal_project))
    assert fetch("shell")["project"]["render_status"]["reconciliation"]["pending"] is False

    # 8. Deliver Listen share create / revoke invalidates deliver_empty.listen.
    from podcast_mcp.engines.mastering import MasterTarget
    from podcast_mcp.engines.play_audit import master_fingerprint, write_mastered_hash
    from podcast_mcp.export.render_record import cached_file_sha256, write_export_render
    from podcast_mcp.services.collaboration import ReviewService, ShareService
    from podcast_mcp.services.pipeline import read_export_settings

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.artifacts_dir().mkdir(parents=True, exist_ok=True)
    (ws.project.artifacts_dir() / "premix.wav").write_bytes(sample_wav.read_bytes())
    mastered = ws.project.artifacts_dir() / "mastered.wav"
    mastered.write_bytes(sample_wav.read_bytes())
    ep_wav = ws.project.export_dir() / "episode.wav"
    ep_wav.parent.mkdir(parents=True, exist_ok=True)
    ep_wav.write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(ws.project, minimal_project)
    ws.reload()
    mt = MasterTarget.from_defaults(ws.effective_config())
    write_mastered_hash(ws.project, mt, master_fingerprint(ws.project, mt))
    settings_res = read_export_settings(ws.path)
    write_export_render(
        ws.project,
        ws.project.history.edit_head_id(),
        [ep_wav],
        export_id="exp-1",
        finished_at="2026-12-27T00:00:00Z",
        applied_settings=settings_res.get("settings"),
        mastered_sha256=cached_file_sha256(mastered),
    )
    version_id = str(ReviewService(ws).publish(label="v1")["id"])
    assert version_id
    assert fetch("shell")["project"]["deliver_empty"]["listen"] is True
    created = ShareService(ws).create_for_host(listen=True)
    assert created["tracked"] is True
    after_listen = fetch("shell")
    assert after_listen["project"]["deliver_empty"]["listen"] is False
    assert (
        DocumentSyncService.open(minimal_project).document_snapshot(projection="shell")["project"][
            "deliver_empty"
        ]["listen"]
        is False
    )
    ShareService(ws).revoke(str(created["token"]))
    assert fetch("shell")["project"]["deliver_empty"]["listen"] is True

    # 9. Non-canonical projection names share one cache key.
    svc = DocumentSyncService.open(minimal_project)
    assert svc._snapshot_key("") == svc._snapshot_key("SHELL")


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
                fact is not None
                for recording in cold_payload["project"]["transcript"]["words"]["recordings"]
                for fact in recording["facts"]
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

    # Confirm shell -> detail -> full on the 2h 32k-word episode keeps BOTH shell and full cached.
    svc_2h = DocumentSyncService.open(project_path)
    assert (
        client.get(
            "/api/document/state", params={"path": str(project_path), "phase": "shell"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/document/state", params={"path": str(project_path), "phase": "detail"}
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/document/state",
            params={"path": str(project_path), "phase": "full"},
            headers=identity,
        ).status_code
        == 200
    )
    assert snapshot_cache.get(svc_2h._snapshot_key("shell")) is not None
    assert snapshot_cache.get(svc_2h._snapshot_key("full")) is not None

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


def test_document_sync_service_reuses_workspace_stamp_and_reloads_on_external_writes(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    ws = ProjectWorkspace.open(minimal_project)
    snapshot_cache._data.clear()
    snapshot_cache._by_target.clear()
    snapshot_cache._bytes = 0

    loads = 0
    real_load = ws._store.load

    def counted_load() -> Any:
        nonlocal loads
        loads += 1
        return real_load()

    monkeypatch.setattr(ws._store, "load", counted_load)

    # 1. Fresh DocumentSyncService(ws) after ProjectWorkspace.open() does not reload.
    snap1 = DocumentSyncService(ws).document_snapshot(projection="shell")
    assert loads == 0
    assert snap1["project"]["meta"]["name"] == "test_episode"

    # 2. Fresh DocumentSyncService(ws) after ws.mutate() does not reload.
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("rename", "Rename In-Proc", lambda p: setattr(p.meta, "name", "in_proc_edit"))
    snap2 = DocumentSyncService(ws).document_snapshot(projection="shell")
    assert loads == 0
    assert snap2["project"]["meta"]["name"] == "in_proc_edit"

    # 3. External disk write via another workspace invalidates stamp and triggers reload.
    other = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        other.mutate("ext", "External Write", lambda p: setattr(p.meta, "name", "ext_disk_edit"))
    snap3 = DocumentSyncService(ws).document_snapshot(projection="shell")
    assert loads == 1
    assert snap3["project"]["meta"]["name"] == "ext_disk_edit"

    # 4. Same-inode / restored-mtime raw write (ctime_ns change only) still reloads on fresh service.
    stat = minimal_project.stat()
    raw = minimal_project.read_bytes()
    changed = raw.replace(b"ext_disk_edit", b"raw_disk_edit")
    assert changed != raw and len(changed) == len(raw)
    with minimal_project.open("r+b") as handle:
        handle.write(changed)
    os.utime(minimal_project, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    snap4 = DocumentSyncService(ws).document_snapshot(projection="shell")
    assert loads == 2
    assert snap4["project"]["meta"]["name"] == "raw_disk_edit"


def test_stage_snapshot_entry_skips_duplicate_projection_dependencies_on_read_snapshot(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.document_sync import projection_assembler as assembler

    snapshot_cache._data.clear()
    snapshot_cache._by_target.clear()
    snapshot_cache._bytes = 0

    calls = 0
    real_deps = assembler.projection_dependencies

    def counted_deps(ws: ProjectWorkspace) -> Any:
        nonlocal calls
        calls += 1
        return real_deps(ws)

    monkeypatch.setattr(assembler, "projection_dependencies", counted_deps)
    svc = DocumentSyncService.open(minimal_project)
    snap = svc.document_snapshot(projection="shell")
    assert "project" in snap
    assert calls == 1


def test_words_inputs_invalidates_on_timeline_clip_track_source_and_transcript_changes(
    tmp_path: Path,
) -> None:
    from podcast_mcp.models import ClipMuteRegion, SourceRecording
    from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
    from podcast_mcp.services.document_sync.word_views import words_inputs

    project_path = _create_two_hour_episode(tmp_path / "ep_inputs", words_per_track=10)
    ws = ProjectWorkspace.open(project_path)
    ws.project.timeline.clips.append(
        Clip(
            id="clip-test-1",
            track_id="spk1",
            source_id="spk1",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    )
    base = words_inputs(ws)

    # Clip timing / bounds change invalidates.
    ws.project.timeline.clips[0].timeline_start = 1.5
    assert words_inputs(ws) != base

    base2 = words_inputs(ws)
    ws.project.timeline.clips[0].mute_regions.append(ClipMuteRegion(start_s=1.0, end_s=2.0))
    assert words_inputs(ws) != base2

    base3 = words_inputs(ws)
    ws.project.timeline.clips[0].timing = ClipTiming(steps=[TimingStep(at=5.0, delta_sec=0.1)])
    assert words_inputs(ws) != base3

    base4 = words_inputs(ws)
    ws.project.tracks[0].muted = True
    assert words_inputs(ws) != base4

    base5 = words_inputs(ws)
    ws.project.sources.append(SourceRecording(id="extra", path="raw/spk1.wav", duration_sec=10.0))
    assert words_inputs(ws) != base5

    base6 = words_inputs(ws)
    ws.project.transcripts[0].words[0].ignored = True
    assert words_inputs(ws) != base6

    # Non-crossfade gain/fade/auto_reduction/fade<->cut join edits keep words_inputs identical.
    from podcast_mcp.models import ClipJoinMode

    ws.project.timeline.clips[0].timing = None
    ws.project.timeline.clips[0].mute_regions.clear()
    ws.project.tracks[0].muted = False
    base_clean = words_inputs(ws)
    ws.project.timeline.clips[0].gain_db = -3.0
    assert words_inputs(ws) == base_clean
    ws.project.timeline.clips[0].auto_reduction = False
    assert words_inputs(ws) == base_clean
    ws.project.timeline.clips[0].fade_in_ms = 50
    ws.project.timeline.clips[0].fade_out_ms = 50
    assert words_inputs(ws) == base_clean
    ws.project.timeline.clips[0].join_in_mode = ClipJoinMode.CUT
    assert words_inputs(ws) == base_clean

    # Crossfade join + fade lengths on a crossfade track DO invalidate words_inputs (affect heard_spans).
    ws.project.timeline.clips[0].join_in_mode = ClipJoinMode.CROSSFADE
    after_xfade = words_inputs(ws)
    assert after_xfade != base_clean
    ws.project.timeline.clips[0].fade_in_ms = 120
    assert words_inputs(ws) != after_xfade

    # Switching a second clip with fade_in_ms=0 to CROSSFADE on an already-crossfade track still
    # invalidates (crossfade_ms_at_join uses max(vals) // 2 from the left clip's fade_out_ms).
    ws.project.timeline.clips.append(
        Clip(
            id="clip-test-2",
            track_id="spk1",
            source_id="spk1",
            source_start=10.0,
            source_end=20.0,
            timeline_start=10.0,
            fade_in_ms=0,
            join_in_mode=ClipJoinMode.FADE,
        )
    )
    before_zero_xfade = words_inputs(ws)
    ws.project.timeline.clips[1].join_in_mode = ClipJoinMode.CROSSFADE
    assert words_inputs(ws) != before_zero_xfade

    # time_scale change via timing invalidates.
    before_scale = words_inputs(ws)
    ws.project.timeline.clips[0].timing = ClipTiming(steps=[], drift_ppm=500.0)
    assert words_inputs(ws) != before_scale


def test_word_views_built_from_hits_on_gain_fade_join_and_auto_reduction_submits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.document_sync import projection_mapper as mapper_mod
    from podcast_mcp.services.document_sync.word_views import word_views, words_inputs

    project_path = _create_two_hour_episode(tmp_path / "ep_wv", words_per_track=20)
    proj = load_project(project_path)
    proj.timeline.clips.append(
        Clip(
            id="clip-1",
            track_id="spk1",
            source_id=None,
            source_start=0.0,
            source_end=7200.0,
            timeline_start=0.0,
        )
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj, project_path)
    svc = DocumentSyncService.open(project_path)
    # Seed word_views via a writing shell submit (SplitAtTime).
    svc.submit(
        _make_command(
            "SplitAtTime", {"at_time": 100.0, "track_ids": ["spk1"]}, client_seq=1, command_id="c1"
        ),
        actor=HOST_PERSON,
    )
    spk1_clips = sorted(
        (c for c in svc.ws.project.clips if c.track_id == "spk1"),
        key=lambda c: c.timeline_start,
    )
    left_clip, right_clip = spk1_clips[0], spk1_clips[1]
    left_id, right_id = left_clip.id, right_clip.id
    seeded = words_inputs(svc.ws)
    assert word_views.built_from(str(svc.ws.path.resolve()), seeded) is not None

    # Gain, fade, fade<->cut join, and auto_reduction leave word_views.built_from intact.
    svc.submit(
        _make_command(
            "SetClipGain",
            {"clip_id": left_id, "gain_db": -2.0, "expected": {"gain_db": 0.0}},
            client_seq=2,
            command_id="c2",
        ),
        actor=HOST_PERSON,
    )
    assert words_inputs(svc.ws) == seeded
    svc.submit(
        _make_command(
            "SetClipFade",
            {
                "clip_id": left_id,
                "fade_in_ms": 20,
                "fade_out_ms": 20,
                "expected": {
                    "fade_in_ms": left_clip.fade_in_ms,
                    "fade_out_ms": left_clip.fade_out_ms,
                },
            },
            client_seq=3,
            command_id="c3",
        ),
        actor=HOST_PERSON,
    )
    assert words_inputs(svc.ws) == seeded
    svc.submit(
        _make_command(
            "SetClipJoin",
            {"left_clip_id": left_id, "right_clip_id": right_id, "mode": "cut"},
            client_seq=4,
            command_id="c4",
        ),
        actor=HOST_PERSON,
    )
    assert words_inputs(svc.ws) == seeded
    svc.submit(
        _make_command(
            "SetClipAutoReduction",
            {"clip_id": left_id, "auto_reduction": False, "expected": {"auto_reduction": True}},
            client_seq=5,
            command_id="c5",
        ),
        actor=HOST_PERSON,
    )
    assert words_inputs(svc.ws) == seeded
    assert word_views.built_from(str(svc.ws.path.resolve()), words_inputs(svc.ws)) is not None

    # A subsequent shell snapshot / UndoHistory hits word_views without re-running mapper!
    mapper_calls = 0
    real_mapper = mapper_mod.map_transcript_utterances_to_timeline

    def counted_mapper(*args: Any, **kwargs: Any) -> Any:
        nonlocal mapper_calls
        mapper_calls += 1
        return real_mapper(*args, **kwargs)

    monkeypatch.setattr(mapper_mod, "map_transcript_utterances_to_timeline", counted_mapper)
    assert word_views.built_from(str(svc.ws.path.resolve()), words_inputs(svc.ws)) is not None
    assert mapper_calls == 0


def test_existing_sync_service_skips_reload_after_ws_mutate_but_reloads_on_external_writes(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    ws = ProjectWorkspace.open(minimal_project)
    svc = DocumentSyncService(ws)
    loads = 0
    real_load = ws._store.load

    def counted_load() -> Any:
        nonlocal loads
        loads += 1
        return real_load()

    monkeypatch.setattr(ws._store, "load", counted_load)

    snap0 = svc.document_snapshot(projection="shell")
    assert loads == 0
    assert snap0["project"]["meta"]["name"] == "test_episode"

    # Mutate through the SAME ws -> updated snapshot without calling load_project().
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("rename", "Rename", lambda p: setattr(p.meta, "name", "mutated_in_ws"))
    snap1 = svc.document_snapshot(projection="shell")
    assert loads == 0
    assert snap1["project"]["meta"]["name"] == "mutated_in_ws"
    assert snap1["state_token"] != snap0["state_token"]

    # Another ProjectWorkspace mutating disk still triggers reload.
    other = ProjectWorkspace.open(minimal_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        other.mutate("ext", "External", lambda p: setattr(p.meta, "name", "other_ws_edit"))
    snap2 = svc.document_snapshot(projection="shell")
    assert loads == 1
    assert snap2["project"]["meta"]["name"] == "other_ws_edit"

    # Same-size / restored-mtime raw write (ctime_ns change only) still triggers reload.
    stat = minimal_project.stat()
    raw = minimal_project.read_bytes()
    changed = raw.replace(b"other_ws_edit", b"raw_disk_edit")
    assert changed != raw and len(changed) == len(raw)
    with minimal_project.open("r+b") as handle:
        handle.write(changed)
    os.utime(minimal_project, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    snap3 = svc.document_snapshot(projection="shell")
    assert loads == 2
    assert snap3["project"]["meta"]["name"] == "raw_disk_edit"

    # Explicitly clearing the certificate when ws did not move still triggers reload.
    svc._certificate = (0, 0, 0, 0, 0)
    svc.document_snapshot(projection="shell")
    assert loads == 3
