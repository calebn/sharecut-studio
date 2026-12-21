import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  addVideoOverlay,
  type BrandTemplateResponse,
  fetchVideoOverlays,
  type LowerThirdAlignWire,
  type OverlayCanvasAspect,
  type OverlayEntryResponse,
  type OverlayKindWire,
  type OverlayLayoutPlanResponse,
  type OverlayMutationResponse,
  planVideoOverlayLayout,
  removeVideoOverlay,
  updateVideoOverlay,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import {
  buildOverlayPatchOptions,
  type VideoOverlayEditDraft,
  type VideoOverlaySpeakerOption,
  validateAddInputs,
  validateEditInputs,
} from "../video/videoOverlaysDraft";
import { useProjectMutation } from "./useProjectMutation";

export type { VideoOverlayEditDraft, VideoOverlaySpeakerOption };

const LOAD_FAILED = "Couldn't read project overlays. Try again.";

type OverlaysSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly overlays: readonly OverlayEntryResponse[];
  readonly brandTemplate: BrandTemplateResponse | null;
  readonly overlaysDigest: string;
  readonly lastLayout: OverlayLayoutPlanResponse | null;
  readonly lastMutation: OverlayMutationResponse | null;
};

export type VideoOverlayDraft = {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startText: string;
  readonly endText: string;
  readonly mediaPath: string;
  readonly displayName: string;
  readonly subtitle: string;
  readonly alignment: LowerThirdAlignWire;
  readonly zText: string;
  readonly layoutTSecText: string;
  readonly layoutAspect: OverlayCanvasAspect;
};

export type UseVideoOverlaysOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly defaultSpeakerId?: string;
};

export type VideoOverlaysModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly overlays: readonly OverlayEntryResponse[];
  readonly brandTemplate: BrandTemplateResponse | null;
  readonly draft: VideoOverlayDraft;
  readonly addValidationError: string | null;
  readonly layoutValidationError: string | null;
  readonly editingOverlayId: string | null;
  readonly editDraft: VideoOverlayEditDraft | null;
  readonly editValidationError: string | null;
  readonly lastLayout: OverlayLayoutPlanResponse | null;
  readonly lastMutation: OverlayMutationResponse | null;
  readonly setKind: (kind: OverlayKindWire) => void;
  readonly setRef: (ref: string) => void;
  readonly setStartText: (value: string) => void;
  readonly setEndText: (value: string) => void;
  readonly setMediaPath: (value: string) => void;
  readonly setDisplayName: (value: string) => void;
  readonly setSubtitle: (value: string) => void;
  readonly setAlignment: (alignment: LowerThirdAlignWire) => void;
  readonly setZText: (value: string) => void;
  readonly setLayoutTSecText: (value: string) => void;
  readonly setLayoutAspect: (aspect: OverlayCanvasAspect) => void;
  readonly startEditingOverlay: (overlayId: string) => void;
  readonly cancelEditingOverlay: () => void;
  readonly setEditStartText: (value: string) => void;
  readonly setEditEndText: (value: string) => void;
  readonly setEditZText: (value: string) => void;
  readonly setEditRef: (value: string) => void;
  readonly saveOverlayEdit: () => Promise<void>;
  readonly refresh: () => Promise<void>;
  readonly addOverlay: () => Promise<void>;
  readonly removeOverlay: (overlayId: string) => Promise<void>;
  readonly previewLayout: () => Promise<void>;
};

const EMPTY_OVERLAYS: readonly OverlayEntryResponse[] = [];

function ownValue<T>(
  record: Readonly<Record<string, T>>,
  key: string,
): T | undefined {
  return Object.hasOwn(record, key) ? record[key] : undefined;
}

function seedEditDraft(overlay: OverlayEntryResponse): VideoOverlayEditDraft {
  return {
    startText: String(overlay.start_sec),
    endText: String(overlay.end_sec),
    zText: String(overlay.z),
    ref: overlay.ref,
  };
}

