import { chapterTitle } from "./chapterTitle";
import { plural } from "./format";
import { MIX_FAILED_HINT, MIX_FAILED_LABEL } from "./staleRender";

const keptLine = (kept: number) =>
  `${kept} ${plural(kept, "original")} ${kept === 1 ? "was" : "were"} kept because ${kept === 1 ? "it" : "they"} couldn't be checked or deleted.`;

const restoredText = (removedSec: number) =>
  removedSec > 0 ? `Restored ${removedSec.toFixed(1)} s` : "Restored cut";

type FramingWords = {
  readonly cx: number;
  readonly cy: number;
  readonly zoom: number;
  /** All of the picture shows, whatever crop is kept beside that. */
  readonly whole?: boolean;
};

/** Where a crop looks, in the words of the crop's own controls. */
export const cropPlace = ({ cx, cy, zoom }: FramingWords) =>
  `${Math.round(cx * 100)}% across, ${Math.round(cy * 100)}% down, zoom ${Number(zoom.toFixed(2))}x`;

const DECIDED_ELSEWHERE = "Already decided in another window. Nothing changed.";
const framingWords = (framing: FramingWords) =>
  framing.whole ? "All of the picture shows" : `Crop at ${cropPlace(framing)}`;

type ToastEntry = string | ((...args: never[]) => string);

/**
 * Centralized copy catalog for visible status toasts (`announceStatus`).
 * Keep user-facing phrasing exact and typed; add new keys here instead of
 * introducing inline literals at `announceStatus(...)` call sites.
 */
