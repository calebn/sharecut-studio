# Persistence catalog

Durable stores used by Podcast MCP. **Before adding a new JSON sidecar or
sqlite file**, read this doc and extend an existing store. Update this file and
[AGENTS.md](../AGENTS.md) in the same change.

The six persistent SQLite owners (session sync, record participants, live comments,
uploads, share identity, and share registry) close their connections when their last
owner is collected. The weak cache and pins retain their existing sharing rules.
Explicit `close()` remains the deterministic teardown path. Private per-connection
finalizers capture the actual connection and existing lock, never the owner, and
do not commit. Failed explicit close leaves cleanup armed; registry recovery retains
cleanup for an old connection whose close failed while adopting its replacement.
Post-open initialization failures close promptly without replacing the original error.
Finalizers do not run for still-live owners at interpreter exit, because a daemon
thread can hold their store locks. Normal collection, cycles, and cross-thread release
still close connections.
Tests close their own connections explicitly. SQLite's connection context commits or
rolls back but does not close; use an outer `contextlib.closing` when both are needed.

Lock sidecars (`*.lock`) coordinate processes and store nothing. `util/file_locks.py` is the only
module that builds a `FileLock` or calls `fcntl.flock`, and `util/project_state.py` is the only
place that names a project's lock files, one function per sidecar:
`project_commit_lock_path`, `render_lock_path`, `transcript_context_lock_path`,
`asr_cache_lock_path`, `prosody_lock_path`, `waveform_lock_path`, `play_cache_lock_path` and
`record_land_lock_path`. `tests/test_lock_ownership.py` fails on a new `FileLock(` or `flock`
call elsewhere, and `tests/test_lock_sidecar_paths.py` pins the file names.


### Workspace admission

Workspace operations enter a same-machine, same-OS-account authority before taking
the existing render, project-state, commit, or SQLite write locks. It protects the
operation before the first project file or database is opened and until queued
workers, subprocesses, or response streams release their ownership. Threads that
run synchronous child work borrow the parent's ownership. Async tasks enter
independently, including ones scheduled from an admitted task. Queued work reserves
a lease before publication and releases it on completion or cancellation.

The authority lives outside the episode. Windows uses AppData/Local under the OS
account profile identified by the process token. Desktop POSIX uses the effective
user's account-database home.
The platform app container uses its account-local application support location.
The root never depends on `PODCAST_CONFIG_DIR` or individual CLI, MCP, or Studio
configuration. Each canonical absolute workspace directory has a persistent
OS-backed gate and rollback-journal SQLite lease database. Shared read
transactions hold the lease. Exclusive ownership closes both path gates in
path order and waits for admitted readers to drain before proceeding. Neither
persistent authority filename is unlinked when an operation ends.
The lease database opens through `util.sqlite_open.open_lock_sqlite`, which
requires SQLite's DELETE journal mode so exclusive transactions drain readers.

A project loads with its mounted directory identity and an external incarnation.
On filesystems that report directory birth time, identity includes it so recycling
a directory inode does not re-admit an older workspace. On mounts without birth
time, ordinary editing retains device/inode and explicit-incarnation checks, and
exclusive relocation refuses the workspace.
Normal atomic replacement of the episode entry keeps the incarnation. Explicit
creation and duplication allocate a new one. A portable JSON copy snapshots the
admitted source before writing its explicit destination. A loaded source stays
bound to its original workspace. Legacy upgrades stage their result privately
and acquire destination ownership before publishing a new workspace. Studio
creation and duplication verify their empty reservation before using it. Studio,
CLI and MCP check for current or retired episode entries under exclusive ownership
before creating a new episode. Failure cleanup runs under exclusive ownership of
the directory that operation created or reserved. Operations bound to a loaded
project check the incarnation and entry under admission. They refuse a missing or
replaced workspace before recreating paths, lock files or SQLite stores. A fresh
explicit open can adopt a new location.
Frozen guest sockets keep their original workspace incarnation when refreshing
the published view. The snapshot cache uses that same incarnation.
Review media requests recheck the share's registry target under the workspace
lease before accessing project files. A moved target requires a fresh request,
and returned local media retains its lease through the end of streaming.

Queued setup runs persist the workspace generation with their options. Runs
saved before generation tracking stay on disk without blocking a new run. Open
the episode and start the run again to use the current workspace.

Relocation ownership requires cooperating builds under one account on one
machine. Existing project-side locks continue to coordinate the commit, render
and sidecar work they already protected, including while older binaries are
present. Older binaries and other accounts or machines do not participate in the
admission protocol and must be absent for any later relocation rollout. The Windows relocation authority refuses known network roots and non-NTFS filesystems
(`WorkspaceAuthorityError`), and distinguishes cross-volume local NTFS destinations
(`WorkspaceCrossVolumeError`, mapped to `move_cross_volume`). Production Move
(`services/app/move_project.py`, `#5247`) orchestrates in-process quiescence
(`WorkspaceQuiescenceCoordinator.prepare_and_drain` with a single monotonic deadline,
destination warmup suspension via `suspend_target`, and rollback drain via
`drain_destination` / `workspace_release.drain_workspace_resources`) before entering
cross-process `exclusive_relocation` on both `source` and `target` (never holding in-tree
`render_lock` or `project_commit_lock` handles across the rename). Job spawns and agent
job adoption (`services/jobs/manager.py`) check `assert_workspace_admitted`, active
recording-room checks bypass the 0.5 s `_SID_CACHE`, and `ProjectWorkspace.open` /
`ProjectWorkspace.create` call `reactivate_vacated` so a vacated source path can host a
fresh episode at `G + 1` while stale handles still fail with `StaleWorkspaceError`.
In-process generation-aware draining lives in `services/app/workspace_quiescence.py`
(`WorkspaceQuiescenceCoordinator`), which fences new store opens, pins, watcher
acquisitions, background warmups, presence fan-out timers, Studio host
announcements (`StudioAnnouncementParticipant`), and live WebSockets
(`gui/routes/ws_quiescence.py` `WsQuiesceParticipant` for `/api/host/ws`,
`/api/review/{token}/daw/ws`, and `/api/rec/{token}/ws`) behind a single
monotonic deadline, waits for in-flight off-loop calls, SQLite operations,
background workers, the cross-process watcher, and idle record runtime handles
to drain cleanly before closing SQLite connections (never force-closing active
transactions or deleting WAL/SHM sidecars), and returns an idempotent
`QuiescedWorkspace` handle (`resume_original`, `rebind`, `abort`). Studio host
announcements and destination room-tone warmups are deferred until
`handoff.finalize_served_project` runs on the authoritative committed or rolled-back path.

Durable relocation intents (`util/relocation_intent.py`) extend the same external
`workspace-admission-v1/` authority directory via `relocations.sqlite` (opened through
`open_lock_sqlite` in `DELETE` journal mode; never created on empty reads). Each row
records `intent_id`,
`source_path`, `target_path`, `directory_identity`, `source_generation`,
`target_generation`, `reservation_identity`, `phase` (`prepared`, `renamed`,
`repointing`, `rolling_back`, or `ambiguous`), `created_at`, and `updated_at`.
On GUI startup (`_gui_lifespan`) and before any Move, `reconcile_pending_relocations`
reconciles unfinished intents under both path gates (`reconcile_relocation_authority`):
- `at_target` (`target` matches `directory_identity` and `source` is gone): clears the
  `source` lease identity, writes `(directory_identity, target_generation)` at `target`,
  idempotently reconciles share registry rows, recent projects, and queued setup runs to
  `target`, and clears the intent.
- `at_source` (`source` matches `directory_identity` and `target` is absent or is our own
  empty reservation matching `reservation_identity`): removes only our verified empty
  reservation if present, restores `(directory_identity, source_generation)` at `source`,
  idempotently reconciles external links back to `source`, and clears the intent.
- `ambiguous` (conflicting directories at both paths or non-matching identity): marks the
  intent `ambiguous`, deletes and renames nothing, and fails closed (`move_failed`) on
  subsequent moves touching those paths until resolved.

Native Windows NTFS acceptance proofs (real loopback TCP HTTP+WS Move in idle and live
own-host WebSocket modes with full-tree SHA-256/SQLite verification and consecutive second
Move, uncooperative external handle refusal and recovery, separate-process stale-workspace
fencing and vacated-path reuse, post-rename rollback without closed-SQLite heartbeats and
squatter preservation, owned-volume crash reconciliation, and real cross-volume refusal) run
in `tests/test_project_commit_lock.py` under `project-commit-lock-windows`.

Decided non-speech sounds extend the same store: `editorial.sound_actions` holds one
`SoundActionRecord` (track, source, source-second span, `lower` or `leave`) per sound
Apply suggested actions lowered or left, so the `apply_sound_actions` step skips it on a
re-run, including after the editor removed the lower by hand. Editable snapshots include it.

Local retained-bleed timing choices extend the existing project JSON store:
`editorial.retained_bleed_alignments` contains typed source-scoped auto/manual/declined
records, offsets, placement provenance, and evidence revision. There is no new
decision sidecar. `ProjectWorkspace.mutate()` publishes decisions and ordinary
clip moves together; editable snapshots include the whole editorial section.
Raw selected recordings remain immutable. The process-local 16-entry immutable
gate-plan LRU is ephemeral; media, transcript, placement, and policy revisions
invalidate its key. It stores neither PCM nor live project objects. Initial
planning can still decode whole selected sources. Derived delay examples are bounded
profile data, not authoritative timing choices.
Project-aware clip replacement copies manual per-clip ingest entries onto
surviving same-source subclips in `meta.ingest_alignment`. No new lineage store is
introduced; existing editable snapshots restore inherited locks and placements.
The existing `timeline.tracks[].timeline_empty` flag persists intentional silence
after the final explicit placement is removed. Clip replacement preserves the
flag for empty-to-empty updates and clears it when placements return. Project
JSON and editable history snapshots retain this state through reload, undo, and
redo. Source media and shared decoded PCM remain unchanged.
Local alignment reads bounded evidence windows and retains no whole-lane PCM cache.
Timing decisions optionally persist an opaque normalized-recording digest in
`media_key`. Equivalent primary/explicit source references retain the choice;
another selected recording does not inherit it. Legacy decisions use their
existing source/primary references. The field adds no plaintext host path to
project metadata or editable snapshots.

