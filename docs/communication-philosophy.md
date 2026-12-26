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
  - Do: "Room ended." with Undo for the window the server gives (see
    Errors and confirmations); while a take could be lost, End room in
    the Record header stops and saves it first
  - Don't: "Stop sharing coolname-xyz?" — tokens and IDs are
    addresses for machines, never labels for people. (Surface 2)
- Pair every problem statement with its fix.
  - Do: blockers as a list under the Start button, each with its fix
    action ("Storage check failed" → "Retry storage check"). (Surface 1)
  - Don't: a comma-joined wall of blockers far from the button they
    gate. (Surface 1)
- Teach in the empty moment, then get out of the way.
  - Do: "No tracks yet. Import Audio adds one dialogue track per
    file." (the Edit stage's empty session — the pattern to copy)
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
| Camera video (ended record session) | What became of a guest's camera video, as lengths on the ended session card: "24:00 saved, 5:00 still to arrive", then why some waits or was not kept. | "Segment", "Staged", "Refused", "Purged", "Ledger" |
| Your video is in the project (guest camera panel) | The host's project holds every video piece this page sent. Once the browser has deleted all its copies it adds "The copy on this device was removed to free space." Until the project holds every piece the line reads "Your video has been sent." When the room page learns that the host holds a piece but could not add it, then once the page has read the device and nothing else is being sent, held or stopped the line reads "Some of your video was sent but isn't in the project yet. It is still on this device." | "Landed", "Reclaimed", "Kept", "Segment" |
| Recovery status (ended record session) | Per-participant upload/landing state on an ended session card in Record: **Incomplete** (consented takes not received yet), **Sending** (guest upload in progress; page must stay open), **Received** (audio placed on the timeline and nothing of theirs waiting), **Takes received** (their takes are in; room tone of theirs is not saved yet), **Room tone waiting** (only room tone of theirs is waiting, and they have no take on the timeline), **Not confirmed** (a recording in temporary storage cannot be opened and they owe nothing it could be), or **Needs attention** (a recording is held back by partial audio already placed or a closed pickup; or, for a person otherwise received or not recorded, a take in temporary storage needs the host, arrived or not, as does room tone there when they have no take on the timeline). **Copy recovery link** copies the guest-reachable URL plus instructions to open it in the same browser and device and keep the page open; **Revoke link** ends an active link. **Review** opens **Add alongside** and confirmed **Replace** with a note that late audio lands at the session's original timeline position. When someone on an ended session goes from incomplete, sending or not recorded to `received`, Studio announces "Recording received from {Name}." anywhere, or "Takes received from {Name}." while their room tone is out; nothing when the pill then reads neither, and nothing for someone who needed attention. A take held from the guest inbox, with no line of its own, reads Incomplete with "1 take arrived but ShareCut hasn't finished adding it to the timeline." A take only partly in reads "Part of take {n} not received yet." | "Orphaned upload", "Re-ingest", "Force overwrite", "Pending sync" |
| Open episode after Move | In Settings **Saved in**, "The episode moved." describes the **Open episode** button when the previous page is still open. The row shows the new folder, and the button opens the episode in that folder. | — |
| Remove from list | What a Recent card's quiet Remove button, the swipe and the card menu do: takes the card off Home; the episode and its folder stay where they are. On a moved card the visible label is "Remove from list" and its accessible name adds the episode name ("Remove from list, {name}"); the polite status reads "Removed from list: {name}." | "Delete episode", "Forget project", "Remove episode" |
| Playback speed | The listening speed on this device: 1×, 1.25×, 1.5× or 2×, from the player's speed button or **Shift+.**. It is kept on this device only, never saved in the episode, and exports are unchanged. It also sets how fast timeline playback and play-until auditions play on host episodes and live-episode links (voices stay at natural pitch); source-preview Hear, seam Hear and selected-range Hear stay at 1×. K or Space return to it; L plays at it and then steps to 2× and 4×; J plays in reverse at -1×, -2× and -4×. While following someone the button says "Following Name. Speed follows them." On a live episode or link in a browser that cannot keep pitch natural, playback stays at 1× and the button says "Playback speed isn't available in this browser." | "Tempo", "Rate", "Time stretch" |
| Download all | Deliver's filled button (today beside the export files; in the spec, the list foot or phone dock) after a finished, current browser export. It downloads one ZIP of every current audio, transcript, chapters and feed file, and its name says the count and size ("Download all 6 files, 3.1 GB"). Disabled with "Exporting now." while an export runs. An Editor share link has it as a quiet link beside the Files heading today. In the spec **(NEW)**, when the host allows share-link exports the Editor foot has the same states as the host's browser foot. Otherwise the foot is one line "Only the host can export." with "Download all N files, X GB" after it while a current export exists, and the quiet link goes away. The desktop app shows Reveal in folder instead; selection exports and DAW sessions are not in it | "Download main file", "Download everything", "Export all", "Zip" |
| Microphone prompt not answered | The browser's microphone prompt has had no answer for 10 seconds. The guest Join and Device sheets' Microphone row reads "Still waiting. Check your browser's permission prompt." with **Retry**, which asks the browser again. It shows only for an unanswered prompt, never for a blocked, missing or failing microphone. The host's own microphone prompt does not show it | "Waiting forever", "Permission timed out", "Prompt failed" |
| Lost connection to the room | This record-room page lost its connection (closed, or nothing from the room for 10 s), or its recording upload is in the first 30 s of retrying, while a take runs. Alert "Lost connection to the room. You're still recording on this device."; on a paused take a retrying upload reads "Lost connection to the room. Your recording is kept on this device."; the pill reads "m:ss · Reconnecting…" ("Paused · Reconnecting…" while paused). "Saving stopped." is not shown beside it. It names no one, because a guest cannot tell whose link dropped | "Your connection dropped", "{Host} dropped" (reserved for the host leaving while this page is connected), "Offline", "Disconnected" |
| Leave room | A guest's or producer's exit from the record room. On a portrait phone the dock prints the word "Leave" under it. It closes this page's room connection, the host's tile reads Left for a guest who took part in a take (a guest who never did leaves no tile), and the page shows "You left the room" with Join again; when verified unsent local segments exist on this device after Stop, clicking Leave first opens the **Recordings to send** dialog ("Part of your recording is still on this device. The host doesn’t have it yet.") with **Finish sending**, **Save a local copy**, and **Leave and finish later**. A recording still on this device after leaving shows "Your recording didn't finish saving" with Save my recording, Try saving again and, third, Join again ("Or join again from this page.", no upload promise; not after the host removed the guest or closed the invite). Held during a take ("You can leave after this take.") until the host has been gone for 60 seconds, then open with the warning "Leaving stops recording on this device. Keep this page open so it can reach the host." (a phone says "Leaving stops recording here. Keep this page open to send it." and needs a second press), while the recording uploads ("Your recording is still saving"), while it finishes ("Your recording is still finishing") and while room tone records ("Finish or cancel the room tone first"). After a take in a video room, while video is still sending, waiting, held (except when the host is not set up to receive video) or only on the page, Leave is open and asks first, with **Finish sending** and **Leave anyway** | "Exit", "Disconnect", "End session" (host only) |
| Recordings to send | Persistent heading and notice for unsent guest audio on this device: the dedicated upload-only `/rec/<recovery-token>` page (`Waiting for connection`, `Sending • X of Y MB`, `Verifying`, `Saved to project` (`Audio saved to project` until a clean read finds no video to copy, and until a reload once a video piece has been listed), `Waiting for host to come online`, with **Pause**, **Resume** / **Retry**, an explicit tab-open note, and **Save a local copy**), the Stop/Leave unsent-segments dialog, ended live-room links with OPFS audio, and the relay cold-start offline `/rec/<token>` page (which lists unsent video under its own **Unsent video on this device** heading, or **Video to save from this device** when a sent piece is marked as not added, says "This page can't send video." and never tells a video-only guest it will send). Wrong browser/profile and unreadable storage explain what happened honestly and point back to the original browser and device. Once a video piece has been listed, the wrong-browser state reads "If you also recorded in another browser or on another device, open this link there to send that audio." and unreadable storage reads "If this recording is open in another tab, let that tab finish first. Then retry, or check browser storage permissions." | "Deleted", "No recording" (when storage is empty or unreadable), "Background upload", "Cloud backup" |
| Save a copy (record room video) | One button per piece of a guest's camera recording that is unsent, or sent and marked as not added to the project, under "Unsent video on this device (N parts)" ("Video to save from this device (N parts)" when one is marked as not added) in the video panel, on the left and ended covers, on the recovery page, on the relay's offline page and on the "This link doesn't open a room" cover. That last cover numbers rows "Recording N" when they come from more than one recording and, when it lists video with no unsent audio and readable audio storage, adds a "Save your video here" notice that says "A recovery link sends audio only, so it can't send this video."; it never says a link will send video. It hands over an MP4 with no sound and says what happened to the handover ("Check your downloads. Keep this page open until the video has finished downloading.", or after the share sheet "Check that the video is in Photos or Files before you close this page."), then reads **Save again**. A part sent since reads "This part has been sent." The browser cannot confirm the file arrived, so it never says the video is saved | "Saved", "Backed up", "Export", "Save all" |
| Temporary storage (guest inbox, dormant) | Where the recovery page would send a recording while the host is away. On the host's Record stage, a line per waiting recording says what happens to it and when its temporary copy is deleted, under **Recordings in temporary storage** when no session card carries it. See [guest-inbox.md](guest-inbox.md#what-the-host-sees). Not offered in any shipped build | "Safe", "Backed up" or "Delivered" for staged audio; "Cloud" |
| Done (record room) | A saved guest's way out. The dock reads "Saved to project. You can close this page."; Done leaves the room and closes the page where the browser allows. In a video room it waits for the video too, and no cover says the page can be closed while video is unsent or unchecked | "Finish", "Close session" |
| (you) (record room) | How the guest-page own tile marks itself: "Ava (you)", with a Devices cue on a recorded guest's tile (left off on a landscape phone up to 767 px wide; a wider landscape phone gets the laptop layout, with the cue). A producer has no tile: they appear as the listener avatar labelled "You", with no cue. The button stays "Devices". The host studio's own tile does not carry it | "Me", "(me)", "Your tile" |
| Headphones (record room) | The Join and Device sheet row for a recorded guest. On a laptop or tablet (a screen whose short side is 600 px or more, or a fine primary pointer) the toggle "I'm wearing headphones" must be on to join ("Put on headphones first"). On a phone (a coarse primary pointer and a screen whose short side is under 600 px, which includes a small tablet) the guest answers "I'm wearing headphones" or "I'm not wearing headphones" ("Say if you're wearing headphones first"); not wearing shows "Others may hear their own echo and be heard in your recording. Keep your volume low." | "headphone check", "speakerphone" |
| Not wearing headphones | The tile glyph (crossed-out headphones) and name part for a recorded guest who said so. Host, producers and the guest's own tile only | "No headphones", "Not on headphones", "echo risk" |
| Longest automatic join fade | The Settings sheet row for the episode. A limit, not an applied length: ShareCut picks each automatic join fade (Smooth all joins, the joins made when approving cuts, an agent's fade joins) up to this many ms, so joins can come out shorter. 0 to 200 ms in 5 ms steps; the app default (40 ms) unless the episode sets its own. Fades the user sets are not limited by it, only by their clip. Never shortens a longer fade | "Fade cap", "Max fade", "Join fade max", "Default join fade length" |
| Show other people's pointers | The Settings switch, under Collaboration, inside a project; for a guest, a checkbox row under Collaboration in the menu with their Appearance choice. On by default and kept per browser. Off hides other people's pointers over the lanes and over controls, and Script carets follow only word selections; playheads, their flags and selections still show, and your own pointer is still shared | "Hide cursors", "Multiplayer cursors" |
| Let AI assistants apply edits without asking | The host-only Settings switch under AI assistants, inside a project. On means edits from connected assistants take effect right away, show who made them and can be undone in History; off (the default) means most of them wait in the Review Queue. Beside it: how many edits assistants left waiting with **Open Review Queue**, and "Last changed from Studio or another app, 2:02 PM." (or "from the command line", as the client reported it, or "Last changed outside ShareCut." for a value no journal row explains). While on, the Review Queue shows "Assistants apply edits directly · Settings". A change from another client toasts "AI assistants can now apply edits without asking. Changed from the command line." Never shown to a guest | "Agent review", "auto-approve", "trust agents" |
| Preparing video / N of M previews ready | The one status line under the video monitor (desktop and phone) while Studio builds the small files that let camera video play and scrub, with **Cancel**. Stopped, it reads "Video isn't prepared" with **Prepare video**, "Couldn't prepare some of the video" or "The disk is too full to prepare more video" with **Try again**. When the video cache has no room for every preview it reads "Preparing video around the playhead" with **Cancel**, then "Video previews are kept around the playhead", which asks for nothing. It goes away when every preview is ready, and the words do not name the file kinds | "Build proxies", "Generating proxies", "Transcoding", "Rendering previews", "Optimized media" |
| Preview quality / 1080p preview / Full quality | The badge on each camera in the video monitor and the phone preview: the small file that plays, the 1080p one, or the original's own frame while paused. "No video yet" where nothing is ready, "No picture here" where the show has none from that camera | "540p proxy", "Still frame", "Sprites", file names |
| Not in sync yet | A camera that has not been lined up with the sound, with where to press Sync ("Open Cameras and press Sync.", in Edit "Sync it in Video, Cameras.", on a phone "Sync it in Workspace, Cameras."). While a job lines the cameras up nobody is asked to press Sync: "Finding where the cameras fit", and for an import, which copies the files first, "Adding camera files, then finding where they fit" | "Waiting for cameras to finish syncing" |
| Checking recordings for edits | Optional progress in Prepare for exact background audio checks. Show successful checks of the total, any checks that could not finish, and Pause, Resume or Retry. Pause requests a stop and starts no more checks (the current check may finish if shared or not cancellable). A check that has not started says "Starts in a moment", or "Waits while audio plays or other work runs" while something else is busy. A check whose request failed and will run again says "Trying again in a moment", unless something else is busy. It does not block the next stage | "Decode", "Profiling", "idle", "Ready" for unsuccessful checks |
| Camera shots | The row under the timeline's ruler with the angle on screen at each moment. One of them is a shot | "Program lane", "Filmstrip" |
| Picture (Edit) | The show's picture above the Script. Hide picture, Shift+V and Picture in the eye menu show or hide it. In its own window until Put the picture back | "Monitor" (that is the Video studio's), "viewer", "preview pane" |
| Lip sync / Check | The row under the video monitor (desktop and phone) that moves the picture against the sound on this browser's current output. Check beeps and flashes until Stop check. Say what to press for which comes first, the beep or the flash | "Lip-sync calibration", "A/V offset", "latency compensation" |
| Calm / Normal / Quick | How often the show switches cameras by itself, in the Video studio's **Program** tab while **Auto director** is on. The line under them gives the shot lengths and how long a reply must be to switch the camera | "Pace", "Min shot", "Interjection threshold" |
| Shows everyone | The switch on a camera in Video, Cameras for a camera with the whole group in frame. The show then covers cuts and breaks up long shots with it, and the **Wide** tile and W show it | "Wide role", "Master shot", "Group shot" |
| Follows | The picker on a camera in Video, Cameras, and the choice at its import, for the person it films. The show uses the camera when they talk, and lines it up with their recording. If the new person has another recording, the camera reads **Needs sync** | "Assign track", "Linked audio", "Source track" |
| Find (a camera file) | The button beside a camera's file in Video, Cameras, with the file's name ("Find ann.mov"): it looks for a file that was moved in the folders the host gave, and says "Found ann.mov of Ann again. The show uses it." While a large file is read to make sure, **Checking the camera file** shows "Reading ann.mov, 12 of 40 GB" with Cancel, as for Use changed file. Its accessible name says whose the file is too ("Find ann.mov of Ann"), as do Sync, Use changed file and Remove beside it, because two cameras can each have a "Part 1". A file that isn't there reads "Can't find this file" | "Relink", "Offline", "Reconnect media" |
| Adding camera files | The row in Video, Cameras while an import runs, for one camera or for everyone's in a folder, with Cancel: "Copying ann.mov, 12 of 40 GB", or "Reading ann.mov, 12 of 40 GB" for a file that stays where it is, then "Saving the show" and "Listening to Ann". For a folder it says whose file it is first: "Ann, 1 of 2: Copying ann.mov, 12 of 40 GB". A small file is in before the row shows. Then "Imported 1 file for Ann." and "Ann is in sync." After a Cancel, "Cancelled. The cameras stay as they were." | "Ingest", "Transferring", "Hashing" |
| Keep files | Where an import leaves the camera files: **Automatic**, **Where they are** or **Copy into the project** | "Storage mode", "Reference", "Clone" |
| Play cameras at 1080p | The switch in Settings › Video cache, off by default and kept in this browser. Studio then prepares 1080p files for the video monitor on this computer. Its help says what they cost in space and that exports are always full quality; once off, that the files made so far stay until **Clear unused cache** | "Full HD mode", "High quality", "proxies" in the switch or its help |
| Previews (540p) / Previews (1080p) / Filmstrip pictures / Can be cleared | The rows under Settings › Video cache: what the video files that Studio made take up, by kind, and how much **Clear unused cache** frees. Camera files, exports and the previews in use stay | "Edit proxies", "Local proxies", "Scrubbing sprites", "Pinned", "Reclaimable" |
| This shot / Whole camera | Whose crop the Video studio's **Reframe** tab shows and changes: the shot's own, or the camera's, which its shots without a crop of their own use. Each change is saved as it is made and says where the crop is, "Crop at 55% across, 50% down, zoom 1.25x" | "cx", "cy", "Save framing" |
| Make caption file | The button in Video, Reframe that writes the captions to a file in the export folder, "Tea captions.srt", or "Tea captions 9x16.srt" for another shape than 16:9. Then "Caption file ready: 14 captions." with **Download**, or **Show in folder** in the app | "Render captions", "Cues", "Digest" |
| Frame rate (video export) | The choice beside **Format** in the Video studio's Export tab, and beside a clip's **Shape**. It is saved for every export of that shape, as one undo step, and the rate most of the footage runs at reads "25 fps, like your cameras" | "FPS", "Framerate", "Timebase" |
| Row (video overlay) | Where an overlay lies over the others in the Video studio's Overlays tab. Row 1 is at the bottom, and a higher row covers the ones under it. A phone has one row | "Layer", "z", "Track" |
| Send to another video editor | The files for DaVinci Resolve (.otio) and Final Cut Pro (.fcpxml) in the Video studio's Export tab | "NLE handoff", "Interchange" |
| Process new audio | The Prepare hand-off when audio was added to a project that already ran. It runs the plan. Afterward the primary button offers "Review N suggestions" when suggestions are pending or "Edit" when none are pending | "Run pipeline", "Reprocess", "Start" |
| Skip (a plan row) | Leaves one Getting ready row out of the next run only. Saved nowhere; undone with Include and shown as "Skipped this time" | "Disable step" (that is the session switch in Advanced) |
| Skip for this episode | A quiet text button at the end of an optional Deliver bench (Chapters, Listen link, Show notes and feed, Clips). It shows only while that output holds nothing. After it, the row reads "Skipped for this episode" and the bench offers "Include". It leaves the output out of Next and the "Then" lines and the manifest's "Left out" lines, and never touches Export, the Deliver badge, Readiness or the files. It is saved in the episode, and it applies only while the output is empty: content arriving from anywhere wins, and nothing clears the skip. Same family as Skip and Include above | "Disable", "Hide" |
| In this export | The Episode file manifest of what goes into the file set. Its chapters line follows what the export wrote: "5 chapters · in a chapters file" in beta. "5 chapters · in the MP3, the M4A and a chapters file" is v1 and shows only when the export embedded them | Claiming the MP3 holds chapters before it does |
| Optional · … | The one-line hint on an empty optional Deliver output, with the shipped words ("Optional · helps listeners skip around", "Optional · a link people can play", "Optional · short clips to share"). It shows only while the output is empty, it follows state, not visits | "Optional · a page to hear the episode" |
| Make link | (NEW, spec only) The one button of the Listen link bench while no link is live and the export is current. It makes the link and shows it in place; nothing is made when the bench opens | "Create link", "Generate link" |
| Export needs redoing | (NEW, spec only) The Episode file state line when a cancelled or failed export changed the exported audio after the last export, with no edits since. The foot offers Export again, and no listen link is made until it runs | "Stale export", "Export corrupted" |
| Plays the 10:40 export · Update link | (NEW, spec only) The Listen link row once it was copied and a newer whole-episode export exists. Update link points the same URL at the new export. It is the row's verb, undone from its toast like Stop sharing | — |
| Use clip | The Approve verb on a Clips bench idea. It marks the clip for export, and the card then reads "Used" ("Approved" is not Deliver copy). Keep (`shield-check`) only ever means do not cut | "Keep" on a clip idea |
| Approve episode / Approved / Changed since approved / Re-approve episode (live review) | The episode approval strip in Review on review links (live and pinned published versions, excluding Deliver Listen; `LiveApprovalBar`). Commenters and Editors tap **Approve episode** (`Approved` with **Withdraw**); any later change to heard audio (measured by content-stable `audio_basis` for live links, with source-term `changed_bands` like `Host · raw/host.wav 0:02-0:04` or `Guest: level/FX changed` without blaming downstream ripple-shifted clips, or replacement/removal of the pinned `ReviewMixVersion` on pinned links) flips the status to **Changed since approved** and offers **Re-approve episode** (Undo restores **Approved**; project copies/moves, comments, show notes, chapters, and track label renames do not invalidate it). Hosts see the summary (with `version_label` on pinned links) and may **Clear** an approval. Informational only: never blocks editing or Deliver. Distinct from pending-edit **Approve** (`ApproveEdits`) and Deliver's **Use clip** | Bare "Approve" (collides with `ApproveEdits`), "Locked", "Signed off", "Blocked pending approval", "Approved" on Deliver clip ideas |
| Selected work finished | The requested steps finished. Neutral rows still say what did not run; a partial result names only the operations that ran | "Everything is ready", "All audio was transcribed" |
| Apply sound actions | The optional step that applies suggested actions to non-speech sounds during processing (`apply_sound_actions`), in Advanced under "Find suggestions". Cost is said as "about 2½ minutes for 30 minutes of audio" | "Scan for sounds", scan-only wording |
| Audio tools | The bundled FFmpeg and FFprobe pair needed for media work. Source installs supply a supported matching pair. Home (`Get ShareCut ready`) and the `Models` sheet share the same missing/compatible-version titles, recovery detail, and setup guide link. When they are missing the packaged desktop app says "ShareCut's audio tools are missing." and to download the app again, replace it and reopen it, with no link; a browser or source install shows "Audio tools are missing." with the setup guide link. When the host finds an incompatible FFmpeg or FFprobe version, the heading says "Audio tools need a compatible version." and the detail names the versions it found and the one it needs ("This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x." in a browser or source install with the setup guide link, or "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x." on an iPhone with no guide link) in place of the reinstall line; when an iPhone has no version problem it says "Audio tools are missing." and to reinstall with no link. On a device that cannot have them Studio says so in the server's one sentence ("ShareCut can't process audio on this device yet.") and offers no install | "Download FFmpeg" in desktop setup, "Audio tools are unavailable", "unsupported" |
| Snapshot | A named bookmark of the project in History ("Save a snapshot…", the Snapshots section). It adds no step and stays after later edits. Host only | "version", "checkpoint" in UI copy, "save point" |
| Go back to this | The History banner's primary button: makes the point you are viewing the project again, as one new step that one Undo reverses. Toast: `Went back to "…"` | "Restore", "Revert to version" |
| Return to now | The History banner's second button: stops viewing an earlier point; nothing changes. Announced "Back to now." | "Cancel preview", "Exit history" |
| Viewing | The History banner's state while a pressed row or snapshot is shown: "Viewing: Cut "you know" · 5 min ago". Every editing command waits with "You're viewing an earlier point. Go back to this, or Return to now." | "Previewing version", "Restore mode" |
| Review link | Async share for follow-along/comment/edit, no live session. It works until the host chooses Stop sharing | "a share link", "the share link", "your share link"; "share" alone when record rooms also exist (the verb "Share link" on Deliver's Listen link opens the device share sheet) |
| Pause sharing / Updates paused | Host More-menu checkbox on an unpinned live review link (`Pause sharing` / `Resume sharing`) and guest header status pill (`Updates paused`, title `Host paused live updates`) while live edits and host `"Being edited"` presence are held at a snapshot without revoking the link; row note reads `"Updates paused · Follows latest: …"` | "Freeze link" in host menu copy, "Link disconnected", "Locked" |
| Being edited | Calm region highlight tag (`Being edited`) shown on unpinned live review shares while the host holds an active edit range/selection; cleared on idle, blur, pause, or disconnect, and never shown on pinned or paused links | "Locked by host", "Conflict" |
| Loading (a review link) | What a guest sees while the link opens the episode. For a named link the page itself carries the name before the script has loaded (the same name the browser tab shows), so the header shows the name with a quiet "Loading…" under it from the first paint, and a screen reader hears "Loading <name>…"; the grey block is for a link the page does not name (a link that does not open, a restricted link, an episode with no name), which says "Loading the episode…" once the script runs and shows only a grey block, no words, until the link answers with a name or its saved copy has one. "Episode" is the guest's word | "Loading project…", "Project" in a guest's header, a spinner, "Loading…" on the loading screen with no name beside it (the play control's own "Loading…" reason is fine) |
| Record over | The Edit Action bar's Record verb on selected words or a range: it opens the Record stage with a Replace target over the selection. Its tooltip reads "Opens Record to replace these words" over words and "Opens Record to replace this part" over a range. On the playhead the verb stays **Record here**. | "Re-record" |
| Record room | The live recording room and its lobby/session | "session link", "call" |
| Guest link | Record-room link for the person being recorded | "guest role" |
| Producer link | Record-room link for silent watch/listen (not recorded) | "producer role" — producer is a **link type**, not a review role |
| Looking in | A person who has the producer link open and has not joined; the page opens that look as soon as it loads and ends it on Not now. A roster shows the line only while the server reports a count (the page that is looking in leaves itself out of it), as "Someone with the producer link is looking in" or "3 people with the producer link are looking in", and names nobody | "spectator", "lurker" |
| AI assistant | The role word for an agent in the People list, faces, menus and Commands and shortcuts, beside its name. An MCP client connected through a review link; it is never called "bot", "agent" or "AI" alone in this role slot | "Bot", "Agent", "AI" |
| Guest ·3 | A guest with no name, numbered by the server and kept while they stay or reload; the lowest free number goes to the next joiner, and a number is held for a minute for someone who is reconnecting. Screen readers say "Guest 3" everywhere, including the Following pill. On a Viewer or Commenter link other guests read plain "Guest" with no role | "Anonymous", "Guest #3", "User 3" |
| Viewer / Commenter / Editor | Review-link roles, as in Google Docs. Pinned Viewer and Commenter links play the published audio and show its published timeline; Commenter also comments but cannot suggest edits while the link serves a published version (the page offers no Suggest a cut, Cut or Mute rows and no retiming of a suggestion it already holds, and labels the Script "Published copy · you can comment"; the server refuses a suggestion that still arrives with `frozen_review_view`, which the page answers inline instead of filing a Needs attention row (a refused offline replay is still filed); an unavailable published version gets the recovery cover below); Editor stays on the live episode, edits directly and approves or rejects suggestions | "producer" in the role dropdown; "suggester" |
| Play range | The Commands and shortcuts action plays the selected range. On a live review link it plays the full mix for the range. On a published copy the action asks the guest to get a live link from the host. The Player plays the published mix | "Frozen range" in guest copy |
| MCP URL | The separate MCP server URL minted with a review link, for an AI assistant. Copied via **Copy assistant link** / **Copied assistant link** inside More (with "MCP URL" in secondary/tooltip text) | "Agent URL", "agent link", "bot URL" |
| Connection address | The local address a person pastes into an AI app so it can use the open episode, on Connect agent. Its status line says when an app last used it, never that one is connected. Not the review link's MCP URL | "Agent URL", "connected", "online" |
| JSON configuration | The alternative to pasting the connection address into settings on Connect agent. **Use a configuration file** reveals it, **Copy JSON** copies it and "Copied JSON" confirms the copy | "Copy config", "Config file format", "Configuration (JSON)" |
| Allow AI assistants | The opt-in control inside More that mints an MCP URL (`Copy assistant link` / `Copied assistant link` once minted, with "MCP URL" in secondary/tooltip text). Helper text: "MCP URL for an AI assistant." | "Allow agent" |
| Take | One continuous recording pass | "clip" for a recording pass |
| Lobby | Pre-recording staging state (guests see the Join sheet over the room) | "waiting room" |
| Land | Finish a recording and ingest the takes. Runs on its own once a recording is saved to the project; a failed land shows "Retry" on the take's row in the Takes tray | "save", "finalize" (a recording is "Saved to project"; Land places it on the timeline) |
| Stop take | End the open take for everyone in the record room. Hold the Record button to stop, or tap Stop take beside Resume on a paused take; Enter or Space (and the paused tap) asks once: "Stop this take? Recording ends for everyone in the room." [Keep recording] [Stop take] | "End take", "Finish recording" |
| Start blocker | One reason Start is disabled, listed under Start with its fix when the host has one: "Joining the room."; "Your mic is off. Start is available when a guest has accepted."; a failed storage check [Retry recording]. A guest who has the link open and has not joined is not a blocker: Record stays on and asks "Ava hasn't joined and won't be recorded." [Wait] [Start without Ava] | a comma-joined list of bare names |
| Full-quality recording | Each participant's lossless recording, captured on their own device and saved to the project during the session. Its status reads "Saving to project…", then "Saved to project", shown per participant and per segment wherever the host or a guest can see it. A segment is saved once the host holds the verified file; landing it on the timeline is the separate Land step. The copy kept on the person's device is "this device's copy". "Keeper" stays in code and schema only | "keeper", "local keeper", "local recording", "local backup", "uploading" |
| Correction report | The detailed result attached to a saved transcript correction step. History offers Show correction report, then Hide correction report. If unavailable, it keeps the edit and offers Retry correction report (read only). | A new correction or Undo action |
| Save state | The host's project save light, a small dot with no visible text. Its name and tooltip read "Saving to project…", "Saved to project", "Not saved yet · 3 waiting to send", an unknown outcome with its recovery, or an unreadable saved queue with "Retry to read them". Shape carries the state with the colour: solid circle saved, ring saving, hollow circle waiting, square failed (an unreadable queue only; a refused command never turns it red), dashed diamond unknown. The Needs attention group in the Review queue is the text beside it and holds Send now, Retry, and Inspect History for hosts when needed. A guest with uncertain Undo or Redo asks the project owner to inspect History. It uses the record room's saving and saved words. Edits waiting to send are kept on this device. Desktop and tablet status bar, phone status row in every mode | "Synced", "Offline mode", "Autosave", "Error" |
| Undo waits for the save | An Undo or Redo pressed while an edit is still saving. A control that would wait says "Undo ready after save" (Redo likewise); a press says "Undo runs after save", then runs on the edit the person just made. A toast's Undo runs only if its change is still the newest step, and otherwise says "Can't undo: the project changed since. Nothing was undone." Never a dead control that only says to wait | "queued", "pending undo", "Wait for the current action to finish." on an Undo |
| Merged edits | Back-to-back cuts, deletes or splits shown as one toast: "3 cuts", "2 deletes", "2 splits", with "Undo all". Done reads "Undone: 3 cuts" (by Undo all, or when a History jump goes past the oldest cut; Ctrl+Z undoes the newest cut first and dismisses the half-undone toast). If a step is refused it says "Undid 1 of 3. Can't undo the rest: the project changed since." | "batch", "group undo" |
| Undone toast | A toast whose change was undone with Ctrl+Z or from History reads "Undone: Approved 1 pending edit" instead of still claiming it (only a short single-clause message gets the prefix; a longer one, or one with a sentence break, a colon or a "·", reads a bare "Undone.", so "Range cut applied. Use Undo to restore it." never turns into an instruction to do what was just done), and returns to its own text on Redo only (a newer edit does not bring the claim back); it offers Dismiss only, no Undo or action, until dismissed or a normal dwell after it turned Undone. A merged toast ("3 cuts") reads "Undone: 3 cuts" only once its oldest cut is undone, which a History jump or Undo all does but a single Ctrl+Z does not, and goes away if only some are. It is said once through the status line | "Reverted", "Rolled back", a toast that keeps saying the edit happened |
| Quiet please | The 3 second countdown before the first take, shown to the whole room as "Quiet please · 3", then the live clock; the Record button reads "Start now" while it runs and the host can turn it off in More as "Quiet please countdown" | "pre-roll", "Go", a countdown that reads 0 |
| Room tone | The track's own quiet ambient sound, laid into the gap a cut leaves. A track with none to lay gets a silent pad, and the cut still applies. In Record, a room-tone round captures one minute on ready, consenting devices it names, including the host with the mic on and no saved bed in this room | "beat", "pad", a raw cause code such as `missing_seam` |
| Automatic reduction | Current-occurrence inspector for automatic audio reduction, rendered freshness and saved choices | A claim that stale rendered audio already reflects the saved choice |
| Restore original audio | Host choice to bypass one selected automatic reduction in this clip occurrence while retaining ordinary mutes and ignored words | A source-wide restore or a promise to remove every mute |
| Refresh regions | Recheck this occurrence and clear the selected region before another Restore | Silent retargeting of the previous selection |
| Undo Restore | Undo the acknowledged Restore only while its exact History head and project opening remain current | Success or Undo for a queued, unconfirmed or no-op reply |
| Start | The Clip inspector's Scrub field for the clip's exact place on the episode clock. A drag previews the move and a release saves it | Source start, which trims recorded audio |
| Track | The Clip inspector's row of tracks; tapping one moves the clip there at the same time. Selected clips shift by lane order | "source track" for the destination |
| Shorter / Taller / Reset panel size | Local editor-panel sizing buttons. Steps are 1 rem; Reset clears the browser preference | A project edit or History action |
| Queue suggestion | One candidate tightening decision in the Review Queue | — |
| Reading copy | The optional paragraph-style `readable.txt` transcript export in Deliver. Detailed text remains the timestamped TXT export and Copy output | "Text" when the paragraph-style file is meant |
| Likely laugh | The label on a Queue suggestion whose sound rises and falls like a laugh. It is a hint, and its suggested action is Lower (when another speaker talks over it, otherwise it is left) | "Laugh detected", "filler:acoustic:likely_laugh" |
| Possible missed word | The label on a Queue suggestion that the project's speech recogniser, hearing that sound alone, writes down as a word the transcript missed. It is a hint, and its suggested action is Leave, so applying suggested actions (the host's CLI only; an agent is refused) keeps the audio and dismisses the suggestion (#1434) | "Missed word detected", "Rejected", "filler:acoustic:possible_word" |
| Seam diamond | The 6 px diamond on the lane's top edge at each seam: filled for a cut, hollow for a split. Click selects the Seam; dragging rolls it. Named like "Split at 0:05.0" | "badge", "join badge", "edit marker" |
| Cut all | A Review Queue group's bulk button, and the Find bar's button for every match: the verb and the count, `Cut all 3`; one cuttable item says plain `Cut`. One undo reverts the group or the whole search. Each row's own Cut and Keep decide one hit | "Apply all", "Accept all", "Apply eligible" |
| Suggested action | What the app proposes for a sound: cut, shorten, lower or leave, picked from one table per kind of sound. The label under each hit says which. The accept verb on the Action bar and in the Edit Sheet says the same word: Cut, Shorten, Lower, or **Leave** for a leave, a split or exact range that suggests leaving included. Leave dismisses the suggestion without touching audio and is one Undo; A suggestion that removes audio says **Cut** and **Keep**, whoever suggested it, exact ranges included. **Approve** and **Reject** are only for a split, a mute, or a chapter, ducking or volume envelope proposal. The Review stage says **Leave** on its Decision card, and its decided row and Undo say **Left alone** | "Auto-fix", "Safe", "Eligible", "Approve" on a leave suggestion, "Kept" on a leave suggestion |
| Hold a word, then drag | The touch way to make a word range: press and hold a word until it arms, then drag across more words. One finger moving before the hold scrolls and selects nothing. The hint names it instead of Mod+X | "long-press select", "drag to select" |
| Hold to choose between overlapping items | The one-time coach tip beside the first ambiguous touch tap on the timeline; teaches the hold that opens the existing chooser. The short tap keeps its ordinary action | "Long press to disambiguate", "Choose targets" |
| Tap an item, or tap away | The touch target chooser's caption after a lift that picks nothing: the fan of round items a long press opens where targets overlap stays open; a tap on an item picks it, and a tap on the dimmed timeline or Escape closes it with no change. Spoken once per open; it gives way while a finger is on an item, and for good once keyboard focus has moved to one. Copy calls a chooser chip an "item" ("chip" stays in code) | "Lift to cancel", "Tap outside to close", "Select a target" |
| N targets here | The touch target chooser's caption while no item is under the finger and nothing has been lifted: the count of every target in the fan. The menu's name carries the same count for assistive technology, so the caption is hidden from it | "N items found", "Select one of N" |
| Pending edit | A proposed edit awaiting its decision (Cut/Keep, or Approve/Reject when it removes no audio) | — |
| Suggested cut | A lane's and the Script's name for an undecided cut: `Suggested cut 0.2 s, Filler word "um", 0:12`. Names never carry the edit's operation, a reason code or who suggested it | "Pending remove edit", "Removed:" on a suggestion, "host:range" |
| Pending cut | A suggested action still waiting for its decision. Deliver says how many an export leaves out, "2 pending cuts are not in this export", beside the exported files. It counts every undecided suggestion, the number the Suggestions row leaves open | "unapplied edits", "queued cuts" |
| Suggest cut | Propose a cut from the transcript | — |
| Split | Cut a clip in two at the playhead, at both edges of a selected range or words, or at a held time from the touch create menu (Split here) | "slice", "Blade cut" |
| Armed | A timeline target a long press picked up on touch: only it drags, along its own axes, until the finger lifts | "grabbed", "drag mode" |
| Create menu | The menu a long press on empty timeline space, a right click or Shift+F10 opens: Split here first (it cuts the selected tracks, else every dialogue track), then Comment here, Add chapter here, Record here (host), Add volume point on the held lane and Paste while the clipboard has audio, at the held time | "context menu", "add menu" |
| Comment here | The create menu's name for starting a comment draft at a held time (`comment.draftAt`), as "Add chapter here" and "Add volume point" name their siblings | "Add comment" in the create menu |
| Comment field | The Comment field and its **Post** send arrow. A host opens the field above the Review card with **C**, **Comment** in the Player when visible, **Comment here**, or **Comment** in the selection bar; from Edit the same openers keep Edit current and open it in place as **New comment**, by the Player on tablet and desktop and above the Player on a phone. Tablet and desktop Commenter or Editor links show it above the Review card. A phone Editor link docks it at the foot of the panel or shows it inline when the layout is 30rem tall or less (the keyboard does not count). A phone Commenter opens it above the dock from the dock's **Comment** button or the transcript selection bar. **Close** resumes the episode if opening the field paused it and the guest has left playback alone. Starting a range preview during the draft cancels the automatic resume. **Post** enables once the field has text | "Comment mode" for the field; "composer" in UI copy |
| Comments (Record room) | The room's live list: rail tab, phone sheet and peek "Comments"; the dock's Comment drops a marker (a comment whose body is the word Marker, which an empty comment is stored as) and the dock's Comments toggle opens the list (a guest's or producer's portrait phone has no toggle; the Comments strip above its dock opens the list instead); the field is "Add a comment" and sends with Post | "No notes yet"; "Notes open"; "Notes and takes"; "live notes"; "Guests see notes"; "take notes"; "Send note"; "session note"; "Notes land" |
| Comment time | Where a new comment lands, shown by the "at 0:12" chip. A host's time pins when the field opens. The Player's **Comment** uses the playhead, **Comment here** uses the chosen time, and the selection bar's **Comment** uses its range. **C** uses an available selection or the playhead when no range is selected. A phone Commenter's dock button uses the playhead and keeps a held draft's pin on reopen. A transcript selection sets a new range. In the always-present guest field, the time follows the playhead until typing the first character pins it, unless an explicit command or selection already set the pin. Clearing the field returns an unselected draft to following the playhead. Undo restores the original pin. The chip is a label. A draft pin takes priority over the selected range, which takes priority over the playhead | "anchor" in UI copy; "Click the ruler" instructions |
| Audio removed / Live time chips | When edits remove all source audio under a comment or a timestamp mention in its text, the comment stays pinned at the cut point and shows the **Audio removed** badge (in the comment card header, Review queue row, and timeline pin tooltip/name) until undone or resolved by a host. Standalone `m:ss` / `mm:ss` / `h:mm:ss` timestamps typed inside comment or reply text that point to real audio render as interactive **live time chips** that jump/audition at the current session time and update automatically when earlier audio is cut or inserted | "Broken anchor", "Deleted audio", "Orphaned comment" |
| Split at playhead, Select a range | The split and range commands by their command names, on a button, in the Menu, in Commands and shortcuts and in the capabilities page (the Select, Blade and Comment pointer tools were removed in #2294). A compact button may show a short form only when the command declares one (`shortLabel`); every other word on a command's control is its catalog label or a declared variant, and a test walks them | "Tool", "Blade tool", "Comment mode"; "Cut at playhead" for Split at playhead |
| Needs attention | The Review queue group, for the host and a share guest alike, for edits waiting to send, conflicts and an unreadable queue. The constant `NEEDS_ATTENTION` is the visible heading and starts the group's name, and the guest Listen row's label reads it too; the phone queue button of a host or an Editor writes the same words as its own text. The group (`role="group"`) keeps descriptive pending, conflict and recovery information; the host's waiting row reads "N edits waiting to send" | "Attention", "View attention details" |
| Status sentences | The status row and the Activity chip read as sentences: "Mix finished", "Transcript failed", "Pipeline is running", "2 pending edits". A failed job adds its message after the sentence only as the host wrote it, with environment names, paths and ids replaced by the next step (`plainError`); a cancelled job adds nothing | "Pipeline: error", "Pending: 2", raw refusal text on a chip |
| Ripple | The edit mode that closes or opens time on every dialogue track, so speakers stay in sync. It is the word on the clip inspector's **Ripple delete** button and the Edit menu's Ripple delete, with the line "Cut on the bar leaves a gap. Ripple delete closes it on every dialogue track." under it. Its icon mark is a wave, drawn beside the word on a trim drag's readout and the touch sheet and drawer | "ripple trim mode", "shift", "shuffle", "magnetic" |
| Leave a gap | The edit mode that leaves silence (or pastes over) and moves nothing else. The Action bar's **Cut** does it for a clip or a timeline range (a Script cut closes the time up instead), and the hint under the clip inspector's Ripple delete names it as "leaves a gap". Its icon mark is a broken flatline | "Leave gap", "gap mode", "lift", "non-ripple" |
| Solo on | The button shown while any track is soloed: in the corner above the track headers on desktop and tablet, in the status row and Mix sheet on phone. It reads "Solo on · Clear solo", and one press unsolos every track. Solo is listen-only: only you hear it | "solo mode", "solo active" |
| Implied mute | A track silent only because you soloed another track. Its row, lane and clips go grey like a saved mute; its M and identity stripe are dashed, because it is never saved | "auto-muted", "muted by solo" |
| No mix yet | The full mix is unavailable. For a guest this can appear after Play finds no mix. The host can use **Refresh mix** in Commands and shortcuts to update now. For the host a stale mix reads **Updating mix** while the automatic rebuild is waiting, running or retrying, and **Couldn't update mix** with a **Retry** link once it has given up (the edited stems keep playing); **Mix out of date** with a **Refresh mix** link shows only when the host paused the automatic rebuild. During a rebuild the Player pill reads **Updating mix** for the host and for an open Editor guest link (`render_status.premix.rebuilding`, capped by `rebuilding_until`, taking precedence over **Mix out of date**). A guest sees **Mix out of date** when the server marks the mix they hear as stale (not on a frozen Viewer or Commenter link, which plays the published mix and never shows it or **Updating mix**; Editors, play-only links and unpinned links still show stale). Guest mix status carries no Refresh mix action, except for an Editor on a share link. | "No preview", "No premix" |
| Shared audio unavailable | When the host's shared audio is damaged and a live review link has no fresh saved manifest, the alert says **Shared audio unavailable. Ask the host to check the link.** A guest can press **Retry** after the host checks. | "Proxy artifact is incomplete or damaged" |
| Split speakers | Turn one recording of several people into one track per speaker. Every track plays the same audio and goes quiet where someone else talks, so together they sound like the original. The host opens **Split speakers** from Prepare's **Getting ready** section (on a phone, the entry after Sources) or any unsplit track's Source card (or from the track inspector or Commands and shortcuts), enters the required **Number of people** (2 to 8; ShareCut never guesses or pre-fills a count), optionally fills voice names and a short **Voice sample** (source start and end seconds with **Hear sample**), previews the voices and turns with **Find voices** (showing **Hear**, per-turn confidence, **Low confidence**, and **Overlapping speech**), and applies with **Apply split**. The new tracks default to Speaker 1, Speaker 2 and so on when left unnamed, each with **Speaker name** and **Hear** on its own Source card. One Undo puts the single track back. Voices talking at once are not pulled apart: that stretch plays once, on one track. | "diarize", "separate speakers", "demix", "unmix" |
| Move to {speaker} | Range action on one speaker-split track. It mutes the selected span here and reopens it on the named sibling track. Host only. One undo | "reattribute", "move clip", "swap speakers" |
| Overlapping speech | Two or more people talking at once in a split. Before applying a split, the **Split speakers** preview surfaces its duration and tags overlapping turns with **Overlapping speech** so the host can audition them; once split, it plays once on the track of the speaker heard most and Studio does not pull it apart | "crosstalk" and "bleed" in UI copy (bleed is microphone leakage, a different thing) |
| Voice sample | Optional short start-and-end range in source seconds for one speaker in Prepare's **Split speakers** panel, with **Hear sample** to verify that only that voice speaks inside the span before running **Find voices** | "enrollment snippet" in UI copy |
| Export (a mix or a selection) | Render the current mix or a selected range in place. Files are "Unmastered export"; the Commands and shortcuts command is "Export full mix". Bounce is the developer word (MCP `bounce_audio_tool`, `podcast pipeline bounce`) | "Bounce" or "export mix" in UI copy |
| Editable DAW session | A portable ZIP of the saved editable tracks, clips and source audio for another editor | “Master” for an editable timeline |
| Deliverables | Mastered export set | "final export" |
| Part name | Optional name for the files from a Part export, without a file extension. An empty field uses the next Part number. **Keep files** and **Replace files** answer a name conflict. | "File path" |
| Project default | Deliver's loudness choice that uses the project's configured master for the next Episode file export | "Podcast" for the configured default |
| Unavailable export format | A previously selected format no longer offered by the current catalog. Episode file keeps its toggle checked and removable, labels it "unavailable", and omits the size estimate. Export explains "Remove unavailable formats before exporting." | Silently removing the choice or exporting only the remaining files |
| Named loudness export | A separate audio export using Podcast, Broadcast or Streaming loudness. The result carries the name of the choice used for that run | "Master" for a named result |
| Stop sharing | Revoke a review link at once. Links don't expire, so this is how a review link ends (a date set on the CLI is the one exception). The toast says "Link stopped." with Undo for the server's 10 s window | "delete link" |
| End room | Shut down a record room (kills guest + producer links). In the Record stage header it asks when a take is live or anyone is in the room, stops and saves the take, then ends the room; Invite offers it only for an earlier room that is not the Record stage's, where it acts at once. The toast says "Room ended." with Undo for the server's 10 s window | "close room" |
| Online sharing | Making this computer's review and record links reachable from the internet while it runs. Studio connects on its own while a link is live and relay settings exist. Share's status line says what guests can do now (a Record room card says on its own that its links only work on this network), with any fix behind "How to fix" and the online sharing guide; a review or Listen link on a local-network address made before online sharing is set up adds "Online sharing isn't set up on this computer, so only people on this network can open this link. Turn on online sharing to reach anyone." with the How to turn on online sharing link (a record room's card says it instead), and an Editor link whose audio guests can't play from the host's cloud storage adds "Guests can play this link, but its audio comes through this computer's internet connection, which can be slower. Your cloud storage doesn't let guests' browsers play from it yet." with How to set up your cloud storage for guests; neither names a file, a bucket or CORS | "tunnel", "relay", "host token", "relay URL", a CLI command in UI copy |
| Guests can open your links | Online sharing is connected | "Online", "Connected" as a bare label |
| Reconnecting… | Online sharing lost its connection and is retrying; the line adds "Trying again in N s" (a still clock time under reduced motion). Guests may see a brief interruption | "Tunnel reconnecting", "Guests see Host offline" |
| Not reachable online | Online sharing is set up but guests can't open links: it failed, was refused, or stopped responding | "Offline", "Host offline", "Tunnel failed" |
| Sharing setup needs attention | The guest's line when the host's share registry is not private to the host's account, so the host's sharing refuses to run. The guest sees it as a request failure; the host sees the path and fix on their own computer (CLI, Share, owner tools). Never a path, `chmod` or command in guest copy | "internal error", "registry", "permissions", a raw path or `chmod` line |
| Review files need attention | The guest's line when the host's review files are not private to the host's account, so publishing a review mix refuses to run: "The host's review files need attention; ask the host to check them." The host sees the folder and fix on their own computer (CLI, owner tools). Never a path, `chmod` or command in guest copy | "internal error", "permissions", "staging", a raw path or `chmod` line |
| Isn't available right now | The guest's line when the host's review audio or project is missing: "This review's audio isn't available right now; ask the host to republish." or "This link isn't available right now; ask the host to check it." A link whose review version is missing is not turned off; an API or MCP client reads "This link's audio isn't available right now. Ask the host to check it.", and the web page shows its own cover, "This link did not load" with "This link isn't available right now; ask the person who sent it to check it." and Retry. An Undo or Redo with nothing to move to says "There is nothing to undo." or "There is nothing to redo." A refusal that would name a host path and has no line of its own reads "That didn't work; ask the host to check this episode." Fixed copy, never a path, folder name or part of one | "not found", "missing", "internal error", a raw path |
| This published version isn't available | The cover for a pinned review or Listen link whose published version or timeline can't be opened. “Ask the host to publish a new mix and send a new link.” The link stays active and saved guest text is kept. | “This link doesn't open anything”, “snapshot”, a file path |
| Online sharing is off | Set up but not running, or stopped on purpose. Neutral, not an error. A host with no online sharing set up sees no status line; a Record room card carries a note that its links only work on this network | "Offline", "Disconnected" |
| Video will soon pause / Video is paused for guests until next month | Review links have used most, or all, of the part of the month that video may use; the rest is kept for sound, so guests still listen and comment. Every link still opens. Host-facing only; the guest's picture reads "Video paused to save bandwidth; audio continues unaffected." | "bandwidth", "quota", "budget", "relay", a number of gigabytes |
| Online sharing is limited | Online sharing is connected, but the sharing service holds some links back: too many are open at once, or this month's allowance is used. The line reads "Online sharing is limited: some links may not open for guests" with **How to fix** ("Only a few links can be open online at once. Turn off links you no longer need, then start online sharing again." or "Your links have used this month's online sharing allowance. Guests can open them again next month."). Not an error and not retried, so it has no countdown | "Quota exceeded", "Throttled", "Tunnel limited" |
| Can't check online sharing right now. Trying again. | The Invite sheet could not read the online sharing status: at once on the first read, or after two failed checks in a row once it had an answer (one failed check keeps the last line). Neutral, quiet, and it clears on the next good answer; Record room cards say nothing about reach meanwhile | "Tunnel status unavailable", "Failed to fetch", "Offline" |
| Online sharing is unavailable right now | The sharing service has switched online sharing off for this computer. The line reads "Online sharing is unavailable right now." with **Contact support or report this**, the same support link as Help. It shows no countdown and no fix, because nothing on this computer changes it. A guest of that computer sees the host-offline page | "Banned", "Revoked", "Blocked", "Access denied", "Your access key was revoked" |
| This link is paused for now | A guest's page for a link whose host has used the month's online sharing allowance: "Sharing for this link is paused for now because it has reached its limit. Try again later, or ask the person who sent it to check." It never names the host's allowance or computer | "Quota exceeded", "Bandwidth limit", "Over limit" |
| This link is shared through ShareCut | The page a guest sees first, once per browser session, when the link comes from an older copy of ShareCut the sharing service cannot vouch for: "Someone shared this from their own computer. ShareCut hasn't reviewed it, so only continue if you know and trust the person who sent it." with **Continue**. Newer copies never show it | "Warning", "Untrusted", "Unverified host", "Proceed at your own risk" |
| Can't reach the host | A review-link page that is already open and whose host stopped answering (2 requests in a row, with the browser reporting this device online). The save light reads "Can't reach the host", with " · N waiting" when edits wait, and the one status sentence is "Can't reach the host. This page keeps trying." When the browser reports the device offline the light and sentence say "You're offline" instead. Never says the host is asleep, since the open page cannot know | "Host offline", "Server unreachable", "Network error" |
| You're offline | A review-link page that failed to load while this device reports no connection. Title "You're offline", sentence "This page opens the episode by itself when your connection is back.", with **Try now**, which answers "Still offline." while the same cover stays up, or the new cover's title as a sentence when a different cover answers. After the studio has opened, the same words, with **Try now**, are the transcript region's cover. Never says who or what is down | "No internet", "You are offline", "Network error", "Your connection dropped" |
| Waiting to send | A guest's comment or reply the host has not taken yet (#3891). It shows in the list where it will sit, with "Waiting to send" (a row says it in place of its reply count; the card says it under the author), then "Sending…" while a send is on its way. Posting it says "Comment kept. It sends when the host is back." (when this device is offline: "Comment kept. It sends when you're back online."; when the cause is not known: "Comment kept. It sends when you can reach the host."; a reply says "Reply kept." the same way) and clears the field, because the words are safe. The one verb on a waiting item is **Don't send**, with "Comment not sent" and **Undo** ("Comment put back"); it is disabled while "Sending…", with "It's on its way, so it can't be called back." beside it. Taking a comment out takes the replies waiting on it too: "Comment and 1 reply not sent", Undo "Comment and 1 reply put back". The save light reads "N waiting" (the count, never "waiting to send") and Needs attention counts them: "1 comment waiting to send", "2 comments and 1 reply waiting to send". A refusal that arrives while the guest is somewhere else is said once through the status line as the Needs attention summary ("Needs attention. 1 not posted"). A comment or reply the host refuses for good is handed back there as "Your comment at 0:12 was not posted" with the reason, the words, **Copy**, **Dismiss** and, for a comment while the field is empty, **Put it back**; a reply whose comment is gone is handed back with "The comment it answers is gone." Never says the comment is queued or synced, and never offers Edit or Delete on it. A clip trim kept while the host cannot be reached says "Trim kept. It sends when you can reach the host." (never "Trim saved", and no Undo, because nothing has landed to undo). A second trim of a clip that still waits says "This clip is waiting to send. Trim it again once it has." on the pointer and the keyboard alike. A clip fade kept while the host cannot be reached says "Fade kept. It sends when you can reach the host." from the timeline handle or Inspector length field, with no Undo. A fade the host accepts before it queues says "Fade saved" and offers Undo when the edit has a History entry. A Script or range cut or mute the server has not taken yet says "Couldn't cut "glimpse" yet. Your cut is kept and will be sent again." ("sends when you're back online" when this device is offline, "sends when the host is back" for a guest whose host is away; a guest's suggestion says "Couldn't send your suggestion to cut "glimpse" yet. It's kept and …"), with no Undo, and a Script selection clears when its words are marked (a timeline cut keeps its selection): they show as waiting to send until the edit lands, is refused or the page is reloaded ("suggested cut, waiting to send" for a suggestion) | "Queued comment", "Pending comment", "Saved offline" |
| Not kept on this device | A guest's save light when the browser will not keep the saved copy or the edits waiting to send (#3891). The light reads "Not kept on this device" (the phone: "Not kept"), is not an alert and offers no Retry. Its title and the text for assistive technology say why: "Your browser isn't letting this page keep a saved copy. The page still works while the host answers. If the host stops, what you write here is lost when you close the page." (the browser refuses), or "This device has no room to keep a saved copy. The page still works while the host answers. If the host stops, what you write here is lost when you close the page." (no room). The sentence is spoken once through the status line. A reload with the host away adds the first sentence under the asleep or offline cover only when the browser refuses; a full device is not told there. A browser that keeps no settings says once, in the status line, "This browser isn't keeping your settings. They reset when you reload." and the light stays "Saved". A host never sees it | "Storage error", "Quota exceeded", "Offline mode" |
| Episode can't be found | The host's line when the studio's first read finds no file: `ShareCut can't find "{name}". Its folder may have been moved, renamed or deleted.` with **All projects** first and **Try again**. Names the episode, never its path | "not found", "file missing", a raw path |
| Open other path errors | What Home's Open other… path field says when a typed or picked path does not open (#5009), one sentence for each cause, never the server's text or the path: `Studio couldn't find that folder. Check the path, then try again.` when nothing is at the path, `That path is a file, not a folder. Choose the folder that holds episode.sharecut.` when it is a file, and `That folder has no ShareCut episode. Choose the folder that holds episode.sharecut.` when the folder has none (and for a typed path that ends in `episode.sharecut` inside a missing folder). Commands and shortcuts' Open project… shows these two sentences as `Open failed: …` when a recent row's path is missing or is a file; its other failures keep their existing text. A moved card's hint reads `That episode's folder has moved. Use Find… on its card to choose the new folder, or remove the card.`, and on a device with no picker `Type the moved folder's path in the field, then press Open. It replaces this card.` A moved card also shows a visible **Remove from list** button before Find… (#5034). Not the line a project's first read gives; see "Episode can't be found" | "invalid path", "no such file or directory", "not a directory", a raw path |
| Episode can't be read | The host's line when the file is damaged: `ShareCut can't read "{name}" because its file is damaged. Restore the file from a backup, or open a copy of the episode.` with **All projects** first and **Try again** | "corrupt file", "parse error", a raw path |
| Episode in use | The host's line when something else holds the episode: "Something else is using this episode for a moment." with **Try again**. It does not guess who | "lock timeout", "locked by another process" |
| ShareCut isn't answering | The host's line when the studio's own server gives no answer: "ShareCut isn't answering. Check that it is still running on this computer." with **Try again** | "server error", "connection refused" |
| Episode saved by a newer version | The host's line when the server answers `project_version_newer`: `A newer version of ShareCut saved "{name}". Update ShareCut, then open it again.` with **All projects** only, because trying again cannot help until ShareCut is updated. Never the version number or the server's words | "format", "project format", "Internal Server Error" |
| Episode in a format ShareCut doesn't read | The host's line when the server answers `project_version_unsupported`: `ShareCut can't open "{name}" because its file is in a format this version doesn't read. Open it with the version of ShareCut that saved it, or restore the file from a backup.` with **All projects** first and **Try again** | "damaged", "unsupported version", "project format" |
| Support reference | The `R-XXXX-XXXX` receipt shown in Help after a capable relay accepts a diagnostics report (`Report received. Waiting to publish.`), copied with **Copy reference** and retained across `published`, `publish_uncertain`, and `failed` states so support can look up the report. Never shown for local-only exports or legacy relays without receipts. | "report ID", "idempotency key", "status token" |
| Copy issue link | Copies the public GitHub issue address after a diagnostics report is published. **Open published issue** opens the same address. | "Copy report ID", "Copy diagnostics link" |
| Send when online | Explicit opt-in button offered in Help → Report a problem when the user is offline or the report service is unreachable, saving the reviewed description and diagnostics ZIP in private app-data storage for up to 7 days with **Save diagnostics ZIP**, **Open support**, and **Discard** alongside it. Never preselected or automatic. | "Auto-queued", "Upload scheduled automatically" |
| Reports (Help) | Help menu row and view showing saved offline reports and recent receipts with distinct state labels (`Saved on this computer`, `Sending`, `Report received`, `Published`, `Could not confirm submission`, `Needs attention`, `Expired`, `Cancelled`), showing a pending count badge only when pending > 0. | "Outbox queue", "Debug queue" |
| Couldn't open the episode | The host's line for any other failure of the first read: `ShareCut couldn't open "{name}". Try again. If it keeps happening, open Help and choose Report a problem.` with **Try again** and **All projects**. The same words are said whatever the server answered; Help's **Report a problem** then makes a report even though the episode did not open | "internal error", "Internal Server Error", a guess about a newer version |
| Diagnostics couldn't be exported | The report step's line when **Export** fails, chosen by what failed and never the server's words: `ShareCut couldn't save the diagnostics. Check that this computer has free space, then try again.` when the zip could not be written; `ShareCut isn't answering. Check that it is still running on this computer.` when the server gives no answer, or a gateway error; otherwise `ShareCut couldn't export the diagnostics. Try again.` An episode that will not open is not a failure: the zip is made and says so inside | "disk full", a path, "Internal Server Error" |
| Commands and shortcuts | The dialog that searches and runs every command, lists and remaps keys, and holds the Help and Gestures groups. Its header button (magnifier), tooltip "Commands and shortcuts (/)", and the Project menu, More, Stage menu and Settings rows all carry this name; so does the Home Help sheet row that opens it | "command palette" in UI copy; "Palette"; "Search commands and people"; "Shortcuts and gestures" (the Home Help row's old name) |
| Word list | This episode's list of spellings Studio applies the next time it cleans up the transcript, or when the host chooses **Apply to transcript**. Offered as **Add to word list** on a Fix text toast and on a Review unsure-word fix toast (host only, and only when the server says the fix teaches a spelling the list lacks); never added on its own. The Added toast says "Added “Wazzu” to this episode's word list" and its **Undo** (named "Undo add to word list") removes the word. Undoing a fix whose word was added this session says "Undid the fix. “Wazzu” stays in the word list" with **Remove from word list**; it never removes the word by itself. Going back to an earlier point in History past such fixes says "Went back to \"Intro\". “Wazzu” stays in the word list" (or "3 words stay in the word list") with **Undo** for the go back and **Remove from word list** (**Remove all from word list** for several); Remove says "Removed 3 words from the word list" with one **Undo**. Shows the learned spelling, not the typed phrase, and never the number of matches. Prepare's Help the transcriber lists the words newest first with Remove (Undo puts it back); from 7 words, and until the list is empty, it adds **Search the word list** and **Sort** (Newest first, A to Z), with a status line "3 of 87 words" or "No words match “zor”." and **Clear search**; a word the cleanup cannot use reads "Not used. Another spelling for these words takes priority." **Apply to transcript** always applies the whole list, names the object, never shows a count, and reports what changed: "Applied the word list in 3 places." with **Undo** (named "Undo apply word list"). | "learned rule", "custom dictionary", "glossary entry" |
| Storage | The sheet Settings opens (and the **Storage** command) for where this episode's originals are kept: **On this computer** or **On this computer and in your bucket**, copying, getting originals back and this computer's buckets. Host only, with an episode open | Cloud sync, backup, offload |
| Bucket | An S3-compatible bucket you own (Cloudflare R2, Backblaze B2, AWS S3, a NAS) that keeps a checked copy of an episode's originals. **Connect a bucket** saves it on this computer; its key is never shown again | Cloud account, profile, remote, BYO (in UI) |
| Originals | An episode's recordings and imported audio as they came in, before any edit or render. Studio copies new ones to the bucket by itself, **Copy now** copies them when asked, **Check copies** verifies them, **Free up space…** deletes the copied ones from this computer and **Get originals back** downloads the ones only in the bucket | Source files, masters, assets |

Why this matters: Surface 2's audit found users confusing producer
(a record-room link) with the review-role dropdown — the table above
is the fix, enforced in copy review.

## Control placement rules

- **Bottom zone is for doing; top zone is for knowing.** Primary and
  frequent actions live in the bottom easy-reach zone; the top is
  reserved for titles, status, and infrequent controls. (Surfaces 1,
  3, 5 — the phone Stage tab bar, the Player bar and the Find-more confirm sheet are the reference
  implementations, with Undo and Redo in the compact inspector header
  while a selection is open and Zoom beside them; the REC chip stranded in
  the top bar is the violation, and zoom buried in the top overflow menu was
  one until #1028. Desktop uses visible transport Undo, Redo, Zoom out, and Zoom in under the owner decision in #1326.)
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
  click, never a surprise error after the round trip. Copy the
  Join sheet pattern: the disabled "Join and record" button + an
  `aria-describedby` reason next to it. `Button`, `ToggleButton` and `CommandButton` omit the
  native `disabled` prop: pass `disabledReason="..."` (what is missing
  and what to do), and the control is disabled, described with it and
  shows it in its tooltip. A reason touch users must see (no hover) also gets a visible
  note: `useDisabledReasonNote(reason)` returns the `<p>` and the
  `aria-describedby` to spread on the control. Only `undefined` means enabled; an empty or whitespace-only
  reason uses "This action is unavailable right now." `CommandButton`
  preserves an explicit blank reason and guards pointer activation. These
  generic shared controls still use native disabled buttons with tooltip-only
  reasons, which a keyboard or touch user does not see. A control a person
  reaches by key or touch uses `aria-disabled` instead, keeps the same node
  focusable, guards activation, and points to a visible reason beside it
  (`aria-describedby`). Remove the reason to restore activation. Applies to
  transport Play, Land mid-take, Start with blockers, Leave while uploads pend,
  Find's Replace all ("No matches to replace. Change the search
  first.", "Enter text to find first.", "Enter replacement text with a letter or a number to replace."),
  the track inspector's Clear clip light ("No clipping to clear."), the link
  row's Pin (the row's own reason: "Set when the link is made. Stop sharing and
  make a new one to change it." on a made review row, its own note on the Listen
  row, a wait note while busy), the
  pending-edit Suggested and A/B preview modes, the
  Inspector footer's play action (for a guest who hears the full mix only, or a share that cannot play audio; the
  note shows below the action, and not while the preview is only preparing) and a
  boundary mark a viewer cannot edit (its reason shows on focus and on tap),
  and Undo and Redo in the header, Player and Inspector takeover (dimmed, no hover
  highlight; pressing one shows its reason briefly as the status toast and
  announces it politely, without moving focus, while hover and focus alone show
  nothing; the reason is also a screen-reader-only description plus the tooltip,
  so the dense transport does not shift, and while history is loading they have no reason).
  Native `disabled` stays for a short wait the control itself caused, such as
  a boundary edit saving; the footer's play action is the exception, which
  stays `aria-disabled` while its preview prepares (no note then, the busy
  label is the status). The Track Inspector’s Effects switches stay disabled
  during a save. The Effects section keeps a shared visible wait note in view,
  with one live accessible description for all affected switches until the
  action settles. (Surface 1.)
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
the empty state, not a separate discovery task.

- Do: "No tracks yet. Import Audio adds one dialogue track per
  file." [Import audio]
- Do: "No record room yet. Creating one copies a guest link you can
  send." [Create record room] (replaces the "Mint a record room from
  Share…" dead end — Surface 1)
- Don't: bare "No comments in this filter." with no path back to the
  unfiltered list. (Surface 6 copy inconsistency)
- Keep voice consistent: "No {things} yet" + action. Audit existing
  copy against this when touching a surface. (Surface 6)
- Do: the Prepare word list says "No words yet. When you fix a misheard
  word in Edit or Review, choose Add to word list to keep its spelling for
  this episode." The words only arrive from a fix, so the line names that
  step. Its load failure says "Couldn't load the word list." with **Try again**.
- Do: Apply to transcript says what it did, not what it might do: the toast
  reads "Applied the word list in 1 place." or "... in 3 places." with Undo,
  or "Nothing to change in the transcript." with no Undo. While a run is
  going the button stays focusable and says why: "You can apply the word list
  when the run finishes." The intro line never promises that words fixed by
  hand stay as they are.

## Errors and confirmations

- **A stale Insert segment preview needs a new review.** Show the reason in
  the card and offer **Refresh preview**. Keep **Insert** disabled until the
  new summary appears. If the server refuses a queued insert after reconnect,
  tell the host in **Needs attention** to open **Insert segment** and check
  a fresh preview.
- **Destructive confirmations use the app's `Dialog` with a
  `Button variant="danger"` action — never `window.confirm()`.**
  Native confirms are unstyled, can't carry consequences, and bypass
  the announce pipeline. Code asks with `gui/web/src/feedback/ask.ts`:
  `await askConfirm(...)` opens the app's `AskDialog` (mounted once in
  `App`, so Home and a project both answer it; the shared
  `Dialog`, a bottom sheet on phones) with the consequence, Keep first
  and focused, and the action last, `danger` when it discards work. While
  it is open it holds every app shortcut, as the native `confirm()`
  did, so nothing changes behind the question. A path is asked on Home
  (Open other…), never in a dialog. #1027
  and #1031 replaced every native dialog, and oxlint's `no-alert` rule
  rejects new ones (see Governance). The
  Find-more confirm sheet (named target,
  Cancel safe-left, action right) is the model. Inside an open
  `Dialog`, confirm in place with `ui/InlineConfirm` instead of
  stacking a second dialog: the row swaps its actions for the
  consequence, Keep first and focused, the danger action last. Escape
  keeps (cancels) the open confirm before it closes the dialog. A step
  the server can take back is not asked at all: the Invite sheet's Stop
  sharing acts at once and the toast offers Undo for the server's window
  (below). End room in the Record header is the exception, because a revoke
  strands a take that is not saved yet and Undo cannot bring that back: it
  stops and saves the take first and asks only when a take is live or someone
  is in the room (below). (Surfaces 2, 5, 6.)
- **End room stops and saves the take, and asks only for people.** The Record
  stage header's End room is the door for the current room: it asks in the
  app's confirm dialog when a take is live or anyone besides the host is in the
  room ("End room for 2 guests? Recording stops and saves."), stops the take,
  waits for it to be saved, then ends the room. Invite shows End room only for
  an earlier room that is not the Record stage's and not the newest room, once
  the host's Record state is known; it ends that room at once and the toast
  offers Undo. It does not check that room for connected guests or unsaved
  takes. After an end or its Undo the Record stage looks the room up again, so it
  says "No record room yet" or shows the restored room without a reload.
  (Surfaces 2, 5, 6.)
- **Confirm copy names the target and the consequence** in human
  terms: "Remove the reference track? [Keep track] [Remove track]". Never a
  raw token. (Surface 2.)
- **A link or room that ends offers Undo for the server's window.** Stop sharing
  says "Link stopped." and End room says "Room ended.",
  each with an **Undo** action on the toast. Undo says "Link restored." or "Room
  restored." The toast leaves half a second before the server's window closes,
  even while hovered or focused. While that Undo is available, confirmations for
  creating or copying links stay in the share status line. A second Stop sharing
  or End room says "Undo is still available." A failed request leaves the same
  Undo available for another try within the window. If the server refuses a
  restore, the toast says why, such as "Too late to undo." or "Another room is
  live, so this one stays ended." (Surfaces 2, 5.)
- **Feedback must be visible, not screen-reader-only.** Almost
  every `announceStatus` shows the same string in the app toast
  (`feedback/FeedbackToast`, built on `ui/Toast`): one toast at a time,
  centred at the bottom above the Player bar on desktop and tablet. On a
  phone it docks above visible bottom chrome, including Edit actions and the
  raised Inspect grip. A visible compact inspector instead
  supplies a host first inside the same body scroller as its fields, below
  the pinned header. Feedback preserves selected half and full heights. A focused
  field or just-pressed control keeps its place when feedback arrives. When
  feedback and a full native label cannot fit together, ordinary body scrolling
  exposes either. The same card pauses expiry while clipped and retains its
  remaining visible time across host changes. Undo, Redo, resize and Close stay
  fully visible. Keeping visible controls and native labels clear is required;
  compact feedback participates in layout rather than covering fields
  ([gui-mobile.md § Feedback toast](gui-mobile.md#feedback-toast)). The shell's single
  live region speaks it, once per announcement, even when the same text
  repeats.
  Apart from the Invite status line below, only a status that a persistent control already shows (a job's
  Status row on Deliver, the presence avatars, the Needs attention summary, a job failure row, or the open touch target chooser, whose count its menu name carries and whose lift hint its caption shows) passes
  `{ toast: false }`. A job with no persistent row toasts instead: Edit's
  Export shows "Exporting 0:01–0:03 (full mix)…" with Cancel while it runs,
  a phase subtitle and elapsed time after two seconds, and a hairline for known
  progress. Only phase changes and quarter-progress milestones speak through
  the existing live region without replacing the toast.
  The toast shows "Cancelling export…" after Cancel, and its outcome replaces that toast in
  the same place ("Exported …", "Export cancelled." or "Couldn't export … Try
  Export again."). The running toast can be dismissed; Cancel export stays on
  the Action bar. The open Invite sheet's status line is that exception:
  it is not a persistent control, but while the sheet is on screen it takes
  the sheet's share confirmations with `{ toast: false }`, so no toast covers
  its Copy buttons. It shows the latest one: the next one replaces it, and
  making or stopping a link, a project change or the sheet closing away from
  Deliver clears it (a refused copy's line leaves after 30 s). While the sheet shows an error (a record room made with notes shows them as one) or the
  Refresh mix notice in its place, the confirmation is not drawn: a phone's
  screen reader still speaks it, and on the desktop's modal sheet, which
  makes the shell's live region inert, it is silent (#5181). Resolving a
  comment in the Review queue uses the same toast, with
  a `reverse` Undo that reopens the comment. A failure passes
  `{ tone: "error" }` and reads in the error look: it names what failed and the
  next step, never an environment variable, a path or an id. A message about a
  gesture (a target armed) passes `{ gesture: true }` and clears when the
  gesture ends or the mode changes. A multi-minute
  export whose only "done" signal is invisible is a high-severity bug.
  A receipt that cannot be verified says "Export failed. The export result
  could not be verified. Try exporting again." The existing row shows it and
  the shell speaks it once, including after leaving Deliver. A coincident
  verified result keeps its own success toast; the failure does not enter it.
  Changing the formats, encoding settings or loudness target makes the
  Episode file "Export is out of date". "Edited since export" remains for
  canonical edit-only staleness, including approved clips and chapters.
  Restoring the exported choices checks the settings again. When the check
  cannot confirm current settings, the Episode file keeps the success summary
  and measurements and says "Current export settings could not be checked."
  The Listen link stays unhighlighted until a check confirms a current
  canonical export. A settings check does not announce a second success.
  A refused Feed repair keeps the next loudness choice. An admitted repair
  selects Project default.
  Delayed running feedback cannot replace a delivered receipt failure. Ordinary
  progress from a detached follower remains eligible, but cannot claim success
  without verification. Failures are sanitized before joining unrelated progress.
  (Surface 6.)
- **A press answers at once, and a long one says it is working.** Make the
  action fast first: a slow command is a defect to fix, not a state to
  decorate. Work that stays long after that shows, in place beside the
  control that started it, what is running ("Cutting 86…") and, past
  two seconds, how long it has run. It shows no percent unless the host reports
  a real total ([progress.md](progress.md)). The control stays disabled with
  the busy reason, and the status clears when the command ends, leaving the
  result toast and its Undo. The Review queue's Cut all and Shorten all use
  this working line (#1491, #2165). While a recording transport command is
  pending, the host dock prints and announces the available reason, falling
  back to **Wait for the current action to finish.** The disabled Record button
  and the paused Stop control refer to the same note, which updates when the
  command settles (#1686).
  A job that outlives the panel keeps a persistent row where it started
  (Deliver's Status row), or, with no row, a running toast with Cancel
  (Edit's Export, #5225).
- **Destructive list actions get toast-with-undo.** Approve, reject,
  skip, blade, trim: after the mutation, a transient confirmation
  with an Undo action. The History tab is the backstop, not the
  interface. (Surfaces 3, 4.) A reviewed-pass approval gets one
  pass-level undo, per UI philosophy § 1. Pass `{ undo:
  replyHistoryHead(reply) }` to `announceStatus`: the toast's Undo names
  the history entry the command recorded, shows only while that entry is
  the latest, and goes away once anything else moves history. The server
  refuses an undo whose entry is no longer the latest, and the toast then
  says "Can't undo: the project changed since. Nothing was undone.", so
  it never reverses someone else's edit. An Undo or Redo pressed while this
  tab's own edit is still saving waits for that edit and then runs on it, so
  it never reverses the edit before the slow one and the tap is never lost.
  A control whose Undo or Redo would wait says so in place, "Undo ready after
  save" (the toast's note, the header button's description), and a press says
  "Undo runs after save" on every surface (toast note, status line for Mod+Z,
  header and gesture) instead of looking dead. A toast's Undo stays pressable
  while an edit is saving: the press waits for the save and runs only if the
  toast's change is still the newest step. If a later edit landed first, the
  server refuses and the status says "Can't undo: the project changed since.
  Nothing was undone." The refusal always shows as a toast in place of the
  toast whose Undo was refused, so the Undo button never disappears without a
  reason; only a toast that still offers Undo for a different, newer step keeps
  its place (#1690). For a logical approval recorded across two commands,
  the first toast's Undo is refused and the pass toast's Undo takes back both
  edits (#1677). Transcript word fixes, Suppress, Ignore and Restore, a range Cut or
  Mute, single pending-edit Cut and Keep (Approve and Reject on the Action bar for a split, an exact range or a suggestion with no accept action; Leave and Reject for a leave suggestion), the Review queue's group verbs (which confirm inline only when the gate holds), track reorder and track removal offer it; blade, trim and the other timeline edits
  still need to adopt it.
- A stale fade gesture says "This clip changed. Nothing was saved. Adjust the
  fade again." Timeline handles and phone nudges use the visible announcement;
  Clip Inspector fades announce it the same way ("Fade in not saved: ..."; trim, join and Ripple delete errors show in the sheet). Repeat the gesture against current values.
- A server that never answers says what happened to the work. A save
  waiting on it says "The server didn't answer. Nothing was saved." The
  Seam pill rolls a join with a pointer drag and saves on release, so a hung
  save says the same and leaves the join where it was. While a project's load has failed, the stage body (on every stage, with or without a
  project already open) says one fixed sentence chosen from the kind of failure,
  never the server's words, announced as an alert. A guest reads the sentence the
  review-link page reads for the same cause (see `ux/pages/screens/guest-share.md`);
  a host reads the sentence for an episode that can't be found, can't be read, is
  in use, is open elsewhere, isn't answering, was saved by a newer version, is in a
  format this version doesn't read or couldn't be opened (Terminology).
  The title is "Could not load the project" ("The transcript didn't load" on
  Review), except "The host's computer is asleep", "You're offline" and "This
  episode isn't open on this computer", which keep the title of the same cause
  elsewhere. **Try again** (a guest's **Try now** under those two titles) keeps its
  place and focus and reads "Trying…" while it runs; a status line says "Trying
  again…" and then "Still …" for the same failure or the new cause, and the sentence
  does not change. When a different cover answers the press, focus stays on the
  button if the new cover still has one, wherever it sits, and otherwise moves to
  the new cover's title. A host's cover also has **All projects**: alone for a newer-format episode
  (trying again cannot help), first for an episode that can't be found, can't be
  read or is in a format this version doesn't read, and second for one that
  couldn't be opened.
- **Form errors are wired, not just shown.** `Field` sets
  `aria-describedby` to its error; `InlineError` carries
  `role="alert"`. Fix the primitives once; every caller inherits it.
  (Surface 6; #1031 moved this into the primitives: `Field` owns the
  ids and hands its control `aria-describedby` and `aria-invalid`
  through a render prop.)
- **Announce each error once, at the urgency it deserves.** An error
  caused by what the person just did is assertive (`InlineError`'s
  default, `role="alert"`). An error kept in loaded or background
  state, such as a failed job or a settings load, is polite
  (`origin="state"`, `role="status"`) and speaks only when it arrives;
  showing the saved line again after a tab switch or remount stays
  silent.
- **Heavyweight actions get a dialog, not a menu item.** Starting a
  minutes-long mastered export from one menu tap with no cancel is
  the wrong weight for the interaction — give it the Deliver foot with
  a progress row and Cancel. (Surface 5.)

## Copy patterns for buttons and links

- **Verb-first labels.** "Create link", "Copy guest link", "Stop
  sharing", "End room", "Open Record stage", "Import audio". Never
  "Click here", never a bare noun that hides the action.
- **Decision actions first.** In action rows, the actual decisions
  lead: Apply / Skip before Preview / Go to. Most-likely-first in
  menus too. (Surfaces 4, 5.)
- **Menus: grouped, ordered, short, single.** Related items grouped
  with separators; most frequent at top of group; destructive last;
  no duplicated paths to the same action ("Open Record stage" twice in
  one dialog — Surface 2); the overflow "Project" section keeps New /
  Open, then the Export pair adjacent, then Share / Record room, with
  Help under View. In the phone Listen hero, timeline-only actions stay in
  the Timeline menu and keyboard hints are hidden. (Surface 5 — Apple HIG
  menu grouping.)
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
- [ ] Every interactive target is at least 44 CSS px (2.75rem), or
  has invisible hit-area expansion (`::before`/`::after` slop) on
  coarse pointers (every `.ui-control` variant and action pill carries `--touch-min` on a coarse pointer through one rule in `ui.css`, #1315, #1388). Token floor: `--tap-min` ≥ 2.75rem (today 1.5rem in
  `gui/web/src/styles/theme/brand-tokens.css`; #1032 tracks target-size coverage).
- [ ] Dense canvas targets (envelope points, edges of short clips, pending
  handles) may draw smaller than 44 CSS px only through the dense-target
  pattern: the hit area grows invisibly toward 44 px where there is room; a
  crowded touch resolves to the nearest target, with a way to pick the exact
  target when several sit under the finger (design in #1051); the selected
  target is fully editable from 44 px inspector controls (numeric fields and
  nudges), so no edit needs a precise drag; zoom and a magnifier help while
  dragging; and the keyboard steps through targets. This is WCAG's
  "equivalent control" exception (2.5.5, 2.5.8) plus a dragging alternative
  (2.5.7).
  `gui/web/e2e/touch-floor.spec.ts` sweeps every control on a coarse pointer
  (every phone mode, the tablet and landscape shells and the transport menu) and fails on any under 44 CSS px that is not one
  of its named exceptions: canvas dense targets (the trim handles, fade
  corners, the marker lane's markers (the `+N` chip's list is the equivalent) and the pending edit's hit area and handles, whose
  size follows time on the timeline; a selected pending edit grows its
  handles to 44 px, and the Comments and Edits lists are the equivalent
  controls), inline transcript words (a taller
  hit area would take the next line's taps; the speaker and time buttons are
  44 px; the transport seeks at 44 px; the ruler is 24 px by design and sits in the `DENSE` exemption of `e2e-compat/reachability-sweep.spec.ts`), the track reorder grip (Move up/down are the
  44 px equivalent), and tablet status chips (the tab strip carries the same
  actions). A new exception needs a line there and here (#1422).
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
where the two overlap. This document is linked from all of these so a
new contributor or agent finds it in under a minute:

1. `AGENTS.md` — the Architecture list and the "Docs in sync" table
   (row `user-facing-copy-and-controls` in
   [`contracts/docs-sync.json`](../contracts/docs-sync.json)).
2. `docs/contributing.md` — frontend section; the PR checklist item
   below lives here.
3. `README.md` — one line in the Documentation list.
4. `ux/` onboarding pack — linked from [`ux/README.md`](../ux/README.md)
   and the UX brief. This document is a trigger of the `ux-pack` gate
   rule in `contracts/docs-sync.json`, so a change here fails CI
   unless the pack is updated or the rule is waived.
5. `.agents/rules/gui-styling.md` — for target size and placement.

**Enforcement.**

- PR checklist item (in `docs/contributing.md`): "User-facing copy and
  control placement follow `docs/communication-philosophy.md`
  (terminology table, placement rules, mobile checklist)."
- Existing checks carry specific rules. oxlint's `no-alert` rule
  (`gui/web/.oxlintrc.json`) is an error with no per-file exceptions,
  so any `alert()`, `confirm()` or `prompt()` call fails lint. axe
  runs in Vitest (`gui/web/src/test/a11y.ts`) and Playwright
  (`make test-web-e2e`) and catches missing names, invalid roles, and
  missing labels. `Field` wires its own hint and error, and its tests
  pin that. axe does not check that every target meets 44px; review
  checks that until #1032 lands.
- The `user-facing-copy-and-controls` docs-sync row is advisory. It
  cannot detect a renamed concept, so copy review is what keeps the
  Terminology table current.
- Overrides require explicit maintainer approval — same convention
  as the existing "no `*-disable` / `noqa` without explicit
  approval" rule. `window.confirm()` and sub-44px targets outside
  the dense-target pattern are "never" rules: ship them only with
  maintainer sign-off recorded in the PR. A terminology slip is
  fixed in copy review and needs no sign-off.

**Evolution.**

- Changes come as PRs against `docs/communication-philosophy.md`,
  approved by the maintainer (calebn). Minor copy-pattern additions
  may ride along with the feature PR that motivates them; new rules
  or terminology changes get their own PR.
- Agents pick up updates automatically: the doc is linked from
  `AGENTS.md`, which is live context — no caching, no separate
  sync step. When a rule changes, the PR updates the checklist and
  the ux-pack trigger in the same change.
- If a change here conflicts with the UI philosophy, call out the
  conflict in the PR for a decision and record the outcome in
  § Reconciled with ui-philosophy.
- Keep a short "Changelog" section at the bottom of the doc noting
  date, rule added/changed, and motivating finding, so future
  audits can trace why each rule exists.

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

1. **Rule status.** The draft called itself "binding, not aspirational" and
   its checklist "audited findings, not aspirations". The UI philosophy states
   requirements and says they are not evidence of shipped behavior. This guide
   now binds new and changed work and makes no compliance claim about current
   surfaces. The surface issues track the gaps.
2. **Precedence.** The draft named itself the single source of truth. The UI
   philosophy says to raise a conflict in the PR for a decision. This guide is
   the source for voice, terminology, placement, and ergonomics, the UI
   philosophy wins on overlap, and new conflicts go to the PR.
3. **Menu-only actions.** The draft said every menu action must also be in the
   main UI. UI philosophy § 4 lets infrequent actions live in More or the
   overflow menu. Only frequent actions now need a direct control.
4. **Capabilities per shell.** The draft required every desktop capability on
   every shell. UI philosophy § 4 keeps some options one deliberate action away
   and speaks of actions "on a shell that supports it". A capability may now
   sit one action away, and a shell drops one only by a documented decision.
5. **Touch target floor.** The draft said 44pt/48dp. UI philosophy § 7 says at
   least 44 px. The floor is 44 CSS px (2.75rem). Dense canvas targets meet it
   through the dense-target pattern in the mobile checklist, which § 7 now
   names too.
6. **Bulk approval and undo.** The draft asked for toast-with-undo on each
   approve and left bulk approve open. UI philosophy §§ 1 and 3 limit bulk
   approval to a reviewed pass without low-confidence items and give it one
   pass-level undo. Both rules now say so.

One more change comes from the owner's share-link decision of 2026-10-06, not
from the UI philosophy. Links do not expire and are revoked by hand. The
draft's "expiry management lives in Share" now reads "link revocation", and the
example confirm no longer mentions expiry. #1027 removed the Share dialog's
record-link expiry copy; the dialog now says links don't expire.

The port also corrected references that no longer matched the code. The
`ux-pack` rule in `contracts/docs-sync.json` replaced
`scripts/check_ux_pack_sync.py`. The repo has no PR template, so the checklist
item lives in `docs/contributing.md`. `Dialog` has no `danger` variant;
`Button` does. The automatic `Field` and `InlineError` wiring was not
shipped at the port; #1031 shipped it. The adjacent MCP note shipped in #1027.

## Changelog

- 2026-12-26 A Cut in the Edit Script strikes the selected words as soon as the server has made it (#6503), also while the new transcript is still being fetched, with the existing struck look and "(cut)" name. Nothing is struck before the reply, so a cut that is refused, queued or only suggested never shows as cut. No new wording or term.
- 2026-12-26 A guest's video piece that the host received but could not add to the project is offered as a copy once the room page learns of it (#6789). The page says it was sent but isn't in the project yet, never that it is saved, and once it knows, never that the page can close; the list is headed **Video to save from this device**. No new term.
- 2026-12-25 Every hover tip is the ShareCut Studio bubble (#6729): controls, rows and icons that used the browser's own tooltip now show the shared one, on hover and keyboard focus, with the same words as before and never on touch. No control's name changes.
- 2026-12-26 Video edits that took a while say when someone else was faster. An auto-frame that finds a newer crop says what it found, then "The crop changed meanwhile, so the newer one stays.", with no error, because nothing went wrong. An overlay whose words were cut while its file was copied is not added: "That part of the show was cut in the meantime. Pick another time." When all that was watched of a live switch is gone: "That part of the show was cut in the meantime, so the switch isn't saved." A typed clip range where other sound plays by the time it is exported: "Someone edited the episode, and other sound plays in that range now. Pick the range again." No new term.
- 2026-12-26 When the video cache has no room for every preview, the ones around the playhead are kept (#6034). While they are made the line reads "Preparing video around the playhead" with **Cancel**, and then "Video previews are kept around the playhead". Both add "The video cache is full, so elsewhere the video can look softer or be missing until you go there." There is no bar, because the count never reaches the end, and no **Try again**, because Studio goes on when the playhead moves. It is spoken once. This replaces "Video previews have used all their disk space". No new term.
- 2026-12-26 The Video studio's Overlays and Export tabs speak of people, times and files. An overlay is named by what it is, who it is about and when it shows ("Remove lower third Ann, 0:10 to 0:14"), never by its id. Times show as m:ss.s and can be typed that way or in seconds. **Row** counts from 1 at the bottom in both forms, and a taken place says so ("Row 2 already has an overlay from 0:10 to 0:14. Choose another time or row."). Export says "Length 1:00:00 · about 3.4 GB · 120.0 GB free", lists what is in the way under "To export, fix this:", and ends with "Exported episode.mp4 (3.4 GB, 1:00:00)." beside **Show in folder** in the app or **Download** in a browser. No line names an encoder, a piece or a preset's code. The Terminology table gains Row and Send to another video editor.
- 2026-12-26 Refusals about caption and camera files fit in one line. **Make caption file** that can't write says "Couldn't write Tea captions.srt. Close it in other programs, or check the disk, then try again.", or that the disk is full. A search for a camera file that finds several says what to do first, then names them, and shortens a long name in its middle: "Search a folder that holds only the right file. It could be any of these different files: monday/…/C0001.MP4, tuesday/…/C0001.MP4." **Mark the word being said** is off for SRT and VTT: "SRT and VTT files can't mark a word. Choose ASS." No new term.
- 2026-12-26 A job that can't be combined with an edit made meanwhile says what changed and what to do, with no ids: "The cuts changed while this was running, so its result wasn't saved. Run it again." The first words are "The video", "The tracks" (one added or removed), "A track's settings", "A clip's settings" (its volume, fades or mutes), "The transcript", "The volume or the music", "The comments", "The chapters", "The suggested edits", "An undo or redo changed the project" or, for more than one, "The project". A camera that someone changed while its sound was listened to is named in the sync line: "Wide was changed while ShareCut listened, so it stays as it is now. To use its sound instead, press its Sync button." A saved clip cut out while its video export waited says "This clip was removed from the episode, so it can't be exported."
- 2026-12-25 The host's Record screen says where recordings go (#6124): **Recordings are saved on this computer.** or **Saved here first, then copied to your bucket.** It never says recordings stay on this computer. Guests do not see it.
- 2026-12-25 Studio copies new originals to the bucket by itself (#6124). The bucket choice says **Originals are copied to {bucket} automatically. They stay here until you free up space.** It starts no toast; only a failure says something, once, with **Open Storage**. **Free up space…**, the bucket choice and **Remove** stay usable while it runs, and stop it. No new term.
- 2026-12-25 The host's Record stage words what waits in temporary storage (#5268): each line says why the recording is there, the next step if the host has one, and "Temporary copy deleted by {date}." No line promises a retry or calls the audio safe. The pill reads Received only when nothing of theirs is stored, held or missing, and adds the labels **Takes received**, **Room tone waiting** and **Not confirmed**. The first two show today for direct-route room tone; the lines and **Not confirmed** are dormant. A toast for a recording nothing names reads "A recording needs attention. Open Record to see it." A held take no longer reads Sending. Spec deviation recorded in docs/gui-surface-audit.md; the frozen spec is unchanged.
- 2026-12-25 The Storage sheet gets **Free up space…** (#6124). The confirm names the count, the bucket and what fetches the files back, and notes that some edit checks wait for them; **Keep them here** is the safe choice. The radio help no longer says originals always stay here. While it waits for other work on the episode it reads "Waiting for ShareCut to finish with this episode". No new term.
- 2026-12-23 Originals in your own bucket get a Storage sheet (#6124, host only): Settings lists **Storage** first among the rows that open another sheet when an episode is open, and the command palette has **Storage**. The sheet connects a bucket (checked by writing, reading and deleting a test object), keeps originals **On this computer and in your bucket**, copies with **Copy now**, verifies with **Check copies**, stops a copy (finished copies are kept) and brings originals back. Failures are worded by code, never by the service's message, and a bucket key is never shown again. The Terminology table gains "Storage", "Bucket" and "Originals". Spec deviation recorded in docs/gui-surface-audit.md; the frozen spec is unchanged.
- 2026-12-23 A recording check whose request failed says so (#6513): the Prepare row reads "Trying again in a moment" while it waits to run the check again, instead of "Waits while audio plays or other work runs" with nothing else running. A check the server put off because other work runs keeps the old line. No new term.
- 2026-12-22 A short upload outage stays calm (#6511): "Saving stopped." waits for 30 s of failed retries for network trouble, and shows at once for a refusal. On a paused take the upload outage alert says "Your recording is kept on this device." rather than "still recording".
- 2026-12-22 Select after a tap, and turn times that stay visible (#6562): on a phone, tapping a Script word still seeks and places the caret, and the dock now leads with **Select**, which selects that word so Hear, Cut and Fix text appear without knowing about touch and hold. It is for the host and an Editor; Viewer and Commenter links do not show it. On desktop, each turn's time is always visible in muted text instead of appearing on hover. Before this, both were hidden behind a gesture or a pointer.
- 2026-12-22 One loudness control for Prepare and Deliver (#6512): each preset keeps its LUFS number and adds a plain line under the control ("Apple Podcasts and most podcast hosts", "TV and radio", "Spotify and YouTube"), and Deliver's row starts closed. The Player's mix link reads **Refresh mix**, the one name for that action; **Refresh preview** is only the Insert segment card's.
- 2026-12-21 The host can start without a guest who has the link open but has not joined (#6511, REC-01, Stage-Spec-Approved 2026-12-21): Record stays enabled, and Record or R opens a popover on the button, "Ava hasn't joined and won't be recorded." with **Wait** (focused) and **Start without Ava**; two people read "Ava and Cy haven't joined and won't be recorded." with "Start without Ava and Cy", three or more or an unnamed guest read "Start without them", and "rejoined" stands in for "joined" when everyone listed took part in an earlier take. A refused Start reads "Ava needs to join again, so the take didn't start." and an older Start that lost the race reads "The take changed on another screen. Press Record again." A guest who is not in a running take reads "Not in this take yet" on their tile, and a guest who left and never took part has no tile. The guest's Join sheet gains "Maya is already recording. You'll be recorded from the moment you join." (paused: "The take is paused. You'll be recorded when it resumes."). The CLI and MCP name each pending guest with an id and take `--without` and `without`. The "Waiting for Ava to accept recording." row is retired. No new term.
- 2026-12-21 Going back in History past fixes whose word was added from the toast offers to remove them (#4455, host only): "Went back to \"Intro\". “Wazzu” stays in the word list" (several: "3 words stay in the word list") keeps **Undo** and adds **Remove from word list** (**Remove all from word list**); it never removes by itself and drops when History moves again. Toasts: wordList.wentBackStillListed, wordList.wentBackStillListedMany, wordList.removedMany, wordList.readdedMany, wordList.notRemovedMany, wordList.notAddedMany. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-21 Prepare's Word list gains search and sort (#4455, host only): from 7 words, and until the list is empty, a **Search the word list** field and a **Sort** menu (Newest first, A to Z) sit above the rows. A status line reads "3 of 87 words" while words match and "No words match “zor”." when none do, and **Clear search** appears while a search is set. A search shows every match and hides "Show all N words". Spec deviation: spec-review-deliver.md CMP-WORDLIST has no search or sort control; recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-20 Prepare's Word list gains **Apply to transcript** (#4455, host only): a quiet text button under the intro line, shown while at least one word is in use, never with a count. The intro line now reads "Applied the next time the transcript is cleaned up, or now with Apply to transcript. Removing a word does not change the transcript." While a pipeline run is going the button keeps focus and `aria-disabled`, with "You can apply the word list when the run finishes."; in flight it reads "Applying…". Toasts (`wordList.applied`, `wordList.applyNothing`, `wordList.applyQueued`, `wordList.applyBusy`, `wordList.applyRunning`, `wordList.applyFailed`): "Applied the word list in 1 place." / "... in {n} places." with **Undo** (named "Undo apply word list"), "Nothing to change in the transcript." (no Undo), "Apply queued. Still sending.", "Couldn't apply the word list yet: the episode is busy." with **Try again**, "Couldn't apply the word list: wait for the run or export to finish.", "Couldn't apply the word list. Try again." History step: "Applied the word list". Specified in spec-review-deliver.md CMP-WORDLIST (Stage-Spec-Approved 2026-12-21). No new term.
- 2026-12-19 Fix text and Review unsure-word fixes offer **Add to word list** on their toast (#4455 PR5): the toast keeps "Text fixed: Wazzu" or "Fixed “wazoo” to “Wazzu”" and gains the button beside Undo and Dismiss, only when the host's server says the fix teaches a spelling the list lacks, and never for an Editor on a review link. Added toast: "Added “Wazzu” to this episode's word list" with Undo; a History undo of such a fix says "Undid the fix. “Wazzu” stays in the word list" with **Remove from word list**. Deviation: spec-edit.md POP-WORD-EDIT and spec-review-deliver.md's unsure-word fix show only Undo; the next step follows the Cut toast's **Cut all** (design-system.md, spec-edit.md "Undo or the next step"), recorded here because docs/design/stages is frozen. New term: Word list.
- 2026-12-20 Settings gets a host-only AI assistants switch (#3125 part 7d), the Review Queue a chip while it is on, and Studio a toast when another client changes it. Added the Let AI assistants apply edits without asking term. Unnamed agents read "AI assistant", others "AI assistant (slug)".
- 2026-12-19 Prepare shows the episode's Word list under Names and terms (#4455, spec-review-deliver.md CMP-WORDLIST, Stage-Spec-Approved 2026-12-19): newest first, **Remove** with Undo ("Removed “Wazzu” from the word list", Undo restores it at the top), "Show all N words" from 7 rows, "Not used. Another spelling for these words takes priority." on a word the cleanup cannot use, an empty line that names Add to word list, and "Couldn't load the word list." with **Try again**. New toast: wordList.removeBusy ("Couldn't remove “Wazzu” yet: the episode is busy.") and wordList.overridden ("Couldn't add “Wazzu” back: another spelling for these words takes priority.", when Undo cannot restore a word the cleanup does not use). No new term.
- 2026-12-08 A muted track's turns read grey in the Script, and the speaker margin and the turn's name say "(muted)", for a mute in the mix or for you only; a track silent only because another is soloed is not marked (#5061 slice 15). No new term.
- 2026-12-12 Prepare renders plain-language cards (`Combined recording`, `Duplicate recording`, `Strong bleed`) only when two dialogue tracks need attention, with a solo preview control and Replace, Extract, or Mute actions (`Mute "<peer>"` carries a `disabledReason` when muted). No new term (#5839).
- 2026-12-08 Deliver is specified as a list of outputs with one open output (#5620): spec text only, nothing shipped by this entry. The specs (SCR-DELIVER, design-system 1.2 to 1.4 and 4.1 to 4.8, gui-mobile, daw-editing, the ux pages) now describe the rail of Episode file, Chapters, Listen link, Show notes and feed and Clips, the "In this export" manifest, Skip for this episode, Update link, Use clip, the Deliver deep links and the phone back. They state which parts are built and which need code. Review rounds added: accessible names contain the visible label and are unique per screen ("Add chapter" named "Add chapter at 18:22", back controls named "Back to Deliver"), "too loud in places" in place of dBTP, Remove at every size, a skip that content overrides, the server's restore window for Stop sharing and Update link, a label that swaps ("Copied") swapping its name too, and a Listen link published only when it is first copied, made or updated, from an export the server confirms is current.
- 2026-12-08 The Podcast listing warns about chapter trouble (#5620): Checks lists a chapter with no title ("A chapter at 5:12 has no title", "2 chapters at 0:07 have no title") and chapters that start in one printed second ("2 chapters start at 0:12") as "Worth fixing", with no platform, and each chapter finding has an Edit chapters button (accessible name "Edit chapters: {message}") that opens the Chapters list (the Edit stage on a guest edit link), and the strip offers Edit chapters when one leads; the buttons are hidden on read-only links. An older episode with such chapters now counts them as things left instead of Ready. The listing row for a chapter uses the same clock as the notes. No new term.
- 2026-12-08 Suggestions and seams in plain words (#5061 slice 12): a suggestion that removes audio says Cut and Keep on the Edit bar and the Inspector, a guest's or agent's suggestion and an exact range included; Approve and Reject stay for a split, a mute and proposals. Record over a selection reads Record (it was Re-record). Lane, seam and applied-edit names drop reason codes and authors, a lane reads like "Cut 0.2 s" and speaks as "Suggested cut 0.2 s, Filler word \"um\", 0:12", the Script's hidden prefix is "Suggested cut:", and the cut toast says "1 more like it"
- 2026-12-08 A cut or mute that could not be sent yet says so per verb and names its words (#5061 slice 4): "Couldn't cut "glimpse" yet. Your cut is kept and will be sent again." replaces "Range suggestion queued. Reconnect to send it."; "back online" only when this device is offline, a guest's suggestion says "Couldn't send your suggestion to cut …", a Script selection clears when its words are marked, and the words show waiting to send until the edit lands, is refused or the page is reloaded (a suggestion shows a dashed underline, not a strike). No new term.
- 2026-12-07 Chapter collapse wording (#5620): docs say a second two chapters already shared is left alone unless an edit squeezes another chapter into it, and that History Undo brings a dropped chapter back while Restore does so for ripple cuts only. No new term.
- 2026-12-07 A segment insert or kit says when its chapter is skipped (#5620): the Insert segment preview adds "Ad break gets no chapter. Intro already starts at 0:12." before the length line, the toast reads "Inserted Ad break: 0:22 at 0:12. Ad break gets no chapter. Intro already starts at 0:12", and the kit toast names each skipped entry ("Added Intro and Outro. Outro gets no chapter. Closing already starts at 42:10. Undo takes back both."). No new term.
- 2026-12-07 One chapter refusal copy on every surface (#5620): the GUI, MCP, CLI and guest Editor links refuse a blank title ("A chapter needs a title") and a second another chapter starts in ("Intro already starts at 0:12") with the same words; the Edit inspector says "A chapter needs a title. Kept Intro" and shows the chapter's time as a clock. Edit's add titles a chapter "Chapter N" and says "Added Chapter N at 0:12", with no "Adding…" line. No new term.
- 2026-12-07 The Podcast listing names what the feed file still needs (#5620): Write feed file and Copy feed item wait with a count, "1 thing needed before you can write the feed file." ("2 things needed …"), never "Fix the blocker first.", and a list under them names each thing with its fix where there is one. The show is set up only in its **Set up your show** card; the readiness strip and Checks no longer repeat that button. No new term.
- 2026-12-07 Commands and shortcuts everywhere (#5061 slice 1, owner decision cmsg_01JPrLKppEDPeYGwF77MLf6JXVuBgiyoLVf3odAaW2mDhL): the header's magnifier (name and tooltip with /) and the Project menu, More, Stage menu and Settings rows carry the dialog's title; the folded row no longer says 'Search commands and people'; shortcut pages say 'Commands and shortcuts only' and 'No key'; the error next step names Commands and shortcuts. Home Help's 'Shortcuts and gestures' row is unchanged pending an owner call.
- 2026-12-07 Home Help row renamed (#5061 slice 1, owner approval cmsg_01JPrLKppEDPeYGwF77MLf6JUvRBznmLphcPhJpCA78bXz): Home Help's 'Shortcuts and gestures' row now reads 'Commands and shortcuts'.
- 2026-12-06 Edit range Export adds the approved compact progress row inside its running toast (#5225): the phase, elapsed after two seconds, and a determinate hairline follow its own job. Phase and quarter-progress milestones are spoken through the existing live region; when Cancel disappears, focus returns to the valid originating control or the control from which the action was reached. If Export is temporarily disabled, the current inspector’s Close or, with no valid return control, Dismiss holds focus; only the latter returns focus to Export when it becomes usable again, if focus has not moved.
- 2026-12-04 Editor guests see **Updating mix** while the host's premix rebuilds (#3605, owner decision `cmsg_01JPrLKppEDPeYGwF77MLf6JNTEWB82RLvz5fgT8ZKMxdo`): `render_status.premix.rebuilding` (derived from the live `render_preview` job and capped by `rebuilding_until`) pushes to open sessions on job start and end. An open Editor link shows the **Updating mix** pill in place of **Mix out of date**; Viewer and Commenter links stay on their frozen review version without change.
- 2026-12-03 Edit's Export says it is running, failed or was cancelled (#5225): while it runs, a toast reads "Exporting 0:01–0:03 (full mix)…" (or "Exporting the full mix…") with Cancel, and the Action bar's Cancel export shows a stop glyph; after Cancel it reads "Cancelling export…", then "Export cancelled." when nothing was written. A job that fails says "Couldn't export 0:01–0:03 (full mix). Try Export again." and never the server's text; a lost connection says "Lost track of the export. It may still finish; check Deliver." A failed cancel keeps a toast with Cancel. The running toast can be dismissed, and an Undo toast from an earlier edit gives way to it (Undo stays on Mod+Z and History). No new term.
- 2026-12-03 Home (`Get ShareCut ready`) and the `Models` sheet now share the same missing and compatible-version audio-tools titles (`"Audio tools are missing."`, `"Audio tools need a compatible version."`, `"ShareCut's audio tools are missing."`), recovery guidance, and setup guide link (shown in a browser or source install, omitted on desktop and iPhone) (#4025). Edited the Audio tools term.
- 2026-12-03 The touch target chooser says what to do after a lift that picks nothing (#4947 F10): the fan stays open and its caption reads "Tap an item, or tap away", spoken once; a tap on an item picks it, and a tap away or Escape closes it. Added the Tap an item, or tap away term.
- 2026-12-02 Settings **Saved in** shows the confirmed destination if Studio stays on the old page after a Move (#3670). The line says "The episode moved." and describes **Open episode**, which opens the new path. Added the Open episode after Move term.
- 2026-12-01 The Invite sheet says when online sharing cannot be checked (#3787): when the online sharing status cannot be read, at once on the first read or after two failed checks in a row once it had an answer (one failed check keeps the last line), the sheet's online sharing line reads "Can't check online sharing right now. Trying again." Neutral, with no cause and no fix, and it clears on the next good answer; Record room cards say nothing about reach meanwhile. Added the Can't check online sharing right now term.
- 2026-11-30 The finished export says where its files are (#2168): in the desktop app, Deliver's Episode file says "Saved in Field Notes/export" under the exported audio and chapters files (the export folder's parent name and export, never a full path), also under Previously exported files; a browser or phone names no folder and keeps Download all and "Download started. Check your downloads."; share links never see it. "Saved in" is the Settings sheet's word for a folder; no new term.
- 2026-11-30 Quiet please counts the first take in (#4660, B4): the host's first Record runs a 3 second countdown the whole room sees, "Quiet please · 3", "· 2", "· 1", then "Quiet please" with no numeral until the take starts (the room never reads 0 or "Go"; the clock is the cue). A large numeral sits over every tile and is hidden from screen readers; the Record button reads "Start now" ("Skips the countdown", caption "Tap to start now") and a second tap starts the take sooner; one line is spoken for every role, "Quiet please. Recording starts in 3 seconds." More has "Quiet please countdown" (help: "Counts down 3 seconds in everyone's room before the first take. Tap Record again to start sooner."; held after the first take with "Only the first take counts down."). While it runs, Room tone says "Quiet please is counting down." Added the Quiet please term.
- 2026-11-30 End room does not wait for or lose a discarded take (#4660, N2): a take the host discarded is never owed, so End room no longer shows "left before their recording saved" for a guest who recorded only in it, and no longer waits on rows that will never arrive. Create record links, which asks the same question, goes ahead for the same reason. Nothing new is shown.
- 2026-11-30 Deliver says what an export leaves out (#2168 F11): beside the exported audio and chapters files, "N pending cuts are not in this export" ("1 pending cut is not in this export") shows while suggestions are still undecided. It is quiet while an export runs and under "Previously exported files".
- 2026-11-26 The guest link says when guests cannot open it (#4660): a Record room whose open links only work on this network shows one note under its links, "Online sharing is off, so only people on this network can open these links." or "Online sharing isn't set up on this computer, so only people on this network can open these links.", then "Turn on online sharing to invite anyone." and a How to turn on online sharing link; Copy is described by it. `podcast review share --kind record` prints the not-set-up warning once. Edited the Online sharing and Online sharing is off terms.
- 2026-11-26 Missing audio tools say it in plain words in the packaged desktop app (#4025): "ShareCut's audio tools are missing." with "Download ShareCut Studio again from where you got it, replace this copy, then reopen it. Your episodes are not affected." and Check again, no developer link; Import, a drop and Record say "Use Check again in Get ShareCut ready". A browser or source install and an iPhone keep their copy, and an iPhone never shows the developer guide link. The Models sheet row follows. Edited the Audio tools term.
- 2026-11-26 Split speakers says what it does not do (#1998): the Split prompt on a Source card adds "Voices talking at once are not pulled apart: that stretch plays once, on one track."
- 2026-12-04 Host post-session recording recovery UI (#5267): ended sessions on Record show per-participant **Incomplete**, **Sending**, **Received**, or **Needs attention** status and stay visible whenever any participant is not `received`, even if a newer session opens or ends. **Copy recovery link** mints or copies the guest link with same-browser/same-device/keep-page-open instructions (warning when online sharing is off or unset via `reachOf` / `localOnlyNoteOf` / `useTunnelStatus`), paired with **Revoke link**. Host-wide monitoring announces "Recording received from {Name}." anywhere in Studio when late audio lands, and shows a Record attention badge + announcement on `needs_attention`. Conflict **Review** explains the cause and post-edit timeline placement and offers **Add alongside** and confirmed **Replace**. Added the Recovery status (ended record session) term.
- 2026-12-04 Opt-in offline diagnostics outbox and Help → Reports (#5249): when Help → Report a problem cannot reach the report service, Studio keeps the reviewed draft and offers **Send when online** (explicit opt-in), **Save diagnostics ZIP**, **Open support**, and **Discard** without queueing automatically. Help adds a **Reports** row (pending badge only when > 0) showing saved and settled reports with eight distinct state labels, honest in-flight cancellation copy, retry/cancel/discard/delete controls, and single live announcements. Added the Send when online and Reports (Help) terms.
- 2026-11-26 A toast stops claiming an undone action (#2168): after Ctrl+Z or History undoes the change a toast reports, it reads "Undone: <message>" for a short single clause, else a bare "Undone." (a merged toast once its oldest cut is undone) and returns to its text on Redo; a newer edit leaves it reading Undone, it offers no Undo or action, and a half-undone merged toast is dismissed. Added the Undone toast term. Follow-up: the prefix only goes on a short single-clause message, the Undone text keeps a normal dwell, and an entry Ctrl+Z undid is not counted by a later merged toast.
- 2026-11-25 A guest's device that keeps nothing says so (#3891 slice 6): a guest whose browser refuses the saved copy or has no room for it reads "Not kept on this device" in the save light, instead of "Save failed" for a refused database or nothing for a full one, with one sentence in its title and said once through the status line; a reload with the host away adds the refused-database sentence under the asleep or offline cover; a browser that keeps no settings says so once and the light stays "Saved". Dismiss all is 44 px tall for a mouse as well as a finger, and at large text the Listen dock wraps Comment under Play. Added the Not kept on this device term.
- 2026-11-24 Online sharing says when it is limited or unavailable (#4401): the Invite sheet's online sharing line gains "Online sharing is limited: some links may not open for guests" (too many open links or the month's allowance used, with a How to fix line and no countdown) and "Online sharing is unavailable right now." with a contact link (a computer the service has switched off). A guest of a paused link reads "This link is paused for now", and a guest of an older copy's link reads "This link is shared through ShareCut" once per browser session. Added the Online sharing is limited, Online sharing is unavailable right now, This link is paused for now and This link is shared through ShareCut terms.
- 2026-11-24 Download all (#3652): after a finished, current browser export, Deliver's filled button is Download all, one ZIP of every current audio, transcript, chapters and feed file, replacing Download main file. The desktop app keeps Reveal in folder. Added the Download all term.
- 2026-11-20 A saved guest never reads "Couldn't save" (#3834): when this device's own count cannot be read, a guest the server has every segment of reads "Saved", with "Saved to project. You can close this page." and **Done**, once the take is stopped and capture has settled, and gets no "Saving stopped." or "This device couldn't save the recording." alert. A guest the server has not acknowledged keeps the existing saving copy. No new copy and no new term.
- 2026-11-20 Not now and the microphone prompt keep their promises (#3834): Not now closes the Join sheet into "You're not being recorded." even before this page has reached the room, and the decline reaches the room once it has answered this page's Join (again after a lobby reconnect, until the room shows it). A microphone prompt nobody answers for 10 seconds reads "Still waiting. Check your browser's permission prompt." with Retry, which asks again. Added the Microphone prompt not answered term and the D-record-82 decision.
- 2026-11-17 A producer sees the room before joining (#3834): the producer link opens a look at the room as soon as the page loads, so the sheet shows who is there, the real status pill and the tiles, and says "The room can see that someone is looking in." once the room has counted it. Not now closes the connection, so no room, pill or looking-in line is left behind the bar. The page that looks in leaves itself out of the line it shows, so a lone producer sees none, while the host and the guests do. Every 4403 a look gets because its invite closed comes after one `invite_closed` Error, whichever server check closes it, so a producer without a saved place sees the Invite link closed cover, as a refused Join does; a revoked or reminted link closes with the 4403 alone and shows the ended cover.
- 2026-11-17 The server now sends `watchers` (#3834): the snapshots the GUI server sends carry it (`0` when nobody is looking; the MCP record state tool and `podcast record state` leave it out), and it rises when a producer link's socket is opened with `observe=1`.
- 2026-11-17 Every roster has a place to say when people are looking in (#3834): above the tiles, host, guest and producer pages show "Someone with the producer link is looking in" or "3 people with the producer link are looking in", and the guest's consent Details adds "They can see the room but can't hear it." Each of the three pages announces the first arrival in each room once, while the room is waiting or stopped (not during a take or the room-tone countdown). Added the Looking in term. The pages draw the line from the snapshot's `watchers` count.
- 2026-11-17 An episode that will not open says why, and Help still makes a report (#3926): a newer-format episode has its own cover sentence with **All projects** only, a file in a format this version doesn't read has its own, and the general "couldn't open" sentence stops guessing about versions and points to Help, Report a problem. **Export** makes the diagnostics zip when the episode is missing, damaged, of another format or fails to open for any other reason (it has no project counts, and its job messages and logs are sanitized like any report's, and it says so), and its failure line is one of three fixed sentences instead of the server's text.
- 2026-11-17 A review link's page names the episode before the script has loaded (#3891): the Loading (a review link) row now says the name is known from the page for a named link, so the grey block is only for a link the page does not name. The name and "Loading…" are in the HTML for the links whose tab already shows the name; nothing else changed in any other link's, the recording room's or a host's page.
- 2026-11-16 The record room fits a portrait phone (#3834): the header gives its width to the episode title (the ShareCut symbol, the title on up to two lines), the dock says its words under its buttons (a guest's: Mute or Unmute, Comment while a take runs or is paused, Leave; a producer's: Comment while a take runs or is paused, Leave) and drops the Comments toggle for the strip above it, tiles start under the header, and the guest's own tile reads "Ava (you)" with a Devices cue (a landscape phone keeps the wordmark, the icon-only dock and the toggle, and up to 767 px wide has no cue). Added the (you) term.
- 2026-11-16 The studio's own load failure says a fixed sentence (#3891, the studio's first read): the cover in the stage body (the transcript region on Review) no longer prints what the server answered, for a guest or a host. A guest reads the review-link covers' words for the same cause, and the page tries again by itself where those words say it does (30 seconds after an attempt ends, and an attempt can itself take up to 30 seconds); a host reads one sentence per kind (can't be found, can't be read, in use, open elsewhere, isn't answering, couldn't open) with **All projects** where trying again cannot help. A press on **Try again** no longer swaps the sentence for "Trying again…": the button reads "Trying…" and a status line says "Trying again…", then "Still …". The unsent-text box takes its direction from the text.
- 2026-11-16 Headphones are an honest choice on a phone (#3834): on a phone the Join and Device sheets offer "I'm wearing headphones" and "I'm not wearing headphones", Join works after either answer, and not wearing shows "Others may hear their own echo and be heard in your recording. Keep your volume low."; the host, producers and the guest see a crossed-out headphones glyph on that guest's tile ("Maya, not wearing headphones"). A laptop or tablet keeps the toggle and "Put on headphones first". Terminology rows added.
- 2026-11-16 The recording room says Comments, not Notes (#3834): the rail tab, the phone sheet and peek, the dock toggle, the field ("Add a comment", sent with Post), the waiting line ("You can comment while a take is running."), "Guests see comments" and the producer line ("You'll listen and comment.") use one name. The dock keeps Comment (drops a marker) and Comments (opens the list), and the toggle opens on the Comments tab. Added the Comments (Record room) term.
- 2026-11-16 The producer lobby says where the producer stands (#3834): after Not now the bar reads "You're not in the room yet. You won't be recorded." with Join to listen, the region and tab say "Not in the room", Joining… holds until the room lists the producer (with "Still connecting to the room. Choose Not now to stop trying." after 4 seconds), and the Comments field reads "You can comment once you're in the room." before then.
- 2026-11-14 The record room says what happened to a guest's own page (#3834): a dropped connection reads "Lost connection to the room. You're still recording on this device." in place of naming the host, and the pill keeps the take clock ("m:ss · Reconnecting…"). Leave is held during a take, while the recording uploads or finishes and while room tone records, and says why when pressed. A saved guest sees "Saved to project. You can close this page." with Done. Leave and Done end on "You left the room" with Join again, and "You can't hear the room" has Retry. Added the Lost connection to the room, Leave room and Done (record room) terms.
- 2026-11-19 A guest is not trapped in a take when the host is gone (#3834): after this page has seen the host gone for 60 seconds Leave opens with a warning that leaving stops recording on this device and the page must stay open to reach the host; a phone asks for a second press.
- 2026-11-19 Offline alerts stay honest (#3834): while this page's connection is down on a live take only "Lost connection to the room." shows, "Saving stopped." returns if the upload still fails once connected, and a saved guest gets no "Saving stopped." from a drop.
- 2026-11-14 End session in the Record More sheet and the pending-edit Suggested and A/B modes stay focusable with `aria-disabled` and a visible note (#1686): a tap, Enter or Space on a gated End session does nothing and leaves the sheet open. The `title` is gone on all three, matching the footer's play action.
- 2026-11-13 The app's failure splash says what happened once and puts the action in the control (#3810): "ShareCut couldn't start on this device." or "ShareCut took too long to start." above a Try again link, and "ShareCut stopped responding. Reopen the app." with no control once the engine has served and stopped. The sentence never ends in the control's own words.
- 2026-11-13 A device that cannot have audio tools says so (#3810): Home's card reads "Audio tools" with the server's sentence, the Models sheet shows it once and each model row reads "Not available", with no Get, Try again, size control, link or spinner. The status row uses the `unavailable` glyph (a ban mark named "Not available"), not the open circle of "not yet", which promises it will happen. Edited the Audio tools term.
- 2026-11-12 The Terminology table's quoted multi-word "Never say" phrases are now checked against the web app's copy (#3123 item 7, `scripts/check_terminology.py`). The 26 hits that exist are a shrink-only baseline in `tests/terminology_baseline.json`; no copy changed.
- 2026-11-11 A guest is told when the mix they hear is behind (#3605): the player's status reads "Mix out of date", with no "· Refresh" and no action, only when the server says the mix the guest plays no longer matches the host's edits (`render_status.premix.is_stale`). The host's pill is unchanged.
- 2026-11-11 Five more controls say why they are unavailable, in text beside them (#1686): the clip inspector for a View-only link ("This link can view, but not edit, clips. Ask the host for an editor link."), a saved mute a guest cannot undo (the mixer and the track inspector show "Muted in the mix. Only the host and editors can unmute it."), the More sheet's End session, the pending-edit Suggested and A/B preview modes, and the Review queue's held Dismiss all (no longer screen-reader-only). Each control keeps its `title` and points `aria-describedby` at the visible note. (The More sheet's End session is gone: superseded by the 2026-11-30 entry "More > End session is removed" (#4660, PR B3).)

- 2026-11-11 Bounce is now Export in the UI. Export runs in place from the Edit action bar and `Mod+E` exports a selected range in place; the palette has **Export full mix**. Deliver lists the files as **Exports of a selection**, labelled **Unmastered export**. The Deliver Bounce section is gone.

- 2026-11-08 Job receipt failures use the existing failure row and the shared
  live region. Coincident outcomes keep their own copy, and only verified
  results enter the success toast. Target-only export staleness uses neutral
  wording.

- 2026-10-30 Unavailable controls say what is missing (#1686): the clip and pending-edit nudges, Find's Replace all, the track inspector's Clear clip light and a read-only boundary mark in the Script stay focusable, show their reason in text and describe themselves with it, instead of a native `disabled` with a hover title. Two reasons were rewritten to say how to fix: room tone ("Room tone starts once this device has joined the session and can store audio. Wait a moment, then try again; if it stays like this, reload the page.") and the guest audition lock ("Guest links play the Full mix only. Ask the host to play a track on its own.").

- 2026-12-16 — Renamed **Allow AI assistants (MCP)** to **Allow AI assistants** and **Copy MCP URL** to **Copy assistant link** / **Copied assistant link** (#5620 S2), keeping "MCP URL" in secondary/tooltip text inside More; narrowed the banned noun phrase to "a/the/your share link" so Deliver's **Share link** action passes terminology checks; renamed the offline tunnel fix trigger to **Turn on online sharing** (popover).

- 2026-10-29 Bounce moved from a dialog into the Deliver stage (#2449): the section holds the Source choice, the region and MP3 toggles and a range fixed in Edit, shows progress with Cancel, and lists the files it wrote. **Bounce…**, `Mod+E` with a range selected, and Range actions → Bounce go to Deliver and focus it.

- 2026-10-28 Added "Why lines on suggestions" (#2293): one plain sentence per suggested edit, with a copy table pinned to the code by a test.

- 2026-10-23 Tighten's confirmed **Apply suggested actions** shows an in-place **Applying N suggested actions…** line, a pulse and elapsed time after two seconds. Apply is busy and disabled until the command returns. Submitted rows say **Applying…** where the Status column is visible; on phones the working line and disabled Apply and Skip controls show the work in progress. The result keeps its toast and Undo. A queued outcome leaves **Still sending**, without claiming the server applied it (#2165).

- 2026-10-22 — Added "Edit marker" and "Edit group" (#2076): joins show as a typed symbol at any zoom, and joins that crowd each other fold into a count that zooms in on tap.
- 2026-11-10 — Replaced "Edit marker" and "Edit group" with "Seam diamond" (#2294): one diamond per seam selects and rolls it; count chips are gone.
- 2026-09-21 — Initial draft from the 6-surface interaction audit.
- 2026-10-06 — Landed as canon (#1025). Reconciled with the UI philosophy,
  aligned with non-expiring share links, and scheduled oxlint `no-alert`
  with #1031.
- 2026-10-06 — Owner terminology and target decisions (#1038 review): MCP URL
  and "Allow AI assistants (MCP)" keep the MCP keyword; "full-quality
  recording" replaces "keeper"; Commenter suggests, as in Google Docs (#1050);
  the dense-target pattern for canvas targets (#1051 designs disambiguation);
  terminology slips are a review fix, not a sign-off rule.
- 2026-11-24 — Online sharing connects on its own (#3783). Studio opens the connection while a link is live, and a mint with online sharing not set up says so after the mint, without the words tunnel, relay or host token.
- 2026-10-06 — Online sharing terms (#1091 review): the Share dialog's status
  line names what guests can do ("Guests can open your links", "Not reachable
  online", "Online sharing is off") instead of the tunnel, relay or host token,
  keeps any fix behind "How to fix", and shows nothing to a local-only host.
- 2026-10-06 — Added "Solo on" and "Implied mute" (#1102): the global solo
  button above the track headers and the grey, dashed state of a track your
  solo silences.
- 2026-10-06 — Added "No mix yet" (#1113): the one mix status pill says when
  Full mix is silent instead of leaving it in a tooltip, and a guest reads it
  without a Refresh action.
- 2026-10-06 — Added "Ripple", "Leave a gap" and "Cut anyway" (#1137): one
  edit mode for trim, delete, cut and paste, and the dialog a ripple opens
  before it cuts another speaker, naming who, when and what they said.
- 2026-10-06 — Added "Armed" and "Create menu", widened "Blade cut" to a held
  time, and drew the Ripple wave beside the word on a trim drag (#1051 round
  4b, #1135): the touch grammar's long press, its create menu, and the ripple
  mark a trim drag shows.
- 2026-10-07 — Create menu copy (#1181 round 8): "Add comment" is the one name
  for `comment.draftAt` (the menu said "Add comment", the catalog "Comment
  here"), and Blade cut sits apart from the held lane's entry with a line
  naming the tracks it cuts, since it cuts the selected tracks and not the lane
  it was held on.
- 2026-10-08 — Undo while an edit is still saving (#1181 round 9): once the
  wait for the tab's own saves runs out, Undo and Redo run nothing and say so,
  in the same plain form as the stale-head refusal (superseded 2026-10-16,
  #1675: they wait with no cutoff and then run). The roll across a gap that
  the server refuses reads "These clips have a gap between them, so there is
  no join to roll. Move one clip to touch the other, or trim an edge instead."
- 2026-10-07 — Share dialog (#1027): Stop sharing and End room confirm in
  place with `ui/InlineConfirm` (Keep first, danger last), the MCP opt-in
  shows its consequence note, and the example confirm lists Keep first. Six
  native dialogs remain for #1031.
- 2026-10-07 — Added "Stop take" and "Start blocker" and tightened "Land"
  (#1026): the Record stage's in-place empty state (then the Record room panel), one take control,
  Stop's one-time question (the shared `ui/InlineConfirm`), and Land and
  Start reasons in place.
- 2026-10-07 — Escape inside an open `InlineConfirm` keeps the choice instead of
  closing the whole dialog (#1151).
- 2026-10-07 — Full-quality recording copy and status (#1148, from the #1038
  decision): "keeper", "local keeper", "local recording" and "local backup"
  leave every user-visible string (host panel, guest pages, errors, download
  names, MCP and CLI descriptions) for "full-quality recording" and "this
  device's copy". The status is "Saving to project…", then "Saved to project",
  per participant and segment. Land keeps its meaning.
- 2026-10-07 — Navigation (#1030): Export deliverables… opens a dialog
  (formats, progress with Cancel export, then the written files) instead of
  starting from one menu tap; the phone Listen hero carries the Menu; the Menu
  keeps Bounce… and Export deliverables… together between New / Open and
  Share / Record room (Record has since become a stage in the Stage bar); the command palette is **Commands and shortcuts**,
  searchable from **?** or More → **Search commands**.
- 2026-10-07 — Feedback primitives (#1031): every announcement shows in the
  app toast with a scoped Undo where history recorded the change; the last
  native dialogs became `askConfirm` / `askText` in `AskDialog` (`askText` was removed in #2295: a path is asked on Home); oxlint
  `no-alert` is an error; `Field` wires its hint and error. Review round:
  the toast's Undo names its history entry and the server refuses it once
  another edit is the latest ("Can't undo: the project changed since.
  Nothing was undone."); `InlineError` alerts for action errors and
  speaks saved-state errors politely, once. Second review round: on
  phones the toast docks above the highest bottom chrome shown (sheet,
  tool strip, Stage tab bar) and below the header, so it covers
  no controls; a repeated identical announcement is spoken again; a
  refused undo is announced once. Third review round: an open confirm
  holds every app shortcut as the native `confirm()` did (Mod+Z no
  longer undoes behind it), names its consequence as the dialog's
  description, and returns focus to the control that opened it in
  Safari too; the toast steps off the control just pressed.

- 2026-10-16 Undo and Redo pressed while this tab's own edit is still saving wait for it and then run (#1675); the five-second "Your last edit is still saving" refusal is gone. (Superseded for the toast's Undo on 2026-10-17.)
- 2026-10-17 Undo says when it waits for a save (#1680, #1679, #1681): the toast, Mod+Z and the header Undo show "Undo ready after save" while a save, send or offline drain runs and "Undo runs after save" once pressed. A toast's Undo is no longer disabled while saving; the press waits and runs only if its change is still the newest step, otherwise "Can't undo: the project changed since. Nothing was undone." Added "Undo waits for the save".
- 2026-10-16 An Approve all that asks Cut anyway is one Undo (#1677): the Cut anyway toast counts the whole pass ("Approved 10 pending edits") and any Undo takes back both parts, so the dialog's "One Undo takes them back" is true.
- 2026-10-16 The envelope-point select, the effect Bypass toggles and the comment composer's fields and track picks hold the 44 px floor on touch (#1445); the reachability sweep also covers the clip sheet, the Comments panel and a track with an envelope and an effect chain.
- 2026-10-16 The phone Mix sheet shows **Plays at {dB}** over a fader whose track has a volume envelope (#1645), so a phone host can read the level at the playhead without opening the inspector. It stays plain text.
- 2026-10-16 The track header's **Out** readout follows the volume envelope at the playhead (#1642): it is the gain the mix plays (staging, saved volume and envelope), and silence reads `−∞ dB`. It stays plain text, so playback does not announce it.
- 2026-10-31 Superseded by W5b of #2294: the header no longer has an **Out** readout; `System/TrackHeader` shows the saved volume, and **Plays at {dB}** over the Mix sheet fader carries the envelope-aware gain.
- 2026-10-16 Tighten shows **Just applied (N)** after Apply suggested actions (#1607): the sounds of the latest batch, each with its action in a select. Changing one keeps the others and stays one undo step; the list goes away once another edit follows, and it is host-only. The result retains the existing toast and Undo.
- 2026-10-15 Panel interiors hold the touch floor and stay clear of sticky chrome (#1445): on touch the Pipeline panel's selects, From / Only shortcuts row and the More hub's back button are 44 px; at large text or in a short window the Pipeline toolbar stops sticking and the Transcript panel scrolls as a whole; the reachability sweep now covers both panels.
- 2026-10-18 The Pipeline toolbar always scrolls now to preserve reachability (#1033); viewport-resize retention does not require one browser-specific scroll anchor.
- 2026-10-15 Split speakers (#1319): each speaker in the dialog has **Use selection** to keep the selected range as a **voice sample**, with **Listen** and **Clear**; the done view suggests undoing and marking samples when two tracks sound like one person. Added "Voice sample".
- 2026-10-12 Split speakers (#1095 phase 2): the track inspector's **Split speakers…** opens a dialog for the speaker count and optional names, shows progress with **Cancel split**, then the new tracks, what to listen for and one **Undo split**. Added "Split speakers", "Overlapping speech" and "Unsure stretch"; the empty-session coach and the phone hint tell people with one recording of everyone where to go.
- 2026-10-14 Move to speaker (#1341). Range actions on one speaker-split track offer **Move to {speaker}** for each sibling. It mutes the span here and reopens it there. One undo.

- 2026-10-09 Compact feedback (#1205). The header stays outside the single
  content scroller. Feedback and native fields share ordinary scroll order.
  Clipped feedback pauses its remaining visible lifetime.
- 2026-10-12 Hung boundary load (#1211). The Adjust boundary dialog says "The
  server didn't answer. Try again." because nothing was being saved.
- 2026-10-14 Boundary network recovery (#1391). Network failures offer **Try
  again**. Retry and reload keep focus inside the dialog through progress and
  recovery.
- 2026-10-13 Hung boundary load (#1314). The dialog now offers **Try again**
  beside that message instead of only Close.
- 2026-10-12 Timeline rail and bulk review (#1028). Zoom out and Zoom in sat in
  the phone and tablet tool rail (gone since #2294); the Review queue's group verbs ask first
  with counts and answer with one toast Undo; the tablet lane header's M and S
  reach the 44 px target on touch. Track lock stays out of scope: it was a
  product gap, not an established violation.
- 2026-10-12 Comment field and comment time (#1338). Commenting needs no mode
  or ruler first: Post comment enables on text, the comment lands at the
  "at 0:12" comment time, and the "Click the ruler" hint is gone. The ruler
  tooltip and Comment mode title say "tap or drag the ruler" for touch.
- 2026-10-13 Phone comment field (#1338 round 2). After Post, a tablet or
  desktop Commenter or Editor and a phone Editor give focus to the Review
  stage, so a phone Editor's keyboard closes and the guest goes back to
  listening, and the field stays on screen, empty and not focused; a phone
  Commenter's field closes and focus goes to the dock's Comment button.
- 2026-10-13 — Hold message (#1212 review): a held cut is named by speaker, kind and time, never by its edit id, and a lane problem reads as a sentence. The Room tone term gained its Never-say column. #1393: the operator reversed the room-tone hold, so a cut with no room tone to lay applies with a silent pad; the room-tone cause and its `filler_pad_mode` advice left the hold message, and the Room tone row says so.
- 2026-10-13 — Added "Review files need attention" (#1322): the guest's fixed line when the host's review folder is not private, next to the sharing-setup line.
- 2026-10-13 Transcript and Tighten (#1029). Select mode works by touch: hold a
  word and drag, or add and drop words at either end in Range actions, and the
  Select hint says so instead of naming Mod+X. Tighten rows lead with the
  decisions, Apply then Skip, before Preview and Go to, and Apply eligible (now Apply suggested actions) is
  the panel's one primary action. Word fixes, Suppress, Ignore and Restore, and
  a range Cut or Mute answer with a toast Undo.
- 2026-10-13 Comment time hints (#1430) and Select range in the tablet sheet (#1429). A comment time the chip refuses says why in one line, and the chip names the selection when the comment time differs from it. Arming Select range over another selection puts In and Out in the sheet, not behind its scrim.
- 2026-10-14 — Shared buttons disable only with a reason (#1444): `Button`,
  `ToggleButton` and `CommandButton` drop the native `disabled` prop for
  `disabledReason`.
- 2026-10-13 — Added "Save state" (#1448): the host's project shows Saving to project…, Saved to project, Not saved yet · N waiting to send, or Save failed with a next step, reusing the record room's saving and saved words.
- 2026-10-13 — Save state is a status light (#1448): a small dot with its text in the name and tooltip, shape plus colour, shown in every phone mode. Send now and Retry live in the Needs attention group (the banner of that date was later folded into the Review queue, #2298).
- 2026-10-15 — On phone the save light is read-only in every state (#1539): the Needs attention banner was the control, so a Waiting or Failed light adds no row and moves no content (the banner is gone since #2298; the Review queue group holds the actions).
- 2026-10-14 — The mix rebuilds itself (#1468): the host no longer sees
  "· Refresh" after the mix status, and the pill reads "Updating mix…" while it
  rebuilds. Refresh mix in the palette stays as "update now". Until the project loads the pill reads
  "Checking mix…" instead of claiming "Mix up to date".
- 2026-10-14 — Save state distinguishes rejected from uncertain command outcomes (#1478): refusal explains that the editor must correct and resubmit, while an unknown result gives the safe recovery for retryable edits or Undo/Redo History inspection.
- 2026-10-15 — A coarse-pointer sweep of the shell pins the 44 px floor (#1422): the More tab's overlay toggles (Pending edits, Markers, Comments and the rest) were 19 px tall and now hold the floor as whole rows, and the remaining sub-44 controls are the named dense-target exceptions.

- 2026-10-19 — Scope split with the new [interaction system](interaction-system.md): this guide keeps what controls say and where they sit; the interaction system owns how an interaction is wired (one command, one selection table, one menu primitive, one feedback channel, keyboard and touch twins) and the checklist a new interaction passes.
- 2026-10-16 — Explicit interactive Approve and manual cut gestures carry acoustic override authority (#1403). Removed the second Cut anyway dialog; programmatic holds still explain the observed speech, and structural refusals remain mandatory.
- 2026-10-20 — Domain refusals in `edits/` and `engines/` are coded (#1810): the ~200 bare `ValueError`s there now raise `CodedValueError` with a code, so the MCP and CLI adapters show the refusal and what to do next instead of a generic failure. `scripts/check_coded_errors.py` covers both packages and has no allowed exceptions.
- 2026-10-20 — Every refused request names its refusal (#1810): the GUI answers an auth denial, a busy project and a guest 4xx with the same status and message as before plus an `X-Sharecut-Error-Code`, so the client can show the host's message and next step instead of a raw response. The busy text for the audio player is now the shared "This project is busy; try again".
- 2026-10-20 — The web app shows the host's refusal message and next step (#1810): one HTTP client keeps the error code and message from every request, including the 11 places that used to show the raw response body. A user sees the sentence the host wrote, not env var names or a truncated body.
- 2026-10-20 — One feedback channel (#1790): the Comments panel and the Needs
  attention rows speak through `announceStatus`, every mutating command's
  toast carries Undo, an error toast has its own look and holds no internals,
  a gesture's message clears with the gesture, "Inspect History" opens History
  on every shell, and an empty state carries its action ("Show all comments",
  "Add a comment", "Clear filters").
- 2026-10-20 — Names and chrome (#1794): every control shows its command's catalog label or one declared short form, and a Vitest walk compares buttons, menu rows, palette rows and the capabilities manifest. Select tool, Blade tool and Toggle comment mode name the pointer tools, and the rail's cut reads Blade cut. The status row and Activity chip read as sentences. The clip inspector drops the monospace ID rows and the fade sliders for number fields with Apply and nudges, and its Delete pair says which leaves a gap and which ripples. The phone help copy names taps and holds, panel tabs are a tablist, and the Ripple and Leave a gap rows name the Delete buttons. The Needs attention group shows that one string as its heading and the Comments panel's mode button uses the command's name, Toggle comment mode.
- 2026-10-23 — A job that fails for a missing model says which one and offers the download (#2046): Export and Bounce ask inside their own dialog and run once more after **Download**, and every other failed job shows **Download {model}** beside the Activity chip, which opens its prompt only when pressed. A failed Refresh mix resumes once after the download; nothing downloads on its own.
- 2026-10-29 — Share in Deliver (#2450): the Share section carries the Share dialog's words unchanged (role descriptions, "Allow AI assistants (MCP)" and its help, the Stop sharing and End room confirms, "No review links yet.", the Refresh mix recovery copy). A copy the browser refuses no longer shows the browser's error: the row says "Press Ctrl C" and selects the whole link, and a record or MCP address that cannot be copied is named in the message so it can be copied by hand.
- 2026-10-29 — Share dialog removed (#2450, part B): the header Invite, Project > Share… and the Record stage's Invite and links go to the Deliver Share section, which carries every word the dialog had. The dialog's cases in this document now name the section.
- 2026-10-31 — Create menu names (#2294 S7b W1): the stage's Create here menu replaces the old one, so its rows read Split here, Comment here, Add chapter here, Add volume point and Paste; "Add comment" and "Add envelope point" no longer name menu rows (the commands keep their catalog labels), and the line naming the tracks Split here cuts is gone.
- 2026-11-01 — Prepare re-run (#2908 slice 1): audio added after a run shows its plan on the Getting ready rows ("Priya only · 3 kept", "All 4 tracks, Priya joins", "All 4 tracks" for Clean and level, "Whole episode") and the hand-off reads "Process new audio" until the run is done. Skip is for one run only and Advanced states that its switches reset when ShareCut restarts. "Apply sound actions" joins Advanced with its cost in plain units, and a finished run says "1 new · 3 reused" and "Done in 1 min 12 s. 9 of 13 results were reused, so this run did less." Terms added: Process new audio, Skip (a plan row), Apply sound actions.
- 2026-11-05 — Record More sheet (PR 3277): More no longer has Stop take or Land. Hold the Record button to stop; Enter or Space asks once. Landing runs on its own once a recording is saved, and a failed land shows Retry on the take row in the Takes tray.

- 2026-11-08 Deliver export feedback (#2455). Settings-only staleness uses
  "Export is out of date"; canonical edit-only staleness includes approved clips
  and chapters. A delivered receipt failure survives delayed running feedback.
  Feed changes the next loudness choice only after a fresh export is admitted.
- 2026-11-10 Prepare cleanup (D-hp-23): the ⋯ menu with "Run everything again" is gone; Run again from here on Transcribe re-transcribes. Apply sound actions moves from its own "Listen for sounds" group to the second step under Find suggestions, and a new-audio plan keeps five rows, with the sound cost on Find suggestions.
- 2026-11-11 Stop sharing and End room undo (#3287): the Invite sheet and the Deliver Listen link no longer ask first. Stop sharing and End room act at once and the toast says "Link stopped." or "Room ended." with **Undo** for the server's 10 s restore window (the toast leaves 500 ms sooner); Undo says "Link restored." or "Room restored.", and a refused Undo says "Too late to undo.", "Another room is live, so this one stays ended.", "This link had already expired, so it stays stopped." or that the link or room is already gone. While an Undo toast is open a second Stop sharing or End room is ignored. The inline confirm and its Keep link / Keep room buttons are gone from these callers; `ui/InlineConfirm` stays for the others.
- 2026-11-14 Prepare plan names the room tone bed (#3602): the room tone bed is an operation of the Clean and level row while it is on, named in that row's detail when only some of its operations run, and Skip on that row skips it. It stays a detail of that row; the plan keeps five rows.
- 2026-11-26 End room is gated, not confirmed, when a take could be lost (#4660): this supersedes the #3287 clause above that End room "acts at once". Revoking a room parks its tokens, the host's own take then loses its upload path, and Undo does not bring a lost take back, so Invite's End room uses the End session gate: it is disabled with a visible reason while the stage's room has a running or paused take or one not yet on the timeline, and while the host's Record state is unknown ("Open Record to check this room before ending it."). With the gate open and a guest, producer or viewer connected it asks with the inline confirm ("End the room? Ava is sent out.", Keep room focused, Escape keeps); with nobody connected it still acts at once with Undo. After an end, and after its Undo, the Record stage looks the room up again and shows "No record room yet" at once. A room that is not the stage's room is not gated on the take. Stop sharing is unchanged.
- 2026-11-30 End room in the host's Record header stops and saves (#4660, PR A): this supersedes the 2026-11-26 entry above for the new button; Invite's and Deliver's End room and More > End session are unchanged until PR B. The Record room header has a danger **End room** button after the status pill, away from Record (on a portrait phone it takes its own right-aligned 44 px row). Idle and empty it ends on one tap with the usual "Room ended." Undo toast. If a take is recording or paused, or anyone besides the host is connected, it asks in the app's confirm dialog ("End room for 2 guests? Recording stops and saves."; "End room? Recording stops and saves." with no guests; Keep room first), then stops the take, waits without a time limit for it to be saved (only the status check has one: if the server does not answer it in 20 seconds the room stays open and says "Couldn't check what has saved. The room is still open.") (the host's own recording finished, every person owed audio for the take has landed, no live comment waiting, a status check newer than the stop), checks that again in the moment it revokes, and ends the room with Undo. While it waits the button reads "Saving the take..." beside a **Cancel** that leaves the room open with the take stopped. A refused stop, a recording that failed to land, or a failed end keeps the room open and says why ("Couldn't stop the take. The room is still open."; "A recording didn't save. Fix it in Record, then end the room."; "Couldn't end the room. Your recording is saved. Try again.", and the next tap ends it with no second question unless a guest joined or a new take started since, which asks again). A person who left before their recording saved, and stays gone for a few seconds, cannot be waited for: the host is asked once more, by name ("End room and lose Ava's audio", superseded by the 2026-12-05 recovery follow-up below), and the default is to keep the room. Cancel ("Cancel ending the room") appears only while it waits for the save, not while it stops the take or ends the room, and focus moves to it and back to End room. While the header's End room runs, Invite's End room (and the shared share flow Deliver uses) refuses with an inline error ("End room in the Record header is already under way. Wait for it to finish or cancel it.") and More > End session reads "End room in the Record header is already under way." (superseded: More has no End session now, see the 2026-11-30 entry "More > End session is removed"). A room that Undo brings back can be ended again. Leaving the Record stage while it waits abandons the wait, closes any open question and revokes nothing.
- 2026-11-30 Host Comments sheet starts closed on a short phone (#4660): on a phone 30rem (480 px) tall or less, landscape or a portrait screen that short (667 x 375, 568 x 320, 320 x 460), the host's Comments sheet starts closed to its peek bar in every phase, not only during a take, because the open sheet covered the header End room; one tap on the peek opens it, and it stays as the host leaves it, so a sheet opened in portrait stays open after rotating until they close it.
- 2026-11-30 End room is the Record header's door; Invite keeps one only for an earlier room (#4660, PR B2): this supersedes the 2026-11-11 and 2026-11-26 entries and the "unchanged" clause of the PR A entry above for Invite's and Deliver's End room. Invite and Deliver no longer end the Record stage's current room, and every room while the host's Record state is unknown has no End room there; the inline confirm, the "Keep room" button, the lobby-guest question and the take gate are gone from Invite. Invite offers a plain **End room** only for an earlier room that is not the Record stage's current room and not the newest listed room (right after Create record links the stage's snapshot still names the old room, so the new room would otherwise look earlier), once the Record state is known (so a stale earlier room from a failed "create another room" stays endable); it acts at once with the usual "Room ended." Undo toast. It does not check that room for connected guests or unsaved takes, which is why it is offered only for earlier rooms; each button is named by its room ("End room created Nov 1, 2026, 10:00 AM"). When the Record state is unknown, an Invite end refuses with "Open Record to check this room before ending it." More > End session is unchanged until PR B3.
- 2026-11-30 Create record links waits for End room (#4660, PR B2 follow-up): this extends the entry above and supersedes nothing. Making new record links ends every earlier room, the Record stage's current room included, with no Undo, so Invite's **Create record links** is held while that room has a running or paused take, anyone besides the host in it (a guest, a producer or a guest still in the lobby), a recording still saving or not on the timeline, or a state the app cannot check (the click reads the room from the server, so it works from any stage, and the command palette's **Create record room**, which the Record stage's buttons also run, passes the same check). The button is disabled with the reason beside it ("A take is running. Stop it, then use End room in the Record header before creating new links."; "Someone is in this room. Use End room in the Record header before creating new links."; "Open Record so it can check that everything has saved. Then use End room in the Record header before creating new links."; for a saving take, what is still saving followed by "Use End room in the Record header before creating new links."), the reason is read out as a status note under the buttons, a click made anyway checks again, on new upload rows rather than the last poll, and says the same in the sheet's error line (or "Checking what has saved is taking too long. Try again in a moment." if that check does not answer in 8 seconds), and nothing is copied to the clipboard. It is also ignored with "Undo is still available." while an earlier end's Undo is open (the palette refuses with the same words), and refuses with "End room in the Record header is already under way. Wait for it to finish or cancel it." while the header's End room runs. A room this host just ended, and the first room (the server reports none), are not held; a cached room list never opens the gate. Only the current room is checked: an earlier live room with people in it is not, and the server revokes it. After a new room is made the sheet adds the server's own note when a take or recording was left behind. The app checks one moment: a take that starts between the check and the request is refused by the server only while it is open, and a guest can join in that gap too, so this is a guard rather than a guarantee.
- 2026-11-30 More > End session is removed; End room in the Record header is the only end (#4660, PR B3): this supersedes the 2026-11-14 entry that kept More's End session focusable with `aria-disabled` and the "unchanged until PR B" and "unchanged until PR B3" clauses of the 2026-11-30 entries above. The Record More sheet no longer has an **End session** button, and there is no 10 s "Ending this session in 10 seconds" toast with Undo and no "End room in the Record header is already under way." line in More. The Record header's **End room** acts at once after its question, with the server's 10 s restore window behind the usual "Room ended." Undo toast, and it stays disabled with "Ending the room is already under way." while its own question is open, with "Undo is still available." while an earlier Stop sharing or End room still has its Undo open, and with "Another change to the links is still running." while a change from Invite or Deliver runs, so the take is never stopped for an end the server would refuse. Leaving the Record stage no longer flushes a pending end, because none is pending on a timer any more; a header End room still waiting for a save is abandoned and revokes nothing. A guest the host agreed to lose who connects again is no longer excused: if they upload and drop again before the room ends, the host is asked about their audio a second time. Invite's End room for an earlier room and the MCP and CLI revoke tools were unchanged by it.
- 2026-11-12 Phone guest Listen (#3784): a phone Commenter link shows no text field until the guest taps **Comment** in the Listen dock (a Viewer link has no Comment button and no field); the tap pauses an episode that is playing, and **Post** or **Close** plays on again only if the tap paused it and nothing touched the transport since. The comments row, shown only while the link holds comments, suggestions or something needing attention, reads "15 comments" (with " · 2 suggestions" and " · Needs attention" after it when those exist), shows the comment being heard with its author, time and count, and says "Comment added at 1:26" for about 3 seconds after a post. The role chip is an icon only on a phone and on a phone Viewer or Commenter link the Script has no header row, only a one-line "Read only" caption for a Viewer.
- 2026-11-13 Phone guest Listen (#3784): the comments row is named from what it shows, starting "Show 15 comments" ("Show 1 comment" for one) and followed by the comment being heard or the "Comment added" line, shows the count beside the comment icon, and opens the Comments list, at the comment being heard when one is; the post is announced once, by the status line. The dock has no Chapters button when the link has no chapters or the chapter list fills the middle, and its Comment label hides at and below a container width of 23.5 rem (376 px at the default text size).
- 2026-11-16 Guest offline cover (#3891): a review link that fails to load on a device the browser reports offline reads "You're offline" with "This page opens the episode by itself when your connection is back." and **Try now**, instead of blaming the host with "The host's computer is asleep". The page tries again by itself when the browser reports the connection back, and every 30 seconds; a retry that fails with the browser online reads as that failure does anywhere else: asleep for no answer, a 502, a 504 or a 503 that is not busy, and its own cover for any other answer.
- 2026-11-17 Review link loading (#3891): a guest's loading screen says "Loading <name>…" (before the name is known, "Loading the episode…") to a screen reader and shows the name with "Loading…" under it in the header the studio will use, so the bar and the name hold still when the studio opens (the version label arrives later, in the line under the name). A guest never reads "Project": the header says "Episode" if no name ever arrives. The recording room's "Joining the room…" is unchanged.
- 2026-11-19 Join again on the unsent cover (#3834): "Your recording didn't finish saving" offers **Join again** as a third action under **Save my recording** and **Try saving again** to a guest who left, with "Or join again from this page." and no promise that anything uploads. It is not offered after the host removed the guest or closed the invite, when the device could not be read, on "Check your downloads", or once the cached lease is more than 6 days old.
- 2026-11-21 Host or device away while a review link is open (#3891): a page whose host stops answering says "Can't reach the host" in the save light (with " · N waiting" when edits wait) and, once, "Can't reach the host. This page keeps trying."; a guest whose device is offline reads "You're offline" the same way. A saved copy opens the live episode by itself when the host answers.
- 2026-11-21 Guest comments while the host is away (#3891 slice 2): a comment or reply a guest posts while the host cannot be reached is kept on the device instead of refused with "Couldn't reach the server". The field clears and the line says "Comment kept. It sends when the host is back." (or "when you're back online", or "when you can reach the host"); the comment shows in the list as "Waiting to send", then "Sending…", and becomes the real comment in place; **Don't send** calls it back with **Undo**; Needs attention counts what waits and hands back, with the reason, **Copy**, **Dismiss** and **Put it back**, what the host refused for good. The save light's "N waiting" counts them. Action ticks are unchanged. A refusal that arrives in the background is spoken once as the Needs attention summary, and taking a comment out with Don't send takes its waiting replies with it ("Comment and 1 reply not sent").
- 2026-11-24 A queued clip trim is kept, not saved (#1816): a trim that cannot reach the host says "Trim kept. It sends when you can reach the host." and offers no Undo, and a second trim of a clip (or of a clip its ripple moved) says "This clip is waiting to send. Trim it again once it has." instead of failing with a stale boundary. "Trim saved" is for a trim that landed.
- 2026-11-26 Glossary rows "Listen for" and "Unsure stretch" removed (#1998): Studio's split result does not name stretches to listen to or report unsure time, so the terms no longer name anything on screen. "Overlapping speech" now says Studio neither pulls it apart nor reports it. "Voice sample" is removed too: the Source card keeps no voice sample, Listen or Clear. The 2026-10-12 and 2026-10-15 entries above describe the dialog as first built.
- 2026-11-27 Playback speed (#3816): the player gains one speed button that cycles 1×, 1.25×, 1.5× and 2×, named "Playback speed, 1.5×" and announced on every change. The choice stays on this device and is never saved in the episode. A person following you plays the rate you play at, and returns to their own chosen speed when they unfollow (a follower plays the leader's speed; on a link to the live episode the voice pitch shifts at any speed other than 1× until slice 2). Any link to the live episode (Viewer, Commenter or Editor) and following someone show the button disabled with a visible reason; a published review plays at any speed.
- 2026-12-01 Wrong FFmpeg release on the Setup card (#4975): in a browser or source install the "Audio tools are missing." card says which version it found and which it needs ("This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.", or that FFmpeg and FFprobe do not match) instead of "Reinstall ShareCut Studio to restore them.", and keeps the setup guide link. The title stays "Audio tools are missing." for now. The desktop, iPhone and bundle copy is unchanged. The Models sheet row and the Import line "Set them up above" still say reinstall or set up; they follow in a later slice.
- 2026-12-02 Open other says which path mistake it was (#5009, Journey C slice 4): the path form's one error, "That folder has no ShareCut episode.", now has two siblings, one for a folder Studio cannot find and one for a path that is a file, chosen by the open route's `project_folder_missing` and `project_not_a_folder` codes (HTTP status and server messages unchanged). Spec deviations, recorded here because `docs/design/stages` is frozen and still shows the old text: the two added sentences (the spec has one error); the field's visible placeholder is now the example "~/ShareCut/My episode" instead of "Folder of the episode" (which stays as the accessible name); and the moved-card hints are reworded, because the old moved-card hint named Open other… for a card that only Find… replaces and the no-picker hint told the person to press the button they had just pressed. The field also asks the phone keyboard not to capitalize, correct or spell-check the path. A failed Reveal or Duplicate on a moved card now reloads Recent so the Find… the hint names is on the card. The command palette's Open project… uses the same two sentences when a recent row's path is missing or is a file.
- 2026-12-02 A moved Recent card has a visible Remove from list (#5034): the card whose folder moved showed only Find…, so a touch user had no visible way to take it off Home (the card menu needs a right-click, Menu key or long press, and the phone swipe was hidden). It now shows a quiet text button, "Remove from list" (accessible name "Remove from list, {name}", 44 px on a touch screen), before Find…, in one row under the text. It runs the same removal as the menu and the swipe: the card goes at once, a failed removal puts it back with "That episode is still listed. Try again." (and that line is the only notice shown), and a successful one is spoken as "Removed from list: {name}." (name only, never a path) and clears on the next removal, on a reload or after 6 seconds. There is no confirmation and no undo, because only the list entry goes and the episode and its folder stay; there is no first-time hint, because the visible button answers the question. The Terminology table gains the row "Remove from list". Spec deviations, recorded here because `docs/design/stages` is frozen and still shows the old behaviour (precedent: the 2026-12-02 Open other entry above; the owner can veto at gate time): `spec-review-deliver.md` line 96 (a phone row is 72 px and swipes left to show Remove from list) and line 97 (a missing folder shows a dimmed card with "Folder moved" and a "Find…" button), line 553 (the shared "folder moved (dimmed + Find)" element) and `design-system.md` line 513 (the Remove row, which lists Home Recent as swipe left) now read: a moved card shows "Remove from list" and "Find…", a moved phone row no longer swipes (it has no swipe Remove panel, so there is one Remove, not two) and is taller than a healthy row (about 108 px at 390 px wide, 126 px with 44 px targets, against 74 px), and a moved card hides its decorative waveform strip so the buttons fit in its 240 x 152 size. The moved-card notice and the no-picker notice ("Remove the card.") keep their words; the second is now true on a phone, where the button is visible.
- 2026-12-02 A way back to the Setup card after Not now (#5100, Journey C slice 10): an episode whose chip says "Waiting for setup" had no visible next step once the Setup card was dismissed for the tab. Home now keeps one line above Recent, "1 episode is waiting for setup." or "N episodes are waiting for setup." (digits, the chip's own term, counted over the listed recent episodes) with a text button, **Show setup**, whose description is the sentence. It shows only while the card is dismissed and an episode waits, in the needed and check-error states, and in a status read that is still pending after 8 seconds (the card's own check-failed point; the reopened card starts its own 8 second check, so its **Try again** follows 8 seconds later); no line while the card is already back, downloading, failed, or tools are missing or unsupported. **Show setup** clears the tab flag and puts focus on the card's first action; **Not now** moves focus to the line, or to the first recent episode when no line shows, instead of dropping it to the page. No new live region. `docs/design/stages` is frozen and shows no way back after Not now. No new Terminology row.
- 2026-12-02 Home keeps one shape while its list loads (#5107, Journey C slice 7): on a first run the Start tiles stood at 160 px and the empty answer made them 220, and the loading skeleton (7 rem blocks in columns of its own, 3 rem bars on a phone) did not match the cards or rows that replaced it. The skeleton now draws the answer's geometry inside Home: the same columns as the card list, 9.5 rem card blocks with the list's gap, and 4.625 rem (74 px at 100% text) row blocks with the row gap on a phone, with no padding of its own; the shared Skeleton and its other users are unchanged. On a laptop or tablet the Start tiles, the Recent heading row, the Setup card (while checking or needed) and the install hint stay mounted but hidden (`visibility: hidden`, and `inert` where they are controls) until the first answer or the 4 s "Still loading..." mark, so the skeleton sits where the list lands and nothing visible moves; the Setup card's own status stays in the accessibility tree, and the working status line is not hidden. Once Home has answered or failed once nothing is hidden again, so Try again keeps the tiles. Product cost, accepted: for 0.3 to 4 s of a slow load a wide Home shows only the skeleton, with no tiles or Setup card, and Tab skips them (Mod+I, R, Mod+O and ? still work and a drop shows only the drop overlay). Residuals, not changed: a first-run answer after 4 s steps the tiles from 160 to 220 px once; on a phone the first-run tile row is inserted above the Setup card at the empty answer; the waiting-for-setup line first shows with the answer, so a returning user with Setup dismissed and a waiting episode lands one line below the skeleton; a notice or working status visible during loading can move at a first-run answer; the Setup card's 300 ms and 8 s clocks start at mount; the Open other path field loses its mount focus while held. Spec deviation recorded here because `docs/design/stages` is frozen: the phone loading rows are 74 px with the list's gap, not 3 rem bars. Gate: `e2e/home-loading-shape.spec.ts` compares skeleton and real boxes (x, y, width, height within 1 px at 100% text) at 1280, 820 and 390.
- 2026-12-02 The not-served cover names the episode the address (link) is for (#5126, Journey C slice 12): when this computer is open on a different episode, the cover's sentence reads "The link is for "{requested}", but this computer is open on "{served}"." (just "This computer is open on "{served}"." when the link's name is missing, unusable or the same), the names isolated for right-to-left text, taken from the address bar and never shown as a path. **Open {served}** has focus on arrival, so Enter opens the episode this computer is open on and **All projects** is one Tab away (focus differs from the review-link cover, which focuses its title). Cover buttons are 40 px (primary on a page-size cover), 36 px (primary on a region cover) and 32 px (text buttons) with a mouse, where they were about 25 px (primary) and 26 px (text); touch (44 px) and the phone primary (48 px) are unchanged.
- 2026-12-02 Share warnings link the guide instead of naming a file (#5148, Journey I, Invite sheet H6(a)): a link made while online sharing isn't set up, or whose audio guests can't play from the host's cloud storage, no longer says "docs/host-online-relay.md", "bucket" or "CORS rule". It keeps the "… created and copied" line and adds a plain note with a guide link on its own 44 px line ("How to turn on online sharing", or "How to set up your cloud storage for guests"), spoken once by the polite feedback region instead of as an alert. Deliver shows the not-set-up note under the Listen row. A record room no longer repeats the not-set-up sentence its card already says. When both apply, not set up wins.
- 2026-12-03 Invite says it once (#5181, Journey I, Invite sheet H2): while the Invite sheet is on screen, "Review link created and copied", a refused copy, a copied, replaced or record link, and a "Link stopped." or "Room ended." with no Undo (also from the Record header's End room with Invite open over Record) show only in the sheet's status line (the latest one stays until the next confirmation replaces it, or a link is made or stopped, the project changes or the sheet closes away from Deliver) and the screen reader, with no toast over the sheet, so Copy stays tappable at 200% text on a 320 px phone. Accepted gap: when the sheet hides its status line behind an error (a record room made with notes shows them as one) or the Refresh mix notice (for example a record room made with notes, a refused guest or replaced-invite copy, any confirmation while Refresh mix is waiting, a link made when the list then fails to load, an End room over an earlier error), the confirmation is not drawn: a phone's screen reader still speaks it, and on the desktop's modal sheet it is silent. Deliver's Listen link keeps its toast with the sheet closed; Stop sharing and End room keep their Undo toast, and Undo's "Link restored." or "Room restored." still shows as a toast over the sheet. The Record commands Copy guest link and Create record room, from the palette or an agent, and the sheet's Refresh mix ("Refreshing mix preview…", "Mix preview refreshed", "Refresh failed: …", "Nothing to mix yet. Import audio first."), still toast over the sheet (follow-up).
- 2026-12-02 Prepare shows measured transcript reuse (#2908). After a successful run, Getting ready says "Reused 3 of 4 transcripts". Transcribe says "1 new · 3 reused" when it has no word-timing guidance to show. The summary counts transcripts this run reported. Keeping a transcript still allows the pipeline to refresh its word flags.
- 2026-12-03 Incompatible in-process FFmpeg build on iPhone (#4975): an iPhone build linked with an unsupported versioned FFmpeg release reports parsed versions in `version_problem`, and Setup, Models and Import/Record refusals say "Audio tools need a compatible version." and "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x." (no "computer", no reinstall line, and no guide link). When an iPhone has no version problem, reinstall copy and "Set them up above" remain unchanged.
- 2026-12-04 Post-session guest upload recovery UX (#5267): scoped `/rec/<recovery-token>` links (`mode: "record_recovery"`) open the upload-only **Recordings to send** view without opening a live room WebSocket, requesting microphone access, or showing JoinSheet, with explicit phases (`Waiting for connection`, `Sending • X of Y MB`, `Verifying`, `Saved to project`, `Waiting for host to come online`), Pause/Resume from confirmed parts, tab-open copy, **Save a local copy** lossless export, honest different-browser/unreadable-storage states, and phase-only polite live-region announcements. Clicking Leave after Stop with unsent local audio opens the **Recordings to send** modal ("Part of your recording is still on this device. The host doesn’t have it yet." with **Finish sending**, **Save a local copy**, and **Leave and finish later**), ended live-room links preserve local audio with a persistent **Recordings to send** notice, and the relay cold-start 503 `/rec/<token>` page inspects origin-scoped OPFS for local export and reloads when the host returns.
- 2026-12-04 Playback speed on live links (#3816 slice 2): live-episode review links (Viewer, Commenter and Editor) now support 1×, 1.25×, 1.5×, 2× playback speed and 2×/4× shuttle scans with pitch preserved in real time, including while following someone at another speed. When a browser cannot load the pitch processor on a live link (for example an insecure network page or an unsupported browser), playback falls back to 1× and the speed button stays visible and disabled with "Playback speed isn't available on live links in this browser." (superseding the "yet" live-link hold in the 2026-11-27 entry).
- 2026-12-05 Recovery follow-up (#5267): the offline page counts full-quality audio files and shows one Save action per file when more than one is present, with its take and segment numbers, size, local file modified time and distinguishing file number. The page explains that while Studio is offline it cannot tell which local recording belongs to the current link and modified times can match. One press saves just that file with its number included in the download name. End room asks "End room with {Name}'s audio still missing?" and explains that Studio has not received all their audio yet and that a local copy may be available for a recovery link. **End room with audio still missing** retains the danger confirmation; **Keep room** stays the default.
- 2026-12-08 Keep on words restores what was cut (#5061, Action bar finding 3-A): Keep shows on selected words only when the selection spans a join where a cut took words out of the selected source, from the host or an editor link that can apply edits (a read-only link or a suggest-only link never sees it). It was gated on the muted flag, so words that were only muted offered a Keep that opened History. A cut that took only a pause gives no Keep on words. Keep is enabled exactly when at least one cut word will come back. A cut the bar made with Cut on words was saved without a typed inverse (it was a punch), so Keep showed disabled with the same History reason the cut's seam gives ("Undo this in History" for the host, the can't-be-put-back line for a guest); the 2026-12-15 entry below makes the bar's Cut on words restorable. Muted and ignored words never show Keep: **Restore ignored words** in More and Unsuppress in the Inspector bring them back. When the selection spans several cuts and only some can come back, Keep restores those and the status says what stayed cut ("Kept 3 words. 2 cut words can only come back through History."). Keep restores the records of the cut seams under the selection in one step, keeps the selection so the strike clears in place, and says "Kept 1 word" or "Kept 3 words", adding "on 2 tracks" when the record covers more than one track (the words that came back, which can be more than were selected), with Undo. Seam Keep gains the same Undo. Keep by words is a GUI selection; MCP and the CLI restore by record id (`revert_applied_edit_tool`, `podcast edit restore-edit`). Spec deviation recorded here because `docs/design/stages` is frozen: `spec-edit.md` line 66 shows Keep on words without this rule.
- 2026-12-08 "Record over" and a solo room (#5061, Action bar finding 3-A): the Action bar's Record verb on words or a range reads **Record over** (was Re-record, and Record in the slice 12 entry above, which this label replaces) with the tooltip "Opens Record to replace these words" over words and "Opens Record to replace this part" over a range; it keeps the Record glyph, because a mic with a return arrow reads as Undo and the dot predicts where the button lands. **Record here** on the playhead is unchanged. Record with no room now opens with the parked target first ("Replaces 12:04 to 16:40", plus the selected words as the line to read), ahead of any ended-session card, and the primary button **Record without a guest**, which makes the room without copying a guest link, sends the target when the lobby opens and puts focus on Record; **Create record room** is the secondary button and its note says it also copies a guest link. A parked target is checked against the audio under it at every send: if a cut moved those words or that spot, nothing is sent and the status says "Not set: those words changed. Select them again in Edit." (or "Not set: the audio at that spot changed. Pick the spot again in Edit." for Record here), and **Create record room** opens a room with no target. If the room is past the lobby the status says why: "Not set: this room already has a take.", "Not set: a take is under way." or "Not set: this room has ended." The note itself reads "Those words changed. Select them again in Edit." with **Back to Edit**, which returns focus to the stage. Spec deviations recorded here because `docs/design/stages` is frozen: `spec-record.md` lines 38, 300, 311, 354 and 366 ("Re-record", mic glyph with a return arrow) and `design-system.md` line 518 (the Record row label) still read Re-record; this entry is the deviation until a tidy with `Stage-Spec-Approved` brings them to Record over with the Record glyph.
- 2026-12-12 Split speakers from Prepare and Source cards (#5840): Prepare's **Getting ready** section shows the one-step **Split speakers** entry when any dialogue track can be split, and every unsplit dialogue Source card with audio offers **Split speakers for {who}** directly instead of guessing whether multiple people are on the track (removing the `"One recording of several people?"` prompt and pre-filled `2` count). The inline **Split speakers** panel requires the host to enter **Number of people** (`2` to `8`, no default), accepts optional voice names and source-second **Voice sample** bounds (with **Hear sample** preview on the timeline), previews voices and turns via **Find voices** (`dry_run: true`) with **Hear**, per-turn confidence percentages, **Low confidence** / **Overlapping speech** flags, and a **Needs attention** filter, edits **Apply split** as one undoable step with toast **Undo**, and reuses the existing Model need row cleanly inside the panel while open. Spec deviation recorded here because `docs/design/stages` is frozen: `spec-review-deliver.md` lines 286-288 describe the earlier Source card inline prompt with a pre-filled `2` stepper and no pre-apply preview.
- 2026-12-15 A Script cut ripples every track (#5061, Journey F slice 9; owner approval Caleb 2026-12-07, "Script cut ripples all tracks", decision D-script-cut-ripples-all-tracks): Cut on selected words, and Find's **Cut all**, close the cut time on every dialogue track as a Seam, in one Undo step, so the ruler, the Player's removed-time pill and the lanes agree. This supersedes D-exact-range-targets for Script cuts only; Cut on a timeline range selection still leaves a gap. The bar's Cut on words now has a typed inverse, so Keep on the cut's Seam works for the host and an Editor, and the 2026-12-08 note that it showed disabled no longer applies. A Commenter's Cut on words is still a suggestion; the host's approval ripples it. A cut that took another speaker's words with it says so after the cut, beside Undo ("Also cut 2 words from Guest"); the host or an Editor is not asked first. An agent's or a Commenter's cut over another speaker's words waits in the Review queue instead.
- 2026-12-24 A guest or producer page that can't hear a room whose live media is end-to-end encrypted through the media server says why in the Alert slot (#6557, not turned on yet): "This link is incomplete, so you can't hear the room. Recording is fine. Ask the host for the link again." when their link has no keys, and "You can't hear the room in this browser. Recording is fine. To hear it, use a current Chrome, Edge, Firefox or Safari." when the browser can't encrypt (a producer's copy leaves out "Recording is fine.", since they aren't recorded). Both are *unavailable* rows with no action, because Retry can't help, ranked after every other row; recording on the device is unaffected. A host whose browser can't encrypt gets the browser row too; a host whose keys can't be had shows the existing "You can't hear the room. Recording is fine." row while the page tries again. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 The host's Record stage says why it can't hear a room whose live media is end-to-end encrypted through the media server, or what to do about its keys (#6557, not turned on yet): "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine." when the app or browser can't encrypt, and "The room's encryption keys can't be saved here. If this page reloads or closes, copy everyone's link again and send it." when the keys last only until a reload. Both are *unavailable* rows with no action, ranked after every other row, and neither puts a dot on the stage bar's Record badge. Keys that can't be had still show "You can't hear the room. Recording is fine." while the page tries again. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 Guest inbox on the recovery page (#5268), dormant until a broker exists: a guest can agree to send recordings to temporary storage while the host is away. Added the Temporary storage term. The rules are in [guest-inbox.md](guest-inbox.md#recovery-page).
- 2026-12-24 End-to-end encryption is on in media server rooms (#6557), so the join sheet's Details now reads "While you're in the room, the room's live audio goes through Cloudflare, the media server Maya's room uses. It's encrypted end to end, so Cloudflare can't hear it. Your full-quality recording never goes through the media server." (in a video room, "live audio and video", "They're" and "can't see or hear them"). It said Cloudflare could hear (and see) them. The live-locked rows from today's earlier entries now show for real. No new term.
- 2026-12-24 In a room whose live media is end-to-end encrypted through the media server, the host is told about a guest whose link is out of date (#6557): a needs-you Alert slot row (a dot on the Record badge away from the stage) "Maya can't hear the room: their link is out of date. Copy it from Invite and send it again.", and a broken-link glyph on their tile with the same words and "can't hear the room, their link is out of date" in its accessible name. It names the person and what the host does, since only the host can send a new link.
- 2026-12-24 In a room whose live media is end-to-end encrypted, the guest and producer join sheet says before Join when the page won't hear the room (#6557): "This link is incomplete, so you won't hear the room. You can still record. Ask the host for the link again." when the link has no keys, and "You won't hear the room in this browser. You can still record. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari." when the browser can't encrypt; a producer's leaves out "You can still record.". It sits under the consent line, above the primary, and joining still records, so nobody finds out only after joining. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 In a room whose live media is end-to-end encrypted, the host is told about a guest or producer whose page can't hear it (#6557): a needs-you Alert slot row per reason (a dot on the Record badge away from the stage), "Maya can't hear the room: their browser can't encrypt live audio. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari." (for several, "their browsers can't" and "update or switch"; "They can still record." left out when a producer is among them) and "Maya can't hear the room: their link is incomplete. Copy it from Invite and send it again." (for several, "their links are incomplete. Copy them…"), and on their tile an ear-off or broken-link glyph with "Can't hear the room: …" as its title and "can't hear the room, their browser can't encrypt live audio" or "can't hear the room, their link is incomplete" in its accessible name. "Incomplete" matches what that person's own page says. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 The host's row for an app or browser that can't encrypt the room's live media now says what to do (#6557): "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine. To hear it, open ShareCut Studio in a current Chrome, Edge, Firefox or Safari on this computer, send everyone's link again from Invite there, and record from there.". Studio is served on the host's own computer, so a current browser opens it beside the desktop app (on Linux the app's WebKitGTK has WebRTC off, so such hosts always need one); that browser keeps its own room keys, hence sending the links again. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 Rooms of up to 4, browser to browser, are end-to-end encrypted too (#6557), with no plain fallback, so the live-locked rows, the join sheet's line before Join and the host's "can't hear the room" rows from today's earlier entries now show in those rooms as well. No copy changed. No new term.
- 2026-12-24 The host is also told about a guest or producer whose browser passed the encryption check but then refused to encrypt a track once in the room (#6557): a needs-you Alert slot row of its own (a dot on the Record badge away from the stage), "Live audio or video with Maya stopped: their browser couldn't encrypt it. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari." (for several, "their browsers couldn't" and "update or switch"; "They can still record." left out when a producer is among them), and on their tile an ear-off glyph with "Live audio or video stopped: their browser couldn't encrypt it. …" as its title and "live audio or video stopped, their browser couldn't encrypt it" in its accessible name. "Live audio or video with Maya stopped", not "Maya can't hear the room", because the refused track may be theirs to the room or the room's to them; "couldn't" because it happened, where the existing row's "can't" is known before Join. Same advice as that row, since an up-to-date browser is still the fix. Spec deviation recorded in docs/gui-surface-audit.md, the frozen spec is unchanged. No new term.
- 2026-12-24 A guest's video send line says "Your video is in the project." once the host's project holds it, and "The copy on this device was removed to free space." once the browser has deleted its copies (#6040). The Terminology table gains the line.
