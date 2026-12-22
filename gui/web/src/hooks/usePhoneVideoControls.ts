import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AutoReframeResponse,
  autoReframeCamera,
  fetchVideoCameras,
  fetchVideoManifest,
  type VideoCameraPrepareResponse,
  type VideoCameraResponse,
  type VideoManifestResponse,
  type WireReframeAspect,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { DocumentCommand } from "../types/documentCommands.generated";
import type {
  ProgramFramingView,
  ProgramView,
} from "../types/project.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { fileSecOf } from "../video/cameraTimeline";
import type {
  PhoneMonitorSize,
  PhoneSheetDetent,
} from "../video/compositorLayout";
import type {
  FrameSourceTierDecision,
  MonitorInteractionMode,
} from "../video/frameSourceTiers";
import {
  type AspectPress,
  type CropOf,
  camerasOutOfSight,
  leadShotCrop,
  planMonitorFrame,
  showAspectOf,
} from "../video/monitorFrame";
import {
  dropProjectKeys,
  needsNewManifest,
  omitRecordKey,
  syncedQuickFp,
} from "../video/monitorHelpers";
import { manifestTierSegments } from "../video/monitorSlotMedia";
import {
  applyCompactReframeAction,
  type CompactReframeAction,
  type CompactReframeButton,
  type CompactReframeRowPlan,
  type CompactReframeState,
  compactReframeOf,
  createCompactReframeState,
  type PhoneAngleSheetPlan,
  planCompactReframeRow,
  planPhoneAngleSheet,
  resolvePhoneEditorVideoTier,
} from "../video/phoneEditControls";
import { gridOf } from "../video/programGrids";
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import { programShown } from "../video/videoProgramViewModel";
import {
  autoFrameAspect,
  deriveSourceAspect,
  holdEdits,
  isSameCrop,
  type LocalEdits,
  resolveAppliedAutoBox,
  savedCameraFraming,
  shownEdits,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { useProjectMutation } from "./useProjectMutation";
import type { CameraMonitorState, MonitorFrame } from "./useVideoMonitor";
import { useVideoPrepare, type VideoPrepareModel } from "./useVideoPrepare";

const LOAD_FAILED = "Couldn't read project cameras. Try again.";
const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);

type PhoneVideoSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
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
  /** The camera to reframe; null while the show has none on screen. */
  readonly activeCamera: VideoCameraResponse | null;
  readonly activeCameraId: string | null;
  /** The active camera is the one the show has on screen, until one is picked. */
  readonly followsShow: boolean;
  readonly activeEntry: CameraMonitorState | null;
  readonly activeManifest: VideoManifestResponse | null;
  /** The show as it is cut, to preview while no camera is picked. */
  readonly showFrame: MonitorFrame | null;
  /** The shot on screen has a crop of its own, which the reframe buttons leave as it is. */
  readonly shotHasOwnCrop: boolean;
  readonly manifestLoading: boolean;
  /** Cameras whose picture is not known yet. */
  readonly loadingCameraIds: readonly string[];
  readonly prepare: VideoPrepareModel;
  readonly monitorSize: PhoneMonitorSize;
  readonly sheetDetent: PhoneSheetDetent;
  readonly angleSheet: PhoneAngleSheetPlan;
  readonly tierDecision: FrameSourceTierDecision;
  readonly reframeState: CompactReframeState;
  readonly reframeRow: CompactReframeRowPlan;
  readonly reframeButtons: readonly CompactReframeButton[];
  /** The auto-frame result, while the crop on screen is still the one it gave. */
  readonly lastAutoReframe: AutoReframeResponse | null;
  readonly setMonitorSize: (size: PhoneMonitorSize) => void;
  readonly setSheetDetent: (detent: PhoneSheetDetent) => void;
  readonly selectCamera: (cameraId: string) => void;
  readonly followShow: () => void;
  readonly stepReframe: (action: CompactReframeAction) => Promise<void>;
  readonly refresh: () => Promise<void>;
  readonly reloadEpoch: number;
};

