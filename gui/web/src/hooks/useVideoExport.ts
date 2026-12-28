import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  JobCancelledError,
  jobFailure,
  parseFinishedVideoExport,
  type SocialVideoClipRenderResponse,
  type SocialVideoClipsRenderResponse,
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
  renderVideoSocialClips,
} from "../video/runVideoExport";
import { timeFieldText } from "../video/timeField";
import {
  outputNameReason,
  validateSocialClip,
  videoFileName,
} from "../video/videoExportDraft";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't check if the video can be exported. Try again.";

type ExportSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly readiness: VideoExportReadinessResponse | null;
  readonly lastRender: VideoExportRenderResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialRender: SocialVideoClipRenderResponse | null;
  readonly lastAllClips: SocialVideoClipsRenderResponse | null;
};

export type VideoExportDraft = {
  readonly presetId: VideoPresetId;
  readonly outputName: string;
  readonly handoffFormat: VideoHandoffFormat;
  /** Every approved clip at once, instead of the one with the name and times. */
  readonly allClips: boolean;
  readonly socialClipName: string;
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
  /** Why the episode's file can't have the name that was typed, or null. */
  readonly outputNameError: string | null;
  /** Why the clip can't be exported as it is typed, or null. */
  readonly socialClipError: string | null;
  readonly lastRender: VideoExportRenderResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialRender: SocialVideoClipRenderResponse | null;
  readonly lastAllClips: SocialVideoClipsRenderResponse | null;
  readonly setPresetId: (presetId: VideoPresetId) => void;
  readonly setOutputName: (outputName: string) => void;
  readonly setHandoffFormat: (fmt: VideoHandoffFormat) => void;
  readonly setAllClips: (all: boolean) => void;
  readonly setSocialClipName: (name: string) => void;
  readonly setSocialStartText: (value: string) => void;
  readonly setSocialEndText: (value: string) => void;
  readonly setSocialPresetId: (presetId: VideoPresetId) => void;
  readonly setSocialWriteSidecar: (write: boolean) => void;
  readonly setSocialBurnCaptions: (burn: boolean) => void;
  readonly setSocialMarkWord: (mark: boolean) => void;
  readonly refresh: () => Promise<void>;
  readonly renderExport: () => Promise<void>;
  readonly runHandoffExport: () => Promise<void>;
  readonly renderSocialClip: () => Promise<void>;
  readonly renderAllClips: () => Promise<void>;
};

const NEW_EXPORT_DRAFT: VideoExportDraft = {
  presetId: "youtube_1080p",
  outputName: "",
  handoffFormat: "otio",
  allClips: false,
  socialClipName: "Clip 1",
  socialStartText: timeFieldText(0),
  socialEndText: timeFieldText(15),
  socialPresetId: "social_vertical",
  socialWriteSidecar: false,
  socialBurnCaptions: false,
  socialMarkWord: true,
};

function mergeSnapshot(
  prev: ExportSnapshot | null,
  targetPath: string,
  patch: Partial<Omit<ExportSnapshot, "projectPath">>,
): ExportSnapshot {
  const same = prev?.projectPath === targetPath;
  return {
    projectPath: targetPath,
    visible: patch.visible ?? (same && prev ? prev.visible : false),
    readiness:
      patch.readiness !== undefined
        ? patch.readiness
        : same && prev
          ? prev.readiness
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
    lastSocialRender:
      patch.lastSocialRender !== undefined
        ? patch.lastSocialRender
        : same && prev
          ? prev.lastSocialRender
          : null,
    lastAllClips:
      patch.lastAllClips !== undefined
        ? patch.lastAllClips
        : same && prev
          ? prev.lastAllClips
          : null,
  };
}

/**
 * Host-only Video Export, Handoff & Social Clip hook (`VID-11` Slice 6):
 * checks readiness when the preset changes, and exports the episode, a clip
 * or the edit for another video editor, one at a time and with strict
 * cross-project state/error isolation.
 */
