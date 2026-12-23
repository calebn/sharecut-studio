import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  type BrandTemplateResponse,
  fetchVideoOverlays,
  type OverlayCanvasAspect,
  type OverlayEntryResponse,
  type OverlayKindWire,
  type OverlayLayoutPlanResponse,
  planVideoOverlayLayout,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { type ToastKey, toastCopy } from "../utils/toastCatalog";
import {
  lowerThirdTextPayload,
  type OverlayCommand,
  overlayEditCommand,
  sendOverlayCommand,
} from "../video/overlayCommands";
import { announceVideoEdit } from "../video/videoEdits";
import {
  type LowerThirdTextDraft,
  type VideoOverlayEditDraft,
  type VideoOverlaySpeakerOption,
  validateAddInputs,
  validateEditInputs,
} from "../video/videoOverlaysDraft";
import { useProjectMutation } from "./useProjectMutation";

export type { VideoOverlayEditDraft, VideoOverlaySpeakerOption };

const DONE_TOAST = {
  add: "overlay.added",
  move: "overlay.moved",
  trim: "overlay.trimmed",
  update: "overlay.changed",
  remove: "overlay.removed",
} as const satisfies Record<OverlayCommand["kind"], ToastKey>;

const LOAD_FAILED = "Couldn't read project overlays. Try again.";

type OverlaysSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly overlays: readonly OverlayEntryResponse[];
  readonly brandTemplate: BrandTemplateResponse | null;
  readonly overlaysDigest: string;
  readonly lastLayout: OverlayLayoutPlanResponse | null;
};

export type VideoOverlayDraft = LowerThirdTextDraft & {
  readonly kind: OverlayKindWire;
  readonly ref: string;
  readonly startText: string;
  readonly endText: string;
  readonly mediaPath: string;
  readonly sourceStartText: string;
  readonly zText: string;
  readonly layoutTSecText: string;
  readonly layoutAspect: OverlayCanvasAspect;
};

export type UseVideoOverlaysOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly defaultSpeakerId?: string;
  readonly isPhone?: boolean;
  /** Any edit can move overlays, so the list is read again when this changes. */
  readonly historyHead?: string | null;
};

export type VideoOverlaysModel = {
  readonly isPhone: boolean;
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
  readonly setKind: (kind: OverlayKindWire) => void;
  readonly setRef: (ref: string) => void;
  readonly setStartText: (value: string) => void;
  readonly setEndText: (value: string) => void;
  readonly setMediaPath: (value: string) => void;
  readonly setText: (text: Partial<LowerThirdTextDraft>) => void;
  readonly setSourceStartText: (value: string) => void;
  readonly setZText: (value: string) => void;
  readonly setLayoutTSecText: (value: string) => void;
  readonly setLayoutAspect: (aspect: OverlayCanvasAspect) => void;
  readonly startEditingOverlay: (overlayId: string) => void;
  readonly cancelEditingOverlay: () => void;
  readonly setEditStartText: (value: string) => void;
  readonly setEditEndText: (value: string) => void;
  readonly setEditZText: (value: string) => void;
  readonly setEditRef: (value: string) => void;
  readonly setEditSourceStartText: (value: string) => void;
  readonly setEditText: (text: Partial<LowerThirdTextDraft>) => void;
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
    sourceStartText: String(overlay.source_start ?? 0),
    name: overlay.name ?? "",
    subtitle: overlay.subtitle ?? "",
    alignment: overlay.align ?? "left",
  };
}

