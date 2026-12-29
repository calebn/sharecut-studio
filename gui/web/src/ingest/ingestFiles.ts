import { ApiError, errorMessage } from "../utils/apiError";
/**
 * Single ingest path for drop / picker / Import command.
 * Stage all files off-lock, then commit ONE atomic ImportMediaBatch command.
 */

import {
  cancelStagedMediaBatch,
  type ImportMediaBatchItemInput,
  importMediaBatchCommand,
  replyHistoryHead,
} from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import type { HistoryEntryId } from "../types/project";
import { newCommandId } from "../utils/documentClient";
import type { ImportNotes } from "../utils/openIntent";
import { formatIngestDuration } from "../utils/time";
import { toastCopy } from "../utils/toastCatalog";
import { openStudioFor } from "../video/programShotActions";
import { isAudioIngestFile, isVideoFile, trackHasMedia } from "./dropLabels";
import {
  isAbortError,
  type MediaBatchProgress,
  newMediaBatchId,
  replyImportBatchResult,
  type StagedUploadEntry,
  stageFilesForBatch,
} from "./mediaBatch";

/** Imports under way: busy ends when the last one settles, not the first. */
let imports = 0;
let filesInFlight = 0;
const replacementTails = new Map<string, Map<string, Promise<boolean>>>();

export type IngestTarget = { kind: "track"; id: string } | { kind: "new" };

/** Whether a file is on its way to this track. */
export const awaitsAudio = (projectPath: string, trackId: string): boolean =>
  replacementTails.get(projectPath)?.has(trackId) === true;

function enqueueReplacement(
  projectPath: string,
  trackId: string,
  run: (hasMedia: boolean) => Promise<boolean>,
): Promise<boolean> {
  let projectTails = replacementTails.get(projectPath);
  if (!projectTails) {
    projectTails = new Map();
    replacementTails.set(projectPath, projectTails);
  }

  const previous = projectTails.get(trackId) ?? Promise.resolve(false);
  const operation = previous.then(run);
  const tail = operation.catch(() => false);
  projectTails.set(trackId, tail);
  void tail.then(() => {
    if (projectTails?.get(trackId) !== tail) return;
    projectTails.delete(trackId);
    if (projectTails.size === 0) replacementTails.delete(projectPath);
  });
  return operation;
}

function stemLabel(filename: string): string {
  const base = filename.replace(/\.[^.]+$/, "").trim();
  return base || "Track";
}

/** A track id from free text: lowercase, `[a-z0-9_-]` only. */
export function slugText(text: string): string {
  const stem = text
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return stem || "track";
}

function slugId(filename: string): string {
  return slugText(stemLabel(filename));
}

export function uniqueTrackId(preferred: string, taken: Set<string>): string {
  if (!taken.has(preferred)) {
    return preferred;
  }
  let i = 2;
  while (taken.has(`${preferred}_${i}`)) {
    i += 1;
  }
  return `${preferred}_${i}`;
}

function buildNewTrackItems(
  staged: readonly { file: File; stageId: string }[],
  taken: Set<string>,
): ImportMediaBatchItemInput[] {
  return staged.map(({ file, stageId }) => {
    const tid = uniqueTrackId(slugId(file.name), taken);
    taken.add(tid);
    return {
      stage_id: stageId,
      track_id: tid,
      replace_existing: false,
      label: stemLabel(file.name),
    };
  });
}

async function cancelBatchBestEffort(
  projectPath: string,
  batchId: string,
): Promise<void> {
  try {
    await cancelStagedMediaBatch(projectPath, batchId);
  } catch {}
}

/** The host answered no, so nothing uses its files. After a lost connection it may still. */
const wasRefused = (error: unknown): boolean =>
  error instanceof ApiError &&
  error.status !== null &&
  (error.status < 500 || error.status === 507);

export type NewProjectIngest = {
  /** Files that became tracks (all of them when committed, 0 on cancel/failure). */
  added: number;
  /** True when the user cancelled before commit started. */
  cancelled?: boolean;
  /** What stopped the import; nothing was added. */
  failed?: unknown;
  /** What to say of the files that came in: one was cut off, or came in as one side. */
  fileNotes?: string;
};

