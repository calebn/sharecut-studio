import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  buildVideoProxies,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
  type VideoCameraResponse,
  type VideoManifestResponse,
  type VideoProxyBuildResponse,
  type VideoStillResponse,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { readLocal, writeLocal } from "../utils/storage";
import {
  ASPECT_RATIOS,
  type AspectRatio,
  type CompositorCameraInput,
  type CompositorFramePlan,
  type CompositorLayoutKind,
  planCompositorFrame,
} from "../video/compositorLayout";
import {
  type FrameSourceTierDecision,
  type MonitorDeviceClass,
  type MonitorInteractionMode,
  selectFrameSourceTier,
} from "../video/frameSourceTiers";
import { audioClockToVideoTargetSec } from "../video/lipSyncCalibration";
import {
  availableTiersFor,
  clampMonitorLipOffsetMs,
  liveTargetVideoSec,
  MAX_MONITOR_LIP_OFFSET_MS,
  MIN_MONITOR_LIP_OFFSET_MS,
  omitRecordKey,
  ownGet,
  parseStoredAspectRatio,
  parseStoredLayout,
  parseStoredLipOffset,
  primaryMediaDimensions,
  primaryQuickFp,
} from "../video/monitorHelpers";
import {
  clampFramingDraft,
  normalizeFocusId,
  resolveSelectedCameraId,
} from "../video/videoReframeMath";
import { useProjectMutation } from "./useProjectMutation";

export { MAX_MONITOR_LIP_OFFSET_MS, MIN_MONITOR_LIP_OFFSET_MS };

const ASPECT_STORAGE_KEY = "sharecut:videoMonitor:aspectRatio";
const LAYOUT_STORAGE_KEY = "sharecut:videoMonitor:layout";
const LIP_OFFSET_STORAGE_PREFIX = "sharecut:videoMonitor:lipOffsetMs:";
const LOAD_FAILED = "Couldn't read the project cameras. Try again.";
const PROXY_BUILD_FAILED = "Couldn't build video proxies. Try again.";
const PROXY_REFRESH_FAILED =
  "Built proxies, but couldn't refresh the camera frames. Try again.";
const CANVAS_SCALE = 40;

type MonitorSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly manifests: Readonly<Record<string, VideoManifestResponse>>;
  readonly stills: Readonly<Record<string, VideoStillResponse>>;
};

type ProxyBuildState = {
  readonly scopeKey: string;
  readonly building: boolean;
  readonly result: VideoProxyBuildResponse | null;
  readonly error: string | null;
};

export type CameraMonitorState = {
  readonly camera: VideoCameraResponse;
  readonly quickFp: string | null;
  readonly manifest: VideoManifestResponse | null;
  readonly still: VideoStillResponse | null;
  readonly tierDecision: FrameSourceTierDecision;
};

export type UseVideoMonitorOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly playheadSec?: number;
  readonly getPlayheadSec?: () => number;
  readonly mode?: MonitorInteractionMode;
  readonly deviceClass?: MonitorDeviceClass;
  readonly isTunnelOrShare?: boolean;
  readonly hostLocal1080pOptIn?: boolean;
  readonly online?: boolean;
  readonly initialCameraId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
};

export type VideoMonitorModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly reloadEpoch: number;
  readonly buildingProxies: boolean;
  readonly lastProxyBuild: VideoProxyBuildResponse | null;
  readonly proxyBuildError: string | null;
  readonly cameras: readonly CameraMonitorState[];
  readonly selectedCameraId: string | null;
  readonly aspectRatio: AspectRatio;
  readonly layout: CompositorLayoutKind;
  readonly framePlan: CompositorFramePlan;
  readonly lipOffsetMs: number;
  readonly targetVideoSec: number;
  readonly setSelectedCameraId: (cameraId: string) => void;
  readonly setAspectRatio: (ratio: AspectRatio) => void;
  readonly setLayout: (layout: CompositorLayoutKind) => void;
  readonly nudgeLipOffset: (deltaMs: number) => void;
  readonly resetLipOffset: () => void;
  readonly captureStill: (quickFp?: string) => Promise<void>;
  readonly buildProxies: (options?: {
    readonly include1080p?: boolean;
  }) => Promise<VideoProxyBuildResponse | null>;
  readonly refresh: () => Promise<void>;
};

