# Timeline comments

Review feedback anchored to the **session/timeline clock** (what listeners hear on premix/review), stored in `review.comments[]` on `episode.sharecut`.

Inspired by SoundCloud pins, Frame.io range comments + “mark complete”, and Descript’s markers + comments panel.

Agents treat comments as a **first-class work queue** via MCP (preferred) or CLI. Skill: `.agents/skills/podcast-timeline-comments/`.

## Model

| Field | Meaning |
|-------|---------|
| `timeline_start` / `timeline_end` | Instant when end is null/equal; span when end > start |
| `track_ids` | Empty = session-wide; otherwise one or more track ids |
| `author` | Display identity (string; no auth yet) |
| `action_items[]` | Checkable TODOs with `completed_by` / `completed_at` |
| `replies[]` | Flat thread under the comment (`id`, `body`, `author`, `created_at`) |
| `resolved` / `resolved_by` / `resolved_at` | Whole-comment done state |
| `review_version_id` | Optional stamp when a review mix version is active |
| `edit_decision_id` | Optional link to one pending `EditDecision` — **at most one thread per decision** |
| `source_anchors[]` | Underlying `(track_id, source_id, source_start, source_end)` anchors resolved through `SessionTimeline` so comments stay attached to their audio across cuts, moves, inserts, and undos. When that audio also plays somewhere else, as in a teaser, the comment stays at the place it was put |
| `anchored_revision` | Project revision stamp when `source_anchors` were recorded |
| `audio_removed` | `true` when cuts removed all anchored source audio; comment remains pinned at the cut point until undone or resolved |
| `time_mentions[]` | Source-anchored standalone timestamps (`m:ss` / `mm:ss` / `h:mm:ss`) typed in comment or reply text (`reply_id` null for root, reply id for replies), updated live across edits and marked `audio_removed` if cut |

Comment and reply **body** text is capped at **8000** characters (`COMMENT_BODY_MAX` in
`edits/comments.py`). Guest public review also exposes
`POST /api/review/{token}/comments/{id}/actions/{aid}/done` (same as MCP
`guest_set_action_done`).

A guest's `POST /api/review/{token}/comments` takes an optional `comment_id` and
`POST .../comments/{id}/replies` an optional `reply_id` (32 lowercase hex; anything else is a
422), the same on MCP `guest_add_comment` and `guest_add_reply`. Sending the same key again
returns the comment or reply the first send made, with no second history entry or notice, and
with the first body: a changed body or anchor under the same key is ignored. A reply key is
scoped to its comment, so the same `reply_id` under another comment is refused and makes no
second reply. The stored id is `g-{share id}-{key}`, never the raw key, so a guest cannot repeat a host comment's
id to read it back or collide with it; another guest name repeating the key is refused. The
review page uses this to keep a comment typed while the host is away and send it once when the
host answers (`gui-viewer.md`, "A guest's comment while the host is away").

`AddComment` and that guest `POST` take an optional `times_head_id`: the step of History
(`history.head_id`) that the comment's times were read at. The review page reads it when a comment
is started and keeps it with a comment that waits for the host. When the show was edited while the
person typed, or before the comment arrived, the comment is anchored to the audio that its times
named in the show of that step, as a guest's comment on a published version is
(`anchor_to_heard` in `edits/comment_versions.py`), and so are the times typed in it. So it ends up
where one that was there all along would be, and is marked `audio_removed` when all that it names
was cut. When one of the voices heard there was moved by itself, it normally stays with the
voices that moved as the show around it did. One on words that a re-recorded line has replaced
since was written about the old recording, so it is marked `audio_removed` instead of going to the
new line. A step that was undone and edited over has no clips left in History, so each of its times
is taken to a step that has them and still plays it, and anchored there: the last one before it, the
show now, or an earlier one, for audio that a Restore had put back there (`steps_near_undone` in
`project/history/moves.py`). What none of them plays is marked `audio_removed` at the place where it
was. With a step that History knows nothing of, the times are those of the show as it is now.
`AddReply` and a guest's reply take `times_head_id` too, for the times typed in the reply. On a share
link's MCP, `guest_add_comment` and `guest_add_reply` take it, and `guest_get_project` gives it
(`history.head_id`); a call without it has the times of the show as it is now. A time
that a comment had before its text is edited stays at the audio it names.
A guest who hears a published version has the times of that version, whatever the step.

