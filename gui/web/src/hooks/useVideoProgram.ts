import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import type {
  ProgramCameraView,
  ProgramOverlayView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import { pictureMomentAt } from "../video/pictureClock";
import type { ProgramCommand } from "../video/programCommands";
import { replyNotice, switchStateOf } from "../video/programEpisodeState";
import { activeShotAt, shownCameraAt } from "../video/programPayloads";
import { sendProgram } from "../video/programSend";
import type { ProgramSwitchState } from "../video/programSwitchState";
import { USUAL_VIDEO_COLORS } from "../video/videoColors";
import {
  type AngleStripItem,
  buildAngleStripItems,
  buildProgramToolbarState,
  buildShotInspectorModel,
  layoutOf,
  type ProgramMode,
  type ProgramModeOption,
  type ShotInspectorModel,
} from "../video/videoProgramViewModel";

type LocalState = {
  readonly path: string;
  readonly notice: string | null;
};

const freshLocal = (path: string): LocalState => ({
  path,
  notice: null,
});

const EMPTY_SPEAKERS: Readonly<Record<string, string>> = {};
const NO_PROGRAM: ProgramView = {
  mode: "manual",
  director: {},
  switch_count: 0,
  summary: "",
  cameras: [],
  shots: [],
  overlays: [],
  unreviewed_ids: [],
  captions: { enabled: false, style_id: null, max_lines: 2 },
  colors: USUAL_VIDEO_COLORS,
  font: "inter",
  outputs: [],
};

/** The shot at the playhead. Renders only when that changes. */
export function usePlayheadShotId(): string | null {
  return useDawStore(
    (s) =>
      activeShotAt(s.project?.video?.shots ?? [], s.playheadSec)?.id ?? null,
  );
}

const NO_OVERLAYS: readonly ProgramOverlayView[] = [];

/** Zero-alloc single-pass lookup matching `(selected ?? ahead[0] ?? overlays.at(-1))?.id ?? null`. */
export function nextOverlayIdAt(
  overlays: readonly ProgramOverlayView[],
  playheadSec: number,
  selectedId: string | null,
): string | null {
  let firstAhead: ProgramOverlayView | undefined;
  for (let i = 0; i < overlays.length; i += 1) {
    const overlay = overlays[i]!;
    if (overlay.end > playheadSec) {
      firstAhead ??= overlay;
      if (
        selectedId !== null &&
        overlay.id === selectedId &&
        overlay.start <= playheadSec
      ) {
        return overlay.id;
      }
    }
  }
  return (firstAhead ?? overlays.at(-1))?.id ?? null;
}

/** The overlay at the playhead or the next one, *selectedId* before others there. */
export function useNextOverlayId(selectedId: string | null): string | null {
  return useDawStore((s) =>
    nextOverlayIdAt(
      s.project?.video?.overlays ?? NO_OVERLAYS,
      s.playheadSec,
      selectedId,
    ),
  );
}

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
  readonly toolbar: ReturnType<typeof buildProgramToolbarState>;
  readonly modeOptions: readonly ProgramModeOption[];
  readonly angleStrip: {
    readonly visible: boolean;
    readonly items: readonly AngleStripItem[];
    readonly syncedCount: number;
    readonly unsyncedCount: number;
  };
  readonly inspector: ShotInspectorModel;
  readonly switchState: ProgramSwitchState;
  readonly hasActivePin: boolean;
  readonly hasActivePreview: boolean;
  readonly setProgramMode: (mode: ProgramMode) => void;
  readonly selectShot: (shotId: string) => void;
};

function selectShotNow(id: string): void {
  useDawStore.getState().setSelection({ kind: "shot", id }, null);
}

function isActiveHostPath(enabled: boolean, projectPath: string): boolean {
  return (
    enabled &&
    projectPath !== "" &&
    !projectPath.startsWith("share:") &&
    !projectPath.startsWith("record:")
  );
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

  const mountedRef = useRef(true);
  const localRef = useRef(local);
  localRef.current = local;
  const pathRef = useRef(cleanPath);
  pathRef.current = cleanPath;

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
      void sendProgram(path, command).then((outcome) => {
        if (!isCurrent() || outcome.status === "queued") return;
        if (outcome.status === "refused") {
          setErrorState({ path, message: outcome.message });
          return;
        }
        const { reply } = outcome;
        const notice = replyNotice(command, reply);
        if (notice !== null) patchLocal({ notice });
      });
    },
    [patchLocal],
  );

  const send = useCallback(
    (command: ProgramCommand) => sendOn(cleanPath, command),
    [cleanPath, sendOn],
  );

  const selectedId = useDawStore((s) =>
    s.selection?.kind === "shot" ? s.selection.id : null,
  );
  const playheadShotId = usePlayheadShotId();
  const activeShot = useMemo(
    () => shots.find((s) => s.id === (selectedId ?? playheadShotId)) ?? null,
    [selectedId, playheadShotId, shots],
  );
  const litShotId = useDawStore(
    (s) =>
      selectedId ??
      activeShotAt(s.project?.video?.shots ?? [], pictureMomentAt(s).sec)?.id ??
      null,
  );
  const litShot = useMemo(
    () => shots.find((s) => s.id === litShotId) ?? null,
    [litShotId, shots],
  );
  const shownCameraId = useDawStore((s) =>
    shownCameraAt(view, pictureMomentAt(s).sec),
  );
  const activeCameraId = litShot?.cam ?? shownCameraId;

  const angleStrip = useMemo(
    () =>
      buildAngleStripItems({
        hasVideo: visible,
        cameras,
        switchState,
        activeCameraId,
        activeLayout: litShot ? layoutOf(litShot.layout) : null,
        includeLayoutTiles: true,
      }),
    [activeCameraId, cameras, litShot, switchState, visible],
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

  const sendEdit = useCallback(
    (command: ProgramCommand | null) => {
      if (visible && command) send(command);
    },
    [send, visible],
  );

  const setProgramMode = useCallback(
    (mode: ProgramMode) => {
      if (mode !== view.mode) sendEdit({ kind: "mode", payload: { mode } });
    },
    [sendEdit, view.mode],
  );

  const selectShot = useCallback(
    (shotId: string) => {
      const target = shots.find((s) => s.id === shotId);
      if (!visible || !target) return;
      selectShotNow(shotId);
      onSeek?.(target.start);
    },
    [onSeek, shots, visible],
  );

  return {
    visible,
    error: active && errorState?.path === cleanPath ? errorState.message : null,
    notice: local.notice,
    cameras,
    syncedCameraCount: cameras.filter((c) => c.synced).length,
    shots,
    activeShot,
    toolbar,
    modeOptions: toolbar.modeOptions,
    angleStrip,
    inspector,
    switchState,
    hasActivePin: switchState.activeLivePin !== null,
    hasActivePreview: switchState.previewCameraIndex !== null,
    setProgramMode,
    selectShot,
  };
}
