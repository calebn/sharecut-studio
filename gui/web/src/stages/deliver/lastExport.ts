import type { DeliverFiles } from "./deliverFiles";
import type { ExportArchive, ExportedFile } from "./exportedFileModel";

const SECONDS_PER_MINUTE = 60;
const SECONDS_PER_HOUR = 3600;
const SECONDS_PER_DAY = 86400;

export type LastExportAction =
  | { kind: "reveal"; file: ExportedFile; label: "Reveal" }
  | { kind: "archive"; archive: ExportArchive; label: "Download all" }
  | { kind: "download"; file: ExportedFile; label: "Download" };

export type LastExportSummary = {
  state: "done" | "needs-you";
  title: string;
  detail?: string;
  action: LastExportAction;
};

/** Formats an ISO-8601 export timestamp as a compact relative age, or null when invalid. */
export function formatLastExportAge(
  exportedAt: string,
  nowMs: number,
): string | null {
  const ms = Date.parse(exportedAt);
  if (Number.isNaN(ms)) return null;
  const sec = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (sec < SECONDS_PER_MINUTE) return "just now";
  if (sec < SECONDS_PER_HOUR)
    return `${Math.floor(sec / SECONDS_PER_MINUTE)} min ago`;
  if (sec < SECONDS_PER_DAY)
    return `${Math.floor(sec / SECONDS_PER_HOUR)} h ago`;
  const days = Math.floor(sec / SECONDS_PER_DAY);
  return `${days} ${days === 1 ? "day" : "days"} ago`;
}

/** Derives the persisted Last export status row summary from the exported files inventory. */
export function lastExportSummaryOf(
  files: DeliverFiles | undefined,
  nowMs: number,
): LastExportSummary | null {
  if (!files?.lastExportedAt) return null;
  const when = formatLastExportAge(files.lastExportedAt, nowMs);
  if (when === null) return null;
  const audio = files.files.filter(
    (file) => file.kind === "audio" && !file.id.startsWith("clips/"),
  );
  const firstAudio = audio[0];
  if (!firstAudio) return null;
  const currentAudio = audio.find((file) => file.current);
  const current = currentAudio !== undefined;
  const primaryFile = currentAudio ?? firstAudio;
  const action: LastExportAction =
    files.access === "reveal"
      ? { kind: "reveal", file: primaryFile, label: "Reveal" }
      : current && files.archive
        ? { kind: "archive", archive: files.archive, label: "Download all" }
        : { kind: "download", file: primaryFile, label: "Download" };
  return {
    state: current ? "done" : "needs-you",
    title: `Last export ${when}`,
    ...(current ? {} : { detail: "Edited since export" }),
    action,
  };
}
