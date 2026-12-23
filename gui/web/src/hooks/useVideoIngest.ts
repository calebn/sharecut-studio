import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  discoverVideoCameraFolder,
  fetchVideoCameras,
  importVideoCameras,
  JobCancelledError,
  planVideoImport,
  relinkVideoCamera,
  removeVideoCamera,
  type StartVideoSyncOptions,
  syncVideoCameras,
  type VideoCameraImportResponse,
  type VideoCameraPreflightResponse,
  type VideoCameraRelinkResponse,
  type VideoCameraResponse,
  type VideoFolderDiscoveryResponse,
  type VideoStorageMode,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { plural } from "../utils/format";
import { runVideoSync } from "../video/runVideoFilesJob";
import { soundSyncLine } from "../video/soundSyncLine";
import { useCameraListRefresh } from "./useCameraListRefresh";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

type IngestSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly lastImport: VideoCameraImportResponse | null;
  readonly lastRelink: VideoCameraRelinkResponse | null;
  readonly lastSync: string | null;
  readonly folderDiscovery: VideoFolderDiscoveryResponse | null;
};

export type DiscoveredCameraCandidate = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  readonly suggestedTrackId: string | null;
};

export type ImportDraft = {
  readonly sourcePathsText: string;
  /** The camera that gets the files; empty for a new one. */
  readonly cameraId: string;
  readonly followsTrackId: string;
  readonly label: string;
  readonly storageMode: VideoStorageMode;
  readonly manualOffsetText: string;
  readonly lipOffsetText: string;
};

/** A check of the files the draft names, dropped as soon as the draft changes them. */
type ImportPlan = {
  readonly projectPath: string;
  readonly cameraId: string;
  readonly response: VideoCameraPreflightResponse;
};

export type UseVideoIngestOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly trackIds?: readonly string[];
};

export type VideoIngestModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly importDraft: ImportDraft;
  readonly searchRootsText: string;
  readonly folderPathText: string;
  readonly folderDiscovery: VideoFolderDiscoveryResponse | null;
  readonly lastImport: VideoCameraImportResponse | null;
  readonly lastRelink: VideoCameraRelinkResponse | null;
  readonly lastSync: string | null;
  readonly setSourcePathsText: (value: string) => void;
  readonly setCameraId: (value: string) => void;
  readonly setFollowsTrackId: (value: string) => void;
  readonly setCameraLabel: (value: string) => void;
  readonly setStorageMode: (mode: VideoStorageMode) => void;
  readonly setManualOffsetText: (value: string) => void;
  readonly setLipOffsetText: (value: string) => void;
  readonly setSearchRootsText: (value: string) => void;
  readonly setFolderPathText: (value: string) => void;
  /** Scans *folder*, or the one that was typed. */
  readonly discoverFolder: (folder?: string) => Promise<void>;
  readonly applyDiscoveredCandidate: (
    candidate: DiscoveredCameraCandidate,
  ) => void;
  /** What the import would do, once checked. */
  readonly importPlan: VideoCameraPreflightResponse | null;
  readonly checkImport: () => Promise<void>;
  readonly dropImportPlan: () => void;
  readonly importCamera: () => Promise<void>;
  readonly relinkMedia: (cameraId: string, mediaId: string) => Promise<void>;
  /** Takes out one file of a camera, or the camera. Undo has it back. */
  readonly removeCamera: (
    cameraId: string,
    mediaId?: string | null,
  ) => Promise<void>;
  /** Every camera, one of them, or one of its files. */
  readonly syncCameras: (
    cameraId?: string | null,
    mediaId?: string | null,
  ) => Promise<void>;
  /** Reads the cameras again at the host's press, and drops the last error. */
  readonly refresh: () => Promise<void>;
  /** Reads the cameras again by itself; what an action failed with stays. */
  readonly reload: () => Promise<void>;
};

const NO_TRACKS: readonly string[] = [];
const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];
const EMPTY_SNAPSHOT: Omit<IngestSnapshot, "projectPath"> = {
  visible: false,
  cameras: EMPTY_CAMERAS,
  lastImport: null,
  lastRelink: null,
  lastSync: null,
  folderDiscovery: null,
};

