import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type AutoReframeResponse,
  autoReframeCamera,
  type CaptionFormat,
  type CaptionsConfigResponse,
  type CropReframeAspect,
  configureVideoCaptions,
  type FrameBoxPayload,
  fetchVideoCameras,
  fetchVideoCaptionsConfig,
  type ReframeUpdateResponse,
  type RenderedCaptionsResponse,
  renderVideoCaptions,
  setCameraReframe,
  setShotReframe,
  type VideoCameraResponse,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import {
  asWireAspect,
  buildCameraLoadSnapshot,
  type CaptionsDraft,
  cameraFramingScopeKey,
  clampFramingDraft,
  clampNextCaptionLines,
  clampNormalizedFrameBox,
  DEFAULT_CAPTIONS,
  DEFAULT_FRAMING,
  deriveSourceAspect,
  type FramingDraft,
  framingToNormalizedBox,
  hydrateCaptionsDraft,
  MAX_CAPTION_LINES,
  MAX_ZOOM,
  MIN_CAPTION_LINES,
  MIN_ZOOM,
  type NormalizedFrameBox,
  normalizedBoxToFraming,
  normalizeFocusId,
  omitRecordKey,
  ownGet,
  patchCameraFramingDefault,
  patchCaptionsOverrideMap,
  type ReframeSnapshot,
  resolveAppliedAutoBox,
  resolveSavedCameraFraming,
  resolveSelectedCameraId,
  resolveSelectedShotId,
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
  readonly lastUpdate: ReframeUpdateResponse | null;
  readonly autoResult: AutoReframeResponse | null;
  readonly captions: CaptionsDraft;
  readonly savedCaptions: CaptionsConfigResponse | null;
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
 * manages project cameras, clamped framing drafts, auto-reframe dry-run vs
 * apply, and captions configuration/rendering with full cross-project isolation.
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
  const [aspectByScope, setAspectByScope] = useState<
    Readonly<Record<string, CropReframeAspect>>
  >({});
  const [framingByScope, setFramingByScope] = useState<
    Readonly<Record<string, FramingDraft>>
  >({});
  const [captionsByPath, setCaptionsByPath] = useState<
    Readonly<Record<string, CaptionsDraft>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-reframe");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const captionsWriteSeqRef = useRef(0);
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
        const hasVisibleCameras = camResp.visible && camResp.cameras.length > 0;
        setSnapshot((prev) =>
          buildCameraLoadSnapshot(prev, targetPath, camResp),
        );
        setErrorOwner(null);
        setError(null);
        if (!hasVisibleCameras) return;

        const writeSeqAtStart = captionsWriteSeqRef.current;
        const hydratedCaptions = await fetchVideoCaptionsConfig(
          targetPath,
          controller.signal,
        ).catch((captionFailure: unknown) => {
          if (!isCurrent() || isAbortError(captionFailure)) {
            throw captionFailure;
          }
          return null;
        });
        if (!isCurrent() || captionsWriteSeqRef.current !== writeSeqAtStart) {
          return;
        }
        patchSnapshot(targetPath, { savedCaptions: hydratedCaptions });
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
    [patchSnapshot, setError],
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
  const savedFraming = resolveSavedCameraFraming(selectedCamera);
  const aspect: CropReframeAspect =
    ownGet(aspectByScope, activeScope) ?? savedFraming?.aspect ?? "9:16";
  const sourceAspect = useMemo(
    () => deriveSourceAspect(selectedCamera),
    [selectedCamera],
  );
  const framing: FramingDraft =
    ownGet(framingByScope, activeScope) ??
    savedFraming?.framing ??
    DEFAULT_FRAMING;
  const baseCameraFraming = savedFraming?.framing ?? DEFAULT_FRAMING;
  const savedCaptions = scoped?.savedCaptions ?? null;
  const baseCaptions = useMemo(
    () => hydrateCaptionsDraft(savedCaptions, DEFAULT_CAPTIONS),
    [savedCaptions],
  );
  const captions: CaptionsDraft =
    ownGet(captionsByPath, projectPath) ?? baseCaptions;
  const cropBox = useMemo(
    () =>
      framingToNormalizedBox(framing, {
        targetAspect: aspect,
        sourceAspect,
      }),
    [framing, aspect, sourceAspect],
  );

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

  const setAspect = useCallback(
    (next: CropReframeAspect) => {
      if (!active) return;
      setAspectByScope((prev) => ({ ...prev, [activeScope]: next }));
    },
    [active, activeScope],
  );

  const updateFraming = useCallback(
    (transform: (cur: FramingDraft) => FramingDraft) => {
      if (!active) return;
      setFramingByScope((prev) => ({
        ...prev,
        [activeScope]: transform(
          ownGet(prev, activeScope) ?? baseCameraFraming,
        ),
      }));
    },
    [active, activeScope, baseCameraFraming],
  );

  const nudgeCenter = useCallback(
    (dx: number, dy: number) =>
      updateFraming((cur) => stepFramingCenter(cur, dx, dy)),
    [updateFraming],
  );

  const stepZoom = useCallback(
    (deltaZoom: number) =>
      updateFraming((cur) => stepFramingZoom(cur, deltaZoom)),
    [updateFraming],
  );

  const setNormalizedCropBox = useCallback(
    (box: NormalizedFrameBox) => {
      if (!active) return;
      const next = normalizedBoxToFraming(box, {
        targetAspect: aspect,
        sourceAspect,
      });
      setFramingByScope((prev) => ({ ...prev, [activeScope]: next }));
    },
    [active, activeScope, aspect, sourceAspect],
  );

  const resetFraming = useCallback(() => {
    if (!active) return;
    setFramingByScope((prev) => ({ ...prev, [activeScope]: DEFAULT_FRAMING }));
  }, [active, activeScope]);

  const updateCaptions = useCallback(
    (patch: Partial<CaptionsDraft>) => {
      if (!active) return;
      setCaptionsByPath((prev) => ({
        ...prev,
        [projectPath]: {
          ...(ownGet(prev, projectPath) ?? baseCaptions),
          ...patch,
        },
      }));
    },
    [active, baseCaptions, projectPath],
  );

  const setCaptionsEnabled = useCallback(
    (v: boolean) => updateCaptions({ enabled: v }),
    [updateCaptions],
  );
  const setCaptionsStyleId = useCallback(
    (styleId: string) => updateCaptions({ styleId }),
    [updateCaptions],
  );

  const stepCaptionsMaxLines = useCallback(
    (delta: number) => {
      if (!active || !Number.isFinite(delta)) return;
      setCaptionsByPath((prev) => {
        const cur = ownGet(prev, projectPath) ?? baseCaptions;
        return {
          ...prev,
          [projectPath]: {
            ...cur,
            maxLines: clampNextCaptionLines(cur.maxLines, delta),
          },
        };
      });
    },
    [active, baseCaptions, projectPath],
  );

  const setCaptionsFormat = useCallback(
    (fmt: CaptionFormat) => updateCaptions({ fmt }),
    [updateCaptions],
  );
  const setHighlightActiveWord = useCallback(
    (v: boolean) => updateCaptions({ highlightActiveWord: v }),
    [updateCaptions],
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

  const commitCameraFraming = useCallback(
    (
      targetPath: string,
      cameraId: string,
      scope: string,
      persisted: FrameBoxPayload | null,
      update: ReframeUpdateResponse | null,
      autoResult?: AutoReframeResponse,
    ) => {
      setSnapshot((prev) =>
        prev && prev.projectPath === targetPath
          ? {
              ...prev,
              cameras: patchCameraFramingDefault(
                prev.cameras,
                cameraId,
                persisted,
              ),
              ...(update !== null ? { lastUpdate: update } : {}),
              ...(autoResult !== undefined ? { autoResult } : {}),
            }
          : prev,
      );
      setAspectByScope((prev) => omitRecordKey(prev, scope));
      setFramingByScope((prev) => omitRecordKey(prev, scope));
    },
    [],
  );

  const persistCameraFraming = useCallback(
    async (box: FrameBoxPayload | null) => {
      if (!selectedCameraId) return;
      const camId = selectedCameraId;
      const scope = activeScope;
      await runAction(
        (targetPath, signal) =>
          setCameraReframe({
            projectPath: targetPath,
            cameraId: camId,
            framing: box,
            signal,
          }),
        (targetPath, update) =>
          commitCameraFraming(targetPath, camId, scope, box, update),
      );
    },
    [activeScope, commitCameraFraming, runAction, selectedCameraId],
  );

  const saveCameraReframe = useCallback(async () => {
    const wire = asWireAspect(aspect);
    if (!wire) return;
    await persistCameraFraming({ aspect: wire, ...clampFramingDraft(framing) });
  }, [aspect, framing, persistCameraFraming]);

  const clearCameraReframe = useCallback(
    () => persistCameraFraming(null),
    [persistCameraFraming],
  );

  const persistShotReframe = useCallback(
    async (
      box: FrameBoxPayload | null,
      wire: NonNullable<ReturnType<typeof asWireAspect>>,
      explicitShotId?: string,
    ) => {
      const targetShot = (explicitShotId ?? selectedShotId).trim();
      if (!targetShot) return;
      await runAction(
        (targetPath, signal) =>
          setShotReframe({
            projectPath: targetPath,
            shotId: targetShot,
            framing: box,
            aspect: wire,
            signal,
          }),
        (targetPath, update) =>
          patchSnapshot(targetPath, { lastUpdate: update }),
      );
    },
    [patchSnapshot, runAction, selectedShotId],
  );

  const saveShotReframe = useCallback(
    async (explicitShotId?: string) => {
      const wire = asWireAspect(aspect);
      if (!wire) return;
      await persistShotReframe(
        { aspect: wire, ...clampFramingDraft(framing) },
        wire,
        explicitShotId,
      );
    },
    [aspect, framing, persistShotReframe],
  );

  const clearShotReframe = useCallback(
    async (explicitShotId?: string) => {
      const wire = asWireAspect(aspect);
      if (!wire) return;
      await persistShotReframe(null, wire, explicitShotId);
    },
    [aspect, persistShotReframe],
  );

  const runAutoReframe = useCallback(
    async (applyToCamera: boolean) => {
      if (!selectedCameraId) return;
      const requestedWire = asWireAspect(aspect);
      if (applyToCamera && requestedWire === null) return;
      const targetCameraId = selectedCameraId;
      const targetScope = activeScope;
      await runAction(
        (targetPath, signal) =>
          autoReframeCamera({
            projectPath: targetPath,
            cameraId: targetCameraId,
            aspect,
            applyToCamera,
            signal,
          }),
        (targetPath, result) => {
          const { framing: applied, box } = resolveAppliedAutoBox(
            result,
            requestedWire,
          );
          if (applyToCamera && box !== null) {
            commitCameraFraming(
              targetPath,
              targetCameraId,
              targetScope,
              box,
              null,
              result,
            );
            return;
          }
          setFramingByScope((prev) => ({
            ...prev,
            [targetScope]: applied,
          }));
          patchSnapshot(targetPath, { autoResult: result });
        },
      );
    },
    [
      activeScope,
      aspect,
      commitCameraFraming,
      patchSnapshot,
      runAction,
      selectedCameraId,
    ],
  );

  const saveCaptionsConfig = useCallback(async () => {
    await runAction(
      (targetPath, signal) =>
        configureVideoCaptions({
          projectPath: targetPath,
          enabled: captions.enabled,
          styleId: captions.styleId,
          maxLines: captions.maxLines,
          signal,
        }),
      (targetPath, saved) => {
        captionsWriteSeqRef.current += 1;
        patchSnapshot(targetPath, { savedCaptions: saved });
        setCaptionsByPath((prev) =>
          patchCaptionsOverrideMap(prev, targetPath, saved, DEFAULT_CAPTIONS),
        );
      },
    );
  }, [
    captions.enabled,
    captions.maxLines,
    captions.styleId,
    patchSnapshot,
    runAction,
  ]);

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
    lastUpdate: scoped?.lastUpdate ?? null,
    autoResult: scoped?.autoResult ?? null,
    captions,
    savedCaptions: scoped?.savedCaptions ?? null,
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
