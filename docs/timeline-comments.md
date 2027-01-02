# Timeline comments

Review feedback anchored to the **session/timeline clock** (what listeners hear on premix/review), stored in `review.comments[]` on `episode.sharecut`.

Agents treat comments as a **first-class work queue** via MCP (preferred) or CLI. Skill: `.agents/skills/podcast-timeline-comments/`.

## Model

| Field | Meaning |
|-------|---------|
| `timeline_start` / `timeline_end` | Instant when end is null/equal; span when end > start (display envelope when `timeline_spans` is set) |
| `timeline_spans[]` | Optional exact disjoint `RangeInterval[]` (max `1,000`) for multi-interval selections |
| `track_ids` | Empty = session-wide; otherwise one or more track ids |
| `author` | Display identity (string; no auth yet) |
| `action_items[]` | Checkable TODOs with `completed_by` / `completed_at` |
| `replies[]` | Flat thread (`id`, `body`, `author`, `created_at`) |
| `resolved` / `resolved_by` / `resolved_at` | Whole-comment done state |
| `review_version_id` | Optional stamp when a review mix version is active |
| `edit_decision_id` | Optional link to one pending `EditDecision` — **at most one thread per decision** |
| `source_anchors[]` | Underlying `(track_id, source_id, source_start, source_end)` anchors (max `256`) resolved through `SessionTimeline` across cuts, moves, inserts, and undos; repeated plays (such as teasers) stay at the placed spot |
| `anchored_revision` | Project revision stamp when `source_anchors` were recorded |
| `audio_removed` | `true` when cuts removed all anchored source audio; comment stays pinned at the cut point until undone or resolved |
| `time_mentions[]` | Source-anchored standalone `m:ss` / `mm:ss` / `h:mm:ss` timestamps in comment or reply text (`reply_id` null for root, reply id for replies), updated live across edits and marked `audio_removed` if cut |

