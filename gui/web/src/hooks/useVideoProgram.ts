import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchVideoCameras,
  submitDocumentCommand,
  type VideoCameraResponse,
} from "../api";
import {
  DocumentCommand,
  type DocumentCommandType,
} from "../types/documentCommands.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import { readLocal, writeLocal } from "../utils/storage";
import {
  buildMarkShotsReviewedPayload,
  buildSetProgramModePayload,
  buildSetShotAnglePayload,
  createEpisodeState,
  DEFAULT_PROGRAM_DURATION_SEC,
  mapCameraDescriptors,
  type ProgramEpisodeState,
  planToggleShotPinCommand,
  reduceDirectTheShow,
  reduceMarkReviewed,
  reduceReangleShot,
  reduceSwitchIntent,
  reduceToggleShotPin,
  resolveEndLivePinTransition,
  toReviewInputs,
} from "../video/programEpisodeState";
import {
  type DirectorReviewQueue,
  type ProgramSwitchKeyIntent,
  type ProgramSwitchState,
  resolveProgramSwitchKey,
  stepDirectorReview,
} from "../video/programSwitchState";
import {
  type AngleStripItem,
  buildAngleStripItems,
  buildDirectTheShowCard,
  buildProgramToolbarState,
  buildShotInspectorModel,
  type ProgramCameraDescriptor,
  type ProgramLayout,
  type ProgramMode,
  type ProgramModeOption,
  type ShotInspectorInputData,
  type ShotInspectorModel,
} from "../video/videoProgramViewModel";

const LOAD_FAILED = "Couldn't read the project cameras. Try again.";
const COMMAND_FAILED = "Couldn't save program change. Try again.";
const DISMISS_KEY_PREFIX = "sharecut:video-program-dismissed:";
const EMPTY_SHOTS: readonly ShotInspectorInputData[] = [];
const EMPTY_SPEAKERS: Readonly<Record<string, string>> = {};

type ProgramSnapshot = {
  readonly projectPath: string;
  readonly visible: boolean;
  readonly rawCameras: readonly VideoCameraResponse[];
};

export type UseVideoProgramOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly isPlaying?: boolean;
  readonly durationSec?: number;
  readonly initialMode?: ProgramMode;
  readonly initialShots?: readonly ShotInspectorInputData[];
  readonly trackSpeakerById?: Readonly<Record<string, string>>;
  readonly getPlayheadSec?: () => number;
  readonly onSeek?: (sec: number) => void;
};

export type VideoProgramModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly error: string | null;
  readonly notice: string | null;
  readonly cameras: readonly ProgramCameraDescriptor[];
  readonly syncedCameraCount: number;
  readonly shots: readonly ShotInspectorInputData[];
  readonly activeShot: ShotInspectorInputData | null;
  readonly directShowCard: ReturnType<typeof buildDirectTheShowCard>;
  readonly toolbar: ReturnType<typeof buildProgramToolbarState>;
  readonly modeOptions: readonly ProgramModeOption[];
  readonly angleStrip: {
    readonly visible: boolean;
    readonly items: readonly AngleStripItem[];
    readonly syncedCount: number;
    readonly unsyncedCount: number;
  };
  readonly reviewQueue: DirectorReviewQueue | null;
  readonly inspector: ShotInspectorModel;
  readonly switchState: ProgramSwitchState;
  readonly hasActivePin: boolean;
  readonly hasActivePreview: boolean;
  readonly directorHasRun: boolean;
  readonly directTheShow: () => void;
  readonly dismissCard: () => void;
  readonly setProgramMode: (mode: ProgramMode) => void;
  readonly triggerCameraAngle: (
    cameraIndex: number,
    previewOnly?: boolean,
  ) => void;
  readonly triggerWide: () => void;
  readonly triggerGridCycle: () => void;
  readonly endLivePin: () => void;
  readonly clearPreview: () => void;
  readonly selectShot: (shotId: string) => void;
  readonly stepReview: (direction: "prev" | "next") => void;
  readonly jumpNextUnreviewed: () => void;
  readonly markShotReviewed: (shotId: string) => void;
  readonly markAllReviewed: () => void;
  readonly toggleShotPin: (shotId: string) => void;
  readonly reangleShot: (
    shotId: string,
    cameraId: string,
    also?: readonly string[],
  ) => void;
  readonly handleSwitchKey: (input: {
    readonly code: string;
    readonly key?: string;
    readonly altKey?: boolean;
    readonly ctrlKey?: boolean;
    readonly metaKey?: boolean;
    readonly shiftKey?: boolean;
    readonly repeat?: boolean;
    readonly isTextInputFocused?: boolean;
  }) => boolean;
  readonly refresh: () => Promise<void>;
};