See [episode-format-v2.md](episode-format-v2.md) § Review comments.

## Comment MCP tools

Every comment write surface — MCP tools (except read-only `list_comments_tool` and `get_comment_tool`), `podcast comment` CLI commands (except `list` and `get`), host REST `/api/comments*` routes (`submit_host_command_result`), and guest share REST/MCP comment endpoints (`submit_guest_comment_command`) — writes the project through the central document dispatcher (`dispatcher` write grant), so every comment mutation is journaled as a typed command row in `DocumentSyncService` for live Studio sync.

| Tool | Purpose |
|------|---------|
| `add_comment_tool` | Create instant/span; records `source_anchors` + `time_mentions` from `body` timestamps; `track_ids` / `action_texts` optional string lists; `edit_decision_id` opens the unique Ask thread for a pending cut |
| `list_comments_tool` | Live-projected `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` (root + replies); queue filters: `include_resolved=false`, `open_actions_only=true`, `audio_removed_only=true` |
| `get_comment_tool` | Fetch one by id with live-projected `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` (root + replies) |
| `update_comment_tool` | Body / tracks / timeline anchor; refreshes root `time_mentions` (keeping reply mentions) and re-anchors when bounds/tracks change; returns live-projected fields |
| `add_comment_action_tool` | Append a TODO |
| `add_comment_reply_tool` | Append a flat reply under a comment; extracts `time_mentions` from reply timestamps and returns them on `time_mentions` when present |
| `set_comment_action_done_tool` | Check/uncheck; pass `by` |
| `resolve_comment_tool` | Resolve or reopen; pass `by`; returns live-projected `timeline_start`/`timeline_end`, `audio_removed`, and `time_mentions` |
| `delete_comment_tool` | Remove (undoable) |

All mutations route through the document dispatcher into `CommentService` → `ProjectWorkspace.mutate` (history-safe). Times are **timeline** seconds (`TOOL_TIMEBASE`).

## Comment CLI

```bash
podcast comment add --project episode.sharecut \
  --author caleb --start 12.5 --end 20 --body "Trim the intro" \
  --tracks host --action "Cut filler" --action "Check levels"

# Unique Ask thread for a pending edit (later notes use reply, not a second add)
podcast comment add --project episode.sharecut \
  --author host --start 10 --end 12 --body "Why this cut?" \
  --edit-decision-id cut1

podcast comment list --project episode.sharecut --open-only
podcast comment list --project episode.sharecut --audio-removed-only
podcast comment get --project episode.sharecut --id <cid>
podcast comment update --project episode.sharecut --id <cid> --body "…"
podcast comment add-action --project episode.sharecut --id <cid> --text "Re-check"
podcast comment reply --project episode.sharecut --id <cid> --author guest --body "Sounds good"
podcast comment done --project episode.sharecut --id <cid> --action-id <aid> --by agent
podcast comment resolve --project episode.sharecut --id <cid> --by caleb
podcast comment delete --project episode.sharecut --id <cid>
```

`list`, `get`, `add`, `update`, `reply`, and `resolve` emit live-projected `timeline_start`/`timeline_end`, `audio_removed` (when true), and live `time_mentions` across both comment bodies and replies (and `reply` includes `time_mentions` when the reply text contains anchored timestamps). Pass `--audio-removed-only` on `list` to show only comments whose anchored audio was removed by cuts.

## Agent workflow