- **Body limit:** `COMMENT_BODY_MAX = 8000` (`edits/comments.py`).
- **Guest idempotency (`comment_id` / `reply_id`):** Guest `POST /api/review/{token}/comments`, `POST /api/review/{token}/comments/{id}/replies`, `guest_add_comment`, and `guest_add_reply` accept an optional 32-lowercase-hex key (anything else returns `422`). Stored ids become `g-{share id}-{key}` so guests cannot collide with or read host comments. Repeating a key under the same guest returns the original item with no duplicate history/notice (changed body/anchor is ignored); another guest repeating it is refused, and `reply_id` is scoped to its parent comment. Guests toggle action items via `POST /api/review/{token}/comments/{id}/actions/{aid}/done` / `guest_set_action_done`.
- **History-step anchoring (`times_head_id`):** `AddComment`, `AddReply`, guest comment/reply REST, `guest_add_comment`, and `guest_add_reply` accept optional `times_head_id` (`history.head_id` from `guest_get_project` or review snapshot; omitted uses the current show, while a published version always uses that version's timeline). `anchor_to_heard` (`edits/comment_versions.py`) anchors timestamps and `time_mentions[]` to the audio heard at that step: when one voice moves by itself, comments stay with the voices that moved as the surrounding show did, re-recorded replacements mark old-line comments `audio_removed`, and undone/overwritten steps fall back through `steps_near_undone` (`project/history/moves.py`: prior step, current show, or earlier Restore step), or current show if the step id is unknown. Editing a comment's text later keeps its existing audio anchors.

See [episode-format-v2.md](episode-format-v2.md) § Review comments.

## Comment MCP tools

Every comment write surface — MCP tools (except read-only `list_comments_tool` and `get_comment_tool`), `podcast comment` CLI commands (except `list` and `get`), host REST `/api/comments*` (`submit_host_command_result`), and guest share endpoints (`submit_guest_comment_command`) — mutates via `CommentService` → `ProjectWorkspace.mutate` through the central document dispatcher so `DocumentSyncService` journals every change. Times are **timeline** seconds (`TOOL_TIMEBASE`).

| Tool | Purpose |
|------|---------|
| `add_comment_tool` | Create instant/span; records `source_anchors` + `time_mentions` from `body`; optional `track_ids` / `action_texts`; `edit_decision_id` opens the unique Ask thread for a pending cut |
| `list_comments_tool` | Live-projected `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` (root + replies); filters: `include_resolved=false`, `open_actions_only=true`, `audio_removed_only=true` |
| `get_comment_tool` | Fetch one by id with live-projected `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` |
| `update_comment_tool` | Update `body` (refreshes root `time_mentions`, keeps reply mentions), `track_ids` (`[]` clears to session-wide; omit to keep), or bounds (re-anchors `source_anchors`); returns live-projected fields |
| `add_comment_action_tool` | Append an action item TODO |
| `add_comment_reply_tool` | Append a flat reply; extracts `time_mentions` from reply timestamps |
| `set_comment_action_done_tool` | Check/uncheck action item; pass `by` |
| `resolve_comment_tool` | Resolve or reopen (`resolved=false`); pass `by`; returns live-projected fields |
| `delete_comment_tool` | Remove comment (undoable) |

## Comment CLI

```bash
podcast comment add --project episode.sharecut \
  --author caleb --start 12.5 --end 20 --body "Trim the intro" \
  --tracks host --action "Cut filler" --action "Check levels"

# Unique Ask thread for a pending edit (later notes use reply, not a second add)
podcast comment add --project episode.sharecut \
  --author host --start 10 --end 12 --body "Why this cut?" \
  --edit-decision-id cut1

podcast comment list --project episode.sharecut --open-only --open-actions
podcast comment list --project episode.sharecut --audio-removed-only
podcast comment get --project episode.sharecut --id <cid>
podcast comment update --project episode.sharecut --id <cid> --body "…"
podcast comment add-action --project episode.sharecut --id <cid> --text "Re-check"
podcast comment reply --project episode.sharecut --id <cid> --author guest --body "Sounds good"
podcast comment done --project episode.sharecut --id <cid> --action-id <aid> --by agent
podcast comment resolve --project episode.sharecut --id <cid> --by caleb
podcast comment delete --project episode.sharecut --id <cid>
```

`list`, `get`, `add`, `update`, `reply`, and `resolve` emit live-projected `timeline_start`/`timeline_end`, `audio_removed` (when true), and live `time_mentions` across comments and replies.

## Agent workflow

1. `list_comments_tool(..., include_resolved=false)` or `open_actions_only=true`
2. Audition `timeline_start`–`timeline_end` (`play_audio_tool` / session tools); for speech cuts, use host `audition_context_tool` (`detail="full"` for measured levels, speech frames, and `cut_edges`; `detail="visual"` for surviving word placements on the plot clock)
3. Edit with NL/tighten/FX skills as needed
4. `set_comment_action_done_tool(..., by="agent")`, then `resolve_comment_tool(..., by="agent")` (with agent review enabled, either call returns `pending_host_approval` until the host approves; with agent review off, it applies directly)

- **Leave a note:** search transcript → use `timeline_*` → `add_comment_tool(..., author="agent")`.
- **Ask about a pending cut:** `add_comment_tool(..., edit_decision_id="<id>")` once (a second root for the same decision is rejected); follow up with `add_comment_reply_tool`. Approving/rejecting the edit does not auto-resolve the thread. Use host `compare_edit_id` in `audition_context_tool` for Current vs Suggested evidence while the thread stays open.

## Ask threads (pending edits)

Listen-first review keeps Ask threads on the pending inspector rather than a modal (`review.comments[]` with `edit_decision_id`, follow-ups in `replies[]`):
- Selecting an Ask comment while its edit is pending opens the pending sheet (`stage/edit/pendingSections.tsx`). A bare comment opens `stage/edit/CommentPopover.tsx` on desktop/tablet (or Inspector card on tablet when holding an agent range) and the Inspector bottom sheet (`stage/edit/commentSections.tsx`) on phone.
- Rendered in `system/CommentCard` under heading **Ask** (`system/Composer` for the initial Ask; the card's reply field thereafter). Reviewers who can apply edits see Resolve, Reopen, and action checkboxes; Commenters see the thread and can reply; Viewers see the thread read-only ([daw-editing.md](daw-editing.md) § Listen-first pending preview; camera preview thumbnail via [video-editing.md](video-editing.md#studio--guest-ui-surfaces)).
- Re-running **Find more** / `propose_edits` derives tighten hit ids from track, kind, and target span so existing Ask threads stay linked across edge/intensity changes; dropped hits leave their thread unlinked ([filler-cut-quality.md § CLI / MCP](filler-cut-quality.md#cli--mcp)).
- Ask compose and public review default the author to the session display name (saved name, else `Host` for host / `Guest` for guest); blank names fall back to that same identity.

## Comments from Align tracks

`align_tracks` flags words whose start was clipped by a gate on their own track and reached only another mic ([multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track), #1059).

| Field | Value |
|-------|-------|
| `author` | `Align tracks` |
| `id` | `onset-` + 12-char digest of `track_id`, `source_id`, and `original_start` |
| `timeline_start` / `timeline_end` | From other-mic copy start to own-track opening |
| `track_ids` | The speaker's track |
| `body` | `{who}'s “{word}” starts {N} ms before {who}'s track opens. That start is only on {mic}'s mic, and another mic is never used as {who}'s audio, so the word may sound clipped. Listen, then re-record it, keep it, or edit around it.` |

Re-running `align_tracks` moves, rewrites, or withdraws untouched open `onset-` comments (tracking the word id, not opening ms), and never alters, reopens, or duplicates comments that were resolved, replied to, or had an action ticked. Resolving records that the host kept the take (`by="agent"` is held when agent review is on).

## DAW viewer

- **Timeline pins/ranges:** Always visible in orange (no hide toggle).
- **Comment composer:** Host opens above the Review card with **C**, Player **Comment**, Timeline **Comment here**, or selection **Comment**; in Edit, openers open a popover by Player on tablet/desktop or a dock above Player on phone (Escape keeps typed text). On tablet/desktop Commenter/Editor links, the field stays visible above the Review card; on phone Editor links, it docks at the panel foot (or inline when viewport height `<= 30rem`, excluding keyboard); on phone Commenter links, the dock or transcript selection bar opens it above the dock. Viewer links have no composer; there is no comment mode (#1338).
- **Anchor precedence (`resolveCommentAnchor` in `gui/web/src/comments/commentAnchor.ts`):** `draft` pin > single timeline/transcript `selection` > `playhead` (starts at `0:00`). Player **Comment** pins playhead; **Comment here** pins Timeline time; selection **Comment** pins selected range; **C** uses selection if available else playhead. Host time pins on open (phone Commenter dock preserves a held draft pin); always-visible guest composer follows playhead until the first keystroke pins it (posting clears the draft). If selected transcript words are refreshing, selection **Comment**, **C**, and **Post** refuse with `"Refreshing the transcript. Try again in a moment."` (never falling back to playhead; unpinned typed text waits and updates when words arrive; initial chip shows `0:00`; timeline ranges never wait).
- **Posting & display names:** **Post** enables when body has text. Guest **Your name** collapses to **Posting as** + **Change name** once saved. `guest_display_name` (`services/session_sync/commands.py`) trims, strips `<`/`>`/control/format/surrogate chars, caps at **40 code points**, suffixes reserved names (`Host`, `Agent`, `DAW`) with ` (guest)`, and maps blank to `Guest` for both comments and replies.
- **Keyboard & playback:** Focused ruler steps `ArrowLeft`/`ArrowRight` by visible major tick interval and `Home`/`End` to start/session end once per key event (global arrow shortcuts remain active outside ruler). Playback shows at most one overlapping comment bubble; selecting a comment opens the Inspector.
- **Review queue:** Open comments stay undecided; resolved ones move under **Decided**. Resolve is host-only and announces through the shared **Undo** toast (`Comment reopened` on undo, guarded by matching `projectPath`; resolving another comment replaces the Undo slot, leaving earlier ones reopenable via **Reopen** on `Decided`; a refused resolve restores selection only if selection has not moved).
- **Host HTTP routes (`gui/routes/comments.py`):** `POST /api/comments`, `PATCH /api/comments/{id}`, `POST /api/comments/{id}/replies`, `POST /api/comments/{id}/actions/{aid}/done`, `DELETE /api/comments/{id}`.

## Review mix versions

Freeze the current premix or mastered mix so guest feedback pins to a known render (`services/collaboration/review_versions.py`, `review_versions_lookup.py`, `review_shared_media.py`, exposed via `services.collaboration` facade).

- **Preconditions:** Refuses when no mix exists (`no_mix`), premix is behind the project (`stale_mix` — refresh first), or master does not match current premix (`stale_master` — export first, or publish premix). When `artifacts/premix.wav` exists, a master lacking `artifacts/mastered.hash` (or with mismatched premix mtime) is refused until re-mastered; legacy/imported episodes with only `mastered.wav` publish it as-is.
- **Error reporting:** Typed codes (`no_mix`, `stale_mix`, `stale_master`) surface as `X-Sharecut-Error-Code` over HTTP, `structured_content.error_code` (`is_error`) in MCP, and `(code <name>)` on stderr with exit `1` in CLI.
- **CLI & MCP:** `podcast review publish-version`, `list-versions`, `set-active`; MCP `publish_review_version_tool`, `list_review_versions_tool`, `set_active_review_version_tool`. At either agent review setting (even when agent review is off, because changing what live links play is irreversible `Effect.LINKS_PLAY`), an assistant's `set_active_review_version_tool` call waits for the host in the Review Queue, and `publish_review_version_tool` is refused unless `set_active=false` and existing links would not advance to the new version.
- **Atomic staging & promotion:** Outputs live under `artifacts/review/{id}/mix.wav` + `mix.mp3`, recorded in `review.versions[]` (`mp3_relpath`, optional `object_store_key`). Publishing stages in mode `0700` `.staging-review-*` (hard-linking `mix.wav` via `review_shared_media.py` when an existing version has identical bytes, else copying; MP3 is always encoded), verifies hash + `(st_dev, st_ino)` identity, and atomically promotes without replacement (`renameat2(RENAME_NOREPLACE)` on Linux, `renameatx_np(RENAME_EXCL)` on macOS; **unavailable on Windows**). `stage_version` requires `on_media_created(path, identity)` (`ReviewService.publish` / `publish_version` supply it).
- **Cleanup & MP3 retry:** The review root must be owned by the process and not group/world writable. Failed stages quarantine to `.failed-review-*` (non-atomic races preserve replacements in `.failed-review-*` without deleting them); trusted quarantines and inactive staging dirs expire after 24h (up to 32 candidates deleted per publish before locks). Missing `mix.mp3` retries encode from a separate-inode WAV snapshot (clone or pinned copy) and sweep up to 32 `.mix-*.mp3` temps older than 24h using descriptor-relative no-follow opens.
- **Playback & path containment (`util/workspace_paths.resolve_within`):** Active versions stamp `review_version_id` on new comments. Host plays WAV via `GET /api/audio?kind=review&review_version_id=…` (or `kind=review:<id>`). Guests use `GET /api/review/{token}/audio` or `/daw/audio` (preferring MP3, ~1/10 WAV size): live links (`follow_latest` or Editor) refuse with `review_mix_out_of_date` after a cut or mute, while non-loopback pinned non-Editor links on `GET /api/review/{token}/audio` `302`-redirect to object storage when uploaded (`/daw/audio` streams directly; see [host-online-relay.md](host-online-relay.md)). Paths escaping `artifacts/review/` raise `review_media_outside_workspace` (HTTP 400 on the served file: WAV for host, MP3 for guest with no WAV fallback); missing/loop/ENAMETOOLONG `audio_relpath` returns 404 `review_media_not_found` (missing `mp3_relpath` falls back to WAV); permission/I/O errors return 500 without WAV fallback; peaks route returns `[]` on escape/missing/error. Authorized reads stream through no-follow directory descriptors (refused on unsupported platforms).

## Comments on a published or paused version

Pinned Viewer/Commenter links and paused links play an older cut, so `edits/comment_versions.py` maps comments between cuts by audio:

- **Posted (`PostOrigin.heard` in `services/document/comment.py`, `anchor_to_heard`):** Comments, `time_mentions[]`, and replies anchor to the audio the guest's version plays at that timestamp. Cut audio marks `audio_removed` at the seam (restored by Undo/Restore); removed tracks drop from `track_ids` (audio solely on a removed track counts as cut); cleaned track replacements preserve comments.
- **Read:** Review bootstrap, `daw/project`, `daw/document/state`, live events, and post responses project live comments onto the guest's heard version without altering stored timestamps.
- **Pause/resume & limits:** Pausing captures `history.head_id` (`head` in snapshot), so drafts started before or during pause still resolve against their heard cut even after resume (unknown/unstepped posts use the served version at arrival). Repeated plays disambiguate when counts match; pauses/re-recordings snap to nearest shared audio; clip-free episodes keep literal seconds. `anchor_names` treats a track's unnamed/source-id clips as one recording. Caps: **256** `source_anchors`, **1,000** `timeline_spans` (excess merges closest spans). Legacy unversioned comments stay at literal live seconds.

## Remap after ripple deletes

Every time-removing edit (`ripple_delete`, ripple trims) automatically remaps `review.comments[]` and `editorial.chapters[]` via `edits/comment_remap.py` (agents never call a separate remap):

- Anchors before the cut stay put; anchors after subtract cut duration; overlapping spans clamp to surviving material (zero-length drops).
- Comments wholly inside a cut stay pinned at the cut point (`audio_removed=true`; see decision below); chapters wholly inside drop. Range comments keep spans extending before/after all track audio.
- Squeezing two or more chapters into one printed second keeps only the latest (pre-existing shared-second groups stay unless another chapter squeezes in; shifts never drop). History Undo restores dropped chapters exactly; Restore (`revert_applied_edit_tool`) restores ripple-cut chapters to their exact dialogue play across subsequent edits (replace, trim, move segment, and clip ripple-delete restore via History only).
- Direct ripple cuts, `ApproveEdits` (`review_result`), and `ApplySuggestedActions` (`revise=true`) return `dropped_chapter_titles` (raw titles in pre-cut order) when chapters are lost/collapsed, compared pre-cut before pending `AddChapter` runs (gap/held edits and zero-loss edits omit it).
- Time-adding edits (Insert gap, Duplicate, ripple paste/outward trim, inserted segment) shift anchors at or after the edit (including 0:00 chapters unless dragging episode start outward); Move segment carries enclosed comments and chapters.
- **Timeline follow (`edits/timeline_follow.py`):** Pending suggestions, `source_timeline_span`, staged record Accept targets, social clips, and held overlays/pins (`AddOverlay`, `MoveOverlay`, `TrimOverlay`, `UpdateOverlay`, `PinShot`) track audio rather than static seconds:
  - Suggestions shift only when all named tracks move (chapters follow speakers); in-cut chapters/splits wait at the seam (approving an in-cut pending split succeeds as a no-op because the seam already splits the clip; Restoring cut audio moves them to the restored end; Undo restores exactly); edited target audio leaves pending cut/range suggestions in place and refuses approval until Restored.
  - Pending replace sessions move with their range start and refuse Accept if range length changed (until Restored).
  - Social clips follow their longer part on partial moves, stay put on internal moves, shorten on interior cuts (marking prior exports stale), drop on full cuts, and restore on Restore unless edited since.
  - Held overlays/pins project through intervening edits at approval (refusing `times_cut` if all target words were cut); other held `COMMAND` proposals run at their original times and track intervening edit counts.

### Decision: A comment whose audio is cut stays at the cut point

<!-- decision
id: D-comment-on-cut-audio-stays
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #3127
- owner, 2026-11-03, chose "Pin to cut point, flag it" over resolving it automatically or hiding it
enforced-by:
- tests/test_comment_anchors.py::test_cut_removing_audio_pins_comment_with_audio_removed_until_resolved_or_undone
-->

When a cut removes all of a comment's audio, the comment stays at the cut point, flagged "audio removed", for the host to resolve.

## Public review share

Requires the FOSS `collaboration` extension (default; disable with `PODCAST_EXTENSIONS=`). Internet guests also use the FOSS relay + `podcast tunnel` ([host-online-relay.md](host-online-relay.md)).

1. Publish a frozen mix (`podcast review publish-version --label "Guest pass"`).
2. Create a share (`podcast review share --role commenter --project … --base-url https://host:8765`, `--role viewer|commenter|editor`, default `commenter`, general access `link` — login-free). Record rooms use `--kind record` (separate live recording comments; see below).
3. Optional Restricted access: `--general-access restricted --invite a@b.com` (`podcast review revoke-invite` removes an invitee without rotating the coolname); optional `--require-sign-in` for link shares.
4. **Connectivity:** Use FOSS Docker relay + `podcast tunnel`, or LAN `podcast gui --host 0.0.0.0` with exact `https://` `PODCAST_REVIEW_CORS_ORIGINS` (no `*`; [setup.md](setup.md#public-review-share-optional)).
5. **Guest view (`/r/{token}`):** Every review role holds `view` and opens ShareCut Studio (no separate listen-only comment page; missing `view` errors). **Viewer** = read-only; **Commenter** (default) = comments + Suggest cut (suggestions wait for Editor/host; frozen Viewer/Commenter links refuse suggestions with `frozen_review_view`); **Editor** = direct edits + approve/reject. Server-rendered `<title>` and OG/Twitter meta tags (`og:title`, `og:audio`, …) provide episode title and inline audio when `play` is granted.
6. Host sees comments via project poll / document sync.
7. **Remote MCP (`--with-mcp`):** Clients connect to `{base}/mcp/{token}/mcp` with the link role's exact powers ([host-online-relay.md](host-online-relay.md) § Remote MCP); Restricted shares require `POST /auth/agent-credential` Bearer tokens.

- **Security & permissions:** See [share-tokens.md](share-tokens.md). Revoke via `podcast review revoke-share --token …`. Host workspace paths and object keys stay private; remote MCP guests never receive `project_path` or host-only tools (pipeline, ingest, laptop play); comment/reply bodies return verbatim.
- **Resolve is host-only:** Only the host resolves/reopens threads (persisted across version publishes; guests see **Decided**). No share HTTP or `guest_*` tool resolves/reopens (anonymous links lack verified per-guest identity; any future guest resolve must ship HTTP and MCP together).

## Live comments during recording

Host, guests, and producers can post live marker comments during a record session (`C` on host or `M` for guest → `body` `"Marker"`; typed notes use the same path). Anchored to the **recording clock**, they land as ordinary `review.comments[]` entries via `add_comment` under `ProjectWorkspace.mutate()` and are visible to everyone in the room and on share links ([recording-session.md § Live comments](recording-session.md#live-comments)).

Range Comment passes exact selected `timeline_spans` and `track_ids` into the draft (`timeline_start`/`timeline_end` remain a display envelope; intervening gaps are omitted) under the same comment capability and command path.
