# Interaction system

This document is the grammar for how a person acts on ShareCut Studio and how
the UI answers. It names one path for each kind of interaction, where that path
is declared, and the checklist a new interaction passes before it ships. It
governs `gui/web/` on every shell (desktop, tablet, phone) and every input
(pointer, touch, keyboard, assistive technology).

It sits under three documents and does not repeat them. The
[UI philosophy](ui-philosophy.md) states the trust requirements and wins on
conflict. The [communication philosophy](communication-philosophy.md) owns
voice, the Terminology table, control placement and the mobile checklist. The
[touch editor decisions](touch-editor-decisions.md) own the touch input grammar
and the visible-equivalents rule. Styling lives in
[design tokens](design-tokens.md) and
[`.agents/rules/gui-styling.md`](../.agents/rules/gui-styling.md).

Each rule below is a **requirement**. Where the code already does it, the rule
names the file. Where it does not, the rule names the gap under
[Shipped gaps](#shipped-gaps).

## The path of an intention

Every interaction travels the same path. A rule applies at each step.

```
input  →  target  →  command  →  mutation  →  feedback
```

1. **Input** is a key, a pointer press, a touch gesture, a menu item, a Commands and shortcuts
   row or a button. Input never changes the project. It resolves to a target
   or runs a command.
2. **Target** is what the command acts on. It comes from an explicit argument,
   then from the selection, then from focus. A command that needs a target and
   finds none is disabled with a reason. It never guesses and never runs
   silently.
3. **Command** is the one place an action is defined. Buttons, menu items,
   Commands and shortcuts rows, keys, gestures and status chips all call the same command.
4. **Mutation** goes through the document command path and History. One user
   gesture is one undoable step. While History previews an earlier point, every
   `mutates` command is disabled with one reason, and Undo and Redo wait for Go
   back to this or Return to now.
5. **Feedback** says what happened, in one channel, with Undo beside it when
   the step can be undone, and leaves with the surface that raised it.

## Registries

Each thing is declared once. A second map from the same key is a bug.

| Thing | Declared in | Locked by |
| --- | --- | --- |
| Command (`id`, `label`, `shortLabel`, `variants`, `category`, `when`, `paletteRunnable`, `breaksFollow`) | `gui/web/src/commands/catalog.ts` (`COMMANDS`), types in `commands/types.ts`, predicates in `commands/context.ts`, names read through `commands/labels.ts` | `commands/governance.test.ts`, `commands/labelParity.test.ts` |
| Shortcut | `gui/web/src/keymap/registry.ts` (`KEY_BINDINGS`, exported as `KEYMAP_COMMANDS`, and `SHARED_KEY_ORDER` for a key more than one row binds); the only window `keydown` listener is `keymap/listener.ts` | `commands/governance.test.ts` (second listener fails), `keymap/sharedKeys.test.ts`, `make cheatsheet-check` |
| Touch target chooser lift feedback | `timeline/TimelineChooser.tsx` owns the remaining open and focus state, `stages/edit/TargetChooser.tsx` owns the caption, and `announceStatus` speaks the hint once per open | `timeline/TimelineChooser.test.tsx`, `stages/edit/TargetChooser.test.tsx`, `e2e/touch-chooser.spec.ts` |
| Selecting on one surface reveals it on the other | `gui/web/src/utils/linkedReveal.ts` (placement), `state/linkedRevealRegistry.ts` (consumption), `state/handScrollRegistry.ts`, `state/selectionSlice.ts` (the request, written with the selection or the seek), `stage/edit/script/useLinkedReveal.ts`, `timeline/useTimelineFollow.ts` | `state/linkedRevealGovernance.test.ts`, `state/selectionGovernance.test.ts`, `state/linkedReveal.loop.test.tsx`, `e2e/linked-reveal.spec.ts` |
| Touch hit kind and gesture | `gui/web/src/timeline/inputContract.ts` (`HIT_KINDS`, `TOUCH_GESTURES`), routing in `timeline/hitRouting*.ts`, thresholds in `hooks/gestureConstants.ts` | `timeline/gestureGovernance.test.ts`, `inputContract.conformance.test.ts`, `inputContract.manifest.test.ts` |
| Automatic mute target (`applied-mute` hit kind, `appliedMute` selection, `AppliedMuteLayer`, `appliedMuteSections`) | `timeline/AppliedMuteLayer.tsx`, `edit/appliedMute.ts`, `stage/edit/appliedMuteSections.tsx`, `inspector/selectionSurface.tsx` | `timeline/AppliedMuteLayer.test.tsx`, `stage/edit/appliedMuteSections.test.tsx`, `e2e/applied-mute-restore.spec.ts` |
| Edit marker kind (join, pending and applied: type, label, mode options and the join label with its length). A new type adds its `EDIT_MARKERS` row (the `satisfies Record<EditMarkerKind, ...>` makes a missing row a type error) and a `--color-mark-<type>` token in each theme block, plus the CSS rule of each surface that draws it (`.sys-seam-diamond`; `.pending-overlay.<variant>`; `.applied-tick--<variant>`). These are hand-wired, so a missed one is caught by review: a new `EditType` member; for a pending type, its `PENDING_KIND_OF_TYPE` entry (without it the type draws as a cut); for a join type, `joinKind`; for an applied tick, `appliedKind` | `gui/web/src/utils/editMarkerRegistry.ts` (`EDIT_MARKERS`) | `utils/editMarkerRegistry.test.ts`, `edit/joinRender.test.ts` |
| Selection kind and its surface | `gui/web/src/inspector/selectionSurface.tsx` (`SelectionKind`, `SELECTION_SURFACES` with `body`, `screens`, `related` and `more`) | `selectionSurface` tests, `stage/edit/useInspectorOpen.test.tsx` |
| Capability (GUI, command, keys, touch, MCP, CLI, skill) | `contracts/capabilities.manifest.json` | `make generated-check`, `commands/manifestSurfaces.test.ts` |
| Term | `docs/communication-philosophy.md` § Terminology | review (advisory docs-sync row `user-facing-copy-and-controls`) |
| Job result feedback | `state/uiSlice.ts` owns unidentified start tokens and one tagged feedback record per real ID. `runAnnouncedJob` binds and hands off owned outcomes; an owner with `surface: "toast"` (Edit's Export) keeps the chip quiet and toasts its failure and cancel. One shell transaction observes, publishes and consumes feedback. | `state/runAnnouncedJob.test.ts`, `hooks/useJobStatusAnnouncement.test.tsx`, `stage/hosts/DeliverHostAnnouncements.test.tsx` |
| Correction report disclosure | `panels/CorrectionReport.tsx` owns native Show/Hide/Retry buttons scoped to the selected History step. Retry is a read, never a repeated correction. | `panels/CorrectionReport.test.tsx`, `panels/HistoryPanel.test.tsx` |
| Settings move recovery | Settings opens the confirmed destination through the same navigation for automatic opening and the native Open episode button. | `settings/SettingsSheet.test.tsx`, `e2e/settings-move.spec.ts` |
| Deliver outputs rail & list-to-page | One roving `nav` of row controls (`system/StatusList` with `roving`, `system/useRovingRows.ts`): ↑ ↓ Home End move, Enter, Space or → opens the output's bench and focuses its h2, ← or Esc on wide returns to the row. On phone, `@container dv-stage < 50rem`, or `data-frame-short`, Deliver switches to list-to-page (`DeliverListToPage.tsx`) with a top back bar (`‹ Deliver`, `‹ Show notes and feed`, or `‹ Edit`), browser Back (`useShellHistory.ts` with `4.8a` overlay-first dismissal and orphan marker cleanup), active Deliver tab return-to-list, and a bottom `.dv-dock` (collapsing to `2.75rem` when short). A row's verb is a sibling button; Export and Cancel export live only in the rail foot or `.dv-dock`. | `stages/deliver/DeliverWide.test.tsx`, `stages/deliver/DeliverListToPage.test.tsx`, `stage/frame/useShellHistory.test.ts`, `e2e/deliver-rail.spec.ts`, `e2e/deliver-list-to-page.spec.ts` |
| Deliver editable DAW session | The host expands Editable DAW session on the Episode file bench (in place on a phone), chooses a format in the labeled native select, then activates Export DAW session. Each package uses the shared Download or Reveal row. | `e2e/deliver-daw.spec.ts` |
| Deliver Part export | The Episode file Range and name drive the Export button (the rail foot, or the phone dock). A conflict uses the shared confirmation with Keep focused. Replace retries the same submission once. | `e2e/deliver-export-phone.spec.ts` |
| Deliver loudness | Episode file uses the shared toggle buttons and the host export provider holds the next choice. Export snapshots it. Feed repair always uses Project default. | `stage/hosts/DeliverHostLoudness.test.tsx` |
| Token (color, space, type, z role) | `gui/web/src/styles/theme/`, `deploy/brand/brand-tokens.css` | Stylelint, `tests/test_css_policy.py` |

## Selection

1. **One store.** The selection is one value with one `kind` and one `id` set.
   Track focus, clip focus and range are views over it, not sibling stores.
2. **One kind per target.** A tapped word is one kind. Extending it to a range
   changes the kind once. Two kinds for one target means two inspectors, two
   sheets for the same thing.
3. **One table.** `SELECTION_SURFACES` is the only map from kind to inspector
   body and sheet screens. Phone and tablet read the same `screens`; a kind that opens
   on tablet opens the same way on phone.
4. **Selection survives mode and shell changes.** Switching Timeline to Text or
   rotating the device keeps the selection. Only an explicit clear or a new
   selection replaces it.
5. **Selection is visible.** Every selected target shows its state on the
   canvas and names itself in the inspector header or sheet title using the
   Terminology table word.
6. **Completed review releases its target.** A completed single-edit Approve or
   Reject clears its captured selection when the reply reports an affected edit,
   even if document adoption follows later. It also clears when the target is
   already absent. Queued work and a zero-effect reply with the target still
   present keep selection. A newer selection or document lifetime is untouched.
7. **A selection that scrolls away keeps its bar.** The floating Action bar
   answers to bounds math, not to an observer: the anchor's rect against its
   scroller (the timeline less its sticky track headers and ruler; the Script
   pane for a word), clipped to the visual viewport (`useSelectionAnchor` builds that box, `ui/anchorPin.ts`
   `pinOf` does the bounds math). The pinned bar also stays right of the sticky track headers. Any overlap
   keeps the bar attached beside the visible part. The measured short-frame fallback in [GUI mobile](gui-mobile.md#decision-track-actions-move-to-tools-only-when-a-folded-timeline-cannot-fit-the-floating-row) puts only track-selection actions in Tools when the floating row cannot fit, preserving the selection anchor and the direct Player and Snap controls. The More command follows the action surface. Once the anchor is wholly
   out, the bar for a clip, range, pending edit or other timeline
   anchor stays on screen at the nearest edge (`sys-actions--pinned`)
   with its verbs, and gains **Show edit** (a pending edit) or **Show
   selection** (every other anchored kind) before Clear. The control runs the
   command `view.revealSelection` (Commands and shortcuts, no key; it changes no project, so MCP and CLI
   have no twin; on the phone it seeks the playhead): on desktop and tablet it scrolls both axes instantly
   (`commands/timelineReveal.ts` `revealAnchor`), asks the Timeline and the Script to reveal the selection even within 600 ms of a scroll of your own (a forced linked reveal, which also unpins both surfaces while playing), and never moves the playhead,
   the selection or focus; on the phone, where the view scrubs the fixed
   playhead, it seeks to the selection's start like Seek to start, and still
   leaves the selection and focus alone. A bar for selected Script words is
   placed by `stage/edit/scriptBarPlacement.ts` instead, and the rest of this
   rule's pinned bar (Show control, announcement) applies to it unchanged:
   it hangs below the whole selection (its last line and end handle), so the line of words above
   stays clickable, with its left edge held where it first appeared for as long as the selection
   grows, so it only steps down a line at a time. When the last visible line has no room below, it flips above the
   selection; when neither side has room it takes the edge of the Script on the far side of the selection (the same side
   it was on while that still clears), rather than leave for the dock while the selection is in view; when no edge clears
   the selection, or the selection has scrolled out of the Script, it docks in the
   row of the Timeline view corner (beside the corner, above it when the row is too narrow, right of the track headers where it fits),
   and at the foot of the Script body only where no corner is drawn. It never covers the Script header or
   its buttons, the selected words, either selection knob (with the hit area around it), the touch hint or the Timeline
   corner's controls. A dock too wide for the room left of the selection is narrowed to that room, and the verbs that no
   longer fit fold into More (from the end, with Split ranked above Hear, Comment, Fix text and Record over, so Split folds last of them and can still fold when Show selection takes the room; Cut always stays, then Inspect where it fits), instead of scrolling out of reach, and they come back as soon as the room does, so the verbs shown depend on the room, not on how you scrolled. A focused verb that folds hands its focus to More, a disabled verb's reason stays linked from More while it is folded, and the bar never leaves the band between the app header and the Player, so it never covers the stage switcher, Undo, Redo, Tools or Play; once the fold is exhausted the Show selection button drops its label and keeps its name as a tooltip and for assistive tech; a More menu taller than its room ends on a half-visible row (one that fits is not cut), never taller than the room and never over its own More button, so it reads as scrollable. Where the Script body is a single line, as on a phone held sideways, the bar hangs above the Script header, over the Timeline, at every scroll position (also once the word has scrolled partly under the header), clear of the header, the word and the hint; only if even that is off screen does it keep off the word and cover the header. Floating where the bar fits, docked where it cannot: when a viewport folds into a short frame (`data-frame-short`), the app header and collapsed Player compress to a single `--touch-fixed` (`44 px`) row, all stages fold into the Stage menu, the Script sub-header (`Find`, `Unsure`, `Show cut text`, `Follow`, `headerAction`, and find bar) scrolls at the top of the Script body instead of pinning above it, and stacked Edit lanes keep their existing floor where the Script retains its 8rem floor; when there is less room, the lane floor gives way to that Script floor, or to an equal share when the body is shorter than twice the Script floor. Where a short touch screen shrinks its lanes to show every track whole (#4947), the stacked Script pane is not drawn; Script focus, T, the Script toggle, Find, Fix text and Review's Open in Edit on a word open it. When the band between the app header and the Player is shorter than six times the text size (or twelve times in a short frame, such as a phone held sideways at 200% text or a short tablet at 200%), and a Script word selection exists, the bar takes its dock form along the foot of that band instead of floating (with nothing selected, or a clip or range selected, nothing changes), as one compact row with the grip beside the verbs, icon-only verbs that keep their names as tooltips and accessible names, and nothing drawn outside the row, with Cut and Clear always shown, Show selection (while the selection is out of view, with its name as a tooltip), Inspect, and the other verbs folding into More only when the width runs out; the row is never under the 44 px touch target, even where the band is shorter than the row, and the panes above it give up its height; it is chosen from the measured band alone, with half a text size of hysteresis, so it does not flip while you scroll. While a selection knob is held it is hidden, and it is placed once on release. The docked bar
   carries Show selection whenever the selection's first word is out of view, which includes a long selection whose later words are still shown. While the touch hint "Drag the handles to adjust" is up, the bar starts
   below it (above it where the hint hangs above the selection), so the hint stays readable and its Dismiss reachable. The
   floating bar shows it only while pinned and drops it when the anchor is
   back; the phone dock, which has no pin state, shows it (labelled "Show", named in full) whenever the anchor is
   drawn and Clear or Close sits beside it, folding verbs into More as the width needs. Reaching the
   pinned state announces "<label> to return to it" once, politely. The
   Inspector card still hides while its anchor is away and coexists with the
   pinned bar.
8. **Selecting on one surface reveals it on the other.** No zoom changes.
   A selection or a seek is written with a required tag naming the surfaces
   that already show it (`null` means no reveal), and each other drawn surface
   places it once with one rule (`utils/linkedReveal.ts`): stay put when
   visible, slide in when near, centre when far, start at the edge when too
   long. A linked reveal never changes a pin; Show selection, the explicit
   command, unpins both surfaces while playing. The request is dropped, not
   deferred, for a scroll of your own in the last 600 ms, for a pinned surface
   while playing and while following a person; Show selection ignores the
   scroll. While paused, a request the playhead has since left (playback or a
   seek it did not make) is retired, so a surface drawn later never pulls back
   to it. When the selection has no place on a surface, that surface shows
   where the same click moved the playhead (a clip click makes no seek, so the
   Script stays put). Undo and agent selections reveal both surfaces.

Shipped: `state/selectionSlice.ts` is the only writer of `selection`, and
`state/selection.ts` derives the clip and track sets from it. `selectionSurface.tsx`
is the one table for phone, tablet and desktop (#1792).
A single selected point word in the Edit Script highlights its audible slice
when the recording has one placement on its original speaker's Timeline lane.
The highlight leaves range-action targeting unchanged.
The Script keeps an open Fix text field when the shell remounts (a held pin, per project), so rotating across the phone and tablet shells keeps the word and its field (#1870). A blur saves the correction and leaves focus on the destination the user chose. Enter and Escape return focus to the edited word while the field still owns focus. Tab advances focus and selection to the next unsure word only when it saves a change; unchanged Tab keeps the existing close-to-current-word behavior. `ScriptHost.fix.test.tsx` covers these focus rules.
In a word's Inspector body, the correction fields and Apply precede the
secondary word controls and metadata. The full word remains the accessible
heading even when its visible title is shortened to one line. The range's verbs live on the Action bar (floating beside the selection on desktop and tablet, docked above the Player on a phone); a verb with options (`BarItem.split`) gets a chevron that opens an anchored popover on desktop and tablet, and on the phone dock a More row that opens the same options in a content-height sheet; the Range fields keep In and Out and the word handles, first.
Reordering these sections preserves their component identity and local drafts
(`#2163`, `stage/edit/selectionSurface.test.tsx`).
The span and tracks typed for a range not yet formed live in `rangeDraft`; it is
draft UI state, not a selection, and `commitRange` turns it into one.
`utils/pendingReviewPass.ts` owns single-review completion for the Action bar
verbs (`commands/editVerbs.ts`), the Inspector's review body and the review
queue. `timeline/PendingEditOverlay.test.tsx` covers the overlay's handle drag
and floating label; delayed document adoption and reply-head Undo are covered in
`commands/editVerbs.test.ts` and `stage/edit/PendingEditBody.test.tsx`.
`commands/pendingAccept.ts` is the one executor for the accept verb on every
surface (Action bar, Edit Sheet, Backspace), and `pendingAcceptRoute` in
`commands/pendingDecision.ts` picks its route. A leave suggestion applies its
own action (a dismissal, one Undo, no audio cut) and is never sent to
ApproveEdits, split and exact range included. `commands/pendingAccept.test.ts`,
`commands/pendingDecision.test.ts` and `e2e/pending-leave-action-bar.spec.ts`
cover the route. The Review stage's Decision card says **Leave** for the same
suggestion, and its decided queue row and Undo read **Left alone** (`itemVerbLabel` in `review/reviewQueueModel.ts`, a label only: the
queue still decides it through `rejectEdits`, which keeps the audio).

## Targets

1. `resolveTrackId` in `commands/targets.ts` is the pattern: explicit argument,
   then the selected clip's or track's, then the first targeted track, and only
   when nothing is selected and the keyboard moved focus to a header or lane
   row, that row's track, then nothing.
2. A command whose `when` is false renders disabled with a `disabledReason`
   that says what to select or open. `Button`, `ToggleButton` and
   `CommandButton` have no native `disabled` (#1444). A control that cannot
   say why it is off does not ship.
3. A target picked by touch is **armed** first (the long press), then acted on. The one exception is a selected clip's Trim start or Trim end strip, which a quick drag trims at once (`quickDrag` in `timeline/inputContract.ts`).
   The armed state is announced (`timeline/touchGrammar.ts` `announceArmed`)
   and cleared when the gesture ends or the surface changes. When overlapping
   targets open the chooser, a lift without a pick leaves it open with the
   caption "Tap an item, or tap away", announced once. Before any chip is under
   the finger the caption counts the targets, and the selected target's chip
   carries a check badge. An active chip takes
   the caption; keyboard focus movement retires the hint for that open. If
   more than five hits overlap, More and Back reach every ranked hit in the
   fan after the opening finger lifts, without committing a pick. Tap away
   or Escape cancels without a selection change.
4. Mouse acts on press. That is the current desktop grammar and a decision in
   `docs/touch-editor-decisions.md` must say so before any change to it.

## Actions and menus

1. **A visible action is a command.** `CommandButton` and `CommandMenuItem`
   take a command id. A plain `Button` with an inline handler is for local UI
   state only (open, close, expand) and never for a project change.
2. **One menu primitive.** `ui/Menu` with `MenuItem` and `MenuSection` is the
   menu primitive; the two hand-built menus left are listed under Shipped
   gaps. It lives in the top layer (`ui/topLayerFloor.ts`),
   supports arrow keys, Home and End (`ui/useMenuKeyboard.ts`), closes on
   choose and on Escape, and returns focus to its anchor. A one-of-many
   choice passes `checked` to `MenuItem`, which makes it a `menuitemradio` with
   `aria-checked` (the Session target chip's menu); a plain action leaves it out.
   Its root has `tabindex=-1`: direct focus moves to the first menuitem, or the
   first focusable child when no menuitem exists. An empty root can hold direct
   programmatic focus without adding a sequential Tab stop. Blank primary or
   secondary presses blur the focused child through the existing dismissal
   path; child blur callbacks run before closing. Padding in an empty menu stays
   open.
3. **Context menus come from one descriptor.** The create menu a long press
   opens on touch and the context menu a right click opens on desktop render
   the same descriptor. A touch gesture that opens a menu has a right-click
   twin, and both have a keyboard route (Menu key or Shift+F10, the `create.menu`
   command: over the focused target, else at the playhead on the selected
   track).
4. **Menu items name the command.** The item label is `CommandDef.label` and
   the item shows the shortcut from the keymap outside the phone shell. Phone
   menus hide the visible keyboard hint while keeping the shortcut available
   to keyboard users. A disabled item carries its reason the same way a button
   does. The Commands and shortcuts and range command read the same availability for a
   selected range. On a published copy, **Play range** tells the guest to ask
   the host for a live link and stays unavailable on that copy.
5. **Menus hold choices, not state.** A menu does not host inputs or
   long-lived toggles. Those are a sheet or a panel.

### Decision: Disabled Undo and Redo say why

<!-- decision
id: D-disabled-undo-redo-explain
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6150
- Owner: "What's the best UX?"
enforced-by:
- gui/web/src/system/HistoryButtons.test.tsx::keeps an unavailable Undo and Redo focusable, described by their reason, and inert
-->

Disabled Undo and Redo stay focusable, so keyboard and touch users can learn
why they are off.

## Dialogs, sheets and confirms

There are three overlay primitives.

| Primitive | Use | Desktop | Phone and tablet |
| --- | --- | --- | --- |
| `Menu` | Transient choice | Anchored popover in the top layer | Same, with the touch item height |
| `Dialog` | A task with inputs and a primary action | Centered modal | Bottom sheet with the primary pinned above the home bar |
| `InlineConfirm` | A destructive step that cannot be taken back, confirmed beside its control | In place, Keep first, danger last | Same |

1. **One at a time.** A sheet closes before another opens. Stacking is a bug.
   `askConfirm` (`feedback/ask.ts`) renders through `Dialog`, so
   it obeys the same rule.
2. **Sheets have three zones** on phone: a header with the title and Close, a
   scrolling body, and a footer with the primary and secondary actions
   ([`docs/gui-mobile.md` § Selection sheet: inspector and Action bar](gui-mobile.md#selection-sheet-inspector-and-action-bar)).
   Doing controls never sit in the top zone. A pushed step's Back is
   navigation, not doing: it sits before the title (`Dialog` `headerStart`,
   the Help sheet's report step). On a drawer at large text, when half and full
   are the same height, the buttons, slider and swipe share one upper stop.
3. **One gate for shortcuts.** `overlayOpen()` in `ui/modalGate.ts` is the
   only predicate. While a menu is open the keymap runs nothing; while a
   dialog is open it runs only the handoff list the dialog declared with
   `modalGate` (`shortcuts`), and Escape belongs to the overlay. The listener
   does not keep its own list of dialogs.
4. **Dismissal is the same everywhere.** Escape, the Close button and a tap on
   the scrim all cancel. A consent dialog answered with a button keeps its scrim
   still (`Dialog scrimDismisses={false}`): the Join sheet declines from Not now,
   Close and Escape only. Focus returns to the control that opened the overlay. A menu row that opens an overlay closes its menu first, so focus returns to the menu's button: the row itself is gone.
   Closing Settings clears that opening’s Move refusal. A confirmed destination stays available, and Open episode takes focus on reopening.
   Closing a selection Inspector leaves layout intent unchanged. Current intent
   and viewport determine whether editor panels return or remain stowed.
   Five exits sound alike and differ in what they drop:

   | Control | Drops | Keeps |
   | --- | --- | --- |
   | Clear selection (Action bar, Esc after the Inspector) | The selection, the armed range, and the Inspector with them | Saved corrections and edits |
   | Clear selection (Script header, words selected; the Inspector dock while the phone sheet hides that header) | The selected words | An armed range draft, saved corrections and edits |
   | Close (Inspector header, or the dock at the dock detent) | The Inspector panel | The selection |
   | Cancel fix (Fix text field, Esc) | The typed draft | The words, still selected |
   | Leaving the Fix text field | Nothing: it saves the draft | The selection |
5. **Inspect reveals its Timeline selection.** On desktop and tablet, opening
   the Inspector scrolls a Timeline anchor that is out of view horizontally
   back into view and moves focus into the Inspector. The playhead stays in
   place. Panning the anchor away later hides the card until the anchor
   returns.
6. **One confirm primitive each.** `askConfirm` is the confirm dialog and
   `InlineConfirm` the in-place confirm; the one confirm-shaped dialog that
   is not `askConfirm` is listed under Shipped gaps. Split cuts at once
   on every shell, with Undo on the toast. A dialog anchored beside its
   control (the join editor) passes `anchor`; it is non-modal, in the top
   layer, and closes when a modal opens.
7. **Confirms say the consequence.** The primary names the outcome ("Remove
   track"), the secondary is "Keep", and the body names what is lost. A
   `window.confirm` fails lint (`no-alert`). When the action can also do
   one related thing, `askConfirmWithOption` adds one unticked checkbox with its
   consequence under it (removing a person from a recording room).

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

A sheet or Inspector that saves as you go closes with Done, a confirm offers
Cancel and a verb, X appears only where nothing is edited, and a more
descriptive label wins. Studio does not yet follow this everywhere: the
full-screen Inspector says Done, while other sheets still show Close.

## Feedback

1. **One channel.** `announceStatus` (`state/uiSlice.ts`) owns ordinary
   feedback. Job result batches use the same private feedback writer. It renders the toast
   (`feedback/FeedbackToast.tsx`) and speaks through the one shell live
   region (`ui/StatusLiveRegion.tsx`). A panel does not mount its own toast or
   its own `aria-live` region. The comment Undo toast and the Needs attention
   announcement speak through it too. Floating placement uses the card's horizontal
   footprint. Visible comment and guest-name fields that intersect it take
   protection priority when a clear position fits (`feedback/toastDock.ts`,
   #2199, #2221). When the resting spot reaches into such a field or the
   just-pressed control by less than the gap over the chrome, the card slides into
   that gap instead of moving away. The corner over the Edit timeline on tablet
   and desktop is protected too: the card rests above it. So are the
   trim handles and fade corners of a selected clip, on every frame, where a
   clear position fits. On phones the floors include the host Record room's dock
   (#4660) and the visible Edit actions with the Inspect grip above them. When
   the resting spot reaches into Deliver's pinned Export button, the card rests
   above the button if that spot covers neither the pressed control nor a field;
   where it would (Copy on the Listen link at 200% text), the card covers Export
   until it clears or is dismissed. If no
   clear position fits, the fallback can cover a control. Visible inline refusal and error rows (`[data-row="refused"]`, `[data-row="error"]`) inside the inspector card keep the same protection priority as fields. A floating phone toast
   covering a Sheet's scrolling tail (including the phone Inspector sheet `.sys-inspector--phone .sys-inspector-scroll`) adds temporary scroll clearance only when
   a whole touch row and gap remain above it, so its last action can scroll
   clear. No extra space remains after dismissal. See
   [Feedback toast](gui-mobile.md#feedback-toast) for the measured
   320x300 limit and the Dismiss or resize workaround. The toast region is
   appended to the page body after the app, outside the tree a dialog makes
   inert. Anchored Help speaks reference/issue-link copy and Reports action
   results through the shell. Modal Help uses its existing step announcement
   while the shell is inert. Both show the result and receipt actions outside
   the ZIP summary's live region. Deleting a row in Help → Reports moves focus
   to the next row (or the empty-state action / Back button) so focus never
   drops to `document.body`. Offline queueing requires explicit opt-in via
   **Send when online** and never triggers automatically.
   The Invite dialog includes its own share Undo in its Tab cycle.
   Escape dismisses the newest message when focus is outside a field and there
   is no selection or followed person to end first (`feedback.dismiss`, last in
   the Escape order), and Escape with focus inside the card dismisses it and
   returns focus. `F8` (`feedback.focusToast`) jumps focus to the newest
   message's action (or to the card itself when it has none) so Escape returns
   focus afterwards, and when the newest message has an Undo action,
   Commands and shortcuts offers `Undo: <toast text>` (`feedback.undoToast`).
   Export (Deliver and in place) reserves result ownership before their start POST. Generic
   success waits only on the original potentially matching starts. Exact-ID
   binding replaces that generic candidate with an owned follow; only a verified
   result can then announce success for that ID.
   Released external successes keep their observed copy after chip movement.
   Fresh chip copy and ready outcomes share one live-region write. A receipt
   failure replaces progress for its own job, while unrelated copy survives.
   Only verified result fragments enter the success toast. A job's `summarizeResult` may add a toast action (Reveal, Download); the toast carries it only when exactly one verified outcome reaches it; results combined into one toast carry none. Receipt failures
   use the existing failure row while mounted and reach the shell live region
   even away from Deliver. Each distinct owned outcome is delivered even when its text matches
   the previous outcome. Resource changes do not replay an unchanged chip.
   Bound abort and follower failure keep the exact ID unverified until project
   reset. Spoken-history eviction cannot make that ID eligible for success.
2. **Undo rides with the result.** Every mutating command passes `undo` to
   `announceStatus`. The toast's Undo is the same History step the Undo button
   runs. A change History does not record (a comment resolve) passes `reverse`
   instead, and the toast's Undo runs it; its `run` answers `true`, `false`, or
   a string, the reason the change cannot be taken back, shown as the error.
   Stop sharing and End room set a deadline half a second before
   the server's restore window closes. When the toast's source heading belongs
   to the innermost modal dialog, the share Undo appears above its scrim. The
   dialog includes the toast buttons after its panel in the Tab cycle.
   `commands/undoToast.test.ts` walks every catalog command flagged `mutates`
   and fails on one with no proof.
3. **Status and error are two styles of one component.** An error names the
   failure and the next step. A status names what changed. They never share one
   look. `announceStatus` takes `tone: "error"`; the toast replaces an
   environment variable name, a path or an id in the message with the next
   step.
   `ui/Toast` takes an optional decorative `icon` before the message and an
   `undoLabel` when "Undo" alone is unclear ("Undo all" on a merged toast).
4. **Feedback belongs to its surface.** A message about a gesture, a selection
   or a panel clears when that gesture ends, that selection changes or that
   panel closes. A gesture's message passes `gesture: true`, and ending the
   gesture or changing the mode clears it. Only job progress and save state persist across modes, and
   they live in the status row. A stale segment insert is explained in its
   card. **Refresh preview** shows a new summary. **Insert** applies it. See [Insert segment](segments.md#studio).
   A live review link with unavailable shared audio shows one frame alert
   with Retry while playback is blocked. The automatic Role and Undo hints
   wait until that alert clears. The Role button still opens its explanation
   and closing it preserves the deferred hint. A transient audio failure uses
   the Player's error pill and Retry.
5. **Empty states carry the action.** `ui/EmptyState` shows what the area is
   for and the one control that fills it. It never tells the person to go
   somewhere else.
6. **A recovery action does the thing.** A button named "Inspect History"
   opens History on every shell.
7. **Internals stay out of copy.** No environment variable names, ids, file
   paths or stack text in a toast, banner or empty state. A truncated sentence
   is a bug.
8. **A toast clears itself.** It stays 6 seconds (10 with Undo) and waits
   while hovered, focused, or with Undo unable to act. Share Undo uses the
   server-backed deadline even while hovered, focused, or clipped. A card the browser
   reports as clipped waits at most 6 seconds more, so a short viewport or
   an expanded Safari toolbar never strands it. A ratio of 0.95 or more counts
   as fully shown.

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

A touch user sees each gesture hint once, at the moment of first need.
`utils/coachTip.ts` owns the copy (`COACH_TIPS`), the seen flag and the one slot;
`system/useCoachTip.ts` is how a surface raises its tip. The timeline's
`useTimelineHitRouting.tsx` hook owns the hold-to-choose tip and the routed
region's transient UI without adding a gesture listener.

| Tip | Raised by | Shown at |
| --- | --- | --- |
| Drag the edges to trim | the first touch that selects an editable clip | drawn on the screen and portaled to `main`, not inside the clip: at the selected clip's start, above it, else below it, else over it past the handle, held inside the lanes' visible window, clear of selected trim handles, reachable fade corners, the Edit corner and floating Selection actions (no clear spot: unshown for that tap, shown on the next) |
| Hold to choose between overlapping items | the first settled touch tap where the same resolver would open the chooser on a hold | beside the tap inside the visible lanes, clear of the tap point, selected trim handles, reachable fade corners, Edit corner and floating Selection actions; the tap still selects or opens its ordinary target (no clear spot: unshown, not spent) |
| Drag the handles to adjust | the first touch selection in the Script | beside the end grip, in the pane's text |
| Touch and hold a word to select it | the first time a phone Script has words and allows selection (never a view-only or comment-only link or a frozen review) | hung above the foot of the Script, clear of the dock; goes on the next press |
| Two-finger tap to undo | the first toast that offers history Undo, on the phone shell only | at the header's inline end, below the stage's control bar, so no header control or the surface switch is covered |
| Press 1 to 9 to change this shot's camera, or on touch Double-tap a shot to change its camera | the first press of a shot in the row of camera shots, outside a review | under the press, below the marker lane |
| Drag across a lane to select | the first press that arms the Select range toggle, on the tablet and desktop shells | over the toggle |

1. **Touch only, but for one.** `show()` does nothing unless the store's
   `pointerKind` is `coarse`. A mouse or pen sees only `KEY_TIP`, which teaches
   the keys of a camera shot and never shows on touch.
2. **One at a time.** The slot holds one tip and the instance that raised it. A
   raise while the slot is taken is dropped. The hold-to-choose, range and handles tips come
   again at the next qualifying event; the Undo tip is raised once per toast, so
   a refused raise waits for the next undoable toast. The handles tip frees the
   slot, unseen, when its selection clears without a press. The trim tip frees it,
   unseen, when its clip starts to move or no spot shows all of it. The Undo tip also
   waits while a guest's Role chip hint is up, since both sit at the header's
   edge.
3. **Dismissed by any action.** The next pointer press or key outside the bubble
   (a modifier or Tab on its own does not count) dismisses it, as does its close button and a press on its anchor. The hook
   listens in the capture phase so the press that raised the tip does not
   dismiss it.
4. **Never repeats, per browser.** The flag is `sharecut.coachTipSeen.<id>` in
   `localStorage`, not synced. Blocked storage costs a reload, never a repeat in
   the same session.
5. **Teaches only where the gesture works.** The Undo tip needs the phone shell
   and an editor, the same gate as `useTwoFingerTap`. It anchors to the header,
   never to the toast, so the toast dock can move without touching it.
6. **Within 15 rem.** Every tip caps at `min(15rem, 90vw)`, the Undo tip
   included. At large text the line wraps rather than overflow the frame.
7. **Covering no control or handle.** On a phone, arming the range toggle opens the
   docked Range sheet over the corner, so the range tip is not raised there and
   is not spent. The Undo tip covers no control (`e2e/coach-tips-real-app.spec.ts`).
   The trim tip is drawn on the screen, outside the clip, so no lane or the
   ruler hides it. The timeline tips avoid the actual selected trim strips,
   reachable fade corners (including nonzero fades on unselected clips), the
   floating Edit corner and the Selection actions bar, not just the clip's
   nominal start edge. They are re-placed on lane or obstacle resize, scrolling,
   window resize and placement-style changes of those controls. The trim tip
   can re-fit between its trim strips and fade corners if the first whole-tip
   placement would cover one; at large text it can also fit between the
   strips below the fade corners. A hold-to-choose cue can sit immediately
   below a reachable handle where its first below-tap spot would cover it.
   A tip can cover part of a neighbouring lane's clip, but never its selected
   trim handles or reachable fade corners. With no whole, clear spot the tip releases without spending
   its cue. The window still does not account for
   unrelated bottom sheets. Its close button hands
   focus back to the clip. The hold-to-choose tip shares the fixed timeline bubble
   and hands focus back to the tapped control on close, and so does a camera shot's. A press on the bubble
   stops there and never reaches the timeline.

The owner can still narrow the Undo tip to the first Cut by changing
`undoTipMoment`; toasts now carry a `kind`.

Back-to-back plain edits of one kind (cut, delete, split) fold into one toast.
A producer passes `kind` to `announceStatus`, and `mergedEdits` in
`state/uiSlice.ts` (called from `feedbackPatch`) folds the new edit into the
standing toast when both are status toasts of that kind, the new edit follows
the standing one in History, and neither carries an action, a gesture, a
`reopen` or a `reverse`. That includes a `1.5 s` lapse-merge window
(`LAPSE_MERGE_MS`) so a same-kind plain edit whose history head lands just
before the producer announces still folds into the standing toast (unless it
was already undone). The same entry never folds twice, and the 25th edit
(`MERGE_CAP`) is the last: the next one starts a new toast. A fresh toast id
restarts the Undo lifetime, and `FeedbackToast` labels the button `Undo all`; a
partial walk-back drops the merged toast instead of offering a stale
`Undo all`. The live region speaks the new edit's own message; the visible text
is the count.

### Decision: Toasts last about 6 seconds, or 10 with Undo

<!-- decision
id: D-toast-timing
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2279
- Owner asked for the common toast pattern: "Whatever the answer is, that is my answer"
enforced-by:
- gui/web/src/ui/Toast.test.tsx::lasts six seconds plain and ten with Undo
- gui/web/src/ui/Toast.test.tsx::holds on hover and resumes with the time that was left
- gui/web/src/ui/Toast.test.tsx::pauses the timer while focused and resumes after blur
-->

A toast lasts about 6 seconds, or 10 when it offers Undo, and the timer pauses
on hover or focus.

## Keyboard and touch equivalents

1. **Every command reachable by a gesture is reachable by a key or a visible
   control.** This is `D-touch-visible-equivalents`. The visible control is in
   the bottom zone on phone and tablet.
2. **Every key is in the keymap.** No component adds a `keydown` listener on
   `window` outside the modules `commands/governance.test.ts` allowlists
   (`ui/useMenuKeyboard.ts` is one). Component-local keys (arrow keys inside a
   menu, Escape inside a field) stay inside that component.
3. **Dispatch order is declared.** When two commands share a key, the keymap
   declares the order in `SHARED_KEY_ORDER` and the listener runs it; a new
   shared key fails `keymap/sharedKeys.test.ts` until it is placed. A comment
   is not a declaration.
4. **One touch grammar.** `HIT_KINDS` and `TOUCH_GESTURES` cover every
   draggable in `gui/web/src/`, not only the timeline. A surface that keeps a
   different gesture (splitter, reorder grip, fader, Listen
   scrub) is a line in `SURFACE_GESTURES` in
   `timeline/gestureGovernance.test.ts` naming the decision it keeps.
5. **Focus is visible and ordered.** Tab order follows reading order; the focus
   ring is never removed; Close and Escape return focus to the opener. An
   anchored dialog may opt into preserving an outside control's focus when
  that control dismisses it. The header's Stop following button returns focus
  to the followed person's visible avatar, or to the visible More people
  control when its list contains that person.
6. **Targets are 44 px** on coarse pointers. The dense-target exceptions are the
   ones `gui/web/e2e/touch-floor.spec.ts` names and no others.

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

1. **One label per command.** `CommandDef.label` is the visible name on the
   button, the menu item, Commands and shortcuts row and the manifest. A short form for a
   narrow control is `shortLabel` on the same `CommandDef`, declared once. A
   name a control takes when its state or target changes (Ignore turns into
   Restore) is a `variants` entry on the same `CommandDef`. `CommandButton` and
   `CommandMenuItem` render the label by default and the short form with
   `short`; chrome that is neither reads `commandLabel(id)`.
2. **The accessible name is the visible name.** `aria-label` only adds what the
   visible text omits (an icon-only button says the label; a toggle says its
   state).
3. **Nouns come from the Terminology table.** A new noun lands in
   `docs/communication-philosophy.md` § Terminology in the same PR.
4. **Status reads as a sentence, not a `Label: value` chip.** "Saved to
   project", not "Save: ok".

## Shells and placement

1. **One frame, one command set.** `StageFrame` renders the desktop, tablet and
   phone shells from the same stage hosts and exposes the same commands. A
   shell may hide a command behind a menu or a sheet; it never lacks a route
   to it. The Commands and shortcuts (`?` or `/`) reaches every command.
2. **Phone stages** are Record, Prepare, Edit, Review and Deliver, in the
   bottom tab bar. Edit switches between a Timeline and a Script surface; a
   tool or control that exists on one has a route on the other (the eye popover
   or the Project menu).
3. **Bottom zone for doing, top zone for context.** The Player bar, the tab bar,
   selection sheet and primary actions sit at the bottom on phone and tablet.
   Instructions for an armed gesture sit in the sheet, not in a card at the top.
4. **Icon-only controls are named.** Every icon-only control in the Edit corner
   and the Player bar has an accessible name and a tooltip, and its reason when
   it is unavailable. The touch long-press label peek (`useRailLabelPeek`,
   #1878) went with the tool rail. The long-press on Hear original opens the
   hear menu instead.
   A phone Editor's Undo and Redo appear together in the Player. Long-press or
   right-click the pair to open the existing History sheet. The Undo hint
   opens above the Player.
5. **Panel tabs are a tablist.** `role="tablist"`, `role="tab"`,
   `aria-selected`, arrow-key movement. The list has `tabindex=-1`, so direct focus adds no sequential Tab stop.
   Focusing or clicking its padding forwards focus to the selected enabled tab,
   or the first enabled tab if no selected enabled tab exists. Focus alone does not select or
   run a command; arrows still select, and Tab continues to the next control.
6. **The tablet Inspector leaves room for Timeline controls.** When it would
   cover the Timeline view group, the card moves beside it if there is room.
   Otherwise the card uses a clear area above or below the group if it can
   show its header and fields there. The floating Action bar leaves the group
   clear at the nearest position beside it, above it or below it, and the card
   keeps clear of the bar. Where the card's minimum height would reach the bar,
   it slides beside the bar, or else shortens to the room above or below it
   (at least half its minimum height). For an automatic reduction the join band
   picks in view are cleared the same way, and where no position clears them
   the Inspector takes the screen so they stay reachable. Where no position
   clears everything else, the normal placement stands and the bar or the card
   may cover what it would otherwise clear.

## Where primitives and tokens live

| Need | Use | Not |
| --- | --- | --- |
| A button that runs a command | `ui/CommandButton` | `<button onClick={() => store.set…}>` |
| A toggle with state | `ui/ToggleButton` with `aria-pressed` | two buttons |
| A menu | `ui/Menu`, `ui/MenuItem`, `ui/MenuSection`, `ui/CommandMenuItem` | a `<div role="menu">` |
| A dialog or sheet | `ui/Dialog` (sheet on phone and tablet) | `ui/BottomSheet` directly, a custom popover |
| A destructive confirm | `ui/InlineConfirm` | `askConfirm` for an in-place choice, `window.confirm` |
| A question with text input | `ui/Field` in a `ui/Dialog`, or a popover on its surface (Home's Open other…) | a bespoke dialog |
| A disabled control | `disabledReason` | `disabled` |
| A form field | `ui/Field`, `ui/FieldRow`, `ui/InlineError` | a bare `<input>` with a sibling `<span>` |
| Feedback | `announceStatus` with `undo` or `reverse` | `ui/Toast` in a panel, a local `role="status"`, a second `StatusLiveRegion` |
| An empty area | `ui/EmptyState` with its `action` | a paragraph |
| A drag | a hit kind in `timeline/inputContract.ts` and `useLongPress` | an ad-hoc `pointerdown` handler |
| A color, space, size or z value | `var(--…)` from `styles/theme/` | a literal |

### Marker lane gestures

`system/MarkerLane` owns a marker's press through its actual rendered hit button. `timeline/MarkerLaneHost` supplies authoritative source times separately from preview geometry. Pointer input and held arrows cancel if the source span, duration, zoom, window start or editability changes. An identical source refresh and the host's own preview preserve the gesture. Arrow release and ordinary keyboard blur commit once. A held pointer drag cancels when its marker loses focus. Escape, invalidation and unmount cancel. Keyboard movement uses the same whole-span bounds as pointer movement and reverses immediately at a boundary.

Inline chapter naming executes `edit.addChapter` with `{ atTime, title }`. Menu and playhead additions keep the generated title when `title` is absent. Invalid explicit names produce no pending flag, visibility change or request. One command owns pending state, undo feedback and project-lifetime checks. Markers visibility also controls clipping rendering and reserved row height; comments remain independent.

| Marker contract | Owner | Enforcement |
| --- | --- | --- |
| Captured gesture source, bounded movement and cancellation | `system/MarkerLane.tsx`, `timeline/MarkerLaneHost.tsx` | `system/MarkerLane.test.tsx`, `timeline/MarkerLaneRegression.test.tsx` |
| Shared named and generated chapter addition | `commands/chapters.ts` | `commands/addChapter.test.ts`, `timeline/MarkerLaneRegression.test.tsx` |
| Rendered marker hit ownership | `timeline/MarkerLaneHost.tsx` | `timeline/inputContract.conformance.test.ts` |

## Checklist

A new interaction, or a change to one, passes every line. A line that does
not apply is answered "n/a" with the reason in the PR.

- [ ] It is a `CommandDef` in `commands/catalog.ts` with `label`, `category`
      and a typed `when`.
- [ ] Its label is the one visible name on every surface; a `shortLabel` is
      declared on the same entry if a narrow control needs one.
- [ ] It has a keymap entry, or the PR says why it has none.
- [ ] It has a touch gesture in `inputContract.ts`, or the PR says why it has
      none. A gesture has a visible equivalent in the bottom zone.
- [ ] If it selects, the kind is in `SelectionKind` and `SELECTION_SURFACES`,
      and Related derives from that row.
- [ ] If it needs a target, it resolves target → selection → focus and is
      disabled with a reason otherwise.
- [ ] If it opens an overlay, it uses `Menu`, `Dialog` or `InlineConfirm`;
      use one overlay at a time. Follow the shell's placement rule. On tablet,
      the Inspector card and the floating Action bar leave the Timeline view
      controls clear when both fit, and the card leaves the bar clear.
- [ ] If it opens a menu on touch, the same descriptor opens on right click
      and on the keyboard.
- [ ] If it mutates, it goes through the document command path and
      `announceStatus` with `undo`.
- [ ] A touch chooser that remains open after a lift names its next action
      without implying a picked item, speaks it once, and retains tap-away
      and keyboard cancellation. More and Back expose every ranked hit by
      touch and keyboard without picking a hidden or newly exposed target.
- [ ] Its feedback clears with its surface. Its error copy names the next
      step and contains no internals.
- [ ] A caller-owned job result reserves ownership before start, binds only the
      returned ID, and cannot announce generic success before verification,
      including after abort, follower failure and spoken-history rollover.
- [ ] A job batch retains fresh chip copy and unrelated ready outcomes, replaces
      same-job progress with receipt failure, and toasts only verified results.
- [ ] Its controls meet 44 px on coarse pointers or are a named dense-target
      exception.
- [ ] It has a manifest row with every GUI surface it appears on.
- [ ] A new noun is in the Terminology table; a new gesture is in
      `commands/gestures.ts` (the Commands and shortcuts dialog's Gestures rows read it).
- [ ] Marker gestures cover pending refusal, source changes before threshold, held-arrow cancellation, identical-source continuity, exact hidden-comment selection and isolated 44 px horizontal targets in the 24 px row.
- [ ] Tests lock the command, the key, the gesture, the surface row and the
      feedback. For UI under `gui/web/`, Vitest with axe; for shells and
      overlays, Playwright in `gui/web/e2e/`.

Settings **Open episode** is local navigation to the confirmed destination. It uses native pointer and keyboard activation and shares the automatic opening path. It needs no command, shortcut, gesture or Undo.

Episode file's Loudness buttons set local export intent. They use native
keyboard and touch activation and have no dedicated command, gesture or undo
step. The existing Export command starts the job, and the existing job
announcement carries the verified publication. The named file actions belong
to the receipt and are available only after the current listing resolves all
its IDs.

## Enforcement

Locked by a test or a check today:

- Every Locked by cell in the [Registries](#registries) table.
- Shared buttons disable only with a reason (`ui/Button.test.tsx`,
  `ui/disabledReason.tsx`); `useDisabledReasonNote` there adds the visible
  note and `aria-describedby` where touch has no hover. A control reached by
  key or touch uses `aria-disabled`, stays focusable and refuses activation
  (`stages/edit/FindBar.test.tsx`,
  `tracks/TrackPlaybackMeter.test.tsx`, `system/Seam.test.tsx`).
- One label per command: the written name on every `CommandButton` and
  `CommandMenuItem`, Commands and shortcuts rows and the manifest equal the catalog entry
  (`commands/labelParity.test.ts`).
- The manifest `gui` column lists every surface that renders a command, and
  each row's `gates` equal the catalog `when`
  (`commands/manifestSurfaces.test.ts`).
- Keymap order per shared key (`keymap/sharedKeys.test.ts`, and the Backspace
  and M cases in `keymap/listener.test.tsx`). With only a caret in the Script,
  the focused pane takes Backspace before the window keymap and cuts the word
  before it (`system/ScriptPane.test.tsx`,
  `stage/edit/script/ScriptHost.caret.test.tsx`).
- Every file outside `timeline/` that owns a pointer press, touch, slider or
  drag handle is a declared surface with its decision
  (`timeline/gestureGovernance.test.ts`).
- A `.tsx` control reaches a follow-breaking setter (`setActiveTab`,
  `setMobileMode`, `setMoreDestination`, `setPlayheadSec`,
  `applyAnchoredZoom`, `fitToWindow`) through `execute`, not the store
  (`commands/controlSetters.test.ts`).
- A `Dialog` leaves the sheet only with an inline `anchor.reason`
  (`ui/dialogSheet.test.ts`).
- `no-alert` (oxlint), axe in Vitest and Playwright, the 44 px sweep
  (`gui/web/e2e/touch-floor.spec.ts`), overlay reachability
  (`gui/web/e2e/overlayReachability.ts`).

Review checks the rest: one live region, feedback
lifetime, menu descriptors shared between touch and right click, tablet and
phone reading the same `screens`. Each of those becomes a test as the
matching phase of the UI consistency epic lands.

### Enforcement tests

Each new check passes on today's tree and was mutated to prove it fails. Run them with
`cd gui/web && npx vitest run src/commands/manifestSurfaces.test.ts src/keymap/sharedKeys.test.ts src/timeline/gestureGovernance.test.ts src/commands/controlSetters.test.ts src/ui/dialogSheet.test.ts`.
The setter scan reads `.tsx` controls only; hooks such as `useFixedPlayheadScroll` run the gesture and are out of its scope.

| Suite | Protects | Recurring cost |
| --- | --- | --- |
| `commands/manifestSurfaces.test.ts` | Every control that renders a command (a `CommandButton` or `CommandMenuItem` with a literal `commandId`, a literal `commandLabel`) has its surface in the manifest `gui` row, and `gates` equal the catalog `when`. | A new file that renders a command adds its surface ids to `FILE_SURFACES`, and a new surface id to the manifest row. |
| `keymap/sharedKeys.test.ts` | A key two rows can match runs them in `SHARED_KEY_ORDER`: Backspace tries the inspector track, then the clip; M mutes your mic while a room is open and otherwise mutes the selection. A focused Script word with only a caret takes Backspace first (`ScriptPane.onDeleteBefore`), and the key reaches this order only when the host declines it, as while playing. | A new row on a taken key, or a new shared key, adds one `SHARED_KEY_ORDER` entry with its reason. |
| `timeline/gestureGovernance.test.ts` (src scan) | A file outside `timeline/` that owns a pointer press, touch, slider or drag handle is a surface that keeps its own gesture, with the decision it keeps. | A new such file adds a `SURFACE_GESTURES` line, or its gesture goes through the router and `commands/gestures.ts`. |
| `commands/controlSetters.test.ts` | A `.tsx` control changes the tab, phone mode, More destination, playhead, zoom or fit through `execute`, so the follow break, gate and argument checks run. | A control needing a follow-breaking setter for a non-user action adds a waiver with its reason; a new follow-breaking setter adds one entry to `COMMAND_OWNED_SETTERS`. |
| `ui/dialogSheet.test.ts` | A `Dialog` that stays a panel instead of a sheet on phone and tablet writes `anchor.reason` as a literal at the call site. | Each anchored Dialog writes one sentence. |

## Shipped gaps

The 2026-10-19 audit measured these against the rules above. The UI
consistency epic tracks them.

| Rule | Shipped today |
| --- | --- |
| Opening after Settings Move | After a confirmed move, the old page shows the destination and Open episode instead of a busy state. It keeps edits on that page blocked until the episode opens. |
| Result ownership and coincident feedback | Export, in Deliver and in place, retains original start blockers, bind the returned ID, and keep bound unverified outcomes through abort or follower failure until reset. One shell transaction joins fresh chip copy and ready outcomes. Receipt failure is live-only; verified fragments alone enter the toast. Unclaimed outcomes keep their observed copy. |
| Menus: one primitive, context menus from one descriptor | `stages/edit/CreateMenu.tsx` (hosted by `timeline/TimelineCreateMenu.tsx`) and `stages/edit/TargetChooser.tsx` (hosted by `timeline/TimelineChooser.tsx`) hand-roll `role="menu"` (in the top layer). `CreateMenu` shares `Menu` / `TargetChooser` dismissal rules (guarded `!next` blur, non-menuitem `onMouseDown` focus preservation on its title, separators, and padding, `Tab` dismissal with focus restoration, and outside pointer press), and the menu now opens on right click and on the Menu key or Shift+F10 over a focused target (`hitRouting.ts` `openCreate`, #1793); marker buttons are focusable, while a keyboard user without a focused target reaches the create actions through Commands and shortcuts and keys. The touch chooser retains its open state on a lift with no pick and gives the next-action caption through the shared feedback channel (#4947 F10); the full single-primitive merge remains. |
| A selection that scrolls away keeps its bar | A multi-selected clip answers to the first of its clips that is drawn. The floating bar's Show control reveals the selection on the Timeline and the Script and has no key (the command is `view.revealSelection`, Commands and shortcuts only, by the `view.followPlayhead` precedent), and MCP and CLI have no twin because the command only moves the local view and, on the phone, seeks the local playhead. |
| Confirms: one primitive | The model download is a Model need row (`stages/prepare/ReadyList.tsx`, the Deliver Episode file section, the Review Queue's job slot, `JobModelBanner`), not an `askConfirm`; hand fixes are asked on the Re-transcribe row. |
| Confirms: model not downloaded | No modal. `ModelNeedRow` (`models/ModelNeedRow.tsx`) shows in place inside the job that needs the model: "Needs {what} · {size}" with **Get**, a progress bar with **Cancel**, a plain failure with **Try again**, and **Manage** for the Models sheet. It appears in the Review Queue's job slot (Find more), the Deliver Episode file section, and under the header for a job that failed for a model (`JobModelBanner`). `useModelResume` runs the stopped step again once, by itself, when the model lands; a model refused again after it landed fails the step instead of looping. In the Models sheet the same row is the 64 px list row. Focus moves to the row's Get when it appears on Deliver and stays on the row's control as Get gives way to Cancel. |
| Backspace with only a caret | The Script cuts the word before the caret (one undoable cut), on desktop and keyboard only. Touch has no Backspace; the visible equivalent is a long press on the word, then Cut in the dock. |
