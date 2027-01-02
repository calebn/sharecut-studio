# Agent bundle instructions

When editing **podcast_mcp** source (not only running MCP tools on episodes):

1. Follow [AGENTS.md](../AGENTS.md) and [rules/engineering-standards.md](rules/engineering-standards.md) — **SOLID/DRY**, **tests as you go**. Sharecut Studio CSS: [rules/gui-styling.md](rules/gui-styling.md). Long-running progress: [docs/progress.md](../docs/progress.md).
2. Put new behavior in **services + domain**, not in skills or MCP wrappers. The domain owns complete MUTE Restore validation before workspace history or mute subtraction; malformed archive data returns `local_restore_requires_history`.
3. Run focused tests as you work. `make test` and `make ci` are optional local mirrors; GitHub Actions is the required merge gate; the full suite runs at promotion.
4. Follow [sharecut-poteto](skills/sharecut-poteto/SKILL.md), its [Git policy](skills/sharecut-poteto/references/git-workflow.md), and its [issue claims](skills/sharecut-poteto/references/issue-claims.md) for contributor work.
5. Update a doc or skill only if a reader would now be misled; rewrite the sentence instead of appending.
6. Before adding durable storage (JSON sidecar, sqlite, host-local index), read [docs/persistence.md](../docs/persistence.md) and extend an existing store — do not invent a parallel registry.

Skills under `skills/` describe **how to operate** the toolkit on episode workspaces via MCP or CLI, plus the repo-specific `sharecut-poteto` companion for the installed native Poteto workflow. They do not replace the repo’s code standards. See [README.md](README.md) for MCP registration on any client.

When the user refers to the DAW playhead, selection, or “here”, call `get_session_state_tool` (see skill **podcast-play-audition**). Session control tools move the viewer without OS audio; `play_*` tools submit to the same `SessionSyncService` authority (`artifacts/session/sync.db`), so `get_session_state_tool` reflects them. Before playing a multitrack span to diagnose overlap or post-edit desync, call `audition_context_tool` (v2 captions + hypotheses + suggested_listen). Use `play_compose_tool` when you need a subset mix (host+guest without music).

## Timeline comments (first-class)

Review feedback lives in `review.comments[]` and is fully available over **MCP** (`add_comment_tool`, `list_comments_tool`, `get_comment_tool`, `update_comment_tool`, `add_comment_action_tool`, `set_comment_action_done_tool`, `resolve_comment_tool`, `delete_comment_tool`) and CLI (`podcast comment …`). Times are **timeline** seconds. When the user asks to act on review notes, open action items, or leave feedback for later, use skill **podcast-timeline-comments** — do not invent a sidecar or hand-edit JSON. Pass `by="agent"` / `author="agent"` (or a stable label) when the agent creates or completes work.

## Non-destructive, undoable edits (required)

All episode state changes must be **undoable** and must **never overwrite `raw/` audio**.

| Do | Don't |
|----|--------|
| Add a `*Service` method that calls `ProjectWorkspace.mutate("before …", "after …", fn)` | Call domain `edits/*` functions on a loaded project from CLI/MCP/skills without `mutate` |
| Expose that service method via thin MCP/CLI adapters | Call `save_project` / `ws.save()` for state mutations without a history snapshot |
| Batch related fixes into **one** `mutate` per user-approved step | Edit `episode.sharecut`, the `objects/` blobs or the `transcripts/` caches by hand |
| Document undo labels and the host's undo (Studio or `podcast undo`; an agent may undo only its own head step at agent review `off`, and is refused `history_undo` at `required`) in skills that mutate transcripts or edits | Re-implement snapshot logic outside `project/history/session.py` |

Words live in `objects/<sha256>` blobs that the project file and every snapshot name by reference; read and write them only through `project/transcript_objects.py` (`pack_section`, `hydrate_section`) and `project/snapshot_objects.py`, never a pydantic serializer.

Canonical implementation: [`run_mutation`](../src/podcast_mcp/project/history/session.py) (snapshot before → change → snapshot after → `ProjectStore.commit`).

GUI move feedback uses the nullable history entry from its own command reply.
Its captured document scope guards queued work, feedback, and rollback across
project switches and reopening. See [History](../docs/history.md).

History failure recovery uses the shared `HistoryCheckpoint`. Mutation callers can
consume `RollbackOutcome` through `on_failure`; external artifacts may be deleted
only on certified `restored`: raw history restoration alone does not certify editable
and render recovery. A failed registered restore downgrades `restored` to `unknown`;
secondary recovery, notification or logger `BaseException`s preserve the primary failure.
A merged save uses `LOCKED_CALL` while holding the commit lock
through capture and rollback. Pipeline progress alone does not create an undo
snapshot; `render_last_completed_step` remains stored and restorable.

Contributor detail: [docs/contributing.md § History](../docs/contributing.md#history-non-destructive-undoable-state). User/operator detail: [docs/history.md](../docs/history.md), skill [podcast-history](skills/podcast-history/SKILL.md).
