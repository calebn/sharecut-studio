import { useEffect } from "react";
import { apiFetch, HOST_KEY } from "../api";
import { withAbortTimeout } from "../utils/abortTimeout";
import {
  type LinkStats,
  type LinkTotals,
  linkHealth,
  linkTotals,
} from "./callHealth";

export const CALL_HEALTH_MS = 2000;

/**
 * While a take runs in a room with video on, tells the host's computer every 2 s how the
 * connections this page receives on are doing. A report that doesn't get through is not
 * sent again: without reports the download goes slowly.
 */
export function useCallHealthReport(
  projectPath: string,
  active: boolean,
  linkStats: () => Promise<readonly LinkStats[]>,
): void {
  useEffect(() => {
    if (!active) return;
    let before = new Map<string, LinkTotals>();
    let busy = false;
    const report = async () => {
      const now = new Map(
        (await linkStats()).map((link) => [link.id, linkTotals(link.report)]),
      );
      const links = [...now].flatMap(([id, totals]) => {
        const last = before.get(id);
        return last ? [linkHealth(id, last, totals)] : [];
      });
      before = now;
      if (links.length === 0) return;
      await withAbortTimeout(
        CALL_HEALTH_MS,
        "ShareCut didn't answer.",
        (signal) =>
          apiFetch(
            HOST_KEY,
            {
              host: `/api/record/call-health?path=${encodeURIComponent(projectPath)}`,
            },
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ links }),
              signal,
            },
          ),
      );
    };
    const timer = window.setInterval(() => {
      if (busy) return;
      busy = true;
      report()
        .catch(() => undefined)
        .finally(() => {
          busy = false;
        });
    }, CALL_HEALTH_MS);
    return () => window.clearInterval(timer);
  }, [projectPath, active, linkStats]);
}
