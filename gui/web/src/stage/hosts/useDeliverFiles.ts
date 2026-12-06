import { isTauri } from "@tauri-apps/api/core";
import { useMemo } from "react";
import { revealExportedFile, saveExportedFileCopy } from "../../api";
import type {
  DeliverFiles,
  NamedExportFiles,
} from "../../stages/deliver/deliverFiles";
import type {
  ExportedFile,
  FileAccess,
} from "../../stages/deliver/exportedFileModel";
import {
  type ExportedFilesLoad,
  type ExportedFilesOptions,
  useExportedFiles,
} from "../../stages/deliver/useExportedFiles";
import { useDawStore } from "../../state/dawStore";
import { ApiError } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";
import { type ExportReceipt, exportTargetLabel } from "./exportReceipt";

const STARTED = "Download started. Check your downloads.";
const REVEAL_ERRORS = new Map([
  [
    "export_file_gone",
    "That export file is gone. Export it again to show it in its folder.",
  ],
  [
    "reveal_unavailable",
    "This computer couldn't open its file manager. Open the episode's folder directly.",
  ],
]);
const REVEAL_FAILED = "Studio couldn't show that export file. Try again.";

export function hostFileAccess(): FileAccess {
  return isTauri() ? "reveal" : "download";
}

/**
 * The export folder's files for one project path or share key, with what a row does on press.
 * A guest only downloads; the host reveals in the app and downloads in a browser.
 */
export function useDeliverFiles(
  projectPath: string | null,
  options: ExportedFilesOptions,
): DeliverFiles & {
  guestRender: boolean | null;
  load: ExportedFilesLoad;
  currentLoad: ExportedFilesLoad;
  reload: () => void;
} {
  const { access } = options;
  const {
    files,
    archive,
    folder,
    lastExportedAt,
    exporting,
    guestRender,
    load,
    currentLoad,
    reload,
  } = useExportedFiles(projectPath, options);
  return useMemo(
    () => ({
      files,
      archive,
      folder,
      lastExportedAt,
      exporting,
      guestRender,
      load,
      currentLoad,
      reload,
      access,
      onStarted: () =>
        useDawStore.getState().announceStatus(STARTED, { toast: false }),
      onSaveCopy:
        access === "reveal" && projectPath
          ? async (file: ExportedFile) => {
              const { projectEpoch } = useDawStore.getState();
              const currentDeliver = () => {
                const state = useDawStore.getState();
                return (
                  state.stage === "deliver" &&
                  state.projectPath === projectPath &&
                  state.projectEpoch === projectEpoch
                );
              };
              try {
                if (
                  (await saveExportedFileCopy(projectPath, file.id)) &&
                  currentDeliver()
                ) {
                  useDawStore
                    .getState()
                    .announceStatus(toastCopy("deliver.exportCopySaved"), {});
                }
              } catch (error) {
                if (!currentDeliver()) return;
                const code = error instanceof ApiError ? error.code : null;
                const message =
                  code === "export_copy_in_export_dir"
                    ? toastCopy("deliver.exportCopyInExportDir")
                    : code === "export_copy_no_picker"
                      ? toastCopy("deliver.exportCopyNoPicker")
                      : code === "export_copy_changed" ||
                          code === "export_file_gone"
                        ? toastCopy("deliver.exportCopyChanged")
                        : toastCopy("deliver.exportCopyFailed");
                useDawStore
                  .getState()
                  .announceStatus(message, { tone: "error" });
              }
            }
          : undefined,
      onReveal: (file: ExportedFile) => {
        if (projectPath === null) return;
        const {
          projectEpoch,
          projectPath: openPath,
          stage,
        } = useDawStore.getState();
        let current = stage === "deliver" && openPath === projectPath;
        const stop = useDawStore.subscribe((state) => {
          if (
            state.stage !== "deliver" ||
            state.projectPath !== projectPath ||
            state.projectEpoch !== projectEpoch
          ) {
            current = false;
            stop();
          }
        });
        void revealExportedFile(projectPath, file.id)
          .catch((error: unknown) => {
            if (!current) return;
            const message =
              error instanceof ApiError && error.code !== null
                ? REVEAL_ERRORS.get(error.code)
                : undefined;
            useDawStore
              .getState()
              .announceStatus(message ?? REVEAL_FAILED, { tone: "error" });
          })
          .finally(stop);
      },
    }),
    [
      files,
      archive,
      folder,
      lastExportedAt,
      exporting,
      guestRender,
      load,
      currentLoad,
      reload,
      access,
      projectPath,
    ],
  );
}

export function namedExportFiles(
  receipt: Extract<ExportReceipt, { kind: "named" }>,
  inventory: ReturnType<typeof useDeliverFiles>,
): NamedExportFiles {
  const label = `${exportTargetLabel(receipt.target)} files`;
  if (inventory.currentLoad === "loading") return { label, state: "loading" };
  if (inventory.currentLoad === "error")
    return { label, state: "error", reload: inventory.reload };
  const byId = new Map(inventory.files.map((file) => [file.id, file]));
  const files: ExportedFile[] = [];
  for (const id of receipt.fileIds) {
    const file = byId.get(id);
    if (!file) return { label, state: "missing", reload: inventory.reload };
    files.push(file);
  }
  return { label, state: "ready", rows: { ...inventory, files } };
}
