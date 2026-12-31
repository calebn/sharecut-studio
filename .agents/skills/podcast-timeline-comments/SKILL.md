---
name: podcast-timeline-comments
description: >-
  Add, list, update, resolve, and check off timeline review comments and action
  items via MCP or CLI. Use when leaving feedback notes, edit TODOs from
  reviewers, or working open comments as a work queue. For notes about
  transitions, leave-a-beat, or clean handoffs, follow podcast-inaudible-cuts
  Narrative handoffs (suggest_handoff_cut_tool) — not raw word→word ripple.
---

# Timeline comments

Comments live in `review.comments[]` on the episode project. Times are **timeline seconds** (session/deliverable clock), like chapters — not source-media time.

Prefer **MCP tools** when operating as an agent. CLI mirrors the same `CommentService` mutations (all undoable by the host in Studio or the CLI).

## MCP tools (first-class)

| Tool | Purpose |
|------|---------|
| `add_comment_tool` | Create instant or span; optional `track_ids`, `action_texts` (string lists); `edit_decision_id` for the unique Ask thread on a pending cut |
| `list_comments_tool` | Sorted by `timeline_start`; `include_resolved=false` or `open_actions_only=true` for queues |
| `get_comment_tool` | One comment by id |
| `update_comment_tool` | Body / tracks / timeline anchor |
| `add_comment_action_tool` | Append an action-item TODO |
| `add_comment_reply_tool` | Append a flat reply under a comment |
| `set_comment_action_done_tool` | Check/uncheck; pass `by` (use `"agent"` when the agent finishes work) |
| `resolve_comment_tool` | Resolve or reopen (`resolved=false`); pass `by` |
| `delete_comment_tool` | Remove (undoable) |

Identity: always set `author` / `by` to a stable string (`"agent"`, human name, or email). No auth yet — these fields are the audit trail. A host agent's comments and replies are credited `agent:<slug>` whatever `author` it passes, and a named agent may update or delete only its own; at agent review `required`, resolving or checking off an action is held for the host (`pending_host_approval`).

One **Ask thread per pending decision**: pass `edit_decision_id` on the first `add_comment_tool`. Later notes use `add_comment_reply_tool` — a second root with the same id is rejected. Approve/Reject does not auto-resolve. In Sharecut Studio the pending inspector shows that thread (selecting the comment while the cut is still pending opens Pending, not the generic comment inspector).

## CLI

```bash
podcast comment add --project episode.sharecut \
  --author agent --start 12.5 --end 20 --body "Trim the intro" \
  --tracks host --action "Cut filler"

podcast comment list --project episode.sharecut --open-only
podcast comment list --project episode.sharecut --open-actions
podcast comment get --project episode.sharecut --id <cid>
podcast comment update --project episode.sharecut --id <cid> --body "…"
podcast comment add-action --project episode.sharecut --id <cid> --text "Re-check levels"
podcast comment reply --project episode.sharecut --id <cid> --author agent --body "Fixed in history #N"
podcast comment done --project episode.sharecut --id <cid> --action-id <aid> --by agent
podcast comment resolve --project episode.sharecut --id <cid> --by agent
podcast comment delete --project episode.sharecut --id <cid>
```

## Agent work-queue workflow

When the user asks to “work the comments”, “clear review feedback”, or similar:

1. `list_comments_tool(project_path, include_resolved=false)`  
   and/or `open_actions_only=true`
2. For each open comment:
   - Seek/play: `play_audio_tool` or session tools at `timeline_start`–`timeline_end` (timeline clock)
   - Optional: `get_session_state_tool` if the user said “here” / playhead
3. Act with the right edit skill (cut, tighten, FX, transcript fix, …)
   - Host notes about **transitions / “clean up the handoff” / “need a beat”** → follow **podcast-inaudible-cuts** § Narrative handoffs (`suggest_handoff_cut_tool` → mid-silence ripple with `use_inaudible_opt=false`). Do **not** word→word ripple with default absorb.
4. `set_comment_action_done_tool(..., by="agent")` for each finished TODO
5. `resolve_comment_tool(..., by="agent")` when the whole note is addressed
6. If something was wrong: the host undoes it in Studio or the CLI; an agent deletes or edits its own comment

### Leave feedback as an agent

When the user asks you to note something for later (or for a human):

1. Prefer anchoring with `search_transcript_tool` → use match **`timeline_start` / `timeline_end`**
2. `add_comment_tool(project_path, body=…, author="agent", timeline_start=…, timeline_end=…, track_ids=["host"], action_texts=["Cut this"])`
3. Confirm in the DAW Comments tab / markers after project reload

A comment changes no audio, so an agent's comment is saved at once; any edit an agent makes from a comment's action waits for host approval at agent review `required` and applies at once at agent review `off` (the default).

### Comments from Align tracks

