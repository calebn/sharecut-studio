/** Generated from contracts/capabilities.manifest.json — do not edit by hand. */

export type CapabilityCopy = {
  label: string;
  tooltip?: string;
  tooltip_pressed?: string;
  toggle?: boolean;
};

export const CAPABILITY_COPY: Record<string, CapabilityCopy> = {
  "daw.transport.togglePlay": {
    label: "Play / pause",
    tooltip: "Play / pause",
  },
  "daw.transport.seek": { label: "Seek playhead" },
  "daw.transport.stop": {
    label: "Pause and return",
    tooltip: "Pause and return to where playback started",
  },
  "daw.transport.shuttleBack": {
    label: "Play in reverse (-1×, -2×, -4×)",
    tooltip: "Play in reverse at -1×, then step to -2× and -4×",
  },
  "daw.transport.shuttleForward": {
    label: "Speed up (your speed, 2×, 4×)",
    tooltip: "Play at your speed, then step to 2× and 4×",
  },
  "daw.transport.playbackSpeed": {
    label: "Playback speed",
    tooltip: "Cycle 1×, 1.25×, 1.5×, 2×",
  },
  "daw.transport.audition": {
    label: "Audition Full mix / Edited stems / Original",
    tooltip: "Audition Full mix, Edited stems, or Original",
  },
  "daw.transport.hearOriginal": {
    label: "Hear the original while held",
    tooltip: "Hold A with no suggestion selected to hear the original",
  },
  "daw.presence.follow": { label: "Follow", tooltip: "Follow this person" },
  "daw.presence.goTo": {
    label: "Go to where they are",
    tooltip: "Open their stage and move to their playhead, once",
  },
  "daw.presence.unfollow": {
    label: "Stop following",
    tooltip: "Stop following",
  },
  "daw.edit.clearSelection": {
    label: "Clear selection",
    tooltip: "Clear selection",
  },
  "daw.feedback.dismiss": {
    label: "Dismiss message",
    tooltip: "Dismiss the newest message",
  },
  "daw.feedback.focusToast": {
    label: "Focus message",
    tooltip: "Move focus to the newest message",
  },
  "daw.feedback.undoToast": {
    label: "Undo message",
    tooltip: "Undo the change shown in the newest message",
  },
  "daw.edit.nextOccurrence": {
    label: "Next occurrence",
    tooltip: "Jump to the next place you said the same words",
  },
  "daw.create.menu": {
    label: "Create here",
    tooltip:
      "Open the create menu over the focused timeline target, else at the playhead on the selected track",
  },
  "daw.review.resolveComment": {
    label: "Resolve comment",
    tooltip: "Resolve this comment",
  },
  "daw.review.applySuggestedActions": {
    label: "Apply suggested actions",
    tooltip:
      "Give a list of sounds each its own suggested action in one undo step",
  },
  "daw.navigation.nudgePlayheadBack": { label: "Nudge playhead back" },
  "daw.navigation.nudgePlayheadForward": { label: "Nudge playhead forward" },
  "daw.navigation.goToStart": { label: "Go to start", tooltip: "Go to start" },
  "daw.navigation.goToEnd": { label: "Go to end", tooltip: "Go to end" },
  "daw.edit.bladeCut": {
    label: "Split at playhead",
    tooltip: "Split at the playhead, or Alt-click at the pointer",
  },
  "daw.edit.delete": {
    label: "Cut selection",
    tooltip:
      "Cut the selection, or with only a caret in the Script, the word before it",
  },
  "daw.track.remove": { label: "Remove track", tooltip: "Remove track" },
  "daw.track.mergeLane": {
    label: "Merge speaker tracks",
    tooltip: "Put two tracks of one person together",
  },
  "daw.track.splitSpeakers": {
    label: "Split speakers…",
    tooltip: "Split this track into one track per speaker",
  },
  "daw.track.extractBleed": {
    label: "Extract bleed from mixed tracks",
    tooltip: "Separate bleed from mixed dialogue tracks",
  },
  "daw.track.extractRoomTone": {
    label: "Extract room tone",
    tooltip: "Cut a room-tone bed from this track's own quiet stretch",
  },
  "daw.track.clearRoomTone": {
    label: "Remove extracted room tone",
    tooltip: "Take the cut room-tone bed off this track",
  },
  "daw.track.replaceRoomTone": {
    label: "Use room tone from a session",
    tooltip: "Give this track the room tone a recording session kept",
  },
  "daw.track.keepRoomTone": {
    label: "Keep current room tone",
    tooltip: "Keep this track's room tone and leave a new recording's unused",
  },
  "daw.track.duckUnderSpeech": {
    label: "Duck music under speech",
    tooltip: "Lower every music track while people speak",
  },
  "daw.track.reorder": { label: "Reorder track", tooltip: "Reorder track" },
  "daw.track.moveUp": { label: "Move track up", tooltip: "Move track up" },
  "daw.track.moveDown": {
    label: "Move track down",
    tooltip: "Move track down",
  },
  "daw.edit.rippleDelete": {
    label: "Ripple delete clip",
    tooltip: "Ripple delete clip",
  },
  "daw.edit.copy": { label: "Copy" },
  "daw.edit.cut": { label: "Cut" },
  "daw.edit.paste": {
    label: "Paste",
    tooltip:
      "Paste the copied range at the playhead, or at the held time from the Create menu",
  },
  "daw.track.selectAll": {
    label: "Select all tracks",
    tooltip: "Select all tracks",
  },
  "daw.track.deselectAll": {
    label: "Deselect all tracks",
    tooltip: "Deselect all tracks",
  },
  "daw.track.muteToggle": {
    label: "Toggle track mute",
    tooltip: "Toggle track mute",
  },
  "daw.track.soloToggle": {
    label: "Toggle track solo",
    tooltip: "Toggle track solo",
  },
  "daw.track.clearSolo": {
    label: "Clear solo",
    tooltip:
      "Other tracks are silent for you only. Clear solo plays every track again",
  },
  "daw.track.setVolume": {
    label: "Set track volume",
    tooltip: "Set track volume",
  },
  "daw.view.zoomIn": { label: "Zoom in", tooltip: "Zoom in" },
  "daw.view.zoomOut": { label: "Zoom out", tooltip: "Zoom out" },
  "daw.view.zoomToSelection": {
    label: "Zoom to selection",
    tooltip: "Zoom the timeline to the selection",
  },
  "daw.view.fit": { label: "Fit session width", tooltip: "Fit session width" },
  "daw.view.followPlayhead": {
    label: "Back to playhead",
    tooltip: "Follow the playhead again during playback",
  },
  "daw.view.revealSelection": {
    label: "Show selection",
    tooltip:
      "Scroll the timeline back to the selection (seeks the playhead on the phone)",
  },
  "daw.stage.record": { label: "Go to Record", tooltip: "Go to Record" },
  "daw.stage.prepare": { label: "Go to Prepare", tooltip: "Go to Prepare" },
  "daw.stage.edit": {
    label: "Go to Edit",
    tooltip: "Go to Edit; again on Edit, scroll to the playhead",
  },
  "daw.stage.review": { label: "Go to Review", tooltip: "Go to Review" },
  "daw.stage.deliver": { label: "Go to Deliver", tooltip: "Go to Deliver" },
  "daw.stage.deliverEpisode": {
    label: "Deliver: Episode file",
    tooltip: "Open Deliver at Episode file",
  },
  "daw.stage.deliverChapters": {
    label: "Deliver: Chapters",
    tooltip: "Open Deliver at Chapters",
  },
  "daw.stage.deliverListen": {
    label: "Deliver: Listen link",
    tooltip: "Open Deliver at Listen link",
  },
  "daw.stage.deliverFeed": {
    label: "Deliver: Show notes and feed",
    tooltip: "Open Deliver at Show notes and feed",
  },
  "daw.stage.deliverClips": {
    label: "Deliver: Clips",
    tooltip: "Open Deliver at Clips",
  },
  "daw.stage.handoff": {
    label: "Take the hand-off",
    tooltip: "Take the hand-off",
  },
  "daw.edit.history": { label: "Open history", tooltip: "Open history" },
  "daw.view.toggleScript": {
    label: "Show or hide Script",
    tooltip: "Show or hide Script",
  },
  "daw.view.scriptFocus": { label: "Script focus", tooltip: "Script focus" },
  "daw.view.waveformZoomIn": {
    label: "Waveform amplitude zoom in",
    tooltip: "Waveform amplitude zoom in",
  },
  "daw.view.waveformZoomOut": {
    label: "Waveform amplitude zoom out",
    tooltip: "Waveform amplitude zoom out",
  },
  "daw.view.fitTracksHeight": {
    label: "Fit tracks to window height",
    tooltip: "Fit tracks to window height",
    tooltip_pressed: "Use a fixed track height",
    toggle: true,
  },
  "daw.view.toggleSnap": {
    label: "Snap to cut points",
    tooltip: "Snap to cut points",
    tooltip_pressed: "Snap is on",
    toggle: true,
  },
  "daw.view.trackHeightIncrease": {
    label: "Increase track height",
    tooltip: "Increase track height",
  },
  "daw.view.trackHeightDecrease": {
    label: "Decrease track height",
    tooltip: "Decrease track height",
  },
  "daw.history.undo": { label: "Undo", tooltip: "Undo" },
  "daw.history.redo": { label: "Redo", tooltip: "Redo" },
  "daw.history.preview": {
    label: "View this point",
    tooltip: "View an earlier point without changing the project",
  },
  "daw.history.goBack": {
    label: "Go back to this",
    tooltip: "Go back to the point you are viewing; one Undo returns",
  },
  "daw.history.returnToNow": {
    label: "Return to now",
    tooltip: "Stop viewing the earlier point",
  },
  "daw.history.saveSnapshot": {
    label: "Save a snapshot…",
    tooltip: "Name this point so you can go back to it later",
  },
  "daw.ui.toggleCommandPalette": {
    label: "Commands and shortcuts",
    tooltip: "Commands and shortcuts",
  },
  "daw.render.refreshMix": { label: "Refresh mix", tooltip: "Refresh mix" },
  "daw.export.bounce": { label: "Export full mix", tooltip: "Export full mix" },
  "daw.share.manage": { label: "Share…", tooltip: "Share…" },
  "daw.record.createRoom": {
    label: "Create record room",
    tooltip: "Create record room",
  },
  "daw.record.copyGuestLink": {
    label: "Copy guest link",
    tooltip: "Copy guest link",
  },
  "daw.record.start": { label: "Start recording", tooltip: "Start recording" },
  "daw.record.roomTone": {
    label: "Capture room tone",
    tooltip: "Capture room tone",
  },
  "daw.record.preRoll": {
    label: "Quiet please countdown",
    tooltip: "Quiet please countdown",
  },
  "daw.record.setTarget": {
    label: "Set session target",
    tooltip: "Set where this session lands",
  },
  "daw.record.pause": { label: "Pause recording", tooltip: "Pause recording" },
  "daw.record.resume": {
    label: "Resume recording",
    tooltip: "Resume recording",
  },
  "daw.record.stop": { label: "Stop recording", tooltip: "Stop recording" },
  "daw.record.land": {
    label: "Land recording on timeline",
    tooltip: "Land recording on timeline",
  },
  "daw.record.discardTake": {
    label: "Discard recording take",
    tooltip: "Discard recording take",
  },
  "daw.record.refuseRemovedAudio": {
    label: "Stop adding a removed guest's recordings",
    tooltip: "Accept no more audio from a removed guest",
  },
  "daw.record.listTracks": {
    label: "Show who lands on which track",
    tooltip:
      "Show which track each person is matched to: matched, new or ambiguous",
  },
  "daw.record.videoStatus": {
    label: "Show camera video status",
    tooltip:
      "Show what became of each person's camera video, and why any was refused",
  },
  "daw.record.videoAdd": {
    label: "Add held camera video to the timeline",
    tooltip:
      "Put a guest's camera video that is on this computer on the timeline",
  },
  "daw.record.videoDelete": {
    label: "Delete unused camera video",
    tooltip: "Delete a guest's camera video that the project does not use",
  },
  "daw.record.assignTrack": {
    label: "Move a person to a track",
    tooltip:
      "Put a person on a different existing track or a new one before Accept",
  },
  "daw.review.listSessionSuggestions": {
    label: "List staged sessions",
    tooltip: "List recorded sessions staged for insert or replace",
  },
  "daw.review.acceptSessionSuggestion": {
    label: "Accept staged session",
    tooltip: "Place a staged recorded session on the timeline",
  },
  "daw.review.hearSessionSuggestion": {
    label: "Hear staged session",
    tooltip: "Hear a staged recorded session before and after it is placed",
  },
  "daw.review.listSessionTakes": {
    label: "List staged session takes",
    tooltip: "List the takes of a staged recorded session",
  },
  "daw.review.selectSessionTake": {
    label: "Choose staged session take",
    tooltip: "Choose which take of a staged recorded session is placed",
  },
  "daw.review.skipSessionSuggestion": {
    label: "Skip staged session",
    tooltip: "Skip a staged recorded session",
  },
  "daw.record.state": {
    label: "Record room state",
    tooltip: "Record room state",
  },
  "daw.record.marker": { label: "Record marker", tooltip: "Record marker" },
  "daw.room.mute": {
    label: "Mute your mic in the room",
    tooltip: "Mute or unmute your mic in the room",
  },
  "daw.room.take": {
    label: "Record",
    tooltip: "Start a take from the keyboard",
  },
  "daw.room.stop": { label: "Stop take", tooltip: "Hold to stop the take" },
  "daw.room.pause": {
    label: "Pause or resume take",
    tooltip: "Pause or resume the take",
  },
  "daw.mcp.connect": { label: "Connect agent…", tooltip: "Connect agent…" },
  "daw.help.diagnosticsBundle": {
    label: "Report a problem…",
    tooltip: "Create a sanitized diagnostics bundle",
  },
  "daw.help.guides": {
    label: "Guides",
    tooltip: "Open the documentation site",
  },
  "daw.models.open": {
    label: "Manage models…",
    tooltip: "See every model and get the ones you want",
  },
  "daw.segment.library": {
    label: "Segment library",
    tooltip: "Open your saved segments and kits",
  },
  "daw.settings.agentReview": {
    label: "Review AI assistants' edits before they apply",
    tooltip:
      "Switch whether connected assistants' edits wait in the Review Queue until you approve them or apply right away",
  },
  "daw.pipeline.setRoomToneExtract": {
    label: "Cut a room-tone bed from each track's quiet stretch",
    tooltip:
      "Choose whether pipeline runs for this episode cut a room-tone bed",
  },
  "daw.storage.open": {
    label: "Storage",
    tooltip: "Where this episode's originals are kept",
  },
  "daw.settings.open": {
    label: "Settings…",
    tooltip:
      "Appearance, where this project is saved, models, and Commands and shortcuts",
  },
  "daw.export.deliverables": {
    label: "Export deliverables…",
    tooltip: "Export deliverables…",
  },
  "daw.export.files": {
    label: "Download or reveal exported files",
    tooltip:
      "Download or reveal a file an export wrote (audio, transcript, chapters or the feed file), or Download all of the current ones as one ZIP",
  },
  "daw.export.transcript": {
    label: "Export transcript…",
    tooltip: "Export transcript…",
  },
  "daw.export.dawSession": {
    label: "Export DAW session",
    tooltip: "Opens Deliver at Editable DAW session",
  },
  "daw.project.new": { label: "New project…", tooltip: "New project…" },
  "daw.project.open": { label: "Open project…", tooltip: "Open project…" },
  "daw.project.home": { label: "All projects", tooltip: "All projects" },
  "daw.track.add": { label: "New track", tooltip: "New track" },
  "daw.media.import": { label: "Import audio…", tooltip: "Import audio…" },
  "agent.episode": { label: "Episode / track CRUD" },
  "agent.transcript": { label: "Transcript layers" },
  "agent.edits": { label: "Edit decisions / NL cuts" },
  "agent.timeline": { label: "Timeline / FX / reconcile" },
  "agent.social_clips": { label: "Social clips" },
  "agent.comments": { label: "Timeline comments" },
  "agent.review": { label: "Review versions / share" },
  "agent.pipeline": { label: "Pipeline / master / bounce" },
  "agent.history": { label: "History" },
  "agent.play": { label: "Play / audition" },
  "agent.session": { label: "DAW session sync" },
  "agent.ingest": { label: "Ingest alignment" },
  "agent.align-accept": { label: "Align accept gate" },
  "agent.speaker": { label: "Speaker attribution" },
  "agent.gui": { label: "Open ShareCut Studio GUI" },
  "agent.segments": { label: "Segment library" },
  "agent.kits": { label: "Kits" },
  "agent.storage": {
    label:
      "Storage (an agent's apply is refused; its dry run acts at once; its copy and restore wait for the host at agent review `required`)",
  },
  "agent.document": { label: "Generic document commands" },
  "daw.transcript.correct": {
    label: "Correct transcript",
    tooltip:
      "Fix a word's ASR text or suppress it (text only; audio and timing unchanged); Ignore mutes its audio at render (no cut)",
  },
  "daw.transcript.adjustTiming": {
    label: "Adjust word timing",
    tooltip:
      "Adjust source-word boundaries against the raw recording waveform; one Undo per drag",
  },
  "daw.transcript.editWordInline": {
    label: "Edit focused transcript word",
    tooltip:
      "F2 or a double-tap: Fix text on the selected timed word; Enter saves, Escape cancels",
  },
  "daw.transcript.extendRange": {
    label: "Extend transcript range",
    tooltip:
      "Extend the selected word range by a word at either edge with Shift+Arrow or the selection handles; on touch, long-press a word and drag",
  },
  "daw.transcript.ignore": {
    label: "Ignore / restore transcript words",
    tooltip:
      "Ignore: strike through and mute the selection at render (no cut); Restore brings it back",
    tooltip_pressed:
      "Restore: un-mute the selection and remove its strikethrough",
  },
  "daw.view.showCutAway": {
    label: "Show cut away",
    tooltip: "Show words removed by timeline cuts (drag boundaries to restore)",
    tooltip_pressed: "Hide cut-away words",
    toggle: true,
  },
  "daw.edit.trimClipEdge": {
    label: "Trim clip edge",
    tooltip: "Drag or use focused Left/Right arrows to trim a clip edge",
  },
  "daw.edit.moveClips": {
    label: "Move clips",
    tooltip:
      "Scrub Start or tap a track in the clip inspector to move a clip; clip-body drag also moves clips",
  },
  "daw.edit.addChapter": {
    label: "Add chapter at playhead",
    tooltip: "Add a chapter marker at the playhead",
  },
  "daw.envelope.addPoint": {
    label: "Add envelope point",
    tooltip:
      "Add a volume envelope point at the held time, at the level already there",
  },
  "daw.record.here": {
    label: "Record here",
    tooltip: "Open Record to insert a take at the held time",
  },
  "daw.comment.draftAt": {
    label: "Add comment",
    tooltip: "Start a comment at the held time",
  },
  "daw.edit.restoreClipBleed": {
    label: "Restore original audio",
    tooltip: "Restore one selected automatic reduction in this clip occurrence",
  },
  "daw.timeline.nextHandle": { label: "Next handle" },
  "daw.timeline.previousHandle": { label: "Previous handle" },
  "daw.timeline.nextLane": { label: "Next lane" },
  "daw.timeline.previousLane": { label: "Previous lane" },
  "daw.timeline.jumpItemsLater": { label: "Jump ten items later" },
  "daw.timeline.jumpItemsEarlier": { label: "Jump ten items earlier" },
  "daw.edit.rollClipJoin": {
    label: "Roll clip join",
    tooltip: "Drag join to roll both clip edges · clips stay flush",
  },
  "daw.edit.setClipFade": {
    label: "Set clip fade",
    tooltip:
      "Drag or use focused Left/Right arrows to set fade length; pick its shape in the Inspector",
  },
  "daw.edit.setClipGain": {
    label: "Set clip gain",
    tooltip: "Raise or lower one clip's level",
  },
  "daw.edit.setClipAutoReduction": {
    label: "Set clip auto reduction",
    tooltip: "Turn automatic audio reduction on or off for one clip",
  },
  "daw.edit.setClipJoin": {
    label: "Set clip join",
    tooltip:
      "How this clip meets the previous one: cut, fade or crossfade, with its length",
  },
  "daw.edit.setJoinFadeLimit": {
    label: "Set longest automatic join fade",
    tooltip:
      "The longest fade ShareCut adds by itself at cuts; fades you set stay as you set them",
  },
  "daw.transcript.findReplace": {
    label: "Find and replace transcript",
    tooltip:
      "Preview literal replacements across all source transcripts, then apply all of them, or one chosen match, as one undoable pass.",
  },
  "daw.transcript.learnWordFix": {
    label: "Learn a word fix",
    tooltip:
      "Keep a fixed word or name in the episode word list so future precorrect runs fix it again; suggest first, add only after the person agrees, remove undoes it.",
  },
  "daw.transcript.applyWordList": {
    label: "Apply the word list to the transcript",
    tooltip:
      "Fix the words already in the transcript with the episode word list, as one undoable step. Changes word text, so a finished transcript refine needs a new pass.",
  },
  "daw.range.play": { label: "Play range", tooltip: "Play range" },
  "daw.range.cut": {
    label: "Cut selected range",
    tooltip: "Cut selected range",
  },
  "daw.range.mute": {
    label: "Mute selected range",
    tooltip: "Mute selected range",
  },
  "daw.segment.save": {
    label: "Save as segment",
    tooltip: "Save the selected clips or range to your segment library",
  },
  "daw.segment.insert": {
    label: "Insert segment",
    tooltip:
      "Insert a segment from your library at the start, the end or the playhead",
  },
  "daw.range.fillRoomTone": {
    label: "Fill range with room tone",
    tooltip: "Fill the clip-free time in a range with the track's room tone",
  },
  "daw.range.moveSpeakerLaneSpan": {
    label: "Move to speaker",
    tooltip: "Move the range to another speaker track",
  },
  "daw.range.comment": {
    label: "Comment on range",
    tooltip: "Comment on range",
  },
  "daw.range.bounce": {
    label: "Export selected range",
    tooltip: "Export selected range",
  },
  "daw.range.arm": { label: "Select a range", tooltip: "Select a range" },
  "daw.edit.split": {
    label: "Split",
    tooltip:
      "Split at the playhead, or at both edges of the selected words or range (S)",
  },
  "daw.edit.hear": {
    label: "Hear",
    tooltip: "Hear the selection (Shift+Space)",
  },
  "daw.edit.hearBefore": {
    label: "Hear before",
    tooltip: "Hear the suggestion as it is now (A)",
  },
  "daw.edit.hearAfter": {
    label: "Hear after",
    tooltip: "Hear the suggestion applied (B)",
  },
  "daw.edit.keep": {
    label: "Keep",
    tooltip: "Keep what is cut, or reject the selected suggestion (X)",
  },
  "daw.edit.inspect": {
    label: "Inspect",
    tooltip: "Open the Inspector for the selection (I)",
  },
  "daw.edit.selectWord": { label: "Select word", tooltip: "Select word" },
  "daw.edit.more": {
    label: "More",
    tooltip: "More actions for the selection (.)",
  },
  "daw.edit.mute": {
    label: "Mute",
    tooltip: "Mute the selection, else the targeted track (M)",
  },
  "daw.feed.read": {
    label: "Read podcast listing",
    tooltip:
      "Read the episode's podcast listing: show notes, chapters, people and what the feed still needs",
  },
  "daw.feed.edit": {
    label: "Edit podcast listing",
    tooltip:
      "Pin or release one podcast listing value: an episode value in one undo step, a show value in the show",
  },
  "daw.feed.write": {
    label: "Write podcast feed file",
    tooltip:
      "Write the episode's feed file next to the exported audio; refused while the feed has a blocker",
  },
  "daw.feed.groundedCopy": { label: "Grounded show notes" },
  "daw.deliver.status": {
    label: "Read Deliver status",
    tooltip:
      "Read Deliver output readiness, per-episode skip flags, and Next recommendation",
  },
  "daw.video.frame": {
    label: "Probe a camera frame",
    tooltip:
      "Read which frame a camera shows at a timeline second, or why it has none",
  },
  "daw.video.cameras": {
    label: "Show cameras",
    tooltip:
      "See every camera, where its files are and whether each is in sync",
  },
  "daw.video.checkCameraFiles": {
    label: "Check camera files",
    tooltip:
      "See what an import would do with camera files or a folder of them",
  },
  "daw.video.importCamera": {
    label: "Import camera",
    tooltip: "Add camera files to the show and line them up by their sound",
  },
  "daw.video.syncCameras": {
    label: "Line cameras up",
    tooltip: "Line cameras up with the sound of the track they follow",
  },
  "daw.video.relinkCamera": {
    label: "Relink camera file",
    tooltip: "Find a camera file that was moved, or every missing one",
  },
  "daw.video.removeCamera": {
    label: "Remove camera",
    tooltip:
      "Take a camera or one of its files out of the show; the files stay on disk",
  },
  "daw.video.program": {
    label: "Show the camera Program",
    tooltip:
      "See the director's mode, switch count and every shot with its reason",
  },
  "daw.video.programMode": {
    label: "Direct the show",
    tooltip: "Let the director cut between your cameras; Undo takes it back",
  },
  "daw.video.directorParams": {
    label: "Change director settings",
    tooltip: "Change shot lengths, cut lead and how far an edit re-cuts",
  },
  "daw.video.wideCamera": {
    label: "Camera shows everyone",
    tooltip:
      "Use a camera that shows everyone to cover cuts and break up long shots",
  },
  "daw.video.cameraFollows": {
    label: "Track a camera follows",
    tooltip:
      "Choose whose picture a camera has, so the show uses it when they talk",
  },
  "daw.video.renameCamera": {
    label: "Rename camera",
    tooltip:
      "Change what a camera is called on its buttons, shots and messages",
  },
  "daw.video.pinShot": {
    label: "Switch to camera",
    tooltip:
      "Hold one camera, or a split, over a range the director leaves alone, or from a start to the next cut",
  },
  "daw.video.pinWide": {
    label: "Switch to the wide",
    tooltip: "Show the wide camera from the playhead or over a range",
  },
  "daw.video.pinGrid": {
    label: "Switch to a grid",
    tooltip: "Show a grid; each press moves on to 2-up, 3-up, 4-up",
  },
  "daw.video.previewAngle": {
    label: "Preview camera while held",
    tooltip: "Show a camera in the Monitor while held; writes nothing",
  },
  "daw.video.endLivePin": {
    label: "End live switch",
    tooltip: "Keep what was switched up to the playhead and stop the live pin",
  },
  "daw.video.unpinShots": {
    label: "Pin or unpin the shot",
    tooltip: "Pin the selected shot to its camera, or give it back",
  },
  "daw.video.shotAngle": {
    label: "Change a shot's angle",
    tooltip: "Show another camera, the wide or a grid in this shot",
  },
  "daw.video.reviewShots": {
    label: "Mark reviewed",
    tooltip: "Keep this switch so edits do not re-cut it, then go to the next",
  },
  "daw.video.reviewSwitches": {
    label: "Review switches",
    tooltip: "Step through the switches you have not reviewed",
  },
  "daw.video.reviewPrev": {
    label: "Previous switch",
    tooltip: "Go back one unreviewed switch and play it",
  },
  "daw.video.reviewNext": {
    label: "Next switch",
    tooltip: "Go on to the next unreviewed switch without marking this one",
  },
  "daw.video.togglePicture": {
    label: "Show or hide picture",
    tooltip: "Show or hide the picture above the Script",
  },
  "daw.video.endReview": {
    label: "Done reviewing",
    tooltip: "Stop stepping through the director's switches",
  },
  "daw.video.reviewAll": {
    label: "Mark all reviewed",
    tooltip: "Keep every director switch so edits do not re-cut them",
  },
  "daw.video.overlays": {
    label: "List overlays",
    tooltip:
      "See every b-roll clip, still and lower third with its times and row",
  },
  "daw.video.addOverlay": {
    label: "Add overlay",
    tooltip: "Show a b-roll clip, a still or a speaker's name over the cameras",
  },
  "daw.video.updateOverlay": {
    label: "Change overlay",
    tooltip:
      "Move or trim an overlay, or change its row, media, speaker or crop",
  },
  "daw.video.removeOverlay": {
    label: "Remove overlay",
    tooltip: "Take an overlay off the picture; its media stays in the project",
  },
  "daw.video.shotFraming": {
    label: "Frame shot",
    tooltip: "Crop one shot for one aspect; the shot becomes pinned",
  },
  "daw.video.cameraFraming": {
    label: "Frame camera",
    tooltip: "Crop every shot of a camera that has no crop of its own",
  },
  "daw.video.autoFrame": {
    label: "Auto-frame",
    tooltip:
      "Find the faces in a shot, a camera or every shot by itself and crop around them",
  },
  "daw.video.captions": {
    label: "Caption settings",
    tooltip: "Turn burned-in captions on or off and set their style and lines",
  },
  "daw.video.captionFile": {
    label: "Make caption file",
    tooltip: "Write the show's captions to a file in the export folder",
  },
  "daw.video.colors": {
    label: "Title and caption colors",
    tooltip: "Pick the colors of the show's name titles and captions",
  },
  "daw.video.font": {
    label: "Title and caption font",
    tooltip: "Pick the font of the show's name titles and captions",
  },
  "daw.video.outputs": {
    label: "Export frame rates",
    tooltip: "Set the frame rate each aspect exports at",
  },
  "daw.video.export": {
    label: "Export the show or a clip as a video",
    tooltip:
      "Write the show, or one social clip, as an MP4 with the current mix",
  },
};

