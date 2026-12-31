# Using ShareCut Studio on mobile

ShareCut Studio works on your phone, not just your desktop. The mobile version isn't a shrunken-down desktop — it's designed around what you actually do on a phone.

> **Google Docs:** use **Copy Markdown** on this UX site, then paste into Docs. Keep this page as the source of truth.

## Five stages, one job each

At the bottom of the screen you'll see five tabs, one for each stage of making an episode. A tab lights up as soon as you tap it, a moment before its stage appears. At large text the tab names stop growing once they reach 5% of the width of the bar, so they never run together (the icons stay the same size and only the 44 px touch targets grow), and on Prepare in portrait, where the list needs room, the tabs move into a Stage menu in the header so the list keeps more of the screen. When the header is narrow (20 rem and under, including at 150% and 200% text on a phone), people, Invite, and Search fold into the header's **More** menu (or **Stage menu** when folded) while the Project menu stays in reach. On a phone host the header folds its right side at 36 rem and narrower: people, Invite and Search then live in the Project menu, but while you follow someone a compact Following pill with a 44 px stop button stays in the header (above 20 rem and not on a short screen; narrower, Stop following is in the Stage menu), and stopping returns focus to the Project menu button. The player sits just above them on every stage once the episode has audio. When the player is narrow it gives up controls two ways. Fixed widths hide some of them: at 50 rem and under a status pill is its glyph (its name stays in the tooltip and for a screen reader), the Following detail goes and, in an audio error, a host's Comment goes; at 40 rem and under the skip buttons and the "/ total" go; at 22 rem and under Stop following, Clear solo and the playback speed button (where drawn) go; the Following, Solo, Updating mix and status pills, the cuts change and any disabled speed reason are hidden visually (a screen reader still reads them). On top of that the player measures what it holds and gives up only as much as needed for the controls to fit without overlapping; a long name is cut short with an ellipsis. It gives up the "/ total", the detail of who you follow, the status pills' names, the skip buttons, the cuts change, then the words Original and Edited become the letters A and B and the mix Refresh mix and Retry links move to the expanded player, then, where drawn, the playback speed button, then other pills and secondary actions. A and B give way to the Hear menu at measured fit level 9, so they and Comment can stay below 22 rem when they fit. At the final level (10), Comment and Retry give way and the audio error pill is hidden visually; a phone Editor guest keeps Comment beside Undo and Redo. A recognizable locate icon on Play indicates Following even when the pill text is hidden, and the named Following status stays accessible. On a short screen (a phone held sideways, or a small phone at large text) the player is one touch-height row: the skip buttons, A and B, Stop following, Clear solo, the playback speed button and a host's Comment leave it, and the pills other than Audio error, the cuts change and the status are not drawn but a screen reader still reads them. Audio error, Retry and a phone guest's Comment stay until the measured fit hides them. At the final fit in an audio error, including the tight layouts on 360 or 390 px phones at 200% text, a visible non-color error badge on the existing expand control, with an accessible name, indicates that Retry is in the expanded player. Where A and B are drawn and the hear menu button is hidden at a tight fit, on a fine pointer Tab reveals the button and its focus ring over A and B, and Enter opens the menu; under touch, use the expanded player instead. If a focused skip or Stop following button gives way, focus moves to Play. When the focused Hear options, A or B, Comment or Retry button gives way, focus moves to the expand control if it is visible, otherwise Play. The expanded player holds the displaced controls, including the skip buttons, Stop following, Clear solo, A and B, Comment, the cuts change, the pills, playback speed, the hear menu and Retry. Its pill labels and disabled speed reason remain readable and wrap as needed, and Retry and Comment have visible labels. Tap the time to open it on a phone; on a tablet or desktop the time opens a Go to time field instead, and a small Expand player chevron beside it opens the expanded player when space is tight or in an audio error on a narrow bar. A phone bar never draws the playback speed button. The Listen dock carries it between the Back 15, Play and Forward 15 cluster and Comment; from 20 to 24.5 rem (320 to 392 px at normal text) it moves to the readout row so it keeps a 44 px touch target (a Viewer's dock keeps it there below 20 rem too, at any text size; a Commenter's dock wraps at larger text and folds), and a folded dock (a short landscape phone) drops it. Chosen speed is kept on this device and works on published review versions, host episodes and live-episode links with natural pitch; while following someone it plays at their speed, and on a live episode or link in a browser that cannot keep pitch natural it falls back to 1× and shows the button disabled with "Playback speed isn't available in this browser."

A screen reader hears one page heading on every stage, naming the stage and the episode, such as "Edit - Episode 14". Nothing visible changes.

