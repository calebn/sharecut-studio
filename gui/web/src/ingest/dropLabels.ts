import { plural } from "../utils/format";

export const AUDIO_INGEST_EXTENSIONS = [
  ".wav",
  ".mp3",
  ".m4a",
  ".flac",
  ".aiff",
  ".aif",
  ".ogg",
] as const;

export function isAudioIngestFile(file: {
  name: string;
  type: string;
}): boolean {
  if (file.type.startsWith("audio/")) {
    return true;
  }
  const lower = file.name.toLowerCase();
  return AUDIO_INGEST_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

const VIDEO_EXTENSIONS = [".mp4", ".mov", ".mkv", ".webm", ".m4v"] as const;

export function isVideoFile(file: { name: string; type: string }): boolean {
  if (isAudioIngestFile(file)) return false;
  const lower = file.name.toLowerCase();
  return (
    file.type.startsWith("video/") ||
    VIDEO_EXTENSIONS.some((ext) => lower.endsWith(ext))
  );
}

export function audioFilesFromDrop(list: FileList | File[]): File[] {
  return Array.from(list).filter(isAudioIngestFile);
}

/** The same with the videos, for a target that says where a video goes instead. */
export function mediaFilesFromDrop(list: FileList | File[]): File[] {
  return Array.from(list).filter(
    (file) => isAudioIngestFile(file) || isVideoFile(file),
  );
}

/** Count file items on a drag (files.length is often 0 during dragover). */
export function fileCountFromDataTransfer(
  dt: Pick<DataTransfer, "items"> | null | undefined,
): number {
  if (!dt?.items) {
    return 0;
  }
  return Array.from(dt.items).filter((i) => i.kind === "file").length;
}

export function trackHasMedia(opts: {
  mediaPath?: string | null;
  clipCount: number;
}): boolean {
  return opts.clipCount > 0 || Boolean(opts.mediaPath);
}

/** Overlay while dragging over an existing lane. */
export function laneDropLabel(opts: {
  trackLabel: string;
  replacing: boolean;
  fileCount: number;
}): string {
  const name = opts.trackLabel || "track";
  if (opts.fileCount <= 1) {
    return opts.replacing ? `Replace ${name}` : `Add to ${name}`;
  }
  const extras = opts.fileCount - 1;
  const head = opts.replacing ? `1 replaces ${name}` : `1 adds to ${name}`;
  return `${head} · ${extras} new ${plural(extras, "track")}`;
}

/** Overlay while dragging onto the + Track / empty-session target. */
export function newTracksDropLabel(fileCount: number): string {
  if (fileCount <= 1) {
    return "Create new track";
  }
  return `Create ${fileCount} new tracks`;
}