export const TOAST_COPY = {
  "action.failed": (action: string, detail: string) =>
    `${action} failed: ${detail}`,
  "api.redidGuestChange": "Redid a guest's change.",
  "api.undidGuestChange": "Undid a guest's change.",
  "approval.approved": "Approved the current cut.",
  "approval.cleared": "Approval withdrawn.",
  "approval.failed": (detail: string) => `Couldn't update approval. ${detail}`,
  "approval.hostCleared": "Cleared live approval.",
  "approval.reapproved": "Re-approved the updated cut.",
  "captions.lines": (lines: number) =>
    `Captions take up to ${lines} ${plural(lines, "line")}`,
  "captions.queued": "Caption change queued. Reconnect to send it.",
  "captions.saveFailed": (reason: string) =>
    `Couldn't save the caption change, so it is back as it was. ${reason}`,
  "captions.style": (style: string) => `Captions use the ${style} style`,
  "captions.turned": (on: boolean) =>
    on ? "Captions are on" : "Captions are off",
  "chapters.addedAt": (title: string, clock: string) =>
    `Added ${title} at ${clock}`,
  "chapters.needsTitle": (kept: string) =>
    kept ? `A chapter needs a title. Kept ${kept}` : "A chapter needs a title",
  "chapters.notRestored": (title: string, holder: string, clock: string) =>
    `${title} not restored: ${holder} starts at ${clock}`,
  "chapters.restored": (title: string) => `Restored ${title}`,
  "chapters.timeTaken": (holder: string, clock: string) =>
    `${holder} already starts at ${clock}`,
  "clipBleed.restoreNoop":
    "No Restore choice changed. Refresh regions to check the saved choice.",
  "clipBleed.restoreQueued":
    "Restore is waiting to save. Refresh regions after the save finishes.",
  "clipBleed.restoreSaved": "Restore choice saved",
  "clipBleed.restoreUnconfirmed":
    "Restore could not be confirmed. Refresh regions to check the saved choice.",
  "clipBleed.restoreUndone": "Restore choice undone",
  "deliver.cancelExportFailed": (detail: string) =>
    `Couldn't cancel the export. ${detail}`,
  "deliver.cancellingExport": "Cancelling export…",
  "deliver.copiedNotes": "Copied notes",
  "deliver.copyFailed": (what: string) =>
    `Could not copy ${what}. Select it and copy by hand.`,
  "deliver.exportCancelled": "Export cancelled.",
  "deliver.exportCopyChanged":
    "That export changed. Refresh the file list and try again.",
  "deliver.exportCopyFailed":
    "Studio couldn't save that copy. Choose another location or try again.",
  "deliver.exportCopyInExportDir":
    "Choose a folder outside this episode's export folder.",
  "deliver.exportCopyNoPicker":
    "This computer couldn't open a save dialog. Use Download in your browser.",
  "deliver.exportCopySaved": "Export copy saved.",
  "deliver.exportFormatsFailed": (detail: string) =>
    detail
      ? `Export formats did not load. ${detail}`
      : "Export formats did not load.",
  "deliver.exportFormatsLoading": "Loading export formats…",
  "deliver.exportFailed": (detail: string) => `Export failed. ${detail}`,
  "deliver.exportLostTrack":
    "Lost track of the export. It may still finish; check Deliver.",
  "deliver.exportSubjectFailed": (subject: string) =>
    `Couldn't export ${subject}. Try Export again.`,
  "deliver.exporting": (subject: string) => `Exporting ${subject}…`,
  "deliver.groundedCopyAccepted": (count: number, notesPinned: boolean) => {
    if (count === 0) return DECIDED_ELSEWHERE;
    const base = `Accepted ${count} ${plural(count, "proposal")}.`;
    return notesPinned ? `${base} Pinned show notes were kept.` : base;
  },
  "deliver.groundedCopyChecked": (flagged: number) =>
    flagged === 0
      ? "All proposals match the transcript."
      : `${flagged} ${plural(flagged, "proposal")} need grounding review.`,
  "deliver.groundedCopyRejected": (count: number) =>
    count === 0
      ? DECIDED_ELSEWHERE
      : `Rejected ${count} ${plural(count, "proposal")}.`,
  "deliver.undoNeedsEditor": "Undo needs Editor access",
  "ducking.lowering": "Lowering music under speech...",
  "ducking.queued":
    "Studio is out of reach. Ducking is queued and will try to apply when it is back.",
  "edit.clipMovedMeanwhile":
    "That clip changed while you were moving it. Try again.",
  "edit.clipsChangedMeanwhile":
    "Those clips changed while you were setting them. Try again.",
  "edit.clipsDeleted": (ripple: boolean, count: number) =>
    `${ripple ? "Ripple deleted" : "Deleted"} ${count === 1 ? "clip" : `${count} clips`}`,
  "edit.droppedChapters": (titles: readonly string[]) =>
    `Removed ${titles.length === 1 ? "chapter" : "chapters"}: ${titles.map((title) => (chapterTitle(title) ? JSON.stringify(title) : "A chapter")).join(", ")}`,
  "edit.commentReopened": "Comment reopened",
  "edit.commentResolved": "Comment resolved",
  "edit.copiedDuration": (seconds: number) => `Copied ${seconds.toFixed(2)}s`,
  "edit.cutToClipboard": "Cut to clipboard",
  "edit.muteRestored": (durationSec: number, trackCount: number) => {
    const length =
      durationSec > 0 ? `${durationSec.toFixed(1)} s mute` : "automatic mute";
    return trackCount > 1
      ? `Restored ${length} on ${trackCount} tracks`
      : `Restored ${length}`;
  },
  "edit.movedClips": "Moved clips",
  "edit.noJoinsNeedSmoothing": "No joins on this track need smoothing",
  "edit.pasted": (atFormatted?: string | null) =>
    `Pasted at ${atFormatted ?? "playhead"} (same track)`,
  "edit.recordRemoved": (noun: string) => `${noun} removed`,
  "edit.returnToPinned": (label: string) => `${label} to return to it`,
  "edit.wordsKept": (count: number, trackCount: number = 1) => {
    const words = count === 1 ? "Kept 1 word" : `Kept ${count} words`;
    return trackCount > 1 ? `${words} on ${trackCount} tracks` : words;
  },
  "edit.wordsKeptSome": (
    kept: number,
    skipped: number,
    audience: "host" | "guest",
    restoredSec = 0,
  ) => {
    let head = kept === 1 ? "Kept 1 word" : `Kept ${kept} words`;
    if (kept === 0) head = restoredText(restoredSec);
    let cut = skipped === 1 ? "1 cut word" : `${skipped} cut words`;
    if (skipped === 0) cut = "Another cut";
    return audience === "guest"
      ? `${head}. ${cut} can't be put back from here.`
      : `${head}. ${cut} can only come back through History.`;
  },
  "edit.seamRestored": (removedSec: number, trackCount: number) => {
    const restored = restoredText(removedSec);
    return trackCount > 1 ? `${restored} on ${trackCount} tracks` : restored;
  },
  "edit.nothingBeforeCaret": "Nothing before the caret in this turn",
  "edit.selectedWord": (wordText: string) =>
    `Selected "${wordText}". Cut it to remove`,
  "edit.socialApproved": "Social clip approved",
  "edit.splitAt": (where: string) => `Split at ${where}`,
  "edit.splitSuggested": (where: string) => `Suggested split at ${where}`,
  "edit.splitUnavailable": "Split result unavailable. Check the timeline.",
  "edit.trackAutoEditRestored": (title: string, trackCount: number) =>
    trackCount > 1
      ? `Restored ${title} on ${trackCount} tracks`
      : `Restored ${title}`,
  "envelope.addFailed": (reason: string) => `Point not added: ${reason}`,
  "envelope.pointAdded": (formattedTime: string) =>
    `Envelope point added at ${formattedTime}`,
  "envelope.pointChanged": "Envelope point changed",
  "envelope.pointRemoved": "Envelope point removed",
  "feedback.redoStale":
    "Can't redo: the project changed since. Nothing was redone.",
  "feedback.undoExpired": "Too late to undo.",
  "feedback.undoFailed": (
    detail: string,
    undone: number = 0,
    total: number = 0,
  ) =>
    `Undo failed${undone > 0 ? ` after ${undone} of ${total}` : ""}: ${detail}`,
  "feedback.undoPartialStale": (undone: number, total: number) =>
    `Undid ${undone} of ${total}. Can't undo the rest: the project changed since.`,
  "feedback.undoStale":
    "Can't undo: the project changed since. Nothing was undone.",
  "framing.autoFound": (found: {
    readonly source: string;
    readonly face_frames: number;
    readonly sampled_frames: number;
    readonly split_recommended: boolean;
  }) => {
    if (found.sampled_frames === 0) {
      return "Couldn't read this camera's video, so the crop stays as it is.";
    }
    if (found.source === "fallback") {
      return "Found no clear face, so the crop stays as it is.";
    }
    return `Found a face in ${found.face_frames} of ${found.sampled_frames} frames.${found.split_recommended ? " Split view suggested." : ""}`;
  },
  "framing.cameraCleared": "Cleared camera framing",
  "framing.crop": framingWords,
  "framing.newerStays": "The crop changed meanwhile, so the newer one stays.",
  "framing.queued": "Framing change queued. Reconnect to send it.",
  "framing.saveFailed": (reason: string) =>
    `Couldn't save the crop, so it is back as it was. ${reason}`,
  "framing.savedForCamera": (framing: FramingWords) =>
    `${framingWords(framing)}. Saved for the whole camera.`,
  "framing.savedForShot": (framing: FramingWords) =>
    `${framingWords(framing)}. Saved for this shot, which is now pinned.`,
  "framing.shotCleared": "Cleared shot framing",
  "history.backToNow": "Back to now.",
  "history.goBackOffline": "Go back needs a connection. Nothing changed.",
  "history.goBackStale":
    "Can't go back: the project changed since. Nothing changed.",
  "history.previewLeft": "That point left History. Back to now.",
  "history.projectFileRestored": (keptAs: string, needsSync: boolean) =>
    `Restored from History. The damaged file is in the folder as ${keptAs}.${
      needsSync
        ? " Some originals are only in your bucket. Press Copy now in Storage to find them again."
        : ""
    }`,
  "history.runAgainAction": "Run again",
  "history.snapshotAlreadySaved": (name: string) =>
    `This point is already saved as "${name}".`,
  "history.snapshotBack": (name: string) => `Snapshot "${name}" is back.`,
  "history.snapshotDeleted": (name: string) => `Deleted snapshot "${name}".`,
  "history.snapshotRemoved": (name: string) => `Removed snapshot "${name}".`,
  "history.snapshotOffline": "Snapshots need a connection. Nothing changed.",
  "history.snapshotSaved": (name: string) => `Snapshot "${name}" saved.`,
  "history.viewing": (label: string, age: string) =>
    age ? `Viewing ${label}, ${age}.` : `Viewing ${label}.`,
  "history.wentBack": (label: string) => `Went back to "${label}".`,
  "host.guestLinkCopied": "Guest link copied",
  "host.landedClips": (count: number) =>
    `Landed ${count} clip(s) on the timeline`,
  "host.marker": "Marker",
  "host.mixRefreshed": "Mix preview refreshed",
  "host.mixUpdateFailed": (reason: string) =>
    `${MIX_FAILED_LABEL}. ${MIX_FAILED_HINT} ${reason}`,
  "host.nothingToMix": "Nothing to mix yet. Import audio first.",
  "host.recordRoomCreated": (copied: boolean, notes?: string) =>
    `${copied ? "Record room created and guest link copied" : "Record room created"}${notes ? `. ${notes}` : ""}`,
  "host.recordRoomCreatedSolo": (notes?: string) =>
    `Room ready. Start when you are.${notes ? ` ${notes}` : ""}`,
  "host.refreshFailed": (reason: string) => `Refresh failed: ${reason}`,
  "host.refreshingMix": "Refreshing mix preview…",
  "host.roomToneStarted": "Room tone started. Quiet please.",
  "host.transcriptUpdated": "Transcript updated",
  "host.updatingTranscript": "Updating transcript…",
  "ingest.cancelled": (skipped: string = "") => `Import cancelled.${skipped}`,
  "ingest.camerasToSync": (names: readonly string[]) =>
    names.length === 1
      ? `${names[0]} isn't in sync any more. Sync it in Video, Cameras.`
      : `${names.length === 2 ? names.join(" and ") : `${names.length} cameras`} aren't in sync any more. Sync them in Video, Cameras.`,
  "ingest.complete": (skipped: string = "") => `Import complete${skipped}`,
  "ingest.cutOff": (count: number, firstName: string, of: string) =>
    `${
      count === 1
        ? `${firstName} looks cut off: it has ${of}.`
        : `${count} of those files look cut off, such as ${firstName}: it has ${of}.`
    } If you have a whole copy, import that instead.`,
  "ingest.failed": (reason: string, skipped: string = "") =>
    `Import failed: ${reason}${skipped}`,
  "ingest.importedTrack": (
    replaced: boolean,
    label: string,
    duration: string | null,
    skipped: string = "",
  ) =>
    `${replaced ? "Replaced" : "Added"} ${label}${duration ? ` · ${duration}` : ""}${skipped}`,
  "ingest.importing": (count: number, skipped: string = "") =>
    `Importing ${count} ${plural(count, "file")}…${skipped}`,
  "ingest.importingProgress": (
    count: number,
    percent: number,
    skipped: string = "",
  ) => `Importing ${count} ${plural(count, "file")} · ${percent}%${skipped}`,
  "ingest.isVideo": (count: number, firstName: string) =>
    count === 1
      ? `${firstName} is a video. Add it in Video, Cameras, and its sound comes with it.`
      : `${count} of those files are videos. Add them in Video, Cameras, and their sound comes with them.`,
  "ingest.notAudio": (count: number, firstName: string) =>
    `${
      count === 1
        ? `${firstName} is not an audio file.`
        : `${count} of those files are not audio.`
    } WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.`,
  "ingest.oneSide": (count: number, firstName: string) =>
    count === 1
      ? `The two sides of ${firstName} canceled each other out, so the voice was gone on one speaker. ShareCut kept one side, so it is mono now.`
      : `The two sides of ${count} of those files, such as ${firstName}, canceled each other out, so the voice was gone on one speaker. ShareCut kept one side, so they are mono now.`,
  "ingest.otherAudio": (count: number, firstName: string) =>
    count === 1
      ? `${firstName} is a kind of audio file that ShareCut can't open. Save it as WAV, MP3 or M4A, then import that.`
      : `${count} of those files are kinds of audio that ShareCut can't open, such as ${firstName}. Save them as WAV, MP3 or M4A, then import those.`,
  "ingest.videoOff": (count: number, firstName: string) =>
    count === 1
      ? `${firstName} is a video, and ShareCut needs the sound file. For a Zoom recording, that's the M4A in the same folder.`
      : `${count} of those files are videos, and ShareCut needs the sound files. For Zoom recordings, those are the M4A files in the same folder.`,
  "library.preparingExport": (name: string) => `Preparing ${name} to export…`,
  "markers.movedMeanwhile": (kind: string) =>
    `That ${kind} changed while you were moving it. Try again.`,
  "models.removeBusy": (name: string) =>
    `${name} stays: a download or job is running.`,
  "models.removeFailed": (name: string, detail: string) =>
    `Couldn't remove ${name}. ${detail}`,
  "models.removed": (name: string) => `${name} removed.`,
  "video.frameSaved": "Saved this frame for review links.",
  "videoColors.queued": "Color change queued. Reconnect to send it.",
  "videoColors.saved": "Saved the colors",
  "videoFont.queued": "Font change queued. Reconnect to send it.",
  "videoFont.saved": "Saved the font",
  "frameRate.queued": "Frame rate change queued. Reconnect to send it.",
  "frameRate.saved": (rate: string) => `Exports now run at ${rate}`,
  "overlay.added": "Added overlay",
  "overlay.changed": "Changed overlay",
  "overlay.copyCancelled": "Copying the file was cancelled",
  "overlay.moved": "Moved overlay",
  "overlay.queued": "Overlay change queued. Reconnect to send it.",
  "overlay.removed": "Removed overlay",
  "overlay.saveFailed": (detail: string) =>
    `Could not save the overlay change: ${detail}`,
  "overlay.trimmed": "Trimmed overlay",
  "overlay.withNote": (done: string, note: string) => `${done}. ${note}`,
  "palette.shortcutConflict": (key: string, label: string) =>
    `${key} is already ${label}`,
  "palette.restoreConflict": (key: string, label: string) =>
    `${key} is already ${label}. Change that key first, then restore`,
  "palette.restoreConflictUnlisted": (key: string, label: string) =>
    `${key} is already ${label}. Open a project that lists that command, change its key, then restore`,
  "palette.shortcutNoKey": (typed: string) =>
    `${typed} has no key, so nothing changed`,
  "palette.shortcutOnlyDoubtful": (
    label: string,
    added: string,
    key: string,
    holder: string,
  ) =>
    `${label} takes ${added}, which may not fire with its Shift rule on this keyboard. ${key} is already ${holder}`,
  "palette.shortcutMayNotFire": (label: string, kept: string, added: string) =>
    `${label} keeps ${kept}, also takes ${added}, which may not fire with its Shift rule on this keyboard`,
  "pending.appliedFallback": "Applied the suggestion",
  "pending.nothingApplied": "Nothing was applied",
  "pending.savedOffline": "Saved. It sends when you reconnect.",
  "pending.sourceStartFocusFailed":
    "Source start could not be focused. Try Inspect again.",
  "playback.episodeUpdated": "Episode updated.",
  "playback.pausedEpisodeChanged":
    "Playback paused because the episode changed.",
  "prepare.cancelSplitFailed": "Could not cancel splitting. Try again.",
  "prepare.dropMultipleOnCard":
    "Drop one file on a card to replace its audio. Drop several anywhere else to add them as new tracks.",
  "prepare.dropNonAudioOnCard": "Only audio files can replace a track.",
  "prepare.editedTracksUnknown": "Could not tell which tracks have hand fixes.",
  "prepare.jobBusyOther": "Another job is running. Try again when it finishes.",
  "prepare.jobBusyRun":
    "Another job is running. Processing starts when it finishes.",
  "prepare.loadVocabularyFailed": (detail: string) =>
    `Could not load names and terms: ${detail}`,
  "prepare.renameTrackFailed": (detail: string) =>
    `Could not rename the track: ${detail}`,
  "prepare.saveCleanupFailed": (detail: string) =>
    `Could not save Cleanup: ${detail}`,
  "prepare.saveSettingsFailed": (detail: string) => `Could not save: ${detail}`,
  "prepare.saveTrackNameFailed": (detail: string) =>
    `Could not save the name: ${detail}`,
  "prepare.soundScanStartUnconfirmed":
    "Could not confirm this browser's choice for sound actions. Check Advanced before processing. The sound actions switch resets when ShareCut restarts.",
  "prepare.waitingForSetup":
    "ShareCut is still getting ready. This episode transcribes by itself once its downloads are in.",
  "prepare.startRunFailed": (detail: string) => `Could not start: ${detail}`,
  "presence.gone": "They are not here any more",
  "presence.following": (name: string) => `Following ${name}`,
  "presence.leaderLeft": (name: string) => `${name} left`,
  "presence.stoppedFollowing": "Stopped following",
  "program.follows": (camera: string, person: string) =>
    `${camera} follows ${person}`,
  "program.notWide": (camera: string) =>
    `${camera} is one person's angle again`,
  "program.renamed": (before: string, now: string) =>
    `Renamed ${before} to ${now}`,
  "program.wide": (camera: string) => `${camera} shows everyone`,
  "program.pace": (pace: string) =>
    `The show switches cameras at the ${pace} setting`,
  "program.queued": "Camera change queued. Reconnect to send it.",
  "program.pinned": "Pinned the shot",
  "program.reangled": (camera: string) => `Changed to ${camera}`,
  "program.unpinned": "Unpinned the shot",
  "program.switched": (camera: string, from: string, to: string | null) =>
    to === null
      ? `Switched to ${camera} from ${from}`
      : `Switched to ${camera} from ${from} to ${to}`,
  "project.alreadyOpen": "Episode already open",
  "project.closing": "Closing project…",
  "project.openFailed": (reason: string) => `Open failed: ${reason}`,
  "project.switchBlocked": "Stop the take before switching projects",
  "project.trackRemoved": (label: string) => `Removed ${label}`,
  "project.trackReordered": "Reordered track",
  "range.applied": (action: string) =>
    `Range ${action} applied. Use Undo to restore it.`,
  "range.noAudioOnTracks": "No audio on those tracks in this range",
  "range.roomToneFilled": (
    filled: number,
    detail?: {
      stopped?: string | null;
      skipped?: readonly string[];
      queued?: number;
    },
  ) => {
    const done = `Filled room tone in ${filled} ${plural(filled, "place")}`;
    const note = detail?.stopped
      ? `Then it stopped: ${detail.stopped}`
      : detail?.skipped?.length
        ? `Not everywhere: ${detail.skipped.join("; ")}`
        : (detail?.queued ?? 0) > 0
          ? `${detail?.queued} more queued until you reconnect`
          : null;
    const undo =
      filled === 1 ? "Use Undo to restore it." : "Undo restores the last one.";
    return `${done}. ${note ? `${note}. ` : ""}${undo}`;
  },
  "range.roomToneQueued": "Room tone fill queued. Reconnect to send it.",
  "range.kept": (
    verb: "cut" | "mute",
    subject: string,
    suggestion: boolean,
    cause: "device" | "host" | null,
  ) => {
    const ending =
      cause === "device"
        ? "sends when you're back online."
        : cause === "host"
          ? "sends when the host is back."
          : "will be sent again.";
    return suggestion
      ? `Couldn't send your suggestion to ${verb} ${subject} yet. It's kept and ${ending}`
      : `Couldn't ${verb} ${subject} yet. Your ${verb} is kept and ${ending}`;
  },
  "range.suggestionSent": "Range suggestion sent for host review",
  "record.changeTrackFailed": (reason: string) =>
    `Could not change the track: ${reason}`,
  "record.micStopped": "Your mic stopped. Open Record to reconnect it.",
  "record.placeRecordingFailed": (name: string, reason: string) =>
    `Could not place ${name}'s recording: ${reason}`,
  "record.placedRecording": (name: string) =>
    `Placed ${name}'s recording on the timeline.`,
  "record.placedRecordingAdded": (name: string) =>
    `Added ${name}'s recording alongside the timeline.`,
  "record.placedRecordingReplaced": (name: string) =>
    `Replaced ${name}'s partial audio on the timeline.`,
  "record.recoveryLinkCopied": (name: string) =>
    `Recovery link copied for ${name}.`,
  "record.recoveryLinkCopyBlocked": (name: string) =>
    `Recovery link ready for ${name}, but copying was blocked. Copy it from the card.`,
  "record.recoveryLinkCreateFailed": (name: string, reason: string) =>
    `Could not create a recovery link for ${name}: ${reason}`,
  "record.recoveryLinkRevokeFailed": (name: string, reason: string) =>
    `Could not revoke the recovery link for ${name}: ${reason}`,
  "record.recoveryLinkRevoked": (name: string) =>
    `Recovery link revoked for ${name}.`,
  "record.stopAddingAudioDone": (name: string) =>
    `ShareCut won't accept any more audio from ${name} in this recording session.`,
  "record.stopAddingAudioFailed": (name: string) =>
    `Couldn't confirm that recordings from ${name} were stopped. Try again.`,
  "record.removeUnconfirmed": (name: string) =>
    `Couldn't confirm that ${name} was removed, so their audio wasn't stopped. Check the room.`,
  "record.removedStillAdding": (name: string) =>
    `Removed ${name}, but couldn't confirm that their recordings were stopped. Ending the room stops their page sending more.`,
  "record.videoAdded": (name: string) =>
    `Added ${name}'s camera video to the timeline.`,
  "record.videoAddWaiting": (name: string) =>
    `${name}'s camera video isn't on the timeline yet. ShareCut adds it when it can.`,
  "record.videoAddIncomplete": (name: string) =>
    `Couldn't add all of ${name}'s camera video to the timeline.`,
  "record.videoAddNeedsAudio": (name: string) =>
    `Add ${name}'s audio to the episode first, then add the video.`,
  "record.videoAddOverlaps": (name: string) =>
    `${name}'s camera video overlaps video already on the timeline, so it wasn't added.`,
  "record.videoAddFailed": (name: string, reason: string) =>
    `Could not add ${name}'s camera video: ${reason}`,
  "record.videoDeleted": (name: string) => `Deleted ${name}'s camera video.`,
  "record.videoDeleteIncomplete": (name: string) =>
    `Some of ${name}'s camera video couldn't be deleted.`,
  "record.videoDeleteFailed": (name: string, reason: string) =>
    `Could not delete ${name}'s camera video: ${reason}`,
  "record.videoShowFailed": (name: string, reason: string) =>
    `Could not show ${name}'s camera video: ${reason}`,
  "record.renameSessionFailed": (reason: string) =>
    `Could not rename the session: ${reason}`,
  "record.pickupGone": (kind: "replace" | "insert") =>
    kind === "insert"
      ? "Not set: the audio at that spot changed. Pick the spot again in Edit."
      : "Not set: those words changed. Select them again in Edit.",
  "record.pickupNotSet": (cause: "take" | "live" | "ended") =>
    cause === "take"
      ? "Not set: this room already has a take."
      : cause === "live"
        ? "Not set: a take is under way."
        : "Not set: this room has ended.",
  "record.takeNotOnTimeline": "That take is not on the timeline yet.",
  "record.videoStopped":
    "Your video isn't being recorded. Open Record to see why.",
  "restore.guest": "The recording is being prepared",
  "restore.host": "Fetching your originals before this can play or export",
  "restore.hostQueued":
    "Waiting for another job before this can play or export",
  "restore.stopFailed": (detail: string) => `Couldn't stop. ${detail}`,
  "restore.stopped": "Stopped fetching your originals.",
  "restore.waitStopped": "Stopped waiting for the recording.",
  "review.dropCutFailed": "Could not drop your cut. Try again.",
  "review.droppedCut": (at: string) => `Dropped your cut at ${at}`,
  "review.findMoreFailed": "Could not find more suggestions.",
  "review.findingMore": "Finding more suggestions…",
  "review.sendingInProgress": "Sending is in progress. Try again in a moment.",
  "review.wordNotOnTimeline": "This word is not on the timeline.",
  "roomTone.cut": (label: string) => `Cut room tone from ${label}`,
  "roomTone.cutting": (label: string) => `Cutting room tone from ${label}…`,
  "roomTone.removed": (label: string) => `Removed room tone from ${label}`,
  "roomTone.removing": (label: string) => `Removing room tone from ${label}…`,
  "roomTone.keeping": (label: string) => `Keeping the room tone on ${label}…`,
  "roomTone.kept": (label: string) => `${label} keeps its room tone`,
  "roomTone.replaced": (label: string) =>
    `${label} now uses that session's room tone`,
  "roomTone.replacing": (label: string) => `Changing room tone on ${label}…`,
  "script.cutAllNotApplied": "Nothing was cut. The edit was not applied.",
  "script.cutAllQueued": "Cut all queued. Still sending.",
  "script.cutAllSuggested":
    "Cut all was suggested for review. Nothing was cut yet.",
  "script.cutAllSuggestionQueued":
    "Cut all queued as a suggestion for host review. Reconnect to send it.",
  "script.replaceQueued": "Replace queued. Still sending.",
  "script.replacedAll": "Replaced the matching words",
  "script.replacedOne": "Replaced 1",
  "script.textFixed": (text: string) => `Text fixed: ${text}`,
  "segment.updateQueued": "Update queued. Wait for it to save.",
  "segment.updated": (name: string) => `Updated the selected ${name} clip.`,
  "share.earlierFailed": (message: string) =>
    `The earlier ${message.charAt(0).toLowerCase()}${message.slice(1)}`,
  "share.linkDone": (name: string, verb: string, copied: string) =>
    `${name} ${verb} ${copied}`,
  "share.linkNotCopied": (name: string, verb: string) =>
    `${name} ${verb} but not copied`,
  "share.linkNotDone": (name: string, verb: string) =>
    `${name} was not ${verb}`,
  "share.linkPlain": (name: string, verb: string) => `${name} ${verb}`,
  "share.noteSuffix": (onDeliver: boolean) =>
    onDeliver
      ? "See the note on Deliver."
      : "Open Invite to read a note about it.",
  "share.notDoneDetail": (notDone: string, detail: string) =>
    `${notDone}. ${detail}`,
  "share.openInvite": "Open Invite",
  "share.linkPaused": (name: string) => `${name} updates paused.`,
  "share.linkResumed": (name: string) => `${name} live updates resumed.`,
  "share.recordLinksNotCreated": "Record links were not created",
  "speaker.movedRange": (label: string) =>
    `Moved the range to ${label}. Use Undo to restore it.`,
  "storage.copied": (count: number, bucket: string) =>
    `Copied ${count} ${plural(count, "original")} to ${bucket}.`,
  "storage.copiedSome": (stored: number, total: number) =>
    `Copied ${stored} of ${total} ${plural(total, "original")}.`,
  "storage.checked": (count: number) =>
    `Checked ${count} ${plural(count, "original")}.`,
  "storage.checkedSome": (stored: number, total: number) =>
    `Checked ${stored} of ${total} ${plural(total, "original")}.`,
  "storage.checking": "Checking copies",
  "storage.checkStopped": "Stopped checking.",
  "storage.checkStoppedForRecording":
    "Stopped checking because the recording room is in use.",
  "storage.checkUnreachable": (bucket: string) =>
    `Couldn't reach ${bucket}. Nothing changed.`,
  "storage.copyUnreachable": (bucket: string) =>
    `Couldn't reach ${bucket}. Try again.`,
  "storage.copying": "Copying originals",
  "storage.freed": (size: string) => `Freed ${size}.`,
  "storage.freedBusy": (size: string) =>
    `Freed ${size}. Stopped because ShareCut stayed busy with this episode. The other files are still here.`,
  "storage.freedKept": (size: string, kept: number) =>
    `Freed ${size}. ${keptLine(kept)}`,
  "storage.freeing": "Freeing up space",
  "storage.freeStopped": (size: string) =>
    `Stopped. Freed ${size}. The other files are still here.`,
  "storage.freeStoppedEmpty": "Stopped. Nothing was deleted.",
  "storage.freeUnreachable": (bucket: string) =>
    `Couldn't reach ${bucket}. Nothing was deleted.`,
  "storage.gettingBack": "Getting originals back",
  "storage.gotBack": "Originals are back on this computer.",
  "storage.noneFreed": (kept: number) => `Nothing was freed. ${keptLine(kept)}`,
  "storage.nothingToFree": "There was nothing to free.",
  "storage.stillThere": (count: number, bucket: string) =>
    `${count} ${plural(count, "original")} ${count === 1 ? "is" : "are"} still only in ${bucket}.`,
  "storage.stopFailed": "Couldn't stop. Try again.",
  "storage.stopped": "Stopped copying. Finished copies are kept.",
  "storage.stoppedForRecording":
    "Stopped copying because the recording room is in use.",
  "timeline.chooseTrack": "Choose at least one track",
  "timeline.edgeSaved": (noun: string) => `${noun} saved`,
  "timeline.rangeSelected": (startSec: number, endSec: number) =>
    `Range ${startSec.toFixed(2)}–${endSec.toFixed(2)} s selected`,
  "timeline.targetArmed": (target: string, hint: string) =>
    `${target} armed: ${hint}`,
  "timeline.targetAtLimit": (target: string) => `${target} is at its limit`,
  "timeline.targetNotChanged": (target: string) => `${target} not changed`,
  "timeline.targetNotSaved": (target: string, detail: string) =>
    `${target} not saved: ${detail}`,
  "timeline.targetStoppedAt": (target: string, boundary: string) =>
    `${target} stopped at ${boundary}`,
  "timeline.touchArmed": (target: string, hint: string) =>
    `${target} armed: ${hint}, lift to finish`,
  "topology.extracted": "Separated bleed from mixed tracks.",
  "topology.extracting": "Separating bleed from mixed tracks…",
  "trackMeta.queued": "Track metadata change queued. Still sending.",
  "transcript.ignored": (ignored: boolean, suffix: string = "") =>
    `${ignored ? "Ignored selection" : "Restored selection"}${suffix}`,
  "view.followingPlayhead": "Following the playhead",
  "view.pictureVisibility": (shown: boolean) =>
    `Picture ${shown ? "shown" : "hidden"}`,
  "view.scriptFocus": (on: boolean) => `Script focus ${on ? "on" : "off"}`,
  "view.scriptVisibility": (shown: boolean) =>
    `Script ${shown ? "shown" : "hidden"}`,
  "view.scrolledToPlayhead": "Scrolled to playhead",
  "view.snap": (on: boolean) => `Snap ${on ? "on" : "off"}`,
  "view.trackHeight": (px: number) => `Track height ${px} px`,
  "view.trackHeightMode": (fit: boolean) =>
    fit ? "Tracks fit window height" : "Fixed track height",
  "view.waveformAmplitude": (formattedZoom: string) =>
    `Waveform amplitude ×${formattedZoom}`,
  "wordList.added": (word: string) =>
    `Added “${word}” to this episode's word list`,
  "wordList.already": (word: string) =>
    `“${word}” is already in this episode's word list`,
  "wordList.applied": (count: number) =>
    `Applied the word list in ${count === 1 ? "1 place" : `${count} places`}.`,
  "wordList.applyBusy":
    "Couldn't apply the word list yet: the episode is busy.",
  "wordList.applyFailed": "Couldn't apply the word list. Try again.",
  "wordList.applyNothing": "Nothing to change in the transcript.",
  "wordList.applyQueued": "Apply queued. Still sending.",
  "wordList.applyRunning":
    "Couldn't apply the word list: wait for the run or export to finish.",
  "wordList.busy": (word: string) =>
    `Couldn't add “${word}” yet: the episode is busy.`,
  "wordList.changed": (word: string) =>
    `Couldn't add “${word}”: the word list changed. Nothing was added.`,
  "wordList.full":
    "Couldn't add it: the word list is full (200 words). Nothing was added.",
  "wordList.notAddedMany": (failed: number, total: number) =>
    `Couldn't add ${failed} of ${total} words back to the word list.`,
  "wordList.notAdded": (word: string, detail: string) =>
    `Couldn't add “${word}” to the word list. ${detail}`,
  "wordList.notRemoved": (word: string, detail: string) =>
    `Couldn't remove “${word}” from the word list. ${detail}`,
  "wordList.notRemovedMany": (failed: number, total: number) =>
    `Couldn't remove ${failed} of ${total} words from the word list.`,
  "wordList.overridden": (word: string) =>
    `Couldn't add “${word}” back: another spelling for these words takes priority.`,
  "wordList.readded": (word: string) => `Added “${word}” back to the word list`,
  "wordList.readdedMany": (count: number) =>
    `Added ${count} words back to the word list`,
  "wordList.removed": (word: string) => `Removed “${word}” from the word list`,
  "wordList.removedMany": (count: number) =>
    `Removed ${count} words from the word list`,
  "wordList.removeBusy": (word: string) =>
    `Couldn't remove “${word}” yet: the episode is busy.`,
  "wordList.reopen": "Open the episode again to change its word list.",
  "wordList.stillListed": (word: string) =>
    `Undid the fix. “${word}” stays in the word list`,
  "wordList.wentBackStillListed": (label: string, word: string) =>
    `Went back to "${label}". “${word}” stays in the word list`,
  "wordList.wentBackStillListedMany": (label: string, count: number) =>
    `Went back to "${label}". ${count} words stay in the word list`,
} as const satisfies Record<string, ToastEntry>;

export const PROGRAM_REFUSAL_COPY: Readonly<Record<string, string>> = {
  shot_not_found: "That shot changed after an edit. Pick it again.",
  times_cut:
    "That part of the show was cut in the meantime, so the switch isn't saved.",
  times_unknown:
    "The show changed too much in the meantime, so the switch isn't saved. Make it again.",
};

export type ToastKey = keyof typeof TOAST_COPY;

type ToastArgs<K extends ToastKey> = (typeof TOAST_COPY)[K] extends (
  ...args: infer P
) => string
  ? P
  : [];

/** Resolve a static toast string or invoke a typed parameterized builder. */
export function toastCopy<K extends ToastKey>(
  key: K,
  ...args: ToastArgs<K>
): string {
  const entry = TOAST_COPY[key];
  if (typeof entry === "function") {
    return (entry as (...params: ToastArgs<K>) => string)(...args);
  }
  return entry;
}
