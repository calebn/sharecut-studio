# Keyboard shortcuts

ShareCut Studio shortcut reference for hosts and UX partners.

> **Google Docs:** use **Copy Markdown** on this UX site, then paste into Docs. Keep this page as the source of truth — it regenerates from the product keymap.

Live product cheatsheet: press **/** or **?** in ShareCut Studio.

Host capability matrix (GUI / MCP / CLI / skills): [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities).

<!-- keymap-cheatsheet:generated -->

> **Auto-generated** from [`gui/web/src/keymap/registry.ts`](https://github.com/calebn/sharecut-studio/blob/main/gui/web/src/keymap/registry.ts) and [`gui/web/src/commands/catalog.ts`](https://github.com/calebn/sharecut-studio/blob/main/gui/web/src/commands/catalog.ts). Do not edit by hand — run `make cheatsheet`.

Shortcuts dispatch through the ShareCut Studio command bus (`execute(id)`). Character keys (letters, digits, Space) are scoped by context (WCAG 2.1.4). **Mod** = ⌘ on macOS / Ctrl elsewhere. A **Scrub field** is a draggable number in the Inspector or a track header; while it has focus it keeps every key except Escape, so these shortcuts (Mod+Z, S, Backspace and the rest) do not run from it. A focused radio (a Person choice) keeps the bare arrow keys, and a segment of a segmented control (the track Kind) keeps Arrow Up and Down, so those keys do not move the track from there. A focused toast message that scrolls, and a phone's focused **Camera video** sheet, keep Arrow Up and Down, Page Up and Down, Home, End and Space to scroll.

Open the in-app cheatsheet with **/** or **?** while ShareCut Studio is focused.

A stage shortcut announces the new stage and moves focus into its content, including when Stage bar padding had focused the current tab. Direct tab activation leaves the announcement to the tab. The compact Stage menu uses the same announcement path as a shortcut.

