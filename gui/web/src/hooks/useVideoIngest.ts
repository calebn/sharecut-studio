import { useCallback, useEffect, useRef, useState } from "react";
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
  type VideoCameraPreflightResponse,
  type VideoCameraResponse,
  type VideoCamerasSnapshot,
  type VideoFolderDiscoveryResponse,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { plural } from "../utils/format";
import { cameraName, fileOfCamera } from "../video/cameraNames";
import { runVideoImport, runVideoSync } from "../video/runVideoFilesJob";
import { camerasImportLine, soundSyncLine } from "../video/soundSyncLine";
import { cameraListKey, useCameraListRefresh } from "./useCameraListRefresh";
import { useImportDraft } from "./useImportDraft";
import { useProjectMutation } from "./useProjectMutation";
import {
  type FolderCamera,
  parseLipOffset,
  parseManualOffset,
  splitLines,
  type UseVideoIngestOptions,
  type VideoIngestModel,
} from "./videoIngestModel";

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

type IngestSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly result: readonly string[];
  readonly folderDiscovery: VideoFolderDiscoveryResponse | null;
};

/** A check of the files the draft names, dropped as soon as the draft changes them. */
type ImportPlan = {
  readonly projectPath: string;
  readonly cameraId: string;
  /** Set for the cameras of several people, each imported as its own. */
  readonly people?: readonly FolderCamera[];
  readonly response: VideoCameraPreflightResponse;
};

const NO_TRACKS: readonly string[] = [];
const NO_RESULT: readonly string[] = [];
const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];
const EMPTY_SNAPSHOT: Omit<IngestSnapshot, "projectPath"> = {
  visible: false,
  cameras: EMPTY_CAMERAS,
  result: NO_RESULT,
  folderDiscovery: null,
};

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
  answer: VideoCamerasSnapshot,
): Pick<IngestSnapshot, "visible" | "cameras"> {
  return {
    visible: answer.visible && answer.cameras.length > 0,
    cameras: answer.visible ? answer.cameras : EMPTY_CAMERAS,
  };
}

/** What to call the camera, or its file *mediaId*, in a line about it. */
function nameOf(
  cameras: readonly VideoCameraResponse[],
  cameraId: string,
  mediaId?: string | null,
): string {
  const camera = cameras.find((row) => row.camera_id === cameraId);
  const media = camera?.media.find((row) => row.media_id === mediaId);
  if (!camera) return "the camera";
  return media
    ? fileOfCamera(camera, media, cameras)
    : cameraName(camera, cameras);
}

