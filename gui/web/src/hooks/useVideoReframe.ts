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
import { showShot } from "../commands/showShot";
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
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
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
const readPlayheadSec = () => useDawStore.getState().playheadSec;

/** The shot at the playhead at this moment; a live switch has none until it is saved. */
function shotIdNow(): string | null {
  const program = programNow();
  const live = useDawStore.getState().programSession?.livePin?.pick ?? null;
  return (
    program && shownPictureAt(program, null, live, readPlayheadSec()).shotId
  );
}

type CropDrag = { readonly from: CropScope; readonly framing: FramingDraft };
type FramingEdits = Readonly<Record<string, LocalEdits<ShownCrop>>>;
/** Runs one save and gives its error message, or null without one. */
type RunSave = <T>(
  action: (targetPath: string, signal: AbortSignal) => Promise<T>,
  onSuccess: (targetPath: string, result: T) => void,
  target?: string,
) => Promise<string | null>;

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
  /** The last auto-frame result, whatever the crop is now. */
  readonly lastAutoResult: AutoReframeResponse | null;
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
  /** The last drag released on each crop, until its own save starts. */
  const waitingDragsRef = useRef(
    new Map<string, () => Promise<string | null>>(),
  );
  const program = useDaw((s) => s.project?.video ?? null);
  const playheadShotId =
    useShownPicture(program, null, readPlayheadSec)?.shotId ?? null;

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
  const shownFiles = useShownFiles(timelines, readPlayheadSec);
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

  const runSave: RunSave = useCallback(
    async (action, onSuccess) => {
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(projectPath);
      const targetPath = projectPath;
      let failed: string | null = null;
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
              onSuccess(targetPath, result);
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
            failed = errorMessage(failure);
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
      return failed;
    },
    [projectPath, runMutation],
  );

  /** Sends the waiting drags in turn. `lost`, an edit not saved before them, keeps its error. */
  const sendWaitingDrags = useCallback(
    async (lost: { target?: string; message: string } | null = null) => {
      let failed: string | null = lost?.message ?? null;
      for (const [target, send] of waitingDragsRef.current) {
        if (mutationControllerRef.current !== null) return;
        waitingDragsRef.current.delete(target);
        failed = await send();
        if (failed !== null) lost = { target, message: failed };
        else if (lost?.target === target) lost = null;
      }
      if (lost && failed === null) {
        setErrorOwner(projectPath);
        setError(lost.message);
      }
    },
    [projectPath, setError],
  );

  const runAction: RunSave = useCallback(
    async (action, onSuccess, target) => {
      if (!active || mutationControllerRef.current !== null) return null;
      const failed = await runSave(action, onSuccess);
      await sendWaitingDrags(
        failed === null ? null : { target, message: failed },
      );
      return failed;
    },
    [active, runSave, sendWaitingDrags],
  );

  /**
   * Saves the camera's crop, or clears it, and lets go of the local edits it sent.
   * `at` is the crop on screen, with `edits` as they are when it is sent.
   */
  const sendCameraFraming = async (
    at: CropScope,
    edits: FramingEdits,
    computeBox: (
      targetPath: string,
      signal: AbortSignal,
    ) => Promise<FramingBox | null>,
    run = runAction,
  ): Promise<string | null> => {
    const camera_id = at.cameraId;
    if (!camera_id) return null;
    const sent = shownEdits(edits, at.cameraKey, programNow());
    // A shot with its own crop does not take the camera's, so its changes stay unsaved.
    const sentHere = at.own ? {} : shownEdits(edits, at.key, programNow());
    return run(
      async (targetPath, signal) => {
        const framing = await computeBox(targetPath, signal);
        signal.throwIfAborted();
        const reply = await sendVideoEdit(
          targetPath,
          DocumentCommand.SetCameraFraming,
          framing ? { camera_id, framing } : { camera_id, clear: true },
        );
        return { framing, reply };
      },
      (_targetPath, { framing, reply }) => {
        const values = shownCameraCrop(
          framing && { ...DEFAULT_FRAMING, ...framing },
        );
        const over = programNow();
        changeFraming((prev) => {
          const left = at.own ? prev : dropSentEdits(prev, at.key, sentHere);
          return reply.queued && over
            ? queueSentEdits(left, at.cameraKey, sent, { values, over })
            : dropSentEdits(left, at.cameraKey, sent);
        });
        announceVideoEdit(reply, {
          done: toastCopy(
            framing ? "framing.cameraSaved" : "framing.cameraCleared",
          ),
          queued: toastCopy("framing.queued"),
        });
      },
      at.cameraKey,
    );
  };

  const saveCameraReframe = async (): Promise<void> => {
    const at = scopeNow();
    const wire = asWireAspect(at.crop.aspect);
    if (wire) {
      await sendCameraFraming(at, framingEditsRef.current, async () => ({
        ...at.crop,
        aspect: wire,
      }));
    }
  };
  const clearCameraReframe = async (): Promise<void> => {
    const edits = framingEditsRef.current;
    await sendCameraFraming(scopeNow(), edits, async () => null);
  };

  /** Saves the shot's crop for one aspect, or clears it with `framing` null. */
  const sendShotFraming = async (
    at: CropScope,
    edits: FramingEdits,
    framing: FramingDraft | null,
    run = runAction,
  ): Promise<string | null> => {
    const wire = asWireAspect(at.crop.aspect);
    const shot_id = at.shotId;
    if (!wire || !shot_id) return null;
    const sent = shownEdits(edits, at.key, programNow());
    const { cx, cy, zoom } = framing ?? at.cameraCrop;
    return run(
      (targetPath) =>
        sendVideoEdit(targetPath, DocumentCommand.SetShotFraming, {
          shot_id,
          ...(framing
            ? { framing: { aspect: wire, cx, cy, zoom } }
            : { clear: wire }),
        }),
      (_targetPath, reply) => {
        const over = programNow();
        changeFraming((prev) =>
          reply.queued && over
            ? queueSentEdits(prev, at.key, sent, {
                values: { cx, cy, zoom },
                over,
              })
            : dropSentEdits(prev, at.key, sent),
        );
        announceVideoEdit(reply, {
          done: toastCopy(
            framing ? "framing.shotSaved" : "framing.shotCleared",
          ),
          queued: toastCopy("framing.queued"),
        });
      },
      at.key,
    );
  };
  const saveShotReframe = async (): Promise<void> => {
    const at = scopeNow();
    await sendShotFraming(at, framingEditsRef.current, at.crop);
  };
  const clearShotReframe = async (): Promise<void> => {
    await sendShotFraming(scopeNow(), framingEditsRef.current, null);
  };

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
  /** `at` again, with what the project and the edits hold now. */
  const readAgain = (at: CropScope, shotId = at.shotId) => {
    const now = programNow();
    const shot = now?.shots.find((row) => row.id === shotId) ?? null;
    return cropScope(
      framingEditsRef.current,
      now,
      projectPath,
      at.cameraId,
      shot,
      at.crop.aspect,
    );
  };
  /** Sends a released drag, unless the project already has that crop. */
  const saveDrag = async (
    { from, framing: dragged }: CropDrag,
    edits: FramingEdits,
    toCamera: boolean,
    wire: FramingBox["aspect"],
  ): Promise<string | null> => {
    const box = { ...dragged, aspect: wire };
    const { held } = readAgain(from, toCamera ? null : from.shotId);
    const differs = !isSameCrop(box, held);
    let failed: string | null = null;
    if (differs) {
      failed = toCamera
        ? await sendCameraFraming(from, edits, async () => box, runSave)
        : await sendShotFraming(from, edits, dragged, runSave);
    }
    if (differs && failed === null) return null;
    // The shot went back to its own crop, so show the one the camera did not get.
    const lost =
      failed !== null &&
      toCamera &&
      from.own &&
      !waitingDragsRef.current.has(from.cameraKey);
    changeFraming((prev) =>
      editOver(prev, from.key, programNow(), readAgain(from).saved, (cur) =>
        lost && isSameCrop(cur, from.crop) ? dragged : {},
      ),
    );
    return failed;
  };
  const endCropDrag = async (
    saveTo: "shot" | "camera" | null,
  ): Promise<void> => {
    const held = dragRef.current;
    showDrag(null);
    if (!held || !saveTo || held.from.cameraKey !== scope.cameraKey) return;
    const { from, framing: dragged } = held;
    if (isSameCrop({ ...from.crop, ...dragged }, from.crop)) return;
    const wire = asWireAspect(from.crop.aspect);
    const toCamera = saveTo === "camera" || from.shotId === null;
    if (wire === null) {
      const now = programNow();
      changeFraming((prev) =>
        editOver(prev, from.key, now, from.saved, () => dragged),
      );
      return;
    }
    if (!toCamera || !from.own) {
      changeFraming((prev) => holdEdits(prev, from.key, dragged));
    }
    const edits = framingEditsRef.current;
    waitingDragsRef.current.set(toCamera ? from.cameraKey : from.key, () =>
      saveDrag(held, edits, toCamera, wire),
    );
    await sendWaitingDrags();
  };

  const runAutoReframe = async (applyToCamera: boolean): Promise<void> => {
    if (!selectedCameraId) return;
    const cameraId = selectedCameraId;
    const at = scopeNow();
    const compute = async (targetPath: string, signal: AbortSignal) => {
      const result = await autoReframeCamera({
        projectPath: targetPath,
        cameraId,
        aspect: at.crop.aspect,
        signal,
      });
      signal.throwIfAborted();
      patchSnapshot(targetPath, { autoResult: result });
      return resolveAppliedAutoBox(result, asWireAspect(at.crop.aspect));
    };
    if (!applyToCamera) {
      await runAction(compute, (_targetPath, { framing: found }) =>
        changeFraming((prev) =>
          // A drag released since then is the newer crop.
          waitingDragsRef.current.has(at.key)
            ? prev
            : editOver(prev, at.key, programNow(), at.saved, () => found),
        ),
      );
    } else if (asWireAspect(at.crop.aspect)) {
      await sendCameraFraming(
        at,
        framingEditsRef.current,
        async (targetPath, signal) => (await compute(targetPath, signal)).box,
      );
    }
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
    error: active && errorOwner === projectPath ? error : null,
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
    lastAutoResult: autoResult,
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
