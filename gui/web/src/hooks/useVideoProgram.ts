import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import { errorMessage } from "../utils/apiError";
import { readLocal, writeLocal } from "../utils/storage";
import {
  type ProgramCommand,
  sendProgramCommand,
} from "../video/programCommands";
import {
  createUiState,
  type ProgramStep,
  type ProgramUiState,
  reduceEndLivePin,
  reduceSwitchIntent,
  replyNotice,
  reviewCommand,
  togglePinCommand,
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
  layoutOf,
  type ProgramMode,
  type ProgramModeOption,
  type ShotInspectorModel,
} from "../video/videoProgramViewModel";

const SEND_FAILED = "Couldn't update the Program. Try again.";
const DISMISS_KEY_PREFIX = "sharecut:video-program-dismissed:";
const EMPTY_SPEAKERS: Readonly<Record<string, string>> = {};
const NO_PROGRAM: ProgramView = {
  mode: "manual",
  director: {},
  switch_count: 0,
  summary: "",
  cameras: [],
  shots: [],
  unreviewed_ids: [],
};

export type TransportSample = {
  readonly playheadSec: number;
  readonly isPlaying: boolean;
  readonly seekRevision: number;
};

export type TransportListener = (
  now: TransportSample,
  before: TransportSample,
) => void;

type PendingShot = {
  readonly id: string;
  readonly path: string;
  readonly base: ProgramView | null | undefined;
};

export type UseVideoProgramOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly program: ProgramView | null | undefined;
  readonly isPlaying?: boolean;
  readonly trackSpeakerById?: Readonly<Record<string, string>>;
  readonly getPlayheadSec?: () => number;
  readonly onSeek?: (sec: number) => void;
  readonly subscribeTransport?: (listener: TransportListener) => () => void;
};

export type VideoProgramModel = {
  readonly visible: boolean;
  readonly error: string | null;
  readonly notice: string | null;
  readonly cameras: readonly ProgramCameraView[];
  readonly syncedCameraCount: number;
  readonly shots: readonly ProgramShotView[];
  readonly activeShot: ProgramShotView | null;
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
};

function isActiveHostPath(enabled: boolean, projectPath: string): boolean {
  return (
    enabled &&
    projectPath !== "" &&
    !projectPath.startsWith("share:") &&
    !projectPath.startsWith("record:")
  );
}

function dismissKey(cleanPath: string): string {
  return `${DISMISS_KEY_PREFIX}${encodeURIComponent(cleanPath)}`;
}

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

