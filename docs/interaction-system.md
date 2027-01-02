# Interaction system

This document defines how a user acts on ShareCut Studio and how the UI responds. It names one path for each interaction, where that path is declared, and the checklist a new interaction passes before shipping. It governs `gui/web/` across every shell (desktop, tablet, phone) and input (pointer, touch, keyboard, assistive technology).

It sits under three documents and does not repeat them:

- [UI philosophy](ui-philosophy.md) owns trust requirements and wins on conflict.
- [Communication philosophy](communication-philosophy.md) owns voice, the Terminology table, control placement, and the mobile checklist.
- [Touch editor decisions](touch-editor-decisions.md) own the touch input grammar and the visible-equivalents rule.

Styling lives in [design tokens](design-tokens.md) and [`.agents/rules/gui-styling.md`](../.agents/rules/gui-styling.md).

Each rule below is a **requirement**. Rules name the live file where implemented, or the remaining gap under [Shipped gaps](#shipped-gaps).

## The path of an intention

Every interaction follows one path.

```text
input  →  target  →  command  →  mutation  →  feedback
```

1. **Input.** A key, pointer press, touch gesture, menu item, Commands and shortcuts row, or button never mutates the project directly. It resolves to a target or runs a command.
2. **Target.** Targets resolve from explicit argument, then selection, then focus. A command missing a required target renders disabled with a reason and never guesses or runs silently.
3. **Command.** Every button, menu item, Commands and shortcuts row, shortcut, gesture, and status chip calls the same catalog command.
4. **Mutation.** Changes go through the document command path and History so one user gesture is one undoable step. While History previews an earlier point, every `mutates` command is disabled with one reason, and Undo and Redo wait for **Go back to this** or **Return to now**.
5. **Feedback.** One channel states what happened, carries Undo beside undoable steps, and clears when the raising surface closes or its gesture ends.

## Registries

Declare each concept once. A second map from the same key is a bug.

| Thing | Declared in | Locked by |
| --- | --- | --- |
| Command (`id`, `label`, `shortLabel`, `variants`, `category`, `when`, `paletteRunnable`, `breaksFollow`) | `gui/web/src/commands/catalog.ts` (`COMMANDS`), types in `commands/types.ts`, predicates in `commands/context.ts`, labels in `commands/labels.ts` | `commands/governance.test.ts`, `commands/labelParity.test.ts` |
| Shortcut | `gui/web/src/keymap/registry.ts` (`KEY_BINDINGS`, exported as `KEYMAP_COMMANDS`, plus `SHARED_KEY_ORDER`); `keymap/listener.ts` owns the global `keydown` listener | `commands/governance.test.ts`, `keymap/sharedKeys.test.ts`, `make cheatsheet-check` |
| Touch target chooser lift feedback | `timeline/TimelineChooser.tsx` (open and focus state), `stages/edit/TargetChooser.tsx` (caption), `announceStatus` (speaks hint once per open) | `timeline/TimelineChooser.test.tsx`, `stages/edit/TargetChooser.test.tsx`, `e2e/touch-chooser.spec.ts` |
| Linked reveal across surfaces | `gui/web/src/utils/linkedReveal.ts` (placement), `state/linkedRevealRegistry.ts`, `state/handScrollRegistry.ts`, `state/selectionSlice.ts`, `stage/edit/script/useLinkedReveal.ts`, `timeline/useTimelineFollow.ts` | `state/linkedRevealGovernance.test.ts`, `state/selectionGovernance.test.ts`, `state/linkedReveal.loop.test.tsx`, `e2e/linked-reveal.spec.ts` |
| Touch hit kind and gesture | `gui/web/src/timeline/inputContract.ts` (`HIT_KINDS`, `TOUCH_GESTURES`), `timeline/hitRouting*.ts`, `hooks/gestureConstants.ts` | `timeline/gestureGovernance.test.ts`, `inputContract.conformance.test.ts`, `inputContract.manifest.test.ts` |
| Automatic mute target (`applied-mute`, `appliedMute`) | `timeline/AppliedMuteLayer.tsx`, `edit/appliedMute.ts`, `stage/edit/appliedMuteSections.tsx`, `inspector/selectionSurface.tsx` | `timeline/AppliedMuteLayer.test.tsx`, `stage/edit/appliedMuteSections.test.tsx`, `e2e/applied-mute-restore.spec.ts` |
| Edit marker kind (`EditType`, `EDIT_MARKERS`, `PENDING_KIND_OF_TYPE`, `joinKind`, `appliedKind`) | `gui/web/src/utils/editMarkerRegistry.ts` (`EDIT_MARKERS` `satisfies Record<EditMarkerKind, ...>`), `--color-mark-<type>` tokens, CSS rules (`.sys-seam-diamond`, `.pending-overlay.<variant>`, `.applied-tick--<variant>`) | `utils/editMarkerRegistry.test.ts`, `edit/joinRender.test.ts` |
| Selection kind and its surface | `gui/web/src/inspector/selectionSurface.tsx` (`SelectionKind`, `SELECTION_SURFACES` with `body` and `screens`) | `selectionSurface` tests, `stage/edit/useInspectorOpen.test.tsx` |
| Capability (GUI, command, keys, touch, MCP, CLI, skill) | `contracts/capabilities.manifest.json` | `make generated-check`, `commands/manifestSurfaces.test.ts` |
| Term | `docs/communication-philosophy.md` § Terminology | Review (advisory `user-facing-copy-and-controls` docs-sync rule) |
| Job result feedback | `state/uiSlice.ts` (unidentified start tokens and tagged feedback records); `runAnnouncedJob` (`surface: "toast"` keeps chip quiet and toasts failure/cancel) | `state/runAnnouncedJob.test.ts`, `hooks/useJobStatusAnnouncement.test.tsx`, `stage/hosts/DeliverHostAnnouncements.test.tsx` |
| Correction report disclosure | `panels/CorrectionReport.tsx` (native Show/Hide/Retry scoped to the selected History step; Retry reads only) | `panels/CorrectionReport.test.tsx`, `panels/HistoryPanel.test.tsx` |
| Settings move recovery | `settings/` opens confirmed destinations via the shared automatic and **Open episode** navigation path | `settings/SettingsSheet.test.tsx`, `e2e/settings-move.spec.ts` |
| Deliver outputs rail and list-to-page | `system/StatusList` (`roving`), `system/useRovingRows.ts` (`ArrowUp`/`ArrowDown`/`Home`/`End` move; `Enter`/`Space`/`ArrowRight` open bench and focus `h2`; `ArrowLeft`/`Escape` return to row on wide), `DeliverListToPage.tsx` (on phone, `@container dv-stage < 50rem`, or `data-frame-short`, with top back bar `‹ Deliver`, `‹ Show notes and feed`, or `‹ Edit`, `useShellHistory.ts` `4.8a` overlay-first Back and orphan marker cleanup, active Deliver tab return-to-list, `.dv-dock` `2.75rem` when short; sibling row verbs; Export/Cancel in rail foot or `.dv-dock` only) | `stages/deliver/DeliverWide.test.tsx`, `stages/deliver/DeliverListToPage.test.tsx`, `stage/frame/useShellHistory.test.ts`, `e2e/deliver-rail.spec.ts`, `e2e/deliver-list-to-page.spec.ts` |
| Deliver editable DAW session | Episode file bench expands **Editable DAW session**, picks format in a labeled native select, runs **Export DAW session**, uses Download/Reveal row | `e2e/deliver-daw.spec.ts` |
| Deliver Part export | Episode file Range and name drive Export in rail foot or `.dv-dock`; conflicts confirm with Keep focused and Replace retries once | `e2e/deliver-export-phone.spec.ts` |
| Deliver loudness | Episode file shared toggles update host export provider intent (snapshotted on Export); Feed repair always uses Project default | `stage/hosts/DeliverHostLoudness.test.tsx` |
| Token (color, space, type, z role) | `gui/web/src/styles/theme/`, `deploy/brand/brand-tokens.css` | Stylelint, `tests/test_css_policy.py` |

## Selection

1. **One store.** Selection is one value with one `kind` and one `id` set. Track focus, clip focus, and range are derived views, not sibling stores.
2. **One kind per target.** Tapping a word uses one kind; extending it to a range changes the kind once. Two kinds for one target would create competing inspectors and sheets.
3. **One table.** `SELECTION_SURFACES` is the single map from `SelectionKind` to inspector `body` and sheet `screens`. Phone and tablet share the same `screens` contract.
4. **Selection survives mode and shell changes.** Switching between Timeline and Script or rotating the device preserves selection until an explicit clear or new selection replaces it.
5. **Selection is visible.** Selected targets highlight on the canvas and display their Terminology noun in the inspector header or sheet title.
6. **Completed review releases its target.** A completed single-edit Approve or Reject clears its captured selection when the reply reports an affected edit (even before delayed document adoption) or when the target is already absent. Queued work and zero-effect replies with the target present preserve selection. Newer selections and project lifetimes are untouched.
7. **A selection that scrolls away keeps its bar.** Floating Action bar placement uses bounds math (`useSelectionAnchor`, `ui/anchorPin.ts` `pinOf`), keeping clear of sticky track headers, ruler, and short-frame track fallback ([GUI mobile](gui-mobile.md#decision-track-actions-move-to-tools-only-when-a-folded-timeline-cannot-fit-the-floating-row)). When a timeline anchor scrolls wholly off screen, the bar pins to the nearest viewport edge (`sys-actions--pinned`) and adds **Show edit** (pending edits) or **Show selection** (`view.revealSelection`, no shortcut, no MCP/CLI twin). On desktop and tablet, **Show selection** scrolls both axes (`commands/timelineReveal.ts` `revealAnchor`), forces a linked reveal even within the 600 ms user-scroll window, unpins follow during playback, and leaves playhead, selection, and focus unchanged; on phone, it seeks the playhead to the selection start.
   - Script word bars (`stage/edit/scriptBarPlacement.ts`) place below the selection (holding initial left alignment as selection grows), flip above, fall back to the far edge of the Script, or dock in the Timeline corner row (else Script foot), avoiding the Script header, selected words, handles, coach tips, and Timeline corner. Where the Script body is a single line (such as a phone held sideways), the bar hangs above the Script header over the Timeline at every scroll position (covering the header only if even that spot is off screen). When narrow, secondary verbs fold from the end into **More** (ranking Split above Hear, Comment, Fix text, and Record over so Split folds last among them, and still folds if Show selection takes room; Cut stays first, then Inspect), transferring focus and disabled reasons to **More**, capping tall **More** menus at a half-visible row within available height, and dropping the **Show selection** label (keeping tooltip/accessible name) once folding is exhausted.
   - When the band between the app header and Player is under `6×` root text size (`12×` on `data-frame-short`, with `0.5×` hysteresis per `stage/edit/scriptBarForm.ts`) and a Script word selection exists, the bar docks as a compact `>=44 px` row between app header and Player (carrying **Show selection** whenever the selection's first word is out of view, even if later words remain visible). It hides during handle drags. On `data-frame-short`, the app header and collapsed Player compress to one `--touch-fixed` (`44 px`) row, stages fold into the Stage menu, the Script sub-header scrolls inside the Script body instead of pinning, stacked Edit lanes yield floor height to the `8rem` Script floor (or equal share under twice that floor), and short touch screens that shrink lanes to show every track whole (`#4947`) keep the stacked Script pane closed until opened by Script focus, `T`, Script toggle, Find, Fix text, or Review's **Open in Edit**.
   - Reaching the pinned state announces `"<label> to return to it"` politely once. The phone dock shows **Show** whenever the anchor is drawn. The Inspector card hides while its anchor is off screen and coexists with the pinned bar.
8. **Selecting on one surface reveals it on the other.** No zoom changes. A selection or seek writes a required tag naming surfaces that already show it (`null` disables reveal), and each other drawn surface places it once via `utils/linkedReveal.ts` (stay if visible, slide if near, center if far, start at edge if too long). Linked reveal never breaks a follow pin; **Show selection** unpins both surfaces during playback. Requests are dropped (not deferred) within 600 ms of user scroll, on a pinned playing surface, or while following a person (**Show selection** ignores the scroll guard). While paused, requests whose playhead moved away are retired. Surfaces without a matching target fall back to the click's playhead (clip clicks do not seek, so the Script stays put). Undo and agent selections reveal both surfaces.

Shipped invariants (`state/selectionSlice.ts`, `state/selection.ts`, `selectionSurface.tsx`):

- Single selected point words highlight their audible slice on the original speaker's Timeline lane when uniquely placed, without changing range targeting.
- Script Fix text keeps an open field pin across shell remounts/rotations (`#1870`). Blur saves and keeps focus at the destination; Enter and Escape return focus to the word; Tab advances to the next unsure word only when saving a change (`ScriptHost.fix.test.tsx`).
- Word Inspector bodies place correction fields and Apply above secondary metadata, keeping the full word as the accessible heading. Reordering sections preserves component identity and local drafts (`#2163`, `stage/edit/selectionSurface.test.tsx`).
- Range verbs sit on the Action bar (`BarItem.split` uses an anchored chevron popover on desktop/tablet and a More content-height sheet row on phone); Range fields place In/Out and word handles first. Uncommitted spans live in `rangeDraft` until `commitRange`.
- `utils/pendingReviewPass.ts` owns single-review completion across the Action bar (`commands/editVerbs.ts`), Inspector (`stage/edit/PendingEditBody.test.tsx`), and Review queue (`timeline/PendingEditOverlay.test.tsx`, `commands/editVerbs.test.ts`).
- `commands/pendingAccept.ts` executes accept across every surface (`pendingAcceptRoute` in `commands/pendingDecision.ts`). Leave suggestions apply a one-undo dismissal with no audio cut and never route to `ApproveEdits` (`commands/pendingAccept.test.ts`, `commands/pendingDecision.test.ts`, `e2e/pending-leave-action-bar.spec.ts`); Review displays **Leave** and **Left alone** (`itemVerbLabel` in `review/reviewQueueModel.ts`) while deciding via `rejectEdits`.

## Targets

1. `resolveTrackId` (`commands/targets.ts`) resolves explicit `args.trackId`, then selected clip or track, then first targeted track, then (when nothing is selected and keyboard focus sits on a header or `.lane-row`) that row's track, else `null`.
2. Any command whose `when` is false renders with `disabledReason` explaining what to select or open. `Button`, `ToggleButton`, and `CommandButton` never use native `disabled` (`#1444`).
3. Touch targets are **armed** by long press before acting, except a selected clip's Trim start or Trim end strip (`quickDrag` in `timeline/inputContract.ts`). Armed state is announced (`timeline/touchGrammar.ts` `announceArmed`) and cleared on gesture end or surface change. When overlapping hits open the chooser and the finger lifts without picking, it stays open with `"Tap an item, or tap away"` spoken once, counts targets before a chip is active, marks the selected target with a check badge, lets keyboard focus retire the hint, fans >5 hits via More/Back without committing, and cancels on tap-away or Escape.
4. Mouse acts on press; changing this requires a decision in `docs/touch-editor-decisions.md`.

## Actions and menus

1. **Visible actions are commands.** `CommandButton` and `CommandMenuItem` take a command id. Plain `Button` handlers manage local UI state only, never project edits.
2. **One menu primitive.** `ui/Menu` (`MenuItem`, `MenuSection`, `topLayerFloor.ts`, `useMenuKeyboard.ts`) lives in the top layer, handles arrow keys, Home, and End, closes on choose or Escape, and restores anchor focus. Exclusive choices pass `checked` (`menuitemradio` with `aria-checked`). Its root uses `tabindex=-1`, forwarding direct focus to the first menuitem or focusable child (so empty menus stay focusable without adding a Tab stop); blank clicks blur via the dismissal path with child blur callbacks before closing, and empty-menu padding clicks stay open. Two remaining hand-rolled menus are listed under [Shipped gaps](#shipped-gaps).
3. **One context-menu descriptor.** Touch long-press and desktop right-click render the same create-menu descriptor. Keyboard reaches it via Menu or Shift+F10 (`create.menu`, over the focused target or playhead on the selected track).
4. **Menu items name the command.** Items display `CommandDef.label`, show keymap shortcuts outside phone (hidden visibly on phone while active for keyboard), and carry `disabledReason`. Commands and shortcuts and the range context menu share availability; on a published copy, **Play range** stays unavailable and tells guests to ask the host for a live link.
5. **Menus hold choices, not state.** Inputs and persistent toggles belong in a sheet or panel.

## Dialogs, sheets and confirms

Three overlay primitives exist:

| Primitive | Use | Desktop | Phone and tablet |
| --- | --- | --- | --- |
| `Menu` | Transient choice | Anchored popover in top layer | Same, with touch item height |
| `Dialog` | Task with inputs and primary action | Centered modal | Bottom sheet with primary pinned above home bar |
| `InlineConfirm` | Irreversible destructive confirm beside its control | In place, Keep first, danger last | Same |

1. **One at a time.** Opening a sheet closes any open sheet; stacking is a bug. `askConfirm` (`feedback/ask.ts`) renders through `Dialog` and follows this rule.
2. **Sheets have three zones on phone.** Header (title and Close), scrolling body, and footer (primary and secondary actions; [`docs/gui-mobile.md`](gui-mobile.md#selection-sheet-inspector-and-action-bar)). Action controls never sit in the header; Back navigation sits in `Dialog` `headerStart`. At large text when half and full drawer detents match height, buttons, slider, and swipe share one upper stop.
3. **One gate for shortcuts.** `overlayOpen()` (`ui/modalGate.ts`) is the sole gate. Menus block all keymap shortcuts; modal dialogs allow only their declared `modalGate` `shortcuts` list and own Escape.
4. **Uniform dismissal.** Escape, Close, and scrim tap cancel (except consent dialogs with `Dialog scrimDismisses={false}`, such as Join sheet). Focus returns to the opener (for menu items that open overlays, to the menu's anchor button). Closing Settings clears that opening's Move refusal while keeping a confirmed destination available and focusing **Open episode** on reopen. Closing a selection Inspector preserves layout intent, letting viewport and intent determine panel restoration.
   Five exits differ in what they drop:

   | Control | Drops | Keeps |
   | --- | --- | --- |
   | Clear selection (Action bar, Esc after Inspector) | Selection, armed range, Inspector | Saved corrections and edits |
   | Clear selection (Script header or phone Inspector dock) | Selected words | Armed range draft, saved corrections and edits |
   | Close (Inspector header, or dock at dock detent) | Inspector panel | Selection |
   | Cancel fix (Fix text field, Esc) | Typed draft | Words, still selected |
   | Leaving the Fix text field | Nothing (saves draft) | Selection |

5. **Inspect reveals its Timeline selection.** On desktop and tablet, opening the Inspector scrolls an off-screen Timeline anchor horizontally into view without moving the playhead and focuses the Inspector; panning the anchor away hides the card until it returns.
6. **One confirm primitive each.** Use `askConfirm` for dialogs and `InlineConfirm` for in-place confirms (one non-`askConfirm` pattern is listed under [Shipped gaps](#shipped-gaps)). Split cuts immediately on every shell with Toast Undo. Anchored dialogs (`anchor`, such as the join editor) are non-modal in the top layer and close when a modal opens.
7. **Confirms state the consequence.** Primary names the outcome ("Remove track"), secondary is "Keep", and the body names what is lost. `window.confirm` fails lint (`no-alert`). `askConfirmWithOption` adds one unticked checkbox with its consequence (such as removing a room participant).

### Decision: Save-as-you-go sheets close with Done

<!-- decision
id: D-sheets-close-with-done
status: accepted
date: 2026-11-10
decided-by: calebn
evidence:
- #3611
- Owner: "better/more descriptive is the real goal"
manual-review: the reviewer of a sheet or dialog change checks the close button's label
-->

A sheet or Inspector that saves as you go closes with Done, a confirm offers Cancel and a verb, X appears only where nothing is edited, and a more descriptive label wins. Studio does not yet follow this everywhere: the full-screen Inspector says Done, while other sheets still show Close.

## Feedback

1. **One channel.** `announceStatus` (`state/uiSlice.ts`, backed by `state/uiFeedbackSlice.ts` and `state/uiFeedback.ts`) owns ordinary feedback and job result batches, rendering `feedback/FeedbackToast.tsx` (appended after the app outside inert modal trees) and speaking through `ui/StatusLiveRegion.tsx`. Panels never mount their own toast or `aria-live` region. Comment Undo toasts and Needs attention announcements share this channel.
   - **Floating placement (`feedback/toastDock.ts`).** Keeps clear of visible comment/guest-name fields, `[data-row="refused"]` / `[data-row="error"]` inspector rows, the Edit timeline corner, selected clip trim/fade corners, phone Record dock / Edit actions + Inspect grip, and Deliver's Export button (covering Export only when no field-clear and control-clear spot fits, such as 200% text). When a phone toast overlaps a scrolling sheet tail (`.sys-inspector--phone .sys-inspector-scroll`), temporary scroll clearance is added only if a full touch row plus gap remain above it, and removed on dismiss. See [Feedback toast](gui-mobile.md#feedback-toast) for the 320x300 limit.
   - **Help, Invite, and toast keys.** Anchored Help speaks reference/Reports updates through the shell; modal Help uses its step live region outside the ZIP summary region; deleting a Help → Reports row moves focus to the next row, empty-state action, or Back; offline queueing requires opting into **Send when online**. Invite includes share Undo in its Tab cycle. Escape dismisses the newest toast when focus is outside fields and nothing higher in the Escape order applies (`feedback.dismiss`), or returns focus when dismissed from inside the card. `F8` (`feedback.focusToast`) focuses the toast's action or card; Commands and shortcuts exposes `Undo: <toast text>` (`feedback.undoToast`).
   - **Job result ownership.** Export (Deliver and in place) reserves ownership before its start POST and binds only the returned job ID; generic success waits only on initial matching starts. Only verified results enter success toasts (`summarizeResult` adds an action such as Reveal or Download only for a single verified outcome, never on merged batches). Receipt failures update the mounted failure row and reach the shell live region from any stage. Distinct owned outcomes always deliver even when text matches the prior outcome, resource changes do not replay unchanged chips, and bound aborts or follower failures stay unverified until project reset (even after spoken-history eviction).
2. **Undo rides with the result.** Mutating commands pass `undo` to `announceStatus`; non-History changes (such as comment resolve) pass `reverse` whose `run` returns `true`, `false`, or an error reason string. Server-timed Undo (Stop sharing, End room) passes `dwellMs` set slightly inside the server deadline while the server remains authoritative. A toast tagged `data-modal-action-origin` (a `reverse.share` Undo whose `returnFocus` target lives inside the innermost modal dialog, or a toast shown while a `[data-hosts-toast]` modal such as `HistoryPanel` is open) renders above the modal scrim (`calc(var(--z-command-palette) + 1)`) and enters the dialog's Tab cycle after the panel; unrelated Undo, action, and plain status toasts remain covered (`portal.inert`) and excluded from the modal's Tab cycle. `commands/undoToast.test.ts` verifies every `mutates` command.
3. **Status and error are distinct styles.** `announceStatus(..., { tone: "error" })` names the failure and next step, sanitizing env vars, paths, and ids. `ui/Toast` accepts an optional decorative `icon` and `undoLabel` (such as `"Undo all"`).
4. **Feedback belongs to its surface.** Gesture (`gesture: true`), selection, and panel messages clear when that gesture, selection, mode, or panel ends; only job progress and save state persist in the status row. Stale segment inserts explain themselves in their card with **Refresh preview** and **Insert** ([Insert segment](segments.md#studio)). Live review links with unavailable audio show one frame alert with **Retry**, deferring automatic Role and Undo hints until cleared; transient audio failures use the Player error pill and **Retry**.
5. **Empty states carry the action.** `ui/EmptyState` states what the area is for and provides the one action that fills it.
6. **Recovery actions work everywhere.** **Inspect History** opens History on every shell.
7. **Internals stay out of copy.** No env var names, ids, file paths, or stack traces appear in toasts, banners, or empty states, and sentences are never truncated.
8. **Auto-dismiss timing.** Toasts stay `6 s` (`TOAST_MS`), or `10 s` (`TOAST_UNDO_MS`) with Undo, pause while hovered by mouse/pen, focused, or while Undo cannot act (except server-backed Undo deadlines, which never pause), and pause up to `6 s` extra (`TOAST_CLIPPED_MAX_MS`) when browser intersection ratio is under `0.95` (`VISIBLE_RATIO`).

### Proposed decision: Coach tips

<!-- decision
id: D-coach-tips
status: proposed
date: 2026-11-10
decided-by: issue #2294 implementation
evidence:
- #2294 G2, survey row D-16: spec-edit DLG-GESTURES gives each touch gesture one line, 240 px at most, dismissed by any action, never repeated
- Undo tip trigger broadened from the first Cut to the first undoable edit (D-late-12, a default the owner can override)
- #3554 trim tip: a fixed overlay at the clip's start, not a CoachTip around the anchor and with no arrow, because inside the clip it spilled under neighbours, was spent unseen when the start was scrolled off and overflowed at 200% text (D-late-18)
- #4947 F1, owner approval cmsg_01JPrLKppEDPeYGwF77MLf6JLF25SYVP4zxPZmoM7TG2Pj: hold-to-choose tip on the first ambiguous tap
- #4947 F8 follow-up to #5176: tablet action-bar overlap and large-text narrow-clip end-handle occlusion reproduced in real Chromium
- #6509 EDIT-01: touch and hold selects a phone Script word in one step, so the phone Script names it once, and only where a word can be selected
- #6035: a first-run coach mark for the camera shots, on the first press of one, because nothing on screen says that 1 to 9 change it. With a mouse it names the keys, the only tip that is not for a finger
enforced-by:
- gui/web/src/utils/coachTip.test.ts::holds the lines the spec, the phone Script and the camera shots name
- gui/web/src/timeline/hitRouting.test.ts::taps the winner on a release within the slop, while the pointer is live
- gui/web/e2e/touch-chooser.spec.ts::the first ambiguous touch teaches the hold once without changing the tap
- gui/web/src/system/useCoachTip.test.tsx::goes on the next press elsewhere and is remembered
- gui/web/src/stage/frame/StageFrame.test.tsx::says nothing on a tablet, where two-finger tap does not undo
- gui/web/src/stage/edit/script/ScriptHost.selectTip.test.tsx::teaches the first selection gesture on a phone Script, then goes on the next press and stays gone
- gui/web/src/system/ScriptPane.select.test.tsx::draws the hint beside the grips, hung off the pane
- gui/web/src/system/handleHintPlace.test.ts::flips above the start grip when the end sits near the foot of the view
- gui/web/src/system/handleHintPlace.test.ts::returns null when the tip is taller than what is on screen
- gui/web/src/timeline/ClipBlock.test.tsx::shows beside the start handle when a touch selects the clip, and stays through the press
- gui/web/src/timeline/ClipBlock.test.tsx::says nothing when the touch lands on a clip that was already selected
- gui/web/src/timeline/ClipBlock.test.tsx::does not raise, and is not spent, where no spot shows all of it
- gui/web/src/timeline/ClipBlock.test.tsx::lets go, unseen, when the clip starts to move, and stays gone after the drop
- gui/web/src/timeline/trimHintPlace.test.ts::returns null when no spot shows the whole tip
- gui/web/src/timeline/ShotLane.test.tsx::says once what a pressed shot is for, by the pointer in use (%s)
- gui/web/src/timeline/trimHintPlace.test.ts::fits exactly against each edge of the view
- gui/web/src/timeline/TrimHint.test.tsx::is placed again when the lanes scroll or the window resizes
- gui/web/src/timeline/TrimHint.test.tsx::places a hint for the %s below the marker lane rather than hiding it
- gui/web/src/timeline/TrimHint.test.tsx::releases unseen rather than covering the entire end trim handle
- gui/web/e2e/coach-tips-real-app.spec.ts::a tablet's floating Selection actions remain reachable at 200% text
- gui/web/e2e/coach-tips-real-app.spec.ts::trim tip clears the moved floating controls on a tablet height change
- gui/web/e2e/coach-tips-real-app.spec.ts::selecting a clip shows the tip clear of its handle, a press clears it, it never returns
-->

`utils/coachTip.ts` owns the copy (`COACH_TIPS`), seen flags, and single active slot; `system/useCoachTip.ts` raises surface tips and `timeline/useTimelineHitRouting.tsx` owns the hold-to-choose tip.

| Tip | Raised by | Shown at |
| --- | --- | --- |
| Drag the edges to trim | First touch selecting an editable clip | Portaled to `main` inside the visible lanes window, avoiding selected trim handles, reachable fade corners, Edit corner, and Selection actions |
| Hold to choose between overlapping items | First settled touch tap where a hold would open the chooser | Beside tap inside visible lanes, avoiding tap point, handles, fade corners, Edit corner, and Selection actions |
| Drag the handles to adjust | First touch selection in Script | Beside end grip in Script pane |
| Touch and hold a word to select it | First selectable phone Script with words (never read-only/comment-only/frozen) | Hung above foot of Script, clear of dock |
| Two-finger tap to undo | First undoable toast on phone shell | Header inline end below stage control bar |
| Press 1 to 9 to change this shot's camera / Double-tap a shot to change its camera | First press of a camera shot outside review | Under press, below marker lane |
| Drag across a lane to select | First press arming Select range toggle on tablet/desktop | Over the toggle |

1. **Touch only, except camera shot keys.** `show()` requires `pointerKind === "coarse"`, except `KEY_TIP` (`shotKeys`), which shows only for non-touch pointers.
2. **One at a time.** Raises while the slot is occupied drop without spending the tip (and the Undo tip waits for a guest's Role chip hint). Handles, trim, and timeline tips release the slot unseen if their selection clears, clip moves, or no unobstructed spot fits.
3. **Dismissed by any action.** Any pointer press or non-modifier/non-Tab key outside the bubble, its close button (returning focus to its clip, tapped control, or shot), or an anchor press dismisses it. Capture-phase listening prevents the raising press from dismissing it.
4. **Never repeats, per browser.** Persisted under `sharecut.coachTipSeen.<id>` in `localStorage` (in-memory session set backs blocked storage).
5. **Teaches only where supported.** The Undo tip uses the same phone-editor gate as `useTwoFingerTap` and anchors to the header rather than the toast dock.
6. **Within 15 rem.** Caps at `min(15rem, 90vw)` and wraps cleanly at large text.
7. **Covers no control or handle.** Phone hides the range toggle tip behind the docked Range sheet without spending it. Timeline tips recompute on scroll, resize, or control moves, avoid all reachable trim strips, fade corners, Edit corner, and floating Selection actions (while never entering neighboring handles/fades), and release unseen if no whole spot fits (`e2e/coach-tips-real-app.spec.ts`).

`undoTipMoment` controls which toast triggers the Undo tip. Back-to-back plain edits of the same `kind` (`cut`, `delete`, `split`, `review`) fold into one toast via `mergedEdits` / `feedbackPatch` (`state/uiFeedback.ts`) up to `MERGE_CAP` (`25`), including a `LAPSE_MERGE_MS` (`1500 ms`) window after Undo lapses unless already undone, labeling the button **Undo all**, restarting the Undo timer, speaking the latest edit message, and dropping the merged toast on partial walk-back.

## Keyboard and touch equivalents

1. **Every gesture command has a keyboard or visible control.** Per `D-touch-visible-equivalents`, visible controls sit in the bottom zone on phone and tablet.
2. **Every key is in the keymap.** No module attaches `addEventListener("keydown", ...)` outside `KEYDOWN_LISTENER_ALLOWLIST` in `commands/governance.test.ts` (`ui/useMenuKeyboard.ts` is one); component-local `onKeyDown` handlers stay inside `ON_KEY_DOWN_ALLOWLIST` (menus, fields, sliders).
3. **Dispatch order is declared.** Shared keys declare precedence in `SHARED_KEY_ORDER` and are verified by `keymap/sharedKeys.test.ts`.
4. **One touch grammar.** `HIT_KINDS` and `TOUCH_GESTURES` cover every draggable in `gui/web/src/`. Other surface gestures (splitter, reorder grip, fader, Listen scrub) require an entry in `SURFACE_GESTURES` in `timeline/gestureGovernance.test.ts` naming their governing decision.
5. **Focus is visible and ordered.** Tab order follows reading order, focus rings stay visible, Close/Escape return focus to the opener (unless an anchored dialog opts into preserving a dismissing control's focus), and the header's **Stop following** button returns focus to the followed person's visible avatar or **More people**.
6. **44 px touch targets.** Coarse-pointer targets meet 44 px except the documented dense-target exceptions in `gui/web/e2e/touch-floor.spec.ts`.

### Decision: Keys follow common editor convention

<!-- decision
id: D-editor-convention-keys
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2279
- #3217
- Owner: "all those sound good"
enforced-by:
- gui/web/src/keymap/registry.test.ts::binds J and L to shuttle, K to Pause and return, and bare Z to zoom to selection
manual-review: a key change is checked against common editor keys and browser-reserved chords
-->

S splits, Shift+S solos, Mod+E exports and J, K, L shuttle. Home uses Mod+I, R
and Mod+O because browsers reserve the usual chords.

## Names

1. **One label per command.** `CommandDef.label` is the visible name on buttons, menu items, Commands and shortcuts rows, and the manifest; `shortLabel` and `variants` live on the same `CommandDef` and are read via `CommandButton`, `CommandMenuItem`, or `commandLabel(id)`.
2. **Accessible name matches visible name.** `aria-label` only supplies what visible text omits (icon labels, toggle states).
3. **Nouns come from the Terminology table.** Add new nouns to `docs/communication-philosophy.md` § Terminology in the same PR.
4. **Status reads as a sentence.** Say `"Saved to project"`, not `"Save: ok"`.

## Shells and placement

1. **One frame, one command set.** `StageFrame` renders desktop, tablet, and phone from shared stage hosts and exposes the same commands; Commands and shortcuts (`?` or `/`) reaches every command.
2. **Phone stages.** Record, Prepare, Edit, Review, and Deliver sit in the bottom tab bar; Edit switches between Timeline and Script with cross-surface routes to every tool.
3. **Bottom zone for doing, top zone for context.** Player bar, tab bar, selection sheet, and primary actions sit at the bottom on phone and tablet, including armed-gesture instructions inside the sheet.
4. **Icon-only controls are named.** Edit corner and Player icon buttons carry accessible names, tooltips, and unavailable reasons. Long-pressing **Hear original** opens the hear menu. Phone Editor Undo and Redo sit together in the Player (long-press or right-click opens History; the Undo hint opens above the Player).
5. **Panel tabs are a tablist.** `role="tablist"`, `role="tab"`, `aria-selected`, arrow navigation, and `tabindex=-1` on the list (padding clicks focus the selected enabled tab without triggering selection or commands).
6. **Tablet Inspector clears Timeline controls.** The tablet Inspector card and floating Action bar avoid the Timeline view group (and join band picks during automatic reduction) beside, above, or below when space fits (shortening down to half minimum height if needed), falling back to screen/normal placement only when no clear spot fits.

## Where primitives and tokens live

| Need | Use | Not |
| --- | --- | --- |
| A button that runs a command | `ui/CommandButton` | `<button onClick={() => store.set…}>` |
| A toggle with state | `ui/ToggleButton` with `aria-pressed` | two buttons |
| A menu | `ui/Menu`, `MenuItem`, `MenuSection`, `ui/CommandMenuItem` | a `<div role="menu">` |
| A dialog or sheet | `ui/Dialog` (sheet on phone and tablet) | `ui/BottomSheet` directly, a custom popover |
| A destructive confirm | `ui/InlineConfirm` | `askConfirm` for an in-place choice, `window.confirm` |
| A question with text input | `ui/Field` in `ui/Dialog`, or surface popover (Home Open other) | a bespoke dialog |
| A disabled control | `disabledReason` | `disabled` |
| A form field | `ui/Field`, `ui/FieldRow`, `ui/InlineError` | a bare `<input>` with a sibling `<span>` |
| Feedback | `announceStatus` with `undo` or `reverse` | `ui/Toast` in a panel, local `role="status"`, second `StatusLiveRegion` |
| An empty area | `ui/EmptyState` with its `action` | a paragraph |
| A drag | a hit kind in `timeline/inputContract.ts` and `useLongPress` | an ad-hoc `pointerdown` handler |
| A color, space, size, or z value | `var(--…)` from `styles/theme/` | a literal |

### Marker lane gestures

`system/MarkerLane` owns marker presses on the rendered hit button while `timeline/MarkerLaneHost` supplies authoritative source times separately from preview geometry. Pointer drags and held arrows cancel on source span, duration, zoom, window start, or editability changes (preserving identical refreshes and host previews), on focus loss during a pointer drag, or on Escape/unmount, and commit once on arrow release or ordinary blur within shared whole-span bounds. Inline chapter naming runs `edit.addChapter` with `{ atTime, title }` (rejecting invalid names before setting pending flags or visibility), while Markers visibility independently controls clipping rendering and row height without hiding comments.

| Marker contract | Owner | Enforcement |
| --- | --- | --- |
| Captured gesture source, bounded movement and cancellation | `system/MarkerLane.tsx`, `timeline/MarkerLaneHost.tsx` | `system/MarkerLane.test.tsx`, `timeline/MarkerLaneRegression.test.tsx` |
| Shared named and generated chapter addition | `commands/chapters.ts` | `commands/addChapter.test.ts`, `timeline/MarkerLaneRegression.test.tsx` |
| Rendered marker hit ownership | `timeline/MarkerLaneHost.tsx` | `timeline/inputContract.conformance.test.ts` |

## Checklist

Every new or changed interaction answers every line (mark non-applicable lines `n/a` with reason in the PR):

- [ ] It is a `CommandDef` in `commands/catalog.ts` with `label`, `category`, and a typed `when`.
- [ ] Its label is the one visible name on every surface; any `shortLabel` is declared on the same entry.
- [ ] It has a keymap entry, or the PR states why not.
- [ ] It has a touch gesture in `inputContract.ts`, or the PR states why not, and gestures have bottom-zone visible equivalents.
- [ ] If it selects, the kind is in `SelectionKind` and `SELECTION_SURFACES`.
- [ ] If it needs a target, it resolves target → selection → focus and disables with a reason otherwise.
- [ ] If it opens an overlay, it uses `Menu`, `Dialog`, or `InlineConfirm`, one overlay at a time, following shell placement (on tablet, Inspector card and floating Action bar clear Timeline view controls and each other when space fits).
- [ ] If it opens a menu on touch, the same descriptor opens on right click and keyboard.
- [ ] If it mutates, it uses the document command path and `announceStatus` with `undo`.
- [ ] A touch chooser open after lift names its next action without implying a pick, speaks once, keeps tap-away/Escape cancellation, and exposes >5 hits via More/Back without accidental selection.
- [ ] Feedback clears with its surface; error copy names the next step and contains no internals.
- [ ] Caller-owned job results reserve ownership before start, bind only the returned ID, and never announce generic success before verification (including after abort, follower failure, and spoken-history eviction).
- [ ] Job batches keep fresh chip copy and unrelated ready outcomes, replace same-job progress with receipt failure, and toast only verified results.
- [ ] Controls meet 44 px on coarse pointers or match a named dense-target exception.
- [ ] Manifest row lists every GUI surface where the command appears.
- [ ] New nouns are in `docs/communication-philosophy.md` § Terminology; new gestures are in `commands/gestures.ts` (read by Commands and shortcuts).
- [ ] Marker gestures cover pending refusal, pre-threshold source changes, held-arrow cancellation, identical-source continuity, exact hidden-comment selection, and isolated 44 px horizontal targets in the 24 px row.
- [ ] Tests lock the command, key, gesture, surface row, and feedback (Vitest + axe for UI; Playwright in `gui/web/e2e/` for shells and overlays).

Exceptions: Settings **Open episode** uses native activation over the shared automatic-open navigation path with no command, shortcut, gesture, or Undo. Episode file **Loudness** buttons set local export intent natively; Export starts the job and named file actions enable only after listing IDs resolve.

## Enforcement

Locked automatically:

- Every `Locked by` cell in [Registries](#registries).
- Shared buttons disable only with a reason (`ui/Button.test.tsx`, `ui/disabledReason.tsx`, `useDisabledReasonNote` for visible touch notes and `aria-describedby`); keyboard/touch controls use `aria-disabled`, stay focusable, and refuse activation (`stages/edit/FindBar.test.tsx`, `tracks/TrackPlaybackMeter.test.tsx`, `system/Seam.test.tsx`).
- Label parity across `CommandButton`, `CommandMenuItem`, Commands and shortcuts, and manifest (`commands/labelParity.test.ts`).
- Manifest `gui` surface list and `gates` parity with catalog `when` (`commands/manifestSurfaces.test.ts`).
- Keymap order per shared key (`keymap/sharedKeys.test.ts`, `keymap/listener.test.tsx`), plus focused Script caret Backspace precedence (`system/ScriptPane.test.tsx`, `stage/edit/script/ScriptHost.caret.test.tsx`).
- Non-timeline pointer/touch/slider/drag ownership (`timeline/gestureGovernance.test.ts`).
- Command-owned follow-breaking setters (`setPlayheadSec`, `applyAnchoredZoom`, `fitToWindow`, `openStage`, `setReviewSection`, `setEditSurface`) called from `.tsx` controls via `execute` (`commands/controlSetters.test.ts`).
- Anchored `Dialog` opt-out reason (`ui/dialogSheet.test.ts`).
- `no-alert` (oxlint), axe in Vitest and Playwright, 44 px touch sweep (`gui/web/e2e/touch-floor.spec.ts`), and overlay reachability (`gui/web/e2e/overlayReachability.ts`).

Review enforces the remaining rules: single live region, feedback lifetime, shared touch/right-click descriptors, and shared phone/tablet `screens`.

### Enforcement tests

Run the five structural Vitest governance suites with:
`cd gui/web && npx vitest run src/commands/manifestSurfaces.test.ts src/keymap/sharedKeys.test.ts src/timeline/gestureGovernance.test.ts src/commands/controlSetters.test.ts src/ui/dialogSheet.test.ts`

(Note: `commands/controlSetters.test.ts` scans `.tsx` controls only; hooks such as `useFixedPlayheadScroll` are out of scope.)

| Suite | Protects | Recurring cost |
| --- | --- | --- |
| `commands/manifestSurfaces.test.ts` | Every literal `CommandButton`, `CommandMenuItem`, or `commandLabel` control lists its surface in the manifest `gui` row and matches `gates` to catalog `when`. | Add surface ids to `FILE_SURFACES` and the manifest row when rendering commands in a new file. |
| `keymap/sharedKeys.test.ts` | Shared keys dispatch in `SHARED_KEY_ORDER` (Backspace tries inspector track then clip after Script caret `ScriptPane.onDeleteBefore` declines; M mutes mic in an open room, else selection). | Add a `SHARED_KEY_ORDER` entry with a reason for any new shared key or colliding row. |
| `timeline/gestureGovernance.test.ts` | Every file outside `timeline/` owning pointer, touch, slider, or drag handling declares its kept decision in `SURFACE_GESTURES`. | Add a `SURFACE_GESTURES` line for a new surface gesture, or route through `commands/gestures.ts`. |
| `commands/controlSetters.test.ts` | `.tsx` controls change stage, Edit surface, Review section, playhead, zoom, or fit via `execute` so follow-break, gate, and argument checks run. | Add a `WAIVERS` entry with reason for non-user calls, or add new setters to `COMMAND_OWNED_SETTERS`. |
| `ui/dialogSheet.test.ts` | Every anchored `Dialog` staying off-sheet writes a literal `anchor.reason`. | Write one reason sentence (`>=30` chars) at each anchored `Dialog` call site. |

## Shipped gaps

Tracked against the rules above by the UI consistency epic:

| Rule | Shipped today |
| --- | --- |
| Opening after Settings Move | After a confirmed move, the old page shows the destination and **Open episode** instead of a busy state, keeping edits blocked until opened. |
| Result ownership and coincident feedback | Export (Deliver and in place) keeps original start blockers, binds the returned ID, holds unverified outcomes across abort/follower failure until reset, joins fresh chip copy and ready outcomes in one shell transaction, keeps receipt failure live-only, and toasts verified fragments alone (unclaimed outcomes keep observed copy). |
| Menus: one primitive, context menus from one descriptor | `stages/edit/CreateMenu.tsx` (via `timeline/TimelineCreateMenu.tsx`) and `stages/edit/TargetChooser.tsx` (via `timeline/TimelineChooser.tsx`) still hand-roll `role="menu"` in the top layer. `CreateMenu` shares `Menu`/`TargetChooser` dismissal rules (guarded `!next` blur, non-menuitem `onMouseDown` focus preservation, `Tab` dismissal with focus return, outside pointer press) and opens on right click, Menu, or Shift+F10 over a focused target (`hitRouting.ts` `openCreate`, `#1793`); marker buttons are focusable, and unfocused keyboard users use Commands and shortcuts or keys. Touch chooser keeps open state on empty lift and speaks its next-action caption via the shared channel (`#4947` F10); merging into `ui/Menu` remains open. |
| A selection that scrolls away keeps its bar | Multi-selected clips anchor to the first drawn clip. The floating bar's Show control runs `view.revealSelection` (Commands and shortcuts only, no key, no MCP/CLI twin since it only moves the local view or phone playhead, matching `view.followPlayhead`). |
| Confirms: one primitive | Model downloads render inline as a Model need row (`stages/prepare/ReadyList.tsx`, Deliver Episode file section, Review Queue job slot, `JobModelBanner`) rather than `askConfirm`; hand fixes use the Re-transcribe row. |
| Confirms: model not downloaded | `ModelNeedRow` (`models/ModelNeedRow.tsx`) renders inline ("Needs {what} · {size}" with **Get**, **Cancel**, **Try again**, and **Manage**; 64 px row inside Models sheet). `useModelResume` retries the stopped step once when downloaded without looping; Deliver focuses **Get** and keeps focus as **Get** becomes **Cancel**. |
| Backspace with only a caret | Script cuts the word before the caret (one undoable cut) on desktop keyboard only; touch uses long-press on the word then **Cut** in the dock. |
