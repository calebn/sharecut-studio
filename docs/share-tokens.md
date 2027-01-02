# Share tokens

Public review URLs are `{base}/r/{token}` and record URLs `{base}/rec/{token}`. New tokens are
coolname word slugs. Tokens are live credentials. They belong in the host's private SQLite registry,
outside every project workspace. Test-only accounts also use the private identity store.
Episode-bound metadata (share `id`, capabilities, review version,
access policy, revoked state) stays in the project sidecar `artifacts/review/shares.json`, keyed by
the share `id`. See also [persistence.md](persistence.md).

Review media reads must stay on the authorized file, including range requests, retries and uploads.
[File pinning](../src/podcast_mcp/util/pinned_media.py) fails closed on platforms without
descriptor-relative no-follow opens, except Windows. Windows requires a fully resolved path without
links or junctions and a matching nonzero file ID. Some FAT volumes and network shares lack file IDs,
so reads fail there. The Windows checks can miss a parent directory replaced by a junction before
the open and restored between checks. See [relay security](host-online-relay.md#security-notes).

## Slug pools

| Pool | Guest `/r/{token}` | Mint collision? |
|------|--------------------|-----------------|
| **Active** | Usable (caps apply) | Yes — blocked |
| **Restorable** | **404** | Yes — blocked (its `revoked` cooldown row is already in place) |
| **Cooldown** | **404** | Yes — blocked until `reserved_until` |
| Free (absent) | 404 | May mint |

A slug is minted again only once it is Free. A link ends by revoke or by its expiry, and then stays
reserved for `SHARE_COOLDOWN_DAYS`, counted from when the registry demotes it (at the revoke, or at
the first lookup after expiry). Idle time never demotes a link. A mint whose sidecar write fails
releases its claim with no cooldown. The tunnel advertises usable links only
([host-online-relay.md](host-online-relay.md#studio-brings-the-tunnel-up-on-its-own)).

### Clocks

- `expires_at` is optional and set only when a link is made. A recovery link is the exception to "no
  expiry by default": it expires after `DEFAULT_RECOVERY_TTL_HOURS` unless the host passes a TTL. A
  time with a zone is that moment, a time without one is the host computer's local time, a date
  alone lasts through that day there, and a moment that has passed is refused. It is stored in UTC.
- A signed storage address for a link's audio never outlasts that date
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

A link names a review version, and the version list lives in the project file. History moves keep `review.versions` and the active choice (see [history.md](history.md#review-versions-are-not-history-steps)), so Undo and Redo never end a link. A missing version blocks access without revoking the link or exposing live data.
Frozen links return `frozen_review_view_unavailable`. Other links return `review_version_not_found`.
Access resumes when the version returns.

## Restorable revoke

A revoke with `restorable_for` is undoable until that window ends. Only the host REST routes ask for
it; the CLI, MCP and internal revokes are final.

- Guests are refused at once and the token stays reserved, exactly as after a final revoke.
- Irreversible effects (object-store and proxy deletes, a room's session summary and land cleanup)
  wait until the window ends. Until then the link still holds its review media against another
  link's revoke.
- A record room parks and restores as a whole, every token or none, except a link the registry holds
  with no sidecar row: it is ended for good and counted in `not_restorable`. Restoring is refused while
  another record room is live for the episode. A single record token is never parked.
- Restore returns the same token and `id`, never past the link's own `expires_at`.
- Correctness never depends on the sweep timer: listing, restore, minting a record room or Listen link,
  and host start sweep too.
- A final revoke has no Undo. When a room End offers Undo, Studio shows a count
  (`not_restorable`) for links Undo cannot bring back. The host API returns revoked tokens.
  A repeated End may lose that count if saving it in the sidecar failed.

### REST surface

The share management routes are host-only, so a guest or relayed caller holding a link cannot undo
its own revoke.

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
  cannot replace (POSIX: `0600` files in a `0700` folder). Anything else is refused with `registry_not_private` and not repaired (an owned
  parent folder's POSIX mode is the one thing tightened).
- On POSIX the review artifacts folder must be owned by the host user and not writable by group or others, and
  its staging folders private (`0700`); anything else is refused with `review_artifacts_not_private`.
- Guests and relayed callers get the same error code with a fixed message: no path, command or account
  identifier.

The registry and backups need trusted paths without symlink aliases or unsafe ACLs. On Windows
both require local NTFS. These checks cannot revoke open handles or protect against the host
account or an administrator changing the files.

### Backup / restore

A backup is a whole-database snapshot, so it carries `pending_revokes` with the other tables:
a restored backup still honours the undo window of a link revoked just before the snapshot, and
the next sweep finalizes the rows that are due.

```bash
podcast review backup-registry
# or
podcast review backup-registry --dest ~/Backups/share_registry.sqlite
```

Creates a new single SQLite file and never modifies an existing one. `--dest` requires an existing
trusted private directory.

To restore, stop every registry-owning process (GUI, tunnel, CLI and MCP servers). Preserve the old
database together with its `-wal`, `-shm` and `-journal` files as one stopped set, leave none of
those sidecars at the restored name, install the standalone backup at `PODCAST_SHARE_REGISTRY` (or
the default path) in the private host directory, and restart.

## Project sidecar

`artifacts/review/shares.json` holds one row per share, keyed by the share `id`.

- It never holds a token or a workspace path, so a copied workspace carries no working link. Every
  write drops both, and readers ignore either.
- The registry alone says which folder a token opens. Its row is laid over the sidecar row, so an
  edited sidecar cannot redirect a link or change its capabilities, role or kind.
- An episode moved by hand keeps its links only once the host points to it with **Find…** on its Home
  card: the old project file must be gone and the new folder must list every one of those links by
  `id`. See [persistence.md](persistence.md#decision-share-tokens-stay-in-private-storage).

## Record sessions

A record link is a second share kind on the same registry, pools and rate limits; the `/r/` or `/rec/`
prefix must match the kind. Room behavior is in [recording-session.md](recording-session.md).

- Record rooms are link access only (`require_sign_in` is rejected).
- A room whose target is `start` (`record_target_tool`) makes its session, when it lands, move everything
  already in the episode later.
- Removing a participant closes the link they joined through to new identities (`invite_closed`);
  existing leases keep working. If the removal cannot be attributed to a link, every invite of the
  room closes until the host makes a new room. A replacement invite keeps the room, role and expiry.
- A recovery link is scoped to one `(session_id, participant_id)` with the `recover` capability only:
  no live room socket or commands. It survives ending the room and never keeps a room open.
- `video` is granted only to `guest` and `producer` invites, only when `PODCAST_VIDEO` is on
  (`video_disabled` otherwise).
- A new room is refused while the active room is `recording` or `paused`. A successful mint ends every
  guest and producer token of earlier rooms, with no Undo. A stopped take can be left behind.
  Use `--land-first` to save finished recordings before creating a room. An incomplete upload
  cannot be landed. If the host reports `record_stale_links`, the new room is live but earlier
  links may still work.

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
MCP always share one capability set. See [host-online-relay.md](host-online-relay.md) § Share
capabilities.

A new review link starts on the active version, else the newest one whose mix is on disk, else a newly
published "Share mix"; the chosen version becomes active when a link that follows the latest version
would otherwise play another. It follows the latest version unless it is pinned (`freeze` or a version
id).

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
Commenter set runs no document command. It is a Viewer only if it has both `play` and `view`.
Otherwise it has no review role.

Unpinned Viewer and Commenter links are live, so an unpinned Commenter can
**Suggest a cut** again ([D-review-live-vs-pinned](#decision-unpinned-review-links-are-live-pinned-links-are-frozen)).
Pinned Viewer and Commenter links (`freeze: true`) play the published
version. Commenters can still comment, but document commands such as suggesting
a cut or mute are refused with `frozen_review_view`, so the page does not offer
them: no **Suggest a cut** in the selection bar, no Cut or Mute range rows in
Commands and shortcuts and no retiming of the Commenter's own suggestion. Editor links, the host,
and unpinned links stay live. A pinned play-only link keeps its published mix.
A pinned Viewer or Commenter link whose published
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

Only a **pinned** Viewer or Commenter link (a share row with `follow_latest=False`,
minted with `freeze: true` or a `review_version_id` pin) and a Deliver Listen
link get the frozen published snapshot. An **unpinned** (`follow_latest=True`) Viewer, Commenter or Editor link is live: the live project and document state, live WebSocket deltas, live host and peer presence (including the calm `"Being edited"` region indicator while the host holds an active edit selection/range, cleared on idle/blur/pause/disconnect), and live audio through `ProxyEngine`. The host can temporarily **Pause sharing** (`POST /api/shares/{token}/pause`, CLI `podcast review pause-share`, MCP `set_review_share_paused_tool`) to hold the link at a frozen timeline/proxy snapshot (`"Updates paused"`) without revoking or rotating it while keeping live comments open; **Resume sharing** restores live sync without reloading. While it is paused, the web page offers its guest no edit, cut or suggestion, closes an Editor's Deliver, and says why (`utils/pausedShares.ts`), because the server refuses them. A paused link never serves live audio. Pause builds the proxy manifest and copies every piece into the snapshot, and it fails with `share_pause_audio_unavailable` when it cannot (a damaged or missing piece, an edit that lands during the build, a full disk). When a recording is missing from the host's computer or freed to a bucket, so the live link cannot build its audio either, the link pauses with no saved proxy audio, so the web timeline does not play: it answers `409 paused_review_view_unavailable` for proxy requests, also after the recording returns, and pausing fetches nothing from the bucket. A current premix saved at pause is still served. Restore the recording, resume and pause again to save the proxy audio. An episode with no recording pauses with an empty manifest. A link paused by an earlier version with no saved manifest answers `409 paused_review_view_unavailable` for proxy requests; resume it and pause again. An unpinned Commenter can **Suggest a cut** again while live; a Viewer stays listen-only. A pinned Viewer or Commenter link keeps `frozen_review_view` (`403`) on document commands, `?v=` exact-version audio, no host presence (never showing `"Being edited"`) and live comments, and refuses Pause sharing (`409 share_pause_not_live`). See [Frozen review view](gui-viewer.md#frozen-review-view-for-guests-3605).

### Episode approval

Review links other than the Deliver Listen link carry an approval state per share `id`, kept in
`artifacts/session/sync.db`, never in the project file or History. Every review role reads it; only
a Commenter or Editor approves or withdraws. A pinned link approves its pinned version; a live
link's approval turns `changed_since_approved` when the heard audio changes, not for comments, show
notes, chapters or track labels. Approval is informational and never blocks host edits or delivery.
At either agent review setting an assistant's `clear_review_approval_tool` call waits for the host.
A paused link refuses approving.

### Guest proxy audio

A guest's proxy chunks hold only the audio that a clip on the shared timeline plays. Samples of a cut
or deleted span, an unused take, a fully muted span, an ignored word and a muted track are zero. Clip
gain, fades, the volume envelope, a Lower mute and the audio a blending crossfade borrows past a clip
edge play, so they stay in. A paused link holds the chunks of its snapshot. A snapshot
without masked chunks is refused until the host resumes sharing and pauses again. Later cuts
cannot recall audio or transcript words a guest has already received.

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

A Viewer or Commenter link reads only the words the shared timeline plays: a word is played when more
than half of its source span is in a span a clip plays, by the guest proxy audio rule. A row
without timed words requires its whole span to play. Every other
word is left out of utterance text, `words[]`, cutaway word references, unsure-word detail, transcript
search and audition context, on HTTP, WebSocket and guest MCP alike. A published version and a paused
link hold the filtered words of their timeline. An Editor link is served live even when pinned, and its
editing views keep cut and muted words, because it can restore any cut. A published or paused snapshot
from before words were filtered answers that its view is unavailable until the host publishes or pauses
again.

### Guest waveforms and audition images

The same rule covers pictures of the audio. A guest's waveform bins are zero outside the recording
spans the link's timeline plays. Audition images draw the timeline window as it plays, never the
recording file.

### Guest mix downloads

A published mix, the premix and the stems are whole files, so a guest gets one only while it holds
nothing the shared timeline has removed. A guest is told why; the file is never swapped or trimmed. The
host keeps every file.

- A live link (and a pinned Editor link) serves the published mix only while the live timeline still
  plays every source span it was mixed from (`review_mix_out_of_date`), and the premix and stems only
  while current (`shared_audio_out_of_date`, `shared_track_muted`). It never hands out an object-store
  URL for the mix, which would outlive a later cut.
- Every pinned non-Editor link keeps its published mix, including play-only and Listen links.
- A paused link is judged against the timeline saved at pause. Missing source span records block
  the live published mix and a paused link's saved audio.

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
and unpinned links stay live. A pinned play-only link keeps its published mix.
A pinned Viewer or Commenter link whose published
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
the show's `channel.*` settings). Guest pins carry `by: guest`. Commenter and Viewer links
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

Guest comment and reply names are display labels only (`guest_display_name`: trimmed, no control characters or angle brackets, 40 characters, Host, Agent and DAW suffixed ` (guest)`, blank is Guest) and never feed a capability check; the action-item `by` label gets the same treatment, the three fields are capped at 200 characters on the wire, and lone surrogates and zero-width-only names are dropped. Reserved names are compared after NFKC folding and without trailing punctuation (fullwidth Ｈｏｓｔ and `Host.` are suffixed).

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
`HOST_ONLY_DOCUMENT_COMMANDS` in `services/document_sync/capabilities.py`. Examples
include `ProposeSocialClips` (rerunning clip proposals recomputes the candidate list under the project lock, so it is the host's), `ApproveSocialClips` and `UpdateSocialClipDetails` (retitling and approving clips decides what exports, so it is the host's; an Editor can still add, trim and remove clips) and `SetRecordSessionName` (naming a record session is the host's) and `AcceptSessionSuggestion`, `SkipSessionSuggestion` and `SelectSessionTake` (deciding a staged record session is the host's; the `session_suggestions` field of the project payload is host only and is stripped from every guest view), and `RestoreHistory`, `SaveSnapshot`, `RenameSnapshot`, `DeleteSnapshot` and `UndeleteSnapshot` (going back rewinds everyone's steps, and snapshots belong to the host's history log; guests undo and redo only their own edits). A test fails when a new command type is in none of the Editor,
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

Payload guards stay. A room tone fill needs a range, a guest `ApproveEdits` of several edits and every
guest `ApplySuggestedActions` hold pending edits over unsure words, a guest `AddEffect` or
`ChangeEffect` cannot carry a `model` param (it names a file on the host), and every `AddEffect`
caller has its params checked against the effect's schema (`engines/effect_filters.py`).

Owner routes stay host-only. For operations listed in
`GUEST_OWNER_ROUTES` (`services/collaboration/guest_routes.py`), an Editor uses the share-scoped
route. Where a guest MCP tool exists, it runs the same core under the same gate. Event streams
and file downloads are HTTP only.

- A route with no row is denied. A handler never takes a project path, or any file path, from the
  client, and request models refuse unknown fields.
- A start that spends host CPU needs `PODCAST_GUEST_RENDER`; status, events and cancel work without it.
  A start never downloads a model (`model_needed`).
- A job is visible only to the twin family of its kind, only in the share's project, as a fixed-copy
  view. An unpaused Editor link sees jobs it started and jobs the host started. It cannot see
  another link's jobs. It can cancel visible pipeline, export and speaker jobs unless the link
  carries the assistant mark. Render preview has no guest cancel route.
- Cancelling a speaker split while it commits can leave the new lanes in place even when the job
  says `cancelled`. A move between speaker lanes uses the timeline at commit, so a concurrent edit
  can shift the range.
- A refusal carries the host route's code with fixed guest copy, never the host's message or a path.
- A guest pipeline run never runs `export_deliverables`, never replaces a hand-edited transcript and
  does not change the staged working set.
- A guest export takes format names only, never a path, codec or FFmpeg argument. It is the host's
  export: it replaces same-named deliverables, with no undo.
- A download is looked up by id in a fresh listing and serves only a regular file in the export folder.
  An audio file downloads only while every recording span it holds is still shared, by the
  [published mix](#guest-mix-downloads) rule; one with no record of its spans is refused to an Editor.
- Only Editors can request edit impact and social clips over guest HTTP or MCP. They read live
  data even when pinned. The views omit text and ids that name a host path and label internal
  edit reasons "Edited by host". Approving, proposing, retitling and exporting social clips stay
  with the host.
- An Editor's review-gate mark is recorded as `share:<id>`, never as the host or an agent, and its
  waiver never overwrites a clear gate. Logs name a link by share id, never by token.
- Transcript file exports keep one of the two export slots free for the host.
- The speaker doctor has no twin: it reports host machine detail.
- A transcript file export also replaces same-named files in `export/`, a hand-edited one included, with
  no backup or undo.
- Bounce stays with the host.
- An Editor's done mark or waiver clears the host's transcript gate as the host's own would.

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

A review gate stamp, the transcript vocabulary, the glossary and the speaker count are History steps.
Cleared approvals and the active review version take no History step, so an agent's waits for the host
at either setting. A gate goes stale only when what it reviewed changes (the transcript text for refine,
the clips or the alignment plan for align; an agent's before-the-run align check does not compare the
clips). Undo and Go back also close a gate, when the step they restore holds no sign-off for it and no
older build's status file records one.

Some MCP tools write without a document command. `resolve_triage_item_tool`,
`track_add`, `track_set_media_tool`, `decide_grounded_copy_tool`, `kit_apply_tool`,
`join_label_tool`, `storage_set_mode_tool`, `storage_release_tool` and `storage_collect_tool` with `apply=true` (a dry run stays open) and the
`channel.*` keys of `feed_set` and `feed_unset` are the host's to run, so an agent call is
refused. Their CLI twins are described in the coding agent paragraph above. Some tools write only derived or ephemeral output that is not part of the saved
episode, so they stay open to an agent: `pipeline_analyze_tool` with `apply=true` changes only
the in-memory working set; `play_audio_tool`, `play_transcript_query_tool`,
`play_compose_tool`, `play_ab_tool`, `play_pending_preview_tool`, `play_compare_tool` and
`hear_session_suggestion_tool` (with `rerender=true`, or when no premix exists) write only the
premix, the play cache and the render metadata that goes with them, as `render_preview` does; `play_compare_tool` and `render_preview` also refresh the derived per-word `audibility_status`
in the project;
`play_ab_wavs_tool` and `triage_review_queue_tool` with `include_audio=true` write only play-cache audio;
`audition_context_tool` writes diagnostic images, and play-cache WAVs with `fresh` or
`include_audio`; `ingest_suggest_alignment_tool` and `ingest_verify_alignment_tool` write diagnostic images (under
`artifacts/alignment`, or a new or empty `diag_dir`); reading tools may fill the peak and waveform caches.
The session tools `set_session_mode_tool`, `set_session_playing_tool`,
`set_session_region_tool`, `set_session_selection_tool`, `seek_session_tool` and
`stop_session_tool` change only live session state.

Delegated sharing operations (review/editor/listen share creation, pause,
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
`record_video_delete_tool`, `update_listen_link_tool`, `pipeline_set_config_tool` with `reset=true`,
export formats that carry `extra_args` (FFmpeg arguments are the host's), and
`publish_review_version_tool` unless `set_active=false` and existing links that follow the latest
version would not play the new one, which takes an active version, or an episode with no versions yet.
An episode's first version may be published with `set_active=false`. A link made later starts on it.
The publish check runs before encoding. If another process clears the active version during
encoding, links that follow the latest version can play the assistant's new mix.

Guests see the assistant's own wording in a recording marker's free-text `body`.
These assistant limits apply to host MCP tools and their CLI equivalents in a coding agent's
terminal. Studio treats an authenticated host HTTP request without `X-Sharecut-Agent` as coming
from the host. When that header identifies an assistant and agent review is required, Studio
refuses both updating a Listen link and undoing that update.

A `verify_only` storage call, and a review version,
approval clear, track assignment or feed write that would change nothing, is answered at once. The
held item pins what the host was shown (the run's steps and settings, a plan's digest, file names,
the version or approvals), and approval checks it against the project as it is then; a mismatch
keeps the item pending. A held pipeline run or transcription runs, downloads and restores nothing
before approval. Held runs, audio and video exports and storage transfers need Studio to approve
(`approval_needs_studio`). A guest sees neither the card nor the settings.

`pipeline_run` and `transcribe_track` submit `RunPipeline`, held for an agent while review is `required`.
`pipeline_set_config_tool` is still not held, but at `required` an agent cannot use it or
`pipeline_run` to get past a review. The run treats both gates (`analysis.transcript_refine.mode`,
`align.accept.mode`) as `require`, and no agent write of the staged settings may let the host's next
run skip or waive a review (`services/pipeline/staged_limits.py`). At `off` an agent's run applies its
steps at once but still signs no review.

At `required` an agent also cannot replace a hand-edited transcript (`actor_not_permitted`,
`transcript_overwrite_refused`); at `off` a run replaces transcripts as the host's does, but
`pipeline_set_config_tool` still cannot turn on `transcribe.overwrite_edited`.
Approving a run that includes `debleed_tracks` is the host's approval of that de-bleed, so it is not
held a second time.

`precorrect_transcript_tool` with `dry_run=false`, `transcript_refine_done_tool`,
`transcript_refine_waive_tool`, `align_done_tool`, `align_waive_tool`, `set_transcript_vocabulary_tool`,
`add_glossary_entry_tool`, `remove_glossary_entry_tool`, `speaker_set_count_tool`,
`debleed_tracks_tool`, `set_track_debleed_tool`, `speaker_gate_track_tool`, `speaker_attribute_tool`,
`speaker_split_tool`, `speaker_move_lane_span_tool`, `record_assign_track_tool` and
`speaker_merge_lane_tool` are held for an agent while review is `required`. The speaker plan and split
tools store the plan under `artifacts/held_plans/` named by its sha256, so the host approves what the
agent saw. An agent's speaker count is recorded with the source `agent`, which `speaker_split_tool`
does not trust. `speaker_enroll_tool` writes only a voiceprint cache, so it stays open to an agent
except where it would replace a voiceprint made from a chosen range. `propose_grounded_copy_tool`
already writes only pending proposals the host decides, so it is not held a second time; its `replace_pending` drops only agent-authored rows.

`set_active_review_version_tool`, `clear_review_approval_tool` and `feed_write` are held for an agent
at either setting. `storage_sync_tool` and `storage_restore_tool` submit `TransferOriginals`, held at
`required`.

At either setting an assistant's export writes new files at once, but one that would replace a file
waits whole and writes nothing (`export_transcript`, `export_social_clips_tool`, `export_audio_tool`,
`render_final`, `export_video_tool`). Approval replaces only the files named in the request, except
that an episode export also refreshes the feed file and the show's artwork copy when the listing
is ready. Approval checks names, so it can overwrite changes saved under the same name after the
host read the card. Even a name that was free can be taken during encoding. An episode audio
export can replace that file. A video render leaves it alone.
Overwriting a Part also removes its earlier formats that the new export omits.
Undo cannot recover these files. A Part name already in use requires an explicit overwrite request.
A `target` loudness copy never replaces a file. `bounce_audio_tool` names files to the second.

`audio_diagnostics_tool`, `kit_save_tool`, `model_download`, `record_land_tool`,
`record_target_tool` and `segment_save_tool` run when the assistant calls them; PR 9 still decides
jobs, publication and landing. `record_video_add_tool`, which lands held camera video, is refused at
`required`.

A writer that picks its own file name takes a free name or refuses an agent a taken one. At either
setting `ingest_verify_alignment_tool` and `ingest_suggest_alignment_tool` (a `diag_dir` that is not
new or empty), `ingest_import_folder_tool` (onto an existing manifest) and `episode_create` (a folder
holding another episode's state) refuse an agent a call that would replace files.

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
row without `token`, `url` or `mcp_url`, with `link_hidden`. `podcast review backup-registry`, which
copies every token, is refused to it.

The same holds for the deliveries. A review delivery or QR code for a person's link
(`existing_token`, `GET /api/shares/{token}/qr`) is refused. A record invite delivery into a
room a person opened does not return the person's invite: it adds the assistant's own link to
that room. A participant's recovery link works the same way, and Studio's record session list
and room End and restore answers leave a person's tokens out for it.

The guest page still shows Approve and Export on a marked link. Both are refused. A comment shows
the name its writer typed. An Editor using a person-made link can approve suggestions from a marked
link. Only the host can decide an assistant's own proposals.

Older unmarked links have no assistant limits. An older Studio ignores marks and can mint unmarked
links even for forwarded MCP calls. Restart Studio after updating. These controls cannot stop a
process with shell access from reading the registry or calling the local host API.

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
damaged journal set aside beside it) and writes `required` into the file on the next save
(`models/agent_review_choice.py`). If ShareCut cannot read the journal or list its folder, it keeps review on.
The same applies to an `artifacts` link with no folder behind it, even after ShareCut makes that folder
(it marks it `.made-for-a-missing-link`).

A copy without `artifacts` can still keep review on if the project file's last command is
`SetAgentReview`. If another command came later and the copy has neither a saved setting nor
a journal, ShareCut cannot tell a chosen `required` from the old default. The copy opens at
`off`. This can happen when copying a project file on its own or using Duplicate or download
before 2.45. Turn review on again in that copy if you want assistants to wait.

Agent detection relies on cooperative clients. The CLI treats an unmarked terminal as the host
unless the caller declares an agent. An agent name is client-supplied, so one agent can claim
another's name to withdraw its pending items. A CLI preflight check cannot catch a switch
to required review between that check and execution.

A local writer can change the project setting outside the journal or change the journal itself.
Studio's host notice compares the current value with the last recorded change. It can miss a file
change reversed before the next read. The reported surface is the client's claim, not proof of
identity. Edits made in the meantime remain in History.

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

Backend stubs exist under `services/share_auth/` and `/auth/*`, but by default `/auth` is
**not mounted** and Restricted shares cannot be minted. Leftover Restricted
tokens still 401 via `ShareIdentityMiddleware`.

Accounts mode is for tests and stays off in production until registration verifies email ownership.
A first registrant can receive a later invite for that address until the owner verifies it.
Verification keeps the invites. Every `/auth` handler passes a `next` target
through `safe_next_path` (`util/safe_redirect.py`). Registration never replaces an existing password,
and verifying an email drops any password, sessions, passkeys and agent credentials set before it. The
magic sign-in link is printed or returned only on a loopback, non-relayed request with
`PODCAST_MAGIC_LINK_PRINT=1`. The identity store is described in [persistence.md](persistence.md).

## Security notes

- On **link** shares the token **is** the capability set (`play` / `view` /
  `comment` / `reply` / `action` / `suggest` / `edit` / `mcp`). Treat URLs as
  secrets (forwardable, same threat model as Docs link sharing).
  `view` includes the live presence roster and canvas ghosts, so anyone with `view`
  on an unpinned, unpaused link can see the host's cursor, selection, playhead and
  viewport.
- Guest failure messages use explicit coded refusals. A guest gets the fixed, path-free copy for
  the refusal's code (`CodedError.guest_message()`), never the host's message or a partly
  redacted one.
  Unmarked service exceptions return fixed `internal error` while host logs keep
  the traceback. See [host-online-relay.md](host-online-relay.md#security-notes).
- Guest JSON never includes host absolute paths; episode JSON stores
  workspace-relative paths only (`workspace_dir: "."` on disk). Rate limits:
  [host-online-relay.md](host-online-relay.md) § Rate limiting.
- Do not publish token lists.
- **Tunnel binding (not the mint registry):** when a host advertises a share to the relay it signs
  an HMAC claim with its tunnel secret. The relay keeps each token's binding across a
  tunnel disconnect and refuses another host's claim for it. This is separate from the future
  relay-owned allocator above.
