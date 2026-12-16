import { useEffect, useMemo, useRef } from "react";
import {
  OUTPUT_IDS,
  type OutputId,
  STAGE_IDS,
  type StageId,
} from "../../types/stage";

export const SHELL_HISTORY_MARKER = "deliver-page" as const;

export type ShellHistoryPageState = {
  sharecut: typeof SHELL_HISTORY_MARKER;
  output: OutputId;
  from: StageId | null;
  /** 1 for landing -> output page, 2 for nested sub-page (e.g. feed -> chapters). */
  depth: number;
};

type StateRecord = Record<string, unknown>;

const OUTPUT_SET: ReadonlySet<string> = new Set(OUTPUT_IDS);
const STAGE_SET: ReadonlySet<string> = new Set(STAGE_IDS);

function asRecord(state: unknown): StateRecord | null {
  return typeof state === "object" && state !== null
    ? (state as StateRecord)
    : null;
}

/** Read a ShareCut Deliver page history marker when `state` carries a valid one. */
export function readShellHistoryState(
  state: unknown,
): ShellPageMarkerSnapshot | null {
  const rec = asRecord(state);
  if (!rec || rec.sharecut !== SHELL_HISTORY_MARKER) return null;
  if (typeof rec.output !== "string" || !OUTPUT_SET.has(rec.output))
    return null;
  const from =
    typeof rec.from === "string" && STAGE_SET.has(rec.from)
      ? (rec.from as StageId)
      : null;
  const depth = typeof rec.depth === "number" && rec.depth >= 1 ? rec.depth : 1;
  return {
    sharecut: SHELL_HISTORY_MARKER,
    output: rec.output as OutputId,
    from,
    depth,
  };
}

export type ShellPageMarkerSnapshot = ShellHistoryPageState;

/** Remove ShareCut page marker fields from an arbitrary `history.state` value. */
export function stripShellHistoryMarker(state: unknown): StateRecord | null {
  const rec = asRecord(state);
  if (!rec) return null;
  const rest: StateRecord = {};
  for (const [key, value] of Object.entries(rec)) {
    if (
      key === "sharecut" ||
      key === "output" ||
      key === "from" ||
      key === "depth"
    ) {
      continue;
    }
    rest[key] = value;
  }
  return Object.keys(rest).length > 0 ? rest : null;
}

function buildMarkerState(
  baseState: unknown,
  marker: ShellHistoryPageState,
): StateRecord {
  const cleaned = stripShellHistoryMarker(baseState);
  return {
    ...(cleaned ?? {}),
    ...marker,
  };
}

export type ShellHistoryPageTarget = {
  output: OutputId;
  from: StageId | null;
  depth: number;
};

export type UseShellHistoryOptions = {
  /** Whether Deliver list-to-page is active (narrow/phone/shortFrame on Deliver). */
  active: boolean;
  /** Current open page in UI memory, or null when on Deliver landing. */
  page: ShellHistoryPageTarget | null;
  /** True while a dialog/sheet/popover owns Back first (design-system 4.8a). */
  hasOpenOverlay?: () => boolean;
  /** Dismiss the open dialog/sheet/popover when hardware Back arrives over one. */
  onDismissOverlay?: () => void;
  /** Sync UI state when browser Back/Forward lands on a Deliver page or landing. */
  onNavigate: (target: ShellHistoryPageTarget | null) => void;
};

export type ShellHistoryActions = {
  /** Push the first-level page history entry (landing -> page). */
  pushPage: (output: OutputId, from?: StageId | null) => void;
  /** Push a nested page entry (e.g. Show notes and feed -> Chapters). */
  pushSecondLevel: (output: OutputId, from?: StageId | null) => void;
  /** Push an ordered multi-level stack when entering narrow mode on a nested page. */
  pushStack: (
    entries: ReadonlyArray<{ output: OutputId; from?: StageId | null }>,
  ) => void;
  /** Replace the current marker state without growing history depth. */
  replacePage: (
    output: OutputId,
    from?: StageId | null,
    depth?: number,
  ) => void;
  /** Pop level-2 back to level-1 and replace the level-1 marker once popstate lands. */
  backAndReplace: (output: OutputId, from?: StageId | null) => void;
  /** Step back one level (UI Back button). Returns false when nothing pushed. */
  backOne: () => boolean;
  /** Drop `steps` pushed page entries silently (active tab, layout widen, stage/project switch). */
  consumeAll: (steps?: number) => void;
  /** True when `win.history.state` (or pending op) already matches `(output, from, depth)`. */
  matchesEntry: (
    output: OutputId,
    from: StageId | null,
    targetDepth: number,
  ) => boolean;
  /** Depth currently recorded as pushed by this controller. */
  pushedDepth: () => number;
};

