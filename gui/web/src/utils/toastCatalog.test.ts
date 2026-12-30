import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../test/sourceFiles";
import { isStoryOrTestFile } from "../test/storyGovernance";
import { TOAST_COPY, toastCopy } from "./toastCatalog";

describe("wordList.removeBusy", () => {
  it("names the word and says the episode is busy", () => {
    expect(toastCopy("wordList.removeBusy", "Wazzu")).toBe(
      "Couldn't remove “Wazzu” yet: the episode is busy.",
    );
  });
});

describe("wordList went back copy", () => {
  it("names the point and the word that stays", () => {
    expect(toastCopy("wordList.wentBackStillListed", "Intro", "Wazuh")).toBe(
      'Went back to "Intro". “Wazuh” stays in the word list',
    );
  });

  it("counts the words that stay without listing them", () => {
    expect(toastCopy("wordList.wentBackStillListedMany", "Intro", 3)).toBe(
      'Went back to "Intro". 3 words stay in the word list',
    );
  });

  it("counts the words removed and added back", () => {
    expect(toastCopy("wordList.removedMany", 3)).toBe(
      "Removed 3 words from the word list",
    );
    expect(toastCopy("wordList.readdedMany", 3)).toBe(
      "Added 3 words back to the word list",
    );
  });

  it("counts the words that could not be removed", () => {
    expect(toastCopy("wordList.notRemovedMany", 1, 3)).toBe(
      "Couldn't remove 1 of 3 words from the word list.",
    );
  });
});

describe("wordList apply copy", () => {
  it("counts the places the word list was applied in", () => {
    expect(toastCopy("wordList.applied", 1)).toBe(
      "Applied the word list in 1 place.",
    );
    expect(toastCopy("wordList.applied", 3)).toBe(
      "Applied the word list in 3 places.",
    );
  });

  it("says each outcome that changed nothing in its own plain line", () => {
    expect(toastCopy("wordList.applyNothing")).toBe(
      "Nothing to change in the transcript.",
    );
    expect(toastCopy("wordList.applyBusy")).toBe(
      "Couldn't apply the word list yet: the episode is busy.",
    );
    expect(toastCopy("wordList.applyRunning")).toBe(
      "Couldn't apply the word list: wait for the run or export to finish.",
    );
    expect(toastCopy("wordList.applyFailed")).toBe(
      "Couldn't apply the word list. Try again.",
    );
    expect(toastCopy("wordList.applyQueued")).toBe(
      "Apply queued. Still sending.",
    );
  });
});

describe("range.kept", () => {
  const kept = (
    verb: "cut" | "mute",
    subject: string,
    suggestion: boolean,
    cause: "device" | "host" | null,
  ) => toastCopy("range.kept", verb, subject, suggestion, cause);

  it("pins the copy per verb, suggestion and cause", () => {
    expect(kept("cut", '"glimpse"', false, null)).toBe(
      'Couldn\'t cut "glimpse" yet. Your cut is kept and will be sent again.',
    );
    expect(kept("cut", '"glimpse"', false, "device")).toBe(
      "Couldn't cut \"glimpse\" yet. Your cut is kept and sends when you're back online.",
    );
    expect(kept("mute", "this clip", false, null)).toBe(
      "Couldn't mute this clip yet. Your mute is kept and will be sent again.",
    );
    expect(kept("cut", "this range", false, "device")).toBe(
      "Couldn't cut this range yet. Your cut is kept and sends when you're back online.",
    );
    expect(kept("cut", '"glimpse"', true, "host")).toBe(
      "Couldn't send your suggestion to cut \"glimpse\" yet. It's kept and sends when the host is back.",
    );
    expect(kept("mute", '"glimpse"', true, null)).toBe(
      "Couldn't send your suggestion to mute \"glimpse\" yet. It's kept and will be sent again.",
    );
  });

  it("never says queued, pending or reconnect", () => {
    for (const verb of ["cut", "mute"] as const)
      for (const suggestion of [false, true])
        for (const cause of [null, "device", "host"] as const)
          expect(kept(verb, "this range", suggestion, cause)).not.toMatch(
            /queued|Reconnect|pending/i,
          );
  });
});

