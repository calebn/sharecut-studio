import type { ComponentProps } from "react";
import type { DeliverExportStatus, ExportedFileKind } from "../../api";
import type { FileAccess } from "../../services/hostFileAccess";
import type { ExportState } from "./deliverLogic";
import type { ExportedFiles } from "./ExportedFiles";
import type { ExportArchive, ExportedFile } from "./exportedFileModel";

export type DeliverFiles = {
  /** Every file the export folder holds; a section keeps the kinds it owns. */
  files: readonly ExportedFile[];
  /** One download of every current file; null in the app, or when none is current. */
  archive: ExportArchive | null;
  /** The export folder by name, for the desktop app's Saved in line; null in a browser. */
  folder?: string | null;
  /** ISO-8601 UTC timestamp of the newest canonical episode audio file, or null. */
  lastExportedAt?: string | null;
  /** An export is running, so the files cannot be downloaded yet. */
  exporting?: boolean;
  access: FileAccess;
  onReveal?: (file: ExportedFile) => void;
  onSaveCopy?: (file: ExportedFile) => Promise<void>;
  onStarted?: () => void;
};

export type NamedExportFiles =
  | { state: "unpublished" }
  | ({ label: string } & (
      | { state: "ready"; rows: DeliverFiles }
      | { state: "loading" }
      | { state: "error" | "missing"; reload: () => void }
    ));

export type FileListProps = ComponentProps<typeof ExportedFiles>;

export function filesOfKinds(
  source: DeliverFiles,
  kinds: readonly ExportedFileKind[],
  running: boolean,
): FileListProps {
  return {
    files: source.files.filter((file) => kinds.includes(file.kind)),
    access: source.access,
    running,
    onReveal: source.onReveal,
    onSaveCopy: source.onSaveCopy,
    onStarted: source.onStarted,
  };
}

export type AfterExport =
  | {
      kind: "reveal";
      file: ExportedFile;
      onReveal?: (file: ExportedFile) => void;
    }
  | { kind: "archive"; archive: ExportArchive; onStarted?: () => void };

/** Whether the last whole export still stands, in this visit or from the server after a reload. */
export function exportStands(
  { phase }: ExportState,
  currency: DeliverExportStatus["currency"] | undefined,
  runningPart: boolean,
): boolean {
  return (
    phase === "done" ||
    (phase === "running" && !runningPart) ||
    (phase === "never" && currency === "current")
  );
}

/**
 * What a finished, current export offers first. The app reveals its main audio file. A
 * browser downloads every current file as one archive.
 */
export function afterExportOf(
  source: DeliverFiles | undefined,
  finished: boolean,
): AfterExport | undefined {
  if (!finished || !source) return undefined;
  if (source.access === "download")
    return source.archive
      ? {
          kind: "archive",
          archive: source.archive,
          onStarted: source.onStarted,
        }
      : undefined;
  const file = source.files.find(
    (candidate) => candidate.kind === "audio" && candidate.current,
  );
  return file ? { kind: "reveal", file, onReveal: source.onReveal } : undefined;
}