export type NewProjectIngestOptions = {
  signal?: AbortSignal;
  onProgress?: (progress: MediaBatchProgress) => void;
  onCommitStart?: () => void;
};

/**
 * Stages every file off-lock and commits them in ONE atomic ImportMediaBatch
 * command into a project the store has not opened yet (Home's Import).
 */
export async function ingestIntoNewProject(
  projectPath: string,
  files: readonly File[],
  options?: NewProjectIngestOptions,
): Promise<NewProjectIngest> {
  if (files.length === 0) {
    return { added: 0 };
  }
  const batchId = newMediaBatchId();
  const commandId = newCommandId();
  let committing = false;
  try {
    const staged = await stageFilesForBatch(projectPath, files, {
      batchId,
      signal: options?.signal,
      onProgress: options?.onProgress,
    });
    if (options?.signal?.aborted) {
      await cancelBatchBestEffort(projectPath, batchId);
      return { added: 0, cancelled: true };
    }
    committing = true;
    options?.onCommitStart?.();
    const taken = new Set<string>();
    const items = buildNewTrackItems(staged, taken);
    await importMediaBatchCommand(
      projectPath,
      { batch_id: batchId, items },
      { commandId },
    );
    return { added: files.length, fileNotes: fileNotesOf(staged) || undefined };
  } catch (err: unknown) {
    if (!committing || wasRefused(err)) {
      await cancelBatchBestEffort(projectPath, batchId);
    }
    if (!committing) {
      if (options?.signal?.aborted || isAbortError(err)) {
        return { added: 0, cancelled: true };
      }
    }
    return { added: 0, failed: err };
  }
}

function focusImportedTrack(trackId: string): void {
  const s = useDawStore.getState();
  s.setSelection({ kind: "track", trackId }, null);
}

function announceImportResult(
  trackId: string,
  opts: {
    replaced: boolean;
    undo?: HistoryEntryId | null;
    skipped?: string;
    camerasToSync?: readonly string[];
  },
): void {
  const s = useDawStore.getState();
  const cameras = opts.camerasToSync ?? [];
  const track = s.project?.tracks.find((t) => t.id === trackId);
  const label = track?.label || trackId;
  const dur = track?.duration_sec;
  const duration = dur != null && dur > 0 ? formatIngestDuration(dur) : null;
  const imported = toastCopy(
    "ingest.importedTrack",
    opts.replaced,
    label,
    duration,
    opts.skipped ?? "",
  );
  const lost = cameras.length > 0;
  const message = lost
    ? [
        `${imported.replace(/\.$/, "")}.`,
        toastCopy("ingest.camerasToSync", cameras),
      ].join(" ")
    : imported;
  s.announceStatus(message, {
    undo: opts.undo ?? null,
    action:
      lost && s.programSession
        ? { label: "Open Cameras", run: openCameras }
        : undefined,
  });
}

/** Why *refused* files stay out. A camera file has a place of its own where the host does video. */
function refusalLine(
  refused: readonly File[],
  videos: readonly File[],
): string {
  const others = refused.filter((file) => !videos.includes(file));
  return [
    videos.length > 0 &&
      toastCopy("ingest.isVideo", videos.length, videos[0]?.name),
    others.length > 0 &&
      toastCopy("ingest.notAudio", others.length, others[0]?.name),
  ]
    .filter(Boolean)
    .join(" ");
}

const openCameras = () =>
  openStudioFor({ tab: "cameras", shotId: null, cameraId: null });

/** Which files were cut off, and by how much. Empty when none was. */
function cutOffLine(staged: readonly StagedUploadEntry[]): string {
  const cut = staged.filter((one) => one.cutOff);
  const first = cut[0];
  if (!first?.cutOff) return "";
  const { sec, wholeSec } = first.cutOff;
  const of = `${formatIngestDuration(sec)} of ${formatIngestDuration(wholeSec)}`;
  return toastCopy("ingest.cutOff", cut.length, first.file.name, of);
}

