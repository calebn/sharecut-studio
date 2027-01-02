# ShareCut Studio mobile & responsive UX

> **Non-technical overview:** [ux/pages/mobile.md](../ux/pages/mobile.md) — what mobile does and why, for partners and users.

Phone and tablet shells for ShareCut Studio, plus the desktop polish shared with them. Desktop keeps the Reaper-style grid; a phone does **not** shrink that grid. This is the canonical strategy and feature map under `gui/web/`; component behavior and styling live in code and tests.

An open project renders `StageFrame` (`gui/web/src/stage/frame/`) at every viewport size (the record-room guest page, `/rec`, uses its own layout), and each stage changes only the body. See [shell chrome](design-system.md#shell-chrome) and [the stage specs](design/stages/spec-edit.md).

## Shared touch and sheet rules

- Reading-room actions, Invite actions and checkbox labels, and dialog and sheet close buttons meet `--touch-min`. Actions use reading-body type; reading form labels, hints and errors use `--font-size-body`; compact timeline and inspector controls keep their editor density ([component recipes](../gui/web/docs/ui-library.md#composition-recipes), [consistency audit](design-system-audit.md)).
- The phone Invite sheet's **Peek** detent is 4–7.5rem and its body scrolls, so every link and status stays reachable.
- **Stop sharing** and **End room** on an earlier room act at once with an Undo toast for the server's restore window (10 s; the server caps any window at 30 s), not a confirm sheet.
- A phone `BottomSheet` starts below the rendered header (safe area included), so the header stays reachable. Exceptions: at 200% text and up on a phone held upright, a sheet whose Full height would leave no touch row of body takes the header's space too; the Record Comments sheet; the full-screen Inspector and Invite takeovers; and, with the keyboard up, the sheet fits the visual viewport instead.
- Inspector sheets (short of the full-screen takeover) are non-modal, with no scrim over the timeline; confirmation sheets keep a dismissible scrim.
- An open modal holds every app shortcut (`ui/modalGate.ts`); typing, Tab and Enter stay native, and a modal may hand named shortcuts through. Closing returns focus to the control that opened it (`ui/pressedControl.ts`).

### Decision: Phones support text beyond 200 percent

<!-- decision
id: D-phone-very-large-text
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- Owner approved sheets at full height at the largest text sizes, after asking how other apps handle them
- PR 5006
manual-review: the reviewer of a sheet change checks it at 200% text and above on a phone
-->

Phones support text larger than 200%. A sheet that cannot fit at half height opens at full height or full screen.

## Phone guest Listen

### Decision: Phone Listen keeps 15 s skips outside the folded dock and concise accessible controls

<!-- decision
id: D-phone-listen-layout-choices
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #3858 (2026-12-03): keep the icon-only Role chip with its accessible explanation, keep 15 s skip buttons out of the folded dock, keep "Comment from [author]" thread headings, and keep "In time order" for a one-kind queue to preserve 44 px touch targets on 390 px phones
enforced-by:
- gui/web/e2e/guest-phone-listen.spec.ts::a Commenter can scrub a folded dock with Chapters at 32 px text on a 320 px phone
- gui/web/src/stages/guest/GuestListen.test.tsx::opens the Comments sheet from the row and a thread on its row
- gui/web/src/stage/frame/StageFrame.test.tsx::leaves the header's edge to the Role chip hint for a guest editor
-->

On the phone shell, or on a handheld phone held sideways (a coarse pointer and a screen short side of at most 480 px; that case keeps the tablet shell for the chrome), a **Viewer or Commenter** link gets the Listen layout on Review. Tablets and hosts are unaffected.

What the Listen layout shows is chosen from what the link really carries, never from the role.

### Decision: Phone guest links put listening and quick feedback first

<!-- decision
id: D-phone-guest-listen
status: accepted
date: 2026-11-12
decided-by: calebn
evidence:
- Owner: "The review share link is so someone can easily listen to the episode and leave feedback quickly and easily"
- #3784, #3801: the phone Listen layout approved in place of the top Player card
- Owner report: the listener should be able to keep listening and play or pause on a locked device
enforced-by:
- gui/web/src/stages/guest/GuestListen.test.tsx::opens the Comments sheet from the row and a thread on its row
manual-review: lock screen controls need a check on a real phone
-->

On a phone, a Viewer or Commenter link gets the Listen layout: the transcript fills the middle, existing comments fold into a sheet, and the player dock carries Comment. A listener on a share link can lock the phone, keep listening, and play or pause from the lock screen.

## Vocabulary

`.daw-shell*` classes are now `.stage-frame*`. Older records and ledgers say transport bar, status bar, tool rail, bottom dock tabs, splitter, layout presets, Listen, Text, More hub, Menu or View menu. That chrome is gone; see the [feature map](#feature--home-map) and [Player bar and Edit corner](#player-bar-and-edit-corner).

## Breakpoints

| Shell | Width | Root class | Layout |
|-------|-------|------------|--------|
| Phone | `< 768px` | `data-shell="phone"` / `.stage-frame--phone` | Stage tab bar + Player bar + selection sheet |
| Tablet | `768–1194px` | `data-shell="tablet"` / `.stage-frame` | Stage bar in the header, Edit with the Inspector card beside the selection |
| Desktop | `> 1194px` | `data-shell="desktop"` | Stage bar in the header; Edit shows Timeline, Script and the Inspector card |

iPad 11″ landscape is 1180 CSS px wide on the Air and 1194 on the Pro; both stay on the tablet shell (`TABLET_MAX_PX`).

The shell is read by [`useViewportClass`](../gui/web/src/hooks/useViewportClass.ts) from `matchMedia` and `visualViewport`, not `window.outerWidth`. Home writes `data-shell` too, so a Dialog on Home is a bottom sheet on a phone.

Chrome type and space use rem theme tokens and Studio color uses semantic `--color-*` roles. Pane density follows named `@container`s (`app` on `.stage-frame`, `sys-app-header` on the header host, `timeline` on `.timeline-area`), not viewport-width `@media`; the short-viewport `@media (max-height: 40rem)` for portaled sheets is a documented exception. Policy: [.agents/rules/gui-styling.md](../.agents/rules/gui-styling.md).

**Header fit.** On tablet and desktop, [`useStageLabelFit`](../gui/web/src/system/useStageLabelFit.ts) decides what a crowded header gives up; no step changes an accessible name. On a phone up to 36rem wide the host header keeps a 120 px floor for the project name, except in a folded frame, which shows only the symbol. Known limit: between 19 and 20rem (such as 320 px) Undo and Redo share the name's row and can cut it to about 70 px.

## Browser chrome, safe areas and Home Screen (#1077)

iPhone Safari provides no API to hide browser bars (`minimal-ui` is ignored, Fullscreen API covers video only, and bars minimize only on document scroll, [WebKit bug 231878](https://bugs.webkit.org/show_bug.cgi?id=231878), [bug 266835](https://bugs.webkit.org/show_bug.cgi?id=266835)), which the fixed shell prevents. Since iOS 26, adding the site to the Home Screen opens a standalone web app with no browser chrome ([WebKit, Safari 26](https://webkit.org/blog/16993/news-from-wwdc25-web-technology-coming-this-fall-in-safari-26-beta/)). **The Home Screen app is the phone's full-screen path.**

- **Fixed shell.** On a touch screen the phone and tablet shells are `position: fixed`, and the page under them never scrolls or rubber-bands.
- **Safe areas.** `viewport-fit=cover`; the shell pads all four sides with `env(safe-area-inset-*)`, and viewport-fixed top-layer panels set the matching insets because they escape that padding. Home has no stage frame, so it pads its own top (`App.styles.test.ts` pins these rules).
- **Home Screen app.** `manifest.webmanifest` omits `start_url`, so a review link added to the Home Screen opens that link. Its icons stay under `/assets/`, which the relay serves at `/r/{token}/assets/`.

**Short touch screens** (at most 40rem tall with a coarse primary pointer, a phone held sideways) compact the editor. Touch lanes are 72px instead of 104px (3.25rem with large text), shrinking to as little as 64px, never below the large-text floor, when that shows two or more tracks whole.

**The phone Inspector is the sheet in either orientation** (decision `D-inspector-sheet-no-column`). The phone shell (up to 767 px) holds the Inspector sheet with the Action bar as its dock; a wider phone held sideways is the tablet shell and gets the card beside the selection, except a Viewer or Commenter link, which gets [Listen](#phone-guest-listen).

On a coarse pointer the sheets' form fields, checkboxes, switches and sheet back buttons keep the 44px floor (`e2e/touch-floor.spec.ts` names the dense exceptions; a native `select` needs `block-size` because WebKit ignores `min-block-size` on it). `e2e-compat/reachability-sweep.spec.ts` checks reachability on short screens.

Playwright cannot emulate safe-area insets, so only a real iPhone proves them; the Dynamic Island side in landscape is unchecked. DevTools device-mode or a CDP viewport override can leave the CSS viewport at tablet width in a narrower window, and a hard refresh does not clear it. Clear the override (or set 390×844) before judging the phone frame.

## Segment library on Home and in a sheet

See [Segments](segments.md) for the library, bundle and kit rules. Guests see none of it. Controls are `--touch-min` (rows at least 44px), names wrap at 200% text and nothing scrolls sideways.

**Open in ShareCut** (iOS app only). The page reads each received file from `GET /api/import/inbox/{id}` and deletes that copy once it hands the file off. A file over 256 MiB is refused unread. Network failures, timeouts, 408, 429, 5xx and 404 leave the inbox copy; any other refusal deletes it. A file waits while another import is open or a take is armed. See [desktop-packaging.md](desktop-packaging.md).

`e2e/*-phone.spec.ts` and `e2e/segment-library-iphone.spec.ts` check these sheets at 390 and 320 px, including 200% text.

## Software keyboard and bottom sheets (#1335)

Mobile Safari shrinks only the visual viewport when the keyboard opens and scrolls it under fixed elements, so a sheet sized from the layout viewport loses its header, including **Close**. While any `BottomSheet` is open, [`useKeyboardInset`](../gui/web/src/hooks/useKeyboardInset.ts) fits the sheet to the visible area. On touch input, opening a sheet or dialog must not focus a text or numeric field, so it does not raise the keyboard. Known exceptions: Rename project, speaker rename and Save segment focus their name field, and so do the kit editor off the phone shell and the tablet New comment panel (its text field).

iOS Safari zooms the page on a focused field under 16px, and `useKeyboardInset` reads that zoom as a pinch and stands down (#1354), hence the [field size rule](../.agents/rules/gui-styling.md#form-fields-on-touch). `--font-size-review` and `--font-size-heading` also satisfy it, and `e2e-compat/touch-field-size.spec.ts` checks computed sizes in WebKit.

**Platform behavior** (#1362): with a field focused on iOS Safari, `innerHeight` shrinks with `visualViewport.height` and Safari pans by `offsetTop` while `documentElement.clientHeight` stays full height; Android keeps `innerHeight` constant with `offsetTop` at 0; iPad Pro 11 (iOS 17.5) moves neither. In the iOS Simulator, disable `AutomaticMinimizationEnabled` under `com.apple.keyboard.preferences` and relaunch Safari to show the software keypad with a hardware keyboard attached. Landscape envelope sheets are proven in Playwright with hand-set values rather than a live keypad. Rotating across the phone and tablet shells swaps shells and drops unapplied Inspector drafts (comment drafts survive); within one shell, drafts and field focus survive while iOS closes the keypad.

**Viewport pan.** Safari can leave `visualViewport.offsetTop` nonzero for 3 to 20 s after rotation while `scrollY` stays 0, pushing the fixed shell's top off screen. [`useViewportPan`](../gui/web/src/hooks/useViewportPan.ts) corrects that pan (at most one frame lag) and resets `scrollY` once in the standalone Home Screen app when iOS reports the same offset in both `scrollY` and `visualViewport.offsetTop`, keeping tab targets aligned after rotation.

## Menu popover support

Menu panels use the Popover API (Chrome 114, Firefox 125, Safari 17.0 on iOS 17
and macOS). `ui/Menu.tsx` selects native mode only when both `showPopover()` and
`hidePopover()` exist; otherwise it portals the same panel into the trigger's
`ownerDocument.body`. `--z-toast` stays above fallback menus, and native menus
keep the toast ordering in [design-tokens.md § Top layer](design-tokens.md#top-layer).

## Phone: five stages + one sheet

Guests see only the stages their role allows.

**Player bar** never wraps: it stays one row and gives things up until nothing overlaps. Play and the clock are never given up, nor the Solo pill's glyph and Clear solo X; hidden text keeps its accessible name; targets stay `--touch-min`. `Player.layout.browser.test.tsx` and `Player.measureTouch.layout.browser.test.tsx` check the order and these guarantees, including that a 600 to 900px bar shows no less as it widens. Physical iPhone Safari 200% text remains unchecked.

**Short frame.** The frame folds (`useShortFrame`, measured, no breakpoint of its own), moving the tab bar into the header's **Stage** menu and the Edit rows into **Tools**. Folding never hides the Player. Known limit: Manage and Get can still start behind Prepare's pinned hand-off right after a failed Prepare audio. Pinned by `useShortFrame.test.ts`, `App.styles.test.ts` and `e2e/edit-landscape-lanes.spec.ts`.

### Decision: Track actions move to Tools only when a folded Timeline cannot fit the floating row

<!-- decision
id: D-compact-track-actions-tools
status: accepted
date: 2026-12-12
decided-by: calebn
evidence:
- #4947 F3b: at 914×331 and 200% text, the floating track actions cover the Player Clear solo target; owner approved the track-only Tools fallback in chat ("yes, approved").
enforced-by:
- gui/web/e2e/compact-track-tools.spec.ts::track actions use Tools only when the folded stage cannot fit their row
- gui/web/e2e/compact-track-tools.spec.ts::the exact short large-text frame keeps direct Snap and Clear solo usable
- gui/web/e2e/snap-magnet.spec.ts::shows the Player glyph and Clear solo as the visible signal with a track soloed at 200% text, and keeps the magnet 44 px
-->

In a folded non-phone Edit Timeline, track selection actions move into **Tools** only when the available lane band cannot fit the action row plus one `--lane-height` (`useCompactTrackActions`). Snap in the track-header cell and Player **Clear solo** keep direct 44 CSS px targets; phone docks, Script, and other selection kinds keep their placement. The `.` key or palette **More** opens that menu in **Tools** (Escape closes the menu first), and widening the frame restores the floating bar once **Tools** closes while preserving focus.

A share link never opens the Inspector by itself: a stored or remote selection whose target is gone clears silently, and no tab takes on another viewer's selection (see [session-sync.md](session-sync.md)). Commenting rules are in [timeline-comments.md](timeline-comments.md#daw-viewer); a guest's saved name is a guest-only `localStorage` key the host never reads.

**The phone Inspector sheet** (design system 9a) has three detents: the **dock** (at least 4rem), **half** (50%, at least 18rem, capped at `92% - 4rem`) and **full** (92%). Where even the full sheet would be under 8.75rem or would leave a field under 2.5rem, and at 200% text and above on screens shorter than 22rem (320x568), the Inspector takes the whole screen as a dialog. The dock's verbs are 48px and never fold the primary or an end control. Fields are Scrub fields, with no nudge buttons. The grip has a 44px hit area and works from keyboard and screen reader; grip paint keeps at least 3:1 contrast in every theme. Undo and Redo stay reachable: in the App header (a phone Editor's are in the Player), or in the full-screen Inspector's own header.

**Auto precision** on a long-pressed fade or trim handle: [touch-editor-decisions.md § Auto precision jog pad](touch-editor-decisions.md#decision-auto-precision-jog-pad-on-touch).

A swipe overlay for **Mix** is deferred.

**Pending edits on phones.** A suggestion body is at least 24px wide under a mouse and 44px under touch, and body targets never overlap. Edge targets are 44px. Verbs sit on the Action bar or in the sheet; no verb card floats over the lane.

**Coarse-pointer lanes** are at least 104 canvas px (short screens: see [Browser chrome](#browser-chrome-safe-areas-and-home-screen-1077)).

**Dialogs.** In a project and on Home, modal `Dialog`s are bottom sheets on phone and tablet (a tablet sheet keeps a 42rem measure). The exceptions are an `end` side sheet on tablet, Commands and shortcuts (a card on tablet, full screen on a phone), and the full-screen takeovers (the Inspector, and Invite at large text on a phone or cramped frame). `/rec` sets no shell, so its Dialogs are centered cards; only its Join sheet becomes a bottom sheet, below 37.5rem wide. An anchored dialog stays a non-modal panel beside its anchor.

### Feedback toast

The app toast has one message, an optional guarded Undo and Dismiss. It runs 6 s, or 10 s with Undo, pausing on hover, focus, disabled Undo, an Undo note ("Undo ready after save") and while it is clipped (the clipped pause lasts at most 6 s in all). The Undo toast after Stop sharing, End room or Update link does not pause: it closes at the server's restore deadline, less a 0.5 s margin. It keeps one instance as it moves between hosts, so the timer and Undo are not reset.

Over a phone sheet the toast floats; detent heights do not change. Dismiss is at least 44px.

**Floating placement.** The card keeps clear of comment fields, the latest pressed control, Play, the phone's Edit dock and **Inspect**, the tab bar or Player, the host Record room's dock, and selected clip trim handles and fade corners, where a clear position exists. Known limits: where none exists it may cover a control (at 320x300 the 62px failure card cannot fit the 53px band between Play and the composer), and at large text in a short slot there may be no ruler or lane room. Dismiss the card or enlarge the window before using a covered control. Native keyboards, viewport pan and physical iPhone and iPad Safari are unchecked. `e2e/share-undo.spec.ts` checks placement.

### One selection surface table

`inspector/selectionSurface.tsx` holds `SELECTION_SURFACES`, one entry per selection kind with its inspector body and the screens where it opens a sheet (a missing kind fails compilation). Selecting alone opens nothing; **Inspect** or an armed **Select range** draft opens it (`stage/edit/selectionSurface.test.tsx`, `e2e-compat/selection-sheet-zones.spec.ts`, `e2e-compat/reachability-sweep.spec.ts`).

### Selection sheet: inspector and Action bar

A selection sheet's body is the inspector. View-only guests get no enabled edit action.

### Feature → home map

| Old home | Phone home now |
|----------|----------------|
| Listen hero (play, time, scrub) | Player bar; the Listen dock for a phone Viewer or Commenter link |
| Mode nav (Listen, Timeline, Text, More) | Stage tab bar: Record, Prepare, Edit, Review, Deliver |
| Comment / Fit | Player (or Listen dock) / Edit corner |
| Track headers (Mute, Solo) | Track sheet from the lane gutter; Mix for all tracks |
| Timeline overlays (layer chips) | Eye popover in the Edit corner |
| Inspector | Selection sheet |
| Transcript tab | Edit → Script surface |
| Comments, Queue / Tighten | Review |
| History | Edit → History sheet |
| Pipeline | Prepare |
| Theme | Appearance (Project menu; guests have their own button or menu row) |
| Status bar chips | Stage bar badges; the Player mix ring |

### Decision: A phone avatar selects on the first tap and opens on the second

<!-- decision
id: D-phone-avatar-two-taps
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- Owner picked this on a decision card, asking what people would expect to happen
enforced-by:
- gui/web/src/stage/edit/TrackColumn.test.tsx::on a phone, selects on the first press and opens the details on the second
-->

On a phone, one tap on a track avatar selects the track and a second tap opens its sheet.

### Gestures

The **Gestures** group of **Commands and shortcuts** lists them. Only shipped gestures are listed, and visible command routes remain for them; remaining non-drag edit alternatives are tracked in [the touch-editor decision record](touch-editor-decisions.md#acceptance-status). Known limit: the swipe rows show only to the host although a phone Editor can swipe suggestions.

- No touch drag reorders the phone rail; use the track's **Move up** and **Move down**.
- Two-finger tap is Undo on a phone (ShareCut's own, not an iOS convention).
- [Pinch never edits](touch-editor-decisions.md#pinch-never-edits-1051-round-4).
- Timeline touch follows the [touch input grammar](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing) ([round 4b](touch-editor-decisions.md#touch-grammar-round-4b-1051)); `timeline/inputContract.ts` defines every target.
- Thresholds live in `hooks/gestureConstants.ts`: a 500 ms hold with 10px drift, after iOS (0.5 s, 10 pt) and Android (400–500 ms, 8 dp) defaults.
- Script word selection by long press needs physical iOS and Android verification (CDP touch in CI does not trigger native selection).

## Phone timeline (fixed playhead)

Playback moves the playhead right until it reaches the center, then holds it while the timeline scrolls. A drag moves content and time together, so the playhead stays under the finger. Padding before 0 and after the end lets a scrub put any time under the playhead; loads, seeks, fit and playback never show the padding.

- **Only a person's scroll seeks**, moving time by exactly what it moved the content. Fit, recentering and follow are programmatic.
- **The session end is geometry:** the canvas is exactly the session, scrubbing stops at its end, and nothing writes back during a drag or fling.

**Arrange density** follows the timeline pane (`@container timeline`), not the window. The header is the avatar alone (the name stays the select button's accessible name) and `--header-width` is `3.5rem` on the phone shell at every text size, and on tablet and desktop in a pane under `30rem` below 150% text. Otherwise the width is `10.5rem`, except as under Large text below. No mixer strip goes in the 3.5rem gutter.

### Decision: The phone timeline loads with no gap before time 0

<!-- decision
id: D-phone-timeline-starts-at-zero
status: accepted
date: 2026-10-17
decided-by: calebn
evidence:
- Owner: "I'd rather load without that gap and have the playhead start at time 0 still"
- #1707; replaced the always centred playhead of #385
enforced-by:
- gui/web/src/timeline/TimelineView.test.tsx::pads the time column and loads with the playhead at time 0 beside the headers (#1707)
-->

On load, time 0 sits right after the track headers with the playhead on it and no
gap, even though that is left of center.

### Large text in the Edit stage

#### Decision: Short frames at 200% text cap fixed chrome to single touch rows, scroll the Script sub-header, and keep the Player visible

<!-- decision
id: D-short-frame-single-row-chrome-keeps-player
status: accepted
date: 2026-12-13
decided-by: calebn
evidence:
- #5061 / #5810 (2026-12-13, Option 1): at short landscape heights with 200% text (short-frame mode), cap fixed chrome (App header and collapsed Player) to single 44 to 48 px touch rows, fold stages into the Stage menu, let the Script sub-header scroll with the Script body, and keep the Player visible during selection so editors can audition cuts before committing
enforced-by:
- gui/web/src/App.styles.test.ts::keeps short-frame header, player, and stacked lanes compact under 200% text
- gui/web/src/system/ScriptPane.test.tsx::moves the sub-header inside the scrolling body when data-frame-short is active
- gui/web/src/system/Player.test.tsx::keeps Clear solo out of every fit, narrow and short-frame rule that drops Stop following
-->

From a 24px root (150% text) the tablet and desktop Edit stage marks itself large text (`useLargeTextLayout`; a rem container query cannot tell that from a narrow pane). In a pane under 30rem the track header is then capped at 200px and keeps at least 8 characters of name in a 72px lane; Mute and Solo are then in the Track inspector. Nothing changes below 24px. (`e2e/timeline-large-text.spec.ts`.)

Timeline z-index roles keep mixer layer order across shells ([design tokens](design-tokens.md#elevation)).

## Desktop: Script and Timeline

A browser may keep Mod+1 to Mod+5 (the stage shortcuts) for its tabs; click the Stage bar then. Show selection and linked reveal: [interaction-system.md](interaction-system.md), Selection rules 7 and 8.

## Interaction principles

1. One job per phone screen (no timeline + full transcript + inspector).
2. ≥44×44pt targets; fade and envelope hit areas at least 2× visual width.
3. Sheets have Close and dismiss, and never stack, except a confirm over the Inspector sheet.
4. Dialogs have one scroller. Menus use the top layer (or a portal to `body`) and `ui/anchoredPlacement.ts`: below the trigger, flipped above where there is more room, clamped `--menu-edge-margin` inside the visual viewport, capped at `min(90dvh, available height)` with internal scroll.
5. Snap only to on-screen anchors.
6. Listen-first: edit surfaces keep the Player bar, except the full-screen takeovers and when there is nothing to play.
7. Progressive complexity via `shareMode` capabilities.
8. Waveforms paint at DPR capped at 2. The phone shell uses smaller caches (48 MB bitmaps, 32 MB data tiles, against 128 MB and 64 MB on desktop; [waveform.md § Renderer](waveform.md#renderer)). Phone guests draw pyramid tiles only, never raw PCM.

## Player bar and Edit corner

Touch has no Alt, so it splits with the Action bar's **Split**, the S key or the create menu's **Split here** (Alt-click Split is mouse only).

| Piece | Where |
|-------|-------|
| App header | Top, 48px (phone: 44px under the safe area) |
| Stage bar | Header (desktop, tablet) or bottom tab bar (phone, 56px plus safe area) |
| Player bar | Above the tab bar, 56px (one touch-height row in a folded frame) |
| Snap magnet | Track-header corner cell, 44px on touch, same place on every frame |
| Edit corner | Timeline corner: 44px targets on a coarse pointer, 32px with a fine pointer |

- A control at its limit (such as Zoom) is `aria-disabled` with a reason, not `disabled`, so it stays tappable and focusable.
- The tablet Inspector must not cover the Edit corner where another placement is clear ([interaction-system.md](interaction-system.md), rule 6).

**Host Record room** (#4660):

### Decision: Tiny-phone host Record at 150 to 200% text requires closing Comments before reaching End room

<!-- decision
id: D-tiny-phone-record-comments-before-end-room
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #4660 (2026-12-03): on tiny phones (360x480) at 150% and 200% text, the Comments sheet starts closed and when opened covers End room until closed to prevent accidental mis-taps and preserve readable Comments space, while 100%-text one-strip layouts keep End room reachable above the open sheet
enforced-by:
- gui/web/e2e/record-end-room.spec.ts::360x480 live phase at 100% text: the Comments sheet is one strip and keeps to the slot under the header
- gui/web/e2e/record-end-room.spec.ts::360x480 live phase at ${percent}% text: the sheet keeps its usual slot and covers End room
- gui/web/src/system/useRoomSheetFloor.test.tsx::keeps the usual slot just under the peek's own 4 rem
- gui/web/src/system/useRoomSheetFloor.test.tsx::measures the floor in the live text size
-->

- On a host phone at most 30rem (480px) tall, the Comments sheet starts closed so **End room** stays reachable; the room floor is `15.25rem` on every viewport (replacing Edit's lane floor), and the half detent keeps at least `6rem`.
- The Comments sheet rests on the Room dock and starts below the room header only when the slot between header and dock is at least `4rem` in live text size; below `4rem` (small phones at 150–200% text), the sheet keeps its usual slot and can cover **End room** until closed.
- Known limits: in a one-strip slot (`360×480` at 100% text), the Comments/Takes tab row clips partially and the composer scrolls; resize controls can lag after a strip grows or header rewraps until the next resize. Committed e2e covers `360×480` (100/150/200%), `320×568` (100%), and `568×320` (150%); keyboard-up phone landscape is unmeasured.

### Decision: Snap is one magnet toggle in one place

<!-- decision
id: D-snap-magnet-one-place
status: accepted
date: 2026-12-06
decided-by: calebn
evidence:
- Owner approved a visible touch Snap toggle with Alt kept as the override, then asked whether moving it between places was the best UX
- #3492, #4947
enforced-by:
- gui/web/e2e/snap-magnet.spec.ts::is one 44 px target in the corner cell and takes the tap
manual-review: the reviewer checks that no second Snap control appears elsewhere
-->

Snapping has one visible magnet toggle in the corner above the track headers, in the same place at every width and usable by touch. Alt overrides it for one drag.

## Desktop / tablet back-apply

Keep the Reaper grid. Animate playback lighting only without reduced motion. Do **not** bring phone bottom-nav or the fixed playhead to desktop.

### Decision: Host attention uses the compact inspector body when open

<!-- decision
id: D-attention-details-overlay
status: accepted
date: 2026-10-14
decided-by: calebn
evidence:
- PR #1520 production Chromium at 390×844/root32 with nonzero safe-area insets showed the fixed attention summary intercepting native full-sheet Collapse
- Existing compact inspector bodyHeader provides separate flow below pinned header actions without changing the shell slot or outer detent allocation
enforced-by:
- gui/web/e2e-compat/compact-feedback-detents.spec.ts::saved feedback stays clear of the sheet's dock and grip at half and full
-->

Host offline command attention occupies its own shell row across all viewports; queued edits stay visible while reconnect or replay is pending, and conflict rows are dismissible. While a compact inspector is open, the native Details disclosure and Pending review toolbar move into the inspector body scroller below pinned header controls without changing detent heights, callbacks, review drafts, or focus; outside it, Details opens a bounded dropdown above the bottom safe-area inset. Project switches reset the disclosure. The Role chip remains guest-only.

## Testing

- Vitest: `useViewportClass`, `BottomSheet`, `stage/frame/StageFrame.test.tsx`, follow live region, `stage/hosts/paletteCoverage.test.tsx` (every removed menu command is still a catalog command or has a rendered home).
- Playwright: phone `390×844` asserts `.stage-frame--phone` and the tab bar (`e2e/stage-shell.spec.ts`); `e2e/overlay-viewport.spec.ts` for menu and dialog reachability at `1280×715` and `390×844`; `e2e/presence-follow.spec.ts` at 390, 820 and 1440; `e2e-compat/timeline-scroll-end.spec.ts`. Specs reach chrome only through `e2e/stageNav.ts` ([testing-e2e.md](testing-e2e.md#stage-navigation-helpers)).
- Manual and guest parity: [`gui/web/e2e/PARITY.md`](../gui/web/e2e/PARITY.md).

See [`gui/web/README.md`](../gui/web/README.md) and [gui-integration.md](gui-integration.md) § Responsive shells.

## Lock screen and background playback on share links (#3785)

### Decision: Lock-screen MediaSession hides paused episode position while a source preview plays

<!-- decision
id: D-lockscreen-hides-position-during-source-preview
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #3812 (2026-12-03): clear paused episode position state on the lock-screen MediaSession while a source preview plays and restore episode position when the preview ends so lock-screen metadata matches audible playback
enforced-by:
- gui/web/src/hooks/useOsMediaSession.test.tsx::declares no progress during a source preview, which plays at 1x
- gui/web/src/audio/osMediaSession.test.ts::keeps episode progress cleared after a preview fails
-->

A guest on a share link can lock the phone and keep listening. Host pages register no Media Session yet.

**What the OS adopts as Now Playing.**

| Platform | Without the keep-alive | With it |
| --- | --- | --- |
| iPhone Safari | The Web Audio context, which cannot seek, so iOS drops skip and seek, draws track arrows and never reaches the page | The keep-alive `<audio>` element: seekable, routes commands to Media Session handlers |
| Android Chrome | Nothing: Chromium builds a session only from media elements longer than 5 s | The same element |

**One owner:** `useOsMediaSession` alone writes `navigator.mediaSession`.

**The keep-alive** (`audio/playbackSession.ts`) is a silent looped `<audio>` element, never muted, created on the first Play so opening a link never takes the lock screen from the listener's own music. Only `ProxyEngine` playback enters it (host episodes, unpinned links and live Editor links). Pinned Viewer and Commenter links play the published review MP3 through one `<audio>` element, with no keep-alive and no Web Audio context. Engine rules: the page CSP allows `blob:` not `data:`, Chromium ignores elements of 5 s or less, and WebKit excludes muted ones.

**Device proof checklist** (Playwright covers registration, transport wiring, and the CSP blob load; force-quit Safari first and record iOS/Chrome versions):

1. **Pre-Play isolation.** Open a link while another music app plays: the music app keeps the lock screen, and headphone Play before the first in-page Play does not claim the session.
2. **Lock screen & notification controls.** Play and lock on iPhone and Android (notification shade): title, real duration, moving position, and 15 s skip controls (not track arrows) appear; Play, Pause (wait 30 s, resume at the same place), 15 s skips, and scrubbing drive audio and stay synced on unlock.
3. **Background endurance.** Stay locked for 5+ min on iPhone (with the #3788 scheduler) and 10+ min paused/resumed on Android without audio dropping or losing position.
4. **Interruptions & switches.** During locked playback, test calls, Siri, AirPods/Bluetooth toggles, headphone unplug, silent switch (iOS audio continues), and Android notification dismiss (pauses and keeps place); iPhone stays paused after interruptions while Android resumes, matching the app UI without showing Pause over silence.
5. **End-of-episode & cold start.** After playback finishes, lock-screen Play restarts from 0; on cold iPhone Safari, rapid Play/Pause/Play settles playing.

If lock-screen Play shows Pause over silence, move the `isPlaying`-to-element mirror onto a synchronous store subscription; if iOS stops audio on lock (WebKit bug 261554, fixed in iOS 17.5), route through `MediaStreamAudioDestinationNode`. Neither ships without device evidence.

## iPhone model downloads: trust roots and the failure cause (#4195)

The iPhone app downloads models with `urllib` inside the embedded Python, which has no OpenSSL trust roots and cannot see Apple's, so a default context verifies nothing and every download ends `CERTIFICATE_VERIFY_FAILED`.

- **One context.** `asset_sources.https_context()` builds it: on iOS from `certifi`'s PEM, verified with host-name checking, never an unverified fallback. Elsewhere urllib's own default is untouched.
- **The PEM ships in the app.** `scripts/ios/build_payload.py` and the "trust store" release check enforce it. That check does not cover the `_ssl` and `_hashlib` modules.
- **The cause.** A failed download has a kind and a sentence; a `network` failure also records why, from a closed set: `tls_verify`, `tls_handshake`, `trust_store_missing`, `dns`, `timeout`, `refused`, `reset`, `redirect_refused`, `offline`, `other_network`. It comes from exception types, never text, so no URL, host or path enters it. It is absent for `http`, `pin_mismatch`, `disk` and `configuration`.
- **Where to read it.** `"cause"` is on the failure record (`/api/bootstrap`, the job snapshot, the MCP models tool) and in the support report: Help > Report a problem, `report.json`, the failed `bootstrap` job in `jobs`. It is host only; the Models sheet and setup card never show it. The log line (class names only) reaches a file only if the iOS build writes one, which is not confirmed.

**Device proof (#4195 stays open until verified on TestFlight with an empty model cache; Simulator runs do not count):**

1. Fresh-install the TestFlight build (empty model cache) and download both Noise reduction (RNNoise) and the recommended 190 MB transcription model from **Settings > Models**, plus run the 60 MB "Less accurate" option once (recording each variant).
2. Transcribe and denoise a short synthetic clip with the downloaded models (pre-seeded models do not count).
3. On failure (`Try again`), record the build number and send **Help > Report a problem**; inspect `cause` on the `bootstrap` entry in `report.json`'s `jobs` list (`tls_verify` means PEM verification failed, check clock and content filters; `trust_store_missing` means the PEM is not in the bundle; `dns` or `timeout` means network; `reset` means interrupted transfer, keep app foregrounded). Unit tests cover classification.

Known gap: the iOS shell sets no mirror base (`PODCAST_BOOTSTRAP_CDN_BASE`).
