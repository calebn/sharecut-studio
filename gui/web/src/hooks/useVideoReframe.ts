import { useCallback, useMemo, useRef, useState } from "react";
import {
  type AutoReframeResponse,
  type CropReframeAspect,
  type RenderedCaptionsResponse,
  type VideoCameraResponse,
} from "../api";
import { playheadInShow, showShot } from "../commands/showShot";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  DocumentCommand,
  type FramingBox,
} from "../types/documentCommands.generated";
import type {
  ProgramFramingView,
  ProgramShotView,
} from "../types/project.generated";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import type { CameraTimeline } from "../video/cameraTimeline";
import {
  dropSentEdits,
  editOver,
  holdEdits,
  type LocalEdits,
  ownGet,
  queueSentEdits,
  shownEdits,
} from "../video/localEdits";
import { primaryQuickFp } from "../video/monitorHelpers";
import { pictureSec } from "../video/pictureClock";
import { shownPictureAt } from "../video/shownPicture";
import {
  announceVideoEdit,
  sendVideoEdit,
  type VideoEditReply,
} from "../video/videoEdits";
import {
  asWireAspect,
  type CropScope,
  type CropSharpness,
  cameraCropFor,
  clampFramingDraft,
  cropScope,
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
  normalizedBoxToFraming,
  normalizeFocusId,
  resolveSelectedCameraId,
  resolveSelectedShotId,
  type ShownCrop,
  savedCameraCrops,
  savedCropFor,
  shownCameraCrop,
  stepFramingCenter,
  stepFramingZoom,
  syncEchoedFocus,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { type FaceModelAsk, useFaceModelAsk } from "./useFaceModelAsk";
import { type ReframeCaptions, useReframeCaptions } from "./useReframeCaptions";
import { useReframeRequests } from "./useReframeRequests";

const programNow = () => useDawStore.getState().project?.video ?? null;
/** The Program of `path`, or null when another project is open now. */
const programOf = (path: string) =>
  useDawStore.getState().projectPath.trim() === path ? programNow() : null;

/** The shot at the playhead at this moment; a live switch has none until it is saved. */
function shotIdNow(): string | null {
  const program = programNow();
  const live = useDawStore.getState().programSession?.livePin?.pick ?? null;
  return (
    program && shownPictureAt(program, null, live, playheadInShow()).shotId
  );
}

type CropDrag = { readonly from: CropScope; readonly framing: FramingDraft };
type FramingEdits = Readonly<Record<string, LocalEdits<FramingDraft>>>;
/** One crop change to send, and the unsaved values it saves. */
type FramingSave = {
  readonly key: string;
  readonly sent: Partial<FramingDraft>;
  /** What `key` holds once this is saved, to show while it waits offline. */
  readonly values: Partial<FramingDraft>;
  /** The shot that showed a camera's crop, whose unsaved values are saved with it. */
  readonly shot?: {
    readonly key: string;
    readonly sent: Partial<FramingDraft>;
  };
  readonly done: string;
  readonly send: (path: string) => Promise<VideoEditReply>;
};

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
    readonly dragging: boolean;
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
  readonly autoApplied: boolean;
  /** Set while an auto-frame waits for the face model. */
  readonly faceModelAsk: FaceModelAsk | null;
  readonly renderedCaptions: RenderedCaptionsResponse | null;
  readonly setSelectedCameraId: (cameraId: string) => void;
  readonly setSelectedShotId: (shotId: string | null) => void;
  readonly setAspect: (aspect: CropReframeAspect) => void;
  readonly nudgeCenter: (dx: number, dy: number) => void;
  readonly stepZoom: (deltaZoom: number) => void;
  readonly setNormalizedCropBox: (box: NormalizedFrameBox) => void;
  readonly resetFraming: () => void;
  /** Speaks the crop, for a button whose own name does not say where it is now. */
  readonly announceCrop: () => void;
  readonly startCropDrag: () => void;
  /** Moves the crop from where the drag began, in shares of the picture. */
  readonly moveCropDrag: (dx: number, dy: number) => void;
  /** Saves the dragged crop to the shot it began on, or the camera; null puts it back. */
  readonly endCropDrag: (saveTo: "shot" | "camera" | null) => Promise<void>;
  readonly saveCameraReframe: () => Promise<void>;
  readonly clearCameraReframe: () => Promise<void>;
  readonly saveShotReframe: () => Promise<void>;
  readonly clearShotReframe: () => Promise<void>;
  readonly runAutoReframe: (applyToCamera: boolean) => Promise<void>;
  readonly refresh: () => Promise<void>;
};

