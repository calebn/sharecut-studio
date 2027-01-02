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

A successful Undo or Go back in Studio also clears the Script's strike on words a Cut removed while the new transcript is still loading.

Names and terms, other transcript settings, the word list and the expected speaker count are History steps: Undo, Redo and Go back move them like any edit. A step keeps only what the app set in the project (`setup.context`), so a setting edited by hand in `transcript_context.yaml` since then stays as written ([transcript-precorrect.md](transcript-precorrect.md)). A change made before this shipped has no step.

The browser may retain a history command briefly in its IndexedDB queue to
reserve its place relative to other edits. History commands are never replayed.
Browser ownership keeps later live sends and replay behind an active history
move until its response and cleanup settle, including sends from another tab.
If the originating tab closes, the browser releases that ownership. The
abandoned row remains ineligible for replay. If removing an inactive row fails,
that drain stops there, and a later drain tries the removal again before it
continues with ordinary edits. Browsers without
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

CLI undo and redo use the shared command progress scope. Progress stays on stderr, and their results stay on stdout. With `rerender`, undo and redo first fetch back every original the sound needs that was freed to the bucket; camera video that nothing plays stays there ([storage](gui-viewer.md#storage-sheet-originals-in-your-own-bucket)). If that fetch fails, history does not move. Without `rerender` nothing is downloaded.

## Code entry points

| Concern | Code |
| --- | --- |
| Recording steps, Undo, Redo, snapshots | `project/history/manager.py` |
| One mutation as one step | `project/history/session.py` (`run_mutation`), `ProjectWorkspace.mutate()` and `save_merged()` |
| Failure recovery | `project/history/rollback.py` |
| Files on disk, index adoption, pruning | `project/store.py` |
| Undo, Redo, Go back and diff for every surface | `services/document/history.py` (`HistoryService`) |
| Studio | `gui/web/src/commands/history.ts`, `historyAvailability.ts` |

Command line: `podcast history --help`, `podcast undo --help`, `podcast redo --help`, `podcast history-status --help`. MCP: the `history_*` tools. The agent how-to is the [podcast-history skill](../.agents/skills/podcast-history/SKILL.md).

## Storage layout

```
episode/
├── raw/                          # untouched recordings
├── episode.sharecut          # current state + history index
└── history/
    ├── index.json                # cursor + entry list
    ├── saved/                    # named snapshots
    └── snapshots/
        ├── abc123.json           # editable-state snapshot (compressed)
        └── def456.json
objects/                          # word and combined blobs the project and its snapshots name by sha256
```

A snapshot holds the editable layers: sources, the timeline (tracks, clips and, with video, cameras and program), editorial decisions, transcripts, mix, social clips, the podcast listing, comments, the render cursor, the project name, the ingest alignment locks and the refine and align sign-offs. Words are stored by reference, so a step that leaves the transcripts unchanged adds no blob. Under `project_commit_lock`, a native `run_mutation` commit reuses the post-mutate `timeline` JSON and packed transcript section built for `record(after)` once inside the immediately following `save_project` (`models.project_format.reuse_commit_artifacts`), and history index writes serialize `ProjectHistory` through `history_json_dict`. Pipeline run logs, review versions and editor layout preferences such as the panel height are not undoable state.

- From project format `2.31` snapshot files are compressed and keep the `.json` name. Older plain files still open, and opening never rewrites one. `podcast episode cat --project PATH --snapshot ID` prints a step or snapshot without reading `objects/`.
- History keeps up to 400 recent steps. Pruning removes only the oldest undo steps, keeps adjacent `before …` / `after …` pairs together and never removes a redo step, so the history can exceed the limit, for example with a long redo tail. While a second project file is in the folder, the files of pruned steps stay, because that file may name them.
- A linked `history/`, `history/snapshots` or `history/saved` folder still works for editing, but another project may use the same files, so no prune, orphan sweep, saved-snapshot purge or rollback deletes a snapshot through the link.
- A project with no `history/` folder, such as a duplicate or a copy made without it (keep `objects/`, which the project needs to open), starts a new history. A `history` link to a drive that is not mounted still counts as present, so that history is kept. If single snapshot files are missing, editing still works, and an Undo or Redo to a missing step is refused (`history_step_missing`) and changes nothing.
- A project whose saved history is empty adopts `history/index.json` only when the index's current step matches the saved project. An index left ahead by a save that never landed is ignored with a warning. An index with more than that is what a downloaded copy (**Download a copy**, which has no history) finds when it is put back over the episode's folder: its current step is kept as below. A new episode in a folder with an old history was created after those steps and snapshots, so nothing is listed.
- When `episode.sharecut` itself is damaged, the newest step that can be read can become the project file again: **Restore from History** on Studio's page for the failed load, `POST /api/project/restore-file` or `podcast episode restore-file --project PATH` (`project/damaged_file.py`). The damaged file stays beside it as `episode.sharecut.damaged-<time>`. With a damaged index too, the step files make up the history in the order they were written, without their names. A step that could not be read stays as the snapshot **Another version of this episode**. A step does not hold the setting for assistants' edits (it goes back to asking), the render artifacts, or which originals are only in the bucket: when an original of the episode is not on this computer and the sync ledger has it, the storage setting comes back from there, and the next sync records those copies.
- An index that is more than one commit ahead of the project, or that shares no step with a project that has steps, means that another project file came back: an older one from a synced folder, or a copy that was edited on another computer. One rule holds for all of them: the index's current step and its saved snapshots are listed when the project has not passed or listed them (a step that is undone does not count as passed), they are not older than the episode, and their file is there. So a snapshot that was deleted does not come back with an older index. The step is listed as the snapshot **Another version of this episode** (author `system:found-in-history`, the step's own file in `history/snapshots`). Saved snapshots are listed also when the last commit never landed. A version found before is dropped from the list when it is a step of the new one, unless somebody renamed it, and one that went a separate way keeps its own name (**… 2**). Nothing is written until the next commit, and the sweep and the history limit keep the file. While a second project file is in the folder nothing is listed, because nothing is swept then. Studio shows a notice with **Show in History** (`stage/frame/LostVersionNotice.tsx`).

See [episode-format-v2.md](episode-format-v2.md) for the canonical project layout.

### Review versions are not history steps

A published review version is made once, like the feed's guid, and is not undoable. Undo, Redo and go-to-step restore the review comments from the snapshot and keep the project's review versions and active choice. A change that touches only review versions records no step once History has an entry. What is saved without a step stays too, whichever way History moves: an approved suggestion whose write records no step (a file, a pipeline run) stays approved, and a social clip keeps its exported file where the step holds the same start, end and title, and has it again after a Redo of the step it was exported at, unless a later export has replaced that file, also one at a step that a new edit dropped (`project/history/unstepped_facts.py`). Older histories may hold `after publish review version` rows that change nothing; Undo and Redo pass over them, and they stay in the History list.

## What makes a step

- Each timeline or content edit is one step. So is a multi-track Cut or Mute, a ripple, an approval batch, a speaker split, a speaker lane merged into another, a record land, a transcript replacement pass, a word timing adjustment and a ducking apply ([envelopes.md § Ducking](envelopes.md#ducking)). Approving several held agent commands records one step per command that writes History, not one for the batch. A single change that is cancelled, refused, stale or a no-op adds no step of its own; a cancelled pipeline run keeps the steps it had already recorded.
- An automatic re-cut by the video director, and the sound of b-roll that follows its picture, are part of the edit's own step, and Undo never runs the director again.
- One Undo takes back the video segments of one recorded take that landed with no other History step in between (preview renders aside), and Redo brings them back; each keeps its own History row. A segment that landed after another step undoes on its own ([recording-session.md](recording-session.md)).
- A pipeline run records its starting state if it differs from the current step, then one step per changed state.
- Each done or waive on the transcript or alignment check that changes the record is one step (`stamp_review_gate`), written by whoever signed off; a call that changes nothing records none.
- A step whose only change is a sign-off edits no audio, so reviewer approval and exported files keep their basis. When a run reset or waived its own sign-off (after `align_tracks` or precorrect, or in an unattended run), Undo goes past that step to the edit under it, Redo brings it back with that edit, Studio's History does not list it, and after an Undo it records nothing, so Redo survives. A run that reset a person's sign-off records a step that Undo takes back.
- Go back and Undo restore the sign-offs of the step. For a check the step holds no sign-off for, an older build's status file counts, if the episode has one ([persistence.md](persistence.md)). The preview names a check that changed, without its notes.
- When two writers change one sign-off at once, the one already saved wins.
- When a save merges another request's change into a long job, History records `after merging concurrent edits`. When another writer undid or redid state independent of the active job (such as a comment, a video edit, or a fader during an audio-only step), the save merges onto the moved state and records one clean step so a later Undo never resurrects the undone edit. An Undo or Redo that changes an input facet the active run depends on stops an in-process Studio job immediately and attaches an `invalidated_run` notice with rerun details (and an external process run refuses to save its stale result with `merge_conflict`). If the job's base history entry was pruned or truncated, the save still conflicts (`history.lineage`) and asks to be run again.

## Undo, Redo and stale audio

Undo, Redo and Go back mark stale only what the move changed. A stem stays fresh when the move left its track unchanged, and `play processed:*` renders a stale track on demand. On Undo and Redo, `rerender=true` (`--rerender`) rebuilds stems and premix after the move is saved; if that render fails, the move stays saved, so re-render the preview instead of repeating the move. With `rerender`, audio originals freed to the bucket are fetched back first ([storage](gui-viewer.md#storage-sheet-originals-in-your-own-bucket)), and if that fails history does not move. Undo does not change exported files: re-run the pipeline from the step you need (for example `assemble_timeline`) to refresh `artifacts/` and `export/`. If a pipeline run, preview render, or export is running when Undo or Redo changes an input it depends on, an in-process run is stopped right away and the move reports `invalidated_run` (host-only) so the user can rerun cleanly.

Undoing a de-bleed step brings back its earlier settings and bypass flag, and a rerender rebuilds the audio from the untouched sources.

### Deleted camera video stays deleted

The host can delete a recorded camera file that the project does not use, although earlier history steps still name it. Undo, Redo, go-to-step and go back leave out a recorded camera file they would bring back that is no longer on this computer, and remove its camera too if that camera has no other file ([recording-session.md](recording-session.md)).

## Guarded undo and redo (expected head)

The guard compares the history head the person (or agent) saw with the server's head when the move runs. Each step has its own id; `head_id` names the current one, and a history with no step yet has the head `root`, so "I saw an empty history" is checked like any other head. A move refused as stale changes nothing.

| Surface | Expected head | Refusal |
| --- | --- | --- |
| Document plane `UndoHistory` / `RedoHistory` over HTTP (host GUI, guest editors) | `payload.expected_head_id`, **required** | Missing or empty: refused as invalid. Stale: HTTP 409 `history_stale` |
| Guest remote MCP `guest_submit_document_command` | `payload.expected_head_id`, **required** | Missing or empty: invalid params. Stale: an error saying `Did not undo: …` |
| MCP `history_undo` / `history_redo` | `expected_head_id`, optional | `history_stale` |
| CLI `podcast undo` / `redo` | `--expected-head ID`, optional | exit 1 |

Studio and guests always name the head, because an edit their tab has not received must not be the one reverted. MCP and CLI moves without one move whatever is latest, which a script or the host person may mean. For Undo and Go back, preview renders recorded after the named step, with the cursor at the latest entry, do not make the move stale: a mix refresh that lands behind an edit is not a new edit. Neither is what an export noted down, or a sign-off that a run reset or waived by itself (`history.OWN_STEPS`): Undo goes past it, Redo brings it back with the edit under it, and Studio's History doesn't list it (`podcast history list` and `history_list` do). Redo compares the head exactly. Guests receive the real head but no history labels or params, which can hold local paths.

## Whose step a guest can move

Every step records its author (the host, an agent by name, the system, or a share guest), and Undo records who took it back; a step an older build wrote has neither. A guest's Undo takes back only the step they wrote, and their Redo brings back only a step they undid; automatic preview renders are passed over. A host edit, another guest's step, a comment or suggestion decision by someone else, a pipeline step, a merge step or a step with no author blocks, because history cannot skip a real step without removing it too. When the host undid a guest's edit, the guest cannot redo it. A refusal says "There is nothing of yours to undo. The latest change is someone else's." (`nothing_of_yours_to_undo`) or "There is nothing of yours to redo. Redo brings back only what you undid." (`nothing_of_yours_to_redo`).

Go back and the snapshot commands stay out of guest reach: a go back rewinds everyone's steps, and snapshots belong to the host's history log. A guest cannot restore alone a cut or mute that only History Undo can bring back.

The host's Undo and Redo may take back a guest's edit or comment, and when the host made that move in Studio it announces "Undid a guest's change." or "Redid a guest's change.". History shows an agent's step as "by Claude Code", "by Cursor" or "by AI assistant", and a step made through a share link as "by Maya", or "by AI assistant for Maya" when the assistant on that link made it. The name is the one presence or the comment showed when the step was made, kept with the step (`link_writer` in its params), so it stays after the link is off. A step without one takes the name of the link's other steps when they all have the same, else "a guest". `history_list` gives it as `guest`. Guests get no History rows, so they see none of these names. Holding an agent command is its own step. When approving it records a History step, one Undo takes the command back and returns the pending item; writes that record no step, such as clearing a review approval, are not undone ([session-sync.md](session-sync.md)).

## In Studio

Undo and Redo (transport, History tab, Mod+Z / Mod+Shift+Z, two-finger tap, menus, Commands and shortcuts, Inspector sheet) all give the same answer for a given role: Viewer and Commenter are told it needs Editor access, and a press the tab already knows cannot run is not sent and says why ("Nothing to undo"; on Home with no project open it stays silent). A guest is then told "There is nothing of yours to undo." or "redo". Each move says which step it took back or brought back, so a screen reader hears it with the toast closed. A failed Undo is announced, and history refusals are told once and never filed in **Needs attention**.

**Toast Undo.** A toast offers Undo for its own change only while the head is that change, or is still the head the tab showed when the toast appeared. If another edit landed first, the server refuses and the toast says "Can't undo: the project changed since. Nothing was undone." A page that never opened History skips the delta's `history_groups` and `history_entries` rows it cannot line up, so the head still lands without a refetch. A merged toast ("3 cuts") undoes its steps newest first and, if it has to stop partway, says how far it got ("Undid 1 of 3."); they stay separate steps, so Redo takes one press each. A toast whose change was undone from the keyboard or History reads "Undone" instead, until a Redo brings it back; a merged toast partly undone that way is dismissed. Replace and Replace all offer that toast Undo, except a replacement that was queued. A word timing change offers no Undo of its own: use Undo or History.

**Pressing while something saves.** A tab's own moves run one after another, so pressing Mod+Z twice quickly undoes two changes. A press made while edits are saving waits for them, says "Undo runs after save" (a toast shows "Undo ready after save"), and then, unless it is a toast's Undo (which still means its own change), reverts the edit you just made. When that save lands, or the press waits behind your own earlier move, it does not adopt a change someone else made meanwhile: the server refuses the press. Saves that begin after the press are not waited for, and a project reopened during the wait refuses the press. A press queued behind a refused move keeps the head it was pressed on, unless one of your saves has since moved it, so it is refused too if that head is stale.

**Selection after Undo.** This tab's Undo of a range or words Cut, or of a Split made on them, selects the range again if nothing else has been selected since and the range still fits the timeline.

**Stale fade drafts.** A fade drafted before an Undo that changes that clip's fades arrives is refused, leaving history and redo steps as they are; a fresh gesture saves.

## Going back and snapshots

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

A camera file keeps a place that its sound, a timecode or a person gave it since the target, where the target has none or only the one from the record room's clock ([video-editing.md](video-editing.md), `edits/camera_places.py`). A place of that kind in the target comes back as it was. `camera_places_kept` in the preview counts the files, and Undo returns to the moment before as always. The diff and the preview say "camera files changed" only when a source's video record, or the storage record of a source with video, differs, so new audio alone does not count.

Refusals: `history_stale` when the head moved since the caller looked ("Did not go back: …"), `history_job_running` while a pipeline run, a final render, an export or a history move's re-render holds its merge base ("Wait for the pipeline run or export to finish, then go back."), `history_already_here` when the project already matches ("The project already matches this point.") or differs only in places that cameras keep ("Nothing else changed since this point, and Wide keeps its newer place. If that's off, sync it again or set its offset in Video, Cameras."; the preview has the same words in `already_here_reason`), `history_entry_not_found` and `snapshot_not_found` (also when a snapshot file is missing or unreadable, or a deleted snapshot's ten-minute undelete window has passed). Like the guarded Undo, the head check tolerates the app's own steps (`render_preview`, what an export noted down and a run's own sign-off) recorded after the expected head (`history.manager.require_edit_head`), so a mix refresh that lands while the preview is open does not make Go back stale. The step's own audio bookkeeping is skipped (`operation == "restore_history"`): `mark_history_move_stale` marks each changed track once. MCP `history_restore_tool` needs exactly one of `entry_id`, `snapshot_id` or `snapshot_name` (`history_restore_target_required`). When pruning has removed the first step, the History root row reads "Before <oldest step>"; otherwise the oldest `before …` entry is named "the start of the episode". Merging two copies keeps snapshot names unique by adding " 2", " 3"; a copy made without history drops snapshot-only history too.

Snapshots are bookmarks, not steps. `SaveSnapshot {name, entry_id?}` copies the current state (or that step's state) to `history/saved/<id>.json` and adds a `ProjectHistory.snapshots[]` row (`id`, `name`, `created_at`, `author`, `entry_id`, `snapshot_file`, `deleted_at`). It adds no step, never cuts the redo tail, and tail cuts leave it alone, so a snapshot outlives the step it was taken at. Names are 1 to 80 characters, trimmed, and unique ignoring case (`snapshot_name_taken`). `DeleteSnapshot` sets `deleted_at`; `UndeleteSnapshot` brings it back within ten minutes, and the first snapshot saved after those ten minutes purges the row and its file. Project format 2.14 added the field.

In Studio every History row is a button. Pressing one previews it (the current step's row opens no preview, and while viewing it returns to now): the banner reads "Viewing: <step> · <age>", offers "What's different" (from `GET /api/history/preview`, host only) and warns when undone steps would be cleared or comments made since would go away. On a phone the History sheet closes into the banner. The preview response carries the target's `view` (a full `ProjectView` projection of the snapshot applied to a copy), and the store shows it in the Timeline and Script while keeping the live `history`, `meta`, `render_status` and path (`state/historyPreviewSlice.ts`). Edits are judged against the live project (`projectEditBasis`), and a module gate (`utils/historyPreviewGate.ts`) makes every `shareMode` edit, suggest, comment and mix permission false, so drags, faders and typing are off. `execute()` refuses every mutating command with "You're viewing an earlier point. Go back to this, or Return to now." (Undo and Redo show it as their reason), and `submitDocumentCommand` refuses any non-replay document command with `history_previewing` as a backstop. Play is disabled with "You're viewing an earlier point. Return to now to play." and opening a preview pauses playback: the verdict's proxy playback of the preview is not built, because the proxy transport checks its manifest against the server's current basis. **Go back to this** sends the newest head this tab knows of: its own saves that landed after the preview opened move it forward (`headLandedSince`), and a change from someone else refreshes the preview and its head. A second press while the first is in flight does nothing. **Return to now** (or Escape once the History sheet is closed) ends the preview. The Snapshots section sits above the steps, and **Save a snapshot…** (or **Save this point as a snapshot** while viewing a step, which saves that step) opens the name form prefilled "Snapshot N"; while viewing a snapshot it is disabled because that point is already saved. A failed save or rename keeps the form and the typed name. A snapshot row's **Go back to this…** opens the same preview; only the banner commits. Snapshot commands are history commands: they need the live connection and are never queued offline. Guests never see snapshots or the preview.

## Branching

If you undo and then make a new edit, the steps after the current one are discarded, as in any undo stack.

## For contributors and skill authors

When adding MCP tools, CLI commands or agent skills that change episode state:

- Route undoable work through `ProjectWorkspace.mutate()` (see [contributing.md § History](contributing.md#history-non-destructive-undoable-state)).
- Domain logic stays in `edits/`; services own `mutate` labels; adapters stay thin.
- Skills should document which tool to use for batch undo (for example `apply_transcript_cleanup_tool`) and when the host calls `history_undo` (an agent cannot by default).

Agent entry points: [.agents/INSTRUCTIONS.md](../.agents/INSTRUCTIONS.md), [.agents/rules/engineering-standards.md](../.agents/rules/engineering-standards.md).

## Removed transcript words

Undoing a cut restores the active words it removed. Undoing a boundary expansion restores the prior word archive, and Redo restores the expanded words. An edit that changes the audio and leaves a pending remove or mute proposal with no audio to act on retires it, and Undo brings it back.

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

## Individual Restore and whole-action Undo

### Decision: Restore an automatic edit where it took effect

<!-- decision
id: D-restore-automatic-edits-in-place
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #3114 owner decision: https://github.com/calebn/sharecut-studio/issues/3114#issuecomment-7442782433
enforced-by:
- tests/test_applied_edit_restore.py::test_one_mute_record_restores_identically_on_web_mcp_and_cli
- tests/test_applied_edit_restore.py::test_balance_levels_restore_parity_and_idempotent_rerun
- tests/test_applied_edit_restore.py::test_extract_room_tone_beds_restore_parity_conflicts_and_consecutive
- tests/test_applied_edit_restore.py::test_fill_gate_holes_restore_parity_conflicts_and_consecutive
-->

Select a restorable automatic mute on the affected timeline track and choose
**Restore** in the Inspector. For automatic level balance, gate fill or room-tone
extraction, follow the stage summary to the affected Track Inspector.

Studio, the CLI and MCP must restore the same saved state for that edit and
preserve later unrelated work. Refuse a conflicting Restore rather than guess.
Use History Undo for manual timeline cuts that leave a gap, ripple deletes
without an exact inverse and speaker-split lane moves. A [Script cut](daw-editing.md#decision-a-script-cut-ripples-every-dialogue-track-and-a-timeline-range-cut-punches)
records the clips needed to restore its span.
Measure project size and save and reopen times before compacting undo data.
Any smaller representation must still restore the edit exactly.

Restore puts back one applied edit without undoing the others. It works for approved cuts, clip splits, source and range mutes, Script or bar Cuts on words, and the level, room-tone, gate-fill and de-bleed pipeline edits. It does not work for a timeline range Cut that leaves a gap, track punches, parked recordings, take replacements, or a mute that overlapped or touched another mute: use History Undo, which restores the whole action (including its other edits, after undoing later ones). Restore also refuses when a later edit changed what it would put back, naming what to restore first where there is one; otherwise use History Undo or leave the later change. A refused or dry-run Restore writes nothing. `edits/edit_log.py` plans it. With agent review off, an agent restores only edits it applied.

A ripple cut that named a music track also opens the time there again. When later edits put that music out of step with the cut, Restore refuses and says what to move first, or to use History Undo. Restoring an automatic room-tone extraction does not opt the track out of extraction. Only an explicit Remove opts it out, and Undo and Redo restore that choice with the bed.

After a Restore of automatic bleed reduction in a clip, **Undo Restore** undoes only that Restore: a later edit or reopening the project retires it.

### Decision: Every automatic edit can be restored on its own

<!-- decision
id: D-restore-each-auto-edit
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #3114, #3122 owner: "individually undoable from the UI in the edit point"
enforced-by:
- tests/test_applied_edit_restore.py::test_one_ripple_record_restores_identically_on_web_mcp_and_cli
-->

An automatic edit can be restored on its own at its edit point, outside undo history, by one operation shared by Studio, MCP and CLI. The cases above that Restore refuses fall back to History Undo.
