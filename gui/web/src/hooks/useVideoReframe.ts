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
  type WireReframeAspect,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { useProjectMutation } from "./useProjectMutation";

export const MIN_ZOOM = 1;
export const MAX_ZOOM = 4;
export const MIN_CAPTION_LINES = 1;
export const MAX_CAPTION_LINES = 4;

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";

export type NormalizedFrameBox = {
  readonly x: number;
  readonly y: number;
  readonly w: number;
  readonly h: number;
};

export type FramingDraft = {
  readonly cx: number;
  readonly cy: number;
  readonly zoom: number;
};

export type CaptionsDraft = {
  readonly enabled: boolean;
  readonly styleId: string;
  readonly maxLines: number;
  readonly fmt: CaptionFormat;
  readonly highlightActiveWord: boolean;
};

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

function clampUnit(value: number, fallback = 0.5): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(1, Math.max(0, Math.round(value * 1000) / 1000));
}

export function clampFramingDraft(draft: FramingDraft): FramingDraft {
  const zoom = Number.isFinite(draft.zoom)
    ? Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(draft.zoom * 100) / 100))
    : MIN_ZOOM;
  return {
    cx: clampUnit(draft.cx, 0.5),
    cy: clampUnit(draft.cy, 0.5),
    zoom,
  };
}

/**
 * Clamp a normalized `{ x, y, w, h }` crop box strictly within `[0, 1]` with
 * `w > 0`, `h > 0`, `x + w <= 1`, and `y + h <= 1`.
 */
export function clampNormalizedFrameBox(
  box: NormalizedFrameBox,
): NormalizedFrameBox {
  const minSpan = 1 / MAX_ZOOM;
  const rawW = Number.isFinite(box.w) ? box.w : 1;
  const rawH = Number.isFinite(box.h) ? box.h : 1;
  const w = Math.min(1, Math.max(minSpan, Math.round(rawW * 1000) / 1000));
  const h = Math.min(1, Math.max(minSpan, Math.round(rawH * 1000) / 1000));
  const rawX = Number.isFinite(box.x) ? box.x : 0;
  const rawY = Number.isFinite(box.y) ? box.y : 0;
  const x = Math.min(1 - w, Math.max(0, Math.round(rawX * 1000) / 1000));
  const y = Math.min(1 - h, Math.max(0, Math.round(rawY * 1000) / 1000));
  return { x, y, w, h };
}

/** Derive a clamped `[0, 1]` crop preview box from center `(cx, cy)` and `zoom`. */
export function framingToNormalizedBox(
  framing: FramingDraft,
): NormalizedFrameBox {
  const safe = clampFramingDraft(framing);
  const span = 1 / safe.zoom;
  return clampNormalizedFrameBox({
    x: safe.cx - span / 2,
    y: safe.cy - span / 2,
    w: span,
    h: span,
  });
}

function asWireAspect(aspect: CropReframeAspect): WireReframeAspect | null {
  return aspect === "4:5" ? null : aspect;
}

/**
 * Host-only state for Video Reframe & Captions (`VID-10` Slice 4):
 * manages project cameras, clamped framing drafts, auto-reframe dry-run vs
 * apply, and captions configuration/rendering with full cross-project isolation.
 */
