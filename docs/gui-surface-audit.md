# Full GUI audit and fixes

Reviewed 2026-09-30 with Impeccable against the existing ShareCut visual identity.
The scope includes every production React area, shared styles, recording and
review routes, and native startup/error/close surfaces. Refinement preserves task
behavior and the distinction between dense editor chrome and reading rooms.

## Coverage

Source review, rendered examples, and live workflows establish different kinds
of evidence. The source inventory contains about 180 implementation TSX files,
including shared components and application entry points. Helpers and native
wrapper code were reviewed where they determine visible states.

| Area | Source coverage | Rendered and workflow checks |
| --- | --- | --- |
| Shared controls and overlays | All 28 shared components, focus/keyboard helpers, menus, fields, dialogs, status and typography roles | Existing Storybook catalog, modal/menu confirmation, focused Vitest including axe; live modal focus and menu toggle regressions |
| Home, setup and help | Loading/error states, empty/populated home, bootstrap/model selection, help/report flows | Existing stories and focused Home/Bootstrap/Help tests; home inert/focus restoration regression |
| Models (Setup card and Models sheet) | `ModelNeedRow` in every state and action (Vitest, axe on the sheet and in the e2e specs, Storybook), the Home Setup card, `ModelsSheet` from Home, Commands and shortcuts `models.open` and the full-height sheet on phone; intrinsic stack and cluster layout, targets at `--touch-min`, no horizontal scroll at 390 wide | `e2e/models.spec.ts` with mocked `/api/bootstrap/*` at 390x844, 844x390 and 1440x900 in both themes: Setup card and its Choose list, live byte bar, every state, 409 adoption with disabled rows and their reason, the Commands and shortcuts command; contrast-enabled axe on each; the short landscape sheet body scrolls and keeps the first row's action reachable |
| Editor shells and transport | Desktop, tablet and phone modes, transport, status, editing tools, tabs and sheets | Catalog viewport/theme scan; live shell/layout/overlay workflows |
| Panels and inspectors | All nine panel and 15 inspector implementation files, permission branches, error and recovery paths | Focused inspector tests; live panel navigation, long comments/vocabulary/chapter names and phone Pipeline modal checks |
| Timeline, tracks and transcript | Every implementation component and its relevant styles; selection, pending/applied edits, joins, envelopes, marker/comment/presence and word editing states | Catalog scan; live editing, transcript and inspector workflows |
| Recording | All 22 implementation components and relevant hooks; consent/lobby, host/guest/producer rooms, mic/storage/capture failures, room tone, clipping, upload, recovery and terminal states | 42 new prop-driven states; 168 desktop/phone cases in both themes; 12 live recording workflows with fake media; recovery and roster regressions |
| Guest review | Audio readiness, access failures, review controls, comments/replies, filters and layout | Four initial live commenter-share cases at desktop/phone sizes in both themes, with contrast-enabled axe; shipping confirmation adds 320px and enlarged native-field preferences |
| Native wrapper | Splash/startup and sidecar errors, close/quit failure paths, CLI installation and permission interfaces | Responsive splash/error browser checks; OS-native prompts and packaged WebViews remain source-reviewed |

## Findings fixed

| Finding | Change and regression evidence |
| --- | --- |
| Reading inputs expanded consent checkboxes to full width | Exclude checkbox/radio/range from text-input sizing; preserve comfortable labels. Recording phone target checks cover consent. |
| Support text and actions were too small on reading surfaces | Use body/reading type and touch tokens. Share and reading-room actions, hints, labels, errors and Close controls have focused browser coverage. |
| Chapter/reply/action-item fields lacked persistent accessible names | Name the controls; inspector and comment tests exercise their actions and axe. Existing Field hints now use associated IDs. |
| Shortcut category buttons claimed tab semantics without tab keyboard behavior | Use grouped pressed buttons; update component, adapter and story tests. |
| Menu arrows could steal focus after exit; Tab did not close the menu | Close on focus departure and handle arrows only inside the menu. Preserve pointer focus until an open trigger toggles closed. Test forward/backward Tab and repeated trigger clicks. |
| Phone Pipeline parameters lacked modal keyboard handling | Reuse shared Dialog. Shared dialogs portal outside inert chrome; parameters suspend during model-download confirmation to keep one modal active. Test focus trap, dismissal, cancellation and return focus in the app. |
| Long comments, roster names, vocabulary terms and inspector metadata escaped their panes | Wrap text at the owning component, including vocabulary announcements. Live maximum-length and phone/tablet regressions retain reachable actions. |
| Resolved comments, muted track metadata and status labels had insufficient contrast | Preserve state backgrounds/borders and use readable text roles instead of whole-surface opacity or decorative ink. Contrast-enabled browser checks cover both themes. |
| Guest status controls opened unavailable host panels | Render host-only status summaries as text for guests; retain the supported Comments action. Test adapter and view permissions. |
| Applied edit restore failures misreported access restrictions as missing source clocks | Distinguish permission and data failures; test the access matrix and restore callbacks. |
| Full-quality recording recovery promised saving to the project after access/transport ended | Report download advice when saving is unavailable. Tests interrupt real in-memory recovery and cover guest terminal access and host transport loss. |
| Empty-to-joined rosters stayed silent; multiple changes overwrote announcements | Track initial hydration separately and announce subsequent joins/departures together. |
| Startup error paths overflowed the native splash | Add viewport metadata, token padding and text wrapping. Check long paths at 360px and 820px in both themes. |
| Several story wrappers overflowed outside their intended app context | Cap preview widths and put the ruler in its production scroll context. Wide Transport states remain desktop previews; Collapsed is the narrow composition. |
| Envelope story simulated a pointer without browser capture ownership | Use the supported keyboard interaction in its play function; retain real pointer behavior coverage elsewhere. |