function defaultImportDraft(defaultTrackId: string): ImportDraft {
  return {
    sourcePathsText: "",
    cameraId: "",
    followsTrackId: defaultTrackId,
    label: "",
    storageMode: "auto",
    manualOffsetText: "",
    lipOffsetText: "0",
  };
}

function mergeSnapshot(
  prev: IngestSnapshot | null,
  projectPath: string,
  patch: Partial<Omit<IngestSnapshot, "projectPath">>,
): IngestSnapshot {
  const base = prev?.projectPath === projectPath ? prev : EMPTY_SNAPSHOT;
  return { ...base, ...patch, projectPath };
}

/** What a fresh list of cameras changes in the snapshot. */
function listed(
  answer: Awaited<ReturnType<typeof fetchVideoCameras>>,
): Pick<IngestSnapshot, "visible" | "cameras"> {
  return {
    visible: answer.visible && answer.cameras.length > 0,
    cameras: answer.visible ? answer.cameras : EMPTY_CAMERAS,
  };
}

/** One path a line. A comma can be part of a name. */
function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

function parseFinite(text: string, label: string): number {
  const num = Number(text);
  if (!Number.isFinite(num)) {
    throw new Error(`${label} must be a finite number.`);
  }
  return num;
}

/** The typed offset, or null when the sound is to tell it. */
function parseManualOffset(text: string): number | null {
  return text.trim() ? parseFinite(text, "Manual offset") : null;
}

function parseLipOffset(text: string): number {
  return parseFinite(text, "Lip-sync offset");
}

/**
 * Host-only Video Camera Ingest, Relink & Sync hook (`VID-06` Slice 6):
 * manages project cameras, import/relink/sync mutations with single-flight
 * aborts and cross-project isolation, and refreshes cameras after mutations.
 */
