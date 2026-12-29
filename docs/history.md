# Edit history and undo/redo

### Decision: History intents belong to a project opening

<!-- decision
id: D-studio-history-intent-lifetime
status: accepted
date: 2026-10-12
decided-by: issue #1263 implementation
evidence:
- Issue #1263 acceptance requires same-path reopen and project navigation to retire unsent history intents across durable replay.
- gui/web/src/services/commandQueue.historyLifetime.integration.test.ts covers scope retirement, offline refusal, older queued edits, and failed history-row cleanup.
- gui/web/src/services/offlineQueue/drainOfflineQueue.test.ts and gui/web/src/services/commandQueue.integration.test.ts cover replay policy and ordinary command ordering.
manual-review: verify production IndexedDB history never replays after cleanup failure and ordinary edits retain FIFO.
-->

An Undo or Redo belongs to the project opening where it was pressed. Studio
sends it only while that opening is still current. Closing and reopening the
same project or switching projects retires an unsent move before it can reach
the server. A history command waiting behind older queued edits is refused
until those edits are sent. Undo and Redo are unavailable offline. On a share
link only the host and an Editor can Undo or Redo: a Viewer or Commenter gets a
disabled command ("Undo needs Editor access") and nothing is sent to the server.
An Editor's Undo and Redo move only their own step ([Whose step a guest can move](#whose-step-a-guest-can-move)).

A successful Undo or Go back in Studio also clears the Script's strike on words a Cut removed while the new transcript is still loading ([daw-editing.md](daw-editing.md)).

A successful host Undo tells the toast layer which step it took back (`commands/historyUndoneHost.ts`). Studio uses it for one next step: undoing a fix whose word was added to the episode's word list offers **Remove from word list**, and never removes the word by itself, because the word list is not History state. The offer follows the trap, not the link: every Undo of such a fix while the word stays listed offers Remove again, and a Redo retires the stale offer.

The browser may retain a history command briefly in its IndexedDB queue to
reserve its place relative to other edits. History commands are never replayed.
Browser ownership keeps later live sends and replay behind an active history
move until its response and cleanup settle, including sends from another tab.
If the originating tab closes, the browser releases that ownership. The
abandoned row remains ineligible for replay. If removing an inactive row fails,
later drains still skip it and continue with ordinary edits. Browsers without
this ownership support refuse Undo and Redo while ordinary edit recovery stays
available. If the server may have received a move but its response
does not arrive, Studio reports that the outcome may be unknown. Check History
before trying again.
Podcast MCP uses **non-destructive editing** at two levels:

1. **Source media** — Files in `raw/` are never overwritten. Approved cuts change clip placement or mute envelopes; FFmpeg renders that saved structure. Pending decision labels never remove audio.
2. **Editable state history** — Tracks, transcripts, edit decisions, envelopes, and processing chains are snapshotted so you can move backward and forward through changes.