describe("toastCatalog", () => {
  it("resolves static copy entries verbatim", () => {
    expect(toastCopy("feedback.undoExpired")).toBe("Too late to undo.");
    expect(toastCopy("playback.episodeUpdated")).toBe("Episode updated.");
    expect(toastCopy("playback.pausedEpisodeChanged")).toBe(
      "Playback paused because the episode changed.",
    );
    expect(toastCopy("trackMeta.queued")).toBe(
      "Track metadata change queued. Still sending.",
    );
    expect(toastCopy("prepare.dropNonAudioOnCard")).toBe(
      "Only audio files can replace a track.",
    );
    expect(toastCopy("deliver.cancellingExport")).toBe("Cancelling export…");
    expect(toastCopy("deliver.exportCancelled")).toBe("Export cancelled.");
    expect(toastCopy("deliver.exportCopyChanged")).toBe(
      "That export changed. Refresh the file list and try again.",
    );
    expect(toastCopy("deliver.exportCopyFailed")).toBe(
      "Studio couldn't save that copy. Choose another location or try again.",
    );
    expect(toastCopy("deliver.exportCopyInExportDir")).toBe(
      "Choose a folder outside this episode's export folder.",
    );
    expect(toastCopy("deliver.exportCopyNoPicker")).toBe(
      "This computer couldn't open a save dialog. Use Download in your browser.",
    );
    expect(toastCopy("deliver.exportCopySaved")).toBe("Export copy saved.");
    expect(toastCopy("deliver.exportLostTrack")).toBe(
      "Lost track of the export. It may still finish; check Deliver.",
    );
    expect(toastCopy("deliver.undoNeedsEditor")).toBe(
      "Undo needs Editor access",
    );
    expect(toastCopy("feedback.redoStale")).toBe(
      "Can't redo: the project changed since. Nothing was redone.",
    );
    expect(toastCopy("range.noAudioOnTracks")).toBe(
      "No audio on those tracks in this range",
    );
    expect(toastCopy("record.micStopped")).toBe(
      "Your mic stopped. Open Record to reconnect it.",
    );
    expect(toastCopy("record.videoStopped")).toBe(
      "Your video isn't being recorded. Open Record to see why.",
    );
    expect(toastCopy("record.takeNotOnTimeline")).toBe(
      "That take is not on the timeline yet.",
    );
    expect(toastCopy("review.dropCutFailed")).toBe(
      "Could not drop your cut. Try again.",
    );
    expect(toastCopy("review.findMoreFailed")).toBe(
      "Could not find more suggestions.",
    );
    expect(toastCopy("review.findingMore")).toBe("Finding more suggestions…");
    expect(toastCopy("review.sendingInProgress")).toBe(
      "Sending is in progress. Try again in a moment.",
    );
    expect(toastCopy("review.wordNotOnTimeline")).toBe(
      "This word is not on the timeline.",
    );
    expect(toastCopy("script.cutAllNotApplied")).toBe(
      "Nothing was cut. The edit was not applied.",
    );
    expect(toastCopy("script.cutAllQueued")).toBe(
      "Cut all queued. Still sending.",
    );
    expect(toastCopy("script.cutAllSuggested")).toBe(
      "Cut all was suggested for review. Nothing was cut yet.",
    );
    expect(toastCopy("script.cutAllSuggestionQueued")).toBe(
      "Cut all queued as a suggestion for host review. Reconnect to send it.",
    );
    expect(toastCopy("script.replaceQueued")).toBe(
      "Replace queued. Still sending.",
    );
    expect(toastCopy("script.replacedAll")).toBe("Replaced the matching words");
    expect(toastCopy("script.replacedOne")).toBe("Replaced 1");
    expect(toastCopy("host.mixRefreshed")).toBe("Mix preview refreshed");
    expect(toastCopy("host.refreshingMix")).toBe("Refreshing mix preview…");
    expect(toastCopy("host.transcriptUpdated")).toBe("Transcript updated");
    expect(toastCopy("host.updatingTranscript")).toBe("Updating transcript…");
    expect(toastCopy("timeline.chooseTrack")).toBe("Choose at least one track");
    expect(toastCopy("presence.stoppedFollowing")).toBe("Stopped following");
  });

  it("formats parameterized builders with exact spacing and punctuation", () => {
    expect(toastCopy("presence.following", "Guest 3")).toBe(
      "Following Guest 3",
    );
    expect(toastCopy("presence.leaderLeft", "Guest 3")).toBe("Guest 3 left");
    expect(toastCopy("library.preparingExport", "Interview Kit")).toBe(
      "Preparing Interview Kit to export…",
    );
    expect(toastCopy("ingest.importing", 1)).toBe("Importing 1 file…");
    expect(toastCopy("ingest.importing", 3, " — note")).toBe(
      "Importing 3 files… — note",
    );
    expect(toastCopy("ingest.camerasToSync", ["Wide"])).toBe(
      "Wide isn't in sync any more. Sync it in Video, Cameras.",
    );
    expect(toastCopy("ingest.camerasToSync", ["Wide", "Side"])).toBe(
      "Wide and Side aren't in sync any more. Sync them in Video, Cameras.",
    );
    expect(toastCopy("ingest.camerasToSync", ["A", "B", "C"])).toBe(
      "3 cameras aren't in sync any more. Sync them in Video, Cameras.",
    );
    expect(toastCopy("ingest.importedTrack", false, "Host", "0:42")).toBe(
      "Added Host · 0:42",
    );
    expect(
      toastCopy("ingest.importedTrack", true, "Guest", null, " — skipped"),
    ).toBe("Replaced Guest — skipped");
    expect(toastCopy("ingest.notAudio", 1, "notes.txt")).toBe(
      "notes.txt is not an audio file. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );
    expect(toastCopy("ingest.notAudio", 2, "a.txt")).toBe(
      "2 of those files are not audio. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );
    expect(toastCopy("feedback.undoFailed", "Server offline")).toBe(
      "Undo failed: Server offline",
    );
    expect(toastCopy("feedback.undoFailed", "Server offline", 2, 5)).toBe(
      "Undo failed after 2 of 5: Server offline",
    );
    expect(toastCopy("feedback.undoPartialStale", 1, 3)).toBe(
      "Undid 1 of 3. Can't undo the rest: the project changed since.",
    );
    expect(toastCopy("models.removeFailed", "Whisper", "Locked")).toBe(
      "Couldn't remove Whisper. Locked",
    );
    expect(toastCopy("action.failed", "Delete", "Network timeout")).toBe(
      "Delete failed: Network timeout",
    );
    expect(toastCopy("chapters.addedAt", "Chapter 5", "12:04")).toBe(
      "Added Chapter 5 at 12:04",
    );
    expect(toastCopy("chapters.needsTitle", "Intro")).toBe(
      "A chapter needs a title. Kept Intro",
    );
    expect(toastCopy("chapters.needsTitle", "")).toBe(
      "A chapter needs a title",
    );
    expect(
      toastCopy("chapters.notRestored", "Intro", "Chapter 4", "0:12"),
    ).toBe("Intro not restored: Chapter 4 starts at 0:12");
    expect(toastCopy("chapters.restored", "Intro")).toBe("Restored Intro");
    expect(toastCopy("chapters.timeTaken", "Intro", "0:12")).toBe(
      "Intro already starts at 0:12",
    );
    expect(toastCopy("edit.clipsDeleted", false, 1)).toBe("Deleted clip");
    expect(toastCopy("edit.clipsDeleted", true, 3)).toBe(
      "Ripple deleted 3 clips",
    );
    expect(toastCopy("edit.pasted")).toBe("Pasted at playhead (same track)");
    expect(toastCopy("edit.pasted", "0:42")).toBe(
      "Pasted at 0:42 (same track)",
    );
    expect(toastCopy("edit.wordsKept", 1)).toBe("Kept 1 word");
    expect(toastCopy("edit.wordsKept", 3)).toBe("Kept 3 words");
    expect(toastCopy("edit.wordsKept", 5, 2)).toBe("Kept 5 words on 2 tracks");
    expect(toastCopy("edit.wordsKept", 1, 1)).toBe("Kept 1 word");
    expect(toastCopy("edit.wordsKeptSome", 3, 2, "host")).toBe(
      "Kept 3 words. 2 cut words can only come back through History.",
    );
    expect(toastCopy("edit.wordsKeptSome", 1, 1, "host")).toBe(
      "Kept 1 word. 1 cut word can only come back through History.",
    );
    expect(toastCopy("edit.wordsKeptSome", 3, 2, "guest")).toBe(
      "Kept 3 words. 2 cut words can't be put back from here.",
    );
    expect(toastCopy("record.pickupGone", "replace")).toBe(
      "Not set: those words changed. Select them again in Edit.",
    );
    expect(toastCopy("record.pickupGone", "insert")).toBe(
      "Not set: the audio at that spot changed. Pick the spot again in Edit.",
    );
    expect(toastCopy("record.pickupNotSet", "take")).toBe(
      "Not set: this room already has a take.",
    );
    expect(toastCopy("record.pickupNotSet", "live")).toBe(
      "Not set: a take is under way.",
    );
    expect(toastCopy("record.pickupNotSet", "ended")).toBe(
      "Not set: this room has ended.",
    );
    expect(toastCopy("edit.seamRestored", 0, 1)).toBe("Restored cut");
    expect(toastCopy("edit.seamRestored", 2.44, 3)).toBe(
      "Restored 2.4 s on 3 tracks",
    );
    expect(toastCopy("host.recordRoomCreated", true)).toBe(
      "Record room created and guest link copied",
    );
    expect(toastCopy("host.recordRoomCreated", false, "Mic muted.")).toBe(
      "Record room created. Mic muted.",
    );
    expect(toastCopy("host.landedClips", 2)).toBe(
      "Landed 2 clip(s) on the timeline",
    );
    expect(toastCopy("range.roomToneFilled", 1)).toBe(
      "Filled room tone in 1 place. Use Undo to restore it.",
    );
    expect(
      toastCopy("range.roomToneFilled", 2, {
        skipped: ["Track A"],
      }),
    ).toBe(
      "Filled room tone in 2 places. Not everywhere: Track A. Undo restores the last one.",
    );
    expect(
      toastCopy("range.roomToneFilled", 2, {
        stopped: "Offline",
        queued: 1,
      }),
    ).toBe(
      "Filled room tone in 2 places. Then it stopped: Offline. Undo restores the last one.",
    );
    expect(toastCopy("range.roomToneFilled", 1, { queued: 2 })).toBe(
      "Filled room tone in 1 place. 2 more queued until you reconnect. Use Undo to restore it.",
    );
    expect(toastCopy("transcript.ignored", true)).toBe("Ignored selection");
    expect(toastCopy("transcript.ignored", false, " (text not verified)")).toBe(
      "Restored selection (text not verified)",
    );
    expect(toastCopy("view.scriptFocus", true)).toBe("Script focus on");
    expect(toastCopy("view.scriptVisibility", false)).toBe("Script hidden");
    expect(toastCopy("view.trackHeight", 88)).toBe("Track height 88 px");
    expect(toastCopy("view.trackHeightMode", true)).toBe(
      "Tracks fit window height",
    );
    expect(toastCopy("deliver.cancelExportFailed", "Offline")).toBe(
      "Couldn't cancel the export. Offline",
    );
    expect(toastCopy("deliver.exportFailed", "Disk full")).toBe(
      "Export failed. Disk full",
    );
    expect(toastCopy("deliver.exportSubjectFailed", "the full mix")).toBe(
      "Couldn't export the full mix. Try Export again.",
    );
    expect(toastCopy("deliver.exporting", "0:01–0:03 (full mix)")).toBe(
      "Exporting 0:01–0:03 (full mix)…",
    );
    expect(toastCopy("edit.returnToPinned", "Show edit")).toBe(
      "Show edit to return to it",
    );
    expect(toastCopy("palette.shortcutConflict", "K", "Split")).toBe(
      "K is already Split",
    );
    expect(
      toastCopy(
        "palette.shortcutMayNotFire",
        "Redo",
        "Ctrl+Shift+Z",
        "Ctrl+Shift+1",
      ),
    ).toBe(
      "Redo keeps Ctrl+Shift+Z, also takes Ctrl+Shift+1, which may not fire with its Shift rule on this keyboard",
    );
    expect(toastCopy("prepare.renameTrackFailed", "nope")).toBe(
      "Could not rename the track: nope",
    );
    expect(toastCopy("record.changeTrackFailed", "try again")).toBe(
      "Could not change the track: try again",
    );
    expect(toastCopy("record.placeRecordingFailed", "Ava", "conflict")).toBe(
      "Could not place Ava's recording: conflict",
    );
    expect(toastCopy("record.placedRecording", "Ava")).toBe(
      "Placed Ava's recording on the timeline.",
    );
    expect(toastCopy("record.placedRecordingAdded", "Ava")).toBe(
      "Added Ava's recording alongside the timeline.",
    );
    expect(toastCopy("record.placedRecordingReplaced", "Ava")).toBe(
      "Replaced Ava's partial audio on the timeline.",
    );
    expect(toastCopy("record.recoveryLinkCopied", "Ava")).toBe(
      "Recovery link copied for Ava.",
    );
    expect(toastCopy("record.recoveryLinkCopyBlocked", "Ava")).toBe(
      "Recovery link ready for Ava, but copying was blocked. Copy it from the card.",
    );
    expect(toastCopy("record.recoveryLinkCreateFailed", "Ava", "offline")).toBe(
      "Could not create a recovery link for Ava: offline",
    );
    expect(toastCopy("record.recoveryLinkRevokeFailed", "Ava", "offline")).toBe(
      "Could not revoke the recovery link for Ava: offline",
    );
    expect(toastCopy("record.recoveryLinkRevoked", "Ava")).toBe(
      "Recovery link revoked for Ava.",
    );
    expect(toastCopy("record.renameSessionFailed", "try again")).toBe(
      "Could not rename the session: try again",
    );
    expect(toastCopy("review.droppedCut", "12:04")).toBe(
      "Dropped your cut at 12:04",
    );
    expect(toastCopy("script.textFixed", "hello")).toBe("Text fixed: hello");
    expect(toastCopy("timeline.edgeSaved", "Trim")).toBe("Trim saved");
    expect(toastCopy("timeline.rangeSelected", 2, 3)).toBe(
      "Range 2.00–3.00 s selected",
    );
    expect(toastCopy("timeline.targetArmed", "End", "drag")).toBe(
      "End armed: drag",
    );
    expect(toastCopy("timeline.targetAtLimit", "Trim end")).toBe(
      "Trim end is at its limit",
    );
    expect(toastCopy("timeline.targetNotChanged", "End")).toBe(
      "End not changed",
    );
    expect(toastCopy("timeline.targetNotSaved", "End", "refused")).toBe(
      "End not saved: refused",
    );
    expect(toastCopy("timeline.targetStoppedAt", "Trim end", "playhead")).toBe(
      "Trim end stopped at playhead",
    );
    expect(toastCopy("timeline.touchArmed", "Clip", "drag to move it")).toBe(
      "Clip armed: drag to move it, lift to finish",
    );
  });

  it("names the sound when Keep brought back no whole word", () => {
    expect(toastCopy("edit.wordsKeptSome", 0, 1, "host", 2)).toBe(
      "Restored 2.0 s. 1 cut word can only come back through History.",
    );
    expect(toastCopy("edit.wordsKeptSome", 2, 0, "guest")).toBe(
      "Kept 2 words. Another cut can't be put back from here.",
    );
  });

  it("keeps every static TOAST_COPY entry non-empty and trimmed", () => {
    for (const [key, entry] of Object.entries(TOAST_COPY)) {
      if (typeof entry !== "string") continue;
      expect(entry.length, `${key} must be non-empty`).toBeGreaterThan(0);
      expect(entry.trim(), `${key} must be trimmed`).toBe(entry);
    }
  });

  it("uses every TOAST_COPY key in production source", () => {
    const prodSources = walkTsFiles(SRC_ROOT)
      .filter((file) => {
        const rel = srcRelative(file);
        return (
          !isStoryOrTestFile(rel) &&
          !/\.spec\.[jt]sx?$/.test(rel) &&
          !/\.generated\.[jt]sx?$/.test(rel) &&
          rel !== "utils/toastCatalog.ts"
        );
      })
      .map((file) => readFileSync(file, "utf8"))
      .join("\n");

    const unused = Object.keys(TOAST_COPY).filter(
      (key) =>
        !prodSources.includes(`"${key}"`) && !prodSources.includes(`'${key}'`),
    );
    expect(unused).toEqual([]);
  });
});
