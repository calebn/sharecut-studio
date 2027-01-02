# Touch editor decisions

The [touch input grammar](#decision-one-touch-input-grammar-for-timeline-editing)
(#1051) is the current rule for timeline touch interactions. The original #951
decision below records the touch affordance repair shipped in #958, retaining
the #878 interaction inventory in [editor-interactions.md](editor-interactions.md).
The [#961 follow-up](#responsive-inspector-follow-up-961) records the later
inspector scroll-owner repair. Physical mobile and assistive-technology
acceptance remains #960, and named-device profiling remains #879. The
[interaction system](interaction-system.md) places the touch grammar inside the
shared input path and lists surfaces that still keep their own gesture.

## Non-drag placement and panel sizing #1033

The Clip inspector provides a **Start** `ScrubField` and a **Track** toggle
row (`stage/edit/clipPlacementFields.tsx`, `edit/clipPlacement.ts`) as the
non-drag equivalent for moving the inspected clip via `computeClipMoves`,
stopping at session start. Exact placement bypasses drag magnets, commits on
release or Enter, and drops previews on Escape.

On desktop and tablet, `stage/edit/ScriptDivider.tsx` (`role="separator"`)
resizes the Script pane by drag, Arrow keys (Shift for 4 rem), Home/End, or
Enter/double-click reset, with no text buttons and no document History writes.
Real-device and human listening acceptance remains #1695; arbitrary exact
timestamp seek remains a separate precision gap.

## Decision: One touch input grammar for timeline editing

<!-- decision
id: D-touch-input-grammar
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1051 owner: "The input grammar is approved" and "Swipeable drawer approved"
- #1051 owner: "Envelopes for edit guests: default applied, pending owner override."
- 2026-10-06 owner, relayed by the coordinator: Editor links edit volume envelopes as the host does; Commenter and Viewer links cannot
- #1051 phone test, round 3: pinch also moved a clip edge, dense clusters were guesswork, and the inspector covered the timeline
- #1051 owner asked for one input framework "so the input language becomes familiar"
- #1337: the shown flat envelope line was a vertical target in the same grammar; the whole-track drag was removed with the legacy overlay (#2294 S7b W3b), and the line now only adds a point on a tap, with one-finger movement along its strip scrolling and a second finger cancelling a point's unsubmitted draft
- #1051 round 1: candidate A (fan-out chooser) chosen; the offset loupe and hold-to-zoom cannot separate targets at one time position
- #1051 round 4a phone test (2026-10-06): pinch never edits, collapse is remembered, hold-to-repeat and soft stops work
- #1051 round 4b fix (2026-10-07): the first 4b cut made the clip body a create-menu surface, so touch clip moves were lost; the coordinator restored them under the approved grammar, since a clip body drags in time
- #1051 owner phone test (2026-10-07): the crossfade grip "still drags at once, without a long press"
- #1181 round 8 live proof (2026-10-07): at 844x390 a long press in empty space opened the create menu under the finger, and lifting without moving saved Add chapter; a first finger on a chooser chip or the crossfade rail did not count toward a pinch
- #1181 round 9 live proof (2026-10-08): the create menu clipped its last item with no scroll at large text and a short screen, and could sit over the finger; the peek strip covered the rail's Undo, and a tap meant for it nudged a pending edit; the blade confirmation's Cut sat under the tab bar at 844x390; a finger on the drawer did not count toward the two-finger rule
- #1181 round 10 audit (2026-10-08): a held strip nudge saved when a second finger landed, and a long press near an unselected clip's ends opened the create menu instead of arming the clip
- #1051 owner phone test (2026-10-07, round 5): a long press past the last clip still started iOS text selection; the drawer "follows the finger but feels laggy", and the owner asked for a flick to open or close it
- 2026-10-07 owner, relayed by the coordinator: the grammar is the rule, so it is on by default and the touch chooser lab is retired
- 2026-12-16 owner (Caleb, best-UX decision relayed by the coordinator, #4947): on touch, a quick drag that starts on a selected clip's Trim start or Trim end strip trims at once; the hold still opens the precision jog pad, and a drag that starts anywhere else keeps its rule
enforced-by:
- gui/web/src/timeline/gestureGovernance.test.ts::keeps touch-specific handling in the router
- gui/web/src/timeline/gestureGovernance.test.ts::puts every pointerdown handler on an element the router can see
- gui/web/src/timeline/gestureGovernance.test.ts::routes arrow-key edits through the focused-handle commands
- gui/web/src/timeline/inputContract.conformance.test.ts::one finger moving never edits it
- gui/web/src/timeline/inputContract.conformance.test.ts::has a reachable touch path: an element that marks it owns the drag
- gui/web/src/timeline/inputContract.conformance.test.ts::starts no drag on a plain surface, where a long-press opens the create menu
- gui/web/src/timeline/ClipBlock.test.tsx::arms the body on a long press and moves the clip in time only
- gui/web/src/timeline/inputContract.manifest.test.ts::lists, for each command, exactly the touch gestures the grammar derives
- gui/web/src/timeline/inputContract.conformance.test.ts::drags on touch only once a long press arms it, selected or not, except a selected edge handle, which drags at once
- gui/web/src/timeline/hitRouting.test.ts::drags a selected trim strip at once from where it was pressed, with no precision hand-off
- gui/web/src/timeline/hitRouting.test.ts::scrolls from an unselected trim strip, a selected fade corner and a clip body
- gui/web/src/timeline/hitRouting.test.ts::scrolls from an unselected %s beside a selected trim strip
- gui/web/src/timeline/hitRouting.test.ts::taps the clip body for a tap on a selected strip's catch zone, and the strip for a tap on the strip
- gui/web/src/timeline/hitRouting.test.ts::holds a selected trim strip still arms it as before
- gui/web/src/timeline/hitRouting.grammar.test.ts::holds an armed drag at a soft boundary, then follows a push past it
- gui/web/src/timeline/hitRouting.grammar.test.ts::closes, with the selection put back, when a second finger lands
- gui/web/src/timeline/hitRouting.grammar.test.ts::picks nothing when the finger lifts without moving onto an item, whatever is under it
- gui/web/src/timeline/hitRouting.fingers.test.ts::cancels the armed target and puts the selection back, so the chip's lift saves nothing
- gui/web/src/timeline/createMenuMapping.test.ts::cuts at the held time with edit.bladeCut, never at the playhead with edit.split
- gui/web/src/stages/edit/createMenuLayout.test.ts::falls back to the viewport when the box is shorter than the menu, below the point rather than over it
- gui/web/src/stages/edit/createMenuLayout.test.ts::never covers the point, in any geometry that has a free side
- gui/web/src/stages/edit/createMenuLayout.test.ts::reads the content height plus the border, not a capped height
- gui/web/src/timeline/hitRouting.fingers.test.ts::counts as a first finger: a second finger's long press arms nothing and its lift saves nothing
- gui/web/e2e-compat/touch-grammar.spec.ts::the create menu reaches every item and stays off the finger at every text size and screen height
- gui/web/e2e-compat/touch-grammar.spec.ts::a create menu taller than 90% of the screen, with room beside the finger, is not cut to 90%
- gui/web/src/timeline/hitRouting.grammar.test.ts::arms from its body near an end whose trim and fade targets are click-through, as on an unselected clip
- gui/web/src/timeline/hitCandidates.test.ts::is still the one candidate when every target in reach is out of reach
- gui/web/e2e-compat/compact-history-persistence.spec.ts::Undo and Redo stay reachable in the App header with the Inspector sheet open
- gui/web/e2e-compat/touch-grammar.spec.ts::in a short viewport the create menu stays in view off the finger, and lifting without moving saves nothing
- gui/web/src/timeline/ClipBlock.test.tsx::stops a held arrow at a soft boundary with a bump and a note (#1115)
- gui/web/src/ui/BottomSheet.test.tsx::opens fully on a quick flick and lands a slow drag at the nearest detent
- gui/web/src/ui/BottomSheet.test.tsx::follows the finger by transform, a frame at a time, with no render
- gui/web/src/ui/drawerMotion.test.ts::sends a quick flick all the way, however short the drag
- tests/test_guest_document_gate.py::test_an_editor_edits_volume_envelopes_and_other_roles_cannot
- make generated-check
supersedes: D-sheet-no-drag
-->

The owner approved one touch input grammar for all timeline editing, with
portrait phone as the primary target:

- One finger moving scrolls and never edits.
- A tap selects; on a crowded spot the resolver picks the highest-ranked
  target.
- A long press arms a target, or opens the target chooser when targets crowd.
  Only an armed target drags, along its declared `HIT_KINDS` axes.
- **Quick-drag exception (2026-12-16):** on touch, a quick drag starting on
  the Trim start or Trim end strip (`quickDrag` in `HIT_KINDS`) of a selected
  clip trims at once without a long press, while holding the strip still opens
  the precision jog pad. Unselected clips, clip bodies, fade corners, and all
  other targets keep the scroll-first rule.
- A long press on empty timeline space opens the create menu (**Split here**,
  **Comment here**, **Add chapter here**, host **Record here**, lane **Add
  volume point**, and **Paste** when the clipboard holds audio).
- Desktop mouse editing acts on press and right-click opens the create menu;
  Menu and Shift+F10 (`create.menu`) open it for keyboard users (#1793, #1877).
- A second finger cancels and rolls back any uncommitted single-finger action.
- Hard limits always stop a change; soft boundaries (neighbor edges, markers,
  playhead) pause drags briefly and stop held keyboard steps with a bump until
  a fresh press.
- Editor links edit volume envelopes on the timeline as the host does; Commenter
  and Viewer links see them view-only.

`HIT_KINDS` in `gui/web/src/timeline/inputContract.ts` is the single contract
for target axes, arming, soft boundaries, keyboard behavior, catalog commands,
and priority, enforced by `timeline/inputContract.conformance.test.ts`,
`timeline/gestureGovernance.test.ts`, and `timeline/inputContract.manifest.test.ts`.

### Superseded decision: Transcript word ranges follow the touch grammar

<!-- decision
id: D-transcript-longpress-range
status: superseded
date: 2026-10-13
decided-by: calebn
evidence:
- #1029 and #1363 shipped the rule for the transcript's Select mode
- Operator approval, 2026-10-13: keep #1363's rule and record it as a decision extending the owner-approved touch grammar
superseded-by: D-script-gestures
-->

Superseded by `D-script-gestures` and `D-script-caret-click` when the Script
pane replaced the transcript panel's Select mode.

### Superseded decision: The Script pane selects by click, drag and long press

<!-- decision
id: D-script-gestures
status: superseded
date: 2026-10-28
decided-by: calebn
supersedes: D-transcript-longpress-range
superseded-by: D-script-caret-click
evidence:
- "Operator decisions, 2026-10-28: Fix text starts only on Enter, F2 or a double-click or double-tap on a word, and typing never edits; a word selection across tracks covers the range on both tracks; in-text joins stay until the Seam inspector lands"
- "#2294 W2-gestures: the Script pane could not start a selection by mouse drag, double-click or long press"
enforced-by:
- gui/web/src/system/ScriptPane.gestures.test.tsx::selects from the pressed word across turns, previews while it runs and commits once on release
- gui/web/src/system/ScriptPane.gestures.test.tsx::a long press selects the word and a drag extends it, committing on lift
- gui/web/src/system/ScriptPane.gestures.test.tsx::a finger that moves before the hold scrolls and selects nothing
- gui/web/src/system/ScriptPane.gestures.test.tsx::a second finger cancels the drag and leaves the earlier selection
- gui/web/src/system/ScriptPane.gestures.test.tsx::typing never edits: letters on a selected word reach the keymap untouched
- gui/web/src/system/ScriptPane.gestures.measureTouch.layout.browser.test.tsx::scrolls on a swipe and selects nothing
- gui/web/src/system/ScriptPane.gestures.measureTouch.layout.browser.test.tsx::selects on a long press that drifted, extends by dragging without scrolling, then shows the grips
- gui/web/src/system/ScriptPane.gestures.test.tsx::a finger that drifts before the hold keeps the drag when Chrome moves its capture from the word to the body
- docs-sync: decision-touch-input
-->

Superseded by `D-script-caret-click`, which changed a single click or tap from
selecting a word to placing a caret.

### Decision: A click places a caret, and a selection takes a double-click, a drag or a long press

<!-- decision
id: D-script-caret-click
status: accepted
date: 2026-12-07
decided-by: calebn
supersedes: D-script-gestures
evidence:
- "#5061 finding 2-A: a single click selected a word, raised the action bar and left Backspace one keystroke from a cut"
- "Owner, 2026-12-07 06:14Z, cmsg_01JPrLKppEDPeYGwF77MLf6JTLUkwV7JMBvXkBgDC8YYRh: approved the caret grammar and a Backspace with only a caret cutting the word before it"
enforced-by:
- gui/web/src/system/ScriptPane.test.tsx::places the caret and seeks on a click
- gui/web/src/system/ScriptPane.test.tsx::selects the word on a double-click and its sentence on a triple-click
- gui/web/src/system/ScriptPane.test.tsx::hands Backspace with a caret to onDeleteBefore and takes the key
- gui/web/src/system/ScriptPane.gestures.test.tsx::a tap places the caret, and a second tap on it soon after is a double tap
- gui/web/src/system/ScriptPane.gestures.test.tsx::a double tap selects the word when no Fix text is offered
- gui/web/src/system/ScriptPane.gestures.test.tsx::never carries the swallow over: a click that arrives later with no pointerdown places the caret
- gui/web/src/stage/edit/script/ScriptHost.caret.test.tsx::places a caret before the word and selects nothing
- gui/web/src/stage/edit/script/ScriptHost.caret.test.tsx::cuts the word before it as one undoable cut with the toast and the Tab chain
- gui/web/src/stage/edit/script/ScriptHost.caret.test.tsx::while playing, pauses and selects the word under the playhead, whatever the caret
- gui/web/src/stage/hosts/GuestScriptHost.select.test.tsx::Backspace on a word with only a caret is left to the window keymap
- gui/web/src/commands/editVerbs.test.ts::cuts the word it is given, whatever is selected, through the range cut
- gui/web/e2e/script-caret-delete.spec.ts::Backspace with a caret cuts the word before it, and Undo brings it back
- docs-sync: decision-touch-input
-->

One click or tap on a Script word places a caret before it and seeks without
raising an action bar or dock.

- A double-click selects a word, a triple-click selects its sentence, and a
  drag or Shift-click selects from the caret. On touch, a long press selects
  the word with grips and a double tap opens Fix text (for host/Editor links;
  a Commenter double tap selects the word for Hear/Comment, and a Viewer selects
  nothing).
- While stopped with a Script word focused, Backspace on a caret cuts the
  word before it as one undoable edit (a held key repeats nothing); while
  playing, Backspace pauses and selects the playhead word. Escape clears a
  selection back to a caret at its start.
- Touch uses a long press on the word followed by **Cut** in the dock.

### Superseded decision: A plain grab at a join rolls it

<!-- decision
id: D-join-grab-rolls
status: superseded
date: 2026-10-07
decided-by: calebn
evidence:
- #1135 reproduction: on the 4a branch the 8 px trim strip covers the 24 px roll seam, the resolver ranked the strip nearest, and a grab at a join ripple-trimmed the right clip's head; on main the same grab rolls the join
- Coordinator default, roll as on main with ripple trims through the chooser, which the owner approved: a grab at a join rolls the join
superseded-by: D-seam-diamond-rolls
-->

Superseded by `D-seam-diamond-rolls` when the Seam diamond replaced the
clip-edge roll handle.

### Proposed decision: The Seam diamond rolls its seam

<!-- decision
id: D-seam-diamond-rolls
status: proposed
date: 2026-11-10
decided-by: calebn
evidence:
- docs/design/stages/spec-edit.md INT-JOIN and INT-ROLL: "Drag a Seam diamond left or right to roll the seam; Alt fine; readout chip"
- #2294 (C3b): one Seam object on the timeline, so the clip-edge roll strip, the join glyph and the applied tick are gone
enforced-by:
- gui/web/src/system/Seam.test.tsx::rolls with the drag at the timeline's pixels per second and saves once on release
- gui/web/src/system/Seam.test.tsx::a held Alt arrow rolls once, not once per key repeat
- gui/web/src/timeline/SeamLayer.test.tsx::previews a drag on the lane's clips and saves one roll through the sheet's command on release
- gui/web/src/timeline/SeamLayer.test.tsx::registers as the roll hit target of its right clip for touch
- gui/web/src/timeline/SeamLayer.test.tsx::takes no roll from an unarmed touch drag and rolls once the long press has armed it
- gui/web/src/commands/seamRoll.test.ts::does not save a roll when its partners change during boundary loading
supersedes: D-join-grab-rolls
-->

The Seam diamond (`HIT_KINDS.roll`, `edit.rollClipJoin`) is the single timeline
roll target. Mouse drags and armed touch drags preview both clips and commit
one roll on release; Alt scales drags finer and steps 1 ms with an arrow key,
and the Seam sheet's Offset field is the non-drag equivalent. Trim strips on
clip edges only ripple-trim.

### Superseded decision: Edit chips zoom, join glyphs act, applied ticks stay inert

<!-- decision
id: D-edit-chip-zooms
status: superseded
date: 2026-10-22
decided-by: calebn
evidence:
- #2076: every edit type stays visible at any zoom, and joins that crowd each other fold into a count
- WCAG 2.5.8 Target Size (Minimum), the Equivalent exception: the 12 px glyph is under the 24 px target and its hit box is 24 px wide but only as tall as the gutter, so the same function (a join's mode and length) is also offered by the inspector's Join control at full size
superseded-by: D-seam-diamond
-->

Superseded by `D-seam-diamond`, which unified join glyphs, edit chips, and
applied cut ticks into the Seam diamond.

### Proposed decision: Every seam is a Seam diamond on the lane's top edge

<!-- decision
id: D-seam-diamond
status: proposed
date: 2026-11-10
decided-by: calebn
evidence:
- docs/design/stages/spec-edit.md INT-JOIN and the Seam element: "6 px diamond on the lane's top edge (filled = cut, hollow = split)"
- #2294 (C3b): the join glyph, the edit chip and the applied seam tick are one object now
- WCAG 2.5.8 Target Size (Minimum), the Equivalent exception: the diamond's button is 24 px wide and as tall as the 12 px gutter under a fine pointer, and 44 px square under a coarse pointer; the Seam sheet is the full-size equivalent for selecting and rolling a seam
enforced-by:
- gui/web/src/timeline/SeamLayer.test.tsx::draws a hollow diamond per touching pair at the seam's time
- gui/web/src/timeline/TrackLane.test.tsx::draws a filled diamond where a cut left the clips touching
- gui/web/src/timeline/timelineStyles.test.ts::draws seam marks at the top of the seam, above the clips
- gui/web/src/timeline/AppliedEditOverlay.test.tsx::draws no tick for a cut, which is a Seam diamond
- gui/web/src/timeline/hitRouting.grammar.test.ts::stays a seek in the lane above, where the mark's box would reach
- gui/web/src/timeline/hitRouting.grammar.test.ts::opens the Seam from the browser's click when a finger lands 20 px beside it
- gui/web/src/timeline/hitRouting.grammar.test.ts::keeps a fade corner under the diamond's box grabbable at the clip top
- gui/web/src/timeline/hitRouting.grammar.test.ts::resolves the midpoint between two seams 12 px apart to exactly one of them
supersedes: D-edit-chip-zooms
-->

Every touching clip pair or cut seam draws one Seam diamond (`timeline/SeamLayer.tsx`,
`system/Seam.tsx`): filled for a cut, hollow for a split. Selecting it opens the
Seam action bar and sheet (which owns the join type). Diamonds are not folded
into count chips; crowded diamonds require zooming in. A tap on a bare surface
within `surfaceTap` reach of a diamond opens it without crossing into the lane
above or overriding pending regions, the envelope lane, or ranked targets.
Applied mute edges keep inert ticks.

### Superseded decision: Sheets have no drag gesture

<!-- decision
id: D-sheet-no-drag
status: superseded
date: 2026-10-04
decided-by: calebn
evidence:
- #951, shipped in #958: remove the inert grip; Expand, Collapse and Close are the only sheet size controls
superseded-by: D-touch-input-grammar
-->

Superseded by `D-touch-input-grammar` for the phone Inspector sheet; other
sheets resize only through their buttons.

## Decision: Pair each touch gesture with a visible control

<!-- decision
id: D-touch-visible-equivalents
status: accepted
date: 2026-10-04
decided-by: calebn
evidence:
- #951: "familiar gestures paired with visible controls"
- #3403 owner direction (2026-11-07) on visible exits, focus return and preserving saved corrections
- #958 and #963 (#961) shipped the repair; physical device acceptance stays in #960 and #301
- docs/gui-audit-decisions.tsv: the 2026-09-30 audit trail for edit-boundary touch drag (reflow, cancel, precision)
- #2294 (W1a): Alt-click Split is mouse only; touch has no Alt, so its visible Split equivalent is Commands and shortcuts and create menu until the action bar's Split verb (W1b)
enforced-by:
- gui/web/src/stage/dialogs/CommandPaletteView.test.tsx::lists two-finger Undo as an optional ShareCut shortcut among the gesture rows
- gui/web/src/ui/BottomSheet.test.tsx::keeps fixed sheets closable without a resize action or drag cue
- gui/web/e2e/touch-affordances.spec.ts::sheet affordances remain available at 200% text scale
- gui/web/e2e/toast-dismiss-touch.spec.ts::Dismiss and Undo are 44 px, and Dismiss leaves the correction
- docs-sync: decision-touch-input
-->

Every touch gesture keeps a visible, touch-sized equivalent (`Close`, `Done`,
`Clear selection`, or an explicit action/field). Escape closes the active
layer and returns focus to its opener while preserving saved corrections; see
[interaction-system.md § Dialogs, sheets and confirms](interaction-system.md#dialogs-sheets-and-confirms).

- `system/Sheet.tsx` bottom forms support uncontrolled detent resizing (starting
  at `detent` on each open when `onDetentChange` is omitted, #4504), while fixed
  sheets without resize handlers show no resize affordance.
- **Two-finger tap: Undo** is an optional ShareCut shortcut (`history.undo`),
  not an iOS convention (Apple's iOS Undo guide documents three-finger text
  editing Undo).
- Touch has no Alt key, so the visible equivalents for Alt-click split and Alt
  snap inversion are the Action bar / create menu **Split** verbs (#2294 W1a/W1b)
  and the **Snap** toggle (`view.toggleSnap`, #2294 E3).
- Arbitrary exact timestamp entry on the Player bar (`commands/seek.ts`)
  remains an open precision follow-up.

## Explicit disposition

- **Keep:** timeline navigation and anchored zoom, ruler tap seek, Select range
  mode, clip/edge editing, Seam join controls, track Move up/down, native Mix
  controls, transcript correction routes, comment resolve/reopen, and visible
  sheet sizing/close controls.
- **Modify/Removed:** removed `.bottom-sheet-grab`, compact inspector drawer,
  and nudge buttons (`#958`, `#2294`); corrected two-finger Undo attribution.
- **Defer:** arbitrary exact seek, general gesture-library adoption, and
  physical hardware acceptance (`#960`, `#301`, `#879`).

Note on WCAG 2.5.7 ([Dragging Movements](https://www.w3.org/WAI/WCAG22/Understanding/dragging-movements)):
keyboard-only paths are not credited as single-pointer non-drag equivalents;
clip move uses the native non-drag controls in #1033 (`ScriptDivider` text
buttons were removed in #2292, leaving drag, double-click reset, and keyboard
arrows/Home/End/Enter), while exact timestamp seek and drag-vs-button
comparisons for track reordering remain open.

## Acceptance status

Status reflects automated Chromium, WebKit compat, and jsdom verification of
the touch grammar and #951/#1034 recovery contracts; physical iOS Safari,
Android Chrome, VoiceOver/TalkBack, and #879 named-device profiles remain open
in `#960`, `#301`, and `#879`.

- **Interrupt & rollback coverage:** timeline drags routed through
  `timeline/hitRouting.ts`, `timeline/useTouchPress.ts`, `useGrab`, `useInterruptCancel`,
  `ScrubField`, `useLongPress`, `Seam`, `PendingEditOverlayView`,
  `TranscriptWordbar`, `RecordButton`, and `SelectionHandles` cancel uncommitted
  previews on `pointercancel`, `blur`, `pagehide`, `visibilitychange` (hidden),
  and orientation/width changes in unit and Chromium CDP suites; real
  device/Simulator backgrounding remains open in `#960` and `#1034`.
- **Single-pointer equivalents:** Clip placement (`e2e/non-drag-placement.spec.ts`),
  sheet Expand/Collapse/Close, and track Move up/down remain available;
  Script divider resizing uses drag, double-click reset, or keyboard
  (`stage/edit/ScriptDivider.test.tsx`, text buttons removed in #2292); exact
  seek and comparative task counts remain open.
- **Native gesture boundary:** #1078 resolved in favor of native Pointer Events
  plus `hooks/gestureConstants.ts`.

### Automated interruption and placement follow-up (#1034)

Automated Chromium runs (`e2e/inventory-audit.spec.ts`,
`e2e/touch-chooser.spec.ts`, `e2e/touch-rotation-drags.spec.ts`,
`e2e/phone-mix.spec.ts`) verify 7 s to 27 s clip placement and Undo, synthetic
hide/blur/rotation cancellation across chooser, fade, trim, jog, and envelope
drags, and Mix fader value restoration after a refused save. These runs use
emulated/CDP input and synthetic page lifecycle events; physical hardware
backgrounding and rotation remain open in `#960` and `#1034`.

## Gesture-library comparison (#1078)

A bounded Playwright spike (2026-10-12) compared native Pointer Events against
`@use-gesture/react` 10.3.1 (+8.5 kB gzip, no built-in long-press, stationary
tap, cancel, or multi-pointer rollback) and React Aria `usePress` + `useLongPress`
(+7.0 kB gzip, misses 10 px drift slop and second-finger cancel). No gesture
library is used on the timeline.

Platform sources pinned by `hooks/gestureConstants.ts` and
`hooks/gestureConstants.test.ts`:

- **Android `ViewConfiguration`:** `DEFAULT_LONG_PRESS_TIMEOUT = 400` ms in
  [`ViewConfiguration.java`](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/java/android/view/ViewConfiguration.java)
  and `8dp` touch slop in
  [`core/res/res/values/config.xml`](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/res/res/values/config.xml).
- **Apple `UILongPressGestureRecognizer`:**
  [`minimumPressDuration`](https://developer.apple.com/documentation/uikit/uilongpressgesturerecognizer/minimumpressduration)
  (0.5 s) and
  [`allowableMovement`](https://developer.apple.com/documentation/uikit/uilongpressgesturerecognizer/allowablemovement)
  (10 pt). `LONG_PRESS_MS` (500) and `TOUCH_SLOP_PX` (10) match iOS while
  staying just above Android's scroll slop.

### Decision: Native pointer events with platform constants for the timeline

<!-- decision
id: D-timeline-native-pointer-events
status: accepted
date: 2026-10-12
decided-by: calebn
evidence:
- #1078 owner, after the #1051 phone test: "are we not using a library for these gestures?"
- #1078 React Aria prototype (2026-10-06): +6,923 B gzip, no pointer code removed, router grew from 503 to 571 lines
- #1078: the library could not express movement slop, second-finger cancel, sliding onto a chip, or tap on release
- #1078 bounded comparison (2026-10-12), results table: neither library supplies slop, second-finger rollback or both cancel paths; @use-gesture/react adds 8.5 kB gzip, has not been released since 2024-03-21 and needs the same hand-written long press, tap and cancel code
- #1078 platform check (2026-10-12): the constants sit at iOS's 0.5 s and 10 pt, 100 ms above Android's 400 ms long press and 2 px above its 8 dp touch slop (sources in the results notes)
- Decided under the operator's autonomous grant for #1078; the owner can still override
enforced-by:
- gui/web/src/timeline/gestureGovernance.test.ts::adopts no gesture package (#1078, #1312)
- gui/web/src/hooks/gestureConstants.test.ts::holds between Android's 400 ms default and iOS's 500 ms
- gui/web/src/hooks/gestureConstants.test.ts::is at least Android's 8 dp touch slop and at most iOS's 10 pt
- gui/web/src/hooks/gestureConstants.test.ts::holds for iOS's 0.5 s, a little above Android's 400 ms default
-->

Timeline touch recognition stays on native Pointer Events reading shared
thresholds in `hooks/gestureConstants.ts`. `timeline/gestureGovernance.test.ts` bans
gesture packages (`@use-gesture/*`, `@dnd-kit/*`, Hammer.js, Motion, React Aria,
`react-swipeable`, `interactjs`) in `gui/web/package.json` and non-test source.
React Aria press hooks were replaced by native code in #1312; real-phone
verification stays in #960.

## Responsive inspector follow-up #961

Inspector sheets and desktop modifier panels use one scroll owner with fields in
natural flow so enlarged text and focus reveals stay reachable without inner
scrollports; physical mobile and assistive-technology acceptance remains #960.

## Shared hit resolver (#1051)

Dense timeline targets share one capture-phase hit resolver
(`timeline/hitCandidates.ts`, `timeline/hitRouting.ts`, `timeline/hitTargets.ts`)
instead of CSS z-index and DOM order. Touch presses reach targets within
`TOUCH_HIT_RADIUS_PX` (22 px); mouse and pen hit only boxes under the pointer.
Direct-only targets (`needsDirectHit`) participate only when directly hit and
sort after editing controls; pairs of `reach: "row"` marker pins rank by
distance before selected; other candidates rank selected first, then distance
to the target's core, then `HIT_KINDS` priority (`clip` body counts only when
no other reachable target is in reach).

## Touch target chooser (#1051)

When a long press (`LONG_PRESS_MS`) lands within reach of two or more targets,
`stages/edit/TargetChooser.tsx` (hosted by `timeline/TimelineChooser.tsx`) fans
out up to five chips at a time with More/Back pagination that preserves rank
order.

- **Scroll-first:** moving past `TOUCH_SLOP_PX` scrolls and never taps or arms.
- **Tap:** lifting within slop picks the highest-ranked target without opening
  the chooser; the first ambiguous tap shows the one-time
  "Hold to choose between overlapping items"
  [coach tip](interaction-system.md#proposed-decision-coach-tips).
- **Empty lift / cancel:** lifting off a chip keeps the fan open with
  "Tap an item, or tap away"; tapping the dimmed backdrop, Escape, focus loss,
  `pointercancel`, or a second finger closes with no change.
- **Open question (physical testing):** whether the 500 ms platform hold feels
  slow for opening the chooser.

### Comment pins (#1742)

Comment pins (`comment` kind) keep `--touch-min` touch width and stay one marker
row tall (the dense-target height exception tested in `e2e/touch-floor.spec.ts`
and `e2e/comment-pins-touch.spec.ts`), with `reach: "row"` so pins never steal
ruler seeks or clip taps. Overlapping pins fold into a `+N` stack list on the
marker lane.

### Drag from a chip (#1051 round 3)

On an open chooser, `timeline/chipGesture.ts` lets a finger that comes down on a
chip (or rests on one for `CHIP_SETTLE_MS`) slide along the target's `HIT_KINDS`
axis to grab and drag it immediately; off-axis movement disarms the chip.

#### Decision: A stacked-item chip is grabbed only by sliding

<!-- decision
id: D-chip-grab-only-by-slide
status: accepted
date: 2026-11-04
decided-by: calebn
evidence:
- #3043
- #3148
- owner, 2026-11-04: "Yes, option C sounds best"
enforced-by:
- gui/web/src/timeline/hitRouting.test.ts::never grabs a chip the finger only rests on, however long
-->

On a phone, resting a finger on a chip never grabs it, so there is time to read
the choices. Sliding along the item's drag axis grabs it.

### Compact inspector (#1051 round 3)

Retired by #2294 (2026-11-05): the half-height compact inspector drawer, peek
strip, Expand/Collapse drawer chrome, stow slide, and `sharecut.compactInspector`
detent are removed; phone selections now open the Inspector sheet with the
Action bar dock (see [gui-mobile.md](gui-mobile.md)).

### Superseded decision: The Inspector is a column on a short wide touch screen

<!-- decision
id: D-inspector-column
status: superseded
date: 2026-10-18
decided-by: calebn
evidence:
- #1696: owner request (calebn, 2026-10-17, project chat) to present the selection Inspector as a side column on a phone held sideways
- #1694 and #1714: the lane band kept the lane and the form on screen, but they shared a short vertical space and the keypad squeezed both
superseded-by: D-inspector-sheet-no-column
-->

Superseded by `D-inspector-sheet-no-column` (#2294 W3a, 2026-10-30), which
removed the phone-landscape column in favor of the bottom sheet in both
orientations.

### Decision: The phone Inspector is the sheet in either orientation

<!-- decision
id: D-inspector-sheet-no-column
status: accepted
date: 2026-10-30
decided-by: calebn
evidence:
- #2294 W3a owner decision g6 (2026-10-30): the phone-landscape column is deleted and the Inspector is the bottom sheet only, as design-system 9a and spec-edit SHEET-INSPECTOR say
enforced-by:
- gui/web/src/stage/edit/InspectorHost.test.tsx::carries the Action bar as its dock without Inspect, and opens at half
- gui/web/src/stage/edit/InspectorHost.test.tsx::steps through its detents from the grip and closes from Close
- gui/web/src/system/InspectorSheet.test.tsx::dismisses when let go more than 24 px below the dock
- gui/web/src/stage/edit/useInspectorOpen.test.tsx::clears a clip selection when the phone sheet is dismissed
- gui/web/src/stage/edit/useInspectorOpen.test.tsx::keeps a committed range when the phone sheet is dismissed
- gui/web/src/stage/edit/useInspectorOpen.test.tsx::opens the same sheet for a timeline target on every shell
- gui/web/e2e/inspector-sheet-drag.spec.ts::a 667x375 phone shell gets the Inspector sheet and no column
supersedes: D-inspector-column
-->

On the phone shell (up to `PHONE_MAX_PX` / 767 px wide), the Inspector is the
bottom sheet (`dock`, `half`, and `full` detents) in both portrait and
landscape orientations, opening at `half` (or `full` when the slot is too short
for the dock). Tablet and desktop shells use the selection card instead.

### Pinch never edits (#1051 round 4)

The moment a second finger lands anywhere on the timeline, `timeline/hitRouting.ts`
cancels every active single-finger press and drag (`pointercancel`), closes any
open chooser or create menu, and restores the pre-touch selection so `timeline/timelineZoomGestures.ts`
owns the pinch without saving any edit. Mouse and pen pointers are unaffected.

### Decision: Undo and Redo stay in the App header on the phone

<!-- decision
id: D-compact-inspector-history
status: accepted
date: 2026-10-09
decided-by: calebn
evidence:
- #1205: at 844x390 with 32 px text, a tap on the rail Undo hit the envelope nudge and saved an unintended edit
- #1205 design synthesis: the same history controls move into the compact header while lane space returns
enforced-by:
- gui/web/e2e-compat/compact-history-persistence.spec.ts::Undo and Redo stay reachable in the App header with the Inspector sheet open
-->

Undo and Redo remain in the App header at `>= 44` CSS px, uncovered by the
Inspector sheet across detents and text sizes, and queue behind in-flight tab
edit saves through `history.undo` / `history.redo`.

### Nudge buttons and hold-to-repeat (#1051 round 4)

Retired by #2294 (2026-11-05): Inspector nudge buttons were removed; numeric
timing and level fields use `ScrubField` (type, drag, or Arrow keys).

### Touch grammar round 4b (#1051)

- **Arming:** a `LONG_PRESS_MS` hold on a single target with an axis arms it
  (with live-region announcement and Android haptic tick); targets with
  `axis: "none"` select instead.
- **Clip moves:** a long press on a movable clip body (`clip` kind) with no
  higher-priority target in reach arms it to drag in time within its lane via
  `edit.moveClips`.
- **Create menu:** a long press on empty space or a non-movable clip opens
  `stages/edit/CreateMenu` off the finger (never committing on a stationary
  lift within `TOUCH_SLOP_PX`). Menu rows follow `createMenuRowsFor`
  (`timeline/createMenuMapping.ts`): **Split here**, **Comment here**, **Add
  chapter here**, host **Record here**, lane **Add volume point**, and **Paste**.
- **Detents:** armed drags hold at soft boundaries until pushed past
  `DRAG_DETENT_PX` (16 px); starting on a boundary does not catch.
- **Second finger:** presses on chooser chips or create-menu rows count as
  timeline fingers so a second finger anywhere cancels and rolls back.

### Decision: Compact feedback and fields share one body scroller

<!-- decision
id: D-compact-feedback-one-scroll
status: accepted
date: 2026-10-09
decided-by: calebn
evidence:
- #1205 consolidated owner directive selects corrected Architect seat 2
- 667 by 360 with root 32 has a 256px sheet slot; full labels and long feedback cannot coexist
enforced-by:
- gui/web/src/ui/BottomSheet.test.tsx::keeps the draft, the elements and the focus when the phone rotates and back
- gui/web/src/ui/Toast.test.tsx::preserves remaining time while clipped and through presentation changes
- make test-web-e2e
-->

Sheet headers stay pinned outside the single body scroller so feedback and
native fields share scroll order, focus changes preserve active controls,
clipped Toasts pause their remaining visible lifetime, and bottom-sheet
focus rings paint inside border boxes (`--color-accent-on-solid` on primary
controls).

## Decision: Auto precision jog pad on touch

<!-- decision
id: D-touch-precision-jog
status: accepted
date: 2026-10-15
decided-by: calebn
evidence:
- #1184 owner phone test: Auto precision with the jog pad
- #1184 owner decision: remove lens and grip variants and the precision lab
enforced-by:
- gui/web/src/timeline/precision/precisionDecision.test.ts::goes into precision for a target narrower than the finger
- gui/web/src/timeline/precision/precisionSession.test.ts::moves one 10 ms step for 1 px at full speed
- gui/web/e2e-compat/precision-drag.spec.ts::jog: moves a trim end exactly one 10 ms step and saves it
-->

On the phone shell (`.stage-frame--phone`), a direct long press on a fade or trim
handle consults `decidePrecision` (`timeline/precision/precisionDecision.ts`):
when a single edit step is at least `DIRECT_PX_PER_STEP` (4 px) on screen, or
both the target and its nearest neighbor exceed the fingertip width
(`FALLBACK_FINGER_PX` 44 px when unreported), it uses **direct** drag with
velocity scaling; otherwise it opens the **jog pad** (sliding up slows gain;
**Done** or tapping outside commits, and a second finger cancels). Envelope
points, pending edges, clip bodies, and chooser-chip grabs keep the standard
touch grammar drag.

### Proposed decision: The touch Select range toggle stays and teaches itself once

<!-- decision
id: D-range-toggle-tip
status: proposed
date: 2026-11-10
decided-by: issue #2294 implementation
evidence:
- #2294 G2, survey row D-39: keep the toggle, add the coach tip, remove nothing
- spec-edit corner-box hint, once on first touch use; the copy "Drag across a lane to select" is the lane owner's pick and not yet approved
enforced-by:
- gui/web/src/stage/edit/EditCorner.test.tsx::shows when the toggle arms and goes with the next press
- gui/web/src/stage/edit/EditCorner.test.tsx::stays quiet when the toggle disarms
- gui/web/src/stage/edit/EditCorner.test.tsx::raises nothing on a phone, where the Range sheet opens over the corner
-->

Because a finger cannot drag directly on an empty lane, the Select range
toggle remains in the Edit corner. On a tablet, arming it for the first time
raises a one-time [coach tip](interaction-system.md#proposed-decision-coach-tips);
on a phone, the docked Range sheet opens over the corner so no tip is raised.

### Decision: The presence flag is a button as big as a finger

<!-- decision
id: D-presence-flag-press-area
status: accepted
date: 2026-11-26
decided-by: calebn
evidence:
- owner, 2026-11-26: "Build it", to an initials pill in the ruler with a thin line, fading labels it covers, merging close flags and keeping a 44 px touch target on a phone
- PR #4628, PR #4668
- #2919 design proof (trails 2919c) and architect review (trails 2919d): the 44 px box reaches into the marker row, not the first lane
- Chromium at 900 and 390 px, Pixel 5 touch emulation, system/Presence.measureTouch.layout.browser.test.tsx and e2e/touch-floor.spec.ts
enforced-by:
- gui/web/src/system/Presence.measureTouch.layout.browser.test.tsx::fades the label under a flag, gives each a 44 px press area over the ruler only, and outlines it under forced colors
- gui/web/src/system/Presence.measureTouch.layout.browser.test.tsx::jumps on a tap but not on a pan that starts on the flag
- gui/web/src/system/presenceMath.test.ts::stops at the ruler plus the marker row, so it never reaches lane 1 at larger text
- gui/web/src/timeline/TimelinePresence.test.tsx::sizes the press area from the pointer in use: 24 px for a mouse, 44 px for a finger
-->

A remote playhead's 16 px flag pill on the ruler uses a press area of 24 px
square on fine-pointer-only devices and 44 px square at default text size on
touch-capable devices (including mouse/pen input on touch-capable hardware,
meeting the 44 px `e2e/touch-floor.spec.ts` floor). Scaling with root font size
is capped at 48 px (`RULER_HEIGHT + MARKER_ROW_HEIGHT`) so larger text never
reaches lane 1. Overlapping press areas merge
into a `+N` flag, buttons use `touch-action: manipulation` so swipes pan instead
of jumping, keyboard/screen-reader navigation uses the header people list, and
unjumpable guest flags render as plain non-interactive marks.
