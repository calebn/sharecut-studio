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
import type {
  ProgramFramingView,
  ProgramView,
} from "../types/project.generated";
import { toastCopy } from "../utils/toastCatalog";
import type {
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
  type AspectPress,
  type CropOf,
  camerasOutOfSight,
  leadShotCrop,
  planMonitorFrame,
  showAspectOf,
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
  compactReframeOf,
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
  autoFrameAspect,
  deriveSourceAspect,
  isSameCrop,
  resolveAppliedAutoBox,
  type ShownCrop,
  savedCameraFraming,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { type FaceModelAsk, useFaceModelAsk } from "./useFaceModelAsk";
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
  readonly stepReframe: (action: CompactReframeAction) => Promise<void>;
  readonly refresh: () => Promise<void>;
  readonly reloadEpoch: number;
};

const NO_PRESSES: readonly AspectPress[] = [];
const NO_SHOTS: ProgramView["shots"] = [];

type PhoneFaceRequest = {
  readonly action: CompactReframeAction;
  readonly crop: ShownCrop;
};

type FramingEdit = { readonly framing: ProgramFramingView | null };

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
  const { visible, cameras, reloadEpoch, isActing, runAction, showError } =
    requests;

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
  const ownCrop = useMemo<ShownCrop>(() => {
    const own = compactReframeOf(activeFraming);
    return {
      aspect: own.aspectRatio,
      cx: own.focalX,
      cy: own.focalY,
      zoom: own.zoom,
    };
  }, [activeFraming]);
  // The last answer counts for the crop it left, saved or alone.
  const lastAutoReframe = isSameCrop(autoReframe, ownCrop) ? autoReframe : null;
  const autoFramed =
    lastAutoReframe !== null && lastAutoReframe.source !== "fallback";
  const reframeState = useMemo<CompactReframeState>(() => {
    return createCompactReframeState({
      aspectRatio: followsShow ? showAspect : savedAspect,
      focalX: ownCrop.cx,
      focalY: ownCrop.cy,
      zoom: ownCrop.zoom,
      autoFramed,
    });
  }, [autoFramed, followsShow, ownCrop, savedAspect, showAspect]);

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
    cameraScopedKey(projectPath, activeCameraId ?? ""),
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
      if (
        action.type === "set_aspect" &&
        !WIRE_ASPECTS.has(action.aspectRatio)
      ) {
        showError("Camera reframe supports 16:9, 9:16, or 1:1 aspects.");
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

      await runAction(async (signal, isCurrent) => {
        let framing: ProgramFramingView | null = null;
        if (action.type === "auto_frame_face") {
          const aspect = asWireAspect(savedAspect);
          const found = await findFaces(
            {
              projectPath: targetPath,
              cameraId: targetCameraId,
              aspect: autoFrameAspect(
                aspect,
                asWireAspect(reframeState.aspectRatio),
                deriveSourceAspect(activeCamera),
              ),
              signal,
            },
            { action, crop: ownCrop },
            again,
          );
          signal.throwIfAborted();
          if (!found) return;
          // Without a face the line goes with the crop it leaves alone.
          const result =
            found.source === "fallback"
              ? { ...found, ...ownCrop }
              : { ...found, aspect };
          setLastAutoReframeByKey((prev) => ({
            ...prev,
            [targetKey]: result,
          }));
          if (result.source === "fallback") return;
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
      findFaces,
      isActing,
      ownCrop,
      projectPath,
      reframeState,
      runAction,
      savedAspect,
      showError,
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
    stepReframe,
    refresh: requests.refresh,
    reloadEpoch,
  };
}
