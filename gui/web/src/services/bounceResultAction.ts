import {
  exportedFileHref,
  listExportedFiles,
  revealExportedFile,
} from "../api";
import { useDawStore } from "../state/dawStore";
import type { ToastAction } from "../state/types";
import { errorMessage } from "../utils/apiError";
import type { FileAccess } from "./hostFileAccess";

const FILE_GONE = "That export file is gone. Export it again.";

const fail = (error: unknown) =>
  useDawStore.getState().announceStatus(errorMessage(error), { tone: "error" });

function download(href: string, name: string): void {
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = name;
  anchor.hidden = true;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
}

export function fileIdsOf(job: {
  result?: { [key: string]: unknown } | null;
}): string[] {
  const raw = job.result?.file_ids;
  return Array.isArray(raw)
    ? raw.filter((id): id is string => typeof id === "string")
    : [];
}

export function bounceResultAction(
  projectPath: string,
  fileIds: readonly string[],
  access: FileAccess,
): ToastAction | undefined {
  const first = fileIds[0];
  if (first === undefined) return undefined;
  if (access === "reveal")
    return {
      label: "Reveal",
      run: async () => {
        try {
          let file: string | undefined = first;
          if (fileIds.length > 1) {
            const { files } = await listExportedFiles(projectPath);
            file = fileIds.find((id) => files.some((there) => there.id === id));
          }
          if (file === undefined) throw new Error(FILE_GONE);
          await revealExportedFile(projectPath, file);
        } catch (error) {
          fail(error);
        }
      },
    };
  return {
    label: "Download",
    run: async () => {
      try {
        const listed = await listExportedFiles(projectPath);
        const files = listed.files.filter(({ id }) => fileIds.includes(id));
        if (files.length === 0) {
          throw new Error(FILE_GONE);
        }
        for (const file of files) {
          download(exportedFileHref(projectPath, file), file.name);
        }
      } catch (error) {
        fail(error);
      }
    },
  };
}
