# ShareCut Studio communication philosophy

This guide sets the voice, terminology, control placement, and ergonomics rules
for ShareCut Studio. It is the companion to the
[UI philosophy](ui-philosophy.md). Where the two overlap, the UI philosophy
wins; § [Reconciled with ui-philosophy](#reconciled-with-ui-philosophy) lists
each resolved conflict.

Like the UI philosophy, this guide states required behavior for new and changed
work. It does not claim that every current surface complies. "(Surface N)" tags
cite the six-surface interaction audit of 2026-09-21 in
[issue #80](https://github.com/calebn/sharecut-studio/issues/80). They record
why a rule exists, not what the current build does. Known gaps are tracked per
surface in #1026 (Recording), #1027 (Share), #1028 (Timeline), #1029
(Transcript and Tighten), #1030 (Navigation), #1031 (Feedback primitives), and
#1032 (cross-shell verification).

## Purpose

One voice, one set of ergonomics rules, applied evenly across every
surface of the app — transport, share, timeline, transcript, menus,
dialogs — and across shells (phone, tablet, desktop). This document
is written for contributors **and** for agents doing implementation
work: if you are adding copy, a control, a menu item, a dialog, or
feedback for an action, the answers are here. It is binding for new
and changed work: the PR checklist enforces it (see Governance below).

Scope: all user-facing copy and control placement in `gui/web`,
CLI help text, and user docs. Out of scope: marketing copy. How an
interaction is wired (one command, one selection table, one menu
primitive, one feedback channel, keyboard and touch twins) is the
[interaction system](interaction-system.md); this document owns what
the controls say and where they sit.

## Voice and tone

We sound like a calm collaborator, not an operator console and not a
cheerleader. Plain words. Verbs over nouns. Short sentences. No
exclamation points in UI copy. We never blame the user, and we never
make them feel the software is fragile.

- Name what happened and what changed, in that order.
  - Do: "Review link created and copied."
  - Don't: "Operation completed successfully."
- Name the consequence, not the mechanism.
  - Do: "Room ended." with Undo for the server's window (see
    Errors and confirmations); while a take could be lost, **End room** in
    the Record header stops and saves it first.
  - Don't: "Stop sharing coolname-xyz?" — tokens and IDs are
    addresses for machines, never labels for people. (Surface 2)
- Pair every problem statement with its fix.
  - Do: blockers as a list under the **Start** button, each with its fix
    action ("Storage check failed" → "Retry recording"). (Surface 1)
  - Don't: a comma-joined wall of blockers far from the button they
    gate. (Surface 1)
- Teach in the empty moment, then get out of the way.
  - Do: "No tracks yet. Import audio adds one dialogue track per
    file." (Surface 1)
  - Don't: "No live room snapshot yet. Mint a record room from
    Share…" — never send the user to another surface when the
    action can live here. (Surface 1)

## Terminology

Canonical terms. Use exactly these; update this table in the same PR
that introduces or renames a concept. The partner-facing
[UX glossary](../ux/pages/domain-glossary.md) explains product concepts
to UX partners; for UI copy, this table wins.

| Term | Meaning | Never say |
|---|---|---|
| Camera video (record session) | Per-participant camera video duration summary ("saved" and "still to arrive" / "still to go on the timeline", plus why parts wait or were not kept). Never promises everything is sent or safe to end. | "Segment", "Staged", "Refused", "Purged", "Ledger" |
| Your video is in the project (guest camera panel) | Guest camera video status confirming sent pieces, freed local space, or unrecoverable freed pieces ("let {host} know"). Never reads Saved while any freed video piece is lost or unconfirmed. | "Landed", "Reclaimed", "Kept", "Segment" |
| Recovery status (ended record session) | Per-participant upload and landing state on an ended session card (`Incomplete`, `Sending`, `Received`, `Takes received`, `Room tone waiting`, `Not confirmed`, `Needs attention`) with **Copy recovery link**, **Revoke link**, and **Review**. | "Orphaned upload", "Re-ingest", "Force overwrite", "Pending sync" |
| Open episode after Move | Button in Settings **Saved in** after a move that opens the episode from its new folder. | — |
| Remove from list | Action on a Home Recent card that removes the card from Home without deleting the episode or its folder. | "Delete episode", "Forget project", "Remove episode" |
| Playback speed | Device-local listening speed (`1×`, `1.25×`, `1.5×`, `2×`) from the player speed button or `Shift+.`; never saved in the episode and never alters exports. | "Tempo", "Rate", "Time stretch" |
| Download all | Deliver button after a current browser export that downloads one ZIP of all current audio, transcript, chapters, and feed files (excluding selection exports and DAW sessions). | "Download main file", "Download everything", "Export all", "Zip" |
| Microphone prompt not answered | Warning with **Retry** shown on guest Join/Device sheets when a browser mic prompt goes unanswered for 10 s; never shown for blocked, missing, or failing mics. | "Waiting forever", "Permission timed out", "Prompt failed" |
| Lost connection to the room | Alert while a room connection drops or a take upload retries in the first 30 s; names no one, because a guest cannot tell whose link dropped. | "Your connection dropped", "{Host} dropped" (reserved for the host leaving while this page is connected), "Offline", "Disconnected" |
| Leave room | Guest or producer exit from the record room; warns and offers **Finish sending** / **Save a local copy** when verified local audio or video remains unsent. | "Exit", "Disconnect", "End session" (host only) |
| Recordings to send | Persistent heading and notice for unsent local guest audio on the recovery page, Stop/Leave dialog, or offline/ended pages. Honest when storage is unreadable or in another browser. | "Deleted", "No recording" (when storage is empty or unreadable), "Background upload", "Cloud backup" |
| Save a copy (record room video) | Guest button to download an MP4 of unsent or unadded local camera video; says to check downloads/Files rather than claiming "saved" since the browser cannot verify arrival. | "Saved", "Backed up", "Export", "Save all" |
| Temporary storage (guest inbox, dormant) | Staging copy for recordings sent while the host was away; shown under **Recordings in temporary storage** when no session card carries it. See [guest-inbox.md](guest-inbox.md#what-the-host-sees). | "Safe", "Backed up" or "Delivered" for staged audio; "Cloud" |
| Done (record room) | Saved guest's exit after "Saved to project. You can close this page."; in video rooms, waits until video is sent or confirmed too. | "Finish", "Close session" |
| (you) (record room) | Suffix on the guest's own tile ("Ava (you)"), paired with a **Devices** cue on non-narrow-landscape layouts; producers have an avatar labelled "You" with no tile. | "Me", "(me)", "Your tile" |
| Headphones (record room) | Join/Device sheet headphone control: required toggle on laptops/tablets (`>= 600 px` short side or fine pointer), explicit yes/no choice with echo notice on phones. | "headphone check", "speakerphone" |
| Not wearing headphones | Crossed-out headphones glyph and label on a recorded guest tile when they answered no; visible to host, producers, and that guest only. | "No headphones", "Not on headphones", "echo risk" |
| Longest automatic join fade | Episode Settings cap (`0` to `200` ms in `5` ms steps; default `40` ms) bounding automatic join fades without shortening longer manual fades. | "Fade cap", "Max fade", "Join fade max", "Default join fade length" |
| Show other people's pointers | Per-browser Collaboration switch (on by default) hiding remote pointers over lanes/controls while keeping playheads and selections visible. | "Hide cursors", "Multiplayer cursors" |
| Let AI assistants apply edits without asking | Host-only AI assistants switch in Settings (off by default); when off, assistant edits queue in the Review Queue, and when on, they apply directly as undoable History steps. | "Agent review", "auto-approve", "trust agents" |
| Preparing video / N of M previews ready | Single video-monitor status line while building playable camera previews (or playhead-window previews when cache is full), without naming internal proxy/sprite file kinds. | "Build proxies", "Generating proxies", "Transcoding", "Rendering previews", "Optimized media" |
| Preview quality / 1080p preview / Full quality | Camera quality badge in the video monitor and phone preview, with "No video yet" or "No picture here" when absent. | "540p proxy", "Still frame", "Sprites", file names |
| Not in sync yet | Label for an unaligned camera directing the user to **Cameras** → **Sync**; while a sync job runs, states that cameras are being lined up instead of asking for Sync. | "Waiting for cameras to finish syncing" |
| Checking recordings for edits | Optional non-blocking Prepare progress for exact background audio checks, with Pause/Resume/Retry and accurate waiting states. | "Decode", "Profiling", "idle", "Ready" for unsuccessful checks |
| Camera shots | Timeline row under the ruler showing which camera angle is on screen at each moment. | "Program lane", "Filmstrip" |
| Picture (Edit) | Show picture panel above the Script (toggled with `Shift+V` or the eye menu); distinct from Video studio's monitor. | "Monitor" (that is the Video studio's), "viewer", "preview pane" |
| Lip sync / Check | Video-monitor control that shifts picture relative to sound on the current browser output, with an audible/visual beep-flash check. | "Lip-sync calibration", "A/V offset", "latency compensation" |
| Calm / Normal / Quick | Auto-director camera-switching pace options in Video **Program**, paired with shot-length and reply thresholds. | "Pace", "Min shot", "Interjection threshold" |
| Shows everyone | Switch on a wide-shot camera in Video **Cameras** used to cover cuts and break up long shots (`Wide` / `W`). | "Wide role", "Master shot", "Group shot" |
| Follows | Camera-to-person picker in Video **Cameras** and import; aligns the camera with that person's audio (`Needs sync` if their recording changes). | "Assign track", "Linked audio", "Source track" |
| Name of a camera | Editable camera field in Video **Cameras**; numbered automatically in labels when two cameras share a name, with conflict preservation on concurrent edits. | "Camera label", "Angle name" |
| New person | Import option under **Follows** that creates a new speaker track from the camera file's own audio. | "Extract audio", "Create track from media", "Demux" |
| Find (a camera file) | Per-file relink button in Video **Cameras** (with accessible person context) that searches host-chosen folders for a moved camera file. | "Relink", "Offline", "Reconnect media" |
| Find all missing files | Bulk relink button in Video **Cameras** when two or more camera files are missing, resolving against a chosen folder. | "Batch relink", "Reconnect all" |
| Adding camera files | Progress row in Video **Cameras** for copying or reading imported camera files with **Cancel** and completion/cancel status. | "Ingest", "Transferring", "Hashing" |
| Keep files | Camera import storage choice: **Automatic**, **Where they are**, or **Copy into the project**. | "Storage mode", "Reference", "Clone" |
| Play cameras at 1080p | Per-browser Settings › Video cache switch (off by default) to build 1080p playback previews; notes space cost and that exports are always full quality. | "Full HD mode", "High quality", "proxies" in the switch or its help |
| Previews (540p) / Previews (1080p) / Filmstrip pictures / Can be cleared | Storage breakdown rows in Settings › Video cache paired with **Clear unused cache** (originals, exports, and in-use previews stay). | "Edit proxies", "Local proxies", "Scrubbing sprites", "Pinned", "Reclaimable" |
| Previews of other episodes | Settings › Video cache row reporting preview disk usage across other episodes with **Clear previews of other episodes**. | "Global cache", "All workspaces", "Orphaned previews" |
| This shot / Whole camera | Crop scope selector in Video **Reframe** (shot override vs camera fallback), saved per change with position/zoom readout. | "cx", "cy", "Save framing" |
| Auto-frame all shots | Reframe action that crops shots around faces for **All cameras** or one camera, reporting framed counts and pinned/no-face/unreadable fallbacks. | "Batch reframe", "Smart crop", "Tracking" |
| Fill the frame / Show all of it | **Picture in the frame** aspect-ratio choice for cameras, shots, b-roll, and stills (cropped vs full picture with black bars). | "Fit", "Contain", "Cover", "Letterbox", "Pillarbox" |
| Play its sound / B-roll sound | Overlay checkbox in Video **Overlays** (off by default) enabling b-roll audio on its own **B-roll sound** track or re-syncing manually moved sound. | "Audio", "Extract audio", "Linked audio", "Embedded audio" |
| Make caption file | Video **Reframe** button writing an `.srt` file in the export folder (`9x16` suffix for non-16:9) with caption count and **Download** / **Show in folder**. | "Render captions", "Cues", "Digest" |
| Frame rate (video export) | Frame-rate choice in Video **Export** and per clip shape, saved per shape as one undo step. | "FPS", "Framerate", "Timebase" |
| One clip / All approved clips | Clip scope in Video **Export**, showing total count/duration and per-clip warnings on partial or cancelled batch exports. | "Batch export", "Render queue", "Bulk", "Jobs" |
| Row (video overlay) | Vertical stacking order in Video **Overlays** (`Row 1` at the bottom, higher rows above; phones use one row). | "Layer", "z", "Track" |
| Send to another video editor | Video **Export** deliverables for DaVinci Resolve (`.otio`) and Final Cut Pro (`.fcpxml`). | "NLE handoff", "Interchange" |
| Process new audio | Prepare action when new audio is added to an already-run episode; transitions to Review or Edit once finished. | "Run pipeline", "Reprocess", "Start" |
| Skip (a plan row) | Ephemeral one-run exclusion of a Prepare **Getting ready** row ("Skipped this time", undone with **Include**). | "Disable step" (that is the session switch in Advanced) |
| Skip for this episode | Persisted opt-out on an empty optional Deliver bench (Chapters, Listen link, Show notes and feed, Clips); does not block Export, and when content arrives it overrides the display while non-empty without clearing the saved skip. | "Disable", "Hide" |
| In this export | Deliver Episode file manifest listing written outputs; chapters wording reflects whether chapters are separate (`beta`) or embedded (`v1`). | Claiming the MP3 holds chapters before it does |
| Optional · … | State-driven one-line hint on an empty optional Deliver output (`Optional · helps listeners skip around`, `Optional · a link people can play`, `Optional · short clips to share`). | "Optional · a page to hear the episode" |
| Make link | Single button on the Listen link bench when no link is live and the export is current; creates and shows the link in place. | "Create link", "Generate link" |
| Export needs redoing | Episode file state line when an interrupted export altered audio after the last good export; gates Listen link creation until re-exported. | "Stale export", "Export corrupted" |
| Plays the 10:40 export · Update link | Listen link row state when a newer whole-episode export exists; **Update link** repoints the same URL with Undo. | — |
| Use clip | Deliver Clips button marking a clip idea for export ("Used"); distinct from **Keep** (do not cut). | "Keep" on a clip idea |
| Approve episode / Approved / Changed since approved / Re-approve episode (live review) | Informational live-review approval strip (`LiveApprovalBar`); invalidates to **Changed since approved** only when heard audio (`audio_basis`) or pinned `ReviewMixVersion` changes, never blocking editing or Deliver. | Bare "Approve" (collides with `ApproveEdits`), "Locked", "Signed off", "Blocked pending approval", "Approved" on Deliver clip ideas |
| Selected work finished | Neutral completion wording when requested steps finish; partial runs name only the operations that ran. | "Everything is ready", "All audio was transcribed" |
| Apply sound actions | Optional Prepare step (`apply_sound_actions`) under "Find suggestions" that applies suggested actions to non-speech sounds. | "Scan for sounds", scan-only wording |
| Audio tools | Bundled FFmpeg and FFprobe pair (`9.0.2` or later `9.x`). Missing or mismatched versions name the needed version (`setup.md` link in browser/source installs, reinstall copy on desktop/iPhone, no install prompt on unsupported devices). | "Download FFmpeg" in desktop setup, "Audio tools are unavailable", "unsupported" |
| Snapshot | Host-only named History bookmark ("Save a snapshot…") that persists across later edits without adding a step. | "version", "checkpoint" in UI copy, "save point" |
| Go back to this | History banner primary button making the previewed point current as one new undoable step (`Went back to "…"`). | "Restore", "Revert to version" |
| by Maya / by a guest / by AI assistant for Maya | Non-host author attribution shown to the host on History rows; host steps omit author and guests see no History names. | "share:…", "by link", "by unknown" |
| Return to now | History banner secondary button exiting preview with no project changes ("Back to now."). | "Cancel preview", "Exit history" |
| Viewing | History preview banner state (`Viewing: …`); editing commands wait with a prompt to go back or return to now. | "Previewing version", "Restore mode" |
| Review link | Asynchronous share URL for listening, commenting, and editing; stays active until the host chooses **Stop sharing**. | "a share link", "the share link", "your share link"; "share" alone when record rooms also exist (the verb "Share link" on Deliver's Listen link opens the device share sheet) |
| Pause sharing / Updates paused | Host control and guest header pill holding an unpinned live review link at a snapshot without revoking it. | "Freeze link" in host menu copy, "Link disconnected", "Locked" |
| The host paused updates / This link needs you to sign in again | Guest save-light/Needs-attention explanations when guest edits are kept locally while updates are paused or sign-in expired. | "Session expired" |
| Being edited | Calm highlight tag on unpinned live review links while the host holds an active edit range/selection; hidden on pinned or paused links. | "Locked by host", "Conflict" |
| Loading (a review link) | Guest loading state showing the episode title with "Loading…" when known from the page, or a plain grey block until loaded when unnamed; "Episode" is the guest's word. | "Loading project…", "Project" in a guest's header, a spinner, "Loading…" on the loading screen with no name beside it (the play control's own "Loading…" reason is fine) |
| Record over | Edit Action bar Record verb on selected words or a range (opens Record with a Replace target); playhead stays **Record here**. | "Re-record" |
| Record room | The live recording room and its lobby/session. | "session link", "call" |
| Guest link | Record-room link for a recorded participant. | "guest role" |
| Producer link | Record-room link for silent watch/listen (not recorded). | "producer role" — producer is a **link type**, not a review role |
| Looking in | Roster count line while someone has the producer link open without joining; names nobody. | "spectator", "lurker" |
| AI assistant | Role word beside an MCP client's name in People, faces, menus, and Commands and shortcuts. | "Bot", "Agent", "AI" |
| Guest ·3 | Server-assigned label for an unnamed guest (screen readers say "Guest 3"); Viewer/Commenter links show plain "Guest" for other guests. | "Anonymous", "Guest #3", "User 3" |
| Viewer / Commenter / Editor | Review-link roles, as in Google Docs. Pinned Viewer/Commenter links show the published copy (Commenter cannot suggest edits there); Editor edits live. | "producer" in the role dropdown; "suggester" |
| Play range | Commands and shortcuts action that plays the selected range (live mix on live links; prompts for a live link on published copies). | "Frozen range" in guest copy |
| MCP URL | Separate MCP server URL minted with a review link for an AI assistant, copied via **Copy assistant link** inside More. | "Agent URL", "agent link", "bot URL" |
| Connection address | Local URL on Connect agent pasted into an AI app; reports last-used time, never "connected", and is distinct from a review link's MCP URL. | "Agent URL", "connected", "online" |
| JSON configuration | Connect agent option (**Use a configuration file** → **Copy JSON**) as an alternative to pasting the connection address. | "Copy config", "Config file format", "Configuration (JSON)" |
| Allow AI assistants | Opt-in More-menu control that mints an MCP URL, paired with helper text "MCP URL for an AI assistant." | "Allow agent" |
| Take | One continuous recording pass. | "clip" for a recording pass |
| Lobby | Pre-recording staging state (guests see the Join sheet over the room). | "waiting room" |
| Land | Automatic ingestion of saved recordings onto the timeline after saving to project; failed lands show **Retry** in the Takes tray. | "save", "finalize" (a recording is "Saved to project"; Land places it on the timeline) |
| Stop take | Ends the active take for everyone in the record room (hold Record button or tap **Stop take** beside Resume, confirming once on keyboard/paused tap). | "End take", "Finish recording" |
| Start blocker | Inline reason listed under **Start** with its recovery button when Start is unavailable; an open unjoined guest warns instead of blocking. | a comma-joined list of bare names |
| Full-quality recording | Each participant's lossless local capture saved to the project ("Saving to project…", then "Saved to project"); "keeper" stays in code and schema only. | "keeper", "local keeper", "local recording", "local backup", "uploading" |
| Correction report | Read-only detailed report attached to a saved transcript correction step in History (**Show** / **Hide** / **Retry correction report**). | A new correction or Undo action |
| Save state | Shape-plus-colour status light (solid circle saved, ring saving, hollow circle waiting, square unreadable queue, dashed diamond unknown); **Needs attention** holds recovery text and actions. | "Synced", "Offline mode", "Autosave", "Error" |
| Undo waits for the save | Queued Undo/Redo pressed while a save is in flight ("Undo ready after save" / "Undo runs after save"); toast Undo runs only if its step is still latest. | "queued", "pending undo", "Wait for the current action to finish." on an Undo |
| Merged edits | Back-to-back cuts, deletes, or splits grouped into one toast with **Undo all** (`Undone: N cuts` once all are undone). | "batch", "group undo" |
| Undone toast | A toast whose change was undone updates to `Undone: …` (or bare `Undone.` for multi-clause text) with Dismiss only, returning only on Redo. | "Reverted", "Rolled back", a toast that keeps saying the edit happened |
| Quiet please | Three-second pre-first-take countdown ("Quiet please · 3") toggleable by the host in More as **Quiet please countdown**. | "pre-roll", "Go", a countdown that reads 0 |
| Room tone | A track's quiet ambient sound laid into cut gaps (falling back to a silent pad when absent); captured in Record from consenting mics lacking a bed. | "beat", "pad", a raw cause code such as `missing_seam` |
| Automatic reduction | Current-occurrence inspector for automatic audio reduction, rendered freshness, and saved choices. | A claim that stale rendered audio already reflects the saved choice |
| Restore original audio | Host choice to bypass one selected automatic reduction in a clip occurrence while retaining ordinary mutes and ignored words. | A source-wide restore or a promise to remove every mute |
| Refresh regions | Action to recheck an occurrence and clear the selected region before another Restore. | Silent retargeting of the previous selection |
| Undo Restore | Undo an acknowledged Restore only while its exact History head and project opening remain current. | Success or Undo for a queued, unconfirmed or no-op reply |
| Start | Clip inspector Scrub field setting exact episode-clock placement (drags preview, release saves). | Source start, which trims recorded audio |
| Track | Clip inspector track picker that moves selected clips across lanes at the same timeline position. | "source track" for the destination |
| Shorter / Taller / Reset panel size | Retired local editor-panel sizing controls (1 rem steps; not a project edit or History action). | A project edit or History action |
| Queue suggestion | One candidate tightening decision in the Review Queue. | — |
| Reading copy | Optional paragraph-style `readable.txt` transcript export in Deliver (distinct from timestamped TXT and Copy). | "Text" when the paragraph-style file is meant |
| Likely laugh | Queue suggestion hint (`Lower` when another speaker talks over it, otherwise `Leave`). | "Laugh detected", "filler:acoustic:likely_laugh" |
| Possible missed word | Queue suggestion hint for sound the speech recognizer hears as a word (`Leave` suggested so host bulk-apply keeps the audio). | "Missed word detected", "Rejected", "filler:acoustic:possible_word" |
| Seam diamond | 6 px diamond on the lane top edge at each seam (filled for a cut, hollow for a split); click selects, drag rolls. | "badge", "join badge", "edit marker" |
| Cut all | Bulk button on Review Queue groups and Find bar (`Cut all N`, or `Cut` for one item) with one-step Undo. | "Apply all", "Accept all", "Apply eligible" |
| Suggested action | Per-hit action (`Cut`, `Shorten`, `Lower`, or `Leave`) matching the Action bar/Edit Sheet verb; **Approve**/**Reject** stay for splits, mutes, chapters, ducking, and envelopes. | "Auto-fix", "Safe", "Eligible", "Approve" on a leave suggestion, "Kept" on a leave suggestion |
| Hold a word, then drag | Touch word-range selection gesture (hold until armed, then drag; moving before hold scrolls). | "long-press select", "drag to select" |
| Hold to choose between overlapping items | One-time touch coach tip beside the first ambiguous timeline tap teaching the hold that opens the target chooser. | "Long press to disambiguate", "Choose targets" |
| Tap an item, or tap away | Touch target-chooser caption after lifting without picking an item; copy calls each chooser chip an "item" ("chip" stays in code). | "Lift to cancel", "Tap outside to close", "Select a target" |
| N targets here | Touch target-chooser caption while nothing is under the finger or lifted (hidden from AT since the menu name carries the count). | "N items found", "Select one of N" |
| Pending edit | A proposed edit awaiting its decision (Cut/Keep, or Approve/Reject when it removes no audio). | — |
| Suggested cut | Accessible/UI name for an undecided cut (`Suggested cut 0.2 s, Filler word "um", 0:12`); never exposes operation, reason code, or author. | "Pending remove edit", "Removed:" on a suggestion, "host:range" |
| Pending cut | Undecided suggested action; Deliver reports how many an export leaves out (`N pending cuts are not in this export`). | "unapplied edits", "queued cuts" |
| Suggest cut | Propose a cut from the transcript. | — |
| Split | Cut a clip in two at the playhead, selected edges, or a held time (**Split here**). | "slice", "Blade cut" |
| Armed | Touch state after a long press picks up one timeline target for single-axis/intended drag until lift. | "grabbed", "drag mode" |
| Create menu | Menu opened by timeline long press, right click, or `Shift+F10` (`Split here`, `Comment here`, `Add chapter here`, `Record here`, `Add volume point`, `Paste`). | "context menu", "add menu" |
| Comment here | Create-menu item starting a comment draft at the chosen time (`comment.draftAt`). | "Add comment" in the create menu |
| Comment field | Comment input and **Post** button opened by `C`, **Comment**, or **Comment here**; closing resumes playback only if opening paused it and the user did not seek/preview. | "Comment mode" for the field; "composer" in UI copy |
| Comments (Record room) | Live room comments tab/sheet ("Comments", input "Add a comment", send **Post**); dock **Comment** drops a `"Marker"` comment. | "No notes yet"; "Notes open"; "Notes and takes"; "live notes"; "Guests see notes"; "take notes"; "Send note"; "session note"; "Notes land" |
| Comment time | Target time chip (`at 0:12`) pinned on open for hosts/commands/ranges, or following the playhead for guests until typed into. | "anchor" in UI copy; "Click the ruler" instructions |
| Audio removed / Live time chips | Badge on comments/mentions whose underlying audio was cut; standalone timestamps in comment text render as interactive **live time chips** that track timeline edits. | "Broken anchor", "Deleted audio", "Orphaned comment" |
| Split at playhead, Select a range | Command labels from the capability catalog (`shortLabel` only where declared). | "Tool", "Blade tool", "Comment mode"; "Cut at playhead" for Split at playhead |
| Needs attention | Review queue group (`NEEDS_ATTENTION`) for unsent edits, conflicts, and unreadable queues across host and guest shells. | "Attention", "View attention details" |
| Status sentences | Sentence-case status/Activity text ("Mix finished", "Pipeline is running"); failed jobs append host-safe `plainError` without paths or IDs. | "Pipeline: error", "Pending: 2", raw refusal text on a chip |
| Ripple | Edit mode that shifts later clips across all dialogue tracks (plus inserted segments between talk) to close or open time; wave icon mark. | "ripple trim mode", "shift", "shuffle", "magnetic" |
| Leave a gap | Edit mode leaving silence or pasting over without shifting later clips; broken-flatline icon mark. | "Leave gap", "gap mode", "lift", "non-ripple" |
| Solo on | Global corner/status button (`Solo on · Clear solo`) shown while any track is soloed; solo is listen-only. | "solo mode", "solo active" |
| Implied mute | Track silenced locally because another track is soloed; dashed M and identity stripe show it is never saved. | "auto-muted", "muted by solo" |
| No mix yet | Unavailable full mix; hosts see automatic rebuild states (**Updating mix**, **Couldn't update mix**, or **Mix out of date** when paused) while live guests see **Mix out of date** without a Refresh action (except Editors). | "No preview", "No premix" |
| Shared audio unavailable | Live-review alert when shared host audio is damaged and no fresh manifest exists ("Shared audio unavailable. Ask the host to check the link." with **Retry**). | "Proxy artifact is incomplete or damaged" |
| Split speakers | Prepare panel splitting one multi-person track into 2–8 tracks (user-chosen count, optional **Voice sample**, **Find voices** preview, **Apply split**, one Undo); overlapping stretches play once. | "diarize", "separate speakers", "demix", "unmix" |
| Move to {speaker} | Host-only undoable range action moving a span from one speaker-split track to a sibling track. | "reattribute", "move clip", "swap speakers" |
| Merge {speaker} into {speaker} | Host-only undoable action in a Source card's More menu merging a duplicate speaker track into another. | "join lanes", "combine", "collapse", "reattribute" |
| Overlapping speech | Two or more people talking at once in a split; previewed in **Split speakers**, and once split plays once on the loudest speaker's track because Studio does not pull it apart. | "crosstalk" and "bleed" in UI copy (bleed is microphone leakage, a different thing) |
| Voice sample | Optional short source-time span in **Split speakers** with **Hear sample** to distinguish voices before **Find voices**. | "enrollment snippet" in UI copy |
| Export (a mix or a selection) | In-place render of the mix or a selected range ("Unmastered export"; command **Export full mix**). "Bounce" stays developer-only. | "Bounce" or "export mix" in UI copy |
| Editable DAW session | Portable ZIP of editable tracks, clips, and source audio for another editor. | “Master” for an editable timeline |
| Deliverables | Mastered export set. | "final export" |
| Part name | Optional filename stem for a Part export (defaults to next Part number; prompts **Keep files** / **Replace files** on conflict). | "File path" |
| Project default | Deliver loudness option using the project's configured master target. | "Podcast" for the configured default |
| Unavailable export format | Previously chosen format missing from the current catalog; kept checked and removable with an "unavailable" label until removed. | Silently removing the choice or exporting only the remaining files |
| Named loudness export | Separate audio export using Podcast, Broadcast, or Streaming loudness, labeled with the chosen preset. | "Master" for a named result |
| Stop sharing | Immediately revokes a review link (with toast Undo for the server's window; review links never expire on their own, except via CLI expiry). | "delete link" |
| End room | Shuts down a record room (Record header stops/saves live takes and confirms if live or occupied; Invite ends earlier rooms immediately with server-window Undo). | "close room" |
| Online sharing | Making host links reachable online via relay when configured, without exposing relay/tunnel/CORS internals in UI copy. | "tunnel", "relay", "host token", "relay URL", a CLI command in UI copy |
| Guests can open your links | Online sharing connected status. | "Online", "Connected" as a bare label |
| Reconnecting… | Online sharing retry status ("Trying again in N s"; static clock under reduced motion). | "Tunnel reconnecting", "Guests see Host offline" |
| Not reachable online | Online sharing configured but failing or refused. | "Offline", "Host offline", "Tunnel failed" |
| Sharing setup needs attention | Safe guest request-failure copy when the host's share registry fails privacy permissions; never exposes paths or `chmod` to guests. | "internal error", "registry", "permissions", a raw path or `chmod` line |
| Review files need attention | Safe guest copy when host review files fail privacy permissions; never exposes paths or `chmod` to guests. | "internal error", "permissions", "staging", a raw path or `chmod` line |
| Isn't available right now | Fixed safe guest/API refusal copy when host media or project is missing (and safe fallback when an error would leak a host path); never exposes paths or folder names. | "not found", "missing", "internal error", a raw path |
| This published version isn't available | Cover shown for a pinned review/Listen link whose published version cannot open, keeping the link and saved guest text intact. | “This link doesn't open anything”, “snapshot”, a file path |
| Online sharing is off | Neutral status when configured online sharing is stopped (hidden when unconfigured; Record room cards note LAN-only reach). | "Offline", "Disconnected" |
| Video will soon pause / Video is paused for guests until next month | Host notice for monthly review-video bandwidth cap; guest video shows "Video paused to save bandwidth; audio continues unaffected." | "bandwidth", "quota", "budget", "relay", a number of gigabytes |
| Online sharing is limited | Non-error status with **How to fix** when too many links are open or the monthly allowance is reached. | "Quota exceeded", "Throttled", "Tunnel limited" |
| Can't check online sharing right now. Trying again. | Neutral Invite-sheet status after status read failures (immediate on initial read, or after two consecutive failures); clears on recovery. | "Tunnel status unavailable", "Failed to fetch", "Offline" |
| Online sharing is unavailable right now | Status with support link when the sharing service disabled online sharing for this host; guests see host-offline. | "Banned", "Revoked", "Blocked", "Access denied", "Your access key was revoked" |
| This link is paused for now | Guest cover when a host's monthly sharing allowance is reached (never names the host's allowance or computer; record links stay active). | "Quota exceeded", "Bandwidth limit", "Over limit" |
| This link is shared through ShareCut | One-time-per-session guest notice for links from older ShareCut versions the sharing service cannot verify. | "Warning", "Untrusted", "Unverified host", "Proceed at your own risk" |
| Can't reach the host | Status on an already-open review page after two failed requests while the device is online; never guesses the host is asleep. | "Host offline", "Server unreachable", "Network error" |
| You're offline | Review-link cover when the device itself reports offline, auto-opening when back online with **Try now**; never names who or what is down. | "No internet", "You are offline", "Network error", "Your connection dropped" |
| Waiting to send | Guest offline-queue state for edits/comments/trims/fades kept locally until synced or cancelled (**Don't send**); refused items hand back text in **Needs attention**. | "Queued comment", "Pending comment", "Saved offline" |
| Not kept on this device | Guest save-light warning when browser storage is blocked or full (never shown to hosts). | "Storage error", "Quota exceeded", "Offline mode" |
| Episode can't be found | Host first-read failure cover naming the episode (never its path) with **All projects** and **Try again**. | "not found", "file missing", a raw path |
| Open other path errors | Cause-specific Home **Open other…** / **Open project…** path errors and moved-card guidance without exposing raw server errors or paths. | "invalid path", "no such file or directory", "not a directory", a raw path |
| Episode can't be read | Host cover for a damaged project file with **All projects** and **Try again**. | "corrupt file", "parse error", a raw path |
| Episode in use | Host cover when another process holds the episode ("Something else is using this episode for a moment." with **Try again**). | "lock timeout", "locked by another process" |
| ShareCut isn't answering | Host cover when the local server does not respond ("ShareCut isn't answering. Check that it is still running on this computer." with **Try again**). | "server error", "connection refused" |
| Episode saved by a newer version | Host cover for `project_version_newer` offering **All projects** only (no **Try again**), hiding raw version/server strings. | "format", "project format", "Internal Server Error" |
| Episode in a format ShareCut doesn't read | Host cover for `project_version_unsupported` with **All projects** and **Try again**. | "damaged", "unsupported version", "project format" |
| Support reference | `R-XXXX-XXXX` receipt in Help after relay report acceptance (**Copy reference**), omitted for local-only exports. | "report ID", "idempotency key", "status token" |
| Copy issue link | Help button copying the published GitHub issue URL alongside **Open published issue**. | "Copy report ID", "Copy diagnostics link" |
| Send when online | Explicit opt-in button in Help → Report a problem saving reviewed diagnostics locally for up to 7 days when offline/unreachable; never automatic. | "Auto-queued", "Upload scheduled automatically" |
| Reports (Help) | Help menu row and view tracking offline saved reports and recent receipts (`Saved on this computer`, `Sending`, `Report received`, `Published`, `Could not confirm submission`, `Needs attention`, `Expired`, `Cancelled`). | "Outbox queue", "Debug queue" |
| Couldn't open the episode | Generic host first-read error cover directing the user to **Try again**, **All projects**, or Help → **Report a problem**. | "internal error", "Internal Server Error", a guess about a newer version |
| Diagnostics couldn't be exported | Cause-specific failure message for Help diagnostics export (disk space, server unreachable, or generic retry), never raw server text. | "disk full", a path, "Internal Server Error" |
| Commands and shortcuts | Dialog (`/` button and menu entries) that searches/runs commands, remaps keys, and holds Help/Gestures. | "command palette" in UI copy; "Palette"; "Search commands and people"; "Shortcuts and gestures" (the Home Help row's old name) |
| Word list | Episode spelling list in Prepare (**Help the transcriber**), populated explicitly via **Add to word list** and applied by **Apply to transcript** as undoable History steps. | "learned rule", "custom dictionary", "glossary entry" |
| Storage | Host-only Settings sheet for where an episode's originals live (**On this computer** or **On this computer and in your bucket**) and bucket configuration. | Cloud sync, backup, offload |
| Bucket | User-owned S3-compatible bucket (R2, B2, S3, NAS) storing verified copies of episode originals (**Connect a bucket**; secret keys never redisplayed). | Cloud account, profile, remote, BYO (in UI) |
| Originals | Raw recordings and imported audio before edits or renders; copied to a connected bucket and managed via **Copy now**, **Check copies**, **Free up space…**, and **Get originals back**. | Source files, masters, assets |

Why this matters: Surface 2's audit found users confusing producer
(a record-room link) with the review-role dropdown — the table above
is the fix, enforced in copy review.

### Decision: ShareCut is the wordmark and ShareCut Studio the product name

<!-- decision
id: D-sharecut-names
status: accepted
date: 2026-10-21
decided-by: calebn
evidence:
- Owner: "We settled on ShareCut for the visual wordmark and ShareCut Studio as the full product name"
- #1923
manual-review: the reviewer of user-facing copy checks the name used
-->

The visual wordmark reads ShareCut. The full product name is ShareCut Studio.

## Control placement rules

- **Bottom zone is for doing; top zone is for knowing.** Primary and
  frequent actions live in the bottom easy-reach zone; the top is
  reserved for titles, status, and infrequent controls. (Surfaces 1,
  3, 5 — Desktop uses visible transport Undo, Redo, Zoom out, and Zoom in
  under the owner decision in #1326.)
- **One primary action per view.** If two buttons compete, one of them
  is not primary — demote it. (Surface 3 bulk approve/reject.) Bulk
  approval follows [UI philosophy § 1](ui-philosophy.md#1-show-and-undo-every-automated-change):
  it applies to a reviewed pass, skips low-confidence items until a
  person reviews them, and is undone by one pass-level control near
  the result.
- **Danger gets distance.** Destructive actions are never adjacent to
  safe ones in a cluster: separate row, right-alignment with a
  divider, or an inline two-step confirm — pick one per surface and
  be consistent. (Surfaces 1, 2, 3, 5.)
- **Gated actions are disabled with the reason in place.** Never a dead
  click, never a surprise error after the round trip. `Button`,
  `ToggleButton`, and `CommandButton` omit native `disabled` and pass
  `disabledReason` (what is missing and what to do): the control renders
  `aria-disabled`, stays in the Tab order, exposes the reason as its
  accessible description and tooltip, and ignores clicks and form submits
  (`selfWait("...")` keeps native `disabled` only for a short wait the
  control's own press caused; inputs and selects stay native). When touch
  users need the reason without hover/focus, render the visible note with
  `useDisabledReasonNote(reason)` (`gui/web/src/ui/disabledReason.tsx`).
  A gated control keeps keyboard focus while releasing pointer focus on
  click (except `role="menu"` rows, which stay focused so the menu stays
  open, and `aria-busy` controls). Dense transport controls (Undo/Redo)
  stay focusable and announce their gate via status toast and screen
  reader rather than shifting layout with an inline note. (Surface 1.)
- **Mutually exclusive states get one contextual control.** Pause and
  Resume are one button that flips; never two buttons with one
  permanently disabled. (Surface 1.)
- **Dialogs become bottom sheets on phones**, with the primary action
  pinned to the bottom bar. Centered modals with mid-dialog actions
  and a 24px top-corner Close are a desktop pattern. (Surfaces 1, 2.)
- **Only offer actions that can succeed.** If the backend would reject
  it, the UI doesn't offer it — it explains what to do first.
  (Surface 1: Land gating.)

### Decision: Keep desktop history and zoom controls in the transport

<!-- decision
id: D-desktop-transport-history-zoom
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1326 owner decision https://github.com/calebn/sharecut-studio/issues/1326#issuecomment-6151053529, add visible Undo, Redo, Zoom out, and Zoom in to the desktop transport
enforced-by:
- gui/web/src/stage/edit/EditCorner.test.tsx::zooms through view.zoomIn and view.zoomOut
- gui/web/src/stage/frame/StageFrame.test.tsx::keeps Undo and Redo focusable with their reason when the history has nothing to move
-->

Desktop keeps **Undo**, **Redo**, **Zoom out**, and **Zoom in** visible in the
transport, including when its labeled chrome collapses. History actions follow
edit permissions and availability. This placement follows the owner's desktop
choice; phone and tablet keep their existing editing rail and compact inspector.

## Progressive disclosure rules

- **Surface the right controls at the right time.** Record-room
  creation lives where the user discovers they need it (Record stage
  empty state), not only in Share; link revocation lives in Share
  where links are managed. (Surfaces 1, 2.)
- **Every empty state ships with its recovery action.** No dead-end
  copy, no "go do it elsewhere" without a button that does it.
  (Surfaces 1, 6.)
- **Selecting something must offer actions.** A selection that yields
  no inspector, no toolbar, and no menu entry is a bug, not an edge
  case. (Surface 4: transcript range selection.)
- **Every capability is reachable on every shell that supports it.**
  If it ships on desktop, it has a touch path: Suggest cut, zoom, and
  the overflow menu must all be reachable on phone and tablet. It may
  sit one deliberate action away, as UI philosophy § 4 asks for
  multitrack, effects, and render options. A shell leaves a capability
  out only by a documented product decision in
  [gui-mobile.md](gui-mobile.md), never by omission. (Surfaces 3, 4, 5.)
- **Frequent actions have a direct control.** Menus are shortcuts, not
  the only path, for frequent actions: those belong in the main UI,
  such as the Edit corner or the bottom zone. Infrequent actions may live
  only in More or the overflow menu, as long as that path exists on
  every shell. (Surfaces 3, 5 — Apple HIG.)
- **Defaults are opt-in (least privilege).** A control that mints
  externally visible artifacts, such as "Allow AI assistants" minting an
  MCP URL with a review link, starts OFF. The consequence must be disclosed
  adjacent to the control so the opt-in is informed. Its helper text must
  be the control's accessible description.
  (Surface 2; maintainer decision 2026-09-21: MCP stays opt-in.)

## Empty states

Pattern: **what** (one line) + **why it matters** (only if not
obvious) + **the recovery action as a button**. The action is part of
the empty state, not a separate discovery task. Keep the voice consistent:
`"No {things} yet"` + recovery action. (Surface 6)

- Do: "No tracks yet. Import audio adds one dialogue track per
  file." [Import audio]
- Do: "No record room yet. Creating one copies a guest link you can
  send." [Create record room]
- Don't: bare "No comments in this filter." with no path back to the
  unfiltered list.

## Errors and confirmations

### Decision: Explain what went wrong and how to continue

<!-- decision
id: D-actionable-errors-and-waits
status: accepted
date: 2026-10-17
decided-by: calebn
evidence:
- #1444 qualified beta acceptance, with unexplained controls and the shared error boundary tracked in #1686
enforced-by:
- gui/web/src/ui/Button.test.tsx::describes a disabled button by its reason
- tests/test_gui_host_error_codes_c.py::test_guest_internal_error_is_generic_and_coded
enforcement: pending #1686
-->

Use the same plain words for the same failure. Explain the next step
without exposing exception text or internal details. An unavailable action
must explain why and how to make it available, even on a touchscreen.
When waiting is enough, show what is in progress and restore the action
automatically when the wait ends.

### Messages and confirmations

- **Stale previews and edits require a visible reason and refresh/retry.**
  Never overwrite silently against changed state (for example, stale Insert
  segment previews offer **Refresh preview**, and stale fade/join saves name
  what changed without applying).
- **Destructive confirmations use `askConfirm` (`AskDialog`) with
  `Button variant="danger"` last — never `window.confirm()`, `alert()`, or
  `prompt()`.** Keep the safe option first and focused, hold app shortcuts
  while open, and use `ui/InlineConfirm` inside an already-open `Dialog`
  instead of stacking modals (Escape cancels the inline confirm before
  closing the dialog). (Surfaces 2, 5, 6.)
- **Server-undoable revocations act immediately with toast Undo; live-take
  revocations save and confirm.** Invite's **Stop sharing** and earlier-room
  **End room** act immediately and offer Undo for the server's window, whereas
  the Record header's **End room** stops and saves any live take and asks
  first when a take is live or guests are connected. (Surfaces 2, 5, 6.)
- **Confirm copy names the target and the consequence** in plain terms:
  `"Remove the reference track? [Keep track] [Remove track]"`. Never show a
  raw token or ID. (Surface 2.)
- **Feedback must be visible, not screen-reader-only.** Route status
  announcements through `announceStatus` (`feedback/FeedbackToast` over
  `ui/Toast`, or inline inside a compact inspector without covering fields)
  so visible text and the shell's single live region stay aligned. Pass
  `{ toast: false }` only where a persistent control already shows the
  state or the open Invite status line displays copy confirmations.
  Errors pass `{ tone: "error" }`, name what failed and the next step, and
  never expose paths, environment variables, or IDs. (Surface 6.)
- **A press answers at once, and a long one says it is working.** Make the
  action fast first. Work that stays slow shows in-place status and elapsed
  time past 2 s, with no fake percent unless the host reports a real total
  ([progress.md](progress.md)); long jobs keep a persistent row or a running
  toast with Cancel.
- **Destructive list actions get toast-with-undo.** Pass
  `{ undo: replyHistoryHead(reply) }` to `announceStatus` so the toast Undo
  targets the exact recorded history step and clears once history moves.
  An Undo/Redo pressed while this tab's own save is still in flight waits
  for that save ("Undo ready after save" / "Undo runs after save") rather
  than acting dead or undoing the wrong step, and server refusals replace
  the toast with the refusal reason. (Surfaces 3, 4.)
- **Failed loads and hung servers show cause-specific fixed copy.** Never
  surface raw server responses, exception strings, or internal paths; keep
  **Try again** focusable on recoverable covers and offer **All projects**
  for host navigation recovery.
- **Form errors are wired, not just shown.** `Field` owns `aria-describedby`
  and `aria-invalid` for `InlineError` via its render prop. Errors caused
  by direct user action are assertive (`role="alert"`); loaded or background
  errors use `origin="state"` (`role="status"`) and speak only once on
  arrival. (Surface 6.)
- **Heavyweight actions get a dialog or stage progress row, not a bare
  menu item.** Long exports use Deliver's foot with progress and Cancel
  rather than a single menu tap. (Surface 5.)

## Copy patterns for buttons and links

- **Verb-first labels.** "Create link", "Copy guest link", "Stop
  sharing", "End room", "Open Record stage", "Import audio". Never
  "Click here", never a bare noun that hides the action.
- **Decision actions first.** In action rows, the actual decisions
  lead: Apply / Skip before Preview / Go to. Most-likely-first in
  menus too. (Surfaces 4, 5.)
- **Menus: grouped, ordered, short, single.** Related items grouped
  with separators; most frequent at top of group; destructive last;
  no duplicated paths to the same action in one dialog; the overflow
  "Project" section keeps New / Open, then Export actions, then Share /
  Record room, with Help under View. Phone Listen hides keyboard hints
  and keeps timeline-only actions in the Timeline menu. (Surface 5 —
  Apple HIG menu grouping.)
- **Announce what happened + what changed:** "Review link created and
  copied", "Record room ended", "Exported 3 files". The toast text
  and the `announceStatus` text are the same string. (Surface 6.)

## Why lines on suggestions

Each suggested edit can carry one plain sentence saying why it is suggested (`edits/tighten_hits.py`, sent as `pending_edits[].why`). It states only what the suggestion's own record shows, in words a listener would use, and never a detector, score or reason code. It makes no claim the server did not measure: no "reads the same without it", no "nobody talks over it". When `pending_edits[].why` is `null`, the card omits the line. See [Pending edit `why`](gui-integration.md#pending-edit-why) for the author gate, reason parsing, and provenance limits. `{Name}` is the speaker's name; with no name known the line drops it ("“{word}” is said twice", "A word is cut off and said again", "A phrase is repeated"). A repeated word or a name longer than 24 characters is cut with an ellipsis.

| Kind | Line |
|------|------|
| Filler word | Filler word |
| Pause | A {gap} s gap |
| Repeated word | {Name} says “{word}” twice |
| False start, cut-off word | {Name} cuts off a word and says it again |
| False start, repeated phrase | {Name} repeats a phrase |
| Laugh | Might be a laugh; listen before cutting |
| Possible missed word | Might be a word the transcript missed; listen before cutting |
| Unclear sound | An unclear sound; listen before deciding |

## Mobile ergonomics checklist

Apply to every PR that touches `gui/web`. Each item traces to an
audited finding.

- [ ] Primary and frequent actions are in the bottom reach zone; the
  top holds titles/status/infrequent controls only.
- [ ] Every interactive target is at least 44 CSS px (`2.75rem`), or
  has invisible hit-area expansion (`::before`/`::after` slop) on
  coarse pointers (shared `.ui-control` rules in
  `gui/web/src/styles/partials/ui.css` apply `--touch-min`). Token floor:
  `--tap-min` ≥ `2.75rem` (currently `1.5rem` in
  `gui/web/src/styles/theme/brand-tokens.css`; #1032 tracks full coverage).
- [ ] Dense canvas targets (envelope points, edges of short clips, pending
  handles) may draw smaller than 44 CSS px only through the dense-target
  pattern: invisible hit-area expansion toward 44 px where room allows,
  nearest-target resolution with a chooser when crowded (#1051), 44 px
  inspector field/nudge equivalents so no edit requires a precise drag,
  zoom/magnifier support, and keyboard stepping (WCAG 2.5.5, 2.5.7, 2.5.8).
  Enforced on coarse pointers by `gui/web/e2e/touch-floor.spec.ts` and
  `gui/web/e2e-compat/reachability-sweep.spec.ts` (`DENSE` exemptions). Documented
  exceptions are: canvas dense targets (`.fade-corner`, `.trim-handle`,
  `.track-headers-well`, `.pending-hit`, `.pending-handle`), timeline markers
  (`.sys-marker-hit`), inline transcript words (`.sys-script-word`; speaker/time
  buttons and transport seek stay 44 px), the 24 px timeline ruler (`DENSE`),
  and tablet status chips (whose tab strip carries the same actions). Any new
  exception must be documented there and here (#1422).
- [ ] No hover-only, mouse-only, or double-click-only path for any
  core flow; drags and gestures use pointer events.
- [ ] Dialogs render as bottom sheets on phone viewports; primary
  action pinned to the bottom bar; Close has a 44px target.
- [ ] Every pointer action has a keyboard path (real `<button>`s, not
  handler-spans; visible focus).
- [ ] The feature is reachable in all three shells (phone / tablet /
  desktop) — check the Project menu, the eye popover, and the tool
  strip, not just the desktop layout.
- [ ] Mutations offer local undo or toast-with-undo; undo is reachable
  near the action, not only in History.
- [ ] Empty states include the recovery action; error states name the
  fix.
- [ ] No `window.confirm()`, `alert()` or `prompt()` (lint rejects
  them); destructive actions ask with `askConfirm` (or `InlineConfirm`
  inside an open dialog) with a `danger` action and consequence-naming
  copy, spatially separated from safe actions.
- [ ] Copy uses the Terminology table verbs-first; no raw tokens/IDs
  in user-facing strings.

## Governance and discoverability

**Canon.** This document lives at `docs/communication-philosophy.md`
and is the single source of truth for voice, terminology, control
placement, and ergonomics. The [UI philosophy](ui-philosophy.md) wins
where the two overlap. It is linked from:

1. `AGENTS.md` and `gui/web/AGENTS.md`; the
   `user-facing-copy-and-controls` rule lives in
   [`contracts/docs-sync.json`](../contracts/docs-sync.json).
2. `docs/contributing.md` — frontend PR checklist.
3. `README.md` — Documentation list.
4. `ux/` onboarding pack — linked from [`ux/README.md`](../ux/README.md)
   and the UX brief. This document is a trigger of the `ux-pack` gate
   rule in `contracts/docs-sync.json`, so a change here fails CI
   unless the pack is updated or the rule is waived.
5. `.agents/rules/gui-styling.md` — target size and placement.

**Enforcement.**

- PR checklist item (in `docs/contributing.md`): "User-facing copy and
  control placement follow `docs/communication-philosophy.md`
  (terminology table, placement rules, mobile checklist)."
- `gui/web/.oxlintrc.json` sets `"no-alert": "error"`, rejecting
  `alert()`, `confirm()`, and `prompt()`.
- `scripts/check_terminology.py` (ratchet in `tests/terminology_baseline.json`)
  fails on new multi-word `"Never say"` phrases in `gui/web/src/`.
- `tests/test_why_lines.py` pins the `## Why lines on suggestions` table
  to `edits/tighten_hits.py`.
- `gui/web/src/test/a11y.ts` and `make test-web-e2e` run axe checks;
  `gui/web/e2e/touch-floor.spec.ts` checks coarse-pointer 44 px floors.
- The `user-facing-copy-and-controls` docs-sync rule is advisory; copy
  review keeps the Terminology table current.
- Deviations from "never" rules (`window.confirm()`, sub-44px targets
  outside the dense-target pattern) require explicit maintainer sign-off
  recorded in the PR.

**Evolution.**

- Rule and terminology changes come as PRs against
  `docs/communication-philosophy.md` approved by the maintainer (`calebn`).
  When a rule changes, update the checklist and `ux/` (or waive `ux-pack`
  when UX-facing onboarding is unchanged) in the same PR.
- If a change conflicts with the UI philosophy, call out the conflict in
  the PR for a decision and record the outcome in § Reconciled with
  ui-philosophy.
- Keep the Changelog section short: note only rule or policy changes
  (date, rule changed, motivating issue), not per-PR feature copy
  descriptions.

## Reconciled with ui-philosophy

### Decision: This guide is canon; the UI philosophy wins on conflict

<!-- decision
id: D-communication-guide-canon
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #80 owner: "Land the communication draft below as written."
- #80 owner: "Where it conflicts with the published `docs/ui-philosophy.md`, the published doc wins."
- #1025: "each conflict is resolved explicitly in the PR. Owner reviews the PR."
- #1038 owner review approved it, keeping "MCP URL", renaming keeper to "Full-quality recording", and allowing a dense-target exception to 44 px
enforced-by:
- docs-sync: ux-pack
- docs-sync: user-facing-copy-and-controls
manual-review: the owner reviews each PR that changes user-facing copy or controls against this guide (contributing.md PR checklist)
-->

The draft in issue #80 landed as written except for these conflicts with the
[UI philosophy](ui-philosophy.md). The owner decided on 2026-10-06 that the UI
philosophy wins each one.

1. **Rule status.** Binds new and changed work; makes no compliance claim
   about existing surfaces (tracked in surface issues #1026–#1032).
2. **Precedence.** Canonical for voice, terminology, placement, and
   ergonomics; UI philosophy wins on overlap, and new conflicts go to PR
   review.
3. **Menu-only actions.** Only frequent actions require a direct control;
   infrequent actions may live in More or overflow menus.
4. **Capabilities per shell.** Capabilities may sit one deliberate action
   away, and a shell omits one only by a documented decision in
   [gui-mobile.md](gui-mobile.md).
5. **Touch target floor.** 44 CSS px (`2.75rem`); dense canvas targets
   use the dense-target pattern.
6. **Bulk approval and undo.** Bulk approval applies to a reviewed pass,
   skips low-confidence items, and uses one pass-level undo.

Additionally, links never expire and are revoked manually (#1027). The port
aligned references with the repo (`ux-pack` in `contracts/docs-sync.json`,
PR checklist in `docs/contributing.md`, `Button variant="danger"`, and
`Field` / `InlineError` wiring in #1031).

## Changelog

- 2026-09-21 — Initial draft from the 6-surface interaction audit (#80).
- 2026-10-06 — Landed as canon (#1025, #1038): reconciled with UI
  philosophy, settled MCP URL, Full-quality recording, and dense-target
  exception.
- 2026-10-13 — Keep desktop Undo, Redo, Zoom out, and Zoom in visible in
  the transport (#1326).
- 2026-10-17 — Added `D-actionable-errors-and-waits` decision (#1444).
- 2026-10-19 — Split interaction-wiring ownership into
  [interaction-system.md](interaction-system.md).
- 2026-10-20 — Enforced coded domain refusals (`X-Sharecut-Error-Code`,
  `scripts/check_coded_errors.py`, #1810) and catalog command labels
  (#1794).
- 2026-10-21 — Added `D-sharecut-names` decision (#1923).
- 2026-10-28 — Added `## Why lines on suggestions` pinned by
  `tests/test_why_lines.py` (#2293).
- 2027-01-02 — Condensed per #6999: removed code-retelling prose and
  per-PR feature log entries while preserving all terminology rows,
  `"Never say"` phrases, rules, checklists, and decisions.