const readPlayheadSec = () => useDawStore.getState().playheadSec;
const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];
const NO_PRESSES: readonly AspectPress[] = [];
const NO_SHOTS: ProgramView["shots"] = [];

type FramingEdit = { readonly framing: ProgramFramingView | null };

function ownGet<T>(
  map: Readonly<Record<string, T>>,
  key: string,
): T | undefined {
  return Object.hasOwn(map, key) ? map[key] : undefined;
}

function cameraScopedKey(projectPath: string, cameraId: string): string {
  return `${projectPath}\0${cameraId}`;
}

function safePositiveDim(value: number, fallback: number): number {
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

function stripControlChars(raw: string): string {
  let out = "";
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i);
    out += code <= 0x1f || code === 0x7f ? " " : (raw[i] ?? "");
  }
  return out.trim();
}

function sanitizeDisplayText(raw: string, fallback: string): string {
  const cleaned = stripControlChars(raw);
  if (cleaned) return cleaned;
  return stripControlChars(fallback) || "camera";
}

function asWireAspect(aspect: string): WireReframeAspect {
  return WIRE_ASPECTS.has(aspect) ? (aspect as WireReframeAspect) : "16:9";
}

function cameraHasSyncedMedia(cam: VideoCameraResponse): boolean {
  return cam.media.some((m) => m.synced);
}

function phoneTierOf(
  camera: VideoCameraResponse | null,
  manifest: VideoManifestResponse | null,
  mode: MonitorInteractionMode,
  online: boolean,
): FrameSourceTierDecision {
  return resolvePhoneEditorVideoTier({
    mode,
    hasCameraMedia: (camera?.media.length ?? 0) > 0,
    online,
    availableTiers: {
      proxy360p: manifestTierSegments(manifest, "proxy_360p").length > 0,
      proxy540p: false,
      proxy1080pLocal: false,
      fullResStill: (manifest?.stills.length ?? 0) > 0,
      spriteScrub: (manifest?.sprites.length ?? 0) > 0,
    },
  });
}