## transport

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `Space` | Play / pause (`transport.togglePlay`) | Timeline or Script focused, the Video studio open, or reviewing switches | Plays from any focused item (Enter selects); Shift+Space is Hear |
| `K` | Pause and return (`transport.stop`) | Always (when not typing in a field or on a focused Scrub field) | K alone pauses and returns; Mod+K splits at the playhead |
| `J` | Play in reverse (-1×, -2×, -4×) (`transport.shuttleBack`) | Always (when not typing in a field or on a focused Scrub field) | Plays in reverse at -1×, then -2× and -4× on repeats; L, K or Space returns to your speed |
| `L` | Speed up (your speed, 2×, 4×) (`transport.shuttleForward`) | Always (when not typing in a field or on a focused Scrub field) | Plays at your playback speed, then 2× and 4× on repeats; K or Space stops at it and J plays in reverse |
| `Shift+.` | Playback speed (`transport.cyclePlaybackSpeed`) | Host, or a review link that plays a published version (when not typing in a field or on a focused Scrub field) | Shift+.: cycles 1×, 1.25×, 1.5×, 2× — Bare . opens the Action bar's More menu on the Edit stage |
| `A` | Hear the original while held (`transport.hearOriginal`) | editStage | A with no suggestion selected: hold to hear the original (the Player's Original button) |
| No key | Refresh mix (`render.refreshMix`) | Refresh mix allowed | Commands and shortcuts only: rebuild stems/premix |

## navigation

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `Mod+1` | Go to Record (`stage.record`) | Project loaded, host only | Mod+1; a browser tab may keep Mod+1–5 for tab switching, so use the Stage bar there (desktop app unaffected) |
| `Mod+2` | Go to Prepare (`stage.prepare`) | Project loaded, host only | Mod+2; a browser tab may keep Mod+1–5 for tab switching, so use the Stage bar there (desktop app unaffected) |
| `Mod+3` | Go to Edit (`stage.edit`) | Project loaded, host or editor link | Mod+3; a browser tab may keep Mod+1–5 for tab switching, so use the Stage bar there (desktop app unaffected) |
| `Mod+4` | Go to Review (`stage.review`) | Project loaded | Mod+4; a browser tab may keep Mod+1–5 for tab switching, so use the Stage bar there (desktop app unaffected) |
| `Mod+5` | Go to Deliver (`stage.deliver`) | Project loaded, host or editor link | Mod+5; a browser tab may keep Mod+1–5 for tab switching, so use the Stage bar there (desktop app unaffected) |
| `Mod+Enter` | Take the hand-off (`stage.handoff`) | Prepare stage with an available hand-off (host) | Mod+Enter: the open stage's hand-off button, Prepare today |
| `ArrowLeft` | Nudge playhead back (`navigation.nudgePlayheadBack`) | Always (when not typing in a field or on a focused Scrub field) | Shift for 5 seconds |
| `ArrowRight` | Nudge playhead forward (`navigation.nudgePlayheadForward`) | Always (when not typing in a field or on a focused Scrub field) | Shift for 5 seconds |
| `Home` | Go to start (`navigation.goToStart`) | Always (when not typing in a field or on a focused Scrub field) | Also Mod+ArrowLeft (laptops without Home) |
| `Mod+ArrowLeft` | Go to start (`navigation.goToStart`) | Always (when not typing in a field or on a focused Scrub field) | Mod+ArrowLeft: Home alias for laptops |
| `End` | Go to end (`navigation.goToEnd`) | Always (when not typing in a field or on a focused Scrub field) | Also Mod+ArrowRight (laptops without End) |
| `Mod+ArrowRight` | Go to end (`navigation.goToEnd`) | Always (when not typing in a field or on a focused Scrub field) | Mod+ArrowRight: End alias for laptops |

## history

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `Mod+Z` | Undo (`history.undo`) | Something to undo (host or Editor) | Mod+Z |
| `Mod+Shift+Z` | Redo (`history.redo`) | Something to redo (host or Editor) | Mod+Shift+Z |
| `Escape` | Return to now (`history.returnToNow`) | Viewing an earlier point from History (host) | Esc while viewing an earlier point with the History sheet closed; an open sheet takes Esc first |

## edit

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `F2` | Edit focused transcript word (`transcript.editWordInline`) | Host or an editor link, words loaded | F2: Fix text on the selected word |
| `Mod+F` | Find and replace transcript (`transcript.findReplace`) | Host or an editor link, words loaded | Mod+F: opens Script Find outside a focused text field. Finds phrases across speaker turns. Replace changes the current match and Replace all changes every match, each as one undo step |
| `Escape` | Clear selection (`edit.clearSelection`) | hasInspectorSelection | Drops an armed range draft first, then closes the Inspector, then clears the selection and track targeting |
| `Tab` | Next occurrence (`edit.nextOccurrence`) | afterCutActive | After a words cut, selects the next place the same words were said; Shift+Tab the previous |
| `ArrowLeft` | Set clip fade (`edit.setClipFade`) | focusedFadeHandle | Left/Right 1 ms; Shift 10 ms. Release to save; Escape cancels. |
| `ArrowLeft` | Trim clip edge (`edit.trimClipEdge`) | focusedTrimHandle | Left/Right 10 ms; Shift 100 ms. Release to save; Escape cancels. |
| `]` | Next handle (`timeline.focusNextHandle`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: its first handle, then each next one; Escape returns to the clip |
| `[` | Previous handle (`timeline.focusPreviousHandle`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: its last handle, then each earlier one; Escape returns to the clip |
| `ArrowDown` | Next lane (`timeline.focusLaneBelow`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: the item that covers its start, else the nearest, in the lane below |
| `ArrowUp` | Previous lane (`timeline.focusLaneAbove`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: the item that covers its start, else the nearest, in the lane above; after Next lane it returns to where you left |
| `PageDown` | Jump ten items later (`timeline.focusLaterItem`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: ten items later in its lane, stopping at the last |
| `PageUp` | Jump ten items earlier (`timeline.focusEarlierItem`) | A clip, suggestion or one of its handles focused | On a focused clip or suggestion: ten items earlier in its lane, stopping at the first |
| `Mod+C` | Copy (`edit.copy`) | editStage | Mod+C |
| `Mod+X` | Cut (`edit.cut`) | editStagePass12 | Mod+X |
| `Mod+V` | Paste (`edit.paste`) | editStagePass12 | Mod+V: same-track at playhead |
| `Backspace` | Remove track (`track.remove`) | editStageTrackInspector | Before edit.delete: inspector track selection only |
| `ArrowUp` | Move track up (`track.moveUp`) | editStageMoveSelectedTrackUp | Inspector track selected |
| `ArrowDown` | Move track down (`track.moveDown`) | editStageMoveSelectedTrackDown | Inspector track selected |
| `Shift+F10` | Create here (`create.menu`) | Timeline focused | Shift+F10: create menu at the focused target or the playhead; the Menu key too |
| `Backspace` | Cut selection (`edit.delete`) | editStageStructural | Backspace or Delete: with only a caret in the Script, Backspace cuts the word before it; on a cut, shorten, lower or leave suggestion this applies its own action (a leave keeps the audio); on a split, an exact range or a suggestion with no accept action it approves, and there is no separate bare accept key; X keeps or rejects |
| `Mod+Backspace` | Ripple delete clip (`edit.rippleDelete`) | editStageStructural | Mod+Backspace |
| `Mod+K` | Split at playhead (`edit.bladeCut`) | editStageStructural | Mod+K: split at the playhead — Mod+K splits; K alone pauses and returns |
| `Mod+A` | Select all tracks (`track.selectAll`) | Timeline focused | Mod+A: Logic-style track targeting |
| `Mod+Shift+A` | Deselect all tracks (`track.deselectAll`) | Timeline focused | Mod+Shift+A: Logic-style; empty targeting |
| `M` | Mute (`edit.mute`) | Project loaded, on a link with a timeline | M mutes what is selected (words, a range, a clip), else the targeted track; with a room open, M mutes your mic instead |
| `Shift+S` | Toggle track solo (`track.soloToggle`) | Project loaded, on a link with a timeline | Shift+S: S is Split |
| `S` | Split (`edit.split`) | editStageStructural | S: split at the playhead, or at both edges of the selected words or range, as one undo step — S splits; Shift+S solos the targeted track; Mod+K splits at the playhead |
| `Shift+Space` | Hear (`edit.hear`) | editStage | Shift+Space: hear the selection |
| `A` | Hear before (`edit.hearBefore`) | suggestionSelected | A: the suggestion as it is now |
| `B` | Hear after (`edit.hearAfter`) | editStage | B: hear the suggestion applied |
| `X` | Keep (`edit.keep`) | editStage | X: keep what is cut or reject the selected suggestion; Mod+X is Cut to the clipboard |
| `I` | Inspect (`edit.inspect`) | editStage | I: open or close the Inspector for the selection; Mod+I is Import |
| `.` | More (`edit.more`) | editStage | .: open the Action bar's More menu; Shift+. is Playback speed |
| `C` | Add comment (`comment.draftAt`) | Host or a link that can comment | C: comment on the selection, else at the playhead; Mod+C is Copy |
| `Shift+C` | Add chapter at playhead (`edit.addChapter`) | canEditChapters | Shift+C: add a chapter at the playhead |
| No key | New track (`track.add`) | editStageIngest | Commands and shortcuts only |
| `Mod+I` | Import audio… (`media.import`) | Media ingest allowed | Mod+I: Menu or drop on arrange |

## view

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `=` | Zoom in (`view.zoomIn`) | Timeline focused | Timeline focused; also numpad + |
| `-` | Zoom out (`view.zoomOut`) | Timeline focused | Timeline focused; also numpad - |
| `Z` | Zoom to selection (`view.zoomToSelection`) | editStage | Edit stage; Mod+Z is Undo |
| `\` | Fit session width (`view.fit`) | Timeline focused | Timeline focused |
| `T` | Show or hide Script (`view.toggleScript`) | Project loaded, on a link with a timeline | Edit stage |
| `Shift+T` | Script focus (`view.scriptFocus`) | Project loaded, on a link with a timeline | Shift+T: Edit stage |
| `Shift+ArrowUp` | Waveform amplitude zoom in (`view.waveformZoomIn`) | Timeline focused | Shift+ArrowUp: timeline focused |
| `Shift+ArrowDown` | Waveform amplitude zoom out (`view.waveformZoomOut`) | Timeline focused | Shift+ArrowDown: timeline focused |
| `Alt+=` | Increase track height (`view.trackHeightIncrease`) | Timeline focused | Alt+=: timeline focused; 72 / 104 / 144 / 192 / 240 px |
| `Alt+-` | Decrease track height (`view.trackHeightDecrease`) | Timeline focused | Alt+-: timeline focused |

## ui

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `Escape` | Dismiss message (`feedback.dismiss`) | A message is showing | After the selection and Follow: Esc dismisses the newest message when focus is not in a field |
| `F8` | Focus message (`feedback.focusToast`) | A message is showing | F8: moves keyboard focus to the newest message |
| `C` | Record marker (`record.marker`) | recordStageActive | C on the Record stage: live marker; elsewhere C comments — C drops a marker only on the Record stage; otherwise C comments |
| `M` | Mute your mic in the room (`room.mute`) | roomKeysActive | M mutes your mic while a room is open; otherwise M mutes |
| `R` | Record (`room.take`) | roomTakeIdle | R starts a take; hold R to stop it |
| `R` | Stop take (`room.stop`) | roomTakeLive | Hold R for 600 ms to stop the take |
| `P` | Pause or resume take (`room.pause`) | roomTakeLive |  |
| `/` | Commands and shortcuts (`ui.toggleCommandPalette`) | Always (when not typing in a field or on a focused Scrub field) | Also Shift+/ |
| No key | Export full mix (`export.bounce`) | Loaded host project | Commands and shortcuts only: exports the whole episode's audible tracks in place (export/bounces/) |
| `Mod+E` | Export deliverables… (`export.deliverables`) | canExportDeliverables | Mod+E: with one range or words selected, exports that range unmastered in place (export/bounces/) and keeps the stage; otherwise opens Deliver for the mastered export/ via PipelineService (or starts Editor export when offered). The Edit action bar Export verb also exports the tracks or the whole episode unmastered in place |
| No key | New project… (`project.new`) | Host project management | Commands and shortcuts only |
| `Mod+O` | All projects (`project.home`) | Host project management | Mod+O: Home. Open project… is in Commands and shortcuts |

## presence

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `Escape` | Stop following (`presence.unfollow`) | While following another client | After the selection: Esc clears what is selected, then stops following |

## video

| Shortcut | Command | When | Notes |
|----------|---------|------|-------|
| `1–9` | Switch to camera (`video.switchAngle`) | A project with cameras, in Edit or with the Video studio open (desktop or tablet) | 1–9 by key position, number pad too. Where that key types a shortcut on your layout (AZERTY -), hold Shift for the camera. Playing: from the playhead until the next key, a pause, a seek or Esc. Paused: from the playhead to the next cut. With a range selected: over the range. While reviewing or with a shot selected: that shot's angle |
| `Alt+1–9` | Preview camera while held (`video.previewAngle`) | A project with cameras and its picture on screen, in Edit or in the Video studio | Alt+1–9. Chrome on Linux may keep Alt+1–8 for tab switching (desktop app unaffected) |
| `Shift+V` | Show or hide picture (`video.togglePicture`) | A project with cameras, in Edit with the Script beside the timeline | Shift+V: Edit stage, on a project with video |
| `W` | Switch to the wide (`video.wide`) | A project with cameras, in Edit or with the Video studio open (desktop or tablet) | Same rules as 1–9 |
| `G` | Switch to a grid (`video.grid`) | A project with cameras, in Edit or with the Video studio open (desktop or tablet) | G again cycles 2-up, 3-up, 4-up |
| `Escape` | End live switch (`video.endLivePin`) | A live camera switch is running | Keeps what was switched up to the playhead |
| `Escape` | Done reviewing (`video.endReview`) | While reviewing the director's switches, in Edit or with the Video studio open (desktop or tablet) | Stops stepping through the director's switches |
| `ArrowLeft` | Previous switch (`video.reviewPrev`) | While reviewing the director's switches, in Edit or with the Video studio open (desktop or tablet) | Goes back one unreviewed switch and plays it |
| `ArrowRight` | Next switch (`video.reviewNext`) | While reviewing the director's switches, in Edit or with the Video studio open (desktop or tablet) | Goes on to the next unreviewed switch and plays it. Does not mark it |
| `Enter` | Mark reviewed (`video.markReviewed`) | While reviewing the director's switches, in Edit or with the Video studio open (desktop or tablet) | Keeps this switch and goes to the next |

## Commands without default keys

Available via toolbar / `execute`; some also appear in Commands and shortcuts (`/` or `?`). Commands that need caller-provided arguments, such as `comment.resolve`, or a timeline/transcript target are omitted from its runnable Actions. Argument-taking commands can run through `execute` with their input; contextual actions run from their owning controls, which may use gesture or API paths. The catalog's `palette` flag changes visibility, not permissions. Agents use session/document APIs — not these ids.

| Command | Id | When | Notes |
|---------|----|------|-------|
| Select word | `edit.selectWord` | editStage | Select in the phone action dock, after a tap on a Script word |
| Restore original audio | `edit.restoreClipBleed` | Loaded host project | Restore the selected automatic region in this clip. Host only. |
| Roll clip join | `edit.rollClipJoin` | Host or shared edit mode | Join diamond + transcript boundary roll both edges |
| Set clip gain | `edit.setClipGain` | Host or shared edit mode | Gain field in the clip inspector (-60 to +12 dB, 0.5 dB steps); with several clips selected it adjusts each by the relative delta |
| Set clip auto reduction | `edit.setClipAutoReduction` | Host or shared edit mode | Auto reduction switch in the clip inspector turns automatic audio reduction on or off for one clip |
| Set clip join | `edit.setClipJoin` | Host or shared edit mode | Join type on the Seam bar and in the clip inspector, Length in the clip inspector and the Seam sheet; the timeline Seam diamond opens the bar |
| Move clips | `edit.moveClips` | Host or shared edit mode | Args: { clips: non-empty list } — Clip inspector Apply move or pointer body drag; one clip or a multi-selection. Inspector placementToken is rechecked inside the mutation queue. |
| Seek playhead | `transport.seek` | Always (when not typing in a field or on a focused Scrub field) | Args: { sec: number } |
| Audition Full mix / Edited stems / Original | `transport.audition` | Project loaded | Args: { mode: mix \| fx \| raw } |
| Follow | `presence.follow` | Always (when not typing in a field or on a focused Scrub field) | Args: { clientId: string } |
| Go to where they are | `presence.goTo` | Always (when not typing in a field or on a focused Scrub field) | Args: { clientId: string }. Opens their stage and moves the playhead to theirs once; it does not follow |
| Resolve comment | `comment.resolve` | Loaded host project | Args: { commentId: string, resolved: boolean, by: string } — host only; use a comment's Resolve/Reopen control |
| Undo message | `feedback.undoToast` | A message is showing | Runs Undo on the shown toast when available |
| Deliver: Episode file | `stage.deliverEpisode` | Project loaded, host or editor link | Deep link to deliver/episode |
| Deliver: Chapters | `stage.deliverChapters` | Project loaded, host or editor link | Deep link to deliver/chapters |
| Deliver: Listen link | `stage.deliverListen` | Loaded host project | Deep link to deliver/listen (host only) |
| Deliver: Show notes and feed | `stage.deliverFeed` | Project loaded, host or editor link | Deep link to deliver/feed |
| Deliver: Clips | `stage.deliverClips` | Loaded host project | Deep link to deliver/clips (host only) |
| Open history | `edit.history` | Host or shared edit mode | Opens the History sheet, which stays reachable when Undo and Redo are both empty. Host or Editor. |
| View this point | `history.preview` | Loaded host project | Shows an earlier step or a snapshot in the banner without changing the project. Host only. |
| Go back to this | `history.goBack` | Viewing an earlier point from History (host) | Makes the point you are viewing the project again, as one new step that Undo reverses. Host only. |
| Save a snapshot… | `history.saveSnapshot` | Loaded host project | Names the current state (or the point you are viewing) so you can go back to it later. Adds no step. Host only. |
| Pin or unpin the shot | `video.togglePin` | A shot selected in a project with cameras | Pins the selected shot to its camera so the director leaves it alone, or gives a pinned shot back. |
| Change a shot's angle | `video.setShotAngle` | A shot selected in a project with cameras | Shows another camera, the wide or a grid in the selected shot and pins it. |
| Review switches | `video.review` | The director made switches you have not reviewed | Steps through the director's switches that you have not reviewed, starting at the playhead. |
| Mark all reviewed | `video.markAllReviewed` | The director made switches you have not reviewed | Keeps every director switch so edits do not re-cut them. |
| Direct the show | `video.directTheShow` | Two synced cameras and the director off | Lets ShareCut cut between your cameras as people talk. Undo takes it all back. |
| Play range | `range.play` | Project loaded |  |
| Cut selected range | `range.cut` | Edit stage, or a link that suggests edits |  |
| Mute selected range | `range.mute` | Edit stage, or a link that suggests edits |  |
| Save as segment | `segment.save` | Host in Edit with a saveable selection | Opens the Save as segment card for the selected clips or range. The Action bar's More menu and Commands and shortcuts offer it. Host only; the library is outside the project, so it has no Undo |
| Insert segment | `segment.insert` | Host in Edit with a project loaded | Opens the Insert segment card: pick a library segment, a position (start, end or playhead) and whether the rest moves later, read the preview, then insert. The Action bar offers it at the playhead and in More for a clip or range; Commands and shortcuts also offers it. Host only; by default inserting moves later audio, except a music segment, which starts on Play over the episode, and Play over the episode adds it on new tracks without moving anything; either is one Undo step |
| Fill range with room tone | `range.fillRoomTone` | editStage |  |
| Move to speaker | `range.moveSpeakerLane` | Project loaded | Args: { toLaneId }. The Action bar's More menu shows Move to {speaker} on one split lane |
| Comment on range | `range.comment` | Host or a link that can comment |  |
| Export selected range | `range.bounce` | Loaded host project |  |
| Select a range | `range.arm` | Project loaded; a link needs Editor access |  |
| Toggle track mute | `track.muteToggle` | Project loaded, on a link with a timeline | Mute (edit.mute) on one or more selected tracks: saved mix mute (SetTrackMute) for the host and editors; listen-only mute for other guests. Mutes all while any plays, else unmutes all (Args: { trackId? }, that track only) |
| Set track volume | `track.setVolume` | Host or shared edit mode | Args: { trackId?, db }: SetTrackFader, the saved volume on top of staging gain (-60 to +12 dB) |
| Clear solo | `track.clearSolo` | Project loaded, on a link with a timeline | Unsolo every track: the Solo on chip above the track headers, phone status row and Mix sheet (listen-only, no key) |
| Back to playhead | `view.followPlayhead` | editStage | Follow the playhead again during playback and bring it into view in the timeline (no default key) |
| Show selection | `view.revealSelection` | hasInspectorSelection | Scroll the timeline and the Script back to the selection when the Action bar is pinned away from it, even just after a scroll of your own, and unpin both while playing; a view move on desktop and tablet, a seek of the playhead to the selection's start on the phone (fixed playhead), no key |
| Fit tracks to window height | `view.fitTracksHeight` | Project loaded, on a link with a timeline | Toggle: fill the stage height, or a fixed track height |
| Snap to cut points | `view.toggleSnap` | Project loaded, on a link with a timeline | The Snap magnet above the track headers: moves, trims and the suggestion Start/End pull to nearby cut points. Alt inverts it for one gesture |
| Export transcript… | `export.transcript` | Loaded host project | Go to deliver/episode/transcript and focus the transcript Export |
| Export DAW session | `export.dawSession` | Loaded host project | Go to deliver/episode/daw and focus the DAW format |
| Share… | `share.manage` | Loaded host project | Open the Invite sheet on any stage: review, record and listen links. Args: at = record to open at the Record links |
| Create record room | `record.createRoom` | Loaded host project | Mint guest + producer links in place; copyLink false skips copying |
| Copy guest link | `record.copyGuestLink` | Host, with a record room open | Copy the open record room's guest link |
| Start recording | `record.start` | Host, with a record room open |  |
| Capture room tone | `record.roomTone` | Host, with a record room open | Record 1 minute of room tone on ready devices between takes. Replace the host's saved room tone in Devices. |
| Quiet please countdown | `record.setPreRoll` | Host, with a record room open | Turn the 3 second countdown before the first take on or off (args { enabled? }; no args toggles). New rooms keep the choice |
| Set session target | `record.setTarget` | Host, with a record room open | Args: { target } — start, end, insert, or replace |
| Pause recording | `record.pause` | Host, with a record room open |  |
| Resume recording | `record.resume` | Host, with a record room open |  |
| Stop recording | `record.stop` | Host, with a record room open |  |
| Land recording on timeline | `record.land` | Host, with a record room open |  |
| Connect agent… | `mcp.connect` | Host project management | Copy the local connection address for an AI app |
| Report a problem… | `help.diagnosticsBundle` | Host project management | Host-only sanitized diagnostics zip for bug reports |
| Guides | `help.guides` | Always (when not typing in a field or on a focused Scrub field) | Opens the documentation site in a new tab |
| Manage models… | `models.open` | Host project management | Host-only sheet listing every model by what it does, with its state, size and a Get |
| Segment library | `segment.library` | Host project management | Opens the existing Segment library sheet from Home or a project |
| Storage | `storage.open` | Host project management | Host-only sheet for the open episode, from Settings: where originals are kept, Copy now, Free up space, Get originals back, and this computer's buckets |
| Settings… | `settings.open` | Host project management | Host-only sheet from the app menu: Appearance, Saved in, Longest automatic join fade, Show other people's pointers, Storage, Models, and Commands and shortcuts; desktop app: Cmd+, (macOS), Ctrl+, (Linux) |
| Open project… | `project.open` | Host project management | No key (Mod+O is project.home); OS dialog via local engine; Home's Open other… path field when there is none. Args: { path?: string } opens that episode without the picker (the Projects group in Commands and shortcuts) |
| Merge speaker tracks | `track.mergeLane` | Project loaded | Args: { trackId, intoTrackId }. A Source card's More menu shows Merge {speaker} into {speaker} for the tracks of one speaker split; MergeSpeakerLane, with an Undo toast |
| Split speakers… | `track.splitSpeakers` | editStageSplitSpeakers | Opens Prepare in the Split speakers panel for the inspector track (args { trackId? }); supports voice count (2 to 8), optional names and samples, Find voices preview, and 1-undo Apply split |
| Extract bleed from mixed tracks | `track.extractBleed` | Loaded host project | Separates strong bleed from mixed tracks on the host; undoable from History |
| Extract room tone | `track.extractRoomTone` | editStageTrackInspector | Cuts a room-tone bed from the inspector track's own quiet stretch (args { trackId? }); later fills use it. ExtractRoomToneBed, one undo step; a recorded bed is left alone |
| Remove extracted room tone | `track.clearRoomTone` | editStageTrackInspector | Takes the cut room-tone bed off the inspector track (args { trackId? }); a recorded bed is never removed. ClearExtractedRoomToneBed, one undo step |
| Use room tone from a session | `track.replaceRoomTone` | editStageTrackInspector | Gives the inspector track the room tone a record session kept (args { trackId?, sessionId, participantId }); the earlier bed returns with Undo. ReplaceRoomToneBed, one undo step |
| Keep current room tone | `track.keepRoomTone` | editStageTrackInspector | Keeps the inspector track's room tone over a record session's new bed (args { trackId?, sessionId, participantId }); the new bed stays available to Use room tone from a session. KeepRoomToneBed, no project change and no undo step |
| Duck music under speech | `track.duckUnderSpeech` | Loaded host project | Lowers every music track while people speak. Plans with a dry run, then applies that plan (args { planToken? } from the inspector row). ApplyDucking, one undo step for all tracks; after a cut the next mix lays the dips where the speech is now, unless you edited one |
| Reorder track | `track.reorder` | editStageIngest | Args: { trackId?, index }: ReorderTrack; drag headers use skipWhen |
| Adjust word timing | `transcript.adjustTiming` | Loaded host project | Source-clock boundaries for the selected transcript word |
| Extend transcript range | `transcript.extendRange` | Project loaded | Args: { edge: 'start' \| 'end', by: 1 \| -1, reveal?: { shownOn: ['script' \| 'timeline'] } }: moves one edge of the selected word range by one word; a selection change only (#1029), and the surface not named in reveal.shownOn follows the moved range |
| Ignore / restore transcript words | `transcript.ignoreWords` | Project loaded | Args: { trackId?, startWordIndex?, endWordIndex?, ignored? }: struck through and muted at render, no cut (#633); host-only |
| Apply the word list to the transcript | `transcript.applyWordList` | Loaded host project | Prepare's Apply to transcript button (host only): fixes the words already in the transcript with the episode word list; ApplyWordList, one undo step, nothing when no word changes |
| Show cut away | `view.showCutAway` | Project loaded, on a link with a timeline |  |
| Add envelope point | `envelope.addPoint` | Host or shared edit mode | Args: { trackId: string, atTime: number } → the volume layer must be showing (the Create menu turns it on first); SetEnvelope with a point at the envelope's current level there; the touch create menu |
| Record here | `record.here` | Loaded host project | Args: { atTime?: number } → open Record with an Insert target at that time (the create menu), else at the playhead; an empty timeline opens Record with its default target; host only |

## Governance

- New shortcuts: add a `KEY_BINDINGS` row in `gui/web/src/keymap/registry.ts` (label, category and `when` come from `COMMANDS` in `gui/web/src/commands/catalog.ts`) + `commands/` handler; call `execute` from buttons.
- Never add a second window `keydown` listener — see `gui/web/src/commands/governance.test.ts`.
- Regenerate this page: `make cheatsheet`. CI/pre-commit: `make cheatsheet-check`.
<!-- /keymap-cheatsheet:generated -->

## Related

- [Screen inventory](#/screens)
- Capabilities catalog: [docs.sharecut.studio/#/capabilities](https://docs.sharecut.studio/#/capabilities)
- Engineer doc: [docs/daw-shortcuts.md](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-shortcuts.md)
- Command bus: [docs/daw-editing.md](https://github.com/calebn/sharecut-studio/blob/main/docs/daw-editing.md)