function isActiveHostPath(enabled: boolean, projectPath: string): boolean {
  const clean = projectPath.trim();
  return (
    enabled &&
    clean !== "" &&
    !clean.startsWith("share:") &&
    !clean.startsWith("record:")
  );
}

function dismissKey(cleanPath: string): string {
  return `${DISMISS_KEY_PREFIX}${encodeURIComponent(cleanPath)}`;
}

function readDismissedPref(cleanPath: string): boolean {
  return readLocal(dismissKey(cleanPath)) === "1";
}

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

/**
 * Host-only Video Program Director & Live Switching controller (`#6266`,
 * `VID-09` Slice 4): loads cameras via `../api`, persists onboarding dismissal
 * via `utils/storage`, composes `programEpisodeState` + `videoProgramViewModel`,
 * and avoids subscribing to hot `playheadSec`.
 */
export function useVideoProgram(
  options: UseVideoProgramOptions,
): VideoProgramModel {
  const {
    enabled,
    projectPath,
    isPlaying = false,
    durationSec = DEFAULT_PROGRAM_DURATION_SEC,
    initialMode = "auto_director",
    initialShots = EMPTY_SHOTS,
    trackSpeakerById = EMPTY_SPEAKERS,
    getPlayheadSec,
    onSeek,
  } = options;

  const cleanPath = projectPath.trim();
  const active = isActiveHostPath(enabled, cleanPath);

  const [snapshot, setSnapshot] = useState<ProgramSnapshot | null>(null);
  const [trackedPath, setTrackedPath] = useState(cleanPath);
  const [settledPath, setSettledPath] = useState<string | null>(null);
  const [isRefreshing, setIsRefreshing] = useState(false);

  if (trackedPath !== cleanPath) {
    setTrackedPath(cleanPath);
    setSettledPath(null);
  }
  const [errorState, setErrorState] = useState<{
    readonly path: string;
    readonly message: string | null;
  }>({ path: "", message: null });

  const [dismissedByPath, setDismissedByPath] = useState<
    Readonly<Record<string, boolean>>
  >({});

  const [episodeState, setEpisodeState] = useState<ProgramEpisodeState>(() =>
    createEpisodeState(cleanPath, false, isPlaying, initialMode, initialShots),
  );

  const mountedRef = useRef(true);
  const loadControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(cleanPath);
  const fetchSeqRef = useRef(0);
  const episodeRef = useRef<ProgramEpisodeState>(episodeState);
  const mutationSeqRef = useRef(0);

  useEffect(() => {
    episodeRef.current = episodeState;
  }, [episodeState]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      fetchSeqRef.current += 1;
      mutationSeqRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
    };
  }, []);

  const fetchIntoState = useCallback((targetPath: string): Promise<void> => {
    loadControllerRef.current?.abort();
    const seq = fetchSeqRef.current + 1;
    fetchSeqRef.current = seq;
    const controller = new AbortController();
    loadControllerRef.current = controller;

    const isCurrent = () =>
      mountedRef.current &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath &&
      fetchSeqRef.current === seq;

    return fetchVideoCameras(targetPath, controller.signal).then(
      (result) => {
        if (!isCurrent()) return;
        setSnapshot({
          projectPath: targetPath,
          visible: result.visible,
          rawCameras: result.cameras,
        });
        setSettledPath(targetPath);
        setErrorState({ path: targetPath, message: null });
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
      },
      (err: unknown) => {
        if (isAbortError(err) || !isCurrent()) return;
        setSettledPath(targetPath);
        setErrorState({
          path: targetPath,
          message: errorMessage(err, LOAD_FAILED),
        });
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
      },
    );
  }, []);

  const refresh = useCallback(async () => {
    if (!active) {
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      return;
    }
    setIsRefreshing(true);
    try {
      await fetchIntoState(cleanPath);
    } finally {
      if (mountedRef.current) {
        setIsRefreshing(false);
      }
    }
  }, [active, cleanPath, fetchIntoState]);

  useEffect(() => {
    projectPathRef.current = cleanPath;
    mutationSeqRef.current += 1;
    if (!active) {
      fetchSeqRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      return;
    }
    void fetchIntoState(cleanPath);
    return () => {
      loadControllerRef.current?.abort();
    };
  }, [active, cleanPath, fetchIntoState]);

  const scopedSnapshot =
    active && snapshot && snapshot.projectPath === cleanPath ? snapshot : null;
  const visible = Boolean(scopedSnapshot?.visible);

  const cameras = useMemo(
    () =>
      scopedSnapshot
        ? mapCameraDescriptors(scopedSnapshot.rawCameras, trackSpeakerById)
        : [],
    [scopedSnapshot, trackSpeakerById],
  );

  const activeEpisode: ProgramEpisodeState = useMemo(() => {
    const base =
      episodeState.projectPath === cleanPath
        ? episodeState
        : createEpisodeState(
            cleanPath,
            visible,
            isPlaying,
            initialMode,
            initialShots,
          );
    return {
      ...base,
      switchState: {
        ...base.switchState,
        hasVideo: visible,
        isPlaying,
      },
    };
  }, [cleanPath, episodeState, initialMode, initialShots, isPlaying, visible]);

  const cardDismissed = active
    ? (ownGet(dismissedByPath, cleanPath) ?? readDismissedPref(cleanPath))
    : false;

  const directShowCard = useMemo(
    () =>
      buildDirectTheShowCard({
        hasVideo: visible,
        cameras,
        directorHasRun: activeEpisode.directorHasRun,
        cardDismissed,
        programMode: activeEpisode.programMode,
      }),
    [
      activeEpisode.directorHasRun,
      activeEpisode.programMode,
      cameras,
      cardDismissed,
      visible,
    ],
  );

  const activeShot = useMemo(() => {
    if (activeEpisode.shots.length === 0) return null;
    if (activeEpisode.selectedShotId) {
      const match = activeEpisode.shots.find(
        (s) => s.shotId === activeEpisode.selectedShotId,
      );
      if (match) return match;
    }
    return activeEpisode.shots[0] ?? null;
  }, [activeEpisode.selectedShotId, activeEpisode.shots]);

  const activeLayout: ProgramLayout | null = activeShot?.layout ?? null;
  const activeCameraId: string | null = activeShot
    ? (activeShot.cameraId ?? null)
    : (cameras.find((c) => c.synced)?.cameraId ?? null);

  const angleStrip = useMemo(
    () =>
      buildAngleStripItems({
        hasVideo: visible,
        cameras,
        switchState: activeEpisode.switchState,
        activeCameraId,
        activeLayout,
        includeLayoutTiles: true,
      }),
    [activeCameraId, activeEpisode.switchState, activeLayout, cameras, visible],
  );

  const reviewInputs = useMemo(
    () => toReviewInputs(activeEpisode.shots),
    [activeEpisode.shots],
  );

  const toolbar = useMemo(
    () =>
      buildProgramToolbarState({
        hasVideo: visible,
        programMode: activeEpisode.programMode,
        cameras,
        switchState: activeEpisode.switchState,
        shots: reviewInputs,
        currentReviewShotId: activeEpisode.currentReviewShotId,
      }),
    [
      activeEpisode.currentReviewShotId,
      activeEpisode.programMode,
      activeEpisode.switchState,
      cameras,
      reviewInputs,
      visible,
    ],
  );

  const inspector = useMemo(
    () =>
      buildShotInspectorModel({
        hasVideo: visible,
        cameras,
        shot: activeShot,
      }),
    [activeShot, cameras, visible],
  );

  const readSafePlayheadSec = useCallback(() => {
    const raw = getPlayheadSec ? getPlayheadSec() : 0;
    return Number.isFinite(raw) && raw >= 0 ? raw : 0;
  }, [getPlayheadSec]);

  const commitEpisode = useCallback(
    (
      updater: (prev: ProgramEpisodeState) => ProgramEpisodeState,
    ): {
      readonly prev: ProgramEpisodeState;
      readonly next: ProgramEpisodeState;
      readonly seq: number;
    } | null => {
      if (!active) return null;
      const current = episodeRef.current;
      const base =
        current.projectPath === cleanPath
          ? current
          : createEpisodeState(
              cleanPath,
              visible,
              isPlaying,
              initialMode,
              initialShots,
            );
      const prepared: ProgramEpisodeState = {
        ...base,
        switchState: {
          ...base.switchState,
          hasVideo: visible,
          isPlaying,
        },
      };
      const next = updater(prepared);
      if (next === prepared) return null;
      const seq = mutationSeqRef.current + 1;
      mutationSeqRef.current = seq;
      episodeRef.current = next;
      setEpisodeState(next);
      return { prev: prepared, next, seq };
    },
    [active, cleanPath, initialMode, initialShots, isPlaying, visible],
  );

  const commitAndDispatch = useCallback(
    (
      updater: (prev: ProgramEpisodeState) => ProgramEpisodeState,
      commandFor: (prev: ProgramEpisodeState) => {
        readonly type: DocumentCommandType;
        readonly payload: Record<string, unknown>;
      } | null,
    ) => {
      const committed = commitEpisode(updater);
      if (!committed) return;
      const command = commandFor(committed.prev);
      if (!command) return;
      const targetPath = cleanPath;
      const { prev: prevSnapshot, seq } = committed;
      void submitDocumentCommand(
        targetPath,
        command.type,
        command.payload,
      ).then(
        () => {
          if (!mountedRef.current || projectPathRef.current !== targetPath) {
            return;
          }
          if (mutationSeqRef.current === seq) {
            setErrorState((e) =>
              e.path === targetPath && e.message !== null
                ? { path: targetPath, message: null }
                : e,
            );
          }
        },
        (err: unknown) => {
          if (
            isAbortError(err) ||
            !mountedRef.current ||
            projectPathRef.current !== targetPath
          ) {
            return;
          }
          setErrorState({
            path: targetPath,
            message: errorMessage(err, COMMAND_FAILED),
          });
          if (mutationSeqRef.current === seq) {
            episodeRef.current = prevSnapshot;
            setEpisodeState(prevSnapshot);
          }
        },
      );
    },
    [cleanPath, commitEpisode],
  );

  const updateEpisode = useCallback(
    (updater: (prev: ProgramEpisodeState) => ProgramEpisodeState) => {
      commitEpisode(updater);
    },
    [commitEpisode],
  );

  const directTheShow = useCallback(() => {
    if (!active || !visible) return;
    commitAndDispatch(
      (prev) => reduceDirectTheShow(prev, cameras, durationSec),
      () => ({
        type: DocumentCommand.SetProgramMode,
        payload: buildSetProgramModePayload("auto_director"),
      }),
    );
  }, [active, cameras, commitAndDispatch, durationSec, visible]);

  const dismissCard = useCallback(() => {
    if (!active) return;
    setDismissedByPath((prev) => ({ ...prev, [cleanPath]: true }));
    writeLocal(dismissKey(cleanPath), "1");
    updateEpisode((prev) => ({
      ...prev,
      programMode: "manual",
      notice: "Manual camera selection active.",
    }));
  }, [active, cleanPath, updateEpisode]);

  const setProgramMode = useCallback(
    (mode: ProgramMode) => {
      if (!active) return;
      commitAndDispatch(
        (prev) => ({ ...prev, programMode: mode, notice: null }),
        () => ({
          type: DocumentCommand.SetProgramMode,
          payload: buildSetProgramModePayload(mode),
        }),
      );
    },
    [active, commitAndDispatch],
  );

  const applyIntent = useCallback(
    (intent: ProgramSwitchKeyIntent) => {
      if (!active || !visible) return;
      const playheadSec = readSafePlayheadSec();
      updateEpisode((prev) =>
        reduceSwitchIntent(prev, intent, playheadSec, cameras, durationSec),
      );
    },
    [active, cameras, durationSec, readSafePlayheadSec, updateEpisode, visible],
  );

  const triggerCameraAngle = useCallback(
    (cameraIndex: number, previewOnly = false) => {
      if (!Number.isInteger(cameraIndex) || cameraIndex < 0) return;
      const targetCam = cameras[cameraIndex];
      if (!targetCam || !targetCam.synced) return;
      applyIntent({
        kind: previewOnly ? "preview_camera" : "pin_camera",
        cameraIndex,
        digit: cameraIndex + 1,
      });
    },
    [applyIntent, cameras],
  );

  const triggerWide = useCallback(() => {
    applyIntent({ kind: "pin_wide" });
  }, [applyIntent]);

  const triggerGridCycle = useCallback(() => {
    applyIntent({ kind: "pin_grid" });
  }, [applyIntent]);

  const endLivePin = useCallback(() => {
    if (!active || !visible || !activeEpisode.switchState.activeLivePin) return;
    const playheadSec = readSafePlayheadSec();
    commitAndDispatch(
      (prev) => resolveEndLivePinTransition(prev, playheadSec, cameras).state,
      (prev) => {
        const pinPayload = resolveEndLivePinTransition(
          prev,
          playheadSec,
          cameras,
        ).pinPayload;
        return pinPayload
          ? { type: DocumentCommand.PinShot, payload: pinPayload }
          : null;
      },
    );
  }, [
    active,
    activeEpisode.switchState,
    cameras,
    commitAndDispatch,
    readSafePlayheadSec,
    visible,
  ]);

  const clearPreview = useCallback(() => {
    applyIntent({ kind: "clear_preview" });
  }, [applyIntent]);

  const selectShot = useCallback(
    (shotId: string) => {
      if (!active) return;
      const target = activeEpisode.shots.find((s) => s.shotId === shotId);
      if (!target) return;
      updateEpisode((prev) => ({ ...prev, selectedShotId: shotId }));
      onSeek?.(target.startSec);
    },
    [active, activeEpisode.shots, onSeek, updateEpisode],
  );

  const seekReviewShot = useCallback(
    (targetId: string | null) => {
      const targetShot = targetId
        ? activeEpisode.shots.find((s) => s.shotId === targetId)
        : undefined;
      updateEpisode((prev) => ({
        ...prev,
        currentReviewShotId: targetId,
        selectedShotId: targetId ?? prev.selectedShotId,
      }));
      if (targetShot) {
        onSeek?.(targetShot.startSec);
      }
    },
    [activeEpisode.shots, onSeek, updateEpisode],
  );

  const stepReview = useCallback(
    (direction: "prev" | "next") => {
      if (!active || !toolbar.reviewQueue) return;
      const stepped = stepDirectorReview(toolbar.reviewQueue, direction);
      seekReviewShot(stepped.currentShotId);
    },
    [active, seekReviewShot, toolbar.reviewQueue],
  );

  const jumpNextUnreviewed = useCallback(() => {
    if (!active || !toolbar.reviewQueue) return;
    const queue = toolbar.reviewQueue;
    if (queue.shotIds.length === 0) return;
    let targetId: string | null;
    if (activeEpisode.currentReviewShotId !== queue.currentShotId) {
      targetId = queue.currentShotId;
    } else if (queue.canNext) {
      targetId = stepDirectorReview(queue, "next").currentShotId;
    } else {
      targetId = queue.shotIds[0] ?? null;
    }
    seekReviewShot(targetId);
  }, [
    active,
    activeEpisode.currentReviewShotId,
    seekReviewShot,
    toolbar.reviewQueue,
  ]);

  const markShotReviewed = useCallback(
    (shotId: string) => {
      if (!active) return;
      const payload = buildMarkShotsReviewedPayload([shotId]);
      if (!payload) return;
      commitAndDispatch(
        (prev) => reduceMarkReviewed(prev, [shotId]),
        () => ({ type: DocumentCommand.MarkShotsReviewed, payload }),
      );
    },
    [active, commitAndDispatch],
  );

  const markAllReviewed = useCallback(() => {
    if (!active) return;
    const payload = buildMarkShotsReviewedPayload();
    if (!payload) return;
    commitAndDispatch(
      (prev) => reduceMarkReviewed(prev),
      () => ({ type: DocumentCommand.MarkShotsReviewed, payload }),
    );
  }, [active, commitAndDispatch]);

  const toggleShotPin = useCallback(
    (shotId: string) => {
      if (!active) return;
      commitAndDispatch(
        (prev) => reduceToggleShotPin(prev, shotId),
        (prev) => planToggleShotPinCommand(prev.shots, shotId),
      );
    },
    [active, commitAndDispatch],
  );

  const reangleShot = useCallback(
    (shotId: string, cameraId: string, also?: readonly string[]) => {
      if (!active || !visible) return;
      const payload = buildSetShotAnglePayload(shotId, cameraId, also);
      if (!payload) return;
      commitAndDispatch(
        (prev) => reduceReangleShot(prev, shotId, cameraId, also, cameras),
        () => ({ type: DocumentCommand.SetShotAngle, payload }),
      );
    },
    [active, cameras, commitAndDispatch, visible],
  );

  const handleSwitchKey = useCallback(
    (input: {
      readonly code: string;
      readonly key?: string;
      readonly altKey?: boolean;
      readonly ctrlKey?: boolean;
      readonly metaKey?: boolean;
      readonly shiftKey?: boolean;
      readonly repeat?: boolean;
      readonly isTextInputFocused?: boolean;
    }): boolean => {
      const resolution = resolveProgramSwitchKey({
        ...input,
        hasVideo: visible,
        cameraCount: cameras.length,
        hasActiveLivePin: activeEpisode.switchState.activeLivePin !== null,
        hasActivePreview: activeEpisode.switchState.previewCameraIndex !== null,
      });
      if (!resolution.handled) return false;
      if (resolution.intent.kind === "end_live_pin") {
        endLivePin();
        return true;
      }
      applyIntent(resolution.intent);
      return true;
    },
    [
      activeEpisode.switchState.activeLivePin,
      activeEpisode.switchState.previewCameraIndex,
      applyIntent,
      cameras.length,
      endLivePin,
      visible,
    ],
  );

  return {
    visible,
    loading: active && (settledPath !== cleanPath || isRefreshing),
    error: active && errorState.path === cleanPath ? errorState.message : null,
    notice: activeEpisode.notice,
    cameras,
    syncedCameraCount: cameras.filter((c) => c.synced).length,
    shots: activeEpisode.shots,
    activeShot,
    directShowCard,
    toolbar,
    modeOptions: toolbar.modeOptions,
    angleStrip,
    reviewQueue: toolbar.reviewQueue,
    inspector,
    switchState: activeEpisode.switchState,
    hasActivePin: activeEpisode.switchState.activeLivePin !== null,
    hasActivePreview: activeEpisode.switchState.previewCameraIndex !== null,
    directorHasRun: activeEpisode.directorHasRun,
    directTheShow,
    dismissCard,
    setProgramMode,
    triggerCameraAngle,
    triggerWide,
    triggerGridCycle,
    endLivePin,
    clearPreview,
    selectShot,
    stepReview,
    jumpNextUnreviewed,
    markShotReviewed,
    markAllReviewed,
    toggleShotPin,
    reangleShot,
    handleSwitchKey,
    refresh,
  };
}
