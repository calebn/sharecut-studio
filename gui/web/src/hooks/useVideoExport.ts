import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  JobCancelledError,
  type ProjectChunkExportPlanResponse,
  planVideoExport,
  planVideoSocialClip,
  type SocialVideoClipPlanResponse,
  type SocialVideoClipRenderResponse,
  type VideoExportReadinessResponse,
  type VideoExportRenderResponse,
  type VideoHandoffExportResponse,
  type VideoHandoffFormat,
  type VideoPresetId,
} from "../api";
import { useDawStore } from "../state/dawStore";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { errorMessage, isAbortError } from "../utils/apiError";
import { isPipelineRunning } from "../utils/pipeline";
import {
  renderVideoExport,
  renderVideoSocialClip,
} from "../video/runVideoExport";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't check video export readiness. Try again.";

type ExportSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly readiness: VideoExportReadinessResponse | null;
  readonly lastPlan: ProjectChunkExportPlanResponse | null;
  readonly lastRender: VideoExportRenderResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialClip: SocialVideoClipPlanResponse | null;
  readonly lastSocialRender: SocialVideoClipRenderResponse | null;
};

export type VideoExportDraft = {
  readonly presetId: VideoPresetId;
  readonly outputName: string;
  readonly allowHevcHardware: boolean;
  readonly handoffFormat: VideoHandoffFormat;
  readonly socialClipId: string;
  readonly socialStartText: string;
  readonly socialEndText: string;
  readonly socialPresetId: VideoPresetId;
  readonly socialWriteSidecar: boolean;
  readonly socialBurnCaptions: boolean;
  /** Captions that are burned in mark the word being said. */
  readonly socialMarkWord: boolean;
};

export type UseVideoExportOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialClipId?: string;
  /** Changes with what the Program exports, to check readiness again. */
  readonly readinessKey?: string;
};

export type VideoExportModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  /** The running render, also one that another visit to the panel started. */
  readonly renderJob: PipelineJobSnapshot | null;
  readonly error: string | null;
  readonly readiness: VideoExportReadinessResponse | null;
  readonly draft: VideoExportDraft;
  readonly socialRangeError: string | null;
  readonly lastPlan: ProjectChunkExportPlanResponse | null;
  readonly lastRender: VideoExportRenderResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialClip: SocialVideoClipPlanResponse | null;
  readonly lastSocialRender: SocialVideoClipRenderResponse | null;
  readonly setPresetId: (presetId: VideoPresetId) => void;
  readonly setOutputName: (outputName: string) => void;
  readonly setAllowHevcHardware: (allow: boolean) => void;
  readonly setHandoffFormat: (fmt: VideoHandoffFormat) => void;
  readonly setSocialClipId: (clipId: string) => void;
  readonly setSocialStartText: (value: string) => void;
  readonly setSocialEndText: (value: string) => void;
  readonly setSocialPresetId: (presetId: VideoPresetId) => void;
  readonly setSocialWriteSidecar: (write: boolean) => void;
  readonly setSocialBurnCaptions: (burn: boolean) => void;
  readonly setSocialMarkWord: (mark: boolean) => void;
  readonly refresh: () => Promise<void>;
  readonly runExportPlan: () => Promise<void>;
  readonly renderExport: () => Promise<void>;
  readonly runHandoffExport: () => Promise<void>;
  readonly runSocialClipPlan: () => Promise<void>;
  readonly renderSocialClip: () => Promise<void>;
};

function defaultDraft(initialClipId: string): VideoExportDraft {
  return {
    presetId: "youtube_1080p",
    outputName: "",
    allowHevcHardware: false,
    handoffFormat: "otio",
    socialClipId: initialClipId.trim() || "clip-1",
    socialStartText: "0",
    socialEndText: "15",
    socialPresetId: "social_vertical",
    socialWriteSidecar: false,
    socialBurnCaptions: false,
    socialMarkWord: true,
  };
}