Cut application completes and assesses an unpublished project copy before adopting it
once inside the existing workspace mutation. A refusal publishes no provisional
archives, history snapshots, or render outputs. Stored proposal bounds are consumed
exactly, including unsnapped bounds; preparation owns optimization. See
[inaudible cuts](inaudible-cuts.md#behavior).

Editor panel height is a browser preference, not an episode mutation. A canceled
splitter preview restores its prior explicit value or absence; resize and reset
create no project History entry. Finite out-of-bounds saved heights are clamped
and normalized when the editor initializes.

CLI undo and redo use the shared command progress scope. Progress stays on stderr, and their results stay on stdout. With `rerender`, undo and redo first fetch back every original freed to the bucket ([storage tools](nl-editing.md)); if that fails, history does not move. Without `rerender` nothing is downloaded.

## Storage layout

Local retained-bleed alignment decisions are part of `editorial`, so undo/redo
restores phrase clip placement and `auto` / `manual` / `declined` choices together.
Preview is read-only. Saving a declined preview is an ordinary history mutation
without a clip move; resetting it to auto permits fresh evidence-based planning.
Domain application rejects a stale plan before making any edits.
Conflicting local correction footprints abstain before application. Manual
per-clip recorder choices are inherited by surviving same-source subclips in
`meta.ingest_alignment`; editable snapshots restore those locks with the geometry,
including after an explicit scoped override or ordinary split/punch.
Saved local choices use an opaque recording digest so pinning the same media
while moving a clip between lanes cannot release a manual/declined phrase hold.
Choices and their digest are restored together from editorial snapshots.

```
episode/
├── raw/                          # untouched recordings
├── episode.sharecut          # current state + history index
└── history/
    ├── index.json                # cursor + entry list
    └── snapshots/
        ├── abc123.json           # editable-state snapshot (compressed)
        └── def456.json
objects/                          # word and combined blobs the project and every snapshot name by sha256
```

A tail cut or rollback can leave a snapshot file no history entry names. The commit's hourly object sweep (see [persistence.md](persistence.md)) deletes those files first, then the blobs only they named. A preview, restore or go-back that finds a blob gone because of a sweep reads the snapshot once more before it refuses.

From format `2.31` a file under `history/snapshots/` or `history/saved/` is one zlib stream of that snapshot's compact JSON. The name keeps `.json`, so the index and every path are unchanged. A file written at 2.30 or earlier is the plain JSON, and both forms open in the same folder: opening never rewrites one. `podcast episode upgrade` compresses every snapshot it copies, but it runs only while the project is below `2.31`: after the first `2.31` save it refuses with `upgrade_not_needed`. From then on the old plain steps shrink only as they are pruned, and a plain saved snapshot stays plain until it is deleted and purged. `podcast episode cat --project PATH --snapshot ID` prints a history entry or saved snapshot (ids from `podcast history list`) without reading `objects/`.

Each snapshot stores the editable v2 sections as compact JSON, **by reference for the words**: `transcripts` holds `words_ref`, `archived` ranges and a combined ref, and the blobs live once in `objects/`. A comment, a cut or a timeline edit therefore adds kilobytes, and only a changed word adds a new blob. A history move restores its destination directly:

- `sources` (camera files keep their `video` and `storage`), `timeline` (tracks + clips, plus `cameras` and `program` once a project has video), `editorial`, `transcripts` (per_track + combined)
- `mix`, `social`, `feed` (podcast listing pins, guid and first export time; see [podcast-feed.md](podcast-feed.md)), `review` (timeline comments; the review versions travel in each snapshot but a history move does not restore them), `render_last_completed_step`

A snapshot's JSON starts with a `version` key (the project format that wrote it) and holds the same references as the project file. A file with no `version` was written at 2.29 or earlier. Reading it (`project.snapshot_objects.read_snapshot_file`, the one reader of history and named snapshots) runs `migrate_snapshot_dict` (`models/project_steps.py`: the legacy bleed strip, the `agent:suggest` reason rewrite and the word `text_source` step), then the format steps from 2.29 (`migrate_snapshot` in `models/project_format.py`), which pack its inline words into blobs held in memory. Reading never writes and never rewrites the file. The next time such a snapshot is saved as a named snapshot, its blobs are published first. `podcast episode upgrade` rewrites the copied `history/snapshots` and `history/saved` files the same way. Undo, Redo and go-to-step decode the words through the one hydrate function (`project.transcript_objects.hydrate_section`) and read the snapshot again once if a blob went missing in between; a blob that is still missing refuses the move with `history_step_missing`, like a missing snapshot file, and leaves the project as it was. A/B history play and revising a suggested batch check both the file and its blobs (`HistoryManager.require_step`) before the first jump.

Undo/redo restores the snapshot and **`ProjectStore.commit()`** writes `episode.sharecut`.

An edit and the director's re-cut of the window around it (VID-09, auto mode) are one step: `run_mutation` re-cuts after `mutate` returns and before `record(after)`. Undo and redo restore the snapshot and never run the director again. `PinShot` and `UnpinShots` re-cut their own window in the same single step. `AddOverlay` and `UpdateOverlay` register a new media source in the overlay's own step, so Undo takes the source out too. When a `restore_history` entry restores an earlier entry or saved snapshot, `moves_between` (`project/history/moves.py`) routes through that target step (while preserving missing-moves checks on restored entries) so intermediate cuts taken back by restoring do not discard times read before them.

A speaker split, and a move of a span between its lanes, also rewrite what `editorial.edit_log` keeps for Restore: each earlier cut and mute is shared between the lanes (see [multitrack-ingest.md](multitrack-ingest.md#split-one-recording-by-speaker)). It is part of the same step, so Undo puts those records back too. Restore of a mute made after the split opens only the audio that the lane plays: where another lane has the recording, the lane stays muted. Waiting cuts and mutes, and the turns that say who has which audio, change in that same step.

Undo and Redo move consecutive entries together when their operation is in `TOGETHER_OPERATIONS` (`models/history.py`) and their params and author match, across preview renders between them. Recorded video uses it, so all the segments of a take are one Undo ([recording-session.md](recording-session.md)). Each stays a row of its own in History, because a running job merges against the entry id it started from.

`timeline_json_dict` lists the timeline fields by hand, so a new `TimelineSection` field must be added there or it drops out of saved files and snapshots (`tests/test_video_model.py` compares it with `model_dump`). `cameras` and `program` ride the `timeline` section and are omitted when empty, so an audio-only snapshot is unchanged. `snapshots_equal` compares them, and `history diff` adds a `video` entry (`cameras_changed`, `shots_changed`, `overlays_captions_changed`, `sources_video_changed`) only when one of them changed. The video model is written compactly so a full-copy snapshot stays small: one shot, overlay, camera or camera source per line, a shot as `{"id", "s", "e", "c", ...}` with `e` left out when it equals the next shot's start, and a camera source without its default fields. A project with 1 h, 3 cameras and 400 shots adds 41,611 bytes to each snapshot (`tests/test_video_history_size.py` asserts under 50 KB for that fixture). Real projects with long bookmarks and hashes on every camera source measure more; the test bounds the fixture, not every project. The snapshot stays a full copy; no delta snapshots are used (tracked on epic #6026). `scripts/measure_video_history.py --hours 2 --cameras 3 --edits 1000` meets both bars: video added 7.8 MB to the history directory, where snapshot files are compressed (the estimate from uncompressed JSON, per-snapshot bytes times 400 retained entries, is 34.7 MB).

### Review versions are not history steps

A published review version is made once, like the feed's guid, and is not undoable state. Undo, Redo and go-to-step restore `review.comments` from the snapshot and keep the project's own `review.versions` and `review.active_version_id` (`apply_editable_snapshot(..., keep_review_versions=True)`). `snapshots_equal` ignores both fields, like `render_last_completed_step`, so a change that touches only review versions records no step once the history has an entry. On empty history, the first such change records the episode's starting entry. Publishing, choosing the active version, encoding the review mp3, uploading it to the object store and clearing the key all use `ProjectWorkspace.mutate` with its checkpoint, rollback and commit. A mutation that changes a version and also changes undoable state records a step. Only the failed-commit restore and `apply_auto` put the snapshot's whole review section back.

A source row is a record of a file, not always an edit. When the project is compared with a step, a row the step lacks does not count if it has a bucket copy (history moves carry it forward, so it stays) or an import's `src_` id (a sync adds these for earlier imports). So a render after Undo keeps Redo (`without_rows_no_edit_made`).

For older saved histories, Undo and Redo skip a legacy `after publish review version` step when its undoable snapshot matches its predecessor. A row with a real edit remains a step even if it has that label. Only adjacent candidates need a snapshot comparison during traversal. The saved rows remain available in the History list and can still be reached by a direct cursor jump.

An Undo or Redo with nothing to move to raises `CodedValueError` with code `nothing_to_undo` or `nothing_to_redo` (host route 400, MCP `error_code`, guest 400 with "There is nothing to undo." / "There is nothing to redo."; a guest whose latest step is someone else's gets `nothing_of_yours_to_undo` / `nothing_of_yours_to_redo`, below), and a refused Undo leaves the in-memory cursor where it was.

Snapshot files are written atomically (a temp file in the same directory, then a replace), so a crash leaves the old file or the new one and never a truncated one. Snapshots are compared by their stored form, so the words compare by reference and a comparison reads no blob; a missing, corrupt or deleted snapshot file still gives `SNAPSHOT_UNREADABLE`.

History normally retains up to 400 recent snapshots (`HISTORY_ENTRY_LIMIT = 400`; `baseline_entry_id` identifies the preserved initial snapshot while `entries[0].label == "initial"` or fewer than 400 entries exist). Pruning removes only the oldest
undo entries, keeps adjacent `before …` / `after …` edit pairs together, and never
drops redo entries. If the cursor is old and its redo tail exceeds 400 entries, history
temporarily exceeds the limit. Explicitly pruned snapshots are removed only after the
canonical project file is replaced, so a failed save cannot delete a referenced snapshot.
Prune cleanup accepts only the 12-character lowercase hexadecimal IDs generated by the
history writer and checks that each resolved snapshot path stays in `history/snapshots/`;
malformed IDs and symlinks outside that directory or the workspace are left in place
with a warning.
A linked `history/`, `history/snapshots` or `history/saved` still works for editing, but another
project may use the same files. No prune, orphan sweep, saved-snapshot purge or rollback deletes
a file through such a link, and the object sweep skips the project
(`project/workspace_folders.owned_folder`). `episode upgrade` copies the linked files, so the
new project has its own history and the source keeps its files as they were.
If another writer advances the cursor and prunes a long job's checkpoint entry, that
job's next merged save reports a history lineage conflict before reading the deleted
snapshot; it must rerun from the saved project.
A project whose `history/` folder is missing, such as a duplicate (Home's **Duplicate**,
`project.io.copy_relocated_workspace`, which also writes the copy with an empty history) or a
workspace copied by hand without `history/` (keeping `objects/`, which the project needs to
open), starts a new history: load and commit drop the
index in memory (`project.store.drop_orphaned_history`), because every step and snapshot it
lists lives in files that are not there (#6580). The listen link and review services, which
reload the saved project straight into the workspace, drop it the same way. Nothing changes
on disk until the next save.
A `history` link to a drive that is not mounted still counts as present, so that history is
kept. A `history/` folder that is present but missing some snapshot files keeps working:
an edit records a new step when the current step's file is gone (`HistoryManager._head_matches`),
and an Undo, Redo or jump to a step whose file is gone is refused with `history_step_missing`
(host route 400, guest "That step's saved state is missing, so it can't be undone or redone.")
and changes nothing.
The separate history index is rewritten only when its desired
contents differ; a missing or damaged mirror is repaired on the next commit. A project
whose saved history is empty (never recorded, or a legacy `"history": null`) adopts
`history/index.json` on load and commit only when the index's current entry snapshots the
project's editable state (`project.store.match_history_to_project`). An index whose current
entry holds other state was left by a commit that never landed, for example a process
killed between `record(after)` and `save_project` (#576,
`test_document_submit_crash_recovery.py::test_a_crash_before_the_first_commit_adopts_no_phantom_history`).
It is ignored with a warning, the
next commit rewrites it from the project's history, and its snapshots stay behind as
harmless orphans. The warning names the reason: a current entry that holds other state (a
commit that never landed), a current snapshot that is missing or unreadable (damage or an
out-of-band delete), or no current entry. Snapshots are compared in their saved JSON form
(`project.store.snapshots_equal`), excluding `render_last_completed_step`, the review versions with the active choice, and local `track.proxy` cache metadata (`object_store_prefix` and `object_store_uploaded_at` remain compared).
The pipeline cursor is saved and restored with each snapshot, but advancing it
alone does not create an undo action or invalidate an otherwise matching index.

Pipeline run logs stay on the project file and are not reverted by undo.

`--expected-head` (Undo toast, `undo --expected-head`) treats `render_preview` entries recorded after the named entry as render-only: a preview render that lands behind an edit does not make the toast stale. Any other entry after it still does (`history.manager._behind_render_only`). When the caller names the current head and it is a `render_preview` entry (toolbar Mod+Z after auto refresh-mix, at the tip or mid-history after an earlier Undo), undo rewinds over those previews first so one step reverts the edit that triggered them (`ProjectHistory.undo_origin`). The undo origin also sets `can_undo`, so a history with only `render_preview` entries above the baseline reports nothing to undo, and an `--expected-head` that names a preview rewinds past it the same way.

`ProjectHistory.edit_head_id` names the latest entry at or below the cursor that changes the episode (`HistoryEntry.edits_the_episode`: not a `render_preview` or `set_deliver_skip`, a comment, the order of the tracks, a podcast listing field other than the title, or a social clip, which has files of its own, nor the state an export saved by itself, such as the feed's guid, which the next step records first as a `before` entry with the operation `keep_export_facts`), so something that depends on the edits, such as the Deliver page deciding whether a finished export is out of date, is not moved by a mix rebuild, a comment or a Deliver skip toggle (`SetDeliverSkip`, whose `editorial.deliver_skip` field rides the `editorial` snapshot on Undo/Redo) landing after an edit or an Undo. An export job reports it as `result.edit_head_id`, read at the export's checkpoint, after any wait for a mix rebuild; the page reads the same entry as `history.edit_head_id`. An export stays current as long as no step that changes the episode came after it or was undone from under it (`ProjectHistory.same_export`), so adding, answering or resolving a comment never asks for a new export.

`edit apply-suggested --revise` (`HistoryManager.tip_entry_index`) finds the latest `apply_suggested_actions` entry while the cursor is at the tip and only `render_preview` entries follow it, goes back to just before it and re-applies the same batch with the overrides. The batch entry's `params.sounds` (each sound's id, label, track, timeline start and action) lets an agent see the batch it can still revise. Nothing else is undone, and the cursor returns to the tip if the re-apply fails.
A run records its starting editable state if it differs from the current snapshot,
then one snapshot per changed editable state. Disabled focus and tighten steps,
and a music-free mix step, still commit their progress but add no snapshot.
The final run save also reuses the current snapshot when editable state is unchanged.

History publication is ordered: the blobs a snapshot names are written first, then the snapshot is written completely, then
`history/index.json` is updated, then `episode.sharecut`. The index is published with an atomic replace,
so concurrent readers observe either the previous complete index or the new
complete index, never a truncated JSON file. Code reads the index through `project.store.read_history_index` (absent: `None`; unreadable or invalid: `ValueError`), and each caller chooses its fallback.
`HistoryCheckpoint` in `project/history/rollback.py` owns failure recovery for both mutation
records and merged saves. `HistoryRollbackPolicy.OWNED_WRITES` uses entry IDs and
index payload ownership to preserve another writer's history.
`HistoryRollbackPolicy.LOCKED_CALL` captures snapshot-file IDs while the caller
holds `project_commit_lock` through the entire save, then removes the directory
difference after restoring the index. It covers orphan files from failed index writes.
Merged saves retain the job's history as their memory baseline and use the saved
project's history as the fallback for a corrupt index.

A long job's entries (`before pipeline run`, `after <step>`, `after pipeline run`, the merge entry) are recorded inside `ProjectWorkspace.save_merged(history_label=...)`, in the same locked merge and commit. The snapshot of `after <step>` is the job's own project, without what others saved meanwhile, and the merge entry after it has both. So when someone cut the show during a step that cut nothing, `after <step>` keeps that cut taken back as what it moved, and the merge entry keeps the cut again (`joined_moves` in `project/history/moves.py`). On a conflict, or a commit that fails before the project file is replaced, the in-memory history and `history/index.json` are restored, and every snapshot file written during that call is removed (`project.store.rollback_history`; a snapshot is deleted only once the index no longer lists it). Cleanup failures are logged and the original error still propagates. If the file was replaced and only the transcript cache write failed, memory adopts the saved state. If the project file cannot be stat'ed after the failure, only the in-memory history is restored; the index and snapshots stay on disk, because an orphaned snapshot is harmless and a deleted referenced one is not. A corrupt `history/index.json` does not stop the job: a failed save restores it from the saved project's history. An undo, redo or goto by another request during a job, including before a pipeline's first step, conflicts at `history.lineage` rather than interleaving entries; the message says an undo or redo changed the project and asks to run it again. Two undo/redo moves to different entries with no new entries on either side conflict at `history.cursor` with the same message. These checks assume every writer of `episode.sharecut` and `history/` holds `project_commit_lock`, as every in-tree writer does in every process (#213).
`run_mutation` compensates its own failure the same way (`project/history/rollback.py`: `take_history_checkpoint`, then `rolled_back_on_failure` around `record(before)` and, with `on_not_landed`, around `mutate`, the audio bookkeeping, `record(after)` and the commit). If `record(before)`, `mutate`, the audio bookkeeping, `record(after)` or the commit raises (any `BaseException`, including a commit-lock timeout or `KeyboardInterrupt`), it takes `project_commit_lock` once and, in that one hold, checks whether the commit landed (`project.store.commit_landed`) and rolls back: it puts `history/index.json` back to its pre-call payload, deletes the snapshots this call wrote (`project.store.rollback_own_history`) and restores the in-memory `project.history`, so the redo branch comes back and no dangling `before` entry is left. The history is kept when the commit landed (the project file revision changed and only a later write failed). When the project file cannot be stat'ed (outcome `unknown`), the index and snapshots stay on disk and only `project.history` is restored in memory. When another writer recorded on top of this call's entries, or the rollback itself fails, the index on disk is kept and `project.history` adopts it, so the next commit does not overwrite it; a warning is logged. The pre-call history is kept instead when the index is unreadable, or when the pre-call history was empty and the index's current entry does not match the saved project (the load-path rule in § Storage layout, #576). The index counts as this call's when it equals the pre-call payload or one this call wrote; that is sound because every entry id is a fresh uuid, so no other writer can produce an identical payload. Cleanup failures are logged and the original error propagates. `ProjectWorkspace.record_snapshot` records and commits in one `project_commit_lock` hold with the same checkpoint and `rolled_back_on_failure` wrapper, so it rolls back the same way. `roll_back_history` returns a `RollbackOutcome` (`landed`, `unknown`, `restored`, `kept`), and `rolled_back_on_failure(..., on_not_landed=...)` runs its callback unless the outcome is `landed`, also when the rollback itself raises; a secondary `BaseException` from recovery, notification, or logging cannot replace the active original error. `run_mutation` passes a callback that restores the in-memory editable state and `project.render` to their pre-`mutate` values, and certifies complete restoration only when that callback returns. A failed editable/render restore downgrades history `restored` to `unknown`; it never upgrades `kept`, `unknown`, or `landed`. A landed commit (a step after the project file was replaced failed) keeps the saved state. On `kept` only `project.history` adopts the index on disk; the editable layers still go back to their pre-`mutate` values and do not pick up another writer's committed change. An `unknown` outcome also restores memory, although the commit may have landed. If the rollback cannot take the lock, a changed file revision may be another writer's commit, so the outcome is `unknown` (`kept` when the revision is unchanged), never `landed`. After `kept` or `unknown`, a caller that keeps the project object must reload it before its next commit, or that commit can overwrite another writer's change or a save that landed but could not be verified; `ProjectWorkspace.mutate` does this by clearing its loaded-file signature on any failure, so its next `transaction()` re-adopts the saved project. The restore covers the in-memory model only: any file that `mutate` or the audio bookkeeping writes outside `episode.sharecut` and `history/` stays on disk.
`rolled_back_on_failure(..., on_failure=...)` reports the `RollbackOutcome` after
non-landed memory restoration. `ProjectWorkspace.mutate` resolves the request's effective config once (`ProjectWorkspace.effective_config()`) and hands it to `run_mutation` as `defaults`, so the audio bookkeeping around a mutation judges freshness against the same config the mutation ran with.
`run_mutation` and `ProjectWorkspace.mutate` expose
that callback to callers without wrapping the original exception. Raw `roll_back_history` certifies history only. Registered editable/render recovery
must complete before a `restored` callback can support an unchanged-project assurance.
Before `record(before)` succeeds, the mutator has not changed editable or render state.
Secondary recovery, notification and logger `BaseException`s preserve the original
exception object and traceback. Callback errors do not replace that failure.
Review mix publication deletes generated media only for `restored`, after confirming
the version is absent from the canonical project. It keeps media for `landed`,
`unknown`, or `kept`, without taking or comparing its own history-index snapshot.
An unreadable index uses the checkpoint fallback, including during review publication.

History record/undo/redo/goto and `ProjectStore.commit` run under `project_commit_lock` (an in-process lock plus a per-workspace file lock at `artifacts/episode.sharecut.lock`, kept outside `history/`). `ReviewService.publish` stages media (copy + MP3) privately outside the file lock, then holds it across atomic no-replace promotion, mutation checkpoint capture, commit and failure cleanup, so no other process can commit the failed version between the canonical check and media deletion. Staging still holds the in-process `project_state_lock`, so other threads in the same process that need this workspace (mutations, render snapshots, GUI requests) wait for the copy and MP3 encode; this keeps stage + attach atomic against in-process writers. The source premix is resolved and checked when staging, not re-validated under the file lock, so another process can re-render `premix.wav` before the version is attached; the version's `sha256` still matches its own copied `mix.wav`, and the lock does not guarantee premix freshness. The same stage also holds `timeline.json` (#3605), the guest-sanitized view of the timeline built in-process under that state lock from the project the premix was staged from (`dump_project_projection`, which does not reload the workspace, so the project object is unchanged and nothing is written); it carries the same cross-process caveat as the premix, and a failure writing it discards the stage like any other media step. A failure before promotion discards the private stage. Promoted media is retained when no rollback outcome is available, including a failure while leaving a committed transaction. Saved state or redo history may still reference it. If the lock cannot be taken, cleanup also requires that lock and may retain the private stage; no public version is created. `ProjectWorkspace.mutate()` runs `run_mutation` inside `ProjectWorkspace.transaction()`, so the stale check/reload, `record(before)`, the mutation, `record(after)` and the commit are one cross-process step; a writer in another process waits (30 s, then `ProjectBusyError`, a fixed-message `filelock.Timeout` subclass, #488). `mutate()` resolves the request's effective config once (`ProjectWorkspace.effective_config()`) and passes it to `run_mutation` as `defaults`, so the audio bookkeeping around a mutation uses the config the mutation ran with.

See [episode-format-v2.md](episode-format-v2.md) for the canonical project layout.

## History CLI

```bash
podcast history list --project episode.sharecut
podcast history restore --project episode.sharecut --step 3f2a9c1d0b4e   # go back to a step (one new undoable step)
podcast history restore --project episode.sharecut --snapshot "Before the cuts"
podcast history snapshot save --project episode.sharecut --name "Before the cuts"
podcast history snapshot rename --project episode.sharecut --snapshot "Before the cuts" --name "Rough cut"
podcast history snapshot delete --project episode.sharecut --snapshot "Rough cut"
podcast history snapshot undelete --project episode.sharecut --id 0a1b2c3d4e5f
podcast history diff --project episode.sharecut
podcast undo --project episode.sharecut
podcast undo --project episode.sharecut --expected-head 3f2a9c1d0b4e  # only while that entry is the latest
podcast redo --project episode.sharecut
podcast history-status --project episode.sharecut   # JSON: cursor, head_id, can_undo, can_redo
```

Go back (`restore`), `undo` and `redo` mark stale only what the move changed (#424). Stem hash sidecars are content-addressed (`track_render_hash`), so a stem stays fresh when the move left its track unchanged (an undone volume or mute stales only the premix). It goes stale when the restored state differs, and fresh again when a redo returns to the state it was rendered at. Without `--rerender`, `play processed:*` segment-renders a stale track (fast A/B); an unchanged track keeps playing its stem. Pass `--rerender` / `rerender=true` when you need full stems or premix. Reconciliation ("Transcript out of date") is marked only when `audio_state_fingerprint` changed. An insert that neither adds nor moves dialogue (an own-lane insert, or a non-dialogue ripple at the end of the episode) leaves a fresh reconciliation fresh ([segments.md § Insert](segments.md#insert)). The render cause journal changes only for dialogue tracks whose render hash changed: a track whose stem WAV exists and whose `.hash` names the restored state drops its causes, and any other changed track gets a whole-track marker. A track the move removed (for example, an undone add-track) or took out of the dialogue role (an undone role change) loses its rows, since only dialogue tracks carry them.

With `rerender=true` the move and its stale marks are committed first, in one step under `project_commit_lock`, so no other writer's commit lands between them. The render then runs between `checkpoint()` and `save_merged()`, so an edit another request saved meanwhile is merged in as an `after merging concurrent edits` entry, and the returned cursor points at that entry (not at the move's target). The move stays saved whatever happens next: a same-value clash raises `ProjectMergeConflict` and a failed render raises `HistoryRerenderError`, and both messages say to re-render the preview, not to repeat the move. `HistoryRerenderError`'s message does not include the render's own error, which may name host paths; the server logs it and keeps it as the exception's cause (#1182). The document plane (`UndoHistory` / `RedoHistory`) returns both as a 409 conflict with that message. A failed render also drops its partial in-memory state from the workspace (`ProjectWorkspace.discard_changes()`), so a caller that keeps the workspace sees the saved move, not a half-rendered project. If another undo or redo moved the cursor during the render (`history.lineage` / `history.cursor`), the message says to check `history_status` before re-rendering instead, since the saved cursor is no longer this move's.

Pre-compression acoustic de-bleed (`debleed_tracks_tool`, `set_track_debleed_tool`; the DSP is prepared before the lock, one step applies it, and for a held approval in Studio that step lands when the `debleed` job commits)
snapshots `track.debleed` and `track.debleed_disabled` and records a `RestoreDebleed`
inverse in `editorial.edit_log`. Reapplying rebuilds from untouched raw sources instead
of cascading over an earlier de-bleed pass. Undo restores the prior `debleed` metadata
and bypass flag together; a rerender recovers the original audio from untouched sources.

While a Studio is serving the project a command names, the same group first hands the command to that Studio, which then runs it as the one writer (see [gui-integration.md § CLI commands while Studio is open](gui-viewer.md#cli-commands-while-studio-is-open-1733)); a busy lock reaches the CLI only when no Studio is serving the project. A busy `project_commit_lock` or `render_lock` (`ProjectBusyError` / `RenderBusyError`, both `filelock.Timeout`) escaping any command is caught by the root `BusyErrorGroup` (`cli/busy.py`), the one choke point for every CLI command: it prints `Error: <message>` to stderr and exits 1, instead of an unhandled-exception traceback. Move-specific commands (`undo`, `redo`, `history restore`) still catch their own narrower errors first for move advice text; a lock timeout reaches the group either way (#488). The same choke point also catches a domain guard error (`ValueError` / `RuntimeError`, e.g. `TranscriptRefineRequiredError`) escaping any command, printing it the same way (#773); set `PODCAST_DEBUG=1` to get the original traceback back for either case instead of the one-line message.

Snapshots are recorded automatically before/after:

- `episode add-track`
- `transcribe`, `propose-edits`
- `pipeline run` (before run, after each step, after run, recorded inside `save_merged(history_label=...)`; plus `after merging concurrent edits` when a save merged in another request's change)
- Timeline mutations via `EditService.mutate()` (paired `before …` / `after …` entries)
- `render_preview` when automation envelopes change

## Structured history metadata

Each `HistoryEntry` may include:

- `operation` — stable tool name (e.g. `ripple_delete`, `approve_edits`, `render_preview`)
- `params.timeline_moves` and `params.undone_moves` — kept by History itself and shown in no list or reply (`HistoryEntry.asked` leaves them out). The first is what the step cut, opened, replaced or moved on the timeline, as short lists of times; every new step has it, empty when nothing moved. Null means that nobody knows, and so does its absence, on a step that an older version of the app recorded: a time read before such a step is not taken past it (`times_unknown`), and one read after it goes on with the edits made since. The second is on a step that took the place of undone ones: their ids with their moves. `moves_between` (`project/history/moves.py`) reads them to take a time from one step to another, over Undo, Redo and `RestoreHistory`, for [times read before an edit](video-editing.md#times-read-before-an-edit). A cut or insert moves the lanes of inserted segments that play between the talk too, so those times move with it (`edits/ripple.py` `ripple_track_ids`).
- `params` — echoed invocation args (`timeline_start`, `fade_ms`, `track_id`, …). A selected-range Cut or Mute (`edit_selected_range`) records `action`, and for one interval `timeline_start`, `timeline_end` and `excerpt` (the words spoken in it, read inside the same locked edit before it is applied, at most 40 characters cut at a word with "…", left out when there are none, for a proposal or if reading them fails); an edit over several intervals records `interval_count` instead, and a proposal records `propose: true`, so the History sheet reads it as a suggestion. `remove_track` also records `track_label`, so the step can name a track that is gone. Guest share links never receive history groups. The History sheet builds its plain step names from `operation` and `params` ([gui-viewer.md](gui-viewer.md)).

`apply_ducking` (`ApplyDucking`, [envelopes.md § Ducking](envelopes.md#ducking)) is one mutation for all the tracks it writes, so it is one history entry and one undo restores every track's envelope exactly. A dry run, and a rerun that changes nothing, make no entry.

`HistoryService.status()` returns a typed cursor, count, current label, head ID,
and undo/redo flags. `HistoryService.list_entries()` returns a separate typed
result with flat `entries` and grouped `groups`. The CLI and MCP commands keep
their existing JSON keys. `history-status` reports the status fields;
`history_list` reports the listing fields without the count or current label.
Mutation groups pair before/after snapshots into one user action. Standalone
snapshots form snapshot groups. Each group has a human-readable **`title`**
(operation + time range / tracks when `params` are present). Mutation groups
carry `before_id`/`after_id`, and snapshot groups carry `id`. The History tab
keys rows (selection, focus) on these entry IDs so an
external undo + new edit cannot inherit a discarded step's selection. The
History tab virtualizes long group lists (≥200 steps) so a many-entry history
keeps the DOM bounded.

`history diff` compares two snapshot indices and returns clip/decision/mix deltas (see `project/history/diff.py`) plus a **`summary`** string list (see `project/history/summary.py`) for GUI/CLI/MCP consumers. A pending cut's `bound_pad` (the room-tone pick bound to it, [filler-cut-quality.md](filler-cut-quality.md)) is left out of the decision rows, so a rebind of the same cut is not a change.

## Guarded undo and redo (expected head)

The guard compares two things: the history head the person (or agent) saw, and the
server's head when the move runs. Each entry's `id` is a fresh 12-character hex string,
and `head_id` names the entry at the cursor, the state the project holds now. A history
with no entry yet has the head `root` (`HISTORY_ROOT_ID`), which never names an entry,
so "I saw an empty history" is a value the guard checks, not a missing one. The cursor
index cannot identify a change: at the 400-entry limit, pruning keeps the cursor at 399
while each new edit replaces the entry there, and an undo followed by a new edit lands on
the same index again.

`HistoryManager.apply_undo` / `apply_redo` (`expected_head_id=`) compare the expected head with the
head under `project_commit_lock`, after adopting the index, and raise
`StaleHistoryError` (a `CodedError`, code `history_stale`) before anything moves when
another entry has become the head. Every caller goes through that one check
(`HistoryService.undo` / `redo`):

| Surface | Expected head | Refusal |
| --- | --- | --- |
| Document plane `UndoHistory` / `RedoHistory` over HTTP (host GUI, guest editors) | `payload.expected_head_id`, **required** | Missing, null or empty: refused as invalid (HTTP 422 / 400), nothing moves. Stale: HTTP 409, `X-Sharecut-Error-Code: history_stale`; no journal row and no history move |
| Guest remote MCP `guest_submit_document_command` (`UndoHistory` / `RedoHistory`) | `payload.expected_head_id`, **required** | Missing, null or empty: JSON-RPC `-32602`, nothing moves. Stale: JSON-RPC `-32000` whose message is the refusal text (`Did not undo: …`); nothing moves. No `error_code` yet: `remote_mcp/protocol.py` adds `data.error_code` only for `project_busy` (guest tool-error codes: #1182, #1191) |
| MCP `history_undo` / `history_redo` (host only by default, `agent_review` `required`; at `off` an agent moves only its own head step) | `expected_head_id`, optional | `is_error` result, `structured_content.error_code: "history_stale"` |
| CLI `podcast undo` / `podcast redo` | `--expected-head ID`, optional | exit 1, `Did not undo: … (code history_stale)` on stderr |

`head_id` is reported by `history_status_tool`, `podcast history-status`, `history_list`
and every project view's `history`. The document plane always names the head: every
GUI and guest undo or redo is a person acting on what their tab shows, and an edit the
tab has not received must not be the one reverted. MCP (the host person's tools; an agent is refused `history_undo` and `history_redo` by default, and at `off` may move only its own head step) and the CLI submit `UndoHistory` / `RedoHistory` through `DocumentSyncService` (`submit_host_history_command`) and keep the unguarded move when the expected head is omitted (resolving the current head under the project lock), because a script or the host person that says "undo the latest" means exactly that; they pass the head when they mean "undo the change I just
looked at".

**Guests get the real head.** Guest views and guest document events strip history
labels and params (they can embed local paths) but keep the opaque `head_id`
(`_guest_history` in `services/collaboration/share_sanitize.py`): random hex or `root`, no path.
A guest editor's Mod+Z or two-finger tap sends it like the host's, so a guest cannot
revert an agent edit it never received. A guest command reply carries
`history_head_id` too.

## Whose step a guest can move

Every `HistoryEntry` records its `author` (project format 2.3): `host` (the app's own person, in Studio or the CLI), `agent:<slug>` (an MCP tool call or an agent session of the CLI; the slug is the agent's name, such as `claude-code`, and a step an earlier build wrote as bare `agent` reads as an agent with no name), `system` (a job's own steps, including the `after merging concurrent edits` entry) or `share:<registry id>` (a guest, stamped by the guest's workspace itself, so no guest route passes it). `undone_by` records who took the step back. Both are `null` on a step an older build wrote, which is never a guest's. The value is derived from the submitter's actor, held in one ContextVar that every document boundary sets, and read once where an entry is built (`project/history/author.py`, `models/actor.py`). Author strings are free text, so crediting an agent changes no file shape and needs no migration: undo ownership keys on the `share:` prefix alone (`is_guest_author`), and an `agent:` author is the host's to move. The history list carries the agent's slug as `agent` on each entry and group (`null` for a person, a guest or a job), never the author string, so a guest's share id does not travel with it. Studio's History shows a step as "by Claude Code", "by Cursor" or "by Agent" (`agentDisplayName` in `gui/web/src/utils/agentDisplayName.ts`: `claude-code` and `cursor` are named, any other slug and the old bare `agent` read as "Agent").

A held agent command (#3125) is one `propose command` step authored `agent:<slug>`: undoing it makes the pending item absent, and the item carries no applied state to revert. Approving it replays the command as its own top-level submit, one step authored by the proposer, and the item's removal and archive ride in that same step, so one Undo takes back the command and brings the item back; approving again after that Undo applies it again. An approve of several held commands is one step per command, not one for the batch. The seconds of a command are taken from `base_head_id` to now through the steps between, Undo, Redo and the commands approved before it included, so it changes the part of the show it was proposed for, and the word indexes of a command go to the words that they named there; when that part is no longer there as it was, the item stays pending with `held_times_changed` ([session-sync.md](session-sync.md)). So does a command that would replace or remove what a person or a guest wrote or added since: a listing text, the name of the project, a track, a social clip, a title or a record session, a track name that a split by speaker would set, a word shown or hidden by hand, the audio of a track, a camera pick, a crop, or the captions, colors, font, frame rate and director settings of the video. What an assistant wrote since gives way (`project/history/held_writes.py`). A duplicate starts with an empty History, so it takes these items over as suggested at the moment of the copy (`project/history/held_copy.py`). `changes_since` on the item counts the edits after its `base_head_id`, excluding `propose_command` entries, previews, comments and saved snapshots; it is unknown (`null`) when the base step is gone.

A guest's Undo takes back only the step they wrote, and their Redo brings back only a step they undid. `HistoryManager` verifies legacy publish-only rows against their snapshots, then uses the same `ProjectHistory` navigation for ownership, availability and moves:

- Undo judges the latest entry after skipping automatic `render_preview` and verified legacy publish-only steps. It must be the guest's own. A host edit, another guest's step, a comment or suggestion decision by someone else, a pipeline step, a merge entry and an older edit without an author all block, because a whole-snapshot stack cannot skip a real step without removing it too.
- Redo judges the first entry after the cursor after skipping automatic `render_preview` and verified legacy publish-only steps. Its `undone_by` must be the guest's own `share:<id>`. When the host undid a guest's edit, the guest cannot redo it.
- A refusal is `CodedValueError` code `nothing_of_yours_to_undo` ("There is nothing of yours to undo. The latest change is someone else's.", HTTP 400, guest MCP the same text) or `nothing_of_yours_to_redo` ("There is nothing of yours to redo. Redo brings back only what you undid."). It runs after the stale-head and `nothing_to_*` checks and before anything is applied, so the project file and `history/index.json` are untouched. The host, host MCP and CLI pass no guest and behave as before.
- A guest's own `before <label>` entry records `system`. It is a snapshot of whatever was saved before the guest's edit, so a second Undo cannot take back an unrecorded host change.
- Go back (`RestoreHistory`) and the snapshot commands stay out of guest reach (an agent is refused the go back, may save a snapshot and has rename, delete and undelete held for the host at `required`; at `off` it may rename and delete only its own snapshots and its own restore applies): a go back rewinds everyone's steps, and snapshots belong to the host's history log, which guests never read.
- Restore (`RestoreAppliedEdit`) of a record with no typed `inverse` (a timeline range Cut that leaves a gap, or a mute that overlapped or touched an existing mute region, touched a mute of another clip of the same recording, touched another edit's mute in the same batch (both edits then have no inverse), or wrote nothing new) is refused for a guest with the `local_restore_requires_history` conflict, and the guest's `restore_conflicts[].message` reads "This cut can't be put back on its own. Undo takes back your own latest change; for anything else, ask the host." (`edit_log.GUEST_LOCAL_RESTORE_MESSAGE`). The host's message is unchanged. A record that carries an inverse, such as a host-approved word cut, restores for an Editor.

The guest view adds only two booleans derived from ownership, `can_undo` and `can_redo`, true for that viewer under this rule. The hub event holds the internal owners (`_history_owners`, read under the project lock), and `sanitize_guest_document_event(viewer=...)` turns them into the viewer's flags on the guest's hello, state read, command reply (including an idempotent retry), socket frames and project view. A guest's MCP command reply carries the same two flags (`guest_submit_document_command` passes the share's author as the viewer), as does `guest_get_project`. No author id, label or path leaves the server, and the shared guest delta stays the same for every guest.

The host's Undo and Redo keep their mechanics and may take back a guest's edit or comment. `HistoryMoveResult.guest_step` is present only when true, so a move of the host's own step returns the same JSON as before. It is true when the entry moved has a `share:` author, the document reply carries it to the host's tab, and the page announces "Undid a guest's change." or "Redid a guest's change.". A guest's own reply and views never carry it.

In the web app one selector, `commands/historyAvailability.ts`, answers Undo and Redo for every role: Viewer and Commenter get "needs Editor access", an Editor and the host get the flag, and Undo also counts a save in flight, so the host's Undo is enabled while an edit saves. A key Undo or Redo with nothing to move to is not sent and is announced ("Nothing to undo"), except on Home with no project open, where it stays silent. An Undo from Commands and shortcuts or a menu that fails with a network or server error is announced as "Undo failed: ..." and never left unhandled. The keys, Commands and shortcuts rows, two-finger tap, header, Inspector sheet and History tab read it, so they agree on the same information. A flag is only as fresh as the last frame the tab received, and a stale flag is corrected by the server's sentence when the press is sent. A press the selector turns away is not sent and says why. For a guest the flag path says "There is nothing of yours to undo." or "There is nothing of yours to redo.", because a false flag cannot tell an empty history from someone else's step on top. The longer sentences ("The latest change is someone else's.", "Redo brings back only what you undid.") come only from a press the server refused. The disabled header and Inspector sheet buttons carry the same reason as their title. The five history refusal codes (`history_stale`, `nothing_to_undo`, `nothing_to_redo` and the two above) are told once and never filed as a conflict in Needs attention.

**Toast Undo.** A document command's reply carries `history_head_id`: the entry the
command left at the head, read in the same locked step as its apply. It is null when
history did not move and absent on an idempotent retry or a queued command, and then
the toast offers no Undo.
`announceStatus(message, { undo: replyHistoryHead(reply) })` binds the toast to that
entry. The toast shows Undo only while the tab's `history.head_id` is that entry, or is
still the head the tab showed when the toast was announced (`baseHead`): the reply can
reach the toast a few milliseconds before the document update that shows the new head,
and a toast must not drop its Undo in that gap. A different head hides it. A page that
never opened History skips the delta's `history_groups` rows it cannot line up, so the
head still lands without a refetch (`document/projectionDelta.ts`). Its click sends `UndoHistory` with it as `expected_head_id`. If another edit landed
first, the server refuses and the toast says "Can't undo: the project changed since.
Nothing was undone." The reply, not the tab's store after the await, names the entry,
because a peer's edit can reach the store while the command is in flight.
A merged toast ("3 cuts", "Undo all") holds its entries newest first and sends one
`UndoHistory` per entry, each guarded by that entry's `expected_head_id`. It stops
at the first refusal and says how far it got ("Undid 1 of 3."). The edits stay
separate History steps, so Redo takes one press per edit.
A toast whose entry is undone from the keyboard or History is not dismissed: once `history.entries` (oldest first) places `head_id` before the toast's entry (the oldest entry of a merged toast) it reads "Undone: <message>" (only for a short single-clause message: no ". " sentence break, ":" or "·", at most 48 characters; otherwise a bare "Undone.", from `feedback/undoneText.ts`, for both the card and the status line) with Dismiss, no Undo or action button, until dismissed or a normal dwell after it turned Undone (the head at the root counts as before every entry). It is latched per toast: a newer edit that drops the entry, or a moment of empty history, leaves it reading Undone, and only Redo (head back at or past the entry) returns the text. A merged toast ("3 cuts") half walked back with Ctrl+Z is dismissed, as before, since its count and Undo all would be stale (`utils/entryUndone.ts`). An entry Ctrl+Z undid is not counted when the next cut of the same kind lands within the merge window, so it starts a fresh toast.
Every mutating command in the catalog (`CommandDef.mutates`) binds its toast this way: delete, cut, paste, trim, fade, nudge saves, chapter add and envelope point add read the head from their API wrapper's return. `commands/undoToast.test.ts` fails on a flagged command with no proof. A change History does not record (a comment resolve) passes `reverse` and the toast's Undo runs it.
Clip moves use this same reply-bound Undo, including a group moved from
the Start Scrub field. `moveClips` returns `HistoryEntryId | null` through `replyHistoryHead`.
The command captures `documentScope()` before entering the mutation queue and
checks it before starting work and after success or failure. A retired opening
cannot receive its feedback or optimistic rollback, including after the same
project path is closed and reopened.

**Mod+Z: the tab's own moves run one after another.** `history.undo` / `history.redo`
(Mod+Z, Mod+Shift+Z, the History tab buttons, the toast Undo, the phone two-finger tap
and the adjacent Undo controls) share one queue per tab (`commands/history.ts`). A move
with nothing ahead of it sends the head the tab knows, read after flushing its pending
mix saves. A completed own command reply can name that head before the display
catches up. The tab keeps that reply only as head knowledge for the current
document generation, while its server sequence is ahead of the applied document,
recovery has not observed a newer sequence, and the displayed predecessor is
unchanged. An applied peer update or reopening the project ends that knowledge.
Successful own history moves use the same reply observation and expiry rules. A
press made while an earlier history move is in flight waits for that reply and
expects the head the reply returned (`history_head_id`), so pressing Mod+Z twice
quickly undoes two changes: the tab's own undo moved the head, and that is not
someone else's change. A press also waits, before calling the history API, for
edit saves that were in flight when the press was made. The wait has no cutoff of
its own (every save ends by its own transport timeout) and covers this tab's live sends,
host and share guest alike, the offline drain run in progress, and saves still preparing their
send, such as a trim or roll loading its boundary token (`trackEditSave` in
`state/documentSendOrder.ts`). It then expects the head left by the latest of this
tab's own commands in that document generation (`noteSaveLanded`), so Undo
reverts the edit the person just made and is not refused as stale by it. The
handler also checks the document generation after waiting for an earlier
history move, the edit saves, and pending mix saves. If the project was reopened
during one of those waits, the handler refuses the press before calling the
history API. The command service also checks the original generation after
browser ownership, persistence, and queue reads, immediately before the HTTP
POST. Entering the history API does not authorize a later send from another
opening. Once the HTTP POST starts, the browser cannot cancel a server mutation.
A reply from a previous generation cannot supply head knowledge for the current
generation. A boundary token load that the server never answers gives up
after `DOCUMENT_COMMAND_TIMEOUT_MS` (`loadBoundaryContext`), and the save is dropped with
"The server didn't answer. Nothing was saved.", so Undo is not refused for good. A caller
that saves nothing while it waits, the Adjust boundary dialog, passes its own message ("The
server didn't answer. Try again.") and offers Try again in place. Saves
that begin after the press are not waited for. A
peer edit that arrives while a press waits its turn is never adopted; the server
refuses that press instead. If the move ahead was refused or failed, the waiting press keeps the head the
tab knew when it was pressed, so it is refused too rather than guessing. The toast's
Undo keeps its own entry even when it waits behind a Mod+Z.

**Undo brings back a range a Cut or Split consumed (#3505).** A range or words
Cut, and the Split verb on a range or words (it splits at their edges, and passes
`atRangeEdges` to `edit.bladeCut`), remember the range and the history entry the
edit left (`commands/rangeUndo.ts`). When this tab's Undo succeeds for that entry,
in the same opening, and the person has selected nothing since (a Split's own
pieces do not count) and is not drawing a range, the range is selected again, as
Pro Tools and Logic do. A range or words that no longer resolve on the shown
project, a refused Undo or an Undo of another entry restores nothing; a Split at
the playhead, or a Cut of a conflict row's own range, remembers nothing.

**Undo says when it waits (#1680).** A press that has to wait for saves is recorded
as a queued move (`commands/undoWait.ts`: the action, the step it meant, and its state
`waiting`, `fired` or `dropped` with the reason). Every surface reads that record and
`documentActivityBusy`, so none keeps its own flag. While a save, send or drain runs, the toast shows
"Undo ready after save" and the header Undo is described by it. A press says "Undo runs
after save" (the toast's note, or the status line for Mod+Z, header and gesture), then runs
when the saves settle with the expected head it would have had without the wait. A toast press
keeps its entry, so if a later save moved the head first the server refuses it
(`history_stale`), the move is `dropped`, and the status says "Can't undo: the project
changed since. Nothing was undone." The server stays the one authority on staleness. A
refusal replaces the toast whose Undo was refused, so that Undo never vanishes without a
reason (#1690), and does not replace a toast that still offers Undo for a newer step: a
logical approval recorded across two commands keeps one Undo on the pass toast.
There is no per-command
"writes history" flag: every document command moves the head, so the client cannot tell
which sends leave a toast's entry current. A refusal is announced once.
The command returns `told: true`, so generic callers retain its feedback rather
than announce the bare reason again. A refusal spoken only in the live region
also carries `told`, preserving a newer toast whose Undo remains available. Undo and Redo are refused offline and never replay. Ordinary refused edits
remain listed in **Needs attention** under their existing recovery policy.
An unconfirmed history response reports an unknown outcome. Check History before
trying again.

A fade drafted before an Undo projection arrives retains its original saved
fade pair. `TimelineService.set_clip_fade` compares that pair in the same project
transaction, before `mutate()` captures history. A mismatch changes neither
fades, history head, redo entries, nor the document journal. A fresh gesture can
save against the restored pair. This target guard leaves the save-before-Undo
wait and unseen-peer history-head refusal unchanged.

## History diff results

`HistoryService.diff()` returns `HistoryDiffResult` through the document service
facade. `EmptyHistoryDiffResult` contains `diff`, `summary`, `from_index`, and
`to_index`, in that order. The collections are empty and both indices are null.
Empty history returns this result before index validation.

`PopulatedHistoryDiffResult` contains `from_index`, `to_index`, `from_label`,
`to_label`, `operation`, `params`, `diff`, and `summary`, in that order.
`operation` and `params` are required nullable fields. An identical snapshot
comparison still has these eight fields. The raw diff and params retain nested
persisted JSON values, and the summary retains its existing order.

CLI, MCP, and HTTP adapters serialize `model_dump()` with their existing JSON
encoders. Without explicit indices, the target is the history cursor and the
source is the preceding entry. Invalid indices, including the default source
for a single entry, raise `history_index_out_of_range`.

## History MCP tools

- `history_list` — entries, cursor, and grouped mutations
- `history_status_tool` — cursor, `head_id` and undo/redo flags (JSON)
- `history_restore_tool` — go back to a step (`entry_id`) or a saved snapshot (`snapshot_id` / `snapshot_name`) via host-only `RestoreHistory`; one new undoable step, `expected_head_id` optional; no `rerender` (call `render_preview` afterwards)
- `history_diff_tool` — structured delta between indices (clips and pending edit decisions are reported as added, removed or changed; a re-proposed Tighten hit keeps its id, so moved edges show under `changed`)
- `history_snapshot_save_tool` / `history_snapshot_rename_tool` / `history_snapshot_delete_tool` / `history_snapshot_undelete_tool` — named snapshots via `SaveSnapshot` (an agent may run it) / `RenameSnapshot` / `DeleteSnapshot` / `UndeleteSnapshot` (held for the host when an agent calls them at `required`; at `off` an agent renames and deletes only its own snapshots)
- `history_undo` / `history_redo` (host only by default; an agent is refused `actor_not_permitted` at `required`, and at `off` may move only its own head step) — navigate history via `UndoHistory` / `RedoHistory` (`rerender=true` optional; stales only the stems the move changed; `expected_head_id` optional here and required on the document plane, see [§ Guarded undo and redo](#guarded-undo-and-redo-expected-head))

A busy `project_commit_lock` or `render_lock` raised by a tool is caught once, server-wide, by `mcp.tool_errors.install_tool_errors` (installed on the `MCPServer` in `mcp/server.py`): it returns a structured `is_error` `CallToolResult` (`structured_content {ok: false, error, error_code: "project_busy"}`) instead of the bare `UnexpectedToolError` crash message (#488). A history refusal such as `ProjectMergeConflict` (`merge_conflict`) or `HistoryRerenderError` (`rerender_failed`) is a `CodedError` and takes the same path with its own code and its advice text (#1178).

### GUI (ShareCut Studio)

Desktop transport and History tab **Undo** / **Redo**, Mod+Z / Mod+Shift+Z and the app toast's **Undo** submit document commands `UndoHistory` / `RedoHistory` via `POST /api/document/command` → `HistoryService` (same path as MCP/CLI), each with the expected head described in [§ Guarded undo and redo](#guarded-undo-and-redo-expected-head). Applied snapshots include lean `history.groups` (not cursor flags only), and the client marks history hydrated when those groups arrive, so the step list updates after comments, track rename/reorder, and other targeted patches without leaving the tab. See [session-sync.md](session-sync.md) and [daw-editing.md](daw-editing.md).

See [gui-integration.md](gui-integration.md) for GUI-oriented undo and rerender guidance.

## Go back and snapshots

### Decision: Going back is one new step

<!-- decision
id: D-history-go-back-is-a-step
status: accepted
date: 2026-12-08
decided-by: issue #5061 slice 4 judge verdict
evidence:
- tests/test_history_restore.py covers one new step, one Undo returning, cleared undone steps, comments from the snapshot, stale, job running and already-here refusals, and snapshots surviving tail cuts.
- tests/test_history_write_grant.py and tests/test_command_registry.py cover the host-only commands and their MCP and CLI twins.
manual-review: verify the History sheet preview, Go back to this and Return to now on a phone and at 200% text.
-->

Going back to an earlier point never moves the cursor. `RestoreHistory {target: {entry_id} | {snapshot_id}, expected_head_id}` applies the target's snapshot through `ProjectWorkspace.mutate()` as one new step (`operation: "restore_history"`, label `after go back`, params `to_entry_id` or `snapshot_id`, `to_label`, `to_title`, `to_created_at`, `cleared_undone`). One Undo (Mod+Z, the header, the toast, the two-finger tap) returns to the moment before, so Undo keeps one meaning everywhere. The steps in between stay in History; steps that were already undone are cleared like any new edit clears them, and `cleared_undone` counts them first. Comments come from the snapshot, like Undo, and review versions stay. Recordings that landed since leave too: the preview counts them per person and take (`recordings_removed`), and Record offers them again ([recording-session.md](recording-session.md)). Stale marks come from `mark_history_move_stale`, so an unchanged track stays fresh. There is no `rerender` field: agents and the CLI call the render preview themselves, and Studio refreshes the mix on its own.

Refusals: `history_stale` when the head moved since the caller looked ("Did not go back: …"), `history_job_running` while a pipeline run, a final render, an export or a history move's re-render holds its merge base ("Wait for the pipeline run or export to finish, then go back."), `history_already_here` when the project already matches ("The project already matches this point."), `history_entry_not_found` and `snapshot_not_found` (also when a snapshot file is missing or unreadable, or a deleted snapshot's ten-minute undelete window has passed). Like the guarded Undo, the head check tolerates `render_preview` entries recorded after the expected head (`history.manager.require_edit_head`), so a mix refresh that lands while the preview is open does not make Go back stale. The step's own audio bookkeeping is skipped (`operation == "restore_history"`): `mark_history_move_stale` marks each changed track once. MCP `history_restore_tool` needs exactly one of `entry_id`, `snapshot_id` or `snapshot_name` (`history_restore_target_required`). When pruning has removed the first step, the History root row reads "Before <oldest step>"; otherwise the oldest `before …` entry is named "the start of the episode". Merging two copies keeps snapshot names unique by adding " 2", " 3"; a copy made without history drops snapshot-only history too.

Snapshots are bookmarks, not steps. `SaveSnapshot {name, entry_id?}` copies the current state (or that step's state) to `history/saved/<id>.json` and adds a `ProjectHistory.snapshots[]` row (`id`, `name`, `created_at`, `author`, `entry_id`, `snapshot_file`, `deleted_at`). It adds no step, never cuts the redo tail, and tail cuts leave it alone, so a snapshot outlives the step it was taken at. Names are 1 to 80 characters, trimmed, and unique ignoring case (`snapshot_name_taken`). `DeleteSnapshot` sets `deleted_at`; `UndeleteSnapshot` brings it back within ten minutes, and the first save after that purges the row and its file. Project format 2.14 added the field.

In Studio every History row is a button. Pressing one previews it: the banner reads "Viewing: <step> · <age>", offers "What's different" (from `GET /api/history/preview`, host only) and warns when undone steps would be cleared or comments made since would go away. On a phone the History sheet closes into the banner. The preview response carries the target's `view` (a full `ProjectView` projection of the snapshot applied to a copy), and the store shows it in the Timeline and Script while keeping the live `history`, `meta`, `render_status` and path (`state/historyPreviewSlice.ts`). Edits are judged against the live project (`projectEditBasis`), and a module gate (`utils/historyPreviewGate.ts`) makes every `shareMode` edit, suggest, comment and mix permission false, so drags, faders and typing are off. `execute()` refuses every mutating command with "You're viewing an earlier point. Go back to this, or Return to now." (Undo and Redo show it as their reason), and `submitDocumentCommand` refuses any non-replay document command with `history_previewing` as a backstop. Play is disabled with "You're viewing an earlier point. Return to now to play." and opening a preview pauses playback: the verdict's proxy playback of the preview is not built, because the proxy transport is the guest's and checks its manifest against the server's current basis. **Go back to this** sends the newest head this tab knows of: its own saves that landed after the preview opened move it forward (`headLandedSince`), and a change from someone else refreshes the preview and its head. A second press while the first is in flight does nothing. **Return to now** (or Escape once the History sheet is closed) ends the preview. The Snapshots section sits above the steps, and **Save a snapshot…** (or **Save this point as a snapshot** while viewing a step, which saves that step) opens the name form prefilled "Snapshot N"; while viewing a snapshot it is disabled because that point is already saved. A failed save or rename keeps the form and the typed name. A snapshot row's **Go back to this…** opens the same preview; only the banner commits. Snapshot commands are history commands: they need the live connection and are never queued offline. Guests never see snapshots or the preview.

## Branching

If you undo and then make a new edit, snapshots after the current cursor are **discarded** (standard undo-stack behavior). Their files can remain on disk; commits delete only snapshots explicitly pruned from the oldest undo history, avoiding interference with an in-flight mutation.

## Rendering after undo

Undo changes edit decisions and mix settings, not exported files. Re-run the pipeline from the appropriate step (e.g. `assemble_timeline`) to refresh `artifacts/` and `export/`.

## For contributors and skill authors

When adding MCP tools, CLI commands, or agent skills that change episode state:

- Route undoable work through `ProjectWorkspace.mutate()` (see [contributing.md § History](contributing.md#history-non-destructive-undoable-state)).
- Domain logic stays in `edits/`; services own `mutate` labels; adapters stay thin.
- Skills should document which tool to use for batch undo (e.g. `apply_transcript_cleanup_tool`) and when the host calls `history_undo` (an agent cannot by default).

Agent entry points: [.agents/INSTRUCTIONS.md](../.agents/INSTRUCTIONS.md), [.agents/rules/engineering-standards.md](../.agents/rules/engineering-standards.md).

## Removed transcript words

Exact range Cut/Mute and approval use one mutation for the target or reviewed
batch. Undo restores all affected clips and pending proposals, including empty
lanes and retained duration. An applied timeline range Cut that leaves a gap directs
users to History Undo instead of offering a partial source-span Restore; a Script cut
(`mode: ripple`) writes restorable `ReinsertClips` records.

A mutation that changes the audio also retires every pending remove or mute proposal whose source span no clip plays any more (`edits/decisions.retire_unplayed_pending`, run once from `project/history/session.py`, and by a pipeline step that cuts), or whose time on the timeline was cut out whole, so a cut never leaves a proposal that maps to the wrong timeline place (#1487). Undo restores them with the clips. The same step ends every mutation by sealing the pending selected ranges again (`edits/timeline_follow.seal_waiting_ranges`), so adding another recording to a track does not make them stale. Undo and redo restore the seals the snapshot holds.

Cut and boundary-adjustment snapshots include the active word list and its source-scoped archive. Undoing a cut restores its original active words. Undoing a boundary expansion restores the prior archive; redo restores the expanded word metadata. Normal `ProjectWorkspace.mutate()` history owns these changes. Archived previews are not active word correction targets.

The archive and combined transcript are kept consistent by `engines/transcript_sync.py` (moved from `edits/` in #1813 so `engines/` does not import `edits/`); `edits/edit_log_archive.py` owns the append-only writers `archive_decision` and `archive_timeline_op` below `edits/edit_log.py`, `edits/pipeline_restorers.py`, and `edits/split_restorer.py` so restoring and archiving form a runtime DAG. `edits/edit_log.py` re-exports both writers; the mutation boundary owns any combined refresh.

### Decision: Combined transcript lifecycle is semantic

<!-- decision
id: D-combined-transcript-semantic-lifecycle
status: accepted
date: 2026-12-06
decided-by: Caleb, issue #1849 comment 7462211265
evidence:
- tests/test_semantic_combined_lifecycle.py verifies ordinary placement, read/export, last-source empty and explicit pipeline initialization.
- tests/test_combined_commit_contract.py checks real command snapshots and Undo/Redo.
- tests/test_combined_inputs_key.py and tests/test_combined_rebuild_hook.py enforce project-local input equality and publication.
manual-review: verify current derived text and stored transcript remain separate; canonical empty replaces the stored value while None and legacy combined-only data retain their defined behavior.
-->

 The stored combined transcript is a source-clock artifact, distinct from a current read projection. Before a mutation, `combined_inputs_key` captures immutable ordered transcript track/source identities, resolved speaker labels, and active word source times, text and suppression. Identical values compare equal even across copies or another project's word edits. The process-wide words revision only invalidates the memo used to build that value. Pure placement and non-merge metadata changes never normalize a stale stored artifact or initialize an absent one.

After audio bookkeeping and before the after-history snapshot, `rebuild_combined_if_inputs_moved` refreshes an initialized combined transcript only when semantic inputs moved and the merge differs. Removing the last per-source transcript from an initialized project produces an explicit empty combined; a legacy combined-only project stays intact. A missing combined remains `None` until an explicit initializer (seed or pipeline merge). The same semantic helper runs under the pipeline publication lock, including partial changes on failure and intermediate persist callbacks, before the updated project becomes visible. Reconciliation outside a workspace commit uses the helper when it changes words; reconciliation metadata alone does not repair stale combined text. A failed mutation rolls the refresh back with the transaction. Undo/redo, goto, adopt and load restore stored snapshots without re-merging.

Search, GUI snapshot assembly, CLI/MCP combined reads, focus and social clip proposals, and transcript export derive current per-source text without assigning the stored artifact. Combined-only legacy text is the read fallback; absent and initialized-empty remain distinct. A save stores every initialized combined transcript, including an empty utterance list; `None` is saved as null. Explicit transcript export refuses a project with no current turns before replacing files; it never saves a read projection.


## Transcript replacement pass

Studio find-and-replace validates its reviewed, source-keyed match set before one `ProjectWorkspace.mutate()` call. Every replacement across primary and extra recordings shares that history action, so one Undo restores all affected text, word timing, flags, and source identities. The pass does not rebuild the combined transcript itself: the mutation hook re-merges it when one exists, and a project with no combined transcript keeps none when the service is called directly. No matches or a stale preview produce no history entry. The adjacent result Undo is available while its project view and document sequence remain current; use History after newer changes.

## Word timing adjustments

`SetTranscriptWordTiming` checks the exact raw transcript, word sequence and recording revision in a `ProjectWorkspace.transaction()` before one `mutate()` call. A pointer gesture saves only on release; numeric and keyboard drafts require Apply. A no-op or stale draft creates no history action. The combined transcript is left to the mutation hook, which re-merges it when one exists; a direct service call on a project with no combined transcript creates none. Undo restores the exact timing, automatic evidence, suppression choices, user-edited flag and silence-filter fingerprint. Render freshness follows the restored ignored-word or transcript-gate intervals. The adjacent Wordbar Undo validates the current project snapshot and document sequence again at click time, then closes the editor before invoking the shared history command.

## Selected-range undo

Owner: [daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges). This section keeps only the selected-range undo facet.

A selected range Cut or Mute is one history mutation across every selected lane and interval. Host approval is also one mutation. Undo restores all clip placements, local mute holes, and the pending decision together. An exact-range Mute restores on its own when it is exact (see Individual Restore below); a timeline range Cut that leaves a gap (`mode: gap`) requires History Undo rather than source-span Restore, while a Script cut (`mode: ripple`) writes `ReinsertClips` records and restores.

Submitting a reviewed exact MUTE creates pending state; host approval applies an undoable clip-local envelope. History undo restores the previous audio state. See [reviewed bleed ranges](transcript-reconcile.md#reviewed-bleed-ranges).

## Edit modes and confirmed cuts

A ripple or gap trim, delete, cut or paste is one `ProjectWorkspace.mutate()` call
across every track it moves, so one Undo puts every track back in sync. A ripple that
would cut another track's speech and is not confirmed runs no mutation and records no
history. Confirmed, it records one action like any other, and its applied-edit record
keeps the `cut_speech` it confirmed. See [daw-editing.md § Edit modes](daw-editing.md#edit-modes-ripple-and-gap).

A Script cut (`EditSelectedRange` with `mode: ripple`) is one such mutation: every dialogue track closes up, one Undo restores them, and one applied-edit record per merged span carries a `ReinsertClips` inverse, so Restore and Keep put the span back once. A timeline range Cut (`mode: gap`) is still a punch with no typed inverse.

## Speaker split

A record-room land (`RecordLandingService.land`, `podcast record land`, the upload ACK auto-land) is one `ProjectWorkspace.mutate()` entry, `record_land`. The first land of a session that registers a keeper is titled "Added Session N" ("Added Session N at the start" for a `start` target, `session_at_start` param; it also moves everything already on the timeline later, in the same step, and discarding the last take or rolling the land back moves it back) and adds the session's `editorial.record_sessions[]` entry with its clips, sources and tracks; a later land of the same session is "Added to Session N". The title comes from the entry's `session_number` and `session_first` params, so the History panel shows it for a paired and for a deduplicated `after` entry alike. Undo restores the project and frees the number; the upload rows in `sync.db` keep their landed marks, so only redo (not a fresh land) re-registers the undone keepers. A land into an insert or replace target is titled "Staged Session N" (`session_staged` param); undo removes the staged takes and, unlike an `end` land, the next land stages the keepers again. Skipping a staged session is one `skip_session_suggestion` step titled "Skipped Session N"; moving a person's staged takes to another track is one `remap_session_track` step titled "Moved <name> to <track>"; accepting an insert or replace session is one `accept_session_suggestion` step titled "Added Session N", and undo restores it as pending (a replace held for confirmation writes no step); a replace's Accept also drops the other takes' staged segments in that step, so undo brings them back. Picking the take a replace places is one `select_session_take` step titled "Chose take N for Session M" (picking the take already picked writes none). See [recording-session.md § Session numbers and the history step](recording-session.md#session-numbers-and-the-history-step).

`podcast speaker split --apply` (`SpeakerService.split_speakers`) and `speaker_split_tool`'s apply (the `SplitSpeakers` command, held for an agent by default) are each one `ProjectWorkspace.mutate()` entry, `split_speakers`. Attribution runs first, outside the project lock; the mutation then adds the speaker lanes, their clip copies and mute regions, the per-lane transcripts and `editorial.speaker_splits`. Undo restores the single original lane, its transcript and clips together. ShareCut Studio's **Split speakers…** job returns the `after split speakers` entry as `history_head_id`, and its toast and result dialog offer Undo scoped to that entry, so an Undo never reverses a later change. No media is written, so nothing outside `episode.sharecut` and `history/` needs cleaning up. See [multitrack-ingest.md § Split one recording by speaker](multitrack-ingest.md#split-one-recording-by-speaker).

`podcast speaker move-lane-span` (`speaker_move_lane_span_tool`, which submits `MoveLaneSpan` and is held for an agent by default, `SpeakerService.move_lane_span`, `POST /api/speaker/move-lane-span`) is one `move_lane_span` mutation: it mutes the span on the source lane, rebuilds leftover target mutes with `_mute_region` / `SPLIT_FADE_MS` so the new hand-overs stay complementary, and moves transcript words in the nominal source span. It does not rewrite `SpeakerSplit.turns`. Undo restores both lanes' mutes and transcripts together.


## Individual Restore and whole-action Undo

A new range mute that can only be undone through History records the source spans it actually wrote. Restore uses those spans when checking older mutes and checks legacy records conservatively.

Individual Restore supports records that carry a typed `AppliedEditRecord.inverse`. A record also carries `applied_by`, the history author of the step that wrote it (`current_history_author`, read from the acting actor and defined in `models/actor.py`; a record from an older file has none). When the host lets assistants apply directly, an agent restores only a record whose `applied_by` is its own. `UnmuteSource`, written by the source MUTE apply path, subtracts the recorded mute spans without inserting media or shifting timeline time. `ReinsertClips`, written by every auto-applied ripple cut (`_write_ripple_delete` and the approve and prefix removals, one record per removed span), reopens the span and puts the recorded clip pieces back. It locates the seam by source clocks and requires the left clip to still end at `pre`, the right to start at `post` and the two to be adjacent apart from exactly the recorded replace-gap pad, whose placement can be off the seam (`offset_from_seam`). Otherwise the record is `blocked`, naming `blocked_by` the applied edits whose removed material holds the missing edge. A cut that named a music track also opens the time there again, and later edits that move the talk leave the music where it is. When the two no longer meet at the cut, Restore refuses (`seam_misaligned`) and says how far to move the music's clips first. It also refuses when the music's lane was silent at the cut and one of the clips nearest to it, which the record names in `params.silent_beside`, is on the other side of the cut now. An exact-range mute, which is what the bar's Mute and the off-speaker mute plan make, writes an `UnmuteSource` too when its restore is exact: no existing region in the list it wrote (`mute_regions`, or `off_speaker_mute_regions` for an off-speaker mute, marked by `params.mute_ownership` on the record) overlaps or touches the new span. A mute that overlaps or touches one, or wrote nothing new, stays a record with no inverse. A later mute that has no inverse blocks an earlier mute's restore (`overlapped_by_unrestorable_mute`, empty `blocked_by`) unless its source span is provably disjoint; undo it in History first (a guest is told to ask the host). A later ripple cut whose removed audio overlaps the mute blocks it with `overlapped_by_later` and `blocked_by` the cut, so the cut restores first or both restore together. Off-speaker mute records written before `params.mute_ownership` existed read as ordinary mutes. A range mute's span is taken only from clips of its own source (a clip with no source id matches only clips with none); older records take the whole track. Mutes written without any record (a speaker split's lane moves) are not tracked, so they cannot block a restore. Track punches, parked recordings, take replacements, `ripple_delete_clips` and a timeline range Cut that leaves a gap have no inverse and require History Undo. A Script cut or a bar Cut on words ripples every dialogue track and writes `ReinsertClips`, so it restores. Pipeline auto-edits for `balance_levels` (`RestoreTrackLevels`), `extract_room_tone_beds` (`ClearExtractedBed`), and `fill_gate_holes` (`RestoreGateFill`) each write one typed inverse record when they change at least one track (reruns that change nothing write no record, and replacing an existing extracted bed records `inverse: null` as `history_only`). `RestoreTrackLevels` checks each track's `gain_db` and `balance_basis` against what was applied (`track_levels_changed` / `track_missing`) and restores the prior values. `ClearExtractedBed` checks each track's extracted `room_tone.path`, `room_tone_origin.file_sha256`, and that no later extraction record covers the track (`room_tone_changed` / `track_missing`), then clears the extracted bed. `RestoreGateFill` checks each track's `gate_fill` against what was applied (`gate_fill_changed` / `track_missing`) and restores the prior fill. It and `RestoreDebleed` refuse with `cleaned_file_missing` when the earlier file is gone, as in a copy, which takes only the file that each track plays. `RejoinSplit` (`rejoin_split`), written by `split_clips_at` and `approve_split`, records each split's `SplitClipPair` (`track_id`, `original_clip_id`, `left_clip_id`, `right_clip_id`, `source_id`, `split_source_sec`, `expected_gap_sec`, `original_timing`). Restore checks that the track exists (`track_missing`), both halves are still present (`split_clip_missing`, naming later `RejoinSplit` or `ReinsertClips` records that touch the split halves or seam in `blocked_by`), the halves are adjacent (`split_not_adjacent`), and their source identity, inner edges, timeline gap, `gain_db`, `bleed_restore`, `segment_ref`, sliced `timing`, and absence of another surviving clip with `original_clip_id` all match (`split_changed`); post-split mutes and outer-edge fades/trims merge cleanly into the rejoined clip. Removing a track takes its part out of every kind of inverse (`forget_track` in `edits/track_removal.py`), so `track_missing` is left for an edit with nothing to put back on another track, and for tracks removed before that was so (#1449). So Restore works for approved cuts, clip splits, source and range mutes, and those three pipeline auto-edits, and Script or bar Cuts on words, not for a timeline range Cut that leaves a gap. `AppliedEditRecord` source and seam clocks remain editorial display data. They cannot identify the removed recordings or clip occurrences. Restoring an automatic room-tone extraction does not set the per-track opt-out; explicit Remove and Extract Undo/Redo restore that intent with the bed.

`EditService.revert_applied(ids, dry_run)` plans every id under the workspace transaction before recording history. The inverse validates its own spans when the record is built: finite, nonnegative, strictly ordered. A blocked or unknown id returns a `RestoreResult` conflict as data, and `dry_run` returns `planned`. Neither writes the saved project, mute regions, archives, history entries, transcript caches, or render artifacts. Opening a document session can still initialize its normal journal and lock files before Restore runs. A record with no inverse returns a `local_restore_requires_history` conflict with this message through the service, HTTP, MCP, and CLI `--json` results.

> This edit cannot be restored individually. Use History Undo to restore the whole action. History Undo also undoes the other edits in that action. You may need to undo later actions first.

History Undo restores the stored editable snapshot for the action, including clip recording identity and transcript archives. Fetch `history_status` and pass its current `head_id` as `expected_head_id` to `history_undo` (the host's call; an agent is refused at `required`, and at `off` may undo only its own head step). A later action changes that head. Check History and choose the later actions to undo first. The Applied edit inspector's **Open History** control opens the existing tab and never starts an Undo automatically.

Speech-review confirmation has the same recovery boundary as saved cut-scope holds. `EditService.approve` returns `needs_confirmation` and `unchanged=true` only after the existing failure callback reports `RollbackOutcome.RESTORED`. UNKNOWN recovery propagates the original `UnconfirmedCutSpeech` error and makes no unchanged claim.

Automatic application evaluates the existing domain operation once on a staged copy under the workspace transaction. When every candidate is held, it returns zero without starting history or writing the project. A positive result adopts the staged editable snapshot inside the normal workspace mutation, preserving before/after history and audio bookkeeping. History Undo restores the entire applied action, including MUTE regions and pending rows.

## Occurrence Restore and exact acknowledged Undo

`RestoreClipBleed` saves one recording-bound automatic-reduction choice in the
selected clip occurrence through the existing document command and workspace
mutation. The command retains source media and other authored audio choices.
Ordinary History Undo and Redo restore its saved editable state.

The inspector's **Undo Restore** captures the Restore response's own acknowledged
History head and original project opening. A later peer edit, opening change or
occurrence lifetime change retires it. A nested stored result or the currently
visible peer head cannot create this receipt. Queued, unconfirmed and explicit
no-op replies offer no action-specific Undo.

Proxy manifest generations are derived render metadata outside editable History
snapshots. Their history-free publication preserves entries, cursor and head.
Undo can reuse a retained complete generation, but a directory left on disk does
not authorize an evicted artifact or a different manifest/project pair.

## History move results

`HistoryService.undo()`, `redo()` and `goto()` return `HistoryMoveResult`, or
`HistoryMoveRerenderedResult` when `rerender=True`, through the document
service facade. Both carry the status fields `cursor`, `total`, `can_undo`,
`can_redo`, `current_label` and `head_id`, in that order. The rerendered result
adds `preview` last, the preview render's decoded JSON object, which keeps its
own shape. The plain result has no `preview` field, so the key is absent from
its JSON rather than null.

Adapters dump the model with `model_dump()` before serializing, so the MCP
tools and the document-plane `undo_history` / `redo_history` replies keep their
existing JSON, byte for byte. A go back returns `HistoryRestoreResult`: the
same status fields, then `to_label` (the point it went back to) and
`cleared_undone`. `HistoryService.goto()` stays internal (`play_history_ab`,
suggested actions); no adapter exposes it.

Explicit transcript precorrection stores a bounded report reference on its History
step. Selecting it in Studio offers **Show correction report**; missing details
show an unavailable state with a retry read. Undo/Redo do not rerun correction or
change its stored report. See [Transcript precorrect](transcript-precorrect.md#report).