## Verification record

The initial catalog pass rendered 294 states at 1440px, 820px and 360px in both
themes, totaling 1,764 cases. It recorded 62 axe finding cases and 58 document
overflow cases, with overlap between categories. One execution-context change interrupted axe;
six Envelope play functions also reported synthetic pointer-capture errors.
Fixes overlapped this pass, so it is not a pristine before-change baseline.

The first targeted confirmation covered 468 cases. It had no overflow, render
failures or page errors, but retained six warning/audition pill contrast cases.
After correcting those text roles and integrating the modal review fixes, a
second targeted check covered 192 pill/menu/dialog cases with zero axe violations,
overflow, render failures or page errors. The separate final recording matrix
covered 168 cases with the same clean result. Axe included WCAG A/AA contrast.
These checks do not constitute exhaustive accessibility certification.

The pre-shipping editor/splash run passed 25 cases. Its 21 editor cases
include 30 panel scans and six chapter-inspector scans across both themes and
three sizes with contrast enabled. A broader 43-case run passed existing editor
workflows and all 12 recording workflows against the final build. Four separate
live guest-review cases passed. Focused Python CSS, Storybook workflow and native
packaging-policy checks pass all 44 tests.

The complete frontend suite passes all 4,850 tests in 477 files. Frontend lint,
formatting, typecheck, production app build and Storybook build pass. Lint/build
retain existing warnings. The production build guard excludes catalog-only code.
The Chromium/WebKit compatibility matrix passes all 18 cases, including playback,
offline/reconnect, phone layout, recording, review, Bounce and waveform flows.
Together, the pre-shipping editor/splash, broader workflow, guest-review and compatibility
runs comprise 90 passing browser cases; earlier repeated runs are not added to
that total.

## Practical limits

Chromium recording workflows use fake microphone input. Physical microphones,
physical device removal, sound quality, OS-native permission/quit prompts and
packaged Tauri WebViews require platform/device validation. The native splash
checks exercise its real HTML in Chromium, not the packaged native process.

Real processing pipelines and speech-model downloads were not run during this
visual audit. Running/error pipeline states and the remaining FX, music-track
and session inspector subtypes received source/unit/story coverage.

Every production surface received source review; runtime checks cover the
catalog matrix and named workflows, not every possible combination of role,
network timing, device and project data. No new lint suppression or detector
ignore was added. Dense timeline geometry and compact editor controls remain
intentional; measuring a target below 44px alone does not establish a defect in
that context. Pipeline progress animation respects reduced motion; its layout
cost was not profiled, so no performance improvement is claimed.

Decision trail: [gui-audit-decisions.tsv](gui-audit-decisions.tsv).
The initial component pass is preserved in [design-system-audit.md](design-system-audit.md).

## Known interaction gap and follow-ups

