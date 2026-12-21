import { useEffect, useRef, useState } from "react";
import {
  type CameraSegmentContinuitySnapshot,
  evaluateCameraSegmentReclaim,
  fetchCameraSegmentContinuity,
  fetchVideoCameras,
  type SegmentReclaimEvaluationResponse,
  type SegmentTransportResponse,
  selectSegmentLandingTransport,
  type VideoCameraResponse,
} from "../api";
import { ApiError, errorMessage, isAbortError } from "../utils/apiError";
import { omitRecordKey, ownGet } from "../video/monitorHelpers";
import { normalizeFocusId } from "../video/videoReframeMath";
import { useProjectMutation } from "./useProjectMutation";

function emptyContinuity(cameraId: string): CameraSegmentContinuitySnapshot {
  return {
    visible: true,
    take_id: "",
    camera_id: cameraId,
    spans: [],
    rung_sequence: [],
    rung_transition_count: 0,
    missing_segment_indices: [],
    has_gaps: false,
    total_playable_duration_sec: 0,
    remux_required: false,
  };
}

function isZeroSegmentContinuityError(failure: unknown): boolean {
  return (
    failure instanceof ApiError &&
    failure.status === 400 &&
    failure.code === "invalid_arguments" &&
    /has no landed segments/i.test(failure.message)
  );
}

async function loadLandingSnapshot(options: {
  readonly projectPath: string;
  readonly preferredId: string | null;
  readonly signal: AbortSignal;
}): Promise<{
  readonly snapshot: SegmentLandingSnapshot;
  readonly continuityError: string | null;
}> {
  const { projectPath, preferredId, signal } = options;
  const camSnap = await fetchVideoCameras(projectPath, signal);
  if (!camSnap.visible || camSnap.cameras.length === 0) {
    return {
      snapshot: {
        projectPath,
        visible: false,
        cameras: EMPTY_CAMERAS,
        cameraId: null,
        continuity: null,
      },
      continuityError: null,
    };
  }
  const chosenCameraId = pickCameraId(camSnap.cameras, preferredId);
  if (!chosenCameraId) {
    return {
      snapshot: {
        projectPath,
        visible: false,
        cameras: EMPTY_CAMERAS,
        cameraId: null,
        continuity: null,
      },
      continuityError: null,
    };
  }
  try {
    const continuity = await fetchCameraSegmentContinuity({
      projectPath,
      cameraId: chosenCameraId,
      signal,
    });
    return {
      snapshot: {
        projectPath,
        visible: continuity.visible,
        cameras: continuity.visible ? camSnap.cameras : EMPTY_CAMERAS,
        cameraId: continuity.visible ? chosenCameraId : null,
        continuity: continuity.visible ? continuity : null,
      },
      continuityError: null,
    };
  } catch (failure: unknown) {
    if (isAbortError(failure) || signal.aborted) {
      throw failure;
    }
    if (isZeroSegmentContinuityError(failure)) {
      return {
        snapshot: {
          projectPath,
          visible: true,
          cameras: camSnap.cameras,
          cameraId: chosenCameraId,
          continuity: emptyContinuity(chosenCameraId),
        },
        continuityError: null,
      };
    }
    return {
      snapshot: {
        projectPath,
        visible: true,
        cameras: camSnap.cameras,
        cameraId: chosenCameraId,
        continuity: null,
      },
      continuityError: errorMessage(failure, LOAD_FAILED),
    };
  }
}

const LOAD_FAILED = "Couldn't load segment landing status. Try again.";
const EMPTY_CAMERAS: readonly VideoCameraResponse[] = [];

type SegmentLandingSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly cameras: readonly VideoCameraResponse[];
  readonly cameraId: string | null;
  readonly continuity: CameraSegmentContinuitySnapshot | null;
};

export type SegmentTransportDraft = {
  readonly bucketConfigured: boolean;
  readonly localCandidateType: string;
  readonly remoteCandidateType: string;
  readonly pairSucceeded: boolean;
  readonly pairNominated: boolean;
  readonly relayPairDetected: boolean;
};

export type SegmentReclaimDraft = {
  readonly takeId: string;
  readonly segmentIndexText: string;
  readonly fileAckReceived: boolean;
  readonly isActiveCapture: boolean;
  readonly alreadyReclaimed: boolean;
  readonly verifyDiskSha256: boolean;
};

export type UseVideoSegmentLandingOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialCameraId?: string | null;
  readonly onSelectCamera?: (cameraId: string) => void;
};

export type VideoSegmentLandingModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly selectedCameraId: string | null;
  readonly continuity: CameraSegmentContinuitySnapshot | null;
  readonly transportDraft: SegmentTransportDraft;
  readonly transportResult: SegmentTransportResponse | null;
  readonly reclaimDraft: SegmentReclaimDraft;
  readonly reclaimValidationError: string | null;
  readonly reclaimResult: SegmentReclaimEvaluationResponse | null;
  readonly selectCamera: (cameraId: string) => void;
  readonly updateTransportDraft: (
    patch: Partial<SegmentTransportDraft>,
  ) => void;
  readonly updateReclaimDraft: (patch: Partial<SegmentReclaimDraft>) => void;
  readonly refresh: () => Promise<void>;
  readonly checkTransport: () => Promise<void>;
  readonly checkReclaim: () => Promise<void>;
};

const DEFAULT_TRANSPORT_DRAFT: SegmentTransportDraft = {
  bucketConfigured: false,
  localCandidateType: "srflx",
  remoteCandidateType: "prflx",
  pairSucceeded: true,
  pairNominated: true,
  relayPairDetected: false,
};

function defaultReclaimDraft(takeId: string): SegmentReclaimDraft {
  return {
    takeId,
    segmentIndexText: "0",
    fileAckReceived: false,
    isActiveCapture: false,
    alreadyReclaimed: false,
    verifyDiskSha256: true,
  };
}

function parseNonNegIntText(value: string): number | null {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
}

function validateReclaimDraft(draft: SegmentReclaimDraft):
  | {
      readonly ok: true;
      readonly takeId: string;
      readonly segmentIndex: number;
    }
  | { readonly ok: false; readonly reason: string } {
  const takeId = draft.takeId.trim();
  if (!takeId) {
    return { ok: false, reason: "Enter a take ID to check reclaim." };
  }
  const segmentIndex = parseNonNegIntText(draft.segmentIndexText);
  if (segmentIndex === null) {
    return {
      ok: false,
      reason: "Segment index must be zero or a positive whole number.",
    };
  }
  return { ok: true, takeId, segmentIndex };
}

function scopeKey(projectPath: string, cameraId: string | null): string {
  return `${projectPath}::${cameraId ?? ""}`;
}

function pickCameraId(
  cameras: readonly VideoCameraResponse[],
  preferredId: string | null,
): string | null {
  if (cameras.length === 0) return null;
  if (
    preferredId !== null &&
    cameras.some((cam) => cam.camera_id === preferredId)
  ) {
    return preferredId;
  }
  return cameras[0]?.camera_id ?? null;
}

/**
 * Host-only Video Segment Landing, Continuity & Reclaim hook (`VID-14` Slice 5):
 * loads project cameras & per-camera segment continuity when `enabled` and on
 * a host episode, isolates state per project and camera, swallows aborted or
 * stale-project rejections before `useProjectMutation` catch, and enforces
 * `visible === false` audio-only sovereignty.
 */
