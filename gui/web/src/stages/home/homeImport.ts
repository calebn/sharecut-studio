import { createEpisodeProject, enqueueSetupRun } from "../../api";
import {
  isAudioIngestFile,
  isOtherAudioFile,
  isVideoFile,
} from "../../ingest/dropLabels";
import { ingestIntoNewProject } from "../../ingest/ingestFiles";
import { refusalLine } from "../../ingest/refusals";
import { errorMessage } from "../../utils/apiError";
import { plural } from "../../utils/format";
import { type ImportNotes, writeOpenIntent } from "../../utils/openIntent";
import { applySoundScanStart } from "../prepare/applySoundScanStart";
import { importingLine, importStoppedLine } from "./homeModel";

export const IMPORT_CANCELLED_NOTICE = "Import cancelled.";

export function importingProgressLine(count: number, percent: number): string {
  if (percent > 0 && percent < 100) {
    return `Importing ${count} ${plural(count, "file")} · ${percent}%`;
  }
  return importingLine(count);
}

export type HomeFileImportCallbacks = {
  setWorking: (label: string | undefined) => void;
  setCancelWorking: (cancel: (() => void) | undefined) => void;
  setNotice: (notice: string | undefined) => void;
  reloadRecents: () => void;
  navigate: (projectPath: string) => true;
};

/** The files an episode starts with, and what to say of the videos and other sound files among the rest. */
export function homeFiles(
  files: readonly File[],
  cameras: boolean,
): { audio: File[]; notes?: ImportNotes } {
  const names = files.filter(isVideoFile).map((file) => file.name);
  const fileNotes = refusalLine(files.filter(isOtherAudioFile), cameras);
  return {
    audio: files.filter(isAudioIngestFile),
    notes:
      names.length > 0 || fileNotes
        ? { names, cameras, ...(fileNotes && { fileNotes }) }
        : undefined,
  };
}

/** Create a new episode from Home and atomically import all selected files with live progress and cancel. */
export async function runHomeFileImport(
  files: readonly File[],
  name: string,
  callbacks: HomeFileImportCallbacks,
  notes?: ImportNotes,
): Promise<boolean | undefined> {
  if (files.length === 0) return undefined;
  const controller = new AbortController();
  callbacks.setCancelWorking(() => () => {
    controller.abort();
  });
  try {
    const created = await createEpisodeProject("", name);
    if (controller.signal.aborted) {
      callbacks.reloadRecents();
      callbacks.setNotice(IMPORT_CANCELLED_NOTICE);
      return undefined;
    }
    await applySoundScanStart(created.project_path);
    if (controller.signal.aborted) {
      callbacks.reloadRecents();
      callbacks.setNotice(IMPORT_CANCELLED_NOTICE);
      return undefined;
    }
    const ingested = await ingestIntoNewProject(created.project_path, files, {
      signal: controller.signal,
      onProgress: (progress) => {
        if (!controller.signal.aborted) {
          callbacks.setWorking(
            importingProgressLine(files.length, progress.percent),
          );
        }
      },
      onCommitStart: () => {
        callbacks.setCancelWorking(undefined);
        callbacks.setWorking(importingLine(files.length));
      },
    });
    callbacks.setCancelWorking(undefined);
    if (ingested.cancelled) {
      callbacks.reloadRecents();
      callbacks.setNotice(IMPORT_CANCELLED_NOTICE);
      return undefined;
    }
    if (ingested.failed !== undefined) {
      callbacks.reloadRecents();
      callbacks.setNotice(
        importStoppedLine({
          reason: errorMessage(ingested.failed),
          added: ingested.added,
          total: files.length,
          name: created.name,
          projectPath: created.project_path,
        }),
      );
      return undefined;
    }
    let queued: boolean;
    try {
      queued = await enqueueSetupRun(created.project_path);
    } catch {
      callbacks.reloadRecents();
      callbacks.setNotice(
        [
          `Audio was added to "${created.name}". Open it from Recent episodes to start processing.`,
          ingested.fileNotes,
        ]
          .filter(Boolean)
          .join(" "),
      );
      return undefined;
    }
    writeOpenIntent(created.project_path, {
      stage: "prepare",
      autoRun: !queued || undefined,
      notes: ingested.fileNotes
        ? {
            names: [],
            cameras: false,
            ...notes,
            fileNotes: [ingested.fileNotes, notes?.fileNotes]
              .filter(Boolean)
              .join(" "),
          }
        : notes,
    });
    return callbacks.navigate(created.project_path);
  } finally {
    callbacks.setCancelWorking(undefined);
  }
}
