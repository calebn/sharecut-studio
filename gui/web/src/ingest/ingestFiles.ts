import { errorMessage } from "../utils/apiError";
/**
 * Single ingest path for drop / picker / Import command.
 * Upload bytes then document commands (never fork probe/clip logic in the UI).
 */

import {
  addTrackCommand,
  replyHistoryHead,
  setTrackMediaCommand,
  uploadMediaFile,
} from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import type { HistoryEntryId } from "../types/project";
import { plural } from "../utils/format";
import { formatIngestDuration } from "../utils/time";
import { isAudioIngestFile, trackHasMedia } from "./dropLabels";

/** Imports under way: busy ends when the last one settles, not the first. */
let imports = 0;
let filesInFlight = 0;
const replacementTails = new Map<string, Map<string, Promise<boolean>>>();

export type IngestTarget = { kind: "track"; id: string } | { kind: "new" };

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

async function createTrackWithMedia(
  projectPath: string,
  file: File,
  taken: Set<string>,
): Promise<string> {
  const tid = uniqueTrackId(slugId(file.name), taken);
  taken.add(tid);
  await addTrackCommand(projectPath, {
    track_id: tid,
    label: stemLabel(file.name),
  });
  const up = await uploadMediaFile(projectPath, file);
  await setTrackMediaCommand(projectPath, tid, up.rel_path!);
  return tid;
}

export type NewProjectIngest = {
  /** Files that became tracks before the first failure (all of them when none failed). */
  added: number;
  /** What stopped the import; later files were not tried. */
  failed?: unknown;
};

/**
 * Adds each file as a new track of a project the store has not opened yet
 * (Home's Import). Stops at the first failure and reports how many were added.
 */
export async function ingestIntoNewProject(
  projectPath: string,
  files: readonly File[],
): Promise<NewProjectIngest> {
  const taken = new Set<string>();
  let added = 0;
  for (const file of files) {
    try {
      await createTrackWithMedia(projectPath, file, taken);
    } catch (failed: unknown) {
      return { added, failed };
    }
    added += 1;
  }
  return { added };
}

function focusImportedTrack(trackId: string): void {
  const s = useDawStore.getState();
  s.setSelection({ kind: "track", trackId });
}

function announceImportResult(
  trackId: string,
  opts: {
    replaced: boolean;
    undo?: HistoryEntryId | null;
    skipped?: string;
  },
): void {
  const s = useDawStore.getState();
  const track = s.project?.tracks.find((t) => t.id === trackId);
  const label = track?.label || trackId;
  const verb = opts.replaced ? "Replaced" : "Added";
  const dur = track?.duration_sec;
  if (dur != null && dur > 0) {
    s.announceStatus(
      `${verb} ${label} · ${formatIngestDuration(dur)}${opts.skipped ?? ""}`,
      { undo: opts.undo ?? null },
    );
  } else {
    s.announceStatus(`${verb} ${label}${opts.skipped ?? ""}`, {
      undo: opts.undo ?? null,
    });
  }
}

function refusalLine(refused: readonly File[]): string {
  const subject =
    refused.length === 1
      ? `${refused[0]!.name} is not an audio file.`
      : `${refused.length} of those files are not audio.`;
  return `${subject} WAV, MP3, M4A, FLAC, AIFF and OGG work.`;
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
  const skipped = refused.length > 0 ? ` — ${refusalLine(refused)}` : "";
  if (list.length === 0) {
    s.announceStatus(refusalLine(refused), { tone: "error" });
    return;
  }
  const ingestTarget: IngestTarget =
    target.kind === "track"
      ? { kind: "track", id: target.id }
      : { kind: "new" };
  const taken = new Set((s.project?.tracks ?? []).map((t) => t.id));
  imports += 1;
  filesInFlight += list.length;
  s.setIngestBusy(true, filesInFlight);
  const run = async (hadMedia: boolean): Promise<boolean> => {
    let hasMedia = hadMedia;
    let focusId: string | null = null;
    let undoHead: HistoryEntryId | null = null;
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
        `Importing ${list.length} ${plural(list.length, "file")}…${skipped}`,
      );
      if (ingestTarget.kind === "track") {
        const first = list[0]!;
        const uploaded = await uploadMediaFile(projectPath, first);
        if (useDawStore.getState().projectPath !== projectPath) return hasMedia;
        focusId = ingestTarget.id;
        for (const extra of list.slice(1)) {
          focusId = await createTrackWithMedia(projectPath, extra, taken);
        }
        const swap = await setTrackMediaCommand(
          projectPath,
          ingestTarget.id,
          uploaded.rel_path!,
        );
        hasMedia = true;
        undoHead = replyHistoryHead(swap);
      } else {
        for (const file of list) {
          focusId = await createTrackWithMedia(projectPath, file, taken);
        }
      }
      await refreshDocumentProject(projectPath);
      if (useDawStore.getState().projectPath !== projectPath) return hasMedia;
      if (focusId) {
        focusImportedTrack(focusId);
        if (replaced && ingestTarget.kind === "track") {
          announceImportResult(ingestTarget.id, {
            replaced,
            undo: undoHead,
            skipped,
          });
        } else {
          announceImportResult(focusId, {
            replaced: false,
            undo: null,
            skipped,
          });
        }
      } else {
        useDawStore.getState().announceStatus(`Import complete${skipped}`);
      }
    } catch (err) {
      if (useDawStore.getState().projectPath !== projectPath) return hasMedia;
      const reason = errorMessage(err);
      useDawStore
        .getState()
        .announceStatus(`Import failed: ${reason}${skipped}`, {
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
