> **Reconciled by design-system.md** (that file wins where they differ). Terms changed here:
> - Stage order: Record, Prepare, Edit, Review, Deliver. Header layout follows spec-edit: Undo and Redo on the left, the Project menu instead of "more", 32 px tabs, 24 px avatars. Clicking the title opens the menu, whose first row renames.
> - Stage icons: Prepare is `wand-sparkles` (not sliders), Edit is waveform with cursor (not scissors), Deliver is `send` (not the export arrow). Import is `file-plus`.
> - Mini player and Player card became **Player** (56 px bar, expanded form). Review context strip became **Overview strip** (32 px).
> - Job row, Check row, Model need row and the Readiness list became **Status row** and Status list. Status cover became **Cover**. History sheet, Models, Help and Connect agent sheets became **Sheet** instances. Source tile became **Start tile**. Comment row became **Queue row**. Following, version and stage chips became **Status pill**.
> - Keys: J/K/L are transport everywhere. Review moves with ↓/↑ or Tab, and Later is ↓ (not L). Reply is C (not R). ⌘⇧C is dropped. ⌘N and ⌘R on Home became Mod+I and R. ⌘O and ⌘⇧O became Mod+O. ? opens Commands and shortcuts. ⌘E stays as Mod+E.
> - Icons: the listen role is `ear` (not eye). Editor role and "Open in Edit" use the Edit stage icon (not pencil). Producer is `ear` (not headphones). "Find more" is `wand-sparkles`. Keep stays `shield-check`.
> - Swipe left on a comment row no longer resolves: swipe right is the primary (Resolve), and left is Keep or Remove. The phone Review buttons are one 64 px dock row (Keep, A/B, verb).
> - Clip ideas use Approve (`check`), not Keep. Dismissing one is Remove.
> - Stop sharing is an undo toast (10 s), not an inline confirm.
> - Loudness lives in Deliver only. Vocabulary lives in Prepare only. Home's Help and "more" buttons fold into the app menu.
> - Invites: one Invite sheet from the header on every stage, with Deliver carrying the Listen link as its own output. Guest header is the 48 px App header. Guest Editor gets Edit, Review and Deliver.
> - Deliver is a list of outputs with one open output (SCR-DELIVER). "Outbox" is a design name only and never appears in UI copy.
> - Toast lasts 6 s, or 10 s for session-level undo. Loading shows "Still loading…" at 4 s (not 8).
> - Storybook titles: `System/*` and `Stages/<Stage>/*`.

# Spec: Home, Prepare, Review and Deliver

Area worker spec for the Direction C "Stages" redesign. Scope: Home and onboarding, the Prepare stage, the Review stage (host and guest), and the Deliver stage, desktop and phone. Record and Edit are specced by other workers. Where this spec touches them it names the shared element and the hand-off, not their layout.

Inputs read: SPEC-BRIEF.md, rubric.md, inventory.md, the Direction C section of ui-directions.html, the 10-22 audit (desktop, narrow, phone, real-recording findings), shots for every item below (light theme, desktop 1440x900 and phone 390x844, viewed as side-by-side contact sheets), and repo docs (`docs/ui-philosophy.md`, `docs/pipeline.md`, `docs/share-tokens.md`, `docs/social-clips.md`, `ux/pages/guest-journeys.md`, `inspector/TranscriptRefineRecovery.tsx`, `layout/exportSettings.ts`, `ingest/ingestFiles.ts`).

Sizes assume the 4 px spacing grid, IBM Plex Sans 15/20 body, 13/16 meta, 20/24 card titles, 28/32 page titles. "Primary button" means the filled accent button, the one per context. Phone means < 768 px, tablet 768 to 1180, desktop > 1180 (the existing breakpoints).

---

## 1. Area summary

### What this area is for

ShareCut's story in Direction C is "the app suggests, you decide, then you publish." This area owns three of those beats plus the front door.

- **Home** is the first impression and the project switcher. It answers "what was I working on?" and "start something new" in one screen, and it absorbs the setup wizard so a new user never sees a model list before their first project.
- **Prepare** turns raw audio into an editable episode: sources, speakers, transcript, cleanup. It runs by itself after import. The user's job here is to watch it finish, name speakers, and add names and terms the transcriber should know. Today's Pipeline tab (24 steps, gates, raw ids) collapses into a five-row progress list with an "Advanced" door.
- **Review** is one queue of everything that needs a human decision: suggested cuts, comments, and checks (unsure words, transcript gate, sync conflicts). The user works it one item at a time with before/after listening, keyboard or thumb. Guests land in a reduced Review.
- **Deliver** replaces the Export, Bounce and Share dialogs with a list of outputs and one open output: a readiness header, the Episode file, Chapters, a listen link, show notes and feed, and clips.

### The stage frame (shared with Record and Edit)

- **Desktop and tablet:** a 48 px Stage bar at the top. Left: project name (truncates last, never before the stage tabs), Save state dot. Center: five stage tabs, icon + word, each 40 px tall: Prepare (sliders icon), Record (filled circle), Edit (scissors over waveform), Review (inbox-check), Deliver (arrow out of tray). Right: presence avatars (Person tiles at 28 px), Undo/Redo, a "more" button (three dots) for project-level items (Connect agent, Models, Help, Project settings, Close project). Tabs carry badges: Prepare shows a 12 px progress ring while processing and an amber dot when something needs the user; Review shows the count of undecided items; Deliver shows a check once a current export exists and an amber dot if the export is older than the latest edit.
- **Phone:** the same five stages become the bottom tab bar (56 px + safe area), replacing Listen / Timeline / Text / More; a short frame folds it into the header's Stage menu (spec-edit.md, SCR-PHONE-TIMELINE). The Player (56 px bar, design-system 4.1) sits directly above the tab bar (at the bottom of a short frame, which has none) in every stage except Record. Proposal for the Edit worker to confirm; this spec assumes it.
- **Free switching.** Every stage is reachable at every moment, by click, ⌘1 to ⌘5, or a phone tab tap. Nothing locks: Review with zero suggestions shows its empty state, Deliver with open items still exports. Switching keeps the playhead, the selection and the transport state. The selected object travels: a suggestion selected in Review is still selected in Edit.
- **Anticipation across stages.** Each stage except Edit and Deliver ends with a **Stage hand-off button** (NEW, see section 3) at the bottom right of its content (desktop) or above the mini player (phone): "Review 14 suggestions", "Deliver", "Back to Review (2 new comments)". It names the next stage and why, and it is the one secondary-weight accent button on the page when the stage's own work is done.

### How users enter and leave

- Enter Home: launch with no project, ⌘⇧O from anywhere, or the project name menu > "All projects".
- Home to a project: a click on a Project card opens the stage that project needs next (Prepare while processing, Review if anything is undecided, otherwise Edit). New project by import opens Prepare. New project by recording opens Record.
- Guests enter at `/r/<token>` straight into Review (Viewer, Commenter) or Review plus Edit (Editor). They never see Home, Prepare or Record. Editor links also see Deliver.
- Leave: project name > All projects, or close the window. Nothing to save; the Save state dot already says so.

### Icon language used in this area

One icon per verb, everywhere (principle 10, 11). Labels stay as accessible names and as the visible word on primary buttons; nothing depends on reading them.

| Verb / object | Icon | Where it appears in this area |
|---|---|---|
| Cut (accept a cut) | scissors | Decision card primary, queue group bulk, Edit action bar |
| Keep (reject a cut, keep audio) | shield over a waveform | Decision card secondary, action bar |
| Shorten (pause) | two arrows pointing inward | Decision card primary for pause suggestions |
| Lower (sound) | speaker with minus | Decision card primary for sound suggestions |
| Later (move on undecided) | chevron down | Decision card, J key |
| Hear before / Hear after | "A" and "B" in rounded squares inside one segmented control | A/B audition everywhere |
| Comment | speech bubble | queue, mini player, action bar |
| Resolve | speech bubble with check | Decision card for comments |
| Fix text | text cursor | unsure-word check, transcript |
| Split speakers | one waveform forking into two | Prepare source card |
| Import / add audio | arrow into tray | Home, Prepare |
| Record | filled circle (accent) | Home, Prepare, stage bar |
| Export / download a file | arrow out of tray, down | Deliver, Bounce replacement |
| Link / share | two chain links | Deliver, Review header |
| Get (download a model) | cloud with down arrow | Model need row |
| Check status | filled check (done), amber triangle (needs you), hollow circle (not yet), red octagon (failed) | Check rows, job rows |
| Role: Viewer / Commenter / Editor | `ear` / `message-square` / the Edit stage icon | Role chip |

---

## 2. Items

### Home and onboarding

### SCR-HOME · Home