function defaultDraft(defaultSpeakerId: string): VideoOverlayDraft {
  return {
    kind: "lower_third",
    ref: defaultSpeakerId.trim() || "speaker-1",
    startText: "0",
    endText: "4",
    mediaPath: "",
    sourceStartText: "0",
    name: "",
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
 * sovereignty, sends the overlay document commands, and previews the layout.
 */
export function useVideoOverlays(
  options: UseVideoOverlaysOptions,
): VideoOverlaysModel {
  const {
    enabled,
    projectPath,
    defaultSpeakerId = "speaker-1",
    isPhone = false,
    historyHead = null,
  } = options;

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
  /** Only the fields typed in; the others follow the overlay, which a cut can move. */
  const [typedByPath, setTypedByPath] = useState<
    Readonly<Record<string, Partial<VideoOverlayEditDraft>>>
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

  // Not in the load effect: a command moves the history head before its own
  // reply is in, and would then cancel itself.
  useEffect(() => {
    projectPathRef.current = projectPath;
    return () => {
      mutationControllerRef.current?.abort();
      mutationControllerRef.current = null;
    };
  }, [active, projectPath]);

  useEffect(() => {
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
  }, [active, historyHead, projectPath, setError]);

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
  const setSourceStartText = useCallback(
    (sourceStartText: string) => updateDraft({ sourceStartText }),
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
    setTypedByPath((prev) => {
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
  const editDraft = useMemo<VideoOverlayEditDraft | null>(
    () =>
      activeEditingOverlay && {
        ...seedEditDraft(activeEditingOverlay),
        ...ownValue(typedByPath, projectPath),
      },
    [activeEditingOverlay, projectPath, typedByPath],
  );

  const startEditingOverlay = useCallback(
    (overlayId: string) => {
      if (!active) return;
      const overlay = overlays.find((ov) => ov.id === overlayId);
      if (!overlay) return;
      setEditingIdByPath((prev) => ({ ...prev, [projectPath]: overlay.id }));
      setTypedByPath((prev) => ({ ...prev, [projectPath]: {} }));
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
      setTypedByPath((prev) => ({
        ...prev,
        [projectPath]: { ...ownValue(prev, projectPath), ...patch },
      }));
    },
    [active, activeEditingOverlay, projectPath],
  );

  const setEditSourceStartText = useCallback(
    (sourceStartText: string) => updateEditDraft({ sourceStartText }),
    [updateEditDraft],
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

  const addValidation = useMemo(
    () => validateAddInputs(draft, { phoneSingleRow: isPhone }),
    [draft, isPhone],
  );
  const layoutValidation = useMemo(() => validateLayoutInput(draft), [draft]);
  const editValidation = useMemo(
    () =>
      activeEditingOverlay && editDraft
        ? validateEditInputs(activeEditingOverlay.kind, editDraft, {
            phoneSingleRow: isPhone,
          })
        : null,
    [activeEditingOverlay, editDraft, isPhone],
  );

  const sendCommand = useCallback(
    async (command: OverlayCommand): Promise<void> => {
      let applied = false;
      await runAction(
        (targetPath) => sendOverlayCommand(targetPath, command),
        (targetPath, reply) => {
          applied = !reply.queued;
          announceVideoEdit(reply, {
            done: toastCopy(DONE_TOAST[command.kind]),
            queued: toastCopy("overlay.queued"),
          });
          if (command.kind === "add") {
            // The next one is for someone else, or another clip.
            if (command.payload.kind === "lower_third") {
              updateDraft({ name: "", subtitle: "" });
            } else {
              updateDraft({ sourceStartText: "0" });
            }
          } else if (
            ownValue(editingIdByPathRef.current, targetPath) ===
            command.payload.overlay_id
          ) {
            clearEditingForPath(targetPath);
          }
        },
      );
      if (applied) await refresh();
    },
    [clearEditingForPath, refresh, runAction, updateDraft],
  );

  const addOverlay = useCallback(async (): Promise<void> => {
    if (!active) return;
    if (!addValidation.ok) {
      setErrorOwner(projectPath);
      setError(addValidation.reason);
      return;
    }
    const { ref, startSec, endSec, z, sourceStartSec } = addValidation;
    const mediaPath =
      draft.kind === "lower_third" ? "" : draft.mediaPath.trim();
    await sendCommand({
      kind: "add",
      payload: {
        kind: draft.kind,
        ref,
        start: startSec,
        end: endSec,
        z,
        ...(mediaPath ? { media_path: mediaPath } : {}),
        ...(sourceStartSec > 0 ? { source_start: sourceStartSec } : {}),
        ...(draft.kind === "lower_third" ? lowerThirdTextPayload(draft) : {}),
      },
    });
  }, [active, addValidation, draft, projectPath, sendCommand, setError]);

  const saveOverlayEdit = useCallback(async (): Promise<void> => {
    if (!active || !activeEditingOverlay || !editDraft || !editValidation) {
      return;
    }
    if (!editValidation.ok) {
      setErrorOwner(projectPath);
      setError(editValidation.reason);
      return;
    }
    const command = overlayEditCommand(activeEditingOverlay, {
      ...editValidation,
      sourceStartTyped:
        ownValue(typedByPath, projectPath)?.sourceStartText !== undefined,
      text: editDraft,
    });
    if (command) await sendCommand(command);
    else clearEditingForPath(projectPath);
  }, [
    active,
    activeEditingOverlay,
    clearEditingForPath,
    editDraft,
    editValidation,
    projectPath,
    sendCommand,
    setError,
    typedByPath,
  ]);

  const removeOverlay = useCallback(
    (overlayId: string): Promise<void> =>
      sendCommand({ kind: "remove", payload: { overlay_id: overlayId } }),
    [sendCommand],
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
          phoneSingleRow: isPhone,
          dropPhoneConflicts: isPhone,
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
        }));
      },
    );
  }, [
    active,
    draft.layoutAspect,
    isPhone,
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
    isPhone,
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
    setKind,
    setRef,
    setStartText,
    setEndText,
    setMediaPath,
    setText: updateDraft,
    setSourceStartText,
    setZText,
    setLayoutTSecText,
    setLayoutAspect,
    startEditingOverlay,
    cancelEditingOverlay,
    setEditStartText,
    setEditEndText,
    setEditZText,
    setEditRef,
    setEditText: updateEditDraft,
    setEditSourceStartText,
    saveOverlayEdit,
    refresh,
    addOverlay,
    removeOverlay,
    previewLayout,
  };
}
