import { useCallback, useEffect, useMemo, useState } from "react";
import {
  type ExportedInventory,
  exportedArchiveHref,
  exportedFileHref,
  listExportedFiles,
  readGuestExportedFiles,
} from "../../api";
import type { FileAccess } from "../../services/hostFileAccess";
import { shareTokenFromKey } from "../../shareMode";
import { isAbortError } from "../../utils/apiError";
import type { ExportArchive, ExportedFile } from "./exportedFileModel";

export type ExportedFilesLoad = "loading" | "ready" | "error";

export type ExportedFilesData = {
  files: readonly ExportedFile[];
  /** The download for every current file; null when there is none or access is not `download`. */
  archive: ExportArchive | null;
  /** The export folder by name; null unless access is `reveal` and the listing names it. */
  folder: string | null;
  /** ISO-8601 UTC timestamp of the newest canonical episode audio file, or null. */
  lastExportedAt: string | null;
  /** An export of the project is running; only a guest listing reports it. */
  exporting: boolean;
  /** The host allows exports from this share link; null while unknown or for the host's own listing. */
  guestRender: boolean | null;
  load: ExportedFilesLoad;
  currentLoad: ExportedFilesLoad;
  reload: () => void;
};

type InventoryRead = { path: string | null; again: string };

const VISIBLE_REFRESH_MS = 30_000;
const EXPORTING_REFRESH_MS = 5_000;

export type ExportedFilesOptions = {
  /** `download` gives each row a link; `reveal` leaves it to the app. */
  access: FileAccess;
  /** Read again when this changes, such as the finish of an export. */
  refreshKey?: string;
  watchGuestPublication?: boolean;
};

function withheldFromGuest(
  projectPath: string,
  file: Pick<ExportedFile, "kind" | "current">,
): boolean {
  return (
    shareTokenFromKey(projectPath) !== null &&
    file.kind === "audio" &&
    !file.current
  );
}

/**
 * What the export folder holds for one project path or share key, read from the server's
 * listing and never from the last job. A failed or cancelled export leaves its files listed.
 * It reads again when `refreshKey` changes and when the window regains focus.
 * The open guest Files page can also check for completed exports without resetting its status.
 */
export function useExportedFiles(
  projectPath: string | null,
  { access, refreshKey, watchGuestPublication = false }: ExportedFilesOptions,
): ExportedFilesData {
  const [listed, setListed] = useState<{
    path: string;
    inventory: ExportedInventory;
  } | null>(null);
  const [exporting, setExporting] = useState<{
    path: string;
    running: boolean;
  } | null>(null);
  const [guestRender, setGuestRender] = useState<{
    path: string;
    allowed: boolean;
  } | null>(null);
  const [settled, setSettled] = useState<{
    read: InventoryRead;
    load: "ready" | "error";
  } | null>(null);
  const [reads, setReads] = useState(0);
  const reload = useCallback(() => setReads((n) => n + 1), []);

  const read = useMemo(
    () => ({ path: projectPath, again: `${refreshKey ?? ""}|${reads}` }),
    [projectPath, refreshKey, reads],
  );
  useEffect(() => {
    const { path } = read;
    if (path === null) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    let revision: string | null = null;
    let running = false;
    const schedule = () => {
      if (signal.aborted || !revision) return;
      const delay = running ? EXPORTING_REFRESH_MS : VISIBLE_REFRESH_MS;
      timer = window.setTimeout(() => {
        if (document.visibilityState === "visible") void loadFiles("quiet");
        else schedule();
      }, delay);
    };
    const loadFiles = async (mode: "foreground" | "quiet") => {
      try {
        const result = watchGuestPublication
          ? await readGuestExportedFiles(path, revision ?? "", signal)
          : {
              inventory: await listExportedFiles(path, signal),
              revision: null,
              exporting: false,
              guestRender: null,
            };
        if (signal.aborted) return;
        if (result.inventory !== null)
          setListed({ path, inventory: result.inventory });
        revision = result.revision;
        if (result.exporting !== null) {
          running = result.exporting;
          setExporting({ path, running });
        }
        if (result.guestRender !== null)
          setGuestRender({ path, allowed: result.guestRender });
        if (mode === "foreground") setSettled({ read, load: "ready" });
      } catch (error) {
        if (signal.aborted || isAbortError(error)) return;
        if (mode === "foreground") {
          running = false;
          setExporting({ path, running: false });
          setSettled({ read, load: "error" });
        }
      }
      schedule();
    };
    void loadFiles("foreground");
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [read, watchGuestPublication]);

  useEffect(() => {
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [reload]);

  const current =
    listed && listed.path === projectPath ? listed.inventory : null;
  const files = useMemo(
    () =>
      (current?.files ?? []).map(
        ({ ticket, ...file }): ExportedFile =>
          access === "download" &&
          projectPath !== null &&
          !withheldFromGuest(projectPath, file)
            ? {
                ...file,
                href: exportedFileHref(projectPath, { id: file.id, ticket }),
              }
            : file,
      ),
    [current, projectPath, access],
  );
  const archive = useMemo(
    () =>
      current?.archive && access === "download" && projectPath !== null
        ? {
            name: current.archive.name,
            count: current.archive.count,
            bytes: current.archive.bytes,
            href: exportedArchiveHref(projectPath, current.archive),
          }
        : null,
    [current, projectPath, access],
  );
  const folder = access === "reveal" && current ? current.folder : null;
  const lastExportedAt = current ? current.lastExportedAt : null;
  return {
    files,
    archive,
    folder,
    lastExportedAt,
    exporting: exporting?.path === projectPath && exporting.running,
    guestRender: guestRender?.path === projectPath ? guestRender.allowed : null,
    load: projectPath === null ? "loading" : (settled?.load ?? "loading"),
    currentLoad: settled?.read === read ? settled.load : "loading",
    reload,
  };
}
