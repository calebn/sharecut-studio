import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  discoverVideoCameraFolder,
  fetchVideoCameras,
  importVideoCameras,
  planVideoImport,
  relinkVideoCamera,
  syncVideoCameras,
  type VideoCameraImportResponse,
  type VideoCameraPreflightResponse,
  type VideoCameraRelinkResponse,
  type VideoCameraResponse,
  type VideoCameraSyncResponse,
  type VideoFolderDiscoveryResponse,
  type VideoStorageMode,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { useCameraListRefresh } from "./useCameraListRefresh";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

type IngestSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly lastImport: VideoCameraImportResponse | null;
  readonly lastRelink: VideoCameraRelinkResponse | null;
  readonly lastSync: VideoCameraSyncResponse | null;
  readonly folderDiscovery: VideoFolderDiscoveryResponse | null;
};

export type DiscoveredCameraCandidate = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  readonly suggestedTrackId: string | null;
};

export type ImportDraft = {
  readonly sourcePathsText: string;
  readonly followsTrackId: string;
  readonly label: string;
  readonly storageMode: VideoStorageMode;
  readonly manualOffsetText: string;
  readonly lipOffsetText: string;
};

/** A check of the files the draft names, dropped as soon as the draft changes them. */
type ImportPlan = {
  readonly projectPath: string;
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
  readonly lastSync: VideoCameraSyncResponse | null;
  readonly setSourcePathsText: (value: string) => void;
  readonly setFollowsTrackId: (value: string) => void;
  readonly setCameraLabel: (value: string) => void;
  readonly setStorageMode: (mode: VideoStorageMode) => void;
  readonly setManualOffsetText: (value: string) => void;
  readonly setLipOffsetText: (value: string) => void;
  readonly setSearchRootsText: (value: string) => void;
  readonly setFolderPathText: (value: string) => void;
  readonly discoverFolder: () => Promise<void>;
  readonly applyDiscoveredCandidate: (
    candidate: DiscoveredCameraCandidate,
  ) => void;
  /** What the import would do, once checked. */
  readonly importPlan: VideoCameraPreflightResponse | null;
  readonly checkImport: () => Promise<void>;
  readonly dropImportPlan: () => void;
  readonly importCamera: () => Promise<void>;
  readonly relinkMedia: (cameraId: string, mediaId: string) => Promise<void>;
  readonly syncCameras: (cameraId?: string | null) => Promise<void>;
  readonly refresh: () => Promise<void>;
};

const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];

function defaultImportDraft(defaultTrackId: string): ImportDraft {
  return {
    sourcePathsText: "",
    followsTrackId: defaultTrackId,
    label: "",
    storageMode: "auto",
    manualOffsetText: "",
    lipOffsetText: "0",
  };
}

function mergeSnapshot(
  prev: IngestSnapshot | null,
  targetPath: string,
  patch: Partial<Omit<IngestSnapshot, "projectPath">>,
): IngestSnapshot {
  const same = prev?.projectPath === targetPath;
  return {
    projectPath: targetPath,
    visible: patch.visible ?? (same && prev ? prev.visible : false),
    cameras:
      patch.cameras !== undefined
        ? patch.cameras
        : same && prev
          ? prev.cameras
          : EMPTY_CAMERAS,
    lastImport:
      patch.lastImport !== undefined
        ? patch.lastImport
        : same && prev
          ? prev.lastImport
          : null,
    lastRelink:
      patch.lastRelink !== undefined
        ? patch.lastRelink
        : same && prev
          ? prev.lastRelink
          : null,
    lastSync:
      patch.lastSync !== undefined
        ? patch.lastSync
        : same && prev
          ? prev.lastSync
          : null,
    folderDiscovery:
      patch.folderDiscovery !== undefined
        ? patch.folderDiscovery
        : same && prev
          ? prev.folderDiscovery
          : null,
  };
}