export const GUI_SURFACE_TO_CAPABILITY: Record<string, string> = {
  "transport.play": "daw.transport.togglePlay",
  programBar: "daw.video.reviewAll",
  PlayerSpeedButton: "daw.transport.playbackSpeed",
  "transport.audition": "daw.transport.audition",
  "presence.avatarStack": "daw.presence.follow",
  "presence.goTo": "daw.presence.goTo",
  "presence.flag": "daw.presence.goTo",
  "presence.followPill": "daw.presence.unfollow",
  scriptHeader: "daw.edit.clearSelection",
  "actionBar.clearSelection": "daw.edit.clearSelection",
  timeline: "daw.edit.bladeCut",
  "timeline.createMenu": "daw.comment.draftAt",
  clipInspector: "daw.edit.moveClips",
  actionBar: "daw.edit.mute",
  trackInspector: "daw.track.setVolume",
  SourceCard: "daw.media.import",
  PrepareView: "daw.track.extractBleed",
  RecordStage: "daw.room.pause",
  trackHeader: "daw.track.soloToggle",
  trackHeadersWell: "daw.track.deselectAll",
  "trackHeaders.soloChip": "daw.track.clearSolo",
  trackMix: "daw.track.clearSolo",
  editCorner: "daw.video.togglePicture",
  "timeline.followPill": "daw.view.followPlayhead",
  "actionBar.revealSelection": "daw.view.revealSelection",
  stageBar: "daw.stage.deliver",
  editPlusMenu: "daw.edit.addChapter",
  stageHandoff: "daw.stage.handoff",
  historyPanel: "daw.history.redo",
  viewPopover: "daw.view.waveformZoomOut",
  "trackHeaders.snap": "daw.view.toggleSnap",
  "phoneEditorPlayer.undo": "daw.history.undo",
  "transcript.findReplace": "daw.transcript.findReplace",
  "transcript.wordbar": "daw.transcript.adjustTiming",
  "phoneEditorPlayer.redo": "daw.history.redo",
  "historyPanel.rows": "daw.history.preview",
  "commandPalette.snapshots": "daw.history.preview",
  historyPreviewBanner: "daw.history.returnToNow",
  "historyPanel.saveSnapshot": "daw.history.saveSnapshot",
  "home.help": "daw.ui.toggleCommandPalette",
  deliverShare: "daw.render.refreshMix",
  inviteSheet: "daw.share.manage",
  HostMcpDialog: "daw.mcp.connect",
  HelpDialog: "daw.help.diagnosticsBundle",
  "home.models": "daw.models.open",
  ModelsSheet: "daw.models.open",
  SettingsSheet: "daw.settings.open",
  SegmentLibrarySheet: "daw.segment.library",
  "settings.storage": "daw.storage.open",
  StorageSheet: "daw.storage.open",
  deliverStage: "daw.export.deliverables",
  deliverTranscript: "daw.export.transcript",
  projectMenu: "daw.project.home",
  trackLane: "daw.track.add",
  drop: "daw.media.import",
  "transcript.ignore": "daw.transcript.ignore",
  "transcript.showCutAway": "daw.view.showCutAway",
  "timeline.clip.trimHandle": "daw.edit.trimClipEdge",
  "timeline.clip.body": "daw.edit.moveClips",
  restoreClipBleed: "daw.edit.restoreClipBleed",
  "timeline.clip.joinDiamond": "daw.edit.rollClipJoin",
  "transcript.seam": "daw.edit.rollClipJoin",
  "timeline.clip.fadeHandle": "daw.edit.setClipFade",
  "inspector.clip.fadeCurve": "daw.edit.setClipFade",
  "inspector.clip.gain": "daw.edit.setClipGain",
  "inspector.clip.autoReduction": "daw.edit.setClipAutoReduction",
  "inspector.clip.joinType": "daw.edit.setClipJoin",
  "prepare.applyWordList": "daw.transcript.applyWordList",
  "videoProgram.angleStrip": "daw.video.pinGrid",
  shotInspector: "daw.video.reviewShots",
  editPicture: "daw.video.togglePicture",
};
