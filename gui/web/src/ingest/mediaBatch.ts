import { uploadMediaFile } from "../api";

export type MediaBatchProgress = {
  completedFiles: number;
  totalFiles: number;
  percent: number;
};

export type StagedUploadEntry = {
  file: File;
  stageId: string;
  /** Its length and the length it should have, when the file is cut off. */
  cutOff?: { sec: number; wholeSec: number };
  oneSide?: true;
};

/** Generate a backend-valid batch id matching `[a-fA-F0-9_-]{8,64}`. */
export function newMediaBatchId(): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return crypto.randomUUID().replace(/-/g, "");
  }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 18)}`;
}

export function isAbortError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === "AbortError") {
    return true;
  }
  return error instanceof Error && error.name === "AbortError";
}

/** Stage every file in a batch off-lock while reporting byte-weighted progress. */
export async function stageFilesForBatch(
  projectPath: string,
  files: readonly File[],
  options: {
    batchId: string;
    signal?: AbortSignal;
    onProgress?: (progress: MediaBatchProgress) => void;
  },
): Promise<StagedUploadEntry[]> {
  const totalBytes = files.reduce(
    (sum, file) => sum + Math.max(1, file.size),
    0,
  );
  let completedBytes = 0;
  let completedFiles = 0;
  let lastReportedPercent = -1;
  const staged: StagedUploadEntry[] = [];

  const emitProgress = (percent: number, doneFiles: number) => {
    const clamped = Math.max(0, Math.min(100, Math.round(percent)));
    if (clamped === lastReportedPercent) return;
    lastReportedPercent = clamped;
    options.onProgress?.({
      completedFiles: doneFiles,
      totalFiles: files.length,
      percent: clamped,
    });
  };

  for (const file of files) {
    if (options.signal?.aborted) {
      throw new DOMException("Import aborted", "AbortError");
    }
    const weight = Math.max(1, file.size);
    const uploaded = await uploadMediaFile(projectPath, file, {
      stageOnly: true,
      batchId: options.batchId,
      signal: options.signal,
      onProgress: (fraction) => {
        const clamped = Math.max(0, Math.min(1, fraction));
        const pct = ((completedBytes + weight * clamped) / totalBytes) * 100;
        emitProgress(Math.min(99, pct), completedFiles);
      },
    });
    const stageId = uploaded.stage_id;
    if (!stageId) {
      throw new Error("upload did not complete");
    }
    const cutOff = uploaded.cut_off;
    staged.push({
      file,
      stageId,
      ...(cutOff && {
        cutOff: { sec: cutOff.sec, wholeSec: cutOff.whole_sec },
      }),
      ...(uploaded.one_side && { oneSide: true }),
    });
    completedBytes += weight;
    completedFiles += 1;
    emitProgress((completedBytes / totalBytes) * 100, completedFiles);
  }
  return staged;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/** What an `ImportMediaBatch` reply says of its tracks. */
export function replyImportBatchResult(reply: Record<string, unknown>): {
  focusTrackId: string | null;
  replacedTrackId: string | null;
  /** The cameras that were in sync with a replaced recording and aren't with the new one. */
  camerasToSync: string[];
} {
  const command = isRecord(reply.command) ? reply.command : null;
  const payload = command && isRecord(command.payload) ? command.payload : null;
  const result = payload && isRecord(payload.result) ? payload.result : null;
  const tracks = Array.isArray(result?.tracks) ? result.tracks : [];
  return {
    camerasToSync: tracks
      .filter(isRecord)
      .flatMap((track) =>
        Array.isArray(track.cameras_to_sync) ? track.cameras_to_sync : [],
      )
      .filter((name): name is string => typeof name === "string"),
    focusTrackId:
      result && typeof result.focus_track_id === "string"
        ? result.focus_track_id
        : null,
    replacedTrackId:
      result && typeof result.replaced_track_id === "string"
        ? result.replaced_track_id
        : null,
  };
}