| Stage | What it's for |
|-------|---------------|
| **Record** | Start or join a recording and see a live take. |
| **Prepare** | Add audio, see whether it is getting ready, and fix what it needs from you. The **Getting ready** summary comes first and opens like a disclosure; Sources, Help the transcriber (Names and terms, Word list) and Cleanup follow. A separate Checking recordings for edits row stays reachable even when Getting ready is folded, and does not block the hand-off. **Advanced** sits inside the opened Getting ready summary and is also where a running job is cancelled. It opens a bottom sheet titled Advanced steps: the step list opens at the full detent, a step's settings sit at the half detent, and any height you set (drag, the expand and collapse buttons, or the sheet-height range) stays across the list and a step until the sheet closes; a collapse to the strip does not carry onto the next view. The hand-off button to the next stage is secondary, with a reason, while work is running, and turns primary when everything is done. |
| **Edit** | Edit audio. A switch at the top flips between the **Timeline** (waveforms, split clips, fades and joins) and the **Script** (read the transcript; choose Correct to edit a word or ignore it, or Select to suggest a cut or ignore/restore a range). With no tracks yet, Edit shows only a drop target with two full-width buttons, Import audio and Record; the player, the Script, the dock and the zoom controls arrive with the first track. |
| **Review** | Play through, read and leave comments, and approve or reject suggested edits (the Queue, where comments are items; a guest sees Comments). This is where review links land. |
| **Deliver** | A list of outputs, each opening as its own page, with Export in the dock above the Player and the Player folded to one row on a short frame. When the Chapters rows are narrow at large text, each chapter shows its time and title on separate full-width lines. Play from and Remove sit below, side by side when there is room. Clip card actions (Use clip / Don't use / More) wrap within the card when space is tight. |

You won't see everything at once, and that's intentional. Each screen shows what you need for the task at hand. Timeline clip labels lead with the speaker name when one is set, then show a readable duration such as "Avery · 17m 26s"; narrow labels clip visually while their accessible names keep the full identity.

On a touch screen with no pointer, the Start tiles do not show keyboard shortcuts. On a laptop, or a tablet with a pointer, they do. On Home with recent episodes, Import audio and Record stay side by side in the bottom bar. When the bar is narrow at large text, the icon moves above the label inside each tile so both labels stay readable.

Select a clip to open its inspector sheet. On the phone Action dock the Inspect grip carries an up-chevron at every width, and a clip's name has its own up-chevron where there is room (it never costs a verb, and the name shortens with an ellipsis to make room for it). A selected word keeps its scope chip and shows its text with a confidence dot only where there is room. The phone Action dock’s Inspect grip, Inspector grip and drawer grabber share the same grip ink, with at least 3:1 against the surface behind them. The two fade sliders preview while you move and save together on release, key release, or leaving the control. Escape during a fade preview cancels it and leaves the inspector open. Idle Escape on a fade slider still dismisses the sheet. The opposite edge stays fixed, and the controls clamp to the clip length the opposite fade leaves; no join fade limit applies to a fade you set. The selected track's Action bar **More** menu holds **Smooth all joins**. Pending timing snaps to silence on every Start or End commit. Holding Alt while committing flips the Edit corner's Snap toggle for that commit; touch turns snapping off with the toggle.

In Timeline, the time ruler and marker rows stay visible when you scroll through
tracks. They move with the waveforms when you pan horizontally; the playhead
starts at 0 beside the track headers and holds the center once playback passes it. The phone shows a vertical scrollbar when tracks need more room;
desktop keeps its scrollbar present so adding tracks does not shift the time view.
Pinch keeps the time under your fingers still and updates the playhead before
the new zoom appears.
Resizing or turning the screen preserves playback position and Follow. If a
tablet view has less room to pan, returning to the phone restores the prior
view until you navigate, seek, use Fit, switch projects, or end the preview.

While a take is recording or paused, an aggregate band labeled Recording ·
Take N or Paused · Take N, with a record-red needle, shows its provisional
timeline span even when the Record room sheet is closed. On phones, the pan
range grows with the take so you can scroll to the live needle beyond saved
media; that visual-only pan leaves playback position and saved-media seek
bounds unchanged, including while you pinch to zoom or leave Timeline and
return. An explicit seek returns to normal playback follow. Stop clears the preview, and landing shows the finalized clips.

The ring around each track's avatar follows its live output level. A hollow
ring marks a track whose stem is out of date. A clipped
track keeps a danger ring and badge on its avatar after playback stops. The
avatar stays free for opening track details. To reset the light, tap the
track's avatar twice (or tap it, then **Inspect**), then choose **Clear clip light** in the track inspector. Track-wide automatic edits (auto levels, gate fill, and extracted room-tone beds) appear in the track inspector's **Automatic edits** section with individual **Restore** controls (blocked or History-only records explain why), and Prepare's completed **Clean and level** row and Deliver's **Edits saved** row link directly via **Inspect in Edit** when restorable edits exist. With reduced motion enabled, the
meter bar stays still while clip detection continues.

Every seam shows as a small diamond on the top edge of the lane: filled for a cut, hollow for a split. Tap one to select its seam; touch and hold it, then drag, to roll the seam. The action bar offers Hear, Join type (Hard edge, Fade, Crossfade) and, on a cut, Keep; Inspect opens the seam sheet with a Length field. Individually restorable automatic mutes appear on their affected track with a speaker-slash badge; tap one to select it, hear it, or open the Inspector to **Restore** it (blocked mutes explain why), while non-restorable applied mutes stay thin, untappable ticks.

Where targets overlap, the first ambiguous tap shows the one-time tip "Hold to choose between overlapping items." The tap still picks its usual item. The timeline tips stay clear of the selected trim handles, reachable fade corners, and floating controls; where there is not room for the whole tip, it waits for another tap. Where a seam, a fade and a volume point overlap, for example, touch and hold to open a fan of round items over the timeline, then slide to one and lift to pick it. Until a finger is on an item, the fan says how many it holds ("5 targets here"), and the item that is already selected carries a check mark. Lift on nothing and the fan stays open with "Tap an item, or tap away": tap an item to pick it, or tap the dimmed timeline to close it with no change.

Pending edit regions fill their lane. Select one to reveal its label and review
actions above or below the lane; they stay clear of the edge controls, and a
narrow region does not make the timeline wider. In a dense set of cuts, point
to or keyboard-focus one small region to see its label without labels stacking
over each other. When the compact inspector is open, the same review actions
dock in its pinned header. Every pending edit shows its verbs on the Action bar
(the dock on a phone): Cut and Keep for a suggestion with a cut, shorten or lower
action, Leave and Reject for a suggestion to leave, Approve and Reject for a split,
an exact range or a suggestion with no accept action, and where the sheet has that bar
it drops its own buttons. The timeline card no longer repeats them on the Edit stage. Where the phone
sheet has no bar dock (the compact drawer, and the full sheet at a tight height) the
sheet body keeps the same buttons (Cut and Keep, Leave and Reject, or Approve and
Reject). An exact range's Approve and Reject are disabled
with the reason shown as text on the bar for anyone the bar reaches who may not decide it
(today the host and Editors reach it, and both may). The peek
strip's body shows no verbs, but the card docks into the strip's chrome and shows
them. Elsewhere the card stays beside the selected region and follows the
timeline when the marker lane or the bottom panel changes size.
On the matching track, you can drag a cut's outer start or end edge while the
other edge stays in place. The moving edge follows nearby waveform ticks and
stays inside its source clip. Audition manually adjusted cuts before approval.

## Selecting things

In Timeline, tap a clip or track header to select it; **Inspect** (or a second tap on the avatar of the track selected alone) opens its inspector in a bottom sheet. The track header is the 56px avatar rail (no name, no drag to reorder; Move up / Move down are in the track sheet).
Held sideways on a phone wide enough for it (at least 40rem, such as 667, 844 or
932 points wide), the inspector is a column on the right instead: the timeline
keeps its full height beside it, the player and tab bar step aside while it
is open, and the on-screen keyboard only shortens the column, so its title and
**Close** stay in view. Narrower screens and portrait keep the bottom sheet.
Closing the inspector returns the phone's tab bar. On a tablet, closing the
inspector keeps your Script choice. If you switch from touch to a mouse
while the tablet Inspector card is open, **Close** stays where it was.
Selecting a word in Text can open a word sheet. The comment list in Review seeks to
the comment; comment actions are on that comment's card in the Review queue.

Inspector action buttons, including **Replace audio…**,
the footer's seek and preview controls, keep at least 44 CSS px of height on
touch devices and in the phone layout, including when you use a mouse.
Transcript **Find and replace** row wraps its
controls on a coarse pointer so landscape panels stay inside the panel. At large text
or in a short window, the Script pane scrolls as a whole so its chrome does
not cover the rows under it.
The envelope point's Time and Level, the effect on/off switches and the comment fields and track picks are 44 CSS px tall on touch too. On Edit, a host's or Editor's Comment (the Player's button or C) opens its field in a dock above the Player and leaves Edit current; the field and Post stay pinned at the top of the dock, the track picks and action items scroll under them, and Escape keeps the typed text.

