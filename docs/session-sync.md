# Session sync engine

All writers — agent (MCP), CLI, local DAW, and remote web users — are clients of one server-authoritative sync engine.

ShareCut Studio also has a frontend command bus (`gui/web/src/commands/execute`) for local UX ids (`transport.togglePlay`, `edit.bladeCut`, ...). That catalog is separate from the session `SyncCommand` API: keys and buttons call `execute`, which updates Zustand or submits document/session wire commands.

Session and document WebSockets are the result plane (project state and transport), not the progress plane. Pipeline and bootstrap progress uses job SSE; guest-initiated work uses token-keyed `plane: "progress"` events on the guest socket ([progress.md](progress.md), [gui-integration.md](gui-integration.md)).

## Model

Per-property last-writer-wins with server total order ([Figma multiplayer](https://madebyevan.com/figma/how-figmas-multiplayer-technology-works/)), not OT/CRDT text ([OT vs CRDT](https://www.taskade.com/blog/ot-vs-crdt)).

```
Client ──submit(command)──► SessionSyncService
                              │ append → sqlite log (server_seq)
                              │ materialize → per-field LWW snapshot
                              ▼
                         WebSocket fanout (Applied)
                              │
                    ┌─────────┴─────────┐
                    ▼                   ▼
                 DAW tabs            other peers
```

| Concept | Meaning |
|---------|---------|
| `client_id` | Stable id per tab or agent/CLI control stream |
| `client_seq` | Explicit positive per-client seq, or server-assigned negative seq; idempotency key with `client_id` |
| `server_seq` | Global order assigned on append |
| `role` | `agent` \| `viewer` \| `cli` \| `guest`; selects agent rules, client authority, access kind, and document actor |
| Typed commands | `SetPlayhead`, `SetRegion`, `PlayOsAudio`, `AuditionInViewer`, ... |

- **`PlayOsAudio`** (speaker playback via `podcast play` / MCP): seek + highlight only (`is_playing=false`, so the browser does not double-play).
- **`AuditionInViewer`** (`dry_run=true`): region + browser transport (`agent_audition` `{seq, track_id, audition_mode}`).
- Neither command writes listener-only fields (`solo_tracks`, `viewer_mute`, `audition_mode`). A host tab overlays `agent_audition` until playback stops or the person starts playing (`gui/web/src/state/agentAudition.ts`), never from the initial snapshot on page load; a track with a saved mute stays silent (`note` in the tool reply).

**Command keys.** WebSocket and HTTP callers pass a positive `client_seq` and reuse it on retry. Agent and CLI convenience commands omit `client_seq` so the log allocates negative sequences. A reused positive `(client_id, client_seq)` is a replay only when `command_id` matches (or the derived id when `command_id` is omitted); otherwise the server rejects the command (`Error` frame `code=client_seq_conflict` on WS, socket stays open). Document commands follow [Command identity and retries](#command-identity-and-retries).

## Modules

| Area | Entry points |
|------|--------------|
| Session transport & presence | [`services/session_sync/service.py`](../src/podcast_mcp/services/session_sync/service.py) (`SessionSyncService`), [`schema.py`](../src/podcast_mcp/services/session_sync/schema.py), [`snapshot.py`](../src/podcast_mcp/services/session_sync/snapshot.py), [`hub.py`](../src/podcast_mcp/services/session_sync/hub.py) |
| Agent/CLI session facade | [`services/collaboration/session_control.py`](../src/podcast_mcp/services/collaboration/session_control.py) (`SessionControlService`) |
| Document commands & projections | [`services/document_sync/service.py`](../src/podcast_mcp/services/document_sync/service.py) (`DocumentSyncService`), [`registry.py`](../src/podcast_mcp/services/document_sync/registry.py) |
| Cross-process watcher | [`services/document/cross_process_sync.py`](../src/podcast_mcp/services/document/cross_process_sync.py) |

## On disk

| Path | Role |
|------|------|
| `artifacts/session/sync.db` | Authority: session command log + snapshot + presence (`clients`) + recording tables |
| `artifacts/session/document.db` | Authority: document command log + snapshot metadata |

## HTTP / WS API

| Endpoint | Purpose |
|----------|---------|
| `GET /api/session/state` | Materialized snapshot (`clients[]`, `available`) |
| `GET /api/session/meta` | Parse-free `server_seq` / `mtime_ns` (`snapshot.updated_at_ns`) / `size` (serialized snapshot byte length, immune to presence heartbeats and WAL checkpoints). Never creates `sync.db`; read errors return `exists: false` and log one warning per corrupt path |
| `POST /api/session/command` | Submit typed session command (`agent`, `viewer`, `cli`) |
| `POST /api/session/state` | Viewer blob to typed commands (bootstrap / non-command-log clients; HTTP fallback for `ViewerState`) |
| `WS /api/host/ws?path=&client_id=&document_client_id=` | Single host socket multiplexing `session`, `document`, and `record` planes. Session ingress accepts `Command`, `Ack`, `Presence`, `ViewerState`, `RosterRequest` (plus `Record` and `InviteKeysResponse`); document commands go over HTTP |

When a workspace drains for a move, live host and guest sockets close with `1001` (`workspace relocating`) without removing presence rows; new connects fail with `1013` (`This project is busy; try again.` for guests).

**`ViewerState` and sparse `Applied` / `Echo`.** `ViewerState` (`{"type":"ViewerState","snapshot":{...}}`) is the host-only WS twin of `POST /api/session/state` without a presence heartbeat. The server overwrites any blob `client_id` or `label` with the socket's own, replies to the sender with a full-snapshot `Echo` (no `prev_seq`), and fans out durable `Applied` deltas to peers. Malformed blobs emit `{"type":"Error","code":"invalid_viewer_state",...}` (or `viewer_state_failed` on store error) and leave the socket open. Durable `Applied` / command `Echo` events carry only fields written at that `server_seq` (`TRANSPORT_FIELDS`, excluding `clients` and `fields`), so clients merge only present keys when `prev_seq` matches their cursor and otherwise resync full state. An idempotent retry returns a full snapshot at the current head without `prev_seq`, `clients`, or `fields`.

**Playhead while playing.** Viewer heartbeats publish WS `Presence` while the socket is open; the 200 ms HTTP fallback runs only when the socket is down and playback is rolling. Never journal continuous `SetPlayhead` commands during playback (re-seeking audio stutters); durable `SetPlayhead` is for paused scrub only. While the socket is open, each debounced durable change sends one `ViewerState` frame and republishes over HTTP if no own `Echo` arrives within 1.5 s (`VIEWER_STATE_ECHO_TIMEOUT_MS`) or on `ViewerState` error. The 30 s and on-focus sanity poll skips `GET /api/session/state` unless `meta.server_seq` advances past the cursor.

**Transport authority (Figma-like):**

| Source | May drive local play/pause / seek? |
|--------|-------------------------------------|
| Role `agent` (`SetRegion`, `AuditionInViewer`, `SetPlaying`, ...) | Yes |
| Same tab's own Applied echoes | No (advance ack cursor only) |
| Other `viewer` `SetPlaying` / playhead | No — each tab owns its clock |
| Other `viewer` mode / mute / solo | Yes on host pages; guests keep Full mix |
| Other `viewer` selection | No — every tab, host or guest, keeps its own selection. It mirrors someone else's only through Follow |
| Role `agent` selection | Yes, in every tab, once: when the agent sets it (`agent_selection_seq` advances). A later agent command does not re-assert it |

Adopted selections (`selectionFromWire`) are validated against the loaded project: missing targets clear silently, and selections arriving before load wait in `pendingWireSelection` until cleared by any local selection.

### Decision: Every tab keeps its own selection

<!-- decision
id: D-tabs-keep-own-selection
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- Operator decision 2026-10-13: a host's own browser tabs must not share one selection; each tab keeps its own, the way guests do, Follow stays the explicit way to mirror someone, and agent-set selections still apply
- #1371, #1343, #1351, #1291: selecting in one host tab selected in the other through the session presence echo
- #1346: a review-link guest already keeps its own selection
- #1406: the stored agent selection was re-applied to every tab by any later agent command (a SetPlaying after the person picked something else), so an agent selection applies once
enforced-by:
- gui/web/src/state/dawStore.test.ts::a host tab keeps its own selection when another host tab selects
- gui/web/src/state/dawStore.test.ts::a host tab with nothing selected stays empty when another host tab selects
- gui/web/src/state/dawStore.test.ts::never restores a viewer tab's selection that arrived before the project loaded
- gui/web/src/state/dawStore.test.ts::a share guest keeps its own selection when another viewer selects
- gui/web/src/state/dawStore.test.ts::an agent SetPlaying after the agent selected A leaves the person's B selected
- gui/web/src/state/dawStore.test.ts::a new agent SetSelection still applies
- gui/web/src/state/dawStore.test.ts::restores the agent selection on reload only while it is still the latest
- tests/test_session_applied_delta.py::test_agent_selection_seq_names_the_agent_write_and_resets_on_a_viewer_write
- gui/web/src/hooks/useFollowUi.test.ts::mirrors the leader inspector selection without unfollowing
- gui/web/e2e/host-tab-selection.spec.ts::a host tab keeps its own selection when another host tab selects, and an agent selection reaches both
- docs-sync: decision-session-selection
-->

The server sets `agent_selection_seq` to `server_seq` when an agent writes `selection` (`SetSelection`, region, or audition) and resets it to `0` when any non-agent writes `selection`, so unrelated agent commands never re-assert a stale selection and reloads restore only an agent-set selection that is still current.

Local **Play** clears leftover `playUntilSec`. **Pause and return** (**K** / Stop) returns to the playhead where local playback started (a stopped/paused seek updates that start; a rolling seek or agent pause does not). **J** / **L** shuttle playback (-1x/-2x/-4x in reverse on live episodes/links, spoken notice on published copies; chosen speed, 2x, 4x forward). Presence `transport.rate` stays in `[-4, -0.5] ∪ [0.5, 4]`. Agent/CLI `stop_session_tool` (`podcast session stop`) pauses in place and clears the region.

### Host connection ownership

`client_id` identifies session presence and transport commands; `document_client_id` tracks document HTTP/outbox identity. Both pass host admission (including relay denial and strict-token checks). Outbound frames tag `plane: session|document|record` and `client_id`. Session and document planes send their hello snapshot before queued events with independent cursors. A failed pump closes `1011`; revoked authorization closes `4403`. Each socket generation owns a distinct recording connection id and presence generation, so closing one tab cannot drop another's presence or recording slot; switching projects resets cursors, local identity, and retired callbacks.

## Presence plane

Live roster, ghost cursors, selection, playhead, and viewport are **ephemeral** in `sync.db`'s `clients` table, never in the command log or transport snapshot.

**Client -> server `Presence` frame** (send compact JSON starting `{"type":"Presence"` or `{"type":"RosterRequest"`, at most 2048 characters):

```json
{
  "type": "Presence",
  "client_seq": 12,
  "playhead_sec": 12.34,
  "label": "Caleb",
  "meta": {
    "display_name": "Caleb",
    "cursor": { "t_sec": 12.9, "track_id": "host", "lane_pos": 1.4 },
    "selection": { "kind": "clip", "id": "c1", "track_id": "host" },
    "viewport": { "start_sec": 0, "end_sec": 60 },
    "transport": { "playing": true, "playhead_sec": 12.34, "rate": 1 },
    "following": null,
    "ui": { "tab": "transcript", "audition": "mix", "viewer_mute": [], "solo": [] }
  }
}
```

Timeline cursors use `lane_pos` in lane units (multiplied by each receiver's lane height); chrome cursors use `{ "anchor": "track:host:mute", "x": 0.5, "y": 0.4 }` instead of time. **Raw `clientX`/`clientY` is never sent.** Meta keys merge (`null` clears a key); the server assigns `color_index` (0..7), `followers`, and `transport.stamped_ns`, coalescing fan-out to <=10 Hz per project.

**Server -> client roster & deltas:**
- Membership changes (join, leave, 30 s age-out) broadcast full `Presence` (`clients[]`, monotonic `roster_version`, `server_time_ns`).
- Per-client changes send `PresenceDelta` (`author_client_id`, `changes` including `last_seen_ns`, `roster_version`). Clients apply matching `roster_version`, ignore older ones, and issue `RosterRequest` on newer versions or unknown authors.
- Own `PresenceDelta` echoes are skipped unless `changes` includes `followers`; full `Presence` is never skipped. Hub queue overflow (256) replaces buffered presence frames with `PresenceResync`, answered by `RosterRequest` (1/s per client via `PODCAST_WS_ROSTER_REQUEST_RPM` / `_BURST`, off with `PODCAST_RATE_LIMIT=0`, retried every 2 s).

**Validation, seats, viewport, and rates:**
- **Playhead:** finite JSON number `>= 0`. Invalid presence playheads drop the playhead while applying the rest of the frame; `SessionControlService.seek` / `set_region` raise `ValueError`; receivers clamp to loaded duration.
- **Names & seats:** `label` / `meta.display_name` strip control/format/surrogate chars and cap at 40 chars; `guest-*` clients cannot claim `Host`, `Agent`, `DAW`, or `agent:*`. Server stamps `access` (`{kind, link_role?}`, stripping `link_role` below Editor) and `seat` (`{base, n}`: live 30 s `LIVE_NS`, 600 s `RECLAIM_NS` for the same `client_id`, 60 s `RECONNECT_GRACE_NS` against newcomers).
- **Viewport & rates:** spans below `MIN_VIEWPORT_SPAN_SEC` (0.001 s, `contracts/timeline-zoom.json`) reject the frame's `meta` while keeping its playhead. Client cadence: cursor <=10 Hz, transport 1/s while playing plus state edges, viewport 100 ms, `ui` 100 ms (tab/mode/audition immediate), keepalive 10 s. Stage wire mapping (`stageRoutes.ts`): `transcript` / `history` -> Edit, `impact` / `comments` (legacy `tighten`) -> Review, `pipeline` -> Prepare; Record and Deliver omit `tab`.
- **Guest WS** (`/api/review/{token}/daw/ws`, `view` capability) accepts `Presence` and `RosterRequest` only (drops `ViewerState`/commands), rewrites `client_id` to `guest-{share_id}-{suffix}`, and filters frozen/share payloads via `services/collaboration/share_sanitize.py`.
- **Follow:** follower sets `meta.following` and omits `playhead_sec` / `is_playing` so no ghost needle lags the leader. Drift correction runs every 250 ms: rate nudge up to 3% above 80 ms drift, seek above 250 ms or after 1 s of nudging, clamped to `±4×` (published audio pauses silently on leader reverse).

### Follow scope

Every GUI surface is classified once as **Look**, **Hear**, or **Do** (`presence` in [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json); [entry-points.md](entry-points.md)).

| Class | Mirrored while following | Examples |
|-------|--------------------------|----------|
| **Look** | Yes | Viewport + zoom, transport/playhead, active tab / phone mode, transcript scroll, inspector selection (`envelopePoint` is `{ kind, track_id, time }`) |
| **Hear** | Yes if allowed; else Following pill states what the leader hears | Audition `mix` / `fx` / `raw`, listen-only mute, solo (guests stay on Full mix; host-only tabs show a pill note such as "in Pipeline (host-only)") |
| **Do** | Never | Drafts, menus/dialogs/commands, shortcuts, layout, sheets, layer toggles, ingest, theme |

- **Cursor:** drawn over a matching `data-presence-anchor` (`gui/web/src/presence/anchors.ts`) or at timeline `(t_sec, lane_pos)`. Unresolvable anchors draw nothing. Anchors include `track:<id>`, `track:<id>:mute|solo`, `transcript:turn:<i>:w:<n>`, `transcript:word:<hash>`, `inspector`, `ruler`, `markers`, `markers:clipping`, and `comment:<id>`.
- **Go to & break follow:** `presence.goTo` / ruler `presence.flag` jumps once without setting `meta.following` and ends an active follow. Strong navigation (`breaksFollow`: seek, play, zoom, History, stage/mode switch, manual transcript scroll, Play/Hear) ends follow; mute, solo, selection, and audition mode changes do not.
- **Person vs session (deferred):** `client_id` maps 1:1 to a tab today; account-scoped person identity awaits an optional account provider.

## MCP / CLI

- `get_session_state_tool` / `podcast session status` -> snapshot; `get_session_presence_tool` -> live roster.
- `seek_session_tool`, `set_session_*` -> `SessionControlService`; `PlayService.play` -> `PlayOsAudio` or `AuditionInViewer`.
- `podcast transcript precorrect --apply` / `precorrect_transcript_tool` submit `PrecorrectTranscript` (journal stores a versioned report reference; [transcript-precorrect.md](transcript-precorrect.md#report)).
- **Generic submit:** `submit_document_command_tool` and `podcast doc submit` dispatch any command without a `generic_refusal` (19 types refuse generic submit: `ApplySpeakerPlan`, `AssignRecordTrack`, `ClearReviewApproval`, `ExportAudio`, `ExportPart`, `ExportSocialClips`, `ExportTranscript`, `ExportVideo`, `InsertSegment`, `OpenNetworkViewer`, `PrecorrectTranscript`, `RunPipeline`, `SetActiveReviewVersion`, `SetAgentReview`, `SetFeedShow`, `SplitSpeakers`, `TransferOriginals`, `UpdateSegment`, `WriteFeed`). Host only.
- **MCP mutations journal:** Host MCP tools that edit the timeline submit catalog document commands instead of calling `EditService` directly (`tests/test_mcp_mutation_path.py`). `track_add`, `track_set_media_tool`, and `export_social_clips_tool` journal `SystemMutation`; Studio media ingest uses atomic `ImportMediaBatch`.
- **Agent edit & held-run boundaries:**
  - `apply_edits`, `apply_edit_plan_tool`, `shorten_gaps_tool`, `strip_silence_tool`, and `propose_edits` are host/Editor commands (Commenters/Viewers get `share_capability_required`). At `agent_review=required`, `apply_edit_plan_tool` stages native pending items and the rest answer `pending_host_approval`. `strip_silence_tool` and `propose_edits` carry no `command_id` (re-calls journal new rows).
  - `podcast edit suppress-low-audibility` and `suppress-bleed` (apply) submit `SuppressLowAudibility` / `SuppressBleed` as `cli:host` (invalid fields fail as `invalid_payload` / HTTP 422; raw `DocumentSyncService.submit` returns 409 `document_conflict`).
  - `RunPipeline`, `TransferOriginals`, `DebleedTracks`, and `SetTrackDebleed` start Studio jobs (`pipeline`, `storage_sync`/`storage_restore`, `debleed`) on approval under the single pipeline slot (`job_slot_busy` on contention, `approval_needs_studio` without a job manager; [share-tokens.md](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). Stale/changed inputs leave items pending with `debleed_stale`, `pending_edit_changed`, or `replay_not_applied`. Host CLI `podcast edit debleed` / `set-debleed` call `run_audio_edit` directly (other ops refuse with `unsupported_audio_edit_op`).

**Process boundary:** host MCP (`http://127.0.0.1:8765/mcp`) and GUI routes run in-process and fan out immediately. Stdio `podcast-mcp` hands project-scoped calls to the serving Studio ([gui-integration.md](gui-integration.md)) unless `PODCAST_NO_STUDIO_HANDOFF=1` or no Studio serves the project; serving on a non-loopback host without `/mcp` errors instead of bypassing. Separate CLI/fallback processes write to the shared SQLite journals, and the [cross-process watcher](#cross-process-bridge-695) pushes foreign rows within `CROSS_PROCESS_POLL_S` (0.5 s).

### CLI edit journal ownership

`podcast edit` commands and top-level `propose-edits` / `apply-edits` mutate through the typed document dispatcher (previews and `--dry-run` journal nothing). `debleed` and `set-debleed` use `run_audio_edit` (`ExternalMutate` per applying call); agents at `required` submit the typed commands. `tests/test_cli_edit_document_journal.py` pins every registered `podcast edit` command in the table below:

| CLI edit command | Journal owner | Contract |
| --- | --- | --- |
| `inspect-clip-bleed` | None | Read or analysis only. |
| `restore-clip-bleed` | Typed `RestoreClipBleed` | One command row. |
| `applied` | None | Read or analysis only. |
| `restore-edit` | Typed `RestoreAppliedEdit` | One command row. A `--dry-run`, and a Restore that plans to a conflict, journal nothing. |
| `search` | None | Read or analysis only. |
| `cut-range` | Typed `StageTimeRangeCut` | Held for review by default; at `off` an agent's cut applies at once. The MCP tool replies `status` (`pending_host_approval` or `applied`) and `edit_ids`. |
| `cut-text` | Typed `StageTextMatchCut` | Exact staged cuts for the query, with `status` and `edit_ids`; held or applied as above. |
| `cut-utterance` | Typed `StageUtteranceCut` | Held or applied as above; MCP replies `status` and `edit_ids`. |
| `approve` | Typed `ApproveEdits` | `intent="apply"`; keeps exact-range permission, partial holds and CLI override stamp. |
| `held` | None | Read or analysis only. |
| `apply-suggested` | Typed `ApplySuggestedActions` | Journals role `cli`; keeps batch history, revise, held metadata and override stamp. |
| `reject` | Typed `RejectEdits` | `intent="apply"`; keeps exact-range permission and removed count. |
| `list` | None | Read or analysis only. |
| `impact` | None | Read or analysis only. |
| `transcript` | None | Read or analysis only. |
| `preview-cut` | None | Read or analysis only. |
| `suggest-handoff-cut` | None | Read or analysis only. |
| `join-quality` | None | Read or analysis only. |
| `join-sweep` | None | Read or analysis only. |
| `join-label` | None | Artifact only. |
| `join-train` | None | Artifact only. |
| `strip-silence` | Typed `StripSilence` | Same command as `strip_silence_tool`. |
| `ripple-delete` | Typed `RippleDeleteText` / `CutRange` | `mode="ripple"`; both targeting modes and cut checks. |
| `move` | Typed `MoveByText` / `MoveSegment` | Text-matched and time-range moves. |
| `move-clips` | Typed `MoveClips` | Raw placement validation and domain errors. |
| `delete-clips` | Typed `DeleteClip` | One command row. |
| `propose-range-cut` | Typed `EditSelectedRange` | One command row. |
| `copy-segment` | None | Read or analysis only. |
| `paste-segment` | Typed `PasteSegment` | One command row. |
| `insert-gap` | Typed `InsertGap` | Domain numeric validation. |
| `fade-joins` | Typed `FadeJoins` | `--dry-run` previews and journals nothing. |
| `crossfade-joins` | Typed `CrossfadeJoins` | `--dry-run` previews and journals nothing. |
| `set-clip-fade` | Typed `SetClipFade` | The clip's current fades are the stale-edit baseline; a side left out keeps its length. |
| `set-clip-auto-reduction` | Typed `SetClipAutoReduction` | Reads the current flag as baseline; `clip_auto_reduction_changed` if stale. |
| `set-clip-join` | Typed `SetClipJoin` | Validates mode and length. |
| `trim-clip` | Typed `TrimClipEdge` | Mints `expected_token` before submit; keeps cut checks and CLI override. |
| `roll-join` | Typed `RollClipJoin` | One command row. |
| `add-chapter` | Typed `AddChapter` (`ProposeChapter` with `--propose`) | One command row. |
| `update-chapter` | Typed `UpdateChapter` | Finds by `--title` (`--at-time` when titles repeat; exact duplicates update the first); `chapter_not_found` / `chapter_ambiguous` before submit. |
| `remove-chapter` | Typed `DeleteChapter` | Removes every marker with that title: one `DeleteChapter` per matching time, none when absent. |
| `list-chapters` | None | Read or analysis only. |
| `list-clips` | None | Read or analysis only. |
| `list-envelope` | None | Read or analysis only. |
| `duck` | Typed `ApplyDucking` (`ProposeDucking` with `--propose`) | Same commands as `apply_ducking_tool`; `--dry-run` has no row. |
| `list-applied` | None | Read or analysis only. |
| `render-status` | None | Read or analysis only. |
| `shorten-gaps` | Typed `ShortenWordGaps` | Journals role `cli`; `cli` audio-check override surface. |
| `analyze-cleanup` | None | Read or analysis only. |
| `audio-diagnostics` | None | Read or analysis only. |
| `recommend-fades` | None | Read or analysis only. |
| `low-audibility` | None | Read or analysis only. |
| `suppress-low-audibility` | Typed `SuppressLowAudibility` | One command row. |
| `gate-overreach` | None | Read or analysis only. |
| `audibility-map` | None | Read or analysis only. |
| `flagged-words` | None | Read or analysis only. |
| `reconciliation-status` | None | Read or analysis only. |
| `reconcile-transcript` | Typed `ReconcileTranscript` | `--dry-run` previews and journals nothing. |
| `bleed-words` | None | Read or analysis only. |
| `suppress-bleed` | Typed `SuppressBleed` | One applying row; dry-run has none. |
| `debleed` | Audio job | Writes pre-compression de-bleed artifacts; an agent at `required` submits `DebleedTracks`. |
| `set-debleed` | Audio job | Enables or bypasses per-track de-bleed; an agent at `required` submits `SetTrackDebleed`. |
| `overlap-duplicates` | None | Read or analysis only. |

`propose-edits` and `apply-edits` submit `ProposeTighten` and `ApplyAutoEdits`; `edit-context` is read-only.

### Cross-process bridge (#695)

Host sockets and guest `/daw/ws` lease a per-workspace watcher (`services/document/cross_process_sync.py`) before their hello snapshot, polling `sync.db` and `document.db` `server_seq` every `CROSS_PROCESS_POLL_S` (0.5 s) while a lease is held. Live-recording sockets hold no lease (GUI writes record state; `podcast record land` writes through the session journal). Foreign rows within one tick collapse into one `Applied` at head `server_seq` (`prev_seq = head - 1`), preferring the newest unpublished agent row as `command` so agent play still triggers; failed publishes retry up to 3 ticks (`_PUBLISH_ATTEMPTS`) before falling back to the sanity poll. Record, cross-process presence, and seq-less project saves rely on the sanity poll. On initial session snapshot load, tabs apply agent transport before recording `last_command_id` so dedupe never drops an in-flight agent play.

## Planes

1. **Transport / presence** (`artifacts/session/sync.db`): playhead, region, mode, connected clients.
2. **Document** (`artifacts/session/document.db`): typed commands dispatched via the registry into services. Never mix playhead heartbeats into document ops.

### Client apply model (GUI)

Host and guest clients reject frames from retired socket lifetimes at receipt. Clock samples and `ViewerState` echo timers run at receipt; state updates batch once per animation frame (timer when hidden) into one store commit, preserving arrival order for durable updates and `PresenceDelta`s while coalescing full rosters. Recording snapshots commit before signal jobs so WebRTC sees current room/participant generations.

### Document plane API

| Endpoint | Purpose |
|----------|---------|
| `GET /api/document/comments` | Document snapshot (`server_seq`, `comments`, `history` groups) |
| `GET /api/document/state?path=&phase=shell\|detail\|full` | Atomic `ProjectView` projection + `server_seq` + `state_token` |
| `POST /api/document/command` | Submit typed document command (schema in [document-commands.md](../docs-site/pages/document-commands.md)) |
| `GET /api/project/meta` | Parse-free `document_server_seq` from `document.db` |
| `WS /api/host/ws` (`document` plane) | Initial shell `Snapshot` + host-safe `Applied`; inbound document frames ignored. Re-authorizes on connect, every 30 s, and at most every 5 s on inbound frames (`4403` on revoke, `1011` on pump error) |

Snapshots carry `head_id` (Undo/Redo head) and `edit_head_id` (latest exported-change edit, skipping preview renders and sign-offs).

### Exact-source timing commands

- `SetTranscriptWordTiming` (host and Editors) moves stored word bounds (optional inclusive `end_word_index`) guarded by a context token (`DocumentConflictError` when stale); emits `TRANSCRIPT_AUDIO`.
- `UpdatePendingEdit` requires an `expected` baseline (`track_id`, `type`, `timebase`, `start`, `end`) for all actors; stale targets return HTTP 409 (`Needs attention` on offline replay).

### Captured clip fade commands

`SetClipFade.expected` is required (`fade_in_ms`, `fade_out_ms`, `fade_in_curve`, `fade_out_curve`; omitted curves default to `linear`). Stale baselines return HTTP 409 `X-Sharecut-Error-Code: clip_fade_changed` without mutating and trigger a reload (never repaired or auto-resent; `set_clip_fade_tool` sets both fades without a baseline).

#### Decision: Offline guest replay conflicts stay in the authoring guest's Needs attention queue

<!-- decision
id: D-offline-guest-conflict-stays-with-author
status: accepted
date: 2026-12-04
decided-by: calebn
evidence:
- #3891 (2026-12-04): keep offline guest replay conflicts in the authoring guest's Needs attention queue so the author can hear, re-suggest, or dismiss them without pushing rejected, never-applied drafts to the host or other participants
enforced-by:
- gui/web/src/stages/guest/GuestReview.test.tsx::offers Hear, Suggest again and Drop it in Tab order on a conflict
- gui/web/src/stages/guest/GuestReview.test.tsx::drops the clocks after reconnecting and keeps the conflict
- gui/web/src/services/offlineQueue/drainOfflineQueue.integration.test.ts::records one Needs attention entry when a refused live edit overlaps a reconnect drain
- gui/web/src/stage/hosts/ReviewHost.attention.test.tsx::lists active conflicts for a share key and wires Dismiss all
-->

Refused offline commands preserve the server `code`; `EditSelectedRange` `range_changed` renders as `"Your cut at <time> overlaps a newer edit"`, and **Needs attention** offers **Hear** (current timeline ±2 s), **Suggest again here** (builds a fresh exact-range cut from current state, never re-sending the old command), and **Drop it** (persisted dismissal).

### Command identity and retries

An explicit `client_seq >= 1` plus `client_id` identifies one edit (omit `client_seq` for server-assigned negative sequences; `<= 0` is HTTP 422).

- **Retry & conflict:** matching `command_id` (scoped to `client_id`, unguessable uuid4 hex) or matching `(type, normalized payload)` on the same `(client_id, client_seq)` returns `idempotent: true` with no mutation (and omits `history_head_id`). Mismatches raise `DocumentSequenceConflictError` (HTTP 409). Missing/stale targets raise `DocumentConflictError` (`names_missing_target` in `errors.py`: `*_not_found`, `track_has_no_media`, `crop_changed`, `camera_name_changed`, `times_cut`, `times_unknown`, `effect_changed`; plus `STALE_TARGET_ERRORS` in `service_apply.py` such as `history_stale`, `range_changed`, `clip_fade_changed`, `clip_auto_reduction_changed`), while bad sender coordinates stay 400/422. CORS exposes `X-Sharecut-Error-Code` and `Retry-After`.
- **External-change guard (`expected_file`):** `{mtime_ns, size}` checked after crash recovery and idempotency; mismatches return HTTP 409 `client_outdated` (render-metadata saves by this process are accepted, and `mtime_ns` tolerates IEEE-754 float64 round-trip for JS). Studio attaches it fresh per send and retries once after reload.
- **Undo after saving.** When a command moves the history head, the reply includes `history_head_id` and the caller’s `can_undo` even when the document needs a resync. See [guarded Undo and Redo](history.md#guarded-undo-and-redo-expected-head).
- **Relative times (`times_head_id`):** timeline-time commands may pass `history.head_id` so the server translates times across later dialogue edits (`times_cut` if cut, `times_unknown` if unknown; music/effects do not shift).
- **Crash recovery:** project commits save `document_sync.last_command` on the same atomic `os.replace`. Before retry checks, `submit` replays an unjournaled `last_command` if `document.db` still sits at its `base_server_seq` (`payload.result: null`, except `PrecorrectTranscript` whose report ref is rebuilt, no `Applied` emitted). Power loss right after commit is outside the guarantee (`test_document_submit_crash_recovery.py`).
- **Locks & busy:** `document.db` writers acquire the project lock first (30 s timeout -> HTTP 503 `X-Sharecut-Error-Code: project_busy`; undo/redo with `rerender` takes the render lock first). `Applied` is published before SQLite `COMMIT` only because the project commit already persisted `last_command`.
- **Held agent commands:** when the actor gate returns `HOLD`, `submit` rewrites the command to host-only `ProposeCommand` (author `agent:<slug>`, one pending `command` decision; direct submit of `ProposeCommand` is `actor_not_permitted`). Host `ApproveEdits` replays each held item once (`<approve command_id>:<item id>`) against `base_head_id` translated across later edits (`held_times_changed`, `replay_not_applied`, `replay_failed`, or Studio job handoff for `ExportSocialClips` / `DebleedTracks` / `SetTrackDebleed`). Guests never see or decide agent items (`host_decides_agent_proposals`).

### Document command types

Every command type has one `CommandSpec` in `services/document_sync/registry.py` (`payload`, `handler`, optional preview, guest role, projection family, GUI/MCP/CLI decisions, agent rule, summary). Missing entries or payload mismatches fail at import.

#### Contract source of truth (automated)

| Layer | Where it lives | How it stays in sync |
|-------|----------------|----------------------|
| Code models | `services/document_sync/payloads_*.py`, `proposal_payloads.py` (`payloads.py` union) | Edit here first |
| Command registry | `services/document_sync/registry.py` (`registry_*.py`) | Import fails on disagreement; `tests/test_command_registry.py` |
| Actor policy | `models/agent_policy.py`, `services/document_sync/actor_policy.py`, `contracts/actor-policy.json` | `make schema-export` / `make generated-check`; `tests/test_actor_policy_matrix.py`, `test_agent_flip.py`, `test_agent_review_policy.py` |
| Checked-in schema & catalog | [`schemas/document-commands.schema.json`](../schemas/document-commands.schema.json), [`docs-site/pages/document-commands.md`](../docs-site/pages/document-commands.md), `docs-site/schemas/` | `make schema-export` (live: [docs.sharecut.studio/#/document-commands](https://docs.sharecut.studio/#/document-commands)); stale fails `make generated-check` |
| Live OpenAPI | Host GUI `GET /openapi.json` (`PODCAST_GUI_OPENAPI=0` disables for non-loopback) | `tests/test_document_command_boundary.py` |
| Guest OpenAPI artifact | `docs-site/schemas/guest-share.openapi.json` | Static export only; never served as Swagger on the relay |
| Guest MCP `inputSchema` | `guest_submit_document_command` | Derived from the same JSON Schema (`type` + `payload` `anyOf`) |
| Human docs | This table and [host-online-relay.md](host-online-relay.md) | Point to the generated catalog; do not duplicate per-command field lists here |
| Boundary tests | `tests/test_document_command_boundary.py` | Invalid payloads fail on host HTTP (422), guest HTTP (422), host MCP (`ValidationError`), guest MCP (`-32602`) |

**Catalog & actor rules:** see [`docs-site/pages/document-commands.md`](../docs-site/pages/document-commands.md) and [`schemas/document-commands.schema.json`](../schemas/document-commands.schema.json) for all command types and payload fields. Cross-cutting rules:
- `meta.agent_review` (`required` default, changed only by host person via `SetAgentReview`) governs the agent column; even at `off`, commands with `CommandSpec.loses` (such as `OpenNetworkViewer`) still hold, `EditSelectedRange` always proposes, and `ALLOW_OWN` commands (`ApproveEdits`, `UpdatePendingEdit`, `UndoHistory`, `RedoHistory`, `RestoreAppliedEdit`, `RestoreClipBleed`, `RenameSnapshot`, `DeleteSnapshot`, `RejectEdits`, `UpdateComment`, `DeleteComment`, `UpdateSocialClip*`, `RejectSocialClips`, `DeleteSocialClip`) apply only to the agent's own items.
- Staged-cut/proposal commands apply at `off` unless `review_required: true` (HTTP agents default `review_required` to `true` when omitted); `override_audio_checks` is refused to agents unless held. Host approval of a held command attributes the history step to the agent.
- Optimistic text guard `expected_text` (case-sensitive, whitespace-collapsed) guards transcript word/phrase commands (HTTP 409 on mismatch). Every command must be classified for guests (`tests/test_guest_document_gate.py::test_every_document_command_is_classified`).

### Guest dual-plane WebSocket

Share guests with `view` connect to `WS /api/review/{token}/daw/ws`:
- **Auth & shared admission:** `gui/routes/guest_ws_common.py` (`4403` on auth/cap failure, `4401` at connect when sign-in is required without principal, `4429` over `PODCAST_GUEST_WS_CONCURRENT`, `1011` on internal/pump errors; 30 s idle / 5 s on-frame re-check). New guest sockets must reuse `guest_ws_common.py`.
- **Planes & inbound:** carries `plane: "session" | "document"` plus token-scoped `plane: "progress"`. Inbound accepts `Presence` and `RosterRequest` only; mutations go through `POST /api/review/{token}/daw/document/command`.
- **Sanitization & polling:** `sanitize_guest_document_event` strips paths, history entries/groups, `video`, and non-allowlisted fields (`file` becomes `{mtime_ns, size}`). While disconnected, `useGuestSync` polls `/daw/document/state` every 1.5 s (`FALLBACK_POLL_MS`); while open, `useProjectPoll` polls `/daw/meta` every 30 s. Relay bridge details: [host-online-relay.md](host-online-relay.md).

**Offline queue (IndexedDB):** commands persist `(client_id, command_id, client_seq)` under `queue:{token}` / `host-queue:{projectPath}` before send and replay in insertion order on reconnect, `online`, or the 30 s timer without allocating new ids. Permanent 4xx moves to `conflicts:{token}` / `host-conflicts:{projectPath}` (**Needs attention**); 408/429/5xx, transport errors, `client_outdated`, and unavailable review versions stay queued and pause draining. POST timeouts are `60_000` ms (`DOCUMENT_COMMAND_TIMEOUT_MS`) or `15 * 60_000` ms (`LONG_DOCUMENT_COMMAND_TIMEOUT_MS` for `ApproveEdits`, `ApplySuggestedActions`, `ImportMediaBatch`); timed-out history commands are never replayed. Queued `ApproveEdits` / `ApplySuggestedActions` send `client_retries=true` and pause on `room_tone_measuring` (**Measuring room tone…**); queued `SetEnvelope` chains `expected_points`; unreadable IndexedDB retains verified counts and shows `"Could not read saved edits on this device. Your saved edits have been kept."`

## Multi-user (Phase 3 hooks)

Phases 1–2 run the authority inside `podcast gui`; remote host-authorized browsers are `viewer` clients with no separate transport command types.

| Hook | Status |
|------|--------|
| `FollowUser` | Shipped (`meta.following`) |
| Account-scoped presence | Deferred (split person id from connection id when an account provider is installed) |
| `authorize_client` / `authorize_host` | Shipped (`PODCAST_SESSION_AUTHZ=strict` + `PODCAST_SESSION_TOKEN` for non-loopback; denies relayed share traffic; untrusted-loopback hosts accept only owner session cookie; [host-online-relay.md § Security notes](host-online-relay.md#security-notes)) |
| Guest share WS | Shipped: inbound presence only (`view`); ids `guest-{share id}-...` |
| Shared host / relay | Shipped MVP ([host-online-relay.md](host-online-relay.md)) |

## Document plane

`DocumentSyncService` + `document.db` + handler registry:

- **Explicit actor & gate:** `submit(command, *, actor, intent=None)` takes `HostPerson(surface)`, `HostAgent(slug)`, or `Guest(share_id, capabilities)` (`System` uses `submit_system`). The gate runs first (`share_capability_required` / `actor_not_permitted` before mutation). Entry points bind actors once (`MCP -> HostAgent`, `CLI -> PODCAST_ACTOR` or agent marker or `HostPerson`, HTTP `viewer`/`cli` -> `HostPerson`, HTTP `agent` -> `HostAgent`, missing -> `actor_missing`, Studio handoff protocol `2` -> `actor_unknown` on unrecognized actor).
- **Attribution & atomicity:** rows record `actor_kind`, `actor_author` (`host`, `agent:<slug>`, `share:<id>`, `system`), `outcome`, and `file_before` / `file_after`. One submit runs crash recovery, retry check, apply, and journal inside one project transaction (`project_invariant_violation` fails closed); `Applied` publishes inside the transaction in `server_seq` order.
- **Projections, deltas, and client authority:** `projection_assembler.py` builds `ViewProjection` slices (`FULL`, `SHELL`, `DETAIL`, `TRACKS`, `COMMENTS`, `CLIPS`, `FX`, `ENVELOPES`, `MIX`, `TRANSCRIPT_AUDIO`, `PROGRAM`); `projection_delta.py` caps deltas at `DELTA_MAX` (2 MiB) and emits `snapshot.resync` above that or when `page_views.py` lacks shared word views. `guest_deltas.py` filters host deltas per view (only removing words, except transcript-unchanged history moves; otherwise `resync`). Guest proxy match keys combine `render_status.proxy_hashes` with `tests/fixtures/proxy_basis/key.json` (`tests/test_guest_audio_freshness.py` / `CANNOT_MOVE_AUDIO`). On the client, `document/applyDocumentUpdate.ts` enforces one immutable server view/sequence/`state_token`/generation (triggering `phase=full|shell` recovery on gap or mismatch), `document/pendingDrafts.ts` overlays offline/in-flight drafts (`move`, `fade`, `gain`, `autoReduction`, `trim`, `pendingRange`, `order`, `meta`, `mix`, `envelope`, `name`, `preview`), and queued track clips block concurrent trims with `"This clip is waiting to send. Trim it again once it has."`.
- **Notifications & reconnects:** status-only `render_preview` start/end and background reconcile completion journal `ExternalMutate` and emit a `mix` delta when `page_views` holds one warm token (else `shell`); `after_agent_mutation` emits `shell`; cross-process watcher publishes `shell` without journaling; `SystemMutation` emits a delta when warm without word changes (else `shell`/`full`). Hub queues hold `256` items (`snapshot.resync` on document overflow; guest work skipped with no guest listeners). All sockets reconnect via `sync/planeSocket.ts` (`hostReconnectDelay`: 250–500 ms up to 15–30 s jittered).

## Recording session

Record rooms reuse `artifacts/session/sync.db` (no separate DB or sidecar JSON; [recording-session.md § Where state lives](recording-session.md#where-state-lives)).

| Data | Storage / transport |
|------|---------------------|
| Roster, consent, take clock, pauses, leases | `record_commands`, `record_snapshot`, `record_clients`, `record_participant_leases`; `{type:"Record"}` / `{plane:"record"}`, hub key `record:{workspace}`; `timeline_start_sec` and `takes[].discarded` are derived from upload tombstones. Removed token reconnect -> `invite_closed`; host Leave while active stamps `host_offline_since_wall_ms`, reconnect >=10 s later forces `paused` (`host_reconnect`). `consented_participant_ids` per take gates guest keeper uploads |
| WebRTC `Signal` / `E2ee` | Ephemeral hub frames only, not stored |
| Keepalive | `{plane:"record", type:"Keepalive"}` every 3 s; not journaled |
| Keeper WAV & chunks | Browser OPFS (`Sharecut Recordings/...`, metadata-free >7 d cleaned); `record_upload_parts` / `record_upload_files` under `artifacts/record/`; `record_room_tone_landed` |
| Video & rollbacks | `record_video_segments`, `record_video_refusals`, `record_land_rollbacks` (retried on next `land()` / `delete_take`, purged on discard/revoke) |
| Live comments & atomicity | `record_live_comments` (landed to `review.comments[]`). Append, apply, snapshot, and live comment share one `BEGIN IMMEDIATE` transaction |

## References

- [How Figma's multiplayer technology works](https://madebyevan.com/figma/how-figmas-multiplayer-technology-works/)
- [Understanding sync engines (Liveblocks)](https://liveblocks.io/blog/understanding-sync-engines-how-figma-linear-and-google-docs-work)
- [Local-first software (Ink & Switch)](https://www.inkandswitch.com/local-first/)
- [OT vs CRDT 2026](https://www.taskade.com/blog/ot-vs-crdt)

### Slow WebSocket consumers

Sockets write through [`util/ws_delivery.py`](../src/podcast_mcp/util/ws_delivery.py) (`WS_SEND_TIMEOUT_S = 5.0` including lock wait; timeout closes `1013` so clients reconnect). Close has its own 5 s deadline; revocation closes without waiting for a blocked write. Relay backpressure: [host-online-relay.md](host-online-relay.md#websocket-backpressure).

### Deferred fanout optimizations

Shared JSON encoding, per-token relay fanout, and replacing the presence coalescer's per-tick threading timer remain deferred until profiling warrants them; authorization, identity, serialized writes, and compression stay per connection.

## Selected-range authority

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). Authority invariants:

- `EditSelectedRange` accepts `action` (`cut` | `mute`) and 1–64 exact `targets` (`no_targets`, `overlapping_targets`, `edit_id_taken` on duplicate derived id) in one history step (`words: true` mutes across speaker-split lanes). Geometry and media seals are verified under the workspace lock (`range_seal` from Studio).
- Host interactive and Editor submissions (DAW, transcript, or guest MCP) apply immediately; Commenters and host agents create one pending decision per target (approved/rejected by interactive host or Editor, never by host MCP agents). Payload roles/fields cannot escalate share-route authority.
- Bulk approval validates the starting snapshot and combines effects per original clip; stale targets stay pending without partial group apply.
- Permission to apply and human acoustic intent are separate: interactive context comes only from host `viewer` or Editor browser routes (guest MCP stays programmatic; approved agent proposals keep `proposal_origin` programmatic; [D-manual-cut-intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes)).
- Selection, gesture drafts, range arming, and Bounce targets stay local; guest range Play verifies the live target and published mix freshness under a workspace transaction (full mix only).
- Speech-review approval returns unchanged confirmation only after the registered recovery callback certifies `RESTORED` (`UnconfirmedCutSpeech` propagates on `UNKNOWN`; unsupported local Restore uses coded refusal without journaling).

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [GUI shared session state](gui-integration.md) and the [viewer](gui-viewer.md).
