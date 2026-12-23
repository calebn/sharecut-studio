export const COMMAND_DESCRIPTIONS: Readonly<Record<string, string>> = {
  "transport.togglePlay": "Starts or stops playback from the playhead",
  "transport.stop":
    "Stops playback and puts the playhead back where it started",
  "transport.shuttleBack": "Plays in reverse at -1×, then steps to -2× and -4×",
  "transport.shuttleForward": "Plays at your speed, then steps up to 2× and 4×",
  "transport.cyclePlaybackSpeed":
    "Cycles playback through 1×, 1.25×, 1.5× and 2×",
  "presence.unfollow":
    "Stops following the other person and goes back to your own view",
  "stage.record": "Opens the stage for recording a session",
  "stage.prepare":
    "Opens the stage where the episode is made ready for editing",
  "stage.edit":
    "Opens the timeline and Script for editing, or scrolls to the playhead when already there",
  "stage.review": "Opens the stage for reviewing the edited episode",
  "stage.handoff":
    "From Prepare, processes new audio if there is any, otherwise moves on to Review or Edit",
  "stage.deliver": "Opens the stage for exporting and sharing the episode",
  "stage.deliverEpisode": "Opens Deliver at Episode file",
  "stage.deliverChapters": "Opens Deliver at Chapters",
  "stage.deliverListen": "Opens Deliver at Listen link",
  "stage.deliverFeed": "Opens Deliver at Show notes and feed",
  "stage.deliverClips": "Opens Deliver at Clips",
  "view.toggleScript": "Shows or hides the Script beside the timeline",
  "view.scriptFocus":
    "Makes the Script the main view, or returns to the shared view",
  "edit.history":
    "Opens the list of earlier points of this project to look at or go back to",
  "history.undo": "Reverses your last change",
  "history.redo": "Brings back the change you just undid",
  "history.goBack": "Goes back to the earlier point you are viewing",
  "history.returnToNow":
    "Stops viewing the earlier point and returns to the latest",
  "history.saveSnapshot":
    "Opens History with a box to name this point so you can come back to it later",
  "timeline.focusNextHandle":
    "Moves focus to the next edge or handle of the focused item",
  "timeline.focusPreviousHandle":
    "Moves focus to the previous edge or handle of the focused item",
  "timeline.focusLaneBelow": "Moves focus to the item in the lane below",
  "timeline.focusLaneAbove": "Moves focus to the item in the lane above",
  "timeline.focusLaterItem": "Moves focus ten items later in the lane",
  "timeline.focusEarlierItem": "Moves focus ten items earlier in the lane",
  "project.home": "Leaves this project for the list of projects",
  "navigation.nudgePlayheadBack": "Moves the playhead back by a small step",
  "navigation.nudgePlayheadForward":
    "Moves the playhead forward by a small step",
  "navigation.goToStart": "Moves the playhead to the start of the episode",
  "navigation.goToEnd": "Moves the playhead to the end of the episode",
  "edit.bladeCut":
    "Cuts each selected track in two at the playhead, or every dialogue track when none is selected",
  "edit.split":
    "Splits the selected clips at the playhead, or at both edges of the selected words or range; with nothing selected, splits every dialogue track at the playhead",
  "edit.selectWord": "Selects the word you tapped in the Script",
  "edit.hear": "Plays the stretch of the episode you selected",
  "edit.hearBefore":
    "Plays the selected suggestion or automatic region as it is now, before any change",
  "edit.hearAfter":
    "Plays the selected suggestion as it would sound once applied",
  "edit.keep":
    "Puts back what was cut, muted or removed automatically, or rejects the selected suggestion",
  "edit.inspect":
    "Opens or closes the details of the selection, or starts a range at the playhead when nothing is selected",
  "edit.more": "Opens more actions for the selection",
  "edit.mute":
    "Silences the selection, or the targeted track when nothing is selected",
  "edit.delete":
    "Removes the selected clip, range, words, chapter or volume point, or accepts the selected suggestion; with only a caret in the Script, cuts the word before it",
  "edit.clearSelection":
    "Backs out one step at a time: a range being drawn, then open details, then the selection",
  "edit.nextOccurrence": "Jumps to the next place the same words were said",
  "edit.rippleDelete":
    "Removes the clip and moves later clips left to close the gap",
  "edit.copy": "Copies the selected clip, range or words to the clipboard",
  "range.play": "Plays only the selected range, once",
  "range.cut":
    "Cuts the selected range out of the episode, or suggests the cut on a link that cannot edit",
  "range.mute":
    "Silences the selected range without removing it, or suggests it on a link that cannot edit",
  "segment.save":
    "Opens a card to save the selected clips or range in your segment library",
  "segment.insert":
    "Opens your saved segments to place one at the start, the end or the playhead",
  "range.fillRoomTone":
    "Fills the empty time in the range with the track's room tone",
  "range.comment": "Starts a comment attached to the selected range",
  "range.bounce":
    "Exports the selected range in the audio formats you chose last",
  "range.arm": "Starts a range at the playhead, with handles to stretch it",
  "edit.cut":
    "Removes the selection and keeps it on the clipboard to paste elsewhere",
  "edit.paste": "Places the copied clip or range at the playhead",
  "track.selectAll": "Selects every track at once",
  "track.deselectAll": "Clears the track selection",
  "track.muteToggle": "Silences the targeted track, or brings its sound back",
  "track.soloToggle":
    "Plays only the targeted track for you, or turns solo off",
  "track.clearSolo": "Plays every track again after a solo",
  "view.zoomIn": "Shows less time across the timeline, in more detail",
  "view.zoomOut": "Shows more time across the timeline",
  "view.zoomToSelection":
    "Fits the timeline to the selected words, clip or range",
  "view.fit": "Shows the whole episode across the timeline",
  "view.followPlayhead": "Scrolls the timeline along with the playhead again",
  "view.revealSelection": "Scrolls the timeline to the selection",
  "view.waveformZoomIn": "Makes quiet audio look taller in every waveform",
  "view.waveformZoomOut": "Makes waveforms look flatter again",
  "view.fitTracksHeight":
    "Stretches the tracks to fill the window, or goes back to a fixed height",
  "view.toggleSnap":
    "Makes dragged edits stick to nearby cut points, or lets them move freely",
  "view.trackHeightIncrease": "Makes every track lane taller",
  "view.trackHeightDecrease": "Makes every track lane shorter",
  "render.refreshMix": "Rebuilds the mix so it matches the latest edits",
  "export.bounce": "Exports the whole mix in the audio formats you chose last",
  "export.transcript":
    "Opens Deliver to save the transcript as text or captions",
  "export.dawSession":
    "Opens Deliver to export an editable DAW session package",
  "share.manage":
    "Opens Invite, to make and manage links for others to record, listen, review or edit",
  "record.createRoom":
    "Creates a record room and copies the link guests use to join it",
  "record.copyGuestLink": "Copies the link guests use to join the room",
  "record.start": "Begins recording everyone in the room",
  "record.roomTone":
    "Records a minute of the quiet room, for filling gaps later",
  "record.setPreRoll":
    "Turns the 3-second countdown before the first take on or off",
  "record.setGuestsSeeNotes":
    "Turns whether guests see other people's live comments on or off",
  "record.pause": "Holds the recording without ending it",
  "record.resume": "Carries on a paused recording",
  "record.stop": "Ends the recording and saves it",
  "record.land": "Puts the saved recording onto the timeline",
  "record.marker": "Drops a marker at this moment of the recording",
  "room.mute": "Silences or restores your microphone for the room",
  "room.take": "Starts a take in the room",
  "room.stop": "Ends the take you are recording",
  "room.pause": "Holds the take, or carries on",
  "mcp.connect": "Opens the steps to connect an AI agent to this studio",
  "help.diagnosticsBundle":
    "Opens a step that makes a cleaned-up bundle of logs to send with a bug report",
  "help.guides": "Opens the documentation site",
  "models.open": "Opens the speech models, so you can get the ones you want",
  "segment.library": "Opens your saved segments and groups of segments",
  "settings.open": "Opens appearance, save location and model settings",
  "storage.open":
    "Opens where this episode's originals are kept and your buckets",
  "export.deliverables":
    "Opens Deliver to export the finished episode, or saves only the selected range when you have one outside Deliver",
  "project.new":
    "Closes this project and goes to the project list, where you can import or record a new one",
  "project.open": "Opens another project from your computer",
  "track.add": "Adds an empty track for new audio",
  "track.remove": "Takes the selected track off the episode",
  "track.splitSpeakers":
    "Opens Prepare to split the track into one track for each speaker",
  "track.extractBleed":
    "Runs bleed extraction across mixed tracks using each clean peer track",
  "track.extractRoomTone":
    "Cuts a stretch of room tone from the track's own quiet moments",
  "track.clearRoomTone": "Takes the cut stretch of room tone off the track",
  "track.replaceRoomTone":
    "Gives the track the room tone a recording session kept",
  "track.keepRoomTone":
    "Keeps the track's room tone and leaves a new recording's room tone unused",
  "track.duckUnderSpeech": "Lowers every music track while people speak",
  "track.moveUp": "Moves the selected track one place higher in the list",
  "track.moveDown": "Moves the selected track one place lower in the list",
  "media.import": "Brings audio files in as new tracks or clips",
  "transcript.adjustTiming":
    "Opens the selected word's timing so you can move its edges against the waveform",
  "transcript.findReplace":
    "Opens or closes the find-and-replace panel, which previews changes across every transcript before applying them",
  "view.showCutAway":
    "Shows or hides the words that cuts removed, so you can restore them",
  "edit.addChapter":
    "Adds a chapter at the playhead, or a new chapter in the list when on Deliver",
  "comment.draftAt":
    "Starts a comment on the selection, or at the playhead when nothing is selected",
  "feedback.focusToast":
    "Moves focus to the action on the newest status message, or to the message itself",
  "feedback.undoToast":
    "Undoes the change reported by the newest status message",
};
