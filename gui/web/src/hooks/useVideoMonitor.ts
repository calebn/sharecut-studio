import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
  type VideoCameraPrepareResponse,
  type VideoCameraResponse,
  type VideoManifestResponse,
  type VideoStillResponse,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { errorMessage, isAbortError } from "../utils/apiError";
import { readLocal, writeLocal } from "../utils/storage";
import { type CameraTimeline, fileSecOf } from "../video/cameraTimeline";
import type {
  AspectRatio,
  CompositorFramePlan,
} from "../video/compositorLayout";
import {
  type FrameSourceTierDecision,
  type MonitorDeviceClass,
  type MonitorInteractionMode,
  selectFrameSourceTier,
} from "../video/frameSourceTiers";
import {
  type CropOf,
  camerasOutOfSight,
  leadShotCrop,
  planMonitorFrame,
} from "../video/monitorFrame";
import {
  availableTiersFor,
  clampMonitorLipOffsetMs,
  layoutForCameras,
  liveTargetVideoSec,
  MAX_MONITOR_LIP_OFFSET_MS,
  MIN_MONITOR_LIP_OFFSET_MS,
  type MonitorLayout,
  needsNewManifest,
  omitRecordKey,
  ownGet,
  parseStoredAspectRatio,
  parseStoredLayout,
  parseStoredLipOffset,
  primaryQuickFp,
} from "../video/monitorHelpers";
import { slotFileTime } from "../video/monitorSlotMedia";
import { gridOf, gridSize, isGrid } from "../video/programGrids";
import { mostCamerasShown } from "../video/shownPicture";
import { programShown } from "../video/videoProgramViewModel";
import {
  normalizeFocusId,
  resolveSelectedCameraId,
  savedCameraFraming,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { usePausedStills } from "./usePausedStills";
import { useProjectMutation } from "./useProjectMutation";
import { useVideoPrepare, type VideoPrepareModel } from "./useVideoPrepare";

export { MAX_MONITOR_LIP_OFFSET_MS, MIN_MONITOR_LIP_OFFSET_MS };

const ASPECT_STORAGE_KEY = "sharecut:videoMonitor:aspectRatio";
const LAYOUT_STORAGE_KEY = "sharecut:videoMonitor:layout";
const LIP_OFFSET_STORAGE_PREFIX = "sharecut:videoMonitor:lipOffsetMs:";
const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

type MonitorSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly manifests: Readonly<Record<string, VideoManifestResponse>>;
  readonly stills: Readonly<Record<string, VideoStillResponse>>;
};

export type CameraMonitorState = {
  readonly camera: VideoCameraResponse;
  readonly quickFp: string | null;
  readonly manifest: VideoManifestResponse | null;
  readonly still: VideoStillResponse | null;
  readonly tierDecision: FrameSourceTierDecision;
  readonly timeline?: CameraTimeline | null;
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
  /** Open on `initialCameraId` alone where the monitor would play the show. */
  readonly startOnCamera?: boolean;
  readonly onSelectCamera?: (cameraId: string) => void;
};

export type VideoMonitorModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly reloadEpoch: number;
  readonly prepare: VideoPrepareModel;
  readonly cameras: readonly CameraMonitorState[];
  /** The lead camera on screen, or the picked one where the show has no picture. */
  readonly selectedCameraId: string | null;
  readonly aspectRatio: AspectRatio;
  readonly layout: MonitorLayout;
  readonly offersProgram: boolean;
  readonly framePlan: CompositorFramePlan;
  readonly cropOf: CropOf;
  /** The shot on screen, where it has a crop of its own for its lead camera. */
  readonly leadCropShotId: string | null;
  /** Cameras to load out of sight, so that the next cut shows them at once. */
  readonly hiddenCameraIds: readonly string[];
  readonly lipOffsetMs: number;
  /** The show second the picture is at now: the playhead plus the lip offset. */
  readonly readTargetSec: () => number;
  readonly setSelectedCameraId: (cameraId: string) => void;
  readonly setAspectRatio: (ratio: AspectRatio) => void;
  readonly setLayout: (layout: MonitorLayout) => void;
  readonly nudgeLipOffset: (deltaMs: number) => void;
  readonly resetLipOffset: () => void;
  readonly captureStill: () => Promise<void>;
  readonly refresh: () => Promise<void>;
};

/** What a monitor draws: the cameras on screen and those loaded out of sight. */
export type MonitorFrame = Pick<
  VideoMonitorModel,
  "cameras" | "framePlan" | "hiddenCameraIds" | "cropOf"
