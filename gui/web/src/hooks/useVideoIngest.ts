import { useCallback, useEffect, useRef, useState } from "react";
import {
  discoverVideoCameraFolder,
  fetchVideoCameras,
  JobCancelledError,
  planVideoImport,
  removeVideoCamera,
  type StartVideoSyncOptions,
  type SyncVideoCamerasOptions,
  syncVideoCameras,
  type VideoCameraMediaResponse,
  type VideoCameraPreflightResponse,
  type VideoCameraResponse,
  type VideoCamerasSnapshot,
  type VideoFolderDiscoveryResponse,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { cameraName, fileOfCamera } from "../video/cameraNames";
import {
  runCameraImport,
  runFindMissing,
  runVideoImport,
  runVideoRelink,
  runVideoSync,
} from "../video/runVideoFilesJob";
import {
  cameraImportLines,
  camerasImportLine,
  soundSyncLine,
} from "../video/soundSyncLine";
import { cameraListKey, useCameraListRefresh } from "./useCameraListRefresh";
import { useImportDraft } from "./useImportDraft";
import { useProjectMutation } from "./useProjectMutation";
import {
  type FolderCamera,
  parseLipOffset,
  parseManualOffset,
  peopleToImport,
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
  readonly newPerson: boolean;
  /** Whose cameras these are, each imported as its own; empty for the one of the form. */
  readonly people: readonly FolderCamera[];
  /** The files are those of the form. */
  readonly ofForm: boolean;
  readonly response: VideoCameraPreflightResponse;
};

const CANCELLED_UNCHANGED = "Cancelled. The cameras stay as they were.";
const NO_TRACKS: readonly string[] = [];
const NO_RESULT: readonly string[] = [];
const NO_PEOPLE: readonly FolderCamera[] = [];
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

/** The line for a job that was cancelled before it changed anything. Throws what else it failed with. */
function sayCancelled(failure: unknown): string {
  if (failure instanceof JobCancelledError) {
    return CANCELLED_UNCHANGED;
  }
  throw failure;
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
      { refreshCameras = true }: { readonly refreshCameras?: boolean } = {},
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      loadFailedRef.current = false;
      showResult(NO_RESULT);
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
      const { cameraId, newPerson } = importDraft;
      const sourcePaths =
        people?.flatMap((person) => person.sourcePaths) ??
        splitLines(importDraft.sourcePathsText);
      const newPeople = people
        ? people.filter((person) => person.followsTrackId === null)
        : newPerson && !cameraId
          ? [{ sourcePaths }]
          : [];
      await runAction(
        (targetPath, signal) =>
          planVideoImport({
            projectPath: targetPath,
            sourcePaths,
            cameraId: people ? "" : cameraId,
            storageMode: importDraft.storageMode,
            newPeoplePaths: newPeople.flatMap((person) => person.sourcePaths),
            newPersonLabel: people ? "" : importDraft.label,
            signal,
          }),
        (targetPath, response) => {
          // The files changed while they were checked.
          if (check !== checkRef.current) return;
          setImportPlan({
            projectPath: targetPath,
            cameraId,
            newPerson,
            people: peopleToImport(response, sourcePaths, people),
            ofForm: people === undefined,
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
    ) => {
      await runAction(
        async (targetPath) => {
          const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
          return runVideoSync(
            { projectPath: targetPath, ...which, lipOffsetMs },
            soundSyncLine,
          ).then(soundSyncLine, sayCancelled);
        },
        (targetPath, line, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [line],
          });
        },
      );
    },
    [patchSnapshot, importDraft.lipOffsetText, runAction],
  );

  const importPeople = useCallback(
    ({ people: cameras, ofForm }: ImportPlan) =>
      runAction(
        async (targetPath) => {
          const [first, ...more] = cameras;
          // One new person comes in whole or not at all.
          let line =
            more.length === 0 && first?.followsTrackId === null
              ? CANCELLED_UNCHANGED
              : "Cancelled. The cameras that were imported stay in the show.";
          try {
            const done = await runVideoImport(
              {
                projectPath: targetPath,
                cameras,
                storageMode: importDraft.storageMode,
                lipOffsetMs: parseLipOffset(importDraft.lipOffsetText),
              },
              camerasImportLine,
            );
            line = camerasImportLine(done);
            if (ofForm) {
              const left = new Set(done.refused.map(({ label }) => label));
              const sourcePathsText = cameras
                .filter(({ label }) => !left.has(label))
                .flatMap((person) => person.sourcePaths)
                .join("\n");
              clearImported(targetPath, { ...importDraft, sourcePathsText });
            }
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
    [clearImported, dropImportPlan, importDraft, patchSnapshot, runAction],
  );

  const importCamera = useCallback(async () => {
    if (importPlan && importPlan.people.length > 0) {
      return importPeople(importPlan);
    }
    await runAction(
      async (targetPath) => {
        const lines = await runCameraImport(
          {
            projectPath: targetPath,
            sourcePaths: splitLines(importDraft.sourcePathsText),
            ...(importDraft.cameraId
              ? { cameraId: importDraft.cameraId }
              : {
                  followsTrackId: importDraft.followsTrackId,
                  label: importDraft.label,
                }),
            storageMode: importDraft.storageMode,
            // Without one the sound is to tell it.
            manualOffsetSec: importDraft.manualOffsetText.trim()
              ? parseManualOffset(importDraft.manualOffsetText)
              : null,
            lipOffsetMs: parseLipOffset(importDraft.lipOffsetText),
          },
          (done) => cameraImportLines(done).join(" "),
        ).then(
          (done) => {
            clearImported(targetPath, importDraft);
            return cameraImportLines(done);
          },
          (failure: unknown) => [sayCancelled(failure)],
        );
        dropImportPlan();
        return lines;
      },
      (targetPath, result, refreshed) => {
        if (!refreshed) return;
        patchSnapshot(targetPath, { ...listed(refreshed), result });
      },
    );
  }, [
    clearImported,
    dropImportPlan,
    importDraft,
    importPeople,
    importPlan,
    patchSnapshot,
    runAction,
  ]);

  const relinkMedia = useCallback(
    async (cameraId: string, mediaId: string, useChanged = false) => {
      const name = nameOf(cameras, cameraId, mediaId);
      const line = useChanged
        ? `The show uses the changed file ${name} now. Its sync and shots stay. If the picture is off, press Sync.`
        : `Found ${name} again. The show uses it.`;
      await runAction(
        (targetPath) =>
          runVideoRelink(
            {
              projectPath: targetPath,
              cameraId,
              mediaId,
              searchRoots: useChanged ? undefined : splitLines(searchRootsText),
            },
            line,
          ).catch(sayCancelled),
        (targetPath, said, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, { ...listed(refreshed), result: [said] });
        },
      );
    },
    [cameras, patchSnapshot, runAction, searchRootsText],
  );

  const findMissing = useCallback(
    () =>
      runAction(
        (targetPath) =>
          runFindMissing({
            projectPath: targetPath,
            searchRoots: splitLines(searchRootsText),
          }).catch((failure: unknown) => [sayCancelled(failure)]),
        (targetPath, result, refreshed) => {
          if (!refreshed) return;
          patchSnapshot(targetPath, { ...listed(refreshed), result });
        },
      ),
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

  /** Starts one file at a second of its recording. *said* tells what came of it, by its name. */
  const placeFile = useCallback(
    (
      cameraId: string,
      mediaId: string | null,
      place: () => Pick<
        SyncVideoCamerasOptions,
        "manualOffsetSec" | "lipOffsetMs"
      >,
      said: (name: string) => string,
      onPlaced?: () => void,
    ) =>
      runAction(
        async (projectPath, signal) =>
          syncVideoCameras({
            projectPath,
            cameraId,
            mediaId,
            ...place(),
            signal,
          }),
        (targetPath, _synced, refreshed) => {
          onPlaced?.();
          if (!refreshed) return;
          const name = nameOf(refreshed.cameras, cameraId, mediaId);
          patchSnapshot(targetPath, {
            ...listed(refreshed),
            result: [said(name)],
          });
        },
      ),
    [patchSnapshot, runAction],
  );

  const syncCameras = useCallback(
    async (cameraId?: string | null, mediaId?: string | null) => {
      const { manualOffsetText, lipOffsetText } = importDraft;
      // An offset is of one file, so it never moves every camera.
      if (!cameraId || manualOffsetText.trim() === "") {
        await syncBySound({ cameraId, mediaId, remeasure: Boolean(cameraId) });
        return;
      }
      await placeFile(
        cameraId,
        mediaId ?? null,
        () => ({
          manualOffsetSec: parseManualOffset(manualOffsetText),
          lipOffsetMs: parseLipOffset(lipOffsetText),
        }),
        (name) => `Moved ${name} to the offset you typed.`,
        () => setManualOffsetText(""),
      );
    },
    [importDraft, placeFile, setManualOffsetText, syncBySound],
  );

  const acceptPlace = useCallback(
    async (cameraId: string, media: VideoCameraMediaResponse) => {
      const manualOffsetSec = media.start_to_check_sec;
      if (manualOffsetSec == null) return;
      const row = media.sync.find(({ method }) => method === "timecode");
      await placeFile(
        cameraId,
        media.media_id,
        () => ({ manualOffsetSec, lipOffsetMs: row?.lip_offset_ms }),
        (name) =>
          `${name} is where its timecode says now. Check the picture in Monitor, and press Undo if it's off.`,
      );
    },
    [placeFile],
  );

  useCameraListRefresh(projectPath, scoped?.cameras ?? null, reload);
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));

  const shownPlan =
    importPlan?.projectPath === projectPath &&
    // The camera it was for can be gone.
    importPlan.cameraId === importDraft.cameraId &&
    importPlan.newPerson === importDraft.newPerson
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
    importPlanPeople: shownPlan?.people ?? NO_PEOPLE,
    checkImport,
    dropImportPlan,
    importCamera,
    relinkMedia,
    findMissing,
    removeCamera,
    syncCameras,
    acceptPlace,
    refresh,
    reload,
  };
}