function readStoredLipOffset(projectPath: string): number {
  const clean = projectPath.trim();
  if (!clean) return 0;
  return parseStoredLipOffset(
    readLocal(`${LIP_OFFSET_STORAGE_PREFIX}${clean}`),
  );
}

async function loadMonitorSnapshot(
  projectPath: string,
  signal: AbortSignal,
): Promise<MonitorSnapshot> {
  const camResp = await fetchVideoCameras(projectPath, signal);
  if (!camResp.visible || camResp.cameras.length === 0) {
    return {
      projectPath,
      visible: false,
      cameras: [],
      manifests: {},
      stills: {},
    };
  }

  const fps = new Set<string>();
  for (const cam of camResp.cameras) {
    const fp = primaryQuickFp(cam);
    if (fp) fps.add(fp);
  }

  const manifests: Record<string, VideoManifestResponse> = {};
  const results = await Promise.allSettled(
    [...fps].map(async (fp) => ({
      fp,
      manifest: await fetchVideoManifest(projectPath, fp, signal),
    })),
  );
  if (signal.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }
  for (const outcome of results) {
    if (outcome.status === "fulfilled") {
      manifests[outcome.value.fp] = outcome.value.manifest;
    } else if (isAbortError(outcome.reason)) {
      throw outcome.reason;
    }
  }

  return {
    projectPath,
    visible: true,
    cameras: camResp.cameras,
    manifests,
    stills: {},
  };
}

/**
 * Host-only video monitor state: loads project cameras and per-camera
 * manifests when enabled, resolves active frame-source tiers, computes the
 * compositor layout plan, and persists monitor preferences via `storage.ts`.
 */