/**
 * Host-only Video Camera Ingest, Find & Sync hook (`VID-06` Slice 6):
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
  /** The cameras as a read brings them, without an action of this panel that says what it did. */
  const showCameras = useCallback(
    (path: string, answer: VideoCamerasSnapshot) => {
      const acting = mutationControllerRef.current !== null;
      setSnapshot((prev) => {
        const next = mergeSnapshot(prev, path, listed(answer));
        // Another edit, or an undo, can make what the last action said untrue.
        return acting ||
          cameraListKey(next.cameras) === cameraListKey(prev?.cameras ?? [])
          ? next
          : { ...next, result: NO_RESULT };
      });
    },
    [],
  );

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
          showCameras(projectPath, camResp);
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
  }, [active, projectPath, setError, showCameras]);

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
      showCameras(targetPath, camResp);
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
  }, [active, projectPath, setError, showCameras]);

  /** Lines of an action before this one would stand beside what comes of this one. */
  const showResult = useCallback(
    (result: readonly string[]) =>
      setSnapshot((prev) => prev && { ...prev, result }),
    [],
  );
  const dropResult = useCallback(() => {
    showResult(NO_RESULT);
    loadFailedRef.current = false;
    setErrorOwner(null);
    setError(null);
  }, [setError, showResult]);

  const refresh = useCallback(async (): Promise<void> => {
    dropResult();
    await reload();
  }, [dropResult, reload]);

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  const cameras = scoped?.cameras ?? EMPTY_CAMERAS;
  const {
    importDraft,
    applyDiscoveredCandidate,
    clearImported,
    setManualOffsetText,
    ...draftSetters
  } = useImportDraft({
    active,
    projectPath,
    trackIds,
    cameras,
    onFilesChange: dropImportPlan,
  });

  const searchRootsText = searchRootsByPath[projectPath] ?? "";
  const folderPathText = folderPathByPath[projectPath] ?? "";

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
      dropImportPlan();
    },
    [active, dropImportPlan, projectPath],
  );

  const runAction = useCallback(
    async <T>(
      action: (targetPath: string, signal: AbortSignal) => Promise<T>,
      onSuccess: (
        targetPath: string,
        result: T,
        refreshed: VideoCamerasSnapshot | null,
      ) => void,
      {
        refreshCameras = true,
        before = NO_RESULT,
      }: {
        readonly refreshCameras?: boolean;
        /** What this goes on from, which stays on screen. */
        readonly before?: readonly string[];
      } = {},
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      loadFailedRef.current = false;
      showResult(before);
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
    [active, projectPath, runMutation, showResult],
  );

  const discoverFolder = useCallback(
    async (folder?: string) => {
      if (!active) return;
      const folderPath = (folder ?? folderPathText).trim();
      if (!folderPath) {
        showResult(NO_RESULT);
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
        { refreshCameras: false },
      );
    },
    [
      patchSnapshot,
      active,
      folderPathText,
      projectPath,
      runAction,
      setError,
      showResult,
    ],
  );

  const checkImport = useCallback(
    async (people?: readonly FolderCamera[]) => {
      const check = checkRef.current;
      await runAction(
        (targetPath, signal) =>
          planVideoImport({
            projectPath: targetPath,
            sourcePaths:
              people?.flatMap((person) => person.sourcePaths) ??
              splitLines(importDraft.sourcePathsText),
            cameraId: people ? "" : importDraft.cameraId,
            storageMode: importDraft.storageMode,
            signal,
          }),
        (targetPath, response) => {
          // The files changed while they were checked.
          if (check !== checkRef.current) return;
          setImportPlan({
            projectPath: targetPath,
            cameraId: importDraft.cameraId,
            people,
            response,
          });
        },
        { refreshCameras: false },
      );
    },
    [importDraft, runAction],
  );

  /** Lines cameras up by listening to their files. */
  const syncBySound = useCallback(
    async (
      which: Pick<StartVideoSyncOptions, "cameraId" | "mediaId" | "remeasure">,
      before: readonly string[] = NO_RESULT,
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
        (targetPath, line, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [...before, line],
          });
        },
        { before },
      );
    },
    [patchSnapshot, importDraft.lipOffsetText, runAction],
  );

  const importPeople = useCallback(
    (cameras: readonly FolderCamera[]) =>
      runAction(
        async (targetPath) => {
          let line =
            "Cancelled. The cameras that were imported stay in the show.";
          try {
            line = camerasImportLine(
              await runVideoImport(
                {
                  projectPath: targetPath,
                  cameras,
                  storageMode: importDraft.storageMode,
                  lipOffsetMs: parseLipOffset(importDraft.lipOffsetText),
                },
                camerasImportLine,
              ),
            );
          } catch (failure) {
            if (!(failure instanceof JobCancelledError)) throw failure;
          }
          dropImportPlan();
          return line;
        },
        (targetPath, line, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, { ...listed(refreshed), result: [line] });
        },
      ),
    [
      dropImportPlan,
      importDraft.lipOffsetText,
      importDraft.storageMode,
      patchSnapshot,
      runAction,
    ],
  );

  const importCamera = useCallback(async () => {
    if (importPlan?.people) return importPeople(importPlan.people);
    const unsynced: { cameraId: string; before: readonly string[] }[] = [];
    const imports = splitLines(importDraft.sourcePathsText);
    await runAction(
      async (targetPath, signal) => {
        // Without one the sound is to tell it.
        const manualOffsetSec = importDraft.manualOffsetText.trim()
          ? parseManualOffset(importDraft.manualOffsetText)
          : null;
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
        const files = imported.media.length;
        const result = [
          `Imported ${files} ${plural(files, "file")} for ${nameOf(refreshed?.cameras ?? [], imported.camera_id)}.`,
        ];
        if (imported.media.some((media) => !media.synced)) {
          unsynced.push({ cameraId: imported.camera_id, before: result });
        }
        setImportPlan(null);
        clearImported(targetPath, imports);
        if (!refreshed) return;
        patchSnapshot(targetPath, { ...listed(refreshed), result });
      },
    );
    for (const { cameraId, before } of unsynced) {
      await syncBySound({ cameraId }, before);
    }
  }, [
    clearImported,
    importDraft,
    importPeople,
    importPlan,
    patchSnapshot,
    runAction,
    syncBySound,
  ]);

  const relinkMedia = useCallback(
    async (cameraId: string, mediaId: string, useChanged = false) => {
      await runAction(
        async (targetPath, signal) =>
          relinkVideoCamera({
            projectPath: targetPath,
            cameraId,
            mediaId,
            searchRoots: useChanged ? undefined : splitLines(searchRootsText),
            signal,
          }),
        (targetPath, _relinked, refreshed) => {
          if (!refreshed) return;
          const name = nameOf(refreshed.cameras, cameraId, mediaId);
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [
              useChanged
                ? `The show uses the changed file ${name} now. Its sync and shots stay. If the picture is off, press Sync.`
                : `Found ${name} again. The show uses it.`,
            ],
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
          const name = nameOf(cameras, cameraId);
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [
              removed.camera_removed
                ? `Removed ${name}. Undo brings it back, and its files stay on disk.`
                : `Removed 1 file from ${name}. Undo brings it back, and it stays on disk.`,
            ],
          });
        },
      );
    },
    [cameras, patchSnapshot, runAction],
  );

  const syncCameras = useCallback(
    async (cameraId?: string | null, mediaId?: string | null) => {
      // An offset is of one file, so it never moves every camera.
      if (!cameraId || importDraft.manualOffsetText.trim() === "") {
        await syncBySound({ cameraId, mediaId, remeasure: Boolean(cameraId) });
        return;
      }
      await runAction(
        async (targetPath, signal) => {
          const manualOffsetSec = parseManualOffset(
            importDraft.manualOffsetText,
          );
          const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
          return syncVideoCameras({
            projectPath: targetPath,
            cameraId,
            mediaId: mediaId ?? null,
            manualOffsetSec,
            lipOffsetMs,
            signal,
          });
        },
        (targetPath, _synced, refreshed) => {
          setManualOffsetText("");
          if (!refreshed) return;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [
              `Moved ${nameOf(refreshed.cameras, cameraId, mediaId)} to the offset you typed.`,
            ],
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

  const shownPlan =
    importPlan?.projectPath === projectPath &&
    // The camera it was for can be gone.
    importPlan.cameraId === importDraft.cameraId
      ? importPlan
      : null;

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
    result: scoped?.result ?? NO_RESULT,
    dropResult,
    ...draftSetters,
    setManualOffsetText,
    setSearchRootsText,
    setFolderPathText,
    discoverFolder,
    applyDiscoveredCandidate,
    importPlan: shownPlan?.response ?? null,
    importPlanPeople: shownPlan?.people?.length ?? 0,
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
