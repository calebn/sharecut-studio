import { useCallback, useMemo, useRef, useState } from "react";
import {
  type AutoReframeResponse,
  autoReframeCamera,
  type CropReframeAspect,
  type VideoCameraResponse,
} from "../api";
import { playheadInShow, showShot } from "../commands/showShot";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type {
  ProgramFramingView,
  ProgramShotView,
} from "../types/project.generated";
import { ApiError } from "../utils/apiError";
import { PROGRAM_REFUSAL_COPY, toastCopy } from "../utils/toastCatalog";
import type { CameraTimeline } from "../video/cameraTimeline";
import { ownGet } from "../video/localEdits";
import { primaryQuickFp } from "../video/monitorHelpers";
import { pictureSec } from "../video/pictureClock";
import { shownPictureAt } from "../video/shownPicture";
import {
  asWireAspect,
  type CropScope,
  type CropSharpness,
  clampFramingDraft,
  cropSharpness,
  cropSharpness4k,
  DEFAULT_FRAMING,
  deriveSourceAspect,
  deriveSourceSize,
  dragFraming,
  type FramingDraft,
  framingToNormalizedBox,
  isSameCrop,
  type NormalizedFrameBox,
  normalizeFocusId,
  resolveSelectedCameraId,
  resolveSelectedShotId,
  savedCropFor,
  stepFramingCenter,
  stepFramingZoom,
  syncEchoedFocus,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { cropScopeOf, refusalOf, useCropSaves } from "./useCropSaves";
import { type FaceModelAsk, useFaceModelAsk } from "./useFaceModelAsk";
import { type ReframeCaptions, useReframeCaptions } from "./useReframeCaptions";
import { programNow, useReframeRequests } from "./useReframeRequests";

/** The shot at the playhead at this moment; a live switch has none until it is saved. */
function shotIdNow(): string | null {
  const program = programNow();
  const live = useDawStore.getState().programSession?.livePin?.pick ?? null;
  return (
    program && shownPictureAt(program, null, live, playheadInShow()).shotId
  );
}

/** Whose crop the panel shows and changes. */
export type CropTarget = "shot" | "camera";

type CropDrag = { readonly from: CropScope; readonly framing: FramingDraft };

export type UseVideoReframeOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string | null) => void;
};

export type VideoReframeModel = ReframeCaptions & {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly selectedCameraId: string | null;
  /** The shots of the selected camera. */
  readonly shots: readonly ProgramShotView[];
  /** The picked shot; null follows the playhead. */
  readonly selectedShotId: string | null;
  /** The shot at the playhead, of any camera. */
  readonly playheadShot: ProgramShotView | null;
  readonly aspect: CropReframeAspect;
  readonly sourceAspect: number;
  readonly framing: FramingDraft;
  readonly cropBox: NormalizedFrameBox;
  /** Where a drag saves without Shift: this shot, or the camera with null. */
  readonly dragTarget: {
    /** The crop when the drag began; null without a drag. */
    readonly from: FramingDraft | null;
    readonly shot: ProgramShotView | null;
  };
  /** The selected camera's file at the playhead. */
  readonly shownFile: string | null;
  /** Null until it is read; undefined when the show has none for the camera. */
  readonly previewTimeline: CameraTimeline | null | undefined;
  readonly previewError: string | null;
  readonly wireAspectSupported: boolean;
  readonly sharpness: CropSharpness | null;
  /** The same for a 4K export, where the camera has more than 1080p to give. */
  readonly sharpness4k: CropSharpness | null;
  /** The shot's own crop for this aspect; undefined without a shot of this camera to frame. */
  readonly shotFraming: ProgramFramingView | null | undefined;
  /** The auto-frame result, while the shot or its camera still has the crop it gave. */
  readonly autoResult: AutoReframeResponse | null;
  /** Set while an auto-frame waits for the face model. */
  readonly faceModelAsk: FaceModelAsk | null;
  /** The camera also when no shot of it can be framed. */
  readonly cropTarget: CropTarget;
  readonly setCropTarget: (target: CropTarget) => void;
  readonly setSelectedCameraId: (cameraId: string) => void;
  readonly setSelectedShotId: (shotId: string | null) => void;
  readonly setAspect: (aspect: CropReframeAspect) => void;
  readonly nudgeCenter: (dx: number, dy: number) => void;
  readonly stepZoom: (deltaZoom: number) => void;
  readonly resetFraming: () => void;
  /** Shows all of the picture, or fills the frame with the crop it had. */
  readonly setWhole: (whole: boolean) => void;
  readonly startCropDrag: () => void;
  /** Moves the crop from where the drag began, in shares of the picture. */
  readonly moveCropDrag: (dx: number, dy: number) => void;
  /** Saves the dragged crop to the shot it began on, or the camera; null puts it back. */
  readonly endCropDrag: (saveTo: "shot" | "camera" | null) => Promise<void>;
  readonly clearCameraReframe: () => Promise<void>;
  readonly clearShotReframe: () => Promise<void>;
  /** Finds faces and saves the crop around them; in 4:5 it only shows it. */
  readonly runAutoReframe: () => Promise<void>;
  readonly refresh: () => Promise<void>;
};