1. `list_comments_tool(..., include_resolved=false)` or `open_actions_only=true`
2. Play/seek at `timeline_start`–`timeline_end` (`play_audio_tool` / session tools)
3. Edit with NL/tighten/FX skills as needed
4. `set_comment_action_done_tool(..., by="agent")` then `resolve_comment_tool(..., by="agent")` (by default an agent's call to either is held for the host: it answers `pending_host_approval` until the host approves; with agent review off it applies directly)

To leave a note: search transcript → use **`timeline_*`** → `add_comment_tool(..., author="agent")`.

When a comment names a possible speech cut, host `audition_context_tool` with
`detail="full"` can show measured levels and detected speech near its timeline
position. Use the frames to choose what to listen to before deciding on the edit.
When the comment names a word, `detail="visual"` also locates its surviving
placements on the plot clock near the comment. The combined waveform shows the
same time across the dialogue lanes.

To ask about a **pending cut**: `add_comment_tool(..., edit_decision_id="<id>")` once; then `add_comment_reply_tool` for follow-ups. A second root with the same `edit_decision_id` is rejected. Approve/Reject does not auto-resolve the thread.
Look up that ID in host audition context `full` detail to read the selected
`cut_edges` and their nearby audio evidence.

Use host `compare_edit_id` with that ID for fresh Current and Suggested plots and measurements while the pending thread stays open.

## Ask threads (pending edits)

Listen-first review keeps the conversation on the pending inspector (current timeline, not a modal). The first Ask creates `review.comments[]` with `edit_decision_id`; later notes are `replies[]`. Selecting that comment while the decision is still pending opens the pending sheet section (`stage/edit/pendingSections.tsx`). A bare comment opens the comment popover (`stage/edit/CommentPopover.tsx`) on the desktop and the tablet, and the Inspector bottom sheet (`stage/edit/commentSections.tsx`) on a phone; a tablet that also holds an agent range keeps the comment in the Inspector card so the range actions have a home. The thread shows on the system comment card (`system/CommentCard`) under the heading **Ask**: the first Ask is written in a `system/Composer`, and once the thread exists the card's own reply field takes later notes. Resolve, Reopen and the action-item checkboxes show only to a reviewer who can apply the edit; a Commenter sees the thread and can reply, and a Viewer sees the thread alone. See [daw-editing.md](daw-editing.md) § Listen-first pending preview. On a show with cameras the card also has a small picture of what is on screen at the comment's start ([video-editing.md](video-editing.md#studio--guest-ui-surfaces)).

A thread on a generated tighten hit (filler, pause, repetition, restart, acoustic) survives **Find more** / `propose_edits` re-runs: re-proposal replaces the pending decision but derives its id from the hit's track, kind and target span, so the fresh decision carries the id the thread links to, even when intensity moves its edges. A hit that no longer comes back (the transcript under it changed, or analysis dropped it) leaves its thread unlinked. See [filler-cut-quality.md § CLI / MCP](filler-cut-quality.md#cli--mcp).

The Ask compose and the public review page default the author to the same session display name as the Review comment field (saved name, else Host for the host and Guest for a share guest). A blank name field falls back to that same display name for posts, replies, resolves and action items, so a guest never acts under a host's saved `Host` (or the reverse).

## Comments from Align tracks

Pipeline `align_tracks` leaves one comment per clipped word: the speaker's track opened partway into the word (a call app's gate), so its start reached only another mic and is missing from the mix ([multitrack-ingest.md § Word starts missing from their own track](multitrack-ingest.md#word-starts-missing-from-their-own-track), #1059). The word's start moves onto the opening. A word that is whole but plays late on its own track gets no comment; that is alignment's to fix. These are ordinary comments, so every tool above lists, resolves and deletes them.

| Field | Value |
|-------|-------|
| `author` | `Align tracks` |
| `id` | `onset-` plus a digest of the lane, the recording and the word's original start |
| `timeline_start` / `timeline_end` | From where the missing part reached the other mic to where the speaker's track opens |
| `track_ids` | The speaker's track |
| `body` | `Sam's “Okay” starts 150 ms before Sam's track opens. That start is only on Alex's mic, and another mic is never used as Sam's audio, so the word may sound clipped. Listen, then re-record it, keep it, or edit around it.` |

A re-run of `align_tracks` moves, rewrites or withdraws its own open comments when the audio says something else, for example after `--realign` aligns the lane. Ids follow the word, not where the track happens to open on this run, so a re-run never replaces a comment because an opening moved a few ms. A comment someone resolved, replied to or ticked an action on stays as it is: a re-run never changes, reopens or duplicates it. Resolve one to record that the host kept the take.

Agent workflow: `list_comments_tool(..., include_resolved=false)` (or `podcast comment list --open-only`). Play the span with the speaker's track and the named mic, then re-record, edit around the word, or resolve the comment with `by` (by default an agent's resolve is held for the host).

## DAW viewer

- Orange pins / range bars on the timeline; they cannot be hidden (the Overlay legend was removed with the eye popover)
- **Comment field** (#1338). A host opens it above the Review card with **C**, the Player's **Comment** button when it is visible, the Timeline's **Comment here**, or the selection bar's **Comment**. From Edit, those openers open the field in place instead and leave Edit current: a popover by the Player on tablet and desktop, a dock above the Player on a phone. Escape there keeps the typed text. On tablet and desktop Commenter or Editor links, the field is already above the Review card. On a phone Editor link it is docked at the foot of the panel, or inline when the layout is 30rem tall or less (the keyboard does not count). On a phone Commenter link, the dock or transcript selection bar's **Comment** opens it above the dock. Viewer links have no Comment button or field. There is no comment mode.
- **Comment time.** The Player's **Comment** starts at the playhead. **Comment here** uses the chosen Timeline time. The selection bar's **Comment** uses the selected range, and **C** starts at an available selection or the playhead when no range is selected. The host's time pins when the field opens. On a phone Commenter link, reopening from the dock keeps a held draft's pin. Commenting from a transcript selection uses that range instead. In the always-visible guest field, a draft without an explicit time or range follows the playhead until the first keystroke pins it. Posting clears the draft so the next comment can follow or pin again.
- Where the comment lands (`resolveCommentAnchor` in `gui/web/src/comments/commentAnchor.ts`), strongest first: a draft pin, the one selected timeline or transcript range, then the playhead. The playhead starts at 0:00. The time chip shows where the comment will land. The ruler seeks and the chip is a label. When the selected transcript words are refreshing, selection-based **Comment**, **C**, and **Post** say "Refreshing the transcript. Try again in a moment." A refreshing transcript selection does not become a playhead comment. Text typed while the words refresh stays unpinned until the next keystroke or Post can use the current selection. A guest Script selection that crosses speakers or recordings follows the same rules and updates to the new times when the words arrive. Timeline ranges do not need to wait for the transcript. If a refresh is the first thing the composer sees, with no chip shown yet, it shows a following chip at 0:00 until the words land.
- **Posting.** **Post** enables once the body has text. A guest's **Your name** field (the host has none) shows only until this browser knows the name, then the composer says **Posting as** it with **Change name**; a blank name posts under the saved name, or as Guest when no name is saved (40 code points at most). The review link controls guest permissions. The server treats the name as a display label. `guest_display_name` trims it, strips control characters and angle brackets, caps it at 40 code points, suffixes Host, Agent and DAW with ` (guest)`, and maps a blank name to Guest for comments and replies alike.
- A focused ruler handles Arrow Left/Right by its visible major tick interval and Home/End by the existing start/session-end route, once per key event; ordinary global arrow shortcuts remain available outside the ruler.
- **Comments** in the Review queue: one item per comment (open ones undecided, resolved ones under Decided); the card shows the thread, replies and action items. Resolve is the card's button (host only; an **Undo** toast follows for the most recent resolve only — resolving another comment replaces it, and earlier ones stay reopenable with **Reopen**).
- Playback bubble when the playhead overlaps a comment (capped to one)
- Inspector when a comment is selected
- Mutations: `POST /api/comments`, `PATCH /api/comments/{id}`, `POST .../replies`, `POST .../actions/{id}/done`

## Review mix versions

Freeze the current premix (or mastered) so guest feedback pins to a known mix. Publishing refuses a premix that's stale vs the project (Refresh first) and a master that wasn't mastered from the current premix (export first, or publish the premix). While `artifacts/premix.wav` exists, a master with no `artifacts/mastered.hash` (mastered before #425), or one whose premix was copied or restored without its mtime, is refused once, until the next export re-masters it; an imported or legacy episode with only `mastered.wav` (no premix) publishes that master as-is (export, by contrast, rebuilds it):

```bash
podcast review publish-version --project episode.sharecut --label "Guest pass 1"
podcast review list-versions --project episode.sharecut
podcast review set-active --project episode.sharecut --id <vid>
```

MCP: `publish_review_version_tool`, `list_review_versions_tool`, `set_active_review_version_tool`. At either agent review setting an assistant's `set_active_review_version_tool` call waits for the host in the Review Queue, and `publish_review_version_tool` is refused unless `set_active=false` and existing links that follow the latest version would not play the new one.

The version records and their audio paths live in `services/collaboration/review_versions.py`, beside the share registry; the CLI and these MCP tools reach them through the `services.collaboration` facade.

A refused publish carries a typed code on every surface: `no_mix` (nothing rendered yet), `stale_mix` (premix behind the project) or `stale_master`. HTTP sends it as `X-Sharecut-Error-Code`, the MCP tool result as `structured_content.error_code` (`is_error`), and the CLI appends `(code no_mix)` to its message on stderr and exits 1.

Versions live under `artifacts/review/{id}/mix.wav` plus `mix.mp3` (what guests, link previews and agents hear)
with metadata in `review.versions[]` (`mp3_relpath`, optional `object_store_key`).
Publication copies and encodes into a private `.staging-review-*` directory under the
pinned review root. Under the project commit lock it atomically promotes the complete
media directory to `{id}` with a no-replace rename, then records the version. Linux uses
`renameat2(RENAME_NOREPLACE)` and macOS uses `renameatx_np(RENAME_EXCL)`; unsupported
systems fail closed. **Review publishing is unavailable on Windows through CLI, MCP,
and share flows** until a Windows implementation can provide equivalent descriptor-safe
cleanup and atomic no-replace promotion. An existing destination is never overwritten.
The staged WAV is hashed through a pinned descriptor before the commit lock, and its
file identity is checked after promotion before attach. A failed copy or encode leaves
no public version. When a listed version already froze the same bytes, the stage gets a hard link
to its `mix.wav` instead of a second copy (`review_shared_media.py`); the link is hashed again, and
a damaged file, or a disk that can't link, gets the copy. The MP3 is always encoded.
The review root must be owned and not group/world writable before
any media write; staging directories are mode 0700, output files are created with
no-follow, exclusive descriptor-relative opens, and an active stage holds a directory
lease until promotion or cleanup.
Direct `stage_version` callers must supply `on_media_created(path, identity)` so they
can promote or discard that private stage; `ReviewService.publish` and `publish_version`
provide this callback automatically.

Generation and persistence failure cleanup use the directory identity recorded at
staging creation and quarantine with descriptor-relative
operations. A replacement before the first identity check is retained. If replacement
lands between the check and quarantine rename, cleanup tries an atomic no-replace restore
to the public name. If that name is occupied or restoration fails, the replacement stays
in `.failed-review-*` for inspection. Cleanup never overwrites or deletes it.
Quarantines with a trusted ownership marker and directory identity, and inactive
private staging directories, become eligible for cleanup after 24 hours. Before taking
the in-process state or cross-process commit lock, each publish streams the directory,
keeps only the 32 oldest eligible candidates in memory, and deletes at most 32.
Enumeration and eligibility checks still take O(N) time in the number of review entries;
they do not block edits through either project lock. Active stages are skipped even if
their directory mtime is old. Legacy, mismatched, untrusted, and partially removed
quarantines stay for manual inspection.

The review root is resolved once before staging so symlink retargeting cannot redirect
cleanup. A saved version retains its media even if a later write reports an error.
Cleanup failures are logged without masking the publication error. Publication and
automatic cleanup require the review root to be owned by the process and not writable
by group or other users.
If the staging identity read fails, the private directory is retained because its identity cannot be proven; no public name is created. Identity is `(st_dev, st_ino)`; inode reuse after deletion remains a filesystem limit.

If a published version's MP3 is missing, retry encoding writes a temporary MP3 beside it and
publishes `mix.mp3` only after encoding succeeds. Python-level failures and interruptions remove
the temporary output, so guest audio lookup continues to use the frozen WAV. The retry pins the
resolved review directory so a symlink retarget cannot redirect the output or cleanup.
FFmpeg receives a private, separate-inode snapshot made from a no-follow,
descriptor-pinned WAV read. A filesystem clone avoids a full copy when supported;
otherwise the pinned descriptor is copied. In-place writes to the source cannot
change FFmpeg's snapshot during a retry.
Before a retry creates its temporary file, it inspects up to 32 matching `.mix-*.mp3` names in
that version's directory and removes regular files older than 24 hours. The age threshold protects
fresh concurrent retries; symlinks, the published `mix.mp3`, and `mix.wav` are excluded. Cleanup is
best effort: missing or undeletable orphans do not block a new encode, and later retries can clear
remaining old files. It opens each directory component without following symlinks and performs
deletion relative to the pinned directory, so a renamed ancestor cannot redirect deletion. On
platforms without descriptor-relative directory operations, cleanup is skipped. A concurrent
same-name replacement between the last identity check and deletion is a narrow remaining race.
While `active_version_id` is set, new comments stamp `review_version_id`. Host play via
`GET /api/audio?kind=review&review_version_id=…` (or `kind=review:<id>`). Link previews and guest agents
use `GET /api/review/{token}/audio` (MP3; a live link is refused after a cut, and a pinned link may 302 to object storage — see
[host-online-relay.md](host-online-relay.md)).

**Path containment**: `audio_relpath` and `mp3_relpath` must resolve inside `artifacts/review/`
after symlinks are followed. A path that escapes it (`..`, an absolute path elsewhere, or an
outward-pointing symlink) is refused with `ValueError` (`review_media_outside_workspace`). An
escaping `audio_relpath` makes host play with `kind=review` return 400, because it reads only the
WAV. Guest `/audio` and a published version on guest `/daw/audio` prefer the MP3, about a tenth
of the WAV's size, so when they serve the file themselves (on `/audio` a version already in
object storage gets the redirect instead) they return 400 only when the file they would serve
escapes: an escaping `mp3_relpath` gives 400 even though the WAV is fine (there is no WAV
fallback), while host play is not affected by it.
A symlink loop, a name too long for the filesystem, or a file that is not there counts as
missing. An unresolvable `audio_relpath` makes host play return 404 `review_media_not_found`, and
the two guest routes too when there is no usable MP3. An unresolvable `mp3_relpath` makes them
fall back to the WAV, the same as an MP3 that is simply absent. Other filesystem errors, such as a permission or I/O error, are not treated as missing:
they surface as a server error (500), and the guest does not fall back to the WAV. The review
peaks route resolves the same file as guest `/audio` and returns an empty list when that file
escapes, cannot be read, is missing or cannot be decoded. Paths written by `stage_version` (via
`ReviewService.publish`) always pass the check, and `./`-prefixed or absolute in-root spellings
are still accepted; the `artifacts/review/` directory itself may be a symlink. See
`util/workspace_paths.resolve_within`.
Once authorized, host and guest review reads walk the resolved path with no-follow
directory descriptors and stream from the pinned regular file. HTTP ranges and HEAD
use that descriptor, and object-store uploads use a pinned MP3 file object. A later
workspace symlink swap cannot redirect bytes to an outside file; unsupported
descriptor-relative platforms refuse the read.

## Comments on a published or paused version

A pinned Viewer or Commenter link and a paused link play an older cut of the episode, so their
seconds are not the live ones once the host has edited. `edits/comment_versions.py` moves comments
between the two cuts by the audio they are about:

- **What such a guest posts** (`PostOrigin.heard`, over HTTP and guest MCP) is anchored to the
  recordings their version plays at that second, so the host sees it on the same words. Times typed
  in the text (`3:05`) and in replies mean their version too. Audio the host has cut since gives
  `audio_removed` at the seam, and Undo or Restore brings the comment back with the audio. A track
  the host has removed since is left out of `track_ids`, and a passage only that track played
  counts as cut. A track whose audio was replaced with a cleaned copy keeps its comments.
- **What such a guest reads** (the review bootstrap, `daw/project`, `daw/document/state`, live
  document events and the answer to their own post) is every live comment at the second where their
  version plays its audio. The answer changes only times, never what is stored.
- **What is sent after the link was paused or resumed.** Pause saves the step of History that its
  timeline is of (`head` in the snapshot), and the paused page gets that step as `history.head_id`,
  also in live events, however far the host has edited on. So a comment or reply that was begun while
  the link was paused, and is sent after Resume or in a later pause, still names its step and goes to
  the words that the guest heard; so does one that was begun before the pause. A comment without a
  step, or on a link that an earlier version paused, has the seconds of the version the link plays
  when it arrives.
- A passage that plays twice keeps the play the comment was on when both cuts play it as often. A
  comment in a pause or on a passage recorded again keeps its distance to the nearest audio both play,
  and an episode without clips keeps its seconds.
- A comment holds at most 256 `source_anchors` and 1,000 `timeline_spans`. A longer range joins the
  ones with the least between them.

The names a clip can give its track's own recording (none, or a source id, as after a drag to
another track and back) count as one recording, for every comment (`anchor_names`).

A comment that was posted on an older version before this is stored at the live second of the same
number, and stays there.

## Remap after ripple deletes

Every ripple that removes time (`ripple_delete`, ripple trims) automatically remaps `review.comments[]` and `editorial.chapters[]` via `edits/comment_remap.py`:

- Anchors fully before the cut stay put
- Chapters fully inside the cut are dropped; comments stay at the cut point, marked audio removed (see the decision below)
- Anchors fully after subtract the cut duration
- Overlapping spans are clamped to surviving material (zero-length → dropped)
- A comment's range that starts before, or ends after, all the audio of its tracks keeps that part
- When a cut or replace squeezes two or more chapters into one printed second, only the latest stays. A legacy group that already shared the second is left alone unless the edit squeezes another chapter into that second; then only the later chapter is kept. A shift alone never drops one. History Undo brings a dropped chapter back exactly. Restore (`revert_applied_edit_tool`) does too for ripple cuts: a dropped chapter that sat on dialogue audio returns to the exact play on that track it came from (even across repeated plays of the same source and intervening edits), wherever later edits moved it, and one whose audio a later cut removed returns when that cut is restored, without re-sorting unrelated chapters. Replace, trim, move segment and ripple-deleting selected clips have no Restore, so their dropped chapters come back through History only.

Direct applied ripple cuts by range, transcript query, shortened gaps or clip deletion, as well as committed `ApproveEdits` (including `review_result`) and `ApplySuggestedActions` (including `revise=true`), report `dropped_chapter_titles` when the committed ripple cuts reduce or collapse chapter markers. Mixed approvals compare pre-cut chapters against survivors before pending `AddChapter` proposals run, and `revise=true` compares from the revised batch's pre-batch baseline, so added or restored titles never mask a cut loss. The list preserves raw titles and multiplicity in pre-cut order; it does not identify which equal-titled marker was removed. Gap edits, held cuts and committed edits with no chapter loss omit the field.

Every edit that adds time (Insert gap, Duplicate, a ripple paste, a ripple trim that drags an edge out, an inserted segment) moves the anchors at or after that point by the added time, a chapter at 0:00 included when the time goes in before it. Only when you drag the start of the episode out does a chapter at 0:00 stay there. Move segment takes the chapters and comments inside the moved part along.

What waits for approval and saved social clips move the same way (`edits/timeline_follow.py`), because each of them points at audio and not at a time: a suggested chapter, split or selected range, an assistant's cut of one take (its `source_timeline_span`), a recorded session that waits for Accept (its insert point or the range it replaces), and a social clip's start and end. So one suggestion can be approved after another, or after any other edit. The rules differ in a few places:

- A suggestion moves only when every track it names moved. A suggested chapter names none and moves with the speakers.
- A suggested chapter or split inside a cut waits at the seam. A split there is approved without a change, because the seam already is one. When Restore puts the cut audio back, it waits at the end of that audio; History Undo puts it back exactly.
- A suggested range or cut whose own audio an edit changed stays where it was and is refused at approval. Restore of that edit makes it good again.
- A recorded session waiting to replace a range moves to where the range now starts and keeps its length when an edit changes the inside of that range. Accept refuses it when the range is longer or shorter than it was, until a Restore puts it back.
- A social clip that lies only partly in a part you move goes, or stays, with its longer part, without the rest. Moving a part of it to another place in it leaves it as it is.
- A cut inside a social clip shortens it, and its earlier export then lists as out of date. A cut that takes all of it removes the clip. Restore puts the clip back as it was, also one that the cut shortened or removed, unless someone changed it since.
- A held overlay or pin (`AddOverlay`, `MoveOverlay`, `TrimOverlay`, `UpdateOverlay`, `PinShot`) lands on the words it was proposed for: approving it takes its times through the edits made since, as if it had been there ([video-editing.md § Times read before an edit](video-editing.md#times-read-before-an-edit)). When all of those words were cut it is refused (`times_cut`) and stays pending. Its row still shows the times it was proposed with.
- Any other held command (`COMMAND` proposal) runs with the times it was sent with. The row of a held command counts the changes made since.

Agents do not need a separate remap call after tighten/NL ripple cuts.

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

Requires the FOSS `collaboration` extension (default; disable with `PODCAST_EXTENSIONS=`). Internet guests also need the FOSS relay + `podcast tunnel` — see [host-online-relay.md](host-online-relay.md). A hosted account provider is optional.

1. Publish a frozen mix: `podcast review publish-version --label "Guest pass"`
2. Create a link: `podcast review share --role commenter --project … --base-url https://host:8765` (`--role viewer|commenter|editor`, default Commenter). Default is **Anyone with the link** — login-free comments. Studio links use `--kind record` (not for comments yet).
3. Optional Restricted: `--general-access restricted --invite a@b.com` (sign-in; `podcast review revoke-invite` removes a person without rotating the coolname). Optional `--require-sign-in` on link shares for high sensitivity.
4. **Preferred (internet):** run the FOSS Docker relay + `podcast tunnel` so guests use the relay origin — see [host-online-relay.md](host-online-relay.md). LAN-only: bind GUI with `podcast gui --host 0.0.0.0` and set `PODCAST_REVIEW_CORS_ORIGINS` to exact `https://` origins as needed (no `*`; see [setup.md](setup.md#public-review-share-optional)).
5. Guests open `/r/{token}` only (no filesystem paths) — coolname slug, e.g. `/r/fantastic-acoustic-whale`:
   - **Viewer** → read-only ShareCut Studio (timeline + premix)
   - **Commenter (default)** → ShareCut Studio with comments and Suggest cut; suggestions wait for an Editor or the host (on a frozen Viewer or Commenter link a suggestion is refused with `frozen_review_view`; Editors, the host, play-only links and unpinned review links keep their live behavior)
   - **Editor** → ShareCut Studio that also edits directly and approves or rejects suggestions
   - Every role holds `view`, so every review link opens ShareCut Studio. There is no separate listen-and-comment page; a share built without `view` (API only, no role mints one) opens an error.
   - Document `<title>` and Open Graph / Twitter meta (`og:title`, `og:audio`, …) are injected server-side from the episode name and review mix so Messages / social previews show the episode title and can offer inline audio when `play` is granted (prefer HTTPS object storage URL when uploaded; otherwise `{public}/api/review/{token}/audio`).
6. Host sees comments in the DAW via project poll / document sync.
7. Optional **remote MCP**: `--with-mcp` (plus the role the agent should have). With `podcast tunnel`, clients connect to `{base}/mcp/{token}/mcp` with the **same powers as the web guest** — see [host-online-relay.md](host-online-relay.md) § Remote MCP. Restricted shares need `POST /auth/agent-credential` Bearer tokens.

Token algorithm, roles, Restricted identity: **[share-tokens.md](share-tokens.md)**. Revoke: `podcast review revoke-share --token …`. Threat model: on link shares the token is the capability set; on Restricted shares the coolname alone is insufficient. Host workspace metadata and object storage keys stay private. Comment and reply text is returned as authored, including path-like text. Remote MCP guests never receive `project_path` and cannot call host-only tools (pipeline, ingest, laptop play).

**Comment resolve is host-only.** The host can resolve or reopen a thread on its Review queue card (guests see it as Decided); that state lives in the project and persists when the host publishes another review version. Guests (human and agent) may add comments, replies, and toggle action items when those caps are on the token. There is no share HTTP or `guest_*` tool to resolve/reopen a thread. Anonymous link shares have no verified per-guest identity for own-thread resolve; if guest resolve is added later, it must ship HTTP and MCP together.

The host Review queue keeps the latest resolved comment in queue-local toast
state. Successful Undo clears that toast and announces `Comment reopened` while
the panel remains mounted. Unmount disposes the local toast and suppresses the
later app-wide announcement. The mounted guard does not cancel the mutation or
reject a response for another project while the same panel stays mounted.
Lifting toast ownership out of the panel requires revisiting that guard.

The Review queue card has its own resolve toast with Undo, owned by the Review host and shared by Enter and the Resolve button. As with other Review decisions, only the latest toast carries Undo: resolving a second comment replaces it, and the earlier one stays reachable through **Reopen** on its Decided card. A refused resolve puts the comment back only if the selection has not moved on.

## Live comments during recording

Host, guests, and producers can add live marker comments during a record
session (C on the host or M for a guest → `body` `"Marker"`; typed notes use the same path). Anchors are
the **recording clock**; at landing they become ordinary `review.comments[]`
entries via `add_comment` under
`ProjectWorkspace.mutate()`. Everyone with access sees every comment, in the room and on share links. Spec:
[recording-session.md § Live comments](recording-session.md#live-comments).

Range Comment carries exact selected `timeline_spans` and `track_ids` into the
draft. The existing start/end fields remain a display envelope; intervening gaps
are not added to the stored islands. The ordinary comment capability and command
path still govern submission.