type ControllerState = {
  depth: number;
  pendingTarget: { depth: number; seq: number } | null;
  pendingOp: (() => void) | null;
  seq: number;
  cleanupListener: (() => void) | null;
};

const sharedStateByHistory = new WeakMap<Window["history"], ControllerState>();
const handledPopEvents = new WeakSet<Event>();

function getControllerState(history: Window["history"]): ControllerState {
  let state = sharedStateByHistory.get(history);
  if (!state) {
    state = {
      depth: 0,
      pendingTarget: null,
      pendingOp: null,
      seq: 0,
      cleanupListener: null,
    };
    sharedStateByHistory.set(history, state);
  }
  return state;
}

/**
 * Pure state/history bridge for Deliver's list-to-page stack (`design-system.md` §1.3).
 *
 * Keeps browser `window.history` entries synchronized with single-flight pop guards,
 * queued mutations while an async `back()` / `go()` settles (including across
 * stage switches / remounts via shared `win.history` state), orphan-marker cleanup,
 * 4.8a overlay-first dismissal on hardware Back, and wide <-> narrow transitions.
 */
export function createShellHistoryController(
  win: Pick<Window, "history"> &
    Partial<Pick<Window, "addEventListener" | "removeEventListener">> = window,
) {
  const shared = getControllerState(win.history);

  const currentMarker = () => readShellHistoryState(win.history.state);

  const clearCleanupListener = () => {
    shared.cleanupListener?.();
    shared.cleanupListener = null;
  };

  const enqueueOrRun = (fn: () => void) => {
    if (shared.pendingTarget !== null) {
      shared.pendingOp = fn;
      return;
    }
    fn();
  };

  const scrubOrphan = (hasOpenPage: boolean) => {
    if (shared.pendingTarget !== null) return;
    const marker = currentMarker();
    if (!hasOpenPage && marker) {
      win.history.replaceState(stripShellHistoryMarker(win.history.state), "");
      shared.depth = 0;
    }
  };

  const pushEntry = (
    output: OutputId,
    from: StageId | null,
    nextDepth: number,
  ) => {
    enqueueOrRun(() => {
      shared.depth = nextDepth;
      win.history.pushState(
        buildMarkerState(win.history.state, {
          sharecut: SHELL_HISTORY_MARKER,
          output,
          from,
          depth: nextDepth,
        }),
        "",
      );
    });
  };

  const pushStackEntries = (
    entries: ReadonlyArray<{ output: OutputId; from?: StageId | null }>,
  ) => {
    enqueueOrRun(() => {
      for (const [index, entry] of entries.entries()) {
        const nextDepth = index + 1;
        shared.depth = nextDepth;
        win.history.pushState(
          buildMarkerState(win.history.state, {
            sharecut: SHELL_HISTORY_MARKER,
            output: entry.output,
            from: entry.from ?? null,
            depth: nextDepth,
          }),
          "",
        );
      }
    });
  };

  const replaceEntry = (
    output: OutputId,
    from: StageId | null,
    nextDepth: number,
  ) => {
    enqueueOrRun(() => {
      shared.depth = nextDepth;
      win.history.replaceState(
        buildMarkerState(win.history.state, {
          sharecut: SHELL_HISTORY_MARKER,
          output,
          from,
          depth: nextDepth,
        }),
        "",
      );
    });
  };

  const settlePendingPop = (poppedDepth: number, event?: Event): boolean => {
    if (
      shared.pendingTarget !== null &&
      poppedDepth === shared.pendingTarget.depth
    ) {
      if (event) handledPopEvents.add(event);
      shared.pendingTarget = null;
      clearCleanupListener();
      shared.depth = poppedDepth;
      const queued = shared.pendingOp;
      shared.pendingOp = null;
      queued?.();
      return true;
    }
    return false;
  };

  const goBackSteps = (steps: number, targetDepth: number) => {
    if (steps <= 0) return false;
    clearCleanupListener();
    const token = ++shared.seq;
    shared.depth = targetDepth;
    shared.pendingTarget = { depth: targetDepth, seq: token };
    shared.pendingOp = null;
    if (
      typeof win.addEventListener === "function" &&
      typeof win.removeEventListener === "function"
    ) {
      // Settle in-flight pops even if DeliverStage unmounts before browser popstate fires.
      const onBackgroundPop = (event: PopStateEvent) => {
        if (handledPopEvents.has(event)) return;
        if (shared.pendingTarget?.seq !== token) {
          clearCleanupListener();
          return;
        }
        const popped = readShellHistoryState(event.state);
        const poppedDepth = popped ? popped.depth : 0;
        settlePendingPop(poppedDepth, event);
      };
      win.addEventListener("popstate", onBackgroundPop);
      shared.cleanupListener = () =>
        win.removeEventListener?.("popstate", onBackgroundPop);
    }
    if (steps === 1) win.history.back();
    else win.history.go(-steps);
    return true;
  };

  const consumeAll = (explicitSteps?: number) => {
    if (shared.pendingTarget !== null) {
      shared.pendingOp = () => {
        if (shared.depth > 0) goBackSteps(shared.depth, 0);
        else scrubOrphan(false);
      };
      return;
    }
    const steps = explicitSteps ?? shared.depth;
    if (steps <= 0) {
      scrubOrphan(false);
      return;
    }
    goBackSteps(steps, 0);
  };

  const backOne = () => {
    if (shared.pendingTarget !== null) {
      shared.pendingOp = () => {
        if (shared.depth > 0) goBackSteps(1, shared.depth - 1);
      };
      return true;
    }
    if (shared.depth <= 0) {
      const marker = currentMarker();
      if (marker) {
        win.history.replaceState(
          stripShellHistoryMarker(win.history.state),
          "",
        );
      }
      shared.depth = 0;
      return false;
    }
    return goBackSteps(1, shared.depth - 1);
  };

  const backAndReplace = (output: OutputId, from: StageId | null = null) => {
    if (shared.depth <= 1) {
      replaceEntry(output, from, 1);
      return;
    }
    if (shared.pendingTarget !== null) {
      shared.pendingOp = () => backAndReplace(output, from);
      return;
    }
    goBackSteps(shared.depth - 1, 1);
    shared.pendingOp = () => replaceEntry(output, from, 1);
  };

  const matchesEntry = (
    output: OutputId,
    from: StageId | null,
    targetDepth: number,
  ): boolean => {
    if (shared.pendingTarget !== null) return false;
    const marker = currentMarker();
    if (!marker) return false;
    return (
      marker.output === output &&
      marker.from === from &&
      marker.depth === targetDepth
    );
  };

  const handlePopState = (
    state: unknown,
    opts: Pick<
      UseShellHistoryOptions,
      "active" | "page" | "hasOpenOverlay" | "onDismissOverlay" | "onNavigate"
    >,
    event?: Event,
  ) => {
    if (event && handledPopEvents.has(event)) return;
    const popped = readShellHistoryState(state);
    const poppedDepth = popped ? popped.depth : 0;

    if (settlePendingPop(poppedDepth, event)) {
      return;
    }
    clearCleanupListener();
    shared.pendingTarget = null;
    shared.pendingOp = null;

    if (!opts.active) {
      if (popped) {
        win.history.replaceState(stripShellHistoryMarker(state), "");
      }
      shared.depth = 0;
      return;
    }

    // Design-system 4.8a: an open sheet, dialog, or popover owns Back before
    // Deliver leaves the open output page.
    if (opts.page && opts.hasOpenOverlay?.()) {
      opts.onDismissOverlay?.();
      pushEntry(opts.page.output, opts.page.from, opts.page.depth);
      return;
    }

    if (popped) {
      shared.depth = popped.depth;
      if (
        opts.page &&
        opts.page.output === popped.output &&
        opts.page.depth === popped.depth &&
        opts.page.from === popped.from
      ) {
        return;
      }
      opts.onNavigate({
        output: popped.output,
        from: popped.from,
        depth: popped.depth,
      });
      return;
    }

    shared.depth = 0;
    if (opts.page !== null) {
      opts.onNavigate(null);
    }
  };

  return {
    scrubOrphan,
    pushPage: (output: OutputId, from: StageId | null = null) =>
      pushEntry(output, from, 1),
    pushSecondLevel: (output: OutputId, from: StageId | null = null) =>
      pushEntry(output, from, Math.max(2, shared.depth + 1)),
    pushStack: pushStackEntries,
    replacePage: (
      output: OutputId,
      from: StageId | null = null,
      nextDepth = Math.max(1, shared.depth),
    ) => replaceEntry(output, from, nextDepth),
    backAndReplace,
    backOne,
    consumeAll,
    matchesEntry,
    pushedDepth: () => shared.depth,
    handlePopState,
  };
}