export function useVideoReframe(
  options: UseVideoReframeOptions,
): VideoReframeModel {
  const { enabled, projectPath, shotIds = [] } = options;

  const [snapshot, setSnapshot] = useState<ReframeSnapshot | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [selectedShotByPath, setSelectedShotByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [aspectByPath, setAspectByPath] = useState<
    Readonly<Record<string, CropReframeAspect>>
  >({});
  const [framingByPath, setFramingByPath] = useState<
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

  const selectedCameraId = useMemo(() => {
    if (cameras.length === 0) return null;
    const picked = selectedCameraByPath[projectPath];
    if (picked && cameras.some((c) => c.camera_id === picked)) {
      return picked;
    }
    return cameras[0]?.camera_id ?? null;
  }, [cameras, projectPath, selectedCameraByPath]);

  const selectedShotId =
    selectedShotByPath[projectPath] ?? shotIds[0] ?? "shot-1";
  const aspect: CropReframeAspect = aspectByPath[projectPath] ?? "9:16";
  const framing: FramingDraft = framingByPath[projectPath] ?? DEFAULT_FRAMING;
  const captions: CaptionsDraft =
    captionsByPath[projectPath] ?? DEFAULT_CAPTIONS;
  const cropBox = useMemo(() => framingToNormalizedBox(framing), [framing]);

  const setSelectedCameraId = useCallback(
    (cameraId: string) => {
      if (!active) return;
      setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: cameraId }));
    },
    [active, projectPath],
  );

  const setSelectedShotId = useCallback(
    (shotId: string) => {
      if (!active) return;
      setSelectedShotByPath((prev) => ({ ...prev, [projectPath]: shotId }));
    },
    [active, projectPath],
  );

  const setAspect = useCallback(
    (next: CropReframeAspect) => {
      if (!active) return;
      setAspectByPath((prev) => ({ ...prev, [projectPath]: next }));
    },
    [active, projectPath],
  );

  const nudgeCenter = useCallback(
    (dx: number, dy: number) => {
      if (!active) return;
      setFramingByPath((prev) => {
        const cur = prev[projectPath] ?? DEFAULT_FRAMING;
        return {
          ...prev,
          [projectPath]: clampFramingDraft({
            cx: cur.cx + (Number.isFinite(dx) ? dx : 0),
            cy: cur.cy + (Number.isFinite(dy) ? dy : 0),
            zoom: cur.zoom,
          }),
        };
      });
    },
    [active, projectPath],
  );

  const stepZoom = useCallback(
    (deltaZoom: number) => {
      if (!active || !Number.isFinite(deltaZoom)) return;
      setFramingByPath((prev) => {
        const cur = prev[projectPath] ?? DEFAULT_FRAMING;
        return {
          ...prev,
          [projectPath]: clampFramingDraft({
            cx: cur.cx,
            cy: cur.cy,
            zoom: cur.zoom + deltaZoom,
          }),
        };
      });
    },
    [active, projectPath],
  );

  const setNormalizedCropBox = useCallback(
    (box: NormalizedFrameBox) => {
      if (!active) return;
      const clamped = clampNormalizedFrameBox(box);
      const span = Math.max(clamped.w, clamped.h);
      const next = clampFramingDraft({
        cx: clamped.x + clamped.w / 2,
        cy: clamped.y + clamped.h / 2,
        zoom: span > 0 ? 1 / span : MIN_ZOOM,
      });
      setFramingByPath((prev) => ({ ...prev, [projectPath]: next }));
    },
    [active, projectPath],
  );

  const resetFraming = useCallback(() => {
    if (!active) return;
    setFramingByPath((prev) => ({ ...prev, [projectPath]: DEFAULT_FRAMING }));
  }, [active, projectPath]);

  const setCaptionsEnabled = useCallback(
    (nextEnabled: boolean) => {
      if (!active) return;
      setCaptionsByPath((prev) => ({
        ...prev,
        [projectPath]: {
          ...(prev[projectPath] ?? DEFAULT_CAPTIONS),
          enabled: nextEnabled,
        },
      }));
    },
    [active, projectPath],
  );

  const setCaptionsStyleId = useCallback(
    (styleId: string) => {
      if (!active) return;
      setCaptionsByPath((prev) => ({
        ...prev,
        [projectPath]: { ...(prev[projectPath] ?? DEFAULT_CAPTIONS), styleId },
      }));
    },
    [active, projectPath],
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
        return {
          ...prev,
          [projectPath]: { ...cur, maxLines },
        };
      });
    },
    [active, projectPath],
  );

  const setCaptionsFormat = useCallback(
    (fmt: CaptionFormat) => {
      if (!active) return;
      setCaptionsByPath((prev) => ({
        ...prev,
        [projectPath]: { ...(prev[projectPath] ?? DEFAULT_CAPTIONS), fmt },
      }));
    },
    [active, projectPath],
  );

  const setHighlightActiveWord = useCallback(
    (highlightActiveWord: boolean) => {
      if (!active) return;
      setCaptionsByPath((prev) => ({
        ...prev,
        [projectPath]: {
          ...(prev[projectPath] ?? DEFAULT_CAPTIONS),
          highlightActiveWord,
        },
      }));
    },
    [active, projectPath],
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

  const saveCameraReframe = useCallback(async () => {
    const wire = asWireAspect(aspect);
    if (!selectedCameraId || !wire) return;
    const box: FrameBoxPayload = {
      aspect: wire,
      ...clampFramingDraft(framing),
    };
    await runAction(
      (targetPath, signal) =>
        setCameraReframe({
          projectPath: targetPath,
          cameraId: selectedCameraId,
          framing: box,
          signal,
        }),
      (targetPath, update) =>
        setSnapshot((prev) =>
          prev && prev.projectPath === targetPath
            ? { ...prev, lastUpdate: update }
            : prev,
        ),
    );
  }, [aspect, framing, runAction, selectedCameraId]);

  const clearCameraReframe = useCallback(async () => {
    if (!selectedCameraId) return;
    await runAction(
      (targetPath, signal) =>
        setCameraReframe({
          projectPath: targetPath,
          cameraId: selectedCameraId,
          framing: null,
          signal,
        }),
      (targetPath, update) =>
        setSnapshot((prev) =>
          prev && prev.projectPath === targetPath
            ? { ...prev, lastUpdate: update }
            : prev,
        ),
    );
  }, [runAction, selectedCameraId]);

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
        (targetPath, update) =>
          setSnapshot((prev) =>
            prev && prev.projectPath === targetPath
              ? { ...prev, lastUpdate: update }
              : prev,
          ),
      );
    },
    [aspect, framing, runAction, selectedShotId],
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
        (targetPath, update) =>
          setSnapshot((prev) =>
            prev && prev.projectPath === targetPath
              ? { ...prev, lastUpdate: update }
              : prev,
          ),
      );
    },
    [aspect, runAction, selectedShotId],
  );

  const runAutoReframe = useCallback(
    async (applyToCamera: boolean) => {
      if (!selectedCameraId) return;
      if (applyToCamera && asWireAspect(aspect) === null) return;
      await runAction(
        (targetPath, signal) =>
          autoReframeCamera({
            projectPath: targetPath,
            cameraId: selectedCameraId,
            aspect,
            applyToCamera,
            signal,
          }),
        (targetPath, result) => {
          setFramingByPath((prev) => ({
            ...prev,
            [targetPath]: clampFramingDraft({
              cx: result.cx,
              cy: result.cy,
              zoom: result.zoom,
            }),
          }));
          setSnapshot((prev) =>
            prev && prev.projectPath === targetPath
              ? { ...prev, autoResult: result }
              : prev,
          );
        },
      );
    },
    [aspect, runAction, selectedCameraId],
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