export function useVideoSegmentLanding(
  options: UseVideoSegmentLandingOptions,
): VideoSegmentLandingModel {
  const {
    enabled,
    projectPath,
    initialCameraId = null,
    onSelectCamera,
  } = options;
  const normalizedInitialCameraId = normalizeFocusId(initialCameraId);

  const [snapshot, setSnapshot] = useState<SegmentLandingSnapshot | null>(null);
  const [selectedCameraByPath, setSelectedCameraByPath] = useState<
    Readonly<Record<string, string>>
  >({});
  const [prevInitialCameraByPath, setPrevInitialCameraByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [pendingCameraEcho, setPendingCameraEcho] = useState<{
    readonly projectPath: string;
    readonly expected: string | null;
  } | null>(null);
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [loadingKey, setLoadingKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [transportDraftByScope, setTransportDraftByScope] = useState<
    Readonly<Record<string, SegmentTransportDraft>>
  >({});
  const [transportByScope, setTransportByScope] = useState<
    Readonly<Record<string, SegmentTransportResponse>>
  >({});
  const [reclaimDraftByScope, setReclaimDraftByScope] = useState<
    Readonly<Record<string, SegmentReclaimDraft>>
  >({});
  const [reclaimByScope, setReclaimByScope] = useState<
    Readonly<Record<string, SegmentReclaimEvaluationResponse>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-segment-landing");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);

  const active = enabled && projectPath.trim() !== "";
  if (active) {
    const hasSeenCamera = Object.hasOwn(prevInitialCameraByPath, projectPath);
    const prevCam = ownGet(prevInitialCameraByPath, projectPath);
    if (!hasSeenCamera || prevCam !== normalizedInitialCameraId) {
      setPrevInitialCameraByPath((prev) => ({
        ...prev,
        [projectPath]: normalizedInitialCameraId,
      }));
      const isOwnCamEcho =
        pendingCameraEcho !== null &&
        pendingCameraEcho.projectPath === projectPath &&
        pendingCameraEcho.expected === normalizedInitialCameraId;
      if (isOwnCamEcho) {
        setPendingCameraEcho(null);
      } else if (hasSeenCamera) {
        if (pendingCameraEcho?.projectPath === projectPath) {
          setPendingCameraEcho(null);
        }
        if (Object.hasOwn(selectedCameraByPath, projectPath)) {
          setSelectedCameraByPath((prev) => omitRecordKey(prev, projectPath));
        }
      }
    }
  }
  const preferredCameraId = active
    ? (ownGet(selectedCameraByPath, projectPath) ?? normalizedInitialCameraId)
    : null;
  const activeScopeRequestKey = scopeKey(projectPath, preferredCameraId);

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

    loadLandingSnapshot({
      projectPath,
      preferredId: preferredCameraId,
      signal: controller.signal,
    })
      .then(({ snapshot: nextSnapshot, continuityError }) => {
        if (!isCurrent()) return;
        setSnapshot(nextSnapshot);
        setSettledKey(activeScopeRequestKey);
        if (continuityError !== null) {
          setErrorOwner(projectPath);
          setError(continuityError);
        } else {
          setErrorOwner(null);
          setError(null);
        }
      })
      .catch((failure: unknown) => {
        if (!isCurrent() || isAbortError(failure)) return;
        setSettledKey(activeScopeRequestKey);
        setErrorOwner(projectPath);
        setError(errorMessage(failure, LOAD_FAILED));
      })
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current) {
          setLoadingKey((cur) => (cur === activeScopeRequestKey ? null : cur));
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
    };
  }, [active, activeScopeRequestKey, preferredCameraId, projectPath, setError]);

  const owned = active && snapshot?.projectPath === projectPath;
  const visible = owned && snapshot.visible;
  const cameras = visible
    ? (snapshot?.cameras ?? EMPTY_CAMERAS)
    : EMPTY_CAMERAS;
  const selectedCameraId = visible ? (snapshot?.cameraId ?? null) : null;
  const continuity = visible ? (snapshot?.continuity ?? null) : null;
  const currentScope = scopeKey(projectPath, selectedCameraId);

  const transportDraft =
    ownGet(transportDraftByScope, currentScope) ?? DEFAULT_TRANSPORT_DRAFT;
  const transportResult = visible
    ? ownGet(transportByScope, currentScope)
    : null;
  const defaultTakeId = continuity?.take_id.trim() || "take-1";
  const reclaimDraft =
    ownGet(reclaimDraftByScope, currentScope) ??
    defaultReclaimDraft(defaultTakeId);
  const reclaimResult = visible ? ownGet(reclaimByScope, currentScope) : null;
  const reclaimValidation = validateReclaimDraft(reclaimDraft);

  const selectCamera = (cameraId: string) => {
    if (!active) return;
    const clean = cameraId.trim();
    if (!clean || clean === (preferredCameraId ?? selectedCameraId)) return;
    setSelectedCameraByPath((prev) => ({ ...prev, [projectPath]: clean }));
    const expected = normalizeFocusId(clean);
    if (onSelectCamera && expected !== normalizedInitialCameraId) {
      setPendingCameraEcho({ projectPath, expected });
    }
    onSelectCamera?.(clean);
  };

  const updateTransportDraft = (patch: Partial<SegmentTransportDraft>) => {
    if (!active || !selectedCameraId) return;
    setTransportDraftByScope((prev) => {
      const base = ownGet(prev, currentScope) ?? DEFAULT_TRANSPORT_DRAFT;
      return { ...prev, [currentScope]: { ...base, ...patch } };
    });
  };

  const updateReclaimDraft = (patch: Partial<SegmentReclaimDraft>) => {
    if (!active || !selectedCameraId) return;
    const fallbackTake = continuity?.take_id.trim() || "take-1";
    setReclaimDraftByScope((prev) => {
      const base =
        ownGet(prev, currentScope) ?? defaultReclaimDraft(fallbackTake);
      return { ...prev, [currentScope]: { ...base, ...patch } };
    });
  };

  const refresh = async (): Promise<void> => {
    if (!active) return;
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
    const targetPreferred = preferredCameraId;
    const targetKey = activeScopeRequestKey;
    setLoadingKey(targetKey);

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath;

    try {
      const { snapshot: nextSnapshot, continuityError } =
        await loadLandingSnapshot({
          projectPath: targetPath,
          preferredId: targetPreferred,
          signal: controller.signal,
        });
      if (!isCurrent()) return;
      setSnapshot(nextSnapshot);
      setSettledKey(targetKey);
      if (continuityError !== null) {
        setErrorOwner(targetPath);
        setError(continuityError);
      } else {
        setErrorOwner(null);
        setError(null);
      }
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
      setSettledKey(targetKey);
      setErrorOwner(targetPath);
      setError(errorMessage(failure, LOAD_FAILED));
    } finally {
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
      if (mountedRef.current) {
        setLoadingKey((cur) => (cur === targetKey ? null : cur));
      }
    }
  };

  const runAction = async <T>(
    action: (targetPath: string, signal: AbortSignal) => Promise<T>,
    onSuccess: (targetScope: string, result: T) => void,
  ): Promise<void> => {
    if (!active || mutationControllerRef.current !== null) return;
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const targetPath = projectPath;
    const targetScope = currentScope;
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
            onSuccess(targetScope, result);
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
  };

  const checkTransport = async (): Promise<void> => {
    if (!active || !visible || !selectedCameraId) return;
    const draft = transportDraft;
    await runAction(
      (targetPath, signal) =>
        selectSegmentLandingTransport({
          projectPath: targetPath,
          bucketConfigured: draft.bucketConfigured,
          localCandidateType: draft.localCandidateType.trim() || null,
          remoteCandidateType: draft.remoteCandidateType.trim() || null,
          pairSucceeded: draft.pairSucceeded,
          pairNominated: draft.pairNominated,
          relayPairDetected: draft.relayPairDetected,
          signal,
        }),
      (targetScope, resp) => {
        setTransportByScope((prev) => ({ ...prev, [targetScope]: resp }));
      },
    );
  };

  const checkReclaim = async (): Promise<void> => {
    if (!active || !visible || !selectedCameraId) return;
    if (!reclaimValidation.ok) {
      setErrorOwner(projectPath);
      setError(reclaimValidation.reason);
      return;
    }
    const cameraId = selectedCameraId;
    const draft = reclaimDraft;
    const { takeId, segmentIndex } = reclaimValidation;
    await runAction(
      (targetPath, signal) =>
        evaluateCameraSegmentReclaim({
          projectPath: targetPath,
          cameraId,
          takeId,
          segmentIndex,
          fileAckReceived: draft.fileAckReceived,
          isActiveCapture: draft.isActiveCapture,
          alreadyReclaimed: draft.alreadyReclaimed,
          verifyDiskSha256: draft.verifyDiskSha256,
          signal,
        }),
      (targetScope, resp) => {
        setReclaimByScope((prev) => ({ ...prev, [targetScope]: resp }));
      },
    );
  };

  const busy = active && busyPath === projectPath;
  const loading =
    active &&
    (loadingKey === activeScopeRequestKey ||
      settledKey !== activeScopeRequestKey);
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    cameras,
    selectedCameraId,
    continuity,
    transportDraft,
    transportResult,
    reclaimDraft,
    reclaimValidationError: reclaimValidation.ok
      ? null
      : reclaimValidation.reason,
    reclaimResult,
    selectCamera,
    updateTransportDraft,
    updateReclaimDraft,
    refresh,
    checkTransport,
    checkReclaim,
  };
}