/**
 * React binding around `createShellHistoryController` that keeps `window.history`
 * clean across mount/unmount, orphan markers, `popstate`, and layout transitions.
 */
export function useShellHistory({
  active,
  page,
  hasOpenOverlay,
  onDismissOverlay,
  onNavigate,
}: UseShellHistoryOptions): ShellHistoryActions {
  const controllerRef = useRef<ReturnType<
    typeof createShellHistoryController
  > | null>(null);
  if (!controllerRef.current) {
    controllerRef.current = createShellHistoryController(window);
  }
  const latest = useRef({
    active,
    page,
    hasOpenOverlay,
    onDismissOverlay,
    onNavigate,
  });
  latest.current = {
    active,
    page,
    hasOpenOverlay,
    onDismissOverlay,
    onNavigate,
  };

  const prevActive = useRef(active);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller) return;
    if (!active && prevActive.current) {
      // Widening back to DeliverWide or leaving Deliver consumes pushed page entries.
      controller.consumeAll();
    } else if (
      active &&
      !prevActive.current &&
      page &&
      controller.pushedDepth() === 0
    ) {
      if (page.depth > 1 && page.output !== "feed") {
        controller.pushStack([
          { output: "feed", from: page.from },
          { output: page.output, from: page.from },
        ]);
      } else {
        controller.pushPage(page.output, page.from);
      }
    } else if (!page) {
      controller.scrubOrphan(false);
    }
    prevActive.current = active;
  }, [active, page]);

  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller) return;
    controller.scrubOrphan(Boolean(active && page));
    const onPopState = (event: PopStateEvent) => {
      controller.handlePopState(event.state, latest.current, event);
    };
    window.addEventListener("popstate", onPopState);
    return () => {
      window.removeEventListener("popstate", onPopState);
    };
  }, [active, page]);

  return useMemo(
    () => ({
      pushPage: (output, from = null) =>
        controllerRef.current?.pushPage(output, from),
      pushSecondLevel: (output, from = null) =>
        controllerRef.current?.pushSecondLevel(output, from),
      pushStack: (entries) => controllerRef.current?.pushStack(entries),
      replacePage: (output, from = null, depth) =>
        controllerRef.current?.replacePage(output, from, depth),
      backAndReplace: (output, from = null) =>
        controllerRef.current?.backAndReplace(output, from),
      backOne: () => controllerRef.current?.backOne() ?? false,
      consumeAll: (steps) => controllerRef.current?.consumeAll(steps),
      matchesEntry: (output, from, depth) =>
        controllerRef.current?.matchesEntry(output, from, depth) ?? false,
      pushedDepth: () => controllerRef.current?.pushedDepth() ?? 0,
    }),
    [],
  );
}
