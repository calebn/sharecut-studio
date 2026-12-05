import { plural } from "./format";

type ToastEntry = string | ((...args: never[]) => string);

/**
 * Centralized copy catalog for visible status toasts (`announceStatus`).
 * Keep user-facing phrasing exact and typed; add new keys here instead of
 * introducing inline literals at `announceStatus(...)` call sites.
 */
export const TOAST_COPY = {
  "deliver.copyFailed": (what: string) =>
    `Could not copy ${what}. Select it and copy by hand.`,
  "feedback.reopenCheckError": (detail: string) =>
    `The transcript check could not be reopened: ${detail}`,
  "feedback.reopenCheckFailed": "The transcript check could not be reopened.",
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
  "ingest.complete": (skipped: string = "") => `Import complete${skipped}`,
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
  "ingest.notAudio": (count: number, firstName?: string) =>
    `${
      count === 1
        ? `${firstName ?? ""} is not an audio file.`
        : `${count} of those files are not audio.`
    } WAV, MP3, M4A, FLAC, AIFF and OGG work.`,
  "library.preparingExport": (name: string) => `Preparing ${name} to export…`,
  "models.removeBusy": (name: string) =>
    `${name} stays: a download or job is running.`,
  "models.removeFailed": (name: string, detail: string) =>
    `Couldn't remove ${name}. ${detail}`,
  "models.removed": (name: string) => `${name} removed.`,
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
  "prepare.saveCleanupFailed": (detail: string) =>
    `Could not save Cleanup: ${detail}`,
  "prepare.saveSettingsFailed": (detail: string) => `Could not save: ${detail}`,
  "prepare.saveTrackNameFailed": (detail: string) =>
    `Could not save the name: ${detail}`,
  "prepare.soundScanStartUnconfirmed":
    "Could not confirm this browser's choice for sound actions. Check Advanced before processing. Episode switches reset when ShareCut restarts.",
  "prepare.startRunFailed": (detail: string) => `Could not start: ${detail}`,
  "trackMeta.queued": "Track metadata change queued. Still sending.",
} as const satisfies Record<string, ToastEntry>;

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
