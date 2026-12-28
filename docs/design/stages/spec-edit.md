> **Reconciled by design-system.md** (that file wins where they differ). Terms changed here:
> - Stage order: Record, Prepare, Edit, Review, Deliver. Mod+1 is Record and Mod+2 is Prepare.
> - Player bar, Player sheet, solo chip, delta chip and mix ring became **Player** (bar and expanded) plus **Status pill**. Play is ink-filled, not accent. Skip is 15 s. Comment at playhead moves into the Player.
> - Action bar and action dock became **Action bar** (floating, dock, inline), with the verb order Hear, Keep, …, primary at the trailing end.
> - Inspector sheet, Invite popover, eye popover, History popover, speaker popover and person popover became **Sheet** instances. Project menu, Create here and More became **Menu** instances.
> - Script header notices became inline **Status rows**. The Empty state pattern became **Cover**. The corner zoom cluster and marker lane are parts of **Timeline**. The Edit surface switch is a Segmented control (`chart-gantt` / `text`).
> - Comment popover and suggestion inspector became a compact **Decision card**.
> - The Blade tool and the Select/Blade toggle are removed. Split is S or Mod+K, or Alt-click at the pointer. B now means Hear after.
> - Keys: hold O became hold A. Shift+M chapter became Shift+C. Mod+Shift+E became Mod+E. Mod+B is in Commands and shortcuts only. Mod+N is dropped. Tab is "next of the same kind" and F6 moves between regions.
> - Icons: Keep is `shield-check` (not the U-turn arrow). Hear is `ear`. Follow is `locate-fixed`. The listen role is `ear`. Review stage is `inbox`. Prepare stage is `wand-sparkles`. Deliver stage is `send`. Failed is `octagon-alert`.
> - Commenter guests get Review only (their Cut makes a Suggestion). Editor guests get Edit and Review, not Prepare.
> - The Script 68-character measure applies in Script focus only (about 44 characters at 400 px).
> - Storybook titles: `System/*` and `Stages/Edit/*` replace `Shell/*` and `Edit/*`.

# Spec: app shell, stage bar and the Edit stage

Area owner: spec-edit. Scope: the shell every stage sits in (header, stage bar, player, toasts, palette), and the Edit stage (timeline, Script pane, selection, action bar, inspector sheet, every editing interaction) on desktop, tablet and phone. Record, Prepare, Review and Deliver contents belong to their own specs. This file defines the frame they plug into and the shared elements they reuse.

Inputs read: SPEC-BRIEF.md, rubric.md, inventory.md, ui-directions.html (Today critique and Directions A, B, C), docs/ui-philosophy.md, docs/editor-interactions.md, ux/pages/shortcuts.md, ux-audit-2026-10-22/SUMMARY.md, and the shots named per item below.

---

## 1. Area summary

### What the shell is for

One frame for every stage. It answers four questions at a glance, with no text required: which episode am I in, is it saved, which job am I doing (stage), and where is the audio (player). Everything else belongs to a stage or to a selection.

The shell has exactly four persistent regions. Nothing else is permanent.

| Region | Desktop and tablet | Phone | Holds |
|---|---|---|---|
| App header | Top, 48 px | Top, 44 px below the safe area | Project menu (wordmark symbol + title), save indicator, Undo/Redo, presence avatars and invite, search |
| Stage bar | Centered in the app header | Bottom tab bar, 56 px + safe area; the header's Stage menu on a short frame | Prepare, Record, Edit, Review, Deliver with badges |
| Stage content | Between header and player bar | Between header and player bar | The stage's own layout |
| Player bar | Bottom, 56 px, full width | Above the stage tab bar, 56 px; on a short frame (no tab bar), one 2.75 rem row at the bottom | The one transport for the window, edited length, hear-original, solo chip |

Today's status bar, transport bar, Menu, View menu, bottom dock tabs, layout presets and phone More hub are removed. Section 2 gives each of their items a new home (table under MENU-MAIN).

### Stage model in the shell

- Five stages, always switchable in one click or tap, in any order, at any time, including during a live recording. Switching never discards a selection, draft, playhead position or zoom; each stage keeps its own scroll and zoom, and the playhead is shared.
- Keys: Mod+1 Prepare, Mod+2 Record, Mod+3 Edit, Mod+4 Review, Mod+5 Deliver. These replace today's Mod+1..4 layout presets.
- Opening a project lands on the stage you last used for that project. First open: no audio lands on Prepare; audio present lands on Edit.
- Badges carry state so you know where work is waiting without visiting: Prepare shows a progress ring while a job runs and an amber dot when a step needs you; Record shows a red dot and elapsed time while a take is live; Review shows the count of open suggestions plus open comments; Deliver shows a check when the readiness list passes.
- Guests see only the stages their link allows (Viewer: Review; Commenter: Review and Edit in suggest mode; Editor: Prepare, Edit, Review). Record room guests never see this shell; they use the Record room (spec-record).

### What the Edit stage is for

Making precise changes to the episode: cutting words and ranges, trimming, fading, joining, balancing levels and fixing transcript text. Review is where you decide on many suggestions quickly; Edit is where you make or adjust changes by hand. Edit must make both text editing and waveform editing first-class.

