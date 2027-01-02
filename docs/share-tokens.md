# Share tokens

Public review URLs are `{base}/r/{token}` and record URLs `{base}/rec/{token}`. New tokens are
coolname word slugs. Tokens are live credentials stored only in the host's private SQLite registry,
outside every project workspace. Test-only accounts also use the private identity store.
Episode-bound metadata (share `id`, capabilities, review version, access policy, revoked state)
stays in `artifacts/review/shares.json`, keyed by share `id`. See [persistence.md](persistence.md).

Review media reads must stay on the authorized file, including range requests, retries and uploads.
[File pinning](../src/podcast_mcp/util/pinned_media.py) fails closed on platforms without
descriptor-relative no-follow opens, except Windows. Windows requires a fully resolved path without
links or junctions and a matching nonzero file ID (some FAT volumes and network shares lack file IDs,
so reads fail there). Windows checks can miss a parent directory replaced by a junction before
the open and restored between checks. See [relay security](host-online-relay.md#security-notes).

## Slug pools

| Pool | Guest `/r/{token}` | Mint collision? |
|------|--------------------|-----------------|
| **Active** | Usable (caps apply) | Yes — blocked |
| **Restorable** | **404** | Yes — blocked (its `revoked` cooldown row is already in place) |
| **Cooldown** | **404** | Yes — blocked until `reserved_until` |
| Free (absent) | 404 | May mint |

A slug can be minted again only when Free. A link ends by revoke or expiry and stays reserved for
`SHARE_COOLDOWN_DAYS` (365) from demotion (at revoke, or at first lookup after expiry). Idle time
never demotes a link. A mint whose sidecar write fails releases its claim with no cooldown. The
tunnel advertises usable links only
([host-online-relay.md](host-online-relay.md#studio-brings-the-tunnel-up-on-its-own)).

### Clocks

- `expires_at` is optional and set only at mint. Recovery links are the exception to "no expiry by
  default": they expire after `DEFAULT_RECOVERY_TTL_HOURS` (168) unless the host passes a TTL. A
  timestamp with a zone is that moment, one without a zone uses host local time, a date alone lasts
  through that local day, and a past moment is refused. Stored in UTC.
- Signed storage URLs for a link's audio never outlast `expires_at`
  ([Review audio](host-online-relay.md#review-audio-mp3-and-object-store-bypass)).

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

A review link works until the host stops sharing it, and idle time never ends it (`last_used_at` is
display-only, throttled by `LAST_USED_TOUCH_MIN_INTERVAL` of 1 h). A host may opt in to
`expires_at` at mint on the CLI (and, for record rooms, `create_record_room_tool` and
`POST /api/shares/record`), with no per-link Extend. Once `expires_at` passes, the link stops
working as if revoked.

Product copy says links do not expire, shows a date only when set, and calls revoking **Stop
sharing** (or **End room** in Record's header for the current room, Invite's for an earlier one;
[communication philosophy](communication-philosophy.md#terminology)). The Invite sheet has no expiry
control (#1027) and sends a restorable revoke (`restorable: true`), so the link dies at once and a
toast offers Undo for `restore_ms` ([Restorable revoke](#restorable-revoke)).

## A link survives Undo and Redo

Review links reference a review version in `review.versions`, and History moves keep
`review.versions` and the active choice
([history.md](history.md#review-versions-are-not-history-steps)), so Undo and Redo never end a
link. A missing version blocks access without revoking the link or exposing live data
(`frozen_review_view_unavailable` for frozen links, `review_version_not_found` for others), and
access resumes if the version returns.

## Restorable revoke

A revoke with `restorable_for` is undoable until that window ends (clamped up to 30 s). Only host
REST routes pass `restorable: true`; the CLI, MCP, and internal revokes are final.

- Guests are refused at once and the token stays reserved, just as after a final revoke.
- Irreversible effects (object-store and proxy deletes, a room's session summary and land cleanup)
  wait until the window ends. Until then, the link still holds its review media against another
  link's revoke.
- A record room parks and restores atomically, every token or none, except a registry link with no
  sidecar row (ended for good and counted in `not_restorable`). Restoring is refused if another
  record room is live for the episode. A single record token is never parked.
- Restore returns the same token and `id`, never past the link's own `expires_at`.
- Correctness never depends on the sweep timer: listing, restore, minting a record room or Listen
  link, and host start sweep too.
- A final revoke has no Undo. When a room End offers Undo, Studio shows `not_restorable` for links
  Undo cannot bring back, and the host API returns revoked tokens. A repeated End may lose that
  count if saving it in the sidecar failed.

### REST surface

Share management routes under `/api/shares/*` are host-only (`require_host`), so a guest or
relayed caller holding a link cannot undo its own revoke.

## Host registry (sqlite)

The default path is `~/.podcast_mcp/share_registry.sqlite`. Pin it with
`export PODCAST_SHARE_REGISTRY="$HOME/.podcast_mcp/share_registry.sqlite"` (used verbatim) so GUI,
CLI and tunnel share one file. All access goes through `ShareRegistryProtocol`
(`services/collaboration/share_registry.py`). Do not hand-edit the database or add a second token
index. Treat it as capability-adjacent.

- `recording_key_secret` is host-local and never enters project data or guest responses; a relay
  backend must not expose it. Registry backup preserves the recording identities it derives; deleting
  the database or using another installation's resets them.
- Stop every registry-owning process before deleting or replacing the database: open connections keep
  the old one.
- The registry and its WAL, SHM and journal files must be private, under ancestors that other accounts
  cannot replace (POSIX `0600` files in a `0700` folder). Anything else refuses with
  `registry_not_private` and is not repaired (an owned parent folder's POSIX mode is the one thing
  tightened).
- On POSIX, `artifacts/review` must be owned by the host user and not writable by group or others,
  and its staging folders private (`0700`); otherwise publishing refuses with
  `review_artifacts_not_private`.
- Guests and relayed callers get the same error code with a fixed message: no path, command or account
  identifier.

The registry and backups need trusted paths without symlink aliases or unsafe ACLs. On Windows
both require local NTFS. These checks cannot revoke open handles or protect against the host
account or an administrator changing the files.

### Backup / restore

A backup is a whole-database snapshot carrying `pending_revokes`, so a restored backup honours an
in-flight undo window and the next sweep finalizes due rows.

```bash
podcast review backup-registry
# or
podcast review backup-registry --dest ~/Backups/share_registry.sqlite
```

Creates a new single SQLite file without modifying existing files; `--dest` requires an existing
trusted private directory. To restore: stop every registry-owning process (GUI, tunnel, CLI, MCP),
preserve the old database and its `-wal`, `-shm`, and `-journal` files as one stopped set, ensure
none of those sidecars remain at the restored target, install the backup at `PODCAST_SHARE_REGISTRY`
(or the default path), and restart.

## Project sidecar

`artifacts/review/shares.json` holds one row per share, keyed by share `id`.

- It never holds a token or workspace path (writers drop both, readers ignore either), so a copied
  workspace carries no working link.
- The registry alone maps tokens to workspaces and lays its row over the sidecar row, so an edited
  sidecar cannot redirect a link or change its capabilities, role or kind.
- An episode moved by hand keeps its links once the host locates it with **Find…** on its Home
  card: the old project file must be gone and the new folder must list every one of those links by
  `id`. See [persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage).

## Record sessions

A record link is a second share kind (`record`) on the same registry, pools and rate limits; the `/r/`
or `/rec/` prefix must match the kind. Room behavior is in [recording-session.md](recording-session.md).

- Record rooms are link access only (`require_sign_in` is rejected).
- A room whose target is `start` (`record_target_tool`) moves existing episode content later when its
  session lands.
- Removing a participant closes the link they joined through to new identities (`invite_closed`) while
  existing leases keep working. If removal cannot be attributed to a link, every invite of the room
  closes until the host makes a new room. A replacement invite keeps the room, role and expiry.
- A recovery link (`recover` capability only) is scoped to `(session_id, participant_id)` with no
  live room socket or commands. It survives ending the room and never keeps a room open.
- `video` is granted only to `guest` and `producer` invites when `PODCAST_VIDEO` is on
  (`video_disabled` otherwise).
- Minting a new room is refused while the active room is `recording` or `paused`. A successful mint
  ends every guest and producer token of earlier rooms with no Undo. A stopped take can be left
  behind; `--land-first` lands finished recordings first (incomplete uploads cannot be landed).
  `record_stale_links` means the new room is live but earlier links may still work.

## Multi-host future (relay)

The unique-token allocator is host-local; a relay-owned one is **not implemented** ([ROADMAP.md](../ROADMAP.md)).

## Roles and general access

Shares have two independent axes (like Google Drive):

| Axis | Values | Default |
|------|--------|---------|
| **General access** | `link` (Anyone with the link) · `restricted` (ACL + sign-in) | `link` |
| **Role** | Viewer · Commenter · Editor, as in Google Docs | Commenter |

Each role expands to one capability set in `services/collaboration/share_capabilities.py`, and the
role decides the document commands. `mcp` is an opt-in on any role (`--with-mcp`); browser and share
MCP share one capability set. See [host-online-relay.md](host-online-relay.md) § Share capabilities.

A new review link starts on the active version, else the newest one whose mix is on disk, else a newly
published "Share mix"; the chosen version becomes active when an unpinned link would otherwise play
another. It follows the latest version unless pinned (`freeze` or a `review_version_id`).

Minting fails closed: omitting the role mints a Commenter link, while an unknown role, empty
capability list, or unknown capability name raises (`capabilities_for_role`, `normalize_capabilities`)
and mints nothing.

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

A Viewer can view and play (`play` and `view`). A Commenter can also comment (`comment`, `reply`,
`action`) and suggest (`suggest`). An Editor can also edit directly (`edit`) and approve or reject
the suggestions they can see. There is no suggest-only level: a share holding `suggest` without the
rest of the Commenter set runs no document command, acts as a Viewer if it holds both `play` and
`view`, and otherwise has no review role. Live vs pinned behavior follows
[D-review-live-vs-pinned](#decision-unpinned-review-links-are-live-pinned-links-are-frozen).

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

- **Pinned Viewer / Commenter and Deliver Listen links** (`follow_latest=False`, minted with
  `freeze: true` or a `review_version_id` pin) receive the frozen published snapshot and `?v=`
  exact-version audio, with no host presence (never showing `"Being edited"`). Commenters can still
  comment, but document commands (suggesting a cut/mute, retiming own suggestions) fail with `403
  frozen_review_view`, so Studio hides **Suggest a cut** and Cut/Mute/Retime controls. A pinned
  play-only link keeps its published mix. If the published version or timeline is missing, guests are
  asked to request a new link; `Pause sharing` is refused (`409 share_pause_not_live`). See
  [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605).
- **Unpinned Viewer, Commenter, Editor, and pinned Editor links** are live: live project and
  document state, WebSocket deltas, live host/peer presence (including `"Being edited"` while the
  host holds an edit selection, cleared on idle/blur/pause/disconnect), and live audio via
  `ProxyEngine`. Unpinned Commenters can suggest cuts; Viewers stay listen-only.
- **Paused unpinned review links** (`POST /api/shares/{token}/pause`, CLI `podcast review
  pause-share`, MCP `set_review_share_paused_tool`): holds the link on a frozen timeline/proxy
  snapshot (`"Updates paused"`) without revoking or rotating it while keeping live comments open.
  **Resume sharing** restores live sync without reloading. While paused, Studio hides edits, cuts,
  suggestions, and an Editor's Deliver (`utils/pausedShares.ts`), and the server refuses them and
  serves no live audio.
  - Pausing builds the proxy manifest and copies every piece, failing with
    `share_pause_audio_unavailable` if a piece is missing/damaged, an edit lands mid-build, or disk
    is full.
  - If a recording is missing or freed to a bucket, pausing saves no proxy audio (and fetches nothing
    from the bucket), so proxy requests return `409 paused_review_view_unavailable` even after the
    recording returns until the host resumes and pauses again (a current saved premix is still
    served; an episode with no recording pauses with an empty manifest). Links paused by an earlier
    version without a saved manifest also return `409 paused_review_view_unavailable`.

### Decision: Commenters can select a range of Script words

<!-- decision
id: D-commenter-range-select
status: accepted
date: 2026-11-04
decided-by: calebn
evidence:
- Owner approved range selection for commenters
- #3151, #3157
manual-review: the reviewer of a Script selection change checks a Commenter link
-->

A Commenter on a live link can select a range of Script words and suggest Cut or Mute on it.

### Decision: Editor links keep the Deliver stage

<!-- decision
id: D-editor-keeps-deliver
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- Owner: "Keep it" when asked whether Editor-link guests keep the Deliver tab
manual-review: the reviewer of stage access checks that an Editor still has Deliver
-->

A guest on an Editor link can open Deliver.

### Episode approval

Review links other than the Deliver Listen link carry an approval state per share `id` in
`artifacts/session/sync.db`, never in the project file or History. Every review role reads it; only a
Commenter or Editor approves or withdraws. A pinned link approves its pinned version; a live link's
approval turns `changed_since_approved` when heard audio changes, not for comments, show notes,
chapters, or track labels. Approval is informational and never blocks host edits or delivery. At
either `agent_review` setting, an assistant's `clear_review_approval_tool` call waits for the host. A
paused link refuses approving.

#### Decision: Comment links can approve the episode without blocking

<!-- decision
id: D-episode-approval-sign-off
status: accepted
date: 2026-12-16
decided-by: calebn
evidence:
- Owner: "it doesn't actually have an immediate affect, just gives a sign off, that sounds fine"
- #3127, #5998
enforced-by:
- tests/test_live_approval.py::test_live_approval_lifecycle_non_audio_vs_audio_and_undo
-->

A person on a comment link can approve the episode. It is a sign-off only and never blocks the host's edits or delivery.

### Guest proxy audio

A guest's proxy chunks hold only audio that a clip on the shared timeline plays: cut/deleted spans,
unused takes, fully muted spans, ignored words, and muted tracks are zeroed, while clip gain, fades,
volume envelopes, Lower mutes, and crossfade borrow audio stay in. Paused links serve their saved
snapshot chunks (snapshots without masked chunks are refused until resumed and paused again). Later
cuts cannot recall audio or transcript words already received.

### Guest picture

A link that shows picture sends camera previews and stills, never originals, file names, or paths.
Camera files are sent only for stretches where that camera is on screen (alone or in grid; other
spans hold the nearest played frame, and off-screen cameras return 404). The same applies to b-roll;
a camera counts as off screen under full-frame b-roll (even if that b-roll cannot load), and b-roll
under other b-roll. Stills, name titles, and captions go out only as host-rendered images under
opaque keys for what the link shows. Captions contain only played words (no cut, struck, or muted
words, and none if the link cannot read words). Published and paused links follow their stored
timeline picture. See [video-editing.md § Studio & Guest UI surfaces](video-editing.md#studio--guest-ui-surfaces).

### Guest transcript words

Viewer and Commenter links read only words the shared timeline plays: a timed word is included when
more than half of its source span is played by a clip, and an untimed row requires its whole span to
play. All other words are omitted from utterance text, `words[]`, cutaway references, unsure-word
detail, search, and audition context across HTTP, WebSocket, and guest MCP. Published and paused
snapshots hold filtered words (pre-filter snapshots are refused until republished or repaused).
Editor links stay live even when pinned and keep cut/muted words so they can restore cuts.

### Guest waveforms and audition images

A guest's waveform bins are zero outside recording spans the link's timeline plays. Audition images
draw the played timeline window, never the raw recording file.

### Guest mix downloads

A published mix, premix, and stems are whole files, so a guest gets one only while it holds nothing
the shared timeline removed (guests are told why; files are never trimmed or swapped, and the host
keeps all files).

- Live links (and pinned Editor links) serve the published mix only while the live timeline plays
  every source span it was mixed from (`review_mix_out_of_date`), and premix/stems only while
  current (`shared_audio_out_of_date`, `shared_track_muted`). Object-store URLs are never given for
  these mixes so they cannot outlive later cuts.
- Pinned non-Editor links keep their published mix, including play-only and Listen links.
- Paused links are judged against the timeline saved at pause; missing source span records block the
  live published mix and paused links' saved audio.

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

An Editor edits and approves pending edits (`ApproveEdits`), a Commenter only suggests edits (and may
record non-blocking **Approve episode** sign-off on live or pinned review links, excluding Deliver
Listen), and a Viewer stays listen-only on every surface. The role comes from
`review_role_for_capabilities` with no extra permission levels. Assistant-made links are narrower
([carries the assistant's limits](#proposed-decision-a-link-an-assistant-made-carries-the-assistants-limits)),
and pinned Viewer/Commenter rules follow
[D-review-live-vs-pinned](#decision-unpinned-review-links-are-live-pinned-links-are-frozen).

| Role | Reads the transcript (timed words) | Transcript **Select** | Range Cut / Mute (DAW, transcript, guest MCP) | Retime a pending edit | Approve / Reject pending edits | Approve episode (live & pinned review links, excl. Listen) |
|------|-----|-----|-----|-----|-----|-----|
| Editor | Yes, with confidence and unsure words | Yes | **Cut** / **Mute** apply at once, one History step | Any visible pending edit | Any visible one, exact range proposals included | Yes (**Approve episode** / **Re-approve episode** / **Withdraw**) |
| Commenter | Yes, with confidence and unsure words | Yes | **Suggest cut** / **Suggest mute** create a pending edit for review | Only its own suggestions (pending edits its share authored) | Refused | Yes (**Approve episode** / **Re-approve episode** / **Withdraw**) |
| Viewer | Yes: text and timing only (Script follows playback, tap seeks) | No | Refused by the document-command gate | Refused | Refused | Read-only status (`403 share_capability_required` on write) |
| A share with no role | No (no document access, no transcript route answers) | No | Refused | Refused | Refused | Refused (`403 live_approval_unavailable`) |

- **Transcript filtering & overlays:** Suppressed words and struck words never reach guests of any
  role, and cut/muted words reach only Editors ([Guest transcript words](#guest-transcript-words)).
  Utterance projections strip unsupported fields and cutaways' suppressed references, while retaining
  row-level overlay validation fields (including `locked_word_indices`; allowlist trimming is tracked
  in `#3798`). Reading follows `guest_reads_transcript_words`; selecting follows
  `guest_selects_transcript_words`.
- **Cross-surface gate:** Browser routes, document commands (`policy.open_gate`), and guest MCP
  share one gate. `guest_submit_document_command` checks the command gate, while Editor MCP tools
  and browser routes (`render_preview`, `render_preview_status`, boundary context, media upload) require
  `edit_commands_allowed` (`require_share_edit`). Studio reads `rangeEditMode`,
  `canRetimePendingEdit`, and `canReviewPendingEdit` in `gui/web/src/shareMode.ts` for affordances
  only.
- **Unsure words & Editor actions:** Every Editor edit, approval, rejection, and retime is one host
  History Undo step. Multi-edit `ApproveEdits` (more than one id) leaves edits covering unsure words
  (`analysis.unsure_word_confidence`) pending with reason `unsure_word` regardless of `skip_unsure`
  (approving a single id by name still cuts). Guest `ApplySuggestedActions` (one or many) always
  leaves cuts/shortens over unsure words pending in `held` / `held_unsure` regardless of
  `skip_unsure`. Studio shows held cuts as waiting on the host and refuses Editor cuts while the
  transcript is unchecked (an Editor can run `ApplyEditPlan` or mark the transcript checked via
  `guest_transcript_refine_done` / HTTP twins; [gui-integration.md § Unsure words](gui-integration.md#unsure-words)).
- **Envelopes & podcast feed:** Editors run `SetEnvelope` (`canEditEnvelopes`), while
  Commenter/Viewer links see envelopes read-only
  ([touch-editor-decisions.md](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing)).
  Editors run `SetFeedField` / `ClearFeedField` on `item.*` keys (stamping `by: "guest"`, never
  `channel.*`); any viewing link reads `GET /api/review/{token}/feed`
  ([podcast-feed.md](podcast-feed.md#guests)).
- **Authorship & display names:** Pending edits from a share record `EditDecision.author` as
  `share:<id>` (`share_capabilities.share_author`) from the share's random registry `id`, never
  derived from the token (a recreated or recycled slug gets a new `id`). Coalescing never merges
  edits with different authors (`transcript_cuts.coalesce_edits`). Guest bootstrap
  (`GET /api/review/{token}/project`) returns the guest's `author` so Commenters retime only their
  own suggestions; agents use `agent:<slug>` and agent-authored held rows never reach guests. Display
  names (`guest_display_name`, used for comments, replies, and action `by`) are display-only: capped
  at 200 wire chars / 40 displayed chars, stripped of control chars, angle brackets, lone surrogates,
  and zero-width format chars, blank becomes `Guest`, and NFKC-folded reserved names (`Host`,
  `Agent`, `DAW`, ignoring trailing punctuation) get ` (guest)` appended.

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

A guest's clip rows carry the same step list (`timing`) as the host's so browser preview, trim
limits, and raw seek match the rendered pieces. Step times are source seconds only (no quiet spans,
evidence, or paths).

### Editor versus host

An Editor share link equals the host in most ways. The exceptions are written down and kept short.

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

An Editor link holds every host document command except comment commands (`AddComment`,
`UpdateComment`, `ResolveComment`, `DeleteComment`, `AddReply`, `SetActionDone`, `AddAction`, which
follow comment capabilities) and `HOST_ONLY_DOCUMENT_COMMANDS` (`services/document_sync/capabilities.py`,
such as `ProposeSocialClips`, `ApproveSocialClips`, `UpdateSocialClipDetails`, `SetRecordSessionName`,
`AcceptSessionSuggestion`, `SkipSessionSuggestion`, `SelectSessionTake`, `RestoreHistory`,
`SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot`, `UndeleteSnapshot`). `RenameProject` is allowed;
deleting is not. A test fails if any new command ships unclassified.

- **Author attribution (`AUTHORED_COMMANDS`):** `SuggestPendingEdit`, `EditSelectedRange`,
  `SplitAtTime`, `DeleteClip`, `ProposeChapter`, `ProposeDucking`, `ProposeEnvelope`,
  `ProposeCommand`, and `ShortenWordGaps` pass `share:<id>` (`ShortenWordGaps` uses it to skip the
  host's audio-check override; audio checks attribute guest-enabled overrides to `share:<id>`). Other
  commands record no author.
- **Payload guards (`authorize_document_payload`):** `FillRoomTone` requires `start_sec` and
  `end_sec`. Multi-id `ApproveEdits` and all guest `ApplySuggestedActions` hold cuts over unsure
  words. `AddEffect` and `ChangeEffect` forbid `model`, and `AddEffect` validates params against
  `engines/effect_filters.py` (`invalid_effect_params` on unknown keys, out-of-range numbers, or
  invalid `equalizer` `t` in `{q, h, o, s, k}`; `arnndn` `model` forbids `,`, `;`, `[`, `]`; legacy
  out-of-schema saved params also fail at render).

Owner routes stay host-only. For Editor operations in `GUEST_OWNER_ROUTES`
(`services/collaboration/guest_routes.py`), Editors use `/api/review/{token}/daw/*` (and matching
guest MCP tools where registered; `/events` streams and downloads stay HTTP-only).

- **Boundaries & jobs:** Routes without a `GUEST_OWNER_ROUTES` row deny. Request models extend
  `GuestRequest` (forbid unknown fields, reject client paths). Starts (`render_preview`,
  `pipeline_run`, `export_start`, `speaker_split`) require `PODCAST_GUEST_RENDER` and never download
  models (`409 model_needed`); status, `/events`, cancel, transcript twins, `move-lane-span`,
  `edit-impact`, `social-clips`, `deliver/status`, and file/archive downloads work without the flag.
  `GUEST_JOB_VIEW` (`services/jobs/job.py`) scopes jobs strictly by twin family (`pipeline`,
  `GUEST_EXPORT_KINDS`, `GUEST_SPEAKER_KINDS`, `render_preview`) and project (404 `job_not_found`
  otherwise); unpaused Editors see and can cancel their own or host jobs (except assistant-marked
  links and render preview), never another link's. Refusals return host status and code with fixed
  guest copy (uncoded errors become `500 internal_error`), never host messages or paths. Logs name
  `share:<id>`, never tokens.
- **Pipeline (`/daw/pipeline/*`):** Runs `GuestPipelineRunRequest` (`from_step`, `only_step`,
  `skip_steps`, `force_transcribe`, `retime_words`) against a copy of the host's working set
  without mutating it. Never runs `export_deliverables` (`400 pipeline_step_not_shared`), never
  offers `overwrite_edited`, and rejects attended projects (`409 pipeline_attended`) or busy slots
  (`409 job_running`).
- **Mastered export & downloads (`/daw/export/*`):** `GuestExportRequest` accepts only `formats`
  from `{mp3, flac, m4a}` (`GUEST_EXPORT_FORMATS`: MP3 pinned to 128 kbps, FLAC, pinned M4A; omitted
  uses host export config), writing to the episode's `export/` folder and overwriting same-named
  deliverables with no undo. Busy slots (including a mix rebuild) fail `409 job_running`. Downloads
  (`files/{id}`, `archive`, plus `HEAD`) resolve ids from a fresh listing, enforce
  `PODCAST_RATE_LIMIT_AUDIO_CONCURRENT` (`429 rate_limited`) for audio, and enforce the
  [published mix](#guest-mix-downloads) span check (files without span records are refused).
- **Insight (`/daw/edit-impact`, `/daw/social-clips`):** Live reads (even on pinned links, up to 500
  rows; `?markdown=true` up to 50 segments), redacting path-like text/ids and labeling internal
  reasons `"Edited by host"`. Studio `ProjectView` placeholders stay empty/zero until per-role
  streams exist.
- **Transcript twins (`/daw/transcript/*` + 8 MCP tools in `services/remote_mcp/allowlist.py`):**
  - `GET`/`PUT .../vocabulary`: capped at 100 entries of 100 chars, `base_revision` max 64 chars
    (`409 vocabulary_conflict`), strips show title and hand-edited track list, logs `by=share:<id>`.
  - `GET .../refine/status`, `POST .../refine/done` (`expected_fingerprint`, `notes` max 500 chars),
    `POST .../refine/waive` (`reason` max 500 chars): clears the host's transcript gate as
    `share:<id>` (shown to guests as `guest` with empty `notes`), prefixes notes/reason with
    `"From an Editor link: "`, and waivers never overwrite an already clear gate.
  - `POST .../replacement-preview` (`search` max 200 chars / 20 words, `replacement` max 500) and
    `POST .../word-timing-context` (strings max 200; `409 transcript_timing_changed`, `404
    word_not_found`): read-only (`mutate` rate bucket).
  - `POST .../export`: `formats` in `{txt, md, readable.txt, srt, vtt}` (default `md`, `srt`;
    `dry_run`, `with_text`), writes into `export/` replacing same-named files with no undo, caps
    concurrent guest transcript exports at 1 of 2 global slots (`503 export_busy`), and refuses empty
    (`409 transcript_empty`) or ambiguous combined-only readable cuts
    (`readable_timing_unavailable`).
- **Speaker twins (`/daw/speaker/*`):** `split` (`speaker_count` 2-8, max 8 `names` of 1-80 chars,
  `enrollment` max 16 spans/name, merged max 600 s/name and 1800 s total, `400 enrollment_past_end`)
  holds the host job slot; cancelling mid-commit can still leave lanes committed. `move-lane-span`
  uses the timeline at commit under `project_commit_lock`, so a concurrent edit can shift the range
  (only history params pre-read spans before the lock). Both `split` and `move-lane-span` record
  `share:<id>` as `entry.author` in History (speaker names are omitted from split history params; logs
  name `share:<id>`). Speaker doctor stays host-only.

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

The Editor does not get the routes, tools, or powers below. Dedicated guest MCP feed tools stay
deferred to `#2684`.

1. Manage share links and roles, including the MCP URL. An Editor could mint stronger links or lock
   the host out.
2. Control the recording room: start, stop, end, replace invites, land or discard takes, assign
   tracks. The live session belongs to the host.
3. Delete, move or open other projects, and anything that takes a host file path.
4. Online-sharing and tunnel setup, the host account, model downloads and settings, and API keys.
5. Publish or upload credentials and publishing to a hosting provider. Over HTTP and Deliver
   (`POST /api/review/{token}/feed/edit`, `POST /api/review/{token}/feed/write`, and `SetFeedField` /
   `ClearFeedField`), Editors can edit episode values, plain show values, and write the feed file,
   while dedicated guest MCP feed tools stay deferred to `#2684`.
6. Diagnostics bundles and agent handoff. They carry host logs and paths, and run code on the host.
7. Raw stems (`bounce`) and rendering outside the project (waveform PCM, custom export folder).
8. Deleting an episode. Renaming a project is allowed.
9. Full History diff (`GET /api/history/diff`, `history_diff_tool`), restoring earlier points
   (`RestoreHistory`), and named snapshots (`SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot`,
   `UndeleteSnapshot`). Editors undo and redo only their own edits (`UndoHistory` / `RedoHistory`).
10. Rendered seam A/B audition (`POST /api/boundary/audition`,
    `GET /api/boundary/audition/{opaque_id}/{side}`). Editors read trim/roll limits via
    `POST /api/review/{token}/daw/boundary/context`, roll or trim seams (`RollClipJoin` /
    `TrimClipEdge`), and hear the full mix.
11. Dedicated guest MCP feed tools (`feed_read`, `feed_set`, `feed_unset`, `feed_write`, deferred to
    `#2684`). Over guest MCP, an Editor writes episode `item.*` pins via
    `guest_submit_document_command` (`SetFeedField` / `ClearFeedField`) and reads via HTTP
    (`GET /api/review/{token}/feed`); plain show edits and writing the feed file stay HTTP/Deliver
    only.
12. Skipping host-only Deliver outputs (`listen` and `clips`) and reading their Deliver status rows.
    Editors skip/include `chapters`, and `feed` when listing edits are permitted (`SetDeliverSkip`,
    gated in `authorize_document_payload`), and read `episode`, `chapters`, and `feed` via
    `GET /api/review/{token}/daw/deliver/status` (`guest_deliver_status`) and `ProjectView`
    (`deliver_skip`, `deliver_empty`); `listen` and `clips` are refused and stripped.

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

Replaced for `edit` guests on 2026-10-06 by `D-guest-powers-follow-capabilities`. Agents still
propose, and export stays host-only
([daw-editing.md § Exact selected ranges](daw-editing.md#exact-selected-ranges)).

### Decision: Host agent edits wait for the host by default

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

By default (`agent_review` is `required`), a host assistant's document commands never mutate the
saved episode directly; the host can flip `agent_review` to `off` (next decision). Coding-agent
terminal `podcast` commands share this exact gate
([setup.md § Commands in a coding agent's terminal](setup.md#commands-in-a-coding-agents-terminal)).

- **Gate outcomes:** At `required`, commands are held (`pending_host_approval`, credited
  `agent:<slug>`), proposed (native pending item), allowed only on the agent's own items, allowed
  (non-destructive notes/proposals), or refused (`actor_not_permitted`). Sending
  `review_required=false` or `override_audio_checks` never bypasses the gate, and the journal ignores
  client-supplied `by` / `author` for credit. The host approves in Studio or via `podcast edit approve`.
- **Always held at either setting (`CommandSpec.loses` in `services/document_sync/command_spec.py`, `Effect` in `models/irreversible.py`):** Anything Undo
  cannot restore waits at both `required` and `off`, including file-replacing exports, `feed_write`
  (first feed file too, because it claims the episode GUID and number),
  `set_active_review_version_tool`, `clear_review_approval_tool`, and non-loopback `OpenNetworkViewer`
  without an active scoped approval.
- **When `agent_review` is `off`:** Reversible held/proposed commands apply as the agent's own
  credited History step (except `EditSelectedRange`, which stays a proposal), staged/proposed edit
  types skip review unless `review_required: true`, and an agent may approve, update, restore, undo,
  or redo only its own plain pending items or head step, and rename/delete only its own snapshots.
  Already-queued items stay pending, `override_audio_checks` stays refused, and refused commands stay
  refused. `agent_review` is checked under the project lock.
- **Held item pinning & Studio requirement:** Held items pin exact steps, settings, plan digest (e.g.
  `artifacts/held_plans/<sha256>`), file names, version, or approvals, and re-verify under the
  project lock at approval (mismatch keeps the item pending). Held pipeline runs, transcriptions,
  audio/video exports, and storage transfers require Studio to approve (`approval_needs_studio`).
  `verify_only` storage calls and no-op version/approval/track/feed writes return at once. Guests
  never see held cards or settings.

#### Tool and CLI gate rules

- **CLI twins of held document commands:** At `required`, CLI equivalents of
  `set_transcript_vocabulary_tool`, `add_glossary_entry_tool`, `remove_glossary_entry_tool`,
  `speaker_set_count_tool`, `align_done_tool`, `align_waive_tool`, `transcript_refine_done_tool`,
  `transcript_refine_waive_tool`, `speaker_attribute_tool`, `speaker_gate_track_tool`,
  `speaker_split_tool`, `speaker_move_lane_span_tool`, `speaker_merge_lane_tool`,
  `debleed_tracks_tool`, and `set_track_debleed_tool` submit the same held document commands
  (`transcript context set` waits only for terms/guest names, and refuses whole if mixed with
  another setting). `podcast record assign-track` is in `WAITS` (`record_assign_track_tool`) and
  refuses at `required` instead of submitting.
- **Review gates & History:** Gate stamps, vocabulary, glossary, and speaker count take History steps;
  cleared approvals and active review version do not (so they wait at either setting). Gates go stale
  only when reviewed content changes (transcript text for refine, clips/alignment plan for align;
  before-run align checks ignore clips), and Undo / Go back closes gates on steps without recorded
  sign-off.
- **Held at `required` (MCP + pipeline/speaker/storage):**
  - `pipeline_run` and `transcribe_track` submit `RunPipeline` (held at `required`, running/downloading
    nothing until approved; `pipeline_set_config_tool` is not held, but `services/pipeline/staged_limits.py`
    forces `analysis.transcript_refine.mode` and `align.accept.mode` to `require` at `required` and
    forbids agent edits to `transcribe.overwrite_edited`). At `required`, agents cannot replace
    hand-edited transcripts (`transcript_overwrite_refused`). At `off`, runs apply at once without
    signing reviews; approving a run with `debleed_tracks` approves de-bleed in one step.
  - `precorrect_transcript_tool` (`dry_run=false`), `transcript_refine_done_tool`,
    `transcript_refine_waive_tool`, `align_done_tool`, `align_waive_tool`,
    `set_transcript_vocabulary_tool`, `add_glossary_entry_tool`, `remove_glossary_entry_tool`,
    `speaker_set_count_tool`, `debleed_tracks_tool`, `set_track_debleed_tool`,
    `speaker_gate_track_tool`, `speaker_attribute_tool`, `speaker_split_tool`,
    `speaker_move_lane_span_tool`, `record_assign_track_tool`, and `speaker_merge_lane_tool` wait at
    `required`. `speaker_split_tool` ignores `agent`-sourced speaker counts. `speaker_enroll_tool`
    writes only a voiceprint cache, so it stays open except where it would replace a voiceprint
    made from a chosen range. `propose_grounded_copy_tool` already writes only pending proposals
    the host decides (`replace_pending` drops only agent-authored rows).
  - `storage_sync_tool` and `storage_restore_tool` submit `TransferOriginals` (held at `required`).
- **Held at either setting:** `set_active_review_version_tool`, `clear_review_approval_tool`,
  `feed_write`, and exports that would replace a file (`export_transcript`,
  `export_social_clips_tool`, `export_audio_tool`, `render_final`, `export_video_tool` wait whole on
  overwrite, refreshing feed/artwork only for episode exports and removing omitted Part formats;
  `target` loudness copies never overwrite and `bounce_audio_tool` names files to the second).
  New-file exports run immediately unless a conflicting file appears by commit.
- **Refused at either setting (`actor_not_permitted`):**
  - Host-only non-command MCP tools: `resolve_triage_item_tool`, `track_add`, `track_set_media_tool`,
    `decide_grounded_copy_tool`, `kit_apply_tool`, `join_label_tool`, `storage_set_mode_tool`,
    `storage_release_tool`, `storage_collect_tool` (`apply=true`; dry run stays open), and
    `channel.*` keys on `feed_set` / `feed_unset`.
  - Protected defaults & actions: `cancel_export_tool`, `record_discard_take_tool`,
    `record_refuse_removed_audio_tool`, `record_video_delete_tool`, `update_listen_link_tool`,
    `pipeline_set_config_tool(reset=true)`, export formats with `extra_args`, and
    `publish_review_version_tool` unless `set_active=false` and existing unpinned links would not play
    the new mix (first version may use `set_active=false`; checked before encoding).
  - `record_video_add_tool` is refused at `required`.
  - Collision-refused path writers: `ingest_verify_alignment_tool` / `ingest_suggest_alignment_tool`
    (non-empty/existing `diag_dir`), `ingest_import_folder_tool` (existing manifest), and
    `episode_create` (existing episode folder).
  - Direct-write CLI commands with `Effect` (`feed write`, `feed set`/`unset` on `channel.*`,
    deciding grounded copy, changing the active review version played by links, `review approval clear`,
    `review update-listen-link`, `review backup-registry`, discarding takes, refusing removed guest
    audio, deleting held video, originals-mutating storage commands, `kit remove`, `segment remove`,
    `storage byo add`/`remove`, `relay bucket-setup`, `fixture seed-transcript`,
    `episode mark-streams-current`, replacing named/export files, creating shows, replacing ingest
    manifests). Other direct-write CLI commands refuse only at `required`.
- **Delegated sharing & recording (`services/collaboration/delegated_sharing.py`):**
  - Loopback `open_gui_tool` / `podcast gui` run immediately. Non-loopback Studio binds
    (`open_gui_tool(host=...)`, `podcast gui --host ...`, `POST /api/shares/network-viewer`,
    `OpenNetworkViewer`) run immediately only with an active scoped host approval in
    `artifacts/session/sync.db`; otherwise they hold `OpenNetworkViewer` (`pending_host_approval`) at
    either `agent_review` setting, and Studio approval launches immediately without re-running.
  - Assistants may create/pause/end review, Listen, and record links and run recording sessions at
    either setting: `create_review_share_tool` (including Listen), `deliver_review_share_tool`,
    `deliver_record_invite_tool` (uses hosting browser keys; refuses `role="producer"` with
    `producer_invite_host_only` and closed browsers with `host_browser_keys_unavailable`),
    `create_record_room_tool`, `revoke_record_room_tool`, `set_review_share_paused_tool`,
    `record_start_tool`, `record_resume_tool`, `record_room_tone_tool`, `record_pause_tool`,
    `record_stop_tool`, `record_marker_tool`, `record_pre_roll_tool`. Share/deliver without
    `version_id` auto-publishes/activates as needed; Listen links publish without stealing active when
    another active version exists. Assistant-minted links carry the assistant's limits (next decision).
    Studio treats host HTTP calls without `X-Sharecut-Agent` as human, and with that header at
    `required` refuses updating a Listen link or undoing it.
- **Open derived / ephemeral / direct tools:** `pipeline_analyze_tool` (`apply=true` edits in-memory
  working set), `play_audio_tool`, `play_transcript_query_tool`, `play_compose_tool`, `play_ab_tool`,
  `play_pending_preview_tool`, `play_compare_tool`, `hear_session_suggestion_tool`,
  `play_ab_wavs_tool`, `triage_review_queue_tool`, `audition_context_tool`, `render_preview`,
  `set_session_mode_tool`, `set_session_playing_tool`, `set_session_region_tool`,
  `set_session_selection_tool`, `seek_session_tool`, `stop_session_tool`, `audio_diagnostics_tool`,
  `kit_save_tool`, `model_download`, `record_land_tool`, `record_target_tool`, `segment_save_tool`,
  and `submit_document_command_tool` (subject to the command gate). Jobs, publication, and landing
  still follow the rules above.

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

A link minted by a host agent (MCP, or CLI in a coding agent's terminal) carries `minted_by`
(`agent:<name>`) in the registry and `shares.json`. Anyone holding a marked link inherits the
assistant's limits permanently; for unrestricted Editor powers, the host must mint the link in
Studio.

Document commands and comments follow the share's role narrowed to the assistant's verdict under
[agent review](#decision-the-host-chooses-whether-assistants-wait-for-review): held/refused actions
refuse (`403` / tool error `assistant_link_limited`), `propose` becomes a suggestion, own-only limits
apply to the link's own items, audio checks are never overridden, and staged cuts, edit plans,
chapters, envelopes, or ducking always wait as suggestions (even at `off`). Other mutating actions
follow `services/collaboration/assistant_link.py` (unlisted mutations refuse):

| On a marked link | Actions (HTTP route and its guest MCP tool) |
|---|---|
| Judged by the gate | document command, comment, reply, action done |
| Runs | render preview, replacement preview, word timing context, boundary context, range audio, media upload, cancel a staged upload |
| Refused while agent review is `required` | speaker split (rechecked before commit), move a lane span |
| Refused at either setting | set or clear episode approval, pipeline run, export, transcript export, vocabulary save, refine done and waive, feed write and edit, cancel a pipeline, export or speaker job |

Reading is unchanged, and record links work normally for recording and comments. Assistants never
receive a person-made link's credentials (`podcast review list-shares` and
`create_review_share_tool(listen=True)` omit `token`, `url`, `mcp_url` with `link_hidden`;
`podcast review backup-registry`, person link delivery/QR `GET /api/shares/{token}/qr`, and person
recovery/room tokens are refused or omitted, and delivering a record invite into a person's room
adds the assistant's own link). Guest UI still renders Approve/Export buttons (server refuses);
Editor person-links can approve a marked link's suggestions, while only the host decides an
assistant's own proposals. Older unmarked links and older Studio builds lack this enforcement
(restart Studio after updating); local processes with shell access can still reach the registry or
host API.

### Decision: The host chooses whether assistants wait for review

<!-- decision
id: D-host-chooses-agent-review
status: accepted
date: 2026-12-20
decided-by: calebn
evidence:
- owner, #3125 item 4: the host can do everything; one host switch lets the host's own agents apply edits without waiting, and the default stays waiting
- #3125 design ruling 13 + #6321: at `required`, `ProposeTighten` (`propose_tighten_replaces` via `_keep_on_reproposal`) and `ProposeSocialClips` (`propose_social_clips_replaces` via `_keep_on_reproposal`) apply when a run replaces nothing and stay held otherwise (`HoldIf`); at `off` both apply unconditionally
enforced-by:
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

`ProjectMeta.agent_review` is `required` (default) or `off`. Only the host person changes it via
`SetAgentReview` (Settings switch or `podcast episode set-agent-review --mode required|off`, which
prints `previous` and `agent_review`, plus `unchanged: true` on no-op). Settings displays pending
assistant count and last-change source; Review Queue shows a chip while `off`. `SetAgentReview`
takes a `host_person` journal row and no History step (Undo/Redo/`RestoreHistory` do not touch it).
Agents get `actor_not_permitted`, guests get `share_capability_required` (and never see the field;
events project as `ExternalMutate`), and no MCP tool submits it (`submit_document_command_tool`
refuses it). `podcast info` and MCP session state expose the value to host callers.

`off` applies the relaxed policy in
[Host agent edits wait for the host by default](#decision-host-agent-edits-wait-for-the-host-by-default),
re-checking `agent_review` under the project lock and retrying once on concurrent change
(`agent_review_changed` on a second change).

`ProposeTighten` and `ProposeSocialClips` use `HoldIf`: at `required`, an agent applies them
directly when replacing nothing (`propose_tighten_replaces` is false when all existing decisions
pass `edits/tighten/propose.py::keep_on_reproposal`, and `propose_social_clips_replaces` is false
when all existing candidates pass `clips/social.py::_keep_on_reproposal`), and holds them otherwise (including
host-retimed hits and host-retitled candidates), rechecked under the project lock; at `off` both
apply unconditionally ([#6321](https://github.com/calebn/sharecut-studio/issues/6321)).

Agent detection relies on cooperative clients: unmarked terminals act as host, agent names are
client-claimed, CLI preflight checks cannot prevent a concurrent switch to `required`, and local
file edits outside the journal can evade Studio's change notice (edits still remain in History).

### Login policy

Production public shares are **link only**. Restricted /
`require_sign_in` minting is refused unless `PODCAST_SHARE_ACCOUNTS=1` (stub
testing). Optional provider account UI is installed and documented separately.
MCP SDK OAuth is **not** the document ACL.

## Identity (Restricted shares) — not production

Backend stubs exist under `services/share_auth/` and `/auth/*`, but by default `/auth` is
**not mounted** and Restricted shares cannot be minted. Leftover Restricted
tokens still 401 via `ShareIdentityMiddleware`.

Accounts mode is for tests and stays off in production until registration verifies email ownership
(a first registrant can receive a later invite for that address until verified; verification keeps
invites). Every `/auth` handler passes `next` through `safe_next_path` (`util/safe_redirect.py`).
Registration never replaces an existing password, and verifying an email drops prior passwords,
sessions, passkeys, and agent credentials. The magic sign-in link prints or returns only on
loopback non-relayed requests with `PODCAST_MAGIC_LINK_PRINT=1`. See [persistence.md](persistence.md).

## Security notes

- On **link** shares the token **is** the capability set (`play` / `view` /
  `comment` / `reply` / `action` / `suggest` / `edit` / `mcp`). Treat URLs as
  secrets (forwardable, same threat model as Docs link sharing).
  `view` includes live presence and canvas ghosts, so anyone with `view` on an unpinned, unpaused
  link sees the host's cursor, selection, playhead, and viewport.
- Guest failures use explicit coded refusals (`CodedError.guest_message()`, never host text or
  paths; unmarked errors return fixed `internal error` while host logs keep tracebacks). See
  [host-online-relay.md](host-online-relay.md#security-notes).
- Guest JSON never includes host absolute paths; episode JSON stores workspace-relative paths only
  (`workspace_dir: "."`). Rate limits: [host-online-relay.md](host-online-relay.md) § Rate limiting.
- Do not publish token lists.
- **Tunnel binding (not the mint registry):** advertising a share to the relay signs an HMAC claim
  with the host's tunnel secret; the relay keeps each token's binding across disconnects and refuses
  other hosts' claims. This is separate from the future relay-owned allocator above.
