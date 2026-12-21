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
  type CaptionsDraft,
  cameraFramingScopeKey,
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
  normalizedBoxToFraming,
  normalizeFocusId,
  omitRecordKey,
  ownGet,
  patchCameraFramingDefault,
  resolveSavedCameraFraming,
  resolveSelectedCameraId,
  resolveSelectedShotId,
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

type ReframeSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly lastUpdate: ReframeUpdateResponse | null;
  readonly autoResult: AutoReframeResponse | null;
  readonly savedCaptions: CaptionsConfigResponse | null;
  readonly renderedCaptions: RenderedCaptionsResponse | null;
};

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
};

const DEFAULT_FRAMING: FramingDraft = { cx: 0.5, cy: 0.5, zoom: 1 };
const DEFAULT_CAPTIONS: CaptionsDraft = {
  enabled: true,
  styleId: "default",
  maxLines: 2,
  fmt: "ass",
  highlightActiveWord: false,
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
      !controller.signal.aborted;

    fetchVideoCameras(projectPath, controller.signal)
      .then(
        (camResp) => {
          if (!isCurrent()) return;
          setSnapshot((prev) => ({
            projectPath,
            visible: camResp.visible && camResp.cameras.length > 0,
            cameras: camResp.visible ? camResp.cameras : [],
            lastUpdate:
              prev?.projectPath === projectPath ? prev.lastUpdate : null,
            autoResult:
              prev?.projectPath === projectPath ? prev.autoResult : null,
            savedCaptions:
              prev?.projectPath === projectPath ? prev.savedCaptions : null,
            renderedCaptions:
              prev?.projectPath === projectPath ? prev.renderedCaptions : null,
          }));
          setErrorOwner(null);
          setError(null);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          setErrorOwner(projectPath);
          setError(errorMessage(failure, LOAD_FAILED));
        },
      )
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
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

  const scoped =
    active && snapshot?.projectPath === projectPath ? snapshot : null;
  const loading = active && scoped === null && errorOwner !== projectPath;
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
  const captions: CaptionsDraft =
    ownGet(captionsByPath, projectPath) ?? DEFAULT_CAPTIONS;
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
      updateFraming((cur) =>
        clampFramingDraft({
          cx: cur.cx + (Number.isFinite(dx) ? dx : 0),
          cy: cur.cy + (Number.isFinite(dy) ? dy : 0),
          zoom: cur.zoom,
        }),
      ),
    [updateFraming],
  );

  const stepZoom = useCallback(
    (deltaZoom: number) => {
      if (!Number.isFinite(deltaZoom)) return;
      updateFraming((cur) =>
        clampFramingDraft({
          cx: cur.cx,
          cy: cur.cy,
          zoom: cur.zoom + deltaZoom,
        }),
      );
    },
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
        [projectPath]: { ...(prev[projectPath] ?? DEFAULT_CAPTIONS), ...patch },
      }));
    },
    [active, projectPath],
  );

  const setCaptionsEnabled = useCallback(
    (nextEnabled: boolean) => updateCaptions({ enabled: nextEnabled }),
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
        const cur = prev[projectPath] ?? DEFAULT_CAPTIONS;
        const maxLines = Math.min(
          MAX_CAPTION_LINES,
          Math.max(MIN_CAPTION_LINES, Math.round(cur.maxLines + delta)),
        );
        return { ...prev, [projectPath]: { ...cur, maxLines } };
      });
    },
    [active, projectPath],
  );

  const setCaptionsFormat = useCallback(
    (fmt: CaptionFormat) => updateCaptions({ fmt }),
    [updateCaptions],
  );

  const setHighlightActiveWord = useCallback(
    (highlightActiveWord: boolean) => updateCaptions({ highlightActiveWord }),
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
      const targetCameraId = selectedCameraId;
      const targetScope = activeScope;
      await runAction(
        (targetPath, signal) =>
          setCameraReframe({
            projectPath: targetPath,
            cameraId: targetCameraId,
            framing: box,
            signal,
          }),
        (targetPath, update) =>
          commitCameraFraming(
            targetPath,
            targetCameraId,
            targetScope,
            box,
            update,
          ),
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

  const applyLastUpdate = useCallback(
    (targetPath: string, update: ReframeUpdateResponse) =>
      setSnapshot((prev) =>
        prev && prev.projectPath === targetPath
          ? { ...prev, lastUpdate: update }
          : prev,
      ),
    [],
  );

  const saveShotReframe = useCallback(
    async (explicitShotId?: string) => {
      const wire = asWireAspect(aspect);
      const targetShot = (explicitShotId ?? selectedShotId).trim();
      if (!targetShot || !wire) return;
      const box: FrameBoxPayload = {
        aspect: wire,
        ...clampFramingDraft(framing),
      };
      await runAction(
        (targetPath, signal) =>
          setShotReframe({
            projectPath: targetPath,
            shotId: targetShot,
            framing: box,
            aspect: wire,
            signal,
          }),
        applyLastUpdate,
      );
    },
    [applyLastUpdate, aspect, framing, runAction, selectedShotId],
  );

  const clearShotReframe = useCallback(
    async (explicitShotId?: string) => {
      const targetShot = (explicitShotId ?? selectedShotId).trim();
      const wire = asWireAspect(aspect);
      if (!targetShot || !wire) return;
      await runAction(
        (targetPath, signal) =>
          setShotReframe({
            projectPath: targetPath,
            shotId: targetShot,
            framing: null,
            aspect: wire,
            signal,
          }),
        applyLastUpdate,
      );
    },
    [applyLastUpdate, aspect, runAction, selectedShotId],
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
          const applied = clampFramingDraft({
            cx: result.cx,
            cy: result.cy,
            zoom: result.zoom,
          });
          const respWire =
            result.aspect === "16:9" ||
            result.aspect === "9:16" ||
            result.aspect === "1:1"
              ? result.aspect
              : requestedWire;
          if (applyToCamera && respWire !== null) {
            commitCameraFraming(
              targetPath,
              targetCameraId,
              targetScope,
              { aspect: respWire, ...applied },
              null,
              result,
            );
            return;
          }
          setFramingByScope((prev) => ({
            ...prev,
            [targetScope]: applied,
          }));
          setSnapshot((prev) =>
            prev && prev.projectPath === targetPath
              ? { ...prev, autoResult: result }
              : prev,
          );
        },
      );
    },
    [activeScope, aspect, commitCameraFraming, runAction, selectedCameraId],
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
      (targetPath, savedCaptions) =>
        setSnapshot((prev) =>
          prev && prev.projectPath === targetPath
            ? { ...prev, savedCaptions }
            : prev,
        ),
    );
  }, [captions.enabled, captions.maxLines, captions.styleId, runAction]);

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
        setSnapshot((prev) =>
          prev && prev.projectPath === targetPath
            ? { ...prev, renderedCaptions: rendered }
            : prev,
        ),
    );
  }, [aspect, captions.fmt, captions.highlightActiveWord, runAction]);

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
  };
}
