import { useCallback, useEffect, useRef, useState } from "react";
import {
  decideGroundedCopy,
  loadGroundedCopy,
  recheckGroundedCopy,
} from "../../api";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import type { Served } from "../../types/feedView";
import type { GroundedCopyList } from "../../types/groundedCopy";
import { errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";

export type GroundedCopyData = {
  load: "loading" | "ready" | "error";
  data: GroundedCopyList | null;
  busy: boolean;
  problem: string | null;
  accept: (ids: readonly string[]) => void;
  reject: (ids: readonly string[]) => void;
  recheck: () => void;
  refresh: () => void;
  dismissProblem: () => void;
};

type Options = {
  refreshKey?: string;
  onFeedServed?: (next: Served) => void;
  onFeedUpdated?: () => void;
};

type ViewState = {
  path: string | null;
  load: "loading" | "ready" | "error";
  data: GroundedCopyList | null;
  problem: string | null;
};

type BusyState = {
  path: string | null;
  count: number;
};

/**
 * Host-only state for pending and decided grounded show-note bullets and approved-clip copy.
 * Reads never overwrite a newer decision; mutations serialize with an in-flight counter,
 * scope state strictly to the active project path, and apply fresh feed responses atomically.
 */
export function useGroundedCopy(
  projectPath: string | null,
  { refreshKey, onFeedServed, onFeedUpdated }: Options = {},
): GroundedCopyData {
  const hostPath =
    projectPath !== null && !isShareProjectKey(projectPath)
      ? projectPath
      : null;
  const [view, setView] = useState<ViewState>(() => ({
    path: hostPath,
    load: hostPath ? "loading" : "ready",
    data: null,
    problem: null,
  }));
  const [busyState, setBusyState] = useState<BusyState>(() => ({
    path: hostPath,
    count: 0,
  }));
  const chain = useRef<Promise<void>>(Promise.resolve());
  const latestRead = useRef(0);
  const pathRef = useRef(hostPath);
  const callbacksRef = useRef({ onFeedServed, onFeedUpdated });
  useEffect(() => {
    callbacksRef.current = { onFeedServed, onFeedUpdated };
  }, [onFeedServed, onFeedUpdated]);

  const read = useCallback(
    async (quiet: boolean, signal?: AbortSignal) => {
      if (hostPath === null) return;
      const mine = ++latestRead.current;
      try {
        const next = await loadGroundedCopy(hostPath, signal);
        if (
          signal?.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        setView({ path: hostPath, load: "ready", data: next, problem: null });
      } catch (error) {
        if (
          signal?.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        if (!quiet) {
          const msg =
            errorMessage(error) || "Could not load show-note proposals.";
          setView((prev) => ({
            path: hostPath,
            load: prev.path === hostPath && prev.data ? "ready" : "error",
            data: prev.path === hostPath ? prev.data : null,
            problem: msg,
          }));
        }
      }
    },
    [hostPath],
  );

  useEffect(() => {
    pathRef.current = hostPath;
    if (hostPath === null) return;
    const controller = new AbortController();
    const mine = ++latestRead.current;
    void loadGroundedCopy(hostPath, controller.signal)
      .then((next) => {
        if (
          controller.signal.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        setView({ path: hostPath, load: "ready", data: next, problem: null });
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        const msg =
          errorMessage(error) || "Could not load show-note proposals.";
        setView((prev) => ({
          path: hostPath,
          load: prev.path === hostPath && prev.data ? "ready" : "error",
          data: prev.path === hostPath ? prev.data : null,
          problem: msg,
        }));
      });
    return () => {
      controller.abort();
      latestRead.current += 1;
    };
  }, [hostPath]);

  // A decision made in another window doesn't move the history, so coming back reads again.
  const [returns, setReturns] = useState(0);
  const waiting = view.path !== hostPath || view.load === "loading";
  useEffect(() => {
    if (waiting) return; // The first read is on its way.
    const back = () => setReturns((count) => count + 1);
    window.addEventListener("focus", back);
    return () => window.removeEventListener("focus", back);
  }, [waiting]);
  const readFor = `${refreshKey ?? ""}|${returns}`;
  const firstKey = useRef(readFor);
  useEffect(() => {
    if (readFor === firstKey.current) return;
    firstKey.current = readFor;
    if (hostPath === null) return;
    const controller = new AbortController();
    const mine = ++latestRead.current;
    void loadGroundedCopy(hostPath, controller.signal)
      .then((next) => {
        if (
          controller.signal.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        setView((prev) => ({
          path: hostPath,
          load: "ready",
          data: next,
          // What went wrong with a decision stays until the person closes it.
          problem: prev.load === "ready" ? prev.problem : null,
        }));
      })
      .catch(() => {
        // Quiet refresh keeps the last good view visible.
      });
    return () => {
      controller.abort();
    };
  }, [readFor, hostPath]);

  const enqueue = useCallback(
    (task: () => Promise<void>) => {
      if (hostPath === null) return;
      const targetPath = hostPath;
      setView((prev) =>
        prev.path === targetPath ? { ...prev, problem: null } : prev,
      );
      setBusyState((prev) => ({
        path: targetPath,
        count: prev.path === targetPath ? prev.count + 1 : 1,
      }));
      latestRead.current += 1;
      chain.current = chain.current.then(async () => {
        try {
          if (pathRef.current !== targetPath) return;
          await task();
        } catch (error) {
          if (pathRef.current !== targetPath) return;
          const msg = errorMessage(error) || "Could not update proposal.";
          setView((prev) => ({
            path: targetPath,
            load: prev.path === targetPath && prev.data ? "ready" : "error",
            data: prev.path === targetPath ? prev.data : null,
            problem: msg,
          }));
        } finally {
          setBusyState((prev) =>
            prev.path === targetPath
              ? { path: targetPath, count: Math.max(0, prev.count - 1) }
              : prev,
          );
        }
      });
    },
    [hostPath],
  );

  const accept = useCallback(
    (ids: readonly string[]) => {
      if (hostPath === null || ids.length === 0) return;
      enqueue(async () => {
        const res = await decideGroundedCopy(hostPath, { accept_ids: ids });
        if (pathRef.current !== hostPath) return;
        latestRead.current += 1;
        setView({
          path: hostPath,
          load: "ready",
          data: res.groundedCopy,
          problem: null,
        });
        if (callbacksRef.current.onFeedServed)
          callbacksRef.current.onFeedServed(res.feed);
        else callbacksRef.current.onFeedUpdated?.();
        const count = res.decision.accepted_ids.length;
        useDawStore
          .getState()
          .announceStatus(
            toastCopy(
              "deliver.groundedCopyAccepted",
              count,
              res.decision.notes_pinned,
            ),
          );
      });
    },
    [hostPath, enqueue],
  );

  const reject = useCallback(
    (ids: readonly string[]) => {
      if (hostPath === null || ids.length === 0) return;
      enqueue(async () => {
        const res = await decideGroundedCopy(hostPath, { reject_ids: ids });
        if (pathRef.current !== hostPath) return;
        latestRead.current += 1;
        setView({
          path: hostPath,
          load: "ready",
          data: res.groundedCopy,
          problem: null,
        });
        if (callbacksRef.current.onFeedServed)
          callbacksRef.current.onFeedServed(res.feed);
        else callbacksRef.current.onFeedUpdated?.();
        const count = res.decision.rejected_ids.length;
        useDawStore
          .getState()
          .announceStatus(toastCopy("deliver.groundedCopyRejected", count));
      });
    },
    [hostPath, enqueue],
  );

  const recheck = useCallback(() => {
    if (hostPath === null) return;
    enqueue(async () => {
      const res = await recheckGroundedCopy(hostPath);
      if (pathRef.current !== hostPath) return;
      latestRead.current += 1;
      setView({
        path: hostPath,
        load: "ready",
        data: res.groundedCopy,
        problem: null,
      });
      const flagged = res.checked.ungrounded_count;
      useDawStore
        .getState()
        .announceStatus(toastCopy("deliver.groundedCopyChecked", flagged));
    });
  }, [hostPath, enqueue]);

  const samePath = view.path === hostPath;
  const effectiveLoad: "loading" | "ready" | "error" =
    hostPath === null ? "ready" : samePath ? view.load : "loading";
  const effectiveData = hostPath !== null && samePath ? view.data : null;
  const effectiveProblem = hostPath !== null && samePath ? view.problem : null;
  const effectiveBusy =
    hostPath !== null && busyState.path === hostPath && busyState.count > 0;

  return {
    load: effectiveLoad,
    data: effectiveData,
    busy: effectiveBusy,
    problem: effectiveProblem,
    accept,
    reject,
    recheck,
    refresh: useCallback(() => {
      void read(false);
    }, [read]),
    dismissProblem: useCallback(() => {
      setView((prev) =>
        prev.path === hostPath ? { ...prev, problem: null } : prev,
      );
    }, [hostPath]),
  };
}
