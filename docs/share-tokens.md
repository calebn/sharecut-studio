# Share tokens

Public review URLs are `{base}/r/{token}`. New tokens are **coolname** word slugs
from `coolname.generate_slug(3)` (e.g. `fantastic-acoustic-whale`, or
`spiffy-urchin-of-forgiveness` when a connector word is included).

Uniqueness and reuse are enforced by a **host sqlite registry** with two pools.
Tokens are live credentials, so only that registry stores them, outside every
project workspace. Episode-bound metadata (share `id`, capabilities, review
version, access policy, revoked state) stays in the project sidecar
`artifacts/review/shares.json`, keyed by the share `id`. See also
[persistence.md](persistence.md).

Local host and guest review media responses open the authorized file through
no-follow directory descriptors before streaming. Byte ranges, HEAD, and cache
headers use that pinned file, so a later symlink swap cannot redirect a read.
Review MP3 retries give FFmpeg a private, separate-inode clone or copy from the pinned WAV descriptor;
object-store uploads pass the pinned MP3 file object to the client. Windows has no
descriptor-relative no-follow opens, so `util/pinned_media.py` uses a weaker path-based
fallback there. The path must not traverse a symlink or junction. After opening, the
descriptor's `fstat` must report a non-zero file ID and match the path's `lstat` (same
device and inode, regular file), and the parent link check and a `realpath` comparison are
repeated. An open file cannot be deleted or renamed on Windows. A parent swapped for a
junction before the open and restored between those checks is not detected, and a
filesystem that reports no file IDs (some FAT volumes and network shares) refuses these
reads. The path must already be resolved (`Path.resolve()`, as `project.workspace_path()`
does): an unresolved spelling such as an 8.3 short name or a `subst` drive fails the
`realpath` comparison and is refused. Every other platform without the descriptor
operations fails closed. Ranged responses read with a lock-guarded seek because `os.pread`
is missing on Windows. `PinnedFileResponse` overrides Starlette's private `FileResponse`
hooks, so `starlette>=0.47.0` (and `fastapi>=0.116.1`, the first release that accepts it)
is required. In `tests/test_pinned_media.py`, a signature-drift test and a test that forbids
opening the path fail on the next incompatible change; the `pinned-media-windows` CI job
runs that file on Windows with Python 3.11 (the `requires-python` floor) and 3.12 (the
desktop sidecar's version).

## State diagram

```mermaid
stateDiagram-v2
  [*] --> Active: create_share_coolname
  Active --> Active: guest_use_updates_last_used_at_for_display
  Active --> Cooldown: revoke_or_host_chosen_expires_at_passed
  Active --> Restorable: restorable_revoke
  Restorable --> Active: restore_within_window
  Restorable --> Cooldown: window_ended_finalize
  Active --> Free: create_failed_release_claim
  Cooldown --> Free: reserved_until_elapsed
  Free --> Active: new_create_reuses_slug
```

| Pool | Guest `/r/{token}` | Mint collision? |
|------|--------------------|-----------------|
| **Active** | Usable (caps apply) | Yes — blocked |
| **Restorable** | **404** | Yes — blocked (its `revoked` cooldown row is already in place) |
| **Cooldown** | **404** | Yes — blocked until `reserved_until` |
| Free (absent) | 404 | May mint |

## Algorithm

| Step | Behavior |
|------|----------|
| **Mint** | `claim_with_mint_retry`: coolname slug → `claim_active` under `BEGIN IMMEDIATE`; remint on reservation race; then write project sidecar; `last_used_at = created_at` |
| **Guest use** | `lookup_share` checks the active registry row on each request, touches `last_used_at` (throttle **1 hour**), and reads the project `shares.json` row with the registry row's `id` directly for current access policy. The project JSON need not be parsed for this lookup |
| **Demote** | On revoke, or when the host-chosen `expires_at` has passed → move to cooldown with `reserved_until = now + 365d`, counted from when the link ends, not from its last use (single transaction). Idle time never demotes a link |
| **Restorable revoke** | `ShareService.revoke(token, restorable_for=seconds)` and `revoke_room(session_id, restorable_for=seconds)` kill the link at once but keep it restorable. See [Restorable revoke](#restorable-revoke). Without `restorable_for` (every internal caller, MCP and the CLI) a revoke stays final, as above |
| **Create rollback** | Sidecar write failure → `release_claim` (delete active, **no** cooldown) so flaky disk does not burn coolnames |
| **Registry-only record link** | An active record row with no sidecar row (a process stopped between the claim and the sidecar write, or a row lost since) still opens but shows in no host listing. Minting a record room and ending a room demote it to cooldown like a revoke (`end_registry_only_share`, #2329); a restorable end ends it for good too, since it has no row to restore it from. Review links are left alone unless marked `deliver_listen`, which **Crash repair** heals into the sidecar |
| **Remint** | Allowed only if token absent from active and (absent from cooldown or `reserved_until` passed) |
| **Tunnel** | Advertise **usable** active tokens only (`list_usable_shares`; `usable_share_tokens` is its token set). The Studio tunnel re-advertises on mint, revoke, expiry, project switch and `object_store` change with one `register` frame, with no reconnect ([host-online-relay.md](host-online-relay.md#studio-brings-the-tunnel-up-on-its-own)) |

### Clocks

- `SHARE_COOLDOWN_DAYS = 365` (`services/collaboration/share_registry.py`): how long a slug stays reserved after its link ends. It never limits how long a live link works
- Expiry: optional ISO `expires_at` on the share row, set when the link is made (CLI `--expires-at`; for record rooms also MCP `create_record_room_tool` and `POST /api/shares/record`). It is resolved once, then (`share_expiry.resolve_expires_at`, also used for sharing approvals): a time with a zone is that moment, a time without one is the host computer's local time, a date alone lasts through that day there, and a moment that has passed is refused (`expires_at_passed`). It is stored in UTC with a `Z`. Unset means the link never expires. A signed storage address for the link's audio lasts at most 15 minutes and never past that date ([Review audio](host-online-relay.md#review-audio-mp3-and-object-store-bypass))
- `last_used_at`: display only ("last opened ..."), never part of usability. A link idle for years still opens
- Touch throttle: `LAST_USED_TOUCH_MIN_INTERVAL = 1h` (avoids write storms on poll)

Demotion is **lazy** (on mint / lookup). There is no background sweeper in this release.

### Decision: Share links never expire unless the host chooses an expiry

<!-- decision
id: D-share-links-never-expire
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #80 owner: "Links stay non-expiring with manual revoke. The per-row Extend proposal is dropped."
- #80 owner: "Share copy and docs must say this consistently."
- #1038 put the wording in docs/communication-philosophy.md (Stop sharing)
- #1101 owner: share links never expire by default; the host may opt in to an expiry date; the silent 365-day inactivity cutoff is removed, so a link never ends without the host asking
enforced-by:
- tests/test_share_registry.py::test_registry_and_sidecar_agree_on_whether_a_share_is_usable
- tests/test_share_registry.py::test_a_share_unused_for_over_a_year_keeps_its_last_used_date_for_display
- tests/test_share_registry.py::test_a_link_that_ends_after_a_long_idle_keeps_its_slug_reserved
- tests/test_share_registry.py::test_share_is_usable_until_revoked_or_expired
- docs-sync: decision-sharing
-->

A review link works until the host stops sharing it, and nothing else ends it.
Idle time never does: a link nobody opened for years still opens, and
`last_used_at` is kept only so the host can see when it was last opened. A host
may choose an expiry date when minting a link (`expires_at`). It is opt-in, and
no link gets one by default. Once it passes, the link stops working as if it
were revoked. There is no per-link Extend. Product copy says links do not expire
and calls revoking **Stop sharing** ([communication
philosophy](communication-philosophy.md#terminology)). The Invite sheet has no
expiry control (owner decision in #1027): `expires_at` stays opt-in on the CLI
(and, for record rooms, MCP `create_record_room_tool` and `POST /api/shares/record`), and the section shows a date only on a link that has one. Its copy says
links don't expire, and Stop sharing turns a link off, and End room turns a room off (the Record stage header's End room for the current room, Invite's for an earlier one). The sheet asks for a restorable revoke (`restorable:
true`): the link dies at once and a toast offers Undo for the server's window
(`restore_ms`), which calls the restore route ([Restorable
revoke](#restorable-revoke)).

## A link survives Undo and Redo

A link names a review version, and the version list lives in the project file. History moves keep `review.versions` and the active choice (see [history.md](history.md#review-versions-are-not-history-steps)), so Undo and Redo never end a link. If a link's version cannot be found anyway (an older build's Undo that removed the version behind a link nobody has opened since, or a project file edited by hand), the link is refused with `review_version_not_found` (404 for a guest, "This link's audio isn't available right now. Ask the host to check it.") and is **not** revoked: the sidecar row stays `revoked: false` and the registry row stays active, so the link answers again once the version is back. `open_share_workspace` and the waveform tile route behave the same for every role.

An open Review page reconnects its live socket after the host restores a missing version. The socket checks access before resolving the version. If the check detects a missing version, the socket withholds live data and closes with `1013` so the page can retry using its normal backoff. A command refused with that same missing-version code stays in the guest's queue and replays with its original identity when the version returns. Turning off the link closes the socket with `4403` and ends the live session.

## Restorable revoke

A revoke called with `restorable_for` (seconds) is undoable until that window ends. The host
REST routes opt in with `restorable: true` (see [REST surface](#rest-surface)); the CLI, MCP and
internal revokes (mint-time room revoke) never pass it. The window is
clamped to 30 s, below the 60 s finalize lease (a non-finite window closes at once or caps at
30 s). Only review links park as single links. A record token parks with its room through
`revoke_room`. Calling `revoke(record_token, restorable_for=...)` on a live token revokes it
permanently. On a parked token, the same call reports success and preserves the room's Undo.

- **Revoke**: `begin_pending_revoke` runs in one `BEGIN IMMEDIATE` transaction. It snapshots each
  active row into `pending_revokes`, deletes it, and inserts the usual `revoked` cooldown row, so
  guests are refused at once and the token stays reserved. `restorable_until` is
  `min(now + window, expires_at)` and is shared by every token of a room. Then the sidecar row is
  flagged `revoked: true` with `revoked_at` and `restorable_until` (this reverses the final
  order, sidecar then registry, only for the restorable path). The host list shows no link for it.
- **Deferred effects**: object-store and proxy deletes (review links) and the session summary,
  land-rollback purge and land-lock release and file removal (rooms, once per room) wait for the
  end of the window. While a link is restorable it still holds its review media against another
  link's revoke (`share_holds_media`).
- **Restore**: `ShareService.restore(token)` / `restore_room(session_id)` run `restore_group`, a
  compare-and-set in one transaction: the pending rows are deleted only while `restorable_until`
  is in the future and no finalize lease is held, the cooldown rows are deleted, and the snapshot
  is re-inserted with the same token and `id`. A room restores every token atomically, under the record-room lock that
  `create_record_room` uses, and reports only the tokens still live. Refusals
  are coded: `restore_window_closed` (410), `share_expired` (410, the link's own `expires_at`
  passed), `record_room_conflict` (409, another record room is live for the same episode, for
  example one minted inside the window), and the existing `share_not_found` /
  `record_room_not_found`. Restoring a link that is already live answers success again.
- **Finalize**: `sweep_pending()` claims due rows with a lease (`finalize_lease_until`, 60 s), clears
  the sidecar `restorable_until`, runs the effects, then deletes the pending row last. A failed
  settle or room end leaves the row, and a crashed sweeper's lease lapses so the next sweep retries;
  object-store and proxy deletes are best-effort, as for a final revoke. A final revoke of a
  pending link (or of a token inside a parked room) finalizes its whole group at once.
- **Sweeps** run on `create_record_room`, `list` / `list_presented`,
  restore and host start (`sweep_all_pending`), and on a best-effort daemon `threading.Timer` set
  `restorable_for + 1 s` after the revoke. Correctness never depends on the timer.
- **Crash repair**: a pending row whose sidecar is not flagged is flagged again; a live registry
  row whose sidecar still says revoked and restorable is cleared, as is a restorable marker on a
  row that is neither pending nor active; a failed sidecar settle at finalize keeps the pending
  row, and a lapsed lease is retried. For Deliver Listen links (`deliver_listen = 1`), repair syncs
  two ways: `deliver_listen` and `review_version_id` from `active_shares` heal missing or older-build
  `shares.json` rows, and a live Viewer row pinned to a `mastered` version whose sidecar carries
  `deliver_listen` copies the flag back into `active_shares` (restoring `tracked` in host listings).

### REST surface

All four routes are host-only (`require_host`), so a guest or relayed caller holding a link is
refused `403 authz_denied` and cannot undo its own revoke. The body always names the episode
(`{ "path": ... }`).

| Route | Body and answer |
| --- | --- |
| `POST /api/shares` | `{ path, role?, with_mcp?, review_version_id?, freeze?, listen? }` (`listen: true` mints/returns the tracked Viewer link pinned to the current mastered export; refused `409` with `no_export`/`stale_export`/`export_running`/`listen_conflicts`/`frozen_review_view_unavailable`) |
| `POST /api/shares/{token}/listen-update` | `{ path }` repins a tracked Listen link to the current export's frozen version (checks readable snapshot; upserts `pending_repins`, writes sidecar after registry) and answers `{ share, previous_version_id, review_version_id, restorable_until, restore_ms, changed }`; `409` on `not_listen_link` / current-export codes / `frozen_review_view_unavailable`, `404` `share_not_found` |
| `POST /api/shares/{token}/listen-undo` | `{ path }` compare-and-set undo of the latest repin while `restorable_until` is open and `review_version_id` still equals `set_version_id`; `410 restore_window_closed` otherwise |
| `POST /api/shares/{token}/pause` | `{ path, paused? }` pauses (`paused=true`, default) or resumes (`paused=false`) live updates for an unpinned live review link without revoking or rotating it: freezes timeline + proxy snapshot under `artifacts/review/paused/<share_id>/`, refuses a version published since (`daw/audio?v=`, 404), the waveforms of recordings added since, and approving, keeps live comments working, strips live host presence (`selection`, `transport`, `editing`, `playhead_sec`), refuses non-comment guest commands with `409 share_paused`, and broadcasts WS state sync; `409 share_pause_not_live` on pinned/Listen/record links, `409 share_pause_audio_unavailable` when audio the live link can build cannot be frozen (the link is left as it was and no snapshot is kept), `404 share_not_found` |
| `POST /api/shares/{token}/revoke` | `restorable?: boolean` (default `false`, a final revoke). With `true`, a new review-link revoke parks for up to 10 s and the answer adds `restorable_until` (ISO time) and `restore_ms` (remaining milliseconds). Stopping a tracked Listen link parks/revokes all sibling tracked rows together. The response for a final revoke or a record token is `{ revoked, token }` |
| `POST /api/shares/rooms/{session_id}/revoke` | Same opt-in; answers `{ session_id, revoked: [tokens] }`, plus `restorable_until` and `restore_ms` when parked |
| `POST /api/shares/{token}/restore` | Review link: `{ restored: true, token }`. A link that is already live answers success again; restoring a parked tracked Listen link while another tracked Listen link is active refuses `410 restore_window_closed` |
| `POST /api/shares/rooms/{session_id}/restore` | Record room, every token or none: `{ session_id, restored: [tokens] }` |

Restore refusals carry `X-Sharecut-Error-Code`: `410 restore_window_closed` (the window ended or
the revoke was final), `410 share_expired` (the link's own `expires_at` passed), `409
record_room_conflict` (another record room is live for the episode) and `404 share_not_found` /
`record_room_not_found`. A repeated restorable revoke of a pending review link or room keeps
the original deadline and reports it while the window is open and no finalize lease is held.
Once the deadline is reached or a finalize lease is active, the retry succeeds and omits
both `restorable_until` and `restore_ms`. Use the room's restore route to undo a room revoke.
A restorable End of a room reports `not_restorable`, the count of ended links that Undo won't
bring back (registry-only links, #2329). A retried End reports the stored count only while the
Undo window is open (it is kept on the parked sidecar rows and cleared on restore or finalize);
the count is a best effort if that sidecar write fails. A final revoke has no Undo, and every
link in `revoked` is ended for good: the CLI and MCP results omit the field, and the HTTP
response reports `not_restorable: 0`. The GUI says so in the End
and Undo toasts; counts only, never tokens.

## Host registry (sqlite)

| | |
|--|--|
| Default path | `~/.podcast_mcp/share_registry.sqlite` |
| **Pin (recommended)** | `export PODCAST_SHARE_REGISTRY="$HOME/.podcast_mcp/share_registry.sqlite"` so GUI, CLI, and tunnel share one file. The path is used verbatim (no suffix rewrite), so point it at the sqlite file itself |

Tables (portable schema contract for a future relay backend):

- `active_shares(token PRIMARY KEY, id, project_workspace, review_version_id, created_at, last_used_at, expires_at, capabilities, kind, role, session_id, participant_id, deliver_listen, paused, paused_at, minted_by)`; the per-workspace sidecar row also mirrors `deliver_listen`, `paused`, `paused_at` plus `follow_latest` (the link serves the active review version) and, for recovery links, `participant_id`: `id` is the random per-share id (`EditDecision.author`); `kind` is `review` \| `record` (default `review`); `deliver_listen` (`INTEGER NOT NULL DEFAULT 0`, additive migration) marks the tracked Deliver Listen link; `minted_by` (`TEXT`, additive migration, null for a person) names the assistant that made the link; `paused` (`INTEGER NOT NULL DEFAULT 0`, additive migration) and `paused_at` (`TEXT`) track whether live updates are temporarily paused on an unpinned live review link
- `cooldown_shares(token PRIMARY KEY, last_used_at, reserved_until, reason, project_workspace)`
- `pending_revokes(token PRIMARY KEY, group_id, project_workspace, snapshot_json, revoked_at, restorable_until, finalize_lease_until)`: one row per link revoked with `restorable_for` and not yet finalized. `snapshot_json` is the full active row (including `deliver_listen`), so a restore returns the same token and `id`; `group_id` is the token of a single share or the `session_id` of a record room. Additive: no existing table changed
- `pending_repins(token PRIMARY KEY, project_workspace, previous_version_id, set_version_id, restorable_until, finalize_lease_until)`: additive compare-and-set undo tickets for GUI Listen link updates; deleted by revoke, replaced on a newer update, swept on `sweep_pending`, rewritten by `rebase_workspace`, counted in `known_tokens`, and backed up by `backup_to_new`. MCP `update_listen_link_tool` and CLI `podcast review update-listen-link` take an optional `version_id` (`--version`) and pass no window (`restorable_for=0`) so the host undoes an update by passing `previous_version_id` (an assistant cannot update a Listen link at either agent review setting)
- `recording_key_secret(singleton=1, secret BLOB)`: one random 32-byte host installation secret

`project_workspace` names the episode folder. Callers pass its absolute resolved path and the registry stores `host_platform.to_stored` of it: the path relative to the home on an app-container host (iOS), so rows survive the container moving, and the resolved path elsewhere. It is decoded only where a row leaves the registry (`get_active`, `list_active_for_workspace`, `restore_group`, `list_pending`, `claim_due`), and a value that is not absolute or, in a container, not under the current home decodes to nothing. Such a row reads as absent: an active one stays invisible and keeps its slug reserved until it is revoked or passes its own `expires_at`, when the sweep demotes it to the normal cooldown (`demote_expired_unresolvable_active`), and a pending one is finalized by the sweep (`sweep_all_pending` calls `finalize_unresolvable_pending`). When the host moves the episode (`POST /api/project/move`), `rebase_workspace(old, new)` rewrites it on every active, cooldown and pending row in one transaction. The folder's `shares.json` does not carry the field, so there is nothing to rewrite there.

Access layer: `ShareRegistryProtocol` in `services/collaboration/share_registry.py` (`get_active`,
`list_active_for_workspace`, `is_reserved`, `claim_active`, `rebase_workspace`, `release_claim`, `upsert_active_metadata`,
`touch_last_used`, `demote_to_cooldown`, `purge_expired_cooldown`, `backup_to_new`,
`begin_pending_revoke`, `restore_group`, `claim_due`, `complete_finalize`, `list_pending`, `finalize_unresolvable_pending`, `repin_active_share`,
`undo_repin`, `sweep_repins`, `mark_deliver_listen`, `set_paused`, `recording_key_secret`, `close`). Host backend: `SqliteShareRegistry` (WAL, `busy_timeout=5000`,
`BEGIN IMMEDIATE` on registry writes and singleton secret initialization). Wired through `services/collaboration/review_shares.py`
and `services/collaboration/share*.py`. Do **not** hand-edit the DB or invent a third index.

Clip listing uses the secret once per service call to derive `rec_` identities
with versioned HMAC-SHA-256 over the resolved workspace path and normalized
workspace-relative recording path. The secret stays local to the host and never
enters project data or guest responses. A malformed stored value or storage
failure refuses listing. Registry backup preserves the identity namespace;
deleting it or replacing it with a different installation's registry resets it.
Stop all registry-owning processes before deleting or replacing the database,
then restart them. Open connections retain the old database after replacement. The feature does not change the
registry's `synchronous=NORMAL` setting. `recording_key_secret` is host-local;
a future relay backend must not expose it as a relay retrieval API.

A failed registry write closes its connection before propagating the original
error. The next registry operation opens a new connection from durable state before token
lookup or mutation. The process-wide getter also recovers the cached owner before
returning it; directly injected registry owners use the same recovery boundary.
Registry and session owners open through `util/sqlite_open.py`, which uses the bounded WAL transition in `util/sqlite_wal.py`;
normal registry writes retain the existing 5-second busy timeout.

The registry admits the complete source namespace before SQLite opens it. The
parent must be owned and private, and every ancestor must prevent ordinary accounts
from replacing its entries. Symlinks and Windows reparse points are refused.
Existing main, WAL, SHM, and journal files must have private effective permissions.
Extended POSIX ACL grants, default ACLs, and unsafe Windows inherited child grants
fail closed without repair or source replacement. Only an owned parent directory's
POSIX mode may tighten to `0700` after ACL inspection. A main, WAL, SHM, or journal
file with group or other access fails closed and is never repaired.

On POSIX and Windows hosts a privacy refusal is the coded error `registry_not_private`: the CLI, owner MCP tools and host GUI
routes report one line that names the offending path and why. A share guest never sees that line:
the error holds a second, fixed message with no path and no command ("The host's sharing
setup needs attention; ask the host to check it.", `util/registry_privacy_error.py`), and
every guest or relayed surface reports it with the same `registry_not_private` code. No message
names an account identifier (a Windows SID stays out of the line, the guest message and the
logs at default level). To recover on POSIX from a loose file or folder, run the `chmod` it
prints (`chmod 0600` for a main, WAL, SHM, or journal file, `chmod 0700` for the registry folder,
`chmod go-w` for a parent folder another user can write to); for a foreign owner, an ACL, or a
symlink it says what is wrong and offers no command, so fix it yourself or point
`PODCAST_SHARE_REGISTRY` at a registry you own. On Windows the line shows the path in double
quotes and never prints a command, because a command could widen access: it tells you to open
the registry path's Security settings and leave only your account, SYSTEM and Administrators
(an unsafe or unreadable permission entry, or no permission list), to move the registry under a
folder you own (a folder above it that another account can change, or that another account owns),
to restore your ownership (a foreign owner), to replace a junction or other reparse point with the real folder, to move
the registry to a local NTFS drive (a network share, alternate stream, other filesystem or one
without stable file identities), or to try again (the folder was replaced while it was being
checked). Pointing `PODCAST_SHARE_REGISTRY` at a registry you own is the other way out.

The review artifacts folder (`artifacts/review`, where published review mixes are staged and
promoted) is held to the same rule. On POSIX hosts a review folder that another user owns or that
group or others can write, or a staging folder that is not private, is the coded error
`review_artifacts_not_private` (`util/review_privacy_error.py`). Publishing from the CLI, an owner
MCP tool or the host GUI reports one line that names the folder and why; the fix is the `chmod go-w`
it prints for a loose review folder, `chmod 0700` for a loose staging folder, or restoring your
ownership of it (or moving the project to a folder you own) when another user owns it. A share
guest, relayed or not, reads only the fixed line "The host's review files need attention; ask the
host to check them." with the same code. Nothing is repaired automatically.

New main files are exclusively created empty with private permissions before SQLite
receives the path. New Windows directories have protected owner, SYSTEM, and
Administrators grants with `OI|CI` inheritance. SQLite children inherit the verified
private parent policy and main-file mode. Initialization, recovery, and every registry
operation inspect the current file family. Actual sidecar disappearance is allowed;
permission errors are not treated as absence. A privacy refusal before SQL leaves an
otherwise healthy connection open so refusal itself cannot checkpoint or delete an
unsafe WAL or SHM.

Overrides retain their caller-supplied path components through native admission;
symlink aliases and unsafe parent traversal are refused. Overrides require stable
trusted host ancestry. Windows source storage requires
local NTFS, just as backup publication does. These checks exclude an ordinary other
account. They do not protect against the host account or an administrator deliberately
changing trusted storage, or revoke previously obtained handles. Treat this database
as **capability-adjacent**, because tokens are capabilities.

### Backup / restore

A backup is a whole-database snapshot, so it carries `pending_revokes` with the other tables:
a restored backup still honours the undo window of a link revoked just before the snapshot, and
the next sweep finalizes the rows that are due.

Registry backup path refusals use `registry_backup_invalid_path` for ambiguous
Windows anchors or filenames. Backup identity guards and POSIX registry identity
checks use `registry_backup_integrity_changed`. Existing Windows ancestry replacement
refusals keep `registry_not_private`. The host sees the guarded path,
what changed and the next action. Cleanup retains substituted entries for inspection.
If a coded failure occurs after publication, the host message says where the backup
was published; inspect that path before retrying. Guests receive the same fixed
sharing-setup message as other registry refusals, without host paths or fixes.

```bash
podcast review backup-registry
# or
podcast review backup-registry --dest ~/Backups/share_registry.sqlite
```

Creates a new single SQLite file; existing destination names (including dangling
aliases and SQLite sidecar names) are refused without modification. `--dest`
requires an existing trusted private directory. It never changes that directory's
permissions. The default name includes a timestamp and random suffix; atomic
no-replace publication decides collisions.

SQLite's WAL-safe online `Connection.backup()` writes only inside a unique private
disk workspace beside the host registry. The snapshot is normalized to DELETE
journal mode, closed, and checked for leftover sidecars. A fixed-size buffer streams
its bytes through an owned private destination descriptor before no-replace atomic
publication. Source and destination can reside on different filesystems. Temporary
entries are removed on failure or cancellation only when their captured creation
identity still matches. If initial identity acquisition fails, cleanup attempts
the resource close and leaves the private unknown entry with a generic note.
Cleanup attempts each acquired resource close once, even if another close fails.
Cleanup preserves the original failure
or cancellation, and reports the first cleanup failure when the operation succeeded.
A directory durability error after publication reports an error but retains the completed backup.

Native acquisition scopes own handles, descriptors, and temporary names before
validation or descriptor conversion. A newly created source main becomes durable
authority after full source-family admission and successful close, before SQLite
opens it. Windows OWNER RIGHTS grants bind to each inspected object's trusted
owner; admission checks every existing child independently.

The publisher pins and validates directory ancestry. POSIX requires an owned `0700`
parent, `0600` files, no extended ACL grants, and no untrusted nonsticky writable
ancestors or symlinks. Windows requires trusted local NTFS ancestry without reparse
points or ambiguous names (alternate streams, reserved devices, and trailing
dot/space aliases), restrictive DACLs, and pinned native handles; private DACLs are installed
before secret writes and publication uses native no-replace rename. The focused
Windows CI job provisions a run-owned NTFS volume with an exact protected trusted
root DACL and checks the full path with production admission before running tests.
It exercises source, snapshot, stage, and published-file second-account read denial.
A proposed workflow or portable policy mock is not successful native proof. Native
macOS ACL tests do not establish Windows guarantees. Unsupported path or filesystem
security semantics fail closed. These controls exclude another ordinary account;
they do not defend against the host account or an administrator deliberately
changing its own trusted storage.

To restore, stop every registry-owning process, including GUI, tunnel, CLI, and MCP
servers. Preserve the old database together with its `-wal`, `-shm`, and `-journal`
files as one stopped set if recovery is needed. Ensure none of those old sidecars
remain at the restored database name, then install the standalone backup at
`PODCAST_SHARE_REGISTRY` (or the default path) in the private host directory. Restart
all owners. Open connections retain the old database after replacement; replacing
an inode does not revoke their database authority. Apply the same stop/restart rule
before deletion. Prefer Time Machine / restic of `~/.podcast_mcp/` in addition to
explicit backups before OS upgrades.

## Project sidecar

`artifacts/review/shares.json` — list of share rows for one episode, keyed by the
share `id`: caps, version id, `general_access` / `require_sign_in`, record `kind` /
`role` / `session_id`, revoked state and timestamps. It never holds a token, so a
copied workspace (backup, collaborator, bug report) carries no working link, and no
workspace path either: the registry alone says which folder a token opens, and
`lookup_share` lays the registry row over the sidecar row, so an edited sidecar cannot
redirect a link or change its capabilities, role or kind. Fields only the sidecar owns
(`general_access`, `require_sign_in`, `follow_latest`, the revoke markers) still apply.
An episode moved by hand keeps its links once the host points to it with **Find…** on its Home card: the old
project file must be gone and the new folder must list every one of those links by `id`, so a copy takes none over
while the original is there, and never without the access rules that only the sidecar holds. Every sidecar write drops `token` and `project_workspace`, and readers ignore either
left in an older file. See [persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage).
The registry is the **global UNIQUE(token)** authority on one laptop and the only
place a token lives.

The host's share list (`ShareService.list` / `list_presented`, `GET /api/shares`,
`podcast review list-shares`) joins each row's token from the registry's active
rows for that workspace (`list_active_for_workspace`), and Copy link uses the URL
built from it. A revoked or demoted share has no active row, so it has no token or
link; the Invite sheet lists only live links. An assistant gets no token for a link a person
made ([why](#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)). A restorable revoke's pending row is not an
active row either, so it has no link until restored. Revoke and drop map a token to its
`id` through the registry before touching the sidecar.

## Record sessions

Removing a participant closes the record link they joined through to new
identities (`invite_closed`); existing leases keep working. A participant is
bound to the link's share id (see below), so the closure never needs the token.
If a removal cannot be attributed to a link (the removed guest has no lease
row), every invite of the room closes until the host makes a new room, and Replace
invite refuses with a "Start a new room" message. When several guests
share the link, an unaffected guest who loses their lease also needs the
replacement. Re-invite by minting a replacement for the same role with
`podcast review share --kind record --session-id <id> --role guest` (or
`--role producer`).

The host Invite sheet also identifies closed record invites, prevents copying
them for new participants, and replaces one from its source token. The new link
keeps the same room, role, and expiry; established leases on the old token keep
working.
See [recording-session.md](recording-session.md).

A second share **kind** (`review` | `record`) lives on the same coolname
registry — same active + cooldown pools and rate limits, no third token index.
Record URLs are `{base}/rec/{token}` (review stays `/r/{token}`). Registry
columns: `kind`, `role` (`guest`, `producer`, `recovery`, or NULL), `session_id` (NULL for review), `participant_id` (bound participant for `role="recovery"`, NULL otherwise).
Sidecar rows stay in `artifacts/review/shares.json` with the same fields (no token).
Scoped post-session recovery links (`role="recovery"`, capability `recover` only) are minted per `(session_id, participant_id)` via `ShareService.create_record_recovery_link` / `POST /api/record/sessions/{session_id}/recovery-link`, revoked via `ShareService.revoke_record_recovery_link` / `DELETE /api/record/sessions/{session_id}/recovery-link/{participant_id}` (or `ShareService.revoke(token)`), never grant live room WebSocket or command access, never keep a room open or block `restore_room`, stay usable across `revoke_room()`, and are excluded from `ShareService.list_presented()` / `GET /api/shares` (they are surfaced per participant on `GET /api/record/sessions` under `participants[].recovery_link`).
Mint a room (`session_id` + guest + producer tokens) with
`podcast review share --kind record` or `POST /api/shares/record` (optional
`with_video: true` grants `video` (`CAP_VIDEO`) on live `guest` and `producer`
invites when `PODCAST_VIDEO` is enabled or fails closed with 403
`video_disabled` when off, never on `recovery`, and is preserved by
`replace_closed_record_invite` / `POST /api/shares/record/{source_token}/replace`); end it with
`podcast review revoke-share --session-id` / `POST /api/shares/rooms/{session_id}/revoke`
/ MCP `revoke_record_room_tool` (all final; the service can also revoke a room restorably,
see [Restorable revoke](#restorable-revoke), and a room minted inside that window leaves the
old room pending, so restoring it answers `record_room_conflict`). Remint is refused while the active room is
`recording` or `paused` (`RecordStateError`, HTTP 409, CLI non-zero, MCP error:
"A take is open (REC/PAUSED). Stop it before minting a new room."). Stop the
take first. A successful remint revokes every guest and producer token of the
earlier rooms, the host's current room included, with no Undo. Land rollbacks
survive; an unlanded stopped take the server can see only warns, and
`--land-first` lands it first. A revoke that fails raises `record_stale_links`
with the new room and the old session ids (when neither listing of the earlier
rooms succeeds, it carries `unverified: true` and no ids; the next mint checks
them again and ends that new room too).

The server does not hold a mint for people or unsaved recordings, so the GUI
does: Create record links (from the Invite sheet, and from the command
Commands and shortcuts dialog's Create record room) is held while the current room has a running
take, anyone in it or an unsaved recording, and points to End room in the
Record header. An earlier live room with people in it is not checked and is
revoked. A take or guest can arrive between the GUI's check and the request; see
[recording-session.md](recording-session.md#session-kind-and-urls) for the
check and that race.

Re-invite
(`--session-id`) requires a usable room that is the active one. A crash after the guest mint can leave a one-token room;
the same revoke path still clears it. Prefix↔kind is enforced by
`lookup_share(..., kind=)`. Recorded clients (`join`) and scoped post-session recovery links (`recover`, bound to `participant_id` without a live-room lease) upload full-quality recording chunks on
`GET`/`POST /api/rec/{token}/upload` (sha256 + resume); live `join` clients may also
`DELETE` `kind=room_tone` to revoke an ACK'd bed. A `join` link that also has `video` uploads video segments on `/api/rec/{token}/video/segments` (recovery links cannot; see [recording-session.md](recording-session.md)). The host twin is
`/api/record/upload`. After file ACK, landing copies assembled WAV into `raw/`
and places each segment on the timeline (`POST /api/record/land`,
`POST /api/record/sessions/{session_id}/land`, `podcast record land`). Record rooms are **link-access only**
(`require_sign_in` is rejected); restricted (sign-in) record shares are
[Follow-up](../ROADMAP.md#after-the-beta). Decisions and capture follow-up:
[recording-session.md § Session kind and URLs](recording-session.md#session-kind-and-urls).

## Multi-host future (relay)

Today the UNIQUE allocator is **host-local**. `ShareRegistryProtocol` is ready for
a relay/HTTP adapter. When multiple laptops share one public origin, the
durable relay deployment should own the active + cooldown tables (same schema) on a
named Docker volume (or Managed Postgres later) and expose a claim API. Hosts
keep episode sidecars; they ask the relay to mint/claim. **Not implemented** —
blocked on multi-host need. See [ROADMAP.md](../ROADMAP.md) and
[persistence.md](persistence.md).

## Roles and general access

Shares have two independent axes (like Google Drive):

| Axis | Values | Default |
|------|--------|---------|
| **General access** | `link` (Anyone with the link) · `restricted` (ACL + sign-in) | `link` |
| **Role** | Viewer · Commenter · Editor, as in Google Docs | Commenter |

Each role expands to one capability set in `services/collaboration/share_capabilities.py`
(`REVIEW_ROLE_CAPABILITIES`). Viewer holds `play` and `view`. Commenter adds
`comment`, `reply`, `action` and `suggest`. Editor adds `edit`. `mcp` is an
opt-in on any role (`--with-mcp`). `review_role_for_capabilities` returns the
highest role whose whole set a share holds, else none, and the role decides the
document commands (`ROLE_DOCUMENT_COMMANDS`). Browser and share MCP always share
one capability set. See [host-online-relay.md](host-online-relay.md) § Share
capabilities.

Minting fails closed. Omitting the role mints a Commenter link. An unknown role,
an empty capability list or an unknown capability name raises and mints nothing
(`capabilities_for_role`, `normalize_capabilities`), so a typo never widens into
the default role.

### Decision: Review-link roles follow Google Docs

<!-- decision
id: D-share-roles-follow-google-docs
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1038 owner review: "These follow Google Docs: a Commenter can suggest."
- #1050: "Make Commenter grant comment and suggest. Delete the standalone suggest-only level."
enforced-by:
- tests/test_share_roles.py::test_review_roles_follow_google_docs
- tests/test_guest_document_gate.py::test_each_role_runs_exactly_its_document_commands
- tests/test_guest_document_gate.py::test_a_commenter_suggests_a_cut_and_an_editor_applies_it
- tests/test_guest_document_gate.py::test_commenters_retime_only_their_own_suggestions
- docs-sync: decision-sharing
-->

A Viewer can view and play. A Commenter can also comment and suggest. An
Editor can also edit directly and approve or reject the suggestions they can see. There is no
suggest-only level: a share that holds `suggest` without the rest of the
Commenter set is a Viewer and runs no document command.

Unpinned Viewer and Commenter links are live, so an unpinned Commenter can
**Suggest a cut** again ([D-review-live-vs-pinned](#decision-unpinned-review-links-are-live-pinned-links-are-frozen)).
Pinned Viewer and Commenter links (`freeze: true`) play the published
version. Commenters can still comment, but document commands such as suggesting
a cut or mute are refused with `frozen_review_view`, so the page does not offer
them: no **Suggest a cut** in the selection bar, no Cut or Mute range rows in
Commands and shortcuts and no retiming of the Commenter's own suggestion. Editor links, the host,
play-only links and unpinned links stay live. A pinned link whose published
version or timeline is unavailable asks the guest to get a new link from the
host. The host can publish a new mix and send a new pinned link. See
[Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605).

### Decision: Unpinned review links are live, pinned links are frozen

<!-- decision
id: D-review-live-vs-pinned
status: accepted
date: 2026-12-04
decided-by: owner
evidence:
- #5315 owner decision (2026-12-04): unpinned Review links feel like Google Docs, with live collaboration and presence; the frozen published snapshot stays for pinned links and Deliver's Listen link. It supersedes the frozen-by-default Viewer and Commenter behavior of #3605 and #4606.
enforced-by:
- tests/test_review_live_vs_pinned.py::test_unpinned_links_are_live_and_pinned_links_are_frozen
- docs-sync: decision-sharing
-->

### Guest proxy audio

A guest's proxy chunks hold only the audio that a clip on the shared timeline plays. Samples of a
cut or deleted span, an unused take, a fully muted span, an ignored word and a muted track are zero.
Clip gain, fades, the volume envelope and a Lower mute leave the audio in, because it plays.
The audio a blending crossfade borrows past a clip edge is kept too. A paused link holds the chunks
of its snapshot; a link paused before guest chunks were masked answers
`409 paused_review_view_unavailable` until the host resumes and pauses it again. Audio a guest
already downloaded cannot be recalled. Camera video is not audio and has the next rule.
Transcript words have their own rule below.

### Guest picture

A link that shows picture sends camera previews and stills, never an original, a file name or a
path. It sends a camera's file only for the stretches in which that camera is on screen, alone or in a
grid; the rest of a preview holds the nearest frame that plays, and a camera that is never on screen
answers 404. The same holds for b-roll. A camera counts as off screen where b-roll fills the frame, also
when that b-roll can't load, and so does b-roll under other b-roll. Stills, name titles and captions go out only as pictures that
the host draws, each under a key that says nothing of its file, and only those that the link shows.
Captions hold the words that the show plays, so a cut, struck or muted word is in none, and a link that
may not read words gets none. A published or paused link goes by the picture stored with its
timeline. See
[video-editing.md § Studio & Guest UI surfaces](video-editing.md#studio--guest-ui-surfaces).

### Guest transcript words

A Viewer or Commenter link reads only the words the shared timeline plays. A word is played when
more than half of its source span is in a span a clip plays, by the guest proxy audio rule above.
So a cut or deleted word, an unused take, a fully muted word, a struck (ignored) word and a muted
track's words are left out of utterance text, `words[]`, cutaway word references, unsure-word
detail, transcript search and audition context, on HTTP, WebSocket and guest MCP alike. Undo, or a
restored cut, brings them back. A published version and a paused link hold the filtered words of
their timeline, so a pinned Viewer or Commenter link and a paused link of any role read only those.
An Editor link pinned to a version is served live (#5315), so it reads what a live Editor link
reads. A link published or paused before this rule answers that its view is unavailable until the
host publishes again, or resumes and pauses it again. On a project that has a saved combined
transcript and no per-track words, a Viewer or Commenter reads a row only when the timeline plays
all of it.

An Editor link's editing views keep cut and muted words, because an Editor can restore any cut and
needs its words to choose what to restore. Words a guest already received cannot be recalled.

### Guest waveforms and audition images

The same rule covers pictures of the audio.

- **Waveform tiles.** A guest's bins are zero outside the recording spans the link's timeline plays:
  the live timeline, or the one saved for a pinned or paused link. A masked ref has a key of its
  own, so a cut or a restore gives it a new key and the old one answers 404. The host's waveform is
  unchanged. A pinned or paused link whose snapshot has no spans lists its ready refs as
  unavailable, so it draws no waveform.
- **Audition images.** `daw/audition-context-image` draws the requested timeline window as it plays,
  from a current stem or a render of the window, never from the recording file. A muted track draws
  as silence.

### Guest mix downloads

A published mix, the premix and the stems are whole files, so a guest gets one only while it holds
nothing the shared timeline has removed. A guest is told why; the file is never swapped or trimmed.
The host keeps every file.

- **Published mix** (`/audio`, `daw/audio?kind=review` with or without `v`). Each published version
  records the source spans it was mixed from. A live link serves the version while the live timeline
  still plays all of them, so moving clips or changing volume keeps it and Undo brings it back.
  After a cut, a clip delete, a fully muted span, an ignored word or a track mute it answers
  `409 review_mix_out_of_date` until the host publishes again. A version published before spans were
  recorded is refused the same way. So is a version published while its mix could not be checked
  against the edit: a track's stem was missing or out of date, or there was no `premix.wav` (an
  episode that only has `mastered.wav`). Refresh, then publish again.
- **Premix and stems** (`daw/audio?kind=premix`, `stem`, `processed`). A live link serves them only
  while they are current, the rule range playback already uses, and otherwise answers
  `409 shared_audio_out_of_date`. A muted track's stem answers `409 shared_track_muted`.
- **Link previews and peaks.** A refused version adds no `og:audio` tag and its peaks are `[]`.
  A live link never hands out an object-store URL for the mix, because such a URL would outlive a
  later cut; it streams through the share.
- **Pinned and Listen links** keep their published version's mix, including a pinned play-only
  link. A pinned Editor link sees the live edit, so it follows the live-link rule.
- **Paused links** are judged against the timeline saved at pause. Pause saves the premix only when
  it is current. A link paused before spans were recorded stops serving its saved premix and its
  published mix until the host resumes and pauses it again.

The live page itself plays proxy chunks, so none of this stops playback there.

Only a **pinned** Viewer or Commenter link (a share row with `follow_latest=False`,
minted with `freeze: true` or a `review_version_id` pin) and a Deliver Listen
link get the frozen published snapshot. An **unpinned** (`follow_latest=True`) Viewer, Commenter or Editor link is live: the live project and document state, live WebSocket deltas, live host and peer presence (including the calm `"Being edited"` region indicator while the host holds an active edit selection/range, cleared on idle/blur/pause/disconnect), and live audio through `ProxyEngine`. The host can temporarily **Pause sharing** (`POST /api/shares/{token}/pause`, CLI `podcast review pause-share`, MCP `set_review_share_paused_tool`) to hold the link at a frozen timeline/proxy snapshot (`"Updates paused"`) without revoking or rotating it while keeping live comments open; **Resume sharing** restores live sync without reloading. While it is paused, the web page offers its guest no edit, cut or suggestion, closes an Editor's Deliver, and says why (`utils/pausedShares.ts`), because the server refuses them. A paused link never serves live audio. Pause builds the proxy manifest and copies every piece into the snapshot, and it fails with `share_pause_audio_unavailable` when it cannot (a damaged or missing piece, an edit that lands during the build, a full disk). When a recording is missing from the host's computer or freed to a bucket, so the live link cannot build its audio either, the link pauses with no saved proxy audio, so the web timeline does not play: it answers `409 paused_review_view_unavailable` for proxy requests, also after the recording returns, and pausing fetches nothing from the bucket. A current premix saved at pause is still served. Restore the recording, resume and pause again to save the proxy audio. An episode with no recording pauses with an empty manifest. A link paused by an earlier version with no saved manifest answers `409 paused_review_view_unavailable` for proxy requests; resume it and pause again. An unpinned Commenter can **Suggest a cut** again while live; a Viewer stays listen-only. A pinned link keeps `frozen_review_view` (`403`) on document commands, `?v=` exact-version audio, no host presence (never showing `"Being edited"`) and live comments, and refuses Pause sharing (`409 share_pause_not_live`). See [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605).

**Live and pinned episode approvals (`#5998`, `#6019`):** Non-Deliver-Listen review
links (both live `follow_latest=True` and pinned `follow_latest=False` links to a
published `ReviewMixVersion`) carry an approval state stored per `share_id` in
`artifacts/session/sync.db` (`services/collaboration/live_approval_store.py` &
`live_approval.py`), never in `episode.sharecut` or undo history:
- **Roles:** `viewer`, `commenter`, and `editor` can read status (`GET /api/review/{token}/approval`, guest MCP `guest_get_review_approval`; `can_approve=False` for `viewer`). Only `commenter` and `editor` can approve, re-approve, or withdraw (`POST`/`DELETE /api/review/{token}/approval`, guest MCP `guest_approve_review` / `guest_clear_review_approval`); a `viewer` write is refused with `403 share_capability_required`.
- **Pinned & Listen links:** Pinned links (`follow_latest=False`) approve their pinned `ReviewMixVersion` (`version:<id>:<sha256_or_head_or_created>`) independently of live draft edits (`pinned=True`, `version_id`, `version_label`) and report `changed_since_approved` only if that version itself changes or disappears (`409 frozen_review_view_unavailable` when unresolvable). Deliver Listen and non-review links are refused with `403 live_approval_unavailable`.
- **Change detection & source-term changed bands:** For live links, each approval records `approved_edit_head_id`, content-stable `episode_audio_digest(project)` (`engines/audio_basis.py` — surviving workspace copies, moves, file touches, and app updates), and a compact approved basis snapshot in `approved_basis_json`. Any heard-audio edit flips status from `approved` to `changed_since_approved` immediately (and Undo restores `approved`), while `engines/audio_basis_diff.py` reports concise source-term `changed_bands` (e.g. `Host · raw/host.wav 0:02-0:04`, `Guest: level/FX changed` without flagging downstream ripple-shifted clips or leaking OS paths). Comments, show notes, chapters, and track label renames leave approval intact. Approval is informational and never blocks host edits or delivery.
- **Host parity:** Hosts inspect and clear live and pinned approvals via `GET/DELETE /api/review-approvals` (`host_gate`), host MCP `review_approval_status_tool` / `clear_review_approval_tool`, and CLI `podcast review approval status|clear`. At either agent review setting an assistant's `clear_review_approval_tool` call waits for the host. Changes broadcast `ReviewApprovalChanged` over `SessionHub`.

### Decision: Guest powers follow the share's capabilities

<!-- decision
id: D-guest-powers-follow-capabilities
status: accepted
date: 2026-11-12
decided-by: calebn
evidence:
- #6 owner: "`edit` guests can edit through every surface they have, including the DAW, MCP, and transcript word selection."
- #1004 owner: "if someone has edit ability, they are trusted to approve." and "the host can undo it from History."
- #1006, #1011: a 2026-10-03 Chromium run found no guest transcript Select and guest MCP cuts that only proposed; both fixed
- #3786 owner (Caleb, 2026-11-12), asked "Tell me if listen-only guests should get the transcript too.": "Yes, I think it's useful still"
- #5998, #6019 owner amendments (Caleb, 2026-12-17): Commenters can record episode approval sign-off on live and pinned review links (not Deliver Listen) ("it doesn't actually have an immediate effect, just gives a sign off, that sounds fine"); Viewers stay listen-only; pending-edit approval (`ApproveEdits`) remains Editor-only.
enforced-by:
- tests/test_live_approval.py::test_live_approval_authz_roles_pinned_and_ws_broadcast
- tests/test_guest_document_gate.py::test_only_editors_decide_pending_suggestions
- tests/test_guest_document_gate.py::test_host_undoes_each_editor_mcp_change
- tests/test_guest_document_gate.py::test_selected_range_mode_follows_the_role_on_every_surface
- tests/test_selected_range.py::test_view_play_comment_guest_cannot_edit_or_suggest
- tests/test_guest_transcript_selection.py::test_detail_words_follow_capabilities_and_never_include_suppressed
- tests/test_guest_transcript_selection.py::test_a_share_with_no_role_reads_no_words
- tests/test_guest_transcript_selection.py::test_bootstrap_words_flag_matches_the_document_state_route
- tests/test_guest_transcript_selection.py::test_row_fields_the_client_overlay_compares_agree_on_every_route
- docs-sync: decision-sharing
supersedes: D-exact-range-guests-propose
-->

An Editor edits and approves pending edits (`ApproveEdits`), a Commenter only suggests edits (and, per the 2026-12-17 amendments, may record non-blocking **Approve episode** sign-off on a live or pinned review link, excluding Deliver Listen), and a Viewer stays listen-only on every surface. The role is read from the share's capabilities
(`review_role_for_capabilities`). No new permission level exists for this.

Selected-range edits (transcript words or a timeline range) follow the share's
role. Reading the transcript does not: every review role reads it, a Viewer
included (owner, 2026-11-12: "Yes, I think it's useful still"). A Viewer
receives each heard word's text and timing, so its Script follows playback and
a tap on a word seeks; it receives no confidence or unsure-word detail, and
selecting words, commenting and suggesting stay with the roles that hold them.
Suppressed words never reach a guest of any role, and a share that holds no
review role reads no words. Cut and muted words reach only an Editor (see
[Guest transcript words](#guest-transcript-words)). Guest document snapshots and edit updates preserve
the cut boundary. An Editor's also preserve the visible cutaway words. Their word references carry only
track and source IDs, preview index, text, and source times. The host preview
retains its words and marks suppressed references so the guest projection can
drop them before building an update. Struck words are left out of a guest's `words[]`. Guest utterance rows carry only the supported
identity, text, timeline, and word-overlay fields. Every projection retains
the metadata the client compares to decide whether a loaded word overlay is
still valid, including `locked_word_indices`. The timed words themselves
follow the guest's role and command grant. Reading follows
the review role (`guest_reads_transcript_words`); selecting follows the
document-command gate (`guest_selects_transcript_words`). Neither is a
permission of its own. A share that holds no role in full runs no document command, on the browser route and the
guest MCP alike. The
guest MCP derives its tool list from the same gate: `guest_submit_document_command`
needs a command the gate allows, and the Editor tools (render preview, media
upload) need every Editor command (`edit_commands_allowed`). The browser render
preview, render job, boundary context and media upload routes call the same
`edit_commands_allowed` (through `require_share_edit`), so both surfaces refuse
everyone but an Editor.

A link an assistant made is narrower than its role
([carries the assistant's limits](#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)).

The table describes live timelines (every unpinned link, Commenters included). Pinned Viewer and Commenter links play the published
version. Commenters can still comment, but document commands such as suggesting
a cut or mute are refused with `frozen_review_view`. Editor links, the host,
play-only links and unpinned links stay live. A pinned link whose published
version or timeline is unavailable asks the guest to get a new link from the
host. The host can publish a new mix and send a new pinned link. See
[Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605).

| Role | Reads the transcript (timed words) | Transcript **Select** | Range Cut / Mute (DAW, transcript, guest MCP) | Retime a pending edit | Approve / Reject pending edits | Approve episode (live & pinned review links, excl. Listen) |
|--------------|-----|-----|-----|-----|-----|-----|
| Editor | Yes, with confidence and unsure words | Yes | **Cut** / **Mute** apply at once, one History step | Any visible pending edit | Any visible one, exact range proposals included | Yes (**Approve episode** / **Re-approve episode** / **Withdraw**) |
| Commenter | Yes, with confidence and unsure words | Yes | **Suggest cut** / **Suggest mute** create a pending edit for review | Only its own suggestions (pending edits its share authored) | Refused | Yes (**Approve episode** / **Re-approve episode** / **Withdraw**) |
| Viewer | Yes: text and timing only, so the Script follows playback and a tap seeks | No | Refused by the document-command gate | Refused | Refused | Read-only status (`403 share_capability_required` on write) |
| A share with no role | No (no document access, so no transcript route answers) | No | Refused | Refused | Refused | Refused (`403 live_approval_unavailable`) |

In ShareCut Studio an Editor link's Review queue lists the pending edits with **Cut** and **Keep** (the commands are `ApproveEdits` and `RejectEdits`). Unsure-word fixes stay host-only, and the transcript check has HTTP twins but no Editor control yet (below): a cut that covers an unsure word is shown held ("The host checks the unsure word first.") with no Cut, and while the transcript is unchecked the server refuses an Editor's Cut, which shows under Needs attention until the host, or an Editor through the check twins, checks or waives it. A Viewer link's queue is comments only, and a Commenter link's also lists the guest's own suggestions.

An Editor also edits volume envelopes as the host does: `SetEnvelope` is in
the Editor command set, and the Studio's envelope overlay, envelope inspector
and touch create menu read `canEditEnvelopes`. Commenter and
Viewer links see envelopes view-only (owner, 2026-10-06; see
[touch-editor-decisions.md](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing)).

An Editor also writes the episode's podcast listing: `SetFeedField` and
`ClearFeedField` are in the Editor command set, limited to `item.*` keys (never
the show's `channel.*` settings) authored as a person. Commenter and Viewer links
are refused with `share_capability_required`. Any link that can view reads the
listing at `GET /api/review/{token}/feed`. See
[podcast-feed.md](podcast-feed.md#guests).

An Editor is trusted to approve: approving applies an edit. The host can
undo every change an Editor makes (applied cut or mute, approval,
rejection, retime) with one History Undo each.

One exception to that trust: an Editor's `ApproveEdits` of more than one edit never cuts a pending edit that covers an unsure transcript word (below `analysis.unsure_word_confidence`); it stays pending and is reported as held with reason `unsure_word`, whatever the payload's `skip_unsure` says. Approving one edit by name still cuts. Likewise every guest `ApplySuggestedActions` (one id or many) leaves a cut or shorten over an unsure word pending and names it in `held` and `held_unsure`, whatever the payload's `skip_unsure` says; the guest approves that one cut by name instead. There is no `apply_edit_plan` guest tool, but an Editor may submit the `ApplyEditPlan` command as the host does; a Commenter or Viewer is refused with `share_capability_required`. Guests see the `unsure` flag on words they receive but an Editor marks the transcript checked with `guest_transcript_refine_done` (or the HTTP check twins below, [gui-integration.md § Unsure words](gui-integration.md#unsure-words)).

The document-command gate (`policy.open_gate`, which reads the
`actor_policy` verdict for the submitting actor, with `policy.range_mode` and
`policy.may_decide_exact_range`; a Commenter's `ALLOW_OWN` verdict limits it to its own suggestions) enforces the table from the share's
role, whatever the surface; the Studio reads it from `rangeEditMode` and `canRetimePendingEdit` in
`gui/web/src/shareMode.ts`, plus `canReviewPendingEdit` for Approve / Reject,
only to choose affordances. Every pending edit a guest's document command creates
records `EditDecision.author`, `share:` plus the share's opaque registry `id`
(`share_capabilities.share_author`), on the browser route and the guest MCP alike.
`create_share` mints that id at random and the registry stores it beside the
token, so nothing in the author is derived from the token and a copied project
leaks no share credential. The id belongs to one share, not its slug: revoking and
recreating a link, or a coolname recycled after cooldown, gets a new id, and the
old suggestions belong to no guest. Host edits, and edits saved before
authorship, have no author and belong to no guest. An agent's edit carries `agent:<slug>` and
is held for the host at `agent_review` `required` (at `off` it applies as the agent's own step); a guest never receives agent-authored held rows. A Commenter retimes only
edits whose author is its own share, and coalescing never merges pending edits
with different authors (`transcript_cuts.coalesce_edits`). Every pending-edit row
in the projection carries its `author`, the same row for every guest, and the guest
bootstrap (`GET /api/review/{token}/project`) returns the guest's own `author`.
The Studio shows Retime on a suggestion only when the two match
(`canRetimePendingEdit`), so a Commenter sees it on its own suggestions and
nowhere else. The id is random and grants nothing: every guest route and the guest
MCP look a share up by its token, never by `id`, so another guest who sees an
author learns only which suggestions came from the same share.

Guest comment and reply names are display labels only (`guest_display_name`: trimmed, no control characters or angle brackets, 40 characters, Host, Agent and DAW suffixed ` (guest)`, blank is Guest) and never feed a capability check; the action-item `by` label gets the same treatment, the three fields are capped at 200 characters on the wire, and lone surrogates and zero-width-only names are dropped. Reserved names are compared after NFKC folding and without trailing punctuation (fullwidth Ｈｏｓｔ and `Host.` are suffixed). A lookalike of Host with letters from another script (for example Cyrillic) is not caught, and a ZWJ emoji sequence in a name falls apart into its parts because zero-width format characters are stripped: names are display labels, no authorisation reads them, and without accounts a real participant's name cannot be reserved.

### Decision: Guests receive clip step times

<!-- decision
id: D-guest-sees-clip-step-times
status: accepted
date: 2026-12-01
decided-by: Caleb, chat 2026-12-01 04:52Z ("Ok for guest to get step times")
evidence:
- #3062 judge ruling: the browser preview only runs for share guests, so a guest row without `timing` leaves the stepped schedule unreachable; the coordinator approved sending it as the default
- The owner answered "may guests see step times?" yes, so the rendered-WAV fallback is not taken
- A guest row gains only `timing` (`steps[{at, delta_sec}]`, `method`, `micro_fade_ms`); quiet spans and evidence never leave the host
enforced-by:
- tests/test_list_clips_timing.py::test_guest_payloads_carry_the_step_list_without_quiet_spans_or_evidence
- tests/test_list_clips_timing.py::test_guest_sanitizer_keeps_the_step_list_of_any_clip_row
- gui/web/e2e/guest-timed-clip-audio.spec.ts::a guest hears a timed clip's second piece after its hole, not at the first piece's shift
- docs-sync: decision-sharing
-->

A guest's clip rows carry the same step list as the host's, so the guest's
browser preview plays a timed clip as the render's pieces and its trim limits
and raw seek follow the steps. Step times are source seconds and nothing else:
no quiet spans, no evidence and no paths.

### Editor versus host

An Editor share link equals the host in most ways. The exceptions are written down
and kept short.

#### Superseded decision: An Editor holds every host document command

<!-- decision
id: D-editor-equals-host-commands
status: superseded
date: 2026-10-30
decided-by: calebn
evidence:
- #2729: Editor links run every host document command
- owner, 2026-10-30: "an Editor share link is equal to the host in most ways. The exceptions are written down and kept short."
- docs/design audit editor-parity, layer 1: the Editor lacked 44 of 76 document commands
enforced-by:
- tests/test_guest_document_gate.py::test_every_document_command_is_classified
- tests/test_guest_document_gate.py::test_the_editor_holds_every_command_the_host_runs_but_the_named_host_only_ones
- tests/test_guest_document_gate.py::test_editor_parity_command_gate
- docs-sync: decision-sharing
superseded-by: D-editor-deliver-skip-payload-gate
-->

Superseded in place by `D-editor-deliver-skip-payload-gate`, which retains all Editor command-parity rules and adds the payload gate for `SetDeliverSkip` (`chapters` and `feed` with listing edit permission only; `listen` and `clips` host-only).

#### Decision: An Editor holds every host document command, with payload gates for Deliver skips

<!-- decision
id: D-editor-deliver-skip-payload-gate
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5956: Editor links run SetDeliverSkip for chapters and feed (when listing edits are allowed), never listen links or clips
- #2729: Editor links run every host document command except named host-only commands and payload-gated fields
enforced-by:
- tests/test_guest_document_gate.py::test_every_document_command_is_classified
- tests/test_guest_document_gate.py::test_the_editor_holds_every_command_the_host_runs_but_the_named_host_only_ones
- tests/test_guest_document_gate.py::test_editor_parity_command_gate
- tests/test_deliver_skip.py::test_editor_set_deliver_skip_payload_gate
- docs-sync: decision-sharing
supersedes: D-editor-equals-host-commands
-->

An Editor link holds every document command the host runs. The only commands it
does not hold in `EDIT_COMMANDS` are the comment commands (`AddComment`,
`UpdateComment`, `ResolveComment`, `DeleteComment`, `AddReply`, `SetActionDone`,
`AddAction`), which follow the comment capabilities, and any command named in
`HOST_ONLY_DOCUMENT_COMMANDS` in `services/document_sync/capabilities.py`. That
set holds `ProposeSocialClips` (rerunning clip proposals recomputes the candidate list under the project lock, so it is the host's), `ApproveSocialClips` and `UpdateSocialClipDetails` (retitling and approving clips decides what exports, so it is the host's; an Editor can still add, trim and remove clips) and `SetRecordSessionName` (naming a record session is the host's) and `AcceptSessionSuggestion`, `SkipSessionSuggestion` and `SelectSessionTake` (deciding a staged record session is the host's; the `session_suggestions` field of the project payload is host only and is stripped from every guest view), and `RestoreHistory`, `SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot` and `UndeleteSnapshot` (going back rewinds everyone's steps, and snapshots belong to the host's history log; guests undo and redo only their own edits). A test fails when a new command type is in none of the Editor,
Commenter, comment or host-only sets, so a new command cannot ship unclassified.
Commenter and Viewer commands are unchanged.

The Editor gained transcript edits and word toggles, chapters, social clips,
effects, bleed commands, the stage and text cuts, `MoveByText`,
`RippleDeleteText`, `InsertGap`, the automation commands (`ApplyAutoEdits`,
`ProposeTighten`, `ApplyEditPlan`, `ShortenWordGaps`, `StripSilence`,
`FadeJoins`, `CrossfadeJoins`, `ApplyFadeRecommendationList`) and
`RenameProject` (the audit's contested default: rename allowed, delete not).
Every edit shows in History, and the host can undo it or revoke the link at any
time. The commands that record an author (`SuggestPendingEdit`,
`EditSelectedRange`, `SplitAtTime` and `DeleteClip`) attribute it to
`share:<id>`. `ShortenWordGaps` also receives the author, but only to skip the
host's audio-check override; the override a guest turns on is attributed to
`share:<id>` by the audio check itself. The other commands record no author.

Payload guards stay. A room tone fill needs a range, a guest `ApproveEdits` of
several edits and every guest `ApplySuggestedActions` hold pending edits over
unsure words, and a guest `AddEffect` or `ChangeEffect` cannot carry a `model` param, because that
names a file on the host. Every `AddEffect` caller, host or guest, has its params
checked against the effect's schema in `engines/effect_filters.py`: numbers are
bounded, `equalizer` `t` is one of `q`, `h`, `o`, `s`, `k`, unknown keys are
refused, and a value that is not a number is refused as `invalid_effect_params`.
An `arnndn` `model` may not contain `,`, `;`, `[` or `]`. Effect params already
saved outside the schema now fail at render with `invalid_effect_params`; they
used to render.

Owner routes stay host-only: a relayed call to one is refused with
`authz_denied`, and the tunnel forwards only `/api/review/{token}`. An Editor
reaches project work through a share-scoped twin under
`/api/review/{token}/daw/*`. Every twin is a row in `GUEST_OWNER_ROUTES`
(`services/collaboration/guest_routes.py`: method, path, rate-limit kind and
whether it needs `PODCAST_GUEST_RENDER`; every twin needs the Editor role), and
the `guest_route(name)` dependency in `gui/routes/review_editor.py` checks the token, the rate limit and
the Editor role and returns the share's workspace. A route with no row is denied,
and a handler never takes a project path from the client. Guest request models
extend `GuestRequest`, which refuses unknown fields. A guest sees a job only
through `GUEST_JOB_VIEW` (`services/jobs/job.py`), only when it belongs to the
share's project: another project's job answers 404. An Editor may poll a render
of the same project that the host started, because host and guests share one
render lock; the view is only id, status, current, total and fixed copy. The
registry covers the HTTP twins; the guest MCP tools are gated in `remote_mcp`, and the
pipeline, export, speaker and transcript twins have MCP tools (below and in the transcript section).

An Editor can watch and stop host work the way the host can: the project's job
status (`…/daw/pipeline/status`), one job's status, its event stream
(`…/events`) and cancel (`…/cancel`), all under `…/daw/pipeline/jobs/{job_id}`. A
job id that is unknown, belongs to another project, has no project (bootstrap,
agent) or is not a job of the kind the route serves (pipeline jobs on `…/pipeline/*`,
render previews on `…/render-preview/{job_id}`) answers the same 404 `job_not_found`
body, on status, events and cancel, through the `guest_job_route` dependency. The
event stream carries only the fixed-copy view, re-checks the job's project and the
share every few seconds, ends when the job ends, the link is revoked or expires, or
an hour passes, and allows four open streams per link. None of these routes needs
`PODCAST_GUEST_RENDER`, because they spend no host CPU; cancel in particular works
with the flag off, so the host can turn it off and still let an Editor stop a
running job.

An Editor can also start the run (`POST …/daw/pipeline/run`, **202**), with the same
steps the host can pick except export. The body is `GuestPipelineRunRequest`:
`from_step`, `only_step`, `skip_steps` (at most one per step), `force_transcribe` and
`retime_words`, and nothing else (a path, config, `use_working_set`, `unattended`,
`enabled_steps` or `overwrite_edited` is a 422; `overwrite_edited` is not offered, so a guest
run never replaces hand-edited transcripts). `export_deliverables` is never run for a guest:
naming it in `from_step` or `only_step` answers 400 `pipeline_step_not_shared`, and every
guest run skips it. The run uses the host's working-set config for the share's project, read
as a copy without staging or changing it, so a guest run does not change the staged working
set. If the host set the project to attended runs, the start answers 409 `pipeline_attended`
before any job starts; with nothing staged the run is unattended. Starting spends host CPU,
so it needs `PODCAST_GUEST_RENDER` like a render preview. Unknown step names answer the
owner's 400 codes. A busy slot, including one held by a host job, answers 409 `job_running`
with the same fixed copy as a render preview. A whisper model or a word aligner that is not
usable answers 409 `model_needed` with the guest copy before any job starts: the model
checks only read the cache and never download, so a guest cannot start a download. The
response is the same fixed-copy job view, never the job snapshot, and the new job is
reachable through the status, events and cancel twins.

An Editor can start the mastered-deliverables export (`POST …/daw/export`, **202**) and
follow it on its own twins: the project's export jobs (`…/daw/export/status`, so a reload can
find a running export) and one job under `…/daw/export/jobs/{job_id}` (status, `/events`,
`/cancel`).
The pipeline twins stay pipeline-only and the export twins serve only `export` jobs
(`GUEST_EXPORT_KINDS`), so a job of the other kind answers the same 404 `job_not_found` on
either set; the project status listing and the guest MCP render tools are unchanged. The body
is `GuestExportRequest`: `formats`, a list of one to three distinct names from `mp3`, `flac`
and `m4a`, or omitted for the host's configured formats; nothing else (a `path`, `dest`,
`output_dir`, `filename`, `ext`, `codec` or `extra_args` is a 422, and so is any other format
name). The owner route takes full format entries (`ext`, `codec`, `format`, `bitrate_kbps`,
`sample_rate`, `channels` and `extra_args`, the last passed to FFmpeg and `ext` becoming the
file suffix), so none of those can be offered; the host maps each name to a fixed entry
(`GUEST_EXPORT_FORMATS`: MP3 fixed at 128 kbps whatever the host configured, FLAC, and the
pinned M4A preset). Files always go to the project's own export folder under the project's
name.

An Editor can list and download what that export wrote (`GET …/daw/export/files` and
`…/daw/export/files/{id}`; the second takes the folder-relative id, so `clips/a.wav` works), or every
current file at once as one zip from `…/daw/export/archive`. The archive holds only files an Editor can
already download one by one and takes the same per-share audio stream slot, so it widens no access. A host's
archive ticket covers the same files for 30 minutes, like the listing's per-file tickets together.
The Editor’s Deliver Files section shows when the listing is loading and offers a retry if it fails.
The listing also carries `exporting`, true while an export of the project is queued or writing (the state
that makes a download answer 409 `export_running`). An export started from the CLI or the stdio MCP in
another process counts too, while it writes: each export of the deliverables, a variant or the social clips
holds its own lock file under `artifacts/exporting/` and the server asks whether anyone holds one. A file
left by a killed export is swept by the next check once it is a minute old. The poll revision includes it, so a visible Files page
sees the flip without a file change. The listing also carries `guest_render`, whether the host has turned on
`PODCAST_GUEST_RENDER` (the check behind the 403 on the start), read on every request and part of the poll revision.
The Files section offers an Export button for an Editor, also with an empty list: it posts an empty body so the
host's formats apply, is disabled with a reason while `guest_render` is false or an export runs, and reads the
export status once when an export ends to say a failure in fixed copy. While it is true the rows and Download all are disabled with
“Exporting now. Download when it finishes.” and the page polls every 5 seconds instead of 30.
Both are Editor twins in `GUEST_OWNER_ROUTES` (`GET …/daw/export/files` spends the `mutate` rate bucket because re-rendering transcript, chapter and feed text in memory to judge `current` is host-heavy work; `GET …/daw/export/files/{id}` and `…/archive` spend the `read` bucket plus an audio stream slot) and need no
`PODCAST_GUEST_RENDER`, since they only read files the host already made; a Viewer or
Commenter link is refused with `share_capability_required` by the registry's one capability
check. The listing carries names, kinds, labels, sizes and a `current` flag, never a host
path. A download looks its id up in a fresh listing (a client never supplies a path), serves
only a regular file inside the export folder, and answers 404 `export_file_gone` for anything
else and 409 `export_running` while an export of the project runs. A download holds one of the
share's audio concurrency slots (`PODCAST_RATE_LIMIT_AUDIO_CONCURRENT`) until it ends, so an
Editor past the cap gets 429 `rate_limited` and a `Retry-After`. Transcript, chapters and feed
downloads take no slot. Every guest of the link shares that cap, so a Viewer's audio can be
refused while an Editor's downloads are open.

An Editor downloads an audio file only while what it holds is still shared, by the same rule as a
[published mix](#guest-mix-downloads). Each export that runs from a mix of the
current edit records in `artifacts/export_held_audio.json` which spans of which recordings the file
holds. A clip records the spans inside its own window, padding included. A download, and each audio
member of the archive, is served only when every recorded span is still on the shared timeline and
its track is not muted. A cut or mute of that audio refuses it, and Undo allows it again. A change
that leaves the audio alone does not: a rename, a comment, or removing or retiming the social clip
candidate. A refused download answers `409 export_out_of_date`, the listing sends
`downloadable: false`, the page offers no link and the archive leaves the file out.

A file has no record when the mix did not match the edit as it was written, when it was exported
before this was recorded, or when it changed on disk since. Editors are refused those. Export again
to download them. The `current` flag keeps its own meaning, so a file listed as out of date can
still download. The archive holds the files that are both current and downloadable. The host's own
listing and downloads are unchanged.

An Editor's export is the host's export (an Editor can do what the host can on the episode),
and nothing is suppressed. It masters the project if the master is stale, then writes the
master WAV, the transcript sidecars (SRT and Markdown, and a VTT or TXT already there), the
chapters file and the feed file per the host's settings, saves the project (the feed guid and
number, the master hash and QC), and replaces same-named deliverables already in the export
folder; there is no undo and the job does not record which link started it, so the host log
carries an INFO line naming the share (`share:<id>`). Choosing `formats` replaces the
host's list for that run (a host `mp3` at 192 kbps or an `m4a` the host configured is not
rewritten and is left as it was); omitting `formats` runs the host's whole export config,
including its bitrates, sample rate, channels and extra FFmpeg arguments. Any Editor can
cancel any export of the project, including one the host started, and sees it in the
listing. Starting spends host CPU, so it needs `PODCAST_GUEST_RENDER`; the twins do not, and
cancel works with the flag off. The start does not wait for a mix rebuild: a busy slot, including a mix rebuild of
the same project, answers 409 `job_running` with the fixed copy at once (the owner route
still waits for a rebuild). It does wait up to 120 s while a background transcript reconcile of the project is pending, then answers 409 `job_running` "The transcript is still updating. Try again when it finishes." The job view says only running, done or failed ("Export failed", whatever the cause);
the job view carries no paths, and the files come from the listing and download twins above.
Bounce (it names track ids, the raw stems exception) stays host-only here.

An Editor on a guest MCP session (the share's remote MCP URL, a link with `mcp`) gets the pipeline,
export and speaker twins as tools, offered by the same gate as the other Editor tools
(`edit_commands_allowed`), so a Viewer or Commenter is not offered them and is refused with the
fixed `share_capability_required` copy (JSON-RPC `-32003`) if it calls one anyway. Each tool runs
the same core as its HTTP row (not an HTTP call), with the same bounds (the `Guest*Request` model
is the tool's argument schema and an unknown argument is `-32602`), the same job views and the same
codes. A start (`guest_pipeline_run`, `guest_export_start`, `guest_speaker_split`) needs
`PODCAST_GUEST_RENDER` like its row and spends the mutate rate bucket, as do the cancel tools and
`guest_speaker_move_lane_span`; the status and job tools spend the read bucket and, like the HTTP
twins, work with the flag off. Per family there is a status tool (`guest_pipeline_status`,
`guest_export_status`, `guest_speaker_status`: the project's jobs), a job tool (`…_job`, by
`job_id`) and a cancel tool (`…_job_cancel`); a job of another kind or project is a
`job_not_found` refusal. The `/events` streams stay HTTP-only: an agent polls the job tool. A
refusal reaches the agent as an `isError` result with its `error_code` and fixed copy, never the
host's text: a busy slot is `job_running`, a missing speaker model `model_needed` (nothing is
downloaded), an attended project `pipeline_attended`. Export and speaker starts and the lane move
record the share as `share:<id>` in the host log, as the HTTP rows do (the export start no longer
logs a token prefix); the pipeline start logs nothing about who started it.

An Editor also reads the project's edit state, as the host does. `GET …/daw/edit-impact` is the
host's edit impact report (CLI `edit impact`, `edit_impact_report`): net seconds shortened in total and per
track, edits applied and pending review, clip and gap counts, the timeline length, and the
segments behind the numbers (`id`, `track_id`, `start`, `end`, `duration_sec`, `reason`,
`applied`, `review_required`), at most 500 with `segments_total` saying how many there are;
`?markdown=true` answers `{"markdown": …}` instead: the host's Markdown report format over the same
filtered numbers, listing at most 50 segments as the host's does, with `(withheld)` where a value
is withheld. `GET …/daw/social-clips` is the
host's list of social clip candidates (`list_social_clips`), at most 500 with `total`, filtered by
`?approved=` and `?review_required=`; each clip carries its score, reasons, title, caption,
excerpt, speaker and review state, and `exported` says whether the host has a current export of it (false once the clip is retimed or
retitled, until it is exported again), never where. Free text, track ids and clip ids that name a host path are sent as null (a withheld track in
the per-track seconds is keyed `(withheld)`); the answers carry no path. Host-only internal
edit reasons (`nl:*` such as `nl:match:<query>`, `agent:*`, `host:*`, `focus:*`, `pipeline:*`)
are mapped to `"Edited by host"` in guest views (`applied_edits.records`, `pending_edits` across
all word modes, and `edit_impact` JSON/Markdown) while guest/tighten reasons stay intact and host
History/reports remain unchanged. Both `guest_edit_impact_view` and `guest_social_clip_view` honor
the share's pinned frozen snapshot (`timeline.json`, returning 409 `frozen_review_view_unavailable`
if missing) for pinned Viewer/Commenter rows, while Editor and unpinned (`follow_latest=True`) links
read the live project as the host does. Both are reads (read rate bucket, no
`PODCAST_GUEST_RENDER`, nothing recorded) and their MCP twins are `guest_edit_impact`,
`guest_social_clips`, and `guest_deliver_status` (twin of `GET …/daw/deliver/status`, omitting
host-only `listen` and `clips` rows and skips), offered by the same Editor gate; a Viewer or a Commenter gets 403
`share_capability_required` (`-32003` over MCP). The query takes only those fields (an unknown
one is a 422, `-32602` over MCP). The `edit_impact` and `social_clips` fields of the Studio
project view stay placeholders (zero and empty) for every role: that view is pushed to all guests
through one shared event stream, so showing an Editor the real values there needs a per-role
stream. The Editor’s Player and Deliver read the same cut total from the existing edit-impact
route and refresh it when the saved edit head changes. Approving (`ApproveSocialClips`), proposing
(`ProposeSocialClips`), retitling (`UpdateSocialClipDetails`), and exporting social clips stay
with the host; an Editor adds, changes, rejects (`RejectSocialClips`), and deletes a candidate by
document command.

An Editor also gets twins of the transcript tab's tools, under `…/daw/transcript/`, as the
project's workspace. The rule is the same as for the rest of the Editor's powers: an Editor does
what the host does, and the exceptions are the written list below. None of these starts a job,
so none needs `PODCAST_GUEST_RENDER`. The body never names a path, and `GuestRequest` refuses any
field not listed (a 422), which is stricter than the host's routes: text fields have lengths the
host's do not, and `formats` is a closed list, so an unknown format is a 422 where the host's
route answers 400.

- Vocabulary: `GET` and `PUT …/vocabulary`. The `PUT` body is `terms`, `guest_names` (at most
  100 entries of 100 characters, counted before trimming) and `base_revision` (at most 64
  characters, required); a stale revision is 409 `vocabulary_conflict` unless the saved lists are
  already the ones sent, as for the host, and
  saving changes what the next transcription is primed with, as it does for the host. Both
  answers carry only `terms`, `guest_names`, `prompt_limit`, `revision` and
  `needs_retranscription`: the show title and the tracks with hand edits are not sent. The
  service stores no author, so only the host log says who saved: an INFO line naming the share
  (`by=share:<id>`, on the HTTP route and the MCP tool alike; no token prefix is logged). Guest socket, pump and revoke log lines name a link by its share id the same way, and uvicorn's request and WebSocket lines pass through `gui/log_redaction.py` (#3877).
- Transcript check: `GET …/refine/status`, `POST …/refine/done` (`notes`,
  `expected_fingerprint`; 409 `transcript_changed` when the transcript no longer matches) and
  `POST …/refine/waive` (`reason`). An Editor's mark clears the host's gate exactly as the
  host's would, in every mode: the gate looks only at the status and the transcript
  fingerprint, so a pipeline run that waited on the check (the host's, or a guest's with
  `PODCAST_GUEST_RENDER`) proceeds, and so do the Editor's own gated edits. The record in the
  project says who acted: the host's routes write `source: "user"`, and an Editor's write `share:`
  plus the link's registry id (the same actor string `EditDecision.author` carries), so an Editor
  cannot appear as the host or an agent, and the body has no `source`. The History step is the
  link's too. The Review stage does not show the actor or the note, so the host sees a cleared gate
  and cannot tell there whose mark it is; the status response has it (`source` is `share:<id>`).
  `notes` and `reason` are at most 500 characters and are stored after the fixed marker "From an
  Editor link: ". A done mark without `expected_fingerprint` is accepted, as for the host, and a
  repeat while done writes nothing. A waiver never overwrites a gate that is already clear (done or
  waived, by the host or anyone): it leaves the record as it was and answers the status. A done mark
  does replace a waiver, as the host's does. The status an Editor gets is the host's view with
  `notes` always empty (the host's free text is not shown, nor an Editor's own), a `share:` source
  shown as `guest`, and the host's `source` and `updated_at` as they are. The waive twin answers
  that status view, not the host's raw gate record.
- Read-only: `POST …/replacement-preview` (`search`, at most 200 characters and 20 words,
  `replacement`, at most 500, `match_case`) and `POST …/word-timing-context` (`target`,
  `expected_word`, strings capped at 200; 409 `transcript_timing_changed`, 404 `word_not_found`).
  Both answer what the host's routes do and write nothing; they spend the `mutate` rate bucket for the rate limit. The preview holds the project's commit lock while it scans, which is why its search is
  shorter than the host's.
- Transcript files: `POST …/export` (`formats`, one to five distinct of `txt`, `md`, `readable.txt`, `srt` and
  `vtt`, default `md` and `srt`; `dry_run`; `with_text`); the Files listing (`GET …/daw/export/files`)
  lists them. The files go to the
  project's own `export/` folder under the project's name, the same place as the host's, and
  replace same-named `.txt`, `.md`, `.readable.txt`, `.srt` and `.vtt` files there (a host's hand-edited
  transcript with that name included): there is no backup and no undo, and an export may also
  save the project when it had to build the combined transcript. The body names no folder or
  file. The write is synchronous and takes the project's render lock for up to 30 seconds (503
  `export_busy` after that, or at once when the concurrency slots are full; 409
  `transcript_empty` when every word is cut or muted, `transcript_missing` before anyone transcribed it). Transcript writes share a global cap of 2 concurrent
  slots (`EXPORT_SLOTS`) across host HTTP/MCP and guest exports, while guests hold at most 1 of
  those 2 slots (`GUEST_EXPORT_SLOTS`), always reserving 1 slot for the host so concurrent guest
  exports cannot starve the host. Reading copy refuses an ambiguous combined-only partial cut
  with `readable_timing_unavailable` before publishing any selected file; its fixed guest message
  offers Text or Markdown instead. `dry_run` writes nothing and takes neither the lock
  nor a slot, and `with_text` adds the reading text of the transcript, which an Editor can already
  read. The host's answers name each file's absolute `path`; the twins send only an allowlist
  (`format`, `name`, `bytes`, `language`, `written`, `current`).

The eight transcript twins are also MCP tools for an Editor on a guest MCP session, offered by the
same gate (`edit_commands_allowed`): `guest_transcript_vocabulary_get` and `_vocabulary_put`,
`guest_transcript_refine_status`, `_refine_done` and `_refine_waive`,
`guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`,
and `guest_transcript_export`. A Viewer or Commenter is not offered
them and gets the fixed `share_capability_required` refusal (`-32003`). Each runs the same core as
its row (not an HTTP call): the `Guest*Request` model is the tool's argument schema (an unknown or
out-of-bound argument is `-32602`), the answers are the same allowlisted views, and a refusal is
an `isError` result with the row's code and the fixed guest copy (`vocabulary_conflict`,
`transcript_changed`, `transcript_timing_changed`, `word_not_found`, `transcript_empty`, `transcript_missing`,
`export_busy`). Only the done mark and the waiver store the share (`share:<id>`, as the HTTP rows do); the
vocabulary save and the transcript export only log it (`by=share:<id>`). Writes (`_vocabulary_put`, `_refine_done`, `_refine_waive`,
`_export`, a dry run included) and host-heavy reads (`_replacement_preview`, `_word_timing_context`) spend the mutate bucket, `_vocabulary_get` and `_refine_status` the read bucket; none needs `PODCAST_GUEST_RENDER`.
The global two-slot limit (`EXPORT_SLOTS`) on transcript writes is shared across host HTTP/MCP
and guest HTTP/MCP exports, with guests capped at one slot (`GUEST_EXPORT_SLOTS`) so one slot is
always reserved for the host.

An Editor also splits a one-track recording into speaker lanes and moves a range between sibling
lanes, under `…/daw/speaker/`, as the project's workspace; the body names no path.

- Split: `POST …/speaker/split` (`track_id`, `speaker_count` 2 to 8, optional `names` and
  `enrollment`) starts the host's `split_speakers` job and answers 202 with the fixed-copy job
  view. It needs the host's `PODCAST_GUEST_RENDER` opt-in and the start rate bucket, like a
  pipeline run, and a guest split holds the host's whole job slot while it runs (a busy slot is
  409 `job_running` at once, and the host's own pipeline, export and render wait for it).
  - `names` (at most 8, 1 to 80 characters) and the keys of `enrollment` must have visible text
    and no control characters (422 otherwise). They become the lanes' labels and speaker names,
    and the first name renames the original track too; lane ids are made from them with the
    host's slug rule. Nothing else is checked: an Editor can already set these with
    `SetTrackMeta`.
  - `enrollment` maps a speaker's name to voice samples, spans of the track's source recording
    in seconds (`[start, end]`, finite, `0 <= start < end`, at most 16 per name). They are numbers
    read from the track's own media, never a file or a path. This is stricter than the host's
    route, which has no limit on seconds: overlapping or touching spans are merged, and the
    merged length may be at most 600 s per name and 1800 s in all (422 beyond), because every
    quarter second of a sample is embedded inside the one job slot. A span that starts at or after
    the track's declared length is 400 `enrollment_past_end` before any job starts (a track with
    no declared length is not checked, and a sample past the end is then a failed job).
  - A model the split needs that is not downloaded is 409 `model_needed` with fixed copy: no
    model name, size, command or path, and nothing is downloaded. Other refusals keep the host's
    status and code with fixed copy: 409 `speaker_backend_unavailable`, 400 for the split's own
    codes (`speaker_split_no_media`, `speaker_split_already_split`, `speaker_names_count_mismatch`
    and the like). The host's route also turns an uncoded `ValueError`, `FileNotFoundError`,
    `RuntimeError` or `ImportError` into 400 `speaker_split_invalid` / 409
    `speaker_split_unavailable` with the error's text; the twin does not: any uncoded error is the
    fixed 500 `internal_error`, since its text can name host paths.
- Follow it: `GET …/speaker/status`, `GET …/speaker/jobs/{job_id}`, its `/events` and
  `POST …/speaker/jobs/{job_id}/cancel` reach `split_speakers` jobs of this project only
  (`GUEST_SPEAKER_KINDS`); a job of another kind, project or id is the same 404 `job_not_found`,
  and the pipeline and export twins do not serve a split. They work with the flag off.
  - The job view says only running, done, failed or cancelled, with fixed copy ("Speaker split
    failed", whatever the cause, including a failure that only shows once the audio is read):
    the result (lanes, flagged turns) is not sent, so an Editor sees the new lanes in the
    document and the host's History holds the one undo step.
  - Cancel is scoped to the project, not the link: any Editor can stop any split, one the host
    started included, as with the pipeline and export twins. A cancel that lands while the split
    is being committed can read "cancelled" with the lanes already in place.
  - Revoking or expiring a link closes its event stream but does not stop a split already
    running; the host cancels it.
- Move: `POST …/speaker/move-lane-span` (`from_lane`, `to_lane`, `timeline_start`,
  `timeline_end`, finite, the end after the start: 422 otherwise) is synchronous and is the host's
  `SpeakerService.move_lane_span`: one undo step that gives what `from_lane` plays in the range,
  cuts inside it included, to `to_lane`. It needs no flag. Refusals (400, with the host's code and
  fixed copy): the same lane, lanes that are not siblings of one split, a range where the lane
  plays nothing of the recording or plays audio that was added later, and a `to_lane` that plays
  something else at that time. The answer is an allowlist: `from_lane`, `to_lane`, `source_start`, `source_end`,
  `mute_region`, `words_moved` and `history_head_id` (the id of the host's undo step). As for the
  host's route, the timeline range is mapped to the source when the move is committed, so a host
  edit landing just before can shift the range.
- Attribution: neither service records an author, so the project history does not name the Editor
  and the host cannot tell a link's split or move from its own in History (the document journal
  notes it as the agent's). The host log carries an INFO line with `share:` plus the link's id.
  This is a disclosed gap that a later change can close by giving the services an actor.

The speaker doctor (`GET /api/speaker/doctor`) has no twin: it reports the host's recognition
backend, which is host machine detail.

A refusal on these twins keeps the host route's status and code with fixed guest copy, never the
host's message, and anything else is the fixed 500. The host's routes are unchanged and a
relayed call to one is still refused.

#### Superseded decision: Editor host-only exceptions

<!-- decision
id: D-editor-host-only-exceptions
status: superseded
date: 2026-12-03
decided-by: calebn
evidence:
- #2729 (2026-10-30): "an Editor share link is equal to the host in most ways. The exceptions are written down and kept short."
- #2729 (2026-12-03): owner approved documenting full History diff, rendered seam A/B, and guest MCP feed writes as explicit host-only exceptions, retaining current guest controls and Deliver surfaces, and deferring guest MCP feed tools to #2684.
enforced-by:
- tests/test_gui_project_gate.py::test_every_route_refuses_a_relayed_caller
- tests/test_gui_speaker_boundary_gate.py::test_every_route_refuses_a_relayed_caller
- tests/test_security_hardening.py::test_owner_routes_reject_relayed_requests
- tests/test_share_http_mcp_parity.py::test_share_http_mcp_parity_check_passes
- tests/test_feed_guest.py::test_a_guest_agent_edits_through_the_generic_command_tool_only_as_an_editor
- docs-sync: decision-sharing
superseded-by: D-editor-deliver-host-only-exceptions
-->

Superseded in place by `D-editor-deliver-host-only-exceptions`, adding `SetDeliverSkip` host-only outputs (`listen`, `clips`) and filtered `guest_deliver_status` to the explicit Editor restrictions.

#### Decision: Editor host-only exceptions (with Deliver skip and status scoping)

<!-- decision
id: D-editor-deliver-host-only-exceptions
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- #5956: Editor links run `SetDeliverSkip` for `chapters` and listing-editable `feed` only; `listen` and `clips` stay host-only on both `SetDeliverSkip` and `deliver/status` (`guest_deliver_status`, `ProjectView.deliver_skip`/`deliver_empty`)
- #2729 (2026-12-03): settled host-only exception list for Editor links
enforced-by:
- tests/test_gui_project_gate.py::test_every_route_refuses_a_relayed_caller
- tests/test_gui_speaker_boundary_gate.py::test_every_route_refuses_a_relayed_caller
- tests/test_security_hardening.py::test_owner_routes_reject_relayed_requests
- tests/test_share_http_mcp_parity.py::test_share_http_mcp_parity_check_passes
- tests/test_feed_guest.py::test_a_guest_agent_edits_through_the_generic_command_tool_only_as_an_editor
- tests/test_deliver_skip.py::test_editor_set_deliver_skip_payload_gate
- docs-sync: decision-sharing
supersedes: D-editor-host-only-exceptions
-->

The Editor does not get the routes, tools, or powers below. These eleven
exceptions are the settled host-only list for Editor links; the routes and tools
in them are not document commands, and dedicated guest MCP feed tools stay
deferred to `#2684`.

1. Manage share links and roles, including the MCP URL. An Editor could mint
   stronger links or lock the host out.
2. Control the recording room: start, stop, end, replace invites, land or
   discard takes, assign tracks. The live session belongs to the host.
3. Delete, move or open other projects, and anything that takes a host file
   path. That is the host filesystem.
4. Online-sharing and tunnel setup, the host account, model downloads and
   settings, and API keys.
5. Publish or upload credentials and the act of publishing to a hosting
   provider. Over HTTP and Deliver (`POST /api/review/{token}/feed/edit`,
   `POST /api/review/{token}/feed/write`, and `SetFeedField` / `ClearFeedField`),
   Editors can edit episode values, plain show values, and write the feed file,
   while dedicated guest MCP feed tools stay deferred to `#2684`.
6. Diagnostics bundles and agent handoff. They carry host logs and paths, and
   run code on the host.
7. Raw stems and rendering outside the project: waveform PCM and a custom
   export folder.
8. Deleting an episode. Renaming a project is allowed.
9. Full History diff (`GET /api/history/diff`, `history_diff_tool`), going back to an earlier point (`RestoreHistory`), and named snapshots (`SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot`, `UndeleteSnapshot`). Editors can
   undo and redo their own edits (`UndoHistory` / `RedoHistory`), while full
   project history navigation, checkpoints, and diffs stay host-only.
10. Rendered seam A/B audition (`POST /api/boundary/audition`,
    `GET /api/boundary/audition/{opaque_id}/{side}`). Editors can read trim and
    roll limits with `POST /api/review/{token}/daw/boundary/context`, roll or
    trim a seam (`RollClipJoin` / `TrimClipEdge`), and hear the full mix, while
    rendered before/after seam A/B stays host-only.
11. Dedicated guest MCP feed tools and writes (no `feed_read`, `feed_set`,
    `feed_unset`, or `feed_write` guest MCP twins, deferred to `#2684`). Over
    guest MCP, an Editor writes episode `item.*` pins with
    `guest_submit_document_command` (`SetFeedField` / `ClearFeedField`) and
    reads the listing over HTTP (`GET /api/review/{token}/feed`); plain show
    edits and writing the feed file are available to Editors over HTTP and
    Deliver, not guest MCP.
12. Skipping host-only Deliver outputs (`listen` and `clips`) and reading their
    Deliver status rows. An Editor can skip/include `chapters`, and `feed` when
    listing edits are permitted (`SetDeliverSkip`, payload-gated in
    `authorize_document_payload`), and reads `episode`, `chapters`, and `feed`
    via `GET /api/review/{token}/daw/deliver/status` (`guest_deliver_status`)
    and `ProjectView` (`deliver_skip`, `deliver_empty`); `listen` and `clips`
    are refused on `SetDeliverSkip` and stripped from guest views.

### Superseded decision: Every guest proposes exact range edits

<!-- decision
id: D-exact-range-guests-propose
status: superseded
date: 2026-10-03
decided-by: calebn
evidence:
- #532, shipped in #932: "The host applies and exports; all edit/suggest guests and supported agents propose."
superseded-by: D-guest-powers-follow-capabilities
-->

The first exact range release (#532) let only the host apply a range edit.
The decision above replaced that for `edit` guests on 2026-10-06. Agents
still propose, and export stays host-only
([daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges)).

### Decision: Host agent edits wait for the host while review is on

<!-- decision
id: D-host-agent-edits-wait-for-the-host
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- owner, #3125 item 4: the host can do everything; agent (MCP) edits are credited to the agent and wait for host approval by default; guests do only what their role allows
- owner, 2026-12-24, "Leave it as today": the assistant keeps making links and running recording sessions on its own
- #3125 part 9b: refusing an assistant guest comments on and export cancel is a default, not an owner ruling; the owner can still override it
- #3125 part 9c: refusing take discard, the Listen link update and a publish that review links would play is a default, not an owner ruling; the owner can still override it
- owner, #7096: delegated sharing uses one host authorization decision across GUI, CLI and MCP; roll back the blanket agent refusal for non-loopback Studio launch, honor scoped host approvals, let the host approve and resume in Studio without rerunning commands, and keep the actual actor in Activity
enforced-by:
- tests/test_cli_held_twins.py::test_a_cli_command_waits_as_its_mcp_twin_does
- tests/test_actor_policy_matrix.py::test_the_agent_column_drives_real_submits
- tests/test_agent_review_policy.py::test_a_setting_that_flips_twice_is_a_retryable_conflict
- tests/test_agent_review_policy.py::test_the_override_flag_is_refused_from_an_agent_outside_a_hold
- tests/test_actor_policy_matrix.py::test_every_agent_cell_is_covered_by_a_parametrized_case
- tests/test_agent_flip.py::test_review_required_false_from_agent_still_pends
- tests/test_agent_flip.py::test_agent_cannot_approve
- tests/test_agent_flip.py::test_host_only_tools_refuse_an_agent
- tests/test_agent_flip.py::test_a_host_storage_apply_still_changes_the_project
- tests/test_agent_tool_writes_pinned.py::test_every_pinned_tool_is_registered_and_named_in_the_decision
- tests/test_agent_tool_writes_pinned.py::test_no_unlisted_tool_writes_for_an_agent
- tests/test_agent_pipeline_limits.py::test_an_approved_run_stops_at_a_gate_the_default_batch_mode_would_waive
- tests/test_agent_pipeline_limits.py::test_an_agent_cannot_change_what_the_gates_and_speaker_count_read
- tests/test_held_pipeline_run.py::test_a_held_call_runs_nothing_and_downloads_nothing
- tests/test_held_transcribe_track.py::test_a_named_track_alone_is_transcribed_after_approval_in_one_undo_step
- tests/test_held_storage_transfers.py::test_a_held_copy_uploads_nothing_until_approved
- tests/test_agent_pipeline_limits.py::test_an_agent_network_studio_launch_follows_delegated_sharing_policy
- tests/test_delegated_sharing_parity.py::test_gui_cli_mcp_network_launch_parity_at_required_and_off
- tests/test_delegated_sharing_parity.py::test_studio_approve_resumes_without_rerunning_and_honors_scoped_approval
- tests/test_delegated_sharing_parity.py::test_scoped_approval_expiry_and_revocation_re_gate_all_surfaces
- tests/test_delegated_sharing_parity.py::test_guest_boundaries_remain_strictly_closed
- tests/test_delegated_sharing_parity.py::test_adapters_do_not_reintroduce_split_delegated_sharing_refusals
- tests/test_agent_pipeline_limits.py::test_an_agent_cannot_replace_a_hand_edited_transcript
- tests/test_agent_share_record_limits.py::test_an_agent_makes_and_ends_links
- tests/test_agent_share_record_limits.py::test_an_agent_makes_the_listen_link_but_cannot_repin_it_by_making_another
- tests/test_agent_share_record_limits.py::test_an_agent_pauses_and_resumes_a_link
- tests/test_agent_share_record_limits.py::test_an_agent_runs_the_recording_session
- tests/test_agent_share_record_limits.py::test_a_link_an_agent_makes_publishes_the_first_review_version
- tests/test_agent_share_record_limits.py::test_a_listen_link_an_agent_makes_is_what_follow_links_play_with_no_active_version
- tests/test_agent_share_record_limits.py::test_an_agent_never_cancels_the_hosts_export
- tests/test_agent_share_record_limits.py::test_an_agent_never_discards_a_take
- tests/test_agent_share_record_limits.py::test_an_agent_never_repins_a_listen_link
- tests/test_agent_share_record_limits.py::test_an_agent_cannot_publish_what_links_would_play
- tests/test_agent_share_record_limits.py::test_an_agent_publishes_an_inactive_version_beside_the_active_one
- tests/test_agent_irreversible.py::test_the_rows_that_ask_are_the_ones_listed_and_hold_at_off
- tests/test_agent_irreversible.py::test_what_runs_unasked_is_undone_by_the_host
- tests/test_agent_irreversible.py::test_at_off_a_second_export_asks_and_replaces_nothing
- tests/test_agent_irreversible.py::test_at_off_a_run_signs_no_review_for_the_assistant
- tests/test_agent_irreversible.py::test_what_may_lose_something_never_reaches_an_older_studio
- tests/test_held_review_and_tracks.py::test_an_agent_call_waits_and_approval_applies_it_once_without_a_history_step
- tests/test_held_review_and_tracks.py::test_another_reviewer_never_reads_whose_approval_was_cleared
- tests/test_held_review_and_tracks.py::test_a_track_move_waits_and_steps_history_only_once_takes_are_staged
- tests/test_cli_agent_policy.py::test_every_command_is_classified_once
- tests/test_cli_agent_policy.py::test_a_waiting_command_is_refused_and_writes_nothing
- tests/test_cli_agent_policy.py::test_a_gated_command_writes_only_by_submitting
- tests/test_cli_studio_handoff.py::test_waiting_command_from_an_agent_never_reaches_an_older_studio
-->

At `agent_review` `required` a host MCP agent's document commands never change
the saved episode directly; review is off unless the host turns it on ([D-agent-edits-apply-at-once](#decision-assistant-edits-apply-at-once-and-review-is-opt-in)). Each command has one agent outcome in the policy table: held (a pending item
credited `agent:<slug>`, answered `pending_host_approval`), proposed (a native
pending item with the same credit), refused (`actor_not_permitted`), allowed
(notes and proposals that change no audio), or allowed on the agent's own item
only. An agent cannot approve, apply suggested actions, undo or restore, and
asking for `review_required=false` or an audio-check override does not change
that. The host approves in Studio or with `podcast edit approve`.

At either setting an agent asks before anything Undo cannot bring back
(`models/irreversible.py`; a command names it in `CommandSpec.loses`). Held at both settings:
an export that would replace a file, `feed_write` (the first feed file too: it takes the
episode's permanent ID and number), `set_active_review_version_tool`,
`clear_review_approval_tool`, opening Studio on a network interface without an active scoped
host approval (below).

At `agent_review` `off`, the default, the gate reads the table's second column. Held and proposed commands that
Undo reverses, or that lose nothing, apply as the agent's own credited history step, apart from `EditSelectedRange`, which stays a proposal, the staged and proposed edit types skip review unless
the agent sends `review_required: true`, and an agent may approve, update, restore, undo or redo only its
own plain pending item or head step, and rename or delete only its own snapshots. Refused commands still refuse. An item queued at `required` stays pending, an
`override_audio_checks` flag from an agent is refused, and the setting is judged under the project
lock so a write by another process is never judged under a stale value. The command journal keeps the
submitted payload as an audit record and never reads `by` or `author` from it as credit.

A `podcast` command run from a coding agent's terminal is the same assistant
([setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal)).
Its document commands meet the same gate. While
`agent_review` is `required`, the CLI twins of
`set_transcript_vocabulary_tool`, `add_glossary_entry_tool`, `remove_glossary_entry_tool` and
`speaker_set_count_tool` submit the command their tool submits, and so do the twins of `align_done_tool`, `align_waive_tool`,
`transcript_refine_done_tool`, `transcript_refine_waive_tool`, `speaker_attribute_tool`,
`speaker_gate_track_tool`, `speaker_split_tool`, `speaker_move_lane_span_tool`, `speaker_merge_lane_tool`,
`debleed_tracks_tool` and `set_track_debleed_tool`. `transcript context set` waits only for terms
and guest names, and one that would also change another setting is refused whole. A command that
writes without the gate and loses something (the `Effect` of its `WAITS` row) is refused at either
setting (`actor_not_permitted`): `feed write`, `feed set` and `unset` on `channel.*`, deciding
grounded copy, a review version change that links would play, `review approval clear`, discarding a
take, refusing a removed guest's audio, showing guests the comments, the storage commands that
change originals, `kit remove`, `segment remove`, `storage byo add` and `remove`,
`relay bucket-setup`, `fixture seed-transcript` and
`episode mark-streams-current`. The other commands that write without the gate are refused only
while review is `required`. Replacing a named file, or an export file, is refused at either setting,
and so are creating a show and replacing an ingest manifest.

A review gate stamp is one History step, so an agent's waits only while `agent_review` is
`required`, and Undo takes it back; the transcript vocabulary, the glossary and the speaker count
are History steps too. Cleared approvals
and the active review version take no History step, so an agent's waits for the host at either
setting. When the host approves one, the agent's credit is the hold row and the approval record in
the edit log, and the command's journal row records the approving host. A review gate also records
`source: agent` for an assistant. A recording track choice stored before the takes are staged is a
sidecar write too, while moving staged takes is one History step; either can be set again. A gate
goes stale only when what it reviewed changes (the transcript text for refine,
the clips or the alignment plan for align; an agent's before-the-run align check below does not
compare the clips). Undo and Go back also close a gate, when the step they restore holds no
sign-off for it and no older build's status file records one.

Some MCP tools write without a document command. `resolve_triage_item_tool`,
`track_add`, `track_set_media_tool`, `decide_grounded_copy_tool`, `kit_apply_tool`,
`join_label_tool`, `storage_set_mode_tool`, `storage_release_tool` and `storage_collect_tool` with `apply=true` (a dry run stays open) and the
`channel.*` keys of `feed_set` and `feed_unset` are the host's to run, so an agent call is
refused. Their CLI twins are described in the coding agent paragraph above. Some tools write only derived or ephemeral output that is not part of the saved
episode, so they stay open to an agent: `pipeline_analyze_tool` with `apply=true` changes only
the in-memory working set; `play_audio_tool`, `play_transcript_query_tool`,
`play_compose_tool`, `play_ab_tool`, `play_pending_preview_tool`, `play_compare_tool` and
`hear_session_suggestion_tool` (with `rerender=true`, or when no premix exists) write only the
premix, the play cache and the render metadata that goes with them, as `render_preview` does;
`play_compare_tool` and `render_preview` also refresh the derived per-word `audibility_status`
in the project;
`play_ab_wavs_tool` and `triage_review_queue_tool` with `include_audio=true` write only play-cache audio;
`audition_context_tool` writes diagnostic images, and play-cache WAVs with `fresh` or
`include_audio`; `ingest_suggest_alignment_tool` and `ingest_verify_alignment_tool` write diagnostic images (under
`artifacts/alignment`, or a new or empty `diag_dir`); reading tools may fill the peak and waveform caches.
The session tools `set_session_mode_tool`, `set_session_playing_tool`,
`set_session_region_tool`, `set_session_selection_tool`, `seek_session_tool` and
`stop_session_tool` change only live session state. Delegated sharing operations (review/editor/listen share creation, pause,
revoke and restore, recording room creation, invite replacement and revocation, and explicit
host-authorized non-loopback Studio launch) share one service-layer authorization decision
(`services/collaboration/delegated_sharing.py`, #7096) across GUI, CLI and MCP. Loopback
`open_gui_tool` / `podcast gui` launches run immediately for host and assistant. A non-loopback
bind from a host assistant (`open_gui_tool(host=...)`, `podcast gui --project ... --host ...`,
`POST /api/shares/network-viewer`, or `OpenNetworkViewer`) runs immediately when an active,
non-expired, non-revoked scoped host approval matches; without one, at either `agent_review`
setting (a launch writes no History step, so Undo does not close it), all three surfaces hold the same
`OpenNetworkViewer` item (`pending_host_approval`, `Held for host review:`) in Studio's Review
Queue. Approving that item in Studio launches the viewer immediately without rerunning commands,
records a revocable expiring scoped approval in `artifacts/session/sync.db`, takes no History step,
and preserves the actual assistant actor (`agent:<slug>`) in the command journal and Activity
(never logging tokens or invite URLs). Guests are always refused, and unrelated review gates and
host-only controls (`SetAgentReview`, `update_listen_link_tool`,
`record_discard_take_tool`, etc.) stay intact.

Links and live recording are the assistant's to run (owner, 2026-12-24, asked whether to stop it
making share links and starting recordings: "Leave it as today"). At either setting it may call
`create_review_share_tool` (the Listen link included), `deliver_review_share_tool` (verified
role-scoped HTTPS link + QR code + truthful relay-capacity check; explicit `--lan-host` / `lan_host`
HTTPS LAN launch still obeys the `OpenNetworkViewer` approval rule), `deliver_record_invite_tool`
(verified HTTPS keyed `#e2ee=...` recording-room guest invite + QR code obtained ephemerally from
the active hosting browser while reusing an existing active room, on a link of the assistant's
own; delegated assistants are refused
`role="producer"` with `producer_invite_host_only`, and when no hosting browser is open delivery
returns `host_browser_keys_unavailable` with no QR; its `lan_host` obeys the same
rule), `create_record_room_tool`,
`revoke_record_room_tool`, `set_review_share_paused_tool` (pause and resume), `record_start_tool`,
`record_resume_tool`, `record_room_tone_tool`, `record_pause_tool`, `record_stop_tool`,
`record_marker_tool` and `record_pre_roll_tool`. A link reaches people outside the project, and
`create_review_share_tool` or `deliver_review_share_tool` without a `version_id` also changes review versions when it must: with no published mix on disk
it publishes one (an episode's first version included), and when links that follow the latest
version would not play the version it starts on, it makes that version active. Neither waits for the
host, although `publish_review_version_tool` and `set_active_review_version_tool` called directly
are limited. A Listen link publishes its own version from the current export without making it
active, so while no version is active, links that follow the latest version play that one. A link it
makes may be an Editor link, and `with_mcp=true` also returns an MCP URL for it. Such a link
carries the assistant's limits, whoever holds it
([below](#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)).

Some limits remain, and are a default the owner can still change. At either setting an agent is
refused (`actor_not_permitted`) `cancel_export_tool`, `record_discard_take_tool`, `record_refuse_removed_audio_tool`,
`record_video_delete_tool`,
`update_listen_link_tool`, `pipeline_set_config_tool` with `reset=true`, export formats that carry
`extra_args`, and `publish_review_version_tool` unless `set_active=false` and existing links that
follow the latest version would not play the new one, which takes an active version, or an episode
with no versions yet. A marker's `body` is free text, and guests see
an agent's own wording. An episode's first version may be
published with `set_active=false`; a link made later starts on it. The publish check runs before
the mix is encoded, so if the host clears the active version during the encode, those links play
the new version. These limits cover host MCP tools and, from a coding agent's terminal, the CLI
twins of these tools. Studio's HTTP share and record routes are not limited.

`pipeline_run` submits `RunPipeline`, held for an agent at agent review `required`. The held call runs nothing,
downloads no freed original and leaves the working set as it was; the reply is
`pending_host_approval`. The item carries the run it asks for: the selection, the resolved step
list and every setting that differs from the defaults, whoever staged it. The defaults are the
shipped ones with the host's Whisper model pick applied, so a `transcribe.model` equal to that pick
is not listed, and the run uses the pick in force when it starts. The card names
the first and last step and, when they are switched on, the run's effects (removes bleed, applies
sound cuts, exports files and the feed), then lists the steps it leaves out and every changed
setting. A guest sees neither the card nor the
settings. Approval starts an ordinary Studio `pipeline` job and returns at once. The job first
restores freed originals, so the hand-edited transcript check reads the real audio, then
checks the run against the project as it is then: the arguments still resolve to the listed
steps (`pipeline_run_changed`), a gate the run goes past without its step is clear
(`align_accept_required`, `transcript_refine_required`) and no hand-edited transcript would be
replaced (`actor_not_permitted`). A failed check, Stop or Reject before the run starts leaves the
project as it was, and after a failed check the item stays with the reason. Then the item is
settled and exactly the listed steps run, credited to the agent in History; the journal shows the
host approved. Host edits made while it runs are kept. After that there is nothing to reject:
Stop works as for any run, and finished steps stay and can be undone. The agent reads how it
went from `pipeline_get_config_tool`'s `run`, the project's newest pipeline job. It is the agent's
own only if `run.item_id` is its proposal id; any other value, or null, means its run has not
started or the record is gone (a Studio restart, a later run). After a failed or stopped run with
no `steps` the agent reads `list_edit_decisions_tool`: while its proposal id is listed the request
is still waiting in Review, so it does not ask again; once it is gone (a run that fails after it was
approved and before its first step leaves no item) the request is closed, and it asks again only if
the host wants it. Once steps ran, it must ask again. A run that stopped for a missing model
(`model_needed`) is the exception: Studio runs it again after the download, under the same
`item_id`, if the host downloads it with the project open, so the agent does not ask again. If
`run` still says `model_needed`, it asks the host before asking again. Without
Studio, `podcast edit approve` keeps the item (`approval_needs_studio`): approve it in Studio, or
reject it and run `podcast pipeline run` (or `podcast transcribe`)
yourself. Approving a run that includes `debleed_tracks`
is the host's approval of that de-bleed, so it is not held a second time.
With Studio open, `podcast edit approve` says the run started and exits 0. A job an assistant
asked for carries `agent_run`: once any step of it has run, Prepare reports a failure or stop
(never all done), and offers no retry for it, because Prepare's own run is every
step, unattended. When such a run fails or is stopped, Studio replaces its running toast with a
plain line in the host's words: what failed and what the host can do, or that it stopped. It never
repeats the server's advice to whoever ran the pipeline.

`transcribe_track` submits the same `RunPipeline`, held for an agent at agent review `required`: the transcribe
step alone, with `transcribe.overwrite`, `transcribe.reuse_asr_cache` (unchanged audio and
transcription settings run no Whisper) and, for a named track of any role, `transcribe.track_ids`. The card says
which track, or all dialogue tracks, is transcribed, states that it replaces the transcript, and
lists any other changed setting. It follows the
rules above: a track gone by the time the job starts keeps the item (`track_not_found`), and so does
a transcript hand-edited by then (`actor_not_permitted`). The host's edits made while it runs are
kept, and the new transcripts are one Undo step. Unlike the direct call, the run also writes
`transcript_timing.json`.

`pipeline_set_config_tool` is still not held, but at `required` an agent cannot use it or
`pipeline_run` to get past a review. The run treats both gates (`analysis.transcript_refine.mode`,
`align.accept.mode`) as `require`, whatever the working set, `PODCAST_BATCH` or the default Batch
mode say. A gate step the run reaches stops it while the gate is not clear, including a step the
host unticked. A run with a step after a gate in pipeline order but without that gate step
(`from_step`, `only_step`, unticked) checks the gate before anything is held and again when the
job starts. `only_step` with `reconcile_transcript` counts at its first place, before the refine
gate. Steps before a gate may be asked for before it is clear. For the align gate, this check
accepts a `done` or `waived` record that `align_tracks` has not reset to pending and that still
covers the align plans. It does not compare the clips, so host-approved cuts, clip moves and added
media do not re-arm it (a host Undo or Go back restores the sign-off of that step; a step that
holds none reads an older build's status file, if the episode has one). The gate step itself stays
strict: a run
that reaches it judges the current clips, including when the run puts an unticked gate step back.
Refused (`actor_not_permitted`): `unattended=true`, `reset=true`, skipping or turning off a gate
step, and a `config` that changes a gate mode or `analysis.speaker_id`'s speaker count or its
source. The staged settings have no History, so at either setting a `config` an agent stages
changes only the values it names, and no agent write of them (either pipeline tool, Analyze)
may let the host's next run skip or waive a review (`services/pipeline/staged_limits.py`).
Refused: a gate mode moved from `require` toward `waive_unattended` or `off`, a gate step turned
off, `unattended=true` over a gate that would then waive itself, a higher `align.large_move_sec`,
`transcribe.overwrite_edited` turned on, and `extra_args` added, changed or dropped. At `off` a
run's `unattended` and `overwrite_edited` are for that run and are not saved. An agent's run at
`off` applies its steps at once, credited to the agent, but signs no review: a gate mode or
`align.large_move_sec` its config would weaken keeps the current value (with
`use_working_set=true` such a config is refused instead), and a gate that would waive itself
(`unattended`, Batch mode, `PODCAST_BATCH`) is required instead. Its export
step runs after the other steps, in the caller, and replaces nothing: a taken file name queues the
export for the host, and the reply names what it would replace. A Studio job never exports for an
agent. From the terminal the steps apply and a taken name is refused.

At `required` an agent also cannot replace a hand-edited transcript. Refused
(`actor_not_permitted`): setting `transcribe.overwrite_edited` through either pipeline tool, a
`pipeline_run` whose transcribe step would replace an edited transcript (`force_transcribe`,
`transcribe.overwrite` or changed audio), and a `transcribe_track` that names or includes one.
An agent's run never carries an `overwrite_edited` already staged in the working set, and its
transcribe step refuses to replace a transcript the host edits after approving
(`transcript_overwrite_refused`). The host replaces them in Studio (Prepare, Advanced, **More** on
**Transcribe each track**, **Run again from here**). Transcripts nobody edited
are transcribed once the host approves. At `off` a `pipeline_run` or `transcribe_track` replaces
transcripts as the host's does, but `pipeline_set_config_tool` still cannot turn on
`transcribe.overwrite_edited`.

`precorrect_transcript_tool` is held for an agent at agent review `required` (not at `agent_review: off`) and only with `dry_run=false`: it submits the
`PrecorrectTranscript` command. The default dry run writes
`artifacts/transcript_precorrect_report.json` at once (derived). `transcript_refine_done_tool`,
`transcript_refine_waive_tool`, `align_done_tool` and `align_waive_tool` submit
`StampReviewGate`, held for an agent while review is `required`, with the reviewed fingerprint (and for align the
accepted plan digest) pinned in the payload. `set_transcript_vocabulary_tool`,
`add_glossary_entry_tool`, `remove_glossary_entry_tool` and `speaker_set_count_tool` submit
`SetTranscriptVocabulary`, `AddGlossaryEntry`, `RemoveGlossaryEntry` and
`SetExpectedSpeakerCount`, held for an agent while review is `required`; each is one History
step. The vocabulary command pins the
`base_revision` the agent read and the lists saved when it was held, a held glossary add has no `entry.id` until the host approves
(list the entries afterwards), and an agent's speaker count is recorded with the source
`agent`, so `speaker_split_tool` does not trust it and the split must pass `speaker_count`.
`debleed_tracks_tool` and `set_track_debleed_tool` submit `DebleedTracks` and `SetTrackDebleed`, held for an agent at agent review `required` (the host's approval in Studio starts a de-bleed job and the item stays until it lands as one History step, and `set_track_debleed_tool` pins the track id the agent named). `speaker_gate_track_tool` and `speaker_attribute_tool` submit `ApplySpeakerPlan` and `speaker_move_lane_span_tool` submits `MoveLaneSpan`, held for an agent at agent review `required`. The two plan tools compute the words they would change outside every lock, on a copy of the project, and store that plan under `artifacts/held_plans/` named by its sha256 (an artifact, not part of the project file). The held item carries only the plan's digest and its counts by track name, so the host approves the words the agent saw; the approval checks the digest (`speaker_plan_mismatch`), that the transcripts, recordings and voiceprints are the ones the plan was computed from (`speaker_plan_stale`; the inputs are read before the plan is computed, a plan whose recordings or voiceprints changed during the run is computed once more, and a tool refuses a stale plan before holding it) and applies the words in one credited History step; the plan stays for a day after that, so an undone approval can be approved again. A dry run that would change a word returns `plan_token`, the same digest (null when the project folder cannot be written): pass it back with `dry_run=false` to apply exactly that plan. A plan that changes no word is answered without holding. A re-enrolled voiceprint with the same embeddings does not make a plan stale; a different one does. A plan no pending item names is dropped by the first plan tool call a day or more after it was written or last applied. `speaker_move_lane_span_tool` is cheap, so the move is worked out again when the host approves; the tool refuses a move that cannot run (same lane, lanes of different splits, an empty span) before holding. `speaker_split_tool` submits `SplitSpeakers`, held for an agent at agent review `required`. It runs the split's checks and hears the speakers before holding, outside every lock, and stores the turns under `artifacts/held_plans/` like the plan tools; the item carries the plan's digest, the lane names, the speaker and turn counts and the crosstalk settings, so the host approves the voices the agent heard. The approval checks the digest and the names (`speaker_plan_mismatch`) and that the recording file is the one that was heard (`speaker_plan_stale`, also the answer, before holding, for a recording that is not a file inside the project folder), splits in one credited History step; the plan stays for a day after that, so an undone approval can be approved again. A dry run returns `plan_token` (null when the project folder cannot be written). `speaker_enroll_tool` writes only a voiceprint cache (derived), so it stays open to an
agent except where it would replace a voiceprint made from a chosen range, and `propose_grounded_copy_tool` already writes only pending proposals the host decides,
so it is not held a second time; its `replace_pending` drops only agent-authored pending rows (all assistants share that author) and never a row the host wrote; an identical agent proposal leaves the host's row as it is. `set_active_review_version_tool` and `clear_review_approval_tool` submit `SetActiveReviewVersion` and `ClearReviewApproval`, held for an agent at either setting. The version item pins the active choice and what links that follow the latest version play before and after; if one of those differs at approval, the item stays pending (`review_version_changed`). The approval item names each reviewer and pins when each approved: if one was cleared or approved again, none is cleared (`review_approval_changed`), and an approval given after the hold stays. `record_assign_track_tool` submits `AssignRecordTrack`, held for an agent at agent review `required`. The item pins the open room, the person, both tracks, whether takes are staged and whether a replace follows: another open room keeps the item pending (`record_room_changed`), and so does a plan that differs otherwise (`track_assignment_changed`, or the move's own refusal). A call to these three tools that would change nothing is answered at once. A guest reads the applied-edit record of an approved one as "Edited by host".

`feed_write` submits `WriteFeed`, held for an agent at either setting, also for a feed file that does not exist yet. A call that would change nothing is answered at once, and a blocker refuses (`feed_blocked`) before anything waits. The item pins the show: approval writes the episode as it is then, and stays pending if the episode now belongs to another show (`feed_show_changed`), a blocker appeared or the file could not be written. It runs in the approval itself, needs no Studio job and takes no History step. An audio export an agent runs at once (`export_audio_tool` for the episode, or `render_final`) writes no feed file, gives the episode no ID and takes no episode number; the reply says to call `feed_write`. One the host approves writes the feed as the host's export does.

`storage_sync_tool` and `storage_restore_tool` submit `TransferOriginals`, held for an assistant at `agent_review` `required`: this call uploads nothing until the host approves, and Studio's own automatic copy is separate. A `verify_only` call is answered at once. A sync without `verify_only` also waits when every original is already copied. A restore waits only when an original is in the bucket and not here (what Get originals back fetches); otherwise the tool answers with the `verify_only` result, which writes nothing. A project with no usable bucket is refused before anything waits. The item pins the direction, the profile and the bucket's digest; the file and byte counts on its card are from when it was asked, and asking again after they move is the same item. Approving in Studio starts the copy or fetch job, which settles the item when it starts and then works on the originals as they are then. The item stays if the profile or bucket differs (`storage_target_changed`), if the recording room is in use when a copy starts (`storage_recording_open`), or while another job is in the way (`job_slot_busy`, `source_restoring`, `storage_sync_running`). After the item settles, the job is the record: a failed copy or fetch, or a copy that a recording stopped, needs a new request. Without a Studio job manager the item stays with `approval_needs_studio`. It takes no History step. The downloads that play, bounce and export make on their own for freed originals stay direct.

At either `agent_review` setting, an assistant's `export_transcript` and `export_social_clips_tool`
write new files at once. If any file the call would write is already in the export folder, even with identical content, the whole call waits and writes nothing, and the tool submits `ExportTranscript` or `ExportSocialClips`. Other formats, clips not selected and files left under an earlier title do not count, and a transcript `dry_run` never waits. The item pins the formats or the clip ids, and the file names. Approval replaces only files with those names, and still writes a name that is free. If another file is now in the way, for example after a rename or a retitle, nothing is written and the item stays (`export_names_changed`). The transcript is exported from the episode as it is at approval, which runs synchronously and needs no Studio job. Clips use the clip times and titles as they are then, and are cut from the mix of the episode at approval, made again first when it changed. In Studio, approving `ExportSocialClips` starts an `export` job (`"Export clips"`): the job first fetches freed originals and waits for reconcile, admits and settles the item (`export_names_changed` or `social_clip_not_found` keeps it pending), then mixes and extracts the clips off the project lock so other saves keep running (after the item settles, the job is the record: a failed or cancelled export needs a new request). From the CLI (with no Studio job manager), that mix is made before the approval takes the project lock, so other saves go through while it runs; if the project changes meanwhile (`pending_edit_changed`) or a write fails, the item stays so it can be approved again. Approval takes no History step. The card lists which of those files are on disk and which are new, read when Studio loads the queue. It shows at most 8 names per line, then "and N more". If a name the request did not include is now taken, the card says only that the request would replace a file it was not asked for. A file changed after the host read the card is replaced too, and Undo does not bring it back.

Audio and video exports follow the same rule for an assistant: new files are written at once, and a call that would replace one waits whole. `export_audio_tool` and `render_final` submit `ExportAudio` when any file of the episode export is there (audio, transcripts, or a chapters file it would rewrite or remove). `export_audio_tool` with a range submits `ExportPart` only when it asked to `overwrite` a name that is taken; without `overwrite` the call is refused (`export_part_name_exists`) as before. `export_video_tool` submits `ExportVideo` when the MP4 is there, or with `all_clips` any of them, and a video render whose name is taken while it runs does not replace that file. An episode audio export does replace a file another program writes under one of its names while it encodes. A `target` loudness copy never replaces a file, so it never waits, and `bounce_audio_tool` names its files by the time to the second, so it does not wait either. The item pins the request, the file names and, for audio, the settings that differ from the shipped ones, so the export runs with them even if the assistant's process staged them. A video renders with Studio's own settings. A clip video also pins what played in its range when it was asked for: a saved clip is rendered where it is by the time of approval, and a typed range where other sound plays by then is refused (`project_changed`) and the item stays. A format's `extra_args` can make FFmpeg write any file, so they are the host's: at either setting an assistant is refused (`actor_not_permitted`) when a `pipeline_set_config_tool` or `pipeline_run(config=...)` override carries `extra_args` that differ from the staged ones (leaving them all out is allowed), and when `export_audio_tool` or `render_final` would encode with them, from `formats` or from the staged config. If the host staged them, `export_audio_tool` needs its own `formats` without them, and `render_final` is refused. An audio or video card lists the files under **Replaces**, **Removes** and **New:**, worked out from the episode and the folder when Studio loads the queue. A Part overwrite removes every earlier file of its name that it does not write again, such as a FLAC when the new formats are WAV and MP3. An audio or Part card also prints every pinned setting, so requested formats show unless they are the shipped ones. A clip video card names the captions it was asked with. If it was asked with a start or end, the card names the range too, or, when those times are a saved clip's own, says that it follows that clip. A Part whose range no longer fits the episode stays pending (`export_range_invalid`), and a Part that names no file it could replace is refused at once. Approval needs a Studio job manager (`approval_needs_studio` without one). It starts an export job, which first fetches freed originals and waits for a transcript reconcile, then removes the item and renders without the project lock. Studio shows the job under the header with its progress and Cancel, and a failure stays there with its reason until it is dismissed or a later job takes its place. A job that fails before it removes the item also leaves the reason on the card. It uses the episode as it is then. It replaces only files with the named names, except that an episode export also refreshes the feed file and the show's artwork copy if the listing is ready. If another file is in the way when the job is about to remove the item, the item stays (`export_names_changed`). After the item settles, the job is the record: a failed or cancelled export needs a new request. These take no History step. The card limit above applies here too: a file changed after the host read the card is replaced.

The tools below are not
yet held and stay open to an agent, apart from the `pipeline_set_config_tool` refusals above.
PR 9 still decides jobs, publication
and landing:
`render_preview`, `bounce_audio_tool`, `audio_diagnostics_tool`,
`ingest_verify_alignment_tool`, `ingest_import_folder_tool`,
`episode_create`, `model_download`, `pipeline_set_config_tool`,
`kit_save_tool`, `segment_save_tool`,
`record_target_tool` and `record_land_tool`. `record_video_add_tool`, which lands held camera
video, is refused at `required`. `record_target_tool` with `target="start"` makes
the room's session, when it lands, move everything already in the episode later.
A writer that picks its own file name rebuilds what the project already says, takes a free name
(bounces, `ingest consolidate`) or refuses an agent a taken one (`edit join-train`,
and `speaker_enroll_tool` where the voiceprint was made from a chosen segment).
Three more refuse an agent a call that would replace a file, at either setting
(`actor_not_permitted`): `ingest_verify_alignment_tool` and `ingest_suggest_alignment_tool` with a
`diag_dir` that is not new or empty (their file names are fixed; without `diag_dir` they redraw
`artifacts/alignment`), `ingest_import_folder_tool` onto a manifest that is there, and
`episode_create` in a folder that holds another episode's `history/` or `artifacts/session/`.
A CLI command runs as the host person unless `PODCAST_ACTOR` or a coding agent's terminal marker
names an agent. A named
agent slug is asserted by the client, so one agent can withdraw another
agent's pending items and never a host's or a guest's; this is accepted.

### Proposed decision: A link an assistant made carries the assistant's limits

<!-- decision
id: D-assistant-link-limits
status: proposed
date: 2026-12-28
decided-by: pending #3125
evidence:
- #3125: what an assistant may not do unasked, it could do through a share link it made itself
enforced-by:
- tests/test_assistant_link.py::test_every_guest_mutation_and_tool_has_one_rule
- tests/test_assistant_link.py::test_the_link_changes_no_clip_the_assistant_could_not
- tests/test_assistant_link.py::test_a_limited_action_is_refused_over_http_and_mcp
- tests/test_assistant_link.py::test_a_marked_links_proposal_waits_at_review_off
- tests/test_guest_speaker_routes.py::test_review_turned_on_during_a_split_stops_only_an_assistants_link
- tests/test_assistant_link_mark.py::test_the_mark_survives_a_lost_sidecar_row_and_file
- tests/test_assistant_link_tokens.py::test_no_terminal_command_prints_a_persons_token
- tests/test_assistant_link_tokens.py::test_no_tool_returns_a_persons_token
- tests/test_assistant_link_delivery.py::test_an_assistants_record_invite_joins_the_persons_room_on_its_own_link
- tests/test_assistant_link_delivery.py::test_an_assistant_is_delivered_no_persons_review_link
- tests/test_assistant_link_delivery.py::test_an_assistant_reads_and_mints_no_persons_recovery_or_room_link
-->

A link minted by a host agent (MCP, or the CLI in a coding agent's terminal) carries
`minted_by` (`agent:<name>`), in the registry and in `shares.json`. A link a person made has
none and works as its role says. On a marked link, anyone who holds it also has the limits the
assistant has. Nothing lifts them from a link; for someone who must approve, export or edit
freely, the host makes the link in Studio.

Document commands and comments are judged by the gate as the assistant's own call would be,
after the link's role. What the assistant's call would hold or refuse is refused, what it would
only propose becomes a suggestion, and what it may do only to its own items is limited to the
link's own. The link never overrides the audio checks. The host's
[agent review setting](#decision-assistant-edits-apply-at-once-and-review-is-opt-in) applies.
A staged cut, edit plan, chapter, envelope or ducking sent through the link always waits as a
suggestion, also at `off`, where the assistant's own would apply.

Every other guest action that changes something has one row in
`services/collaboration/assistant_link.py`; a change with no row is refused:

| On a marked link | Actions (HTTP route and its guest MCP tool) |
|---|---|
| Judged by the gate | document command, comment, reply, action done |
| Runs | render preview, replacement preview, word timing context, boundary context, range audio, media upload, cancel a staged upload |
| Refused while agent review is `required` | speaker split, move a lane span |
| Refused at either setting | set or clear episode approval, pipeline run, export, transcript export, vocabulary save, refine done and waive, feed write and edit, cancel a pipeline, export or speaker job |

A speaker split checks the setting again before it lands.

Reading is unchanged. A refusal is HTTP 403 or a tool error with `assistant_link_limited`.
Recording room links are marked too. A seat records, sends its recording and comments as usual.

An assistant is also not handed a person's link: the share list (`podcast review list-shares`)
and `create_review_share_tool(listen=True)`, when the Listen link already exists, return the
row without `token`, `url` or `mcp_url`, with `link_hidden`. So it cannot pause, resume or
revoke a person's review link unless it is given the token (ending a recording room still
works), and `podcast review backup-registry`, which copies every token, is refused to it.

The same holds for the deliveries. A review delivery or QR code for a person's link
(`existing_token`, `GET /api/shares/{token}/qr`) is refused. A record invite delivery into a
room a person opened does not return the person's invite: it adds the assistant's own link to
that room. A participant's recovery link works the same way, and Studio's record session list
and room End and restore answers leave a person's tokens out for it.

Limits of this:

- A link an assistant made before this shipped has no mark and is not limited.
- A suggestion made through a marked link can be approved by anyone with an Editor link a person
  made, like any guest's suggestion. An assistant's own proposals are decided by the host only.
- A Studio running an older build, or gone back to one, serves marked links with no limits, and a
  link made through it (the stdio MCP server forwards every call to it) is unmarked. Restart
  Studio after updating.
- A comment through a marked link shows the name its writer typed.
- The guest page still shows Approve and Export on a marked link; using them answers with the
  refusal.
- This is not a security boundary against an assistant with a shell, which can read the
  registry file or call Studio's local HTTP API.

### Decision: Assistant edits apply at once and review is opt-in

<!-- decision
id: D-agent-edits-apply-at-once
status: accepted
date: 2026-12-28
decided-by: calebn
evidence:
- owner, 2026-12-28: "Edits apply at once, credited and undoable. It asks only before things Undo can't reverse, like replacing an export. Review becomes opt-in."
- #3125 design ruling 13 + #6321: at `required`, `ProposeTighten` (`propose_tighten_replaces` via `_keep_on_reproposal`) and `ProposeSocialClips` (`propose_social_clips_replaces` via `_keep_on_reproposal`) apply when a run replaces nothing and stay held otherwise (`HoldIf`); at `off` both apply unconditionally
supersedes: D-host-chooses-agent-review
enforced-by:
- tests/test_agent_never_set.py::test_a_never_set_episode_applies_an_assistants_cut_the_host_can_undo
- tests/test_project_format.py::test_agent_review_defaults_to_off_and_is_left_out_of_the_file
- tests/test_agent_review_choice.py::test_every_route_keeps_what_the_host_chose
- tests/test_agent_review_setting.py::test_the_host_person_sets_off_with_a_journal_row_and_no_history_step
- tests/test_agent_review_setting.py::test_an_agent_is_refused_at_both_settings_and_nothing_changes
- tests/test_agent_review_setting.py::test_a_guest_is_refused_whatever_the_role
- tests/test_agent_review_setting.py::test_history_moves_never_change_the_setting
- tests/test_agent_review_setting.py::test_guests_see_neither_the_value_nor_the_event_type
- tests/test_agent_review_setting.py::test_no_registered_mcp_tool_submits_the_setting_and_the_generic_tool_refuses_it
- tests/test_agent_review_setting.py::test_at_off_the_real_tools_apply_and_review_required_makes_them_wait
- tests/test_agent_review_setting.py::test_propose_tighten_applies_when_replacing_nothing_and_holds_otherwise
- tests/test_agent_review_setting.py::test_propose_social_clips_applies_when_replacing_nothing_and_holds_otherwise
- tests/test_agent_review_setting.py::test_conditional_propose_rechecks_under_the_project_lock
- tests/test_actor_policy_matrix.py::test_the_agent_column_drives_real_submits
-->


`ProjectMeta.agent_review` is `off` (the default, left out of the project file) or `required`. Only the host person
changes it, with the `SetAgentReview` command (the Settings sheet's AI assistants switch, or `podcast episode set-agent-review --mode
required|off`, which prints the previous and the new value). The Settings switch shows how many assistant edits wait and where the last change came from, and the Review Queue shows the line "Assistant edits wait for your review" while the value is `required`. The command takes no history step
(the typed journal row, with the actor kind `host_person`, is its record), so Undo, Redo and
`RestoreHistory` never move it, and setting the value it already has leaves the project file as it is (the call still adds a journal row, and the CLI prints `unchanged: true`). An agent
is refused `actor_not_permitted` at both settings, a guest is refused
`share_capability_required`, no MCP tool submits it and `submit_document_command_tool`
refuses it. A guest sees the event as `ExternalMutate`, and the value is never in a guest's
view of the project. `podcast info` and the MCP session state show the value to the host's
own callers.

At `off` an assistant's edit applies at once, credited to it, and the host can undo it. `off` frees what the second column of the policy table says (see
[Host agent edits wait for the host while review is on](#decision-host-agent-edits-wait-for-the-host-while-review-is-on)):
held and proposed commands that Undo reverses, or that lose nothing, apply as the agent's own credited history step, and an
agent may approve, update, undo or redo only its own plain pending item or head step. It does not
free `SetAgentReview`, an exact range (`EditSelectedRange` stays a proposal), anything a guest
or the host staged, or an `override_audio_checks` flag. Items already waiting when the host
turns review off stay pending until the host decides them. The gate judges an agent's command on the value it read, checks that value again under the
project lock, and reruns the command once if it changed (`agent_review_changed` if it changes again), so a change from another process is never judged under a stale read.

`ProposeTighten` and `ProposeSocialClips` carry a conditional `HoldIf` rule in the actor
policy: at `required`, an agent applies them directly when the run would replace nothing
(`propose_tighten_replaces` is false because every existing decision passes
`edits/tighten/propose.py::_keep_on_reproposal`—for example an empty decision list, manual
edits, or kept review-required applied cuts—and `propose_social_clips_replaces` is false
because every existing clip candidate is approved or manual), and the gate holds them for the
host otherwise (when any pending tighten hit, unreviewed applied filler/pause cut, or
unapproved auto-proposed social clip candidate would be dropped—including host-retimed hits and
host-retitled candidates). The gate checks the project condition again alongside `agent_review`
under the project lock so an item added concurrently never gets silently dropped. At `off`,
both apply unconditionally ([#6321](https://github.com/calebn/sharecut-studio/issues/6321)).

Turning review off also lets an assistant run the two actions an assistant-made link holds
back at `required`, speaker split and moving a lane span.

**Files from before 2.45.** Project format 2.45 changed the default. Builds from 2.24 left a
chosen `required` out of the file, so opening a 2.24 to 2.44 episode recovers it from the
command journal (`artifacts/session/document.db`, the sync state's last command, or a
damaged journal set aside beside it) and writes `required` into the file
(`models/agent_review_choice.py`). A journal that cannot be read counts as `required`,
and so does an `artifacts` link with no folder behind it, also after ShareCut has made that folder
(it marks it `.made-for-a-missing-link`).
Accepted limit: with no evidence the episode opens at `off`. That is an episode copied
without its `artifacts` folder, a project file copied back on its own, or a copy duplicated or
downloaded by a build from before 2.45. The host turns review on again there.

Known limits, accepted: no MCP tool changes the value, and the CLI refuses to change it from a coding agent's terminal, but detection is cooperative: an agent that removes the marker (`env -u`), sets `PODCAST_ACTOR=host`, or runs where no marker is set is the host person and can run `podcast episode set-agent-review`; the skills tell agents never to run it. The CLI's refusals read the setting before the command runs, so a switch to `required` in that moment does not stop that command. An HTTP client holding the owner credential is the host person unless it sends role `agent`, and the role defaults to `viewer`. Any process that can write the project file, an agent's shell or a script included, can change `meta.agent_review` directly; that change writes no journal row and no audit, and the gate adopts it. Studio's notice reads the host view's `agent_review_changed` (`{at, actor_kind, surface}`, host only). With no `SetAgentReview` row there is no notice, whatever the value, so a copy without a journal shows none. It reports the last such row while the current value is the value that row set, and `{at: null, actor_kind: unknown, surface: file}` for any other value (`surface: unknown` when the journal cannot be read, except at the default), so the Settings line says "Last changed outside ShareCut" and an open Studio shows a toast. The surface is the role the client sent: on a trusted loopback any local process can send `viewer` and read as Studio, or `cli` and read as the command line, so the line says where a change came from as the client reported it, not who made it. The notice compares only the current value with that row, so a file write that is reverted before the host looks (review turned off in the file, agent edits applied directly, then `required` again) leaves no notice, though the agent's edits stay in History under its credit; a file write that restores the row's value reads as that row. The journal in `document.db` is as writable as the project file. Recording the value each agent command was judged under is a #3125 follow-up.

### Superseded decision: The host chooses whether assistants wait for review

<!-- decision
id: D-host-chooses-agent-review
status: superseded
date: 2026-12-20
decided-by: calebn
evidence:
- owner, #3125 item 4: the host can do everything; one host switch lets the host's own agents apply edits without waiting, and the default stays waiting
- #3125 design ruling 13 + #6321: at `required`, `ProposeTighten` (`propose_tighten_replaces` via `_keep_on_reproposal`) and `ProposeSocialClips` (`propose_social_clips_replaces` via `_keep_on_reproposal`) apply when a run replaces nothing and stay held otherwise (`HoldIf`); at `off` both apply unconditionally
superseded-by: D-agent-edits-apply-at-once
-->

Review was on for every episode and one host switch turned it off. The decision above
replaced that default on 2026-12-28; the switch stays, and now turns review on.

### Login policy

Production public shares are **link only**. Restricted /
`require_sign_in` minting is refused unless `PODCAST_SHARE_ACCOUNTS=1` (stub
testing). Optional provider account UI is installed and documented separately.
MCP SDK OAuth is **not** the document ACL.

## Identity (Restricted shares) — not production

Backend stubs exist under `share_auth/` and `/auth/*`, but by default `/auth` is
**not mounted** and Restricted shares cannot be minted. Leftover Restricted
tokens still 401 via `ShareIdentityMiddleware`. Escape hatch:
`PODCAST_SHARE_ACCOUNTS=1` remounts `/auth` and allows minting for tests.

Every `/auth` handler that reads, stores, embeds or redirects to a `next` target passes it through `safe_next_path` (`util/safe_redirect.py`), which keeps only a same-origin absolute path (up to 2048 characters) and otherwise falls back to `/` without failing the sign-in.

Host sqlite `~/.podcast_mcp/share_identity.sqlite` (override
`PODCAST_SHARE_IDENTITY`) holds `users`, `share_acl`, sessions, magic-link tokens,
passkeys, and agent credentials when accounts are enabled. See
[persistence.md](persistence.md) and `deploy/relay/SECRETS.md`.

The magic sign-in link is printed and returned as `dev_link` only on a loopback,
non-relayed request with `PODCAST_MAGIC_LINK_PRINT=1`; otherwise it is neither
logged nor returned.

`POST /auth/password/register` never replaces an existing password: it returns
409 `account_exists` unless the password matches the stored one, and that
matching-password sign-in applies only to unverified password accounts. An
email-verified account always gets 409, whatever password is sent. Only an
account that is not email-verified, has no password and has no linked OIDC
identity (an invited one) can be claimed by registering its email. OIDC and
magic-link accounts cannot be claimed. Registration does not verify the email,
so anyone can register an email first, and an invite sent to it later reaches
that registrant until the real owner verifies. Accounts mode
(`PODCAST_SHARE_ACCOUNTS`) stays off until email verification exists at
registration. Verifying an email (magic link or OIDC) drops any password,
sessions, passkeys and agent credentials set before verification; share invites
stay.

## Security notes

- On **link** shares the token **is** the capability set (`play` / `view` /
  `comment` / `reply` / `action` / `suggest` / `edit` / `mcp`). Treat URLs as
  secrets (forwardable, same threat model as Docs link sharing).
  `view` includes the live presence roster and canvas ghosts (cursor, selection,
  playhead, viewport). `play` is required to follow-with-audio. Anyone with
  `view` can see the host's cursor and viewport — the Invite sheet states this.
- On **restricted** leftovers the coolname alone does not grant powers; identity
  middleware keeps them 401 until accounts ship.
- Links do not expire unless the host chose a date
  ([decision](#decision-share-links-never-expire-unless-the-host-chooses-an-expiry));
  end one with `podcast review revoke-share --token …`.
- Guest failure messages use explicit coded refusals. A refusal that names a host path gives
  a guest a fixed, path-free message (`CodedError.guest_message()`), never a partly redacted one.
  Unmarked service exceptions return fixed `internal error` while host logs keep
  the traceback. See [host-online-relay.md](host-online-relay.md#security-notes).
- Guest JSON never includes host absolute paths; episode JSON stores
  workspace-relative paths only (`workspace_dir: "."` on disk). Rate limits:
  [host-online-relay.md](host-online-relay.md) § Rate limiting.
- The share-session cookie (`SESSION_COOKIE`, `SameSite=Lax`, 14 days, Restricted accounts) and the owner session cookie (`sharecut_host_session`, `SameSite=Strict`, session lifetime, a host whose loopback is not trusted) are different cookies with different names, stores and powers. A share token never admits an owner route, and the owner cookie never admits a share route ([host-online-relay.md](host-online-relay.md#security-notes)).
- Coolname slugs are guessable in theory; the large namespace plus cooldown and
  rate limits are the practical controls. Do not publish token lists.
- **Tunnel binding (not the mint registry):** when a host advertises a share to the
  relay it signs an HMAC claim with its tunnel secret. The relay keeps
  `token → host_id` across disconnect so another host cannot steal an offline
  coolname. This is separate from the future relay-owned mint/claim API above.

## Operator quick path

**ShareCut Studio (host):** the header **Invite** or Menu → **Share…** (`share.manage`) opens the Invite sheet, which lists live links, mints a coolname URL on the first **Copy** of a ready row (role Viewer / Commenter / Editor, optional **Allow AI assistants** from More, optional **Pin to this version**), and stops sharing after an in-place confirmation that names the link and the consequence. A new link starts on the active review version, else the newest one, counting only versions whose mix is on disk (a duplicated or downloaded project lists versions without their audio); the one chosen becomes active when a link that follows the latest version would otherwise play another. If none is on disk, the first **Copy** publishes **Share mix** first. When the project has no rendered mix to publish, the server answers `409` with `X-Sharecut-Error-Code: no_mix`, and the row reads "Make a mix to share" with "This project has no mix yet. Refresh the mix to create the link." and **Refresh mix**. If the premix is behind the project (edits, volume or mute since the last Refresh), the typed conflict offers **Refresh mix**; the sheet waits for the existing render job to finish successfully, then retries the captured Copy request once. A failed or cancelled refresh leaves the recovery action available, and a second stale response requires another explicit refresh. A stale master instead explains that it must be re-mastered; preview refresh does not claim to fix it. Same `ShareService` as CLI.

CLI:

1. `export PODCAST_SHARE_REGISTRY="$HOME/.podcast_mcp/share_registry.sqlite"` (optional pin)
2. `podcast review publish-version --label "Guest pass"`
3. `podcast review share --role commenter --base-url https://share.example.com`
4. Guest opens `https://share.example.com/r/fantastic-acoustic-whale`
5. Prefer relay + the tunnel Studio brings up itself, or `podcast tunnel` without Studio ([host-online-relay.md](host-online-relay.md))
6. Periodic: `podcast review backup-registry`