/**
 * Host-only state for Video Reframe & Captions (`VID-10` Slice 4):
 * project cameras, framing and caption edits over what the Program holds, the
 * document commands that save them, auto framing and caption rendering, with full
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
  const [framingEdits, setFramingEdits] = useState<FramingEdits>({});
  const framingEditsRef = useRef(framingEdits);
  const dragRef = useRef<CropDrag | null>(null);
  const [drag, setDrag] = useState<CropDrag | null>(null);
  /** The newest save sent for each crop; an older one that ends later changes nothing on screen. */
  const newestSaveRef = useRef(new Map<string, FramingSave>());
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
    setError,
    setDragError,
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
  const changeFraming = (change: (prev: FramingEdits) => FramingEdits) => {
    framingEditsRef.current = change(framingEditsRef.current);
    setFramingEdits(framingEditsRef.current);
  };
  const scopeOf = (
    edits: FramingEdits,
    of: typeof program,
    shotId: string | null,
  ) =>
    cropScope(
      edits,
      of,
      projectPath,
      selectedCameraId,
      of?.shots.find(
        (shot) => shot.id === shotId && shot.cam === selectedCameraId,
      ) ?? null,
      aspect,
    );
  /** The crop an action changes, read when it runs and not when the panel last drew. */
  const scopeNow = () =>
    scopeOf(
      framingEditsRef.current,
      programNow(),
      selectedShotId ?? shotIdNow(),
    );

  const scope = scopeOf(
    framingEdits,
    program,
    selectedShotId ?? playheadShotId,
  );
  const { cx, cy, zoom } =
    drag?.from.cameraKey === scope.cameraKey ? drag.framing : scope.crop;
  const framing: FramingDraft = { cx, cy, zoom };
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
  const shotInView = shots.find((shot) => shot.id === scope.shotId);
  const shotFraming = shotInView && savedCropFor(shotInView.framing, aspect);
  const autoResult = scoped?.autoResult ?? null;
  const cameraCrops = savedCameraCrops(program, selectedCameraId);
  const savedFraming = savedCropFor(cameraCrops, aspect);
  // On a shot with its own crop, an applied auto frame shows only in the camera's.
  const autoShown =
    autoResult?.camera_id === selectedCameraId &&
    (isSameCrop(autoResult, { aspect, ...framing }) ||
      (scope.own && isSameCrop(autoResult, scope.cameraCrop)));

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

  const setSelectedShotId = useCallback(
    (shotId: string | null) => {
      if (!active) return;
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
    [active, normalizedInitialShotId, onSelectShot, projectPath],
  );

  const editFraming = (
    change: (cur: FramingDraft) => Partial<FramingDraft>,
  ): void => {
    if (!active) return;
    const now = programNow();
    const shotId = selectedShotId ?? shotIdNow();
    changeFraming((prev) => {
      const { key, saved } = scopeOf(prev, now, shotId);
      return editOver(prev, key, now, saved, change);
    });
  };

  const setAspect = (next: CropReframeAspect): void => {
    if (!active) return;
    setAspectByPath((prev) => ({ ...prev, [projectPath]: next }));
  };
  const nudgeCenter = (dx: number, dy: number) =>
    editFraming((cur) => stepFramingCenter(cur, dx, dy));
  const stepZoom = (deltaZoom: number) =>
    editFraming((cur) => stepFramingZoom(cur, deltaZoom));
  const setNormalizedCropBox = (box: NormalizedFrameBox) =>
    editFraming(() =>
      normalizedBoxToFraming(box, { targetAspect: aspect, sourceAspect }),
    );
  const resetFraming = () => editFraming(() => DEFAULT_FRAMING);
  const announceCrop = () => {
    const { cx, cy, zoom } = scopeNow().crop;
    useDawStore
      .getState()
      .announceStatus(toastCopy("framing.crop", cx, cy, zoom), {
        toast: false,
      });
  };

  /**
   * Sends one crop change at once. The document queue keeps these in order, keeps
   * them when the window closes, and Undo waits for them.
   */
  const sendFraming = async (
    path: string,
    save: FramingSave,
  ): Promise<void> => {
    const newest = newestSaveRef.current;
    newest.set(save.key, save);
    let reply: VideoEditReply;
    try {
      reply = await save.send(path);
    } catch (failure: unknown) {
      if (newest.get(save.key) !== save) return;
      throw failure;
    }
    const over = programOf(path);
    changeFraming((prev) => {
      const left = save.shot
        ? dropSentEdits(prev, save.shot.key, save.shot.sent)
        : prev;
      if (newest.get(save.key) !== save) return left;
      return reply.queued && over
        ? queueSentEdits(left, save.key, save.sent, {
            values: save.values,
            over,
          })
        : dropSentEdits(left, save.key, save.sent);
    });
    if (over) {
      announceVideoEdit(reply, {
        done: save.done,
        queued: toastCopy("framing.queued"),
      });
    }
  };

  /** Saves the camera's crop for one aspect, or clears it. `at` is the crop on screen. */
  const cameraSave = (
    at: CropScope,
    camera_id: string,
    aspect: FramingBox["aspect"],
    framing: FramingDraft | null,
    edits = framingEditsRef.current,
  ): FramingSave => {
    const now = programNow();
    const others = savedCameraCrops(now, camera_id).filter(
      (box) => box.aspect !== aspect,
    );
    const { cx, cy, zoom } = shownCameraCrop(
      framing ?? cameraCropFor(others, aspect),
      aspect,
    );
    return {
      key: at.cameraKey,
      sent: shownEdits(edits, at.cameraKey, now),
      values: { cx, cy, zoom },
      // A shot with its own crop does not take the camera's, so its changes stay unsaved.
      ...(at.own
        ? {}
        : { shot: { key: at.key, sent: shownEdits(edits, at.key, now) } }),
      done: toastCopy(
        framing ? "framing.cameraSaved" : "framing.cameraCleared",
      ),
      send: (path) =>
        sendVideoEdit(
          path,
          DocumentCommand.SetCameraFraming,
          framing
            ? { camera_id, framing: { aspect, cx, cy, zoom } }
            : { camera_id, clear: aspect },
        ),
    };
  };

  /** Saves the shot's crop for one aspect, or clears it with `framing` null. */
  const shotSave = (
    at: CropScope,
    shot_id: string,
    aspect: FramingBox["aspect"],
    framing: FramingDraft | null,
  ): FramingSave => {
    const { cx, cy, zoom } = framing ?? at.cameraCrop;
    const sent = shownEdits(framingEditsRef.current, at.key, programNow());
    return {
      key: at.key,
      sent,
      values: { cx, cy, zoom },
      done: toastCopy(framing ? "framing.shotSaved" : "framing.shotCleared"),
      send: (path) =>
        sendVideoEdit(path, DocumentCommand.SetShotFraming, {
          shot_id,
          ...(framing
            ? { framing: { aspect, cx, cy, zoom } }
            : { clear: aspect }),
        }),
    };
  };

  const saveCameraReframe = async (): Promise<void> => {
    const at = scopeNow();
    const aspect = asWireAspect(at.crop.aspect);
    if (!aspect || !at.cameraId) return;
    const save = cameraSave(at, at.cameraId, aspect, at.crop);
    await runAction((path) => sendFraming(path, save));
  };
  const clearCameraReframe = async (): Promise<void> => {
    const at = scopeNow();
    const aspect = asWireAspect(at.crop.aspect);
    if (!aspect || !at.cameraId) return;
    const save = cameraSave(at, at.cameraId, aspect, null);
    await runAction((path) => sendFraming(path, save));
  };
  const sendShot = async (clear: boolean): Promise<void> => {
    const at = scopeNow();
    const aspect = asWireAspect(at.crop.aspect);
    if (!aspect || !at.shotId) return;
    const save = shotSave(at, at.shotId, aspect, clear ? null : at.crop);
    await runAction((path) => sendFraming(path, save));
  };
  const saveShotReframe = () => sendShot(false);
  const clearShotReframe = () => sendShot(true);

  const showDrag = (next: CropDrag | null) => {
    dragRef.current = next;
    setDrag(next);
  };
  const startCropDrag = () => {
    const from = scopeNow();
    if (active) showDrag({ from, framing: from.crop });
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
  /** What the project holds now for the crop `at`, which may have changed since. */
  const savedNow = (at: CropScope): ShownCrop => {
    const now = programNow();
    const shot = now?.shots.find((row) => row.id === at.shotId) ?? null;
    return cropScope(
      framingEditsRef.current,
      now,
      projectPath,
      at.cameraId,
      shot,
      at.crop.aspect,
    ).saved;
  };
  const endCropDrag = async (
    saveTo: "shot" | "camera" | null,
  ): Promise<void> => {
    const held = dragRef.current;
    showDrag(null);
    if (!held || !saveTo || held.from.cameraKey !== scope.cameraKey) return;
    const { from, framing: dragged } = held;
    if (isSameCrop({ ...from.crop, ...dragged }, from.crop)) return;
    const aspect = asWireAspect(from.crop.aspect);
    if (!aspect || !from.cameraId) {
      changeFraming((prev) =>
        editOver(prev, from.key, programNow(), from.saved, () => dragged),
      );
      return;
    }
    const shotId = saveTo === "shot" ? from.shotId : null;
    if (shotId || !from.own) {
      changeFraming((prev) => holdEdits(prev, from.key, dragged));
    }
    setError(null);
    setDragError(null);
    try {
      await sendFraming(
        projectPath,
        shotId
          ? shotSave(from, shotId, aspect, dragged)
          : cameraSave(from, from.cameraId, aspect, dragged),
      );
    } catch (failure: unknown) {
      setDragError({ projectPath, message: errorMessage(failure) });
      if (!programOf(projectPath)) return;
      // The shot went back to its own crop, so show the one the camera did not get.
      const lost = !shotId && from.own;
      changeFraming((prev) =>
        editOver(prev, from.key, programNow(), savedNow(from), (cur) =>
          lost && isSameCrop({ ...from.crop, ...cur }, from.crop)
            ? dragged
            : {},
        ),
      );
    }
  };

  const { held, findFaces, drop } = useFaceModelAsk<{
    readonly applyToCamera: boolean;
    readonly at: CropScope;
  }>(scope.cameraKey);
  const autoReframe = async (
    applyToCamera: boolean,
    again: boolean,
  ): Promise<void> => {
    const at = scopeNow();
    const cameraId = at.cameraId;
    const aspect = asWireAspect(at.crop.aspect);
    if (!cameraId || (applyToCamera && !aspect)) return;
    const edits = framingEditsRef.current;
    const newest = newestSaveRef.current;
    const lastShot = newest.get(at.key);
    const lastCamera = newest.get(at.cameraKey);
    await runAction(async (path, signal) => {
      const result = await findFaces(
        {
          projectPath: path,
          cameraId,
          shotId: applyToCamera ? null : at.shotId,
          aspect: at.crop.aspect,
          signal,
        },
        { applyToCamera, at },
        again,
      );
      signal.throwIfAborted();
      if (!result) return;
      const noFace = result.source === "fallback";
      patchSnapshot(path, {
        // Without a face the line goes with the crop it leaves alone.
        autoResult: noFace ? { ...result, ...at.crop } : result,
      });
      useDawStore
        .getState()
        .announceStatus(toastCopy("framing.autoFound", result), {
          toast: false,
          tone: result.sampled_frames > 0 ? undefined : "error",
        });
      if (noFace) return;
      const framing = clampFramingDraft(result);
      // A crop dragged while this ran is newer, so it stays.
      if (newest.get(at.cameraKey) !== lastCamera) return;
      if (applyToCamera && aspect) {
        await sendFraming(
          path,
          cameraSave(at, cameraId, aspect, framing, edits),
        );
      } else if (newest.get(at.key) === lastShot) {
        changeFraming((prev) =>
          editOver(prev, at.key, programNow(), savedNow(at), () => framing),
        );
      }
    });
  };

  const runAutoReframe = (applyToCamera: boolean) =>
    autoReframe(applyToCamera, false);

  /** Runs the held auto-frame, unless the crop it was asked for is no longer the one shown. */
  const framesAgain = () => {
    if (!held) return;
    const { applyToCamera, at } = held.request;
    const now = scopeNow();
    // A shot without its own crop shows the camera's, or a change of it not saved yet.
    const asked = applyToCamera
      ? isSameCrop(at.cameraCrop, now.cameraCrop) &&
        (now.own || isSameCrop(at.own ? at.cameraCrop : at.crop, now.crop))
      : at.key === now.key && isSameCrop(at.crop, now.crop);
    if (asked) void autoReframe(applyToCamera, true);
    else drop();
  };

  const captions = useReframeCaptions({
    active,
    projectPath,
    aspect,
    program,
    runAction,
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
      dragging: drag !== null,
      shot:
        shots.find((shot) => shot.id === (drag?.from ?? scope).shotId) ?? null,
    },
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
    autoApplied:
      autoShown &&
      autoResult.source !== "fallback" &&
      savedFraming !== null &&
      isSameCrop(autoResult, shownCameraCrop(savedFraming, aspect)),
    faceModelAsk: held && { model: held.model, again: framesAgain },
    ...captions,
    renderedCaptions: scoped?.renderedCaptions ?? null,
    setSelectedCameraId,
    setSelectedShotId,
    setAspect,
    nudgeCenter,
    stepZoom,
    setNormalizedCropBox,
    resetFraming,
    announceCrop,
    startCropDrag,
    moveCropDrag,
    endCropDrag,
    saveCameraReframe,
    clearCameraReframe,
    saveShotReframe,
    clearShotReframe,
    runAutoReframe,
    refresh,
  };
}