export function useVideoMonitor(
  options: UseVideoMonitorOptions,
): VideoMonitorModel {
  const {
    enabled,
    projectPath,
    playheadSec = 0,
    getPlayheadSec,
    mode = "paused",
    deviceClass = "desktop",
    isTunnelOrShare = false,
    hostLocal1080pOptIn = false,
    online = true,
    initialCameraId = null,
    onSelectCamera,
  } = options;
  const normalizedInitialCameraId = normalizeFocusId(initialCameraId);

  const [snapshot, setSnapshot] = useState<MonitorSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [reloadEpoch, setReloadEpoch] = useState(0);
  const [proxyBuildState, setProxyBuildState] =
    useState<ProxyBuildState | null>(null);
  const [aspectRatio, setAspectRatioState] = useState<AspectRatio>(() =>
    parseStoredAspectRatio(readLocal(ASPECT_STORAGE_KEY)),
  );
  const [layout, setLayoutState] = useState<CompositorLayoutKind>(() =>
    parseStoredLayout(readLocal(LAYOUT_STORAGE_KEY)),
  );
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [prevInitialCameraByPath, setPrevInitialCameraByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [pendingCameraEcho, setPendingCameraEcho] = useState<{
    readonly projectPath: string;
    readonly expected: string | null;
  } | null>(null);
  const [lipOffsetByPath, setLipOffsetByPath] = useState<
    Readonly<Record<string, number>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-monitor");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const proxyRequestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const stillControllerRef = useRef<AbortController | null>(null);
  const proxyControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  if (active) {
    const hasSeenCamera = Object.hasOwn(prevInitialCameraByPath, projectPath);
    const prevCam = ownGet(prevInitialCameraByPath, projectPath);
    if (!hasSeenCamera || prevCam !== normalizedInitialCameraId) {
      setPrevInitialCameraByPath((prev) => ({
        ...prev,
        [projectPath]: normalizedInitialCameraId,
      }));
      const isOwnCamEcho =
        pendingCameraEcho !== null &&
        pendingCameraEcho.projectPath === projectPath &&
        pendingCameraEcho.expected === normalizedInitialCameraId;
      if (isOwnCamEcho) {
        setPendingCameraEcho(null);
      } else if (hasSeenCamera) {
        if (pendingCameraEcho?.projectPath === projectPath) {
          setPendingCameraEcho(null);
        }
        if (Object.hasOwn(selectedCameraByPath, projectPath)) {
          setSelectedCameraByPath((prev) => omitRecordKey(prev, projectPath));
        }
      }
    }
  }

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      proxyRequestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      stillControllerRef.current?.abort();
      stillControllerRef.current = null;
      proxyControllerRef.current?.abort();
      proxyControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    projectPathRef.current = projectPath;
    stillControllerRef.current?.abort();
    stillControllerRef.current = null;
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

    loadMonitorSnapshot(projectPath, controller.signal)
      .then(
        (loaded) => {
          if (!isCurrent()) return;
          setSnapshot((prev) => ({
            ...loaded,
            stills: prev?.projectPath === projectPath ? prev.stills : {},
          }));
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
    setReloadEpoch((prev) => prev + 1);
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
      const loaded = await loadMonitorSnapshot(targetPath, controller.signal);
      if (!isCurrent()) return;
      setSnapshot((prev) => ({
        ...loaded,
        stills: prev?.projectPath === targetPath ? prev.stills : {},
      }));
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

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));

  const cameraStates = useMemo<readonly CameraMonitorState[]>(() => {
    if (!scoped || !scoped.visible) return [];
    return scoped.cameras.map((camera) => {
      const quickFp = primaryQuickFp(camera);
      const manifest = quickFp ? (scoped.manifests[quickFp] ?? null) : null;
      const still = quickFp ? (scoped.stills[quickFp] ?? null) : null;
      const tierDecision = selectFrameSourceTier({
        mode,
        deviceClass,
        isTunnelOrShare,
        hasCameraMedia: quickFp !== null,
        online,
        hostLocal1080pOptIn,
        availableTiers: availableTiersFor(manifest, quickFp !== null),
      });
      return { camera, quickFp, manifest, still, tierDecision };
    });
  }, [scoped, mode, deviceClass, isTunnelOrShare, online, hostLocal1080pOptIn]);

  const selectedCameraId = useMemo(
    () =>
      resolveSelectedCameraId({
        cameras: scoped?.visible ? scoped.cameras : [],
        manual: ownGet(selectedCameraByPath, projectPath) ?? undefined,
        initialCameraId: normalizedInitialCameraId,
      }),
    [normalizedInitialCameraId, projectPath, scoped, selectedCameraByPath],
  );

  const selectedCameraQuickFp =
    (
      cameraStates.find((c) => c.camera.camera_id === selectedCameraId) ??
      cameraStates[0]
    )?.quickFp ?? "";

  const proxyScopeKey = active
    ? `${projectPath}::${selectedCameraId ?? ""}::${selectedCameraQuickFp}`
    : null;

  useEffect(() => {
    return () => {
      proxyRequestIdRef.current += 1;
      proxyControllerRef.current?.abort();
      proxyControllerRef.current = null;
    };
  }, [proxyScopeKey]);

  const scopedProxyBuild =
    proxyScopeKey !== null && proxyBuildState?.scopeKey === proxyScopeKey
      ? proxyBuildState
      : null;

  const effectiveLayout: CompositorLayoutKind =
    cameraStates.length <= 1 && layout !== "single" && layout !== "wide"
      ? "single"
      : layout;

  const orderedCameras = useMemo(() => {
    if (!selectedCameraId) return cameraStates;
    const activeCam = cameraStates.find(
      (c) => c.camera.camera_id === selectedCameraId,
    );
    if (!activeCam) return cameraStates;
    return [
      activeCam,
      ...cameraStates.filter((c) => c.camera.camera_id !== selectedCameraId),
    ];
  }, [cameraStates, selectedCameraId]);

  const framePlan = useMemo<CompositorFramePlan>(() => {
    const spec = ASPECT_RATIOS[aspectRatio];
    const compositorCameras: CompositorCameraInput[] = orderedCameras.map(
      (entry) => {
        if (entry.tierDecision.tier === "no_camera_slate") {
          return {
            cameraId: entry.camera.camera_id,
            slate: "no_camera",
          };
        }
        if (entry.tierDecision.tier === "offline_slate") {
          return {
            cameraId: entry.camera.camera_id,
            slate: "offline",
          };
        }
        const dims = primaryMediaDimensions(entry.camera);
        const framing = entry.camera.framing_default
          ? clampFramingDraft(entry.camera.framing_default)
          : null;
        return {
          cameraId: entry.camera.camera_id,
          sourceWidth: dims.width,
          sourceHeight: dims.height,
          fit: "cover",
          ...(framing
            ? {
                focalX: framing.cx,
                focalY: framing.cy,
                zoom: framing.zoom,
              }
            : {}),
        };
      },
    );
    return planCompositorFrame({
      layout: effectiveLayout,
      aspectRatio,
      canvasWidth: spec.widthRatio * CANVAS_SCALE,
      canvasHeight: spec.heightRatio * CANVAS_SCALE,
      cameras: compositorCameras,
      gutterPx:
        effectiveLayout === "single" || effectiveLayout === "wide" ? 0 : 8,
    });
  }, [aspectRatio, effectiveLayout, orderedCameras]);

  const lipOffsetMs = useMemo(() => {
    if (!active) return 0;
    const mem = lipOffsetByPath[projectPath];
    if (mem !== undefined) return mem;
    return readStoredLipOffset(projectPath);
  }, [active, lipOffsetByPath, projectPath]);

  const safePlayhead = Number.isFinite(playheadSec)
    ? Math.max(0, playheadSec)
    : 0;
  const targetVideoSec = Math.max(
    0,
    audioClockToVideoTargetSec(safePlayhead, lipOffsetMs),
  );

  const setSelectedCameraId = useCallback(
    (cameraId: string) => {
      if (!active) return;
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
      const expected = normalizeFocusId(cameraId);
      if (onSelectCamera && expected !== normalizedInitialCameraId) {
        setPendingCameraEcho({ projectPath, expected });
      }
      onSelectCamera?.(cameraId);
    },
    [active, normalizedInitialCameraId, onSelectCamera, projectPath],
  );

  const setAspectRatio = useCallback((next: AspectRatio) => {
    setAspectRatioState(next);
    writeLocal(ASPECT_STORAGE_KEY, next);
  }, []);

  const setLayout = useCallback((next: CompositorLayoutKind) => {
    setLayoutState(next);
    writeLocal(LAYOUT_STORAGE_KEY, next);
  }, []);

  const updateLipOffset = useCallback(
    (nextMs: number) => {
      if (!active) return;
      const clamped = clampMonitorLipOffsetMs(nextMs);
      setLipOffsetByPath((prev) => ({ ...prev, [projectPath]: clamped }));
      writeLocal(
        `${LIP_OFFSET_STORAGE_PREFIX}${projectPath.trim()}`,
        String(clamped),
      );
    },
    [active, projectPath],
  );

  const nudgeLipOffset = useCallback(
    (deltaMs: number) => {
      if (!Number.isFinite(deltaMs)) return;
      updateLipOffset(lipOffsetMs + deltaMs);
    },
    [lipOffsetMs, updateLipOffset],
  );

  const resetLipOffset = useCallback(() => {
    updateLipOffset(0);
  }, [updateLipOffset]);

  const captureStill = useCallback(
    async (explicitQuickFp?: string): Promise<void> => {
      if (!active || stillControllerRef.current !== null) return;
      const targetCam =
        cameraStates.find((c) => c.camera.camera_id === selectedCameraId) ??
        cameraStates[0];
      const fp = explicitQuickFp ?? targetCam?.quickFp ?? null;
      if (!fp) return;

      const controller = new AbortController();
      stillControllerRef.current = controller;
      setBusyPath(projectPath);
      const targetPath = projectPath;
      const sec = liveTargetVideoSec(getPlayheadSec, playheadSec, lipOffsetMs);
      try {
        const outcome = await runMutation(async () => {
          const still = await fetchVideoStill(
            targetPath,
            fp,
            sec,
            controller.signal,
          );
          if (
            mountedRef.current &&
            !controller.signal.aborted &&
            projectPathRef.current === targetPath
          ) {
            setSnapshot((prev) =>
              prev && prev.projectPath === targetPath
                ? { ...prev, stills: { ...prev.stills, [fp]: still } }
                : prev,
            );
          }
          return still;
        });
        if (
          mountedRef.current &&
          !controller.signal.aborted &&
          projectPathRef.current === targetPath
        ) {
          setErrorOwner(outcome === undefined ? targetPath : null);
        }
      } finally {
        if (stillControllerRef.current === controller) {
          stillControllerRef.current = null;
        }
        if (mountedRef.current) {
          setBusyPath((prev) => (prev === targetPath ? null : prev));
        }
      }
    },
    [
      active,
      cameraStates,
      getPlayheadSec,
      lipOffsetMs,
      playheadSec,
      projectPath,
      runMutation,
      selectedCameraId,
    ],
  );

  const buildProxies = useCallback(
    async (buildOptions?: {
      readonly include1080p?: boolean;
    }): Promise<VideoProxyBuildResponse | null> => {
      if (
        !active ||
        proxyScopeKey === null ||
        proxyControllerRef.current !== null
      ) {
        return null;
      }
      const targetCam =
        cameraStates.find((c) => c.camera.camera_id === selectedCameraId) ??
        cameraStates[0];
      const fp = targetCam?.quickFp ?? null;
      if (!fp) return null;

      const controller = new AbortController();
      proxyControllerRef.current = controller;
      proxyRequestIdRef.current += 1;
      const requestId = proxyRequestIdRef.current;
      const targetPath = projectPath;
      const targetScope = proxyScopeKey;
      const sec = liveTargetVideoSec(getPlayheadSec, playheadSec, lipOffsetMs);

      if (loadControllerRef.current !== null) {
        requestIdRef.current += 1;
        loadControllerRef.current.abort();
        loadControllerRef.current = null;
        setLoadingPath((cur) => (cur === targetPath ? null : cur));
      }

      const isCurrent = () =>
        mountedRef.current &&
        proxyRequestIdRef.current === requestId &&
        !controller.signal.aborted;

      setProxyBuildState({
        scopeKey: targetScope,
        building: true,
        result: null,
        error: null,
      });
      try {
        const result = await buildVideoProxies(
          targetPath,
          fp,
          {
            playheadSec: sec,
            include1080p: Boolean(buildOptions?.include1080p),
          },
          controller.signal,
        );
        if (!isCurrent()) return null;
        try {
          const refreshed = await fetchVideoManifest(
            targetPath,
            fp,
            controller.signal,
          );
          if (!isCurrent()) return null;
          if (projectPathRef.current === targetPath) {
            setSnapshot((prev) =>
              prev && prev.projectPath === targetPath
                ? {
                    ...prev,
                    manifests: { ...prev.manifests, [fp]: refreshed },
                  }
                : prev,
            );
            setReloadEpoch((prev) => prev + 1);
          }
          setProxyBuildState({
            scopeKey: targetScope,
            building: false,
            result,
            error: null,
          });
        } catch (refreshErr: unknown) {
          if (!isCurrent() || isAbortError(refreshErr)) {
            return null;
          }
          setProxyBuildState({
            scopeKey: targetScope,
            building: false,
            result,
            error: errorMessage(refreshErr, PROXY_REFRESH_FAILED),
          });
        }
        return result;
      } catch (failure: unknown) {
        if (!isCurrent() || isAbortError(failure)) return null;
        setProxyBuildState({
          scopeKey: targetScope,
          building: false,
          result: null,
          error: errorMessage(failure, PROXY_BUILD_FAILED),
        });
        return null;
      } finally {
        if (proxyControllerRef.current === controller) {
          proxyControllerRef.current = null;
        }
        if (mountedRef.current) {
          setProxyBuildState((prev) =>
            prev && prev.scopeKey === targetScope && prev.building
              ? { ...prev, building: false }
              : prev,
          );
        }
      }
    },
    [
      active,
      cameraStates,
      getPlayheadSec,
      lipOffsetMs,
      playheadSec,
      projectPath,
      proxyScopeKey,
      selectedCameraId,
    ],
  );

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy: active && busyPath === projectPath,
    error: active && errorOwner === projectPath ? error : null,
    reloadEpoch,
    buildingProxies: Boolean(scopedProxyBuild?.building),
    lastProxyBuild: scopedProxyBuild?.result ?? null,
    proxyBuildError: scopedProxyBuild?.error ?? null,
    cameras: cameraStates,
    selectedCameraId,
    aspectRatio,
    layout: effectiveLayout,
    framePlan,
    lipOffsetMs,
    targetVideoSec,
    setSelectedCameraId,
    setAspectRatio,
    setLayout,
    nudgeLipOffset,
    resetLipOffset,
    captureStill,
    buildProxies,
    refresh,
  };
}