The chips and scale segments in the Edit stage's eye popover are at least 44 CSS px square on touch.

An inspector stays open while the timeline remains interactive behind it. Fine pointers can drag pending-cut edges. On touch, a direct long press on a fade or trim handle may open the Auto jog
pad; envelope, pending edges, and chooser chip grabs keep the grammar drag. Auto then either opens a **jog pad** in the drawer's place, with the line "Drag in the box below to trim. Slide up to go slower. Tap Done when finished." above it (slide up while dragging to slow the move) or drags directly on the timeline with finer steps when the finger moves slowly. Done or a tap outside the pad finishes a jog; a second finger cancels. When the target is too narrow to hit reliably, choose **Inspect** on the Action bar to open the inspector with Source start focused instead. In compact mode, the peek strip's Start and End rows hold timing. The review card docks in the pinned header, and **Expand**, **Collapse**, and **Close** remain available there. When the compact inspector is open, its header keeps Undo and Redo visible at peek, half and full height, and the strip covers the tool rail so the lanes keep their room. Tapping an unavailable history button shows its reason for a few seconds as a message, as in the header, and screen readers hear it too; the inspector content stays clear. Collapsing the inspector to the strip shows the top of its content again. On a phone held sideways at large text the strip fills the screen above the mode bar, with Undo, Redo, Expand and Close on one row, and the nudges are one scroll of the strip away. The Review Queue lists the pending edits that need review. Tap the ruler to seek; a blank ruler tap also clears the current selection. Confirmation sheets keep their outside-dismiss scrim, and Close or Escape dismisses either sheet type.

On a selected clip, a quick drag on its Trim start or Trim end strip trims at once; the strip has a 44 px catch zone that reaches inward from the edge, at most a third of a narrow clip (only on the selected clip; a tap there is a tap on the clip), and a drag that starts farther inside, or on the neighbouring clip, still scrolls. A quick trim shows no toast; the live readout is the feedback. A jog keeps its trim or fade preview after the arming finger lifts, so the pad
can continue the edit before Done saves it. During a chooser-routed timeline
drag, the inspector stays stowed until that drag finishes or cancels, including
when the browser transfers pointer capture from the previous target. Releasing
the finger or cancelling the drag restores the inspector, including after the
drag owner disarms.

While the compact inspector is open, keyboard navigation skips the covered tool
row and reaches Undo and Redo in the visible header. Closing the inspector or
dragging a timeline target restores the tool row. While the inspector is
stowed, its hidden controls are skipped too.