function mergeSnapshot(
  prev: ExportSnapshot | null,
  targetPath: string,
  patch: Partial<Omit<ExportSnapshot, "projectPath">>,
): ExportSnapshot {
  const same = prev?.projectPath === targetPath;
  return {
    projectPath: targetPath,
    visible: patch.visible ?? (same && prev ? prev.visible : true),
    readiness:
      patch.readiness !== undefined
        ? patch.readiness
        : same && prev
          ? prev.readiness
          : null,
    lastPlan:
      patch.lastPlan !== undefined
        ? patch.lastPlan
        : same && prev
          ? prev.lastPlan
          : null,
    lastRender:
      patch.lastRender !== undefined
        ? patch.lastRender
        : same && prev
          ? prev.lastRender
          : null,
    lastHandoff:
      patch.lastHandoff !== undefined
        ? patch.lastHandoff
        : same && prev
          ? prev.lastHandoff
          : null,
    lastSocialClip:
      patch.lastSocialClip !== undefined
        ? patch.lastSocialClip
        : same && prev
          ? prev.lastSocialClip
          : null,
    lastSocialRender:
      patch.lastSocialRender !== undefined
        ? patch.lastSocialRender
        : same && prev
          ? prev.lastSocialRender
          : null,
  };
}

function validateSocialInputs(draft: VideoExportDraft):
  | {
      readonly ok: true;
      readonly clipId: string;
      readonly startSec: number;
      readonly endSec: number;
    }
  | { readonly ok: false; readonly reason: string } {
  const clipId = draft.socialClipId.trim();
  if (!clipId) {
    return { ok: false, reason: "Enter a clip ID." };
  }
  const startRaw = draft.socialStartText.trim();
  const endRaw = draft.socialEndText.trim();
  if (!startRaw || !endRaw) {
    return { ok: false, reason: "Enter start and end times in seconds." };
  }
  const startSec = Number(startRaw);
  const endSec = Number(endRaw);
  if (!Number.isFinite(startSec) || startSec < 0) {
    return {
      ok: false,
      reason: "Social clip start time must be zero or greater.",
    };
  }
  if (!Number.isFinite(endSec) || endSec <= startSec) {
    return {
      ok: false,
      reason: "Social clip end time must be after start time.",
    };
  }
  return { ok: true, clipId, startSec, endSec };
}

/**
 * Host-only Video Export, Handoff & Social Clip hook (`VID-11` Slice 6):
 * coordinates readiness polling on preset change, export planning, NLE
 * handoff export, and social clip planning with single-flight aborts and
 * strict cross-project state/error isolation.
 */