export function useVideoProgram(
  options: UseVideoProgramOptions,
): VideoProgramModel {
  const {
    enabled,
    projectPath,
    program,
    isPlaying = false,
    trackSpeakerById = EMPTY_SPEAKERS,
    getPlayheadSec,
    onSeek,
    subscribeTransport,
  } = options;

  const cleanPath = projectPath.trim();
  const active = isActiveHostPath(enabled, cleanPath);
  const visible = active && program != null;
  const view = visible && program ? program : NO_PROGRAM;
  const { cameras, shots } = view;

  const [ui, setUi] = useState<ProgramUiState>(() =>
    createUiState(cleanPath, false, isPlaying),
  );
  const [errorState, setErrorState] = useState<{
    readonly path: string;
    readonly message: string;
  } | null>(null);
  const [dismissedByPath, setDismissedByPath] = useState<
    Readonly<Record<string, boolean>>
  >({});
  const [pendingShot, setPendingShot] = useState<PendingShot | null>(null);

  const mountedRef = useRef(true);
  const uiRef = useRef(ui);
  const pathRef = useRef(cleanPath);
  pathRef.current = cleanPath;
  const programRef = useRef(program);
  const visibleRef = useRef(visible);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const liveUi = useCallback(
    (from: ProgramUiState): ProgramUiState => {
      const base =
        from.projectPath === cleanPath
          ? from
          : createUiState(cleanPath, visible, isPlaying);
      return {
        ...base,
        switchState: { ...base.switchState, hasVideo: visible, isPlaying },
      };
    },
    [cleanPath, isPlaying, visible],
  );
  const current = useMemo(() => liveUi(ui), [liveUi, ui]);

  const commit = useCallback((next: ProgramUiState) => {
    uiRef.current = next;
    setUi(next);
  }, []);

  const sendOn = useCallback(
    (path: string, command: ProgramCommand) => {
      const isCurrent = () => mountedRef.current && pathRef.current === path;
      if (isCurrent()) setErrorState(null);
      sendProgramCommand(path, command).then(
        (reply) => {
          if (!isCurrent()) return;
          const notice = replyNotice(command, reply);
          if (notice !== null) {
            commit({ ...liveUi(uiRef.current), notice });
          }
          if (reply.shotId !== null) {
            setPendingShot({
              id: reply.shotId,
              path,
              base: programRef.current,
            });
          }
        },
        (err: unknown) => {
          if (!isCurrent()) return;
          setErrorState({ path, message: errorMessage(err, SEND_FAILED) });
        },
      );
    },
    [commit, liveUi],
  );

  const send = useCallback(
    (command: ProgramCommand) => sendOn(cleanPath, command),
    [cleanPath, sendOn],
  );

  const run = useCallback(
    (step: ProgramStep) => {
      commit(step.state);
      if (step.send) send(step.send);
    },
    [commit, send],
  );

  const readPlayheadSec = useCallback(() => {
    const raw = getPlayheadSec ? getPlayheadSec() : 0;
    return Number.isFinite(raw) && raw >= 0 ? raw : 0;
  }, [getPlayheadSec]);

  const endOpenPin = useCallback(
    (endSec: number, sendIt: boolean) => {
      const state = uiRef.current;
      if (!state.switchState.activeLivePin) return;
      if (!sendIt) {
        commit({
          ...state,
          switchState: { ...state.switchState, activeLivePin: null },
        });
        return;
      }
      const step = reduceEndLivePin(state, endSec);
      commit(step.state);
      if (step.send) sendOn(state.projectPath, step.send);
    },
    [commit, sendOn],
  );
  const endOpenPinRef = useRef(endOpenPin);
  const readPlayheadRef = useRef(readPlayheadSec);
  useEffect(() => {
    programRef.current = program;
    visibleRef.current = visible;
    endOpenPinRef.current = endOpenPin;
    readPlayheadRef.current = readPlayheadSec;
  });

  useEffect(() => {
    if (!subscribeTransport) return;
    return subscribeTransport((now, before) => {
      const broke =
        (before.isPlaying && !now.isPlaying) ||
        now.seekRevision !== before.seekRevision ||
        now.playheadSec < before.playheadSec;
      if (broke) endOpenPinRef.current(before.playheadSec, true);
    });
  }, [subscribeTransport]);

  useEffect(
    () => () => {
      endOpenPinRef.current(readPlayheadRef.current(), visibleRef.current);
    },
    [],
  );

  useEffect(() => {
    if (uiRef.current.projectPath === cleanPath) return;
    endOpenPinRef.current(readPlayheadRef.current(), true);
    commit(createUiState(cleanPath, visibleRef.current, false));
  }, [cleanPath, commit]);

  useEffect(() => {
    if (!visible) endOpenPinRef.current(0, false);
  }, [visible]);

  useEffect(() => {
    if (pendingShot === null) return;
    if (pendingShot.path !== cleanPath) {
      setPendingShot(null);
      return;
    }
    if (shots.some((s) => s.id === pendingShot.id)) {
      setPendingShot(null);
      commit({ ...liveUi(uiRef.current), selectedShotId: pendingShot.id });
      return;
    }
    if (program !== pendingShot.base) setPendingShot(null);
  }, [cleanPath, commit, liveUi, pendingShot, program, shots]);

  const selectedId = current.selectedShotId;
  useEffect(() => {
    if (selectedId !== null && !shots.some((s) => s.id === selectedId)) {
      commit({ ...liveUi(uiRef.current), selectedShotId: null });
    }
  }, [commit, liveUi, selectedId, shots]);

  const cardDismissed = active
    ? (ownGet(dismissedByPath, cleanPath) ??
      readLocal(dismissKey(cleanPath)) === "1")
    : false;

  const directShowCard = useMemo(
    () =>
      buildDirectTheShowCard({
        hasVideo: visible,
        program: view,
        cardDismissed,
      }),
    [cardDismissed, view, visible],
  );

  const activeShot = useMemo(
    () =>
      shots.find((s) => s.id === current.selectedShotId) ?? shots[0] ?? null,
    [current.selectedShotId, shots],
  );
  const activeCameraId =
    activeShot?.cam ?? cameras.find((c) => c.synced)?.id ?? null;

  const angleStrip = useMemo(
    () =>
      buildAngleStripItems({
        hasVideo: visible,
        cameras,
        switchState: current.switchState,
        activeCameraId,
        activeLayout: activeShot ? layoutOf(activeShot.layout) : null,
        includeLayoutTiles: true,
      }),
    [activeCameraId, activeShot, cameras, current.switchState, visible],
  );

  const toolbar = useMemo(
    () =>
      buildProgramToolbarState({
        hasVideo: visible,
        program: view,
        switchState: current.switchState,
        currentReviewShotId: current.currentReviewShotId,
      }),
    [current.currentReviewShotId, current.switchState, view, visible],
  );

  const activeSpeaker = useMemo(() => {
    const cam = cameras.find((c) => c.id === activeShot?.cam);
    return cam ? ownGet(trackSpeakerById, cam.follows_track_id)?.trim() : null;
  }, [activeShot, cameras, trackSpeakerById]);

  const inspector = useMemo(
    () =>
      buildShotInspectorModel({
        hasVideo: visible,
        cameras,
        shot: activeShot,
        ...(activeSpeaker ? { extras: { speakerName: activeSpeaker } } : {}),
      }),
    [activeShot, activeSpeaker, cameras, visible],
  );

  const applyIntent = useCallback(
    (intent: ProgramSwitchKeyIntent) => {
      if (!visible) return;
      run(
        reduceSwitchIntent(
          liveUi(uiRef.current),
          intent,
          readPlayheadSec(),
          view,
        ),
      );
    },
    [liveUi, readPlayheadSec, run, view, visible],
  );

  const sendEdit = useCallback(
    (command: ProgramCommand | null) => {
      if (visible && command) send(command);
    },
    [send, visible],
  );

  const directTheShow = useCallback(() => {
    sendEdit({ kind: "mode", payload: { mode: "auto" } });
  }, [sendEdit]);

  const dismissCard = useCallback(() => {
    if (!active) return;
    setDismissedByPath((prev) => ({ ...prev, [cleanPath]: true }));
    writeLocal(dismissKey(cleanPath), "1");
    commit({
      ...liveUi(uiRef.current),
      notice: "Manual camera selection active.",
    });
  }, [active, cleanPath, commit, liveUi]);

  const setProgramMode = useCallback(
    (mode: ProgramMode) => {
      if (mode !== view.mode) sendEdit({ kind: "mode", payload: { mode } });
    },
    [sendEdit, view.mode],
  );

  const triggerCameraAngle = useCallback(
    (cameraIndex: number, previewOnly = false) => {
      if (!Number.isInteger(cameraIndex) || cameraIndex < 0) return;
      if (!cameras[cameraIndex]?.synced) return;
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
    if (!visible) return;
    run(reduceEndLivePin(liveUi(uiRef.current), readPlayheadSec()));
  }, [liveUi, readPlayheadSec, run, visible]);

  const clearPreview = useCallback(() => {
    applyIntent({ kind: "clear_preview" });
  }, [applyIntent]);

  const selectShot = useCallback(
    (shotId: string) => {
      const target = shots.find((s) => s.id === shotId);
      if (!visible || !target) return;
      commit({ ...liveUi(uiRef.current), selectedShotId: shotId });
      onSeek?.(target.start);
    },
    [commit, liveUi, onSeek, shots, visible],
  );

  const seekReviewShot = useCallback(
    (targetId: string | null) => {
      const target = shots.find((s) => s.id === targetId);
      const base = liveUi(uiRef.current);
      commit({
        ...base,
        currentReviewShotId: targetId,
        selectedShotId: targetId ?? base.selectedShotId,
      });
      if (target) onSeek?.(target.start);
    },
    [commit, liveUi, onSeek, shots],
  );

  const stepReview = useCallback(
    (direction: "prev" | "next") => {
      if (!toolbar.reviewQueue) return;
      seekReviewShot(
        stepDirectorReview(toolbar.reviewQueue, direction).currentShotId,
      );
    },
    [seekReviewShot, toolbar.reviewQueue],
  );

  const jumpNextUnreviewed = useCallback(() => {
    const queue = toolbar.reviewQueue;
    if (!queue || queue.shotIds.length === 0) return;
    let targetId: string | null;
    if (current.currentReviewShotId !== queue.currentShotId) {
      targetId = queue.currentShotId;
    } else if (queue.canNext) {
      targetId = stepDirectorReview(queue, "next").currentShotId;
    } else {
      targetId = queue.shotIds[0] ?? null;
    }
    seekReviewShot(targetId);
  }, [current.currentReviewShotId, seekReviewShot, toolbar.reviewQueue]);

  const markShotReviewed = useCallback(
    (shotId: string) => {
      sendEdit(reviewCommand(shots, [shotId]));
    },
    [sendEdit, shots],
  );

  const markAllReviewed = useCallback(() => {
    sendEdit(reviewCommand(shots));
    commit({ ...liveUi(uiRef.current), currentReviewShotId: null });
  }, [commit, liveUi, sendEdit, shots]);

  const toggleShotPin = useCallback(
    (shotId: string) => {
      const target = shots.find((s) => s.id === shotId);
      if (target) sendEdit(togglePinCommand(target));
    },
    [sendEdit, shots],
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
        hasActiveLivePin: current.switchState.activeLivePin !== null,
        hasActivePreview: current.switchState.previewCameraIndex !== null,
      });
      if (!resolution.handled) return false;
      if (resolution.intent.kind === "end_live_pin") {
        endLivePin();
        return true;
      }
      applyIntent(resolution.intent);
      return true;
    },
    [applyIntent, cameras.length, current.switchState, endLivePin, visible],
  );

  return {
    visible,
    error: active && errorState?.path === cleanPath ? errorState.message : null,
    notice: current.notice,
    cameras,
    syncedCameraCount: cameras.filter((c) => c.synced).length,
    shots,
    activeShot,
    directShowCard,
    toolbar,
    modeOptions: toolbar.modeOptions,
    angleStrip,
    reviewQueue: toolbar.reviewQueue,
    inspector,
    switchState: current.switchState,
    hasActivePin: current.switchState.activeLivePin !== null,
    hasActivePreview: current.switchState.previewCameraIndex !== null,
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
    handleSwitchKey,
  };
}
