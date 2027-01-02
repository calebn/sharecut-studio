import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  canApplyPass12,
  canSuggestStructural,
  hasShareCapability,
  isShareProjectKey,
} from "../shareMode";
import { pickDaw, useDaw } from "../state/useDaw";
import { showCoachTipForTarget } from "../system/useCoachTip";
import type { ClipRow } from "../types/project";
import {
  COACH_TIPS,
  coachTipOwner,
  dismissCoachTip,
  releaseCoachTip,
  subscribeCoachTip,
} from "../utils/coachTip";
import {
  type ClipFocusNotifier,
  useLaneClipFocusNotifier,
} from "./useLaneSnapFocus";

export const EMPTY_TICKS: number[] = [];

export function dismissTrimCoach(): void {
  dismissCoachTip("trim");
}

export const HIDDEN_TRIM_HINT = {
  text: COACH_TIPS.trim,
  shown: false,
  onDismiss: dismissTrimCoach,
};

interface TrimTipEntry {
  getOwner: () => symbol | null;
  notify: () => void;
}

export interface ClipLaneEnv {
  readonly projectPath: string;
  readonly projectEpoch: number;
  readonly editable: boolean;
  readonly snapEnabled: boolean;
  readonly canSnap: boolean;
  readonly focusNotifier: ClipFocusNotifier;
  readonly registerTrimListener: (
    getOwner: () => symbol | null,
    notify: () => void,
  ) => () => void;
}

const ClipLaneEnvContext = createContext<ClipLaneEnv | null>(null);

export const ClipLaneEnvProvider = ClipLaneEnvContext.Provider;

export function useClipLaneEnv(): ClipLaneEnv | null {
  return useContext(ClipLaneEnvContext);
}

function createTrimTipNotifier() {
  const entries = new Set<TrimTipEntry>();
  let lastOwner = coachTipOwner();

  const onTipChange = () => {
    const nextOwner = coachTipOwner();
    if (nextOwner === lastOwner) return;
    const prevOwner = lastOwner;
    lastOwner = nextOwner;
    for (const entry of entries) {
      const owned = entry.getOwner();
      if (owned !== null && (owned === prevOwner || owned === nextOwner)) {
        entry.notify();
      }
    }
  };

  const registerTrimListener = (
    getOwner: () => symbol | null,
    notify: () => void,
  ) => {
    const entry: TrimTipEntry = { getOwner, notify };
    entries.add(entry);
    return () => {
      entries.delete(entry);
    };
  };

  return { registerTrimListener, onTipChange };
}

/**
 * Subscribe once per lane to per-clip capabilities, snap/edit state, active
 * coach-tip owner notifications, and O(log C) keyed playhead/split focus.
 */
export function useClipLaneEnvBuilder(clips: readonly ClipRow[]): ClipLaneEnv {
  const {
    projectPath,
    projectEpoch,
    guestMode,
    shareCapabilities,
    snapEnabled,
  } = useDaw(
    pickDaw(
      "projectPath",
      "projectEpoch",
      "guestMode",
      "shareCapabilities",
      "snapEnabled",
    ),
  );
  const focusNotifier = useLaneClipFocusNotifier(clips);
  const [trimNotifier] = useState(createTrimTipNotifier);

  useEffect(() => subscribeCoachTip(trimNotifier.onTipChange), [trimNotifier]);

  const editable =
    !isShareProjectKey(projectPath) ||
    hasShareCapability(shareCapabilities, "edit");
  const canSnap =
    canSuggestStructural(projectPath, guestMode, shareCapabilities) ||
    canApplyPass12(projectPath, guestMode, shareCapabilities) ||
    !guestMode;

  return useMemo<ClipLaneEnv>(
    () => ({
      projectPath,
      projectEpoch,
      editable,
      snapEnabled,
      canSnap,
      focusNotifier,
      registerTrimListener: trimNotifier.registerTrimListener,
    }),
    [
      projectPath,
      projectEpoch,
      editable,
      snapEnabled,
      canSnap,
      focusNotifier,
      trimNotifier,
    ],
  );
}

/** Subscribe a single clip id to its split/paused-playhead bitmask. */
export function useClipFocusMask(env: ClipLaneEnv, clipId: string): number {
  const { focusNotifier } = env;
  const subscribe = useCallback(
    (listener: () => void) => focusNotifier.subscribe(clipId, listener),
    [focusNotifier, clipId],
  );
  return useSyncExternalStore(
    subscribe,
    () => focusNotifier.getMask(clipId),
    () => 0,
  );
}

/** Lazy per-clip trim-hint state without broadcasting tip changes to sibling clips. */
export function useLaneTrimCoach(env: ClipLaneEnv, moving: boolean) {
  const trimOwnerRef = useRef<symbol | null>(null);
  const subscribe = useCallback(
    (notify: () => void) =>
      env.registerTrimListener(() => trimOwnerRef.current, notify),
    [env],
  );
  const isTrimTipOwner = useSyncExternalStore(
    subscribe,
    () =>
      trimOwnerRef.current !== null && coachTipOwner() === trimOwnerRef.current,
    () => false,
  );
  const onShowTrimCoach = useCallback(() => {
    if (!env.editable) return;
    if (!trimOwnerRef.current) trimOwnerRef.current = Symbol("trim");
    showCoachTipForTarget("trim", trimOwnerRef.current);
  }, [env.editable]);
  const releaseTrimCoach = useCallback(() => {
    if (trimOwnerRef.current) releaseCoachTip(trimOwnerRef.current);
  }, []);
  const trimHint = useMemo(
    () =>
      isTrimTipOwner && !moving
        ? {
            text: COACH_TIPS.trim,
            shown: true,
            onDismiss: dismissTrimCoach,
            onRelease: releaseTrimCoach,
          }
        : HIDDEN_TRIM_HINT,
    [isTrimTipOwner, moving, releaseTrimCoach],
  );
  const activeOwner = isTrimTipOwner && !moving ? trimOwnerRef.current : null;

  return { onShowTrimCoach, trimHint, activeOwner };
}
