# Session sync engine

All writers — **agent (MCP)**, **CLI**, **local DAW**, and **remote web users** — are the same kind of **client** of one server-authoritative sync engine.

ShareCut Studio also has a **frontend command bus** (`gui/web/src/commands/execute`) for local UX ids (`transport.togglePlay`, `edit.bladeCut`, …). That catalog is **not** the session SyncCommand API — keys/buttons call `execute`, which then mutates Zustand and/or submits document/session wire commands. Agents keep using MCP / typed SyncCommand / DocumentCommand.

Session/document WebSockets are the **result plane** (project state + transport), not the long-running **progress plane**. Pipeline/bootstrap progress uses job SSE; guest-initiated work uses a token-keyed `plane: "progress"` event (Studio share mode on `daw/ws`) — see [progress.md](progress.md) and [gui-integration.md](gui-integration.md) § Progress.

## Model

Inspired by [Figma multiplayer](https://madebyevan.com/figma/how-figmas-multiplayer-technology-works/) (per-property last-writer-wins with server total order), not Google Docs OT/CRDT text (that is for ordered sequences; see [OT vs CRDT](https://www.taskade.com/blog/ot-vs-crdt)).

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
| `client_seq` | Explicit positive per-client seq, or internal negative seq; idempotency key with `client_id` |
| `server_seq` | Global order assigned on append |
| `role` | `agent` \| `viewer` \| `cli` \| `guest`; not a separate code path, but it decides agent selection, client authority, access kind and the document actor |
| Typed commands | `SetPlayhead`, `SetRegion`, `PlayOsAudio`, `AuditionInViewer`, … |

**`PlayOsAudio`** (real `podcast play` / MCP play with speakers): seek + highlight only (`is_playing=false`, so the browser does not double-play).
**`AuditionInViewer`** (`dry_run=true`): region + browser transport.
Both write the same ordered field set, except `is_playing`, `dry_run` and `agent_audition`. Neither writes what the person listens to (`solo_tracks`, `viewer_mute`, `audition_mode`).

`agent_audition` (`seq`, `track_id`, `audition_mode`) is what `AuditionInViewer` asks a tab to play, until anything else writes `is_playing`. A host tab lays that solo and mode over the person's own until the play stops or ends or the person plays something else (`gui/web/src/state/agentAudition.ts`). It publishes the person's own listening meanwhile, keeps what they change, and never starts an audition from the first snapshot of a page that loads. A track with a saved mute stays silent: Studio says so, and the tool's answer has it in `note`.

**Command keys.** Explicit `client_seq` values from WebSocket/HTTP callers must be positive and stay unchanged on retry. Agent/CLI convenience commands keep stable client ids and the log allocates their next negative `client_seq`. A reused positive `(client_id, client_seq)` is a replay only when `command_id` also matches (older `sync.db` logs can hold positive generated rows). When the caller omits `command_id`, session HTTP and WebSocket adapters derive a stable one from the client, sequence, role, type, payload and `causation_id`. A different command id (or a different payload with the id omitted) is rejected: the caller must use a fresh positive sequence. The session WebSocket reports it as an `Error` frame with `code=client_seq_conflict` and stays open. Only session commands get this check; document commands follow [Command identity and retries](#command-identity-and-retries).

## Modules

| Module | Role |
|--------|------|
| [`session_sync/schema.py`](../src/podcast_mcp/services/session_sync/schema.py) | Shared command / snapshot / client tables, `CommandAudit`, on-open migration |
| [`session_sync/service.py`](../src/podcast_mcp/services/session_sync/service.py) | `SessionSyncService`, the sync authority; `session_meta` for `GET /api/session/meta` |
| [`session_sync/viewer.py`](../src/podcast_mcp/services/session_sync/viewer.py) | Viewer blob and agent play adapters into typed commands |
| [`session_sync/snapshot.py`](../src/podcast_mcp/services/session_sync/snapshot.py) | Per-field LWW apply; unknown commands still advance envelope metadata; sparse wire snapshot |
| [`session_sync/presence_delta.py`](../src/podcast_mcp/services/session_sync/presence_delta.py) | Presence roster diffing and fan-out |
| [`session_control.py`](../src/podcast_mcp/services/collaboration/session_control.py) | `SessionControlService`, the agent/CLI transport facade |

## On disk

| Path | Role |
|------|------|
| `artifacts/session/sync.db` | Authority: command log + snapshot + presence |

## HTTP / WS API

| Endpoint | Purpose |
|----------|---------|
| `GET /api/session/state` | Materialized snapshot (+ `clients[]`) |
| `GET /api/session/meta` | `server_seq` / mtime for the 30 s sanity poll, the fallback behind the [cross-process watcher](#cross-process-bridge-695). `mtime_ns` is the snapshot's `updated_at_ns` and `size` the byte length of the serialized snapshot row, not file stats, so presence heartbeats and WAL checkpoints move neither. No project parse; never creates `sync.db`. Store or path read errors report `exists: false` (project meta omits `server_seq`; 0 only means no `document.db` yet). A corrupt store logs one warning per store path |
| `POST /api/session/command` | Submit typed command (agent = viewer = cli) |
| `POST /api/session/state` | Viewer blob → typed commands (bootstrap / non-command-log clients); socket-down fallback for `ViewerState` |
| `WS /api/host/ws?path=&client_id=&document_client_id=` | One host connection for session, document and active recording planes. Session ingress accepts `Command` / `Ack` / `Presence` / `ViewerState` / `RosterRequest` (the socket also takes `Record` and `InviteKeysResponse` frames); document commands stay HTTP |

When a workspace is drained for a Move, live host and guest sockets close with `1001` (`workspace relocating`) and presence rows are not removed; new connects are refused with `1013` (guests: `This project is busy; try again.`).

**`ViewerState`** (`{"type":"ViewerState","snapshot":{…ViewerSessionSnapshot…}}`) is the WS twin of `POST /api/session/state`, with the same model, but it sends no presence heartbeat (the socket has its own `Presence` frames). The server replaces any `client_id` / `label` in the blob with the socket's own, so a socket cannot publish as another client or name. It replies to the sender only with an `Echo` carrying `command.client_id`; the durable deltas still fan out `Applied` to every peer. A malformed blob gets `{"type":"Error","code":"invalid_viewer_state",…}`, a store error `viewer_state_failed`, and the socket stays open. It is host-socket only; the guest share socket does not accept it.

**Sparse `Applied` / `Echo`.** Durable session wire events carry envelope metadata and only the transport fields that the event's sequence wrote (`snapshot.fields` attribution); an unknown command can have an empty patch. Explicit `null`, `false` and empty collections are values, so **clients merge only the keys present**. The transport fields are `TRANSPORT_FIELDS`: `playhead_sec`, `is_playing`, `audition_mode`, `region`, `source`, `track_id`, `query`, `match_index`, `selection`, `agent_selection_seq`, `agent_audition`, `viewer_mute`, `solo_tracks`, `tier`, `dry_run`, `wav` and `compare_segments`. `snapshot.clients` and `snapshot.fields` never travel on this path. `submit()` replies, `GET /api/session/state` and the hello `Snapshot` stay full.

Each sparse `Applied` / command `Echo` has top-level `server_seq` and `prev_seq` (`server_seq - 1`, or zero for an empty authority). **A client merges a delta only when `prev_seq` matches its applied cursor; otherwise it resyncs the full state.** A `ViewerState` `Echo` is a full snapshot with no `prev_seq`. An idempotent retry also returns a full transport `Echo` with no `prev_seq`, `clients` or `fields`: its command identifies the original acknowledgment, but `server_seq` and the snapshot describe the current head, so it is not a historical delta.

`author_client_id` equals `command.client_id`, and `roster_version` is the presence roster counter at commit time. Clients deduplicate by their plane's cursor and match acknowledgments by command identity.

**Playhead while playing:** viewer heartbeats publish WS `Presence` while the socket is live; the 200 ms HTTP heartbeat runs only while it is down, playback is running and publishing is not suppressed. **Do not journal a continuous `SetPlayhead`**: it fans out `Applied` events, the DAW re-seeks the audio element and playback stutters. Durable `SetPlayhead` is for paused scrub only. A viewer publish with `is_playing=false` and a changed playhead applies `SetPlaying` before `SetPlayhead`.

The viewer's applied cursor advances from the publish result (the `ViewerState` `Echo`, or the HTTP response on fallback). A delayed publish response or fallback poll older than the cursor is discarded. The 30 s and on-focus session sanity poll skips `GET /api/session/state` when `meta.server_seq` is no newer than the cursor.

While the socket is open, each debounced durable change is one `ViewerState` frame and no POST. A reconnect republishes over the socket, a drop over HTTP; the publish is idempotent (only changed fields are journaled, one command each, and a partial failure is repaired by the next). On `invalid_viewer_state` / `viewer_state_failed`, or no own-client `Echo` within 1.5 s of the oldest unechoed frame, the client republishes over HTTP. The window is fixed, so a slow link costs one redundant POST per change.

**Transport authority (Figma-like):**

| Source | May drive local play/pause / seek? |
|--------|-------------------------------------|
| Role `agent` (`SetRegion`, `AuditionInViewer`, `SetPlaying`, …) | Yes |
| Same tab’s own Applied echoes | No (advance ack cursor only) |
| Other `viewer` `SetPlaying` / playhead | No — each tab owns its clock |
| Other `viewer` mode / mute / solo | Yes on host pages; guests keep Full mix |
| Other `viewer` selection | No — every tab, host or guest, keeps its own selection. It mirrors someone else's only through Follow |
| Role `agent` selection | Yes, in every tab, once: when the agent sets it (`agent_selection_seq` advances). A later agent command does not re-assert it |

Every adopted selection (an agent's or a followed leader's) is checked against the loaded project (`selectionFromWire`): a target that is not there clears silently. One that arrives before its target is loaded waits in `pendingWireSelection`, so an agent-set selection survives a reload; any selection the person makes clears it. A tapped word is a one-word transcript range in the store; the wire names it `transcriptWord`.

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

The server sets `agent_selection_seq` to the command's `server_seq` when an agent writes `selection` (`SetSelection`, or the one an agent region or audition carries) and to 0 when anyone else writes it, so an agent's unrelated command never re-asserts it, and a viewer's later selection leaves nothing for a reload to restore. A tab adopts only an agent-authored selection newer than the last one it applied; a viewer echo (another tab's or its own) never touches `selection`. There is no per-tab selection persistence, so a reload restores only an agent-set selection.

Local DAW **Play** clears a leftover agent `playUntilSec` auto-stop. Local **Pause and return** (**K**; the Stop button) returns the playhead to where local playback last started; a playhead move while stopped or paused (following, or an agent seek) becomes the new start, but a seek during playback or an agent pause does not. **J** / **L** shuttle the local transport: L plays at the device's chosen speed, then 2× and 4×; J plays in reverse at -1×, -2× and -4× on live episodes and live links, and refuses with a spoken notice on published copies; K and Space pause and return to the chosen speed. Presence publishes the signed rate actually played, in `[-4, -0.5] ∪ [0.5, 4]`; a follower plays it, clamped as under **Follow**, and on unfollow goes back to its own speed. Agent/CLI stop (`stop_session_tool`, `podcast session stop`) pauses in place and clears the region without moving the playhead. Prefer the `clients[]` playhead for "what am I hearing?" while transport is rolling.

### Host connection ownership

`client_id` identifies session presence and transport commands; `document_client_id` keeps the document HTTP/outbox identity. Both pass host admission, including relay denial and strict-token checks. Each outbound frame carries `plane: session|document|record`; `client_id` names the author when known. Session and document planes each send their initial snapshot before queued events and keep independent cursors. A failed pump or revoked grant closes the connection. Recording membership follows the active room (checked on each inbound session/record message and once a second; a failed join waits one second), and each socket generation has its own recording connection id and presence generation, so closing one tab cannot remove another's. The web client owns one socket per project lifetime; a project switch (including A → B → A) resets cursors, local identity and retired callbacks.

## Presence plane

Live roster, ghost cursors, selection, playhead and viewport are **ephemeral**: they live only in the presence (`clients`) rows of `sync.db`, never in the command log or snapshot transport fields.

**Client → server** `Presence` frame (for the relay's rate bucket, send compact JSON starting `{"type":"Presence"` or `{"type":"RosterRequest"`, at most 2048 characters; the example is spaced for reading):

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
    "ui": {
      "tab": "transcript",
      "audition": "mix",
      "viewer_mute": [],
      "solo": []
    }
  }
}
```

A timeline cursor's `lane_pos` is in **lane units**, not px (offset from the top of the lane stack divided by the sender's lane height, so `1.4` is 40% down the second lane). Lane height differs per viewer, so each receiver multiplies by its own.

Chrome cursors (headers, the Full mix / Edited stems / Original control, tabs, transcript words) use an anchor plus fractions instead of time:

```json
{ "cursor": { "anchor": "track:host:mute", "x": 0.5, "y": 0.4 } }
```

Meta keys merge (null clears a key). The server assigns `color_index` (0–7) and stamps `transport.stamped_ns`. `followers` is the count of live clients whose `meta.following` is this `client_id`. Fan-out is coalesced to ≤10 Hz per project.

**Server → client: `Presence` / `PresenceDelta` / `RosterRequest`.**

- A changed set of live client ids (join, leave, or a 30 s age-out, noticed at the next fan-out) sends one full `Presence` (`{"type":"Presence","clients":[...],"roster_version","server_time_ns"}`) and bumps `roster_version`, a per-project counter that is never reset while the process runs.
- Otherwise one **`PresenceDelta`** goes out per client whose row changed:
  ```json
  {
    "type": "PresenceDelta",
    "author_client_id": "viewer-a",
    "changes": { "last_seen_ns": 1730000000000000000, "meta": { "cursor": { "t_sec": 12.9 } } },
    "roster_version": 42,
    "server_time_ns": 1730000000000000000
  }
  ```
  `changes` holds only the top-level row keys that changed, plus `last_seen_ns` always (liveness depends on it). `changes.meta` holds only the changed `meta` keys; a `null` value means the key was removed.

**Client apply rule:** apply a delta with an equal `roster_version` and drop an older one. A newer one, or an `author_client_id` not in the local roster, makes the client request the roster. A full `Presence` adopts its `roster_version` unless it is older than the local one (a `RosterRequest` reply can be overtaken by a newer hub roster). The hello `Snapshot` always adopts its `roster_version` (a server restart restarts the counters). A delta replaces only its own roster entry.

**`RosterRequest`** (`{"type":"RosterRequest"}`) is the client's resync: the sender alone gets a full `Presence`. The client keeps at most one outstanding, retried every 2 s until a `Presence` or hello `Snapshot` arrives. Guests count it against the same rate limits as `Presence`, and every reply is throttled per client id (one per second by default, `PODCAST_WS_ROSTER_REQUEST_RPM` / `_BURST`, off with `PODCAST_RATE_LIMIT=0`); a throttled request gets no reply.

**Own echoes:** host and guest sockets skip a `PresenceDelta` authored by their own `client_id` unless `changes` includes `followers`. A full `Presence` is never skipped. Durable `Applied` echoes are unaffected.

**Overflow:** when a subscriber's hub queue (256) overflows, its buffered presence frames are replaced by one `{"type":"PresenceResync"}`, which the client answers with a `RosterRequest`.

**Playhead validation.** A presence playhead must be a finite JSON number `>= 0` (not a string or boolean). On `Ack`, `PresenceHeartbeat` and `FollowUser` an invalid value is dropped, not rejected: the rest of the frame applies and the last good playhead is kept. Durable writes: `SessionControlService.seek` / `set_region` raise `ValueError`; a logged `SetPlayhead` / `SetRegion` with an invalid playhead keeps the previous one; the viewer blob adapter skips the paused-scrub `SetPlayhead`. The receiver clamps to the session length (a socket's loaded project can be stale).

**Name validation.** Roster `label` and `meta.display_name` are sanitized: control, format and surrogate characters removed, whitespace collapsed, truncated to 40 characters, and for a `guest-*` client a reserved name (`Host`, `Agent`, `DAW`) gets ` (guest)` and a name starting `agent:` is prefixed `Guest `. A blank label keeps the stored one.

**Roster identity: `access` and `seat`.** Every row carries two server-stamped fields; client input for either is ignored. `access` is `{kind: host | guest | agent, link_role?}`; frames for a guest below Editor have every `link_role` stripped, so Viewer and Commenter links see plain "guest". `seat` is `{base, n}`: `base` is `meta.display_name || label || client_id` and `n` the person's number: the lowest free per base, kept while live (seen in the last 30 s), reclaimed by the same `client_id` for 600 s after a disconnect (so a reload keeps it) and reserved 60 s against newcomers. Viewers draw `n` (bare name for 1, `Guest ·3` visible and `Guest 3` spoken) and never compute it; only a row with no usable seat is numbered from the roster (lowest free per base, `client_id` order). The MCP roster adds `seat` and `spoken_name`.

**Viewport:** the time window a follower should show. A phone timeline scrolled before 0 publishes `[0, span]`, keeping the leader's span. The span is never under `MIN_VIEWPORT_SPAN_SEC` (0.001 s, `contracts/timeline-zoom.json`); the server rejects that frame's whole `meta` for a shorter one (its playhead still applies), as for any invalid meta field. An older host enforced 0.1 s and drops the whole frame, so upgrade a desktop sidecar, relay or other presence validator together with the host.

**Rates:** cursor ≤10 Hz; transport once per second while playing, with immediate play/pause/seek/rate edges; viewport 100 ms throttle; `ui` 100 ms (tab / mobile mode / audition flush at once); selection and following on change. Idle peers send a 10 s keepalive, inside the 30 s live window. `mobile_mode` is the live phone-shell mode on phones; on desktop/tablet it is a coarse-pointer hint derived from the tab, and fine-pointer shells send `null`. A source preview is local to its player and does not publish its own transport.

**Stage mapping.** The wire fields `ui.tab` and `ui.mobile_mode` keep their names and the web client derives them from the stage: `transcript` and `history` are the Edit stage (History as a sheet), `impact` and `comments` are Review (the wire `impact` means the Queue section; an older client's `tighten` also lands there), `pipeline` is Prepare; Record and Deliver publish no tab. `mobile_mode` follows the Edit surface (`timeline` or `text`) on a phone or coarse pointer, Review publishes `listen`, and Record, Prepare and Deliver publish `more`. A stage the follower's role cannot see degrades to the host-only-tab hint.

**Guest WS** (`/api/review/{token}/daw/ws`, `view` capability) accepts **`Presence` and `RosterRequest` only**; a guest `ViewerState` or command frame is dropped. The share socket rewrites the query `client_id` to `guest-{share id}-{suffix}` and echoes that id on session-plane messages, so a guest can hide its own cursor; the connect query keeps the tab's original `viewer-*` id. Each frame is checked against the share's frozen state; a frozen share gets sanitized session snapshots, `Applied`, `Presence` and `PresenceDelta` (`services/collaboration/share_sanitize.py`).

**Follow:** the follower publishes `meta.following` (agents/CLI may still send `FollowUser`) and clears copied `transport` / `viewport`. Its cursor and `meta.ui` still publish, but it omits `playhead_sec` / `is_playing` from `ViewerState` and `Presence`, so no ghost needle lags the leader. Each client plays locally and corrects drift from the stamped transport every 250 ms: a rate nudge of up to 3% above 80 ms drift, a seek above 250 ms or after a nudge lasts over one second. After follow starts or playback resumes it waits for a live audio clock and centres the phase with a bounded rate adjustment (a large initial error seeks once). A follower clamps the leader's rate to `[1×, 4×]` or `[-4×, -1×]` (zero or unusable is `1×`) and its corrections to `±4×`. Published HTML audio follows forward rates only; a pinned review follower pauses and tracks the playhead silently while a live leader reverses. Remote playheads extrapolate every frame, and the overlay draws no playhead ghost for a client that is following.

### Follow scope

Every GUI surface is classified once as **Look**, **Hear** or **Do** (`presence` in [`contracts/capabilities.manifest.json`](../contracts/capabilities.manifest.json); see [entry-points.md](entry-points.md) rule 6).

| Class | Mirrored while following | Examples |
|-------|--------------------------|----------|
| **Look** | Yes | Viewport + zoom, transport/playhead, active tab / phone mode, transcript scroll, inspector selection (`envelopePoint` is `{ kind, track_id, time }` — sorted volume time, not a transcript `word_index`) |
| **Hear** | Yes if the follower can; otherwise the Player's Following pill says what the leader hears (tooltip, status text and, at regular widths, visible text) | Audition Full mix / Edited stems / Original (`mix` / `fx` / `raw`), listen-only mute, solo (saved mix mute and volume are document state, so followers already hear them). Guests stay in Full mix. Host-only tabs (History, Pipeline) stay on the follower’s last available tab with a pill note like “· in Pipeline (host-only)” |
| **Do** | Never | Drafts, menus/dialogs/Commands and shortcuts, layout, sheet, layer toggles, ingest, theme |

**Cursor** is independent of follow: drawn over any surface with a resolvable `data-presence-anchor`, or at a timeline `t_sec` + `lane_pos`. If the anchor is not in this DOM, draw nothing; never guess a Y position.

**Go to** (`presence.goTo`: a face's menu in the header, or a remote playhead's flag on the Edit ruler, `presence.flag`; a `+N` flag opens a menu of those people) opens that person's stage and moves the local playhead to theirs once, without publishing `meta.following`; it ends a follow already running. When the viewer's link cannot open that stage (a host-only tab for a guest) it is absent from the menu, a plain mark on the ruler, and refused by the command.

**Break follow** (Live Share style): only strong navigation breaks it, for example commands marked `breaksFollow` (seek, play, zoom, History), a tab or phone-mode switch or a manual transcript scroll. Mute, solo, selection and changing the audition mode do not; starting playback does (Play in the inspector and every Hear control).

**Limits:** a phone skips viewport follow but still maps the leader's tab onto Listen/Text/More; `tab` picks the stage, and on a phone the leader's `mobile_mode` (text or timeline) then picks the edit surface. Timeline lanes stay time-based because zoom differs per client; other surfaces use `anchor` + fractional `x`/`y`. **Raw `clientX`/`clientY` is never sent.**

**Anchor ids** (via `presenceAnchor(...)`): `track:<id>`, `track:<id>:mute|solo`, `transcript:turn:<i>:w:<n>` (a word with no word index), `transcript:word:<hash of track, source and word index>` (the Script pane puts it on every word button as `data-presence-anchor`, from `ScriptWord.anchor`; a cut word has none), `inspector`, `ruler` (the drawn window of the time ruler, so a follower's fractional `x` is measured against its own drawn window), `markers` (the one marker lane, which draws chapters, social clips and comments together, quiet when empty) and `markers:clipping` (the clipping row under it, present only when a recording has clipping flags), `comment:<id>`.

**Prior art:** [Figma Spotlight](https://help.figma.com/hc/en-us/articles/360039957614-Follow-along-and-spotlight-in-files) (does not share toolbar/sidebar actions), [tldraw user following](https://tldraw.dev/examples/sync-custom-user-presence) (camera + page; local pan/zoom/page breaks follow), [VS Code Live Share follow](https://learn.microsoft.com/en-us/visualstudio/liveshare/use/vscode#follow-a-participant) (active file + scroll; only strong signals break follow), [Miro attention management](https://help.miro.com/hc/en-us/articles/360017572294-Attention-management), [Liveblocks presence](https://liveblocks.io/docs/ready-made-features/multiplayer/presence) (cursor `null` off-surface).

**Person vs session (deferred):** `client_id` is one tab today (anonymous share viewers match Figma; two host tabs look like two people). When an optional account provider is installed, split a stable **person id** from the per-tab connection used for WS and command seq. Roster and follow key off person; camera follows that person’s live connection.

## MCP / CLI

- `get_session_state_tool` / `podcast session status` → snapshot
- `get_session_presence_tool` → flattened live roster (cursor, selection, viewport, transport, follow, `ui`)
- `seek_session_tool`, `set_session_*` → typed commands via `SessionControlService`
- `PlayService.play` → `PlayOsAudio` or `AuditionInViewer`

**Explicit precorrection.** `podcast transcript precorrect --apply` and `precorrect_transcript_tool` submit `PrecorrectTranscript`; the journal stores a versioned report reference, not per-word details. See [Transcript precorrect](transcript-precorrect.md#report).

**Generic submit.** `submit_document_command_tool` and `podcast doc submit` submit a registry type by name, journaling one typed row and one history step like the named tools. Host only: no `guest_` tool wraps them. Types with a `generic_refusal` in the registry refuse it: `SetAgentReview`, `SetFeedShow`, `InsertSegment`, `UpdateSegment`, `PrecorrectTranscript`, `RunPipeline`, `OpenNetworkViewer`, `ApplySpeakerPlan`, `SplitSpeakers`, `SetActiveReviewVersion`, `ClearReviewApproval`, `AssignRecordTrack`, `WriteFeed`, `ExportTranscript`, `ExportSocialClips`, `ExportAudio`, `ExportPart`, `ExportVideo` and `TransferOriginals`.

**MCP mutations journal.** A host MCP tool that edits the timeline submits a catalog document command instead of calling `EditService` directly, so the edit is one history step and reaches an open Studio tab (`tests/test_mcp_mutation_path.py` fails a new direct mutation). `track_add` (`podcast episode add-track`), `track_set_media_tool` and `export_social_clips_tool` journal a `SystemMutation`; the first two probe external audio before copying into `raw/` and remove the copy if the commit fails. Studio's external media ingest is one atomic `ImportMediaBatch` command (Editor links too), and retries or crash recovery never add duplicate tracks or history steps.

Contracts of the agent-facing edit tools (per-payload detail is in [Document command types](#document-command-types)):

- `apply_edits` / `podcast apply-edits`, `apply_edit_plan_tool`, `shorten_gaps_tool`, `strip_silence_tool` and `propose_edits` are **not guest tools** (an Editor link runs the same commands through the document route or `guest_submit_document_command`; Commenters and Viewers get `share_capability_required`). An agent may call them: at `agent_review` `required` (`podcast episode set-agent-review` changes it) `apply_edit_plan_tool` queues native pending items and the others answer `pending_host_approval`.
- A journal failure after a saved `apply_edits` or `apply_edit_plan_tool` raises to the caller, and the next submit reconciles the saved command. **Read the pending edits and history before retrying a plan**: a second call is not recognised as a retry, so it stages (and, for an `applied` entry, cuts) again.
- `strip_silence_tool`, `shorten_gaps_tool` and `propose_edits` plan under the project lock and the journal's write lock, so a long decode or DSP run can give a second writer `project_busy`. `strip_silence_tool` and `propose_edits` have no `command_id`, so a repeated call journals another row.
- `podcast edit suppress-low-audibility` and `suppress-bleed` (apply) submit `SuppressLowAudibility` / `SuppressBleed` as `client_id="cli:host"`; previews journal nothing. A word item needs `track_id` and `word_index` (`source_id` optional; extra keys are ignored); `word_index` accepts `"1"`, `1.0` and `true` as 1 and refuses fractional or negative values, and the ids must be strings. A malformed payload is `invalid_payload` naming the field path, never the value; over HTTP or guest MCP it is a 422 (`invalid_request` / `invalid_arguments`). Raw `DocumentSyncService.submit` does not validate it (409 `document_conflict`).

**Pipeline runs run after approval.** For an agent at `agent_review` `required`, `pipeline_run` and `transcribe_track` submit `RunPipeline`. Approving in Studio starts a `pipeline` job (reply: the item under `held`, code `running`), which checks the run and approves the item under one project lock and then runs the listed steps, credited to the agent. A failure before the item settles leaves it pending with the reason; after it, the job snapshot (`item_id`, `error_code`) is the record. The card lists the steps left out and every non-default setting. Without a Studio job manager the item stays with `approval_needs_studio` ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-while-review-is-on)).

**Storage transfers run after approval.** Approving `TransferOriginals` starts a `storage_sync` (copy) or `storage_restore` (fetch) job; a second approval joins the live job. The job checks profile and bucket under the project lock before transferring; a copy refuses while the recording room is in use. A copy approval waits at most two seconds for its turn to stop the automatic copy, then up to ten more for a running one to stop, else the item stays pending with `job_slot_busy`. Failures before and after settling behave as for pipeline runs; `pipeline_get_config_tool` lists the record under `held_runs`, and without a Studio job manager it is `approval_needs_studio`.

**Audio edits journal once.** `debleed_tracks_tool` and `set_track_debleed_tool` submit `DebleedTracks` and `SetTrackDebleed` (held for an agent at `required`, applied and credited to it at `off`), one History step and one typed row. The DSP runs before any lock and writes a plan; the handler only applies it. With no plan for the live audio and transcript it refuses with `debleed_stale`, so call `debleed_tracks_tool` (which prepares first) rather than a raw submit.

- Approving in Studio does not wait for the DSP: it starts a `debleed` job (`Remove bleed`, or `Turn off bleed removal`), replies with the item under `held` / `running`, and the item stays pending until the job lands. An `ok` result carries `history_head_id` and `debleed_tracks`.
- The job takes the one pipeline slot: a second click on the same item joins it (after Stop it gets `job_slot_busy` until the job ends) and another de-bleed approved meanwhile stays pending with `job_slot_busy`.
- A stale plan caused only by bleed flags nobody locked (a mix refresh, a reconcile, a suppress command without a word list) is prepared once more. A second stale run, or a change a person made to what the de-bleed reads, fails the job with `debleed_stale` and leaves the item pending.
- Stop cancels the job and leaves the item pending until the commit starts; a started commit finishes and the job ends `ok`. Before committing it rechecks for a Stop, a reject, a newer host `SetTrackDebleed` (`pending_edit_changed`) and whether anything would still change (`replay_not_applied`). Rejecting the item ends the job; a Studio restart drops it. Other items approved in the same click stay applied.
- Without a Studio job manager (a CLI approval) the approval runs inline: it releases the locks to prepare each de-bleed. If what a later replay reads has changed by the time it takes them again (project, settings, context and glossary files, speaker profiles, named snapshots, pending items and the comments the batch names; not ordinary new comments, review versions or render state), every item not yet replayed stays pending with `pending_edit_changed` (`approval_files_unreadable` if the word list or a speaker profile cannot be read).
- The plan is keyed on which tracks are processed and their recordings, their timeline offsets, the settings and, once reconciled, word timings, suppressed and ignored flags and room-tone beds. An edit that changes none of those (a clip split, a corrected word) leaves it usable. A re-enabled track with no rendered stem only has its switch turned on; the next run de-bleeds it.
- With de-bleed off in the settings or fewer than two live tracks there is nothing to run: a direct call reports every track `skipped` (a direct `SetTrackDebleed` still sets the switch). An approved held `DebleedTracks`, or an enable of a track that has a stem and is already on, stays pending with `replay_not_applied`; a held disable, and an enable of a bypassed track or one with no stem, still apply.
- A commit waits about 30 s for a held render lock, then fails with `project_busy`; approving again finishes the rest.

The host CLI `podcast edit debleed` and `set-debleed` call the service and journal one row per applying call (`run_audio_edit`); other ops are refused with `unsupported_audio_edit_op`.

**Process boundary:** host MCP (`http://127.0.0.1:8765/mcp`) and GUI routes run in-process and fan out at once. Stdio `podcast-mcp` hands each tool call that takes `project_path` (or uses `PODCAST_MCP_PROJECT`) to the Studio serving it ([gui-integration.md](gui-integration.md)), so it fans out the same way. It runs in its own process only with no Studio serving the project or `PODCAST_NO_STUDIO_HANDOFF=1`; a Studio that serves the project but has no `/mcp` (non-loopback bind), is bound to `127.0.0.2` or a LAN address, or fails before the call is sent stops the call with an error and nothing runs. The `podcast session` / `podcast play` CLIs, `podcast record land` / `discard-take` and that fallback are separate processes: they journal to the shared stores, and the [cross-process watcher](#cross-process-bridge-695) pushes those rows to open tabs within about `CROSS_PROCESS_POLL_S` (0.5 s) while a socket is open. The 30 s sanity poll and focus check cover a write that advances no journal seq and a watcher read error.

### CLI edit journal ownership

`podcast edit` commands and the top-level `propose-edits` / `apply-edits` aliases mutate through the typed document dispatcher. Previews and `--dry-run` paths write and journal nothing. `debleed` and `set-debleed` keep `run_audio_edit` (one `ExternalMutate` per applying call); an agent at `required` submits the typed command instead.

The table covers all registered `podcast edit` commands. `Typed` submits that document command; `Audio job` means `run_audio_edit`; read and artifact operations write no document row.

| CLI edit command | Journal owner | Contract |
| --- | --- | --- |
| `inspect-clip-bleed` | None | Read or analysis only. |
| `restore-clip-bleed` | Typed `RestoreClipBleed` | One command row. |
| `applied` | None | Read or analysis only. |
| `restore-edit` | Typed `RestoreAppliedEdit` | One command row. A `--dry-run`, and a Restore that plans to a conflict, journal nothing. |
| `search` | None | Read or analysis only. |
| `cut-range` | Typed `StageTimeRangeCut` | An agent's cut applies at once at `off` (the default) and is held at `required`; the CLI command suggests unless `--no-review`. The MCP tool replies `status` (`pending_host_approval` or `applied`) and `edit_ids`. |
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

Host document/session sockets and the guest `/daw/ws` socket lease a per-workspace watcher before their hello snapshot, so a foreign write lands in the snapshot or is published by the watcher. It polls `sync.db` and `document.db` `server_seq` only while a socket holds a lease (never creating either), and the app shutdown stops all of them. The live-recording socket holds none: only the GUI process writes record state, and `podcast record land` writes through the session journal. The watcher publishes every row this process did not publish, and retries a failed publish for up to 3 ticks before leaving the rows to the sanity poll.

Foreign rows within one tick collapse into one `Applied` at the head `server_seq` with `prev_seq=head-1`, carrying the session fields changed since the last tick (only the head's for `after=None`). Its `command` is the newest unpublished agent-authored row, else the newest unpublished row, and the snapshot's `last_command_id` / `last_client_id` / `last_role` / `origin` name it, so an agent's play still applies when a viewer row is the head. The document head always carries a SHELL snapshot. Only session and document planes are bridged: record, cross-process presence and a project save that advances no journal seq stay covered by the sanity poll. A client that missed a foreign viewer-only command before an in-process event sees the `prev_seq` gap and requests the full state.

**DAW first Snapshot:** apply agent transport (seek/region/mode) **before** recording `last_command_id` as applied, or dedupe skips an in-flight agent play when a tab connects mid-command.

## Planes

1. **Transport / presence** (this doc): playhead, region, mode, who is connected.
2. **Document** (typed commands): the same submit, log and echo shape in a **separate** log, `artifacts/session/document.db`, dispatched by the handler registry into the existing services. Do not mix playhead heartbeats into document ops.

### Client apply model (GUI)

Host and guest clients parse frames on receipt and reject a stale socket lifetime before applying clock or identity data. Host frames require a known plane. Clock samples and own `ViewerState` echo deadlines run at receipt; state changes drain once per animation frame (a timer while hidden) into one store commit. Full rosters may coalesce; durable updates and `PresenceDelta`s keep arrival order. A recording snapshot commits before the next signal job, so SDP and ICE see the current room and participant generations. Retired callbacks do nothing. Own HTTP results flush earlier socket work before entering the document authority.

### Document plane API

| Endpoint | Purpose |
|----------|---------|
| `GET /api/document/comments` | Document snapshot (`server_seq`, `comments`, `history` groups) |
| `POST /api/document/command` | Typed commands (table below) |
| `WS /api/host/ws` document plane | Initial shell `Snapshot`, then host-safe `Applied` frames. Document ingress is ignored. Authorization is checked on connect, every 30 seconds and at most every 5 seconds on inbound frames. Revocation closes all planes with `4403`; failed pumps close with `1011` |

Snapshots carry two opaque history ids: `head_id` (the current entry for Undo / Redo) and `edit_head_id` (the current edit, skipping steps that change nothing exported, such as preview renders and sign-offs).

### Exact-source timing commands

`SetTranscriptWordTiming` (host and Editors) targets the exact stored transcript key and word ordinal; for a word run an optional inclusive `end_word_index` moves the first word's start and the last word's end. A context token guards the word sequence and recording dependencies, and a stale one is `DocumentConflictError`. Its `TRANSCRIPT_AUDIO` projection carries words, tracks, clip rows and render status.

`UpdatePendingEdit` requires an `expected` baseline (`track_id`, `type`, `timebase`, `start`, `end`), checked against the current unapplied decision before history. A missing, applied or changed target is HTTP 409 with nothing changed; offline replay keeps the baseline and reports it in **Needs attention**. A call without `expected` is an invalid payload for hosts, guests and agents alike.

### Captured clip fade commands

`SetClipFade.expected` is required: `fade_in_ms`, `fade_out_ms` (nonnegative integers), `fade_in_curve`, `fade_out_curve` (`linear`, `equal_power`, `s`; a left-out curve means `linear`), captured from saved values when drafting starts. All are compared before history; a changed or missing clip is HTTP 409 with `X-Sharecut-Error-Code: clip_fade_changed` and nothing changes. Offline queues replay the original baseline and identity; a refused replay goes to **Needs attention**, and an already accepted identity returns its acceptance without checking the baseline. The refusal triggers a reload of the project so both live and replayed commands see the current fades; the rejected payload is never repaired or resent. The local host MCP `set_clip_fade_tool` sets both fades without a baseline.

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

A refused offline command keeps the server's error `code` beside its reason. A guest's queued `EditSelectedRange` cut refused with `range_changed` reads "Your cut at 12:04 overlaps a newer edit"; any other refusal is a generic **Needs attention** row. That row's buttons look the conflict up by command id when pressed:

- **Hear** plays the current timeline over the cut's seconds (2 s pad), which is not the old audio; disabled with its reason without play capability.
- **Suggest again here** builds a new exact-range cut from the guest's current document over the same seconds and tracks and submits it the ordinary way (a Commenter or offline Editor proposes; an online Editor applies). The old command is never re-sent, and the same seconds may now be other audio. If no target can be built the row stays with a plain announcement.
- **Drop it** dismisses only that conflict (persisted across reloads; a double press acts once).

After a row is removed focus moves to the next row's first button, else the previous row's, else the group, else the queue's progress line.

### Command identity and retries

An explicit `client_seq` (>= 1) plus `client_id` names one edit.

- **Retry:** the same `command_id`, or the same `type` and normalized `payload`, returns the journaled row with `idempotent: true` and applies nothing.
- **Conflict:** a different edit on a used `(client_id, client_seq)`, or a reused `command_id` with a different edit, is `DocumentSequenceConflictError`: HTTP 409 with `detail.conflict`; send the new edit with a new sequence. A command whose target no longer exists is also a 409 `DocumentConflictError`, decided by the code (`names_missing_target` in `errors.py`: `*_not_found`, `track_has_no_media`, `crop_changed`, `times_cut` and the like, or a stale-target code such as `history_stale`), never the message. A bad position or value the sender chose (`no_clip_at_time`, `word_index_out_of_range`) stays a plain bad request, and project-data inconsistencies avoid the `_not_found` suffix (`clip_source_missing`). The host GUI exposes `X-Sharecut-Error-Code` and `Retry-After` through CORS.
- **Scope:** a `command_id` retry matches only the same `client_id`. **Command ids must be unguessable** (uuid4 hex).
- **Server-assigned:** omit `client_seq` and the server assigns a negative one from -1 per client (host MCP/CLI and remote MCP guests do this). An explicit 0 or less is HTTP 422.
- **Offline queue:** replays keep their `command_id` and `client_seq`.
- **External-change guard:** an envelope may carry `expected_file: {mtime_ns, size}` (strict non-negative integers; extra keys and booleans refused). After crash recovery and the idempotency check (so an applied retry with a stale stamp still answers `idempotent: true`), a mismatch is HTTP 409, `X-Sharecut-Error-Code: client_outdated` and `detail.code = "client_outdated"`, before anything is written; a file that moved only through render-metadata saves this process made is accepted. `mtime_ns` also matches as its float64 round-trip (it exceeds 2^53), so browsers do not loop on false `client_outdated`. Studio attaches it fresh at send time; on `client_outdated` it keeps the queued commands and drafts, reloads the project and retries once, and a second refusal leaves the command queued.
- **Times sent late (`times_head_id`):** a command naming seconds of the show may name the History step (`history.head_id`) they were read at; later edits move the times as they moved what plays there. Studio sends it with `SplitAtTime`, `DuplicateSegment`, `MoveSegment`, `PasteSegment`, `FillRoomTone`, `SetEnvelope`, the chapter commands, `AddSocialClip` and `UpdateSocialClip` (omitted while its own ripple trim is still queued). The journal keeps the payload as sent. A part cut meanwhile is `times_cut` (a single time in it goes to the cut); an unknown step is `times_unknown`. Music and effects stay put, so times for those tracks alone do not move. After the show moved, `SetEnvelope` saves its curve as the edits would have left it, and is refused if the track's volume was changed otherwise. `MoveClips`, `AddComment`, `AddReply`, overlays and pinned shots have their own rules (table below).
- **Crash recovery:** the commit that applies a command also saves it as `document_sync.last_command` on the project. Before the retry check, `submit` journals that record first if the journal still stands at its `base_server_seq` and lacks its `command_id`, keeping its `client_id`, `role` and `causation_id`, with `payload.result: null` (except `PrecorrectTranscript`, whose report reference is rebuilt); no `Applied` is published. Only the last command is kept, so a reset or deleted `document.db` never journals a stale record (a warning is logged). Recovery assumes the atomic `os.replace` of the project JSON, so a killed process is covered; there is no fsync, so **power loss right after a commit is outside the guarantee** (`test_document_submit_crash_recovery.py` kills a submit at each step; power loss is not fault-injected).
- **History head:** a host or guest reply carries `history_head_id`, the entry the command left at the head, or null when history did not move (an idempotent retry omits it). The GUI toast binds Undo to it ([history.md § Guarded undo and redo](history.md#guarded-undo-and-redo-expected-head)). `history_stale` and `agent_review_changed` come as `X-Sharecut-Error-Code` on a 409; the latter means the setting changed twice while the gate read it, so nothing ran and the same command may be resent.
- **Busy:** another process holding the project lock past 30 s, or a busy `document.db`, is 503 with `X-Sharecut-Error-Code: project_busy` (host and guest routes): retry the same command. Every `document.db` writer takes the project lock first. Undo/redo with `rerender` takes the render lock before that, waits up to 30 s for it and fails `project_busy` before anything is saved. `Applied` is published before the `document.db` COMMIT, safe only because the project commit saved `last_command` first: **keep the project commit ahead of the publish, and the publish non-blocking**. CLI, MCP and guest remote MCP report busy their own way ([architecture.md § Staleness](architecture.md#staleness)).
- **Migration:** legacy rows are compared without their stored `result`.

`SplitAtTime` replies expose `split_outcome` when the journal holds usable facts: `kind` (`split` or `suggested`), `times` (committed applied or proposed boundaries, in execution order; applied multi-edge results omit boundaries where no clip split) and, when applied, `pieces` (`{track_id, clip_id}`, all of them), which Studio selects once the document shows them unless a newer Split, a local selection change or a newly opened document intervened. A recovered row has no `split_outcome` (Studio keeps the selection and says the result is unavailable), and a `queued: true` acknowledgement has none either. Retries derive it from the stored result. Negative or non-finite split times are refused.

`ApproveEdits` and `RejectEdits` replies carry `review_result` (host and guest): `{count, held, approved_ids?, dropped_chapter_titles?}`, where `held` lists cuts an Approve left pending as `{id, label, reason}` and `approved_ids` appears when a held report was asked for (`hold_blocked` or `skip_unsure`) and on every approval of a held command. A guest's row is worded plainly and has no hold code; the host's has `code`. A reply that asks to confirm cutting other speech has no `review_result`.

**Held agent commands.** When the gate says `HOLD`, the command is rewritten to the host-only `ProposeCommand` (same ids, author `agent:<slug>`): one `propose command` history step adds a `command` pending decision. **Only the gate writes `ProposeCommand`**; a submit naming it is `actor_not_permitted` on every surface. What could never be approved is refused at once. The surface answers `{status: "pending_host_approval", proposal_ids, summary, message}` (the wire reply has `outcome: "held"` and `proposal_ids`), and the CLI prints `Held for host review:` and exits 0. A retried hold, or the same author, type, payload and part of the show on a new `command_id`, returns the existing item (the latter with `unchanged: true`). A `dry_run` or planned conflict is answered before the rewrite. `UpdatePendingEdit` on a held item is `held_command_not_editable`; `RejectEdits` removes it.

A host person's `ApproveEdits` replays each held command once as a top-level submit (`command_id` `<approve command_id>:<item id>`), as the approver under the proposer's history author, before journaling the outer row; a retry or a crash recovery skips settled items. Rules for what the replay means:

- Seconds and word indexes refer to the show and transcript at the proposal's `base_head_id`; edits made since (including items approved earlier in the same click) are applied to them. A stretch must still play some of what it played then and nothing else (room tone aside; `UnpinShots` and `UpdateSocialClip` only need some of it left), else `held_times_changed`. Words are found by their time in the recording (re-aligned words count within 0.1 s); joined, split, cut or differently-worded (for a text command) words are `held_times_changed`.
- A command that would replace or remove what a person or guest wrote since stays pending the same way. `RippleDeleteText` and `MoveByText` are approved for the second shown on the card only.
- A failure, a type no longer held for `host_agent` (`command_not_held`), or a replay that changed nothing (`replay_not_applied`) leaves the item pending and reports it in `held` with a code (`replay_failed` if the error has none). A de-bleed that cannot be prepared uses its error code (`debleed_failed` if none); see **Audio edits journal once** for `pending_edit_changed`.
- A held `ExportSocialClips` starts an `export` job in Studio (from the CLI the approval prepares the mix off the project lock first). A change meanwhile is `pending_edit_changed`, a failed mix `mix_failed`, a missing clip or filename clash `social_clip_not_found` / `export_names_changed`.
- A held de-bleed with a Studio job manager is approved later by its job (`command_id` `<approve command_id>:<item id>:run:<item id>`, `:rerun:` on the second try, `causation_id` the host's click).
- An approve whose `approved_ids` is empty is audited `unchanged`.

**A guest never sees or decides an agent item**, held or native: guest projections drop pending rows of type `command` or authored `agent:<slug>`, and a guest `ApproveEdits`, `RejectEdits`, `UpdatePendingEdit` or `ApplySuggestedActions` naming one is refused whole with `host_decides_agent_proposals` (an id-less guest apply skips them). The guest event stream reports `ProposeCommand` as `ExternalMutate`.

### Document command types

Every command type has one `CommandSpec` in `services/document_sync/registry.py`: payload model, handler, optional read-only dry-run preview, least guest role, projection family, a decision for each of the GUI, MCP and CLI surfaces, an agent rule (`Allow`, `AllowOwn`, `Propose`, `Hold`, `HoldIf` or `Refuse`) and a `describe` summary for the host. A type without an entry, or whose payload differs from `payloads.PAYLOAD_MODELS`, fails at import. Published JSON Schema: [`schemas/document-commands.schema.json`](../schemas/document-commands.schema.json) (`make schema-export`; CI `make generated-check`). Human-readable catalog: [https://docs.sharecut.studio/#/document-commands](https://docs.sharecut.studio/#/document-commands) (source pack: [`docs-site/`](../docs-site/README.md)). Host/guest HTTP, host MCP and remote MCP validate against the same models before submit.

#### Contract source of truth (automated)

| Layer | Where it lives | How it stays in sync |
|-------|----------------|----------------------|
| Code models | `services/document_sync/payloads_*.py`, `proposal_payloads.py` (union in `payloads.py`) | Edit here first |
| Command registry | `services/document_sync/registry.py` | Import fails on disagreement; `tests/test_command_registry.py` pins payload, handler, guest role and agent rule |
| Actor policy | `models/agent_policy.py`, `services/document_sync/actor_policy.py`, `contracts/actor-policy.json` (generated) | `make schema-export` / `make generated-check`; `tests/test_actor_policy_matrix.py` drives host and guest columns through the real `submit` and pins outcomes (`PODCAST_UPDATE_GOLDEN=1` regenerates); `tests/test_agent_flip.py` and `tests/test_agent_review_policy.py` cover the agent column |
| Checked-in schema and docs catalog | `schemas/document-commands.schema.json`, `docs-site/pages/document-commands.md`, `docs-site/schemas/` | `make schema-export`; stale fails `make generated-check` / pre-commit / `make ci` |
| Live OpenAPI | Host GUI `GET /openapi.json`; disable with `PODCAST_GUI_OPENAPI=0` | `tests/test_document_command_boundary.py` checks the command set matches the schema |
| Guest OpenAPI artifact | `docs-site/schemas/guest-share.openapi.json` | Static export only, **not** served as Swagger on the relay |
| Guest MCP `inputSchema` | `guest_submit_document_command` | One object derived from the same schema: `type` enum, `payload` `anyOf`, shared envelope fields |
| Human docs | This table and [host-online-relay.md](host-online-relay.md) | Update when adding a type or changing caps; do not repeat every field here |
| Boundary tests | `tests/test_document_command_boundary.py` | Invalid payload fails on host HTTP (422), guest HTTP (422), host MCP (`ValidationError`), guest MCP (`-32602`) |

Do **not** expose Swagger on the public relay. Host OpenAPI is on by default; set `PODCAST_GUI_OPENAPI=0` for any non-loopback bind.

**Actor policy.** One verdict per command and actor class. A guest's follows the share's capabilities (comments check their own capability, everything else the review role); the agent column never changes the host or guest columns. The agent column depends on `meta.agent_review` (default `off`), which only the host person changes (`SetAgentReview`: the Studio Settings switch or `podcast episode set-agent-review --mode off|required`; the host view carries `meta.agent_review_changed {at, actor_kind, surface}`). At `off` most held and proposed commands apply as the agent's own History step; a command whose effect Undo cannot bring back (`CommandSpec.loses`, such as `OpenNetworkViewer`) still holds. A scoped, unexpired host approval in `sync.db` is also honoured (rechecked under the project lock).

- `EditSelectedRange` is always a proposal for an agent.
- `ApproveEdits`, `UpdatePendingEdit`, `UndoHistory`, `RedoHistory`, `RestoreAppliedEdit`, `RestoreClipBleed`, `RenameSnapshot`, `DeleteSnapshot`, `RejectEdits`, `UpdateComment`, `DeleteComment`, `UpdateSocialClip`, `UpdateSocialClipDetails`, `RejectSocialClips` and `DeleteSocialClip` are allowed to an agent at `off` only on its own work (`RejectEdits`, `UpdateComment` and `DeleteComment` also at `required`; the social clip commands only on clips not yet approved): a plain pending item it queued while the setting was `off`, its own pending item, the head step it wrote or undid, an edit it applied, a snapshot it saved. A guest sees no `queued_under` or `applied_by`.
- The `Stage*Cut` commands, `ApplyEditPlan`, `ProposeChapter`, `ProposeEnvelope` and `ProposeDucking` apply at `off` in the step that stages them, unless the agent sends `review_required: true`. **An agent never leaves an item that is neither applied nor in the Review Queue**: a cut the acoustic check holds, or a plan entry that asks for review or says `applied: false`, stays queued, and the reply says `status` with `edit_ids`. An `http` agent that omits `review_required` reads as `true`, so it must send `false` to apply.
- An agent's `override_audio_checks` is refused unless the command is held. At `required`, a command that replaces candidates or closes another person's request is never allowed outright. At `off`, `ProposeTighten`, `ProposeSocialClips` and `ResolveComment` apply, credited and undoable.
- When the host approves a command held at `required`, the step is the agent's edit, so at `off` the agent may undo it and the host may redo it.

The table is not exhaustive (track, effect, snapshot, staged-cut and pipeline types, among others, have no row) and rows omit some optional fields; the schema and catalog above are complete.

| Type | Service | Payload |
|------|---------|---------|
| `AddComment`, `UpdateComment`, `ResolveComment`, `DeleteComment`, `AddReply`, `SetActionDone`, `AddAction` | `CommentService` | Comment fields; `AddComment` and `AddReply` take an optional `times_head_id`, the step of History their times were read at ([timeline-comments.md](timeline-comments.md)) |
| `UndoHistory`, `RedoHistory` | `HistoryService` | optional `rerender`; required `expected_head_id`, the history head the client saw (`root` before any entry; refused as invalid when missing, 409 `history_stale` unless it is still the head, though Undo looks past the app's own steps recorded since; [history.md § Guarded undo and redo](history.md#guarded-undo-and-redo-expected-head)) |
| `ApproveEdits`, `RejectEdits` | `EditService` | `ids: string[]`; for `ApproveEdits` only, `hold_blocked` reports held cuts instead of refusing the batch; `skip_unsure` (bulk guard, forced on for a guest's multi-edit approve) leaves cuts covering an unsure word pending with `unsure_word` ([gui-integration.md § Unsure words](gui-integration.md#unsure-words)); trusted interactive context, or `override_audio_checks`, overrides the acoustic holds but not the unsure hold |
| `UpdatePendingEdit` | `EditService.update_pending` | `id`, `start`, `end`, `snap?`, `track_ids?`, `override_audio_checks?`, `expected` (required) |
| `RestoreAppliedEdit` | `EditService.revert_applied` | `ids` (applied-edit log ids), `dry_run`. Replies `{status: restored\|planned\|conflict, conflicts, summary}`; one History step; dry runs and conflicts write nothing. A later cut on top returns `blocked_by`; a record with no inverse returns `local_restore_requires_history` (use guarded `UndoHistory`). A retry returns the stored result. Conflicts are also in `restore_conflicts`; guests get plain wording, including for `overlapped_by_unrestorable_mute` |
| `SetClipFade` | `TimelineService.set_clip_fade` | `clip_id`, `fade_in_ms`, `fade_out_ms`, optional `fade_in_curve` / `fade_out_curve` (`linear`, `equal_power`, `s`; left out keeps the clip's curve), `expected: {fade_in_ms, fade_out_ms, fade_in_curve?, fade_out_curve?}` |
| `SetClipsFade` | `TimelineService.set_clips_fade` | `fades: [{clip_id, fade_in_ms, fade_out_ms, fade_in_curve?, fade_out_curve?, expected}]`, one history entry; any stale `expected` (lengths or curves) returns `clip_fade_changed` for all |
| `SetJoinFadeLimit` | `TimelineService.set_join_fade_limit` | `ms` (0 to 200, or null for the app default): longest automatic join fade (the view's `join_fade_limit_ms`); no stem goes stale |
| `SetClipGain` | `TimelineService.set_clip_gain` | `clip_id`, `gain_db` (`-60..+12` dB), `expected: {gain_db}`; a stale `expected` returns `clip_gain_changed` |
| `SetClipsGain` | `TimelineService.set_clips_gain` | `gains: [{clip_id, gain_db, expected}]` absolute per-clip targets, each within `-60..+12` dB or refused, one history entry; any stale `expected` returns `clip_gain_changed` for all |
| `SetClipAutoReduction` | `TimelineService.set_clip_auto_reduction` | `clip_id`, `auto_reduction` (`boolean`), `expected: {auto_reduction}` (sent by the Clip inspector **Auto reduction** toggle, MCP, and CLI); a stale `expected` returns `clip_auto_reduction_changed` (HTTP 409) without mutating project, history, or journal. Refreshes the CLIPS slice and renders/proxies raw source audio while `false` |
| `TrimClipEdge` | `TimelineService.trim_clip_edge` | `clip_id`, `edge`, `source_sec`, `mode` (`ripple` \| `gap`), required `expected_token` from a boundary context for that mode (409 `boundary_changed` once stale), `override_audio_checks?`; a timing correction that stops the edge short adds `step_stop` to the reply |
| `RollClipJoin` | `TimelineService.roll_clip_join` | `left_clip_id`, `right_clip_id`, `delta_sec`, required `expected_token` (409 `boundary_changed` once stale). Clips must abut, else HTTP 400 `roll_needs_abutting_clips` (checked before the token); same optional `step_stop` |
| `SetJoinMode` | `TimelineService.set_join_mode` | `clip_id`, `join_in_mode` (`fade` \| `crossfade` \| `cut`) — mode only (fades untouched); the result adds the `join_*` render fields (`join_crossfade_blocked`) |
| `SetClipJoin` | `TimelineService.set_clip_join` | `left_clip_id`, `right_clip_id`, `mode` (`fade` \| `crossfade` \| `cut`), `length_ms?` (sets mode and both fades in one undo step; the GUI uses this) |
| `ApplyFadeRecommendations` | `AnalysisService.apply_fade_recommendations_for_track` | `track_id?` (null = all tracks) |
| `SetEffectBypass` | `AnalysisService.set_effect_bypass` | `track_id`, `effect_index`, `bypass`, optional `effect` / `effect_params` (`effect_changed` if it is no longer that effect) |
| `ChangeEffect` | `AnalysisService.change_effect` | `track_id`, `effect_index`, `effect` / `effect_params` (as listed when picked; `effect_changed` if it is no longer that effect), `params?` (only the settings to change; null = default), `to_index?` (new place) |
| `RemoveEffect` | `AnalysisService.remove_effect` | `track_id`, `effect?`, `effect_index?`, `effect_params?` (a name alone must fit one effect, else `effect_ambiguous`; an index with a name or settings it no longer has is found again as for `SetEffectBypass`, or refused with `effect_changed`; neither name nor index removes all). The result has `removed` and `removed_effects` (`effect_index`, `effect` of each) |
| `SetTrackFader` | `EpisodeService.set_track_volume` | `track_id`, `fader_db` (−60 to +12; saved volume on top of staging `gain_db`) |
| `SetTrackMute` | `EpisodeService.set_track_mute` | `track_id`, `muted` (saved mix mute), `track_ids` (more tracks, in the same undo step) |
| `ReplaceTranscriptMatches` | `TranscriptService.replace_transcript_matches` | `search`, `replacement`, `match_case`, `preview_token`, optional `only` (0-based preview match; out of range is `replacement_match_out_of_range`) (host and Editors; full source-keyed preview, one history action) |
| `ApplyTranscriptCleanup` | `TranscriptService.apply_transcript_cleanup` | `track_id`, `words?` (`word_index`, `text`), `phrases?` (`start_word_index`, `end_word_index`, `text`) — one undo step; reply `{track_id, applied}` |
| `VerifyTranscript` | `TranscriptService.verify_transcript` | `track_id`, `corrections[]` (`word_index`, `text`) — reply `{verified}` |
| `CorrectTranscriptWord` | `TranscriptService.correct_word` | `track_id`, `source_id?`, `word_index`, `text`, `expected_text?` |
| `CorrectTranscriptPhrase` | `TranscriptService.correct_phrase` | `track_id`, `source_id?`, `start_word_index`, `end_word_index`, `text`, `expected_text?` |
| `SetTranscriptWordTiming` | `TranscriptService.set_word_timing` | `target`, `expected_token`, `start`, `end` (source clock; host and Editors) |
| `ApplySpeakerPlan` | `handlers/speaker_plans` | `kind` (`gate` or `attribute`), `plan_digest`, `counts`. Host only, refused from generic submit; held at `required`, applied at `off`. Submitted by `speaker_gate_track_tool`, `speaker_attribute_tool` and agent `speaker gate-track` / `attribute --apply` after planning outside the locks; `speaker_plan_mismatch` / `speaker_plan_stale`; one History step; the plan is kept a day |
| `SplitSpeakers` | `handlers/speaker_plans` | `track_id`, `plan_digest`, `counts`, lane `names`, `crosstalk_mode`, `room_tone_fill`. Host only (`speaker_split_tool`, agent `speaker split --apply`), refused from generic submit; held at `required`, applied at `off`; same codes; one History step |
| `MoveLaneSpan` | `handlers/speaker_plans` | `from_lane`, `to_lane`, `source_start`, `source_end` (source clock). Host only (`speaker_move_lane_span_tool`, agent `speaker move-lane-span`); held at `required` and worked out again at approval; one History step that changes who says the span and nothing one hears |
| `MergeSpeakerLane` | `handlers/speaker_plans` | `from_lane` (goes away), `to_lane`. Host only (`speaker_merge_lane_tool`, `speaker merge-lane`, a Source card's **Merge {speaker} into {speaker}**); held for an agent at `required` and worked out again at approval; one History step. Refused with nothing changed when the lanes play different audio at one time, only one of them is muted, or they play different files |
| `LabelSpeakerWindow` | `handlers/speaker.label_speaker_window` (`engines/speaker_id.label_window` in one `ws.mutate`) | `track_id`, `start_sec`, `end_sec` (source clock; host only) |
| `SetTranscriptWordSuppressed` | `TranscriptService.set_word_suppressed` | `track_id`, `source_id?`, `word_index`, `suppressed`, `expected_text?` — returns `WordSuppressedResult` |
| `SetTranscriptWordAutomatic` | `TranscriptService.set_word_automatic` | `track_id`, `source_id?`, `word_index`, `expected_text?` — clears `audibility_locked` only; `suppressed` waits for the next reconcile pass; returns `WordAutomaticResult` |
| `SetTranscriptWordsIgnored` | `TranscriptService.set_words_ignored` | `track_id`, `source_id?`, `start_word_index`, `end_word_index` (`ge=0`), `ignored`, `expected_text?` — text-and-audio hide: words stay in the transcript, only their audio is muted at render; an Editor link may run it; returns `WordsIgnoredResult` |
| `SetEnvelope` | `PipelineService.set_envelope` | `track_id`, `points: [{time, value, id?}]`, required `expected_points: [{time, value, id}]` (unique ids; at most 10 000 each). Only the track's volume envelope is compared and replaced (`pan` untouched). A stale baseline is a 409. **Floats compare exactly: echo the server's points verbatim.** Host MCP `set_envelope` proposes (see `ProposeEnvelope`) |
| `ProposeEnvelope` | `EditService.propose_envelope` | `track_id`, `points`, optional `expected_points`, `reason?`. Queues a pending `set_envelope`; Commenter and Editor may propose, Viewer not; conflict on a missing track or stale points. Host MCP `set_envelope` submits this (no `review_required` parameter; only generic submit can send one) |
| `ApplyDucking` | `PipelineService.set_envelopes` | `track_ids?`, `dialogue_track_ids?`, `depth_db?` (-40 to 0), `attack_sec`, `hold_sec`, `release_sec`, `min_gap_sec`, `min_speech_sec`, `dry_run`, `include_points?` (`false` omits `speech_regions` and `envelope` from dry-run tracks, same `plan_token`), `expected_plan_token?` (conflict if the plan changed). Host only; one history step. `apply_ducking_tool` submits this only when `dry_run=true`; see [envelopes.md § Ducking](envelopes.md#ducking) |
| `ProposeDucking` | `EditService.propose_ducking` | Ducking config fields, optional `expected_points`, `reason?`. Queues a pending `apply_ducking`; Commenter and Editor may propose. `apply_ducking_tool` submits this unless `dry_run=true` |
| `AddChapter` | `TimelineService.add_chapter` | `time`, `title`. Refuses `chapter_title_required` and `chapter_time_taken` (another chapter in that printed second). Host MCP `add_chapter_tool` proposes (see `ProposeChapter`) |
| `ProposeChapter` | `EditService.propose_chapter` | `time`, `title`, `end?`, `url?`, `reason?`. Queues a pending `add_chapter`; Commenter and Editor may propose. `add_chapter_tool` submits this (no `review_required` parameter). Same refusals; checked again at approve |
| `UpdateChapter` | `TimelineService.update_chapter` | `old_time`, `old_title`, `time`, `title`; keeps `image_url`. Refuses blanking a titled chapter and a retime into an occupied second. `update_chapter_tool` and `podcast edit update-chapter` submit it |
| `DeleteChapter` | `TimelineService.delete_chapter` | `time`, `title` (never refused by the chapter rules; neither are undo and redo) |
| `SetFeedField` | `FeedService.set_field` | `key` (a `podcast feed fields` key), `value`, `by` (`person` default, `agent`, or `guest` set by the server for a link), optional `expected: {value}`: the value set by hand when the edit began, null while it was automatic. If it is another one by now: 409 `feed_field_changed`, nothing changes. The journal and the project file keep only a digest of it. Refuses `feed_field_unknown`, `feed_field_not_editable`, `feed_field_edit_at_source`, `feed_value_invalid`, `feed_show_unavailable`; an Editor sending a `channel.*` key gets `share_capability_required`; Editors may pin episode rows a person can pin ([podcast-feed.md](podcast-feed.md#guests)) |
| `ClearFeedField` | `FeedService.clear_field` | `key`: back to automatic; `expected` as for `SetFeedField`; refuses unknown keys and show settings; Editors on pinnable `item.*` keys. As with `SetFeedField`, an Editor guest reply carries no result |
| `SetFeedShow` | `FeedService.set_show_link` | `show_id` (existing show, or null to unlink). Host only; the named feed routes own it, generic submit refused |
| `AddSocialClip` | `ClipService.add_manual` | `track_id`, `start`, `end`, `title?` (timeline clocks) |
| `UpdateSocialClip` | `ClipService.update_times` | `id`, `start`, `end` — a changed start or end clears the clip's saved `exported_path`, so its earlier export lists as out of date until re-export |
| `ProposeSocialClips` | `ClipService.propose` | `platform?`, `max_clips?` (greater than 0) — rerun clip proposals; approved and manually added candidates stay, the rest are replaced, and a new proposal skips any span overlapping a kept clip on its track; `max_clips` counts new proposals only; returns `{proposed, ids}`; host only (it recomputes the candidate list under the project lock); one undo step |
| `ApproveSocialClips` | `ClipService.approve` | `ids: [str]` — approve one or more social clip candidates in one undo step; clears `review_required`; returns `{approved, ids}`; host only, including `podcast clips approve` |
| `RejectSocialClips` | `ClipService.reject` | `ids: [str]` — reject (remove) one or more social clip candidates in one undo step; returns `{rejected, ids}`; host and Editor share links |
| `UpdateSocialClipDetails` | `ClipService.update_details` | `id` and `title?` and/or `approved?`. `title` (stored as `title_suggestion`) trimmed, at most 200 characters, no control or hidden format characters (joiners fine), `invalid_clip_title`; empty clears. Approve clears `review_required`, unapprove sets it. Host only. A changed title clears `exported_path`; `social_clip_not_found`; one undo step |
| `DeleteSocialClip` | `ClipService.reject` | `id` |
| `SuggestPendingEdit` | `EditService.suggest_pending_edit` | `track_id`, `start`, `end`, `reason?`, `edit_type?` (source clocks) |
| `SplitAtTime` | `TimelineService.split_at_time` | `at_time`, `extra_at_times?`, `track_ids?`, `reason?` — host/Editor applies; Commenter proposes `type: split` |
| `DeleteClip` | `TimelineService.delete_clips` (returns `DeleteClipsProposal`, `DeleteClipsApplied` or `DeleteClipsHeld`) | `clip_id` or `clip_ids`, `reason?`, `override_audio_checks?`, `mode` (`gap` punches a hole, `ripple` closes it on every dialogue track); suggest → pending remove (`scope` `track` or `session`, a ripple records `cut_speech`) |
| `DuplicateSegment` | `TimelineService.duplicate_segment` (returns `DuplicateSegmentResult`: `operation` `duplicate_segment`, `affected_tracks`, `clip_count`, `timeline_duration_sec`) | `source_start`, `source_end`, `insert_at` — same-track paste from live timeline. The part has to start in the show and is cut off at its end, and `insert_at` lies from 0 to the show's end; anything else is `out_of_range`, or `range_end_before_start` for an end that isn't after the start |
| `ReconcileTranscript` | `AnalysisService.reconcile_transcript` | `track_id?`, `speaker?`, `start_sec?`, `end_sec?`, `dry_run?` (omitted: the transcript mode decides; `false` applies even where the mode would only flag, but mode `off` applies nothing; `true` is rejected) |
| `ExtractRoomToneBed` | `RoomToneBedService.extract_room_tone_bed` | `track_id`. Host only. `extracted` with `path`, or `reason` (`has_bed`, `already_extracted`, `no_quiet_run`, `too_short`, `rejected`, `digital_silence`, `voice_detector_missing`, `missing_media`, `not_dialogue_track`, `unsafe_path`, `access_denied`, `disk_full`, `unreadable_file`); a successful Extract clears the track's automatic-extraction opt-out |
| `ClearExtractedRoomToneBed` | `RoomToneBedService.clear_extracted_room_tone_bed` | `track_id`. Host only. Removes only a pipeline-cut bed (`recorded_bed`, `no_bed`); automatic preparation skips the track until an Extract |
| `ReplaceRoomToneBed` | `RoomToneBedService.replace_room_tone_bed` | `session_id`, `participant_id`, `track_id?`. Host only, never on its own: gives the track that person's recorded bed (hash-verified), one undoable History step; replies `replaced` with `path` and `previous_path`, or `reason`: `no_bed`, `bed_missing`, `bed_changed`, `already_current`, `no_track`, `missing_track`, `not_dialogue_track`. Recorded and assigned beds are replaced only here |
| `KeepRoomToneBed` | `RoomToneBedService.keep_room_tone_bed` | `session_id`, `participant_id`. Host only. Answers the `room_tone_replace_needed` ask with `room_tone_kept`; no History step. `no_bed` or `not_waiting` otherwise |
| `SetProgramMode` | `video_program` | `mode` `auto` or `manual`. Host only. `auto` cuts the show around pinned, reviewed and open-comment shots, and later edits re-cut the window around them in their own step; `manual` keeps the shots. Same mode: no step. `auto` without cameras is `project_has_no_video`. Replies `changed`, `switch_count`, `summary`, `history_head_id`, `edit_head_id` |
| `SetDirectorParams` | `video_program` | Any of `min_shot_sec`, `max_shot_sec`, `interjection_sec`, `lead_in_sec`, `recut_window_sec`. Host only. `director_params_empty`; `invalid_director_params` for `max_shot_sec` under twice `min_shot_sec`. In auto the first four re-cut around locked shots. One step; replies like `SetProgramMode` (as do the next four) |
| `SetCameraWide` | `video_program` | `camera_id`, `wide`. Host only; auto re-cuts. `camera_not_found` |
| `SetCameraFollows` | `video_program` | `camera_id`, `track_id` (dialogue track). Host only; auto re-cuts. `camera_not_found`, `invalid_arguments`; same value records nothing |
| `SetCameraLabel` | `video_program` | `camera_id`, `label` (one line, up to 100 chars), optional `instead_of` (`camera_name_changed` if renamed since). Host only. `camera_not_found`, `invalid_arguments`; names may repeat |
| `PinShot` | `video_program` | `cam`, `start`, optional `end` (else to the next cut), `also`, `times_head_id` (`times_cut` / `times_unknown`, [video-editing.md § Times read before an edit](video-editing.md#times-read-before-an-edit)), `watched` (live switch across edits). Host only; `HOLD`. Overwrites the range with one pinned shot (`manual_pin`, or `layout_override` with `also`), keeping the longest-shown shot's crops; in auto re-cuts the window around it. `camera_not_found`, `camera_unsynced`, `camera_has_no_media_here`. Replies `shot_id`, `shot_start_sec`, `shot_end_sec`; a repeated pin records nothing |
| `UnpinShots` | `video_program` | `shot_ids`, or `start` and `end`, never both. Host only; `HOLD`. Returns the shots to the director. Replies like `SetProgramMode` plus `still_locked` (held by an open comment); a missing id is refused whole (`shot_not_found`) |
| `SetShotAngle` | `video_program` | `shot_id`, `cam`, optional `also`; a different camera drops the crops. Host only; `HOLD`. Keeps bounds and pins; same angle records nothing |
| `MarkShotsReviewed` | `video_program` | Optional `shot_ids` (none: every unreviewed director shot). Host only; agents are refused, because reviewed means a person watched it. Reviewed shots are never re-cut |
| `AddOverlay` | `video_overlays` | `kind` (`broll`, `still`, `lower_third`), `ref`, `start`, `end`, optional `z`, `framing`, `whole` (refused for lower thirds), `media_path` (inside the project folder; b-roll and stills), `source_start` and `sound` (b-roll; `invalid_audio` without audio), `name` / `subtitle` / `align` (lower thirds), `times_head_id` as in `PinShot`. Host only; `HOLD`. Replies `changed`, `overlay_id`, `source_id`, `note`, `history_head_id`, `edit_head_id`. `missing_media`, `invalid_path`, `invalid_arguments` (row taken, or `ref` names another file), `project_has_no_video` |
| `MoveOverlay` | `video_overlays` | `overlay_id`, `start`, optional `z`, `times_head_id`. Host only; `HOLD`. Keeps length; `overlay_not_found` |
| `TrimOverlay` | `video_overlays` | `overlay_id`, `start` and/or `end`, optional `times_head_id`. Host only; `HOLD`. A b-roll start trim moves `source_start`; refused under 0.05 s or before the clip's first frame |
| `UpdateOverlay` | `video_overlays` | `overlay_id` and any of `ref`, `media_path`, `framing` (replaces every box; `{}` clears), `whole`, `start`, `end`, `z`, `source_start`, `sound` (`true` also realigns a hand-moved sound), `name`, `subtitle`, `align`, `times_head_id`. Host only; `HOLD`. Codes as `AddOverlay` |
| `RemoveOverlay` | `video_overlays` | `overlay_id`. Host only; `HOLD`. The source stays |
| `SetShotFraming` | `video_program` | `shot_id` and `framing` (`aspect`, `cx`, `cy`, `zoom`, `whole`) or `clear` (aspect), optional `camera_id` (`shot_not_found` once the shot shows another), `instead_of` (`crop_changed`). Host only; `HOLD`. A crop pins the shot; clearing does not unpin. This and the next six reply `changed`, `history_head_id`, `edit_head_id` and record no step when unchanged; `project_has_no_video`, `invalid_payload` |
| `SetCameraFraming` | `video_reframe` | `camera_id`, `framing` or `clear`, optional `instead_of`. Host only; `HOLD`. Applies to the camera's shots without their own crop for that aspect; `camera_not_found` |
| `AutoFrameShots` | `video_frame_shots` | `aspect`, `shots`, `cameras`. Host only; `HOLD`. Saves auto-framed crops in one step and pins none; shots changed or framed by hand since are left and listed in `newer_shot_ids` |
| `SetCaptions` | `video_reframe` | Any of `enabled`, `style_id` (`default`, `bold`, `clean`), `max_lines`. Host only; `HOLD` |
| `SetVideoColors` | `video_reframe` | Any of `text`, `box`, `highlight` (`#RRGGBB`), or `clear`. Host only; `HOLD` |
| `SetVideoFont` | `video_reframe` | `font`: `inter`, `nunito`, `source_serif`, `bebas_neue`. Host only; `HOLD` |
| `SetOutputs` | `video_reframe` | `outputs` `[{aspect, fps_num, fps_den}]` (up to 240 fps, each aspect once) or `clear`. Host only; `HOLD` |
| `FillRoomTone` | `TimelineService.fill_room_tone` | `track_id` or `speaker`, optional `start_sec`+`end_sec` (only the gaps inside; a range needs `track_id`). A fill without a range is host only (`share_capability_required`) |
| `InsertGap` | `TimelineService.insert_gap` (returns `InsertGapResult`: `operation`, `affected_tracks`, `clip_count`, `timeline_duration_sec`, `at_time`, `duration_sec`) | `at_time`, `duration_sec` — split straddling clips and shift later media (all dialogue tracks), and move comments and chapters at or after the point |
| `InsertSegment` | `segment_insert` | `segment_id`, `version?` (default newest; below 1 is `segment_version_invalid`), `at` (seconds, `"start"` or `"end"`), `placement?` (`ripple` default, or `own_lane`), `expected_revision?` (`segment_timeline_changed`). Host only. `segment_unknown`, `segment_hash_mismatch`, `segment_media_invalid`, `segment_write_failed`, `segment_position_out_of_range`, `segment_placement_invalid`, `segment_placement_unsupported` (dialogue on its own lane); one undo step. `kit_apply_tool` submits one per kit entry (each its own step; refused to an agent) ([segments.md](segments.md#insert)) |
| `UpdateSegment` | `segment_update` | `clip_id`, a newer `version`, required `expected_revision` from a preview. Host only; only an unedited same-layout copy, never ripples ([segments.md](segments.md#update-one-copied-segment)) |
| `ShortenWordGaps` | `TimelineService.shorten_word_gaps` | `max_gap_sec` (default `0.35`, finite; negative accepted), `use_inaudible_opt`, `override_audio_checks`. Editors as host; Commenter/Viewer `share_capability_required`. Another track talking in a pause returns `needs_confirmation` unchanged unless overridden (recorded as `mcp:host` on `host_mcp`). History `before`/`after shorten gaps`; nothing qualifying or held adds no step. Replies the change summary, or `{operation, affected_tracks, clip_count, timeline_duration_sec, unchanged}` when nothing qualifies. Non-numeric, `null`, `nan`, infinite `max_gap_sec` is `invalid_payload` |
| `StripSilence` | `AnalysisService.strip_silence` | `track_id` or `speaker` (else `missing_argument`; `ambiguous_speaker`), `over_voice_floor_db` (`0.0`), `min_duration_sec` (`0.5`; negative accepted), both finite (`invalid_payload`). Editors as host. Replies `{track_id, silence_intervals, clips_created, removed_sec, timeline_duration_sec}`; History `before`/`after strip silence`; finding nothing adds no undo step. `track_not_found` / `track_has_no_media` are HTTP 409 |
| `ApplyEditPlan` | `EditService.apply_plan` | `edits` (may be empty), `review_required` (default `true`), `use_inaudible_opt`. Entry: `track_id`, `start`, `end` required; `reason` (`agent:plan`), `review_required` (omitted or `null` takes the payload value; an agent's are forced pending at `required`), `use_inaudible_opt` (omitted takes the payload's; `null` means the default snap), `crossfade_ms` (10), `applied` (`false`; `true` cuts on every dialogue lane). Editors as host. `"true"` / `"false"` parse as booleans; a `null` or non-string `track_id` or `reason`, a `null` `applied` and non-finite bounds are `invalid_payload` naming `edits.N.field`, checked for all entries first; `range_end_before_start`, `cut_scope_changed`, `transcript_refine_required`. Returns `{operation, entries_added, status, edit_ids, review_required, use_inaudible_opt}` |
| `ApplyAutoEdits` | `EditService.apply_auto` | Empty payload: applies every non-review `filler:` / `pause:` REMOVE or MUTE. Editors as host. Returns `{operation, applied_count}`; nothing to apply journals a row but saves nothing |
| `ProposeTighten` | `EditService.propose_tighten_unchecked` | `edit_mode` (`null`: `tighten.edit_mode`; `mute`, anything else is `ripple`), `intensity` (`light`, `medium`, `aggressive`; unknown is `pipeline_config_value_invalid`, HTTP 400 with the code header). A non-string `edit_mode` or `intensity` is `invalid_payload` (422 on the command route). Replaces earlier generated proposals. Editors as host. `{operation, edits, skip_counts, summary}`; the tool adds `audio_check` after the commit (advisory), and a `command_id` retry returns the unchecked result. `transcript_refine_required` (409). Each call journals a full proposal row that is never pruned |
| `FadeJoins` | `TimelineService.fade_joins` | `track_id?`, `speaker?`, `fade_ms?`, `dry_run?` (`false` or omitted; `true` is rejected, a preview is not a command and never journals) — set abutting joins to fade mode with declick micro-fades; no track and no speaker means every dialogue track |
| `CrossfadeJoins` | `TimelineService.crossfade_joins` | `track_id?`, `speaker?`, `fade_ms?`, `dry_run?` (`false` or omitted; `true` is rejected, a preview is not a command and never journals) — set joins with no timeline gap to crossfade mode with overlapping blend fades |
| `ApplyFadeRecommendationList` | `AnalysisService.apply_fade_recommendations` | `recommendations` (at most 10000; missing lengths default 20 ms, unknown clips skipped, one bad value rolls all back). Host and Editors (`apply_fade_recommendations_tool`); the GUI's `ApplyFadeRecommendations` recomputes server-side |
| `RenameProject` | `EpisodeService.rename_project` | `name` (required) — set the display name `meta.name` (host and Editors); trimmed, 1 to 120 characters, no control or hidden format characters (the joiners in emoji and Persian words are fine) (`invalid_project_name`); one undo step; the folder and files keep their names |
| `SetAgentReview` | `handlers/settings.py` (`set_agent_review`) | `mode` (`required` or `off`), host person only (an agent is refused `actor_not_permitted` at both settings, a guest `share_capability_required`, and `submit_document_command_tool` refuses it). Saved in one transaction with no history step, so Undo, Redo and `RestoreHistory` never move it; the result is `{agent_review, previous}`, or `{unchanged: true, agent_review}` with no new file revision when the value is already set. A guest's event for it reads `ExternalMutate`, and the value is host-only in the project view (`meta.agent_review`) |
| `SetRoomToneExtract` | `handlers/settings.py` | `enabled`. Host only (`pipeline_set_config_tool`, `PUT /api/pipeline/config`, `podcast episode set-room-tone-extract`); held at either setting. Saved as `meta.room_tone_extract_bed`, even when it equals the default; the two pipeline config writes submit it only when they change the value in effect; `null` clears it, as a pipeline config reset does; the value already saved answers `unchanged`. No History step |
| `StampReviewGate` | `handlers/gates.py` | `gate` (`refine` / `align`), `status` (`done` / `waived`), `text`, pins `expected_fingerprint` (align also `expected_plan_digest`). Host only (the refine and align done / waive tools, and their CLI twins run by an agent at `required`); held for an agent at `required`, applied at `off`; a changed transcript or alignment keeps it pending (`transcript_changed`, `alignment_changed`, `align_plan_changed`). One History step on `setup.sign_offs`; a stamp that changes nothing records none. Studio, guest and host CLI sign-offs record the same step through `ReviewGateService` |
| `SetTranscriptVocabulary` | `handlers/context_writes.py` | `terms`, `guest_names`, `base_revision`, `base_terms`, `base_guest_names`. Host only (`set_transcript_vocabulary_tool`, agent `transcript context set` at `required`); held for an agent at `required`, applied at `off`; a changed vocabulary is `vocabulary_conflict` unless already as asked. One History step in `setup.context`; a change that moves nothing records none. The app never writes `transcript_context.yaml`. Studio, guest and host CLI record the same step through `TranscriptPrecorrectService` |
| `AddGlossaryEntry` | `handlers/context_writes.py` | `heard`, `corrected`. Host only (`add_glossary_entry_tool`, agent `transcript glossary add`); held for an agent at `required` (the held reply has no `entry`), applied at `off`; an entry already listed settles at approval. One History step |
| `RemoveGlossaryEntry` | `handlers/context_writes.py` | `entry_id`, with `match` and `replace` naming the rule it removes (`glossary_entry_mismatch` when they differ). Host only (`remove_glossary_entry_tool`, agent `transcript glossary remove`); same rules; an id already gone answers `removed: false` without holding |
| `SetExpectedSpeakerCount` | `handlers/context_writes.py` | `count` (1 to 64). Host only (`speaker_set_count_tool`, agent `speaker set-speaker-count`); held for an agent at `required`, applied at `off`. The source is `agent` or `user` from the actor, and `check_split` trusts only `user`. One History step |
| `DebleedTracks` | `handlers/debleed.py` | `force`. Host only; see **Audio edits journal once** |
| `SetTrackDebleed` | `handlers/debleed.py` | `track_id`, `enabled`. Host only; see **Audio edits journal once** |
| `SetActiveReviewVersion` | `handlers/review_and_tracks.py` | `version_id` (null clears) and pins. Host only (`set_active_review_version_tool`); held at either setting; a stale pin is `review_version_changed`. No History step |
| `WriteFeed` | `handlers/held_files.py` | `show_id`, `show_title`. Host only, `feed_write` for an assistant; `feed_show_changed`, `feed_blocked`, `feed_write_failed` keep it pending. No History step |
| `ExportTranscript` | `handlers/held_files.py` | `formats` (`txt`, `md`, `readable.txt`, `srt`, `vtt`), `files`. `export_transcript` submits it when an assistant would replace a file; replaces only those named; `export_names_changed` keeps it |
| `ExportSocialClips` | `handlers/held_files.py` | `ids`, `files`. `export_social_clips_tool` submits it as above; see **Held agent commands**; `export_names_changed` / `social_clip_not_found` |
| `ExportAudio` | `handlers/pipeline_runs.py` | `settings`, `files`. `export_audio_tool` and `render_final` submit it as above; approval starts an `export` job; `export_names_changed` |
| `ExportPart` | `handlers/pipeline_runs.py` | `start_s`, `end_s`, `name`, `settings`, `files`; as `ExportAudio` |
| `ExportVideo` | `handlers/pipeline_runs.py` | `preset`, `clip_id`, `all_clips`, `start_s`, `end_s`, `burn_captions`, `mark_word`, `range`, `files`. `export_video_tool` submits it as above. A typed range that now plays other sound is `project_changed`; starts a `video_export` job |
| `TransferOriginals` | `handlers/pipeline_runs.py` | `direction` (`copy` / `fetch`), `profile`, `bucket_id` (a digest, never an address), `files`, `bytes`; from `storage_sync_tool` / `storage_restore_tool`; `storage_target_changed`; see **Storage transfers run after approval** |
| `ClearReviewApproval` | `handlers/review_and_tracks.py` | `approvals[{share_id, approved_at, reviewer}]`. Host only (`clear_review_approval_tool`); held at either setting; all pinned rows revoked or none (`review_approval_changed`). Studio and CLI do not use it |
| `AssignRecordTrack` | `handlers/review_and_tracks.py` | The `RecordTrackService.plan` result. Host only (`record_assign_track_tool`); held at `required`, applied at `off`; `record_room_changed`, `track_assignment_changed` |
| `SetRecordSessionName` | `EpisodeService.set_record_session_name` | `session_id`, `name` (both required) — name a landed record session (`editorial.record_sessions[].name`); host only, no review-link role holds it; trimmed, at most 80 characters, no control or hidden format characters (the joiners in emoji and Persian words are fine) (`invalid_session_name`); an empty name clears it; an unknown session is refused (`record_session_unknown`); one undo step |
| `AcceptSessionSuggestion` | `SessionSuggestionService.accept` | `suggestion_id` (required), `take_index?`, `override_audio_checks?` (default `false`) — place a pending staged record session (insert or replace); host person only (Studio and `podcast review accept-session-suggestion`; an agent calling `accept_session_suggestion_tool` is refused); one undo step titled "Added Session N"; a refused session is an error (`session_suggestion_not_pending`, `stale_anchor`, ...); a replace that would also cut another track's speech changes nothing and the reply carries `needs_confirmation` (repeat with `override_audio_checks: true`) |
| `SkipSessionSuggestion` | `SessionSuggestionService.skip` | `suggestion_id` (required) — mark a pending staged session skipped, its sources stay registered; host person only (an agent calling `skip_session_suggestion_tool` is refused); one undo step "Skipped Session N" |
| `SelectSessionTake` | `SessionSuggestionService.select_take` | `suggestion_id`, `take_index` (both required) — pick the take Accept places for a pending replace; host only; one undo step "Chose take N for Session M"; same refusals as Accept for that take |
| `MoveByText` | `TimelineService.move_by_text` (returns `MoveSegmentResult`: `operation` `move_segment`, `affected_tracks`, `clip_count`, `timeline_duration_sec`, `source_start`, `source_end`, `insert_at`) | `source_query`, `destination_query`, `position` (`before` \| `after`), `source_at?`, `destination_at?` (the second of the show that a phrase is near, for one that is said more than once) — move the words of one phrase beside those of another |
| `MoveSegment` | `TimelineService.move_segment` (returns `MoveSegmentResult`: `operation`, `affected_tracks`, `clip_count`, `timeline_duration_sec`, `source_start`, `source_end`, `insert_at`) | `source_start`, `source_end`, `insert_at` — cut+relocate in one mutate (all dialogue tracks); times as in `DuplicateSegment` |
| `MoveClips` | `TimelineService.move_clips` (returns `MoveClipsResult`: `operation`, `affected_tracks`, `clip_count`, `timeline_duration_sec`, `clip_ids`) | `clips: [{clip_id, timeline_start, track_id}]` — reposition clips (gaps/overlap OK). Optional `times_head_id`: the step of History that the starts were read at. The host takes each start through the edits made since (on dialogue tracks only); a step that History no longer knows is as good as none, and the starts are those of the show as it is now; pins `source_id` on inter-track; not a range shuffle |
| `PasteSegment` | `TimelineService.paste_segment` | `insert_at`, `duration`, `extracts[]` (optional `timing` keeps a corrected clip in sync), optional `levels`, `mode` (`ripple` opens time on every dialogue track plus pasted music/effect tracks; `gap` pastes over). Bad track, source, range or timing is a `paste_*` error before any write |
| `CutRange` | `EditService.cut_range` | `start`, `end`, `mode`, `track_ids?` (whose material the cut means; empty = every track), `use_inaudible_opt?` (ripple only), `override_audio_checks?` — clipboard cut (host/`edit` apply-only) |
| `RippleDeleteText` | `EditService.ripple_delete_text` | `query`, `at?` (the second of the show that it is near), `use_inaudible_opt?`, `override_audio_checks?` — host and Editors (MCP `ripple_delete_text_tool`); ripple-delete the first place where the phrase is said, or the one nearest `at`; its speaker's words are the cut and another track's speech returns `needs_confirmation` |

The CLI transcript `correct`, `correct-phrase`, `suppress-word` (including `--automatic`) and `cleanup-batch` commands, and CLI/MCP staged-session skip and take selection, submit their named commands. A repeated take pick records a command but no history step. The CLI episode `reorder-track`, `set-track-volume`, `set-track-mute` and `set-join-fade-limit` submit `ReorderTrack`, `SetTrackFader`, `SetTrackMute` and `SetJoinFadeLimit`; `--reset` sends a null fade limit; an out-of-range volume is `out_of_range`.

`expected_text` (optional on `CorrectTranscriptWord` / `CorrectTranscriptPhrase` / `SetTranscriptWordSuppressed` / `SetTranscriptWordAutomatic` / `SetTranscriptWordsIgnored`, and on their MCP tools) is the word or phrase the client saw, compared whitespace-collapsed and case-sensitive under the submit lock. A mismatch, or a missing track or index, is a 409 before mutation, history or log. Omitting it leaves the edit unguarded. Editor links run all five as the host does; a Commenter or Viewer gets 403 / `-32003`. A command in no guest set fails `tests/test_guest_document_gate.py::test_every_document_command_is_classified`.

**Apply vs propose** (`services/document_sync/policy.py`, from the actor policy and submit `intent`): the host and Editors apply at once (History undo); Commenters only add pending decisions.

**Speech review:** a programmatic rippling `TrimClipEdge`, `DeleteClip`, `CutRange` or `ApproveEdits` may hold when it cuts other speech: a `needs_confirmation` result carries a message and the measured `speech`, a mapped peer hold the cut-hold error; both leave the project unchanged. Studio's trusted interactive route (the host page, and an Editor link's page) applies when a person approves; a Commenter link does not. Any other caller that may run the command sets `override_audio_checks: true`, which skips the audio-quality and cut-position checks for that call; History and the applied edits record actor and surface. Structural checks still apply.

Comment mutations from host REST `/api/comments*` and guest share REST/MCP go through the document dispatcher; new GUI mutations use the document command path only. Guest shares use `POST /api/review/{token}/daw/document/command` with the role allowlists derived from the registry (Commenters the suggest set, Editors the edit set); remote MCP guests use the same via `guest_submit_document_command` ([host-online-relay.md](host-online-relay.md) § Remote MCP). Host authorization is the same as the session WS (strict mode and token for non-loopback; relayed share traffic is refused).

A page that never opened History holds no `history.groups`, so it skips a delta's `history_groups` / `history_entries` rows that do not line up with its own and still applies the `history` head and flags.

`GET /api/project/meta`'s `document_server_seq` reads `document.db` without parsing the project.

**Document state and deltas.** Ordinary commands and warm non-word-changing `SystemMutation` writes send `snapshot.delta`, computed from the named `ProjectView` projections (`gui/assembler.py` is their only constructor). The projections are `SHELL`, `DETAIL`, `TRACKS`, `CLIPS`, `FX`, `ENVELOPES`, `MIX`, `TRANSCRIPT_AUDIO`, `COMMENTS`, `FULL` and `PROGRAM` (video commands; patch `{"video": ...}` alone; `COMMENTS` carries it too on a project with cameras, so a comment that locks a shot moves `locked_by`). On the host, `FULL` (when words are unchanged), `DETAIL` and `TRANSCRIPT_AUDIO` map to `SHELL` with held words. Every delta starts from what the host's open pages hold (`document_sync/page_views.py`), so a section may lag until the next `SHELL` delta, and a resync is sent when pages differ on the transcript or a page's view is unknown. The guest sanitizer drops `video`. A pinned or paused link gets no live `project`, `patch` or `delta` on the socket, so its page takes a command as a comments change.

The delta carries `base_seq`, `base_token`, `projection`, `audience` and closed section operations (no arbitrary JSON paths); the envelope carries `server_seq`, `state_token`, `file` and `file_before`. A `state_token` holds for one server process. Words travel as a `words` operation ([gui-viewer.md § Words on the wire](gui-viewer.md#words-on-the-wire)). A delta whose word views are not held, or with over 2 MiB of operations, is a resync. The client checks operation shape, counts, ranges, nesting and expansion before publishing a view.

**Guest deltas** are the host delta's two sides run through the filter of the guest's `document/state` read and compared again (`document_sync/guest_deltas.py`), one per view (Viewer, Commenter, Editor), built on demand off the event loop. Their `words` operation only takes words away, except on Undo, Redo and `RestoreHistory` that leave every stored transcript unchanged: those also give back facts, only ones the link's own read returns. Either way a page that applies one holds what a reload would give it. Where only a reload is right, the guest gets a resync: a word would be added outside those history moves, or a recording's facts sent whole outside them (as after a text correction), rows changed with no `words` operation, open pages differ on the words or rows, the host delta is a resync, the link's capabilities match no view, the filter drops the words, or building fails.

**A guest's proxy match key** is `render_status.proxy_hashes` plus the seven clip-row fields in `tests/fixtures/proxy_basis/key.json`. Any command, including Undo and Redo, that changes what a fresh manifest references must move the key (`tests/test_guest_audio_freshness.py`; a command that changes none is listed in `CANNOT_MOVE_AUDIO` with a reason).

Measured on a 10,000-clip project: 4,412-byte and 3,229-byte delta snapshots for consecutive single-clip moves; before-projection capture 1,129 ms CPU cold, 32 ms cached; whole submits 4,155 ms and 3,090 ms. Examples, not latency guarantees. Tests cap the move delta at 8 KiB and a 5,000-word correction at 4 KiB.

The state token certifies the project file, journal head and assembler inputs (including ctime, so a same-size write with a restored mtime is caught). Capture, mutation, journal append and after-projection run under project ownership and the SQLite write transaction.

`GET /api/document/state?path=...&phase=shell|detail|full` returns an atomic projection with its sequence and token (guest: `/api/review/{token}/daw/document/state`). Hello, non-`mix` or cold external updates and cross-process updates replace the view with a shell. Undo, Redo and `RestoreHistory` send a delta like any command (`resync` where one cannot be built), except one that changed a stored transcript sends `full`, as does a `SystemMutation` that changed one (a guest's socket copy carries no words). Warm `mix` external announcements (`render_preview` job start/end and background reconcile completion) send a `mix` delta when `page_views` holds one warm token, falling back to a `shell` replacement when cold, evicted or split across tokens. An idempotent retry names the original sequence in `command.server_seq` but its snapshot and top-level `server_seq` are the current head; **the client never substitutes the old sequence.**

**Client authority** (`document/applyDocumentUpdate.ts`): one immutable server view, sequence, token and project generation; pending command drafts overlay the display without becoming the delta basis. A delta needs the installed predecessor sequence and token; a gap, missing words, invalid operation or token mismatch starts one recovery read (`phase=full` for hosts and transcript-reading guests, `phase=shell` for shares without transcript words), and a late response from an earlier project generation is discarded. Duplicate deltas do not advance the document. Drafts clear on acknowledgment or failure, but an acknowledgment whose snapshot is not yet adopted keeps its draft until one at or past it is. Host sockets retire drafts by command identity; guest sockets omit it, so HTTP/outbox outcomes do. While a queued trim, move or ripple has changed a track's clips, a trim on that track is refused with "This clip is waiting to send. Trim it again once it has." (a boundary token is the host's digest of the track). A project switch clears drafts and aborts recovery; the durable outbox keeps queued edits.

Queued fades show "Fade kept. It sends when you can reach the host."; an accepted one says "Fade saved" with that reply's History entry for Undo when there is one. Pending-edit range drafts are keyed by edit and edge, so a peer's change to the other edge stays visible. Shell word overlays match utterances by track and source bounds plus matching text and word flags; incompatible rows stay wordless and trigger detail hydration (guests who read the transcript too). The [guest Script deadline](gui-viewer.md#progressive-project-load) uses document generation, sequence and rows.

**Out-of-band notifications and system writes:** Status-only `render_preview` job start/end notifications (guests see `render_status.premix.rebuilding`) and background reconcile completion notifications journal `ExternalMutate` and publish a `mix` delta when `page_views` holds one warm token (falling back to a `shell` replacement when cold, evicted or multi-token), while `after_agent_mutation` journals `ExternalMutate` and publishes a `shell` replacement; other processes' writes observed through the watcher publish a `shell` replacement directly without journaling `ExternalMutate`. In-process `SystemMutation` writes (such as `PipelineService.run` checkpoints before the run, after completed steps / mid-step persists and on normal completion, `render_preview` saves, proxy/review-media refreshes, record landings, and review publishes) emit a delta when `page_views` is warm and words did not change, or a `shell`/`full` replacement otherwise. A tab may apply a next-sequence comments-only snapshot without recovery only when its `file_before` matches the tab's known file. `useProjectPoll` is the 30 s and on-focus sanity check for unannounced writes.

All host, guest and record sockets open through `sync/planeSocket.ts`: capped exponential equal jitter from 250–500 ms up to 15–30 s. The host resets the attempt once both initial snapshots apply; guest and record sockets on open.

Hub subscriber queues hold 256. Document `Applied` / `Snapshot` overflow drains the queue and enqueues one `snapshot.resync`; session events drop-oldest and are detected by `prev_seq`; guest progress keeps terminal events (`end` / `fail` / `cancel`). Guest work is skipped when a document has no guest listeners. A guest delta carries a word's facts only for a history move that changed no word; host adapters strip what builds the guest variants, and guest adapters refuse an unsanitized host delta.

### Guest dual-plane WebSocket

Share guests with the `view` capability connect to:

`WS /api/review/{token}/daw/ws`

- **Auth:** opaque share token. Close `4403` on failure (`4401` at connect for a sign-in share without a principal), `4429` over `PODCAST_GUEST_WS_CONCURRENT`. A guest page that gets `4403` on an open episode asks `GET /api/review/{token}/project` once more; only a 404 `share_not_found` ends on the dead-link cover.
- **Service failures:** admission, setup and foreground crashes close `1011` with fixed `internal error`; capability refusals keep `4403` and a path-free message.
- **Shared admission:** `daw/ws` and `WS /api/rec/{token}/ws` admit through `gui/routes/guest_ws_common.py` (record links use `PODCAST_GUEST_WS_RECORD_CONCURRENT`; 30 s idle / 5 s on-frame share recheck). **New guest sockets must reuse this path, not copy it.** Service calls run off the event loop.
- **Planes:** one socket carries `plane: "session" | "document"` events plus `plane: "progress"` for work this token started; host pipeline jobs never appear.
- **Inbound is presence only:** `Presence` and `RosterRequest`. Mutations use `POST /api/review/{token}/daw/document/command`.
- **Sanitization:** `sanitize_guest_document_event` reduces `command` to `{"type": ...}` sanitizes `snapshot.project` / `snapshot.patch` and builds the link's guest delta; history keeps `head_id`, `edit_head_id` and the viewer's Undo/Redo flags but no groups or entries (they can hold local paths); `file` / `file_before` become numeric `{mtime_ns, size}`. Progress is a path-free allowlist at most four times a second.
- **Frontend:** `useGuestSync` demuxes planes into the host store paths. While the socket is not open it polls `/daw/document/state` every 1.5 s (deliberately not the 30 s cadence, as it is the guest's only feed); while open, `useProjectPoll` polls `/daw/meta` every 30 s. A session `Snapshot` or `Applied` never replaces the guest's own selection; only agent-authored state moves it.
- **Remote guests:** the relay terminates `wss` and bridges with `ws_open` / `ws_data` / `ws_close` ([host-online-relay.md](host-online-relay.md)).

**Offline queue** (client contract):

- Document commands persist `(client_id, command_id, client_seq)` in IndexedDB before send, keyed `queue:{token}` for guests and `host-queue:{projectPath}` for the host. **A retry keeps the original identity; a replay never allocates a new one.**
- Commands drain in persisted insertion order after a document socket reconnect, browser `online` or the 30 s sanity timer. A new command posts only when it heads the queue, waiting up to 5 s for this tab's earlier sends; otherwise it returns `queued`. Undo and Redo wait the same way ([History](history.md)). A command another tab is still posting is applied once (the server is idempotent).
- A replay refused with a permanent 4xx is recorded as a conflict and dropped, and later commands continue. 408, 429, 5xx, transport failures, `client_outdated` and an unavailable published review version (`frozen_review_view_unavailable`, `review_version_not_found`) stay queued and stop the pass. A live guest refusal is removed and reported to its caller. A POST with no response in 60 s (15 minutes for `ApproveEdits`, `ApplySuggestedActions` and `ImportMediaBatch`) is treated as a transport failure; after a timeout a history command's outcome is unknown and it is never replayed.
- Refusals (409 or another permanent 4xx) the caller does not show itself go to `conflicts:{token}` / `host-conflicts:{projectPath}` and show in the Review queue's **Needs attention**; a landed correction clears earlier correction conflicts for that word.
- A queued Approve or Reject reads **Still sending** until the queue empties (sent, or moved to **Needs attention**). Studio sends a saved `ApproveEdits` or `ApplySuggestedActions` with `client_retries=true`; on `room_tone_measuring` it marks the queued command and resends it after `Retry-After`. That mark in the queue is what shows **Measuring room tone** and holds the verbs, for it and every approval queued behind it, in the Review queue and the Edit view, in every tab and after a reload. A resend that gets any other answer but a pause or sign-in refusal, or none, drops the mark and the timed resend, and is filed and retried like any queued command. The tab that sent the approval reports the landing with Undo; a reload, or another tab sending it, lands it without that toast ([room tone](filler-cut-quality.md)).
- A queued host `SetEnvelope` applies locally at once, and each chains its `expected_points` to the previous queued one for the track.
- Offline structural guest commands become `structural_mode=propose`. If saving fails, a host command is sent directly only when a readable queue proves no older edit is waiting; otherwise it errors. A cleanup failure after the server committed does not report the edit as failed.
- A malformed saved row rejects the whole read and keeps the raw data; an unreadable queue or conflict list keeps the last verified counts and shows "Could not read saved edits on this device. Your saved edits have been kept." **Dismiss all** is off while a read or dismissal is in progress, and after either fails until Retry.
- Successful project and proxy-manifest loads merge into `snap:{token}` so a later offline boot can hydrate.

## Multi-user (Phase 3 hooks)

Phases 1–2 run the authority inside `podcast gui`. Remote host-authorized browsers are the same `viewer` clients on WebSocket, with **no new command types** for scrub/seek/mode; share guests use the guest WS above and publish presence only.

| Hook | Status |
|------|--------|
| `FollowUser` command | Shipped (presence meta `following`) |
| Account-scoped presence | Deferred: person id vs connection id when an optional account provider is installed |
| `authorize_client` | Default allow; `PODCAST_SESSION_AUTHZ=strict` + `PODCAST_SESSION_TOKEN` for non-loopback; denies relayed traffic. Owner REST routes use `authorize_host`; a host whose loopback is not trusted accepts only the owner session cookie ([host-online-relay.md § Security notes](host-online-relay.md#security-notes)) |
| Guest share WS | Shipped: inbound presence only (`view`); ids `guest-{share id}-…` (the share's random id, never token text); unnamed guests are `Guest` |
| Shared host / relay | Shipped MVP ([host-online-relay.md](host-online-relay.md)) |

## Document plane

`DocumentSyncService` + `document.db` + handler registry. Contracts:

- **Actor is explicit.** `submit(command, *, actor, intent=None)` takes a `HostPerson(surface)`, `HostAgent(slug)` or `Guest(share_id, capabilities)`; there is no default and it is never derived from the command. `System` reaches only `submit_system`. `intent="apply"` is an interactive surface that applies and may decide exact ranges, `"propose"` demotes to a proposal and keeps that power, `None` is programmatic (ranges propose, nothing decides one).
- **The gate runs first** and reads only the `actor` argument: a refusal is `share_capability_required` (guest) or `actor_not_permitted` (agent, journal unchanged); `ALLOW_OWN` limits to the actor's own items (an unnamed agent, `agent` or `http`, owns nothing). Comment-family commands run only on the share comment path.
- **Each entry point fixes its actor once:** MCP is `HostAgent`; the CLI follows `PODCAST_ACTOR` (`host`, `agent[:name]`), else a coding agent's marker, else the host person; `/api/document/command` maps body role `viewer` / `cli` to the host person and `agent` to an agent (any other role is `unknown_client_role`); Studio's host routes are the host person; guest routes build `Guest` from the share. A host submit with no actor is `actor_missing`.
- **Attribution.** Authors are `host`, `agent:<slug>`, `share:<id>`, `system`. An agent's slug comes from `X-Sharecut-Agent`, else the MCP `clientInfo.name`, else `agent`, sanitized to `a-z0-9._-` and 40 characters. A guest name cannot start with `agent:`. The Studio handoff protocol is 2: a mismatch is refused at the ping, an unrecognised actor is `actor_unknown` (409).
- **System jobs** (review gates, media and record jobs, clip export, pipeline runs) write through `submit_system` / `submit_system_mutation`, journaling a `SystemMutation` under the same locks.
- **Audit.** Each command row stamps `actor_kind`, `actor_author`, `outcome` and `file_before` / `file_after`; guests never receive them (`command` is reduced to its type).
- **Atomicity.** One submit is one project transaction: recovery, retry check, apply and journal; **no writer commits between them**, and `Applied` is published inside it, so subscribers see `server_seq` order. A busy journal or rejected command fails before the project changes; `project_invariant_violation` fails closed with nothing journaled. Fan-out is in-process; other processes' rows reach tabs through the watcher.

Concurrent OT/CRDT cut editing is out of scope; see [daw-editing.md](daw-editing.md) and [ROADMAP.md § Follow-up](../ROADMAP.md#after-the-beta). On the client, `document/pendingDrafts.ts` overlays queued or in-flight commands (`move`, `fade`, `gain`, `trim`, `pendingRange`, `order`, `meta`, `mix`, `envelope`, `name`, plus `preview`), so a clip moved or trimmed offline keeps its place (e2e `move-clip-queued`, `trim-clip-queued`).

## Recording session

Record rooms reuse this sqlite file: **no new DB, no sidecar JSON.** Spec: [recording-session.md § Where state lives](recording-session.md#where-state-lives).

| Data | How |
|------|-----|
| Roster, consent, take clock, pauses, host-offline and pause reason | Prefixed `record_commands` / `record_snapshot` / `record_clients` tables plus `record_participant_leases` ([Participant leases](recording-session.md#participant-leases)). Envelope `{type:"Record"}` / `{plane:"record"}`, hub key `record:{workspace}`, no playhead heartbeats. A new identity from a removed participant's token is `invite_closed`. Last host Leave while recording or paused stamps `host_offline_since_wall_ms`; a host Join 10 s or more later forces `paused`, `pause_reason: "host_reconnect"`. A take's `consented_participant_ids` gates its guest keeper uploads, independent of the live `consented` flag |
| WebRTC `Signal` | Ephemeral hub event, not stored |
| Live encryption keys | Ephemeral `{type:"E2ee"}` to one recipient, not stored |
| Keepalive | `{plane:"record", type:"Keepalive"}` every 3 s per record socket ([Host offline and disconnect](recording-session.md#host-offline-and-disconnect)); no hub event or command row |
| Local keeper WAV | Browser OPFS (`Sharecut Recordings/…`), not sqlite; metadata-free WAVs older than seven days are cleaned up |
| Chunk ACK | `record_upload_parts` / `record_upload_files`; part files under `artifacts/record/`; landing copies ACKed WAV into `raw/` + clips. `record_room_tone_landed` keeps which input each landed bed came from |
| Video segment ledger | `record_video_segments` (additive migration; chunk ACK status never reads it) ([Where state lives](recording-session.md#where-state-lives)) |
| Refused video segments | `record_video_refusals` |
| Deferred land rollbacks | `record_land_rollbacks`: retried at the next `land()` / `delete_take` with backoff; purged on discard or revoke |
| Live comments | `record_live_comments`; unlanded rows attach to the snapshot; landing writes `review.comments[]` |
| Write atomicity | Append, apply, snapshot and live-comment row are one `BEGIN IMMEDIATE`, so processes serialize and a failed apply leaves no row |

Share registry and `shares.json` hold token `kind` / `session_id` / role; this DB holds the live room.

## References

- [How Figma’s multiplayer technology works](https://madebyevan.com/figma/how-figmas-multiplayer-technology-works/)
- [Understanding sync engines (Liveblocks)](https://liveblocks.io/blog/understanding-sync-engines-how-figma-linear-and-google-docs-work)
- [Local-first software (Ink & Switch)](https://www.inkandswitch.com/local-first/)
- [OT vs CRDT 2026](https://www.taskade.com/blog/ot-vs-crdt)

### Slow WebSocket consumers

Sockets write through one serialized writer (`util/ws_delivery.py`). A send has a five-second deadline including lock wait; a timeout closes with `1013`, so the client reconnects and restores state. Close has its own five-second deadline; revocation closes without waiting for a blocked write. A disconnect during a send is not an error. Relay and tunnel queue limits are in [host-online-relay.md](host-online-relay.md#websocket-backpressure).

### Deferred fanout optimizations

Shared JSON encoding, per-token relay fanout and replacing the presence coalescer's per-tick threading timer are deferred. A production-sanitizer microbenchmark with 50 recipients: about 0.39 ms per presence event versus 0.21 ms with shared sanitization (about 1.8 ms CPU saved per second at 10 Hz), and 0.88 ms versus 0.02 ms for a compact document event with shared encoding. These are CPU measurements on compact frames, not network or large-snapshot results. Revisit when production profiling shows material CPU or network cost; neither is shipped. Authorization, identity, serialized writes and compression stay per connection.

The record snapshot's derived `timeline_start_sec` (null outside an open take) uses the same take offsets and upload tombstones as Land and is not stored; the host uses it for a visual-only timeline band. Each `takes[]` entry carries a derived `discarded` flag from the same tombstones; a discard publishes a snapshot frame.

## Selected-range authority

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section keeps only the authority facet.

`EditSelectedRange` takes `action` (`cut` or `mute`) and 1 to 64 exact `targets`, one per speaker (track set). A mute with `words: true` is of words chosen in the script, and also takes their part on the other lanes of a speaker split. Empty targets are `no_targets`, overlap on a shared track `overlapping_targets`, a derived decision id (`command_id`, `command_id:1`, …) already in use `edit_id_taken`. All apply in one history step; each target is one decision and applied record, so such a cut restores through history, not per hole. The server compares geometry and media revisions under the workspace lock; Studio omits some clip fields and sends the row's `range_seal` instead, and a broken seal refuses the target as changed. Host interactive and any Editor submission (DAW, transcript or guest MCP) apply at once. A Commenter and the host's own agents create one pending decision per target; the interactive host or an Editor may approve or reject it, the host's MCP agents may not. On share routes, payload roles and apply fields cannot raise a link's authority.

Ordered timeline islands, explicit lanes, overlapping clip geometry and media
seals form the target. A stale target remains pending; no partial group applies.
Bulk approval validates the starting snapshot and combines effects per original
clip, so an internal split cannot invalidate another proposal in that batch.
Source/mixed approval retains narrative refinement. Trusted CLI/host adapters and `edit`
guests can approve and reject exact proposals; host MCP agent calls cannot. IDs are
validated before authority lookup.

Permission to apply and human acoustic intent are separate. The host document route gives the interactive context (selected ranges, cut/delete/trim gestures, pending-bound edits, approval) only for the host `viewer` role, never `agent` or `cli`. An Editor link's browser route counts as a person at the page (a Commenter link stays programmatic); guest MCP stays programmatic for its own commands, though a pending edit an Editor retimed from the page, or the Editor's `override_audio_checks`, keeps that person's stamp. Submitted intent, author and confirmation or snap flags cannot supply it. Human approval of an agent proposal changes only transient application intent; its persisted `proposal_origin` stays programmatic. See [D-manual-cut-intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes).

Selection, gesture drafts, range arming and Bounce targets stay local. A remote
region requires explicit adoption with lanes. Guest range Play checks the live
target and published mix freshness under a workspace transaction, returns full
mix only, and grants no render or export authority.

Speech-review approval returns an unchanged confirmation only after the workspace's registered recovery callback certifies RESTORED. UNKNOWN recovery propagates the primary `UnconfirmedCutSpeech` failure. Neither unchanged project-file bytes nor a confirmation payload establishes recovery. Unsupported local Restore uses the existing coded refusal path and does not append a successful document command.

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [GUI shared session state](gui-integration.md) and the [viewer](gui-viewer.md).
