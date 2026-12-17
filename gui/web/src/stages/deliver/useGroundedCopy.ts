import { useCallback, useEffect, useRef, useState } from "react";
import {
  decideGroundedCopy,
  loadGroundedCopy,
  recheckGroundedCopy,
} from "../../api";
import { isShareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import type { GroundedCopyList } from "../../types/groundedCopy";
import { errorMessage } from "../../utils/apiError";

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
  onFeedUpdated?: () => void;
};

function plural(count: number, noun: string): string {
  return count === 1 ? `1 ${noun}` : `${count} ${noun}s`;
}

/**
 * Host-only state for pending and decided grounded show-note bullets and approved-clip copy.
 * Reads never overwrite a newer decision; mutations run one at a time and refresh the listing.
 */
export function useGroundedCopy(
  projectPath: string | null,
  { refreshKey, onFeedUpdated }: Options = {},
): GroundedCopyData {
  const hostPath =
    projectPath !== null && !isShareProjectKey(projectPath)
      ? projectPath
      : null;
  const [load, setLoad] = useState<"loading" | "ready" | "error">(
    hostPath ? "loading" : "ready",
  );
  const [data, setData] = useState<GroundedCopyList | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const chain = useRef<Promise<void>>(Promise.resolve());
  const latestRead = useRef(0);
  const pathRef = useRef(hostPath);
  const onFeedUpdatedRef = useRef(onFeedUpdated);
  onFeedUpdatedRef.current = onFeedUpdated;

  const read = useCallback(
    async (quiet: boolean) => {
      if (hostPath === null) {
        setData(null);
        setLoad("ready");
        return;
      }
      const mine = ++latestRead.current;
      try {
        const next = await loadGroundedCopy(hostPath);
        if (mine !== latestRead.current || pathRef.current !== hostPath) return;
        setData(next);
        setLoad("ready");
      } catch (error) {
        if (mine !== latestRead.current || pathRef.current !== hostPath) return;
        if (!quiet) {
          setProblem(
            errorMessage(error) || "Could not load show-note proposals.",
          );
          setLoad("error");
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
        if (mine !== latestRead.current || pathRef.current !== hostPath) return;
        setData(next);
        setProblem(null);
        setLoad("ready");
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          mine !== latestRead.current ||
          pathRef.current !== hostPath
        )
          return;
        setProblem(
          errorMessage(error) || "Could not load show-note proposals.",
        );
        setLoad("error");
      });
    return () => {
      controller.abort();
      latestRead.current += 1;
    };
  }, [hostPath]);

  const firstKey = useRef(refreshKey);
  useEffect(() => {
    if (refreshKey === firstKey.current) return;
    firstKey.current = refreshKey;
    if (hostPath === null) return;
    const controller = new AbortController();
    const mine = ++latestRead.current;
    void loadGroundedCopy(hostPath, controller.signal)
      .then((next) => {
        if (mine !== latestRead.current || pathRef.current !== hostPath) return;
        setData(next);
        setLoad("ready");
      })
      .catch(() => {
        // Quiet refresh keeps the last good view visible.
      });
    return () => {
      controller.abort();
    };
  }, [refreshKey, hostPath]);

  const enqueue = useCallback(
    (task: () => Promise<void>) => {
      if (hostPath === null) return;
      setProblem(null);
      setBusy(true);
      latestRead.current += 1;
      chain.current = chain.current.then(async () => {
        if (pathRef.current !== hostPath) return;
        try {
          await task();
        } catch (error) {
          if (pathRef.current !== hostPath) return;
          setProblem(errorMessage(error) || "Could not update proposal.");
        } finally {
          if (pathRef.current === hostPath) setBusy(false);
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
        setData(res.groundedCopy);
        setLoad("ready");
        onFeedUpdatedRef.current?.();
        const count = res.decision.accepted_ids.length;
        const msg = res.decision.notes_pinned
          ? `Accepted ${plural(count, "proposal")}. Pinned show notes were kept.`
          : `Accepted ${plural(count, "proposal")}.`;
        useDawStore.getState().announceStatus(msg, { toast: false });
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
        setData(res.groundedCopy);
        setLoad("ready");
        onFeedUpdatedRef.current?.();
        const count = res.decision.rejected_ids.length;
        useDawStore
          .getState()
          .announceStatus(`Rejected ${plural(count, "proposal")}.`, {
            toast: false,
          });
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
      setData(res.groundedCopy);
      setLoad("ready");
      const flagged = res.checked.ungrounded_count;
      const msg =
        flagged === 0
          ? "All proposals match the transcript."
          : `${plural(flagged, "proposal")} need grounding review.`;
      useDawStore.getState().announceStatus(msg, { toast: false });
    });
  }, [hostPath, enqueue]);

  return {
    load,
    data,
    busy,
    problem,
    accept,
    reject,
    recheck,
    refresh: useCallback(() => {
      void read(true);
    }, [read]),
    dismissProblem: useCallback(() => setProblem(null), []),
  };
}
