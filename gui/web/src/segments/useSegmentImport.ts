import { useRef } from "react";
import {
  cancelSegmentImport,
  commitSegmentImport,
  previewSegmentImport,
  type SegmentImportPreview,
  type SegmentSaveResult,
} from "../api";
import { IMPORT_FAILED } from "../system/importSheet/importCopy";
import {
  type CommitFailure,
  isDroppedCommitFailure,
  type StagedImport,
  type StagedImportState,
  useStagedImport,
} from "../system/importSheet/useStagedImport";
import { ApiError, errorMessage } from "../utils/apiError";
import { importedMessage } from "./importMessages";

export type SegmentImportState = StagedImportState<SegmentImportPreview>;

export type SegmentImport = StagedImport<SegmentImportPreview>;

type Options = {
  /** Segments may have changed after a lost commit reply: read the list again. */
  onChanged?: () => void;
  /** The row to show once the file is in the library (or already was), and what to say. */
  onDone: (id: string, message: string) => void;
};

export function useSegmentImport({
  onChanged,
  onDone,
}: Options): SegmentImport {
  const hadDroppedCommit = useRef(false);
  return useStagedImport({
    stage: previewSegmentImport,
    commit: (preview: SegmentImportPreview) =>
      commitSegmentImport(preview.token),
    cancel: cancelSegmentImport,
    onChosen: () => {
      hadDroppedCommit.current = false;
    },
    onCommitted: (preview: SegmentImportPreview, result: SegmentSaveResult) => {
      hadDroppedCommit.current = false;
      onDone(result.id, importedMessage(preview.name, result));
    },
    onCommitFailed: (failure): CommitFailure<SegmentImportPreview> => {
      const message = errorMessage(failure, IMPORT_FAILED);
      if (
        failure instanceof ApiError &&
        (failure.status === 404 || failure.code === "segment_import_unknown")
      ) {
        if (hadDroppedCommit.current) {
          hadDroppedCommit.current = false;
          onChanged?.();
        }
        return { phase: "error", message };
      }
      if (isDroppedCommitFailure(failure)) {
        hadDroppedCommit.current = true;
      }
      return { phase: "preview", notice: message };
    },
    settleWithoutCommit: (preview: SegmentImportPreview) =>
      preview.outcome === "unchanged" && preview.existing_id !== null
        ? () =>
            onDone(
              preview.existing_id as string,
              importedMessage(preview.name, {
                status: "unchanged",
                id: preview.existing_id as string,
                version: preview.version,
              }),
            )
        : null,
  });
}
