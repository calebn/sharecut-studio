---
name: podcast-history
description: >-
  Navigate non-destructive edit history with undo, redo, and manual snapshots.
  Use when reverting tighten edits, track changes, or pipeline tweaks without
  touching raw audio files.
---

# Edit history (undo / redo)

## Principles

- **Raw audio** in `raw/` is never modified.
- **Editable state** (tracks, transcripts, `edit_decisions`, `social_clip_candidates`, envelopes, chains) is snapshotted under `history/snapshots/`.
- Undo restores a prior snapshot; redo moves forward on the stack.

## CLI

You may run `history list` and `history snapshot save`. At agent review `required` `snapshot rename` and `delete` are held for the host, and `undo`, `redo` and `restore` are refused, as `history_undo` / `history_redo` are. At `off` `restore` is still refused, `undo` / `redo` move only your own step, and `snapshot rename` / `delete` change only your own snapshots. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal.

```bash
podcast history list --project episode.sharecut          # entry ids and saved snapshots
podcast history restore --project episode.sharecut --step ENTRY_ID
podcast history restore --project episode.sharecut --snapshot "Before risky change"
podcast undo --project episode.sharecut --rerender
podcast redo --project episode.sharecut
podcast history snapshot save --project episode.sharecut --name "Before risky change"
podcast history snapshot rename --project episode.sharecut --snapshot "Before risky change" --name "Rough cut"
podcast history snapshot delete --project episode.sharecut --snapshot "Rough cut"
```

Going back (`restore`) is one new step: one `podcast undo` returns to the moment before, and the steps in between stay in History. Steps already undone are cleared. It refuses with `history_job_running` during a pipeline run and `history_already_here` when nothing would change. It has no `--rerender`: run `podcast render-preview` afterwards when you need to hear it. Snapshots are named bookmarks of the current state: they add no step, survive later edits, and names are unique ignoring case.

Go back, undo and redo stale only the stems the move changed (content-addressed hashes, #424); `play processed:*` segment-renders a stale track (fast A/B), and unchanged tracks keep playing their stem. Pass `rerender=true` / `--rerender` only when you need full stems or premix.

## After undo

For a failed mutation, raw history restoration alone does not certify editable and render recovery. A saved unchanged-project assurance requires the registered restore to finish. A failed restore reports an unknown outcome and preserves the original failure; reload the canonical saved project before continuing. Recovery, notification and logger interruptions cannot replace the original error or authorize deleting review media.

Re-render if needed:

The host's command; an agent uses `pipeline_run`.

```bash
podcast pipeline run --project episode.sharecut --from assemble_timeline
```

## MCP

- `history_list`, `history_undo`, `history_redo` (`rerender=true` optional; stales only the stems the move changed). At agent review `required` an agent cannot move the host's history head: undo, redo and restore answer `actor_not_permitted` for it, so the host does them in Studio or the CLI. At agent review `off` an agent may undo or redo only its own head step (restore stays refused), and an agent withdraws its own pending proposal with `reject_edits_tool`.
- `history_restore_tool` (exactly one of `entry_id`, `snapshot_id` or `snapshot_name`; optional `expected_head_id`): go back as one undoable step, then call the render preview tool yourself
- `history_snapshot_save_tool`, `history_snapshot_rename_tool`, `history_snapshot_delete_tool`, `history_snapshot_undelete_tool`: named snapshots (an agent may save one; rename, delete and undelete are held for host approval at agent review `required`; at agent review `off` an agent renames and deletes only snapshots it saved itself, and may undelete any deleted snapshot)
- A done or waive on the transcript or alignment check is its own step, so Undo takes the sign-off back.
- To undo only the change you inspected, pass `expected_head_id` (the `head_id` from `history_status_tool`) to `history_undo` / `history_redo`, or `--expected-head` to `podcast undo` / `redo`. If someone else's edit landed since, the call refuses with `error_code` `history_stale` and nothing moves; re-check `history_status_tool` before retrying. Without it, the tool undoes whatever is latest, which the host's CLI and scripts may do on purpose (an agent is refused at agent review `required`; at agent review `off` it may undo or redo only its own head step). A history with no entry yet reports `head_id` `root`. The document-plane `UndoHistory` / `RedoHistory` commands (GUI, guests) always require `expected_head_id`.

See [docs/history.md](../../../docs/history.md).