/**
 * Host-only Phone Edit Video Controls hook (`VID-12` Slice 1):
 * manages clamped phone monitor/sheet sizing, 360p mobile frame-source tier
 * selection, angle-sheet selection, and per-camera touch-twin compact camera
 * reframe actions with single-flight aborts and cross-project isolation.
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

  const safeWidth = safePositiveDim(viewportWidth, 390);
  const safeHeight = safePositiveDim(viewportHeight, 844);

  const [snapshot, setSnapshot] = useState<PhoneVideoSnapshot | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [reloadEpoch, setReloadEpoch] = useState(0);

  const [monitorSizeByPath, setMonitorSizeByPath] = useState<
    Readonly<Record<string, PhoneMonitorSize>>
  >({});
  const [detentByPath, setDetentByPath] = useState<
    Readonly<Record<string, PhoneSheetDetent>>
  >({});
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  /** Newest first, each once. */
  const [aspectPressesByPath, setAspectPressesByPath] = useState<
    Readonly<Record<string, readonly AspectPress[]>>
  >({});
  /** Crops being saved or sent while offline; a saved one shows from the Program. */
  const [editsByKey, setEditsByKey] = useState<
    Readonly<Record<string, LocalEdits<FramingEdit>>>
  >({});
  const [lastAutoReframeByKey, setLastAutoReframeByKey] = useState<
    Readonly<Record<string, AutoReframeResponse>>
  >({});
  const [manifestByKey, setManifestByKey] = useState<
    Readonly<Record<string, VideoManifestResponse>>
  >({});
  const [manifestFailedKeys, setManifestFailedKeys] = useState<
    Readonly<Record<string, true>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("phone-video");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const manifestLoadsRef = useRef(new Map<string, AbortController>());
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    const manifestLoads = manifestLoadsRef.current;
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      for (const controller of manifestLoads.values()) controller.abort();
      manifestLoads.clear();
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
      const camResp = await fetchVideoCameras(targetPath, controller.signal);
      if (!isCurrent()) return;
      const visible = camResp.visible && camResp.cameras.length > 0;
      setSnapshot({
        projectPath: targetPath,
        visible,
        cameras: visible ? camResp.cameras : EMPTY_CAMERAS,
      });
      setManifestByKey((prev) => dropProjectKeys(prev, targetPath));
      setManifestFailedKeys((prev) => dropProjectKeys(prev, targetPath));
      setEditsByKey((prev) => dropProjectKeys(prev, targetPath));
      setLastAutoReframeByKey((prev) => dropProjectKeys(prev, targetPath));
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
    ? (ownGet(monitorSizeByPath, projectPath) ?? "mini")
    : "mini";
  const sheetDetent: PhoneSheetDetent = active
    ? (ownGet(detentByPath, projectPath) ?? "half")
    : "half";

  const pickedId = ownGet(selectedCameraByPath, projectPath);
  const pickedCamera =
    cameras.find(
      (cam) => cam.camera_id === pickedId && cameraHasSyncedMedia(cam),
    ) ?? null;
  const program = useDaw((s) => s.project?.video ?? null);
  const followsShow = pickedCamera === null && programShown(program);
  const fixedCamera =
    pickedCamera ?? cameras.find(cameraHasSyncedMedia) ?? cameras[0] ?? null;
  const fixedCameraId = followsShow ? null : (fixedCamera?.camera_id ?? null);

  const angleSheet = useMemo(
    () =>
      planPhoneAngleSheet({
        requestedMonitorSize: monitorSize,
        hasVideo: visible,
        viewportWidth: safeWidth,
        viewportHeight: safeHeight,
        sheetDetent,
        caretInScript,
        cameras: cameras.map((cam) => ({
          cameraId: sanitizeDisplayText(cam.camera_id, "camera"),
          label: sanitizeDisplayText(cam.label, cam.camera_id),
          hasFaceThumbnail: false,
          synced: cameraHasSyncedMedia(cam),
          active: cam.camera_id === fixedCameraId,
        })),
      }),
    [
      cameras,
      caretInScript,
      fixedCameraId,
      monitorSize,
      safeHeight,
      safeWidth,
      sheetDetent,
      visible,
    ],
  );

  const effectiveMonitorSize = angleSheet.sheet.monitor.effectiveSize;
  const {
    timelines,
    picture,
    error: timelineError,
  } = useCameraTimelines(
    active &&
      effectiveMonitorSize !== "off" &&
      cameras.some((cam) => syncedQuickFp(cam) !== null),
    projectPath,
    reloadEpoch,
  );
  const shownPicture = useShownPicture(
    followsShow ? program : null,
    picture,
    readPlayheadSec,
  );
  const leadId = shownPicture?.cameras[0];
  const activeCamera = followsShow
    ? (cameras.find((cam) => cam.camera_id === leadId) ?? null)
    : fixedCamera;
  const activeCameraId = activeCamera?.camera_id ?? null;

  /** The crop each camera shows, with what is not saved yet. */
  const framings = useMemo(
    () =>
      new Map(
        cameras.map(({ camera_id }) => {
          const key = cameraScopedKey(projectPath, camera_id);
          const saved = { framing: savedCameraFraming(program, camera_id) };
          const shown = { ...saved, ...shownEdits(editsByKey, key, program) };
          return [camera_id, shown.framing] as const;
        }),
      ),
    [cameras, editsByKey, program, projectPath],
  );
  const showAspect = showAspectOf(
    ownGet(aspectPressesByPath, projectPath) ?? NO_PRESSES,
    framings,
    program?.shots ?? NO_SHOTS,
  );
  const autoReframe =
    activeCameraId !== null
      ? (ownGet(
          lastAutoReframeByKey,
          cameraScopedKey(projectPath, activeCameraId),
        ) ?? null)
      : null;
  const activeFraming = framings.get(activeCameraId ?? "") ?? null;
  const savedAspect = activeFraming?.aspect ?? showAspect;
  const reframeState = useMemo<CompactReframeState>(() => {
    const own = compactReframeOf(activeFraming);
    const autoFramed = isSameCrop(autoReframe, {
      aspect: own.aspectRatio,
      cx: own.focalX,
      cy: own.focalY,
      zoom: own.zoom,
    });
    return createCompactReframeState({
      aspectRatio: followsShow ? showAspect : savedAspect,
      focalX: own.focalX,
      focalY: own.focalY,
      zoom: own.zoom,
      autoFramed,
    });
  }, [activeFraming, autoReframe, followsShow, savedAspect, showAspect]);
  const lastAutoReframe = reframeState.autoFramed ? autoReframe : null;

  const previewOn = active && visible && effectiveMonitorSize !== "off";
  const shownFiles = useShownFiles(timelines, readPlayheadSec);
  const entries = useMemo<readonly CameraMonitorState[]>(() => {
    const wanted = shownPicture
      ? [...shownPicture.cameras, ...shownPicture.near]
      : [activeCameraId];
    return cameras
      .filter((camera) => wanted.includes(camera.camera_id))
      .map((camera) => {
        const syncedFp = syncedQuickFp(camera);
        const quickFp = syncedFp && (shownFiles[camera.camera_id] ?? syncedFp);
        const manifest =
          (previewOn &&
            quickFp &&
            ownGet(manifestByKey, cameraScopedKey(projectPath, quickFp))) ||
          null;
        return {
          camera,
          quickFp,
          manifest,
          still: null,
          tierDecision: phoneTierOf(camera, manifest, mode, online),
          timeline: timelines && timelines[camera.camera_id],
        };
      });
  }, [
    activeCameraId,
    cameras,
    manifestByKey,
    mode,
    online,
    previewOn,
    projectPath,
    shownFiles,
    shownPicture,
    timelines,
  ]);
  const activeEntry =
    entries.find((entry) => entry.camera === activeCamera) ?? null;
  const activeManifest = activeEntry?.manifest ?? null;
  const tierDecision =
    activeEntry?.tierDecision ?? phoneTierOf(null, null, mode, online);

  const shotCrop = useMemo(
    () => leadShotCrop(program, shownPicture, showAspect),
    [program, showAspect, shownPicture],
  );
  const showFrame = useMemo<MonitorFrame | null>(() => {
    if (!shownPicture || !previewOn) return null;
    const cropOf: CropOf = (cameraId, isLead) =>
      (isLead ? shotCrop : null) ?? framings.get(cameraId) ?? null;
    const framePlan = planMonitorFrame({
      layout: gridOf(shownPicture.cameras.length) ?? "single",
      aspectRatio: showAspect,
      cameraIds: shownPicture.cameras,
      cameras: entries,
      cropOf,
    });
    const hiddenCameraIds = camerasOutOfSight(framePlan, shownPicture.near);
    return { cameras: entries, framePlan, hiddenCameraIds, cropOf };
  }, [entries, framings, previewOn, shotCrop, showAspect, shownPicture]);

  const previewFps = useMemo(
    () => (previewOn ? entries.flatMap((entry) => entry.quickFp ?? []) : []),
    [entries, previewOn],
  );
  useEffect(() => {
    const loads = manifestLoadsRef.current;
    const wanted = new Map(
      previewFps.map((fp) => [cameraScopedKey(projectPath, fp), fp]),
    );
    for (const [key, controller] of loads) {
      if (wanted.has(key)) continue;
      controller.abort();
      loads.delete(key);
    }
    for (const [key, fp] of wanted) {
      if (
        loads.has(key) ||
        Object.hasOwn(manifestByKey, key) ||
        Object.hasOwn(manifestFailedKeys, key)
      ) {
        continue;
      }
      const controller = new AbortController();
      const { signal } = controller;
      loads.set(key, controller);
      fetchVideoManifest(projectPath, fp, signal)
        .then(
          (manifest) => {
            if (signal.aborted) return;
            // One that `onPreviewsBuilt` stored meanwhile is newer.
            setManifestByKey((prev) =>
              Object.hasOwn(prev, key) ? prev : { ...prev, [key]: manifest },
            );
          },
          (failure: unknown) => {
            if (signal.aborted || isAbortError(failure)) return;
            setManifestFailedKeys((prev) => ({ ...prev, [key]: true }));
          },
        )
        .finally(() => {
          if (loads.get(key) === controller) loads.delete(key);
        });
    }
  }, [manifestByKey, manifestFailedKeys, previewFps, projectPath]);

  const onPreviewsBuilt = useCallback(
    async (row: VideoCameraPrepareResponse, signal: AbortSignal) => {
      const fp = row.quick_fp;
      const scopeKey = cameraScopedKey(projectPath, fp);
      const loaded = ownGet(manifestByKey, scopeKey) ?? null;
      // Another camera's list is loaded when the preview first needs it.
      if (loaded === null && !previewFps.includes(fp)) return;
      const targetSec = fileSecOf(timelines, fp, readPlayheadSec());
      if (!needsNewManifest(loaded, row, targetSec)) return;
      const manifest = await fetchVideoManifest(projectPath, fp, signal);
      if (signal.aborted) return;
      setManifestByKey((prev) => ({ ...prev, [scopeKey]: manifest }));
    },
    [manifestByKey, previewFps, projectPath, timelines],
  );
  const mediaKey = cameras.map(syncedQuickFp).filter(Boolean).join("\n");
  const prepare = useVideoPrepare({
    enabled: previewOn && mediaKey !== "",
    projectPath,
    mediaKey,
    getTargetSec: readPlayheadSec,
    onProgress: onPreviewsBuilt,
  });
  const awaitsManifest = ({ quickFp, manifest }: CameraMonitorState) =>
    previewOn &&
    quickFp !== null &&
    manifest === null &&
    !Object.hasOwn(manifestFailedKeys, cameraScopedKey(projectPath, quickFp));
  const loadingCameraIds = entries
    .filter(
      (entry) =>
        awaitsManifest(entry) ||
        (entry.timeline === null && timelineError === null),
    )
    .map((entry) => entry.camera.camera_id);

  const reframeRow = useMemo(
    () =>
      planCompactReframeRow({
        state: reframeState,
        hasVideo: visible,
        viewportWidth: safeWidth,
      }),
    [reframeState, safeWidth, visible],
  );

  const reframeButtons = useMemo(
    () =>
      reframeRow.buttons
        .filter((btn) => btn.kind !== "aspect" || WIRE_ASPECTS.has(btn.label))
        .map((btn) =>
          // The row has the show's aspect, which can be another camera's.
          btn.kind === "reset"
            ? { ...btn, disabled: activeFraming === null }
            : btn,
        ),
    [activeFraming, reframeRow.buttons],
  );

  const setMonitorSize = useCallback(
    (size: PhoneMonitorSize) => {
      if (!active) return;
      setMonitorSizeByPath((prev) => ({ ...prev, [projectPath]: size }));
      if (size === "off") {
        setManifestByKey((prev) => dropProjectKeys(prev, projectPath));
        setManifestFailedKeys((prev) => dropProjectKeys(prev, projectPath));
      }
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
      const target = cameras.find((cam) => cam.camera_id === cameraId);
      if (!target || !cameraHasSyncedMedia(target)) return;
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
    },
    [active, cameras, projectPath],
  );

  const followShow = useCallback(
    () => setSelectedCameraByPath((prev) => omitRecordKey(prev, projectPath)),
    [projectPath],
  );

  const stepReframe = useCallback(
    async (action: CompactReframeAction): Promise<void> => {
      if (
        !active ||
        !activeCamera ||
        !cameraHasSyncedMedia(activeCamera) ||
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

      const targetPath = projectPath;
      const targetCameraId = activeCamera.camera_id;
      const targetKey = cameraScopedKey(targetPath, targetCameraId);
      if (action.type === "set_aspect") {
        const press = { cameraId: targetCameraId, aspect: action.aspectRatio };
        setAspectPressesByPath((prev) => {
          const older = (ownGet(prev, targetPath) ?? NO_PRESSES).filter(
            ({ cameraId, aspect }) =>
              cameraId !== press.cameraId || aspect !== press.aspect,
          );
          return { ...prev, [targetPath]: [press, ...older] };
        });
      }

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
            let framing: ProgramFramingView | null = null;
            if (action.type === "auto_frame_face") {
              const aspect = asWireAspect(savedAspect);
              const found = await autoReframeCamera({
                projectPath: targetPath,
                cameraId: targetCameraId,
                aspect: autoFrameAspect(
                  aspect,
                  asWireAspect(reframeState.aspectRatio),
                  deriveSourceAspect(activeCamera),
                ),
                signal: controller.signal,
              });
              controller.signal.throwIfAborted();
              const result = { ...found, aspect };
              setLastAutoReframeByKey((prev) => ({
                ...prev,
                [targetKey]: result,
              }));
              framing = resolveAppliedAutoBox(result, aspect).box;
            } else if (action.type !== "reset") {
              const next = applyCompactReframeAction(reframeState, action);
              framing = {
                aspect: asWireAspect(
                  action.type === "set_aspect" ? next.aspectRatio : savedAspect,
                ),
                cx: next.focalX,
                cy: next.focalY,
                zoom: next.zoom,
              };
            }
            const camera_id = targetCameraId;
            const sent: FramingEdit = { framing };
            let queued: LocalEdits<FramingEdit>["queued"];
            setEditsByKey((prev) => holdEdits(prev, targetKey, sent));
            try {
              const reply = await sendVideoEdit(
                targetPath,
                DocumentCommand.SetCameraFraming,
                framing ? { camera_id, framing } : { camera_id, clear: true },
              );
              if (isCurrentTarget()) {
                const over = useDawStore.getState().project?.video;
                if (reply.queued && over) queued = { values: sent, over };
                announceVideoEdit(reply, {
                  done: toastCopy(
                    framing ? "framing.cameraSaved" : "framing.cameraCleared",
                  ),
                  queued: toastCopy("framing.queued"),
                });
              }
              return reply;
            } finally {
              setEditsByKey((prev) => ({
                ...prev,
                [targetKey]: {
                  values: {},
                  queued: queued ?? ownGet(prev, targetKey)?.queued,
                },
              }));
            }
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
    [
      active,
      activeCamera,
      projectPath,
      reframeState,
      runMutation,
      savedAspect,
      setError,
    ],
  );

  const busy = active && busyPath === projectPath;
  const loading =
    active && (loadingPath === projectPath || settledKey !== projectPath);
  const visibleError =
    active && errorOwner === projectPath ? error : timelineError;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    cameras,
    activeCamera,
    activeCameraId,
    followsShow,
    activeEntry,
    activeManifest,
    showFrame,
    shotHasOwnCrop: shotCrop !== null,
    manifestLoading: activeEntry !== null && awaitsManifest(activeEntry),
    loadingCameraIds,
    prepare,
    monitorSize,
    sheetDetent,
    angleSheet,
    tierDecision,
    reframeState,
    reframeRow,
    reframeButtons,
    lastAutoReframe,
    setMonitorSize,
    setSheetDetent,
    selectCamera,
    followShow,
    stepReframe,
    refresh,
    reloadEpoch,
  };
}
