import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVideoCameras,
  type ReframeUpdateResponse,
  setCameraReframe,
  type VideoCameraResponse,
  type WireReframeAspect,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import type {
  PhoneMonitorSize,
  PhoneSheetDetent,
} from "../video/compositorLayout";
import type {
  FrameSourceTierDecision,
  MonitorInteractionMode,
} from "../video/frameSourceTiers";
import {
  type AngleSheetLayoutKind,
  applyCompactReframeAction,
  type CompactReframeAction,
  type CompactReframeButton,
  type CompactReframeRowPlan,
  type CompactReframeState,
  createCompactReframeState,
  type PhoneAngleSheetPlan,
  planCompactReframeRow,
  planPhoneAngleSheet,
  resolvePhoneEditorVideoTier,
} from "../video/phoneEditControls";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't read project cameras. Try again.";
const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);

type PhoneVideoSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly lastReframe: ReframeUpdateResponse | null;
};

export type UsePhoneVideoControlsOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly viewportWidth?: number;
  readonly viewportHeight?: number;
  readonly caretInScript?: boolean;
  readonly mode?: MonitorInteractionMode;
  readonly online?: boolean;
};

export type PhoneVideoControlsModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly activeCamera: VideoCameraResponse | null;
  readonly activeCameraId: string | null;
  readonly activeLayout: AngleSheetLayoutKind;
  readonly monitorSize: PhoneMonitorSize;
  readonly sheetDetent: PhoneSheetDetent;
  readonly angleSheet: PhoneAngleSheetPlan;
  readonly tierDecision: FrameSourceTierDecision;
  readonly reframeState: CompactReframeState;
  readonly reframeRow: CompactReframeRowPlan;
  readonly reframeButtons: readonly CompactReframeButton[];
  readonly lastReframe: ReframeUpdateResponse | null;
  readonly setMonitorSize: (size: PhoneMonitorSize) => void;
  readonly setSheetDetent: (detent: PhoneSheetDetent) => void;
  readonly selectCamera: (cameraId: string) => void;
  readonly selectLayout: (layout: AngleSheetLayoutKind) => void;
  readonly stepReframe: (action: CompactReframeAction) => Promise<void>;
  readonly refresh: () => Promise<void>;
};

const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];
const INITIAL_REFRAME = createCompactReframeState();

function asWireAspect(aspect: string): WireReframeAspect {
  return WIRE_ASPECTS.has(aspect) ? (aspect as WireReframeAspect) : "16:9";
}

function cameraHasSyncedMedia(cam: VideoCameraResponse): boolean {
  return cam.media.some((m) => m.synced);
}

/**
 * Host-only Phone Edit Video Controls hook (`VID-12` Slice 1):
 * manages clamped phone monitor/sheet sizing, 360p mobile frame-source tier
 * selection, angle-sheet selection, and touch-twin compact camera reframe
 * actions with single-flight aborts and cross-project isolation.
 */
