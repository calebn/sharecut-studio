import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AutoReframeResponse,
  autoReframeCamera,
  type CaptionFormat,
  type CropReframeAspect,
  fetchVideoCameras,
  type RenderedCaptionsResponse,
  renderVideoCaptions,
  type VideoCameraResponse,
} from "../api";
import { playheadInShow, showShot } from "../commands/showShot";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  DocumentCommand,
  type FramingBox,
  type SetCaptionsPayload,
} from "../types/documentCommands.generated";
import type {
  ProgramCaptionsView,
  ProgramFramingView,
  ProgramShotView,
} from "../types/project.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import type { CameraTimeline } from "../video/cameraTimeline";
import { primaryQuickFp } from "../video/monitorHelpers";
import { shownPictureAt } from "../video/shownPicture";
import {
  announceVideoEdit,
  sendVideoEdit,
  type VideoEditReply,
} from "../video/videoEdits";
import {
  asWireAspect,
  buildCameraLoadSnapshot,
  type CaptionRenderOptions,
  type CaptionSettingsDraft,
  type CaptionsDraft,
  type CropScope,
  type CropSharpness,
  clampFramingDraft,
  clampNextCaptionLines,
  clampNormalizedFrameBox,
  cropScope,
  cropSharpness,
  DEFAULT_CAPTION_RENDER,
  DEFAULT_FRAMING,
  deriveSourceAspect,
  deriveSourceSize,
  dragFraming,
  dropSentEdits,
  editOver,
  type FramingDraft,
  framingToNormalizedBox,
  holdEdits,
  isSameCrop,
  type LocalEdits,
  MAX_CAPTION_LINES,
  MAX_ZOOM,
  MIN_CAPTION_LINES,
  MIN_ZOOM,
  type NormalizedFrameBox,
  normalizedBoxToFraming,
  normalizeFocusId,
  ownGet,
  queueSentEdits,
  type ReframeSnapshot,
  resolveAppliedAutoBox,
  resolveSelectedCameraId,
  resolveSelectedShotId,
  type ShownCrop,
  savedCameraFraming,
  savedShotFraming,
  shownCameraCrop,
  shownCaptionSettings,
  shownEdits,
  stepFramingCenter,
  stepFramingZoom,
  syncEchoedFocus,
} from "../video/videoReframeMath";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";
import { useProjectMutation } from "./useProjectMutation";

export {
  type CaptionsDraft,
  clampFramingDraft,
  clampNormalizedFrameBox,
  deriveSourceAspect,
  type FramingDraft,
  framingToNormalizedBox,
  MAX_CAPTION_LINES,
  MAX_ZOOM,
  MIN_CAPTION_LINES,
  MIN_ZOOM,
  type NormalizedFrameBox,
};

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
type FramingEdits = Readonly<Record<string, LocalEdits<ShownCrop>>>;
/** One crop change to send, and the unsaved values it saves. */
type FramingSave = {
  readonly key: string;
  readonly sent: Partial<ShownCrop>;
  /** What `key` holds once this is saved, to show while it waits offline. */
  readonly values: Partial<ShownCrop>;
  /** The shot that showed a camera's crop, whose unsaved values are saved with it. */
  readonly shot?: { readonly key: string; readonly sent: Partial<ShownCrop> };
  readonly done: string;
  readonly send: (path: string) => Promise<VideoEditReply>;
};

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

export type UseVideoReframeOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string | null) => void;
};