Pipeline `align_tracks` writes comments with `author` `Align tracks` where a gate opened partway into a word, so its start reached only another mic (#1059). Ids start `onset-`, one per clipped word, spanning where the missing part reached the other mic to the opening: listen to the speaker's track and the named mic, then re-record, edit around the word, or resolve with `by`. Don't delete them to clear the queue: an open, unanswered one comes back on the next `align_tracks` run while the audio still shows the gap. A resolved, replied or ticked one stays as it is and is never duplicated. See `docs/timeline-comments.md` § Comments from Align tracks.

## Anchors

- Empty `track_ids` = session-wide (whole mix)
- One or more track ids = scoped to those tracks
- Instant: omit `timeline_end` (or equal to start)
- Span: `timeline_end` > `timeline_start`

Every ripple that removes time (`ripple_delete`, ripple trims) automatically remaps comment (and chapter) anchors — no separate remap call.

## Review mix versions

Before inviting guests, freeze a mix: `publish_review_version_tool` / `podcast review publish-version --label "…"` (from your terminal at either agent review setting the CLI is refused when it would move links, so call `publish_review_version_tool` with `set_active=false`, then `set_active_review_version_tool`, which waits for the host). New comments stamp `review_version_id` while that version is active. Publishing refuses a project with no mix yet (`no_mix`; `render_preview` / Refresh first), a stale premix (`stale_mix`, same fix) and, while a premix exists, a master not mastered from the current premix (`stale_master`; export first, or publish the premix); an episode with only `mastered.wav` publishes it as-is. At either agent review setting `set_active_review_version_tool` and `clear_review_approval_tool` wait for the host: the reply is `pending_host_approval`, so stop and do not retry. At either setting an assistant's `publish_review_version_tool` is refused unless `set_active=false` and existing review links would not play the new version: with a version active, publish with `set_active=false`, then ask for it with `set_active_review_version_tool`. The MCP tool returns the code as `error_code` in its structured error result, and the CLI ends its stderr message with `(code no_mix)`.

Share: `podcast review share --role commenter --base-url https://host:8765` (the link follows the latest published version; `--version <vid>` or `--pin` freezes it; a link you make has your limits for anyone who holds it, and you are not shown the URL of a link a person made, so ask them for it) → `/r/fantastic-acoustic-whale` (coolname slug; see [share-tokens.md](../../../docs/share-tokens.md)). Pass `--listen` (or `--kind listen`, or MCP `listen=True` on `create_review_share_tool`) to mint/return the episode's tracked Viewer Listen link pinned to the current mastered export, `podcast review update-listen-link --project ... --token ... [--version <vid>]` (`update_listen_link_tool`) to repin it after a new export (or pass a prior `version_id` to roll back; filter via `list-shares --tracked/--older`), and `podcast review pause-share --project ... --token ... [--resume]` (`set_review_share_paused_tool`) to pause or resume live updates on an unpinned review link without revoking it. A pause fails with `share_pause_audio_unavailable` when the link's audio cannot be saved; tell the host the link was not paused and pass on the reason in the message. A link paused while a recording is missing or freed to a bucket has no saved proxy audio, so its web timeline does not play until the recording is back and the link is resumed and paused again. A premix saved at pause is still served. Prefer relay + `podcast tunnel` ([host-online-relay.md](../../../docs/host-online-relay.md)). Bind with `--host 0.0.0.0` only for LAN-only sharing; revoke with `podcast review revoke-share`. `--role` is Viewer, Commenter (default; comments and Suggest cut) or Editor (also edits and approves suggestions); every role opens Sharecut Studio. Default link shares stay **login-free** for comments. `--kind record` mints studio `/rec/` links; live comments during REC/PAUSED use the record Comment command (not this review share).

At either agent review setting the host MCP refuses an assistant `update_listen_link_tool`: ask the host to use **Update link** in Studio for the current export; a chosen `version_id` is the host's from the command line. Do not run `update-listen-link` to get past a refusal. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal. Making a link is not refused (owner, 2026-12-24), and `create_review_share_tool` without a `version_id` publishes a review version when none has its mix on disk, even where `publish_review_version_tool` with its default `set_active=true` would refuse an assistant.

To let an **agent** use the same powers as the share recipient, add `--with-mcp` to the role the agent needs. CLI prints `MCP URL` (`{base}/mcp/{token}/mcp`). See skill **podcast-remote-mcp**.

## Related skills

- **podcast-remote-mcp** — connect Cursor/remote MCP to a share token
- **podcast-play-audition** — listen at the comment time
- **podcast-edit-natural-language** — cuts / ripple from feedback
- **podcast-history** — undo a mistaken resolve or delete
- **podcast-open-gui** — show Comments tab / pins to the user

## DAW

Local viewer: Comments tab, pins, a Comments tab with a comment field (no comment mode). Same data via `POST /api/comments`. Docs: [docs/timeline-comments.md](../../../docs/timeline-comments.md).

Studio range Comment opens a draft with exact timeline islands and destination
lanes. Preserve stored `timeline_spans` when handling such a comment; its flat
start/end fields describe only the display envelope.

Whether an agent's edit waits for the host or applies at once depends on the host's setting; see **podcast-edit-natural-language** (Waiting or applied) and check `status` in each reply.