function defaultDraft(defaultSpeakerId: string): VideoOverlayDraft {
  return {
    kind: "lower_third",
    ref: defaultSpeakerId.trim() || "speaker-1",
    startText: "0",
    endText: "4",
    mediaPath: "",
    displayName: "",
    subtitle: "",
    alignment: "left",
    zText: "0",
    layoutTSecText: "1",
    layoutAspect: "16:9",
  };
}

function sortOverlays(
  overlays: readonly OverlayEntryResponse[],
): readonly OverlayEntryResponse[] {
  return [...overlays].sort((a, b) => {
    if (a.z !== b.z) return a.z - b.z;
    if (a.start_sec !== b.start_sec) return a.start_sec - b.start_sec;
    if (a.end_sec !== b.end_sec) return a.end_sec - b.end_sec;
    return a.id.localeCompare(b.id);
  });
}

function validateLayoutInput(
  draft: VideoOverlayDraft,
):
  | { readonly ok: true; readonly tSec: number }
  | { readonly ok: false; readonly reason: string } {
  const raw = draft.layoutTSecText.trim();
  if (!raw) {
    return { ok: false, reason: "Enter a preview timestamp in seconds." };
  }
  const tSec = Number(raw);
  if (!Number.isFinite(tSec) || tSec < 0) {
    return {
      ok: false,
      reason: "Preview timestamp must be zero or greater.",
    };
  }
  return { ok: true, tSec };
}

/**
 * Host-only Video Overlays & Lower Thirds hook (`VID-18` Slice 4):
 * loads overlays on active host video projects, enforces `visible === false`
 * sovereignty, and coordinates add/remove/layout preview mutations cleanly.
 */
