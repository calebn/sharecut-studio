import { useCallback, useMemo, useState } from "react";
import type { VideoCameraResponse } from "../api";
import {
  type DiscoveredCameraCandidate,
  defaultImportDraft,
  type ImportDraft,
  splitLines,
  type VideoIngestModel,
} from "./videoIngestModel";

type ImportDraftModel = Pick<
  VideoIngestModel,
  | "importDraft"
  | "setSourcePathsText"
  | "setCameraId"
  | "setFollowsTrackId"
  | "setCameraLabel"
  | "setStorageMode"
  | "setManualOffsetText"
  | "setLipOffsetText"
  | "applyDiscoveredCandidate"
> & {
  /** Empties the form of what was imported from it. */
  readonly clearImported: (
    projectPath: string,
    paths: readonly string[],
  ) => void;
};

/** What the import form of the Cameras tab holds, for each project of this visit. */
export function useImportDraft({
  active,
  projectPath,
  trackIds,
  cameras,
  onFilesChange,
}: {
  readonly active: boolean;
  readonly projectPath: string;
  readonly trackIds: readonly string[];
  readonly cameras: readonly VideoCameraResponse[];
  /** The files, where they are kept or their camera changed, so a check of them is old. */
  readonly onFilesChange: () => void;
}): ImportDraftModel {
  const [draftByPath, setDraftByPath] = useState<
    Readonly<Record<string, ImportDraft>>
  >({});
  const defaultTrackId = trackIds[0] ?? "";
  const importDraft = useMemo<ImportDraft>(() => {
    const stored = draftByPath[projectPath];
    if (!stored) return defaultImportDraft(defaultTrackId);
    // Its camera or track can be gone by now, as after an undo, or be new.
    const { cameraId, followsTrackId } = stored;
    const known = trackIds.length === 0 || trackIds.includes(followsTrackId);
    return {
      ...stored,
      cameraId: cameras.some((c) => c.camera_id === cameraId) ? cameraId : "",
      followsTrackId: known ? followsTrackId : defaultTrackId,
    };
  }, [cameras, defaultTrackId, draftByPath, projectPath, trackIds]);

  const change = useCallback(
    (path: string, patch: (draft: ImportDraft) => Partial<ImportDraft>) =>
      setDraftByPath((prev) => {
        const base = prev[path] ?? defaultImportDraft(defaultTrackId);
        return { ...prev, [path]: { ...base, ...patch(base) } };
      }),
    [defaultTrackId],
  );
  const update = useCallback(
    (patch: Partial<ImportDraft>) => {
      if (!active) return;
      if (
        "sourcePathsText" in patch ||
        "storageMode" in patch ||
        "cameraId" in patch
      ) {
        onFilesChange();
      }
      change(projectPath, () => patch);
    },
    [active, change, onFilesChange, projectPath],
  );

  const setSourcePathsText = useCallback(
    (sourcePathsText: string) => update({ sourcePathsText }),
    [update],
  );
  const setCameraId = useCallback(
    (cameraId: string) => update({ cameraId }),
    [update],
  );
  const setFollowsTrackId = useCallback(
    (followsTrackId: string) => update({ followsTrackId }),
    [update],
  );
  const setCameraLabel = useCallback(
    (label: string) => update({ label }),
    [update],
  );
  const setStorageMode = useCallback(
    (storageMode: ImportDraft["storageMode"]) => update({ storageMode }),
    [update],
  );
  const setManualOffsetText = useCallback(
    (manualOffsetText: string) => update({ manualOffsetText }),
    [update],
  );
  const setLipOffsetText = useCallback(
    (lipOffsetText: string) => update({ lipOffsetText }),
    [update],
  );

  const applyDiscoveredCandidate = useCallback(
    ({ sourcePaths, label, suggestedTrackId }: DiscoveredCameraCandidate) => {
      const followsTrackId = suggestedTrackId?.trim();
      update({
        sourcePathsText: splitLines(sourcePaths.join("\n")).join("\n"),
        cameraId: "",
        label: label.trim(),
        ...(followsTrackId ? { followsTrackId } : {}),
      });
    },
    [update],
  );

  const clearImported = useCallback(
    (path: string, paths: readonly string[]) =>
      change(path, (draft) => ({
        // Files can be added while these are imported.
        sourcePathsText: splitLines(draft.sourcePathsText)
          .filter((line) => !paths.includes(line))
          .join("\n"),
        cameraId: "",
        label: "",
        // It was for this camera; the next one is found by its sound.
        manualOffsetText: "",
      })),
    [change],
  );

  return {
    importDraft,
    setSourcePathsText,
    setCameraId,
    setFollowsTrackId,
    setCameraLabel,
    setStorageMode,
    setManualOffsetText,
    setLipOffsetText,
    applyDiscoveredCandidate,
    clearImported,
  };
}
