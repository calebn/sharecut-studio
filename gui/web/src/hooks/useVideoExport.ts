import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  type ProjectChunkExportPlanResponse,
  planVideoExport,
  planVideoSocialClip,
  type SocialVideoClipPlanResponse,
  type VideoExportReadinessResponse,
  type VideoHandoffExportResponse,
  type VideoHandoffFormat,
  type VideoPresetId,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't check video export readiness. Try again.";

type ExportSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly readiness: VideoExportReadinessResponse | null;
  readonly lastPlan: ProjectChunkExportPlanResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialClip: SocialVideoClipPlanResponse | null;
};

export type VideoExportDraft = {
  readonly presetId: VideoPresetId;
  readonly allowHevcHardware: boolean;
  readonly handoffFormat: VideoHandoffFormat;
  readonly socialClipId: string;
  readonly socialStartText: string;
  readonly socialEndText: string;
  readonly socialPresetId: VideoPresetId;
  readonly socialWriteSidecar: boolean;
};

export type UseVideoExportOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialClipId?: string;
};

export type VideoExportModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly readiness: VideoExportReadinessResponse | null;
  readonly draft: VideoExportDraft;
  readonly socialRangeError: string | null;
  readonly lastPlan: ProjectChunkExportPlanResponse | null;
  readonly lastHandoff: VideoHandoffExportResponse | null;
  readonly lastSocialClip: SocialVideoClipPlanResponse | null;
  readonly setPresetId: (presetId: VideoPresetId) => void;
  readonly setAllowHevcHardware: (allow: boolean) => void;
  readonly setHandoffFormat: (fmt: VideoHandoffFormat) => void;
  readonly setSocialClipId: (clipId: string) => void;
  readonly setSocialStartText: (value: string) => void;
  readonly setSocialEndText: (value: string) => void;
  readonly setSocialPresetId: (presetId: VideoPresetId) => void;
  readonly setSocialWriteSidecar: (write: boolean) => void;
  readonly refresh: () => Promise<void>;
  readonly runExportPlan: () => Promise<void>;
  readonly runHandoffExport: () => Promise<void>;
  readonly runSocialClipPlan: () => Promise<void>;
};

function defaultDraft(initialClipId: string): VideoExportDraft {
  return {
    presetId: "youtube_1080p",
    allowHevcHardware: false,
    handoffFormat: "otio",
    socialClipId: initialClipId.trim() || "clip-1",
    socialStartText: "0",
    socialEndText: "15",
    socialPresetId: "social_vertical",
    socialWriteSidecar: false,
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
  const { enabled, projectPath, initialClipId = "clip-1" } = options;

  const [snapshot, setSnapshot] = useState<ExportSnapshot | null>(null);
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

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const active = enabled && projectPath.trim() !== "";

  const draft = useMemo<VideoExportDraft>(() => {
    const stored = draftByPath[projectPath];
    if (stored) return stored;
    return defaultDraft(initialClipId);
  }, [draftByPath, initialClipId, projectPath]);

  const activePresetId = draft.presetId;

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
          setSnapshot((prev) => ({
            projectPath,
            visible: readiness.visible === true,
            readiness: readiness.visible === true ? readiness : null,
            lastPlan: prev?.projectPath === projectPath ? prev.lastPlan : null,
            lastHandoff:
              prev?.projectPath === projectPath ? prev.lastHandoff : null,
            lastSocialClip:
              prev?.projectPath === projectPath ? prev.lastSocialClip : null,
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
        if (mountedRef.current) {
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
  }, [active, activePresetId, projectPath, setError]);

  const refresh = useCallback(async (): Promise<void> => {
    if (!active) return;
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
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
      setSnapshot((prev) => ({
        projectPath: targetPath,
        visible: readiness.visible === true,
        readiness: readiness.visible === true ? readiness : null,
        lastPlan: prev?.projectPath === targetPath ? prev.lastPlan : null,
        lastHandoff: prev?.projectPath === targetPath ? prev.lastHandoff : null,
        lastSocialClip:
          prev?.projectPath === targetPath ? prev.lastSocialClip : null,
      }));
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
      if (mountedRef.current) {
        setLoadingPath((cur) => (cur === targetPath ? null : cur));
      }
    }
  }, [active, activePresetId, projectPath, setError]);

  const updateDraft = useCallback(
    (patch: Partial<VideoExportDraft>) => {
      if (!active) return;
      setDraftByPath((prev) => {
        const base = prev[projectPath] ?? defaultDraft(initialClipId);
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, initialClipId, projectPath],
  );

  const setPresetId = useCallback(
    (presetId: VideoPresetId) => updateDraft({ presetId }),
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
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          readiness: prev?.projectPath === targetPath ? prev.readiness : null,
          lastPlan: planResult,
          lastHandoff:
            prev?.projectPath === targetPath ? prev.lastHandoff : null,
          lastSocialClip:
            prev?.projectPath === targetPath ? prev.lastSocialClip : null,
        }));
      },
    );
  }, [draft.allowHevcHardware, draft.presetId, runAction]);

  const runHandoffExport = useCallback(async (): Promise<void> => {
    await runAction(
      (targetPath, signal) =>
        exportVideoHandoff({
          projectPath: targetPath,
          fmt: draft.handoffFormat,
          signal,
        }),
      (targetPath, handoffResult) => {
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          readiness: prev?.projectPath === targetPath ? prev.readiness : null,
          lastPlan: prev?.projectPath === targetPath ? prev.lastPlan : null,
          lastHandoff: handoffResult,
          lastSocialClip:
            prev?.projectPath === targetPath ? prev.lastSocialClip : null,
        }));
      },
    );
  }, [draft.handoffFormat, runAction]);

  const socialValidation = useMemo(() => validateSocialInputs(draft), [draft]);

  const runSocialClipPlan = useCallback(async (): Promise<void> => {
    if (!active) return;
    if (!socialValidation.ok) {
      setErrorOwner(projectPath);
      setError(socialValidation.reason);
      return;
    }
    const { clipId, startSec, endSec } = socialValidation;
    await runAction(
      (targetPath, signal) =>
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
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          readiness: prev?.projectPath === targetPath ? prev.readiness : null,
          lastPlan: prev?.projectPath === targetPath ? prev.lastPlan : null,
          lastHandoff:
            prev?.projectPath === targetPath ? prev.lastHandoff : null,
          lastSocialClip: socialResult,
        }));
      },
    );
  }, [
    active,
    draft.socialPresetId,
    draft.socialWriteSidecar,
    projectPath,
    runAction,
    setError,
    socialValidation,
  ]);

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const busy = active && busyPath === projectPath;
  const loading = active && loadingPath === projectPath;
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    readiness: visible ? (snapshot?.readiness ?? null) : null,
    draft,
    socialRangeError: socialValidation.ok ? null : socialValidation.reason,
    lastPlan: visible ? (snapshot?.lastPlan ?? null) : null,
    lastHandoff: visible ? (snapshot?.lastHandoff ?? null) : null,
    lastSocialClip: visible ? (snapshot?.lastSocialClip ?? null) : null,
    setPresetId,
    setAllowHevcHardware,
    setHandoffFormat,
    setSocialClipId,
    setSocialStartText,
    setSocialEndText,
    setSocialPresetId,
    setSocialWriteSidecar,
    refresh,
    runExportPlan,
    runHandoffExport,
    runSocialClipPlan,
  };
}