/**
 * Host-only state for Video Reframe & Captions (`VID-10` Slice 4):
 * project cameras, framing and caption changes, the document commands that save each
 * of them as it is made, auto framing and caption rendering, with full
 * cross-project isolation.
 */
export function useVideoReframe(
  options: UseVideoReframeOptions,
): VideoReframeModel {
  const {
    enabled,
    projectPath,
    initialCameraId = null,
    initialShotId = null,
    onSelectCamera,
    onSelectShot,
  } = options;
  const normalizedInitialCameraId = normalizeFocusId(initialCameraId);
  const normalizedInitialShotId = normalizeFocusId(initialShotId);

  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [selectedShotByPath, setSelectedShotByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [prevInitialCameraByPath, setPrevInitialCameraByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [prevInitialShotByPath, setPrevInitialShotByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [pendingCameraEcho, setPendingCameraEcho] = useState<{
    readonly projectPath: string;
    readonly expected: string | null;
  } | null>(null);
  const [pendingShotEcho, setPendingShotEcho] = useState<{
    readonly projectPath: string;
    readonly expected: string | null;
  } | null>(null);
  /** The shape being framed, the same from camera to camera. */
  const [aspectByPath, setAspectByPath] = useState<
    Readonly<Record<string, CropReframeAspect>>
  >({});
  const aspect = ownGet(aspectByPath, projectPath) ?? "9:16";
  const dragRef = useRef<CropDrag | null>(null);
  const [drag, setDrag] = useState<CropDrag | null>(null);
  const [pickedTarget, setPickedTarget] = useState<CropTarget>("shot");
  const program = useDaw((s) => s.project?.video ?? null);
  const playheadShotId =
    useShownPicture(program, null, playheadInShow)?.shotId ?? null;

  const active = enabled && projectPath.trim() !== "";

  if (active) {
    syncEchoedFocus({
      projectPath,
      normalizedInitial: normalizedInitialCameraId,
      prevByPath: prevInitialCameraByPath,
      setPrevByPath: setPrevInitialCameraByPath,
      pendingEcho: pendingCameraEcho,
      setPendingEcho: setPendingCameraEcho,
      selectedByPath: selectedCameraByPath,
      setSelectedByPath: setSelectedCameraByPath,
    });
    syncEchoedFocus({
      projectPath,
      normalizedInitial: normalizedInitialShotId,
      prevByPath: prevInitialShotByPath,
      setPrevByPath: setPrevInitialShotByPath,
      pendingEcho: pendingShotEcho,
      setPendingEcho: setPendingShotEcho,
      selectedByPath: selectedShotByPath,
      setSelectedByPath: setSelectedShotByPath,
    });
  }

  const {
    snapshot: scoped,
    loading,
    busy,
    error,
    clearErrors,
    reportSaveError,
    patchSnapshot,
    runAction,
    refresh,
  } = useReframeRequests(active, projectPath);
  const cameras = useMemo(
    () => (scoped?.visible ? scoped.cameras : []),
    [scoped],
  );

  const selectedCameraId = useMemo(
    () =>
      resolveSelectedCameraId({
        cameras,
        manual: ownGet(selectedCameraByPath, projectPath),
        initialCameraId: normalizedInitialCameraId,
      }),
    [cameras, normalizedInitialCameraId, projectPath, selectedCameraByPath],
  );

  const shots = useMemo(
    () => program?.shots.filter((shot) => shot.cam === selectedCameraId) ?? [],
    [program, selectedCameraId],
  );
  const selectedShotId = resolveSelectedShotId({
    shots,
    manual: ownGet(selectedShotByPath, projectPath),
    initialShotId: normalizedInitialShotId,
  });
  const selectedCamera = cameras.find(
    (cam) => cam.camera_id === selectedCameraId,
  );
  const {
    edits,
    editsNow,
    newestSave,
    previewCrop,
    pressCrop,
    flushCrop,
    saveCrop,
  } = useCropSaves({ clearErrors, reportSaveError });
  const scopeOf = (
    from: typeof edits,
    of: typeof program,
    shotId: string | null,
  ) => cropScopeOf(from, of, projectPath, selectedCameraId, shotId, aspect);
  /** The crop an action changes, read when it runs and not when the panel last drew. */
  const scopeNow = () =>
    scopeOf(
      editsNow(),
      programNow(),
      pickedTarget === "camera" ? null : (selectedShotId ?? shotIdNow()),
    );

  const shotInViewId = selectedShotId ?? playheadShotId;
  const scope = scopeOf(
    edits,
    program,
    pickedTarget === "camera" ? null : shotInViewId,
  );
  const { cx, cy, zoom, whole } =
    drag?.from.cameraKey === scope.cameraKey ? drag.framing : scope.crop;
  const framing: FramingDraft = { cx, cy, zoom, whole };
  const firstFile = selectedCamera ? primaryQuickFp(selectedCamera) : null;
  const { timelines, error: previewError } = useCameraTimelines(
    firstFile !== null,
    projectPath,
    cameras,
  );
  const shownFiles = useShownFiles(timelines, pictureSec);
  const shownFile =
    (selectedCameraId && ownGet(shownFiles, selectedCameraId)?.now) ||
    firstFile;
  const sourceAspect = deriveSourceAspect(selectedCamera, shownFile);
  const sourceSize = deriveSourceSize(selectedCamera, shownFile);
  const cropBox = framingToNormalizedBox(framing, {
    targetAspect: aspect,
    sourceAspect,
  });
  const shotInView = shots.find((shot) => shot.id === shotInViewId);
  const shotFraming = shotInView && savedCropFor(shotInView.framing, aspect);
  const autoResult = scoped?.autoResult ?? null;
  const autoShown =
    autoResult?.camera_id === selectedCameraId &&
    isSameCrop(autoResult, { aspect, ...framing });

  const setSelectedCameraId = useCallback(
    (cameraId: string) => {
      if (!active) return;
      flushCrop();
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
      const expected = normalizeFocusId(cameraId);
      if (onSelectCamera && expected !== normalizedInitialCameraId) {
        setPendingCameraEcho({ projectPath, expected });
      }
      onSelectCamera?.(cameraId);
    },
    [active, flushCrop, normalizedInitialCameraId, onSelectCamera, projectPath],
  );

  const setSelectedShotId = useCallback(
    (shotId: string | null) => {
      if (!active) return;
      flushCrop();
      if (shotId) setPickedTarget("shot");
      setSelectedShotByPath((prev) => ({
        ...prev,
        [projectPath]: shotId ?? "",
      }));
      const expected = normalizeFocusId(shotId);
      if (onSelectShot && expected !== normalizedInitialShotId) {
        setPendingShotEcho({ projectPath, expected });
      }
      onSelectShot?.(shotId);
      if (shotId) showShot(shotId);
    },
    [active, flushCrop, normalizedInitialShotId, onSelectShot, projectPath],
  );

  const editFraming = (step: (cur: FramingDraft) => FramingDraft): void => {
    if (active) pressCrop(projectPath, scopeNow(), step);
  };

  const setAspect = (next: CropReframeAspect): void => {
    if (!active) return;
    flushCrop();
    setAspectByPath((prev) => ({ ...prev, [projectPath]: next }));
  };
  const nudgeCenter = (dx: number, dy: number) =>
    editFraming((cur) => stepFramingCenter(cur, dx, dy));
  const stepZoom = (deltaZoom: number) =>
    editFraming((cur) => stepFramingZoom(cur, deltaZoom));
  const resetFraming = () => editFraming(() => DEFAULT_FRAMING);
  const setWhole = (next: boolean) => {
    editFraming((cur) => ({ ...cur, whole: next }));
    flushCrop();
  };
  const setCropTarget = (target: CropTarget) => {
    flushCrop();
    setPickedTarget(target);
  };

  const clearCrop = async (shotId: string | null): Promise<void> => {
    if (!active) return;
    flushCrop();
    const at = scopeOf(editsNow(), programNow(), shotId);
    if (shotId && !at.shotId) return;
    await saveCrop(projectPath, at, at.shotId, null);
  };
  const clearCameraReframe = () => clearCrop(null);
  const clearShotReframe = async () => {
    const shotId = selectedShotId ?? shotIdNow();
    if (shotId) await clearCrop(shotId);
  };

  const showDrag = (next: CropDrag | null) => {
    dragRef.current = next;
    setDrag(next);
  };
  const startCropDrag = () => {
    if (!active) return;
    flushCrop();
    const from = scopeNow();
    showDrag({ from, framing: from.crop });
  };
  const moveCropDrag = (dx: number, dy: number) => {
    const from = dragRef.current?.from;
    if (!from) return;
    showDrag({
      from,
      framing: dragFraming(from.crop, dx, dy, {
        targetAspect: from.crop.aspect,
        sourceAspect,
      }),
    });
  };
  const endCropDrag = async (
    saveTo: "shot" | "camera" | null,
  ): Promise<void> => {
    const held = dragRef.current;
    showDrag(null);
    if (!held || !saveTo || held.from.cameraKey !== scope.cameraKey) return;
    const { from, framing: dragged } = held;
    if (isSameCrop({ ...from.crop, ...dragged }, from.crop)) return;
    if (!asWireAspect(from.crop.aspect) || !from.cameraId) {
      previewCrop(from, dragged);
      return;
    }
    await saveCrop(
      projectPath,
      from,
      saveTo === "shot" ? from.shotId : null,
      dragged,
    );
  };

  const { held, findFaces, drop } = useFaceModelAsk<CropScope>(scope.cameraKey);
  const autoReframe = async (again: boolean): Promise<void> => {
    flushCrop();
    const at = scopeNow();
    const { cameraId } = at;
    if (!cameraId) return;
    const lastCrop = newestSave(at.key);
    const lastCamera = newestSave(at.cameraKey);
    await runAction(async (path, signal) => {
      const result = await findFaces(
        () =>
          autoReframeCamera({
            projectPath: path,
            cameraId,
            shotId: at.shotId,
            aspect: at.crop.aspect,
            signal,
          }),
        at,
        again,
        signal,
      ).catch((failure: unknown) => {
        throw failure instanceof ApiError &&
          failure.code !== null &&
          failure.code in PROGRAM_REFUSAL_COPY
          ? new Error(refusalOf(failure))
          : failure;
      });
      signal.throwIfAborted();
      if (!result) return;
      const noFace = result.source === "fallback";
      patchSnapshot(path, {
        // Without a face the line goes with the crop it leaves alone.
        autoResult: noFace ? { ...result, ...at.crop } : result,
      });
      const found = toastCopy("framing.autoFound", result);
      const framing = clampFramingDraft(result);
      flushCrop();
      const now = scopeOf(editsNow(), programNow(), at.shotId);
      // A crop changed while this ran, here or in another window, is newer, so it stays. The
      // host says so too, of a change that is not here yet, and of a shot that is gone.
      const newer =
        now.shotId === at.shotId &&
        (!isSameCrop(now.crop, at.crop) ||
          newestSave(at.key) !== lastCrop ||
          newestSave(at.cameraKey) !== lastCamera);
      const nothingNew = noFace || isSameCrop(result, at.crop);
      if (!nothingNew && !newer && asWireAspect(at.crop.aspect)) {
        await saveCrop(path, at, at.shotId, framing, found);
        return;
      }
      useDawStore
        .getState()
        .announceStatus(
          newer && !nothingNew
            ? `${found} ${toastCopy("framing.newerStays")}`
            : found,
          {
            toast: false,
            tone: result.sampled_frames > 0 ? undefined : "error",
          },
        );
      if (!nothingNew && !newer) {
        previewCrop(at, framing);
      }
    });
  };
  const runAutoReframe = () => autoReframe(false);

  /** Runs the held auto-frame, unless the crop it was asked for is no longer the one shown. */
  const framesAgain = () => {
    if (!held) return;
    const at = held.request;
    const now = scopeNow();
    if (at.key === now.key && isSameCrop(at.crop, now.crop)) {
      void autoReframe(true);
    } else drop();
  };

  const captions = useReframeCaptions({
    active,
    projectPath,
    aspect,
    program,
    madeCaptionFile: scoped?.madeCaptionFile ?? null,
    runAction,
    clearErrors,
    reportSaveError,
    patchSnapshot,
  });

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy,
    error,
    cameras,
    selectedCameraId,
    shots,
    selectedShotId,
    playheadShot:
      program?.shots.find((shot) => shot.id === playheadShotId) ?? null,
    aspect,
    sourceAspect,
    framing,
    cropBox,
    dragTarget: {
      from: drag?.from.crop ?? null,
      shot:
        shots.find((shot) => shot.id === (drag?.from ?? scope).shotId) ?? null,
    },
    cropTarget: scope.shotId ? "shot" : "camera",
    setCropTarget,
    shownFile,
    previewTimeline:
      timelines && selectedCameraId !== null
        ? timelines[selectedCameraId]
        : null,
    previewError,
    wireAspectSupported: asWireAspect(aspect) !== null,
    sharpness: cropSharpness(sourceSize, framing, aspect),
    sharpness4k: cropSharpness4k(sourceSize, framing, aspect),
    shotFraming,
    autoResult: autoShown ? autoResult : null,
    faceModelAsk: held && { model: held.model, again: framesAgain },
    ...captions,
    setSelectedCameraId,
    setSelectedShotId,
    setAspect,
    nudgeCenter,
    stepZoom,
    resetFraming,
    setWhole,
    startCropDrag,
    moveCropDrag,
    endCropDrag,
    clearCameraReframe,
    clearShotReframe,
    runAutoReframe,
    refresh,
  };
}
