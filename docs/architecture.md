# Architecture

## Layers

```mermaid
flowchart BT
    CLI["CLI (cli/)"] --> Services["Services (services/)"]
    MCP["MCP (mcp/)"] --> Services
    GUI["GUI (gui/)"] --> Services
    Services --> Domain["Domain (pipeline, edits, effects, clips, ingest, feed, export)"]
    Services --> Segments["Segments (segments/)"]
    Services --> Engines["Engines (engines/)"]
    Services --> Project["Project (project/)"]
    Services --> Config["Config (config/)"]
    Domain --> Engines
    Domain --> Models["Models (models/)"]
    Segments --> Models
    Flow["pipeline / edits / engines"] --> Project
    Project --> Models
    Models --> Util["Util (util/)"]
    Config --> Util
    Relay["Relay (podcast_relay)"] --> Util
```

Detailed per-module ownership notes live in [layer-reference.md](layer-reference.md); frontend architecture lives in [gui-viewer.md](gui-viewer.md). Package `__init__.py` files stay empty (`project`, `config`, `services`) or resolve public exports lazily (`edits`, service contexts) so imports remain cheap and cycle-free (`tests/test_import_direction.py`).

1. **Models** (`podcast_mcp.models`) — Pure Pydantic schemas with zero I/O. `TranscriptWords` bumps an in-memory revision (`models/words_revision.py`) on in-place edits so `Transcript.memoize_words` never keys on `id()`.
2. **Util** (`podcast_mcp.util`) — Logging, FFmpeg/model asset resolution, bounded caches, hashing, project/render locks, SQLite helpers, and `host_platform.py`.
3. **Engines** (`podcast_mcp.engines`) — FFmpeg wrappers, transcription, `.wfpk` waveform pyramids, `SessionTimeline` (`session_timeline.py`), track level profiles (`level_profile.py`), audio audit & same-room bleed echo (`audio_audit.py`, `bleed_echo.py`), transcript reconciliation (`transcript_reconcile.py`), sample grids (`track_grid.py`), `MediaSeek` (`media_seek.py`), camera frame mapping (`camera_frame.py`), and multicam director (`video_director.py`).
4. **Edits** (`podcast_mcp.edits`) — Pure editorial logic (`inaudible_cuts`, `tighten`, `transcript_cuts`, `bleed_restore_targets`, `cut_placement`, `SessionAir`, `edit_plan`, `decision_updates`, `clip_fades`, `transcript_replace`, `transcript_timing`, `program_remap`, `comment_remap`, `interval_remap`). Cut modules keep all imports at module top (`tests/test_cut_module_imports.py`).
5. **Effects / Clips / Ingest / Feed / Export / Segments** (`podcast_mcp.{effects,clips,ingest,feed,export,segments}`) — Domain packages for processing presets, social clips, multitrack ingest, RSS feeds/artwork, deliverable export, and the `SegmentStore` library (`PODCAST_CONFIG_DIR/segments/`).
6. **Pipeline** (`podcast_mcp.pipeline`) — Registered production steps and `PipelineRunner` (`--from` / `--only`).
7. **Services** (`podcast_mcp.services`) — Shared orchestration with workspace locks and undo history across CLI, MCP, and GUI.
8. **Adapters** (`podcast_mcp.{cli,mcp,gui}`) — Parse requests and format output only (`mcp/serialize.py` handles Pydantic/dataclass serialization). While a Studio server serves a project, CLI commands hand off to it (`cli/handoff.py` -> `gui/routes/handoff.py`) so Studio stays the single writer; GUI media and pipeline routes delegate to `PlayService` and `PipelineService` rather than reimplementing paths.
9. **Extensions & Relay** (`podcast_mcp.extensions`, `podcast_relay`) — `extensions/loader.py` soft-loads `ExtensionBackend` entry points (`importlib.metadata.entry_points(group="podcast_mcp.extensions")`, gated by `PODCAST_EXTENSIONS`; [extensions.md](extensions.md)). `podcast_relay` (`src/podcast_relay/`) is the separate reverse-tunnel edge package importing `podcast_mcp.util` only (`util/relay_protocol/`); `podcast_mcp` never references `podcast_relay` (`tests/test_service_boundaries.py::test_podcast_mcp_never_references_podcast_relay`).
10. **Project & Config** (`podcast_mcp.{project,config}`) — Atomic load/save (`project/io.py`), structural pre-commit checks (`project/invariants.py`), three-way save merges (`project/merge.py`), history/undo snapshots (`project/history/`), and shipped/episode config defaults (`config/defaults.py`, `EffectiveConfig`).