export function useVideoOverlays(
  options: UseVideoOverlaysOptions,
): VideoOverlaysModel {
  const { enabled, projectPath, defaultSpeakerId = "speaker-1" } = options;

  const [snapshot, setSnapshot] = useState<OverlaysSnapshot | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [loadingPath, setLoadingPath] = useState<string | null>(null);
  const [draftByPath, setDraftByPath] = useState<
    Readonly<Record<string, VideoOverlayDraft>>
  >({});
  const [editingIdByPath, setEditingIdByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [editDraftByPath, setEditDraftByPath] = useState<
    Readonly<Record<string, VideoOverlayEditDraft>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-overlays");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);
  const editingIdByPathRef = useRef(editingIdByPath);
  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    editingIdByPathRef.current = editingIdByPath;
  }, [editingIdByPath]);

  const draft = useMemo<VideoOverlayDraft>(() => {
    const stored = ownValue(draftByPath, projectPath);
    if (stored) return stored;
    return defaultDraft(defaultSpeakerId);
  }, [defaultSpeakerId, draftByPath, projectPath]);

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

    fetchVideoOverlays({
      projectPath,
      signal: controller.signal,
    })
      .then(
        (listResp) => {
          if (!isCurrent()) return;
          const visible = listResp.visible === true;
          setSnapshot((prev) => ({
            projectPath,
            visible,
            overlays: visible
              ? sortOverlays(listResp.overlays ?? EMPTY_OVERLAYS)
              : EMPTY_OVERLAYS,
            brandTemplate: visible ? (listResp.brand_template ?? null) : null,
            overlaysDigest: listResp.overlays_digest ?? "",
            lastLayout:
              prev?.projectPath === projectPath ? prev.lastLayout : null,
            lastMutation:
              prev?.projectPath === projectPath ? prev.lastMutation : null,
          }));
          setSettledKey(projectPath);
          setErrorOwner(null);
          setError(null);
        },
        (failure: unknown) => {
          if (!isCurrent() || isAbortError(failure)) return;
          setSettledKey(projectPath);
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
  }, [active, projectPath, setError]);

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
      const listResp = await fetchVideoOverlays({
        projectPath: targetPath,
        signal: controller.signal,
      });
      if (!isCurrent()) return;
      const visible = listResp.visible === true;
      setSnapshot((prev) => ({
        projectPath: targetPath,
        visible,
        overlays: visible
          ? sortOverlays(listResp.overlays ?? EMPTY_OVERLAYS)
          : EMPTY_OVERLAYS,
        brandTemplate: visible ? (listResp.brand_template ?? null) : null,
        overlaysDigest: listResp.overlays_digest ?? "",
        lastLayout: prev?.projectPath === targetPath ? prev.lastLayout : null,
        lastMutation:
          prev?.projectPath === targetPath ? prev.lastMutation : null,
      }));
      setSettledKey(targetPath);
      setErrorOwner(null);
      setError(null);
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
      setSettledKey(targetPath);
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
  }, [active, projectPath, setError]);

  const updateDraft = useCallback(
    (patch: Partial<VideoOverlayDraft>) => {
      if (!active) return;
      setDraftByPath((prev) => {
        const base =
          ownValue(prev, projectPath) ?? defaultDraft(defaultSpeakerId);
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, defaultSpeakerId, projectPath],
  );

  const setKind = useCallback(
    (kind: OverlayKindWire) => updateDraft({ kind }),
    [updateDraft],
  );
  const setRef = useCallback(
    (ref: string) => updateDraft({ ref }),
    [updateDraft],
  );
  const setStartText = useCallback(
    (startText: string) => updateDraft({ startText }),
    [updateDraft],
  );
  const setEndText = useCallback(
    (endText: string) => updateDraft({ endText }),
    [updateDraft],
  );
  const setMediaPath = useCallback(
    (mediaPath: string) => updateDraft({ mediaPath }),
    [updateDraft],
  );
  const setDisplayName = useCallback(
    (displayName: string) => updateDraft({ displayName }),
    [updateDraft],
  );
  const setSubtitle = useCallback(
    (subtitle: string) => updateDraft({ subtitle }),
    [updateDraft],
  );
  const setAlignment = useCallback(
    (alignment: LowerThirdAlignWire) => updateDraft({ alignment }),
    [updateDraft],
  );
  const setZText = useCallback(
    (zText: string) => updateDraft({ zText }),
    [updateDraft],
  );
  const setLayoutTSecText = useCallback(
    (layoutTSecText: string) => updateDraft({ layoutTSecText }),
    [updateDraft],
  );
  const setLayoutAspect = useCallback(
    (layoutAspect: OverlayCanvasAspect) => updateDraft({ layoutAspect }),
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

  const clearEditingForPath = useCallback((targetPath: string) => {
    setEditingIdByPath((prev) => {
      if (!Object.hasOwn(prev, targetPath)) return prev;
      const next = { ...prev };
      delete next[targetPath];
      return next;
    });
    setEditDraftByPath((prev) => {
      if (!Object.hasOwn(prev, targetPath)) return prev;
      const next = { ...prev };
      delete next[targetPath];
      return next;
    });
  }, []);

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const overlays = visible
    ? (snapshot?.overlays ?? EMPTY_OVERLAYS)
    : EMPTY_OVERLAYS;

  const rawEditingId = active
    ? (ownValue(editingIdByPath, projectPath) ?? null)
    : null;
  const activeEditingOverlay = useMemo(
    () =>
      rawEditingId === null
        ? null
        : (overlays.find((ov) => ov.id === rawEditingId) ?? null),
    [overlays, rawEditingId],
  );
  const editingOverlayId = activeEditingOverlay?.id ?? null;
  const rawEditDraft = active
    ? (ownValue(editDraftByPath, projectPath) ?? null)
    : null;
  const editDraft = activeEditingOverlay !== null ? rawEditDraft : null;

  const startEditingOverlay = useCallback(
    (overlayId: string) => {
      if (!active) return;
      const overlay = overlays.find((ov) => ov.id === overlayId);
      if (!overlay) return;
      setEditingIdByPath((prev) => ({ ...prev, [projectPath]: overlay.id }));
      setEditDraftByPath((prev) => ({
        ...prev,
        [projectPath]: seedEditDraft(overlay),
      }));
    },
    [active, overlays, projectPath],
  );

  const cancelEditingOverlay = useCallback(() => {
    if (!active) return;
    clearEditingForPath(projectPath);
  }, [active, clearEditingForPath, projectPath]);

  const updateEditDraft = useCallback(
    (patch: Partial<VideoOverlayEditDraft>) => {
      if (!active || !activeEditingOverlay) return;
      setEditDraftByPath((prev) => {
        const base =
          ownValue(prev, projectPath) ?? seedEditDraft(activeEditingOverlay);
        return { ...prev, [projectPath]: { ...base, ...patch } };
      });
    },
    [active, activeEditingOverlay, projectPath],
  );

  const setEditStartText = useCallback(
    (startText: string) => updateEditDraft({ startText }),
    [updateEditDraft],
  );
  const setEditEndText = useCallback(
    (endText: string) => updateEditDraft({ endText }),
    [updateEditDraft],
  );
  const setEditZText = useCallback(
    (zText: string) => updateEditDraft({ zText }),
    [updateEditDraft],
  );
  const setEditRef = useCallback(
    (ref: string) => updateEditDraft({ ref }),
    [updateEditDraft],
  );

  const addValidation = useMemo(() => validateAddInputs(draft), [draft]);
  const layoutValidation = useMemo(() => validateLayoutInput(draft), [draft]);
  const editValidation = useMemo(
    () =>
      activeEditingOverlay && editDraft
        ? validateEditInputs(activeEditingOverlay.kind, editDraft)
        : null,
    [activeEditingOverlay, editDraft],
  );

  const addOverlay = useCallback(async (): Promise<void> => {
    if (!active) return;
    if (!addValidation.ok) {
      setErrorOwner(projectPath);
      setError(addValidation.reason);
      return;
    }
    const { ref, startSec, endSec, z } = addValidation;
    await runAction(
      (targetPath, signal) =>
        addVideoOverlay({
          projectPath: targetPath,
          kind: draft.kind,
          ref,
          startSec,
          endSec,
          z,
          mediaPath:
            draft.kind === "lower_third"
              ? undefined
              : draft.mediaPath.trim() || undefined,
          displayName:
            draft.kind === "lower_third"
              ? draft.displayName.trim() || undefined
              : undefined,
          subtitle: draft.kind === "lower_third" ? draft.subtitle.trim() : "",
          alignment: draft.kind === "lower_third" ? draft.alignment : "left",
          aspect: draft.layoutAspect,
          signal,
        }),
      (targetPath, mutResp) => {
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          overlays: sortOverlays(mutResp.overlays),
          brandTemplate:
            prev?.projectPath === targetPath ? prev.brandTemplate : null,
          overlaysDigest: mutResp.overlays_digest,
          lastLayout: prev?.projectPath === targetPath ? prev.lastLayout : null,
          lastMutation: mutResp,
        }));
      },
    );
  }, [
    active,
    addValidation,
    draft.alignment,
    draft.displayName,
    draft.kind,
    draft.layoutAspect,
    draft.mediaPath,
    draft.subtitle,
    projectPath,
    runAction,
    setError,
  ]);

  const saveOverlayEdit = useCallback(async (): Promise<void> => {
    if (!active || !activeEditingOverlay || !editDraft || !editValidation) {
      return;
    }
    if (!editValidation.ok) {
      setErrorOwner(projectPath);
      setError(editValidation.reason);
      return;
    }
    const overlaySnapshot = activeEditingOverlay;
    const { ref, startSec, endSec, z } = editValidation;
    await runAction(
      (targetPath, signal) =>
        updateVideoOverlay(
          buildOverlayPatchOptions({
            projectPath: targetPath,
            overlay: overlaySnapshot,
            ref,
            startSec,
            endSec,
            z,
            aspect: draft.layoutAspect,
            signal,
          }),
        ),
      (targetPath, mutResp) => {
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          overlays: sortOverlays(mutResp.overlays),
          brandTemplate:
            prev?.projectPath === targetPath ? prev.brandTemplate : null,
          overlaysDigest: mutResp.overlays_digest,
          lastLayout: prev?.projectPath === targetPath ? prev.lastLayout : null,
          lastMutation: mutResp,
        }));
        clearEditingForPath(targetPath);
      },
    );
  }, [
    active,
    activeEditingOverlay,
    clearEditingForPath,
    draft.layoutAspect,
    editDraft,
    editValidation,
    projectPath,
    runAction,
    setError,
  ]);

  const removeOverlay = useCallback(
    async (overlayId: string): Promise<void> => {
      await runAction(
        (targetPath, signal) =>
          removeVideoOverlay({
            projectPath: targetPath,
            overlayId,
            signal,
          }),
        (targetPath, mutResp) => {
          setSnapshot((prev) => ({
            projectPath: targetPath,
            visible: prev?.projectPath === targetPath ? prev.visible : true,
            overlays: sortOverlays(mutResp.overlays),
            brandTemplate:
              prev?.projectPath === targetPath ? prev.brandTemplate : null,
            overlaysDigest: mutResp.overlays_digest,
            lastLayout:
              prev?.projectPath === targetPath ? prev.lastLayout : null,
            lastMutation: mutResp,
          }));
          if (ownValue(editingIdByPathRef.current, targetPath) === overlayId) {
            clearEditingForPath(targetPath);
          }
        },
      );
    },
    [clearEditingForPath, runAction],
  );

  const previewLayout = useCallback(async (): Promise<void> => {
    if (!active) return;
    if (!layoutValidation.ok) {
      setErrorOwner(projectPath);
      setError(layoutValidation.reason);
      return;
    }
    const { tSec } = layoutValidation;
    await runAction(
      (targetPath, signal) =>
        planVideoOverlayLayout({
          projectPath: targetPath,
          tSec,
          aspect: draft.layoutAspect,
          alignment: draft.alignment,
          signal,
        }),
      (targetPath, layoutResp) => {
        setSnapshot((prev) => ({
          projectPath: targetPath,
          visible: prev?.projectPath === targetPath ? prev.visible : true,
          overlays:
            prev?.projectPath === targetPath ? prev.overlays : EMPTY_OVERLAYS,
          brandTemplate: layoutResp.brand_template,
          overlaysDigest: layoutResp.overlays_digest,
          lastLayout: layoutResp,
          lastMutation:
            prev?.projectPath === targetPath ? prev.lastMutation : null,
        }));
      },
    );
  }, [
    active,
    draft.alignment,
    draft.layoutAspect,
    layoutValidation,
    projectPath,
    runAction,
    setError,
  ]);

  const busy = active && busyPath === projectPath;
  const loading =
    active && (loadingPath === projectPath || settledKey !== projectPath);
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    overlays,
    brandTemplate: visible ? (snapshot?.brandTemplate ?? null) : null,
    draft,
    addValidationError: addValidation.ok ? null : addValidation.reason,
    layoutValidationError: layoutValidation.ok ? null : layoutValidation.reason,
    editingOverlayId,
    editDraft,
    editValidationError:
      editValidation && !editValidation.ok ? editValidation.reason : null,
    lastLayout: visible ? (snapshot?.lastLayout ?? null) : null,
    lastMutation: visible ? (snapshot?.lastMutation ?? null) : null,
    setKind,
    setRef,
    setStartText,
    setEndText,
    setMediaPath,
    setDisplayName,
    setSubtitle,
    setAlignment,
    setZText,
    setLayoutTSecText,
    setLayoutAspect,
    startEditingOverlay,
    cancelEditingOverlay,
    setEditStartText,
    setEditEndText,
    setEditZText,
    setEditRef,
    saveOverlayEdit,
    refresh,
    addOverlay,
    removeOverlay,
    previewLayout,
  };
}