export function useVideoExport(
  options: UseVideoExportOptions,
): VideoExportModel {
  const {
    enabled,
    projectPath,
    initialClipId = "clip-1",
    readinessKey,
  } = options;

  const [snapshot, setSnapshot] = useState<ExportSnapshot | null>(null);
  const [settledPath, setSettledPath] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [draftByPath, setDraftByPath] = useState<
    Readonly<Record<string, VideoExportDraft>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-export");

  /** The project whose shown error is a render's, which an edit must not take away. */
  const renderErrorRef = useRef<string | null>(null);
  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  const draft = useMemo<VideoExportDraft>(() => {
    const stored = Object.hasOwn(draftByPath, projectPath)
      ? draftByPath[projectPath]
      : undefined;
    if (stored) return stored;
    return defaultDraft(initialClipId);
  }, [draftByPath, initialClipId, projectPath]);

  const activePresetId = draft.presetId;

  const applyReadinessSuccess = useCallback(
    (targetPath: string, readiness: VideoExportReadinessResponse) => {
      setSnapshot((prev) =>
        mergeSnapshot(prev, targetPath, {
          visible: readiness.visible === true,
          readiness: readiness.visible === true ? readiness : null,
        }),
      );
      setSettledPath(targetPath);
      if (renderErrorRef.current === targetPath) return;
      setErrorOwner(null);
      setError(null);
    },
    [setError],
  );

  const applyReadinessFailure = useCallback(
    (targetPath: string, failure: unknown) => {
      setSettledPath(targetPath);
      renderErrorRef.current = null;
      setErrorOwner(targetPath);
      setError(errorMessage(failure, LOAD_FAILED));
    },
    [setError],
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

  useEffect(() => {
    // A change of preset or frame rate checks readiness again and leaves a running export alone.
    if (!active || projectPathRef.current !== projectPath) {
      mutationControllerRef.current?.abort();
      mutationControllerRef.current = null;
    }
    projectPathRef.current = projectPath;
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
      !controller.signal.aborted &&
      projectPathRef.current === projectPath;

    fetchVideoExportReadiness({
      projectPath,
      presetId: activePresetId,
      signal: controller.signal,
    })
      .then(
        (readiness) => {
          if (!isCurrent()) return;
          applyReadinessSuccess(projectPath, readiness);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          applyReadinessFailure(projectPath, failure);
        },
      )
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current && requestIdRef.current === requestId) {
          setLoadingPath((cur) => (cur === projectPath ? null : cur));
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
    };
  }, [
    active,
    activePresetId,
    applyReadinessFailure,
    applyReadinessSuccess,
    readinessKey,
    projectPath,
  ]);

  const refresh = useCallback(async (): Promise<void> => {
    if (!active) return;
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
    renderErrorRef.current = null;
    setLoadingPath(targetPath);

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath;

    try {
      const readiness = await fetchVideoExportReadiness({
        projectPath: targetPath,
        presetId: activePresetId,
        signal: controller.signal,
      });
      if (!isCurrent()) return;
      applyReadinessSuccess(targetPath, readiness);
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
      applyReadinessFailure(targetPath, failure);
    } finally {
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
      if (mountedRef.current && requestIdRef.current === requestId) {
        setLoadingPath((cur) => (cur === targetPath ? null : cur));
      }
    }
  }, [
    active,
    activePresetId,
    applyReadinessFailure,
    applyReadinessSuccess,
    projectPath,
  ]);

  const updateDraft = useCallback(
    (patch: Partial<VideoExportDraft>) => {
      if (!active) return;
      setDraftByPath((prev) => {
        const base =
          (Object.hasOwn(prev, projectPath) ? prev[projectPath] : undefined) ??
          defaultDraft(initialClipId);
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, initialClipId, projectPath],
  );

  const setPresetId = useCallback(
    (presetId: VideoPresetId) => updateDraft({ presetId }),
    [updateDraft],
  );
  const setOutputName = useCallback(
    (outputName: string) => updateDraft({ outputName }),
    [updateDraft],
  );
  const setAllowHevcHardware = useCallback(
    (allowHevcHardware: boolean) => updateDraft({ allowHevcHardware }),
    [updateDraft],
  );
  const setHandoffFormat = useCallback(
    (handoffFormat: VideoHandoffFormat) => updateDraft({ handoffFormat }),
    [updateDraft],
  );
  const setSocialClipId = useCallback(
    (socialClipId: string) => updateDraft({ socialClipId }),
    [updateDraft],
  );
  const setSocialStartText = useCallback(
    (socialStartText: string) => updateDraft({ socialStartText }),
    [updateDraft],
  );
  const setSocialEndText = useCallback(
    (socialEndText: string) => updateDraft({ socialEndText }),
    [updateDraft],
  );
  const setSocialPresetId = useCallback(
    (socialPresetId: VideoPresetId) => updateDraft({ socialPresetId }),
    [updateDraft],
  );
  const setSocialWriteSidecar = useCallback(
    (socialWriteSidecar: boolean) => updateDraft({ socialWriteSidecar }),
    [updateDraft],
  );
  const setSocialBurnCaptions = useCallback(
    (socialBurnCaptions: boolean) => updateDraft({ socialBurnCaptions }),
    [updateDraft],
  );
  const setSocialMarkWord = useCallback(
    (socialMarkWord: boolean) => updateDraft({ socialMarkWord }),
    [updateDraft],
  );

  const runAction = useCallback(
    async <T>(
      action: (targetPath: string, signal: AbortSignal) => Promise<T>,
      onSuccess: (targetPath: string, result: T) => void,
    ): Promise<void> => {
      if (!active || mutationControllerRef.current !== null) return;
      const controller = new AbortController();
      mutationControllerRef.current = controller;
      const targetPath = projectPath;
      setBusyPath(targetPath);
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
            if (failure instanceof JobCancelledError) return null;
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
          renderErrorRef.current = outcome === undefined ? targetPath : null;
          setErrorOwner(renderErrorRef.current);
        }
      } finally {
        if (mutationControllerRef.current === controller) {
          mutationControllerRef.current = null;
        }
        if (mountedRef.current) {
          setBusyPath((cur) => (cur === targetPath ? null : cur));
        }
      }
    },
    [active, projectPath, runMutation],
  );

  const runExportPlan = useCallback(async (): Promise<void> => {
    await runAction(
      (targetPath, signal) =>
        planVideoExport({
          projectPath: targetPath,
          presetId: draft.presetId,
          allowHevcHardware: draft.allowHevcHardware,
          signal,
        }),
      (targetPath, planResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastPlan: planResult }),
        );
      },
    );
  }, [draft.allowHevcHardware, draft.presetId, runAction]);

  const renderExport = useCallback(async (): Promise<void> => {
    const cleanOutputPath = draft.outputName.trim();
    await runAction(
      (targetPath) =>
        renderVideoExport({
          projectPath: targetPath,
          presetId: draft.presetId,
          ...(cleanOutputPath ? { outputPath: cleanOutputPath } : {}),
          allowHevcHardware: draft.allowHevcHardware,
        }),
      (targetPath, renderResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastRender: renderResult }),
        );
      },
    );
  }, [draft.allowHevcHardware, draft.outputName, draft.presetId, runAction]);

  const runHandoffExport = useCallback(async (): Promise<void> => {
    await runAction(
      (targetPath, signal) =>
        exportVideoHandoff({
          projectPath: targetPath,
          fmt: draft.handoffFormat,
          signal,
        }),
      (targetPath, handoffResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastHandoff: handoffResult }),
        );
      },
    );
  }, [draft.handoffFormat, runAction]);

  const socialValidation = useMemo(() => validateSocialInputs(draft), [draft]);

  const runValidatedSocialAction = useCallback(
    async <T>(
      request: (
        targetPath: string,
        signal: AbortSignal,
        validated: {
          readonly clipId: string;
          readonly startSec: number;
          readonly endSec: number;
        },
      ) => Promise<T>,
      onSuccess: (targetPath: string, result: T) => void,
    ): Promise<void> => {
      if (!active) return;
      if (!socialValidation.ok) {
        renderErrorRef.current = projectPath;
        setErrorOwner(projectPath);
        setError(socialValidation.reason);
        return;
      }
      const validated = {
        clipId: socialValidation.clipId,
        startSec: socialValidation.startSec,
        endSec: socialValidation.endSec,
      };
      await runAction(
        (targetPath, signal) => request(targetPath, signal, validated),
        onSuccess,
      );
    },
    [active, projectPath, runAction, setError, socialValidation],
  );

  const runSocialClipPlan = useCallback(async (): Promise<void> => {
    await runValidatedSocialAction(
      (targetPath, signal, { clipId, startSec, endSec }) =>
        planVideoSocialClip({
          projectPath: targetPath,
          clipId,
          startSec,
          endSec,
          presetId: draft.socialPresetId,
          writeSidecar: draft.socialWriteSidecar,
          signal,
        }),
      (targetPath, socialResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastSocialClip: socialResult }),
        );
      },
    );
  }, [
    draft.socialPresetId,
    draft.socialWriteSidecar,
    runValidatedSocialAction,
  ]);

  const renderSocialClip = useCallback(async (): Promise<void> => {
    await runValidatedSocialAction(
      (targetPath, _signal, { clipId, startSec, endSec }) =>
        renderVideoSocialClip({
          projectPath: targetPath,
          clipId,
          startSec,
          endSec,
          presetId: draft.socialPresetId,
          burnCaptions: draft.socialBurnCaptions,
          highlightActiveWord: draft.socialMarkWord,
          writeSidecar: draft.socialWriteSidecar,
          allowHevcHardware: draft.allowHevcHardware,
        }),
      (targetPath, renderResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastSocialRender: renderResult }),
        );
      },
    );
  }, [
    draft.allowHevcHardware,
    draft.socialBurnCaptions,
    draft.socialMarkWord,
    draft.socialPresetId,
    draft.socialWriteSidecar,
    runValidatedSocialAction,
  ]);

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const requested = active && busyPath === projectPath;
  const videoJob = useDawStore((state) => state.videoJob);
  const renderJob =
    active &&
    videoJob?.kind === "video_export" &&
    videoJob.project_path === projectPath &&
    isPipelineRunning(videoJob)
      ? videoJob
      : null;
  const busy = requested || renderJob !== null;
  const loading =
    active && (loadingPath === projectPath || settledPath !== projectPath);
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    renderJob,
    error: visibleError,
    readiness: visible ? (snapshot?.readiness ?? null) : null,
    draft,
    socialRangeError: socialValidation.ok ? null : socialValidation.reason,
    lastPlan: visible ? (snapshot?.lastPlan ?? null) : null,
    lastRender: visible ? (snapshot?.lastRender ?? null) : null,
    lastHandoff: visible ? (snapshot?.lastHandoff ?? null) : null,
    lastSocialClip: visible ? (snapshot?.lastSocialClip ?? null) : null,
    lastSocialRender: visible ? (snapshot?.lastSocialRender ?? null) : null,
    setPresetId,
    setOutputName,
    setAllowHevcHardware,
    setHandoffFormat,
    setSocialClipId,
    setSocialStartText,
    setSocialEndText,
    setSocialPresetId,
    setSocialWriteSidecar,
    setSocialBurnCaptions,
    setSocialMarkWord,
    refresh,
    runExportPlan,
    renderExport,
    runHandoffExport,
    runSocialClipPlan,
    renderSocialClip,
  };
}
