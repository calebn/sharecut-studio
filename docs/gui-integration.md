# GUI integration

Guide for building a desktop or web editor on top of Podcast MCP services and MCP tools.

## Architecture

- **State:** `episode.sharecut` is the source of truth for clips, pending edits, FX chains, and `editorial.edit_log`.
- **Mutations:** Route timeline mutations through `EditService` / MCP tools or typed document commands (`POST /api/document/command` — never bare domain calls). Every mutation commits through `ProjectWorkspace.mutate()` to record history snapshots. On the web client, `api.ts` exposes `submitDocumentCommand`, `services/commandQueue.ts` persists/orders host and guest edits and gates result application on the active project, and `api/documentTransport.ts` posts to the host or guest endpoint.
- **ShareCut Studio:** See [daw-editing.md](daw-editing.md), [share-tokens.md](share-tokens.md), and [recording-session.md](recording-session.md).
- **Host MCP (local Streamable HTTP):** `gui/host_mcp.py` mounts `MCPServer` at `POST http://127.0.0.1:8765/mcp` against `app.state.served_project`. See [§ Local host MCP](#local-host-mcp).
- **Remote MCP (share tokens):** `gui/routes/remote_mcp.py` + `services/remote_mcp/` expose capability-scoped guest tools over JSON-RPC backed by `ShareService` / `DocumentSyncService`. See [host-online-relay.md](host-online-relay.md#remote-mcp).
- **Audio:** Rendered stems and premix live under `artifacts/`. Undo restores project JSON only; run `render_preview` or (as host) `history_undo(rerender=true)` afterwards. Agents cannot undo by default (`agent_review: off` permits undoing only the agent's own head step).

## Clocks

| Clock | Use for | Tools |
|-------|---------|-------|
| **Source** | Cut decisions, transcript words | `cut_*`, `search_transcript` `start`/`end` |
| **Timeline** | Play, chapters, ripple by time | `play_audio_tool`, `play_compose_tool`, `ripple_delete_tool`, `list_applied_edits_tool`, `update_chapter_tool` |

`search_transcript_tool` returns both clocks on each match.

### Ripple trim previews

`gui/web/src/utils/ripplePreview.ts` mirrors `edits/ripple.py` for trim drafts and drag arrows using shared test cases (`contracts/ripple-scope.json`) and constants (`contracts/trim-edge-limits.json`, `contracts/join-length-limits.json`, `contracts/ripple-scope.json`). Python reads the constants via `util/contracts.py`; the web app reads `gui/web/src/types/limits.generated.ts` (`scripts/export_limit_contracts.py`, `make schema-export`), which also carries the render plan format and semantics revision from `contracts/video-plan.json` checked by `gui/web/src/video/renderPlan.ts`.

A trim that newly moves a whole follower below timeline zero by more than 1 ns fails atomically with `ripple_before_zero` before any lane changes, preserving the rendered source clock without clamping followers. Invalid drag, keyboard, and nudge candidates retain the last valid draft and release only accepted geometry.

## Undo / history

- Interactive edits record two snapshots per action (`before …` / `after …`). `history_list` returns flat `entries` and paired `groups` stamped with `agent` and (for share edits) `guest`.
- `history_diff_tool` / `podcast history diff` returns structured clip/decision/mix deltas between indices.
- `history_restore_tool` / `podcast history restore` restores a step or saved snapshot as a new undoable step (re-render preview afterwards; no `rerender` option).
- `history_snapshot_save_tool` / `podcast history snapshot save` names the current state without adding a step and survives tail cuts.
- History snapshots reference transcript word objects (`objects/<sha256>`, [history.md](history.md)) rather than copying transcript arrays.
- Pipeline steps record one snapshot per changed editable state (`after {step}`); progress alone adds no row, and snapshot equality ignores `render_last_completed_step`.
- Studio Undo/Redo follow the [project-opening history policy](history.md#decision-history-intents-belong-to-a-project-opening): `UndoHistory` / `RedoHistory` require live ownership, never queue offline, and serialize across tabs. Applied snapshots include `history.groups`. With `rerender: true`, a post-move render failure or merge clash returns `409` (`conflict: true` / WS `Error`) instructing a preview re-render instead of repeating the undo/redo.
- After undo, check `render_status_tool` (`needs_rerender`). Stem staleness is scoped to tracks changed by the undo; mix-only undos stale only the premix.
- `PasteSegment` creates one undo step per paste: `gap` mode accepts dialogue/music/SFX and overwrites time on named tracks; `ripple` mode shifts downstream clips to make room.

## Applied-edit provenance

Committed cuts are archived in `editorial.edit_log` (retained when `edit_decisions` are cleared):

- `list_applied_edits_tool` / `podcast edit list-applied` filters by track or timeline window and includes `reason`, source/timeline ranges, and `params`.
- `ripple_delete_clips` / `delete_clips` records store `params.cut_spans` (`{track_id: [[start, end], ...]}` in timeline seconds) for `edit_impact_report` after the clips are gone.

## Read APIs for inspectors

| API | Purpose |
|-----|---------|
| `list_clips_tool` | Clip rows incl. `join_in_mode`, `source_id`, `source_duration_sec` (`number \| null`), opaque `recording_key` (`rec_<hash>` — shared across clips of the same file without leaking filenames to guests), `origin_track_id`, effective join render (`join_left_clip_id`, `join_render_mode`, `join_crossfade_ms`, `join_crossfade_blocked`, `join_borrow_sec`), and `timing_steps` / `timing_summary`. Host `ProjectView`/patches and share-guest views pass `include_timing_steps=True` (adding `timing` with `drift_ppm` and `range_seal` per `edits/clip_range_seal.py`); plain `list_clips` omits `timing` unless `--timing-steps` / `include_timing_steps=True`. `gui/web/src/utils/clipTiming.ts` mirrors `tests/fixtures/timing_map/cases.json` |
| `list_edit_decisions_tool` / `podcast edit list --pending` | Pending cuts with `kind`, `sound_kind`, `label`, and `suggested_action` (see [Pending edit `kind`](#pending-edit-kind)) |
| `list_applied_edits_tool` | Committed cut provenance |
| `edit_impact_report_tool` | Net seconds shortened (`cut - replace_gap_sec`, clamped at 0, per track in `by_track_sec`) plus applied-edit count from `editorial.edit_log` and applied `edit_decisions`; mutes/gap cuts add 0 s, accepted re-recorded takes count only the net shortening |
| `render_status_tool` | Stem freshness, premix, reconciliation stale, `auto`, and `pending` (`true` only inside Studio; `false` in stdio MCP/CLI) |
| `reconciliation_status_tool` | Transcript/audio drift flag |
| `GET /api/project/topology?path=&start=&end=` | Host-only (`_HOST_GATE`) adapter over `TrackTopologyService.report` returning `TrackTopologyReport`; `400` (`invalid_arguments`, `topology_invalid`, `invalid_audio`) / `404` (`audio_file_missing`). Previews reuse `POST /api/range-audio` or `GET /api/audio` |

Mutation tools return JSON with `operation`, echoed input params, and summary fields (`clip_count`, `affected_tracks`, …).

### Pending edit `kind`

Every `pending_edits[]` row carries `kind` (queue group), `sound_kind` (raw detector kind), `label`, and `suggested_action` from `edits/cut_policy.py::review_fields(reason)` (`propose_edits`, `list_edit_decisions_tool`, and `podcast edit list` emit the same four fields). UI code must group on `kind` and never parse `reason`.

- **Held agent commands (`type: "command"`):** Placed in `kind: "proposal"` with `command_type`, `overrides_audio_checks`, and `changes_since` (`null` when the base step was pruned/undone past). Guest projections and deltas strip `type: "command"` and `agent:<slug>` rows; guest decisions targeting one fail with `host_decides_agent_proposals`.
- **Staged record sessions (`ProjectView.session_suggestions[]`):** Host-only (`sanitize_guest_project_view` strips them from guests; built by `services/document_sync/projection_mapper.py::session_suggestions_for_view`) listing `status == "pending"` rows (`take_indexes` = sorted distinct `take_index` set; `take_count = len(take_indexes)`). Decided via host-only `AcceptSessionSuggestion`, `SkipSessionSuggestion`, and `SelectSessionTake`; a held replace returns `needs_confirmation`.
- **Camera program (`ProjectView.video`):** Host-only `ProgramView` (`services/document/video_probe.py::program_view`, `null` on audio-only projects, stripped for guests). Commands (`SetProgramMode`, `PinShot`, `SetShotAngle`, `UnpinShots`, `MarkShotsReviewed`, and overlay commands) project through `?phase=program` (and `comments` patches when cameras exist, since open comments lock shots). `locked_by` and `held_by_comment` are server-owned. Overlays are fetched via `GET /api/video/overlays` when `history.head_id` moves.

### Unsure words

One server-owned threshold governs unsure words: `analysis.unsure_word_confidence` (default `0.7` in `.agents/defaults/pipeline.yaml`, read via `config.defaults.unsure_word_confidence`, applied by `edits/unsure_words.is_unsure_word`). Suppressed and muted words never count, so the mapped `unsure` flag, `low_confidence_words_tool` / `podcast transcript review`, refine brief/status counts, pending cut `unsure_words`, and bulk-approve guards always agree. `gui/web/src/transcript/lowConfidence.ts` consumes the server flag.

Confirming a word ("Looks right") submits `CorrectTranscriptWord` with unchanged text, sets `confidence = 1.0`, `user_edited = True`, and `text_source` (`"person"` or `"agent"`), protecting it from automatic rewrites.

- **Per word:** `transcript.utterances[].words[].unsure` and `confidence` appear for the host and `GuestWords.SELECTABLE` (Commenter/Editor) links, and are omitted for `GuestWords.READING` (Viewer). Guest pending rows retain `unsure_words` only for `SELECTABLE` (`guest_selects_transcript_words`); otherwise only `unsure_count` is sent.
- **Per pending cut:** Source-clock pending edits carry `unsure_words` (`[{track_id, source_id, word_index, text, confidence}]` in word order) and `unsure_count` from `TranscriptService.unsure_words_for`; timeline-clock edits (splits, exact ranges) carry `[]` / `0`.
- **Bulk guard:**
  - `ApproveEdits`: when `skip_unsure=True` (default `false`), cuts overlapping an unsure word stay pending and return in `held` as `{id, label, reason: "unsure_word"}`; remaining edits apply as one history step (no save/history entry if nothing applies). The server evaluates saved transcript words under the project lock, never a client list. Bulk callers (`podcast edit approve --all`, Studio Review Queue **Cut all**, and any guest multi-edit `ApproveEdits` enforced by `services/document_sync/policy.py::must_skip_unsure`) apply the guard; single-edit approvals still cut.
  - `ApplySuggestedActions`: when `skip_unsure=True` (default `false`), `cut` / `shorten` hits over an unsure word stay pending and return in `held` and `held_unsure` (while `lower` / `leave` apply). `podcast edit apply-suggested` (all or multiple IDs, not revise) sets `skip_unsure=True`; every guest `ApplySuggestedActions` forces it (`must_skip_unsure_suggested`). `apply_edit_plan_tool` / `ApplyEditPlan` is unguarded (host and Editor guests only; absent from `services/remote_mcp/allowlist.py`).

| `kind` | `sound_kind` values |
|--------|---------------------|
| `filler` | `filler` |
| `pause` | `pause` |
| `repeat` | `repetition` |
| `false-start` | `restart` |
| `sound` | `acoustic`, `laugh`, `possible_word` |
| `proposal` | `null` (`add_chapter`, `apply_ducking`, `set_envelope` proposals from `services/document/pending_mapper.py`) |
| `other` | `null` (missing or unrecognized reason) |

`gui/web/src/types/project.ts` types the union as `PendingKind`; Review maps it to `DecisionKind` (`proposal` maps to the non-bulk `Proposals` group).

### Timeline-clock pending proposals (`add_chapter`, `apply_ducking`, `set_envelope`)

`services/document/pending_mapper.py::map_pending_edits_to_timeline` maps timeline-clock proposals with `source_start: null`, `source_end: null`, `source_start_timeline: null`, `source_end_timeline: null`, `timebase: "timeline"`, `mappable: true`, `kind: "proposal"`, `suggested_action: null`:

- `add_chapter`: `track_id: ""`, `track_ids: []`, `label: "Chapter"`, `chapter_title`, `chapter_url`.
- `apply_ducking`: `track_ids`, `track_id: track_ids[0] ?? ""`, `label: "Music ducking"`, `ducking_depth_db`, `ducking_region_count`, `point_count`.
- `set_envelope`: `track_id`, `track_ids: [track_id]`, `label: "Volume envelope"`, `point_count`.

### A/B audition window (pending preview)

`PlayService.play_pending_preview` backs `GET /api/pending-preview?path&edit_id&mode=current|suggested|ab&pad_sec`, `GET /api/review/{token}/daw/pending-preview`, `play_pending_preview_tool`, `podcast play pending-preview --padding`, and `guest_pending_preview`. On pinned Viewer/Commenter links (`frozen_review_view`), the guest route and MCP tool return `403 frozen_review_view` ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)).

- **Idle level-profile warm:** `useLevelProfileWarm` posts `/api/document/level-profile/warm?path` (cancelled via `/api/document/level-profile/cancel?path`) using a separate nonblocking speculative slot, never the foreground render lock, and writes no project or history state.
- **Window bounds & caching:** `pad_sec` is `0` to `10` s (default `0.5`; Review card uses `3`; out-of-range returns HTTP `422` / `pending_preview_pad_out_of_range`), clamped to timeline bounds and whole milliseconds. Cached files are keyed by window, pad, edit, and mix state (`pending_preview_cached_wav`); `POST /api/pending-preview/warm?edit_id&pad_sec` renders a pad under `_window_render_lock` without holding `render_lock` beyond each stale stem's own render.
- **Failure responses:** Rendering child failures return HTTP `500` with `X-Sharecut-Error-Code: pending_preview_render_failed`, `Cache-Control: no-store`, and fixed safe copy (no host paths or stderr). Unavailable Suggested/A/B previews (splits, off-timeline edits, empty cuts) return `pending_preview_unavailable`.
- **Placement headers (`PENDING_PREVIEW_HEADER_NAMES`):** Responses include `X-Preview-Edit-Id`, `-Mode`, `-Pad-Sec`, `-Start-Sec`, `-End-Sec`, `-Edit-Start-Sec`, `-Edit-End-Sec`, `-Suggested-At-Sec`, and `-Shift-Sec` (three decimal places, exposed via CORS). `Start`/`End` bound the file on its own timeline; `Edit-Start`/`Edit-End` sit on the current timeline; `Suggested-At` is the Suggested offset inside `mode=ab`; `Shift` is the post-edit timeline delta. `gui/web/src/audio/pendingPreview.ts` and `audio/previewPicture.ts` drive playback and camera sync.
- **Mix parity & adaptive FX:** Suggested applies only the target edit on a snapshot (`approve_edits` semantics) at the current premix headroom trim (`PlayService.mix_trim_db`) rather than the master stage, so A and B match each other in level while differing from mastered export by global gain (and approving a cut that removes the loudest peak can shift the real premix trim later). Tracks with adaptive effects (`loudnorm`, `afftdn`, `arnndn`, `acompressor`, `agate`, `deesser`) render with `PENDING_WARMUP_SEC` (`15.0` s) lead-in (`PENDING_HISTORY_SEC` = `600.0` s for `arnndn`) and `PENDING_TAIL_SEC` (`0.5` s) tail before cropping; fresh `premix.wav` / whole stems are sliced directly when valid.

### Pending edit `why`

`edits/tighten_hits.py::why_line` derives one plain sentence for `pending_edits[].why` (or `null` when omitted) per row without reading audio:

- Guest-authored rows (`author` matching `share:<id>`, `is_guest_author`) always get `null`; agent (`agent:<slug>`) and authorless edits with recognized tighten reasons retain lines, so a line does not prove engine origin.
- Pause lines report the full timeline gap recorded in `reason` (nonfinite or `>= 3600` s returns `null`). No line claims peer-speech clearance, and lines stay as proposed until the next proposal.
- Shared-link guests and `guest_list_pending_edits` receive `why`. Copy templates live in [communication-philosophy.md](communication-philosophy.md#why-lines-on-suggestions); `types/project.ts` types `why?: string | null`.

## Generated TypeScript types

`scripts/export_project_types.py` generates Biome-formatted `gui/web/src/types/project.generated.ts` (from `gui/schemas.py`) and `gui/web/src/types/documentCommands.generated.ts` (`DocumentCommandType` and `DocumentCommand` enum table) via `make schema-export`; `--check` runs in `make generated-check` and `frontend` CI. `gui/web/src/types/project.ts` re-exports generated types and narrows `dict[str, Any]` / re-requires always-sent fields.

Deliver's editable DAW ZIP export (`POST /api/export/daw`) shares the single pipeline slot without project adoption; see [daw-editing.md § Export an editable DAW session](daw-editing.md#export-an-editable-daw-session-from-deliver).

## Part export

`POST /api/export/deliverables` accepts optional `range` (`{start_s, end_s, name?, overwrite?}` in timeline seconds) on the single `export` pipeline-slot job, naming `<Episode> - Part <N>` by default. Validation before job start returns `400 export_range_invalid` (nonfinite, `< 1 s`, or outside timeline), `400 export_range_target_conflict` (`range` + `target`), `400 export_part_name_invalid`, `409 export_part_name_exists` (unless `overwrite: true`), or `409 export_part_name_reserved` (episode's own stem). In-flight failures set job `error_code` to `export_part_name_taken`, `export_part_replace_failed`, or `export_part_recovery_failed`. Job results add `part` and `file_ids`. `GET /api/export/files` exposes Parts as `kind: "part"` to the host only (never in guest listings or archive ZIPs). See [pipeline.md § Export a Part](pipeline.md#export-a-part-of-the-episode).

## One-off export variants

`POST /api/export/deliverables` accepts optional `target` (`broadcast` `-23` LUFS, `podcast` `-16` LUFS, `streaming` `-14` LUFS; `null`/omitted preserves canonical export).

- Variant jobs open a non-adopting workspace, never write project state or shared master artifacts, and allow a guest comment to advance the edit head between lock checks only when mix/request inputs match and only comments/retry records/history changed.
- Invalid `master` / `export` containers fail with `pipeline_config_value_invalid`; malformed format records fail with `export_variant_format_invalid`. Non-null `formats` overrides configured formats (even `[]`).
- `kind=bounce` jobs return `paths` and `file_ids` (`bounces/<name>`), exposed to the host as `kind: "bounce"` and excluded from guest routes and `GET /api/export/archive`. Explicit `track_ids` / `exact_range.track_ids` bounce muted tracks too; unscoped bounces skip muted tracks.
- Variant generation requires POSIX directory descriptors (Linux/macOS); unsupported hosts (including Windows) fail before staging with `export_variant_storage_invalid` while canonical exports remain available. CLI (`--target`) and MCP (`export_audio_tool(..., target=...)`) support named targets; guest target generation remains absent.

### Export settings evidence

`POST /api/export/deliverables/settings` (`Cache-Control: no-store`, host-only) reads effective settings without creating a job or render, returning `{status: "available", settings}` or `{status: "unavailable", code: "export_settings_unavailable"}`.

- `settings` (`ExportSettingsEvidence`) holds `version: 1`, SHA-256 `basis`, nullable `target`, finite `master_target`, finite `qc_limits`, and ordered `audio_formats` (`mp3`, `m4a`, `aac`, `opus`, `ogg`, `flac`, `wav`, `other`).
- Completed canonical and variant exports attach `result.applied_settings`; failed or cancelled runs omit it.
- `basis` hashes the private normalized recipe (types and order preserved; excludes metadata, paths, source identity, edit heads, and job IDs). Callers must correlate reads to project, intent, and generation and treat missing/superseded evidence as unknown.

## Progress

Shared contract: [progress.md](progress.md). CLI adapter flags: [cli-progress.md](cli-progress.md).

- **Split track audio:** Track views include `speaker_audio_sec` (audible span after clip edits, hard mutes, and saved Restore ranges; lowered spans still count).
- **`POST /api/pipeline/retry`:** Host-only resume of a `model_needed` failure from in-memory retained request (`{path, job_id}`), rechecking project revision under the commit lock. Exposes `retry_of` to host snapshots/SSE only; returns `404 pipeline_retry_unavailable`, `409 pipeline_retry_stale` (e.g., concurrent transcript edit invalidating overwrite consent), or `409 pipeline_busy`. Model downloads never auto-start a run.
- **Run-only flags (`POST /api/pipeline/run`):** `force_transcribe`, `retime_words` (re-times from ASR cache with `forced_alignment.enabled`), and `overwrite_edited` are never persisted. `GET /api/transcript/language-status?path=&language=` computes `stale_tracks` and `edited_stale_tracks` server-side so the client never compares language codes.
- **SSE & fallback polling (`usePipelineJob`):** `POST /api/pipeline/run` streams `GET /api/pipeline/events` (`start`/`update`/`message`/`heartbeat` plus ~1 s `status` keepalives that do not bump `last_progress_at`; `ElapsedProgressMixin` emits domain heartbeats every 5 s of silence). Completion emits an `ExternalMutate` document event ([session-sync.md](session-sync.md)). `usePipelineJob` falls back to 1 s `GET /api/pipeline/status` polling only while the stream is down (`onerror` or `5 s` silence) and separately polls every 5 s for jobs started elsewhere.
- **Stale threshold & announcements:** A running job with `now - last_progress_at > 15s` renders stale UI and triggers edge-only live-region announcements (`useStallAnnouncement`). Because `last_progress_at` uses host wall clock against client `Date.now()`, clock skew > 15 s on remote hosts can trigger visual stale copy.
- **Host MCP & job slots:** `JobManager` holds one pipeline-slot job (`pipeline`, `render_preview`, `bounce`, `export`, `analyze`, `split_speakers`) plus N `kind=agent` jobs (created via `compose_progress` once an in-process host MCP tool emits progress or runs `>= 1 s`). Failed jobs surface first-line `error_code` / `error_model` copy without host paths or stack traces. Cross-process CLI job adoption remains ROADMAP.
- **Guest progress:** Guest remote MCP (`install_guest_tool_progress`) emits MCP `notifications/progress` (when `progressToken` is set) and coalesces whitelisted updates (`<= 4/s`, no host paths) onto guest WS `plane: "progress"` — never host `/api/pipeline/events`.
- **Model downloads (`/api/bootstrap/*`):** Single server download slot (`409 bootstrap_job_running` on conflict) owned on the client by `ModelsProvider` (`gui/web/src/models/`).

## MCP progress

Host MCP wraps `add_tool` / `call_tool` with `progress_task` (best-effort `notifications/progress` plus in-process `JobManager` fan-out). Guest remote MCP (`/mcp/{token}/mcp`) streams `notifications/progress` when `params._meta.progressToken` is set plus the token-scoped guest WS progress plane. Domain code must call `resolve_progress()` / `progress_task` and never hardcode `NullProgress()` at MCP boundaries ([progress.md](progress.md)).

## Local host MCP

`gui/host_mcp.py` mounts the official SDK Streamable HTTP server at `POST http://127.0.0.1:8765/mcp` (loopback-only, DNS-rebinding protected, stateless without `Mcp-Session-Id`; `GET`/`HEAD` return `405 Allow: POST`). Tools run against `app.state.served_project` and respect `?profile=<name>` filtering ([mcp-setup.md](mcp-setup.md)).

- **Modern cancellation (`MCP-Protocol-Version: 2026-07-28`):** Clients cancel by closing the active `POST /mcp` request stream (`watch_disconnect` + `current_cancel_check()`). Separate `notifications/cancelled` POSTs under `2026-07-28` return HTTP `400` (`mcp_cancel_unsupported_protocol`).
- **Legacy cancellation (`notifications/cancelled` POST):** `gui/host_mcp_cancel.py` tracks in-flight calls in `HostMcpCancelRegistry` (`max_entries=256`, `ttl_seconds=3600`; overflow returns `429 mcp_cancel_capacity_exceeded`) keyed by `(served_project, profile, client_scope, request_id)` (client isolation via `?client=<id>`, `X-MCP-Client-Id`, or `X-Sharecut-Client`). Unique matches return `202 Accepted` and fail the call with JSON-RPC `-32800`; missing IDs return `404 mcp_cancel_not_found`, ambiguous IDs `409 mcp_cancel_ambiguous`, and invalid IDs `400 mcp_cancel_invalid_request_id`.

## Render preview and history

`render_preview` records history snapshots (`operation: render_preview`) so envelope changes from `mix_with_music` are undoable.

## Suggested GUI flows

1. **Load project** → `list_clips` + `render_status` + `history_list`.
2. **Edit** → mutation MCP tool → refresh clips + history groups.
3. **Inspect step** → `history_diff` on selected group indices.
4. **Undo** (host only by default; an agent is refused unless `agent_review` is `off`, and then only for its own head step) → `history_undo(rerender=true)` → `render_status`.
5. **Why was this cut?** → `list_applied_edits` at playhead time.

## Read-only DAW viewer

The viewer, its launch, routes, decisions, timeline layers, and frontend internals are in [gui-viewer.md](gui-viewer.md).

## Static assets and guest surfaces

- `GET /favicon.svg` is served from `gui/web/dist`. Hashed `/assets/*` use `Cache-Control: public, max-age=31536000, immutable`; HTML (`/`, `/r/{token}`, `/rec/{token}`) stays `no-cache`.
- `GET /r/{token}` and `GET /rec/{token}` return `200` with the app shell (`noindex`, `<base href="/">`, no share hooks) even for unknown/revoked/ended tokens so the guest app renders its invalid-link cover, while `/api/review/{token}/*` and `/api/rec/{token}/*` return coded `4xx` JSON.
- JSON responses use `GZipMiddleware`; `/api/host/ws` and guest WS negotiate permessage-deflate.
- Guest Studio (`share:{token}`) never polls `/api/pipeline/*`. `daw/project` sends a zeroed `edit_impact` stub, empty `social_clips`, stripped `words[]`, and raw-media pyramid tiles (no stems/PCM). On pinned Viewer/Commenter copies, `daw/project`, `daw/document/state`, and `guest_get_project` serve the frozen review snapshot (with live comments/history head), `daw/audio?kind=premix` plays the published review MP3/WAV, and live-timeline routes (`daw/waveform-snap`, `daw/range-audio`, `daw/pending-preview`, `daw/audition-context`, `daw/proxy/*`, and document commands) fail with `403 frozen_review_view` ([gui-viewer.md § Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605)).
- Record lobby (`/rec/{token}`) uses `GET /api/rec/{token}/bootstrap`, `WS /api/rec/{token}/ws`, and `GET`/`POST`/`DELETE /api/rec/{token}/upload`; host DAW uses `WS /api/host/ws`, `GET /api/record/state`, `POST /api/record/command`, and `GET`/`POST`/`DELETE /api/record/upload`. Mix-minus (`gui/web/src/audio/mixMinus.ts`) plays remote tracks only and never loads `/api/review/`.
- Utterance word spans map via `SessionTimeline.map_word_spans` (shared with export/doctor QC and `cutaway_word_ids`, retaining original word order and zero-length boundary behavior). Previews resolve the transcript's explicit source (`null` for primary-media aliases without an explicit transcript).

### Transcript check routes

Host-only routes (`authz_denied` `403` for guests/unauthorized remotes):

- `GET /api/transcript/refine/status?path=` reads gate state without writing and returns `TranscriptRefineStatusView` (`status`, `fingerprint`, `clear`, `stale`, `mode`, `source`, `notes`, `updated_at`, `low_confidence_words`, `low_confidence_threshold`, `hint`).
- `POST /api/transcript/refine/done {path, notes?, expected_fingerprint?}` marks checked via `TranscriptRefineService.mark_checked(source="user")` (idempotent while `done` and current; replaces `waived`; refuses `expected_fingerprint` mismatch with `409 transcript_changed` inside the write transaction; refuses text `> 2000` chars (`GATE_TEXT_MAX_CHARS`) with `400 gate_text_too_long`) and returns `TranscriptRefineStampView` (`TranscriptRefineStatusView` plus `history_head_id`, `null` on no-op).
- `POST /api/transcript/refine/waive {path, reason}` records a `waived` gate (`<= 2000` chars, else `400 gate_text_too_long`) and returns `TranscriptRefineWaiveResponse` (`status`, `updated_at`, `source`, `notes`, `transcript_fingerprint`, `history_head_id`).
- Web client helpers live in `gui/web/src/api/transcriptCheck.ts` (`loadTranscriptCheck`, `markTranscriptChecked`).

### Transcript find and replace

The host Transcript toolbar and Commands and shortcuts open a form to review literal replacements across source recordings. `POST /api/transcript/replacement-preview` delegates to `TranscriptService`; the `ReplaceTranscriptMatches` document command revalidates the preview and applies the complete set as one Undo action. See [the find-and-replace guide](daw-editing.md#transcript-find-and-replace) for matching rules, source scope, retiming, and queued delivery.

### Exact-source word timing adapters

Host word views carry `timing_target` (`{track_id, source_id, word_index}` from the supplying transcript, including `suppressed_only` rows).

- `POST /api/transcript/word-timing-context` (`{path, target, expected_word}`) delegates to `TranscriptService.word_timing_context`, returning raw media info, neighboring words, a source-clock window, and a stale token (`409` if the word changed, `404` if raw media is missing). Existing finite negative/reversed import timings remain inspectable for repair.
- `SetTranscriptWordTiming` (`{target, expected_token, start, end}`) calls `TranscriptService.set_word_timing` and emits a `TRANSCRIPT_AUDIO` delta (stale tokens conflict; guest shares cannot submit).
- `GET /api/audio` accepts optional `source_id` only for `kind=raw` or `kind=track` via `PlayService.resolve_transport_path` (omitting selects primary media).

### GUI audit refinements

- Shared dialogs mount outside inert chrome; phone Pipeline parameters suspend while model-download confirmation is open. See [gui-surface-audit.md](gui-surface-audit.md) for tested states.
- Holding Enter on buttons/links fires once (`gui/web/src/ui/pressOnce.ts`); the window keymap leaves bare Space/Enter on focused native buttons to the button while Space on the timeline canvas controls transport.
- Action bar pending verbs use `gui/web/src/utils/pendingOffersCut.ts` and `gui/web/src/commands/pendingDecision.ts`: non-split/non-exact-range suggestions (`pendingOffersCut`) show `Cut`/`Shorten`/`Lower` + `Keep` (`Cut` runs `ApproveEdits`, `Shorten`/`Lower` run `ApplySuggestedActions`), `leave` suggestions show `Leave`/`Reject` (`ApplySuggestedActions`), other audio-cutting `remove` edits (`pendingCutsAudio`) show `Cut`/`Keep` (`ApproveEdits`), and splits or timeline proposals show `Approve`/`Reject` (`ApproveEdits`/`RejectEdits`).
- Pending edge-drag refusals map HTTP status/error codes via `gui/web/src/utils/pendingEditLabels.ts::pendingRetimeRefusal` without leaking raw server text (`cut_scope_changed`, `project_version_newer`, `project_version_unsupported`, `project_not_found`, `project_unreadable`); transient `408`/`429`/`5xx`/network errors kept in the offline queue retry silently.

### Provisional recording timeline

While recording or paused, a dedicated timeline leaf renders an aggregate current-take band and needle from the server's Land-compatible take origin and monotonic clock (frozen on Pause, cleared on Stop, replaced by clips on Land). Overflow past saved media is visual scroll extent only and does not alter ruler/seek bounds. See [recording-session.md § Live take monitoring](recording-session.md#live-take-monitoring-on-the-timeline).

## Selected ranges in the GUI

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section covers GUI-specific rules.

- `gui/web/src/edit/rangeSelection.ts` resolves timeline/transcript selections into sealed targets; `gui/web/src/commands/rangeActions.ts` shares action descriptors, permission reasons, and in-flight guards across desktop and phone.
- Selecting an object does not open the Inspector; `Inspect` (`I`, button, double-click, or second tap on a selected phone track) opens it. Cut-away pending edits omit timeline marks and appear at the end of their Review Queue group.
- `range_seal` / exact-target checks ignore JSON key order while keeping sealed values and ordered arrays intact; stale targets discard prepared audio inline.
- Live guest links pause proxy transport while playing a local rendered source preview; pinned Viewer/Commenter copies (`403 frozen_review_view` on `daw/range-audio`) play only the published review mix.
- Exact pending Current/Suggested/A/B requires the full mix (`premix`); guest range Play never renders stems. Rendered pending previews, host processed playback, published review mixes, and live masked guest proxy chunks all honor clip-local mute envelopes ([transcript-reconcile.md § Reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges)).

### Applied edit recovery

The Applied edit inspector enables **Restore** only when `rec.restore.state === "ready"` (typed `inverse`: source MUTE archives, exact-range/off-speaker mutes, auto-applied ripple cuts, and Script cuts) and the viewer has edit access; cuts touched by later cuts report `blocked`. Trims, moves, clip deletes, `gap` range cuts, and overlapping range mutes report `history_only` and refuse direct restore with `local_restore_requires_history`. See [history.md § Individual Restore](history.md#individual-restore-and-whole-action-undo).

### Completed cut publication

Studio's trusted interactive adapter supplies manual intent for cut gestures and explicit approvals, bypassing acoustic peer-speech vetoes while keeping placement, source identity, pad hulls, bounds, and receipts mandatory. Programmatic document commands, CLI, and MCP retain fresh acoustic checks.

Moving a clip without dragging is in [daw-editing.md § Move clips without dragging](daw-editing.md#move-clips-without-dragging).

## Current-occurrence automatic reduction

- `GET /api/clips/{clip_id}/bleed?path=&track_id=` inspects one clip occurrence and returns an opaque Restore target.
- `gui/web/src/edit/clipBleedSession.ts` (`clipBleedSession`, driven by `stage/edit/ClipAutoReductionRow.tsx` and `stage/edit/bleedSections.tsx`) owns read generations, selection, and `RestoreClipBleed` / Undo state; `bleedAttenuation` selections stay local and off the session wire.
- Proxy manifests pair legacy and occurrence artifact descriptors with the displayed project basis (serving live links; pinned Viewer/Commenter copies receive `403 frozen_review_view` on `daw/proxy/manifest`). Mismatched variant pairs hold timeline audio rather than falling back to stale premix. Derived manifest publication updates the project certificate without advancing editable History.

## Settings sheet

`gui/web/src/settings/SettingsSheet.tsx` (`SettingsHost.tsx`) exposes Appearance, Saved in, Longest automatic join fade, Collaboration, AI assistants, video rows, and Storage / Models / Segment library / Commands and shortcuts links. AI assistants is host-only (omitted from guest views): `SetAgentReview` toggles `off` / `required`, and `meta.agent_review_changed` (`{at, actor_kind, surface}`) reports the last change's origin.