On a short screen with enlarged text, scroll the expanded inspector to reach
its fields. The compact header keeps its close spacing at every height, and
Tab reveals the field and its label below the pinned actions when they fit.

The selection sheet holds the inspector for what you selected. Its commands sit in the Action bar, and the bar's **More** offers Copy for a word and Level (opens the track's details with focus on its Level field) and Move track up/down for a track. For a clip or a range, **Save as segment** is there too: it opens a bottom sheet with a Name field, a Kind select, a line saying what is saved (such as 3 clips, 0:22), and **Cancel** and **Save** pinned at the bottom of the sheet, all 44 px; the Name takes focus, a refusal is explained inside the sheet, and the toast that follows has no Undo.

With only the playhead set, the bar has **Insert segment**, and for a clip or a range it is in **More** too. It opens a bottom sheet (its Expand and Collapse buttons resize it) with the library as 44 px radio rows (a damaged segment shows its problem and cannot be picked), a **What happens to the episode** pair of 44 px radio rows (Move the rest later, Play over the episode; a music segment starts on Play over the episode, every other role on Move the rest later) once a segment is picked (the first tap on a segment scrolls the sheet to it, so the choice is in view without hunting below a long list; a keyboard pick, arrow keys and later picks leave the scroll alone), a **Position** select (At start, At end, At playhead), a preview that says what moves later or that nothing does, and **Cancel** and **Insert** pinned at the bottom of the sheet, so they stay in view while the list scrolls. Insert stays off until the preview is back, the list takes focus, and the toast that follows says where and how long and has Undo. With only the playhead set it is a dock button after Export; with audio on the clipboard it moves into **More**.

The phone and the tablet build this sheet from one table of selection kinds, so what you can do with a selection is the same on both. While a sheet is open, no range control sits behind it. On a tablet, a clip sheet with an agent session range includes its In/Out fields, selected-track checkboxes and explicit **Use agent range on selected tracks** action; opening the sheet does not adopt the agent range.

An iPad held sideways, 1180 or 1194 points wide (Air or Pro 11″), keeps the tablet shell, so **Select range** stays in the Edit corner and + Track and Import stay in the **+** menu. There is no Select or Blade tool: Split is Mod+K, or Alt-click with a mouse; touch has no Alt, and its Split verb arrives with the action bar.

Drags pull to nearby cut points while **Snap** is on. Snap is the magnet in the corner cell above the track headers. A mouse can hold Alt to flip Snap for one drag; touch has no Alt, so the magnet is how you turn it off and on.

Ordinary phone and tablet modifier sheets, and the Select range sheet while it
is armed, scroll together, including the heading, actions, fields, help, errors,
and audition controls. **Cancel range selection** stays in that same sheet
scroll, not in a nested inner scroller. Scroll to the top to reach **Close**,
**Expand**, and **Collapse**. Use **Expand** for more room on a short screen.
These sheets use a taller half height and have no drag handle.

The compact inspector keeps its header and actions pinned outside one bounded
body scroller. Feedback and fields scroll together below that header. Its half
height leaves room for the timeline, with a minimum height for its controls on
short screens. Drag its header or use the **Expand** and **Collapse** icon buttons to resize it.
On a phone, the Tools sheet on a folded frame (for example a phone held sideways, or a phone at large text) opens at full height, so
**Inspect** and the verbs are within reach; drag it down to a smaller height, or close it, to see the timeline. The action bar in that sheet never folds verbs behind **More** because the sheet is narrow: at large text it wraps onto extra rows, so Hear, Fix text and Comment on a selected word stay one tap away, as they are at the default text size. On a folded tablet or desktop Edit Timeline, when the floating track actions cannot fit above the Player, those track actions live in Tools instead. Snap stays in its track-header cell and Clear solo remains directly on the Player. **More** (period) opens its menu in Tools; when the frame grows and Tools closes, the actions return to their floating row.
Resizing the window keeps a focused control
inside any BottomSheet body in view.

When the frame is short or the text is large, the Edit corner folds into the header's **Tools** button. While **Select range** is armed that button carries an accent dot and its name ends with "range armed", so the armed state shows without opening the sheet.

After Split, the new right-hand piece is selected unless you chose something else while it ran. The result message offers Undo for an applied split. A Commenter link instead reports a suggested split and keeps the selection. Queued work stays with the save status until it lands.

To adjust a track's volume envelope, open track details and choose **Show
volume envelope**. Long-press the lane to add a point with **Add volume
point**, or select an existing point, then choose **Inspect**. The sheet shows
the point's **Time** and **Level**; each change saves at once and Undo takes it
back. **Remove point** deletes it. A failed save stays in the sheet with
**Reload points** when the envelope changed under you.

Desktop and tablet editor panels use a resize separator. Escape cancels its
current preview and restores the previous panel preference, including the
default when none was saved. These
view changes do not add project History.

Escape also cancels an active clip body or chapter/social marker preview.
Canceled pointer ownership cannot save on later held movement or release.
Completed edits retain their existing command and Undo behavior.

On a phone, the timeline scrolls the selected clip above the inspector sheet when the sheet opens or changes height, and the Script scrolls the selected words above it when the sheet opens, when it changes height, and when another word or range is picked; when the sheet reaches the top of the Script body, the Script is not scrolled further for it, and lowering the sheet reveals the word.

