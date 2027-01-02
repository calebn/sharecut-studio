import {
  createContext,
  type MutableRefObject,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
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
  type PrecisionDriver,
  registerPrecisionFallback,
} from "./precision/precisionDrivers";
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

export type PrecisionHandleFactory = (handle: string) => PrecisionDriver;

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
  readonly registerPrecision: (
    clipId: string,
    getDriver: PrecisionHandleFactory,
  ) => () => void;
  readonly getTrimOwner: (clipId: string) => symbol;
  readonly showTrimCoachFor: (clipId: string) => void;
  readonly zoomNow: MutableRefObject<{ zoomPxPerSec: number }>;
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
export function useClipLaneEnvBuilder(
  clips: readonly ClipRow[],
  zoomPxPerSec?: number,
): ClipLaneEnv {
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
  const precisionMapRef = useRef(new Map<string, PrecisionHandleFactory>());
  const trimOwnersRef = useRef(new Map<string, symbol>());
  const zoomNow = useRef({ zoomPxPerSec: zoomPxPerSec ?? 1 });
  useLayoutEffect(() => {
    if (zoomPxPerSec !== undefined) {
      zoomNow.current = { zoomPxPerSec };
    }
  }, [zoomPxPerSec]);

  useEffect(() => {
    const offCoach = subscribeCoachTip(trimNotifier.onTipChange);
    const owners = trimOwnersRef.current;
    return () => {
      offCoach();
      for (const owner of owners.values()) {
        releaseCoachTip(owner);
      }
      owners.clear();
    };
  }, [trimNotifier]);
  useEffect(
    () =>
      registerPrecisionFallback((kind, id) => {
        if (
          kind !== "fade-in" &&
          kind !== "fade-out" &&
          kind !== "trim-in" &&
          kind !== "trim-out"
        ) {
          return null;
        }
        return precisionMapRef.current.get(id)?.(kind) ?? null;
      }),
    [],
  );
  const registerPrecision = useCallback(
    (clipId: string, getDriver: PrecisionHandleFactory) => {
      const map = precisionMapRef.current;
      map.set(clipId, getDriver);
      return () => {
        if (map.get(clipId) === getDriver) map.delete(clipId);
      };
    },
    [],
  );
  const getTrimOwner = useCallback((clipId: string) => {
    let owner = trimOwnersRef.current.get(clipId);
    if (!owner) {
      owner = Symbol(`trim:${clipId}`);
      trimOwnersRef.current.set(clipId, owner);
    }
    return owner;
  }, []);
  const editable =
    !isShareProjectKey(projectPath) ||
    hasShareCapability(shareCapabilities, "edit");
  const showTrimCoachFor = useCallback(
    (clipId: string) => {
      if (!editable) return;
      showCoachTipForTarget("trim", getTrimOwner(clipId));
    },
    [editable, getTrimOwner],
  );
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
      registerPrecision,
      getTrimOwner,
      showTrimCoachFor,
      zoomNow,
    }),
    [
      projectPath,
      projectEpoch,
      editable,
      snapEnabled,
      canSnap,
      focusNotifier,
      trimNotifier,
      registerPrecision,
      getTrimOwner,
      showTrimCoachFor,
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

/**
 * Per-clip trim-hint subscription keyed by lane clip id. Intended to be
 * mounted only for the currently selected clip so unselected clips avoid
 * registering external-store listeners.
 */
export function useSelectedClipTrimCoach(
  env: ClipLaneEnv,
  clipId: string,
  moving: boolean,
) {
  const subscribe = useCallback(
    (notify: () => void) =>
      env.registerTrimListener(() => env.getTrimOwner(clipId), notify),
    [env, clipId],
  );
  const isTrimTipOwner = useSyncExternalStore(
    subscribe,
    () => coachTipOwner() === env.getTrimOwner(clipId),
    () => false,
  );
  const releaseTrimCoach = useCallback(() => {
    releaseCoachTip(env.getTrimOwner(clipId));
  }, [env, clipId]);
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
  const activeOwner =
    isTrimTipOwner && !moving ? env.getTrimOwner(clipId) : null;

  return { trimHint, activeOwner };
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
