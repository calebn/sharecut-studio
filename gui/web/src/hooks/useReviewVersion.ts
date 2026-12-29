import { useEffect, useRef, useState } from "react";
import { loadReviewVersionStatus, reviewVersionAtBootstrap } from "../api";
import { shareTokenFromKey } from "../shareMode";
import { SANITY_POLL_MS } from "../state/syncCadence";
import { useDaw } from "../state/useDaw";
import { onSharingPausedChange } from "../utils/pausedShares";
import { useIntervalTick } from "./useIntervalTick";
import { useTriggerEffect } from "./useTriggerEffect";

export type ReviewVersion = {
  /** Id of the version this link plays. */
  versionId: string;
  /** Label of the version this link plays; null while the host left it unnamed. */
  label: string | null;
  /** The link plays whatever version is current, so the mix can change under the guest. */
  followsLatest: boolean;
  /** A following link now plays a version other than the one this page loaded on. */
  changed: boolean;
  /** Whether the host temporarily paused live updates on this link. */
  sharingPaused?: boolean;
  /** ISO timestamp when live updates were paused, when present. */
  pausedAt?: string | null;
};

/**
 * Which version a review link plays. Read when the page loads, every
 * `SANITY_POLL_MS`, and when the tab comes back, so a following link learns the
 * mix changed under it. Null for a host project and until the first read.
 */
export function useReviewVersion(): ReviewVersion | null {
  const projectPath = useDaw((s) => s.projectPath);
  const token = shareTokenFromKey(projectPath);
  const [read, setRead] = useState<ReviewVersion | null>(null);
  const [wake, setWake] = useState(0);
  const baseline = useRef<{ token: string; id: string | null } | null>(null);
  const tick = useIntervalTick(SANITY_POLL_MS, token !== null);

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") setWake((n) => n + 1);
    };
    const offPaused = token
      ? onSharingPausedChange(() => setWake((n) => n + 1))
      : () => undefined;
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      offPaused();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [token]);

  useTriggerEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    loadReviewVersionStatus(token, controller.signal).then(
      (next) => {
        if (!next.versionId) return;
        // The page's baseline is the version it loaded on; when that read never
        // succeeded (cached offline start), the first read stands in.
        if (baseline.current?.token !== token || baseline.current.id === null)
          baseline.current = {
            token,
            id: reviewVersionAtBootstrap(token) ?? next.versionId,
          };
        setRead({
          versionId: next.versionId,
          label: next.label,
          followsLatest: next.followsLatest,
          changed: next.followsLatest && next.versionId !== baseline.current.id,
          sharingPaused: next.sharingPaused,
          pausedAt: next.pausedAt,
        });
      },
      () => {
        // Offline or the link was revoked: keep the last known version.
      },
    );
    return () => controller.abort();
  }, [token, tick, wake]);

  if (!token || !read) return null;
  return read;
}