Selecting on one surface shows it on the other. On a tablet or desktop, picking words in the Script scrolls the Timeline to them without changing the zoom, and dragging a range on the Timeline (when you let go) scrolls the Script to its words. It leaves them where they are when they already show, and it does nothing for about half a second after a scroll of your own, while the surface it would move is following playback, or while you follow someone. On a phone only one of the two is on screen: after you pick words in the Script, switching to the Timeline while paused moves the playhead to the start of your selection, unless you have played or moved the playhead since, and **Show** in the dock does the same from the Timeline.

Use Close or Escape to dismiss an inspector sheet. Closing the inspector
clears that clip selection. While the sheet is open, Escape does not also
run the timeline's clear-selection shortcut. A compact-to-regular inspector remount keeps the Cut anyway button
focused.

Tap outside a confirmation sheet to dismiss it. Original and Edited (A and B) sit in the player on every stage; press and hold Original to choose Full mix, Without mix processing or Original. Mastered export is in Deliver, an unmastered export of a range, tracks or the episode is the Export action in the Edit dock (its options are in More), and project actions such as All projects, Settings and Connect agent are in the Project menu (the project title at the top). Timeline selection, track order, waveform and zoom controls stay in the Edit stage. Phone menu rows are at least 44 CSS px tall and hide keyboard hints.

## Gestures

| Gesture | What it does | Where / who |
|---------|--------------|-------------|
| **Two-finger tap** | Undo | Phone, in a project, host or Editor link |
| **Pinch** | Zoom the timeline | Wherever there is a timeline: host and Editor links, and any link on a tablet or desktop |
| **Hold a clip or handle, then drag** | Move, trim or fade it | Host and Editor links |
| **Hold where items overlap** | Choose which one (a Commenter or Viewer link can pick one to select it) | Wherever there is a timeline |
| **Hold empty timeline** | Open the Create menu | Where there is a timeline, for a link that can edit or comment |
| **Hold a word, then drag** | Select a range of words | Host, and links that can select a range |
| **Double-tap a word** | Fix its text | Host and Editor links |
| **Double-tap a camera shot or overlay** | Open its details, as **Inspect** does | Host, on the timeline of a project with video |
| **Swipe right on a comment** | Resolve it (an Undo toast follows) | Host, in the Review queue |
| **Swipe right on a suggestion** | Do its main action | Host, in the Review queue |
| **Swipe left on a suggestion** | Keep or skip it | Host, in the Review queue |
| **Swipe up on a Review card** | Later | Host, on a phone |
| **Hold a project** (Home) | Open its menu | Home |
| **Swipe left on a project** (Home) | Show Remove from list | Home, on the row layout |

On a device with a touch screen the list is in the app: hosts open the Project menu; guest links use the header's **Commands and shortcuts** button (the magnifier, wide header) or the Stage menu (narrow header). All choose **Commands and shortcuts**, then look for the **Gestures** group. It shows only the gestures that work for your link and screen. After a touch the command rows show no key hints, such as Ctrl+1 or Esc.

## Segment library

Home has a **Segment library** section under Recent: your saved intros, outros, sponsor reads and stings. On a phone each segment is a row with a Play button, its name and a small line with its version (and "3 versions" when there are more), its type and its length, and a More button. Tap Play to hear it; tap it again to stop, or tap Play on another row. More offers **Remove from library**, which asks first: it says it removes the segment ("all 3 versions" when it has more than one), that this can't be undone and that episodes already using the segment keep their copy. **Keep** is selected, and a status line says what was removed. A segment ShareCut can't read is listed with a warning, its id and the problem, and only Remove. The same list opens from **Settings, Segment library** or by searching for **Segment library** in **Commands and shortcuts**, on Home or in an episode. On a phone it is a full-height sheet. Every button is 44 px, and long names wrap at large text. Saving a segment from an episode is in the Action bar's More menu (see Selecting things); inserting one is in the same menu and in the bar when only the playhead is set (see Selecting things).

**Export and import.** More also offers **Export as file**: on a phone or tablet that can share files it tries the share sheet with one `.sharecutseg` file, marked as a ShareCut segment so the sheet can offer ShareCut for it (a kit row has the same **Export as file**, with a `.sharecutkit` file; closing the sheet cancels; if the browser refuses it, the file is saved instead and the status line says so), and anywhere else it downloads the file. **Import**, above the list and in the empty library, opens the file picker and takes a `.sharecutseg` or a `.sharecutkit` file (the file can also be dropped anywhere on the page, on a desktop). Before anything is added, a bottom sheet shows the name and one line: "Adds Cold open", "Adds as Cold open v2" or "Already in your library". For a segment it also shows its type and length and a Play button for the file's own audio, and a segment already in the library offers **Show in library** instead of **Add to library**. For a kit it shows the segments it holds and where each goes, with no Play button and no Show in library; an unchanged kit offers **Close** only. **Add to library** and **Cancel** are 48 px in the footer; with large text on a small phone they sit under the line that names the file instead, so you see both without scrolling the sheet. The toast says what was added, and the list shows the row highlighted for a few seconds. A file ShareCut can't use shows the reason in the sheet and adds nothing. In the ShareCut app on an iPhone or iPad, a segment or kit file you open from the share sheet (Open in ShareCut) shows the same preview over whatever screen you are on, an episode included, and never leaves it: it waits while another import sheet is open or while a take is recording, and opens when that is over. A file the app can no longer find says so. The app's declared document types are what let iPhone and iPad list ShareCut in Open in for `.sharecutseg` and `.sharecutkit` files from Files, Mail and AirDrop; a plain `.zip` goes in through **Import**.

## Kits

