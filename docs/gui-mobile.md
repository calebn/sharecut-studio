# ShareCut Studio mobile & responsive UX

> **Non-technical overview:** [ux/pages/mobile.md](../ux/pages/mobile.md) — what mobile does and why, for partners and users.

Phone and tablet shells for ShareCut Studio, plus the desktop polish shared with them. Desktop keeps the Reaper-style grid; a phone does **not** shrink that grid. This is the canonical strategy and feature map; the code is under `gui/web/`.

An open project renders `StageFrame` (`src/stage/frame/`) at every viewport size (the record-room guest page, `/rec`, has its own layout): header, Stage bar (a bottom tab bar on a phone), stage content, Player bar and banners, on named grid rows (`header / banners / alerts / body inspector / player / tabs`), so a stage changes only the body. See [shell chrome](design-system.md#shell-chrome) and [the stage specs](design/stages/spec-edit.md).

## Shared touch and sheet rules

- Reading-room actions, Invite actions and checkbox labels, and dialog and sheet close buttons meet `--touch-min`. Actions use reading-body type; reading form labels, hints and errors use `--font-size-body`; compact timeline and inspector controls keep their editor density ([component recipes](../gui/web/docs/ui-library.md#composition-recipes), [consistency audit](design-system-audit.md)).
- On a phone the Invite sheet is a bottom sheet over any stage (at 200% text it takes the whole screen). Its **Peek** detent is a compact 4–7.5rem (scaled with root text, capped by the sheet slot) and its body scrolls, so every link and status stays reachable with the header, Close and resize controls unchanged.
- **Stop sharing**, and **End room** on an earlier room, act at once and leave an Undo toast for the server's restore window of 10 s (the server caps any window at 30 s), so there is no second sheet.
- While the current room still has a take, people or unsaved audio, **Create record links** is disabled and a status note under the buttons says why.
- Guest review bounds its reading column and lets composer fields shrink to fit narrow viewports.
- On a phone, portaled bottom sheets start below the rendered header (safe area included), so a wrapped header stays clear at large text. With the keyboard open the sheet uses the visual viewport instead. Centered dialogs and the clip Inspector keep their own placement.

## Phone guest Listen

On the phone shell, or on a handheld phone held sideways (a coarse pointer and a screen short side of at most 480 px; that case keeps the tablet shell for the chrome), a **Viewer or Commenter** link gets the Listen layout on Review. Tablets and hosts are unaffected.

- The middle shows the transcript (a Viewer's says "Read only"), else the chapter list, else a cover, chosen from what the link really carries, never from the role.
- One comments row appears only while the link holds comments, suggestions or something that needs attention (pinned Viewer and Commenter links cannot propose edits).
- The **dock** holds an always-visible overview strip (inset 1.5rem from each edge), the readout, Chapters (absent without chapters, or when the chapter list fills the middle), Back 15, Play, Forward 15, speed (with the status in place of the chapter name when the Player has one) and, on a Commenter link, Comment (no Comment on a Viewer link; its label hides at a container width of 23.5rem and below).
- A short (folded) frame makes the dock one row: elapsed time, scrubber, Chapters, Play and an icon-only Comment, plus a warning button saying why while the Player has a status. A narrow folded dock tightens spacing and sizes the icons so the scrubber can still be touched. Back 15, Forward 15, speed, the total, chapter name and status text give way; the elapsed time may wrap. With the soft keyboard open the frame takes the visual viewport and the dock hides.

**Composer rules** (the dock's Comment, the transcript selection bar's Comment, C and the touch create menu all open it; a field that a tablet or desktop Commenter or Editor, or a phone Editor, always has on screen starts a draft by typing):

- In Listen, opening pins the time (a held draft with text keeps its pin; a selection's Comment or C pins the range), pauses a playing episode and stops an audible selected-range preview. Elsewhere it neither pauses nor keeps the old pin, and a pause the composer already holds stays promised, so Post or Close still plays on.
- Post or Close resumes only if Comment paused the episode and playback stayed untouched: Play, Pause, the end of the episode or a selected-range preview cancel the resume, even with a Post in flight.
- While a Post is in flight the button reads Posting… and is `aria-busy` and `aria-disabled`; a second press does nothing. On a phone Commenter link focus then returns to the dock's Comment button.
- The composer, the Comments list, a thread and Chapters are one surface: opening one closes the others. Leaving the composer for a sheet acts like Close; closing a whitespace-only draft drops it and its pin.
- When the layout widens the sheets close and the wider field shows any held text at its pin. Clearing that text returns the chip to the playhead; undo restores the pin. A composer the guest closed stays closed on return to Listen until they tap Comment again.
- The comments row opens the Comments list at the comment being heard. A thread is a pushed step; Back returns to the list's scroll offset with focus on the row.
- A link that stops allowing comments removes the composer and its text, and plays on if the composer had paused.

**Editor on a phone** keeps the bar and the Review card. The comment field is always present, docked at the foot of Review (inline in the card when the layout is 30rem tall or less; the keyboard does not count), with a **Your name** line until this browser knows the name. Typing creates the draft, nothing pauses, and after Post it stays, empty and unfocused (the Review stage takes focus). The Player also has Comment (icon-only 44 px in a folded frame, where a host's and a desktop or tablet guest's Comment is hidden) and the Undo and Redo pair, each with its reason when unavailable; long-press or right-click either to open History.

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

**Header stage labels** (tablet and desktop; a phone uses the bottom tab bar): unless the header is busy (below), every label shows from 820 px, or whenever the header holds all five and a project name of about 12 characters (84 px at normal text), so iPad portrait and 150% or 200% text get words; on a touch screen at 768 px and 100% text only the active stage keeps its label. When the header is too crowded it gives up, in order, stopping at the first step that fits ([`useStageLabelFit`](../gui/web/src/system/useStageLabelFit.ts)):

1. The left column takes spare width, so the Stage bar sits right of centre.
2. Tabs and column gaps tighten.
3. The Save indicator shrinks to its icon (24 px fine pointer; 44 px on a phone or coarse pointer), with Retry and Download a copy in its popover.
4. The Record word gives way to the take clock while a take runs.
5. Only the active stage keeps its label; the others show icons with tooltip and accessible name.
6. People shrink to one avatar and a count, then the count goes (the Project menu still lists everyone on a host link).

With room the bar is centred; a busy header at 1100px and wider can also take these steps, at 200% text the bar gains labels, and on a tablet at 200% the Stage bar has its own row, so steps 1 and 2 change nothing.

These steps never change accessible names. On a phone up to 36rem wide the host header folds people, Invite and search into the Project menu, so the project name keeps a 120 px floor even after a failed save (a guest link does not fold here; a phone Editor's controls are already behind More). At large text, at 19rem and narrower, the brand symbol and most Project button padding give way to keep that floor; between 19 and 20rem (such as 320 px) Undo and Redo share the name's row and can cut it to about 70 px. While the host follows someone on a phone, a compact Following pill (glyph and a 44 px stop button, since a phone has no Esc) stays in the header above 20rem outside a short frame; otherwise Stop following is in the Stage menu. Stopping returns focus to the Project menu button.

## Browser chrome, safe areas and Home Screen (#1077)

iPhone Safari gives a page no way to hide its bars: `minimal-ui` has been ignored since iOS 8, the Fullscreen API covers video only, and Safari minimizes the bars only while the document itself scrolls ([WebKit bug 231878](https://bugs.webkit.org/show_bug.cgi?id=231878), [bug 266835](https://bugs.webkit.org/show_bug.cgi?id=266835)), which the fixed app shell never does; a hidden scroll runway did not collapse them on the owner's iPhone. Since iOS 26 any site added to the Home Screen opens as a web app with no browser chrome ([WebKit, Safari 26](https://webkit.org/blog/16993/news-from-wwdc25-web-technology-coming-this-fall-in-safari-26-beta/)); the owner confirmed it: **the Home Screen app is the phone's full-screen path.**

- **Fixed shell.** On a touch screen the phone and tablet shells are `position: fixed` and follow the dynamic viewport. The page under them never scrolls or rubber-bands (`overscroll-behavior: none`); the timeline scroller has `overscroll-behavior: contain`.
- **Safe areas.** `viewport-fit=cover`; the shell pads all four sides with `env(safe-area-inset-*)`, and viewport-fixed top-layer panels set the matching insets because they escape that padding. Home has no stage frame, so `.sys-home-column` pads its own top; without it a full-screen webview such as the iOS app draws the header under the status bar (`App.styles.test.ts` pins these rules).
- **Home Screen app.** `manifest.webmanifest` declares `display: standalone`, the name "ShareCut Studio" (short "ShareCut"), theme and background `#1b1815`, and icons rendered by `gui/web/scripts/render-app-icons.ts` (180px `apple-touch-icon`, 192 and 512px PNGs, the mark inside the maskable circle; under `/assets/`, which the relay serves at `/r/{token}/assets/`). It omits `start_url`, so a review link added to the Home Screen opens that link.
- **Add to Home Screen hint.** In an iPhone or iPad Safari tab (not desktop Safari or the Home Screen app), Home shows one card (at least 96px tall) at the top of Recent from the second visit: "For full screen, tap Share, then Add to Home Screen." with a 44px close button. Visits and dismissal are stored per device (`sharecut.homeVisits`, `sharecut.homeScreenHintDismissed`), and blocked storage only means the card never shows. It never shows inside a project.

**Short touch screens** (at most 40rem tall with a coarse primary pointer, a phone held sideways) compact the editor:

- Touch lanes are 72px instead of 104px (3.25rem with large text, so the identity chip and meter stay whole), whatever the saved height, and do not follow the drawer. **Fit tracks to window height** still fills the stage. When two or more tracks would not all fit at 72px but would at 64px or more, lanes shrink so each is whole, and a folded frame's header trims from 49 to 45px if only that makes room. Lanes never shrink below the large-text floor.
- Where the Script sits under the lanes (folded stacked frame), "fit" means the whole stage body, and while lanes are shrunk, or large text leaves nothing to shrink but two or more tracks fit whole only without the Script, the Script pane is not drawn. Only **Script focus**, **T**, the Tools sheet's Script toggle, **Find**, **Fix text** and Review's **Open in Edit** on a word open it (never a resize, rotation or return to Edit). A focused Script field keeps the pane until it blurs. A **Find** or **Open in Edit** from another stage acts once the words have loaded.
- The marker lane keeps its 24px row when empty, so the Snap corner cell stays 48px; clip flags add the clipping row.
- The phone uses 56px avatar-only track headers. Off the phone, from 150% text Edit keeps the default header ([Large text](#large-text-in-the-edit-stage)), and a sideways pane at least 50rem wide keeps the full 10.5rem header so the name reads beside M and S.

**The phone Inspector is the sheet in either orientation** (decision `D-inspector-sheet-no-column`). The phone shell (up to 767 px) holds the Inspector sheet with the Action bar as its dock; a wider phone held sideways is the tablet shell and gets the card beside the selection, except a Viewer or Commenter link, which gets [Listen](#phone-guest-listen).

- The half detent is at least 18rem, capped at `92% - 4rem`, so 320x640 and 320x568 keep the name and first two fields without scrolling; 390x844 stays at 50%. Full is 92%, and its grip target sits at the sheet edge.
- **A volume-envelope point keeps its lane in view.** An `envelopePoint` selection shows **Time**, **Level** and **Remove** in the Inspector (the card on tablet and desktop, the sheet on phone, where the timeline scrolls the point clear above it). The ruler, marker rows and corner cell stay pinned at every height, so a header stays level with its lane and the **Solo on · Clear solo** chip stays visible; to open a lane under them, a touch user scrolls its name clear and taps it (on the phone, its avatar twice). The Level and Time help text stays visible. Each change saves at once as one undo step; one save per track runs at a time with the fields read-only; a failed save stays in the sheet as an alert (**Reload points** for a stale one, **Select the point there** for a taken time).
- Safe-area insets pad the sheet sideways. Playwright cannot emulate them, so only a real iPhone proves them.

On a coarse pointer the track sheet's Name, Person and Kind fields, Range fields and checkboxes, sheet back buttons, the envelope point fields, effect switches and comment composer fields all keep the 44px floor (`e2e/touch-floor.spec.ts` names the dense exceptions; a native `select` needs `block-size` because WebKit ignores `min-block-size` on it). Find-and-replace rows wrap on a coarse pointer. In a touch window under 40rem tall the Script scrolls as a whole with at least 16rem of list; a short fine-pointer window tightens Transcript spacing. `e2e-compat/reachability-sweep.spec.ts` checks these.

Undo and Redo live in the App header (a phone Editor's are in the Player); the phone Inspector sheet never covers the header (the full-screen Inspector, below, takes the whole screen and has its own Undo and Redo). `e2e-compat/phone-chrome.spec.ts` checks two whole 72px lanes at 932×432, Undo and Redo, and a page that never scrolls, in Chromium and WebKit; a real iPhone check remains for the Dynamic Island side in landscape.

DevTools device-mode or a CDP viewport override can leave the CSS viewport at tablet width in a narrower window; a hard refresh does not clear it. Clear the override (or set 390×844) before judging the phone frame.

## Segment library on Home and in a sheet

Home shows saved segments after Recent: 44px list rows when narrow, a table when wide. Each row has **Play** and **More** (Remove from library, which asks inline with Keep focused). Settings has a **Segment library** row that opens the same list, a full-detent bottom sheet on a phone. Controls are `--touch-min` (kit rows at least 44px), names wrap at 200% text and nothing scrolls sideways. Guests see none of this. See [Segments § Studio notice](segments.md#studio-notice).

- **Export as file** (More, on a readable row, host only) opens the share sheet where the browser can share files on a coarse pointer, else downloads. Closing the share sheet cancels; any other share refusal falls back to download and says so.
- **Import** is one 44px button above the list (and in the empty library). It accepts `.sharecutseg`, `.sharecutkit` or `.zip`; the extension decides first, and a renamed zip is told apart by `segment.json` or `kit.json`, without uploading. The picker refuses another file with "That isn't a segment or kit file (.sharecutseg, .sharecutkit).". A bundle dropped anywhere on the page also imports (host only, one file at a time; a drop mixing one bundle with audio imports the bundle and says the audio wasn't added). The list claims every file drag over it, so a drop there never navigates away, and it refuses a file that is not a bundle; audio dropped elsewhere on Home still starts an episode. A new file replaces a waiting preview or error.
- The chosen file uploads and opens a preview sheet (bottom sheet on a phone and tablet, centered card on desktop) with name, kind, length, Play, one outcome line, **Add to library** and **Cancel** (48px footer buttons; a leftover toast is cleared when the preview or an error appears, so it never covers them). On a screen too short to pin the footer (large text on a small phone) the buttons sit under the file's name. A second file is refused only while one is checking, uploading or adding. Focus moves to the primary button when the preview or an error appears. Cancel, Escape and leaving cancel it; a refused file shows the service message with **Choose another file** (the footer Close is named "Close import"). Focus returns to the opener, else Import, the Kits heading or the main region. After **Add** a toast says what happened and the new row is marked.
- **Open in ShareCut** (iOS app only; never a browser tab or guest): the iOS document types offer ShareCut for `.sharecutseg` and `.sharecutkit` (not `.zip`). Files the native host queued open in the same sheet over the current screen, never navigating. A file over 256 MiB is refused before reading; "can't be found" (404) or "couldn't be opened" otherwise. The page reads each file from `GET /api/import/inbox/{id}` and deletes that copy once it hands the file off. Transient failures (network, timeout, 408, 429, 5xx) and 404 leave the inbox copy; a permanent refusal deletes it. The file waits for another import to close, and while a take is armed ("Finish the take, then your file will open.") it retries every second; a held file is not read again. A read that runs 120 s aborts. An add announces to Home and an open library sheet so they read again. See [desktop-packaging.md](desktop-packaging.md).

**Kit import** uses the same button and frame. The preview shows the kit name, an outcome line ("Adds {name}", "Adds as {name} v{n}", "Already in your library, with new segments to add" or "Already in your library"), segment counts and the entries in order (kind, length, placement, note, and New, New version or Already there). There is no Play (a staged kit has no audio route), and a kit fully in the library has Close only. A busy library, full disk or failed write (`kit_busy`, `kit_no_room`, `kit_write_failed`) keeps the file and says how many segments landed ("Added 1 of 2 segments. Choose Add to library to finish."); Add then retries it, as after a dropped connection. Any other coded refusal drops the file and shows **Choose another file**; a failure with no code keeps the preview. Added entries show Already there, both lists are read again after any add, an expired file's error still says how many segments landed, and a server staging-file name is replaced by the chosen file's. Only a 413 or `payload_too_large` reads "That file is too large to import here.".

**Save as segment** (an Action bar More row) and **Insert segment** (an Action bar item at the playhead, a More row for a clip or range) open a card: an anchored 20rem dialog on desktop and tablet, a bottom sheet on a phone, with `--touch-min` controls. Insert lists 44px radio rows, then the placement (Move the rest later, or Play over the episode; music starts on the latter), Position, preview and Insert. In the bottom sheet, the first tap on a radio row scrolls the placement choice into view (keyboard and later picks do not scroll). On a phone the dock folds verbs into More by measured width.

**Kits section** (below the library on Home, and under "Kits" in the sheet; host only, a guest never fetches `/api/kits`): hidden with no kits, no error and nothing to build one from. Rows are lists at every width, at least `--touch-min` tall, with a visible 44px **More** (Edit kit, and Export as file for a usable kit, saved as `<stem>.sharecutkit`). An unusable kit keeps its row with a warning and can still be edited when the library is available; an "Unreadable kit" has no More. In a project, the sheet reads the list again each time it opens. **New kit** (44px) and **Edit kit** open the editor (bottom sheet on a phone, side sheet on desktop): name, ordered segments (Start or End, Move up, Move down, Remove, Version), at most 32 segments and a 200-character name; row buttons are 44px. A saved row is marked and takes focus, and Edit shows the name read-only. A second Start entry gets a note, and Save kit stays disabled with its reason until there is a segment. Edit keeps pins, order, notes and numeric positions unless changed; a changed save stores a new version, an unchanged one nothing, and a stale draft is refused. Existing episodes keep their copies. See [Segments § Kits section](segments.md#kits-section-web).

**Show kit offer** uses the frame's alert slot (below failed and needs-you rows) with 44px **Add them** and **Not now**; the result and **Undo** are a toast ([Segments § Studio notice](segments.md#studio-notice)). `e2e/*-phone.spec.ts` and `e2e/segment-library-iphone.spec.ts` check these sheets at 390 and 320 px, including 200% text.

## Software keyboard and bottom sheets (#1335)

Mobile Safari shrinks only the visual viewport when the keyboard opens and scrolls it under fixed elements, so a sheet sized from the layout viewport loses its header, including **Close**. While any `BottomSheet` is open, [`useKeyboardInset`](../gui/web/src/hooks/useKeyboardInset.ts) fits the sheet to the visible area: header and Close stay on screen, the body scrolls above the keyboard, the header is pinned and a focused field is scrolled into view. A pinch zoom is not a keyboard. On touch input an envelope form focuses its heading, not a numeric field, and Commands and shortcuts opened after a touch focuses Close, not Search (and draws no key hints), so neither raises the keyboard.

**What iOS does** (#1362, measured with a real keypad on an iPhone 15, iOS 17.5): with a field focused Safari shrinks `innerHeight` with the visual viewport (659 to 441 px) and pans it by `offsetTop` (218 px), while the root's `clientHeight` stays 659. So the hook takes layout height as `max(innerHeight, clientHeight)`, calls the keyboard open when at least 80 px is uncovered at scale about 1, and publishes `inset = max(0, covered - offsetTop)`. That covers iOS, Android (`innerHeight` constant, `offsetTop` 0) and iPad Pro 11 (iOS 17.5: `innerHeight` and `offsetTop` unmoved). The simulator hides the software keypad when a hardware keyboard is connected; set `AutomaticMinimizationEnabled` to false for `com.apple.keyboard.preferences` in the device defaults and relaunch Safari (restore it afterwards). For landscape proof, rotate the simulator from a throwaway XCUITest that sets `XCUIDevice.shared.orientation` (the Simulator's rotate shortcut needs accessibility access automation lacks). The landscape envelope sheet is proven only with hand-set values in Playwright, not a real keypad. Rotating a phone across the phone and tablet shells swaps the shell and loses a typed draft; within one shell the draft and field focus survive, but iOS closes the keypad.

**Viewport pan.** After a rotation Safari can leave the visual viewport offset (3 to 20 s; 83 px on an iPhone 15 Plus, 50 px on an SE) with `scrollY` 0, putting the shell's top off screen. [`useViewportPan`](../gui/web/src/hooks/useViewportPan.ts) publishes a pan that no keyboard, pinch or focused field explains, and the touch shells and body-portaled phone sheets move into the visible band (it can still show for one frame). The first touch ends the pan.

**16px fields.** iOS Safari zooms the page when a focused field is under 16px (which also reads as a pinch), so under `pointer: coarse` every `input`, `textarea` and `select` is at least 1rem. Field rules use `--font-size-field`, `--font-size-field-small` or `--font-size-field-current` (or `--font-size-review` / `--font-size-heading`); `tests/test_css_policy.py` enforces it and `e2e-compat/touch-field-size.spec.ts` checks WebKit. Never set `maximum-scale=1` or `user-scalable=no`; that removes accessibility zoom.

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
| **Record** | Launcher with live-take status; the room state is held by the app, so a take survives stage switches | Capture |
| **Prepare** | Import, pipeline jobs, vocabulary | Get audio ready |
| **Edit** | Timeline surface (playhead starts at 0 and holds the center once passed; Ferrite lane gutter; eye popover) and Script surface (transcript), switched by an icon pair | Spatial edit, word fix, suggest cut |
| **Review** | Queue (guests: Comments) | Guest review and comments, approve or reject edits |
| **Deliver** | Readiness and the outputs (Episode file, Chapters, Listen link, Show notes and feed, Clips) with Export | Readiness Fix |

Guests see only the stages their role allows: a Commenter or Viewer link is Review alone with no Stage bar; an Editor link has Edit, Review and Deliver (so it keeps Deliver on a phone). A phone or short frame, or a stage narrower than 50rem, shows Deliver as a list that opens each output as a page with Export in a dock; wider shows a rail beside the open output with Export in its foot. A Listen link is the host's; an Editor sees Episode file, editable Chapters and Show notes and feed, and Viewer and Commenter links cannot deliver.

A tapped tab highlights first and the stage switches just after the next frame paints (after 1 s if no frame is drawn); a press or key sooner runs the switch first. `aria-selected` moves with the stage.

**Header wrapping.** The header wraps when one row cannot hold its controls (20rem and under, as at 200% page zoom or text on a phone) and grows, pushing the stage down. At 20rem and under people, Invite and Commands and shortcuts fold into the header's **More** menu (the **Stage menu** when folded) and the Project menu stays. A host keeps Undo and Redo there; an Editor guest's Redo moves into More (a phone Editor has both in the Player), and Viewer and Commenter links have neither.

**Player bar** never wraps: it stays one row of `--player-height` (112 px at 200% text). Fixed container rules act first:

| Bar width at most | Effect |
|-------------------|--------|
| 60rem | Status text beside an Audio error is hidden visually |
| 50rem | Status pills show only the glyph, the Following detail goes, and in an Audio error so does a host's Comment |
| 40rem | Skip buttons and "/ total" go |
| 22rem | Stop following and speed go; the Following, Updating mix and status pills, Solo text, cuts and speed reason are hidden visually |
| 14rem | Smaller clock |

It then measures itself and gives things up in this order until nothing overlaps and no status text is cut. A long status or pill text is cut short with an ellipsis, and the pill's tooltip keeps it all. Hidden text and pills keep their accessible names:

1. "/ total", then the Following detail, then Status text, then the skip buttons, then the cuts change.
2. **Original** and **Edited** become the letters A and B (the name is then "A Original" or "B Edited", so voice control's "click A" works; with room the words are shown and the name is exactly "Original" or "Edited"). The mix Refresh and Retry links move to the expanded Player.
3. On a tablet or desktop bar, the speed button and its reason go next, then the Hear options chevron with the Following and Updating mix pills and status. A phone bar (no speed button) drops the chevron, then those pills. Stop following goes with the pills.
4. A and B go (the Hear chevron returns).
5. Finally Comment (a phone Editor guest keeps it), Retry and the Audio error pill; an octagon-alert badge on the expand control then shows the error, and its name includes it.

Play and the clock are never given up, nor the Solo pill's glyph and Clear solo X. Removed controls (skip, speed, Stop following, Comment, Retry) are in the **expanded Player**: tap the time on a phone; off the phone the **Expand player** chevron, drawn only when the bar is 40rem or narrower, at fit level 4 or more, in a short frame, or in an Audio error at 50rem and narrower. There, pills and disabled speed reasons wrap with full labels. Following also shows a locate glyph on Play, not color alone. The **Hear menu** (long-press B, or right-click A or B; a touch long-press on A is hold-to-hear) opens beside A and B when the chevron is hidden; with a fine pointer Tab still reaches the hidden trigger, and under touch (screen readers included) it is in the expanded Player (an iPad with a keyboard uses the Expand player chevron). A title names a key only where it works (A on Edit with no suggestion selected, A and B on Review when the edit can be heard, none on Prepare, Deliver or Record).

Targets stay `--touch-min`; the Stop following or Clear solo X tap area is a fixed 44px square so it stays inside the bar at large text. Menu rows on a phone are 44px and omit shortcut hints. `Player.layout.browser.test.tsx` and `Player.measureTouch.layout.browser.test.tsx` check the order and these guarantees, including that a 600 to 900px bar shows no less as it widens; physical iPhone Safari 200% text remains unchecked.

**Short frame.** The frame folds (`useShortFrame`, measured, no breakpoint of its own) when its height cannot hold the header, Player, tab bar, Edit rows and the larger of the lanes' floor (the room floor on Record) and the list floor (`--prepare-list-min` 22rem, portrait only; `--deliver-list-min` 20rem, both orientations, the Deliver dock counting as chrome), when the Player passes 40% of the frame, or on Edit when the corner would cover a lane. On a 390x844 phone Prepare folds from about 152% text. Folding:

- The tab bar becomes the header's **Stage** menu; the Edit rows and corner (zoom, eye and, off the phone, the Script toggle) become the header's **Tools** button and sheet, which on a phone opens full each time; a height the person sets there carries to the next Mix, History or Invite sheet.
- The Action bar in Tools wraps instead of folding verbs into More, so bar verbs stay one tap and at their touch size (rows that always live in More, such as a track's **Level** and Move, stay there); Show and Clear sit on their own row.
- The Player is one fixed 44px touch row (45px with its hairline) at every text size, with no skip, A and B, Stop following or Comment except a phone-shell guest's; speed is removed; Play, clock and Hear menu stay, and the Audio error pill and Retry until the last fit step.
- A folded stacked frame (such as 844x390) gives the lanes their whole height first and the Script the rest, never under its floor; under 15rem tall they share evenly. The corner never floats over a lane at the floor.
- The phone tab labels stop growing at about 177% text; icons stay 24px with 44px targets. Prepare keeps scroll padding equal to its pinned hand-off where that is pinned; Manage and Get can still start behind it right after a failed Prepare audio (known limit).

Folding never hides the Player, on Deliver either. Pinned by `useShortFrame.test.ts`, `App.styles.test.ts` and `e2e/edit-landscape-lanes.spec.ts`.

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

While a project loads, the frame shows the header and Stage bar with skeleton content and a disabled Player ("Loading…"), not the empty-session Start tiles.

**Empty Edit stage** (no tracks, and a link that may import): one centered drop target and nothing else. A dashed frame (at most 560 by 320 px) holds a waveform glyph, the Import audio and Record tiles and "One file per person works best."; dragging audio turns it solid and reads "Drop to add N files". A phone has no frame: the two tiles stack full width, 64px tall. The saved Script and surface preferences are ignored; headers, "+", corner, Script, Action bar, the Timeline and Script switch, overview, range fields, Mix and Tools are hidden; the target scrolls inside the body when too tall (200% text), so both ends stay reachable; Script focus is disabled ("Import audio first."). A guest Editor's Record tile is disabled ("Not available on this link"). The first track restores the layout and focuses Edit; removing the last focuses Import audio. The Player is absent while there is nothing to play, on Prepare and Deliver too ("Import audio to play." stays the reason for Space and agent transport calls). The Start tiles on Home and Prepare hide key chips when no input can hover.

**Commenting (#1338)** is the job of a Commenter or Editor link:

- The Player has a comment-at-playhead control (the bar, the guest card on tablet or desktop, or the Listen dock on a phone Commenter link). Review holds guest comments in the Queue (a phone Commenter reads them in the Comments sheet), with the composer above the card and no Cut, Keep, Find more or Deliver for Commenter or Viewer links.
- On Edit, C, the Player's Comment and Edit's comment verbs open the composer in place (popover by the Player on desktop and tablet; on a phone a dock above the Player in the Action bar's slot, field and Post pinned, the rest scrolling within half the viewport; Escape keeps the text).
- The time chip leading the field shows where the comment lands (the draft, else the selection, else the playhead; see [timeline-comments.md](timeline-comments.md#daw-viewer)).
- A guest's composer shows **Your name** until this browser knows it, then **Posting as** the name with **Change name**; the host's has none. A post is announced politely ("Comment posted at 0:12") and in a toast above the Player or Listen dock. The name (40 code points at most) is stored in a guest-only `localStorage` key the host never reads; a blank name posts under the saved name, else **Guest**, as does a reply.
- On touch (no Shift on the soft keyboard) Return adds a line and the arrow posts; Cmd or Ctrl+Return still posts.
- A Viewer link has no composer.

A share link never opens the Inspector by itself: a stored or remote selection whose target is gone clears silently, and no tab takes on another viewer's selection (see [session-sync.md](session-sync.md)).

**Range fields.** A selected or drafted timeline or transcript range shows **In**, **Out** and **Length** Scrub fields and a **Scope** row of track toggles (at least one stays on) in the phone sheet and the tablet card (the desktop keeps them in the inspector aside). Editing commits the range as the selection. There are no number inputs, Select range or Cancel buttons. With **Select range** armed the range is dragged on the lanes; a waiting agent range adds **Use agent range on selected tracks** (never adopted automatically). The sheet is non-modal (`aria-modal="false"`, Escape, focus restore, no Tab trap, interactive timeline behind).

**Sheet heights.** The bottom `Sheet` resizes on every drawer detent. **Expand**, **Collapse**, the grabber swipe and the height slider use the same stops; a slot where every detent is the same height drops them. At 200% text and above, Full replaces Half where Half would not hold a touch row of body or draws at Full's height, and under a short frame on screens below 27rem (the Record Comments sheet follows its own slot instead); `fit` sheets have no drawer. **Insert segment** and **Save as segment** pin Cancel and the primary in the footer, open full below 40rem, and put the actions at the end of the body below 22rem. Prepare's Advanced steps sheet eases its half-full swap under `prefers-reduced-motion: no-preference`; other sheets, drags, rotation, the keyboard and first open land at once.

**Split speakers…** is a track-inspector button, so the sheet carries it on a phone. It opens Prepare at the Split prompt on that track's Source card; the new lanes are named **Speaker N**, each with a **Speaker name** field and **Hear**.

**The phone Inspector sheet** (design system 9a) has three detents: the **dock** (at least 4rem: the Action bar and any disabled reason), **half** (50%) and **full** (92%). It opens at half, or full where half would not fit the lanes (the dock is dropped there). Where even the full sheet would be under 8.75rem, and at 200% text and above on screens shorter than 22rem (320x568), the Inspector takes the whole screen as a dialog with one header row (name, **Undo**, **Redo**, **Done**).

- **Dock.** The selected object's short name sits at the left (96px at most); the grip above, the one control named "Inspect", draws an up-chevron. Where room remains beyond the verbs and scope chip (at least 3.5rem, never taking a verb's place) the name also carries a chevron as one target of at least 44px that opens the Inspector (focus goes to the grip first, so closing returns there). A single selected word keeps its scope chip and is named by its text behind a dot (filled confident, hollow low-confidence) only where room is left. Verb labels are 10px. As many 48px verbs as fit (More counts one, an A/B pair two) show, the rest fold into **More** in bar order, never the primary or an end control: at 390px a pending edit shows Hear A, Hear B, Keep and a word four verbs; at 320px a pending edit keeps Hear A and B and a word three.
- At the dock detent the header Close is inert, so **Close** there hides the sheet, keeps the selection and returns focus to the opener; dragging past the dock clears the selection, except a committed range (a swipe away is a cancel). While dragging, the dock has no Close. A verb that opens fields (Fix text on a chapter, Adjust bounds, Fade, Move to track) raises a docked sheet to half and focuses the first field.
- **Body.** The target's own fields as Scrub fields (type, drag or arrow keys); no nudge buttons.
- **Grip.** A 36×5 pill with a 44px hit area, a slider named "Sheet height": drag to half or full, or past the dock to clear and close; it follows the finger and coasts to the nearest detent (no slide under reduced motion). A tap, Enter or Space toggles half and dock (full steps to half); arrows, Home and End work from keyboard or screen reader. No Expand or Collapse buttons.
- **Keeping the target visible.** The timeline scrolls the selection above the sheet on open and height change; the Script scrolls the selected words above it (with room for the word, its grips and an 8px gap). Where only the Script header would be in the way at half (320x640 leaves 31px of Script) the header is not drawn and the dock shows **Clear** (which focuses the first selected word); it returns while Find is open, a transcript status shows or a control in it has focus. While Find is open the sheet rests at its dock and the Find bar stays on screen (on a short frame it sticks to the top of the Script); closing Find or **Update** puts focus on the selected word, and closing Find restores the height unless the person moved it. The full-screen Inspector does not change height. When the sheet reaches the top of the Script body, lowering it reveals the word.
- Undo and Redo stay in the App header (a phone Editor's are in the Player); the saved-edit toast docks above the grip. Coach tips stay clear of trim handles, fade corners, floating Selection actions and the Edit corner (waiting for another touch if none fits). The Inspector, dock Inspect and drawer grips share paint with at least 3:1 contrast in every theme; forced colors keep system ink and use highlight for hover and drag.

An envelope point chosen by keyboard or added from the create menu while the track's sheet is open shows **Level** and **Time** there, and Inspect opens them; a timeline tap with that sheet open still selects as usual. Decision record (history; the compact drawer it describes is retired): [touch-editor-decisions.md § Compact inspector](touch-editor-decisions.md#compact-inspector-1051-round-3).

**Auto precision.** A long press on a fade or trim handle (not an envelope point, pending edge or chooser chip) may open it: a jog pad in the sheet's place when the target or neighbour is narrower than a finger, else a direct timeline drag when a step is already at least 4px wide (slower motion moves finer). Slide up on the pad to slow it; **Done** or a tap outside finishes; its instruction ("Drag in the box below to trim. Slide up to go slower. Tap Done when finished.", "move it" for a fade) sits above the pad and is read by screen readers. A quick drag starting on a selected clip's Trim start or Trim end strip trims at once; one starting more than about 44px inside the edge, or on a neighbour, still scrolls. A second finger cancels. The draft survives the handle losing pointer capture, and cancelling a handle affects only the pointer that started it. Detail: [touch-editor-decisions.md § Auto precision jog pad](touch-editor-decisions.md#decision-auto-precision-jog-pad-on-touch).

**Compact header and scrolling.** The compact header uses one vertical spacing at every detent; at 667×360 with 32px root text the full sheet still shows a whole fade field and label. Native Tab reveals a label with its field below the pinned chrome, and envelope focus changes reveal the control without scrolling the page or timeline. Ordinary (noncompact) modifier inspector sheets and range-armed sheets use one scroll owner for chrome, actions, fields and footer (scroll up for **Close**); desktop modifier inspectors scroll as one aside. The phone Inspector keeps its Action bar dock outside the scrolling body. Remaining gaps (mutation errors across shell remount, Firefox layout CI, overlapping Approve) are in [ROADMAP.md § Follow-up](../ROADMAP.md#after-the-beta).

**Mix** (the Edit bar's Mix button or the Tools sheet) is one sheet for hosts and `edit` links (view and comment links have no trigger): a non-modal half/full bottom sheet on a phone, a modal dialog from Tools on a short frame (a bottom sheet on tablet, a centered card on desktop). Rows follow project order with initials, name, M, S and saved Volume. M and Volume save; S stays local ("Volume and M are saved in the mix. S is for your listening and never exports."), and shared playback uses Full mix. While any track is soloed, **Solo on · Clear solo** leads; rows you don't hear go grey, the tile outline dashed for solo, solid for a saved mute. Up to 28rem wide each row has two lines (name up to three lines, then M, S and Volume with 2.75rem targets); wider rows are one 3.5rem line; large text moves Volume to a third line.

- Close and Escape restore focus to the opener (Close has initial focus); leaving by the Stage bar from the keyboard keeps focus on the chosen tab. Leaving the stage closes the sheet and returning does not reopen it. On a phone, Mix and the Inspector are separate sheets, and any dialog that opens over Mix closes it for good. Committed writes continue after closing. A swipe overlay is deferred. (`e2e-compat/phone-mix.spec.ts`.)

Inspector sheets keep the timeline interactive: the scrim is pointer-transparent, so a phone user can drag a pending edge or tap the ruler (a blank ruler tap seeks and clears the selection). Confirmation sheets keep a dismissible scrim; Close and Escape work on both.

**Pending edits on phones** use the same lane-wide region. A suggestion body is at least 24px wide under a mouse and 44px under touch; closer suggestions split the space at the midpoint, so body targets never overlap. Edge handles take input only on the selected suggestion (they stay mounted for `]` and `[`); 44px start/end targets show only when the region is at least 44px wide and the lane has room, else use **Inspect** (focuses Source start). The Action bar carries **Approve** and **Reject** for a split, mute or proposal (**Cut** and **Keep** for a suggestion that removes audio, **Shorten** or **Lower** beside **Keep**; **Leave** and **Reject** for a suggestion to leave) on every edit the viewer may review (a Viewer sees no verb for an ordinary suggestion); no verb card floats over the lane. Where the sheet has no dock, its body keeps the same buttons with Start and End fields under them. Long recovery messages scroll in the sheet. Dense unselected cuts show a label on hover or keyboard focus. The Review Queue lists the edits needing review; Cut all covers only review-required ones.

**Coarse-pointer lanes** are at least 104 canvas px (short screens: see [Browser chrome](#browser-chrome-safe-areas-and-home-screen-1077)); the hit chooser resolves crowded targets. The Seam diamond sits in the top gutter with a 44px square box, and a long press arms the roll.

**Dialogs.** On phones pipeline step parameters open in a modal Dialog (inline on tablet and desktop); Escape and Close return focus to the step and Tab stays inside. An open modal holds every app shortcut (`ui/modalGate.ts`), so Escape does not also clear the selection, nor do Mod+Z, Space or Delete act behind it; typing, Tab and Enter stay native, and a modal may hand named shortcuts through (the full-screen Inspector passes Undo and Redo). An open Inspector sheet also holds Escape. In a project and on Home, modal `Dialog`s are bottom sheets on phone and tablet (a tablet sheet keeps a 42rem measure; footer actions stay pinned); the exceptions are an `end` side sheet on tablet, Commands and shortcuts (a card on tablet, full screen on a phone), and the full-screen takeovers (the Inspector, and Invite at large text). The record-room guest page (`/rec`) sets no shell, so its Dialogs are centered cards; only its Join sheet becomes a bottom sheet, below 37.5rem wide. An anchored one (such as, on desktop and tablet, Save as segment, Insert segment and the speaker popover) stays a non-modal panel beside its anchor. A remounted Inspector sheet stays under a still-open non-modal and does not take focus from a docked **Cut anyway** button; a new sheet still ends with focus on Close when its content also queues an entry focus. On close, focus returns to the control that opened it (`ui/pressedControl.ts`, since Safari does not focus a clicked button).

### Feedback toast

Single pending-edit **Approve** and **Reject** (inspector or Action bar) answer "Approved 1 pending edit" or "Rejected 1 pending edit" with the guarded toast **Undo** when an edit changed (**Leave** answers with the server summary, such as "Applied 1 leave."; applying nothing says "Nothing was applied"). A zero-effect reply says "No pending edits were approved" or "…rejected", with no Undo; a queued send keeps "Still sending." with none. A refused structural edit does not announce approval before the decision completes.

The app toast has one message, optional guarded Undo ("Undo all" when folded edits share it) and Dismiss. It runs 6 s, or 10 s with Undo, pausing on hover, focus, disabled Undo and while it is clipped, including by ancestors or the viewport (for at most 6 s in all). It keeps one instance as it moves between hosts, so the timer and Undo are not reset.

**In the phone Inspector**, the card sits at the top of the scrolling body with the fields (the pinned header is outside). Detent heights are the same with or without it; large text and labels scroll into view rather than reserve a row; Undo, Redo, resize and Close stay visible and on top. At 14rem or narrower the message keeps a line and Dismiss is at least 44px within a 25svh cap; where the cap is shorter than that (very large text) the toast scrolls inside it. A saved edit keeps the focused or just-pressed control. A focused Undo or Dismiss keeps focus across remounts; when it goes (dismissed, undone or removed by another client) focus moves to the Inspector Close, but a sheet behind a modal takes none until it closes, and a selection from another client swaps the sheet and the action moves with the card. Sheet entry focus yields to that action, and a host move that drops it without a blur resumes the timer. The person's own navigation cancels the remembered action. Compact controls use inset focus outlines and the grabber keeps a visible focus. At large text in a short slot there may be no ruler or lane room (known limit). Closing the sheet returns the toast to its floating host above the grip.

**Floating placement.** The card avoids comment fields, the latest pressed control and Play only where they intersect its width. Phone floor: the visible Edit dock and its whole **Inspect** target (the sheet's controls when it takes over), the tab bar or Player (the Listen dock for a phone guest), the host Record room's dock, the pressed control and the comment composer. When its spot only reaches into one by less than the gap under the card it slides into that gap (so Copy link at the foot of Deliver does not push it mid-page); else it moves above the pressed control, or below when there is no room (short phones such as 320x460). On phone Deliver it rests above the pinned Export where that covers neither the pressed control nor a field; at large text it may cover Export until dismissed. Selected clip trim handles and fade corners get the same protection as comment fields on every frame. Comment composer and guest name field get priority on every shell (checked at 844x390 and 390x340; native keyboards, pan and Safari are not proven). Desktop and ordinary tablet rest above the status bar.

If no clear position fits, the resting spot may cover a control: at 320x300 the 62px failure card cannot fit the 53px band between Play and the composer; Dismiss it or enlarge the window. If the floating card covers the lower edge of a phone sheet body with a whole touch row plus gap above, the body gains temporary scroll clearance, removed on dismiss or expiry without moving the card, detent, header or footer (`e2e/share-undo.spec.ts`).

On tablet and desktop, where History is a modal dialog, the toast stays usable over it (buttons press, Tab reaches it, History stays open): the dialog ends a gap above the card and History's menus stay above it. A confirm over History covers the toast again.

Closing a focused toast on Review returns focus to the panel without scrolling. Physical iPhone and iPad Safari checks remain.

### One selection surface table

`inspector/selectionSurface.tsx` holds `SELECTION_SURFACES`, one entry per selection kind (`range`, `transcriptRange`, `clip`, `bleedAttenuation`, `pending`, `shot`, `overlay`, `seam`, `appliedMute`, `track`, `chapter`, `social`, `comment`, `envelope`, `envelopePoint`), each with its inspector body and the screens where it opens a sheet; a tapped word is a one-word `transcriptRange`. A kind missing from the table fails to compile. Selecting alone opens nothing: **Inspect** (I, the Inspect verb or double-click on a clip) opens the Inspector, and an armed **Select range** draft opens it on every shell; Esc or Close shuts it. The Action bar carries the verbs, floating on tablet and desktop and docked above the Player on phone.

On touch the sheet or card body is the Range fields (once a range or draft exists), then the selection's inspector. On tablet a session region keeps the Range fields in the card for every kind without a selected range, so the agent's range stays reachable. `selectionSurface.test.tsx`, `e2e-compat/selection-sheet-zones.spec.ts` and `e2e-compat/reachability-sweep.spec.ts` check this.

### Selection sheet: inspector and Action bar

A selection sheet's body is the inspector; on the phone its commands are on the Action bar docked under it (a sheet with no dock keeps a pending edit's verbs in its body):

- A transcript word offers Copy in More, including on view-only links; a clip offers Cut on the bar. Transcript and timeline ranges use the shared Play/Cut/Mute/Comment/Export sheet, with capability reasons on disabled actions.
- A track offers Remove on the bar (at once, with Undo) and in More: **Level** (opens the track details with focus on Level; drag or arrow keys, no keyboard; with two tracks selected it is disabled with "Select one track to set its level"), and Move track up and down (an impossible direction stays listed, disabled, with "This track is already first." or "…last.").
- View-only guests get no enabled edit action.
- Fades and Ripple delete are clip-inspector controls; Seek join and Play across join are rows in the sheet's More section.

In Timeline, **Select range** arms touch selection on clip bodies and empty lanes, with In, Out, Length and Scope for precision; trim, fade, join and envelope handles keep priority. Editors apply range edits; live Commenters (no published review version) create pending range proposals; Commenters on a pinned link can select Script words only to comment; Viewers see the five actions disabled with reasons (or no Script selection).

### Feature → home map

| Old home | Phone home now |
|----------|----------------|
| Listen hero (play, time, scrub) | Player bar on every stage but Record, only while there is audio or the project is loading (Review always has its Player: dock, guest card or bar); tap the time to expand the Player (a tablet or desktop bar's time is a Go to time field, and its Expand player chevron appears only when the bar has dropped a control); a phone Viewer or Commenter link has the Listen dock instead, which does not expand. A Viewer or Commenter guest and passive listening land in Review (an Editor guest lands in Edit) |
| Mode nav (Listen, Timeline, Text, More) | Stage tab bar: Record, Prepare, Edit, Review, Deliver (`stage.*`, Mod+1 to Mod+5). Edit holds the Timeline and Script surfaces behind a waveform and text icon switch; selection and playhead carry across |
| Comment / Fit | Comment at the playhead in the Player (the bar, or the dock on a phone Commenter link); Fit in the Edit corner |
| Track headers (Mute, Solo) | Lane gutter tap (the whole 56px rail; the avatar is the affordance) selects the track and shows its dock; tap the avatar of the track selected alone again, or **Inspect**, for the track sheet (**M**/**S** toggles and the saved **Level** field; drag the Volume envelope layer for envelopes). The mix sheet adjusts all tracks without changing selection. The phone rail shows the avatar only (its ring shows the playing level); there is no touch drag, so reorder with Move up and Move down in the Action bar's More. On a coarse-pointer tablet the header's **M** and **S** are 44px targets |
| Timeline overlays (layer chips) | Eye popover in the Edit corner |
| Inspector | Selection sheet |
| Transcript tab | Edit → Script surface |
| Comments | Review queue (comments are queue items), and the comment field (above the card for a host, docked at the foot for an Editor on a phone (inline in the card when the layout is 30rem tall or less; the keyboard does not count), opened from the dock's Comment button or the selection bar's, above the dock, for a phone Commenter) |
| History | Edit → History sheet (right-click or long-press Undo, or open it from Commands and shortcuts) |
| Queue / Tighten | Review queue |
| Pipeline | Prepare |
| Commands and shortcuts (`/` or `?`) | The header's Commands and shortcuts button (magnifier); the host's Project menu row of that name at any width; the More or Stage menu row of that name when the header folds; the Settings row of that name in a project; `/` and `?`; opens full screen on a phone and as a card on tablet and desktop, on Close after a touch (tap Search to type) and with Search focused after a mouse or pen |
| Theme | Project menu → Appearance (guests: an Appearance button in the header, or in the header's More menu when the header is narrow, or in the Stage menu when the frame is folded) |
| Show other people's pointers | Settings → Collaboration (host). A guest, who cannot open Settings, has the same checkbox row under Collaboration in the menu that holds their Appearance choice: no new button |
| Status bar chips | Stage bar badges (Review count, Prepare running or needs you, Record live, Deliver ready); **Mix out of date** is the Player bar mix ring (**No mix yet** when nothing is rendered), and a new empty project stays fresh |

### Gestures

The **Gestures** group of **Commands and shortcuts** lists them (on a touch device; a project lists what this link can use, except that the swipe rows show only to the host although a phone Editor can swipe suggestions; Home lists the Home gestures). Rows are non-interactive: arrows skip them and Enter does nothing. Visible command routes remain for the shipped gesture shortcuts, and only shipped gestures are listed; remaining non-drag edit alternatives are tracked in [the touch-editor decision record](touch-editor-decisions.md#acceptance-status). The timeline hold rows name no single command ID, because what a long press does varies by target.

- **Two-finger tap** is Undo on a phone, in a project, for hosts and Editors (ShareCut's own, not an iOS convention); it yields to pinch and rejects delayed, moving or cancelled contacts.
- **Pinch** zooms and never edits: a second finger cancels a one-finger drag or press without saving and restores the selection ([decision](touch-editor-decisions.md#pinch-never-edits-1051-round-4)).
- Timeline touch follows the [touch input grammar](touch-editor-decisions.md#decision-one-touch-input-grammar-for-timeline-editing) ([round 4b](touch-editor-decisions.md#touch-grammar-round-4b-1051)): one finger scrolls and never edits (except a quick drag on a selected clip's Trim strip; a tap in its 44px zone, at most a third of a narrow clip, acts as a body tap); a tap selects; a long press arms a target (a chooser when targets crowd) and only an armed target drags, along its axes, with a brief detent at soft boundaries; a long press on a movable clip body moves it in time within its lane (it bumps at the session start); a long press on empty timeline opens the create menu (split here, comment here, add chapter here, record here on the host, add volume point on a lane showing its envelope, paste when the clipboard has audio), omitting rows the link cannot run. `timeline/inputContract.ts` defines every target's behaviour.
- Thresholds live in `hooks/gestureConstants.ts`: a 500 ms hold with 10px drift, after iOS (0.5 s, 10 pt) and Android (400–500 ms, 8 dp) defaults.
- **Long-press on a Script word** (a tap only places the caret and seeks): hold then drag selects a word range (moving before the hold scrolls; a second finger cancels). Range handles and Shift+Arrow also extend it. The Action bar's Mute (Restore ignored words once ignored) ignores the words for a host; an Editor's Mute mutes the range. A timeline touch selects a clip only on a tap. On coarse pointers words are `user-select: none` with no callout or context menu while a press is armed. Physical iOS and Android verification is still required (CDP touch in CI does not trigger native selection).
- **Script margin buttons** (speaker, time) are at least 24px tall, 44px square on coarse pointers; words stay line-height tall.
- **Double-tap word**: the first tap seeks at once; a second within 350 ms opens Fix text inline (on desktop double-click selects the word, triple-click its sentence). The Script sets `touch-action: manipulation` so browser zoom cannot eat it. Fix text is only for a host or Editor with hydrated words; a Commenter who may select a range selects the word instead, and a Viewer's tap only seeks. A selected range survives a correction that keeps the word count and numbers; one that merges words clears it.
- **Resolve** (host): the Action bar verb, or on a phone a swipe right on the Review queue row (left does nothing on a comment). The toast reads `Resolved comment at <time>` (spoken once) with Undo (10 s; pauses on mouse or pen hover, focus, or while Undo is disabled; not touch contact). A second resolve replaces it. Undo reopens and focuses the Review stage; **Reopen** on the card works afterwards.
- In Review, selecting a comment shows its thread on the card; **Open in Edit** on a pending edit selects it in Edit, and **Inspect** (I or the bar) opens the Inspector from there. The Review panel owns its scroll, so the toast stays reachable. Physical iPhone and iPad Safari checks remain.

| Gesture | What it does | Where / who |
|---------|--------------|-------------|
| Two-finger tap | Undo | Phone, in a project, host or Editor link |
| Pinch | Zoom the timeline | Wherever there is a timeline: host and Editor links, and any link on a tablet or desktop that shows the timeline |
| Hold a clip or handle, then drag | Move, trim or fade it | Host and Editor links |
| Hold where items overlap | Choose which one | Wherever there is a timeline |
| Hold empty timeline | Open the Create menu | Where there is a timeline, for a link that can edit or comment |
| Hold a word, then drag | Select a range of words | Host, and links that can select a range |
| Double-tap a word | Fix its text | Host and Editor links |
| Double-tap a camera shot or overlay | Open its details, as **Inspect** does | Host, on the timeline of a project with video |
| Swipe right on a comment | Resolve it (an Undo toast follows) | Host, in the Review queue |
| Swipe right on a suggestion | Do its main action | Host or Editor (phone), in Review |
| Swipe left on a suggestion | Keep or skip it | Host or Editor (phone), in Review |
| Swipe up on a Review card | Later. On a card taller than the screen it scrolls first | Host or Editor (phone) |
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
┌─ Project   save   ↶ ↷   ⌕ ───────┐
│        Timeline | Script switch   │
│ ┌─ref│░░░░░░░░░░░░░░░░░░░░░░░░░░ │
│ │gue│░░░░░░░░░░░░░░░░░░░▼░░░░░░ │  ← slim sticky gutter + fixed playhead
│ └────┴──── [Fit − + 👁] ──────── │  ← Edit corner
├─ sheet: track / Pending cut ─ X ─┤  ← on a selection
│ M · S · Level / Approve          │
├─ Player: ▶ 12:34 / 58:39 ────────┤
├─ Record | Prepare | Edit | Review | Deliver ─┤
```

The timeline loads with time 0 right after the track headers and the playhead on it, with no gap, even though that is left of center (#1707, Caleb's call of 2026-10-17; it replaced the always-centered line of #385). Playback moves the playhead right until it reaches the center, then holds it while the timeline scrolls. A drag moves content and time together, so the playhead stays under the finger. Padding before 0 and after the end lets a scrub put any time under the playhead; loads, seeks, fit and playback never show the padding.

- **Seek is instant** (ruler tap, jump, Stop): no animation; the playhead goes to the center, or stays left of it near the start.
- **Follow** scrolls only once the playhead passes the center or leaves the view (nothing for a session that fits), and mounting the Timeline follows a playhead that moved while away.
- **Only a person's scroll seeks**, moving time by exactly what it moved the content (sub-pixel included). Fit, recentering and follow are programmatic.
- **Script selection.** Switching to Timeline while paused seeks to the start of a Script-made selection not already in view; while playing it does nothing, and later playback or a seek elsewhere retires it.
- **The session end is geometry:** the canvas is exactly the session, scrubbing stops at its end, and nothing writes back during a drag or fling.
- **Resize** does not seek or stop Follow; a tablet-constrained pan is restored on return to phone unless navigation, seek, Fit, project switch or playback replaced it.
- **Recording preview:** while a take records or is paused, phone users can pan past saved-media end to its provisional needle without moving the saved playhead or seek bounds; a seek, playback move, project switch or Fit ends it.
- **Zoom.** Fit starts at 0 with the whole session in view. Command zoom keeps the playhead's time and place; pinch and Ctrl+wheel (anywhere on the timeline but the headers) keep the time under the fingers and give the playhead the time now at its place. No gap opens before 0.

**Lane identity** is a sticky gutter beside the waveforms: in the narrow rail each lane shows the track avatar (28px, lane color, a ring that follows its level), the lane color on the edge and speaker-first clip labels with durations ("Avery · 17m 26s", else the track name). Tap the rail to select; tap the avatar of the only selected track again, or **Inspect**, for the track sheet (**Mute**, **Solo** and the saved **Level**). Envelopes are on **Volume envelope**. No mixer strip goes in the 3.5rem gutter.

**Arrange density** follows the timeline pane (`@container timeline`), not the window:

| Pane inline-size | `--header-width` | Header chrome |
|------------------|------------------|---------------|
| Phone shell, or pane `< 30rem` | `3.5rem` (in Edit at 150% text and up, see below) | Avatar only, with level ring and lane color; the name is the select button's accessible name; speaker or track moves to clip labels; no grip |
| else | `10.5rem` | Avatar, name, Mute and Solo and the saved level Scrub field (hidden under a coarse pointer and in lanes under 4rem) |

In either form, select one track and choose **More** → **Level** to focus the Level field. Headers never wrap under the lanes. On tablet and desktop a pane under 30rem hides the name and mixer controls (the name stays available to assistive technology), except in Edit at 150% text and up, where the name shows beside the avatar (below).

#### Large text in the Edit stage

From a 24px root (150% text) Edit marks itself large text (a rem container query cannot tell that from a narrow pane). In a pane of 30rem or more the header is the default 10.5rem with Mute and Solo. Under 30rem it keeps the default header form capped at 200px: one row with the 1.25rem avatar and at least 8 characters of name in a 72px lane, Mute and Solo hidden (a muted, soloed or clipped track shows its badge on the avatar; the Track inspector has the controls). Corner and Script header icons scale with their 44px buttons. While the corner would cover a lane it drops under the lanes, which shrink to fit, and returns only once they stop short of it by its height. Nothing changes below 24px. (`e2e/timeline-large-text.spec.ts`.)

Timeline z-index roles keep mixer layer order across shells ([design tokens](design-tokens.md#elevation)).

### Phone — Text

```
┌─ Project   save   ↶ ↷   ⌕ ───────┐
│ HOST                             │
│ so we ┌were┐ talking about …     │  ← tap seeks
│ GUEST                            │
│ yeah and the ┌launch┐ …          │
├─ Player: ▶ 12:34 / 58:39 ────────┤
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

Layout presets (`layout.*`, Mod+1 to Mod+4) were removed with the splitter and bottom dock tabs. **T** (`view.toggleScript`) shows or hides Script, **Shift+T** (`view.scriptFocus`) toggles Script focus, and the divider drags or moves by keyboard. Review and Comments are the Review stage. Mod+1 to Mod+5 go to stages (a browser may keep them for tabs; click the Stage bar). While Script focus is on, on every screen size, **T** closes it (stored) and leaves the collapsed setting alone.

The desktop and tablet timeline pages to follow playback when the playhead nears the right edge or falls left of view. Your own scroll (playing or paused), or a wheel, pinch, keyboard or menu zoom during playback, turns follow off; Play (when Presence Follow is inactive), a project switch or a newly mounted timeline turns it on. A seek while playing reveals an off-screen playhead without changing follow. While paused with follow on, a seek with no surface tag (Player, keys, nudge, jump, media keys, agent) reveals it; with follow off the view stays. **Back to playhead** (`view.followPlayhead`, no key) turns follow on and centers the playhead; with follow off and the playhead out of view a pill of the same name appears at top right of the lanes, announced once politely. Ending Presence Follow by scrolling says "Stopped following". Presence Follow owns the viewport while someone is followed; the phone's fixed playhead is unchanged.

**Linked reveal.** Selecting on one surface shows it on the other without a zoom change or touching a follow pin ([interaction-system.md](interaction-system.md), Selection rule 8). A surface that is not drawn (Script hidden, Timeline collapsed, the phone's other surface) takes the request when it is drawn, once, if the selection is unchanged, the stage is still Edit and, while paused, the playhead is still where the request left it (rule 8 has the other cases that drop it). A paused pinned surface is revealed and stays pinned (the Back to playhead pill hides once the playhead is in view). A selection with no words on the Script shows the word at the seek the click made. Nothing moves focus, the selection or the caret.

The phone dock carries **Show selection** (**Show edit** for a pending edit) whenever the anchor is drawn, before Clear or Close, shown as "Show" (accessible name in full). It takes one dock slot, so one verb folds into More. A dock with neither Clear nor Close, or a pending edit with no timeline time, has none. It seeks to the selection's start on phone (selection unchanged) and asks the Script to show it even just after your own scroll. On desktop and tablet it scrolls the timeline to the anchor without moving the playhead, shown only while the anchor is out of view (interaction-system.md, Selection rule 7).

## Interaction principles

1. One job per phone screen (no timeline + full transcript + inspector).
2. ≥44×44pt targets; fade and envelope hit areas at least 2× visual width.
3. Sheets have Close and dismiss, and never stack.
4. Dialogs cap at `90dvh` with one scroller. Menus use the top layer (or a portal to `body`) and `ui/anchoredPlacement.ts`: below the trigger, flipped above where there is more room, clamped `--menu-edge-margin` inside the visual viewport, capped at `min(90dvh, available height)` with internal scroll. The active phone tab has an accent label and top indicator, no transition under reduced motion; the phone playhead uses `--color-timeline-playhead`.
5. Snap only to on-screen anchors.
6. Listen-first: every edit surface keeps the Player bar and a seek footer.
7. Progressive complexity via `shareMode` capabilities.
8. Waveforms paint at DPR capped at 2. The phone shell uses smaller caches (48 MB bitmaps, 32 MB data tiles, against 128 MB and 64 MB on desktop; [waveform.md § Renderer](waveform.md#renderer)). Phone guests draw pyramid tiles only, never raw PCM.

## Player bar and Edit corner

The transport bar, status bar, tool rail and Edit tool strip are gone. Touch has no Alt, so it splits with the Action bar's **Split**, the S key or the create menu's **Split here** (Alt-click Split is mouse only). Their jobs moved to three places on every shell.

| Piece | Where | Holds |
|-------|-------|-------|
| App header | Top, 48px (phone: 44px under the safe area) | Project menu (Rename project, All projects, Invite, Commands and shortcuts, Settings, Connect agent, Help, Appearance), save indicator, Undo and Redo (right-click Undo opens History), people (24px faces with Follow and Go to menus, a count, the Following pill; phone: one face plus a count), Invite for hosts, search; the Stage bar centered on desktop and tablet. Guests get an Appearance button (in More when narrow, the Stage menu when folded) |
| Stage bar | Header (desktop, tablet) or bottom tab bar (phone, 56px plus safe area) | Record, Prepare, Edit, Review, Deliver with badges, Mod+1 to Mod+5 |
| Player bar | Above the tab bar, 56px, every stage but Record, only while there is audio or the project is loading, except Review (a phone Viewer or Commenter link has the Listen dock instead) | Play and Pause, time, edited length, status, comment-at-playhead (not on a Viewer link), and for the host only **Original** and **Edited** (A and B) and the Solo chip |
| Snap magnet | Track-header corner cell | `view.toggleSnap`, pressed while on, 44px on touch, same place on every frame |
| Edit corner | Timeline corner | Range arm (touch only), Fit, Zoom out and in, and on tablet and desktop the Script focus button and Script toggle (the phone corner is five buttons in one row at 320px), and the eye (View options): a 240px non-modal popover anchored to it with Prosody (host only), Silence shading, Volume envelope, Waveforms post-fader and, with video, Picture chips (44px on touch), Waveform scale Auto, Linear or Log, and amplitude ×1 to ×16. Escape and outside press close it (inside Tools, Escape closes only the popover) |

**Guest header.** A guest's title is two lines (name, then version and Role chip) in the 44px bar. The small controls on the second line press over 44px on touch or when the header is 40rem or narrower (32px otherwise), and the name column keeps at least 6.75rem (or 40% of the header), wrapping the line rather than crushing it; at 390 and 320px a phone Editor's name shows in full on one row. A phone Editor's people, search and Appearance sit behind one **More** (the Stage menu in a folded frame), with Undo and Redo in the Player. A folded Stage menu shows its stage label at 320px and icon only at 19rem and narrower (accessible name unchanged). The frame reserves Edit's rows on first layout, so the header does not change after first paint.

- **Hear menu** (opened as above, or by the Hear options chevron): Full mix (default), Without mix processing, Original. Guests get the mix only. `render.refreshMix` is in Commands and shortcuts and Deliver.
- **Zoom.** Zoom out and in run `view.zoomOut` and `view.zoomIn` (the `-` and `=` steps). At a limit they are `aria-disabled` with a reason, not `disabled`, so they stay tappable and focused. Zoom shows for everyone who can open the timeline.
- **Tablet Inspector** that would cover the Edit corner moves beside it, or above or below with room for its header and fields; the Action bar keeps clear of the corner too. Where nothing clears, normal placement stands (join band picks: [interaction-system.md](interaction-system.md), rule 6).
- **Corner targets** are 44px on a coarse pointer and 32px with a fine pointer.
- **Pass-through.** On the phone's unfolded Lanes view, and a coarse-pointer tablet's corner, a touch on the panel's blank areas reaches what is below (a tap over a clip selects it); buttons and coach bubbles still take their taps.
- **The phone sheet never covers the header row:** its slot starts at the header's bottom edge, so Stage and Tools stay reachable (exceptions: the Record Comments sheet, below, and the full-screen Inspector and Invite takeovers).
- **Split** cuts at once on touch with an Undo toast. Sheets rest above the tab bar and Player; with no Player mounted they rest on the tab bar (screen edge on tablet and desktop).

**Host Record room** (#4660):

- The Comments sheet rests on the Room dock (rail foot in the embedded landscape rail); Devices and others keep their rest; with the keyboard up the keyboard rule wins. On a host phone 30rem (480px) tall or less it starts closed in every phase, so **End room** stays reachable; a sheet the host opened in portrait stays open after rotating until closed. The guest page's Comments sheet rests on the Room dock too. Where half and full draw at the same height (200% text and above), the drawer offers the strip and full height.
- A short landscape phone (568x320, 700x320) takes the landscape layout: header (session, target chip, status pill, End room; the name keeps at least 6rem, wrapping the pill and End room to a right-aligned row), four tiles in a row (at least 5rem, so extra notices scroll), the Comments peek and a 2x3 right rail read row by row (also Tab order: Mute, Comment, Record, then Pause or Stop, More). The peek is the only way to open Comments, and keeps its preview, unread count and pulse across rotation; header text that is still too long ends in an ellipsis; the session name and a locked target chip give the full text in a tooltip. The Stop question opens toward the room. A short frame folds the tab bar into the header when the room floor (15.25rem) plus header and tab bar do not fit; 667x375 keeps it. Guest and producer layout is unchanged; tablet-shell handhelds (812x375) get the desktop room. The Record floor replaces Edit's lane floor on every viewport, so frames fold below about 292px.
- The sheet starts under the room header at every detent, following any Safari pan, so End room stays one tap away even at full. In a slot where every detent is the same height, resize controls and grabber are removed (focus to Close), returning if the slot grows.
- Known limits: in a one-strip slot (360x480 at 100% text) the Comments/Takes tab row only partly shows and the composer needs a scroll. The resize controls are re-decided only when the slot height changes, so a strip that grows or a header that rewraps can leave them stale until the next resize.
- The floor for that placement is 4rem of live text size (a shorter slot spilled the sheet header over the dock). Below it (150% and 200% text on 360x480, 320x568, 375x667 and 390x844, and at 200% on 568x320 and 700x320) the sheet keeps its usual slot, header and Close above the dock, but a sheet the host opened can cover End room until closed. The room's half detent keeps at least 6rem. These sizes come from a size matrix run as a throwaway spec; committed e2e pins 360x480 at 100, 150 and 200%, 320x568 at 100% and 568x320 at 150%. Keyboard-up phone landscape is not measured.
- **Camera video on the host's phone** is a bottom sheet on the Room dock (a panel under the room took the dock's height). It starts under the app header at its rows' height, scrolls with arrow keys from its focus, and stands the Comments sheet down; a dock action, another tile's sheet, the start question, a take change or scrolling the room away closes it. Its **Camera video** line shares the Comments bar row (title and attention dot; the status is in the sheet, and screen readers read it from the line). On landscape it covers the column beside the dock (`LiveRoomVideo.layout.browser.test.tsx`).
- The host recording chip is a Record-stage badge on the Stage bar. The Player's Solo pill ("Solo Rosa" or "Solo 2 tracks") has a Clear solo X (44px) at every fit level and width.

## Desktop / tablet back-apply

Keep the Reaper grid. Track headers carry their clip color at the leading edge. Playback lighting animates only without reduced motion. The avatar ring follows each track's live level, and a clipped track shows a danger ring and badge; **Clear clip light** (a `--touch-min` target) is in track details, not the header, and the light latches under Pause and Stop. Phone lanes are at least 104px (short screens differ, [above](#browser-chrome-safe-areas-and-home-screen-1077)); a taller saved height still applies.

- Appearance is in the Project menu; prosody, silence, levels and waveform view are in the eye popover; adding a chapter is `edit.addChapter` in **+**.
- Fades and envelopes get wider invisible hit targets.
- Status opens its panel: the Player mix ring and the Review and Prepare badges.
- Chrome is capability-aware for guests.
- Pinch-zoom works on the timeline in every shell (browser zoom does not fight it); only the phone has the holds-the-center playhead.
- Follow: tablet follows the viewport like desktop. Phone is listen-along: the pill sits by the faces, the followed face's ring thickens and Play wears their color, the Player keeps a pill only to say why a follow is partial, scrubbing unfollows, and Timeline colors the needle and draws other ghosts (never your own).
- Headers lock vertically with lanes in one scroller; ruler and marker row stay pinned. Zoom hit-tests the time column, not mute or solo. Desktop and tablet keep a vertical scrollbar so width stays steady; the phone shows it only on overflow.

Do **not** bring phone bottom-nav or the fixed playhead to desktop.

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

- Vitest: `useViewportClass`, `BottomSheet`, `stage/frame/StageFrame.test.tsx`, follow live region, `stage/hosts/paletteCoverage.test.tsx` (every removed menu command is still a catalog command or has a rendered home).
- Playwright: phone `390×844` asserts `.stage-frame--phone` and the tab bar (`e2e/stage-shell.spec.ts`); `e2e/overlay-viewport.spec.ts` for menu and dialog reachability at `1280×715` and `390×844`; `e2e/presence-follow.spec.ts` at 390, 820 and 1440; `e2e-compat/timeline-scroll-end.spec.ts`. Specs reach chrome only through `e2e/stageNav.ts` ([testing-e2e.md](testing-e2e.md#stage-navigation-helpers)).
- Manual and guest parity: [`gui/web/e2e/PARITY.md`](../gui/web/e2e/PARITY.md).

See [`gui/web/README.md`](../gui/web/README.md) and [gui-integration.md](gui-integration.md) § Responsive shells.

### Transcript speaker editing

Tap a speaker label to rename or reassign every turn on that track; the editor wraps inside the Script. Coarse-pointer labels and input use `--touch-min`. Hosts and `edit` guests can save.

### Transcript find and replace

The Script's **Find** button, or the Commands and shortcuts action, opens **Find and replace** on every shell (from another stage it opens Edit and shows the Script, in Script focus where it has no room). Inputs and preview wrap and scroll without replacing the transcript. Hosts review source-keyed changes and apply the set as one Undo; differing word counts warn about source-span timing first. Guests keep the text-correction limits. See [daw-editing.md](daw-editing.md#transcript-find-and-replace).

### Crossfade length on Timeline

Select a Seam diamond to set **Length** (0 up to what the clips leave) in the seam sheet; a drag shows the draft overlap and release saves one coupled join change; cancel restores it. Unequal stored fades stay until an edit sets both equally. Moving clips without dragging: [daw-editing.md § Move clips without dragging](daw-editing.md#move-clips-without-dragging).

## Lock screen and background playback on share links (#3785)

A guest on a share link can lock the phone and keep listening; the lock screen (iPhone) or notification (Android) shows the episode title, real duration and moving position, and sends Play, Pause, second skips and scrubbing to the page. Host pages register none of this yet.

**What the OS adopts as Now Playing.**

| Platform | Without the keep-alive | With it |
| --- | --- | --- |
| iPhone Safari | The Web Audio context, which cannot seek, so iOS drops skip and seek, draws track arrows and never reaches the page | The keep-alive `<audio>` element: seekable, routes commands to Media Session handlers |
| Android Chrome | Nothing: Chromium builds a session only from media elements longer than 5 s | The same element |

**One owner:** `useOsMediaSession` alone writes `navigator.mediaSession`. It stays off until playback starts once on the link's project, then stays declared through pauses until the project changes or the page unmounts. The title is the project name; no artist, album or artwork. It is re-applied only on a discontinuity (play, pause, seek, rate, duration, preview), never per frame.

**Handlers.** `play`, `pause`, `seekbackward`, `seekforward` (15 s unless a positive `seekOffset`) and `seekto` run the Player's own commands, so they break a Follow like its buttons. `previoustrack` and `nexttrack` are null; `stop` is not registered (Chrome pauses the element anyway, keeping the place). A locked page paints no frames, so `pause` first copies the audio clock into the playhead.

| State | Lock-screen Play | Lock-screen Pause |
| --- | --- | --- |
| No preview, episode paused | Play | nothing |
| No preview, episode playing | nothing | copy the clock, then pause |
| Source preview playing | nothing | preview stops, episode playback off, Follow breaks |
| Source preview ended, `isPlaying` either way | preview released and the episode plays (refused, entry cleared, if no tracks remain) | as for a playing preview |

A playing preview clears episode progress; when it ends normally the paused episode is reported at its held playhead, and followers get the playing state and held position on resume. A seek to or past the end keeps the position at the duration and pauses; the next Play restarts at zero. The OS shows Pause only while something is audible. An OS Play on the element itself is honoured only when the Player would honour it and no preview is held; otherwise the element is paused again.

**The keep-alive** (`audio/playbackSession.ts`): one silent 8 kHz 16-bit mono WAV of 6 s from a `blob:` URL, looped, never muted, created on the first Play so opening a link never takes the lock screen from the listener's own music. Engine rules: the page CSP allows `blob:` not `data:`, Chromium ignores elements of 5 s or less, and WebKit excludes muted ones. `navigator.audioSession.type` becomes `"playback"` and is never reset. It applies to host episodes and live share links; pinned Viewer and Commenter links play the review MP3 through `useAudioTransport`'s one `<audio>`. Pause keeps the element ready; disposing the guest engine unloads it and revokes the URL. An OS stop (the element's `pause` event, or the context's `statechange`) pauses without ending a Follow; if the OS resumes the keep-alive after a call or Siri, the episode resumes.

**Only a device proves the iOS and Android UI** (Playwright proves registration, real transport and the CSP blob load). Checklist (force-quit Safari first; note iOS and Chrome versions):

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

If lock-screen Play shows Pause over silence, move the `isPlaying`-to-element mirror onto a synchronous store subscription. If sound stops at lock on an iOS version with the background audio-context regression (WebKit bug 261554, fixed in iOS 17.5), route the context into a `MediaStreamAudioDestinationNode` played by the element. Neither ships until a device shows the failure.

## iPhone model downloads: trust roots and the failure cause (#4195)

The iPhone app downloads RNNoise and the whisper.cpp model with `urllib` inside the embedded Python, which has no OpenSSL trust roots and cannot see Apple's, so a default context verifies nothing and every download ends `CERTIFICATE_VERIFY_FAILED`. A whisper.cpp model counts as downloaded only at exactly the pinned size; Get replaces any other ([model-inventory.md](model-inventory.md#iphone-whispercpp-host)).

- **One context.** `asset_sources.https_context()` builds it: on iOS `ssl.create_default_context(cafile=certifi.where())`, verified with host-name checking, never an unverified fallback (a missing or unreadable PEM reads `trust_store_missing`). Elsewhere urllib's own default is untouched.
- **The PEM ships in the app.** `scripts/ios/build_payload.py` fails when `certifi` or `certifi/cacert.pem` is missing or holds fewer than 50 certificates; the "trust store" release check repeats it on the built `.app`. That check does not cover the `_ssl` and `_hashlib` modules.
- **The cause.** A failed download has a kind and a sentence; a `network` failure also records why, from a closed set: `tls_verify`, `tls_handshake`, `trust_store_missing`, `dns`, `timeout`, `refused`, `reset`, `redirect_refused`, `offline`, `other_network`. It comes from exception types, never text, so no URL, host or path enters it. A mid-transfer TLS failure is `tls_handshake`, a body cut short `reset` (a CDN cut is retried from upstream). With several sources, the last cause that names something wins. It is absent for `http`, `pin_mismatch`, `disk` and `configuration`.
- **Where to read it.** `"cause"` is on the failure record (`/api/bootstrap`, the job snapshot, the MCP models tool) and in the support report: Help > Report a problem, `report.json`, the failed `bootstrap` job in `jobs`. It is host only; the Models sheet and setup card never show it. The log line (class names only) reaches a file only if the iOS build writes one, which is not confirmed.

**Device proof (the issue stays open until this is done on a TestFlight build with an empty model cache):**

1. Start from an empty model cache: delete the app and install the TestFlight build fresh. (Settings > Models can Remove an installed model from its row's more menu, but a fresh install is the proof run.) Open the Models sheet (Settings > Models) and press Get on Noise reduction (RNNoise) and on the recommended 190 MB transcription model. Both rows must finish. Also run the 60 MB "Less accurate" option once, and record which variant each run used.
2. Transcribe and denoise a short synthetic clip with the downloaded models. A pre-seeded model file does not count.
3. Note the build number. If a row fails (its button reads Try again), open Help > Report a problem, send the report, and read `cause` from the `bootstrap` entry of `report.json`'s `jobs` list: `tls_verify` with the new build means the PEM did not verify (check the device clock and any content filter), `trust_store_missing` means the PEM is not in the bundle, `dns` or `timeout` means the network, `reset` during the large file means the transfer was interrupted (keep the app in the foreground).
4. A Simulator run does not count as proof. The embedded interpreter has no entry point for ad hoc commands, so there is no cheap reproduction to run; the unit tests cover the classification.

The error the original November build hit cannot be recovered: it recorded only the generic sentence.

**The sentence.** For `tls_verify`, `tls_handshake` or `trust_store_missing`: "Couldn't make a secure connection to the download server. Check this device's date and time, then try again." For `offline`: "Downloads are turned off on this machine." Any other `network` failure: "Couldn't reach the download server. Check your internet connection and try again." The Models sheet, setup card, `podcast bootstrap` and MCP models tool show the same.

An iOS mirror base (`PODCAST_BOOTSTRAP_CDN_BASE` is not set by the iOS shell) is a separate follow-up.