- **Today:** `SCR-HOME--desktop-light.png`, `SCR-HOME--phone-light.png`.
  - Purpose: no recent projects, so a returning host retypes paths or hunts in Finder. The most frequent action (reopen yesterday's episode) has no surface at all.
  - Hierarchy: five same-weight outlined buttons in a column; "Models · setup incomplete" and "Connect agent…" compete with "New project…" for the first screen. Squint test fails; Direction C critique calls it "a placeholder".
  - Anticipation: "New" doesn't say how the episode will start (file or recording), which is the user's real first decision.
  - Reach: phone puts all five buttons in the top half, nothing in the thumb zone.
- **Fate:** replace with NEW Home (recent projects + two Source tiles + folded setup).
- **Spec:**
  - Layout desktop (1280+): content column max 1040 px, centered, 48 px top padding. Row 1 (64 px): the ShareCut wordmark with a chevron is the app menu button (rows Settings, Connect agent, Help); there is no Help button and no more button. Row 2: two **Source tiles** side by side, each 50% width, 160 px tall: "Import audio" (arrow-into-tray icon 32 px, line "Drop files or choose", accepts drop anywhere on the window) and "Record" (accent filled circle 32 px, line "Invite guests and record"). Row 3: "Recent" heading 13/16 caps-free meta, then a grid of **Project cards**, 3 per row at 1280, 4 at 1920, 16 px gaps. An "Open other…" text button at the end of the Recent heading row opens the OS picker.
  - Project card (240 x 152): a static overview waveform of the episode (the whole timeline in one 48 px strip, track colors), project name 15/20 semibold (2 lines max), meta line "52:10 · edited 2 h ago", and a stage status chip: "Processing 40%", "Review 6", "Edited", "Delivered 24 Oct". Click opens the project at the stage its chip names. Right-click / long-press: Open, Reveal in folder, Duplicate, Remove from list (not delete).
  - The one primary action: when Recent is empty, Import audio is the primary (filled tile). When projects exist, the first Project card (most recent) gets a 2 px accent focus ring on load and Enter opens it, so "continue where I left off" is one key.
  - Anticipated next action: reopening the last project (Enter, or the top-left card under the cursor's natural landing). After that: the stage chip tells them what's waiting.
  - Direct manipulation: drop audio files anywhere on Home creates a project named after the first file (or "Episode, 25 Oct" for several) in the default folder `~/ShareCut/<name>` and opens Prepare with import already running. No form.
  - Keyboard: Enter opens focused card, arrows move between cards, Mod+I = Import (OS file picker), R = Record, Mod+O = Open other, ? = Commands and shortcuts (its Help group).
  - Phone: single column, 16 px gutters. Top: wordmark (24 px) and Help. Recent list as 72 px rows (waveform thumbnail 64 x 40 left, name, meta, stage chip right). The two Source tiles move to the bottom thumb zone as a fixed 2-up bar (each 72 px tall, full width halves) above the safe area. Swipe a row left reveals "Remove from list".
  - States: empty (no projects) shows the Source tiles at 220 px tall in the center and a one-line "Your episodes will appear here."; setup needed shows the Setup card (see SCR-SETUP) between the Source tiles and Recent; loading shows card skeletons (static grey blocks, no shimmer) after 300 ms; a missing project folder shows its card dimmed with "Folder moved" and a "Find…" button.
  - Copy: tiles "Import audio" / "Record"; empty line "Your episodes will appear here."
- **Shared elements used:** Source tile (NEW), Project card (NEW), Save state dot, Icon language, Check row (NEW) for setup.
- **Story to build:** `Stages/Home/Home` stories: `Empty`, `WithRecents`, `SetupNeeded`, `SetupDownloading`, `FolderMoved`, `DropHover`, `Phone`, `PhoneEmpty`.

### SCR-HOME-NEW · New project form

- **Today:** `SCR-HOME-NEW--desktop-light.png`, `SCR-HOME-NEW--phone-light.png`.
  - Interaction cost: typing an absolute folder path with no picker (real-recording F07); on a phone the path is on another computer.
  - Hierarchy: Create looks disabled (faded accent) until a path exists, with no hint why.
  - Language: "Workspace directory" is developer wording.
- **Fate:** remove. Projects are created implicitly by Import or Record (defaults: name from first file or date, folder `~/ShareCut/<name>`, de-duplicated with " 2").
- **Spec:** the project name is renamed in place by clicking it in the Stage bar (inline text field, Enter commits, Esc cancels). The folder is changed in Project settings > "Saved in" with a "Move…" button (OS picker). No create form exists anywhere. On a phone, Import uploads the bytes (the existing upload path in `ingestFiles.ts`) into the default folder on the host computer.
- **Shared elements used:** Source tile, inline rename field.
- **Story to build:** none (removed). `Stages/Frame/StageBar` story `RenameProject` covers the rename.

### SCR-HOME-OPEN · Open project form

- **Today:** `SCR-HOME-OPEN--desktop-light.png`, `SCR-HOME-OPEN--phone-light.png`. The user must know a file is called `episode.sharecut`; three equal buttons; Cancel wraps on phone.
- **Fate:** replace with "Open other…" (OS folder picker that accepts the project folder or the json) plus Project cards.
- **Spec:** "Open other…" opens the OS picker in folder mode; choosing a folder that contains `episode.sharecut` opens it. When no OS picker exists (plain browser), a popover anchored to the button holds one path field (placeholder "Folder of the episode") and an Open button; Enter submits. Errors appear under the field (see SCR-HOME-ERROR).
- **Shared elements used:** popover, inline error.
- **Story to build:** `Stages/Home/OpenOther` stories `Picker`, `PathFallback`, `PathError`.

### SCR-HOME-ERROR · Home error

- **Today:** `SCR-HOME-ERROR--desktop-light.png`, `SCR-HOME-ERROR--phone-light.png`. Error appears above the form, far from the field, in internal phrasing "expected episode.sharecut, got 'bad.project.json'".
- **Fate:** restyle into inline field errors.
- **Spec:** error text 13/16 in the danger color directly under the path field, with a fix: "That folder has no ShareCut episode. Choose the folder that holds episode.sharecut." Opening a project another window already has open: "This episode is open in another window. Switch to it" (button).
- **Shared elements used:** inline error.
- **Story to build:** covered by `Stages/Home/OpenOther` `PathError`, `AlreadyOpen`.

### SCR-SETUP · Setup wizard (+ CHECKING, DOWNLOAD, LOADERROR)

- **Today:** `SCR-SETUP--*`, `SCR-SETUP-CHECKING--*`, `SCR-SETUP-DOWNLOAD--*`, `SCR-SETUP-LOADERROR--*`.
  - Purpose: a new user's first screen is a list of model names (wav2vec2, ECAPA, ONNX) before they have any reason to care.
  - Interaction cost: Continue is 2.6 screens down at 320 px (narrow F08); no cancel for a 1.6 GB download.
  - Language: "Audio tools: ready", "wav2vec2 base (ONNX, English)", load error reads "boom".
  - Defaults: the word aligner is off by default, yet the cut-safety bar depends on it (desktop F07).
- **Fate:** merge into SCR-HOME as the Setup card plus a background Job row. The full model list moves to DLG-MODELS.
- **Spec:**
  - Setup card on Home (only when required models are missing): full content width, 120 px tall, sits between the Source tiles and Recent. Left: an icon (cloud with down arrow) 32 px. Text: "Get ShareCut ready" 20/24, line "Transcription and cut-finding run on this computer. One download, about 2 GB." Right: an outlined neutral button "Get ready" (Import audio stays the one filled action on first run) and a text button "Choose…" (opens DLG-MODELS).
  - Defaults bundle: speech model (recommended size), noise reduction, word aligner, speaker model. The aligner is in the default bundle (see open question 2).
  - Downloading: the card turns into a Job row: one progress bar for the bundle, "1.1 of 2.0 GB · about 3 min", a cancel icon (x, 40 px) at the right. The user can import or record while it runs; Prepare queues transcription until the model lands and says so on its job row.
  - Checking: nothing renders for the first 300 ms; after that the card shows a static skeleton. No "Checking installed tools…" box.
  - Load error: the card reads "Couldn't check what's installed." with "Try again". Never shows raw error text; the raw message goes into the Help diagnostics bundle.
  - Phone: the card is full width, 16 px gutters, button full width under the text (48 px tall), in reach above the Source tiles.
  - Skip: there is no Skip button. Doing anything else is skipping; the card stays until models exist or the user dismisses it via its more menu ("Not now", returns next launch).
- **Shared elements used:** Job row (NEW), Model need row (NEW) inside DLG-MODELS, Check row.
- **Story to build:** `Stages/Home/SetupCard` stories `Needed`, `Downloading`, `Failed`, `CheckError`, `Phone`.

### BAN-HOME-SCREEN-HINT · Add to Home Screen hint

- **Today:** `BAN-HOME-SCREEN-HINT--phone-light.png`. A text banner above the transport inside the More hub, permanent until dismissed, competes with the editor chrome.
- **Fate:** move to Home as a one-time card.
- **Spec:** iOS Safari, not standalone, second visit or later: a 96 px card at the top of Home's Recent list with the iOS share glyph drawn inline and "Add to Home Screen for full screen." plus a close icon (44 px). Dismiss stores per device. Never shown inside a project.
- **Shared elements used:** dismissible card (same container as the Setup card).
- **Story to build:** `Stages/Home/Home` story `PhoneInstallHint`.

### DLG-MODELS · Models

- **Today:** `DLG-MODELS--desktop-light.png`, `DLG-MODELS--phone-light.png`. Each row repeats Required/size/status/description in four lines; native select for Whisper size; a long scroll in a modal.
- **Fate:** restyle as a sheet ("Models" in Settings) built from Model need rows.
- **Spec:** right side sheet 420 px (desktop), full-height sheet (phone, large detent). One row per capability, worded by what it does: "Transcription", "Word timing", "Speaker split", "Noise reduction". Row anatomy (64 px): icon, capability name 15/20, size and state in meta ("Installed · 1.6 GB", "Not installed · 360 MB"), a trailing control: Get (cloud icon + word) or a progress ring with cancel, or a more menu (Update, Remove). Transcription has a "Size" segmented control under it: Fast (75 MB) / Balanced (500 MB) / Best (1.6 GB), default Best on desktop. No Apply button.
- **Shared elements used:** Model need row (NEW), Job row, segmented control.
- **Story to build:** `Stages/Settings/ModelsSheet` stories `FreshInstall`, `Mixed`, `Downloading`, `Failed`, `Phone`.

### DLG-MODEL-GATE · Download model? (+ DOWNLOADING) and DLG-WHISPER · Download Whisper model?

- **Today:** `DLG-MODEL-GATE--*`, `DLG-MODEL-GATE-DOWNLOADING--*`, `DLG-WHISPER--*`. A modal interrupts the run; "Use without downloading" does nothing (narrow F07, real-recording F04); the Pipeline panel tells the user to run `podcast bootstrap` in a terminal (narrow F02).
- **Fate:** replace with the Model need row shown in place, inside the job that needs it.
- **Spec:** when a step needs a missing model, its Job row in Prepare (or the export Status row in the Deliver foot) shows the Model need row inline: "Needs the transcription model · 1.6 GB" and a Get button. Pressing Get downloads and the step resumes by itself when it lands. Steps that don't need the model keep running. No modal, no "use without". Choosing a model size in Prepare's advanced sheet never opens a dialog; the size row just shows "Not installed" with Get.
- **Shared elements used:** Model need row, Job row.
- **Story to build:** `Stages/Prepare/ReadyList` stories `NeedsModel`, `ModelDownloading`; `Stages/Deliver/EpisodeFile` `NeedsModel`.

### DLG-HELP · Help

- **Today:** `DLG-HELP--desktop-light.png`, `DLG-HELP--phone-light.png`. One dialog with a paragraph, a link and a "Create diagnostics bundle" primary; Help means only "report a bug".
- **Fate:** restyle as a Help sheet with three rows.
- **Spec:** popover (desktop, anchored to the app menu button, 320 px) or medium sheet (phone). Rows (56 px each, icon + label + chevron): "Commands and shortcuts" (opens DLG-PALETTE), "Report a problem" (pushes a step inside the same sheet), "Guides" (opens docs site). Report a problem step: a description field (3 lines), a line "Includes logs and settings. No audio, transcripts or project files.", a "Preview what's included" disclosure, and the primary "Send report". After send: "Sent. Reference R-2481" with Copy. Offline: "Saved on this computer. It sends when you're online."
- **Shared elements used:** sheet, Job row (while bundling).
- **Story to build:** `Stages/Settings/HelpSheet` stories `Menu`, `ReportEmpty`, `ReportPreview`, `Sending`, `Sent`, `Queued`, `Failed`, `Phone`.

### DLG-MCP · Connect agent

- **Today:** `DLG-MCP--desktop-light.png`, `DLG-MCP--phone-light.png`. A paragraph comparing it to "Figma desktop MCP", a URL field and a JSON snippet with two copy buttons of different weight.
- **Fate:** restyle as a sheet with one copy action.
- **Spec:** medium sheet. A segmented control picks the client: Claude / Cursor / Other. Below, one read-only block shows exactly what to paste for that client (URL for Claude, JSON for Cursor, URL for Other) with one primary "Copy". Under it a status line driven by presence: "Not connected yet" (hollow circle) turns to "Connected: Claude" (filled check) when an agent joins; the agent then appears as a Person tile in the Stage bar. No project open: "Open an episode first. The agent works on the open episode." with the Recent list link.
- **Shared elements used:** Person tile, segmented control, Check row status glyphs.
- **Story to build:** `Stages/Settings/ConnectAgent` stories `Claude`, `Cursor`, `Connected`, `NoEpisode`, `Phone`.

### SCR-LOADING · Loading cover

- **Today:** `SCR-LOADING--desktop-light.png`, `SCR-LOADING--phone-light.png`. Centered "Loading project…" text on a blank page.
- **Fate:** replace with the destination's skeleton.
- **Spec:** nothing for 300 ms; then the Stage bar renders for real (name known from the URL or Home card) and the stage body shows static grey placeholders in its real layout. After 4 s add one line under the body: "Still loading…" with a Retry button. No spinner.
- **Shared elements used:** Stage bar, Status cover (for the 4 s loading hint).
- **Story to build:** `Stages/Frame/Loading` stories `Prepare`, `Review`, `Slow`.

### SCR-ERROR · Error cover, SCR-COVER · Cover, SCR-RECOVERY · Project not served here

- **Today:** `SCR-ERROR--*` shows raw JSON `{"detail":"not found"}` in the browser for a bad link (the route returns API JSON, not the app); `SCR-COVER--*-story.png` is an unstyled heading and line; `SCR-RECOVERY--*` is a server page with its own style.
- **Fate:** merge all three into NEW Status cover.
- **Spec:** centered column 400 px (phone: 16 px gutters, content in the lower half so the button is in thumb reach). Wordmark symbol 32 px at top. Icon 48 px for the case (broken link, moon for host asleep, cloud with a slash for the guest's own device offline, folder for not served). Title 20/24, one sentence 15/20, one primary button, at most one text button. Cases: bad or revoked review link: "This link doesn't open anything" / "Ask the person who sent it for a new link." / no button for guests. Host offline: "The host's computer is asleep" / "This page tries again every 30 seconds." / "Try now". Guest's own device offline: "You're offline" / "This page opens the episode by itself when your connection is back." / "Try now". Project not served: "This episode isn't open on this computer" / primary "Open <name>" / text "All projects". The server must serve the app (HTML) for `/r/*` and `/rec/*` so these never show JSON.
- **Shared elements used:** Status cover (NEW).
- **Story to build:** `Stages/Frame/StatusCover` stories `BadLink`, `HostAsleep`, `NotServed`, `Phone`.

### DLG-ASK-TEXT · Open project path prompt

- **Today:** `DLG-ASK-TEXT--*`. A modal asking for a json path, "No native file picker here".
- **Fate:** merge into SCR-HOME-OPEN (path popover).
- **Spec:** see SCR-HOME-OPEN. The in-project "Open project" menu item goes to Home.
- **Shared elements used:** popover.
- **Story to build:** covered by `Stages/Home/OpenOther`.

---

### Prepare stage

### SCR-PREPARE (new) · Prepare stage

- **Today:** Prepare does not exist. Its parts are spread over SCR-SHELL-INGEST, PNL-PIPELINE, CMP-VOCAB, DLG-SPLIT and the Track inspector. Shots: `SCR-SHELL-INGEST--*`, `PNL-PIPELINE--*`, `DLG-SPLIT--*`.
  - Anticipation: after import there is no "Transcribe" action (desktop F08); the user must find Pipeline, pick "Batch (waive align + refine)", and press Run.
  - Hierarchy: setup settings (vocabulary) sit in the editor's bottom dock, next to Transcript and Comments.
  - Language: step ids (`transcribe_tracks`), "waive align + refine", "gate", "deps".
- **Fate:** replace with NEW Prepare stage.
- **Spec:**
  - Layout desktop: three columns inside the stage frame, 24 px gutters. Left (360 px) **Sources**: one Source card per file, grouped by recording session ("Session 1 · 25 Oct", "Session 2 · 2 Nov"), and an "Add audio" Source tile (80 px) plus "Record another session" Source tile at the bottom. Center (flex) **Getting ready**: the Ready list (see "Import and transcription flow"). Right (320 px) **Help the transcriber**: vocabulary chips (CMP-VOCAB) and **Cleanup**: "How tight" segmented Light / Medium / Tight (default Medium) and "Loudness" segmented Podcast −16 / Broadcast −23 / Streaming −14 (default Podcast). At the bottom right of the center column, the Stage hand-off button.
  - Primary action: "Prepare audio" is the one filled primary while nothing has run. The hand-off button stays secondary until processing finishes, then it becomes the primary: "Review 14 suggestions" (or "Edit" when there are none).
  - Anticipated next: name the speakers while transcription runs (Source cards have the name field focused-ready, Tab moves between them), then go to Review.
  - Direct manipulation: drop files on the Sources column to add; drag Source cards between sessions is not allowed (sessions are recordings); drag to reorder tracks within a session.
  - Keyboard: ⌘I add audio, Tab through speaker names, ⌘Enter takes the hand-off.
  - Phone: one column in this order: Ready list (collapsed to a 72 px summary row "Getting ready · Transcribing 2 of 3" that expands), Sources, Help the transcriber, Cleanup. Hand-off button fixed above the mini player when ready. Add audio and Record as a 2-up bar at the top of Sources.
  - States: empty (new project): the center shows two large Source tiles (Import audio, Record) and nothing else; processing; needs you (amber dot on the tab, the row that needs input is first and expanded); done; failed step (row red with "Try again" and a "Details" disclosure that shows plain-language cause, raw log in Help bundle).
  - Copy: section titles "Sources", "Getting ready", "Help the transcriber", "Cleanup".
- **Shared elements used:** Stage bar, Stage hand-off button (NEW), Source tile (NEW), Source card (NEW), Job row (NEW), Check row (NEW), segmented control, Person tile color swatches for speakers.
- **Story to build:** `Stages/Prepare/Prepare` stories `Empty`, `Importing`, `Transcribing`, `NeedsSpeakerNames`, `NeedsModel`, `Done`, `StepFailed`, `TwoSessions`, `Phone`, `PhoneDone`.

### SCR-SHELL-INGEST · Empty session import and INT-IMPORT

- **Today:** `SCR-SHELL-INGEST--desktop-light.png`, `SCR-SHELL-INGEST--phone-light.png`. A dashed drop area plus a permanent coach paragraph ("Drop stems here. Use one file per speaker…") plus "Got it"; the phone shows a dead player with "Import audio to play" and a comment composer for an empty project.
- **Fate:** merge into SCR-PREPARE's empty state.
- **Spec:** the empty Prepare center holds the two Source tiles at 240 px tall. Hovering a drag over the window outlines the Sources column with a 2 px accent border and the line "Drop to add 3 files". After drop, each file becomes a Source card at once with its own progress (upload, then probe). One file per speaker is taught by the result, not a paragraph: a single file shows the Split prompt on its card (see DLG-SPLIT). Replacing audio on a track with media: drag a file onto that Source card; it replaces with an Undo toast, no confirm dialog. On phone, Import opens the iOS/Android file picker (multi-select).
- **Shared elements used:** Source tile, Source card, Toast with Undo.
- **Story to build:** `Stages/Prepare/Prepare` `Empty`, `DropHover`, `Importing`.

### Import and transcription flow (INT-IMPORT, new INT-PREPARE-RUN)

- **Today:** desktop F08 (no Transcribe action), real-recording F04 (run does nothing without a model), audit timings: import 3 to 5 s, transcribe + align about 118 s for 8 minutes on tiny.en, batch pipeline 236 s.
- **Fate:** replace manual "Run pipeline" with automatic processing shown in the Ready list.
- **Spec:**
  - Import starts processing at once with the defaults. The Ready list has five rows, each a Job row with a status glyph, a plain title, a one-line detail and, when running, a progress bar: 1 "Add audio" (probe), 2 "Transcribe" ("2 of 3 speakers · about 1 min left"), 3 "Line up tracks" (align), 4 "Clean and level" (noise, compression, balance; non-destructive), 5 "Find suggestions" (fillers, pauses, sounds; proposes only, never applies). Mastering is not here; Deliver owns it.
  - Each row maps to pipeline steps (1: ingest; 2: transcribe; 3: align, require_align_accept auto-accepted below `align.large_move_sec`, merge, render stems, reconcile, precorrect; 4: fill_gate_holes, clean_audio, compress, balance, assemble; 5: analyze_fillers_pauses, apply_sound_actions as proposals). The transcript-refine gate is not a row; see "Refine gate" under Review.
  - Large alignment moves (above `align.large_move_sec`) become a "needs you" Check row: "Guest track moved 4.2 s to line up. Hear it" with Hear and "Looks right" / "Undo move".
  - Adding a second session (Record or Add audio later) processes only new sources (transcript reuse by `audio_sha256` already exists) and appends their suggestions to Review with a "New" tag.
  - Edits made while processing are kept; a row that would overwrite hand-corrected words asks inline on that row (not a modal): "You fixed 12 words. Keep my fixes / Replace" with Keep as the default focused button.
  - Phone: identical rows, 56 px each.
- **Shared elements used:** Job row, Check row, Model need row, A/B audition (for the align move).
- **Story to build:** `Stages/Prepare/ReadyList` stories `Queued`, `Running`, `NeedsAlignCheck`, `NeedsModel`, `KeepMyFixes`, `Failed`, `Done`.

### PNL-PIPELINE · Pipeline panel

- **Today:** `PNL-PIPELINE--desktop-light.png`, `PNL-PIPELINE--phone-light.png`. Mode select "Batch (waive align + refine)", Analyze/Reset/Run, terminal commands with temp paths (narrow F02), results summary clipped at 320 (narrow F01), all inside a 200 px dock.
- **Fate:** merge into SCR-PREPARE: the Ready list is the default view; the full step list moves behind "Advanced" in an Inspector sheet.
- **Spec:** a text button "Advanced" (gear icon) at the end of the "Getting ready" title opens the Inspector sheet listing all steps grouped like the Ready rows, with a switch per optional step, the step's plain name ("Fill gaps from the recorder's noise gate"), and its last result line. Selecting a step shows its settings in the same sheet (DLG-STEP-PARAMS). "Run again from here" is a per-step more-menu item. No Analyze, Reset or mode select: modes become defaults (auto-accept align below the limit, refine gate handled in Review).
- **Shared elements used:** Inspector sheet, Job row, switch.
- **Story to build:** `Stages/Prepare/AdvancedSteps` stories `List`, `StepSelected`, `StepRunning`, `Phone`.

### DLG-STEP-PARAMS · Step parameters

- **Today:** `DLG-STEP-PARAMS--desktop-light.png`, `DLG-STEP-PARAMS--phone-light.png`. Phone-only modal; field help repeats defaults ("Default: true"); language as a typed code "en".
- **Fate:** merge into the Inspector sheet (same on all sizes).
- **Spec:** fields are scrub fields or segmented controls, commit on change, no Apply. Each field shows a reset dot when not default (tap resets). Language is a searchable picker with "Detect automatically" first. Help appears as a one-line hint only while the field is focused. Phone: sheet at half detent, drag to full.
- **Shared elements used:** Inspector sheet, scrub field.
- **Story to build:** `Stages/Prepare/AdvancedSteps` `StepSelected`, `PhoneStep`.

### CMP-VOCAB · Transcription vocabulary

- **Today:** seen in `PNL-PIPELINE--phone-light.png`. Two text fields with "Add term" / "Add guest name" buttons, a 400-character counter, and "Save vocabulary".
- **Fate:** restyle as one chip input in Prepare's right column.
- **Spec:** one field "Names and terms" with chips; Enter or comma adds a chip; Backspace on an empty field removes the last chip; chips show a person icon when they match a speaker name (speaker names from Source cards are added automatically and shown first, not removable here). Saves on every change. The 400-character limit appears only when within 40 characters ("38 left"). If transcription has already run, adding a term shows on the field: "Applies next time words are transcribed. Re-transcribe" (button) which reruns step 2 for all sources.
- **Shared elements used:** chip input.
- **Story to build:** `Stages/Prepare/Vocabulary` stories `Empty`, `WithChips`, `NearLimit`, `AfterTranscribe`, `Phone`.

### DLG-SPLIT · Split speakers

- **Today:** `DLG-SPLIT--desktop-light.png`, `DLG-SPLIT--phone-light.png`. Opened from the Track inspector; names typed before the split are assigned in order of first speech, so they rotate (real-recording F09); "Use selection" buttons demand a range the user can't see under the modal.
- **Fate:** replace with an inline prompt on the Source card plus name-after-hearing.
- **Spec:** a Source card that holds one file with more than one voice in its transcript (or any single-file project) shows a row inside the card: split icon, "One recording of several people?", a stepper (default 2, range 2 to 8, 44 px buttons) and "Split". During the split the card shows a Job row ("Finding voices · 1 of 1517", cancel). Result: the card becomes N Source cards, each with a "Hear" button that plays 4 s of that voice, a name field, and the voice's share of the episode ("5:11"). Names are entered after hearing, so they can't rotate. One Undo restores the single track. Wrong split: a "Merge" item in the card's more menu joins two voices.
- **Shared elements used:** Source card, Job row, A/B audition button style for Hear, Toast with Undo.
- **Story to build:** `Stages/Prepare/SplitSpeakers` stories `Prompt`, `Splitting`, `NameVoices`, `Failed`, `Phone`.

### Missing model state (audit narrow F02, F07; real-recording F04)

- **Today:** see DLG-MODEL-GATE and PNL-PIPELINE shots.
- **Fate:** replace with the Model need row in the Transcribe Job row.
- **Spec:** "Transcribe · Waiting for the transcription model" with Get (1.6 GB) inline; other rows that don't depend on it (Add audio, Clean and level) proceed. The Prepare tab shows the amber dot. When the download finishes, transcription starts by itself and the row says "Starting".
- **Shared elements used:** Model need row, Job row.
- **Story to build:** `Stages/Prepare/ReadyList` `NeedsModel`.

### No-aligner state (audit desktop F07)

- **Today:** status bar says "QC ok" while the step result says "forced alignment unavailable … (podcast bootstrap --component word-aligner)".
- **Fate:** replace with a Check row in Prepare and Review.
- **Spec:** in Prepare's Ready list, row 2 finishes with an amber glyph: "Transcribed. Word timing is approximate" and a Model need row "Get word timing · 360 MB". In Review's Checks group the same Check row appears once ("Cuts may clip word edges until word timing is installed") with Get. After install, a "Re-time words" action runs alignment only.
- **Shared elements used:** Check row, Model need row.
- **Story to build:** `Stages/Prepare/ReadyList` `ApproximateTiming`; `Stages/Review/Queue` `AlignerMissingCheck`.

---

### Review stage

### SCR-REVIEW (new) · Review stage (host)

- **Today:** Review is spread across PNL-IMPACT, PNL-TIGHTEN, PNL-COMMENTS, INS-PENDING and OVL-PENDING. Shots: `PNL-IMPACT--*`, `PNL-TIGHTEN--*`, `PNL-COMMENTS--*`, `INS-PENDING--*`.
  - Purpose: decisions are split across four places with four vocabularies ("pending edit", "tighten hit", "comment", "applied").
  - Interaction cost: approving one cut needs the timeline, an inspector and a 409 recovery (desktop F03).
  - Feedback: Apply suggested runs 65 to 79 s with no progress (real-recording F01).
- **Fate:** replace with NEW Review stage.
- **Spec:**
  - Layout desktop (1280 x 800): Stage bar 48. Left **Queue** 360 px full height. Center **Decision card** column, card max 760 px wide, centered. Bottom of the center column: a 32 px **Overview strip** above the Player (overview waveform of the whole episode with ticks for every queue item, the current one accented; click a tick to jump). No right column at 1280; at 1920 the card stays 760 and the extra width is margin.
  - Queue header (88 px): progress "6 of 14 decided · saves 7.8 s" (the seconds are the actual timeline duration change, written by the cut-total rule; the " · saves" part is left out until a cut is applied; fixing real-recording F05), a filter segmented control of icons with counts: All / Suggestions (scissors) / Comments (bubble) / Checks (triangle), and a "Find more" button (wand icon and the word) that reruns suggestion finding with the "How tight" setting.
  - Queue body: groups in this order: Checks, Comments, then suggestion groups by kind (Fillers, Pauses, Repeats, False starts, Sounds), then "Decided" (collapsed). Group header row 40 px: kind icon, name, count, seconds, and a bulk button with the verb icon ("Cut all 11"). Item rows 56 px: kind icon, quoted snippet with the struck words drawn as the Suggestion visual, time right-aligned in monospace, saved seconds under it. Unsure-word items are tagged with a dotted underline and are excluded from bulk.
  - Primary action: the Decision card's verb button (Cut / Shorten / Lower / Resolve / Looks right), Enter.
  - Anticipated next action: the next undecided item. After any decision the card advances to the next undecided item in the queue in under 100 ms, and the decided row collapses to a single line with its result glyph. A Toast with Undo shows for 6 s ("Cut 0.8 s · Undo").
  - Keyboard: J / K next / previous, Enter primary verb, X Keep, L Later, A / B hear before / after (each plays 3 s before the change through 3 s after), Space play/pause the context, E open in Edit with this item selected, C comment on this item, ⇧Enter bulk verb for the item's group. All shown in the card's footer in 13 px meta, once per session, then only on hover.
  - Phone: the Decision card fills the screen above the mini player. Top: a 48 px row "3 of 14" (tap opens the Queue as a large sheet) and filter icon. Bottom thumb zone: Keep (left, 56 px, outlined) and the verb (right, 56 px, primary; a leave suggestion shows a single Leave button and no separate Keep), a full-width A/B segmented control (48 px) above them. Gestures: swipe the card right = primary verb, left = Keep (on a leave suggestion, leaves it), up = Later; 80 px threshold with the verb icon growing under the card while dragging; release below threshold springs back. Haptic on commit where available.
  - States: empty "Nothing to decide" with the inbox-check icon 48 px and the hand-off "Deliver"; processing (Prepare still finding suggestions) shows decided items and a top Job row "Finding suggestions · 60%"; bulk running shows a Job row in the group header with a count "Cutting 11 · 4 done", the group's buttons disabled, Undo available as soon as it finishes (one step for the whole group); offline guest edits pending (see guest).
- **Shared elements used:** Review queue (NEW), Decision card (NEW), Suggestion, A/B audition, Check row, Job row, Toast with Undo, Stage hand-off button, Transport (context strip + mini player).
- **Story to build:** `Stages/Review/Review` stories `Mixed`, `Suggestion`, `Comment`, `Check`, `Empty`, `BulkRunning`, `Processing`, `Phone`, `PhoneSwipe`, `PhoneQueueSheet`.

### Decision card (the focus surface; replaces INS-PENDING in Review)

- **Today:** `INS-PENDING--desktop-light.png`, `INS-PENDING--phone-light.png`. Approve/Reject at the top, then Source fields with −100/−10/+10/+100 nudge buttons and "Apply timing", "Boundary inaudible", "Review required" as field values. The phone sheet hides the cut it describes.
- **Fate:** replace with Decision card in Review; in Edit, selecting a suggestion shows the floating action bar with the same verbs (Edit worker).
- **Spec:**
  - Anatomy, top to bottom: kind line (icon + "Filler", 13/16) and time "18:36" + speaker swatch and name; title 20/24 in plain words ("Remove “um, you know”", "Shorten a 2.9 s pause to 0.6 s", "Lower a laugh by 12 dB"); transcript excerpt 17/26, two sentences of context, with the change drawn as the Suggestion visual (struck words in the cut color, a hatched gap glyph for pauses); a 96 px waveform of ±6 s with the hatched Suggestion region and two 12 px edge handles (hit area 44 px) to adjust bounds by dragging, snapping to silence by default (hold Alt to disable); under it one plain "why" line from the suggester ("Jon restarts the sentence; nobody talks over it"); A/B audition control; action row.
  - Action row (desktop, right-aligned): Later (chevron, text button), Keep (shield, outlined), primary verb (filled, verb icon + word). A pencil icon at the far left: "Open in Edit".
  - Adjusting a handle updates the "saves" number live and switches the A/B control to B so the next play is the adjusted result.
  - Comment thread on the same moment (if any) shows below the action row, collapsed to its first line.
  - Unsure word inside the range: the word has a dotted underline and the card shows "Unsure word: is this “uncle”?" with Fix text (inline field) before the primary verb is enabled; this keeps unsure words out of blind approval (ui-philosophy §1).
- **Shared elements used:** Suggestion, A/B audition, Decision card (NEW), Object selection verbs (Cut, Keep, Comment, Hear, Fix text).
- **Story to build:** `Stages/Review/DecisionCard` stories `Filler`, `Pause`, `Sound`, `Adjusting`, `UnsureWord`, `WithComment`, `GuestSuggestion`, `Phone`.

### PNL-IMPACT · Impact (incl. refine-gate state, PNL-IMPACT-REFINE-GATE)

- **Today:** `PNL-IMPACT--*`, `PNL-IMPACT-REFINE-GATE--*`. Totals as a definition list ("Total removed 0.00 s"), Approve all / Reject all, links like "guest's cut at 0:20.0 · agent:suggest"; the refine gate shows "Transcript refinement is required before approval…" and a required Waiver reason textarea (desktop F03, narrow F04, phone F01, F03).
- **Fate:** merge into SCR-REVIEW (queue header summary and groups) and Deliver's readiness check ("Edits"). The refine gate becomes a Check row and an in-card prompt.
- **Spec (refine gate):**
  - What it is in user terms: cuts are placed by words, so someone should glance at the transcript before cut suggestions are applied.
  - When the gate is open, Checks holds a row "Check the transcript before cutting" with the count of unsure words ("3 unsure words"). Selecting it opens a Decision card that steps through the unsure words (each with Hear, Fix text, Looks right). Finishing the last word marks the transcript checked (records refine-done for the human). A text button on that card, "Mark as checked", marks it without stepping through.
  - Never a dead end: pressing a cut verb while the gate is open does not fail. The card shows one inline line above the action row: "The transcript isn't checked yet. Cut anyway?" with the primary "Cut anyway" and a text button "Check 3 words". "Cut anyway" records a waiver with the reason "Approved after listening in Review" plus the user name and applies the cut. A "Add a note" disclosure lets the user write their own reason. The prompt appears once per session; later cuts go through.
  - Bulk verbs while the gate is open show the same line in the group header.
  - Phone: the inline line sits above the two thumb buttons; no nested scroller.
- **Shared elements used:** Check row, Decision card, Review queue.
- **Story to build:** `Stages/Review/Review` stories `RefineCheck`, `CutAnywayPrompt`, `TranscriptChecked`.

### PNL-TIGHTEN · Tighten

- **Today:** `PNL-TIGHTEN--desktop-light.png`, `PNL-TIGHTEN--phone-light.png`. Search field, class chips, Track select, "Harsh cuts only", Intensity select, "Find hits", a disabled "Apply suggested actions (0)" and "0 of 0 hits". Pauses barely shorten (real-recording F06); apply-all has no progress (F01).
- **Fate:** merge. Finding runs automatically in Prepare (row 5) with "How tight" in Prepare's Cleanup; results become suggestion groups in the Review queue; "Find more" in the queue header reruns.
- **Spec:** the class filter becomes the queue's group headers; track filter becomes a speaker swatch filter in the Queue header's more menu; "Harsh cuts only" becomes a sort option "Most noticeable first". Apply suggested = each group's bulk verb with a Job row and one Undo (see SCR-REVIEW). The "Just applied" list is dropped: History lists each action in plain words, so an applied batch is one row there (Caleb, 11-05, #2650).
- **Shared elements used:** Review queue, Job row.
- **Story to build:** covered by `Stages/Review/Review` `BulkRunning` and `Stages/Review/Queue` `Groups`.

### PNL-HISTORY · History

- **Today:** `PNL-HISTORY--desktop-light.png`, `PNL-HISTORY--phone-light.png`. Undo/Redo buttons, "1 step", raw entries like "render preview" with a full timestamp.
- **Fate:** replace with NEW History sheet reachable from every stage.
- **Spec:** long-press or right-click on the Undo button in the Stage bar (phone: long-press the undo in the mini player row) opens a popover 360 px: newest at top, one row per user-visible action in plain words with the verb icon ("Cut 11 fillers · 6.2 s", "Renamed guest to Jon"), relative time, author avatar for collaborators and agents. Clicking a row previews the project at that point (Transport plays it, a banner "Viewing 14:02" with "Go back to this" and "Return to now"). System entries (render preview) are hidden. Review's queue has the "Decided" group for decision-level history.
- **Shared elements used:** popover, Person tile avatar, Icon language.
- **Story to build:** `Stages/Frame/HistorySheet` stories `Recent`, `WithCollaborators`, `Previewing`, `Phone`.

### PNL-COMMENTS · Comments panel

- **Today:** `PNL-COMMENTS--desktop-light.png`, `PNL-COMMENTS--phone-light.png`. "Commenting as Host · Change", four filter tabs, a "Toggle comment mode" button, a composer with a separate "at 0:00" chip, cards with Reply fields and Resolve buttons stacked.
- **Fate:** merge into the Review queue (Comments group) and the Decision card for comments; composing moves to the Comment verb everywhere.
- **Spec:** comments are queue items. Their Decision card shows the thread (author avatar, name, relative time, body), the anchor ("18:36 to 18:41", tap plays it), action items as checkboxes, a reply field (one line, grows to 4), and the primary "Resolve" (Enter). R focuses reply. Composing a new comment happens from the Comment verb: C key, the comment button in the mini player, or the object action bar; it anchors at the playhead or selection and opens the composer inline in the queue at that time position. Filters live in the queue filter (Comments) and a "Resolved" toggle in the group header.
- **Shared elements used:** Review queue, Decision card, Comment verb, Person tile avatar.
- **Story to build:** `Stages/Review/CommentCard` stories `Open`, `WithActions`, `Replying`, `Resolved`, `Phone`.

### CMP-COMMENT-CARD and the comment parts (CommentCompose, CommentAnchorChip, CommentTimeChip, CommentAuthorLine, InlineEditInput)

- **Today:** seen in `PNL-COMMENTS--*`, `INS-COMMENT--*`. Author line shows lowercase role words ("host", "reviewer"); time chip and anchor chip are separate controls; Reply and Resolve are outlined boxes of equal weight; the inspector repeats the same comment as a form ("Author host / Status Open / Tracks reference").
- **Fate:** restyle into one Comment row (queue) and one Comment thread (card); INS-COMMENT is removed (the card is the inspector).
- **Spec:**
  - Comment row (queue, 56 px): avatar 24 px, first line of body, time in monospace, reply count glyph. Unread: 8 px accent dot.
  - Comment thread (card): author line = avatar + display name + relative time; body 15/22; anchor shown once as a time range button with a play glyph; edit own comment by clicking the body (InlineEditInput, Enter saves, Esc cancels); action items as checkboxes with the item text; reply composer; Resolve primary. Resolved threads show the comment-check icon and "Reopen" text button.
  - Composer: a single field with the anchor time as a leading chip inside the field ("18:36"), tap the chip to re-anchor to the playhead; Enter posts, ⇧Enter newline; on phone the Post button is an arrow icon 44 px inside the field's right edge.
  - Swipe left on a comment row (touch) = Resolve, with Undo toast.
- **Shared elements used:** Person tile avatar, Comment verb, Toast with Undo.
- **Story to build:** `Stages/Review/CommentCard` (as above) and `Stages/Review/Composer` stories `Empty`, `Anchored`, `Posting`, `Offline`, `GuestFirstPost`, `Phone`.

### CMP-GUEST-NAME · Guest name step (and CMP-GUEST-COMMENT)

- **Today:** `CMP-GUEST-NAME--desktop-light.png`, `CMP-GUEST-NAME--phone-light.png`. A full-width "Your name" field with an error-red border before any error, plus two post buttons ("Post as Guest", "Post comment").
- **Fate:** restyle into the composer.
- **Spec:** on a guest's first post, the composer grows a second line above the field: an avatar placeholder and "Your name" field (placeholder "Name, so the host knows who said it"), prefilled from this browser if known. One Post action; blank name posts as "Guest". The name is then shown as the guest's Person tile in presence and on every comment; change it by tapping their own avatar in the header.
- **Shared elements used:** Composer, Person tile.
- **Story to build:** `Stages/Review/Composer` `GuestFirstPost`.

### OVL-PENDING behavior · Suggestion on the timeline (approve / reject in place)

- **Today:** seen in `INS-PENDING--desktop-light.png`: a floating card "Cut 0.3s · pending" with "Edit timing", Approve, Reject over the lane; on phone the sheet stays open reading "Edit not found" after approving (phone F02).
- **Fate:** keep the behavior, restyle as the Suggestion visual plus the shared object action bar (Edit worker draws the timeline). This spec fixes the verbs and outcomes.
- **Spec:** selecting a Suggestion region shows the action bar with Hear A/B, Keep, the verb (Cut/Shorten/Lower). After the verb: the region becomes an applied cut marker, the selection moves to the next suggestion to the right (playhead does not move), and any sheet showing the decided suggestion closes or shows the next one. Never "Edit not found". Dragging edge handles adjusts bounds (snap to silence by default).
- **Shared elements used:** Suggestion, Object selection model, A/B audition.
- **Story to build:** `Stages/Edit/SuggestionOnTimeline` stories `Selected`, `AfterCut` (shared with the Edit worker).

### DLG-ASK-CONFIRM · Confirm and DLG-ASK-CONFIRM-BULK · Bulk confirm

- **Today:** `DLG-ASK-CONFIRM--*` ("Remove the reference track? Keep track / Remove track"), `DLG-ASK-CONFIRM-BULK--*` ("Approve 2 pending edits? … One Undo takes them back. Keep reviewing / Approve 2"). The bulk dialog itself says the action is undoable, yet blocks with a modal.
- **Fate:** remove for anything undoable (bulk verbs, remove track, touch blade, replace audio); keep a confirm only where undo is impossible.
- **Spec:** undoable actions run at once and show a Toast with Undo (6 s, and the History sheet after). Stop sharing is one of them: it runs at once with a session-level toast and Undo for the server's restore window (SCR-DELIVER, Listen link bench). The remaining confirms (End record room, Record worker) use an inline confirm inside the row that triggered it, with the keep button focused and the verb in danger style, 44 px each. No modal.
- **Shared elements used:** Toast with Undo, inline confirm (CMP-INLINE-CONFIRM).
- **Story to build:** `Stages/Frame/InlineConfirm` stories `EndRoom`, `Phone`.

### Guest review experience (SCR-GUEST-VIEWER, -COMMENTER, -EDITOR, -MOBILE)

- **Today:** `SCR-GUEST-VIEWER--*`, `SCR-GUEST-COMMENTER--*`, `SCR-GUEST-EDITOR--*`, `SCR-GUEST-MOBILE--phone-light.png`. The guest sees the full host editor with two stacked text banners ("Shared comment view · You can comment and suggest edits", "Hearing "Share mix". This link follows the latest version…"), disabled tools they can't use, Shorter/Taller/Reset buttons; the phone shows a dark player card and "Open all".
- **Fate:** replace with Guest Review (reduced Review stage).
- **Spec:**
  - Frame: no Stage bar tabs for Viewer and Commenter (one stage, no switcher). Header 56 px: project name, under it in 13/16 meta the version ("Rough cut · 25 Oct") with a live glyph (two arrows circling = follows latest) or a pin glyph (frozen); right: presence avatars and the guest's own avatar (tap to set name). The Role chip sits next to the name (`ear` / `message-square` / the Edit stage icon + word on desktop, icon only on phone with accessible name).
  - Commenter desktop body: center column 760 px: a **Player card** (240 px): large play button 64 px, timecode, the episode overview waveform with comment pins and Suggestion ticks, ±15 s buttons; under it the composer, ready (focused on load is off; first key press focuses it); under that the transcript, read-only with "Suggest a cut" on word selection (selection action bar shows Comment and Suggest cut). Left 320 px: the Queue reduced to Comments and "Your suggestions".
  - Header folds on a link: a link has no Project menu, so its Appearance (`sun-moon`) button sits in the header's right side between the people and Search.
    - The Appearance button opens the theme choices, then the checkbox "Show other people's pointers".
    - When the right side folds (a header 20 rem wide or narrower, a short frame, or a phone Editor link; spec-edit.md, SCR-PHONE-TIMELINE), the menu rows are, in order: the people (Follow), present only when someone else is in the project; "Commands and shortcuts"; the theme choices; Redo, when it applies; the "Show other people's pointers" checkbox.
    - Redo moves into the menu only when the header is 20 rem wide or narrower and holds an Editor's Undo and Redo. The row is disabled while there is nothing to redo, and Undo stays.
    - On a phone Editor link the Player holds Undo and Redo whenever the Player bar is up, so the header has no Redo to move; with no Player bar they stay in the header.
  - Viewer: same, no composer, no Suggest. A "Comment" control is absent, not disabled.
  - Editor: the Stage bar shows Review and Edit tabs only; Edit verbs apply directly (as today); Review shows everyone's suggestions with Cut/Keep enabled.
  - Phone (all roles): Player card at top (scrubber 44 px tall hit area), transcript below following the playhead, composer docked above the safe area (Commenter). Mini player is not used; the Player card collapses to a 64 px bar when the user scrolls the transcript.
  - Anticipated next action: press play, then comment at the moment. The composer's anchor chip tracks the playhead live while playing, so "pause, type" anchors to where they paused.
  - States: loading (skeleton of this layout), host asleep (Status cover), link revoked (Status cover).
- **Shared elements used:** Role chip (NEW), Player card (NEW, reuses Transport), Composer, Review queue, Person tile, Suggestion, Status cover.
- **Story to build:** `Stages/Review/Guest` stories `Viewer`, `Commenter`, `CommenterFirstComment`, `Editor`, `ViewerPhone`, `CommenterPhone`, `EditorPhone`.

### BAN-GUEST-ROLE · Guest role banner

- **Today:** `BAN-GUEST-ROLE--*`, `BAN-GUEST-ROLE-EDITOR--*`, `BAN-GUEST-ROLE-VIEWER--*`. Two full-width text rows above the transport, about 56 px of permanent prose.
- **Fate:** replace with the Role chip in the guest header.
- **Spec:** see Guest Review. Tapping the Role chip opens a popover with one sentence ("You can comment and suggest cuts. The host decides.") shown automatically once on first visit, anchored to the chip, dismissed by any tap.
- **Shared elements used:** Role chip, popover.
- **Story to build:** `Stages/Review/Guest` `FirstVisitRoleHint`.

### BAN-GUEST-VERSION · Newer version notice

- **Today:** no story, no shot (amber banner per guest-journeys.md).
- **Fate:** replace with an inline version pill in the guest header.
- **Spec:** following link: when the host publishes, the version line becomes an accent pill "New version: Intro fix · Listen" for 10 s, then stays as the version line with a 6 px accent dot until played. Playback position carries over by matching transcript words. Frozen link: nothing changes.
- **Shared elements used:** pill.
- **Story to build:** `Stages/Review/Guest` `NewVersion`.

### SCR-GUEST-OFFLINE · Offline guest and BAN-GUEST-ATTENTION · Needs attention

- **Today:** `SCR-GUEST-OFFLINE--*` (red "Couldn't reach the server" line that stays after reconnect, phone F08), `BAN-GUEST-ATTENTION--*-story.png` ("Needs attention 2 · Details", beige bar that pushes the editor down 45 px, real-recording F01).
- **Fate:** merge into the Save state dot and queue Check rows.
- **Spec:** offline: the Save state dot turns to a hollow cloud with a count ("2 waiting") in the header; posted comments show in the queue with a small clock glyph and a lower contrast until sent; they send by themselves on reconnect and the clock disappears. Conflicts (a guest suggestion that no longer fits a newer host edit) appear as Check rows in the guest's queue: "Your cut at 12:04 overlaps a newer edit" with Hear and "Suggest again here" / "Drop it". The host's Save state dot uses the same states. No banner.
- **Shared elements used:** Save state dot, Check row, Review queue.
- **Story to build:** `Stages/Review/Guest` `Offline`, `OfflineQueued`, `Conflict`, `Reconnected`.

### SCR-GUEST-LINK-INVALID · Dead link

- **Today:** `SCR-GUEST-LINK-INVALID--*`: raw JSON `{"detail":"not found"}`.
- **Fate:** merge into Status cover (`BadLink`).
- **Spec:** see SCR-ERROR. The page never shows JSON.
- **Shared elements used:** Status cover.
- **Story to build:** `Stages/Frame/StatusCover` `BadLink`.

### BAN-FOLLOW · Following banner, and presence (MENU-PEOPLE, OVL-PRESENCE, INT-FOLLOW)

- **Today:** `BAN-FOLLOW--desktop-light.png`: a full-width "Following Guest · Stop following" bar plus a duplicate "Following Guest · Dismiss" toast.
- **Fate:** replace with the followed person's avatar ring plus a compact pill.
- **Spec:** presence avatars (Person tiles at 28 px) in the Stage bar or guest header; each has a 2 px ring in that person's color and a small badge showing their stage (stage icon at 12 px). Click an avatar: popover with "Follow", "Go to where they are" (jumps once), and their current playhead time. Following: their avatar's ring thickens to 3 px, a 32 px pill "Following Rosa ×" appears beside the avatars, and a 2 px frame in their color outlines the content area. Esc or × stops; any edit by the follower stops following. One indicator, no toast.
- **Shared elements used:** Person tile, pill, Icon language (stage icons).
- **Story to build:** `Stages/Frame/Presence` stories `Avatars`, `Popover`, `Following`, `FollowingPhone`.

### BAN-LOADFAIL · Load failure banner

- **Today:** no shot; "Could not load transcript and history. Retry" as a page banner.
- **Fate:** replace with an in-place failure in the region that failed.
- **Spec:** the transcript region (or queue) shows its Status cover variant at region size: icon, "The transcript didn't load", "Try again". Other regions stay usable.
- **Shared elements used:** Status cover (region size).
- **Story to build:** `Stages/Frame/StatusCover` `RegionFailure`.

---

### Deliver stage

### SCR-DELIVER (new) · Deliver stage

Deliver is a list of outputs with one open output. "Outbox" is a design name only. It never appears in UI copy, because the diagnostics outbox already uses the word. Everything under Spec is the target that PRs 4 to 7 build, and Today says what ships now. **(NEW)** marks target behaviour that needs code beyond the Deliver layout itself (the PR body's needs-code list), and any change to something that already ships.

- **Today:** Deliver is one scrolling page with two columns (`dv-columns`) and Readiness on top. Export sits inside Episode file on desktop and in the `dv-foot` dock on phone. The export writes the audio, the captions and `<stem>.chapters.json`. Nothing in the export embeds chapters in the MP3 or M4A. There is no rail and no Next. `outputLogic.ts` (ids `episode`, `chapters`, `listen`, `feed`, `clips`, the Next order and the optional strings) is shipped, but nothing draws it yet. An Editor link can open Deliver in the code (`stageRoutes.ts`), and its page shows Files and the feed panel only.
- **Fate:** replace with a list of outputs and one open output, the shape Review (queue plus card) and Prepare (Ready list) already use.
- **Spec:**
  - **Purpose.** Show where each thing you hand over stands, and only the controls of the one you are working on. Export never moves.
  - **Outputs and order.** Episode file, Chapters, Listen link, Show notes and feed, Clips. The order is the same on every size and role and never sorts by state. Required comes first. Chapters sit before the link because they belong to the exported file set. Dependencies show in the manifest, never in the order. Transcript and the Editable DAW session are rows inside Episode file, not outputs. They are found through the manifest line "Captions and transcript", the Episode file rows and the Palette (deep links, below). There is no landing note about them.
  - **Layout desktop.** The stage frame holds a rail and a bench. The rail is `clamp(17.5rem, 32cqi, 22.5rem)` wide and the bench fills the rest, with content at most 65rem. The rail region holds the Readiness header, the five rows and a pinned foot. Only the five rows are a list inside `<nav aria-label="Deliver outputs">`; the header and the foot sit outside the nav, in the same region. The rail scrolls and the foot never does. Under `@container deliver (inline-size < 50rem)`, or `data-frame-short`, Deliver switches to the list-to-page layout ("page layout" below) on any device: a narrow desktop window and an iPad split view get it too. Rows are at least 4rem tall and grow with text.
  - **Readiness header.** Readiness is the rail header, not a section. Its rows, copy and Fix buttons are under "Readiness check" below. It expands in place, opens by itself while items are open, and the host's toggle wins for the session. The Stage hand-off is removed from Deliver, because a Fix button does that job.
  - **Rows.** Anatomy: glyph, output name, one state line, at most one verb that is a word. Pressing a verb acts. Pressing the row opens the output. Each row is a list item with two sibling controls, never one inside the other: the row control (accessible name "<output>, <state line>", with `aria-current="true"` when open) and the verb button. A skipped or verbless row has only the row control. A skipped row reads "Skipped for this episode" and no Optional line. The selected row has the selected-row look (design-system 4.8) and `aria-current="true"`. Verbs and state lines:
    - Episode file: no verb in any state **(NEW: the shipped row has Reveal or Download while stale or edited)**. The foot is the one home of Export, Reveal in folder and Download all, so the rail never shows one action twice. State line, one of: "Never exported", "Exporting · 60%", the shipped "Answer the replacement question", the shipped needs-model line ("Needs …"), "Export failed · <plain cause>", "Edited since export", "Export is out of date · loudness changed to −14 LUFS", "Exported 2 h ago · MP3 and WAV", or "Exported 2 h ago · too loud in places" (needs you). When edits and settings both changed, the row reads "Edited since export" and the bench's cause line names both ("Edited since export · loudness changed to −14 LUFS"). "Too loud in places" means the export's true peak is over the project's peak limit (`master.true_peak_db`, −1.5 by default) by more than the QC tolerance (`master.qc_true_peak_tolerance_db`); the UI never shows a hard-coded limit or the unit "dBTP".
    - Chapters: "Add chapter". State line: "5 chapters", or while empty the shipped "Optional · helps listeners skip around". "No chapters yet" is the manifest's wording only.
    - Listen link: "Copy link", or "Share link" where the system share sheet exists (`navigator.share` and a coarse primary pointer, so phones and tablets, whatever the layout) **(NEW: the shipped row says Copy link everywhere)**. The tap mints the link first, then opens the sheet with `navigator.share({url})` when `navigator.canShare?.({url})` allows it (as the shipped `shareOrSave.ts` checks). A cancelled sheet (`AbortError`) leaves the link minted, and the row then reads as a live link. Any other rejection, such as `NotAllowedError` when minting outlasted the tap's user activation, also leaves the link minted and falls back to Copy with the shipped "Copied" feedback, and to the Link row's "Press ⌘C" when the clipboard is blocked too. State line: "Plays the 10:40 export", or while there is no live link the shipped "Optional · a link people can play". A live link is one that was minted (the first Copy or Share mints it) and not stopped. After Stop sharing the row is empty again. When a live link plays an older export than the latest (Pin model, below), the verb is "Update link" instead of "Copy link" **(NEW)**, and Copy stays on the bench's Link row. A row never has two verbs.
    - Show notes and feed: "Copy notes". State line: the first blocker, or what is ready. While empty, the state line is the shipped feedLogic Optional line for its state ("Optional · name your show once, then it fills in", "Optional · choose which show this episode is in", or "Optional · <needed>").
    - Clips: "Find clips" whenever no idea is waiting. With ideas waiting there is no verb, because Find would rerun proposals. State line: the shipped "Optional · short clips to share" while empty, "1 idea to decide", "2 clips to export", or "2 clips to export · 1 idea to decide".
    - Row copy and verbs that differ from the shipped `outputLogic.ts` are **(NEW)**: no Episode file verb, "Never exported", "Exporting · 60%" (shipped: "Exporting" plus a progress field), "Export failed · <plain cause>" (shipped: "Export failed · try Export again"), "Export is out of date · loudness changed to …" and "Edited since export · loudness changed to …" (shipped: the bare title), "Too loud in places", "Add chapter", "Find clips", and the Listen link and Clips state lines.
  - **Names.** An accessible name contains the visible label as a whole, in the same words and order (WCAG 2.5.3), and no two controls on one screen share a name. Row verbs: "Add chapter at 18:22", "Copy link to the episode", "Share link to the episode", "Update link to the latest export", "Copy notes", "Find clips". The time in "Add chapter at 18:22" changes only on pause, seek or Shift+C, never during playback. A bench action that repeats a row verb takes a longer name: "Add chapter at playhead", "Copy listen link" (the Link row's Copy), "Copy show notes" (the feed bench's own copy, visible as such), "Find clips in this episode". Per-item controls name their item: "Play from 18:22, Intro", "Remove chapter Intro", "Play clip Opening joke", "More for clip Opening joke", "Use clip Opening joke", "Reveal Episode.mp3", "Download Episode.wav", "Include Chapters in this episode", "Go to Listen link" (a Then line). Readiness Fix buttons name their check: "Fix suggestions", "Resolve comments", "Fix unsure words", "Refresh mix", and Last export's peak Fix is "Fix loudest point". "Try again" names what it retries: "Try again to export" (foot), "Try again to load Chapters" (a bench Cover), "Try again to save Intro" (a draft row). A toast's action names its toast, so it never matches the header's Undo or a bench control: "Undo chapter removal", "Undo link update", "Undo stop sharing", "Undo skip", "Copy listen link for this export", "Update listen link to this export", "Reveal Part 2".
  - **Next.** Next only marks. It never opens a bench, moves focus or pushes a page. The first match wins: Episode file when it needs you (never exported, edited since export, out of date, failed, too loud in places, the replacement question, or a needed model); nothing while a whole-episode export runs; Listen link (exported, no live link, or a live link that plays an older export); Show notes and feed (blockers); Clips (ideas waiting); else none. Chapters are never Next. Skipped and absent outputs never count, so with the rest skipped or absent nothing may be Next. The row is a Status pill, not a selection, and its accessible description adds ", suggested next". Re-marking is silent.
  - **Export foot and dock.** Export is the only accent fill on the page. Never exported: Export, captioned "MP3 and WAV · about 46 MB · to Field Notes/export" (a browser names no folder). Running: a Status row "Exporting · Writing MP3 · 60%" with Cancel export. Current: a filled "Reveal in folder" (desktop app) or "Download all 6 files, 3.1 GB" (browser), plus a quiet "Export again" text button. Stale: a filled "Export again", captioned "Same settings as last time · MP3 and WAV · −16 LUFS", or "Changed: loudness −14 LUFS". Failed: "Try again" under the plain cause. "about 46 MB" is the sum of the server's size estimates for the chosen formats. The stale caption describes settings only: "Same settings as last time · …" when only edits changed, and "Changed: loudness −14 LUFS" when a setting changed. The row and the bench cause line use "Export is out of date · loudness changed to −14 LUFS". Part export: the foot button reads "Export part", captioned "12:00–24:30 · MP3 and WAV · −16 LUFS". A Part export never changes the whole-episode export's state, the row, the badge or Next. While a Part runs, the foot shows its Status row ("Exporting Part 2 · 60%"), and the Episode file row, badge and Next stay as they were. A failed Part shows its cause in the foot, and the row never reads "Export failed". Its toast is "Exported Part 2 · Reveal" (or Download). Mod+E in Deliver exports what the Range row says. A timeline range is a different thing: outside Deliver, Mod+E exports it in place to `export/bounces/` (shipped). The done toast reads "Exported · Copy listen link" when there is no live link, "Exported · Update listen link" when a live link plays an older export, and "Exported" when Listen link is skipped and for an Editor. Its Copy mints the link as the row's Copy does. "Reveal in Finder" is gone everywhere (no shipped string has it). The foot never moves, and the same button is there whatever output is open.
    - One export job per project, whole episode or Part (the shipped `exporting` flag, which a CLI or MCP export also sets). The foot, the row and Mod+E all read it. Any tab or collaborator that opens Deliver adopts a running job and shows its Status row. A tab that adopts a Part shows the job's range in its Range row, read-only, until the job ends. Whoever may start an export may cancel it: Cancel export in the GUI, and for MCP and CLI the shipped cancel of one's own call (`notifications/cancelled`, Ctrl+C) plus a new `cancel_export_tool` and `podcast pipeline cancel-export` that cancel the project's running job whoever started it **(NEW)**. Mod+E while a job runs starts nothing and says "Exporting" again.
    - Range: In is always before Out (the scrub fields stop at one second apart, and ↑ ↓ step them one second), and Out stops at the episode's end. When edits shorten the episode under a set Range, Range clamps to the new end and its caption shows the new times. Range is kept per tab and resets to "Whole episode" on a project switch. In a browser a Part export ends with a Download toast. The "Parts" listing is desktop-app only. MCP and CLI already export a Part (`export_audio_tool` with `start_s` and `end_s`, and its CLI twin).
    - No audio: the row reads "No audio yet", and the foot shows the line "Add audio before you export." with the text button "Go to Edit". There is no disabled Export.
  - **Editor foot (NEW: GuestDeliver shows a disabled Export today).** When the host allows share-link exports (`guest_render`, the host's `PODCAST_GUEST_RENDER`), the foot has the same states as the host's browser foot. Otherwise it shows a filled "Download all N files, X GB" once a current export exists, else the plain line "The host has not turned on exports from share links. Ask the host to turn them on." with no button, and no disabled Export. The coded refusal `guest_render_disabled` says the same sentence **(NEW: it says "Heavy rendering on shared links…" today)**. With exports off there is no Range row, so `deliver/episode/part` opens Episode file at its h2. The quiet bench link "Download all" goes away for Editors, so finished files have one home on every role.
  - **Episode file bench,** in order: a sentence; the stale cause line; **In this export** (the manifest); Formats chips; Loudness; Range "Whole episode / Part…" (Part shows In and Out scrub fields); Saves to; Last export (measured LUFS and peak, and its file list with per-file Reveal or Download in every state, labelled "Out of date" when stale; over the peak limit it reads "Loudest point −0.8 dB, over the −1.5 dB limit" with "Fix", which opens Edit with the second around the loudest point selected **(NEW: Edit has no `peaks` target yet)**); Parts; a "Captions and transcript" row with "Read the transcript ›" and an outlined "Export transcript only"; "Editable DAW session · Experimental ›"; and "After export: Listen link ›".
    - The manifest lists what goes into the file set: the audio, chapters, captions and transcript, used clips, and what is left out ("Left out: 2 pending cuts", "Left out: 1 clip idea to decide"). Chapters line: "5 chapters · in a chapters file". That is the only chapters line PRs 4 to 7 ship. Embedding chapters in the MP3 and M4A is v1, not beta (docs/beta-plan.md), and so is its line "5 chapters · in the MP3, the M4A and a chapters file", which shows only when the export record says the export embedded them. Empty: "No chapters yet · Chapters ›" (name "Go to Chapters"), which opens the Chapters bench. The copy follows what the export wrote and never claims more. A unit test pins that **(NEW)**. Clips line: "2 clips".
    - "Read the transcript ›" expands the Captions and transcript row in place to the shipped Transcript section (formats, preview, Copy), which ends in a new outlined "Export transcript only" button. "Editable DAW session · Experimental ›" expands in place to the shipped DAW session section. "After export: Listen link ›" is this bench's Then line.
    - Loudness is one row: "Loudness · Podcast −16 LUFS · Project default · Change". Change is a disclosure (`aria-expanded`, accessible name "Change loudness") that opens the segmented choices in place. Choosing one closes it and returns focus to Change. Loudness is a Deliver setting only. Project default is the project's master settings (`master.*`, which MCP and CLI already set). Another choice applies to the next export only and is not saved. Its twin is an optional loudness target on `export_audio_tool` and `podcast pipeline export-audio` **(NEW)**, with the same one-off meaning. The folder row has a visible "Change" with the accessible name "Change folder", and it opens the picker. Each Change sits at the end of its own labelled row, so two are fine. A settings change makes the export read "Export is out of date · loudness changed to −14 LUFS". "Edited since export" stays for edits.
    - **Export record (NEW: today `export_render.json` is one record of the edit head and audio inputs, replaced by each export).** The record (derived and deletable) keeps one entry per export: an export id, finish time, kind (`episode`, `part` or `bounce`), the range for a Part or bounce, the edit head, and the formats, loudness and peak limit it used. It keeps the newest `episode` entry and the entries whose files still exist. Staleness, the row's "Exported 2 h ago", Last export and the pin model read only the newest `episode` entry, so a Part or bounce never replaces it. With no record or no `episode` entry, the row never reads "Export is out of date" and no link reads as older: the files read as current, as the listing does.
    - New bench and foot copy is all **(NEW)**: the Loudness row and "Change loudness", "Change folder", "Captions and transcript", "Read the transcript ›", "Export transcript only", "Export part", "Cancel export" (shipped: "Cancel"), "Same settings as last time", "Changed: loudness", "Exported Part N · Reveal" and the done toasts.
  - **Chapters bench:** the shipped list plus an Overview strip. Remove shows a toast with Undo, and Undo is one project-history step **(NEW)**, as clips are. Mod+Z undoes it from any stage. It is never a local re-add.
  - **Listen link bench:** a Link row with the Viewer role that stays on one export. It has no pin toggle, because Update link moves the pin; "pinned" is spec wording, never UI copy. Update link re-pins the same URL to the latest export, so nobody gets a new link. It is a session-level undo, like Stop sharing: a toast "Link now plays the latest export · Undo" that lasts the server's restore window **(NEW)**. It is not a project-history step, and Mod+Z does not undo it, because the pin lives on the share row (share registry and `shares.json`), outside the episode document. While the episode is edited since its export, the bench says "This link plays the latest export. Export again, then update the link."
    - **Pin model (NEW).** A listen link is a share row pinned to a review version (`review_version_id`, with the sidecar's `follow_latest` off). "The latest export" is the newest `episode` entry in the export record (above); Parts and bounces never count. When an `episode` export finishes, the server publishes a review version from its mastered audio, snapshotting the export's edit head and tagged with the export id. Minting and Update link only select that version, so a link made after later edits still plays what was exported. The tag is a new optional field on `ReviewMixVersion`, so it is a project-format change: a version bump, plus a load migration and an old-shape fixture test through the real loader once the first beta tester build has shipped (AGENTS.md upgrade rule). The "10:40" in the row is that entry's finish time. A pin is older when its version's export id is not the latest entry's. The server reports this on the share listing, so the UI, MCP and CLI agree. A link whose version is gone shows the shipped "This published version isn't available" cover (docs/gui-viewer.md). Update link sets the share's `review_version_id` to the latest export's version and keeps the previous version id in a new additive registry table, `pending_repins(token, previous_version_id, restorable_until, finalize_lease_until)`, created with `CREATE TABLE IF NOT EXISTS` and finalised by the same sweep as `pending_revokes`, so a restart inside the window still restores it. Twins: MCP `update_listen_link_tool` and CLI `podcast review update-listen-link`, each with an optional version id. Like MCP and CLI revokes they are final, with no window: an agent undoes an update by passing the previous version id.
    - **Stop sharing and Update link** run at once and show a session-level toast with Undo for the server's restore window. Neither asks first. The window is the route's `RESTORABLE_REVOKE_SEC` (10 s; `MAX_RESTORABLE_WINDOW` only caps any window at 30 s). The route returns what is left of it as `restore_ms` for Stop sharing today and for Update link once it ships, and the toast reads that, never a client constant.
    - **One session undo per listen link.** A newer Update link or Stop sharing on the same link replaces the older toast, and the older undo is dropped; its change stays. So Update then Stop leaves Undo for Stop, which restores the link at the latest export. Minting a new link closes a pending Stop sharing toast and drops its undo.
  - **Show notes and feed bench:** blockers first, then the listing, then actions. A chapters echo reads "5 chapters · Edit chapters" and switches the bench to Chapters, with the chip "‹ Show notes and feed" to return. Checks and XML sit behind More.
  - **Clips bench:** Clip cards (see Social clips). The verb is "Use clip" (Approve, `check`), never "Keep", because Keep means do not cut. A used clip's card reads "Used", and "Approved" is not Deliver copy.
  - **Then lines.** Each bench ends with one "Then: <output> ›" line (name "Go to <output>"). It is never filled and never automatic. When the target is skipped or absent for the role, it points to the next output in rail order that is neither, and it is hidden when none is left.
  - **Empty and optional.** Optional details are state-driven, not visit-driven. They show while the output is empty in this episode, using the shipped strings: "Optional · helps listeners skip around" (Chapters), "Optional · a link people can play" (Listen link), "Optional · name your show once, then it fills in" (Show notes and feed), "Optional · short clips to share" (Clips). Episode file has no optional line.
  - **Skip for this episode (NEW).** A quiet text button at the end of an optional bench: Chapters, Listen link, Show notes and feed, Clips. Never Episode file. It is offered only while that output holds nothing: no chapters, no live listen link, no written feed file and no listing edits, no clip ideas or used clips. The server decides "holds nothing" and reports it per output, so an Editor's Deliver never tests host-side data it cannot see. Otherwise it is absent. There is no disabled button. After skipping, the row reads "Skipped for this episode" with no verb, and the bench shows "Include". Skip and Include are each one undo step, and each shows a toast with Undo. Focus goes from Skip to Include, and from Include to the bench h2. Chapters skipped shows the manifest line "Chapters · skipped for this episode". A skip affects Next, the "After export" and "Then" lines, and the manifest's "Left out" lines for that output. It never touches Export, the Deliver badge, Readiness or the files.
    - **Content wins.** A skip applies only while the output is empty. It is read, not cleared: when content arrives from anywhere (a chapter, a listen link minted from the Invite sheet, a feed file, a clip idea), the row shows its content and the skip is ignored, and nothing writes the document. A stored skip hidden by content is cleared nowhere and is harmless: no Skip or Include shows while content is there, because Include beside content would contradict the screen. If the output empties again (the last chapter removed, the link stopped), the skip applies again, since nobody took it back: the row reads "Skipped for this episode" and Include takes it back in one step. Undoing the Remove brings the content back and hides the skip again. A new read twin, MCP `deliver_status_tool` and CLI `podcast deliver status` **(NEW)**, reports this derived state (rows, state lines, Next, skipped, and whether each output holds nothing), so agents and collaborators see what the host sees.
    - **Storage.** Skips are the episode document's `deliver_skip`, a list of output ids (`chapters`, `listen`, `feed`, `clips`), optional and omitted when empty. The loader drops unknown ids and duplicates. The name keeps clear of the suggestion status "skipped"; "Skip for this episode" is UI wording only. One document command, `SetDeliverSkip {output, skip}`, writes it as one history step. History snapshots include `deliver_skip`, so its undo is the snapshot restore of the previous list, with no new `AppliedEditInverse` variant. Include is the same command with `skip: false`, so the same roles may send it. `output: "episode"` and unknown ids are refused for everyone. Host agents reach it through `submit_document_command_tool` and `podcast doc submit`. For an Editor, `CommandSpec.guest=ReviewRole.EDITOR` lets the share send it, an Editor's agent sends it through the guest MCP `guest_submit_document_command`, and a per-payload gate in `authorize_document_payload` (as for `SetFeedField`) refuses `listen` and `clips`, and `feed` when the share may not edit the listing. Adding the field is a project-format change: a version bump, plus a load migration (an older file reads as no skips) and an old-shape fixture test through the real loader once the first beta tester build has shipped (AGENTS.md upgrade rule).
  - **Editor.** An Editor link sees Deliver with the same layout. Episode file shows the files to download and the Editor foot (above). Chapters are fully editable, and Shift+C works there **(NEW: the keymap `when` covers Editors)**. Show notes and feed follows `feedAccessOf`: an Editor edits the listing, and fields the host owns read the shipped "Only the host can change this." Listen link and Clips are absent, not disabled, and so is their Skip. Readiness shows Suggestions decided, Comments resolved, Unsure words checked and Mix up to date (an Editor can run Refresh mix), and its Fix buttons go to Edit and Review. The header reads "Ready to export · 4 of 4 checks pass" by the same rule. Mod+E works for an Editor exactly when the foot shows Export **(NEW: the keymap `when`)**. Viewer and Commenter links have no Deliver. A `deliver/…` link opened by one lands on their default stage. "Open in Deliver" on the Edit chapter Inspector shows for the host and the Editor **(NEW)**.
  - **Page layout.** The landing is the list: Readiness, five rows, and the dock above the Player. A row pushes its output as a page, not a Sheet: a 44 px bar with the back control, the bench, and the dock. The dock has two slots only when the open output has a row verb and both fit. Otherwise there is one full-width slot that holds the foot's current state button. The list landing, the Episode file page, a skipped output and Clips with ideas waiting all get one slot. A verb that moves to the page bar keeps its action and accessible name. On a short frame Deliver keeps its dock as one 2.75rem row holding only Export (or its state). It is the only dock a short frame draws, so Export never moves. The back control's visible label names where you came from: "‹ Deliver", or "‹ Edit" after a deep link from Edit. Its accessible name contains that label and says it goes back: "Back to Deliver", "Back to Edit", "Back to Show notes and feed". So it never shares a name with the Deliver or Edit tab. Budgets: at 100% text the landing is under 615 px tall at 390 wide, and nothing scrolls sideways at 320 and 390 wide at 200% text. On the landing no row is open, so none carries `aria-current`. The stored row holds only the roving focus.
  - **Large text and short frame.** The floor, the dock and the folded Player follow design-system R-short **(NEW)**. The Player is never hidden. The Deliver floor applies in both orientations, unlike Prepare: the list is unusable under 20rem either way. At 200% text the floor is 640 px and Deliver folds on most phones, on purpose. The folded Player row shows what design-system R-short gives it. At large text the row verb wraps under the title as a 44 px target, and the Chapters row is two lines.
  - **Touch and motion.** On touch every control is at least 44 px tall with at least 8 px between neighbours, including the quiet text buttons and disclosures ("Skip for this episode", "Include", "Read the transcript ›", "Editable DAW session ›", Then lines, "Change", "Fix", a toast's "Undo"). A chapter's Remove sits in its row at every size (on a fine pointer it may show on hover or focus, never on hover only). With reduced motion the page push and pop is an instant swap, disclosures open without animation and the progress bar moves in steps. No motion carries meaning that the text does not also say.
  - **Keyboard.** Roving tabindex with ↑ ↓ Home End. Tab order: the Readiness toggle, its Fix buttons while it is open, the current row, its verb, the foot, then the bench. Verbs of other rows are not tab stops. Headings: a visually hidden h1 "Deliver", the Readiness header as an h2 that holds its toggle, and the bench title as an h2. F6 cycles the App header, the rail, the bench and the Player. In right-to-left text → and ← swap. Esc acts on the innermost thing first (4.8a): an open popover or disclosure, then a field (revert). Esc anywhere else in the bench moves focus to the bench h2. In the page layout, Esc and ← on the h2 act as the back control, on any device. Enter, Space or → opens the output and focuses the bench h2. In the wide layout ← or Esc on the h2 returns to the row. F8 focuses the newest toast's action (design-system Toast), so a session-level Undo is reachable by keyboard. A chapter's time (a scrub field) moves with ↑ ↓ to the previous or next sentence start; Range In and Out step one second. A clip's trim handles move one word with ← → and say the new time ("In 0:12.4"). Shift+C adds a chapter everywhere. In Deliver it also opens the Chapters bench with the new title selected and announces "Added Chapter 3 at 18:22". In the page layout, Shift+C pushes the Chapters page like a row tap. Mod+E starts the export. Outside Deliver with one range selected, it exports that range in place and stays (DLG-BOUNCE). Otherwise it opens Deliver if needed and exports what the Range row says. Both are shipped. ⌘⇧C stays dropped.
  - **Focus and announcements.** After Add, Undo, Remove, Create or a refusal, focus goes to the changed row, else the nearest survivor, else the h2. Export keeps focus in the foot: after Export, Export again or Try again it lands on Cancel export while the job runs. When the job ends, focus moves to the foot's filled button only if it is still on Cancel export or the button that started the job; otherwise it stays where the person put it. After Cancel export it returns to the foot's primary ("Export" or "Export again"). Only Mod+E from another stage sends focus to the Episode file row. In the page layout the row is not visible, so Back returns focus to the row that opened the page. After Skip, focus goes to Include, and after Include to the bench h2. A control that changes or goes away keeps focus on what replaces it: after Use clip, focus stays on the card (named "Opening joke, used"); after Find clips, it goes to the first idea card, or to the bench h2 with the status "No clip ideas found"; after Update link, or the first Copy link that mints, it stays on the row control; after the rail's Add chapter, it goes to the new chapter's title field in the bench, as for Shift+C. On a layout switch focus stays on the same control, or on its bench h2 when that control is gone. Every toast speaks once, politely, in its visible words. That covers Remove, Undo results, Skip and Include, Update link, and Shift+C's "Added Chapter 3 at 18:22". A refusal of the person's own action speaks the same way. Export start ("Exporting") and done speak politely, and export failed speaks assertively (`role="alert"`) with the visible line "Export failed · <plain cause>". They speak only in the tab that started the job; a tab that adopts it shows its Status row and speaks nothing **(NEW: shipped Deliver announces every toast and refusal, and has no export-start or assertive-failure rule)**. Progress is the shipped `progressbar` in the Status row and is never live. Background changes never speak: Next re-marking, state lines changing, content from an agent or collaborator, relative times.
  - **Undo and drafts.** Mod+Z undoes the project's newest step and the bench never switches. Fields commit on leave or on a bench switch. A refused or offline commit keeps the draft, and the row reads "Intro not saved · Try again".
  - **Loading, errors and refusals.** Until the export record, the feed summary and the share list arrive, the rail shows its five rows with placeholder state lines and the foot shows Export at rest. After 4 s one line "Still loading…" with the shipped Retry shows under the rail (as on every stage; Deliver's own controls say "Try again"). A bench whose data failed shows the region Cover with Try again, and the other rows stay usable. When the host's edits are refused (another tab holds the project, or the workspace is moving), Export and Skip keep their buttons and a press shows the server's refusal sentence as a toast.
  - **Deep link.** `deliver/<output>[/<item>]` uses the ids `episode|chapters|listen|feed|clips`. Items: `chapters/<id>` selects that chapter. `clips/<id>` selects that card whatever its state. `feed/intro` focuses the intro field. `episode/part` sets Range to Part and focuses In. `episode/transcript` expands the transcript and focuses "Export transcript only". `episode/daw` expands the DAW session and focuses its format. A skipped output opens normally with Include. It travels on `onFix(stage, target)`. "‹ Back to Edit" returns to Edit with the selection and view as they were (design-system 1.4). The chip shows in the wide layout until the bench or the stage changes. The page layout uses the back control (see Back in page layout). A missing item opens its output with nothing selected and shows the Status line "That chapter was removed." (or "That clip was removed.") under the bench h2. It is spoken once and goes away on the next action. An unknown output, or one hidden for this role, opens the default from Memory. It is never an error. Palette: "Deliver: Episode file", "Deliver: Chapters", "Deliver: Listen link", "Deliver: Show notes and feed", "Deliver: Clips". "Export transcript…" goes to `deliver/episode/transcript` and "Export DAW session" to `deliver/episode/daw`. The Palette lists only outputs this role can see.
  - **Memory (NEW).** The open output is kept per project and per device in localStorage under `sharecut.deliverOutput:<projectPath>`, through a helper in the style of `stagePref`. It survives restarts. It is never written for a share key: a guest keeps it in memory for the session only, so an Editor who reloads the link lands on the default. It is not in the document, because view state must not sync to collaborators. When Deliver opens, the order is: deep link, then the stored output (if this role can see it), then the Next output, then Episode file. In the page layout, a cold start (app launch or project open) shows the list, and the stored row holds the roving focus. Within a session, returning to Deliver from another stage restores the page you left and pushes its history entry again. Next only marks, and opening the first bench is not navigation by Next. After system Back has popped the page, the page you left is the list. A project switch resets the open page, bench scroll and disclosures in memory and reads the new project's key, so nothing of the old project shows. A GUI project move carries this key and `sharecut.lastStage:` to the new path through one helper that `stagePref` also uses, inside the move and before the GUI reopens the project; when the new path already has a key, that key wins **(NEW: `lastStage` does not move today)**. The carry is a GUI convenience: a move by MCP or CLI cannot reach browser storage, so the key is lost and Deliver opens at the default. Removing a project from the recent list deletes both keys. Keys of projects never in the recent list are not pruned; each is a few bytes.
  - **Back in page layout (NEW).** History follows the layout, not the device. Any frame in the page layout (container under 50rem, or `data-frame-short`) pushes page entries and uses the back control. Wide layouts use benches and the chip, and never touch history. If the layout switches to wide while a page is open, the page becomes the open bench and its entries are consumed without a back action. The origin survives a layout switch: after a deep link from Edit, turning wide shows the chip "‹ Back to Edit", and turning narrow labels the page "‹ Edit". The system back gesture pops the open output page through `stage/frame/useShellHistory`. Design-system 1.3 holds its contract and the state table every transition must match. The iPhone shell routes the edge swipe to `history.back()`. An exit caused by the popstate itself never calls `history.back()`, because the entry is already gone. So system back on "‹ Edit" switches to Edit once. A cold deep link (no origin stage) is labelled "‹ Deliver" and returns to the list. The second-level page (feed, then Chapters) is labelled "‹ Show notes and feed", the same as the desktop chip. The desktop chip "‹ Back to Edit" and the page bar label "‹ Edit" stay different on purpose: a chip needs a verb, and a nav-bar back label follows the platform's previous-title form. Both have an accessible name "Back to Edit", which contains either label. Until the hook ships, only the on-screen back control works.
  - **Selection.** A chapter or clip selected on a bench is the one shared selection (design-system 1.4): Deliver shows it on its bench, and Edit shows that chapter or clip selected on return.
  - **Shared elements used:** Status list, Status row, Status pill, Link row, scrub field, Overview strip, Clip card, Toast with Undo, Player, Cover. There is no Stage hand-off in Deliver. Export, Bounce and Share keep their own entries below for what they say about their content.
- **Story to build:** `Stages/Deliver/Deliver` stories `FirstVisit`, `Returning`, `Stale`, `StaleSettings`, `Exporting`, `Failed`, `Exported`, `DeepLinkChapter`, `Skipped`, `EditorGuest`, `NoAudio`, `Loading`, `Narrow`, `PhoneLanding`, `PhonePage`, `PhoneDeepLink`, `PhoneLarge`, `PhoneFolded`. `Stages/Deliver/Rail` stories `Rows`, `Keyboard`, `Selected`, `Large`.
- **Needs code.** The spec above is the target. This list is what it needs beyond today's code, so the spec stands without the PR body:
  1. The layout (PRs 4 to 6): rail, benches, foot and dock, the page layout on the named container `deliver`, `--deliver-list-min` in both orientations, the one-row Export dock on a short frame, deep-link targets and the stories above. Range: the In and Out clamp, one-second stop and step, the clamp when edits shorten the episode, kept per tab, reset on a project switch, and read-only in a tab that adopts a Part.
  2. `outputLogic.ts` and `deliverLogic.ts`: the row strings marked NEW above, the Next order (a running Part changes nothing), the Readiness header copy and counts (no Loudness, Peaks or Chapters rows; "Edits saved" not counted; four checks for an Editor), the peak limit from `master.true_peak_db` with the QC tolerance, and an Edit target for the loudest point. Also the Loudness row with "Change loudness" and its `master.*` default, the "Left out" manifest lines for skipped outputs, Then lines that skip skipped or absent targets, and the "That chapter was removed." status. Unit tests pin each string.
  3. Skip for this episode: the `deliver_skip` field (in history snapshots), `SetDeliverSkip` with its `CommandSpec` (`guest=ReviewRole.EDITOR`) and payload gate in `authorize_document_payload`, the server's per-output "holds nothing", and the read twin `deliver_status_tool` and `podcast deliver status` with a guest MCP read for an Editor's agent, plus manifest rows. The format bump, with the load migration and fixture test if the first beta build has shipped. Docs in the same change: `schemas/episode.project.schema.json`, `schemas/document-commands.schema.json`, docs/episode-format-v2.md, docs/history.md (snapshot sections), the docs/persistence.md row, docs/share-tokens.md (the Editor command table), `make schema-export`, and the communication-philosophy Terms row loses "spec only".
  4. Listen link pin model: a review version published when an `episode` export finishes, tagged with its export id (a new `ReviewMixVersion` field: format bump, migration rule as in 3), the older-pin flag on the share listing, Update link with the additive `pending_repins` table and `restore_ms` in its answer, one session undo per link, and `update_listen_link_tool` and `podcast review update-listen-link` with their manifest rows. Docs: docs/share-tokens.md (registry tables, REST surface), docs/persistence.md, docs/episode-format-v2.md, `schemas/episode.project.schema.json`.
  5. Chapter Remove as one project-history step (replacing the local `restoreChapter`), Remove visible in every row, and "Remove" in the Edit chapter Inspector.
  6. Editor Deliver: GuestDeliver adopts the layout with Chapters, the Editor foot (no disabled Export, filled Download all, the plain line with its next step, and `guest_render_disabled` saying the same), the keymap `when` for Shift+C and Mod+E, and the Editor Readiness.
  7. Announcements: export start (polite) and export failed (`role="alert"`, the visible line), only in the starting tab, and Mod+E during a job saying "Exporting" again. The `progressbar` already ships in `StatusRow.tsx`, so progress needs no code.
  8. `stage/frame/useShellHistory` with tests for each row of the design-system 1.3 state table, and the iPhone edge-swipe route.
  9. The `sharecut.deliverOutput:` helper, shared with `stagePref`. A GUI move carries it and `sharecut.lastStage:` inside the move, and removing a recent project deletes both.
  10. Palette "Deliver: <output>" entries filtered by role, a new "Export DAW session" command, `export.transcript` (manifest `daw.export.transcript`) retargeted to `deliver/episode/transcript`, and the changed `when` clauses: rows in `contracts/capabilities.manifest.json` and the catalog, then `make cheatsheet`.
  11. The export record as one entry per export (id, finish time, kind, range, edit head, formats, loudness, peak limit), read through its newest `episode` entry. Twins: an optional loudness target on `export_audio_tool` and `podcast pipeline export-audio`, and `cancel_export_tool` and `podcast pipeline cancel-export` with manifest rows. Docs: docs/persistence.md (the export record row), docs/pipeline.md.
  12. Keyboard and names: the accessible names in Names (row verbs, bench repeats, per-item, Fix, Try again and toast actions), the `<nav>` scope, roving tabindex, F6, the Esc order, F8 to the newest toast, scrub fields (chapter ↑ ↓ by sentence, Range by one second), clip trim ← → by word, the Fix buttons' tab order, and the focus rules in Focus. Unit tests pin each.
  13. Smaller: "Use clip" and "Used" (`system/verbs.ts`, `ClipsRow.tsx`), StageHandoff removed from Deliver, tapping the active Deliver tab returns to the list, "Open in Deliver" on the Edit chapter Inspector, "Share link" through the system share sheet with its Copy fallback, the done toasts' verbs (their Copy mints), "Export transcript only", the No audio and Loading states, the region Cover with Try again and the refusal toast, and a story test that a Part never moves the primary or joins Download all.
  14. Not in this plan (v1, docs/beta-plan.md): embedding chapters in the MP3 (ID3v2 CHAP and CTOC) and M4A, and the manifest line that says so.

### Readiness check

- **Today:** the Episode file section says under the exported audio and chapter files how many pending cuts the export leaves out ("2 pending cuts are not in this export"), except while an export runs or when those files are from an earlier failed or cancelled export.
- **Fate:** the rail header of SCR-DELIVER.
- **Spec:** a list of Check rows, 48 px each: "Suggestions decided 14 of 14", "Comments resolved 2 of 3", "Unsure words checked 0 left", "Mix up to date", "Edits saved 24 s shorter" ("No cuts yet" when nothing was cut). Chapters, Loudness and Peaks are not rows here. They belong to Episode file (the manifest, and Last export's measured LUFS and peak). Each open row has a fix button that opens the right stage with the item selected ("Resolve" opens Review on that comment). Fix buttons follow the header's toggle in tab order. The header counts the open checks (Suggestions, Comments, Unsure words, Mix up to date, whose Fix is "Refresh mix" in Edit). "Edits saved" is information, not a check. The header is a sentence that summarizes: "Ready to export · N of N checks pass" or "2 things left · you can still export". Nothing here blocks Export.
- **Shared elements used:** Status list, Status row.
- **Story to build:** `Stages/Deliver/Readiness` stories `AllClear`, `ItemsOpen`, `Editor`, `Phone`.

### DLG-EXPORT · Export deliverables

- **Today:** `DLG-EXPORT--desktop-light.png`, `DLG-EXPORT--phone-light.png`. A paragraph explaining file replacement, a disabled WAV checkbox "Always written. Turn it off in the Pipeline tab", loudness explained in prose pointing to another tab; done state makes Reveal in folder (desktop app) or Download all (browser, phone) the primary, lists each file with Reveal or Download, and in the desktop app says "Saved in Field Notes/export" under the files; a browser names no folder (was desktop F11, narrow F10); captions go stale on re-export (real-recording F02).
- **Fate:** merge into the Episode file bench of SCR-DELIVER.
- **Spec:** a row of server-supplied format toggles as chips (MP3 and WAV on by default, FLAC and M4A (AAC) off), each with its size estimate; keep explicitly configured formats and report unavailable presets; "Captions and transcript" always written and regenerated with every export (fixes stale SRT and Markdown); loudness as a value plus Change, with the segmented choices (Podcast −16 / Broadcast −23 / Streaming −14) behind it. "Saves to Field Notes/export" with a "Change" text button (accessible name "Change folder"). Chapters are written as a chapters file. Embedding them in the MP3 and M4A is v1, not beta, and is stated only once it ships (see the manifest copy rule in SCR-DELIVER). Export runs as a Status row in the Deliver foot ("Exporting · Writing MP3 · 60%", Cancel export); the user can leave the page. Done: file list with name, size, and per-file Reveal / Download icons; one filled "Reveal in folder" or "Download all N files, X GB" in the foot. In the desktop app, while Part files exist in the export folder, Episode file lists them under "Parts" after the whole-episode files, one group per Part labelled `Part N · 12:00–24:30` (the range shows when the export record holds it; the listing ships, the range in the record is NEW), with Reveal or Download per file. A Part export never changes which file the primary reveals: while Range is "Whole episode" it stays "Export" (or "Export again" once a whole-episode file exists), and Parts are not in "Download all".
- **Shared elements used:** Status row, chip toggles, segmented control, Model need row.
- **Story to build:** `Stages/Deliver/EpisodeFile` stories `Settings`, `Exporting`, `Exported`, `ExportedPhone`, `NeedsModel`, `Failed`.

### DLG-BOUNCE · Bounce (+ READY)

- **Today:** `DLG-BOUNCE--*`, `DLG-BOUNCE-READY--*`. A modal with radio sources, "Selected tracks (0)", a disabled "Limit to session region (no region set)", and "Also write MP3", even when a range is already selected on the timeline.
- **Fate:** replace with the Export verb on a selection (Edit's action bar) and the Range row in Episode file.
- **Spec:** with a range selected anywhere, the action bar's Export icon renders that range of the full mix as WAV by default (a Status row in a toast with Reveal / Download when done). Mod+E with a range exports it in place and does not open Deliver. A small chevron next to the icon opens a popover with source segmented (Full mix / Selected tracks / Soloed) and server-supplied WAV, MP3 and M4A (AAC) choices, with at least one selected. In Deliver, the Episode file bench has the Range row "Whole episode / Part…" where Part shows In and Out scrub fields.
- **Shared elements used:** Object selection model (Export verb), Status row, popover.
- **Story to build:** `Stages/Edit/ExportRange` stories `Default`, `Options`, `Done` (coordinate with Edit worker); `Stages/Deliver/EpisodeFile` `PartOfEpisode`.

### DLG-SHARE · Share (incl. created state and record-link section)

- **Today:** `DLG-SHARE--*`, `DLG-SHARE-CREATED--*`. Three radio roles with explanations, two checkboxes with paragraphs, the created link hidden below the footer on phone (narrow F09), raw clipboard error ("Failed to execute 'writeText' on 'Clipboard'…") beside a toast "Review link created".
- **Fate:** replace with Link rows in two homes: review links in Review (header "Invite" button opens a popover), the listen link for the final in Deliver. **Record invites move to the Record stage (designed by the Record worker);** the record room section is removed from this surface, and the Link row element is shared with Record.
- **Spec:**
  - Link row (NEW, 64 px): Role chip as a segmented control (`ear` / `message-square` / the Edit stage icon), the link text in monospace truncated in the middle, a primary "Copy" (link icon), a people count with avatars of who opened it, a pin toggle (on, it reads the shipped "Frozen on <version>"; off, the link follows the latest version; the Deliver Listen link has none), and a more menu (Allow AI assistants, Stop sharing, which runs at once with an Undo toast).
  - Creating: there is no Create button. Opening the Invite popover (Review) or the Listen link bench (Deliver) shows a ready Link row with the right default role (Review: Commenter, follows latest; Deliver: Viewer, pinned to the exported version); the link is minted on first Copy. Copy shows "Copied" inside the button for 2 s. If the clipboard is blocked, the link text becomes selected and the button reads "Press ⌘C". Where the system share sheet exists (`navigator.share` and a coarse primary pointer, whatever the layout), the Deliver row verb is "Share link" and opens it, and Copy stays on the Link row (SCR-DELIVER Listen link row).
  - Update link on a stale pin is specified in the Listen link bench of SCR-DELIVER **(NEW)**.
  - No mix yet: the row reads "Make a mix to share" with "Refresh mix" as its action and mints after it finishes.
  - Online sharing state (tunnel): shown as a glyph on the Link row (globe filled = reachable from anywhere; globe slashed = only on this network) with a popover explaining in one sentence and the fix.
- **Shared elements used:** Link row (NEW), Role chip, Person tile, Toast with Undo, popover.
- **Story to build:** `Stages/Review/InvitePopover` stories `Default`, `Copied`, `ClipboardBlocked`, `NoMix`, `WithViewers`, `Phone`; `Stages/Deliver/ListenLink` stories `Default`, `Pinned`, `OfflineOnly`.

### Social clips (INS-SOCIAL)

- **Today:** `INS-SOCIAL--desktop-light.png`, `INS-SOCIAL--phone-light.png`. An orange blob in an unlabeled marker row; inspector shows "Score 0.77", "Approved no", "Review required", number fields with Apply.
- **Fate:** replace with Clip cards in Deliver (and the same Suggestion visual on the marker lane in Edit).
- **Spec:** the Clips bench: horizontal row (wide layout, 3 visible, 200 x 168 each) or vertical list (page layout) of Clip cards: play button over a waveform of the clip, title (editable inline), duration, strength as one to three filled bars (never a decimal score), drag handles on the waveform to trim (snap to word boundaries), "Use clip" (Approve) and a more menu (Remove, Open in Edit). Used clips export with the episode into `export/clips/` (WAV + sidecar) and appear as files in Episode file. "Find clips" text button reruns proposals, and it shows only when there are no ideas. Row and manifest copy: "2 clips to export · 1 idea to decide", and "Left out: 1 clip idea to decide". Empty: "No clip ideas yet. Find clips."
- **Shared elements used:** Suggestion (unapproved clip), A/B audition button style, Status row.
- **Story to build:** `Stages/Deliver/Clips` stories `Suggested`, `Trimming`, `Approved`, `Empty`, `Phone`.

### Chapters (INS-CHAPTER)

- **Today:** `INS-CHAPTER--desktop-light.png`, `INS-CHAPTER--phone-light.png`. A diamond on the marker lane; inspector with Title, Time as seconds "0" plus Apply, Delete as the top action.
- **Fate:** restyle as the Chapters bench in Deliver; the marker lane remains the direct-manipulation surface in Edit.
- **Spec:** "Chapters" list, 44 px rows: time in monospace (scrub field, drag to retime, snaps to sentence starts), title (inline edit), play-from button, Remove in the row at every size (Undo toast, one project-history step **(NEW)**). "Add chapter at playhead" button at the end. Empty: "Chapters help listeners skip around." with the same button. The verb is Remove here and in the Edit chapter Inspector, never Delete. The Edit chapter Inspector has "Open in Deliver", which opens `deliver/chapters/<id>`.
- **Shared elements used:** scrub field, Toast with Undo.
- **Story to build:** `Stages/Deliver/Chapters` stories `List`, `Editing`, `Empty`, `Phone`.

---

## 3. Shared vocabulary proposals (NEW)

- **NEW: Stage hand-off button.** A secondary-weight accent button (44 px tall desktop, 56 px phone) fixed at the bottom right of a stage's content, or above the mini player on phone. Anatomy: the next stage's icon, a sentence-case label with a reason ("Review 14 suggestions", "Deliver", "Back to Review · 2 new comments"), a trailing arrow. States: hidden while the stage's own work is unfinished and the stage has its own primary; promoted to primary (filled) when the stage is done. Keyboard ⌘Enter. Reused by every stage except Edit and Deliver (Record: "Edit this session").
- **NEW: Source tile.** A large drop-and-tap target that starts content: icon 32 px, title, one line. Two kinds: Import audio (arrow into tray) and Record (accent circle). States: rest, drag-hover (2 px accent border, "Drop to add N files"), disabled with reason. Reused on Home, empty Prepare, Prepare's Sources column, and Record's "new session".
- **NEW: Project card.** Recent-project card: overview waveform strip, name, meta, stage status chip. States: rest, focus ring, processing (progress in chip), folder moved (dimmed + Find). Reused on Home and in the project-switcher popover from the project name.
- **NEW: Source card.** One audio source in Prepare: speaker color swatch, name field, file name and duration in meta, mini waveform, a live level preview on hover, and inline prompts (Split speakers, Replace). States: uploading, probing, ready, needs name, failed. Groups into recording sessions. The Record worker's landed takes become Source cards in a new session group.
- **NEW: Job row.** One background task: status glyph (Check row glyph set), plain title, detail line with numbers ("2 of 3 · about 1 min"), a 4 px progress bar, cancel (x, 40 px), and on failure "Try again" plus a Details disclosure. Never blocks other work. Reused for Prepare steps, model downloads, bulk review verbs, export, clip export, help report, split speakers. Replaces CMP-PIPELINE-CHIP's text and the stalled-no-progress gaps.
- **NEW: Check row.** A status line someone may need to act on: glyph (done, needs you, not yet, failed), label, value, one fix action. Reused in Readiness, Prepare (align move, approximate timing), Review's Checks group (unsure words, transcript check, conflicts, missing aligner), Help's report preview.
- **NEW: Model need row.** The in-place answer to "this needs a model": capability name, size, Get button (cloud icon), progress ring with cancel, and "Manage" link to the Models sheet. Appears inside a Job row or a Check row, never as its own modal. Replaces DLG-MODEL-GATE and DLG-WHISPER.
- **NEW: Review queue.** The list of everything awaiting a decision: header (progress sentence, filter icons with counts, Find more), groups (Checks, Comments, suggestion kinds, Decided) with bulk verbs, 56 px item rows. Keyboard J/K. Reused by host Review, guest Review (filtered), and as the phone queue sheet.
- **NEW: Decision card.** The focus surface for one queue item: kind line, plain title, transcript excerpt with the Suggestion visual, ±6 s waveform with edge handles, why line, A/B audition, action row (Later, Keep, verb; a leave suggestion has Later and Leave only). Comment and Check variants swap the body. On phone it is full screen with swipe gestures. The Edit stage's floating action bar uses the same verbs and icons.
- **NEW: Player card.** A larger Transport for listening-first contexts: 64 px play, timecode, overview waveform with pins and ticks, ±15 s. Used by guest Review and, collapsed to the 56 px **Player** bar, as the phone mini player. Same controls and icons as the Transport, so not a second transport per window (it replaces it in that window).
- **NEW: Link row.** One shareable link: role segmented control (Role chips), middle-truncated URL, Copy (mints on first copy), opened-by avatars, pin to version, more menu (AI assistants, Stop sharing with an Undo toast). Reused for review links (Review), listen link (Deliver), and guest/producer record links (Record stage).
- **NEW: Role chip.** Icon + word for a link role, as design-system Role chip: `ear` (Viewer, and the Record Producer), `message-square` (Commenter), the Edit stage icon (Editor), `mic` (Record guest). Reused in Link rows, the guest header, presence popovers.
- **NEW: Status cover.** The one full-page (or region-size) "can't show this" layout: symbol, case icon, title, one sentence, one primary, at most one text button. Replaces SCR-ERROR, SCR-COVER, SCR-RECOVERY, SCR-GUEST-LINK-INVALID, BAN-LOADFAIL, and the Record dead ends (Record worker).
- **NEW: History sheet.** Popover from long-press/right-click on Undo in any stage: plain-word steps with verb icons and authors, preview a past point, "Go back to this". Replaces PNL-HISTORY.

Existing elements this spec reuses without change: Stage bar, Transport, Object selection model, Suggestion, Inspector sheet, A/B audition, Readiness check list, Person tile, Icon language, Save state dot (CMP-SAVEDOT, extended with the offline cloud state), Toast with Undo (TOAST-MAIN), inline confirm (CMP-INLINE-CONFIRM), segmented control, scrub field.

---

## 4. Open product questions for Caleb

1. **Does accepting a cut after listening count as checking the transcript?** Today approval is refused until someone runs "refine" or writes a waiver reason. Recommended default: yes. "Cut anyway" records a waiver with an automatic reason ("Approved after listening in Review") and the user's name, so approving is never a dead end, and the Checks group still offers the unsure-word pass.
2. **Should the word aligner be in the default download?** It adds 360 MB (about 2 GB total), and without it word timing is approximate, which is the main risk of clipping a real word. Recommended default: yes, include it in "Get ready".
3. **Should suggestion finding (fillers, pauses, sounds) run automatically after transcription?** It proposes only and never applies. Recommended default: yes, at "How tight: Medium", so Review is populated the first time the user opens it.
4. **Where should review links live, Review or Deliver?** Recommended default: review invites (Commenter, follows latest) in Review's header, and the final listen link (Viewer, pinned to the exported version) in Deliver. Both use the same Link row. The alternative is one Share section in Deliver only, as in the Direction C mock.
5. **Should swipe gestures on the phone Decision card be on by default?** Swiping right applies a cut. Every decision is undoable with a toast. Recommended default: on, with the 80 px threshold and the verb icon shown while dragging.
6. **Should Home open a project at the stage it needs next, or at the stage the user last had open?** Recommended default: the stage it needs next (Prepare while processing, Review if anything is undecided, otherwise Edit). Last-open stage is the fallback when nothing is waiting.
7. **Should Clips stay in Deliver?** Recommended default: yes, because clips are an output. Their markers stay visible in Edit's marker lane.