export function useVideoExport(
  options: UseVideoExportOptions,
): VideoExportModel {
  const { enabled, projectPath, readinessKey } = options;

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

  const draft = Object.hasOwn(draftByPath, projectPath)
    ? (draftByPath[projectPath] ?? NEW_EXPORT_DRAFT)
    : NEW_EXPORT_DRAFT;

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

  // Also what an earlier visit to the tab or the page before a reload exported. An assistant's
  // export runs in its own call, without a job, so it isn't here.
  const showFinished = useCallback(
    (finished: PipelineJobSnapshot | null) => {
      if (!active || finished?.project_path !== projectPath) return;
      let made: ReturnType<typeof parseFinishedVideoExport>;
      try {
        made = parseFinishedVideoExport(finished.result);
      } catch {
        return; // another version of ShareCut made it
      }
      setSnapshot((prev) => mergeSnapshot(prev, projectPath, made));
    },
    [active, projectPath],
  );
  const lastEpisode = useDawStore((state) => state.finishedVideoExport);
  useEffect(() => showFinished(lastEpisode), [lastEpisode, showFinished]);
  const lastClip = useDawStore((state) => state.finishedClipExport);
  useEffect(() => showFinished(lastClip), [lastClip, showFinished]);

  const videoJob = useDawStore((state) => state.videoJob);
  const exportJob =
    active &&
    videoJob?.kind === "video_export" &&
    videoJob.project_path === projectPath
      ? videoJob
      : null;
  const exportJobId = exportJob?.id;
  const exportFailure =
    exportJob?.status === "error"
      ? errorMessage(jobFailure(exportJob, "Video export failed."))
      : null;
  // The last export failed, also one that another visit to the tab started. A newer one clears it.
  useEffect(() => {
    if (exportJobId === undefined) return;
    if (exportFailure === null && renderErrorRef.current !== projectPath)
      return;
    renderErrorRef.current = exportFailure === null ? null : projectPath;
    setErrorOwner(renderErrorRef.current);
    setError(exportFailure);
  }, [exportFailure, exportJobId, projectPath, setError]);

  const updateDraft = useCallback(
    (patch: Partial<VideoExportDraft>) => {
      if (!active) return;
      setDraftByPath((prev) => {
        const base =
          (Object.hasOwn(prev, projectPath) ? prev[projectPath] : undefined) ??
          NEW_EXPORT_DRAFT;
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, projectPath],
  );

  const setPresetId = useCallback(
    (presetId: VideoPresetId) => updateDraft({ presetId }),
    [updateDraft],
  );
  const setOutputName = useCallback(
    (outputName: string) => updateDraft({ outputName }),
    [updateDraft],
  );
  const setHandoffFormat = useCallback(
    (handoffFormat: VideoHandoffFormat) => updateDraft({ handoffFormat }),
    [updateDraft],
  );
  const setAllClips = useCallback(
    (allClips: boolean) => updateDraft({ allClips }),
    [updateDraft],
  );
  const setSocialClipName = useCallback(
    (socialClipName: string) => updateDraft({ socialClipName }),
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

  const outputNameError = outputNameReason(draft.outputName);
  const renderExport = useCallback(async (): Promise<void> => {
    if (outputNameError !== null) return;
    const name = draft.outputName.trim();
    await runAction(
      (targetPath) =>
        renderVideoExport({
          projectPath: targetPath,
          presetId: draft.presetId,
          ...(name ? { outputPath: videoFileName(name) } : {}),
        }),
      (targetPath, renderResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, { lastRender: renderResult }),
        );
      },
    );
  }, [draft.outputName, draft.presetId, outputNameError, runAction]);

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

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const readiness = visible ? (snapshot?.readiness ?? null) : null;
  const episodeSec = readiness?.duration_sec ?? 0;
  const socialClip = useMemo(
    () => validateSocialClip(draft, episodeSec),
    [draft, episodeSec],
  );

  const renderSocialClip = useCallback(async (): Promise<void> => {
    if (!socialClip.ok) return;
    const { clipId, startSec, endSec } = socialClip;
    await runAction(
      (targetPath) =>
        renderVideoSocialClip({
          projectPath: targetPath,
          clipId,
          startSec,
          endSec,
          presetId: draft.socialPresetId,
          burnCaptions: draft.socialBurnCaptions,
          highlightActiveWord: draft.socialMarkWord,
          writeSidecar: draft.socialWriteSidecar,
        }),
      (targetPath, renderResult) => {
        setSnapshot((prev) =>
          mergeSnapshot(prev, targetPath, {
            lastSocialRender: renderResult,
            lastAllClips: null,
          }),
        );
      },
    );
  }, [
    draft.socialBurnCaptions,
    draft.socialMarkWord,
    draft.socialPresetId,
    draft.socialWriteSidecar,
    runAction,
    socialClip,
  ]);

  const renderAllClips = useCallback(
    () =>
      runAction(
        (targetPath) =>
          renderVideoSocialClips({
            projectPath: targetPath,
            presetId: draft.socialPresetId,
            burnCaptions: draft.socialBurnCaptions,
            highlightActiveWord: draft.socialMarkWord,
          }),
        (targetPath, lastAllClips) =>
          setSnapshot((prev) =>
            mergeSnapshot(prev, targetPath, {
              lastAllClips,
              lastSocialRender: null,
            }),
          ),
      ),
    [
      draft.socialBurnCaptions,
      draft.socialMarkWord,
      draft.socialPresetId,
      runAction,
    ],
  );

  const requested = active && busyPath === projectPath;
  const renderJob = isPipelineRunning(exportJob) ? exportJob : null;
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
    readiness,
    draft,
    outputNameError,
    socialClipError: socialClip.ok ? null : socialClip.reason,
    lastRender: visible ? (snapshot?.lastRender ?? null) : null,
    lastHandoff: visible ? (snapshot?.lastHandoff ?? null) : null,
    lastSocialRender: visible ? (snapshot?.lastSocialRender ?? null) : null,
    lastAllClips: visible ? (snapshot?.lastAllClips ?? null) : null,
    setPresetId,
    setOutputName,
    setHandoffFormat,
    setAllClips,
    setSocialClipName,
    setSocialStartText,
    setSocialEndText,
    setSocialPresetId,
    setSocialWriteSidecar,
    setSocialBurnCaptions,
    setSocialMarkWord,
    refresh,
    renderExport,
    runHandoffExport,
    renderSocialClip,
    renderAllClips,
  };
}
