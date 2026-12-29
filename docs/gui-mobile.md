# ShareCut Studio mobile & responsive UX

> **Non-technical overview:** [ux/pages/mobile.md](../ux/pages/mobile.md) — what mobile does and why, for partners and users.

Phone- and tablet-first shells for ShareCut Studio, plus desktop polish shared with those patterns. Desktop keeps the Reaper-style grid; phone does **not** shrink that grid.

Canonical strategy and feature map for agents/contributors. Implementation lives under `gui/web/`.

Reading-room actions and Invite sheet actions/checkbox labels use the shared
`--touch-min` target floor. On phones the Invite sheet is a bottom sheet over
any stage. Today the Deliver page carries the Listen link row after the Episode file and above the sticky Export bar. In the spec (not built yet) each Deliver output is a page and Export is the Deliver dock above the Player. Stop sharing, and End room on an
earlier room, act at once and leave an Undo toast for the server's restore
window of 10 s (`feedback/FeedbackToast`; the server caps any window at 30 s), so there is no second sheet.
While the current room still has a take, people or unsaved audio, **Create record
links** is disabled and a status note under the buttons says why (the Invite
sheet's held Create note). Dialog and sheet close buttons use the same
square target. Reading form labels, hints, and errors use `--font-size-body`,
while actions use reading-body type. Compact timeline/inspector controls retain
their editor density. See the [component
recipes](../gui/web/docs/ui-library.md#composition-recipes) and [consistency
audit](design-system-audit.md) for checked examples and remaining phone
coverage. Guest review bounds its reading column and lets native composer fields
shrink to fit narrow viewports.

**Phone guest Listen (#3784).** On the phone shell, or on a handheld phone held sideways (`readHandheld` in `utils/handheldScreen.ts`: a coarse pointer and `min(screen.width, screen.height)` of at most 480 px, read in script so the soft keyboard cannot flip it and a rotation cannot leave a stale portrait value; `useHandheldLandscape` publishes it to the store as `handheldLandscape`; this keeps the tablet shell for the chrome and leaves tablets and hosts alone), a Viewer or Commenter link places the Player as a `dock` (`playerPlacementOf` in `stage/frame/playerPlacement.ts`; `html[data-player="dock"]`) and Review renders `GuestListen` (`stages/guest/`) instead of the Queue and card: the transcript (or the chapter list, or a cover) in the middle (a Viewer's Script shows "Read only" as one caption line that describes the Script region, with no header row), one comments row (only while the link holds comments, suggestions from a live link—pinned Viewer and Commenter links cannot propose edits—or something needing attention), and the dock, with `listenLayoutOf` in `stages/guest/listenLayout.ts` choosing the middle (`script`, `chapters`, `empty`, from the transcript's real state, never the role) and the bottom surface (`row`, `composer`, `none`). The dock is a form of the one `Player` (`form: "dock"`): an always-visible overview strip inset 1.5 rem from each edge, the readout, and Chapters (absent when the link has no chapters or the chapter list fills the middle), Back 15, Play, Forward 15 and, on a Commenter link, a Comment button (a Viewer link has none) whose label hides at and below a container width of 23.5 rem, in a labelled `region`. Every way to start a comment but typing (the dock's Comment, the transcript selection bar's, the C key, the touch create menu) is one `open` event of the composer session (`state/composerSession.ts`, a pure reducer; `commands/composer.ts` dispatches it); typing in the field a tablet or desktop Commenter or Editor, or a phone Editor, always has on screen is a `type` event instead. The `open` event carries `listen`, whether the phone Listen layout holds, which `usesListenLayout(shell, guestMode, handheld)` in `state/stageRoutes.ts` answers as a boolean (a different function from the one in `stages/guest/listenLayout.ts`; it is built on `listensOn`, the predicate behind `playerPlacementOf` and behind `ReviewHost`'s choice of `GuestListen`): in that layout it pins the time (a held draft with nonblank text keeps its original pin when the dock's Comment, or C with nothing selected, opens it again; a selection's Comment or C pins the selected range instead), pauses a playing episode through the transport's own toggle, and opens the composer. Anywhere else (a host, a desktop or tablet Commenter or Editor, an Editor on a phone) it opens the composer, replaces the pin and leaves playback alone, and a pause the composer already holds stays promised, so Post or Close still plays on. A link that stops allowing comments takes the composer and its text away (Close would keep a nonblank draft), and the episode plays on if the composer had paused it. In Listen, Comment stops an audible selected-range preview. If the episode was already paused, it stays paused. Post or Close resumes the episode only if Comment paused it and playback stayed untouched. Play, Pause, the end of the episode, and starting a selected-range preview all cancel that automatic resume, even with a Post in flight. While a Post is in flight the button is named Posting… and marked busy and unavailable (`aria-busy` and `aria-disabled`). Another press has no effect. On a phone Commenter link, after the Post completes, focus returns to the dock's Comment button. The comments row opens the Comments list, scrolled to the comment being heard when there is one. The composer, the Comments list, a thread and Chapters are one value, the session's `surface`. Opening one closes the others. Leaving the composer for a sheet acts like Close. Closing a whitespace-only draft drops it and its pin. When the layout widens, the sheets go away and the wider field shows any held text at its original pin. With no selected range, clearing that text in the wider field returns the chip to the playhead. Undoing the clear restores the original pin. If the guest closed the composer, returning to Listen keeps it closed until they tap Comment again. A held draft that contains only whitespace at that point is dropped. A thread is a pushed step of the Comments sheet; Back returns to the list at the scroll offset it was left at, with focus on the row. `--frame-bottom-chrome` for the dock excludes the tab bar (Viewer and Commenter have none), a folded frame (`html[data-frame-short]`) makes the dock one row of the elapsed time, the scrubber, Chapters (when the link has chapters and the list is not the middle), Play and, on a Commenter link, an icon-only Comment, plus a warning button that says why while the Player has a status (the mix's state, or why Play cannot start) (Back 15, Forward 15, the total, the chapter name and the status text give way). A narrow folded dock reduces the spacing and sizes the icon controls to leave room to touch the scrubber. The elapsed time can wrap within the row at the same text size. With the soft keyboard open (`html[data-keyboard="open"]`) the frame takes the visual viewport and the dock hides. An Editor on a phone keeps the bar and the Review card, and the comment field is always present (with its **Your name** line until this browser knows the name), docked at the foot of the Review panel (inline in the card when the layout is 30rem tall or less; the keyboard does not count); typing creates the draft, nothing pauses, and after Post the field stays on screen, empty and not focused (the Review stage takes focus). The bar's Comment button, visible without a menu, opens the composer through the same `open` event, which leaves playback alone; in a folded frame an Editor guest on the phone shell keeps that Comment as an icon-only 44 px button (`sys-player-comment--guest`), while a host's folded bar, and a guest's on a desktop or tablet shell, hides it. An Editor on a phone also has the Undo and Redo pair at the Player, beside Comment. The pair shows what the Editor can undo or redo, and each unavailable action keeps its reason. Long-press or right-click either action to open History.

The `StageFrame` adapter (`gui/web/src/stage/frame/`) renders the props-only `StageFrameView`
on every viewport class: header, Stage bar (a bottom tab bar on a phone), stage
content, Player bar and banners. Each stage has a host in `src/stage/hosts/` and
the Edit stage a workspace in `src/stage/edit/`. The adapters retain viewport
effects, commands, focus/presence refs and selection policy. The catalog
composes these views with fictional bounded regions at 360px phone and
desktop/tablet sizes (`Stages/Edit/Frame`, `Stages/<Stage>/`) without mounting
the full DAW runtime. See [shell chrome](design-system.md#shell-chrome) for the
catalog boundary and [the stage specs](design/stages/spec-edit.md) for the design.

On phones, the frame publishes the rendered header's bottom relative to the
frame's top. Portaled bottom sheets use that boundary so wrapped header controls
stay clear at larger text sizes. The measurement already includes the safe area.
The existing keyboard rule still places an open sheet within the visual viewport.
Centered dialogs and the clip Inspector keep their own placement.

The frame rechecks its fit when the Edit action dock changes size, including
when the project loads after the frame. It does not wait for a window resize.

The phone Invite sheet's **Peek** detent stays within the compact 4–7.5rem
content-height range, scaled with the root type size and capped by the available
sheet slot. Its existing body remains the scroll owner, so all Invite links and
status content stay reachable when the compact height overflows. The sheet header
and its Close and resize controls retain their own geometry.

**Vocabulary since #2292.** The sections below keep their history. Where they
say transport bar, status bar, tool rail, bottom dock tabs, splitter, layout
presets, Listen, Text, More hub, Menu or View menu, read the replacement in the
[feature map](#feature--home-map) and [Player bar and Edit corner](#player-bar-and-edit-corner):
the old chrome and its `layout/` code were deleted. `.daw-shell*` classes are now
`.stage-frame*`.
See [shell chrome](design-system.md#shell-chrome) for the catalog boundary.

## Breakpoints

| Shell | Width | Root class | Layout |
|-------|-------|------------|--------|
| Phone | `< 768px` | `data-shell="phone"` / `.stage-frame--phone` | Stage tab bar + Player bar + selection sheet |
| Tablet | `768–1194px` | `data-shell="tablet"` / `.stage-frame` | Stage bar in the header, Edit with the Inspector card beside the selection |
| Desktop | `> 1194px` | `data-shell="desktop"` | Stage bar in the header; Edit shows Timeline, Script and the Inspector card |

iPad 11″ landscape is 1180 CSS px wide on the Air and 1194 on the Pro. The tablet band used to end at 1100px, which put that orientation on the desktop shell and hid the editing tools behind collapsed transport chrome (the transport and the tool strip are gone; the Edit corner holds Select range on touch) (#1632). It then ended at 1180, which still left the Pro on the desktop shell (#1674). `TABLET_MAX_PX` now includes 1194 so both keep the tablet frame.

Hook: [`gui/web/src/hooks/useViewportClass.ts`](../gui/web/src/hooks/useViewportClass.ts) reads a first-render snapshot through the shared media-query subscription in `useMediaQueryStore.ts` (`matchMedia` + `visualViewport` resize). Pointer capability and Storybook docs theme use that subscription too; pointer events still select the last used device. Store mirrors `shellBreakpoint`. `useShellAttributes` writes `data-shell` from the stage frame and from Home, so a Dialog on Home rises as a bottom sheet on a phone too. CSS class stem is `.stage-frame*` (`StageFrame`).

Chrome type/space is rem via theme tokens, and Studio color consumers use semantic `--color-*` roles. Pane density (Stage bar, pipeline, header) follows named `@container` (`app` on `.stage-frame`, `sys-app-header` on the App header host, `timeline` on `.timeline-area`), not viewport-width `@media`. Short-viewport `@media (max-height: 40rem)` for portaled sheets is a documented exception (`-- user-approved:`). Policy: [.agents/rules/gui-styling.md](../.agents/rules/gui-styling.md).

The App header's Stage bar (tablet and desktop shells) shows every stage label from 820 px, or when the text size allows, whenever the header can hold all five labels and a project name of about 12 characters (84 px at normal text). So iPad portrait (820, 834) and text at 150% or 200% get the words, not five bare icons; at 768 px and 100% text only Prepare keeps its label. The phone shell (under 768 px) never gets header labels; it has the bottom tab bar.

When the header is too crowded for that, it gives things up in this order and stops at the first step that fits (`useStageLabelFit`, [`useStageLabelFit.ts`](../gui/web/src/system/useStageLabelFit.ts)):

1. The left column takes the spare width, so the Stage bar sits right of centre and the project name keeps its room (`lean`; `--app-header-left-min` is 15.5rem).
2. Tabs and the gap between columns get tighter (`tight`).
3. The Save indicator shrinks to its icon (`save`), a glyph button, 24 px with a fine pointer and 44 px on a phone and on any coarse pointer. Retry and Download a copy live in its popover. On a phone up to 36 rem wide the host header folds people, Invite and search into the Project menu in every save state, so the project name keeps its 120 px floor and a failed save never narrows it below that floor; at large text, where the header wraps (19 rem or narrower), the brand symbol and most of the Project button's padding give way so the name keeps the floor beside the 44 px save light; between 19 and 20 rem, such as 320 px at default text, Undo and Redo share the name's row and can cut it to about 70 px; a guest link keeps its right side. While the host follows someone, the compact Following pill (glyph and a 44 px stop button, no text) stays in the header while the right side folds on a phone (above 20 rem and not a short frame), since a phone has no Esc key; in a narrower or short frame the pill gives way, and Stop following stays in the Stage menu; faces, the More people chip and search stay in the Project menu, and stopping returns focus to the Project menu button.
4. The Record word is replaced by the take clock while a take runs (`record-icon`).
5. Only the active stage keeps its label (`active`). The other four show their icon, with the name in the tooltip and the accessible name.
6. People shrink to one avatar and a count (`people`), then the count goes (`more`; on a host link the Project menu still lists everyone).

Accessible names never change. With room, the grid stays `1fr auto 1fr` and the bar is centred, so an empty header at 1100 px and wider and at normal text size is unchanged; a busy header there (Save failed, a live take, many avatars) can also take these steps, and at 200% the bar gains labels. At 200% text on a tablet the Stage bar sits on its own row, so steps 1 and 2 change nothing there.

How it works, for maintainers: the hook measures the header in a layout effect and writes `data-stage-labels` (`all`, `record-icon`, `active`) and `data-header-trim` (the steps above) on `.sys-app-header-host`, and it re-fits when the header resizes, the text size or theme changes, fonts load or the pointer changes. With neither attribute (jsdom, Storybook without a shell, the phone shell) the bar keeps the container rule: icons only for inactive stages under 1100 px (68.75rem). The name floor is 5.25rem, so it scales with text size; when no step reaches it (a 2 px shortfall at 200% text) the earliest step with no overflow or overlap and a name within 1 rem of the widest is used. A name hidden by design (a short frame) counts as fitting, and a label-hiding step that frees no width (the fixed 96 and 88 px segments at 1100 px and wider) is skipped.

## Browser chrome, safe areas and Home Screen (#1077)

On iPhone the owner found landscape close to unusable: Safari's bars and the
bottom drawer left less than one whole 104px track. iPhone Safari gives a page
no way to hide its bars: `minimal-ui` has been ignored since iOS 8, and the
Fullscreen API covers video only on iPhone. Safari minimizes the bars only
while the document itself scrolls
([WebKit bug 231878](https://bugs.webkit.org/show_bug.cgi?id=231878),
[bug 266835](https://bugs.webkit.org/show_bug.cgi?id=266835)), which the fixed
app shell never does. An earlier round scrolled a hidden runway under the
shell to trigger that collapse; the owner's iPhone test found the bars stayed
in both orientations, so it is gone. Since iOS 26 any site added to the Home
Screen opens as a web app with no browser chrome
([WebKit, Safari 26](https://webkit.org/blog/16993/news-from-wwdc25-web-technology-coming-this-fall-in-safari-26-beta/)),
and the owner confirmed it on the phone: **the Home Screen app is the phone's
full-screen path.**

- **Fixed shell.** On a touch screen the phone and tablet shells are
  `position: fixed; inset: 0` and follow the dynamic viewport. The page under
  them never scrolls, and `overscroll-behavior: none` keeps it from
  rubber-banding, so nothing slides under the drawer (the round-4 rule). The
  timeline scroller keeps `overscroll-behavior: contain`, so a one-finger
  scroll on the lanes scrolls only the lanes.
- **Safe areas.** `index.html` sets `viewport-fit=cover`. The shell pads all
  four sides with `env(safe-area-inset-*)`, so rows clear the notch or Dynamic
  Island side held sideways and the home indicator; the inset bands take
  `--color-bg-base`. Viewport-fixed top-layer panels also set their edges from
  the matching safe-area insets because they escape shell padding. Other pages
  pad the body's left and right. Home has no stage frame, so `.sys-home-column`
  pads its own top by `env(safe-area-inset-top)` (`max(var(--space-8), ...)`
  wide, the bare inset when narrow); without it a full-screen webview such as
  the iOS app draws the header under the status bar (`App.styles.test.ts` pins
  both rules).
- **Home Screen app.** `public/assets/app/manifest.webmanifest` declares
  `display: standalone`, the name "ShareCut Studio" (short "ShareCut"), the
  transport colour `#1b1815` as theme and background, and icons rendered from
  `icon.svg` by `gui/web/scripts/render-app-icons.ts` (`apple-touch-icon.png`
  at 180px, 192px and 512px PNGs; the mark sits inside the maskable circle).
  The manifest omits `start_url`, so a review link added to the Home Screen
  opens that link. The files live under `/assets/`, which the relay already
  maps to `/r/{token}/assets/`.
- **Add to Home Screen hint.** In an iPhone or iPad Safari tab
  (`navigator.standalone === false`, touch points, `display-mode: browser`;
  `utils/homeScreenHint.ts`, so desktop Safari and the Home Screen app stay
  quiet), Home shows one 96 px card at the top of Recent from the second visit
  on: "For full screen, tap Share (the iOS share glyph before the word),
  then Add to Home Screen." as one sentence, and a 44 px close button.
  Home counts its visits per device (`localStorage` `sharecut.homeVisits`),
  and the close button is remembered on the device
  (`sharecut.homeScreenHintDismissed`), both read and written through
  `utils/storage.ts`, so blocked storage only means the card never shows.
  The card never shows inside a project: there is no banner in the shell.

Short touch screens (at most 40rem tall with a coarse primary pointer, a phone
held sideways) compact the editor:

- Touch lanes drop from 104px to the 72px compact lane (`LaneFit` `touchShort`
  in `timeline/timelineMetrics.ts`), whatever the saved fixed height, so three
  or more fit. The lane does not follow the stage height, so the drawer opening
  or closing never resizes lanes under a finger. **Fit tracks to window
  height** (Commands and shortcuts) still fills the stage. The one exception
  (#4947, such as two tracks at 852 x 269 in Safari): when two or more tracks
  would not all fit at 72px but would at 64px or more, the lanes shrink so each
  is whole, and a folded frame's header trims from 49 to 45px if only that makes
  room (`shrunkShortLane`, `timeline/shortLaneFit.ts`). Where the Script sits
  under the lanes (a folded stacked frame), "fit" means the whole stage body, and
  while the lanes are shrunk the Script pane is not drawn: **Script focus**
  opens it, and **T**, the Tools sheet's Script toggle, **Find**, **Fix text**
  (F2 or the verb) and Review's **Open in Edit** on a word do the same. Nothing
  else opens it: a resize, rotation or return to Edit never does, even with Find
  left open. (A **Find** or **Open in Edit** from another stage acts once the
  words have loaded.) A focused text field in the Script keeps the pane until it
  loses focus. Otherwise the lanes keep 72px. With large text the lane is 3.25rem
  (`shortTouchFloorPx`), so the 2.75rem identity chip and its meter stay whole
  (104px at a 32px root); a shrunk lane never goes below that either. Where large text
  leaves nothing to shrink and two or more tracks fit at it only without the
  Script (two tracks at 844 x 390 with 175% or 200% text), the lanes keep their height and
  the Script pane is not drawn, opening the same ways. On the phone, track headers switch to the 56px avatar-only form;
  off the phone, from 150% text the Edit stage keeps the default header
  (see Large text in the Edit stage below), and a sideways pane at least 50rem
  wide keeps the full 10.5rem header so the name still reads beside M and S.
- The marker lane keeps its 24px row when nothing is marked, so the corner
  cell above the track headers (the Snap magnet) stays 48px; the clipping row
  is added when there are clip flags.
- The tablet timeline row takes all spare height and the tool rail keeps its
  own (`grid-template-rows: minmax(0, 1fr) auto`), with 2px of block padding
  (`@container app (max-height: 40rem)`).
- A fresh session without a saved collapsed-panel preference uses adaptive
  layout. On a tablet with a coarse primary pointer in landscape at most
  35rem tall, panels stow and give their row to the timeline. The transport's
  **Panels** button opens them through `layout.default`, with the accessible
  name **Show editor panels**. Automatic stowing has no overlaid drawer handle
  and does not save `sharecut.tabsCollapsed`. Above that height the panels
  return. An explicit panel or layout command ends adaptation for the session.
  The saved collapsed preference remains binary, and entering the phone shell
  keeps its existing reset to default. See [Responsive shells](gui-viewer.md#responsive-shells).
- **The phone shell's Inspector is the sheet in either orientation (#2294 W3a).** The
  side column of #1696 is gone: `useInspectorColumn`, the column placement of
  the Edit stage's Inspector and its `e2e-compat/inspector-column.spec.ts` are
  deleted (decision `D-inspector-sheet-no-column`). The Edit stage mounts one
  `InspectorHost` (`stage/edit/InspectorHost.tsx`): the Inspector sheet with the
  Action bar as its dock on the phone shell (up to 767 px wide, `PHONE_MAX_PX`)
  held either way, and a card beside the selection on the tablet and desktop
  shells; a wider phone held sideways is the tablet shell, and gets the card except for a Viewer or Commenter link, which gets the Listen layout (see Phone guest Listen). A timeline target on the phone opens the Inspector sheet at
  half height with the Action bar as its dock (the peek strip and the compact
  drawer are gone, #2294 W3c2b). `BottomSheet`'s generic `placement="column"` and its frame rule remain
  until the legacy bodies go (W3c).
  At the half detent (`data-detent="half"`), the sheet takes at least 18 rem
  capped at `92% - 4rem` (`max(50%, min(18rem, calc(92% - 4rem)))`), and
  `inspectorSheetMath.ts` (`detentHeight` / `settleDetent`) uses the same floor
  so drag settle matches CSS. Taller phones (`390×844`) stay at `50%`, while
  narrow/short phones (`320×640`, `320×568`) keep the selection name and at
  least the first two fields wholly inside `.sys-inspector-scroll` without
  scrolling while leaving timeline room below `full` (`92%`).
  At the full detent, the grip hit area starts at the sheet edge and the
  scrolling surface reserves that same target height for it.
- **A volume-envelope point leaves its lane in view (#1694, #1714).** An
  `envelopePoint` selection opens its **Time** and **Level** in the Inspector:
  the card beside the point on the tablet and desktop shells, which does not
  shrink the timeline, and the phone sheet. On the phone the sheet does not
  shrink to leave a lane band; the timeline scrolls the selected point clear
  above it (`useKeepTargetClear`). At most 24rem tall (914×331, and a
  667×375 phone, 23.4rem) the ruler, the marker rows (chapters, comments,
  social clips) and the header column's corner cell stay pinned together at
  every height, so a header always sits level with its lane and the corner
  cell (ruler plus marker lane) pins exactly what the lanes pin; a touch-only
  user scrolls a lane's name clear of them to tap it (on the phone, its avatar
  twice) and open its details. The **Solo on · Clear solo** chip lives in the
  corner cell, so it stays pinned too. The point's **Time** and **Level** are two Scrub
  rows with the help text visible, and **Remove** sits below them; Playwright
  asserts both on a short landscape phone and on a tall iPad slot (1194×834,
  1024×768). Each change saves at once as one undo step (`setEnvelopePoint`,
  `commands/envelopes.ts`), so there is no draft to lose when the phone and
  tablet shells swap on rotation. One save per track runs at a time, and the
  fields are read-only while it is in flight. A failed save, including a
  refused stale baseline, stays in the sheet as an alert; a stale one offers
  **Reload points**, and a time already taken offers **Select the point
  there**. The sheet root pads its sides with `env(safe-area-inset-left/right)`
  so nothing sits under the notch or Dynamic Island held sideways; Playwright
  cannot emulate those insets, so only a real iPhone proves them.

Measured in Playwright WebKit with the iPhone 17 Pro Max descriptor, the touch
grammar on and the timeline maximized (px of lanes above the rail or the peek strip, which #2294 W3c2b removed;
2-track demo, so capacity is usable height over lane height). The After column
was measured again after rebasing onto main with the edit modes (#1154), and
its strip-closed rows once more after rebasing onto the #1161 navigation work,
when the rail's Select/Blade track grew 6px to hold its 44px buttons (the
strip then covered the rail, so its rows did not move; round 9 moved the strip
above the rail, see below); the strip shows a tapped clip's name and span:

| Viewport | Before: lane, usable, capacity | After: lane, usable, capacity |
|---|---|---|
| 838×390 sideways, Safari bars | 104, 211, 2 | 72, 228, 3 |
| 838×390 with the strip open | 104, 151, 1 | 72, 187, 2 |
| 932×432 sideways, Home Screen app | 104, 253, 2 | 72, 270, 3 |
| 932×432 with the strip open | 104, 193, 1 | 72, 229, 3 |
| 440×763 portrait, Safari bars | 104, 550, 5 | 104, 544, 5 |

Portrait gives up nothing. The first round's Undo and Redo wrapped to a second
rail row at 440px and narrower (498px usable, 4 lanes). Now the pair is a
non-wrapping unit and **+ Track** and **Import** give way on a rail at most
40rem wide, so the rail stays one 67px row at 440, 390 and 360px.

At large text the rail stays one row too (#1347). A rail narrower than 23rem,
which is every phone at 200% text, keeps its tools in `.editing-tool-rail-tools`
and scrolls them sideways instead of wrapping them into rows that eat the lanes.
The tools sit in their own box so the scroll does not clip the Undo and Redo
hint, which hangs from the rail above it. `reachability-sweep.spec.ts` holds the
rail to one row at every boundary cell.

On a coarse pointer the track-row clip-light clear sits below the lane's meter,
not up over the Solo button above it, so a tap on Solo's lower corner no longer
reaches Clear clip light. The Add track row, the Listen **Open all** link, the
track sheet's Name, Speaker and Role fields, the Range fields and track checkboxes all hold the 44px floor (`e2e/touch-floor.spec.ts` sweeps phone, tablet and landscape and names the dense-target exceptions); a native `select` takes it
as `block-size` because WebKit ignores `min-block-size` on one. Transcript
**Find and replace** rows wrap their controls on a
coarse pointer so landscape panels do not overflow (#1433). The sheet back buttons
hold the floor too (#1445). Controls
keep their DOM, form and disclosure state. On touch, in a window under 40rem tall
(`@container app`, so large text counts), the Script scrolls as a whole
with the list keeping at least 16rem, so its chrome does not cover the rows beneath
it. `e2e-compat/reachability-sweep.spec.ts` sweeps
the Script and the Prepare stage whole at every cell. The envelope point's Time and Level, the effect on/off switches and the comment composer's
fields and track picks hold the floor too, and the same sweep measures them (a seeded
track for the first two, the Review queue on tablet and desktop, and the Review stage on a phone,
for the last).

In short windows with a fine pointer, Transcript uses less vertical spacing around
its content and hint.

Round 9 (#1181) moved the peek strip above the tool rail after an Undo tap could
nudge a pending edit. Issue #1205 then moved the shared Undo and Redo controls
into the compact inspector header; that drawer is retired (#2294 yf), and Undo
and Redo now stay in the App header, which the phone Inspector sheet never
covers. They use the same authorization, unavailable-action feedback and
`history.undo` / `history.redo` command path as before.

`e2e-compat/phone-chrome.spec.ts` checks at least two whole 72px lanes at 932×432, Undo and
Redo on both shells, and a page that never scrolls under the shell, in
Chromium and WebKit. A real iPhone check remains for the
Dynamic Island side in landscape.

Phone chrome is **≤767 CSS px**; a handheld phone held sideways is wider than that, keeps the tablet shell, and gets only the guest Listen layout (see Phone guest Listen). DevTools device-mode / CDP viewport override can leave the CSS viewport at tablet width while the OS window is narrower — hard refresh does not clear that; clear the override (or set 390×844) before judging the phone frame.

## Segment library on Home and in a sheet

Home shows the saved segments after Recent: a list of 44 px rows on a narrow Home (`HomeView` picks `list` below `PHONE_MAX_PX` and `table` above it), a real table on a wide one. Each row has Play (one shared audio element, started from the tap, `preload="none"`) and More (Remove from library, which asks inline with Keep focused). Settings has a Segment library row that opens the same list in a full-detent bottom sheet on a phone (`SegmentLibrarySheet`, mounted by `HomeScreen` and `dawApp`). Controls are `--touch-min`, names wrap under 200% text, and the page never scrolls sideways (`e2e/segment-library-iphone.spec.ts` checks all three at 390 px and at 320 px with 32 px root text). **Export and import** (`system/importSheet/BundleImportHost.tsx`, `BundleImportButton.tsx`, `ImportSheetFrame.tsx`, `useStagedImport.ts`, `segments/SegmentImportPreview.tsx`, `useSegmentImport.ts`, `exportSegment.ts`): More has Export as file (a readable row only), which fetches the file and opens the share sheet (the file keeps the ShareCut type the server sent) where `navigator.canShare({files})` is true on a coarse pointer, else downloads it through an object-URL anchor; closing the share sheet is a cancel, any other share refusal (it needs a recent tap and the file is fetched first) falls back to the download and the status line says the file was saved instead. The item is host only and ignores a second tap while it prepares. The list claims every file drag (so a drop never navigates away) and matches the `.sharecutseg` or `.sharecutkit` extension, `.zip`, the zip type or a ShareCut type. Import is one 44 px native button above the list (and in the empty library, so the first kit can be imported with no kit listed) behind the host's one hidden `<input type=file accept=".sharecutseg,.sharecutkit,application/vnd.sharecut.segment+zip,application/vnd.sharecut.kit+zip,application/zip">` (the sheets' Choose another file opens the same input, so it works with no list on screen), because the picker still needs the explicit accept list (the document types below cover Open in, not the picker). It takes either kind of file: `classifyBundle` decides by the extension first and, for a zip with another name (a phone's `name (1).zip`), by the entry names in its central directory (`kit.json` is a kit, `segment.json` a segment), without uploading it; a file that is neither is refused before any upload with a toast ("That isn't a segment or kit file") and opens no sheet. One `BundleImportHost`, mounted by `HomeScreen` and by the Segment library sheet, owns both imports and also takes a segment or kit file dropped anywhere on the page through a `document` listener (host only, one file at a time, ignored once a nearer target has claimed the drop, refused only while a file is being checked, uploaded or added, so a waiting preview or an error is replaced by the next file; audio is left to Home's own drop, and a drop that mixes one bundle with audio imports the bundle and the sheet says the audio wasn't added, unless the bundle itself was refused; Home listens whenever the Segment library sheet is closed, even with the list hidden). A chosen file is uploaded as the raw request body and opens the preview in the shared `Sheet` (a bottom sheet on a phone, a centered card elsewhere): name, kind, length, Play of the staged clip (`audition.ts` takes a URL override), one outcome line and Add to library and Cancel in the footer (48 px, the footer rule). On a phone too short in rem to pin that footer (large text on a small screen), the two buttons sit in the body instead, right under what names the file (the outcome line for a segment, above its card; the name and counts for a kit, above its entries), and share a row when their words fit, so they are on screen when the preview opens. A second file is refused only while one is being checked, uploaded or added (the host serialises the segment and kit sheets and drops a waiting file of the other kind), Cancel, Escape and leaving the screen cancel the waiting file, a refused file shows the service's message with Choose another file (the footer Close of the error and unchanged sheets is named "Close import" so it differs from the header Close), and focus returns to the element that had it before the sheet opened, else to Import, the Kits heading or the main region. A toast left from an earlier add is cleared when a preview or error sheet opens, so it never covers Cancel or Add to library (`e2e/kit-import-phone.spec.ts` hit-tests Add to library at 320 x 568 at 200% text). After Add a toast says what the commit did and the list reloads with the row marked (`data-new`, `useSegmentLibrary.reveal`). Guests see none of it. `e2e/segment-import-export-phone.spec.ts` checks segment import and export at 390 x 844, 320 x 740 and 320 x 568 at 200% text. **Open in ShareCut** (`system/importSheet/OpenBundleHost.tsx`, `desktop/openBundleQueue.ts`, `api/inbox.ts`, `openImportSignal.ts`): the document types in `ios/project.yml` are what lets Files, Mail and AirDrop offer ShareCut for `.sharecutseg` and `.sharecutkit` files (`.zip` is not claimed). The Tauri app (not a browser tab, not a guest) mounts one more `BundleImportHost` from `App.tsx`, next to `OpenProjectFileHost`, with `listening={false}` and a feeder that reads each file the native host queued (`window.__sharecutOpenBundleQueue`, drained at mount and on `sharecut:open-bundle`; each item `{id, name, size}` is validated and taken once per id, and an item taken but not yet finished stays outside the component, so an unmount and remount offers it again; after a reload or an engine restart the native host queues again the newest 16 files it handed this run whose inbox copy can still be fetched and is under an hour old, so a held or transiently failed file comes back, [desktop-packaging.md](desktop-packaging.md)) with `GET /api/import/inbox/{id}`, deletes the inbox copy once any hold clears and the file is handed off to `choose()` (not while held) — or when the file is refused (over 256 MiB) or fails with a permanent non-404 4xx refusal, while transient failures (network errors, timeouts, 408, 429, 5xx) and 404 leave the inbox copy intact with no `DELETE` — and passes the file to `choose()`. The holds are checked again after the read: a file fetched while a sheet opened or a take was armed stays in memory, is not read again (unless the host remounts, which reads it again by id), keeps its inbox copy until the hold clears, and opens then. Unmounting aborts the read, and so does a read still unfinished after 120 s (it counts as a failure: "couldn't be opened", the inbox copy stays intact and the next file goes on). A file over 256 MiB is refused before it is read, a 404 says the file "can't be found" and any other failure that it "couldn't be opened". The sheet opens over the current screen and never navigates. One sheet at a time: every `BundleImportHost` (Home, the Library sheet, this one) holds a shared signal while it checks, uploads, previews or adds a file, and the feeder keeps a queued file, rather than dropping it, while any host holds it or `desktopCloseGuardArmed()` is true (a take; it says "Finish the take, then your file will open." once and retries every second). An add by this host announces `sharecut:library-changed`, which `useSegmentLibrary` and `useKitLibrary` consume to read again, so Home and an open Library sheet show the new rows (`e2e/open-bundle-phone.spec.ts` checks this at 390 x 844 and 320 x 568 at 200% text, from Home and with an episode open). With no opener to return to, focus goes to the main region. Styles: `styles/partials/segment-library.css`.

**Kit import** uses the same Import button and the same sheet frame (`kits/KitImportPreview.tsx`, `KitImportEntries.tsx`, `useKitImport.ts`): the preview shows the kit's name, one outcome line ("Adds {name}", "Adds as {name} v{n}", "Already in your library, with new segments to add" or "Already in your library"), the segment counts and the entries in kit order, each with its kind, length, where it goes (At start, At end, At 1:20), its note and a New, New version or Already there chip. There is no Play, because a staged kit has no audio route; the list scrolls inside the sheet and its rows wrap and stay at least 44 px. A kit that is entirely in the library has Close only. A busy library, a full disk or a failed write (`kit_busy`, `kit_no_room`, `kit_write_failed`) keeps the staged file and says how many segments landed ("Added 1 of 2 segments. Choose Add to library to finish.", summed across tries, and the success message counts them across tries); Add then commits the same token, as it does after a dropped connection. If the file expired the error still says how many segments are already in the library. Each entry whose `segment_id` landed (from `segments_added`) shows as Already there in the kept preview, decrementing counts once per distinct segment. A commit that fails with no code, or a dropped connection, also keeps the preview with the retry notice and the count so far; any other coded refusal drops the file and shows its message with Choose another file. Both lists are read again after any add, even a partial one. Only a 413 or a `payload_too_large` code reads "That file is too large to import here."; a dropped connection says the connection dropped, a refusal that names the server's staging file shows the chosen file's name instead, and a reply that is not JSON gets a plain message. Focus starts on the primary button and returns as for a segment. `e2e/kit-import-phone.spec.ts` checks it at 390 x 844 and 320 x 568 at 200% text. Styles: `styles/partials/kit-library.css`.

Save as segment is a More row in the Edit Action bar that opens `SaveSegmentCard` (`stages/edit/SaveSegmentCard.tsx`): the same component is an anchored 20 rem Dialog on desktop and the bottom `Sheet` on a phone, mounted once by `SaveSegmentHost` in `dawApp` from `chrome.saveSegmentOpen`; its controls are `--touch-min` on a phone. `e2e/save-segment-phone.spec.ts` checks the touch targets and the missing sideways scroll at 390 px and at 320 px with 32 px root text. Insert segment is an Action bar item at the playhead and a More row for a clip or range; it opens `InsertSegmentCard` the same way (`SegmentCardFrame` is the shared frame, `InsertSegmentHost` mounts it from `chrome.insertSegmentOpen`) with a list of 44 px radio rows (the first tap on one scrolls the sheet body to the placement choice, so its reason is not left below a long list; the choice is bottom-aligned, or top-aligned when it is taller than the body; a keyboard pick, arrow keys and later picks do not scroll), the placement choice (Move the rest later, Play over the episode; 44 px radio rows; a music segment starts on Play over the episode, every other segment on Move the rest later), a Position select, a preview and Insert. `e2e/insert-segment-phone.spec.ts` checks the touch targets, the preview, the own-lane default and request and the missing sideways scroll at 390 px and at 320 px with 32 px root text. The dock holds as many verbs as its start slot measures (five before the first measure and in tests) and folds the rest into More in bar order, so on a phone with only the playhead set Insert segment sits in the dock after Export when it fits, and with audio on the clipboard it folds into More at 360 and shows in the dock at 390. See [Segments § Studio](segments.md#studio-notice).

**Kits section** (`kits/KitLibrary.tsx`, styles `styles/partials/kit-library.css`) sits below the Segment library on Home (left out when there are no kits, no error and no readable segment to build one from) and under a "Kits" heading in the same sheet (with a one-line empty state). Host only; a guest never fetches `/api/kits`. Rows are lists at every width, at least `--touch-min` tall, with More (Edit kit and, for a usable kit, Export as file) as a visible 44 px button, never hover-only; names and the server's problem text wrap under 200% text. Export is offered exactly when the row is `usable`; the file is named by the server's `Content-Disposition` (`<stem>.sharecutkit`, built from the kit id, fallback `<id>.sharecutkit`). A kit that is not usable keeps its row with a warning chip, the problem and a line that it cannot be exported (until its segments are back, or until the problem is fixed when none is missing), and offers Edit kit when the segment library is available, so missing entries can be repaired; a damaged kit is named "Unreadable kit" with its id and problem and has no More. The list is read again whenever the sheet opens. **New kit** is a 44 px button above the list (host only, shown when the section is, so Home offers it with segments and no kits) that opens the New kit sheet (`kits/KitEditorSheet.tsx`): a bottom sheet on a phone, a side sheet on a desktop. It holds the name, the kit's segments in order (each row has a Start or End switch, Move up, Move down and Remove, all 44 px, and a Version selector (Latest by default, or a saved version); the row wraps under 200% text; an intro starts on Start and every other kind on End, a kit holds at most 32 segments and its name at most 200 characters), and the library's readable segments with an Add button each; a Start entry after another Start entry gets a note, because Start entries apply in turn and the later one lands ahead. Save kit stays disabled with its reason until there is a segment, and the saved row is marked and takes focus. **More → Edit kit** opens the same sheet prefilled with the saved entries and read-only name. It retains pins, order, notes and exact numeric positions unless the person explicitly changes the position; a changed save stores a new kit version, an unchanged save stores nothing, and a stale draft is refused without replacing it. Existing episodes keep their copies. `e2e/kit-new-phone.spec.ts` checks it at 390 x 844 and at 320 x 568 with 32 px root text. `e2e/kit-library-phone.spec.ts` checks the touch targets, the export and the missing sideways scroll at 390 x 844 and at 320 x 568 with 32 px root text, and that the sheet still scrolls to the last kit row (guests are covered by unit tests: no kit request from Home or the sheet). See [Segments § Kits section](segments.md#kits-section-web).

The show kit offer (`stage/frame/KitOfferNotice.tsx`, mounted by `BannerStack`) uses the frame's alert slot, tier `FRAME_ALERT_PRIORITY.offer` below failed and needs-you rows, so it needs no phone layout of its own: the row wraps under large text and **Add them** and **Not now** are 44 px buttons (the slot's `Button`s). The result and **Undo** are a toast. `e2e/kit-offer-phone.spec.ts` checks the notice, Add them, Undo, Not now, the touch targets and the missing sideways scroll at 390 px, at 320 px and at 320 x 568 with 200% text. See [Segments § Studio notice](segments.md#studio-notice).

## Software keyboard and bottom sheets (#1335)

Mobile Safari shrinks only the *visual* viewport when the keyboard opens and scrolls it under fixed elements, so a sheet sized from the layout viewport lost its pinned header, including **Close**, off the top in portrait and after rotation. While any `BottomSheet` is open, `useKeyboardInset` (`gui/web/src/hooks/useKeyboardInset.ts`) reads `visualViewport` and publishes `--keyboard-inset` and `--visual-viewport-top` with `data-keyboard="open"` on `<html>`. `bottom-sheet.css` then fits the sheet slot to the visible area, so the header and **Close** stay on screen and the body scrolls above the keyboard. A pinch zoom (scale above 1) is not a keyboard. When the viewport changes with a field focused inside a sheet, the field is scrolled into view with `focusAndReveal`. On touch input, opening an envelope form focuses its heading rather than a numeric field, so adding a point never raises the keyboard by itself. Commands and shortcuts opened after a touch (it follows the last pointer, so a shortcut pressed then too) focuses Close, not Search, for the same reason; a tap on Search raises the keyboard (#4947). Its rows draw no key hints (Ctrl+1, Esc) after a touch either, since no key presses them; the names and the status line still say what Enter and Tab do.

**What iOS actually does (#1362, proven with a real software keypad on an iPhone 15, iOS 17.5).** With a field focused, Safari shrinks `innerHeight` along with the visual viewport (659 to 441 px) and then pans the visual viewport by `offsetTop` (218 px) to bring the field above the keypad; the root's `clientHeight` stays 659. A hook that reads `innerHeight - viewport.height - offsetTop` therefore computes a negative inset and never opens. The hook takes the layout height as `max(innerHeight, documentElement.clientHeight)`, calls the keyboard open when the visual viewport leaves at least 80 px of that uncovered (and scale is about 1), and publishes `inset = max(0, covered - offsetTop)`, which covers iOS (pan already hides the top part), Android (`innerHeight` constant, `offsetTop` 0) and the iPad. The non-compact half sheet scrolls as a whole, so with the keyboard open `bottom-sheet.css` pins `.bottom-sheet-chrome` to the sheet's top (`position: sticky`) and `focusAndReveal` reveals fields below it: the scroller's visible bottom is `top + clientTop + clientHeight` of its own box, not the sticky-adjusted top plus its height, and a field keeps a `--space-3` scroll margin above the keyboard. The simulator hides the software keypad when a hardware keyboard is connected; to see it, set `AutomaticMinimizationEnabled` to false for `com.apple.keyboard.preferences` in the device's defaults and relaunch Safari (restore it afterwards). Proof on the PR head: iPhone 15 portrait, light and dark, with Time focused and the keypad up, shows the sheet header and **Close** on screen and the field above the keypad, and tapping **Close** closes the sheet; on iPad Pro 11 (iOS 17.5) the keyboard does not move `innerHeight` or `offsetTop` (`--keyboard-inset` 340 px, `vvTop` 0) and the same fit holds. Landscape on the iPhone simulator is driven with a throwaway XCUITest runner that sets `XCUIDevice.shared.orientation` (the Simulator rotate shortcut needs accessibility access that automation lacks); the landscape keypad proof of the Inspector column, which #2294 W3a replaced with the phone sheet, is below. The landscape envelope sheet (#1694) is proven in Playwright with `--keyboard-inset` and `data-keyboard` set by hand, not with a real keypad: with the keyboard up the sheet fills the visible slot. The Inspector column (#1696) answers the keypad differently: with `data-keyboard="open"` it is `position: fixed` with `grid-area: auto` and takes the visible band, `--visual-viewport-top` down by `--visual-viewport-height` (published by `useKeyboardInset`), on the inline end (`bottom-sheet.css`). **Proven with a real keypad (fix round 1).** On an iPhone 15 Plus (iOS 17.5, 932x430) and an iPhone SE (667x375), held sideways, the keypad shrank `innerHeight` (347 to 131 and 325 to 119) and Safari scrolled the page by the visual viewport's `offsetTop` (216 and 206). The first version set `inset-block` from `--visual-viewport-top` and `--keyboard-inset` and left the shell's `grid-area` on the column: the shell is a size container, so Safari resolved the offsets against the column's grid cell, which put the column at the left edge, 52 px low, and on the Plus collapsed it to about 21 px (visual viewport 122 at `offsetTop` 98, `--keyboard-inset` 127). With `grid-area: auto` and the band from the visual viewport itself, both phones show the column on the inline end at exactly the visible band (Plus rect 575,0,298,122 with Close at 817,8; SE 411,0,256,119 with Close at 611,8), with the title, Close and the focused Source start field above the keypad, and **Close** works with the keypad up. Screenshots and the measured rects: `podcast_mcp-session-state/trails/1696/live/fix1-*`. Playwright pins the same arithmetic with hand-set values, including the shrunk-`innerHeight` shape (`e2e-compat/inspector-column.spec.ts`). **Status strip (fix round 2).** With Safari's chrome collapsed after a rotation to portrait and back, the visual viewport can reach the shell's bottom edge (Plus: `innerHeight` 205, visual viewport 205 at `offsetTop` 142, `--keyboard-inset` 0, shell 347 tall at y -142), and the tablet shell's status strip, which stacks above the column (`--z-shell-chrome` over `--z-sheet`), painted over the lower 49 px of the column and the focused field. The shell now publishes `--column-floor` (the home-indicator inset, plus `--status-height` on the tablet shell, `responsive.css`) and the column's `block-size` is `min(--visual-viewport-height, 100% - --visual-viewport-top - --column-floor)`, so it ends where the strip begins whatever the layout height is. Proven on the same Plus after rotating to portrait and back and tapping Source start with the real keypad: column 575,0,298,156 (the strip starts at 156), Close at 817,8, the field at 592,104,88,44 clear of the strip, and Close works; the SE (667x375, no strip) still takes the whole band, 411,0,256,119. Screenshots and measured rects: `podcast_mcp-session-state/trails/1696/live/fix2-*`. `e2e-compat/inspector-column.spec.ts` pinned the geometry with hand-set values and failed without the clamp; the column and that spec were removed in #2294 W3a. The landscape envelope sheet (#1694) is still proven only with hand-set `--keyboard-inset` values, not a real keypad. Rotating a phone from the column to the sheet inside one shell (SE 667x375 to 375x667) keeps the typed draft and the focused field on a real device; iOS closes the keypad when the field's DOM node moves, so the field keeps focus and its caret but the keypad needs a tap. A rotation that also crosses the phone and tablet shell (Plus 932 to 430) swaps the whole shell and still loses the draft. After a rotation Safari's chrome left the page offset by 50 px for under a second on the SE; a longer offset of 3 to 20 s (83 px on the Plus, 50 px on the SE) was seen later (#1761). `useViewportPan` (`gui/web/src/hooks/useViewportPan.ts`, mounted in `StudioShell`) publishes a pan that no keyboard, pinch zoom or focused field explains as `--viewport-pan-top` and `--viewport-pan-height` with `data-viewport-pan` on `<html>`, and on the touch shells `layout.css` gives the fixed shell that top and height, so it and the fixed children inside it sit in the visible band. Body-ported phone bottom sheets add the pan once to the frame’s measured header inset. Other body portals retain their existing placement. The first touch ends the pan. Safari starts and ends the pan without a `visualViewport` event in some frames, so after a viewport, focus, orientation, visibility or pointer-up event the hook re-reads once a frame while a pan is engaged and for 1.5 s after, writes only when the pan changes, and goes idle after that (#2126). The pan can still show for one frame when the compositor paints the new offset before the page has read it. No transform is used: portaled menus place themselves from `visualViewport.offsetTop` in layout coordinates (`anchoredPlacement.ts`), and a transformed body would count the pan twice. Scrolling the page does not help: `scrollY` stays 0 while Safari holds the offset (measured on the Plus and SE).

iOS Safari also zooms the page when a focused field's computed `font-size` is under 16px, and `useKeyboardInset` reads that zoom as a pinch and stands down (#1354). So under `@media (pointer: coarse)` every `input`, `textarea` and `select` is at least `1rem`. `--font-size-field-min` is `0rem` by default and `1rem` on coarse pointers (`theme/tokens.css`). Field rules size text through `--font-size-field`, `--font-size-field-small` or `--font-size-field-current` (a field that keeps its surrounding size), which are `max(<size>, var(--font-size-field-min))`. A new field rule that sets `font` or `font-size` must use one of them (or `--font-size-review` / `--font-size-heading`, both at least 1rem); `tests/test_css_policy.py` fails otherwise, and `e2e-compat/touch-field-size.spec.ts` checks the computed size in WebKit. Never block zoom with `maximum-scale=1` or `user-scalable=no` in the viewport meta; that removes accessibility zoom.

## Menu popover support

Menu panels use the Popover API (Chrome 114, Firefox 125, Safari 17.0 on iOS 17
and macOS). `ui/Menu.tsx` selects native mode only when both `showPopover()` and
`hidePopover()` exist. Native panels stay beside their trigger and enter the
browser top layer. Without both methods, the menu portals the same panel into
the trigger's `ownerDocument.body`; it omits the `popover` attribute and uses
`position: fixed`, `ui/anchoredPlacement.ts`, and `--z-menu`. The body portal
escapes clipping and containing blocks between the trigger and panel. It keeps
the trigger's computed `--menu-item-min-block-size`, including the transport's
named-container touch size and the phone modifier-footer size. Native Tab order
is unchanged; fallback Tab and Shift+Tab leave relative to the trigger because
the portal changes document order. `--z-toast` stays above fallback menus, and
native menus keep the toast ordering in
[design-tokens.md § Top layer](design-tokens.md#top-layer).

## Phone: five stages + one sheet

```
┌─────────────────────────────┐
│ App header                  │
├─────────────────────────────┤
│ STAGE CONTENT (flex)        │
├─────────────────────────────┤
│ Player bar                  │
├─────────────────────────────┤
│ Record | Prepare | Edit |   │
│ Review | Deliver            │
└─────────────────────────────┘
     ↑ selection → BottomSheet
```

| Stage | Content | Primary jobs |
|-------|---------|--------------|
| **Record** | Launcher with live-take status; the host room state is held in `DawApp`, so a take survives stage switches | Capture |
| **Prepare** | Import, pipeline jobs, vocabulary | Get audio ready |
| **Edit** | Timeline surface (playhead that starts at 0 and holds the center once passed; Ferrite lane gutter; eye popover) and Script surface (transcript), switched by an icon pair | Spatial edit, word fix, suggest cut |
| **Review** | Queue (guests: Comments) | Guest review and comments, approve or reject edits |
| **Deliver** | Export (dock), output pages (spec; today one page with Export and the Listen link) | Readiness Fix |

Guests see only the stages their role allows (`stagesForRole`): a Commenter or Viewer link is Review alone and has no Stage bar, and an Editor link has three stages (Edit, Review and Deliver, so the phone Stage menu shows Deliver). In the spec, Deliver lists its outputs in the order Episode file, Chapters, Listen link, Show notes and feed, Clips; an Editor sees Episode file, Chapters, and Show notes and feed.

A tapped tab on the phone's tab bar highlights first, and the stage switches
just after the next frame paints (after 1 s if no frame is drawn). A press or
key that comes sooner runs the switch before it is handled.
`aria-selected` moves with the stage, not with the highlight (`StageBar`,
`ui/afterPaint`).

The header wraps its controls when one row cannot hold them (a phone-shell header at 20rem and under), which happens at Safari page zoom 200% on a phone and at 200% text, and it grows with the wrap so the stage content starts below it. At 20rem and under (`useNarrowHeader` in `AppHeader.tsx`, recomputing on host resize and root text-size changes), the right-side controls (people, Invite, and Commands and shortcuts) fold out of the bar into the header's **More** overflow menu (or **Stage menu** when folded) while the **Project menu** stays reachable in the header alongside Undo and Redo. The Player bar never wraps: it stays one row of `--player-height`, which is 112 px at 200% text. The status text (when its room runs out), the text of a Following or Solo pill and the Following detail (capped at 18ch, 13ch and 16ch, each counting its "Following ", "Solo " or "· " label) are cut short with an ellipsis, and the pill's tooltip keeps the whole text. The bar has fixed container rules and, on top of them, measures itself. The fixed rules do not wait for the measurement: at 60rem and under the status text beside an Audio error is hidden visually; at 50rem and under a Status pill shows only its glyph (the text is hidden visually), the Following detail is removed and, in an Audio error, a host's Comment is removed; at 40rem and under the skip buttons and the "/ total" are removed; at 22rem and under Stop following and the speed button are removed and the Following, Updating mix and status pills, the text of the Solo pill, the cuts change and the speed reason are hidden visually (their names stay in the accessibility tree; the Solo pill keeps its glyph and its Clear solo x); at 14rem and under the clock is smaller. The skip buttons, Stop following, Original and Edited (A and B) and a host's Comment that these rules remove are in the expanded Player (tap the time on a phone; off the phone, the Expand player chevron that the bar draws only once a control has been dropped), and the Hear modes are in the Hear menu. The Player's A and B button are named Original and Edited (their keys are A and B): the bar shows those words wherever it has room and draws the bare letters at measured level 6, after the Following detail, the Status text, the skip buttons and the cuts have gone and before the speed button, the Hear options chevron and the pills, so a folded phone bar draws letters and keeps the chevron; no container width decides it, and 1280 px at 200% text shows words when they fit. In words the name is exactly "Original" or "Edited" and the letter is `display: none`. At level 6 and above (until A and B are removed at 9) the letter is drawn first and the word is hidden visually (clipped, never `display: none`), so the name is "A Original" or "B Edited" and starts with what is on screen (voice control: "click A"). The title says what the button does and, only where the key works, its key ("Hear the original (A)"): Original with A on Edit, both with A and B on Review, none on Prepare, Deliver or Record (`aria-keyshortcuts` follows the same rule, from `usePlayerProps`). The expanded Player always shows the words. Original, Edited and Comment are no longer removed at a fixed 22rem width. They give up their room at measured levels. The measured fit: `useBarFit` (in `useBarFit.ts`, called by `Player.tsx` for the bar form only) lays it out and raises `data-fit` from 0 until no column runs into the one before it or past either edge of the bar and no status text is cut short. It measures when it mounts and again only when something that can change the fit changes (the sizes of the bar or of what is in it, the pills' text, a clock gaining a digit, the Go to time field opening or closing, the text size, the fonts, the pointer type), not on every render. A write to an attribute of `<html>` other than `style`, `class`, `lang`, `data-theme`, `data-shell` and `data-frame-short` is not watched (a test writes each of those six and one that is not), and one of those that changes no size costs a read of the sizes and no search. `system.css` gives these up in this order, one level each: 1 the 40rem layout (the "/ total" goes and the grid is `auto 1fr auto`), 2 the Following detail, 3 the Status pills' text, 4 the skip buttons, 5 the cuts change, 6 Original and Edited become the letters A and B and the mix Refresh and Retry links go to the expanded Player (the Audio error Retry stays until 10), then the order depends on whether the bar draws a speed button. A bar with one (a tablet's or a desktop's) goes on: 7 the speed button and its reason, 8 the hear options button's chevron, the other pills (Following and Updating mix) and the status with its glyph, 9 A and B go (the Hear options chevron returns), 10 Comment, the Audio error pill and Retry, and the bar's last squeeze: the Hear options chevron a fixed 44 px wide (`--touch-fixed`), the clock in the micro size, no gap between the columns or in the right-hand group and `--space-1` side padding. A bar with no speed button (a phone's, which draws none) goes: 7 the hear options button's chevron, 8 the other pills (Following and Updating mix) and the status with its glyph, 9 A and B go (the Hear options chevron returns), 10 Comment, the Audio error pill and Retry, and the bar's last squeeze: the Hear options chevron a fixed 44 px wide (`--touch-fixed`), the clock in the micro size, no gap between the columns or in the right-hand group and `--space-1` side padding. The Solo pill is not given up at any level: its glyph and its Clear solo x stay, and only its text goes, with the other pills' text at level 3. Levels 1 to 8 give things up in the order a person misses them least; the words outlast the Following detail, the Status text, the skip buttons and the cuts, and the Hear options chevron outlasts the words. A bar from 600 to 900 px at default text, shows no less as it widens (`Player.layout.browser.test.tsx` measures one Following state in 8 px steps); the bar makes no such promise at other widths or text sizes. Hidden things keep a name and another home. The pills a level hides (the cuts change, the Status pills' text, which includes the Solo pill's, Following, Updating mix, a speed reason, the status) are hidden visually, so their names stay in the accessibility tree. The skip buttons (level 4), the speed button (levels 7 and up where a bar draws one, with its reason beside it hidden visually, not removed, so the reason keeps its name) and Stop following (level 8) are removed whole (`display: none`, so they take no focus), and level 10 removes Comment (a guest's too, except a phone Editor guest's, which has the history pair and keeps its Comment at level 10) and Retry the same way, as does a short frame off the phone shell for a guest's Comment (on the phone shell it stays), and hides the Audio error pill visually (its name stays). An octagon-alert badge on the existing expand control indicates the error without relying on color, and the control's name includes the error. The expanded Player (tap the time on a phone; off the phone, the Expand player chevron, a `--touch-min` button drawn only when the bar is 40rem or under, at fit level 4 or more, in a short frame, or in an Audio error at 50rem and under) holds all of them: Back and Forward 15 seconds, the cuts change, the pills with Stop following and Clear solo, the status, a Playback rate, A and B, the hear menu, Comment and Retry. The Hear menu (a long press on B, or a right-click on A or B; under touch a long press on A is refused, because it is hold-to-hear) opens beside A and B when the chevron is hidden. Where the chevron is hidden (level 8 in a bar with a speed button, levels 7 and 8 in one with none), a mouse or keyboard person tabbing to the hidden Hear options trigger reveals it and its focus ring over A and B without resizing the bar, and Enter opens the menu; under touch (`pointer: coarse`) the trigger is removed (`display: none`), not hidden, and the menu is in the expanded Player (the Expand player chevron off the phone, a tap on the time on a phone), or opens beside A and B by a long press on B or a right-click on A or B. An iPad or tablet with a hardware keyboard reports `pointer: coarse`, so it loses the in-bar Tab reveal and reaches the Hear menu through the Expand player chevron (two Tab stops); a screen-reader touch user (VoiceOver, TalkBack) no longer finds Hear options in the bar at those levels and reaches it through Expand player, in the expanded Player. Play and the clock are never given up, and a host's hear menu trigger stays reachable by keyboard (with a fine pointer; under touch it is in the expanded Player): where A and B are drawn the chevron is hidden at level 8 (levels 7 and 8 in a bar with no speed button), and where they are displaced (level 9 or higher, or in a short frame) the chevron is visible, a `--touch-min` box under touch, and the measured fit decides whether the rest fits beside it. Level 10 is the fold. At 360 and 390 px with 200% text, Play and the clock remain visible, with the host's Hear options button and the error badge on Expand player (a guest has no Hear button). Retry and Comment are in the expanded Player with visible labels. The phone Editor's history and Comment retain their existing priority. At 22rem and under in an Audio error (host or guest), the bar has no gap or padding and, at 16rem and under, a smaller clock. Following uses a locate glyph on Play in addition to the color ring; its named pill stays in the accessibility tree at every fit, and shows its text when space permits. Expanded Player pills and disabled speed reasons keep their full labels and wrap at large text. In a short frame (`data-frame-short`: a phone held sideways, or a small phone at large text) the bar is one touch-height row, not `--player-height` (44 to 45, 66 to 67 and 88 to 89 px at 100%, 150% and 200% text), and removes the skip buttons, A and B, Stop following and a host's Comment (the expanded Player holds them) and removes the speed button too, and hides the cuts, the speed reason, the Following and Updating mix pills, the Solo pill's text and the status visually, so they keep their names (the Solo pill keeps its glyph and Clear solo x), keeping Play, the clock, the hear menu and, on the phone shell, a guest's Comment, plus the Audio error pill and Retry until level 10. `Player.layout.browser.test.tsx` and `Player.measureTouch.layout.browser.test.tsx` lay the bar out for a mouse and for touch, for ten named states (`BAR_STATES` in `gui/web/src/test/playerBarLayout.tsx`) at ten widths at default text and four each at 150% and 200% text. It checks that nothing overlaps, that a host's bar always has a hear trigger (A and B, else a chevron of `--touch-min` under touch), that giving up one level less would show a problem (the bar gives up nothing it could keep), that no status text is cut short at the level it picks, that the bar shows no less as it widens from 600 to 900 px, what the bar shows at a few widths (a host at the fold too), the order of the levels, that the cuts keep their name at level 5, the pills at level 8, the words (levels 0 to 5) and the letters (6 to 8), with their names in `PlayerAbWords.test.tsx`, that the chevron outlasts the words under touch, the chevron's level with and without a speed button, measured A/B and Comment below 22rem, at the fold and in a short frame (where the bar removes the skip buttons, A and B, Stop following and a host's Comment), that the expanded Player has the skip buttons (and A and B in a short frame), that a hear trigger is drawn at every level where A and B are not, and that the Hear menu opens beside the bar where the chevron is hidden. Targets stay `--touch-min`, except that the Stop following or Clear solo tap area (the pill X's `::after`, a `--touch-fixed` square centred on the X, drawn under a coarse pointer and in a bar of 50rem and under; whichever pill is rightmost) is a fixed 44 px at every text size, so it does not grow with the text and stays inside the stage frame instead of extending past the bar's right edge (`presence-follow.spec.ts` checks Stop following at 24 px and 32 px root text: a tap 21 px from the X's centre lands, and nothing 23 px away reaches the button). At 50rem and under the bar's right-hand controls sit `--space-4` apart (`--space-1` at 23.5rem and under, and none at fit level 10). This is not pinch-zoom on the timeline. A physical iPhone Safari 200% Aa zoom remains a Mac-simulator check. Phone menu rows use the 44px touch target and omit keyboard shortcut hints.
**The short fold is a measured fit (R-short-9).** `useShortFrame` (`gui/web/src/stage/frame/useShortFrame.ts`) folds the frame when its height is less than the full header, the full Player, the tab bar and the larger of `--stage-stacked-lanes-min` and, on Prepare only and only in a portrait frame (wider than tall frames, such as a phone held sideways, get no Prepare floor), `--prepare-list-min` (22rem, so 352 px at 100% text and 704 px at 200%) together (`frameFolds`, pinned in `useShortFrame.test.ts`). The Prepare floor is read only while the stage is Prepare, from a rem token, so it never depends on the body it is sizing. On a 390x844 portrait phone Prepare does not fold at 100% and 150% text; from about 152% up it does (measured: unfolded at 24.25 px of root text, folded at 24.5 px), and at 200% the list gets about 425 px of the 844 (it had 290) above the pinned hand-off, with the Stage menu in the header where the tab bar was. On Prepare, in a folded frame under 20rem wide, the Project menu is as wide as its icon, which lets the Stage menu share a row with Undo and Redo (two header rows, not three); the other stages' headers are unchanged. The hook lifts the fold, reads the natural heights of `.stage-frame-header`, `.stage-frame-player` and `.stage-frame-tabs` and resolves the lane floor token, then restores the fold in the same task before paint, so the fold follows what is measured (the header's wrapped height, the Player and tab bar heights, the safe area and, through rem tokens, the text size) and has no `rem` or viewport-size breakpoint of its own, though the Prepare floor is a measured size compared with the frame's height and applies only in portrait. Its only observer is the governed `useResizeObserver`. A folded frame sets `data-frame-short` on `<html>` (system.css and stage-frame.css key on it): the tab bar becomes the header's Stage menu, the Edit rows and the corner (zoom, the eye and, off the phone, the Script toggle) become the header's Tools button and its sheet, and the Player is one touch-height row. On a phone the Tools sheet opens at its full detent on a folded frame, so Inspect and the verbs are within reach (the body scrolls inside the sheet where it is still taller than the window), and stays where the person sets it until the sheet changes or closes. The Action bar in the Tools sheet is a wrapping dock (`placement: {form: "dock", wrap: true}`, set by `ToolsSheet`): it does not fold verbs behind More by its measured width, so at 200% text, where the frame folds, a selected word still shows Hear, Fix text and Comment as one tap each, every verb the bar has for the selection, not a measured subset, and the verbs wrap onto extra rows (each keeps its touch size, `--target-dock-button`) instead of scrolling, with the end controls (Show selection, Clear selection) on their own row below. Tools on a folded frame opens full each time it opens; a height the person sets there is the one the Mix, History and Invite sheets open at next, while an untouched full is not carried on, and an unfolded frame is unchanged. The corner folds whenever it would leave the lanes less than their floor (`laneAreaHeight - cornerHeight < lanesMin`), so it never floats over a lane at the floor, as at 844x390. The stacked lanes' floor is capped at the workspace height, so a frame too short even when folded keeps its lanes inside the body, not clipped under the Player. In a folded stacked frame (a tablet-shell phone held sideways, as at 844x390) the lanes take their whole height first and the Script takes what is left: the timeline column sizes to its content (the ruler, the marker row and every lane), so each lane shows whole and its Trim strips sit clear of the Script toolbar at 100% and 150% text, and the Script shrinks to no less than `--stage-stacked-script-folded-min` and stays reachable by scrolling and by the Tools sheet. Where the lanes alone leave the Script its toolbar and a whole line of text, and the **+** row under them would not, the column ends at the last lane and **+** is reached by scrolling the lanes (`fitDrawnLaneHeight`). With more lanes than fit, the lanes scroll and the Script keeps that floor. The lanes give way to that floor, so the Script never runs under the Edit dock or the Player. Where the frame is under 15rem tall (a sideways phone at 200% text), the lanes and the Script share the body evenly instead, unless the Script yields. Where the lanes are shrunk to show every track whole (see the short-screen lane rule above), or text at 200% or more leaves them nothing to shrink and they fit whole only without the Script, the Script pane is not drawn and Script focus opens it. Showing or hiding the Script fits the lanes again. Pinned by `App.styles.test.ts` and `e2e/edit-landscape-lanes.spec.ts`. The phone tab bar's labels stop growing at 5% of the bar's width (`--stage-tab-label-size`, 19.5 px on a 390 px phone, which is about 177% text), so "Record" and "Prepare" keep a gap at 200% text on the stages that keep the bar (Record and Review); the tab icons stay 24 px and only the 44 px targets scale with the text. Prepare's scroller keeps `scroll-padding-block-end` equal to the pinned hand-off (`--prepare-handoff-height`), so a control scrolled or focused to the end of the list, such as the model-need card's Manage and Get, rests above the bar, not behind it. The padding applies only where the bar is pinned (a Prepare scroller that holds it and a frame under 60rem wide); in the wide layout the bar is static. Manage and Get rest above the bar once they are focused or scrolled to, but may start behind it right after a failed Prepare audio, as they did before this change.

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

In a folded nonphone Edit Timeline, `useCompactTrackActions` measures the available lane band after the sticky ruler and marker lane, capped by the Player and visual viewport, against the existing action-row height token plus one lane (`--lane-height`), so a band that holds the row but no lane beside it still moves the row into Tools. Only a track selection moves into the existing Tools sheet when that row cannot fit. Snap stays in the track-header cell and the Player Clear solo X stays direct, with their fixed 44 CSS px touch targets. The phone dock, Script and other selection kinds keep their placement. The period key or palette More opens the same menu through Tools; Escape closes the menu before the sheet. If Tools is already open when the frame grows, its action dock remains until dismissal and the floating bar returns, preserving appropriate keyboard focus without closing another sheet.

**Deliver adds `--deliver-list-min` (20rem) (NEW).** Applies in portrait and landscape (unlike Prepare's portrait-only floor); `.dv-dock` counts as chrome in `useShortFrame`, and the Player is never hidden. On a short frame Deliver folds like every stage.

While `project === null` (progressive load), the frame shows the header and Stage bar with skeleton content and a disabled Player bar ("Loading episode…"). That chrome is not the empty-session Start tiles.

An Edit stage with no tracks (and a link that may import) is one centered drop target and nothing else: a dashed 2 px frame of at most 560 by 320 px (16 px corners) holding a 48 px waveform glyph, the 160 by 96 Import audio and Record tiles side by side and the line "One file per person works best." Dragged audio turns the frame solid accent and the Import tile reads "Drop to add N files". On a phone there is no frame (a touch screen cannot drop files): the two tiles stack at full width, 64 px tall, centered in the content area, and the surface resets to the lanes. The layout ignores the saved Script focus, Script collapsed and Timeline/Script surface flags, and draws no track headers or "+" row, zoom and view corner, Script pane, Action bar or phone dock, Timeline/Script switch, Mix, overview or range fields; the header Tools button is hidden too. Script focus (`Shift+T`, `view.scriptFocus`) is disabled there with the reason "Import audio first." and flips nothing, so the first import never lands in a Script with no timeline. When the Record stage is closed to the link (a guest Editor), the Record tile is disabled and says "Not available on this link". The first track brings the full layout back in one frame and moves focus to the Edit body; removing the last track moves focus to Import audio, on a phone too. The target scrolls inside the body when it is taller than the content area (a 320 by 568 or a landscape phone at 200% text) and is otherwise centered, so its top and bottom stay reachable. The Player bar is also absent while there is nothing to play (`playerPlacementOf` takes `hasAudio`: the project is loading, has tracks, is playing or is previewing a source), on Prepare and Deliver as well; "Import audio to play." stays the reason for Space and for MCP and WebMCP transport calls.

The Start tiles on Home and Prepare hide their key chips when no input can hover (`any-hover: none`), and keep them on a laptop and on a tablet with a pointer.

**Commenting (#1338).** Commenting is the job of a Commenter or Editor review link, so the Player carries a comment-at-playhead control (the bar, the guest card on a tablet or desktop, or the Listen dock on a phone Commenter link; a folded bar hides it for a guest off the phone shell) and Review holds the guest's comments in the Queue (`stage/hosts/useReviewComments.tsx`; a phone Commenter reads them in the Comments sheet): the `Composer` above the card (on Edit the same field opens in place instead, through `stage/edit/EditComposer.tsx`: C, the Player's Comment and the Edit comment verbs keep Edit current, as a popover by the Player on desktop and tablet and as a dock above the Player on a phone that takes the Action bar's dock slot while it is open, with the field and Post pinned at its top, TrackScope and action items scrolling under it within half the viewport height, and Escape keeping the typed text; docked at the foot of the panel (inline in the card when the layout is 30rem tall or less; the keyboard does not count) for an Editor on a phone, above the dock for a phone Commenter) and one `CommentCard` per comment, with no Cut, Keep, Find more or Deliver for a Commenter or Viewer. A guest types, taps the arrow, and the time chip that leads the field shows where the comment lands (the draft that C, the Player's comment button or the first keystroke set, else the selected range, else the playhead; see [timeline-comments.md](timeline-comments.md#daw-viewer)). A guest's Composer carries a **Your name** field above the comment field until this browser knows the name; then it says **Posting as** the name with a **Change name** button that brings the field back focused. The host's Composer has no name field. The post is announced in a polite live region ("Comment posted at 0:12") and in the toast, which docks above the Player bar (above the Listen dock on a phone Commenter link). The name (40 code points at most) is remembered in a guest-only `localStorage` key, which the host never reads or writes; a blank name posts under the saved name, else as **Guest**. A reply uses the saved name or Guest without asking. The field is 1rem so iOS does not zoom in on focus. On a touch screen (a coarse pointer, where the soft keyboard has no Shift) Return adds a line and the arrow posts; Cmd or Ctrl+Return still posts. A Viewer link shows no composer. On a phone a Commenter's composer is not on screen until the dock's Comment button, the transcript selection bar's Comment or C opens it (see the phone guest Listen paragraph above).
A share link never opens the Inspector by itself: a stored or remote selection whose target is gone clears silently, and no tab, host or guest, takes on another viewer's selection (see [session-sync.md](session-sync.md)) (#1339).

A timeline or transcript range opens the same sheet with **Range fields** as its body on the phone and the tablet (`Inspector` renders `RangeFields`; the tablet no longer draws them in the bar under the scrim). The range draft opens the Range fields on every shell, and the one shared draft and range `RangeFields` mount in `SelectionSheetBody` (its `always` prop) serves both. A selected range's sheet carries the **In**, **Out** and **Length** Scrub fields and a **Scope** row of track toggles (`RangeFields`, rendered by the range surface and `rangeSection`). Editing a field commits the range it describes as the new selection; at least one track stays on. While **Select range** is armed, the range is drawn by dragging on the lanes, and the sheet opens for the range draft, and when an agent range is waiting it also carries the explicit **Use agent range on selected tracks** action. The agent range is not adopted automatically. The selected target and saved sheet detent do not change. There are no number inputs, Select range or Cancel buttons. The desktop shell keeps them in the inspector aside, not a sheet. Selection opens a non-modal **half → full** [`BottomSheet`](../gui/web/src/ui/BottomSheet.tsx) wrapping the desktop inspector views. It retains `aria-modal="false"`, Escape, focus restoration, and an interactive timeline background. It has no Tab trap. **Expand** and **Collapse** are icon buttons (maximize and restore) with the same accessible names, and change view size only; these actions and **Close** use the sheet-scoped `--touch-min` floor. Only the compact inspector below swipes.

The shared bottom `Sheet` (`system/Sheet.tsx`) resizes on every drawer detent, whether or not its caller passes `onDetentChange` (#4504). Without the handler the sheet owns its height: `detent` is the starting height, it starts there again each time the sheet opens, and **Expand**, **Collapse**, the grabber swipe and the height slider all work, except in a slot where every detent is the same height, which drops them (see the host Record room bullet below). At large text, when half and full draw at the same height, the drawer offers full as the upper stop. Full also replaces Half where half would not hold a touch row of body, and, under the compact short frame below, on any screen shorter than 27 rem (a 390 x 844 phone at 200% text is 26.4 rem): the compact header and Player leave the sheet a taller slot, which must not bring back a partial sheet on a small screen. The Record room's Comments sheet has a slot of its own and keeps the slot rule. The buttons, swipe and height slider use the same stops. Half returns when the slot grows enough to draw it at a distinct height. With the handler the host owns the height and `detent` wins, as the Invite, Listen, Room and Device sheets do. `fit` sheets have no drawer. **Insert segment** and **Save as segment** keep **Cancel** and the primary in the sheet's pinned footer on the phone, so they stay in view at the default height; on a screen shorter than 40 rem (large text on a small phone) they open full, and below 22 rem the actions sit at the end of the scrolling body instead, because a pinned footer would leave the form no height. A bottom `Sheet` eases its height (`--motion-state`) when it swaps between half and full, from **Expand**, a host or a pushed step and **Back**, under `prefers-reduced-motion: no-preference`: `BottomSheet`'s `animateDetent` sets `data-detent-motion` for the swap and clears it once the height transition has finished, and a grab clears it too. Reduced motion, drag-and-settle, rotation, the keyboard, the first open, the strip and the Inspector sheet land at once.

**Split speakers…** is a track-inspector button, so the same sheet carries it on a phone. It opens Prepare at the Split prompt on that track's Source card. The lanes come back named **Speaker N**, and each lane's Source card has a **Speaker name** field and a **Hear** button to rename and check it.

A timeline selection on the phone shell opens the **Inspector sheet** (design
system 9a; `InspectorSheet form="phone"` in `stage/edit/InspectorHost.tsx`), a
bottom sheet with three detents: the **dock** (at least 4 rem: the Action bar and any disabled reason, with room for the reason to wrap above the controls when text is large relative to the available width), **half**
(50%) and **full** (92%). It opens at half, or at full where half does not
fit the lanes (a phone held sideways, a small portrait phone at large text);
there the dock is dropped at full so the fields get the room. Where even the full sheet would be under 8.75 rem tall (large text on a phone held sideways), the Inspector takes the whole screen as a dialog with one header row (name, **Undo**, **Redo**, **Done**) instead of a sliver. At 200% text and above it does the same on any screen shorter than 22 rem (a 320 x 568 phone), however tall the compact short frame leaves the slot. The dock is the
Action bar: the selected object's short name on the left (96 px at
most). On the phone dock the grip above it, which exists at every width and is the
one control named "Inspect" for assistive tech, draws an up-chevron over its bar
as the cue that the Inspector rises from it (the desktop and tablet dock form
draws no grip chevron). Where the name block has room beyond the verbs and the
scope chip (at least 3.5 rem, never taking a verb's place), the name also
carries its own up-chevron: one target of at least 44 px (a short name such as
"guest" is padded to 44 px) that stops at its own box and opens the Inspector; a
tap hands focus to the grip first, so closing the Inspector returns focus to the
named control. The cue is chosen again from the measured width every time, not
remembered: while the room past the verbs and the chip holds at least 3.5 rem
the cue stays and the name shortens (with an ellipsis) to the room left, even
a pixel short of the cue's natural width; the cue is dropped only when that room
falls under 3.5 rem, and comes back as soon as a width has room. A single
selected word keeps its scope chip untouched and is named by its text behind a dot (filled for a
confident word, hollow for a low-confidence one) only where the verbs and the
chip leave the room, by the same rule on the phone and in the desktop and tablet
dock (where a short window with the Script beside it shows "delighted" with its
cue next to the chip instead of "Word"); elsewhere the dock shows the chip as
before. As many 48 px verbs as its start slot measures (icon over a 10 px label; More counts one, an A/B pair two, and the slot width less the scope chip when there is one, while the shrinkable selection object is not counted), folding the rest into **More** in bar order and never the primary or an end control (the static five-slot budget holds only before the first measure and in tests). At 390 px a pending edit shows Hear A, Hear B and Keep, and a word four verbs; at 320 px a pending edit keeps Hear A and B and a word keeps three, with Keep and Comment, or Fix text, in **More**. At the dock detent the header and its Close are inert, so **Close** ends the dock instead: it hides the sheet, keeps the selection and returns focus to the opener, while dragging the sheet down past the dock still clears the selection, except a committed range, which stays selected (#3505). While the sheet is dragged the dock has no Close. A
verb that opens fields (Fix text on a chapter, Adjust bounds, Fade, Move to
track) raises a sheet resting on its dock to half and focuses the first field.
The body is the target's own fields as Scrub fields: type a value, drag it, or
step it with the arrow keys; there are no nudge buttons, so the phone has no
one-tap quick nudge.

The grip is a 36×5 pill with a 44 px hit area and the role "Sheet height". Drag
it up to half or full; drag it down past the dock to clear the selection and
close the sheet. The sheet follows the finger 1:1 and, on release, coasts on the
finger's speed to the nearest detent (reduced motion lands it without the
slide). A tap on the grip toggles half and dock (full steps down to half); the
arrow keys, Home and End step it from the keyboard or a screen reader. There
are no Expand or Collapse buttons. The timeline scrolls the selection above the
sheet when it opens and when it changes height, and the Script scrolls the
selected words above it when it opens, when it changes height, and when
another word or range is picked (`useKeepTargetClear`, `--sheet-clearance`), far enough that the selection grips under the last word (1.25 rem) clear the sheet too, wherever the body shows room for the word, its grips and the 8 px gap. Where only the Script header's row is in the way at half (a 320 by 640 phone shows 31 px of Script above the half sheet), the header is not drawn and the sheet's dock shows **Clear** for the selected words; the header, with Find, returns when the sheet is lowered to the dock. It returns while Find is open, it shows a transcript status, or one of its controls has focus, and gives way again when they end: closing Find, or **Update**, with the sheet open then puts focus on the selected word instead of the Find button. While Find is open on the Script, the sheet rests at its dock, also when it is opened then, and the Find bar stays on screen under the Script header. On a short frame, where the header scrolls with the Script, the bar sticks to the top of the Script. Closing Find puts the sheet back at its earlier height, unless the person moved it while Find was open. The full-screen Inspector does not change height. **Clear** in the dock puts focus on the first word that was selected. When the sheet reaches the top of
the Script body, the Script is not scrolled further for it, and lowering the
sheet reveals the word. Undo and Redo stay in the App
header, which the sheet never covers; the sheet carries no history controls.
The saved-edit toast docks above the sheet's grip.
Timeline coach tips stay clear of the actual selected trim handles, reachable
fade corners, floating Selection actions, and Edit corner, even at large text.
If no whole tip fits,
it waits for another qualifying touch.
The Inspector, Action dock's Inspect grip and BottomSheet drawer grabber share
the same grip paint, with at least 3:1 contrast against their actual base or
overlay surface in each theme. Forced colors keep the system ink visible;
the Inspector's hover and drag use the system highlight. Size and hit areas
are unchanged.

An envelope point chosen from the keyboard or added from the create menu while
the track's sheet is open shows its **Level** and **Time** fields in the sheet,
and Inspect opens them; a tap on the timeline, even with that sheet open,
selects as usual. The tablet shell (upright or sideways) and the desktop use the
Inspector card beside the selection, and a touch screen held sideways at 40rem
wide and up keeps the Inspector as a
[column](#browser-chrome-safe-areas-and-home-screen-1077). Decision records:
[touch-editor-decisions.md § Compact inspector](touch-editor-decisions.md#compact-inspector-1051-round-3)
(history; the drawer it describes is retired).

On touch, a direct long press on a fade or trim handle may open Auto precision;
envelope points, pending edges, and chooser chip grabs keep the grammar drag.
**Auto precision** (#1184) then opens a jog pad in the sheet's place when the
target or its neighbour is narrower than a finger, or drags directly on the
timeline when a step is already at least 4 px wide (slower finger motion moves
finer steps). Slide up on the pad to slow the move; **Done** or a tap outside
finishes. The pad shows its one instruction above it ("Drag in the box below to
trim. Slide up to go slower. Tap Done when finished.", "move it" for a fade),
not in a toast over the lanes; a screen reader hears the same sentence. A quick
drag that starts on a selected clip's Trim start or Trim end strip trims at
once, without the hold, so the coach tip "Drag the edges to trim" is true; a
drag that starts on the clip body more than about 44 px inside the edge, or on a neighbouring clip, still
scrolls the timeline. A second finger cancels. Detail: [touch-editor-decisions.md § Auto
precision jog pad](touch-editor-decisions.md#decision-auto-precision-jog-pad-on-touch).

The precision controller owns the trim or fade draft until it finishes or
cancels. Losing the arming handle's native pointer capture leaves that draft
available for the jog pad to preview and save. Direct handle cancellation
affects only the pointer that started its draft.

The compact header uses one vertical spacing at every detent. At
667×360 with 32px root text, the full sheet keeps room below its wrapped
history and resize controls for a complete fade field and label. Native Tab
reveals a fitting label with its field below the pinned chrome. Ordinary
sheets retain their existing header spacing.

Ordinary noncompact modifier inspector sheets and range-armed ordinary noncompact sheets use one scroll owner for their content, including sheet chrome, actions, fields, errors, and audition footer. The content has natural height, so enlarged headers cannot compress a separate field scroller. Scroll to the top to reach **Close**. The phone Inspector sheet keeps its Action bar dock (dock, half and full detents; the grip toggles) outside the scrolling body, where feedback and fields share the body scroller. Desktop modifier inspectors also scroll as one aside; their fields and errors flow with the header and footer. Envelope focus transitions reveal the current control within its sheet or inspector without scrolling the page or timeline. The taller half peek applies to ordinary noncompact modifier inspectors and range-armed ordinary noncompact sheets. The shared BottomSheet variant uses the explicit `bottom-sheet--panel-scroll` panel class for that geometry and whole-panel scroll owner, supplied by the content-owning caller through `className` or `panelClassName`. The ordinary inspector story and pinned-field layout fixture use this variant; the live Edit selection surfaces render through `InspectorSheet`. Do not rediscover the scroll mode through descendant `:has()` selectors: these caused document-wide style invalidation even when no sheet was mounted (#4461). Sheets remain transient with no stacking. Deferred mutation errors across shell remount, Firefox layout CI, and overlapping Approve remain in [ROADMAP.md § Follow-up](../ROADMAP.md#after-the-beta).

**Mix** (the Edit bar's Mix button, or the Edit tools sheet) opens one sheet for hosts and links with `edit`. On a phone it is a non-modal bottom sheet (half detent, raisable to full); on a short tablet or desktop frame the Tools sheet's Mix opens it as a centered modal dialog; view and comment links have no Mix trigger. Rows follow
project order and show lane initials, names, M, S, and saved Volume. M and Volume
save through the existing mix commands. S stays
local for everyone. Shared playback still uses Full mix, as the sheet explains.
While any track is soloed, **Solo on · Clear solo** leads the sheet. Rows of
tracks you don't hear go grey; the initials tile outline is dashed when your
solo silences the track and solid for a saved mute.
Up to 28rem wide (a phone) each row has two lines: the name has its own line
(up to three lines, so near-identical long names stay readable) with the
avatar beside it, and M, S and Volume share the second line, with at least
2.75rem targets. Wider than 28rem keeps one 3.5rem row with the name in its own
column. Many rows scroll together with the explanatory copy. Text
scaling moves Volume onto a third line without clipping controls.

Close and Escape
restore focus to the control that opened the sheet: the Edit bar's Mix button on a phone, or the header Tools button when Mix was opened from the Tools sheet.
Close initially receives focus when the sheet opens. The shared
`openerControl` fallback uses the last clicked control when a browser leaves
focus on the page body or a container around that control. The existing
`e2e-compat/phone-mix.spec.ts` core flow also checks the pointer case where
the Mix button held keyboard focus.
Navigation keeps focus on the chosen nav control. Leaving the stage (`openStage` closes sheets) closes
the sheet; returning to the Mix button
does not reopen it. On a phone, Mix and the Inspector are separate sheets; opening one does not close the other. On a phone, any dialog that
opens over Mix (Export options, say) closes it, and it does not come back. Committed writes continue through the shared
mix queue after closing. A swipe overlay remains deferred.

`e2e-compat/phone-mix.spec.ts` checks pointer opening after the Mix button has
keyboard focus, the initial Close focus, restoration after Close or Escape, and keyboard navigation away from and back to the Edit tab with the Mix button still visible. These
focus scenarios run in the existing core flow alongside its native mix edit
and touch geometry checks.

Inspector sheets keep the timeline interactive behind them: their background scrim is decorative and pointer-transparent, so a phone user can drag a pending edge or tap the ruler without closing the inspector. A blank ruler tap seeks and clears the current selection. Confirmation sheets (such as Find more again) keep a dismissible outside scrim; Close and Escape remain available for both sheet types.

Pending timeline edits use the same lane-wide region on phones. A suggestion's body is at least 24 px wide under a mouse and 44 px under touch (`--target-min`, `--touch-min`, grown around its centre by `pendingHitAreas`); suggestions closer than that split the space at the midpoint between their centres, so their body targets never overlap, and a body stops at the edge of a wider neighbour. Edge handles take pointer input only on the selected suggestion (they stay mounted for the `]` and `[` keys), so a click at the centre of a narrow unselected suggestion selects its body unless a wider suggestion covers that centre. A selected region shows 44px start/end touch targets only when its drawn width is at least 44px and the lane leaves room for both targets. For a narrow region or compact lane, the edge handles stay hidden on touch; choose **Inspect** on the Action bar, which opens the inspector with the Source start field focused. The Action bar carries **Approve** and **Reject** for a split, a mute or a proposal (**Cut** and **Keep** for a suggestion that removes audio, a guest's and an exact range included, and **Shorten** or **Lower** beside **Keep**; **Leave** and **Reject** for a suggestion to leave) on every pending edit a viewer may review (a Viewer link sees no verb for an ordinary suggestion), and the timeline overlay draws no card of verbs, so nothing floats over the lane or adds horizontal timeline scroll. Where the phone sheet has no dock (the compact drawer, the full sheet at a tight height) the sheet body keeps its own buttons (the same words as the bar) and the Start and End fields sit under them. Undo and Redo stay in the App header; the sheet's grip toggles between its dock and half detents. Long recovery messages scroll inside the sheet. Dense unselected cuts reveal a floating label on hover or keyboard focus, and labels follow zoom and responsive layout changes. The Review Queue lists the pending edits that need review, and its Cut all is limited to review-required edits.

Coarse-pointer timeline lanes keep a minimum height of 104 canvas pixels, matching the compact header floor already used by the phone timeline. A short screen (a phone held sideways) is the exception: lanes drop to 72px so at least two whole lanes fit at 932×432, and to no less than 64px when only that shows every track whole (see [Browser chrome](#browser-chrome-safe-areas-and-home-screen-1077)), and the hit router's crowded-target chooser resolves the tighter targets. The Seam diamond sits in the top gutter and is the one roll target; its hit box is 44 px square and a long press arms the roll.

On phones, Pipeline step parameters open in the shared modal Dialog. Escape and
Close dismiss it and return focus to the selected step; Tab stays inside the
dialog. Tablet and desktop keep the parameter form inline. An open modal dialog
holds every app shortcut (`ui/modalGate.ts`), as the native `confirm()` did:
Escape closes the dialog and does not also clear the selection, and Mod+Z,
Space or Delete do nothing behind it, so an in-app confirm over the Inspector
neither undoes nor removes anything while it asks. An open Inspector sheet also
holds Escape: `overlayOpen()` skips keymap `edit.clearSelection`. Every `Dialog` is a bottom sheet on phone and tablet (a tablet sheet keeps a
42rem measure) with its primary pinned in the footer; the People list on the
phone More sheet is a `Menu` behind a "People · n" button.
Inspector dismiss still clears a clip selection, but a committed range
stays selected, since swiping the sheet away is a cancel (#3505). A remounted Inspector
sheet stays under a still-open non-modal and does not steal focus from
a docked Cut anyway button. A new sheet still takes Close after deferred
first-entry focus.
Typing, Tab and Enter inside
the dialog stay native. A modal can hand on named shortcuts; the Record room
hands on C for a live marker. On close, focus returns to the control that
opened it (`ui/pressedControl.ts`: the focused control, or the one just
clicked, since Safari does not focus a clicked button).

### Feedback toast

Single pending-edit **Approve** and **Reject**, from either the inspector or
the Action bar, answer with "Approved 1 pending edit" or
"Rejected 1 pending edit" (**Leave** answers with the server's summary, such as
"Applied 1 leave."; one that applied nothing says "Nothing was applied" with no Undo) and the command's guarded toast **Undo** when an edit
changed. A zero-effect reply says "No pending edits were approved" or
"No pending edits were rejected" without Undo. A queued send keeps "Still
sending." without Undo. A refused structural edit does not announce
approval before the decision completes; confirmed approval then uses the same
result feedback and guarded Undo.

The app toast (`feedback/FeedbackToast`) has one message, optional guarded Undo
("Undo all" when folded edits share the toast), and explicit Dismiss. Compact composition puts its host first inside the same
scrolling body as the fields. The pinned header stays outside that scroller.
The compact half and full detents keep the same outer height with or without
feedback. Dismiss removes the card without changing the detent height or lane
room. In a compact toast (region 14 rem or narrower) the message keeps at least
one line and Dismiss is at least 44 px, growing toward the touch minimum only as
far as the 25svh cap allows. Where the cap is shorter than one line plus 44 px,
such as a landscape phone at very large text, or a portrait phone at 300% text with an Undo button, the toast scrolls inside the cap and Dismiss is reached by scrolling.

On the phone, floating feedback clears the visible Edit dock and the full
**Inspect** target above it. When the Inspector takes over the Edit actions,
the hidden dock drops out of the calculation and the sheet's visible controls
set the floor.

On the phone Deliver page, the card rests above the pinned **Export** button
when that spot covers neither the pressed control nor a field. At large text the
pressed Copy can leave no such spot, and the card then covers Export until it
clears or is dismissed.

Feedback and a full native label can exceed the available body height at large
text sizes, so ordinary body scrolling reveals them in turn rather than sharing
a reserved row. Field focus reveals the control and its complete label below the
pinned header when the label fits in the bounded body. A saved edit preserves
the focused or just-pressed control. Undo, Redo, resize and Close stay fully
visible and on top before and after feedback, field focus and body scrolling.

`FeedbackToast` moves one stable portal container between this body and its
ordinary floating host. The same `Toast` card keeps its six-second timer (ten
seconds when it offers Undo),
focus and hover pause, disabled-Undo pause, Dismiss and history freshness.
A presentation-boundary intersection observer pauses expiry whenever the card
is clipped by its actual ancestors. Toast retains the remaining visible time
through every pause and host move. An oversized card stays paused while the
user scrolls through its message and actions. Host changes do not restart the
timer or remount Undo. Closing the phone Inspector
sheet returns feedback to the floating host, which docks above the sheet's grip while it is open.
An intentionally focused Undo or Dismiss keeps its native identity when the
phone and tablet inspector hosts remount. Sheet entry focus yields to that action. Dismissing it, or this tab's own
undo removing or disabling Undo, or another client's edit removing it, returns
focus to the current usable inspector Close, whether the card sits in the sheet
or floats above it. A selection that arrives from another client or the agent
is not this person's navigation: it swaps the sheet, and the focused action
moves with the card. A sheet that remounts behind an open modal stays below it and does not
take focus from it; when that modal closes and its own return target is gone,
the sheet's Close takes focus. A host move that drops a focused action without
a blur, such as into a modal-covered or stowed host, resumes the toast timer.
The person's own selection, project, or outside-control navigation cancels the remembered
action.
On a tablet or desktop, where History is a modal dialog, the toast stays
usable over it: its buttons press, Tab reaches them, and History stays open.
While the toast shows, the dialog ends a gap above the card
(`--toast-dialog-room`, measured by `feedback/toastDock`), History's menus stay
above it, and nothing behind the dialog moves the card. A confirm opened over
History covers the toast again.
Other workflows retain the existing floating dock. Placement uses the actual
card's horizontal footprint. Comment fields, the latest pressed control and Play
affect vertical placement only when they intersect that footprint. A desktop
comment composer beside the card does not lift it (`feedback/toastDock.ts`,
#2221).

The trim handles and fade corners of a selected clip take the same protection as comment fields, on every frame, so the card rests above or below that lane, over the header on a short screen if it has to. Where no position is clear, it keeps its resting spot.

On phones the dock measures bottom chrome (the tab bar, or the Player, which is
the Listen dock on a phone Viewer or Commenter link), the host Record room's dock
(the toast rests above it, with the Comments sheet closed or open at any detent),
the latest pressed control and the comment composer. When the resting spot only reaches into one of them by
less than the gap under the card, the card slides down into that gap, so Copy link at the foot of the Deliver
page does not push the card into the middle of the page. Otherwise, when a clear position fits, the card moves above the
pressed control (Play, say), or below when there is no room above, on a short phone such as 320x460 where the
dock spot would land on Play (#1960). Its full-sheet fallback can cover scrolling
content in those other workflows. If the floating card covers the lower edge
of a phone Sheet's body and there is a whole touch row plus the gap above it,
the body gains temporary bottom scroll clearance so the last action can scroll
above the card. Dismiss or expiry removes that clearance: an in-range scroll
offset stays, and at the extended tail the browser clamps to the natural end.
This does not move the card, change the sheet detent, or move its pinned header
or footer (#3787, `e2e/share-undo.spec.ts`). Desktop and ordinary tablet feedback
rests above the status bar.

On every shell, visible parts of the comment composer, the
guest name field take protection priority when
they intersect the card's horizontal footprint. The dock moves the card above
or below them when a clear position fits, including above the top chrome when
needed (#2199, proven at 844x390 and 390x340 in
`e2e/comment-toast-clearance.spec.ts`). These viewport tests do not establish
native software-keyboard, visual-viewport panning or Safari behavior.

If no clear position fits, the existing resting fallback can cover a control.
At 320x300, the measured 62 px failure card cannot fit in the 53 px band between
Play and the comment composer (#2221). Dismiss the card or enlarge the window
before using the covered control.

Compact half and full detents keep the same outer height when feedback appears.
The shared body scroller exposes feedback without taking more timeline room.
At enlarged text in short slots, the existing minimum chrome height can leave
no ruler or lane room. Feedback does not change that baseline. Native focus
outlines inside compact controls use an inset offset, so fitting controls and
labels retain their painted indicator at the body clip edge. The detent range
continues to show focus on its visible grabber. Floating feedback also pauses
its clock when the whole card is outside the viewport or clipped.


Regression checks assert header reachability before any recovery scroll at
every compact detent. They measure feedback and all active controls and native
labels against the viewport and every overflow ancestor, then compare their
visible intersections. Ordinary body scroll must expose feedback actions when
they cannot coexist with a focused field. Feedback's own actions are checked
for target size and hit ownership separately. Time and Level changes each prove
complete saved arrays through Undo and Redo. The no-feedback drawer retains the
ordinary lane measurements.

### One selection surface table

`gui/web/src/inspector/selectionSurface.tsx` holds `SELECTION_SURFACES`, a table keyed by every selection kind (`range`, `transcriptRange`, `clip`, `pending`, `applied`, `track`, `chapter`, `social`, `comment`, `envelope`, `envelopePoint`). Each entry supplies the inspector `body`, and the screens where the selection opens the sheet (`screens`). A tapped word is a one-word `transcriptRange`. `Inspector` (the desktop aside) and `SelectionSheetBody` (the sheet on the phone and the tablet) both render from it, and `useInspectorOpen` (`stage/edit/useInspectorOpen.ts`) holds the one open rule: the phone and the tablet each name the screen they show (the phone's mode, the tablet's layout) and open on Inspect (I, the Inspect verb or a double-click on a clip: `inspectorKey` in the store, derived from the selection so a new selection, Esc or Close shuts it) for a selection whose kind lists that screen, or on an armed **Select range** with its draft on every shell; the desktop's card follows the same Inspect rule. Selecting alone opens nothing: the Action bar (`stage/edit/EditActionBar.tsx`) carries the verbs, floating on the tablet and the desktop and docked above the Player on the phone. A new selection kind that is missing from the table fails to compile.

The sheet body is the same on both touch shells: the Range fields (In, Out, Length, Scope) once a range or a range draft exists (the draft opens on every shell; the `always` prop on the shared `RangeFields` mount in `SelectionSheetBody` serves the draft and the range), then the selection's inspector. On the tablet, a session region keeps the **Range fields** in the sheet for every selection kind that does not already contain a selected range. The controls remain in the sheet at every detent, above the inspector. The transport bar keeps one copy only on the desktop shell. This keeps the agent's range out from behind the sheet scrim, where the tool rail cannot arm **Select range** (Ledger on #1445). `selectionSurface.test.tsx` covers each selection kind and checks whether agent-range adoption applies. `e2e-compat/selection-sheet-zones.spec.ts` checks that the sheet shows its rows and leaves the commands to the Action bar. `e2e-compat/reachability-sweep.spec.ts` measures every interactive element at the boundary sizes and text scales (see [testing.md](testing.md)).

### Selection sheet: inspector and Action bar

A selection sheet holds the selection's inspector and nothing else. Its commands live on the Action bar, docked under the sheet on the phone:

- A single transcript word offers Copy in the bar's More, including on a view-only share link, and a clip offers Cut as a bar verb. Transcript and timeline ranges use the shared Play/Cut/Mute/Comment/Export sheet, with capability reasons on disabled actions.
- A track offers Remove on the bar and, in More, Level, Move track up and Move track down. Level opens the track's details with focus on its Level field (drag it, or use the arrow keys; it opens no keyboard), so a touch user reaches the level the compact header leaves out; with two tracks selected it is disabled with the reason "Select one track to set its level". A direction that does not exist stays in the list, disabled, with the reason "This track is already first." or "This track is already last.". Remove runs at once and the toast offers Undo.
- View-only guests do not see edit actions.

Example: Clip selected gives Cut on the bar and its clip rows in More. Fades and Ripple delete remain clip-inspector controls, and Seek join and Play across join are rows under the sheet's More section.

In Timeline, **Select range** arms touch selection on clip bodies and empty
lanes. The In, Out and Length Scrub fields with the Scope toggles offer precision without dragging.
Trim/fade/join/envelope handles retain priority. Editors apply range edits and live Commenters (without a published review version) create
pending range proposals; Commenters on a pinned link can select Script words to comment only (no Suggest cut or mute), and Viewers keep the five actions visible with disabled reasons (or no Script selection).

### Feature → home map

| Old home | Phone home now |
|----------|----------------|
| Listen hero (play, time, scrub) | Player bar on every stage but Record, and only while there is audio to play or the project is loading, tap the time to expand the Player (a tablet or desktop bar's time is a Go to time field, and its Expand player chevron appears only when the bar has dropped a control); a phone Viewer or Commenter link has the Listen dock instead, which does not expand. A Viewer or Commenter guest and passive listening land in Review (an Editor guest lands in Edit) |
| Mode nav (Listen, Timeline, Text, More) | Stage tab bar: Record, Prepare, Edit, Review, Deliver (`stage.*`, Mod+1 to Mod+5). Edit holds the Timeline and Script surfaces behind a waveform and text icon switch; selection and playhead carry across |
| Comment / Fit | Comment at the playhead in the Player (the bar, or the dock on a phone Commenter link); Fit in the Edit corner |
| Track headers (Mute, Solo) | Lane gutter tap (the whole 56px rail; the avatar is the affordance) selects the track and shows its dock; tap the avatar of the track selected alone again, or **Inspect**, for the track sheet (**M**/**S** toggles and the saved **Volume** fader; drag the Volume envelope layer for envelopes). The mix sheet adjusts all tracks without changing selection. The phone rail shows the avatar only (its ring shows the playing level); there is no touch drag to reorder, so reorder with the track sheet's Move up and Move down. On a tablet with a coarse pointer the header's **M** and **S** are 44px touch targets like the track sheet's (#1028) |
| Timeline overlays (layer chips) | Eye popover in the Edit corner |
| Inspector | Selection sheet |
| Transcript tab | Edit → Script surface |
| Comments | Review queue (comments are queue items), and the comment field (above the card for a host, docked at the foot for an Editor on a phone (inline in the card when the layout is 30rem tall or less; the keyboard does not count), opened from the dock's Comment button or the selection bar's, above the dock, for a phone Commenter) |
| History | Edit → History sheet (right-click or long-press Undo, or open it from Commands and shortcuts) |
| Queue / Tighten | Review queue |
| Pipeline | Prepare |
| Commands and shortcuts (`/` or `?`) | The header's Commands and shortcuts button (magnifier); the host's Project menu row of that name at any width; the More or Stage menu row of that name when the header folds; the Settings row of that name in a project; `/` and `?`; opens as a bottom sheet, on Close after a touch (tap Search to type) and with Search focused after a mouse or pen |
| Theme | Project menu → Appearance (guests: an Appearance button in the header, or in the header's More menu when the header is narrow, or in the Stage menu when the frame is folded) |
| Show other people's pointers | Settings → Collaboration (host). A guest, who cannot open Settings, has the same checkbox row under Collaboration in the menu that holds their Appearance choice: no new button |
| Status bar chips | Stage bar badges (Review count, Prepare running or needs you, Record live, Deliver ready); **Mix out of date** is the Player bar mix ring (**No mix yet** when nothing is rendered), and a new empty project stays fresh |
### Gestures

Touch gestures for common actions, listed in the **Gestures** group of **Commands and shortcuts** (on a device with a touch screen; in a project it lists the gestures this link can use here, and on Home the Home gestures). Each gesture is a non-interactive row, not a command: it is skipped by the arrow keys and Enter does nothing. Two-finger tap is Undo on a phone, in a project, for hosts and Editor links; it is ShareCut's own shortcut, not an iOS system convention; the app header shows Undo and Redo, with both moved into the Player on phone Editor links. The Edit stage has the History sheet. Pinch zoom remains available, and it never edits: a second finger on the timeline cancels any one-finger drag or press in progress without saving it and puts the selection back ([decision](touch-editor-decisions.md#pinch-never-edits-1051-round-4)). Timeline editing follows the [touch input grammar](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing): one finger moving scrolls and never edits (except a quick drag that starts on a selected clip's Trim start or Trim end strip itself, which trims at once; a tap in the strip's 44 px zone, at most a third of a narrow clip, acts as a body tap, and only a selected clip has the zone), a tap selects, a long press arms a target (the chooser when targets crowd) and only an armed target drags, along its own axes, with a brief detent at each soft boundary; a long press on a movable clip's body, away from its handles, arms the clip, which then moves in time within its lane and bumps at the session start; a long press on empty timeline space opens the create menu (split here, comment here, add chapter here, record here on the host, add volume point on a lane, and paste when the clipboard has audio), with each row the link cannot run left out ([round 4b](touch-editor-decisions.md#touch-grammar-round-4b-1051)). Every timeline target kind's touch, drag and key behaviour comes from one contract, `gui/web/src/timeline/inputContract.ts`. Visible command routes remain available for the shipped gesture shortcuts; the Gestures group lists only shipped gestures. Remaining non-drag edit alternatives are tracked in [the touch-editor decision record](touch-editor-decisions.md). Gesture thresholds (hold time, touch slop, click-versus-drag distances, drag detent, drawer swipe and flick, ghost-click window, double-tap gap, swipe distances and drag cap) live in one module, `gui/web/src/hooks/gestureConstants.ts`, which every gesture reads. The hold is 500 ms and a held finger may drift 10 px, after iOS's long-press defaults (0.5 s, 10 pt) and inside Android's (400–500 ms, 8 dp touch slop); the module cites the platform sources. Long-press selection varies by target (clip, comment, or transcript word), so it is explicitly exempt from a single command ID; each target keeps its existing selection or correction action.

- **Long-press** on a Script word (a tap only places the caret and seeks, with no dock): a hold followed by a drag selects a word range (one finger moving before the hold scrolls, a second finger cancels), and a double tap opens Fix text. The selection handles at both ends of the range, and Shift+Arrow, extend or shrink it by a word, so the gesture is never the only route. The Action bar's More row Mute (Restore ignored words once the range is ignored) ignores the range's words for a host; an editor's Mute mutes the range instead. A timeline touch selects a clip only on a tap and never while scrolling (see [touch-editor-decisions.md](touch-editor-decisions.md#touch-target-chooser-1051)), so clips have no separate recognizer and a hold never reselects or collapses a multi-selection. Movement, cancellation, and a second finger (even on an element that stops propagation) abort it. It fires on release and consumes the synthesized click; a press whose click never arrives is flushed by the next pointerdown rather than dropped. On coarse pointers, transcript words set `user-select: none` / `-webkit-touch-callout: none`, and the native context menu is suppressed while a press is armed, so the OS selection UI does not claim the hold. Physical iOS/Android verification is still required; CDP touch in CI does not trigger native selection.
- **Script margin buttons**: the speaker and time buttons are at least 24 px tall (`--target-min`) and 44 px by 44 px under a coarse pointer. Words stay as tall as their line, because a taller region would take the neighbouring line's taps.
- **Double-tap word**: the first tap seeks immediately (no added latency); a second tap on the same word within the double-tap gap opens Fix text (the first tap still seeks; on desktop a double-click selects the word and a triple-click selects its sentence; a single tap or click only places the caret and seeks). The Script body sets `touch-action: manipulation` so browser double-tap zoom cannot eat the second tap. Both paths submit through `submitWordCorrection` (`gui/web/src/transcript/wordCorrection.ts`), so they cannot drift.
- **Word correction from a gesture is scoped to that gesture**: it opens Fix text inline in the Script pane (no sheet); a selected range survives it when the correction keeps the word count and the numbers of the run's words (the follow keeps a respelling in place); a phrase Fix that merges selected words clears it. Gestures only open Fix text for a host or an Editor link with hydrated words — a Commenter or Viewer link and unhydrated transcripts have no Fix text. A Commenter link that may select a range (it can suggest, or comment on a pinned review copy) selects the word with a double-tap and a tap seeks; a Viewer link selects nothing, and a tap seeks.
- **Resolving a comment** is the **Resolve** verb in the Review queue (host only): the action-bar button, or on a phone a swipe right on the queue row, which runs the same verb. A swipe left does nothing on a comment. The Comments panel's own swipe-to-resolve is gone. Resolving shows an Undo toast (`Resolved comment at <time>`, shown through the shared feedback toast and spoken once by the shell's status region, 10 s auto-dismiss like every Undo toast, paused while a mouse or pen hovers it, while focus is inside it, or while Undo is disabled by another pending comment change; touch contact does not pause it). Only the latest resolve has a toast: resolving another comment replaces it. **Undo** reopens the comment and moves keyboard focus to the Review stage (including when the browser blurs Undo to the page body while it is disabled during the reopen request); reopening from the card's **Reopen** button still works after the toast is gone or was replaced.
- In the **Review** queue, selecting a comment shows its thread on the card. Open in Edit on a pending edit selects it on the Edit stage; Inspect (I or the bar's Inspect) opens the Inspector.

The Review stage panel owns its scroll area so the Undo toast stays reachable while
the queue scrolls. Closing a focused toast returns focus to the panel with
`preventScroll`. Browser regressions cover desktop and phone in both themes,
plus one Chromium and WebKit phone flow. They measure Dismiss separately from
Undo because removing or restoring a row can change list layout. Physical iPhone
and iPad Safari checks remain pending.

Two-finger Undo is active only while a project is loaded and the shared Undo command is available. Its recognizer yields to timeline pinch/rotation and rejects delayed, moving, or cancelled contacts so zooming does not also undo an edit.

| Gesture | What it does | Where / who |
|---------|--------------|-------------|
| Two-finger tap | Undo | Phone, in a project, host or Editor link |
| Pinch | Zoom the timeline | Wherever there is a timeline: host and Editor links, and any link on a tablet or desktop |
| Hold a clip or handle, then drag | Move, trim or fade it | Host and Editor links |
| Hold where items overlap | Choose which one | Wherever there is a timeline |
| Hold empty timeline | Open the Create menu | Where there is a timeline, for a link that can edit or comment |
| Hold a word, then drag | Select a range of words | Host, and links that can select a range |
| Double-tap a word | Fix its text | Host and Editor links |
| Double-tap a camera shot or overlay | Open its details, as **Inspect** does | Host, on the timeline of a project with video |
| Swipe right on a comment | Resolve it (an Undo toast follows) | Host, in the Review queue |
| Swipe right on a suggestion | Do its main action | Host, in the Review queue |
| Swipe left on a suggestion | Keep or skip it | Host, in the Review queue |
| Swipe up on a Review card | Later. On a card taller than the screen it scrolls first | Host, on a phone |
| Hold a project (Home) | Open its menu | Home |
| Swipe left on a project (Home) | Show Remove from list | Home, on the row layout |

## Wireframes (ASCII)

### Phone — Review (the old Listen)

```
┌─ Project   save   ↶ ↷   1 avatar +2 ┐
│ Queue                                 │  ← Review (one section)
│ ● 04:12  “level feels low”            │
│ ○ 11:02  “cut cold open?”             │
├─ Player: ▶ 12:34   Original Edited ──┤
├─ Record | Prepare | Edit | Review | Deliver ─┤
```
### Phone guest — Listen (Viewer and Commenter links)

If the shared audio on a live review link is unavailable, the frame shows
the recovery message and **Retry** above the Script. The automatic Role hint
waits until the alert clears. The Role button still explains the guest's access.

```
┌─ Project title            ◉ ☾ ⌕ ┐
│ reference  0:02                   │
│ my uncle was delighted for …      │
├───────────────────────────────────┤
│ ▢ 15  Claude · 0:03 Cut candidate… ⌃│  ← comments row (Comments list)
├───────────────────────────────────┤
│ ▁▂▅▇▅▂▁▂▅▇▅▂▁  overview strip      │
│ 0:05   Cold open   1:00           │
│ ☰   ↺15   ▶   ↻15   [▢ Comment]   │  ← Listen dock
└───────────────────────────────────┘
```

### Phone — Timeline (fixed playhead)

```
┌─ Play  12:34 / 58:39  [Fit] [⋯] ──┐
│ (layers and scale: the eye popover)            │
│ ┌─ref│░░░░░░░░░░░░░░░░░░░░░░░░░░ │ │
│ │gue│░░░░░░░░░░░░░░░░░░░▼░░░░░░ │ │  ← slim sticky gutter + CapCut ▼
│ └────┴───────────────────────────┘ │
│         drag timeline to scrub    │
├─ Record | Prepare | Edit | Review | Deliver ─┤
│ ┌ sheet: track / Pending cut ─ X ┐ │
│ │ M · S · Volume / Approve       │ │
│ └───────────────────────────────┘ │
```

The timeline loads with time 0 right after the track headers and the playhead on it, with no empty gap, even though that is left of center (#1707, Caleb's call of 2026-10-17; it replaced the always-centered line of #385). The playhead is the line at its true place in the view. Playback moves it right until it reaches the center, then holds it there and the timeline scrolls under it (the usual follow behavior). A drag moves the content and the time by the same amount, so the playhead stays where it is under the finger. The time column is padded by half the time viewport before 0 and a whole viewport after the end (`--timeline-lead`, `--timeline-lead-end`; `fixedPlayheadLeadPx`, `fixedPlayheadEndLeadPx` in `gui/web/src/utils/timelineViewport.ts`), so a scrub can put any time under the playhead wherever it sits. The pads are only reached by scrubbing past an end; a load, a seek, a fit and playback never show them.

- **Logical scroll.** Store `scrollLeft` is logical: time × zoom from the column's left edge, down to −lead. A load starts at 0. `TimelineView` converts at the DOM edge (`logicalToDomScrollLeft` / `domToLogicalScrollLeft`), and the scroll before 0 is dropped when the view unmounts.
- **Where the line sits.** `fixedLineOffsetPx`: the playhead's time × zoom minus the scroll, kept inside the time viewport. The line (`FixedPlayheadNeedle`, `--timeline-fixed-line`) is drawn there, so it reads the transport time at all times.
- **Follow.** `FixedPlayheadRecenter` scrolls only when the playhead passes the center or leaves the view, never to a scroll before 0, and does nothing for a session that fits the view. Mounting the Timeline tab follows a playhead that moved while it was away.
- **A selection made on the Script.** Switching to the Timeline while paused seeks the playhead to the start of a selection the Script made, when that start is not already in the view (a plain seek with no surface tag, so it makes no request of its own). While playing it does nothing, and a Script word tap already seeks, so it adds no second seek. Playback or a seek elsewhere since the selection retires it, so the switch never pulls the playhead back from where the person listened.
- **Seek is instant.** A seek (ruler tap, jump, Stop) writes the scroll in the same frame, with no animation: the playhead goes to the center, or stays left of it near the start (`followScrollLeft`). A scrub is also an audio seek, but the view is already where the person put it, so the recenter skips that revision.
- **One measurement.** The scroller's time viewport (`clientWidth` minus the header column, the same source as fit commands, zoom anchoring and presence) sets the fit, the lead pads, the line and the center math. A `ResizeObserver` on the scroller and the header column only triggers a re-measure, and the fit reruns only for a new width or session length. A classic scrollbar's gutter therefore can't shift the line. Fixed-playhead scrollers reserve no empty gutter, because Chromium shortens the scroll range by the gutter width and the end became unreachable.
- **The session end is geometry.** A fixed-playhead canvas is exactly the session (`fixedPlayheadCanvasSize`), even below fit zoom, and the largest scroll (`maxLogicalScrollLeft`) puts the session end at the left edge, so scrubbing stops at the end and the end pad shows beyond it; nothing is written back during a drag or fling.
- **Only a person's scroll seeks.** Fit, recentering and follow writes are programmatic; a late scroll event that lands on the last written position is their echo. A person's scroll moves the time by exactly what it moved the content, sub-pixel moves included, so a slow drag does not drift from the finger.
- **Resize preserves navigation.** A browser clamp before the new columns are measured does not seek or stop Follow. Once measured, DOM and store scroll agree with the available range. A pan constrained by tablet layout is restored on phone return unless deliberate navigation, a seek, Fit, project switch, playback movement, or the end of its recording preview has replaced it.
- **Recording preview can extend the pan range.** While a take is recording or paused, phone users can pan past the saved-media end to see its provisional needle. Panning in that visual-only range leaves the saved-media playhead and seek bounds unchanged. The scroll handler and follow use one saved-end check with the line position from before the pan. That pan remains visual-only through pointer zoom, viewport resizing, unrelated renders, and leaving and returning to Timeline. An explicit seek, playback movement, project switch, or Fit ends the retained visual-only pan and uses the existing follow policy.
- **Zoom.** Fit starts at time 0 with the whole session in view, the playhead at its place in it. Command zoom (menu, keys) keeps the playhead's time and its place in the view, and never opens a gap before 0. Pinch and Ctrl+wheel, claimed anywhere on the timeline except the track headers, keep the time under the fingers still within the session, and the playhead takes the time now at its place in the view. The correction completes before paint, so the needle does not display the previous time at the new zoom.

Lane identity is a sticky gutter beside the waveforms (same scroller; `headerSlot` into `TimelineView`), identity first, following praised mobile editors (BandLab, GarageBand, Ferrite): in the narrow rail each lane shows the track's avatar (28 px, in the lane color, with a ring that follows its live level), the lane color on the rail edge, and speaker-first clip labels with readable durations (for example, "Avery · 17m 26s", falling back to the track name when no speaker is set). A tap on the rail selects the track; a second tap on the avatar of the track selected alone, or **Inspect** in the dock, opens the track sheet. **Mute/Solo** and the saved **Volume** fader live in that sheet (same commands as the desktop header and inspector); envelopes stay on **Volume envelope** (drag a point, then edit time/value in the inspector). Do not put a mixer strip in the 3.5rem gutter.

**Arrange density** follows the timeline pane via `@container timeline` on `.timeline-area` (Every Layout Container escape hatch), not `window.innerWidth`:

| Pane inline-size | `--header-width` | Header chrome |
|------------------|------------------|---------------|
| Phone shell, or pane `< 30rem` | `3.5rem` (a pane under 30rem in the Edit stage at 150% text and up takes the compact form below) | Avatar-only header: the 28 px avatar with its level ring and the lane color; the name stays the select button's accessible name; speaker or track identity moves onto clip labels; no grip (Menu → Move track up/down) |
| else | `10.5rem` (root token) | Default header: avatar, name, Mute and Solo icons and the Scrub field for the saved level (hidden under a coarse pointer and in a lane shorter than 4rem) |

In either form, select one track and choose **More** → **Level** to open its details with focus on the Level field.

Headers stay `flex-wrap: nowrap` beside the time Reel — Sidebar’s wrap-when-narrow would stack identity above lanes (the bug we avoid). Shell mount (phone four-mode vs tablet/desktop) still uses `useViewportClass`; only rail width and mixer chrome follow the container.

On tablet and desktop, a timeline pane below 30rem keeps the avatar visible and hides the track name and mixer controls; the Edit stage at 150% text and up shows the name beside the avatar there (below). The track name remains available to assistive technology.

**Large text in the Edit stage (#5061, finding 9-A).** From a 24 px root (150% text) `useLargeTextLayout` (`stage/edit/useLargeTextLayout.ts`) marks the Edit workspace `data-text="large"`; a rem container query cannot tell that text from default text in a narrow pane. The hook re-reads the root size when the workspace, the corner, a lane or a one-rem probe resizes, so a text-size change drops the marks even when nothing else moves. In a pane of 30rem or more (a 2560 px wide screen at 24 px, for example) the header is the default one at its full 10.5rem, with Mute and Solo, as at 100% text. Only in a pane under 30rem, which was the avatar-only form with Mute and Solo already hidden (a 1280x800 laptop at 32 px is about 22-25rem), the mark instead keeps the default header form and caps the column at 200 px (168 px at a 16 px root, unchanged), all inside `@container timeline (inline-size < 30rem)`. Each header there is one row, the avatar (1.25rem) beside a name that shows at least 8 characters (`min-inline-size: 8ch`), in the 72 px lane. Mute and Solo stay hidden in that compact form, so a muted, soloed or clipped track keeps its state as the badge on its avatar, and the Track inspector carries the controls. The Edit corner's and the Script header's icons scale with their buttons (1rem and 0.875rem, in a pane of any width); both the corner buttons and the Script header buttons stay at the 44 px floor (`--touch-fixed`) and no longer grow to 88 px on a coarse pointer (64 px on a fine one), and the floating Action bar drops outer row padding and chip/primary inline gaps so `Split` still fits beside the 200 px header column at 200% text. The corner is measured: while it would cover a lane the workspace is marked `data-corner="below"` and the corner joins the column under the lanes (`position: static`), and the lanes shrink to leave it room. It returns to floating only once the lanes stop short of it by its own height, since the lanes stretch to fill whatever room it gives back. Nothing changes below 24 px. `e2e/timeline-large-text.spec.ts` checks the narrow panes (1280x800 at 16, 24 and 32 px; 820x1180 at 16 and 32 px) with two tracks and with seven, the wide pane (2560x1440 at 24 and 32 px, 820x1180 at 24 px) for Mute and Solo in the develop-width header, and a coarse-pointer 44 px check of the Script header buttons.

Timeline z-index roles preserve the mixer layer order across desktop, tablet,
and phone shells; see [design tokens](design-tokens.md#elevation).

### Phone — Text

```
┌─ Play  12:34  Follow · Edit ──────┐
│ HOST                              │
│ so we ┌were┐ talking about …      │  ← tap seek / edit sheet
│ GUEST                             │
│ yeah and the ┌launch┐ …           │
├─ Record | Prepare | Edit | Review | Deliver ─┤
```

### Tablet and desktop — Edit

```
┌─ Project  save  Undo Redo │ Record Prepare Edit Review Deliver │ people ─┐
├───────────────────────────────────────────────────────────────┤
│ Headers │ Timeline (moving playhead) │ Script ┊ │ Inspector card    │
│         │ [Range] [Fit − + Script 👁]       │ (wide only)       │
├───────────────────────────────────────────────────────────────┤
│ Player bar                                                        │
└───────────────────────────────────────────────────────────────┘
```

### Desktop — Script and Timeline

Layout presets (`layout.default`, `layout.timeline`, `layout.text`, `layout.review`, Mod+1 to Mod+4 and View › Layout) were removed with the splitter and the bottom dock tabs. **Show or hide Script** (`T`, `view.toggleScript`) and **Script focus** (`Shift+T`, `view.scriptFocus`) replace them, and the Script and Timeline divider is dragged or moved by keyboard (`ScriptDivider`). Review and Comments are the Review stage, not a layout. Mod+1 to Mod+5 now go to stages; a browser tab may keep them for tab switching (the desktop app does not), so click the Stage bar there. While Script focus is on, at every screen size, **T** and the Script toggle command close it (stored, as **Shift+T** stores it) and leave the Script's collapsed setting alone.

The desktop and tablet timeline follows the playhead during playback: when it nears the right edge, or is left of the view, the view pages so the playhead sits near the left. A scroll of your own (playing or paused), or a wheel, pinch or keyboard or Commands and shortcuts zoom while audio plays, turns the follow off. A scroll during the same frame as an automatic page flip also turns it off. Play turns local timeline follow back on when Presence Follow is inactive. A project switch or a newly mounted timeline also turns it back on, so a round trip through another stage re-arms it. A seek during playback reveals an off-screen playhead and leaves the follow as it was. While paused with follow on, any seek that carries no surface tag (the Player bar, the keys, the playhead nudge and jump-to-start or end commands, the media keys and an agent) also reveals an off-screen playhead, and with the follow off the view stays where it was parked. **Back to playhead** (`view.followPlayhead`, Commands and shortcuts, no key) turns it on and centers the playhead in the timeline only; with the follow off and the playhead out of view, a pill with the same name appears at the top right of the lanes. Presence Follow owns the viewport while a person is followed, and the phone's fixed playhead is unchanged.

**Linked reveal.** Selecting on one surface shows it on the other without a zoom change and without touching either follow pin (the explicit **Show selection** command unpins both surfaces while playing). A Script click (a caret: it writes only the seek), a Script word or range selection, a suggestion, a timeline range drag (once, on release), a clip, a lane or a marker click, an Undo that brings a range back, an agent selection through MCP and the **Show selection** command each write one request with the selection (or with a surface's seek), tagged with the surfaces that already show it. Every other drawn surface consumes it once: the Timeline keeps a selection that already sits inside its margins where it is, slides a near one in from its own side, centres a far one and starts one that is too long at its left margin (`utils/linkedReveal.ts`, shared with the Script's vertical placement). The Script scrolls to the first to last word the selection highlights, or to the playhead word for a seek; a selection with no words on the Script (a chapter, comment, social clip or session band) shows the word at the seek the same click made, even with the Script pinned. A clip click makes no seek, so it leaves the Script where it is. A request is dropped, never deferred, when that surface was scrolled by hand in the last 600 ms (Show selection ignores this), while a pinned surface is playing, and while a person is followed. A pinned surface that is paused is revealed too and stays pinned; the Back to playhead pill hides by itself once the playhead is back in view. A surface that is not drawn (the Script hidden with `T`, the Timeline collapsed with `Shift+T`, the phone's other surface) takes the request when it is drawn, once, if the selection is still the same, the stage is still Edit and, while paused, the playhead is still where the request left it (playback or a seek elsewhere retires it). The phone's Show seeks to the selection's start as part of its own request. Nothing moves focus, the selection or the caret.

The phone dock carries **Show selection** (**Show edit** for a pending edit) whenever the selection's anchor is drawn, before Clear or Close, beside Clear or Close with the short visible word "Show" (its accessible name stays the full "Show selection" or "Show edit"). It reserves one extra dock slot, so one verb folds into More and a 320 px dock keeps Show and Clear without overflowing. A dock with neither Clear nor Close (such as the Text surface whose Script header holds Clear) has no Show, and neither does a pending edit with no timeline time. It runs `view.revealSelection`: on the phone, where the playhead is fixed and the view scrubs, it seeks to the selection's start (the same seek as Seek to start) so the edit is back in view, and leaves the selection alone. On every surface it also asks the Script to show the selection even within 600 ms of a scroll of your own. On desktop and tablet it scrolls the Timeline instantly on both axes to the anchor without moving the playhead, and the floating bar shows the control only while its anchor is out of view (see interaction-system.md, Selection rule 7).

A polite status message announces the **Back to playhead** pill once when it appears. If the same scroll ends Presence Follow, the app says "Stopped following".

The frame grid uses named rows (`header / banners / alerts / body inspector / player / tabs`); stages only change what the body holds, so banners and the Player bar never move (`stage/frame/StageFrame.test.tsx`).
## Interaction principles

1. One job per phone screen (no timeline + full transcript + inspector).
2. ≥44×44pt targets; fade/envelope hit areas ≥2× visual width.
3. Sheets: Close + dismiss; never stack.
4. Dialog overlays cap to `90dvh` with a single `.command-palette-body` scroller. Native Menu panels use the top layer; API-unavailable menus portal the same panel to `document.body`. Both use `ui/anchoredPlacement.ts` (#1372): below the trigger, flipped above when that side has more room, and clamped `--menu-edge-margin` inside every visual viewport edge. They cap to `min(90dvh, var(--menu-available-height))`; the cap is re-measured every frame while open so a banner row cannot leave it stale. Panels scroll internally so every item stays reachable on short viewports. The `.ui-menu-root` keeps row sizing in `--menu-item-min-block-size`; the named transport container sets the touch size, which fallback placement copies from the trigger. Phone modifier-footer menus also use the touch size. The active phone navigation item keeps a transparent tab with an accent label and accent top indicator (the platform tab-bar convention for the current location); its state transition is disabled for reduced motion. The centered phone playhead uses `--color-timeline-playhead` so it remains visible in the dark timeline well.
5. Snap only to on-screen anchors.
6. Listen-first: every edit surface keeps the Player bar and a seek footer.
7. Progressive complexity via `shareMode` capabilities.
8. Waveforms paint at a DPR capped at 2 (`paintDpr`, on a 1/8 grid). The phone shell uses smaller waveform caches: 48 MB of bitmaps and 32 MB of data tiles, against 128 MB and 64 MB on desktop ([waveform.md § Renderer](waveform.md#renderer)). Guests on phones draw from pyramid tiles only, never raw PCM.

## Player bar and Edit corner

The transport bar, status bar and tool rail are gone (#2292), and the Edit tool strip followed in #2294 (W1a): touch has no Alt, so touch splits with the action bar's visible Split button, the S key and the create menu's Split here. Alt-click Split is mouse only. Their jobs moved
to three places, on every shell; there is no narrow or collapsed variant to
test any more.

| Piece | Where | Holds |
|-------|-------|-------|
| App header | Top, 48px (phone: 44px under the safe area) | Project menu (Rename project, All projects, Settings, Connect agent, Help, Appearance; guests get an Appearance button instead (in the header's More menu when the header is narrow, or in the Stage menu when the frame is folded)), save indicator, Undo and Redo (right-click Undo opens History), people (`AvatarStack`: 24 px faces that each open a Follow and Go to menu, then a count and the Following pill; phone: one face plus a count), Invite for hosts, search; the Stage bar sits centered on desktop and tablet. A guest's title is two lines, the name and a 24 px line with the version and the Role chip, and it fits the 44 px bar. The small controls in that line (the Role button, the New version pill, the folded version line) press over 44 px on a touch screen or in a header 40 rem wide or narrower, and over 32 px otherwise. The press area reaches up over the name and at most a hairline down, never under the bar. It does not make the box bigger. The Role button's area grows to both sides, by at most the gap to its neighbour less 1 px, the version buttons' toward the start of the line, and the version control is never narrower than 44 px. A guest's name column keeps at least 6.75 rem (or 40% of the header, if that is less) and the line wraps to a second row rather than crush it, in a folded frame too; at 390 and 320 px at the default text size a phone Editor's name shows in full (107 px or more) on one row. A phone Editor's right side (people, search, Appearance) is behind one More control at every width (a folded frame, such as a short landscape phone, puts the same rows in the Stage menu instead), so the header holds the name, Save and More (in a folded frame the Stage menu, and Tools on the Edit stage). Undo and Redo sit together in the Player. For a phone Editor, the folded Stage menu keeps its stage label at 320 px with default text and uses its icon alone at 19 rem and narrower. Its accessible name still includes the stage. The frame folds on its first layout: until the Edit stage mounts, the fold reserves its rows (`--phone-edit-rows-height`, `--phone-edit-corner-height`), so the header does not change after first paint |
| Stage bar | Header (desktop, tablet) or the bottom tab bar (phone, 56px plus safe area) | Record, Prepare, Edit, Review, Deliver with badges, on Mod+1 to Mod+5 |
| Player bar | Above the tab bar, 56px, every stage but Record (a phone Viewer or Commenter link has the Listen dock instead, with no tab bar) | Play and Pause, time, edited length, the Player's status, comment-at-playhead (not on a Viewer link), and for the host only **Original** and **Edited** (A and B) and the Solo chip |
| Snap magnet | Track-header corner cell (`TimelineSnapToggle`) | `view.toggleSnap`, pressed while on, 44 px on touch, same place on every frame, sticky in short landscape |
| Edit corner | Timeline corner (`EditCorner`) | Range arm (touch only, 44 px; the Select/Blade tools, Comment mode and Cut at playhead buttons are gone, #2294), Fit, Zoom out and Zoom in, the Focus button (Script focus) and the Script toggle (both tablet and desktop only: the phone has no side-by-side Script pane, so its corner is five buttons in one row at 320 px), and the eye (View options), which opens the View popover (a 240 px non-modal panel anchored to the eye on every shell, in the top layer, flipping above or below by room: chips for host-only Prosody, Silence shading, Volume envelope and Waveforms post-fader at 44 px on touch, the Waveform scale segments Auto, Linear and Log, and the Waveform amplitude scrub field, ×1 to ×16). Escape and an outside press close it; Escape inside the Tools sheet closes the popover alone |

- **Hear menu.** Long-press (touch) or right-click the Original button for Full mix (default), Without mix processing and Original. Guests get the mix only. `render.refreshMix` is in Commands and shortcuts and Deliver.
- **Zoom (#1028).** Zoom out and Zoom in (in the corner) run `view.zoomOut` and `view.zoomIn` on the command bus, the same steps as `-` and `=`. At a limit the button is `aria-disabled` with its reason, not `disabled`, so a finger can still tap it and focus stays. Zoom shows for everyone who can open the timeline.
- **Tablet Inspector.** When the Inspector would cover the Edit corner, it moves beside the controls if there is room. It can also fit above or below them with enough height for its header and fields. The floating Action bar keeps clear of the corner at the nearest position beside it, above it or below it, on every shell that shows both. The card, which hangs off the bar, slides beside the bar where its minimum height would otherwise reach it (812 x 375), or shortens to the room above or below the bar. A bar below its clip tucks in between the clip and the corner, on a quarter of the usual gap, when that clears the corner and the alternative is to drop into the Script's controls (820 px wide at 200% text). Where no position clears everything, the normal placement stands. For the join band picks, see [interaction-system.md](interaction-system.md) (rule 6, the tablet Inspector).
- **Touch targets.** The corner packs its controls into the 48px chrome; buttons are 28px there, below the 44px floor. This is a known limit; the Player bar and tab bar keep `var(--touch-min)`.
- **Phone pass-through.** In the phone's unfolded Lanes view the corner floats over the bottom lane, and a touch that starts on its blank panel (the padding, the gaps between buttons and the empty end of a wrapped row) reaches whatever is below it; over a clip, a tap there selects the clip. The buttons and the coach bubble still take their own taps. A touch tablet's corner (a coarse pointer, beside the timeline) does the same; a fine pointer (a mouse on a desktop) and the Tools sheet corner are unchanged, and the panel's look is unchanged everywhere.
- **The phone sheet never covers the header row** (R-short-8). At every detent its slot starts at the header's bottom edge (`bottom-sheet.css`, `--app-header-height-phone` plus the top safe area), so the Stage menu and Tools button stay reachable while a selection is open, including at 200% text, except in the Record room's Comments sheet, which keeps its usual slot at 150% and 200% text on most phone sizes (see the host Record room bullet below). The clearance tokens then count only the rows under the header (`--sheet-header-clearance` is 0 on the phone).
- **Split** cuts at once on touch with no confirm; the toast carries Undo. Sheets rest above the tab bar and Player (`--frame-bottom-chrome`); with no Player mounted (nothing to play, or Record) `html[data-player="none"]` drops the Player's height from it, so sheets, toasts and the precision jog rest on the tab bar (the screen edge on a tablet or desktop).
- **The Record room's Comments sheet rests on the Room dock** (#4660), not on `--frame-bottom-chrome`: `useRoomSheetFloor` publishes `--room-sheet-bottom` (a dock row) or `--room-sheet-end` (the landscape guest's dock column) on `<html>` while the sheet is open, and `bottom-sheet.css` insets only that sheet's own root, so the peek, half and full detents keep their sizes and resolve against the shorter slot. The Devices sheet and others keep their rest. The host and the guest page both use it. In the embedded host's landscape rail, `useRoomSheetFloor` also publishes `--room-sheet-floor`, the rail's foot, so the sheet rests on the rail rather than above a Player the Record stage does not have (the rule applies only in the phone and tablet shells; the guest page has no shell and its sheet keeps resting at the bottom edge). With the keyboard up the keyboard rule wins. On a host phone 30rem (480 px) tall or less, a landscape phone or a portrait screen that short, the Comments sheet starts closed in every phase so the header End room stays reachable; a sheet the host opened in portrait stays open after rotating until they close it (#4660).
- **The host Record room on a short landscape phone** (#4660). The host room takes `phone-landscape` by the guest's rule (`roomViewerWidth`: the phone shell and a landscape orientation), so a 568 x 320 or 700 x 320 phone shows the landscape layout: a header of session, target chip, status pill and End room (the name keeps at least 6 rem or its own width; when one row cannot hold that plus the rest, the pill and End room wrap together to a right-aligned second row, and to more rows at large text), four tiles in one row sized by the height left, the Comments peek under them and a 2x3 rail on the right edge spanning the room's height (read row by row, which is also the Tab order: Mute and Comment, Record, then Pause or Stop and More, with `data-slot` marks on each button). The dock's Comments button is not in the rail: the peek, which keeps its preview line, unread count and pulse across rotation, is the one door. The Stop question opens toward the room, not off the viewport's edge. The Record stage folds its tab bar into the header (`data-frame-short`) when the room's floor (`--stage-record-room-min`, 15.25 rem) plus the header and tab bar does not fit the frame, so the bar never covers the rail; a 667 x 375 phone keeps its tab bar and fits. The guest and producer landscape layout is unchanged. Tablet-shell handhelds (812 x 375) still get the desktop room. The Comments sheet starts under the room's own header at every detent (`--room-sheet-top`, published by `useRoomSheetFloor` relative to the stage frame, the header's foot minus any Safari viewport pan; under a coarse pointer the sheet's rule adds `--viewport-pan-top` back once, as the other body-ported phone sheets do, so the sheet follows the pan), so End room stays a tap away even at the full detent. At 360 x 480 in the live phase the header stacks to 160 px and leaves 88 px above the dock at 100% text (320 x 568 leaves 100 px); the sheet starts there at every detent, so End room and the sheet's own header and Close stay a tap away. That slot is one 88 px strip: peek, half and full look the same (`Sheet.slot.layout.browser.test.tsx` pins that the panel fills the slot at every detent, and that no grabber is drawn), the header and Close show, the Comments and Takes tab row only partly shows (its top is visible and its bottom clipped; about 30 px of the row shows) and the body scrolls under them, so the composer needs a scroll. In a slot like that `BottomSheet` measures the slot and each detent's height (a class swap, re-measured when the slot resizes) and, when none differs from another by 1 px, removes Expand, Collapse, the detent slider, the grabber and the header swipe from the DOM, moving focus to Close first if one of them had it. The sheet keeps the detent it was given, so a taller slot brings the controls back at that detent, and a height that cannot be measured (0) keeps them. The layout test pins this at 360 x 480 and 320 x 568 at 100% text, and the e2e at those sizes and at 568 x 320 at 150%; at 360 x 385 and 200% the half and full heights coincide. The drawer uses the strip and full height there, and the resize buttons move between them. Before, the full detent was 278 px and covered End room. The floor is 4 rem (`SHEET_MIN_REM`, in the live text size) because a slot shorter than that was measured to let the sheet's header spill over the dock (390 x 844 at 200% text, where a 2.5 rem floor put its header actions over Record and Mute); a `min-block-size: min(4rem, 100%)` on the peek was not tried, and would presumably be capped by the slot (inference, not measured). The floor also enables the sheet top at 320 x 568 at 100% and at 568 x 320, 667 x 375 and 700 x 320 at 150% text, and at 667 x 375 at 200% (a slot of 148 to 183 px against the 128 px floor, depending on the font in use; `RoomView.hostPan.layout.browser.test.tsx` pins the published top there). The size claims for 320 x 568, 375 x 667 and 390 x 844 at 150% and 200% and for 667 x 375 and 700 x 320 come from the size matrix recorded in the trail (a throwaway spec), not from a committed test; the committed e2e pins 360 x 480 at 100%, 150% and 200%, 320 x 568 at 100% and 568 x 320 at 150%, and the half detent's header and Close above the dock at 375 x 667, 320 x 568 and 360 x 480 at 150% and 200%. **The exception remains at 150% and 200% text** on 360 x 480, 320 x 568, 375 x 667 and 390 x 844 and on 568 x 320 and 700 x 320 at 200% (the slot under the room's header is under the floor, so `--room-sheet-top` is not published; `RoomView.hostPan.layout.browser.test.tsx` pins the fallback at 300% text on 667 x 375): the sheet keeps its usual slot, its own header and Close stay above the dock, but a sheet the host opened by hand can cover End room (the room scrolls and End room may be off screen at rest) until they close it. The usual slots come from the trail's size matrix (a throwaway spec; the 568 x 320 and 700 x 320 slots were not re-measured): 360 x 480 and 320 x 568 at 150% half is 216 px, at 200% half is 288 px and all three heights are reachable (full is 383 and 471 px); 375 x 667 at 150% half is 174 px and at 200% the slot is 266 px; 390 x 844 at 200% half is 274 px. End room is then reached after closing the sheet. At 375 x 667 and 200% text the usual slot is 266 px, so half was 133 px, shorter than the sheet's wrapped header (146 px): Close's lower 22 px sat under the dock. The room's half detent now keeps at least 6 rem (`.bottom-sheet--half.sys-room-comments`, capped at the slot), so the whole header and Close stay above the dock; the 4 rem floor is unchanged. Keeping the header on one row was measured and rejected: its actions are 296 px wide there and leave the title 15 px. The header never squeezes the name below that floor: it wraps instead, and the chip text and pill keep their words, except that a chip text still too wide for the header ends in an ellipsis (it carries a `title` with the full text). The tile row keeps at least 5 rem so extra notices scroll the stage rather than crush the tiles. **Fold floor:** the Record stage's fold floor (`--stage-record-room-min`, 244 px) replaces the Edit stage's `--stage-stacked-lanes-min` (192 px) on every viewport, not only a landscape phone: a portrait phone folds up to 52 px earlier and a desktop or tablet Record frame folds below about 292 px of height. The floor is deliberately not gated on the shell: the desktop room has no height of its own to spare either, and a Record frame that short is not a real window. The decision (controls or none) is retaken when the slot's height changes, not when only the strip's content does: a strip that grows with its first comment, or a header that rewraps, can leave the controls absent after the strip and half have come to differ, or present after they have come to match, until the slot next resizes (observing the panel was tried and can oscillate, because the controls change the header's height; not fixed here). With the keyboard up the sheet's pinned header keeps its focus reveal in a one-strip slot too (`Sheet.slot.layout.browser.test.tsx`: 360 x 480 with 392 px of keyboard). Keyboard-up phone landscape (soft keyboard open in a Comment) is otherwise not measured here.
- **Camera video on the host's phone** (#6521) is a bottom sheet, not a panel under the room: a panel there took the height the room's dock needs. The sheet rests on the Room dock like the Comments sheet (both carry `sys-room-docked`), starts under the app header at the height of its rows, and scrolls with the arrow keys from the focus it takes on open. While it is open the Comments sheet stands down; a dock action or your own tile opening a sheet, the start question, a take starting, pausing, resuming or stopping (by button or key), or scrolling the room away, closes it. Its **Camera video** line shares the Comments bar's row, so it costs the room no height and the floating Video button does not reach it. The line there is the title and the attention dot; the status is on the sheet (a screen reader still reads it from the line). On a landscape phone the sheet covers the column beside the dock. Tests: `LiveRoomVideo.layout.browser.test.tsx`.
- **Undo and Redo** live in the app header on every shell. The phone Inspector sheet does not repeat them.
- The `--mobile-nav-height`, `--tabs-height` and `--status-height` tokens are replaced by `--frame-bottom-chrome` for sheets, jog and toast offsets.
- The host recording chip is a Record-stage badge on the Stage bar. The Player bar's Solo pill ("Solo Rosa" or "Solo 2 tracks") has a Clear solo X with a 44px tap area. The bar keeps Clear solo and its X at every fit level and width, in a short frame too; only Stop following's X goes (fit level 8 and above, 22rem and under, a short frame), and the expanded Player always has it.
## Desktop / tablet back-apply

Keep the Reaper grid. Shared polish:

The desktop transport is a 3.5rem fixed-dark control strip in both themes, with
a large mono current timecode, a smaller duration, and an accent Play control.
Tablet and phone headers retain a 3.25rem compact row and keep audition modes
in Menu. The light theme gets a light timeline stage (no lane grid; the
empty stage's inset vignette is transparent, and the lane floor's edge falloff
is a 6% wash), the dark theme a dark well; the empty project
offers a gridded drop stage as the import target.
Track headers use their lane's clip color at the leading edge. Playback lighting
only animates when reduced motion is not requested.
The avatar's ring follows each track's live playback level, and a clipped track
shows a danger ring and badge on the avatar in every header form. **Clear clip
light** lives in the track details, not on the header. The narrow identity
rail shows that passive clipping indicator; open track details to use the labeled
**Clear clip light** action with its shared touch-target floor. The identity target
remains free of the meter's reset hit area. Reduced motion keeps the bar and peak
marker still while the clip light can latch. Pause and Stop
retain that light until cleared.
Phone lanes have a 104px minimum in both fixed and fit modes, leaving separate
touch targets for opening track details and clearing clipping. On a short
screen the minimum is 72px, or 3.25rem with large text (#1077), or 64 to 71px
when only that shows every track whole (#4947); with large text the Script
gives up its pane instead when only that shows them. The saved track
height still applies when it is larger than that minimum.

- Project menu Appearance row (theme) and eye popover (prosody, silence, levels, waveform scale and amplitude; add chapter at the playhead is `edit.addChapter` in the **+** menu)
- Script toggle (`T`, `view.toggleScript`) and Script focus (`Shift+T`, `view.scriptFocus`) instead of layout presets
- Wider invisible hit targets for fades/envelopes
- Status that opens its panel: the Player bar mix ring and Review/Prepare badges on the Stage bar
- Capability-aware chrome for guests
- Pinch-to-zoom on timeline (all shells; spatial claim on `.timeline-scroll` + shared `applyAnchoredZoom` with keys; browser page-zoom does not fight); **the phone-only playhead that holds the center once passed (#1707)**
- Follow: tablet slaves viewport like desktop (People in the header). Phone is listen-along — the Following pill sits in the header beside the faces (glyph and stop button only on a phone), the followed face's ring thickens and the Play button wears their color; the Player keeps a pill only to say why a follow is partial; scrubbing the Player unfollows; Timeline colors the phone needle and still draws other ghosts (never the local guest, whose share WS id is `guest-{share id}-…`). Touch floors are `var(--touch-min)` in rem via `@container app` (sheets) and `@container transport` (Project menu rows), not `@media` viewport queries.
- Track headers lock vertically with lanes inside one scroller (sticky on inline-start). The ruler and marker row stay pinned above the lanes as you scroll vertically. They keep panning horizontally with the lanes, while the phone's playhead stays in the viewport. Density (gutter vs mixer rail) follows `@container timeline` on `.timeline-area`. Zoom hit-tests the time column, not mute/solo.
- Desktop and tablet timelines keep a vertical scrollbar present so the time viewport width stays steady as track overflow changes. Phone fixed-playhead mode shows the vertical scrollbar only when tracks overflow.

Do **not** bring phone bottom-nav or CapCut fixed playhead to desktop.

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

Host offline command attention occupies its own shell row on phone, tablet, and desktop; queued host edits stay visible while reconnect/replay is pending, and conflict rows can be dismissed. While a compact inspector is open, the one native Details disclosure moves into its existing feedback body header, below the pinned inspector controls. Its explanation and recovery actions use the inspector body scroller; the header actions keep their own space at every detent. In compact half and full detents, the existing Pending review toolbar also starts the scrolling body, so it does not consume the pinned header budget. Regular inspector placement stays unchanged, and the same toolbar keeps its callbacks, review draft and focus across those moves. Otherwise, Details opens a bounded dropdown below the shell row. The shell slot keeps its compact footprint and inspector detents stay unchanged. A stable local portal container preserves native open state and focused recovery controls when the existing host closes, stows, or returns. Switching projects resets the disclosure. Outside the inspector, the dropdown height subtracts its measured row bottom and the bottom safe-area inset. Removing attention or unmounting removes the portal container and cancels position updates. The Role chip remains guest-only.

## Testing
- Vitest: `useViewportClass`, `BottomSheet`, `stage/frame/StageFrame.test.tsx` (phone tab bar, Script and Timeline surfaces, guest stages), follow live region, `stage/hosts/paletteCoverage.test.tsx` (every command that lived in the removed menus is still a catalog command, or its new home is rendered and runs it)
- Playwright: phone viewport (`390×844`) asserts `.stage-frame--phone` and the Stage tab bar (`e2e/stage-shell.spec.ts`); `e2e/overlay-viewport.spec.ts` Project menu and dialog reachability at `1280×715` and `390×844`; `e2e/presence-follow.spec.ts` two-client follow at 390 / 820 / 1440; `e2e-compat/timeline-scroll-end.spec.ts` checks the desktop horizontal end with short lanes and classic scrollbars on Chromium and WebKit. Specs reach chrome only through `e2e/stageNav.ts` ([testing-e2e.md](testing-e2e.md#stage-navigation-helpers))
- Playwright compat: `e2e-compat/phone-chrome.spec.ts` (#1077) checks at least two whole 72px lanes sideways at 932×432, the Edit corner, and a page that never scrolls under the frame, in Chromium and WebKit with touch emulation
- Manual / guest parity: [`gui/web/e2e/PARITY.md`](../gui/web/e2e/PARITY.md)
- Manual / guest parity: [`gui/web/e2e/PARITY.md`](../gui/web/e2e/PARITY.md)

See [`gui/web/README.md`](../gui/web/README.md) and [gui-integration.md](gui-integration.md) § Responsive shells.

### Transcript speaker editing

Tap a speaker label to rename or reassign every turn on that track. The editor wraps its input, scope hint, and Save and Cancel controls within the Script. On coarse pointers, speaker labels and the name input use the shared `--touch-min` target size. Hosts and guests with the `edit` capability can save speaker names.

### Transcript find and replace

The Script's Find button exposes **Find and replace** on every shell. On desktop and tablet, the Commands and shortcuts action reveals the Script through the same tab-jump policy. It restores the default layout from timeline or review, retains the transcript layout, and clears timeline key focus when leaving timeline. Revealing a collapsed drawer clears its saved collapsed preference, keeps its previous height, and leaves the panels visible after reload.

The native labeled inputs and preview list wrap within the panel and scroll without replacing the transcript list. Hosts review source-keyed changes and apply the complete set as one Undo action. Different word counts show the source-span timing warning before apply. Shared guests retain the existing text-correction restrictions. See [daw-editing.md](daw-editing.md#transcript-find-and-replace).

### Crossfade length on Timeline

Select a Seam diamond to set its length in the seam sheet: the **Length** Scrub field (from 0 up to what the two clips leave). On a phone the sheet docks above the bar; a drag shows the draft overlap on the timeline and release saves one coupled join change. Canceling restores the saved overlap. Stored unequal fades stay until an intentional edit sets both edges equally.

Moving a clip without dragging, and the panel size controls, are described in [daw-editing.md § Move clips without dragging](daw-editing.md#move-clips-without-dragging).

## Lock screen and background playback on share links (#3785)

A guest who plays an episode from a share link can lock the phone and keep listening, with the lock screen (iPhone) or notification (Android) showing the episode title, the real duration and a moving position, and sending Play, Pause, skip back and forward by seconds, and scrubbing to the page. Host pages do not register any of this yet.

**What the OS adopts as the Now Playing source.**

| Platform | Before | Now |
| --- | --- | --- |
| iPhone Safari | The Web Audio context. It cannot seek, so iOS drops skip and seek and draws track arrows; its lock-screen commands go to the context and never reach the page. | The keep-alive `<audio>` element. It is seekable and routes commands to the page's Media Session handlers. |
| Android Chrome | Nothing. Chromium builds a media session only from media elements longer than 5 s. | The same element. |

**One owner.** `useOsMediaSession` (mounted once in `TransportEngine`) is the only code that writes `navigator.mediaSession`. `projectOsMediaSession` (`audio/osMediaSession.ts`) maps the transport store to metadata, `playbackState`, a position state and a handler switch. It is off, with no metadata, state `none` and null handlers, until playback has started once on a share link's project in this page; it then stays declared through pauses, so a lock-screen Play can resume, until the project changes or the page unmounts. The title is the project name; there is no artist, album or artwork line. The projection is applied again only when `osDiscontinuityKey` changes (play or pause, seek, rate, duration, preview), never per frame: the OS advances the position from the declared rate. State is written before position so Blink and WebKit extrapolate from the fresh value, and the position is written again on every apply because WebKit extrapolates from the time of the last write.

**Handlers.** `play`, `pause`, `seekbackward` and `seekforward` (`SKIP_SEC` unless `details.seekOffset` is a positive finite number) and `seekto` (a missing or non-finite `seekTime` is ignored; `fastSeek` is not special-cased) call the Player's own commands: `transport.togglePlay` through the pointer path, `skipListen` and `seekTransport`. A lock-screen action therefore breaks a Follow like the Player buttons do. `previoustrack` and `nexttrack` are set to `null`: listeners get second skips, not track buttons. `stop` is not registered, because Chrome pauses the element on Stop anyway and the element's `pause` event keeps the listener's place. A locked page paints no frames, so the store playhead is stale: the `pause` handler first copies `livePlayheadSec()` (the audio clock while playing) into the store, and `skipListen` starts from it. What `play` and `pause` do by state:

| State | Lock-screen Play | Lock-screen Pause |
| --- | --- | --- |
| No preview, episode paused | `transport.togglePlay` | nothing |
| No preview, episode playing | nothing | the live clock is copied into the store, then `transport.togglePlay` |
| A source preview is playing | nothing | the preview stops, any episode playback is turned off, and a Follow breaks |
| A source preview has ended on its own, `isPlaying` either way | the preview is released and `transport.togglePlay` starts the episode without an intermediate paused update. If no tracks remain, Play is refused and the Media Session entry clears | as for a playing preview |

While a source preview plays, Media Session clears episode progress. When the preview finishes normally, Media Session reports the paused episode at its held playhead.

When playback resumes after a preview, followers receive the playing state and the held episode position.

Seeking to or beyond the episode end while playing keeps the reported Media Session position at the episode duration as playback pauses. A subsequent Play starts the episode over and reports zero.

The OS shows Pause only while something is audible, so Play after an ended preview plays the episode whatever `isPlaying` says, and runs the same command with the same Follow break, availability guard, rate reset and blocked-proxy retry as the Player's Play. A second Play does nothing. The keep-alive element has its own path (`handleSystemPlay` in `useProxyTransport.ts`): an OS Play that arrives on the element itself, with no handler involved, is honoured only when the Player would honour it and no preview is held, a playing or an ended one; otherwise the element is paused again.

**The keep-alive** (`audio/playbackSession.ts`). One silent 8 kHz 16-bit mono WAV of `KEEP_ALIVE_SEC = 6` s from a `blob:` URL, looped, never muted, created and given its `src` on the first Play so that opening a link never takes over the lock screen from the listener's own music. The contract is fixed by the engines: it must load (the page CSP allows `blob:`, not `data:`), last more than 5 s (Chromium treats less as transient and never controllable) and stay unmuted (WebKit excludes muted elements). `navigator.audioSession.type` is set to `"playback"` on enter and never reset. `ProxyEngine.play` and `pause` still enter and leave the session, and `pause` still suspends the context. (This `ProxyEngine` and keep-alive path applies to host episodes and live share links—unpinned links and live Editor links; pinned Viewer and Commenter links play the published review MP3 directly through `useAudioTransport`'s single `<audio>` element.)

Pause keeps the element and its WAV ready for Play or an OS resume. When the guest playback engine is disposed, for example after the host turns off the link, it removes the element listeners, unloads the element and revokes its WAV URL.

**Two stop paths for the OS stopping the sound.** Both end in `pauseFromSystem(engine.pause())`, which writes through the setters so it does not end a Follow. (1) The keep-alive's `pause` event, counted only while the app is entered and the element is paused. (2) A guarded `statechange` on the audio context, acted on only while the engine plays and its `resume()` has settled and the state is not `running`; the engine sets `playing = false` before any internal suspend. If the OS resumes the keep-alive after the app left (a call or Siri ended), `onSystemPlay` resumes the episode; if it does not, the episode stays paused. The end of the episode takes the same path.

**What only a device proves.** The Playwright specs (`e2e/guest-os-media-session.spec.ts` on the Pixel 7 and iPhone 15 Pro descriptors, `e2e-compat/guest-keep-alive.spec.ts` in Chromium and WebKit) prove what the page registers, that each action drives the real transport and that the blob loads under the real CSP. They do not prove the iOS or Android UI. Device checklist (force-quit Safari first, so the engine cold-starts; note the iOS and Chrome versions):

1. Before Play, open the link while your own music app plays: it keeps the lock screen.
2. iPhone: Play, lock. Expect the title, back 15 and forward 15 (not track arrows), the real duration and a moving position.
3. Pause from the lock screen, wait 30 s, press Play: sound resumes at the same place; unlock and the app agrees.
4. Skip back and forward, and drag the scrubber: audio and the app follow.
5. Play locked for 5 minutes untouched: sound continues (needs the #3788 scheduler).
6. Take a call or invoke Siri while locked and end it: the lock screen and the app agree, never "Pause" over silence.
7. AirPods click toggles; the Control Centre player matches the lock screen; the silent switch does not mute playback.
8. Android: Play, pull the shade, lock. Expect the title, seek back and forward, no previous or next, the real duration. Pause, Play, seek and drag the bar from the notification; take a call; dismiss the notification (paused, place kept).
9. iPhone, cold Safari: Play, lock, flip the silent switch. Sound continues, and a music app that was playing before you opened the link is not displaced until you press Play in the page.
10. Locked: skip, then drag the scrubber. The lock screen position follows the new place at once, not the old one.
11. Phone call, Siri, headphone unplug, Bluetooth disconnect: iPhone stays paused, Android resumes after the interruption, and the app agrees with the lock screen.
12. Android: Play, notification Pause, locked for 10+ minutes, then notification Play: sound resumes at the same place.
13. After the end, Play from the lock screen reads 0 and starts again. On a cold iPhone, a quick Play, Pause, Play ends playing, not paused.
14. Music app playing, open the link, press a headphone Play before the first in-page Play: the page claims nothing and the music keeps going.

If the lock-screen Play shows Pause over silence, move the `isPlaying` to element mirror onto a synchronous store subscription. If sound stops at lock on an iOS version with the background audio-context regression (WebKit bug 261554, fixed in iOS 17.5), route the context into a `MediaStreamAudioDestinationNode` and play that from the element. Neither ships until a device shows the failure.

## iPhone model downloads: trust roots and the failure cause (#4195)

The iPhone app downloads RNNoise and the whisper.cpp model with the standard library's `urllib`, from inside the embedded Python. That interpreter has no OpenSSL trust roots of its own, and Apple's trust store is not visible to it, so a default context cannot verify GitHub or Hugging Face and every download ends as `CERTIFICATE_VERIFY_FAILED`, which used to read as "Couldn't reach the download server".

A whisper.cpp model counts as downloaded only when its file is exactly the pinned size; any other size reads as not downloaded and Get replaces it (see [model-inventory.md](model-inventory.md#iphone-whispercpp-host)).

- **One context.** `asset_sources.https_context()` builds the context for `_https_opener()` and `public_request()`. On the iOS host platform row (`host_platform.current().name == "ios"`, which is `sys.platform == "ios"`) it is `ssl.create_default_context(cafile=certifi.where())`: still verified, with host name checking on, never an unverified fallback. A missing PEM, or one with no readable certificate, raises `TrustStoreMissingError`, which reads as cause `trust_store_missing`. Everywhere else `_https_handler()` builds `HTTPSHandler()` with no context, so urllib's own default (its ALPN `http/1.1`, post-handshake auth, `SSL_CERT_FILE`, corporate roots and the system store) is untouched on desktop.
- **The PEM ships in the app.** `certifi` is a direct dependency. `scripts/ios/build_payload.py` fails the payload when certifi is missing from the plan or excluded, and after staging when `certifi/cacert.pem` is absent, unreadable, or holds fewer than 50 certificates. `bundle_checks.check_trust_store` repeats the check on the built `.app` (`app_packages/certifi/cacert.pem`) as the release step "trust store". The `_ssl` and `_hashlib` modules are not checked, because this repository does not pin the framework names the BeeWare install step gives them.
- **The cause.** A failed model download has a kind and a sentence, and a `network` failure also records why, from a closed set: `tls_verify`, `tls_handshake`, `trust_store_missing`, `dns`, `timeout`, `refused`, `reset`, `redirect_refused`, `offline`, `other_network`. It is chosen by `isinstance` over the exception chain (`install_failure.network_cause`, with the type checks shared in `util/network_cause.py`), never from exception text, so no URL, host or path can enter it. TLS failing mid-transfer (a raw `ssl.SSLError`) reads as `tls_handshake`, and a body the server cut short (`http.client.IncompleteRead`) as `reset`; a CDN that cuts the body short is retried from the upstream source like any other failed CDN download. A download that tried several sources is read source by source, last first, each one's chain before the next, so an earlier source's cause is used when the last one names none; the walk reads at most 8 links per chain and 24 in all. On the desktop the Hugging Face download child computes the same word and sends it as `cause` in its result line, so a child failure no longer reads as `other_network` alone; a word outside the closed set is dropped. It is absent for `http`, `pin_mismatch`, `disk` and `configuration`.
- **Where to read it.** The failure record gains `"cause"` (`results[id].failure` of `/api/bootstrap`, `job.failure` and the job snapshot, the MCP models tool). The web type has `cause?`, and nothing renders it. The support report's job list carries it as `cause` on a failed install job (the live download and the two before it are included; the app keeps the last 8 finished downloads findable by id), and only when it is one of the closed words. A tester reads it only through that report: Help > Report a problem builds a diagnostics bundle, and its `report.json` `jobs` entry for the failed `bootstrap` job has `cause`. It is host only (the app's own window, never a shared link), and the Models sheet and the setup card never show the cause, so a phone tester cannot read it on the device; they send the report and the maintainer reads it from the bundle. The log line `bootstrap of rnnoise failed: <plain> cause=tls_verify chain=AssetSourceError>URLError>SSLCertVerificationError` (class names only) goes to the `podcast_mcp` logger; it reaches a file only if the iOS build writes one, which is not confirmed from the code.

**Device proof (the issue stays open until this is done on a TestFlight build with an empty model cache):**

1. Start from an empty model cache: delete the app and install the TestFlight build fresh. (Settings > Models can Remove an installed model from its row's more menu, but a fresh install is the proof run.) Open the Models sheet (Settings > Models) and press Get on Noise reduction (RNNoise) and on the recommended 190 MB transcription model. Both rows must finish. Also run the 60 MB "Less accurate" option once, and record which variant each run used.
2. Transcribe and denoise a short synthetic clip with the downloaded models. A pre-seeded model file does not count.
3. Note the build number. If a row fails (its button reads Try again), open Help > Report a problem, send the report, and read `cause` from the `bootstrap` entry of `report.json`'s `jobs` list: `tls_verify` with the new build means the PEM did not verify (check the device clock and any content filter), `trust_store_missing` means the PEM is not in the bundle, `dns` or `timeout` means the network, `reset` during the large file means the transfer was interrupted (keep the app in the foreground).
4. A Simulator run does not count as proof. The embedded interpreter has no entry point for ad hoc commands, so there is no cheap reproduction to run; the unit tests cover the classification.

The error the original November build hit cannot be recovered: that build recorded only the generic sentence, so the underlying error for it is not known and only a new build's run can show one.

**The sentence.** When the cause is `tls_verify`, `tls_handshake` or `trust_store_missing`, the failure reads "Couldn't make a secure connection to the download server. Check this device's date and time, then try again." When the cause is `offline`, it reads "Downloads are turned off on this machine." Every other `network` failure reads "Couldn't reach the download server. Check your internet connection and try again." The same sentence reaches the Models sheet, the setup card, `podcast bootstrap` and the MCP models tool.

An iOS mirror base (`PODCAST_BOOTSTRAP_CDN_BASE` is not set by the iOS shell) is a separate follow-up.
