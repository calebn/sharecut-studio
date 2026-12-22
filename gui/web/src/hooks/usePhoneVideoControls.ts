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
import type { ProgramFramingView } from "../types/project.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { type CameraTimeline, fileSecOf } from "../video/cameraTimeline";
import type {
  PhoneMonitorSize,
  PhoneSheetDetent,
} from "../video/compositorLayout";
import type {
  FrameSourceTierDecision,
  MonitorInteractionMode,
} from "../video/frameSourceTiers";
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
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import { programShown } from "../video/videoProgramViewModel";
import {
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
  readonly activeCamera: VideoCameraResponse | null;
  readonly activeCameraId: string | null;
  /** The active camera is the one the show has on screen, until one is picked. */
  readonly followsShow: boolean;
  readonly activeQuickFp: string | null;
  readonly activeManifest: VideoManifestResponse | null;
  readonly activeTimeline: CameraTimeline | null | undefined;
  readonly manifestLoading: boolean;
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
const INITIAL_REFRAME = createCompactReframeState();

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
  /** Crops sent while offline; a saved one shows from the Program. */
  const [queuedByKey, setQueuedByKey] = useState<
    Readonly<Record<string, LocalEdits<CompactReframeState>>>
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
  const manifestReqIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const manifestControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      manifestReqIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      manifestControllerRef.current?.abort();
      manifestControllerRef.current = null;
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
      setQueuedByKey((prev) => dropProjectKeys(prev, targetPath));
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
  const leadId = useShownPicture(
    followsShow ? program : null,
    picture,
    readPlayheadSec,
  )?.cameras[0];
  const activeCamera =
    cameras.find((cam) => cam.camera_id === leadId) ?? fixedCamera;
  const activeCameraId = activeCamera?.camera_id ?? null;
  const primaryFp = visible ? syncedQuickFp(activeCamera) : null;

  const scopedKey =
    active && activeCameraId !== null
      ? cameraScopedKey(projectPath, activeCameraId)
      : null;
  const savedFraming = savedCameraFraming(program, activeCameraId);
  const autoReframe =
    scopedKey !== null
      ? (ownGet(lastAutoReframeByKey, scopedKey) ?? null)
      : null;
  const reframeState = useMemo<CompactReframeState>(() => {
    if (scopedKey === null) return INITIAL_REFRAME;
    const shown = {
      ...compactReframeOf(savedFraming),
      ...shownEdits(queuedByKey, scopedKey, program),
    };
    const autoFramed = isSameCrop(autoReframe, {
      aspect: shown.aspectRatio,
      cx: shown.focalX,
      cy: shown.focalY,
      zoom: shown.zoom,
    });
    return { ...shown, autoFramed, isDirty: shown.isDirty || autoFramed };
  }, [autoReframe, program, queuedByKey, savedFraming, scopedKey]);
  const lastAutoReframe = reframeState.autoFramed ? autoReframe : null;

  const shownFiles = useShownFiles(timelines, readPlayheadSec);
  const activeTimeline =
    timelines && activeCameraId !== null ? timelines[activeCameraId] : null;
  const activeQuickFp =
    primaryFp !== null && activeCameraId !== null
      ? (shownFiles[activeCameraId] ?? primaryFp)
      : primaryFp;
  const manifestScopeKey =
    active &&
    visible &&
    effectiveMonitorSize !== "off" &&
    activeQuickFp !== null
      ? cameraScopedKey(projectPath, activeQuickFp)
      : null;

  useEffect(() => {
    if (!manifestScopeKey || !activeQuickFp) {
      manifestReqIdRef.current += 1;
      manifestControllerRef.current?.abort();
      manifestControllerRef.current = null;
      return;
    }
    if (
      ownGet(manifestByKey, manifestScopeKey) !== undefined ||
      ownGet(manifestFailedKeys, manifestScopeKey) === true
    ) {
      return;
    }

    manifestControllerRef.current?.abort();
    const controller = new AbortController();
    manifestControllerRef.current = controller;
    manifestReqIdRef.current += 1;
    const reqId = manifestReqIdRef.current;
    const targetPath = projectPath;
    const targetScopeKey = manifestScopeKey;

    const isCurrent = () =>
      mountedRef.current &&
      manifestReqIdRef.current === reqId &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath;

    fetchVideoManifest(targetPath, activeQuickFp, controller.signal)
      .then(
        (manifest) => {
          if (!isCurrent()) return;
          setManifestByKey((prev) => ({ ...prev, [targetScopeKey]: manifest }));
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          setManifestFailedKeys((prev) => ({
            ...prev,
            [targetScopeKey]: true,
          }));
        },
      )
      .finally(() => {
        if (manifestControllerRef.current === controller) {
          manifestControllerRef.current = null;
        }
      });

    return () => {
      manifestReqIdRef.current += 1;
      controller.abort();
      if (manifestControllerRef.current === controller) {
        manifestControllerRef.current = null;
      }
    };
  }, [
    activeQuickFp,
    manifestByKey,
    manifestFailedKeys,
    manifestScopeKey,
    projectPath,
  ]);

  const activeManifest =
    manifestScopeKey !== null
      ? (ownGet(manifestByKey, manifestScopeKey) ?? null)
      : null;
  const onPreviewsBuilt = useCallback(
    async (row: VideoCameraPrepareResponse, signal: AbortSignal) => {
      const fp = row.quick_fp;
      const scopeKey = cameraScopedKey(projectPath, fp);
      const loaded = ownGet(manifestByKey, scopeKey) ?? null;
      // Another angle's list is loaded when that angle is first picked.
      if (loaded === null && fp !== activeQuickFp) return;
      const targetSec = fileSecOf(timelines, fp, readPlayheadSec());
      if (!needsNewManifest(loaded, row, targetSec)) return;
      const manifest = await fetchVideoManifest(projectPath, fp, signal);
      if (signal.aborted) return;
      setManifestByKey((prev) => ({ ...prev, [scopeKey]: manifest }));
    },
    [activeQuickFp, manifestByKey, projectPath, timelines],
  );
  const prepare = useVideoPrepare({
    enabled: manifestScopeKey !== null,
    projectPath,
    mediaKey: cameras.map(syncedQuickFp).filter(Boolean).join("\n"),
    getTargetSec: readPlayheadSec,
    onProgress: onPreviewsBuilt,
  });
  const manifestLoading =
    manifestScopeKey !== null &&
    activeManifest === null &&
    ownGet(manifestFailedKeys, manifestScopeKey) !== true;

  const tierDecision = useMemo(() => {
    const hasCameraMedia = (activeCamera?.media.length ?? 0) > 0;
    const hasProxy360p =
      activeManifest !== null &&
      manifestTierSegments(activeManifest, "proxy_360p").length > 0;
    const hasFullResStill =
      activeManifest !== null && activeManifest.stills.length > 0;
    const hasSpriteScrub =
      activeManifest !== null && activeManifest.sprites.length > 0;

    return resolvePhoneEditorVideoTier({
      mode,
      hasCameraMedia,
      online,
      availableTiers: {
        proxy360p: hasProxy360p,
        proxy540p: false,
        proxy1080pLocal: false,
        fullResStill: hasFullResStill,
        spriteScrub: hasSpriteScrub,
      },
    });
  }, [activeCamera, activeManifest, mode, online]);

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
      reframeRow.buttons.filter(
        (btn) => btn.kind !== "aspect" || WIRE_ASPECTS.has(btn.label),
      ),
    [reframeRow.buttons],
  );

  const setMonitorSize = useCallback(
    (size: PhoneMonitorSize) => {
      if (!active) return;
      setMonitorSizeByPath((prev) => ({ ...prev, [projectPath]: size }));
      if (size === "off") {
        manifestReqIdRef.current += 1;
        manifestControllerRef.current?.abort();
        manifestControllerRef.current = null;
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
              const aspect = asWireAspect(reframeState.aspectRatio);
              const result = await autoReframeCamera({
                projectPath: targetPath,
                cameraId: targetCameraId,
                aspect,
                signal: controller.signal,
              });
              controller.signal.throwIfAborted();
              setLastAutoReframeByKey((prev) => ({
                ...prev,
                [targetKey]: result,
              }));
              framing = resolveAppliedAutoBox(result, aspect).box;
            } else if (action.type !== "reset") {
              const next = applyCompactReframeAction(reframeState, action);
              framing = {
                aspect: asWireAspect(next.aspectRatio),
                cx: next.focalX,
                cy: next.focalY,
                zoom: next.zoom,
              };
            }
            const camera_id = targetCameraId;
            const reply = await sendVideoEdit(
              targetPath,
              DocumentCommand.SetCameraFraming,
              framing ? { camera_id, framing } : { camera_id, clear: true },
            );
            if (isCurrentTarget()) {
              const over = useDawStore.getState().project?.video;
              if (reply.queued && over) {
                const values = compactReframeOf(framing);
                setQueuedByKey((prev) => ({
                  ...prev,
                  [targetKey]: { values: {}, queued: { values, over } },
                }));
              }
              announceVideoEdit(reply, {
                done: toastCopy(
                  framing ? "framing.cameraSaved" : "framing.cameraCleared",
                ),
                queued: toastCopy("framing.queued"),
              });
            }
            return reply;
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
    [active, activeCamera, projectPath, reframeState, runMutation, setError],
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
    activeQuickFp,
    activeManifest,
    activeTimeline,
    manifestLoading,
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