export type VideoReframeModel = {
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
  /** The shot's own crop for this aspect; undefined without a shot of this camera to frame. */
  readonly shotFraming: ProgramFramingView | null | undefined;
  /** The auto-frame result, while the shot or its camera still has the crop it gave. */
  readonly autoResult: AutoReframeResponse | null;
  readonly autoApplied: boolean;
  readonly captions: CaptionsDraft;
  readonly savedCaptions: ProgramCaptionsView | null;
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
  readonly setCaptionsEnabled: (enabled: boolean) => void;
  readonly setCaptionsStyleId: (styleId: string) => void;
  readonly stepCaptionsMaxLines: (delta: number) => void;
  readonly setCaptionsFormat: (fmt: CaptionFormat) => void;
  readonly setHighlightActiveWord: (highlight: boolean) => void;
  readonly saveCaptionsConfig: () => Promise<void>;
  readonly renderCaptions: () => Promise<void>;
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

  const [snapshot, setSnapshot] = useState<ReframeSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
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
  const [framingEdits, setFramingEdits] = useState<FramingEdits>({});
  const framingEditsRef = useRef(framingEdits);
  const [captionEdits, setCaptionEdits] = useState<
    Readonly<Record<string, LocalEdits<CaptionSettingsDraft>>>
  >({});
  const [captionRenderByPath, setCaptionRenderByPath] = useState<
    Readonly<Record<string, CaptionRenderOptions>>
  >({});
  const dragRef = useRef<CropDrag | null>(null);
  const [drag, setDrag] = useState<CropDrag | null>(null);
  /** The newest save sent for each crop; an older one that ends later changes nothing on screen. */
  const newestSaveRef = useRef(new Map<string, FramingSave>());
  const [dragError, setDragError] = useState<{
    readonly projectPath: string;
    readonly message: string;
  } | null>(null);
  const program = useDaw((s) => s.project?.video ?? null);
  const playheadShotId =
    useShownPicture(program, null, playheadInShow)?.shotId ?? null;

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-reframe");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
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

  const patchSnapshot = useCallback(
    (targetPath: string, patch: Partial<ReframeSnapshot>) =>
      setSnapshot((prev) =>
        prev && prev.projectPath === targetPath ? { ...prev, ...patch } : prev,
      ),
    [],
  );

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

  const runCameraLoad = useCallback(
    async (targetPath: string): Promise<void> => {
      loadControllerRef.current?.abort();
      const controller = new AbortController();
      loadControllerRef.current = controller;
      requestIdRef.current += 1;
      const requestId = requestIdRef.current;

      const isCurrent = () =>
        mountedRef.current &&
        requestIdRef.current === requestId &&
        !controller.signal.aborted &&
        projectPathRef.current === targetPath;

      try {
        const camResp = await fetchVideoCameras(targetPath, controller.signal);
        if (!isCurrent()) return;
        setSnapshot((prev) =>
          buildCameraLoadSnapshot(prev, targetPath, camResp),
        );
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
    },
    [setError],
  );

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
    void runCameraLoad(projectPath);
    return () => {
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
    };
  }, [active, projectPath, runCameraLoad]);

  const refresh = useCallback(async (): Promise<void> => {
    if (!active) return;
    setLoadingPath(projectPath);
    await runCameraLoad(projectPath);
  }, [active, projectPath, runCameraLoad]);

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  const loading =
    active &&
    (loadingPath === projectPath ||
      (scoped === null && errorOwner !== projectPath));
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
  const { aspect, ...framing }: ShownCrop = {
    ...scope.crop,
    ...(drag?.from.cameraKey === scope.cameraKey
      ? { aspect: drag.from.crop.aspect, ...drag.framing }
      : {}),
  };
  const firstFile = selectedCamera ? primaryQuickFp(selectedCamera) : null;
  const { timelines, error: previewError } = useCameraTimelines(
    firstFile !== null,
    projectPath,
    cameras,
  );
  const shownFiles = useShownFiles(timelines, playheadInShow);
  const shownFile =
    (selectedCameraId && ownGet(shownFiles, selectedCameraId)) || firstFile;
  const sourceAspect = deriveSourceAspect(selectedCamera, shownFile);
  const cropBox = framingToNormalizedBox(framing, {
    targetAspect: aspect,
    sourceAspect,
  });
  const shotInView = shots.find((shot) => shot.id === scope.shotId);
  const shotFraming = shotInView && savedShotFraming(shotInView, aspect);
  const autoResult = scoped?.autoResult ?? null;
  const savedFraming = savedCameraFraming(program, selectedCameraId);
  // On a shot with its own crop, an applied auto frame shows only in the camera's.
  const autoShown =
    autoResult?.camera_id === selectedCameraId &&
    (isSameCrop(autoResult, { aspect, ...framing }) ||
      (scope.own && isSameCrop(autoResult, scope.cameraCrop)));

  const savedCaptions = program?.captions ?? null;
  const captionRender =
    ownGet(captionRenderByPath, projectPath) ?? DEFAULT_CAPTION_RENDER;
  const captions: CaptionsDraft = {
    ...shownCaptionSettings(savedCaptions),
    ...shownEdits(captionEdits, projectPath, program),
    ...captionRender,
  };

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
    change: (cur: ShownCrop) => Partial<FramingDraft>,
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
    const now = programNow();
    changeFraming((prev) => {
      const { key, saved } = scopeOf(prev, now, null);
      return editOver(prev, key, now, saved, () => ({ aspect: next }));
    });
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

  const editCaptions = useCallback(
    (
      change: (cur: CaptionSettingsDraft) => Partial<CaptionSettingsDraft>,
    ): void => {
      if (!active) return;
      setCaptionEdits((prev) =>
        editOver(
          prev,
          projectPath,
          program,
          shownCaptionSettings(savedCaptions),
          change,
        ),
      );
    },
    [active, program, projectPath, savedCaptions],
  );
  const setCaptionsEnabled = useCallback(
    (enabled: boolean) => editCaptions(() => ({ enabled })),
    [editCaptions],
  );
  const setCaptionsStyleId = useCallback(
    (styleId: string) => editCaptions(() => ({ styleId })),
    [editCaptions],
  );
  const stepCaptionsMaxLines = useCallback(
    (delta: number) => {
      if (!Number.isFinite(delta)) return;
      editCaptions((cur) => ({
        maxLines: clampNextCaptionLines(cur.maxLines, delta),
      }));
    },
    [editCaptions],
  );

  const updateCaptionRender = useCallback(
    (patch: Partial<CaptionRenderOptions>) => {
      if (!active) return;
      setCaptionRenderByPath((prev) => ({
        ...prev,
        [projectPath]: {
          ...(ownGet(prev, projectPath) ?? DEFAULT_CAPTION_RENDER),
          ...patch,
        },
      }));
    },
    [active, projectPath],
  );
  const setCaptionsFormat = useCallback(
    (fmt: CaptionFormat) => updateCaptionRender({ fmt }),
    [updateCaptionRender],
  );
  const setHighlightActiveWord = useCallback(
    (highlightActiveWord: boolean) =>
      updateCaptionRender({ highlightActiveWord }),
    [updateCaptionRender],
  );

  const runAction = useCallback(
    async <T>(
      action: (targetPath: string, signal: AbortSignal) => Promise<T>,
      onSuccess?: (targetPath: string, result: T) => void,
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(projectPath);
      setDragError(null);
      const targetPath = projectPath;
      try {
        let settledNormally = true;
        const outcome = await runMutation(async () => {
          try {
            const result = await action(targetPath, controller.signal);
            if (
              mountedRef.current &&
              !controller.signal.aborted &&
              projectPathRef.current === targetPath
            ) {
              onSuccess?.(targetPath, result);
            }
            return result;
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
          setBusyPath((prev) => (prev === targetPath ? null : prev));
        }
      }
    },
    [active, projectPath, runMutation],
  );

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

  /** Saves the camera's crop, or clears it. `at` is the crop on screen. */
  const cameraSave = (
    at: CropScope,
    camera_id: string,
    framing: FramingBox | null,
    edits = framingEditsRef.current,
  ): FramingSave => {
    const now = programNow();
    return {
      key: at.cameraKey,
      sent: shownEdits(edits, at.cameraKey, now),
      values: shownCameraCrop(framing && { ...DEFAULT_FRAMING, ...framing }),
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
          framing ? { camera_id, framing } : { camera_id, clear: true },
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
    const save = cameraSave(at, at.cameraId, { ...at.crop, aspect });
    await runAction((path) => sendFraming(path, save));
  };
  const clearCameraReframe = async (): Promise<void> => {
    const at = scopeNow();
    if (!at.cameraId) return;
    const save = cameraSave(at, at.cameraId, null);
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
          : cameraSave(from, from.cameraId, { ...dragged, aspect }),
      );
    } catch (failure: unknown) {
      setDragError({ projectPath, message: errorMessage(failure) });
      if (!programOf(projectPath)) return;
      // The shot went back to its own crop, so show the one the camera did not get.
      const lost = !shotId && from.own;
      changeFraming((prev) =>
        editOver(prev, from.key, programNow(), savedNow(from), (cur) =>
          lost && isSameCrop(cur, from.crop) ? dragged : {},
        ),
      );
    }
  };

  const runAutoReframe = async (applyToCamera: boolean): Promise<void> => {
    const at = scopeNow();
    const cameraId = at.cameraId;
    if (!cameraId || (applyToCamera && !asWireAspect(at.crop.aspect))) return;
    const edits = framingEditsRef.current;
    const newest = newestSaveRef.current;
    const lastShot = newest.get(at.key);
    const lastCamera = newest.get(at.cameraKey);
    await runAction(async (path, signal) => {
      const result = await autoReframeCamera({
        projectPath: path,
        cameraId,
        aspect: at.crop.aspect,
        signal,
      });
      signal.throwIfAborted();
      patchSnapshot(path, { autoResult: result });
      useDawStore
        .getState()
        .announceStatus(toastCopy("framing.autoFound", result), {
          toast: false,
        });
      const { framing, box } = resolveAppliedAutoBox(
        result,
        asWireAspect(at.crop.aspect),
      );
      // A crop dragged while this ran is newer, so it stays.
      if (newest.get(at.cameraKey) !== lastCamera) return;
      if (applyToCamera) {
        await sendFraming(path, cameraSave(at, cameraId, box, edits));
      } else if (newest.get(at.key) === lastShot) {
        changeFraming((prev) =>
          editOver(prev, at.key, programNow(), savedNow(at), () => framing),
        );
      }
    });
  };

  const saveCaptionsConfig = async (): Promise<void> => {
    const sent = shownEdits(captionEdits, projectPath, program);
    const payload: SetCaptionsPayload = {
      ...("enabled" in sent ? { enabled: sent.enabled } : {}),
      ...("styleId" in sent ? { style_id: sent.styleId } : {}),
      ...("maxLines" in sent ? { max_lines: sent.maxLines } : {}),
    };
    if (Object.keys(payload).length === 0) return;
    await runAction(
      (targetPath) =>
        sendVideoEdit(targetPath, DocumentCommand.SetCaptions, payload),
      (targetPath, reply) => {
        const over = programNow();
        setCaptionEdits((prev) =>
          reply.queued && over
            ? queueSentEdits(prev, targetPath, sent, { values: sent, over })
            : dropSentEdits(prev, targetPath, sent),
        );
        announceVideoEdit(reply, {
          done: toastCopy("captions.saved"),
          queued: toastCopy("captions.queued"),
        });
      },
    );
  };

  const renderCaptions = useCallback(async () => {
    await runAction(
      (targetPath, signal) =>
        renderVideoCaptions({
          projectPath: targetPath,
          fmt: captions.fmt,
          aspect,
          highlightActiveWord: captions.highlightActiveWord,
          signal,
        }),
      (targetPath, rendered) =>
        patchSnapshot(targetPath, { renderedCaptions: rendered }),
    );
  }, [
    aspect,
    captions.fmt,
    captions.highlightActiveWord,
    patchSnapshot,
    runAction,
  ]);

  return {
    visible: Boolean(scoped?.visible),
    loading,
    busy: active && busyPath === projectPath,
    error: active
      ? ((errorOwner === projectPath ? error : null) ??
        (dragError?.projectPath === projectPath ? dragError.message : null))
      : null,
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
    sharpness: cropSharpness(
      deriveSourceSize(selectedCamera, shownFile),
      framing,
      aspect,
    ),
    shotFraming,
    autoResult: autoShown ? autoResult : null,
    autoApplied:
      autoShown &&
      savedFraming !== null &&
      isSameCrop(autoResult, shownCameraCrop(savedFraming)),
    captions,
    savedCaptions,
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
    setCaptionsEnabled,
    setCaptionsStyleId,
    stepCaptionsMaxLines,
    setCaptionsFormat,
    setHighlightActiveWord,
    saveCaptionsConfig,
    renderCaptions,
    refresh,
  };
}