Below the Segment library, Home lists your show kits (and so does the Segment library sheet, under a Kits heading): a name, its version and how many segments it holds. A readable kit whose segments are not all in the library is listed with a warning and the reason; **More → Edit kit** lets you repair its entries. A kit ShareCut cannot read has no actions. On a usable kit, More also offers **Export as file**. **New kit**, above the list, opens a bottom sheet with a name and the kit's segments in order; each has a Start or End switch (an intro starts on Start, every other kind on End), Move up, Move down and Remove, all 44 px. Choose **Latest** (the default) or a specific saved version for each entry. **More → Edit kit** opens the saved kit in the same editor with its name read-only, including its saved notes, positions and version choices. A changed save creates a new kit version, an unchanged save creates none, and if the kit changed in the meantime ShareCut keeps your draft and asks you to close and reopen the editor. Episodes already using a kit keep their existing audio. A kit file chosen with **Import** shows a preview of the kit and each of its segments before anything is added.

## Show kit offer

When you open an episode that has audio and no inserted segments, and your library has a show kit, the frame's alert slot asks **Add your show's intro and outro?** and names what it would add. **Add them** and **Not now** are 44 px buttons beside or under the text, wrapping under large text; nothing is added until you tap. After adding, a toast says what went in with **Undo**, which takes back the kit one entry at a time. **Not now** hides the row for that episode on this phone. Once in, an intro, ad or outro that plays between the talk keeps its place when you cut or insert time before it; music under the talk stays where it is.

If an inserted segment has a newer library version, the same alert slot names the segment or counts several and asks the host to select one copied clip. **Keep current audio** dismisses the notice for those versions while the episode stays open; it writes nothing. When exactly one copied clip is selected in Edit, **Review update** previews the compatible newer version and unchanged placement/length. **Update selected clip** is a separate confirmation, changes only that copy with one Undo, and never runs automatically. An incompatible or stale preview leaves the current audio in place.

## Following someone

If you're collaborating, you can follow another person's view. On mobile, the
app follows their mode, selection, and playback where those are available.

Your phone does not show their mouse cursor.

To stop following, scrub the timeline or tap the × on the Following pill in the header. Tap a face to Follow someone or Go to where they are once.

## What's different from desktop?

A few things live in different places on mobile:

