# GUI viewer

The DAW viewer and ShareCut Studio frontend: launch, host MCP, HTTP and WebSocket APIs, client contracts, decisions, timeline layers, and frontend architecture. [gui-integration.md](gui-integration.md) owns shared adapter contracts across CLI, MCP, and GUI. [daw-editing.md](daw-editing.md) owns editing semantics.

## Frontend foundation

ShareCut Studio (`gui/web/`) uses React and plain CSS with no Tailwind or shadcn. Semantic theme tokens live in `gui/web/src/styles/theme/` (`data-theme` and `prefers-color-scheme`), shared UI chrome lives in `gui/web/src/ui/` (see [`gui/web/docs/ui-library.md`](../gui/web/docs/ui-library.md)), shared comment components live in `gui/web/src/comments/`, and domain CSS is imported from `gui/web/src/styles/daw.css`. See [`gui/web/README.md`](../gui/web/README.md).

## Launch

`src/podcast_mcp/services/app/` owns the shared CLI/MCP viewer launch path. Host binding authorization lives in `src/podcast_mcp/services/session_sync/`, and `src/podcast_mcp/gui/routes/` keeps thin FastAPI wrappers.

```bash
uv sync --extra gui
cd gui/web && npm install && npm run build && cd ../..
podcast gui --project /path/to/episode.sharecut
```

