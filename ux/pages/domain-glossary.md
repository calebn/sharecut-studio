# Domain glossary — concepts, files, screens

Two layers: **Partner terms** (plain language) and **Schema map** (for people who will touch the project file). Engineer canonical: [episode-format-v2.md](https://github.com/calebn/sharecut-studio/blob/main/docs/episode-format-v2.md). The words to use in UI copy are in the [communication philosophy terminology table](https://github.com/calebn/sharecut-studio/blob/main/docs/communication-philosophy.md#terminology).

---

## Partner terms (start here)

| Term | What it means for a host or guest |
|------|-----------------------------------|
| **Hold to choose between overlapping items** | The one-time touch tip when a tap reaches more than one timeline item. Hold to open the chooser; the ordinary tap still picks its usual item |
| **Episode / project** | The session you’re editing or reviewing |
| **Open episode after Move** | If the previous page is still open after a confirmed move, Settings shows the new folder and **Open episode** opens the moved episode there. |
| **Mix sheet** | Phone More → Mix controls all tracks. Hosts and Editors save M and Volume; other guests use local M. S is local for everyone |
| **Track** | One speaker mic (or music bed) |
| **Editable DAW session** | The host can export the saved tracks and editable clips as a ZIP for another editor from Deliver. Each format names the apps tested. For a finished mix, use WAV in Episode file. Find it under Deliver, Episode file, Editable DAW session. |
| **Download all** | After a browser export, Deliver's filled button downloads every current audio, transcript, chapters and feed file as one ZIP. The desktop app shows **Reveal in folder** instead. A file that is out of date, a selection export and a DAW session are not in it |
| **Reading copy** | Optional paragraph-style transcript file in Deliver. Detailed text and Copy keep the timestamped layout |
| **Clip** | A kept stretch of audio on the session |
| **Insert segment** | Add saved audio, such as an intro, to the episode. Review its effect on the timeline before inserting. If the timeline changed, choose **Refresh preview**, check the new summary, then choose **Insert** |
| **Split speakers** | One recording of several people becomes one track per speaker. Every track plays the same audio and goes quiet where someone else talks, so together they sound like the original. The host opens **Split speakers** from Prepare's **Getting ready** section (on a phone, the entry after Sources) or an unsplit Source card, states how many speakers there are (`2` to `8`, required), optionally sets voice names and a short **Voice sample** per person, runs **Find voices** to preview each voice and turn (highlighting **Low confidence** and **Overlapping speech**), and applies with **Apply split**; Undo puts the single track back. Voices talking at once are not pulled apart: that stretch plays once, on one track (by default; the CLI's `--crosstalk both` plays it on every talking speaker's track). |
| **Move to {speaker}** | After Split speakers, a selected span on the wrong track can be moved to the named sibling. It goes quiet here and plays there. Undo restores both |
| **Checking recordings for edits** | Optional background checks shown in Prepare. Pause stops further checks and may finish the current check, Resume waits until audio stops playing and other work ends, and Retry repeats only checks that could not finish. A check whose request failed reads "Trying again in a moment" until it runs again, unless audio plays or other work runs. These checks never block the next stage |
| **Pending cut** | A suggested remove not yet approved |
| **Pending proposal** | A suggested chapter marker, music ducking, or volume envelope change waiting in Review (`Proposals`) for **Approve** / **Reject** |
| **Approve / Reject** | Commit or discard a pending split, mute or proposal (a pending cut says Cut / Keep) |
| **Ripple / Leave a gap** | The two edit modes for trim, delete, cut and paste. Ripple closes or opens the time on every speaker's track, so everyone stays in sync; Leave a gap leaves silence (or pastes over) and moves nothing else |
| **Comment** | A note at a time on the mix |
| **Room tone** | A track's own quiet background sound, laid into the gap a cut leaves so the track does not drop to dead silence. A track with none to lay gets a silent pad, and the cut still applies. An extracted sample retains its original recording and range. The pipeline cuts one for each dialogue track that has none (on by default, `room_tone.extract_bed`); recorded or manually assigned beds are preserved. A session keeps the room tone it recorded, and the host can give a track that bed from **Use room tone from…** in the track inspector; it is one undo step and happens only on the host's request. Recorded beds are kept; a new one (another session, or a retake on another microphone) waits for the host, who picks **Use new room tone** or **Keep current**. A guest's room tone reads "saved to the project" only once it has landed there, and a guest can send the same recording again. In Record, a host can start a one-minute room-tone round on ready, consenting devices it names, including the host with the mic on and no saved bed in this room |
| **Review mix** | Frozen listen file for guests (link previews and agents) |
| **Play range** | Commands and shortcuts plays a selection on a live review link. The published copy plays from the Player. Ask the host for a live link to play a selection. |
| **Key remap** | In Commands and shortcuts, Tab on a keyed command's row that can be remapped changes its key, even while the command is unavailable. The command keeps its own Mod and Alt, and its Shift except on Solo track and Playback speed, whose Shift belongs to the default key. A key that another command already uses under the same rules is refused, and a message names that command. Some keys that the command's Shift rule may keep from firing, such as 1 on Redo or ? on Copy, do not replace the working keys. The command keeps them, also takes the typed key, its row shows each, and a message says the added key may not fire on this keyboard. Another such key replaces only the added one. An ordinary remap, or restoring the default, replaces them all. Restoring the default is refused while another command holds that key. The message names that command, or says to open a project that lists it. A chord typed with no key changes nothing. The dialog shows what was refused or added under its list. On a single-key command such as Split, ? is refused because Commands and shortcuts uses it. |
| **This published version isn't available** | The cover for a pinned review or Listen link whose published version cannot be opened. Ask the host to publish a new mix and send a new link. |
| **Review link** | `/r/…` URL with limited powers. It works until the host chooses **Stop sharing**; it never expires on its own |
| **Viewer / Commenter / Editor** | Review-link roles, as in Google Docs. Viewer views and plays; Commenter (default) also comments and suggests edits; Editor also edits directly and approves or rejects suggestions |
| **ShareCut Studio guest** | Full-ish timeline UI; every review role opens it |
| **Proxy listen** | Short MP3 chunks for guest playback (faster than full WAVs) |
| **Shared audio unavailable** | When audio is damaged on a live review link, the alert asks the guest to have the host check the link and offers **Retry**. |
| **Needs attention** | Host pending edits and host/guest offline conflicts, as Check rows in the Review queue; on an ended Record session, a received late recording held back by partial audio already on the timeline or a closed pickup (resolved in **Review** via **Add alongside** or confirmed **Replace**), or, for a person otherwise received or not recorded, a take in temporary storage that needs the host, whether or not it arrived (room tone there too, when they have no take on the timeline) |
| **Video segment** | One piece of a guest's video recording, sent to the host in parts. The host keeps a segment only after the bytes it received match the checksum the guest sent, and a different recording for the same slot never replaces one already kept. The guest's browser deletes its own copy after the host's project holds the same bytes, or sooner, once the host has saved them, when the device runs out of room. The host may save a finished segment on their computer during the take; after the take stops the host puts each kept segment on the speaker's own track, and discarding the take takes it back off. A recorded guest's page sends video when the build can upload. The host's own camera is written into the project as it is recorded, in the same pieces. The ended session's card sums them up as **Camera video** |
| **Numbered name** | When two people in a record room go by one name, the later one is shown as "Ava (2)" in the room and on their new track. The name they typed is unchanged |
| **Recordings in temporary storage** (dormant) | The Record stage's list of recordings waiting in temporary storage that no ended session's card carries. Each line says when the temporary copy is deleted |
| **Recovery link** | A host-minted link for one guest's ended recording session (`Copy recovery link`, paired with `Revoke link`). Copies the link with instructions to open it in the same browser and device they recorded on and keep the page open while sending; warns when online sharing is off or unset |
| **Camera video** (ended session) | A line under a person on an ended session's card saying, in minutes and seconds, how much of their camera video is saved, still to arrive (the host's own: still to go on the timeline), not kept or unusable, and why some waits. Video whose file is on this computer but that the project does not use (an undone or failed landing, a discarded take, a damaged file) is named apart, not counted as saved, and can be deleted from the card (an undone or failed landing can also be added back). Someone the host removed gets a row of their own, "{Name} (removed)", also saying how far into the take they were recorded and, once the host has refused their audio, that ShareCut won't accept more from them in that recording session (what is in the episode or already received stays, but their room tone is added only if a take of theirs is kept). It has no recovery link. It also says why video was refused before it was sent |
| **Camera video** (open record room) | One line under the room, such as "Check Ava's video" or "Still to send: Ava, Sam", that the host can open for each person's video. The host's own is there only for why it waits or was not kept and for files the project doesn't use. Video a device hasn't started to send isn't counted |
| **Not confirmed** | A person's status on an ended session's card when a recording of theirs in temporary storage cannot be opened and they owe nothing it could be, so ShareCut cannot tell whether it is already in the episode |
| **Takes received** | A person's status when their takes are in and room tone of theirs is in temporary storage or stored and not yet on the track. Saved room tone whose temporary copy cannot be opened reads **Not confirmed** instead |
| **Room tone waiting** | A person's status when only room tone of theirs is waiting and they have no take on the timeline |
| **Not recorded** | A person's status on an ended session's card when their browser reported no audio for a take they agreed to record: "Their browser reported no audio for take {n}. If they recorded in another browser, send them a recovery link." Never shown as Received; the recovery link stays on offer, since the report may come from a browser that did not record |
| **Offline queue** | Guest edits waiting until the network returns |
| **Presence** | Who is in the session. Avatars show who is here, and other people's pointers appear over supported controls and the audio lanes. Anyone can hide them with **Show other people's pointers**: a host in Settings, a guest in the menu with their Appearance choice. Click an avatar to follow. A person is named once everywhere (faces, menu, Following pill, Commands and shortcuts, carets, toasts): a named person by name, a guest as "Guest ·3", a number the server gives and keeps while they stay or reload. A role word that repeats the name (a guest called "Guest", the host called "Host") is left out. The role shows beside the name as Host, AI assistant, Editor, Commenter or Viewer, but only to the host and Editor links; Viewer and Commenter links see other guests as "Guest". The People rows in an open More, Stage or Project menu keep the people it opened with, so nothing moves under a finger; someone who leaves reads "Left". |
| **Follow** | Slave viewport (desktop/tablet) or listen-along with the phone playhead (starts at 0, holds the center once passed); Esc or local navigation (including keyboard seek) stops |
| **Online sharing** | The host's computer making its links reachable from the internet. Share says “Guests can open your links”, “Reconnecting…”, “Not reachable online” or “Online sharing is off”; a local-only host sees no line. Studio connects on its own while a link is live; a link made before online sharing is set up says so after the mint |
| **MCP URL** | The address an AI assistant (an MCP client such as Claude or ChatGPT) uses for one review link: `{base}/mcp/{token}/mcp`. Share mints it only when the host ticks **Allow AI assistants**, and copies it via **Copy assistant link** inside More (with "MCP URL" in secondary/tooltip text); the assistant gets that link's permissions |
| **Connection address** | The local address a person pastes into an AI app so it can use the open episode, on **Connect agent** (for example `http://127.0.0.1:8765/mcp`; the port can differ). Its status line says when an app last *used* it, never that one is connected. Not the review link's **MCP URL** |
| **JSON configuration** | The connection address as JSON for an AI app's configuration file. On **Connect agent**, choose **Use a configuration file** to see it or **Copy JSON** to copy it |
| **Full mix / Edited stems / Original** | What you’re hearing: all tracks mixed with edits and effects, each track on its own (not mixed) with edits and effects, or the source audio without edits or effects |
| **Source vs timeline time** | Original recording time vs “when you hear it on the mix” |
| **No mix yet** | No mix has been rendered (never rendered, or a failed render left none), so Full mix plays nothing until the host refreshes it. Shown in place of Mix out of date |
| **Mix out of date** | Mix preview is behind recent edits — refresh/re-render. A guest sees it too, without an action, when the mix they hear is behind (a frozen Viewer or Commenter link plays the published mix and never shows it or **Updating mix**; live review links can show stale and show **Updating mix** while the host's mix rebuilds). Export re-mixes and re-masters a stale mix itself; publishing a review version asks you to refresh first |
| **Ripple** | A trim that moves every later clip on every speaker's track to close the change. A wave mark and the word "Ripple" show it while you drag, with arrows on each track to where its later clips go; a grab at a join rolls the join instead |
| **Armed (touch)** | A long press picks up one timeline target, such as a fade, an envelope point or a whole clip; only it drags, along its own axes, until you lift. A second finger cancels it |
| **Jog pad (touch)** | After a long press arms a fade, trim, pending edge or envelope point on a phone, Auto may open a trackpad in the drawer's place so the finger does not cover the target; slide up while dragging to slow the move, then **Done** or tap outside to finish |
| **Create menu** | A long press on empty timeline space on touch, or a right click or Shift+F10 with a mouse or keyboard: split (on the selected tracks, or every dialogue track), comment, add a chapter, record here (host), add a volume point on the lane, or paste, at that time. On a phone the rows show in a sheet |
| **Bleed / suppress** | Wrong-mic words hidden so cuts don’t follow bleed |
| **Bleed gate** | Reduce verified wrong-mic audio while retaining speech and uncertain audio. Suppressing a word alone does not mute it. A selected gate region follows its original audio through later edits. |

---

## Two clocks (critical UX concept)

| Clock | Meaning | Examples in UI |
|-------|---------|----------------|
| **Source** | Seconds into a track’s raw file | Cut ranges, word timestamps, pending edit math |
| **Timeline** | Seconds on the edited session listeners hear | Playhead, comments, chapters, social clips, premix |

**Rule of thumb for copy:** “When you hear it on the mix” → timeline. “Where it sits in the original recording” → source.

Clips are the bridge. The product should rarely ask users to convert clocks manually.

---

## Schema map (concept ↔ storage ↔ screens)

| Concept | User-facing meaning | Storage | Screens |
|---------|---------------------|---------|---------|
| **Episode / project** | The session being edited | `episode.sharecut` (`meta`, …) | All |
| **Host home** | New / Open before a project is loaded | `POST /api/project/create\|open\|pick` | Loopback ShareCut Studio only (not guests) |
| **Mix sheet** | Phone More → Mix controls all tracks. Hosts and Editors save M and Volume; other guests use local M. S is local for everyone | Existing track mix and listen state | Phone full-height sheet |
| **Track** | One speaker/mic (or bed) | `timeline.tracks` (+ sources) | Timeline headers, Mix, FX inspector |
| **Clip** | Kept audio placed on the session | `timeline.clips` | Timeline lanes, body-drag move, fade/join inspector |
| **Fade / join** | Soft edge between kept regions | `fade_*_ms`, `join_in_mode` | Clip edges, inspector |
| **Fade shape** | How a clip's fade-in or fade-out ramps: Linear, Equal power (quarter sine) or S; ignored at a cut or blended join | `fade_in_curve`, `fade_out_curve` | Inspector Fade in shape / Fade out shape |
| **Pending edit** | Suggested remove/mute not yet approved (a region in its type's hue: cut red, mute orange, split amber) | `editorial.edit_decisions` | Review queue (host), edit overlay, inspector |
| **Pipeline run suggestion** | An assistant's request to run the pipeline, waiting for the host while agent review is on. The card names the first and last step and their effects, the steps it leaves out, and every changed setting (each that differs from the defaults). Approving starts the run; steps that finish stay if the host stops it. If the run cannot start, the card says why and stays | `editorial.edit_decisions` (a held command) | Review queue (host), Pipeline panel while it runs |
| **Applied edit** | Committed cut provenance; a cut shows as a Seam diamond that tracks the adjacent clip pair as later edits move it (Review carries the description); a mute keeps a thin tick in the mute hue with no hover label | `editorial.edit_log` | Review/history context, “why was this cut?”; source MUTE Restore or Open History for cuts |
| **Transcript word** | Timed text + confidence / suppress / ignored / `suspect_hallucination` (below the track's own audibility floor or over digital silence, or when the local forced aligner finds no acoustic evidence (`alignment_score` below `transcribe.forced_alignment.min_word_score`); flag only; the Script pane marks an unsuppressed, unignored flagged word with a dotted underline and a tooltip, names the warning for screen readers, and the word sheet repeats it as a line); a zero-duration word stamped exactly where a cut begins still maps onto the kept clip's last 1 ms, so it shows mappable rather than missing in the word inspector and export QC; a suppressed word the combined transcript drops from every same-track utterance window (its utterance's first/last word, or a run between two utterances) still shows as a chip, attached to the nearest same-track utterance by the view mapper, so Correct and Unsuppress still reach it (a track that is all-suppressed gets dimmed, view-only suppressed-only rows instead, one per gap-run, so its words are reachable too); a word a person or agent suppressed (or un-suppressed) directly, rather than a heuristic pass, is `audibility_locked` — reconcile and auto-suppress leave it alone, and its chip gets a solid inset box-shadow border and a "Suppression locked" tooltip so a reviewer can tell a pinned decision from a suggestion; in the Script a locked word, muted or audible, shows a small lock in its top corner with the same tooltip and the screen reader note "suppression locked"; the word inspector repeats that explanation as real text next to Suppressed, so keyboard and touch users who cannot see or trigger the chip's hover tooltip still learn why the word is pinned; a "Return to automatic" button sits next to that explanation and clears the lock only — `suppressed` is unchanged until the next reconcile pass recomputes it (toggling Suppress again re-locks it at the new value instead) | `transcripts.per_track[].words[]` (+ `word_aligner` when forced alignment re-timed them, `alignment_score` per word) | Script, word inspector |
| **Ignored** | A word (or run of words) struck through and muted at render, with no cut, pending edit or `EditDecision`; a non-destructive alternative to cut for review passes; restore un-mutes it. Distinct from suppress (text-only, drops the word from the combined transcript). Set via document command `SetTranscriptWordsIgnored` (an Editor link may run it), which sends a `TRANSCRIPT_AUDIO` Applied snapshot so the stem re-renders | `transcripts.per_track[].words[].ignored` | Text (Action bar Mute row on a selected Script range) |
| **Edited transcript** | A transcript whose words a person or agent corrected, suppressed, ignored or verified through an edit tool (automated passes do not count); re-transcribing it is protected (Studio Re-transcribe names edited tracks and asks first) | `transcripts.per_track[].user_edited`, `audio_sha256`, `audio_size`, `audio_mtime_ns` | Script, Re-transcribe |
| **Combined transcript** | Utterance stream for search/NL | `transcripts.combined` | Search / agent; export captions |
| **Transcription vocabulary** | Names and terms used for Whisper; Re-transcribe (forces ASR; normal runs reuse transcripts) when any transcript was produced with a different saved revision | `setup.context.vocabulary_revision` + `transcripts.per_track[].vocabulary_revision` | Pipeline vocabulary editor |
| **FX chain** | Per-track cleanup/EQ/etc. | `mix.processing_chains` | Track FX, audition FX vs Raw |
| **Envelope** | Volume automation over time | `mix.automation_envelopes` | Volume envelope on the lane, Inspector point fields |
| **Volume (fader)** | A track's saved level, on top of the staging gain Balance sets | `timeline.tracks[].fader_db` (+ `gain_db`) | Track sheet Level field and the Mix sheet fader; the track details show the sum |
| **Balance status** | Whether the last dialogue loudness measurement still matches the media revision, ordered FX chain, and kept speech spans; status is not measured before the first successful balance run, current while those inputs match, and stale when they change. The displayed LUFS is the measured level, and “includes pauses” indicates the measurement fell back from speech gating | `timeline.tracks[].balance_basis` + derived render status | Track sheet, in the note under Level |
| **Mute / solo** | M removes a track from the saved mix (host and Editors); Shift+S, and a guest's M, change only what you hear. Tracks your solo silences go grey like a muted track (row, lane, clips and waveform), dashed rather than solid. The Script dims a muted track's turns and says "(muted)" by the speaker, for a saved or listen-only mute; a track only your solo silences is not marked there. While any track is soloed, a **Solo on · Clear solo** button shows and clears every solo in one press | `timeline.tracks[].muted`; solo and listen-only mute are per-listener | Track headers, lanes, inspector, Mix sheet (solid = saved, dashed = only you); Solo on above the track headers, in the phone status row and in the Mix sheet |
| **Comment** | Time-anchored review note (+ replies, action items) | `review.comments[]` | Listen, Comments, Review queue, Record room Comments |
| **Review version** | Frozen mix for guests | `review.versions[]` | Share |
| **Paused updates** | The host holds back new edits from a review link. Until the host resumes, the link offers no edits or suggestions, an Editor's Deliver is closed, and each place says "The host has paused updates. You can still play and comment." | `sharing_paused` on the link | Share (host), review link (guest) |
| **Chapter / social clip** | Markers / short-form candidates | chapters / `social` | Marker lane (always on), Mix/marker CRUD; **Menu › Markers → Add chapter at playhead** (`edit.addChapter`, host only) adds one at the playhead; a selected chapter or clip opens in the Inspector sheet with its Title, Time or Start and End. One chapter per printed second ("Intro already starts at 0:12"); a blank or invisible-only title is refused ("A chapter needs a title"), and edge whitespace and invisible format/control characters are trimmed. A cut or replace that squeezes two chapters into one second keeps the later one, even in a second two chapters already shared (History Undo brings the other back; Restore does too for a cut), and a segment insert or kit that lands in a held second says so ("Ad break gets no chapter. Intro already starts at 0:12") |
| **Podcast listing** | How the episode looks in a podcast app and what its RSS feed says: facts that say where they came from (auto, pinned by a person or an agent, or missing with the step that fixes it), show notes, findings per platform. It is read, edited and written from the CLI, MCP and `/api/feed`, and Deliver already shows it (host and Editor); the spec moves it to the Show notes and feed bench. A **show** holds what every episode shares (title, hosts, hosting address, episode numbers) in its own file | `feed` pins + computed on read; shows in `shows/<id>.yaml` | `podcast feed show`, `podcast feed write`, `feed_read`, `feed_write`, `GET /api/feed` ([podcast-feed.md](../../docs/podcast-feed.md)) |
| **Proposed show notes and clip copy** | Transcript-grounded show-note bullets (with clickable timeline timestamps and automatic **Link callout** detection) and copy (title + short post) for approved clips. Every proposal stays pending until the host accepts it, flags unsupported names, numbers or claims before acceptance, feeds the Podcast listing's Highlights and Links mentioned without overwriting pinned notes, and offers **Copy post** on accepted clip copy | `artifacts/deliver/grounded_copy.json` | Deliver › Show notes and feed (host only), `GET /api/feed/grounded-copy`, `POST /api/feed/grounded-copy/decide`, `podcast feed copy`, `list`/`propose`/`decide_grounded_copy_tool` |
| **Correction report** | Detailed results of one saved transcript correction, read only and loaded on request | Versioned correction report linked to its History step | History panel (host) |
| **History snapshot** | Undoable full editable state. The History panel names each step in plain words ("Muted track Reference", "Set Host level to −3.5 dB", "Started the episode"), says how long ago it happened (the full time on hover), marks steps the head moved back past **Undone** and the current one **You are here**; the Undo button's tooltip names the step it takes back | `history/` + project cursor | History panel (host) |
| **Artifact / premix** | Rendered audio for listen | `artifacts/`, `render` | Player hear menu, Review |
| **Export** | Deliverables + unmastered export | `export/`, `export/bounces/` | Ship: Pipeline / `Mod+E` in Deliver. Lightweight stems/range: the Export action in Edit (`Mod+E` with a range selected); its files are listed in Deliver under Exports of a selection |
| **Share token** | Guest access + capabilities | relay / review routes (pass-through; audio/media may transit, not stored on the relay; when object storage is configured it stores mix/proxy, and holds recording uploads only until the host has saved them) | ShareCut Studio guest |
| **Role chip** | Names the guest role ("Viewer: can listen", "Commenter: can comment", "Editor: can edit") | share bootstrap `guest_mode` | Header of the guest / phone shell; none on a saved copy, which does not know the link's role |
| **Home Screen card** | Points an iPhone or iPad Safari tab to Add to Home Screen, the phone's full-screen path; a 96 px card at the top of Home's Recent list from the second visit, never inside a project | browser storage `sharecut.homeVisits` (visit count), `sharecut.homeScreenHintDismissed` | Top of Recent on Home |
| **Proxy media** | Guest listen chunks (MP3) | `timeline.tracks[].proxy` + CDN/local URLs | Guest transport |
| **Offline edit queue** | Host or guest commands waiting for reconnect | browser storage `host-queue:{projectPath}` / `queue:{token}` | Host pending count → Needs attention; conflicts → Needs attention; each replay keeps its command id and sequence, and a different edit reusing a sequence comes back as a conflict in Needs attention; overlapping replay triggers (reconnect, `online`) join one running replay instead of sending twice; a replay of an edit the server saved just before it stopped is recognized as applied, never applied twice |
| **Needs attention** | Host pending edits and host/guest conflict list | admitted browser queue `host-queue:{projectPath}` and conflicts `host-conflicts:{projectPath}` / `conflicts:{token}` | A "Needs attention" group (`role="group"`) at the top of the Review queue under the All and Checks filters, for the host and a share guest: "N edits waiting to send" with Send now (host), one Check row per conflict with Inspect History when the outcome may have applied (host), Dismiss all and, when saved edits cannot be read or a dismissal fails, a Retry row; count changes speak once through the shell status region on every stage (not assertive `role="alert"`); retains verified values when saved edits cannot be read, and withholds Dismiss all during reads or dismissal and after a read or dismissal fails; a refused transcript-refine approval offers the host Cut anyway in its row (then a "Waiver recorded" status that takes focus), guests see the explanation only; the save popover's Open Needs attention opens Review and focuses the group (on a phone it also opens the queue sheet, whose button reads "N of M · Needs attention") |
| **Save state** | Whether the host's last change is in the project, shown as a small status light, with no words while Saved or Saving, "N waiting to send" for a host in Waiting and "Save failed" for Failed (both trimmed to the glyph where the header trims the save words, and Failed also below 26 rem, except on a host phone header wider than 20 rem), and "Saved copy · N waiting" for a guest on a saved copy (a cloud and the count on a phone): a check for Saved, a ring for Saving, a cloud with a slash for Not saved yet, N waiting to send, and an octagon for a refused edit or an unknown outcome. Needs attention explains why a command was refused and whether to edit and resubmit, retry the same command, or inspect History. A refused edit and an unknown Undo or Redo never appear as Saved. Derived from sends in flight, the offline queue, and command outcomes; share guests see the same light, and see the Needs attention recovery message. The light adds no row to a host header up to 300% text while its Waiting count is under 100 (a guest header at large text can give it its own row), is at least 1.5 rem with a fine pointer and at least 44 px at every text size on a phone and on any coarse pointer, and is a button that opens a popover saying the state in words (a Viewer or Commenter has no light while saved). The popover offers Retry only where it retries (a host whose last send has an unknown outcome that a retry of the same command settles sends the kept edit again in place, shows Saving for a moment and stays on the stage; an unreadable queue is read again), otherwise Open Needs attention, and, for the host, Download a copy of the project file as last saved; the Needs attention group in the Review queue holds the actions | in-flight sends + browser queue `host-queue:{projectPath}` + outcomes `host-conflicts:{projectPath}` | App header, every stage and size |
| **Still sending** | Approve or Reject that stayed in the offline queue instead of being applied | admitted browser queue `host-queue:{projectPath}` / `queue:{token}` | Status under the button (Cut all announces it instead); clears when the admitted queue is empty (sent, or refused into Needs attention); unreadable saved edits keep the status visible |
| **Refusal message** | What the host sees when the server refuses a request: the message written for the host, with what to do next, never a path, environment variable or stack text. The same message and its code reach the toast, the Needs attention row, the CLI and MCP results | server `X-Sharecut-Error-Code` header and message, read once by the web client | Toast and Needs attention row |
| **Undo waits for the save** | An Undo or Redo pressed while this tab's own edit, send or offline drain is still running | `commands/undoWait.ts` queued move (action, step meant, `waiting` / `fired` / `dropped`) | Toast note, header button description and status line say "Undo ready after save" while it would wait and "Undo runs after save" once pressed; a toast press that a later edit overtook says "Can't undo: the project changed since. Nothing was undone." in place of that toast |
| **Undone toast** | A toast whose change was undone with Ctrl+Z or from History reads "Undone: <short message>" (a bare "Undone." when the message is long or has several parts) and returns to its text on Redo, offers only Dismiss, and a half-undone merged toast goes away | `project.history.head_id` placed before the toast's entry in `project.history.entries` (`utils/entryUndone.ts`) | Feedback toast text and one status-line announcement |
| **Likely laugh** | A Tighten hit whose sound rises and falls like a laugh. A hint, not a verdict: suggested action Lower when another speaker talks over it, otherwise Leave | `edit_decisions[].reason` `filler:acoustic:likely_laugh` | Review row label, inspector subtitle, `propose_edits` summary |
| **Possible missed word** | A Tighten hit that the project's speech recogniser, hearing that sound alone, writes down as a word the transcript missed. A hint, not a verdict: suggested action Leave, so Apply suggested actions keeps the audio (#1434) | `edit_decisions[].reason` `filler:acoustic:possible_word` | Pending-edit inspector subtitle, timeline overlay title, `propose_edits` summary |
| **Presence** | Connected viewers/agents | session `clients[]` (server-stamped `access` kind host, guest or agent plus the link role, and `seat`; the link role is withheld from Viewer and Commenter receivers) | Header avatar stack, remote playheads, pointers over supported controls and the lanes, phone avatar sheet |
| **Remote MCP URL** | Agent entry for a share | share row `mcp_url` → `{base}/mcp/{token}/mcp` | External MCP clients only |
| **Record link** | Studio join URL (shipped) | `/rec/{token}` + share `kind` | Record lobby / room; full-quality recording + mix-minus + landing shipped |
| **Recovery link** | Scoped post-session upload URL bound to one recorded participant so they can finish sending unsent audio after a room ends without joining a live room, opening the upload-only **Recordings to send** page (or the relay cold-start offline OPFS shell while Studio is offline) with lossless local export. While Studio is offline, each of several available audio files has a Save button identifying its take, segment, size, file modified time and file number; each press saves one selected WAV with the number in the download name. The offline page cannot tell which local recording belongs to the current link, and modified times can match. The offline shell also offers copies of unsent video, which it cannot send. When the host holds every file but a take still lacks audio, the page reads **Part of your recording is missing** with one sentence per short take, counted from when the guest consented to that take, never Saved to project | `/rec/{token}` with `kind="record"`, `role="recovery"`, capability `recover`, and `participant_id` | Post-session upload recovery |
| **Full-quality recording** | Each recorded participant's lossless WAV, captured on their own device and saved to the project during the session. Status per participant and segment: "Saving to project…", then "Saved to project". "Keeper" is the code and schema name only | guest OPFS / host `raw/` after the file ACK (a "keeper" in code) | Record session; timeline clips after landing; landing verifies each recording before taking the project lock, so edits stay responsive while a large take lands |
| **Mix-minus** | Monitor plays remotes only (shipped) | Web Audio speaker bus + WebRTC mesh | Record lobby / live room |
| **Consent gate** | Per-person step before any full-quality recording audio is written (shipped) | `record_snapshot` in `sync.db` | Record lobby |
| **Take** | One Start→Stop; lands sequentially | `takes[]` in record snapshot | Record room; timeline after landing |
| **Pause** | Host stops the recording clock; monitor stays live; paused time collapses | `pauses[]` in record snapshot | Record room (PAUSED) |
| **Producer** | Joins to listen and comment; not recorded | record role `producer`; the listener row of the roster | Record room roster |
| **Live marker (comment)** | Comment added during recording (C on the host, M for a guest → `body` `"Marker"`); not a chapter marker | session sync until landing → `review.comments[]` | Record room; then Listen / Comments; stored with its record command in one step, so a failed marker never half-applies |
| **Support reference** | Short `R-XXXX-XXXX` receipt shown in Help after a capable relay accepts a diagnostics report (`Report received. Waiting to publish.`), copied with **Copy reference** and retained across published, uncertain, and failed outcomes | relay `reports` + `idempotency_keys`; host `diagnostics_submissions.json` and `diagnostics_outbox/outbox.json` | Help → Report a problem, Help → Reports |
| **Saved reports (Reports)** | Explicitly opted-in offline diagnostics reports stored privately on this computer for up to 7 days (**Send when online**) and recent accepted receipts (up to 30 days), with distinct status labels, cancellation, download fallback, and copy actions | host `PODCAST_CONFIG_DIR/diagnostics_outbox/` (`outbox.json`, `payloads/`) | Help → Reports |
| **Segment** | One continuous stretch of a full-quality recording; leave/rejoin/pause → one clip each (two or more if a pause the device missed falls inside it) | `segments[]` per participant per take | Timeline clips after landing |
| **Guest video segment** | A piece of a recorded guest's video that the host accepts from a join link with video (the guest page sends them; recovery links cannot) | `/api/rec/{token}/video/segments`, `record_video_segments` in `sync.db` | **Camera video** on the ended session's card, as lengths |
| **Headphones (record room)** | The Join and Device sheet row for a recorded guest. On a laptop or tablet the toggle "I'm wearing headphones" must be on to join. On a phone (a touch device whose screen is under 600 px on its short side, a small tablet included) the guest answers "I'm wearing headphones" or "I'm not wearing headphones" and either lets them join; not wearing shows a warning about echo and bleed |
| **Link out of date (record room)** | A guest whose link carries keys for another copy of a room whose live media is end-to-end encrypted (every room, through the media server or browser to browser): they can record but can't hear the room. The host's Alert slot names them and their tile carries a broken-link glyph; the host copies their link from Invite again and sends it. Only the host sees it |
| **Can't hear the room (record room)** | A guest or producer whose page can't hear a room whose live media is end-to-end encrypted, because its browser can't encrypt or its link has no keys ("incomplete"). Their own join sheet says so before Join, and they can still record; the host's Alert slot names them and their tile carries a glyph, so the host can ask them to switch browser or send the link again. Only the host sees the names |
| **Not wearing headphones** | The crossed-out headphones glyph on a recorded guest's tile after they said so. The host, producers and the guest see it; other guests do not |

---

## Workspace layout

```text
my_episode/
├── episode.sharecut   ← source of truth (v2)
├── objects/               ← transcript words (keep with episode.sharecut)
├── raw/                   ← source audio (never overwritten by edits)
├── transcripts/           ← cache only (not authoritative)
├── history/
│   ├── index.json
│   └── snapshots/         ← full editable-state undo points
├── artifacts/             ← stems, premix, intermediates
└── export/                ← masters, MP3, SRT, MD
```

```mermaid
flowchart LR
  P[episode.sharecut] --> GUI[ShareCut Studio]
  P --> CLI[CLI / MCP agents]
  P --> H[history snapshots]
  raw[raw/] --> ART[artifacts/]
  P --> ART
  ART --> EXP[export/]
```

---

## Top-level project sections (cheat sheet)

| Section | Purpose in plain language |
|---------|---------------------------|
| `meta` | Name, workspace path, schema |
| `sources` | Raw files + alignment offsets |
| `timeline` | Tracks, clips, duration |
| `editorial` | Pending decisions + applied edit log (+ chapters as applicable) |
| `transcripts` | Per-track words + combined |
| `mix` | FX chains + envelopes |
| `render` | Pipeline progress (headline + bar) + artifact paths |
| `social` | Social clip candidates |
| `feed` | Podcast listing: the show link, the episode's guid and first export time, and the values a person or agent pinned (nothing derived is stored) |
| `review` | Comments, action items, review mixes |
| `history` | Undo/redo index |

---

## Display field schemas (common rows)

### Transport / playhead

| UI label | Typical field | Clock |
|----------|---------------|-------|
| Now | session playhead | Timeline |
| Duration | `timeline.duration_sec` (or derived) | Timeline |
| Audition | Full mix / Edited stems / Original client mode | — |

### Comment row

| UI label | Field |
|----------|-------|
| Time | `timeline_start` (± `timeline_end`) |
| Body | comment text |
| Tracks | optional `track_ids` |
| Thread | `replies[]` |
| Todos | `action_items[]` |
| Version | optional `review_version_id` |

### Pending edit row

| UI label | Field |
|----------|-------|
| Range | decision `start`/`end` (source) → shown mapped on timeline, as `m:ss.mmm` |
| Reason | agent/tool reason string, shown once in words (for example "Suggested by guest"; codes in `edits/edit_reasons.py`, each with a label) |
| Join fade | `crossfade_ms` (applied as fade lengths on approve) |
| Clip join | `SetClipJoin`: mode (`fade` / `crossfade` / `cut`) plus both edge fades in one undo step; a crossfade needs fades to overlap |
| Track | track id |
| Actions | Cut / Keep on the Action bar (Leave / Reject for a suggestion to leave alone; Approve / Reject on the timeline card and for an exact range) · Start and End Scrub fields |

### Transcript word chip

| UI label | Field |
|----------|-------|
| Text | `text` |
| Confidence | `confidence` |
| Suppressed | suppress flag (bleed / inaudible) |
| Times | `start`/`end` source sec |

### Clip geometry

| UI label | Field |
|----------|-------|
| When on mix | `timeline_start` … `timeline_end` |
| From raw | `source_start` … `source_end` |
| Fades | `fade_in_ms` / `fade_out_ms`, with `fade_in_curve` / `fade_out_curve` (Linear, Equal power, S; picked in the Inspector), drawn as ramps over the waveform; handles at the clip's top corners; a fade you set is bounded only by its clip, so a 400 ms dialogue fade stays 400 ms; both fades fit in the clip without overlapping (the clip inspector says when it clamped an entry); a click under 3 px on a handle only selects |
| Longest automatic join fade | `timeline.join_fade_max_ms`, 0 to 200 ms (null = the app default, 40 ms): a limit, not an applied length: ShareCut picks each join's fade up to this long (Fade joins, Smooth all joins, the joins made when approving cuts; the pad and pause fades made on approval keep their own bounds), so joins can come out shorter. To give joins an exact length use `fade-joins --fade-ms` or Smooth all joins with a length (also held to the limit). It never shortens a fade that is already longer and never limits a fade you set yourself. Set it in the Settings sheet (**Longest automatic join fade**, inside a project), with `set_join_fade_limit_tool` or with `podcast episode set-join-fade-limit` |
| Join | `join_in_mode` (a Seam diamond on the lane's top edge at each seam: filled for a cut, hollow for a split; click selects the Seam and opens the Seam action bar and sheet, drag rolls it; a blending crossfade draws a connected endpoint grip in a reserved timeline row) |

---

## Mutation model (for UX copy)

Users don’t need tool IDs. They need this story:

1. **Select** something (clip, cut, word, envelope point).
2. **Inspect** — typed modifier with audition footer.
3. **Commit** — same services agents use → history snapshot.
4. **Possibly re-render** — stems/premix may show “stale” until refresh. If an undo or redo is saved but its preview render fails, the app reports a conflict that says to re-render the preview, not to repeat the move.

An editable envelope drag focuses its point without scrolling and selects it at
its start. Escape, a cancelled pointer or the window losing focus ends the drag
and restores the point; the selection stays and nothing saves. Only the owning
pointer can complete the drag, which locks to time or level once it passes a
few pixels and saves one undo step on release. A completed save remains in flight
until it settles, and History Undo restores the saved edit. Arrow keys on a
focused point nudge it (10 ms or 0.5 dB, larger with Shift) and save once when the
key is released; Delete or Backspace removes the selected point. A click on the
line, or **Add volume point**, adds a point; on an empty envelope it writes the
start and end anchors with it. A point's accessible name is "Envelope point N"
(N counts in time order) and its value text gives the level and time.

Show the volume envelope and select a point (from the lane or the create menu's
**Add volume point**), then **Inspect** opens its **Time** and **Level** fields
(a time past the end of the timeline, or a level above 1.50, is refused: the field keeps what was typed and shows its range).
Each change and **Remove point** is one undo step; removing the last point
restores unity automation.
Volume envelopes start hidden and use one shared visibility setting across all
tracks. Show the layer before adding or editing points. A first point starts at
the empty curve's unity level and adds endpoint anchors at the curve's prior
value; lowering that point later leaves the anchors unchanged and creates a dip.
If the point is at either endpoint, its own ID serves as that anchor.
Points keep their IDs when time sorting changes. If the envelope changes under an
open point, saving is refused, the sheet shows an alert and **Reload points**
dismisses it once the current list has loaded. The host and Editor review links can edit envelopes;
Commenter and Viewer links can view them but cannot edit.

If the words a transcript correction, Suppress, or Ignore targets change (another tab, a
guest, or an agent) before it lands, an edit that carries the text it expected is refused
as a conflict instead of changing a different word. ShareCut Studio's inline word
editor always sends that text. The word Inspector's Suppress and the Action bar's Ignore
send the word or range's currently displayed text, or no guard when that text can't be
confirmed. When that happens, the Action bar's Ignore/Restore says "text not verified" in its status message.

A refusal from the inline editor or the word Inspector shows under the editor. A refusal from the Action bar's
Ignore/Restore is announced as a status message instead, since it has no editor
open. Either way it is also listed in **Needs attention**. A later successful correction of the same word, including one sent from the offline queue after reconnecting, clears it from **Needs attention**.
The word Inspector keeps what was typed and re-checks the
current text on its own, so trying Apply again is enough (if it could not load the current
text yet, it says to re-read instead); with the inline word editor,
reopen the word and try again, and after an Ignore/Restore refusal,
re-read the selection and try again. Undoing your own correction does not count as a conflict.

```mermaid
sequenceDiagram
  participant U as User / Guest
  participant UI as ShareCut Studio
  participant S as Services
  participant P as episode.sharecut
  U->>UI: Select + Approve / edit
  UI->>S: Document command
  S->>P: mutate + history snapshot
  P-->>UI: reload / WS fanout
  UI-->>U: Updated lanes + inspector
```

---

## Naming watchlist (UX may rename in UI)

| Current UI / code-ish name | Risk | Alternatives to test |
|----------------------------|------|----------------------|
| Impact | Unclear vs “Pending cuts” | Pending, Suggestions, Cut queue |
| Applied / edit log | Jargon | Cut history, Why cut |
| Premix | Engineer term | Mix preview, Session mix |
| Suppress (word) | Sounds punitive | Hide bleed, Mute word |
| Reconcile | Invisible to guests | Transcript out of date |
| Proxy media | Engineer term | Quick listen / Stream preview |
| Needs attention | OK if body stays plain | Avoid raw command.type strings in copy |
| Presence | OK if avatars + names are visible | Avoid “roster” / client_id in copy |
| Pass 1–2 | Eng-only | Approve fades / apply cuts / move clips |

Do **not** rename MCP tool IDs lightly; UI labels can diverge.

---

## Files UX should usually ignore

- `schemas/episode.project.schema.json` — validation for engineers  
- `transcripts/` ASR and prosody caches — project JSON wins  
- Internal sqlite session logs — sync plumbing. One user-visible edge: if another ShareCut process holds the project for over 30 s, an edit is refused with a "project is busy, try again" message (HTTP 503 with `X-Sharecut-Error-Code: project_busy` / a WS `project_busy` error) and can be retried unchanged. An agent working from another process (stdio MCP, CLI) shows up in open tabs within about a second.  
- Rate limits — the host and relay return HTTP 429 with a `Retry-After` header when a request exceeds its budget. Host sign-in applies budgets to password, magic-link and passkey requests, as well as agent credential requests. The response body names the bucket and the seconds to wait (`retry_after_sec`).
- Python package layout — unless designing CLI flows  

Link out when a designer needs depth; keep **Partner terms** as the default handout.

**Wordbar:** the host's source-clock word timing editor. Its handles and numeric fields adjust a stored word's start and end, or a word run's outer start and end (its inner words keep their bounds), against the original recording waveform. Drag release or Apply creates one undoable change; raw preview has its own local playhead.


Audio tools are the bundled FFmpeg and FFprobe pair. Desktop setup checks their readiness and downloads speech models separately. Source installs supply a supported matching FFmpeg 9 pair. Home's Setup card and the Models sheet share the same missing and compatible-version copy. For missing tools in a browser, source install, or on an iPhone, both show "Audio tools are missing." and "Reinstall ShareCut Studio to restore them." (with the setup guide link in a browser or source install, and no link on an iPhone). For a known version problem in a browser, source install, or on an iPhone, both say "Audio tools need a compatible version." and name the installed and required versions ("This computer has …" in a browser or source install with the setup guide link; "This app build has …" on an iPhone with no guide link) or explain that FFmpeg and FFprobe do not match. When the device reports audio processing as unsupported, Studio says "ShareCut can't process audio on this device yet." and offers no install or retry. When the packaged desktop app's own pair is missing, both show "ShareCut's audio tools are missing." and explain how to replace the app without affecting episodes, with no guide link.

## Restore an applied edit

The Applied edit inspector offers Restore when the server reports the record as ready to restore (an ordinary source mute today) and the viewer has edit access. A cut cannot restore its removed recording from numeric seam clocks. The inspector explains whole-action History Undo and offers Open History. That control opens the History tab without changing the project.

History Undo also undoes the other edits in the same action. You may need to undo later actions first. The existing History control checks that the selected history head is still current before restoring its editable snapshot.

An explicit interactive approval or manual cut gesture can intentionally cut audible speech. An agent's edit applies at once, credited and undoable; the host can turn on review per project, and then it waits. Agent and pipeline application reassess acoustics and may hold; all paths validate current placement and source integrity.

## Clip placement and panel size

**Move clip** opens a local preview in the Clip inspector. **Target track** is the
anchor's destination lane. **Timeline start (seconds)** is its destination on the
episode clock, distinct from source trim bounds. **Apply move** saves the time
and lane changes together. **Cancel** discards them. **Shorter**, **Taller**, and
**Reset panel size** change only this browser's editor-panel preference.
Size steps start at the visible panel height and stop at the available bounds.
A temporary banner or root-text change preserves the saved preference. The next
size request can clamp by more than 1 rem if that preference exceeds the fresh
bounds.

## Automatic reduction and occurrence Restore

**Automatic reduction** shows the reductions affecting one occurrence of a
recording. A region can be listed even when its plan or rendered audio is stale;
those are separate facts. **Restore original audio** saves a host choice to
bypass the selected automatic reduction in this occurrence. Ordinary mutes,
ignored words and other occurrences keep their own choices.

**Refresh regions** checks the current occurrence and clears the previous region
selection. **Undo Restore** reverses the acknowledged Restore action only while
its exact History head is current. Replacing recording bytes deactivates the old
saved choice until the host inspects and chooses the new recording explicitly.

## Jobs

A **job** is one long-running operation Studio reports on: a pipeline run, a
render preview, an agent activity or a model download. They share one job
record and one progress stream in `services/jobs`; what a person sees (status,
steps, elapsed time) is unchanged.

## Diagnostics reports

**Copy issue link** copies the public GitHub issue address after a diagnostics
report is published. **Open published issue** opens the same address.
