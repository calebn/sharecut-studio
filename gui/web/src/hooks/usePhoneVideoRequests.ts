import { useCallback, useEffect, useRef, useState } from "react";
import { fetchVideoCameras, type VideoCameraResponse } from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { useCameraListRefresh } from "./useCameraListRefresh";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't read project cameras. Try again.";
const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];

type PhoneVideoSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
};

/**
 * The host requests of the phone's video controls: reading the project's cameras
 * and one reframe action at a time, with their busy and error states. Answers for
 * a project that is no longer open are dropped. `onRefreshed` must keep its identity.
 */
export function usePhoneVideoRequests(
  active: boolean,
  projectPath: string,
  onRefreshed: (projectPath: string) => void,
) {
  const [snapshot, setSnapshot] = useState<PhoneVideoSnapshot | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [reloadEpoch, setReloadEpoch] = useState(0);

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("phone-video");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);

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
          const visible = camResp.visible && camResp.cameras.length > 0;
          setSnapshot({
            projectPath,
            visible,
            cameras: visible ? camResp.cameras : EMPTY_CAMERAS,
          });
          setSettledKey(projectPath);
          setErrorOwner(null);
          setError(null);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          setSettledKey(projectPath);
          setErrorOwner(projectPath);
          setError(errorMessage(failure, LOAD_FAILED));
        },
      )
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current) {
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

  /** `quiet` leaves what is on screen and any edit under way alone. */
  const load = useCallback(
    async (quiet: boolean): Promise<void> => {
      if (!active) return;
      if (!quiet) setReloadEpoch((prev) => prev + 1);
      loadControllerRef.current?.abort();
      const controller = new AbortController();
      loadControllerRef.current = controller;
      requestIdRef.current += 1;
      const requestId = requestIdRef.current;
      const targetPath = projectPath;
      if (!quiet) setLoadingPath(targetPath);

      const isCurrent = () =>
        mountedRef.current &&
        requestIdRef.current === requestId &&
        !controller.signal.aborted &&
        projectPathRef.current === targetPath;

      try {
        const camResp = await fetchVideoCameras(targetPath, controller.signal);
        if (!isCurrent()) return;
        const visible = camResp.visible && camResp.cameras.length > 0;
        setSnapshot({
          projectPath: targetPath,
          visible,
          cameras: visible ? camResp.cameras : EMPTY_CAMERAS,
        });
        if (!quiet) onRefreshed(targetPath);
        setSettledKey(targetPath);
        setErrorOwner(null);
        setError(null);
      } catch (failure: unknown) {
        if (!isCurrent() || isAbortError(failure)) return;
        setSettledKey(targetPath);
        setErrorOwner(targetPath);
        setError(errorMessage(failure, LOAD_FAILED));
      } finally {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current) {
          setLoadingPath((cur) => (cur === targetPath ? null : cur));
        }
      }
    },
    [active, onRefreshed, projectPath, setError],
  );
  const refresh = useCallback(() => load(false), [load]);
  const reloadQuietly = useCallback(() => load(true), [load]);

  const isActing = useCallback(
    () => mutationControllerRef.current !== null,
    [],
  );

  const showError = useCallback(
    (message: string) => {
      setErrorOwner(projectPath);
      setError(message);
    },
    [projectPath, setError],
  );

  const runAction = useCallback(
    async (
      action: (
        signal: AbortSignal,
        isCurrent: () => boolean,
      ) => Promise<unknown>,
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const targetPath = projectPath;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(targetPath);
      const isCurrentTarget = () =>
        mountedRef.current &&
        !controller.signal.aborted &&
        projectPathRef.current === targetPath;
      try {
        let settledNormally = true;
        const outcome = await runMutation(async () => {
          try {
            return await action(controller.signal, isCurrentTarget);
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
          setBusyPath((cur) => (cur === targetPath ? null : cur));
        }
      }
    },
    [active, projectPath, runMutation],
  );

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  useCameraListRefresh(
    projectPath,
    owned ? snapshot.cameras : null,
    reloadQuietly,
  );
  const cameras = visible
    ? (snapshot?.cameras ?? EMPTY_CAMERAS)
    : EMPTY_CAMERAS;

  return {
    visible,
    cameras,
    loading:
      active && (loadingPath === projectPath || settledKey !== projectPath),
    busy: active && busyPath === projectPath,
    failed: active && errorOwner === projectPath,
    error,
    reloadEpoch,
    isActing,
    showError,
    runAction,
    refresh,
  };
}