function fileNotesOf(staged: readonly StagedUploadEntry[]): string {
  const kept = staged.filter((one) => one.oneSide);
  const name = kept[0]?.file.name;
  const oneSide = name && toastCopy("ingest.oneSide", kept.length, name);
  return [cutOffLine(staged), oneSide].filter(Boolean).join(" ");
}

/** Home imported the audio of a drop. Says what it left out or found in it, now that the show is open. */
export function sayImportNotes({
  names,
  cameras,
  fileNotes,
}: ImportNotes): void {
  const key = cameras ? "ingest.isVideo" : "ingest.notAudio";
  const videos = names.length > 0 && toastCopy(key, names.length, names[0]);
  useDawStore
    .getState()
    .announceStatus([fileNotes, videos].filter(Boolean).join(" "), {
      action:
        videos && cameras
          ? { label: "Open Cameras", run: openCameras }
          : undefined,
    });
}

export async function ingestFiles(
  files: File[],
  target: IngestTarget,
): Promise<void> {
  const s = useDawStore.getState();
  const projectPath = s.projectPath;
  if (!projectPath || !files.length) {
    return;
  }

  const refused = files.filter((file) => !isAudioIngestFile(file));
  const list = files.filter(isAudioIngestFile);
  // Only an open show whose host does video has a program session.
  const videos = s.programSession ? refused.filter(isVideoFile) : [];
  const refusal = refusalLine(refused, videos);
  const skipped = refused.length > 0 ? ` — ${refusal}` : "";
  let said = skipped;
  if (list.length === 0) {
    s.announceStatus(refusal, {
      tone: "error",
      action:
        videos.length > 0
          ? { label: "Open Cameras", run: openCameras }
          : undefined,
    });
    return;
  }
  const ingestTarget: IngestTarget =
    target.kind === "track"
      ? { kind: "track", id: target.id }
      : { kind: "new" };
  imports += 1;
  filesInFlight += list.length;
  s.setIngestBusy(true, filesInFlight);

  const run = async (hadMedia: boolean): Promise<boolean> => {
    let hasMedia = hadMedia;
    let focusId: string | null = null;
    let undoHead: HistoryEntryId | null = null;
    const batchId = newMediaBatchId();
    const commandId = newCommandId();
    const controller = new AbortController();
    let committing = false;
    let cancelled = false;

    const cancelBatch = () => {
      if (committing || cancelled) return;
      cancelled = true;
      controller.abort();
    };
    const cancelAction = { label: "Cancel", run: cancelBatch };

    try {
      const current = useDawStore.getState();
      if (current.projectPath !== projectPath) return hasMedia;
      const track =
        ingestTarget.kind === "track"
          ? current.project?.tracks.find((one) => one.id === ingestTarget.id)
          : undefined;
      const replaced =
        hadMedia ||
        (ingestTarget.kind === "track" &&
          trackHasMedia({
            mediaPath: track?.media_path,
            clipCount:
              current.project?.clips?.tracks?.[ingestTarget.id]?.length ?? 0,
          }));
      current.announceStatus(
        toastCopy("ingest.importing", list.length, skipped),
        { action: cancelAction },
      );

      const staged = await stageFilesForBatch(projectPath, list, {
        batchId,
        signal: controller.signal,
        onProgress: (progress) => {
          if (
            committing ||
            cancelled ||
            useDawStore.getState().projectPath !== projectPath
          ) {
            return;
          }
          if (progress.percent > 0 && progress.percent < 100) {
            useDawStore
              .getState()
              .announceStatus(
                toastCopy(
                  "ingest.importingProgress",
                  list.length,
                  progress.percent,
                  skipped,
                ),
                { action: cancelAction },
              );
          }
        },
      });

      if (useDawStore.getState().projectPath !== projectPath) {
        await cancelBatchBestEffort(projectPath, batchId);
        return hasMedia;
      }
      if (cancelled || controller.signal.aborted) {
        await cancelBatchBestEffort(projectPath, batchId);
        useDawStore
          .getState()
          .announceStatus(toastCopy("ingest.cancelled", skipped));
        return hasMedia;
      }

      committing = true;
      const fileNotes = fileNotesOf(staged);
      if (fileNotes) said = ` — ${fileNotes}${refusal && ` ${refusal}`}`;
      const latest = useDawStore.getState();
      const taken = new Set((latest.project?.tracks ?? []).map((t) => t.id));
      let items: ImportMediaBatchItemInput[];
      if (ingestTarget.kind === "track") {
        const first = staged[0]!;
        items = [
          {
            stage_id: first.stageId,
            track_id: ingestTarget.id,
            replace_existing: true,
          },
          ...buildNewTrackItems(staged.slice(1), taken),
        ];
      } else {
        items = buildNewTrackItems(staged, taken);
      }

      const reply = await importMediaBatchCommand(
        projectPath,
        { batch_id: batchId, items },
        { commandId },
      );
      if (ingestTarget.kind === "track") {
        hasMedia = true;
      }
      undoHead = replyHistoryHead(reply);
      const batchResult = replyImportBatchResult(reply);
      focusId =
        batchResult.focusTrackId ??
        items[items.length - 1]?.track_id ??
        (ingestTarget.kind === "track" ? ingestTarget.id : null);

      await refreshDocumentProject(projectPath);
      if (useDawStore.getState().projectPath !== projectPath) return hasMedia;
      if (focusId) {
        focusImportedTrack(focusId);
        if (replaced && ingestTarget.kind === "track") {
          announceImportResult(ingestTarget.id, {
            replaced: true,
            undo: undoHead,
            skipped: said,
            camerasToSync: batchResult.camerasToSync,
          });
        } else {
          announceImportResult(focusId, {
            replaced: false,
            undo: undoHead,
            skipped: said,
          });
        }
      } else {
        useDawStore
          .getState()
          .announceStatus(toastCopy("ingest.complete", said), {
            undo: undoHead,
          });
      }
    } catch (err) {
      if (!committing || wasRefused(err)) {
        await cancelBatchBestEffort(projectPath, batchId);
      }
      if (useDawStore.getState().projectPath !== projectPath) return hasMedia;
      if (cancelled || (!committing && isAbortError(err))) {
        useDawStore
          .getState()
          .announceStatus(toastCopy("ingest.cancelled", skipped));
        return hasMedia;
      }
      const reason = errorMessage(err);
      useDawStore
        .getState()
        .announceStatus(toastCopy("ingest.failed", reason, skipped), {
          tone: "error",
        });
      try {
        await refreshDocumentProject(projectPath);
      } catch {}
    } finally {
      imports -= 1;
      filesInFlight -= list.length;
      if (imports === 0) useDawStore.getState().setIngestBusy(false);
      else useDawStore.getState().setIngestBusy(true, filesInFlight);
    }
    return hasMedia;
  };

  if (ingestTarget.kind === "track") {
    await enqueueReplacement(projectPath, ingestTarget.id, run);
  } else {
    await run(false);
  }
}

export function pickAudioFiles(multiple = true): Promise<File[]> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "audio/*,.wav,.mp3,.m4a,.flac,.aiff,.aif,.ogg";
    input.multiple = multiple;
    input.style.display = "none";
    let settled = false;
    const finish = (files: File[]) => {
      if (settled) {
        return;
      }
      settled = true;
      window.removeEventListener("focus", onWindowFocus);
      input.remove();
      resolve(files);
    };
    const onWindowFocus = () => {
      window.setTimeout(() => {
        finish(input.files ? Array.from(input.files) : []);
      }, 300);
    };
    input.onchange = () => {
      finish(input.files ? Array.from(input.files) : []);
    };
    input.addEventListener("cancel", () => finish([]));
    window.addEventListener("focus", onWindowFocus);
    document.body.appendChild(input);
    input.click();
  });
}