- **Comments** are in Review. Where the Player shows **Comment**, it starts at the playhead. A Viewer link has no Comment button.
- **A review link on a phone (Viewer or Commenter)** opens Listen: the transcript (or, when the link has none, the chapter list or a cover), one comments row (only while the link holds comments, suggestions or something needing attention), and a player dock with the overview strip, Chapters (absent when the link has no chapters or the chapter list already fills the middle), Back 15, Play, Forward 15 and, on a Commenter link, a Comment button (a folded frame, such as a short landscape phone, cuts the dock to one row: Back 15, Forward 15, the total, the chapter name and the Comment label give way). A Commenter's comment field appears only after you tap Comment, which pauses an episode that is playing and plays it on again when you post or close, unless you touched Play or Pause first (a Viewer link has no Comment button and no field). Comments and Chapters open as sheets
- **History** is a sheet in Edit; the **Queue** and Comments are in Review, and the pipeline steps are in Prepare
- **Gestures** has a reference list in **Commands and shortcuts** (the header's magnifier)
- **Mute/Solo and Volume** for a track: tap its header row on the left side of Timeline
- **Solo on · Clear solo** sits above every tab while a track is soloed, so you can see why other voices are silent and turn solo off in one tap
- **Video studio** (hosts with video turned on) opens as a bottom sheet. A screen reader hears its Program row as "Program in Video studio", or "Direct the show in Video studio" while the row offers that card, so it is not confused with the Program row in Edit behind the sheet. Its Export tab makes one clip, or every approved clip in one go, with one shape, frame rate and captions for all; a clip that can't be made doesn't stop the others
- **Audition and export**: Original and Edited are in the player (press and hold for the other choices); export is in Deliver
- **Safari page zoom** wraps Play, time, and Comment onto another row instead of covering History
- **Undo and Redo** are the two arrow buttons in the header at the top (on an Editor link they move into the player once the episode has audio). When one can't be used, it's dimmed, and tapping it shows the reason for a few seconds, such as "Nothing to undo". Tapping again while the reason shows doesn't add a second one.

The phone layout groups controls by task so they fit a smaller screen.

## Tips

- **Review** is the fastest way to review. Play through and read comments in the Queue.
- **Script** with "Follow" on will highlight words as the audio plays — great for catching transcript errors.
- **Undo and Redo** sit in the header. + Track and Import are under the **+** below the last track header. A **two-finger tap** also undoes your last action, and History is a sheet in Edit (right-click Undo).

On a short landscape tablet, press **T** or use the Script button to hide the Script and leave room for the tracks.

### Full screen on iPhone

Safari's address bar and toolbar take a lot of room, especially with the phone held sideways, and Safari doesn't let a web page hide them. To get the room back, **add ShareCut to your Home Screen**: in Safari's Share menu, choose **Add to Home Screen**. Opened from its icon, ShareCut runs full screen with no browser bars. From your second visit, a card at the top of Home says so ("tap Share, then Add to Home Screen"); **Dismiss** hides it on that phone for good.

When you turn the phone upright during playback, the Player sits above the stage tabs. Tap **Pause** to stop playback, or tap **Review** and then **Edit** to return to the timeline without stopping.

**The ShareCut app on iPhone** (Simulator build while #3810 is in progress) has no Safari bars: the Studio fills the screen and keeps its bottom bar clear of the home indicator. It has no folder picker, so Home draws no **Open other…** or **Find…**, and a moved episode says to remove the card. If the app cannot start, it says what happened in one sentence, with **Try again** as the control when trying again can help.

Held sideways, tracks get shorter so at least two whole tracks fit on a 932×432 screen, and the controls keep their full-size touch targets. The marker band under the ruler keeps its row, so the Snap magnet above the track headers stays in the same place. The layout also stays clear of the camera cutout and the home indicator. On a short screen the app header and a bottom sheet's header each fit on one row: the sheet's title shortens with an ellipsis, and Undo, Redo, Expand and Close stay at full touch size. A sheet has no half height when that height could not hold its header and one row of content, so it opens at full height instead. The same holds at large text (200% and above): a drawer sheet whose half height cannot leave a touch row of body under its header opens at full height without changing the height you set. At 200% text this includes every phone up to 390×844 held upright, however much room the compact header leaves, except the Record room's Comments sheet, which follows its own slot (at 375×667 it opens at half height). At full height its header is the title and **Close** on one row: there is no higher height to expand to, and **Collapse** is hidden. The height slider steps between the strip and full height; at the strip, **Expand** is visible with the accessible name "Expand to full height" and opens it. When even full height is too short, a phone held upright lets the sheet cover the app header until it is closed; held sideways the sheet stays under the header. The track and clip Inspector sheet is different: at its half height it keeps enough room (18 rem when the screen allows, staying below full height and leaving timeline tracks visible above) for the selection name and the first two fields without scrolling even on small phones (320×640 and 320×568), while taller phones stay at half the lane area; where even the full sheet (or, on a desktop or tablet, the card) would be under 8.75 rem tall, which large text on a phone held sideways does, or a screen shorter than 22 rem at 200% text and above (a 320×568 phone), the Inspector takes the whole screen as a dialog with one header row (its name, **Undo**, **Redo** and **Done**) over every section, so no field is left in a sliver and the content keeps the room. On a tablet-sized screen held sideways (such as 844×390), the tracks stack over the Script and every track shows whole, with its trim handles clear of the Script toolbar, even at 150% text; the Script shrinks to its toolbar and a line of text, and you scroll it or open it from **Tools** to read more. In Safari with its bars showing (about 852×269), two tracks get a little shorter so both show whole, and the Script is not shown under them: open **Script focus** in **Tools** to read it. The same happens with large text when two tracks fit only without the Script, such as at 844×390 with 175% or 200% text: the tracks keep their height, and the Tools sheet's Script toggle, **Find** or **Script focus** opens the Script. When the Script, view and zoom controls would cover a track, they move into the **Tools** button in the header, so the tracks stay clear and their Mute and Solo buttons stay reachable. The frame also rechecks the fit when the project loads and its action dock fills.

Recording with the phone held sideways, the Record room puts its controls in a two-column strip on the right edge (read row by row: Mute and Comment, then Record, then Pause or Stop and More, the same as the Tab order), the tiles in one row, and the session header on one line when it fits. The session name, the Where-this-session-goes chip, the status pill and End room share that header. When they do not fit in one row, the header takes a second row (more at large text). The name never shrinks below about 6 rem (the whole name when it is shorter), and the chip text and pill keep their words. Only a very long name, or a chip text still too wide for the header, ends in an ellipsis. On a short screen the stage tabs fold into the header's Stage menu so they never cover the controls. **Comments** is the bar under the tiles, with the latest comment and the unread count. Its sheet opens under the room header so End room stays reachable (on the smallest phones that leaves a one-strip sheet that scrolls, and at larger text sizes the sheet can still cover End room until it is closed), and after Safari shifts the page down following a rotation the sheet moves down with the header. When the sheet's room is a single short strip (a small phone at 100% text), it has no **Expand** or **Collapse** buttons and no height slider, only **Close** and the comments. At 200% text on a very short screen such as 360×385, half and full use the same height: the sheet opens at full height, keeps its header and **Close** above the controls dock, and **Collapse** and **Expand** move between the strip and full height. A tile whose mic clipped shows **Clipped 2** (just the number on a narrow tile), and a screen reader reads it as "clipped 2 times".

Editing a volume envelope point with the phone held sideways keeps the track you are editing on screen beside the card, along with the ruler. On the shortest screens (about 914×331, or an iPhone SE held sideways) the ruler, the marker row and any clipping row stay pinned above the tracks, with the Snap magnet beside them, and a track's name scrolls clear of them when you tap it. **Time**, **Level** and **Remove point** stay in view in the card. Turning the phone with a point open keeps it open. On a short window, dragging the divider above the tabs can make the tabs smaller as well as larger.

### Signing in on a phone app

When ShareCut runs inside the phone app, the app signs you in as the owner by itself. You never paste a link or a token, and nothing you could copy or share carries your owner access. Review and record links are for guests and work as before.

### Mix tracks

The Mix button on the Edit stage shows all tracks without opening each inspector. On a phone each track shows its name on its own line above M, S and Volume, so long similar names stay readable. M and Volume save
for hosts and editors; S affects your listening only. Other guests can use local
M and S, while Volume shows its permission reason. Shared playback uses Full
mix, so these local controls may not be audible in that preview. Close and
Escape return focus to the Mix control. Dismissing the sheet from its
scrim does the same. Close starts with focus when Mix opens. Switching stages or
inspecting something else closes Mix; coming back does not reopen it.
The timeline gutter keeps its identity-only layout. Swipe-to-mix is deferred.

## Compact feedback

The inspector header keeps Undo, Redo, resize and Close visible while its body
scrolls. Feedback and fields share that one scroll order. At large text sizes,
a full native label and a long message may need separate views. Field focus
reveals the field and its complete label below the pinned header when the label
fits. Half and full detents keep the same outer height with or without the
feedback card; Dismiss removes the card without changing detent height or lane
room. Ordinary body scrolling exposes the message and its Dismiss or guarded
Undo action. Clipped feedback pauses its remaining visible lifetime. A saved
edit preserves the focused or just-pressed control, and Close or a timeline drag
returns the same card to its floating host.
Focused Undo and Dismiss stay focused when rotating between phone and tablet
layouts. Closing a focused feedback action returns focus to the current usable
inspector Close. Navigating to another selection or project ends that focus
intent; a selection the agent makes or one you follow does not (no other client's selection reaches your phone). If a peer's edit removes the
focused Undo, focus goes to the sheet Close. An open modal keeps its own focus.

## Floating feedback

On a phone, held upright or sideways, the collapsed player has room only for an
audio error's icon, so a message says the error once. It waits while another
message is showing, such as **Undo** after an edit or the line that says how much
space **Free up space…** freed. Only an error message with no action gives way to
it.

A message that playback is waiting for audio (the host's computer asleep, the
link paused or busy, no connection) is said this way at every width and in every
player form, expanded included.

Outside the compact inspector, feedback floats above the bottom chrome when
there is room. Its position accounts for the card's width, so a comment composer
beside the card does not push it upward. Visible comment and guest-name fields
that overlap the card horizontally take priority when a clear position fits.
On phones, the card also moves clear of Play when space allows. If the floating card covers the bottom of a phone sheet and a touch row still fits above it, scroll the sheet's last action above the card. Dismissing the card removes the extra scrolling space.

A very short window can leave no clear position. At a tested 320×300 viewport,
the 62 px failure card cannot fit in the 53 px gap between Play and the comment
composer, and the fallback can cover a control. Choose **Dismiss** or enlarge
the window before using the covered control. The
[feedback placement contract](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-mobile.md#feedback-toast)
describes the measured limits. These viewport checks do not establish native
keyboard or Safari behavior.

## Move clips without dragging

Select a clip and choose **Move clip** beside Timeline in its inspector. Choose
**Target track** and use **Earlier 10 ms**, **Later 10 ms**, or **Use playhead**.
For an exact destination, enter **Timeline start (seconds)**. Review the timeline
preview, then choose **Apply move** or **Cancel**. A selected group moves together,
with each clip clamped at zero and the outer tracks. Exact input does not snap.
Apply uses one existing move History action. Cancel and unchanged Apply save
nothing. A refused save keeps a current draft and an error so you can retry.
The **Moved clips** feedback offers **Undo** for the saved move, including the
whole selected group. A move waiting to send offers no Undo.

The panel size buttons sit beside the editor tabs. The tabs scroll horizontally
when the controls and labels need more room.

On desktop and tablet, **Shorter** and **Taller** change the bottom editor panels
by a 1 rem request, subject to the current available bounds. Steps start at the
visible height, including when a saved size exceeds the space available, so the
first step can clamp by more than 1 rem. Banners and root-text changes refresh
the bounds without rewriting that preference. **Reset panel size** clears
the browser preference. These controls do
not change the episode or History. Phone uses the sheet's **Expand** and
**Collapse** controls and has no Script divider.

## Timeline markers

The marker row stays 24 px tall. An isolated marker has a 44 px horizontal touch target. Chapter titles shorten before taking that space from a comment, and a comment beside a +N chip uses the free space beyond the chip's actual touch area. Crowded targets still share available space and the +N list reaches each hidden comment. Choosing a hidden comment opens that exact comment in Review.

A selected chapter or clip idea moves under one finger. Clip ideas keep their length at episode bounds, and resizing keeps at least 0.1 s. A source or zoom change cancels a held move. Markers, comments and recording clipping flags are always shown. Short screens may show just the clipping row.

Add chapter from the dock uses the same pending operation as inline naming and the playhead action. Another addition waits until it settles. A completed add from an earlier project cannot replace the current selection or feedback.

## Downloading models on iPhone

The noise-reduction and transcription models are not in the app. The first time you use them, ShareCut downloads them, and the setup card and the Models sheet show progress: a Models row shows a progress bar under its name, a labeled Cancel button while it downloads or waits, and the Fast, Balanced and Best size picker stays on one row on a phone, wrapping only at large text, with the chosen size marked by an accent line under it as well as its fill. If a download fails, the row's button changes from Get to Try again. When the secure connection to the download server fails, the message says "Couldn't make a secure connection to the download server. Check this device's date and time, then try again." When downloads are turned off on the machine, it says "Downloads are turned off on this machine." Other network failures say "Couldn't reach the download server. Check your internet connection and try again." The sheet never shows the technical cause. Help > Report a problem builds a diagnostics bundle (host only) whose `report.json` job list names the reason for a failed download as a short word, such as `tls_verify` or `dns`, so a maintainer can tell a failure from a connection that is down. A model counts as downloaded only when its file is the expected size: if the file is the wrong size, for example cut short, the row reads as not downloaded and Get downloads it again. A half-finished download left behind when the app is closed mid-way is cleared by the next download of the same model once it is more than ten minutes old.