function splitPaths(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

/** One camera file a line. A comma can be part of a file name. */
function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

function parseOptionalFinite(text: string, label: string): number | null {
  const clean = text.trim();
  if (!clean) return null;
  const num = Number(clean);
  if (!Number.isFinite(num)) {
    throw new Error(`${label} must be a finite number.`);
  }
  return num;
}

function parseLipOffset(text: string): number {
  const clean = text.trim();
  if (!clean) return 0;
  const num = Number(clean);
  if (!Number.isFinite(num)) {
    throw new Error("Lip-sync offset must be a finite number.");
  }
  return num;
}

/**
 * Host-only Video Camera Ingest, Relink & Sync hook (`VID-06` Slice 6):
 * manages project cameras, import/relink/sync mutations with single-flight
 * aborts and cross-project isolation, and refreshes cameras after mutations.
 */
export function useVideoIngest(
  options: UseVideoIngestOptions,
): VideoIngestModel {
  const { enabled, projectPath, trackIds = [] } = options;

  const [snapshot, setSnapshot] = useState<IngestSnapshot | null>(null);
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
          setSnapshot((prev) =>
            mergeSnapshot(prev, projectPath, {
              visible: camResp.visible && camResp.cameras.length > 0,
              cameras: camResp.visible ? camResp.cameras : EMPTY_CAMERAS,
            }),
          );
          setErrorOwner(null);
          setError(null);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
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
  }, [active, projectPath, setError]);

  const refresh = useCallback(async (): Promise<void> => {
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
      setSnapshot((prev) =>
        mergeSnapshot(prev, targetPath, {
          visible: camResp.visible && camResp.cameras.length > 0,
          cameras: camResp.visible ? camResp.cameras : EMPTY_CAMERAS,
        }),
      );
      setErrorOwner(null);
      setError(null);
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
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
  }, [active, projectPath, setError]);

  const defaultTrackId = trackIds[0] ?? "";
  const importDraft = useMemo<ImportDraft>(() => {
    const stored = draftByPath[projectPath];
    if (stored) return stored;
    return defaultImportDraft(defaultTrackId);
  }, [defaultTrackId, draftByPath, projectPath]);

  const searchRootsText = searchRootsByPath[projectPath] ?? "";
  const folderPathText = folderPathByPath[projectPath] ?? "";

  const updateDraft = useCallback(
    (patch: Partial<ImportDraft>) => {
      if (!active) return;
      if ("sourcePathsText" in patch || "storageMode" in patch) {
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

  const discoverFolder = useCallback(async () => {
    if (!active) return;
    const folderPath = folderPathText.trim();
    if (!folderPath) {
      setErrorOwner(projectPath);
      setError("Enter a workspace folder to scan.");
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
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { folderDiscovery: discovery }),
        );
      },
      false,
    );
  }, [active, folderPathText, projectPath, runAction, setError]);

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
          storageMode: importDraft.storageMode,
          signal,
        }),
      (targetPath, response) => {
        // The files changed while they were checked.
        if (check !== checkRef.current) return;
        setImportPlan({ projectPath: targetPath, response });
      },
      false,
    );
  }, [importDraft, runAction]);

  const importCamera = useCallback(async () => {
    await runAction(
      async (targetPath, signal) => {
        const sourcePaths = splitLines(importDraft.sourcePathsText);
        const manualOffsetSec = parseOptionalFinite(
          importDraft.manualOffsetText,
          "Manual offset",
        );
        const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
        return importVideoCameras({
          projectPath: targetPath,
          sourcePaths,
          followsTrackId: importDraft.followsTrackId,
          label: importDraft.label.trim() || null,
          storageMode: importDraft.storageMode,
          manualOffsetSec,
          lipOffsetMs,
          signal,
        });
      },
      (targetPath, imported, refreshed) => {
        setImportPlan(null);
        setDraftByPath((prev) => ({
          ...prev,
          [targetPath]: {
            ...(prev[targetPath] ?? importDraft),
            sourcePathsText: "",
            label: "",
          },
        }));
        if (!refreshed) return;
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, {
            visible: refreshed.visible && refreshed.cameras.length > 0,
            cameras: refreshed.visible ? refreshed.cameras : EMPTY_CAMERAS,
            lastImport: imported,
          }),
        );
      },
    );
  }, [importDraft, runAction]);

  const relinkMedia = useCallback(
    async (cameraId: string, mediaId: string) => {
      await runAction(
        async (targetPath, signal) =>
          relinkVideoCamera({
            projectPath: targetPath,
            cameraId,
            mediaId,
            searchRoots: splitPaths(searchRootsText),
            signal,
          }),
        (targetPath, relinked, refreshed) => {
          if (!refreshed) return;
          setSnapshot((prev) =>
            mergeSnapshot(prev, targetPath, {
              visible: refreshed.visible && refreshed.cameras.length > 0,
              cameras: refreshed.visible ? refreshed.cameras : EMPTY_CAMERAS,
              lastRelink: relinked,
            }),
          );
        },
      );
    },
    [runAction, searchRootsText],
  );

  const syncCameras = useCallback(
    async (cameraId?: string | null) => {
      await runAction(
        async (targetPath, signal) => {
          const manualOffsetSec = parseOptionalFinite(
            importDraft.manualOffsetText,
            "Manual offset",
          );
          const lipOffsetMs = parseLipOffset(importDraft.lipOffsetText);
          return syncVideoCameras({
            projectPath: targetPath,
            cameraId: cameraId ?? null,
            manualOffsetSec,
            lipOffsetMs,
            signal,
          });
        },
        (targetPath, synced, refreshed) => {
          if (!refreshed) return;
          setSnapshot((prev) =>
            mergeSnapshot(prev, targetPath, {
              visible: refreshed.visible && refreshed.cameras.length > 0,
              cameras: refreshed.visible ? refreshed.cameras : EMPTY_CAMERAS,
              lastSync: synced,
            }),
          );
        },
      );
    },
    [importDraft.lipOffsetText, importDraft.manualOffsetText, runAction],
  );

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  useCameraListRefresh(projectPath, scoped?.cameras ?? null, refresh);
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy: active && busyPath === projectPath,
    error: active && errorOwner === projectPath ? error : null,
    cameras: scoped?.cameras ?? EMPTY_CAMERAS,
    importDraft,
    searchRootsText,
    folderPathText,
    folderDiscovery: scoped?.folderDiscovery ?? null,
    lastImport: scoped?.lastImport ?? null,
    lastRelink: scoped?.lastRelink ?? null,
    lastSync: scoped?.lastSync ?? null,
    setSourcePathsText,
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
      importPlan?.projectPath === projectPath ? importPlan.response : null,
    checkImport,
    dropImportPlan,
    importCamera,
    relinkMedia,
    syncCameras,
    refresh,
  };
}
