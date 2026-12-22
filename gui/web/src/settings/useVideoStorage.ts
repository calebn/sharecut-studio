import { useCallback, useEffect, useRef, useState } from "react";
import {
  evictVideoStorage,
  fetchActiveVideoQuickFps,
  fetchVideoStorage,
  type VideoCacheEvictionResponse,
  type VideoProxyStorageResponse,
} from "../api";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { errorMessage, isAbortError } from "../utils/apiError";

const LOAD_FAILED = "Couldn't read the video cache status. Try again.";

type StorageSnapshot = {
  status: VideoProxyStorageResponse;
  activeQuickFps: readonly string[];
};

type ScopedSnapshot = {
  projectPath: string;
  status: VideoProxyStorageResponse | null;
  activeQuickFps: readonly string[];
  lastEviction: VideoCacheEvictionResponse | null;
};

async function loadStorageSnapshot(
  projectPath: string,
  signal: AbortSignal,
  keepFullHd: boolean,
): Promise<StorageSnapshot> {
  const status = await fetchVideoStorage(projectPath, signal, keepFullHd);
  if (!status.visible) {
    return { status, activeQuickFps: [] };
  }
  try {
    const activeQuickFps = await fetchActiveVideoQuickFps(projectPath, signal);
    return { status, activeQuickFps };
  } catch (cameraFailure: unknown) {
    if (isAbortError(cameraFailure)) throw cameraFailure;
    return { status, activeQuickFps: [] };
  }
}

export type VideoStorageModel = {
  /** Null until the first status read finishes, or when it failed. */
  status: VideoProxyStorageResponse | null;
  /** Active camera `quick_fp` strings kept pinned during cache cleanup. */
  activeQuickFps: readonly string[];
  /** True while a cache status refresh is running. */
  loading: boolean;
  /** True while a cache cleanup request is running. */
  busy: boolean;
  /** Result from the most recent completed cleanup, if any. */
  lastEviction: VideoCacheEvictionResponse | null;
  error: string | null;
  reclaim: () => Promise<void>;
  refresh: () => Promise<void>;
};

/**
 * Host-only video cache status and cleanup hook. When `enabled` is false it
 * issues zero network requests. `keepFullHd` is whether this browser plays 1080p
 * files; if not, the project's own count as unused. Stale or aborted reads never overwrite newer state.
 */
export function useVideoStorage(
  enabled: boolean,
  projectPath: string,
  keepFullHd = true,
): VideoStorageModel {
  const [snapshot, setSnapshot] = useState<ScopedSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-storage");

  const mountedRef = useRef(true);
  const runningRef = useRef(false);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
    };
  }, []);

  const applyLoadedSnapshot = useCallback(
    (targetPath: string, loaded: StorageSnapshot) => {
      setSnapshot((prev) => ({
        projectPath: targetPath,
        status: loaded.status,
        activeQuickFps: loaded.activeQuickFps,
        lastEviction:
          prev?.projectPath === targetPath ? prev.lastEviction : null,
      }));
      setErrorOwner(null);
      setError(null);
    },
    [setError],
  );

  useEffect(() => {
    projectPathRef.current = projectPath;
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
      !controller.signal.aborted;

    loadStorageSnapshot(projectPath, controller.signal, keepFullHd)
      .then(
        (loaded) => {
          if (!isCurrent()) return;
          applyLoadedSnapshot(projectPath, loaded);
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
  }, [active, applyLoadedSnapshot, keepFullHd, projectPath, setError]);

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
      const loaded = await loadStorageSnapshot(
        targetPath,
        controller.signal,
        keepFullHd,
      );
      if (!isCurrent()) return;
      applyLoadedSnapshot(targetPath, loaded);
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
  }, [active, applyLoadedSnapshot, keepFullHd, projectPath, setError]);

  const reclaim = useCallback(async (): Promise<void> => {
    if (!active || runningRef.current) return;
    runningRef.current = true;
    setBusy(true);
    const targetPath = projectPath;
    try {
      const outcome = await runMutation(async () => {
        const pinned = await fetchActiveVideoQuickFps(targetPath);
        if (mountedRef.current && projectPathRef.current === targetPath) {
          setSnapshot((prev) => ({
            projectPath: targetPath,
            status: prev?.projectPath === targetPath ? prev.status : null,
            activeQuickFps: pinned,
            lastEviction:
              prev?.projectPath === targetPath ? prev.lastEviction : null,
          }));
        }
        const result = await evictVideoStorage({
          projectPath: targetPath,
          targetBytes: 0,
          activeQuickFps: pinned,
          keepFullHd,
        });
        const refreshed = await fetchVideoStorage(
          targetPath,
          undefined,
          keepFullHd,
        );
        if (mountedRef.current && projectPathRef.current === targetPath) {
          requestIdRef.current += 1;
          loadControllerRef.current?.abort();
          loadControllerRef.current = null;
          setLoadingPath((cur) => (cur === targetPath ? null : cur));
          setSnapshot({
            projectPath: targetPath,
            status: refreshed,
            activeQuickFps: pinned,
            lastEviction: result,
          });
        }
        return result;
      });
      if (mountedRef.current && projectPathRef.current === targetPath) {
        setErrorOwner(outcome === undefined ? targetPath : null);
      }
    } finally {
      runningRef.current = false;
      if (mountedRef.current) setBusy(false);
    }
  }, [active, keepFullHd, projectPath, runMutation]);

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;

  return {
    status: scoped?.status ?? null,
    activeQuickFps: scoped?.activeQuickFps ?? [],
    loading: active && loadingPath === projectPath,
    busy,
    lastEviction: scoped?.lastEviction ?? null,
    error: active && errorOwner === projectPath ? error : null,
    reclaim,
    refresh,
  };
}
