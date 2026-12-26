import { useCallback, useEffect, useRef, useState } from "react";
import { fetchVideoCameras } from "../api";
import { useDawStore } from "../state/dawStore";
import { errorMessage, isAbortError } from "../utils/apiError";
import {
  buildCameraLoadSnapshot,
  type ReframeSnapshot,
} from "../video/videoReframeMath";
import { useCameraListRefresh } from "./useCameraListRefresh";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

export const programNow = () => useDawStore.getState().project?.video ?? null;
/** The Program of `path`, or null when another project is open now. */
export const programOf = (path: string) =>
  useDawStore.getState().projectPath.trim() === path ? programNow() : null;

/** Runs one action at a time; `onSuccess` is skipped once the project changed. */
export type RunReframeAction = <T>(
  action: (targetPath: string, signal: AbortSignal) => Promise<T>,
  onSuccess?: (targetPath: string, result: T) => void,
) => Promise<void>;

/**
 * The host requests of the Reframe panel: reading the project's cameras and the
 * actions it runs, with their busy and error states. Answers for a project that
 * is no longer open are dropped.
 */
export function useReframeRequests(active: boolean, projectPath: string) {
  const [snapshot, setSnapshot] = useState<ReframeSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<{
    readonly projectPath: string;
    readonly message: string;
  } | null>(null);

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-reframe");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);

  const patchSnapshot = useCallback(
    (targetPath: string, patch: Partial<ReframeSnapshot>) =>
      setSnapshot((prev) =>
        prev && prev.projectPath === targetPath ? { ...prev, ...patch } : prev,
      ),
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

  const runCameraLoad = useCallback(
    async (targetPath: string): Promise<void> => {
      loadControllerRef.current?.abort();
      const controller = new AbortController();
      loadControllerRef.current = controller;
      requestIdRef.current += 1;
      const requestId = requestIdRef.current;

      const isCurrent = () =>
        mountedRef.current &&
        requestIdRef.current === requestId &&
        !controller.signal.aborted &&
        projectPathRef.current === targetPath;

      try {
        const camResp = await fetchVideoCameras(targetPath, controller.signal);
        if (!isCurrent()) return;
        setSnapshot((prev) =>
          buildCameraLoadSnapshot(prev, targetPath, camResp),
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
    },
    [setError],
  );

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
    void runCameraLoad(projectPath);
    return () => {
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
    };
  }, [active, projectPath, runCameraLoad]);

  const refresh = useCallback(async (): Promise<void> => {
    if (!active) return;
    setLoadingPath(projectPath);
    await runCameraLoad(projectPath);
  }, [active, projectPath, runCameraLoad]);

  const runAction: RunReframeAction = useCallback(
    async (action, onSuccess) => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(projectPath);
      setSaveError(null);
      const targetPath = projectPath;
      try {
        let settledNormally = true;
        const outcome = await runMutation(async () => {
          try {
            const result = await action(targetPath, controller.signal);
            if (
              mountedRef.current &&
              !controller.signal.aborted &&
              projectPathRef.current === targetPath
            ) {
              onSuccess?.(targetPath, result);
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

  const clearErrors = useCallback(() => {
    setError(null);
    setSaveError(null);
  }, [setError]);

  /** Says that a change was not saved: in the panel, or in a toast once it is closed. */
  const reportSaveError = useCallback((path: string, message: string) => {
    if (mountedRef.current) setSaveError({ projectPath: path, message });
    else if (programOf(path)) {
      useDawStore.getState().announceStatus(message, { tone: "error" });
    }
  }, []);

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  useCameraListRefresh(projectPath, scoped?.cameras ?? null, refresh);
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));

  return {
    snapshot: scoped,
    loading,
    busy: active && busyPath === projectPath,
    error: active
      ? ((errorOwner === projectPath ? error : null) ??
        (saveError?.projectPath === projectPath ? saveError.message : null))
      : null,
    clearErrors,
    reportSaveError,
    patchSnapshot,
    runAction,
    refresh,
  };
}