**Main surface decision.** Edit is a linked pair: the timeline (Direction B's calm multitrack) and the Script pane (the transcript as a readable document), showing one shared selection.

- Desktop and tablet landscape (viewport width 1000 px or more): side by side. Timeline on the left, flexible. Script pane on the right, default 400 px, drag range 320 to 640 px, collapses to 0 with T. Both use the full height between header and player bar. Reason: tracks need height and width only for time, while text needs a readable measure (about 68 characters) and height. Today's bottom dock gives text 1400 px lines and three visible rows (shots SCR-SHELL-DESKTOP--shell1280-light.png).
- Tablet portrait (768 to 999 px): stacked. Timeline above, Script below, 50/50, horizontal divider.
- Phone: one surface at a time, switched with the Edit surface switch (waveform icon / text icon) at the top of the stage. Selection and playhead carry across the switch.
- Selecting words selects the same time range on the timeline, and the reverse. The other surface scrolls to reveal it without changing zoom.
- Shift+T collapses the timeline to its overview strip so the Script fills the stage (writer focus). T toggles the Script pane. These two keys replace the four layout presets.

**Object selection model.** Anything you can click is an object: word run, range, clip, seam, suggestion, marker (chapter, social clip, comment), envelope point, track, shot (on a project with video). Selecting an object shows the action bar next to it (desktop and tablet) or docks it above the player (phone). When the object scrolls out of the timeline the floating bar stays on screen at the nearest edge with its verbs and one extra control, Show edit for a pending edit and Show selection for any other object, which scrolls the object back into view (the phone dock carries it when the object is drawn and Clear or Close holds the slot, and there it seeks the playhead to the object; no key). The verbs are the same everywhere, drawn with the same icons, in the same order.

| Verb | Icon | Key | Words | Range | Clip | Seam | Suggestion | Marker | Nothing selected (playhead) |
|---|---|---|---|---|---|---|---|---|---|
| Hear | speaker-wave | Shift+Space | plays the words | plays the range | plays the clip | plays 2 s across the seam | A/B: A before, B after | plays from it | n/a (Space plays) |
| Cut | scissors | Backspace / Delete | removes them | removes time | removes clip | n/a | accepts the cut (Enter also) | n/a | n/a |
| Keep | arrow-uturn (restore) | X | restores cut words | n/a | n/a | restores the cut at this seam | rejects the suggestion | n/a | n/a |
| Split | blade | S, or Mod+K | n/a | splits at both edges | splits at playhead | n/a | n/a | n/a | splits at playhead |
| Comment | speech bubble | C | comment on words | comment on range | comment on clip span | comment at seam | comment on it | reply (comment) | comment at playhead |
| Fix text | text-cursor | F2 or start typing | inline correction | n/a | n/a | n/a | n/a | rename (chapter, social) | n/a |
| Remove | trash | Backspace | n/a | n/a | n/a | n/a | n/a | deletes the marker | n/a |
| More | ellipsis | . (period) opens | Mute, Move to speaker, Copy | Mute, Fill room tone, Move to speaker, Export selection | Mute, Gain, Fade, Move to track | Join type, Precision | Adjust bounds | n/a | Add chapter, Add volume point, Paste |
| Inspect | sliders | I | timing | In/Out/Length | properties | offset, join | why, bounds | time, title | n/a |

Rules. Cut always removes audio and is drawn as struck text plus a hatched waveform. Remove deletes a non-audio object and is never called Cut. Keep undoes a cut or rejects a proposal. Verbs that do not apply are absent, never disabled. When nothing is selected the verbs act at the playhead.

On a project with video a shot is an object too. **Angle** (camera glyph; keys 1–9, W, G) shows another camera, the wide or a grid: on a shot it changes that shot's angle and pins it; on words or a range it pins that camera over them; with nothing selected it switches from the playhead (live while playing, to the next cut when paused). Shot verbs: Angle, Mark reviewed (check-circle, Enter while reviewing), Inspect. Until the Program lane draws shots, the Program bar's review row is the shot's action bar.

**How you enter and leave Edit.** Click the Edit stage (Mod+3) from anywhere; tap Edit in the phone tab bar (or the header's Stage menu on a short frame); press E ("Adjust in Edit") on a suggestion in Review, which opens Edit with that suggestion selected and zoomed to it; tap a comment's time in Review, which opens Edit at that time. Leave by any stage tab. Nothing in Edit blocks leaving; an in-progress drag is cancelled, an open Fix text field is committed.

---

## 2. Items

### Shell

### SCR-SHELL-DESKTOP · Desktop shell

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png, --desktop-dark.png. Hierarchy: about twenty equal-weight boxed controls in the top bar with no primary; the title truncates at 1280. Hierarchy: 210 px of empty grey under two tracks while the transcript gets three lines. Interaction cost: Export, Share, Record live in a hamburger menu. Bar: status bar of six unrelated items reads as noise.
- **Fate:** replace with App header + Stage bar + Edit stage layout + Player bar.
- **Spec:**
  - Grid at 1280 × 800: header 48 px; stage content 696 px; player bar 56 px. Stage content for Edit: timeline column (track header column 168 px + lanes, flexible) | 1 px divider with an 8 px hit area | Script pane 400 px.
  - App header, left to right. Project menu button: ShareCut symbol 20 px + project title (IBM Plex Sans 15/600, truncates with ellipsis only after the stage bar has its 480 px; full title in tooltip) + chevron. Save indicator 8 px dot directly after the title. Undo and Redo icon buttons (32 px, 44 px hit on touch). Center: Stage bar, 480 px. Right: presence avatars (24 px, max 3 then +N), invite button (person-plus icon), search button (magnifier).
  - Header has no other buttons. The one primary action per stage lives in the stage content (Edit: none, the content is the interface; Deliver: Export).
  - Tracks fill the timeline height: lane height = (available height − ruler − marker lane) / track count, clamped to 72 to 240 px; beyond what fits, the lanes scroll and the clamp holds. One exception, on a short touch screen only (a phone held sideways): when two or more tracks would not all be whole at 72 px but would be at 64 px or more, the lanes shrink (the clip stays at least 44 px), and a short frame's header may trim to 45 px to make room. One track never shrinks, and no lane shrinks below what large text needs for its identity chip and meter. When a track would still be cut, the 72 px floor holds and the lanes scroll. Where the Script sits under the lanes and they shrink, or large text leaves them nothing to shrink and they fit at that floor only without it, its pane is not shown; Script focus in Tools opens it.
  - 1920 × 1080: Script pane grows to 480 px default; lanes widen.
- **Primary action:** none in chrome; play is the most prominent control (player bar).
- **Anticipated next action:** after opening, play or select. Space plays from anywhere except a focused scrolling toast message, which it scrolls; clicking a word or clip selects it.
- **Keyboard:** Mod+1..5 stages; Mod+Z / Mod+Shift+Z; / or ? Commands and shortcuts; T toggles Script; Shift+T script focus.
- **States:** loading (SCR-SHELL-LOADING), empty (SCR-SHELL-INGEST), offline (save indicator shows the cloud-off state; editing continues), guest (stages filtered, invite hidden for Viewer/Commenter).
- **Shared elements used:** Stage bar, Transport (as NEW: Player bar), NEW: App header, NEW: Project menu, NEW: Script pane.
- **Story to build:** `Shell/EditStage` stories `Desktop1280`, `Desktop1920`, `DesktopDark`, `GuestCommenter`, `Offline`.

### SCR-SHELL-TABLET · Tablet shell

- **Today:** SCR-SHELL-TABLET--tablet-light.png, SHEET-INSPECTOR--tablet-light.png. Hierarchy: a second tool row (Select range, + Track, Import, zoom, undo) floats between timeline and dock. Consistency: track headers truncate role to "d..". Hierarchy: the activity line in a bordered box looks like a button. Touch: Shorter/Taller/Reset text buttons duplicate the splitter.
- **Fate:** replace with the same shell as desktop, adapted.
- **Spec:**
  - Portrait 820 × 1180: header 48 px with the stage bar showing icons + labels (5 × 88 px). Stage content: timeline top 50 %, Script bottom 50 %, horizontal divider (drag, double-tap resets to 50/50). Player bar 56 px.
  - Landscape 1180 × 820: identical to desktop with Script at 360 px.
  - Selection shows the action bar above the object (as desktop) with 44 px buttons. Inspector opens as an anchored popover card, not a bottom sheet; tablet has the room.
  - Track header column 120 px: avatar with level ring, name, mute and solo icons. Fader appears in the track sheet.
- **Touch:** every control 44 px; pinch zooms the timeline; two-finger tap undoes; long-press on empty lane opens Create here.
- **Shared elements used:** same as desktop; NEW: Action bar sizing "touch".
- **Story to build:** `Shell/EditStage` stories `TabletPortrait`, `TabletLandscape`, `TabletClipSelected`.

### SCR-SHELL-LOADING · Shell while loading

- **Today:** SCR-SHELL-LOADING--desktop-light-story.png (story only). Feedback: three different loading strings at once ("Loading episode…", "Loading project…", "Loading timeline…"). Hierarchy: play button shown enabled-looking while nothing can play. Language: the status bar repeats the title text.
- **Fate:** restyle.
- **Spec:**
  - Header renders at once with the title from the URL or recent list and the stage bar (stages switchable; each shows its own skeleton).
  - Timeline skeleton: one grey block per expected track (count from the project file when known, else 2) at the final lane height, with the track header showing avatar initials. No text.
  - Script skeleton: 6 grey lines of varying length, 16 px tall, 12 px apart.
  - Player bar: play button drawn at 40 % opacity with a 2 px progress ring around it showing audio load progress. Play enables the moment the first track's audio decodes; transcript and waveform peaks continue loading without blocking.
  - One sentence appears only after 4 s: "Still loading audio…" under the player timecode. On failure: "Couldn't load the audio. Retry" with Retry as a text button in the player bar; the rest stays usable.
  - No animation (skeletons static until the animation pass).
- **Shared elements used:** NEW: Player bar, NEW: Script pane, Track header.
- **Story to build:** `Shell/EditStage` stories `Loading`, `LoadingSlow`, `LoadFailedAudio`.

### SCR-SHELL-INGEST · Empty project, import by drop

- **Today:** SCR-SHELL-INGEST--desktop-light.png, --phone-light.png. Hierarchy: the drop zone, a second coach card, a disabled transport, an empty dock ("No combined transcript.") and an empty status bar all compete. Language: "Drop stems here… Split speakers… Import is also under Menu (Ctrl+I)" is a paragraph. Phone: empty state is the Listen hero with "Import audio to play." and a comment box for audio that doesn't exist.
- **Fate:** replace. Empty-project home is Prepare (spec-prepare owns the full page). Edit with zero tracks shows this compact empty state.
- **Spec:**
  - Edit content area becomes one centered drop target, max 560 × 320 px, dashed 2 px border in the border token, 16 px radius. Inside: a static waveform glyph 48 px, then two equal buttons side by side, each 160 × 96 px with icon above label: "Import audio" (tray-arrow-down icon) and "Record" (record dot icon, goes to the Record stage). Below in secondary text, one line: "One file per person works best."
  - Dropping files anywhere in the window works (NEW: Drop overlay). Each file becomes a track named from the file, speaker guessed from the name.
  - After import the anticipated next step is transcription; it starts automatically (Prepare badge shows progress). Edit shows the waveforms immediately and the Script pane shows "Transcribing… 12 %" in its header with lines appearing as they arrive.
  - Player bar is hidden while there is no audio. Script pane is hidden while there are no tracks.
  - Phone: the same two buttons stacked full width, 64 px tall each, centered vertically; "Import audio" opens the system file picker.
- **Copy:** "Import audio", "Record", "One file per person works best."
- **Shared elements used:** EMPTY state pattern (restyled), NEW: Drop overlay, Stage bar badge.
- **Story to build:** `Edit/EmptyProject` stories `Desktop`, `Phone`, `DragOver`, `Importing`.

### SCR-LAYOUT-TIMELINE · Maximize timeline

- **Today:** SCR-LAYOUT-TIMELINE--desktop-light.png. Hierarchy: maximizing still leaves 500 px of empty grey below two tracks. Interaction cost: reachable only through the View menu or Mod+Shift+2; the escape hatch is a "Restore" chip next to the timecode.
- **Fate:** remove. Lanes always fill height; collapsing the Script (T) gives the timeline the full width.
- **Spec:** T toggles the Script pane open/closed. When closed, a 24 px wide edge tab with the text-lines icon sits on the right edge of the timeline; click or drag it to reopen. State is remembered per project.
- **Shared elements used:** NEW: Script pane.
- **Story to build:** `Shell/EditStage` story `ScriptCollapsed`.

### SCR-LAYOUT-TEXT · Maximize transcript

- **Today:** SCR-LAYOUT-TEXT--desktop-light.png. Hierarchy: "maximize transcript" crops the guest track header mid-row and still shows long full-width lines. Consistency: the layout chip says "Restore" without naming what changed.
- **Fate:** replace with Script focus (Shift+T).
- **Spec:** Script fills the stage content; the timeline collapses to a 32 px overview strip pinned at the top of the stage (whole-episode miniature with playhead, selection band and suggestion ticks; drag to seek). Text measure stays at 68 characters, centered. Shift+T or clicking the overview strip's expand icon returns.
- **Shared elements used:** NEW: Overview strip, NEW: Script pane.
- **Story to build:** `Edit/ScriptPane` story `ScriptFocus`.

### SCR-LAYOUT-REVIEW · Review layout

- **Today:** SCR-LAYOUT-REVIEW--desktop-light.png. Purpose: the "review layout" is just the Comments tab made taller. Hierarchy: comment cards are full-width forms with Reply and Resolve buttons on every card.
- **Fate:** remove; replaced by the Review stage (spec-review).
- **Spec:** Mod+4 goes to Review. Nothing in Edit simulates review.
- **Story to build:** none (covered by Review stories).

### CMP-TRANSPORT · Transport bar (and CMP-TRANSPORT-PILLS)

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png, MENU-MAIN--desktop-light.png, SCR-PHONE-TIMELINE--phone-light.png. Hierarchy: play, stop, a 28 px timecode, a three-way audition switch, a mix pill, undo/redo, zoom, three tools, three fit buttons, View and Menu at one weight. Hierarchy: Stop is as large as Play. Language: "No mix yet", "Edited stems" are system words. Consistency: phone transport has comment and fit buttons but no zoom.
- **Fate:** replace with NEW: Player bar (bottom of every stage, every device).
- **Spec:**
  - Height 56 px, full width, surface-raised token, 1 px top border.
  - Left zone (desktop 240 px): current time in IBM Plex Mono 15 px, then "/ 52:10" edited length in secondary text, then a delta chip "−4 min 10 s" (scissors glyph + removed time, one decimal under 10 s: "−3.2 s") when cuts exist. Clicking the time turns it into an input: type 12:04 or 12m4s, Enter seeks.
  - Center: skip back (rewind-5 icon), Play/Pause 40 px circle in the accent fill (the only filled control in the shell), skip forward (forward-5 icon). Stop is removed; K pauses and returns to where play started (current Stop behavior), shown on hover of Play as the shortcut hint.
  - Right zone: Hear original (A/B icon) as a press-and-hold button; while held, playback switches to the unedited original at the same source time and the icon fills. Click (not hold) toggles a latched state shown by the filled icon. Then the solo chip (CMP-SOLO-CHIP) when any track is soloed. Then mix status only when not fresh: a 16 px ring around a waveform icon, filled to the progress fraction, while the mix updates; tapping it shows "Updating mix · plays edited stems meanwhile". Stale mix refreshes automatically; there is no Refresh button in normal use. Refresh mix forces it from the command palette.
  - "Edited stems" audition mode moves into the player's long-press/right-click menu as "Hear without mix processing". The three-way switch is removed.
  - Importing and audio-error pills move: import progress shows as the Prepare badge ring and a toast on completion; an audio error shows in the left zone as a red dot + "Audio error" text button that opens the details popover.
  - Phone: same bar, 56 px; time left, play centered, Hear original right; skip buttons hidden (swipe the timeline instead); swipe up on the bar opens the Player sheet (SCR-PHONE-LISTEN replacement).
- **Primary action:** Play.
- **Anticipated next action:** while playing, the next likely action is cut the thing you just heard. Pressing Backspace while playing with nothing selected pauses and selects the word under the playhead (on a transcribed track); a second Backspace cuts it. The cut toast offers Undo.
- **Keyboard:** Space play/pause; K pause and return; J and L shuttle back/forward (1×, 2×, 4× on repeat); ← → nudge 1 s (Shift 5 s); Home/End; O hold to hear original.
- **States:** no audio (bar hidden), loading (ring), playing, mix updating, audio error, following someone (play button shows their avatar ring; Esc stops following).
- **Shared elements used:** Transport, A/B audition, NEW: Player bar, CMP-SOLO-CHIP.
- **Story to build:** `Shell/PlayerBar` stories `Ready`, `Playing`, `WithCuts`, `HearOriginalHeld`, `MixUpdating`, `AudioError`, `Soloed`, `Following`, `Phone`, `TimeInputOpen`.

### MENU-MAIN · Menu (hamburger)

- **Today:** MENU-MAIN--desktop-light.png, --phone-light.png. Purpose: the four most important outcomes of the product (Export, Share, Record, Import) hide inside a hamburger beside "Remove track" rows disabled with grey hints. Language: disabled items explain themselves in 10 px grey ("No track selected in inspector"). Touch: phone menu is a 470 px long list over the Listen card.
- **Fate:** remove. Contents redistributed as follows; a small NEW: Project menu (title dropdown) keeps the few project-level items.

| Today (Menu) | New home | Why |
|---|---|---|
| New project…, Open project… | Project menu (title dropdown): "Recent" list (5) + "Open…" + "New project"; Mod+N, Mod+O | Project switching is project-level |
| Bounce… | Range action bar ⋯ "Export selection…"; Deliver | Bounce is always of a selection |
| Export deliverables… | Deliver stage (Mod+5; Mod+E exports, or with one range selected exports that range in place; a selection that is not exactly one range is refused with a reason) | Stage C |
| Share… | Header invite button (person-plus) for review links; the Deliver Listen link bench's Link row | Inviting happens mid-edit too |
| Record room… | Record stage (Mod+2) | Stage C |
| Connect agent… | Project menu "Connect agent" | Rare, project-level |
| Import audio…, New track | Prepare; in Edit, the "+" under the last track header (Import audio / Empty track / Record a take); drop anywhere | Next to the tracks it creates |
| Remove track, Move track up/down | Track header: drag to reorder; track action bar Remove (trash) | Act on the object |
| Add chapter at playhead | Playhead action (More, Shift+M); double-click the marker lane | Direct |
| Select a range | Drag on empty lane; text selection; R toggles range dragging on touch | Direct |
| Audition (collapsed) | Player bar Hear original | One transport |
| Mix status (collapsed) | Player bar mix ring | One transport |
| Session, People | Header avatars | Presence |
| View (collapsed) | See MENU-VIEW | |
| Export diagnostics… | Project menu "Help and feedback" | Rare |
| Commands and shortcuts | Header search button; / or ? | Discoverable |

- **Spec (Project menu):** popover 280 px from the title. Rows 36 px (44 px touch): Recent projects (5, each with relative time), Open…, New project, separator, Project settings (vocabulary, loudness target: owned by spec-prepare), Connect agent, Appearance (System / Light / Dark segmented), Help and feedback, Commands and shortcuts. No disabled rows.
- **Shared elements used:** NEW: Project menu, Stage bar, NEW: Player bar.
- **Story to build:** `Shell/ProjectMenu` stories `Open`, `Phone`, `NoRecents`.

### MENU-VIEW · View menu (and CMP-LEGEND layers)

- **Today:** MENU-VIEW--desktop-light.png, SCR-PHONE-MORE--phone-light.png. Hierarchy: nine checkboxes, three radio groups and "Amplitude −/+" text buttons in one dropdown. Language: "Waveform scale: Auto/Linear/Log (dB)", "Snap points", "Prosody" are engine words. Touch: on phone the same checkboxes sit in More with 100 px vertical gaps.
- **Fate:** remove the menu. Redistribute.

| Today (View) | New home |
|---|---|
| Layers: Pending edits, Comments, Markers | Always on. Suggestions, comments and markers are the product; they are never hidden in Edit |
| Layers: Volume envelope | Shown on a track when its envelope has points or when "Volume" is chosen from the clip/track ⋯ |
| Layers: Silence shading, Snap points | Silence shading on by default and drawn lightly; snap points drawn only during a drag (where they matter); whether drags snap is the Snap magnet in the corner cell above the track headers |
| Layers: Prosody | Eye popover (below) |
| Waveform scale, amplitude ±, post-fader | Eye popover; plus Shift+scroll or vertical pinch over a lane changes amplitude directly |
| Zoom in/out, Fit | Corner zoom cluster |
| Track height ± | Drag a lane's bottom edge; Alt+= / Alt+- ; Fit is the default |
| Fit tracks to window height | Default behavior |
| Layout radios | Removed (T, Shift+T, stages) |
| Theme | Project menu > Appearance |

- **Spec (eye popover):** eye icon in the corner zoom cluster opens a 240 px popover: icon toggle chips 44 px each for Prosody, Silence shading, Envelope; a 3-way segmented for waveform scale (icons: linear ramp, log curve, auto "A"); amplitude scrub field (×0.5 to ×8). Popover closes on outside click.
- **Shared elements used:** NEW: Corner zoom cluster, NEW: Scrub field.
- **Story to build:** `Stages/Edit/Corner` stories `Default`, `EyePopoverOpen`, `Phone`, `Phone320`; `Edit/TrackColumn` `SnapToggle`.

### MENU-PEOPLE · People menu and avatar stack

- **Today:** MENU-PEOPLE--desktop-light.png, --phone-light.png. Hierarchy: the guest avatar is a 20 px "G" wedged between fit and View in the toolbar. Reach: on compact shells People is a section inside the overflow menu. Consistency: presence also appears as "Presence: You + 1 guest" text in the status bar.
- **Fate:** restyle into header avatars + NEW: Invite popover.
- **Spec:**
  - Header right: up to 3 avatars, 24 px, each with a 2 px ring in that person's presence color; an avatar for someone in a different stage shows that stage's 10 px icon at its corner. "+N" overflow chip.
  - Click an avatar: popover 260 px with name, role, where they are ("Review · 23:14"), buttons Follow (eye icon) and Go to (arrow icon, jumps your playhead and stage to theirs once, no follow). Following shows the BAN-FOLLOW bar (spec owned elsewhere) and a ring of their color around the play button.
  - Invite button (person-plus): popover 320 px: role segmented (Can listen / Can comment / Can edit, icons `ear`, `message-square`, the Edit stage icon), "Copy link" primary button, list of people with this link. Same component as the Deliver Listen link bench's Link row.
  - Phone: one avatar max in the header plus the count; tap opens the same content as a sheet. A header 20 rem wide or narrower shows no avatar; the people are rows in its menu (SCR-PHONE-TIMELINE).
- **Shared elements used:** Person tile (24 px avatar form), NEW: Invite popover (shared with Deliver).
- **Story to build:** `Shell/People` stories `Solo`, `TwoPeople`, `Overflow`, `PersonPopover`, `InvitePopover`, `Phone`.

### Stage bar (shared vocabulary element; spec owned here)

- **Today:** no equivalent; today's phone nav is Listen / Timeline / Text / More (SCR-PHONE-*--phone-light.png).
- **Fate:** new shell element.
- **Spec:**
  - Desktop/tablet: segmented control centered in the header, 5 segments of 96 px × 32 px (88 px on tablet), each icon 16 px + label 13/500. Icons: Prepare = wand-and-tray, Record = filled circle, Edit = waveform-with-cursor, Review = check-in-bubble, Deliver = paper-plane. Active segment: raised surface with a 2 px accent underline. From 768 px every segment shows its label when the header can hold all five and a project name of at least 12 characters; otherwise the header trims (segment padding, Save text, the Record word during a take, inactive labels as icon + tooltip with name and key, then all but one avatar, then the "+N" count) until it fits.
  - Badges at the segment's top right: count pill 16 px (Review), red dot + "12:04" elapsed (Record live), progress ring around the icon (Prepare running), amber dot (Prepare needs you), check (Deliver ready).
  - Phone: bottom tab bar 56 px + safe area, 5 equal tabs, icon 24 px over label 11 px, badges as above; a short frame folds it into the header's Stage menu (SCR-PHONE-TIMELINE). The tab bar replaces Listen / Timeline / Text / More:

| Phone today | Phone tomorrow |
|---|---|
| Listen | Player bar on every stage; swipe up for the Player sheet. Guests and passive listening land in Review |
| Timeline | Edit, waveform surface |
| Text | Edit, text surface |
| More | Removed; contents redistributed (SCR-PHONE-MORE) |

  - Keys Mod+1..5. Switching is instant; content of the target stage renders from cache.
  - Clicking the active stage scrolls that stage to the playhead.
- **Shared elements used:** Stage bar.
- **Story to build:** `Shell/StageBar` stories `Desktop`, `DesktopNarrow`, `Phone`, `AllBadges`, `RecordingLive`, `GuestCommenter`, `GuestViewer`.

### CMP-TOOLRAIL · Editing tool rail (and CMP-RAIL-PEEK)

- **Today:** SCR-SHELL-TABLET--tablet-light.png, SCR-PHONE-TIMELINE--phone-light.png, SCR-SHELL-DESKTOP shots. Hierarchy: tools are split between the transport (desktop) and a second row (tablet/phone). Interaction cost: ten tools (Select, Blade, Comment mode, Range, Undo, Redo, Zoom ±, Add track, Import, Cut at playhead). Consistency: phone shows Select range as a dashed box, tablet as the words "Select range".
- **Fate:** replace. Tools collapse to a two-state tool toggle; the rest become verbs, header buttons or the corner zoom cluster.
- **Spec:**
  - The corner box above the track headers holds the Snap magnet: on a mouse 32 px at default text, never over 44 px; on touch exactly 44 CSS px at every text size; centred in the 3.5 rem column; Select/Blade are gone (#2294).
  - Comment mode removed: Comment is a verb on any selection and at the playhead (C).
  - Range tool removed on desktop: drag on empty lane area (or Shift-drag over clips) selects a range. Touch: long-press on a lane then drag selects a range; a range toggle (bracket icon) appears in the corner box on touch devices only.
  - Undo/Redo move to the header. Zoom moves to the corner zoom cluster. Add track and Import move under the track headers ("+"). Cut at playhead is the Split verb at the playhead (S or Mod+K).
  - CMP-RAIL-PEEK is replaced by the standard tooltip: name + key, 500 ms delay, shown on hover and keyboard focus, and once on first touch use as a NEW: Coach tip.
- **Shared elements used:** Icon language, NEW: Coach tip.
- **Story to build:** `Edit/ToolToggle` stories `Select`, `Blade`, `SpringBlade`, `TouchWithRange`.

### CMP-STATUSBAR · Status bar

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png, SCR-SHELL-TABLET--tablet-light.png. Hierarchy: presence, save dot, "1 pending edit", "Cut 0:00 of 1:00", "1 social clip", "Transcript needs sync", an activity log in a bordered box and "Open comments" share one row. Language: "Activity finished · Reconciled transcript · 3/3 steps · 0:02". Consistency: the activity box looks like a button.
- **Fate:** remove. Items move: presence to header avatars; save dot to header; pending edits and Open comments to the Review badge; Cut X of Y to the player bar delta chip; social clips to Deliver; "Transcript needs sync" to the Script pane header notice; pipeline activity to the Prepare badge.
- **Story to build:** none.

### CMP-SAVEDOT · Save indicator

- **Today:** SCR-SHELL-DESKTOP shots (status bar dot), SCR-PHONE-* (floating dot top left at 0,0). Feedback: the phone dot floats unlabeled above the content. Language: states are color only.
- **Fate:** restyle and move to the header after the title.
- **Spec:** 12 px glyph (16 px for warning states), 24 px button; 44 px on any coarse pointer; the light is a button whose popover says the state in words. Saved: a quiet check, always present for anyone who can edit, a stronger check for 2 s after each save; a Viewer or Commenter sees nothing while saved. Saving: hollow ring. Waiting to send (offline): cloud with slash, amber. Save failed / unreadable: red octagon (on a host phone header wider than 20 rem the words "Save failed" show beside it on the light, but not the longer "Project can't be saved", which keeps the glyph below 26 rem and leaves Undo and Redo in place; while the light is failed, which ends when it leaves Failed (including the 0.8 s Saving hold of a Retry), Redo steps aside from 20 to 26 rem and Undo too below 22.25 rem, so the Project name is cut no lower than 120 px (shorter only when the name is short); Redo stays on Mod+Shift+Z and in the Palette through the Project menu; a short frame keeps the glyph below 26 rem and draws the words from 26 rem; on the unreadable-queue failure the buttons can stay aside while saves still go through); the popover gives the reason, "Retry" where it retries, otherwise "Open Needs attention", and "Download a copy" (host) of the project file as last saved. Project unavailable: red octagon; the popover offers "Open Needs attention" only.
- **Shared elements used:** Icon language.
- **Story to build:** `Shell/SaveIndicator` stories `Saved`, `JustSaved`, `Saving`, `WaitingToSend`, `Failed`, `Unavailable`.

### CMP-PIPELINE-CHIP · Pipeline status chip

- **Today:** SCR-SHELL-TABLET (status bar box), SCR-PHONE-LISTEN--phone-light.png (full-width bordered box). Language: step counts and job names. Hierarchy: completed jobs keep occupying space.
- **Fate:** merge into the Prepare stage badge.
- **Spec:** ring around the Prepare icon shows overall progress; amber dot when stalled or failed; clicking the badge while not in Prepare opens a 300 px popover listing running jobs (icon, plain name such as "Transcribing", percent, Cancel) with "Open Prepare". Completed jobs disappear and post one toast with their next action ("Transcript ready · Review 12 suggestions").
- **Shared elements used:** Stage bar badge, TOAST.
- **Story to build:** `Shell/StageBar` story `PrepareRunningPopover`.

### CMP-TABS · Bottom panel tabs (and CMP-SPLITTER, CMP-DRAWER-HANDLE, CMP-LAYOUT-CHIP)

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png. Purpose: six tabs hold four unrelated jobs (text, collaboration, reports, setup). Interaction cost: "Shorter", "Taller", "Reset panel size" text buttons duplicate the drag grip. Consistency: the layout chip "Restore" appears in the transport.
- **Fate:** remove. Transcript becomes the Script pane; Comments, Impact, Tighten go to Review; History becomes the Undo history popover (long-press or right-click Undo); Pipeline goes to Prepare. The splitter becomes the plain divider between timeline and Script (drag; double-click resets; keyboard: focus it, ←/→ 16 px, Shift 64 px, Enter resets). No text buttons. Drawer handle and layout chip are removed.
- **Story to build:** `Edit/Divider` stories `SideBySide`, `Stacked`, `Focused`.

### Timeline

### CMP-TIMELINE · Timeline canvas

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png, SCR-PHONE-TIMELINE--phone-light.png. Hierarchy: three unlabeled rows (chapters, a blue bar, orange blobs) take 95 px above the tracks. Hierarchy: half the timeline height is empty. Touch: phone lanes are 200 px tall but the clip label and edges are small.
- **Fate:** restyle.
- **Spec:**
  - Stack top to bottom: ruler 24 px; marker lane 24 px; lanes filling the rest. On phone and when Script focus is on, the NEW: Overview strip (16 px) sits above the ruler showing the whole episode with a draggable viewport rectangle.
  - Lane: track color as a 3 px left edge on the header and a 6 % tint behind the lane. Clips draw as rounded 6 px rectangles in the track color with the waveform at 70 % contrast.
  - Playhead: 2 px accent line across ruler and lanes with a 10 px triangle on the ruler; on phone it is fixed at the horizontal center (existing fixed-playhead behavior) and content scrolls under it.
  - Suggestions draw in-lane as hatched regions (shared Suggestion element); applied cuts draw as Seam marks.
  - Corner zoom cluster: bottom-right of the lanes, 8 px inside: Fit, Zoom out, Zoom in, the eye, Range on touch, and the Script toggle where there is a Script pane (not on the phone); 32 px, 44 px on touch; the phone's five buttons are one row at 320 px. Snap is the magnet above the track headers at every width and frame.
  - "+" row under the last lane in the header column: 32 px button opening Import audio / Empty track / Record a take (goes to Record with "add to this project" preselected).
- **Primary action:** select (click) on content.
- **Anticipated next action:** after selecting, a verb; the action bar is already beside the object.
- **Keyboard:** Tab moves focus through clips in time order on the focused lane; ↑/↓ moves between lanes; Enter selects; arrow keys on a focused handle trim; = / - / \ zoom; Z zooms to the selection.
- **Touch:** one-finger horizontal swipe pans; pinch zooms about the fingers; tap selects; long-press empty opens Create here; long-press then drag selects a range.
- **States:** empty (SCR-SHELL-INGEST), loading peaks (flat center line in track color until peaks arrive), recording (OVL-RECORDING), guest read-only (no handles; tap selects for Comment/Hear only).
- **Shared elements used:** Suggestion, NEW: Seam, NEW: Overview strip, NEW: Corner zoom cluster, Action bar.
- **Story to build:** `Edit/Timeline` stories `ThreeTracks`, `TwelveTracks`, `DeepZoom`, `WithSuggestions`, `WithCuts`, `PeaksLoading`, `ReadOnlyGuest`, `PhoneFixedPlayhead`.

### CMP-RULER · Time ruler

- **Today:** SCR-SHELL-DESKTOP shots, PNL-TRANSCRIPT shots. Interaction cost: dragging the ruler does not scrub. Hierarchy: the ruler and its comment anchors visually merge with the marker rows.
- **Fate:** restyle.
- **Spec:** 24 px. Labels in Plex Mono 11 px at adaptive intervals (never closer than 64 px). Click seeks; drag scrubs with audio (short grains, 1× speed cap); double-click fits; the current selection draws as a 4 px accent band along the bottom of the ruler with 12 px drag handles at both ends (resize the selection from the ruler). Comment anchors move to the marker lane.
- **Shared elements used:** Transport (playhead), OVL-RANGE band.
- **Story to build:** `Edit/Ruler` stories `Fit`, `Zoomed`, `WithSelection`, `Scrubbing`, `Phone`.

### CMP-MARKERS · Marker lane

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png. Hierarchy: chapters, the social clip bar and comment blobs each get their own unlabeled row (direction doc problem 3). Language: nothing names what the blue bar and orange blobs are.
- **Fate:** restyle into one NEW: Marker lane.
- **Spec:** one 24 px lane. Chapter: 12 px flag in the chapter token with its title inline (truncated at the next marker). Comment: 16 px speech-bubble pin in the comment token with the author's initial; a span comment draws a 3 px bar in the same color from start to end. Social clip: bracket pair "[ ]" in the social token connected by a 2 px line, title on hover. Hover any marker: label tooltip with time. Click: select (action bar). Drag a chapter or bracket edge: move with a readout chip. Double-click empty lane: add chapter at that time and open its name for typing. Overlapping markers stack into a "+3" chip that opens a list.
- **Shared elements used:** Icon language, Action bar, NEW: Readout chip.
- **Story to build:** `Edit/MarkerLane` stories `AllKinds`, `Dense`, `Selected`, `AddingChapter`, `Phone`.

### CMP-CLIP · Clip block

- **Today:** INS-CLIP--desktop-light.png, POP-JOIN--desktop-light.png. Direct manipulation: trim handles and fade corners are invisible until you know where to hover; numbers live in a form. Language: "reference · 1m 0s" label repeats the track name on every clip.
- **Fate:** restyle.
- **Spec:**
  - Label only when useful: take name or source file, top-left 11 px, hidden when the clip is narrower than 80 px.
  - Hover (pointer): 8 px trim zones at both edges show a ↔ cursor; fade knobs (10 px circles) appear at the top corners. Selected: 2 px accent outline, trim handles become visible 6 × 24 px tabs, fade knobs stay visible; on touch the handles' hit areas grow to 44 px.
  - Fades draw as a curve in the top corners with the faded area at 40 % opacity.
  - Seams between adjacent clips draw as NEW: Seam marks (6 px diamond on the lane's top edge).
  - Muted region: diagonal grey hatch with a speaker-off glyph at its start. Cut regions are gone from the timeline (time removed) and leave a Seam.
  - During any drag a NEW: Readout chip floats 12 px above the pointer: "−120 ms · 12:04.340".
- **Shared elements used:** NEW: Seam, NEW: Readout chip, Action bar.
- **Story to build:** `Edit/Clip` stories `Idle`, `Hover`, `Selected`, `Trimming`, `FadeDrag`, `Muted`, `Narrow`, `Touch`, `ReadOnly`.

### POP-JOIN · Join popover

- **Today:** POP-JOIN--desktop-light.png. Interaction cost: a popover with a segmented Cut/Fade/Crossfade, a slider and a sentence of explanation, plus separate Seek and Audition buttons. Consistency: the same seam is called "join" here and "boundary" in the transcript.
- **Fate:** merge into the Seam action bar and Seam inspector.
- **Spec:** clicking a Seam selects it. Action bar: Hear (plays 2 s before to 2 s after, Shift+Space), join type as a 3-icon segmented (hard edge, fade, crossfade), Keep (only when the seam is a cut: restores it), Comment, Inspect. Inspect opens the sheet with a length Scrub field (0 to 500 ms), A/B Hear before/after, and the roll offset (DLG-PRECISION content). Changes apply on release; Hear replays automatically after each change while the sheet is open (anticipating "did that fix it?").
- **Shared elements used:** NEW: Seam, Action bar, Inspector sheet, A/B audition, NEW: Scrub field.
- **Story to build:** `Edit/Seam` stories `Selected`, `CrossfadeInspector`, `CutSeamWithKeep`, `Blocked` (crossfade impossible: segment hidden, reason in sheet), `Phone`.

### POP-CHOOSER · Touch target chooser

- **Today:** not reached (no shot, no story). Interaction cost: needed only when a finger covers several targets.
- **Fate:** keep, restyle.
- **Spec:** on long-press over overlapping targets, a fan of 44 px round chips appears 56 px above the finger, each with its target's icon and its track color ring: the object kind (clip, seam, comment, suggestion, envelope point, chapter, social clip, word), or for a clip's edge handles the edge itself (trim start, trim end, fade in, fade out). When two shown chips are envelope points, each carries its gain (else its time) as a short tag on its outer edge. Slide to a chip and lift to select. Lifting anywhere else leaves the fan open, and its caption reads "Tap an item, or tap away" (spoken once), which gives way to an item's label while a finger is on it (and returns if the finger slides off and lifts) and is gone for good once keyboard focus moves to an item; a tap on an item picks it, and a tap away or Escape closes it with no change. Never shown when one target is unambiguous.
- **Shared elements used:** Icon language.
- **Story to build:** `Edit/TargetChooser` stories `TwoTargets`, `FourTargets`, `NearEdge`, `EdgeKinds`, `EnvelopePoints`, `EnvelopePointsBelow`, `Lifted`.

### CMP-RANGE-ACTIONS · Range actions bar

- **Today:** INS-RANGE--desktop-light.png, --phone-light.png, INS-WORD--desktop-light.png. Hierarchy: a full-width toolbar pushes the timeline down 68 px (152 px with word controls). Hierarchy: "Fill room tone" shows disabled with a sentence explaining why. Interaction cost: seven text buttons plus "Add word before / after / Drop first / last word / Ignore".
- **Fate:** merge into the Action bar (range variant).
- **Spec:** action bar over the range: Hear, Cut, Split, Comment, More (Mute, Fill with room tone only when the range contains a gap, Move to speaker only when lanes are speaker-split, Export selection…, Copy), Inspect (In, Out, Length Scrub fields). Left of the verbs: NEW: Scope chip showing which tracks are affected as stacked track-color dots ("All" when all) and a ripple glyph when time will close. Clicking the scope chip opens track toggles. The range edges are dragged directly on the lane or ruler; word-range adjustments are drag handles on the text selection (CMP-WORDRANGE).
- **Anticipated next action:** after Cut, the next similar range. See INT-WORD-CUT and INT-RANGE.
- **Shared elements used:** Action bar, NEW: Scope chip, Inspector sheet.
- **Story to build:** `Edit/ActionBar` stories `Range`, `RangeWithGap`, `RangeScopeOneTrack`, `RangePhoneDock`.

### CMP-SOLO-CHIP · Solo chip

- **Today:** no shot (phone header only). Feedback: soloed playback is easy to forget and silently changes what you hear.
- **Fate:** keep; move to the player bar on all devices.
- **Spec:** when any track is soloed, the player bar's right zone shows the Solo pill (headphones, 'Solo {names}', ✕ with a 44 px touch hit area); ✕ clears all solos. The bar never gives up the glyph or ✕, at any fit level, at 22 rem or in a short frame; only the text hides. A timeline 30 rem and wider also shows 'Solo on · Clear solo' in the corner above the headers. Hidden otherwise.
- **Shared elements used:** NEW: Player bar.
- **Story to build:** `Shell/PlayerBar` story `Soloed`.

### Overlays

### OVL-PENDING · Pending edit regions

- **Today:** INS-PENDING--desktop-light.png. Hierarchy: a card with "Edit timing / Approve / Reject" sits over the guest lane, unrelated to the reference lane it belongs to. Language: "pending edit", "Approve/Reject" vs "suggestion" elsewhere.
- **Fate:** restyle into the shared Suggestion element.
- **Spec:** suggestion regions draw as 45° hatching in the suggestion token over the affected lanes, 2 px outline, with a 16 px kind glyph at top-left (filler, pause, false start, guest suggestion avatar). Click selects; the action bar shows Hear (A before / B after), Cut (accept, Enter), Keep (reject, X), Comment, Inspect; a suggestion to leave alone shows Leave (Enter or Backspace; dismisses it and keeps the audio) and Reject instead of Cut and Keep, and in Review the Decision card names that verb Leave and the decided row and Undo read Left alone. When the region scrolls out of the timeline the bar stays pinned at the nearest edge with Show edit. After Enter or X the selection moves to the next suggestion in time order and the timeline scrolls to it (anticipating the next decision); Shift+Tab goes back. Edge handles (6 × 24 px, 44 px touch) drag bounds directly.
- **Shared elements used:** Suggestion, Action bar, A/B audition.
- **Story to build:** `Edit/Suggestion` stories `Kinds`, `Selected`, `DragEdge`, `GuestSuggestion`, `Phone`.

### OVL-APPLIED · Applied edit ticks

- **Today:** not reached (index note: ticks never rendered). Purpose: users can't see where cuts landed.
- **Fate:** merge into NEW: Seam marks.
- **Spec:** every applied cut leaves a Seam mark with the removed length in the tooltip ("2.4 s cut · filler"). Selecting it gives Keep to restore.
- **Story to build:** `Edit/Seam` story `AppliedCuts`.

### OVL-EDITMARKERS · Edit marker layer

- **Today:** no shot of my own; storied (EditMarkerLayer AllTypes). Consistency: three glyph families (cut, ripple, blade) plus chips.
- **Fate:** merge into NEW: Seam marks (cut seam diamond filled; split seam diamond hollow).
- **Story to build:** `Edit/Seam` story `SeamKinds`.

### OVL-STALE · Stale render bands

- **Today:** storied only. Feedback: bands flag regions the user can't act on.
- **Fate:** remove. Mix freshness shows only in the player bar ring; playback uses edited stems until the mix catches up.
- **Story to build:** none.

### OVL-PRESENCE · Remote playheads and selections

- **Today:** MENU-PEOPLE--desktop-light.png (G avatar pinned on the lane). Consistency: avatar sits on the clip label.
- **Fate:** restyle.
- **Spec:** remote playhead: 1 px line in the person's color with a 16 px avatar flag on the ruler. Remote selection: 1 px outline in their color, no fill. Cursor shown only within the lanes. Hidden for the person you follow.
- **Shared elements used:** Person tile (avatar form).
- **Story to build:** `Edit/Presence` stories `TwoRemote`, `RemoteSelection`, `Phone`.

### OVL-ENVELOPE · Volume envelope

- **Today:** INS-ENVELOPE--desktop-light.png. Interaction cost: Show, Edit, then "Select a point" dropdown and "Add point" button. Language: "1.00× is unchanged, 0 is silent, 1.50× is the maximum".
- **Fate:** restyle; points created directly.
- **Spec:** shown from track or clip More > Volume, or when points exist. Line in the track color, 2 px, values in dB. Click the line adds a point; drag moves it (readout chip "−3.0 dB · 12:04.3"); select shows action bar (Hear, Remove, Inspect: Time and Level Scrub fields); Backspace removes. Hide envelope from the eye popover.
- **Shared elements used:** Action bar, NEW: Scrub field, NEW: Readout chip.
- **Story to build:** `Edit/Envelope` stories `Empty`, `Points`, `PointSelected`, `Dragging`, `Phone`.

### OVL-BLEED · Automatic reduction regions

- **Today:** storied only (INS-BLEED--desktop-light-story.png). Purpose: niche inspection.
- **Fate:** keep, shown only while the clip's "Auto reduction" section is open in its inspector.
- **Spec:** regions draw as a 20 % wash with a downward-arrow glyph; selecting one shows Hear (A/B), Keep (restore original audio), Inspect.
- **Story to build:** `Edit/AutoReduction` stories `Regions`, `Selected`.

### OVL-PROSODY · Prosody overlay

- **Today:** no shot, no story. Purpose: unclear to non-experts.
- **Fate:** keep behind the eye popover, off by default.
- **Story to build:** `Edit/CornerControls` story `ProsodyOn`.

### OVL-RECORDING · Recording overlay

- **Today:** no shot. Feedback: the only in-Edit sign of a live take.
- **Fate:** keep; coordinate with spec-record.
- **Spec:** while a take records, each recording lane shows a red-tinted band growing from the take start to the live edge with a live waveform; the Record stage badge pulses (static dot until the animation pass). Clips under the band can't be edited until the take lands; tapping the band offers "Go to Record".
- **Story to build:** `Edit/Timeline` story `RecordingLive`.

### OVL-RANGE · Range and comment span overlay

- **Today:** INS-RANGE--desktop-light.png (two thin red lines). Feedback: the selected range is two hairlines; hard to see.
- **Fate:** restyle.
- **Spec:** selected range: 12 % accent fill over the scoped lanes only, 2 px accent edges with drag tabs, mirrored as the ruler band. Comment span: same shape in the comment token.
- **Shared elements used:** OVL-RANGE as the one selection drawing.
- **Story to build:** `Edit/Range` stories `AllTracks`, `OneTrack`, `FromText`.

### OVL-COMMENT-BUBBLE · Playback comment bubble

- **Today:** storied only. Purpose: surface comments while listening.
- **Fate:** keep, restyle.
- **Spec:** during playback past a comment, a 240 px bubble appears above its pin in the marker lane for 4 s: avatar, first 80 characters. Click opens the comment popover (INS-COMMENT). Never covers the action bar.
- **Story to build:** `Edit/MarkerLane` story `PlaybackBubble`.

### MENU-CREATE · Create here menu

- **Today:** MENU-CREATE--desktop-light.png. Language: disabled "Add envelope point · Show the volume envelope before adding a point". Consistency: verbs here (Blade cut, Add comment) use different names than the toolbar.
- **Fate:** restyle as the playhead/point variant of the verbs.
- **Spec:** right-click, Shift+F10 or long-press on an empty point opens a 220 px menu headed by the time and track ("12:04.3 · Maya"): Split here (S or Mod+K), Comment here (C), Add chapter here (Shift+C), Add volume point, Paste (when the clipboard has audio). Same icons as the action bar. Rows that can't apply are absent.
- **Shared elements used:** Icon language, Action bar verbs.
- **Story to build:** `Edit/CreateMenu` stories `Lane`, `WithPaste`, `Phone`.

### Tracks

### CMP-TRACK-HEADERS · Track header column

- **Today:** SCR-SHELL-DESKTOP--shell1280-light.png, SCR-SHELL-TABLET--tablet-light.png, SCR-PHONE-TIMELINE--phone-light.png. Hierarchy: name, role, M, S, FX chip, a tiny fader and a grip in 180 px. Language: M/S letters, "FX 1", "Out 0.0 dB". Touch: phone headers are a circle and an unlabeled slider.
- **Fate:** restyle.
- **Spec:**
  - Desktop 168 px. Row 1: 28 px avatar (Person tile avatar form: photo or initials in the track color) with a level ring that lights during playback; name 13/600 (click to rename inline); a stale-stem glyph as a hollow ring on the avatar while rebuilding. Row 2 (shown on hover, focus or when set): mute (speaker-slash icon) and solo (headphones icon) 24 px toggles; level as a thin 64 px bar showing gain, drag horizontally to set (readout chip), double-click resets to 0 dB.
  - Set states stay visible without hover: muted shows a filled speaker-slash and greys the lane; soloed shows a filled headphones icon. In a timeline under 30 rem, avatar only, the avatar carries the mute or solo badge, as on the phone.
  - Effects count and role leave the header (track inspector).
  - Drag anywhere on the header (not on a control) to reorder.
  - Widen the column by dragging its right edge to 280 px: rows then show the full fader with dB and a meter (desktop mixer view).
  - Phone: 56 px column, avatar only with level ring; tap selects the track (action bar: Mute, Solo, Hear, Inspect); mix controls in SHEET-PHONE-MIX.
- **Keyboard:** M mute, Shift+S solo on the focused or targeted track (bare S splits at the playhead); Shift+↑/↓ reorder.
- **Shared elements used:** Person tile (avatar + live level), NEW: Scrub field (level bar), Icon language.
- **Story to build:** `Edit/TrackHeader` stories `Default`, `Hover`, `Muted`, `Soloed`, `ImpliedMute`, `Rebuilding`, `Wide`, `Phone`, `Reordering`.

### CMP-TRACK-FADER · Track fader

- **Today:** SHEET-PHONE-MIX--phone-light.png, INS-TRACK shots. Language: "Staging gain 0.0 dB; plays at 0.0 dB with the volume envelope at 0.0 dB at the playhead / Balance not measured".
- **Fate:** restyle as a NEW: Scrub field (level variant).
- **Spec:** horizontal bar, 0 dB tick, −60 to +12 dB, value text "−3.0 dB" right-aligned; drag, arrow keys 0.5 dB (Shift 3 dB), double-click or double-tap resets. One sentence of help appears only in the track inspector on first open.
- **Story to build:** `Edit/ScrubField` story `Level`.

### CMP-TRACK-MIX and SHEET-PHONE-MIX · Mix sheet

- **Today:** SHEET-PHONE-MIX--phone-light.png. Hierarchy: a paragraph explains which controls save. Touch: M/S 88 px boxes, fader thin; the sheet is full height for two rows.
- **Fate:** restyle.
- **Spec:** phone: mixer icon in the Edit sub-bar opens a sheet sized to content (max 70 %). Each row is two lines on a phone (about 80 px for a one-line name): the avatar sits beside the name, which has its own line (up to three lines), and mute, solo and the level Scrub field share the second, all 44 px or taller; up to 28 rem wide the name has its own line, wider than 28 rem keeps one 3.5 rem row. Solo shows the headphones glyph only (listening-only status is in the tooltip and first-use coach tip "Solo is just for your ears"). Desktop: the wide header column is the mix view.
- **Shared elements used:** Person tile avatar, NEW: Scrub field, Inspector sheet (phone sheet form).
- **Story to build:** `Edit/MixSheet` stories `TwoTracks`, `ManyTracks`, `Soloed`, `ReadOnly`.

### Script pane (transcript as an editing surface)

### PNL-TRANSCRIPT · Transcript panel

- **Today:** PNL-TRANSCRIPT--desktop-light.png, SCR-PHONE-TEXT--phone-light.png, INS-WORD shots. Hierarchy: three visible lines at the bottom; every word is a button with button spacing. Interaction cost: two modes (Find and replace, Follow) change what a click does. Language: permanent help sentence. Touch: on phone the mode buttons wrap to two rows and the help takes three lines.
- **Fate:** replace with NEW: Script pane.
- **Spec:**
  - Header 40 px: search (magnifier, opens CMP-FINDREPLACE inline), low-confidence stepper chip "? 3" (only when > 0; click or Alt+↓ jumps to next), show-cut-text eye toggle, follow-playhead pin toggle. Inline notices (transcribing %, "Transcript out of date · Update") sit at the right of this header.
  - Body: turns (CMP-TURN). Text IBM Plex Sans 16/26, words as plain text runs with normal word spacing, max 68 characters measure, 24 px side padding.
  - No modes. One grammar:
    - Click a word: places the caret before it and seeks the playhead there.
    - Drag across words, Shift-click, or double-click (word) / triple-click (sentence): selects; the action bar appears above the selection.
    - Typing with a selection or pressing F2: Fix text on that selection.
    - Backspace with a selection: Cut. Backspace with only a caret: cuts the word before the caret (undoable).
  - Rendering of state: playing word gets a 2 px accent underline; cut words collapse into an Edit boundary pill (CMP-EDITBOUNDARY) unless the eye is on, then they show struck in the cut token; suggested cuts show struck with hatch background (Suggestion); muted words show greyed with a speaker-slash glyph before the run; a word whose suppression is locked (set by hand), muted or not, carries a small lock in its top corner; low-confidence words get a dotted underline; a cut or mute that could not be sent yet shows a dashed amber line (struck for a cut, under the word for a mute and for a suggestion) and its label adds "waiting to send" ("suggested cut, waiting to send" for a suggestion) until it lands, and the selection clears; hatch stays for suggestions that reached the host. A word the transcriber flagged as a possible hallucination (and that is not suppressed, ignored or cut) gets a dotted line under it, with the tooltip "Possible transcription with no matching speech" and the same line in the word sheet; it is separate from the low-confidence underline and is not counted in the unsure count.
  - Follow: pin on by default. Scrolling by hand turns it off and shows a "Back to playhead" pill at the bottom center; clicking it scrolls and re-pins.
- **Primary action:** select words.
- **Anticipated next action:** after selecting, Cut; after cutting, the next occurrence (INT-WORD-CUT).
- **Keyboard:** ↑/↓ moves the caret by line, ←/→ by word; Shift extends; Mod+F find; Esc clears selection.
- **Touch:** see SCR-PHONE-TEXT.
- **States:** loading (skeleton lines), transcribing (lines appear progressively; untranscribed time shows as a grey "Not transcribed yet · 12:00 to 52:10" row), no transcript (empty state "Transcribe this episode" button that starts the job), stale ("Transcript out of date · Update" notice), guest (select, Hear and Comment only; Fix text and Cut hidden for Viewer and Commenter; Commenter's Cut creates a suggestion).
- **Shared elements used:** NEW: Script pane, Action bar, Suggestion, NEW: Seam (as boundary pill), NEW: Selection handles.
- **Story to build:** `Edit/ScriptPane` stories `Reading`, `Playing`, `WordsSelected`, `WithCuts`, `ShowCutText`, `WithSuggestions`, `LowConfidence`, `Transcribing`, `NoTranscript`, `OutOfDate`, `GuestCommenter`, `WaitingToSend`, `Phone`.

### CMP-TURN · Speaker turn

- **Today:** PNL-TRANSCRIPT--desktop-light.png. Hierarchy: speaker name, a bracketed "[2.4s]" and text run on one line with equal weight. Language: "[35.4s]" timestamps.
- **Fate:** restyle.
- **Spec:** two-column turn: left margin 88 px holds the speaker (20 px avatar + first name 12/600 in the track color); time "12:04" is always visible in the margin under the name, in muted text. Text column right. Turns separated by 16 px. Consecutive turns by the same speaker merge (no repeated name) when the gap is under 2 s.
- **Shared elements used:** Person tile avatar.
- **Story to build:** `Edit/ScriptPane` story `Turns`.

### CMP-GHOST · Restored word chips

- **Today:** storied only. Consistency: a separate chip style for restored words.
- **Fate:** merge. Restored words render as normal text with a 1 s fade-free flash of the keep token behind them (static highlight that clears on next action). No chips.
- **Story to build:** `Edit/ScriptPane` story `JustRestored`.

### POP-SPEAKER · Speaker popover

- **Today:** POP-SPEAKER--desktop-light.png. Hierarchy: a dropdown, "All turns on reference.", Save speaker and Cancel push the turn text sideways. Language: "Save speaker".
- **Fate:** replace with a speaker popover anchored to the margin name.
- **Spec:** 260 px popover: list of speakers (avatar + name, 44 px rows) with a check on the current one; choosing another moves this turn to that speaker's lane (Move to speaker); a pencil on each row renames the speaker everywhere (applies on Enter; Esc cancels). No Save button; Done closes it (4.8a). Undo covers both.
- **Shared elements used:** Person tile avatar, Action bar verb Move to speaker.
- **Story to build:** `Edit/SpeakerPopover` stories `Open`, `Renaming`, `Phone`.

### POP-WORD-EDIT · Inline word correction

- **Today:** POP-WORD-EDIT--desktop-light.png. Feedback: a fixed-width box with system-blue selection that clips the word. Language: "Correct word".
- **Fate:** restyle as Fix text.
- **Spec:** the selected words become an inline text field sized to content (min 48 px), 1 px accent outline, same font. Enter or click outside commits; Esc reverts; Tab commits and moves to the next low-confidence word (anticipating a correction pass). Text changes never move audio; the field's placeholder-free design relies on the outline. On commit, a toast "Text fixed · Undo".
- **Shared elements used:** Action bar verb Fix text, TOAST.
- **Story to build:** `Edit/ScriptPane` stories `FixTextOpen`, `FixTextMultiWord`.

### CMP-FINDREPLACE · Find and replace

- **Today:** CMP-FINDREPLACE--desktop-light.png. Hierarchy: Find and Replace fields render clipped inside the three-line dock. Interaction cost: Preview replacements then Replace all.
- **Fate:** restyle.
- **Spec:** opening search (Mod+F or magnifier) inserts a 44 px bar under the Script header: Find field (with "3 of 12" count and ↑/↓), a toggle to show Replace (second field + "Replace" and "All" icon buttons), match-case toggle (Aa). Matches highlight in the text and as ticks on the overview strip. Two more verbs here anticipate the common case: "Cut all 12" (scissors) which creates 12 cuts as one undo step, and "Select all 12". Esc closes.
- **Shared elements used:** NEW: Overview strip ticks, Action bar verbs.
- **Story to build:** `Edit/FindBar` stories `Find`, `FindReplace`, `NoMatches`, `CutAll`, `Phone`.

### CMP-WORDBAR · Word timing bar

- **Today:** no shot (inspector region). Interaction cost: handles, numeric fields, Apply timing, Cancel draft, Preview, Reload timing.
- **Fate:** merge into the word Inspector sheet.
- **Spec:** Inspect on a word or word run shows a 120 px zoomed waveform of the word with one neighbor each side, start and end handles (drag), Start/End Scrub fields, and Hear. Changes save on release. No Apply or Cancel; Esc during a drag cancels.
- **Shared elements used:** Inspector sheet, NEW: Scrub field.
- **Story to build:** `Edit/InspectorSheet` story `WordTiming`.

### CMP-WORDRANGE · Words-in-range controls

- **Today:** INS-WORD--desktop-light.png. Interaction cost: five large buttons (Add word before/after, Drop first/last, Ignore).
- **Fate:** replace with NEW: Selection handles.
- **Spec:** text selection shows 2 px accent caret handles at both ends with 12 px knobs (44 px touch hit). Drag to extend or shrink by word. Keyboard: Shift+←/→ extends by word; Alt+Shift+←/→ shrinks from the start. Ignore becomes Mute (More).
- **Story to build:** `Edit/ScriptPane` story `SelectionHandles`.

### CMP-EDITBOUNDARY · Edit boundary mark

- **Today:** DLG-PRECISION--desktop-light.png (red "¦" boxes in the text). Language: the glyph has no meaning to a reader. Consistency: called "boundary", "roll join", "trim edge".
- **Fate:** restyle as the text form of NEW: Seam.
- **Spec:** a cut inside the text renders as an 18 px tall pill inline: scissors glyph + removed length ("2.4 s"). Hover shows the cut words in a tooltip. Click selects the Seam: same action bar as on the timeline (Hear across, Keep, join type, Inspect). Drag the pill's left or right edge to roll the seam (readout chip shows ms). With the eye on, the pill is replaced by the struck words.
- **Shared elements used:** NEW: Seam, Action bar.
- **Story to build:** `Edit/Seam` stories `TextPill`, `TextPillHover`, `TextPillRolling`.

### DLG-PRECISION · Precision boundary dialog

- **Today:** DLG-PRECISION--desktop-light.png. Interaction cost: modal over the timeline with ±1/±10 ms buttons, a text field and Apply. Language: "Current source position / Current timeline seam / Proposed source position".
- **Fate:** merge into the Seam Inspector sheet.
- **Spec:** Seam inspector: Offset Scrub field (ms, drag 1 px = 1 ms, Shift 10 ms, Alt 0.1 ms), allowed range drawn as the field's track, A/B Hear before/after the change, join type and length. Applies live on release. No dialog.
- **Story to build:** `Edit/InspectorSheet` story `Seam`.

### Inspector

### SHEET-INSPECTOR · Inspector sheet (and CMP-SEEK-FOOTER)

- **Today:** shots of the shell #2292 replaced: SHEET-INSPECTOR--tablet-light.png, SHEET-PHONE-INSPECTOR-HALF/-FULL--phone-light.png, INS-CLIP--desktop-light.png. Interaction cost: every value has its own Apply button and four step buttons. Hierarchy: header carries Undo, Redo, Expand, Collapse and Close. Touch: phone sheet's grip is inert; "Expand" is a text link. None of these holds on develop now. Values are Scrub fields that apply as they change, with no Apply or step buttons; the card and the phone sheet have one header (icon or avatar, name, Close), and only the full-screen takeover has Undo, Redo and Done; the phone grip works (a tap toggles dock and half and, at full, steps down to half; a drag settles on a detent, and a release more than 24 px below the dock dismisses) and there is no Expand link.
- **Fate:** replace with the shared Inspector sheet.
- **Spec:**
  - Opened by the action bar's Inspect (sliders), the I key, or double-click on an object. Never open by default on selection.
  - Phone track header: the first tap on a track's avatar selects it and shows its dock; a plain tap on the track already selected alone, or Inspect, opens the sheet. Tablet and desktop headers are unchanged.
  - Desktop/tablet: a 320 px card anchored to the action bar, below or above it whichever has room, max height 60 % of the viewport, scrolls inside. Header 40 px: object icon + name (rename inline where applicable) + **Done** (4.8a; a Close X may sit beside it). Body: rows of label (12 px secondary, left) and Scrub field (right). Sections collapse by heading.
  - Phone: the action dock (64 px) is the sheet's first detent. Drag up to half and full (92 %); drag down past the dock clears the selection. Half is the larger of 50 % and min(18 rem, 92 % less the dock), so a 320 px wide phone at default text shows the name and the first two fields without scrolling. Working grip, 36 × 5 px with a 44 px hit. No Expand/Collapse buttons; tapping the grip toggles half/dock.
  - Short frames (large text on a short window or a phone held sideways): where the card's 60 % height, or the phone sheet's 92 %, is under 8.75 rem, neither can hold its header and a field, so the Inspector takes the whole screen as a modal with a **Done** button (Escape also closes it, and there is no Close X, as 4.8a says for a phone or full-screen surface that saves as you go; undo and redo keep working). The name field and every section are the same.
  - Values apply as they change (live preview), committing one undo step on release or Enter. No Apply buttons anywhere.
  - CMP-SEEK-FOOTER's Seek/Play/A-B buttons are removed from the footer; Hear and A/B live in the action bar at the top, always visible.
- **Shared elements used:** Inspector sheet, NEW: Scrub field, Action bar.
- **Story to build:** `Edit/InspectorSheet` stories `DesktopCard`, `TabletCard`, `PhoneDock`, `PhoneHalf`, `PhoneFull`, `LongContent`.

### SHEET-PHONE-INSPECTOR and INS-PEEK · Phone compact inspector and peek

- **Today:** shots of the shell #2292 replaced: INS-PEEK--phone-light.png, SHEET-PHONE-INSPECTOR--phone-light.png. Hierarchy: the peek shows "reference clip" and a time range, but no actions. Interaction cost: undo, redo and expand icons in a peek strip. On develop there is no peek strip: the phone Action dock is the Inspector sheet's dock detent and shows the selection's name and its verbs (a word or range gives up its name when its verbs leave no room; a clip or track keeps it ahead of the third and later verbs), or the playhead verbs when nothing is selected; a grip above the dock, named Inspect, opens the sheet; the sheet has no undo, redo or expand icons.
- **Fate:** merge into the phone action dock (dock detent of the Inspector sheet).
- **Spec:** action dock 64 px above the player bar. On the left, the selected object's short name (no icon on the phone; at most 6 rem, clipped with an ellipsis beyond that, the full name in its tooltip and in the Inspector header), then 48 px verb buttons with icon over 10 px label (labels shown on phone because they are small and help first use; icons alone must still read), then More; the primary, Show and Clear (Close in the sheet) sit at the end. Width goes in this order: the first two verbs (a Hear A/Hear B pair counts as one) and More, then the name, then further verbs, which fold into More. A word or range, which carries its scope chip, gives its name only the room all its verbs leave. A name that would get less than 2.5 rem is read to assistive tech but not shown. At 390 px a clip shows its name with Hear, Split and Comment, a track its name with Hear, Export and Remove, a pending edit Hear A, Hear B and Keep, and a word Hear, Split, Comment and Fix text; at 320 px a clip or track shows its name and two verbs, and a word Hear, Split and Comment. Swipe up for inspector content. On a short frame (SCR-PHONE-TIMELINE) the dock is not drawn and its verbs are in the Tools sheet.
- **Story to build:** `Edit/ActionBar` stories `PhoneDockClip`, `PhoneDockWords`, `PhoneDockSuggestion`, `PhoneDockPlayhead`.

### INS-EMPTY · Nothing selected

- **Today:** INS-EMPTY--desktop-light.png. Purpose: an empty column or a heading with an unmapped-edits list.
- **Fate:** remove. No inspector without a selection. Unmapped pending edits move to Review.
- **Story to build:** none.

### INS-CLIP · Clip inspector

- **Today:** INS-CLIP--desktop-light.png, --phone-light.png, SHEET-PHONE-INSPECTOR-FULL--phone-light.png. Interaction cost: four Apply buttons and sixteen step buttons. Language: "Source start 0", "Inspect automatic audio reduction". Hierarchy: Move clip is a full-width button above the timing.
- **Fate:** restyle.
- **Spec:** header: clip icon + track avatar + "Maya · 12:04 to 12:23". Rows: Start, End, Length (Scrub fields, timeline time, mono); Source in (Scrub field with a 40 px source mini-map showing used portion); Fade in, Fade out (Scrub fields with a curve-shape picker: linear, equal-power, S); Gain (dB Scrub field); Track (row of track avatars, tap to move the clip to that track at the same time); Auto reduction (toggle + "Show regions" which reveals OVL-BLEED). Delete lives on the action bar (Cut / Backspace).
- **Story to build:** `Edit/InspectorSheet` stories `Clip`, `ClipPhone`, `ClipReadOnly`.

### INS-CLIP-MULTI · Several clips

- **Today:** INS-CLIP-MULTI--desktop-light.png. Feedback: shows the first clip's form only; no sign that several are selected.
- **Fate:** restyle.
- **Spec:** header "3 clips" with stacked track avatars. Rows: Fade in, Fade out, Gain (relative, shows "Mixed" until changed; scrub applies the delta to all). Action bar verbs apply to all selected.
- **Story to build:** `Edit/InspectorSheet` story `MultiClip`.

### INS-PENDING · Suggestion inspector (in Edit)

- **Today:** INS-PENDING--desktop-light.png, --phone-light.png. Interaction cost: Approve/Reject plus two source fields with eight step buttons, "Apply timing" and "Snap to silence". Language: "Review required", "Boundary inaudible".
- **Fate:** restyle; full decision flow is the Review stage (spec-review).
- **Spec:** header: kind glyph + "Filler · Jon · 0.8 s". Rows: Why (one sentence from the suggester), Start and End Scrub fields that follow the Snap toggle (on by default, snapping to silence; holding Alt while dragging or committing inverts it for that one gesture), Confidence as a 5-dot meter. Verbs on the action bar (Hear A/B, Cut, Keep). After Cut or Keep, the sheet follows the selection to the next suggestion.
- **Story to build:** `Edit/InspectorSheet` stories `Suggestion`, `SuggestionLowConfidence`.

### INS-APPLIED · Applied edit

- **Today:** not reached. Purpose: inspect and restore an applied cut.
- **Fate:** merge into the Seam inspector (cut seam): "2.4 s cut · filler · applied by cleanup 12 min ago", Keep restores.
- **Story to build:** `Edit/InspectorSheet` story `CutSeam`.

### INS-TRACK · Track inspector

- **Today:** INS-TRACK--desktop-light.png, --phone-light.png. Language: "Staging gain… Balance not measured", "Clear clip light". Interaction cost: Show and Edit volume envelope as two buttons; Track actions in a sub-menu; Remove track with a confirm dialog.
- **Fate:** restyle.
- **Spec:** header: avatar + name (inline rename). Rows: Person (speaker picker: avatars), Kind (segmented icons: voice, music, other), Level (Scrub field), Mute/Solo toggles, Effects (list rows with on/off toggles), Volume envelope (toggle shows it on the lane), Split speakers (only when the track holds more than one voice; opens DLG-SPLIT owned by spec-prepare), Replace audio. Remove is the action bar's trash verb; it removes at once with an Undo toast (no confirm, since Undo restores it).
- **Story to build:** `Edit/InspectorSheet` stories `Track`, `TrackMusic`, `TrackPhone`.

### INS-CHAPTER · Chapter

- **Today:** INS-CHAPTER--desktop-light.png. Interaction cost: Title field and Time field with Apply.
- **Fate:** restyle; editing is direct on the marker.
- **Spec:** select chapter: action bar Hear (from here), Fix text (rename inline on the marker), Remove. Inspect: Title field, Time Scrub field. Dragging the flag moves it.
  - **Spec (NEW):** "Open in Deliver" opens `deliver/chapters/<id>` (host and Editor).
- **Story to build:** `Edit/InspectorSheet` story `Chapter`.

### INS-SOCIAL · Social clip

- **Today:** INS-SOCIAL--desktop-light.png. Interaction cost: two time fields and Apply. Language: "Score 0.77", "Approved no", "Review required".
- **Fate:** restyle; export of clips is in Deliver.
- **Spec:** action bar: Hear, Fix text (title), Comment, Remove. Inspect: Title, Start/End Scrub fields, Quality as a 5-dot meter. Bracket edges drag on the marker lane.
- **Story to build:** `Edit/InspectorSheet` story `SocialClip`.

### INS-COMMENT · Comment

- **Today:** INS-COMMENT--desktop-light.png, --phone-light.png. Hierarchy: comment body sits below Time, Author, Status and Tracks metadata. Interaction cost: Resolve is a large red primary.
- **Fate:** replace with a comment popover in place (thread UI owned by spec-review; same component).
- **Spec:** clicking a comment pin opens a 320 px popover anchored to it: author avatar + name + relative time, body, replies, reply field (Enter sends), resolve check icon in the header. Edit shows it in place; Review shows it in the queue. Same component.
- **Story to build:** `Edit/CommentPopover` stories `Open`, `WithReplies`, `Resolved`, `Phone`.

### INS-WORD · Words

- **Today:** INS-WORD--desktop-light.png, --phone-light.png. Hierarchy: Range actions and words-in-range buttons fill 150 px above the timeline; on phone the sheet covers the text being edited.
- **Fate:** restyle.
- **Spec:** action bar above the words (Hear, Cut, Fix text, Comment, More: Mute, Move to speaker, Copy). Inspect: text, confidence meter, timing (CMP-WORDBAR content). On phone the dock leaves the selected line visible by scrolling the text so the selection sits above the dock.
- **Story to build:** `Edit/InspectorSheet` story `Words`; `Edit/ActionBar` story `Words`.

### INS-RANGE · Range

- **Today:** INS-RANGE--desktop-light.png, --phone-light.png. Language: "27.79–60.00 s · reference". Hierarchy: disabled Fill room tone with explanation.
- **Fate:** restyle (see CMP-RANGE-ACTIONS). Inspect: In, Out, Length Scrub fields; Scope track toggles.
- **Story to build:** `Edit/InspectorSheet` story `Range`.

### INS-ENVELOPE · Volume envelope workspace

- **Today:** INS-ENVELOPE--desktop-light.png. Interaction cost: Done, Show, "Select a point" dropdown, Add point.
- **Fate:** merge into OVL-ENVELOPE direct editing plus point Inspect (Time, Level).
- **Story to build:** `Edit/InspectorSheet` story `EnvelopePoint`.

### INS-BLEED · Automatic reduction

- **Today:** INS-BLEED--desktop-light-story.png. Language: technical terms ("attenuation", "evidence").
- **Fate:** keep content, restyle into an Inspector sheet section opened from the clip's Auto reduction row; region verbs Hear A/B and Keep.
- **Story to build:** `Edit/InspectorSheet` story `AutoReduction` (reuse the existing state set: Loading, Empty, FailedLoad, Saving, Guest).

### Video Program

### CMP-PROGRAM-BAR · Program bar

- **Today:** a "Director made N switches · Review" label inside the Video studio's Program tab; no row in Edit.
- **Fate:** NEW.
- **Spec:** a 32 px row at the top of the Edit timeline, above the ruler, that does not scroll sideways: the header of the Program lane. The same row sits at the top of the Video studio, where it leads with Play/Pause because the player bar is behind the sheet. It shows only on a host project whose Program has two or more synced cameras or any shot; on an audio-only project there is no row and no reserved space. States, first that applies: the Direct the show card (CMP-DIRECT-SHOW); Live ("Live · Cam 2 since 12:04" and End, Esc); Reviewing; "Director made 212 switches · Review" (More: Mark all reviewed); "All 212 switches reviewed"; "Director off · 14 pinned shots" (More: Direct the show). Reviewing reads "Switch 3 of 212 · 12:04 · Cam 2 (Sam) · Active speaker" with Previous switch (←), Next switch (→), the angle chips with key caps, Mark reviewed (Enter, primary, takes focus), Inspect (I) and Done (Esc). Review starts at the first unreviewed switch at or after the playhead. Each step selects the shot, seeks 1.5 s before the switch and plays. Mark reviewed keeps the switch and moves to the next; → alone never marks. While a change is saving, Mark reviewed and the chips read "Saving…".
- **Phone:** the same row at the top of the Edit lanes; buttons 44 px; no key caps.
- **Story to build:** `Edit/ProgramBar` stories `Summary`, `AllReviewed`, `Manual`, `Live`, `Reviewing`, `ReviewingSaving`, `InVideoStudio`, `Phone`.

### CMP-DIRECT-SHOW · Direct the show

- **Fate:** NEW.
- **Spec:** once per project on this device, when a second camera finishes syncing and the director is off with no shots, the Program bar opens as a card (not modal; it takes no focus): title "Direct the show", body "ShareCut can cut between your 2 cameras as people talk. Every switch stays editable, and Undo takes it all back." Primary **Direct the show** (the default, first in tab order), quiet **Not now**. Direct the show turns the director on as one undo step; the toast reads "Directed the show: 212 switches" with Undo, and the card becomes the summary row. Not now hides it for this project and says "Direct the show is in Commands and shortcuts any time."
- **Story to build:** `Edit/ProgramBar` stories `DirectTheShow`, `DirectTheShowPhone`.

### INS-SHOT · Shot

- **Fate:** NEW.
- **Spec:** header: camera glyph, "Shot · 12:04 to 12:11", length (mono). **Angle**: chips for each camera with its key cap, Wide, Grid; an unsynced camera's chip is disabled, "Still syncing". **Why this angle**: the director's reason in one sentence, then what holds the shot: "Pinned by you", "Reviewed", or "Held by a comment" with its first words (opens it); an auto shot nothing holds reads "The director may re-cut this after an edit nearby". Buttons: Pin shot / Unpin shot, Mark reviewed (absent once reviewed), Reframe…. Buttons act on the shot shown and read "Saving…" until the reply; if an edit removed the shot meanwhile: "That shot changed after an edit. Pick it again." **Overlay** (collapsible): "Lower thirds and logos over this shot are edited in Overlays." and **Open Overlays**. In the Video studio's Program tab the same sections follow the shot under the playhead when no shot is selected.
- **Story to build:** `Edit/InspectorSheet` stories `Shot`, `ShotPinned`, `ShotHeldByComment`, `ShotSaving`, `ShotPhone`.

### Commands and shortcuts, gestures, feedback

### DLG-PALETTE · Commands and shortcuts

- **Today:** DLG-PALETTE--desktop-light.png, --phone-light.png. Hierarchy: a help sentence and a "Show remaps" checkbox above the results. Language: "K alone stops playback; Mod+K is Blade cut".
- **Fate:** keep, restyle.
- **Spec:** opened by the header magnifier, /, ? or Mod+Shift+P. 560 px centered card at 20 % from the top (phone: full-height sheet, search field at the top; opened after a touch (the last pointer), Search is not focused, so the keyboard stays down while Recent, the groups and Gestures stay visible until the field is tapped; opened after a mouse or pen, Search is focused). Search field first; below it "Recent" (5) when empty, else ranked results. Rows 36 px: verb icon, name, context ("in Edit"), key caps right. Enter runs; Tab shows the row's key so it can be remapped. Results include stages, projects, people, speakers and chapters ("Go to Chapter: Intro"). Gestures are a result group ("Gestures") on touch devices. A Video group appears only on a project with video. The 1–9 rows show "follow the camera order and can't be changed" instead of a remap field.
- **Story to build:** `Shell/Palette` stories `Empty`, `Search`, `NoMatch`, `Remap`, `Phone`.

### DLG-GESTURES · Gestures cheatsheet

- **Today:** DLG-GESTURES--phone-light.png. Language: a paragraph about Move clip that reads as documentation. Purpose: teaches gestures after the fact.
- **Fate:** remove as a dialog. Replaced by NEW: Coach tips at first use (one per gesture, once) and the palette's Gestures group.
- **Spec (coach tips):** after the first tap on a clip on touch: "Drag the edges to trim" pointing at the handle; first ambiguous tap on touch: "Hold to choose between overlapping items"; first text selection on touch: "Drag the handles to adjust"; first undo need (after the first Cut): "Two-finger tap to undo". 1 line, 240 px max, dismiss on any action, never repeats.
- **Story to build:** `Shell/CoachTip` stories `TrimHint`, `UndoHint`.

### TOAST-MAIN · Feedback toast

- **Today:** no shot of my own; Toast stories exist. Feedback: toasts dock above sheets and rails in different places per device.
- **Fate:** restyle.
- **Spec:** one position: centered, 12 px above the player bar (phone: above the action dock if open). Max 480 px, 44 px tall, one line: icon + past-tense result + up to one action ("Undo" for every edit, or the next step such as "Review"). 6 s, paused on hover. A new toast replaces the old one; consecutive same-kind edits merge ("3 cuts · Undo all").
- **Shared elements used:** TOAST.
- **Story to build:** `Shell/Toast` stories `Cut`, `MergedCuts`, `NextStep`, `Error`, `Phone`, `AboveDock`.

### EMPTY-STATES · Empty states in this area

- **Fate:** restyle to one pattern: 48 px icon, one line of plain text, one primary button. Instances: Edit with no tracks (SCR-SHELL-INGEST), Script with no transcript ("Transcribe this episode"), Find with no matches ("No matches"), Mix sheet with no tracks (not reachable; sheet hidden).
- **Story to build:** `Shell/EmptyState` stories `NoTracks`, `NoTranscript`, `NoMatches`.

### DLG-ASK-CONFIRM · Confirms in Edit

- **Today:** DLG-ASK-CONFIRM--phone-light.png ("Remove the reference track?"). Feedback: confirm for an undoable action. Touch: blade on phone asks "Cut at 0:12?".
- **Fate:** remove both Edit confirms (Remove track, touch blade). Undo toast instead. Confirms stay only for actions Undo can't reverse (none in Edit).
- **Story to build:** none for Edit.

### Phone screens

### SCR-PHONE-LISTEN · Listen

- **Today:** SCR-PHONE-LISTEN--phone-light.png, MENU-MAIN--phone-light.png. Hierarchy: a dark card on a light page holds the title and hamburger. Hierarchy: −15s/+15s are as large as play. Language: "1 pending edit" underlined link, the activity log box.
- **Fate:** replace with the Player bar and NEW: Player sheet.
- **Spec:** swipe up on the player bar (or tap its time) opens the Player sheet at full height: episode title, chapter name at the playhead, a 64 px whole-episode waveform scrubber with chapter ticks and comment dots, timecode, transport (back 15, play 72 px, forward 15), Hear original hold button, a "Comment at 12:04" button that opens a one-line composer at the bottom, and the chapter list below. Swipe down to close. Status (pending edits, jobs) shows as stage badges, not here.
- **Shared elements used:** NEW: Player bar, NEW: Player sheet, A/B audition.
- **Story to build:** `Shell/PlayerSheet` stories `Paused`, `Playing`, `Commenting`, `Chapters`, `Guest`.

### SCR-PHONE-TIMELINE · Phone timeline

- **Today:** shot of the shell #2292 replaced: SCR-PHONE-TIMELINE--phone-light.png. Hierarchy: 700 px of grey below two lanes. Touch: tool row (select/blade, range, zoom ±, undo, redo) sits above the nav. Language: lanes show a circle "R" and an unlabeled slider. On develop the phone timeline is the Edit stage's Timeline surface: the lanes fill the height down to the Action dock, the Player and the stage tabs; there is no tool row, and the view controls float over the lanes as one group; a lane's header is the track's avatar, with the track name read to assistive tech only.
- **Fate:** replace with Edit stage, waveform surface.
- **Spec (390 × 844):**
  - Header 44 px: title (truncates), save dot, Undo, Redo, avatars, search.
  - Header 20 rem wide or narrower (a 320 px phone at default text; a 390 px phone at 125 % text or more): people, Invite and Search leave the header and become rows of one menu after the host header's Undo and Redo, the search row reading "Commands and shortcuts". The menu is a More (ellipsis) button; where the header already holds the Stage menu, the rows come after the stage entries in that menu instead. The Project menu stays in the header.
  - The same menu takes the right side (people, Search, Invite on a host header, Appearance on a link) in two more cases, whatever the header's width:
    - A short frame. The frame is short when it cannot hold its header, Player, tab bar, Edit sub-bar and action dock, and the stage's minimum body together, when the Player takes more than 40 % of its height, or on Edit when the zoom corner would cover a lane. It is measured, so it follows text size, header wrapping and the safe area. On a phone a short frame also folds the tab bar into the Stage menu, a button with the current stage's icon, name and a chevron (a guest header hides the name visually at 20 rem or narrower, or at 19 rem or narrower when the Player holds Undo and Redo, and keeps it in the accessible name), whose menu lists the same stages as the tab bar (same order, role gate and badges) and then the right-side rows. Off the phone the Stage bar stays in the header and the menu is the More button with the right-side rows only. The Project menu button's title is hidden visually and kept for assistive tech.
    - A phone Editor link (a link with the edit role, on the phone shell). Its header holds the More button, or the Stage menu on a short frame, with people, Search and Appearance. The tab bar stays unless the frame is also short. Guest rows and the Redo rule are in spec-review-deliver.md, guest review.
  - Tools sheet: on a short frame, on Edit when the project has tracks, a Tools button (timeline icon, named "Tools"; on a phone "Tools, Timeline" or "Tools, Script", with ", range armed" while armed) follows the menu in the header and opens the Tools sheet (on a phone at Full; off the phone the sheet is centered). The sheet holds what the frame has no room for. On a phone: the Edit surface switch, the action dock's verbs (ending with Clear selection, unless the Script header already has one), the zoom corner while the Timeline surface is up, and Mix. Off the phone: the zoom corner with its Script toggle, and Mix. In a short Edit frame, if the measured Timeline band below its sticky chrome and above the Player cannot fit the floating track-selection Action bar, its verbs and Clear selection also live in Tools, using the existing action dock. Snap stays in the track-header corner and the Player Clear solo X stays direct, both with their existing 44 CSS px touch targets. Other selection kinds and Script keep their existing placement. The More command opens the relocated menu through Tools; the first Escape closes the menu and the next closes the sheet. When the frame grows, the open Tools sheet keeps its actions until it closes, then the bar returns to its normal floating home and focus returns to that action when appropriate. Mix shows only where the mix can be edited. While the frame is short the zoom corner is not drawn on any device, and on a phone neither are the Edit sub-bar and the action dock.
  - Edit sub-bar 44 px: surface switch segmented (waveform icon / text icon, 2 × 56 px) centered; left: scope of zoom "Fit" icon; right: mixer icon (Mix sheet) and eye.
  - Overview strip 16 px, ruler 24 px, marker lane 24 px.
  - Lanes fill the remaining height (2 tracks: about 230 px each), header column 56 px.
  - Fixed playhead at center. Swipe pans and scrubs (audio while finger moves slowly, under 1× speed).
  - With nothing selected the action dock shows playhead verbs: Split here, Comment here, Add chapter; this replaces Blade on phone.
  - Player bar 56 px, stage tabs 56 px + safe area (a short frame folds the tabs, above).
- **Touch:** tap clip selects; drag selected clip edges trims; drag fade knobs; long-press then drag on a lane selects a range; pinch zooms; two-finger tap undoes; three-finger swipe left/right undo/redo.
- **Story to build:** `Edit/PhoneEdit` stories `Wave`, `WaveClipSelected`, `WaveRange`, `WaveDeepZoom`, `WaveNothingSelected`.

### SCR-PHONE-TEXT · Phone text

- **Today:** shots of the shell #2292 replaced: SCR-PHONE-TEXT--phone-light.png, INS-WORD--phone-light.png. Touch: mode buttons wrap to two rows and the help sentence takes three lines; the inspector sheet covers the text being edited. Hierarchy: words are spaced like buttons. On develop the phone text view is the Edit stage's Script surface: icon buttons (Find in transcript, Show cut text, Follow the playhead) and no help sentence, and the words run inline as text. While the phone Inspector sheet is open, the Script scrolls the selected word or range above the sheet. The sheet covers the text only once it reaches the top of the Script body; lowering it uncovers the text again.
- **Fate:** replace with Edit stage, text surface.
- **Spec:** same header, sub-bar and player. Script pane full width, text 17/28, speaker shown as a 20 px avatar + name above each turn. Tap a word: caret + seek. The action dock then offers Select first, ahead of the playhead verbs; it selects that word, as a long-press does. Select goes away when the caret moves by keyboard, something is selected or the Script closes, and a link that cannot select never shows it. On touch, a tap that lands on no word and no control takes the nearest word within 0.75 rem across and 1 rem up or down, nearest line first, and takes nothing when a cut, a suggestion or a turn's speaker row is nearer; a tap on a word always takes that word, and mouse and pen hit exactly. Long-press a word: selects it with Selection handles; drag handles to extend. Double-tap: Fix text. Action dock: Hear, Cut, Fix, Comment, More. The text auto-scrolls so the selection stays visible above the dock. Find opens from the eye/search in the sub-bar right.
- **Story to build:** `Edit/PhoneEdit` stories `Text`, `TextSelected`, `TextFixing`, `TextWithCuts`, `TextFind`.

### SCR-PHONE-MORE and SCR-PHONE-MORE-PANEL · More hub

- **Today:** SCR-PHONE-MORE--phone-light.png, SCR-PHONE-MORE-PANEL--phone-light.png. Purpose: catch-all of panels, buttons, nine checkboxes and Gestures. Interaction cost: two taps plus "← More" back to reach anything.
- **Fate:** remove.

| More item | New home |
|---|---|
| Command search | Header magnifier |
| Mix | Edit sub-bar mixer icon |
| Comments | Review stage |
| History | Long-press Undo in the header |
| Impact | Review stage summary |
| Tighten | Review stage (suggestions) and Prepare (run detection) |
| Pipeline | Prepare stage |
| Import audio, New track | Prepare; "+" under the track column in Edit |
| Layers | Eye popover in the Edit sub-bar |
| Add chapter at playhead | Playhead verbs in the action dock |
| Gestures | Coach tips; palette Gestures group |
| Home-screen hint | Project menu, once, on iOS Safari |
| People | Header avatars |

- **Story to build:** none.

### Interactions

Each interaction uses the object selection model above. Every edit is one undo step and posts a toast with Undo.

### INT-PLAY · Play, pause, stop, seek

- **Today:** SCR-SHELL-DESKTOP shots. Hierarchy: Stop is as big as Play. Consistency: phone uses ±15 s, desktop has none.
- **Fate:** restyle.
- **Spec:** Space play/pause (any focus except text fields, the Fix text field and a toast message that scrolls, and while that has focus, Space, ↑ ↓, Page Up/Down and Home/End scroll it instead); K pauses and returns to the play start; J/L shuttle; click ruler or word seeks; ← → 1 s (Shift 5 s); Home/End. Playback always follows the playhead in the timeline and the Script while Follow is on.
- **Story to build:** `Shell/PlayerBar` (states).

### INT-AUDITION · Audition mode

- **Today:** CMP-TRANSPORT shots. Language: "Full mix / Edited stems / Original".
- **Fate:** replace with Hear original (hold O or the A/B button) and A/B on any change.
- **Spec:** hold O: hear original at the same source position; release returns. A and B on a selected suggestion or seam: hear before / after with 1.5 s pre-roll.
- **Story to build:** `Shell/PlayerBar` story `HearOriginalHeld`.

### INT-SCRUB · Scrub

- **Today:** no continuous scrub on desktop ruler drag (editor-interactions.md).
- **Fate:** new behavior.
- **Spec:** drag on ruler or the playhead triangle scrubs with audio; phone swipe scrubs under the fixed playhead. Scrub audio off when the pointer moves faster than 4× real time (silent pan).
- **Story to build:** `Edit/Ruler` story `Scrubbing`.

### INT-SELECT · Select

- **Today:** INS-CLIP, INS-CLIP-MULTI shots. Feedback: the selected clip shows a thin red outline; the inspector column then reflows the timeline.
- **Fate:** restyle.
- **Spec:** click selects one object and shows its action bar; Shift-click extends to a contiguous run (clips on one lane, words); Mod-click toggles; Esc clears; click empty space clears. Selecting never reflows layout (inspector is a floating card). Mod+A selects all clips on the targeted track. In the Script, Mod+A selects all words (the whole episode as one range).
- **Story to build:** covered by `Edit/ActionBar` stories.

### INT-MOVE · Move clip

- **Today:** INS-CLIP--desktop-light.png ("Move clip" button). Interaction cost: a form for a drag.
- **Fate:** restyle.
- **Spec:** drag the clip body; ghost on destination lane; snapping to seams, playhead, word boundaries and other clip edges within 8 px (snap lines draw only during drag); Shift locks time (lane change only); the Snap toggle turns snapping off and on, and holding Alt inverts it for the drag; Esc cancels. Touch: select first, then drag the body. Exact time via Inspect Start.
- **Story to build:** `Edit/Clip` story `Moving`.

### INT-TRIM · Trim

- **Today:** storied TrimPreview. Direct manipulation: handles invisible until hovered.
- **Fate:** restyle per CMP-CLIP.
- **Spec:** drag edge; readout chip shows delta and new time; ←/→ on a focused handle 10 ms (Shift 100 ms); trimming a dialogue clip offers snap to word boundaries (magnet), under the same Snap toggle and Alt inversion as a move. Anticipation: after trimming an edge, the action bar shows Hear (plays 2 s across the new edge) as its first verb.
- **Story to build:** `Edit/Clip` story `Trimming`.

### INT-SPLIT · Split and blade

- **Today:** CMP-TOOLRAIL shots; touch blade asks for confirmation.
- **Fate:** restyle.
- **Spec:** S or Mod+K splits at the playhead on the targeted tracks (scope chip; default all); Alt-click at the pointer splits that lane. Phone: Split here in the playhead dock. No confirm. After a split, the right-hand piece is selected (anticipating trim, move or Cut).
- **Story to build:** `Edit/ToolToggle` story `SpringBlade`; `Edit/PhoneEdit` story `WaveNothingSelected`.

### INT-DELETE and INT-RIPPLE · Delete and ripple

- **Today:** INS-CLIP shots (no visible delete), shortcuts.md.
- **Fate:** restyle under the Cut verb.
- **Spec:** Cut on words or an all-track range removes the time on all tracks (ripple, keeps speakers in sync). Cut on a range scoped to fewer tracks lifts the audio and leaves silence (time kept); the scope chip shows a gap glyph instead of the ripple glyph so the outcome is visible before you act. Cut on a clip (Backspace) removes the clip and leaves a gap; Mod+Backspace removes it and closes the gap on that track. Each posts "Cut 2.4 s · Undo".
- **Story to build:** `Edit/ActionBar` stories `RangeScopeOneTrack`, `ClipRippleHint`.

### INT-RANGE · Range select and act

- **Today:** INS-RANGE shots.
- **Fate:** restyle.
- **Spec:** drag on empty lane area (desktop) or long-press-drag (touch); range covers the lanes the drag crosses, Alt-drag limits to one lane; drag edges to adjust; Shift+←/→ moves the edge nearest the playhead by 100 ms. Anticipation: after a range Cut, the playhead parks 2 s before the new seam and Shift+Space hears the seam; Z zooms to the selection.
- **Story to build:** `Edit/Range` stories.

### INT-FADE and INT-JOIN, INT-ROLL · Fades, crossfades, joins, rolls

- **Today:** POP-JOIN--desktop-light.png, DLG-PRECISION--desktop-light.png.
- **Fate:** restyle via CMP-CLIP fade knobs and the Seam.
- **Spec:** drag a fade knob horizontally; detents at 10, 50, 200 ms; Alt fine. Drag a Seam diamond left or right to roll the seam; Alt fine; readout chip. Join type in the Seam action bar. Every change on a seam replays it once automatically if the Seam inspector is open.
- **Story to build:** `Edit/Seam`, `Edit/Clip` stories `FadeDrag`.

### INT-WORD-SELECT, INT-WORD-CUT, INT-WORD-CORRECT, INT-WORD-TIMING · Words

- **Today:** INS-WORD, POP-WORD-EDIT shots. Interaction cost: a mode switch (Select or Correct) before any word action. Language: "Mod+X cuts their audio… Ignore strikes through and mutes the selection at render, non-destructively".
- **Fate:** restyle; modes removed.
- **Spec:**
  - Select: per PNL-TRANSCRIPT grammar.
  - Cut: Backspace or the Cut verb. After a cut the caret sits at the seam and two next actions are one key away: Tab selects the next occurrence of the same words (or the next suggestion when the cut matched a suggestion kind such as a filler), so Tab, Backspace, Tab, Backspace clears every "you know"; Shift+Space hears the new seam. The toast says "Cut "you know" · 6 more · Cut all" when more occurrences exist (anticipation in one click).
  - Correct: Fix text per POP-WORD-EDIT.
  - Timing: Inspect (CMP-WORDBAR).
- **Story to build:** `Edit/ScriptPane` stories `WordsSelected`, `AfterCutNextOccurrence`, `FixTextOpen`.

### INT-WORD-IGNORE, INT-LOWCONF, INT-FINDREPLACE, INT-SPEAKER · Text utilities

- **Fate:** Ignore becomes Mute (More menu; muted words greyed with a speaker-slash glyph). Low-confidence stepping becomes the "? 3" chip and Alt+↓ / Alt+↑; Tab from a Fix text field goes to the next one. Find per CMP-FINDREPLACE. Speaker per POP-SPEAKER.
- **Story to build:** `Edit/ScriptPane` stories `LowConfidence`, `MutedWords`.

### INT-MUTE-SOLO, INT-FADER, INT-REORDER · Track controls

- **Fate:** per CMP-TRACK-HEADERS. Reorder by dragging the header (Shift+↑/↓ keyboard). Phone: drag the avatar in the Mix sheet.
- **Story to build:** `Edit/TrackHeader` stories.

### INT-ZOOM, INT-PINCH, INT-PAN · Zoom and pan

- **Today:** CMP-TRANSPORT zoom buttons, View menu.
- **Fate:** restyle via the corner cluster.
- **Spec:** = / - zoom at playhead; \ fit; Z zoom to selection; Mod+wheel or pinch zooms at the pointer/fingers; wheel scrolls lanes vertically, Shift+wheel or horizontal trackpad pans; Shift+scroll over a lane with Alt held changes waveform amplitude; vertical pinch on touch changes amplitude. Double-click the ruler fits.
- **Story to build:** `Edit/CornerControls` stories.

### INT-LAYERS and INT-LAYOUT

- **Fate:** layers per MENU-VIEW eye popover; layouts removed (T, Shift+T, divider).
- **Story to build:** covered above.

### INT-CLIPBOARD · Copy, cut, paste

- **Fate:** keep, extend to words.
- **Spec:** Mod+C copies the selection (clips, range or words as audio with transcript); Mod+X is Cut plus copy; Mod+V inserts at the playhead on the scoped tracks, ripple on all-track scope; on phone, Paste appears in the playhead dock when the clipboard holds audio. Toast "Pasted 2.4 s · Undo".
- **Story to build:** `Edit/ActionBar` story `PlayheadWithPaste`.

### INT-IMPORT · Import by drop

- **Today:** SCR-SHELL-INGEST shots.
- **Fate:** restyle with NEW: Drop overlay.
- **Spec:** dragging files over the window shows a full-window overlay with two targets: "New tracks" (default, the whole overlay) and, when hovering a lane, "Add to Maya's track" (that lane highlights). Drop imports; replacing audio on a track with audio is a separate track action (Replace audio) and is undoable.
- **Story to build:** `Edit/DropOverlay` stories `NewTracks`, `OntoLane`.

### INT-CREATE, INT-TOUCH-CHOOSE, INT-INSPECT-LONGPRESS

- **Fate:** Create per MENU-CREATE. Chooser per POP-CHOOSER. Long-press on an object selects it (same as tap) and, if ambiguous, opens the chooser; long-press no longer opens the inspector directly (Inspect is a verb).
- **Story to build:** covered above.

### INT-PALETTE · Commands and shortcuts

- **Fate:** per DLG-PALETTE.

### INT-UNDO · Undo and redo

- **Today:** CMP-TOOLRAIL, phone inspector header (Undo, Redo inside the sheet).
- **Fate:** restyle.
- **Spec:** header Undo/Redo icons on every stage and device, except that a phone Editor link with a Player bar has them in the Player and an Editor link's header 20 rem wide or narrower has Redo in its menu (SCR-PHONE-TIMELINE; spec-review-deliver.md, guest review); Mod+Z / Mod+Shift+Z; two-finger tap; three-finger swipe. Long-press or right-click Undo opens the History popover (steps with plain names "Cut "you know"", time ago; click restores to that point). Every toast has Undo.
- **Story to build:** `Shell/History` stories `Popover`, `Phone`.

### INT-ENVELOPE, INT-PENDING-EDGE, INT-FOLLOW

- **Fate:** envelope per OVL-ENVELOPE; pending edges per OVL-PENDING; follow per MENU-PEOPLE.

---

## 3. Shared vocabulary proposals

Existing vocabulary used: Stage bar (spec'd here), Transport (as Player bar), Object selection model and its action bar, Suggestion, Inspector sheet, A/B audition, Person tile, Icon language.

**NEW: App header.** 48 px (44 px phone) top bar on every stage. Left: Project menu button (symbol + title) and Save indicator; Undo/Redo; center (desktop/tablet): Stage bar; right: presence avatars, Invite, Search. No other controls; a header 20 rem wide or narrower, a short frame or a phone Editor link moves the right side into one menu (SCR-PHONE-TIMELINE). Reused by every stage.

**NEW: Project menu.** Popover from the title: recent projects, Open, New, Project settings, Connect agent, Appearance, Help and feedback, Shortcuts. When the header's right side folds (App header: 20 rem wide or narrower, a short frame or a phone Editor link) the header shows a separate More menu, or the Stage menu on a phone's short frame, in place of people, Invite and Search; the Project menu stays as above.

**NEW: Player bar.** The single transport, 56 px at the bottom of every stage on every device: time and edited length with cut delta, back / Play (only filled control) / forward, Hear original (hold), solo chip, mix ring. Swipe up on phone opens the Player sheet. Reused by Edit, Review, Deliver and Prepare; Record replaces it with its own record control while live (spec-record decides).

**NEW: Player sheet.** Phone full-height listening view opened from the Player bar: big transport, whole-episode scrubber with chapters and comments, comment-at-time composer, chapter list. Replaces Listen.

**NEW: Action bar** (the concrete form of the object selection model). Desktop/tablet: a 40 px (44 px touch) pill floating 8 px above the selected object, horizontally centered on its visible part, flipping below when there is no room; never covers the selection. The short-frame track-only Tools fallback above applies when neither position has a usable band. Anatomy: optional Scope chip, verbs in fixed order (Hear, Cut, Keep, Split, Comment, Fix text, Remove), More (ellipsis), Inspect (sliders). Icons only with tooltip (name + key). Phone: the 64 px action dock above the Player bar with icon over a small label; it is also the Inspector sheet's first detent. With nothing selected, it shows playhead verbs (phone always; desktop on Create here). Reused in Edit, Review (suggestion verbs), Deliver (social clips).

**NEW: Scope chip.** Leftmost element of the action bar for ranges, words and Split: stacked track-color dots for affected tracks ("All" when all) and a glyph for the outcome (ripple arrows = time closes; gap bracket = time kept). Click opens track toggles. Replaces lane checkboxes and ripple modifiers.

**NEW: Scrub field.** Numeric value with unit in Plex Mono. Drag horizontally to change (1 px = 1 unit step; Shift ×10; Alt ×0.1), click to type, ↑/↓ step, Enter commits, Esc reverts. Live preview on the canvas; one undo step per gesture. Optional track (shows allowed range) and level variant (bar). Used in every Inspector sheet, the track level bar, the Mix sheet, the eye popover, Deliver loudness target.

**NEW: Seam.** The one object for a boundary between two pieces of audio: a split, a join, an applied cut. Timeline: 6 px diamond on the lane's top edge (filled = cut, hollow = split). Script: inline pill with scissors + removed length. Verbs: Hear across, Keep (cuts only), join type, Comment, Inspect (offset, join length, A/B). Replaces join markers, edit boundary marks, edit marker glyphs, applied ticks and the Precision dialog.

**NEW: Automatic mute target.** Distinct from `Seam`, each individually restorable automatic mute (`ready` or `blocked`) renders on its affected timeline track using the speaker-slash (`volume-x`) visual language and selects `appliedMute` without altering cut/split seams. Verbs: Hear, Keep, Inspect (title, track, timeline/source span, applied time, reason/origin, and **Restore** gated to editor roles and unblocked records; blocked records explain why without destructive approximation). Non-restorable / history-only mutes stay non-interactive ticks.

**NEW: Script pane.** The transcript as a document: speaker margin, 68-character measure, no modes, one selection grammar shared with the timeline. Reused read-only in Review (context around a suggestion) and in Deliver (captions preview).

**NEW: Edit surface switch.** Phone-only 2-segment icon control (waveform / text lines) at the top of Edit. Remembers the last choice; selection carries across.

**NEW: Overview strip.** 16 px whole-episode miniature with playhead, viewport rectangle (drag to pan), selection band, and ticks for suggestions (suggestion token), comments and find matches. Shown on phone and in Script focus; reused in Review as its progress map.

**NEW: Marker lane.** One 24 px lane for chapters (flag), comments (bubble pin), social clips (bracket span). Replaces three unlabeled rows.

**NEW: Corner zoom cluster.** Floating pill at the timeline's bottom-right: Fit, zoom out, zoom in, eye. Snap lives in the track-header corner cell.

**NEW: Readout chip.** 22 px chip above the pointer during any drag: delta and resulting value. Used for trim, fade, move, roll, envelope, level, marker drag.

**NEW: Selection handles.** iOS-style caret handles at both ends of a text selection, draggable by word. Used in the Script pane and Review text.

**NEW: Drop overlay.** Full-window overlay while dragging files: "New tracks" or "Add to <name>'s track". Reused in Prepare.

**NEW: Invite popover.** Role segmented (listen, comment, edit) + Copy link + who has it. Same component as the Deliver Listen link bench's Link row.

**NEW: Coach tip.** One-line hint anchored to an element, shown once at the first moment it is needed, dismissed by any action. Replaces permanent help text and the Gestures dialog.

**NEW verb: Remove (trash).** Deletes a non-audio object (marker, comment, track, envelope point). Keeps "Cut" reserved for removing audio. Proposed addition to the shared verb list.

**Icon language proposals (coordinate with all specs):** Cut = scissors; Split = blade (vertical blade glyph), so the Blade tool and Split verb share it; Keep = restore arrow; Hear = speaker-wave; Comment = speech bubble; Fix text = text cursor; Remove = trash; Mute = speaker-slash; Solo = headphones; Inspect = sliders; Hear original = A/B; Angle = camera; Mark reviewed = check-circle; Live switch = filled dot.

**Keyboard map changes** (from ux/pages/shortcuts.md): Mod+1..5 now switch stages (were layouts). Blade tool moves from C to B (hold for spring-loaded). C becomes Comment. / opens Commands and shortcuts (? kept). Shift+Space hears the selection. X is Keep. Enter applies a selected suggestion. Tab after a cut selects the next occurrence. I opens Inspect. T toggles the Script pane; Shift+T Script focus. Z zooms to selection. J/L shuttle. O holds hear-original. Shift+M adds a chapter at the playhead. Mod+K stays Split at playhead; K stays pause.
Video projects only (Edit or the Video studio, with a Program shown; never on phone or while typing): 1–9 switch to that camera, matched by key position so AZERTY and the number pad work; W the wide; G a grid (again cycles 2-up, 3-up, 4-up); Alt+1–9 held previews a camera without switching. Esc ends a live switch, then ends review, before it clears the selection or closes the Video studio. While reviewing: ← / → step switches, Enter marks reviewed. 1–9 follow the camera order and cannot be remapped. On audio-only projects these keys do nothing.

---

## 4. Open product questions for Caleb

1. **Cut scope for text.** Should cutting words always remove that time from every track (keeps everyone in sync), with one-track cuts leaving silence? Recommended default: yes.
2. **Suggestions inside Edit.** Show suggestions inline in Edit (hatched, decidable in place) as well as in Review? Recommended default: yes, so Edit never hides pending work; Review stays the fast queue.
3. **Transport at the bottom on desktop.** One Player bar at the bottom on every device (matches phone, Descript, music apps) rather than a top transport like Logic. Recommended default: bottom.
4. **Audition modes.** Drop the "Full mix / Edited stems / Original" switch for hold-to-hear-original, with "edited stems" in the player's long-press menu? Recommended default: yes.
5. **Phone tab bar with five stages.** Keep all five (Prepare included) on phone for one model across devices? Recommended default: yes; Prepare on phone mostly shows job progress and import.
6. **Key changes.** Move Blade from C to B and make C Comment; Mod+1..5 for stages. Recommended default: yes (breaks muscle memory for current testers only).
7. **Typing over words.** Typing on a selection corrects transcript text only and never synthesizes audio. Recommended default: yes; no voice regeneration.
8. **Drag words to reorder audio.** Not in this round. Recommended default: defer.
9. **Recordings in Edit.** "+" under the tracks offers "Record a take", which opens Record set to add a new session to this project (initial vs later sessions is spec-record's call). Recommended default: yes.