export function usePhoneVideoControls(
  options: UsePhoneVideoControlsOptions,
): PhoneVideoControlsModel {
  const {
    enabled,
    projectPath,
    viewportWidth = 390,
    viewportHeight = 844,
    caretInScript = false,
    mode = "playing",
    online = true,
  } = options;

  const [snapshot, setSnapshot] = useState<PhoneVideoSnapshot | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);

  const [monitorSizeByPath, setMonitorSizeByPath] = useState<
    Readonly<Record<string, PhoneMonitorSize>>
  >({});
  const [detentByPath, setDetentByPath] = useState<
    Readonly<Record<string, PhoneSheetDetent>>
  >({});
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [selectedLayoutByPath, setSelectedLayoutByPath] = useState<
    Readonly<Record<string, AngleSheetLayoutKind>>
  >({});
  const [reframeByPath, setReframeByPath] = useState<
    Readonly<Record<string, CompactReframeState>>
  >({});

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
          const visible = camResp.visible && camResp.cameras.length > 0;
          setSnapshot((prev) => ({
            projectPath,
            visible,
            cameras: visible ? camResp.cameras : EMPTY_CAMERAS,
            lastReframe:
              prev?.projectPath === projectPath ? prev.lastReframe : null,
          }));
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
      const visible = camResp.visible && camResp.cameras.length > 0;
      setSnapshot((prev) => ({
        projectPath: targetPath,
        visible,
        cameras: visible ? camResp.cameras : EMPTY_CAMERAS,
        lastReframe: prev?.projectPath === targetPath ? prev.lastReframe : null,
      }));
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
  }, [active, projectPath, setError]);

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const cameras = visible
    ? (snapshot?.cameras ?? EMPTY_CAMERAS)
    : EMPTY_CAMERAS;

  const monitorSize: PhoneMonitorSize = active
    ? (monitorSizeByPath[projectPath] ?? "mini")
    : "mini";
  const sheetDetent: PhoneSheetDetent = active
    ? (detentByPath[projectPath] ?? "half")
    : "half";
  const activeLayout: AngleSheetLayoutKind = active
    ? (selectedLayoutByPath[projectPath] ?? "wide")
    : "wide";
  const reframeState: CompactReframeState = active
    ? (reframeByPath[projectPath] ?? INITIAL_REFRAME)
    : INITIAL_REFRAME;

  const activeCamera = useMemo(() => {
    if (cameras.length === 0) return null;
    const picked = selectedCameraByPath[projectPath];
    return (
      cameras.find((cam) => cam.camera_id === picked) ?? cameras[0] ?? null
    );
  }, [cameras, projectPath, selectedCameraByPath]);
  const activeCameraId = activeCamera?.camera_id ?? null;

  const angleSheet = useMemo(
    () =>
      planPhoneAngleSheet({
        requestedMonitorSize: monitorSize,
        hasVideo: visible,
        viewportWidth,
        viewportHeight,
        sheetDetent,
        caretInScript,
        cameras: cameras.map((cam) => ({
          cameraId: cam.camera_id,
          label: cam.label.trim() || cam.camera_id,
          hasFaceThumbnail: false,
          synced: cameraHasSyncedMedia(cam),
          active: cam.camera_id === activeCameraId,
        })),
        includeLayoutTiles: true,
      }),
    [
      activeCameraId,
      cameras,
      caretInScript,
      monitorSize,
      sheetDetent,
      viewportHeight,
      viewportWidth,
      visible,
    ],
  );

  const tierDecision = useMemo(
    () =>
      resolvePhoneEditorVideoTier({
        mode,
        hasCameraMedia: (activeCamera?.media.length ?? 0) > 0,
        online,
        availableTiers: {
          proxy360p: (activeCamera?.media.length ?? 0) > 0,
          proxy540p: true,
          proxy1080pLocal: true,
          fullResStill: (activeCamera?.media.length ?? 0) > 0,
          spriteScrub: (activeCamera?.media.length ?? 0) > 0,
        },
      }),
    [activeCamera, mode, online],
  );

  const reframeRow = useMemo(
    () =>
      planCompactReframeRow({
        state: reframeState,
        hasVideo: visible,
        viewportWidth,
      }),
    [reframeState, viewportWidth, visible],
  );

  const reframeButtons = useMemo(
    () =>
      reframeRow.buttons.filter(
        (btn) => btn.kind !== "aspect" || WIRE_ASPECTS.has(btn.label),
      ),
    [reframeRow.buttons],
  );

  const setMonitorSize = useCallback(
    (size: PhoneMonitorSize) => {
      if (!active) return;
      setMonitorSizeByPath((prev) => ({ ...prev, [projectPath]: size }));
    },
    [active, projectPath],
  );

  const setSheetDetent = useCallback(
    (detent: PhoneSheetDetent) => {
      if (!active) return;
      setDetentByPath((prev) => ({ ...prev, [projectPath]: detent }));
    },
    [active, projectPath],
  );

  const selectCamera = useCallback(
    (cameraId: string) => {
      if (!active) return;
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
    },
    [active, projectPath],
  );

  const selectLayout = useCallback(
    (layout: AngleSheetLayoutKind) => {
      if (!active) return;
      setSelectedLayoutByPath((prev) => ({ ...prev, [projectPath]: layout }));
    },
    [active, projectPath],
  );

  const stepReframe = useCallback(
    async (action: CompactReframeAction): Promise<void> => {
      if (
        !active ||
        !activeCameraId ||
        mutationControllerRef.current !== null
      ) {
        return;
      }
      if (
        action.type === "set_aspect" &&
        !WIRE_ASPECTS.has(action.aspectRatio)
      ) {
        setErrorOwner(projectPath);
        setError("Camera reframe supports 16:9, 9:16, or 1:1 aspects.");
        return;
      }

      const nextState = applyCompactReframeAction(reframeState, action);
      const wireAspect = asWireAspect(nextState.aspectRatio);
      const targetPath = projectPath;
      const targetCameraId = activeCameraId;
      setReframeByPath((prev) => ({ ...prev, [targetPath]: nextState }));

      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(targetPath);
      try {
        let settledNormally = true;
        const outcome = await runMutation(async () => {
          try {
            const resp = await setCameraReframe({
              projectPath: targetPath,
              cameraId: targetCameraId,
              framing:
                action.type === "reset"
                  ? null
                  : {
                      aspect: wireAspect,
                      cx: nextState.focalX,
                      cy: nextState.focalY,
                      zoom: nextState.zoom,
                    },
              signal: controller.signal,
            });
            if (
              mountedRef.current &&
              !controller.signal.aborted &&
              projectPathRef.current === targetPath
            ) {
              setSnapshot((prev) => ({
                projectPath: targetPath,
                visible: prev?.projectPath === targetPath ? prev.visible : true,
                cameras:
                  prev?.projectPath === targetPath
                    ? prev.cameras
                    : EMPTY_CAMERAS,
                lastReframe: resp,
              }));
            }
            return resp;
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
    [active, activeCameraId, projectPath, reframeState, runMutation, setError],
  );

  const busy = active && busyPath === projectPath;
  const loading =
    active && (loadingPath === projectPath || settledKey !== projectPath);
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    cameras,
    activeCamera,
    activeCameraId,
    activeLayout,
    monitorSize,
    sheetDetent,
    angleSheet,
    tierDecision,
    reframeState,
    reframeRow,
    reframeButtons,
    lastReframe: visible ? (snapshot?.lastReframe ?? null) : null,
    setMonitorSize,
    setSheetDetent,
    selectCamera,
    selectLayout,
    stepReframe,
    refresh,
  };
}
