# Recording session (design)

Status: **links + lobby/consent + local keepers + mix-minus + chunk upload +
timeline landing + live comments + host live-room reconnect + room-tone beds shipped**. Owner row: [Beta plan § Journeys](../docs/beta-plan.md#journeys).
Audio-first MVP; beta still requires a **host laptop online**. Mint `/rec/`
URLs with `podcast review share --kind record` (or the Invite sheet / MCP
`create_record_room_tool`). `build.capture`, `build.monitor`, and `build.upload`
are on. After file ACK, keepers copy into `raw/` whole and land as clips, one per
segment unless a pause falls inside it (see [Clock and landing](#clock-and-landing-on-the-timeline)).
Optional one-minute room-tone beds land at `raw/room-tone/{session}/{participant}-{sha12}.wav`
(`sha12` is the first 12 hex digits of the bed's SHA-256, so a retake never overwrites the file
a bed already landed at; the earlier `raw/room-tone/{session}/{participant}.wav` and the older
`raw/room-tone/{participant}.wav` paths still resolve for projects that used them).

**Terminology.** In ShareCut Studio copy a participant's *keeper* is their
**full-quality recording**: the lossless WAV captured on their own device and
saved to the project during the session. Its status reads **Saving to
project…**, then **Saved to project**, per participant and per segment (a
segment is saved once the host holds the verified file, the file ACK; landing it
on the timeline follows on its own right after the file ACK; a failed land shows
**Retry** on that take's row in the Takes tray). "Keeper" stays in code, schema,
API paths, the wire `kind`, and this document's engineering sections. It never
appears in UI copy, notifications, errors, MCP tool descriptions or user docs
([Terminology](communication-philosophy.md#terminology)).

## Scope and non-goals

MVP is **audio**. Later work is on the ROADMAP — do not start it without a
leftover plan. [Follow-up](../ROADMAP.md#after-the-beta): producer push-to-talk
(`talk`), producer `control`, room text chat, Tauri native mic (cpal), host
admit, restricted record shares. [Beta recording](../docs/beta-plan.md#journeys)
remaining: video phase 2,
mic/camera grant UX, external import. Mix-minus (MM1–MM9, including the
producer bus) shipped in `feat/recording-monitor-mixminus`. Timeline landing
(clips at `join_offset_ms`, 2 s take gap, skip `ingest suggest`)
shipped in `feat/recording-landing`. Live comments shipped in
`feat/recording-producer-live-comments`. Room-tone beds shipped in
`feat/record-room-tone-bed`.

Non-goals: an SFU of our own, cloud lossy backup on the relay, video MVP, external
Riverside/Zencastr/Zoom importers (those stay a parallel ROADMAP track and must
not mint `record` URLs).

## Prior art

Category SOTA is **Riverside / Zencastr / SquadCast / Descript Rooms**, not Zoom:

- Live conversation over **WebRTC** (lossy; the page asks for no echo cancellation, so headphones matter).
- Keeper stems recorded **locally per participant** as uncompressed **PCM/WAV**
  (Riverside: 16-bit linear PCM, 44.1/48 kHz), independent of the network.
- **Segment upload** during the session: each keeper segment uploads in chunks
  as soon as it closes (pause, resume, rejoin, Stop), plus a local backup if
  host/cloud disappears. Nothing streams from a segment while it is still open.
- After stop: **upload status until confirmed**, then tracks on one timeline;
  late joiners **padded at the start**.
- Join link is a **studio/room**, not a review/listen link.
- Join sheet: **name, microphone (Allow microphone, input chip and menu, level),
  storage check and headphones** before a guest joins; the host starts the
  optional one-minute room tone from the room.
- While recording: a persistent **status pill** (`m:ss · Take N`) in the room header and on the host Record stage, plus a start notification. PAUSED, saving and local capture failure remain distinct text states and alerts.
- **Live timestamped comments** are table stakes: Riverside markers (`M` key →
  dots on the editor timeline), Zencastr Footnotes (host-only), Descript Rooms
  Editor Comments (host/co-host/producer; guests see markers and their own
  comments, and other people's comments only if the host allows it; land in the
  project).
- **Non-recorded producer** is the premium tier at all three: Descript Control
  Room (hears all, silent unless push-to-talk, can start/stop, leaves comments;
  listed under "Not recorded"), Riverside Producer (heard by others, manages
  lobby/levels, cannot start/stop; Business plan), Riverside Audience (chat
  only). Roles are fixed once recording starts (Descript).

Naive `MediaRecorder` → WebM/Opus as the keeper is **not** what those users
download; it is at most a lossy backup. Keepers must target WAV/PCM.

**Honest gaps vs expectation:**

- Riverside is always-on cloud. ShareCut beta needs the **host laptop online**.
  Mitigation: keep recording locally + resume chunked upload; guest copy
  "{Host} dropped. You're still recording on this device." when the host leaves
  while the guest is connected and a take is live, paused or reconnecting, and "Lost connection to the room. You're still
  recording on this device." when the guest's own page loses its connection while
  they are in the take. A guest whose page has seen the host gone for 60 seconds can leave the take.
- Video-first creators expect cameras on day one. **Audio-first MVP**; external
  import covers "recorded video elsewhere."
- No cloud lossy backup (relay stores nothing on disk; keeper chunks may transit
  while a share is active). Recovery = guest local files +
  rejoin on the same link.

## Vocabulary

| Term | Meaning |
|------|---------|
| **Record link** | Public URL `{base}/rec/{token}` for a record session (not `/r/{token}`). With online sharing off or not set up the URL only opens on the host's network, and the Invite sheet's Record room card says so beside the links. |
| **Room** | One `session_id` with a guest token and a producer token, both `{base}/rec/{token}`. |
| **Take** | One host Start → Stop. Lands sequentially on the timeline. |
| **Pause** | Host freezes the recording clock for everyone; monitor stays live; paused time collapses. |
| **Segment** | One continuous stretch of a participant's keeper; leave, reload, pause, mic loss, a second or more of missing sound and every 20 minutes start a new one. Each lands as one clip, or one per on-record stretch if a pause falls inside it. |
| **Recording clock** vs **wall offset** | `recording_ms = wall_ms − Σ(resume − pause)`. `join_offset_ms` is always recording-clock (worked out for the first PCM sample, however late the audio tap opens); host keeper capture keeps `participantId` across Stop so 0-segment takes send `SegmentReport` (`0`) and stopped incomplete takes show a stage `take-incomplete` alert. |
| **Participant** | Anyone in the room (guest, producer, or host-as-talent). |
| **Guest** | Recorded role: `join monitor comment`. |
| **Producer** | Listen + comment, not recorded. |
| **Recovery** | Scoped post-session upload role (`recover` only), bound to `(session_id, participant_id)` for resuming unsent consented audio without live room access. |
| **Host** | Owns the episode; starts/stops/pauses; is also a recorded participant. |
| **Live marker (comment)** | Same `TimelineComment` as review comments. `C` (host; a guest keeps `M`) posts `body` `"Marker"` — a live marker comment, **not** a `ChapterMarker` or a second type. Lands in `review.comments[]`. |
| **Full-quality recording** (code: *keeper*) | Local dry WAV per recorded participant. UI status per participant and segment: "Saving to project…", then "Saved to project". |
| **Monitor** | WebRTC send/receive graph (lossy; the page asks for no echo cancellation). |
| **Mix-minus** | Speaker bus plays remotes only; local capture never to destination. |
| **Sidetone** | 0 ms dry tap into headphones (gain-limited), never the WebRTC round-trip. The graph supports it; the room does not offer it. |
| **Chunk** | Upload unit of a closed keeper segment (30 s of PCM, the final part shorter). |
| **ACK** | Host ingest confirmation (sha256 + byte length per chunk, then per file). |
| **Join sheet** | The guest's first view over the shared room: name, microphone, storage check, headphones, then **Join and record** (a producer sees name and **Join to listen**). |
| **Consent** | Per-person blocking step before any encoder, keeper chunk, or room-tone PUT to the host. **Join and record** sends `Consent {accepted: true}`; **Not now** closes the sheet at once into the declined scrim and sends `accepted: false` as soon as the room has answered this page's Join, and again after each reconnect until the room shows it. Before the room has been reached it only shows the scrim. **Join recording** always drops a decline this page still holds. On the host Record stage, when a declined guest (or a guest who left before a take) frees their tile into an Invite slot, a non-blocking inline notice (`"{name} declined"` / `"{name} left"`) with **Dismiss** appears in `.stage-host-record-notices` (never in the Alert slot and never adding a tile) and clears on Dismiss, after 8 s of visible time on Record (pausing when hidden, hovered, or focused), or as soon as the person rejoins (`goneGuestNotices.ts`, `useGoneGuestNotices.ts`). |
| **Recovery window** | Saving resumes on the same `/rec/` link while the room's links are live and the saved lease holds (7 days). After that, or once the room ends or a later room opens, through a host-minted scoped recovery link (`role="recovery"`, 7 days by default). |

## Post-session upload recovery

When a guest has unsent local audio after a room ends, or after a newer room opens, the host can mint a scoped recovery link for that person and session (**Copy recovery link** on the ended session's card, or `POST /api/record/sessions/{session_id}/recovery-link`; `DELETE .../recovery-link/{participant_id}` revokes it). Minting again returns the same active link (an assistant asking after a person made it gets a new one).

- **Fail-closed scope.** A recovery link holds capability `recover` only (no `join`, `monitor` or `comment`) and is bound to one person in one session. It cannot open the room socket, send room commands or delete an upload, never counts as an open room, survives a room revoke, and is served through the relay like any `/rec/` link. Minting and uploading refuse an unknown, removed or producer participant, and one with no consented take.
- **Late landing is non-destructive.** A recovered file is placed where its session was, so later sessions or outro clips do not shift it. In a session that was not placed into a range (`end` or `start`), a file of a take that somebody already landed gets the edits made since: a shift of the whole session, the edit log's cuts (with their gaps and fades, and each cut's Restore brings its audio back too), a trimmed start, and time put in, like an intro or an ad (a start trimmed after an intro was put in stays whole for them). They are read from the clips and the edit log, nothing is measured. A passage that was copied, like a teaser, plays once for that person, at its own place. One that was cut and pasted elsewhere stays cut for them. When a longer passage was moved, or the people of the session no longer play together, the file lands where it was recorded. A take nobody has landed yet lands whole, as much later or earlier as the edits before it moved its place, and its live comments with it. Discarding a take leaves the other takes and their edits as they are. In a session at the end of the episode, what comes after the take moves up by the time it still took, unless other audio, like music, plays in that range. Then the time stays. Restore no longer offers the audio of the discarded take.
- **Partial material.** An exact duplicate upload changes nothing. If part of the take is already on the timeline, or its staged suggestion was accepted or skipped, the recovered file is received but not placed, and the host chooses **Add alongside** (`conflict_mode="add"`) or **Replace** (`conflict_mode="replace"`, one undo step) with `POST /api/record/sessions/{session_id}/land`.
- **The recovery page** (`/rec/<recovery-token>`) sends audio only. It never opens the room, asks for the microphone or shows the Join sheet. It shows persistent **Recordings to send** progress (`Waiting for connection`, `Sending • X of Y MB`, `Verifying`, `Saved to project` or `Audio saved to project`, `Waiting for host to come online`), Pause/Resume from the confirmed parts, a note to keep the tab open, **Save a local copy**, and honest wrong-browser and unreadable-storage states; it never claims a recording was deleted. Local WAVs stay until the host holds and has landed matching bytes. Phase changes are announced politely, never byte counts. The page also lists [copies of unsent video](#saving-a-copy-of-unsent-video) and, once a piece has been listed, says "This page sends audio only. It doesn't send your video." It says the tab can close only after a clean read finds no unsent video, and not at all once a piece has been listed: that lasts until a reload, even if a later read finds none. When the audio storage can't be read, the host doesn't already hold every file and a video piece has been listed, it reads "Couldn't check this device for unsent audio" and does not send the guest to another browser. When the host holds every file but a take still lacks audio, the page never reads Saved to project: it reads **Part of your recording is missing**, with one sentence per short take ("Part of take {n} is missing: {kept} of {length} is saved." or, for files that hold only a header, "Take {n} wasn't recorded on this device.", or "Take {n}'s audio wasn't recorded on this device." until a clean read finds no unsent video, and until a reload once a video piece has been listed) and "Let the host know.", then "You can close this tab." only after that clean read with no piece listed before it. Time outside the guest’s accepted recording window is excluded from missing-audio checks. A guest can decline before joining. Once joined, the guest leaves to end participation. The server still checks rejected or stale consent records from older clients.
- **Leaving with audio unsent.** When a guest clicks Leave after Stop while finalized audio on this device has not been acknowledged, a dialog says "Part of your recording is still on this device. The host doesn’t have it yet." with **Finish sending** and **Leave and finish later**. It offers **Save a local copy** for confirmed audio, or **Download available audio** when other audio is still waiting for room confirmation.
- **Ended live-room links** that still find local audio keep it and show **Recordings to send**. A page that reached the room says to ask the host for a fresh recovery link in the same browser and device, or save a local copy. The dead-link cover of a fresh load, where this browser has no record of a removal, leads with saving a local copy and sending it to the host, then the recovery link; when the link reaches Studio it also offers copies of unsent video, which a recovery link cannot send. A browser that heard the host removed them gets neither the recovery-link step nor that notice ([Removed guests](#removed-guests-6521)). Through Studio's online sharing an ended link shows the relay's offline page instead (next item).
- **Cold start while Studio is offline.** The relay's offline page checks local browser storage and shows **Waiting for host to come online**. The page offers a separate download for each [confirmed audio file](#decision-local-copies-contain-only-confirmed-audio). With more than one, each button names the file, take and segment numbers, size and modified time. The page cannot tell which local recording belongs to the current link and modified times can match. It lists audio waiting for room confirmation separately. The page also lists copies of unsent video and says it cannot send video. An open tab reloads into the recovery page when Studio returns, but holds the reload for a minute after the latest video copy is saved or shared so the download can finish, and offers **Reload page** meanwhile.
- **Guest inbox (dormant).** Sending to temporary storage from a recovery page, and the matching Record stage rows, are built but no shipped build offers them ([guest-inbox.md § Recovery page](guest-inbox.md#recovery-page), [§ What the host sees](guest-inbox.md#what-the-host-sees)).
- **End room with audio still missing** names a disconnected guest whose audio Studio hasn't fully received, explains that they may have a local copy to send later with a recovery link, and offers **Keep room** or **End room with audio still missing**.

### What the host sees for ended sessions

- Each recorded participant of an ended session reads **Incomplete**, **Sending**, **Received**, **Needs attention**, **Not recorded** or **Not in the episode** (producers without recorded takes show none unless their room tone waits). While their room tone is still sending, or held but not yet on the track, and the host has not kept their own, the pill reads **Takes received**, or **Room tone waiting** if they have no take. An ended session with a participant who still owes audio stays on the Record stage even after a newer session opens or ends.
- **Not recorded** is a consented take the person's browser reported no audio for: "Their browser reported no audio for take {n}. If they recorded in another browser, send them a recovery link." (the host's own row reads "This device reported no audio for take {n}."). It never reads Received. The report comes from whichever browser last opened the link, which may not be the one that recorded, so **Copy recovery link** stays, and audio that arrives later counts as received.
- **Copy recovery link** copies ready-to-send instructions (same browser and device, keep the page open). When online sharing is off or not set up, the card shows the local-only warning; when the clipboard is blocked, it shows a read-only copy box. **Revoke link** revokes any active recovery link.
- **Not in the episode** is a take that landed and left the project since, by Undo or an older version. **Add to episode** lands it again where its session goes; comments made while recording stay out. Only the host's own request does this: a landing that runs by itself never brings back what somebody took out. A deleted clip or track is not one (its recording is still in the project), nor is audio that a fuller recording of the same moment replaced. An insert or replace session stages again by itself.
- Studio polls the session list only while a room is open, audio or video is still owed, or the last read failed. It announces **"Recording received from {Name}."** ("Takes received from {Name}." while their room tone is out), and raises the Record badge with **"Recording from {Name} needs attention. Open Record to review it."** For `partial_already_placed` or `suggestion_closed` the row states the cause and offers **Review**: late audio lands at the session's original place, so check alignment if earlier clips moved, then **Add alongside** or **Replace** (confirmed in place).
- **Camera video** (while `PODCAST_VIDEO` is on) is shown per person in lengths, never segment counts ("Camera video: 24:00 saved, 5:00 still to arrive."); "saved" is what this computer holds, on the timeline or, while the room is open, waiting for it with nothing holding it up. Each waiting reason has a line, what the host can fix first (`disk_full`, `probe_tool_missing`, `store_unreachable`, `probe_unreadable`, `waiting_audio`, which never ends if that audio never comes). Video that is dropped is named by cause: not kept because it includes time they had not agreed to be recorded, not finished uploading, or couldn't be added to the project. Then one sentence says it can still arrive, or they can save a copy and send it. A session whose ledger can't be read says "Camera video couldn't be checked." A card with video that may never arrive, or that the project does not use, stays beside a newer session with **Dismiss**; dismissal is per browser and project and changes nothing in the project, so the CLI and MCP have no twin. While the room is open the host has one **Camera video** line under the room that only the host sees (a bottom sheet on a phone); video a device hasn't started to send isn't counted.
- **Video the project does not use** is listed as `not_added`, `discarded`, `damaged` or `unreadable` (the host's own). The host can add a `not_added` segment back (**Add to timeline**; refused while a take records; audio must be on the timeline first; one undo step per take), show it in its folder, or **Delete** it, which confirms with length and size and says it may be the only copy (`podcast record video-add` / `video-delete`, `record_video_add_tool` / `record_video_delete_tool`). The guest is not told of a delete. Undo, redo or go back leave a deleted camera file out. Over MCP and the CLI an assistant may not delete at either agent review setting, or add at `required`. `podcast record video` and `record_video_tool` report the same sums and list per person, without any link.

### Decision: Guests can finish sending audio for free when Studio is online

<!-- decision
id: D-record-recovery-direct
status: accepted
date: 2026-12-04
decided-by: calebn
evidence:
- #5267 owner scope: resume from the original device without rejoining, including for paid hosts
enforced-by:
- tests/test_record_recovery.py::test_ended_room_recovery_resume_chunks_and_land_exact_audio
- tests/test_record_recovery.py::test_recovery_succeeds_after_later_session_opens_without_touching_new_room
-->

Use the direct route first whenever the host's Studio is reachable, even on
a paid plan. Guests can resume from the original browser and device without
an account, a mic check or a return to the call. This works independently of
the [planned hosted inbox](guest-inbox.md). While the host is offline,
keep the local recording, show **Waiting for host to come online** and
offer **Save a copy**.

## Session kind and URLs

A record session is a **second share kind**, not a review-share capability: `{base}/rec/{token}` (review stays `/r/{token}`), on the same coolname registry with a `kind` column, pools and rate limits ([share-tokens.md § Record sessions](share-tokens.md)). One **room** has a `session_id` and **two tokens** (guest and producer). Capabilities are frozen on the token from the record role presets, never client-chosen. A room minted with `with_video: true` adds `video` to both (`403 video_disabled` when `PODCAST_VIDEO` is off), and replacing a closed invite keeps it. The host has no link, so the room snapshot carries `video_enabled`, set when the room opens; a room from before that gives the host no camera panel until new links are made. Opening the guest link is how a producer becomes recorded next take. A `/r/` link with a record row, or a `/rec/` link with a review row, serves the app with the invalid-link cover (the API answers 404).

The Invite sheet's **Create record links** (and the Commands and shortcuts **Create record room**) is held while a take runs or is paused, anyone besides the host is in the room, or a recording is not yet saved. It reads the room from the server at the click, so it also holds a room made in another tab, the CLI or an agent. Messages name End room in the Record header, the one control that stops the take and waits for the saves:

- "A take is running. Stop it, then use End room in the Record header before creating new links."
- "Someone is in this room. Use End room in the Record header before creating new links."
- "<what is still saving> Use End room in the Record header before creating new links."

A room read that fails, a take with no running status poll, a saved-status poll that doesn't answer within 8 s, and an End room still in its Undo window also hold it. A room the host just ended, or no room, does not. Only the current room is checked; the server revokes any earlier one. The GUI hold is a guard, not a guarantee.

Minting a new room **ends the previous one**: after the new room starts, every guest and producer token of earlier rooms is revoked, so an old link cannot admit anyone into today's room. Undo for takes already landed survives. Room operations are serialized across processes; a second caller waits up to 30 s, then gets `project_busy`. A record link left without a `shares.json` row (a mint stopped midway) opens but shows in no listing; minting a new room ends it too, for good, and the End response counts such links in `not_restorable`: "Room ended. 1 link can't be restored by Undo." If an old token cannot be revoked, the new room stays usable and the call fails with `record_stale_links` (GUI 409, CLI and MCP refusal) carrying the new links and the old session ids still live; mint again to retry, or revoke them. With `unverified: true` earlier links may still work. The CLI then writes the new room and its links as JSON to standard output and exits 1; keep that JSON private. To end earlier rooms use `podcast review list-shares --project PROJECT` and `podcast review revoke-share --project PROJECT --session-id SESSION_ID`. The GUI treats that 409 as a made room, says earlier links may still work, and does not mint again by itself. An old guest's open socket closes within about 5 s while active (30 s idle). Re-invite (`--session-id`) only mints into the active room.

**Land before minting.** `podcast record land` acts on the current room only; an earlier session's recordings are landed from its card (`POST /api/record/sessions/{session_id}/land`). The mint is refused while a take is recording or paused; an unsaved stopped take only warns. The host snapshot (`podcast record state`, `record_state_tool`, `GET /api/record/state`) carries `unlanded_take`, `unlanded_takes`, `unlanded_saving`, `unlanded_stalled` and `land_first_possible`, and every mint returns a plain `warning` for what it left behind. `--land-first` (CLI) / `land_first` (MCP and route) lands the finished recordings first, then mints; it refuses, mints nothing and keeps the old links when uploads are still saving, when the session was already accepted or skipped and something is landable or saving, or when a finished recording would still be left unsaved. A land that ran stays saved, so retrying is safe. Stalled audio left behind is reported in `left_behind` and `left_behind_message`. A take recorded after the room's staged session was accepted or skipped counts as unsaved, because landing refuses it.

Each snapshot `takes[]` entry carries `discarded`. Undoing a discard restores the clips but not the take's tombstone, so it stays discarded for Land and the unsaved counts.

`GET /api/record/sessions` (host only) lists every record session, open or ended, oldest first, with number, name, takes, participants, `state` (`open` while any link is usable), `target_kind`, `landed` and `ended_at`. Ending or replacing a room saves its takes and participants in `artifacts/record_session_summaries.json` so the list still reads them.

For end-to-end encrypted live media (every media server room, and browser-to-browser rooms), the raw mint also sets `live_keys_note`: links minted there carry no room keys, so guests should get links from Studio's Invite sheet, or use keyed invite delivery (`deliver_record_invite_tool`, `podcast review deliver-record`, `POST /api/shares/deliver-record`, or **Show QR code**; see [record-sfu.md](record-sfu.md)). Keyed delivery reuses an active room, never sends `#e2ee=...` to any server or relay, and needs an open hosting browser (else `host_browser_keys_unavailable`). Assistants are refused `role="producer"` and guests are always refused.

**When saving stalls.** Each browser tells the room how many upload segments it opened for a take (`SegmentReport`), so a person owes that many, or one past their highest uploaded segment. A segment counts as saving for 10 minutes after the latest of Stop, their newest chunk or their last rejoin (or their removal), then as stalled: "N recordings never finished uploading and cannot be saved", which no longer blocks. A client that dies before its last report is judged by what it sent. A host that never reports is not expected to upload (a CLI or MCP host may run no keeper). Known gaps (#2416): a client can over-report its own count (only its own take then warns); a keeper that dies before its first report is judged by Pause and Resume (guest) or not at all (host); two devices sharing one participant id cannot be told apart; a removed guest with no upload row is not reported; and if an insert or replace staging land is undone from History the uploads still read as landed, so no warning appears (`podcast record land` stages it again).

**What is left of a guest's video.** A guest's page also tells the room how much camera video of a take is still to send (`VideoReport`, bytes, or unknown while recording or not yet read). A page that can't see device storage speaks only of takes it recorded itself, so a guest who reloads such a page with video unsent has lost it and the room goes on saying it is left. A page from before this command says nothing.

Caps: `join` (be recorded), `monitor` (hear the room), `comment` (live comments, same create path as review comments; see [Live comments](#live-comments)), and opt-in `video`. Later: `control`, `talk` (producer push-to-talk). Guest = `join monitor comment`; producer = `monitor comment`; host = all. Capture and upload authorize from the token's caps, never from client flags. Producers advertise `build.upload: false`.

**End room** lives in the Record stage header. It stops a running take after the host confirms, waits until every recording owed for the take has landed and no live comment is pending, then revokes the links with the same restorable revoke as Invite ([share-tokens.md § Restorable revoke](share-tokens.md#restorable-revoke)): the links die at once, the end-of-session work waits 10 s, and Undo brings the same links back unless another room went live (409 `record_room_conflict`). When a connected guest in a stopped room still holds recoverable pre-reload audio (`RecoveryPending {pending: true}` -> `recovery_pending` on `ParticipantState`), the host pill, dock, guest tile, and End room readiness/confirm name that guest and **Finish saving** (e.g. `Ava needs to press Finish saving`, `Ava still needs to press Finish saving. Everyone in it is sent out.`). If the room can't be read the room stays open. The Invite sheet ends only an earlier room, without checking guests or unsaved takes. The server does not enforce this gate, so CLI and MCP revoke are unchanged.

Each open keeper segment writes metadata before capture. A file waiting for room timing carries `waiting: true` and no completion flag. A partial file cleared for explicit recovery carries `complete: false`. Only a finalized WAV can have `complete: true`; upload never infers completion from a WAV alone. On rejoin the client scans the directory before choosing the next segment number and stops capture if the scan fails, so it never reuses a path that may hold audio. A readable partial WAV with confirmed timing can be recovered explicitly (**Recover partial take**). Keep unresolved files on the device and explain what could not be recovered. While a keeper writes, and after Stop until it finishes, the browser asks before an accidental reload or close (best effort; the browser controls the wording).

| | Review | Record |
|--|--------|------------------|
| Prefix | `/r/{token}` | `/rec/{token}` |
| Caps | `play` `view` `comment` `reply` `action` `suggest` `edit` `mcp` | `join` `monitor` `comment`, `video` opt-in; later `control` `talk` |
| Served by | Host via tunnel + collaboration extension | Same (`/rec/` + `/api/rec/` on the allowlist) |
| Registry | Coolname active + cooldown | Same pools; `kind` column |

## Roles

| | Host | Guest | Producer |
|--|------|-------|----------|
| Recorded | Yes | Yes | No |
| Hears room | Yes | Yes | Yes |
| Heard by room | Yes | Yes | No (silent MVP; `talk` later) |
| Consents | Yes | Yes | No (not recorded) |
| Start / stop / pause | Yes | No | No (`control` later) |
| Adds live comments | Yes | Yes | Yes |
| Sees live comments (in the recording room) | All | All | All |
| Sees saving status ("Saving to project…", "Saved to project") | All participants, per segment | Own, per segment | None (no full-quality recording) |
| Counts toward | Recorded cap (4, or 10 through a media server) | Recorded cap | Producer cap (2) |

Prior art: Descript Control Room (silent producer + editor comments) is the
model. Riverside's heard-by-guests producer and Descript push-to-talk are later
rows. A producer opens the **producer** `/rec/{token}` as a **receive-only**
peer — no `getUserMedia`, no send track, no keeper. **Transparency is
mandatory:**
every client's roster shows the **listener row** (the producers connected to the room, each with an ear glyph; a producer who leaves drops off the row, and the viewer's own avatar stays), and, when people with the producer link are looking in without having joined, the **looking-in line** ("Someone with the producer link is looking in", or "3 people with the producer link are looking in"). The line names nobody. It sits under the header and above the tiles; under the Declined bar it stays above the veil so a screen reader still reads it. The guest's consent **Details** repeats it with "They can see the room but can't hear it." and names the producers who have joined ("Rosa is listening and won't be recorded"). The first arrival in each room is announced once and politely to the host, guests and joined producers, only while the room is waiting or stopped, never during a take. A producer joining mid-take triggers the same join notification as a guest. The count is the snapshot's `watchers` field ([Looking in on a room](#looking-in-on-a-room-observe1)).

The host page also announces, politely and in every phase, who joined or left (never the host itself). A dropped connection and a host removing someone both read as "left". It stays silent for the roster it opens on and for a new room's first roster, and it does not read comments aloud. Each roster note clears after 5 s, restarting on a new change.

In the Tauri desktop shell, window close and Cmd+Q prompt before a running keeper is lost (host copy warns that quitting stops the room for everyone). Dock Quit and OS shutdown may bypass it.

### Decision: Stopping a take tells producers that recording ended

<!-- decision
id: D-producer-recording-ended
status: accepted
date: 2026-12-02
decided-by: calebn
evidence:
- #3834 owner decision on producer status after Stop, implemented for the current room signal in #5112
enforced-by:
- gui/web/src/record/GuestRoomApp.room.test.tsx::names a stopped take without claiming it is saved to a producer
-->

At Stop, the producer sees **Recording ended.** The producer's own device
records nothing, so its upload status cannot establish whether guest audio
arrived. The pill and tab title keep that message with today's room signal.

Only a reliable room-wide report of pending uploads can justify **Saving guest
audio**. Reserve **Saved to project** for server confirmation that all expected
audio arrived. If a save is incomplete, explain what remains and how to recover
it instead of showing an indefinite wait.

## Two graphs

Monitor (WebRTC send/receive) and keeper (local dry WAV) are separate graphs
fed by the same `MediaStreamTrack`. Keeper = 48 kHz, 16-bit linear PCM, **mono
per participant**; 24-bit later. No AEC/NS/AGC/mix on the keeper. Keeper
capture is an AudioWorklet writing PCM/WAV, in browsers and in the desktop app's
webview; Safari/Firefox: documented caveat. Keeper capture, upload and
landing pass the compat core flow on Chromium and Playwright WebKit; Firefox
is not in the matrix ([testing-ci.md § Browser acceptance
matrix](testing-ci.md#browser-acceptance-matrix)).

```mermaid
flowchart LR
  mic[Mic] --> tap[MediaStreamTrack tap]
  tap --> keeperWorklet[Keeper worklet]
  keeperWorklet --> wav[Dry WAV]
  tap --> sendTrack[Send track]
  sendTrack --> webrtc[WebRTC]
  remoteTracks[Remote tracks] --> speakerBus[Speaker bus]
  speakerBus --> destination[AudioContext.destination]
  tap -. sidetone, not offered .-> speakerBus
```

The keeper's `getUserMedia` asks for `echoCancellation`, `autoGainControl` and `noiseSuppression` all `false` and checks `track.getSettings()`. Chromium turns them **on** by default, and they run WebRTC APM on the capture track. The send path uses this same unprocessed track today, so the page asks for no echo cancellation anywhere (a browser that applies it anyway is caught by the `getSettings()` check, which warns); a processed send track is a follow-up. The WAV tap must never be processed.

## Mix-minus (mesh N−1)

Browser to browser: an audio mesh for **2–4 recorded participants** plus **≤ 2 producers**
(receive-only peers), so ≤ 6 mesh peers and each recorder sends to at most 5.
No SFU is shipped; a host can configure a hosted one, and a media server room holds up to 10 recorded participants ([record-sfu.md](record-sfu.md)). No program bus. Each listener's speaker bus plays
**only inbound remote tracks**. Local capture is never connected to `AudioContext.destination`. That *is* mix-minus; it does not need phase
inversion (OpenStudio invert-against-program-bus is for a single summed mix /
SFU). Two Chromium facts shape the mesh: it pulls no audio from a remote
stream that only Web Audio reads, so a muted media element also holds each one,
and rolling back a first offer left pairs that never connected, so only one side
of a pair makes it. The graph also supports **sidetone** (0 ms dry tap, gain-limited, −12 dB default, max
0 dB, labeled in the graph, never the WebRTC round-trip), which the room does not offer. Headphones
recommended; open speakers + open mic is acoustic echo and is why the Join sheet asks for headphones,
not something mix-minus can fix. On a phone a guest can join without headphones
(see Join sheet). Their speaker plays the others into their microphone. The others
may hear themselves echo, and that guest's full-quality recording holds the others'
voices. Transcript reconcile and
[`podcast-mute-bleed`](../.agents/skills/podcast-mute-bleed/SKILL.md) reduce that
bleed after the take but cannot promise to remove it.

If a server ever mixes the audio, server mix-minus is specified then, and MM1–MM9 bars
still apply.

**Same-room bleed is not fixed by mix-minus.** Bleed is B's voice in A's
capsule on the keeper. Mix-minus changes only what each person hears. Studio
rules: headphones; never play other local mics on speakers (that *adds*
delayed bleed into every capsule). Post stays reconcile +
[`podcast-mute-bleed`](../.agents/skills/podcast-mute-bleed/SKILL.md). A later,
separate idea is AEC-style reference cancellation (other close-mic as far-end)
on a *processed* stem — same adaptive-filter family as AEC3, not N−1 routing,
and never overwrite dry `raw/`.

### Live room video over the mesh (#6043)

When `PODCAST_VIDEO` is on and the room has the `video` capability, the same peer connections carry live camera video: 360p15 cameras, up to 4 browser to browser, or 10 through a media server, where each camera is sent once and forwarded. The camera never touches the audio path: mic mute never blanks a camera, and a camera starting or stopping never rebuilds a peer's mix-minus source. Only a consented recorded person whose camera is on sends; producers receive only. Turning the camera off empties the sender, so other browsers mute the track and the tile falls back to the name instead of freezing on the last frame.

- **Caps** come from the paced plan: at most 500 kbps per peer after the audio and keeper reserve of at least 192 kbps, 15 fps and a 360-line short side, browser to browser, the budget split across every receiving peer. A camera past the camera cap, without consent or in Audio only sends nothing. The plan also lowers or stops video on a busy computer ([below](#a-computer-that-cant-keep-up-6040-6043)); the room does not yet feed it the uplink and plans with an assumed 2.5 Mbps.
- **Frame sizes.** Chromium's offer with a camera is about 5,400 characters (5,800 with ICE candidates), against about 1,300 for audio alone. A description may be 12 KiB and a `Signal` frame 16 KiB; other guest frames stay capped at 4 KiB. A media server room has one connection per browser carrying every track, so three people with cameras pass 12 KiB, and `Live` frames have their own limits (6 KiB per m-section plus 4 KiB of session lines, about 876 KiB per frame) and a byte budget of 4 MiB per person, earned back at 4 MiB a minute (`PODCAST_GUEST_WS_RECORD_LIVE_BYTES_BURST` / `_RPM`); a whole 10-person offer is about 100 KB and one person's join about 0.56 MB, so only a flood runs out. A refused frame is answered `rate_limited` ("Too many requests"); an over-size frame gets no answer. A relay older than these limits closes a guest's socket, so deploy the relay before turning video on for relayed rooms and before larger media server rooms ([host-online-relay.md](host-online-relay.md)).
- **What the camera is asked for.** 1920x1080 at 30 fps, as a wish: a camera that has less gives what it has (a page that asks for nothing gets 640x480 of any camera). An old webcam that gives 1080p under 24 fps is asked for 1280x720, and goes back if that is no faster.
- **The host's camera** is live like a guest's and recorded into the project ([The host's own camera](#the-hosts-own-camera-6042)). Opening Edit during a take stops neither microphone nor camera; away from Record, the Record tab is named "camera on".
- A tile plays its peer's camera muted, because their voice already plays through the mix.

Not proven yet: real devices and browsers on a real network (Safari and Firefox encoder limits, TURN-relayed video, four cameras on a phone).

## ICE and TURN relay (NAT traversal)

Live monitor audio uses standard WebRTC ICE with `iceTransportPolicy: "all"` (never forced to `"relay"`): in a browser-to-browser room, direct peer-to-peer paths are preferred whenever NAT traversal succeeds, and TURN is used only as fallback for symmetric NATs or restrictive firewalls (such as UDP-blocked corporate or hotel networks via `turns:` on TCP 443). Full-quality local recordings (keepers) are captured locally and uploaded over HTTPS, so they never transit TURN.

### Configuration and credential minting

Host-side ICE settings live in the optional `ice:` section of `relay.yaml` or in `PODCAST_ICE_*` / `PODCAST_TURN_*` variables ([setup.md](setup.md)):

- **STUN default / fallback:** `PODCAST_ICE_STUN_URLS` (default `stun:stun.l.google.com:19302`). When no TURN is configured the room uses STUN only; joining is never blocked.
- **Self-hosted TURN REST (RFC 5389 / coturn `use-auth-secret`):** set `PODCAST_TURN_URLS` (comma-separated `turn:` / `turns:`, e.g. UDP 3478, TCP 3478, TLS 443) and `PODCAST_TURN_SECRET`. Credentials are minted per room with `username = "<expiry>:<scope>"` (an opaque room scope, never host paths or share tokens) and `credential = base64(HMAC-SHA1(secret, username))`. `PODCAST_TURN_TTL_SECONDS` defaults to `3600`, clamped to `60..86400`.
- **External provider:** `PODCAST_TURN_PROVIDER_URL` (HTTPS, except loopback HTTP for tests; redirects refused) and optional `PODCAST_TURN_PROVIDER_TOKEN` (sent server-side only as a Bearer header). The host POSTs `{"ttl", "scope"}` with a 3 s timeout and accepts Cloudflare Realtime TURN (`iceServers`) and `ice_servers` responses; failure falls back to TURN REST, else STUN only.

### Delivery and refresh endpoints

`GET /api/record/ice-servers?path=…` (host), the record `bootstrap` and `GET /api/rec/{token}/ice-servers` (needs `monitor`, so long sessions can refresh short-lived credentials) deliver the servers, all `Cache-Control: no-store`; recovery links get none because recovery never runs WebRTC. They give the time left, not a moment: the page sets the deadline on its own clock as the answer arrives, so a device with the wrong time keeps the relay.

### Frontend ICE lifecycle, promote-back-to-direct, and diagnostics

Neither side sets `iceTransportPolicy: "relay"` or stores ICE/TURN credentials in browser storage. Within 60 s of expiry, ICE restarts refresh the credentials first; expired and unrefreshable TURN entries are dropped to STUN only. While a connected pair is relayed, the page probes again after a jittered 30–60 s, backing off to 300 s, and restarts ICE so a direct path can take over (network changes reset the backoff); a failed restart does not close the connection or drop audio. Diagnostics expose only candidate types, RTT, jitter, packet loss and restart count, never addresses, ports or credentials.

### Privacy and threat model

- **Relayed media scope:** When a peer falls back to TURN, their monitor audio (lossy Opus, each frame encrypted end to end under the room's keys, inside DTLS-SRTP between browsers) transits the TURN server, which sees peer IP addresses and relayed packet metadata/timing but cannot decrypt DTLS-SRTP media payloads. Full-quality local recordings never use TURN.
- **Media server rooms (#6557):** When the host has a media server set up (Cloudflare Realtime, `docs/record-sfu.md`), every person's live monitor audio and video go through it instead of browser to browser. Each hop is encrypted, and so is each frame, end to end, before it leaves the browser (`docs/record-sfu.md`), so the server's operator can't see or hear the live monitor. The room key reaches each person through a hybrid of ECDH P-256 and ML-KEM-768, so a recording of the key messages stays closed to a future quantum computer. A room of up to 4, browser to browser, is encrypted the same way, each frame end to end under the same hybrid keys, with the browsers' DTLS underneath, so it is post-quantum too; there is no plain fallback, so a browser that can't encrypt, or a link without the room's keys, can still record but hears nothing live (`docs/record-sfu.md`, "Post-quantum"). It still sees each person's IP address and the size and timing of their packets, which show roughly when someone talks; a browser that refuses the edit that drops the audio level header still sends that header too. The join sheet's Details says so in such a room (`mediaServerLine`: live audio, and video in a video room, go through Cloudflare encrypted end to end, so Cloudflare can't see or hear them; the recording never goes through the media server). Full-quality local recordings never go through it.
- **No persistence or log leakage:** `PODCAST_TURN_SECRET`, `PODCAST_TURN_PROVIDER_TOKEN`, the media server secret `PODCAST_CLOUDFLARE_SFU_APP_SECRET`, and minted credentials are omitted from `repr`, never persisted in `episode.sharecut`, `shares.json`, or `sync.db`, served with `Cache-Control: no-store`, and scrubbed by `util.redact` (JSON fields, key-value pairs, and 28-character base64 HMAC-SHA1 digests); support bundles also mask configured secret values.
- **SSRF protection:** Self-hosted `deploy/relay/turnserver.conf.example` blocks relaying to loopback, RFC 1918 private networks, link-local ranges, and cloud metadata (`169.254.169.254`) via `denied-peer-ip`.
### Self-hosted coturn vs managed TURN cost comparison

`deploy/relay/docker-compose.turn.yml` and `deploy/relay/turnserver.conf.example` provide an optional `coturn` deployment listening on UDP/TCP 3478 and TLS 443. Live room audio is Opus (~48 kbps ≈ 6 KB/s ≈ 21.6 MB/hour per directed stream), so worst-case full-relay bandwidth is modest even for a full mesh of $N$ recorded participants ($N(N-1)$ directed streams):

| Mesh size ($N$ recorded peers) | Directed streams ($N(N-1)$) | Worst-case relayed egress (48 kbps Opus) | Per-participant relayed egress | Managed TURN at ~$0.05/GB (e.g. Cloudflare Realtime TURN after 1 TB/mo free) | Self-hosted `coturn` (on existing relay VPS or dedicated $6/mo 1 TB VPS) |
| --- | --- | --- | --- | --- | --- |
| 2 peers (1 host + 1 guest) | 2 | ~43 MB/hr | ~22 MB/hr | ~$0.002/hr ($0 under 1 TB free tier) | $0 marginal on relay VPS (or $6/mo fixed) |
| 3 peers (1 host + 2 guests) | 6 | ~130 MB/hr | ~43 MB/hr | ~$0.006/hr ($0 under 1 TB free tier) | $0 marginal on relay VPS (or $6/mo fixed) |
| 4 peers (1 host + 3 guests) | 12 | ~259 MB/hr | ~65 MB/hr | ~$0.013/hr (~$1.30 per 100 hrs if over free tier) | $0 marginal on relay VPS (or $6/mo fixed) |

A room with live video (#6043) adds up to 500 kbps per directed camera stream on top, about ten times the audio, so a relayed video room costs roughly ten times these figures. In practice, most home broadband pairs connect directly over STUN, so only a subset of sessions ever consume TURN bytes. Managed TURN (e.g. Cloudflare Realtime TURN via `PODCAST_TURN_PROVIDER_URL`) gives global anycast POPs and port-443 TLS with zero server maintenance; self-hosted `coturn` keeps traffic on operator-controlled infrastructure with predictable fixed hosting cost.

### Decision: Live calls use full ICE and fall back to TURN only

<!-- decision
id: D-live-call-turn-fallback-only
status: accepted
date: 2026-11-11
decided-by: calebn
evidence:
- #3709
- #3710
- Owner: "use as little of our own bandwidth as possible"
enforced-by:
- tests/test_ice_config.py::test_resolve_ice_servers_defaults_to_stun_only
manual-review: a change to the call's ICE settings is checked to keep direct paths first and never force relay
-->

A browser-to-browser call takes a direct path whenever it can and uses the
TURN relay only when it cannot, which keeps quality and spends as little relay
bandwidth as possible. A room on a media server sends its audio through that
server.

## Direct-to-object-storage recording upload

When the host configures an S3-compatible object store (`object_store:` in `relay.yaml` or `PODCAST_OBJECT_STORE_*`) whose bucket CORS allows `PUT` with `Content-Type` from the public share origin (`podcast relay bucket-setup`; [bucket setup](host-online-relay.md#object-store-bucket-setup)), guests upload recording parts straight to the bucket instead of through the host tunnel.

- **Fail closed.** `presign` answers `{"mode": "relay"}` when the request is on loopback, no store is configured, signing fails or CORS does not check out, and the guest then uploads through the relay; a failed direct `PUT` or a missing object also falls back per part. No room, lease or host credential is sent to the store. The host verifies the object key, size and SHA-256 at `commit`, checks consent and lease again, streams to disk without holding a part in RAM, and deletes the staged object after committing it; disk-full and transient errors leave the object for retry. Host uploads stay local.
- **Bandwidth and cost.** Keeper audio is 48 kHz / 16-bit / mono PCM (`96,000` bytes/s; a 30 s part is `2,880,000` bytes; `345.6 MB` ≈ `329.6 MiB` per guest-hour across 120 parts). Over the relay, base64 framing (4/3) pushes `~460.8 MB` per guest-hour through the tunnel. Direct, only about 120 small `presign` + `commit` exchanges (`< 1 MB`) cross the relay; the PCM goes browser → store → host (Cloudflare R2: `$0` egress on the host download).
- **Video** segments are too large for one `PUT`, so they use a separate multipart path: 16 MiB parts (equal size, last may be smaller, because R2 requires it), presigned part URLs living 15 minutes (audio 10), at most 4 GiB per segment (`VIDEO_SEGMENT_MAX_BYTES`), and the host lists the parts and completes (the guest cannot). Parts carry `x-amz-checksum-sha256` when the store echoes it back from `ListParts`, otherwise `Content-MD5`; `podcast relay bucket-check` prints which (`Part checksum: sha256`, `md5`, or `unknown (...)`). A dropped connection re-sends only the missing parts.
- **Video limits and refusals.** Only a join link with `video` may upload; a recovery, producer or review link is refused. A guest's segment may be at most 12.5 MB per second of its declared length plus 16 MiB (`video_segment_too_large`). One person's segments of a take may add up to the time from Start to Stop, pauses included (a page that was offline records through a pause it never heard of), plus 15 minutes; all guests' together ten times that, because one join link can give many participant ids. While the take runs, what is over is refused as `video_quota_exceeded` and the page tries again; once it has stopped it is `video_session_full`, and the page stops sending that segment, says it could not be sent and offers the device copy. The host's own video is held to neither. One person may hold at most 512 segment rows per session and the session 4096 (`video_session_full`). A segment that failed three times stops (`video_attempts_exceeded`). API codes: 409 `take_discarded`, `video_segment_conflict`, `video_attempts_exceeded`, `video_parts_missing`, `video_upload_gone`, `video_object_rejected`; 413 `video_segment_too_large`, `video_quota_exceeded`, `video_session_full`; 503 with `Retry-After: 15` `video_store_error`.
- **Consent for video.** A guest accepts when joining. Once joined, the guest can leave, and the host can remove them. Recording requires a valid rejoin after either event. The server also handles older clients that sent a later negative consent state. Only segments wholly inside an accepted window are eligible, with 1 ms of rounding. A segment crossing the boundary is refused whole with `record_consent_required` before upload. Previously eligible material stays eligible after departure (#6521). A staged file already saved on acceptance is retained if a later negative state makes its row `land_failed`. A part upload URL can remain valid for up to 15 minutes. The server still checks the accepted window.
- **Landing worker.** It runs only while `PODCAST_VIDEO` is on at launch, for the project Studio serves. While a take is live it saves what it may and lands nothing ([Video during a take](#video-during-a-take-6521)). It downloads (`If-Match` on the object's ETag), probes the packets rather than the header, checks consent on the probed length, stages under `media/video_segments/`, then lands. Only positive evidence that a file is not video deletes it; a probe that cannot finish (`probe_unreadable`, `probe_tool_missing`) keeps it and retries. Before the first byte the host needs free space for the object, less what a resumed partial already holds, plus a 2 GiB reserve (more while a take runs), else it pauses (`download_paused_disk_full`) with the staged object kept, as when the disk fills mid-write; a fault such as a busy project or a full disk defers, never counts as a refusal. A segment waits for its audio (`waiting_audio`). Up to 0.25 s of overlap with the next segment is allowed, because browsers guess how long the last frame lasts. Under the land lock a file stamp stands in for a second whole-file hash (about 29 s for 4 GiB at 150 MB/s, which audio landing and Discard would wait for). Each landed segment is its own history entry, but one Undo takes back all the video of a take that landed with no other edit in between, and an undone landing is never landed again by itself. Discarding a take removes that take's video media and sources; saved and damaged files and all of the host's camera video stay until the host deletes them. Landing mid-take is not built.
- **Download resume (video only).** A download that is cancelled, killed or fails on a range keeps its `.partial` and a note of the object's ETag and size; the next one cuts it to a multiple of 8 MiB, hashes those bytes again and fetches the rest. A different ETag or size, or no ETag, starts from byte 0, and a resumed file that fails the SHA-256 is fetched once more from byte 0 before the failure counts. A changed or missing object, a full disk or another file error drops the partial, as does purging the segment; the worker's first pass after a start clears the staging folder of all but the partials of `uploaded` rows.
- **What is and is not proven.** The behavior is tested against a loopback fake S3 server with `s3`, `r2` and `minio` profiles that emulate documented provider behavior. No real S3, R2 or MinIO run is claimed; `tests/test_object_store_live.py` (`-m live_object_store`, needs the `PODCAST_TEST_OBJECT_STORE_*` variables) gathers that evidence. A process death between a late Complete and its purge leaves an object until the bucket's 14-day rule.
- **Logs** mask AWS SigV4 query parameters (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, raw and percent-encoded).

### Direct from the guest's browser (#6041)

Without a bucket the guest's browser can write to, camera video goes straight to the host: over a WebRTC data channel from the guest's page to the host's Record page, never through TURN ([Keepers never transit TURN](video-editing.md#decision-keepers-never-transit-turn), path 2). Everything around it (presign, consent, quotas, ledger, retries, `complete`, landing, freeing the guest's copy) is the bucket path; only where a part is put differs.

#### On the host's server

Presign answers `mode: "peer"` with a signed, short-lived ticket per part instead of a URL, only while the host's Record page is open for the room and the host has not declined their own recording; otherwise `{mode: "unavailable"}`. A bucket that can take an open segment always gets it, because a guest may have no direct path at all. The host's page puts each part to its own server (`PUT /api/record/video/part`, host gate, so no guest and nothing relayed reaches it), which checks the ticket, the take, the ledger row and free space before reading the body and keeps parts under `artifacts/record/video_peer_uploads/` until `complete`. Refusals: 400 `video_ticket_invalid`, 409 `take_discarded` / `video_upload_gone`, 507 `disk_full`, 503 `video_store_error` with `Retry-After: 15`. Abandoned, discarded and refused uploads are purged as on the bucket, without needing one. The direct video `Signal` (`"purpose": "video"`) passes only between the host and a guest whose link has `video`, and is never stored.

#### Between the pages

- **Connection.** One data-only `RTCPeerConnection` per guest, apart from the live room's, with no renegotiation or ICE restart: a dropped one is replaced.
- **No TURN.** Both pages leave every TURN server out of the settings and check the selected pair before a part, every MiB and before storing; a relayed pair sends nothing.
- **Sealing.** Each part is sealed with AES-256-GCM under a key derived from the live room's post-quantum key, because the relay carries the descriptions and could put itself between the pages but has no room key. Without a room key nothing is sent: there is no plain fallback. With two Record pages open on one room only the newer has the key guests use.
- **Pace.** The guest connects when the first part is to go and lets go after 60 s idle; the host takes one part at a time from each guest (16 MiB in memory per sending guest, twice that while opening it).
- **When it doesn't work.** `no_direct` (no connection within 20 s although the host answered, or a relayed pair), `no_key` (15 s without a room key, as with an old link or a browser that can't encrypt) and `no_bucket` (nobody answered within 20 s, as with a host page with no WebRTC, the Linux app, or no room key) hold the room's video for 5 minutes; all retry after that, on **Try again**, when the host's page comes back and on a new key (`no_direct` also on a network change). A removed guest's page cannot signal, so it holds its video as it does without a bucket.
- **What people see.** The guest's camera panel has a line for each reason. The host's Record stage has one line for video on its way and one for each guest whose video broke off and did not come back within 15 s; a part left for audio broke nothing off.
- **End room** closes the guests' links, so nothing more can be sent. If a guest who wasn't removed still has video left of a take that isn't discarded, their page gets up to 5 s to send the end of it; then End room asks once about everyone whose video is left. A guest whose page is older than `VideoReport` isn't asked about.

### Video during a take (#6521)

- **What runs.** The worker fetches and saves guest video while the take runs, so that less is left to fetch after Stop. What is on this computer already (no bucket) goes first, then the person served longest ago, their oldest segment first. It completes an upload whose parts are all there, and expires nothing. A segment that is still open is left to its guest until it is sealed. A wait that began during the take, as for a full disk, ends with it. The project file and history don't change.
- **Consent** (`may_hold`). A segment is saved only on a yes that no later command can undo: its row is at least 2 s old, while its take runs all of it and the last Resume have been over for 2 s on the room's clock, and it is agreed time at every place it could be put. Consent refuses nothing before the take stops. The probed length is checked again before `staged`, and a file that then waits is not fetched twice.
- **Giving way** (`services/record/video_live_pace.py`). Nothing is cancelled when the rate drops: the download waits between reads. While a take runs a fetch from the bucket uses one connection and 64 KiB ranges, at the rate below: small ranges keep the line's queue short, and one at a time caps a fetch at about one range for each round trip. A fetch under way when a take starts or stops starts again from its partial, and one of a discarded take stops. Reads and hashing on this computer are held to 64 MiB/s, one file at a time, and `ffprobe` runs at low priority (not on Windows).
- **Disk.** While a take runs, the reserve is 2 GiB plus an hour of what the take writes: everyone's audio three times over, and the host's camera. It is checked before a fetch and every 32 MiB of it.
- **Call health.** While a take runs in a room with video on, the host's Record page sends `POST /api/record/call-health?path=<project>` (host gate) every 2 s: for each connection it receives live audio on, the delay (round trip plus jitter buffer) and the shares of audio packets lost and samples concealed since the last report (`record/useCallHealthReport.ts`). A mesh room has a connection for each pair, a media server room one.
- **The rate** (`services/record/video_call_health.py`) starts at 8 Mbit/s, and is that again after 6 s without a report, once any stop has run out. Each report of a well call adds 8 Mbit/s, except during a stop. Each connection is judged against its own last 10 minutes. It is strained when its delay is more than 100 ms above the least of them, or its share of lost packets or concealed samples is more than 2 or 1 points above the median of the reports in which no video came in. That halves the rate, counted from what came in when that was less, and twice in a row stops it for 10 s.

### A computer that can't keep up (#6040, #6043)

While a camera records (guest or host), the page takes load off the computer before the audio suffers. The audio path is never touched, and nothing runs without a camera, between takes or in an audio-only room.

- **What it goes by** (`keeper/pressureFeed.ts`), looked at once a second. Only what a browser tells:

  | Signal | Where | Serious | Critical |
  | --- | --- | --- | --- |
  | `PressureObserver`, the processor | Chrome and Edge 125 or later, on a computer | `serious` | `critical` |
  | `track.stats`, the camera's pictures that were neither delivered nor left out on purpose | Chrome and Edge 120 or later | 8% of a second's | half |
  | `getBattery`, while it doesn't charge | Chrome and Edge | 15% left | 5% left |

  Safari and the app on a Mac or Linux have none of them, so nothing gets smaller there, though they are asked for 1080p like every other. No browser tells how far behind `MediaRecorder` is.
- **When.** Serious counts once it has lasted for 15 looks in a row, critical for 6. Critical for 120 in a row is hopeless: two minutes, because an update, an export or a call that starts can fill the processor for a minute or more, and a video that ended doesn't come back in the take. For the 20 looks after the recorder started, and after each step, nothing counts, critical included: both are heavy, and a step needs time to help. Looks are counted, not time, so a computer that slept was not busy all the while.
- **What it does,** one step at a time: a smaller live picture (200 kbps, 10 fps), then a smaller recorded one, 720p and then 360p. Serious and critical go no further: Chromium calls a processor at 75% serious, whatever app uses it. Only what is hopeless at the smallest size ends something: first the live pictures on this page, sent and shown, and after two more minutes of it the recorded video. A size that isn't smaller than what the camera gives is left out, and so is the live picture when nobody else is in the room. A battery that is only low takes the live picture and the recorded one down once each; one that is almost empty counts as critical.
- **Back up.** Never within a take, also not after a pause or when the camera is turned off and on (`TakeProgress.load`). Only a reload forgets it, and a browser that can't make the smaller picture again records the whole one, and the page no longer says 720p. The live pictures come back when the take ends, and the next take starts at the full picture.
- **A step in the recording.** A `MediaRecorder` can't change its size, so the page makes a smaller copy of the camera's track (`keeper/smallerPicture.ts`), starts a second recorder on it and stops the first in the same turn, both with the same [sync sound](#the-sync-sound-in-a-cameras-file-6040). What the first still holds goes into its file, which is closed like after 5 minutes (`rung_change`); the next file starts where the second recorder did, later only if the camera gave no pictures then. How late its first piece comes says nothing there: the camera already runs, and the encoder of a busy computer is slow. A size that the browser can't record, or whose copy isn't ready within 3 s, is passed over, and where none works the recording goes on as it was. When the second recorder fails right after it started, a new one records the whole picture, and no smaller one is tried again in the take.
- **What people read.** A guest reads it in the camera panel, the host under their camera, and it is read aloud once: "This device is busy, so your video is now 720p. Your audio isn't affected." When the host's video ends, the Alert slot and the Record tab say so. The host isn't told of a guest's step: the room has no place for the state of a guest's camera.

Not tried yet on real computers: whether the camera's copy gets smaller without the live picture blinking, what lies between the two files, how much each step helps, how an old webcam answers the wish for 1080p, and whether Safari and the app on a Mac or Linux keep up with 1080p, since nothing there tells when they don't.
### The host's own camera (#6042)

The host's page and its server are on one computer, so the host's camera is written into the project as it is recorded. Nothing of it is kept in the browser: the packaged app has a new origin at every launch, and a page in WebKit before 26 can't write its own storage. It lands as a camera on the host's own track ("Host camera" on the track "Host"), lined up with their sound and cut to by the director like every other.

- **Page.** `MediaRecorder` MP4 in 2 s fragments and 5-minute segments at 1080p30, sent as it is recorded. A server that is away or busy is retried; up to 64 MiB (about 50 s) waits in memory. When that is full, or the server refuses, the video stops with an alert that says why, and audio and the live picture go on; a pause or the end of the take lets it try again. The page and desktop app ask before closing until all of it is written, also after Stop and End room.
- **Load.** The live picture and the recording are two encoders; a computer that can't keep up lowers both, as a guest's does ([below](#a-computer-that-cant-keep-up-6040-6043)). Safari and the app on a Mac or Linux tell nothing of their load, so nothing is lowered there.
- **Routes** are host-gated under `/api/record/sessions/{session_id}/host-video`; they take the session id, so the end of a take is still taken after End room.
- **Files** live in `artifacts/record/video_host/{session}/{take}/`, synced every 16 MiB and on close; the file name is the only record. The landing worker takes a closed segment into the ledger while no take runs; from then on consent, caps, the land lock and undo are a guest's. A segment that nobody finished (reload, crash, stopped computer, full disk) is cut after its last whole fragment once it has not grown for 20 s. A crash loses the fragment being recorded and what waited in memory; a power cut can also lose what was not synced. A segment in the ledger is at most 15 minutes from first to last picture, so a long jump in the times (a computer that slept) splits it.
- **Free space.** The server opens and grows a segment only while 2 GiB stay free (`disk_full` otherwise), which is the only limit. The page says before a take that the camera won't be recorded, or that an hour (4.5 GB) and those 2 GiB don't fit.
- **Discard** keeps the video: it is listed as `discarded` until the host deletes it. **End room** gives the last fragment the same 5 s as the guests'. A file that is found to be no video stays, because the host has no other copy.
- **What the host reads:** "Your camera is recorded into the project in each take.", then that it goes on the timeline next, and that it is there. Why the video stopped during a take is said in the Alert slot; from another stage the Record tab has the needs-attention dot and a message says once "Your video isn't being recorded. Open Record to see why."
- **Not recorded:** a host who declined their own recording, a camera off or in Audio only, and an app or browser without H.264 MP4 in `MediaRecorder` (Firefox); the live picture goes on and the panel says so. Safari records MP4 with H.264 ([WebKit](https://webkit.org/blog/11353/mediarecorder-api/), which names iOS 14.3); Chromium, which Edge and WebView2 are built on, has it ([Intent to ship](https://groups.google.com/a/chromium.org/g/blink-dev/c/p1OMVj1FrMI)). Neither page speaks of WKWebView or WebView2, so the app asks `MediaRecorder.isTypeSupported` and goes by the answer. A guest's page in the app's web view is unchanged.

Not tried yet: a real camera, the packaged apps, and an hour of video on a slow disk. `e2e-video-upload/host-video.spec.ts` runs with Chromium's fake camera.

## Keeper file spec

WAV 48 kHz / 16-bit / mono, keyed `{session_id}/{take_index}/{participant_id}/{segment_index}.wav`; chunk parts are `.../{segment_index}.part-{NNNN}`, **never** reused across segments or takes. Host ACK is `(session_id, take, participant, segment, part_seq)` plus sha256 and byte length. At segment end the byte stream **freezes**, the last payload is a `final` part, and the host writes the assembled WAV's header only after every part is ACK'd. Never mutate an ACK'd prefix. Mute writes zeros (see [Mute semantics](#mute-semantics)); file length does not change. Each keeper is tagged `session_start`, `join_offset_ms`, `sample_rate`, `samples_written`. Metadata also carries `clippingRegions` (segment-relative milliseconds, sample peak at or above -1 dBFS, merged when under 1 s apart, at most 100 per segment, then `clippingTruncated: true`); recovered crash segments may omit it.

### Capture timing and incomplete takes

When the microphone provides usable timestamped audio frames, the keeper reads
them directly, taking the first channel and converting to the keeper format.
The capability check happens before committing to the reader. Other inputs
use the AudioWorklet. Room tone keeps its existing tap.

The recorder applies the participant and take boundaries to capture times.
It requests the permitted tail before closing and splits packets at transitions.
If a drain cannot confirm the boundary within 500 ms, the recording is marked
incomplete. A detected missing interval or an uncertain timestamp ends the
continuous run. The local participant sees a missing-audio warning in the
open room even for a short detected gap. This notice is local to that page.
The worklet cannot identify every upstream loss before its callback.
Once timing is reliable and the same participant is eligible, the next segment
starts at its room offset. The recorder never fills a gap with invented sound. An upload
can save the surviving files without making the recording complete.

**Room timing.** The keeper dates a room update at receipt, before rendering.
An authenticated uncached upload-status response can supply the other clock
bound. Its server timestamp follows the request leaving the browser. A packet
near Pause or Stop may therefore have an uncertain tail. The keeper limits
the saved audio to the permitted interval and reports a shortfall. A file
that still needs the final pause history waits for reconciliation. If it
spans a missed Pause and Resume, each surviving run has its own file and
recording-clock position. This prevents a second cut at landing.

**Counted segments with no eligible audio.** The browser keeps the index
reserved and retries a metadata-only `POST` to the participant's
`/upload/exclude` route. After Stop the host checks the participant, session,
take, index and entire interval against the final pause and Stop times. An
accepted exclusion accounts for that index without creating a file ACK or
a clip. A real upload takes precedence in either order. The local marker
survives a lost reply. An older host without this capability cannot confirm
the exclusion. The page keeps it available for retry. An unresolved or
damaged recording cannot be treated as an exclusion.

## Mute semantics

Mute stops the monitor send **and** the keeper writes **zeros** for the muted
span. File stays continuous (no length change), so clocks still line up. No
separate "pause my recording" button in MVP. Host cannot unmute a guest. Test
MM4 asserts the monitor drop; keeper mute zeros are covered by keeper session tests.
Mute zeros never trigger the silent PCM watchdog (it is disarmed while muted).
While muted during a take the page listens to a local clone of the mic only to
detect speech for the "You're muted." alert; that audio feeds a level reading,
is never sent, recorded or stored, and the clone is dropped on unmute or take stop.
The alert clears on unmute, take stop, or after 4 s of quiet.

## Progressive upload and recovery

### Decision: Long recordings roll sample-exact segments transparently with no fixed duration cap

<!-- decision
id: D-long-recording-rolling-segments
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4458 (2026-12-05): no 2-hour cap and no manual Pause/Resume required; keeper rolls sample-exact 20-minute segments behind the scenes under the 512 MiB per-segment upload cap with zero-gap landing (2 hours is the minimum automated proof floor; longer takes are bounded only by disk)
enforced-by:
- gui/web/src/record/keeper/rollingCapture.test.ts::seals an exact full segment while still recording without reserving an empty tail
- gui/web/src/record/keeper/rollingCapture.test.ts::rolls exact resampled samples, keeps the take and uploads an immutable prefix before Stop
- tests/test_benchmark_record_session.py::test_two_hour_plan_uses_normal_keeper_limits_and_recording_clock
-->

Relay never stores audio, but keeper chunks may transit the tunnel. The full-quality recording lives on each device until chunked upload and host ingest **ACK** (sha256 + byte length per chunk, then per file) and confirmed timeline landing. Audio upload is progressive per **segment**, not per sample: an audio segment's chunks are sent only after its writable closes and its metadata says `complete: true`. During an uninterrupted take the keeper rolls every 20 minutes (115,200,044 bytes including the header), without a pause or microphone restart; a full segment is eligible for upload before Stop. While capture may still write an open segment, only its durable bytes may be read or uploaded ([Decision: The durable bytes of an open segment may upload during the take](#decision-the-durable-bytes-of-an-open-segment-may-upload-during-the-take)). The audio keeper still uploads a segment only after it closes; the video keeper uploads complete 16 MiB durable parts of its open segment during the take. The assembled WAV waits in `artifacts/record/acked/` until landing copies it into `raw/` and registers clips.

A Pause, Stop, lost microphone or full length hands its file to one background finish, so the next stretch opens its file at once. Stop, Leave and the close warning wait until every file is complete. A failed finish shows its error but does not stop the file that is recording.

**Sound that is missing.** A file has no holes: when at least 1 s of sound is missing (`KEEPER_GAP_MS`: the computer slept, a call took the microphone, the audio context was closed), the file ends and the next starts where the sound comes back (`keeper/captureGap.ts`). Only the wall clock that the audio worklet stamps on each chunk counts: the context's own time stands still while suspended, and a blocked page hands over many chunks at once, whose stamps follow on each other. Clock drift up to 0.05 % never ends a file. Setting the computer's clock forward costs one extra file, in the right place.

**Where a file starts and is cut.** One rule holds for every file (`RoomStart` in `keeper/roomStart.ts`). Each snapshot dates the first sample on the room's clock (`server_time_ns` less the age of the sound), and the take's start and pauses turn that into the recording clock (`recordingMsAt` in `clock.ts`).

- A snapshot that was held up makes the sound look older than it is, so the latest start counts. It is sure once two snapshots sent at least 3 s apart (`WORDS_APART_MS`) agree within 1 s; after that it moves only when two agree on a later one. After a gap, the last snapshot from before it only confirms, since the computer's clock may have been set meanwhile.
- An ended file is finished once its start is sure and a snapshot tells of the pauses up to its end, or once the take stopped or the page closes. So one paused in its first 3 s waits for the next heartbeat.
- It is then cut where the pause during which its sound ends began, or at a Stop it overran by 1 s or more. An unsure file is never cut, and one with sound always keeps at least 1 ms, because the room keeps the highest number of segments it was told.
- When a pause that is over proves to lie in the open file (the computer woke during it), the file ends there, so only the seconds before that snapshot are off.

Chunks (30 s of PCM, the final part shorter) `POST` to a dedicated record upload route gated by `join` (not `edit`): through the tunnel to the host, or through the bucket when one is configured (staged parts are deleted after commit); neither is a backup, and nothing is stored on the relay. Audio limits: 256 parts and 512 MiB assembled per segment, 1 GiB of pending parts, 5 MiB per part. A refused upload is HTTP `400` with a path-free message and `X-Sharecut-Error-Code`; an unmarked failure is a fixed `500` logged on the host. After the file ACK a failed landing keeps `200` with `landed=false` and `land_failed=true`; sending the same final room-tone file again re-arms it and lands once more. Audio of a discarded take is refused as `take_discarded` on every way in; the page skips those files and takes the refusal as settled, and they stay on the device.

Stop shows a blocking saving panel ("Saving to project…", then "Saved to project"; host sees all participants, guest sees own) until ACK or stall. A list shows one line per segment as soon as its upload starts; a polite live region speaks a segment starting or finishing, never each chunk, and moving counts sit outside every other live region so they are never read twice. Saving resumes on the same `/rec/` link within the [recovery window](#vocabulary). An incomplete or zero-sample segment stays in OPFS for recovery. Only a validated, readable segment with confirmed audio qualifies for **Recover partial take** or the ZIP download. An incomplete segment cannot receive a file ACK and does not hold Leave. A pending segment is never uploaded automatically. A guest's Leave is held while a take runs (until the host has been gone for 60 seconds), while they record room tone, while their upload is moving, while the server has the file but this device's segment count is not known yet, and while Stop is still finalizing. Lossy host-side backup mix is **not** in the audio MVP.

**Reclaim.** After a fresh status confirms `file_ack` and `landed`, the client may delete that segment's local `.wav`. It keeps the `.json` so the segment number is never reused. It deletes only when the metadata says `complete: true` and its SHA-256 and byte length match both the local WAV and the landed host status; a mismatch, or a complete marker without a fingerprint, keeps the WAV with a download warning. A pending or unreadable record never allows a delete, even if the host row says landed. The browser checks the recording's metadata again at download time. If confirmation has changed, it withholds the affected file. Downloads hold a Web Lock that blocks reclaim and pruning, and without Web Locks nothing is removed. After three failed deletes the saving panel warns that this device's copy could not be cleared. Landing never reports `landed` for a segment whose staged WAV is missing unless its source already exists with the ACK'd SHA-256; otherwise the row is `land_failed`, so the guest keeps its copy and the host sees **Retry**. A one-hour storage headroom check (`navigator.storage.estimate()`, an [upper bound](#guest-video-files-room-for-audio), so silence doesn't mean there is room) warns but never blocks recording.

```mermaid
sequenceDiagram
  participant G as Guest
  participant H as Host
  G->>H: POST chunk (token, take, participant, segment, part_seq, sha256, bytes)
  H->>H: verify bind + sha256
  H-->>G: ack
  Note over G,H: repeat until segment final
  G->>H: POST final + file hash
  H-->>G: file_ack
  H-->>G: landed or land_failed
  Note over G,H: stall: retry/backoff; rejoin same token within 7 days
```

### Decision: The durable bytes of an open segment may upload during the take

<!-- decision
id: D-video-open-segment-durable-upload
status: accepted
date: 2026-12-18
decided-by: calebn
evidence:
- #6027 and #6026, the video editing epic (owner go, 2026-12-18): the open segment's durable bytes upload during the take, so the backlog at Stop stays short
enforced-by:
- docs-sync: recording-session
-->

This decision replaces the earlier rule of this section, "An open segment is
never read or uploaded while capture may still be writing it".

A keeper may read and upload the durable bytes of a segment that is still open:
the bytes up to `durable_len`, which the keeper records after each `flush()`.
Reads go through the writer worker that owns the segment
(`gui/web/src/record/keeper/syncWriter.worker.ts`), never through a second
handle on the file. The upload is paced to leave 20% headroom for the live
call: when whole-line uplink is supplied, the budget is `(uplink - live call
send) * 0.8`; otherwise it paces at 80% of achieved upload throughput alongside
live-call RTT and jitter monitoring rather than per-connection WebRTC estimates
(never stalling at zero while call latency and jitter are healthy). The budget
halves when the round trip rises more than 100 ms over its baseline or jitter
passes 30 ms for 2 s, and it grows back by 10% every 5 s. Video upload never
delays audio capture or audio upload.

The video keeper ([video-editing.md](video-editing.md#local-recording)) uploads
complete 16 MiB durable parts of its open segment during the take (#7357): it
presigns without `sha256` while open (leaving `video-{n}.json` at `open`),
paces part dispatch under the live-call budget, and once the segment seals
re-presigns with the final SHA-256 and uploads any trailing or truncated tail
part before `complete`. The audio keeper still uploads a segment only after it
closes. Uploading during the take keeps the backlog after Stop short, and the
bucket already holds most of the take if the device loses its copy.

**Browser video keeper files.** Each segment file is a playable MP4 on its own.

- **Header.** `MediaRecorder` writes the MP4 header (`ftyp` and `moov`) once, so
  `keeper/fmp4.ts` splits it from the media, and the keeper writes it at the
  start of every segment (first, five-minute cap, rung change).
- **Times.** Fragment starts and lengths come from the MP4 boxes (`tfdt` and
  `trun`), not from the blob `timecode`, and the header counts as no time. A
  browser emits one fragment per keyframe, whatever the 2 s timeslice asks, so
  the recorder also asks for a keyframe every 2 s
  (`videoKeyFrameIntervalDuration`). Chrome then gives fragments of about 2 s,
  the first ones about 4 s after the start (with its own interval and a 20 fps
  camera: 5 s and 10 s). A browser that ignores the option keeps its own
  interval. A recording that is not fragmented MP4 reports an error instead of
  saving unplayable bytes.
- **Written in a worker.** Like audio, a segment is written in place through a sync access handle in a dedicated worker, separate from audio's so a slow video write never delays audio. Each fragment is written and flushed once, so a 5 minute segment of 375 MB costs the disk about 375 MB; a `createWritable()` for each 2 s fragment would copy the file every time and cost about 28 GB, so it is used only where the worker is unavailable and the browser has it. Safari before 26 has none, and a page there has no sync access handle either; without both, only audio is recorded and the page says so. The file is let go when its segment closes, so the page can then read it for upload and remove it.
- **A file that cannot be written** is tried once more on a newly opened file. A write that found no room first [frees parts the host holds](#no-room-for-the-next-video-bytes). If it still fails, video stops, the fragments on disk are sealed and sent, and the guest reads "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on." (also said when a segment couldn't be closed or hashed at Stop).
- <a id="guest-video-files-room-for-audio"></a>**Room for audio (#6894).** `navigator.storage.estimate()` does not tell what is free: Chrome reports what the site uses plus at most 10 GiB, Safari and Firefox a share of the whole disk. It is only an upper bound, so a low number refuses or steps down video and any other number promises nothing. So the page holds the room itself: while a guest's camera is on and would be recorded it keeps a 700 MB file of random bytes, and no video starts before the file is whole. Where it doesn't fit, only audio is recorded (`storage_below_reserve`). Audio waits for none of this. Writing the file competes with audio for the disk, so it is done in the lobby and after Stop; in a running take it is written slowly and given up if it lags. An audio write that fails or comes back short removes the file and retries once, taking its room. From then on video doesn't write until the file is whole again. Video writes it again at its next write, [freeing parts the host holds](#no-room-for-the-next-video-bytes) only where it doesn't fit. Where it can't be written, video stops, seals and sends what is on disk, and the guest reads "Stopped video to protect your audio recording, because this device is almost out of space. Free some space before the next take to record video again." It does not start again in that take. The file goes when the camera is turned off, in Audio only, on a withdrawn consent (in a take only after Stop), on leaving and at room end. There is none where no worker can write in place or the browser has no Web Locks, and for the host's own camera, whose server [keeps 2 GiB free](#the-hosts-own-camera-6042). Private windows keep files in memory with a small limit, so video is usually off.
- **Never overwritten.** A segment takes the next free index, skipping one that holds bytes or a `sealed`, `sent`, `stopped` or unreadable record, or that another tab holds, so a reload, a camera restart or two tabs never overwrite earlier files. After 512 taken numbers in a row it gives up. Segment numbers can have gaps and are not always in time order; the start time places a segment.
- **K2 is off.** The WebCodecs tier stores raw encoder chunks until it has an MP4 muxer, so it is not selected. Those browsers use `MediaRecorder` (K3), or record audio only (K4). K3 tells the guest "Reduced recovery: a crash could lose about the last 10 seconds."
- **Segment records.** In a guest room that can upload, each segment on device storage has `video-{n}.json` beside its MP4: written `open`, then `sealed` with length, duration and SHA-256, then `sent` or `stopped`. It holds no URL, key, lease or token. A crash leaves the old or the new record, and resume seals a segment left `open`.

**Browser video keeper queue.** With a build that can upload, a guest (not a producer) sends each segment from one queue, one 16 MiB part at a time—starting with complete 16 MiB durable parts while the segment is still open (paced under the live-call bandwidth budget), then re-presigning with the final SHA-256 when it seals and sending any trailing bytes before `complete`. Video never delays audio: no video step starts while audio is uploading, and an audio upload that starts during one aborts it, to be redone without spending a retry. A retry sends only the parts the store lacks. A segment the host refuses for consent is held by itself. A `Retry-After` pauses all of this device's video uploads. The host's page instead [writes into the project](#the-hosts-own-camera-6042).

- **Takes.** Queued, running and failed uploads carry over into the next take; disabling or unmounting the video keeper, or a change of session or participant, cancels them.
- **Clock.** A segment's start and end are on the take recording clock (pauses excluded), read when capture starts. The recorder needs a while for its first picture, so the first piece corrects the start by at most a second; the [sync sound](#the-sync-sound-in-a-cameras-file-6040) is exact.
- **A pause heard late.** A page that was offline records on after a pause, Stop, Decline or removal. Like the audio, the camera is cut back once it hears of it, so at most one 2 s fragment goes past. What a longer time offline had already sealed stays in the file but landing ends each segment at the pause or Stop. A segment that recorded through a whole pause unheard keeps it, as its audio does ([below](#a-pause-the-page-never-heard-of-6040)).
- **Memory fallback.** Without device storage the segment exists only in the page: the panel reads "not saved to device" and asks to keep the page open.
- **While video is unsent**, a guest whose audio is saved does not read Saved: the pill reads `Saving · N%` while video sends or waits, and `Recording ended.` while held, stopped or not yet checked. The dock takes the place of Mute and Comments with `Saving video · N% · keep this page open`, `Video not sent yet · keep this page open` (held, or queued offline), `Video not sent · still on this device` (host not set up to receive video) or `Video couldn't be sent · let {host} know` (stopped); while a piece exists only in the page, the last two read `Video only on this page · keep it open` / `· let {host} know`. Offline, the panel says "Your video sends when you're back online." Held, on-device and stopped lines are spoken politely. A [sent piece marked as not added](#a-sent-piece-the-host-could-not-add) adds `Video not in the project yet · still on this device`. Leave stays available when only video is left, and asks first while video is sending or waiting, is held for any reason other than a host not set up for video, or exists only on the page. Leaving or End room stops sending. The guest can [save a copy](#saving-a-copy-of-unsent-video) of each piece.
- **Bucket origin.** The browser sends parts straight to the bucket, so the page's `connect-src` must allow its origin: Studio's own policy allows only itself and loopback. Through a relay the guest policy allows the relay, the store origins the host declares and the relay accepts, and `PODCAST_RELAY_CSP_CONNECT_SRC`; under `PODCAST_RELAY_CSP_ENFORCE=1` it blocks other origins, otherwise it is report-only ([Guest page headers](host-online-relay.md#guest-page-headers)).

### Saving a copy of unsent video

A guest whose video has not reached the host, or reached it but could not be added to the project, can take each piece off the browser as an MP4.

- **Where.** In the room, under the send row, between and after takes, never while a take is recording or paused. It opens by itself the first time the send is held or stopped, or a [sent piece could not be added](#a-sent-piece-the-host-could-not-add); the left and session-ended covers show it open, and the recovery page shows it in every phase. That page sends no video, so it reads Audio saved to project (not Saved to project) until a clean read finds no video, and keeps reading that until a reload once it has listed a piece.
- **Dead link.** "This link doesn't open a room" (Studio refuses the link) and the relay's "Studio not open yet" page (an ended link through online sharing) know no session, so they list the pieces of every session and participant stored for the site (`Recording N` numbers when more than one) and say they cannot send video ("A recovery link sends audio only, so it can't send this video. Save a copy of each part below and send the files to the host."; the relay page: "This page can't send video. Save a copy of each part below and send the files to the host."). A browser that heard the host removed them is told that instead ([Removed guests](#removed-guests-6521)).
- **What is offered.** Every unsent piece on the device except discarded ones, and every sent piece marked as not added. A piece still being written reads "Finishing this part…". Saving a copy never writes or deletes a record or MP4 and changes nothing about what is sent. The copy is the recorded length, or the whole file when there is no usable record ("may end early"); its sound is the [sync sound](#the-sync-sound-in-a-cameras-file-6040), so the host imports it as a new video and lines it up by its sound. A piece or folder that can't be read leaves the rest of the list and shows that not everything was read, with **Check again**.
- **Handover.** The share sheet on a touch device that can share the file, otherwise a download. The browser doesn't say when a download finished, so nothing says the video was saved. Each copy needs free space of its own. A piece is held (read lock) for 5 minutes plus 1 s per 5 MB, so [freeing](#freeing-the-guests-video-copy) waits. Buttons are at least 44 px on touch.
- **Limits.** Video held only on the page has no copy button, because building a copy in memory could get the tab killed and lose the only copy. A removed guest's reloaded page offers no video until it has the session from their files. A piece whose `sent` record failed to write, and a part a removed guest's page sent whole (no `sent` record), are offered although sent.

### A sent piece the host could not add

A piece the host holds but failed to place reads `land_failed`. The host tries it again once in each later run of Studio that serves the project, three tries in all, and the guest is not told how many are left, so the room page treats the piece as not in the project until a status check reads `landed`.

- **Device record and wording.** The page marks the piece `unplaced`, so a reload, the recovery page, the dead-link cover and the relay page still offer it; only a live room page changes the mark. Its row ends "sent, not in the project yet", the list is headed "Video to save from this device (N parts)", and, once nothing else is sent, held or stopped, the panel reads "Some of your video was sent but isn't in the project yet. It is still on this device." No page that reads the mark says it can close. Once placed, a row says "This part has been sent."
- **Kept.** A marked piece stays unless [the device runs out of room](#no-room-for-the-next-video-bytes). A marked piece of a removed guest counts as video not saved.
- **Limit.** Only a live room page learns of a failure or a later placement (on connect, at Stop and every 60 s), so before such a check the room can read "Your video has been sent." for a piece the host has not placed yet. A guest who closed the page before it learned of the failure is offered no copy elsewhere, and other pages may still list a piece placed since (an extra copy, not a lost one). The file stays on the device unless it was [removed for room](#no-room-for-the-next-video-bytes). A piece held only on the page gets no mark and no warning.

### Freeing the guest's video copy

A recorded guest's browser deletes a video segment's MP4 without asking, once the host's project holds those bytes, or earlier when [the device has no room](#no-room-for-the-next-video-bytes). It is the only code that deletes a video file. The `video-{n}.json` stays, so the number is not used again.

- **When.** After a status check, only while the room is stopped (a take that starts stops the work). Only a video write with [no room](#no-room-for-the-next-video-bytes) removes one sooner.
- **Checks.** The status row says `landed` and `kept` with the SHA-256 and byte length the device recorded; under the segment's lock the record says `sent` for the same take, digest and length, and the file, hashed again, matches; the browser then asks the host a second time, checks the file's size and modified time have not moved, and removes it. A check that fails keeps the file (a mismatch is left alone until reload; a busy lock or failed request retries). A browser without Web Locks never deletes.
- **What safe means.** Just before the delete, the host's project refers to a file with exactly the bytes this device sent, and the device file is exactly those bytes. The host's digest is cached against the file's size, times and inode, so disk damage that changes none of them is not seen. It does not prove a backup, a picture that decodes, or a disk that lasts. The bucket copy is already gone, so the host's disk may hold the only copy.
- **Host undo or discard.** An Undo after the delete takes the video out of the project and leaves its file under `media/video_segments/`; Redo puts it back until the host makes another edit. Discard take leaves the file there too.
- **Files that stay.** The checks need the guest's page in the room with a live join link, so a guest who leaves, or a host who ends the room, before the video has landed leaves on the device what was not [removed for room](#no-room-for-the-next-video-bytes), as do other sessions' segments, refused or discarded ones, records that fail the check and files whose length differs from what was sent. With two tabs as one guest, one can free a file the other still lists as unsent until reload.

#### No room for the next video bytes

Only a video write that fails for room (`QuotaExceededError`, or a short write) frees anything sooner, in a take as well. `navigator.storage.estimate()` never does.

- **What is freed.** The oldest sent part that the status row marks `on_host` with the SHA-256 and byte length the device recorded: this computer saved it, read it back against that digest, and the file has the same size and modified time since. It need not be on the timeline. Every other check of the list above applies: the lock, the `sent` record, the hash of the device file, the second question to the host, the unchanged file. One part at a time, and the failed write is done again, from memory, with what was written since the last flush; more are freed only while it still finds no room.
- **After audio took its room.** Audio goes first as on any full disk ([room for audio](#guest-video-files-room-for-audio)), and its write waits for none of this. At its next write video writes audio's file again, and no video is written until it is whole; audio can take it half written. Only where that finds no room is a held part freed, then the file tried again: one part at a time, at most three. It stops at once when the camera has gone off, when the file can't be written for another reason (in a running take, a step over a second), or when the host doesn't answer. So parts can be freed and video still stop.
- **When nothing more is freed.** No part is `on_host` and passes the checks, the page is not connected to the room, the host doesn't answer within 15 s, or the browser has no Web Locks. Video then stops as it does on a full device, and no unchecked part goes.
- **What it risks.** The host's disk may hold the only copy of a freed part before it is on the timeline. Discard take leaves that file on the host, listed for it to add or delete. A freed part is never sent again, and is not said to be on the device. After Stop, and until the project holds it, the guest's camera panel reads that the host's computer has the video; once the page hears that the host can't use a freed part any more, it says that instead, or that the take was discarded. Even if a part landed earlier, the page checks whether the host still has the matching bytes. If the host has lost them, the page no longer says Saved or invites the guest to close it. The dock reads "Some of your video is lost · let {host} know" and the covers say what was lost. After a reload the page reads as unchecked until the host has answered for each freed part.
- **Limits.** Only parts of this room's session and this person are asked about. The part being recorded is never freed. A part closes after 5 minutes at the latest, and can be freed once the host has saved it. The write waits while a part is hashed, with the camera's next pictures in memory. Under a browser quota cut in Chromium, which takes room for a file in large steps, an audio write is the first to fail, so audio's room is taken and written again (`e2e-video-upload/full-disk-held-video.spec.ts`). The file is 700 MB in use and 8 MB in that test, and writing it again in a running take is given up if a step takes over a second. Not tried on a really full disk, in Safari or in Firefox.

#### Decision: Guest recordings are kept safe, and declined video is never kept

<!-- decision
id: D-guest-video-kept-until-host-has-it
status: accepted
date: 2026-12-26
decided-by: calebn
evidence:
- #6521
- #7504
- Owner delegated the call: "If that's obvious do that"
- #6531
- Owner delegated the call: "go with that"
- decided 2026-12-21: declined video never kept
- #6761
- Owner chose "Hide it, recoverable"
- decided 2026-12-24: removed guest and missed pause audio
enforced-by:
- gui/web/src/record/keeper/videoSegmentReclaim.test.ts::removes exactly the MP4, under the segment lock, once
- tests/test_record_video_landing_worker.py::test_discarding_a_take_keeps_the_video_that_was_saved_here
- tests/test_record_video_landing_worker.py::test_a_discarded_takes_video_can_be_deleted_but_not_added
- tests/test_record_video_landing_worker.py::test_video_that_overlaps_a_declined_span_is_refused_and_purged
- tests/test_record_video_landing_worker.py::test_video_before_a_decline_and_after_the_next_accept_lands
- tests/test_record_removed_send.py::test_a_segment_ending_at_the_cut_is_accepted
- tests/test_record_landing_pause_trim.py::test_pause_and_resume_both_missed_leaves_the_pause_out
- tests/test_off_record_words.py::test_paused_words_stay_out_after_a_new_transcription
-->

A guest's browser keeps its video until the host's project holds it. When the
device runs out of room, only parts the host has saved and checked are freed.
Discarding a take keeps video already on the host, with a button to delete it.
Video from a span the guest had declined is never kept, even if the guest
accepts again later. A removed guest can still send what they recorded before
the removal. Audio a disconnected guest recorded while the host was paused is
kept off the timeline and out of transcripts, search and exports, but stays
recoverable.

### The sync sound in a camera's file (#6040)

The take's clock says about when a camera started, not when its first picture was taken: camera and encoder need tens to hundreds of milliseconds, another time after each pause. Lips are visibly off from about 45 ms on. So each camera records the person's own sound beside its picture, and landing puts the picture where that sound is in their full-quality recording.

- **Page.** The recorder gets one mono track from an audio context of its own for as long as it runs, because a recorder ends when its tracks change. The microphone stream the audio keeper records is connected to it only while the keeper takes it (not while muted, paused or not agreed to), and it is silent then. A few milliseconds from just before a mute, and what was said until the page heard of a pause, can be in the camera's file and not in the recording. The keeper's own graph has no added node, so nothing here can reach the audio recording. Where the context doesn't run within a second, no sound codec works in MP4, or the recorder fails before its first piece, the picture is recorded alone.
- **When it stalls.** Chromium and WebKit hold the picture back or squeeze it when a recorder's sound delivers nothing, so when the context is closed or hasn't run for 4 s, or the recorder has sent nothing for 16 s, the page starts a new recorder with the picture alone, in a new segment with its own place on the clock. A busy computer isn't a stall: the first picture reaches the page after 4 to 6 s and later ones 2 to 6 s apart with nothing wrong. A false alarm costs the sound that lines the picture up and cuts the file in two; a late one costs little, because Chromium keeps the pictures of a stopped sound and writes them when the recorder stops.
- **Codec.** Opus at 64 kbps (half a megabyte a minute), which every Chromium can encode, and AAC where a browser has no Opus in MP4.
- **Landing.** The worker compares the file's sound with the landed WAV, up to 1.5 s around the clock's place: a ring tone or a hum comes back, and further away it would be found at another place. A match gives the sync row the method `audio`; silence, another sound, no sound, damage or any error keeps the clock's place (`ledger`). The file's own times count, not the decoder's, since FFmpeg drops the Opus lead-in (up to 80 ms) and closes gaps where the browser lost sound, which would put the sound that much too early. A busy computer loses a few milliseconds now and then (windows of 2 s tell jumps from 3 ms on); the picture follows once jumps add up to 10 ms, so the automatic cut isn't disturbed by each. In the first and the last 2 s of a file one can be missed, a loss of 0.3 s or more in the first and the last 3.5 s.
- **One recorder, one shift.** Segments cut from one recorder are off by the same time, so a segment that can't be heard takes a neighbour's shift; drift between two clocks (up to 300 ppm) is closed, and what someone placed by hand stays.
- **It is never heard.** Mix, export, previews, review links, clean-up and transcripts read tracks and their recordings, never a camera's file, and the project doesn't list the file as having sound.

Chromium's MP4 starts both tracks at zero, though the first sound and the first picture can be up to a frame apart, so the picture can be off by about that. Not tried yet with a real camera, in WebKit or in the desktop apps. `e2e-video-upload/camera-sync.spec.ts` measures it with a page that flashes and beeps: closely for the sound in the file, which is what Studio lines up, and loosely for the flashes, since that page's camera is late itself.

### A pause the page never heard of (#6040)

A guest drops out, the host pauses and resumes, and the guest comes back. Their camera and microphone recorded on in one go, and each file holds the pause. The clips of the microphone leave it out, and the camera follows the microphone's file, so the picture leaves it out too.

The page states a file's start on the take's clock, which stands still in a pause. A recorder that missed one ran on, so the next files cut from it (every 5 minutes) say a start that is too late by the pause, and the page can't put them right (it may cut a file, or crash, before it hears). So the server does (`services/record/take_wall.py`), from the starts, lengths and the take's own pauses. Landing places camera and microphone files in seconds since Start with pauses included, so the picture is as far from the sound as it was in the room, and consent goes by these times too: a missed pause is no time they were recorded, so it doesn't push a file past a later Decline or removal. Not told apart: a file cut in the first 3 s of a missed pause, and a recorder started (or restarted after a stall) while still offline after a missed pause, are put wrong by the pause's length (the second errs to later, so consent never takes more for it). Audio is cut into files too, every 20 minutes, and lands where the page says ([Limit of the guarantee](#removed-guests-6521)).

### A camera file over several audio files (#6041)

A person's audio begins a new file every 20 minutes, at each resume and with another microphone; their camera begins one every 5 minutes, at other moments. A landed camera file has a sync row for each audio file of the person it was recorded beside, so its picture runs on over the join.

- **One place, several rows.** Landing picks one audio file as the lead and hears the sync sound against it; the other rows are the same measurement moved by how far apart the audio files start. Where a row is moved later, by the next segment's sound or a typed offset, those landing made go with it. An offset is shown and typed against one recording ([video-editing.md](video-editing.md)).
- **An audio file that lands later** adds its row in the same history step, so Undo and Redo take both. The video doesn't wait for it: it lands once one audio file covers more than half of it. No landing moves an existing row, so where the late file is the first to tell of a missed pause, the camera stays off by the pause beside the files after it, until synced again.
- **At the join**, where no time was cut out between two recordings (up to 0.04 s), the picture rolls on and the automatic cut doesn't change the angle there.
- **Taken back.** A recording that leaves the project takes its rows with it. **Replace** first copies the old rows to the new audio files. A segment whose only audio file is taken back has no row and no picture until one lands again, and keeps any place that sound, timecode or a person gave it for that file. An imported camera in sync with that person's audio is treated the same.
- **Not mended.** Video that landed before this keeps its one row until another file of that take lands; a repair on open would be a change nobody made, which clears what could be redone.

## Clock and landing on the timeline

Host beacons `session_start` (host wall clock + monotonic) on the existing
session/presence WS. Each keeper is tagged `session_start`, `join_offset_ms`,
`sample_rate`, `samples_written`. **Happy path:** write each segment file to
`raw/` and register its clips at
`timeline_s = take_offset_s + join_offset_ms / 1000` (`take_offset_s` starts at
the session origin, see below), **without** `ingest suggest`. A segment normally
lands as one clip of `samples_written / sample_rate` seconds.

**Legacy files containing audio recorded during a pause, or after Stop.** A guest or host who was cut
off when the host paused or stopped keeps recording on their own device. Landing
checks each segment against the take's pause log (`on_record_spans`): audio a
disconnected guest recorded during a pause is left off the timeline but kept in
the file. If the segment also holds audio from after Resume, it lands as two
clips of the same file, so later speech stays in time. Audio past Stop is left
off when the segment overruns the take by more than 0.5 s
(`OVERRUN_TOLERANCE_SEC`). The clips are non-destructive: dragging an edge
brings the audio back (with the default ripple trim; the two clips of a split
segment touch, so a gap-mode trim has no room). A staged (`insert` or `replace`) session holds only a
segment's first stretch, before the pause; later speech in that segment stays in
the file.

**What the hidden audio still reaches.** Transcription reads whole files, so the words are stored in the project's transcript. Readers skip a word of a record-room recording when no clip (and no pending staged take) plays more than half of it: the transcript views for host and guests, search, the agent transcript tools, glossary and precorrect passes (which neither count nor change such a word), caption and transcript exports and burned-in captions. Word positions do not change: the raw transcript read returns such a word with empty text and `suppressed`. Dragging the audio back shows the words again. Timeline audio (mix, stems, bounces, exports, pinned review links) plays clips only. The hidden audio or words are still in:

- the project folder (`raw/` recordings and video, `transcripts/`, analysis
  files under `artifacts/`), and every copy or backup of it;
- live share links that can play: the guest's player receives a compressed copy
  of the **whole** recording (the source proxy) and plays only the clips, so
  someone who saves those downloads can hear the hidden audio;
- transcript or caption files written before the audio was hidden.

Later segments are **not** padded with leading zeros in the file (that would
double-offset). In-file pad is only an optional encoding of **segment 0** when
you insist on a clip that starts at take origin.

Late-join bar (first segment of a late guest):

```text
pad_samples = round(join_offset_ms * sample_rate / 1000)
```

applies **only** when that first segment is encoded as clip@0 with leading
zeros. Default landing is clip@`join_offset_ms` with no in-file pad.

Land places clips from `session_start` and sample counts. It does **not** run `align_tracks` (no transcripts yet; bleed/VAD plans would be identity). `align_fallback` in land JSON is a **hint** to run pipeline `align_tracks` after transcribe: missing `session_start`, or a sample-count vs recording-clock error over 50 ms. Isolated dry keepers are independent close-mics, so GCC-PHAT (TDOA for a shared wideband source) is not a clock-drift meter here. Land compares every file-acked segment's on-record length to its recording-clock span, and `drift_ms` / per-row `duration_error_ms` report the largest error. A person whose audio does not overlap the reference (the host, else the earliest joiner) is unverified: `drift_ms` is `null`, which means unknown, never a fail-open 0. Takes with one recorded participant or no `session_start` skip the check. GCC-PHAT's 0.25 peak-to-sidelobe gate over ±1 s at 8 kHz on a 60 s window is a constant-lag helper for shared-source tests, not rate-offset coverage (~50 ppm is ~3 ms in 60 s). Users expect "stop → tracks on the timeline," not a 20-minute align workshop.

### Decision: Show a gap when microphone timing is uncertain

<!-- decision
id: D-record-mic-timing-gap
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- #7619 owner answer, 17:00 Mountain: continue safely with a visible gap (https://github.com/calebn/sharecut-studio/issues/7619#issuecomment-8294173217)
enforcement: pending #7619
-->

Drain the microphone buffer at each mute, pause, departure or take boundary.
Keep every frame known to fall within an allowed recording interval. Discard
only frames outside that interval or whose timing or eligibility is uncertain.

If that leaves any recorded time missing, even briefly, show the gap and mark
the recording incomplete. Never invent samples to fill it. Resume in a new
segment only once capture times are reliable and the participant can record
again. Never switch inputs silently. A gap alone does not require a fresh mic
check or a new take. The existing [mute](#mute-semantics) and
[pause](#roster-changes-join-leave-rejoin-pause-takes) rules still apply.

## Roster changes: join, leave, rejoin, pause, takes

Two clocks per take: **wall offset** (`now − session_start`) and **recording clock** (`recording_ms = wall_ms − Σ(resume − pause)`). `join_offset_ms` is always recording-clock.

**The room's own clock** (`services/record/room_clock.py`). The times a room compares with each other (takes, pauses, beats, consents, removals, `server_time_ns`) come from one clock. In the lobby it follows the wall clock forward but never goes back; from the first take on it counts by itself, asleep time included, until another room replaces it or its episode closes. So correcting the computer's clock changes neither a take's length nor its pauses, and pages never drop a snapshot as older than the one they show. What it counts from is stored with the room (`clock`, never sent to a page), so a restarted Studio, the command line and an assistant's server count on alike. After the computer restarted, the room starts over from the wall clock, or from the newest time it has stored if that is later; Windows names no start of the computer, so there each process does that for itself. Leases, uploads, file times and the broker stay on the wall clock; a removal is stored in it too (`removed_clock_ms`).

Each participant gets a `participant_id` **minted by the host** at lobby entry, bound to that token and leased to one tab. Uploads of another id, or a second tab without the lease, are rejected. Rejoin on the same device with a live lease reuses the id, so audio appends to the **same** track. A new device is a new participant, but a returning person lands on their earlier track when the display name matches ([Returning people](#returning-people-which-track-a-person-lands-on)); the host can correct it before Accept. A participant's keeper within one take is a list of **segments**.

**Disconnect tree (host owns open/closed):**

| Event | Segment | Monitor / upload |
|-------|---------|------------------|
| Tunnel / host offline (mic still held) | **Stays open**; WAV keeps growing | Monitor ends; closed segments retry upload; the open one uploads once it closes |
| Tab close or lost mic | **Ends** (file frozen, upload continues) | — |
| No sound for 1 s or more (sleep, phone call, closed audio context) | **Ends**; a new segment starts where the sound comes back ([missing sound](#progressive-upload-and-recovery)) | — |
| Host pause | **Ends** for everyone | Monitor stays live |
| Host returns after ≥ `HOST_OFFLINE_PAUSE_MS` (10 s) while REC | **Forced PAUSED** (`pause_reason: "host_reconnect"` on the `PauseEntry` and live snapshot); host must Resume | Mesh closes that peer's PC and re-offers |
| Host returns within 10 s while REC | Take stays **recording** (brief WS blip) | Mesh re-offers |
| Host returns while already PAUSED | Stay paused; do **not** stack a second pause | Mesh re-offers |
| Socket drops, page stays open | Segment stays open | — |
| Rejoin from a reloaded or new page | **New** segment at current recording-clock `join_offset_ms` | — |

From `paused`, host-offline writes **no** PCM (clock is frozen); both PAUSED
and host-offline copy may show. Landing places each segment's clips on
that participant's track from `join_offset_ms`. No trailing pad.

**Grace after the last socket closes.** A producer is held 5 s before they leave; a recorded person for 30 s once their recording is at stake (they have accepted, or took part in any take), otherwise 5 s. Meanwhile `connected` stays true, the seat is held and a lobby guest stops blocking Start once the 5 s pass. A guest reading the Join sheet is never dropped. A phone guest who leaves the browser to allow the microphone and loses the socket for more than 5 s rejoins as the same person, or reads "The room is full". While held, a person at stake shows at 50% with "Reconnecting…"; then their tile reads Left if they took part in a take and is removed if not. **Leave** closes with code 4100, which skips the hold; the relay passes that code to the host, and no other code a guest sends. Only a successful Join cancels the pending Leave. The host's own close, a removal or a new room act at once, and a clean Studio shutdown applies each pending Leave.

**Microphone loss** is distinct from an intentional stop: the browser `ended` event freezes the current keeper segment. The page tries one silent re-acquire 500 ms later with the same constraints; a second `ended` inside 30 s, a refusal, a muted or ended new track, or no answer in 10 s raises the persistent alert "Your mic stopped." with **Reconnect mic**. The 10 s bound applies only while permission reads `granted`, so it never cuts short a prompt waiting on the person; it reads "The microphone didn't respond. Close other apps using it, then try again." A request under an unread or `prompt` permission is never timed out. Retry is explicit, never an unbounded loop; a browser prompt left unanswered for 10 s gets one real **Retry**. If a saved or selected device is missing, the page opens the default input, the Join sheet says "Your saved microphone isn't available, so the default input is in use.", and the saved id is kept out of storage until it opens again or the guest picks another. Blocked permission never falls back. A successful reacquisition opens the next segment at the current recording-clock offset. While a take runs the host sees the alert in the room and, off the Record stage, a Record badge. After Stop it clears. `window.__SHARECUT_MIC_LOG` holds the last 100 mic events for Safari Web Inspector.

**Screen wake lock.** While a person records locally, and through a pause, the page holds a screen wake lock (`useScreenWakeLock`), with or without a camera, and asks again when it becomes visible. A browser without the API records as before.

**Silent PCM watchdog.** A live track can still deliver nothing (suspended `AudioContext`, hardware mute, dead device). While local capture is active and unmuted, a tap that has not attached after 10 s, or about 5 s of no sample above 2^-24, shows "No sound is reaching the recorder." with **Check mic** (host and guest; no dismiss). It clears on real audio or a successful check, and a re-alarm after a check adds "Still no audio". Pause, mute and normal quiet never trigger it; a throttled or slept tab restarts the window. Limitation: a dead input with constant DC offset or dither above 2^-24 is not detected. Safari's `interrupted` state (a phone call, another app holding audio) fails Check mic.

A host whose microphone is denied or unavailable when a take begins sees recovery copy with Retry; retry never deletes a segment. An empty, zero-sample WAV cannot be acknowledged. If the host joined the take but never recorded, More says "Nothing was recorded on this device for take N."

```mermaid
sequenceDiagram
  participant B as Guest B
  participant H as Host
  Note over B,H: take 1 recording
  B-->>H: drop at T+300s (segment 0 ends)
  B->>H: rejoin at T+340s (same participant_id)
  Note over B: segment 1 join_offset_ms = 340000
  Note over H: landing: two clips on B's one track
```

**Pause / Resume is host-only.** Pause ends every keeper's segment while the monitor **keeps running**, so people can talk off the record; Resume starts a new segment at the recording-clock value. Paused time **collapses** on the timeline (no gap, no zeros). No re-consent on resume; a guest who arrives during a pause consents and starts on resume. A connected client discards audio captured while paused. One that was cut off and did not can still upload it: landing leaves it off the timeline but keeps it in the file, which is not the same as discarding it ([Clock and landing](#clock-and-landing-on-the-timeline)). Audio missed after resume is a documented gap.

```mermaid
sequenceDiagram
  participant H as Host
  participant A as Guest A
  H->>A: pause wall_ms=600000 (recording 600s)
  Note over A: segment 0 ends; monitor still live; PAUSED
  H->>A: resume wall_ms=900000
  Note over A: segment 1 join_offset_ms = 600000
  Note over H: clips abut at 600s; no gap, no zeros
```
**Stop → Start again = takes.** Each take has its own `session_start`, `pauses[]` and roster. Start may begin take N+1 without re-consent for anyone already consented while take N is still uploading. Takes append **sequentially** with a fixed **2 s** gap (`take_gap_ms`, host-editable later), tracks = union of participants; one absent from a take has no clip there. Deleting a take before landing is refused while its upload is unfinished; otherwise a tombstone aborts the upload and voids ACK. A device copy is cleared only after ACK **and** confirmed landing. Same-room retakes are not auto-spliced; that is an edit.

Peer add/remove renegotiates only the affected connections, ramping the mix-minus input over **≤ 20 ms** (test bar MM8). Others' keepers are never touched by a roster change or by Pause/Resume. Roles are frozen **on the token** for the take: a producer who wants to be recorded waits for Stop and opens the **guest** link.

When the room's recorded cap is reached (host included; 4 browser to browser, 10 through a media server), the next guest sees a **full room** page (copy in [Join sheet, consent, room](#join-sheet-consent-room); no `getUserMedia` prompt), as does a 3rd producer. The host has no control for either cap; the recorded one follows whether a media server is configured when the room opens. A participant who **declines** (**Not now**) sees the room under a dim scrim "You're not being recorded.", also before the page has reached the room and across a lobby or stopped reconnect; **Join recording** works only while the room waits for a take ("You can join after this take."), and the host may re-invite them as a **producer**.

| | Mute | Pause | Stop / Start |
|--|------|-------|--------------|
| Who | Per person | Host, everyone | Host, new take |
| Clock | Runs | Recording clock freezes | New `session_start` |
| Bytes written | Zeros for the span | None during pause | Previous take finalised |
| Monitor | Send stops for that person | Stays live | Stays live |
| Status pill | Muted tile and alert | `Paused · m:ss` on every client | Saving, then `m:ss · Take N+1` |
| Timeline | Continuous file; zeros | Clips abut (paused time collapses) | Sequential takes + 2 s gap |

### Same names

`display_name` stays what the person typed, and name matching reads only it. A later person who goes by a name already taken, compared like track matching (no case, accents or extra spaces), is shown as "Ava (2)", "Ava (3)" and so on. The server derives this as `display_label` on each room snapshot and session list row, only when it differs from `display_name`; it is never stored. Numbers follow who took the name first (`named_wall_ms`, stored, set when a person joins or changes their name, falling back to `joined_wall_ms`), not who joined first, so a guest who names themselves late takes no one's place. Every roster row counts, including someone who left or was removed, so a number does not move when an earlier person drops, rejoins or is removed; it can move down only when an earlier person renames away. A numbered name somebody typed themselves is never given out twice ("Ava (2)" typed after it was given out reads "Ava (2) (2)"). Tiles, the listener row, spoken roster lines, host notices, Takes, Start blockers, comment authors in the room's Notes rail, new track labels and an ended session's removed-person rows use the label. A tile keeps the "(2)" out of the truncated name. The Join sheet predicts it: "Ava is already here. You'll show as Ava (2)."

## Metering and clipping

**Sample peak only** (#174). ShareCut does not oversample or detect inter-sample (true) peaks; the -1 dBFS threshold is headroom for overs the meter cannot see. One threshold drives the live clip indicator, the encoder's clip regions, the room alert and tile badge, the take's jump to its first clipped span and the timeline flags.

**Own mic only.** Each recorded person sees only their own meter; remote meters are out of scope, and other people's tiles light from the monitor graph's own analysers, not anything sent over the wire. The host's tiles also show each guest's clip count for the take, appearing as segments upload, not live. Producers have no meter and no clipping alert.

**Person tiles.** Every tile rings its avatar in the person's own colour, the ring's thickness following the level (3 px at silence, 8 px at peak); the colour never changes and accent is not used, because accent means selection. The host's tile carries a small Record glyph and says "host" in its accessible name; an away person keeps the glyph with a dimmed ring so away does not read as live. A recorded guest who accepted and is not wearing headphones has a crossed-out headphones glyph and "not wearing headphones" (seen by the host, producers and that guest's own tile; a display choice, not a privacy boundary).

**Live media the page can't hear.** A page that won't hear an end-to-end encrypted room (link without keys, or a browser that can't encrypt) says so on the Join sheet before Join, says they can still record (not on a producer's), and what to do (ask for the link again, or update or switch to a current Chrome, Edge, Firefox or Safari). Join still records. The host is told: for an out-of-date link "Maya can't hear the room: their link is out of date. Copy it from Invite and send it again."; for a page that reports it can't hear, "Maya can't hear the room: their browser can't encrypt live audio. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari." or "Maya can't hear the room: their link is incomplete. Copy it from Invite and send it again."; for a browser that refuses to encrypt a track in the room, "Live audio or video with Maya stopped: their browser couldn't encrypt it. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari." A producer's copy leaves out "They can still record." Each has a tile glyph with the same words and a Record badge dot away from the stage, and clears when the problem does.

The meter is on the Join sheet's microphone row, the person's own room tile and the host Record stage (the room-full Cover never calls `getUserMedia`, so it has no meter).

**Two signal paths.** The *monitor path* drives the visible meter and its latching clip indicator and stores nothing. The *encode path* is authoritative: it records segment-relative clip regions (merged under 1 s apart, capped at 100 per segment, then `clippingTruncated`), sends them with the final part, and landing writes them to `SourceRecording.clipping_regions`; `list_clips` intersects them with each clip window so they follow cuts and moves, and labels a clip's last flag "later clipping not recorded" when truncated. The spans are untrusted client metadata and only drive UI flags; do not use them to drive audio edits without re-checking the audio.

**Where clipping shows.** While a take records and clipping has been seen, the own tile shows a badge. The alert "You're clipping. Move back a little." comes only after the third clipped span of the take starts within 30 s of the first of those three; one or two, or three spread further, show the badge but no alert. "You're muted." shows only after 10 s of accumulated speech while muted during a take (speech starts at -45 dBFS, holds to -50 dBFS plus 400 ms; 4 s of quiet, unmute or take stop resets; a throttled tab credits nothing). The Join sheet shows a clip indicator. A landed take's Takes tray row jumps (Hear) to the earliest clipped span of anyone, disabled until the take lands, and the timeline shows a `clipping` marker lane and a red tint.

**Post-take summary.** After Stop, a take row in the Takes tray names who clipped and how often ("Jon clipped 3 times"), and the expanded row lists the times ("Saved · Clipped 3 times · 02:14, 05:40, 09:02", plus "later clipping not recorded" at the cap). A clean take says nothing. Nothing is held in component state, so it survives a reload during Saving. The host reads everyone's spans from the upload status rows (its own from the device at once; a guest's once that segment is acknowledged). A guest sees only their own, in a Takes tab of the Comments rail once one of their takes clipped, with no Hear. Until a Takes tab exists the rail is named "Comments"; with one, "Comments and takes".

**Limitations.** Recovered crash segments, older clients and consolidated sources carry no regions. A truncated clip with no flag in its window has no timeline cue (only `list_clips` reports it).

## Room-tone countdown

Host-only `RoomToneCountdown` tells every client "capture room tone now" (`POST /api/record/command`, `podcast record room-tone`, `record_room_tone_tool`, command `record.roomTone`; a guest sending it gets `forbidden`).

| Rule | Behavior |
|------|----------|
| When | `lobby` or `stopped`. During `recording` or `paused` it is refused with "Stop the take first". |
| Blockers | Also refused while the Quiet please countdown runs ("Quiet please is counting down"); otherwise only when `start_blockers` holds `no_recorder` (nothing to capture). `consent_pending` does not block. |
| Rounds | Each call sets `room_tone` to `{round, requested_wall_ms, duration_ms: 60000, participant_ids}` and bumps `round`; redo is allowed any time in `lobby`/`stopped`. |
| `participant_ids` | Consented recorded participants at request time (`take_consented_participant_ids`). Informational only: the room-tone upload still checks the participant's current consent. |
| Start | Unchanged and legal during the countdown. The command touches no take, clock, `start_blockers`, upload or landing. |
| Old snapshots | `room_tone` is optional (`null` when absent), so rows written before this command load unchanged. |

`countdown_left_ms` is derived from the server clock and never stored. Each named, consenting device that can capture records one minute, the host too with the mic on and no existing bed in the room. Capture starts only when this device and the host's upload status both say the bed is missing. A late join or reload does not start a capture (#2490), expired or repeated rounds do not, and a capture in progress keeps running. **Record 1 minute of room tone** in Devices replaces the host's bed. A round never starts a take, and a capture in flight is cancelled when a take starts. A replacement replaces that participant's acknowledged upload; if the old bed was already in the project, the next land registers the new one. A round with no Start lands with the next land. The host refuses a room-tone upload above 70 s (`ROOM_TONE_MAX_DURATION_SEC`). A build older than this command cannot replay it from the log.

### Decision: Each mic records 60 seconds of room tone, late guests included

<!-- decision
id: D-room-tone-60-seconds
status: accepted
date: 2026-11-05
decided-by: calebn
evidence:
- #2716
- Owner: "60 seconds was normal in other apps so we can find the quietest segment inside of that"
- #2490
- Owner: "make sure the room tone gets delivered in the same state as those who join on time"
- decided 2026-10-27: room tone late guests
enforced-by:
- tests/test_record_cli.py::test_record_room_tone_cli_and_mcp_announce_a_round
- tests/test_record_late_room_tone.py::test_a_late_guests_room_tone_is_delivered_exactly_like_an_on_time_guests
-->

Each recorded mic captures a full minute, not a 3 second pre-roll, so that a
clean quiet stretch can be picked from inside it. A guest who joins after the
room-tone round is still asked to record it, and it is delivered in the same
state as an on-time guest's.

## Quiet please pre-roll

The host's first Record of a room runs a 3 second "Quiet please" countdown that every participant sees, then starts the take; a second tap on Record starts it sooner. The host can turn it off (**More** → "Quiet please countdown", `podcast record pre-roll --on/--off`, `record_pre_roll_tool`); the choice carries into the next room. Later takes start at once. Nothing is captured during the count.

**Who times it.** The server announces, the issuing client times: there is no server timer and no backdated Start, and the take clock is the Start's apply time.

- `PreRoll` (host-only) refuses, in this order: not the first take (a discarded first take still counts), setting off ("Quiet please is off for this room"), a Start blocker, nobody accepted, a room-tone round live, or already counting. A pending guest refuses it (`record_start_waiting`) unless named in `without`, which waives a wait and never adds anyone to a take.
- `Start` is compare-and-set on `expected_take_index`, so a stale or duplicate Start is harmless. A pending person not in `without` refuses it (a guest whose browser can't use its storage isn't pending); `no_recorder` and "nobody has accepted recording" can never be skipped. While a countdown is open, a pending person who was not counted in is waived too, so someone who opens the link during the count cannot stop it, while someone counted in who has since reloaded refuses the Start and nothing records. The take roster is still only people who accepted; a skipped guest who accepts mid-take is added from that moment.
- Only the tab that sent `PreRoll` times it; a reloaded or second tab never starts a take on its own. A refusal at zero reads "Ava needs to join again, so the take didn't start.", or "The countdown ended before the take could start. Press Record again." If the host tab closes mid-count no take starts.
- One announcement speaks for every role: "Quiet please. Recording starts in 3 seconds." The numerals are `aria-hidden`; reduced motion swaps the numeral with no scale. The pill reads `Quiet please · 3`, `· 2`, `· 1`, then `Quiet please`; it never shows 0 or "Go".

**CLI and MCP.** The host MCP lets an assistant make and end rooms and start, resume and record room tone on its own (owner, 2026-12-24); at either agent review setting it refuses `record_discard_take_tool` ([decision](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default)). `podcast record start` and `record_start_tool` start immediately by default; `--quiet-please` (`quiet_please=true`) runs the countdown when it applies, or joins one already open. `--without ID` (repeatable, `without=[...]`) starts without a guest who has not accepted; the refusal names each pending guest with an id, and the tool description tells the agent to ask the host first. `record_state_tool` shows `pre_roll_enabled`.

### Decision: A skippable 3 second "Quiet please" countdown

<!-- decision
id: D-quiet-please-countdown
status: accepted
date: 2026-11-26
decided-by: calebn
evidence:
- #4660
- #2329
- Owner said yes to shipping it, and on 2026-11-30 approved that the off setting carries over
enforced-by:
- tests/test_record_pre_roll.py::test_control_quiet_please_waits_on_the_first_take_only
- tests/test_record_pre_roll.py::test_begin_record_session_inherits_the_setting
-->

In Studio, the whole room sees a 3 second countdown before the first take. The host can
start sooner or turn it off, and the off setting carries over to the next
room.

## Session target

In Edit and Record, replacement ranges are bounded by the project's timeline duration; a range may extend beyond the last clip if it still ends within it.

Every room has a `target`: where its session lands. `end` (default) appends; `start` puts the session at the front ([below](#sessions-that-start-the-episode)); `insert {at_sec}` and `replace {from_sec, to_sec, track_ids}` stage it as a suggestion ([Staged sessions](#staged-sessions-insert-and-replace)). Set it at mint (`POST /api/shares/record` `target`, `podcast review share --kind record --target`, `create_record_room_tool`); every mint states it (default `end`) and never inherits the previous room's. Change it with `SetTarget` (`podcast record target`, `record_target_tool`, command `record.setTarget`). Over WebSocket and HTTP the only accepted strings are `end` and `start`; CLI and MCP also parse a JSON object. A `replace` target must name tracks the episode has and end inside the timeline; an `insert` past the end lands at the end. The target is locked once any take exists, even if discarded. Guest sockets never receive it.

The session origin is, for `end`, the end of the last clip the session did not land itself plus the 2 s gap (0 s in an empty project); `start` 0; `insert` `at_sec`; `replace` `from_sec`. `end` takes follow each other with the 2 s gap, `insert` takes concatenate with no gap, and `replace` takes are alternatives that all start at `from_sec`.

### Session numbers and the history step

`name` is the host's optional name (at most 80 characters), set on the previous-session card (`SetRecordSessionName`, one undo step; host only) and shown in place of `Session N · date`. A session's number is assigned at its first land that registers a clip, so undoing that land frees it; a room that lands nothing takes none, and an imported episode is not a session, so the first recording is Session 1. The number is one past the highest stored number and past the count of other sessions on the timeline (sessions landed before numbering existed count by their clips' `rec-<session_id>-` prefix, so they can read differently once staged sessions hold numbers). Numbers are landing order, not timeline order. Each land is one undo step, titled "Added Session N" ("Added Session N at the start"), and "Added to Session N" for a later land of the same session.

### Sessions that start the episode

A `start` session lands directly, like `end`, but its clips take time 0 and everything already on the timeline moves later by its length, in the same undo step. Nothing is staged.

- **Length and moves.** The length is where the session's own clips end; takes are 2 s apart and there is no gap before the episode that follows. Each land opens only the new time, and everything moves: clips on every track (also music and other non-dialogue tracks, unlike an insert), review comments, chapters, pending approvals and other pending staged sessions, automation, edit records and bleed alignment records; transcripts are rebuilt. The session's own live comments are not moved. A second `start` session lands at 0 and moves the first.
- **Take back.** Discarding the last take, or rolling back a stale upload, shrinks the length and closes the freed tail, unless other audio sits in it. Discarding any other take is refused (`take_not_last`), because the hole would leave the next take overlapping.
- **Pending replace.** Opening time inside a range a pending replace waits to replace is refused with `pending_replace_in_the_way`; accept or skip that session first.
- **Undo** restores the project as before. Join offsets stay, so if nobody is in the room for the first seconds of a take, the session opens with that silence. A room created for insert or replace before a `start` session landed holds older seconds until it first stages.

### Use a session's room tone on request

A bed a session recorded stays in the room's upload store after it lands, so the host can give a track that bed later: **Use room tone from…** in the track Inspector (voice track, host only), `ReplaceRoomToneBed` (`replace_room_tone_bed_tool`, `podcast track room-tone replace --session S --participant P [--track T]`). Nothing swaps a recorded bed on its own through this path, and it is one undo step. Undo puts the earlier bed back with its bytes and the upload row stays `landed`. Refusals: `no_bed`, `bed_missing`, `bed_changed` (file no longer matches the recorded SHA-256), `already_current`, `no_track`, `missing_track`, `not_dialogue_track`. The session list names each person's kept bed as `room_tone: {state, track_id}` (`sending`, `saved`, `failed`, `ask`, `kept`).

### Decision: A recorded room tone is kept; a new session asks the host first

<!-- decision
id: D-recorded-room-tone-bed-asks-host
status: accepted
date: 2026-12-15
decided-by: calebn
evidence:
- #1216 owner decision, 2026-12-15: a recorded room-tone bed is never swapped silently; a later session's bed waits for the host. This reverses the 2026-10-22 "newest bed wins" default
enforced-by:
- tests/test_record_landing.py::test_later_session_room_tone_keeps_recorded_bed_and_asks
- tests/test_record_room_tone_hold.py::test_a_manually_assigned_bed_asks_like_a_recorded_one
-->

Landing treats the bed already on a track by who put it there (`bed_replace_ask` in `services/record/landing_room_tone.py`):

| The track's bed | A later session's bed |
|-----------------|-----------------------|
| none | lands |
| extracted from the episode (`room_tone_origin` set) | replaces it silently |
| recorded by this same session and person (the redo path), on the same microphone | lands, at its own content-addressed path |
| recorded by this same session and person, but on another or an unknown microphone, or whose file is gone from the project | not copied; the row is held and the host is asked |
| recorded by another session, or assigned by hand (`room_tone_origin` null) | not copied; the row is held and the host is asked |

A held row keeps `landed_ns` and `land_failed_ns` empty and sets `land_conflict_reason` to `room_tone_replace_needed` (no migration: the existing column). The host's choice sets or clears it:

| Choice | Entry points | Result |
|--------|--------------|--------|
| **Use new room tone** | `ReplaceRoomToneBed` | The bed lands, one undo step; the row is `landed`. Undo puts the earlier bed back and leaves the row `landed` (documented, not a bug); the session list then reads the bed `kept`, because the track holds another bed, and picking it again under **Use room tone from…** re-applies it without asking again. |
| **Keep current** | `KeepRoomToneBed` (`keep_room_tone_bed_tool`, `podcast track room-tone keep --session S --participant P`, GUI `track.keepRoomTone`) | The row's reason becomes `room_tone_kept`, which is terminal until the person records again. No project change and no history step, so there is nothing to undo. Refused with `no_bed` or `not_waiting`; repeating it is a no-op. |

The ask reads "Ava recorded new room tone in this session. Your current room tone stays until you choose." (the track inspector names the session) with **Use new room tone** and **Keep current**. It shows under the live room on the Record stage as soon as the held row exists, while the room is still open (the host list is read every 10 s while a room is open, and not while the tab is hidden), on that person's row of the ended session card, and in **Use room tone from…** on the track. While that guest records room tone again the row disappears (the host's list reports no room tone for them until the new take is held) and returns once the new tone is held, so a choice cannot race the write; it goes when the room ends, the host chooses, or the state is no longer `ask`. Nothing is placed until the host clicks. A land that asks (including a staged land) also toasts once and returns `room_tone_asks: [{session_id, participant_id, track_id}]`. The host's session list reports `room_tone.state` `ask` or `kept` (an unknown state shows no badge), and an ended session with an `ask` bed still owes audio (an open one does not, so it adds no recovery badge or announcement).

**Same session, same microphone.** A retake replaces silently only when both the landed bed's microphone and the new one are known and equal; the store keeps what each landed bed was recorded on, even after the guest records again. The page identifies the microphone by a hash of the session, participant and browser device id (the default input is resolved to the real device), salted so it cannot link a guest across sessions, and sends it with the final part; an unknown or different device is held like another session's bed, so bytes are never overwritten. A rotated browser device id therefore asks once when it did not need to, and never swaps silently. Accepting a staged bed reads the device of that bed's own bytes. A bed whose file has left the project also asks.

**The guest's mic prompt.** While the bed is recorded and the live stream's microphone differs, the Devices row adds "You switched microphones. Record room tone again on this one?" with **Record again** and **Keep**. A reload forgets the answer, not the bed's input.

A held or kept row is skipped by every path that would otherwise retry or fail it; a re-send of the same bed stays held and a new recording re-asks. A staged insert session's bed is gated when it lands; Accept leaves off any bed whose track has gained a recorded bed since, holding it as `ask`. A staged replace session never places room tone.

### Staged sessions (insert and replace)

A session targeting `insert` or `replace` does not land on the timeline. Land copies each recording into `raw/` and stages it in `editorial.session_suggestions[]`: no clips, tracks, comments or chapters change until **Accept**. A room-tone bed is held for Accept to register. An insert suggestion opens time and places its takes; a replace swaps its range for one take. CLI: `podcast review session-suggestions`, `accept-session-suggestion --id`, `skip-session-suggestion --id`; MCP `list_session_suggestions_tool`, `skip_session_suggestion_tool` (the host person's; an agent is refused).

- **Number and undo.** Staging is one history step ("Staged Session N"). Undo removes the sources and number; a later land stages the recordings again.
- **Discard** removes a take's staged entries; a suggestion with none left is removed, unless it was accepted (then the discard is refused, `take_already_placed`; undo the Accept first). A replace whose moved person has nothing staged left goes back to the track they covered, if it is free.
- **Skip** marks it skipped ("Skipped Session N") and keeps the sources. After Accept or Skip a land is refused (`session_suggestion_closed`) and the recordings stay un-landed: record another session.
- **Anchors.** The insert point (and a replace's two ends) follows the audio through edits (**Restore** puts a cut point back), so the Review Queue shows where it is now. Accept refuses `stale_anchor` when it can no longer be found (nothing changes: record again). An insert point at or past the end of dialogue lands at the end. Edits made while the room was recording can move the point the host saw. A second pending insert at an identical anchor is refused (`insert_anchor_taken`).
- **Accept** is one undo step ("Added Session N"): it places the clips as an `end` land would, shifts review comments, chapters, pending decisions and edit records at or after the point on dialogue tracks, and places live comments. Music, sfx, intro and outro tracks do not move; the result names those with later audio in `unmoved_track_ids`.
- **Accept a replace.** `--take N` picks a take (default: the chosen take, else the last landed). The range is removed exactly (no snapping) on every dialogue track and the take's length opened there, so later audio moves by the difference; a dialogue track the take did not record gets silence (fill it with Adjust in Edit). Comments are never dropped; chapters in one printed second keep only the latest (History Undo brings the rest back); what goes with the range is named. A comment inside the replaced range moves to its start (`clamped_comment_ids`), and one covering the whole range covers the new audio. The replaced words are archived and the placed take is not transcribed. The take's live comments land in it; other takes' comments are discarded and counted. Room-tone beds are not placed. Accept refuses `pending_edits_in_range`, `track_not_recorded`, `track_not_dialogue`, an unfinished transcript clean-up (finish or waive it), and `take_not_found`.
- **Speech hold.** If the range holds speech of a track the take did not record, Accept changes nothing and returns `cuts_other_speech`, naming each speaker with a word count and their first eight words; repeat with `--override-audio-checks` to apply it (the edit record says who overrode).
- **Hear before Accept.** `podcast review preview-session-suggestion --id [--take N] [--mode current|suggested|ab] [--pad S] [--gap S]` (`hear_session_suggestion_tool`) plays the window now and as it would be after Accept, computed by running Accept on a copy of the project. A/B (default) separates them with 0.4 s of silence; pad defaults to 1.5 s (0 to 10; gap 0 to 5). Current is the window around the place as it is; Suggested is that window after Accept, so it can be longer or shorter (`delta_s`). The reply gives each side's `start_s` and `end_s`; `wav` is the file to play for the mode (the A/B file for `ab`) and `player` is null with `--dry-run`; the side a mode does not play is null. `speech_message` is the sentence of the speech hold, null when no other speech is removed. Both sides are mixed at the same headroom trim, the project's as it is now. It changes nothing in the project's history or edits (the first preview may also write derived stems and peaks and clear `render.invalidations`) and refuses what Accept refuses.
- **Take switcher.** `podcast review session-takes --id` lists takes with length, tracks, a word snippet and whether each is acceptable; `select-session-take --id --take N` picks one (one undo step; by default an agent's call is held for the host).
- **Guests** never see staged sessions.
- **Older builds** drop `session_suggestions` on their next save, so record into insert or replace targets only with a current build.

### Returning people (which track a person lands on)

A person's recordings land on a dialogue track. The participant id is new in each room, so for every recorded participant (host and guests) the first hit wins:

| Step | Rule |
|------|------|
| Held | Their takes of this session are already staged or on the timeline: they stay on that track. |
| Host choice | The host moved or pinned them (below). Kept per session in `sync.db` (`record_track_choices`), host only. A choice for a track that has since been deleted is ignored (the message says so) and the person is worked out again. |
| Own track | A track with their participant-id slug already exists (the host keeps `p_host`). |
| Name | Exactly one existing dialogue track (or a track another pending session will create) has their display name, compared without case, accents or extra spaces, nobody else in the room has that name and no numbered namesake is in play: they are matched ("returns") and their sources are labelled with that track's label. |
| New | No track has the name, or the name is blank: a new track named after them. |
| Ambiguous | Two people in the room share a name (`duplicate_name`), or existing tracks could be either of two people (`several_tracks`: two share the name; a person called "Ava" finds a numbered track such as "Ava (2)", beside or instead of "Ava"; or a person who typed "Ava (2)" finds both "Ava" and "Ava (2)"; a number from 2 to 99 in brackets counts, so "Ava (1990)" is its own name). Nothing about a person carries across rooms, and nothing is merged: each person gets a new track, named with their [label](#same-names) so two read apart, until the host picks. |

One track never carries two people: on a collision the stronger claim (held, host choice, own track, name) keeps it and the weaker name match gets a new track, `ambiguous`. Removed people with nothing placed do not count, so a rejoiner is not flagged. Matching never moves clips already placed. Host correction, until the session is accepted (guests never see it): `podcast record tracks` / `record_tracks_tool` shows each person as `matched`, `new` or `ambiguous` with a plain message; `podcast record assign-track --participant ID --track TRACK|new` / `record_assign_track_tool` puts them on a track. Before landing it stores the choice; on a staged session it moves the staged takes, bed, speaker names and a replace's target in one undo step ("Moved <name> to <track>"). At agent review `required` an assistant's assign waits for the host. Refusals: `unknown_participant`, `unknown_track` (lists the choices), `track_taken`, `replace_target_track`, `person_removed`, `session_already_accepted`, `session_skipped`.

## Live comments

On a phone, the host opens **Comments** beneath the tiles. At enlarged text,
if half and full draw at the same height, the sheet offers the strip and full
height. See [the phone layout](gui-mobile.md#player-bar-and-edit-corner).

**Everyone** in the room can add a timeline comment **during** REC or PAUSED
(same `comment` cap and the same create path). C (host) or M (guest or producer) is that path with
`body` `"Marker"` — not a chapter marker, not a second type, not a `title`
field. Typed comments use the same path with a real `body`.

```json
{
  "id": "live-<uuid>",
  "take_index": 0,
  "recording_ms": 123400,
  "pressed_ago_ms": 0,
  "author": "p_guest_a",
  "body": "Marker"
}
```

`recording_ms` is the **host** recording clock. Clients may estimate it; the **host rewrites** it on ingest from the room's now minus `pressed_ago_ms` (worked out on the page's own clock at each send, so a wrong clock doesn't matter) + `pauses[]` / `session_start`. Everyone in the room receives every live comment. Hosts using CLI or MCP drop a marker with `podcast record marker [--body]` or `record_marker_tool`.

Comments are stored in `sync.db` until landing, keyed by a client idempotency `id`, and stay in the room's list after landing (discarding the take removes them). A session holds at most 500 unlanded; the list keeps every unlanded one and the latest 500 landed, sorted take by take with a `Take 2` divider once there is more than one. At landing (for a staged `insert` or `replace` session, at **Accept**; a replace keeps only the placed take's) each becomes a normal, undoable `review.comments[]` entry at

```text
timeline_s = take_offset_s + recording_ms / 1000
```

`take_offset_s` is as in [Session target](#session-target); edits made before a late take lands move its comments with it. Landing at the end moves no existing clip or cut; other targets do. **No lead correction.** Do not invent `TimelineComment.title` or free-form `metadata`; a later need for the raw press extends `TimelineComment`, its schema and `CommentService` first. Comments made while PAUSED land at the pause point; those of a deleted take are deleted with it. After landing they are ordinary comments ([timeline-comments.md](timeline-comments.md), skill [`podcast-timeline-comments`](../.agents/skills/podcast-timeline-comments/SKILL.md)). Pending comments queue in `record:{token}:comments` (at most 500, the oldest dropped) and are resent after a reconnect until the room lists them; the host keeps one per id.

```mermaid
sequenceDiagram
  participant G as Guest
  participant H as Host
  G->>H: comment id=… body=Marker pressed 0 ms ago
  H->>H: upsert; recording_ms from now minus the age + pauses[]
  H->>H: landing: add_comment under ProjectWorkspace.mutate() at take_offset + recording_ms
```

### Decision: Everyone with access sees every comment

<!-- decision
id: D-comments-visible-to-all
status: accepted
date: 2026-12-30
decided-by: calebn
evidence:
- owner, 2026-12-30: "I'd rather just allow anyone with access the ability to see anything"
- owner, 2026-12-30: "we don't have users and nobody has any host only comments"
enforced-by:
- tests/test_record_live_comments.py::test_everyone_with_access_sees_a_host_note
-->

Everyone who has joined the room sees every live comment, and every share link sees every comment on
the timeline. No comment is private. This replaces the #2419 default.

## Join sheet, consent, room

A guest opening a `/rec/` link sees the shared Record room with the **Join sheet** over it, titled "Join the room", or "{Names} is here" / "{Names} are here" once others are in. Its rows are **Storage** (only when the storage check has a problem), **Your name**, **Microphone** and **Headphones**. **Join and record** stays disabled and names what is still open as its reason (for example "Add your name first", "Allow your microphone first", "Put on headphones first" (on a phone, "Say if you're wearing headphones first"), "Fix storage first"). A producer sees the name row and **Join to listen** ("You'll listen and comment. You won't be recorded."). Behind a producer's sheet is the live room; once the room has counted the page as looking in the sheet adds "The room can see that someone is looking in.", announced at most once per opening. The room never names the producer who is looking, and producers have no recorded tile.

### Decision: Headphones are an honest choice on a phone

<!-- decision
id: D-headphones-honest-choice-on-phone
status: accepted
date: 2026-11-14
decided-by: calebn
evidence:
- #3834 owner decision, 2026-11-14: on a phone headphones stop being a hard gate; the guest chooses, sees a warning, and the host sees a marker; a laptop keeps the gate
enforced-by:
- gui/web/src/record/headphonesRule.test.ts::a touch laptop with a fine primary pointer
- gui/web/e2e/record-headphones.spec.ts::a phone guest joins without headphones after a choice and the host sees it until they switch
-->

The Headphones row follows the device. On a laptop or a tablet it is the single toggle
"I'm wearing headphones", and until it is on the reason reads "Put on headphones first". On a
phone it is a pair of buttons side by side, labelled "Wearing" and "Not wearing" (their
names for assistive tech are "I'm wearing headphones" and "I'm not wearing headphones"), each
at least 44 px tall, neither pressed until the guest answers; the pressed one shows a check
in place of its headphones glyph. Choosing "Not wearing" scrolls the full warning into view
on a short phone. Until the guest answers, the reason reads "Say if you're wearing headphones
first". Either answer lets **Join and record** work. "I'm not wearing headphones"
shows, under the pair, "Others may hear their own echo and be heard in your recording. Keep your
volume low." The Device sheet holds the same control, and a press applies
at once, during a take too. A phone is a device test, read once when the page opens
(`record/headphonesRule.ts`): a coarse primary pointer and a screen whose short side is over
0 and under 600 CSS px. The screen, not the window, decides, so a narrow laptop window or a
touch laptop keeps the gate, and rotating a phone does not change it. No preset comes from the
name of a connected device, because a connected headset is not a worn one.

The answer is `HeadphonesAck` on the existing wire. The page sends it only when the guest's
choice differs from what the room holds, so connecting or reloading sends nothing, and a
guest who is already joined when the page opens (a reload mid-take) starts from the room's
value. A guest still asked to join starts unanswered. A laptop guest who turns the toggle off
mid-session sends "off" like a phone guest does.
The sheet is one `Dialog` at every width: a centred card from 600 CSS px (in rem, so larger text moves the break), a bottom sheet under it; on short screens the whole sheet scrolls, otherwise consent and buttons stay pinned. It has one **Close**, and **Not now**, Escape and Close all decline (also before the page has reached the room); a press on the scrim does nothing, because consent is answered with a button. Controls are at least 44 px. First focus is the control that unblocks **Join and record**: a storage problem first, else the name field with a fine pointer (on a phone the name row, so no keyboard opens), then the next open row. A waiting action is `aria-disabled` and keeps focus.

The name is remembered on this device once the room confirms consent (or a producer presses **Join to listen**) and prefills the next room. It stays off the wire until the person acts: until then a guest shows as "Guest" (a stand-in the room never prefers over a returning person's stored name), and a producer's page looks in with `observe=1`, no name, and sends nothing. **Join to listen** sends Join on that socket; while pending the sheet reads "Joining…", after 4 s "Still connecting to the room. Choose Not now to stop trying.", and a refusal returns to **Join to listen** with the reason. **Not now** ends the look. What happens when a look is refused or closed follows [Looking in](#looking-in-on-a-room-observe1).

The `/rec` route does not wait for the host's feature list: it shows the guest skeleton ("Joining the room…", **Still loading…** with **Retry** at 4 s), then the room shell with placeholder tiles, and after 4 s "Still connecting…" with **Retry**.

Microphone permission is an **explicit grant**: nothing opens the guest's microphone until they press **Allow microphone** (or **Join recording** or **Retry**); retries, an input change and one automatic re-acquire after the track ends open it again. The sheet then shows a level with clip guidance and an input chip opening the input menu ("Can't change while a take is running." during a take). A blocked mic reads "Microphone blocked" with **How to allow**; a lost device "Your microphone isn't available." with **Retry**. A prompt unanswered for 10 s shows "Still waiting. Check your browser's permission prompt." with **Retry** (guest Join and Devices sheets only); how a real browser prompt answers a second request is a manual check, not a test. Meters measure sample peak only ([Metering and clipping](#metering-and-clipping)). Safari has no `permissions.query({name:"microphone"})`; Chromium can pre-detect `denied`.

**Join and record is the consent.** It sends `Consent {accepted: true}`; **Details** says "Recording starts when {host} starts a take and stops when the take ends. Your audio is saved on this device first, then sent to {host}'s project. Joining means you agree to be recorded." **Not now** sends `accepted: false` and leaves the room under the declined scrim; before the room is reached the page holds the decline and sends it once the Join is answered, repeating it after a lobby or stopped reconnect (where the server clears consent) but not in a recording or paused take. **Join recording** and **Join and record** always drop the held decline. Consent copy is product notice, not legal advice. The sheet appears whenever a guest has not consented, in any room state, so a late joiner can still join, except a guest reloading after Stop with an unsaved take, who sees the saving state with **Finish saving** / **Resume saving** and **Save a copy**. The encoder writes **zero bytes** until host Start. **Start** is refused until someone has accepted and, unless the host starts without them, nobody who could record is still undecided (producers don't count; the host auto-consents). It does not require room tone.

The Devices sheet's **Record room tone** stays focusable while capture is not ready and says why. A consented guest who joined after the latest round gets an alert row, "Record 1 minute of room tone" with **Record room tone** and **Skip** (lobby or stopped), which runs the same capture and upload (#2490); Skip is remembered only on that device.

Before a host can Start or a guest join, the page checks OPFS can create, write, read and remove a file (through the writer worker, else `createWritable()`; Safari ships that only from 26, so Safari and iOS 15.2+ pass without it). Failure offers **Retry storage check** ("This device can't store your full-quality recording. Check that this browser or app allows local storage, then retry."). Low headroom instead warns under the meter: "Low space on this device. Close other tabs." A browser with neither writer API shows "This browser can't record." with "Update it (on an iPhone or iPad, update iOS), or open this page in a current Chrome, Edge, Firefox or Safari.", no Retry, the button "This browser can't record", and instead of consent "Guests join by recording on their own device, so you can't join from this browser and the room won't hear you.", then "{host's first name} can see that this browser can't record." once the host is told. **Not now** there never raises the storage-failed alert (nothing was recorded or lost) and never offers **Join recording**; the bar reads "This browser can't record, so you can't join the take." ("This take is running without you. This browser can't record." while live). Any failed preflight (also Private Browsing, Lockdown Mode, a storage policy) no longer holds the host's Start: the host's tile reads 'Can't record on this device' with the alert '{name} can't record on this device, so they can't join the take and you won't hear them.' until they join, leave or are removed. A guest who rejoins needs a fresh preflight and join before Start; while waiting they can still resume saving or download. Producers need none. There is no upload-only or alternate local sink.

**In the room** a guest sees the status pill (`Waiting for {host} to start`, `Stay quiet · m:ss`, `Quiet please · 3`, `m:ss · Take N`, `Paused · m:ss`, `Saving · N%`, `Finish saving` while recoverable pre-reload audio waits for **Finish saving**, `Saved`, `m:ss · Reconnecting…` or `Paused · Reconnecting…` while this page's connection is down or an upload is in its first 30 s of retrying), tiles (reading `Finish saving` on the guest's own tile instead of `Couldn't save` while recovery is available), the Comments rail (`M` drops a marker), Mute and Leave, and one alert slot, among them "Your mic stopped." (**Reconnect mic**), "No sound is reaching the recorder." (**Check mic**), "This device couldn't save the recording.", "Saving stopped." (**Resume saving**, **Save a copy**), "We found part of your recording." (**Finish saving**), "Lost connection to the room. You're still recording on this device." ([Upload outages](#upload-outages); paused: "Lost connection to the room. Your recording is kept on this device."), "{Host} dropped. You're still recording on this device." (host left while a take is live, paused or reconnecting), "You can't hear the room. Recording is fine." (**Retry**), the encrypted-room variants "This link is incomplete, so you can't hear the room. Recording is fine. Ask the host for the link again." / "You can't hear the room in this browser. Recording is fine. To hear it, use a current Chrome, Edge, Firefox or Safari." (neutral, no action; a producer's omits "Recording is fine."; see [record-sfu.md](record-sfu.md)), "You're clipping. Move back a little." and "You're muted." Screen-reader lines announce "Recording in full quality on this device.", "Hearing the room.", joins, leaves and others' new comments.

**Leave** is held while a take runs ("You can leave after this take.") until this page has seen the host gone for 60 seconds while its own connection is up; the wait restarts when the host returns, the page's connection drops or on reload. Then Leave is open with the warning "Leaving stops recording on this device. Keep this page open so it can reach the host." (a phone shows "Leaving stops recording here. Keep this page open to send it." on the first press and needs a second within 5 seconds). Leaving mid-take finishes the segment on this device without waiting for more word from the room, and shows "Your recording didn't finish saving" with **Save my recording**, **Try saving again** and, when the cached lease is young enough, **Join again**; while the page stays open it uploads by itself once the host is back, and the host's Stop counts this guest as unsaved until then. Leave is also held while this guest's upload is moving or the segment count is not yet known ("Your recording is still saving"), while the keeper writes the take ("Your recording is still finishing") and while room tone records ("Finish or cancel the room tone first"); a failed save releases it. The device scan gives up after 5 s, is retried once after 2 s, then reads unreadable; for a guest the server has every segment of, once stopped and settled, unreadable reads "Saved" ([decision](#decision-a-saved-guest-never-reads-couldnt-save-when-the-device-scan-is-unreadable)). Once the file ACK lands the dock reads "Saved to project. You can close this page." with **Done**. In a video room this waits for the video too ([While video is unsent](#progressive-upload-and-recovery)). Covers replace the room for an invalid link, "The room is full" (**Try again**), "Invite link closed", "You left the room" (**Join again**), "Your recording didn't finish saving" and "This session has ended". What a leaving guest has at stake comes from this device, not consent.

On a landscape phone the right-edge dock fits its controls and scrolls when they need more height, first action on top. In the host's Record stage, while the dock prints why a take cannot start, Record sits beside Mute.

### Decision: Guests leave the room to end recording consent

<!-- decision
id: D-record-consent-at-join
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- #7619 owner clarification, 17:00 Mountain: “Once you consent your only option is to leave” (https://github.com/calebn/sharecut-studio/issues/7619#issuecomment-8294174361)
enforced-by:
- tests/test_record_reducer.py::test_rejoined_guest_must_consent_again_before_start
- tests/test_record_reducer.py::test_remove_participant_mid_take_revokes_upload_consent
-->

Guests consent when they join. There is no in-room consent switch. **Leave**
ends participation under the existing Leave rules, as does removal by the
host. A guest who returns follows the existing rejoin flow. Muting a mic or
pausing a take leaves consent in place. The server must still reject stale
or ineligible input.

### Upload outages

The upload poller keeps an `outage` fact for each upload pipe (`audio` today, so a video pipe can
use the same gate, `uploadOutageGate` in `record/alertGates.ts`), while the device holds a segment.

- A transient failure (no network, an abort, a timeout, or a 502, 503 or 504) is retried
  every 2 s, and nothing is raised as failed for 30 s from the first one. The guest sees
  the connection alert and the Reconnecting pill. After Stop the dock keeps its Saving line.
- Any other failure (a refusal such as a 403, another server error, or a storage error) raises "Saving stopped." at once,
  and a later network failure does not take it back.
- Once "Saving stopped." shows, the pill returns to the take clock if this page is still connected,
  while the 2 s retries continue. **Resume saving** clears the alert until the next failure is read;
  Pause, Resume and Stop leave it up.
- A status request that has no answer after 10 s is a failed pass. A part may take 60 s plus its
  size at 8 KiB/s. While a part is in flight and nothing has been acknowledged for 4 s, the
  poller also asks for status, so a silent host is noticed and a slow, moving upload is not
  called an outage. When a direct-to-storage PUT runs out of the part's time, later parts from this
  page go through the relay.
- The host page also reads status for its list of who has saved, every 2 s once the last read has
  ended, with the same 10 s limit. Its status reads skip the browser's HTTP cache, which would
  otherwise send identical requests one at a time and leave the upload pass waiting behind them.
- The recovery link page retries the same transient failures every 4 s and reads **Waiting for host
  to come online** meanwhile.
- A successful pass or a newly acknowledged part clears the outage. So does a status answer, if
  only those in-flight status requests had failed. The host's own uploads use the same 30 s.

### Decision: Not now before connect closes the sheet and queues the decline

<!-- decision
id: D-record-82
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #3834 owner card answers, 2026-11-19: Not now before connect closes the sheet into Declined and queues the Consent; a microphone prompt unanswered for about 10 s says "Still waiting. Check your browser's permission prompt." with Retry
enforced-by:
- gui/web/src/record/useGuestRoom.test.tsx::sends Consent false once, after Join, and only once the Echo has come
- gui/web/src/record/useGuestRoom.test.tsx::never sends a second false after Join recording, even once the room echoes true
- gui/web/src/record/GuestRoomApp.test.tsx::closes the sheet into the declined scrim at once, with the mic off and no frame sent
- gui/web/src/record/useMicPermission.test.ts::turns slow at 10 s and not a millisecond before, still prompting
- gui/web/e2e/record-join-edges.spec.ts::closes the sheet at once and reaches the host once the room answers
-->

**Not now** is a promise the page keeps. It closes the sheet into the declined scrim
at once and the room hears `Consent {accepted: false}` after this page's Join is
answered, even when the page had not reached the room when the guest pressed it. A guest
who changes their mind uses **Join recording** on the scrim. The microphone row of the
same sheet stops waiting silently: after 10 seconds without an answer it says "Still
waiting. Check your browser's permission prompt." and offers **Retry**. Not decided here:
a **Join and record** pressed before the page has reached the room still springs back
without a word. Deviation: only the decline is held until this socket's first Echo. A
Consent true sent before that Echo is not held, so a refused Join shows the `join_first`
error ("Still joining the room. Try again in a moment.") and clears the spinner, and the
guest presses again.
### Decision: A saved guest never reads "Couldn't save" when the device scan is unreadable

<!-- decision
id: D-record-83
status: accepted
date: 2026-11-20
decided-by: issue #3834 implementation
evidence:
- #3834 journey B: a guest whose device scan hung for 12 seconds read "Couldn't save" and "Saving stopped." although the host already held every segment
- Coordinator decision 2026-11-20: when the host already has the take, a hung scan says saved, with no failure wording
enforced-by:
- gui/web/src/record/guestTakeOutcome.test.ts::reads a device the scan could not read as saved only when the host acknowledged every segment the pass saw
- gui/web/src/record/GuestRoomApp.room.test.tsx::keeps saving while the capture is still finishing
- gui/web/src/record/GuestRoomApp.room.test.tsx::reads Saved once the server has every segment, and lets Leave go
- gui/web/src/record/GuestRoomApp.room.test.tsx::raises no storage alert once the take is saved
- gui/web/src/record/GuestCovers.test.tsx::never sends a saved guest to check their downloads
-->

When this device's own segment count cannot be read, the server's acknowledgement
still counts as saved if the last upload pass (which reads the same device store)
saw at least one segment and the server acknowledged all it saw, the take is
stopped and capture has settled. The own tile and dock read "Saved", Leave becomes
**Done**, and the covers say the recording is saved. No "Couldn't save" or "Saving
stopped." is raised for that guest, and neither is "This device couldn't save the
recording.", which is hidden only for this case: a guest whose count is readable, or
whose take is recording or paused, still sees it.
Before capture settles the guest reads "Saving…". A guest the server has not
acknowledged keeps the existing saving copy ("Saving · 0 of N") and, once they
leave, the cover "Your recording didn't finish saving"; no live state reads a
failure word from an unreadable scan. The 5 second and 2 second scan timings are
unchanged and no copy is new. Risk accepted: a hung scan can hide a device that
holds more segments than the last upload pass saw. The pass reruns every 2
seconds, and a later readable scan that finds more segments sends the guest back to
"Saving…", then "Saved", or to unsent once they have left.
### Decision: A take with no audio is never saved

<!-- decision
id: D-record-84
status: accepted
date: 2026-12-07
decided-by: issue #5675 architect judgment
evidence:
- #5675 journey B: a guest whose mic track ended before take 2 read "Saved to project. You can close this page." with nothing recorded, because the take 1 acknowledgement counted for take 2 and a header-only WAV counted as acknowledged
enforced-by:
- gui/web/src/record/upload/useRecordUpload.test.ts::does not claim an acknowledgement for a stopped take that has no segment, because an earlier take was acked
- gui/web/src/record/upload/useRecordUpload.test.ts::reports a take whose only segment is a header-only WAV as not recorded
- gui/web/src/record/guestTakeOutcome.test.ts::reports not recorded for a take with no audio on the device even though an earlier take was acknowledged
- gui/web/src/record/GuestRoomApp.room.test.tsx::tells a guest whose second take recorded nothing so, instead of Saved from the first take's acknowledgement
- gui/web/src/record/guestTakeOutcome.test.ts::reads a take whose mic stopped for part of it as partly saved, with whole seconds
- gui/web/src/record/takeCoverage.test.ts::reports a seam gap between two spans
- gui/web/src/record/takeInputs.test.ts::reads a consented person who reported no segments and sent none as not recorded
- gui/web/src/record/roomAdapters.test.ts::is incomplete once everyone else saved and a person reported no segments
- gui/web/src/record/takeCoverage.test.ts::cannot be attributed for a consent after the take stopped, which belongs to a later take
- gui/web/src/record/takeCoverage.test.ts::flags a flapping mic whose 1 s gaps add up to 3 s
- gui/web/src/record/takeCoverage.test.ts::clamps what was kept to the take when the device ran past the stop
- gui/web/src/record/guestTakeOutcome.test.ts::reports the worst take, so an unrecorded earlier take is not hidden by a good later one
- gui/web/src/record/guestTakeOutcome.test.ts::keeps an earlier partly saved take partly saved after the guest consents again for a later take
- gui/web/src/record/guestTakeOutcome.test.ts::reads a guest removed from the roster by a consent revoke as saved once their audio is acknowledged
- gui/web/src/record/guestTakeOutcome.test.ts::does not read a take as not recorded when the host holds acknowledged rows for it and the device holds none
- gui/web/src/record/guestTakeOutcome.test.ts::reads a take the host was told held nothing as not recorded when the scan was unreadable
- gui/web/src/record/guestTakeOutcome.test.ts::reads a partly kept take as partly saved when the device scan was unreadable but the host acknowledged it
- gui/web/src/record/roomAdapters.test.ts::is incomplete, a needs-you pill, once everyone's upload settled and a person kept only part
- gui/web/src/record/upload/useRecordUpload.test.ts::does not read the current take as acknowledged while an earlier take is still unsent
- gui/web/src/record/upload/useLocalKeeper.test.ts::does not carry a settled read of an earlier take over to the next take while its scan is pending
- gui/web/src/record/useMicStream.test.ts::stops a re-acquired track that comes back muted or already ended instead of leaving the mic on
- gui/web/src/record/GuestCovers.test.tsx::tells a guest whose take was saved in part how much of it is missing
- gui/web/src/record/takeCoverage.test.ts::starts at the first held span when audio exists before the consent
- gui/web/src/record/guestTakeOutcome.test.ts::reads a late joiner's full take as saved after a later consent re-stamps them
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the mic died 40 s into it and the guest consented again for the next take
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the guest consented before it and the first audio is 20 s late
- gui/web/src/record/takeCoverage.test.ts::adds the lead-in, seams and tail past 3 s as partial even when each is under 1.5 s
- gui/web/src/record/GuestCovers.test.tsx::names the lost take on the session-ended cover and offers no Join again
- gui/web/src/system/RecordDock.test.tsx::shows a lost take without a live region that mounts with its text
- gui/web/src/record/UploadStatus.test.tsx::shows an upload error rather than hiding it behind a not-recorded take
- gui/web/src/record/keeper/graph.test.ts::keeps feeding the later subscriber when an earlier one throws
- gui/web/src/record/guestTakeOutcome.test.ts::keeps a take partly saved when the guest tapped Join again after losing the mic in the same take
- gui/web/src/record/takeInputs.test.ts::keeps a take partly saved when the person tapped Join again after the mic was lost in the same take
- gui/web/src/record/guestTakeOutcome.test.ts::reads a nonzero report with no acknowledged rows and nothing on the device as lost, not saving
- gui/web/src/record/guestTakeOutcome.test.ts::does not read acknowledged host rows that hold only the header as saved
- gui/web/src/record/takeInputs.test.ts::reads acknowledged legacy rows that hold only the 44-byte header as not recorded
- gui/web/src/record/roomAdapters.test.ts::counts a person whose acknowledged rows hold only the header as not recorded
- gui/web/src/record/upload/recovery.test.ts::reads a finalized segment whose WAV is shorter than its metadata says as lost
- gui/web/src/record/upload/useRecordUpload.test.ts::reports a take whose only segment is a truncated WAV as not recorded and sends nothing
- gui/web/src/record/guestEndedOutcome.test.tsx::names every short take: the one with no audio and the earlier one that kept only part
- gui/web/src/record/guestEndedOutcome.test.tsx::never leaves a take that was never sent as saving once it cannot be sent
- gui/web/src/record/GuestCovers.test.tsx::falls back to 'the host' in a lost-take note when the host kept the default name
- gui/web/e2e/record-guest-leave.spec.ts::laptop: take 2 with no audio reads not recorded, not Saved to project
- gui/web/e2e/record-guest-leave.spec.ts::laptop: a mic that returns after a gap reads part of the take missing, not Saved to project
-->

The guest's upload progress is kept per take, and the one outcome every guest
surface reads (`ownTakeOutcome`) is the worst of the takes the guest was rostered in
(failed, then not recorded, then partly saved, then saved), so a good later take never hides an
earlier one; a take the guest is not rostered in is ignored, and a guest removed from
every roster by a consent revoke reads saved once the host holds all the audio the
device sent. A WAV that
holds no audio (header only, or a finished segment with zero samples) is lost: it adds
no segment, so it can neither block a take nor stand for a save. A take the device holds reads Saved
only when the host acknowledged all of it; while the guest still has access, every other
take the device holds must be covered too. When the take has stopped, capture has settled
and a device read that began after that finds no audio for the take, the guest reads
**Not recorded**: the dock says "Take {n} wasn't recorded on this device. Let {host}
know." with **Done** (spoken from the guest room's polite live region, which is mounted
before the line arrives, as is the partly saved line below), the own tile reads "Not recorded", the tab reads "Take not
recorded", the left cover and the session-ended cover say nothing from the take
reached the host's project (the session-ended cover offers no Join again, since access
ended), and the Takes tray lists the take as "Not recorded". None of these says Saved or "You can
close this page.". The old "No full-quality recording was captured" upload error is gone:
not recorded is an outcome, not a stalled save, so it raises no "Saving stopped." alert.
Before a take reads not recorded the server is asked too: acknowledged rows for it
(or a nonzero segment report) mean the host holds something, so the take reads from
those rows (saved, or partly saved by the same coverage function) or keeps saving, and
a device wiped or opened in another profile never claims nothing reached the host.
A device the page could not read is read from the host's rows: D-record-83 still
reads a fully acknowledged pass as saved, but a hole in those rows reads partly saved,
and a take the host was told held nothing reads not recorded instead of saving forever.
A nonzero segment report that the host holds no acknowledged row for, on a device that
holds no audio for the take, reads as lost (the save failed), never saving forever, saved
or "wasn't recorded"; only acknowledged rows move a take to saved or partly saved. Rows
the host acknowledged that hold only the 44-byte header (a legacy file) are no audio:
the guest and the host read the take as not recorded. A finalized WAV cut short of the
length its metadata finalized with is a lost segment for the device scan and the upload
pass alike, so the two never disagree about whether a take holds audio.

Once access has ended the upload stops, so the guest's last known acknowledgements are
kept and read like any others: a take the host holds in full reads from its coverage
(saved or partly saved), a take the device holds no audio for reads not recorded, and a
take the device holds audio for that the host does not fully hold reads failed ("Your
recording didn't all reach {host}'s project. Let {host} know." when the cover has no
save to offer), never saving on the session-ended cover. So does a take the host holds
only part of while the device no longer holds it, and a take on a device whose scan
could not be read, unless the host acknowledged every segment the last upload pass saw
and nothing more was reported (saved) or the host was told the take held nothing (not
recorded). While the device has not been scanned yet the session-ended cover reads
"Checking what reached {host}'s project…" instead of "Thanks for recording.", and its
sentence is a polite live region, so the outcome a screen reader hears when it settles
in place under the same title is the one the cover shows. A host who kept the default
name "Host" reads "the host" in these notes.

A take the host holds but whose audio does not span the take is **partly saved**, and
never reads Saved or "You can close this page.". Coverage is the segments' spans on the
take's active clock (pauses excluded) against the take's length, with what was kept
clamped to the take; a hole of 1.5 seconds or more, or holes of any size that add up to
3 seconds, is missing, so a flapping mic of 1 second gaps is flagged and a single 0.8
second seam is not. The dock says "Part of take {n} is missing. {kept} of {take} is saved
to the project. Let {host} know.", the tab "Part of take missing", the own tile and the
pill "Part missing", the left cover "Part of take {n} is missing from {host}'s project
({kept} of {take} is saved). Let {host} know." with **Join again**, and the Takes tray
lists "Kept {kept} of {take}". When more than one take came up short (partly saved or
not recorded), the left cover and the session-ended cover name each one in take order
instead of only the worst: "Some of your recording is missing from {host}'s project.",
then one sentence per short take ("Part of take {n} is missing: {kept} of {take} is
saved." or "Take {n} wasn't recorded on this device."), then "Let {host} know." The dock
and tab name them too, so the worst take never stands in for the rest: the dock says
"Some of your recording is missing from takes {1 and 3}. Let {host} know." and the tab
"Some recording missing", or, when none of those takes was recorded at all, "Takes {1
and 3} weren't recorded on this device. Let {host} know." and "Takes not recorded". The
pill and the guest's own tile keep the worst take's word ("Not recorded" over "Part
missing"), so the two always agree. Time a participant was not in the take is not counted against them. Each take keeps
its own consent windows per person (`TakeState.consent_windows`, wall clock): Start
opens one for every consented person, Accept opens one when none is open, and Decline
closes the open one. `consentBounds` (`takeCoverage.ts`, mirroring the server's
`take_consent_bounds`) reads them on the take's recording clock, pauses excluded: the
lead runs to the first window, and each Decline is excused until the next Accept, or
until the stop when none followed. Coverage starts at the lead, a declined span is
neither a hole nor time owed, and "{take}" is the time owed, so a guest who tapped Not
now and then Join recording in the same take is not called short for the gap, and an
earlier take keeps its own lead whatever a later consent does. Audio held from before
the consent proves the person was in, so the subtracted lead never runs past the start
of the first span the device or the host holds, and kept time never reads more than
owed. A take stored before the windows were kept falls back to the participant's one
`consented_wall_ms` (overwritten on every consent and cleared when a guest rejoins in the lobby or between takes), which speaks
for a take only by where it falls: inside the take's start-to-stop window the lead-in is
the time from the start to the stamp, before the take began it is zero, and after the
take stopped, or with no stamp, the lead-in is not flagged and coverage starts at the
first span held, while seams, tail and totals still count. A host or guest who
consented before the take began loses nothing.

**The host's view.** A report of 0 segments is a true "nothing owed", not a save. On a
stopped take a consented person with no rows and a report of 0 reads "Nothing recorded
on their device" in the Takes tray and counts as settled but not saved: when everyone
is settled and anyone recorded nothing or kept only part, the pill reads "Saved {n} of
{total}" in the needs-you state (the count leaves out those people) instead of Saved,
and the Record item's badge asks for attention. The pill's title and accessible name
add who and what ("Ava: nothing recorded, Ben: part missing"), and the collapsed
Takes row says the same before its clips. A not-recorded tile ring is red, the
colour of the pill's failed state, while part missing stays amber. A stopped take's
row shows its length to the nearest second, as the "Kept {kept} of {take}" line does.
A person whose acknowledged files leave a hole (by the rule above) reads "Kept
{kept} of {take} · {missing} missing", computed by the same coverage function from the
rows' `join_offset_ms` and `byte_length` (the file size less its 44-byte header, at
96 bytes a millisecond), so the host and the guest agree. The host's More sheet says "Part of the take is missing. Kept {kept} of {take}." in
place of the saved line when the host's own mic left a hole, and reads the host's
own upload as acknowledged only when every take the pass walked is. A
person who has not reported yet stays waiting; the server and the report contract are
unchanged.

### Decision: Local copies contain only confirmed audio

<!-- decision
id: D-record-offline-confirmed-audio
status: accepted
date: 2027-01-01
decided-by: calebn
evidence:
- #7619 https://github.com/calebn/sharecut-studio/issues/7619#issuecomment-8296259235 Caleb chose “Confirmed audio now, reconcile the rest (recommended).”
- #7642 tracks a separate post-beta backup and import proposal.
enforced-by:
- gui/web/src/record/keeper/reconcile.test.ts::the same crashed recorder bytes require different cuts after rejoining
- gui/web/src/record/keeper/reconcile.test.ts::exports only confirmed audio until room history returns
- gui/web/e2e/record-recovery.spec.ts::offline relay downloads only confirmed audio and keeps pending audio across reopen
-->

A device can keep recording while disconnected and miss a Pause or Stop.
A playable WAV alone cannot prove which samples belong to the take. Every
local download, including an interrupted recording and a file in a ZIP,
must contain only audio confirmed to be on the record for that person.

Offer confirmed audio immediately, even while Studio is offline. If some
audio still needs confirmation, say it remains on this device and make
clear the download covers only the available audio. If none is confirmed,
explain why there is nothing to download yet and offer no empty file.
A download leaves pending audio in place. It does not confirm delivery
to the host.

Keep the pending bytes and their segment records across a crash or reload.
An older relay offers every numbered WAV without reading its metadata.
Store a new provisional stream under `<index>.pending` with its usual
`<index>.json` journal. Only after confirming the eligible bytes and saving
their fingerprint may the browser rename it to `<index>.wav`. If rename is
unavailable, current readers can still verify and offer the confirmed file
under its original name. The current offline page verifies the saved SHA-256
in 1 MiB chunks before download. An older relay cannot offer files retained
under that name. Keep the browser data and reopen the same link in the
original browser profile when Studio is online or the relay has updated.
Missing or unreadable timing evidence cannot authorize playback. Keep the
browser's data. Reopen a valid link in the same browser on the same device
when Studio is online.
Use the room's final take history to separate eligible portions from
pauses, time after Stop and time outside the person's participation.
Use the participant's own consent windows, or the recovery link's lead and
declined spans on the recording clock. Older records can include a mid-take
decline. Honoring that restriction does not add a consent control to the room.
Only confirmed portions become available. Leave any genuine gap visible.
A clock bound that stretches beyond Stop cannot by itself prove that a
whole file is outside the take. Retain unresolved bytes. If the browser
never obtained a reliable bound, reopening may not establish the timing.
If the room never returns, uncertain audio can remain unplayable indefinitely.

### Decision: Join again is offered only on the guest-left unsent cover

<!-- decision
id: D-record-join-again-on-unsent-cover
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #3834 owner decision, 2026-11-19 (card "Add Join again"): the unsent cover offers Join again so a guest who left can rejoin and upload
enforced-by:
- gui/web/src/record/guestRoomModel.test.ts::offers Join again as a tertiary action under Save my recording and Try saving again
- gui/web/src/record/GuestRoomApp.test.tsx::rejoins a stopped take with the cached lease and never shows the Join sheet on any frame
- gui/web/e2e/record-guest-leave.spec.ts::laptop: after the host stops, Join again reaches the stopped take and the segment is acked
-->

**Join again** rejoins through the cached lease. From the saved Cover it returns to the
room as the same person, with the saved take and **Done**. From the nothing-at-stake
Cover it returns to the Join sheet, because the server cleared consent on the rejoin and
nothing on this device keeps the room open.

The "Your recording didn't finish saving" Cover also offers **Join again**, as a third,
quieter action under **Save my recording** (primary) and **Try saving again**, with the
sentence "Or join again from this page." after "It's safe on this device. Save it and send
it to {host}." The sentence promises no upload. It shows only when the guest left (not when
the host removed them or closed the invite), the scan of this device could be read, capture
has finished, the zip was not already handed to the browser ("Check your downloads" has no
Join again), and the cached participant lease is known to be young enough: the page stamps
`issuedAt` when it caches a newly minted lease (a rejoin that echoes the same lease keeps
the old stamp, and an entry with no stamp never offers it), and offers Join again only
while it is at most 6 days old (6 days exactly still counts), because the server expires a lease after 7 days
(`services/record/participants.py`) and the 1 day left over covers a client clock that is
off. The page reads the stamp once after it leaves, so the first frame has no Join again, then hides the offer by a timer at the moment the lease passes 6 days and checks the age again at the press, which does nothing once the lease is older. The unsent cover does not use the review-link `guest-page-cover--short` layout, so a short window has no rules of its own here; the Playwright phone spec checks that Join again stays inside a 667 by 375 window.
While **Save my recording** or **Try saving again** runs, **Join again** is held busy with
them and ignores presses. A press remounts the room the way "You left the room" does.

What a press does depends on the take. A live or paused take keeps consent on the rejoin,
so the guest is back in the room with "Your mic stopped." and **Reconnect mic**, and a new
segment opens on the same take once the mic is back. A stopped take clears consent on the rejoin; the page keeps the Join sheet away
(it holds it while the device scan of a take this guest was on is unread or the device
holds a segment the server has not acknowledged, and from the press until the first room
snapshot arrives) and uploads the segments the device holds. A page that left has no room
connection, so it does not learn that the host stopped the take until the guest presses
Join again, which opens a fresh connection: that is the one route to the stopped take. The
segments the keeper already finished keep uploading on their own while the page stays open;
Join again is how the page sees the room again, including a segment that still needs
finishing. A guest removed while away keeps
sending those finished segments ([Removed guests](#removed-guests-6521)). That guest, or one
whose invite closed while away, learns it only after the press and lands on the removed-access
or "Invite link closed" Cover; the page keeps the session, take and participant of the
recording it left across the remount. The "Invite link closed" Cover still offers **Save my
recording**. The removed-access Cover sends first and offers it if the send does not finish.

Residual case: a lease the server refuses for a reason other than age (the client clock
is off by more than a day, the server database was reset, a share revoke) makes the
rejoin mint a new participant, and the recording on this device, kept under the old
participant, is no longer reachable from the page. **Save my recording** is reachable
before the press, which is why it stays first and primary.

The upload route enforces consent per take, not just per participant. Each
take stores `consented_participant_ids`, captured from the currently-consented
roster at host Start and updated live by a mid-take Join and record (adds the
participant to the **current** take) or Not now (removes them from the
**current** take only — earlier takes keep their recorded roster). A keeper
chunk (`kind=keeper`, the default) is accepted only when the uploader is in
that take's roster; an upload for a take that does not exist in the snapshot
is rejected. Room tone (`kind=room_tone`) keeps the existing rule: the
participant's *current* `consented is True`. Either case that fails returns
`403 consent required`. This is why a guest who rejoins between takes (whose
`consented` resets to `None`, above) can still finish uploading the take they
already consented to: the check is scoped to that take's roster, not the
participant's live consent flag. Every take requires an explicit
`consented_participant_ids` list. Snapshot parsing rejects missing or null
rosters. An empty roster authorizes no keeper uploads.

A host **RemoveParticipant** (**Remove from room** on a tile menu, confirmed) drops the target from the current take, is permanent, and expires their lease; the one thing their saved lease still does is send audio and video within the removal limits ([Removed guests](#removed-guests-6521)). A participant who consented and lost connection before Start stays in the take's roster, so a brief drop does not cost them the take. An already-joined removed socket closes 4403; other guests stay connected. A Decline that lands mid-upload stops that chunk; a removal that lands mid-upload applies the removal cut. The page stops the mic and, after capture settles, sends what was recorded before the removal. A 4403 close alone does not say who was removed (End room sends it too), so the page treats a guest as removed only after a `participant_removed` error or a status reply that grants the send.

**Decision (#370): removal closes that invite to new identities.** When the host removes a participant, the record token they joined through (guest or producer link) stops minting new participant identities for that room. `Join` without a valid lease gets `invite_closed` and the socket closes 4403. The token keeps working for every participant it already minted who still holds a valid lease: reconnect, reload, heartbeat, signal, upload and keeper recovery. New people need a fresh link for the same role the removed participant joined through: the room list marks the closed invite, disables copying it and offers **Replace guest invite** or **Replace producer invite** (same room, role and expiry), or `podcast review share --kind record --session-id <id> --role guest` (or `producer`). The rule survives restarts and applies to direct and relayed joins alike.

- **Security boundary:** the link is still a bearer link; the host must share the
  replacement privately. A closure applies to that token only.
- **Cost:** when several guests share one guest link, removing any one of them
  closes it for all of them. An unaffected guest who loses the saved lease (new
  device, cleared data, lease older than 7 days) cannot be told apart from the
  removed person omitting their lease, so they see a terminal "Invite link
  closed" Cover (with Save my recording and Try saving again once capture has settled and they hold an unsent local take) and need the
  replacement link. Guests who keep their lease are unaffected. The check only
  queries `record_participant_leases` once the room has a removal.
- **Keeper recovery:** unaffected guests keep uploading and recovering through
  their lease; a removed participant stays refused. The stopped-take question stays
  with [#316](https://github.com/calebn/sharecut-studio/issues/316).

Host admit / waiting room is not built (ROADMAP Follow-up).

| Situation | Copy |
|-----------|------|
| Headphones, laptop or tablet | Toggle "I'm wearing headphones"; until it is on, Join and record reads "Put on headphones first" |
| Headphones, phone | Buttons "I'm wearing headphones" and "I'm not wearing headphones"; until one is pressed, Join and record reads "Say if you're wearing headphones first"; not wearing shows "Others may hear their own echo and be heard in your recording. Keep your volume low." |
| Mic grant | "Allow microphone" |
| Mic blocked | Row title "Microphone blocked", **How to allow** (retries), and "Microphone is blocked for this site. Allow it in your browser's site settings, then Retry." |
| Mic blocked in the macOS or Windows Tauri desktop app | "Microphone access is blocked by your operating system. Allow ShareCut Studio in your system microphone privacy settings, then Retry." |
| Mic permission prompt in the macOS or Windows Tauri desktop app | "Waiting for the operating system microphone permission prompt…" |
| Mic blocked in the Linux Tauri desktop app | "Microphone access is blocked in this Linux desktop window. Retry once, or open ShareCut Studio in your browser and allow microphone access there." |
| Mic permission prompt in the Linux Tauri desktop app | "Waiting for the desktop webview microphone permission prompt…" |
| Host microphone request still pending after 10 seconds | Devices shows and announces "Still waiting for microphone permission." The note clears when the request settles. |
| No input device | "No microphone was found. Connect an input device, then Retry." |
| Invite closed | Cover "Invite link closed"; "{Host} closed this invite link. Ask for a new link."; while a full-quality WAV of the take is still on the device it adds "Your recording is safe on this device. Save it and send it to {host}, or ask for a new link." with **Save my recording** / **Try saving again**; when the device scan could not be read and the server has not acknowledged the take it adds "We couldn't check this device. Try saving it again, or save a copy, or ask for a new link." instead; a guest the server has acknowledged (stopped take, capture settled) sees only "Ask for a new link." |
| Link refused (any 4xx except 408 and 429) | Cover "This link doesn't open a room"; "Ask the person who invited you for a new link."; no retry. Its only buttons act on what this device holds: a download for confirmed unsent audio, and [copies of unsent video](#saving-a-copy-of-unsent-video) |
| No answer from the network (no response at all, or a reply whose body could not be read) | Cover "Couldn't reach the room"; "Check your internet connection, then try again. If it keeps happening, let the person who invited you know."; **Try again** looks the room up again, and so does the browser's `online` event, once |
| The room's page code fails to load (the browser could not fetch or run the room script) | Cover "Couldn't reach the room" with the network sentence above, and **Reload**, which reloads the page; the tab reads "Couldn't reach the room \| ShareCut Studio". Any other error that stops the room page draws the cover "Something went wrong with the room"; "Reload the page to try again. If it keeps happening, let the person who invited you know."; **Reload**; the error is also written to the browser console. Neither cover says the recording is kept, because a reload stops capture on that page |
| Server or host didn't answer (5xx including a sleeping host's 503, 408, 429, an error reply) | Cover "The room didn't answer"; "Try again in a minute. If it keeps happening, let the person who invited you know."; **Try again** |
| After **Save my recording** handed the whole zip to the browser (ended, closed invite, or left the room) | Cover "Check your downloads"; "Look for the zip file of your recording and send it to {host}. If it isn't there, save it again."; text button **Save it again** ("Saving…" while running). Focus moves to the cover heading whenever a cover appears or its title changes. It applies only to the audio that was downloaded: a zip saved while the room was live, or that missed a later segment or take, shows "Your recording didn't finish saving" with **Save my recording** instead; "Finishing your full-quality recording…" outranks it while capture settles. A guest who left a live or paused take reads it once the keeper finished the segment, with **Join again** while the cached lease is young enough (see the Join again decision). A guest whose recording was not acknowledged and was rostered reads "Your recording didn't finish saving" with **Try saving again**, "It's safe on this device. Save it and send it to {host}." (when the scan is unreadable: "We couldn't check this device. Try saving it again, or save a copy.") |
| Tab title | `{state} \| {episode}` (`{state} \| ShareCut Studio` while the episode is unknown). State: the shown cover's title; "Joining the room" before the room code is looked up; "Join to listen" (producer, until the room lists them); "Join the room"; "Not being recorded" (guest after Not now); "Not in the room" (producer after Not now); then the pill's phase: Waiting, Stay quiet, Quiet please, Recording, Paused, Saving to project…, Finish saving (while recoverable pre-reload audio waits for **Finish saving**), Saving stopped, Saved to project, Part of take missing, A take is missing, Some recording missing, Take not recorded, Takes not recorded, Reconnecting…, or “Recording ended.” for a producer after a take stops, and for a guest whose audio is saved while video is held, stopped or not yet checked. |
| Room tone (host Record stage) | "Record 1 minute of room tone"; while capturing "Stay quiet · 0:42" with a bar, **End early** and **Cancel** |
| Room tone for a guest who joined late (alert row) | "Record 1 minute of room tone." **Record room tone** / **Skip**; while capturing the row reads "Stay quiet · 0:42" with a bar, **End early** and **Cancel** (any capturing guest sees it, host-started or not) |
| Room tone ended too early | "Too short, record at least 10 seconds" (the take is discarded; End early keeps a take of 10 s or more) |
| Room tone too loud | "Too loud: is something playing?" |
| Room tone saved on this device (not yet acknowledged by the host) | "Room tone saved on this device" |
| Room tone parts on their way to the host | "Sending room tone to the host…" |
| Room tone the host acknowledged but has not saved to the project yet (no suggestion yet, so it waits for the first take of an insert or replace session) | "Room tone sent to the host. It is saved to the project with your first take." The page asks the host's upload status for the row with this bed's sha256 every 3 s five times, then every 15 s, and again when the tab becomes visible or the network returns (not while the tab is hidden or a take is running); a failed read changes nothing shown. A reload reads the retained device file and the host's row for its sha256 and shows where the bed got to; a new session or participant starts from nothing |
| Room tone the host holds for its own decision | "Room tone sent to the host. The host will choose whether to use it." (`land_conflict_reason` `room_tone_replace_needed`; the poll goes on) |
| Room tone the host kept the earlier bed over | "Room tone sent. The host kept the earlier room tone." (`land_conflict_reason` `room_tone_kept`; the poll stops) |
| Room tone recorded on a microphone the guest has since switched away from | Devices sheet row, under the bed's line: "You switched microphones. Record room tone again on this one?" with **Record again** / **Keep**; a reload forgets the answer, not the bed's input |
| Room tone landed in the host's project | "Room tone saved to the project" (only when the final reply, or a later status row for this bed, reports `landed`; the word "uploaded" is never shown) |
| Room tone the host received but could not save | "Your room tone reached the host but was not saved to the project." with **Send again** (primary) and **Record again**. **Send again** re-sends the same bytes from this tab or, after a reload, from the retained device file, with no delete, revoke or new take; the server lands an identical resend again. In the late-guest alert row the same two actions replace **Record room tone** / **Skip**; a late guest who reloads is offered them while the host still reports the failed save. A bed the host holds or kept is not a failed save |
| Room tone that could not be sent | "Your room tone could not be sent. It is still saved on this device." with **Send again** and **Record again** |
| Room tone gone from this device when **Send again** is pressed | "The saved room tone is no longer on this device. Record it again." with **Record again** only |
| Consent | Join sheet: "You'll be recorded in full quality on this device. It saves to {host}'s project when the take ends." **Join and record** / **Not now**; Details: "Recording starts when {host} starts a take and stops when the take ends. Your audio is saved on this device first, then sent to {host}'s project. Joining means you agree to be recorded." When both `PODCAST_VIDEO` and room `video` capability are active, the consent line reads "Your audio and camera (when on) are recorded in full quality on this device. It saves to {host}'s project when the take ends, and you can stay audio-only or turn your camera off at any time." and Details adds that audio and camera video (when on) are saved on this device first and you can stay audio-only or turn your camera off at any time. While a take runs, a line sits above the consent line: "{host} is already recording. You'll be recorded from the moment you join." (paused: "The take is paused. You'll be recorded when it resumes."), and Details reads "Recording starts when you join and stops when the take ends." (paused: "Recording starts when {host} resumes the take and stops when the take ends."), with "The host" and "the host" when the room has no host name; a take that starts, pauses or resumes while the sheet is open updates the line and announces it politely without moving focus. A guest whose browser can't record sees "Guests join by recording on their own device, so you can't join from this browser and the room won't hear you." instead, with no Details |
| Recording on device | "Recording in full quality on this device." |
| Live | Status pill `m:ss · Take N` + start notification |
| No audio | Alert "No sound is reaching the recorder." + **Check mic** |
| Paused | Status pill `Paused · m:ss` |
| Host reconnect pause | "Paused: the host was offline for {N}s. Resume when everyone is ready." (host DAW only; guests keep the Paused pill) |
| Room connection lost | Alert "Lost connection to the room. You're still recording on this device." and the pill `m:ss · Reconnecting…` (this page's own connection, closed or silent for 10 s, or an upload in the first 30 s of retrying; see [Host offline and disconnect](#host-offline-and-disconnect)). Paused, only a retrying upload raises it: "Lost connection to the room. Your recording is kept on this device." and `Paused · Reconnecting…`. "Saving stopped." is never shown beside it, and a guest the server has fully acknowledged never gets "Saving stopped." from a drop. See [Upload outages](#upload-outages) |
| Host offline | Alert "{Host} dropped. You're still recording on this device." (the host left or dropped while this page is connected and a take is live, paused or reconnecting; no alert in the lobby, during the countdown, while saving or once saved). After 60 seconds of it Leave opens with a warning |
| Saving (own status) | "Saving to project… {n} of {total} chunks. Keep this tab open." Several segments add one line each: "Take 1 segment 2: Saving to project… 1 of 2 chunks". |
| Saved, not landed | "Saved to project. This device keeps its copy until the host lands it on the timeline." |
| Saved and landed | "Saved to project and on the timeline. This device's copy clears automatically." (only after ACK **and** confirmed landing) |
| Landing failed | "Saved to project, but not on the timeline yet. This device keeps its copy; ask the host to retry landing." |
| Reclaim stuck | "Saved to project, but this browser could not clear this device's copy. Free device storage manually before recording again." (after 3 consecutive failed deletes of a landed WAV) |
| Stalled | "Saving stalled. Resume saving, or download your full-quality recording." with **Resume saving** and **Download full-quality recording** |
| Storage unavailable | "This device can't store your full-quality recording. Check that this browser or app allows local storage, then retry." with **Retry storage check** |
| Host status (per participant and segment) | "Ava: Saving to project… 1 of 3 chunks", "Ava: Saved to project"; with several segments "Ava, take 1 segment 2: Saved to project"; a failed land adds "Landing failed. Use Retry on the take." |
| Full room | Cover "The room is full" / "Ask {host} to make space or send you a new link." with **Try again** |
| Declined | Guest: scrim "You're not being recorded." with **Join recording** ("You can join after this take." while a take is not waiting, "You can join once the room reconnects." while reconnecting), also before the room connects and across a lobby reconnect; a guest whose browser can't record reads "This browser can't record, so you can't join the take." (or "This take is running without you. This browser can't record.") with the update-or-switch step and no button. Producer: scrim "You're not in the room yet. You won't be recorded." with **Join to listen**, never held by a take; Not now has ended the look, so no room, pill or looking-in line sits behind the scrim |

### Host Record stage

The Record stage offers only actions that can succeed and says why the rest cannot. Every button runs the same `record.*` command as Commands and shortcuts.

- **No room.** "No record room yet. Creating one copies a guest link you can send." with **Create record room** (mints guest and producer links, copies the guest link; same as **Create record links**, `podcast review share --kind record`, `create_record_room_tool`). When Edit parked a target (Record over words or a range), the stage shows it first ("Replaces 12:04 to 16:40" and the words); the primary button is **Record without a guest** (no link copied; "Room ready. Start when you are.", focus on Record) and **Create record room** is secondary. A target checked against audio that moved is not sent ("Not set: those words changed. Select them again in Edit." / "Not set: the audio at that spot changed. Pick the spot again in Edit.", with **Back to Edit**); one the room can't take is dropped with the reason ("Not set: this room already has a take.", "Not set: a take is under way." or "Not set: this room has ended.").
- **One Record button.** It starts a take (the first one runs [Quiet please](#quiet-please-pre-roll), reading **Start now**), shows **Stop take** while one is open (hold to stop) and **Resume recording** while paused; **Pause** sits beside it.
- **Start blockers.** A disabled Record says why: "Joining the room." (`no_recorder`), "Your mic is off. Start is available when a guest has accepted.", "Your mic isn't ready. Start is available when it is, or when a guest has accepted." (the host is recorded but no microphone is open, and no guest has accepted; the **Start recording** command refuses with the same words), the storage check (the alert offers **Retry recording**) and "Recording room tone. Start is available when it finishes." A guest who has not joined does not disable it: their tile reads "Joining…" and Record or R opens "Ben hasn't joined and won't be recorded." with **Wait** (focused) and **Start without Ben** (names follow arrivals; three or more, or a name not known, read "Start without them"). The skip is asked again for every take, and a guest not in the take reads "Not in this take yet".
- **Stop.** Holding Record stops the take, and releasing does not start another. Enter or Space asks first ("Stop this take? Recording ends for everyone in the room.", **Keep recording** focused). **More** has no Stop; a paused take's **Stop take** asks the same question. **Stop recording** in Commands and shortcuts runs without it.
- **Saving status.** After Stop, a list names each recorded participant with "Saving to project…" or "Saved to project", per segment when there are several. A person counts as saved only after all expected segments are acknowledged.
- **Land.** There is no Land button: the server lands each segment on its file ACK. When that fails, the Takes tray row shows **Retry** (`record.land`; disabled with "Record a take first." or "Stop the take to land it on the timeline."; every surface refuses an open take with `take_open`). Landing on file ACK still runs while a later take is open.
- **Dock.** Mute, Record and **More** stay in reach on a phone (Comment joins once a take is live). **More** holds upload status, a closed-invite note, **Devices…**, **Room tone** and **Invite and links…**. **Room tone** reads "Records 1 minute of room tone on ready devices. To replace your saved room tone, use Devices." and is disabled, with the reason, during a take, before anyone joined, until a guest accepts, while Quiet please counts, while a round or the host's own capture runs, or while a command is in flight. These reasons gate the GUI item only; the palette command, CLI and MCP meet only the server's looser rules. **Devices…** has **Record 1 minute of room tone** (lobby or after Stop) and, where `AudioContext.setSinkId` exists, a **Speaker** menu.
- A failed room lookup offers **Check again**. Live comments announce what a new comment says, never a count.

#### Decision: The host's own mic is optional for a take

<!-- decision
id: D-host-mic-optional
status: accepted
date: 2026-11-03
decided-by: calebn
evidence:
- #2478
- Owner: "it makes sense to be more flexible than less flexible"
enforced-by:
- tests/test_record_reducer.py::test_host_can_turn_their_own_mic_off_and_a_reconnect_keeps_it
- tests/test_record_reducer.py::test_host_with_their_mic_off_and_no_accepting_guest_cannot_start
-->

Nothing requires the host to record themselves. With the host's mic off, a
take can start once a guest has accepted.

## Host offline and disconnect

The guest keeps recording locally while the segment is open (tunnel or host offline, mic held); once the room socket closes, monitor tracks end, closed segments retry upload, and the guest rejoins the same token. Intentional leave or a lost mic uses **segments** ([Roster changes](#roster-changes-join-leave-rejoin-pause-takes)). Producers lose audio and reconnect.

A host that sleeps, loses its network or freezes may close nothing, so the server sends a `Keepalive` on every record socket every 3 s. The guest page treats any frame as alive: after 10 s silent it shows the lost connection (the socket stays open, so the next frame clears it); after 30 s it closes and reconnects. Silence alone does not stop talkback or live video, because neither travels over the room socket; in a media server room audio and video pause briefly when the replacement socket joins ([record-sfu.md](record-sfu.md#the-live-command)). The page judges silence only after a `Keepalive`, and counts its own timer ticks rather than clock time, so a throttled tab takes longer and is never misread.

Unexpected command failures close `1011` with `internal error` (traceback in host logs, naming the link by share id, never the token); refusals send `invalid_state` (an authorization refusal its own code, and `invite_closed` also closes 4403) and leave the socket usable; a workspace busy while the socket connects closes `1013`. Non-terminal room errors show a persistent dismissible alert; `room_full` and access-ended codes keep their own screens. On the host, every failed start, pause, resume, stop or land command shows on the Record stage or is announced elsewhere. With no record room, the palette's Copy guest link and Record commands are disabled with "Create a record room first." (while the connection state is unknown they stay enabled and the server answers).

If the host's record socket drops during a take, the stage reads "Reconnecting…" and "Lost connection to the record room. Reconnecting…"; live comments queue and upsert on reconnect.

**Local write failures.** If an OPFS write or close fails, the keeper latches the failure and stops taking audio; the live pill no longer claims a durable copy. Writes are coalesced and the queue holds five minutes of PCM (28.8 MB), so a page blocked by a prompt loses nothing. Beyond that the file ends with what it has, the alert shows, and a new file starts once half the queue is written. Each storage operation has a time limit, so a slow disk does not fail capture but a hung write does. The guest reads "this device's storage couldn't keep up" and "This device couldn't save the recording." with **Retry recording** (during a take; otherwise the host must start or resume first). Retry always moves to a new segment path and never reopens the stuck one. Finalized segments stay. **Download full-quality recording** exports a readable failed segment with confirmed timing as `full-quality-take-<take>-segment-<segment>-partial.wav`, and carries the room-tone bed as `room-tone.wav` while the browser holds it (not a recording: it counts toward no totals, #1216).

**Crash durability (#242).** Open segments are written in place by a worker through sync access handles, flushed on the first write after each 2 s and on close. A killed tab, crash or browser quit keeps everything already written; an OS crash loses at most about the last 2 s while audio keeps arriving. After Stop, reopening the link offers **Finish saving** (host: **Recover partial take**). Browsers without sync access handles fall back to `createWritable()` and still lose the open segment on a hard kill; a browser with neither gets the unsupported-storage message (Safari and iOS 15.2+ work). Closing and reopening with `keepExistingData` every N seconds was rejected: Chrome copies the whole file into each swap file, which is O(n^2) over a long take.

**Cleanup.** Metadata-free WAVs are removed seven days after their last write, by background maintenance that runs in bounded slices while the room is stopped, covering earlier rooms and participants (room-tone beds excluded). Any existing metadata protects its WAV, and a removed slot is marked so its segment number is never reused; the upload panel says its copy expired after seven days, and **Download full-quality recording** skips it and counts it. A WAV without metadata cannot establish its recording window. A pending timing record protects its WAV from this cleanup. A stopped incomplete WAV stays in OPFS until **Recover partial take** finalizes it: it is never acked, landed or reclaimed, and no longer holds Leave once the complete segments are acknowledged.

**Forced pause.** When the last host connection drops while recording or paused, the server notes when it went offline (from the socket close when the last heartbeat is fresh, else the stale heartbeat, so a delayed close detection or a sidecar crash is counted too). A host that joins again 10 s or more later (`HOST_OFFLINE_PAUSE_MS`) while the take is still recording gets one pause with reason `host_reconnect` ("Paused: the host was offline for {N}s. Resume when everyone is ready.", host only); a shorter blip stays recording and a paused take stays paused. This survives a server restart. Minting a new room while recording or paused is refused (409): "A take is open (REC/PAUSED). Stop it before minting a new room." Keeper audio doubles as the host's liveness beat, so a hidden or minimized window is not judged by a throttled timer, and while recording the timer cannot mask a missing microphone or failed capture. A delayed close inside 7.5 s of a beat cannot be told from a clean close, so its offline gap may be underestimated.

### Decision: A guest can leave a take when the host never comes back

<!-- decision
id: D-guest-can-leave-after-wait
status: accepted
date: 2026-11-19
decided-by: calebn
evidence:
- #4012
- Owner chose "Guest can leave after a wait"
enforced-by:
- gui/web/src/record/useHostGoneWait.test.ts::waits a minute after the host is seen gone
-->

Leave is held during a take, but opens once the host has stayed gone for the
wait, so a guest is never stuck in a dead take.

## Ownership and retention

See [Progressive upload and recovery](#progressive-upload-and-recovery) for relay
store-versus-transit (nothing stored on the relay; keeper chunks may transit).
The full-quality recording lives on each device until chunked upload and host ingest ACK.
Assembled WAV is stored under
`artifacts/record/acked/` until landing writes `raw/` + clips (an `insert` or `replace` session copies into `raw/` and places no clips until Accept). Guest
device keeps keepers under `Sharecut Recordings/` (OPFS, plus optional
download) until host ACK and confirmed landing, after which the client
reclaims the finalized WAV itself. Host keeps
`raw/` forever (existing rule) once landing copies files there. Beta still requires a live host, a
category gap.

## Where state lives

Token metadata lives in the share registry and `artifacts/review/shares.json` (`kind`, `session_id`, role; the token itself only in the registry). Live-room state lives in `artifacts/session/sync.db`; session summaries and landing origins are in `artifacts/record_session_summaries.json`. Each command's append, apply, snapshot and comment are one transaction, so processes serialize and a failed apply leaves no command row (#332). WebRTC `Signal` and `E2ee` key messages are relayed in memory and never stored. Landing takes a per-room file lock; on network or cloud-synced workspace folders (SMB, NFS, Dropbox or iCloud-style sync) such locks may not exclude across machines or processes, so run only one landing process per room there (normally the GUI). Known limitations: a later take can be offset from the session's landed clips if the episode was extended in between, and a segment acknowledged but neither landed nor marked failed shows no **Retry** (the `record.land` command lands it). See [persistence.md](persistence.md) and [session-sync.md § Recording session](session-sync.md#recording-session).

### Removed guests (#6521)

A removed guest may still send from this device within the limits below, and nothing else from the room. It needs the saved lease, the same link and the current room.

- **Limits** are per take, on the recording clock: a take cut by the removal ends at the removal (at the pause, if paused); a take they were in when it stopped, before the removal, has its full length; where nothing was being recorded at the removal, 500 ms are added for recorder overrun. A take never accepted, declined before the removal, started after it, discarded or without consent windows has none, as do producers.
- **What is accepted.** Keeper parts only if they carry `join_offset_ms` matching the stored one, end at or before the limit and keep all audio of the take within the time they agreed to plus 500 ms; a part that had arrived before the removal counts as sent. A shorter re-cut file replaces what is held for that segment. Room tone is refused, and direct upload answers `relay`, because only the relay path checks the limits. Video (while `PODCAST_VIDEO` is on and the link has `video`) must end at or before the limit and pass the consent windows; an upload reserved before the removal is checked against the consent windows only. After a mid-take removal a span claimed across it is refused.
- **Status.** `GET /api/rec/{token}/upload` answers their own rows plus `removed_send` (limits, pauses, discarded takes). The saved lease also receives the take start, the earlier of Stop and removal, pauses through that instant and only that person's participation windows. These bounds carry no upload slack. No other participant's identity or room state is shared. With nothing to send, `403 invalid_lease`, or `403 record_removed_refused` once the host has refused their audio.
- **Still refused.** The WebSocket, comments and every other room command, room-tone upload and delete and recovery links. Guest inbox pickup also takes some of what a removed guest sent to temporary storage ([guest-inbox.md](guest-inbox.md#a-removed-participant)).
- **Which pages send it.** A page that has not heard of the removal and can still reach the host sends finished segments without trimming, so one that crosses the cut is refused whole. A page that heard of it, or reloaded after it, sends each audio file cut to the limit (a file running through a missed pause as one segment per recorded stretch), as a shortened copy. This send does not change or reclaim an already confirmed original. For pending files, first reconcile eligible portions against the take timing from the saved lease. An older host without those timing fields leaves pending bytes on this device. Video is sent after the audio; a segment that reaches past the limit or a missed pause keeps the leading whole fragments that end 500 ms or more early, so the last 0.5 s to about 2.5 s before a mid-take removal stays behind. A refused file does not hold back the others, and a discarded take is owed nothing.
- **What the ended page says.** **Saved** when everything went; "Saved to project, except the end of your video, which is still on this device." when a segment was cut and some video went; otherwise the unsent video reads as unsent and the covers list copies to save. The page asks before closing while something is unsent (not for audio already saved as a copy).
- **How the page hears.** The room sends their socket `participant_removed` and answers their saved-lease Join the same way; once the host has refused their audio, and while the link still opens the room, upload and video requests answer `403 record_removed_refused`.
- **What a turned-away page says.** **{Host's name} removed you** (**The host removed you** without a name, and on the dead-link cover), offers what this browser holds and does not ask for a recovery link, which the host can't make for a removed person. **Save my recording** saves only [confirmed audio](#decision-local-copies-contain-only-confirmed-audio). When storage can't be read the cover says so.
- **After the link ends** the browser keeps the removal it heard, so the dead-link cover (where the link still reaches Studio) uses it; through online sharing the relay's offline page knows nothing of it, so the general notice offers a local copy of confirmed audio and identifies any audio waiting for room confirmation.
- **Ends** at the first of: 24 hours after the removal, End room, the link expiring or being revoked, a new room, the host refusing their audio (final: the Remove confirm's box, `record refuse-removed-audio`, `record_refuse_removed_audio_tool`, or **Stop adding recordings** in a build with temporary storage), or, for one take, discarding it. A refusal keeps room tone already received from someone with no kept take stored but not added. Undoing End room while the room can be restored reopens the send until the 24 hours are up. The send survives a page reload, a host restart and a replacement invite.
- **One limit.** A recording is split into a new file every 20 minutes and each later file's offset counts the file time before it, so after a missed pause those files claim a position late by the pause's length: that much audio before the removal can be left out, and a file that begins during the pause is not cut there.

### Participant leases

A participant is bound to the **share id** of the link it joined through, not to the token. The share id is 12 hex characters of a `uuid4`, visible to guests as the author of an edit (`share:<id>`), **not a credential**, and **never authorizes anything**: the registry lookup of the token on each request is the only proof of possession. The project folder holds no token and nothing derived from one (`tests/test_share_tokens_at_rest.py`). `record_participant_leases` holds participant id, session id, share id, a SHA-256 of the 192-bit lease, and a seven-day expiry. A lease presented through another link fails, and a recycled coolname never matches an earlier room's rows. The host has no lease.

**Invariant: every removed non-host participant has a lease row.** If one has no row, no link can be trusted to be clear of that person, so `invite_closed` returns `unknown_removal` and **every invite of the room is closed** until the host makes a new room (**End room**, then **Create record room** or **Start Session N**; CLI `podcast review share --kind record`; replacing one invite would be closed on arrival). Minting a new room makes new links, resets the room, then revokes the old ones; a non-host Join on an old room is refused `invite_closed`, so a guest on an old link cannot land in the new room even if the revoke fails. Guest client ids and labels carry no token text (an unnamed guest is `Guest`).

**One-time steps for an existing project (owner, once, before the first tester build).** Nothing runs automatically; the old digests only sit in the file.

1. Before installing the update, in every project with a live room, stop the take
   and land or save every take: wait until each guest's recording shows "Saved to
   project". A take recorded before the upgrade cannot upload after it, because
   its lease has no row in the new table. The guest's device still holds the
   recording. "Download full-quality recording" covers confirmed audio. The documented
   resume on the same `/rec/` link is broken once by this upgrade.
2. After installing, open each such project and make a new room. This is
   the security step: it revokes the old links.
3. Optional hygiene, per project that ever had a record room, with ShareCut Studio
   and any agent MCP or CLI process closed (`lsof` on the file prints nothing):
   `sqlite3 -bail "<project>/artifacts/session/sync.db" "DROP TABLE IF EXISTS record_participants; DELETE FROM clients; PRAGMA wal_checkpoint(TRUNCATE); VACUUM; PRAGMA wal_checkpoint(TRUNCATE);"`.
   The drop removes the old link digests, `DELETE FROM clients` removes the review
   presence rows that name old guest ids (presence is ephemeral), and the new
   room in step 2 already emptied the record journal and its clients, whose freed
   pages the `VACUUM` now overwrites. Then check that the `-wal` file is gone and that a search of the file for the
   registry's tokens finds nothing ("gone from the file", not "gone from the
   disk": Dropbox and Time Machine keep old copies). Never delete `sync.db` while a
   room is live: it also holds who was removed, the upload rows and the land
   rollbacks. The same applies once to the iPhone and simulator builds (uninstall
   the app). Do not run an older build against an upgraded project: it would
   reopen closed invites.
## Platform support

| Platform | Support |
|----------|---------|
| Chromium desktop | PCM/WAV keeper encoder + mix-minus mesh (`build.monitor: true`). Keeper capture → upload → landing passes the compat core flow ([testing-ci.md § Browser acceptance matrix](testing-ci.md#browser-acceptance-matrix)). |
| Safari | WAV via Worklet only; AEC constraint caveat. Safari and iOS 15.2+ record through the sync-access-handle writer worker; `createWritable` is not required (Safari ships it only from 26). Cross-tab reclaim and cleanup need 15.4+ (Web Locks), and 15.1 and older have no `createSyncAccessHandle`, so they show the unsupported-storage message. Playwright WebKit passes the same core flow (keeper OPFS writer in a worker, upload, landing), and `e2e-compat/record-safari-storage.spec.ts` runs it with `createWritable` deleted; Apple Safari, Private Browsing and native mic prompts are not automated. |
| Firefox | Sync access handles from 111, so the same writer path as Safari; AEC caveat as Safari. Not in the compat matrix, so untested. |
| Tauri host | Browser Worklet in the webview (same as Chromium). macOS and Windows install a native WebView media handler and use operating-system permission copy: macOS also needs `NSMicrophoneUsageDescription` and `NSCameraUsageDescription` + hardened-runtime `audio-input` and `camera`; the handler allows **microphone and camera only** for `http://127.0.0.1:{engine-port}` (WKWebView `requestMediaCapturePermissionForOrigin`, WebView2 `PermissionRequested`). Linux uses WebKitGTK's default prompt and points blocked users to the supported browser recording path. Full deny-by-default WebView policy is [v1](../ROADMAP.md#packaging--trust). Native cpal/coreaudio mic is [Follow-up](../ROADMAP.md#after-the-beta). |
| Mobile browsers | Join + monitor; keeper best-effort, documented. Producer role fully supported (no keeper). |

## Security and threat notes

The token **is** the capability. Monitor uses browser DTLS-SRTP ([RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html)) with each frame also encrypted end to end ([record-sfu.md](record-sfu.md)). Part upload uses the relay path (HTTPS to the host, never relay disk) or direct to object storage ([above](#direct-to-object-storage-recording-upload)). The host route refuses keeper and room-tone uploads without consent; the page starts no encoder before it. Host-minted `participant_id`; a stolen id alone cannot upload. Rate limits: [host-online-relay.md § Rate limiting](host-online-relay.md#rate-limiting). Guest JSON has no host paths. A **producer token** is a silent monitor (not recorded): producers never call `getUserMedia`, never send and never write a keeper. Share the producer link only with the producer. GUI mints have no expiry; prefer CLI `--expires-at` for producer links.

## Literature and FOSS

Do **not** transcode WebRTC AEC3, libwebrtc, or RNNoise into Python/React. Use
the browser/native build or a maintained binding. Mix-minus for a mesh is a
routing matrix, not a model.

| Concern | Science / spec | FOSS to use | Do not |
|---------|----------------|-------------|--------|
| **Mix-minus / IFB (N−1)** | Broadcast foldback: each talent hears program minus self. Mesh equivalent: play only remote tracks. Phase inversion (OpenStudio) is for a **single program bus**. Reference impl of the matrix idea: [oximedia-routing mix_minus](https://docs.rs/oximedia-routing/latest/oximedia_routing/mix_minus/index.html). W3C [Web Audio](https://www.w3.org/TR/webaudio-1.1/). **Not** same-room bleed removal. | Own `mixMinus.ts` (O(N) GainNode matrix, ~20 lines). OpenStudio is a reference, not a dependency. | Invert-against-delayed-self; "DSP mix-minus" nets; N−1 to clean keepers. |
| **Acoustic echo (speakers → mic)** | Adaptive filter + residual suppression. Production FOSS: **WebRTC AEC3** (`modules/audio_processing/aec3`, 10 ms frames). Packaged as webrtc-audio-processing / Chromium APM. | None requested today: the send path is the keeper's own track, so the page asks for no echo cancellation and a browser that applies it anyway is caught by the `getSettings()` check. A processed send track (browser APM) is the planned follow-up. Keeper constraints all `false`; verify `getSettings()`. Headphones are the only defense. | Python AEC; AEC/NS/AGC on the WAV tap; WASM-porting AEC3. |
| **Noise suppression (monitor)** | Valin, *A Hybrid DSP/Deep Learning Approach to Real-Time Full-Band Speech Enhancement*, MMSP 2018 ([arXiv:1709.08243](https://arxiv.org/pdf/1709.08243.pdf)); [xiph/rnnoise](https://github.com/xiph/rnnoise) BSD-3. | Post already has FFmpeg `arnndn` ([audio-engineering.md](audio-engineering.md)). Live monitor only: [jitsi/rnnoise-wasm](https://github.com/jitsi/rnnoise-wasm) in a Worklet **after** the dry tap. | RNNoise on keepers; rewriting the GRU in TS. |
| **Keeper PCM/WAV** | Linear PCM 16-bit 48 kHz. Worklet quantum 128 samples (~2.7 ms). | MIT [extendable-media-recorder](https://github.com/chrisguttandin/extendable-media-recorder) + [wav-encoder](https://github.com/chrisguttandin/extendable-media-recorder-wav-encoder), or a ~100-line owned Worklet → Int16 chunks ([wavtools](https://github.com/keithwhor/wavtools) idea). The Tauri app records with the same Worklet; native cpal is Follow-up. | Default `MediaRecorder` Opus/WebM as primary. |
| **Live transport** | DTLS-SRTP [RFC 3711](https://www.rfc-editor.org/rfc/rfc3711.html) + [RFC 5764](https://www.rfc-editor.org/info/rfc5764). Cáceres & Chafe, *JackTrip* (ICMC 2009) is tighter than podcast talk needs. | Browser `RTCPeerConnection`; signaling on the existing session WS. NAT fallback: [coturn](https://github.com/coturn/coturn) as ops. Larger rooms: a host-configured media server ([record-sfu.md](record-sfu.md)); never one on the guest laptop. | Reimplement ICE/DTLS; JackTrip as the monitor. |
| **Clock / align** | RTP NTP ≠ shared media clock ([RFC 7273](https://datatracker.ietf.org/doc/html/rfc7273)). Sample sync without word clock drifts. Post-hoc: Knapp & Carter 1976 (**GCC-PHAT**, shared source); Clifford & Reiss JAES 2013. | `session_start` + sample counts; **pad late joiners**. Land reports sample-count vs recording-clock `drift_ms` (`null` if unknown). `align_fallback` hints pipeline [`conversation_align.py`](../src/podcast_mcp/edits/conversation_align.py) after transcribe; land does not invoke it. GCC-PHAT stays a shared-source TDOA helper (`gcc_phat_result`). | Pretend WS beacons give sample-accurate sync; GPS word clock for beta; PHAT of two dry keepers as a clock meter. |
| **Security** | SRTP confidentiality/auth/replay (RFC 3711). SRTP alone is hop by hop; end-to-end frame encryption is in [record-sfu.md](record-sfu.md). | Browser DTLS-SRTP plus frame encryption; HTTPS chunk upload with hash + resume; token = capability; no encoder, keeper chunk, or room-tone PUT without consent. | Home-grown RTP crypto; WAV on the relay. |
| **Fast** | Worklet off main thread; mix-minus is adds, not FFT. | WAV encode + OPFS in a worker; MM tests via `OfflineAudioContext`. | Main-thread `ScriptProcessorNode`. |

**Library policy:** prefer **use/bind** over transpile. Allowed later deps:
`extendable-media-recorder` (+ wav encoder) *or* a 100-line owned Worklet;
`@jitsi/rnnoise-wasm` on the monitor graph only; coturn as ops. Forbidden:
vendoring libwebrtc, rewriting AEC3, LiveKit in FOSS core for a 2–4 mesh.

## Test contract

Keeper capture has Vitest coverage under `gui/web/src/record/keeper/`. Mix-minus
ships `gui/web/src/audio/mixMinus.ts` + `mixMinus.test.ts` with MM1–MM9 (synthetic
tones, rendered spectra). Signaling is ephemeral (`services/record/signal.py`)
and must not appear in `record_commands`. Same as join continuity: numeric CI
bars, then a short human listen-through ([e2e-fixture-manual.md](e2e-fixture-manual.md)
pattern).
The live graph is Vitest next to
[`gui/web/src/audio/proxyEngine.test.ts`](../gui/web/src/audio/proxyEngine.test.ts).

**Why mix-minus is the hard one.** Electrical leak (local mic → own speakers,
or subtracting a delayed self from a program mix) is a graph bug and **must
fail CI**. Acoustic leak (speakers → room mic) is not something the page cancels
(it asks for no echo cancellation) and cannot be fully automated. The mesh rule "never play local" makes the
electrical case a **connectivity assertion**.

### Mix-minus + keeper bars (CI, `OfflineAudioContext`, synthetic tones)

Tone participants A=220 Hz, B=440 Hz, C=880 Hz, 48 kHz, −18 dBFS. No real
`getUserMedia` in unit tests.

| ID | Assertion | Bar |
|----|-----------|-----|
| MM1 | Listener A's speaker bus | 220 Hz ≤ **−50 dB** relative to A's mic tap; 440/880 within **±1.5 dB** of B/C taps. |
| MM2 | Permute for B and C | Same bars; N=2, 3, 4. |
| MM3 | Graph law | Local capture node not connected to `destination`; remote tracks are; sidetone (if present) is a labeled dry tap at documented gain. |
| MM4 | Mute B | A's bus: 440 Hz drops ≥ **40 dB**, 880 unchanged. B's keeper span during mute is **all zeros** (`keeper/session.test.ts`); file length continuous. |
| MM5 | Keeper ≠ monitor | A's WAV: 220 Hz within **3 dB** of dry tap; 440/880 ≤ **−50 dB**. |
| MM6 | No feedback | Impulse into local tap; speaker-bus energy does not grow over 1 s. |
| MM7 | Encoder does not duck monitor | Start "record": MM1 bars unchanged vs pre-roll. |
| MM8 | Roster change does not glitch | Start N=2 (A, B); add C at t=1 s; remove B at t=2 s. A's bus: 880 Hz reaches its MM1 level within **20 ms** of add, 440 Hz falls ≥ 40 dB within 20 ms of remove, 220 Hz stays ≤ −50 dB throughout; no sample-to-sample step > **−30 dBFS** at either transition (ramped, not cut). A's keeper is **bit-identical** to a run with no roster change. Pause at t=3 s / Resume at t=4 s: MM1 bars on A's bus unchanged throughout (monitor is not paused). |
| MM9 | Producer bus | Producer P joins N=3 (A, B, C): P's speaker bus has 220/440/880 each within **±1.5 dB** of the taps; P has **no** send track, **no** keeper file, and never called `getUserMedia`; A/B/C buses are unchanged vs MM1 (P adds nothing to anyone's mix). |
| INV1 | Invite closure (#370) | `tests/test_record_ws.py` `test_removed_invite_*`, `test_invite_closure_*`, `test_expired_lease_on_closed_invite_cannot_mint`, `test_join_mint_raises_invite_closed`, `test_invite_closed_closes_the_socket_with_4403`, `test_a_removal_with_no_known_link_closes_every_invite`, `test_the_host_is_never_the_unknown_removal`, `test_a_lease_does_not_cross_links`, `test_a_guest_on_an_old_link_cannot_land_in_the_new_room`; `tests/test_record_participants.py`; `tests/test_share_tokens_at_rest.py` (no token-derived byte in the project, exports or bundle); `useRecordSync.test.ts` (terminal `invite_closed`, including the `invalid_lease` → lease-less rejoin → `invite_closed` chain) and `GuestRoomApp.test.tsx` (axe-clean). |

MM1–MM9 live beside the graph (`gui/web/src/audio/mixMinus.ts` +
`mixMinus.test.ts`). Prefer rendered spectra over `connect()` spies alone —
spies miss a second accidental connection.
### Wiring e2e (Playwright)

Two, then three browser contexts inject oscillators through a test-only `MediaStream` hook compiled only with `VITE_SHARECUT_E2E=1` (release builds omit it and the build rejects assets with its markers). The US-1 scenario (`e2e/record-lobby.spec.ts`) records a remote interview end to end and the US-2 scenario (`e2e/record-host-reconnect.spec.ts`) survives host disconnects. Desktop (Tauri) recording stays manual (#193).

### Hard tab kill (manual, real Chrome)

1. Join and record, then Start.
2. After about 20 s, DevTools -> Application -> Storage shows `0.wav` growing and no `.crswap`.
3. Kill the tab (Task Manager -> End process), host Stop, reopen the link.
4. **Finish saving** ("We found part of your recording.") appears in the room, and the recovered WAV is about 20 s minus the last 2 s or less.

### Acoustic / golden-ear (not CI)

Headphones on; 2 then 3 people; "do I hear myself delayed?" must be **no**;
mute/unmute; host Start does not change monitor timbre; a phone guest without headphones sees the warning.

Silent PCM watchdog (hardware): during a take, hardware-mute the interface or
select a silent virtual device → "No sound is reaching the recorder." within
~5 s (host and guest); a suspended `AudioContext` (block autoplay, no gesture)
also alarms and Check mic recovers it; a dithered, very quiet but live mic
never alarms over 60 s; on Safari, take a phone call or let another app grab
audio mid-take and confirm the `interrupted` state alarms and Check mic reports
it; after sleep/wake or a backgrounded tab, no alarm on a healthy mic.

### Metering and clipping (CI)

Sample-peak clip regions are covered by `keeper/pcm.test.ts`,
`keeper/clipRegions.test.ts`, `keeper/session.test.ts`,
`keeper/clipCapture.integration.test.ts` (regions equal an independent scan of
the written WAV within 1 ms), `keeper/takeClipping.test.ts`, `alertGates.test.ts` (the clipping alert gate),
`upload/params.test.ts`, `tests/test_record_upload.py`,
`tests/test_record_landing.py` and `tests/test_clipping_regions.py`.

### Continuous keeper rolls

`keeper/rollingCapture.test.ts` covers exact resampling and split PCM, mute,
automatic completed-prefix upload while its tail is pending, delayed finalization,
failure/retry, Pause/Stop and reload at a small constructor-only sample limit.
`keeper/sessionFinish.test.ts` covers a take that starts while the last file is still
hashed, `keeper/captureGap.test.ts` covers sleep, bursts, drift and a full queue, and
`keeper/roomStart.test.ts` and `keeper/useKeeperCapture.gap.test.ts` cover the start and cut
of a file: gaps, a lost microphone, pauses, late snapshots and clock changes.
The real Chromium OPFS sync-worker and writable fallback seams are covered by
`keeper/rollingCapture.browser.test.tsx` (run from `gui/web`):

```sh
npx vitest run --config vitest.stories.config.ts src/record/keeper/rollingCapture.browser.test.tsx
```

These checks do not substitute for elapsed long-duration, production transport,
physical-device or relay listening proof.

### Rest of the contract (CI)

The pytest, Vitest and Playwright suites beside each feature hold the rest of the contract (`tests/test_record_*.py`, `gui/web/src/record/`, `gui/web/e2e*/record-*.spec.ts`). These bars must keep holding:

| Area | Bar | Test |
|------|-----|------|
| Consent | No keeper bytes until recording after consent; a guest keeper chunk needs the uploader in that take's roster (`403 consent required`) | `keeper/session.test.ts`, `tests/test_record_upload.py` |
| Late join | The clip starts at `join_offset_ms` within 1 sample; only segment 0 may ever be padded in-file | `tests/test_record_landing.py` |
| Leave / rejoin | One track, two clips, the second at its own offset within 1 sample | `tests/test_record_landing.py` |
| Pause / Resume | Nothing is written during a pause; Resume opens a new segment and the clips abut | `keeper/session.test.ts`, `tests/test_record_landing.py` |
| Takes | Take 2 lands 2 s after take 1, also while take 1 is still uploading | `tests/test_record_landing.py` |
| Live comments | A comment lands at its recording-clock time ± 0.25 s; one made while paused lands at the pause | `tests/test_record_live_comments.py` |
| Host reconnect | A host back after 10 s or more during a take finds it paused | `tests/test_record_reducer.py` |
| Silent PCM | 5 s of zero or missing PCM alarms; genuine quiet does not | `keeper/silenceWatchdog.test.ts` |
| Microphone prompt | "Still waiting" at 10 s and not before | `useMicPermission.test.ts` |
| Removed guest | The [removal limits](#removed-guests-6521) on every route and on the page | `tests/test_record_removed_send*.py`, `record/upload/removedSend.test.ts` |
| Guest video files | Written and read without sync access handles; a full disk keeps the audio | `keeper/videoFiles.test.ts`, `keeper/audioReserve.test.ts`, `e2e-video-upload/full-disk.spec.ts` |

Apple Safari is not automated.

## Opt-in two-hour recording proof (#4458)

The local [quality scorecard](quality-scorecard.md) has a repeatable synthetic
recording/keeper recovery proof. Run it from a provisioned checkout with a usable
FFmpeg/FFprobe pair (point the environment at the installed pair if it is not on
PATH). It never starts a network listener or connects to the public relay:

```bash
uv run python scripts/benchmark_record_session.py \
  --output /tmp/record-proof.json --scratch-parent /tmp
```

The default clocks **7,200 recording seconds** through the normal room Start,
Pause, Resume and Stop commands, advancing the wall clock rather than waiting
two hours. Each participant has two one-hour keeper segments at nominal 48 kHz
mono PCM16, because one uninterrupted two-hour keeper exceeds the normal
512 MiB assembled-segment cap. The five-second synthetic pause is excluded from
the recording clock. Parts default to 30 s (2,880,000 bytes at full length);
limits are validated, not changed. The disposable project, home, config, cache,
share registry/identity and relay configuration are isolated before importing
product services. The runner creates only its own scratch room and removes the
scratch files at exit; the new JSON report is the retained evidence.

The host and guest have deterministic, different low-amplitude sample patterns
with three unique physical-clock markers per segment. The host clock is exact;
the guest has a +50 ppm sample clock, declared start offsets of 100/200 ms at
Start/Resume, and an additional 25 ms physical capture delay. The physical
markers are sampled against those independent clocks. Initial keeper uploads
use the production upload service; the guest's final segment stops halfway.
The normal session service disconnects the guest, lands only completed files,
and ends the room. Reopening the project must report that the guest's take is
still missing, and the incomplete keeper must have no source or clip. The
normal scoped recovery link and local in-process recovery HTTP route then
read the acknowledged part status and upload the remaining parts, with ordinary
rate pacing and without changing authorization or upload limits. The final ACK
must report landed, the read model must report received, and replaying normal
landing must add no duplicate clips. The proof compares the independent WAV
hashes with both file-ACKed WAVs and saved raw sources, counts the four source
and clip registrations on two tracks, and scans the actual landed PCM for each
physical marker.

The report distinguishes **duration drift hint** (production sample-count vs
recording-clock observation) from **marker residual** (guest minus host marker
position through the production clip source-to-timeline mapping). It runs the
actual bundled `align_tracks` step on the landed *scratch model*, reads the
alignment artifact, and measures the mapped markers again. It does not invent
words, time-warp audio, apply a manual compensation, or waive the alignment review
requirement. The synthetic markers are not dialogue/bleed evidence: a
transcript-free gap plan, skipped/failed alignment or unmapped marker must not
be called aligned. The JSON keeps that distinction even when the storage proof
completes and the measured marker residual misses the proposed 10 ms target or
20 ms ceiling. `owner_acceptance` is always false for this local proof.

For a quick development replay of the same path:

```bash
uv run python scripts/benchmark_record_session.py \
  --segment-seconds 4 --part-seconds 1 --output /tmp/record-proof-short.json
```

The full run is opt-in, not a mandatory CI job; allow several GiB of temporary
disk. Unlike the browser capture/OPFS checks, it exercises actual long PCM and
local persistence/recovery. It does not model device capture, real speech
alignment, public relay transport, a browser's keeper store, or a real
network disconnect. The owner real two-device/public relay session, its
post-transcription alignment proof and the browser long-session proof remain
outstanding under #4458.

## Host recording over the shared socket

The host recording plane shares `/api/host/ws` with session presence and document updates; guest and producer `/api/rec/{token}/ws` connections stay separate. The host subscribes before joining and sends its recording Echo/Snapshot before queued events; closing one host tab leaves other tabs connected.

## Guest socket service work

Guest recording sockets run workspace setup, Join and each command in worker threads, sequentially per connection, and authorization checks run off the event loop with a final removal check at send. An active recording room refuses workspace quiescence and fenced Move with `move_room_open` before admission closes, so live sockets are undisturbed; an ended room drains with `1001` and connects during drain get `1013`.

## Looking in on a room (`?observe=1`)

A producer link may open `WS /api/rec/{token}/ws?observe=1` to look at the room before joining (producer role only; any other link sees nothing until Join).

- **Counted.** A looking socket takes an admission slot and no seat. The snapshot's `watchers` is the number looking now, including the looker's own, which the page subtracts before showing the line; it is process-local and never saved (so CLI and MCP state leave it out).
- **What it receives.** Only bare `Snapshot` frames with the guest filter and no comments: no Echo, target, lease key or `Signal`. It may send only a Join; anything else is answered with an error (`join_first`, or another code). A successful Join joins as producer in the same update that stops the count; `room_full` leaves it looking.
- **Cap.** At most 4 look in on a room; a fifth is closed 4429 `too many looking in`, after the link's socket limit (`PODCAST_GUEST_WS_RECORD_CONCURRENT`), room and invite checks.
- **Room pin and closed invite.** A record socket is closed 4403 `record room ended` rather than shown another room. A look on a closed invite (after a removal) is refused or closed 4403 before any frame showing the closure, preceded by one `invite_closed` Error with no room data; a revoked or reminted link gets a bare 4403. This closes looks only.
- **Leaving.** A clean close removes the count at once; a revoked link or ended room within one share recheck (30 s); a dead tab after the websocket keepalive (20 s ping and pong, about 40 s).
- **Who opens it.** The record page on a producer link once it has loaded the room. A 4403 ends the page's access (the Invite link closed cover after `invite_closed`, else the ended cover), except with a saved place from an earlier visit, where the look just stops and **Join to listen** uses it. Older servers ignore the query.

### Decision: A producer can look in before joining, and the room is told

<!-- decision
id: D-producer-preview-shown-to-room
status: accepted
date: 2026-11-16
decided-by: calebn
evidence:
- #3901
- Owner chose "Preview, shown to the room"
enforced-by:
- tests/test_record_ws.py::test_observer_gets_only_the_filtered_snapshot_mid_take
- tests/test_record_ws.py::test_observer_may_only_join
-->

A producer can preview the room before joining it, and people in the room see
that someone is looking in.

## Recording UI consistency checks

The Storybook recording catalog includes active and disconnected rooms, microphone loss, room-tone progress, clipping reports, upload and retry states and keeper recovery (see [GUI surface audit](gui-surface-audit.md)).

### Live take monitoring on the timeline

Keep the timeline open while recording: a labeled provisional band and a recording needle show the current take, even off the Record stage or with no saved tracks. Pause freezes it (Paused · Take N); Stop removes it, and landing then creates the clips (an `insert` or `replace` session stages them until Accept). The band represents the aggregate take clock, not participant media or a waveform. Its `timeline_start_sec` is derived with the same origin and tombstones as landing. It may extend the scrollable canvas but not the ruler or seek range, and never scrolls, seeks or changes playback or edit state.

## Docs-sync companions

This page is the owner for its docs-sync row. Also see: [Guest journeys § 6](../ux/pages/guest-journeys.md) and the [domain glossary](../ux/pages/domain-glossary.md).