`episode.sharecut` v2 is the single source of truth ([episode-format-v2.md](episode-format-v2.md)), alongside `artifacts/` (rendered WAVs, waveforms, JSON intermediates), `export/`, and user config (`prefs.yaml` and show/segment files under `PODCAST_CONFIG_DIR`). See [persistence.md](persistence.md).

### Host platform

Platform facts live in `util/host_platform.py::HostPlatform` via `host_platform.current()` ([contributing.md § Host platform](contributing.md#host-platform)). Direct `sys.platform`, `os.name`, and `platform.*` probes are banned outside allowlists (Ruff `TID251`, `tests/test_host_platform_guard.py`). Hosts where `can_host_tunnel` is false (`ios`, `unknown`) fail closed and never launch the Studio outbound relay tunnel.

### Durable storage

- **SQLite stores** (`services/session_sync/`, `services/collaboration/`) use `util/sqlite_open.py`, `util/sqlite_wal.py`, and `util/sqlite_tx.py`: external lock DBs require rollback `DELETE` mode, while operational stores use WAL with `busy_timeout_ms=5000` (`DEFAULT_BUSY_TIMEOUT_MS`) and `retry_access_denied` (default `10.0 s`) for Windows sharing/WinError 5 retries.
- **Registry privacy** uses `util/registry_backup.py`, `util/registry_backup_posix.py`, `util/registry_cleanup.py`, and `util/registry_backup_windows.py::registry_scope`.
- **Host path isolation:** `TimelineService.list_clips` emits opaque workspace-scoped HMAC keys (`rec_<16 hex>` via `engines/clips_trim_roll.py::recording_key`, derived from workspace and relative recording path without `clip.id` so clips sharing a file share one key), and `services/collaboration/share_sanitize.py::sanitize_guest_project_view` (invoked by `services/document_sync/guest_deltas.py`) strips host filesystem paths from guest projections. `EpisodeProject` stores media paths relative to the episode workspace (`util/workspace_paths.py`: `workspace_relpath`, `resolve_within`, `resolve_under_workspace`), while host-local durable stores (`services/collaboration/share_registry.py`, `services/app/recent_projects.py`) persist project/workspace paths relative to `HOME` (`container_root()`) via `util/host_platform.py` (`to_stored` / `from_stored`) so rows survive `app_container=True` iOS container moves.

### Progress

Long-running operations open `progress_task` (`ProgressTask` / `ProgressReporter`) from `podcast_mcp.util.progress`; CLI binds via `cli/progress.py` (`compose_progress` + `bind_progress`), MCP via `util/progress/sinks.py`, and Studio jobs/SSE via `JobProgressReporter`, `AgentJobFanInReporter`, and `SsePublishReporter` (`services/jobs/reporter.py`, wired via `gui/job_events.py` and `gui/server.py::_register_progress_sinks`). Progress obligations and exceptions live in `contracts/progress-exemptions.json` and `contracts/progress-richness.json`, enforced by `tests/test_progress_compliance.py` ([progress.md](progress.md)).

### Service contexts

`src/podcast_mcp/services/` is partitioned into 12 bounded contexts (`tests/test_service_boundaries.py`), each exposing a lazy public facade (`__init__.py` `__getattr__`) with `_ADAPTER_EXCEPTIONS = {}` — adapters and external contexts import only the owning context's facade:

| Context | Owns |
| --- | --- |
| `app` | `ProjectWorkspace` lifecycle/locks, history transactions, `FanoutHub`, GUI launch/assets, recent projects |
| `collaboration` | Review shares, share capability ACLs, SQLite share registry, relay tunnel supervision |
| `document` | Domain facades (`EditService`, `TimelineService`, `TranscriptService`, `AnalysisService`, `PlayService`), feed/segment/export operations |
| `document_sync` | Typed document commands, `SnapshotCache`, `ProjectionAssembler`, `projection_delta`, replay journal |
| `jobs` | Serialized per-project job slots (`JobManager`, `JobCatalog`), SSE event fan-out (`events.py`), held export/pipeline runners |
| `media` | Ingest, proxy variants/originals, storage release/restore, waveform serving, video proxy/render |
| `pipeline` | Pipeline orchestration, model facade, preview rerender, background transcript reconcile (`reconcile_background.py`) |
| `record` | Live recording rooms, participant consent, upload/landing locks (`upload_lock.py`, `landing_lock.py`) |
| `remote_mcp` | Capability-scoped remote MCP tool exposure and rate limits for shared sessions |
| `session_sync` | UI session state, playhead/selection, host binding auth |
| `share_auth` | Guest share token/magic auth and leases |
| `support` | `podcast doctor`, sanitized diagnostics bundles (`DiagnosticsService`), config checks |

Document split modules (`edit.py`, `timeline.py`, `analysis.py`, `transcript.py`, `service_base.py`, `suggested_actions.py`) stay `<= 850` lines; `play*.py`, `edits/tighten/*.py`, and `engines/ffmpeg/**/*.py` stay `<= 800` lines; document facades (`EditService`, `TimelineService`, `TranscriptService`, `AnalysisService`) stay under `40` public methods (`tests/test_module_size_budget.py`, `PlayService` holds 23); typed result contracts are enforced by `tests/test_service_result_types.py`.

### Jobs

`services/jobs/manager.py` serializes long work per project using bounded slots (`JobCatalog`) and publishes progress over per-job SSE queues (`services/jobs/events.py`, `gui/job_events.py`). Held pipeline/export jobs (`held_run_job.py`, `held_export_job.py`) release the project lock during long FFmpeg renders and reconcile concurrent edits via `ProjectWorkspace.save_merged()` (`project/merge.py`). `start_export` and `held_export_job` wait up to `120.0 s` (`EXPORT_PREVIEW_WAIT_S`, polling at `0.1 s` `RECONCILE_POLL_S`) for any active background transcript reconcile before admitting export.

## Data flow

1. **Ingest** (`ingest/`, `services/media/`) probes recordings, validates alignment, and creates timeline clips + sources.
2. **Transcribe** (`engines/transcribe.py`, `word_align.py`) produces source-clock `TranscriptWord` lists per track.
3. **Analyze & Clean** (`pipeline/`, `audio_audit.py`, `bleed_echo.py`, `debleed_*`) measures levels/bleed and renders cleanup stems.
4. **Edit** (`edits/`, `services/document/edit.py`, `timeline.py`) cuts/moves clips, records `AppliedEditRecord`, syncs transcripts, and pushes `document_sync` updates.
5. **Render** (`services/pipeline/preview.py`, `engines/timeline_render.py`, `services/document/play_stems.py`) rebuilds affected stems/premix under `render_lock`.
6. **Export** (`export/`, `services/jobs/held_export_job.py`, `feed/`) masters WAV/MP3/video, captions/transcripts, and RSS metadata.

All undoable mutations run through `ProjectWorkspace.mutate()` / `transaction()` so `history/` snapshots stay consistent.

## Design decisions

Product and design decisions with named evidence and enforcement live in their governing docs and are indexed in [docs/decisions/README.md](decisions/README.md) (`make decisions-index`).

### Narrative handoff evidence

Narrative transition cuts route through `AnalysisService.suggest_handoff_cut` and persist structured `AppliedEditRecord` / `edit_plan.py` / `decision_updates.py` metadata rather than relying on ad-hoc prose descriptions or naive word-edge trimming.

### Timebase: source vs timeline clock

**All persisted editorial times (`TranscriptWord`, `EditDecision` source cuts, `CombinedUtterance` source spans) use source-media seconds.** Surviving words are never shifted when clips are cut, trimmed, or moved. Only rendered stems, premix, `EditDecision.exact_range`, and playback live on the timeline clock.

```mermaid
flowchart LR
    Src["Source Media Clock (TranscriptWord, Clip.source_start/end)"] -->|"SessionTimeline"| TL["Timeline Clock (Clip.timeline_start/end, Stem WAV, Playback)"]
    TL -->|"clip_timeline_overlap_to_source / exact_source_span"| Src
```

- **Single mapping hub (`engines/session_timeline.py`):** `SessionTimeline`, `map_timeline_spans_over_clips`, `clip_timeline_overlap_to_source`, `word_source_span`, and `Clip.timeline_end` own every source↔timeline translation, including `drift_ppm` (`1 + drift_ppm / 1e6`) and clip timing maps.
- **Exact grid & seek precision:** `engines/track_grid.py` (`_MAX_GRID_RATE = 192_000`) locks stem and preview-window clip slices to an integer sample grid using `forced_rate` when supplied or the single rate shared by recordings and fills, returning `None` (float placement with sample-rounded `delay_frames`) when rates differ, are unavailable, or exceed `192_000`. `engines/media_seek.py` owns all FFmpeg `-ss` seeks.
- **Ripple & cut placement:** `edits/ripple.py` plans ripple geometry (`RippleRemoval`, `TrackExtent`) while `edits/timeline_moves.py` records `TimelineMove` changes, and `edits/program_remap.py`, `comment_remap.py`, and `interval_remap.py` remap shots, overlays, comments, and intervals from those moves. `edits/cut_placement.py` and `SessionAir` (`edits/session_air.py`) evaluate pause air on the timeline clock and verify exact source span coverage (`exact_source_span`) before publishing `REMOVE` / `MUTE` decisions or coalescing batches.
- **Multicam video:** `engines/camera_frame.py` owns all camera PTS math (`lip_offset_ms`, `offset_sec`, `drift_ppm`). Gaps `<= 0.5 s` (`HOLD_LAST_FRAME_MAX_SEC`) hold the last frame unless continuous or generated pads (`PAD_SOURCE_PREFIXES = ("room-tone-", "synth-room-tone-")`); longer gaps emit `"long_gap"` holes (`no_lead_clip`, `no_lead_source`, `unsynced`, `outside_media`, `long_gap`). Unsynced cameras below `MIN_SYNC_CONFIDENCE = 3.0` (`engines/video_director_types.py`, `models/video.py`, consumed by `engines/video_director.py` via `DirectorConfig.min_sync_confidence`) are excluded.
- **Enforcement:** `tests/test_timebase_guards.py` fails CI if ad-hoc source↔timeline arithmetic appears outside `engines/session_timeline.py` / `Clip.timeline_end`, bare `-ss` appears outside `engines/media_seek.py`, or camera PTS math leaves `engines/camera_frame.py` / `models/video.py`. Behavioral invariants are guarded by `tests/test_evidence_records.py`, `tests/test_placed_sources_durations.py`, `tests/test_verdict_effects_follow_perf.py`, and `tests/test_video_property.py`.

### Transcript is a derived view of audio

Raw audio and clip edits are primary; per-track and combined transcripts are derived indices kept consistent by `engines/transcript_sync.py` and `engines/transcript_reconcile.py` without overwriting user text corrections unnecessarily.

### Audio and transcript are separate layers

Deleting transcript text does not silently discard source recordings (`SourceRecording` remains immutable media; cuts edit `timeline.clips`), and muting bleed (`edits/bleed_restore_targets.py`, `engines/bleed_restore.py`, `engines/debleed_*`) leaves unplaced source files intact.

### Why suppression does not duck audio

Transcript bleed flags (`TranscriptWord.suppressed`) control what appears in readable transcripts and cut search without altering gain or audio waveforms on disk; acoustic attenuation belongs explicitly to de-bleed/gating steps (`audio_audit.py`, `debleed_pipeline.py`).

### Automatic transcript sync

| Trigger | How transcript stays aligned |
| --- | --- |
| `ProjectWorkspace.mutate` / `run_mutation` | Recomputes `reconciliation.stale` vs `audio_state_fingerprint` when audio-affecting fields change |
| Clip edits (`apply_tighten_decisions`, `cut_by_text`, clip trim/move) | `engines/transcript_sync.py::words_follow_clips` archives words with `<= 0.5` played share (`_archive_lost_words`) and restores archived words when edits expose `> 0.5` (or `>= 1 - 1e-9`) of their span; `apply_source_transcript_removes` (`_GRAZED = 0.9`) archives overlapping source-cut words with `< 0.9` played share on `edited_track_ids` (keeping `>= 0.9` edge grazes) and `<= 0.5` on bystander tracks |
| [`rerender_preview`](../src/podcast_mcp/services/pipeline/preview.py) | Rebuilds `assemble_timeline` + `mix_with_music`; either reconciles inline or marks stale with `defer_reconcile=True` so `reconcile_background.py` (`reserve_reconcile` / `start_reserved_reconcile`) reconciles off the mix-ready path |
| Manual `reconcile` / Studio Refresh | Runs reconciliation under `render_lock` against current processed stems |

In Studio, `gui/web/src/hooks/useTranscriptStaleNotice.ts` delays surfacing `"Transcript out of date"` (`NOTICE_SETTLE_MS = 3000`) while background reconcile runs or jobs are active, whereas exports wait up to `120.0 s` (`EXPORT_PREVIEW_WAIT_S`) before failing with `job_slot_busy`.

### Staleness

- **Authoritative signal:** `audio_state_fingerprint()` hashes dialogue render state (tracks, gains, FX, clips). `render_status` (stale stems, premix, `needs_rerender`, `reconciliation.stale`) is authoritative; `render.invalidations[]` (`models/render.py`) is diagnostic cause history only (`gui/web/src/utils/staleRender.ts`).
- **Workspace reloads & locks:** `ProjectWorkspace.reload()` (`services/app/workspace.py`) skips re-parsing JSON when file stamp/revision is unchanged. Locks (`util/project_state.py`) enforce bounded contention: `PROJECT_COMMIT_LOCK_TIMEOUT_SEC = 30.0`, `RENDER_LOCK_TIMEOUT_SEC = 3600.0` (`RENDER_LOCK_POLL_SEC = 0.5`), `BACKGROUND_RENDER_LOCK_TIMEOUT_SEC = 2.0`, and `_PLAY_RENDER_LOCK_TIMEOUT_SEC = 2.0` (`services/document/play_stems.py`) so playback plays cached audio rather than queuing behind long renders. Contention surfaces `project_busy`.
- **Concurrent long jobs:** Pipeline and export jobs checkpoint before work and save via `ProjectWorkspace.save_merged()` (`project/merge.py`), merging non-overlapping edits and raising `ProjectMergeConflict` on true collisions (`history.lineage`, `history.cursor`, or same-field concurrent writes).

### Derived-value caches

Process-wide caches (`@cache`, `@lru_cache`, `BoundedCache`, `DecodeMemo`, `RetainedEvidence`) never key on mutable `id()` and are registered in `tests/process_caches.py` (`ISOLATED` vs `SHARED`, enforced by `tests/test_process_caches.py`):
- **Snapshots & wire payloads:** `SnapshotCache` (`services/document_sync/snapshot_cache.py`, `entries=4`, `bytes_limit=16 MiB`, `full_entries=1`) keys compressed snapshots and wire bytes by `SnapshotKey` (file revision, journal head, projection, and dependencies including `reconcile_pending`).
- **Media on disk:** FFmpeg probes (`engines/ffmpeg/probe.py`, `@functools.lru_cache(maxsize=1024)`) key on `file_revision(path)`. `TrackRmsCache.from_recording` (`engines/pcm_cache.py`, `engines/decode_memo.py`) keys on `util/fingerprint.py::file_stamp` (`FileStamp`), resolved path, `RMS_SAMPLE_RATE = 8000`, and FFmpeg build ID.
- **In-memory words:** `Transcript.memoize_words` keys on `models/words_revision.py` (tested in `tests/test_transcript_words.py` and `tests/test_combined_memo.py`).

### Transcript replacement plans

`edits/transcript_replace.py` performs literal whole-token phrase matching (Unicode NFC + straight-apostrophe normalization), builds an immutable `TranscriptReplacementPlan`, and `apply_transcript_replacement` rewrites active and archived cut words via `transcript_correct.rewritten_words` / `rewrite_cut_words` (redistributing sub-span timings when token counts change) inside `edits/reworded_cuts.py::dropping_reworded_cuts`, preserving applied `timeline.clips` cuts and restart cuts while dropping pending (`not edit.applied`) source-clock filler, pause, and repeated-word `EditDecision`s whose words changed.

### Exact-source word timing

`edits/transcript_timing.py` validates `WordTimingTarget` runs and source/word dependency hashes before commit, raising `TranscriptTimingChangedError` (`transcript_timing_changed`) if the underlying source word or editing context shifted before Apply.

### Captured fade dependencies

`edits/clip_fades.py` checks `ClipFadeBaseline` (`fade_in_ms`, `fade_out_ms`, `fade_in_curve`, `fade_out_curve`) via `require_clip_fade_baseline`, rejecting stale concurrent edits with `ClipFadeChangedError` (`clip_fade_changed`).

### Document projection authority

- **Server authority:** `services/document_sync/projection_assembler.py`, `SnapshotCache`, and `projection_delta.py` own the canonical `ProjectView` and stream bounded WebSocket deltas (`DELTA_MAX = 2 MiB`) keyed by `OwnershipGuard` file certificates (`FileCertificate`).
- **Optimistic drafts:** Studio (`gui/web/src/document/pendingDrafts.ts`, `gui/web/src/utils/ripplePreview.ts::patchClipTrimWithStep`, `gui/web/src/timeline/useClipEdgeHandles.ts`) overlays local pending drafts (moves, fades, trims, gain, envelopes, pending-edit ranges) on top of the latest authoritative `ProjectView` using the same clamping/ripple rules and clears each draft once the server-applied revision lands.

## Persisted-format developer checks

`scripts/project_compat.py` owns the generated project/history shape lock, release ledger, byte capture, and fixture replay policy using current runtime readers and writers without runtime legacy shims ([project-format.md](project-format.md)). Doc and contract checks run via `scripts/decisions_index.py --check`, `scripts/check_doc_links.py`, `scripts/docs_sync.py`, `scripts/check_terminology.py`, and `scripts/check_stage_spec_frozen.py`.

## Testing

See [docs/testing.md](testing.md) for focused pytest commands, Ruff/mypy/Bandit/Vulture/Deptry, Vitest, Playwright axe, and CI diff filtering (`scripts/ci_plan.py`).

## Agent bundle

Repository skills live under `.agents/skills/` (with `.claude/skills` symlinked to it); contributor workflow and CI gates are in [AGENTS.md](../AGENTS.md) and [docs/contributing.md](contributing.md).

## Contributing

Contributor conventions, branch rules (`config/branches.json`), service rules, and exact-range specs live in [docs/contributing.md](contributing.md) and [docs/daw-editing.md](daw-editing.md).
