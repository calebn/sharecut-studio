# Architecture

## Layers

```text
Adapters     CLI (Typer)    MCP (MCPServer)  GUI (FastAPI viewer)
                    \             |             /
                     \            |            /
Application              services/  (ProjectWorkspace, *Service)
                                    |
Domain                   edits/  clips/  pipeline/  engines/  ingest/
                                    |
Models                   models/  (EpisodeProject, snapshots)
```

Each layer owns one concern. Per-module ownership notes, caches and the FFmpeg pair policy live in
[layer-reference.md](layer-reference.md); frontend internals live in [gui-viewer.md](gui-viewer.md). Platform facts come from one table, described in [contributing.md § Host platform](contributing.md#host-platform). A host that cannot hold an outbound relay tunnel (`can_host_tunnel` false: iOS, unknown) never starts the Studio tunnel.

1. **Models** (`podcast_mcp.models`) — Pydantic episode project on disk; no I/O side effects. See [episode-format-v2.md](episode-format-v2.md).
2. **Engines** (`podcast_mcp.engines`) — FFmpeg, transcription, waveform pyramids, source and timeline mapping, render and audio audits. `FFmpegEngine.decode_full_f32` owns uncached whole-file float32 decoding. The class-level `FFmpegEngine.resample_streams` operation owns stream conversion and its process lifecycle. `FFmpegEngine.astats` owns first-stream health measurement and parsing. `FFmpegEngine.concat_with_gap` owns the A + silence + B join. See [audio-engineering.md](audio-engineering.md) and [layer-reference.md](layer-reference.md#layer-items). `engines/debleed_workers.py` uses `util/process` to run de-bleed blocks in children: it owns the children, the pipe format and the number of blocks in flight, while `engines/debleed_envelope.py` keeps block order, blending and output writes on the calling thread ([audio-engineering.md § De-bleed child processes](audio-engineering.md#de-bleed-child-processes)). `engines/debleed_kernels.py` picks a compiled twin of a numpy kernel only when their bytes match ([setup.md § Compiled de-bleed kernel](setup.md#compiled-de-bleed-kernel)).
3. **Ingest** (`podcast_mcp.ingest`) — recorder-folder scan, `ingest.yaml` manifest, one dialogue track per speaker. See [multitrack-ingest.md](multitrack-ingest.md).
4. **Edits** (`podcast_mcp.edits`) — filler detection, tighten presets, transcript search and cuts, the inaudible-cut optimizer, clip timeline operations. `edits/` modules form a runtime import DAG (zero top-level or inline runtime cycles, enforced by `tests/test_cut_module_imports.py`), with `edits/edit_plan.py` (`apply_edit_plan`) and `edits/decision_updates.py` (`update_pending_edit`) sitting cleanly above the `cut_*.py` application modules, `transcript_cuts.py`, and `decisions.py`. See [inaudible-cuts.md](inaudible-cuts.md) and [daw-editing.md](daw-editing.md).
5. **Clips** (`podcast_mcp.clips`) — social clip candidates and WAV export. A clip's file is named after its title, in any script, and the JSON beside it has the words that its speaker says in it now, not those it was suggested with.
6. **Pipeline** (`podcast_mcp.pipeline`) — registered steps, runner with `--from` / `--only`. See [pipeline.md](pipeline.md).
7. **Services** (`podcast_mcp.services`) — shared orchestration for CLI, MCP and GUI; history-wrapped mutations. See [Service contexts](#service-contexts).
8. **CLI** (`podcast_mcp.cli`) — Typer commands; while a Studio serves a project the command is handed to it, so Studio is the one writer. See [gui-integration.md](gui-integration.md).
9. **MCP** (`podcast_mcp.mcp`) — tool registration in `server.py`, handlers in `mcp/tools/`, typed parameters validated at the boundary. See [contributing.md](contributing.md) and [mcp-setup.md](mcp-setup.md).
10. **GUI** (`podcast_mcp.gui`) — HTTP/WebSocket adapter over services (`server.py` + `routes/`); never duplicates path or render logic. See [gui-integration.md](gui-integration.md) and [gui-viewer.md](gui-viewer.md).
11. **Extensions** (`podcast_mcp.extensions`) — feature registry and soft-load SPI; the FOSS `collaboration` extension. See [extensions.md](extensions.md).
12. **Relay** (`podcast_relay`) — imports `podcast_mcp.util` only; `podcast_mcp` never imports it (wire code shared with `services/collaboration/tunnel.py` lives in `util/relay_protocol/`). host-online reverse tunnel edge (`create_relay_app` includes the per-concern routers under `podcast_relay/routes/`); the host connects with `podcast tunnel`. See [host-online-relay.md](host-online-relay.md).

**Project package** (`podcast_mcp.project`): `io` (open, resolve and relocate a project), `store` (canonical load and commit, history index), `invariants` (pure structural invariants checked before `ProjectStore.commit` writes to disk, raising `ProjectInvariantError` with code `project_invariant_violation`), `merge` (three-way merge for long-job saves), `transcript_context` (the episode glossary: the YAML layers, which the app only reads, under what it set in `setup.context`) and `history/` (undo/redo, `run_mutation`, rollback). It sits beside the layers above rather than in one of them: it imports `models` and `util` (and `engines.asr_timing`, `config.defaults` for transcript-context defaults) and is imported by `engines.speaker_id`, `edits`, `pipeline`, `services` and the adapters. The package `__init__` stays empty so importing one module never loads the others.

**Config package** (`podcast_mcp.config`): `defaults` (shipped pipeline YAML defaults, effective-config merge and the user config/cache directories), `runtime` (validated host relay and object-store configuration) and `distribution` (validated public build identity). `podcast_mcp.settings` stays at the package root as the environment-variable registry. The package `__init__` stays empty, so import the submodule you need (`from podcast_mcp.config.defaults import ...`). `rerender_preview` lives in `services/pipeline/preview.py` with the other pipeline orchestration.

**Episode state:** `episode.sharecut` v2 is the single source of truth. See [episode-format-v2.md](episode-format-v2.md).

### Durable storage

Host-local durable stores beyond episode JSON (session sync sqlite, share-token registry, review sidecars) are cataloged in [persistence.md](persistence.md). [Share tokens](share-tokens.md) describes coolname generation and active/cooldown pools. Extend an existing store instead of adding a parallel JSON index or DB. Recording sessions reuse the share registry (`kind`) and prefixed session-sync tables (`record_*`), as described in [recording-session.md](recording-session.md). `TimelineService.list_clips` acquires the host-local recording-key secret from the share registry once per call; `edits.timeline_ops.list_clips` passes it to pure HMAC derivation in `edits.clips_ops.recording_key`. On iOS the engine runs in-process inside the app (`gui/embedded.py`, `gui/embedded_boot.py`); the shell and payload are described in [desktop-packaging.md](desktop-packaging.md#ios-app-3810).

Application data stores backed by SQLite (session sync, share identity, share registry, relay reports) open through `util/sqlite_open.open_sqlite`. It runs the WAL switch and the store's schema inside the bounded `util/sqlite_wal.retry_transient` retry (busy and transient readonly answers are retried, a readonly one on a fresh connection), then sets a busy timeout (5 s unless overridden). A store adds a column to an existing table through `util/sqlite_tx.add_missing_columns`, which takes the write lock only when a column is missing. The Windows registry privacy check (`registry_backup_windows.registry_scope`) retries a WinError 5 access-denied from a sidecar another process is deleting for up to 10 s per check through `sqlite_wal.retry_access_denied`, then raises the original error. Persistent owners use its per-connection lifetime cleanup described in [persistence.md](persistence.md). Session setup retains its per-path locks and timing controls. Failed registry secret transactions close their connections. The process-wide getter and each registry operation, including directly injected owners, recover from durable state before token lookup. [Workspace admission](persistence.md#workspace-admission) uses an external rollback-journal authority and precedes the render, state, commit and application SQLite locks.

### Progress

Domain code opens `progress_task` from `podcast_mcp.util.progress`; adapters bind the reporter at their choke points and attach only live sinks with `compose_progress`. The package splits by role: `protocol` (the six-method reporter and `ProgressEvent`), `task`, `sinks` (registries and the MCP and guest wraps), `reporters` and `compliance`. `util/` imports no adapter, so the CLI command wrap lives in `cli/progress.py`. Every class that implements the protocol derives from `ElapsedProgressMixin`, which holds the no-op bodies and the one heartbeat; `tests/test_progress_compliance.py` enforces that by AST. Spec and event semantics: [progress.md](progress.md).

### Service contexts

`services/support/` owns runtime/configuration diagnostics, sanitized bundles,
and explicit report submission. `services/pipeline/` owns pipeline execution,
working configuration, Analyze, and component bootstrap. Adapters and sibling
services import each context's declared symbols from
`podcast_mcp.services.support` or `podcast_mcp.services.pipeline`; focused tests
may import implementation modules. The pipeline context depends on the existing
`services.app` facade for `ProjectWorkspace`, and support reads pipeline component status
through the public facade. Neither context imports CLI, MCP, or GUI modules.
Review gate status and brief reports use `ProjectWorkspace.effective_config()` so their mode and hint match the configuration staged for that project.
The document context splits editing by theme, each service under 40 public
methods and each module under 850 lines: `EditService` (cuts, approval
decisions, tighten proposals), `TimelineService` (clip geometry, joins, fades,
segments, chapters), `TranscriptService` (transcription, export and word
edits), `AnalysisService` (effects, loudness, bleed and reconcile writes and
cut-boundary previews) on top of `AnalysisReportService` in
`analysis_reports.py` (the read-only cleanup, fade, audibility, bleed and
reconcile reports). They share `WorkspaceService` and `CutMutatingService`
from `service_base.py`; `tests/test_module_size_budget.py` holds the budgets.
All twelve service contexts expose explicit typed names through lazy package
facades using `util/lazy_exports.py`. Importing a facade does not load its
implementation modules or optional integrations.

`tests/test_service_boundaries.py` scans production Python imports, including
nested and relative imports. It rejects external imports of implementation
modules in every service context and names absent from each facade's `__all__`.
It requires the root `services/__init__.py` to stay empty, forbids flat service
modules, and requires every context directory to be registered. All services are barred from `gui.routes` imports.
`services/document_sync/` owns projection assembly (`projection_assembler.py`),
mapping (`projection_mapper.py`), and view models (`projection_types.py`) directly,
and `services/app/` (`gui_bind.py`, `gui_assets.py`) owns the sidecar
socket/token/port primitives and web-bundle path discovery used by both
`gui_launch` and `gui/`. `_ADAPTER_EXCEPTIONS` in `tests/test_service_boundaries.py`
is empty (`{}`), and service imports of CLI, MCP, or GUI adapters are rejected.

The collaboration context owns the share and review stores: the sqlite share
registry (`share_registry.py`), review share lifecycle and sidecars
(`review_shares.py`), restorable revoke (`share_pending.py`), review mix versions
(`review_versions.py`) and the share capability ACL (`share_capabilities.py`). `feed/` is the podcast-listing domain (field registry, `resolve`, XML `render`, the show store `show_store.py` and the feed file writer `writer.py`); `services/document/feed.py` gathers its inputs and the CLI, MCP tools and `/api/feed` routes call that service ([podcast-feed.md](podcast-feed.md)). `segments/` is the headless segment library (file format, the per-user store, the `.sharecutseg` bundle and capture from a project's timeline); CLI, MCP and GUI adapters reach it through the `services.document` facade, which re-exports the library names (`services/document/segment_library.py`) ([segments.md](segments.md)). `edits/` is pure domain logic and
opens no sqlite, so the one former domain-to-services edge
(`review_shares` importing `share_auth`) is gone. CLI, GUI, MCP, scripts and
sibling contexts reach these names through the `podcast_mcp.services.collaboration`
facade (for example `SHARE_KIND_RECORD`, `get_share_registry`, `has_capability`,
`capabilities_for_role`, `list_shares`, `get_version`); focused tests may import
the implementation modules.
The projection guard remains in
`tests/test_import_direction.py`.

The document facade exposes `HistoryDiffResult`, `HistoryMoveResult`,
`HistoryMoveRerenderedResult`, `FeedFieldPinResult` and the word flag results (`WordSuppressedResult`, `WordAutomaticResult`, `WordsIgnoredResult`); the media facade, `WaveformStatusResult`.
Service methods return typed Pydantic models, `TypedDict`s, or `Mapping` shapes rather than bare `dict`s (enforced by `tests/test_service_result_types.py`).
MCP tool adapters serialize solely through `mcp/serialize.py`, with zero raw `json.dumps(` calls in `mcp/tools/`.
Adapters preserve replies. History diff and move results are typed in `services/document/history_results.py`. See [waveform](waveform.md).

### Jobs

`services/jobs/` owns Studio's background work: one `Job` record
(`job.py`) for pipeline-slot, agent and bootstrap jobs, one `JobManager`
(`manager.py`) that starts, waits on and cancels them, and the progress
reporters that feed them (`reporter.py`). A job's `kind` selects its snapshot
shape, so the pipeline-slot and bootstrap payloads keep the keys their
consumers read. `JobCatalog` (`catalog.py`) holds job identity, live agent
claims, the bounded finished-job lookup and the download slot. Pipeline model recovery keeps a private typed request from `services/pipeline/run_intent.py` on the failed job. `PipelineService` owns its effective configuration and saved-revision certification; `JobManager` owns single-successor admission. The host-only retry route accepts a job reference, never replacement configuration or overwrite consent. Job snapshots and guest projections omit that request. The first-run
download is a `bootstrap` job on the same `JobManager` (`start_bootstrap`), in a
second slot: a download never blocks a run, and the reverse. Its snapshot keeps the
bootstrap keys the setup screen reads, a second request the live job already covers joins it (`start_bootstrap` returns
`(job, adopted)`; the route adds `adopted`), any other, or a retry of a component the live job already failed, is refused with
`BootstrapSlotBusyError` ("Another download is already running", with `running` and
`cancelling`), its snapshot adds `download` (bytes of the file in flight) and `failure`
(the first failed component, typed), and its events use the one `JobProgressReporter`. Events go out through
the job-id-keyed hub in `events.py`. `gui/job_events.py` stays the SSE adapter:
it frames those queues for `/api/pipeline/events` and `/api/bootstrap/events`
and builds the two progress sinks `create_app` registers. `mcp/tools/pipeline.py`
and `services/remote_mcp/tools.py` import `podcast_mcp.services.jobs`, not
`gui`. Per-module detail: [layer-reference.md](layer-reference.md).

## Data flow

Raw WAV → project JSON → transcripts → edit decisions (proposals) / clip timeline (applied) → FFmpeg render → deliverables.

Cut data flow: cut operations that remove a time range route through `edits/inaudible_cuts.py` before commit (local snap + absorb). Exact selected-range Cut uses validated occurrences without source snapping: a timeline range Cut punches, and a Script cut (`mode: ripple`, stored as `scope="session"`) ripples every dialogue track as a Seam. `strip_silence` is another exception: it takes the runs of 10 ms frames under the track's voice floor (`engines/silence.quiet_intervals`) out of one track's clips and does not call the cut optimizer. Narrative handoffs that need a beat use `edits/silence_islands.py` / `suggest_handoff_cut` and lock bounds with `use_inaudible_opt=false`. See [inaudible-cuts.md](inaudible-cuts.md).

Episode workspaces live outside this repo; the CLI accepts `--project path/to/episode.sharecut`.

## Design decisions

Transcript context owns vocabulary limits and the immutable prompt/revision
snapshot returned by `TranscriptContext.transcription_vocabulary()`.
`AsrOptions.language` resolves `transcribe.language` for both the pipeline and
`TranscriptService`. A change to the settings the app keeps is one History step under the project
lock (`services/media/context_write.py`); the app reads `transcript_context.yaml` and never
writes it.

ASR caches are derived files, separate from the canonical transcript words in `objects/`.
`TranscriptionEngine` retains two input variants per exact job/audio family.
ASR and alignment publication share that family's `artifacts/transcript-cache-*.lock`;
inference runs outside it. The persistence contract is in [persistence.md](persistence.md).

### Narrative handoff evidence

Narrative handoff selection belongs to `AnalysisService.suggest_handoff_cut`. Omitted human selectors resolve to all dialogue IDs, including muted lanes. Explicit selectors resolve to one lane. `edits.silence_islands` accepts a track collection, samples, on a shared timeline grid and from one cache build for the selected lanes, how far the loudest lane is over its own voice floor, and reuses the silence-island retain and snap planner. Missing or incomplete evidence cannot qualify a hop as quiet. The waveform snap overlay passes its one selected lane to the same scanner.

### Timebase: source vs timeline clock

`util.media_identity.same_recording` compares canonical paths and existing physical
files, including hardlinks. Inside a `batch_scope`, each distinct resolved path uses
the first `Path.stat`. Distinct missing files prove no equivalence. Identical
missing paths preserve metadata geometry but cannot authorize an audio edit.
Exact removal geometry inventories the queried recording across every stored
placement, including another lane's primary media. A matching unclipped lane
holds because the renderer independently plays its full recording. Ordinary
point mapping retains semantic lane ownership. Transcript groups retain exact
source IDs even when their files match. Scans over many placements compare each distinct path pair once.
Primary placements select their own lane transcript before physical audio reuse.
Parked sources use their explicit transcript or a unique primary owner's primary
transcript. Ambiguous primary ownership refuses the trim before mutation.
Primary tightening candidates and their flank/index guards use only the primary
transcript. Foreign recording words cannot become primary cut proposals. Unclipped
peer playback with a parked source holds instead of losing its ripple clock shift.
Peer pause floors compare current placed transcript words with the surviving primary
gap on the session clock. A parked or shifted word cannot lower an unrelated solo floor.
Zero-duration transcript markers provide no peer speech span and cannot lower that floor.
Editorially ignored tokens and rendered zero-gain mute samples provide no peer turn.
Mute masks belong to each playback occurrence and are bounded before abutting clips
merge. An unmuted continuation or replay retains its own words. Positive mute fade
wings retain kept words, while a mix listening mute retains the lane's turn evidence.
The renderer and placement masks share source sample rounding and short-fade behavior.

A timing map (#1089) gives each `Clip.virtual_pieces` piece its own `shift_at` offset. A point in a hole
maps to the nearer edge. Skipped source plays nothing, and spans crossing a step split by piece.
`clip_source_at_timeline`, drift, mute and gate spans, room-tone placement and ingest VAD use these clocks.
A map's `drift_ppm` (#5589) plays every piece at `1 + drift_ppm / 1e6` timeline seconds per source second, counted from the clip's `source_start`, so a split or slice keeps the same mapping; the shift then grows inside a piece, and `_Span.timeline_at` / `source_at` carry the rate. Analysis readers stretch a drifting piece's samples by linear interpolation; the render's varispeed comes with the renderer work.
Untimed clips have one shift. `align_tracks` keeps established held placements and preserves the physical end of a whole-file timing map at a positive base shift. Cameras (format 2.22, #6030) hold no clips: `timeline.cameras[]` name the dialogue track they follow, each `CameraSync` row ties one camera file to one lead source, and `timeline.program` stores the shots, so a picture is always computed from that track's clip mapping and cannot drift from the sound. `models/video.py` holds only the types and the Unsynced predicate (confidence under 3, not confirmed or manual); `SessionTimeline.camera_frame_at`, `camera_spans`, `picture_at` and `picture_spans` (`engines/camera_frame.py`, a mixin) answer the picture, and camera pts math (drift, offset, steps, lip offset) lives only there and in `models/video.py` (`tests/test_timebase_guards.py::test_camera_pts_math_only_in_camera_frame`). The rule order is: (1) a muted track, a mute region, a gap-mode punch or a room-tone pad whose neighbours share one source-to-timeline shift keeps the camera rolling (`continuity`), and so does the join of two recordings that one camera file is in sync with when no time was cut out there; (2) an offset change is a seam, a hard cut on the frame that holds it; (3) a hole or pad with no equal shift holds the last frame up to 0.5 s, then is a `long_gap`, which `picture_at` covers with the next shot's camera, then the wide, then any camera; (4) no camera with media is `no_camera`. A room-tone pad is a lane clip whose source id starts `room-tone-` or `synth-room-tone-` and that is no sync row's lead source. `edits/program_remap.py` moves shots and overlays on every cut, insert and replace through the three `comment_remap.py` choke points, on the `interval_remap.py` primitives (an insert at the boundary of abutting shots extends the earlier shot). A pad cut from the lane's own audio is an ordinary clip, so it reads as a seam. `lip_offset_ms > 0` moves the mapped pts later (the picture trails the sound in the file). A duplicate, a ripple paste and a ripple trim that extends a clip remap comments, chapters and the Program as inserts. `move_segment` takes the chapters, comments, shots and overlays of the moved part along. `tests/test_video_property.py` checks the whole chain against generated flash and beep truth. The render plan ([video-editing.md](video-editing.md#render-plan)) and the read-only probe (MCP `camera_frame_tool`, CLI `podcast video frame`) read them; no UI does yet.
Cut speech checks sample requested cut spans only where they meet playable pieces of a word, and report the word once across those pieces. Host audition projects selected transcript words and saved bleed-mute envelopes onto each placed piece. The shared-axis waveform reuses proven lane extracts. Fresh audition and Suggested comparison reuse pending preview's window renderer in `engines/window_render.py` and report the actual sample clock without replacing persisted stems. Rendered reports share selected word placements between captions and plots. Pending cut edges use the exact-selection seal or ordinary source placement proof and attach evidence on the bounded stem frame clock.

**Native sample grid** (`engines/sample_grid.py`, #1258). Every reader that turns clips into
samples asks one function. At a reader's rate `r` a clip piece plays source samples
`[round(source_start * r), round(source_end * r))`. Its edges round in the source clock, as
the renderer's per-piece trim does, so the two pieces a split makes share one real boundary
and neither loses nor repeats a sample. Its first sample lands on timeline sample
`round(timeline_start * r)`; a piece whose timeline start meets the previous piece's end
is laid straight after it when that is within two samples, so a ripple that closed a gap
leaves no overlap and no hole, and nothing lies more than two samples from the timeline.
Where the rounding of many pieces in a row adds up past that, the next piece goes back to
its own rounded start and leaves a hole of a sample or two (on the lab tape, 15 of 381 aligned
joins and 6 of 247 Whisper joins).
`raw_samples_on_timeline` (the raw projection and the cached guard), `lane_window.lane_window`
(placed playback) and the peer guard's removed-sample spans all use it, so after the same
removal they keep the same samples: a sample is removed when no remaining piece covers it.
Exactness holds at the reader's own rate; a file read at another rate rounds on the reader's
grid. Where two recordings play in one cell (an overlay), the guard reads the removed one
alone, from its file, so a retained recording's sound is never taken for removed audio and a
removed one is never hidden behind it.
Raw transcript spans remain the separate authority for room calibration and voice anchors.

Pause effects change only their owned edge. A left effect changes the outgoing
fade and preserves the clip's earlier incoming join. A right effect selects the
new incoming fade. The render cache revision includes these semantics.

`SessionAir.pause_observation` owns descriptive recording content for pause retention and finite effects. It keeps guarded removal sounds unchanged and reconciles actual kept-voice boundaries against the same recording's independent band evidence. `fillers._prepare_candidate` prepares pause proposals; `cut_safety.assess_held_pause` assesses the fixed operation at application. `cut_placement.original_pause_support` qualifies current once-only original source pieces on both sides of the final removal between complete live word images. Duration comes from their disjoint source union after exact mapping, actual-media alias checks, mute and ignored-region exclusions, simultaneous activity, registered beds, and known pad receipts. Deleted source interior can separate surviving pieces in a continuous current playback chain. Current clip fields do not prove the history of indistinguishable replacements. During proposal preparation, a shortfall tries bounded right, left, and bilateral contractions through fresh preparation and finish, preserving both hard bounds and the original decision ID. Application holds the saved edges fixed and refuses a shortfall. If no clean contraction meets the original floor, the pause holds without an automatic silence or room-tone pad. `timeline_ops.bind_pause_effects` projects the existing kernel and distinguishes authored fades from temporary split fades. `cut_source_remove._write_source_remove` consumes the held geometry on the private candidate and assigns the bound source-keyed effects, then returns their actual footprint and pad-tile receipt for the existing edit log. No application optimizer or candidate preparation runs.

The recording measures onset and release independently. Acoustic retention filters
the complete original release-to-onset corridor with native bands, caps and frame
storage, then smooths that whole corridor. Each outer collar needs at least five
complete frames at or below the same original reach in both bands. Missing, nongrid,
nonfinite or clipped source evidence preserves that guard edge. The complete
queried guard must have one full placement and no other same-media placement
touching it, including placements on another lane or outside the query. Deleted
corridor interior and disjoint interior replay do not prevent original measurement.
They supply no retained-duration credit. Geometric retention reads no room and uses
the placement boundary only for an unknown anchor direction.

**All stored times (`TranscriptWord`, `EditDecision`, `CombinedUtterance`) are source-media seconds; `timeline.clips` is the only bridge; anything that touches rendered audio (stems, premix, mastered, export) must map through [`SessionTimeline`](../src/podcast_mcp/engines/session_timeline.py)** (whose pure clip helpers and high-level query/diagnostic mixin live in companion modules `session_timeline_clips.py` and `session_timeline_queries.py`, re-exported from `session_timeline.py`).

```mermaid
flowchart TB
    subgraph stored [Stored state - SOURCE clock]
        WORDS[TranscriptWord.start/end]
        DECS[EditDecision.start/end]
        UTTS[CombinedUtterance.start/end]
    end
    CLIPS[timeline.clips bridge]
    ST[SessionTimeline mapper]
    subgraph rendered [Rendered audio - TIMELINE clock]
        PLAY[play processed/premix/compose/export]
        GATE[bleed-mute / follow-transcript]
        REC[reconcile audibility RMS]
        SRT[SRT/VTT/MD export]
        SOCIAL[social clip export]
        CHAP[chapters]
    end
    WORDS --> ST
    UTTS --> ST
    CLIPS --> ST
    ST --> PLAY
    ST --> GATE
    ST --> REC
    ST --> SRT
    ST --> SOCIAL
    ST --> CHAP
```

`SessionTimeline` owns all clip time math (fingerprint-cached per-track index, `bisect` lookup). Repeated source spans or points over a stable project snapshot use `map_source_spans` / `sources_to_timeline` to build the clip index once (e.g. the #719 prosody overlay); individual mappings recheck clip geometry so in-place edits cannot leave stale results. `anchor_source_spans` pairs the earliest mapped start with an end from the same played piece, when that piece has a positive extent. `map_timeline_spans` retains paired timeline/source bounds on the originating media track. `lane_clip_spans` retains each clip and its paired bounds on the current lane. Raw audio caches use those lane placements and the renderer's `resolve_clip_audio_path` policy, decode each selected file once, sum overlaps, and leave gaps silent. If any selected media or required samples are unavailable, the lane supplies no raw acoustic evidence. The per-track index follows **originating media** (`clip.source_id` → track whose `media.path` matches, else `clip.track_id`), so a clip parked on another lane still maps on the source track; words stay on that speaker's transcript. Look up one source ID through `EpisodeProject.source_by_id()` so missing IDs consistently return `None`; batch callers may build a per-call source map. `TranscriptMatch` from `search_transcript` carries **both** clocks (`start/end` = source, `timeline_start/end` = mapped, `None` if cut away) so no caller guesses. Edit/render code that works on a clip list without a full project uses the `clip_timeline_overlap_to_source` / `clip_timeline_point_to_source` / `clip_source_to_timeline_shift` helpers in the same module (the shift helper also backs the `max_drift` diagnostic). The only other place the mapping formula appears is the `Clip.timeline_end` property. A source second means the same sample on every read path: ffmpeg reads that start past 0 seek through `MediaSeek` (`engines/media_seek.py`), which seeks to a whole second at least 0.5 s early and trims the rest by timestamp, so a window from any container (including AAC `.m4a`) matches a full decode sample for sample (#1141). `TrackGrid` (`engines/track_grid.py`) places clip edges on whole samples and gets source times from `MediaSeek.sample_time` so a window can use the same placement as the stem. Without a forced-rate filter, the renderer uses the shared rate when the recordings and fills agree on a sample rate of 192 kHz or less. It uses float placement when rates differ, a required rate is unavailable, or the shared rate exceeds the limit. Delays round to whole samples in either case (`delay_frames` in `engines/audio.py`). With `arnndn`, the graph resamples each recording to 48 kHz before `atrim`, so stems and windows use that grid even with mixed-rate recordings. `loudnorm` can resample internally to 192 kHz. When the chain has no forced-rate filter, placement still follows the recordings and fills. See [render placement in the cut-quality guide](filler-cut-quality.md#render-joins). Ingest consolidate writes the session placement as clip geometry (`edits/ingest_placement.py`), so `ingest verify` and pipeline `align_tracks` read raw files through those clips. A copied or moved part makes one source span play in several places. `main_play` (`engines/main_play.py`) gives the bounds of the one place that plays most of it, for an edit, a search hit or a level reading; the first and last ends of `map_source_span` would take in whatever plays between them. Room tone and other short wordless pieces belong to the sentence around them. A cut edge moved to a quiet spot maps back with `source_to_timeline_clamped(near=...)`.
`EpisodeProject.equivalent_source_ids()` owns physical-recording alias membership, including an explicit source ID that names the primary recording (`None`). Membership does not depend on transcript presence. `SessionTimeline` owns placement geometry; an explicit source ID that cannot be resolved does not fall back to the primary recording. Staged ordinary source-aware cuts retain the selected source intent and a placement witness, which approval rechecks against current geometry.

For ripple trim geometry, `edits/ripple.py` compares timeline endpoints at 1 ns precision to decide whether a clip follows an edge. The separate 1 ms tolerance in `plan_trim` selects a moving peer; it does not change the source-to-timeline clock or widen follower membership.

Ordinary SOURCE REMOVE uses `edits/cut_placement.py` for placement assessment and `edits/cut_source_remove.py` for completed private application. `SessionTimeline.exact_source_span` requires complete once-only source coverage, continuous timeline placement, and no overlapping unselected audio on the origin lane or its selected placements. A cut whose words play again in a copy on the same track is placed on the episode's own run, `engines/main_play.py:main_line`, and held by the same proof there; a replay on another track still holds. `exact_timeline_source_span` proves the final held window back to that originating recording and forward again. `inspect_source_remove_placement` proves the original pending request's complete forward and reverse placement and canonical lane membership before acoustic assessment. Full `inspect_source_remove` assesses pause shortening and perceptibility only on the finalized window. Kernels consume that proven window without another optimizer. `origin_placement_lanes` identifies the actual lanes playing the origin in that window. Every selected placement must belong to the canonical operation: named lane for a punch, or `ripple_track_ids(project, removal.edited_track_ids)` for the actual session removal. Parked MUSIC holds with `operation_scope`; quiet parked DIALOGUE can be consumed. This geometry proof does not authorize speech: voiced parked media remains subject to fresh conservative scope checks. A stored track pause always holds.

A current implicit primary lane is eligible only with a known finite media duration and no intentional `timeline_empty` state. Before mutation the consumer proves every affected implicit lane's extent and materializes it with `track_media.full_span_clip`. It never derives extent from words, source endpoints, or project duration. Display mapping retains its broader identity and merged-interval contracts.

Generated REMOVE/MUTE decisions are explicitly pending. Coalescing partitions rows outside `merge_ids` before copying or assessment; an empty set publishes nothing. Owned pending source singleton and merged survivors get final inspection, and generated holds are counted once per group. Complete merge identity and independent-review barriers preserve other operations. Manual cuts use the same private sorted rolling-hull grouping rule as coalescing to own only the component containing the new row. Each owned existing source input is validated before widening, then the final survivor is validated before publication. Unrelated rows retain their serialized fields and relative order. Complete track/type partitioning, exact-row exclusion, identity, and review barriers remain canonical. Focus supplies a count sink even when callers omit one; its pipeline summary reports holds.

Proposal append, update and coalescing check actual final source bounds and pad before publication. A pause requires positive actual played loss that passes the existing perceptibility rule before shared twins. It retains enough qualified original quiet without adding a replacement pad. Approval rechecks each row against evolving playback; holds distinguish geometry, operation coverage, peer speech, speaker bleed and unavailable evidence. `EditService` adds the selected-batch unchanged guarantee and returns speech confirmation only after history and the registered editable/render restore both complete. UNKNOWN recovery rethrows the primary error. Automatic application has one monotonic held set. Each trial starts from the stable post-MUTE project and chooses only surviving source extents; any new hold discards that trial and restarts. Only a complete hold-free copy is adopted. Suggested approval runs on its separate preview snapshot. Exact ranges, source MUTE, SPLIT, clip-ID and explicit timeline operations retain their own contracts.

**Enforcement:** `tests/test_timebase_guards.py` fails CI if the mapping arithmetic appears outside `session_timeline.py` / `Clip.timeline_end`; `util/tool_timebase.py` + `tests/test_time_conformance.py` require every time-bearing MCP tool to declare its clock. `podcast doctor --project` and `export_qc.json` report per-track `max_drift` and flag transcript words that fall outside all clip source ranges (legacy timeline-coord words); zero-length ASR words are padded to a 1 ms span (`SessionTimeline.map_word_spans`, shared with the GUI word views; a word at a kept clip's source end maps onto that clip's last 1 ms) and counted separately as `zero_length_words` warnings, not unmapped; words that end more than 20 ms before they start are `inverted_words`, a hard issue (#621). `export_qc.json` also carries unaccepted relative align drift (`alignment`). Doctor and `export_qc.json` also flag same-media clips that overlap by more than 50 ms on the timeline (`same_source_timeline_overlaps`) as a hard issue. Same-lane pairs count for every role; cross-lane pairs count when both lanes are dialogue. Only time both clips sound counts: a clip's `mute_regions` are left out, so the lanes of a speaker split are copies only where two of them play at once (the flagged crosstalk of a `--crosstalk both` split). Each reported pair retains its clip and lane IDs in matching order. Alignment compares project-wide pairs before and after each staged dialogue-lane move, then restores the lane if the move introduces a new pair (#520). Relative align drift sampling lives in `SessionTimeline.clip_relative_drift`; `edits/align_accept_status` owns only the accept/lock policy shared by the unattended gate and export QC.

### Transcript is a derived view of audio

The per-track transcript is produced by ASR on raw audio, then kept accurate via **reconciliation** — measuring word-level RMS across all dialogue tracks and updating `suppressed`, `audibility_status`, and `dominant_track` on each `TranscriptWord`.

### Audio and transcript are separate layers

| Layer | Controls | Examples |
|-------|----------|----------|
| **Audio** | What the listener hears | Gate, denoise, gain, mute, clip edits |
| **Transcript** | What the text says | Suppression, text corrections, combined merge |

Reconciliation **reads** rendered stems (or raw audio) and updates transcript metadata. It never modifies audio waveforms.

### Why suppression does not duck audio

Bleed from another speaker is physically mixed into the same mic waveform as room tone and the primary speaker. Ducking audio during transcript suppression would create audible holes and break undo. Tune gate/FX on the audio layer; run `reconcile_transcript` afterward so the transcript reflects the new audible state.

### Automatic transcript sync

Any operation that can change what the listener hears must keep per-track transcripts aligned with audible audio. Reconciliation measures word-level RMS across dialogue tracks and updates transcript metadata (`audibility_status`, `dominant_track`, and optionally `suppressed`).

**Central hooks** (all audio edits should flow through these):

| Hook | When it runs | What happens |
|------|----------------|--------------|
| [`run_mutation`](../src/podcast_mcp/project/history/session.py) | Every `ProjectWorkspace.mutate` (cuts, FX, gain, timeline ops, etc.) | Marks stale when `audio_state_fingerprint()` changes; reconciles only if stems already match the new state (rare — follow FX/cuts with `render_preview`) |
| [`rerender_preview`](../src/podcast_mcp/services/pipeline/preview.py) | After `assemble_timeline` (+ music mix) | Auto-reconciles when `analysis.reconcile_on_render` is true (default) and `transcript_mode` is not `off`. The Studio render job (`render_preview(defer_reconcile=True)`) returns at premix time with the project reconcile-stale, then `reconcile_background.py` reconciles in a daemon thread under `render_lock`, only while `audio_state_fingerprint` is still the render's; a transcript gate reconciles first and inline. CLI, MCP and other callers reconcile inline. Only `start_export` waits (full, named-target and range exports, host and guest); bounce and DAW session export do not. It waits up to the export's 120 s deadline, then refuse with "still updating". A failed or lost thread leaves the project reconcile-stale, and only the pipeline step `export_deliverables` (CLI, MCP) warns about it in `export_qc.json`; the Studio export neither writes nor shows that file, so it succeeds silently. The GUI signals, both hidden while a reconcile is pending, are the Deliver Mix row detail "Transcript out of date" and the host Script header notice (its own full-width row under the tools) "Transcript out of date · Update" (once, with the Script open, the reconcile is stale with none pending, the mix fresh and nothing running have held for 3 s; Update runs Refresh mix, whose job re-runs the reconcile; guests never see it, and nothing shows when policy turns the reconcile off). `render_status.reconciliation` carries `pending` (`reconcile_pending()`) and `auto` (`reconcile_runs_on_render`, read from only `reconcile_on_render` and `transcript_mode`, a non-mapping `analysis`, or a mapping, list, tuple or set value for either key, reading as on) beside `stale`. `pending` is process-local: it is true only inside the GUI process that runs the thread, so MCP stdio and the CLI always read false, and an agent must not read stale with pending false as a failed reconcile. The thread pushes the document once whenever it exits (a write, a skipped fingerprint, a failure or a `BaseException`), after it is no longer pending, so open tabs always learn `pending: false`. `PipelineService.render_preview` reserves the reconcile (`reserve_reconcile`, which marks it pending with no thread) before its own push, so that first view already reads `pending: true`, and starts the thread (`start_reserved_reconcile`) only after the push, so the job never waits on the reconcile's project lock. Recovery is Update, the next audio edit, Refresh mix, or a CLI/MCP reconcile (#2362) |
| [`PipelineRunner`](../src/podcast_mcp/pipeline/runner.py) | Audio-affecting pipeline steps | Marks stale; full pipeline runs `reconcile_transcript` after `render_dialogue_stems` (pass 1) and after `assemble_timeline` (pass 2) |
| [`reconcile_transcript`](../src/podcast_mcp/pipeline/steps.py) pipeline step | Pass 1 and pass 2 in ordered pipeline | Same engine as `reconcile_transcript_tool` |

Cut synchronization lives in `engines/transcript_sync.py`. It maps pre-edit clip overlaps to the selected recording transcript, retains removed word metadata in `Transcript.archived_words`, and restores a word once a trim, a roll, a paste or Restore plays more than half of it again. A trim, a roll or a paste over other audio also takes the words of which half or less still plays (`words_follow_clips`). A word stays while a copy of its audio elsewhere still plays all of it. A cut that only takes an edge of a word on a track it does not name (`RippleRemoval.edited_track_ids`) leaves the word in the transcript while more than half of it still plays, because it is still heard. On a track the cut names, a word stays while 90% of it plays: the cut only touched its edge. `services/document_sync/projection_mapper.py` projects these archived words for preview; it does not load history or mutate transcripts. Project and history serialization carry the archive with the transcript.

Implementation entry point: `maybe_auto_reconcile()` in [`edits/transcript_reconcile.py`](../src/podcast_mcp/edits/transcript_reconcile.py).

**Policy** (`analysis` in [`.agents/defaults/pipeline.yaml`](../.agents/defaults/pipeline.yaml)):

| Setting | Default | Effect |
|---------|---------|--------|
| `transcript_mode` | `reconcile` | Updates audibility metadata **and** suppresses inaudible/bleed words; rebuilds combined |
| `reconcile_on_render` | `true` | Reconcile after every preview render: inline, or right after the Studio render job returns (#2362) |
| `transcript_mode: flag` | — | Tag audibility only; no suppressions (use `--dry-run` on CLI to preview without applying) |
| `transcript_mode: off` | — | Disables automatic and manual audibility reconciliation |

**Adding new audio operations:** route mutations through `ProjectWorkspace.mutate` (never bare `save()` on timeline/mix/transcript fields). If the operation renders stems, call `rerender_preview` or the `assemble_timeline` pipeline step so reconciliation sees processed audio. Do not duck or mute waveforms when suppressing transcript words.

**Manual override:** `reconcile_transcript_tool` / `podcast edit reconcile-transcript` remains available when stems are stale, you need a dry-run report, or you want to apply suppressions with confirmation.

**Operational guide:** bleed heuristics, debugging zero bleed counts, and synthetic fixture recipes — [transcript-reconcile.md](transcript-reconcile.md).

**Performance:** Word-level audibility uses `TrackRmsCache` — each processed stem is decoded once at 8 kHz mono; per-word RMS is numpy slicing (not one FFmpeg subprocess per word). Progress: [progress.md](progress.md); CLI adapter: [cli-progress.md](cli-progress.md).

### Staleness

The render status report probes each existing stem once and uses that duration
for both display and timeline-length freshness checks. A stem may be shorter
than its timeline after applied edits; an overlong stem is stale.

`audio_state_fingerprint()` hashes the dialogue tracks' render state (gain, FX chains, clips, edits, fades, mute regions) and **dialogue** envelopes; music/intro/outro envelopes are left out because reconciliation only measures dialogue (#621). Any mutation that changes it, and any pipeline step the runner runs from `AUDIO_AFFECTING_STEPS` (not `mix_with_music`; inline assembles in `ensure_current_premix` rely on the fingerprint), sets `reconciliation_stale`, except a stem step that rendered nothing (`0 rendered, N cached`) while the fingerprint still matches `last_reconciliation_hash`. With default settings, reconciliation runs automatically after `render_preview`; until then `reconciliation_status_tool` reports stale.

**Render invalidations (diagnostic):** `render.invalidations[]` is a first-class cause journal (timeline ranges for cuts; whole-track for FX/gain/mute/envelope). Appended in `run_mutation` when the audio fingerprint changes; cleared per track after a fresh stem (hash write may run in parallel workers; invalidation clears run serially on the main thread). Mutations and render snapshots in the same workspace share a process-local lock, including document submits. Stem workers render and hash one snapshot; if the live render hash or eligible track set changed during rendering, or another writer committed a project whose render hashes or track set differ from the snapshot, the new invalidation remains and the step stops before publishing track outputs. A saved volume or mute alone does not stop it, because `track_render_hash` leaves those mix-only fields out. A fresh on-demand stem clears its live diagnostic journal and persists that change only when the stored track still matches its render snapshot. A stem rendered for a guest's pending preview leaves the journal and the project file untouched. Render snapshots and loads are not serialized across processes (see #213); render **writers** are (`util.project_state.render_lock`, #482: `@with_render_lock` on project-first functions, `with render_lock(project):` in services); pipeline steps mutate a private copy that is published under `project_state_lock` after the step (#357); individual commits are, via `project_commit_lock` (see below). The journal does **not** enable partial re-render — stems stay whole-artifact. ShareCut Studio hover uses these for regional bands vs header chips. Freshness booleans (`stem_is_fresh`, `needs_rerender`) remain derived from disk hashes/mtimes — the journal alone does not flip the Stale pill.

`ProjectWorkspace.reload()` avoids a second JSON parse when the project's mtime, size, and file identity match its last load. A changed file or an earlier workspace commit is loaded again before caching its revision; this is an in-process parse optimization, not a write lock. Each commit and history-index write takes `util.project_state.project_commit_lock` (file lock at `artifacts/episode.sharecut.lock`), so two processes never interleave the writes of one commit. `ProjectWorkspace.transaction()` holds that lock from the reload through the commit, and `mutate()` always runs inside it, so read-modify-write is serialized across processes (#213). The outermost transaction adopts the saved project in place only when another writer committed since this workspace loaded or last committed it (unsaved edits are then dropped; adopting replaces whole sections in place, so callers re-fetch sub-objects afterwards); nested transactions do not re-read. A slow mutation holds the lock for its whole run, and a writer in another process waits 30 s, then raises `ProjectBusyError` (a fixed-message `filelock.Timeout` subclass). Every adapter maps a busy project or render lock to the same `project_busy` code at one choke point each: the document routes' own `Timeout` / sqlite-busy mapping plus an app-wide FastAPI exception handler on `Timeout` (`gui/routes/deps.py::project_busy_exception_handler`) return HTTP 503 with `X-Sharecut-Error-Code: project_busy`; the CLI's root `BusyErrorGroup` (`cli/busy.py`) prints `Error: <message>` to stderr and exits 1; MCP's `install_tool_errors` (`mcp/tool_errors.py`) returns a structured `is_error` `CallToolResult`; and guest remote MCP (`services/remote_mcp/protocol.py`) returns the same `isError` tool result, through the rule both MCP servers share (`util/tool_refusal.py`, #488, #1182). `BusyErrorGroup` is also the CLI's one choke point for a domain guard error (a `CodedError`, `ValueError` or `RuntimeError`) escaping any command, printed the same `Error: <message>` way (#773). A `CodedError` (`util/coded_error.py`: a refusal whose message is written for the caller, for example `MixUnavailableError`'s `no_mix` / `stale_mix` / `stale_master`, an unknown id, a missing project, a stale guard) keeps its code on every adapter: the CLI appends `(code <code>)`, `install_tool_errors` returns the same structured `is_error` result with that `error_code` (the only way a refusal's text reaches an MCP agent, #1178), and GUI routes that map one send `X-Sharecut-Error-Code`; `PODCAST_DEBUG=1` bypasses both cases and re-raises for the original traceback — see [setup.md § Debugging the CLI](setup.md#debugging-the-cli). Render writers wait on the separate render lock (`artifacts/render.lock`, taken before the project locks): up to 60 min in 0.5 s slices that stop for a cancelled job (`CancelledProgress`), then `RenderBusyError`, a `ProjectBusyError` subclass that every adapter maps the same way. Playback waits at most 2 s, then falls back to a segment render or the premix/stem already on disk (see [pipeline.md](pipeline.md)). `util.project_state.file_revision()` supplies the shared file identity used here and by render consistency checks.

**Long jobs merge their saves:** a pipeline run, `render_final`, `export_audio`, the play premix re-render (`PlayService._ensure_premix`) and `HistoryService.undo` / `redo` / `goto` with `rerender=True` keep their own workspace copy for seconds to minutes. They call `ProjectWorkspace.checkpoint()` first and `save_merged()` instead of `save()`. `save_merged()` three-way merges (base = the one read of the saved file that checkpoint() also uses to decide whether its copy is current, ours = the job copy, including unsaved edits it already had only while the file is unchanged since the workspace loaded it (if another writer committed first, checkpoint() adopts the saved file and those unsaved edits are dropped), theirs = the file now) through `project.merge.merge_project_data`: dicts merge key by key, lists of objects by `id`, else `track_id`+`parameter`, else `track_id`, and history entries are unioned. A list that the file leaves out because it is empty counts as empty (`project_merge_data`). Other lists (such as transcript words) merge as one value, so both sides changing one conflicts. The merge is adopted in place so later steps see it and is recorded as an `after merging concurrent edits` history entry. If both sides changed the same value, `ProjectMergeConflict` fails the job, saves nothing and asks for a re-run (a history move's conflict says to re-render the preview instead, since the move is already saved, or to check the history status first when another undo or redo moved the cursor). The job's own history entries go into the same locked commit (`save_merged(history_label=...)`); rollback on failure is in `project/history/rollback.py`, and an undo or redo made during the job conflicts at `history.lineage` (`ProjectWorkspace.save_merged`). The premix hash stays truthful: it records the gains the WAV was mixed with, so a volume saved mid-mix leaves the premix stale and the next Refresh or `master_loudness` re-mixes. Refresh renders inside `mutate()`, which re-reads the saved project under the cross-process lock.

### Derived-value caches

Three idioms cache a value derived from project data; pick by how the input changes:

- **Media on disk** — `functools.lru_cache` keyed on `util.project_state.file_revision(path)` plus the other inputs (`engines/asr_silence._cached_silent_fraction`). The file identity changes when the file does. `services/document/profile_warm.py` prepares the existing exact raw-dialogue level profile for one track/rate at a time at the request of the idle host UI. It owns a nonblocking background slot and a workspace admission lease, not a foreground render or commit lock. The same profile reader and revision-keyed records serve foreground edits, pipeline analysis and preparation.
- **Small immutable geometry** — `lru_cache` keyed on the content itself as a tuple (`engines/session_timeline._build_index` on clip keys). Building the key is cheap relative to the value.
- **Large in-memory data edited in place** — stamp against a bump-on-mutation revision and memo on the object (`Transcript.memoize_words` over `models/words_revision.py`, #729). Hashing the content would cost as much as the value. A path key is wrong here because loads and deep copies build new words without moving the revision. Memoized values must be immutable.

Never key a cache on object identity (`id()`) of mutable project data. A pass that only reads the project (captions, an export, one direction of the shots) needs no process-wide cache: it makes one `SessionTimeline(project, frozen=True)` and hands it on. That object looks up once which recording each clip plays (`clip_origin()`, `lane_player()`, from `engines/clip_origin.py`), the clips and spans of a lane and the index of a recording, and it goes when the pass ends, so nothing outlives an edit or a moved file. Inside a loop over clips, never build a resolver per clip. A slow read that many requests ask for while the project changes goes through `util/newest_read.py`: one read runs and at most one waits per key, no answer is kept, and no lock is held meanwhile.

The packet-scan LRU holds at most 1024 successful immutable float endpoints, keyed by canonical media path and revision, admitted FFprobe path and revision, and untrusted-input flag. Trusted scans cannot answer untrusted requests. Failed scans and revisions changed during scanning are retried on later calls. The separate `engines/media_probe.py` metadata cache returns copies of complete results. Same-stat replacements remain outside both caches' guarantees.

A process-wide memo that outlives one call and is not one of these three (an admitted binary pair, a parsed defaults file, a probe answer, the waveform index, pyramid header and PCM block LRUs) is a module-level `util.bounded_cache.BoundedCache`: a hard entry bound, its own reentrant lock (hold `cache.lock` across get, compute and put for single flight) and `clear()`. Register it in `tests/process_caches.py` ([testing.md § Host config isolation](testing.md#host-config-isolation)). Registries of live objects stay as they are: the weak-value sync store cache (`session_sync/log.py`, persistence.md) is lifetime management, not a value cache, and `SnapshotCache` bounds by bytes as well as entries.

### Transcript replacement plans

`edits/transcript_replace.py` owns literal whole-token phrase matching and an immutable source-keyed replacement plan. It fingerprints the complete candidate set and reuses `transcript_correct.correct_transcript_word` and the pure `build_phrase_replacement` policy on exact source words. Existing manual track correction keeps its current primary-view resolution. `TranscriptService.preview_transcript_replacement` returns a frozen `TranscriptReplacementPreview` (edges dump it with `.model_dump()`); `replace_transcript_matches` recomputes and validates it under one workspace transaction, assembles each source's replacement word list once without repeated full-list copies, leaves the combined transcript to the mutation hook (one re-merge per mutation when it exists), and records one undo action. The host preview route and document-command handler only parse and delegate.

### Exact-source word timing

`services/document/join_analysis.py` holds the read-only join analysis (`join_quality`, `join_qa_sweep`, `join_label`, `join_train`) as a `_JoinAnalysis` mixin of `TimelineService`; `join_results.py` types the label and train results.

`edits/transcript_timing.py` owns raw transcript identity, dependency guards, source bounds, overlap warnings and evidence invalidation. `services/document/transcript_timing.py` resolves the existing recording and current waveform metadata; `EditService` supplies the transaction and single history mutation. The Wordbar receives an on-demand context through a thin GUI route and saves through `SetTranscriptWordTiming`. Its raw preview is a local owned descriptor in the existing transport slice/controller, with separate source progress and no session transport publication. The shared waveform renderer accepts an explicit viewport for local source-clock editors. Existing timeline mapping and public raw/processed/mix semantics are unchanged.

### Captured fade dependencies

`edits/clip_fades.py` owns the immutable saved fade pair and its comparison.
`TimelineService.set_clip_fade` checks it under the workspace transaction before
history capture. The document payload requires the baseline. Local host MCP
can deliberately set both fades unconditionally through the same service.

### Document projection authority

`services/document_sync/projection_delta.py` compares projections built by `services/document_sync/projection_assembler.py`. A delta starts from what the host's open pages hold (`services/document_sync/page_views.py`). A guest's is both sides run through the guest read filter (`services/document_sync/guest_deltas.py`). It emits closed section operations with bounded row, word, and text splices. It does not persist another document model. The assembler owns the dependency census for the process-local immutable snapshot cache. The cache holds at most four entries and 16 MiB, and command admission follows SQLite commit while project ownership is held.

Document ownership uses ctime-inclusive file certificates and can force a workspace reload when the ordinary `FileRevision` signature is unchanged. The opaque state token combines those certificates with the journal head and assembler dependencies. It is independent of projection scope. The atomic state endpoint and every delta expose this token, so equal sequence numbers alone never certify an unjournaled predecessor.

The frontend document authority owns the immutable server view and project generation. Pending command drafts produce the displayed view and cannot become the next delta basis. All server document input uses that authority, including detail hydration and HTTP recovery. See [session-sync.md](session-sync.md#document-plane) for recovery and retry semantics.

A held fade, volume-envelope or pending-edit range nudge (and the matching precision drag) previews as a local `preview` draft in `document/pendingDrafts.ts`: a function of the latest project, not a copy of one. It applies only while the data under it is still what the nudge began from, so a push that changed that data shows as it is and the run sees it was outdated. A save that queues keeps the value shown through the command's own draft (`SetClipFade` has a `fade` draft kind, and an unsnapped single-range `UpdatePendingEdit` has a `pendingRange` kind that records only the bounds that differ from the edit it was saved against); the preview is dropped when the save settles, and a refused or cancelled one is reverted on the displayed project. Each preview belongs to the run or drag that set it, so no other holder of the same field clears it, and previews are applied after every command draft so a newer drag stays over an earlier save still in flight. A clip-edge trim is not a held control: its drag preview stays local to `useClipEdgeHandles`, and once the save begins, a queued `TrimClipEdge` is held by its own `trim` draft kind. That draft keeps the command as sent (clip, edge, source second, mode) and works out the displayed trim against the latest project every time, through `patchClipTrim` in `utils/ripplePreview.ts` (the client mirror of `plan_trim` and `apply_trim_geometry`, with the same limits clamp and the timeline end), so a ripple across every dialogue track shows as the server will apply it, and a project that already holds the trim shows unchanged. A trim made offline stays where the person put it until the queue drains.

Host realtime delivery uses one `/api/host/ws` connection with independent session,
document and recording planes. The route owns admission and lifecycle, delegates
mutations and snapshots to services on worker threads, and serializes output through
the bounded WebSocket writer. Teardown shields finite subscription and membership
cleanup from cancellation using AnyIO.

## Persisted-format developer checks

`scripts/project_compat.py` owns the generated project/history shape lock,
release ledger, byte capture, and fixture replay policy. It uses current runtime
readers and writers without adding compatibility paths to the application.
Concrete snapshot sections come from the episode model annotations, alongside
both validation and serialization schemas. Release evidence is append-only
against the trusted Git base. See [project-format.md](project-format.md).

## Testing

Pytest runs with a **95% coverage floor** (`pyproject.toml` → `[tool.pytest.ini_options]` / `[tool.coverage.report]`). See [testing.md](testing.md).

## Agent bundle

All skills and MCP template live under `.agents/`. See [setup.md](setup.md).

## Contributing

See [contributing.md](contributing.md) for where to add new operations.

Exact selected ranges and their implementation notes are owned by [daw-editing.md](daw-editing.md#exact-selected-ranges); occurrence proxy publication by [audio-engineering.md](audio-engineering.md#occurrence-proxy-publication). Video editing is being built behind the `PODCAST_VIDEO` host setting. [video-editing.md](video-editing.md) owns its decisions: cameras that follow dialogue tracks, the stored director, encoders, 4K and local video recording.
