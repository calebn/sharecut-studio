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
  type WireReframeAspect,
} from "../api";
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
} from "../types/project.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import { type ToastKey, toastCopy } from "../utils/toastCatalog";
import { announceVideoEdit, sendVideoEdit } from "../video/videoEdits";
import {
  asWireAspect,
  buildCameraLoadSnapshot,
  type CaptionRenderOptions,
  type CaptionSettingsDraft,
  type CaptionsDraft,
  cameraFramingScopeKey,
  clampFramingDraft,
  clampNextCaptionLines,
  clampNormalizedFrameBox,
  DEFAULT_CAPTION_RENDER,
  DEFAULT_FRAMING,
  deriveSourceAspect,
  dropSentEdits,
  editOver,
  type FramingDraft,
  framingToNormalizedBox,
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
const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

export type UseVideoReframeOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly shotIds?: readonly string[];
  readonly initialCameraId?: string | null;
  readonly initialShotId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
  readonly onSelectShot?: (shotId: string) => void;
};

export type VideoReframeModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly selectedCameraId: string | null;
  readonly selectedShotId: string;
  readonly aspect: CropReframeAspect;
  readonly sourceAspect: number;
  readonly framing: FramingDraft;
  readonly cropBox: NormalizedFrameBox;
  readonly wireAspectSupported: boolean;
  /** The selected shot's own crop for this aspect; undefined when no shot has that id. */
  readonly shotFraming: ProgramFramingView | null | undefined;
  /** The auto-frame result, while the crop on screen is still the one it gave. */
  readonly autoResult: AutoReframeResponse | null;
  readonly autoApplied: boolean;
  readonly captions: CaptionsDraft;
  readonly savedCaptions: ProgramCaptionsView | null;
  readonly renderedCaptions: RenderedCaptionsResponse | null;
  readonly setSelectedCameraId: (cameraId: string) => void;
  readonly setSelectedShotId: (shotId: string) => void;
  readonly setAspect: (aspect: CropReframeAspect) => void;
  readonly nudgeCenter: (dx: number, dy: number) => void;
  readonly stepZoom: (deltaZoom: number) => void;
  readonly setNormalizedCropBox: (box: NormalizedFrameBox) => void;
  readonly resetFraming: () => void;
  readonly saveCameraReframe: () => Promise<void>;
  readonly clearCameraReframe: () => Promise<void>;
  readonly saveShotReframe: (shotId?: string) => Promise<void>;
  readonly clearShotReframe: (shotId?: string) => Promise<void>;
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
    shotIds = [],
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
  const [framingEdits, setFramingEdits] = useState<
    Readonly<Record<string, LocalEdits<ShownCrop>>>
  >({});
  const [captionEdits, setCaptionEdits] = useState<
    Readonly<Record<string, LocalEdits<CaptionSettingsDraft>>>
  >({});
  const [captionRenderByPath, setCaptionRenderByPath] = useState<
    Readonly<Record<string, CaptionRenderOptions>>
  >({});
  const program = useDaw((s) => s.project?.video ?? null);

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

  const selectedShotId = useMemo(
    () =>
      resolveSelectedShotId({
        shotIds,
        manual: ownGet(selectedShotByPath, projectPath),
        initialShotId: normalizedInitialShotId,
      }),
    [normalizedInitialShotId, projectPath, selectedShotByPath, shotIds],
  );
  const selectedCamera = cameras.find(
    (cam) => cam.camera_id === selectedCameraId,
  );
  const activeScope = cameraFramingScopeKey(projectPath, selectedCameraId);
  const savedFraming = savedCameraFraming(program, selectedCameraId);
  const savedCrop = useMemo(
    () => shownCameraCrop(savedFraming),
    [savedFraming],
  );
  const cropEdits = shownEdits(framingEdits, activeScope, program);
  const { aspect, ...framing }: ShownCrop = { ...savedCrop, ...cropEdits };
  const sourceAspect = useMemo(
    () => deriveSourceAspect(selectedCamera),
    [selectedCamera],
  );
  const cropBox = framingToNormalizedBox(framing, {
    targetAspect: aspect,
    sourceAspect,
  });
  const selectedShot = program?.shots.find(
    (shot) => shot.id === selectedShotId.trim(),
  );
  const shotFraming = selectedShot && savedShotFraming(selectedShot, aspect);
  const autoResult = scoped?.autoResult ?? null;
  const autoShown =
    autoResult?.camera_id === selectedCameraId &&
    isSameCrop(autoResult, { aspect, ...framing });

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
    (shotId: string) => {
      if (!active) return;
      setSelectedShotByPath((prev) => ({ ...prev, [projectPath]: shotId }));
      const expected = normalizeFocusId(shotId);
      if (onSelectShot && expected !== normalizedInitialShotId) {
        setPendingShotEcho({ projectPath, expected });
      }
      onSelectShot?.(shotId);
    },
    [active, normalizedInitialShotId, onSelectShot, projectPath],
  );

  const editFraming = useCallback(
    (change: (cur: ShownCrop) => Partial<ShownCrop>) => {
      if (!active) return;
      setFramingEdits((prev) =>
        editOver(prev, activeScope, program, savedCrop, change),
      );
    },
    [active, activeScope, program, savedCrop],
  );

  const setAspect = useCallback(
    (next: CropReframeAspect) => editFraming(() => ({ aspect: next })),
    [editFraming],
  );
  const nudgeCenter = useCallback(
    (dx: number, dy: number) =>
      editFraming((cur) => stepFramingCenter(cur, dx, dy)),
    [editFraming],
  );
  const stepZoom = useCallback(
    (deltaZoom: number) =>
      editFraming((cur) => stepFramingZoom(cur, deltaZoom)),
    [editFraming],
  );
  const setNormalizedCropBox = useCallback(
    (box: NormalizedFrameBox) =>
      editFraming(() =>
        normalizedBoxToFraming(box, { targetAspect: aspect, sourceAspect }),
      ),
    [aspect, editFraming, sourceAspect],
  );
  const resetFraming = useCallback(
    () => editFraming(() => DEFAULT_FRAMING),
    [editFraming],
  );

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
      onSuccess: (targetPath: string, result: T) => void,
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      setBusyPath(projectPath);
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

  /** Saves the camera's crop, or clears it, and lets go of the local edits it sent. */
  const sendCameraFraming = async (
    computeBox: (
      targetPath: string,
      signal: AbortSignal,
    ) => Promise<FramingBox | null>,
  ): Promise<void> => {
    if (!selectedCameraId) return;
    const camera_id = selectedCameraId;
    const scope = activeScope;
    await runAction(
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
        setFramingEdits((prev) =>
          reply.queued && over
            ? queueSentEdits(prev, scope, cropEdits, { values, over })
            : dropSentEdits(prev, scope, cropEdits),
        );
        announceVideoEdit(reply, {
          done: toastCopy(
            framing ? "framing.cameraSaved" : "framing.cameraCleared",
          ),
          queued: toastCopy("framing.queued"),
        });
      },
    );
  };

  const saveCameraReframe = async (): Promise<void> => {
    const wire = asWireAspect(aspect);
    if (wire)
      await sendCameraFraming(async () => ({ aspect: wire, ...framing }));
  };
  const clearCameraReframe = () => sendCameraFraming(async () => null);

  const sendShotFraming = async (
    change: (
      aspect: WireReframeAspect,
    ) => { framing: FramingBox } | { clear: WireReframeAspect },
    done: ToastKey & `framing.shot${string}`,
    explicitShotId?: string,
  ): Promise<void> => {
    const wire = asWireAspect(aspect);
    const shot_id = (explicitShotId ?? selectedShotId).trim();
    if (!wire || !shot_id) return;
    await runAction(
      (targetPath) =>
        sendVideoEdit(targetPath, DocumentCommand.SetShotFraming, {
          shot_id,
          ...change(wire),
        }),
      (_targetPath, reply) =>
        announceVideoEdit(reply, {
          done: toastCopy(done),
          queued: toastCopy("framing.queued"),
        }),
    );
  };
  const saveShotReframe = (explicitShotId?: string) =>
    sendShotFraming(
      (wire) => ({ framing: { aspect: wire, ...framing } }),
      "framing.shotSaved",
      explicitShotId,
    );
  const clearShotReframe = (explicitShotId?: string) =>
    sendShotFraming(
      (wire) => ({ clear: wire }),
      "framing.shotCleared",
      explicitShotId,
    );

  const runAutoReframe = async (applyToCamera: boolean): Promise<void> => {
    if (!selectedCameraId) return;
    const cameraId = selectedCameraId;
    const compute = async (targetPath: string, signal: AbortSignal) => {
      const result = await autoReframeCamera({
        projectPath: targetPath,
        cameraId,
        aspect,
        signal,
      });
      signal.throwIfAborted();
      patchSnapshot(targetPath, { autoResult: result });
      return resolveAppliedAutoBox(result, asWireAspect(aspect));
    };
    if (!applyToCamera) {
      await runAction(compute, (_targetPath, { framing: found }) =>
        editFraming(() => found),
      );
    } else if (asWireAspect(aspect)) {
      await sendCameraFraming(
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
    selectedShotId,
    aspect,
    sourceAspect,
    framing,
    cropBox,
    wireAspectSupported: asWireAspect(aspect) !== null,
    shotFraming,
    autoResult: autoShown ? autoResult : null,
    autoApplied: autoShown && isSameCrop(savedFraming, { aspect, ...framing }),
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