`python -m podcast_mcp.gui.serve --project` adopts a retired entry file and fails with the same coded error as `podcast gui`. When the web build is missing, `podcast gui` logs one startup warning, `GET /` returns a 503 HTML setup page, and `open_gui_tool` returns `static_built: false` with build instructions while API and `/mcp` routes stay active. See [setup.md](setup.md#web-build-in-wheels).

### First-run setup

First-run setup checks FFmpeg readiness and downloads model assets on demand only (`gui/web/src/stages/home/SetupCard.tsx`):

- **Get ready** downloads every missing supported model, including the word aligner and speaker model. Nothing downloads until the user explicitly triggers **Get ready**, **Get**, **Update**, or **Try again**.
- **Audio tools (FFmpeg)** status stays visible even when dismissed (`sessionStorage` `sharecut.setup.notNow`). Import and Record refuse to start an episode until audio tools are ready.
- **Unsupported models:** The frontend never offers downloads when `/api/bootstrap/status` marks a row `unsupported` (for example hosts without audio processing, or iOS without ONNX runtime for word timing and speaker split). `tests/fixtures/bootstrap_status/unsupported.json` pins the `/api/bootstrap/status` payload for these cases (`scripts/export_bootstrap_unsupported.py`, verified by `make generated-check`).

#### Decision: Offer a recommended setup for each supported feature

<!-- decision
id: D-setup-recommended-models
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- #1998 owner direction for in-app setup, including optional downloads and a recommended choice per feature
enforced-by:
- gui/web/src/models/ModelsSheet.test.tsx::keeps an initial status failure truthful and recovers when status is retried
- gui/web/src/models/ModelsSheet.test.tsx::says the tools are not there yet and offers no Get, size or retry on any row
enforcement: pending #1998
-->

Setup covers the models and runtimes each supported feature needs, preselects one recommended option per feature, shows size, disk space, and license, allows skipping or retrying, and only offers downloads the device can run. The [model inventory](model-inventory.md) lists current coverage.

#### Decision: Get ready includes the word aligner, and imports made meanwhile process themselves

<!-- decision
id: D-setup-includes-aligner
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- #2279 owner, asked whether Get ready should include the word aligner: "Yes, include it"
- decided 2026-11-05: setup includes aligner
- Owner, 2026-11-20: "Yes" to queuing imported episodes until the models arrive
enforced-by:
- gui/web/src/stages/home/homeModel.test.ts::lists every model still to fetch, the word aligner and speaker model included
- tests/test_setup_runs.py::test_import_intent_stays_pending_until_ready_and_starts_without_a_page
-->

One-step setup downloads the word aligner along with the other supported models. An episode imported while setup is pending queues and processes automatically once the models arrive.

### Models sheet

`gui/web/src/models/` (`ModelsProvider` and `ModelsSheet.tsx`, host only) fetches `GET /api/bootstrap/status` and `status-job` on mount, on size change, and when a job finishes. The server enforces a single download slot; `DELETE /api/bootstrap/models/{id}` deletes only Studio-downloaded weights (refusing env-configured `PODCAST_MCP_RNNOISE_MODEL` / `PODCAST_MCP_SPEAKER_ECAPA_MODEL` paths with `409 model_not_removable`, and active jobs with `409 bootstrap_job_running` or `pipeline_busy`).

### Home and Settings

On loopback, `--project` is optional and `/` renders Home (`gui/web/src/stages/home/HomeScreen.tsx`), listing up to 20 recent episodes (`recent_projects.json` in `PODCAST_CONFIG_DIR`), the Segment library, **Import audio**, and **Record**. Removing a card (`DELETE /api/projects/recent`) updates only the list. Dropped files outside `AUDIO_MEDIA_EXTENSIONS` (`gui/web/src/ingest/dropLabels.ts`) are rejected before creating a workspace under `PODCAST_WORKSPACE_ROOT` (`~/ShareCut` by default).

Settings (`gui/web/src/settings/`, host only) controls theme (`localStorage` `daw_theme`), workspace **Reveal** / **Move**, **Models**, **Storage**, **Segment library**, and **Commands and shortcuts**. Move waits for saving/queued edits, guards against active recording rooms, and blocks new edits on the old path until the move resolves or the page reloads.

### Pinned episode

`GET /api/project` (and create/open) pins `served_project` for host MCP; only **New project** calls `POST /api/project/close` to unpin it. While pinned, bare `/` 307-redirects host-authorized requests to `?project=<served>` (`/?home=1` shows Home without unpinning), and `/?project=<other>` returns HTTP `403` (JSON for API clients, an owner-only error cover for `text/html` host requests; relayed `x-sharecut-relayed` requests always receive JSON `403`). Non-loopback binds require `--project` and do not mount `/mcp`.

### Host authorization

Loopback Studio is a privileged local RPC: `HostOriginBindingMiddleware` rejects forged `Host` and `Origin` headers on host APIs, and `src/podcast_mcp/gui/routes/deps.py::require_host` refuses relayed traffic (`x-sharecut-relayed`). Under strict authz, host routes require a loopback peer or `PODCAST_SESSION_TOKEN`. On platforms where `HostPlatform.loopback_is_trusted` is false (such as iOS), every owner route requires the owner session cookie regardless of strict mode, and `/mcp`, handoff routes, and OpenAPI docs are disabled. See [host-online-relay.md § Security notes](host-online-relay.md#security-notes).

### Tunnel status and memory

`GET /api/tunnel/status` (host role, feature `tunnel.status`) returns cached tunnel state without tokens ([host-online-relay.md § Tunnel status](host-online-relay.md#tunnel-status)). `src/podcast_mcp/gui/heap_trim.py` runs glibc `malloc_trim(0)` every 30 s while serving and is a no-op on non-glibc platforms.

### Native shell and agent launch

- **Native shell:** Tauri 2 under [`gui/desktop/`](../gui/desktop/) spawns `podcast gui` and opens a WebView on the same URL ([desktop-packaging.md](desktop-packaging.md)).
- **Wildcard binds (`--host 0.0.0.0`, `::`, or blank):** Studio returns loopback (`127.0.0.1` or `::1`) as `url` and the default-route interface address as `network_url` (omitted from assistant launches and `--dev` output). Subsequent launches reuse a healthy running Studio only when host and `--tls` certificate match; non-loopback links carry the session token only for the host itself (never for assistants, and never written to disk).
- **Agent launch:** `open_gui_tool` / `podcast gui --background` reuse a healthy server on `:8765` or start one. `tls=True` (`--tls` or `POST /api/shares/network-viewer`) serves HTTPS with a self-signed cert under `cache_dir()/tls` (required for iOS Safari AudioWorklet on a LAN IP). Non-loopback binds share delegated-sharing authorization (`OpenNetworkViewer` approval in Studio's Review queue when unapproved). Skill: `podcast-open-gui`.

### Embedded entry

`src/podcast_mcp/gui/embedded.py` serves Studio in-process for hosts that cannot spawn `podcast gui` (such as iOS):

- `start()` builds the FastAPI app once with `host_mcp=False`, binds `127.0.0.1:0` once, runs uvicorn via `src/podcast_mcp/gui/bind.py::build_gui_server` (20 s WebSocket ping/pong keepalive) on a daemon thread, and returns `Started(port, exchange_code)`.
- On hosts with `loopback_is_trusted=False`, `exchange_code` is single-use and traded at `/api/session/exchange?code=...` for the owner session cookie.
- Lifecycle states are `Idle`, `Serving`, `Failed` (retryable on the same bound socket), and `Stopped` (terminal; `stop()` cannot be followed by `start()` because `create_app` / lifespan own shared leases and watchers). Failed starts write tracebacks to `engine.log`.

## Local host MCP

While `podcast gui` runs on loopback, Studio exposes a stateless Streamable HTTP MCP server at `http://127.0.0.1:8765/mcp` (POST only; GET and HEAD return `405 Allow: POST`). Host `tools/call` targets `served_project` and shares process-local admission with model removal (returning retryable `job_running` during removal). Legacy protocol cancellation uses `notifications/cancelled` (`mcp_cancel_ambiguous` / `mcp_cancel_not_found`); modern clients close the POST stream (`mcp_cancel_unsupported_protocol`). `GET /api/host-mcp/activity` reports whether `/mcp` is mounted and when the last 2xx POST occurred in memory. Guest and collaborator agents use `{base}/mcp/{token}/mcp` ([host-online-relay.md](host-online-relay.md)).

Dev mode (API `:8765`, Vite `:5173` with `/api` proxy):

```bash
podcast gui --project /path/to/episode.sharecut --dev --no-open
cd gui/web && npm run dev
```

## Project, track, and audio ingest

Host and `edit` share guests may add tracks, attach or replace audio, edit track metadata, and remove tracks via `gui/web/src/ingest/ingestFiles.ts` (upload bytes first, then submit document commands; permissions in `gui/web/src/shareMode.ts`). Creating, opening, closing, picking, revealing, duplicating, and moving projects are host loopback-only.

- **Create and open refusals:** Blank `workspace_dir` places `<name>` under `PODCAST_WORKSPACE_ROOT` (default `~/ShareCut`), rejecting Windows reserved device names (`400 project_name_reserved`) on all OSes and existing episodes (`project_create_failed`). Missing/non-folder/empty-folder/invalid-UTF-8 paths map to `400 project_folder_missing`, `project_not_a_folder`, `404 project_not_found`, and `400 project_path_invalid`.
- **Duplicate:** Copies media, transcripts, and active de-bleed/gate-fill files (excluding `history/` and other `artifacts/`) into `<name> copy`.
- **Move (`POST /api/project/move`):** Atomically renames the episode folder to `dest_parent` on the same volume, updates the share registry, recent list, `served_project`, and queued job paths, and reloads clients. Refusals include `400 move_dest_invalid`, `409 move_busy_jobs`, `move_room_open`, `move_others_connected`, `move_dest_exists`, `move_cross_volume`, `move_in_use`, `project_busy`, `project_moved_partial`, and `500 move_failed`.

## Transcript and project error contracts

- **Transcript speaker editing:** Renaming a speaker in the transcript submits `SetTrackMeta` across the track while preserving audio, word timing, and track identity.
- **Transcript refine recovery:** `POST /api/document/command` returns `409` with `X-Sharecut-Error-Code: transcript_refine_required` until the transcript check is marked done or waived (`POST /api/transcript/refine/done`, `GET /api/transcript/refine/status`, `POST /api/transcript/refine/waive`). Guests with edit access waive via the share review route. Waiving never auto-approves the pending edit.
- **Busy project (`503`):** Lock contention on `project_commit_lock`, `render_lock`, or workspace quiescence falls through to `src/podcast_mcp/gui/routes/deps.py::project_busy_exception_handler` (`503`, `X-Sharecut-Error-Code: project_busy`, path-free message). Guest review and recording WebSockets close `1013` on setup contention or emit `invalid_state` (`error_code=project_busy`) on active commands. See [architecture.md § Staleness](architecture.md#staleness) and [persistence.md](persistence.md).
- **Host file not private (`500`):** Non-private share registries or review staging folders raise `RegistryPrivacyError` (`registry_not_private`) or `ReviewPrivacyError` (`review_artifacts_not_private`), returning HTTP `500` with `X-Sharecut-Error-Code` and path-free messages to non-host callers. See [share-tokens.md](share-tokens.md).

## CLI commands while Studio is open (#1733)

While a Studio serves a project, CLI and stdio MCP project commands hand off to it so Studio remains the single writer and updates live (`src/podcast_mcp/services/app/studio_handoff.py`, `src/podcast_mcp/cli/handoff.py`, `src/podcast_mcp/gui/routes/handoff.py`).

- **Announcement:** Studio maintains `artifacts/studio-host.json` (mode `0600`, holding run id, pid, host, port, per-run token, and optional `tls` cert path), rewriting it every 2 s if missing or pointing to a dead local PID. With `--tls`, callers pin exclusively to the first certificate in the announced cert file and verify the announced address SAN.
- **Discovery and ping:** Discovery matches `episode.sharecut` by filesystem identity in the same parent folder and requires the served filename (`project_alias` error on distinct hardlinks). Loopback or wildcard binds ping `GET /api/handoff/ping`; non-loopback binds (`127.0.0.2` or LAN) refuse CLI/MCP writes without pinging (`PODCAST_NO_STUDIO_HANDOFF=1` opts out).
- **Routing and safety:** Local-only command groups (`gui`, `play`, `record`, `tunnel`, `relay`, `fixture`, `config`, `setup`, `doctor`, `bootstrap`, `session`), `--help`, stdin paths, and policy-gated non-undoable/export commands under review run in the caller directly. Handoff requires matching `PODCAST_*` env settings (excluding secrets/tokens and `PODCAST_ACTOR`). Runs execute via `POST /api/handoff/run` (max 8 concurrent, cooperative cancel via `POST /api/handoff/cancel`). A lost reply after dispatch fails closed without falling back to a direct write. Stdio `podcast-mcp` follows the same handoff when Studio mounts `/mcp` and errors if Studio is unreachable or drops mid-call.

### Decision: The CLI hands edits to a running Studio

<!-- decision
id: D-cli-hands-off-to-studio
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1733 owner, on the recommendation to hand commands to the running Studio: "I like that"
manual-review: Reviewers of CLI handoff changes check that Studio stays the only writer
-->

While a Studio serves a project, CLI project commands run through it, so there is one writer and the screen updates live.

## Timeline interaction and clip contracts

- **Keyboard clip handles & stale fades:** One Tab stop per active lane (`]`/`[` cycle handles/edges). Fade and trim edits capture baselines (`SetClipFade` sends both lengths and curves as `expected`) so stale pairs fail before history capture with `clip_fade_changed` (`Needs attention` triggers a project refresh).
- **Pointer draft ownership:** Timeline body gestures allow one active owner keyed by project path and epoch; Escape cancels the gesture without registering a second global `keydown` listener.
- **Crowded timeline targets:** Overlapping targets resolve through `HIT_KINDS` in `gui/web/src/timeline/inputContract.ts` rather than CSS `z-order`. Contract: [touch-editor-decisions.md](touch-editor-decisions.md#shared-hit-resolver-1051).
- **Clip join fields:** `join_render_fields` (`src/podcast_mcp/engines/clips_ops.py`) exposes `join_left_clip_id`, `join_render_mode`, `join_crossfade_ms`, `join_crossfade_blocked` (`not_abutting` | `no_fade_out` | `no_fade_in` | `no_headroom`), and `join_borrow_sec`. `gui/web/src/audio/renderClock.ts` (pinned by `tests/fixtures/render_clock/cases.json`) and proxy scheduling share this join math. `SetClipJoin` updates mode and fades in one undo step; `SetJoinMode` changes only the mode.

## Layout (Reaper-style)

The frame provides one transport across all stages except Record, track headers (`gui/web/src/stage/edit/TrackColumn.tsx`), timeline canvas, floating/sheet Inspector, Script, History sheet, Review queue, and Prepare view.

### Decision: Move freely between stages, including Record

<!-- decision
id: D-stages-free-navigation
status: accepted
date: 2026-10-25
decided-by: calebn
evidence:
- #2279 owner chose Direction C, including a return to Record at any point (https://github.com/calebn/sharecut-studio/issues/2279#issuecomment-6691367991)
- #2295 Home and Prepare scope
enforced-by:
- gui/web/e2e/stage-shell.spec.ts::switches stages from the Stage bar and the keys
- gui/web/e2e/stage-shell.spec.ts::keeps the tab bar on every stage, Record included
-->

The stage bar groups work by task. The host can switch stages in any order without finishing the current task first. **Record** stays available for additional sessions in the same episode.

### Decision: Keep Player actions discoverable as space changes

<!-- decision
id: D-player-fit-and-status
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4569 owner approved the four Player choices (https://github.com/calebn/sharecut-studio/issues/4569#issuecomment-7440975301)
enforced-by:
- gui/web/src/system/Player.test.tsx::moves focus to the twin toggle when the audio error badge expands and Collapse folds it
- gui/web/src/system/Player.test.tsx::labels Comment and Retry in the expanded Player
- gui/web/src/system/Player.layout.browser.test.tsx::keeps A and B while there is room, and Following marked, at 200% text
-->

Available Player bar space determines when **A**, **B**, and **Comment** fold out of view. When **Retry** does not fit, an audio error badge and accessible label sit on the expand button; **Following** keeps a distinct icon and accessible status.

### Record has no Player

Opening Record stops playback and previews with the playhead preserved. There is no Play/Stop, Space does nothing, J/K/L report in the status line without a toast, and leaving Record does not resume playback.

#### Decision: Playback keys cannot start or stop a recording

<!-- decision
id: D-record-no-player-keys
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #5061 owner asked for the best practice and said to go with it
enforced-by:
- gui/web/src/keymap/listener.test.tsx::says %s has no player on Record in the status line without a toast
-->

No playback key starts or stops a recording on the Record stage.

### Role control and hints

The guest Role button explains the guest's capabilities; dismissals are stored per link token digest, never the raw token. On an Editor link, a second hint reminds the guest after their first applied host edit that edits change the shared episode.

#### Decision: Commands a role can never use are hidden

<!-- decision
id: D-palette-hides-role-rows
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #4019 owner, to hiding rows a guest role can never use: "Great, let's do that."
enforced-by:
- gui/web/src/stage/dialogs/guestPaletteRows.test.ts::lists a Viewer only what it can use, with a reason on the two that need a range
-->

The command palette leaves out rows a guest's role can never use. Rows that only wait on state stay greyed with a reason.

### Track headers and History sheet

Track headers (`gui/web/src/stage/edit/TrackColumn.tsx`) sit in a sticky column inside `.timeline-scroll`, displaying the avatar peak ring, Mute/Solo buttons, and saved volume `fader_db` (−60 to +12 dB) when wide enough (else moving level to the Mix sheet and Track details).

The History sheet opens from header Undo or Commands and shortcuts, naming each mutation in plain language (omitting mix renders), showing **Undone** / **You are here**, allowing host-only **Snapshots** and preview/restore (`RestoreHistory`), and virtualizing at 200+ steps.

### Script and selection

The Edit Script groups consecutive same-speaker utterances into turns:

- Click seeks, double-click selects a word, triple-click selects a sentence, Backspace cuts at a caret (host/Editor), and Shift-click/drag extends ranges across speakers/placements.
- Hosts and Editors can fix text (`Enter` / `F2` / double-tap) and **Ignore / Restore** words; Commenters/Viewers seek (and Commenters select ranges when allowed).
- A Script selection survives edits only when the same word identities remain provable (clearing on merge, deletion, respelling, or renumbering conflicts). Single-speaker selections highlight audible intervals only on that speaker's track.

#### Decision: Highlight selected words on the matching speaker track in Edit

<!-- decision
id: D-script-speaker-track-highlight
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #3770 final owner scope for the Edit timeline and Review overview
enforced-by:
- gui/web/e2e/edit-action-bar.spec.ts::selected Script words highlight only their speaker's timeline lane
-->

In Edit, selecting words from one speaker highlights their audible positions only on that speaker's track. The host and Editor see the same highlight. Viewers and Commenters keep the transcript and episode overview in Review, without speaker lanes.

#### Decision: The Script does not follow or highlight muted or bleed words

<!-- decision
id: D-script-follow-skips-muted
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1754 owner: "muted words or bleed shouldn't have the transcript follow/highlight it"
manual-review: Reviewers of Script playback changes check this, because no single test proves the whole rule
-->

While playing, the Script's current-word highlight and follow skip words that are muted, including words muted as bleed, and words on a silent track.

#### Decision: There is no Blade tool

<!-- decision
id: D-no-blade-tool
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294 owner: "go" to the Edit stage defaults
enforced-by:
- gui/web/src/timeline/TimelineView.test.tsx::splits at the pointer time on an Alt-click of empty lane
-->

Splitting needs no tool mode. Alt-click splits at the pointer, the Split button and the S key split at the playhead or selection, and touch uses the button or the create menu.

## Responsive shells

Phone (`<768`), tablet (`768 to 1194`), and desktop (`>1194`) (`ShellBreakpoint` in `gui/web/src/state/types.ts`) share domain components and `SELECTION_SURFACES` (`gui/web/src/inspector/selectionSurface.tsx`) while adapting chrome (`StageFrame` wrapping `StageFrameView`). Full breakpoint, touch-target, safe-area, and gesture mapping live in [gui-mobile.md](gui-mobile.md) and [interaction-system.md](interaction-system.md).

- **Inspector placement:** Desktop and tablet show a floating card anchored near the Action bar/selection; phones use a bottom sheet (`D-inspector-sheet-no-column`, [gui-mobile.md](gui-mobile.md#browser-chrome-safe-areas-and-home-screen-1077)). Touch controls maintain the `--touch-min` (44 px) floor.
- **Offline and storage health:** `gui/web/src/state/storageHealth.ts` tracks `snapshot`, `queue`, and `prefs` persistence errors. Full (`QuotaExceededError`, `NS_ERROR_DOM_QUOTA_REACHED`) or blocked (`SecurityError`, `InvalidStateError`) IndexedDB state leaves guests `ready` with `"Not kept on this device"` while hosts retain `Save failed` and **Retry**. Offline screens (`SCR-GUEST-OFFLINE`) cover `GuestPageCover`, `LoadFailureCover`, **Needs attention**, and `SaveIndicator`.

#### Decision: The Inspector opens only on request

<!-- decision
id: D-inspector-on-request
status: accepted
date: 2026-10-27
decided-by: calebn
evidence:
- #2294 owner: "go" to the Edit stage defaults
enforced-by:
- gui/web/src/stage/edit/useInspectorOpen.test.tsx::stays shut for a selection alone and opens on Inspect
- gui/web/src/stage/edit/EditWorkspace.test.tsx::opens the Inspector card on Inspect, never because something is selected
-->

Selecting something does not open the Inspector. Inspect (the I key, a button, or double-click) does, except an armed range on phone and tablet.

#### Decision: A guest's saved copy opens offline for seven days

<!-- decision
id: D-guest-offline-saved-copy
status: accepted
date: 2026-11-20
decided-by: calebn
evidence:
- #3891 owner, on the offline cover and saved copy behaviour: "sounds good"
enforced-by:
- gui/web/src/utils/savedCopyAge.test.ts::permits reopening before seven days and refuses it at the boundary
-->

A guest who loses connection is informed, can reopen the share link's saved copy offline for seven days after save, and loses the cached copy once the host confirms the link ended.

## Project save state

`gui/web/src/stage/frame/saveState.ts` derives one save state (`Saving`, `Waiting to send`, `Save failed`, `Unkept`, `Saved`) rendered by `SaveIndicator` in the header (no separate banner row). Shape and icon carry state alongside color tokens (`WCAG 1.4.1`).

- **Away detection (guests):** Two consecutive transport/timeout/`502`/`504`/non-busy `503` failures (or one when `navigator.onLine` is false) enter Away and probe `GET /daw/meta` until an answer clears it (`409 share_paused` and `401` hold queues in `gui/web/src/state/editHold.ts`).
- **Guest comment outbox:** Unanswered comment posts (`15 s` timeout) queue in IndexedDB (`outbox:{token}`, `outbox-returned:{token}` on 4xx refusals) with idempotent client keys (`g-{share id}-{key}`) and drain under lock `sharecut-outbox:{token}`.
- **Unwritable project:** `src/podcast_mcp/util/write_failure.py` classifies write failures across HTTP, MCP, and CLI as coded `5xx project_write_failed` or `project_saved_write_failed` (policy denials stay `403`). Missing (`404 project_not_found`) or damaged (`500 project_unreadable`) files trigger `Save failed`.

### Decision: A save problem is always visible and recoverable

<!-- decision
id: D-save-problem-visible
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2157 owner, 2026-10-22: "if files are saved, we should not show the red light"
- #5061 owner, 2026-12-06: show "Save failed" in words on the phone header, and offer Retry and a copy from the light
enforced-by:
- gui/web/src/stage/frame/saveState.test.ts::is a failed save when the project file is missing or damaged
-->

The light turns red only when something was not saved. A failed save is named in words, with Retry where retrying helps and Download a copy for the host.

## Live project reload

The viewer polls `GET /api/project/meta` every 30 s (`SANITY_POLL_MS` in `gui/web/src/state/syncCadence.ts`) and on tab focus (stat plus `document.db` read, no project parse), refetching `GET /api/document/state?phase=shell` if `mtime_ns`, `size`, or `server_seq` moved ahead without reinitializing the store. JSON responses use gzip and WebSockets use `permessage-deflate`; audio `FileResponse` is not gzipped.

- **Host socket:** `WS /api/host/ws` multiplexes session, document, and recording planes (`POST /api/document/command` handles document writes).
- **Guest socket:** `WS /api/review/{token}/daw/ws` multiplexes session, document, and guest `progress` planes with sanitized snapshots and assigned `guest-{share_id}-...` `client_id`.
- **Close codes:** `4403` revoked grant (terminal for tab), `4400` version/open failure, `1001` workspace quiescence/move drain (`workspace relocating`), `1013` workspace busy (`workspace busy`).

## Progressive project load

First paint runs in three phases so chrome does not wait on transcript `words[]` or history groups:

1. **Chrome:** Skeleton chrome mounts with `project === null` once `?project=` or share token is known.
2. **Shell:** `GET /api/document/state?phase=shell` (or WS hello `Snapshot`) loads tracks, clips, duration, wordless utterances, comments, and history groups.
3. **Detail:** `?phase=detail` merges `words[]` and `history.groups` at the matching `server_seq` and `state_token` without clearing waveform caches. Guests fetch detail when `readsTranscriptWords` is true and `meta.hydration.transcript_words` is false. `phase=full` serves recovery, tests, and one-shot tools.

Projection types and builders live in [`projection_types.py`](../src/podcast_mcp/services/document_sync/projection_types.py) and [`projection_assembler.py`](../src/podcast_mcp/services/document_sync/projection_assembler.py). Guest utterances are allowlisted via `GUEST_UTTERANCE_FIELDS` (`src/podcast_mcp/services/collaboration/guest_transcript_rows.py`), omitting `suppressed_only` rows, suppressed words, host-struck words, and (for Viewers/Commenters) unheard cut words listed in `words.unheard`. While guest words refresh or recover (35 s deadline, 30 s detail timeout), the Script holds aligned words read-only and blocks cross-word selection until detail lands.

**Proxy playback.** Live host and unpinned share playback use signed-rate Web Audio scheduling (`useProxyTransport`, `/api/proxy/manifest` or `/api/review/{token}/daw/proxy/manifest`). Pinned Viewer/Commenter links (`frozenReview`) and `sourcePreview` auditions use `HTMLAudioElement`. The scheduler matches FFmpeg render gain curves (`tests/fixtures/gain_curve/`), `timing_map` pieces (`gui/web/src/audio/timedShells.ts`, `tests/fixtures/timing_map/cases.json`), and `drift_ppm` (`1 + drift_ppm / 1e6`) via 32-tap Kaiser-windowed sinc resampling. See [host-online-relay.md § Proxy media](host-online-relay.md#proxy-media-sharecut-studio-view) and [share-tokens.md § Guest proxy audio](share-tokens.md#guest-proxy-audio).

## Audio transport

Track headers meter sample peaks from the proxy AudioWorklet (~8 Hz, frozen under reduced motion), latching clipping at `-1 dBFS` until **Clear clip light**. Volume envelope points are edited in the Inspector when **Show volume envelope** is enabled (read-only for Viewers and Commenters).

- **Transport keys (timeline/transport/headers/Script focused):** **Space** plays/pauses, **Left/Right** nudges ±1 s (Shift ±5 s), **M** toggles saved mix mute (`SetTrackMute`) for host/Editors or listen-only mute for others, **Shift+S** toggles listen-only AFL solo (never saved or exported), and Track **Level** edits `fader_db` (−60 to +12 dB in 0.5 dB steps on top of staging `gain_db`).
- **Audio serving:** `GET /api/audio?path=&kind=premix|stem|raw&track_id=` serves files with Range and mtime+size `ETag` (`PlayService.resolve_transport_path`). When another render holds `render_lock`, `rerender=true` returns the existing file with `X-Sharecut-Render-Busy: 1` (or `503 project_busy` if missing). Audition WAVs in `artifacts/play_cache/` are retained at least one hour from last access (`atime`). Guest downloads use `GET /api/review/{token}/daw/audio` ([share-tokens.md § Guest mix downloads](share-tokens.md#guest-mix-downloads)).

### Decision: Mute is saved mix state; solo is listen-only

<!-- decision
id: D-mute-saved-solo-listen-only
status: accepted
date: 2026-09-24
decided-by: calebn
evidence:
- #386 owner: "Volume is saved." and "S stays listen-only for everyone, like Pro Tools' AFL/PFL solo"
- #386 owner: listen-only solo "avoids the known 'exported while soloed' trap"
- #414 browser QA: the fader saves to the file, Cmd+Z reverts M, solo shows the implied mute
- #936 phone Mix sheet: an independent verifier passed 16 of 16 live cases
- #1102: tracks your solo silences go grey (row, lane, clips, waveform), and a Solo on · Clear solo button sits above the track headers on desktop and tablet and in the status row on phone. Pressing it moves focus to the soloed track's S button (the first S button if several were soloed; the tracks region or phone body if none is on screen), so keyboard focus never drops to the page (before/after screenshots on the PR)
enforced-by:
- tests/test_track_mix.py::test_output_gain_adds_the_fader_to_the_staging_gain
- tests/test_track_mix.py::test_only_the_host_and_editors_may_change_the_mix
- gui/web/src/tracks/TrackMuteSoloButtons.test.tsx::marks solo as listen-only
- gui/web/src/tracks/TrackMuteSoloButtons.test.tsx::shows a track silenced by your solo as an implied mute
- gui/web/src/stage/edit/TrackColumn.test.tsx::reads a saved mute, a listen-only mute and a mute your solo implies from the same state as the lane
- gui/web/src/commands/solo.test.ts::clears every solo in one step and announces it
- tests/test_brand_color_roles.py::test_muted_track_keeps_text_contrast
- docs-sync: decision-track-mix
-->

Volume and M are saved mix state for host and `edit` guests, each undoable. S is listen-only so collaborators and exports are never silenced by a solo. Solid chips indicate saved mutes; dashed chips and greyed lanes indicate listen-only or solo-implied mutes.

### Decision: Original keeps other tracks playing through a timing gap

<!-- decision
id: D-original-gap-per-track
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #3062 owner choice for Original playback across a gap in one recording
- #5243 playback of a track with a timing correction alongside another track
enforced-by:
- gui/web/e2e/timed-original.spec.ts::Original peer output across a timing correction of ${delta} s
- gui/web/e2e/timed-original.spec.ts::Original seeks into a timing hole while playing and resumes through the join
- gui/web/src/utils/clipTiming.test.ts::timelinePointToSource is null in a hole and exact after it
-->

In **Original**, a gap in one recording silences only that track while other tracks continue on the timeline clock. The silent track resumes at its aligned source position when audio returns.

### Proposed decision: The preview plays a timing hole as silence

<!-- decision
id: D-preview-timing-hole-silent
status: proposed
date: 2026-12-01
decided-by: issue #3062 implementation
evidence:
- #3062 design ruling: the render fills a hole from a pooled room-tone bed or the track's own quiet sample, picked and tiled on the server (`room_tone_span`, `tile_span`); a recorded bed has no proxy chunks, so mirroring it needs a manifest format change, which the issue lists as a non-goal
- A mute region's room-tone fill already plays as silence in the preview (above), and the render itself plays digital silence for a track with no bed or pool
- A tone the browser made up would sound unlike the room while claiming to be it
enforced-by:
- gui/web/src/audio/proxyMath.test.ts::plays no hole and no skipped source
-->

Timing holes (typically milliseconds to ~2 s of aligner lag) play as silence in browser preview, differing from final export only by server room-tone fill.

### Decision: Reverse playback mirrors forward, on one real-time engine

<!-- decision
id: D-reverse-mirrors-forward
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #3234 owner: "We should only be limiting things for very good reasons."
- #3234 owner: "I'd love a real time engine, that really needs to the the goal"
enforced-by:
- gui/web/src/commands/transportShuttle.test.ts::J plays a paused or forward transport at -1x, then steps -2x, -4x and stays at -4x
manual-review: Reviewers of transport engine changes check that no pre-rendered reverse path is added
-->

J steps reverse through -1x, -2x, and -4x on the same real-time engine as L forward (except published frozen copies, which cannot play in reverse).

### Decision: Playback speed can be raised wherever audio plays

<!-- decision
id: D-playback-speed-everywhere
status: accepted
date: 2026-11-13
decided-by: calebn
evidence:
- #3816 owner: "allow increased playback speed wherever there is playback"
enforced-by:
- gui/web/src/stage/frame/usePlayerProps.speed.test.tsx::pressing it cycles the stored speed and announces it
- gui/web/src/stage/frame/usePlayerProps.speed.test.tsx::is absent on the phone bar and present on the phone dock and expanded card
-->

Players offer faster playback wherever audio plays, remaining visible with an explanation when disabled (such as while following someone).

### Decision: A playhead in view is followed during playback

<!-- decision
id: D-follow-playhead-paging
status: accepted
date: 2026-11-25
decided-by: calebn
evidence:
- #3771 owner, also asked on 2026-11-11: "Ok, let's go with your recommendations."
enforced-by:
- gui/web/src/timeline/useTimelineFollow.test.tsx::pages the view when a playing playhead reaches the right margin
-->

Follow is on by default, paging the desktop timeline during playback. Manual scroll or zoom pauses follow until **Back to playhead** is selected.

## Waveforms (pyramid tiles)

Clip waveforms render from `.wfpk` min/max/RMS peak pyramids ([waveform.md](waveform.md), constants in [`contracts/timeline-zoom.json`](../contracts/timeline-zoom.json)) without blocking playback, seeks, edits, or `add_track`.

- **Refs and workers:** Clips draw `stem:<id>` in FX mode when fresh, else `source:<source_id>` or `track:<origin track>`. Data tiles fetch visible-first (1 to 16 tiles/request); deep host zoom loads PCM blocks while guests stop at pyramid level 0. 512-px media-anchored render tiles draw via a WebGL2 `OffscreenCanvas` worker with CPU fallback (`data-waveform-backend`: `webgl2`, `cpu-worker`, `none`; worker restarts capped at 2 before retiring; bitmap cache 128 MB desktop / 48 MB phone). Clips with `ClipRow.timing` mount one layer per virtual timing piece (windowed past 20 pieces).
- **Scale and snap:** Scale modes are Auto (dialogue dB with −54 dB floor, else linear), Linear, and Log; **Waveforms post-fader** scales by `gain_db + fader_db` plus clip gain. Snap ticks load from `GET /api/waveform-snap`.

| Route | Response | Notes |
|-------|----------|-------|
| `GET /api/waveform/status?path=&kind=raw\|stem` | JSON `{format_version, media}` | `ready`, `generating`, or `unavailable` (`no-media`, `decode-failed`, `unsafe-id`); `no-store` |
| `GET /api/waveform/tiles/{key}?path=&ref=&level=&start=&count=` | `octet-stream` | 1 to 16 data tiles `[start, start+count)`; no project parse; immutable |
| `GET /api/waveform/pcm/{key}?path=&ref=&block=` | `octet-stream` | Host only: int16 `(min, max)` 65,536-frame block; `409` on key mismatch; `503` + `Retry-After` if decode busy |

Guests access raw-media status and tiles under `/api/review/{token}/daw/waveform/...` ([host-online-relay.md § Guest ShareCut Studio APIs](host-online-relay.md#guest-sharecut-studio-apis-token-scoped)).

### Pending Current / Suggested / A/B

Pending audition (`gui/web/src/audio/pendingPreview.ts`) plays server-rendered **Current**, **Suggested**, or **A/B** WAVs via `GET /api/pending-preview` (host) or `GET /api/review/{token}/daw/pending-preview` (`play`+`view` guest; MCP `guest_pending_preview`). See [daw-editing.md § Listen-first pending preview](daw-editing.md#listen-first-pending-preview). Changed cut scope returns `400 X-Sharecut-Error-Code: cut_scope_changed`. Pinned Viewer/Commenter links return `403 frozen_review_view`.

## Guest transcript text

Guest transcript rows omit host-struck words from both the sentence and timed-word list while preserving source `word_index` values. A file path inside a spoken sentence stays; fields identified as absolute filesystem paths are cleared.

## Frozen review view for guests (#3605)

Per [D-review-live-vs-pinned](share-tokens.md#decision-unpinned-review-links-are-live-pinned-links-are-frozen), pinned Viewer/Commenter links (`follow_latest=False`) and Deliver Listen links serve a published snapshot (`artifacts/review/<id>/timeline.json` and review MP3/WAV at `daw/audio?kind=premix`), keeping live comments and `history` head but hiding host live `playhead_sec` and `selection`. Unpinned links stay live unless paused (`POST /api/shares/{token}/pause`).

- **Unavailable versions:** Missing/unreadable snapshots or snapshots exceeding 64 MiB return `409 frozen_review_view_unavailable` and close the socket.
- **Refused (`403 frozen_review_view`):** All document commands, `daw/range-audio`, `daw/waveform-snap`, `daw/pending-preview` (+ image), `daw/audition-context` (+ image), `daw/proxy/manifest` and chunks, `daw/audio?kind=stem|processed` (`raw` is refused on all share links), and guest MCP write/live-preview tools. Covered by `gui/web/e2e/guest-frozen-commenter.spec.ts`.

## Guest Undo and Redo

An Editor link's Undo and Redo affect only that Editor's own steps (`history.can_undo` / `history.can_redo` computed per guest; `400 nothing_of_yours_to_undo` / `_redo`). The guest HTTP command route stamps human intent on Editor commands (`e2e/guest-editor-edits.spec.ts`), skipping programmatic peer-speech confirmations while retaining placement guards (`400 cut_scope_changed`). **Keep** restores edits with a typed inverse; cuts without an inverse require History Undo or host MCP/CLI `revert_applied_edit_tool` / `podcast edit restore-edit`.

## Shared document and session state

- **Document state (`gui/web/src/document/applyDocumentUpdate.ts`):** Applies sequenced deltas against `(server_seq, state_token)` while keeping bounded pending drafts separate; gaps recover via `GET /api/document/state`. See [session-sync.md](session-sync.md).
- **Session state (`SessionSyncService`, `artifacts/session/sync.db`):** Single append-only command log and LWW snapshot across agents, CLI, and DAW tabs ([session-sync.md](session-sync.md)).

| Endpoint | Purpose |
|----------|---------|
| `GET /api/session/meta` | `server_seq` / mtime (`exists: false` if absent) |
| `GET /api/session/state` | Materialized snapshot + `clients[]` (`404` if empty) |
| `POST /api/session/command` | Submit typed session command |
| `POST /api/session/state` | Viewer durable deltas / presence fallback when WS is down |
| `WS /api/host/ws` | Host session, document, and recording planes |

## Presence and Follow mode

- **Presence:** Live clients appear in the header avatar stack and as timeline playhead flags, selection boxes, and remote pointers (toggled via `localStorage` `daw_show_presence_pointers`). Unpinned review shares show a `"Being edited"` indicator while the host holds an active edit span. Playhead flags have 44 px touch targets ([touch-editor-decisions.md](touch-editor-decisions.md#decision-the-presence-flag-is-a-button-as-big-as-a-finger)).
- **Follow mode:** Polls leader timeline position every 250 ms (`1 s` steady-state leader publish) and copies viewport/tab/selection/audition mode on desktop and tablet (phone locks to its fixed playhead; guests stay on Mix). Local scroll, zoom, seek, play/stop, stage switch, Escape, or Hear/Play unfollows; mute, solo, selection, and audition mode do not. See [session-sync.md § Follow scope](session-sync.md#follow-scope).

## Comments in the Review queue

Comments (`review.comments[]`, session clock) render as timeline pins/ranges and Review queue items via `POST/PATCH/DELETE /api/comments` ([timeline-comments.md](timeline-comments.md)). Comments tied to an `edit_decision_id` open the pending edit inspector.

### Decision: Guest review is the guest mode of the normal editor

<!-- decision
id: D-guest-review-is-guest-mode
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #2452 owner, on deleting the separate GuestReview prototype: "Ok, we can delete it then."
manual-review: Reviewers of guest surface changes check that no second review screen is added
-->

There is no separate guest review screen. Guests review in the normal editor in guest mode, and gaps are filled there.

## Review stage: Live episode approval (#5998, #6019)

Live and pinned non-Listen review links expose `LiveApprovalBar` above the Queue (`GET/POST/DELETE /api/review/{token}/approval`, `GET/DELETE /api/review-approvals`; Listen links return `403 live_approval_unavailable`). Approvals track an `audio_basis` digest across edits (flagging `changed_bands` while ignoring downstream ripple shifts) and never block host edits or delivery.

## Review stage: Find more and Cut all

### Decision: Review yields Tab to browser focus, keeps lone Enter on reversible cards, and counts transcript Checks in the Review badge

<!-- decision
id: D-review-keyboard-and-badge-rules
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #4999 (2026-12-03): yield Tab to native browser focus traversal on the stage root and interactive controls (hint "↓ for later", never "Tab for later"), keep lone Enter as the immediate reversible decide shortcut backed by Undo, and count open transcript Checks and unsure words (deduplicated against pending cuts) in the host Review stage badge
enforced-by:
- gui/web/src/review/reviewKeys.test.ts::passes through on the root, so focus can leave
- gui/web/src/review/reviewKeys.test.ts::passes through on a button and on the Undo toast button
- gui/web/src/review/ReviewStage.test.tsx::decides with Enter and advances in the same frame
- gui/web/src/stage/frame/useStageBadges.test.tsx::counts host open check and unsure words without double-counting words covered by a pending cut
- gui/web/e2e/review-unsure.spec.ts::Review stage tab badge counts open Check and unsure words on Edit and clears when resolved
-->

- **Find more** (host only) runs `POST /api/pipeline/run` with `only_step: analyze_fillers_pauses` and saved `tighten.intensity` (forcing `tighten.enabled` for that run).
- **Sort and Cut all:** Queue sorts **By kind** (enabling group **Cut all N**, one Undo per group, excluding unsure words, blocked cuts, Keep, and Lower) or **By time**.

## Storage sheet (originals in your own bucket)

Host-only (**Settings** › **Storage**, `storage.open`) controls local vs hybrid (`local` | `hybrid`) original storage, bucket connections, copy/check (`storage_sync`), fetch (`storage_restore`), and **Free up space** (`storage_release`, sparing overlay files and camera originals until proxies exist). Automatic copies (`automatic: true`) skip running while the record room is active and yield to manual storage jobs, video export, camera sync, import, and render locks. Bucket credentials are accepted only from loopback browsers (`403 storage_keys_local_only`), never logged or returned.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/project/storage?path=` | Storage mode, byte counts, free space, buckets (no keys), running job |
| `POST /api/project/storage/mode` | Switch `local` \| `hybrid` (`409 storage_job_running` if busy) |
| `POST /api/project/storage/copy` | Start `storage_sync` copy/verify (`409 storage_recording_open`, `storage_copy_elsewhere`, `job_running`) |
| `POST /api/project/storage/fetch` | Start `storage_restore` (`409 job_running`) |
| `POST /api/project/storage/free` | Start `storage_release` (`409 job_running`, `storage_sync_local`) |
| `POST /api/storage/buckets` | Connect bucket or replace key (loopback only, `no-store`) |
| `DELETE /api/storage/buckets/{name}?path=` | Remove bucket (loopback only; refused if busy or originals reside only there) |
| `POST /api/storage/buckets/{name}/check` | Test bucket reachability |

## Deliver stage

Deliver renders a wide rail + bench layout or list-to-page on compact viewports, remembering the active output per project (`localStorage` `sharecut.deliverOutput:<projectPath>`, host only) and reading grounded copy proposals (`artifacts/deliver/grounded_copy.json`) via `GET /api/feed/grounded-copy`, `POST .../decide`, and `POST .../check`.

### Decision: Deliver is an outbox, and Invite has its own sheet

<!-- decision
id: D-deliver-outbox
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #3787, PR 5645 owner: asked to surface only related information at a time, then "let's do it"
- #2279 owner: "Yes" to giving Invite its own sheet
- decided 2026-11-05: invite sheet
manual-review: Reviewers of Deliver layout changes check this, because no single test proves the whole rule; Reviewers of Invite and Deliver changes check this, because no single test proves the whole rule
-->

Deliver shows a list of outputs, one open output, and a fixed Export, keeping only related information on screen. Invite opens from the header and Record; Deliver manages only the Listen link.

## Prepare stage (orchestration)

Prepare (`gui/web/src/stages/prepare/`) displays Sources, Getting ready, and Ready status from the project and pipeline job.

- **Auto-run vs new audio:** An initial import with newly added audio auto-starts `POST /api/pipeline/run` once required models are ready. Adding an untranscribed track to an already-transcribed episode stages a plan (**Process new audio**) without auto-running; **Skip** / **Include** omits only that row's steps via `skip_steps` while merge, reconcile, stem, and timeline steps still run.
- **Progress and working set:** Row bars advance only from `step_progress` when total > 1 (`docs/pipeline.md`). Advanced edits update the host in-memory working set until Studio restarts (only `room_tone.extract_bed` persists in the project; `sharecut.soundScanForNewProjects` persists in `localStorage` for Home-created projects). Working-set PUTs have no optimistic revision check.
- **Cleanup, vocabulary, and sound actions:** Cleanup writes `tighten.intensity` and `master.integrated_lufs`. Terms and guest names save against revisioned vocabulary (`PUT /api/transcript/vocabulary`, `409` on stale revision); learned glossary entries manage through `/api/transcript/glossary*`.
- **Re-transcribe and Split speakers:** `force_transcribe` and `retime_words` prompt to keep or overwrite `edited_tracks` (`overwrite_edited`). Inline **Split speakers** runs `POST /api/speaker/split` (2 to 8 speakers, optional samples, `dry_run` preview, one undoable apply step).
- **Pipeline modes and retries:** Batch (`unattended: true`) waives align/refine gates where policy permits; Leave-gates requires clearing via `podcast align done` / `podcast transcript refine-done` before resuming. Jobs blocked on missing models retry privately via `POST /api/pipeline/retry` once downloaded.

### Export, Bounce, and Speaker routes

- **Export (`POST /api/export/deliverables`):** Exports the canonical episode (`kind=export`, staging outputs before replacing `export/`), a named loudness target (`target`), or a numbered Part (`range`; `400 export_range_target_conflict`, `export_range_invalid`, `export_part_name_invalid`; `409 export_part_name_exists`). Waits up to 120 s if auto-mix refresh is running.
- **Bounce (`POST /api/export/bounce`):** Exports selected range or tracks into `export/bounces/` (`kind=bounce`, `400 bounce_range_invalid`, `bounce_format_unknown`).
- **Speaker routes:** `POST /api/speaker/split` runs `kind=split_speakers` (`409 model_needed`, `speaker_backend_unavailable`, or busy; verifies primary media path and duration before and inside the mutation lock). `POST /api/speaker/move-lane-span` moves a split lane span in one undoable step (`400 speaker_move_lane_span_timeline`, `speaker_move_lane_span_take`, `speaker_move_lane_span_other_audio`, `speaker_move_lane_span_overlap`). See [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

#### Decision: Export defaults to the whole episode, and a Part never overwrites silently

<!-- decision
id: D-export-nothing-selected
status: accepted
date: 2026-12-01
decided-by: calebn
evidence:
- #3638 owner: "exporting the whole episode when nothing is selected is standard"
- decided 2026-11-10: export nothing selected
- #2455 owner: "give it a unique name but let the user choose to change it"
enforced-by:
- gui/web/src/stage/hosts/exportFlow.test.tsx::keeps the existing files when the replacement question is declined
- gui/web/src/stage/hosts/exportFlow.test.tsx::sends the same Part only once after affirmative replacement
manual-review: Reviewers of export scope changes check the empty, track and range selection cases
-->

Edit's Export with nothing selected exports the whole episode; with tracks or a range selected it exports just those. A Part export defaults to a unique '<Episode> - Part N' name the user can change, asks before replacing existing files, and is listed apart from the whole-episode export.

### Export files

#### Decision: Deliver Save a copy uses the native Save File dialog and keeps episode export canonical

<!-- decision
id: D-deliver-save-a-copy-keeps-export-canonical
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2455 (2026-12-03 and 2026-12-06): keep the episode's canonical `export/` folder fixed; desktop Save a copy opens the native OS Save File dialog (pre-filled filename, overwrite confirmation, atomic write, refusing writes back into `export/`) rather than a folder picker, while browser keeps Download
enforced-by:
- tests/test_export_files.py::test_desktop_save_copy_renames_overwrites_atomically_and_guards_export_dir
- tests/test_export_files.py::test_desktop_save_copy_cancel_does_not_write
- tests/test_host_file_dialog.py::test_pick_save_path_macos_uses_argv_and_handles_cancel_and_error
- gui/web/src/stage/hosts/useDeliverFiles.test.tsx::announces save-copy outcomes via toastCatalog in desktop mode
-->

`GET /api/export/files?path=` returns allowlisted writer outputs under `export/` (excluding dotfiles, `.partial.`, sidecar `.json`, and symlinks; `id` is folder-relative, never a host path), currency against `artifacts/export_render.json` and `edit_head_id`, 30-minute signed download `ticket`s, and an `archive` descriptor. `GET /api/export/files/{id}` supports Range, ETag, and `?ticket=` (`403 export_ticket_invalid`, `410 export_ticket_expired`, `410 export_file_changed`); `GET`/`HEAD /api/export/archive` streams an uncompressed stored ZIP (`409 export_running`, `404 export_file_gone`, `410 export_file_changed`).

### Decision: The mix rebuilds itself

<!-- decision
id: D-mix-rebuilds-itself
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1468 owner, opening a real episode in Studio: "That step should be done automatically each time there is a change that causes it, it should never be waiting for me to click it."
enforced-by:
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::rebuilds a mix that an edit left behind, with no click, right away
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::waits for a running manual rebuild without cancelling it, then rebuilds for the newer change
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::retries a rebuild that left the mix behind after 1, 2 and 4 s, then fails once
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::does not relaunch a render the user cancelled until a new edit
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::waits with a growing backoff on a busy server, then says it could not update
-->

`gui/web/src/hooks/useAutoRefreshMix.ts` triggers `render.refreshMix` automatically on host mix staleness (gated behind `useDocumentBusy`, `hasPendingMixEdit`, and `localStorage` `sharecut.autoMix !== "off"`). While `render_preview` runs, `render_status.premix.rebuilding` updates live Editor links; transcript reconciliation runs in the background after premix (`render_status.reconciliation`). Studio export does not write or read `export_qc.json`.

### Decision: Single discrete edits trigger preview rebuild immediately, with a 1.5 s trailing debounce on bursts

<!-- decision
id: D-preview-leading-edge-immediate-rebuild
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- #2362 (2026-12-06): trigger preview auto-refresh immediately (leading edge) on a single discrete edit instead of waiting 1.5 s, while coalescing rapid bursts into a 1.5 s trailing debounce with cooperative `render_cancel_scope` cancellation
enforced-by:
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::rebuilds a mix that an edit left behind, with no click, right away
- gui/web/src/hooks/useAutoRefreshMix.test.tsx::cancels an in-flight auto rebuild once and coalesces a rapid burst into one trailing rebuild
-->

Single discrete edits start preview rebuild on the leading edge; follow-up edits within 1.5 s cooperatively cancel in-flight auto rebuilds (never manual rebuilds) via `POST /api/pipeline/cancel` and coalesce into one trailing rebuild.

## Clip and pending-edit Inspector

### Decision: Clip Inspector toggles per-clip auto reduction in place and applies relative multi-clip Gain

<!-- decision
id: D-clip-inspector-auto-reduction-and-relative-gain
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5910 (2026-12-16): Clip Inspector Auto reduction controls a per-clip `auto_reduction` boolean in place alongside Show regions rather than silently toggling track-wide reduction, and multi-clip Gain applies relative dB deltas ("Mixed" until changed) to preserve relative clip balance
enforced-by:
- tests/test_clip_auto_reduction.py::test_service_and_stale_baseline_and_undo
- tests/test_clip_auto_reduction.py::test_timeline_render_and_stem_staleness_honor_clip_auto_reduction
- gui/web/src/stage/edit/clipSections.test.tsx::toggles Auto reduction and reveals regions inside the Clip inspector
- gui/web/e2e/clip-gain.spec.ts::several clips adjust Gain by a relative delta, show Mixed, and reset together
- gui/web/e2e/clip-gain.spec.ts::Clip inspector Auto reduction switch toggles bypass and Show regions keeps the clip inspector open
-->

- **Clip Inspector:** `SetClipFade` and `SetClipsFade` carry saved fade lengths and curves as `expected`; `SetClipGain` and `SetClipsGain` (−60 to +12 dB, `clip_gain_changed` on conflict) apply single absolute or multi-clip relative gain. Hand-set fades clamp to clip and neighbor bounds (`join_modes.clamp_clip_fades`), whereas batch writers cap dialogue fades at `timeline.join_fade_max_ms` / `render.join_fade_max_ms`.
- **Pending edits & document commands:** All timeline, fade/join, FX bypass, transcript, envelope, marker, split/delete, and ingest mutations route through `POST /api/document/command` (or guest share command route; [daw-editing.md](daw-editing.md)).

## Marker lane and timeline layers

The timeline stacks five layers bottom to top:

1. **Clips:** Waveform tiles, quiet wash, snap ticks, fade handles, seam diamonds, and labels.
2. **Volume envelope:** Polyline (when toggled on).
3. **Pending and applied edits:** Projected through current clips (every server `operation` handled, checked by `tests/test_gui_readiness.py`).
4. **Markers:** Always-on chapter diamonds, social clip regions, and recording clipping flags.
5. **Prosody (host only, off by default):** Cached `analyze_prosody` bands, energy contour, phrase ticks, and prominent-word dots from `GET /api/project/prosody` (never computes on read).

Zoom spans `0.05` to `12,000 px/s` (`max_zoom_px_per_sec`), capped at 15M px content width ([waveform.md § Deep zoom](waveform.md#deep-zoom)), with scroll policy in `gui/web/src/timeline/useFixedPlayheadScroll.ts` and vertical geometry in `gui/web/src/timeline/timelineMetrics.ts` (`sharecut.laneHeight`, `Alt+=/Alt+-` `LANE_HEIGHT_STEPS`).

### Decision: Share Dialog tucks AI assistant links under More in plain language and uses the native phone share sheet

<!-- decision
id: D-share-dialog-ai-links-under-more
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5620 (2026-12-16): tuck AI assistant link controls inside each row's `More` menu with plain-language "Allow AI assistants" and "Copy assistant link" labels (keeping "MCP" in secondary/tooltip copy), show compact single-line metadata on created link rows, and use `navigator.share` with clipboard Copy fallback on phones (UI placement and copy only, not permissions)
enforced-by:
- gui/web/src/stage/frame/InviteSheet.test.tsx::renames MCP URL copy to Copy assistant link with MCP in secondary/tooltip text inside More (H6b)
- gui/web/src/stage/frame/InviteSheet.test.tsx::keeps made link rows compact with single-line meta and trims redundant helper paragraphs (H8, H9)
- gui/web/src/system/linkElements.test.tsx::opens a More menu of what the row can do, closes it on a pick and runs the pick
- gui/web/src/stage/hosts/shareFlow.test.tsx::shares an existing link via navigator.share without touching the clipboard
- gui/web/src/stage/hosts/shareFlow.test.tsx::falls back to clipboard copy on NotAllowedError, then blocked selection if copy is refused
-->

The host Invite sheet creates Review, Record, and Listen links (`409 no_mix` / `stale_mix` prompt Mix refresh and retry).

## HTTP API (localhost)

| Endpoint | Role / Notes |
|----------|--------------|
| `GET /api/health`, `GET /api/diagnostics` | Health smoke check; public distribution metadata |
| `GET /api/document/state?path=`, `GET /api/project?path=`, `POST /api/project/close` | Sequenced shell/detail/full state (pins `served_project` on loopback); compat project view; unpin |
| `POST /api/project/create`, `open`, `pick`, `pick-folder`, `move`, `reveal` | Host workspace creation, open, OS file/folder pickers, folder move, reveal |
| `GET/DELETE /api/projects/recent`, `POST /api/projects/recent/reveal`, `duplicate` | Host loopback recent episode list, reveal, duplicate |
| `GET /api/project/meta`, `file`, `damaged-file`, `other-versions`; `POST /api/project/restore-file` | Poll metadata; sanitized project ZIP; damaged-file history check and restore |
| `GET /api/handoff/ping`, `page-token`; `POST /api/handoff/run`, `cancel` | CLI/MCP handoff and network launch token |
| `GET /api/audio`, `waveform-snap`, `project/prosody`, `project/topology`, `history/diff` | Media Range stream; snap ticks; cached prosody; track topology; snapshot diff |
| `POST /api/document/command`, `POST /api/review/{token}/daw/document/command` | Host and capability-gated guest document commands |
| `POST /api/boundary/context`, `audition`; `GET /api/boundary/audition/{id}/{side}` | Legal trim/roll bounds (`400 roll_needs_abutting_clips`) and isolated audition WAVs |
| `GET /api/pending-preview`, `POST /api/pending-preview/warm` | Host Current/Suggested/A/B WAV (`500 pending_preview_render_failed`); idle pre-measure |
| `GET /api/pipeline/steps`, `config`, `status`, `events`; `PUT .../config`; `POST .../analyze`, `run`, `retry`, `cancel`, `render-preview` | Pipeline configuration, job SSE/status, analysis, execution, retry, cancel, and preview rebuild |
| `GET/PUT /api/transcript/vocabulary`, `language-status`, `POST/GET/DELETE .../glossary*`, `refine/*`, `POST .../replacement-preview`, `word-timing-context`, `export` | Host vocabulary, glossary, refine status/done/waive, replacement/timing preview, transcript export |
| `GET /api/speaker/doctor`, `POST /api/speaker/split`, `move-lane-span` | Backend probe; speaker attribution split; one-step lane span move |
| `POST /api/export/deliverables`, `bounce`, `daw`; `GET /api/export/deliverables/status`, `daw/formats`, `files`, `files/{id}`, `archive`; `POST .../files/reveal`, `save-copy` | Canonical/Part/named export, bounce, DAW export, status, inventory, Range/ticket downloads, desktop reveal/save-copy |
| `GET /api/deliver/status`, `GET/POST /api/feed/grounded-copy*` | Deliver readiness rows and grounded copy proposals |
| `POST /api/comments`, `PATCH/DELETE /api/comments/{id}`, `POST .../actions/{aid}/done` | Comments and action items |
| `GET/POST /api/shares*`, `POST /api/shares/network-viewer`, `deliver`, `GET /api/shares/{token}/qr` | Review, Listen, Record, and network-viewer share lifecycle |
| `GET /api/record/state`, `POST /api/record/command`, `call-health`, `GET/POST /api/record/upload`, `PUT /api/record/video/part`, `.../host-video*` | Live recording state, transport, health, and media/video uploads |
| `POST /api/diagnostics/bundle`, `submit`; `GET .../bundle/{name}`, `report-status` | Sanitized diagnostics bundle creation and relay reporting |
| `GET /api/host-mcp/activity` | Host `/mcp` mount status and last 2xx monotonic age |
| `GET/POST /api/review/{token}/daw/*` | Guest DAW bootstrap, WS, proxy chunks, pending preview (`400 pending_preview_unavailable`), and Docs Editor (`PODCAST_GUEST_RENDER=1`) jobs/transcript/export |

### Guest / Editor-link MCP tools

An Editor link with `mcp` exposes twins at `/mcp/{token}/mcp` and `/r/{token}/mcp` ([host-online-relay.md](host-online-relay.md#cap--tool-matrix), [share-tokens.md](share-tokens.md)):

- **Jobs and speaker lanes:** `guest_render_preview` / `guest_render_preview_job`, `guest_pipeline_run` / `guest_pipeline_status` / `guest_pipeline_job` / `guest_pipeline_job_cancel`, `guest_export_start` / `guest_export_status` / `guest_export_job` / `guest_export_job_cancel`, `guest_speaker_split` / `guest_speaker_status` / `guest_speaker_job` / `guest_speaker_job_cancel`, `guest_speaker_move_lane_span` (job starts require `PODCAST_GUEST_RENDER=1`).
- **Reads and transcript/vocab:** `guest_edit_impact`, `guest_social_clips`, `guest_deliver_status`, `guest_transcript_vocabulary_get` / `put`, `guest_transcript_refine_status` / `done` / `waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export`.

### Words on the wire

Transcripts travel as wordless `utterances` plus `words` (`src/podcast_mcp/services/collaboration/transcript_words.py`, seated on arrival by `gui/web/src/document/seatWords.ts`):

- `words.detail` is `full` (`[text, start, end, confidence, flags]`, bitmask: unsure 1, suppressed 2, ignored 4, suspected hallucination 8, audibility locked 16) or `reading` (`[text, start, end]`).
- `words.recordings[]` deduplicates each recording (`track_id`, `source_id`, `rev`, `clock`, `facts`); `words.runs[i]` maps row `i` via `[recording, first_word_index, count]`. `clock` maps source seconds to timeline (`clips` on live projects, `fixed` on published/paused copies).
- Deltas splice `facts` against `base_rev` (client retains 16 revisions; unseatable deltas trigger document reload; guest deltas never add new words except transcript-preserving Undo/Redo/Restore).
- **Clocks and identity:** Dual clocks (`source_*` vs `timeline_*` / `timeline_spans` / `mappable`) separate source timing from timeline position; `main_line` anchors repeated words. Word identity is `(track_id, source_id, word_index)`. `derive_combined_transcript` computes the combined projection on read; `merge_transcripts` attaches edge-suppressed words (`edge_suppressed_word_indices`, `locked_word_indices`) and synthetic `suppressed_only` rows without changing saved exports.
- **Boundary words:** Cutaway previews combine active words with `Transcript.archived_words` (negative `word_index`). `POST /api/boundary/context` and `POST /api/boundary/audition` compute legal bounds and isolated track previews; `TrimClipEdge` and `RollClipJoin` validate `expected_token` before mutating.

### Load failures and review link loading

Shell load failures render `LoadFailureCover` or `GuestPageCover` by status and error code only (using `withAbortTimeout` in `gui/web/src/utils/abortTimeout.ts` instead of `AbortSignal.any` for WebKit compatibility, tested by `gui/web/e2e-compat/initial-load-recovery.spec.ts`). Live `share_not_found` or socket `4403` triggers one confirming bootstrap before clearing `sharecut-link-audio:<token>` (`gui/web/src/audio/chunkCache.ts`), the saved copy, and ending the session. `/r/{token}` serves `index.html` with `ReviewLoadingScreen` metadata only for valid named open links (`tests/test_share_boot_header.py`, `ReviewLoadingScreen.parity.test.tsx`).

## Frontend internals

Module ownership summary (moved from [architecture.md](architecture.md)):

- **Audio and meters:** `gui/web/src/audio/` measures channels independently via the proxy AudioWorklet. `ProxyEngine` schedules a 2-minute horizon ahead of the audio clock, crossfades live layout changes, and falls back to `useAudioTransport` only for frozen reviews and previews.
- **Code loading:** `gui/web/src/stage/hosts/stageCode.ts` dynamically imports stages without `React.lazy`. `gui/web/scripts/build-app.ts` and `gui/web/scripts/stageGroups.ts` keep guest screens within `MOST_FILES = 12` chunks; load-time side effects belong in `gui/web/scripts/loadEffects.ts`. `gui/web/src/test/importDirection.test.ts` prevents static imports from Studio into stages or `record/HostRecorder.tsx` (`hostDawApp.tsx` injects it into `dawApp.tsx`).
- **State and render isolation:** `gui/web/src/state/dawStore.ts` composes project, transport, presence, and UI slices wrapped by `batchDawWrites` (only store middleware). DOM refs and transient pan state live in `gui/web/src/state/timelineViewportRegistry.ts`. `gui/web/src/sync/inboundQueue.ts` orders socket updates for `useGuestSync` and `useHostSync`. Hot-field selectors are restricted to `HOT_FIELD_ALLOWLIST` (`gui/web/src/state/storeGovernance.test.ts`), and `gui/web/src/document/reuseUnchanged.ts` preserves object identity on unchanged items.
- **Scroll, feedback, and pointer dispatch:** `gui/web/src/timeline/useFixedPlayheadScroll.ts` isolates scroll hot state in leaf children. `gui/web/src/feedback/FeedbackToast.tsx` and `gui/web/src/ui/Toast.tsx` portal through `DawApp`, coordinating entry focus via `gui/web/src/ui/focusHold.ts` ([gui-mobile.md](gui-mobile.md#feedback-toast)). `gui/web/src/commands/pointer.ts` and `gui/web/src/commands/seek.ts` unify pointer and WebMCP dispatch ([`gui/web/README.md`](../gui/web/README.md#api-adapters)).