Source duration and clip geometry are admitted through
`AudioProbe.require_duration_sec()` before import, consolidation, or pipeline
ingest writes them. Pipeline ingest validates every track before updating any
media metadata or constructing clips.
An uncertain probe fallback cannot become a numeric source or media duration.
Consolidation checks source and rendered-track extents before changing project
state. Packet scans use a bounded process-local revision cache, described in
[audio-engineering.md](audio-engineering.md#audio-extent-admission), with no new sidecar
or project schema field.

The authoritative combined transcript is stored in `episode.sharecut`. The optional `transcripts/combined.json` mirror is atomically updated for every initialized combined, including an explicit empty utterance list after a semantic transition; `None` leaves any prior cache untouched. Pure read projections never save or normalize the stored artifact. See [history.md](history.md) for the combined transcript lifecycle and exact Undo/Redo behavior.

## Balance measurement provenance

Each `timeline.tracks[]` entry may store `balance_basis` beside `gain_db`. The record contains the digest of the measured media revision (including its ctime), the rendered filter graph of the FX chain, exact kept speech intervals, the loudness gating constants, the stamp (size, mtime, ctime) of each active `arnndn` model file, the FFmpeg build (version, binary size, mtime and ctime; for the in-process FFmpeg its version and build id instead, and nothing when no FFmpeg resolves) and measurement semantics revision (plus a first-audio-stream term for media with several audio streams), plus `measured_lufs` and `speech_gated`. It is saved in the existing project JSON and its history snapshots. A matching record lets `balance_tracks` skip measuring that track and recompute `gain_db` from the target. A record written before the digest took the filter graph, gating constants and FFmpeg build reads as stale and is re-measured once on the next run, with no migration; so is a byte-identical copy of the workspace, because the media revision includes the device and inode (accepted). A chain that cannot render stores nothing new: its digest is the marker `unrenderable-chain`, so render status reports the track stale. A missing record means balance has not been measured; current or stale is derived from the live project and is not persisted. The record does not change render hashes or invalidate premix state by itself.

## Inventory

Pre-compression acoustic de-bleed (`debleed_tracks`, format `2.13`) writes hash-addressed
per-track de-bleeded source WAVs under `artifacts/debleed/<track_id>_<hash>.wav` (plus restored blends
under `artifacts/debleed/restored/<track_id>_<hash>.wav` when a clip carries active `bleed_restore` spans)
and records metadata in `timeline.tracks[].debleed` (`TrackDebleed`) and
`timeline.tracks[].debleed_disabled` in the existing episode project and history
snapshots. Loading a pre-`2.13` project strips retired `transcript_gate`,
`transcript_gate_scope`, `off_speaker_mute_regions`, and `retained_bleed_alignments`
fields on upgrade.

Format `2.14` adds `history.snapshots`: named points (`id`, `name`, `entry_id`,
`created_at`, `author`, `snapshot_file`, `deleted_at`) in the project's history.
Each one points at its own copy of the project state (`snapshot_file`), so it
survives the redo tail being cut and the history cap. A deleted snapshot keeps
`deleted_at` so Undo can bring it back for 10 minutes; after that it can no longer be brought back, and the first snapshot save after the window removes its row and file. Going back (`RestoreHistory`) appends an ordinary
history entry, so it never rewrites earlier entries.

`timeline.clips[].bleed_restore` stores a nullable content-bound object with a
`source_sha256` and canonical source `regions`. Editable history snapshots retain
it with clip geometry. It introduces no sidecar. Recording SHA-256 validation uses
streamed reads and the existing revision-keyed batch memo during affected renders.
The memo includes resolved path, device, inode, size, and mtime. Hashing checks
revision stability, so atomic replacements with unchanged size and mtime miss it.
Ordinary project and render-identity projections never hash or decode media.
The timeline stem hash includes the persisted choices explicitly.
Affected renders revalidate dependencies before publication; a refused publication
retains the previous artifact and hash.

`editorial.edit_decisions[].bound_pad` (project format 2.5) stores the room tone a pending
padded cut plays on each lane: per lane the sample's source span and kind (own audio, recorded
bed or synthesised file with its relative path), the seam and request it answered, the tile
seed and a digest of the pool, bed, synthesis parameters and recording it read, plus a digest
of the cut fields it was bound for. It lives in the episode project and rides the history
snapshots with the rest of `editorial`; it introduces no sidecar, and a synthesised file it
names is the one the pick already wrote under the workspace. `EditService` binds it when cuts
are proposed or edited (`edits/pad_binder.py`), and apply and preview read it
(`edits/pad_binding.py`). It is advisory state: a binding that no longer matches is ignored
and picked again, and an applied cut keeps only its `pad_samples` in the edit log.
See [filler-cut-quality.md](filler-cut-quality.md#decision-a-cut-plays-the-room-tone-it-was-bound-to).

```mermaid
flowchart TB
  subgraph host [Host_laptop]
    proj[episode_project_JSON_history]
    syncDb[artifacts/session/sync.db]
    shareJson[artifacts/review/shares.json]
    shareReg["~/.podcast_mcp/share_registry.sqlite"]
    shareId["~/.podcast_mcp/share_identity.sqlite"]
    relayCfg["~/.config/podcast_mcp/relay.yaml"]
  end
  subgraph relayFuture [Relay_DO_VPS_later]
    relayDb[shares.sqlite_active_plus_cooldown]
  end
  shareJson -->|id_caps_version_access| shareReg
  shareJson -->|ACL_invites| shareId
  shareReg -.->|multi_host_claim| relayDb
```

| Store | Technology | Role | Agent rule |
|-------|------------|------|------------|
| Episode project + history | JSON + history snapshots | Editorial source of truth; snapshots publish before the atomically replaced `history/index.json` | Use `ProjectWorkspace.mutate` / services; long jobs call `ProjectWorkspace.checkpoint()` then `save_merged()` instead of `save()` ([architecture.md § Staleness](architecture.md#staleness)). Each commit, history-index write and undo/redo/goto takes `util.project_state.project_commit_lock` (in-process lock plus a file lock at `artifacts/episode.sharecut.lock`; after 30 s it raises `ProjectBusyError`, a fixed-message `filelock.Timeout` subclass every adapter's busy-lock choke point maps to `project_busy`, #488). `ProjectWorkspace.transaction()` holds it from the reload through the commit, so a stale workspace never overwrites another process's commit (#213). The index and transcript caches skip identical writes and repair missing or damaged mirrors. A reused `ProjectStore` skips transcript-cache serialization and reads when its deep-copied transcript baseline and cache file signatures remain unchanged; a changed, missing, or damaged mirror and a failed mirror write are retried on a later commit. Canonical project saves and history writes still run for every commit. History trims old undo entries toward a 400-snapshot limit while preserving redo, deleting only explicitly pruned files after canonical replacement. See [history.md § Storage layout](history.md#storage-layout). `document_sync.last_command` rides the same commit as the document-plane command it records, for crash recovery — see [session-sync.md § Command identity and retries](session-sync.md#command-identity-and-retries) — and is not part of history snapshots (undo/redo never touch it). `editorial.deliver_skip[]` stores per-episode skipped optional Deliver outputs inside `episode.sharecut` (not a sidecar), rides `editorial` history snapshots for Undo/Redo, and is skipped by `ProjectHistory.edit_head_id()`. Its `payload` is stored unredacted: guest `ProjectView` is an allowlist that never includes `document_sync`, and any path that dumps the whole project for another audience (export, backup, debug endpoint) must drop it or reduce it as `sanitize_guest_document_event` does (`podcast info` omits it) |
| Transcript context | YAML (`transcript_context.yaml`) | Episode glossary and vocabulary revision; each project transcript stores the `vocabulary_revision` it was produced with | Use `TranscriptPrecorrectService`; `artifacts/transcript_context.yaml.lock` coordinates writers (re-entrant, 10 s timeout), and YAML is replaced atomically; `load_transcript_context` layers `transcript_glossary.yaml` → effective `pipeline.yaml` `analysis.speaker_id` → `show_glossary.yaml` → `transcript_context.yaml` |
| Transcript ASR cache | JSON (`transcripts/{id}_{audio16}_{inputs16}.json`) | Derived Whisper output keyed by audio hash, model, language, prompt, and decode options. Only input-keyed names are read; the legacy `{id}_{audio16}.json` fallback is removed. Legacy filenames still supply audio identity evidence for persisted transcripts without a hash, but their contents are not ASR inputs. Not authoritative, the project JSON wins. Forced-alignment sidecars `…word_align_{key16}.json` store aligned spans and evidence scores; writing one removes older sidecars of the same ASR cache | Deletable at any time. `TranscriptionEngine.transcribe_job` writes atomically, then keeps the new variant and one previous variant by write time per exact job ID/audio hash. Removes other variants, legacy names, and orphan alignment sidecars in that family. Leaves other jobs/audio hashes, canonical mirrors, symlinks, and directories untouched; rejects cache aliases and canonical mirror name collisions. `artifacts/transcript-cache-{id}_{audio16}.lock` serializes publication and pruning across processes with a 10 s timeout; stores no cache state. Inference stays outside the lock. Failed ASR writes do not prune; cleanup failures only warn. Late alignment results do not publish if their ASR parent was evicted. Cache hits do not change retention |
| Prosody profile cache | JSON (`transcripts/prosody/{track_id}_{audio16}_{inputs16}.json`) | Derived per-track prosody profile (pitch, rate, energy, voice quality, prominent words, boundaries) from `analyze_prosody`, keyed on audio identity + a word-timing fingerprint + algorithm/params/parselmouth version. Not authoritative: `audition_context` and the DAW Prosody layer (`GET /api/project/prosody`) read it but the project JSON has no prosody fields | Deletable at any time (rebuilt on demand; a no-op without the `prosody` extra). Write only through `edits.prosody_profile.run_prosody_analysis`; written atomically. The reader (`load_track_profile`) never hashes audio — stat + words fingerprint (memoized in memory on the process-wide transcript words revision, so any words edit in the process forces one recompute; never persisted, #729) + algorithm/engine version + the staged `prosody.*` params (checked only when this process wrote a working set — a config read alone does not stage one; otherwise the stored params are trusted). One file per track: the writer prunes superseded profiles under a per-track `{track_id}.lock`; files with another `schema` are ignored. See [pipeline.md § Prosody profile](pipeline.md#prosody-profile) |
| Align accept gate | JSON sidecar (`artifacts/align_accept_status.json`) | Listen/nudge gate after `align_tracks`; a person's done / waive also records per-clip relative drift (`accepted_drift`) for export QC | Via `AlignAcceptService` / `ALIGN_GATE` (`edits.align_accept_status`), one `edits.review_gate.ReviewGate` shared with the refine gate; do not hand-edit |
| Conversation align artifact | JSON (`artifacts/alignment/conversation_align.json`) | Last applied/planned clip offsets (incl. `candidate_offset_sec` / `acoustic_confirmed`, each clip's placement after apply as `source_id` / `source_start` / `source_end` / `rel_drift_sec`, the `large_move_sec` the scorer ran with, each plan's `proposal` (why its `candidate_offset_sec` was not applied), and `bleed_latency`: the pairwise bleed-lag table, the per-lane latency solve with its `decision`, and the `tolerance_sec` / `deadband_sec` it ran with, null when lane audio was unreadable; `bleed_lag_segments`: per stepped lane, the `step_cost` cross-validation chose and its `segments`, each with `start_sec` (lane source time), `shift_sec`, `frames`, `correlation` and the `gap_sec` silence its step sits in; each applied plan's `timing_steps`: `at` (source seconds), `delta_sec` and the `quiet` span) | Written by `run_conversation_align` after a successful apply |
| Align reuse sidecar | JSON (`artifacts/alignment/reuse.json`) | `algo`, the input `key` a full `align_tracks` run left, `moved` (whether that run changed its own inputs), the align artifact's `artifact_sha256`, the run's `summary` and `skipped_reason`; a cache only, so a missing or corrupt one recomputes (`docs/pipeline.md`, `align_tracks` **Reuse**) | Removed before every full `align_tracks` run and written after it succeeds, except when reuse is off for that run (`align.realign`, an injected acoustic function) or the artifact is missing, and best-effort: an I/O error on it is logged, never fails the step (`edits/align_reuse.py`) |
| Clipped-onset sidecar | JSON (`artifacts/alignment/onsets.json`) | `algo`, the onset input `key` (clips, tracks without their mix fields, `sources`, timeline duration, the full file stamp of every media file, the FFmpeg build id, the dialogue lanes in order and `align.bleed_lag_tolerance_sec`) and the clipped `leads` that key's audio judgment found; a cache only, so a missing, corrupt or mismatched one recomputes (`docs/pipeline.md`, `align_tracks` **Reuse**) | Written after each clipped-onset pass that decoded, when the key is the same after the decode as before it and the FFmpeg build is known (no key, and no sidecar, for media outside the workspace; `align.realign` skips the read but still writes); best-effort: an I/O error on it is logged, never fails the step (`edits/align_reuse.py`, `edits/clipped_onsets.py`) |
| Transcript refine gate | JSON sidecar (`artifacts/transcript_refine_status.json`) | Agent gate after precorrect; `transcript_fingerprint` digests the reviewed word text, including cut words | Via `TranscriptRefineService` / `REFINE_GATE` (`edits.transcript_refine_status`), the same `ReviewGate` as the align gate |
| Studio announcement | JSON marker (`artifacts/studio-host.json`, mode 0600) | Ephemeral pointer written while a Studio serves the project (run id, pid, address, port, per-run token, and machine name for addresses clients cannot ping) so the CLI can hand its commands to that Studio (#1733). Removed on exit and may outlive a crash. With two Studios on one project the last to open writes it, and the other writes it again within a couple of seconds once it is gone or names a process on this computer that has ended. Handoff requires the named run to answer at a pingable loopback address. A same-machine Studio bound to 127.0.0.2 or a LAN address cannot be pinged. If its listener is reachable, the CLI refuses the command | Via `services/app/studio_host.py`; never read it for project state, never copy it with a workspace, and never log its token |
| Session sync / document log | **sqlite** (`session_sync/`) | DAW command authority | Extend `services/session_sync/`; do not invent parallel logs. Snapshot read-modify-writes (`append_and_apply`, `mutate_snapshot`, `reset`) are one `BEGIN IMMEDIATE` transaction for every table prefix. Write transactions use `util.sqlite_tx.immediate_transaction`. Lock order is the project lock (`ProjectWorkspace.transaction()`), then the sqlite write lock, never the reverse. Presence (`clients.meta`) is ephemeral in the same DB and is never journaled. Stores use a process-wide weak-value cache keyed by workspace incarnation, resolved database path, table family and variant: live service owners hold their handles strongly, and active websocket subscribers plus cross-process watchers pin both session journals until they unsubscribe or the watcher has stopped and joined. Once those owners release, idle project handles can be collected instead of accumulating for every project ever opened. This is connection lifetime management only; sqlite remains the durable authority. All stores sharing `artifacts/session/sync.db` use the shared connection initializer, which serializes WAL setup per database file within the process (dropping that in-process lock once the file is in WAL), runs the one-time switch with the busy handler off and retries it every 50 ms for up to 10 s while another process holds the lock (busy/locked), then restores the shared 5 s busy timeout (`util.sqlite_tx.DEFAULT_BUSY_TIMEOUT_MS`, applied by `util.sqlite_open.open_sqlite`, the one opener every sqlite store uses) for the store's writes, and skips switching modes when already in WAL before schema setup. `GET /api/session/meta` and `GET /api/project/meta` never parse the project or create `sync.db` / `document.db`: session meta reports the snapshot row's `updated_at_ns` and serialized-snapshot byte length as `mtime_ns` / `size` (not a WAL-aware file stat, since presence heartbeats and Acks write the WAL without a durable commit) and project meta reads `document.db`'s journal `server_seq` directly. sync.db and document.db stores share one process cache (`session_sync/log.py` `cached_sync_store`); read-only meta paths use `cached_sync_store_if_exists`, which never creates the file (it opens with a sqlite `mode=rw` URI with an empty authority, so a Windows UNC workspace works and even a concurrent delete from another process is not undone). Read errors on these meta paths go through `session_sync.service.best_effort_meta`: they report the store as missing, and a corrupt file logs one warning per resolved store path (re-armed after a successful read). Out-of-band mutations append an `ExternalMutate` row to `document.db` via `publish_document_changed`, so every announced change advances `server_seq` (#661). The document `commands` table is append-only: it grows with DAW edits, host/guest comment commands, system jobs (`ReviewGateService`, `ReviewService`, `services/media/*`, `services/record/*`, and `services/pipeline/service.py` — one `SystemMutation` row each via `submit_system`), and every remaining legacy MCP mutating tool call (one `ExternalMutate` row each). Every `{prefix}commands` table carries five nullable audit columns (`actor_kind`, `actor_author`, `outcome`, `file_before`, `file_after`) migrated idempotently on open via `PRAGMA table_info` + `ALTER TABLE` (`session_sync/schema.py:ensure_commands_audit_columns`, running inside `connect_session_db`'s bounded setup retry for both `create=True` and `create=False`); `DocumentSyncService.submit` and `submit_system` stamp them in the same `BEGIN IMMEDIATE` transaction as the command row (`write_command_audit`), while `sync.db`, `record_commands`, crash-recovered, and `ExternalMutate` rows leave them `NULL`. `actor_kind` holds `host_person`, `host_agent`, `guest_viewer`, `guest_commenter`, `guest_editor` or `system`; a row an earlier build stamped holds `host`, `agent`, `cli` or `guest`, which read as `host_person`, `host_agent`, `host_person` and a guest, and no reader branches on the old values. `actor_author` is `agent:<slug>` for a host agent (an older row holds `NULL`), a guest's display name or `share:<id>`, or a job's own name, and the same `agent:<slug>` string is the `author` of the history step and of the edit the agent made (for the stage cuts, `ApplyEditPlan` and `ProposeTighten`, set from the gate for an agent only). Authors are free text, so none of this changes the project file's shape. A stale `expected_file` precondition check raises `409 client_outdated` under `_journal_write_lock` after crash recovery and idempotency checks, before any project mutation or journal append, and discards a freshly created empty `document.db`. Nothing prunes, compacts or deletes it (`SyncStore.reset` wipes a store's commands, but only the record-session store calls it, in `services/record/service.py`). While a GUI socket is open, the GUI process's cross-process watcher (`services/document/cross_process_sync.py`) reads both journals' `server_seq` every 0.5 s through the same `cached_sync_store_if_exists` / `best_effort_meta` path as the meta routes (it never creates either file), and fans out a foreign advance through the in-process hub (#695). It adds no store. |
| **Review live approvals** | **sqlite** (`review_approvals` table inside `artifacts/session/sync.db`) | Per-share live episode approval (`share_id` primary key, `reviewer_label`, `reviewer_role`, `approved_edit_head_id`, `approved_audio_digest`, `approved_at`, `revoked_at`); never stored in `episode.sharecut` or undo history, never holds share tokens (#5998) | Via `services/collaboration/live_approval.py` (`ReviewApprovalStore`, `LiveApprovalService`) using the shared `open_store_operation` / `connect_session_db(..., schema=_SCHEMA)` / `register_workspace_store` / `store_access` / `immediate_transaction` helpers and `admitted_share_workspace` for guest reads/writes. Read paths use `create=False` and never create `sync.db` when absent. `approved_audio_digest` hashes audio-affecting layers (`sources`, `timeline` audio fields + `clips`, `mix`) so audio edits flip `approved` to `changed_since_approved` immediately (and Undo restores `approved`), while comments, show notes, chapters, and track label renames leave approval intact. Active share filtering fails closed and requires an active token-backed unpinned non-Listen share. Broadcasts `ReviewApprovalChanged` over `SessionHub` directly and via `CrossProcessWatcher` (covering share revoke/restore and out-of-process CLI/MCP clears). |
| **Share registry** | **sqlite** active + cooldown + pending-revoke + pending-repin + singleton `recording_key_secret` row | Globally unique public tokens (host-local now), the only store that holds a token; random per-share `id` (`EditDecision.author`), `kind` / `role` / `session_id` / `participant_id` / `deliver_listen` columns (`participant_id` and `deliver_listen` are added idempotently, and the additive `pending_revokes` and `pending_repins` tables are created on open when missing); one random 32-byte host installation secret for keyed recording identities | Use `services/collaboration/review_shares` + `services/collaboration/share_registry`; pin `PODCAST_SHARE_REGISTRY`; backup via `podcast review backup-registry`; do not hand-edit or fork a third index. `project_workspace` (active, cooldown, `pending_revokes` and `pending_repins` rows) names the episode folder. Callers pass absolute resolved paths; the registry stores the form `host_platform.to_stored` gives (relative to the home on an app-container host, so a row survives the container moving; the resolved path elsewhere) and decodes only where a row leaves it, refusing a value that is not absolute or, in a container, not under the current home. A row whose value decodes to nothing reads as absent: an active one keeps its slug reserved, a pending one is finalized by the sweep. Move rewrites all four tables in one `BEGIN IMMEDIATE` transaction (`rebase_workspace`) so every live link, reserved slug, restorable revoke and pending repin follows the folder. The folder's `shares.json` is not rewritten by a move. `pending_revokes` (additive, created with `CREATE TABLE IF NOT EXISTS`) holds a snapshot of each link revoked with `restorable_for` until its undo window ends and it is finalized, and `pending_repins` holds the previous version id of a Listen link repin until its compare-and-set undo window ends; see [share-tokens.md](share-tokens.md#restorable-revoke). Source admission checks trusted ancestry and private effective permissions on the parent and current main/WAL/SHM/journal family before SQLite open and each operation. New empty main files are private before SQLite receives their path; unsafe ACLs are refused without repair or source replacement. Privacy refusal before SQL does not close a healthy connection or checkpoint unsafe sidecars. Windows source storage requires local NTFS and private child inheritance. Privacy refusals on either platform use the coded `registry_not_private` error naming the path and the fix (never a SID). Backup syntax refusals use `registry_backup_invalid_path`; POSIX registry and backup identity guards use `registry_backup_integrity_changed`. Coded failures after publication report the published destination; cleanup never removes substituted entries. See [share-tokens.md](share-tokens.md#host-registry-sqlite). Secret initialization uses `util.sqlite_tx.immediate_transaction`; malformed secret data fails clip listing. A failed registry write closes the connection; the process-wide getter and each registry operation reopen from durable state before token lookup, including directly injected owners. Use `backup_to_new` in an existing trusted private directory: a private host-side WAL-safe SQLite disk snapshot, fixed-buffer descriptor stream, and atomic no-replace publication. Existing destination and sidecar names are refused. Backups preserve recording identity; deleting the registry or replacing it with another installation's registry resets it. Stop all owning processes before database deletion/restoration and restart them afterward; open connections retain the old database. Preserve the stopped old main/WAL/SHM/journal set and remove its sidecars from the restored name before installing the standalone backup. See [backup/restore](share-tokens.md#backup--restore). |
| Project `shares.json` | JSON sidecar | Per-episode share metadata keyed by share `id` (caps, `general_access`, `require_sign_in`, record `kind`/`role`/`session_id`, `deliver_listen`, revoked state); never a token or the workspace path, so a copied workspace holds no working link and the file cannot point a link at another folder | Via `ShareService` / `review_shares` APIs only; writes drop any `token` field and the host list joins tokens from the registry. Guest lookups read this sidecar on each request without parsing the project JSON; the separate in-process tile authorization cache holds only up to 16 immutable sets of review-version IDs keyed by project file revision |
| **Share identity** | **sqlite** users + ACL + sessions + passkeys | Restricted-share principals; verified-email merge | Use `services/share_auth/`; pin `PODCAST_SHARE_IDENTITY`; never commit OAuth client JSON |
| **Host prefs (cache)** | YAML (`~/.cache/podcast_mcp/prefs.yaml`) | Machine Whisper model (`whisper_model`) | `engines/models/whisper.persist_whisper_model` / `resolve_whisper_model`; also `PODCAST_WHISPER_MODEL` env |
| **Podcast shows** | YAML, one file per show (`PODCAST_CONFIG_DIR/shows/<id>.yaml`, mode 0600) plus a `.<id>.lock` file | The facts every episode of a show shares: channel pins (title, description, link, language, author, category, explicit, artwork, owner, copyright, season), the host roster, the hosting address template (`media_url`) and the `ledger` of episode numbers by episode guid. A file that cannot be read is named in the error, never treated as no show | `feed/show_store.py` (`ShowStore.create` / `update` / `number_for`) only: every change is a read-modify-write under the show's file lock and an atomic replace, so two writers lose no update. An episode links to a show by id (`EpisodeProject.feed.show_id`) or, with one show on the machine, needs no link. Never hand-write the YAML while Studio runs; see [podcast-feed.md § Shows](podcast-feed.md#shows) |
| **Grounded show notes & clip copy** | JSON (`artifacts/deliver/grounded_copy.json`) plus `artifacts/deliver/.grounded_copy.lock` | Pending, accepted, and rejected transcript-grounded show-note bullets (`bullet` / `link_callout` with timeline `at_sec`, `clock`, `source_quote`, and grounding issues) and approved-clip copy (`clip_id`, `title`, `post`, grounding issues) (#4459) | Written only through `feed/grounded_copy_store.py` (`mutate_grounded_copy`) under `util.project_state.grounded_copy_lock` via `write_text_atomic`; symlinks fail closed (`grounded_copy_unsafe_path`). Read-only feed (`feed/inputs.py`) and clip export (`clips/social.py`) readers ignore absent files and never create them. Accepted show-note bullets feed automatic `notes_html` without overwriting pinned `item.intro` or `item.notes` |
| **Segment library** | One folder per segment version (`PODCAST_CONFIG_DIR/segments/<id>/v<N>/`: `segment.json` and the audio files it names: FLAC when captured, any safe media file name when stored) plus a `.segments.lock` file | Reusable intros, outros, sponsor reads and stings: the audio, a layout relative to the segment start, level, role, ducking flag and optional chapter title and transcript, each file with its sha256. Copies, never links to an episode | `segments/store.py` (`SegmentStore.add` / `get` / `list` / `remove`) only: a version is staged and lands by one rename under the library lock. A read checks every audio hash and refuses a mismatch with `segment_hash_mismatch`. Insert copies each audio file into the project as `raw/segment-<sha256>.<ext>`, checked against that hash. See [segments.md](segments.md) |
| **Show kit library** | One folder per kit version (`PODCAST_CONFIG_DIR/kits/<id>/v<N>/kit.json`) plus a `.kits.lock` file | An ordered list of library segment ids with where each goes (1 to 32 entries) and no audio. A kit names segments, it does not copy them | `segments/kit.py` (`KitStore`) only: a version is staged and lands by one rename under `.kits.lock`. A `.sharecutkit` file carries a kit and the segment versions it uses between machines. See [segments.md](segments.md#show-kit) |
| **Desktop CLI offer** | Marker (`cli-tools-prompted-v1`) in Tauri's app config directory | Records that the packaged app showed its one-time native command-line-tool offer | Native desktop host only; the Install/Remove menu actions remain available |
| **Recent episodes** | JSON (`~/.config/podcast_mcp/recent_projects.json`; `PODCAST_CONFIG_DIR` moves it) | Home's list: up to 20 `{path, opened_at}` entries, newest first, one per resolved project file. On a host whose home is an app container (iOS, `app_container`), a project under that home is stored relative to it (`Documents/<name>/episode.sharecut`, by `host_platform.to_stored`) and made absolute at read (`from_stored`, the codec the share registry also uses), because the container's absolute path changes on every reinstall or update; at read an entry that leaves the home (a `..` segment, a symlink out, or an absolute path under the home) is dropped, never joined; any other path, and every path on a desktop host, is stored absolute. A convenience only: a missing or corrupt file reads as empty and a failed write never fails the open or create that triggered it; an entry whose path JSON cannot carry (a non-UTF-8 folder name on Linux, an unpaired surrogate on Windows) is never listed and never recorded, and leaves the file at the next save that rewrites the list (a record of another project, or a forget that removes one); the list read never writes | Via `services/app/recent_projects.py` (`record_recent` on create, open and pin; `GET`/`DELETE /api/projects/recent`); `POST /api/project/move` swaps the moved episode's entry (`forget_recent` old, `record_recent` new) after the folder rename; never store project state here |
| **Host relay config** | YAML (`~/.config/podcast_mcp/relay.yaml`), plus `relay_host_id` and `relay_lease.json` beside it | Relay connection, optional S3-compatible object store, and optional `ice:` STUN/TURN settings (`config/ice.py`); the install id; the enrolled lease and claim key (mode 0600, one relay and install) | Read through `config.runtime.load_host_runtime_config` (or `load_ice_config` for ICE only); the lease file is written only by `services/collaboration/enrollment.py`; secrets may be overridden by environment (`PODCAST_TURN_SECRET`, `PODCAST_TURN_PROVIDER_TOKEN`, etc.); minted TURN credentials are ephemeral and never persisted in `episode.sharecut`, `shares.json`, or `sync.db`; never commit a populated copy. See [host-online-relay.md § Access control](host-online-relay.md#access-control) and [recording-session.md § ICE and TURN relay](recording-session.md#ice-and-turn-relay-nat-traversal) |
| **Host diagnostics submissions** | JSON (`PODCAST_CONFIG_DIR/diagnostics_submissions.json`, mode 0600, with `.diagnostics_submissions.lock`) | Host pre-POST idempotency keys (`pending_post`, `ambiguous`, `accepted`, `terminal_failed`) keyed by `(relay_url, payload_digest)` and non-sensitive receipt fields (`status_url`, `support_reference`, `status`, `issue_url`), bounded to 50 entries and 37 days | Written and read only through `services/support/report_submission.py` under `hold_shared_file_lock` via `write_json_atomic(..., creation_mode=0o600)`. Reuses saved keys for `pending_post`/`ambiguous` entries through the 37-day tombstone window while `accepted` entries expire at 30 days. Never stores raw descriptions or ZIP bytes, never logs or exposes `idempotency_key`, and never auto-retries ambiguous losses on legacy relays without idempotency support |
| **Host diagnostics outbox** | Private app-data folder (`PODCAST_CONFIG_DIR/diagnostics_outbox/`: `outbox.json` mode `0600`, `.outbox.lock`, `payloads/<id>.zip` and `payloads/<id>.txt` mode `0600` in mode `0700` dirs) | Explicitly opted-in offline diagnostics reports (`saved`, `sending`, `received`, `published`, `uncertain`, `needs_attention`, `expired`, `cancelled`), immutable `ConsentRecord`, `payload_digest`, pre-POST `idempotency_key` (cleared on settlement), and non-sensitive receipt metadata (`support_reference`, `status_url`, `issue_url`). Bounded to 10 pending entries, 50 total entries, 25 MiB, 7-day pending TTL (never extended by retries), and 30-day receipt/history TTL | Managed only by `services/support/diagnostics_outbox.py` (`DiagnosticsOutboxService` + `DiagnosticsOutboxWorker`) under `hold_shared_file_lock` with fail-closed OS privacy verification via `util.registry_privacy` (`outbox_storage_not_private` on unsafe permissions, symlinks, reparse points, or extended ACLs). Never stored in project folders, browser storage, or guest surfaces; never created on empty meta reads. Local `payloads/<id>.*` files are purged immediately on acceptance, cancellation, expiry, or local discard (plus orphan cleanup on startup/sweep); `idempotency_key`, raw description, and local paths are never returned by APIs or logged |
| **Relay usage counters** | SQLite (`PODCAST_RELAY_USAGE_DB`, optional) | Bytes proxied this UTC month per install, legacy host id and legacy address, for the relay's caps | Written only by `podcast_relay/usage.py` in the relay process, every 10 s and on shutdown; unset keeps the counters in memory; a new month clears it. See [host-online-relay.md § Caps](host-online-relay.md#caps) |
| **Tunnel status** | JSON snapshot per tunnel (`~/.cache/podcast_mcp/tunnel/<key>.json`, and `<key>-studio.json` for the tunnel Studio runs in-process, which also holds `<key>-studio.lock` while it serves; `PODCAST_MCP_CACHE` moves them; `<key>` = first 16 hex of sha256 of `host_id` and relay URL) | The live `podcast tunnel` phase, relay host, public URL, share count, redacted reason, next retry time and the writing process id (`pid`, never served to the GUI), refreshed every 15 s, for the host GUI's `tunnel.status`. Independent of `--config`, so the GUI always finds it; different hosts or relays never share a file | Write only through `TunnelStatusTracker` (`StatusFileListener`, atomic) at `tunnel_status_path(cfg)`; read through `read_tunnel_status`, which merges every file (best state wins). Never holds a token. Ephemeral runtime state, deletable at any time: no file reads Off with relay settings and Not set up without. A clean exit (SIGINT, SIGTERM or any exit but a failure) writes a final `stopped` phase. A file outlives a killed tunnel, so the reader derives its state from the phase, whether the `pid` still runs and the age of `updated_at`: a live file whose process is gone reads Off, one older than 45 s reads Offline, and any file older than 10 minutes reads Off and is deleted by that read (idempotent; a reader that loses the race or cannot delete still reads Off; a live tunnel rewrites its file on the next heartbeat). See [host-online-relay.md § Tunnel status](host-online-relay.md#tunnel-status) |
| Waveform pyramids | Binary `.wfpk` files (`artifacts/peaks/{kind}-{id}.{key}.wfpk`) | Derived min/max/RMS cache per media file ([waveform.md](waveform.md)); the key hashes the media's workspace path, size, mtime, format version, and build revision. For media with several audio streams the key also hashes a first-audio-stream term (#2110), so pyramids decoded from the default stream are rebuilt; single-stream keys are unchanged. Build revision 2 invalidates earlier short decode results without changing the `.wfpk` reader format | Deletable at any time (rebuilt on demand). Write only through `engines/waveform_pyramid` (atomic temp + `os.replace`). `artifacts/peaks/.waveform.lock` coordinates reuse, publication, corruption cleanup, pruning, and GC across processes; it stores no cache state. Corruption cleanup validates the current file under that lock before deleting, so it preserves a valid concurrent replacement. Production builds prune only when a fresh media stat still names their key, keeping that key and one previous key. `services/media/waveform.gc_pyramids` refreshes saved live refs after acquiring that lock, then drops week-old orphan `.wfpk` files. The refresh does not serialize project writes |
| Audition play cache | WAV files (`artifacts/play_cache/*.wav`) | Derived audition and compose output from `podcast play` and the play MCP tools; a file's last use is its mtime. Not authoritative | Deletable at any time (rebuilt on demand). Write only through `PlayService`. Every WAV is written whole or not at all, and a processed segment (`seg_<track>_<start>_<end>_<digest>_<hash>.wav`, named by its exact window) is read back only when it is a complete WAV of the window's length. A processed rerender replaces its own window and keeps the track's other windows only when the fresh bytes equal the cached ones and no source is newer than those files; otherwise (or when the render fails, or a source was rewritten while it ran) it deletes the track's own files. The cache key includes the room-tone pool and recorded bed a clip's timing holes fill from. Files are matched by track id, not by substring, but extract names cut the id to 40 characters, so a track sharing those characters can lose its extracts to a rebuild, never a stale serve. `artifacts/play_cache/.cache.lock` coordinates lease refresh and eviction across processes (30 s timeout); it stores no cache state. Eviction keeps files younger than the minimum eviction age and the outputs in use, and drops the rest past the age and file-count limits. A lookup skips the eviction scan while the directory is unchanged (mtime) and the last scan, which evicted nothing, was under 60 s of process uptime ago, so eviction after age, count-cap and protection changes can lag by up to 60 s of process uptime |
| Review publication staging and failure quarantine | `artifacts/review/.staging-review-*`, `.failed-review-*` | Complete review WAV/MP3 media is promoted atomically with a no-replace rename while holding `project_commit_lock`; the WAV is hashed outside that lock through a pinned descriptor and checked by file identity after promotion. The owned, non-shared-writable review root is validated before media writes; each stage is mode 0700 and holds an active directory lease. Cleanup uses pinned descriptors. Outside both project locks, each publish streams all review entries in O(N) time, retains at most 32 oldest eligible names, and deletes at most 32. Private stages or owned, identity-matched quarantines older than 24 hours are reclaimed; active stages are skipped regardless of age. Untrusted markers, writable review roots, legacy and mismatched entries require manual inspection. A review root another user owns or can write, or a stage that is not private, is refused with the coded `review_artifacts_not_private` (`util/review_privacy_error.py`): the host's message names the folder and the `chmod` or ownership fix, a guest reads a fixed path-free line. Review publishing through CLI, MCP and share surfaces is unavailable on Windows: the current safe path needs descriptor-relative traversal and an atomic no-replace directory rename, and no equivalent Windows implementation has been validated. `stage_version` resolves the source mix (premix/mastered) before checking for that platform support, so a missing or stale mix always reports its own portable error first, even on Windows; the platform refusal only fires once a mix is actually available to stage. `desktop.yml`'s `project-commit-lock-windows` job runs `tests/test_project_commit_lock.py`, `tests/test_history.py` and all of `tests/test_review_versions.py` on Windows (tests that stage media skip there via `requires_safe_cleanup` / `requires_safe_failed_cleanup`) so this fails-closed behavior is checked on the real platform, not just simulated. | Do not reference staging or quarantine paths from project JSON |
| Review timeline snapshot (#3605) | `artifacts/review/<id>/timeline.json` | The guest-sanitized ProjectView (tracks, clips, effects, envelopes, render status, chapters, pending and applied edits, transcript with the superset of words) as it stood when the version was published, with its `timeline_duration_sec`. Written only by `ReviewService.publish` through the stage's pinned descriptor at mode 0600 inside the 0700 version directory, before the WAV is hashed, so a failed write discards the stage. Immutable; deleted only with the version (Listen-link frozen versions — one WAV and MP3 per distinct minted export — are never pruned). It holds transcript text, so it is never served as bytes: each read re-runs `sanitize_guest_project_view` for the guest's role. Comments and history groups are not stored (comments are live; the history head is the live one). Pinned Viewer and Commenter links are served it by `share_daw_project_view`, `daw/document/state`, the WebSocket hello and `timeline_duration_sec`. Unpinned links, Editors and the host stay live. An unavailable registered version or missing, unreadable or invalid snapshot refuses the pin at admission with 409 `frozen_review_view_unavailable`. A snapshot over the 64 MiB read cap is skipped at publish (a warning is logged), so pinned review of that version is unavailable. Not a field of `ReviewMixVersion`: no project-format change | `review_versions.stage_version` / `version_timeline_snapshot`, `frozen_view.py` only | Do not read or edit it from project JSON; do not copy it into exports, feeds or object storage (only `mix.mp3` is uploaded) |
| Extracted room-tone beds | WAVs under `raw/room-tone-extracted/` and `timeline.tracks[].room_tone_origin` plus `room_tone_auto_extract_disabled` | The origin stores source path, SHA-256, range, source metadata, extractor revision, bed SHA-256 and validation measurements. Workspace-relative source paths survive relocation. Reuse and registration verify source and bed contents. A changed bed is refused, and existing artifacts are never overwritten. Explicit removal persists true intent in the track, absent on older files or normal automatic eligibility; successful explicit extraction clears it. History restores bed and intent together. | Registered through `RoomToneBedService` in one undoable mutation, or by the `ExtractRoomToneBed` command (and removed by `ClearExtractedRoomToneBed`, which leaves the WAV and the `room-tone-{track}` source; fills baked into mutes keep their copy, fills under timing holes follow the track's bed, and the next pipeline run with `room_tone.extract_bed` on cuts a bed again), or by the `extract_room_tone_beds` pipeline step (`room_tone.extract_bed`) in the run's `after extract_room_tone_beds` history entry; a run cancelled after a bed was written leaves an unregistered WAV under `raw/room-tone-extracted/`, which is content-keyed and harmless. Historical bed files remain for undo and redo. Recorded or manually assigned beds have no extraction origin and are preserved. |
| Gate fill | FLAC (`artifacts/gate_fill/{track_id}_{digest16}.flac`) + reuse sidecar (`artifacts/gate_fill/reuse.json`) + `timeline.tracks[].gate_fill` in the project JSON | Derived per-track fill on the media's clock from `fill_gate_holes`: room tone inside each source-gate hole (digital-zero or lossy/dithered plateau, #5587), digital silence elsewhere ([audio-engineering.md § Gate fill](audio-engineering.md#gate-fill-fill_gate_holes)). The name hashes the holes, the fill audio and the fade, so a rerun with the same media and settings reuses the file, and files an older history snapshot names are never overwritten. `gate_fill` records the media's size and mtime and, for media with several audio streams, `audio_stream: 0`; render ignores the fill once the size or mtime change, or when such media has a fill whose `audio_stream` is not 0. `artifacts/gate_fill/reuse.json` (`edits/gate_fill_reuse.py`) caches per-track `GateFillResult` entries keyed by `ALGO_VERSION` (rev 2), `track.id`, `fade_ms`, FFmpeg build, media stamp, and room-tone bed/VAD inputs plus the fill FLAC's `[size, mtime_ns, ctime_ns]` stamp so unchanged tracks (including 0-hole tracks) skip measurement across runs; it is cache-only and deletable at any time | Written only by the step through the pipeline's history save (`reuse.json` written atomically best-effort by `fill_gate_holes_with_reuse`, cleared when `gate_fill.mode` is `off`); undo restores the previous `gate_fill`. Files are not pruned, so undo and redo stay playable |
| Reconcile reuse sidecar | JSON (`artifacts/reconcile/reuse.json`) | `version`, input `key` (dialogue/transcript media, fill, bed, source, and fresh-stem 5-element `[dev, ino, size, mtime_ns, ctime_ns]` `file_stamp`s, `audio_state_fingerprint`, `AnalysisPolicy`, FFmpeg build, `render`/`gate_fill` config, tracks without `balance_basis`/`fader_db`/`proxy`, clips, sources, chains, envelopes, applied edits, timeline duration, transcript words, and `combined_transcript` digest), `mode` (`reconcile`, `flag`, or `suggest`), and converged counts (`suppress_count`, `unsuppress_count`, `reattribute_count`); cache only, deletable at any time (`docs/pipeline.md`, `reconcile_transcript`) | Removed before every full `reconcile_transcript` pipeline run (and when `transcript_mode` is `off`) and written atomically best-effort by `edits/reconcile_reuse.py` when `reconciliation_stale` is false, `last_reconciliation_hash` matches, `evidence_skipped` is empty, and file stamps did not drift mid-run; symlinked paths fail closed |
| Explicit precorrect result artifacts | Versioned JSON (`artifacts/precorrect/reports/v1/<report_id>.json`) | The full correction outcome; command journal and history carry bounded references | Atomic write before the edit commit; a committed report is never overwritten by a later edit. The latest pipeline report remains separate. Retain artifacts referenced by history or the command journal; no automatic deletion of orphaned results. If details are missing, the edit and its replay remain valid; retry reading only. |
| Media import batch staging | Temporary directory (`artifacts/.uploads/import_<batch_id>/`) with per-item `<item_id>/item.json` + audio file and `.parts/<uid>/` chunks | Ephemeral off-lock staging for Studio host and Editor guest media imports (`stage_only=true&batch_id=...`). Each item is streamed, probed (`ffprobe`, untrusted), SHA-256 hashed, and validated before `ImportMediaBatch` publishes into immutable `raw/` files in one history step | Managed only by `services/media/import_staging.py` and `services/media/media_store.py`. Never referenced by `episode.sharecut` or history snapshots. `DELETE /api/media/upload/{batch_id}` (and guest `/api/review/{token}/daw/media/upload/{batch_id}`) removes only the named uncommitted batch directory and never touches `raw/`, other batches, or committed history. Post-commit cleanup is best-effort; crash recovery (`journal_saved_command`) and idempotent `ImportMediaBatch` retries also reclaim any leftover committed batch directory; stale abandoned batches expire through `sweep_stale_uploads` |
| Precorrect reuse sidecar | JSON (`artifacts/precorrect/reuse.json`) | `version`, input `key` (merged `TranscriptContext`, `AnalysisPolicy`, FFmpeg build, `audio_state_fingerprint`, `render`/`gate_fill` config, dialogue/transcript media, fill, bed, source, fresh-stem, and existing-stem 5-element `[dev, ino, size, mtime_ns, ctime_ns]` `file_stamp`s, tracks without `balance_basis`/`fader_db`/`proxy`, clips, sources, chains, envelopes, applied edits, timeline duration, transcript words, and whenever `speaker_id.mode != "never"` (including `"auto"`), speaker-ID config, model `file_stamp`, and `artifacts/speaker_profiles` file stamps), `moved` (true when inputs changed or glossary/cross-track edits applied), `report_sha256` (`artifacts/transcript_precorrect_report.json`), and `summary`; cache only, deletable at any time (`docs/pipeline.md`, `precorrect_transcript`) | Removed before every full `precorrect_transcript` pipeline run and written atomically best-effort by `edits/precorrect_reuse.py` when file stamps did not drift mid-run and `transcript_precorrect_report.json` is a regular file; reuse hits require `moved: false`, verify `report_sha256`, and still mark `REFINE_GATE` pending; symlinked paths fail closed |
| Render caches + hash sidecars | WAV + hash files (`artifacts/tracks/{id}.wav` + `{id}.hash`, `artifacts/premix.wav` + `premix.hash`, `artifacts/mastered.wav` + `mastered.hash`) | Derived audio. Each `.hash` fingerprints what its WAV was built from, so render status, export and review publish know when to rebuild or refuse. Fingerprints are listed under [Render hash sidecars](#render-hash-sidecars) | Deletable at any time (rebuilt on demand). Write only through `engines/play_audit` helpers and the pipeline steps; stems, premix and master swap in whole via a sibling temp + `os.replace` (`util.atomic_render.render_atomic`), each dropping its `.hash` before the swap and rewriting it after (#356). Every writer holds the `artifacts/render.lock` coordination file (stores nothing; #482). Never hand-edit |
| Export render record | JSON (`artifacts/export_render.json`) | Edit head the last canonical export rendered from, `export_id`, `finished_at`, `applied_settings` (saved loudness target/limits & format evidence), `mastered_sha256`, plus size and mtime of each audio file it wrote, and optional per-file `audio_inputs` (SHA-256 of source identity, `mastered.hash` when exporting `mastered.wav`, `ExportFormatSpec`, metadata, and FFmpeg build tag for encoded formats) and `audio_ctimes` for per-format audio reuse across reruns; derived, deletable (the listing then shows canonical audio as current). Malformed or absent optional reuse fields fall back to a cache miss without invalidating the core record. Each export rewrites it, keeping files an earlier export at the same head wrote that are unchanged | Written only by `export_episode_deliverables` after publication, under the caller's `render_lock`; never copied with a workspace (`artifacts/` is in `WORKSPACE_COPY_IGNORE`) |
| One-off variant exports | Immutable bundles at `export/variants/{sha256}/` with `audio.{ext}`, a measured master QC record and a bundle receipt | Derived from a positively verified current premix, target, mastering settings, encoding specification and measured QC inputs. The 64-character directory key captures source and encoder identity; each registered output is checked by digest and byte length before it is listed or opened. Historical valid bundles remain readable and report `current=false` after source changes or when currentness evidence cannot be read. | Written to a unique sibling staging directory and committed as one no-replace directory rename. A failed attempt removes only its own staging directory; unknown old staging directories are not reaped. This is derived export storage, not project JSON or a mutable latest-target pointer. Only `audio.*` files from complete valid bundles enter the existing export-file inventory. One typed admission validates every receipt field, source digest, canonical format, passing QC verdict, sidecar and registered file. Parent and stage descriptors remain pinned through publication. Failed stages move into an owner-private quarantine before identity verification and deletion; substituted or ambiguous entries are restored or retained. Cleanup never removes a committed bundle, including after a sync error. Visible parent or stage changes refuse publication. These checks do not secure external path-based FFmpeg writes against arbitrary same-user interference. Generation requires Linux/macOS descriptor operations; Windows refuses before staging or rendering with `export_variant_storage_invalid`. |
| Combined audition waveform | PNG (`artifacts/diagnostics/combined_waveform_<sha256>.png`) | Derived, deletable host diagnostic. The report carries the requested time window and lane evidence. The filename identifies the complete PNG bytes. | Hash and atomically publish the finished PNG. Equal images share a path. A different image keeps any earlier report's PNG available until the artifact is deleted. |
| Fresh audition lane plots | PNGs (`artifacts/diagnostics/<track_id>/<plot>_<sha256>.png`) | Derived, deletable host diagnostics from the requested render window. Current and Suggested images retain their own content identity | Publish complete files atomically. Rendered audio is private scratch and is removed before the response. Neither branch of a comparison updates saved stems, project state, or history |
| Audition play cache lock | `artifacts/play_cache/.cache.lock` | Coordination file for the generated audition WAV cache (`PlayService._play_cache_dir` pruning and lease refresh). It stores no cache state; the WAVs it guards are derived and prunable | Take it only through `hold_shared_file_lock`; times out after the play-cache lock timeout. Deletable when no process holds it |
| Relay registry (future) | sqlite/Postgres on DO | Multi-host UNIQUE allocator | Same schema + claim API implementing `ShareRegistryProtocol`; see [share-tokens.md](share-tokens.md) |
| Recording session | share registry + `shares.json` (`kind` / `session_id` / `role` / `participant_id`) + `artifacts/record_session_summaries.json` + prefixed tables in `artifacts/session/sync.db` | Record **links + lobby/consent + local OPFS keepers + mix-minus + chunk ACK + timeline landing + live comments + room-tone beds + post-session upload recovery** shipped. The room's `target` (where the session lands) lives in the record snapshot and is mirrored alongside takes (timing, pauses, consent rosters), participants (including `removed`, `consented_wall_ms`, and `consented_takes`), `track_choices`, and `landed_origin_s` (recorded when an `end`-target session lands so late recovery stays anchored even after later sessions or outro clips land) in `artifacts/record_session_summaries.json` (updated on Stop, participant removal/consent, track choice, room revoke, and before a new room resets `sync.db`, never overwritten by an empty snapshot) so recovery links and session-scoped landing work after a room ends or a later room opens. The session number lives in the project JSON as `editorial.record_sessions[]`, so undoing a session's first land frees it. Insert and replace sessions stage on `editorial.session_suggestions[]` instead of the timeline. Landing hashes keepers outside the project lock (#365). Guest OPFS beds stay local until Accept; host ingest is `kind=room_tone`. Beds land atomically at `raw/room-tone/{session}/{participant}-{sha12}.wav` on `track.room_tone` (a retake gets its own file, each landed bed keeps its raw file and none is pruned yet; the earlier `raw/room-tone/{session}/{participant}.wav` and the older shared `raw/room-tone/{participant}.wav` paths still resolve for projects that used them). Upload rows retain `land_failed_ns` and optional `land_conflict_reason` (`partial_already_placed` / `suggestion_closed` / `room_tone_replace_needed` / `room_tone_kept`), and a room-tone row an opaque `input_device` (additive nullable column, added to an old store when it opens; NULL for an old client; a hash salted with the session and participant ids, so it is not comparable across sessions, and a resend of the same bytes without one keeps the stored value). The additive table `record_room_tone_landed(session_id, participant_id, file_sha256, input_device, landed_ns)` is written when a room-tone row lands, is not deleted by a revoke, and tells landing which microphone the track's bed came from for landing retry and host conflict resolution (sending the same final room-tone file again clears both on a failed, unlanded row so the land retries), plus `expected_parts` for finalized WAVs, declared by current clients or inferred from the final sequence for older tabs. OPFS write failures latch a local-capture warning. Open keeper segments write in place through a per-segment worker's `createSyncAccessHandle` (flushed every 2 s), so a hard tab kill leaves recoverable PCM; browsers without it fall back to `createWritable()`, committed only on close. Keeper metadata records the trusted join offset, explicit `complete` state, `clippingRegions` (segment-relative sample-peak clip spans from the encoder), and SHA-256 plus byte length for newly finalized WAVs; only explicit `complete:true` files are uploadable. Pending segments require successful finalization or explicit settled recovery. Metadata without boolean completion stays unreadable and its WAV remains available for partial export. Readable pending PCM can be recovered explicitly and atomically, while zero-byte or malformed files remain available for export with an accurate loss message. Incomplete local WAVs do not block Leave after complete segments upload. A finalized local WAV is reclaimed only after fresh `file_ack` + confirmed `landed` and a match among the local WAV, metadata fingerprint, and host status; unverified or mismatched WAVs stay available for download. A pending `complete: false` WAV is never reclaimed. Metadata-free WAVs become eligible after seven days; settled-room upload polling launches bounded origin-wide cleanup across prior rooms without awaiting it on the status/upload path. `Sharecut Recordings/.keeper-cleanup.json` checkpoints a bounded directory stack/retry queue per item, with 64-step slices, budgeted prefix replay on restart, 30 s continuations, retry backoff up to 30 min, and hourly full wraps. The per-segment `.json` pruned marker reserves its index. Capture streams and recovery downloads hold the shared origin deletion lock; metadata/age checks, marker publication and removal require its exclusive lock, so held candidates remain unmarked. Any pending/finalized/unreadable metadata prevents age cleanup; no Web Locks means no deletes. The metadata JSON remains as the monotonic segment marker and distinguishes reclaimed, pruned, and missing slots for upload and recovery. Host Start and recorded-guest Accept are blocked until a disposable OPFS write/close/remove preflight succeeds; unavailable OPFS is a safe block with a compatible-browser retry control, not an upload-only fallback. A guest rejoining between takes must preflight and consent again. Landing is not a cross-store transaction between the upload rows in `sync.db` and the project JSON commit, so a re-ACK or revoke racing that commit is compensated by a `record_land_rollback` mutation that reverts the stale item's project registration rather than marking it landed (a rollback that fails is persisted in `record_land_rollbacks` in `sync.db`, retried by a later land (failed retries back off exponentially, up to 30 min), and purged on take discard or room revoke, under the room's land lock); land and discard are serialized across processes by `artifacts/record/land-<session_id>.lock`, which only coordinates and stores nothing, is deleted when the room is revoked unless a land still holds it, and times out after 120 s with `RecordLandingError` "land in progress" (the ACK auto-land records it as land-failed for Retry) (see [recording-session.md § Timeline landing](recording-session.md#where-state-lives)). | No new sqlite file or host sidecar. The participant lease table (`record_participant_leases`) holds share ids and lease hashes, never a token or a digest of one ([recording-session.md § Participant leases](recording-session.md#participant-leases)). Guest/host keepers live in origin-private OPFS (`Sharecut Recordings/`). WebRTC Signal is ephemeral hub fanout. Chunk ACK + `join_offset_ms` + take tombstones (the host snapshot derives `takes[].discarded` from them on read; nothing is stored) + deferred land rollbacks + live comments: [recording-session.md](recording-session.md#where-state-lives) `record_upload_files.land_conflict_reason` also carries two room-tone waiting values, `room_tone_replace_needed` (a later session's bed waits for the host, with `landed_ns` and `land_failed_ns` empty) and `room_tone_kept` (the host kept the current bed; terminal until the person records again); no migration, and neither is retried, failed or re-armed. |

Minting, restoring, or revoking recording-room links takes a per-workspace
thread lock and a cross-process lock at `artifacts/record/room.lock` after
workspace admission. Recovery link creation holds the same workspace lease
from eligibility through publication. Record landing admits the workspace
before taking its room's land lock and keeps the lease through the recovered
origin sidecar and result. The room lock wait is capped at 30 seconds. The CLI
names the record room lock when that wait expires. HTTP and MCP return
`project_busy`.

Render semantics revision 16 invalidated stems and play segments that could apply
decision labels during rendering (the current revision is `RENDER_SEMANTICS_REV` in
`engines/timeline_render.py`). Rendering now consumes published clip and mute
state; the cut owner completes and assesses every application before publication.
Connected component expressions are
transient render inputs, not a new durable store or project format. Existing
render hashes include the revision and reject older audio.

Ordinary replace-existing file writes use `util.atomic_file` for a unique
temporary file on the destination filesystem, file fsync, replacement, and
best-effort directory fsync. JSON/text/copy
policy stays in `util.atomic_json`, which every project sidecar write uses (`write_json_atomic` takes object or list payloads and a `creation_mode`: private `0o600` by default, `0o666` for `shares.json`, which follows the umask); external renderers and reviewed media keep
their temp naming, validation, and pre-replace hooks. Record upload parts still
register in sqlite before publication, and assembled files are marked only
after publication. Directory swaps and no-replace files keep their separate
transaction rules.

Vocabulary status reads reuse at most 16 immutable saved project metadata revisions
in process, keyed by the canonical path and project/history-index device, inode,
size, mtime and ctime (missing index is a distinct state). Cache misses use the
existing project/history validator. All merged context YAML is read on every call;
this cache creates no durable store or coordination file. An unreadable cache signature
falls back to an uncached validated load. Nonempty saved history still skips adoption;
required history-index read errors still propagate.

Removed transcript words live in `transcripts.per_track[].archived_words` in the existing episode project. Each recording transcript owns its archive. History snapshots preserve it with active words and clip geometry, so save/reload and undo/redo do not depend on a new cache or sidecar.

Project commit and render contention diagnostics are ephemeral exception data.
They add no durable store or lock-file contents. The host CLI can show the measured
file-lock wait and, on Linux, a best-effort `/proc/locks` holder PID snapshot.
Activity, lock hold duration, and remaining time are unavailable. Shared and guest
error projections keep their fixed path-free messages. See
[Debugging the CLI](setup.md#debugging-the-cli) for retry guidance and platform limits.

## Data roots

A host whose `HostPlatform.can_host_tunnel` is false (iOS, unknown) never writes a Studio tunnel file under the tunnel status directory (`<cache>/tunnel`).

`HostPlatform.data_roots(home)` in `util/host_platform.py` defines the default location of every host-local store; a `PODCAST_*` override still wins. The desktop rows (macOS, Linux, Windows, the generic rows and the fail-closed unknown row) keep the paths named throughout this catalog. The iOS row keeps the same stores inside the app container, which is `HOME`:

| Root | Desktop | iOS |
|------|---------|-----|
| config (`PODCAST_CONFIG_DIR`, `relay.yaml`) | `~/.config/podcast_mcp` | `Library/Application Support/ShareCut` |
| state (share registry, share identity) | `~/.podcast_mcp` | `Library/Application Support/ShareCut/state` |
| cache (`PODCAST_MCP_CACHE`, models, tiles) | `~/.cache/podcast_mcp` | `Library/Caches/ShareCut` |
| new episodes (`PODCAST_WORKSPACE_ROOT`) | `~/ShareCut` | `Documents` |
| exports and support bundles | `~/Downloads` | `Documents/Exports` |
| sidecar and engine logs | `~/Library/Logs/ShareCut Studio`, `~/.local/state/SharecutStudio` | `Library/Logs/ShareCut` |

### Decision: Share tokens stay in private storage

<!-- decision
id: D-tokens-stay-in-private-storage
status: accepted
date: 2026-11-14
decided-by: calebn
evidence:
- #3871: the owner approved, on 2026-11-14 in the project chat, keeping review share tokens out of the Files-visible Documents folder and in private app storage
- The #3810 audit found the registry already under Application Support on iOS, with absolute workspace keys that go stale when the container moves
enforced-by:
- tests/test_host_data_roots.py::test_no_private_root_sits_inside_a_folder_the_person_can_open
- tests/test_share_registry_workspace_keys.py::test_links_survive_the_container_moving
- tests/test_share_registry_workspace_keys.py::test_an_edited_sidecar_cannot_redirect_or_re_arm_a_link
- tests/test_share_registry_workspace_keys.py::test_a_new_sidecar_row_names_no_workspace_and_no_token
- tests/test_ios_sim_proof.py::test_a_registry_or_credential_file_in_documents_fails
- tests/test_share_tokens_at_rest.py::test_a_used_project_and_its_exports_hold_nothing_derived_from_a_link
- tests/test_share_tokens_on_the_wire.py::test_review_guests_receive_nothing_derived_from_each_others_links
- tests/test_share_tokens_on_the_wire.py::test_record_guests_receive_nothing_derived_from_each_others_links
- tests/test_record_ws.py::test_a_removal_with_no_known_link_closes_every_invite
-->

A share token, and the secret that keys recording identities, live only in the share registry and the share identity store under the state root. No state, config, cache or log root sits inside the folder of projects or the exports folder, on any host row. The Files-visible `shares.json` holds no token and no workspace path, and the registry, not the sidecar, decides which folder a token opens. On an app-container host the registry names a project relative to the container, so links survive a reinstall that moves it. The state root is included in device backup by default; excluding it is an open product question. The project folder knows a link only by its share id. The share id is 12 hex characters of a `uuid4` (48 bits), is not a credential, and never authorizes anything: possession of a token is proven only by the registry lookup on each request. Record participants are bound to the share id in `record_participant_leases`, guest client ids are `guest-<share id>-<suffix>` and `rec-<connection id>`, and an unnamed guest is called `Guest`, so no byte of the project folder, the exports folder or the diagnostics bundle holds a token, a prefix or word of one, or a digest of any of those. The lease table and the owner's one-time steps are in [recording-session.md § Participant leases](recording-session.md#participant-leases). The closure invariant is a guard on the model, not an upgrade feature: every removed non-host participant has a lease row, and a removal that cannot be attributed to a link closes the room.

The private-directory walk for the share registry (`util/registry_backup_posix.py`) stops at the row's `trust_root`: nothing above it is checked on iOS, where the ancestors of the container belong to the OS. Every directory from the container down is still checked. Desktop rows have no trust root, so the walk runs to `/` as before.

## When to extend which store

| Need | Prefer |
|------|--------|
| Undoable episode / transcript / clip / comment edits | `ProjectWorkspace.mutate` → project JSON + history |
| Podcast listing pins, guid and first export time | `EpisodeProject.feed` through the `SetFeedField` / `ClearFeedField` document commands ([podcast-feed.md](podcast-feed.md)). Facts, notes and drift are computed on read and never stored; the feed file is a derived export |
| Podcast show facts shared by every episode (channel title, description, artwork, hosts, hosting address, episode-number ledger) | `PODCAST_CONFIG_DIR/shows/<id>.yaml`, one file per show, through `feed/show_store.py` (`ShowStore`). Each change is a read-modify-write under a file lock (`.<id>.lock` beside it) and lands by atomic replace. The episode stores only the show's id (`EpisodeProject.feed.show_id`); with exactly one show on the machine it needs no link ([podcast-feed.md § Shows](podcast-feed.md#shows)) |
| Reusable segments (intros, outros, sponsor reads, stings) | `PODCAST_CONFIG_DIR/segments/<id>/v<N>/` through `segments/store.py` (`SegmentStore`), one library lock and an atomic rename per version; a `.sharecutseg` file carries one segment between machines ([segments.md](segments.md)) |
| Show kits (an ordered list of library segments and where each goes) | `PODCAST_CONFIG_DIR/kits/<id>/v<N>/kit.json` through `segments/kit.py` (`KitStore`), one `.kits.lock` and an atomic rename per version; a `.sharecutkit` file carries a kit with its segments ([segments.md](segments.md#show-kit)) |
| Append-only DAW / document commands, session authority | `services/session_sync/` sqlite (`artifacts/session/sync.db`) |
| Public ID that must be unique + cooldown / reuse policy | Share registry pattern (`services/collaboration/share_registry.py`) |
| Per-episode share caps / version binding / general access | `artifacts/review/shares.json` via ShareService |
| Record-session roster / consent / takes | `services/record/` on prefixed `SyncStore` tables in `artifacts/session/sync.db` ([session-sync.md § Recording session](session-sync.md#recording-session)). Every take requires an explicit `consented_participant_ids` list. Missing or null rosters fail snapshot validation |
| Record-session chunk / ACK manifests | `services/session_sync/` sqlite — dedicated tables ([recording-session.md](recording-session.md#where-state-lives)) |
| Record-session live comments | `record_live_comments` in `artifacts/session/sync.db` (includes nullable `visibility` column: `"everyone"`, `"hosts"`, or `NULL`; [recording-session.md](recording-session.md#live-comments)) |
| Restricted ACL, sessions, magic links, passkeys, agent credentials | `services/share_auth/` → `share_identity.sqlite` |
| Machine-wide ASR model choice | Cache `prefs.yaml` (`engines/models/whisper.py`) |

Show files use UTF-8. An unreadable file remains in place and is reported in the podcast listing. Other readable shows remain usable.

**Anti-pattern:** a new ad-hoc `*.json` index or one-off DB under `~/.podcast_mcp/`
or `artifacts/` without updating this catalog, AGENTS.md, and tests.

## Code pointers

| Concern | Module |
|---------|--------|
| Project load / history commit | `services/app/workspace.py` (`ProjectWorkspace`), `project/store.py` (`ProjectStore`), `project/invariants.py` (`validate_project_invariants`, `ProjectInvariantError`), `project/history/session.py`, `project/history/rollback.py` |
| Session sync sqlite | `services/session_sync/` (reference for sqlite access patterns) |
| Share UNIQUE pools | `services/collaboration/share_registry.py` (`ShareRegistryProtocol` / `SqliteShareRegistry`) |
| Share create / lookup / revoke / registry backup | `services/collaboration/review_shares.py`, `services/collaboration/share.py`, `podcast review backup-registry` |
| Share identity / Restricted ACL | `services/share_auth/` (`ShareIdentityStore`, OAuth loaders, `/auth/*`) |
| Host Whisper model preference | `engines/models/whisper.py` → `~/.cache/podcast_mcp/prefs.yaml` |
| Show files, their lock and the episode-number ledger | `feed/show_store.py` (`ShowStore`, `ShowFile`); tests in `tests/test_feed_show_store.py` |
| Algorithm detail | [share-tokens.md](share-tokens.md) |

## Render hash sidecars

- **Stem:** `track_render_hash`. A stem is fresh exactly while its `.hash` equals the current `track_render_hash`. Undo and redo keep stem hashes, and read a stem `.hash` without the render lock; that is safe only because every publish drops the hash before the swap and rewrites it after.
- **Premix:** `mix_render_hash` of the mix semantics rev, the premix peak ceiling and the tracks and gains it mixed. A second line records the ceiling it was mixed under, so render status and review publish, which have no run config, judge the premix against its own ceiling. A third line records the headroom trim the whole mix got, which a pending preview mixed from segments reads while the premix is fresh. Otherwise `PlayService.mix_trim_db` measures the trim from the current stems and keeps it in process memory, keyed by the mixed stems' hashes and gains and the ceiling; the preview never mixes a premix.
- **Master:** `master_fingerprint` of the premix it read and the audio `master.*` settings, followed on a second line by those settings, so callers with no run config judge only the premix.
- `<name>.<pid>.<hex>.partial.<ext>` files are a writer's temps; one a crash left is deleted by the next writer of that file when it asks for that (premix, master, the episode's export), and a Part's by the next Part export or the host export-files listing that recovers an interrupted overwrite (under the render lock).

## Design notes

Registry source creation and backup temporaries use native acquisition contexts.
Close authority is separate from cached identity-based name removal. Failed
initial identity capture leaves private residue instead of deleting an unknown
entry. A validated, closed new source main is retained before SQLite receives its
path; later initialization failure does not erase that durable authority.

Introducing the share registry is the start of intentional **host-local durable
registries** beyond episode JSON. Session sync remains the reference for
append-only / command-log sqlite. Share registry is the reference for
**UNIQUE(public_id) + cooldown** registries. Prefer those patterns over
scattering new files.

History snapshots follow the same durable-publication rule: write the unique
snapshot first, then atomically replace `history/index.json`. Readers therefore
see a complete prior or complete current generation while an index update is in
flight. `test_document_submit_crash_recovery.py` kills a document submit at every
handoff between history, `episode.sharecut` and `document.db` (and under
project-lock contention) to check exactly what a restart sees survive.
`ReviewService.publish` checks the canonical project after a late persistence
error: an uncommitted version has its new history entries and media removed,
while a version already saved in the project retains both.
An index left ahead of the saved project by a writer killed before its commit is not adopted
by an empty saved history, on load or in a failed mutation's rollback; the next commit
rewrites it ([history.md § Storage layout](history.md#storage-layout), #576).

`ProjectStore.commit` runs `validate_project_invariants(project)` (`project/invariants.py`) under `project_commit_lock` before trimming/syncing `history/index.json` or calling `save_project`. The validator is pure O(N) with zero I/O and zero Pydantic re-serialization (measured on a synthetic 3-hour project with 4 tracks, 1200 clips, 60 chapters, 100 comments, 100 edit decisions, and 20 social clip candidates: ~1.31 ms min, ~1.38 ms median, ~1.57 ms p95). Violations raise `ProjectInvariantError` (`CodedValueError`, code `project_invariant_violation`) and fail closed before touching disk: `episode.sharecut` and `history/index.json` stay untouched. Enforced invariants: non-empty unique IDs for tracks, sources, clips, edit decisions, social clip candidates, and comments; clip referential integrity (`clip.track_id` in `tracks`, `clip.source_id` `None` or in `sources`); and finite non-negative/ordered numeric bounds (`clip.source_end > clip.source_start >= 0`, `clip.timeline_start >= 0`, `clip.fade_in_ms >= 0`, `clip.fade_out_ms >= 0`, `clip.gain_db` / `track.gain_db` / `track.fader_db` / `source.offset_sec` finite, `source.duration_sec >= 0`, `timeline.duration_sec >= 0`, `ChapterMarker.time >= 0`, `EditDecision` finite non-negative bounds with `end > start` or `end >= start` for `split` and `crossfade_ms >= 0`, `SocialClipCandidate` `end > start >= 0` and finite `score`, and `TimelineComment` `timeline_start >= 0` with optional `timeline_end >= timeline_start`). Same-track clip overlaps (crossfades, unaligned takes) and historical/tombstone `track_id` / `track_ids` references on comments, edit decisions (`exact_range` / `RemoveTrack`), and social clip candidates stay allowed.

## Public diagnostics reports (relay)

A configured public relay stores consented diagnostics reports under
`PODCAST_REPORT_STORE`. `reports.sqlite3` (WAL, 10 s busy timeout, opened by `util.sqlite_open.open_sqlite`) records opaque report IDs, independent `R-XXXX-XXXX` `support_reference` receipts (unique index), source IP,
UTC intake day, description, issue URL, and publisher queue state, plus `idempotency_keys` (`key_hash`, `payload_digest`, `report_id`, `support_reference`, `created`, `expires_at`, `tombstone_until`, `expired`). Raw `idempotency_key` values are never stored or logged; only domain-separated SHA-256 hashes are persisted. ZIPs live in
`bundles/<opaque-id>.zip` on the same persistent volume. The relay writes and
fsyncs a ZIP before committing its queued row; SQLite `BEGIN IMMEDIATE`
serializes idempotency claims and the daily global and per-IP admission caps across workers. Schema
migration takes that lock only when columns, tables, or indexes are missing; status, bundle, and operator lookup
reads on a current store do not take a writer lock (`lookup_report_by_reference` opens `?mode=ro` and never creates an empty DB). The
background publisher holds a per-store file lock through GitHub publication and
fences local updates by a durable claim token. The `post_started` field prevents
automatic duplicate POST after a crash or ambiguous response; such rows remain
`publish_uncertain` until the GitHub marker appears or an operator intervenes.
Definitive rate-limit responses clear the post marker and retry; other
permanent client errors become `failed`; pre-POST failures retry with
capped backoff. Both status
and public ZIP access expire after 30 days: the publisher marks `idempotency_keys` expired and deletes expired
`reports` rows/ZIP files at 30 days, and retains idempotency tombstones for 7 more days (pruned after 37 days) so delayed replays return `410 Gone` instead of creating duplicates. Keep the volume private and durable; only opaque ZIP links are
public (`support_reference` is never resolved over HTTP). The GitHub token stays in the relay environment, never in report rows.

## Cross-store consistency and recovery

Independently locked non-project stores — `ShowStore` (`shows/<id>.yaml`), `TranscriptContext` (`transcript_context.yaml`), `SegmentStore` (`segments/`), `KitStore` (`kits/`), `DiagnosticsOutboxService` (`diagnostics_outbox/`), and the share registry (`share_registry.sqlite`) — remain independently locked. ShareCut does not fabricate distributed or cross-store transactions across these stores.

All episode editorial state mutations commit through the central document command authority (`episode.sharecut` under `project_commit_lock` plus the append-only journal in `artifacts/session/document.db`). Crashes between the project save and the journal append are reconciled on the next open, snapshot, or submit via `document_sync.last_command` and `journal_saved_command`, with no second journal.

Where a workflow spans an auxiliary store or staging area and an episode commit, each boundary defines an explicit failure and recovery contract:

- **External media import (`artifacts/.uploads/import_<batch_id>/` → `raw/` → `episode.sharecut` + `document.db`):** Files upload and run `ffprobe` + streaming SHA-256 outside the project commit lock into `artifacts/.uploads/import_<batch_id>/`. Invalid files fail during staging and leave `raw/`, `episode.sharecut`, history, and `document.db` untouched. Cancelling removes only that uncommitted batch folder. `ImportMediaBatch` validates every staged item up front, publishes all files to immutable `unique_raw_path` destinations (hardlink on same filesystem with atomic copy fallback, never overwriting pre-existing `raw/`), and executes one `ProjectWorkspace.mutate` commit (one history step). If `mutate` fails before the commit lands, only newly published `raw/` files are unlinked; pre-existing `raw/` files and history remain intact. After commit, `import_<batch_id>/` is removed best-effort; if a crash occurs after `episode.sharecut` saves (before `document.db` append or before the HTTP reply), `journal_saved_command` reconciles the single journal row and reclaims `import_<batch_id>/`, and retries with the same `command_id` return an idempotent reply with zero duplicate tracks or history steps. CLI and MCP `add_track` / `set_track_media` follow the same stage-before-commit rule: probe external audio before copying into `raw/`, attach the pre-probed asset inside the commit lock, and unlink only newly copied `raw/` files if the commit fails before landing.
- **Transcript context + precorrect reports (`transcript_context.yaml` + `artifacts/precorrect/reports/v1/` → `episode.sharecut` + `document.db`):** `TranscriptContext` writes under `artifacts/transcript_context.yaml.lock` and advances `vocabulary_revision` independently of episode history. Explicit `PrecorrectTranscript` writes its immutable versioned report artifact before the project commit and stores only a bounded reference in the project/journal; a missing report file never breaks history replay or edit validity.
- **Recording landing and review publication (`sync.db` / `artifacts/review/` → `episode.sharecut`):** Record landing uses explicit `record_land_rollbacks` compensation on race rather than a cross-store SQLite+JSON transaction; review publication stages in a private directory and verifies canonical project landing before keeping or quarantining staged media.

## Ephemeral document projection cache

Document deltas add no durable store. `services/document_sync/snapshot_cache.py` holds at most four immutable serialized projections and 16 MiB per process. Cache keys certify project file revision, journal head, projection, and dependencies enumerated by the existing assembler. Certificates include ctime to detect in-place writes with restored mtime. Cold or mismatched entries reconstruct the projection. Command results enter the cache after journal commit under project ownership. Recovery state and pending display drafts are process-local frontend state; the existing IndexedDB command outbox remains the durable retry owner.
