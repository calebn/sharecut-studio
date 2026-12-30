import { plural } from "../utils/format";

export const AUDIO_INGEST_EXTENSIONS = [
  ".wav",
  ".mp3",
  ".m4a",
  ".flac",
  ".aiff",
  ".aif",
  ".ogg",
  ".opus",
  ".aac",
] as const;

type NamedFile = { name: string; type: string };

function endsIn(file: NamedFile, endings: readonly string[]): boolean {
  const lower = file.name.toLowerCase();
  return endings.some((ending) => lower.endsWith(ending));
}

/** By its ending, as the host decides: a type that only the browser knows is refused there after the upload. */
export function isAudioIngestFile(file: NamedFile): boolean {
  return endsIn(file, AUDIO_INGEST_EXTENSIONS);
}

const VIDEO_EXTENSIONS = [".mp4", ".mov", ".mkv", ".webm", ".m4v"] as const;

export function isVideoFile(file: NamedFile): boolean {
  if (isAudioIngestFile(file) || file.type.startsWith("audio/")) return false;
  return file.type.startsWith("video/") || endsIn(file, VIDEO_EXTENSIONS);
}

// Browsers often give these no type.
const OTHER_AUDIO_EXTENSIONS = [".amr", ".wma", ".caf", ".3ga"] as const;

/** Sound in a kind of file that the host refuses. */
export function isOtherAudioFile(file: NamedFile): boolean {
  if (isAudioIngestFile(file) || isVideoFile(file)) return false;
  return file.type.startsWith("audio/") || endsIn(file, OTHER_AUDIO_EXTENSIONS);
}

export function audioFilesFromDrop(list: FileList | File[]): File[] {
  return Array.from(list).filter(isAudioIngestFile);
}

/** The same with videos and other sound files, for a target that says what to do with those instead. */
export function mediaFilesFromDrop(list: FileList | File[]): File[] {
  return Array.from(list).filter(
    (file) =>
      isAudioIngestFile(file) || isVideoFile(file) || isOtherAudioFile(file),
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
