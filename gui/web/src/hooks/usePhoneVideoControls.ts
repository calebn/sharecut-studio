import { useCallback, useMemo, useState } from "react";
import {
  type AutoReframeResponse,
  type VideoCameraResponse,
  type VideoManifestResponse,
  type WireReframeAspect,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { ProgramFramingView } from "../types/project.generated";
import { toastCopy } from "../utils/toastCatalog";
import type {
  AspectRatio,
  PhoneMonitorSize,
  PhoneSheetDetent,
} from "../video/compositorLayout";
import type {
  FrameSourceTierDecision,
  MonitorInteractionMode,
} from "../video/frameSourceTiers";
import {
  holdEdits,
  type LocalEdits,
  ownGet,
  shownEdits,
} from "../video/localEdits";
import {
  type CropOf,
  camerasOutOfSight,
  leadShotCrop,
  planMonitorFrame,
} from "../video/monitorFrame";
import {
  dropProjectKeys,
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
  createCompactReframeState,
  type PhoneAngleSheetPlan,
  planCompactReframeRow,
  planPhoneAngleSheet,
  resolvePhoneEditorVideoTier,
} from "../video/phoneEditControls";
import { pictureSec } from "../video/pictureClock";
import { gridOf } from "../video/programGrids";
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import { programShown } from "../video/videoProgramViewModel";
import {
  cameraCropFor,
  clampFramingDraft,
  isSameCrop,
  type ShownCrop,
  savedCameraCrops,
  savedCropFor,
  shownCameraCrop,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { type FaceModelAsk, useFaceModelAsk } from "./useFaceModelAsk";
import { useMonitorAspect } from "./useMonitorAspect";
import {
  cameraScopedKey,
  usePhoneManifestLoads,
  usePhoneManifestStore,
} from "./usePhoneManifests";
import { usePhoneVideoRequests } from "./usePhoneVideoRequests";
import type { CameraMonitorState, MonitorFrame } from "./useVideoMonitor";
import { useVideoPrepare, type VideoPrepareModel } from "./useVideoPrepare";

const WIRE_ASPECTS = new Set<string>(["16:9", "9:16", "1:1"]);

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
  /** Set while an auto-frame waits for the face model. */
  readonly faceModelAsk: FaceModelAsk | null;
  readonly setMonitorSize: (size: PhoneMonitorSize) => void;
  readonly setSheetDetent: (detent: PhoneSheetDetent) => void;
  readonly selectCamera: (cameraId: string) => void;
  readonly followShow: () => void;
  /** Shows the show and its crops in another shape. It saves nothing. */
  readonly setAspect: (aspect: AspectRatio) => void;
  readonly stepReframe: (action: CompactReframeAction) => Promise<void>;
  readonly refresh: () => Promise<void>;
  readonly reloadEpoch: number;
};

type PhoneFaceRequest = {
  readonly action: CompactReframeAction;
  readonly crop: ShownCrop;
};

/** The crop a camera shows for one shape, and whether it was made for that shape. */
type CameraCrop = {
  readonly framing: ProgramFramingView | null;
  readonly own: boolean;
};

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

function cropKey(
  projectPath: string,
  cameraId: string,
  aspect: WireReframeAspect,
): string {
  return `${cameraScopedKey(projectPath, cameraId)}\0${aspect}`;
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

  const [monitorSizeByPath, setMonitorSizeByPath] = useState<
    Readonly<Record<string, PhoneMonitorSize>>
  >({});
  const [detentByPath, setDetentByPath] = useState<
    Readonly<Record<string, PhoneSheetDetent>>
  >({});
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [monitorAspect, setAspect] = useMonitorAspect();
  const aspect = asWireAspect(monitorAspect);
  /** Crops being saved or sent while offline; a saved one shows from the Program. */
  const [editsByKey, setEditsByKey] = useState<
    Readonly<Record<string, LocalEdits<CameraCrop>>>
  >({});
  const [lastAutoReframeByKey, setLastAutoReframeByKey] = useState<
    Readonly<Record<string, AutoReframeResponse>>
  >({});
  const active = enabled && projectPath.trim() !== "";

  const manifests = usePhoneManifestStore();
  const { dropManifests } = manifests;
  const dropRead = useCallback(
    (path: string) => {
      dropManifests(path);
      setEditsByKey((prev) => dropProjectKeys(prev, path));
      setLastAutoReframeByKey((prev) => dropProjectKeys(prev, path));
    },
    [dropManifests],
  );
  const requests = usePhoneVideoRequests(active, projectPath, dropRead);
  const { visible, cameras, reloadEpoch, isActing, runAction } = requests;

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
    pictureSec,
  );
  const leadId = shownPicture?.cameras[0];
  const activeCamera = followsShow
    ? (cameras.find((cam) => cam.camera_id === leadId) ?? null)
    : fixedCamera;
  const activeCameraId = activeCamera?.camera_id ?? null;

  /** The crop each camera shows, with what is not saved yet. */
  const crops = useMemo(
    () =>
      new Map(
        cameras.map(({ camera_id }) => {
          const saved = savedCameraCrops(program, camera_id);
          const key = cropKey(projectPath, camera_id, aspect);
          const shown: CameraCrop = {
            framing: cameraCropFor(saved, aspect),
            own: savedCropFor(saved, aspect) !== null,
            ...shownEdits(editsByKey, key, program),
          };
          return [camera_id, shown] as const;
        }),
      ),
    [aspect, cameras, editsByKey, program, projectPath],
  );
  const autoReframe =
    activeCameraId !== null
      ? (ownGet(
          lastAutoReframeByKey,
          cameraScopedKey(projectPath, activeCameraId),
        ) ?? null)
      : null;
  const activeCrop = crops.get(activeCameraId ?? "");
  const activeFraming = activeCrop?.framing ?? null;
  const ownCrop = useMemo(
    () => shownCameraCrop(activeFraming, aspect),
    [activeFraming, aspect],
  );
  // The last answer counts for the crop it left, saved or alone.
  const lastAutoReframe = isSameCrop(autoReframe, ownCrop) ? autoReframe : null;
  const autoFramed =
    lastAutoReframe !== null && lastAutoReframe.source !== "fallback";
  const reframeState = useMemo<CompactReframeState>(() => {
    return createCompactReframeState({
      aspectRatio: aspect,
      focalX: ownCrop.cx,
      focalY: ownCrop.cy,
      zoom: ownCrop.zoom,
      autoFramed,
    });
  }, [aspect, autoFramed, ownCrop]);

  const previewOn = active && visible && effectiveMonitorSize !== "off";
  const shownFiles = useShownFiles(timelines, pictureSec);
  const entries = useMemo<readonly CameraMonitorState[]>(() => {
    const wanted = shownPicture
      ? [...shownPicture.cameras, ...shownPicture.near]
      : [activeCameraId];
    return cameras
      .filter((camera) => wanted.includes(camera.camera_id))
      .map((camera) => {
        const syncedFp = syncedQuickFp(camera);
        const files = shownFiles[camera.camera_id];
        const fileOf = (quickFp: string | null) => {
          const manifest =
            (previewOn &&
              quickFp &&
              ownGet(manifests.byKey, cameraScopedKey(projectPath, quickFp))) ||
            null;
          return {
            quickFp,
            manifest,
            still: null,
            tierDecision: phoneTierOf(camera, manifest, mode, online),
          };
        };
        return {
          camera,
          ...fileOf(syncedFp && (files?.now ?? syncedFp)),
          nextFile: syncedFp && files?.next ? fileOf(files.next) : null,
          timeline: timelines && timelines[camera.camera_id],
        };
      });
  }, [
    activeCameraId,
    cameras,
    manifests.byKey,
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
    () => leadShotCrop(program, shownPicture, aspect),
    [aspect, program, shownPicture],
  );
  const showFrame = useMemo<MonitorFrame | null>(() => {
    if (!shownPicture || !previewOn) return null;
    const cropOf: CropOf = (cameraId, isLead) =>
      (isLead ? shotCrop : null) ?? crops.get(cameraId)?.framing ?? null;
    const framePlan = planMonitorFrame({
      layout: gridOf(shownPicture.cameras.length) ?? "single",
      aspectRatio: aspect,
      cameraIds: shownPicture.cameras,
      cameras: entries,
      cropOf,
    });
    const hiddenCameraIds = camerasOutOfSight(framePlan, shownPicture.near);
    return { cameras: entries, framePlan, hiddenCameraIds, cropOf };
  }, [aspect, crops, entries, previewOn, shotCrop, shownPicture]);

  const previewFps = useMemo(
    () =>
      previewOn
        ? entries.flatMap(({ quickFp, nextFile }) =>
            [quickFp, nextFile?.quickFp].flatMap((fp) => fp ?? []),
          )
        : [],
    [entries, previewOn],
  );
  const onPreviewsBuilt = usePhoneManifestLoads(
    manifests,
    projectPath,
    previewFps,
    timelines,
  );
  const mediaKey = cameras.map(syncedQuickFp).filter(Boolean).join("\n");
  const prepare = useVideoPrepare({
    enabled: previewOn && mediaKey !== "",
    projectPath,
    mediaKey,
    getTargetSec: pictureSec,
    onProgress: onPreviewsBuilt,
  });
  const awaitsManifest = ({ quickFp, manifest }: CameraMonitorState) =>
    previewOn &&
    quickFp !== null &&
    manifest === null &&
    !Object.hasOwn(manifests.failedKeys, cameraScopedKey(projectPath, quickFp));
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
          // Without a crop of its own the camera can show the center of another shape's.
          btn.kind === "reset" ? { ...btn, disabled: !activeCrop?.own } : btn,
        ),
    [activeCrop?.own, reframeRow.buttons],
  );

  const setMonitorSize = useCallback(
    (size: PhoneMonitorSize) => {
      if (!active) return;
      setMonitorSizeByPath((prev) => ({ ...prev, [projectPath]: size }));
      if (size === "off") dropManifests(projectPath);
    },
    [active, dropManifests, projectPath],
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

  const { held, findFaces, drop } = useFaceModelAsk<PhoneFaceRequest>(
    cropKey(projectPath, activeCameraId ?? "", aspect),
  );
  const runReframe = useCallback(
    async (action: CompactReframeAction, again: boolean): Promise<void> => {
      if (
        !active ||
        !activeCamera ||
        !cameraHasSyncedMedia(activeCamera) ||
        isActing()
      ) {
        return;
      }
      const targetPath = projectPath;
      const targetCameraId = activeCamera.camera_id;
      const cameraKey = cameraScopedKey(targetPath, targetCameraId);
      const targetKey = cropKey(targetPath, targetCameraId, aspect);

      await runAction(async (signal, isCurrent) => {
        let framing: ProgramFramingView | null = null;
        if (action.type === "auto_frame_face") {
          const found = await findFaces(
            {
              projectPath: targetPath,
              cameraId: targetCameraId,
              aspect,
              signal,
            },
            { action, crop: ownCrop },
            again,
          );
          signal.throwIfAborted();
          if (!found) return;
          const noFace = found.source === "fallback";
          setLastAutoReframeByKey((prev) => ({
            ...prev,
            // Without a face the line goes with the crop it leaves alone.
            [cameraKey]: noFace ? { ...found, ...ownCrop } : found,
          }));
          if (noFace) return;
          framing = { aspect, ...clampFramingDraft(found) };
        } else if (action.type !== "reset") {
          const next = applyCompactReframeAction(reframeState, action);
          framing = {
            aspect,
            cx: next.focalX,
            cy: next.focalY,
            zoom: next.zoom,
          };
        }
        const camera_id = targetCameraId;
        const others = savedCameraCrops(
          useDawStore.getState().project?.video,
          camera_id,
        ).filter((box) => box.aspect !== aspect);
        const sent: CameraCrop = {
          framing: framing ?? cameraCropFor(others, aspect),
          own: framing !== null,
        };
        let queued: LocalEdits<CameraCrop>["queued"];
        setEditsByKey((prev) => holdEdits(prev, targetKey, sent));
        try {
          const reply = await sendVideoEdit(
            targetPath,
            DocumentCommand.SetCameraFraming,
            framing ? { camera_id, framing } : { camera_id, clear: aspect },
          );
          if (isCurrent()) {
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
      });
    },
    [
      active,
      activeCamera,
      aspect,
      findFaces,
      isActing,
      ownCrop,
      projectPath,
      reframeState,
      runAction,
    ],
  );
  const stepReframe = useCallback(
    (action: CompactReframeAction) => runReframe(action, false),
    [runReframe],
  );

  return {
    visible,
    loading: requests.loading,
    busy: requests.busy,
    error: requests.failed ? requests.error : timelineError,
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
    faceModelAsk: held && {
      model: held.model,
      again: () => {
        // A crop that changed during the download is newer, so it stays.
        if (isSameCrop(held.request.crop, ownCrop)) {
          void runReframe(held.request.action, true);
        } else drop();
      },
    },
    setMonitorSize,
    setSheetDetent,
    selectCamera,
    followShow,
    setAspect,
    stepReframe,
    refresh: requests.refresh,
    reloadEpoch,
  };
}
