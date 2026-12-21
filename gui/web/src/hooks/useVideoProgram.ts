import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import { readLocal, writeLocal } from "../utils/storage";
import type { ProgramCommand } from "../video/programCommands";
import {
  replyNotice,
  reviewCommand,
  switchStateOf,
  togglePinCommand,
} from "../video/programEpisodeState";
import { activeShotAt } from "../video/programPayloads";
import { sendProgram } from "../video/programSend";
import {
  type ProgramOpResult,
  runEndLivePin,
  runSwitchIntent,
} from "../video/programSessionOps";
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

type LocalState = {
  readonly path: string;
  readonly selectedShotId: string | null;
  readonly notice: string | null;
};

const freshLocal = (path: string): LocalState => ({
  path,
  selectedShotId: null,
  notice: null,
});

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

type PendingShot = {
  readonly id: string;
  readonly path: string;
  readonly base: ProgramView | null | undefined;
};

export type UseVideoProgramOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly program: ProgramView | null | undefined;
  readonly trackSpeakerById?: Readonly<Record<string, string>>;
  readonly onSeek?: (sec: number) => void;
};

export type VideoProgramModel = {
  readonly visible: boolean;
  readonly error: string | null;
  readonly notice: string | null;
  readonly cameras: readonly ProgramCameraView[];
  readonly syncedCameraCount: number;
  readonly shots: readonly ProgramShotView[];
  readonly activeShot: ProgramShotView | null;
  readonly inFlightShotId: string | null;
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
    trackSpeakerById = EMPTY_SPEAKERS,
    onSeek,
  } = options;

  const cleanPath = projectPath.trim();
  const active = isActiveHostPath(enabled, cleanPath);
  const visible = active && program != null;
  const view = visible && program ? program : NO_PROGRAM;
  const { cameras, shots } = view;

  const storedSession = useDawStore((s) => s.programSession);
  const isPlaying = useDawStore((s) => s.isPlaying);
  const session = useMemo(
    () => storedSession ?? emptyProgramSession(cleanPath),
    [cleanPath, storedSession],
  );
  const [localState, setLocalState] = useState<LocalState>(() =>
    freshLocal(cleanPath),
  );
  const local =
    localState.path === cleanPath ? localState : freshLocal(cleanPath);
  const [errorState, setErrorState] = useState<{
    readonly path: string;
    readonly message: string;
  } | null>(null);
  const [dismissedByPath, setDismissedByPath] = useState<
    Readonly<Record<string, boolean>>
  >({});
  const [pendingShot, setPendingShot] = useState<PendingShot | null>(null);

  const mountedRef = useRef(true);
  const localRef = useRef(local);
  localRef.current = local;
  const pathRef = useRef(cleanPath);
  pathRef.current = cleanPath;
  const programRef = useRef(program);
  programRef.current = program;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const patchLocal = useCallback((patch: Partial<Omit<LocalState, "path">>) => {
    const next = { ...localRef.current, ...patch };
    localRef.current = next;
    setLocalState(next);
  }, []);

  const switchState = useMemo(
    () => ({ ...switchStateOf(session, isPlaying), hasVideo: visible }),
    [isPlaying, session, visible],
  );

  const sendOn = useCallback(
    (path: string, command: ProgramCommand) => {
      const isCurrent = () => mountedRef.current && pathRef.current === path;
      if (isCurrent()) setErrorState(null);
      sendProgram(path, command).then((outcome) => {
        if (!isCurrent() || outcome.status === "queued") return;
        if (outcome.status === "refused") {
          if (outcome.code === "shot_not_found") {
            patchLocal({ selectedShotId: null });
          }
          setErrorState({ path, message: outcome.message });
          return;
        }
        const { reply } = outcome;
        const notice = replyNotice(command, reply);
        if (notice !== null) patchLocal({ notice });
        if (reply.shotId !== null) {
          setPendingShot({ id: reply.shotId, path, base: programRef.current });
        }
      });
    },
    [patchLocal],
  );

  const send = useCallback(
    (command: ProgramCommand) => sendOn(cleanPath, command),
    [cleanPath, sendOn],
  );

  const settle = useCallback(
    (result: ProgramOpResult | null) => {
      if (!result) return;
      if (result.notice !== null) patchLocal({ notice: result.notice });
      if (result.send) sendOn(result.path, result.send);
    },
    [patchLocal, sendOn],
  );

  useEffect(() => {
    if (pendingShot === null) return;
    if (pendingShot.path !== cleanPath) {
      setPendingShot(null);
      return;
    }
    if (shots.some((s) => s.id === pendingShot.id)) {
      setPendingShot(null);
      patchLocal({ selectedShotId: pendingShot.id });
      return;
    }
    if (program !== pendingShot.base) setPendingShot(null);
  }, [cleanPath, patchLocal, pendingShot, program, shots]);

  const selectedId = local.selectedShotId;
  useEffect(() => {
    if (selectedId !== null && !shots.some((s) => s.id === selectedId)) {
      patchLocal({ selectedShotId: null });
    }
  }, [patchLocal, selectedId, shots]);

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

  const playheadShotId = useDawStore(
    (s) =>
      activeShotAt(s.project?.video?.shots ?? [], s.playheadSec)?.id ?? null,
  );
  const activeShot = useMemo(
    () =>
      shots.find((s) => s.id === (local.selectedShotId ?? playheadShotId)) ??
      null,
    [local.selectedShotId, playheadShotId, shots],
  );
  const activeCameraId =
    activeShot?.cam ?? cameras.find((c) => c.synced)?.id ?? null;

  const angleStrip = useMemo(
    () =>
      buildAngleStripItems({
        hasVideo: visible,
        cameras,
        switchState,
        activeCameraId,
        activeLayout: activeShot ? layoutOf(activeShot.layout) : null,
        includeLayoutTiles: true,
      }),
    [activeCameraId, activeShot, cameras, switchState, visible],
  );

  const toolbar = useMemo(
    () =>
      buildProgramToolbarState({
        hasVideo: visible,
        program: view,
        switchState,
        currentReviewShotId: session.reviewShotId,
      }),
    [session.reviewShotId, switchState, view, visible],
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
      settle(runSwitchIntent(intent));
    },
    [settle, visible],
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
    patchLocal({ notice: "Manual camera selection active." });
  }, [active, cleanPath, patchLocal]);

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
    settle(runEndLivePin());
  }, [settle, visible]);

  const clearPreview = useCallback(() => {
    applyIntent({ kind: "clear_preview" });
  }, [applyIntent]);

  const selectShot = useCallback(
    (shotId: string) => {
      const target = shots.find((s) => s.id === shotId);
      if (!visible || !target) return;
      patchLocal({ selectedShotId: shotId });
      onSeek?.(target.start);
    },
    [onSeek, patchLocal, shots, visible],
  );

  const seekReviewShot = useCallback(
    (targetId: string | null) => {
      const target = shots.find((s) => s.id === targetId);
      useDawStore.getState().patchProgramSession({ reviewShotId: targetId });
      if (targetId !== null) patchLocal({ selectedShotId: targetId });
      if (target) onSeek?.(target.start);
    },
    [onSeek, patchLocal, shots],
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
    if (session.reviewShotId !== queue.currentShotId) {
      targetId = queue.currentShotId;
    } else if (queue.canNext) {
      targetId = stepDirectorReview(queue, "next").currentShotId;
    } else {
      targetId = queue.shotIds[0] ?? null;
    }
    seekReviewShot(targetId);
  }, [seekReviewShot, session.reviewShotId, toolbar.reviewQueue]);

  const markShotReviewed = useCallback(
    (shotId: string) => {
      sendEdit(reviewCommand(shots, [shotId]));
    },
    [sendEdit, shots],
  );

  const markAllReviewed = useCallback(() => {
    sendEdit(reviewCommand(shots));
    useDawStore.getState().patchProgramSession({ reviewShotId: null });
  }, [sendEdit, shots]);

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
        hasActiveLivePin: switchState.activeLivePin !== null,
        hasActivePreview: switchState.previewCameraIndex !== null,
      });
      if (!resolution.handled) return false;
      if (resolution.intent.kind === "end_live_pin") {
        endLivePin();
        return true;
      }
      applyIntent(resolution.intent);
      return true;
    },
    [applyIntent, cameras.length, endLivePin, switchState, visible],
  );

  return {
    visible,
    error: active && errorState?.path === cleanPath ? errorState.message : null,
    notice: local.notice,
    cameras,
    syncedCameraCount: cameras.filter((c) => c.synced).length,
    shots,
    activeShot,
    inFlightShotId: session.inFlightShotId,
    directShowCard,
    toolbar,
    modeOptions: toolbar.modeOptions,
    angleStrip,
    reviewQueue: toolbar.reviewQueue,
    inspector,
    switchState,
    hasActivePin: switchState.activeLivePin !== null,
    hasActivePreview: switchState.previewCameraIndex !== null,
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