Review of EditBoundaryMark identified cursor drift and bouncing while dragging
in [#877](https://github.com/calebn/sharecut-studio/issues/877). Inline preview
words changed the handle's layout origin. The fix keeps the glyph size stable
and places feedback in a bounded body portal. The original +80px Storybook drag
measured 118.906px of drift before the fix and 0.000px afterward.

Validation passed 54 focused frontend tests and 25 CSS policy tests. Ten Chromium
Storybook cases cover word-bearing roll and trim, both directions and reversals,
wrapped phone text, both themes, focus cancellation, and short-viewport error
recovery. Five live-project Chromium cases cover no-word geometry, legal limits,
Escape without edit commands, and a two-finger touch commit. Frontend lint,
format, typecheck, and the app build passed. These checks cover this boundary
interaction, not every interaction in the editor.

Follow-up work is scoped separately from this consistency patch:

- [#883](https://github.com/calebn/sharecut-studio/issues/883) adds source-scoped
  archived words and complete-word restoration. Focused Python tests and a live
  cut, drag, reload, undo and redo regression pass. Overlapping cuts preview words
  in source order. Older cuts without an archive require History recovery.
- [#885](https://github.com/calebn/sharecut-studio/issues/885) adds precise boundary
  drafts, clearer partial-word feedback, and proposed audio audition under #878.
- [#878](https://github.com/calebn/sharecut-studio/issues/878) reviews precision,
  feedback, snapping, cancellation, and recovery across editor interactions.
- [#879](https://github.com/calebn/sharecut-studio/issues/879) measures large-project
  responsiveness and progress rendering before optimizing.
- [#880](https://github.com/calebn/sharecut-studio/issues/880) validates physical
  recording hardware and packaged desktop states, using existing
  [#193](https://github.com/calebn/sharecut-studio/issues/193) and
  [#301](https://github.com/calebn/sharecut-studio/issues/301) for quit and phone QA.

The [design system interaction requirements](design-system.md#interaction-quality-requirements)
define the target without implying those follow-ups have shipped.

## Shipping CI corrections

The first Linux PR browser run exposed a guest-review column that grew with
native fields' preferred width. The reading column now stays within its parent,
and composer fields can shrink. The guest regression matrix includes 320px
with enlarged native field preferences and 1440px cases in both themes. The
320px regression also covers the reading layout previously tested at 360px,
so the runtime audit removes the redundant intermediate width. These shipping checks supplement the pre-shipping
90-case record rather than replacing its evidence with a fresh full local run.

The phone model-confirmation fixture now declares an installed current Whisper
model and an uncached alternative. It exercises the intended confirmation path
without depending on installed models on the runner. Touch-target assertions
retain an exact 44px layout-height floor and allow only 0.001px of floating-point
error in translated bounding rectangles.

Before the runtime audit, local shipping confirmation passed six guest-review
cases and five focused model, Share, and Bounce cases. The current review matrix
has four cases after redundant 360px coverage was removed. The enlarged-field 320px regression fails against the
old build before the layout fix. Eight beta-story coverage-policy tests pass.

## Stage spec deviations

- [#5268](https://github.com/calebn/sharecut-studio/issues/5268) The Record stage words recordings waiting in temporary storage, on the ended session's card and under **Recordings in temporary storage** below the cards, with the pill label **Not confirmed** (both dormant until a pickup worker runs). The pill labels **Takes received** and **Room tone waiting** show today for room tone sent over the direct route. The stage spec draws neither. Recorded here because docs/design/stages is frozen; behaviour is in [guest-inbox.md](guest-inbox.md).
- [#3125](https://github.com/calebn/sharecut-studio/issues/3125) The host MCP refuses an assistant `cancel_export_tool` at either agent review setting. spec-review-deliver.md still says whoever may start an export may cancel it. At either setting the assistant is also refused `update_listen_link_tool`, while the spec says an agent undoes an update. Recorded here because docs/design/stages is frozen.
- [#6124](https://github.com/calebn/sharecut-studio/issues/6124) Settings has a **Storage** row, first of the rows that open another sheet (host with an episode open), a **Storage** command and its own sheet (side sheet on desktop and tablet, full-height bottom sheet on the phone) for keeping originals in your own bucket. No stage spec draws any of them.
- [#6562](https://github.com/calebn/sharecut-studio/issues/6562) After a tap on a Script word the phone dock leads with **Select**, ahead of Split, Add chapter, Record and Paste (spec-edit.md SCR-PHONE-TEXT). design-system.md lists only the playhead verbs for a dock with nothing selected, recorded here because docs/design/stages is frozen.
- [#6511](https://github.com/calebn/sharecut-studio/issues/6511) Same-name wording the spec does not name. The Join sheet says "Ava is already here. You'll show as Ava (2)." under the name field (under the listen line for a producer) when the typed name is that of someone in the room; it is a polite note and never blocks Join. The sheet's title adds a last initial only where first names collide ("Ava S. and Ava J. are here") and falls back to the numbered names ("Ava and Ava (2) are here"). A number stays taken after its owner leaves or is removed, so a person who rejoins from a browser the room does not recognise reads "Ava (2)" with no other Ava on screen. A number can move down only when an earlier person renames themselves away from the name.
- [#6511](https://github.com/calebn/sharecut-studio/issues/6511) The guest's Join sheet says when they will be recorded from during a running take. spec-record.md and the approved REC-01 lines name only the host's popover and the tiles. While a take records the sheet adds "Maya is already recording. You'll be recorded from the moment you join." above the consent line (paused: "The take is paused. You'll be recorded when it resumes."), and Details reads "Recording starts when you join and stops when the take ends." (paused: "Recording starts when Maya resumes the take and stops when the take ends."; "The host" and "the host" with no name). It is consent text, so it changes with the late join it describes. The spec's "someone who never took part leaves no tile" applies to guests; the host's own tile still reads "Left" if they drop before a take, so guests can see the host is away.
- [#6511](https://github.com/calebn/sharecut-studio/issues/6511) Wording the approved REC-01 text does not name. The host's popover has a second button, **Wait**, focused on open, and its spec line says Jon "is recorded only from that moment". With the host's mic off and nobody joined, Record stays disabled with "Your mic is off. Start is available when a guest has accepted." While a take records or is paused, a connected guest who is not in it reads "Not in this take yet" instead of "Joining…". A guest who has not accepted and took part in no take is dropped after the 5 s reconnect grace, not held for 30 s.
- [#6511](https://github.com/calebn/sharecut-studio/issues/6511) spec-record.md names no timing for a lost room connection. A guest page now also reads as disconnected after 10 s with nothing from the room, so a host that drops silently shows, without a new string, the Reconnecting pill on a live or paused take and the existing connection alert on a live take (a paused take raises it only for a retrying upload). In the lobby a silent or closed socket dims the guest's own tile to "Reconnecting…" while the pill still reads "Waiting for {host} to start" and no alert shows; the spec has no lobby pill or alert for it.
- [#6511](https://github.com/calebn/sharecut-studio/issues/6511) spec-record.md's failure row raises "Saving stopped." without a delay. Network-shaped upload failures now wait 30 s of failed retries, shown meanwhile as the connection alert and the Reconnecting pill (after Stop, the Saving line only); refusals and storage errors still raise it at once. A paused take with a retrying upload reads "Lost connection to the room. Your recording is kept on this device.", a sentence the spec does not have.
- spec-record.md still names a Re-record verb; code follows design-system.md:478 (Record over, with a Replace target).
- [#5061](https://github.com/calebn/sharecut-studio/issues/5061) History go back: spec-edit.md:943 says a click restores a step. Code follows design-system.md L35 (PNL-HISTORY): pressing a row previews it, and **Go back to this** commits it as one undoable step; **Return to now** leaves the preview.
- [#5061](https://github.com/calebn/sharecut-studio/issues/5061) The PNL-HISTORY preview shows the earlier point read-only in the Timeline and Script, with editing, drags, faders and typing off. The Player does not play it: Play is disabled with "You're viewing an earlier point. Return to now to play." because the proxy transport the verdict named is the guest's and checks its manifest against the server's current state. The banner's "Effects at that point play after you go back" line is therefore not shown.
- [#5061](https://github.com/calebn/sharecut-studio/issues/5061) The Snapshots section (save, rename, delete, undo delete) is an addition beyond PNL-HISTORY.
- [#5061](https://github.com/calebn/sharecut-studio/issues/5061) History rows still have no author avatars or verb icons.
- [#4455](https://github.com/calebn/sharecut-studio/issues/4455) Fix text and Review unsure-word fixes may carry the next step **Add to word list** on their toast, and a History undo of such a fix may post "Undid the fix. “X” stays in the word list" with **Remove from word list**. spec-edit.md POP-WORD-EDIT (L562) and spec-review-deliver.md's unsure-word fix show only Undo. Same next-step pattern as the Cut toast's Cut all (design-system.md 535/544; spec-edit.md 734, 890). The Prepare **Word list** that shows and removes these words is specified in spec-review-deliver.md CMP-WORDLIST (Stage-Spec-Approved 2026-12-19); only the toast next step above remains a deviation. Going back in History past such a fix also posts "Went back to \"Intro\". “X” stays in the word list" with Undo and **Remove from word list** (**Remove all from word list** for several); spec-review-deliver.md and spec-edit.md's Go back toast show only Undo, recorded here because docs/design/stages is frozen.
- [#4455](https://github.com/calebn/sharecut-studio/issues/4455) Prepare's **Word list** has search and sort. spec-review-deliver.md CMP-WORDLIST has no search or sort control. From 7 words, and until the list is empty, the list shows **Search the word list** and **Sort** (Newest first, A to Z), with a status line ("3 of 87 words" or "No words match “zor”.") and **Clear search**. A search shows every match and hides Show all. Apply to transcript still applies the whole list. Stories: WordList `Filtered`, `FilteredNone`, `SortedAZ`, `PhoneFilter`. The frozen spec is unchanged and needs Caleb's Stage-Spec-Approved to describe these controls.
- [#6557](https://github.com/calebn/sharecut-studio/issues/6557) spec-record.md's alert states have no row for a guest who can't hear an encrypted room. In a room whose live media is end-to-end encrypted through the media server, the guest and producer page shows a *live-locked* row, *unavailable* tone, no action, ranked after every other row: "This link is incomplete, so you can't hear the room. Recording is fine. Ask the host for the link again." or "You can't hear the room in this browser. Recording is fine. To hear it, use a current Chrome, Edge, Firefox or Safari.". A producer's copy leaves out "Recording is fine.". The host's Record stage gets the same kind of row: "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine. To hear it, open ShareCut Studio in a current Chrome, Edge, Firefox or Safari on this computer, send everyone's link again from Invite there, and record from there." when the app or browser can't encrypt, and "The room's encryption keys can't be saved here. If this page reloads or closes, copy everyone's link again and send it." when the keys last only until a reload; neither dots the Record badge. Story: RoomAlert `LiveLocked`. The frozen spec is unchanged and needs Caleb's Stage-Spec-Approved to describe it.
- [#6557](https://github.com/calebn/sharecut-studio/issues/6557) spec-record.md has no state for a guest who can't hear an encrypted room because their link is out of date (its keys are for another copy of the room). In the host's view, the Alert slot adds a `guest-stale-link` row, *needs-you* tone with no action, ranked after `guest-cant-record`, that dots the Record badge away from the stage, naming them ("Maya can't hear the room: their link is out of date. Copy it from Invite and send it again."; for several, "their links are out of date. Copy them from Invite and send them again."), and the person tile's glyph cluster (spec-record.md:338) gains the `unlink` glyph with the same words as its title and "can't hear the room, their link is out of date" in its accessible name, after headphones and before the signal. Only the host sees either.
- [#6557](https://github.com/calebn/sharecut-studio/issues/6557) spec-record.md's join sheet has no line for a page that won't hear an encrypted room. In a room whose live media is end-to-end encrypted, the guest and producer join sheet adds a plain line under the consent line, above the primary (a producer's sits in the same place, in the dialog's description): "This link is incomplete, so you won't hear the room. You can still record. Ask the host for the link again." when the link has no keys, or "You won't hear the room in this browser. You can still record. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari." when the browser can't encrypt; a producer's leaves out "You can still record.". Join stays enabled. Stories: JoinSheet `GuestCantHearBrowser`, `GuestCantHearLink`, `ProducerCantHear`. The frozen spec is unchanged and needs Caleb's Stage-Spec-Approved to describe it.
- [#6557](https://github.com/calebn/sharecut-studio/issues/6557) spec-record.md has no state for a guest or producer whose page can't hear an encrypted room (its browser can't encrypt, its link has no keys, or its browser refused to encrypt a track once in the room). In the host's view, the Alert slot adds a `guest-cant-hear` row per reason, *needs-you* tone with no action, ranked after `guest-stale-link`, that dots the Record badge away from the stage ("Maya can't hear the room: their browser can't encrypt live audio. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.", "Maya can't hear the room: their link is incomplete. Copy it from Invite and send it again." or "Live audio or video with Maya stopped: their browser couldn't encrypt it. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari."), and the person tile's glyph cluster (spec-record.md:338) gains the `ear-off` glyph (browser, or a refusal in the room) or the `unlink` glyph (link) with the same words as its title and in its accessible name, after the stale-link glyph. Only the host sees either. Stories: RoomTile `CantHearBrowser`, `CantHearLink`, `CantHearEncrypt`. The frozen spec is unchanged and needs Caleb's Stage-Spec-Approved to describe it.
- [#6036](https://github.com/calebn/sharecut-studio/issues/6036) CMP-PROGRAM-BAR state order: a running live switch shows "Live · Cam 2 since 12:04" with End (Esc) ahead of the Direct the show card. spec-edit.md lists the card first, which hid the live state and its End control during a first-run live switch (a live switch writes no shot until it ends, so the card's "no shots" condition still holds). The card returns after the switch ends only if the project still has no shots.
- [#6036](https://github.com/calebn/sharecut-studio/issues/6036) Video keys 1–9 match by key position except where that key's own character is already a shortcut on the user's layout (AZERTY "-" Zoom out, German Shift+7 "/" Commands and shortcuts, Czech "+" Zoom in); there the shortcut wins and the camera is reached with Shift, the way that layout types the digit. Shift+digit switches a camera only when it types that digit, so US Shift+1 ("!") does nothing. spec-edit.md's keyboard map says only "matched by key position so AZERTY and the number pad work".
- [#6035](https://github.com/calebn/sharecut-studio/issues/6035) Edit shows the show's picture at the top of the Script column on a project with cameras, with the camera, **Wide** and **Grid** buttons under it, **Hide picture**, Shift+V and a **Picture** chip in the eye menu. #6035 asks for a monitor in the right column; spec-edit.md has no picture, no Shift+V and no such chip. The issue's 45% of the column is 40% of the window here. The camera shots have a row of their own between the ruler and the markers, 2.5 rem high with the pictures of the issue's filmstrips, where the spec's Program bar is the header of a Program lane it does not draw. The first-run coach mark is a coach tip on the first shot pressed in that row. **Open the picture in its own window**, beside **Hide picture**, is the issue's Pop out in a browser; the desktop app has none yet.
- [#4947](https://github.com/calebn/sharecut-studio/issues/4947) spec-review-deliver.md says the folded menu's People rows appear only when someone else is in the project. While a More, Stage or Project menu is open, its People rows stay as they were when it opened, so no row moves under a tap. A person who leaves stays in place marked **Left**, with **Follow** and **Go to** disabled (following them has already ended). A **Go to** row whose person can no longer be gone to stays, disabled. Each person's name and status take one line each, cut with an ellipsis, so a long name cannot change a row's height. A person who arrives is listed the next time the menu opens.


- [#3524](https://github.com/calebn/sharecut-studio/issues/3524) tracks Help
  report delivery. [#5248](https://github.com/calebn/sharecut-studio/issues/5248)
  shipped idempotent relay intake, the `R-XXXX-XXXX` support reference receipt,
  and **Copy reference** immediately upon relay acceptance (retained alongside
  **Copy issue link** after publication and on uncertain/failed outcomes).
  [#5249](https://github.com/calebn/sharecut-studio/issues/5249) shipped the
  explicit opt-in offline diagnostics outbox (**Send when online**) in private
  app-data storage and the Help → **Reports** view with review, cancellation,
  expiry, and receipt tracking. Help keeps the approved public-upload consent
  control.

- [#4712](https://github.com/calebn/sharecut-studio/issues/4712) records the
  Prepare surfaces behind the older [stage inventory](design/stages/inventory.md)
  entries. SCR-SHELL-INGEST is the empty Prepare import tile. PNL-PIPELINE and
  DLG-STEP-PARAMS are Getting ready and its Advanced sheet. DLG-SPLIT opens
  inside the selected Prepare source card and leaves one card per voice.

- Spec L358 asks for a speaker swatch filter in the Queue header's more menu. The Speaker items show the name and open count, with no swatch.

- [#2455](https://github.com/calebn/sharecut-studio/issues/2455) adds the Part export
  in Deliver, the API, CLI and MCP. Caleb approved the [Deliver Part design](design/stages/spec-review-deliver.md), including the name and
  number (`<Episode> - Part <N>`, the next number one above the highest existing Part); the Parts group and its
  `Part N · 12:00–24:30` label; re-mastering the Part from the premix while Readiness keeps
  the whole-episode figures; leaving Parts out of the archive; the primary button after a Part
  export; and refusing a range with a named loudness target. Deliver shows the Range fields,
  Part name, replacement confirmation, and Parts list. The native Save a copy action is still tracked on #2455.

- [#4112](https://github.com/calebn/sharecut-studio/issues/4112) requests empty Home
  tiles at the top on phone and iPad. This differs from the fixed phone bar and
  centered empty layout in [SCR-HOME](design/stages/spec-review-deliver.md).
  The phone bar follows Recent when the list is populated. If loading takes
  long enough to show the phone bar and the list resolves empty, focus follows
  the active tile into the empty layout.

- [#2963](https://github.com/calebn/sharecut-studio/issues/2963) tracks outdated
  Timeline header entries in the [stage inventory](design/stages/inventory.md).
  `CMP-TRACK-HEADERS` describes an initials chip, a reorder handle, and an FX
  badge, and names files and stories that no longer exist. The current header is
  `System/TrackHeader` (`system/TrackHeader.tsx`), mounted by
  `stage/edit/TrackColumn.tsx` through `useTrackHeaderProps.ts`. It shows an
  avatar with a live level ring, which goes hollow while the stem is out of date
  and gets a danger ring and badge while the clip light is lit. The phone form
  keeps only the avatar. The track name is the select button's accessible name,
  and the FX chain, role and speaker are in the track details. The inventory's
  locator row names `Open track details` and `Reorder track` buttons that no
  longer exist, and its coverage row says the column has no stories, but
  `Stages/Edit/TrackColumn` has them now.
  For `INT-REORDER`, dragging starts anywhere on the header except its controls,
  with a fine pointer only. Shift+Up or Shift+Down on the select button also
  moves a track. So do bare Up or Down while the track is selected in its
  details, the Move track up and Move track down actions, and Commands and
  shortcuts. The current stories are `Reordering` and `DropLine` in
  `system/TrackHeader.stories.tsx`.

- [#4660](https://github.com/calebn/sharecut-studio/issues/4660) removed
  More > End session; the Record header's End room replaces it. Done: the
  frozen [Record spec](design/stages/spec-record.md) (lines 10, 197, 205 and
  330), the [inventory](design/stages/inventory.md) (CMP-INLINE-CONFIRM and
  DLG-SHARE: no End room in Share, Invite's End room only for an earlier room)
  and the [design system](design/stages/design-system.md) (line 345 and L9)
  were amended to match, with a Caleb-approved
  `Stage-Spec-Approved` commit. The Comments sheet also starts closed on a
  short phone in every phase. [recording-session.md](recording-session.md)
  describes the shipped behavior.

- [#4660](https://github.com/calebn/sharecut-studio/issues/4660) also lets the
  host's phone-landscape Record header take a second row (more at large text)
  when the session name (kept at 6 rem or its own width), the session target
  chip, the status pill and End room do not fit in one row. The frozen
  [Record spec](design/stages/spec-record.md) (line 197) says one 48 px header
  row; the precedent is line 205. The pill and End room wrap together to a
  right-aligned row rather than squeezing the name. This needs Caleb's amendment
  of the spec; the code follows the readable name until then.

- [#2312](https://github.com/calebn/sharecut-studio/issues/2312) found shell prose
  in the [stage inventory](design/stages/inventory.md) that the stage shell
  replaced. With Caleb's approval
  ([#5061](https://github.com/calebn/sharecut-studio/issues/5061)) the
  breakpoints, routing and viewports, the `SCR-SHELL-*` rows, CMP-TRANSPORT,
  CMP-TRANSPORT-PILLS, CMP-TABS, CMP-STATUSBAR, CMP-SAVEDOT, CMP-PIPELINE-CHIP,
  STAT-LIVE, DLG-PALETTE and INT-PALETTE, with their recipe, coverage and gap
  lines, now name what ships: the stage frame
  (`stage/frame/StageFrameView.tsx`, stories `Stages/Edit/Frame`), the Player,
  the Save indicator, and `stage/dialogs/` for the palette. The phone rows that
  #5205 rewrote (INS-PEEK, SHEET-INSPECTOR, SCR-PHONE-TIMELINE, SCR-PHONE-TEXT,
  SHEET-PHONE-MIX, SHEET-PHONE-INSPECTOR and BAN-HOME-SCREEN-HINT) are current,
  and the retired rows keep their old paths as a record. Still stale: the
  other section 2 rows (MENU-MAIN, MENU-VIEW, MENU-PEOPLE, CMP-TOOLRAIL and the
  retired layout rows) and rows in later sections (for example CMP-LEGEND,
  CMP-REFINE, PNL-HISTORY, DLG-MODEL-GATE, DLG-SPLIT, BAN-LOADFAIL and
  CMP-TUNNEL) name `layout/` files; the retired phone rows in
  section 8 keep the old Listen and More text and `layout/MobileShell.tsx`;
  the section 9 guest rows predate the stage shell. In the Playwright recipes,
  the Host panel tabs ("Editor panels"), R-GUEST's `.daw-shell-guest`, R-MENU
  and the CMP-TRANSPORT and MENU recipe row are stale, as are the interactions
  that cite CMP-TRANSPORT, MENU-MAIN or CMP-SPLITTER, and gap 18. The
  Doc drift note on `docs/design-system.md` quotes a `TransportBar` claim that
  file no longer makes. The Counts table and the coverage figures date from
  the 2026-10-25 snapshot.

- [#5205](https://github.com/calebn/sharecut-studio/issues/5205) added rows and
  Today lines that describe more phone-shell behaviour than the spec has. Each
  item below needs a spec line with a `Stage-Spec-Approved` trailer, or a code
  change. Inspector sheet and card:
  - The spec and design-system 4.8a say the Inspector card (desktop and tablet)
    and the phone sheet show Done (the spec allows a Close X beside Done on the
    card), but both show Close alone (`CloseButton` in
    `system/InspectorSheet.tsx`, used by the card and the phone sheet); only the
    full-screen takeover has Done.
  - On desktop and tablet the card also becomes a full-screen takeover when a
    selected bleed band's picks are covered by the card (`takeover` in
    `stage/edit/InspectorHost.tsx`, from #4512), and on a phone when the full
    sheet leaves a field under 2.5 rem (`MIN_PHONE_FIELD_REM` in the same file);
    the spec allows the takeover only on short frames, where the card's 60 % or
    the sheet's 92 % is under 8.75 rem.
  - The grip: design-system 4.3 and the spec say a tap toggles Peek and Half and
    a drag below Peek dismisses and clears the selection. In the code a tap at
    full steps down to half (`toggledDetent`), a release more than 24 px below
    the dock dismisses (`DISMISS_PX` in `system/inspectorSheetMath.ts`; a flick
    down that starts at the dock also dismisses), and a dismiss keeps a range
    selection (`dismiss` in `stage/edit/useInspectorOpen.ts`).
  - The spec opens the sheet from the action bar's Inspect (sliders) button, and
    gives "swipe up for inspector content". On the phone dock the Inspect verb
    is drawn as the grip above the dock, named Inspect (`system/ActionBar.tsx`).
  Phone Action dock (INS-PEEK):
  - The spec puts the primary, Show and Clear at the end. The Script surface
    leaves Clear out when its header already has one (`clear` in
    `stage/edit/EditWorkspace.tsx`). The Show selection button (Show edit for a
    pending edit) rides in Clear's or Close's slot, so it needs an end defined,
    an anchor drawn, and for a pending edit a time (`reveal` in
    `stage/edit/EditActionBar.tsx`); it is not drawn on the Script dock.
  - With nothing selected the spec gives the playhead verbs as Split here,
    Comment here and Add chapter (spec-edit.md, SCR-PHONE-TIMELINE). The code's
    playhead set is Split, Add chapter, Record, Paste, Export and Insert
    segment, with no Comment (`ACTION_SETS.playhead` in
    `system/editActionSets.ts`).
  Phone Edit stage:
  - Edit sub-bar. The spec's SCR-PHONE-TIMELINE has a 44 px sub-bar with the
    surface switch centered, Fit on the left and the mixer icon and eye on the
    right, and a 16 px overview strip as its own row. The code's Edit bar holds
    the switch, the overview strip and Mix (`stage/edit/PhoneEditSurfaceView.tsx`);
    Fit, zoom and the eye are in a floating group over the lanes
    (`stage/edit/EditCornerView.tsx`). The spec contradicts itself here: the
    corner zoom cluster (spec-edit.md lines 319 and 981) floats Fit, zoom and
    the eye over the lanes, as the code does.
  - Find. The spec says Find opens from the eye or search in the sub-bar's right
    (SCR-PHONE-TEXT, and "Layers: eye popover in the Edit sub-bar" in the More
    hub table). The code puts Find in transcript, Show cut text and Follow the
    playhead as icon buttons in the Script header, above the text
    (`system/ScriptPane.tsx`, passed `onFind` by `stage/edit/script/ScriptHost.tsx`);
    the phone Edit sub-bar has no search or eye.

  Header and Stage menu:
  - design-system 4.1 says Invite is hidden for Viewer and Commenter, but the
    code hides it for every guest link (`canInvite` in `system/AppHeader.tsx`).
  - design-system 4.1 puts Undo and Redo in the header with no exception, and
    spec-edit.md's SCR-PHONE-TIMELINE header line lists them there too. On a
    phone Editor link with a Player bar they are in the Player
    (`stage/frame/StageFrame.tsx`), which spec-edit.md:942 and
    spec-review-deliver.md now say.
  - spec-review-deliver.md's guest header says 56 px with the guest's own
    avatar; the code uses the 44 px (phone) and 48 px header tokens and has no
    own-avatar control.
  - A short frame also slims the Player's controls (`styles/partials/system.css`);
    the spec states only the one-row claim.
  - spec-record.md keeps the 30 s "Reconnecting…" tile for a disconnected recorded
    person, but a disconnected peer goes straight to Left (`roomPeople.ts`) with
    no lost glyph.
  - inventory.md has no rows for the Stage menu, the Tools button or the Tools
    sheet.
  - [gui-mobile.md](gui-mobile.md) (line 341) states the short-frame trigger
    with a Prepare floor (`--prepare-list-min`, 22 rem, portrait only) and no
    rule for a Player over 40 % of the frame; the spec and `frameFolds` in
    `stage/frame/useShortFrame.ts` have the 40 % rule, and the spec's "stage's
    minimum body" includes the Prepare floor.

  Home-screen hint: the card reads "For full screen, tap Share, then Add to Home
  Screen." (`stages/home/HomeView.tsx`), where spec-review-deliver.md BAN-HOME-SCREEN-HINT (Spec)
  says "Add to Home Screen for full screen." Its close control is an X icon
  (`CloseButton` in `system/Card.tsx`) named "Dismiss: Add to Home Screen
  hint", which is what design-system 4.8a asks for a hint, so only the wording
  differs.
  The docs audit also found stale prose that #5205 left behind, to fix in a
  follow-up: the SCR-GUEST-MOBILE row
  (inventory.md line 219) still describes the retired Listen and More shell;
  INT-PLAY and INT-SCRUB (inventory.md lines 282 and 284) still cite the retired
  SCR-PHONE-LISTEN; design-system.md, the Player and Action bar entries' Used lines, still name
  the retired SCR-PHONE-LISTEN and INS-PEEK; the heading at spec-edit.md line 621 still says "peek";
  ux/pages/brief.md line 123 still lists Listen / Timeline / Text / More; the
  BAN-HOME-SCREEN-HINT (Today) line in spec-review-deliver.md still
  describes a banner inside the More hub, and the Home-screen hint row in
  spec-edit.md (line 804) still says the Project menu.

- [#5205](https://github.com/calebn/sharecut-studio/issues/5205) also found two
  specs that disagree about the Home-screen hint. The More-hub table in the
  [Edit stage spec](design/stages/spec-edit.md) puts it in the Project menu;
  [spec-review-deliver](design/stages/spec-review-deliver.md) and the code show
  it as a card on Home.

- [#3543](https://github.com/calebn/sharecut-studio/issues/3543) tracks a Fix text
  shortcut mismatch in the [Edit stage spec](design/stages/spec-edit.md).
  Typing with a Script word selected leaves the selection in place. To open
  Fix text, press Enter or F2 on the selected word, or double-tap it on a touch
  screen. Desktop double-click selects the word without opening the field.
  See the [current Script controls](daw-editing.md).

- [#3505](https://github.com/calebn/sharecut-studio/issues/3505) changed what
  dragging the phone Inspector sheet below Peek does to a committed range. The
  [design system](design/stages/design-system.md) says the drag clears the
  selection. A clip or other selection still goes with the sheet, but a
  committed range stays selected, because swiping a sheet away is a cancel
  (`stage/edit/useInspectorOpen.ts`).

- [#5061](https://github.com/calebn/sharecut-studio/issues/5061) (D3, unbound key and story ids): `spec-edit.md` line 720 opens Commands and shortcuts with
  Mod+Shift+P; the keymap binds only `/` and `?` (Firefox reserves Ctrl+Shift+P).
  The story ids `System/Palette` (`design-system.md` line 158) and
  `Shell/Palette` (`spec-edit.md` line 721) are `Templates/CommandPalette` in
  code.