>;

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
    for (const media of cam.media) {
      const fp = media.quick_fp?.trim();
      if (fp) fps.add(fp);
    }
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
    startOnCamera = false,
    onSelectCamera,
  } = options;
  const normalizedInitialCameraId = normalizeFocusId(initialCameraId);

  const [snapshot, setSnapshot] = useState<MonitorSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [reloadEpoch, setReloadEpoch] = useState(0);
  const [aspectRatio, setAspectRatioState] = useState<AspectRatio>(() =>
    parseStoredAspectRatio(readLocal(ASPECT_STORAGE_KEY)),
  );
  const [chosenLayout, setChosenLayout] = useState<MonitorLayout>(
    () => parseStoredLayout(readLocal(LAYOUT_STORAGE_KEY)) ?? "program",
  );
  /** The project where one camera stands in for the show until the next layout press. */
  const [cameraViewPath, setCameraViewPath] = useState<string | null>(
    startOnCamera ? projectPath : null,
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
  const loadControllerRef = useRef<AbortController | null>(null);
  const stillControllerRef = useRef<AbortController | null>(null);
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
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      stillControllerRef.current?.abort();
      stillControllerRef.current = null;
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

  const {
    timelines,
    picture,
    error: timelineError,
  } = useCameraTimelines(Boolean(scoped?.visible), projectPath, reloadEpoch);
  const lipOffsetMs = useMemo(() => {
    if (!active) return 0;
    const mem = lipOffsetByPath[projectPath];
    if (mem !== undefined) return mem;
    return readStoredLipOffset(projectPath);
  }, [active, lipOffsetByPath, projectPath]);
  const readTargetSec = useCallback(
    () => liveTargetVideoSec(getPlayheadSec, playheadSec, lipOffsetMs),
    [getPlayheadSec, lipOffsetMs, playheadSec],
  );
  const shownFiles = useShownFiles(timelines, readTargetSec);
  const program = useDaw((s) => s.project?.video);
  const offersProgram = programShown(program);
  const playsShow =
    offersProgram &&
    chosenLayout === "program" &&
    cameraViewPath !== projectPath;
  const shownPicture = useShownPicture(
    playsShow ? program : null,
    picture,
    readTargetSec,
  );
  const cameraLayout = layoutForCameras(
    chosenLayout === "program" ? "single" : chosenLayout,
    scoped?.visible ? scoped.cameras.length : 0,
  );
  const cameraTiles = isGrid(cameraLayout) ? gridSize(cameraLayout) : 1;
  // The same through the show, so that a cut never changes a camera's file.
  const tiles = playsShow ? mostCamerasShown(picture) : cameraTiles;
  const cameraStates = useMemo<readonly CameraMonitorState[]>(() => {
    if (!scoped || !scoped.visible) return [];
    return scoped.cameras.map((camera) => {
      const quickFp = shownFiles[camera.camera_id] ?? primaryQuickFp(camera);
      const manifest = quickFp ? (scoped.manifests[quickFp] ?? null) : null;
      const still = quickFp ? (scoped.stills[quickFp] ?? null) : null;
      const tierDecision = selectFrameSourceTier({
        mode,
        deviceClass,
        isTunnelOrShare,
        hasCameraMedia: quickFp !== null,
        online,
        hostLocal1080pOptIn,
        tiles,
        availableTiers: availableTiersFor(manifest, quickFp !== null),
      });
      return {
        camera,
        quickFp,
        manifest,
        still,
        tierDecision,
        timeline: timelines && timelines[camera.camera_id],
      };
    });
  }, [
    scoped,
    mode,
    deviceClass,
    isTunnelOrShare,
    online,
    hostLocal1080pOptIn,
    tiles,
    shownFiles,
    timelines,
  ]);

  const pickedCameraId = useMemo(
    () =>
      resolveSelectedCameraId({
        cameras: scoped?.visible ? scoped.cameras : [],
        manual: ownGet(selectedCameraByPath, projectPath) ?? undefined,
        initialCameraId: normalizedInitialCameraId,
      }),
    [normalizedInitialCameraId, projectPath, scoped, selectedCameraByPath],
  );

  const quickFpKey = scoped?.visible
    ? scoped.cameras.map(primaryQuickFp).filter(Boolean).join("\n")
    : "";
  const manifests = scoped?.manifests;
  const onPreviewsBuilt = useCallback(
    async (row: VideoCameraPrepareResponse, signal: AbortSignal) => {
      const fp = row.quick_fp;
      const loaded = manifests?.[fp] ?? null;
      const targetSec = fileSecOf(timelines, fp, readTargetSec());
      if (!needsNewManifest(loaded, row, targetSec, hostLocal1080pOptIn)) {
        return;
      }
      const manifest = await fetchVideoManifest(projectPath, fp, signal);
      if (signal.aborted) return;
      setSnapshot((prev) =>
        prev?.projectPath === projectPath
          ? { ...prev, manifests: { ...prev.manifests, [fp]: manifest } }
          : prev,
      );
    },
    [hostLocal1080pOptIn, manifests, projectPath, readTargetSec, timelines],
  );
  const prepare = useVideoPrepare({
    enabled: active && quickFpKey !== "",
    projectPath,
    mediaKey: quickFpKey,
    fullHd: hostLocal1080pOptIn,
    getTargetSec: readTargetSec,
    onProgress: onPreviewsBuilt,
  });

  const previewIndex = useDawStore(
    (s) => s.programSession?.previewIndex ?? null,
  );
  const previewId =
    previewIndex === null ? null : (program?.cameras[previewIndex]?.id ?? null);
  const layoutIds = useMemo<readonly string[]>(() => {
    if (shownPicture) return shownPicture.cameras;
    const ids = cameraStates.map((entry) => entry.camera.camera_id);
    return pickedCameraId === null
      ? ids
      : [pickedCameraId, ...ids.filter((id) => id !== pickedCameraId)];
  }, [cameraStates, pickedCameraId, shownPicture]);
  const shownIds = useMemo(
    () => (previewId === null ? layoutIds : [previewId]),
    [layoutIds, previewId],
  );
  const selectedCameraId = shownIds[0] ?? pickedCameraId;

  const leadCrop = useMemo(
    () =>
      leadShotCrop(
        program,
        previewId === null ? shownPicture : null,
        aspectRatio,
      ),
    [aspectRatio, previewId, program, shownPicture],
  );
  const cropOf = useCallback<CropOf>(
    (cameraId, isLead) =>
      (isLead ? leadCrop : null) ?? savedCameraFraming(program, cameraId),
    [leadCrop, program],
  );

  const drawnLayout =
    previewId !== null
      ? "single"
      : shownPicture
        ? (gridOf(shownIds.length) ?? "single")
        : cameraLayout;
  const framePlan = useMemo<CompositorFramePlan>(
    () =>
      planMonitorFrame({
        layout: drawnLayout,
        aspectRatio,
        cameraIds: shownIds,
        cameras: cameraStates,
        cropOf,
      }),
    [aspectRatio, cameraStates, cropOf, drawnLayout, shownIds],
  );

  const hiddenCameraIds = useMemo(() => {
    // Behind an Alt preview, what comes back on release stays loaded.
    const behind =
      previewId === null
        ? []
        : layoutIds.slice(
            0,
            shownPicture ? undefined : cameraLayout === "pip" ? 2 : cameraTiles,
          );
    return camerasOutOfSight(framePlan, [
      ...(shownPicture?.near ?? []),
      ...behind,
    ]);
  }, [
    cameraLayout,
    cameraTiles,
    framePlan,
    layoutIds,
    previewId,
    shownPicture,
  ]);

  const setSelectedCameraId = useCallback(
    (cameraId: string) => {
      if (!active) return;
      if (playsShow) setCameraViewPath(projectPath);
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
      const expected = normalizeFocusId(cameraId);
      if (onSelectCamera && expected !== normalizedInitialCameraId) {
        setPendingCameraEcho({ projectPath, expected });
      }
      onSelectCamera?.(cameraId);
    },
    [active, normalizedInitialCameraId, onSelectCamera, playsShow, projectPath],
  );

  const setAspectRatio = useCallback((next: AspectRatio) => {
    setAspectRatioState(next);
    writeLocal(ASPECT_STORAGE_KEY, next);
  }, []);

  const setLayout = useCallback((next: MonitorLayout) => {
    setChosenLayout(next);
    setCameraViewPath(null);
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

  const showStill = useCallback(
    (quickFp: string, still: VideoStillResponse) => {
      setSnapshot((prev) =>
        prev?.projectPath === projectPath
          ? { ...prev, stills: { ...prev.stills, [quickFp]: still } }
          : prev,
      );
    },
    [projectPath],
  );
  usePausedStills({
    enabled:
      active &&
      mode !== "playing" &&
      deviceClass === "desktop" &&
      !isTunnelOrShare,
    projectPath,
    reloadKey: reloadEpoch,
    readFiles: () =>
      framePlan.slots.flatMap((slot) => {
        const entry =
          slot.kind === "camera" &&
          cameraStates.find((row) => row.camera.camera_id === slot.cameraId);
        const file = entry && slotFileTime(entry, readTargetSec());
        return file ? [file] : [];
      }),
    onStill: showStill,
  });

  const captureStill = useCallback(async (): Promise<void> => {
    if (!active || stillControllerRef.current !== null) return;
    const targetCam =
      cameraStates.find((c) => c.camera.camera_id === selectedCameraId) ??
      cameraStates[0];
    const file = slotFileTime(targetCam, readTargetSec());
    const fp = file?.quickFp;
    if (!fp) return;

    const controller = new AbortController();
    stillControllerRef.current = controller;
    setBusyPath(projectPath);
    const targetPath = projectPath;
    try {
      const outcome = await runMutation(async () => {
        const still = await fetchVideoStill(targetPath, fp, file.sec, {
          signal: controller.signal,
        });
        if (mountedRef.current && !controller.signal.aborted) {
          showStill(fp, still);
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
  }, [
    active,
    cameraStates,
    projectPath,
    readTargetSec,
    runMutation,
    selectedCameraId,
    showStill,
  ]);

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy: active && busyPath === projectPath,
    error: active && errorOwner === projectPath ? error : timelineError,
    reloadEpoch,
    prepare,
    cameras: cameraStates,
    selectedCameraId,
    aspectRatio,
    layout: playsShow ? "program" : cameraLayout,
    offersProgram,
    framePlan,
    cropOf,
    leadCropShotId: leadCrop && (shownPicture?.shotId ?? null),
    hiddenCameraIds,
    lipOffsetMs,
    readTargetSec,
    setSelectedCameraId,
    setAspectRatio,
    setLayout,
    nudgeLipOffset,
    resetLipOffset,
    captureStill,
    refresh,
  };
}
