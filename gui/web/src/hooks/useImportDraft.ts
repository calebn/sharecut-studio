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
  | "setNewPerson"
  | "setCameraLabel"
  | "setStorageMode"
  | "setManualOffsetText"
  | "setLipOffsetText"
  | "applyDiscoveredCandidate"
> & {
  /** Empties the form of what was imported from it, and keeps what was typed since. */
  readonly clearImported: (projectPath: string, imported: ImportDraft) => void;
};

/** Without a *newPerson* nobody chose yet: a show without people needs a new one. */
type StoredDraft = Omit<ImportDraft, "newPerson"> & {
  readonly newPerson?: boolean;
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
  /** The files, where they are kept or whose they are changed, so a check of them is old. */
  readonly onFilesChange: () => void;
}): ImportDraftModel {
  const [draftByPath, setDraftByPath] = useState<
    Readonly<Record<string, StoredDraft>>
  >({});
  const defaultTrackId = trackIds[0] ?? "";
  const importDraft = useMemo<ImportDraft>(() => {
    const stored: StoredDraft =
      draftByPath[projectPath] ?? defaultImportDraft(defaultTrackId);
    // Its camera or track can be gone by now, as after an undo, or be new.
    const { cameraId, followsTrackId } = stored;
    const known = trackIds.length === 0 || trackIds.includes(followsTrackId);
    return {
      ...stored,
      cameraId: cameras.some((c) => c.camera_id === cameraId) ? cameraId : "",
      followsTrackId: known ? followsTrackId : defaultTrackId,
      newPerson: trackIds.length === 0 || (stored.newPerson ?? false),
    };
  }, [cameras, defaultTrackId, draftByPath, projectPath, trackIds]);

  const { newPerson } = importDraft;

  const change = useCallback(
    (path: string, patch: (draft: StoredDraft) => Partial<ImportDraft>) =>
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
        "cameraId" in patch ||
        ("newPerson" in patch && patch.newPerson !== newPerson) ||
        // The name of a new person says whose the files are.
        ("label" in patch && newPerson)
      ) {
        onFilesChange();
      }
      change(projectPath, () => patch);
    },
    [active, change, newPerson, onFilesChange, projectPath],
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
    (followsTrackId: string) => update({ followsTrackId, newPerson: false }),
    [update],
  );
  const setNewPerson = useCallback(() => update({ newPerson: true }), [update]);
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
    (candidate: DiscoveredCameraCandidate) => {
      const { sourcePaths, label } = candidate;
      const followsTrackId = candidate.suggestedTrackId?.trim();
      update({
        sourcePathsText: splitLines(sourcePaths.join("\n")).join("\n"),
        cameraId: "",
        label: label.trim(),
        ...(followsTrackId ? { followsTrackId } : {}),
        newPerson: !followsTrackId && candidate.newPerson === true,
      });
    },
    [update],
  );

  const clearImported = useCallback(
    (path: string, imported: ImportDraft) =>
      change(path, (draft) => {
        const files = splitLines(imported.sourcePathsText);
        // An import takes minutes, and the next camera can be filled in meanwhile.
        const left = (key: "cameraId" | "label" | "manualOffsetText") =>
          draft[key] === imported[key] ? "" : draft[key];
        return {
          sourcePathsText: splitLines(draft.sourcePathsText)
            .filter((line) => !files.includes(line))
            .join("\n"),
          cameraId: left("cameraId"),
          label: left("label"),
          manualOffsetText: left("manualOffsetText"),
          // The next files are of someone new too, more often than not.
          ...(imported.newPerson ? { newPerson: draft.newPerson ?? true } : {}),
        };
      }),
    [change],
  );

  return {
    importDraft,
    setSourcePathsText,
    setCameraId,
    setFollowsTrackId,
    setNewPerson,
    setCameraLabel,
    setStorageMode,
    setManualOffsetText,
    setLipOffsetText,
    applyDiscoveredCandidate,
    clearImported,
  };
}