export function useVideoIngest(
  options: UseVideoIngestOptions,
): VideoIngestModel {
  const { enabled, projectPath, trackIds = NO_TRACKS } = options;

  const [snapshot, setSnapshot] = useState<IngestSnapshot | null>(null);
  const patchSnapshot = useCallback(
    (path: string, patch: Partial<Omit<IngestSnapshot, "projectPath">>) =>
      setSnapshot((prev) => mergeSnapshot(prev, path, patch)),
    [],
  );
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [draftByPath, setDraftByPath] = useState<
    Readonly<Record<string, ImportDraft>>
  >({});
  const [searchRootsByPath, setSearchRootsByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [folderPathByPath, setFolderPathByPath] = useState<
    Readonly<Record<string, string>>
  >({});

  const [importPlan, setImportPlan] = useState<ImportPlan | null>(null);
  const checkRef = useRef(0);
  const dropImportPlan = useCallback(() => {
    checkRef.current += 1;
    setImportPlan(null);
  }, []);
  useEffect(() => dropImportPlan, [dropImportPlan, projectPath]);

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-ingest");

  const mountedRef = useRef(true);
  /** The error that shows is that the cameras could not be read. */
  const loadFailedRef = useRef(false);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      mutationControllerRef.current?.abort();
      mutationControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    projectPathRef.current = projectPath;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    if (!active) {
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      return;
    }

    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === projectPath;

    fetchVideoCameras(projectPath, controller.signal)
      .then(
        (camResp) => {
          if (!isCurrent()) return;
          patchSnapshot(projectPath, listed(camResp));
          loadFailedRef.current = false;
          setErrorOwner(null);
          setError(null);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          loadFailedRef.current = true;
          setErrorOwner(projectPath);
          setError(errorMessage(failure, LOAD_FAILED));
        },
      )
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current && requestIdRef.current === requestId) {
          setLoadingPath((cur) => (cur === projectPath ? null : cur));
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
    };
  }, [active, patchSnapshot, projectPath, setError]);

  const reload = useCallback(async (): Promise<void> => {
    if (!active) return;
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
    setLoadingPath(targetPath);

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath;

    try {
      const camResp = await fetchVideoCameras(targetPath, controller.signal);
      if (!isCurrent()) return;
      patchSnapshot(targetPath, listed(camResp));
      if (loadFailedRef.current) {
        loadFailedRef.current = false;
        setErrorOwner(null);
        setError(null);
      }
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
      loadFailedRef.current = true;
      setErrorOwner(targetPath);
      setError(errorMessage(failure, LOAD_FAILED));
    } finally {
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
      if (mountedRef.current && requestIdRef.current === requestId) {
        setLoadingPath((cur) => (cur === targetPath ? null : cur));
      }
    }
  }, [patchSnapshot, active, projectPath, setError]);

  const refresh = useCallback(async (): Promise<void> => {
    setErrorOwner(null);
    setError(null);
    await reload();
  }, [reload, setError]);

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  const cameras = scoped?.cameras ?? EMPTY_CAMERAS;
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

  const searchRootsText = searchRootsByPath[projectPath] ?? "";
  const folderPathText = folderPathByPath[projectPath] ?? "";

  const updateDraft = useCallback(
    (patch: Partial<ImportDraft>) => {
      if (!active) return;
      if (
        "sourcePathsText" in patch ||
        "storageMode" in patch ||
        "cameraId" in patch
      ) {
        dropImportPlan();
      }
      setDraftByPath((prev) => {
        const base = prev[projectPath] ?? defaultImportDraft(defaultTrackId);
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, defaultTrackId, dropImportPlan, projectPath],
  );

  const setSourcePathsText = useCallback(
    (sourcePathsText: string) => updateDraft({ sourcePathsText }),
    [updateDraft],
  );
  const setCameraId = useCallback(
    (cameraId: string) => updateDraft({ cameraId }),
    [updateDraft],
  );
  const setFollowsTrackId = useCallback(
    (followsTrackId: string) => updateDraft({ followsTrackId }),
    [updateDraft],
  );
  const setCameraLabel = useCallback(
    (label: string) => updateDraft({ label }),
    [updateDraft],
  );
  const setStorageMode = useCallback(
    (storageMode: VideoStorageMode) => updateDraft({ storageMode }),
    [updateDraft],
  );
  const setManualOffsetText = useCallback(
    (manualOffsetText: string) => updateDraft({ manualOffsetText }),
    [updateDraft],
  );
  const setLipOffsetText = useCallback(
    (lipOffsetText: string) => updateDraft({ lipOffsetText }),
    [updateDraft],
  );
  const setSearchRootsText = useCallback(
    (value: string) => {
      if (!active) return;
      setSearchRootsByPath((prev) => ({ ...prev, [projectPath]: value }));
    },
    [active, projectPath],
  );
  const setFolderPathText = useCallback(
    (value: string) => {
      if (!active) return;
      setFolderPathByPath((prev) => ({ ...prev, [projectPath]: value }));
      // What was found is of the folder named before.
      setSnapshot((prev) => prev && { ...prev, folderDiscovery: null });
    },
    [active, projectPath],
  );

  const runAction = useCallback(
    async <T>(
      action: (targetPath: string, signal: AbortSignal) => Promise<T>,
      onSuccess: (
        targetPath: string,
        result: T,
        refreshed: Awaited<ReturnType<typeof fetchVideoCameras>> | null,
      ) => void,
      refreshCameras = true,
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      loadFailedRef.current = false;
      setBusyPath(projectPath);
      const targetPath = projectPath;
      try {
        let settledNormally = true;
        const outcome = await runMutation(async () => {
          try {
            const result = await action(targetPath, controller.signal);
            const refreshed = refreshCameras
              ? await fetchVideoCameras(targetPath, controller.signal)
              : null;
            if (
              mountedRef.current &&
              !controller.signal.aborted &&
              projectPathRef.current === targetPath
            ) {
              if (refreshCameras) {
                requestIdRef.current += 1;
                loadControllerRef.current?.abort();
                loadControllerRef.current = null;
                setLoadingPath((cur) => (cur === targetPath ? null : cur));
              }
              onSuccess(targetPath, result, refreshed);
            }
            return result;
          } catch (failure: unknown) {
            if (
              isAbortError(failure) ||
              controller.signal.aborted ||
              projectPathRef.current !== targetPath
            ) {
              settledNormally = false;
              return null;
            }
            throw failure;
          }
        });
        if (
          settledNormally &&
          mountedRef.current &&
          !controller.signal.aborted &&
          projectPathRef.current === targetPath
        ) {
          setErrorOwner(outcome === undefined ? targetPath : null);
        }
      } finally {
        if (mutationControllerRef.current === controller) {
          mutationControllerRef.current = null;
        }
        if (mountedRef.current) {
          setBusyPath((prev) => (prev === targetPath ? null : prev));
        }
      }
    },
    [active, projectPath, runMutation],
  );

  const discoverFolder = useCallback(
    async (folder?: string) => {
      if (!active) return;
      const folderPath = (folder ?? folderPathText).trim();
      if (!folderPath) {
        setErrorOwner(projectPath);
        setError("Enter or choose a folder to scan.");
        return;
      }
      await runAction(
        (targetPath, signal) =>
          discoverVideoCameraFolder({
            projectPath: targetPath,
            folderPath,
            signal,
          }),
        (targetPath, discovery) => {
          patchSnapshot(targetPath, { folderDiscovery: discovery });
        },
        false,
      );
    },
    [patchSnapshot, active, folderPathText, projectPath, runAction, setError],
  );

  const applyDiscoveredCandidate = useCallback(
    (candidate: DiscoveredCameraCandidate) => {
      if (!active) return;
      const cleanPaths = candidate.sourcePaths
        .map((p) => p.trim())
        .filter((p) => p.length > 0);
      const cleanTrack = candidate.suggestedTrackId?.trim() ?? "";
      dropImportPlan();
      setDraftByPath((prev) => {
        const base = prev[projectPath] ?? defaultImportDraft(defaultTrackId);
        return {
          ...prev,
          [projectPath]: {
            ...base,
            sourcePathsText: cleanPaths.join("\n"),
            cameraId: "",
            label: candidate.label.trim(),
            followsTrackId: cleanTrack || base.followsTrackId,
          },
        };
      });
    },
    [active, defaultTrackId, dropImportPlan, projectPath],
  );

  const checkImport = useCallback(async () => {
    const check = checkRef.current;
    await runAction(
      (targetPath, signal) =>
        planVideoImport({
          projectPath: targetPath,
          sourcePaths: splitLines(importDraft.sourcePathsText),
          cameraId: importDraft.cameraId,
          storageMode: importDraft.storageMode,
          signal,
        }),
      (targetPath, response) => {
        // The files changed while they were checked.
        if (check !== checkRef.current) return;
        setImportPlan({
          projectPath: targetPath,
          cameraId: importDraft.cameraId,
          response,
        });
      },
      false,
    );
  }, [importDraft, runAction]);

  /** Lines cameras up by listening to their files. */
  const syncBySound = useCallback(
    async (
      which: Pick<StartVideoSyncOptions, "cameraId" | "mediaId" | "remeasure">,
    ) => {
      await runAction(
        async (targetPath) => {
          try {
            const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
            return soundSyncLine(
              await runVideoSync(
                { projectPath: targetPath, ...which, lipOffsetMs },
                soundSyncLine,
              ),
            );
          } catch (failure) {
            if (failure instanceof JobCancelledError) {
              return "Cancelled. The cameras stay as they were.";
            }
            throw failure;
          }
        },
        (targetPath, lastSync, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, { ...listed(refreshed), lastSync });
        },
      );
    },
    [patchSnapshot, importDraft.lipOffsetText, runAction],
  );

  const importCamera = useCallback(async () => {
    const unsynced: string[] = [];
    const imports = splitLines(importDraft.sourcePathsText);
    await runAction(
      async (targetPath, signal) => {
        const manualOffsetSec = parseManualOffset(importDraft.manualOffsetText);
        const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
        return importVideoCameras({
          projectPath: targetPath,
          sourcePaths: imports,
          ...(importDraft.cameraId
            ? { cameraId: importDraft.cameraId }
            : {
                followsTrackId: importDraft.followsTrackId,
                label: importDraft.label.trim() || null,
              }),
          storageMode: importDraft.storageMode,
          manualOffsetSec,
          lipOffsetMs,
          signal,
        });
      },
      (targetPath, imported, refreshed) => {
        if (imported.media.some((media) => !media.synced)) {
          unsynced.push(imported.camera_id);
        }
        setImportPlan(null);
        setDraftByPath((prev) => ({
          ...prev,
          [targetPath]: {
            ...(prev[targetPath] ?? importDraft),
            // Files can be added while these are imported.
            sourcePathsText: splitLines(
              (prev[targetPath] ?? importDraft).sourcePathsText,
            )
              .filter((path) => !imports.includes(path))
              .join("\n"),
            cameraId: "",
            label: "",
            // It was for this camera; the next one is found by its sound.
            manualOffsetText: "",
          },
        }));
        if (!refreshed) return;
        patchSnapshot(targetPath, {
          ...listed(refreshed),
          lastImport: imported,
          lastSync: null,
        });
      },
    );
    for (const cameraId of unsynced) await syncBySound({ cameraId });
  }, [patchSnapshot, importDraft, runAction, syncBySound]);

  const relinkMedia = useCallback(
    async (cameraId: string, mediaId: string) => {
      await runAction(
        async (targetPath, signal) =>
          relinkVideoCamera({
            projectPath: targetPath,
            cameraId,
            mediaId,
            searchRoots: splitLines(searchRootsText),
            signal,
          }),
        (targetPath, relinked, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            lastRelink: relinked,
          });
        },
      );
    },
    [patchSnapshot, runAction, searchRootsText],
  );

  const removeCamera = useCallback(
    async (cameraId: string, mediaId?: string | null) => {
      await runAction(
        async (targetPath, signal) =>
          removeVideoCamera({
            projectPath: targetPath,
            cameraId,
            mediaId,
            signal,
          }),
        (targetPath, removed, refreshed) => {
          if (!refreshed) return;
          const name = removed.label.trim() || removed.camera_id;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            lastImport: null,
            lastSync: removed.camera_removed
              ? `Removed ${name}. Undo brings it back, and its files stay on disk.`
              : `Removed 1 file from ${name}. Undo brings it back, and it stays on disk.`,
          });
        },
      );
    },
    [patchSnapshot, runAction],
  );

  const syncCameras = useCallback(
    async (cameraId?: string | null, mediaId?: string | null) => {
      if (importDraft.manualOffsetText.trim() === "") {
        await syncBySound({ cameraId, mediaId, remeasure: Boolean(cameraId) });
        return;
      }
      await runAction(
        async (targetPath, signal) => {
          const manualOffsetSec = parseFinite(
            importDraft.manualOffsetText,
            "Manual offset",
          );
          const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
          return syncVideoCameras({
            projectPath: targetPath,
            cameraId: cameraId ?? null,
            mediaId: mediaId ?? null,
            manualOffsetSec,
            lipOffsetMs,
            signal,
          });
        },
        (targetPath, synced, refreshed) => {
          setManualOffsetText("");
          if (!refreshed) return;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            lastSync: `Moved ${synced.results.length} ${plural(synced.results.length, "camera file")} to the offset you typed.`,
          });
        },
      );
    },
    [
      patchSnapshot,
      importDraft.lipOffsetText,
      importDraft.manualOffsetText,
      runAction,
      setManualOffsetText,
      syncBySound,
    ],
  );

  useCameraListRefresh(projectPath, scoped?.cameras ?? null, reload);
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy: active && busyPath === projectPath,
    error: active && errorOwner === projectPath ? error : null,
    cameras,
    importDraft,
    searchRootsText,
    folderPathText,
    folderDiscovery: scoped?.folderDiscovery ?? null,
    lastImport: scoped?.lastImport ?? null,
    lastRelink: scoped?.lastRelink ?? null,
    lastSync: scoped?.lastSync ?? null,
    setSourcePathsText,
    setCameraId,
    setFollowsTrackId,
    setCameraLabel,
    setStorageMode,
    setManualOffsetText,
    setLipOffsetText,
    setSearchRootsText,
    setFolderPathText,
    discoverFolder,
    applyDiscoveredCandidate,
    importPlan:
      importPlan?.projectPath === projectPath &&
      // The camera it was for can be gone.
      importPlan.cameraId === importDraft.cameraId
        ? importPlan.response
        : null,
    checkImport,
    dropImportPlan,
    importCamera,
    relinkMedia,
    removeCamera,
    syncCameras,
    refresh,
    reload,
  };
}
